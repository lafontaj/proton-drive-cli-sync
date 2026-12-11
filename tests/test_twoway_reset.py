"""Forgetting what a two-way mapping remembers: the way out when its Proton
folder is gone, and what a reset or an accepted change of account does.

A forgotten mapping is reconciled as on a first pass: what is only here is
sent, what is only on Proton is downloaded, and nothing is deleted on either
side, as nothing is known to have been deleted.
"""

import os

import pytest

import remote_state
import syncdb
import twoway


def _mapping(source, dest, **extra):
    mapping = {"type": "folder", "source": str(source), "dest_parent": dest,
               "allow_delete": True}
    mapping.update(extra)
    return mapping


@pytest.fixture
def write_mappings(write_mappings):
    def _write(twoway_entries):
        return write_mappings([], sync_mappings=[
            dict({"source_kind": "local"}, **m, direction="twoway")
            for m in twoway_entries])
    return _write


def _db(isolated_home, cfg):
    return syncdb.database_path(
        os.path.basename(str(cfg)),
        data_dir=str(isolated_home / ".proton-drive-sync"))


def _drop_tree(fake_drive, folder):
    prefix = remote_state.normalize(folder)

    def wipe(state):
        for key in list(state["nodes"]):
            if key == prefix or key.startswith(prefix + "/"):
                state["nodes"].pop(key)
    fake_drive._update(wipe)


def _rows(isolated_home, cfg, source):
    prefix = str(source).rstrip(os.sep)
    with syncdb.SyncDB(_db(isolated_home, cfg)) as db:
        files = [r for r in db.rows()
                 if r["local_path"] == prefix
                 or r["local_path"].startswith(prefix + os.sep)]
        folders = [r for r in db.folders()
                   if r["local_path"] == prefix
                   or r["local_path"].startswith(prefix + os.sep)]
    return files, folders


def _needs_reset(isolated_home, cfg, source):
    with syncdb.SyncDB(_db(isolated_home, cfg)) as db:
        return db.get_meta(twoway.needs_reset_key(str(source))) is not None


def test_mapping_folder_gone_from_proton_is_refused_and_noted(
        fake_drive, local_tree, write_mappings, engine, isolated_home):
    src = local_tree({"Docs/a.txt": (b"A", 1_000_000_000),
                      "Docs/sub/b.txt": (b"B", 1_000_000_000)})
    cfg = write_mappings([_mapping(src / "Docs", "/my-files/Backups")])
    assert engine(cfg, "--delete").returncode == 0
    _drop_tree(fake_drive, "/my-files/Backups")
    result = engine(cfg, "--delete")
    assert result.returncode == 5, result.stdout + result.stderr
    assert "[folder-missing]" in result.stdout
    assert "♻ Reset mapping" in result.stdout
    assert (src / "Docs" / "a.txt").read_bytes() == b"A"
    assert (src / "Docs" / "sub" / "b.txt").read_bytes() == b"B"
    assert "[deleted]" not in result.stdout
    assert _needs_reset(isolated_home, cfg, src / "Docs")
    # Without a reset, the next pass refuses the same way: nothing is recreated.
    again = engine(cfg, "--delete")
    assert again.returncode == 5
    assert fake_drive.listing("/my-files") is not None
    assert "Backups" not in (fake_drive.listing("/my-files") or {})


def test_reset_recreates_the_proton_folder_and_deletes_nothing(
        fake_drive, local_tree, write_mappings, engine, isolated_home):
    src = local_tree({"Docs/a.txt": (b"A", 1_000_000_000),
                      "Docs/sub/b.txt": (b"B", 1_000_000_000)})
    cfg = write_mappings([_mapping(src / "Docs", "/my-files/Backups")])
    assert engine(cfg, "--delete").returncode == 0
    _drop_tree(fake_drive, "/my-files/Backups")
    assert engine(cfg, "--delete").returncode == 5
    reset = engine(cfg, "--twoway-reset", "--only-source", str(src / "Docs"))
    assert reset.returncode == 0, reset.stdout + reset.stderr
    assert "♻ [reset]" in reset.stdout
    assert fake_drive.content("/my-files/Backups/Docs/a.txt") == b"A"
    assert fake_drive.content("/my-files/Backups/Docs/sub/b.txt") == b"B"
    assert (src / "Docs" / "a.txt").exists()
    assert not _needs_reset(isolated_home, cfg, src / "Docs")
    after = engine(cfg, "--delete")
    assert after.returncode == 0, after.stdout + after.stderr
    assert "[deleted]" not in after.stdout


