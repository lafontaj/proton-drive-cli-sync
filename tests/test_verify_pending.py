"""« 🔍 Vérifier ces dossiers » can be stopped and resumed (--verify-pending).

Asked in production: on a large mapping, a check that starts again from the
first folder after a stop is a blocker. The pass reads again only the folders
the base does not hold as verified (never listed, or listed before the event
stream of the mapping was followed); it asks the base when it reaches each
folder, so a folder found on the way is judged the same, and what a stopped
check had read is not read again.

The ✅✅ mark (every file compared in ONE pass) is set only by a check that
read every folder; a resumed check leaves it as it was."""

import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
import cache_on_disk  # noqa: E402
import syncdb  # noqa: E402
from test_destination_check import DEST, _setup, probe  # noqa: E402,F401


def _db(isolated_home, cfg):
    return syncdb.SyncDB(syncdb.database_path(
        str(cfg), str(isolated_home / ".proton-drive-sync")))


def _run(engine, cfg, *args):
    result = engine(cfg, *args, full_check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    return result


def _ready(engine, cfg):
    """A mapping sent, its stream started, and every folder listed after it."""
    _run(engine, cfg)
    _run(engine, cfg)
    _run(engine, cfg, "--ignore-cache")


def _listed(fake_drive, start):
    """The folders of the mapping listed since ``start`` (the destination
    check also reads the folders above it)."""
    return [c[2] for c in fake_drive.calls()[start:]
            if len(c) > 2 and c[1] == "list"
            and (c[2] == DEST or c[2].startswith(DEST + "/"))]


def _unverify(isolated_home, cfg, *paths):
    """As if these folders had been listed before the stream was followed."""
    with _db(isolated_home, cfg) as db:
        for path in paths:
            db._conn.execute(
                "UPDATE proton_listings SET listed_at = 1 WHERE remote_path = ?",
                (path,))
        db._conn.commit()


def _pending(isolated_home, cfg):
    with _db(isolated_home, cfg) as db:
        return db.unverified_folders(DEST)[0]


def _verified_mark(isolated_home, cfg):
    data = cache_on_disk.read(isolated_home, os.path.basename(str(cfg))) or {}
    return data.get("__meta__", {}).get("sha1_verified", {})


def test_only_the_folders_not_verified_are_read_again(
        probe, fake_drive, local_tree, write_mappings, engine, isolated_home):
    src, cfg = _setup(local_tree, write_mappings)
    _ready(engine, cfg)
    assert _pending(isolated_home, cfg) == []
    _unverify(isolated_home, cfg, DEST + "/sub")
    assert _pending(isolated_home, cfg) == [DEST + "/sub"]
    mark = _verified_mark(isolated_home, cfg)
    start = len(fake_drive.calls())
    result = _run(engine, cfg, "--verify-pending")
    listed = _listed(fake_drive, start)
    assert DEST + "/sub" in listed and DEST not in listed
    assert "1 folder(s) read again, 1 already verified" in result.stdout
    assert _pending(isolated_home, cfg) == []
    # Part of the mapping only: the ✅✅ mark is left as it was.
    assert _verified_mark(isolated_home, cfg) == mark


def test_a_stopped_check_resumes_where_it_was(
        probe, fake_drive, local_tree, write_mappings, engine, isolated_home):
    src, cfg = _setup(local_tree, write_mappings)
    _ready(engine, cfg)
    _unverify(isolated_home, cfg, DEST, DEST + "/sub")
    # The check stops in « sub » (its listing fails, and its second reading
    # too: a stop leaves it the same way, unread).
    fake_drive.add_fault(cmd="list", match=DEST + "/sub", mode="fail", times=2,
                         stderr="Error: network unreachable")
    engine(cfg, "--verify-pending", full_check=False)
    assert _pending(isolated_home, cfg) == [DEST + "/sub"]
    start = len(fake_drive.calls())
    result = _run(engine, cfg, "--verify-pending")
    assert _listed(fake_drive, start) == [DEST + "/sub"]
    assert "1 folder(s) read again, 1 already verified" in result.stdout
    assert _pending(isolated_home, cfg) == []


def test_a_check_that_reads_every_folder_sets_the_mark(
        probe, fake_drive, local_tree, write_mappings, engine, isolated_home):
    src, cfg = _setup(local_tree, write_mappings)
    _ready(engine, cfg)
    _unverify(isolated_home, cfg, DEST, DEST + "/sub")
    cache_path = os.path.normpath(str(src / "Up"))
    before = _verified_mark(isolated_home, cfg).get(cache_path)
    result = _run(engine, cfg, "--verify-pending")
    assert "2 folder(s) read again, 0 already verified" in result.stdout
    after = _verified_mark(isolated_home, cfg).get(cache_path)
    assert after is not None and after != before


def test_a_folder_found_on_the_way_is_judged_when_reached(
        probe, fake_drive, local_tree, write_mappings, engine, isolated_home):
    """A folder made after the last check: the base has never listed it. The
    check reads it because it asks the base when it gets there."""
    src, cfg = _setup(local_tree, write_mappings)
    _ready(engine, cfg)
    local_tree.write("Up/sub/new/w.txt", b"W", 1_000_000_000)
    start = len(fake_drive.calls())
    result = _run(engine, cfg, "--verify-pending")
    assert DEST + "/sub/new" in _listed(fake_drive, start)
    assert fake_drive.content(DEST + "/sub/new/w.txt") == b"W"
    assert "already verified" in result.stdout


def test_without_a_followed_stream_every_folder_is_read(
        fake_drive, local_tree, write_mappings, engine, isolated_home):
    src, cfg = _setup(local_tree, write_mappings)
    _run(engine, cfg)
    start = len(fake_drive.calls())
    result = _run(engine, cfg, "--verify-pending")
    listed = _listed(fake_drive, start)
    assert DEST in listed and DEST + "/sub" in listed
    assert "2 folder(s) read again, 0 already verified" in result.stdout
