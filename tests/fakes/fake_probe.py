#!/usr/bin/env python3
"""Fake `proton-sync-events`: the same command line and output as the probe in
experimental/events-probe, driven by the fake Drive of FAKE_PROTON_STATE.

    fake_probe.py events stream -j --input <file.json>
    fake_probe.py auth status -j
    fake_probe.py --version

Like the real probe, it has no other command any more (the per-folder map of
`events changes` is gone: the engine follows the event stream itself).

`events stream` (stream only mode) answers like the real probe: it keeps no
state of its own for the caller, the bookmarks come from the input file. The
fake Drive has no event log, so a bookmark names a snapshot of "My files"
(uid → path, parent, name, type, trashed, content) saved in
$PROTON_SYNC_EVENTS_DIR/stream/<bookmark>.json; the events since a bookmark
are the differences between that snapshot and the Drive now, by uid: created
(parents first), updated (moved, renamed, trashed, another content or another
version) and deleted. The volume of the fake Drive is "fakevol". A bookmark
whose snapshot is missing answers a tree_refresh, like Proton asking to read
everything again; so does FAKE_PROBE_STREAM_REFRESH. Same relevance rule as
the real one: only events about a known item, or under one, or under a root,
are reported (with the item decrypted); the others are counted. Each root is
found again by the uid it had and its place checked: not found answers
"error" with "missing": "gone"; in the trash, "trashed"; elsewhere, "moved"
with "nowAt" (its path now, under /my-files). A folder now at the path
(another one) is taken instead.

`auth status -j` answers like the real probe: exit 0 and
{"signedIn": true, "primaryEmail": ..., "emails": [...]} for the account of the
fake Drive (the one the fake CLI shows), exit 3 when not signed in, exit 4 when
Proton cannot be reached. It writes nothing and does not count as a run.

Test controls, all in the environment:
  FAKE_PROBE_AUTH     answer of `auth status`: signed-in (default), no-session,
                      rejected, check-failed, old (no such command, like a probe
                      older than `auth status`), or other:<address> (signed in
                      to another account)
  FAKE_PROBE_LOG      file; one JSON line per run with the arguments, the data
                      dir, the run number and the request
  FAKE_PROBE_FAULT    "<fault>[:<run number>]" with fault one of fail,
                      nosession, hang; without a number, every run
  FAKE_PROBE_NO_STREAM  set: behave like a probe older than `events stream`
  FAKE_PROBE_VERSION  the version `--version` gives (default: 0.7.0-alpha,
                      the one the application expects)
  FAKE_PROBE_STREAM_REFRESH  set: every stream read answers a tree_refresh
  FAKE_PROBE_SCRIPT   JSON file {"<run number>": [{"op": "write", "path":
                      "/my-files/x", "text": "..."}, {"op": "trash", "path":
                      ...}, {"op": "move", "from": ..., "to": ...}]} applied to
                      the fake Drive just before that run
"""

__version__ = "2.2.0"

import base64
import hashlib
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import remote_state  # noqa: E402


def _fail(message, code=1):
    print(message, file=sys.stderr)
    sys.exit(code)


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
        deleted = [("node_deleted", old[u]) for u in old if u not in now]
        if os.environ.get("FAKE_PROBE_REMOVED_FIRST"):
            # The old node leaves before the new one is reported: the order
            # the alerts found in production on replaced files imply.
            events = deleted + events
        else:
            events += deleted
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


def main(argv):
    if argv[:1] == ["--version"]:
        print("Proton Drive CLI external-drive-proton_drive_cli_sync@"
              + os.environ.get("FAKE_PROBE_VERSION", "0.7.0-alpha"))
        print("Proton Drive SDK js@cli-v0.9.0")
        return 0
    if argv[:2] == ["auth", "status"]:
        return _auth_status(argv)
    if argv[:2] == ["events", "stream"]:
        return _stream(argv)
    _fail("Command not found: %s" % " ".join(argv[:2]))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