def test_reset_merges_both_sides_without_deleting(
        fake_drive, local_tree, write_mappings, engine, isolated_home):
    """After a reset nothing counts as deleted: a file only on Proton comes
    down, a file only here goes up, even with --delete."""
    src = local_tree({"Docs/a.txt": (b"A", 1_000_000_000)})
    cfg = write_mappings([_mapping(src / "Docs", "/my-files/Backups")])
    assert engine(cfg, "--delete").returncode == 0
    # a.txt removed here before the reset: forgotten, it is no longer a
    # deletion to send, so it comes back from Proton.
    (src / "Docs" / "a.txt").unlink()
    local_tree.write("Docs/new.txt", b"N", 1_000_000_100)
    reset = engine(cfg, "--delete", "--twoway-reset",
                   "--only-source", str(src / "Docs"))
    assert reset.returncode == 0, reset.stdout + reset.stderr
    assert (src / "Docs" / "a.txt").read_bytes() == b"A"
    assert fake_drive.content("/my-files/Backups/Docs/new.txt") == b"N"
    assert not fake_drive.trashed("/my-files/Backups/Docs/a.txt")


def test_reset_only_touches_the_named_mapping(
        fake_drive, local_tree, write_mappings, engine, isolated_home):
    src = local_tree({"One/a.txt": (b"A", 1_000_000_000),
                      "Two/b.txt": (b"B", 1_000_000_000)})
    cfg = write_mappings([_mapping(src / "One", "/my-files/B1"),
                          _mapping(src / "Two", "/my-files/B2")])
    assert engine(cfg, "--delete").returncode == 0
    reset = engine(cfg, "--twoway-reset", "--only-source", str(src / "One"))
    assert reset.returncode == 0, reset.stdout + reset.stderr
    assert reset.stdout.count("♻ [reset]") == 1
    files, _folders = _rows(isolated_home, cfg, src / "Two")
    assert files, "the other mapping keeps what it remembers"


def test_forget_mapping_without_a_database_creates_none(tmp_path):
    cfg = tmp_path / "m.json"
    cfg.write_text("{}", encoding="utf-8")
    twoway.forget_mapping(str(cfg), str(tmp_path / "src"))
    assert not os.path.exists(syncdb.database_path(str(cfg)))
    assert twoway.needs_reset(str(cfg), str(tmp_path / "src")) is False


def test_mapping_folder_back_from_the_trash_clears_the_note(
        fake_drive, local_tree, write_mappings, engine, isolated_home):
    src = local_tree({"Docs/a.txt": (b"A", 1_000_000_000)})
    cfg = write_mappings([_mapping(src / "Docs", "/my-files/Backups")])
    assert engine(cfg, "--delete").returncode == 0
    saved = {}

    def take(state):
        for key in list(state["nodes"]):
            if key.startswith(remote_state.normalize("/my-files/Backups")):
                saved[key] = state["nodes"].pop(key)
    fake_drive._update(take)
    assert engine(cfg, "--delete").returncode == 5
    assert _needs_reset(isolated_home, cfg, src / "Docs")

    def put_back(state):
        state["nodes"].update(saved)
    fake_drive._update(put_back)
    back = engine(cfg, "--delete")
    assert back.returncode == 0, back.stdout + back.stderr
    assert not _needs_reset(isolated_home, cfg, src / "Docs")
    assert (src / "Docs" / "a.txt").read_bytes() == b"A"


def test_accepted_account_change_forgets_the_two_way_mappings(
        fake_drive, local_tree, write_mappings, engine, isolated_home):
    """What the database remembers describes the old account's Drive: once the
    change is accepted, the mapping is reconciled as on a first pass."""
    import json
    src = local_tree({"Docs/a.txt": (b"A", 1_000_000_000)})
    cfg = write_mappings([_mapping(src / "Docs", "/my-files/Backups")])
    assert engine(cfg, "--delete").returncode == 0
    files, _folders = _rows(isolated_home, cfg, src / "Docs")
    assert files
    cache = (isolated_home / ".proton-drive-sync" / "cache"
             / (os.path.basename(str(cfg))[:-5] + ".cache"))
    doc = json.loads(cache.read_text(encoding="utf-8"))
    doc["__meta__"]["account"] = "other@example.com"
    cache.write_text(json.dumps(doc), encoding="utf-8")
    refused = engine(cfg, "--delete")
    assert refused.returncode == 4, refused.stdout + refused.stderr
    assert _rows(isolated_home, cfg, src / "Docs")[0], "refused: nothing forgotten"
    # Before the accepted pass, Proton loses a.txt (as a different Drive would
    # not have it): forgotten, it is sent again instead of deleted here.
    fake_drive._update(lambda state: state["nodes"].pop(
        remote_state.normalize("/my-files/Backups/Docs/a.txt"), None))
    accepted = engine(cfg, "--delete", "--accept-account-change")
    assert accepted.returncode == 0, accepted.stdout + accepted.stderr
    assert (src / "Docs" / "a.txt").read_bytes() == b"A"
    assert fake_drive.content("/my-files/Backups/Docs/a.txt") == b"A"
    assert "[deleted]" not in accepted.stdout


