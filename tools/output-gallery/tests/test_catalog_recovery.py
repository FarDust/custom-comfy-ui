"""Qualification of mount identity, explicit creation and isolated restoration."""

import os
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from comfy_output_gallery.adapters import sqlite as sqlite_adapter
from comfy_output_gallery.adapters.catalog_mount import CatalogStorageError
from comfy_output_gallery.adapters.catalog_recovery import (
    TransferScratch,
    database_sha256,
)
from comfy_output_gallery.cli import app
from comfy_output_gallery.composition import (
    CatalogSettings,
    MountedCatalogSettings,
    open_gallery,
)
from test_gallery import OTHER_SUBJECT, SUBJECT, manifest, write_image
from typer.testing import CliRunner


def settings_for(mount: Path, output: Path) -> MountedCatalogSettings:
    return MountedCatalogSettings(
        output_root=output,
        database_path=mount / "saved outputs #1.sqlite",
        catalog_mount=mount,
        catalog_mount_root="/volumes/pinned data",
        catalog_mount_source="/dev/catalog",
        catalog_filesystem="ext4",
    )


def mount_row(settings: MountedCatalogSettings) -> str:
    root = settings.catalog_mount_root.replace(" ", r"\040")
    mount = settings.catalog_mount.as_posix().replace(" ", r"\040")
    return (
        "31 1 0:5 / / rw - overlay overlay rw\n"
        f"52 31 8:1 {root} {mount} rw - ext4 /dev/catalog rw"
    )


def cli_environment(
    settings: MountedCatalogSettings, scratch: Path | None = None
) -> dict[str, str]:
    values = {
        f"COMFY_OUTPUT_GALLERY_{key.upper()}": str(value)
        for key, value in settings.model_dump().items()
    }
    if scratch is not None:
        values["COMFY_OUTPUT_GALLERY_CATALOG_TRANSFER_ROOT"] = str(scratch)
    return values


@pytest.mark.parametrize(
    "inventory",
    [
        lambda row: "",
        lambda row: f"{row}\n{row.splitlines()[1]}",
        lambda row: row.replace("8:1", "0:5"),
        lambda row: row.replace("/dev/catalog", "/dev/another"),
        lambda row: row.replace(r"/volumes/pinned\040data", "/"),
        lambda row: row.replace(" - ext4 ", " - fuse.rclone "),
        lambda row: row.replace(" rw - ", " ro - "),
        lambda row: row.removesuffix(" rw") + " ro",
        lambda row: row.split(" - ")[0],
    ],
    ids=[
        "absent",
        "ambiguous",
        "root-device",
        "source",
        "root",
        "remote",
        "vfs-ro",
        "fs-ro",
        "malformed",
    ],
)
def test_init_refuses_unapproved_mount_without_writes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    inventory,
) -> None:
    root = tmp_path / "persistent catalog"
    root.mkdir(mode=0o700)
    settings = settings_for(root, tmp_path / "output")
    monkeypatch.setattr(
        "comfy_output_gallery.adapters.catalog_mount.read_mountinfo",
        lambda: inventory(mount_row(settings)),
    )
    result = CliRunner().invoke(app, ["init-catalog"], env=cli_environment(settings))
    assert result.exit_code == 1
    assert "Gallery initialization failed" in result.output
    assert list(root.iterdir()) == []


def test_existing_empty_file_is_never_implicitly_initialized(tmp_path: Path) -> None:
    database = tmp_path / "catalog.sqlite"
    database.touch()
    (tmp_path / "output").mkdir()
    with pytest.raises(CatalogStorageError, match="initialized schema"):
        open_gallery(
            CatalogSettings(output_root=tmp_path / "output", database_path=database)
        )
    assert database.read_bytes() == b""


