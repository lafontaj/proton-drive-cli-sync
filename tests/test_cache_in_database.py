"""The engine's local cache moves from its JSON file into the sync database.

The move must change nothing the engine decides: every reading of the cache
gives the same answer before and after. It is done once, by the engine, in
one checked transaction; a failure keeps the file and changes nothing. The
file is kept aside, then deleted after BACKUP_DAYS days. --export-cache-json
writes the file back for an older version.
"""
import json
import os
import time

import pytest

import local_cache
import proton_sync
import syncdb

SIG = {"dir_mtime": 1.5, "files": [["a.txt", 3, 1000.0], ["b.txt", 4, 2000.0]],
       "remote_folder": "/my-files/Docs", "excl": "f00d"}
CACHE = {
    "/h/Docs": {"sig": SIG, "delete_synced": True, "subtree_complete": True},
    "/h/Docs/Sub": {"sig": dict(SIG, files=[]), "delete_synced": False,
                    "subtree_complete": False},
    # An entry of the oldest format: the signature with no envelope.
    "/h/Old": {"dir_mtime": 2.0, "files": [], "remote_folder": "/my-files/Old"},
    "__meta__": {"account": "user1@example.com",
                 "sha1_verified": {"/h/Docs": 1700000000.0},
                 "dest_missing": {"/h/Gone": {"remote": "/my-files/Gone",
                                              "missing": "trashed"}},
                 "sha1_logs_read": 2},
}


def _files(tmp_path):
    cache_dir = tmp_path / "data" / "cache"
    cache_dir.mkdir(parents=True)
    path = cache_dir / "mappings.cache"
    path.write_text(json.dumps(CACHE), encoding="utf-8")
    return str(path), local_cache.db_path("mappings.json", str(cache_dir))


def _answers(cache):
    """Every reading the engine makes of a cache."""
    out = {"account": cache.account(), "sha1": cache.sha1_verified(),
           "logs": cache.sha1_logs_read(),
           "gone": cache.dest_missing("/h/Gone", "/my-files/Gone")}
    for key in ("/h/Docs", "/h/Docs/Sub", "/h/Old", "/h/None"):
        out[key] = (cache._entry(cache.data.get(key)),
                    cache.is_fresh(key, SIG), cache.is_delete_synced(key, SIG),
                    cache.cached_excl(key), cache.subtree_complete(key),
                    cache.synced_to(key, "/my-files/Docs"),
                    cache.file_baseline(key, "/my-files/Docs", "f00d"),
                    cache.has_entries_under(key))
    return out


def test_the_move_changes_no_answer_and_puts_the_file_aside(tmp_path, capsys):
    path, db = _files(tmp_path)
    before = _answers(proton_sync.Cache(path))
    cache = proton_sync.Cache(path, db_path=db, migrate=True)
    assert "Cache moved into the sync database: 3 folder(s)." in capsys.readouterr().out
    assert _answers(cache) == before
    assert not os.path.exists(path)
    assert os.path.exists(path + local_cache.BACKUP_SUFFIX)
    # Read again from the database alone: the same.
    again = proton_sync.Cache(path, db_path=db)
    assert again.data == CACHE and _answers(again) == before
    assert local_cache.read_all("mappings.json", os.path.dirname(path)) == CACHE


def test_a_save_writes_only_what_changed_and_keeps_the_rest(tmp_path):
    path, db = _files(tmp_path)
    cache = proton_sync.Cache(path, db_path=db, migrate=True)
    cache.update("/h/New", SIG, delete_synced=True, subtree_complete=True)
    cache.invalidate("/h/Old")
    cache.mark_incomplete("/h/Docs")
    cache.mark_sha1_verified("/h/New", 5.0)
    cache.save()
    expected = dict(cache.data)
    assert proton_sync.Cache(path, db_path=db).data == expected
    with syncdb.SyncDB(db) as base:
        assert "/h/Old" not in base.local_entries()


def test_a_change_made_by_the_editor_during_a_pass_is_kept(tmp_path):
    """The engine keeps the cache in memory during a pass. The editor puts a
    mapping back to ⏳ meanwhile: the engine's next save must not undo it."""
    path, db = _files(tmp_path)
    cache = proton_sync.Cache(path, db_path=db, migrate=True)
    cache_dir = os.path.dirname(path)
    assert local_cache.forget_subtree("mappings.json", "/h/Docs", cache_dir)
    cache.update("/h/Other", SIG, delete_synced=True)      # the pass goes on
    cache.save()
    data = local_cache.read_all("mappings.json", cache_dir)
    assert "/h/Docs" not in data and "/h/Docs/Sub" not in data
    assert "/h/Other" in data


def test_a_failed_move_keeps_the_file_and_changes_nothing(
        tmp_path, monkeypatch, capsys):
    path, db = _files(tmp_path)

    def broken(self, *a, **k):
        raise ValueError("disk full")
    monkeypatch.setattr(syncdb.SyncDB, "local_replace_all", broken)
    cache = proton_sync.Cache(path, db_path=db, migrate=True)
    out = capsys.readouterr().out
    assert "could not be moved into the sync database (disk full)" in out
    assert cache.data == CACHE and cache._backend == "json"
    assert json.loads(open(path, encoding="utf-8").read()) == CACHE
    with syncdb.SyncDB(db) as base:
        assert base.local_migrated() is None and base.local_entries() == {}


