"""Linux crash recovery for a disposable gallery catalog with an active WAL."""

import signal
import subprocess
import sys
from pathlib import Path
from uuid import UUID

import pytest

from comfy_output_gallery.composition import open_gallery
from test_catalog_recovery import initialize_fixture, mounted_fixture
from test_gallery import OTHER_SUBJECT, SUBJECT, manifest, write_image


CRASH_WRITER = """
import os
from pathlib import Path
import signal
import sqlite3
import sys

path, subject, interrupted_id = sys.argv[1:]
connection = sqlite3.connect(path)
if connection.execute("PRAGMA journal_mode=WAL").fetchone() != ("wal",):
    raise RuntimeError("fixture did not enter WAL mode")
connection.execute("PRAGMA wal_autocheckpoint=0")
connection.execute("PRAGMA cache_size=4")
connection.execute("PRAGMA cache_spill=4")
connection.execute("PRAGMA foreign_keys=ON")
wal = Path(path + "-wal")
initial_size = wal.stat().st_size if wal.exists() else 0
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
# A thumbnail spanning many pages forces dirty pages into WAL with a tiny cache.
connection.execute(
    "INSERT INTO gallery_thumbnail VALUES (?, zeroblob(98304))", (interrupted_id,)
)
if not connection.in_transaction or wal.stat().st_size <= max(32, initial_size):
    raise RuntimeError("fixture did not write uncommitted WAL frames")
print("interrupted-with-uncommitted-wal-frames", flush=True)
os.kill(os.getpid(), signal.SIGKILL)
"""


@pytest.mark.skipif(
    sys.platform != "linux", reason="requires Linux SIGKILL and mounted catalog custody"
)
def test_reopen_preserves_only_committed_assets_after_writer_crash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, _ = mounted_fixture(tmp_path, monkeypatch)
    initialize_fixture(settings)
    gallery = open_gallery(settings)
    first = write_image(settings.output_root / "alice" / "committed.png")
    foreign = write_image(settings.output_root / "bob" / "committed.png")
    assert gallery.import_manifest(manifest(SUBJECT, first)) == 1
    assert gallery.import_manifest(manifest(OTHER_SUBJECT, foreign)) == 1
    alice_before = gallery.list_assets(SUBJECT, 1, None)
    bob_before = gallery.list_assets(OTHER_SUBJECT, 1, None)
    assert alice_before is not None and bob_before is not None
    committed_id = alice_before[0][0].id
    interrupted_id = UUID("22222222-0000-4000-8000-000000000001")
    assert committed_id != interrupted_id
    previous_thumbnail = gallery.read_thumbnail(SUBJECT, committed_id)
    assert previous_thumbnail

    child = subprocess.run(
        [
            sys.executable,
            "-c",
            CRASH_WRITER,
            str(settings.database_path),
            SUBJECT,
            str(interrupted_id),
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert child.returncode == -signal.SIGKILL, child.stderr
    assert child.stdout.strip() == "interrupted-with-uncommitted-wal-frames"

    recovered = open_gallery(settings)
    assert recovered.list_assets(SUBJECT, 1, None) == alice_before
    assert recovered.list_assets(OTHER_SUBJECT, 1, None) == bob_before
    assert recovered.read_thumbnail(SUBJECT, committed_id) == previous_thumbnail
    assert recovered.read_thumbnail(SUBJECT, interrupted_id) is None
    assert recovered.list_assets(SUBJECT, 1, interrupted_id) is None
    assert recovered.read_thumbnail(OTHER_SUBJECT, committed_id) is None
