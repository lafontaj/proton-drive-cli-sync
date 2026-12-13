"""The proton_nodes table: what Proton last showed, for every mapping.

Two layers are checked. The SyncDB methods on their own (a listing is the
whole truth about a folder; moves carry the subtree; the "read in full" mark
only falls with the mapping's own folder), then the engine through the fake
CLI (every successful listing is recorded; dry runs, failed listings and the
editor record nothing; a broken database never stops a pass)."""

import os
import sqlite3

import syncdb
import remote_state


# ── SyncDB alone ─────────────────────────────────────────────────────────

def _db(tmp_path):
    return syncdb.SyncDB(str(tmp_path / "m.sync.sqlite"))


def _paths(db, root="/"):
    return [(n["remote_path"], n["uid"]) for n in db.nodes_under(root)]


def test_listing_records_every_child(tmp_path):
    with _db(tmp_path) as db:
        db.record_listing("/my-files/B/Docs/", [
            {"name": "a.txt", "uid": "u-a", "type": "file", "claimed_size": 4,
             "claimed_mtime": 1000.5, "sha1": "aa", "revision_uid": "r-a"},
            {"name": "Sub", "uid": "u-sub", "type": "folder"},
        ], seen_at=12.0)
        a = db.node("u-a")
        assert a["remote_path"] == "/my-files/B/Docs/a.txt"
        assert a["parent_path"] == "/my-files/B/Docs"
        assert (a["claimed_size"], a["claimed_mtime"], a["sha1"],
                a["revision_uid"], a["seen_at"]) == (4, 1000.5, "aa", "r-a", 12.0)
        assert db.node_at("/my-files/B/Docs/Sub")["uid"] == "u-sub"


def test_a_child_no_longer_listed_is_forgotten_with_its_subtree(tmp_path):
    with _db(tmp_path) as db:
        db.record_listing("/p", [{"name": "Sub", "uid": "u-sub", "type": "folder"},
                                 {"name": "k.txt", "uid": "u-k"}])
        db.record_listing("/p/Sub", [{"name": "x.txt", "uid": "u-x"}])
        db.record_listing("/p", [{"name": "k.txt", "uid": "u-k"}])
        assert _paths(db) == [("/p/k.txt", "u-k")]


def test_same_name_with_another_id_replaces_the_old_subtree(tmp_path):
    with _db(tmp_path) as db:
        db.record_listing("/p", [{"name": "Sub", "uid": "old", "type": "folder"}])
        db.record_listing("/p/Sub", [{"name": "x.txt", "uid": "u-x"}])
        db.record_listing("/p", [{"name": "Sub", "uid": "new", "type": "folder"}])
        assert _paths(db) == [("/p/Sub", "new")]


def test_a_known_id_at_a_new_path_moves_with_its_subtree(tmp_path):
    with _db(tmp_path) as db:
        db.record_listing("/p", [{"name": "Sub", "uid": "u-sub", "type": "folder"}])
        db.record_listing("/p/Sub", [{"name": "x.txt", "uid": "u-x"}])
        db.record_listing("/q", [{"name": "Moved", "uid": "u-sub", "type": "folder"}])
        assert db.node("u-x")["remote_path"] == "/q/Moved/x.txt"
        assert db.node("u-x")["parent_path"] == "/q/Moved"
        assert db.node("u-sub")["parent_path"] == "/q"


def test_a_child_without_id_is_not_kept(tmp_path):
    with _db(tmp_path) as db:
        db.record_listing("/p", [{"name": "a", "uid": "u-a"}])
        db.record_listing("/p", [{"name": "a", "uid": None}])
        assert _paths(db) == []


def test_names_do_not_match_by_prefix(tmp_path):
    with _db(tmp_path) as db:
        db.record_listing("/p", [{"name": "ab", "uid": "u-ab"},
                                 {"name": "a", "uid": "u-a", "type": "folder"}])
        db.forget_nodes("/p/a")
        assert _paths(db) == [("/p/ab", "u-ab")]


