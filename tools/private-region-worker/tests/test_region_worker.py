from __future__ import annotations

import asyncio
import io
import json
from pathlib import Path
from uuid import uuid4

import pytest
from PIL import Image

from comfy_private_region_worker.contract import QWEN_MODEL, SAM_MODEL, RegionWorkerError, WorkerGraph, digest
from comfy_private_region_worker.service import DispatchJournal, RegionExecutor


def png(values: list[int], mode="L") -> bytes:
    image = Image.new(mode, (2, 1))
    image.putdata(values)
    output = io.BytesIO()
    image.save(output, "PNG")
    return output.getvalue()


def app_graph(prefix="original-prefix"):
    raw = json.loads((Path(__file__).parent / "fixtures" / "app_native_stage_a.json").read_text())
    graph = json.loads(raw["graph_json"])
    loader = next(node for node in graph.values() if node["class_type"] == "LoadImage")
    loader["inputs"]["image"] = "inpainter-launcher/photo.png"
    graph["20"]["inputs"]["value"] = prefix
    return graph, json.loads(raw["roles_json"])


def candidate(
    source: bytes,
    worker_id: str | None = None,
    prefix="original-prefix",
    *,
    blank_protection=False,
    attribute_intent=False,
) -> WorkerGraph:
    graph, roles = app_graph(prefix)
    if blank_protection:
        graph["7"]["inputs"]["value"] = ""
    if attribute_intent:
        graph["27"]["inputs"]["value"] = True
    return WorkerGraph.parse(
        json.dumps(graph), json.dumps(roles), "inpainter-launcher/photo.png", digest(source), worker_id or str(uuid4())
    )


class FakeWorker:
    def __init__(self):
        self.state = "unknown"
        self.inputs = 0
        self.submits = 0
        self.cancels = []
        self.overlap = False
        self.used_pixels = [255, 0]
        self.protected_pixels = [0, 255]
        self.status = "edited: region found for torso"

    async def ensure_input(self, job, source):
        self.inputs += 1
        assert digest(source) == job.source_sha256

    async def observe(self, job):
        return self.state, {} if self.state == "success" else None

    async def submit(self, job):
        self.submits += 1
        self.state = "success"

    async def cancel(self, job, state):
        self.cancels.append((job.worker_id, state))
        self.state = "failed"

    async def artifacts(self, job, history):
        return {
            "mask": png(self.used_pixels),
            "protected": png(self.used_pixels if self.overlap else self.protected_pixels),
        }, {
            "status": self.status,
            "verdict": "PRESENT",
            "automatic_region_margin": "16",
        }


def test_rewrite_keeps_worker_graph_stable_when_parent_prefix_changes():
    src = png([30, 90])
    first = candidate(src)
    next_job = candidate(src, first.worker_id, prefix="later-parent-prefix")
    assert first.fingerprint == next_job.fingerprint
    assert not any(
        node.get("inputs", {}).get("value") in {"original-prefix", "later-parent-prefix"}
        for node in first.graph.values()
        if isinstance(node.get("inputs", {}).get("value"), str)
    )
    loader = next(node for node in first.graph.values() if node["class_type"] == "LoadImage")
    assert loader["inputs"]["image"] == f"private-inpainter-region/{first.worker_id}.png"


def test_immutable_dispatch_adopts_terminal_without_second_worker_submission(tmp_path: Path):
    src = png([30, 90])
    job = candidate(src)
    worker = FakeWorker()
    executor = RegionExecutor(worker, DispatchJournal(tmp_path))
    first = asyncio.run(executor.run(job, src, lambda: None, 10))
    second = asyncio.run(executor.run(job, src, lambda: None, 10))
    assert first.used.tobytes() == second.used.tobytes() == b"\xff\x00"
    assert first.protected.tobytes() == b"\x00\xff"
    assert (worker.inputs, worker.submits) == (1, 1)


def test_ambiguous_worker_receipt_never_resubmits(tmp_path: Path):
    src = png([30, 90])
    job = candidate(src)
    worker = FakeWorker()
    journal = DispatchJournal(tmp_path)
    assert journal.reserve(job)
    with pytest.raises(RegionWorkerError, match="DISPATCH_UNKNOWN"):
        asyncio.run(RegionExecutor(worker, journal).run(job, src, lambda: None, 10))
    assert worker.inputs == worker.submits == 0


def test_existing_native_job_without_receipt_rejected(tmp_path: Path):
    src = png([30, 90])
    worker = FakeWorker()
    worker.state = "success"
    with pytest.raises(RegionWorkerError, match="ID_CONFLICT"):
        asyncio.run(RegionExecutor(worker, DispatchJournal(tmp_path)).run(candidate(src), src, lambda: None, 10))
    assert worker.inputs == worker.submits == 0


