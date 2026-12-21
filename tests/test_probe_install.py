"""Installing the events probe: the version and the SHA-256 the application
expects are written in twoway_events; the download is checked against both,
and nothing is replaced unless every check passed. The engine downloads only
on --install-probe; a pass only says when another version is installed."""

import hashlib
import io
import os
import shutil

import pytest

import twoway_events

FAKES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fakes")


def _binary(version=twoway_events.PROBE_VERSION):
    """A small program that answers --version like the probe."""
    return ("#!/bin/sh\necho 'Proton Drive CLI "
            "external-drive-proton_drive_cli_sync@%s'\n" % version).encode()


class _Answer(io.BytesIO):
    def __init__(self, data, length=True):
        super().__init__(data)
        self.headers = {"Content-Length": str(len(data))} if length else {}


def _opener(data, length=True):
    return lambda url: _Answer(data, length)


@pytest.fixture
def expect(monkeypatch):
    """Make the application expect ``data``."""
    def _expect(data):
        monkeypatch.setattr(twoway_events, "PROBE_SHA256",
                            hashlib.sha256(data).hexdigest())
    return _expect


@pytest.fixture
def where(tmp_path):
    """An empty folder of its own (tmp_path also holds the test's home)."""
    path = tmp_path / "install"
    path.mkdir()
    return path


def test_the_expected_probe_is_put_in_place_and_the_old_one_kept(
        where, expect):
    tmp_path = where
    data = _binary()
    expect(data)
    old = tmp_path / "proton-sync-events"
    old.write_bytes(b"OLD")
    seen = []
    ok, message, path = twoway_events.install_probe(
        progress=lambda d, t: seen.append((d, t)), target_dir=str(tmp_path),
        opener=_opener(data))
    assert ok, message
    assert path == str(old)
    assert old.read_bytes() == data
    assert os.access(path, os.X_OK)
    assert (tmp_path / "proton-sync-events.previous").read_bytes() == b"OLD"
    assert seen[-1] == (len(data), len(data))
    assert not (tmp_path / ".proton-sync-events.download").exists()


def test_another_file_is_refused_and_nothing_replaced(where, expect):
    tmp_path = where
    expect(_binary())
    old = tmp_path / "proton-sync-events"
    old.write_bytes(b"OLD")
    ok, message, path = twoway_events.install_probe(
        target_dir=str(tmp_path), opener=_opener(_binary() + b"#tampered\n"))
    assert not ok and path is None
    assert "SHA-256" in message
    assert old.read_bytes() == b"OLD"
    assert sorted(os.listdir(tmp_path)) == ["proton-sync-events"]


def test_another_version_is_refused_and_nothing_replaced(where, expect):
    tmp_path = where
    data = _binary("0.6.0-alpha")
    expect(data)                    # the right file, but it says 0.6.0
    ok, message, _path = twoway_events.install_probe(
        target_dir=str(tmp_path), opener=_opener(data))
    assert not ok
    assert "0.6.0-alpha" in message and twoway_events.PROBE_VERSION in message
    assert os.listdir(tmp_path) == []


def test_a_failed_download_leaves_nothing(where, expect):
    tmp_path = where
    expect(_binary())

    def broken(url):
        raise OSError("network down")
    ok, message, _path = twoway_events.install_probe(
        target_dir=str(tmp_path), opener=broken)
    assert not ok and "network down" in message
    assert os.listdir(tmp_path) == []


def test_the_download_address_names_the_expected_version():
    url = twoway_events.probe_download_url()
    assert url.endswith("/probe-v%s/%s" % (twoway_events.PROBE_VERSION,
                                          twoway_events.PROBE_ASSET))
    assert url.startswith("https://github.com/")


def test_the_install_state_and_its_memory(tmp_path, monkeypatch):
    monkeypatch.setattr("config.DATA_DIR", str(tmp_path / "data"),
                        raising=False)
    monkeypatch.setattr(twoway_events, "appconfig",
                        __import__("config"), raising=False)
    probe = tmp_path / "proton-sync-events"
    monkeypatch.setattr(twoway_events, "probe_path", lambda: None)
    assert twoway_events.probe_install_state() == (
        twoway_events.PROBE_MISSING, None)
    probe.write_bytes(_binary())
    probe.chmod(0o755)
    monkeypatch.setattr(twoway_events, "probe_path", lambda: str(probe))
    assert twoway_events.probe_install_state() == (
        twoway_events.PROBE_OK, twoway_events.PROBE_VERSION)
    assert (tmp_path / "data" / "probe-version.json").exists()
    probe.write_bytes(_binary("0.6.0-alpha"))       # another file: read again
    assert twoway_events.probe_install_state() == (
        twoway_events.PROBE_OTHER, "0.6.0-alpha")
    probe.write_bytes(b"#!/bin/sh\nexit 3\n")       # no version: not kept
    assert twoway_events.probe_install_state() == (
        twoway_events.PROBE_UNKNOWN, None)
    assert "0.6.0" in (tmp_path / "data" / "probe-version.json").read_text()


