"""Use case: preflight, inject, submit, wait on the history entry, download."""

from __future__ import annotations

import random
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from inpaint_run.domain import admission, preflight, workflow
from inpaint_run.domain.errors import ExecutionError, ServerError
from inpaint_run.domain.history import HistoryEntry, HistoryStatus
from inpaint_run.domain.ports import ComfyPort


@dataclass(frozen=True)
class RunRequest:
    image: Path
    mask: Path
    prompt: str
    output: Path
    seed: int | None = None
    overrides: dict[str, dict[str, Any]] | None = None


@dataclass(frozen=True)
class RunResult:
    output: Path
    seed: int
    prompt_id: str


def _error_text(status: HistoryStatus) -> str:
    for kind, payload in status.messages:
        if kind == "execution_error":
            # Diagnostic only: report whichever fields the server supplied.
            return (
                f"{payload.get('node_type', '?')} (node {payload.get('node_id', '?')}): "
                f"{payload.get('exception_message', '?')}"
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
) -> HistoryEntry:
    """Return the history entry once it carries outputs; fail on error or timeout."""
    deadline = clock() + timeout_s
    while True:
        entry = client.history(prompt_id)
        if entry is not None:
            if entry.status.status_str == "error":
                raise ExecutionError(f"prompt {prompt_id} failed: {_error_text(entry.status)}")
            if entry.outputs:
                return entry
            if entry.status.completed:
                raise ExecutionError(f"prompt {prompt_id} completed without outputs")
        if clock() >= deadline:
            raise ExecutionError(
                f"prompt {prompt_id} produced no history outputs within {timeout_s:.0f}s"
            )
        sleep(poll_s)


def _new_token() -> str:
    return uuid.uuid4().hex[:12]


def run(
    client: ComfyPort,
    graph: workflow.Graph,
    req: RunRequest,
    *,
    timeout_s: float,
    poll_s: float,
    probe: admission.HostProbe,
    policy: admission.AdmissionPolicy,
    sleep: Callable[[float], None] = time.sleep,
    token: Callable[[], str] = _new_token,
) -> RunResult:
    # Admit before any server call: a refused job touches neither ComfyUI nor the volume.
    # As decided in docs/adr/comfyui_commit_admission_adr.md.
    admission.admit(probe, policy)
    preflight.check(graph, client.object_info())
    # Per-run names: ComfyUI's input folder is shared and uploads overwrite.
    run_token = token()
    image_name = client.upload_image(str(req.image), name=f"inpaint-{run_token}-{req.image.name}")
    mask_name = client.upload_image(str(req.mask), name=f"inpaint-{run_token}-mask-{req.mask.name}")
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
    save_id = workflow.save_node_id(prepared)
    node = entry.outputs.get(save_id)
    if node is None or not node.images:
        raise ExecutionError(f"prompt {prompt_id} history has no images from the Result node")
    first = node.images[0]
    data = client.download(first.filename, first.subfolder, first.type)
    if not data:
        raise ServerError(f"downloaded result {first.filename!r} is empty")
    req.output.parent.mkdir(parents=True, exist_ok=True)
    req.output.write_bytes(data)
    return RunResult(output=req.output, seed=seed, prompt_id=prompt_id)
