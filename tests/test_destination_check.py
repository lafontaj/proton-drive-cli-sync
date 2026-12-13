"""The Proton folder of a one-way (upload) mapping, checked before each pass.

The upload engine skips unchanged folders without calling the CLI, so a
destination trashed, deleted or moved on Proton went unnoticed, and the first
folder sent again would have recreated it at the old place. The events probe
now checks the place of those folders (``--check-only``), in one run, before
anything is sent: a folder that is not in place is refused and marked ♻, with
the way out on the line. Without a usable probe, the mappings run as before,
except those already marked. These tests drive the engine with the fake CLI
and the fake probe (tests/fakes/).
"""

import json
import os
import shutil

import pytest

import remote_state

FAKES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fakes")
PARENT = "/my-files/Backups"
DEST = PARENT + "/Up"


@pytest.fixture
def probe(tmp_path, monkeypatch):
    """The fake probe as ``proton-sync-events``, first on the PATH."""
    target = tmp_path / "probebin"
    target.mkdir()
    for name in ("fake_probe.py", "remote_state.py"):
        shutil.copy(os.path.join(FAKES, name), target / name)
    binary = target / "proton-sync-events"
    shutil.copy(target / "fake_probe.py", binary)
    binary.chmod(0o755)
    monkeypatch.setenv("PATH", str(target) + os.pathsep + os.environ.get("PATH", ""))
    for name in ("FAKE_PROBE_FAULT", "FAKE_PROBE_SCRIPT", "FAKE_PROBE_NOTE",
                 "FAKE_PROBE_AUTH", "FAKE_PROBE_LOG", "FAKE_PROBE_NO_CHECK",
                 "FAKE_PROBE_NO_STREAM", "FAKE_PROBE_STREAM_REFRESH"):
        monkeypatch.delenv(name, raising=False)
    return binary


def _result(stdout):
    for line in stdout.splitlines():
        if line.startswith("[run-result] "):
            return json.loads(line[len("[run-result] "):])
    raise AssertionError("no [run-result] line:\n" + stdout)


def _mutate(fake_drive, change):
    state = remote_state.load(str(fake_drive.state_path))
    change(state)
    remote_state.assign_uids(state)
    remote_state.save(str(fake_drive.state_path), state)


def _trash(fake_drive, path):
    _mutate(fake_drive, lambda s: remote_state.trash_tree(s, path))


def _untrash(fake_drive, path):
    def change(state):
        for p, node in state["nodes"].items():
            if p == path or p.startswith(path + "/"):
                node["trashed"] = False
    _mutate(fake_drive, change)


def _move(fake_drive, old, new):
    _mutate(fake_drive, lambda s: remote_state.relocate(s, old, new))


def _delete(fake_drive, path):
    def change(state):
        for p in list(state["nodes"]):
            if p == path or p.startswith(path + "/"):
                del state["nodes"][p]
    _mutate(fake_drive, change)


def _live(fake_drive, path):
    node = remote_state.load(str(fake_drive.state_path))["nodes"].get(path)
    return isinstance(node, dict) and not node.get("trashed")


def _setup(local_tree, write_mappings, parent=PARENT):
    src = local_tree({"Up/u.txt": (b"U", 1_000_000_000),
                      "Up/sub/v.txt": (b"V", 1_000_000_000)})
    cfg = write_mappings([{"type": "folder", "source": str(src / "Up"),
                           "dest_parent": parent}])
    return src, cfg


def _first_pass(engine, cfg, fake_drive):
    """The first pass creates the destination; the second finds it in place,
    so the probe keeps its id (as for any destination that already exists)."""
    first = engine(cfg, full_check=False)
    assert first.returncode == 0, first.stdout + first.stderr
    assert fake_drive.content(DEST + "/u.txt") == b"U"
    second = engine(cfg, full_check=False)
    assert second.returncode == 0, second.stdout + second.stderr
    return len(fake_drive.uploads())


