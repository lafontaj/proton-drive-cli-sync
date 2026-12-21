"""The event stream of the one-way mappings ("stream only" mode of the probe).

Each pass, and each real-time tick, asks the probe in one run where the
Proton folder of every one-way folder mapping is and what the event stream of
their volume says since the bookmark kept in the sync database. The events
about known items are applied to what the database knows of Proton
(proton_nodes), and the bookmark is moved only after. Nothing is decided from
them: these tests only check that the picture of Proton stays current. They
drive the engine with the fake CLI and the fake probe (tests/fakes/).
"""

import json

import syncdb
import remote_state

from test_destination_check import (  # noqa: F401  (pytest fixture)
    DEST, PARENT, _delete, _move, _mutate, _setup, _trash, probe)


def _db(isolated_home, cfg):
    path = syncdb.database_path(str(cfg), str(isolated_home / ".proton-drive-sync"))
    return syncdb.SyncDB(path)


def _write(fake_drive, path, data):
    _mutate(fake_drive, lambda s: remote_state.store_file(s, path, data, 1_100_000_000))


def _passes(engine, cfg, n=2):
    for _ in range(n):
        result = engine(cfg, full_check=False)
        assert result.returncode == 0, result.stdout + result.stderr
    return result


def _known(isolated_home, cfg, path):
    with _db(isolated_home, cfg) as db:
        return db.node_at(path)


def test_the_stream_starts_and_the_root_is_known(
        probe, fake_drive, local_tree, write_mappings, engine, isolated_home):
    _src, cfg = _setup(local_tree, write_mappings)
    _passes(engine, cfg)
    with _db(isolated_home, cfg) as db:
        assert db.stream_bookmarks()            # one volume followed
        scope = next(iter(db.stream_bookmarks()))
        assert db.stream_since(scope) is not None
        root = db.node_at(DEST)
        assert root is not None and root["type"] == "folder"


def test_what_the_engine_sent_is_known_as_soon_as_it_is_sent(
        probe, fake_drive, local_tree, write_mappings, engine, isolated_home):
    """The folder is read again after the send: the sent file is known with
    the id it carries on Proton, before the stream brings its creation."""
    src, cfg = _setup(local_tree, write_mappings)
    _passes(engine, cfg)
    (src / "Up" / "new.txt").write_bytes(b"NEW")
    _passes(engine, cfg, 1)                     # sends new.txt
    node = _known(isolated_home, cfg, DEST + "/new.txt")
    assert node is not None and node["claimed_size"] == 3
    assert node["sha1"] and node["revision_uid"]
    _passes(engine, cfg, 1)                     # the stream says it was created
    assert _known(isolated_home, cfg, DEST + "/new.txt")["uid"] == node["uid"]


def test_a_file_added_on_proton_is_recorded(
        probe, fake_drive, local_tree, write_mappings, engine, isolated_home):
    _src, cfg = _setup(local_tree, write_mappings)
    _passes(engine, cfg)
    _write(fake_drive, DEST + "/elsewhere.txt", b"ELSE")
    _passes(engine, cfg, 1)
    assert _known(isolated_home, cfg, DEST + "/elsewhere.txt")["claimed_size"] == 4


def test_a_folder_added_on_proton_with_content_is_recorded(
        probe, fake_drive, local_tree, write_mappings, engine, isolated_home):
    _src, cfg = _setup(local_tree, write_mappings)
    _passes(engine, cfg)
    _write(fake_drive, DEST + "/NewDir/inner.txt", b"IN")
    _passes(engine, cfg, 1)
    assert _known(isolated_home, cfg, DEST + "/NewDir")["type"] == "folder"
    assert _known(isolated_home, cfg, DEST + "/NewDir/inner.txt") is not None


