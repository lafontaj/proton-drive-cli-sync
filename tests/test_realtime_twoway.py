"""Real time for two-way mappings, on the side of the real-time programs: the
consumer runs the two-way engine for a folder the watchers named, polls
Proton at its own pace, and the watchers follow the two-way sources."""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import local_watcher  # noqa: E402
import mapping_keys  # noqa: E402
import nas_watcher  # noqa: E402
import realtime_consumer as rc  # noqa: E402


def _file(tmp_path, upload=(), twoway=()):
    doc = {"mappings": [{"type": "folder", "source": s, "dest_parent": "/my-files/U"}
                        for s in upload],
           "sync_mappings": [{"type": "folder", "source": s, "dest_parent": "/my-files/T",
                              "direction": "twoway", "source_kind": "local"}
                             for s in twoway]}
    path = tmp_path / "m.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path, doc


# ── The mappings followed ──────────────────────────────────────────────────

def test_the_watchers_and_the_consumer_follow_the_two_way_sources(tmp_path):
    path, doc = _file(tmp_path, upload=["/data/up"], twoway=["/data/two"])
    expected = ["/data/up", "/data/two"]
    assert [m["source"] for m in local_watcher.load_mappings(str(path))] == expected
    assert [m["source"] for m in nas_watcher._load_mappings_file(str(path))] == expected
    assert [m["source"] for m in rc.followed_mappings(doc)] == expected


def test_an_unknown_direction_is_not_followed(tmp_path):
    doc = {"mappings": [], "sync_mappings": [
        {"type": "folder", "source": "/x", "dest_parent": "/y", "direction": "down"}]}
    assert mapping_keys.realtime_mappings(doc) == []


def test_mapping_keys_goes_to_the_nas_with_the_watcher():
    import realtime_manager
    assert "mapping_keys.py" in realtime_manager._NAS_SCRIPT_FILES


# ── A folder the watchers named, in a two-way mapping ──────────────────────

def _case(tmp_path, want_delete=False):
    source = tmp_path / "Two"
    target = source / "sub"
    target.mkdir(parents=True)
    queue = tmp_path / "queue"
    queue.mkdir()
    marker = queue / "m1"
    marker.write_text(json.dumps({"path": str(target), "delete": want_delete}),
                      encoding="utf-8")
    state = rc.DebounceState()
    state.observe(str(target), str(marker), 0, want_delete=want_delete)
    mappings = [{"type": "folder", "source": str(source), "dest_parent": "/my-files/T",
                 "direction": "twoway"}]
    return source, target, marker, state, mappings


def test_a_two_way_folder_runs_the_two_way_engine_on_that_folder(tmp_path):
    source, target, marker, state, mappings = _case(tmp_path, want_delete=True)
    seen = []

    def runner(cmd):
        seen.append(cmd)
        return 0, "Done.\n"

    assert rc.process_ready(state, str(target), mappings, "m.json",
                            lambda _m: None, runner=runner, now=0) is True
    cmd = seen[0]
    assert "--subpath" not in cmd
    assert cmd[cmd.index("--only-source") + 1] == str(source)
    assert cmd[cmd.index("--twoway-local") + 1] == str(target)
    assert "--delete" in cmd
    assert not marker.exists()


def test_two_way_sync_paused_keeps_the_markers_and_says_why(tmp_path):
    _source, target, marker, state, mappings = _case(tmp_path)
    logs = []

    def runner(cmd):
        return 6, "  ⏸ Two-way sync paused for x: the events probe is not signed in.\n"

    assert rc.process_ready(state, str(target), mappings, "m.json",
                            logs.append, runner=runner, now=0) is False
    assert marker.is_file()
    assert state.failure_waiting(str(target), 1)
    assert any("not signed in" in line for line in logs)


def test_an_upload_folder_still_runs_the_subpath(tmp_path):
    source, target, _marker, state, mappings = _case(tmp_path)
    del mappings[0]["direction"]
    seen = []
    rc.process_ready(state, str(target), mappings, "m.json", lambda _m: None,
                     runner=lambda cmd: seen.append(cmd) or (0, ""), now=0)
    assert "--subpath" in seen[0] and "--twoway-local" not in seen[0]


# ── The poll ──────────────────────────────────────────────────────────────

