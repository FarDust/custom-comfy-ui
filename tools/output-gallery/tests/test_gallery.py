import asyncio
import hashlib
import runpy
import sqlite3
import sys
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import jwt
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from comfy_output_gallery.adapters.catalog_mount import CatalogStorageError
from comfy_output_gallery.adapters.catalog_recovery import (
    initialize_catalog,
    migrate_catalog,
)
from comfy_output_gallery.adapters.http import (
    ASSET_PATH,
    PROXY_TOKEN_HEADER,
    SESSION_PATH,
    GalleryHttp,
)
from comfy_output_gallery.adapters.oidc import KeycloakIdentity
from comfy_output_gallery.cli import app as gallery_cli
from comfy_output_gallery.composition import CatalogSettings, open_gallery
from comfy_output_gallery.domain import AssetUnavailable, ImportConflict, ImportManifest
from cryptography.hazmat.primitives.asymmetric import rsa
from PIL import Image
from typer.testing import CliRunner

ISSUER = "https://keycloak.example.test/realms/test"
AUDIENCE = "comfy-gallery"
ROLE = "view-outputs"
SUBJECT = "alice-subject"
OTHER_SUBJECT = "bob-subject"


class LocalSigningKey:
    def __init__(self, key: rsa.RSAPrivateKey) -> None:
        self._key = key

    def get_signing_key_from_jwt(self, token: str) -> jwt.PyJWK:
        return jwt.PyJWK.from_json(
            jwt.algorithms.RSAAlgorithm.to_jwk(self._key.public_key())
        )


def write_image(path: Path) -> dict[str, str]:
    path.parent.mkdir(parents=True, exist_ok=True)
    shade = hashlib.sha256(path.name.encode()).digest()[0]
    Image.new("RGB", (3, 2), color=(21, 12, shade)).save(path)
    return {
        "path": f"{path.parent.name}/{path.name}",
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
    }


def manifest(subject: str, *files: dict[str, str]) -> ImportManifest:
    return ImportManifest.model_validate(
        {"evidence": "attested test fixture", "subject": subject, "files": files}
    )


def access_token(
    key: rsa.RSAPrivateKey,
    subject: str,
    **overrides: object,
) -> str:
    now = int(datetime.now(UTC).timestamp())
    payload = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": subject,
        "iat": now,
        "exp": now + 180,
        "typ": "Bearer",
        "resource_access": {AUDIENCE: {"roles": [ROLE]}},
    }
    payload.update(overrides)
    return jwt.encode(payload, key, algorithm="RS256")


def token_headers(token: str, profile: str = "spoofed") -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", "Comfy-User": profile}


