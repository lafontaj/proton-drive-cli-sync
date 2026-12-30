"""Events trigger of the two-way sync, and the event stream of every mapping.

The events probe (``proton-sync-events``, see events-probe) reads
the event stream of the Proton volumes ("stream only" mode, ``events
stream``): it keeps no state of its own. Once per pass, and on every real-time
tick, ``stream_check`` asks it, in one run for every folder mapping of the
mappings file, whether their Proton folders are still there (out of the trash,
at their path) and what the stream says since the last time. The bookmark of
each volume lives in the sync database (``syncdb``), which also holds what
Proton last showed of each item (``proton_nodes``, filled by the engine's
listings and kept current by the stream). The events are applied there, and
the bookmark is moved only after.

What an event changed is compared with the mappings:

* in a one-way (upload) mapping, with the local folder, which is its
  reference: a difference is a change made on Proton by something else than
  the engine, kept as a signal for the editor, and the folder is listed again
  so that the mapping's own rules put it right;
* in a two-way mapping, it becomes a change of that mapping (created,
  modified, revised, moved, removed, with its path), kept in the database
  until a pass of the mapping applies it. Those changes only decide which
  folders the pass looks at: the listing of a folder stays the truth, and
  every guard of the full pass runs unchanged. A pass that does not complete
  leaves them waiting; the next one takes them up again.

A two-way mapping is trusted on the changes alone when the picture of its
Proton folder is complete: every folder of it read since the stream has been
followed without a gap. Otherwise (a new mapping, a lost thread, a folder that
came from elsewhere) its pass lists the whole Proton side, which completes the
picture.

Without a usable probe, the one-way mappings run as before, unchecked; the
two-way ones pause.

Before the probe reads anything, its session is checked once per pass
(``auth status``): it must be signed in, to the same Proton account as the
CLI. The probe has a session of its own, so the two can differ. The answer is
written to ``probe-status.json`` in the data folder, where the editor and the
tray icon read it.
"""

__version__ = "2.8.4"

import hashlib
import json
import os
import posixpath
import re
import shutil
import subprocess
import time

import syncdb
import twoway

try:
    from i18n import _
except ImportError:
    def _(s):
        return s

try:
    import config as appconfig
except ImportError:
    appconfig = None

PROBE_NAME = "proton-sync-events"
# Seconds a probe run may take before it counts as a failure.
PROBE_TIMEOUT = 300

_TYPES = ("file", "folder")
_NO_SESSION = re.compile(
    r"log ?in|sign ?in|session|authenticat|credential|unauthori[sz]ed", re.I)
# The watched Proton folder does not exist (yet): the real probe says
# "Node not found" or "Item not found", the fake one "was not found".
_FOLDER_MISSING = re.compile(r"(Node|Item) not found|was not found", re.I)
# Why the probe says a folder is not where it is watched (its "missing" field).
_MISSING = ("gone", "trashed", "moved")
# A probe built before `events stream` does not know the command.
# (The CLI framework answers "Command not found: events stream", exit 1.)
_TOO_OLD_FOR_STREAM = re.compile(r"Command not found: events stream", re.I)
_EVENT_TYPES_ON_NODES = ("node_created", "node_updated")


class Result:
    """What the probe said of one mapping's Proton folder: ``ok`` when it is
    in place, or not ok with a ``reason`` in plain words."""

    def __init__(self, ok, reason="", elapsed=0.0, folder_missing=False,
                 missing=None, now_at=None):
        self.ok = ok
        self.reason = reason
        self.elapsed = elapsed
        self.folder_missing = folder_missing
        # Not where it is watched: "gone", "trashed" or "moved" (with now_at,
        # its Proton path now, when the probe knows it).
        self.missing = missing
        self.now_at = now_at
        self.check_only = True
        # Another folder than the one the database knew is now at the path.
        self.replaced = False


def probe_path():
    """The probe binary: next to the scripts, else in ~/.local/bin (where the
    installation puts it when the scripts folder cannot be written to), else
    on the PATH. None when there is none. The rule lives in paths.py, shared
    with the real-time consumer."""
    here_dir = os.path.dirname(os.path.abspath(__file__))
    try:
        import paths as _apppaths
        return _apppaths.resolve_probe(here_dir)
    except Exception:
        pass
    for folder in (here_dir, os.path.expanduser("~/.local/bin")):
        candidate = os.path.join(folder, PROBE_NAME)
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return shutil.which(PROBE_NAME)


def remote_folder(mapping):
    """The Proton folder a mapping watches."""
    return twoway._remote_folder(
        mapping.get("source") or "", mapping.get("dest_parent") or "", None)


def mapping_id(mapping):
    """Stable id of a mapping: its source and its Proton folder."""
    text = (mapping.get("source") or "") + "\0" + remote_folder(mapping)
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def shared_dir(config_path):
    """Data folder of the probe for one mappings file (the request of each
    run is written there); two files never share one."""
    if appconfig is not None:
        base = appconfig.DATA_DIR
    else:
        base = os.path.expanduser("~/.proton-drive-sync")
    key = hashlib.sha1(os.path.abspath(config_path).encode("utf-8")
                       ).hexdigest()[:16]
    return os.path.join(base, "events-shared", key)


def _folder_mappings(config_path, given=()):
    """(one-way, two-way) folder mappings of the mappings file, those of
    ``given`` added: the stream is read for all of them, whatever the pass
    runs, or a restricted pass would apply the events of the others without
    what they mean for them (no signal, no waiting change)."""
    one_way, two_way = [], []
    seen = set()
    try:
        import proton_sync
        found = (list(proton_sync.load_config(config_path)[0])
                 + list(proton_sync.load_sync_mappings(config_path)))
    except Exception:
        found = []
    for m in list(found) + list(given or ()):
        if (not isinstance(m, dict) or m.get("type") != "folder"
                or not m.get("source") or not m.get("dest_parent")):
            continue
        key = (os.path.normpath(m["source"]), remote_folder(m))
        if key in seen:
            continue
        seen.add(key)
        (two_way if m.get("direction") == "twoway" else one_way).append(m)
    return one_way, two_way


def _exclusions(mapping, config_path):
    """The test on one name for this mapping's exclusions (global ones of the
    mappings file, then its own), as a pass applies them; None when they
    cannot be read."""
    try:
        import proton_sync
        global_ex = proton_sync.load_config(config_path)[1]
        effective = proton_sync.mapping_exclusions(mapping, global_ex)
    except Exception:
        return None
    return lambda name: proton_sync._name_excluded(effective, name)


def picture_complete(db, mapping, config_path):
    """True when every folder of the mapping's Proton folder was read since
    the event stream has been followed without a gap (excluded names apart:
    a pass never lists them): its changes can then be trusted alone."""
    folders, since = db.unverified_folders(
        remote_folder(mapping), _exclusions(mapping, config_path))
    return since is not None and not folders


def has_state(mapping, config_path=None):
    """True when the picture of the mapping's Proton folder is complete, so
    its passes look at what changed only (the "ready" of a two-way mapping in
    the editor and the real-time count)."""
    if config_path is None:
        return False
    path = syncdb.database_path(config_path)
    if not os.path.isfile(path):
        return False
    try:
        with syncdb.SyncDB(path) as db:
            return picture_complete(db, mapping, config_path)
    except Exception:
        return False


# ── The event stream ─────────────────────────────────────────────────────────

_PASS = {}      # the stream run of this pass, for the two-way mappings


