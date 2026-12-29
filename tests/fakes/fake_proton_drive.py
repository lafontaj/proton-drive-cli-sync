#!/usr/bin/env python3
"""Fake `proton-drive` binary. Reads and writes the JSON state in FAKE_PROTON_STATE.

The engine launches this file as a subprocess (`PROTON_DRIVE_CLI`). It is not
imported by the engine. See `docs/dev/TESTING.md`.
"""

import json
import os
import sys
import time

import remote_state


def _locked_update(path, mutate):
    """Apply `mutate(state)` while holding an exclusive lock, then save."""
    import fcntl
    lock_path = path + ".lock"
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(lock_path, "a+", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            state = remote_state.load(path)
            result = mutate(state)
            remote_state.save(path, state)
            return result
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _fail(message, code=1):
    print(message, file=sys.stderr)
    return code


def _split_options(args):
    """Return (options, positionals, unknown) like the real CLI.

    Everything after `--` is positional. Before it, a token that starts with
    `-` is an option; the real CLI rejects one it does not know with
    "Unknown option", which is what a file named `-1_-7.xwmc` used to hit.
    """
    options, positionals = [], []
    i = 0
    while i < len(args):
        token = args[i]
        if token == "--":
            positionals.extend(args[i + 1:])
            return options, positionals, None
        if token in ("-f", "-d") and i + 1 < len(args):
            options.extend(args[i:i + 2])
            i += 2
            continue
        if token in ("--skip-thumbnails", "-t", "-j"):
            options.append(token)
            i += 1
            continue
        if token.startswith("-") and token != "-":
            return options, positionals, token
        positionals.append(token)
        i += 1
    return options, positionals, None


def _unknown_option_text(token):
    return ("Unknown option '%s'. To specify a positional argument starting "
            "with a '-', place it at the end of the command after '--'"
            % token.lstrip("-")[:1])


def _unknown_option(token):
    return _fail(_unknown_option_text(token), 1)


def _parse_upload(args):
    """Return (names, remote_parent, unknown) from `upload` arguments after the verb."""
    _options, names, unknown = _split_options(args)
    if unknown:
        return None, None, unknown
    if len(names) < 2:
        return None, None, None
    return names[:-1], names[-1], None


def _take_wide_upload_faults(state, remote_parent):
    """Faults that apply to the whole upload, not one file name.

    A match that is a filename stays for the per-file pass. No match, or a
    match equal to the remote parent, is command-wide.
    """
    fired = []
    kept = []
    for fault in state.get("faults", []):
        match = fault.get("match")
        wide = fault.get("cmd") == "upload" and (not match or match == remote_parent)
        if not wide:
            kept.append(fault)
            continue
        times = fault.get("times")
        if times is not None and times <= 0:
            kept.append(fault)
            continue
        fired.append(fault)
        if times is None:
            kept.append(fault)
        else:
            updated = dict(fault)
            updated["times"] = times - 1
            if updated["times"] > 0:
                kept.append(updated)
    state["faults"] = kept
    return fired


def _hang(fault):
    """Sleep outside the state lock. See main()."""
    try:
        seconds = int(fault.get("seconds") or 3600)
    except (TypeError, ValueError):
        seconds = 3600
    return ("hang", seconds)


def _upload(state, args):
    names, remote_parent, unknown = _parse_upload(args)
    if unknown:
        return _unknown_option(unknown)
    options, _rest, _u = _split_options(args)
    file_strategy = None
    for k in range(0, len(options)):
        if options[k] in ("-f", "-d") and k + 1 < len(options):
            error = _check_strategy("upload", options[k], options[k + 1])
            if error:
                return _fail(error, 1)
            if options[k] == "-f":
                file_strategy = options[k + 1]
    if not names or not remote_parent:
        return _fail("fake: unsupported command", 2)
    remote_parent = remote_state.normalize(remote_parent)
    state.setdefault("upload_cwds", []).append({
        "argv": ["filesystem", "upload", *list(args)],
        "cwd": os.getcwd(),
    })
    parent = state["nodes"].get(remote_parent)
    if (
        not isinstance(parent, dict)
        or parent.get("type") != "folder"
        or parent.get("trashed")
    ):
        return _fail("not found", 1)
    for fault in _take_wide_upload_faults(state, remote_parent):
        mode = fault.get("mode") or "fail"
        if mode == "hang":
            return _hang(fault)
        if mode == "perm":
            return _fail(fault.get("stderr") or "permission denied", 1)
        if mode == "stderr_text":
            return _fail(fault.get("stderr") or "upload failed", 1)
        # fail / partial with no file name: every name in the batch fails.
        for escaped in names:
            name = os.path.basename(remote_state.unescape_glob(escaped))
            detail = fault.get("stderr") or "upload failed"
            print("- {name}: {detail}".format(name=name, detail=detail))
        print("{n} item(s) failed to upload".format(n=len(names)), file=sys.stderr)
        return 1
    # Like the real CLI (cli/src/commands/fileSystem/transferQueue.ts): every
    # local path is checked with lstat while the queue is built, BEFORE any
    # transfer. Anything that is neither a regular file nor a directory -- a
    # symbolic link included, it is never followed -- stops the whole command.
    import stat as _stat
    for escaped in names:
        local = os.path.abspath(remote_state.unescape_glob(escaped))
        try:
            mode = os.lstat(local).st_mode
        except OSError:
            continue    # a missing path fails below, as before
        if not (_stat.S_ISREG(mode) or _stat.S_ISDIR(mode)):
            print("Transfer summary:\n  Uploaded: 0 items (0 B)")
            return _fail("Not a regular file or directory: " + local, 1)
    failed = []
    for escaped in names:
        name = remote_state.unescape_glob(escaped)
        stored = os.path.basename(name)
        file_faults = remote_state.consume_faults(state, "upload", name)
        # « saved_during » is not a failure: the file is sent as it was read,
        # and the person saves it again before the command returns.
        saved = [f for f in file_faults if f.get("mode") == "saved_during"]
        file_faults = [f for f in file_faults if f.get("mode") != "saved_during"]
        blocking = [f for f in file_faults if (f.get("mode") or "fail") != "hang"]
        hang = [f for f in file_faults if f.get("mode") == "hang"]
        if hang:
            return _hang(hang[0])
        if blocking:
            fault = blocking[0]
            mode = fault.get("mode") or "fail"
            if mode == "perm":
                return _fail(fault.get("stderr") or "permission denied", 1)
            detail = fault.get("stderr") or "upload failed"
            print("- {name}: {detail}".format(name=stored, detail=detail))
            failed.append(stored)
            continue
        try:
            with open(name, "rb") as handle:
                data = handle.read()
            # POSIX seconds, including the fraction. list -j emits ISO-8601.
            mtime = os.stat(name).st_mtime
        except OSError as exc:
            print("- {name}: {exc}".format(name=stored, exc=exc))
            failed.append(stored)
            continue
        for fault in saved:
            with open(name, "wb") as handle:
                handle.write((fault.get("data") or "").encode("utf-8"))
        # « replace » trashes the existing file and creates a new node, under
        # a new uid, like the real CLI (seen in production: the probe then
        # reports the old node gone). « create-new-revision » keeps the node.
        remote_state.store_file(
            state, remote_parent.rstrip("/") + "/" + stored, data, mtime,
            new_node=(file_strategy == "replace"))
    if failed:
        print(
            "{n} item(s) failed to upload".format(n=len(failed)),
            file=sys.stderr,
        )
        return 1
    return 0


def _list(state, path, as_json):
    path = remote_state.normalize(path)
    if path == "/" and not as_json:
        if remote_state.consume_faults(state, "auth", "/"):
            return _fail("auth failed", 1)
        print("ok")
        return 0
    fired = remote_state.consume_faults(state, "list", path)
    if fired:
        return _fail(fired[0].get("stderr") or "not found", 1)
    if path != "/":
        node = state["nodes"].get(path)
        if not isinstance(node, dict) or node.get("trashed"):
            return _fail("not found", 1)
    if not as_json:
        print("ok")
        return 0
    account = state.get("account") or "tester@example.com"
    items = [
        remote_state.list_item(name, node, account)
        for name, node in remote_state.direct_children(state, path)
    ]
    # Every item carries the id of the folder it is in, as the real CLI's.
    folder = state["nodes"].get(path) if path != "/" else None
    folder_uid = folder.get("uid") if isinstance(folder, dict) else None
    if folder_uid:
        for item in items:
            if isinstance(item, dict):
                item["parentUid"] = folder_uid
    print(json.dumps(items))
    return 0


def _info(state, path):
    path = remote_state.normalize(path)
    fired = remote_state.consume_faults(state, "info", path)
    if fired:
        return _fail(fired[0].get("stderr") or "not found", 1)
    node = state["nodes"].get(path)
    if not isinstance(node, dict) or node.get("trashed"):
        return _fail("not found", 1)
    print(json.dumps(remote_state.list_item(os.path.basename(path), node, state.get("account"))))
    return 0


def _create_folder(state, parent, name, as_json=False):
    parent = remote_state.normalize(parent)
    name = remote_state.unescape_glob(name)
    if parent != "/" and parent not in state["nodes"]:
        return _fail("not found", 1)
    path = (parent.rstrip("/") + "/" + name) if parent != "/" else "/" + name
    fired = remote_state.consume_faults(state, "create-folder", path)
    if fired:
        return _fail(fired[0].get("stderr") or "permission denied", 1)
    if path in state["nodes"] and not state["nodes"][path].get("trashed"):
        return _fail("already exists", 1)
    state["nodes"][path] = {"type": "folder"}
    if as_json:
        # As the real CLI with -j: the created folder, with its id.
        remote_state.assign_uids(state)
        above = state["nodes"].get(parent) if parent != "/" else None
        print(json.dumps({
            "uid": state["nodes"][path].get("uid"),
            "parentUid": above.get("uid") if isinstance(above, dict) else None,
            "name": name, "type": "folder"}))
    return 0


# Strategies the real CLI (0.9.0) accepts, per subcommand and option. Read from
# `filesystem <verb> --help`; tests/test_real_cli_contract.py compares them
# with the installed CLI. The CLI also accepts unique abbreviations.
_STRATEGIES = {
    ("upload", "-f"): ("create-new-revision", "rename", "replace", "skip"),
    ("upload", "-d"): ("merge", "rename", "replace", "skip"),
    ("download", "-f"): ("rename", "remove", "skip"),
    ("download", "-d"): ("merge", "rename", "remove", "skip"),
}
_LONG_OPTIONS = {
    "--file-conflict-strategy": "-f",
    "--folder-conflict-strategy": "-d",
}


def _check_strategy(verb, flag, value):
    """Return an error message when the real CLI would reject ``value``."""
    flag = _LONG_OPTIONS.get(flag, flag)
    allowed = _STRATEGIES[(verb, flag)]
    if value in allowed:
        return None
    matches = [name for name in allowed if name.startswith(value)]
    if value and len(matches) == 1:
        return None
    return ('Invalid conflict strategy "%s". Expected one of: %s '
            "(unique abbreviations are allowed)." % (value, ", ".join(allowed)))


def _canonical(verb, flag, value):
    flag = _LONG_OPTIONS.get(flag, flag)
    allowed = _STRATEGIES[(verb, flag)]
    if value in allowed:
        return value
    return [name for name in allowed if name.startswith(value)][0]


_DOC_TYPES = ("document", "spreadsheet", "proton-doc")


def _parse_download(args):
    """Return (remote_paths, local_folder, file_strategy, error) or None.

    Matches `filesystem download [-f STRATEGY] [-d STRATEGY] <remote...>
    <localFolder>` as the real CLI 0.9.0 does: `-f` takes rename, remove or
    skip, `-d` takes merge, rename, remove or skip, anything else is
    rejected. There is no `-c` on this command. `-d` is accepted and ignored
    for a file download.
    """
    file_strategy = None
    paths = []
    i = 0
    while i < len(args):
        token = args[i]
        if token in ("-f", "-d", *_LONG_OPTIONS):
            if i + 1 >= len(args):
                return None
            error = _check_strategy("download", token, args[i + 1])
            if error:
                return None, None, None, error
            if _LONG_OPTIONS.get(token, token) == "-f":
                file_strategy = _canonical("download", token, args[i + 1])
            i += 2
            continue
        if token.startswith("-") and token != "-":
            return None, None, None, _unknown_option_text(token)
        paths.append(token)
        i += 1
    if len(paths) < 2:
        return None
    return paths[:-1], paths[-1], file_strategy, None


def _keep_both_name(directory, name):
    stem, ext = os.path.splitext(name)
    for number in range(1, 1001):
        candidate = "{stem} ({n}){ext}".format(stem=stem, n=number, ext=ext)
        if not os.path.lexists(os.path.join(directory, candidate)):
            return candidate
    return None


def _write_bytes(directory, name, data):
    final = os.path.join(directory, name)
    temporary = final + ".partial"
    try:
        with open(temporary, "wb") as handle:
            handle.write(data)
        os.replace(temporary, final)
    except OSError as exc:
        try:
            os.remove(temporary)
        except OSError:
            pass
        return exc
    return None


def _download(state, args):
    """Write each remote file into the destination directory.

    The CLI copies into a folder (the basename is the remote name), not onto
    an exact local path. An existing file needs a strategy; otherwise the
    local bytes stay and the command fails. Proton Docs and Sheets are
    skipped and not written.
    """
    parsed = _parse_download(args)
    if parsed is None:
        return _fail("fake: unsupported command", 2)
    remotes, local_folder, file_strategy, error = parsed
    if error:
        return _fail(error, 1)
    strategy = file_strategy
    if not os.path.isdir(local_folder):
        return _fail("not a directory", 1)
    for remote in remotes:
        remote = remote_state.normalize(remote_state.unescape_glob(remote))
        faults = remote_state.consume_faults(state, "download", remote)
        if faults:
            fault = faults[0]
            mode = fault.get("mode") or "fail"
            if mode == "hang":
                return _hang(fault)
            if mode == "perm":
                return _fail(fault.get("stderr") or "permission denied", 1)
            return _fail(fault.get("stderr") or "download failed", 1)
        node = state["nodes"].get(remote)
        if not isinstance(node, dict) or node.get("trashed"):
            return _fail("not found", 1)
        kind = node.get("type")
        if kind in _DOC_TYPES:
            print("skipped: {p}".format(p=remote))
            continue
        if kind != "file":
            return _fail("not a file", 1)
        data = remote_state.file_bytes(state, remote)
        if data is None:
            return _fail("not found", 1)
        name = os.path.basename(remote)
        destination = os.path.join(local_folder, name)
        if os.path.lexists(destination):
            if strategy is None:
                return _fail("conflict strategy required", 1)
            if strategy == "skip":
                continue
            if strategy == "rename":
                name = _keep_both_name(local_folder, name)
                if not name:
                    return _fail("download failed", 1)
        error = _write_bytes(local_folder, name, data)
        if error is not None:
            return _fail(str(error), 1)
    return 0


def _strict_positionals(args):
    """(positionals, unknown option) for a verb that takes no options.

    The real CLI (0.9.0) lists none for `rename` and `move`; only what comes
    after `--` may start with `-`."""
    positionals = []
    for i, token in enumerate(args):
        if token == "--":
            return positionals + list(args[i + 1:]), None
        if token.startswith("-") and token != "-":
            return None, token
        positionals.append(token)
    return positionals, None


def _rename(state, args):
    positionals, unknown = _strict_positionals(args)
    if unknown:
        return _unknown_option(unknown)
    if len(positionals) != 2:
        return _fail("fake: unsupported command", 2)
    path = remote_state.normalize(positionals[0])
    new_name = positionals[1]
    fired = remote_state.consume_faults(state, "rename", path)
    if fired:
        return _fail(fired[0].get("stderr") or "rename failed", 1)
    if path == "/" or remote_state.live_node(state, path) is None:
        return _fail("Node not found: %s" % os.path.basename(path), 1)
    parent = os.path.dirname(path)
    target = (parent.rstrip("/") + "/" + new_name) if parent != "/" else "/" + new_name
    if remote_state.live_node(state, target) is not None:
        return _fail("A file or folder with that name already exists", 1)
    remote_state.relocate(state, path, target)
    print(json.dumps({"name": new_name}))
    return 0


def _move(state, args):
    """`move <source>... <targetParent>`: the target comes last.

    An item whose name is already in the target is not moved. The real CLI
    prints a line with a cross mark for it and still exits 0."""
    positionals, unknown = _strict_positionals(args)
    if unknown:
        return _unknown_option(unknown)
    if len(positionals) < 2:
        return _fail("fake: unsupported command", 2)
    sources = [remote_state.normalize(p) for p in positionals[:-1]]
    target = remote_state.normalize(positionals[-1])
    fired = remote_state.consume_faults(state, "move", sources[0])
    if fired:
        return _fail(fired[0].get("stderr") or "move failed", 1)
    folder = remote_state.live_node(state, target)
    if target != "/" and (folder is None or folder.get("type") != "folder"):
        return _fail("Node not found: %s" % os.path.basename(target), 1)
    for source in sources:
        if source == "/" or remote_state.live_node(state, source) is None:
            return _fail("Node not found: %s" % os.path.basename(source), 1)
    for source in sources:
        name = os.path.basename(source)
        destination = (target.rstrip("/") + "/" + name) if target != "/" else "/" + name
        if remote_state.live_node(state, destination) is not None:
            print("\u274c %s: An item with that name already exists in "
                  "destination folder" % name)
            continue
        remote_state.relocate(state, source, destination)
        print("\u2705 %s" % name)
    return 0


def _trash(state, path):
    path = remote_state.normalize(path)
    if remote_state.consume_faults(state, "trash", path):
        return _fail("trash failed", 1)
    if not remote_state.trash_tree(state, path):
        return _fail("not found", 1)
    return 0


def dispatch(state, argv):
    remote_state.assign_uids(state)
    state.setdefault("calls", []).append(list(argv))
    if not argv:
        return _fail("fake: unsupported command", 2)
    if argv[0] == "--version":
        print(state.get("version_text") or "", end="")
        return 0
    if argv[0] != "filesystem" or len(argv) < 2:
        return _fail("fake: unsupported command", 2)
    verb = argv[1]
    rest = [a for a in argv[2:] if a != "-j"]
    as_json = "-j" in argv[2:]
    if verb == "list" and rest:
        return _list(state, rest[0], as_json)
    if verb == "info" and rest:
        return _info(state, rest[0])
    if verb == "create-folder":
        _options, positionals, unknown = _split_options(argv[2:])
        if unknown:
            return _unknown_option(unknown)
        if len(positionals) >= 2:
            return _create_folder(state, positionals[0], positionals[1],
                                  "-j" in _options)
    if verb == "upload":
        return _upload(state, argv[2:])
    if verb == "download":
        return _download(state, argv[2:])
    if verb == "trash" and rest:
        return _trash(state, rest[0])
    if verb == "rename":
        return _rename(state, argv[2:])
    if verb == "move":
        return _move(state, argv[2:])
    return _fail("fake: unsupported command", 2)


def main(argv):
    path = os.environ.get("FAKE_PROTON_STATE")
    if not path:
        print("fake: FAKE_PROTON_STATE is unset", file=sys.stderr)
        return 2
    result = _locked_update(path, lambda state: dispatch(state, argv))
    if isinstance(result, tuple) and result and result[0] == "hang":
        time.sleep(result[1])
        print("fake: hung", file=sys.stderr)
        return 1
    return result


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
