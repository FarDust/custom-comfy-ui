from __future__ import annotations

from pathlib import Path
from types import TracebackType
from typing import Any, Self

import httpx
from pydantic import ValidationError

from inpaint_run.domain.errors import ServerError
from inpaint_run.domain.history import HistoryEntry, PromptAccepted


class HttpComfyClient:
    def __init__(self, base_url: str, *, http: httpx.Client | None = None, timeout_s: float = 30.0):
        self._http = http or httpx.Client(base_url=base_url.rstrip("/"), timeout=timeout_s)

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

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
    def _json_object(resp: httpx.Response, url: str) -> dict[str, Any]:
        try:
            body = resp.json()
        except ValueError as exc:
            raise ServerError(f"{url} did not return JSON") from exc
        if not isinstance(body, dict):
            raise ServerError(f"{url} returned {type(body).__name__}, expected a JSON object")
        return body

    def object_info(self) -> dict[str, Any]:
        data = self._json_object(self._request("GET", "/object_info"), "/object_info")
        if not data:
            raise ServerError("/object_info returned an empty object")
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
        body = self._json_object(resp, "/upload/image")
        if not isinstance(body.get("name"), str) or not body["name"]:
            raise ServerError("/upload/image response lacks a 'name' string")
        # subfolder is optional by contract: ComfyUI returns "" for the input root.
        sub = body.get("subfolder")
        return f"{sub}/{body['name']}" if sub else body["name"]

    def submit(self, graph: dict[str, Any]) -> str:
        body = self._json_object(
            self._request("POST", "/prompt", json={"prompt": graph}), "/prompt"
        )
        try:
            accepted = PromptAccepted.model_validate(body)
        except ValidationError as exc:
            raise ServerError(f"/prompt response is malformed: {exc}") from exc
        if accepted.node_errors:
            raise ServerError(f"/prompt rejected the graph: {accepted.node_errors}")
        return accepted.prompt_id

    def history(self, prompt_id: str) -> HistoryEntry | None:
        url = f"/history/{prompt_id}"
        body = self._json_object(self._request("GET", url), url)
        if prompt_id not in body:
            return None
        try:
            return HistoryEntry.model_validate(body[prompt_id])
        except ValidationError as exc:
            raise ServerError(f"{url} entry is malformed: {exc}") from exc

    def download(self, filename: str, subfolder: str, kind: str) -> bytes:
        return self._request(
            "GET", "/view", params={"filename": filename, "subfolder": subfolder, "type": kind}
        ).content
