"""Exercise the exact patched upstream download methods without network or a live GPU."""

import ast
import asyncio
from collections.abc import Awaitable, Callable
from contextlib import ExitStack, nullcontext
from hashlib import file_digest, sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import re
import time
from threading import Thread
from types import ModuleType, SimpleNamespace
from typing import Any
from urllib.parse import urldefrag
import uuid
from unittest.mock import AsyncMock, Mock

import pytest
import requests

from hayden_bundle.bundle import prepare_bundle


@pytest.fixture(scope="module")
def staged_download_module(tmp_path_factory: pytest.TempPathFactory) -> ast.ClassDef:
    package = tmp_path_factory.mktemp("hayden") / "bundle"
    prepare_bundle(package, timeout_seconds=20)
    source = ast.parse((package / "py/download.py").read_bytes())
    return next(node for node in source.body if isinstance(node, ast.ClassDef) and node.name == "ModelDownload")


def load_method(
    source: ast.ClassDef, name: str, *, utils: SimpleNamespace, requests: ModuleType | Mock | None = None,
):
    method = next(node for node in source.body if isinstance(node, ast.AsyncFunctionDef) and node.name == name)
    namespace = {
        "os": os,
        "re": re,
        "Path": Path,
        "ExitStack": ExitStack,
        "sha256": sha256,
        "file_digest": file_digest,
        "urldefrag": urldefrag,
        "time": SimpleNamespace(time=time.time, sleep=lambda _: None),
        "uuid": uuid,
        "config": SimpleNamespace(user_agent="test-only"),
        "Callable": Callable,
        "Awaitable": Awaitable,
        "Any": Any,
        "utils": utils,
        "requests": requests,
        "TaskStatus": lambda **fields: SimpleNamespace(**fields, to_dict=lambda: fields),
    }
    exec(compile(ast.Module(body=[method], type_ignores=[]), "Hayden patched download.py", "exec"), namespace)
    return namespace[name]


async def ignore_event(*_args: object) -> None:
    pass


@pytest.mark.parametrize("preview", [None, "", "  \t", "https://example.invalid/preview.webp"])
def test_create_optional_preview(
    staged_download_module: ast.ClassDef, tmp_path: Path, preview: str | None
) -> None:
    saved_preview = Mock()
    task_info = {
        "type": "loras",
        "pathIndex": "0",
        "fullname": "candidate.safetensors",
        "downloadPlatform": "huggingface",
        "downloadUrl": "https://huggingface.co/example/fixture/resolve/main/candidate.safetensors",
    }
    if preview is not None:
        task_info["previewFile"] = preview
    utils = SimpleNamespace(
        get_full_path=lambda *_: tmp_path / "candidate.safetensors",
        get_download_path=lambda: tmp_path,
        join_path=os.path.join,
        save_model_preview=saved_preview,
        get_model_preview_name=lambda _: "no-preview.png",
        send_json=ignore_event,
    )
    instance = SimpleNamespace(
        set_task_content=Mock(), download_model_task_status={}, download_model=AsyncMock(),
    )
    create = load_method(staged_download_module, "create_model_download_task", utils=utils)
    task_id = asyncio.run(create(instance, task_info, None))

    instance.set_task_content.assert_called_once_with(task_id, task_info)
    instance.download_model.assert_awaited_once_with(task_id, None)
    assert task_info["downloadPlatform"] == "huggingface"
    assert "previewFile" not in task_info
    assert task_id in instance.download_model_task_status
    if preview and preview.strip():
        saved_preview.assert_called_once_with(os.path.join(tmp_path, f"{task_id}.task"), preview, "huggingface")
    else:
        saved_preview.assert_not_called()


@pytest.mark.parametrize(
    ("status", "range_header", "body", "initial_total", "finished", "error"),
    [
        (200, None, b"fresh-model", 11, True, None),
        (200, None, b"fresh-model", 19, True, None),
        (206, "bytes 3-10/11", b"sh-model", 11, True, None),
        (206, "bytes 3-10/*", b"sh-model", 11, True, None),
        (206, "bytes 3-10/*", b"sh-model", 0, False, None),
        (206, "bytes 4-10/11", b"h-model", 11, False, "requested range"),
        (206, "bytes 3-10/12", b"sh-model", 11, False, "complete file size"),
        (206, "bytes 3-10/11", b"long-model", 11, False, "Content-Length"),
    ],
)
def test_complete_model_range_contract(
    staged_download_module: ast.ClassDef,
    tmp_path: Path,
    status: int,
    range_header: str | None,
    body: bytes,
    initial_total: int,
    finished: bool,
    error: str | None,
) -> None:
    run_model_download(
        staged_download_module, tmp_path, status, range_header, body, initial_total, finished, error,
    )


