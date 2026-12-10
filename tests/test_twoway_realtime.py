"""Real time for two-way mappings, on the engine's side: the poll that follows
Proton (--twoway-poll) and the pass limited to the local folders the watchers
named (--twoway-local)."""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_twoway_events import (  # noqa: E402,F401  (fixtures)
    REMOTE, _mapping, probe, write_mappings)
from test_twoway_shared import _settle, _two  # noqa: E402


def _poll(engine, cfg):
    return engine(cfg, "--delete", "--twoway-poll", full_check=False)


def _forget_probe_status(isolated_home):
    """A good answer of the probe is reused for ten minutes: forget it."""
    os.remove(os.path.join(str(isolated_home), ".proton-drive-sync",
                           "probe-status.json"))


def _last_run(isolated_home):
    path = os.path.join(str(isolated_home), ".proton-drive-sync", "last-run.json")
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except OSError:
        return {}


def test_a_calm_poll_reads_the_probe_once_and_says_nothing(
        fake_drive, local_tree, write_mappings, engine, probe, isolated_home):
    src, cfg = _two(local_tree, write_mappings, fake_drive)
    _settle(engine, cfg)
    before = _last_run(isolated_home)
    runs = probe.count()
    calls = len(fake_drive.calls())
    result = _poll(engine, cfg)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == ""
    new = probe.runs(runs)
    assert len(new) == 1 and "-k" in new[0]["args"]
    assert len(fake_drive.calls()) == calls      # the CLI is not called
    assert _last_run(isolated_home) == before


def test_a_poll_brings_down_what_arrived_on_proton(
        fake_drive, local_tree, write_mappings, engine, probe, isolated_home):
    src, cfg = _two(local_tree, write_mappings, fake_drive)
    _settle(engine, cfg)
    fake_drive.seed_file(REMOTE + "/One/new.txt", b"NEW")
    runs = probe.count()
    result = _poll(engine, cfg)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (src / "One" / "new.txt").read_bytes() == b"NEW"
    new = probe.runs(runs)
    assert [("-k" in r["args"]) for r in new] == [True, False]
    assert new[1]["args"][-2:] == [REMOTE + "/One", REMOTE + "/Two"]
    record = _last_run(isolated_home)
    assert record["last_subpath"]["mode"] == "twoway-poll"
    # Then calm again.
    runs = probe.count()
    assert _poll(engine, cfg).stdout.strip() == ""
    assert len(probe.runs(runs)) == 1


def test_a_poll_does_not_walk_the_local_side(
        fake_drive, local_tree, write_mappings, engine, probe):
    """The local side is the watchers' job: a file made here is not sent by a
    poll, even one that has work on the Proton side."""
    src, cfg = _two(local_tree, write_mappings, fake_drive)
    _settle(engine, cfg)
    (src / "Two" / "local.txt").write_bytes(b"LOCAL")
    fake_drive.seed_file(REMOTE + "/One/new.txt", b"NEW")
    result = _poll(engine, cfg)
    assert result.returncode == 0, result.stdout + result.stderr
    assert fake_drive.content(REMOTE + "/Two/local.txt") is None
    # The scheduled pass, which walks everything, sends it.
    _settle(engine, cfg, passes=1)
    assert fake_drive.content(REMOTE + "/Two/local.txt") == b"LOCAL"


def test_a_poll_when_two_way_sync_is_paused_says_why_with_code_6(
        fake_drive, local_tree, write_mappings, engine, probe, monkeypatch,
        isolated_home):
    src, cfg = _two(local_tree, write_mappings, fake_drive)
    _settle(engine, cfg)
    monkeypatch.setenv("FAKE_PROBE_AUTH", "no-session")
    _forget_probe_status(isolated_home)
    result = _poll(engine, cfg)
    assert result.returncode == 6, result.stdout + result.stderr
    assert "⏸ Two-way sync paused:" in result.stdout


def test_a_poll_leaves_a_new_mapping_to_the_scheduled_pass(
        fake_drive, local_tree, write_mappings, engine, probe):
    src, cfg = _two(local_tree, write_mappings, fake_drive, names=("One",))
    runs = probe.count()
    result = _poll(engine, cfg)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == ""
    assert probe.runs(runs) == []
    assert fake_drive.content(REMOTE + "/One/one.txt") is None


def test_a_poll_with_the_lock_taken_exits_with_code_1(
        fake_drive, local_tree, write_mappings, engine, probe, isolated_home):
    import fcntl
    src, cfg = _two(local_tree, write_mappings, fake_drive, names=("One",))
    _settle(engine, cfg)
    lock = os.path.join(str(isolated_home), ".proton-drive-sync",
                        "proton_sync.lock")
    with open(lock, "w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result = _poll(engine, cfg)
    assert result.returncode == 1


def test_a_local_pass_looks_only_at_the_folders_named(
        fake_drive, local_tree, write_mappings, engine, probe):
    src, cfg = _two(local_tree, write_mappings, fake_drive, names=("One",))
    (src / "One" / "sub").mkdir()
    (src / "One" / "other").mkdir()
    _settle(engine, cfg)
    (src / "One" / "sub" / "named.txt").write_bytes(b"N")
    (src / "One" / "other" / "unnamed.txt").write_bytes(b"U")
    result = engine(cfg, "--delete", "--only-source", str(src / "One"),
                    "--twoway-local", str(src / "One" / "sub"),
                    full_check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert fake_drive.content(REMOTE + "/One/sub/named.txt") == b"N"
    assert fake_drive.content(REMOTE + "/One/other/unnamed.txt") is None


def test_a_local_pass_when_two_way_sync_is_paused_exits_with_code_6(
        fake_drive, local_tree, write_mappings, engine, probe, monkeypatch,
        isolated_home):
    src, cfg = _two(local_tree, write_mappings, fake_drive, names=("One",))
    _settle(engine, cfg)
    (src / "One" / "x.txt").write_bytes(b"X")
    monkeypatch.setenv("FAKE_PROBE_AUTH", "no-session")
    _forget_probe_status(isolated_home)
    result = engine(cfg, "--delete", "--only-source", str(src / "One"),
                    "--twoway-local", str(src / "One"), full_check=False)
    assert result.returncode == 6, result.stdout + result.stderr
    assert fake_drive.content(REMOTE + "/One/x.txt") is None
