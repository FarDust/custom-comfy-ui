"""Native Comfy worker transport; the worker itself owns its queue."""

from __future__ import annotations

from typing import Any

import aiohttp

from .contract import MASK_ROLES, TEXT_ROLES, WORKER_FOLDER, RegionWorkerError, WorkerGraph, digest


class NativeWorker:
    def __init__(self, base: str, session: aiohttp.ClientSession) -> None:
        self.base = base.rstrip("/")
        self.session = session

    async def _json(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        try:
            async with self.session.request(method, self.base + path, allow_redirects=False, **kwargs) as response:
                if not 200 <= response.status < 300:
                    raise RegionWorkerError("REGION_WORKER_HTTP", f"{method} {path} returned {response.status}")
                result = await response.json()
        except (aiohttp.ClientError, TimeoutError, ValueError) as exc:
            raise RegionWorkerError("REGION_WORKER_UNAVAILABLE", f"{method} {path} failed") from exc
        if not isinstance(result, dict):
            raise RegionWorkerError("REGION_WORKER_RESPONSE", f"{method} {path} returned invalid response")
        return result

    async def _view(self, name: str, folder: str, kind: str) -> bytes:
        try:
            async with self.session.get(
                self.base + "/view", params={"filename": name, "subfolder": folder, "type": kind}, allow_redirects=False
            ) as response:
                if not 200 <= response.status < 300:
                    raise RegionWorkerError("REGION_WORKER_HTTP", f"GET /view returned {response.status}")
                return await response.read()
        except (aiohttp.ClientError, TimeoutError) as exc:
            raise RegionWorkerError("REGION_WORKER_UNAVAILABLE", "GET /view failed") from exc

    async def ensure_input(self, job: WorkerGraph, data: bytes) -> None:
        name = f"{job.worker_id}.png"
        form = aiohttp.FormData()
        form.add_field("image", data, filename=name, content_type="image/png")
        form.add_field("subfolder", WORKER_FOLDER)
        form.add_field("type", "input")
        form.add_field("overwrite", "false")
        response = await self._json("POST", "/upload/image", data=form)
        # Native Comfy upload returns the existing same-content filename on retry, or a new suffix if it differs.
        if response.get("name") != name or response.get("subfolder") != WORKER_FOLDER:
            raise RegionWorkerError("REGION_WORKER_INPUT_CONFLICT", "worker input path differs")
        if digest(await self._view(name, WORKER_FOLDER, "input")) != job.source_sha256:
            raise RegionWorkerError("REGION_WORKER_INPUT_CONFLICT", "worker input digest differs")

    async def observe(self, job: WorkerGraph) -> tuple[str, dict[str, Any] | None]:
        response = await self._json("GET", f"/history/{job.worker_id}")
        if job.worker_id in response:
            entry = response[job.worker_id]
            if not isinstance(entry, dict) or not isinstance(entry.get("status"), dict):
                raise RegionWorkerError("REGION_WORKER_RESPONSE", "invalid native history")
            self._verify_prompt(job, entry.get("prompt"))
            status = entry["status"]
            if status.get("status_str") == "success" and status.get("completed") is True:
                return "success", entry
            return "failed", entry
        queue = await self._json("GET", "/queue")
        for state, key in [("running", "queue_running"), ("pending", "queue_pending")]:
            rows = queue.get(key)
            if not isinstance(rows, list):
                raise RegionWorkerError("REGION_WORKER_RESPONSE", "invalid native queue")
            for row in rows:
                if isinstance(row, list) and len(row) > 1 and row[1] == job.worker_id:
                    self._verify_prompt(job, row)
                    return state, None
        return "unknown", None

    @staticmethod
    def _verify_prompt(job: WorkerGraph, native_prompt: Any) -> None:
        if not isinstance(native_prompt, list) or len(native_prompt) < 3 or native_prompt[1] != job.worker_id:
            raise RegionWorkerError("REGION_WORKER_ID_CONFLICT", "native prompt identity differs")
        if native_prompt[2] != job.graph:
            raise RegionWorkerError("REGION_WORKER_ID_CONFLICT", "native prompt graph differs from durable provenance")

    async def submit(self, job: WorkerGraph) -> None:
        response = await self._json(
            "POST", "/prompt", json={"prompt": job.graph, "client_id": job.worker_id, "prompt_id": job.worker_id}
        )
        if response.get("prompt_id") != job.worker_id or response.get("node_errors"):
            raise RegionWorkerError("REGION_WORKER_SUBMIT_UNCONFIRMED", "native prompt identity or validation differs")

    async def cancel(self, job: WorkerGraph, state: str) -> None:
        if state == "pending":
            await self._cancel_request(job, "pending")
            state, _ = await self.observe(job)
        if state == "running":
            await self._cancel_request(job, "running")

    async def _cancel_request(self, job: WorkerGraph, state: str) -> None:
        if state not in {"pending", "running"}:
            return
        path = "/queue" if state == "pending" else "/interrupt"
        body = {"delete": [job.worker_id]} if state == "pending" else {"prompt_id": job.worker_id}
        try:
            async with self.session.post(self.base + path, json=body, allow_redirects=False) as response:
                if not 200 <= response.status < 300:
                    raise RegionWorkerError("REGION_WORKER_CANCEL", f"{path} returned {response.status}")
        except (aiohttp.ClientError, TimeoutError) as exc:
            raise RegionWorkerError("REGION_WORKER_CANCEL", f"{path} failed") from exc

    async def artifacts(self, job: WorkerGraph, history: dict[str, Any]) -> tuple[dict[str, bytes], dict[str, str]]:
        outputs = history.get("outputs")
        if not isinstance(outputs, dict):
            raise RegionWorkerError("REGION_WORKER_OUTPUT", "native output map absent")
        masks: dict[str, bytes] = {}
        texts: dict[str, str] = {}
        for node_id, role in job.roles.items():
            output = outputs.get(node_id)
            if not isinstance(output, dict):
                raise RegionWorkerError("REGION_WORKER_OUTPUT", f"missing {role} output")
            if role in MASK_ROLES:
                rows = output.get("images")
                if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
                    raise RegionWorkerError("REGION_WORKER_OUTPUT", f"expected one {role} image")
                ref = rows[0]
                name = ref.get("filename")
                if (
                    not isinstance(name, str)
                    or "/" in name
                    or "\\" in name
                    or not name.startswith(f"{job.worker_id}-{role}")
                    or not name.endswith(".png")
                    or ref.get("type") != "output"
                    or ref.get("subfolder") != WORKER_FOLDER
                ):
                    raise RegionWorkerError("REGION_WORKER_OUTPUT", f"invalid {role} image identity")
                masks[role] = await self._view(name, WORKER_FOLDER, "output")
            elif role in TEXT_ROLES:
                result = output.get("text")
                if not isinstance(result, list) or len(result) != 1 or not isinstance(result[0], str):
                    raise RegionWorkerError("REGION_WORKER_OUTPUT", f"invalid {role} text")
                texts[role] = result[0]
        return masks, texts