def test_the_engine_installs_it_on_request(tmp_path, engine, write_mappings):
    cfg = write_mappings([])
    # 10.5 MiB: eleven pieces of the 1 MiB read, the first one under 10 %.
    data = _binary() + b"exit 0\n" + b"#" * (21 * 512 * 1024 - len(_binary()) - 7)
    folder = tmp_path / "release" / ("probe-v" + twoway_events.PROBE_VERSION)
    folder.mkdir(parents=True)
    (folder / twoway_events.PROBE_ASSET).write_bytes(data)
    target = tmp_path / "bin"
    os.environ["ENGINE_TEST_PATCH"] = (
        "import twoway_events\n"
        "twoway_events.PROBE_RELEASES = %r\n"
        "twoway_events.PROBE_SHA256 = %r\n"
        "twoway_events.probe_install_dir = lambda: %r\n") % (
            (tmp_path / "release").as_uri(), hashlib.sha256(data).hexdigest(),
            str(target))
    try:
        result = engine(cfg, "--install-probe", full_check=False)
    finally:
        del os.environ["ENGINE_TEST_PATCH"]
    assert result.returncode == 0, result.stdout + result.stderr
    assert (target / "proton-sync-events").read_bytes() == data
    assert "auth login" in result.stdout
    # One line for each ten crossed, from 10 % to 100 %, none other.
    shown = [line.strip() for line in result.stdout.splitlines()
             if line.strip().endswith("% downloaded")]
    assert shown == ["%d %% downloaded" % p for p in range(10, 101, 10)]


def test_a_pass_says_when_another_version_is_installed(
        tmp_path, engine, write_mappings, local_tree, monkeypatch):
    target = tmp_path / "probebin"
    target.mkdir()
    for name in ("fake_probe.py", "remote_state.py"):
        shutil.copy(os.path.join(FAKES, name), target / name)
    shutil.copy(target / "fake_probe.py", target / "proton-sync-events")
    (target / "proton-sync-events").chmod(0o755)
    monkeypatch.setenv("PATH", str(target) + os.pathsep + os.environ["PATH"])
    src = local_tree({"Up/u.txt": (b"U", 1_000_000_000)})
    cfg = write_mappings([{"type": "folder", "source": str(src / "Up"),
                           "dest_parent": "/my-files/Backups"}])
    monkeypatch.setenv("FAKE_PROBE_VERSION", "0.6.0-alpha")
    result = engine(cfg, full_check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert ("Events probe 0.6.0-alpha installed, this version expects "
            + twoway_events.PROBE_VERSION) in result.stdout
    monkeypatch.setenv("FAKE_PROBE_VERSION", twoway_events.PROBE_VERSION)
    for path in engine.isolated_home.rglob("probe-version.json"):
        path.unlink()
    result = engine(cfg, full_check=False)
    assert "Events probe 0.6.0" not in result.stdout


def test_the_release_workflow_reads_what_the_application_expects():
    """The workflow finds the version and the fingerprint by reading
    twoway_events.py; if their form changes, it must still find them."""
    import re
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    workflow = open(os.path.join(here, ".github", "workflows",
                                 "probe-release.yml"), encoding="utf-8").read()
    assert "PROBE_VERSION" in workflow and "PROBE_SHA256" in workflow
    text = open(os.path.join(here, "twoway_events.py"), encoding="utf-8").read()
    version = re.search(r'^PROBE_VERSION = "([^"]+)"', text, re.M).group(1)
    parts = re.search(r'^PROBE_SHA256 = \(([^)]*)\)', text, re.M).group(1)
    assert version == twoway_events.PROBE_VERSION
    assert "".join(parts.split('"')[1::2]) == twoway_events.PROBE_SHA256
    assert len(twoway_events.PROBE_SHA256) == 64
    assert ("ASSET: " + twoway_events.PROBE_ASSET) in workflow


def test_the_engine_says_when_the_probe_is_already_signed_in(
        tmp_path, engine, write_mappings):
    """A probe replaced keeps its session (it is in the keyring, not in the
    file): the engine says so instead of asking to sign it in."""
    cfg = write_mappings([])
    data = ("#!/bin/sh\n"
            "if [ \"$1\" = auth ]; then echo '{\"signedIn\": true, "
            "\"primaryEmail\": \"a@b\", \"emails\": [\"a@b\"]}'; exit 0; fi\n"
            "echo 'Proton Drive CLI external-drive-proton_drive_cli_sync@%s'\n"
            % twoway_events.PROBE_VERSION).encode()
    folder = tmp_path / "release" / ("probe-v" + twoway_events.PROBE_VERSION)
    folder.mkdir(parents=True)
    (folder / twoway_events.PROBE_ASSET).write_bytes(data)
    target = tmp_path / "bin"
    os.environ["ENGINE_TEST_PATCH"] = (
        "import twoway_events\n"
        "twoway_events.PROBE_RELEASES = %r\n"
        "twoway_events.PROBE_SHA256 = %r\n"
        "twoway_events.probe_install_dir = lambda: %r\n"
        "twoway_events.probe_path = lambda: %r\n") % (
            (tmp_path / "release").as_uri(), hashlib.sha256(data).hexdigest(),
            str(target), str(target / "proton-sync-events"))
    try:
        result = engine(cfg, "--install-probe", full_check=False)
    finally:
        del os.environ["ENGINE_TEST_PATCH"]
    assert result.returncode == 0, result.stdout + result.stderr
    assert "It is already signed in to a@b." in result.stdout
    assert "auth login" not in result.stdout
    assert "auth status" in result.stdout


def test_the_path_note_starts_its_own_paragraph(where, expect):
    """The folder is followed by the note on the PATH on a paragraph of its
    own: run together, the path and the next sentence read as one."""
    data = _binary()
    expect(data)
    ok, message, path = twoway_events.install_probe(
        target_dir=str(where), opener=_opener(data))
    assert ok, message
    assert message.endswith(".")
    assert path + "\n\nThis folder is not on the PATH" in message