def test_original_digest_mismatch_and_overlapping_masks_fail(tmp_path: Path):
    src = png([30, 90])
    job = candidate(src)
    worker = FakeWorker()
    executor = RegionExecutor(worker, DispatchJournal(tmp_path))
    with pytest.raises(RegionWorkerError, match="INPUT_CONFLICT"):
        asyncio.run(executor.run(job, png([1, 2]), lambda: None, 10))
    assert worker.submits == 0
    worker.overlap = True
    with pytest.raises(RegionWorkerError, match="intersects"):
        asyncio.run(executor.run(job, src, lambda: None, 10))
    assert worker.submits == 1


def test_blank_optional_protection_accepts_opaque_binary_empty_mask(tmp_path: Path):
    src = png([30, 90])
    worker = FakeWorker()
    worker.protected_pixels = [0, 0]
    job = candidate(src, blank_protection=True)
    result = asyncio.run(RegionExecutor(worker, DispatchJournal(tmp_path)).run(job, src, lambda: None, 10))
    assert result.used.tobytes() == b"\xff\x00"
    assert result.protected.tobytes() == b"\x00\x00"
    assert result.protected_sha256 == digest(png([0, 0]))


def test_attribute_intent_requires_automatic_protection_even_with_blank_explicit_protection(tmp_path: Path):
    src = png([30, 90])
    worker = FakeWorker()
    worker.protected_pixels = [0, 0]
    job = candidate(src, blank_protection=True, attribute_intent=True)
    assert job.protection_requested
    with pytest.raises(RegionWorkerError, match="protected mask emptiness"):
        asyncio.run(RegionExecutor(worker, DispatchJournal(tmp_path)).run(job, src, lambda: None, 10))


@pytest.mark.parametrize("status", ["skipped: region not found for torso", "no region edit requested (expansion only)"])
def test_native_no_edit_status_preserves_empty_used_mask(tmp_path: Path, status: str):
    src = png([30, 90])
    worker = FakeWorker()
    worker.status = status
    worker.used_pixels = [0, 0]
    job = candidate(src)
    result = asyncio.run(RegionExecutor(worker, DispatchJournal(tmp_path)).run(job, src, lambda: None, 10))
    assert result.status == status
    assert result.used.tobytes() == b"\x00\x00"
    assert result.protected.tobytes() == b"\x00\xff"


@pytest.mark.parametrize(
    ("status", "used", "protected"),
    [
        ("edited: region found for torso", [0, 0], [0, 0]),
        ("edited: region found for torso", [255, 0], [0, 0]),
        ("edited: region found for torso", [255, 0], [0, 128]),
        ("skipped: region not found for torso", [255, 0], [0, 255]),
        ("unrecognized status", [0, 0], [0, 0]),
        ("edited: painted mask", [255, 0], [0, 255]),
    ],
)
def test_invalid_status_or_mask_semantics_rejected(tmp_path: Path, status, used, protected):
    src = png([30, 90])
    worker = FakeWorker()
    worker.status = status
    worker.used_pixels = used
    worker.protected_pixels = protected
    with pytest.raises(RegionWorkerError, match="REGION_WORKER_OUTPUT"):
        asyncio.run(RegionExecutor(worker, DispatchJournal(tmp_path)).run(candidate(src), src, lambda: None, 10))


def test_arbitrary_path_and_model_rejected():
    src = png([30, 90])
    graph, roles = app_graph()
    worker_id = str(uuid4())
    loader = next(node for node in graph.values() if node["class_type"] == "LoadImage")
    loader["inputs"]["image"] = "../private.png"
    with pytest.raises(RegionWorkerError, match="source does not match"):
        WorkerGraph.parse(json.dumps(graph), json.dumps(roles), "inpainter-launcher/photo.png", digest(src), worker_id)
    loader["inputs"]["image"] = "inpainter-launcher/photo.png"
    segmenter = next(node for node in graph.values() if node["class_type"] == "CheckpointLoaderSimple")
    segmenter["inputs"]["ckpt_name"] = "arbitrary.safetensors"
    with pytest.raises(RegionWorkerError, match="SAM3"):
        WorkerGraph.parse(json.dumps(graph), json.dumps(roles), "inpainter-launcher/photo.png", digest(src), worker_id)


