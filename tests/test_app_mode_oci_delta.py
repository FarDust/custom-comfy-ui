"""Portable OCI byte, provenance, variant and status rejection cases."""

import gzip
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from scripts import app_mode_oci_delta as delta


def json_bytes(value: object) -> bytes:
    return json.dumps(value, separators=(",", ":")).encode()


def descriptor(data: bytes, media_type: str) -> dict[str, object]:
    return {"mediaType": media_type, "digest": delta.sha256(data), "size": len(data)}


@pytest.fixture
def image_pair(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    base_layer = b"inherited compressed layer of a synthetic stock image"
    new_layer = gzip.compress(b"overlay", mtime=0)
    base_layers = [descriptor(base_layer, delta.LAYER_MEDIA)]
    new_layers = [descriptor(new_layer, delta.LAYER_MEDIA)]
    inherited = {
        "Env": ["STOCK=enabled"],
        "Labels": {"example.stock": "retained"},
        "Entrypoint": ["python", "main.py"],
        "WorkingDir": "/stable-diffusion",
    }
    config = {
        "os": "linux", "architecture": "amd64", "config": inherited,
        "rootfs": {"type": "layers", "diff_ids": [delta.sha256(b"stock")]},
    }
    stock_config = json_bytes(config)
    stock = json_bytes({
        "schemaVersion": 2, "mediaType": delta.MANIFEST_MEDIA,
        "config": descriptor(stock_config, delta.CONFIG_MEDIA), "layers": base_layers,
    })
    revision = "a" * 40
    frontend = "b" * 64
    runtime = {
        **inherited,
        "Env": ["STOCK=enabled", "COMFYUI_APP_MODE_ENABLED=false"],
        "Labels": {
            **inherited["Labels"],
            "org.opencontainers.image.revision": revision,
            "org.opencontainers.image.version": "1.9.0",
            "io.fardust.comfyui.frontend-base": delta.FRONTEND_BASE,
            "io.fardust.comfyui.frontend-tree": delta.FRONTEND_TREE,
            "io.fardust.comfyui.frontend-manifest-sha256": frontend,
        },
        "Entrypoint": delta.ENTRYPOINT,
    }
    app_config = json_bytes({
        **config, "config": runtime,
        "rootfs": {"type": "layers", "diff_ids": [delta.sha256(b"stock"), delta.sha256(b"overlay")]},
    })
    manifest = json_bytes({
        "schemaVersion": 2, "mediaType": delta.MANIFEST_MEDIA,
        "config": descriptor(app_config, delta.CONFIG_MEDIA), "layers": [*base_layers, *new_layers],
    })
    scope = delta.Scope(
        variant="comfyui", commit=revision, version="1.9.0", tag="v1.9.0", run_id=101, attempt=1,
        image_config=delta.sha256(app_config), frontend_manifest=frontend, byte_limit=16384,
    )
    monkeypatch.setitem(delta.CARRIERS, "comfyui", delta.sha256(stock))
    stock_path = tmp_path / "stock.json"
    stock_path.write_bytes(stock)
    config_path = tmp_path / "stock_config.json"
    config_path.write_bytes(stock_config)

    layout = tmp_path / "layout"
    blobs = layout / "blobs" / "sha256"
    blobs.mkdir(parents=True)
    for blob in (manifest, app_config, new_layer):
        (blobs / delta.sha256(blob).removeprefix("sha256:")).write_bytes(blob)
    (layout / "index.json").write_bytes(json_bytes({
        "schemaVersion": 2,
        "manifests": [{**descriptor(manifest, delta.MANIFEST_MEDIA), "platform": {"os": "linux", "architecture": "amd64"}}],
    }))
    # Inherited blobs are deliberately absent in the transferred working fixture.
    return layout, tmp_path / "packet", stock_path, config_path, scope


def test_seal_and_verify_the_exact_qualified_config_without_base_blobs(image_pair) -> None:
    layout, packet, stock, config, scope = image_pair
    sealed = delta.seal(layout, packet, stock, config, scope)
    assert set(entry.name for entry in packet.iterdir()) == {
        "manifest.json", "receipt.json", *(blob.digest.removeprefix("sha256:") for blob in sealed.blobs),
    }
    assert sealed.scope.image_config == scope.image_config
    assert sealed.cpu and sealed.chromium and sealed.rollback_dark
    assert delta.verify(packet, stock, config, scope, delta.sha256((packet / "receipt.json").read_bytes())) == sealed


@pytest.mark.parametrize("damage", [
    "variant", "run", "attempt", "config", "carrier", "manifest", "blob", "unexpected", "status", "status wrong type", "receipt digest",
])
def test_verifier_rejects_unqualified_or_tampered_data(image_pair, damage: str) -> None:
    layout, packet, stock, config, scope = image_pair
    sealed = delta.seal(layout, packet, stock, config, scope)
    receipt_path = packet / "receipt.json"
    receipt_digest = delta.sha256(receipt_path.read_bytes())
    match damage:
        case "variant":
            scope = scope.model_copy(update={"variant": "comfyui-cuda12.8-cudnn9-runtime"})
        case "run":
            scope = scope.model_copy(update={"run_id": 999})
        case "attempt":
            scope = scope.model_copy(update={"attempt": 2})
        case "config":
            path = packet / scope.image_config.removeprefix("sha256:")
            path.write_bytes(path.read_bytes() + b" ")
        case "carrier":
            stock.write_bytes(stock.read_bytes() + b" ")
        case "manifest":
            path = packet / "manifest.json"
            path.write_bytes(path.read_bytes() + b" ")
        case "blob":
            path = packet / sealed.blobs[-1].digest.removeprefix("sha256:")
            path.write_bytes(b"Q" * path.stat().st_size)
        case "unexpected":
            (packet / "unrequested").write_bytes(b"not allowed")
        case "status" | "status wrong type":
            rendered = sealed.model_dump()
            rendered["chromium"] = False if damage == "status" else 1
            receipt_path.write_bytes(json_bytes(rendered))
            receipt_digest = delta.sha256(receipt_path.read_bytes())
        case "receipt digest":
            receipt_digest = delta.sha256(b"wrong receipt bytes")
    with pytest.raises((ValidationError, ValueError)):
        delta.verify(packet, stock, config, scope, receipt_digest)


def test_byte_ceiling_is_enforced_before_transfer(image_pair) -> None:
    layout, packet, stock, config, scope = image_pair
    with pytest.raises(ValueError, match="artifact byte limit"):
        delta.seal(layout, packet, stock, config, scope.model_copy(update={"byte_limit": 10}))
    assert not packet.exists()


def test_valid_gzip_descriptor_cannot_replace_tested_layer_output(image_pair) -> None:
    layout, packet, stock, config, scope = image_pair
    blobs = layout / "blobs" / "sha256"
    index = json.loads((layout / "index.json").read_bytes())
    manifest = json.loads((blobs / index["manifests"][0]["digest"].removeprefix("sha256:")).read_bytes())
    replacement = gzip.compress(b"different uncompressed bytes", mtime=0)
    replaced_layer = descriptor(replacement, delta.LAYER_MEDIA)
    manifest["layers"][-1] = replaced_layer
    raw = json_bytes(manifest)
    replaced_manifest = descriptor(raw, delta.MANIFEST_MEDIA)
    (blobs / replaced_layer["digest"].removeprefix("sha256:")).write_bytes(replacement)
    (blobs / replaced_manifest["digest"].removeprefix("sha256:")).write_bytes(raw)
    index["manifests"][0].update(replaced_manifest)
    (layout / "index.json").write_bytes(json_bytes(index))

    with pytest.raises(ValueError, match="does not produce the tested config diff ID"):
        delta.seal(layout, packet, stock, config, scope)
    assert not packet.exists()


def scope_fields(scope: "delta.Scope") -> dict[str, object]:
    return json.loads(scope.model_dump_json())


@pytest.mark.parametrize("field", ["run_id", "attempt", "byte_limit"])
def test_scope_numbers_must_be_json_integers_not_strings(image_pair, field: str) -> None:
    *_, scope = image_pair
    fields = scope_fields(scope) | {field: str(scope_fields(scope)[field])}
    with pytest.raises(ValidationError, match="valid integer"):
        delta.Scope.model_validate_json(json_bytes(fields))


def test_unknown_scope_and_receipt_fields_are_rejected(image_pair) -> None:
    layout, packet, stock, config, scope = image_pair
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        delta.Scope.model_validate_json(json_bytes(scope_fields(scope) | {"unreviewed": True}))

    sealed = delta.seal(layout, packet, stock, config, scope)
    receipt_path = packet / "receipt.json"
    receipt_path.write_bytes(json_bytes(json.loads(sealed.model_dump_json()) | {"unreviewed": True}))
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        delta.verify(packet, stock, config, scope, delta.sha256(receipt_path.read_bytes()))


def test_unknown_manifest_field_is_rejected_before_sealing(image_pair) -> None:
    layout, packet, stock, config, scope = image_pair
    blobs = layout / "blobs" / "sha256"
    index = json.loads((layout / "index.json").read_bytes())
    path = blobs / index["manifests"][0]["digest"].removeprefix("sha256:")
    raw = json_bytes(json.loads(path.read_bytes()) | {"subject": {"digest": "sha256:" + "0" * 64}})
    replaced = descriptor(raw, delta.MANIFEST_MEDIA)
    (blobs / replaced["digest"].removeprefix("sha256:")).write_bytes(raw)
    index["manifests"][0].update(replaced)
    (layout / "index.json").write_bytes(json_bytes(index))
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        delta.seal(layout, packet, stock, config, scope)
    assert not packet.exists()


def test_admitted_byte_limit_is_capped_at_64_mebibytes(image_pair) -> None:
    *_, scope = image_pair
    ceiling = 64 * 1024 * 1024
    fields = scope_fields(scope)
    assert delta.Scope.model_validate_json(json_bytes(fields | {"byte_limit": ceiling})).byte_limit == ceiling
    with pytest.raises(ValidationError, match="less than or equal to 67108864"):
        delta.Scope.model_validate_json(json_bytes(fields | {"byte_limit": ceiling + 1}))
    with pytest.raises(ValidationError, match="greater than 0"):
        delta.Scope.model_validate_json(json_bytes(fields | {"byte_limit": 0}))
