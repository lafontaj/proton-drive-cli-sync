#!/usr/bin/env python3
"""Fake `proton-sync-events`: the same command line and output as the probe in
experimental/events-probe, driven by the fake Drive of FAKE_PROTON_STATE.

    fake_probe.py events changes [-k] [-e] [-j] <folder>
    fake_probe.py events changes -s [-k] [-e] [-j] <folder> [<folder> ...]
    fake_probe.py events changes -s [-k] [-j] [--check-only <folder> ...] [<folder> ...]
    fake_probe.py events stream -j --input <file.json>
    fake_probe.py auth status -j

It accepts exactly the options the real probe accepts (-s/--shared, -k/--keep,
-e/--events, -j/--json) and rejects every other one. With one folder and no
-s, its state is $PROTON_SYNC_EVENTS_DIR/changes-state.json: what the watched
folder held at the last bookmark. A change is the difference between that
snapshot and the fake Drive now, found by node uid. The first run on a folder,
or on another folder, only sets the starting point (and saves it even with
--keep, like the real one).

With -s (or several folders), like the real probe: one record per folder in
$PROTON_SYNC_EVENTS_DIR/shared/folders/, one JSON object
{"shared": true, "folders": [...], "forgotten": []} with one entry per folder
in the order given. A folder without a record is taken over from a state left
in shared/legacy/ (any file whose folderPath matches), else listed: one per
run, the others answer "pending". Like the real probe, a folder is found again
by the uid it had and its place checked: not found answers "error" with
"missing": "gone" and loses its record; in the trash, "trashed"; elsewhere,
"moved" with "nowAt" (its path now, under /my-files) — those two keep their
record. A folder now at the path (another one) is taken instead. The others
are read. --check-only folders get the same check and nothing else: no record,
no listing, only their uid kept (shared/checked.json); "checkOnly": true, and
"replaced": true when another folder than last time is at the path.

`events stream` (stream only mode) answers like the real probe: it keeps no
state of its own for the caller, the bookmarks come from the input file. The
fake Drive has no event log, so a bookmark names a snapshot of "My files"
(uid → path, parent, name, type, trashed, content) saved in
$PROTON_SYNC_EVENTS_DIR/stream/<bookmark>.json; the events since a bookmark
are the differences between that snapshot and the Drive now, by uid: created
(parents first), updated (moved, renamed, trashed or another content) and
deleted. The volume of the fake Drive is "fakevol". A bookmark whose snapshot
is missing answers a tree_refresh, like Proton asking to read everything
again; so does FAKE_PROBE_STREAM_REFRESH. Same relevance rule as the real
one: only events about a known item, or under one, or under a root, are
reported (with the item decrypted); the others are counted.

`auth status -j` answers like the real probe: exit 0 and
{"signedIn": true, "primaryEmail": ..., "emails": [...]} for the account of the
fake Drive (the one the fake CLI shows), exit 3 when not signed in, exit 4 when
Proton cannot be reached. It writes nothing and does not count as a run.

Test controls, all in the environment:
  FAKE_PROBE_AUTH     answer of `auth status`: signed-in (default), no-session,
                      rejected, check-failed, old (no such command, like a probe
                      older than `auth status`), or other:<address> (signed in
                      to another account)
  FAKE_PROBE_LOG      file; one JSON line per run with the arguments and data dir
  FAKE_PROBE_FAULT    "<fault>[:<run number>|:ack]" with fault one of fail, nosession,
                      hang, badjson, escape, killparent; ":ack" applies to the
                      runs without --keep only, without a suffix to every run
  FAKE_PROBE_NOTE     text added to the notes of every run (to model a probe note)
  FAKE_PROBE_NO_SHARED  set: behave like a probe older than -s (rejects it)
  FAKE_PROBE_NO_CHECK   set: behave like a probe older than --check-only
  FAKE_PROBE_NO_STREAM  set: behave like a probe older than `events stream`
  FAKE_PROBE_STREAM_REFRESH  set: every stream read answers a tree_refresh
  FAKE_PROBE_SCRIPT   JSON file {"<run number>" or "ack": [{"op": "write", "path": "/my-files/x",
                      "text": "..."}, {"op": "trash", "path": ...},
                      {"op": "move", "from": ..., "to": ...}]} applied to the
                      fake Drive just before that run, to model a change that
                      arrives between two runs
"""

