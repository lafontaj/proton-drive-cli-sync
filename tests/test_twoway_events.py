"""The events trigger of the two-way sync.

The events probe only decides which folders a pass looks at; the listing stays
the truth. These tests drive the engine with the fake probe (tests/fakes/
fake_probe.py), which reads the fake Drive, and check the pass against the
full listing: what is looked at, what is never lost, and every way the probe
can fail.
"""

__version__ = "1.5.0"

import json
import os
import shutil
import subprocess
import sys

import pytest

import remote_state
import syncdb
import twoway_events

REMOTE = "/my-files/Backups"
FAKES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fakes")


def _without_probe(monkeypatch, probe):
    """Take the fake probe's folder off the PATH."""
    rest = [d for d in os.environ.get("PATH", "").split(os.pathsep)
            if d != probe.bindir]
    monkeypatch.setenv("PATH", os.pathsep.join(rest))


@pytest.fixture
def probe(tmp_path, monkeypatch):
    """Install the fake probe as ``proton-sync-events`` in a folder put first on
    the PATH, and return the log of its runs."""
    target = tmp_path / "probebin"
    target.mkdir()
    for name in ("fake_probe.py", "remote_state.py"):
        shutil.copy(os.path.join(FAKES, name), target / name)
    binary = target / "proton-sync-events"
    shutil.copy(target / "fake_probe.py", binary)
    binary.chmod(0o755)
    log = tmp_path / "probe-log.jsonl"
    monkeypatch.setenv("PATH", str(target) + os.pathsep + os.environ.get("PATH", ""))
    monkeypatch.setenv("FAKE_PROBE_LOG", str(log))
    for name in ("FAKE_PROBE_FAULT", "FAKE_PROBE_SCRIPT", "FAKE_PROBE_NOTE",
                 "FAKE_PROBE_AUTH", "FAKE_PROBE_NO_SHARED",
                 "FAKE_PROBE_STREAM_REFRESH", "FAKE_PROBE_NO_STREAM"):
        monkeypatch.delenv(name, raising=False)

    class _Probe:
        bindir = str(target)

        def runs(self, start=0):
            if not log.exists():
                return []
            lines = log.read_text(encoding="utf-8").splitlines()
            return [json.loads(line) for line in lines][start:]

        def count(self):
            return len(self.runs())

    return _Probe()


@pytest.fixture
def write_mappings(write_mappings):
    def _write(twoway, exclusions=None):
        return write_mappings([], exclusions=exclusions,
                              sync_mappings=[dict(m, direction="twoway")
                                             for m in twoway])
    return _write


def _mapping(source, dest=REMOTE, **extra):
    mapping = {"type": "folder", "source": str(source), "dest_parent": dest,
               "allow_delete": True, "source_kind": "local"}
    mapping.update(extra)
    return mapping


def _rows(isolated_home, cfg):
    path = syncdb.database_path(
        os.path.basename(str(cfg)),
        data_dir=str(isolated_home / ".proton-drive-sync"))
    with syncdb.SyncDB(path) as database:
        return ({r["local_path"]: r for r in database.rows()},
                {r["local_path"]: r for r in database.folders()})


def _flags(isolated_home, cfg):
    path = syncdb.database_path(
        os.path.basename(str(cfg)),
        data_dir=str(isolated_home / ".proton-drive-sync"))
    with syncdb.SyncDB(path) as database:
        return [k for (k,) in database._conn.execute(
            "SELECT key FROM meta WHERE key LIKE 'events_rescan:%'")]


def _meta(isolated_home, cfg, like, drop=False):
    """The meta rows whose key starts with ``like``: {key: value}."""
    path = syncdb.database_path(
        os.path.basename(str(cfg)),
        data_dir=str(isolated_home / ".proton-drive-sync"))
    with syncdb.SyncDB(path) as database:
        found = dict(database._conn.execute(
            "SELECT key, value FROM meta WHERE key LIKE ?", (like + "%",)))
        if drop:
            for key in found:
                database.delete_meta(key)
        return found


def _verbs(fake_drive, start, *verbs):
    return [c for c in fake_drive.calls()[start:]
            if len(c) > 1 and c[0] == "filesystem" and c[1] in verbs]


def _transfers(fake_drive, start):
    return _verbs(fake_drive, start, "upload", "download", "trash")


def _listed(fake_drive, start):
    """Proton folders listed since ``start``; the engine's own start-up check
    of "/" and "/my-files" is not a listing of the mapping."""
    found = set()
    for call in _verbs(fake_drive, start, "list"):
        paths = [a for a in call[2:] if a.startswith("/")]
        found.update(p for p in paths if p.startswith(REMOTE))
    return sorted(found)


def _events(engine, cfg, *args):
    """One pass with the events trigger (no --twoway-full-check)."""
    return engine(cfg, "--delete", *args, full_check=False)


FILES = {"Docs/a.txt": (b"AAAA", 1_000_000_000),
         "Docs/sub/b.txt": (b"BBBB", 1_000_000_000),
         "Docs/other/c.txt": (b"CCCC", 1_000_000_000)}


def _started(fake_drive, local_tree, write_mappings, engine, probe, files=None,
             **extra):
    """Passes until the tree is synced and the probe has nothing left to say."""
    src = local_tree(FILES if files is None else files)
    cfg = write_mappings([_mapping(src / "Docs", **extra)])
    fake_drive.seed_folder(REMOTE + "/Docs")    # the probe needs the folder
    for _ in range(3):
        result = _events(engine, cfg)
        assert result.returncode == 0, result.stdout + result.stderr
    return src, cfg


def _quiet(engine, fake_drive, probe, cfg):
    start, runs = len(fake_drive.calls()), probe.count()
    result = _events(engine, cfg)
    assert result.returncode == 0, result.stdout + result.stderr
    assert _listed(fake_drive, start) == []
    assert _transfers(fake_drive, start) == []
    assert probe.count() == runs + 1          # the stream, read once
    assert probe.runs(runs)[0]["args"][:2] == ["events", "stream"]
    assert "0 change(s) on Proton" in result.stdout
    return result


def _waiting(isolated_home, cfg):
    """{root: number of changes kept for a two-way pass}."""
    path = syncdb.database_path(
        os.path.basename(str(cfg)),
        data_dir=str(isolated_home / ".proton-drive-sync"))
    with syncdb.SyncDB(path) as database:
        return database.twoway_waiting()


# ── No trigger setting ───────────────────────────────────────────────────────


