"""Events trigger of the two-way sync.

The events probe (``proton-sync-events``, see experimental/events-probe) tells
which paths of one Proton folder changed since its last run. Here those paths
only decide which folders the pass looks at: the listing of a folder stays the
truth, and every guard of the full pass runs unchanged. The probe is asked
first with ``--keep`` (its bookmark stays where it is); only after a complete
pass is it read again without ``--keep`` to move the bookmark, and what that
second run reports beyond the first is applied too.

All the two-way mappings of a pass share one probe run (``--shared``): the
event stream of each Proton volume is read once for all of them, instead of
twice per mapping. ``begin_pass`` asks the probe, with ``--keep``, about every
mapping of the pass; each mapping is then reconciled with its own changes; and
``end_pass`` reads again without ``--keep``, for the mappings whose pass
completed only, and applies what arrived in between. The probe keeps a bookmark
per folder: a mapping left out of the second run (its pass failed, or the pass
was restricted to other mappings) is not moved on and gets the same events
again next time. Its data folder is one per mappings file.

For the one-way (upload) mappings, the probe runs in "stream only" mode
(``events stream``): ``check_destinations`` asks it, once per pass and on every
real-time tick, whether their Proton folders are still there, out of the
trash and at their path, and what the event stream of their volume says since
the last time. The probe keeps no state for that: the bookmark of each volume
lives in the sync database (``syncdb``), which also holds what Proton last
showed of each item (``proton_nodes``, filled by the engine's listings). The
events about known items are applied there, and the bookmark is moved only
after. Nothing is decided from them yet: they keep that picture of Proton
current. A probe built before ``events stream`` falls back to
``--check-only`` (the place only). Without a usable probe, the one-way
mappings run as before, unchecked; the two-way ones pause.

Before the probe reads anything, its session is checked once per pass
(``auth status``): it must be signed in, to the same Proton account as the
CLI. The probe has a session of its own, so the two can differ. The answer is
written to ``probe-status.json`` in the data folder, where the editor and the
tray icon read it.
"""

__version__ = "1.8.0"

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
# The probe's first run lists the whole subtree, one call per folder: it gets
# its own, much longer limit (6 hours).
FIRST_WALK_TIMEOUT = 6 * 3600
# After a first walk that failed slowly, the mapping waits this long (a day)
# before the next try; a failure faster than SLOW_FAILURE seconds costs nothing
# and is tried again on the next pass.
FIRST_WALK_RETRY = 24 * 3600
SLOW_FAILURE = 60
STATE_FILE = "changes-state.json"   # the probe's own, in its data folder
# Room the system leaves for the probe's arguments (all the Proton folders of
# the pass) and its environment; ARG_MAX is about 2 MB on Linux.
try:
    ARG_ROOM = os.sysconf("SC_ARG_MAX") - 4096
except (ValueError, OSError, AttributeError):
    ARG_ROOM = 2 * 1024 * 1024 - 4096

_ACTIONS = ("created", "modified", "revised", "moved", "removed")
_TYPES = ("file", "folder")
_NO_SESSION = re.compile(
    r"log ?in|sign ?in|session|authenticat|credential|unauthori[sz]ed", re.I)
# The probe says the watched folder was lost ("State reset") or that Proton
# asked for a full refresh: either way only a full listing can be trusted.
# The watched Proton folder does not exist (yet): the real probe says
# "Node not found" or "Item not found", the fake one "was not found".
_FOLDER_MISSING = re.compile(r"(Node|Item) not found|was not found", re.I)
_STATE_RESET = re.compile(r"State reset|asked for a full refresh", re.I)
# Why the probe says a folder is not where it is watched (its "missing" field).
_MISSING = ("gone", "trashed", "moved")
# A probe built before --check-only refuses the option.
_TOO_OLD_FOR_CHECK = re.compile(r"Unknown option '--check-only'", re.I)
# A probe built before `events stream` does not know the command.
# (The CLI framework answers "Command not found: events stream", exit 1.)
_TOO_OLD_FOR_STREAM = re.compile(r"Command not found: events stream", re.I)
_EVENT_TYPES_ON_NODES = ("node_created", "node_updated")


