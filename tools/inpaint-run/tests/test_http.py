"""HTTP adapter against httpx.MockTransport (first-party httpx test transport)."""

from __future__ import annotations

from collections.abc import Callable

import httpx
import pytest

from inpaint_run.adapters.http_client import HttpComfyClient
from inpaint_run.domain.errors import ServerError

BASE = "http://comfy.test"
Handler = Callable[[httpx.Request], httpx.Response]


def client_for(handler: Handler) -> HttpComfyClient:
    return HttpComfyClient(
        BASE, http=httpx.Client(base_url=BASE, transport=httpx.MockTransport(handler))
    )


def respond(**kw) -> Handler:
    return lambda request: httpx.Response(**kw)


def test_server_error_is_explicit():
    with pytest.raises(ServerError, match="500"):
        client_for(respond(status_code=500, text="boom")).object_info()


def test_connection_failure():
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(ServerError, match="failed"):
        client_for(refuse).object_info()


def test_non_json_body():
    with pytest.raises(ServerError, match="did not return JSON"):
        client_for(respond(status_code=200, text="<html>")).object_info()


def test_object_info_non_object():
    with pytest.raises(ServerError, match="expected a JSON object"):
        client_for(respond(status_code=200, json=[1, 2])).object_info()


def test_submit_rejects_node_errors():
    body = {"prompt_id": "x", "node_errors": {"6": {"x": 1}}}
    with pytest.raises(ServerError, match="rejected"):
        client_for(respond(status_code=200, json=body)).submit({})


def test_submit_missing_prompt_id():
    with pytest.raises(ServerError, match="prompt_id"):
        client_for(respond(status_code=200, json={})).submit({})


def test_submit_accepts_empty_node_errors():
    body = {"prompt_id": "x", "number": 1, "node_errors": {}}
    assert client_for(respond(status_code=200, json=body)).submit({}) == "x"


def test_history_absent_is_none():
    assert client_for(respond(status_code=200, json={})).history("p") is None


def test_history_parses_entry():
    image = {"filename": "r.png", "subfolder": "", "type": "output"}
    body = {
        "p": {
            "status": {"status_str": "success", "completed": True, "messages": []},
            "outputs": {"15": {"images": [image]}},
            "meta": {},
        }
    }
    entry = client_for(respond(status_code=200, json=body)).history("p")
    assert entry is not None and entry.outputs["15"].images[0].filename == "r.png"


@pytest.mark.parametrize(
    "body",
    [
        [],
        {"p": "not an entry"},
        {
            "p": {
                "status": {"status_str": "success", "completed": True, "messages": []},
                "outputs": ["15"],
            }
        },
        {"p": {"outputs": {}}},
        {
            "p": {
                "status": {"status_str": "success", "completed": True, "messages": []},
                "outputs": {"15": {"images": [{"filename": "r.png"}]}},
            }
        },
    ],
    ids=["list-body", "entry-not-object", "outputs-list", "no-status", "image-lacks-type"],
)
def test_history_malformed_is_server_error(body):
    with pytest.raises(ServerError, match="/history/p"):
        client_for(respond(status_code=200, json=body)).history("p")


def test_upload_requires_name(tmp_path):
    f = tmp_path / "a.png"
    f.write_bytes(b"x")
    with pytest.raises(ServerError, match="'name'"):
        client_for(respond(status_code=200, json={"subfolder": ""})).upload_image(
            str(f), name="a.png"
        )


def test_upload_returns_subfolder_path(tmp_path):
    f = tmp_path / "a.png"
    f.write_bytes(b"x")
    body = {"name": "a.png", "subfolder": "runs", "type": "input"}
    assert (
        client_for(respond(status_code=200, json=body)).upload_image(str(f), name="a.png")
        == "runs/a.png"
    )
