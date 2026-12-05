import asyncio
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from aiohttp import web
from pydantic import BaseModel, Field, ValidationError

from ..application import Gallery
from ..domain import Asset, AssetUnavailable
from .oidc import GalleryAccessDenied, IdentityUnavailable, InvalidAccessToken

ASSET_PATH = "/api/output-gallery/assets"
SESSION_PATH = "/api/output-gallery/session"
PROXY_TOKEN_HEADER = "X-Auth-Request-Access-Token"
PRIVATE_HEADERS = {
    "Cache-Control": "private, no-store",
    "X-Content-Type-Options": "nosniff",
}


class SubjectResolver(Protocol):
    def authenticate(self, token: str) -> str: ...


class PageQuery(BaseModel):
    limit: int = Field(default=50, ge=1, le=100)
    after: UUID | None = None


def asset_summary(asset: Asset) -> dict[str, object]:
    timestamp = asset.created_at.isoformat().replace("+00:00", "Z")
    return {
        "id": str(asset.id),
        "name": asset.relative_path.rsplit("/", 1)[-1],
        "size": asset.size,
        "mime_type": asset.mime_type,
        "created_at": timestamp,
        "updated_at": timestamp,
        "tags": ["output"],
        "preview_url": f"{ASSET_PATH}/{asset.id}/content",
        "thumbnail_url": (
            f"{ASSET_PATH}/{asset.id}/thumbnail" if asset.has_thumbnail else None
        ),
    }


def unauthorized() -> web.HTTPUnauthorized:
    return web.HTTPUnauthorized(
        headers={**PRIVATE_HEADERS, "WWW-Authenticate": "Bearer"}
    )


@dataclass(frozen=True)
class GalleryHttp:
    gallery: Gallery
    identity: SubjectResolver
    allow_forwarded_access_token: bool = False

    def _access_token(self, request: web.Request) -> str:
        headers = request.headers.getall("Authorization", [])
        forwarded = (
            request.headers.getall(PROXY_TOKEN_HEADER, [])
            if self.allow_forwarded_access_token
            else []
        )
        if len(headers) + len(forwarded) != 1:
            raise unauthorized()
        if forwarded:
            token = forwarded[0]
        else:
            auth_type, separator, token = headers[0].partition(" ")
            if not separator or auth_type.lower() != "bearer":
                raise unauthorized()
        if not token or any(char.isspace() for char in token):
            raise unauthorized()
        return token

    async def subject(self, request: web.Request) -> str:
        token = self._access_token(request)
        try:
            return await asyncio.to_thread(self.identity.authenticate, token)
        except InvalidAccessToken as error:
            raise unauthorized() from error
        except GalleryAccessDenied as error:
            raise web.HTTPForbidden(headers=PRIVATE_HEADERS) from error
        except IdentityUnavailable as error:
            raise web.HTTPServiceUnavailable(headers=PRIVATE_HEADERS) from error

    async def list_assets(self, request: web.Request) -> web.Response:
        subject = await self.subject(request)
        try:
            query = PageQuery.model_validate(dict(request.query))
        except ValidationError as error:
            raise web.HTTPBadRequest(
                text="Invalid gallery page", headers=PRIVATE_HEADERS
            ) from error
        page = await asyncio.to_thread(
            self.gallery.list_assets, subject, query.limit, query.after
        )
        if page is None:
            raise web.HTTPNotFound(headers=PRIVATE_HEADERS)
        assets, total = page
        has_more = len(assets) > query.limit
        result = {
            "assets": [asset_summary(asset) for asset in assets[: query.limit]],
            "total": total,
            "has_more": has_more,
        }
        if has_more:
            result["next_cursor"] = str(assets[query.limit - 1].id)
        return web.json_response(result, headers=PRIVATE_HEADERS)

    async def content(self, request: web.Request) -> web.Response:
        subject = await self.subject(request)
        try:
            asset_id = UUID(request.match_info["id"])
        except ValueError as error:
            raise web.HTTPNotFound(headers=PRIVATE_HEADERS) from error
        try:
            result = await asyncio.to_thread(self.gallery.read_asset, subject, asset_id)
        except AssetUnavailable as error:
            raise web.HTTPNotFound(headers=PRIVATE_HEADERS) from error
        if result is None:
            raise web.HTTPNotFound(headers=PRIVATE_HEADERS)
        asset, content = result
        return web.Response(
            body=content, content_type=asset.mime_type, headers=PRIVATE_HEADERS
        )

    async def thumbnail(self, request: web.Request) -> web.Response:
        subject = await self.subject(request)
        try:
            asset_id = UUID(request.match_info["id"])
        except ValueError as error:
            raise web.HTTPNotFound(headers=PRIVATE_HEADERS) from error
        thumbnail = await asyncio.to_thread(
            self.gallery.read_thumbnail, subject, asset_id
        )
        if thumbnail is None:
            raise web.HTTPNotFound(headers=PRIVATE_HEADERS)
        return web.Response(
            body=thumbnail, content_type="image/webp", headers=PRIVATE_HEADERS
        )

    async def session(self, request: web.Request) -> web.Response:
        await self.subject(request)
        raise web.HTTPSeeOther("/", headers=PRIVATE_HEADERS)

    def routes(self) -> list[web.RouteDef]:
        return [
            web.get(SESSION_PATH, self.session, allow_head=False),
            web.get(ASSET_PATH, self.list_assets, allow_head=False),
            web.get(f"{ASSET_PATH}/{{id}}/content", self.content, allow_head=False),
            web.get(f"{ASSET_PATH}/{{id}}/thumbnail", self.thumbnail, allow_head=False),
        ]
