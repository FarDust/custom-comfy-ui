"""ComfyUI private automatic-region node. Disabled unless the operator wires the private worker."""

from __future__ import annotations

import logging
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp
from pydantic_settings import BaseSettings, SettingsConfigDict

from .contract import RegionWorkerError, WorkerGraph
from .service import DispatchJournal, RegionExecutor
from .transport import NativeWorker

LOG = logging.getLogger(__name__)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="COMFY_REGION_WORKER_")
    url: str = ""
    timeout_s: int = 3600


def worker_settings(input_root: Path) -> tuple[str, Path, int]:
    try:
        settings = Settings()
    except ValueError as exc:
        raise RegionWorkerError("REGION_WORKER_DISABLED", "invalid worker settings") from exc
    raw = settings.url
    url = urlsplit(raw)
    # Deployment guarantees isolation via a dedicated, attachable-to-no-public-edge overlay.
    if (
        url.scheme != "http"
        or url.hostname != "comfy-region-cpu"
        or url.username
        or url.password
        or url.path not in ("", "/")
        or url.query
        or url.fragment
        or url.port != 8188
    ):
        raise RegionWorkerError("REGION_WORKER_DISABLED", "private CPU worker is not configured")
    timeout = settings.timeout_s
    if timeout <= 0:
        raise RegionWorkerError("REGION_WORKER_DISABLED", "invalid worker timeout")
    return raw.rstrip("/"), input_root / ".private-region-dispatch", timeout


def read_source(input_root: Path, source_name: str) -> bytes:
    try:
        root = input_root.resolve(strict=True)
        path = (root / source_name).resolve(strict=True)
        if not path.is_relative_to(root) or not path.is_file():
            raise ValueError("source outside input root")
        return path.read_bytes()
    except (OSError, ValueError) as exc:
        raise RegionWorkerError("REGION_WORKER_INPUT_CONFLICT", "canonical input is unavailable") from exc


class PrivateAutomaticRegionWorker:
    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "graph_json": ("STRING", {"multiline": True}),
                "roles_json": ("STRING", {"multiline": False}),
                "source_name": ("STRING", {"multiline": False}),
                "source_sha256": ("STRING", {"multiline": False}),
                "worker_id": ("STRING", {"multiline": False}),
            }
        }

    RETURN_TYPES = ("MASK", "MASK", "STRING", "STRING", "STRING")
    RETURN_NAMES = ("used", "protected", "status", "verdict", "margin")
    FUNCTION = "execute"
    CATEGORY = "image/inpainting"

    async def execute(self, graph_json: str, roles_json: str, source_name: str, source_sha256: str, worker_id: str):
        import folder_paths
        import numpy as np
        import torch
        from comfy.model_management import InterruptProcessingException, throw_exception_if_processing_interrupted

        job = WorkerGraph.parse(graph_json, roles_json, source_name, source_sha256, worker_id)
        root = Path(folder_paths.get_input_directory())
        url, journal_root, timeout = worker_settings(root)
        source = read_source(root, source_name)
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60), trust_env=False) as session:
            executor = RegionExecutor(NativeWorker(url, session), DispatchJournal(journal_root))
            result = await executor.run(
                job, source, throw_exception_if_processing_interrupted, timeout, InterruptProcessingException
            )

        # Canonical Comfy SaveImage re-encodes these exact binary pixels; app verification still checks final mask bytes.
        def tensor(image):
            return torch.from_numpy(np.array(image, dtype=np.float32) / 255.0).unsqueeze(0)

        LOG.info(
            "Private region worker verified worker_id=%s source_sha256=%s mask_sha256=%s protected_sha256=%s",
            worker_id,
            source_sha256,
            result.mask_sha256,
            result.protected_sha256,
        )
        return tensor(result.used), tensor(result.protected), result.status, result.verdict, result.margin


NODE_CLASS_MAPPINGS = {"FarDustPrivateAutomaticRegion": PrivateAutomaticRegionWorker}
NODE_DISPLAY_NAME_MAPPINGS = {"FarDustPrivateAutomaticRegion": "Private automatic region worker"}
