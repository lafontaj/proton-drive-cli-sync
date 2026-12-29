"""Changes made on Proton by something else than the engine (one-way mappings).

The events of the stream are compared with the local folder, which is the
reference of a one-way mapping: an item added, modified, removed or renamed on
Proton is kept as an alert for the editor, and its folder is listed again so
that the mapping's own rules put it right (a file removed or modified there is
sent again; in a mirror mapping, a file added there goes to the trash). The
engine's own sends, trash and renames raise nothing. These tests drive the
engine with the fake CLI and the fake probe (tests/fakes/).
"""

import glob
import json
import os

import syncdb
import remote_state

from test_destination_check import (  # noqa: F401  (pytest fixture)
    DEST, PARENT, _delete, _move, _mutate, _setup, probe)


def _db(isolated_home, cfg):
    return syncdb.SyncDB(syncdb.database_path(
        str(cfg), str(isolated_home / ".proton-drive-sync")))


def _put(fake_drive, path, data, mtime=1_100_000_000):
    _mutate(fake_drive, lambda s: remote_state.store_file(s, path, data, mtime))


def _run(engine, cfg, *args):
    result = engine(cfg, *args, full_check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    return result


def _ready(engine, cfg):
    """A mapping sent, its stream started, and every item listed after it."""
    _run(engine, cfg)
    _run(engine, cfg)
    _run(engine, cfg, "--ignore-cache")


def _alerts(isolated_home, cfg):
    with _db(isolated_home, cfg) as db:
        return [(a["kind"], a["rel_path"], a["other"]) for a in db.alerts(DEST)]


def _markers(isolated_home):
    out = []
    for path in glob.glob(str(isolated_home / ".proton-drive-sync" / "queue" / "*")):
        if not path.endswith(".tmp"):
            with open(path, encoding="utf-8") as handle:
                out.append(json.load(handle))
    return out


def test_a_file_added_on_proton_is_signalled_and_left_alone_when_additive(
        probe, fake_drive, local_tree, write_mappings, engine, isolated_home):
    src, cfg = _setup(local_tree, write_mappings)
    _ready(engine, cfg)
    _put(fake_drive, DEST + "/extra.txt", b"EXTRA")
    _run(engine, cfg)
    assert _alerts(isolated_home, cfg) == [("added", "extra.txt", None)]
    assert {"path": str(src / "Up"), "delete": False} in _markers(isolated_home)
    _run(engine, cfg)
    assert fake_drive.content(DEST + "/extra.txt") == b"EXTRA"   # not deleted
    with _db(isolated_home, cfg) as db:
        assert db.relist_under(DEST) == []                        # done


def test_a_file_added_on_proton_goes_to_the_trash_in_a_mirror_mapping(
        probe, fake_drive, local_tree, write_mappings, engine, isolated_home):
    src = local_tree({"Up/u.txt": (b"U", 1_000_000_000)})
    cfg = write_mappings([{"type": "folder", "source": str(src / "Up"),
                           "dest_parent": PARENT, "allow_delete": True,
                           "delete_mode": "trash", "source_kind": "local"}])
    _run(engine, cfg, "--delete")
    _run(engine, cfg, "--delete")
    _run(engine, cfg, "--delete", "--ignore-cache")
    _put(fake_drive, DEST + "/intruder.txt", b"I")
    _run(engine, cfg, "--delete")                 # the stream sees it
    _run(engine, cfg, "--delete")                 # the folder is listed again
    assert fake_drive.trashed(DEST + "/intruder.txt")
    assert ("added", "intruder.txt", None) in _alerts(isolated_home, cfg)


def test_a_file_removed_on_proton_is_signalled_and_sent_again(
        probe, fake_drive, local_tree, write_mappings, engine, isolated_home):
    _src, cfg = _setup(local_tree, write_mappings)
    _ready(engine, cfg)
    _delete(fake_drive, DEST + "/u.txt")
    _run(engine, cfg)
    assert _alerts(isolated_home, cfg) == [("removed", "u.txt", None)]
    _run(engine, cfg)
    assert fake_drive.content(DEST + "/u.txt") == b"U"


def test_a_file_modified_on_proton_is_signalled_and_put_back(
        probe, fake_drive, local_tree, write_mappings, engine, isolated_home):
    _src, cfg = _setup(local_tree, write_mappings)
    _ready(engine, cfg)
    _put(fake_drive, DEST + "/u.txt", b"CHANGED ELSEWHERE", mtime=1_200_000_000)
    _run(engine, cfg)
    assert _alerts(isolated_home, cfg) == [("modified", "u.txt", None)]
    _run(engine, cfg)
    assert fake_drive.content(DEST + "/u.txt") == b"U"


def test_a_file_renamed_on_proton_is_signalled_and_sent_again(
        probe, fake_drive, local_tree, write_mappings, engine, isolated_home):
    _src, cfg = _setup(local_tree, write_mappings)
    _ready(engine, cfg)
    _move(fake_drive, DEST + "/u.txt", DEST + "/u-renamed.txt")
    _run(engine, cfg)
    assert _alerts(isolated_home, cfg) == [("renamed", "u-renamed.txt", "u.txt")]
    _run(engine, cfg)
    assert fake_drive.content(DEST + "/u.txt") == b"U"


def test_the_engines_own_work_raises_nothing(
        probe, fake_drive, local_tree, write_mappings, engine, isolated_home):
    src = local_tree({"Up/u.txt": (b"U", 1_000_000_000),
                      "Up/gone.txt": (b"G", 1_000_000_000)})
    cfg = write_mappings([{"type": "folder", "source": str(src / "Up"),
                           "dest_parent": PARENT, "allow_delete": True,
                           "delete_mode": "trash", "source_kind": "local"}])
    _run(engine, cfg, "--delete")
    _run(engine, cfg, "--delete")
    _run(engine, cfg, "--delete", "--ignore-cache")
    (src / "Up" / "new.txt").write_bytes(b"NEW")          # a send
    os.remove(src / "Up" / "gone.txt")                    # a trash by the engine
    _run(engine, cfg, "--delete")
    _run(engine, cfg, "--delete")
    assert fake_drive.trashed(DEST + "/gone.txt")
    assert _alerts(isolated_home, cfg) == []


def _uid(fake_drive, path):
    return fake_drive._load()["nodes"][remote_state.normalize(path)]["uid"]


def test_a_file_the_engine_replaces_raises_nothing(
        probe, fake_drive, local_tree, write_mappings, engine, isolated_home,
        monkeypatch):
    """« Replace » sends the file as a new node and puts the old one in the
    trash. The folder is read again after the send, so the base already holds
    the new node when the stream reports the old one gone (found in
    production: each replaced file was signalled « removed from Proton »)."""
    monkeypatch.setenv("FAKE_PROBE_REMOVED_FIRST", "1")
    src, cfg = _setup(local_tree, write_mappings)
    _ready(engine, cfg)
    old_uid = _uid(fake_drive, DEST + "/u.txt")
    (src / "Up" / "u.txt").write_bytes(b"CHANGED HERE")
    _run(engine, cfg)                                     # the replace
    new_uid = _uid(fake_drive, DEST + "/u.txt")
    assert new_uid != old_uid
    with _db(isolated_home, cfg) as db:
        assert db.node_at(DEST + "/u.txt")["uid"] == new_uid
        assert db.node(old_uid) is None
    _run(engine, cfg)                                     # the stream
    _run(engine, cfg, "--twoway-poll")
    assert _alerts(isolated_home, cfg) == []
    assert fake_drive.content(DEST + "/u.txt") == b"CHANGED HERE"


def test_a_file_sent_in_a_folder_the_base_knows_only_by_its_listing(
        probe, fake_drive, local_tree, write_mappings, engine, isolated_home,
        monkeypatch):
    """The production case of the replaced file signalled « removed »: its
    folder had been listed, but never recorded as a node (a base built before
    listings recorded the listed folder). The real-time pass sends the file
    and reads the folder again; the stream then reports the new file in a
    folder the base must find."""
    monkeypatch.setenv("FAKE_PROBE_REMOVED_FIRST", "1")
    src, cfg = _setup(local_tree, write_mappings)
    _ready(engine, cfg)
    with _db(isolated_home, cfg) as db:
        db._conn.execute("DELETE FROM proton_nodes WHERE remote_path = ?",
                         (DEST + "/sub",))
        db._conn.commit()
        assert db.node_at(DEST + "/sub") is None
    (src / "Up" / "sub" / "v.txt").write_bytes(b"CHANGED IN SUB")
    _run(engine, cfg, "--subpath", str(src / "Up" / "sub"),
         "--mapping-source", str(src / "Up"))
    assert fake_drive.content(DEST + "/sub/v.txt") == b"CHANGED IN SUB"
    _run(engine, cfg, "--twoway-poll")
    assert _alerts(isolated_home, cfg) == []
    with _db(isolated_home, cfg) as db:
        assert db.node_at(DEST + "/sub/v.txt") is not None


def test_a_folder_the_engine_creates_then_renamed_here_raises_nothing(
        probe, fake_drive, local_tree, write_mappings, engine, isolated_home):
    """A folder made here is created on Proton by the real-time pass, then
    renamed here (« Nouveau dossier », renamed at once) before the stream
    reports its creation. The engine records the folder it creates, so the
    stream does not take it for one added elsewhere (found in production)."""
    src, cfg = _setup(local_tree, write_mappings)
    _ready(engine, cfg)
    made = src / "Up" / "Nouveau dossier"
    made.mkdir()
    _run(engine, cfg, "--subpath", str(made), "--mapping-source", str(src / "Up"))
    assert "Nouveau dossier" in fake_drive.listing(DEST)
    with _db(isolated_home, cfg) as db:
        node = db.node_at(DEST + "/Nouveau dossier")
        assert node is not None and node["type"] == "folder"
    made.rename(src / "Up" / "Photos 2026")
    _run(engine, cfg, "--twoway-poll")
    assert _alerts(isolated_home, cfg) == []


def test_a_local_file_newer_than_proton_is_a_send_to_come(
        probe, fake_drive, local_tree, write_mappings, engine, isolated_home):
    """An older date on Proton with another size: the local file changed after
    the send, nothing was done elsewhere."""
    src, cfg = _setup(local_tree, write_mappings)
    _ready(engine, cfg)
    _put(fake_drive, DEST + "/u.txt", b"OLDER AND LONGER", mtime=900_000_000)
    _run(engine, cfg)
    assert _alerts(isolated_home, cfg) == []


def test_changes_outside_the_mapping_raise_nothing(
        probe, fake_drive, local_tree, write_mappings, engine, isolated_home):
    _src, cfg = _setup(local_tree, write_mappings)
    _ready(engine, cfg)
    _put(fake_drive, PARENT + "/beside.txt", b"B")
    _put(fake_drive, "/my-files/Elsewhere/x.txt", b"X")
    _run(engine, cfg)
    assert _alerts(isolated_home, cfg) == []


def test_a_dry_run_raises_nothing(
        probe, fake_drive, local_tree, write_mappings, engine, isolated_home):
    _src, cfg = _setup(local_tree, write_mappings)
    _ready(engine, cfg)
    _put(fake_drive, DEST + "/extra.txt", b"EXTRA")
    _run(engine, cfg, "--dry-run")
    assert _alerts(isolated_home, cfg) == []
    _run(engine, cfg)
    assert _alerts(isolated_home, cfg) == [("added", "extra.txt", None)]


def test_the_poll_raises_alerts_too(
        probe, fake_drive, local_tree, write_mappings, engine, isolated_home):
    _src, cfg = _setup(local_tree, write_mappings)
    _ready(engine, cfg)
    _put(fake_drive, DEST + "/sub/tick.txt", b"T")
    _run(engine, cfg, "--twoway-poll")
    assert _alerts(isolated_home, cfg) == [("added", "sub/tick.txt", None)]


def test_clearing_the_signal(
        probe, fake_drive, local_tree, write_mappings, engine, isolated_home):
    _src, cfg = _setup(local_tree, write_mappings)
    _ready(engine, cfg)
    _put(fake_drive, DEST + "/extra.txt", b"EXTRA")
    _run(engine, cfg)
    with _db(isolated_home, cfg) as db:
        assert db.alert_counts() == {DEST: 1}
        db.clear_alerts(DEST)
        assert db.alert_counts() == {}


def test_folders_listed_before_the_stream_are_unverified(
        probe, fake_drive, local_tree, write_mappings, engine, isolated_home):
    _src, cfg = _setup(local_tree, write_mappings)
    _run(engine, cfg)
    _run(engine, cfg)                 # the stream starts here
    with _db(isolated_home, cfg) as db:
        folders, since = db.unverified_folders(DEST)
        # The sub-folder counts too, although the base knows it only by the
        # date it was read: the first pass created it and read it empty, then
        # sent its file, which returns no id (seen in production).
        assert since is not None and sorted(folders) == [DEST, DEST + "/sub"]
    _run(engine, cfg, "--ignore-cache")
    with _db(isolated_home, cfg) as db:
        assert db.unverified_folders(DEST)[0] == []


def test_a_folder_known_only_by_its_listing_leaves_the_count_when_gone(tmp_path):
    """A sub-folder the base knows only by the date it was read is forgotten
    when its parent is listed again without it; otherwise it would stay
    "not verified" for ever, whatever pass reads the mapping again."""
    with syncdb.SyncDB(str(tmp_path / "t.sync.sqlite")) as db:
        db.record_listing(DEST, [], seen_at=1.0)
        db.record_listing(DEST + "/gone", [], seen_at=2.0)
        db.record_listing(DEST + "/gone/deeper", [], seen_at=3.0)
        db.record_listing(DEST + "/kept", [], seen_at=4.0)
        assert sorted(db.unverified_folders(DEST)[0]) == [
            DEST, DEST + "/gone", DEST + "/gone/deeper", DEST + "/kept"]
        db.record_listing(DEST, [{"name": "kept", "uid": "k1", "type": "folder"}],
                          seen_at=5.0)
        assert sorted(db.unverified_folders(DEST)[0]) == [DEST, DEST + "/kept"]
        assert db.listed_at(DEST + "/gone") is None
        assert db.listed_at(DEST + "/gone/deeper") is None
        assert db.listed_at(DEST + "/kept") == 4.0


def test_a_restricted_pass_still_signals_the_other_mappings(
        probe, fake_drive, local_tree, write_mappings, engine, isolated_home):
    """The stream is read for every mapping of the file, whatever the pass
    runs (a check of one mapping, a priming restricted to it): a change in
    another mapping is signalled all the same, and that mapping's own folder
    is not forgotten when an event names it."""
    src = local_tree({"Up/u.txt": (b"U", 1_000_000_000),
                      "Other/o.txt": (b"O", 1_000_000_000)})
    cfg = write_mappings([
        {"type": "folder", "source": str(src / "Up"), "dest_parent": PARENT},
        {"type": "folder", "source": str(src / "Other"),
         "dest_parent": PARENT}])
    _ready(engine, cfg)
    other = PARENT + "/Other"
    _put(fake_drive, other + "/extra.txt", b"EXTRA")
    _run(engine, cfg, "--only-source", str(src / "Up"))
    with _db(isolated_home, cfg) as db:
        assert db.alert_counts() == {other: 1}
        assert db.node_at(other) is not None


def test_a_send_stopped_before_the_folder_is_read_again_raises_nothing(
        probe, fake_drive, local_tree, write_mappings, engine, isolated_home,
        monkeypatch):
    """The pass is stopped right after the send, before it reads the folder
    again (the service restarted, the session closed): the base still holds
    the id of the file that « replace » put in the trash. The stream then
    reports that old file gone. It used to be signalled « removed from
    Proton » (found in production, on every file of an update that was being
    sent when « Install / Update » restarted the service). The mark written
    before the send says the engine was at work in that folder: no alert, and
    the folder is listed again."""
    monkeypatch.setenv("FAKE_PROBE_REMOVED_FIRST", "1")
    src, cfg = _setup(local_tree, write_mappings)
    _ready(engine, cfg)
    old_uid = _uid(fake_drive, DEST + "/u.txt")
    (src / "Up" / "u.txt").write_bytes(b"CHANGED HERE")
    monkeypatch.setenv(
        "ENGINE_TEST_PATCH",
        "proton_sync._relist_after_upload = lambda folder: os._exit(143)")
    stopped = engine(cfg, full_check=False)                # sent, then killed
    monkeypatch.delenv("ENGINE_TEST_PATCH")
    assert stopped.returncode == 143
    new_uid = _uid(fake_drive, DEST + "/u.txt")
    assert new_uid != old_uid                              # it was replaced
    with _db(isolated_home, cfg) as db:
        assert db.node(old_uid) is not None                # the base is behind
        assert db.sending(DEST)                            # and says why
    _run(engine, cfg, "--twoway-poll")                     # the stream
    assert _alerts(isolated_home, cfg) == []
    assert {"path": str(src / "Up"), "delete": False} in _markers(isolated_home)
    _run(engine, cfg)                                      # the folder, again
    with _db(isolated_home, cfg) as db:
        assert db.node_at(DEST + "/u.txt")["uid"] == new_uid
        assert db.node(old_uid) is None
        assert not db.sending(DEST)                        # the mark fell
    assert _alerts(isolated_home, cfg) == []
    assert fake_drive.content(DEST + "/u.txt") == b"CHANGED HERE"


def test_a_removal_made_elsewhere_is_still_signalled_once_the_folder_was_read(
        probe, fake_drive, local_tree, write_mappings, engine, isolated_home):
    """The mark does not outlive the send: after an ordinary send, a file
    removed on Proton by something else is signalled as before."""
    src, cfg = _setup(local_tree, write_mappings)
    _ready(engine, cfg)
    (src / "Up" / "u.txt").write_bytes(b"CHANGED HERE")
    _run(engine, cfg)                                      # send and read again
    with _db(isolated_home, cfg) as db:
        assert not db.sending(DEST)
    _run(engine, cfg)
    _delete(fake_drive, DEST + "/u.txt")
    _run(engine, cfg, "--twoway-poll")
    assert ("removed", "u.txt", None) in _alerts(isolated_home, cfg)


def _realtime(engine, cfg, folder, source, *args):
    """One pass of the real-time consumer on ``folder`` (always with
    deletions, which the mapping's own setting then allows or not)."""
    return engine(cfg, "--subpath", str(folder), "--mapping-source",
                  str(source), "--delete", *args, full_check=False)


def test_a_file_added_at_the_root_is_put_right_by_the_real_time_pass(
        probe, fake_drive, local_tree, write_mappings, engine, isolated_home):
    """A file added on Proton in the mapping's own folder. To have the folder
    listed again, its whole cache entry was removed, and with it the mark that
    the mapping is ready for real time: the real-time pass then refused
    itself (« this mapping has never been fully analysed ») and the mapping
    stayed frozen until a full pass (found in production). A sub-folder was
    spared, its parent holding the mark."""
    src = local_tree({"Up/u.txt": (b"U", 1_000_000_000)})
    cfg = write_mappings([{"type": "folder", "source": str(src / "Up"),
                           "dest_parent": PARENT, "allow_delete": True,
                           "delete_mode": "trash", "source_kind": "local"}])
    _run(engine, cfg, "--delete")
    _run(engine, cfg, "--delete")
    _run(engine, cfg, "--delete", "--ignore-cache")
    _put(fake_drive, DEST + "/intruder.txt", b"I")
    _run(engine, cfg, "--twoway-poll")                      # the stream sees it
    assert ("added", "intruder.txt", None) in _alerts(isolated_home, cfg)
    result = _realtime(engine, cfg, src / "Up", src / "Up")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "subpath-cold" not in result.stdout
    assert fake_drive.trashed(DEST + "/intruder.txt")       # a mirror mapping
    assert fake_drive.content(DEST + "/u.txt") == b"U"
    with _db(isolated_home, cfg) as db:
        assert db.relist_under(DEST) == []                  # done
    # The mapping is still ready: a later change here goes through at once.
    (src / "Up" / "new.txt").write_bytes(b"NEW")
    again = _realtime(engine, cfg, src / "Up", src / "Up")
    assert again.returncode == 0, again.stdout + again.stderr
    assert fake_drive.content(DEST + "/new.txt") == b"NEW"


def test_a_file_modified_at_the_root_is_sent_again_by_the_real_time_pass(
        probe, fake_drive, local_tree, write_mappings, engine, isolated_home):
    """Modified on Proton, the file has not moved here: it still has the size
    and date noted at the last pass. That note must not be trusted for a
    folder the stream saw change, the comparison with Proton decides."""
    src, cfg = _setup(local_tree, write_mappings)
    _ready(engine, cfg)
    _put(fake_drive, DEST + "/u.txt", b"CHANGED ON PROTON")
    _run(engine, cfg, "--twoway-poll")
    assert ("modified", "u.txt", None) in _alerts(isolated_home, cfg)
    result = _realtime(engine, cfg, src / "Up", src / "Up")
    assert result.returncode == 0, result.stdout + result.stderr
    assert fake_drive.content(DEST + "/u.txt") == b"U"      # the local file
