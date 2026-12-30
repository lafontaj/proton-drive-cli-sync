"""The events probe's session, checked once per pass before any two-way mapping.

The probe signs in apart from the CLI. Before a pass uses it, the engine asks
it `auth status -j` (no effect on the Drive): signed in, and to the same
Proton account as the CLI? If not, every two-way mapping is paused for that
pass with the cause; upload mappings run as usual. A good answer is reused for
ten minutes, a failure never. The answer is written to probe-status.json for
the editor and the tray icon. These tests drive the engine with the fake probe
(tests/fakes/fake_probe.py) and its FAKE_PROBE_AUTH control.
"""

import json
import os
import shutil
import time

import pytest

REMOTE = "/my-files/Backups"
FAKES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fakes")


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


def _status(isolated_home):
    path = isolated_home / ".proton-drive-sync" / "probe-status.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _result(stdout):
    for line in stdout.splitlines():
        if line.startswith("[run-result] "):
            return json.loads(line[len("[run-result] "):])
    raise AssertionError("no [run-result] line:\n" + stdout)


def _setup(fake_drive, local_tree, write_mappings):
    """One upload mapping and one two-way mapping, both with a file to send."""
    src = local_tree({"Up/u.txt": (b"U", 1_000_000_000),
                      "Two/t.txt": (b"T", 1_000_000_000)})
    cfg = write_mappings(
        [{"type": "folder", "source": str(src / "Up"), "dest_parent": "/my-files/Up"}],
        sync_mappings=[{"type": "folder", "source": str(src / "Two"),
                        "dest_parent": REMOTE, "direction": "twoway",
                        "source_kind": "local"}])
    return src, cfg


def test_signed_in_to_the_same_account_the_two_way_mapping_runs(
        probe, fake_drive, local_tree, write_mappings, engine, isolated_home):
    src, cfg = _setup(fake_drive, local_tree, write_mappings)
    result = engine(cfg, full_check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Two-way sync paused for" not in result.stdout
    assert fake_drive.content(REMOTE + "/Two/t.txt") == b"T"
    doc = _status(isolated_home)
    assert doc["state"] == "signed-in"
    assert doc["same_account"] is True
    assert doc["primary"] == "tester@example.com"


@pytest.mark.parametrize("mode, words", [
    ("no-session", "it is not signed in"),
    ("rejected", "Proton refused its session"),
    ("check-failed", "it could not reach Proton"),
    ("old", "cannot say whether it is signed in"),
    ("other:someone@example.org", "signed in to another Proton account"),
])
def test_each_problem_pauses_the_two_way_mapping_only(
        probe, fake_drive, local_tree, write_mappings, engine, monkeypatch,
        mode, words):
    src, cfg = _setup(fake_drive, local_tree, write_mappings)
    monkeypatch.setenv("FAKE_PROBE_AUTH", mode)
    result = engine(cfg, full_check=False)
    assert "⏸ Two-way sync paused for" in result.stdout, result.stdout
    assert words in result.stdout
    assert _result(result.stdout)["twoway_paused"] == 1
    # The upload mapping runs as usual; the two-way one does nothing at all.
    assert fake_drive.content("/my-files/Up/Up/u.txt") == b"U"
    assert fake_drive.content(REMOTE + "/Two/t.txt") is None


def test_a_good_answer_is_reused_for_ten_minutes(
        probe, fake_drive, local_tree, write_mappings, engine, monkeypatch,
        isolated_home):
    src, cfg = _setup(fake_drive, local_tree, write_mappings)
    first = engine(cfg, full_check=False)
    assert "Two-way sync paused for" not in first.stdout, first.stdout
    # The probe would now say it is signed out, but the recorded answer is
    # recent: it is not asked again.
    monkeypatch.setenv("FAKE_PROBE_AUTH", "no-session")
    second = engine(cfg, full_check=False)
    assert "Two-way sync paused for" not in second.stdout, second.stdout
    # Once the answer is older than ten minutes, the probe is asked again.
    path = isolated_home / ".proton-drive-sync" / "probe-status.json"
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["ts"] = time.time() - 601
    path.write_text(json.dumps(doc), encoding="utf-8")
    third = engine(cfg, full_check=False)
    assert "it is not signed in" in third.stdout, third.stdout


def test_a_session_lost_between_two_checks_is_recorded_at_once(
        probe, fake_drive, local_tree, write_mappings, engine, monkeypatch,
        isolated_home):
    """The recorded answer is recent and says « signed in », so the probe is
    not asked before the pass. The event stream is then refused for want of a
    session: the probe is asked right away and its answer recorded, for the
    editor, the tray icon and the next pass — not ten minutes later."""
    src, cfg = _setup(fake_drive, local_tree, write_mappings)
    first = engine(cfg, full_check=False)
    assert "Two-way sync paused for" not in first.stdout, first.stdout
    assert _status(isolated_home)["state"] == "signed-in"
    monkeypatch.setenv("FAKE_PROBE_AUTH", "no-session")
    monkeypatch.setenv("FAKE_PROBE_FAULT", "nosession")
    second = engine(cfg, full_check=False)
    assert "there is no signed-in session" in second.stdout, second.stdout
    assert _status(isolated_home)["state"] == "signed-out"
    # The next pass reads that record: it asks the probe and says why it
    # pauses, instead of trying the stream again.
    third = engine(cfg, full_check=False)
    assert "it is not signed in" in third.stdout, third.stdout


def test_a_failure_is_never_reused(
        probe, fake_drive, local_tree, write_mappings, engine, monkeypatch):
    src, cfg = _setup(fake_drive, local_tree, write_mappings)
    monkeypatch.setenv("FAKE_PROBE_AUTH", "no-session")
    first = engine(cfg, full_check=False)
    assert "it is not signed in" in first.stdout, first.stdout
    monkeypatch.setenv("FAKE_PROBE_AUTH", "signed-in")
    second = engine(cfg, full_check=False)
    assert "Two-way sync paused for" not in second.stdout, second.stdout
    assert fake_drive.content(REMOTE + "/Two/t.txt") == b"T"


def test_the_full_check_does_not_need_the_probe(
        probe, fake_drive, local_tree, write_mappings, engine, monkeypatch):
    src, cfg = _setup(fake_drive, local_tree, write_mappings)
    monkeypatch.setenv("FAKE_PROBE_AUTH", "no-session")
    result = engine(cfg)                    # --twoway-full-check
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Two-way sync paused for" not in result.stdout
    assert fake_drive.content(REMOTE + "/Two/t.txt") == b"T"


def test_without_a_two_way_mapping_a_signed_out_probe_only_skips_the_check(
        probe, fake_drive, local_tree, write_mappings, engine, monkeypatch,
        isolated_home):
    """The probe also checks the Proton folders of the upload mappings: asked
    when it is installed, and signed out it only leaves them unchecked."""
    src = local_tree({"Up/u.txt": (b"U", 1_000_000_000)})
    cfg = write_mappings([{"type": "folder", "source": str(src / "Up"),
                           "dest_parent": "/my-files/Up"}])
    monkeypatch.setenv("FAKE_PROBE_AUTH", "no-session")
    result = engine(cfg, full_check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Two-way sync paused for" not in result.stdout
    assert "Destination check inactive for this pass" in result.stdout
    assert fake_drive.content("/my-files/Up/Up/u.txt") == b"U"
    assert _status(isolated_home)["state"] == "signed-out"