def test_readers_never_move_the_file(tmp_path):
    path, db = _files(tmp_path)
    cache_dir = os.path.dirname(path)
    assert proton_sync.Cache(path, db_path=db).data == CACHE   # migrate=False
    assert local_cache.read_all("mappings.json", cache_dir) == CACHE
    assert local_cache.entries("mappings.json", ["/h/Docs"], cache_dir) == {
        "/h/Docs": CACHE["/h/Docs"]}
    assert os.path.exists(path)


def test_the_export_writes_the_file_back_and_the_next_pass_moves_it_again(
        tmp_path, capsys):
    path, db = _files(tmp_path)
    cache = proton_sync.Cache(path, db_path=db, migrate=True)
    cache.update("/h/New", SIG, delete_synced=True)
    cache.save()
    expected = dict(cache.data)
    assert proton_sync.Cache(path, db_path=db).export_json() == 4
    assert json.loads(open(path, encoding="utf-8").read()) == expected
    with syncdb.SyncDB(db) as base:
        assert base.local_migrated() is None
    # An older version reads the file as it always did.
    assert proton_sync.Cache(path).data == expected
    capsys.readouterr()
    proton_sync.Cache(path, db_path=db, migrate=True)
    assert "4 folder(s)" in capsys.readouterr().out
    assert proton_sync.Cache(path, db_path=db).data == expected


def test_the_file_kept_aside_is_deleted_after_the_delay(tmp_path, capsys):
    path, db = _files(tmp_path)
    proton_sync.Cache(path, db_path=db, migrate=True)
    backup = path + local_cache.BACKUP_SUFFIX
    proton_sync.Cache(path, db_path=db, migrate=True)
    assert os.path.exists(backup)                      # too early
    with syncdb.SyncDB(db) as base:
        base.set_meta(syncdb.LOCAL_MIGRATED, json.dumps(
            {"at": time.time() - (local_cache.BACKUP_DAYS + 1) * 86400,
             "entries": 3}))
    capsys.readouterr()
    proton_sync.Cache(path, db_path=db, migrate=True)
    assert not os.path.exists(backup)
    assert "was deleted (30 days)" in capsys.readouterr().out


def test_no_file_starts_an_empty_cache_in_the_database(tmp_path):
    cache_dir = tmp_path / "data" / "cache"
    cache_dir.mkdir(parents=True)
    path = str(cache_dir / "mappings.cache")
    db = local_cache.db_path("mappings.json", str(cache_dir))
    cache = proton_sync.Cache(path, db_path=db, migrate=True)
    assert cache.data == {} and cache._backend == "db"
    cache.update("/h/A", SIG)
    cache.save()
    assert not os.path.exists(path)
    assert local_cache.read_all("mappings.json", str(cache_dir)) == cache.data


def test_moving_a_mapping_to_a_file_with_no_cache_starts_it_in_the_database(
        tmp_path):
    path, db = _files(tmp_path)
    cache_dir = os.path.dirname(path)
    proton_sync.Cache(path, db_path=db, migrate=True)
    assert local_cache.move_subtree("mappings.json", "other.json", "/h/Docs",
                                    "user1@example.com", cache_dir) == 2
    moved = local_cache.read_all("other.json", cache_dir)
    assert set(moved) == {"/h/Docs", "/h/Docs/Sub", "__meta__"}
    assert moved["__meta__"] == {"account": "user1@example.com"}
    assert not os.path.exists(local_cache.json_path("other.json", cache_dir))
    left = local_cache.read_all("mappings.json", cache_dir)
    assert "/h/Docs" not in left and "/h/Old" in left


def test_an_unusable_database_with_the_file_gone_runs_without_cache(
        tmp_path, capsys):
    path, db = _files(tmp_path)
    proton_sync.Cache(path, db_path=db, migrate=True)
    with open(db, "wb") as handle:
        handle.write(b"not a database")
    for name in (db + "-wal", db + "-shm"):
        if os.path.exists(name):
            os.remove(name)
    cache = proton_sync.Cache(path, db_path=db, migrate=True)
    assert "cannot be used for the cache" in capsys.readouterr().out
    assert cache.data == {} and cache._backend == "none"
    cache.update("/h/A", SIG)
    cache.save()                                     # writes nothing
    assert not os.path.exists(path)


def test_a_busy_database_does_not_stop_the_pass(tmp_path, capsys):
    """Another program holds the database for writing longer than SQLite
    waits: the save used to raise "database is locked" and stop the pass on a
    traceback. Now it is said once, the cache stays to be written, and the
    next save writes it."""
    import sqlite3
    path, db = _files(tmp_path)
    cache = proton_sync.Cache(path, db_path=db, migrate=True)
    capsys.readouterr()
    holder = sqlite3.connect(db)
    holder.execute("PRAGMA busy_timeout=0")
    holder.execute("BEGIN IMMEDIATE")
    real_open = syncdb.SyncDB

    class Impatient(real_open):          # do not wait five seconds in a test
        def __init__(self, where):
            super().__init__(where)
            self._conn.execute("PRAGMA busy_timeout=50")

    syncdb.SyncDB = Impatient
    try:
        cache.data["/h/New"] = {"sig": SIG, "delete_synced": False}
        cache.dirty = True
        assert cache.save() is False
        assert cache.dirty is True                  # still to be written
        assert cache.save() is False
        said = capsys.readouterr().out
        assert said.count("could not be written") == 1      # said once
        holder.rollback()
        assert cache.save() is True
        assert cache.dirty is False
        assert "was written to the sync database" in capsys.readouterr().out
    finally:
        syncdb.SyncDB = real_open
        holder.close()
    again = proton_sync.Cache(path, db_path=db)
    assert "/h/New" in again.data