def run_model_download(
    staged_download_module: ast.ClassDef,
    tmp_path: Path,
    status: int,
    range_header: str | None,
    body: bytes,
    initial_total: int,
    finished: bool,
    error: str | None,
    *,
    stored_tag: str | None = '"fixture-v1"',
    response_tag: str = '"fixture-v1"',
    content_length: int | None = None,
    hashes: dict[str, str] | None = None,
) -> None:
    download = tmp_path / "task.download"
    download.write_bytes(b"fre")
    (tmp_path / "task.task").write_bytes(b"metadata")
    model = tmp_path / "result.safetensors"
    url = "https://huggingface.co/example/fixture/resolve/main/result.safetensors"
    etag_path = tmp_path / "task.etag"
    if stored_tag is not None:
        source_key = sha256(url.encode()).hexdigest()
        etag_path.write_text(f"{source_key}\n{source_key}\n{stored_tag}", encoding="utf-8")

    response_headers = {
        "content-length": str(len(body) if content_length is None else content_length),
        "etag": response_tag,
    }
    if range_header is not None:
        response_headers["content-range"] = range_header
    requests = Mock()
    requests.get.return_value = nullcontext(SimpleNamespace(
        url=url, status_code=status, headers=response_headers, iter_content=lambda **_: iter([body]),
    ))
    content = SimpleNamespace(
        type="loras", pathIndex=0, fullname=model.name, description="test", sizeBytes=initial_total,
        downloadUrl=url, hashes=hashes, to_dict=lambda: {},
    )
    task_status = SimpleNamespace(status="doing", to_dict=lambda: {})
    instance = SimpleNamespace(
        get_task_status=lambda _task_id: task_status,
        get_task_content=lambda _task_id: content,
        set_task_content=Mock(),
    )
    utils = SimpleNamespace(
        get_download_path=lambda: tmp_path,
        join_path=os.path.join,
        get_full_path=lambda *_: model,
        rename_model=lambda source, destination: Path(source).replace(destination),
        send_json=ignore_event,
    )
    method = load_method(staged_download_module, "download_model_file", utils=utils, requests=requests)
    headers = {"User-Agent": "test-only"}
    if error:
        with pytest.raises(RuntimeError, match=error):
            asyncio.run(method(instance, "task", headers, ignore_event))
        if "SHA-256" not in error:
            assert download.read_bytes() == b"fre"
        assert not model.exists()
        return
    asyncio.run(method(instance, "task", headers, ignore_event))
    expected_headers = {"User-Agent": "test-only", "Accept-Encoding": "identity"}
    if stored_tag == '"fixture-v1"':
        expected_headers.update({"Range": "bytes=3-", "If-Range": stored_tag})
    assert requests.get.call_args.kwargs["headers"] == expected_headers
    if finished:
        assert model.read_bytes() == b"fresh-model"
        assert not (tmp_path / "task.task").exists()
        assert not download.exists()
        assert not etag_path.exists()
    else:
        assert not model.exists()
        assert download.read_bytes() == b"fresh-model"
        assert task_status.status == "pause"


@pytest.mark.parametrize("stored_tag", [None, 'W/"fixture-v1"'])
def test_legacy_or_weak_partial_restarts(
    staged_download_module: ast.ClassDef, tmp_path: Path, stored_tag: str | None
) -> None:
    run_model_download(
        staged_download_module, tmp_path, 200, None, b"fresh-model", 11, True, None, stored_tag=stored_tag,
    )


@pytest.mark.parametrize(("stored_tag", "response_tag"), [(None, '"fixture-v1"'), ('"fixture-v1"', '"fixture-v2"')])
def test_partial_requires_same_strong_validator(
    staged_download_module: ast.ClassDef, tmp_path: Path, stored_tag: str | None, response_tag: str,
) -> None:
    run_model_download(
        staged_download_module, tmp_path, 206, "bytes 3-10/11", b"sh-model", 11, False, "strong ETag",
        stored_tag=stored_tag, response_tag=response_tag,
    )


@pytest.mark.parametrize(("body", "error"), [(b"long-model", "exceeded"), (b"sh-mode", "did not fill")])
def test_partial_body_matches_declared_span(
    staged_download_module: ast.ClassDef, tmp_path: Path, body: bytes, error: str,
) -> None:
    run_model_download(
        staged_download_module, tmp_path, 206, "bytes 3-10/11", body, 11, False, error,
        content_length=8,
    )