def test_rename_and_trash_helpers(tmp_path):
    with _db(tmp_path) as db:
        db.record_listing("/p", [{"name": "Sub", "uid": "u-sub", "type": "folder"}])
        db.record_listing("/p/Sub", [{"name": "x.txt", "uid": "u-x"}])
        db.move_nodes("/p/Sub", "/p/Renamed")
        assert db.node("u-x")["remote_path"] == "/p/Renamed/x.txt"
        db.forget_nodes("/p/Renamed")
        assert _paths(db) == []


def test_complete_mark_falls_only_with_the_mapping_folder(tmp_path):
    with _db(tmp_path) as db:
        db.record_listing("/m", [{"name": "Docs", "uid": "u-d", "type": "folder"}])
        db.record_listing("/m/Docs", [{"name": "a", "uid": "u-a"}])
        db.nodes_mark_complete("/m/Docs/", 50.0)
        assert db.nodes_complete("/m/Docs") == 50.0
        db.forget_nodes("/m/Docs/a")                  # inside: still known
        db.record_listing("/m/Docs", [])
        assert db.nodes_complete("/m/Docs") == 50.0
        db.move_nodes("/m/Docs", "/m/Other")          # the folder itself
        assert db.nodes_complete("/m/Docs") is None
        db.nodes_mark_complete("/m/Other", 60.0)
        db.forget_nodes("/m")                          # a folder above it
        assert db.nodes_complete("/m/Other") is None


def test_an_older_database_gains_the_table_and_keeps_its_version(tmp_path):
    path = tmp_path / "old.sync.sqlite"
    conn = sqlite3.connect(str(path))
    conn.executescript(
        "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);"
        "INSERT INTO meta VALUES ('schema_version', '1');"
        "CREATE TABLE files (local_path TEXT PRIMARY KEY, remote_path TEXT NOT NULL,"
        " remote_node_id TEXT, sha1 TEXT, claimed_size INTEGER, claimed_mtime REAL,"
        " local_inode INTEGER, local_mtime REAL, state TEXT NOT NULL);"
        "INSERT INTO files VALUES ('/l/a', '/r/a', 'u', 's', 1, 2.0, 3, 4.0, 'synced');")
    conn.commit()
    conn.close()
    with syncdb.SyncDB(str(path)) as db:
        assert db.get("/l/a")["state"] == "synced"
        assert db.get_meta("schema_version") == "1"
        db.record_listing("/r", [{"name": "a", "uid": "u"}])
        assert db.node("u")["remote_path"] == "/r/a"
        assert db.rows()[0]["remote_path"] == "/r/a"   # agreed rows untouched


# ── Through the engine ───────────────────────────────────────────────────

def _mapping(source, **extra):
    mapping = {"type": "folder", "source": str(source),
               "dest_parent": "/my-files/Backups"}
    mapping.update(extra)
    return mapping


def _open(isolated_home, cfg):
    path = syncdb.database_path(str(cfg), str(isolated_home / ".proton-drive-sync"))
    return path, (syncdb.SyncDB(path) if os.path.exists(path) else None)


def _uids(fake_drive):
    state = remote_state.load(str(fake_drive.state_path))
    return {p: n.get("uid") for p, n in state["nodes"].items()
            if isinstance(n, dict) and not n.get("trashed")}