__version__ = "1.5.0"

import base64
import hashlib
import json
import os
import signal
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import remote_state  # noqa: E402

KNOWN_OPTIONS = {"-k": "keep", "--keep": "keep", "-e": "events",
                 "--events": "events", "-j": "json", "--json": "json",
                 "-s": "shared", "--shared": "shared"}

HELP = """Usage: proton-sync-events events changes [options] <path>

Reports what changed inside one Drive folder since the previous run.

Options:
  -j, --json    Print one JSON object.
  -k, --keep    Do not advance the bookmark.
  -e, --events  Also list every event read.
"""


def _unknown_option_text(token):
    return ("Unknown option '%s'. To specify a positional argument starting "
            "with a '-', place it at the end of the command after '--'"
            % token.lstrip("-")[:1])


def _fail(message, code=1):
    print(message, file=sys.stderr)
    sys.exit(code)


def _ack_run(argv):
    """True for a run that moves the bookmark (no --keep)."""
    return not any(t in ("-k", "--keep") for t in argv)


def _count_run(data_dir):
    path = os.path.join(data_dir, "run-count")
    try:
        with open(path, "r", encoding="utf-8") as handle:
            number = int(handle.read().strip() or 0) + 1
    except (OSError, ValueError):
        number = 1
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(str(number))
    return number


def _fault_for(run_number, ack):
    raw = os.environ.get("FAKE_PROBE_FAULT", "")
    if not raw:
        return None
    name, _sep, number = raw.partition(":")
    if number == "ack":
        return name if ack else None
    if number and int(number) != run_number:
        return None
    return name


def _apply_script(run_number, ack):
    path = os.environ.get("FAKE_PROBE_SCRIPT")
    if not path or not os.path.exists(path):
        return
    with open(path, "r", encoding="utf-8") as handle:
        script = json.load(handle)
    steps = (script.get(str(run_number)) or []) + (
        script.get("ack") or [] if ack else [])
    if not steps:
        return
    drive = os.environ["FAKE_PROTON_STATE"]
    state = remote_state.load(drive)
    for step in steps:
        if step["op"] == "write":
            remote_state.store_file(
                state, step["path"], step.get("text", "").encode("utf-8"),
                step.get("mtime", time.time()))
        elif step["op"] == "trash":
            remote_state.trash_tree(state, step["path"])
        elif step["op"] == "move":
            remote_state.relocate(state, step["from"], step["to"])
    remote_state.assign_uids(state)
    remote_state.save(drive, state)


def _snapshot(state, folder):
    """{relative path: entry} of the live nodes below ``folder``."""
    prefix = folder.rstrip("/") + "/"
    found = {}
    for path, node in state["nodes"].items():
        if not path.startswith(prefix) or node.get("trashed"):
            continue
        rel = path[len(prefix):]
        entry = {"uid": node.get("uid"), "type": node.get("type"),
                 "revisions": node.get("revisions") or 1}
        if node.get("type") == "file":
            data = base64.b64decode(node.get("content_b64") or "")
            entry["sha1"] = hashlib.sha1(data).hexdigest()
            entry["size"] = len(data)
            entry["mtime"] = node.get("mtime")
        found[rel] = entry
    return found


def _change(action, rel, entry, **extra):
    out = {"action": action, "type": entry["type"], "path": rel}
    if entry["type"] == "file":
        out["size"] = entry["size"]
        if entry.get("mtime") is not None:
            out["modificationTime"] = remote_state.claimed_modification_time(
                entry["mtime"])
        out["sha1"] = entry["sha1"]
    out.update(extra)
    return out


