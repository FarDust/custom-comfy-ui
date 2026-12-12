"""Verify the installed ComfyUI origin middleware without starting a server."""

from __future__ import annotations

import ast
import asyncio
import logging
import sys
from pathlib import Path
from types import SimpleNamespace
from urllib import parse


class Response:
    def __init__(self, status: int = 200) -> None:
        self.status = status


def load_middleware(server: Path, lookups: list[str | None]):
    source = ast.parse(server.read_bytes())
    factory, = [
        node
        for node in source.body
        if isinstance(node, ast.FunctionDef) and node.name == "create_origin_only_middleware"
    ]

    def resolve_loopback(host: str | None) -> bool:
        lookups.append(host)
        return host in {"localhost", "::1"}

    scope = {
        "web": SimpleNamespace(middleware=lambda handler: handler, Request=object, Response=Response),
        "urllib": SimpleNamespace(parse=parse),
        "logging": logging,
        "is_loopback": resolve_loopback,
    }
    exec(compile(ast.Module(body=[factory], type_ignores=[]), str(server), "exec"), scope)
    return scope["create_origin_only_middleware"]()


async def verify(server: Path) -> None:
    lookups: list[str | None] = []
    middleware = load_middleware(server, lookups)

    async def accepted(_request: object) -> Response:
        return Response(204)

    cases = (
        ("editor.example.test", "https://editor.example.test", None, "GET", 204, []),
        ("EDITOR.example.test:8188", "https://editor.example.test", None, "GET", 204, []),
        ("editor.example.test:8188", "https://editor.example.test:8188", None, "GET", 204, []),
        ("[::1]:8188", "http://[::1]:8188", None, "GET", 204, []),
        ("editor.example.test", None, None, "GET", 204, []),
        ("editor.example.test", "https://editor.example.test", None, "OPTIONS", 200, []),
        ("editor.example.test", "https://editor.example.test", "cross-site", "GET", 403, []),
        ("localhost", "https://editor.example.test", None, "GET", 403, ["localhost"]),
        ("editor.example.test", "https://preview.example.test", None, "GET", 204, ["editor.example.test"]),
    )
    for host, origin, site, method, status, expected_lookups in cases:
        lookups.clear()
        headers = {"Host": host}
        if origin is not None:
            headers["Origin"] = origin
        if site is not None:
            headers["Sec-Fetch-Site"] = site
        actual = await middleware(SimpleNamespace(headers=headers, method=method), accepted)
        if (actual.status, lookups) != (status, expected_lookups):
            raise RuntimeError(
                f"Unexpected origin guard outcome for {host!r}, {method}, {site!r}: "
                f"status={actual.status}, lookups={lookups!r}"
            )

    invalid_port = SimpleNamespace(
        headers={"Host": "editor.example.test", "Origin": "https://editor.example.test:65536"},
        method="GET",
    )
    try:
        await middleware(invalid_port, accepted)
    except ValueError:
        return
    raise RuntimeError("Invalid origin port did not retain its validation failure")


if __name__ == "__main__":
    asyncio.run(verify(Path(sys.argv[1])))
