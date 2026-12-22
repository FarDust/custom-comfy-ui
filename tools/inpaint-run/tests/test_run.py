from __future__ import annotations

import pytest

from inpaint_run.application.run import run, wait_for_outputs
from inpaint_run.domain import workflow
from inpaint_run.domain.errors import (
    AdmissionRefusedError,
    AdmissionSourceError,
    ExecutionError,
    MissingDependencyError,
    ServerError,
)

_PROBE = _POLICY = None


@pytest.fixture(autouse=True)
def _admitting(ok_probe, policy):
    """Every test in this module runs on an admitting host unless it overrides the probe."""
    global _PROBE, _POLICY
    _PROBE, _POLICY = ok_probe, policy


def _run(client, graph, req, probe=None):
    return run(
        client,
        graph,
        req,
        timeout_s=10,
        poll_s=0,
        probe=probe or _PROBE,
        policy=_POLICY,
        sleep=lambda _: None,
        token=lambda: "tok",
    )


def test_run_success_writes_result(graph, make_object_info, make_request, FakeClient, done):
    client = FakeClient(make_object_info(), [None, done(workflow.save_node_id(graph))])
    result = _run(client, graph, make_request(seed=3))
    assert result.output.read_bytes() == b"PNGDATA"
    assert (result.seed, result.prompt_id) == (3, "pid1")
    submitted = client.submitted
    assert submitted[workflow.find_node(submitted, "Sampler")]["inputs"]["seed"] == 3
    assert client.uploads == ["inpaint-tok-a.png", "inpaint-tok-mask-m.png"]
    image = submitted[workflow.find_node(submitted, "Input Image")]["inputs"]["image"]
    assert image == "srv-inpaint-tok-a.png"
    assert client.downloads == [("r.png", "s", "output")]


def test_run_reports_random_seed(graph, make_object_info, make_request, FakeClient, done):
    client = FakeClient(make_object_info(), [done(workflow.save_node_id(graph))])
    result = _run(client, graph, make_request())
    sampler = client.submitted[workflow.find_node(client.submitted, "Sampler")]["inputs"]
    assert result.seed == sampler["seed"] and 0 <= result.seed < 2**32


def test_run_upload_names_differ_per_run(graph, make_object_info, make_request, FakeClient, done):
    names = []
    for _ in range(2):
        client = FakeClient(make_object_info(), [done(workflow.save_node_id(graph))])
        run(
            client,
            graph,
            make_request(),
            timeout_s=1,
            poll_s=0,
            probe=_PROBE,
            policy=_POLICY,
            sleep=lambda _: None,
        )
        names.append(client.uploads[0])
    assert names[0] != names[1]


def test_run_stops_before_upload_when_model_missing(
    graph, make_object_info, make_request, FakeClient, done
):
    client = FakeClient(make_object_info(drop_model="ae.safetensors"), [done("15")])
    with pytest.raises(MissingDependencyError, match="ae.safetensors"):
        _run(client, graph, make_request())
    assert client.uploads == [] and client.submitted is None


def test_run_stops_before_upload_when_node_missing(
    graph, make_object_info, make_request, FakeClient, done
):
    client = FakeClient(make_object_info(drop_class="InpaintStitchImproved"), [done("15")])
    with pytest.raises(MissingDependencyError, match="InpaintStitchImproved"):
        _run(client, graph, make_request())
    assert client.uploads == [] and client.submitted is None


def test_run_fails_when_result_node_has_no_images(
    graph, make_object_info, make_request, tmp_path, FakeClient, history_entry
):
    client = FakeClient(make_object_info(), [history_entry(outputs={"3": {}})])
    with pytest.raises(ExecutionError, match="no images"):
        _run(client, graph, make_request())
    assert not (tmp_path / "out").exists()


def test_run_fails_on_empty_download(
    graph, make_object_info, make_request, tmp_path, FakeClient, done
):
    client = FakeClient(make_object_info(), [done(workflow.save_node_id(graph))], payload=b"")
    with pytest.raises(ServerError, match="empty"):
        _run(client, graph, make_request())
    assert not (tmp_path / "out").exists()


def test_wait_times_out_without_outputs(FakeClient):
    ticks = iter(range(0, 100, 5))
    with pytest.raises(ExecutionError, match="no history outputs"):
        wait_for_outputs(
            FakeClient({}, [None]),
            "p",
            timeout_s=10,
            poll_s=0,
            clock=lambda: next(ticks),
            sleep=lambda _: None,
        )


def test_wait_reports_execution_error(FakeClient, history_entry):
    error = {"node_type": "UNETLoader", "node_id": "1", "exception_message": "oom"}
    entry = history_entry(status_str="error", messages=[["execution_error", error]])
    with pytest.raises(ExecutionError, match="UNETLoader.*oom"):
        wait_for_outputs(FakeClient({}, [entry]), "p", timeout_s=5, poll_s=0, sleep=lambda _: None)


def test_wait_completed_without_outputs(FakeClient, history_entry):
    with pytest.raises(ExecutionError, match="without outputs"):
        wait_for_outputs(
            FakeClient({}, [history_entry()]), "p", timeout_s=5, poll_s=0, sleep=lambda _: None
        )


def test_run_refused_below_commit_headroom_touches_nothing(
    graph, make_object_info, make_request, FakeClient, FakeProbe, reading
):
    client = FakeClient(make_object_info(), [None])
    with pytest.raises(AdmissionRefusedError, match="2026-12-22T12:00:05Z.*FreeVirtualMemory"):
        _run(client, graph, make_request(), FakeProbe(reading(virtual_gib=7.2)))
    assert client.uploads == [] and client.submitted is None


def test_run_refused_when_volume_nearly_full(
    graph, make_object_info, make_request, FakeClient, FakeProbe, reading
):
    client = FakeClient(make_object_info(), [None])
    with pytest.raises(AdmissionRefusedError, match=r"I: free 0\.42 GiB < 6\.00 GiB"):
        _run(client, graph, make_request(), FakeProbe(reading(volume_gib=0.42)))
    assert client.uploads == [] and client.submitted is None


def test_run_unreadable_source_is_explicit_not_admitted(
    graph, make_object_info, make_request, FakeClient, FakeProbe
):
    client = FakeClient(make_object_info(), [None])
    probe = FakeProbe(error=AdmissionSourceError("WMI query failed"))
    with pytest.raises(AdmissionSourceError, match="WMI query failed"):
        _run(client, graph, make_request(), probe)
    assert client.uploads == [] and client.submitted is None