def test_an_old_twoway_trigger_key_is_ignored(
        fake_drive, local_tree, write_mappings, engine, probe):
    src = local_tree(FILES)
    cfg = write_mappings([_mapping(src / "Docs")])
    fake_drive.seed_folder(REMOTE + "/Docs")
    engine.update_settings(twoway_trigger="none")
    result = engine(cfg, full_check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Two-way sync paused" not in result.stdout
    assert probe.count() >= 1
    assert fake_drive.content(REMOTE + "/Docs/a.txt") == b"AAAA"


# ── What a pass looks at ─────────────────────────────────────────────────────


def test_first_run_lists_everything_then_a_quiet_pass_lists_nothing(
        fake_drive, local_tree, write_mappings, engine, probe):
    src = local_tree(FILES)
    cfg = write_mappings([_mapping(src / "Docs")])
    fake_drive.seed_folder(REMOTE + "/Docs")
    result = _events(engine, cfg)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "ℹ  [full-listing] Listing the whole Proton side: nothing is recorded " \
        "yet for this folder" in result.stdout
    assert fake_drive.content(REMOTE + "/Docs/sub/b.txt") == b"BBBB"
    assert probe.count() == 1                 # the stream, read once
    assert _events(engine, cfg).returncode == 0   # the uploads come back
    _quiet(engine, fake_drive, probe, cfg)
    assert _flags(engine.isolated_home, cfg) == []


def test_a_new_mapping_whose_proton_folder_is_missing_creates_it_then_uses_the_probe(
        fake_drive, local_tree, write_mappings, engine, probe):
    src = local_tree(FILES)
    cfg = write_mappings([_mapping(src / "Docs")])
    result = _events(engine, cfg)             # no Proton folder yet
    assert result.returncode == 0, result.stdout + result.stderr
    assert "its folder does not exist yet" in result.stdout
    assert "⏸" not in result.stdout
    assert fake_drive.content(REMOTE + "/Docs/sub/b.txt") == b"BBBB"
    for _ in range(3):                        # now the probe starts and settles
        assert _events(engine, cfg).returncode == 0
    _quiet(engine, fake_drive, probe, cfg)


def test_a_new_mapping_is_ready_at_the_end_of_the_pass_that_creates_its_folder(
        fake_drive, local_tree, write_mappings, engine, probe, isolated_home,
        monkeypatch):
    """The probe is asked about the Proton folder at the start of the pass,
    before the pass creates it: it is asked again at its end, so the mapping
    is ready for real time at once when the stream of its volume is already
    followed (found in production: after priming a new mapping beside the
    others, the count said it was not ready until the next poll)."""
    src = local_tree(dict(FILES, **{"New/n.txt": (b"N", 1_000_000_000)}))
    cfg = write_mappings([_mapping(src / "Docs"), _mapping(src / "New")])
    fake_drive.seed_folder(REMOTE + "/Docs")    # the other mapping's folder
    monkeypatch.setattr("config.DATA_DIR",
                        str(isolated_home / ".proton-drive-sync"))
    result = _events(engine, cfg)             # no folder for « New » yet
    assert result.returncode == 0, result.stdout + result.stderr
    assert "its folder does not exist yet" in result.stdout
    assert fake_drive.content(REMOTE + "/New/n.txt") == b"N"
    assert probe.count() == 2                 # at the start, then at the end
    assert twoway_events.has_state(_mapping(src / "New"), str(cfg))


def test_a_missing_proton_folder_with_history_is_refused_and_noted(
        fake_drive, local_tree, write_mappings, engine, probe):
    src, cfg = _started(fake_drive, local_tree, write_mappings, engine, probe)
    root = REMOTE + "/Docs"

    def gone(state):                          # the folder vanished on Proton
        for path in [p for p in state["nodes"]
                     if p == root or p.startswith(root + "/")]:
            del state["nodes"][path]
    fake_drive._update(gone)
    result = _events(engine, cfg)
    assert result.returncode == 5, result.stdout + result.stderr
    assert "⏸ Two-way sync paused for" not in result.stdout
    assert "[folder-missing]" in result.stdout
    assert "♻ Reset mapping" in result.stdout
    assert '"destinations_missing": 1' in result.stdout
    assert '"deletions_refused": 0' in result.stdout
    assert (src / "Docs" / "sub" / "b.txt").exists()
    import syncdb
    import twoway
    path = syncdb.database_path(os.path.basename(str(cfg)), data_dir=str(
        engine.isolated_home / ".proton-drive-sync"))
    with syncdb.SyncDB(path) as db:
        assert db.get_meta(twoway.needs_reset_key(str(src / "Docs"))) == "1"


def test_a_reset_after_the_proton_folder_vanished_recreates_it(
        fake_drive, local_tree, write_mappings, engine, probe):
    src, cfg = _started(fake_drive, local_tree, write_mappings, engine, probe)
    root = REMOTE + "/Docs"

    def gone(state):
        for path in [p for p in state["nodes"]
                     if p == root or p.startswith(root + "/")]:
            del state["nodes"][path]
    fake_drive._update(gone)
    assert _events(engine, cfg).returncode == 5
    reset = engine(cfg, "--twoway-reset", "--only-source", str(src / "Docs"),
                   full_check=False)
    assert reset.returncode == 0, reset.stdout + reset.stderr
    assert "its folder does not exist yet" in reset.stdout
    assert fake_drive.content(REMOTE + "/Docs/sub/b.txt") == b"BBBB"
    assert (src / "Docs" / "a.txt").read_bytes() == b"AAAA"
    again = _events(engine, cfg)
    assert again.returncode == 0, again.stdout + again.stderr
    assert "[deleted]" not in again.stdout


def test_a_change_on_proton_looks_only_at_its_folder(
        fake_drive, local_tree, write_mappings, engine, probe):
    src, cfg = _started(fake_drive, local_tree, write_mappings, engine, probe)
    fake_drive.seed_file(REMOTE + "/Docs/sub/new.txt", b"NEW")
    start, runs = len(fake_drive.calls()), probe.count()
    result = _events(engine, cfg)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (src / "Docs" / "sub" / "new.txt").read_bytes() == b"NEW"
    assert _listed(fake_drive, start) == [REMOTE + "/Docs", REMOTE + "/Docs/sub"]
    assert len(probe.runs(runs)) == 1         # one read of the stream
    assert "1 change(s) on Proton" in result.stdout
    assert _flags(engine.isolated_home, cfg) == []
    assert _waiting(engine.isolated_home, cfg) == {}
    _quiet(engine, fake_drive, probe, cfg)


def test_a_change_here_looks_only_at_its_folder(
        fake_drive, local_tree, write_mappings, engine, probe):
    src, cfg = _started(fake_drive, local_tree, write_mappings, engine, probe)
    # Quiet first: events caused by our own uploads are read and settled.
    (src / "Docs" / "other" / "fresh.txt").write_bytes(b"FRESH")
    start = len(fake_drive.calls())
    result = _events(engine, cfg)
    assert result.returncode == 0, result.stdout + result.stderr
    assert fake_drive.content(REMOTE + "/Docs/other/fresh.txt") == b"FRESH"
    assert _listed(fake_drive, start) == [
        REMOTE + "/Docs", REMOTE + "/Docs/other"]
    assert _events(engine, cfg).returncode == 0   # reads our own upload back
    _quiet(engine, fake_drive, probe, cfg)


def test_a_changed_file_here_is_found_by_the_local_walk(
        fake_drive, local_tree, write_mappings, engine, probe):
    src, cfg = _started(fake_drive, local_tree, write_mappings, engine, probe)
    local_tree.write("Docs/sub/b.txt", b"BBBBBB", 1_000_000_500)
    start = len(fake_drive.calls())
    assert _events(engine, cfg).returncode == 0
    assert fake_drive.content(REMOTE + "/Docs/sub/b.txt") == b"BBBBBB"
    assert REMOTE + "/Docs/other" not in _listed(fake_drive, start)


def test_a_file_gone_here_is_found_by_the_local_walk(
        fake_drive, local_tree, write_mappings, engine, probe):
    src, cfg = _started(fake_drive, local_tree, write_mappings, engine, probe)
    (src / "Docs" / "sub" / "b.txt").unlink()
    start = len(fake_drive.calls())
    assert _events(engine, cfg).returncode == 0
    assert fake_drive.trashed(REMOTE + "/Docs/sub/b.txt")
    assert REMOTE + "/Docs/other" not in _listed(fake_drive, start)


def test_a_removed_event_only_marks_the_parent_and_the_listing_decides(
        fake_drive, local_tree, write_mappings, engine, probe):
    src, cfg = _started(fake_drive, local_tree, write_mappings, engine, probe)
    fake_drive._update(lambda s: remote_state.trash_tree(
        s, REMOTE + "/Docs/sub/b.txt"))
    start = len(fake_drive.calls())
    result = _events(engine, cfg)
    assert result.returncode == 0, result.stdout + result.stderr
    # The same decision as a full pass: Proton deleted it, --delete is on.
    assert not (src / "Docs" / "sub" / "b.txt").exists()
    assert (src / "Docs" / "a.txt").exists()
    assert _listed(fake_drive, start) == [REMOTE + "/Docs", REMOTE + "/Docs/sub"]


def test_a_removed_event_without_delete_does_not_remove_anything_here(
        fake_drive, local_tree, write_mappings, engine, probe):
    src, cfg = _started(fake_drive, local_tree, write_mappings, engine, probe)
    fake_drive._update(lambda s: remote_state.trash_tree(
        s, REMOTE + "/Docs/sub/b.txt"))
    result = engine(cfg, full_check=False)    # no --delete
    assert result.returncode == 0, result.stdout + result.stderr
    assert (src / "Docs" / "sub" / "b.txt").exists()


def test_excluded_names_never_count_as_a_change(
        fake_drive, local_tree, write_mappings, engine, probe):
    src = local_tree(FILES)
    cfg = write_mappings([_mapping(src / "Docs")],
                         exclusions={"names": ["skip.tmp"]})
    fake_drive.seed_folder(REMOTE + "/Docs")
    for _ in range(3):
        assert _events(engine, cfg).returncode == 0
    fake_drive.seed_file(REMOTE + "/Docs/sub/skip.tmp", b"JUNK")
    start = len(fake_drive.calls())
    result = _events(engine, cfg)
    assert result.returncode == 0, result.stdout + result.stderr
    assert not (src / "Docs" / "sub" / "skip.tmp").exists()
    assert _listed(fake_drive, start) == []
    assert _transfers(fake_drive, start) == []


def test_a_new_folder_on_proton_is_listed_with_what_it_holds(
        fake_drive, local_tree, write_mappings, engine, probe):
    src, cfg = _started(fake_drive, local_tree, write_mappings, engine, probe)
    fake_drive.seed_file(REMOTE + "/Docs/fresh/deep/x.txt", b"X")
    assert _events(engine, cfg).returncode == 0
    assert (src / "Docs" / "fresh" / "deep" / "x.txt").read_bytes() == b"X"


# ── Moves by event ───────────────────────────────────────────────────────────


def test_a_file_moved_on_proton_is_moved_here_without_a_transfer(
        fake_drive, local_tree, write_mappings, engine, probe, isolated_home):
    src, cfg = _started(fake_drive, local_tree, write_mappings, engine, probe)
    before, _folders = _rows(isolated_home, cfg)
    row = before[str(src / "Docs" / "a.txt")]

    def mutate(state):
        remote_state.ensure_folders(state, REMOTE + "/Docs/sub/a.txt")
        remote_state.relocate(state, REMOTE + "/Docs/a.txt",
                              REMOTE + "/Docs/sub/a.txt")
    fake_drive._update(mutate)
    start = len(fake_drive.calls())
    result = _events(engine, cfg)
    assert result.returncode == 0, result.stdout + result.stderr
    assert _transfers(fake_drive, start) == []
    assert not (src / "Docs" / "a.txt").exists()
    assert (src / "Docs" / "sub" / "a.txt").read_bytes() == b"AAAA"
    after, _folders = _rows(isolated_home, cfg)
    assert after[str(src / "Docs" / "sub" / "a.txt")]["remote_node_id"] == \
        row["remote_node_id"]
    assert "[moved]" in result.stdout


def test_a_file_sent_again_here_then_moved_on_proton_is_moved_without_a_transfer(
        fake_drive, local_tree, write_mappings, engine, probe, isolated_home,
        monkeypatch):
    """« Replace » gives the sent file a new id on Proton: the row takes it
    from the listing made after the send, and the move is recognised."""
    monkeypatch.setenv("FAKE_PROBE_REMOVED_FIRST", "1")
    src, cfg = _started(fake_drive, local_tree, write_mappings, engine, probe)
    local_tree.write("Docs/a.txt", b"A NEW TEXT", 1_000_000_500)
    result = _events(engine, cfg)
    assert result.returncode == 0, result.stdout + result.stderr
    new_uid = fake_drive._load()["nodes"][REMOTE + "/Docs/a.txt"]["uid"]
    rows, _folders = _rows(isolated_home, cfg)
    assert rows[str(src / "Docs" / "a.txt")]["remote_node_id"] == new_uid

    def mutate(state):
        remote_state.ensure_folders(state, REMOTE + "/Docs/sub/a.txt")
        remote_state.relocate(state, REMOTE + "/Docs/a.txt",
                              REMOTE + "/Docs/sub/a.txt")
    fake_drive._update(mutate)
    start = len(fake_drive.calls())
    result = _events(engine, cfg)
    assert result.returncode == 0, result.stdout + result.stderr
    assert _transfers(fake_drive, start) == []
    assert not (src / "Docs" / "a.txt").exists()
    assert (src / "Docs" / "sub" / "a.txt").read_bytes() == b"A NEW TEXT"


def test_a_file_moved_from_another_folder_into_a_new_folder_is_not_downloaded(
        fake_drive, local_tree, write_mappings, engine, probe, isolated_home):
    src, cfg = _started(fake_drive, local_tree, write_mappings, engine, probe)
    before, _folders = _rows(isolated_home, cfg)
    row = before[str(src / "Docs" / "other" / "c.txt")]

    def mutate(state):
        remote_state.ensure_folders(state, REMOTE + "/Docs/n1/n2/c.txt")
        remote_state.relocate(state, REMOTE + "/Docs/other/c.txt",
                              REMOTE + "/Docs/n1/n2/c.txt")
    fake_drive._update(mutate)
    start = len(fake_drive.calls())
    result = _events(engine, cfg)
    assert result.returncode == 0, result.stdout + result.stderr
    assert _transfers(fake_drive, start) == []
    assert not (src / "Docs" / "other" / "c.txt").exists()
    assert (src / "Docs" / "n1" / "n2" / "c.txt").read_bytes() == b"CCCC"
    after, _folders = _rows(isolated_home, cfg)
    assert after[str(src / "Docs" / "n1" / "n2" / "c.txt")][
        "remote_node_id"] == row["remote_node_id"]
    assert "[moved]" in result.stdout
    assert "[deleted]" not in result.stdout
    _quiet(engine, fake_drive, probe, cfg)


def test_a_folder_moved_on_proton_is_moved_here_with_what_it_holds(
        fake_drive, local_tree, write_mappings, engine, probe, isolated_home):
    src, cfg = _started(fake_drive, local_tree, write_mappings, engine, probe)

    def mutate(state):
        remote_state.relocate(state, REMOTE + "/Docs/other",
                              REMOTE + "/Docs/renamed")
    fake_drive._update(mutate)
    start = len(fake_drive.calls())
    result = _events(engine, cfg)
    assert result.returncode == 0, result.stdout + result.stderr
    assert _transfers(fake_drive, start) == []
    assert not (src / "Docs" / "other").exists()
    assert (src / "Docs" / "renamed" / "c.txt").read_bytes() == b"CCCC"


def test_a_moved_file_with_other_content_is_left_to_the_normal_pass(
        fake_drive, local_tree, write_mappings, engine, probe):
    src, cfg = _started(fake_drive, local_tree, write_mappings, engine, probe)

    def mutate(state):
        remote_state.relocate(state, REMOTE + "/Docs/a.txt",
                              REMOTE + "/Docs/sub/a.txt")
        remote_state.store_file(state, REMOTE + "/Docs/sub/a.txt", b"CHANGED",
                                1_000_000_900)
    fake_drive._update(mutate)
    result = _events(engine, cfg)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (src / "Docs" / "sub" / "a.txt").read_bytes() == b"CHANGED"


# ── Nothing lost ─────────────────────────────────────────────────────────────


def test_a_lost_mount_scans_nothing_and_does_not_acknowledge(
        fake_drive, local_tree, write_mappings, engine, probe, monkeypatch):
    src, cfg = _started(fake_drive, local_tree, write_mappings, engine, probe)
    fake_drive.seed_file(REMOTE + "/Docs/sub/new.txt", b"NEW")
    monkeypatch.setenv(
        "ENGINE_TEST_PATCH",
        "proton_sync._delete_guard_ok = lambda *a, **k: (False, 'mount gone')")
    start, runs = len(fake_drive.calls()), probe.count()
    result = _events(engine, cfg)
    assert "mount check failed" in result.stdout
    assert "The changes on Proton wait for the next pass." in result.stdout
    assert result.returncode != 0
    assert _listed(fake_drive, start) == []
    assert _transfers(fake_drive, start) == []
    assert not (src / "Docs" / "sub" / "new.txt").exists()
    assert len(probe.runs(runs)) == 1
    assert sum(_waiting(engine.isolated_home, cfg).values()) == 1   # kept
    monkeypatch.delenv("ENGINE_TEST_PATCH")
    assert _events(engine, cfg).returncode == 0         # applied now
    assert (src / "Docs" / "sub" / "new.txt").read_bytes() == b"NEW"
    assert _waiting(engine.isolated_home, cfg) == {}


@pytest.mark.parametrize("fault, words", [
    ("fail", "it failed"),
    ("nosession", "auth login"),
])
def test_a_failing_probe_pauses_the_mapping_and_lists_nothing(
        fake_drive, local_tree, write_mappings, engine, probe, monkeypatch,
        isolated_home, fault, words):
    src, cfg = _started(fake_drive, local_tree, write_mappings, engine, probe)
    fake_drive.seed_file(REMOTE + "/Docs/sub/new.txt", b"NEW")
    monkeypatch.setenv("FAKE_PROBE_FAULT", fault)
    start, runs = len(fake_drive.calls()), probe.count()
    result = _events(engine, cfg)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "⏸ Two-way sync paused for" in result.stdout
    assert "the events probe could not be used" in result.stdout
    assert words in result.stdout
    assert "\"twoway_paused\": 1" in result.stdout
    assert not (src / "Docs" / "sub" / "new.txt").exists()
    assert _listed(fake_drive, start) == []                      # no listing
    assert len(probe.runs(runs)) == 1           # bookmark not moved
    monkeypatch.delenv("FAKE_PROBE_FAULT")                       # tried again
    result = _events(engine, cfg)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (src / "Docs" / "sub" / "new.txt").read_bytes() == b"NEW"


def test_a_missing_probe_pauses_the_mapping(
        fake_drive, local_tree, write_mappings, engine, probe, monkeypatch):
    src, cfg = _started(fake_drive, local_tree, write_mappings, engine, probe)
    fake_drive.seed_file(REMOTE + "/Docs/sub/new.txt", b"NEW")
    _without_probe(monkeypatch, probe)
    start = len(fake_drive.calls())
    result = _events(engine, cfg)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "⏸ Two-way sync paused for" in result.stdout
    assert "was not found" in result.stdout
    assert not (src / "Docs" / "sub" / "new.txt").exists()
    assert _listed(fake_drive, start) == []


def test_a_full_check_with_a_failing_probe_still_lists_everything(
        fake_drive, local_tree, write_mappings, engine, probe, monkeypatch):
    src, cfg = _started(fake_drive, local_tree, write_mappings, engine, probe)
    fake_drive.seed_file(REMOTE + "/Docs/sub/new.txt", b"NEW")
    monkeypatch.setenv("FAKE_PROBE_FAULT", "fail")
    start = len(fake_drive.calls())
    result = engine(cfg, "--delete")                 # --twoway-full-check
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Two-way sync paused" not in result.stdout
    assert "⚠  [full-listing] The events probe could not be used" in result.stdout
    assert (src / "Docs" / "sub" / "new.txt").read_bytes() == b"NEW"
    assert REMOTE + "/Docs/other" in _listed(fake_drive, start)


def test_the_watched_folder_trashed_is_refused_and_loses_nothing(
        fake_drive, local_tree, write_mappings, engine, probe):
    """The probe finds the mapping's own folder in the trash: the mapping is
    refused and noted for a reset (♻), with the ways out on the line, on this
    pass and the next; it is never reconciled against an empty Proton side."""
    src, cfg = _started(fake_drive, local_tree, write_mappings, engine, probe)
    fake_drive._update(lambda s: remote_state.trash_tree(s, REMOTE + "/Docs"))
    for _run in range(2):
        start = len(fake_drive.calls())
        result = _events(engine, cfg)
        assert "[folder-missing]" in result.stdout, result.stdout
        assert "is in the Proton trash" in result.stdout
        assert "Nothing was changed, here or on Proton." in result.stdout
        assert "\u23f8 Two-way sync paused" not in result.stdout
        # Counted as for a one-way mapping: one finding, one name.
        assert '"destinations_missing": 1' in result.stdout
        assert '"deletions_refused": 0' in result.stdout
        assert (src / "Docs" / "a.txt").read_bytes() == b"AAAA"
        assert (src / "Docs" / "sub" / "b.txt").exists()
        assert _verbs(fake_drive, start, "trash") == []
        assert _verbs(fake_drive, start, "upload") == []
    import syncdb
    import twoway
    path = syncdb.database_path(os.path.basename(str(cfg)), data_dir=str(
        engine.isolated_home / ".proton-drive-sync"))
    with syncdb.SyncDB(path) as db:
        assert db.get_meta(twoway.needs_reset_key(str(src / "Docs"))) == "1"


def test_a_parent_of_the_watched_folder_trashed_is_refused(
        fake_drive, local_tree, write_mappings, engine, probe):
    """No event touches the watched folder when a parent goes to the trash:
    the probe checks its place on every run all the same."""
    src, cfg = _started(fake_drive, local_tree, write_mappings, engine, probe)
    fake_drive._update(lambda s: remote_state.trash_tree(s, REMOTE))
    start = len(fake_drive.calls())
    result = _events(engine, cfg)
    assert "[folder-missing]" in result.stdout, result.stdout
    assert "(itself or a folder above it)" in result.stdout
    assert _transfers(fake_drive, start) == []
    assert (src / "Docs" / "a.txt").exists()


def test_restored_from_the_trash_the_reset_note_goes(
        fake_drive, local_tree, write_mappings, engine, probe):
    src, cfg = _started(fake_drive, local_tree, write_mappings, engine, probe)
    fake_drive._update(lambda s: remote_state.trash_tree(s, REMOTE))
    assert "[folder-missing]" in _events(engine, cfg).stdout

    def untrash(state):
        for path, node in state["nodes"].items():
            if path == REMOTE or path.startswith(REMOTE + "/"):
                node["trashed"] = False
    fake_drive._update(untrash)
    result = _events(engine, cfg)
    assert result.returncode == 0, result.stdout
    import syncdb
    import twoway
    path = syncdb.database_path(os.path.basename(str(cfg)), data_dir=str(
        engine.isolated_home / ".proton-drive-sync"))
    with syncdb.SyncDB(path) as db:
        assert db.get_meta(twoway.needs_reset_key(str(src / "Docs"))) is None


def test_a_renamed_parent_names_the_new_place(
        fake_drive, local_tree, write_mappings, engine, probe):
    src, cfg = _started(fake_drive, local_tree, write_mappings, engine, probe)
    fake_drive._update(lambda s: remote_state.relocate(
        s, REMOTE, "/my-files/Renamed"))
    start = len(fake_drive.calls())
    result = _events(engine, cfg)
    assert "it is now /my-files/Renamed/Docs" in result.stdout, result.stdout
    assert "set the destination of this mapping to /my-files/Renamed" \
        in result.stdout
    assert _transfers(fake_drive, start) == []
    assert (src / "Docs" / "a.txt").exists()


def test_a_crash_after_the_stream_was_read_loses_nothing(
        fake_drive, local_tree, write_mappings, engine, probe, monkeypatch,
        isolated_home):
    """The stream is applied and its bookmark moved at the start of the pass;
    the change waits in the database until a pass of the mapping completes,
    so a pass killed in between loses nothing."""
    src, cfg = _started(fake_drive, local_tree, write_mappings, engine, probe)
    fake_drive.seed_file(REMOTE + "/Docs/sub/new.txt", b"NEW")
    monkeypatch.setenv("ENGINE_TEST_PATCH", (
        "import os, signal\n"
        "def _die(*a, **k):\n"
        "    os.kill(os.getpid(), signal.SIGKILL)\n"
        "twoway._sync_dir = _die\n"))
    result = _events(engine, cfg)
    assert result.returncode != 0                     # the engine was killed
    assert sum(_waiting(isolated_home, cfg).values()) == 1
    monkeypatch.delenv("ENGINE_TEST_PATCH")
    result = _events(engine, cfg)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (src / "Docs" / "sub" / "new.txt").read_bytes() == b"NEW"
    assert _waiting(isolated_home, cfg) == {}
    _quiet(engine, fake_drive, probe, cfg)


def test_a_crash_before_any_pass_work_is_done_is_read_again(
        fake_drive, local_tree, write_mappings, engine, probe, monkeypatch):
    src, cfg = _started(fake_drive, local_tree, write_mappings, engine, probe)
    fake_drive.seed_file(REMOTE + "/Docs/sub/new.txt", b"NEW")
    monkeypatch.setenv("ENGINE_TEST_PATCH", (
        "import os, signal\n"
        "_real = twoway._sync_dir\n"
        "def _die(*a, **k):\n"
        "    os.kill(os.getpid(), signal.SIGKILL)\n"
        "twoway._sync_dir = _die\n"))
    runs = probe.count()
    result = _events(engine, cfg)
    assert result.returncode != 0
    assert len(probe.runs(runs)) == 1                 # only the --keep read
    monkeypatch.delenv("ENGINE_TEST_PATCH")
    assert _events(engine, cfg).returncode == 0
    assert (src / "Docs" / "sub" / "new.txt").read_bytes() == b"NEW"


def test_a_change_arriving_during_the_pass_is_applied_on_the_next_one(
        fake_drive, local_tree, write_mappings, engine, probe, monkeypatch,
        tmp_path, isolated_home):
    """The stream is read once, at the start of the pass: what arrives on
    Proton while it runs comes with the next read."""
    src, cfg = _started(fake_drive, local_tree, write_mappings, engine, probe)
    fake_drive.seed_file(REMOTE + "/Docs/sub/first.txt", b"ONE")
    monkeypatch.setenv("ENGINE_TEST_PATCH", (
        "import os, sys\n"
        "sys.path.insert(0, %r)\n"
        "import remote_state\n"
        "_real = twoway.sync_mapping\n"
        "def _late(*a, **k):\n"
        "    done = _real(*a, **k)\n"
        "    state = remote_state.load(os.environ['FAKE_PROTON_STATE'])\n"
        "    remote_state.store_file(state, %r, b'LATE', 1_000_000_000)\n"
        "    remote_state.assign_uids(state)\n"
        "    remote_state.save(os.environ['FAKE_PROTON_STATE'], state)\n"
        "    return done\n"
        "twoway.sync_mapping = _late\n") % (
            FAKES, REMOTE + "/Docs/other/late.txt"))
    result = _events(engine, cfg)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (src / "Docs" / "sub" / "first.txt").read_bytes() == b"ONE"
    assert not (src / "Docs" / "other" / "late.txt").exists()
    monkeypatch.delenv("ENGINE_TEST_PATCH")
    result = _events(engine, cfg)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (src / "Docs" / "other" / "late.txt").read_bytes() == b"LATE"
    assert _flags(isolated_home, cfg) == []
    _quiet(engine, fake_drive, probe, cfg)


def test_a_full_check_lists_everything_and_applies_the_changes(
        fake_drive, local_tree, write_mappings, engine, probe):
    src, cfg = _started(fake_drive, local_tree, write_mappings, engine, probe)
    fake_drive.seed_file(REMOTE + "/Docs/sub/new.txt", b"NEW")
    start, runs = len(fake_drive.calls()), probe.count()
    result = engine(cfg, "--delete")                 # --twoway-full-check
    assert result.returncode == 0, result.stdout + result.stderr
    assert "a full check was asked for" in result.stdout
    assert REMOTE + "/Docs/other" in _listed(fake_drive, start)
    assert (src / "Docs" / "sub" / "new.txt").read_bytes() == b"NEW"
    assert len(probe.runs(runs)) == 1
    assert _waiting(engine.isolated_home, cfg) == {}
    assert _events(engine, cfg).returncode == 0   # our own download? none
    _quiet(engine, fake_drive, probe, cfg)


def test_a_dry_run_does_not_call_the_probe_and_writes_no_data_folder(
        fake_drive, local_tree, write_mappings, engine, probe, isolated_home):
    src = local_tree(FILES)
    cfg = write_mappings([_mapping(src / "Docs")])
    fake_drive.seed_folder(REMOTE + "/Docs")
    result = _events(engine, cfg, "--dry-run")      # folders missing: exit 5, as before
    assert "ℹ  [events] Listing the whole Proton side: a dry run does not " \
        "use the events probe" in result.stdout
    assert probe.count() == 0
    assert not (isolated_home / ".proton-drive-sync" / "events-shared").exists()
    assert _flags(isolated_home, cfg) == []
    assert "a.txt" not in fake_drive.listing(REMOTE + "/Docs")   # nothing applied
    # The first real pass still lists everything.
    result = _events(engine, cfg)
    assert "nothing is recorded yet for this folder" in result.stdout


# ── Two mappings ─────────────────────────────────────────────────────────────


def test_the_mappings_of_a_file_share_one_probe_run_and_one_data_folder(
        fake_drive, local_tree, write_mappings, engine, probe, tmp_path):
    one = local_tree({"One/a.txt": (b"A", 1_000_000_000)})
    other = tmp_path / "src2"
    other.mkdir()
    (other / "Two").mkdir()
    (other / "Two" / "b.txt").write_bytes(b"B")
    cfg = write_mappings([_mapping(one / "One"), _mapping(other / "Two")])
    fake_drive.seed_folder(REMOTE + "/One")
    fake_drive.seed_folder(REMOTE + "/Two")
    for _ in range(3):
        result = _events(engine, cfg)
        assert result.returncode == 0, result.stdout + result.stderr
    dirs = {run["data_dir"] for run in probe.runs()}
    assert len(dirs) == 1
    assert fake_drive.content(REMOTE + "/One/a.txt") == b"A"
    assert fake_drive.content(REMOTE + "/Two/b.txt") == b"B"
    assert probe.count() == 3                 # one read of the stream per pass
    for run in probe.runs():
        assert run["args"][:2] == ["events", "stream"]
        assert [r["path"] for r in run["request"]["roots"]] == [
            REMOTE + "/One", REMOTE + "/Two"]


def test_another_mappings_file_gets_another_data_folder(
        fake_drive, local_tree, write_mappings, engine, probe, tmp_path):
    src = local_tree({"One/a.txt": (b"A", 1_000_000_000)})
    fake_drive.seed_folder(REMOTE + "/One")
    first = write_mappings([_mapping(src / "One")])
    second = tmp_path / "other-mappings.json"
    second.write_text(first.read_text(encoding="utf-8"), encoding="utf-8")
    assert _events(engine, first).returncode == 0
    assert _events(engine, second).returncode == 0
    assert len({run["data_dir"] for run in probe.runs()}) == 2


# ── The changes, from the event stream ──────────────────────────────────────


_SPY_CHANGES = (
    "_real = twoway.sync_mapping\n"
    "def _spy(*a, **k):\n"
    "    print('CHANGES', sorted((c['action'], c['path'])\n"
    "                            for c in (k.get('changes') or [])))\n"
    "    return _real(*a, **k)\n"
    "twoway.sync_mapping = _spy\n")


def test_a_new_version_with_the_same_content_is_revised_not_modified(
        fake_drive, local_tree, write_mappings, engine, probe, monkeypatch):
    """The rule the probe applied with its own map: the SHA-1 decides; the
    same content in a new version is "revised", nothing to fetch."""
    src, cfg = _started(fake_drive, local_tree, write_mappings, engine, probe)

    def again(state):                       # a new version, same bytes
        node = state["nodes"][REMOTE + "/Docs/a.txt"]
        node["revisions"] = (node.get("revisions") or 1) + 1
    fake_drive._update(again)
    monkeypatch.setenv("ENGINE_TEST_PATCH", _SPY_CHANGES)
    start = len(fake_drive.calls())
    result = _events(engine, cfg)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "CHANGES [('revised', 'a.txt')]" in result.stdout
    assert _transfers(fake_drive, start) == []


def test_a_changed_file_on_proton_is_modified(
        fake_drive, local_tree, write_mappings, engine, probe, monkeypatch):
    src, cfg = _started(fake_drive, local_tree, write_mappings, engine, probe)
    fake_drive.seed_file(REMOTE + "/Docs/a.txt", b"NEWER", mtime=1_500_000_000)
    monkeypatch.setenv("ENGINE_TEST_PATCH", _SPY_CHANGES)
    result = _events(engine, cfg)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "CHANGES [('modified', 'a.txt')]" in result.stdout
    assert (src / "Docs" / "a.txt").read_bytes() == b"NEWER"


def test_a_restricted_pass_keeps_the_changes_of_the_others(
        fake_drive, local_tree, write_mappings, engine, probe, tmp_path,
        isolated_home):
    """The stream is read for every mapping of the file: a pass restricted to
    one mapping moves the bookmark for all, and the others find their changes
    waiting in the database."""
    one = local_tree({"One/a.txt": (b"A", 1_000_000_000)})
    other = tmp_path / "src2"
    (other / "Two").mkdir(parents=True)
    (other / "Two" / "b.txt").write_bytes(b"B")
    cfg = write_mappings([_mapping(one / "One"), _mapping(other / "Two")])
    fake_drive.seed_folder(REMOTE + "/One")
    fake_drive.seed_folder(REMOTE + "/Two")
    for _ in range(3):
        assert _events(engine, cfg).returncode == 0
    fake_drive.seed_file(REMOTE + "/Two/new.txt", b"NEW")
    result = _events(engine, cfg, "--only-source", str(one / "One"))
    assert result.returncode == 0, result.stdout + result.stderr
    assert not (other / "Two" / "new.txt").exists()
    assert _waiting(isolated_home, cfg) == {REMOTE + "/Two": 1}
    result = _events(engine, cfg)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (other / "Two" / "new.txt").read_bytes() == b"NEW"
    assert _waiting(isolated_home, cfg) == {}


def test_a_folder_created_on_proton_is_known_in_full_without_a_listing(
        fake_drive, local_tree, write_mappings, engine, probe, monkeypatch,
        isolated_home):
    """A folder the stream saw created is complete from then on: the picture
    stays complete, and the next pass looks at it only."""
    src, cfg = _started(fake_drive, local_tree, write_mappings, engine, probe)
    fake_drive.seed_file(REMOTE + "/Docs/fresh/x.txt", b"X")
    start = len(fake_drive.calls())
    result = _events(engine, cfg)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Listing the whole Proton side" not in result.stdout
    assert (src / "Docs" / "fresh" / "x.txt").read_bytes() == b"X"
    assert REMOTE + "/Docs/other" not in _listed(fake_drive, start)
    monkeypatch.setattr("config.DATA_DIR",
                        str(isolated_home / ".proton-drive-sync"))
    assert twoway_events.has_state(_mapping(src / "Docs"), str(cfg))


def test_an_excluded_folder_on_proton_does_not_keep_the_picture_incomplete(
        fake_drive, local_tree, write_mappings, engine, probe):
    """A folder whose name is excluded is never listed by a pass: it does not
    make every pass list the whole Proton side."""
    fake_drive.seed_file(REMOTE + "/Docs/node_modules/x.js", b"X")
    src, cfg = _started(fake_drive, local_tree, write_mappings, engine, probe,
                        exclusions={"names": ["node_modules"], "patterns": []})
    _quiet(engine, fake_drive, probe, cfg)
    assert not (src / "Docs" / "node_modules").exists()


# ── Review fixes ─────────────────────────────────────────────────────────────

_FAIL_ONE_LISTING = (
    "_real = proton_sync.get_remote_listing\n"
    "def _listing(path, verbose=False):\n"
    "    if path.endswith('/Docs/sub'):\n"
    "        return proton_sync.RemoteListing(ok=False, error='boom')\n"
    "    return _real(path, verbose)\n"
    "proton_sync.get_remote_listing = _listing\n")


def test_a_first_listing_that_stops_halfway_is_not_forgotten(
        fake_drive, local_tree, write_mappings, engine, probe, monkeypatch,
        isolated_home):
    src = local_tree(FILES)
    cfg = write_mappings([_mapping(src / "Docs")])
    fake_drive.seed_file(REMOTE + "/Docs/sub/missed.txt", b"MISSED")
    monkeypatch.setenv("ENGINE_TEST_PATCH", _FAIL_ONE_LISTING)
    result = _events(engine, cfg)          # the first listing fails halfway
    assert "nothing is recorded yet for this folder" in result.stdout
    assert not (src / "Docs" / "sub" / "missed.txt").exists()
    assert len(_flags(isolated_home, cfg)) == 1
    monkeypatch.delenv("ENGINE_TEST_PATCH")
    start = len(fake_drive.calls())
    result = _events(engine, cfg)
    assert ("the previous listing of the whole Proton side did not finish"
            in result.stdout)
    assert (src / "Docs" / "sub" / "missed.txt").read_bytes() == b"MISSED"
    assert REMOTE + "/Docs/other" in _listed(fake_drive, start)
    assert _flags(isolated_home, cfg) == []


def test_a_mapping_without_rows_gets_a_full_listing(
        fake_drive, local_tree, write_mappings, engine, probe, isolated_home):
    src, cfg = _started(fake_drive, local_tree, write_mappings, engine, probe)
    fake_drive.seed_file(REMOTE + "/Docs/sub/early.txt", b"EARLY")
    for path in isolated_home.rglob("*.sync.sqlite*"):        # the database is wiped
        path.unlink()
    runs = probe.count()
    start = len(fake_drive.calls())
    result = _events(engine, cfg)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "nothing is recorded yet for this folder" in result.stdout
    assert REMOTE + "/Docs/other" in _listed(fake_drive, start)
    assert (src / "Docs" / "sub" / "early.txt").read_bytes() == b"EARLY"
    assert len(probe.runs(runs)) >= 1


def test_a_lost_thread_means_a_full_listing(
        fake_drive, local_tree, write_mappings, engine, probe, monkeypatch):
    """Proton asks to read everything again (tree_refresh): the picture is
    no longer complete, and the next pass lists the whole Proton side."""
    src, cfg = _started(fake_drive, local_tree, write_mappings, engine, probe)
    monkeypatch.setenv("FAKE_PROBE_STREAM_REFRESH", "1")
    start = len(fake_drive.calls())
    result = _events(engine, cfg)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Proton asked to read everything again" in result.stdout
    assert "the picture of its Proton folder is not complete" in result.stdout
    assert REMOTE + "/Docs/other" in _listed(fake_drive, start)
    monkeypatch.delenv("FAKE_PROBE_STREAM_REFRESH")
    _quiet(engine, fake_drive, probe, cfg)


def test_a_deletion_waiting_without_delete_keeps_only_its_folder_in_view(
        fake_drive, local_tree, write_mappings, engine, probe, isolated_home):
    src, cfg = _started(fake_drive, local_tree, write_mappings, engine, probe)
    fake_drive._update(lambda s: remote_state.trash_tree(
        s, REMOTE + "/Docs/sub/b.txt"))
    runs = probe.count()
    result = engine(cfg, full_check=False)            # no --delete
    assert result.returncode == 0, result.stdout + result.stderr
    assert "[kept]" in result.stdout
    assert "A deletion is waiting" in result.stdout
    assert (src / "Docs" / "sub" / "b.txt").exists()
    assert len(probe.runs(runs)) == 1
    assert _waiting(isolated_home, cfg) == {}            # applied (kept here)
    assert list(_meta(isolated_home, cfg, "events_waiting:").values()) == [
        '["sub"]']
    assert _flags(isolated_home, cfg) == []
    # No new event, still no --delete: only the held folder is listed.
    for _ in range(2):
        start = len(fake_drive.calls())
        result = engine(cfg, full_check=False)
        assert result.returncode == 0, result.stdout + result.stderr
        assert _listed(fake_drive, start) == [REMOTE + "/Docs", REMOTE + "/Docs/sub"]
        assert (src / "Docs" / "sub" / "b.txt").exists()
    # A --delete pass applies it, and the next pass is quiet again.
    result = _events(engine, cfg)
    assert result.returncode == 0, result.stdout + result.stderr
    assert not (src / "Docs" / "sub" / "b.txt").exists()
    assert _meta(isolated_home, cfg, "events_waiting:") == {}
    _quiet(engine, fake_drive, probe, cfg)


def test_a_deletion_waiting_in_a_full_listing_clears_the_flag_and_keeps_its_folder(
        fake_drive, local_tree, write_mappings, engine, probe, isolated_home):
    src, cfg = _started(fake_drive, local_tree, write_mappings, engine, probe)
    fake_drive._update(lambda s: remote_state.trash_tree(
        s, REMOTE + "/Docs/sub/b.txt"))
    result = engine(cfg)                    # full check, no --delete
    assert result.returncode == 0, result.stdout + result.stderr
    assert "A deletion is waiting" in result.stdout
    assert (src / "Docs" / "sub" / "b.txt").exists()
    assert _flags(isolated_home, cfg) == []
    assert list(_meta(isolated_home, cfg, "events_waiting:").values()) == [
        '["sub"]']
    start = len(fake_drive.calls())
    result = engine(cfg, full_check=False)  # scoped: the held folder only
    assert result.returncode == 0, result.stdout + result.stderr
    assert REMOTE + "/Docs/other" not in _listed(fake_drive, start)
    assert REMOTE + "/Docs/sub" in _listed(fake_drive, start)
    result = _events(engine, cfg)           # --delete applies it
    assert not (src / "Docs" / "sub" / "b.txt").exists()
    assert _meta(isolated_home, cfg, "events_waiting:") == {}


# ── Local side ───────────────────────────────────────────────────────────────


def test_a_local_rename_is_renamed_on_proton_without_a_transfer(
        fake_drive, local_tree, write_mappings, engine, probe, isolated_home):
    src, cfg = _started(fake_drive, local_tree, write_mappings, engine, probe)
    os.rename(src / "Docs" / "sub" / "b.txt", src / "Docs" / "sub" / "bb.txt")
    start = len(fake_drive.calls())
    result = _events(engine, cfg)
    assert result.returncode == 0, result.stdout + result.stderr
    assert _transfers(fake_drive, start) == []
    assert len(_verbs(fake_drive, start, "rename")) == 1
    assert fake_drive.content(REMOTE + "/Docs/sub/bb.txt") == b"BBBB"
    assert REMOTE + "/Docs/other" not in _listed(fake_drive, start)


def test_a_local_rename_onto_a_name_taken_on_proton_makes_no_rename_call(
        fake_drive, local_tree, write_mappings, engine, probe):
    src, cfg = _started(fake_drive, local_tree, write_mappings, engine, probe)
    fake_drive.seed_file(REMOTE + "/Docs/sub/taken.txt", b"THEIRS")
    os.rename(src / "Docs" / "sub" / "b.txt", src / "Docs" / "sub" / "taken.txt")
    start = len(fake_drive.calls())
    result = _events(engine, cfg)
    assert result.returncode == 0, result.stdout + result.stderr
    assert _verbs(fake_drive, start, "rename", "move") == []
    assert fake_drive.content(REMOTE + "/Docs/sub/taken.txt") == b"THEIRS"
    names = sorted(os.listdir(src / "Docs" / "sub"))
    assert any("proton conflict" in n for n in names), names


def test_a_symlinked_file_does_not_make_every_pass_dirty(
        fake_drive, local_tree, write_mappings, engine, probe, tmp_path):
    target = tmp_path / "elsewhere.txt"
    target.write_bytes(b"LINKED")
    os.utime(target, (1_000_000_000, 1_000_000_000))
    src = local_tree(FILES)
    os.symlink(target, src / "Docs" / "sub" / "link.txt")
    cfg = write_mappings([_mapping(src / "Docs")])
    for _ in range(3):
        assert _events(engine, cfg).returncode == 0
    _quiet(engine, fake_drive, probe, cfg)


def test_a_local_deletion_without_delete_says_it_will_be_restored(
        fake_drive, local_tree, write_mappings, engine, probe, isolated_home):
    src, cfg = _started(fake_drive, local_tree, write_mappings, engine, probe)
    os.remove(src / "Docs" / "sub" / "b.txt")
    first = engine(cfg, full_check=False)                 # no --delete
    assert first.returncode == 0, first.stdout + first.stderr
    assert "A deletion is waiting" not in first.stdout, first.stdout
    # Said at once, on the pass that sees the deletion, not only on the next.
    now = "deleted here, but deletions are off; it stays on Proton"
    assert first.stdout.count(now) == 1, first.stdout
    assert "b.txt" in [l for l in first.stdout.splitlines() if now in l][0]
    assert _meta(isolated_home, cfg, "events_waiting:") == {}
    second = engine(cfg, full_check=False)
    assert second.returncode == 0, second.stdout + second.stderr
    line = "deleted here, but deletions are off for this pass"
    assert line in second.stdout, second.stdout
    assert "[download]" in second.stdout, second.stdout
    assert second.stdout.index(line) < second.stdout.index("[download]")
    assert (src / "Docs" / "sub" / "b.txt").exists()
    assert not fake_drive.trashed(REMOTE + "/Docs/sub/b.txt")
    _quiet(engine, fake_drive, probe, cfg)


def test_a_local_folder_deletion_without_delete_says_it_will_be_restored(
        fake_drive, local_tree, write_mappings, engine, probe, isolated_home):
    src, cfg = _started(fake_drive, local_tree, write_mappings, engine, probe)
    shutil.rmtree(src / "Docs" / "sub")
    first = engine(cfg, full_check=False)                 # no --delete
    assert first.returncode == 0, first.stdout + first.stderr
    assert "deleted here, but deletions are off for this pass" in first.stdout
    assert "A deletion is waiting" not in first.stdout, first.stdout
    # The folder comes back with what it held, in the same pass, and the
    # line comes once, for the folder, before its downloads.
    assert (src / "Docs" / "sub" / "b.txt").exists()
    assert first.stdout.count("deletions are off for this pass") == 1
    assert (first.stdout.index("deletions are off for this pass")
            < first.stdout.index("[download]"))
    assert not fake_drive.trashed(REMOTE + "/Docs/sub")
    _quiet(engine, fake_drive, probe, cfg)


# ── The SHA1 check on record (✅✅) ──────────────────────────────────────────


def _verified(isolated_home):
    import cache_on_disk
    data = cache_on_disk.read(isolated_home, "mappings.json") or {}
    return data.get("__meta__", {}).get("sha1_verified", {})


def test_a_full_listing_notes_the_sha1_check(
        fake_drive, local_tree, write_mappings, engine, probe):
    src, cfg = _started(fake_drive, local_tree, write_mappings, engine, probe)
    # The first pass of the mapping listed everything: already on record.
    first = _verified(engine.isolated_home)[str(src / "Docs")]
    _quiet(engine, fake_drive, probe, cfg)
    assert _verified(engine.isolated_home)[str(src / "Docs")] == first


def test_verify_hash_runs_the_full_check_and_finds_a_same_size_same_date_edit(
        fake_drive, local_tree, write_mappings, engine, probe):
    src, cfg = _started(fake_drive, local_tree, write_mappings, engine, probe)
    path = src / "Docs" / "sub" / "b.txt"
    st = os.stat(path)
    path.write_bytes(b"ZZZZ")                    # same size …
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))   # … same date
    # An ordinary pass does not look at it: the stat is the one on record.
    _quiet(engine, fake_drive, probe, cfg)
    assert fake_drive.content(REMOTE + "/Docs/sub/b.txt") == b"BBBB"
    start = len(fake_drive.calls())
    result = _events(engine, cfg, "--verify-hash")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "a full check was asked for" in result.stdout
    assert REMOTE + "/Docs/other" in _listed(fake_drive, start)
    assert fake_drive.content(REMOTE + "/Docs/sub/b.txt") == b"ZZZZ"
    assert str(src / "Docs") in _verified(engine.isolated_home)