def test_actual_app_native_graph_witness_selects_only_detector_outputs():
    raw = json.loads((Path(__file__).parent / "fixtures" / "app_native_stage_a.json").read_text())
    job = WorkerGraph.parse(
        raw["graph_json"], raw["roles_json"], raw["source_name"], raw["source_sha256"], raw["worker_id"]
    )
    assert len(job.graph) == 103
    assert len(job.roles) == 5
    assert {node["class_type"] for node in job.graph.values()} >= {"SAM3_Detect", "TextGenerateV2", "StringFormat"}
    assert not {node["class_type"] for node in job.graph.values()} & {"KSampler", "VAEDecode"}
    assert {
        node["inputs"].get("ckpt_name") for node in job.graph.values() if node["class_type"] == "CheckpointLoaderSimple"
    } == {SAM_MODEL}
    assert {node["inputs"].get("clip_name") for node in job.graph.values() if node["class_type"] == "CLIPLoader"} == {
        QWEN_MODEL
    }


class Response:
    def __init__(self, body, status=200):
        self.body = body
        self.status = status

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return None

    async def json(self):
        return self.body

    async def read(self):
        return self.body


class NativeSession:
    def __init__(self, response):
        self.response = response
        self.requests = []
        self.status = 200

    def request(self, method, url, **kwargs):
        self.requests.append((method, url, kwargs))
        body = self.response(method, url) if callable(self.response) else self.response
        return Response(body, self.status)

    def post(self, url, **kwargs):
        return self.request("POST", url, **kwargs)

    def get(self, url, **kwargs):
        return self.request("GET", url, **kwargs)


def test_native_transport_requires_terminal_identity_and_graph():
    from comfy_private_region_worker.transport import NativeWorker

    job = candidate(png([30, 90]))
    entry = {"status": {"status_str": "success", "completed": True}, "prompt": [0, job.worker_id, job.graph]}
    native = NativeSession({job.worker_id: entry})
    worker = NativeWorker("http://comfy-region-cpu:8188", native)
    state, _ = asyncio.run(worker.observe(job))
    assert state == "success"
    entry["prompt"][1] = "foreign"
    with pytest.raises(RegionWorkerError, match="identity differs"):
        asyncio.run(worker.observe(job))
    entry["prompt"] = [0, job.worker_id, {}]
    with pytest.raises(RegionWorkerError, match="graph differs"):
        asyncio.run(worker.observe(job))
    native.response = lambda method, url: (
        {} if "/history/" in url else {"queue_running": [[0, job.worker_id, {}]], "queue_pending": []}
    )
    with pytest.raises(RegionWorkerError, match="graph differs"):
        asyncio.run(worker.observe(job))


def test_native_transport_refuses_redirects_before_private_transfer():
    from comfy_private_region_worker.transport import NativeWorker

    src = png([30, 90])
    job = candidate(src)
    native = NativeSession({})
    native.status = 307
    worker = NativeWorker("http://comfy-region-cpu:8188", native)
    with pytest.raises(RegionWorkerError, match="307"):
        asyncio.run(worker.ensure_input(job, src))
    assert len(native.requests) == 1 and native.requests[0][2]["allow_redirects"] is False
    native.status = 308
    with pytest.raises(RegionWorkerError, match="308"):
        asyncio.run(worker._view("private.png", "private-inpainter-region", "output"))
    assert native.requests[-1][2]["allow_redirects"] is False


def test_pending_to_running_cancel_reobserves_and_interrupts_only_exact_worker():
    from comfy_private_region_worker.transport import NativeWorker

    job = candidate(png([30, 90]))
    native = NativeSession(
        lambda method, url: (
            {"queue_running": [[0, job.worker_id, job.graph]], "queue_pending": []}
            if method == "GET" and url.endswith("/queue")
            else {}
        )
    )
    worker = NativeWorker("http://comfy-region-cpu:8188", native)
    asyncio.run(worker.cancel(job, "pending"))
    posts = [x for x in native.requests if x[0] == "POST"]
    assert [p[2]["json"] for p in posts] == [{"delete": [job.worker_id]}, {"prompt_id": job.worker_id}]
    assert all(p[2]["allow_redirects"] is False for p in posts)


def test_native_base_exception_cancels_prior_running_worker(tmp_path: Path):
    class NativeInterrupt(BaseException):
        pass

    def interrupt():
        raise NativeInterrupt("cancel")

    src = png([30, 90])
    job = candidate(src)
    worker = FakeWorker()
    worker.state = "running"
    journal = DispatchJournal(tmp_path)
    assert journal.reserve(job)
    with pytest.raises(NativeInterrupt):
        asyncio.run(RegionExecutor(worker, journal).run(job, src, interrupt, 10, NativeInterrupt))
    assert worker.cancels == [(job.worker_id, "running")]
    assert worker.submits == 0
    assert journal.cancellation_requested(job)


