"""Where the events probe is found: next to the scripts, then ~/.local/bin,
then the PATH — the same rule for the engine and the real-time consumer.

A systemd service started before the session opens may not have ~/.local/bin
on its PATH, so the folder the installation uses is looked at by name.
"""
import os

import paths
import realtime_consumer
import twoway_events

NAME = "proton-sync-events"


def _probe(folder):
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / NAME
    path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    path.chmod(0o755)
    return str(path)


def _setup(tmp_path, monkeypatch, path_dirs=()):
    home = tmp_path / "probe-home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", os.pathsep.join(str(d) for d in path_dirs))
    return home


def test_next_to_the_scripts_comes_first(tmp_path, monkeypatch):
    home = _setup(tmp_path, monkeypatch)
    app = tmp_path / "app"
    here = _probe(app)
    _probe(home / ".local" / "bin")
    assert paths.resolve_probe(str(app)) == here


def test_local_bin_is_found_without_being_on_the_path(tmp_path, monkeypatch):
    home = _setup(tmp_path, monkeypatch, path_dirs=[tmp_path / "empty"])
    user = _probe(home / ".local" / "bin")
    assert paths.resolve_probe(str(tmp_path / "app")) == user


def test_the_path_comes_last(tmp_path, monkeypatch):
    other = tmp_path / "other"
    _setup(tmp_path, monkeypatch, path_dirs=[other])
    found = _probe(other)
    assert paths.resolve_probe(str(tmp_path / "app")) == found


def test_nothing_found(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch, path_dirs=[tmp_path / "empty"])
    assert paths.resolve_probe(str(tmp_path / "app")) is None


def test_engine_and_consumer_follow_the_same_rule(tmp_path, monkeypatch):
    home = _setup(tmp_path, monkeypatch, path_dirs=[tmp_path / "empty"])
    # The repository has no probe next to its scripts in the test run.
    assert twoway_events.probe_path() is None
    assert realtime_consumer.probe_installed() is False
    user = _probe(home / ".local" / "bin")
    assert twoway_events.probe_path() == user
    assert realtime_consumer.probe_installed() is True