def _diff(old, cur, state, folder):
    """The changes between two snapshots, one per top item like the real probe:
    a moved or removed folder is reported once, not once per item inside."""
    old_by_uid = {e["uid"]: rel for rel, e in old.items() if e.get("uid")}
    matched = set()
    changes = []
    moved_dirs = []
    for rel in sorted(cur):
        entry = cur[rel]
        before = None
        if entry.get("uid") and entry["uid"] in old_by_uid:
            before = old_by_uid[entry["uid"]]
        elif rel in old and (not old[rel].get("uid") or not entry.get("uid")):
            before = rel
        if before is None:
            changes.append(_change("created", rel, entry))
            continue
        matched.add(before)
        was = old[before]
        if before != rel:
            if entry["type"] == "folder":
                moved_dirs.append((before, rel))
            elif any(before.startswith(o + "/") and
                     rel == n + before[len(o):] for o, n in moved_dirs):
                continue
            extra = {"from": before}
            if entry["type"] == "file" and was.get("sha1") != entry["sha1"]:
                extra["reason"] = "content changed too"
            changes.append(_change("moved", rel, entry, **extra))
        elif entry["type"] == "file" and was.get("sha1") != entry["sha1"]:
            changes.append(_change("modified", rel, entry))
        elif entry["type"] == "file" and was.get("revisions") != entry["revisions"]:
            changes.append(_change("revised", rel, entry,
                                   reason="new version, identical content"))
    # A folder moved after its items were seen inside it: drop those items.
    changes = [c for c in changes if not (
        c["action"] == "moved" and c["type"] == "file" and any(
            c["from"].startswith(o + "/") and c["path"] == n + c["from"][len(o):]
            for o, n in moved_dirs))]
    gone = [rel for rel in sorted(old) if rel not in matched]
    removed_dirs = []
    for rel in gone:
        if any(rel.startswith(d + "/") for d in removed_dirs):
            continue
        entry = old[rel]
        node = state["nodes"].get(folder.rstrip("/") + "/" + rel)
        reason = "trashed" if node and node.get("trashed") else "deleted"
        if entry["type"] == "folder":
            removed_dirs.append(rel)
            inner = sum(1 for r in old if r.startswith(rel + "/"))
            if inner:
                reason += ", with the %d item(s) it contained" % inner
        changes.append(_change("removed", rel, entry, reason=reason))
    return changes


def _auth_status(argv):
    if argv[2:] not in (["-j"], ["--json"]):
        _fail("Usage: proton-sync-events auth status -j")
    mode = os.environ.get("FAKE_PROBE_AUTH", "signed-in")
    if mode == "old":
        _fail("Unknown command: auth status")
    if mode == "no-session":
        print(json.dumps({"signedIn": False, "reason": "no-session"}))
        return 3
    if mode == "rejected":
        print(json.dumps({"signedIn": False, "reason": "session-rejected"}))
        return 3
    if mode == "check-failed":
        print(json.dumps({"signedIn": None, "reason": "check-failed",
                          "error": "Unable to connect"}))
        return 4
    if mode.startswith("other:"):
        account = mode[len("other:"):]
    else:
        path = os.environ.get("FAKE_PROTON_STATE")
        state = remote_state.load(path) if path else {}
        account = (state or {}).get("account") or "tester@example.com"
    print(json.dumps({"signedIn": True, "primaryEmail": account,
                      "emails": [account]}))
    return 0


FAKE_VOLUME = "fakevol"


def _volume_snapshot(state):
    """{uid: item} of every node under /my-files, trashed ones included."""
    by_path = {p: n for p, n in state["nodes"].items() if isinstance(n, dict)}
    out = {}
    for path, node in by_path.items():
        if not path.startswith("/my-files/") or not node.get("uid"):
            continue
        parent_path, name = path.rsplit("/", 1)
        parent = by_path.get(parent_path) or {}
        item = {"uid": node["uid"], "path": path, "name": name,
                "parentUid": parent.get("uid"), "type": node.get("type"),
                "trashed": bool(node.get("trashed")),
                "revisions": node.get("revisions") or 1}
        if node.get("type") == "file":
            data = base64.b64decode(node.get("content_b64") or "")
            item["sha1"] = hashlib.sha1(data).hexdigest()
            item["size"] = len(data)
            item["modificationTime"] = remote_state.claimed_modification_time(
                node.get("mtime"))
            item["revisionUid"] = "%s-r%d" % (node["uid"], item["revisions"])
        out[node["uid"]] = item
    return out


def _probe_node(item):
    keys = ("uid", "parentUid", "name", "type", "trashed", "size",
            "modificationTime", "revisionUid", "sha1")
    return {k: item[k] for k in keys if item.get(k) is not None}


