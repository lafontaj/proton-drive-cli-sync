"""The engine's local cache: where it lives, and how the other programs read
and change it.

For each mappings file the engine keeps one entry per local folder it has
synced (the folder's signature, ``delete_synced``, ``subtree_complete``) and a
reserved ``"__meta__"`` entry (the Proton account, the SHA1 checks, the ♻
marks). These entries used to live in a JSON file,
``CACHE_DIR/<name>.cache``. They now live in the sync database of the same
mappings file (``syncdb.database_path``), table ``local_folders``.

The ENGINE moves the file into the database, under its lock, at its first
pass (``proton_sync.Cache``). Until then, everything here reads and writes
the JSON file as before; afterwards, the database. Readers never move
anything.

The dictionary these functions hand out has the shape of the old file:
``{local path: entry, "__meta__": {...}}``. Callers that knew the file need
not change what they do with it.
"""

__version__ = "1.0.0"

import json
import os

import syncdb

META_KEY = "__meta__"
# The JSON file, once moved into the database, is renamed with this suffix and
# kept BACKUP_DAYS days, then deleted by the engine.
BACKUP_SUFFIX = ".pre-migration"
BACKUP_DAYS = 30


def cache_dir():
    try:
        import config as appconfig
        return appconfig.CACHE_DIR
    except Exception:
        return os.path.expanduser("~/.proton-drive-sync/cache")


def json_path(mappings_path, directory=None):
    """The JSON cache file of a mappings file (CACHE_DIR/<name>.cache)."""
    name = os.path.basename(os.fspath(mappings_path)).replace(".json", "")
    return os.path.join(directory or cache_dir(), name + ".cache")


def db_path(mappings_path, directory=None):
    """The sync database of a mappings file. It sits in the folder that holds
    the cache folder (DATA_DIR), so both always follow the same root."""
    return syncdb.database_path(
        mappings_path, data_dir=os.path.dirname(os.path.normpath(
            directory or cache_dir())))


def _open_migrated(mappings_path, directory=None):
    """The database, open, if it exists and holds the local cache; else
    None. Never creates the database (only the engine does)."""
    path = db_path(mappings_path, directory)
    if not os.path.exists(path):
        return None
    try:
        db = syncdb.SyncDB(path)
    except Exception:
        return None
    try:
        if db.local_migrated() is not None:
            return db
    except Exception:
        pass
    db.close()
    return None


def _read_json(path):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False)
    os.replace(tmp, path)


def _from_db(db):
    data = {}
    for key, text in db.local_entries().items():
        try:
            data[key] = json.loads(text)
        except ValueError:
            continue
    meta = db.local_meta()
    if meta is not None:
        try:
            data[META_KEY] = json.loads(meta)
        except ValueError:
            pass
    return data


def dumps(value):
    """The text an entry is stored as (same everywhere, so that two writes of
    the same value compare equal)."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def read_all(mappings_path, directory=None):
    """The whole local cache ({path: entry, "__meta__": ...}), or None when
    there is none (never primed) — distinct from an empty cache."""
    db = _open_migrated(mappings_path, directory)
    if db is not None:
        try:
            return _from_db(db)
        except Exception:
            return None
        finally:
            db.close()
    return _read_json(json_path(mappings_path, directory))


def change_stamp(mappings_path, directory=None):
    """A cheap value that changes whenever the local cache is written: lets a
    reader keep what it read until something changes."""
    db = _open_migrated(mappings_path, directory)
    if db is not None:
        try:
            return ("db", db.local_written())
        except Exception:
            return None
        finally:
            db.close()
    try:
        return ("json", os.path.getmtime(json_path(mappings_path, directory)))
    except OSError:
        return None


def entries(mappings_path, paths, directory=None):
    """{path: entry} for the given local paths only (those the cache knows),
    without loading everything when the cache is in the database."""
    db = _open_migrated(mappings_path, directory)
    if db is None:
        data = _read_json(json_path(mappings_path, directory)) or {}
        return {p: data[p] for p in paths if p in data}
    try:
        found = {}
        for path in paths:
            text = db.local_entry(path)
            if text is None:
                continue
            try:
                found[path] = json.loads(text)
            except ValueError:
                continue
        return found
    finally:
        db.close()


def account(mappings_path, directory=None):
    """The Proton account the cache was built for, or None."""
    data = read_all(mappings_path, directory)
    meta = data.get(META_KEY) if isinstance(data, dict) else None
    return meta.get("account") if isinstance(meta, dict) else None


def subtree_keys(data, source):
    """The keys of ``data`` that belong to ``source`` (the folder and every
    folder below it), the same rule as the engine's purge_subtree."""
    base = os.path.normpath(source)
    prefix = base.rstrip("/") + "/"
    out = []
    for key in data:
        if key == META_KEY:
            continue
        normal = os.path.normpath(key)
        if normal == base or (normal + "/").startswith(prefix):
            out.append(key)
    return out


