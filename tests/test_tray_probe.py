"""The tray icon warns when the two-way sync is paused by the events probe.

probe-status.json (written by the engine and the editor) says whether the
probe is signed in, and to which account. The icon turns to its "action to do"
look with one line in the tooltip, but only when a mappings file in service
holds a two-way mapping the engine would run: an old state must not alert
someone who has none. All tested through the pure functions, without GTK.
"""

import json
import time

import pytest

tray = pytest.importorskip("tray_indicator")


def _write(tmp_path, name, doc):
    path = tmp_path / name
    path.write_text(json.dumps(doc), encoding="utf-8")
    return str(path)


TWOWAY = {"type": "folder", "source": "/h/Two", "dest_parent": "/my-files",
          "direction": "twoway", "source_kind": "local"}


@pytest.mark.parametrize("doc, expected", [
    (None, None),
    ({"state": "signed-in", "same_account": True}, None),
    ({"state": "signed-in", "same_account": None}, None),
    ({"state": "signed-in", "same_account": False}, "another Proton account"),
    ({"state": "signed-out"}, "not signed in"),
    ({"state": "no-answer"}, "did not answer"),
    ({"state": "missing"}, "not installed"),
    ({"state": "too-old"}, "too old"),
    ({"state": "broken"}, "could not run"),
])
def test_each_probe_state_gives_its_sentence(doc, expected):
    said = tray.probe_problem(doc)
    if expected is None:
        assert said is None
    else:
        assert expected in said


def test_has_twoway_uses_the_engine_rule(tmp_path):
    assert tray.has_twoway(_write(tmp_path, "a.json", {"sync_mappings": [TWOWAY]}))
    # Upload mappings only, a list file, a missing or unreadable file: no.
    assert not tray.has_twoway(_write(tmp_path, "b.json", {"mappings": [
        {"type": "folder", "source": "/h/Up", "dest_parent": "/my-files"}]}))
    assert not tray.has_twoway(_write(tmp_path, "c.json", [TWOWAY]))
    assert not tray.has_twoway(str(tmp_path / "missing.json"))
    (tmp_path / "bad.json").write_text("{", encoding="utf-8")
    assert not tray.has_twoway(str(tmp_path / "bad.json"))
    # An entry the engine would not run (no source) does not count.
    broken = dict(TWOWAY, source="")
    assert not tray.has_twoway(_write(tmp_path, "d.json", {"sync_mappings": [broken]}))
    # "direction" under "mappings" stays an upload mapping for the engine.
    assert not tray.has_twoway(_write(tmp_path, "e.json", {"mappings": [TWOWAY]}))


def test_the_warning_needs_a_two_way_mapping_in_service(tmp_path, monkeypatch):
    monkeypatch.setattr(tray, "PROBE_STATUS_FILE",
                        _write(tmp_path, "probe-status.json", {"state": "signed-out"}))
    plain = _write(tmp_path, "plain.json", {"mappings": []})
    both = _write(tmp_path, "both.json", {"sync_mappings": [TWOWAY]})
    # Neither the scheduled file nor the real-time one has a two-way mapping.
    assert tray.current_probe_problem({"mappings_path": plain}, plain) is None
    # The scheduled file has one.
    assert "not signed in" in tray.current_probe_problem(None, both)
    # The real-time file has one.
    assert "not signed in" in tray.current_probe_problem({"mappings_path": both}, plain)


def test_the_pause_comes_after_degraded_and_before_the_nas_scripts():
    now = time.time()
    fresh = {"ts": now, "cycle_seconds": 30}
    assert tray.decide_state(fresh, now, "x") == "twoway_paused"
    assert tray.decide_state(dict(fresh, nas_scripts_stale=True), now, "x") == "twoway_paused"
    assert tray.decide_state(dict(fresh, nas_scripts_stale=True), now, None) == "scripts_stale"
    assert tray.decide_state(dict(fresh, auth_ok=False), now, "x") == "expired"
    assert tray.decide_state(None, now, "x") == "stopped"
    assert tray.decide_state(fresh, now, None) == "ok"


def test_the_tooltip_carries_the_probe_sentence():
    now = time.time()
    fresh = {"ts": now, "cycle_seconds": 30}
    text = tray.build_tooltip(fresh, "twoway_paused", "The events probe is not signed in")
    assert "two-way sync paused" in text
    assert "The events probe is not signed in" in text