def test_a_dry_run_with_verify_hash_notes_nothing(
        fake_drive, local_tree, write_mappings, engine, probe):
    src = local_tree(FILES)
    cfg = write_mappings([_mapping(src / "Docs")])
    fake_drive.seed_folder(REMOTE + "/Docs")
    _events(engine, cfg, "--dry-run", "--verify-hash")
    assert str(src / "Docs") not in _verified(engine.isolated_home)


# ── A name excluded after it was synced ──────────────────────────────────────
# As for an upload mapping: its Proton copy goes to the trash on a pass with
# deletions (the local copy stays), unless the mapping keeps its own exclusions
# on Proton. A name the database never knew may come from another device and
# is left alone. A change of exclusions makes the next pass list everything,
# so an ordinary pass finds the copies without a new priming.


def _exclude(write_mappings, src, exclusions, **extra):
    return write_mappings([_mapping(src / "Docs", **extra)],
                          exclusions=exclusions)


def test_a_name_excluded_after_its_sync_goes_to_the_proton_trash(
        fake_drive, local_tree, write_mappings, engine, probe, isolated_home):
    src, cfg = _started(fake_drive, local_tree, write_mappings, engine, probe)
    _exclude(write_mappings, src, {"names": ["sub"], "patterns": []})
    result = _events(engine, cfg)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "its exclusions changed since its last full listing" in result.stdout
    assert "now excluded: its copy goes to the Proton trash." in result.stdout
    # One line names the path: the usual trash line.
    assert sum(REMOTE + "/Docs/sub" in line
               for line in result.stdout.splitlines()) == 1
    assert fake_drive.trashed(REMOTE + "/Docs/sub")
    assert not fake_drive.trashed(REMOTE + "/Docs/a.txt")
    assert (src / "Docs" / "sub" / "b.txt").read_bytes() == b"BBBB"   # kept here
    files, folders = _rows(isolated_home, cfg)
    assert not any(p.startswith(str(src / "Docs" / "sub")) for p in files)
    assert not any(p.startswith(str(src / "Docs" / "sub")) for p in folders)
    # The new exclusions are now those of the last full listing.
    _quiet(engine, fake_drive, probe, cfg)


