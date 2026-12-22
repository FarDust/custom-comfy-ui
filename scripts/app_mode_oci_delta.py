# /// script
# requires-python = ">=3.12"
# dependencies = ["pydantic>=2,<3", "typer>=0.12,<1"]
# ///
"""Verify and transfer the qualified App Mode OCI delta without loading it in the publisher."""

from __future__ import annotations

import gzip
import hashlib
import shutil
from pathlib import Path
from typing import Annotated, Literal

import typer
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator

MANIFEST_MEDIA = "application/vnd.oci.image.manifest.v1+json"
CONFIG_MEDIA = "application/vnd.oci.image.config.v1+json"
LAYER_MEDIA = "application/vnd.oci.image.layer.v1.tar+gzip"
MAX_DELTA_BYTES = 64 * 1024 * 1024
MAX_EXPANDED_DELTA_BYTES = 256 * 1024 * 1024
MAX_METADATA_BYTES = 256 * 1024
FRONTEND_TREE = "a727f9642c9eaab007d58b4f82955d958a92c223"
FRONTEND_BASE = "bbd4f88a9dd8e0f91d7b027d3f44b578b170e560"
CARRIER_REMOTE = "us-central1-docker.pkg.dev/landing-fardust/public-docker"
CARRIERS = {
    "comfyui": "sha256:6f9fa404ff73b03f77c24bc3d6d5a50a44f466e00cfbb9c7f6943d7fd9606843",
    "comfyui-cuda12.8-cudnn9-runtime": "sha256:e6ffb5f5084599c04906562a5f88063ff18d06ba3c69bed03d3d104fb2284c47",
}
ENTRYPOINT = ["python", "-u", "/opt/comfy-app-mode/launch.py"]
Hex = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Digest = Annotated[str, Field(pattern=r"^sha256:[0-9a-f]{64}$")]
Revision = Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")]
Variant = Literal["comfyui", "comfyui-cuda12.8-cudnn9-runtime"]
ReleaseName = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_.-]{0,127}$")]