@pytest.mark.parametrize(
    ("expected", "error"),
    [(sha256(b"fresh-model").hexdigest().upper(), None), ("0" * 64, "expected SHA-256"), ("bad", "invalid SHA-256")],
)
def test_model_completion_verifies_supplied_sha256(
    staged_download_module: ast.ClassDef, tmp_path: Path, expected: str, error: str | None,
) -> None:
    run_model_download(
        staged_download_module, tmp_path, 206, "bytes 3-10/11", b"sh-model", 11, error is None, error,
        hashes={"SHA256": expected},
    )


@pytest.mark.parametrize("retarget", [False, True])
def test_pause_and_resume_against_http_fixture(
    staged_download_module: ast.ClassDef, tmp_path: Path, retarget: bool,
) -> None:
    original_body = b"hayden-fixture" * 2048
    replacement_body = b"HAYDEN-FIXTURE" * 2048
    observed_headers: list[tuple[str | None, str | None]] = []
    etag = '"local-fixture"'

    class DownloadFixture(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == "/fixture":
                revision = "new" if retarget and observed_headers else "original"
                self.send_response(302)
                self.send_header("Location", f"/payload?revision={revision}")
                self.end_headers()
                return

            body = replacement_body if self.path.endswith("=new") else original_body
            range_header = self.headers.get("Range")
            validator = self.headers.get("If-Range")
            observed_headers.append((range_header, validator))
            if range_header == "bytes=8192-" and validator == etag:
                offset = 8192
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {offset}-{len(body) - 1}/{len(body)}")
            else:
                offset = 0
                self.send_response(200)
            self.send_header("ETag", etag)
            self.send_header("Content-Length", str(len(body) - offset))
            self.end_headers()
            self.wfile.write(body[offset:])

    model = tmp_path / "result.safetensors"
    (tmp_path / "task.task").write_bytes(b"test metadata")
    task_status = SimpleNamespace(status="doing", to_dict=lambda: {})
    utils = SimpleNamespace(
        get_download_path=lambda: tmp_path,
        join_path=os.path.join,
        get_full_path=lambda *_: model,
        rename_model=lambda source, destination: Path(source).replace(destination),
        send_json=ignore_event,
    )

    async def pause_after_progress(status: SimpleNamespace) -> None:
        status.status = "pause"

    with ThreadingHTTPServer(("127.0.0.1", 0), DownloadFixture) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            content = SimpleNamespace(
                type="loras", pathIndex=0, fullname=model.name, description="test", sizeBytes=0,
                downloadUrl=f"http://127.0.0.1:{server.server_port}/fixture",
                hashes=None if retarget else {"SHA256": sha256(original_body).hexdigest()}, to_dict=lambda: {},
            )
            instance = SimpleNamespace(
                get_task_status=lambda _: task_status, get_task_content=lambda _: content, set_task_content=Mock(),
            )
            transfer = load_method(staged_download_module, "download_model_file", utils=utils, requests=requests)
            asyncio.run(transfer(instance, "task", {}, pause_after_progress, interval=0))
            assert not model.exists()
            assert (tmp_path / "task.download").read_bytes() == original_body[:8192]
            assert (tmp_path / "task.etag").is_file()

            task_status.status = "doing"
            asyncio.run(transfer(instance, "task", {}, ignore_event))
        finally:
            server.shutdown()
            worker.join(timeout=3)

    expected_headers = [(None, None), ("bytes=8192-", etag)]
    if retarget:
        expected_headers.append((None, None))
    assert observed_headers == expected_headers
    assert model.read_bytes() == (replacement_body if retarget else original_body)
    assert not (tmp_path / "task.download").exists()
    assert not (tmp_path / "task.etag").exists()


@pytest.mark.parametrize("platform", ["huggingface", "civitai", "direct"])
def test_provider_download_auth_headers(staged_download_module: ast.ClassDef, platform: str) -> None:
    status = SimpleNamespace(platform=platform, status="pause", to_dict=lambda: {})
    credentials = SimpleNamespace(get_value=Mock(return_value="synthetic-test-value"))
    transfer = AsyncMock()
    thread = SimpleNamespace(submit=Mock(return_value="Waiting"))
    provider = SimpleNamespace(
        api_key=credentials,
        download_model_file=transfer,
        download_thread_pool=thread,
        get_task_status=lambda _: status,
    )
    start = load_method(staged_download_module, "download_model", utils=SimpleNamespace(send_json=ignore_event))
    asyncio.run(start(provider, "task", None))
    runner, task_id = thread.submit.call_args.args
    asyncio.run(runner(task_id))
    assert transfer.await_count == 1
    expected_headers = {"User-Agent": "test-only"}
    if platform in {"huggingface", "civitai"}:
        expected_headers["Authorization"] = "Bearer synthetic-test-value"
        credentials.get_value.assert_called_once_with(platform)
    else:
        credentials.get_value.assert_not_called()
    assert transfer.call_args.kwargs["headers"] == expected_headers