class _Engine:
    """Answers the poll with the codes it is given, one per call."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.cmds = []

    def __call__(self, cmd):
        self.cmds.append(cmd)
        return self.answers.pop(0)


def _ticker(*answers, delete=False):
    engine = _Engine(*answers)
    return rc.TwowayTicker(delete_check=lambda: delete, runner=engine), engine


def test_a_calm_poll_leaves_no_trace(tmp_path):
    ticker, engine = _ticker((0, ""))
    logs = []
    assert ticker.maybe_run("m.json", 0, logs.append) == 0
    assert logs == []
    assert engine.cmds[0][-1] == "--twoway-poll"


def test_the_poll_has_its_own_fixed_pace():
    ticker, engine = _ticker((0, ""), (0, ""))
    ticker.maybe_run("m.json", 0, lambda _m: None)
    assert ticker.maybe_run("m.json", 29, lambda _m: None) is None
    assert ticker.maybe_run("m.json", 30, lambda _m: None) == 0
    assert len(engine.cmds) == 2


def test_the_poll_always_carries_deletions():
    """Each mapping's own box decides: the Schedule's box no longer does."""
    engine = _Engine((0, ""))
    ticker = rc.TwowayTicker(runner=engine)
    ticker.maybe_run("m.json", 0, lambda _m: None)
    assert "--delete" in engine.cmds[0]


def test_a_local_pass_carries_deletions_whatever_its_markers_say(tmp_path):
    """A marker left by an addition used to start a pass without deletions:
    in two-way, it noted the files just deleted here "to download again"."""
    source, target, _marker, state, mappings = _case(tmp_path, want_delete=False)
    mappings[0]["allow_delete"] = True
    seen, logs = [], []
    rc.process_ready(state, str(target), mappings, "m.json", logs.append,
                     runner=lambda cmd: seen.append(cmd) or (0, ""), now=0)
    assert "--delete" in seen[0]
    assert any("[with deletions]" in line for line in logs)


def test_the_journal_says_with_deletions_only_when_the_mapping_allows(tmp_path):
    _source, target, _marker, state, mappings = _case(tmp_path, want_delete=True)
    logs = []
    rc.process_ready(state, str(target), mappings, "m.json", logs.append,
                     runner=lambda cmd: (0, ""), now=0)
    assert not any("[with deletions]" in line for line in logs)


def test_failures_space_the_polls_like_the_sdk_and_are_said_once():
    pause = (6, "  ⏸ Two-way sync paused: the events probe is not signed in\n")
    ticker, _engine = _ticker(*([pause] * 8))
    logs = []
    now = 0
    waits = []
    for _ in range(8):
        assert ticker.maybe_run("m.json", now, logs.append) == 6
        waits.append(ticker.next_at - now)
        now = ticker.next_at
    assert waits == [30, 60, 90, 150, 240, 390, 390, 390]
    assert len(logs) == 1 and "not signed in" in logs[0]


def test_the_return_to_normal_is_said_once():
    pause = (6, "  ⏸ Two-way sync paused: the events probe did not answer\n")
    ticker, _engine = _ticker(pause, (0, ""), (0, ""))
    logs = []
    ticker.maybe_run("m.json", 0, logs.append)
    ticker.maybe_run("m.json", ticker.next_at, logs.append)
    ticker.maybe_run("m.json", ticker.next_at, logs.append)
    assert len(logs) == 2 and "resumed" in logs[1]
    assert ticker.failures == 0


def test_a_poll_that_finds_the_lock_taken_tries_again_quietly():
    ticker, _engine = _ticker((rc.POLL_LOCKED, ""), (0, ""))
    logs = []
    assert ticker.maybe_run("m.json", 0, logs.append) == rc.POLL_LOCKED
    assert ticker.next_at == 30 and ticker.failures == 0
    assert logs == []


def test_a_poll_that_crashes_is_said_once_and_spaced_out():
    """Exit code 1 is also what an uncaught Python error gives. It used to be
    read as "the lock is taken": a poll that crashed on every tick stayed
    silent for ever."""
    crash = ("Traceback (most recent call last):\n"
             '  File "proton_sync.py", line 1, in <module>\n'
             "sqlite3.OperationalError: database is locked\n")
    ticker, _engine = _ticker((1, crash), (1, crash), (0, ""))
    logs = []
    assert ticker.maybe_run("m.json", 0, logs.append) == 1
    assert ticker.failures == 1
    assert len(logs) == 1 and "code 1" in logs[0]
    assert "database is locked" in logs[0]          # the error is named
    ticker.maybe_run("m.json", ticker.next_at, logs.append)
    assert len(logs) == 1                           # said once, not per tick
    assert ticker.failures == 2
    ticker.maybe_run("m.json", ticker.next_at, logs.append)
    assert len(logs) == 2 and "resumed" in logs[1]


def test_a_poll_with_work_says_what_changed_here():
    out = ("\n▶ Two-way mapping 1/2: /a  =>  /p\n"
           "[download] downloaded /a/new.txt\n"
           "\n▶ Two-way mapping 2/2: /b  =>  /p\n"
           "Done.\n[run-result] {}\n")
    ticker, _engine = _ticker((0, out))
    logs = []
    ticker.maybe_run("m.json", 0, logs.append)
    assert any("Changes on Proton" in line for line in logs)
    assert any("/a/new.txt" in line for line in logs)
    assert not any("Two-way mapping" in line for line in logs)


def test_a_poll_says_which_mapping_is_listed_in_full_and_why():
    out = ("\n▶ Two-way mapping 1/2: /a  =>  /p\n"
           "  ℹ  [events] 0 change(s) on Proton, 0 folder(s) looked at.\n"
           "\n▶ Two-way mapping 2/2: /b  =>  /p\n"
           "  ℹ  [full-listing] Listing the whole Proton side: its exclusions "
           "changed since its last full listing.\n"
           "Done.\n[run-result] {}\n")
    ticker, _engine = _ticker((0, out))
    logs = []
    ticker.maybe_run("m.json", 0, logs.append)
    assert logs == ["▶ Two-way mapping 2/2: /b  =>  /p",
                    "    ℹ  [full-listing] Listing the whole Proton side: its "
                    "exclusions changed since its last full listing."]


def test_a_failed_poll_still_says_why_it_listed_in_full():
    out = ("\n▶ Two-way mapping 1/1: /a  =>  /p\n"
           "  ⚠  [full-listing] The events probe could not be used: x. Listing "
           "the whole Proton side, as a full check was asked for.\n")
    ticker, _engine = _ticker((2, out))
    logs = []
    ticker.maybe_run("m.json", 0, logs.append)
    assert "▶ Two-way mapping 1/1: /a  =>  /p" in logs
    assert any("[full-listing]" in line for line in logs)


def test_a_local_pass_says_why_it_listed_in_full(tmp_path):
    _source, target, _marker, state, mappings = _case(tmp_path)
    out = ("\n▶ Two-way mapping 1/1: /a  =>  /p\n"
           "  ℹ  [full-listing] Listing the whole Proton side: nothing is "
           "recorded yet for this folder.\n")
    logs = []
    rc.process_ready(state, str(target), mappings, "m.json", logs.append,
                     runner=lambda cmd: (0, out), now=0)
    listed = [i for i, l in enumerate(logs) if "[full-listing]" in l]
    assert len(listed) == 1
    assert not any("Two-way mapping" in line for line in logs)
    assert listed[0] < [i for i, l in enumerate(logs) if "✓ ok" in l][0]


# ── The engine's own scratch folder ───────────────────────────────────────

def test_the_engines_download_scratch_folder_makes_no_marker():
    """Seen on the developer account (10 Dec.): each file a two-way pass
    received left a "folder vanished" line and a pass with deletions."""
    target = {"type": "folder"}
    base = "/data/two"
    assert not local_watcher.event_concerns_target(
        base + "/.proton-sync-download-pi746ur7", target)
    assert not local_watcher.event_concerns_target(
        base + "/.proton-sync-download-pi746ur7/new.txt", target)
    assert local_watcher.event_concerns_target(base + "/new.txt", target)
    assert local_watcher.event_concerns_target(base + "/.hidden-but-mine", target)


def test_the_prefix_is_the_one_the_engine_uses():
    import inspect
    import twoway
    assert ('prefix="%s"' % local_watcher.ENGINE_SCRATCH_PREFIX) in inspect.getsource(twoway)


# ── Ready for real time ───────────────────────────────────────────────────

def _ready_case(tmp_path, monkeypatch, followed):
    import realtime_manager
    import twoway_events
    up = tmp_path / "up"
    up.mkdir()
    path, _doc = _file(tmp_path, upload=[str(up)], twoway=["/data/a", "/data/b"])
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    (cache_dir / "m.cache").write_text(
        json.dumps({str(up): {"subtree_complete": True}}), encoding="utf-8")
    monkeypatch.setattr(realtime_manager, "_HAS_CONFIG", True)
    monkeypatch.setattr(realtime_manager.appconfig, "CACHE_DIR", str(cache_dir))
    monkeypatch.setattr(twoway_events, "has_state",
                        lambda m, config_path=None: m["source"] in followed)
    return realtime_manager, path


def test_two_way_mappings_count_and_are_ready_once_the_probe_follows_them(
        tmp_path, monkeypatch):
    rm, path = _ready_case(tmp_path, monkeypatch, followed={"/data/a"})
    assert rm.mappings_ready_count(str(path)) == (2, 3)


def test_the_consumer_uses_the_same_count(tmp_path, monkeypatch):
    rm, path = _ready_case(tmp_path, monkeypatch, followed={"/data/a", "/data/b"})
    assert rc._count_ready_mappings(str(path)) == rm.mappings_ready_count(str(path)) == (3, 3)


def test_no_translated_text_is_written_with_a_unicode_escape():
    """xgettext keeps "\\u21c4" as written while Python reads it as one
    character: the catalog entry would never match the text at run time."""
    import ast
    import re
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    names = open(os.path.join(root, "build_locales.sh"), encoding="utf-8").read()
    names = names.split('TRANSLATED_FILES="', 1)[1].split('"', 1)[0]
    found = []
    for name in names.replace("\\", " ").split():
        source = open(os.path.join(root, name), encoding="utf-8").read()
        for node in ast.walk(ast.parse(source)):
            if (isinstance(node, ast.Call) and getattr(node.func, "id", None) == "_"
                    and node.args and isinstance(node.args[0], ast.Constant)):
                text = ast.get_source_segment(source, node.args[0]) or ""
                if re.search(r"\\[uU][0-9a-fA-F]{4}", text):
                    found.append("%s:%d" % (name, node.lineno))
    assert found == []