class TypedJSON(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Descriptor(TypedJSON):
    mediaType: str
    digest: Digest
    size: int = Field(gt=0)
    annotations: dict[str, str] = Field(default_factory=dict)


class ImageManifest(TypedJSON):
    schemaVersion: Literal[2]
    mediaType: Literal[MANIFEST_MEDIA]
    config: Descriptor
    layers: list[Descriptor] = Field(min_length=1)
    annotations: dict[str, str] = Field(default_factory=dict)


class Platform(TypedJSON):
    os: Literal["linux"]
    architecture: Literal["amd64"]


class IndexEntry(Descriptor):
    platform: Platform | None = None


class ImageIndex(TypedJSON):
    schemaVersion: Literal[2]
    mediaType: Literal["application/vnd.oci.image.index.v1+json"] = "application/vnd.oci.image.index.v1+json"
    annotations: dict[str, str] = Field(default_factory=dict)
    manifests: list[IndexEntry] = Field(min_length=1, max_length=1)


class ImageConfig(BaseModel):
    model_config = ConfigDict(extra="allow", strict=True)
    os: Literal["linux"]
    architecture: Literal["amd64"]
    config: dict[str, object]
    rootfs: dict[str, object]


class Scope(TypedJSON):
    variant: Variant
    commit: Revision
    version: ReleaseName
    tag: ReleaseName
    run_id: int = Field(gt=0)
    attempt: int = Field(gt=0)
    image_config: Digest
    frontend_manifest: Hex
    byte_limit: int = Field(gt=0, le=MAX_DELTA_BYTES)


class Receipt(TypedJSON):
    scope: Scope
    carrier_manifest: Digest
    manifest_digest: Digest
    blobs: list[Descriptor] = Field(min_length=2, max_length=16)
    layer_diff_ids: list[Digest] = Field(min_length=1, max_length=15)
    cpu: StrictBool
    chromium: StrictBool
    rollback_dark: StrictBool

    @field_validator("cpu", "chromium", "rollback_dark")
    @classmethod
    def require_pass(cls, value: bool) -> bool:
        if not value:
            raise ValueError("OCI qualification requires each native witness to pass")
        return value


def sha256(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def require_file(path: Path, limit: int) -> int:
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Expected regular OCI input {path.name}")
    size = path.stat().st_size
    if not 0 < size <= limit:
        raise ValueError(f"OCI input {path.name} exceeds its byte limit or is empty")
    return size


def read_metadata(path: Path) -> bytes:
    require_file(path, MAX_METADATA_BYTES)
    return path.read_bytes()


def verified_blob(path: Path, descriptor: Descriptor, limit: int) -> None:
    if require_file(path, limit) != descriptor.size:
        raise ValueError(f"OCI size mismatch for {path.name}")
    with path.open("rb") as stream:
        actual = "sha256:" + hashlib.file_digest(stream, "sha256").hexdigest()
    if actual != descriptor.digest:
        raise ValueError(f"OCI digest mismatch for {path.name}")


def check_runtime(config: ImageConfig, base: ImageConfig, scope: Scope, layer_count: int) -> list[str]:
    permitted_metadata = {"created", "history"}
    if (config.model_extra or {}).keys() - permitted_metadata != (base.model_extra or {}).keys() - permitted_metadata:
        raise ValueError("OCI overlay changed platform metadata fields")
    for name, value in (base.model_extra or {}).items():
        if name not in permitted_metadata and (config.model_extra or {})[name] != value:
            raise ValueError("OCI overlay changed inherited platform metadata values")
    previous = dict(base.config)
    result = dict(config.config)
    previous_env = previous.pop("Env", None)
    new_env = result.pop("Env", None)
    previous_labels = previous.pop("Labels", None)
    new_labels = result.pop("Labels", None)
    previous.pop("Entrypoint", None)
    actual_entrypoint = result.pop("Entrypoint", None)
    if result != previous or actual_entrypoint != ENTRYPOINT:
        raise ValueError("OCI overlay changed an inherited runtime setting")
    if not isinstance(previous_env, list) or new_env != [*previous_env, "COMFYUI_APP_MODE_ENABLED=false"]:
        raise ValueError("OCI overlay environment did not preserve the stock carrier defaults")
    if not isinstance(previous_labels, dict) or new_labels != {
        **previous_labels,
        "org.opencontainers.image.revision": scope.commit,
        "org.opencontainers.image.version": scope.version,
        "io.fardust.comfyui.frontend-base": FRONTEND_BASE,
        "io.fardust.comfyui.frontend-tree": FRONTEND_TREE,
        "io.fardust.comfyui.frontend-manifest-sha256": scope.frontend_manifest,
    }:
        raise ValueError("OCI overlay revision or provenance labels differ")
    original_ids = base.rootfs["diff_ids"]
    overlay_ids = config.rootfs["diff_ids"]
    if (
        config.rootfs["type"] != "layers" or base.rootfs["type"] != "layers"
        or not isinstance(original_ids, list) or not isinstance(overlay_ids, list)
        or len(overlay_ids) != layer_count or overlay_ids[:len(original_ids)] != original_ids
    ):
        raise ValueError("OCI overlay does not retain the signed base root filesystem")
    return overlay_ids[len(original_ids):]


def plan(
    candidate: bytes, candidate_config: bytes, carrier: bytes, carrier_config: bytes, scope: Scope,
) -> Receipt:
    pinned = CARRIERS[scope.variant]
    if sha256(carrier) != pinned:
        raise ValueError("OCI carrier manifest differs from the signed variant")
    original = ImageManifest.model_validate_json(carrier)
    manifest = ImageManifest.model_validate_json(candidate)
    if manifest.config.mediaType != CONFIG_MEDIA or original.config.mediaType != CONFIG_MEDIA:
        raise ValueError("Expected OCI image config descriptors")
    if (
        manifest.config.digest != scope.image_config
        or sha256(candidate_config) != scope.image_config
        or len(candidate_config) != manifest.config.size
        or sha256(carrier_config) != original.config.digest
        or len(carrier_config) != original.config.size
    ):
        raise ValueError("OCI config differs from the tested image or pinned carrier")
    prefix_length = len(original.layers)
    if manifest.layers[:prefix_length] != original.layers or len(manifest.layers) <= prefix_length:
        raise ValueError("OCI overlay does not retain the exact signed carrier layer prefix")
    new_layers = manifest.layers[prefix_length:]
    if any(layer.mediaType != LAYER_MEDIA for layer in new_layers):
        raise ValueError("OCI delta requires only gzip-compressed image layers")
    blobs = [manifest.config, *new_layers]
    if {blob.digest for blob in blobs} & {layer.digest for layer in original.layers}:
        raise ValueError("OCI delta includes a protected inherited base blob")
    if len({blob.digest for blob in blobs}) != len(blobs):
        raise ValueError("OCI overlay contains a duplicate delta blob")
    layer_diff_ids = check_runtime(
        ImageConfig.model_validate_json(candidate_config), ImageConfig.model_validate_json(carrier_config),
        scope, len(manifest.layers),
    )
    return Receipt(
        scope=scope, carrier_manifest=pinned, manifest_digest=sha256(candidate), blobs=blobs,
        layer_diff_ids=layer_diff_ids,
        cpu=True, chromium=True, rollback_dark=True,
    )


def blob_path(layout: Path, descriptor: Descriptor) -> Path:
    hashes = layout / "blobs" / "sha256"
    if (layout / "blobs").is_symlink() or hashes.is_symlink():
        raise ValueError("OCI layout blob directories must be regular directories")
    return hashes / descriptor.digest.removeprefix("sha256:")


def verify_content(paths: list[Path], receipt: Receipt) -> None:
    for path, blob in zip(paths, receipt.blobs, strict=True):
        verified_blob(path, blob, receipt.scope.byte_limit)

    remaining = MAX_EXPANDED_DELTA_BYTES
    for path, diff_id in zip(paths[1:], receipt.layer_diff_ids, strict=True):
        digest = hashlib.sha256()
        with gzip.open(path, "rb") as layer:
            while chunk := layer.read(min(1024 * 1024, remaining + 1)):
                remaining -= len(chunk)
                if remaining < 0:
                    raise ValueError("Expanded OCI delta exceeds 256 MiB")
                digest.update(chunk)
        if "sha256:" + digest.hexdigest() != diff_id:
            raise ValueError("OCI delta layer does not produce the tested config diff ID")


def artifact_limit(receipt: Receipt, manifest: bytes, encoded: bytes) -> None:
    size = sum(blob.size for blob in receipt.blobs) + len(manifest) + len(encoded)
    if size > receipt.scope.byte_limit:
        raise ValueError("OCI delta exceeds its admitted artifact byte limit")


def seal(layout: Path, packet: Path, carrier: Path, carrier_config: Path, scope: Scope) -> Receipt:
    if layout.is_symlink() or not layout.is_dir():
        raise ValueError("Expected a regular OCI build layout")
    index = ImageIndex.model_validate_json(read_metadata(layout / "index.json"))
    [entry] = index.manifests
    if entry.mediaType != MANIFEST_MEDIA:
        raise ValueError("Expected one linux/amd64 OCI image, without attestation manifests")
    candidate = read_metadata(blob_path(layout, entry))
    if len(candidate) != entry.size or sha256(candidate) != entry.digest:
        raise ValueError("OCI layout index does not identify its manifest bytes")
    manifest = ImageManifest.model_validate_json(candidate)
    config = read_metadata(blob_path(layout, manifest.config))
    receipt = plan(candidate, config, read_metadata(carrier), read_metadata(carrier_config), scope)
    encoded = receipt.model_dump_json().encode()
    artifact_limit(receipt, candidate, encoded)
    verify_content([blob_path(layout, blob) for blob in receipt.blobs], receipt)

    packet.mkdir(mode=0o700)
    (packet / "manifest.json").write_bytes(candidate)
    for blob in receipt.blobs:
        shutil.copyfile(blob_path(layout, blob), packet / blob.digest.removeprefix("sha256:"))
    (packet / "receipt.json").write_bytes(encoded)
    return receipt


def verify(packet: Path, carrier: Path, carrier_config: Path, scope: Scope, receipt_digest: str) -> Receipt:
    if packet.is_symlink() or not packet.is_dir():
        raise ValueError("Expected one regular OCI delta artifact directory")
    encoded = read_metadata(packet / "receipt.json")
    if sha256(encoded) != receipt_digest:
        raise ValueError("OCI artifact receipt differs from the qualification job output")
    reported = Receipt.model_validate_json(encoded)
    if reported.scope != scope:
        raise ValueError("OCI artifact scope differs from this variant, run, attempt, or checkout")
    candidate = read_metadata(packet / "manifest.json")
    config = read_metadata(packet / scope.image_config.removeprefix("sha256:"))
    expected = plan(candidate, config, read_metadata(carrier), read_metadata(carrier_config), scope)
    if reported != expected:
        raise ValueError("OCI artifact receipt does not describe the qualified manifest and blobs")
    artifact_limit(expected, candidate, encoded)
    paths = {blob.digest.removeprefix("sha256:") for blob in expected.blobs}
    if {entry.name for entry in packet.iterdir()} != paths | {"manifest.json", "receipt.json"}:
        raise ValueError("OCI delta artifact has missing or unexpected entries")
    verify_content([packet / blob.digest.removeprefix("sha256:") for blob in expected.blobs], expected)
    return expected


app = typer.Typer(add_completion=False, pretty_exceptions_show_locals=False)


@app.command("seal")
def seal_command(layout: Path, packet: Path, carrier: Path, carrier_config: Path, scope_file: Path) -> None:
    scope = Scope.model_validate_json(read_metadata(scope_file))
    seal(layout, packet, carrier, carrier_config, scope)
    typer.echo(sha256(read_metadata(packet / "receipt.json")))


@app.command("verify")
def verify_command(packet: Path, carrier: Path, carrier_config: Path, scope_file: Path, receipt_digest: str) -> None:
    scope = Scope.model_validate_json(read_metadata(scope_file))
    receipt = verify(packet, carrier, carrier_config, scope, receipt_digest)
    typer.echo(receipt.model_dump_json())


if __name__ == "__main__":
    app()