class Result:
    """What one probe run returned: ``ok`` with the parsed fields, or not ok
    with a ``reason`` in plain words. ``pending``: the probe did not read the
    folder this time, it waits for its turn to be listed in full."""

    def __init__(self, ok, reason="", initialized=False, events_read=0,
                 changes=None, notes=None, elapsed=0.0, folder_missing=False,
                 pending=False, missing=None, now_at=None):
        self.elapsed = elapsed
        self.folder_missing = folder_missing
        self.pending = pending
        # Not where it is watched: "gone", "trashed" or "moved" (with now_at,
        # its Proton path now, when the probe knows it).
        self.missing = missing
        self.now_at = now_at
        # A folder only checked (its place, not its content), and whether
        # another folder than last time is now at its path.
        self.check_only = False
        self.replaced = False
        # Read from its own bookmark by a shared run: to be recorded even
        # without any change, or every pass reads it apart again.
        self.caught_up = False
        self.ok = ok
        self.reason = reason
        self.initialized = initialized
        self.events_read = events_read
        self.changes = changes if changes is not None else []
        self.notes = notes if notes is not None else []


def probe_path():
    """The probe binary: next to the scripts, else on the PATH. None when
    there is none."""
    here = os.path.join(os.path.dirname(os.path.abspath(__file__)), PROBE_NAME)
    if os.path.isfile(here) and os.access(here, os.X_OK):
        return here
    return shutil.which(PROBE_NAME)


def remote_folder(mapping):
    """The Proton folder a mapping watches."""
    return twoway._remote_folder(
        mapping.get("source") or "", mapping.get("dest_parent") or "", None)


def mapping_id(mapping):
    """Stable id of a mapping: its source and its Proton folder."""
    text = (mapping.get("source") or "") + "\0" + remote_folder(mapping)
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def events_dir(mapping):
    """Data folder of the probe for this mapping; two mappings never share one."""
    if appconfig is not None:
        base = appconfig.DATA_DIR
    else:
        base = os.path.expanduser("~/.proton-drive-sync")
    return os.path.join(base, "events", mapping_id(mapping))


def _safe_path(value):
    """A path relative to the watched folder, or None when it is not one."""
    if not isinstance(value, str) or not value or "\0" in value:
        return None
    if value.startswith("/"):
        return None
    if any(p in ("", ".", "..") for p in value.split("/")):
        return None
    return value


def _parse(text):
    """The Result of a probe's output, or a failure for output that is not the
    documented JSON."""
    try:
        data = json.loads(text)
    except ValueError:
        return Result(False, _("the output is not valid JSON"))
    return _parse_folder(data)


def _parse_folder(data):
    """The Result of the JSON object a probe gives for one folder."""
    if not isinstance(data, dict):
        return Result(False, _("the output is not a JSON object"))
    initialized = data.get("initialized")
    events_read = data.get("eventsRead", 0)
    raw = data.get("changes", [])
    if not isinstance(initialized, bool):
        return Result(False, _("the output has no valid \"initialized\" field"))
    if (not isinstance(events_read, int) or isinstance(events_read, bool)
            or events_read < 0):
        return Result(False, _("the output has no valid \"eventsRead\" field"))
    if not isinstance(raw, list):
        return Result(False, _("the output has no valid \"changes\" list"))
    changes = []
    for item in raw:
        if (not isinstance(item, dict) or item.get("action") not in _ACTIONS
                or item.get("type") not in _TYPES):
            return Result(False, _("the output holds a change that is not valid"))
        if _safe_path(item.get("path")) is None:
            return Result(False, _(
                "the output names a path outside the watched folder"))
        if item["action"] == "moved" and _safe_path(item.get("from")) is None:
            return Result(False, _(
                "the output names a move without a valid old path"))
        if "from" in item and item["action"] != "moved":
            if _safe_path(item["from"]) is None:
                return Result(False, _(
                    "the output names a path outside the watched folder"))
        changes.append(item)
    notes = data.get("notes", [])
    notes = [str(n) for n in notes] if isinstance(notes, list) else []
    result = Result(True, "", initialized, events_read, changes, notes)
    result.caught_up = data.get("caughtUp") is True
    return result


