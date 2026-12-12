"""Native recovery of an owned gallery catalog after a DELETE-journal crash."""

import hashlib
import signal
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from uuid import UUID

import pytest
from comfy_output_gallery.adapters import sqlite as sqlite_adapter
from comfy_output_gallery.adapters.catalog_mount import CatalogStorageError
from comfy_output_gallery.cli import app
from comfy_output_gallery.composition import open_gallery
from test_catalog_recovery import cli_environment, initialize_fixture, mounted_fixture
from test_gallery import OTHER_SUBJECT, SUBJECT, manifest, write_image
from typer.testing import CliRunner

pytestmark = pytest.mark.skipif(
    sys.platform != "linux", reason="requires Linux catalog custody"
)
INTERRUPTED = UUID("22222222-0000-4000-8000-000000000002")

CRASH_WRITER = """
import os
from pathlib import Path
import signal
import sqlite3
import sys

path, subject, interrupted_id = sys.argv[1:]
connection = sqlite3.connect(path)
if connection.execute("PRAGMA journal_mode").fetchone() != ("delete",):
    raise RuntimeError("fixture did not start in DELETE journal mode")
connection.execute("PRAGMA synchronous=FULL")
connection.execute("PRAGMA foreign_keys=ON")
connection.execute("PRAGMA cache_size=4")
connection.execute("PRAGMA cache_spill=4")
connection.execute("BEGIN IMMEDIATE")
inserted = connection.execute(
    "INSERT INTO gallery_asset "
    "(id, relative_path, subject, evidence, sha256, mime_type, size, created_at) "
    "SELECT ?, 'interrupted.png', subject, evidence, sha256, mime_type, size, created_at "
    "FROM gallery_asset WHERE subject = ?",
    (interrupted_id, subject),
)
if inserted.rowcount != 1:
    raise RuntimeError("fixture did not insert one uncommitted row")
connection.execute(
    "INSERT INTO gallery_thumbnail VALUES (?, zeroblob(98304))", (interrupted_id,)
)
journal = Path(path + "-journal")
with journal.open("rb") as stream:
    header = stream.read(8)
if not connection.in_transaction or journal.stat().st_size <= 512 or not any(header):
    raise RuntimeError("fixture did not spill pages with a synced rollback journal")
print("interrupted-with-rollback-journal", flush=True)
os.kill(os.getpid(), signal.SIGKILL)
"""