def test_a_trashed_destination_is_refused_not_recreated(
        probe, fake_drive, local_tree, write_mappings, engine):
    src, cfg = _setup(local_tree, write_mappings)
    sent = _first_pass(engine, cfg, fake_drive)
    _trash(fake_drive, DEST)
    result = engine(cfg, full_check=False)
    assert result.returncode == 5, result.stdout
    assert "[destination-missing]" in result.stdout
    assert "is in the Proton trash" in result.stdout
    assert "Nothing was sent and nothing was recreated." in result.stdout
    assert "restore it from the Proton trash" in result.stdout
    assert "♻ Reset mapping" in result.stdout
    assert _result(result.stdout)["destinations_missing"] == 1
    assert "Proton folder missing: 1 mapping(s) refused" in result.stdout
    assert len(fake_drive.uploads()) == sent
    assert not _live(fake_drive, DEST)


def test_a_trashed_parent_is_seen_too(
        probe, fake_drive, local_tree, write_mappings, engine):
    src, cfg = _setup(local_tree, write_mappings)
    sent = _first_pass(engine, cfg, fake_drive)
    _trash(fake_drive, PARENT)
    result = engine(cfg, full_check=False)
    assert result.returncode == 5, result.stdout
    assert "is in the Proton trash (itself or a folder above it)" in result.stdout
    assert len(fake_drive.uploads()) == sent


def test_a_local_change_does_not_recreate_a_trashed_destination(
        probe, fake_drive, local_tree, write_mappings, engine):
    src, cfg = _setup(local_tree, write_mappings)
    sent = _first_pass(engine, cfg, fake_drive)
    _trash(fake_drive, DEST)
    (src / "Up" / "new.txt").write_bytes(b"N")
    result = engine(cfg, full_check=False)
    assert result.returncode == 5, result.stdout
    assert len(fake_drive.uploads()) == sent
    assert not _live(fake_drive, DEST)


def test_a_renamed_parent_names_the_new_place_and_the_destination_to_set(
        probe, fake_drive, local_tree, write_mappings, engine):
    src, cfg = _setup(local_tree, write_mappings)
    sent = _first_pass(engine, cfg, fake_drive)
    _move(fake_drive, PARENT, "/my-files/Archive")
    result = engine(cfg, full_check=False)
    assert result.returncode == 5, result.stdout
    assert "it is now /my-files/Archive/Up, instead of " + DEST in result.stdout
    assert "set the destination of this mapping to /my-files/Archive" in result.stdout
    # The destination set to the new place: nothing is sent again, no refusal.
    cfg2 = write_mappings([{"type": "folder", "source": str(src / "Up"),
                            "dest_parent": "/my-files/Archive"}])
    after = engine(cfg2, full_check=False)
    assert after.returncode == 0, after.stdout
    assert "[destination-missing]" not in after.stdout
    assert len(fake_drive.uploads()) == sent
    assert not _live(fake_drive, DEST)
    # The mark of the old destination went too.
    cache = json.loads(next((engine.isolated_home / ".proton-drive-sync"
                             / "cache").glob("*.cache")).read_text())
    assert not cache.get("__meta__", {}).get("dest_missing")


def test_a_renamed_folder_asks_to_rename_it_back(
        probe, fake_drive, local_tree, write_mappings, engine):
    src, cfg = _setup(local_tree, write_mappings)
    _first_pass(engine, cfg, fake_drive)
    _move(fake_drive, DEST, PARENT + "/Other")
    result = engine(cfg, full_check=False)
    assert result.returncode == 5, result.stdout
    assert "it is now /my-files/Backups/Other" in result.stdout
    assert "rename it back to Up on Proton" in result.stdout


def test_a_deleted_destination_is_refused(
        probe, fake_drive, local_tree, write_mappings, engine):
    src, cfg = _setup(local_tree, write_mappings)
    sent = _first_pass(engine, cfg, fake_drive)
    _delete(fake_drive, DEST)
    result = engine(cfg, full_check=False)
    assert result.returncode == 5, result.stdout
    assert "no longer exists" in result.stdout
    assert len(fake_drive.uploads()) == sent


