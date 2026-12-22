from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from inpaint_run.adapters.settings import DEFAULT_WORKFLOW
from inpaint_run.application.run import RunRequest
from inpaint_run.domain import workflow
from inpaint_run.domain.admission import GIB, AdmissionPolicy, HostReading
from inpaint_run.domain.history import HistoryEntry


def history_entry(
    *,
    status_str: str = "success",
    completed: bool = True,
    outputs: dict[str, Any] | None = None,
    messages: list[Any] | None = None,
) -> dict[str, Any]:
    return {
        "status": {"status_str": status_str, "completed": completed, "messages": messages or []},
        "outputs": outputs or {},
    }


def done(node_id: str) -> dict[str, Any]:
    image = {"filename": "r.png", "subfolder": "s", "type": "output"}
    return history_entry(outputs={node_id: {"images": [image]}})


class FakeClient:
    """In-memory ComfyPort; histories are raw dicts parsed the way the HTTP adapter does."""

    def __init__(
        self,
        info: dict[str, Any],
        histories: list[dict[str, Any] | None],
        payload: bytes = b"PNGDATA",
    ):
        self.info, self.histories, self.payload = info, list(histories), payload
        self.submitted: dict[str, Any] | None = None
        self.uploads: list[str] = []
        self.downloads: list[tuple[str, str, str]] = []

    def object_info(self) -> dict[str, Any]:
        return self.info

    def upload_image(self, path: str, *, name: str) -> str:
        self.uploads.append(name)
        return f"srv-{name}"

    def submit(self, graph: dict[str, Any]) -> str:
        self.submitted = graph
        return "pid1"

    def history(self, prompt_id: str) -> HistoryEntry | None:
        raw = self.histories.pop(0) if len(self.histories) > 1 else self.histories[0]
        return None if raw is None else HistoryEntry.model_validate(raw)

    def download(self, filename: str, subfolder: str, kind: str) -> bytes:
        self.downloads.append((filename, subfolder, kind))
        return self.payload


@pytest.fixture
def graph() -> workflow.Graph:
    return workflow.load_graph(DEFAULT_WORKFLOW)


@pytest.fixture
def make_object_info(graph: workflow.Graph) -> Callable[..., dict[str, Any]]:
    """Build an /object_info body that satisfies the shipped graph, minus what is dropped."""

    def build(*, drop_class: str | None = None, drop_model: str | None = None) -> dict[str, Any]:
        info: dict[str, Any] = {
            n["class_type"]: {"input": {"required": {}}} for n in graph.values()
        }
        for req in workflow.required_models(graph):
            files = [req.filename] if req.filename != drop_model else ["other.safetensors"]
            info[req.class_type]["input"]["required"][req.field] = [files]
        if drop_class:
            del info[drop_class]
        return info

    return build


@pytest.fixture
def make_request(tmp_path: Path) -> Callable[..., RunRequest]:
    def build(**kw: Any) -> RunRequest:
        (tmp_path / "a.png").write_bytes(b"x")
        (tmp_path / "m.png").write_bytes(b"y")
        return RunRequest(
            tmp_path / "a.png", tmp_path / "m.png", "a red scarf", tmp_path / "out" / "r.png", **kw
        )

    return build


# Helpers reach tests as fixtures, so no test imports conftest or edits sys.path.
@pytest.fixture(name="FakeClient")
def _fake_client() -> type[FakeClient]:
    return FakeClient


@pytest.fixture(name="history_entry")
def _history_entry() -> Callable[..., dict[str, Any]]:
    return history_entry


@pytest.fixture(name="done")
def _done() -> Callable[[str], dict[str, Any]]:
    return done


class FakeProbe:
    """HostProbe returning a fixed reading, or failing like an unreadable source."""

    def __init__(self, reading: HostReading | None = None, error: Exception | None = None):
        self.reading, self.error, self.calls = reading, error, 0

    def read(self, volume: str) -> HostReading:
        self.calls += 1
        if self.error is not None:
            raise self.error
        assert self.reading is not None
        return self.reading


def reading(*, virtual_gib: float = 30.0, volume_gib: float = 20.0) -> HostReading:
    return HostReading(
        free_virtual_bytes=int(virtual_gib * GIB),
        volume="I:",
        volume_free_bytes=int(volume_gib * GIB),
        observed_at=datetime(2026, 12, 22, 12, 0, 5, tzinfo=UTC),
    )


@pytest.fixture
def policy() -> AdmissionPolicy:
    return AdmissionPolicy(
        volume="I:", min_free_virtual_bytes=12 * GIB, min_volume_free_bytes=6 * GIB
    )


@pytest.fixture
def ok_probe() -> FakeProbe:
    return FakeProbe(reading())


@pytest.fixture(name="FakeProbe")
def _fake_probe() -> type[FakeProbe]:
    return FakeProbe


@pytest.fixture(name="reading")
def _reading() -> Callable[..., HostReading]:
    return reading
