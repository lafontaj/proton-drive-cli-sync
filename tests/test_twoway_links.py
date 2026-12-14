"""Symbolic links in a two-way mapping: left aside, and counted.

Proton holds no links and the CLI refuses them, so they exist only here. A
two-way mapping leaves them aside like an upload mapping does, and says so
with the same line at the end of the mapping, on every pass: in a full
listing and in a pass started by events (which walks the whole local tree
once), never twice. Verbose mode names each link and its target.
"""

import os
import shutil

import pytest

REMOTE = "/my-files/Backups"
FAKES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fakes")
LINE = "symbolic link(s) not sent: the Proton CLI does not upload links"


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
                 "FAKE_PROBE_AUTH", "FAKE_PROBE_LOG"):
        monkeypatch.delenv(name, raising=False)
    return binary


def _setup(local_tree, write_mappings, exclusions=None):
    """Docs/ with a file, a link to a file outside the mapping, and in sub/ a
    file and a link to a folder."""
    src = local_tree({"Docs/a.txt": (b"A", 1_000_000_000),
                      "Docs/sub/b.txt": (b"B", 1_000_000_000),
                      "outside.txt": (b"O", 1_000_000_000),
                      "Other/c.txt": (b"C", 1_000_000_000)})
    os.symlink("../outside.txt", src / "Docs" / "link.txt")
    os.symlink("../../Other", src / "Docs" / "sub" / "folder-link")
    cfg = write_mappings([], exclusions=exclusions, sync_mappings=[{
        "type": "folder", "source": str(src / "Docs"), "dest_parent": REMOTE,
        "direction": "twoway", "source_kind": "local"}])
    return src, cfg


def _count_line(stdout):
    return [l for l in stdout.splitlines() if LINE in l]


def test_a_full_listing_counts_the_links_once(
        fake_drive, local_tree, write_mappings, engine):
    src, cfg = _setup(local_tree, write_mappings)
    result = engine(cfg)                                  # --twoway-full-check
    assert result.returncode == 0, result.stdout + result.stderr
    lines = _count_line(result.stdout)
    assert len(lines) == 1, result.stdout
    assert "ℹ  2 symbolic link(s)" in lines[0]
    # Nothing of the links reaches Proton; the files do.
    assert fake_drive.content(REMOTE + "/Docs/a.txt") == b"A"
    assert fake_drive.content(REMOTE + "/Docs/sub/b.txt") == b"B"
    assert fake_drive.content(REMOTE + "/Docs/link.txt") is None
    assert fake_drive.content(REMOTE + "/Docs/sub/folder-link/c.txt") is None


def test_verbose_names_each_link_and_its_target(
        fake_drive, local_tree, write_mappings, engine):
    src, cfg = _setup(local_tree, write_mappings)
    result = engine(cfg, "-v")
    detail = [l for l in result.stdout.splitlines()
              if "⏭  symbolic link not sent:" in l]
    assert len(detail) == 2, result.stdout
    assert any(l.endswith("link.txt → ../outside.txt") for l in detail)
    assert any(l.endswith("folder-link → ../../Other") for l in detail)


def test_without_verbose_there_is_no_detail_line(
        fake_drive, local_tree, write_mappings, engine):
    src, cfg = _setup(local_tree, write_mappings)
    result = engine(cfg)
    assert "⏭  symbolic link not sent:" not in result.stdout


def test_an_excluded_link_is_not_counted(
        fake_drive, local_tree, write_mappings, engine):
    src, cfg = _setup(local_tree, write_mappings,
                      exclusions={"names": ["link.txt"], "patterns": []})
    result = engine(cfg)
    lines = _count_line(result.stdout)
    assert len(lines) == 1 and "ℹ  1 symbolic link(s)" in lines[0], result.stdout


def test_no_link_no_line(fake_drive, local_tree, write_mappings, engine):
    src = local_tree({"Docs/a.txt": (b"A", 1_000_000_000)})
    cfg = write_mappings([], sync_mappings=[{
        "type": "folder", "source": str(src / "Docs"), "dest_parent": REMOTE,
        "direction": "twoway", "source_kind": "local"}])
    result = engine(cfg)
    assert result.returncode == 0, result.stdout + result.stderr
    assert not _count_line(result.stdout)


def test_a_pass_started_by_events_counts_them_once(
        probe, fake_drive, local_tree, write_mappings, engine):
    src, cfg = _setup(local_tree, write_mappings)
    # The first pass creates the Proton folder, the second lists it in full
    # (its folders were read before the stream was followed): both are full
    # listings.
    for _pass in range(2):
        full = engine(cfg, full_check=False)
        assert "Listing" in full.stdout, full.stdout
        assert len(_count_line(full.stdout)) == 1, full.stdout
    second = engine(cfg, full_check=False)      # now started by events
    assert "ℹ  [events]" in second.stdout, second.stdout
    assert "change(s) on Proton" in second.stdout
    # A folder holding a link is looked at again (a file changed in it): the
    # links are still counted once, from the walk of the whole local tree.
    (src / "Docs" / "sub" / "b.txt").write_bytes(b"BB")
    os.utime(src / "Docs" / "sub" / "b.txt", (1_100_000_000, 1_100_000_000))
    third = engine(cfg, full_check=False)
    assert "change(s) on Proton" in third.stdout, third.stdout
    assert fake_drive.content(REMOTE + "/Docs/sub/b.txt") == b"BB"
    for result in (second, third):
        lines = _count_line(result.stdout)
        assert len(lines) == 1, result.stdout
        assert "ℹ  2 symbolic link(s)" in lines[0]


def test_a_paused_mapping_says_nothing_about_links(
        probe, fake_drive, local_tree, write_mappings, engine, monkeypatch):
    src, cfg = _setup(local_tree, write_mappings)
    monkeypatch.setenv("FAKE_PROBE_AUTH", "no-session")
    result = engine(cfg, full_check=False)
    assert "Two-way sync paused for" in result.stdout, result.stdout
    assert not _count_line(result.stdout)