def test_a_new_mapping_creates_its_destination(
        probe, fake_drive, local_tree, write_mappings, engine):
    src, cfg = _setup(local_tree, write_mappings)
    result = engine(cfg, full_check=False)
    assert result.returncode == 0, result.stdout
    assert "[destination-missing]" not in result.stdout
    assert fake_drive.content(DEST + "/sub/v.txt") == b"V"


def test_a_destination_changed_to_a_new_folder_is_created(
        probe, fake_drive, local_tree, write_mappings, engine):
    src, cfg = _setup(local_tree, write_mappings)
    _first_pass(engine, cfg, fake_drive)
    cfg2 = write_mappings([{"type": "folder", "source": str(src / "Up"),
                            "dest_parent": "/my-files/Elsewhere"}])
    result = engine(cfg2, full_check=False)
    assert result.returncode == 0, result.stdout
    assert fake_drive.content("/my-files/Elsewhere/Up/u.txt") == b"U"


def test_restored_from_the_trash_it_carries_on(
        probe, fake_drive, local_tree, write_mappings, engine):
    src, cfg = _setup(local_tree, write_mappings)
    _first_pass(engine, cfg, fake_drive)
    _trash(fake_drive, DEST)
    assert engine(cfg, full_check=False).returncode == 5
    _untrash(fake_drive, DEST)
    result = engine(cfg, full_check=False)
    assert result.returncode == 0, result.stdout
    assert "[destination-back]" in result.stdout
    again = engine(cfg, full_check=False)
    assert "[destination-back]" not in again.stdout
    assert again.returncode == 0


def test_the_reset_recreates_it_and_clears_the_mark(
        probe, fake_drive, local_tree, write_mappings, engine):
    src, cfg = _setup(local_tree, write_mappings)
    _first_pass(engine, cfg, fake_drive)
    _delete(fake_drive, DEST)
    assert engine(cfg, full_check=False).returncode == 5
    reset = engine(cfg, "--reset-source", str(src / "Up"), full_check=False)
    assert reset.returncode == 0, reset.stdout
    assert fake_drive.content(DEST + "/u.txt") == b"U"
    after = engine(cfg, full_check=False)
    assert after.returncode == 0, after.stdout
    assert "[destination-missing]" not in after.stdout
    # The probe learnt the new folder during the reset: not "another folder".
    assert "[destination-replaced]" not in after.stdout


def test_another_folder_at_the_place_is_compared_in_full(
        probe, fake_drive, local_tree, write_mappings, engine):
    src, cfg = _setup(local_tree, write_mappings)
    _first_pass(engine, cfg, fake_drive)
    _delete(fake_drive, DEST)
    fake_drive.seed_folder(DEST)
    result = engine(cfg, full_check=False)
    assert result.returncode == 0, result.stdout
    assert "[destination-replaced]" in result.stdout
    assert fake_drive.content(DEST + "/u.txt") == b"U"
    assert fake_drive.content(DEST + "/sub/v.txt") == b"V"


def test_a_dry_run_says_it_and_marks_nothing(
        probe, fake_drive, local_tree, write_mappings, engine, monkeypatch):
    src, cfg = _setup(local_tree, write_mappings)
    _first_pass(engine, cfg, fake_drive)
    _trash(fake_drive, DEST)
    dry = engine(cfg, "--dry-run", full_check=False)
    assert "[destination-missing]" in dry.stdout, dry.stdout
    # Unmarked: without the probe, the next pass runs unchecked.
    monkeypatch.setenv("FAKE_PROBE_FAULT", "fail")
    after = engine(cfg, full_check=False)
    assert "[destination-missing]" not in after.stdout, after.stdout