def _stream(argv):
    if os.environ.get("FAKE_PROBE_NO_STREAM"):
        _fail("Command not found: events stream")
    rest = argv[2:]
    input_path = None
    tokens = iter(rest)
    for token in tokens:
        if token in ("-j", "--json"):
            continue
        if token == "--input":
            input_path = next(tokens, None)
            continue
        _fail("Unknown option '%s'" % token)
    if not input_path:
        _fail("--input <file.json> is required")
    with open(input_path, "r", encoding="utf-8") as handle:
        request = json.load(handle)
    data_dir = os.environ.get("PROTON_SYNC_EVENTS_DIR")
    if not data_dir:
        _fail("fake: PROTON_SYNC_EVENTS_DIR is unset")
    os.makedirs(os.path.join(data_dir, "stream"), exist_ok=True)
    run_number = _count_run(data_dir)
    log = os.environ.get("FAKE_PROBE_LOG")
    if log:
        with open(log, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"args": argv, "data_dir": data_dir,
                                     "run": run_number,
                                     "request": request}) + "\n")
    fault = _fault_for(run_number, True)
    if fault == "fail":
        _fail("Error: the Proton service did not answer")
    if fault == "nosession":
        _fail("Error: not signed in. Run 'auth login' first.")
    if fault == "hang":
        time.sleep(600)
    _apply_script(run_number, True)
    state = remote_state.load(os.environ.get("FAKE_PROTON_STATE"))
    remote_state.assign_uids(state)
    now = _volume_snapshot(state)

    def save_snapshot():
        counter = os.path.join(data_dir, "stream", "next")
        try:
            with open(counter, "r", encoding="utf-8") as handle:
                number = int(handle.read().strip() or 0) + 1
        except (OSError, ValueError):
            number = 1
        with open(counter, "w", encoding="utf-8") as handle:
            handle.write(str(number))
        mark = "fk-%d" % number
        with open(os.path.join(data_dir, "stream", mark + ".json"), "w",
                  encoding="utf-8") as handle:
            json.dump(now, handle)
        return mark

    relevant = set(request.get("known") or [])
    roots = []
    for root in request.get("roots") or []:
        folder = remote_state.normalize(root.get("path"))
        uid, problem = _place(state, folder, root.get("uid"))
        if problem:
            entry = {"path": root.get("path")}
            entry.update(problem)
            roots.append(entry)
            continue
        roots.append({"path": root.get("path"), "uid": uid,
                      "scopeId": FAKE_VOLUME})
        relevant.add(uid)
    scopes = []
    bookmarks = request.get("bookmarks") or {}
    for scope_id, mark in bookmarks.items():
        scope = {"scopeId": scope_id, "from": mark, "last": mark,
                 "started": False, "eventsRead": 0, "ignored": 0,
                 "events": []}
        old_path = os.path.join(data_dir, "stream", str(mark) + ".json")
        if scope_id != FAKE_VOLUME:
            scope["error"] = "Volume not found"
            scopes.append(scope)
            continue
        try:
            with open(old_path, "r", encoding="utf-8") as handle:
                old = json.load(handle)
        except (OSError, ValueError):
            old = None
        last = save_snapshot()
        if old is None or os.environ.get("FAKE_PROBE_STREAM_REFRESH"):
            scope["events"].append({"eventId": last, "type": "tree_refresh"})
            scope["eventsRead"] = 1
            scope["last"] = last
            scopes.append(scope)
            continue
        events = []
        created = sorted((u for u in now if u not in old),
                         key=lambda u: now[u]["path"].count("/"))
        for u in created:
            events.append(("node_created", now[u]))
        for u in sorted(now, key=lambda u: now[u]["path"].count("/")):
            if u in old and any(now[u].get(k) != old[u].get(k) for k in (
                    "path", "trashed", "sha1", "size", "revisions")):
                events.append(("node_updated", now[u]))
        for u in old:
            if u not in now:
                events.append(("node_deleted", old[u]))
        for number, (kind, item) in enumerate(events, 1):
            scope["eventsRead"] += 1
            event = {"eventId": "%s.%d" % (last, number), "type": kind,
                     "nodeUid": item["uid"]}
            if item.get("parentUid"):
                event["parentNodeUid"] = item["parentUid"]
            event["isTrashed"] = item.get("trashed", False)
            if kind == "node_deleted":
                if item["uid"] in relevant:
                    scope["events"].append(event)
                else:
                    scope["ignored"] += 1
                continue
            if item["uid"] in relevant or item.get("parentUid") in relevant:
                event["node"] = _probe_node(item)
                scope["events"].append(event)
                if item.get("type") == "folder" and not item.get("trashed"):
                    relevant.add(item["uid"])
            else:
                scope["ignored"] += 1
        scope["last"] = last
        scopes.append(scope)
    if any("uid" in r for r in roots) and FAKE_VOLUME not in bookmarks:
        scopes.append({"scopeId": FAKE_VOLUME, "from": None,
                       "last": save_snapshot(), "started": True,
                       "eventsRead": 0, "ignored": 0, "events": []})
    print(json.dumps({"roots": roots, "scopes": scopes}))
    return 0