def test_trashed_renamed_and_moved_out_on_proton(
        probe, fake_drive, local_tree, write_mappings, engine, isolated_home):
    _src, cfg = _setup(local_tree, write_mappings)
    _passes(engine, cfg)
    engine(cfg, "--ignore-cache", full_check=False)    # every item listed
    _write(fake_drive, DEST + "/a.txt", b"A")
    _write(fake_drive, DEST + "/b.txt", b"B")
    _write(fake_drive, DEST + "/c.txt", b"C")
    _passes(engine, cfg, 1)
    uid_b = _known(isolated_home, cfg, DEST + "/b.txt")["uid"]
    _trash(fake_drive, DEST + "/a.txt")
    _move(fake_drive, DEST + "/b.txt", DEST + "/b-renamed.txt")
    _move(fake_drive, DEST + "/c.txt", "/my-files/Elsewhere/c.txt")
    _passes(engine, cfg, 1)
    assert _known(isolated_home, cfg, DEST + "/a.txt") is None
    assert _known(isolated_home, cfg, DEST + "/b.txt") is None
    assert _known(isolated_home, cfg, DEST + "/b-renamed.txt")["uid"] == uid_b
    assert _known(isolated_home, cfg, DEST + "/c.txt") is None
    assert _known(isolated_home, cfg, "/my-files/Elsewhere/c.txt") is None


def test_a_file_deleted_for_good_on_proton_is_forgotten(
        probe, fake_drive, local_tree, write_mappings, engine, isolated_home):
    _src, cfg = _setup(local_tree, write_mappings)
    _passes(engine, cfg)
    _write(fake_drive, DEST + "/gone.txt", b"G")
    _passes(engine, cfg, 1)
    assert _known(isolated_home, cfg, DEST + "/gone.txt") is not None
    _delete(fake_drive, DEST + "/gone.txt")
    _passes(engine, cfg, 1)
    assert _known(isolated_home, cfg, DEST + "/gone.txt") is None


def test_changes_outside_the_mappings_are_only_counted(
        probe, fake_drive, local_tree, write_mappings, engine, isolated_home,
        tmp_path, monkeypatch):
    _src, cfg = _setup(local_tree, write_mappings)
    _passes(engine, cfg)
    _write(fake_drive, "/my-files/Other/x.txt", b"X")
    _passes(engine, cfg, 1)
    assert _known(isolated_home, cfg, "/my-files/Other/x.txt") is None


def test_a_refresh_asked_by_proton_restarts_the_gapless_time(
        probe, fake_drive, local_tree, write_mappings, engine, isolated_home,
        monkeypatch):
    _src, cfg = _setup(local_tree, write_mappings)
    _passes(engine, cfg)
    with _db(isolated_home, cfg) as db:
        scope = next(iter(db.stream_bookmarks()))
        before = db.stream_since(scope)
        bookmark = db.stream_bookmarks()[scope]
    monkeypatch.setenv("FAKE_PROBE_STREAM_REFRESH", "1")
    result = _passes(engine, cfg, 1)
    assert "Proton asked to read everything again" in result.stdout
    with _db(isolated_home, cfg) as db:
        assert db.stream_since(scope) > before
        assert db.stream_bookmarks()[scope] != bookmark


def test_a_dry_run_applies_nothing_and_keeps_the_bookmark(
        probe, fake_drive, local_tree, write_mappings, engine, isolated_home):
    _src, cfg = _setup(local_tree, write_mappings)
    _passes(engine, cfg)
    with _db(isolated_home, cfg) as db:
        bookmarks = db.stream_bookmarks()
    _write(fake_drive, DEST + "/dry.txt", b"D")
    result = engine(cfg, "--dry-run", full_check=False)
    assert result.returncode == 0, result.stdout
    with _db(isolated_home, cfg) as db:
        assert db.stream_bookmarks() == bookmarks
        assert db.node_at(DEST + "/dry.txt") is None
    _passes(engine, cfg, 1)                     # the real pass gets it
    assert _known(isolated_home, cfg, DEST + "/dry.txt") is not None