def has_state(mapping, config_path=None):
    """True when the probe knows this mapping's Proton folder, so its next run
    is not a first walk. With ``config_path``: in the shared data folder of that
    mappings file (a record, or a single-folder state waiting to be taken over).
    Without it: the state file of this mapping's own data folder, readable and
    naming its Proton folder (its folderUid is there too)."""
    if config_path is not None:
        base = os.path.join(shared_dir(config_path), "shared")
        suffix = "-" + _folder_hash(remote_folder(mapping)) + ".json"
        try:
            if any(n.endswith(suffix)
                   for n in os.listdir(os.path.join(base, "folders"))):
                return True
        except OSError:
            pass
        return (os.path.isfile(os.path.join(base, "legacy",
                                            mapping_id(mapping) + ".json"))
                or has_state(mapping))
    try:
        with open(os.path.join(events_dir(mapping), STATE_FILE), "r",
                  encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return False
    return (isinstance(data, dict)
            and data.get("folderPath") == remote_folder(mapping)
            and isinstance(data.get("folderUid"), str)
            and bool(data.get("folderUid")))


def read_changes(mapping, keep, timeout=None):
    """Run the probe on the mapping's Proton folder. ``keep`` leaves its
    bookmark where it is. Returns a Result; a missing binary, a failure, a
    timeout or output that is not valid is a failure with its reason.
    ``timeout`` is in seconds. During a pass (see ``begin_pass``), the first
    read of a mapping is the one the pass already made for all of them."""
    if keep and mapping_id(mapping) in _BATCH.get("results", {}):
        return _BATCH["results"][mapping_id(mapping)]
    started = time.monotonic()
    result = _read_changes(
        mapping, keep, PROBE_TIMEOUT if timeout is None else timeout)
    result.elapsed = time.monotonic() - started
    return result


def _read_changes(mapping, keep, timeout):
    probe = probe_path()
    if not probe:
        return Result(False, _(
            "the events probe {n} was not found (put it next to the scripts or "
            "on the PATH)").format(n=PROBE_NAME))
    if not os.path.isfile(probe) or not os.access(probe, os.X_OK):
        return Result(False, _(
            "the events probe {p} was not found or cannot be run").format(p=probe))
    folder = remote_folder(mapping)
    cmd = [probe, "events", "changes", "-j"]
    if keep:
        cmd.append("-k")
    cmd.append(folder)
    data_dir = events_dir(mapping)
    try:
        os.makedirs(data_dir, exist_ok=True)
    except OSError as exc:
        return Result(False, _("its data folder cannot be created: {e}").format(
            e=exc))
    env = dict(os.environ, PROTON_SYNC_EVENTS_DIR=data_dir)
    try:
        done = subprocess.run(
            cmd, env=env, stdin=subprocess.DEVNULL, capture_output=True,
            text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return Result(False, _("it did not answer within {s} seconds").format(
            s=timeout))
    except OSError as exc:
        return Result(False, _("it could not be started: {e}").format(e=exc))
    if done.returncode != 0:
        said = ((done.stderr or "") + " " + (done.stdout or "")).strip()
        said = " ".join(said.split())[:300]
        if _NO_SESSION.search(said):
            return Result(False, _(
                "there is no signed-in session; run: {n} auth login").format(
                    n=PROBE_NAME))
        return Result(False, _("it failed (exit {c}): {s}").format(
            c=done.returncode, s=said or _("no message")),
            folder_missing=bool(_FOLDER_MISSING.search(said)))
    return _parse(done.stdout)


# ── One probe run for every two-way mapping of a pass ───────────────────────

# Not able to read several folders at once: a probe built before `--shared`.
_TOO_OLD_FOR_SHARED = re.compile(
    r"Unknown option '-?s|Expected 1 arguments", re.I)

_BATCH = {}     # the pass's shared probe run: see begin_pass


def _folder_hash(folder):
    return hashlib.sha1(folder.encode("utf-8")).hexdigest()


def shared_dir(config_path):
    """Data folder of the probe for the two-way mappings of one mappings file:
    its records are per folder, and two files must never share one."""
    if appconfig is not None:
        base = appconfig.DATA_DIR
    else:
        base = os.path.expanduser("~/.proton-drive-sync")
    key = hashlib.sha1(os.path.abspath(config_path).encode("utf-8")
                       ).hexdigest()[:16]
    return os.path.join(base, "events-shared", key)


def _take_over(mapping, config_path):
    """Hand the state of a mapping's own data folder (the layout before shared
    runs) to the shared one, where the probe takes it over without listing the
    folder again; then remove that old folder."""
    old = events_dir(mapping)
    state = os.path.join(old, STATE_FILE)
    if not os.path.isfile(state):
        return
    legacy = os.path.join(shared_dir(config_path), "shared", "legacy")
    try:
        os.makedirs(legacy, exist_ok=True)
        os.replace(state, os.path.join(legacy, mapping_id(mapping) + ".json"))
    except OSError:
        return              # tried again on the next pass
    shutil.rmtree(old, ignore_errors=True)


def _arguments_fit(cmd, env):
    """True when the command line and the environment fit what the system
    accepts for one program (each string costs its length, its final zero and
    a pointer)."""
    size = sum(len(a.encode("utf-8")) + 9 for a in cmd)
    size += sum(len(k.encode("utf-8")) + len(v.encode("utf-8")) + 10
                for k, v in env.items())
    return size <= ARG_ROOM


def _run_shared(folders, config_path, keep, timeout, check=()):
    """One shared probe run on ``folders``: {folder: Result}. ``check``: more
    folders whose place only is checked (``--check-only``), in the same run and
    the same answer. A failure of the whole run gives every folder the same
    failed Result."""
    check = [c for c in dict.fromkeys(check) if c not in folders]

    def all_failed(result):
        return {f: result for f in list(folders) + check}

    probe = probe_path()
    if not probe:
        return all_failed(Result(False, _(
            "the events probe {n} was not found (put it next to the scripts or "
            "on the PATH)").format(n=PROBE_NAME)))
    cmd = [probe, "events", "changes", "-j", "-s"]
    if keep:
        cmd.append("-k")
    for folder in check:
        cmd.extend(["--check-only", folder])
    cmd.extend(folders)                 # Proton paths, all starting with "/"
    data_dir = shared_dir(config_path)
    env = dict(os.environ, PROTON_SYNC_EVENTS_DIR=data_dir)
    if not _arguments_fit(cmd, env):
        return all_failed(Result(False, _(
            "there are too many two-way mappings for one run of the probe "
            "({n}); 500 always fit").format(n=len(folders))))
    try:
        os.makedirs(data_dir, exist_ok=True)
    except OSError as exc:
        return all_failed(Result(False, _(
            "its data folder cannot be created: {e}").format(e=exc)))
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
        if check and _TOO_OLD_FOR_CHECK.search(said):
            # A probe from before --check-only: the watched folders are read
            # without the check, which is said to be impossible.
            out = (_run_shared(folders, config_path, keep, timeout)
                   if folders else {})
            for folder in check:
                out[folder] = Result(False, _(
                    "the events probe is too old to check the Proton folders "
                    "of the one-way mappings; build it again (see "
                    "experimental/events-probe/README.md)"), elapsed=elapsed)
            return out
        if _TOO_OLD_FOR_SHARED.search(said):
            reason = _("the events probe is too old to read several folders in "
                       "one run; build it again (see "
                       "experimental/events-probe/README.md)")
        elif _NO_SESSION.search(said):
            reason = _("there is no signed-in session; run: {n} auth "
                       "login").format(n=PROBE_NAME)
        else:
            reason = _("it failed (exit {c}): {s}").format(
                c=done.returncode, s=said or _("no message"))
        return all_failed(Result(False, reason, elapsed=elapsed))
    try:
        data = json.loads(done.stdout)
    except ValueError:
        return all_failed(Result(False, _("the output is not valid JSON")))
    answers = data.get("folders") if isinstance(data, dict) else None
    if not isinstance(answers, list):
        return all_failed(Result(False, _(
            "the output has no valid \"folders\" list")))
    by_folder = {}
    for item in answers:
        if isinstance(item, dict) and isinstance(item.get("folder"), str):
            by_folder.setdefault(item["folder"], item)
    out = {}
    for folder in list(folders) + check:
        item = by_folder.get(folder)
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
            result.check_only = folder in check
        elif folder in check:
            result = Result(True)
            result.check_only = True
            result.replaced = item.get("replaced") is True
        elif item.get("pending") is True:
            result = Result(False, _(
                "its first walk by the events probe comes on a later pass (one "
                "new folder is listed in full per pass)"), pending=True)
        else:
            result = _parse_folder(item)
        result.elapsed = elapsed
        out[folder] = result
    return out


def begin_pass(mappings, config_path, dry_run=False):
    """Ask the probe once, with ``--keep``, about every two-way mapping of the
    pass; ``read_changes`` then gives each mapping its part. Nothing is asked
    on a dry run, nor when the probe's session cannot be used (each mapping
    then says why it pauses)."""
    if _BATCH.get("prepared"):
        return              # the real-time poll has already read the probe
    _BATCH.clear()
    if dry_run:
        return
    wanted = [m for m in mappings if m.get("type") != "file"]
    if not wanted or session_gate() is not None:
        return
    batch = []
    for m in wanted:
        _take_over(m, config_path)
        if not has_state(m, config_path):
            failed = _first_failure(config_path, m)
            if failed and time.time() - failed[0] < FIRST_WALK_RETRY:
                continue            # it pauses until the retry time
        batch.append(m)
    if not batch:
        return
    folders = list(dict.fromkeys(remote_folder(m) for m in batch))
    first_walk = any(not has_state(m, config_path) for m in batch)
    found = _run_shared(folders, config_path, keep=True,
                        timeout=FIRST_WALK_TIMEOUT if first_walk
                        else PROBE_TIMEOUT)
    _BATCH.update(
        config_path=config_path, acks=[],
        results={mapping_id(m): found[remote_folder(m)] for m in batch})


def check_destinations(mappings, config_path, dry_run=False):
    """Ask the probe, in one run, whether the Proton folder of each one-way
    folder mapping of ``mappings`` is still in place: there, out of the trash,
    at its path. Returns (results, reason): {normalized source: Result} for the
    folders checked, and the reason no check could be made (None when it was,
    or when there was nothing to check). ``NOT_INSTALLED`` as the reason: no
    probe at all, which is not a fault for one-way mappings.

    The same run reads the event stream of their volumes and applies what it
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


class _Changes:
    """What the events of one run say about the one-way mappings: the changes
    made on Proton by something else than the engine (kept as alerts) and the
    Proton folders to list again so that the mapping is put right (the
    mapping's own rules then apply: a file removed or modified there is sent
    again, and in a mirror mapping a file added there goes to the trash)."""

    def __init__(self, mappings):
        # {remote root: mapping}, the longest root first.
        self.roots = sorted(((remote_folder(m), m) for m in mappings),
                            key=lambda rm: -len(rm[0]))
        self.relist = {}            # remote folder -> (mapping, root, added?)

    def mapping_of(self, path):
        """(root, mapping) of the one-way mapping ``path`` is in, below its
        root; (None, None) when it is in none."""
        if not isinstance(path, str):
            return None, None
        for root, mapping in self.roots:
            if path.startswith(root.rstrip("/") + "/"):
                return root, mapping
        return None, None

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


def _alert(db, changes, root, mapping, path, kind, now, other=None):
    rel = path[len(root) + 1:]
    other_rel = other[len(root) + 1:] if other else None
    db.add_alert(root, rel, kind, other_rel, now)
    changes.ask(path, root, mapping, added=(kind == "added"))
    if other:
        changes.ask(other, root, mapping)


def _apply_event(db, event, now, roots=frozenset(), changes=None):
    """One event of the stream applied to what the database knows of Proton:
    an item created, changed, moved or renamed under a known folder is
    recorded at its place; trashed, deleted, gone, or moved out of every known
    folder, it is forgotten with its subtree.

    ``roots``: the ids of the mappings' own folders found by this same run,
    in place, in the trash or moved. An event about one of them is left
    alone: its parent is above the mapping, so the base never knows it, and
    the event would make it forget the whole mapping (found in production: a
    folder trashed, then restored). The place check of the run is the
    authority on those; only a folder gone for good is forgotten.

    ``changes``: when given, what the event changed in a one-way mapping is
    compared with the local folder, which is the reference of such a mapping;
    a difference is a change made on Proton by something else than the
    engine (its own trash, renames and moves are already in the base, and
    what it sends is the local file itself)."""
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
        root, mapping = changes.mapping_of(before["remote_path"])
        if mapping and _local_entry(changes.local(
                mapping, root, before["remote_path"])) is not None:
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
    parent = db.node(node.get("parentUid")) if node.get("parentUid") else None
    if parent is None or parent.get("type") != "folder":
        removed()                   # moved out of every folder the base knows
        db.forget_uid(uid)
        return
    path = parent["remote_path"].rstrip("/") + "/" + name
    fields = _stream_node(node)
    if changes is not None:
        _compare(db, changes, before, path, fields, now)
    db.record_node(path, fields, now)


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
        _alert(db, changes, root, mapping, path, "added", now)
    elif fields.get("type") == "file" and _differs(fields, here):
        _alert(db, changes, root, mapping, path, "modified", now)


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
    """One run of the probe in "stream only" mode for the one-way folder
    ``mappings``: {remote folder: Result}, the Result of the place check of
    each (``check_only``; ``replaced`` when another folder than the one the
    database knew is now at the path). With ``apply``, the events of their
    volumes are applied to the sync database and the bookmarks moved after.
    A probe built before the stream mode gets the place check only
    (``--check-only``), as before."""
    timeout = PROBE_TIMEOUT if timeout is None else timeout
    folders = list(dict.fromkeys(remote_folder(m) for m in mappings))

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
        return _stream_run(probe, db, folders, config_path, data_dir, apply,
                           timeout, all_failed, mappings)
    finally:
        if db is not None:
            db.close()


def _stream_run(probe, db, folders, config_path, data_dir, apply, timeout,
                all_failed, mappings=()):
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
            # A probe from before the stream mode: the place only, as before.
            return _run_shared([], config_path, keep=True, timeout=timeout,
                               check=folders)
        if _NO_SESSION.search(said):
            reason = _("there is no signed-in session; run: {n} auth "
                       "login").format(n=PROBE_NAME)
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
        result.check_only = True
        result.elapsed = elapsed
        out[folder] = result
    if db is not None and apply:
        changes = _Changes(mappings)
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
                # again when it is next listed; nothing is read now.
                since = now
                print("   ℹ  " + _("[events] Proton asked to read everything "
                                   "again on one volume: the picture of Proton "
                                   "kept for the one-way mappings is complete "
                                   "again folder by folder, as each one is "
                                   "next listed."))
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


def poll(config_path, sync_mappings, upload_mappings):
    """The real-time poll (``--twoway-poll``): one read of the probe, with
    ``--keep``, for every two-way mapping it already follows, and, in a run of
    its own (``stream_check``), a check of the Proton folders of the one-way
    folder mappings with the event stream of their volumes. Returns (sources, reason, checks): ``reason`` when
    two-way sync is paused; else the sources of the two-way mappings to run
    now, empty when nothing is new; ``checks``, {normalized source: Result} of
    the one-way folder mappings checked (empty when none could be). The read is
    kept for ``begin_pass``, so the pass that follows does not read the probe
    again.

    All the mappings it read run when one has something: the quiet ones look
    at no local folder and no Proton folder, and are acknowledged with the
    others, so that their bookmarks keep up. A mapping the probe has never
    listed is left to the scheduled pass (no first walk every 30 s).

    Without a usable probe, nothing is checked and the one-way mappings say
    nothing: their passes run as before (only the two-way ones pause)."""
    import twoway
    _BATCH.clear()
    runnable, _skipped = twoway.scope(sync_mappings, upload_mappings)
    wanted = []
    for m in runnable:
        if m.get("type") == "file" or not os.path.exists(m.get("source") or ""):
            continue
        _take_over(m, config_path)
        if has_state(m, config_path):
            wanted.append(m)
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
    checks = {}
    if check:
        # The one-way mappings: place check and event stream, in their own run
        # (stream only, no map). Their content is never read here.
        streamed = stream_check(check, config_path)
        checks = {os.path.normpath(m["source"]): streamed[remote_folder(m)]
                  for m in check}
    if not wanted:
        return [], None, checks
    folders = list(dict.fromkeys(remote_folder(m) for m in wanted))
    found = _run_shared(folders, config_path, keep=True, timeout=PROBE_TIMEOUT)
    results = {mapping_id(m): found[remote_folder(m)] for m in wanted}
    if not any(r.ok or r.pending for r in results.values()):
        return [], next(iter(results.values())).reason, checks
    if not any(r.ok and (r.changes or r.caught_up) for r in results.values()):
        return [], None, checks
    _BATCH.update(config_path=config_path, acks=[], results=results,
                  prepared=True)
    return [m["source"] for m in wanted], None, checks


def abandon_pass():
    """Forget the pass's shared run without moving any bookmark (the pass
    stopped on an error): every mapping gets the same events next time."""
    _BATCH.clear()


def end_pass():
    """Move the probe's bookmarks for the mappings whose pass completed, and
    apply to each what it reports beyond the first read. The others keep their
    bookmark and get the same events on the next pass."""
    acks = _BATCH.get("acks") or []
    config_path = _BATCH.get("config_path")
    _BATCH.clear()
    if all(quiet for *_rest, quiet in acks):
        return              # nothing read needs acknowledging
    for mapping, _first, _run, _store, quiet in acks:
        if quiet:
            _flag(config_path, mapping, True)   # as for the others
    folders = list(dict.fromkeys(remote_folder(a[0]) for a in acks))
    found = _run_shared(folders, config_path, keep=False,
                        timeout=PROBE_TIMEOUT)
    for mapping, first, run, store, _quiet in acks:
        _apply_second(mapping, config_path, first, found[remote_folder(mapping)],
                      run, store)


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
# Set from the moment the probe's bookmark may move until what it reported has
# been applied; while it stands, the next pass lists everything.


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


def _failed_key(mapping):
    return "events_first_failed:" + mapping_id(mapping)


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


def _first_failure(config_path, mapping):
    """(time, reason) of a first walk that failed, or None."""
    try:
        found = json.loads(_meta(config_path, _failed_key(mapping)) or "null")
        return float(found["time"]), str(found["reason"])
    except (ValueError, TypeError, KeyError):
        return None


def _say(text):
    print("  ℹ  [events] " + text)


def _warn(text):
    print("  ⚠  [events] " + text)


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


def run_mapping(mapping, config_path, cache, exclusions, dry_run=False,
                verbose=False, allow_mass_delete=False, global_ex=None,
                delete=False, full_check=False, local_dirs=None):
    """Reconcile one two-way mapping, using the events probe to look only at
    the folders that changed. Returns True when the pass completed, False when
    it did not, and ``twoway.PAUSED`` when the probe could not be used and
    nothing was done (never a full listing on its own)."""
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
        # The probe keeps its starting point and its bookmark in its data
        # folder, so a dry run does not call it at all.
        _say(_("Listing the whole Proton side: a dry run does not use the "
               "events probe."))
        return run()
    held = _held_folders(config_path, mapping)
    blocked = session_gate()
    if blocked is not None and not full_check:
        _pause(_("the events probe could not be used: {r}. It is tried again on "
                 "the next pass.").format(r=blocked), mapping)
        return twoway.PAUSED
    shared = mapping_id(mapping) in _BATCH.get("results", {})
    first_walk = not (has_state(mapping, config_path) if shared
                      else has_state(mapping))
    if first_walk and not full_check:
        failed = _first_failure(config_path, mapping)
        if failed and time.time() - failed[0] < FIRST_WALK_RETRY:
            _pause(_("the events probe's first walk failed ({r}). It is tried "
                     "again after {t}.").format(
                         r=failed[1], t=time.strftime(
                             "%Y-%m-%d %H:%M", time.localtime(
                                 failed[0] + FIRST_WALK_RETRY))), mapping)
            return twoway.PAUSED
    if blocked is not None:
        # A full check was asked for: list everything, without the probe.
        first = Result(False, blocked)
    else:
        first = read_changes(
            mapping, keep=True,
            timeout=FIRST_WALK_TIMEOUT if first_walk else PROBE_TIMEOUT)
    reason = None
    if first.pending and not full_check:
        _pause(first.reason + ".", mapping)
        return twoway.PAUSED
    if not first.ok and first.missing in ("trashed", "moved"):
        # The probe found the mapping's own folder, in the trash or elsewhere.
        # Refused, as for a folder gone: nothing is listed through a path that
        # no longer leads to it, nor sent into the trash.
        source = mapping.get("source") or ""
        print("  ⚠  [folder-missing] " + describe_missing(
            source, remote_folder(mapping), first.missing, first.now_at,
            _("Nothing was changed, here or on Proton.")))
        _meta(config_path, twoway.needs_reset_key(source), "1")
        twoway._ps._RUN.add("destinations_missing")
        return False
    if not first.ok and first.folder_missing:
        if not _has_history(config_path, mapping):
            # A new mapping whose Proton folder is not there yet: there is
            # nothing to list on that side, and the uploads of this pass
            # create it.
            _say(_("Listing the Proton side: its folder does not exist yet, "
                   "so this pass creates it."))
        # Otherwise the mapping's own folder is gone from Proton. The listing
        # below finds it missing: the pass is refused and the mapping noted
        # for a reset, which is the way out the line gives. Pausing here
        # instead, every pass, said neither what happened nor what to do.
        reason = ""
    elif not first.ok:
        if first_walk and first.elapsed > SLOW_FAILURE:
            _meta(config_path, _failed_key(mapping), json.dumps(
                {"time": time.time(), "reason": first.reason}))
        if not full_check:
            _pause(_("the events probe could not be used: {r}. It is tried "
                     "again on the next pass.").format(r=first.reason),
                   mapping)
            return twoway.PAUSED
        _warn(_("The events probe could not be used: {r}. Listing the whole "
                "Proton side, as a full check was asked for.").format(
                    r=first.reason))
        reason = ""
    else:
        _meta(config_path, _failed_key(mapping), drop=True)
        # The probe found the mapping's folder in place (brought back from the
        # trash, say): a reset note of an earlier pass no longer holds, even
        # when nothing of the folder is listed on this pass.
        source = mapping.get("source") or ""
        if _meta(config_path, twoway.needs_reset_key(source)) is not None:
            _meta(config_path, twoway.needs_reset_key(source), drop=True)
    if reason is None and first.initialized:
        reason = _("the probe has no starting point yet for this folder")
    elif reason is None and any(_STATE_RESET.search(n) for n in first.notes):
        reason = _("the probe reports that the watched folder was lost or "
                   "must be read again: {n}").format(n=" ".join(first.notes))
    elif reason is None and full_check:
        reason = _("a full check was asked for")
    elif reason is None and _flag(config_path, mapping):
        reason = _("the previous pass did not finish applying the events")
    elif reason is None and not _has_history(config_path, mapping):
        reason = _("nothing is recorded yet for this folder")
    if reason is not None:
        if reason:
            # The probe's notes end with a full stop of their own.
            _say(_("Listing the whole Proton side: {r}.").format(
                r=reason.rstrip(". ")))
        # Set before the listing, cleared only once it completed: a listing
        # that stops halfway must not be forgotten.
        _flag(config_path, mapping, True)
        complete = run()
        store(complete)
        if not complete:
            return complete
        _flag(config_path, mapping, False)  # the listing saw everything
        if first.ok and not first.initialized and (first.events_read > 0
                                                   or first.caught_up):
            _acknowledge(mapping, config_path, first, run, store)
        elif shared and first.ok:
            _join(mapping, first, run, store)
        return complete
    complete = run(first.changes, first.events_read, held)
    store(complete)
    if not complete:
        return complete
    if first.events_read > 0 or first.caught_up:
        _acknowledge(mapping, config_path, first, run, store)
    elif shared:
        _join(mapping, first, run, store)
    return complete


def _pause(why, mapping):
    print("  \u23f8 " + _("Two-way sync paused for {s}: {w}").format(
        s=mapping.get("source") or "", w=why))
    twoway._ps._RUN.add("twoway_paused")


def _waiting():
    _say(_("A deletion is waiting for a pass that may apply it; its folder is "
           "looked at again on the next pass."))


def _join(mapping, first, run, store):
    """A mapping with nothing to acknowledge (no event, or its first listing):
    it joins the second run only when that run takes place for others, so that
    its bookmark keeps up with theirs. Alone, it costs no second run."""
    _BATCH["acks"].append((mapping, first, run, store, True))


def _acknowledge(mapping, config_path, first, run, store):
    """Move the probe's bookmark after a complete pass and apply what it
    reports beyond the first read. A failure or stop in between leaves the
    rescan flag, so the next pass lists everything."""
    _flag(config_path, mapping, True)
    if mapping_id(mapping) in _BATCH.get("results", {}):
        # Read with the others, once every mapping of the pass is done.
        _BATCH["acks"].append((mapping, first, run, store, False))
        return
    _apply_second(mapping, config_path, first,
                  read_changes(mapping, keep=False), run, store)


def _apply_second(mapping, config_path, first, second, run, store):
    """What the run that moved the bookmark says, for one mapping."""
    if not second.ok:
        _warn(_("The events could not be marked as read: {r}. The next pass "
                "will list the whole Proton side.").format(r=second.reason))
        return
    if second.initialized:
        _warn(_("The probe started over instead of marking the events as read. "
                "The next pass will list the whole Proton side."))
        return
    extra = [c for c in second.changes if c not in first.changes]
    if extra:
        _say(_("{s}: {n} change(s) arrived while the pass ran; applying them."
               ).format(s=mapping.get("source") or "", n=len(extra)))
        done = run(extra, second.events_read)
        store(done)
        if not done:
            _warn(_("The late changes were not all applied. The next pass will "
                    "list the whole Proton side."))
            return
    _flag(config_path, mapping, False)