def test_a_signed_out_probe_leaves_the_mappings_unchecked(
        probe, fake_drive, local_tree, write_mappings, engine, monkeypatch):
    src, cfg = _setup(local_tree, write_mappings)
    _first_pass(engine, cfg, fake_drive)
    _trash(fake_drive, DEST)
    monkeypatch.setenv("FAKE_PROBE_FAULT", "fail")
    result = engine(cfg, full_check=False)
    assert result.returncode == 0, result.stdout
    assert "Destination check inactive for this pass" in result.stdout
    assert "[destination-missing]" not in result.stdout


def test_a_marked_mapping_stays_refused_without_the_probe(
        probe, fake_drive, local_tree, write_mappings, engine, monkeypatch):
    src, cfg = _setup(local_tree, write_mappings)
    sent = _first_pass(engine, cfg, fake_drive)
    _trash(fake_drive, DEST)
    assert engine(cfg, full_check=False).returncode == 5
    monkeypatch.setenv("FAKE_PROBE_FAULT", "fail")
    (src / "Up" / "new.txt").write_bytes(b"N")
    result = engine(cfg, full_check=False)
    assert result.returncode == 5, result.stdout
    assert "[destination-missing]" in result.stdout
    assert len(fake_drive.uploads()) == sent


def test_without_a_probe_nothing_changes(
        fake_drive, local_tree, write_mappings, engine):
    src, cfg = _setup(local_tree, write_mappings)
    _first_pass(engine, cfg, fake_drive)
    _trash(fake_drive, DEST)
    result = engine(cfg, full_check=False)
    assert result.returncode == 0, result.stdout
    assert "Destination check" not in result.stdout
    verbose = engine(cfg, "--verbose", full_check=False)
    assert "Destination check inactive: the events probe is not installed." \
        in verbose.stdout


def test_a_probe_too_old_to_check_says_so(
        probe, fake_drive, local_tree, write_mappings, engine, monkeypatch):
    src, cfg = _setup(local_tree, write_mappings)
    _first_pass(engine, cfg, fake_drive)
    monkeypatch.setenv("FAKE_PROBE_NO_STREAM", "1")
    monkeypatch.setenv("FAKE_PROBE_NO_CHECK", "1")
    result = engine(cfg, full_check=False)
    assert result.returncode == 0, result.stdout
    assert "too old to check the Proton folders" in result.stdout


def test_a_probe_without_the_stream_mode_still_checks_the_place(
        probe, fake_drive, local_tree, write_mappings, engine, monkeypatch):
    """A probe built before `events stream`: the place check of --check-only,
    as in the first lot, and nothing else."""
    src, cfg = _setup(local_tree, write_mappings)
    sent = _first_pass(engine, cfg, fake_drive)
    monkeypatch.setenv("FAKE_PROBE_NO_STREAM", "1")
    _trash(fake_drive, DEST)
    result = engine(cfg, full_check=False)
    assert result.returncode == 5, result.stdout
    assert "[destination-missing]" in result.stdout
    assert len(fake_drive.uploads()) == sent


def test_the_real_time_pass_refuses_a_marked_mapping(
        probe, fake_drive, local_tree, write_mappings, engine):
    src, cfg = _setup(local_tree, write_mappings)
    sent = _first_pass(engine, cfg, fake_drive)
    _trash(fake_drive, DEST)
    assert engine(cfg, full_check=False).returncode == 5
    (src / "Up" / "sub" / "w.txt").write_bytes(b"W")
    result = engine(cfg, "--subpath", str(src / "Up" / "sub"),
                    "--mapping-source", str(src / "Up"), full_check=False)
    assert result.returncode == 5, result.stdout
    assert "[destination-missing]" in result.stdout
    assert len(fake_drive.uploads()) == sent