def test_backup_restores_ids_cursor_thumbnail_and_owner_boundary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    output = tmp_path / "output"
    first = write_image(output / "alice" / "one.png")
    second = write_image(output / "alice" / "two.png")
    foreign = write_image(output / "bob" / "other.png")
    original, scratch, restored = (
        tmp_path / name for name in ("source mount", "owned scratch", "restored mount")
    )
    for path in (original, scratch, restored):
        path.mkdir(mode=0o700)
    source, target = settings_for(original, output), settings_for(restored, output)
    row = {"mountinfo": mount_row(source)}
    monkeypatch.setattr(
        "comfy_output_gallery.adapters.catalog_mount.read_mountinfo",
        lambda: row["mountinfo"],
    )
    runner = CliRunner()
    result = runner.invoke(app, ["init-catalog"], env=cli_environment(source))
    assert result.exit_code == 0, result.output
    gallery = open_gallery(source)
    assert gallery.import_manifest(manifest(SUBJECT, first, second)) == 2
    assert gallery.import_manifest(manifest(OTHER_SUBJECT, foreign)) == 1
    expected_foreign = gallery.list_assets(OTHER_SUBJECT, 1, None)
    expected_first, count = gallery.list_assets(SUBJECT, 1, None)
    assert count == 2
    cursor = expected_first[0].id
    expected_second, _ = gallery.list_assets(SUBJECT, 1, cursor)
    assert len(expected_second) == 1
    thumbnail = gallery.read_thumbnail(SUBJECT, cursor)
    assert thumbnail

    snapshot = scratch / "verified copy #1.sqlite"
    target_sidecar = snapshot.with_name(snapshot.name + "-wal")
    target_sidecar.write_bytes(b"preserved")
    blocked = runner.invoke(
        app, ["backup-catalog", str(snapshot)], env=cli_environment(source, scratch)
    )
    assert blocked.exit_code == 1 and "Unexpected SQLite sidecar" in blocked.output
    assert not snapshot.exists() and target_sidecar.read_bytes() == b"preserved"
    target_sidecar.unlink()
    result = runner.invoke(
        app, ["backup-catalog", str(snapshot)], env=cli_environment(source, scratch)
    )
    assert result.exit_code == 0, result.output
    digest = database_sha256(snapshot)
    assert digest in result.output

    row["mountinfo"] = mount_row(target)
    env = cli_environment(target, scratch)
    bad = runner.invoke(
        app, ["restore-catalog", str(snapshot), "--sha256", "0" * 64], env=env
    )
    assert bad.exit_code == 1 and "expected SHA-256" in bad.output
    assert list(restored.iterdir()) == []

    args = ["restore-catalog", str(snapshot), "--sha256", digest]
    restore_sidecar = target.database_path.with_name(
        target.database_path.name + "-journal"
    )
    restore_sidecar.write_bytes(b"preserved")
    blocked = runner.invoke(app, args, env=env)
    assert blocked.exit_code == 1 and "Unexpected SQLite sidecar" in blocked.output
    assert (
        not target.database_path.exists()
        and restore_sidecar.read_bytes() == b"preserved"
    )
    restore_sidecar.unlink()
    good = runner.invoke(app, args, env=env)
    assert good.exit_code == 0, good.output
    assert database_sha256(target.database_path) in good.output
    before = database_sha256(target.database_path)
    collision = runner.invoke(app, args, env=env)
    assert collision.exit_code == 1 and "already exists" in collision.output
    assert database_sha256(target.database_path) == before

    new_gallery = open_gallery(target)
    assert new_gallery.list_assets(SUBJECT, 1, None) == (expected_first, 2)
    assert new_gallery.list_assets(SUBJECT, 1, cursor) == (expected_second, 2)
    assert new_gallery.read_thumbnail(SUBJECT, cursor) == thumbnail
    assert new_gallery.read_thumbnail(OTHER_SUBJECT, cursor) is None
    assert new_gallery.list_assets(OTHER_SUBJECT, 1, None) == expected_foreign
    # The cursor cannot traverse records belonging to the other subject.
    assert new_gallery.list_assets(OTHER_SUBJECT, 1, cursor) is None


def mounted_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    mount = tmp_path / "approved"
    mount.mkdir(mode=0o700)
    output = tmp_path / "output"
    output.mkdir()
    settings = settings_for(mount, output)
    inventory = [mount_row(settings)]
    monkeypatch.setattr(
        "comfy_output_gallery.adapters.catalog_mount.read_mountinfo",
        lambda: inventory[0],
    )
    return settings, inventory


def initialize_fixture(settings: MountedCatalogSettings) -> None:
    result = CliRunner().invoke(app, ["init-catalog"], env=cli_environment(settings))
    assert result.exit_code == 0, result.output