def main(argv):
    if argv[:2] == ["auth", "status"]:
        return _auth_status(argv)
    if argv[:2] == ["events", "stream"]:
        return _stream(argv)
    if argv[:2] != ["events", "changes"]:
        _fail("Unknown command: %s" % " ".join(argv[:2]))
    rest = argv[2:]
    flags = {}
    paths = []
    checks = []
    after_dashes = False
    tokens = iter(rest)
    for token in tokens:
        if after_dashes or not token.startswith("-") or token == "-":
            paths.append(token)
        elif token == "--check-only" and not os.environ.get("FAKE_PROBE_NO_CHECK"):
            value = next(tokens, None)
            if value is None:
                _fail("Option '--check-only <value>' argument missing")
            checks.append(value)
        elif token == "--":
            after_dashes = True
        elif token in ("-h", "--help"):
            print(HELP)
            return 0
        elif token in KNOWN_OPTIONS and not (
                KNOWN_OPTIONS[token] == "shared"
                and os.environ.get("FAKE_PROBE_NO_SHARED")):
            flags[KNOWN_OPTIONS[token]] = True
        elif token.startswith("--"):
            _fail("Unknown option '%s'. To specify a positional argument "
                  "starting with a '-', place it at the end of the command "
                  "after '--'" % token)
        else:
            _fail(_unknown_option_text(token))
    if (not paths and not checks) or (
            len(paths) > 1 and os.environ.get("FAKE_PROBE_NO_SHARED")):
        _fail("Expected 1 arguments, got %d" % len(paths))
    shared = flags.get("shared") or len(paths) > 1 or bool(checks)
    folder = remote_state.normalize((paths or checks)[0])
    data_dir = os.environ.get("PROTON_SYNC_EVENTS_DIR")
    if not data_dir:
        _fail("fake: PROTON_SYNC_EVENTS_DIR is unset")
    os.makedirs(data_dir, exist_ok=True)
    run_number = _count_run(data_dir)
    log = os.environ.get("FAKE_PROBE_LOG")
    if log:
        with open(log, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"args": argv, "data_dir": data_dir,
                                     "run": run_number}) + "\n")
    ack = _ack_run(argv)
    fault = _fault_for(run_number, ack)
    if fault == "fail":
        _fail("Error: the Proton service did not answer")
    if fault == "nosession":
        _fail("Error: not signed in. Run 'auth login' first.")
    if fault == "hang":
        time.sleep(600)
    if fault == "killparent":
        os.kill(os.getppid(), signal.SIGKILL)
        time.sleep(5)
        return 1
    _apply_script(run_number, ack)

    drive = os.environ.get("FAKE_PROTON_STATE")
    state = remote_state.load(drive)
    remote_state.assign_uids(state)
    if shared:
        return _shared(flags, [remote_state.normalize(p) for p in paths],
                       state, data_dir, fault,
                       [remote_state.normalize(p) for p in checks])
    node = state["nodes"].get(folder)
    state_path = os.path.join(data_dir, "changes-state.json")
    if not isinstance(node, dict) or node.get("type") != "folder":
        _fail("Error: %s was not found" % folder)
    notes = []
    changes = []
    initialized = False
    saved = None
    try:
        with open(state_path, "r", encoding="utf-8") as handle:
            saved = json.load(handle)
    except (OSError, ValueError):
        saved = None
    if node.get("trashed"):
        if saved is not None and saved.get("folderPath") == folder:
            os.remove(state_path)
            notes.append("The watched folder %s was trashed or deleted. State "
                         "reset; next run starts over." % folder)
            return _print(flags, folder, False, 0, [], notes, False, fault)
        _fail("Error: %s is in the trash" % folder)
    cur = _snapshot(state, folder)
    events_read = 0
    advanced = False
    if saved is None or saved.get("folderPath") != folder:
        if saved is not None:
            notes.append("The watched folder changed (was %s)." % saved["folderPath"])
        initialized = True
        notes.append("Starting point set: %d item(s) known in %s."
                     % (len(cur), folder))
        _save(state_path, folder, cur)
        advanced = True
    else:
        changes = _diff(saved["entries"], cur, state, folder)
        events_read = len(changes)
        if not flags.get("keep"):
            _save(state_path, folder, cur)
            advanced = True
    return _print(flags, folder, initialized, events_read, changes, notes,
                  advanced, fault)


