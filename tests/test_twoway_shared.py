"""All the two-way mappings of a pass share one run of the events probe: one
read with --keep for all of them, and one more, for those whose pass completed,
only when something has to be acknowledged."""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import twoway_events  # noqa: E402
from test_twoway_events import (  # noqa: E402,F401  (fixtures)
    REMOTE, _events, _listed, _mapping, probe, write_mappings)


def _two(local_tree, write_mappings, fake_drive, names=("One", "Two")):
    src = local_tree({f"{n}/{n.lower()}.txt": (n.encode(), 1_000_000_000)
                      for n in names})
    cfg = write_mappings([_mapping(src / n) for n in names])
    for n in names:
        fake_drive.seed_folder(REMOTE + "/" + n)
    return src, cfg


def _settle(engine, cfg, passes=4):
    for _ in range(passes):
        result = _events(engine, cfg)
        assert result.returncode == 0, result.stdout + result.stderr


def test_a_quiet_pass_is_one_probe_run_for_all_the_mappings(
        fake_drive, local_tree, write_mappings, engine, probe):
    _src, cfg = _two(local_tree, write_mappings, fake_drive)
    _settle(engine, cfg)
    runs = probe.count()
    start = len(fake_drive.calls())
    result = _events(engine, cfg)
    assert result.returncode == 0, result.stdout + result.stderr
    new = probe.runs(runs)
    assert len(new) == 1
    assert "-k" in new[0]["args"] and "-s" in new[0]["args"]
    assert new[0]["args"][-2:] == [REMOTE + "/One", REMOTE + "/Two"]
    assert _listed(fake_drive, start) == []


def test_a_change_in_one_mapping_one_acknowledging_run_for_all(
        fake_drive, local_tree, write_mappings, engine, probe):
    src, cfg = _two(local_tree, write_mappings, fake_drive)
    _settle(engine, cfg)
    fake_drive.seed_file(REMOTE + "/One/new.txt", b"NEW")
    runs = probe.count()
    result = _events(engine, cfg)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (src / "One" / "new.txt").read_bytes() == b"NEW"
    new = probe.runs(runs)
    assert [("-k" in r["args"]) for r in new] == [True, False]
    # The quiet mapping is acknowledged with the other: it keeps up.
    assert new[1]["args"][-2:] == [REMOTE + "/One", REMOTE + "/Two"]
    # Nothing is reported twice.
    runs = probe.count()
    assert _events(engine, cfg).returncode == 0
    assert len(probe.runs(runs)) == 1


def test_two_new_mappings_are_listed_one_per_pass(
        fake_drive, local_tree, write_mappings, engine, probe):
    src, cfg = _two(local_tree, write_mappings, fake_drive)
    first = _events(engine, cfg)
    assert first.returncode == 0, first.stdout + first.stderr
    assert "first walk by the events probe comes on a later pass" in first.stdout
    assert "⏸ Two-way sync paused for " + str(src / "Two") in first.stdout
    # The summary does not blame the probe for a folder waiting its turn.
    assert "Two-way sync paused: 1 mapping(s) (the reason is above)." in first.stdout
    assert "could not be used" not in first.stdout
    assert (src / "One" / "one.txt").exists()
    second = _events(engine, cfg)
    assert second.returncode == 0, second.stdout + second.stderr
    assert "first walk by the events probe" not in second.stdout
    assert fake_drive.content(REMOTE + "/Two/two.txt") == b"Two"


def test_a_restricted_pass_does_not_make_the_others_miss_a_change(
        fake_drive, local_tree, write_mappings, engine, probe):
    src, cfg = _two(local_tree, write_mappings, fake_drive)
    _settle(engine, cfg)
    fake_drive.seed_file(REMOTE + "/Two/late.txt", b"LATE")
    fake_drive.seed_file(REMOTE + "/One/new.txt", b"NEW")
    only = _events(engine, cfg, "--only-source", str(src / "One"))
    assert only.returncode == 0, only.stdout + only.stderr
    assert (src / "One" / "new.txt").exists()
    assert not (src / "Two" / "late.txt").exists()
    both = _events(engine, cfg)
    assert both.returncode == 0, both.stdout + both.stderr
    assert (src / "Two" / "late.txt").read_bytes() == b"LATE"


