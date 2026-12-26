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


def candidate(source: bytes, worker_id: str | None = None, prefix="original-prefix") -> WorkerGraph:
    def node(kind: str, **inputs):
        return {"class_type": kind, "inputs": inputs}

    graph = {
        "image": node("LoadImage", image="inpainter-launcher/photo.png"),
        "sam": node("CheckpointLoaderSimple", ckpt_name=SAM_MODEL),
        "qwen": node("CLIPLoader", clip_name=QWEN_MODEL, type="qwen_image"),
        "detect": node("SAM3_Detect", model=["sam", 0], image=["image", 0]),
        "verify": node("TextGenerateV2", clip=["qwen", 0], max_length=8, thinking=False, sampling_mode="off"),
        "mask": node("ComfySwitchNode", switch=["verify", 0], on_true=["detect", 0], on_false=["detect", 0]),
        "prefix": node("PrimitiveString", value=prefix),
        "used": node("SaveImage", images=["mask", 0], filename_prefix=["prefix", 0]),
        "protected": node("SaveImage", images=["detect", 0], filename_prefix=["prefix", 0]),
        "status": node("PreviewAny", source=["verify", 0]),
        "verdict": node("PreviewAny", source=["verify", 0]),
        "margin": node("PreviewAny", source=["detect", 0]),
    }
    roles = {
        "used": "mask",
        "protected": "protected",
        "status": "status",
        "verdict": "verdict",
        "margin": "automatic_region_margin",
    }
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

    async def artifacts(self, job, history):
        return {"mask": png([255, 0]), "protected": png([255, 0] if self.overlap else [0, 255])}, {
            "status": "edited",
            "verdict": "PRESENT",
            "automatic_region_margin": "16",
        }


def test_rewrite_keeps_worker_graph_stable_when_parent_prefix_changes():
    src = png([30, 90])
    first = candidate(src)
    next_job = candidate(src, first.worker_id, prefix="later-parent-prefix")
    assert first.fingerprint == next_job.fingerprint
    assert "prefix" not in first.graph
    assert first.graph["image"]["inputs"]["image"] == f"private-inpainter-region/{first.worker_id}.png"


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


def test_arbitrary_path_and_model_rejected():
    src = png([30, 90])
    job = candidate(src)
    graph = dict(job.graph)
    graph["image"] = {"class_type": "LoadImage", "inputs": {"image": "../private.png"}}
    with pytest.raises(RegionWorkerError, match="source does not match"):
        WorkerGraph.parse(
            json.dumps(graph), json.dumps(job.roles), "inpainter-launcher/photo.png", digest(src), job.worker_id
        )
    graph["image"]["inputs"]["image"] = "inpainter-launcher/photo.png"
    graph["sam"]["inputs"]["ckpt_name"] = "arbitrary.safetensors"
    with pytest.raises(RegionWorkerError, match="SAM3"):
        WorkerGraph.parse(
            json.dumps(graph), json.dumps(job.roles), "inpainter-launcher/photo.png", digest(src), job.worker_id
        )


def test_actual_app_native_graph_witness_selects_only_detector_outputs():
    raw = json.loads((Path(__file__).parent / "fixtures" / "app_native_stage_a.json").read_text())
    job = WorkerGraph.parse(
        raw["graph_json"], raw["roles_json"], raw["source_name"], raw["source_sha256"], raw["worker_id"]
    )
    assert len(job.graph) == 105
    assert len(job.roles) == 5
    assert {node["class_type"] for node in job.graph.values()} >= {"SAM3_Detect", "TextGenerateV2", "StringFormat"}
    assert not {node["class_type"] for node in job.graph.values()} & {"KSampler", "VAEDecode"}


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