def _shared_file(data_dir, kind, folder):
    """Named like the real probe's records: <volume>-<path>.json, hashes (the
    fake Drive has one volume)."""
    name = "0" * 16 + "-" + hashlib.sha1(folder.encode("utf-8")).hexdigest() + ".json"
    return os.path.join(data_dir, "shared", kind, name)


def _legacy(data_dir, folder):
    """(file, saved state) of a single-folder state left to take over."""
    base = os.path.join(data_dir, "shared", "legacy")
    for name in sorted(os.listdir(base)) if os.path.isdir(base) else ():
        path = os.path.join(base, name)
        try:
            with open(path, "r", encoding="utf-8") as handle:
                saved = json.load(handle)
        except (OSError, ValueError):
            continue
        if isinstance(saved, dict) and saved.get("folderPath") == folder:
            return path, saved
    return None, None


def _place(state, folder, known_uid):
    """(uid, None) for the folder watched under ``folder``, or (None, error
    entry fields) when it is not in place; same rules as the real probe."""
    problem = None
    if known_uid:
        for path, node in state["nodes"].items():
            if node.get("uid") == known_uid and node.get("type") == "folder":
                if node.get("trashed"):
                    problem = {"error": "%s is in the trash (itself or a parent "
                               "folder)" % folder, "missing": "trashed",
                               "uid": known_uid}
                elif path != folder:
                    problem = {"error": "%s was moved to %s" % (folder, path),
                               "missing": "moved", "uid": known_uid}
                    if path.startswith("/my-files/"):
                        problem["nowAt"] = path
                    else:
                        problem["error"] = "%s was moved out of My files" % folder
                else:
                    return known_uid, None
                break
    node = state["nodes"].get(folder)
    if isinstance(node, dict) and node.get("type") == "folder" \
            and not node.get("trashed"):
        return node.get("uid"), None
    if problem:
        return None, problem
    if isinstance(node, dict) and node.get("type") == "folder":
        return None, {"error": "%s is in the trash (itself or a parent folder)"
                      % folder, "missing": "trashed"}
    return None, {"error": "Node not found: %s" % folder.rsplit("/", 1)[-1],
                  "missing": "gone"}