def test_one_probe_run_checks_every_mapping(
        probe, fake_drive, local_tree, write_mappings, engine, monkeypatch,
        tmp_path):
    src = local_tree({"A/a.txt": (b"A", 1_000_000_000),
                      "B/b.txt": (b"B", 1_000_000_000)})
    cfg = write_mappings([
        {"type": "folder", "source": str(src / "A"), "dest_parent": PARENT},
        {"type": "folder", "source": str(src / "B"), "dest_parent": PARENT}])
    assert engine(cfg, full_check=False).returncode == 0
    log = tmp_path / "probe.log"
    monkeypatch.setenv("FAKE_PROBE_LOG", str(log))
    assert engine(cfg, full_check=False).returncode == 0
    runs = [json.loads(line) for line in log.read_text().splitlines()]
    assert len(runs) == 1
    assert runs[0]["args"][:2] == ["events", "stream"]
    roots = [r["path"] for r in runs[0]["request"]["roots"]]
    assert sorted(roots) == [PARENT + "/A", PARENT + "/B"]


# ── The real-time poll keeps the mark up to date ─────────────────────────────

def test_the_poll_checks_marks_and_says_it_once(
        probe, fake_drive, local_tree, write_mappings, engine):
    """A user with real time only: the poll of the probe (every 30 s) checks
    the Proton folders of the one-way mappings, so their passes (--subpath)
    refuse a destination gone; each change is said once."""
    src, cfg = _setup(local_tree, write_mappings)
    sent = _first_pass(engine, cfg, fake_drive)
    quiet = engine(cfg, "--twoway-poll", full_check=False)
    assert quiet.returncode == 0, quiet.stdout
    assert quiet.stdout.strip() == ""
    _trash(fake_drive, DEST)
    first = engine(cfg, "--twoway-poll", full_check=False)
    assert first.returncode == 0, first.stdout
    assert first.stdout.count("[destination-missing]") == 1
    again = engine(cfg, "--twoway-poll", full_check=False)
    assert again.returncode == 0 and "[destination" not in again.stdout
    (src / "Up" / "sub" / "w.txt").write_bytes(b"W")
    rt = engine(cfg, "--subpath", str(src / "Up" / "sub"),
                "--mapping-source", str(src / "Up"), full_check=False)
    assert rt.returncode == 5, rt.stdout
    assert len(fake_drive.uploads()) == sent
    _untrash(fake_drive, DEST)
    back = engine(cfg, "--twoway-poll", full_check=False)
    assert "[destination-back]" in back.stdout, back.stdout
    rt = engine(cfg, "--subpath", str(src / "Up" / "sub"),
                "--mapping-source", str(src / "Up"), full_check=False)
    assert rt.returncode == 0, rt.stdout
    assert fake_drive.content(DEST + "/sub/w.txt") == b"W"


def test_the_poll_without_a_probe_says_nothing(
        fake_drive, local_tree, write_mappings, engine):
    src, cfg = _setup(local_tree, write_mappings)
    _first_pass(engine, cfg, fake_drive)
    _trash(fake_drive, DEST)
    result = engine(cfg, "--twoway-poll", full_check=False)
    assert result.returncode == 0, result.stdout
    assert result.stdout.strip() == ""


def test_the_consumer_polls_for_one_way_folders_only_with_a_probe():
    import realtime_consumer as rc
    up = {"type": "folder", "source": "/h/Up", "dest_parent": "/my-files"}
    two = dict(up, direction="twoway")
    one_file = {"type": "file", "source": "/h/f", "dest_parent": "/my-files"}
    assert rc.wants_tick([two], probe=False)
    assert rc.wants_tick([up], probe=True)
    assert not rc.wants_tick([up], probe=False)
    assert not rc.wants_tick([one_file], probe=True)
    assert not rc.wants_tick([], probe=True)


def test_the_consumer_logs_the_destination_lines_of_a_poll():
    import realtime_consumer as rc
    said = []
    line = "  ⚠  [destination-missing] /h/Up: the Proton folder …"
    ticker = rc.TwowayTicker(delete_check=lambda: False,
                             runner=lambda cmd: (0, line + "\n"))
    assert ticker.maybe_run("/m.json", 100.0, said.append) == 0
    assert said == [line.strip()]