def test_mount_drift_after_connection_is_rejected_before_schema_or_writes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings, inventory = mounted_fixture(tmp_path, monkeypatch)
    initialize_fixture(settings)
    gallery = open_gallery(settings)
    record = write_image(settings.output_root / "alice" / "candidate.png")
    baseline = settings.database_path.read_bytes()
    base_connect = sqlite_adapter.connect_catalog

    def swap_mount_after_connection(path: Path, *, mode: str, immutable: bool):
        connection = base_connect(path, mode=mode, immutable=immutable)
        assert mode == "rw"
        inventory[0] = inventory[0].replace("52 31", "61 31")
        return connection

    monkeypatch.setattr(sqlite_adapter, "connect_catalog", swap_mount_after_connection)
    with pytest.raises(CatalogStorageError, match="mount changed"):
        gallery.import_manifest(manifest(SUBJECT, record))
    assert settings.database_path.read_bytes() == baseline


def test_replaced_catalog_with_same_schema_and_mount_fails_before_write(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings, _ = mounted_fixture(tmp_path, monkeypatch)
    initialize_fixture(settings)
    gallery = open_gallery(settings)
    original = settings.database_path.rename(
        settings.database_path.with_name("retained.sqlite")
    )
    initialize_fixture(settings)
    before = settings.database_path.read_bytes()
    record = write_image(settings.output_root / "alice" / "candidate.png")
    with pytest.raises(CatalogStorageError, match="file changed identity"):
        gallery.import_manifest(manifest(SUBJECT, record))
    assert original.read_bytes() == before == settings.database_path.read_bytes()


def test_catalog_file_bind_on_approved_mount_fails_before_open(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings, inventory = mounted_fixture(tmp_path, monkeypatch)
    initialize_fixture(settings)
    before = settings.database_path.read_bytes()
    basename_mount = settings.database_path.as_posix().replace(" ", r"\040")
    inventory[0] += f"\n61 52 8:1 /different {basename_mount} rw - ext4 /dev/catalog rw"
    monkeypatch.setattr(
        sqlite_adapter,
        "connect_catalog",
        lambda *args, **kwargs: pytest.fail("Unexpected SQLite open"),
    )
    with pytest.raises(CatalogStorageError, match="file must not be a separate mount"):
        open_gallery(settings)
    assert settings.database_path.read_bytes() == before


@pytest.mark.parametrize(
    "statement",
    [
        "DROP INDEX gallery_subject_page",
        "DROP TABLE gallery_thumbnail",
        "PRAGMA user_version=999",
        "CREATE TRIGGER invalid AFTER INSERT ON gallery_asset BEGIN DELETE FROM gallery_asset; END",
    ],
)
def test_wrong_schema_never_heals_silently(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    statement: str,
) -> None:
    settings, _ = mounted_fixture(tmp_path, monkeypatch)
    initialize_fixture(settings)
    with closing(sqlite3.connect(settings.database_path)) as database:
        database.executescript(statement)
    before = settings.database_path.read_bytes()
    with pytest.raises(CatalogStorageError, match="initialized schema version"):
        open_gallery(settings)
    assert settings.database_path.read_bytes() == before


@pytest.mark.parametrize("suffix", ["-wal", "-shm", "-journal"])
def test_init_rejects_existing_sidecars_without_removing_them(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    suffix: str,
) -> None:
    settings, _ = mounted_fixture(tmp_path, monkeypatch)
    sidecar = settings.database_path.with_name(settings.database_path.name + suffix)
    sidecar.write_bytes(b"old custody")
    result = CliRunner().invoke(app, ["init-catalog"], env=cli_environment(settings))
    assert result.exit_code == 1 and "Unexpected SQLite sidecar" in result.output
    assert not settings.database_path.exists()
    assert sidecar.read_bytes() == b"old custody"


def test_backup_declines_paths_outside_private_scratch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings, _ = mounted_fixture(tmp_path, monkeypatch)
    initialize_fixture(settings)
    scratch = tmp_path / "owned"
    scratch.mkdir(mode=0o700)
    destination = tmp_path / "other.sqlite"
    result = CliRunner().invoke(
        app,
        ["backup-catalog", str(destination)],
        env=cli_environment(settings, scratch),
    )
    assert result.exit_code == 1 and "approved scratch directory" in " ".join(
        result.output.split()
    )
    assert not destination.exists()


def test_failed_legacy_integrity_check_rolls_back_schema_version(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings, _ = mounted_fixture(tmp_path, monkeypatch)
    initialize_fixture(settings)
    with closing(sqlite3.connect(settings.database_path)) as database, database:
        database.execute("PRAGMA user_version=0")
        database.execute(
            "INSERT INTO gallery_thumbnail (asset_id, webp) VALUES (?, ?)",
            ("missing-owner", b"corrupt legacy data"),
        )
    before = settings.database_path.read_bytes()
    result = CliRunner().invoke(app, ["migrate-catalog"], env=cli_environment(settings))
    assert result.exit_code == 1 and "integrity verification failed" in result.output
    assert settings.database_path.read_bytes() == before


@pytest.mark.skipif(os.name != "posix", reason="Linux file ownership and mode contract")
def test_restore_snapshot_refuses_untrusted_mode_and_symlink(tmp_path: Path) -> None:
    scratch = tmp_path / "owner"
    scratch.mkdir(mode=0o700)
    regular = scratch / "untrusted.sqlite"
    regular.write_bytes(b"no read should occur")
    regular.chmod(0o644)
    store = TransferScratch(scratch)
    with (
        pytest.raises(CatalogStorageError, match="private permissions"),
        store.open_snapshot(regular),
    ):
        pytest.fail("Snapshot bytes became readable before custody verification")
    regular.chmod(0o600)
    alias = scratch / "symlink.sqlite"
    alias.symlink_to(regular)
    with (
        pytest.raises(CatalogStorageError, match="regular file"),
        store.open_snapshot(alias),
    ):
        pytest.fail("Snapshot symlink was followed")


def test_legacy_rollback_restores_known_v0_rows_and_refuses_overwrite(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source, inventory = mounted_fixture(tmp_path, monkeypatch)
    scratch = tmp_path / "private transfer"
    target_mount = tmp_path / "rollback mount"
    for folder in (scratch, target_mount):
        folder.mkdir(mode=0o700)
    target = settings_for(target_mount, source.output_root)
    first = write_image(source.output_root / "alice" / "one.png")
    second = write_image(source.output_root / "alice" / "two.png")
    other = write_image(source.output_root / "bob" / "three.png")
    assets = [
        ("10000000-0000-0000-0000-000000000001", SUBJECT, first),
        ("10000000-0000-0000-0000-000000000002", SUBJECT, second),
        ("20000000-0000-0000-0000-000000000003", OTHER_SUBJECT, other),
    ]
    with closing(sqlite3.connect(source.database_path)) as database, database:
        # The 1.6.0 catalog uses these exact tables with no PRAGMA user_version.
        database.executescript(sqlite_adapter.SCHEMA)
        for asset_id, owner, record in assets:
            database.execute(
                "INSERT INTO gallery_asset (id, relative_path, subject, evidence, sha256, "
                "mime_type, size, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    asset_id,
                    record["path"],
                    owner,
                    "attested legacy fixture",
                    record["sha256"],
                    "image/png",
                    (source.output_root / record["path"]).stat().st_size,
                    "2026-12-12T00:00:00+00:00",
                ),
            )
            database.execute(
                "INSERT INTO gallery_thumbnail VALUES (?, ?)",
                (asset_id, b"owned thumbnail"),
            )
        assert database.execute("PRAGMA user_version").fetchone() == (0,)
    source.database_path.chmod(0o600)

    runner = CliRunner()
    snapshot = scratch / "legacy-v0.sqlite"
    env = cli_environment(source, scratch)
    rejected = runner.invoke(app, ["backup-catalog", str(snapshot)], env=env)
    assert rejected.exit_code == 1 and not snapshot.exists()
    backup = runner.invoke(app, ["backup-catalog", str(snapshot), "--legacy"], env=env)
    assert backup.exit_code == 0, backup.output
    expected = database_sha256(snapshot)
    assert expected in backup.output

    migration = runner.invoke(app, ["migrate-catalog"], env=env)
    assert migration.exit_code == 0, migration.output
    current = open_gallery(source)
    alice, total = current.list_assets(SUBJECT, 1, None)
    assert total == 2
    assert [str(asset.id) for asset in alice] == [assets[1][0], assets[0][0]]
    bob, total = current.list_assets(OTHER_SUBJECT, 1, None)
    assert [str(asset.id) for asset in bob] == [assets[2][0]] and total == 1
    assert current.list_assets(OTHER_SUBJECT, 1, alice[0].id) is None

    inventory[0] = mount_row(target)
    env = cli_environment(target, scratch)
    restore = ["restore-catalog", str(snapshot), "--sha256", expected]
    rejected = runner.invoke(app, restore, env=env)
    assert rejected.exit_code == 1 and not target.database_path.exists()
    restored = runner.invoke(app, [*restore, "--legacy"], env=env)
    assert restored.exit_code == 0, restored.output
    assert database_sha256(snapshot) == expected
    with closing(sqlite3.connect(target.database_path)) as database:
        assert database.execute("PRAGMA user_version").fetchone() == (0,)
        assert database.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert database.execute("PRAGMA foreign_key_check").fetchall() == []
        assert database.execute(
            "SELECT id, subject FROM gallery_asset ORDER BY id"
        ).fetchall() == [(asset_id, owner) for asset_id, owner, _ in assets]
        assert database.execute(
            "SELECT asset_id, webp FROM gallery_thumbnail ORDER BY asset_id"
        ).fetchall() == [(asset_id, b"owned thumbnail") for asset_id, _, _ in assets]
    before = database_sha256(target.database_path)
    collision = runner.invoke(app, [*restore, "--legacy"], env=env)
    assert collision.exit_code == 1 and "already exists" in collision.output
    assert database_sha256(target.database_path) == before


@pytest.mark.skipif(
    os.name != "posix", reason="Linux storage ownership and SQLite journal contract"
)
def test_catalog_requires_private_ownership_and_accepts_its_own_sqlite_journals(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings, _ = mounted_fixture(tmp_path, monkeypatch)
    settings.catalog_mount.chmod(0o770)
    bad = CliRunner().invoke(app, ["init-catalog"], env=cli_environment(settings))
    assert bad.exit_code == 1 and not settings.database_path.exists()
    settings.catalog_mount.chmod(0o700)
    initialize_fixture(settings)

    db = settings.database_path
    db.chmod(0o640)
    with pytest.raises(CatalogStorageError, match="private permissions"):
        open_gallery(settings)
    db.chmod(0o600)

    gallery = open_gallery(settings)
    uid = db.stat().st_uid
    with monkeypatch.context() as wrong_owner:
        wrong_owner.setattr(
            "comfy_output_gallery.adapters.catalog_mount.os.geteuid", lambda: uid + 1
        )
        with pytest.raises(CatalogStorageError, match="effective-owner custody"):
            gallery.list_assets(SUBJECT, 1, None)

    surprise = db.with_name(db.name + "-journal")
    unrelated = settings.catalog_mount / "sibling"
    unrelated.write_bytes(b"unrelated file")
    surprise.symlink_to(unrelated)
    with pytest.raises(CatalogStorageError, match="foreign SQLite sidecar"):
        gallery.list_assets(SUBJECT, 1, None)
    assert unrelated.read_bytes() == b"unrelated file"
    surprise.unlink()

    with closing(sqlite3.connect(db)) as reader:
        assert reader.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        # Pin a real WAL snapshot across the gallery writer's close.
        reader.execute("BEGIN")
        assert reader.execute("SELECT COUNT(*) FROM gallery_asset").fetchone() == (0,)
        record = write_image(settings.output_root / "alice" / "wal.png")
        assert gallery.import_manifest(manifest(SUBJECT, record)) == 1
        assert db.with_name(db.name + "-wal").is_file()
        assert db.with_name(db.name + "-shm").is_file()
        assert reader.execute("SELECT COUNT(*) FROM gallery_asset").fetchone() == (0,)
        assert gallery.list_assets(SUBJECT, 1, None)[1] == 1


@pytest.mark.skipif(
    os.name != "posix", reason="Linux procfs linkat and held inode contract"
)
def test_atomic_publication_links_verified_inode_after_stage_rename(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings, _ = mounted_fixture(tmp_path, monkeypatch)
    link = os.link
    renamed = []

    def replace_name_before_link(source, destination, **options):
        assert str(source).startswith("/proc/self/fd/")
        staged = Path(os.readlink(source))
        staged.rename(staged.with_name("original.sqlite"))
        staged.write_bytes(b"unverified replacement")
        renamed.append(staged)
        return link(source, destination, **options)

    monkeypatch.setattr(
        "comfy_output_gallery.adapters.catalog_recovery.os.link",
        replace_name_before_link,
    )
    initialize_fixture(settings)
    assert len(renamed) == 1
    assert settings.database_path.read_bytes().startswith(b"SQLite format 3")
    assert open_gallery(settings).list_assets(SUBJECT, 1, None) == ([], 0)
