"""A two-way mapping downloads into its source, so its mount is checked before
any pass, the full listing included: without a declared source type, or with a
lost NFS mount, nothing is listed or transferred and the pass ends with a
failure."""

import json
import os


REMOTE = "/my-files/E"


def _verbs(fake_drive, start, *verbs):
    return [c for c in fake_drive.calls()[start:]
            if len(c) > 1 and c[0] == "filesystem" and c[1] in verbs]


def _listed(fake_drive, start):
    """Proton folders of the mapping listed since ``start`` (the engine's own
    start-up check of "/" and "/my-files" does not count)."""
    found = set()
    for call in _verbs(fake_drive, start, "list"):
        found.update(a for a in call[2:] if a.startswith(REMOTE))
    return sorted(found)


def _run_result(stdout):
    for line in stdout.splitlines():
        if line.startswith("[run-result] "):
            return json.loads(line[len("[run-result] "):])
    raise AssertionError("no [run-result] line:\n" + stdout)


def _setup(fake_drive, local_tree, write_mappings, engine, **extra):
    src = local_tree({"Docs/a.txt": (b"A", 1_000_000_000)})
    mapping = {"type": "folder", "source": str(src / "Docs"),
               "dest_parent": REMOTE, "direction": "twoway",
               "source_kind": "local"}
    cfg = write_mappings([], sync_mappings=[mapping])
    first = engine(cfg)
    assert first.returncode == 0, first.stdout + first.stderr
    fake_drive.seed_file(REMOTE + "/Docs/b.txt", b"B")
    data = json.loads(open(cfg).read())
    data["sync_mappings"][0].pop("source_kind")
    data["sync_mappings"][0].update(extra)
    open(cfg, "w").write(json.dumps(data))
    return src, cfg


def test_full_check_without_a_source_type_reads_and_changes_nothing(
        fake_drive, local_tree, write_mappings, engine):
    src, cfg = _setup(fake_drive, local_tree, write_mappings, engine)
    start = len(fake_drive.calls())
    result = engine(cfg)                    # --twoway-full-check
    assert "is not declared" in result.stdout, result.stdout
    assert "deletion refused" not in result.stdout
    assert "suppression refusée" not in result.stdout
    assert _listed(fake_drive, start) == []
    assert _verbs(fake_drive, start, "upload", "download", "trash") == []
    assert not (src / "Docs" / "b.txt").exists()
    stats = _run_result(result.stdout)
    assert stats["sources_missing"] == 1
    assert stats["mappings_complete"] == 0
    assert result.returncode != 0
    assert stats["exit"] == result.returncode


def test_full_check_with_a_lost_nfs_mount_reads_and_changes_nothing(
        fake_drive, local_tree, write_mappings, engine, monkeypatch):
    src, cfg = _setup(fake_drive, local_tree, write_mappings, engine,
                      source_kind="nfs")
    monkeypatch.setenv(
        "ENGINE_TEST_PATCH",
        "proton_sync._delete_guard_ok = lambda *a, **k: (False, 'mount gone')")
    start = len(fake_drive.calls())
    result = engine(cfg)
    assert "The mount check failed for" in result.stdout, result.stdout
    assert "mount gone" in result.stdout
    assert "read again" not in result.stdout       # a full check, not events
    assert _listed(fake_drive, start) == []
    assert _verbs(fake_drive, start, "upload", "download", "trash") == []
    assert not (src / "Docs" / "b.txt").exists()
    assert _run_result(result.stdout)["sources_missing"] == 1
    assert result.returncode != 0


def test_once_the_source_type_is_declared_the_full_check_runs(
        fake_drive, local_tree, write_mappings, engine):
    src, cfg = _setup(fake_drive, local_tree, write_mappings, engine)
    data = json.loads(open(cfg).read())
    data["sync_mappings"][0]["source_kind"] = "local"
    open(cfg, "w").write(json.dumps(data))
    result = engine(cfg)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (src / "Docs" / "b.txt").read_bytes() == b"B"
    assert _run_result(result.stdout)["sources_missing"] == 0