def test_the_state_of_a_mapping_is_taken_over_without_a_full_listing(
        fake_drive, local_tree, write_mappings, engine, probe, isolated_home):
    """A mapping read by the probe one folder at a time, as before this
    version: its own data folder holds its state."""
    src, cfg = _two(local_tree, write_mappings, fake_drive, names=("One",))
    _settle(engine, cfg)
    mapping = json.loads(cfg.read_text(encoding="utf-8"))["sync_mappings"][0]
    [shared] = os.listdir(os.path.join(
        str(isolated_home), ".proton-drive-sync", "events-shared"))
    record_dir = os.path.join(str(isolated_home), ".proton-drive-sync",
                              "events-shared", shared, "shared", "folders")
    [record] = os.listdir(record_dir)
    old = os.path.join(str(isolated_home), ".proton-drive-sync", "events",
                       twoway_events.mapping_id(mapping))
    os.makedirs(old)
    os.replace(os.path.join(record_dir, record),
               os.path.join(old, "changes-state.json"))
    fake_drive.seed_file(REMOTE + "/One/new.txt", b"NEW")
    result = _events(engine, cfg)
    assert result.returncode == 0, result.stdout + result.stderr
    assert not os.path.exists(old)
    assert "no starting point yet" not in result.stdout
    assert (src / "One" / "new.txt").read_bytes() == b"NEW"
    assert "Listing the whole Proton side" not in result.stdout
    assert os.listdir(record_dir)               # a record of its own now


def test_a_probe_too_old_for_several_folders_pauses_them_and_says_why(
        fake_drive, local_tree, write_mappings, engine, probe, monkeypatch):
    src, cfg = _two(local_tree, write_mappings, fake_drive)
    monkeypatch.setenv("FAKE_PROBE_NO_SHARED", "1")
    result = _events(engine, cfg)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.count("too old to read several folders") == 2
    assert not (src / "One" / "one.txt").read_bytes() == b""     # untouched
    assert fake_drive.content(REMOTE + "/One/one.txt") is None   # nothing sent


def test_one_folder_gone_on_proton_does_not_stop_the_others(
        fake_drive, local_tree, write_mappings, engine, probe):
    from fakes import remote_state
    src, cfg = _two(local_tree, write_mappings, fake_drive)
    _settle(engine, cfg)
    fake_drive._update(lambda s: remote_state.trash_tree(s, REMOTE + "/Two"))
    fake_drive.seed_file(REMOTE + "/One/new.txt", b"NEW")
    result = _events(engine, cfg)
    # Two is refused (its folder is in the trash), One is synced.
    assert result.returncode == 5, result.stdout + result.stderr
    assert (src / "One" / "new.txt").read_bytes() == b"NEW"
    assert (src / "Two" / "two.txt").exists()
    assert "[folder-missing] " + str(src / "Two") in result.stdout
    assert "⏸ Two-way sync paused" not in result.stdout


def test_too_many_folders_for_one_run_pause_them_and_say_why(
        monkeypatch, tmp_path):
    monkeypatch.setattr(twoway_events, "ARG_ROOM", 100 + sum(
        len(k) + len(v) + 10 for k, v in os.environ.items()))
    monkeypatch.setattr(twoway_events, "probe_path", lambda: "/bin/true")
    found = twoway_events._run_shared(
        ["/my-files/" + "x" * 40, "/my-files/" + "y" * 40],
        str(tmp_path / "m.json"), keep=True, timeout=5)
    assert all(not r.ok and "too many two-way mappings" in r.reason
               for r in found.values())


def test_the_arguments_of_500_long_paths_fit():
    """What the manual promises: 500 two-way mappings, whatever their paths
    (4,096 characters at most on Linux), with the environment of a scheduled
    pass (about 20 kB here, a few kB under systemd)."""
    paths = ["/my-files/" + "x" * 4085 for _ in range(500)]
    env = {"VAR%d" % i: "v" * 190 for i in range(100)}
    assert twoway_events._arguments_fit(
        ["/opt/proton-sync-events", "events", "changes", "-j", "-s"] + paths,
        env)
    assert not twoway_events._arguments_fit(
        ["/opt/proton-sync-events"] + paths + paths[:20], env)


def test_a_state_taken_over_is_recorded_even_when_nothing_changed(
        fake_drive, local_tree, write_mappings, engine, probe, isolated_home):
    """Otherwise each pass reads it apart again, and the old state stays in
    legacy/ for good (seen on the developer account, 10 Dec.)."""
    src, cfg = _two(local_tree, write_mappings, fake_drive, names=("One",))
    _settle(engine, cfg)
    mapping = json.loads(cfg.read_text(encoding="utf-8"))["sync_mappings"][0]
    base = os.path.join(str(isolated_home), ".proton-drive-sync")
    [shared] = os.listdir(os.path.join(base, "events-shared"))
    shared = os.path.join(base, "events-shared", shared, "shared")
    [record] = os.listdir(os.path.join(shared, "folders"))
    old = os.path.join(base, "events", twoway_events.mapping_id(mapping))
    os.makedirs(old)
    os.replace(os.path.join(shared, "folders", record),
               os.path.join(old, "changes-state.json"))
    result = _events(engine, cfg)
    assert result.returncode == 0, result.stdout + result.stderr
    assert os.listdir(os.path.join(shared, "legacy")) == []
    assert len(os.listdir(os.path.join(shared, "folders"))) == 1
    runs = probe.count()
    assert _events(engine, cfg).returncode == 0
    assert len(probe.runs(runs)) == 1        # back to one quiet run
