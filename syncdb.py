"""SQLite sync database, one file per mappings file.

The path comes from ``config.DATA_DIR`` (or an explicit directory). This
module does not call the Proton CLI and does not decide uploads or downloads.

Two kinds of rows live here and must not be confused:

- ``files`` and ``folders`` hold what a two-way mapping last AGREED on with
  Proton. A row there means "both sides were equal".
- ``proton_nodes`` holds what Proton LAST SHOWED, for every mapping, one-way
  or two-way: the node id of each listed item and its claimed metadata. It
  agrees on nothing. It is filled from listings the engine makes anyway, so
  the events probe can later attach an event (which names node ids only) to a
  mapping and a path without walking the whole tree a second time.

The table was added without changing ``schema_version``: older code ignores
it, and a database it created is still opened by them.
"""

__version__ = "1.12.0"

import os
import sqlite3


STATES = (
    "synced",
    "pending-up",
    "pending-down",
    "conflict",
    "error",
    "unsynced",
)

_COLUMNS = (
    "local_path",
    "remote_path",
    "remote_node_id",
    "sha1",
    "claimed_size",
    "claimed_mtime",
    "local_inode",
    "local_mtime",
    "state",
)

_FOLDER_COLUMNS = (
    "local_path",
    "remote_path",
    "remote_node_id",
    "local_seen",
    "remote_seen",
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS files (
    local_path TEXT PRIMARY KEY,
    remote_path TEXT NOT NULL,
    remote_node_id TEXT,
    sha1 TEXT,
    claimed_size INTEGER,
    claimed_mtime REAL,
    local_inode INTEGER,
    local_mtime REAL,
    state TEXT NOT NULL CHECK (
        state IN ('synced', 'pending-up', 'pending-down', 'conflict', 'error', 'unsynced')
    )
);
CREATE INDEX IF NOT EXISTS files_by_remote ON files (remote_path);
CREATE INDEX IF NOT EXISTS files_by_state ON files (state);
CREATE TABLE IF NOT EXISTS folders (
    local_path TEXT PRIMARY KEY,
    remote_path TEXT NOT NULL,
    remote_node_id TEXT,
    local_seen INTEGER NOT NULL DEFAULT 0,
    remote_seen INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS proton_nodes (
    uid TEXT PRIMARY KEY,
    remote_path TEXT NOT NULL UNIQUE,
    parent_path TEXT NOT NULL,
    type TEXT,
    claimed_size INTEGER,
    claimed_mtime REAL,
    sha1 TEXT,
    revision_uid TEXT,
    seen_at REAL
);
CREATE INDEX IF NOT EXISTS proton_nodes_by_parent ON proton_nodes (parent_path);
CREATE TABLE IF NOT EXISTS proton_listings (
    remote_path TEXT PRIMARY KEY,
    listed_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS proton_alerts (
    root TEXT NOT NULL,
    rel_path TEXT NOT NULL,
    kind TEXT NOT NULL,
    other TEXT,
    seen_at REAL NOT NULL,
    PRIMARY KEY (root, rel_path, kind)
);
CREATE TABLE IF NOT EXISTS proton_relist (
    remote_path TEXT PRIMARY KEY,
    asked_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS proton_sending (
    remote_path TEXT PRIMARY KEY,
    started_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS twoway_changes (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    root TEXT NOT NULL,
    action TEXT NOT NULL,
    type TEXT,
    path TEXT NOT NULL,
    from_path TEXT,
    size INTEGER,
    sha1 TEXT,
    seen_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS twoway_changes_by_root ON twoway_changes (root, seq);
CREATE TABLE IF NOT EXISTS local_folders (
    local_path TEXT PRIMARY KEY,
    entry TEXT NOT NULL
);
"""

_NODE_COLUMNS = (
    "uid",
    "remote_path",
    "parent_path",
    "type",
    "claimed_size",
    "claimed_mtime",
    "sha1",
    "revision_uid",
    "seen_at",
)

# Meta key that says a mapping's Proton tree was read in full (see
# SyncDB.nodes_mark_complete). The remote root of the mapping follows it.
NODES_COMPLETE_PREFIX = "proton_nodes_complete:"
# Meta keys of the event stream, one per Proton volume (its tree scope id):
# the bookmark to read from next time, and since when the stream has been
# followed without a gap (a folder listed before that time may have missed a
# change; one listed after it cannot).
STREAM_BOOKMARK_PREFIX = "stream_bookmark:"
STREAM_SINCE_PREFIX = "stream_since:"
# The volume of each mapping's Proton folder (its remote root follows).
ROOT_SCOPE_PREFIX = "root_scope:"
# The engine's local cache (one entry per local folder: its signature and
# marks), moved here from the JSON cache file. ``entry`` is the JSON of the
# entry exactly as the file held it, so nothing is recomputed. The file's
# reserved "__meta__" entry is kept whole under LOCAL_META; LOCAL_MIGRATED says
# the file was moved in (JSON: when, how many entries); LOCAL_WRITTEN counts
# the writes, so that a reader can tell whether anything changed.
LOCAL_META = "local:meta"
LOCAL_MIGRATED = "local:migrated"
LOCAL_WRITTEN = "local:written"
# What was changed on Proton by something else than the engine (see
# SyncDB.add_alert): an item added, modified, removed or renamed.
ALERT_KINDS = ("added", "modified", "removed", "renamed")


def _remote_base(remote_path):
    """``remote_path`` without a trailing slash; the root stays ``/``."""
    base = os.fspath(remote_path).rstrip("/")
    return base or "/"


def _remote_child(parent, name):
    return ("/" + name) if parent == "/" else (parent + "/" + name)

def database_path(mappings_file, data_dir=None):
    """Path of the SQLite file for ``mappings_file``.

    ``data_dir`` defaults to ``config.DATA_DIR``. The file name follows the
    cache: ``mappings-user1.json`` becomes ``mappings-user1.sync.sqlite``.
    """
    if data_dir is None:
        import config as appconfig
        data_dir = appconfig.DATA_DIR
    base = os.path.basename(os.fspath(mappings_file))
    if base.lower().endswith(".json"):
        base = base[:-5]
    if not base or base in (".", ".."):
        raise ValueError("mappings file name is empty")
    return os.path.join(os.fspath(data_dir), base + ".sync.sqlite")


def _optional_text(value):
    if isinstance(value, str) and value:
        return value
    return None


def _optional_int(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _optional_float(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


class SyncDB:
    """Rows for files this mappings file has already reconciled."""

    def __init__(self, path):
        parent = os.path.dirname(os.fspath(path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        self.path = os.fspath(path)
        self._conn = sqlite3.connect(self.path, timeout=5)
        try:
            # Several processes (engine pass, editor, watcher) may open the
            # same file: WAL lets readers and one writer work together, and
            # busy_timeout waits instead of failing with "database is locked".
            # Every write below commits on its own and stays short; callers
            # never hold a transaction open across a Proton CLI call.
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA busy_timeout=5000")
            self._ensure()
        except Exception:
            self._conn.close()
            raise

    def _ensure(self):
        self._conn.executescript(_SCHEMA)
        row = self._conn.execute(
            "SELECT value FROM meta WHERE key = 'schema_version'"
        ).fetchone()
        if row is None:
            self._conn.execute(
                "INSERT INTO meta (key, value) VALUES ('schema_version', '1')"
            )
            self._conn.commit()
        elif row[0] != "1":
            raise ValueError("unsupported sync database version")

    def close(self):
        self._conn.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False

    def get(self, local_path):
        row = self._conn.execute(
            "SELECT {cols} FROM files WHERE local_path = ?".format(
                cols=", ".join(_COLUMNS)
            ),
            (local_path,),
        ).fetchone()
        if row is None:
            return None
        return dict(zip(_COLUMNS, row))

    def rows(self):
        found = self._conn.execute(
            "SELECT {cols} FROM files".format(cols=", ".join(_COLUMNS))
        ).fetchall()
        return [dict(zip(_COLUMNS, row)) for row in found]

    def upsert(self, row):
        if not isinstance(row, dict):
            raise TypeError("row must be a dict")
        local_path = row.get("local_path")
        remote_path = row.get("remote_path")
        state = row.get("state")
        if not isinstance(local_path, str) or not local_path:
            raise ValueError("local_path is required")
        if not isinstance(remote_path, str) or not remote_path:
            raise ValueError("remote_path is required")
        if state not in STATES:
            raise ValueError("unknown state")
        values = (
            local_path,
            remote_path,
            _optional_text(row.get("remote_node_id")),
            _optional_text(row.get("sha1")),
            _optional_int(row.get("claimed_size")),
            _optional_float(row.get("claimed_mtime")),
            _optional_int(row.get("local_inode")),
            _optional_float(row.get("local_mtime")),
            state,
        )
        assignments = ", ".join(
            "{c} = excluded.{c}".format(c=column)
            for column in _COLUMNS
            if column != "local_path"
        )
        self._conn.execute(
            "INSERT INTO files ({cols}) VALUES ({marks}) "
            "ON CONFLICT(local_path) DO UPDATE SET {assignments}".format(
                cols=", ".join(_COLUMNS),
                marks=", ".join("?" for _ in _COLUMNS),
                assignments=assignments,
            ),
            values,
        )
        self._conn.commit()

    def has_synced_under(self, local_dir):
        """True when a synced file row lies anywhere below ``local_dir``."""
        prefix = local_dir.rstrip(os.sep) + os.sep
        found = self._conn.execute(
            "SELECT 1 FROM files WHERE state = 'synced' "
            "AND substr(local_path, 1, ?) = ? LIMIT 1",
            (len(prefix), prefix),
        ).fetchone()
        return found is not None

    def get_folder(self, local_path):
        row = self._conn.execute(
            "SELECT local_path, remote_path, remote_node_id, local_seen, "
            "remote_seen FROM folders WHERE local_path = ?",
            (local_path,),
        ).fetchone()
        if row is None:
            return None
        return dict(zip(_FOLDER_COLUMNS, row))

    def folders(self):
        found = self._conn.execute(
            "SELECT local_path, remote_path, remote_node_id, local_seen, "
            "remote_seen FROM folders"
        ).fetchall()
        return [dict(zip(_FOLDER_COLUMNS, row)) for row in found]

    def upsert_folder(self, row):
        if not isinstance(row, dict):
            raise TypeError("row must be a dict")
        local_path = row.get("local_path")
        remote_path = row.get("remote_path")
        if not isinstance(local_path, str) or not local_path:
            raise ValueError("local_path is required")
        if not isinstance(remote_path, str) or not remote_path:
            raise ValueError("remote_path is required")
        self._conn.execute(
            "INSERT INTO folders (local_path, remote_path, remote_node_id, "
            "local_seen, remote_seen) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(local_path) DO UPDATE SET "
            "remote_path = excluded.remote_path, "
            "remote_node_id = excluded.remote_node_id, "
            "local_seen = excluded.local_seen, "
            "remote_seen = excluded.remote_seen",
            (
                local_path,
                remote_path,
                _optional_text(row.get("remote_node_id")),
                1 if row.get("local_seen") else 0,
                1 if row.get("remote_seen") else 0,
            ),
        )
        self._conn.commit()

    def get_meta(self, key):
        """A value of the ``meta`` table, or None."""
        row = self._conn.execute(
            "SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return None if row is None else row[0]

    def set_meta(self, key, value):
        self._conn.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, str(value)))
        self._conn.commit()

    def delete_meta(self, key):
        self._conn.execute("DELETE FROM meta WHERE key = ?", (key,))
        self._conn.commit()

    # ── The local cache ─────────────────────────────────────────────────
    # Every write is one transaction and adds one to LOCAL_WRITTEN.

    def local_migrated(self):
        """The migration mark (its JSON text), or None."""
        return self.get_meta(LOCAL_MIGRATED)

    def local_written(self):
        return self.get_meta(LOCAL_WRITTEN)

    def local_entries(self):
        """{local path: entry JSON text} of every local folder."""
        return dict(self._conn.execute(
            "SELECT local_path, entry FROM local_folders"))

    def local_entry(self, local_path):
        """The entry JSON text of one local folder, or None."""
        row = self._conn.execute(
            "SELECT entry FROM local_folders WHERE local_path = ?",
            (local_path,)).fetchone()
        return None if row is None else row[0]

    def local_meta(self):
        """The JSON text of the cache's "__meta__" entry, or None."""
        return self.get_meta(LOCAL_META)

    def _bump_written(self):
        row = self._conn.execute(
            "SELECT value FROM meta WHERE key = ?", (LOCAL_WRITTEN,)).fetchone()
        try:
            count = int(row[0]) + 1 if row else 1
        except ValueError:
            count = 1
        self._conn.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (LOCAL_WRITTEN, str(count)))

    def local_apply(self, upserts=None, deletes=(), meta=None, drop_meta=False):
        """Write entries (``upserts``: {path: entry JSON text}), remove others,
        and set (``meta``: JSON text) or remove (``drop_meta``) the "__meta__"
        entry, in one transaction."""
        with self._conn:
            for path in deletes:
                self._conn.execute(
                    "DELETE FROM local_folders WHERE local_path = ?", (path,))
            for path, text in (upserts or {}).items():
                self._conn.execute(
                    "INSERT INTO local_folders (local_path, entry) VALUES (?, ?) "
                    "ON CONFLICT(local_path) DO UPDATE SET entry = excluded.entry",
                    (path, text))
            if meta is not None:
                self._conn.execute(
                    "INSERT INTO meta (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (LOCAL_META, meta))
            elif drop_meta:
                self._conn.execute("DELETE FROM meta WHERE key = ?",
                                   (LOCAL_META,))
            self._bump_written()

    def local_replace_all(self, entries, meta, mark):
        """Replace the whole local cache by ``entries`` ({path: entry JSON
        text}) and ``meta`` (JSON text or None), read everything back, and set
        the migration mark ``mark`` — in ONE transaction. If what is read back
        differs in any way from what was given, nothing is kept and
        ValueError is raised."""
        with self._conn:
            self._conn.execute("DELETE FROM local_folders")
            self._conn.executemany(
                "INSERT INTO local_folders (local_path, entry) VALUES (?, ?)",
                list(entries.items()))
            if meta is None:
                self._conn.execute("DELETE FROM meta WHERE key = ?",
                                   (LOCAL_META,))
            else:
                self._conn.execute(
                    "INSERT INTO meta (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (LOCAL_META, meta))
            back = dict(self._conn.execute(
                "SELECT local_path, entry FROM local_folders"))
            row = self._conn.execute(
                "SELECT value FROM meta WHERE key = ?", (LOCAL_META,)).fetchone()
            if back != entries or (row[0] if row else None) != meta:
                raise ValueError("the local cache read back differs from "
                                 "what was written")
            if mark is None:
                self._conn.execute("DELETE FROM meta WHERE key = ?",
                                   (LOCAL_MIGRATED,))
            else:
                self._conn.execute(
                    "INSERT INTO meta (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (LOCAL_MIGRATED, mark))
            self._bump_written()

    def delete(self, local_path):
        self._conn.execute(
            "DELETE FROM files WHERE local_path = ?",
            (local_path,),
        )
        self._conn.commit()

    # ── proton_nodes : what Proton last showed ─────────────────────────────

    def _nodes_where_under(self, remote_path):
        base = _remote_base(remote_path)
        if base == "/":
            return "1 = 1", ()
        prefix = base + "/"
        return ("(remote_path = ? OR substr(remote_path, 1, ?) = ?)",
                (base, len(prefix), prefix))

    def _nodes_forget(self, remote_path):
        where, args = self._nodes_where_under(remote_path)
        self._conn.execute("DELETE FROM proton_nodes WHERE " + where, args)
        self._conn.execute("DELETE FROM proton_listings WHERE " + where, args)
        base = _remote_base(remote_path)
        prefix = NODES_COMPLETE_PREFIX
        found = self._conn.execute(
            "SELECT key FROM meta WHERE substr(key, 1, ?) = ?",
            (len(prefix), prefix)).fetchall()
        for (key,) in found:
            root = key[len(prefix):]
            if base == "/" or root == base or root.startswith(base + "/"):
                # The mapping's own folder (or one above it) is gone: its tree
                # is no longer known. Something forgotten INSIDE the mapping
                # leaves the mark alone: the table still says what is there.
                self._conn.execute("DELETE FROM meta WHERE key = ?", (key,))

    def _nodes_move(self, old_path, new_path):
        old_base = _remote_base(old_path)
        new_base = _remote_base(new_path)
        if old_base == new_base or old_base == "/":
            return
        self._nodes_forget(new_base)
        where, args = self._nodes_where_under(old_base)
        found = self._conn.execute(
            "SELECT uid, remote_path, parent_path FROM proton_nodes WHERE "
            + where, args).fetchall()
        new_parent = _remote_base(os.path.dirname(new_base))
        for uid, path, parent in found:
            path2 = new_base + path[len(old_base):]
            if path == old_base:
                parent2 = new_parent
            else:
                parent2 = new_base + parent[len(old_base):]
            self._conn.execute(
                "UPDATE proton_nodes SET remote_path = ?, parent_path = ? "
                "WHERE uid = ?", (path2, parent2, uid))
        moved = self._conn.execute(
            "SELECT remote_path FROM proton_listings WHERE " + where,
            args).fetchall()
        for (path,) in moved:
            self._conn.execute(
                "UPDATE proton_listings SET remote_path = ? WHERE remote_path = ?",
                (new_base + path[len(old_base):], path))
        self._drop_complete_marks_around(old_base)
        self._drop_complete_marks_around(new_base)

    def _drop_complete_marks_around(self, base):
        prefix = NODES_COMPLETE_PREFIX
        found = self._conn.execute(
            "SELECT key FROM meta WHERE substr(key, 1, ?) = ?",
            (len(prefix), prefix)).fetchall()
        for (key,) in found:
            root = key[len(prefix):]
            if root == base or root.startswith(base + "/"):
                self._conn.execute("DELETE FROM meta WHERE key = ?", (key,))

    def record_listing(self, parent_path, children, seen_at=None,
                       folder_uid=None):
        """Record a SUCCESSFUL listing of the Proton folder ``parent_path``.

        ``folder_uid``: the id of the listed folder itself, when the listing
        gives it (the parent id its items carry). The folder is then recorded
        as a node too, so that an event about one of its items finds the
        folder it is in.

        ``children`` is a list of dicts with ``name`` and ``uid``, and
        optionally ``type``, ``claimed_size``, ``claimed_mtime``, ``sha1`` and
        ``revision_uid``. A listing is the whole truth about the folder's
        direct content: a child no longer listed is forgotten with everything
        below it, a child that came back with another id replaces the old one,
        and a known id met at a new path is moved there with its subtree.
        A child without an id cannot be recorded and is forgotten.

        Never call this for a listing that FAILED: an unreadable folder is
        not an empty one."""
        parent = _remote_base(parent_path)
        folder_uid = _optional_text(folder_uid)
        listed = {}
        for child in children or ():
            name = child.get("name") if isinstance(child, dict) else None
            if isinstance(name, str) and name and "/" not in name:
                listed[name] = child
        try:
            if folder_uid is not None and parent != "/":
                # First: a folder that came back under another id is a new
                # folder, and what was known below the old one goes with it.
                self._node_put(parent, {"uid": folder_uid, "type": "folder"},
                               seen_at)
            known = self._conn.execute(
                "SELECT uid, remote_path FROM proton_nodes WHERE parent_path = ?",
                (parent,)).fetchall()
            for uid, path in known:
                name = path[len(parent):].lstrip("/") if parent != "/" else path[1:]
                child = listed.get(name)
                if child is None or _optional_text(child.get("uid")) != uid:
                    self._nodes_forget(path)
            # A sub-folder known only by the date it was read (never recorded
            # as a node: created and read empty by an earlier pass, before its
            # content was sent) is gone too when the listing no longer has it.
            # Its date and those below it are forgotten, or it would stay
            # "not verified" for ever.
            where, args = self._nodes_where_under(parent)
            for (path,) in self._conn.execute(
                    "SELECT remote_path FROM proton_listings WHERE " + where,
                    args).fetchall():
                if path == parent:
                    continue
                name = path[len(parent):].lstrip("/").split("/", 1)[0]
                if name not in listed:
                    self._conn.execute(
                        "DELETE FROM proton_listings WHERE remote_path = ?",
                        (path,))
            for name, child in listed.items():
                self._node_put(_remote_child(parent, name), child, seen_at)
            if seen_at is not None:
                self._conn.execute(
                    "INSERT INTO proton_listings (remote_path, listed_at) "
                    "VALUES (?, ?) ON CONFLICT(remote_path) DO UPDATE SET "
                    "listed_at = excluded.listed_at",
                    (parent, float(seen_at)))
            # The folder was read in full: whatever the engine was sending
            # into it is now known by its ids (see mark_sending).
            self._conn.execute(
                "DELETE FROM proton_sending WHERE remote_path = ?", (parent,))
            self._conn.commit()
        except BaseException:
            self._conn.rollback()
            raise

    def _node_put(self, path, child, seen_at):
        """Record one item at ``path``: a known id elsewhere moves here with
        its subtree, another id here is forgotten first. No id: forgotten."""
        parent = _remote_base(os.path.dirname(path))
        uid = _optional_text(child.get("uid"))
        if uid is None:
            self._nodes_forget(path)
            return
        row = self._conn.execute(
            "SELECT remote_path FROM proton_nodes WHERE uid = ?",
            (uid,)).fetchone()
        if row is not None and row[0] != path:
            self._nodes_move(row[0], path)
        other = self._conn.execute(
            "SELECT uid FROM proton_nodes WHERE remote_path = ?",
            (path,)).fetchone()
        if other is not None and other[0] != uid:
            self._nodes_forget(path)
        values = (
            uid, path, parent,
            _optional_text(child.get("type")),
            _optional_int(child.get("claimed_size")),
            _optional_float(child.get("claimed_mtime")),
            _optional_text(child.get("sha1")),
            _optional_text(child.get("revision_uid")),
            _optional_float(seen_at),
        )
        assignments = ", ".join(
            "{c} = excluded.{c}".format(c=c)
            for c in _NODE_COLUMNS if c != "uid")
        self._conn.execute(
            "INSERT INTO proton_nodes ({cols}) VALUES ({marks}) "
            "ON CONFLICT(uid) DO UPDATE SET {a}".format(
                cols=", ".join(_NODE_COLUMNS),
                marks=", ".join("?" for _ in _NODE_COLUMNS),
                a=assignments),
            values)

    def record_node(self, remote_path, node, seen_at=None):
        """Record ONE item at ``remote_path``, as an event of the stream
        showed it (``node``: same keys as a ``record_listing`` child, without
        ``name``). Its siblings are left alone: an event is not a listing."""
        path = _remote_base(remote_path)
        if path == "/":
            return
        try:
            self._node_put(path, node or {}, seen_at)
            self._conn.commit()
        except BaseException:
            self._conn.rollback()
            raise

    def forget_uid(self, uid):
        """Forget the item with this id, wherever it is, with its subtree."""
        row = self.node(uid)
        if row is not None:
            self.forget_nodes(row["remote_path"])

    def node_uids(self):
        return [r[0] for r in self._conn.execute("SELECT uid FROM proton_nodes")]

    def listed_at(self, remote_path):
        """When the content of the Proton folder ``remote_path`` was last
        listed in full (a successful listing), or None."""
        row = self._conn.execute(
            "SELECT listed_at FROM proton_listings WHERE remote_path = ?",
            (_remote_base(remote_path),)).fetchone()
        return None if row is None else row[0]

    def stream_bookmarks(self):
        """{volume id: bookmark} of the event streams followed."""
        prefix = STREAM_BOOKMARK_PREFIX
        found = self._conn.execute(
            "SELECT key, value FROM meta WHERE substr(key, 1, ?) = ?",
            (len(prefix), prefix)).fetchall()
        return {key[len(prefix):]: value for key, value in found if value}

    def stream_since(self, scope_id):
        return _optional_float(self.get_meta(STREAM_SINCE_PREFIX + scope_id))

    def save_stream(self, scope_id, bookmark, since=None):
        """The stream of ``scope_id`` was applied up to ``bookmark``; with
        ``since``, it is followed without a gap from that time on (a start,
        or a restart after Proton asked to read everything again)."""
        try:
            self._conn.execute(
                "INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) "
                "DO UPDATE SET value = excluded.value",
                (STREAM_BOOKMARK_PREFIX + scope_id, str(bookmark)))
            if since is not None:
                self._conn.execute(
                    "INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) "
                    "DO UPDATE SET value = excluded.value",
                    (STREAM_SINCE_PREFIX + scope_id, repr(float(since))))
            self._conn.commit()
        except BaseException:
            self._conn.rollback()
            raise

    def drop_stream(self, scope_id):
        """The volume can no longer be read: its stream is no longer followed."""
        try:
            for prefix in (STREAM_BOOKMARK_PREFIX, STREAM_SINCE_PREFIX):
                self._conn.execute("DELETE FROM meta WHERE key = ?",
                                   (prefix + scope_id,))
            self._conn.commit()
        except BaseException:
            self._conn.rollback()
            raise

    # ── Changes made on Proton by something else than the engine ───────────

    def add_alert(self, root, rel_path, kind, other=None, seen_at=None):
        """One change seen on Proton in the mapping rooted at ``root``: kind
        is one of ALERT_KINDS; ``other`` the old path of a renamed item. The
        same item and kind seen again only update the time."""
        if kind not in ALERT_KINDS:
            raise ValueError("unknown alert kind: %r" % (kind,))
        self._conn.execute(
            "INSERT INTO proton_alerts (root, rel_path, kind, other, seen_at) "
            "VALUES (?, ?, ?, ?, ?) ON CONFLICT(root, rel_path, kind) DO UPDATE "
            "SET other = excluded.other, seen_at = excluded.seen_at",
            (_remote_base(root), rel_path, kind, _optional_text(other),
             float(seen_at if seen_at is not None else 0.0)))
        self._conn.commit()

    def alerts(self, root):
        """The changes of one mapping, oldest first: dicts with rel_path,
        kind, other and seen_at."""
        found = self._conn.execute(
            "SELECT rel_path, kind, other, seen_at FROM proton_alerts "
            "WHERE root = ? ORDER BY seen_at, rel_path",
            (_remote_base(root),)).fetchall()
        return [dict(zip(("rel_path", "kind", "other", "seen_at"), r))
                for r in found]

    def alert_counts(self):
        """{remote root: number of changes} of every mapping that has some."""
        return dict(self._conn.execute(
            "SELECT root, COUNT(*) FROM proton_alerts GROUP BY root").fetchall())

    def clear_alerts(self, root):
        """The user has seen them: the mapping's signal is cleared."""
        self._conn.execute("DELETE FROM proton_alerts WHERE root = ?",
                           (_remote_base(root),))
        self._conn.commit()

    # ── Folders to list again (changed on Proton) ──────────────────────────

    # ── A send in progress ─────────────────────────────────────────────────
    # « Replace » puts the old file in the trash and sends a new one, under
    # another id; the base learns the new ids when the folder is read again,
    # AFTER the send. A pass stopped in between (the service restarted, the
    # session closed) leaves the old ids here, and the stream then reports
    # them gone: each file the engine was replacing was signalled « removed
    # from Proton » (found in production). The mark is written BEFORE the
    # send and falls when the folder is read in full (record_listing): while
    # it stands, an item leaving that folder is the engine's own doing.

    def mark_sending(self, remote_path, when):
        """The engine is about to send into the Proton folder ``remote_path``."""
        self._conn.execute(
            "INSERT INTO proton_sending (remote_path, started_at) VALUES (?, ?) "
            "ON CONFLICT(remote_path) DO NOTHING",
            (_remote_base(remote_path), float(when)))
        self._conn.commit()

    def sending(self, remote_path):
        """True while a send into the Proton folder ``remote_path`` was
        started and the folder has not been read in full since."""
        return self._conn.execute(
            "SELECT 1 FROM proton_sending WHERE remote_path = ?",
            (_remote_base(remote_path),)).fetchone() is not None

    def ask_relist(self, remote_path, when):
        self._conn.execute(
            "INSERT INTO proton_relist (remote_path, asked_at) VALUES (?, ?) "
            "ON CONFLICT(remote_path) DO NOTHING",
            (_remote_base(remote_path), float(when)))
        self._conn.commit()

    def relist_under(self, root):
        """The folders at or below ``root`` to list again, as asked."""
        base = _remote_base(root)
        prefix = base + "/"
        return [r[0] for r in self._conn.execute(
            "SELECT remote_path FROM proton_relist WHERE remote_path = ? OR "
            "substr(remote_path, 1, ?) = ? ORDER BY remote_path",
            (base, len(prefix), prefix)).fetchall()]

    def clear_relist(self, paths):
        for path in paths:
            self._conn.execute("DELETE FROM proton_relist WHERE remote_path = ?",
                               (_remote_base(path),))
        self._conn.commit()

    # ── Which folders can be trusted ───────────────────────────────────────

    def set_root_scope(self, root, scope_id):
        self.set_meta(ROOT_SCOPE_PREFIX + _remote_base(root), scope_id)

    def verified_since(self, root):
        """The time from which the event stream of the mapping rooted at
        ``root`` has been followed without a gap (None: it is not followed).
        A folder of that mapping listed since then is verified."""
        scope = self.get_meta(ROOT_SCOPE_PREFIX + _remote_base(root))
        return self.stream_since(scope) if scope else None

    def listed_at(self, remote_path):
        """When the Proton folder ``remote_path`` was last listed in full
        (None: never)."""
        row = self._conn.execute(
            "SELECT listed_at FROM proton_listings WHERE remote_path = ?",
            (_remote_base(remote_path),)).fetchone()
        return row[0] if row else None

    def unverified_folders(self, root, excluded=None):
        """See verification_progress: (folders not verified, since)."""
        out, since, _total = self.verification_progress(root, excluded)
        return out, since

    def verification_progress(self, root, excluded=None):
        """The Proton folders of the mapping rooted at ``root`` whose picture
        may have missed a change: never listed in full, or listed before the
        event stream of their volume was followed without a gap. Returns
        (folders, since, total): ``since`` the time the stream has been
        followed from (None when it is not followed: then every folder is
        unverified); ``total`` the number of folders of the mapping the base
        knows, the mapping's own folder included (the editor says how far a
        stopped check had gone).

        ``excluded``: a test on one name; a folder with an excluded name in
        its path below ``root`` is never listed by a pass, so it is left out
        (it would stay "not verified" for ever)."""
        base = _remote_base(root)
        scope = self.get_meta(ROOT_SCOPE_PREFIX + base)
        since = self.stream_since(scope) if scope else None
        where, args = self._nodes_where_under(base)
        # Two queries whatever the size of the mapping: the editor asks this
        # for every row of its list, from its window, every half minute.
        listed = dict(self._conn.execute(
            "SELECT remote_path, listed_at FROM proton_listings WHERE " + where,
            args).fetchall())
        folders = {path for (path,) in self._conn.execute(
            "SELECT remote_path FROM proton_nodes WHERE type = 'folder' AND "
            + where, args).fetchall()}
        # A folder may be known only by the date it was read: an earlier pass
        # created it and read it empty, then sent its content, which returns
        # no id. It belongs to the mapping all the same.
        folders.update(listed)
        folders.discard(base)
        if excluded is not None:
            folders = {f for f in folders if not any(
                excluded(name) for name in f[len(base):].strip("/").split("/"))}
        out = []
        for path in [base] + sorted(folders):
            when = listed.get(path)
            if since is None or when is None or when < since:
                out.append(path)
        return out, since, len(folders) + 1

    def forget_nodes(self, remote_path):
        """Forget ``remote_path`` and everything below it (it was trashed)."""
        try:
            self._nodes_forget(remote_path)
            self._conn.commit()
        except BaseException:
            self._conn.rollback()
            raise

    def move_nodes(self, old_path, new_path):
        """``old_path`` was renamed or moved to ``new_path`` on Proton."""
        try:
            self._nodes_move(old_path, new_path)
            self._conn.commit()
        except BaseException:
            self._conn.rollback()
            raise

    def node(self, uid):
        row = self._conn.execute(
            "SELECT {c} FROM proton_nodes WHERE uid = ?".format(
                c=", ".join(_NODE_COLUMNS)), (uid,)).fetchone()
        return None if row is None else dict(zip(_NODE_COLUMNS, row))

    def node_at(self, remote_path):
        row = self._conn.execute(
            "SELECT {c} FROM proton_nodes WHERE remote_path = ?".format(
                c=", ".join(_NODE_COLUMNS)),
            (_remote_base(remote_path),)).fetchone()
        return None if row is None else dict(zip(_NODE_COLUMNS, row))

    def mark_listed(self, remote_path, when):
        """``remote_path`` is known in full from ``when`` on without a listing:
        a folder the event stream saw created (empty then; what comes into it
        comes by later events)."""
        self._conn.execute(
            "INSERT INTO proton_listings (remote_path, listed_at) VALUES (?, ?) "
            "ON CONFLICT(remote_path) DO UPDATE SET listed_at = "
            "excluded.listed_at", (_remote_base(remote_path), float(when)))
        self._conn.commit()

    # ── Changes waiting for a two-way pass ─────────────────────────────────

    def add_twoway_change(self, root, change, when):
        """Keep one change of the two-way mapping rooted at ``root`` until a
        pass applies it: ``change`` as the two-way pass reads it (``action``,
        ``type``, ``path`` and ``from`` relative to the root, ``size``,
        ``sha1``). Written before the event moves the picture of Proton, so
        that an event read twice (a run stopped in between) loses nothing."""
        self._conn.execute(
            "INSERT INTO twoway_changes (root, action, type, path, from_path, "
            "size, sha1, seen_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (_remote_base(root), change["action"], change.get("type"),
             change["path"], change.get("from"),
             change.get("size") if isinstance(change.get("size"), int) else None,
             _optional_text(change.get("sha1")), float(when)))
        self._conn.commit()

    def twoway_changes(self, root):
        """(last seq, [change]) of the two-way mapping rooted at ``root``,
        in the order they came; (0, []) when none waits."""
        found = self._conn.execute(
            "SELECT seq, action, type, path, from_path, size, sha1 FROM "
            "twoway_changes WHERE root = ? ORDER BY seq",
            (_remote_base(root),)).fetchall()
        out = []
        for _seq, action, kind, path, from_path, size, sha1 in found:
            change = {"action": action, "type": kind, "path": path}
            if from_path:
                change["from"] = from_path
            if size is not None:
                change["size"] = size
            if sha1:
                change["sha1"] = sha1
            out.append(change)
        return (found[-1][0] if found else 0), out

    def twoway_waiting(self):
        """{root: number of changes waiting}."""
        return dict(self._conn.execute(
            "SELECT root, COUNT(*) FROM twoway_changes GROUP BY root"))

    def clear_twoway_changes(self, root, upto):
        """A pass applied the changes of ``root`` up to ``upto`` (the seq read
        before it ran): those that came after stay for the next pass."""
        self._conn.execute(
            "DELETE FROM twoway_changes WHERE root = ? AND seq <= ?",
            (_remote_base(root), int(upto)))
        self._conn.commit()

    def nodes_under(self, remote_path):
        """Every recorded node at or below ``remote_path``."""
        where, args = self._nodes_where_under(remote_path)
        found = self._conn.execute(
            "SELECT {c} FROM proton_nodes WHERE {w} ORDER BY remote_path".format(
                c=", ".join(_NODE_COLUMNS), w=where), args).fetchall()
        return [dict(zip(_NODE_COLUMNS, row)) for row in found]

    def nodes_mark_complete(self, remote_root, when):
        """Every folder of the mapping rooted at ``remote_root`` was listed,
        without a failure, by one pass. Files that pass SENT are not in the
        table yet: their ids come later (listing or event)."""
        self.set_meta(NODES_COMPLETE_PREFIX + _remote_base(remote_root),
                      repr(float(when)))

    def nodes_complete(self, remote_root):
        """The time the mapping was last read in full, or None."""
        value = self.get_meta(NODES_COMPLETE_PREFIX + _remote_base(remote_root))
        return _optional_float(value)

    def knows_tree(self, local_path):
        """True when a file or folder row exists at or below ``local_path``:
        the two sides were reconciled there at least once. Same whole-part
        match as forget_tree."""
        base = local_path.rstrip(os.sep)
        prefix = base + os.sep
        for table in ("files", "folders"):
            row = self._conn.execute(
                "SELECT 1 FROM {t} WHERE local_path = ? "
                "OR substr(local_path, 1, ?) = ? LIMIT 1".format(t=table),
                (base, len(prefix), prefix),
            ).fetchone()
            if row:
                return True
        return False

    def forget_tree(self, local_dir):
        """Drop every file and folder row at or below ``local_dir``.

        The match is on whole path parts: ``/a/b`` does not match ``/a/bc``.
        """
        base = local_dir.rstrip(os.sep)
        prefix = base + os.sep
        for table in ("files", "folders"):
            self._conn.execute(
                "DELETE FROM {t} WHERE local_path = ? "
                "OR substr(local_path, 1, ?) = ?".format(t=table),
                (base, len(prefix), prefix),
            )
        self._conn.commit()

    def move_file_row(self, old_path, new_path, new_remote_path):
        """Point one file row at its new place. Node id, checksum and state stay.

        Returns False when there is no row at ``old_path`` or ``new_path``
        already has one."""
        if self.get(old_path) is None or self.get(new_path) is not None:
            return False
        self._conn.execute(
            "UPDATE files SET local_path = ?, remote_path = ? WHERE local_path = ?",
            (new_path, new_remote_path, old_path),
        )
        self._conn.commit()
        return True

    def move_tree(self, old_dir, new_dir, old_remote, new_remote):
        """Rewrite every file and folder row at or below ``old_dir``.

        Local paths move from ``old_dir`` to ``new_dir`` and remote paths from
        ``old_remote`` to ``new_remote``; ids, checksums and states stay. The
        match is on whole path parts: ``/a/b`` does not match ``/a/bc``."""
        old_base = old_dir.rstrip(os.sep)
        new_base = new_dir.rstrip(os.sep)
        old_prefix = old_base + os.sep
        old_remote = old_remote.rstrip("/")
        new_remote = new_remote.rstrip("/")
        remote_prefix = old_remote + "/"
        for table in ("files", "folders"):
            found = self._conn.execute(
                "SELECT local_path, remote_path FROM {t} WHERE local_path = ? "
                "OR substr(local_path, 1, ?) = ?".format(t=table),
                (old_base, len(old_prefix), old_prefix),
            ).fetchall()
            for local_path, remote_path in found:
                local = new_base + local_path[len(old_base):]
                if remote_path == old_remote:
                    remote = new_remote
                elif remote_path.startswith(remote_prefix):
                    remote = new_remote + remote_path[len(old_remote):]
                else:
                    remote = remote_path
                self._conn.execute(
                    "UPDATE {t} SET local_path = ?, remote_path = ? "
                    "WHERE local_path = ?".format(t=table),
                    (local, remote, local_path),
                )
        self._conn.commit()