def _shared(flags, folders, state, data_dir, fault, checks=()):
    keep = flags.get("keep")
    turns = 1
    out = []
    for folder in dict.fromkeys(folders):
        record_path = _shared_file(data_dir, "folders", folder)
        os.makedirs(os.path.dirname(record_path), exist_ok=True)
        entry = {"folder": folder, "initialized": False, "pending": False,
                 "eventsRead": 0, "changes": [], "notes": [],
                 "bookmarkAdvanced": False, "caughtUp": False,
                 "checkOnly": False, "replaced": False}
        saved = None
        try:
            with open(record_path, "r", encoding="utf-8") as handle:
                saved = json.load(handle)
        except (OSError, ValueError):
            saved = None
        known = (saved or {}).get("folderUid")
        known = known if isinstance(known, str) and known.startswith("uid-") else None
        uid, problem = _place(state, folder, known)
        if problem:
            entry.update(problem)
            if problem["missing"] == "gone" and os.path.exists(record_path):
                os.remove(record_path)
            out.append(entry)
            continue
        if known and uid != known:
            entry["notes"].append(
                "The watched folder changed (another folder is now at %s)."
                % folder)
            os.remove(record_path)
            saved = None
        cur = _snapshot(state, folder)
        legacy_path = None
        if saved is None:
            legacy_path, saved = _legacy(data_dir, folder)
            if saved is not None:
                entry["notes"].append("Taken over from a single-folder state.")
                entry["caughtUp"] = True
        if saved is None:
            if turns <= 0:
                entry["pending"] = True
                entry["notes"].append(
                    "Waits for its turn: one new folder is listed in full per run.")
                out.append(entry)
                continue
            turns -= 1
            entry["initialized"] = True
            entry["notes"].append("Starting point set: %d item(s) known in %s."
                                  % (len(cur), folder))
            _save(record_path, folder, cur, uid)
            entry["bookmarkAdvanced"] = True
            out.append(entry)
            continue
        entry["changes"] = _diff(saved["entries"], cur, state, folder)
        entry["eventsRead"] = len(entry["changes"])
        if not keep:
            _save(record_path, folder, cur, uid)
            entry["bookmarkAdvanced"] = True
            if legacy_path:
                os.remove(legacy_path)
        out.append(entry)
    checked_path = os.path.join(data_dir, "shared", "checked.json")
    try:
        with open(checked_path, "r", encoding="utf-8") as handle:
            checked = json.load(handle)
    except (OSError, ValueError):
        checked = {}
    for folder in dict.fromkeys(checks):
        if folder in folders:
            continue
        key = hashlib.sha1(folder.encode("utf-8")).hexdigest()
        known = (checked.get(key) or {}).get("uid")
        entry = {"folder": folder, "initialized": False, "pending": False,
                 "eventsRead": 0, "changes": [], "notes": [],
                 "bookmarkAdvanced": False, "caughtUp": False,
                 "checkOnly": True, "replaced": False}
        uid, problem = _place(state, folder, known)
        if problem:
            entry.update(problem)
            if problem["missing"] == "gone":
                checked.pop(key, None)
        else:
            entry["replaced"] = bool(known) and uid != known
            checked[key] = {"uid": uid, "seen": time.time()}
        out.append(entry)
    if checks:
        os.makedirs(os.path.dirname(checked_path), exist_ok=True)
        with open(checked_path, "w", encoding="utf-8") as handle:
            json.dump(checked, handle)
    if fault == "badjson":
        print("this is not json {")
        return 0
    if fault == "escape":
        for entry in out:
            entry["changes"] = [{"action": "created", "type": "file",
                                 "path": "../outside.txt", "size": 1,
                                 "sha1": "0" * 40}]
    if os.environ.get("FAKE_PROBE_NOTE"):
        for entry in out:
            entry["notes"].append(os.environ["FAKE_PROBE_NOTE"])
    print(json.dumps({"shared": True, "folders": out, "forgotten": []}))
    return 0


def _save(path, folder, entries, uid=None):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump({"folderPath": folder, "folderUid": uid or ("fake-uid:" + folder),
                   "entries": entries}, handle)
    os.replace(tmp, path)


def _print(flags, folder, initialized, events_read, changes, notes, advanced,
           fault):
    if fault == "badjson":
        print("this is not json {")
        return 0
    if fault == "escape" and changes:
        changes[0]["path"] = "../outside.txt"
    elif fault == "escape":
        changes = [{"action": "created", "type": "file",
                    "path": "../outside.txt", "size": 1, "sha1": "0" * 40}]
    if os.environ.get("FAKE_PROBE_NOTE"):
        notes = list(notes) + [os.environ["FAKE_PROBE_NOTE"]]
    out = {"folder": folder, "initialized": initialized,
           "eventsRead": events_read, "changes": changes, "notes": notes,
           "bookmarkAdvanced": advanced}
    if flags.get("events"):
        out["events"] = []
    if flags.get("json"):
        print(json.dumps(out))
    else:
        for change in changes:
            print("%s %s" % (change["action"], change["path"]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