def test_a_pass_records_what_it_lists(fake_drive, local_tree, write_mappings,
                                      engine, isolated_home):
    src = local_tree({"Docs/a.txt": (b"AAAA", 1_000_000_000),
                      "Docs/Sub/b.txt": (b"BB", 1_000_000_000)})
    cfg = write_mappings([_mapping(src / "Docs")])
    assert engine(cfg).returncode == 0
    # The first pass lists before it sends and creates: what it sent is not
    # known yet, so the tree is not marked as read in full.
    _path, db = _open(isolated_home, cfg)
    with db:
        assert db.nodes_complete("/my-files/Backups/Docs") is None
    # A pass that reads everything again and changes nothing records it all.
    result = engine(cfg, "--ignore-cache")
    assert result.returncode == 0, result.stdout + result.stderr
    _path, db = _open(isolated_home, cfg)
    with db:
        uids = _uids(fake_drive)
        for rel in ("Docs/a.txt", "Docs/Sub", "Docs/Sub/b.txt"):
            remote = "/my-files/Backups/" + rel
            node = db.node_at(remote)
            assert node is not None, remote
            assert node["uid"] == uids[remote]
        assert db.node_at("/my-files/Backups/Docs/a.txt")["claimed_size"] == 4
        assert db.nodes_complete("/my-files/Backups/Docs") is not None


def test_a_file_gone_from_proton_is_forgotten(fake_drive, local_tree,
                                              write_mappings, engine, isolated_home):
    src = local_tree({"Docs/a.txt": (b"AAAA", 1_000_000_000),
                      "Docs/k.txt": (b"K", 1_000_000_000)})
    cfg = write_mappings([_mapping(src / "Docs", allow_delete=True,
                                   delete_mode="trash", source_kind="local")])
    assert engine(cfg).returncode == 0
    assert engine(cfg, "--ignore-cache").returncode == 0
    os.remove(src / "Docs" / "a.txt")
    result = engine(cfg, "--ignore-cache", "--delete")
    assert result.returncode == 0, result.stdout + result.stderr
    assert fake_drive.trashed("/my-files/Backups/Docs/a.txt"), result.stdout
    _path, db = _open(isolated_home, cfg)
    with db:
        assert db.node_at("/my-files/Backups/Docs/a.txt") is None
        assert db.node_at("/my-files/Backups/Docs/k.txt") is not None


def test_a_dry_run_records_nothing(fake_drive, local_tree, write_mappings,
                                   engine, isolated_home):
    src = local_tree({"Docs/a.txt": (b"AAAA", 1_000_000_000)})
    cfg = write_mappings([_mapping(src / "Docs")])
    assert engine(cfg).returncode == 0
    path, db = _open(isolated_home, cfg)
    with db:
        before = db.nodes_under("/")
        mark = db.nodes_complete("/my-files/Backups/Docs")
    local_tree.write("Docs/new.txt", b"N", 1_000_000_100)
    assert engine(cfg, "--ignore-cache", "--dry-run").returncode == 0
    with syncdb.SyncDB(path) as db:
        assert db.nodes_under("/") == before
        assert db.nodes_complete("/my-files/Backups/Docs") == mark


def test_a_failed_listing_leaves_no_complete_mark(fake_drive, local_tree,
                                                  write_mappings, engine, isolated_home):
    src = local_tree({"Docs/a.txt": (b"AAAA", 1_000_000_000),
                      "Docs/Sub/b.txt": (b"BB", 1_000_000_000)})
    cfg = write_mappings([_mapping(src / "Docs")])
    fake_drive.seed_folder("/my-files/Backups/Docs/Sub")
    fake_drive.add_fault(cmd="list", match="/my-files/Backups/Docs/Sub")
    result = engine(cfg)                   # a fresh pass would set the mark
    assert "Could not list" in result.stdout, result.stdout
    _path, db = _open(isolated_home, cfg)
    with db:
        assert db.nodes_complete("/my-files/Backups/Docs") is None
        assert db.node_at("/my-files/Backups/Docs/Sub") is not None


def test_a_broken_database_never_stops_the_pass(fake_drive, local_tree,
                                                write_mappings, engine, isolated_home):
    src = local_tree({"Docs/a.txt": (b"AAAA", 1_000_000_000)})
    cfg = write_mappings([_mapping(src / "Docs")])
    path = syncdb.database_path(str(cfg), str(isolated_home / ".proton-drive-sync"))
    os.makedirs(path)                       # a folder where the file should be
    result = engine(cfg)
    assert result.returncode == 0, result.stdout + result.stderr
    assert fake_drive.content("/my-files/Backups/Docs/a.txt") == b"AAAA"
    assert "Proton ids are no longer recorded" in result.stdout