def _iso_seconds(value):
    """Epoch seconds of an ISO 8601 date, or None."""
    if not isinstance(value, str) or not value:
        return None
    try:
        import datetime
        return datetime.datetime.fromisoformat(
            value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _stream_node(node):
    """The ``record_node`` fields of a node the probe reported."""
    size = node.get("size")
    return {
        "uid": node.get("uid"),
        "type": node.get("type") if node.get("type") in _TYPES else None,
        "claimed_size": size if isinstance(size, int) and not isinstance(
            size, bool) else None,
        "claimed_mtime": _iso_seconds(node.get("modificationTime")),
        "sha1": node.get("sha1") if isinstance(node.get("sha1"), str) else None,
        "revision_uid": (node.get("revisionUid")
                         if isinstance(node.get("revisionUid"), str) else None),
    }



def _under(path, root):
    return isinstance(path, str) and path.startswith(root.rstrip("/") + "/")


class _Changes:
    """What the events of one run mean for the mappings.

    One-way mappings: the changes made on Proton by something else than the
    engine (kept as alerts) and the Proton folders to list again so that the
    mapping is put right (the mapping's own rules then apply: a file removed
    or modified there is sent again, and in a mirror mapping a file added
    there goes to the trash).

    Two-way mappings: the changes their next pass applies (kept in the
    database until a pass completes)."""

    def __init__(self, mappings, twoway_mappings=()):
        # {remote root: mapping}, the longest root first.
        self.roots = sorted(((remote_folder(m), m) for m in mappings),
                            key=lambda rm: -len(rm[0]))
        self.twoway_roots = sorted(
            (remote_folder(m) for m in twoway_mappings), key=lambda r: -len(r))
        self.relist = {}            # remote folder -> (mapping, root, added?)

    def mapping_of(self, path):
        """(root, mapping) of the one-way mapping ``path`` is in, below its
        root; (None, None) when it is in none."""
        if not isinstance(path, str):
            return None, None
        for root, mapping in self.roots:
            if _under(path, root):
                return root, mapping
        return None, None

    def twoway_of(self, path):
        """The root of the two-way mapping ``path`` is in, below it; None."""
        for root in self.twoway_roots:
            if _under(path, root):
                return root
        return None

    @staticmethod
    def local(mapping, root, path):
        return os.path.join(mapping["source"], *path[len(root) + 1:].split("/"))

    def ask(self, path, root, mapping, added=False):
        folder = posixpath.dirname(path)
        known = self.relist.get(folder)
        self.relist[folder] = (mapping, root, added or bool(known and known[2]))


def _local_entry(local_path):
    """os.stat of a local item, read through a listing of its folder: on an
    NFS mount, a stat alone can answer from a stale cache. None when absent."""
    folder, name = os.path.split(local_path)
    try:
        if name not in os.listdir(folder):
            return None
        return os.stat(local_path)
    except OSError:
        return None


def _differs(node, entry):
    """True when the Proton file ``node`` is not the local file ``entry``:
    another size, or a date later than the local one (the date Proton keeps is
    the local date at the send, to the millisecond). A local file newer than
    Proton is a send still to come, not a change made elsewhere."""
    size = node.get("claimed_size")
    mtime = node.get("claimed_mtime")
    local_ms = entry.st_mtime_ns // 1_000_000
    proton_ms = (round(mtime * 1000) if isinstance(mtime, (int, float))
                 else None)
    if proton_ms is not None and proton_ms > local_ms:
        return True                         # newer on Proton
    if proton_ms is not None and proton_ms < local_ms:
        return False                        # a send still to come
    return isinstance(size, int) and size != entry.st_size


def _content(before, now):
    """How a file compares between what the base held and what the event
    says: "same", "changed" or "revised" (a new version with the same
    content). The SHA-1 decides when both sides have one. Without it, a size
    or date difference means a change, and so does a new version: a backup
    must not skip a version it cannot prove identical. (The rule the probe
    applied when it kept a map of its own.)"""
    new_revision = bool(before.get("revision_uid") and now.get("revision_uid")
                        and before["revision_uid"] != now["revision_uid"])
    if before.get("sha1") and now.get("sha1"):
        if before["sha1"].lower() != now["sha1"].lower():
            return "changed"
        return "revised" if new_revision else "same"
    if (before.get("claimed_size") != now.get("claimed_size")
            or before.get("claimed_mtime") != now.get("claimed_mtime")):
        return "changed"
    return "changed" if new_revision else "same"


def _alert(db, changes, root, mapping, path, kind, now, other=None):
    rel = path[len(root) + 1:]
    other_rel = other[len(root) + 1:] if other else None
    db.add_alert(root, rel, kind, other_rel, now)
    changes.ask(path, root, mapping, added=(kind == "added"))
    if other:
        changes.ask(other, root, mapping)


def _twoway_changes(db, changes, before, path, fields, now):
    """The changes of the two-way mappings: what the item was (``before``,
    its row; None when the base did not know it) and where it is now
    (``path``, None when it is gone, trashed or out of every known folder),
    kept for their next pass. Written before the event moves the picture of
    Proton: an event read twice adds the same change twice, which a pass
    applies once; one never applied would be lost."""
    old = before["remote_path"] if before else None
    old_root = changes.twoway_of(old) if old else None
    new_root = changes.twoway_of(path) if path else None
    kind = (fields or {}).get("type") or (before or {}).get("type")

    def keep(root, change):
        if fields and fields.get("type") == "file":
            if fields.get("claimed_size") is not None:
                change["size"] = fields["claimed_size"]
            if fields.get("sha1"):
                change["sha1"] = fields["sha1"]
        db.add_twoway_change(root, change, now)

    if old_root and old_root == new_root:
        rel = path[len(new_root) + 1:]
        if old != path:
            keep(new_root, {"action": "moved", "type": kind, "path": rel,
                            "from": old[len(old_root) + 1:]})
        if kind == "file":
            content = _content(before, fields)
            if content == "changed":
                keep(new_root, {"action": "modified", "type": kind,
                                "path": rel})
            elif content == "revised":
                keep(new_root, {"action": "revised", "type": kind,
                                "path": rel})
        return
    if old_root:
        db.add_twoway_change(old_root, {
            "action": "removed", "type": kind,
            "path": old[len(old_root) + 1:]}, now)
    if new_root:
        keep(new_root, {"action": "created", "type": kind,
                        "path": path[len(new_root) + 1:]})


def _apply_event(db, event, now, roots=frozenset(), changes=None):
    """One event of the stream applied to what the database knows of Proton:
    an item created, changed, moved or renamed under a known folder is
    recorded at its place; trashed, deleted, gone, or moved out of every known
    folder, it is forgotten with its subtree. A folder seen created is known
    in full from then on (empty then; what comes into it comes by later
    events), as if it had been listed.

    ``roots``: the ids of the mappings' own folders found by this same run,
    in place, in the trash or moved. An event about one of them is left
    alone: its parent is above the mapping, so the base never knows it, and
    the event would make it forget the whole mapping (found in production: a
    folder trashed, then restored). The place check of the run is the
    authority on those; only a folder gone for good is forgotten.

    ``changes``: when given, what the event changed in a one-way mapping is
    compared with the local folder, which is the reference of such a mapping
    (a difference is a change made on Proton by something else than the
    engine: its own trash, renames and moves are already in the base, and
    what it sends is the local file itself); what it changed in a two-way
    mapping is kept for its next pass."""
    kind = event.get("type")
    uid = event.get("nodeUid")
    if not isinstance(uid, str) or not uid:
        return
    if uid in roots:
        return
    before = db.node(uid)

    def removed():
        if changes is None or before is None:
            return
        _twoway_changes(db, changes, before, None, None, now)
        root, mapping = changes.mapping_of(before["remote_path"])
        if mapping and _local_entry(changes.local(
                mapping, root, before["remote_path"])) is not None:
            if db.sending(posixpath.dirname(before["remote_path"]) or "/"):
                # The engine was sending into this folder and has not read
                # it again since (a pass stopped during a send): the item
                # gone is the old copy of a file it was replacing, not a
                # change made elsewhere. No alert; the folder is listed
                # again, which sets the base right and lifts the mark.
                changes.ask(before["remote_path"], root, mapping)
                return
            _alert(db, changes, root, mapping, before["remote_path"],
                   "removed", now)

    if kind == "node_deleted" or event.get("gone") is True:
        removed()
        db.forget_uid(uid)
        return
    if kind not in _EVENT_TYPES_ON_NODES:
        return
    node = event.get("node")
    if not isinstance(node, dict):
        return
    name = node.get("name")
    if (node.get("trashed") is True or not isinstance(name, str) or not name
            or "/" in name):
        removed()
        db.forget_uid(uid)
        return
    parent_uid = node.get("parentUid")
    parent = db.node(parent_uid) if parent_uid else None
    if parent is not None and parent.get("type") == "folder":
        path = parent["remote_path"].rstrip("/") + "/" + name
    elif before is not None and not _folder_known(db, before["remote_path"]):
        # Its new folder is unknown, and so is the one it was in: the base
        # cannot tell whether it moved. It stays where it was (under its new
        # name, if it has one); a listing of that folder sets it right. Taken
        # for a removal, the item the engine had just sent was signalled
        # « removed from Proton » (found in production).
        path = posixpath.join(posixpath.dirname(before["remote_path"]), name)
    else:
        removed()                   # moved out of every folder the base knows
        db.forget_uid(uid)
        return
    fields = _stream_node(node)
    if changes is not None:
        _twoway_changes(db, changes, before, path, fields, now)
        _compare(db, changes, before, path, fields, now)
    db.record_node(path, fields, now)
    if (kind == "node_created" and before is None
            and fields.get("type") == "folder"):
        db.mark_listed(path, now)


def _folder_known(db, remote_path):
    """True when the base knows, by its id, the folder ``remote_path`` is
    in: an item that leaves it for a folder the base does not know has then
    really left every folder the base follows."""
    row = db.node_at(posixpath.dirname(remote_path.rstrip("/")) or "/")
    return row is not None and row.get("type") == "folder"


def _compare(db, changes, before, path, fields, now):
    """The alerts of one item now at ``path`` (``before``: its row before)."""
    root, mapping = changes.mapping_of(path)
    here = (_local_entry(changes.local(mapping, root, path))
            if mapping else None)
    old = before["remote_path"] if before else None
    if old and old != path:
        old_root, old_mapping = changes.mapping_of(old)
        old_here = (_local_entry(changes.local(old_mapping, old_root, old))
                    if old_mapping else None)
        if old_mapping and old_here is not None:
            if mapping is old_mapping and here is None:
                _alert(db, changes, root, mapping, path, "renamed", now,
                       other=old)
                return
            _alert(db, changes, old_root, old_mapping, old, "removed", now)
        if mapping and here is None:
            _alert(db, changes, root, mapping, path, "added", now)
        return
    if not mapping:
        return
    if here is None:
        if before is None:
            _alert(db, changes, root, mapping, path, "added", now)
        elif _content_changed(before, fields):
            _alert(db, changes, root, mapping, path, "modified", now)
        # Otherwise the base already knew it there: it was not added on
        # Proton, it is missing HERE (removed or renamed here since), which
        # the next pass handles. Taken for an addition, a folder the engine
        # had just created, renamed here at once (« Nouveau dossier »), was
        # signalled « added on Proton » and then trashed (found in production).
    elif fields.get("type") == "file" and _differs(fields, here):
        _alert(db, changes, root, mapping, path, "modified", now)


def _content_changed(before, fields):
    """True when the event shows a file content other than the one the base
    knew: another revision, or another SHA-1."""
    if fields.get("type") != "file":
        return False
    for key in ("revision_uid", "sha1"):
        new, old = fields.get(key), before.get(key)
        if new and old and new != old:
            return True
    return False


def _put_right(db, changes, now):
    """Ask that the folders touched on Proton be listed again: at the next
    pass (the base keeps the request), and at once by the real-time consumer
    when it runs (a marker in its queue, as for a local change). A folder
    where something was added goes with the deletions on when the scheduled
    passes have them: a mirror mapping then sends it to the trash, under the
    usual guards; a mapping without deletions never deletes anything."""
    if not changes.relist:
        return
    try:
        import local_watcher
        queue = (appconfig.QUEUE_DIR if appconfig is not None
                 else os.path.expanduser("~/.proton-drive-sync/queue"))
    except Exception:
        local_watcher = None
    try:
        import schedule_manager
        deletions = bool(schedule_manager.read_service_delete())
    except Exception:
        deletions = False
    for folder, (mapping, root, added) in sorted(changes.relist.items()):
        db.ask_relist(folder, now)
        if local_watcher is None:
            continue
        local = (mapping["source"] if folder == root
                 else changes.local(mapping, root, folder))
        if not os.path.isdir(local):
            continue
        try:
            local_watcher.write_marker(
                queue, local, bool(added and deletions
                                   and mapping.get("allow_delete")))
        except OSError:
            pass




def stream_check(mappings, config_path, apply=True, timeout=None):
    """One run of the probe in "stream only" mode: {remote folder: Result},
    the place check of the Proton folder of each folder mapping of the
    mappings file and of ``mappings`` (``replaced`` when another folder than
    the one the database knew is now at the path). With ``apply``, the events
    of their volumes are applied to the sync database, with what they mean
    for each mapping (see ``_Changes``), and the bookmarks moved after. The
    answer is kept for the two-way pass of the same run (``begin_pass``)."""
    timeout = PROBE_TIMEOUT if timeout is None else timeout
    one_way, two_way = _folder_mappings(config_path, mappings)
    folders = list(dict.fromkeys(remote_folder(m) for m in one_way + two_way))

    def all_failed(result):
        return {f: result for f in folders}

    probe = probe_path()
    if not probe:
        return all_failed(Result(False, _(
            "the events probe {n} was not found (put it next to the scripts or "
            "on the PATH)").format(n=PROBE_NAME)))
    data_dir = shared_dir(config_path)
    try:
        os.makedirs(data_dir, exist_ok=True)
    except OSError as exc:
        return all_failed(Result(False, _(
            "its data folder cannot be created: {e}").format(e=exc)))
    try:
        db = syncdb.SyncDB(syncdb.database_path(config_path))
    except Exception as exc:
        db = None
        print(_("   ⚠  Proton ids are no longer recorded for this pass ({e}); "
                "the pass goes on.").format(e=exc))
    try:
        found = _stream_run(probe, db, folders, data_dir, apply, timeout,
                            all_failed, one_way, two_way)
    finally:
        if db is not None:
            db.close()
    if apply:
        _PASS.clear()
        _PASS.update(config_path=os.path.abspath(config_path), results=found)
    return found


def _stream_run(probe, db, folders, data_dir, apply, timeout, all_failed,
                one_way=(), two_way=()):
    known_roots = {}
    request = {"roots": [], "bookmarks": {}, "known": []}
    for folder in folders:
        row = db.node_at(folder) if db is not None else None
        known_roots[folder] = row["uid"] if row else None
        request["roots"].append({"path": folder, "uid": known_roots[folder]}
                                if known_roots[folder] else {"path": folder})
    if db is not None and apply:
        request["bookmarks"] = db.stream_bookmarks()
        request["known"] = db.node_uids()
    input_path = os.path.join(data_dir, "stream-input.json")
    try:
        with open(input_path, "w", encoding="utf-8") as handle:
            os.chmod(input_path, 0o600)
            json.dump(request, handle)
    except OSError as exc:
        return all_failed(Result(False, _(
            "its data folder cannot be created: {e}").format(e=exc)))
    cmd = [probe, "events", "stream", "-j", "--input", input_path]
    env = dict(os.environ, PROTON_SYNC_EVENTS_DIR=data_dir)
    started = time.monotonic()
    try:
        done = subprocess.run(
            cmd, env=env, stdin=subprocess.DEVNULL, capture_output=True,
            text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return all_failed(Result(False, _(
            "it did not answer within {s} seconds").format(s=timeout),
            elapsed=time.monotonic() - started))
    except OSError as exc:
        return all_failed(Result(False, _(
            "it could not be started: {e}").format(e=exc)))
    elapsed = time.monotonic() - started
    if done.returncode != 0:
        said = ((done.stderr or "") + " " + (done.stdout or "")).strip()
        said = " ".join(said.split())[:300]
        if _TOO_OLD_FOR_STREAM.search(said):
            reason = _("the events probe is too old to read the event stream; "
                       "build it again (see events-probe/"
                       "README.md)")
        elif _NO_SESSION.search(said):
            reason = _("there is no signed-in session; run: {n} auth "
                       "login").format(n=PROBE_NAME)
            _record_session_now()
        else:
            reason = _("it failed (exit {c}): {s}").format(
                c=done.returncode, s=said or _("no message"))
        return all_failed(Result(False, reason, elapsed=elapsed))
    try:
        data = json.loads(done.stdout)
    except ValueError:
        return all_failed(Result(False, _("the output is not valid JSON")))
    roots = data.get("roots") if isinstance(data, dict) else None
    scopes = data.get("scopes") if isinstance(data, dict) else None
    if not isinstance(roots, list) or not isinstance(scopes, list):
        return all_failed(Result(False, _(
            "the output has no valid \"roots\" and \"scopes\" lists")))
    by_path = {}
    for item in roots:
        if isinstance(item, dict) and isinstance(item.get("path"), str):
            by_path.setdefault(item["path"], item)
    now = time.time()
    out = {}
    in_place = set()
    for folder in folders:
        item = by_path.get(folder)
        if item is None:
            result = Result(False, _("the probe said nothing about this folder"))
        elif isinstance(item.get("error"), str):
            missing = item.get("missing")
            missing = missing if missing in _MISSING else None
            now_at = item.get("nowAt")
            now_at = (now_at if isinstance(now_at, str) and now_at.startswith("/")
                      else None)
            result = Result(False, _("it could not read this folder: {e}").format(
                e=item["error"]), folder_missing=bool(
                    missing or _FOLDER_MISSING.search(item["error"])),
                missing=missing, now_at=now_at if missing == "moved" else None)
            if db is not None and apply and missing == "gone":
                db.forget_nodes(folder)
            elif missing in ("trashed", "moved") and isinstance(
                    item.get("uid"), str) and item["uid"]:
                # In the trash or moved, the folder still exists, with its
                # content: what the base knows of it is kept, so that it is
                # right again the moment the folder is back in place.
                in_place.add(item["uid"])
        elif isinstance(item.get("uid"), str) and item["uid"]:
            result = Result(True)
            result.replaced = bool(known_roots.get(folder)
                                   and known_roots[folder] != item["uid"])
            in_place.add(item["uid"])
            if db is not None and apply:
                db.record_node(folder, {"uid": item["uid"], "type": "folder"}, now)
                if isinstance(item.get("scopeId"), str) and item["scopeId"]:
                    db.set_root_scope(folder, item["scopeId"])
        else:
            result = Result(False, _("the probe said nothing about this folder"))
        result.elapsed = elapsed
        out[folder] = result
    if db is not None and apply:
        changes = _Changes(one_way, two_way)
        _apply_scopes(db, scopes, now, in_place, changes)
        _put_right(db, changes, now)
    return out


def _apply_scopes(db, scopes, now, roots=frozenset(), changes=None):
    """The events of each volume, then its new bookmark, in that order: a run
    stopped in between reads the same events again next time."""
    for scope in scopes:
        if not isinstance(scope, dict):
            continue
        scope_id = scope.get("scopeId")
        last = scope.get("last")
        if not isinstance(scope_id, str) or not scope_id:
            continue
        if isinstance(scope.get("error"), str):
            continue                # not read: same bookmark, same events
        since = None
        if scope.get("started") is True:
            since = now             # followed from now on
        removed = False
        for event in scope.get("events") or ():
            if not isinstance(event, dict):
                continue
            kind = event.get("type")
            if kind == "tree_refresh":
                # Proton asks to read everything again: what was listed before
                # now may have missed a change. Each folder becomes current
                # again when it is next listed; nothing is read now (a two-way
                # mapping lists its whole Proton side on its next pass).
                since = now
                print("   ℹ  " + _("[events] Proton asked to read everything "
                                   "again on one volume: the picture of Proton "
                                   "is complete again folder by folder, as "
                                   "each one is next listed; the two-way "
                                   "mappings list their whole Proton side on "
                                   "their next pass."))
                continue
            if kind == "tree_remove":
                removed = True
                continue
            _apply_event(db, event, now, roots, changes)
        if removed:
            db.drop_stream(scope_id)
        elif isinstance(last, str) and last:
            db.save_stream(scope_id, last, since)


NOT_INSTALLED = "not-installed"


def check_destinations(mappings, config_path, dry_run=False):
    """Ask the probe, in one run, whether the Proton folder of each one-way
    folder mapping of ``mappings`` is still in place: there, out of the trash,
    at its path. Returns (results, reason): {normalized source: Result} for the
    folders checked, and the reason no check could be made (None when it was,
    or when there was nothing to check). ``NOT_INSTALLED`` as the reason: no
    probe at all, which is not a fault for one-way mappings.

    The same run reads the event stream of the volumes and applies what it
    says to the sync database (``stream_check``); not on a dry run, which
    leaves the bookmarks where they are."""
    wanted = [m for m in mappings
              if m.get("type") == "folder" and m.get("source")
              and m.get("dest_parent")]
    if not wanted:
        return {}, None
    if not probe_path():
        return {}, NOT_INSTALLED
    blocked = session_gate()
    if blocked is not None:
        return {}, blocked
    found = stream_check(wanted, config_path, apply=not dry_run)
    results = {os.path.normpath(m["source"]): found[remote_folder(m)]
               for m in wanted}
    if not any(r.ok or r.missing for r in results.values()):
        return results, next(iter(results.values())).reason
    return results, None


def describe_missing(source, remote, missing, now_at, refused):
    """One line saying what happened to a mapping's Proton folder ``remote``,
    then ``refused`` (what was not done), then the ways out."""
    name = os.path.basename(os.path.normpath(source))
    reset = _("To recreate it where it was, from the files here: select the "
              "mapping in the editor and press “♻ Reset mapping”.")
    if missing == "trashed":
        what = _("the Proton folder of this mapping, {r}, is in the Proton "
                 "trash (itself or a folder above it).").format(r=remote)
        ways = [_("If it went there by mistake: restore it from the Proton "
                  "trash, and the next pass carries on."), reset]
    elif missing == "moved" and now_at:
        what = _("the Proton folder of this mapping was moved or renamed: it "
                 "is now {n}, instead of {r}.").format(n=now_at, r=remote)
        if posixpath.basename(now_at) == name:
            ways = [_("To go on backing up into it: in the editor, set the "
                      "destination of this mapping to {d}; what is already "
                      "there is not sent again.").format(
                          d=posixpath.dirname(now_at) or "/"), reset]
        else:
            ways = [_("Its name on Proton is no longer the name of the folder "
                      "here: to go on backing up into it, rename it back to "
                      "{f} on Proton.").format(f=name), reset]
    elif missing == "moved":
        what = _("the Proton folder of this mapping, {r}, was moved out of "
                 "“My files”.").format(r=remote)
        ways = [_("To go on backing up into it: move it back to {r} on "
                  "Proton.").format(r=remote), reset]
    else:
        what = _("the Proton folder of this mapping, {r}, no longer "
                 "exists.").format(r=remote)
        ways = [reset, _("If the mapping is no longer wanted: remove it.")]
    # Translated: French puts a space before the colon.
    return " ".join([_("{p}: {w}").format(p=source, w=what), refused] + ways)


def poll(config_path, sync_mappings, upload_mappings, global_ex=None):
    """The real-time poll (``--twoway-poll``): one run of the probe for every
    folder mapping (``stream_check``): the place of their Proton folders, and
    the event stream applied to the sync database. Returns (sources, reason,
    checks): ``reason`` when two-way sync is paused; else the sources of the
    two-way mappings to run now, those with changes waiting and a complete
    picture of Proton (empty when nothing is new); ``checks``, {normalized
    source: Result} of the one-way folder mappings checked (empty when none
    could be). The run is kept for ``begin_pass``, so the pass that follows
    does not read the probe again.

    A two-way mapping whose picture of Proton is not complete is left to the
    scheduled pass, which lists its whole Proton side (not every 30 s).

    A two-way mapping whose exclusions changed since its last pass is run too,
    with no event: its pass lists the whole Proton side once, and the new
    exclusions apply within a poll, as a priming applies them for a one-way
    mapping. ``global_ex`` are the file's global exclusions; None skips this
    check.

    Without a usable probe, nothing is checked and the one-way mappings say
    nothing: their passes run as before (only the two-way ones pause)."""
    _PASS.clear()
    runnable, _skipped = twoway.scope(sync_mappings, upload_mappings)
    wanted = [m for m in runnable
              if m.get("type") != "file"
              and os.path.exists(m.get("source") or "")]
    check = [m for m in upload_mappings or ()
             if isinstance(m, dict) and m.get("type") == "folder"
             and m.get("source") and m.get("dest_parent")]
    if check and not wanted and not probe_path():
        check = []          # no probe: nothing to check, nothing to say
    if not wanted and not check:
        return [], None, {}
    blocked = session_gate(quiet=True)
    if blocked is not None:
        return [], (blocked if wanted else None), {}
    found = stream_check(check + wanted, config_path)
    checks = {os.path.normpath(m["source"]): found[remote_folder(m)]
              for m in check}
    if not wanted:
        return [], None, checks
    places = [found[remote_folder(m)] for m in wanted]
    if not any(r.ok or r.missing or r.folder_missing for r in places):
        return [], places[0].reason, checks
    ready = []
    try:
        with syncdb.SyncDB(syncdb.database_path(config_path)) as db:
            waiting = db.twoway_waiting()
            for m in wanted:
                root = remote_folder(m)
                if (found[root].ok
                        and (waiting.get(root)
                             or _exclusions_moved(db, m, global_ex))
                        and picture_complete(db, m, config_path)
                        and not db.get_meta(_flag_key(m))):
                    ready.append(m["source"])
    except Exception:
        return [], None, checks
    return ready, None, checks


def begin_pass(mappings, config_path, dry_run=False):
    """Make sure the event stream was read in this run, once for every
    mapping (the real-time poll, or the one-way check of the pass, may have
    read it already): the two-way mappings then take their changes from the
    database. Nothing is read on a dry run, nor when the probe's session
    cannot be used (each mapping then says why it pauses)."""
    if dry_run:
        return
    wanted = [m for m in mappings if m.get("type") != "file"]
    if not wanted:
        return
    if _PASS.get("config_path") == os.path.abspath(config_path):
        return              # read in this run already
    blocked = session_gate()
    if blocked is not None:
        _PASS.clear()
        _PASS.update(config_path=os.path.abspath(config_path), reason=blocked)
        return
    stream_check(wanted, config_path)


def _place(mapping):
    """The place check of the mapping's Proton folder in this run's stream
    read, or None when there was none."""
    found = _PASS.get("results") or {}
    return found.get(remote_folder(mapping))


def abandon_pass():
    """Forget this run's stream read. Nothing is lost: the changes of a
    mapping wait in the database until one of its passes completes."""
    _PASS.clear()


def end_pass():
    _PASS.clear()



# ── Installing the probe ─────────────────────────────────────────────────────
# The probe is built by GitHub Actions from the sources of this repository and
# attached to a release of its own (tag probe-v<version>). The application
# expects one version and one binary: both are written here, and the workflow
# refuses to publish a build whose SHA-256 is not this one, so a release that
# was tampered with never passes. Nothing is downloaded but on a gesture of
# the user (the editor's button, the setup assistant, or --install-probe):
# the engine itself never downloads anything.

PROBE_VERSION = "0.7.0"
PROBE_SHA256 = ("b0b578ca0e54c5bbb53af84792898d46"
                "2118ac4ad349264017ddeddb72e23bb3")
PROBE_ASSET = "proton-sync-events-linux-x64"
PROBE_RELEASES = ("https://github.com/lafontaj/proton-drive-cli-sync/"
                  "releases/download")
PROBE_VERSION_FILE = "probe-version.json"
_VERSION_LINE = re.compile(r"proton_drive_cli_sync@([0-9][\w.\-]*)")

PROBE_OK = "ok"             # the expected version is installed
PROBE_MISSING = "missing"   # no probe at all
PROBE_OTHER = "other"       # another version is installed
PROBE_UNKNOWN = "unknown"   # its version could not be read


def probe_download_url():
    return "%s/probe-v%s/%s" % (PROBE_RELEASES, PROBE_VERSION, PROBE_ASSET)


def probe_install_dir():
    """Where the probe is installed: next to the scripts, the first place the
    engine looks, like the CLI; when that folder cannot be written to (an
    application installed by a package, read-only), ~/.local/bin, the
    folder of one user's programs, where the engine looks for it by name."""
    here = os.path.dirname(os.path.abspath(__file__))
    if os.access(here, os.W_OK):
        return here
    return os.path.expanduser("~/.local/bin")


def _data_dir():
    if appconfig is not None:
        return appconfig.DATA_DIR
    return os.path.expanduser("~/.proton-drive-sync")


def _read_version(path, timeout=30):
    """The version a probe binary gives (`--version`), or None."""
    try:
        done = subprocess.run([path, "--version"], stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    found = _VERSION_LINE.search((done.stdout or "") + " " + (done.stderr or ""))
    return found.group(1) if found else None


def installed_probe_version(path=None):
    """The version of the installed probe, or None. Kept on disk with what it
    describes (path, date, size), so that a new process does not run the
    binary again for nothing; a failure is never kept."""
    path = path or probe_path()
    if not path:
        return None
    try:
        st = os.stat(path)
    except OSError:
        return None
    key = {"path": os.path.abspath(path), "mtime": st.st_mtime_ns,
           "size": st.st_size}
    memo = os.path.join(_data_dir(), PROBE_VERSION_FILE)
    try:
        with open(memo, "r", encoding="utf-8") as handle:
            saved = json.load(handle)
        if isinstance(saved, dict) and saved.get("key") == key \
                and isinstance(saved.get("version"), str):
            return saved["version"]
    except (OSError, ValueError):
        pass
    version = _read_version(path)
    if version:
        try:
            os.makedirs(os.path.dirname(memo), exist_ok=True)
            tmp = memo + ".tmp"
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump({"key": key, "version": version}, handle)
            os.replace(tmp, memo)
        except OSError:
            pass
    return version


def probe_install_state():
    """(state, installed version): PROBE_OK, PROBE_MISSING, PROBE_OTHER or
    PROBE_UNKNOWN."""
    path = probe_path()
    if not path:
        return PROBE_MISSING, None
    version = installed_probe_version(path)
    if version is None:
        return PROBE_UNKNOWN, None
    return (PROBE_OK if version == PROBE_VERSION else PROBE_OTHER), version


def install_probe(progress=None, url=None, target_dir=None, opener=None):
    """Download the probe this version of the application expects, check its
    SHA-256 and its version, and put it next to the scripts; the one that was
    there stays beside it (``proton-sync-events.previous``). Returns
    (ok, message, path). ``progress(done, total)`` is called while it
    downloads (total None when unknown). Nothing is replaced unless every
    check passed."""
    import urllib.request
    url = url or probe_download_url()
    target_dir = target_dir or probe_install_dir()
    try:
        os.makedirs(target_dir, exist_ok=True)
    except OSError as exc:
        return False, _("The events probe could not be put in place: "
                        "{e}").format(e=exc), None
    target = os.path.join(target_dir, PROBE_NAME)
    part = os.path.join(target_dir, "." + PROBE_NAME + ".download")
    opener = opener or (lambda u: urllib.request.urlopen(u, timeout=60))
    digest = hashlib.sha256()
    try:
        with opener(url) as answer, open(part, "wb") as out:
            try:
                total = int(answer.headers.get("Content-Length") or 0) or None
            except (AttributeError, ValueError, TypeError):
                total = None
            done = 0
            while True:
                chunk = answer.read(1024 * 1024)
                if not chunk:
                    break
                out.write(chunk)
                digest.update(chunk)
                done += len(chunk)
                if progress:
                    progress(done, total)
    except Exception as exc:
        _remove(part)
        return False, _("The events probe could not be downloaded from {u}: "
                        "{e}").format(u=url, e=exc), None
    if digest.hexdigest() != PROBE_SHA256:
        _remove(part)
        return False, _("The downloaded file is not the expected events probe "
                        "(its SHA-256 fingerprint differs); nothing was "
                        "replaced."), None
    os.chmod(part, 0o755)
    version = _read_version(part)
    if version != PROBE_VERSION:
        _remove(part)
        return False, _("The downloaded events probe says it is version {v}, "
                        "{e} was expected; nothing was replaced.").format(
                            v=version or "?", e=PROBE_VERSION), None
    try:
        if os.path.exists(target):
            # Renamed, not overwritten: a binary in use cannot be written to
            # ("Text file busy"), and the old one stays for a way back.
            os.replace(target, target + ".previous")
        os.replace(part, target)
    except OSError as exc:
        _remove(part)
        return False, _("The events probe could not be put in place: "
                        "{e}").format(e=exc), None
    message = _("Events probe {v} installed: {p}").format(
        v=PROBE_VERSION, p=target)
    if shutil.which(PROBE_NAME) != target:
        # ~/.local/bin, not on the PATH of this session. The engine finds the
        # probe there by name; only a command typed by hand would not.
        message += "\n\n" + _("This folder is not on the PATH: the application "
                           "finds the probe there, but to run it yourself in a "
                           "terminal, type its full path.")
    return True, message, target


def _remove(path):
    try:
        os.remove(path)
    except OSError:
        pass


# ── The probe's session ──────────────────────────────────────────────────────
# The probe signs in on its own, apart from the CLI. Once per pass, before it
# reads anything, `auth status` says whether it is signed in and to which
# account. A probe signed in to another account than the CLI would report the
# changes of another Drive: the two-way mappings are paused. So they are when it
# is signed out, or does not answer: a probe that does not answer a regular call
# is not working, whatever the reason.

AUTH_TIMEOUT = 60                       # seconds for one `auth status`
AUTH_REUSE = 600                        # a good answer is reused this long
STATUS_FILE = "probe-status.json"

SIGNED_IN = "signed-in"
SIGNED_OUT = "signed-out"
NO_ANSWER = "no-answer"                 # network, server, proxy, timeout
MISSING = "missing"                     # no probe binary
TOO_OLD = "too-old"                     # a probe without `auth status`
BROKEN = "broken"                       # it did not start (keyring, crash)


class AuthStatus:
    """What `auth status` answered. ``state`` is one of the constants above;
    ``emails`` lists every address of the probe's account, primary first;
    ``reason`` says in plain words what went wrong, when something did."""

    def __init__(self, state, primary=None, emails=None, reason="",
                 rejected=False):
        self.state = state
        self.primary = primary
        self.emails = list(emails or ())
        self.reason = reason
        self.rejected = rejected        # signed out because Proton refused it


def status_path():
    if appconfig is not None:
        base = appconfig.DATA_DIR
    else:
        base = os.path.expanduser("~/.proton-drive-sync")
    return os.path.join(base, STATUS_FILE)


def login_command():
    """The probe's sign-in command (in the browser, as the CLI's), or None
    when there is no probe."""
    probe = probe_path()
    return [probe, "auth", "login"] if probe else None


def logout_command():
    probe = probe_path()
    return [probe, "auth", "logout"] if probe else None


def probe_auth_status(timeout=None):
    """Run `auth status -j` and return an AuthStatus. Never raises."""
    if timeout is None:
        timeout = AUTH_TIMEOUT
    probe = probe_path()
    if not probe:
        return AuthStatus(MISSING, reason=_(
            "the events probe {n} was not found (put it next to the scripts or "
            "on the PATH)").format(n=PROBE_NAME))
    try:
        done = subprocess.run(
            [probe, "auth", "status", "-j"], stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return AuthStatus(NO_ANSWER, reason=_(
            "it did not answer within {s} seconds").format(s=timeout))
    except OSError as exc:
        return AuthStatus(BROKEN, reason=_("it could not be started: {e}").format(
            e=exc))
    said = " ".join(((done.stderr or "") + " " + (done.stdout or "")).split())
    if done.returncode not in (0, 3, 4):
        if re.search(r"Unknown command", said, re.I):
            return AuthStatus(TOO_OLD, reason=_(
                "this version of {n} cannot say whether it is signed in; "
                "install the current one").format(n=PROBE_NAME))
        return AuthStatus(BROKEN, reason=_("it failed (exit {c}): {s}").format(
            c=done.returncode, s=said[:300] or _("no message")))
    try:
        data = json.loads(done.stdout)
    except ValueError:
        data = None
    if not isinstance(data, dict):
        return AuthStatus(BROKEN, reason=_("its answer is not valid JSON"))
    if done.returncode == 0 and data.get("signedIn") is True:
        emails = [e for e in data.get("emails") or () if isinstance(e, str) and e]
        primary = data.get("primaryEmail")
        primary = primary if isinstance(primary, str) and primary else (
            emails[0] if emails else None)
        if primary and primary not in emails:
            emails.insert(0, primary)
        if not primary:
            return AuthStatus(BROKEN, reason=_("its answer names no account"))
        return AuthStatus(SIGNED_IN, primary, emails)
    if done.returncode == 3 and data.get("signedIn") is False:
        rejected = data.get("reason") == "session-rejected"
        return AuthStatus(SIGNED_OUT, rejected=rejected, reason=(
            _("Proton refused its session (expired or revoked)") if rejected
            else _("it is not signed in")))
    if done.returncode == 4:
        return AuthStatus(NO_ANSWER, reason=_(
            "it could not reach Proton: {e}").format(
                e=str(data.get("error") or _("no message"))[:300]))
    return AuthStatus(BROKEN, reason=_("its answer is not the expected one"))


def same_account(cli_account, emails):
    """True when the CLI's account is one of the probe's addresses, False when
    it is not, None when the CLI's account is not known (nothing to compare)."""
    if not cli_account:
        return None
    wanted = cli_account.strip().lower()
    return any(e.strip().lower() == wanted for e in emails)


def _probe_fingerprint():
    probe = probe_path()
    if not probe:
        return None
    try:
        st = os.stat(probe)
    except OSError:
        return None
    return [probe, int(st.st_mtime), st.st_size]


def write_status(status, cli_account):
    """Record what the probe answered, for the editor and the tray icon.
    Best effort: an unwritable file costs the display, never the pass."""
    doc = {"ts": time.time(), "state": status.state,
           "primary": status.primary, "emails": status.emails,
           "cli_account": cli_account,
           "same_account": (same_account(cli_account, status.emails)
                            if status.state == SIGNED_IN else None),
           "rejected": status.rejected, "reason": status.reason,
           "probe": _probe_fingerprint()}
    path = status_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(doc, handle)
        os.replace(tmp, path)
    except OSError:
        pass
    return doc


def read_status():
    """The last recorded answer (a dict), or None."""
    try:
        with open(status_path(), "r", encoding="utf-8") as handle:
            doc = json.load(handle)
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


def _reusable(doc, cli_account):
    """A good answer recorded less than AUTH_REUSE seconds ago, for the same
    CLI account and the same probe binary. A failure is never reused."""
    if not isinstance(doc, dict):
        return False
    ts = doc.get("ts")
    return (doc.get("state") == SIGNED_IN and doc.get("same_account") is True
            and isinstance(ts, (int, float)) and 0 <= time.time() - ts < AUTH_REUSE
            and doc.get("cli_account") == cli_account
            and doc.get("probe") == _probe_fingerprint())


def gate_reason(doc):
    """Why the two-way mappings cannot use the probe, from a recorded answer
    (see write_status), or None when they can."""
    if not isinstance(doc, dict):
        return _("its state is not known")
    state = doc.get("state")
    reason = doc.get("reason") or ""
    if state == SIGNED_OUT:
        return _("{r}; sign it in from ⚙ Configuration (or run: {n} auth "
                 "login)").format(r=reason, n=PROBE_NAME)
    if state != SIGNED_IN:
        return reason or _("its state is not known")
    if doc.get("same_account") is False:
        return _("it is signed in to another Proton account ({p}) than the CLI "
                 "({c}); sign it in again from ⚙ Configuration").format(
                     p=doc.get("primary"), c=doc.get("cli_account"))
    return None


def _record_session_now():
    """The event stream was just refused for want of a session, although the
    recorded answer said « signed in » (a good answer is reused for
    AUTH_REUSE seconds). Ask the probe at once and record what it says: the
    editor and the tray icon read that record, and so does the next pass.
    Without this, they went on showing « signed in » until the recorded
    answer expired — up to ten minutes after the session was gone.
    Best effort: never raises."""
    try:
        known = read_status() or {}
        cli_account = known.get("cli_account")
        try:
            cli_account = getattr(twoway._ps, "CURRENT_ACCOUNT", None) or cli_account
        except Exception:
            pass
        write_status(probe_auth_status(), cli_account)
    except Exception:
        pass


def check_session(cli_account, force=False):
    """The probe's session, as a recorded answer (a dict, see write_status):
    a good answer recorded less than AUTH_REUSE seconds ago is reused unless
    ``force``; otherwise the probe is asked and its answer recorded."""
    if not force:
        doc = read_status()
        if _reusable(doc, cli_account):
            return doc
    return write_status(probe_auth_status(), cli_account)


_GATE = {}      # one check per pass: {"done": True, "reason": ...}


def session_gate(quiet=False):
    """Check the probe's session once per pass. Returns None when the probe may
    be used, else the reason it may not. ``quiet``: the real-time poll, which
    writes nothing when all is well."""
    if _GATE.get("done"):
        return _GATE["reason"]
    cli_account = getattr(twoway._ps, "CURRENT_ACCOUNT", None)
    if cli_account is None and quiet:
        # The poll does not call the CLI: the account the last pass or the
        # editor found is the one to compare with.
        cli_account = (read_status() or {}).get("cli_account")
    doc = check_session(cli_account)
    reason = gate_reason(doc)
    if (doc.get("state") == SIGNED_IN and doc.get("same_account") is None
            and not quiet):
        _say(_("The CLI's account is not known (nothing it created was found), "
               "so the events probe's account ({p}) could not be compared with "
               "it.").format(p=doc.get("primary")))
    _GATE.update(done=True, reason=reason)
    return reason




# ── The rescan flag ──────────────────────────────────────────────────────────
# Set before a full listing of the Proton side, cleared once it completed: a
# listing that stops halfway is not forgotten, the next pass lists everything.


def _flag_key(mapping):
    return "events_rescan:" + mapping_id(mapping)


def _flag(config_path, mapping, value=None):
    """Read the flag (value None), set it (True) or clear it (False)."""
    db = syncdb.SyncDB(syncdb.database_path(config_path))
    try:
        if value is None:
            return db.get_meta(_flag_key(mapping)) == "1"
        if value:
            db.set_meta(_flag_key(mapping), "1")
        else:
            db.delete_meta(_flag_key(mapping))
        return value
    finally:
        db.close()


def _meta(config_path, key, value=None, drop=False):
    """Read a meta row (default), write it (value) or delete it (drop)."""
    db = syncdb.SyncDB(syncdb.database_path(config_path))
    try:
        if drop:
            db.delete_meta(key)
            return None
        if value is not None:
            db.set_meta(key, value)
            return value
        return db.get_meta(key)
    finally:
        db.close()


def _waiting_key(mapping):
    return "events_waiting:" + mapping_id(mapping)


def _held_folders(config_path, mapping):
    """The Proton folders (relative to the mapping root) where a deletion was
    waiting at the end of the last pass."""
    try:
        found = json.loads(_meta(config_path, _waiting_key(mapping)) or "[]")
    except ValueError:
        return set()
    if not isinstance(found, list):
        return set()
    return {f for f in found if isinstance(f, str)}


def _store_held(config_path, mapping, folders):
    if folders:
        _meta(config_path, _waiting_key(mapping),
              json.dumps(sorted(folders)))
    else:
        _meta(config_path, _waiting_key(mapping), drop=True)


def _say(text):
    print("  ℹ  [events] " + text)


def _warn(text):
    print("  ⚠  [events] " + text)


# A full listing of the Proton side is long and rare: the line that says why
# carries its own tag, so that the real-time consumer can relay it to its
# journal whatever the language.
FULL_LISTING_TAG = "[full-listing]"


def _say_full(text, warn=False):
    print("  " + ("⚠" if warn else "ℹ") + "  " + FULL_LISTING_TAG + " " + text)


# The real-time poll compares the exclusions of the mappings file with those
# the mapping's last pass left in force — the fingerprint its cache entry
# holds — read from the database, where the cache lives (local_cache.py),
# without loading the whole cache.
def _exclusions_moved(db, mapping, global_ex):
    """True when the exclusions of the mappings file differ from those the
    mapping's last pass left in force. Cache not yet in the database (no pass
    of this version yet), no entry for the mapping's folder, or no global
    exclusions given: False."""
    if global_ex is None or not mapping.get("source"):
        return False
    try:
        if db.local_migrated() is None:
            return False
        text = db.local_entry(os.path.normpath(mapping["source"]))
        if text is None:
            return False
        sig, _synced = twoway._ps.Cache._entry(json.loads(text))
    except (ValueError, AttributeError):
        return False
    if not isinstance(sig, dict):
        return False
    current = twoway._ps.mapping_exclusions(mapping, global_ex)
    return ((current.fingerprint() if current else None)
            != sig.get("excl"))


def _has_history(config_path, mapping):
    """True when the database holds a file or folder row inside the mapping."""
    prefix = (mapping.get("source") or "").rstrip(os.sep) + os.sep
    db = syncdb.SyncDB(syncdb.database_path(config_path))
    try:
        return (any(r["local_path"].startswith(prefix) for r in db.rows())
                or any(r["local_path"].startswith(prefix)
                       for r in db.folders()))
    finally:
        db.close()


def _waiting_changes(config_path, mapping):
    """(last seq, changes) kept for this mapping, and whether the picture of
    its Proton folder is complete."""
    with syncdb.SyncDB(syncdb.database_path(config_path)) as db:
        upto, changes = db.twoway_changes(remote_folder(mapping))
        return upto, changes, picture_complete(db, mapping, config_path)


def _applied(config_path, mapping, upto):
    """The changes kept up to ``upto`` were applied by a complete pass."""
    if upto:
        with syncdb.SyncDB(syncdb.database_path(config_path)) as db:
            db.clear_twoway_changes(remote_folder(mapping), upto)


def _exclusions_changed(cache, mapping, exclusions):
    """True when the exclusions in force differ from those of the mapping's
    last complete pass (the fingerprint the pass wrote in the cache entry of
    its own folder). An ordinary pass looks only at the folders that changed:
    the copies of a newly excluded name, already on Proton, would never be
    seen. Nothing on record: False, the other rules decide."""
    if cache is None or not mapping.get("source"):
        return False
    raw = cache.data.get(os.path.normpath(mapping["source"]))
    if raw is None:
        return False
    sig, _synced = cache._entry(raw)
    if not isinstance(sig, dict):
        return False
    current = exclusions.fingerprint() if exclusions else None
    return sig.get("excl") != current


def run_mapping(mapping, config_path, cache, exclusions, dry_run=False,
                verbose=False, allow_mass_delete=False, global_ex=None,
                delete=False, full_check=False, local_dirs=None):
    """Reconcile one two-way mapping, looking only at the folders its changes
    (kept from the event stream) point at. Returns True when the pass
    completed, False when it did not, and ``twoway.PAUSED`` when the probe
    could not be used and nothing was done (never a full listing on its
    own)."""
    kw = dict(dry_run=dry_run, verbose=verbose,
              allow_mass_delete=allow_mass_delete, global_ex=global_ex,
              delete=delete)
    report = {}
    still = set()           # folders where a deletion waits after this pass

    def run(changes=None, events_read=None, extra=None):
        report.clear()
        done = twoway.sync_mapping(
            mapping, config_path, cache, exclusions, changes=changes,
            events_read=events_read, report=report, extra_folders=extra,
            local_dirs=local_dirs if changes is not None else None, **kw)
        still.update(report.get("waiting_folders") or ())
        return done

    def store(complete):
        # An incomplete pass may not have reached every held folder: keep them.
        _store_held(config_path, mapping,
                    still if complete else still | held)
        if complete and report.get("deletions_waiting"):
            _waiting()


    if mapping.get("type") == "file":
        _say(_("Listing the Proton side: a single-file mapping has no folder "
               "to watch."))
        return run()
    if dry_run:
        # A dry run moves no bookmark and applies no change: it does not read
        # the event stream at all.
        _say(_("Listing the whole Proton side: a dry run does not use the "
               "events probe."))
        return run()
    held = _held_folders(config_path, mapping)
    blocked = _PASS.get("reason")
    if blocked is None:
        place = _place(mapping)
        if place is None:
            blocked = session_gate() or _("the event stream was not read in "
                                          "this pass")
        elif not place.ok and not place.folder_missing:
            blocked = place.reason
    else:
        place = None
    if blocked is not None and not full_check:
        _pause(_("the events probe could not be used: {r}. It is tried again on "
                 "the next pass.").format(r=blocked), mapping)
        return twoway.PAUSED
    reason = None
    if place is not None and not place.ok and place.missing in ("trashed",
                                                                "moved"):
        # The probe found the mapping's own folder, in the trash or elsewhere.
        # Refused, as for a folder gone: nothing is listed through a path that
        # no longer leads to it, nor sent into the trash.
        source = mapping.get("source") or ""
        print("  ⚠  [folder-missing] " + describe_missing(
            source, remote_folder(mapping), place.missing, place.now_at,
            _("Nothing was changed, here or on Proton.")))
        _meta(config_path, twoway.needs_reset_key(source), "1")
        twoway._ps._RUN.add("destinations_missing")
        return False
    created_here = False
    if place is not None and not place.ok and place.folder_missing:
        if not _has_history(config_path, mapping):
            # A new mapping whose Proton folder is not there yet: there is
            # nothing to list on that side, and the uploads of this pass
            # create it.
            _say(_("Listing the Proton side: its folder does not exist yet, "
                   "so this pass creates it."))
            created_here = True
        # Otherwise the mapping's own folder is gone from Proton. The listing
        # below finds it missing: the pass is refused and the mapping noted
        # for a reset, which is the way out the line gives.
        reason = ""
    elif blocked is not None:
        _say_full(_("The events probe could not be used: {r}. Listing the "
                    "whole Proton side, as a full check was asked for.").format(
                        r=blocked), warn=True)
        reason = ""
    elif place is not None and place.ok:
        # The folder is in place (brought back from the trash, say): a reset
        # note of an earlier pass no longer holds, even when nothing of the
        # folder is listed on this pass.
        source = mapping.get("source") or ""
        if _meta(config_path, twoway.needs_reset_key(source)) is not None:
            _meta(config_path, twoway.needs_reset_key(source), drop=True)
    upto, changes, complete_picture = _waiting_changes(config_path, mapping)
    if reason is None and full_check:
        reason = _("a full check was asked for")
    elif reason is None and _flag(config_path, mapping):
        reason = _("the previous listing of the whole Proton side did not "
                   "finish")
    elif reason is None and not _has_history(config_path, mapping):
        reason = _("nothing is recorded yet for this folder")
    elif reason is None and not complete_picture:
        reason = _("the picture of its Proton folder is not complete (a "
                   "folder not read since the event stream has been followed)")
    elif reason is None and _exclusions_changed(cache, mapping, exclusions):
        reason = _("its exclusions changed since its last full listing")
    if reason is not None:
        if reason:
            _say_full(_("Listing the whole Proton side: {r}.").format(
                r=reason.rstrip(". ")))
        # Set before the listing, cleared only once it completed: a listing
        # that stops halfway must not be forgotten.
        _flag(config_path, mapping, True)
        complete = run()
        store(complete)
        if not complete:
            return complete
        _flag(config_path, mapping, False)  # the listing saw everything
        _applied(config_path, mapping, upto)
        if not dry_run and mapping.get("source"):
            # Every folder was read on both sides and every file compared with
            # its last sync by SHA-1: the editor shows ✅✅, as for a one-way
            # mapping after a SHA1 check.
            cache.mark_sha1_verified(mapping["source"], time.time())
        if created_here:
            _follow_created(mapping, config_path)
        return complete
    complete = run(changes, len(changes), held)
    store(complete)
    if complete:
        _applied(config_path, mapping, upto)
    return complete


def _follow_created(mapping, config_path):
    """The probe was asked about the mapping's Proton folder at the start of
    the pass, before this pass created it: it is asked again now, so that it
    follows the folder from the end of this pass. The mapping is then ready
    for real time at once; the count shown after a priming said otherwise
    until the next poll, half a minute later (found in production). A probe
    that does not answer changes nothing: the next poll does it."""
    try:
        stream_check([mapping], config_path)
    except Exception:
        pass


def _pause(why, mapping):
    print("  ⏸ " + _("Two-way sync paused for {s}: {w}").format(
        s=mapping.get("source") or "", w=why))
    twoway._ps._RUN.add("twoway_paused")


def _waiting():
    _say(_("A deletion is waiting for a pass that may apply it; its folder is "
           "looked at again on the next pass."))