@pytest.fixture
def crashed_catalog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    settings, _ = mounted_fixture(tmp_path, monkeypatch)
    initialize_fixture(settings)
    gallery = open_gallery(settings)
    alice = write_image(settings.output_root / "alice" / "committed.png")
    bob = write_image(settings.output_root / "bob" / "committed.png")
    assert gallery.import_manifest(manifest(SUBJECT, alice)) == 1
    assert gallery.import_manifest(manifest(OTHER_SUBJECT, bob)) == 1
    original = gallery.list_assets(SUBJECT, 1, None)
    assert original is not None
    child = subprocess.run(
        [
            sys.executable,
            "-c",
            CRASH_WRITER,
            str(settings.database_path),
            SUBJECT,
            str(INTERRUPTED),
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert child.returncode == -signal.SIGKILL, child.stderr
    assert child.stdout.strip() == "interrupted-with-rollback-journal"
    db = settings.database_path
    journal = db.with_name(db.name + "-journal")
    assert journal.is_file()
    with closing(sqlite_adapter.connect_catalog(db, mode="ro")) as reader:
        with pytest.raises(sqlite3.OperationalError) as failed:
            reader.execute("SELECT COUNT(*) FROM gallery_asset").fetchone()
        assert failed.value.sqlite_errorcode == sqlite3.SQLITE_READONLY_ROLLBACK
    return settings, journal, original


@pytest.mark.parametrize("entry_point", ["gallery", "backup"])
def test_owned_hot_journal_recovers_then_reopens_read_only(
    crashed_catalog, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, entry_point: str
) -> None:
    settings, journal, original = crashed_catalog
    db = settings.database_path
    original_pair = (db.read_bytes(), journal.read_bytes())
    scratch = tmp_path / "transfer"
    scratch.mkdir(mode=0o700)
    backup = scratch / "snapshot.sqlite"
    runner = CliRunner()

    def open_owned_catalog() -> None:
        if entry_point == "gallery":
            open_gallery(settings)
        else:
            result = runner.invoke(
                app,
                ["backup-catalog", str(backup)],
                env=cli_environment(settings, scratch),
            )
            assert result.exit_code == 0, result.output

    opens = []
    connect = sqlite_adapter.connect_catalog

    def track_connection(path: Path, *, mode: str, immutable: bool = False):
        if path == db:
            opens.append((mode, immutable))
        return connect(path, mode=mode, immutable=immutable)

    monkeypatch.setattr(sqlite_adapter, "connect_catalog", track_connection)
    journal.chmod(0o640)
    if entry_point == "gallery":
        with pytest.raises(CatalogStorageError, match="effective-owner custody"):
            open_owned_catalog()
    else:
        refused = runner.invoke(
            app, ["backup-catalog", str(backup)], env=cli_environment(settings, scratch)
        )
        assert refused.exit_code == 1 and "effective-owner custody" in refused.output
    assert opens == [] and not backup.exists()
    assert (db.read_bytes(), journal.read_bytes()) == original_pair

    journal.chmod(0o600)
    open_owned_catalog()
    assert opens == [("ro", False), ("rw", False), ("ro", False)]
    assert not journal.exists()
    recovered = open_gallery(settings)
    assert recovered.list_assets(SUBJECT, 1, None) == original
    assert recovered.list_assets(OTHER_SUBJECT, 1, None)[1] == 1
    assert recovered.read_thumbnail(SUBJECT, INTERRUPTED) is None
    assert recovered.list_assets(SUBJECT, 1, INTERRUPTED) is None
    if entry_point == "backup":
        with closing(sqlite_adapter.connect_catalog(backup, mode="ro")) as copied:
            assert copied.execute("PRAGMA integrity_check").fetchone() == ("ok",)
            assert copied.execute("PRAGMA foreign_key_check").fetchall() == []
            assert copied.execute("SELECT COUNT(*) FROM gallery_asset").fetchone() == (
                2,
            )
            assert copied.execute(
                "SELECT COUNT(*) FROM gallery_thumbnail WHERE asset_id = ?",
                (str(INTERRUPTED),),
            ).fetchone() == (0,)


@pytest.mark.parametrize("failure", ["opening", "schema"])
def test_unrelated_read_failure_does_not_open_writable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    settings, _ = mounted_fixture(tmp_path, monkeypatch)
    initialize_fixture(settings)
    if failure == "schema":
        with closing(sqlite3.connect(settings.database_path)) as connection:
            connection.execute("PRAGMA user_version=999")
    opens = []
    connect = sqlite_adapter.connect_catalog

    def track_connection(path: Path, *, mode: str, immutable: bool = False):
        opens.append(mode)
        if failure == "opening":
            raise sqlite3.OperationalError("catalog open failed")
        return connect(path, mode=mode, immutable=immutable)

    monkeypatch.setattr(sqlite_adapter, "connect_catalog", track_connection)
    error = sqlite3.OperationalError if failure == "opening" else CatalogStorageError
    with pytest.raises(error):
        open_gallery(settings)
    assert opens == ["ro"]


def test_restore_refuses_a_supplied_hot_journal_without_mutation(
    crashed_catalog, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, journal, _ = crashed_catalog
    scratch = tmp_path / "detached-transfer"
    scratch.mkdir(mode=0o700)
    source = scratch / "supplied.sqlite"
    source_journal = scratch / "supplied.sqlite-journal"
    original = (settings.database_path.read_bytes(), journal.read_bytes())
    for path, content in zip((source, source_journal), original, strict=True):
        path.write_bytes(content)
        path.chmod(0o600)
    target = settings.model_copy(
        update={"database_path": settings.catalog_mount / "restored.sqlite"}
    )
    monkeypatch.setattr(
        sqlite_adapter,
        "connect_catalog",
        lambda *args, **kwargs: pytest.fail("opened supplied catalog"),
    )
    result = CliRunner().invoke(
        app,
        [
            "restore-catalog",
            str(source),
            "--sha256",
            hashlib.sha256(original[0]).hexdigest(),
        ],
        env=cli_environment(target, scratch),
    )
    assert result.exit_code == 1 and "Unexpected SQLite sidecar" in result.output
    assert not target.database_path.exists()
    assert (source.read_bytes(), source_journal.read_bytes()) == original
