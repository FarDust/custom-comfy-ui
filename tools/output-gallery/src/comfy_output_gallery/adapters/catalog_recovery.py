"""Explicit catalog initialization and checked online backup/restore."""

import os
import re
import sqlite3
import stat
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from hashlib import file_digest
from pathlib import Path
from shutil import copyfileobj
from tempfile import TemporaryDirectory
from time import monotonic
from typing import BinaryIO

from .catalog_mount import (
    CatalogStorageError,
    FileIdentity,
    require_private,
    sidecar_paths,
)
from .sqlite import (
    VERSIONED_SCHEMA,
    check_catalog_schema,
    connect_catalog,
    connect_verified_catalog,
)


def _refuse_sidecars(path: Path) -> None:
    for sidecar in sidecar_paths(path):
        if sidecar.exists() or sidecar.is_symlink():
            raise CatalogStorageError(
                "Unexpected SQLite sidecar; reconcile the offline catalog first."
            )


def _require_fresh(path: Path) -> None:
    _refuse_sidecars(path)
    if path.exists() or path.is_symlink():
        raise CatalogStorageError("Catalog destination already exists.")


@dataclass(frozen=True)
class TransferScratch:
    root: Path

    def verify(self, path: Path) -> None:
        if (
            not self.root.is_absolute()
            or self.root == Path(self.root.anchor)
            or self.root.resolve() != self.root
            or path.parent != self.root
            or not path.is_absolute()
        ):
            raise CatalogStorageError(
                "Transfer file must be directly inside the approved scratch directory."
            )
        metadata = self.root.lstat()
        if not stat.S_ISDIR(metadata.st_mode):
            raise CatalogStorageError("Transfer scratch is not a directory.")
        require_private(metadata)

    @contextmanager
    def open_snapshot(self, path: Path) -> Iterator[BinaryIO]:
        self.verify(path)
        _refuse_sidecars(path)
        original = FileIdentity.read_catalog(path)
        root_before = self.root.lstat()
        with _directory_fd(self.root) as directory:
            if directory is not None:
                opened = os.fstat(directory)
                require_private(opened)
                if (opened.st_dev, opened.st_ino) != (
                    root_before.st_dev,
                    root_before.st_ino,
                ):
                    raise CatalogStorageError(
                        "Transfer scratch changed identity before it could be opened."
                    )
            flags = (
                os.O_RDONLY
                | getattr(os, "O_NOFOLLOW", 0)
                | getattr(os, "O_NONBLOCK", 0)
            )
            if directory is None:
                handle = os.open(path, flags | getattr(os, "O_BINARY", 0))
            else:
                handle = os.open(path.name, flags, dir_fd=directory)
            with os.fdopen(handle, "rb") as snapshot:
                metadata = os.fstat(snapshot.fileno())
                if not stat.S_ISREG(metadata.st_mode) or (
                    FileIdentity(metadata.st_dev, metadata.st_ino) != original
                ):
                    raise CatalogStorageError(
                        "Restore input changed identity before it could be read."
                    )
                require_private(metadata)
                self.verify(path)
                yield snapshot


@contextmanager
def _directory_fd(path: Path) -> Iterator[int | None]:
    if os.name != "posix":
        # Windows can run isolated synthetic tests. Production mounting
        # requires Linux mountinfo before entering these operations.
        yield None
        return
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        yield descriptor
    finally:
        os.close(descriptor)


def pin_destination(path: Path, verify: Callable[[], object]) -> Callable[[], None]:
    expected_mount = verify()
    original = path.parent.lstat()

    def check() -> None:
        if verify() != expected_mount:
            raise CatalogStorageError("The approved destination mount changed.")
        current = path.parent.lstat()
        if (current.st_dev, current.st_ino) != (original.st_dev, original.st_ino):
            raise CatalogStorageError("Catalog destination directory changed identity.")

    return check


@contextmanager
def _new_catalog(
    destination: Path, verify_destination: Callable[[], None]
) -> Iterator[Path]:
    verify_destination()
    _require_fresh(destination)
    with (
        _directory_fd(destination.parent) as directory,
        TemporaryDirectory(
            prefix=".gallery-catalog-", dir=destination.parent
        ) as staging,
    ):
        if directory is not None:
            opened = os.fstat(directory)
            current = destination.parent.lstat()
            if (opened.st_dev, opened.st_ino) != (current.st_dev, current.st_ino):
                raise CatalogStorageError("Catalog destination changed before staging.")
        staged = Path(staging) / "catalog.sqlite"
        with staged.open("x+b") as handle:
            initial = os.fstat(handle.fileno())
            identity = FileIdentity(initial.st_dev, initial.st_ino)
            yield staged
            _refuse_sidecars(staged)
            if FileIdentity.read_catalog(staged) != identity:
                raise CatalogStorageError(
                    "The verified staged catalog changed identity."
                )
            if directory is None:
                staged.chmod(0o600)
            else:
                os.fchmod(handle.fileno(), 0o600)
            os.fsync(handle.fileno())
            verify_destination()
            _require_fresh(destination)
            try:
                if directory is None:
                    os.link(staged, destination)
                else:
                    # Linux linkat follows this procfs handle to the same inode
                    # kept open during verification, even if its name changes.
                    os.link(
                        f"/proc/self/fd/{handle.fileno()}",
                        destination.name,
                        dst_dir_fd=directory,
                        follow_symlinks=True,
                    )
            except FileExistsError as error:
                raise CatalogStorageError(
                    "Catalog destination was created concurrently."
                ) from error
            if directory is not None:
                try:
                    os.fsync(directory)
                except OSError as error:
                    raise CatalogStorageError(
                        "Catalog was linked, but destination directory durability could not be verified."
                    ) from error


