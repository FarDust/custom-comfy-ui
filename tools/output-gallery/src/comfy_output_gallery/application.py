from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from .domain import Asset, ImportEntry, ImportManifest, VerifiedOutput


class OutputFiles(Protocol):
    def verify(self, entry: ImportEntry) -> VerifiedOutput: ...

    def read(self, asset: Asset) -> bytes: ...


class OutputCatalog(Protocol):
    def register(
        self, manifest: ImportManifest, assets: tuple[VerifiedOutput, ...]
    ) -> int: ...

    def page(
        self, subject: str, limit: int, after: UUID | None
    ) -> tuple[list[Asset], int] | None: ...

    def find(self, subject: str, asset_id: UUID) -> Asset | None: ...

    def thumbnail(self, subject: str, asset_id: UUID) -> bytes | None: ...


@dataclass(frozen=True)
class Gallery:
    files: OutputFiles
    catalog: OutputCatalog

    def import_manifest(self, manifest: ImportManifest) -> int:
        assets = tuple(self.files.verify(entry) for entry in manifest.files)
        return self.catalog.register(manifest, assets)

    def list_assets(
        self, subject: str, limit: int, after: UUID | None
    ) -> tuple[list[Asset], int] | None:
        return self.catalog.page(subject, limit, after)

    def read_asset(self, subject: str, asset_id: UUID) -> tuple[Asset, bytes] | None:
        asset = self.catalog.find(subject, asset_id)
        if asset is None:
            return None
        return asset, self.files.read(asset)

    def read_thumbnail(self, subject: str, asset_id: UUID) -> bytes | None:
        return self.catalog.thumbnail(subject, asset_id)