def test_a_failed_probe_run_keeps_the_bookmark(
        probe, fake_drive, local_tree, write_mappings, engine, isolated_home,
        monkeypatch):
    _src, cfg = _setup(local_tree, write_mappings)
    _passes(engine, cfg)
    with _db(isolated_home, cfg) as db:
        bookmarks = db.stream_bookmarks()
    _write(fake_drive, DEST + "/later.txt", b"L")
    monkeypatch.setenv("FAKE_PROBE_FAULT", "fail")
    result = engine(cfg, full_check=False)
    assert result.returncode == 0, result.stdout
    assert "Destination check inactive" in result.stdout
    with _db(isolated_home, cfg) as db:
        assert db.stream_bookmarks() == bookmarks
    monkeypatch.delenv("FAKE_PROBE_FAULT")
    _passes(engine, cfg, 1)
    assert _known(isolated_home, cfg, DEST + "/later.txt") is not None


def test_the_poll_reads_the_stream_too(
        probe, fake_drive, local_tree, write_mappings, engine, isolated_home):
    _src, cfg = _setup(local_tree, write_mappings)
    _passes(engine, cfg)
    _write(fake_drive, DEST + "/tick.txt", b"T")
    result = engine(cfg, "--twoway-poll", full_check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert _known(isolated_home, cfg, DEST + "/tick.txt") is not None


def test_a_listing_records_when_the_folder_was_listed(
        probe, fake_drive, local_tree, write_mappings, engine, isolated_home):
    _src, cfg = _setup(local_tree, write_mappings)
    _passes(engine, cfg)
    engine(cfg, "--ignore-cache", full_check=False)
    with _db(isolated_home, cfg) as db:
        assert db.listed_at(DEST) is not None
        assert db.listed_at(DEST + "/sub") is not None


def test_the_probe_input_names_the_known_items(
        probe, fake_drive, local_tree, write_mappings, engine, isolated_home,
        tmp_path, monkeypatch):
    _src, cfg = _setup(local_tree, write_mappings)
    _passes(engine, cfg)
    engine(cfg, "--ignore-cache", full_check=False)
    with _db(isolated_home, cfg) as db:
        known = set(db.node_uids())
        root = db.node_at(DEST)["uid"]
        bookmarks = db.stream_bookmarks()
    log = tmp_path / "probe.log"
    monkeypatch.setenv("FAKE_PROBE_LOG", str(log))
    _passes(engine, cfg, 1)
    runs = [json.loads(line) for line in log.read_text().splitlines()]
    request = [r for r in runs if r["args"][:2] == ["events", "stream"]][0]["request"]
    assert set(request["known"]) == known
    assert request["roots"] == [{"path": DEST, "uid": root}]
    assert request["bookmarks"] == bookmarks


def test_an_event_about_the_mapping_folder_never_forgets_it(
        probe, fake_drive, local_tree, write_mappings, engine, isolated_home):
    """Found in production (13 Dec.): the folder of a mapping trashed, then
    restored. The restore is an event about the mapping's own folder, whose
    parent the base does not know (it is above the mapping): applied like any
    other event, it made the base forget the folder it had just recorded as in
    place. The place check is the authority on a mapping's own folder."""
    _src, cfg = _setup(local_tree, write_mappings)
    _passes(engine, cfg)
    engine(cfg, "--ignore-cache", full_check=False)     # every item listed
    assert _known(isolated_home, cfg, DEST + "/u.txt") is not None
    _trash(fake_drive, DEST)
    assert engine(cfg, full_check=False).returncode == 5
    state = remote_state.load(str(fake_drive.state_path))
    for path, node in state["nodes"].items():
        if path == DEST or path.startswith(DEST + "/"):
            node["trashed"] = False
    remote_state.save(str(fake_drive.state_path), state)
    _passes(engine, cfg, 1)
    root = _known(isolated_home, cfg, DEST)
    assert root is not None and root["type"] == "folder"
    # Trashed then restored, the folder kept its content: so does the base.
    assert _known(isolated_home, cfg, DEST + "/u.txt") is not None
