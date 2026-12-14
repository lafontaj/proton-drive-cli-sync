"""All the mappings of a pass share one run of the events probe: the event
stream of each volume is read once for all of them, and each two-way mapping
takes its own changes from the sync database."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_twoway_events import (  # noqa: E402,F401  (fixtures)
    REMOTE, _events, _listed, _mapping, _waiting, probe, write_mappings)


def _two(local_tree, write_mappings, fake_drive, names=("One", "Two")):
    src = local_tree({f"{n}/{n.lower()}.txt": (n.encode(), 1_000_000_000)
                      for n in names})
    cfg = write_mappings([_mapping(src / n) for n in names])
    for n in names:
        fake_drive.seed_folder(REMOTE + "/" + n)
    return src, cfg


def _settle(engine, cfg, passes=3):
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
    assert new[0]["args"][:2] == ["events", "stream"]
    assert [r["path"] for r in new[0]["request"]["roots"]] == [
        REMOTE + "/One", REMOTE + "/Two"]
    assert _listed(fake_drive, start) == []


def test_a_change_in_one_mapping_is_still_one_run(
        fake_drive, local_tree, write_mappings, engine, probe, isolated_home):
    src, cfg = _two(local_tree, write_mappings, fake_drive)
    _settle(engine, cfg)
    fake_drive.seed_file(REMOTE + "/One/new.txt", b"NEW")
    runs, start = probe.count(), len(fake_drive.calls())
    result = _events(engine, cfg)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (src / "One" / "new.txt").read_bytes() == b"NEW"
    assert len(probe.runs(runs)) == 1
    assert REMOTE + "/Two" not in _listed(fake_drive, start)
    assert _waiting(isolated_home, cfg) == {}
    # Nothing is reported twice.
    runs, start = probe.count(), len(fake_drive.calls())
    assert _events(engine, cfg).returncode == 0
    assert len(probe.runs(runs)) == 1
    assert _listed(fake_drive, start) == []


def test_two_new_mappings_are_listed_in_the_same_pass(
        fake_drive, local_tree, write_mappings, engine, probe):
    """No first walk by the probe any more: each new mapping lists its Proton
    side once, in its first pass, as the full listing always did."""
    src, cfg = _two(local_tree, write_mappings, fake_drive)
    first = _events(engine, cfg)
    assert first.returncode == 0, first.stdout + first.stderr
    assert "⏸" not in first.stdout
    assert first.stdout.count("nothing is recorded yet for this folder") == 2
    assert fake_drive.content(REMOTE + "/One/one.txt") == b"One"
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


def test_a_probe_without_the_stream_mode_pauses_them_and_says_why(
        fake_drive, local_tree, write_mappings, engine, probe, monkeypatch):
    src, cfg = _two(local_tree, write_mappings, fake_drive)
    monkeypatch.setenv("FAKE_PROBE_NO_STREAM", "1")
    result = _events(engine, cfg)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.count("too old to read the event stream") >= 2
    assert result.stdout.count("⏸ Two-way sync paused for") == 2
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


def test_the_one_way_and_two_way_mappings_share_the_run(
        fake_drive, local_tree, write_mappings, engine, probe, tmp_path):
    """A pass with both kinds reads the stream once: the one-way check of the
    pass, and the two-way mappings after it."""
    src = local_tree({"One/one.txt": (b"One", 1_000_000_000),
                      "Up/u.txt": (b"U", 1_000_000_000)})
    import json
    cfg = tmp_path / "both.json"
    cfg.write_text(json.dumps({
        "mappings": [{"type": "folder", "source": str(src / "Up"),
                      "dest_parent": REMOTE, "source_kind": "local"}],
        "sync_mappings": [dict(_mapping(src / "One"), direction="twoway")]}),
        encoding="utf-8")
    fake_drive.seed_folder(REMOTE + "/One")
    _settle(engine, cfg)
    runs = probe.count()
    result = _events(engine, cfg)
    assert result.returncode == 0, result.stdout + result.stderr
    assert len(probe.runs(runs)) == 1
