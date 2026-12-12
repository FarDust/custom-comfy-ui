"""Bounded synthetic host for a real browser check of the built sidebar."""

import hashlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from aiohttp import web
from aiohttp.test_utils import TestServer
from comfy_output_gallery.adapters.catalog_recovery import initialize_catalog
from comfy_output_gallery.adapters.http import (
    ASSET_PATH,
    PROXY_TOKEN_HEADER,
    GalleryHttp,
)
from comfy_output_gallery.adapters.oidc import KeycloakIdentity
from comfy_output_gallery.application import Gallery
from comfy_output_gallery.composition import CatalogSettings, open_gallery
from cryptography.hazmat.primitives.asymmetric import rsa
from PIL import Image, ImageDraw
from test_gallery import (
    AUDIENCE,
    ISSUER,
    OTHER_SUBJECT,
    ROLE,
    SUBJECT,
    LocalSigningKey,
    access_token,
    manifest,
    write_image,
)

EXTENSION = "/extensions/scoped-gallery/"
PAGE = """<!doctype html><html lang="en"><meta charset="utf-8"><title>Gallery staging fixture</title>
<main id="comfy-extension-panel" style="width:min(100%,26rem)"></main>
<script>window.addEventListener('error', e => {
  document.documentElement.dataset.fixtureError = e.message || 'module load failed';
}, true)</script>
<script type="module" src="/extensions/scoped-gallery/scoped-output-gallery.js"></script>
"""
NATIVE_HOST_SHIM = """
export const app = {
  registerExtension(extension) { extension.setup() },
  extensionManager: {
    registerSidebarTab(tab) {
      if (tab.type !== 'custom') throw new Error('Unexpected sidebar type')
      const panel = document.querySelector('#comfy-extension-panel')
      const button = document.createElement('button')
      button.textContent = tab.title
      panel.before(button)
      button.addEventListener('click', () => {
        if (panel.firstChild) tab.destroy()
        else tab.render(panel)
      })
    }
  }
}
"""


@dataclass(frozen=True)
class ImageTransfer:
    profile: str
    kind: str
    size: int


@dataclass(frozen=True)
class Stage:
    server: TestServer
    transfers: list[ImageTransfer]


async def prepare(workspace: Path, transfers: list[ImageTransfer]) -> web.Application:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    identity = KeycloakIdentity(ISSUER, AUDIENCE, ROLE, LocalSigningKey(key))
    folder = workspace / "output"
    settings = CatalogSettings(
        output_root=folder, database_path=workspace / "catalog.sqlite"
    )
    fixture_subject = {"alice": SUBJECT, "bob": OTHER_SUBJECT}
    gallery = open_gallery_after_creating_files(folder, settings)

    @web.middleware
    async def fixture_proxy(request, handler):
        profile = request.cookies.get("gallery-fixture-profile")
        if profile in fixture_subject and request.path.startswith(ASSET_PATH):
            request = request.clone(
                headers={
                    **request.headers,
                    PROXY_TOKEN_HEADER: access_token(key, fixture_subject[profile]),
                }
            )
        response = await handler(request)
        if (
            profile in fixture_subject
            and response.status == 200
            and isinstance(response, web.Response)
        ):
            kind = request.path.rsplit("/", 1)[-1]
            if kind in ("thumbnail", "content") and isinstance(response.body, bytes):
                transfers.append(ImageTransfer(profile, kind, len(response.body)))
        return response

    async def home(_request):
        return web.Response(text=PAGE, content_type="text/html")

    async def sign_in(request):
        profile = request.match_info["profile"]
        if profile not in fixture_subject:
            raise web.HTTPNotFound
        redirect = web.HTTPSeeOther("/")
        redirect.set_cookie(
            "gallery-fixture-profile", profile, httponly=True, samesite="Strict"
        )
        raise redirect

    async def host_shim(_request):
        return web.Response(text=NATIVE_HOST_SHIM, content_type="text/javascript")

    application = web.Application(middlewares=[fixture_proxy])
    application.add_routes(GalleryHttp(gallery, identity, True).routes())
    application.add_routes(
        [
            web.get("/", home),
            web.get("/fixture/session/{profile}", sign_in),
            web.get("/scripts/app.js", host_shim),
            web.static(
                EXTENSION,
                Path(__file__).resolve().parents[1] / "comfy_extension" / "web",
            ),
        ]
    )
    return application


def open_gallery_after_creating_files(
    folder: Path, settings: CatalogSettings
) -> Gallery:
    def rendered_file(owner: str, name: str, source: Image.Image) -> dict[str, str]:
        path = folder / owner / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with source.copy() as image:
            ImageDraw.Draw(image).text((28, 24), name, fill=(255, 220, 140))
            image.save(path, quality=92)
        return {
            "path": f"{owner}/{name}",
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        }

    with Image.effect_noise((1024, 1536), 72).convert("RGB") as source:
        alice_files = [
            rendered_file("alice", f"alice-output-{index:02d}.jpg", source)
            for index in range(17)
        ]
        bob_file = rendered_file("bob", "bob-output.jpg", source)
    write_image(folder / "unowned" / "unassigned.png")
    initialize_catalog(settings.database_path, lambda: None)
    gallery = open_gallery(settings)
    gallery.import_manifest(manifest(SUBJECT, *alice_files))
    gallery.import_manifest(manifest(OTHER_SUBJECT, bob_file))
    return open_gallery(settings)


@asynccontextmanager
async def stage() -> AsyncIterator[Stage]:
    with TemporaryDirectory(prefix=".browser-fixture-", dir=Path.cwd()) as directory:
        transfers: list[ImageTransfer] = []
        application = await prepare(Path(directory), transfers)
        async with TestServer(application) as server:
            yield Stage(server, transfers)
