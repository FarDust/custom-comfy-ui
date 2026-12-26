"""One native queued worker job, guarded by a durable immutable dispatch receipt."""

from __future__ import annotations

import asyncio
import io
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from PIL import Image, ImageChops

from .contract import RegionWorkerError, WorkerGraph, digest, stable_json


class WorkerPort(Protocol):
    async def ensure_input(self, job: WorkerGraph, data: bytes) -> None: ...
    async def observe(self, job: WorkerGraph) -> tuple[str, dict[str, Any] | None]: ...
    async def submit(self, job: WorkerGraph) -> None: ...
    async def cancel(self, job: WorkerGraph, state: str) -> None: ...
    async def artifacts(self, job: WorkerGraph, history: dict[str, Any]) -> tuple[dict[str, bytes], dict[str, str]]: ...


@dataclass(frozen=True)
class RegionResult:
    used: Image.Image
    protected: Image.Image
    status: str
    verdict: str
    margin: str
    mask_sha256: str
    protected_sha256: str


class DispatchJournal:
    def __init__(self, root: Path) -> None:
        self.root = root

    def _path(self, job: WorkerGraph) -> Path:
        return self.root / f"{job.worker_id}.json"

    def _cancel_path(self, job: WorkerGraph) -> Path:
        return self.root / f"{job.worker_id}.cancel.json"

    def _receipt(self, job: WorkerGraph) -> bytes:
        return stable_json(
            {"worker_id": job.worker_id, "source_sha256": job.source_sha256, "graph_sha256": job.fingerprint}
        )

    def prior(self, job: WorkerGraph) -> bool:
        return self._matches(self._path(job), job)

    def cancellation_requested(self, job: WorkerGraph) -> bool:
        if not self._matches(self._cancel_path(job), job):
            return False
        if not self.prior(job):
            raise RegionWorkerError("REGION_WORKER_ID_CONFLICT", "cancellation intent has no durable dispatch receipt")
        return True

    def request_cancellation(self, job: WorkerGraph) -> None:
        if not self.prior(job):
            raise RegionWorkerError("REGION_WORKER_ID_CONFLICT", "cannot cancel an unreserved worker intent")
        self._publish(self._cancel_path(job), job)

    def _matches(self, path: Path, job: WorkerGraph) -> bool:
        try:
            value = path.read_bytes()
        except FileNotFoundError:
            return False
        if value != self._receipt(job):
            raise RegionWorkerError("REGION_WORKER_ID_CONFLICT", "durable dispatch receipt has different provenance")
        return True

    def reserve(self, job: WorkerGraph) -> bool:
        return self._publish(self._path(job), job)

    def _publish(self, path: Path, job: WorkerGraph) -> bool:
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            self._matches(path, job)
            return False
        with os.fdopen(fd, "wb") as stream:
            stream.write(self._receipt(job))
            stream.flush()
            os.fsync(stream.fileno())
        # Persist the directory entry across power loss on the durable Linux volume.
        if os.name != "nt":
            directory = os.open(self.root, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        return True


def _binary_mask(
    data: bytes, canvas: tuple[int, int], *, role: str, require_nonempty: bool | None = None
) -> Image.Image:
    try:
        with Image.open(io.BytesIO(data)) as decoded:
            if decoded.format != "PNG" or decoded.size != canvas or getattr(decoded, "n_frames", 1) != 1:
                raise RegionWorkerError("REGION_WORKER_OUTPUT", f"{role} mask format, canvas or frame count differs")
            rgba = decoded.convert("RGBA")
            red, green, blue, alpha = rgba.split()
            histogram = red.histogram()
            if (
                sum(histogram[1:255])
                or green.tobytes() != red.tobytes()
                or blue.tobytes() != red.tobytes()
                or alpha.getextrema() != (255, 255)
            ):
                raise RegionWorkerError("REGION_WORKER_OUTPUT", f"{role} mask is not opaque binary")
            if require_nonempty is not None and bool(histogram[255]) != require_nonempty:
                raise RegionWorkerError(
                    "REGION_WORKER_OUTPUT", f"{role} mask emptiness contradicts native region status"
                )
            return red
    except (OSError, ValueError) as exc:
        raise RegionWorkerError("REGION_WORKER_OUTPUT", f"{role} mask could not be decoded") from exc


def _edited_status(status: str) -> bool:
    if status.startswith(("edited: region found for ", "edited after retry: region found with broader concept ")):
        return True
    if status.startswith("skipped: region not found for ") or status == "no region edit requested (expansion only)":
        return False
    raise RegionWorkerError("REGION_WORKER_OUTPUT", "native automatic region status is invalid")


class RegionExecutor:
    CANCEL_RECONCILE_SECONDS = 30

    def __init__(
        self,
        worker: WorkerPort,
        journal: DispatchJournal,
        *,
        pause: Callable = asyncio.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.worker = worker
        self.journal = journal
        self.pause = pause
        self.monotonic = monotonic

    async def run(
        self,
        job: WorkerGraph,
        source: bytes,
        check_cancel: Callable[[], None],
        timeout_s: int,
        interrupt_type: type[BaseException] = asyncio.CancelledError,
    ) -> RegionResult:
        try:
            return await self._run(job, source, check_cancel, timeout_s)
        except (interrupt_type, asyncio.CancelledError) as interrupt:
            # Native Comfy interruption derives directly from BaseException. Preserve the original interruption;
            # if dispatch may have occurred, target only its exact worker UUID, even during initial recovery.
            try:
                if self.journal.prior(job):
                    self.journal.request_cancellation(job)
                    await self._reconcile_cancellation(job)
            except (RegionWorkerError, asyncio.CancelledError, OSError) as cancel_error:
                raise interrupt from cancel_error
            raise

    async def _reconcile_cancellation(self, job: WorkerGraph) -> tuple[str, dict[str, Any] | None]:
        """The dispatch may become visible after a cancelled POST; retain and target its exact native identity."""
        attempted: set[str] = set()
        deadline = self.monotonic() + self.CANCEL_RECONCILE_SECONDS
        try:
            async with asyncio.timeout(self.CANCEL_RECONCILE_SECONDS):
                while True:
                    state, history = await self.worker.observe(job)
                    if state in {"success", "failed"} or (state == "unknown" and attempted):
                        return state, history
                    if state in {"pending", "running"} and state not in attempted:
                        await self.worker.cancel(job, state)
                        attempted.add(state)
                    if self.monotonic() >= deadline:
                        break
                    await self.pause(0.5)
        except TimeoutError as exc:
            raise RegionWorkerError("REGION_WORKER_CANCEL", "native cancellation remains unconfirmed") from exc
        raise RegionWorkerError("REGION_WORKER_CANCEL", "native cancellation remains unconfirmed")

    async def _cancelled_result(self, job: WorkerGraph) -> dict[str, Any]:
        state, history = await self._reconcile_cancellation(job)
        if state == "success" and history is not None:
            # An explicit repeat may adopt a job that already completed before cancellation took effect.
            return history
        raise RegionWorkerError("REGION_WORKER_CANCEL", "cancelled worker intent has no reusable native result")

    async def _run(
        self, job: WorkerGraph, source: bytes, check_cancel: Callable[[], None], timeout_s: int
    ) -> RegionResult:
        if digest(source) != job.source_sha256:
            raise RegionWorkerError("REGION_WORKER_INPUT_CONFLICT", "canonical input digest differs")
        try:
            with Image.open(io.BytesIO(source)) as image:
                if image.format != "PNG" or getattr(image, "n_frames", 1) != 1:
                    raise ValueError("canonical input must be one PNG")
                canvas = image.size
                image.verify()
        except (OSError, ValueError) as exc:
            raise RegionWorkerError("REGION_WORKER_INPUT_CONFLICT", "canonical input is not one valid PNG") from exc
        prior = self.journal.prior(job)
        if self.journal.cancellation_requested(job):
            return await self._result(job, await self._cancelled_result(job), canvas, check_cancel)
        state, history = await self.worker.observe(job)
        check_cancel()
        if not prior:
            if state != "unknown":
                raise RegionWorkerError("REGION_WORKER_ID_CONFLICT", "native job exists without matching receipt")
            await self.worker.ensure_input(job, source)
            check_cancel()
            if self.journal.reserve(job):
                if self.journal.cancellation_requested(job):
                    return await self._result(job, await self._cancelled_result(job), canvas, check_cancel)
                try:
                    await self.worker.submit(job)
                except RegionWorkerError:
                    # A dispatched POST can already be accepted. Lookup only, never submit again.
                    state, history = await self.worker.observe(job)
                    if self.journal.cancellation_requested(job):
                        return await self._result(job, await self._cancelled_result(job), canvas, check_cancel)
                    if state == "unknown":
                        raise RegionWorkerError(
                            "REGION_WORKER_DISPATCH_UNKNOWN", "submitted worker intent is unconfirmed"
                        )
            else:
                prior = True
        if prior and state == "unknown":
            # Receipt exists but no native job: an interruption may have occurred after dispatch.
            state, history = await self.worker.observe(job)
            if self.journal.cancellation_requested(job):
                return await self._result(job, await self._cancelled_result(job), canvas, check_cancel)
            if state == "unknown":
                raise RegionWorkerError(
                    "REGION_WORKER_DISPATCH_UNKNOWN", "durable worker intent has no visible native job"
                )
        deadline = self.monotonic() + timeout_s
        while True:
            if self.journal.cancellation_requested(job):
                return await self._result(job, await self._cancelled_result(job), canvas, check_cancel)
            state, history = await self.worker.observe(job)
            check_cancel()
            if state == "failed":
                raise RegionWorkerError("REGION_WORKER_EXECUTION", "native worker job failed")
            if state == "success" and history is not None:
                return await self._result(job, history, canvas, check_cancel)
            if self.monotonic() >= deadline:
                raise RegionWorkerError(
                    "REGION_WORKER_TIMEOUT", "native worker has not completed; intent retained for lookup"
                )
            await self.pause(2)

    async def _result(
        self, job: WorkerGraph, history: dict[str, Any], canvas: tuple[int, int], check_cancel: Callable[[], None]
    ) -> RegionResult:
        masks, texts = await self.worker.artifacts(job, history)
        check_cancel()
        edited = _edited_status(texts["status"])
        used = _binary_mask(masks["mask"], canvas, role="used", require_nonempty=edited)
        protected = _binary_mask(
            masks["protected"],
            canvas,
            role="protected",
            require_nonempty=True if edited and job.protection_requested else None,
        )
        if ImageChops.logical_and(used.convert("1"), protected.convert("1")).getbbox() is not None:
            raise RegionWorkerError("REGION_WORKER_OUTPUT", "mask intersects protected pixels")
        return RegionResult(
            used,
            protected,
            texts["status"],
            texts["verdict"],
            texts["automatic_region_margin"],
            digest(masks["mask"]),
            digest(masks["protected"]),
        )
