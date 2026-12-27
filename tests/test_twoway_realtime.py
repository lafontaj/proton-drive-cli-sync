"""Real time for two-way mappings, on the engine's side: the poll that follows
Proton (--twoway-poll) and the pass limited to the local folders the watchers
named (--twoway-local)."""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import syncdb  # noqa: E402
import twoway_events  # noqa: E402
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
    assert len(new) == 1 and new[0]["args"][:2] == ["events", "stream"]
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
    assert len(probe.runs(runs)) == 1           # the pass reuses the read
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
    assert len(probe.runs(runs)) <= 1           # the stream, not a pass
    assert fake_drive.content(REMOTE + "/One/one.txt") is None


def test_a_poll_with_the_lock_taken_exits_with_its_own_code(
        fake_drive, local_tree, write_mappings, engine, probe, isolated_home):
    import fcntl
    src, cfg = _two(local_tree, write_mappings, fake_drive, names=("One",))
    _settle(engine, cfg)
    lock = os.path.join(str(isolated_home), ".proton-drive-sync",
                        "proton_sync.lock")
    with open(lock, "w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result = _poll(engine, cfg)
        plain = engine(cfg, full_check=False)
    # The poll has its own code, and says nothing: the consumer must tell
    # "busy" from an engine that stopped on an error (code 1).
    assert result.returncode == 7
    assert result.stdout.strip() == ""
    # Every other mode keeps code 1 and its message.
    assert plain.returncode == 1
    assert "Another instance" in plain.stdout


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



# ── A file put in the file manager's trash, inside the mapping ──────────────
# The trash (.Trash-1000) is excluded. Moving a file there is a deletion. The
# watchers name both folders: the pass for the trash must not look at the
# parent on its behalf, and a file noted "to download again" by a pass without
# deletions goes to the Proton trash on a pass with deletions.

TRASH = ".Trash-1000"


def _trash_case(local_tree, write_mappings, fake_drive, engine):
    src = local_tree({"One/one.txt": (b"O", 1_000_000_000),
                      "One/keep.txt": (b"K", 1_000_000_000)})
    cfg = write_mappings([_mapping(src / "One")],
                         exclusions={"names": [], "patterns": [".Trash-*"]})
    fake_drive.seed_folder(REMOTE + "/One")
    (src / "One" / TRASH / "files").mkdir(parents=True)
    _settle(engine, cfg)
    assert fake_drive.content(REMOTE + "/One/keep.txt") == b"K"
    return src, cfg


def _local(engine, cfg, src, folder, delete=True):
    args = ["--only-source", str(src / "One"), "--twoway-local", str(folder)]
    if delete:
        args.insert(0, "--delete")
    result = engine(cfg, *args, full_check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    return result


def test_a_file_put_in_the_trash_here_goes_to_the_proton_trash(
        fake_drive, local_tree, write_mappings, engine, probe):
    src, cfg = _trash_case(local_tree, write_mappings, fake_drive, engine)
    os.rename(src / "One" / "keep.txt", src / "One" / TRASH / "files" / "keep.txt")
    # The real-time order of the report: the trash's folder first.
    first = _local(engine, cfg, src, src / "One" / TRASH / "files")
    assert "[subpath-excluded]" in first.stdout
    assert "[restore]" not in first.stdout
    _local(engine, cfg, src, src / "One")
    assert fake_drive.trashed(REMOTE + "/One/keep.txt")
    assert not (src / "One" / "keep.txt").exists()
    assert fake_drive.content(REMOTE + "/One/" + TRASH + "/files/keep.txt") is None


def test_noted_to_download_again_then_a_pass_with_deletions_trashes_it(
        fake_drive, local_tree, write_mappings, engine, probe):
    src, cfg = _trash_case(local_tree, write_mappings, fake_drive, engine)
    os.remove(src / "One" / "keep.txt")
    first = _local(engine, cfg, src, src / "One", delete=False)
    assert "a pass with deletions sends it to the Proton trash" in first.stdout
    _local(engine, cfg, src, src / "One")
    assert fake_drive.trashed(REMOTE + "/One/keep.txt")
    assert not (src / "One" / "keep.txt").exists()


def test_noted_to_download_again_then_a_pass_without_brings_it_back(
        fake_drive, local_tree, write_mappings, engine, probe):
    src, cfg = _trash_case(local_tree, write_mappings, fake_drive, engine)
    os.remove(src / "One" / "keep.txt")
    _local(engine, cfg, src, src / "One", delete=False)
    second = _local(engine, cfg, src, src / "One", delete=False)
    assert "[restore]" in second.stdout
    assert (src / "One" / "keep.txt").read_bytes() == b"K"
    assert not fake_drive.trashed(REMOTE + "/One/keep.txt")


def test_noted_to_download_again_but_changed_on_proton_comes_back(
        fake_drive, local_tree, write_mappings, engine, probe):
    src, cfg = _trash_case(local_tree, write_mappings, fake_drive, engine)
    os.remove(src / "One" / "keep.txt")
    _local(engine, cfg, src, src / "One", delete=False)
    fake_drive.seed_file(REMOTE + "/One/keep.txt", b"NEWER")
    _local(engine, cfg, src, src / "One")
    assert (src / "One" / "keep.txt").read_bytes() == b"NEWER"
    assert not fake_drive.trashed(REMOTE + "/One/keep.txt")


# ── Exclusions changed with nothing new on Proton ──────────────────────────
# A one-way mapping whose exclusions change waits for its priming, which
# applies them at once. A two-way mapping has its pass list the whole Proton
# side: the poll runs it as soon as the exclusions of the mappings file differ
# from those its last pass left in force, with no event needed.

def _excl_case(local_tree, write_mappings, fake_drive, engine):
    src = local_tree({"One/one.txt": (b"O", 1_000_000_000),
                      "One/old.log": (b"L", 1_000_000_000)})
    cfg = write_mappings([_mapping(src / "One")])
    fake_drive.seed_folder(REMOTE + "/One")
    _settle(engine, cfg)
    assert fake_drive.content(REMOTE + "/One/old.log") == b"L"
    return src, cfg


def _exclude_logs(write_mappings, src):
    return write_mappings([_mapping(src / "One")],
                          exclusions={"names": [], "patterns": ["*.log"]})


def test_changed_exclusions_are_applied_by_the_next_poll(
        fake_drive, local_tree, write_mappings, engine, probe):
    src, cfg = _excl_case(local_tree, write_mappings, fake_drive, engine)
    _exclude_logs(write_mappings, src)
    result = _poll(engine, cfg)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "[full-listing]" in result.stdout, result.stdout
    assert "exclusions changed" in result.stdout, result.stdout
    assert fake_drive.content(REMOTE + "/One/old.log") is None
    assert (src / "One" / "old.log").exists()
    # Then calm again.
    assert _poll(engine, cfg).stdout.strip() == ""


def test_a_cache_not_yet_in_the_database_leaves_the_poll_calm(
        fake_drive, local_tree, write_mappings, engine, probe, isolated_home):
    """The poll reads the exclusions in force from the database. A cache
    still in its file (written back by --export-cache-json, as an older
    version would leave it) is not read: the poll stays calm."""
    src, cfg = _excl_case(local_tree, write_mappings, fake_drive, engine)
    result = engine(cfg, "--export-cache-json", full_check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    _exclude_logs(write_mappings, src)
    assert _poll(engine, cfg).stdout.strip() == ""
    assert fake_drive.content(REMOTE + "/One/old.log") == b"L"


def test_an_unfinished_full_listing_is_not_run_again_by_the_poll(
        fake_drive, local_tree, write_mappings, engine, probe, isolated_home):
    src, cfg = _excl_case(local_tree, write_mappings, fake_drive, engine)
    path = syncdb.database_path(
        os.path.basename(str(cfg)),
        data_dir=str(isolated_home / ".proton-drive-sync"))
    with syncdb.SyncDB(path) as database:
        database.set_meta(twoway_events._flag_key(_mapping(src / "One")), "1")
    _exclude_logs(write_mappings, src)
    assert _poll(engine, cfg).stdout.strip() == ""
    assert fake_drive.content(REMOTE + "/One/old.log") == b"L"