def test_outside_a_pass_nothing_is_recorded(fake_drive, tmp_path, monkeypatch):
    """The editor lists Proton too; it never calls nodes_begin."""
    import proton_sync
    monkeypatch.setattr(proton_sync, "_REMOTE_KNOWN", set())
    fake_drive.seed_folder("/my-files/Backups/Docs")
    monkeypatch.setitem(proton_sync._NODES, "off", True)
    listing = proton_sync.get_remote_listing("/my-files/Backups/Docs")
    assert listing.ok
    assert not list(tmp_path.rglob("*.sync.sqlite"))


def test_engine_renames_and_moves_follow_in_the_table(fake_drive, tmp_path,
                                                      monkeypatch):
    import proton_sync
    monkeypatch.setattr(proton_sync, "_REMOTE_KNOWN", set())
    cfg = tmp_path / "mappings-x.json"
    monkeypatch.setattr("config.DATA_DIR", str(tmp_path / "data"), raising=False)
    fake_drive.seed_folder("/my-files/P/Sub")
    proton_sync.nodes_begin(str(cfg))
    try:
        assert proton_sync.get_remote_listing("/my-files/P").ok
        sub = proton_sync._nodes_db().node_at("/my-files/P/Sub")["uid"]
        assert proton_sync.remote_rename("/my-files/P/Sub", "Renamed")
        assert proton_sync._nodes_db().node(sub)["remote_path"] == "/my-files/P/Renamed"
        fake_drive.seed_folder("/my-files/Q")
        assert proton_sync.remote_move(["/my-files/P/Renamed"], "/my-files/Q")
        assert proton_sync._nodes_db().node(sub)["remote_path"] == "/my-files/Q/Renamed"
        assert proton_sync.remote_trash("/my-files/Q/Renamed")
        assert proton_sync._nodes_db().node(sub) is None
    finally:
        proton_sync.nodes_end()


# ── Stream helpers (lot 2, step B) ───────────────────────────────────────

def test_record_node_leaves_the_siblings_alone(tmp_path):
    with _db(tmp_path) as db:
        db.record_listing("/p", [{"name": "a", "uid": "u-a"}], seen_at=1.0)
        db.record_node("/p/b", {"uid": "u-b", "type": "file", "sha1": "bb"}, 2.0)
        assert _paths(db) == [("/p/a", "u-a"), ("/p/b", "u-b")]
        db.record_node("/q/b", {"uid": "u-b", "type": "file"}, 3.0)   # moved
        assert db.node("u-b")["remote_path"] == "/q/b"
        db.forget_uid("u-b")
        db.forget_uid("never-seen")
        assert _paths(db) == [("/p/a", "u-a")]


def test_listing_times_follow_moves_and_forgets(tmp_path):
    with _db(tmp_path) as db:
        db.record_listing("/p", [{"name": "Sub", "uid": "u-sub", "type": "folder"}],
                          seen_at=5.0)
        db.record_listing("/p/Sub", [], seen_at=6.0)
        assert (db.listed_at("/p"), db.listed_at("/p/Sub")) == (5.0, 6.0)
        db.move_nodes("/p/Sub", "/p/Other")
        assert db.listed_at("/p/Sub") is None and db.listed_at("/p/Other") == 6.0
        db.forget_nodes("/p/Other")
        assert db.listed_at("/p/Other") is None


def test_stream_bookmarks_and_gapless_time(tmp_path):
    with _db(tmp_path) as db:
        assert db.stream_bookmarks() == {}
        db.save_stream("vol", "e1", since=10.0)
        db.save_stream("vol", "e2")
        assert db.stream_bookmarks() == {"vol": "e2"}
        assert db.stream_since("vol") == 10.0
        db.drop_stream("vol")
        assert db.stream_bookmarks() == {} and db.stream_since("vol") is None
