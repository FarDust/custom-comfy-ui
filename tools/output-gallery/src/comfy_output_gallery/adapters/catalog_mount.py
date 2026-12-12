"""Verify the gallery catalog against the Linux process mount namespace."""

import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Literal


class CatalogStorageError(ValueError):
    """Required catalog storage is absent or differs from the approved identity."""


CatalogFilesystem = Literal["ext4", "xfs", "btrfs"]
SQLITE_SIDECAR_SUFFIXES = ("-wal", "-shm", "-journal")
MOUNT_ESCAPE = re.compile(r"\\(040|011|012|134)")


def require_private(metadata: os.stat_result) -> None:
    if os.name == "posix" and (
        metadata.st_uid != os.geteuid() or metadata.st_mode & 0o077
    ):
        raise CatalogStorageError(
            "Gallery storage must have private permissions and effective-owner custody."
        )


def _decode(field: str) -> str:
    return MOUNT_ESCAPE.sub(lambda match: chr(int(match[1], 8)), field)


@dataclass(frozen=True)
class MountEntry:
    target: Path
    root: str
    source: str
    filesystem: str
    mount_id: int
    device: str
    writable: bool


def read_mountinfo() -> str:
    try:
        return Path("/proc/self/mountinfo").read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        raise CatalogStorageError(
            "Linux catalog mount inventory is unavailable."
        ) from error


def _mount_entries(inventory: str) -> list[MountEntry]:
    entries = []
    try:
        for line in inventory.splitlines():
            left, right = line.split(" - ", maxsplit=1)
            mount_id, _, device, root, mountpoint, options, *_ = left.split()
            filesystem, source, super_options = right.split()
            entries.append(
                MountEntry(
                    Path(_decode(mountpoint)),
                    _decode(root),
                    _decode(source),
                    filesystem,
                    int(mount_id),
                    device,
                    "rw" in options.split(",") and "rw" in super_options.split(","),
                )
            )
    except ValueError as error:
        raise CatalogStorageError(
            "Linux catalog mount inventory is malformed."
        ) from error
    return entries


def _exact_mount(entries: list[MountEntry], target: Path) -> MountEntry:
    matches = [entry for entry in entries if entry.target == target]
    if len(matches) != 1:
        raise CatalogStorageError(
            "Catalog path must be one unambiguous dedicated mount."
        )
    return matches[0]


def mount_entry(inventory: str, target: Path) -> MountEntry:
    return _exact_mount(_mount_entries(inventory), target)


@dataclass(frozen=True)
class FileIdentity:
    device: int
    inode: int

    @classmethod
    def read_catalog(cls, path: Path, *, private: bool = False) -> "FileIdentity":
        try:
            metadata = path.lstat()
        except OSError as error:
            raise CatalogStorageError(
                "Gallery catalog must already be initialized as a regular file."
            ) from error
        if not stat.S_ISREG(metadata.st_mode):
            raise CatalogStorageError(
                "Gallery catalog must already be initialized as a regular file."
            )
        if private:
            require_private(metadata)
        return cls(metadata.st_dev, metadata.st_ino)


def sidecar_paths(database: Path) -> tuple[Path, ...]:
    return tuple(
        database.with_name(database.name + suffix) for suffix in SQLITE_SIDECAR_SUFFIXES
    )


def verify_sidecars(database: Path, catalog: FileIdentity) -> frozenset[Path]:
    verified = set()
    for path in sidecar_paths(database):
        try:
            sidecar = path.lstat()
        except FileNotFoundError:
            continue
        if (
            not stat.S_ISREG(sidecar.st_mode)
            or sidecar.st_dev != catalog.device
            or sidecar.st_ino == catalog.inode
            or sidecar.st_nlink != 1
        ):
            raise CatalogStorageError("Gallery catalog has a foreign SQLite sidecar.")
        require_private(sidecar)
        verified.add(path)
    return frozenset(verified)


@dataclass(frozen=True)
class CatalogMount:
    target: Path
    root: str
    source: str
    filesystem: CatalogFilesystem

    def verify(self, database: Path, output_root: Path) -> MountEntry:
        if (
            not self.target.is_absolute()
            or self.target == Path(self.target.anchor)
            or self.target.resolve() != self.target
            or not self.target.is_dir()
            or not os.access(self.target, os.W_OK | os.X_OK)
            or not database.is_absolute()
            or database.parent != self.target
            or database.is_symlink()
            or self.target.is_relative_to(output_root.resolve())
            or output_root.resolve().is_relative_to(self.target)
        ):
            raise CatalogStorageError(
                "Catalog requires a separate mounted directory and a direct database file."
            )
        if not self.source or not self.root.startswith("/"):
            raise CatalogStorageError(
                "Catalog mount source and absolute filesystem root are required."
            )
        require_private(self.target.lstat())
        inventory = _mount_entries(read_mountinfo())
        actual = _exact_mount(inventory, self.target)
        protected = (database, *sidecar_paths(database))
        if any(entry.target in protected for entry in inventory):
            raise CatalogStorageError(
                "The catalog file must not be a separate mount, including its sidecars."
            )
        if actual.device == _exact_mount(inventory, Path("/")).device:
            raise CatalogStorageError(
                "Catalog mount must use a filesystem separate from the runtime root."
            )
        if (actual.source, actual.root, actual.filesystem, actual.writable) != (
            self.source,
            self.root,
            self.filesystem,
            True,
        ):
            raise CatalogStorageError(
                "Catalog mount identity, filesystem or write mode differs."
            )
        return actual
