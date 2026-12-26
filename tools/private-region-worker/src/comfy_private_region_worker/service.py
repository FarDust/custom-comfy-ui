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

    def _receipt(self, job: WorkerGraph) -> bytes:
        return stable_json(
            {"worker_id": job.worker_id, "source_sha256": job.source_sha256, "graph_sha256": job.fingerprint}
        )

    def prior(self, job: WorkerGraph) -> bool:
        try:
            value = self._path(job).read_bytes()
        except FileNotFoundError:
            return False
        if value != self._receipt(job):
            raise RegionWorkerError("REGION_WORKER_ID_CONFLICT", "durable dispatch receipt has different provenance")
        return True

    def reserve(self, job: WorkerGraph) -> bool:
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            fd = os.open(self._path(job), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            self.prior(job)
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


def _binary_mask(data: bytes, canvas: tuple[int, int]) -> Image.Image:
    try:
        with Image.open(io.BytesIO(data)) as decoded:
            if decoded.format != "PNG" or decoded.size != canvas or getattr(decoded, "n_frames", 1) != 1:
                raise ValueError("invalid mask canvas or format")
            rgba = decoded.convert("RGBA")
            red, green, blue, alpha = rgba.split()
            histogram = red.histogram()
            if (
                sum(histogram[1:255])
                or not histogram[255]
                or green.tobytes() != red.tobytes()
                or blue.tobytes() != red.tobytes()
                or alpha.getextrema() != (255, 255)
            ):
                raise ValueError("mask is not nonempty opaque binary")
            return red
    except (OSError, ValueError) as exc:
        raise RegionWorkerError("REGION_WORKER_OUTPUT", "mask format, geometry or pixels invalid") from exc


class RegionExecutor:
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
                    state, _ = await asyncio.shield(self.worker.observe(job))
                    await asyncio.shield(self.worker.cancel(job, state))
            except (RegionWorkerError, asyncio.CancelledError) as cancel_error:
                raise interrupt from cancel_error
            raise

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
        state, history = await self.worker.observe(job)
        check_cancel()
        if not prior:
            if state != "unknown":
                raise RegionWorkerError("REGION_WORKER_ID_CONFLICT", "native job exists without matching receipt")
            await self.worker.ensure_input(job, source)
            check_cancel()
            if self.journal.reserve(job):
                try:
                    await self.worker.submit(job)
                except RegionWorkerError:
                    # A dispatched POST can already be accepted. Lookup only, never submit again.
                    state, history = await self.worker.observe(job)
                    if state == "unknown":
                        raise RegionWorkerError(
                            "REGION_WORKER_DISPATCH_UNKNOWN", "submitted worker intent is unconfirmed"
                        )
            else:
                prior = True
        if prior and state == "unknown":
            # Receipt exists but no native job: an interruption may have occurred after dispatch.
            state, history = await self.worker.observe(job)
            if state == "unknown":
                raise RegionWorkerError(
                    "REGION_WORKER_DISPATCH_UNKNOWN", "durable worker intent has no visible native job"
                )
        deadline = self.monotonic() + timeout_s
        while True:
            state, history = await self.worker.observe(job)
            check_cancel()
            if state == "failed":
                raise RegionWorkerError("REGION_WORKER_EXECUTION", "native worker job failed")
            if state == "success" and history is not None:
                masks, texts = await self.worker.artifacts(job, history)
                check_cancel()
                used = _binary_mask(masks["mask"], canvas)
                protected = _binary_mask(masks["protected"], canvas)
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
            if self.monotonic() >= deadline:
                raise RegionWorkerError(
                    "REGION_WORKER_TIMEOUT", "native worker has not completed; intent retained for lookup"
                )
            await self.pause(2)
