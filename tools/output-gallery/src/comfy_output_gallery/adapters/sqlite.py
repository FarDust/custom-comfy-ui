import sqlite3
from collections.abc import Callable
from contextlib import closing
from functools import cache
from pathlib import Path
from typing import Literal
from uuid import UUID

from ..domain import (
    MAX_THUMBNAIL_BYTES,
    Asset,
    ImportConflict,
    ImportManifest,
    VerifiedOutput,
)
from .catalog_mount import (
    CatalogStorageError,
    FileIdentity,
    MountEntry,
    verify_sidecars,
)

SCHEMA_VERSION = 1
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
VERSIONED_SCHEMA = f"BEGIN IMMEDIATE;\n{SCHEMA}\nPRAGMA user_version={SCHEMA_VERSION};"
FIELDS = "id, relative_path, sha256, mime_type, size, created_at"
PAGE_FIELDS = (
    FIELDS + ", EXISTS(SELECT 1 FROM gallery_thumbnail "
    "WHERE asset_id = gallery_asset.id) AS has_thumbnail"
)


def connect_catalog(
    path: Path, *, mode: Literal["ro", "rw", "rwc"], immutable: bool = False
) -> sqlite3.Connection:
    uri = f"{path.absolute().as_uri()}?mode={mode}"
    if immutable:
        uri += "&immutable=1"
    return sqlite3.connect(uri, uri=True)


SchemaFingerprint = tuple[tuple[str, str, str, str], ...]


def _schema(connection: sqlite3.Connection) -> SchemaFingerprint:
    # SQLite owns DDL normalization. Verify the actual tables, constraints,
    # foreign keys and pagination index through their canonical definitions.
    rows = connection.execute(
        "SELECT type, name, tbl_name, sql FROM sqlite_schema "
        "WHERE sql IS NOT NULL ORDER BY type, name"
    )
    return tuple(tuple(row) for row in rows)


@cache
def _expected_schema(with_thumbnail: bool) -> SchemaFingerprint:
    with closing(sqlite3.connect(":memory:")) as expected:
        expected.executescript(SCHEMA)
        if not with_thumbnail:
            expected.execute("DROP TABLE gallery_thumbnail")
        return _schema(expected)


def check_catalog_schema(
    connection: sqlite3.Connection, *, legacy: bool = False
) -> None:
    try:
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        schema = _schema(connection)
    except sqlite3.DatabaseError as error:
        raise CatalogStorageError(
            "Gallery catalog schema could not be verified."
        ) from error
    if legacy:
        if version == 0 and schema in (_expected_schema(True), _expected_schema(False)):
            return
    elif version == SCHEMA_VERSION and schema == _expected_schema(True):
        return
    raise CatalogStorageError(
        "Gallery catalog does not have the required initialized schema version."
    )


def pin_catalog(
    path: Path, verify_mount: Callable[[], MountEntry] | None = None
) -> Callable[[], None]:
    mounted = verify_mount() if verify_mount is not None else None
    private = verify_mount is not None
    initialized = FileIdentity.read_catalog(path, private=private)

    def verify() -> None:
        if verify_mount is not None and verify_mount() != mounted:
            raise CatalogStorageError(
                "The approved gallery mount changed after opening the catalog."
            )
        if FileIdentity.read_catalog(path, private=private) != initialized:
            raise CatalogStorageError(
                "The initialized gallery catalog file changed identity."
            )
        if private:
            verify_sidecars(path, initialized)

    verify()
    return verify


class SqliteOutputCatalog:
    def __init__(
        self, path: Path, verify_mount: Callable[[], MountEntry] | None = None
    ) -> None:
        self._path = path
        self._verify_storage = pin_catalog(path, verify_mount)
        with closing(self._connect()):
            pass

    def _connect(self, *, writable: bool = False) -> sqlite3.Connection:
        self._verify_storage()
        connection = connect_catalog(self._path, mode="rw" if writable else "ro")
        try:
            self._verify_storage()
            check_catalog_schema(connection)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys=ON")
        except (sqlite3.Error, CatalogStorageError):
            connection.close()
            raise
        return connection

    def register(
        self, manifest: ImportManifest, assets: tuple[VerifiedOutput, ...]
    ) -> int:
        with closing(self._connect(writable=True)) as connection, connection:
            self._verify_storage()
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
            self._verify_storage()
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
