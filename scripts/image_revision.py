# /// script
# requires-python = ">=3.12"
# dependencies = [
#   "typer>=0.15",
# ]
# ///
"""Read the revision label of a published image without downloading its layers.

`docker pull` transfers every layer (more than 10 GiB for the ComfyUI images)
and Artifact Registry bills that as internet egress. The image manifest and
config blob that carry the label are a few kilobytes, so this reads them with
`docker buildx imagetools inspect`, which never touches layer blobs.
As decided in docs/adr/comfyui_python312_cuda128_image_adr.md
"""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Callable
from typing import Annotated, Any, Final

import typer

REVISION_LABEL: Final = "org.opencontainers.image.revision"
DEFAULT_PLATFORM: Final = "linux/amd64"
DIGEST_REFERENCE: Final = re.compile(r"^[^\s@]+@sha256:[0-9a-f]{64}$")

Runner = Callable[..., subprocess.CompletedProcess[str]]


class ImageMetadataError(RuntimeError):
    """The registry metadata could not be read or does not carry the label."""


class MissingRevisionLabelError(ImageMetadataError):
    """The image config was read but carries no revision label."""


def inspect_command(reference: str) -> list[str]:
    """Command that prints the image config JSON (manifest and config blob only)."""
    return ["docker", "buildx", "imagetools", "inspect", reference, "--format", "{{json .Image}}"]


def select_config(document: Any, platform: str) -> dict[str, Any]:
    """Return one image config from a single-image or multi-platform result."""
    if not isinstance(document, dict) or not document:
        raise ImageMetadataError("registry returned no image config")
    if "config" in document or "rootfs" in document:
        return document
    selected = document.get(platform)
    if not isinstance(selected, dict):
        raise ImageMetadataError(
            f"image index has no {platform} config; platforms: {sorted(document)}"
        )
    return selected


def revision_from_config(config: dict[str, Any]) -> str:
    labels = (config.get("config") or {}).get("Labels") or {}
    revision = labels.get(REVISION_LABEL)
    if not isinstance(revision, str) or not revision:
        raise MissingRevisionLabelError(f"image config has no {REVISION_LABEL} label")
    return revision


def read_revision(
    reference: str,
    *,
    platform: str = DEFAULT_PLATFORM,
    run: Runner = subprocess.run,
    timeout_seconds: float = 120,
) -> str:
    """Revision label of `reference`, which must be pinned by digest."""
    if not DIGEST_REFERENCE.match(reference):
        raise ImageMetadataError(f"reference must be pinned by sha256 digest: {reference!r}")
    try:
        result = run(
            inspect_command(reference),
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        raise ImageMetadataError(f"timed out reading metadata of {reference}") from error
    if result.returncode != 0:
        raise ImageMetadataError(
            f"cannot read metadata of {reference}: exit {result.returncode}: {result.stderr.strip()[:500]}"
        )
    try:
        document = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise ImageMetadataError(f"registry metadata of {reference} is not JSON") from error
    return revision_from_config(select_config(document, platform))


app = typer.Typer(add_completion=False, help=__doc__)


@app.command()
def main(
    reference: Annotated[str, typer.Argument(help="Image reference pinned by @sha256:<digest>")],
    platform: Annotated[str, typer.Option(help="Platform to read from an image index")] = DEFAULT_PLATFORM,
) -> None:
    """Print the revision label of REFERENCE; exit 1 when it cannot be read."""
    try:
        typer.echo(read_revision(reference, platform=platform))
    except ImageMetadataError as error:
        typer.echo(f"::error::{error}", err=True)
        raise typer.Exit(1) from error


if __name__ == "__main__":
    app()
