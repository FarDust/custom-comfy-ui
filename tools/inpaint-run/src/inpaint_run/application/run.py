"""Use case: preflight, inject, submit, wait on the history entry, download."""

from __future__ import annotations

import random
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from inpaint_run.domain import preflight, workflow
from inpaint_run.domain.errors import ExecutionError, ServerError
from inpaint_run.domain.ports import ComfyPort


@dataclass(frozen=True)
class RunRequest:
    image: Path
    mask: Path
    prompt: str
    output: Path
    seed: int | None = None
    overrides: dict[str, dict[str, Any]] | None = None


def _error_text(status: dict[str, Any]) -> str:
    for kind, payload in status.get("messages", []):
        if kind == "execution_error":
            return (
                f"{payload.get('node_type')} (node {payload.get('node_id')}): "
                f"{payload.get('exception_message')}"
            )
    return "no execution_error message in history"


def wait_for_outputs(
    client: ComfyPort,
    prompt_id: str,
    *,
    timeout_s: float,
    poll_s: float,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Return the history entry once it carries outputs; fail on error or timeout."""
    deadline = clock() + timeout_s
    while True:
        entry = client.history(prompt_id)
        if entry is not None:
            status = entry.get("status", {})
            if status.get("status_str") == "error":
                raise ExecutionError(f"prompt {prompt_id} failed: {_error_text(status)}")
            if entry.get("outputs"):
                return entry
            if status.get("completed") is True:
                raise ExecutionError(f"prompt {prompt_id} completed without outputs")
        if clock() >= deadline:
            raise ExecutionError(
                f"prompt {prompt_id} produced no history outputs within {timeout_s:.0f}s"
            )
        sleep(poll_s)


def run(
    client: ComfyPort,
    graph: workflow.Graph,
    req: RunRequest,
    *,
    timeout_s: float,
    poll_s: float,
    sleep: Callable[[float], None] = time.sleep,
) -> Path:
    preflight.check(graph, client.object_info())
    image_name = client.upload_image(str(req.image), name=req.image.name)
    mask_name = client.upload_image(str(req.mask), name=f"mask-{req.mask.name}")
    seed = req.seed if req.seed is not None else random.SystemRandom().randrange(2**32)
    prepared = workflow.inject(
        graph,
        image_name=image_name,
        mask_name=mask_name,
        prompt=req.prompt,
        seed=seed,
        overrides=req.overrides,
    )
    prompt_id = client.submit(prepared)
    entry = wait_for_outputs(client, prompt_id, timeout_s=timeout_s, poll_s=poll_s, sleep=sleep)
    images = entry["outputs"].get(workflow.save_node_id(prepared), {}).get("images")
    if not images:
        raise ExecutionError(f"prompt {prompt_id} history has no images from the Result node")
    first = images[0]
    try:
        data = client.download(first["filename"], first.get("subfolder", ""), first.get("type", "output"))
    except KeyError as exc:
        raise ServerError(f"history image entry lacks {exc}") from exc
    if not data:
        raise ServerError("downloaded result is empty")
    req.output.parent.mkdir(parents=True, exist_ok=True)
    req.output.write_bytes(data)
    return req.output
