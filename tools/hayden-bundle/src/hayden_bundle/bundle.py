"""Assemble the pinned Hayden source and frontend with the scoped compatibility patch."""

from dataclasses import dataclass
from hashlib import sha256
from importlib.resources import files
from io import BytesIO
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile
from typing import Final
from zipfile import ZipFile

import httpx


@dataclass(frozen=True)
class Snapshot:
    url: str
    size: int
    sha256: str


VERSION: Final = "2.8.5"
SOURCE: Final = Snapshot(
    f"https://cdn.comfy.org/hayden/comfyui-model-manager/{VERSION}/node.zip",
    55_552,
    "216c1ba0210d3d61193c6b6ae0ce04466ed717fc3da9d9d70ea78f43581ef748",
)
FRONTEND: Final = Snapshot(
    f"https://github.com/hayden-cn/ComfyUI-Model-Manager/releases/download/v{VERSION}/dist.tar.gz",
    493_496,
    "cb015134bb57c91e3f323b20c19dc115fba99c0ba5c2d073abe05c27f9b8f55e",
)


def fetch_snapshot(client: httpx.Client, snapshot: Snapshot) -> bytes:
    content = bytearray()
    with client.stream("GET", snapshot.url) as response:
        response.raise_for_status()
        for chunk in response.iter_bytes():
            if len(content) + len(chunk) > snapshot.size:
                raise ValueError(f"Snapshot exceeds expected size: {snapshot.url}")
            content.extend(chunk)
    if len(content) != snapshot.size or sha256(content).hexdigest() != snapshot.sha256:
        raise ValueError(f"Snapshot does not match expected size and SHA-256: {snapshot.url}")
    return bytes(content)


def prepare_bundle(destination: Path, *, timeout_seconds: float) -> None:
    destination = destination.resolve()
    if destination.exists():
        raise FileExistsError(f"Choose a new bundle staging path: {destination}")
    with tempfile.TemporaryDirectory(prefix=".hayden-bundle-", dir=destination.parent) as temporary:
        stage = Path(temporary) / "bundle"
        stage.mkdir()
        with httpx.Client(timeout=timeout_seconds, follow_redirects=True) as client:
            source = fetch_snapshot(client, SOURCE)
            frontend = fetch_snapshot(client, FRONTEND)

        with ZipFile(BytesIO(source)) as snapshot:
            snapshot.extractall(stage)
        with tarfile.open(fileobj=BytesIO(frontend), mode="r:gz") as distribution:
            web_assets = [member for member in distribution.getmembers() if member.name.startswith("web/")]
            distribution.extractall(stage, members=web_assets, filter="data")

        patch = files("hayden_bundle").joinpath("data/download-contract.patch").read_bytes()
        subprocess.run(
            ["git", "apply", "--whitespace=nowarn", "-"],
            cwd=stage,
            env={**os.environ, "GIT_CEILING_DIRECTORIES": temporary},
            input=patch,
            check=True,
            timeout=timeout_seconds,
        )
        if destination.exists():
            raise FileExistsError(f"Bundle staging path appeared during assembly: {destination}")
        stage.rename(destination)
