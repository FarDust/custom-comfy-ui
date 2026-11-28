from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from typer.testing import CliRunner

from inpaint_run.adapters.http_client import HttpComfyClient
from inpaint_run.adapters.settings import DEFAULT_WORKFLOW
from inpaint_run.application.run import RunRequest, run, wait_for_outputs
from inpaint_run.cli.main import app
from inpaint_run.domain import preflight, workflow
from inpaint_run.domain.errors import (
    ExecutionError,
    MissingDependencyError,
    ServerError,
    WorkflowError,
)


@pytest.fixture
def graph() -> workflow.Graph:
    return workflow.load_graph(DEFAULT_WORKFLOW)


def object_info(graph: workflow.Graph, *, drop_class: str | None = None, drop_model: str | None = None):
    info: dict[str, Any] = {n["class_type"]: {"input": {"required": {}}} for n in graph.values()}
    for req in workflow.required_models(graph):
        files = [req.filename] if req.filename != drop_model else ["other.safetensors"]
        info[req.class_type]["input"]["required"][req.field] = [files]
    if drop_class:
        del info[drop_class]
    return info


class FakeClient:
    def __init__(self, info, histories):
        self.info, self.histories, self.submitted = info, list(histories), None
        self.uploads: list[str] = []

    def object_info(self):
        return self.info

    def upload_image(self, path, *, name):
        self.uploads.append(name)
        return f"srv-{name}"

    def submit(self, graph):
        self.submitted = graph
        return "pid1"

    def history(self, prompt_id):
        return self.histories.pop(0) if len(self.histories) > 1 else self.histories[0]

    def download(self, filename, subfolder, kind):
        return b"PNGDATA"


def done(node_id: str) -> dict[str, Any]:
    return {
        "status": {"status_str": "success", "completed": True},
        "outputs": {node_id: {"images": [{"filename": "r.png", "subfolder": "s", "type": "output"}]}},
    }


def request(tmp_path: Path, **kw) -> RunRequest:
    (tmp_path / "a.png").write_bytes(b"x")
    (tmp_path / "m.png").write_bytes(b"y")
    return RunRequest(tmp_path / "a.png", tmp_path / "m.png", "a red scarf", tmp_path / "out" / "r.png", **kw)


# --- graph injection -------------------------------------------------------------------------


def test_shipped_workflow_links_resolve(graph):
    for node_id, node in graph.items():
        for value in node["inputs"].values():
            if isinstance(value, list):
                assert value[0] in graph, f"node {node_id} links to missing node {value[0]}"


def test_inject_sets_inputs_and_leaves_original_untouched(graph):
    before = json.dumps(graph, sort_keys=True)
    out = workflow.inject(graph, image_name="i.png", mask_name="m.png", prompt="hat", seed=7)
    assert out[workflow.find_node(out, workflow.TITLE_IMAGE)]["inputs"]["image"] == "i.png"
    assert out[workflow.find_node(out, workflow.TITLE_MASK)]["inputs"]["image"] == "m.png"
    assert out[workflow.find_node(out, workflow.TITLE_PROMPT)]["inputs"]["text"] == "hat"
    assert out[workflow.find_node(out, workflow.TITLE_SAMPLER)]["inputs"]["seed"] == 7
    assert json.dumps(graph, sort_keys=True) == before


def test_inject_override_and_unknown_override(graph):
    out = workflow.inject(graph, image_name="i", mask_name="m", prompt="p", seed=1,
                          overrides={"Sampler": {"steps": 30}})
    assert out[workflow.find_node(out, "Sampler")]["inputs"]["steps"] == 30
    with pytest.raises(WorkflowError, match="no input 'nope'"):
        workflow.inject(graph, image_name="i", mask_name="m", prompt="p", seed=1,
                        overrides={"Sampler": {"nope": 1}})


def test_inject_rejects_blank_prompt(graph):
    with pytest.raises(WorkflowError, match="prompt"):
        workflow.inject(graph, image_name="i", mask_name="m", prompt="  ", seed=1)


def test_missing_and_duplicate_title(graph):
    del graph[workflow.find_node(graph, "Sampler")]
    with pytest.raises(WorkflowError, match="'Sampler'"):
        workflow.validate_graph(graph)
    graph2 = workflow.load_graph(DEFAULT_WORKFLOW)
    graph2["99"] = json.loads(json.dumps(graph2[workflow.find_node(graph2, "Crop")]))
    with pytest.raises(WorkflowError, match="'Crop'"):
        workflow.validate_graph(graph2)


def test_ui_format_workflow_is_rejected(tmp_path):
    p = tmp_path / "ui.json"
    p.write_text(json.dumps({"nodes": [], "links": []}))
    with pytest.raises(WorkflowError, match="class_type"):
        workflow.load_graph(p)


# --- preflight -------------------------------------------------------------------------------


def test_preflight_ok(graph):
    preflight.check(graph, object_info(graph))


def test_preflight_missing_node_class(graph):
    with pytest.raises(MissingDependencyError, match="InpaintCropImproved"):
        preflight.check(graph, object_info(graph, drop_class="InpaintCropImproved"))