def test_without_deletions_the_copy_stays_and_the_line_says_so(
        fake_drive, local_tree, write_mappings, engine, probe):
    src, cfg = _started(fake_drive, local_tree, write_mappings, engine, probe)
    _exclude(write_mappings, src, {"names": ["b.txt"], "patterns": []})
    result = engine(cfg, full_check=False)            # no --delete
    assert result.returncode == 0, result.stdout + result.stderr
    assert "still on Proton" in result.stdout
    assert not fake_drive.trashed(REMOTE + "/Docs/sub/b.txt")
    assert fake_drive.content(REMOTE + "/Docs/sub/b.txt") == b"BBBB"


def test_the_mapping_can_keep_its_own_exclusions_on_proton(
        fake_drive, local_tree, write_mappings, engine, probe):
    src, cfg = _started(fake_drive, local_tree, write_mappings, engine, probe,
                        excluded_remote="keep")
    write_mappings([_mapping(src / "Docs", excluded_remote="keep",
                             exclusions={"names": ["b.txt"], "patterns": []})])
    result = _events(engine, cfg)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "[excluded]" not in result.stdout
    assert not fake_drive.trashed(REMOTE + "/Docs/sub/b.txt")


def test_a_global_exclusion_is_trashed_even_when_the_mapping_keeps(
        fake_drive, local_tree, write_mappings, engine, probe):
    src, cfg = _started(fake_drive, local_tree, write_mappings, engine, probe,
                        excluded_remote="keep")
    _exclude(write_mappings, src, {"names": ["b.txt"], "patterns": []},
             excluded_remote="keep")
    result = _events(engine, cfg)
    assert result.returncode == 0, result.stdout + result.stderr
    assert fake_drive.trashed(REMOTE + "/Docs/sub/b.txt")


