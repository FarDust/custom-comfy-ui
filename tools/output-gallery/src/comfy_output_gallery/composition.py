from pathlib import Path

from aiohttp import web
from jwt import PyJWKClient
from pydantic import AnyHttpUrl, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from .adapters.catalog_mount import (
    CatalogFilesystem,
    CatalogMount,
    CatalogStorageError,
    MountEntry,
)
from .adapters.catalog_recovery import TransferScratch
from .adapters.files import MountedOutput
from .adapters.http import GalleryHttp
from .adapters.oidc import KeycloakIdentity
from .adapters.sqlite import SqliteOutputCatalog
from .application import Gallery


class CatalogSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="COMFY_OUTPUT_GALLERY_")

    output_root: Path
    database_path: Path

    @model_validator(mode="after")
    def database_outside_output(self) -> "CatalogSettings":
        if self.database_path.resolve().is_relative_to(self.output_root.resolve()):
            raise ValueError(
                "gallery database must be outside the generated output mount"
            )
        return self


class MountedCatalogSettings(CatalogSettings):
    catalog_mount: Path
    catalog_mount_root: str
    catalog_mount_source: str
    catalog_filesystem: CatalogFilesystem

    def verify_mount(self) -> MountEntry:
        return CatalogMount(
            self.catalog_mount,
            self.catalog_mount_root,
            self.catalog_mount_source,
            self.catalog_filesystem,
        ).verify(self.database_path, self.output_root)


class TransferCatalogSettings(MountedCatalogSettings):
    catalog_transfer_root: Path

    def scratch_for(self, path: Path) -> TransferScratch:
        root = self.catalog_transfer_root
        for other in (self.catalog_mount, self.output_root.resolve()):
            if root.is_relative_to(other) or other.is_relative_to(root):
                raise CatalogStorageError(
                    "Transfer scratch must be separate from the catalog and output mounts."
                )
        scratch = TransferScratch(root)
        scratch.verify(path)
        return scratch


class ServerSettings(MountedCatalogSettings):
    issuer: AnyHttpUrl
    jwks_uri: AnyHttpUrl
    audience: str
    role: str
    allow_forwarded_access_token: bool = False

    @model_validator(mode="after")
    def verify_keycloak_configuration(self) -> "ServerSettings":
        if self.issuer.scheme != "https" or self.jwks_uri.scheme != "https":
            raise ValueError("Keycloak issuer and JWKS must use HTTPS")
        if (
            self.issuer.host != self.jwks_uri.host
            or self.issuer.port != self.jwks_uri.port
        ):
            raise ValueError("Keycloak issuer and JWKS must share their origin")
        if not self.audience.strip() or not self.role.strip():
            raise ValueError("Keycloak gallery audience and client role are required")
        return self


def open_gallery(settings: CatalogSettings) -> Gallery:
    verify_mount = (
        settings.verify_mount if isinstance(settings, MountedCatalogSettings) else None
    )
    return Gallery(
        MountedOutput(settings.output_root),
        SqliteOutputCatalog(settings.database_path, verify_mount=verify_mount),
    )


def create_routes(settings: ServerSettings) -> list[web.RouteDef]:
    identity = KeycloakIdentity(
        str(settings.issuer).rstrip("/"),
        settings.audience,
        settings.role,
        PyJWKClient(str(settings.jwks_uri), timeout=3),
    )
    return GalleryHttp(
        open_gallery(settings), identity, settings.allow_forwarded_access_token
    ).routes()


def create_application(settings: ServerSettings) -> web.Application:
    app = web.Application()
    app.add_routes(create_routes(settings))
    return app
