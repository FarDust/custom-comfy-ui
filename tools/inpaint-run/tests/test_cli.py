"""CLI exit codes and end-to-end wiring through the real HTTP adapter on a mock transport."""

from __future__ import annotations

import json

import httpx
import pytest
from typer.testing import CliRunner

from inpaint_run.adapters.http_client import HttpComfyClient
from inpaint_run.cli import main
from inpaint_run.domain import workflow

BASE = "http://comfy.test"


@pytest.fixture(autouse=True)
def _admitting_host(monkeypatch, ok_probe):
    """CLI tests never read the real host; admission tests replace this probe."""
    monkeypatch.setattr(main, "WindowsHostProbe", lambda: ok_probe)


def use_transport(monkeypatch, handler) -> None:
    """Patch the adapter constructor where the CLI composition root reads it."""

    def build(base_url: str, *, timeout_s: float) -> HttpComfyClient:
        transport = httpx.MockTransport(handler)
        return HttpComfyClient(base_url, http=httpx.Client(base_url=BASE, transport=transport))

    monkeypatch.setattr(main, "HttpComfyClient", build)


def test_cli_requires_url(monkeypatch, tmp_path):
    monkeypatch.delenv("INPAINT_COMFYUI_URL", raising=False)
    monkeypatch.chdir(tmp_path)
    assert CliRunner().invoke(main.app, ["check"]).exit_code == 2


def test_cli_check_reports_missing_node(monkeypatch, tmp_path, make_object_info):
    monkeypatch.setenv("INPAINT_COMFYUI_URL", BASE)
    monkeypatch.chdir(tmp_path)
    info = make_object_info(drop_class="InpaintStitchImproved")
    use_transport(monkeypatch, lambda request: httpx.Response(200, json=info))
    result = CliRunner().invoke(main.app, ["check"])
    assert result.exit_code == 1 and "InpaintStitchImproved" in result.output


def test_cli_check_ok(monkeypatch, tmp_path, make_object_info):
    monkeypatch.setenv("INPAINT_COMFYUI_URL", BASE)
    monkeypatch.chdir(tmp_path)
    info = make_object_info()
    use_transport(monkeypatch, lambda request: httpx.Response(200, json=info))
    result = CliRunner().invoke(main.app, ["check"])
    assert result.exit_code == 0 and result.stdout.strip() == "ok"


def _server(graph, info, history_body, image: bytes):
    save = workflow.save_node_id(graph)
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/object_info":
            return httpx.Response(200, json=info)
        if path == "/upload/image":
            return httpx.Response(
                200, json={"name": f"up-{len(seen)}.png", "subfolder": "", "type": "input"}
            )
        if path == "/prompt":
            seen["prompt"] = json.loads(request.content)["prompt"]
            return httpx.Response(200, json={"prompt_id": "pid", "number": 0, "node_errors": {}})
        if path == "/history/pid":
            return httpx.Response(200, json=history_body(save))
        if path == "/view":
            return httpx.Response(200, content=image)
        return httpx.Response(404)

    return handler, seen


def _done(save: str) -> dict:
    image = {"filename": "res.png", "subfolder": "inpaint-run", "type": "output"}
    status = {"status_str": "success", "completed": True, "messages": []}
    return {"pid": {"status": status, "outputs": {save: {"images": [image]}}}}


def _args(tmp_path):
    (tmp_path / "a.png").write_bytes(b"x")
    (tmp_path / "m.png").write_bytes(b"y")
    return [
        "run",
        str(tmp_path / "a.png"),
        str(tmp_path / "m.png"),
        "-p",
        "scarf",
        "-o",
        str(tmp_path / "out.png"),
        "--seed",
        "5",
    ]


def test_cli_run_writes_downloaded_result(monkeypatch, tmp_path, graph, make_object_info):
    monkeypatch.setenv("INPAINT_COMFYUI_URL", BASE)
    monkeypatch.setenv("INPAINT_POLL_INTERVAL_S", "0.01")
    monkeypatch.chdir(tmp_path)
    handler, seen = _server(graph, make_object_info(), _done, b"PNG")
    use_transport(monkeypatch, handler)
    result = CliRunner().invoke(main.app, _args(tmp_path))
    assert result.exit_code == 0, result.output
    assert (tmp_path / "out.png").read_bytes() == b"PNG"
    assert result.stdout.strip() == str(tmp_path / "out.png")
    assert "seed 5" in result.stderr
    assert seen["prompt"][workflow.find_node(graph, "Sampler")]["inputs"]["seed"] == 5