def test_an_excluded_name_that_never_went_through_the_mapping_is_left(
        fake_drive, local_tree, write_mappings, engine, probe):
    src, cfg = _started(fake_drive, local_tree, write_mappings, engine, probe)
    _exclude(write_mappings, src, {"names": ["skip.tmp"], "patterns": []})
    fake_drive.seed_file(REMOTE + "/Docs/sub/skip.tmp", b"JUNK")
    result = engine(cfg, "--delete", full_check=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert not fake_drive.trashed(REMOTE + "/Docs/sub/skip.tmp")
    assert not (src / "Docs" / "sub" / "skip.tmp").exists()


def test_a_twoway_send_stopped_before_its_listing_deletes_nothing_here(
        fake_drive, local_tree, write_mappings, engine, probe, monkeypatch):
    """A two-way pass is stopped right after it replaced a file on Proton,
    before the listing that gives the base the new id. The stream then says
    the old file is gone. The next pass must not take that for a deletion
    made on Proton and delete the file here: the listing of the folder
    decides, and the file is there."""
    monkeypatch.setenv("FAKE_PROBE_REMOVED_FIRST", "1")
    src, cfg = _started(fake_drive, local_tree, write_mappings, engine, probe)
    target = src / "Docs" / "sub" / "b.txt"
    target.write_bytes(b"CHANGED HERE, LONGER")
    monkeypatch.setenv("ENGINE_TEST_PATCH",
                       "twoway._relist_sent = lambda ctx: os._exit(143)")
    stopped = _events(engine, cfg)
    monkeypatch.delenv("ENGINE_TEST_PATCH")
    assert stopped.returncode == 143
    assert fake_drive.content(REMOTE + "/Docs/sub/b.txt") == b"CHANGED HERE, LONGER"
    start = len(fake_drive.calls())
    for _ in range(2):
        result = _events(engine, cfg)
        assert result.returncode == 0, result.stdout + result.stderr
        assert target.read_bytes() == b"CHANGED HERE, LONGER"
    assert "[deleted]" not in result.stdout
    assert fake_drive.content(REMOTE + "/Docs/sub/b.txt") == b"CHANGED HERE, LONGER"
    assert not fake_drive.trashed(REMOTE + "/Docs/sub/b.txt")
    assert _transfers(fake_drive, start) == []