def test_native_interrupt_survives_targeted_cancel_error(tmp_path: Path):
    class NativeInterrupt(BaseException):
        pass

    class BrokenCancel(FakeWorker):
        async def cancel(self, job, state):
            raise RegionWorkerError("REGION_WORKER_CANCEL", "unavailable")

    def interrupt():
        raise NativeInterrupt("cancel")

    src = png([30, 90])
    job = candidate(src)
    worker = BrokenCancel()
    worker.state = "running"
    journal = DispatchJournal(tmp_path)
    assert journal.reserve(job)
    with pytest.raises(NativeInterrupt) as caught:
        asyncio.run(RegionExecutor(worker, journal).run(job, src, interrupt, 10, NativeInterrupt))
    assert isinstance(caught.value.__cause__, RegionWorkerError)
    assert journal.cancellation_requested(job)


def test_interrupted_submit_reconciles_delayed_native_publication_without_resubmit(tmp_path: Path):
    class NativeInterrupt(BaseException):
        pass

    class DelayedAcceptance(FakeWorker):
        delayed = False
        unknown_reads = 0

        async def submit(self, job):
            self.submits += 1
            self.delayed = True
            raise NativeInterrupt("parent interrupted during POST")

        async def observe(self, job):
            if self.delayed:
                self.unknown_reads += 1
                if self.unknown_reads == 2:
                    self.state = "pending"
                    self.delayed = False
            return await super().observe(job)

    async def immediate_pause(_):
        pass

    src = png([30, 90])
    job = candidate(src)
    worker = DelayedAcceptance()
    journal = DispatchJournal(tmp_path)
    executor = RegionExecutor(worker, journal, pause=immediate_pause)
    with pytest.raises(NativeInterrupt, match="parent interrupted during POST"):
        asyncio.run(executor.run(job, src, lambda: None, 10, NativeInterrupt))
    assert worker.unknown_reads == 2
    assert worker.cancels == [(job.worker_id, "pending")]
    assert worker.submits == 1
    assert journal.cancellation_requested(job)


def test_unconfirmed_cancellation_persists_for_later_reconciliation(tmp_path: Path):
    class NativeInterrupt(BaseException):
        pass

    def interrupt():
        raise NativeInterrupt("cancel")

    async def immediate_pause(_):
        pass

    # Move beyond the bounded cancellation window without sleeping in this unit test.
    def advancing_clock():
        nonlocal tick
        tick += 31
        return tick

    src = png([30, 90])
    job = candidate(src)
    worker = FakeWorker()
    journal = DispatchJournal(tmp_path)
    assert journal.reserve(job)
    tick = 0
    with pytest.raises(NativeInterrupt) as caught:
        asyncio.run(
            RegionExecutor(worker, journal, pause=immediate_pause, monotonic=advancing_clock).run(
                job, src, interrupt, 10, NativeInterrupt
            )
        )
    assert isinstance(caught.value.__cause__, RegionWorkerError)
    assert "REGION_WORKER_CANCEL" in str(caught.value.__cause__)
    assert not worker.cancels
    assert journal.cancellation_requested(job)

    # A late worker must be cancelled by the next invocation, not blindly adopted or submitted a second time.
    worker.state = "running"
    with pytest.raises(RegionWorkerError, match="REGION_WORKER_CANCEL"):
        asyncio.run(
            RegionExecutor(worker, DispatchJournal(tmp_path), pause=immediate_pause).run(job, src, lambda: None, 10)
        )
    assert worker.cancels == [(job.worker_id, "running")]
    assert worker.inputs == worker.submits == 0


def test_cancelled_parent_may_reuse_exact_success_already_in_native_history(tmp_path: Path):
    src = png([30, 90])
    job = candidate(src)
    worker = FakeWorker()
    worker.state = "success"
    journal = DispatchJournal(tmp_path)
    assert journal.reserve(job)
    journal.request_cancellation(job)
    result = asyncio.run(RegionExecutor(worker, DispatchJournal(tmp_path)).run(job, src, lambda: None, 10))
    assert result.used.tobytes() == b"\xff\x00"
    assert worker.inputs == worker.submits == 0
    assert not worker.cancels


def test_durable_cancellation_receipt_rejects_conflicting_provenance(tmp_path: Path):
    job = candidate(png([30, 90]))
    foreign = candidate(png([30, 91]), worker_id=job.worker_id)
    journal = DispatchJournal(tmp_path)
    assert journal.reserve(job)
    journal.request_cancellation(job)
    assert journal.cancellation_requested(job)
    with pytest.raises(RegionWorkerError, match="ID_CONFLICT"):
        journal.cancellation_requested(foreign)