def _check_integrity(database: sqlite3.Connection, *, legacy: bool = False) -> None:
    check_catalog_schema(database, legacy=legacy)
    if (
        database.execute("PRAGMA integrity_check").fetchall() != [("ok",)]
        or database.execute("PRAGMA foreign_key_check").fetchone() is not None
    ):
        raise CatalogStorageError("Gallery catalog integrity verification failed.")


def initialize_catalog(
    destination: Path, verify_destination: Callable[[], None]
) -> None:
    with (
        _new_catalog(destination, verify_destination) as staged,
        closing(connect_catalog(staged, mode="rwc")) as database,
        database,
    ):
        database.executescript(VERSIONED_SCHEMA)
        _check_integrity(database)


def migrate_catalog(path: Path, verify_storage: Callable[[], None]) -> None:
    """Upgrade a recognized legacy catalog while serving is stopped."""
    verify_storage()
    _refuse_sidecars(path)
    with closing(connect_catalog(path, mode="ro")) as database:
        verify_storage()
        check_catalog_schema(database, legacy=True)
    verify_storage()
    with closing(connect_catalog(path, mode="rw")) as database, database:
        verify_storage()
        check_catalog_schema(database, legacy=True)
        database.executescript(VERSIONED_SCHEMA)
        _check_integrity(database)
        verify_storage()


def database_sha256(path: Path) -> str:
    if path.is_symlink() or not path.is_file():
        raise CatalogStorageError("Catalog receipt requires a regular database file.")
    with path.open("rb") as contents:
        return file_digest(contents, "sha256").hexdigest()


def _backup(
    source: Path,
    staged: Path,
    verify_source: Callable[[], None],
    *,
    immutable: bool,
    legacy: bool,
    recover_hot_journal: bool = False,
) -> str:
    deadline = monotonic() + 30

    def check_progress(status: int, remaining: int, total: int) -> None:
        if monotonic() >= deadline:
            raise CatalogStorageError("SQLite online backup exceeded its time limit.")

    with (
        closing(
            connect_verified_catalog(
                source,
                verify_source,
                legacy=legacy,
                immutable=immutable,
                recover_hot_journal=recover_hot_journal,
            )
        ) as current,
        closing(connect_catalog(staged, mode="rwc")) as copy,
    ):
        current.backup(copy, pages=128, progress=check_progress, sleep=0.05)
        _check_integrity(copy, legacy=legacy)
        if copy.execute("PRAGMA journal_mode=DELETE").fetchone() != ("delete",):
            raise CatalogStorageError(
                "Could not finalize the standalone SQLite snapshot."
            )
    verify_source()
    return database_sha256(staged)


def backup_catalog(
    source: Path,
    destination: Path,
    verify_source: Callable[[], None],
    verify_destination: Callable[[], None],
    *,
    legacy: bool = False,
) -> str:
    with _new_catalog(destination, verify_destination) as staged:
        return _backup(
            source,
            staged,
            verify_source,
            immutable=False,
            legacy=legacy,
            recover_hot_journal=True,
        )


def restore_catalog(
    source: Path,
    destination: Path,
    expected_sha256: str,
    scratch: TransferScratch,
    verify_destination: Callable[[], None],
    *,
    legacy: bool = False,
) -> str:
    if not re.fullmatch(r"[0-9a-f]{64}", expected_sha256):
        raise CatalogStorageError("Restore requires a full SHA-256 receipt.")
    with (
        scratch.open_snapshot(source) as snapshot,
        _new_catalog(destination, verify_destination) as staged,
    ):
        captured = staged.with_name("restore-input.sqlite")
        with captured.open("xb") as handle:
            copyfileobj(snapshot, handle)
        if database_sha256(captured) != expected_sha256:
            raise CatalogStorageError(
                "Restore source does not match the expected SHA-256."
            )
        return _backup(captured, staged, lambda: None, immutable=True, legacy=legacy)
