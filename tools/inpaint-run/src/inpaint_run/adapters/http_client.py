from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx

from inpaint_run.domain.errors import ServerError


class HttpComfyClient:
    def __init__(self, base_url: str, *, http: httpx.Client | None = None, timeout_s: float = 30.0):
        self._http = http or httpx.Client(base_url=base_url.rstrip("/"), timeout=timeout_s)

    def _request(self, method: str, url: str, **kw: Any) -> httpx.Response:
        try:
            resp = self._http.request(method, url, **kw)
            resp.raise_for_status()
        except httpx.HTTPStatusError as exc:
            raise ServerError(
                f"{method} {url} returned {exc.response.status_code}: {exc.response.text[:300]}"
            ) from exc
        except httpx.HTTPError as exc:
            raise ServerError(f"{method} {url} failed: {exc}") from exc
        return resp

    @staticmethod
    def _json(resp: httpx.Response, url: str) -> Any:
        try:
            return resp.json()
        except ValueError as exc:
            raise ServerError(f"{url} did not return JSON") from exc

    def object_info(self) -> dict[str, Any]:
        data = self._json(self._request("GET", "/object_info"), "/object_info")
        if not isinstance(data, dict) or not data:
            raise ServerError("/object_info returned an empty or non-object body")
        return data

    def upload_image(self, path: str, *, name: str) -> str:
        try:
            content = Path(path).read_bytes()
        except OSError as exc:
            raise ServerError(f"cannot read {path}: {exc}") from exc
        resp = self._request(
            "POST",
            "/upload/image",
            files={"image": (name, content, "image/png")},
            data={"overwrite": "true", "type": "input"},
        )
        body = self._json(resp, "/upload/image")
        try:
            sub = body.get("subfolder")
            return f"{sub}/{body['name']}" if sub else body["name"]
        except (KeyError, AttributeError) as exc:
            raise ServerError("/upload/image response lacks 'name'") from exc

    def submit(self, graph: dict[str, Any]) -> str:
        body = self._json(self._request("POST", "/prompt", json={"prompt": graph}), "/prompt")
        if body.get("node_errors"):
            raise ServerError(f"/prompt rejected the graph: {body['node_errors']}")
        try:
            return body["prompt_id"]
        except KeyError as exc:
            raise ServerError("/prompt response lacks 'prompt_id'") from exc

    def history(self, prompt_id: str) -> dict[str, Any] | None:
        body = self._json(self._request("GET", f"/history/{prompt_id}"), "/history")
        return body.get(prompt_id)

    def download(self, filename: str, subfolder: str, kind: str) -> bytes:
        return self._request(
            "GET", "/view", params={"filename": filename, "subfolder": subfolder, "type": kind}
        ).content