# ── Changes made outside the engine (the editor) ─────────────────────────
# Each one is written where the cache lives NOW. If the engine moved the file
# into the database while a change was being written to the file, the change
# is made again in the database, so that it is never lost.

def _change(mappings_path, change, directory=None):
    """Apply ``change(data) -> (upserts, deletes)`` to the cache of
    ``mappings_path``: ``upserts`` is {path: entry} (``META_KEY`` allowed),
    ``deletes`` a list of paths. Returns True when something was written."""
    for _attempt in range(2):
        db = _open_migrated(mappings_path, directory)
        if db is not None:
            try:
                upserts, deletes = change(_from_db(db))
                if not upserts and not deletes:
                    return False
                meta = upserts.pop(META_KEY, None)
                db.local_apply(
                    {k: dumps(v) for k, v in upserts.items()}, deletes,
                    meta=None if meta is None else dumps(meta))
                return True
            finally:
                db.close()
        path = json_path(mappings_path, directory)
        data = _read_json(path)
        upserts, deletes = change(data if data is not None else {})
        if not upserts and not deletes:
            return False
        data = dict(data or {})
        for key in deletes:
            data.pop(key, None)
        data.update(upserts)
        _write_json(path, data)
        if _open_migrated_flag(mappings_path, directory):
            continue            # moved meanwhile: write it there too
        return True
    return True


def _open_migrated_flag(mappings_path, directory=None):
    db = _open_migrated(mappings_path, directory)
    if db is None:
        return False
    db.close()
    return True


def forget_subtree(mappings_path, source, directory=None):
    """Remove the entries of a mapping (its folder and below): it is ⏳ again
    and its next pass looks at everything. True when something was removed."""
    def change(data):
        return {}, subtree_keys(data, source)
    return _change(mappings_path, change, directory)


def clear_complete(mappings_path, sources, directory=None):
    """Take the ``subtree_complete`` mark off the given mappings (their folder
    and below), keeping the rest of each entry. True when something changed."""
    def change(data):
        upserts = {}
        for source in sources:
            for key in subtree_keys(data, source):
                entry = data.get(key)
                if isinstance(entry, dict) and entry.get("subtree_complete"):
                    entry = dict(entry)
                    entry["subtree_complete"] = False
                    upserts[key] = entry
        return upserts, []
    return _change(mappings_path, change, directory)


def move_subtree(from_mappings, to_mappings, source, account_email=None,
                 directory=None):
    """Move a mapping's entries from one mappings file's cache to another's.
    The destination is stamped with ``account_email`` if it has no meta yet.
    Returns the number of entries moved."""
    data = read_all(from_mappings, directory) or {}
    keys = subtree_keys(data, source)
    if not keys:
        return 0
    moved = {k: data[k] for k in keys}

    def add(target):
        upserts = dict(moved)
        if account_email and META_KEY not in target:
            upserts[META_KEY] = {"account": account_email}
        return upserts, []

    def remove(target):
        return {}, [k for k in keys if k in target]

    if (not os.path.exists(json_path(to_mappings, directory))
            and not os.path.exists(db_path(to_mappings, directory))):
        # A file with no cache at all starts in the database.
        start_in_database(to_mappings, directory)
    _change(to_mappings, add, directory)
    _change(from_mappings, remove, directory)
    return len(keys)


def start_in_database(mappings_path, directory=None):
    """Create an empty local cache in the database of a mappings file that has
    none yet (no JSON file): its engine will use the database from the start."""
    if os.path.exists(json_path(mappings_path, directory)):
        return False
    import time
    with syncdb.SyncDB(db_path(mappings_path, directory)) as db:
        if db.local_migrated() is None:
            db.local_replace_all({}, None, json.dumps(
                {"at": time.time(), "entries": 0}))
    return True
