import sqlite3
from contextlib import closing
from pathlib import Path
from uuid import UUID

from ..domain import (
    MAX_THUMBNAIL_BYTES,
    Asset,
    ImportConflict,
    ImportManifest,
    VerifiedOutput,
)

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS gallery_asset (
    id TEXT PRIMARY KEY NOT NULL,
    relative_path TEXT UNIQUE NOT NULL,
    subject TEXT NOT NULL,
    evidence TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    mime_type TEXT NOT NULL,
    size INTEGER NOT NULL,
    created_at TEXT NOT NULL
) STRICT;
CREATE INDEX IF NOT EXISTS gallery_subject_page
ON gallery_asset (subject, created_at DESC, id DESC);
CREATE TABLE IF NOT EXISTS gallery_thumbnail (
    asset_id TEXT PRIMARY KEY NOT NULL REFERENCES gallery_asset(id) ON DELETE CASCADE,
    webp BLOB NOT NULL CHECK (length(webp) BETWEEN 1 AND {MAX_THUMBNAIL_BYTES})
) STRICT;
"""
FIELDS = "id, relative_path, sha256, mime_type, size, created_at"
PAGE_FIELDS = (
    FIELDS + ", EXISTS(SELECT 1 FROM gallery_thumbnail "
    "WHERE asset_id = gallery_asset.id) AS has_thumbnail"
)


class SqliteOutputCatalog:
    def __init__(self, path: Path) -> None:
        self._path = path
        with closing(self._connect()) as connection:
            connection.executescript(SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self._path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        return connection

    def register(
        self, manifest: ImportManifest, assets: tuple[VerifiedOutput, ...]
    ) -> int:
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            added = 0
            for verified in assets:
                asset = verified.asset
                existing = connection.execute(
                    "SELECT id, subject, sha256 FROM gallery_asset WHERE relative_path = ?",
                    (asset.relative_path,),
                ).fetchone()
                if existing is not None:
                    if (existing["subject"], existing["sha256"]) != (
                        manifest.subject,
                        asset.sha256,
                    ):
                        raise ImportConflict(
                            "output path already registered with different ownership or content"
                        )
                    asset_id = existing["id"]
                else:
                    asset_id = str(asset.id)
                    connection.execute(
                        f"INSERT INTO gallery_asset ({FIELDS}, subject, evidence) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            asset_id,
                            asset.relative_path,
                            asset.sha256,
                            asset.mime_type,
                            asset.size,
                            asset.created_at.isoformat(timespec="microseconds"),
                            manifest.subject,
                            manifest.evidence,
                        ),
                    )
                    added += 1
                connection.execute(
                    "INSERT INTO gallery_thumbnail (asset_id, webp) VALUES (?, ?) "
                    "ON CONFLICT(asset_id) DO NOTHING",
                    (asset_id, verified.thumbnail),
                )
            return added

    def page(
        self, subject: str, limit: int, after: UUID | None
    ) -> tuple[list[Asset], int] | None:
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN")
            total = connection.execute(
                "SELECT COUNT(*) FROM gallery_asset WHERE subject = ?", (subject,)
            ).fetchone()[0]
            if after is None:
                records = connection.execute(
                    f"SELECT {PAGE_FIELDS} FROM gallery_asset WHERE subject = ? "
                    "ORDER BY created_at DESC, id DESC LIMIT ?",
                    (subject, limit + 1),
                ).fetchall()
            else:
                cursor = connection.execute(
                    "SELECT created_at, id FROM gallery_asset WHERE subject = ? AND id = ?",
                    (subject, str(after)),
                ).fetchone()
                if cursor is None:
                    return None
                records = connection.execute(
                    f"SELECT {PAGE_FIELDS} FROM gallery_asset WHERE subject = ? "
                    "AND (created_at, id) < (?, ?) ORDER BY created_at DESC, id DESC LIMIT ?",
                    (subject, cursor["created_at"], cursor["id"], limit + 1),
                ).fetchall()
            return [Asset.model_validate(dict(record)) for record in records], total

    def find(self, subject: str, asset_id: UUID) -> Asset | None:
        with closing(self._connect()) as connection:
            record = connection.execute(
                f"SELECT {FIELDS} FROM gallery_asset WHERE subject = ? AND id = ?",
                (subject, str(asset_id)),
            ).fetchone()
        return Asset.model_validate(dict(record)) if record is not None else None

    def thumbnail(self, subject: str, asset_id: UUID) -> bytes | None:
        with closing(self._connect()) as connection:
            record = connection.execute(
                "SELECT gallery_thumbnail.webp FROM gallery_thumbnail "
                "JOIN gallery_asset ON gallery_asset.id = gallery_thumbnail.asset_id "
                "WHERE gallery_asset.subject = ? AND gallery_thumbnail.asset_id = ?",
                (subject, str(asset_id)),
            ).fetchone()
        return record["webp"] if record is not None else None