# The memory of a two-way mapping belongs to its Proton destination, as each
# cache entry of an upload mapping holds its Proton folder.

def _set_dest(cfg, dest):
    import json
    doc = json.loads(open(cfg, encoding="utf-8").read())
    doc["sync_mappings"][0]["dest_parent"] = dest
    open(cfg, "w", encoding="utf-8").write(json.dumps(doc))


def test_new_destination_with_other_content_deletes_nothing_here(
        fake_drive, local_tree, write_mappings, engine, isolated_home):
    """The case that made the memory need an identity: the new destination
    already holds a folder of that name with other files. Without it, every
    local file missing there would be taken for deleted on Proton."""
    src = local_tree({"Docs/a.txt": (b"A", 1_000_000_000),
                      "Docs/b.txt": (b"B", 1_000_000_000)})
    cfg = write_mappings([_mapping(src / "Docs", "/my-files/Old")])
    assert engine(cfg, "--delete").returncode == 0

    def other(state):
        # Placed there by someone else: not uploads of this engine.
        for path, data in (("/my-files/New/Docs/c.txt", b"C"),
                           ("/my-files/New/Docs/a.txt", b"A")):
            remote_state.store_file(state, path, data, 1_000_000_000)
            if state["uploads"] and state["uploads"][-1] == remote_state.normalize(path):
                state["uploads"].pop()
    fake_drive._update(other)
    _set_dest(cfg, "/my-files/New")
    result = engine(cfg, "--delete")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "[destination-changed]" in result.stdout
    assert "[deleted]" not in result.stdout
    assert (src / "Docs" / "a.txt").read_bytes() == b"A"
    assert (src / "Docs" / "b.txt").read_bytes() == b"B"
    assert (src / "Docs" / "c.txt").read_bytes() == b"C"
    assert fake_drive.content("/my-files/New/Docs/b.txt") == b"B"
    # a.txt was the same on both sides: compared, not sent again.
    assert remote_state.normalize("/my-files/New/Docs/a.txt") not in [
        remote_state.normalize(p) for p in fake_drive.uploads()]
    again = engine(cfg, "--delete")
    assert again.returncode == 0, again.stdout + again.stderr
    assert "[destination-changed]" not in again.stdout


def test_new_destination_not_on_proton_yet_is_created(
        fake_drive, local_tree, write_mappings, engine, isolated_home):
    src = local_tree({"Docs/a.txt": (b"A", 1_000_000_000)})
    cfg = write_mappings([_mapping(src / "Docs", "/my-files/Old")])
    assert engine(cfg, "--delete").returncode == 0
    _set_dest(cfg, "/my-files/Fresh")
    result = engine(cfg, "--delete")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "[folder-missing]" not in result.stdout
    assert fake_drive.content("/my-files/Fresh/Docs/a.txt") == b"A"
    assert fake_drive.content("/my-files/Old/Docs/a.txt") == b"A"


def test_memory_from_before_identities_is_kept(
        fake_drive, local_tree, write_mappings, engine, isolated_home):
    """A memory written before identities were recorded: its identity is read
    from its own rows, nothing is forgotten when it matches."""
    src = local_tree({"Docs/a.txt": (b"A", 1_000_000_000)})
    cfg = write_mappings([_mapping(src / "Docs", "/my-files/Backups")])
    assert engine(cfg, "--delete").returncode == 0
    with syncdb.SyncDB(_db(isolated_home, cfg)) as db:
        db.delete_meta(twoway._identity_key(str(src / "Docs")))
    fake_drive._update(lambda state: state["nodes"].pop(
        remote_state.normalize("/my-files/Backups/Docs/a.txt"), None))
    result = engine(cfg, "--delete")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "[destination-changed]" not in result.stdout
    # The memory was kept: a.txt counts as deleted on Proton.
    assert "[deleted]" in result.stdout
    with syncdb.SyncDB(_db(isolated_home, cfg)) as db:
        assert db.get_meta(twoway._identity_key(str(src / "Docs"))) == \
            "/my-files/Backups/Docs"


def test_dry_run_with_a_changed_destination_changes_nothing(
        fake_drive, local_tree, write_mappings, engine, isolated_home):
    src = local_tree({"Docs/a.txt": (b"A", 1_000_000_000)})
    cfg = write_mappings([_mapping(src / "Docs", "/my-files/Old")])
    assert engine(cfg, "--delete").returncode == 0
    _set_dest(cfg, "/my-files/New")
    before = _rows(isolated_home, cfg, src / "Docs")
    result = engine(cfg, "--delete", "--dry-run")
    assert "[DRY-RUN]" in result.stdout and "[destination-changed]" in result.stdout
    assert _rows(isolated_home, cfg, src / "Docs") == before
    assert fake_drive.content("/my-files/New/Docs/a.txt") is None
