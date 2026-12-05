"""Exercise the exact patched upstream download methods without network or a live GPU."""

import ast
import asyncio
from collections.abc import Awaitable, Callable
import os
from pathlib import Path
import re
import time
from types import SimpleNamespace
from typing import Any
import uuid
from unittest.mock import AsyncMock, Mock

import pytest

from hayden_bundle.bundle import prepare_bundle


@pytest.fixture(scope="module")
def staged_download_module(tmp_path_factory: pytest.TempPathFactory) -> ast.ClassDef:
    package = tmp_path_factory.mktemp("hayden") / "bundle"
    prepare_bundle(package, timeout_seconds=20)
    source = ast.parse((package / "py/download.py").read_bytes())
    return next(node for node in source.body if isinstance(node, ast.ClassDef) and node.name == "ModelDownload")


def load_method(source: ast.ClassDef, name: str, *, utils: SimpleNamespace, requests: Mock | None = None):
    method = next(node for node in source.body if isinstance(node, ast.AsyncFunctionDef) and node.name == name)
    namespace = {
        "os": os,
        "re": re,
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
    ("status", "range_header", "body", "initial_total", "finished", "invalid_range"),
    [
        (200, None, b"fresh-model", 11, True, False),
        (206, "bytes 3-10/11", b"sh-model", 11, True, False),
        (206, "bytes 3-10/*", b"sh-model", 11, True, False),
        (206, "bytes 3-10/*", b"sh-model", 0, False, False),
        (206, "bytes 4-10/11", b"h-model", 11, False, True),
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
    invalid_range: bool,
) -> None:
    download = tmp_path / "task.download"
    download.write_bytes(b"fre")
    (tmp_path / "task.task").write_bytes(b"metadata")
    model = tmp_path / "result.safetensors"

    response_headers = {"content-length": str(len(body))}
    if range_header is not None:
        response_headers["content-range"] = range_header
    requests = Mock()
    requests.get.return_value = SimpleNamespace(
        status_code=status, headers=response_headers, iter_content=lambda **_: iter([body]),
    )
    content = SimpleNamespace(
        type="loras", pathIndex=0, fullname=model.name, description="test", sizeBytes=initial_total,
        downloadUrl="https://huggingface.co/example/fixture/resolve/main/result.safetensors", to_dict=lambda: {},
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
    if invalid_range:
        with pytest.raises(RuntimeError, match="requested range"):
            asyncio.run(method(instance, "task", headers, ignore_event))
        assert download.read_bytes() == b"fre"
        assert not model.exists()
        return
    asyncio.run(method(instance, "task", headers, ignore_event))
    assert requests.get.call_args.kwargs["headers"] == {"User-Agent": "test-only", "Range": "bytes=3-"}
    if finished:
        assert model.read_bytes() == b"fresh-model"
        assert not (tmp_path / "task.task").exists()
        assert not download.exists()
    else:
        assert not model.exists()
        assert download.read_bytes() == b"fresh-model"
        assert task_status.status == "pause"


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