def test_restart_restores_attested_assets_and_rejects_cross_subject(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    output = tmp_path / "output"
    first = write_image(output / "restored" / "earlier.png")
    second = write_image(output / "restored" / "later.png")
    other = write_image(output / "separate" / "other.png")
    write_image(output / "unowned" / "untagged.png")
    catalog_dir = tmp_path / "catalog"
    catalog_dir.mkdir(mode=0o700)
    settings = CatalogSettings(output_root=output, database_path=catalog_dir / "catalog.sqlite")
    own_manifest = manifest(SUBJECT, first, second)
    manifest_path = tmp_path / "verified.json"
    manifest_path.write_text(own_manifest.model_dump_json(), encoding="utf-8")
    initialize_catalog(settings.database_path, lambda: None)
    monkeypatch.setattr(
        "comfy_output_gallery.adapters.catalog_mount.read_mountinfo",
        lambda: (
            "31 1 0:5 / / rw - overlay overlay rw\n"
            f"52 31 8:1 /fixture {catalog_dir.as_posix()} rw - ext4 /dev/test rw"
        ),
    )
    ran = CliRunner().invoke(
        gallery_cli, ["import-manifest", str(manifest_path)],
        env={
            "COMFY_OUTPUT_GALLERY_OUTPUT_ROOT": str(output),
            "COMFY_OUTPUT_GALLERY_DATABASE_PATH": str(settings.database_path),
            "COMFY_OUTPUT_GALLERY_CATALOG_MOUNT": str(catalog_dir),
            "COMFY_OUTPUT_GALLERY_CATALOG_MOUNT_ROOT": "/fixture",
            "COMFY_OUTPUT_GALLERY_CATALOG_MOUNT_SOURCE": "/dev/test",
            "COMFY_OUTPUT_GALLERY_CATALOG_FILESYSTEM": "ext4",
        },
    )
    assert ran.exit_code == 0, ran.output
    assert "Registered 2 output files." in ran.stdout
    gallery = open_gallery(settings)
    assert gallery.import_manifest(own_manifest) == 0
    assert gallery.import_manifest(manifest(OTHER_SUBJECT, other)) == 1

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    identity = KeycloakIdentity(ISSUER, AUDIENCE, ROLE, LocalSigningKey(key))

    def new_app(*, forwarded_token: bool = False) -> web.Application:
        app = web.Application()
        app.add_routes(
            GalleryHttp(open_gallery(settings), identity, forwarded_token).routes()
        )
        return app

    async def exercise() -> None:
        alice = token_headers(access_token(key, SUBJECT), profile=OTHER_SUBJECT)
        bob = token_headers(access_token(key, OTHER_SUBJECT), profile=SUBJECT)
        async with TestClient(TestServer(new_app())) as client:
            first_page = await client.get(f"{ASSET_PATH}?limit=1", headers=alice)
            assert first_page.status == 200
            signed_in = await client.get(
                SESSION_PATH, headers=alice, allow_redirects=False
            )
            assert signed_in.status == 303
            assert signed_in.headers["Location"] == "/"
            assert (await client.get(SESSION_PATH)).status == 401
            body = await first_page.json()
            assert body["total"] == 2
            assert body["has_more"] is True
            assert body["assets"][0]["id"] == body["next_cursor"]
        async with TestClient(TestServer(new_app())) as restarted:
            reloaded = await restarted.get(f"{ASSET_PATH}?limit=1", headers=alice)
            assert await reloaded.json() == body
            cursor = body["next_cursor"]
            next_page = await restarted.get(
                f"{ASSET_PATH}?after={cursor}&limit=1", headers=alice
            )
            assert next_page.status == 200
            next_body = await next_page.json()
            assert next_body["has_more"] is False
            assert {body["assets"][0]["name"], next_body["assets"][0]["name"]} == {
                "earlier.png",
                "later.png",
            }
            image = body["assets"][0]
            thumbnail = await restarted.get(image["thumbnail_url"], headers=alice)
            assert thumbnail.status == 200
            assert thumbnail.content_type == "image/webp"
            assert thumbnail.headers["Cache-Control"] == "private, no-store"
            with Image.open(BytesIO(await thumbnail.read())) as tiny:
                assert tiny.size == (3, 2)
            assert (
                await restarted.get(image["thumbnail_url"], headers=bob)
            ).status == 404
            assert (await restarted.get(image["thumbnail_url"])).status == 401
            restored = await restarted.get(image["preview_url"], headers=alice)
            assert restored.status == 200
            assert restored.content_type == "image/png"
            digests = {"earlier.png": first["sha256"], "later.png": second["sha256"]}
            assert (
                hashlib.sha256(await restored.read()).hexdigest()
                == digests[image["name"]]
            )
            assert restored.headers["Cache-Control"] == "private, no-store"
            bob_list = await restarted.get(ASSET_PATH, headers=bob)
            assert [item["name"] for item in (await bob_list.json())["assets"]] == [
                "other.png"
            ]
            assert (
                await restarted.get(f"{ASSET_PATH}?after={cursor}", headers=bob)
            ).status == 404
            assert (
                await restarted.get(image["preview_url"], headers=bob)
            ).status == 404
            assert (
                await restarted.get(
                    image["preview_url"], headers={"Comfy-User": SUBJECT}
                )
            ).status == 401
            assert (
                await restarted.get(
                    ASSET_PATH, headers={"X-Auth-Request-User": SUBJECT}
                )
            ).status == 401
            missing_role = token_headers(access_token(key, SUBJECT, resource_access={}))
            assert (await restarted.get(ASSET_PATH, headers=missing_role)).status == 403
            for token in (
                access_token(other_key, SUBJECT),
                access_token(key, SUBJECT, aud="another-service"),
                access_token(key, SUBJECT, iss="https://wrong.example.test"),
                access_token(key, SUBJECT, typ="ID"),
                access_token(key, SUBJECT, exp=1),
            ):
                assert (
                    await restarted.get(ASSET_PATH, headers=token_headers(token))
                ).status == 401
            actual_path = output / "restored" / image["name"]
            Image.new("RGB", (3, 2), color=(240, 17, 21)).save(actual_path)
            assert (
                await restarted.get(image["preview_url"], headers=alice)
            ).status == 404
            forwarded = {PROXY_TOKEN_HEADER: access_token(key, SUBJECT)}
            assert (await restarted.get(ASSET_PATH, headers=forwarded)).status == 401
        async with TestClient(TestServer(new_app(forwarded_token=True))) as proxied:
            assert (await proxied.get(ASSET_PATH, headers=forwarded)).status == 200
            wrong_token = {PROXY_TOKEN_HEADER: access_token(other_key, SUBJECT)}
            assert (await proxied.get(ASSET_PATH, headers=wrong_token)).status == 401
            assert (
                await proxied.get(ASSET_PATH, headers=forwarded | bob)
            ).status == 401

    asyncio.run(exercise())


def test_invalid_or_conflicting_backfill_is_atomic(tmp_path: Path) -> None:
    output = tmp_path / "output"
    original = write_image(output / "owner" / "original.png")
    another = write_image(output / "owner" / "another.png")
    database_path = tmp_path / "catalog.sqlite"
    initialize_catalog(database_path, lambda: None)
    gallery = open_gallery(CatalogSettings(output_root=output, database_path=database_path))
    assert gallery.import_manifest(manifest(SUBJECT, original)) == 1
    with pytest.raises(ImportConflict):
        gallery.import_manifest(manifest(OTHER_SUBJECT, another, original))
    assert gallery.list_assets(OTHER_SUBJECT, 5, None) == ([], 0)
    with pytest.raises(AssetUnavailable):
        gallery.import_manifest(
            manifest(OTHER_SUBJECT, another, {**original, "sha256": "0" * 64})
        )
    assert gallery.list_assets(OTHER_SUBJECT, 5, None) == ([], 0)
    with pytest.raises(ValueError):
        manifest(OTHER_SUBJECT, {**original, "path": "../outside.png"})
    assert gallery.list_assets(SUBJECT, 5, None)[1] == 1


def test_catalog_storage_is_separate_from_outputs(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="outside the generated output mount"):
        CatalogSettings(output_root=tmp_path, database_path=tmp_path / "catalog.sqlite")


def test_comfy_extension_mounts_only_when_enabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = Path(__file__).resolve().parents[1] / "comfy_extension" / "__init__.py"
    extension = tmp_path / "__init__.py"
    extension.write_bytes(source.read_bytes())
    app = web.Application()
    monkeypatch.setitem(
        sys.modules,
        "server",
        SimpleNamespace(
            PromptServer=SimpleNamespace(instance=SimpleNamespace(app=app))
        ),
    )
    monkeypatch.delenv("COMFY_OUTPUT_GALLERY_ENABLED", raising=False)
    assert runpy.run_path(str(extension))["NODE_CLASS_MAPPINGS"] == {}
    assert list(app.router.routes()) == []

    output = tmp_path / "output"
    output.mkdir()
    catalog_dir = tmp_path / "catalog"
    catalog_dir.mkdir(mode=0o700)
    database_path = catalog_dir / "catalog.sqlite"
    settings = {
        "ENABLED": "true",
        "OUTPUT_ROOT": str(output),
        "DATABASE_PATH": str(database_path),
        "CATALOG_MOUNT": str(catalog_dir),
        "CATALOG_MOUNT_ROOT": "/fixture",
        "CATALOG_MOUNT_SOURCE": "/dev/test",
        "CATALOG_FILESYSTEM": "ext4",
        "ISSUER": ISSUER,
        "JWKS_URI": f"{ISSUER}/protocol/openid-connect/certs",
        "AUDIENCE": AUDIENCE,
        "ROLE": ROLE,
    }
    for name, value in settings.items():
        monkeypatch.setenv(f"COMFY_OUTPUT_GALLERY_{name}", value)

    with pytest.raises(RuntimeError, match="frontend bundle missing"):
        runpy.run_path(str(extension))
    assert list(app.router.routes()) == []

    web_directory = tmp_path / "web"
    web_directory.mkdir()
    for filename in ("scoped-output-gallery.js", "scoped-output-gallery.css"):
        (web_directory / filename).write_text("fixture", encoding="utf-8")
    with pytest.raises(CatalogStorageError, match="mount"):
        runpy.run_path(str(extension))
    assert not database_path.exists()
    monkeypatch.setattr(
        "comfy_output_gallery.adapters.catalog_mount.read_mountinfo",
        lambda: (
            "31 1 0:5 / / rw - overlay overlay rw\n"
            f"52 31 8:1 /fixture {catalog_dir.as_posix()} rw - ext4 /dev/test rw"
        ),
    )
    with pytest.raises(CatalogStorageError, match="already be initialized"):
        runpy.run_path(str(extension))
    assert not database_path.exists()
    assert list(app.router.routes()) == []
    initialize_catalog(database_path, lambda: None)
    assert runpy.run_path(str(extension))["WEB_DIRECTORY"] == "web"
    assert {route.resource.canonical for route in app.router.routes()} == {
        ASSET_PATH,
        SESSION_PATH,
        f"{ASSET_PATH}/{{id}}/content",
        f"{ASSET_PATH}/{{id}}/thumbnail",
    }
    assert database_path.is_file()


def test_reimport_fills_legacy_thumbnail_and_preserves_asset_id(tmp_path: Path) -> None:
    output = tmp_path / "output"
    original = write_image(output / "owner" / "existing.png")
    catalog_dir = tmp_path / "catalog"
    catalog_dir.mkdir(mode=0o700)
    settings = CatalogSettings(output_root=output, database_path=catalog_dir / "catalog.sqlite")
    initialize_catalog(settings.database_path, lambda: None)
    gallery = open_gallery(settings)
    receipt = manifest(SUBJECT, original)
    assert gallery.import_manifest(receipt) == 1
    initial = gallery.list_assets(SUBJECT, 1, None)[0][0]
    assert initial.has_thumbnail
    with sqlite3.connect(settings.database_path) as database:
        database.execute("DROP TABLE gallery_thumbnail")
        database.execute("PRAGMA user_version=0")

    before = settings.database_path.read_bytes()
    with pytest.raises(CatalogStorageError, match="initialized schema version"):
        open_gallery(settings)
    assert settings.database_path.read_bytes() == before
    migrate_catalog(settings.database_path, lambda: None)
    reopened = open_gallery(settings)
    old = reopened.list_assets(SUBJECT, 1, None)[0][0]
    assert old.id == initial.id
    assert not old.has_thumbnail
    assert reopened.read_thumbnail(SUBJECT, old.id) is None
    assert reopened.import_manifest(receipt) == 0
    restored = reopened.list_assets(SUBJECT, 1, None)[0][0]
    assert restored.id == old.id
    assert restored.has_thumbnail
    assert reopened.read_thumbnail(SUBJECT, restored.id)
    assert reopened.read_thumbnail(OTHER_SUBJECT, restored.id) is None