def test_cli_run_malformed_history_fails(monkeypatch, tmp_path, graph, make_object_info):
    monkeypatch.setenv("INPAINT_COMFYUI_URL", BASE)
    monkeypatch.chdir(tmp_path)
    handler, _ = _server(graph, make_object_info(), lambda save: {"pid": {"outputs": []}}, b"PNG")
    use_transport(monkeypatch, handler)
    result = CliRunner().invoke(main.app, _args(tmp_path))
    assert result.exit_code == 1 and "malformed" in result.output
    assert not (tmp_path / "out.png").exists()


def test_cli_run_empty_download_fails(monkeypatch, tmp_path, graph, make_object_info):
    monkeypatch.setenv("INPAINT_COMFYUI_URL", BASE)
    monkeypatch.chdir(tmp_path)
    handler, _ = _server(graph, make_object_info(), _done, b"")
    use_transport(monkeypatch, handler)
    result = CliRunner().invoke(main.app, _args(tmp_path))
    assert result.exit_code == 1 and "empty" in result.output
    assert not (tmp_path / "out.png").exists()


def _probe(monkeypatch, probe) -> None:
    monkeypatch.setattr(main, "WindowsHostProbe", lambda: probe)


def test_cli_admit_refused_exits_3_with_reading(monkeypatch, tmp_path, FakeProbe, reading):
    monkeypatch.setenv("INPAINT_COMFYUI_URL", BASE)
    monkeypatch.chdir(tmp_path)
    _probe(monkeypatch, FakeProbe(reading(virtual_gib=5.0)))
    result = CliRunner().invoke(main.app, ["admit"])
    assert result.exit_code == 3 and "5.00 GiB < 12.00 GiB" in result.output


def test_cli_admit_ok_prints_reading(monkeypatch, tmp_path, FakeProbe, reading):
    monkeypatch.setenv("INPAINT_COMFYUI_URL", BASE)
    monkeypatch.chdir(tmp_path)
    _probe(monkeypatch, FakeProbe(reading()))
    result = CliRunner().invoke(main.app, ["admit"])
    assert result.exit_code == 0 and "admitted at 2026-12-22T12:00:05Z" in result.stdout


def test_cli_admit_needs_no_comfyui_url(monkeypatch, tmp_path, FakeProbe, reading):
    monkeypatch.delenv("INPAINT_COMFYUI_URL", raising=False)
    monkeypatch.chdir(tmp_path)
    _probe(monkeypatch, FakeProbe(reading()))
    result = CliRunner().invoke(main.app, ["admit"])
    assert result.exit_code == 0 and "admitted at" in result.stdout


def test_cli_admit_unreadable_source_exits_1(monkeypatch, tmp_path, FakeProbe):
    from inpaint_run.domain.errors import AdmissionSourceError

    monkeypatch.setenv("INPAINT_COMFYUI_URL", BASE)
    monkeypatch.chdir(tmp_path)
    _probe(monkeypatch, FakeProbe(error=AdmissionSourceError("WMI down")))
    result = CliRunner().invoke(main.app, ["admit"])
    assert result.exit_code == 1 and "WMI down" in result.output


def test_cli_run_refused_exits_3_before_any_request(monkeypatch, tmp_path, FakeProbe, reading):
    monkeypatch.setenv("INPAINT_COMFYUI_URL", BASE)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "a.png").write_bytes(b"x")
    (tmp_path / "m.png").write_bytes(b"y")
    seen = []
    use_transport(monkeypatch, lambda request: seen.append(request) or httpx.Response(500))
    _probe(monkeypatch, FakeProbe(reading(volume_gib=0.4)))
    result = CliRunner().invoke(main.app, ["run", "a.png", "m.png", "-p", "scarf"])
    assert result.exit_code == 3 and "admission refused" in result.output and seen == []