def test_preflight_missing_model(graph):
    with pytest.raises(MissingDependencyError, match="flux1-fill-dev.safetensors"):
        preflight.check(graph, object_info(graph, drop_model="flux1-fill-dev.safetensors"))


def test_preflight_malformed_object_info(graph):
    info = object_info(graph)
    info["VAELoader"] = {"input": {}}
    with pytest.raises(ServerError, match="VAELoader.vae_name"):
        preflight.check(graph, info)


# --- run use case ----------------------------------------------------------------------------


def test_run_success_writes_result(graph, tmp_path):
    save = workflow.save_node_id(graph)
    client = FakeClient(object_info(graph), [None, {"status": {}, "outputs": {}}, done(save)])
    out = run(client, graph, request(tmp_path, seed=3), timeout_s=10, poll_s=0, sleep=lambda _: None)
    assert out.read_bytes() == b"PNGDATA"
    sampler = client.submitted[workflow.find_node(client.submitted, "Sampler")]["inputs"]
    assert sampler["seed"] == 3
    assert client.uploads == ["a.png", "mask-m.png"]


def test_run_stops_before_upload_when_model_missing(graph, tmp_path):
    client = FakeClient(object_info(graph, drop_model="ae.safetensors"), [done("15")])
    with pytest.raises(MissingDependencyError):
        run(client, graph, request(tmp_path), timeout_s=1, poll_s=0)
    assert client.uploads == [] and client.submitted is None


def test_wait_times_out_without_outputs():
    ticks = iter(range(0, 100, 5))
    client = FakeClient({}, [None])
    with pytest.raises(ExecutionError, match="no history outputs"):
        wait_for_outputs(client, "p", timeout_s=10, poll_s=0, clock=lambda: next(ticks), sleep=lambda _: None)


def test_wait_reports_execution_error():
    entry = {"status": {"status_str": "error", "messages": [
        ["execution_error", {"node_type": "UNETLoader", "node_id": "1", "exception_message": "oom"}]]}}
    with pytest.raises(ExecutionError, match="UNETLoader.*oom"):
        wait_for_outputs(FakeClient({}, [entry]), "p", timeout_s=5, poll_s=0, sleep=lambda _: None)


def test_wait_completed_without_outputs():
    with pytest.raises(ExecutionError, match="without outputs"):
        wait_for_outputs(FakeClient({}, [{"status": {"completed": True}, "outputs": {}}]), "p",
                         timeout_s=5, poll_s=0, sleep=lambda _: None)


def test_run_fails_when_result_node_has_no_images(graph, tmp_path):
    client = FakeClient(object_info(graph), [{"status": {"completed": True}, "outputs": {"3": {}}}])
    with pytest.raises(ExecutionError, match="no images"):
        run(client, graph, request(tmp_path), timeout_s=1, poll_s=0, sleep=lambda _: None)
    assert not (tmp_path / "out").exists()


# --- HTTP adapter and CLI --------------------------------------------------------------------

BASE = "http://comfy.test"


@respx.mock
def test_http_server_error_is_explicit():
    respx.get(f"{BASE}/object_info").mock(return_value=httpx.Response(500, text="boom"))
    with pytest.raises(ServerError, match="500"):
        HttpComfyClient(BASE).object_info()


@respx.mock
def test_http_submit_rejects_node_errors():
    respx.post(f"{BASE}/prompt").mock(
        return_value=httpx.Response(200, json={"prompt_id": "x", "node_errors": {"6": {"x": 1}}}))
    with pytest.raises(ServerError, match="rejected"):
        HttpComfyClient(BASE).submit({})


@respx.mock
def test_http_submit_missing_prompt_id():
    respx.post(f"{BASE}/prompt").mock(return_value=httpx.Response(200, json={}))
    with pytest.raises(ServerError, match="prompt_id"):
        HttpComfyClient(BASE).submit({})


@respx.mock
def test_http_connection_failure():
    respx.get(f"{BASE}/object_info").mock(side_effect=httpx.ConnectError("refused"))
    with pytest.raises(ServerError, match="failed"):
        HttpComfyClient(BASE).object_info()


@respx.mock
def test_http_history_absent_is_none():
    respx.get(f"{BASE}/history/p").mock(return_value=httpx.Response(200, json={}))
    assert HttpComfyClient(BASE).history("p") is None


def test_cli_requires_url(monkeypatch, tmp_path):
    monkeypatch.delenv("INPAINT_COMFYUI_URL", raising=False)
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(app, ["check"])
    assert result.exit_code == 2


@respx.mock
def test_cli_check_reports_missing_node(monkeypatch, tmp_path, graph):
    monkeypatch.setenv("INPAINT_COMFYUI_URL", BASE)
    monkeypatch.chdir(tmp_path)
    respx.get(f"{BASE}/object_info").mock(
        return_value=httpx.Response(200, json=object_info(graph, drop_class="InpaintStitchImproved")))
    result = CliRunner().invoke(app, ["check"])
    assert result.exit_code == 1
