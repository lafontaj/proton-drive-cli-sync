"""Sync mode in the Tk editor: round trip, mode switch, warnings, refusals.

The load/save/warning tests use a stub (no display). The dialog tests need Tk
and a display (Xvfb is enough) and are skipped without one.
"""

import json
import os
import types

import pytest

tk = pytest.importorskip("tkinter")

import mapping_keys as mk


def _m(source, dest, **extra):
    m = {"type": "folder", "source": source, "dest_parent": dest}
    m.update(extra)
    return m


def _tw(source, dest, **extra):
    return _m(source, dest, direction="twoway", **extra)


def _stub(ed):
    stub = types.SimpleNamespace(
        mappings=[], global_exclusions={"names": [], "patterns": []},
        _extra_top={}, config_path=None,
        status=types.SimpleNamespace(set=lambda *_a: None),
        _set_dirty=lambda *_a: None, _refresh_tree=lambda: None,
        _update_excl_summary=lambda: None, _auto_push_mappings=lambda *_a: None,
        _warn_revisions_unsupported=lambda: None,
        _warn_permanent_delete_unsupported=lambda: None,
        _warn_cross_file_conflicts=lambda: None,
        _refresh_probe_line=lambda **_k: None,
    )
    stub._warn_arrival_conflicts = lambda: ed.MappingEditor._warn_arrival_conflicts(stub)
    stub._warn_twoway_conflicts = lambda: ed.MappingEditor._warn_twoway_conflicts(stub)
    stub._twoway_mappings = lambda: ed.MappingEditor._twoway_mappings(stub)
    return stub


@pytest.fixture
def ed():
    return pytest.importorskip("proton_mapping_editor")


@pytest.fixture
def shown(ed, monkeypatch):
    seen = []
    monkeypatch.setattr(ed, "dlg_warning", lambda *a, **k: seen.append(a[1]))
    # A real error dialog would wait for a click forever under Xvfb.
    monkeypatch.setattr(ed, "dlg_error", lambda *a, **k: seen.append(a[1]))
    return seen


def _load(ed, stub, path, doc):
    path.write_text(json.dumps(doc), encoding="utf-8")
    ed.MappingEditor._load(stub, str(path))


def _save(ed, stub, path):
    ed.MappingEditor._save(stub, str(path))
    return json.loads(path.read_text(encoding="utf-8"))


# ── Round trip ───────────────────────────────────────────────────────────────

_GLOBAL = {"names": ["tmp"], "patterns": []}
_DOCS = {
    "plain list": [_m("/h/Docs", "/my-files/S")],
    "two-way entry with unknown keys": {
        "exclusions": _GLOBAL, "mappings": [_m("/h/Docs", "/my-files/S")],
        "sync_mappings": [_tw("/h/Share", "/my-files", conflict_mode="keep_both",
                              future_key={"a": [1, 2]})]},
    "unknown direction, malformed entries": {
        "exclusions": _GLOBAL, "mappings": [_m("/h/Docs", "/my-files/S")],
        "sync_mappings": [_m("/h/Dl", "/my-files", direction="download"), 7,
                          _tw("/h/Share", "/my-files"), {"direction": "twoway"},
                          _tw("/h/Other", "/my-files/O", type="album")]},
    "sync_mappings is a string": {
        "exclusions": _GLOBAL, "mappings": [], "sync_mappings": "later"},
    "sync_mappings is an object": {
        "exclusions": _GLOBAL, "mappings": [], "sync_mappings": {"a": 1}},
    "sync_mappings is null": {
        "exclusions": _GLOBAL, "mappings": [], "sync_mappings": None},
    "sync_mappings is empty": {
        "exclusions": _GLOBAL, "mappings": [], "sync_mappings": []},
    "only two-way entries": {
        "exclusions": _GLOBAL, "mappings": [], "sync_mappings": [_tw("/h/S", "/my-files")]},
}


@pytest.mark.parametrize("name", list(_DOCS))
def test_save_without_an_edit_leaves_the_file_as_it_was(ed, shown, tmp_path, name):
    stub = _stub(ed)
    path = tmp_path / "mappings.json"
    _load(ed, stub, path, _DOCS[name])
    assert _save(ed, stub, path) == _DOCS[name]


def test_plain_list_stays_a_plain_list(ed, shown, tmp_path):
    stub = _stub(ed)
    path = tmp_path / "mappings.json"
    _load(ed, stub, path, _DOCS["plain list"])
    assert isinstance(_save(ed, stub, path), list)


@pytest.mark.parametrize("wrap", [lambda m: m, lambda m: {"mappings": m}],
                         ids=["plain list", "object"])
def test_direction_under_mappings_stays_an_upload(ed, shown, tmp_path, wrap):
    # The engine runs everything under "mappings" as an upload, whatever its
    # "direction" says, so opening and saving must not turn it into two-way.
    entry = {"type": "folder", "source": "/h/Docs", "dest_parent": "/my-files"}
    stub = _stub(ed)
    path = tmp_path / "mappings.json"
    _load(ed, stub, path, wrap([dict(entry, direction="twoway")]))
    assert [ed.sync_mode(m) for m in stub.mappings] == ["upload"]
    saved = _save(ed, stub, path)
    assert "sync_mappings" not in saved
    assert (saved if isinstance(saved, list) else saved["mappings"]) == [entry]


def test_two_way_entries_are_shown_after_the_upload_ones(ed, shown, tmp_path):
    stub = _stub(ed)
    _load(ed, stub, tmp_path / "m.json", _DOCS["unknown direction, malformed entries"])
    assert [(m["source"], mk.sync_mode(m)) for m in stub.mappings] == [
        ("/h/Docs", "upload"), ("/h/Share", "twoway")]


# ── Mode switch ──────────────────────────────────────────────────────────────

def test_switching_the_mode_moves_the_entry_once_each_way(ed, shown, tmp_path):
    stub = _stub(ed)
    path = tmp_path / "m.json"
    _load(ed, stub, path, {"exclusions": _GLOBAL, "mappings": [
        _m("/h/Docs", "/my-files/S", allow_delete=True, future="x"),
        _m("/h/Pics", "/my-files/P")]})
    mk.set_sync_mode(stub.mappings[0], "twoway")
    saved = _save(ed, stub, path)
    assert [m["source"] for m in saved["mappings"]] == ["/h/Pics"]
    assert [m["source"] for m in saved["sync_mappings"]] == ["/h/Docs"]
    entry = saved["sync_mappings"][0]
    assert entry["direction"] == "twoway" and entry["future"] == "x"
    # A two-way entry never appears under "mappings".
    assert all("direction" not in m for m in saved["mappings"])
    # And back: the stale direction goes, the entry returns to "mappings".
    ed.MappingEditor._load(stub, str(path))
    mk.set_sync_mode(stub.mappings[-1], "upload")
    saved = _save(ed, stub, path)
    assert sorted(m["source"] for m in saved["mappings"]) == ["/h/Docs", "/h/Pics"]
    assert "sync_mappings" not in saved or saved["sync_mappings"] == []
    assert all("direction" not in m for m in saved["mappings"])


def test_a_new_two_way_mapping_is_written_under_sync_mappings(ed, shown, tmp_path):
    stub = _stub(ed)
    path = tmp_path / "m.json"
    _load(ed, stub, path, [_m("/h/Docs", "/my-files/S")])
    stub.mappings.append(_tw("/h/New", "/my-files"))
    saved = _save(ed, stub, path)
    assert isinstance(saved, dict)
    assert [m["source"] for m in saved["mappings"]] == ["/h/Docs"]
    assert [m["source"] for m in saved["sync_mappings"]] == ["/h/New"]


# ── Warnings for the six relations ───────────────────────────────────────────

_RELATIONS = [
    ("local-same", _tw("/h/Docs", "/d1"), _m("/h/Docs", "/d2")),
    ("local-parent", _tw("/h", "/d1"), _m("/h/Docs", "/d2")),
    ("local-child", _tw("/h/Docs/sub", "/d1"), _m("/h/Docs", "/d2")),
    ("arrival-same", _tw("/a/Docs", "/Proton"), _m("/b/Docs", "/Proton")),
    ("arrival-inside", _tw("/a/sub", "/Proton/Docs"), _m("/b/Docs", "/Proton")),
    ("arrival-contains", _tw("/a/Docs", "/Proton"), _m("/b/sub", "/Proton/Docs")),
]


@pytest.mark.parametrize("reason,two,other", _RELATIONS, ids=[r[0] for r in _RELATIONS])
def test_each_relation_warns_on_load_and_on_save(ed, shown, tmp_path, reason, two, other):
    assert mk.sync_mapping_conflicts([two], [other])[0][0] == reason
    stub = _stub(ed)
    path = tmp_path / "m.json"
    _load(ed, stub, path, {"mappings": [other], "sync_mappings": [two]})
    assert len(shown) == 1
    for text in (shown[0],):
        assert text.startswith("⚠")
        assert two["source"] in text and other["source"] in text
        assert "will not sync until this is fixed" in text
    shown.clear()
    saved = _save(ed, stub, path)
    assert len(shown) == 1 and shown[0].startswith("⚠")
    # The mapping stays in the file.
    assert [m["source"] for m in saved["sync_mappings"]] == [two["source"]]


def test_two_way_pair_is_named_once(ed, shown, tmp_path):
    stub = _stub(ed)
    _load(ed, stub, tmp_path / "m.json", {
        "mappings": [], "sync_mappings": [_tw("/h/Docs", "/d1"), _tw("/h/Docs", "/d2")]})
    assert len(shown) == 1
    assert shown[0].count("⚠") == 1


def test_no_warning_without_a_conflict(ed, shown, tmp_path):
    stub = _stub(ed)
    _load(ed, stub, tmp_path / "m.json", {
        "mappings": [_m("/h/Docs", "/my-files/S")],
        "sync_mappings": [_tw("/h/Share", "/my-files")]})
    assert shown == []


def test_upload_checks_ignore_two_way_mappings(ed, shown, tmp_path):
    # Two upload mappings on one arrival folder still warn (existing check);
    # a two-way one on the same folder is the two-way warning's business.
    stub = _stub(ed)
    stub._warn_twoway_conflicts = lambda: None
    _load(ed, stub, tmp_path / "m.json", {
        "mappings": [_m("/h/Photos", "/my-files/S")],
        "sync_mappings": [_tw("/n/Photos", "/my-files/S")]})
    assert shown == []


# ── Cross-file warning, a two-way mapping on either side ─────────────────────

def _write(path, doc):
    path.write_text(json.dumps(doc), encoding="utf-8")
    return str(path)


@pytest.mark.parametrize("here_two,there_two", [(True, False), (False, True), (True, True)],
                         ids=["here", "there", "both"])
def test_cross_file_warning_sees_two_way_on_either_side(
        ed, shown, tmp_path, monkeypatch, here_two, there_two):
    mine = (_tw if here_two else _m)("/h/Docs", "/my-files/S")
    theirs = (_tw if there_two else _m)("/h/Docs", "/my-files/O")
    other = _write(tmp_path / "other.json", {
        "mappings": [] if there_two else [theirs],
        "sync_mappings": [theirs] if there_two else []})
    here = tmp_path / "here.json"
    stub = _stub(ed)
    stub.config_path = str(here)
    stub.mappings = [mine]
    monkeypatch.setattr(ed, "running_mappings_files", lambda: [str(here), other])
    monkeypatch.setattr(ed, "file_in_service", lambda *_a: True)
    ed.MappingEditor._warn_cross_file_conflicts(stub)
    assert len(shown) >= 1
    assert shown[0].startswith("⚠") and "/h/Docs" in shown[0]
    if here_two:
        assert "will not sync until this is fixed" in shown[0]
    else:
        assert "Deletions" in shown[0]


# ── Dialog and refusals (needs a display) ────────────────────────────────────

@pytest.fixture
def host(ed, monkeypatch, shown):
    try:
        obj = ed.MappingEditor.__new__(ed.MappingEditor)
        tk.Tk.__init__(obj)
    except tk.TclError:
        pytest.skip("no display")
    obj.withdraw()
    obj.mappings = []
    obj.config_path = None
    obj.global_exclusions = {"names": [], "patterns": []}
    monkeypatch.setattr(ed, "running_mappings_files", lambda: [])
    monkeypatch.setattr(ed, "file_in_service", lambda *_a: False)
    yield obj
    try:
        obj.destroy()
    except tk.TclError:
        pass


def _walk(widget):
    for child in widget.winfo_children():
        yield child
        yield from _walk(child)


def _text(w):
    try:
        return str(w.cget("text"))
    except tk.TclError:
        return None


def _find(dlg, text):
    for w in _walk(dlg):
        if _text(w) == text:
            return w
    raise AssertionError(f"no widget {text!r}")


def _drive(ed, monkeypatch, steps):
    """Replace wait_window: run steps(dlg) on the open dialog, then close it."""
    def fake(self, dlg):
        steps(dlg)
        if dlg.winfo_exists():
            dlg.destroy()
    monkeypatch.setattr(ed.MappingEditor, "wait_window", fake)


def _entries(dlg):
    return [w for w in _walk(dlg) if w.winfo_class() == "TEntry"]


def test_dialog_offers_the_mode_and_saves_two_way(ed, host, monkeypatch, shown):
    def steps(dlg):
        e = _entries(dlg)
        e[0].delete(0, "end"); e[0].insert(0, "/h/Share")
        _find(dlg, "Two-way").invoke()
        _find(dlg, "Local (internal disk)").invoke()
        _find(dlg, "OK").invoke()
    _drive(ed, monkeypatch, steps)
    new = host._mapping_dialog("folder")
    assert new is not None and mk.sync_mode(new) == "twoway"
    assert new["direction"] == "twoway" and new["type"] == "folder"
    assert new["source_kind"] == "local" and "allow_delete" not in new


_ALLOW = "Allow this mapping to delete on Proton what was deleted locally"


def test_two_way_offers_the_source_type_without_deletion(ed, host, monkeypatch, shown):
    seen = {}

    def steps(dlg):
        assert "selected" not in _find(dlg, _ALLOW).state()
        dlg.update()
        seen["upload"] = str(_find(dlg, "Local (internal disk)").cget("state"))
        _find(dlg, "Two-way").invoke()
        dlg.update()
        seen["twoway"] = str(_find(dlg, "Local (internal disk)").cget("state"))
    _drive(ed, monkeypatch, steps)
    host._mapping_dialog("folder")
    assert seen == {"upload": "disabled", "twoway": "normal"}


def test_two_way_without_a_source_type_is_not_saved(ed, host, monkeypatch, shown):
    def steps(dlg):
        e = _entries(dlg)
        e[0].delete(0, "end"); e[0].insert(0, "/h/Share")
        _find(dlg, "Two-way").invoke()
        for w in _walk(dlg):        # whatever detection preselected
            if (w.winfo_class() == "TRadiobutton"
                    and str(w.cget("text")) == "Local (internal disk)"):
                dlg.setvar(str(w.cget("variable")), "")
        _find(dlg, "OK").invoke()
    _drive(ed, monkeypatch, steps)
    assert host._mapping_dialog("folder") is None
    assert any("two-way mapping downloads into its source" in t for t in shown)


def test_editing_a_two_way_mapping_keeps_its_source_type(ed, host, monkeypatch, shown):
    old = _tw("/h/Share", "/my-files", source_kind="nfs")

    def steps(dlg):
        _find(dlg, "OK").invoke()
    _drive(ed, monkeypatch, steps)
    new = host._mapping_dialog("folder", old)
    assert new is not None and new["source_kind"] == "nfs"
    assert "allow_delete" not in new


def test_upload_without_deletion_still_writes_no_source_type(ed, host, monkeypatch, shown):
    def steps(dlg):
        e = _entries(dlg)
        e[0].delete(0, "end"); e[0].insert(0, "/h/Share")
        _find(dlg, "OK").invoke()
    _drive(ed, monkeypatch, steps)
    new = host._mapping_dialog("folder")
    assert new is not None and mk.sync_mode(new) == "upload"
    assert "source_kind" not in new


_TRASH_UPLOAD = ("What is deleted here goes to the Proton trash, recoverable "
                 "until you empty it.")
_TRASH_TWOWAY = ("Deleted here → it goes to the Proton trash. Deleted on Proton → "
                 "it is deleted here; the deleted version stays in the Proton "
                 "trash. Recoverable until you empty it.")
_KEEP = ("Keep already-uploaded files and folders on Proton once they are excluded")
_KEPT_ACTIVE = ("NFS (network/NAS)", "Local (internal disk)")


def _has_text(dlg, text):
    return any(_text(w) == text for w in _walk(dlg))


def test_dialog_keeps_the_deletion_controls_for_two_way(ed, host, monkeypatch, shown):
    seen = {}

    def state(dlg, text):
        return str(_find(dlg, text).cget("state"))

    def snapshot(dlg):
        got = {t: state(dlg, t) for t in (_KEEP, *_KEPT_ACTIVE)}
        got["upload text"] = _has_text(dlg, _TRASH_UPLOAD)
        got["twoway text"] = _has_text(dlg, _TRASH_TWOWAY)
        return got

    def steps(dlg):
        allow = _find(dlg, "Allow this mapping to delete on Proton what was "
                           "deleted locally")
        if "selected" not in allow.state():
            allow.invoke()
        dlg.update()
        seen["upload"] = snapshot(dlg)
        _find(dlg, "Two-way").invoke()
        dlg.update()
        seen["twoway"] = snapshot(dlg)
        seen["twoway label"] = _has_text(
            dlg, "Allow this mapping to propagate deletions both ways")
        allow.invoke()                  # deletions off: nothing to keep
        dlg.update()
        seen["twoway off"] = snapshot(dlg)
        allow.invoke()
        dlg.update()
        _find(dlg, "Upload").invoke()
        dlg.update()
        seen["back"] = snapshot(dlg)
    _drive(ed, monkeypatch, steps)
    host._mapping_dialog("folder")
    assert seen["upload"][_KEEP] == "normal"
    # Keeping a mapping's own exclusions on Proton holds in both modes.
    assert seen["twoway"][_KEEP] == "normal"
    assert seen["twoway off"][_KEEP] == "disabled"
    # allow_delete and the source kind stay available.
    for t in _KEPT_ACTIVE:
        assert seen["twoway"][t] == "normal"
    # No choice of deletion mode any more: a sentence says where it goes.
    assert seen["upload"]["upload text"] and not seen["upload"]["twoway text"]
    assert seen["twoway"]["twoway text"] and not seen["twoway"]["upload text"]
    assert seen["back"] == seen["upload"]
    # In two-way the box says what it allows: deletions both ways.
    assert seen["twoway label"]


def test_dialog_has_no_orphan_trash_radio(ed, host, monkeypatch, shown):
    seen = {}

    def steps(dlg):
        seen["radio"] = _has_text(dlg, "Proton trash (recoverable)")
    _drive(ed, monkeypatch, steps)
    host._mapping_dialog("folder")
    assert seen["radio"] is False


def test_a_file_mapping_cannot_be_set_to_two_way(ed, host, monkeypatch, shown):
    seen = {}

    def steps(dlg):
        radio = _find(dlg, "Two-way")
        seen["state"] = str(radio.cget("state"))
    _drive(ed, monkeypatch, steps)
    host._mapping_dialog("file")
    assert seen["state"] == "disabled"


def test_on_ok_refuses_two_way_for_a_file_mapping(ed, host, monkeypatch, shown):
    # Defence in depth: a file mapping whose variable says two-way is refused.
    def steps(dlg):
        e = _entries(dlg)
        e[0].delete(0, "end"); e[0].insert(0, "/h/notes.txt")
        for w in _walk(dlg):
            if w.winfo_class() == "TRadiobutton" and str(w.cget("text")) == "Two-way":
                dlg.setvar(str(w.cget("variable")), "twoway")
        _find(dlg, "OK").invoke()
    _drive(ed, monkeypatch, steps)
    assert host._mapping_dialog("file") is None
    assert any(t.startswith("⚠") for t in shown)


def test_editing_keeps_unknown_keys_and_drops_a_stale_direction(ed, host, monkeypatch, shown):
    old = _tw("/h/Share", "/my-files", future={"a": 1})

    def steps(dlg):
        _find(dlg, "Upload").invoke()
        _find(dlg, "OK").invoke()
    _drive(ed, monkeypatch, steps)
    new = host._mapping_dialog("folder", old)
    assert new is not None
    assert mk.sync_mode(new) == "upload" and "direction" not in new
    assert new["future"] == {"a": 1}


# ── Refusals ─────────────────────────────────────────────────────────────────

def _selection(host, *indexes):
    host.tree = types.SimpleNamespace(selection=lambda: tuple(str(i) for i in indexes))


def _ready_to_run(host, monkeypatch, ed, tmp_path, mappings, *selected):
    """A host that has a file, no sync running, a selection, and whose engine
    runs are captured: returns the list of (cmds, kind, n) it was asked for."""
    host.config_path = str(tmp_path / "m.json")
    host.dirty = False
    host.sync_process = None
    host.mappings = mappings
    _selection(host, *selected)
    monkeypatch.setattr(ed, "DEFAULT_ENGINE", __file__)
    runs = []
    host._orchestrated_run = lambda cmds, kind, n: runs.append((cmds, kind, n))
    host._prime_tick = lambda: None
    host.status = types.SimpleNamespace(set=lambda *_a: None)
    for b in ("prime_button", "reset_button", "run_button", "cache_stop_button"):
        setattr(host, b, types.SimpleNamespace(configure=lambda **k: None))

    class Inline:
        def __init__(self, target=None, args=(), **_k):
            self.target, self.args = target, args

        def start(self):
            self.target(*self.args)
    monkeypatch.setattr(ed.threading, "Thread", Inline)
    return runs


def _yes(ed, monkeypatch, wipe=False):
    monkeypatch.setattr(ed, "dlg_confirm", lambda *a, **k: True)
    monkeypatch.setattr(ed, "dlg_confirm_checkbox", lambda *a, **k: (True, wipe))


_UP = _m("/h/Docs", "/my-files/S")
_TWO = _tw("/h/Share", "/my-files")


def test_two_way_only_reset_offers_no_wipe_box(ed, host, monkeypatch, shown, tmp_path):
    """A two-way mapping is never wiped: with only two-way mappings selected,
    the box is not offered at all."""
    runs = _ready_to_run(host, monkeypatch, ed, tmp_path, [_UP, _TWO], 1)
    asked = []
    monkeypatch.setattr(ed, "dlg_confirm", lambda *a, **k: asked.append(a[1]) or True)

    def no_box(*_a, **_k):
        raise AssertionError("the wipe box was offered")
    monkeypatch.setattr(ed, "dlg_confirm_checkbox", no_box)
    ed.MappingEditor.on_reset_mapping(host)
    assert len(runs) == 1 and shown == []
    assert "two-way" in asked[0]


def test_wipe_is_refused_when_a_two_way_mapping_is_among_the_selection(
        ed, host, monkeypatch, shown, tmp_path):
    runs = _ready_to_run(host, monkeypatch, ed, tmp_path, [_UP, _TWO], 0, 1)
    _yes(ed, monkeypatch, wipe=True)
    ed.MappingEditor.on_reset_mapping(host)
    assert runs == [] and len(shown) == 1 and shown[0].startswith("⚠")


def test_reset_of_a_two_way_mapping_forgets_it_then_runs_the_full_check(
        ed, host, monkeypatch, shown, tmp_path):
    runs = _ready_to_run(host, monkeypatch, ed, tmp_path, [_UP, _TWO], 1)
    _yes(ed, monkeypatch)
    ed.MappingEditor.on_reset_mapping(host)
    assert shown == []
    [(cmds, kind, n)] = runs
    assert kind == "reset" and n == 1
    assert cmds == [["python3", __file__, host.config_path, "-v",
                     "--accept-account-change", "--twoway-full-check",
                     "--twoway-reset", "--only-source", "/h/Share"]]
    # Nothing is deleted or purged: none of these flags.
    assert not {"--delete", "--reset-source", "--wipe-remote"} & set(cmds[0])


def test_reset_of_both_kinds_runs_the_reset_then_the_full_check(
        ed, host, monkeypatch, shown, tmp_path):
    runs = _ready_to_run(host, monkeypatch, ed, tmp_path, [_UP, _TWO], 0, 1)
    _yes(ed, monkeypatch)
    ed.MappingEditor.on_reset_mapping(host)
    [(cmds, _kind, n)] = runs
    assert n == 2 and len(cmds) == 2
    assert cmds[0][cmds[0].index("--reset-source") + 1] == "/h/Docs"
    assert "--twoway-full-check" not in cmds[0] and "/h/Share" not in cmds[0]
    assert "--twoway-full-check" in cmds[1] and "--delete" not in cmds[1]
    assert "--twoway-reset" in cmds[1]
    assert cmds[1][-2:] == ["--only-source", "/h/Share"]



# The two-way note is read before the question it bears on, not after it.

def test_priming_dialog_puts_the_two_way_note_before_the_question(
        ed, host, monkeypatch, shown, tmp_path):
    _ready_to_run(host, monkeypatch, ed, tmp_path, [_UP, _TWO])
    said = []
    monkeypatch.setattr(ed, "dlg_confirm", lambda _w, text, **k: said.append(text) or False)
    ed.MappingEditor.on_prime_cache(host)
    [text] = said
    note = text.index("Two-way mappings are not primed")
    assert text.rstrip().endswith("Start priming?")
    assert note < text.index("Start priming?")


def test_reset_dialog_puts_the_two_way_note_before_the_question(
        ed, host, monkeypatch, shown, tmp_path):
    _ready_to_run(host, monkeypatch, ed, tmp_path, [_UP, _TWO], 0, 1)
    said = []
    monkeypatch.setattr(ed, "dlg_confirm_checkbox",
                        lambda _w, text, **k: said.append(text) or (False, False))
    ed.MappingEditor.on_reset_mapping(host)
    [text] = said
    assert text.rstrip().endswith("Start reset?")
    assert text.index("Two-way mappings are not purged") < text.index("Start reset?")

def _ready_to_move(host, monkeypatch, ed, tmp_path, dest_doc, mappings):
    """A saved source file holding `mappings`, a picked destination file holding
    `dest_doc`, the first mapping selected, every dialog answered yes."""
    src, dest = tmp_path / "src.json", tmp_path / "dest.json"
    src.write_text(json.dumps({"mappings": [m for m in mappings if m.get("direction") != "twoway"],
                               "sync_mappings": [m for m in mappings if m.get("direction") == "twoway"]}),
                   encoding="utf-8")
    dest.write_text(json.dumps(dest_doc), encoding="utf-8")
    host.config_path = str(src)
    host.dirty = False
    host.mappings = mappings
    _selection(host, 0)
    host._pass_running_warn = lambda: False
    host._refresh_tree = lambda *a, **k: None
    host.status = types.SimpleNamespace(set=lambda *_a: None)
    # Caches live beside the test files, and the destination's names the same
    # account, so the identity check passes and no real cache is touched.
    host._cache_dir = lambda: str(tmp_path / "cache")
    (tmp_path / "cache").mkdir()
    (tmp_path / "cache" / "dest.cache").write_text(
        json.dumps({"__meta__": {"account": "me@proton.me"}}), encoding="utf-8")
    monkeypatch.setattr(ed, "pick_move_target", lambda *a, **k: str(dest))
    monkeypatch.setattr(ed, "dlg_confirm", lambda *a, **k: True)
    monkeypatch.setattr(ed, "dlg_info", lambda *a, **k: None)
    return src, dest


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_move_writes_a_two_way_mapping_into_the_targets_sync_mappings(
        ed, host, monkeypatch, shown, tmp_path):
    kept = _tw("/h/Photos", "/my-files/P")
    here = _tw("/h/Share", "/my-files/Share", conflict_mode="keep_both")
    there = _m("/h/Other", "/my-files/O")
    src, dest = _ready_to_move(host, monkeypatch, ed, tmp_path,
                               {"mappings": [there]}, [here, kept])
    ed.MappingEditor.on_move_mapping(host)
    assert shown == []
    moved = _read(dest)
    assert moved["mappings"] == [there]
    assert moved["sync_mappings"] == [here] and moved["sync_mappings"][0]["direction"] == "twoway"
    left = _read(src)
    assert left["sync_mappings"] == [kept] and not left.get("mappings")
    assert host.mappings == [kept]


def test_move_appends_to_the_targets_existing_two_way_mappings(
        ed, host, monkeypatch, shown, tmp_path):
    existing = _tw("/h/Other", "/my-files/Other")
    here = _tw("/h/Share", "/my-files/Share")
    _src, dest = _ready_to_move(host, monkeypatch, ed, tmp_path,
                                {"mappings": [], "sync_mappings": [existing]}, [here])
    ed.MappingEditor.on_move_mapping(host)
    assert shown == []
    assert _read(dest)["sync_mappings"] == [existing, here]


@pytest.mark.parametrize("dest_doc", [
    # A mapping lands in dest_parent + the source's name: here, /my-files/Share.
    {"mappings": [_m("/x/Share", "/my-files")]},
    {"mappings": [_m("/x/Sub", "/my-files/Share")]},
    {"sync_mappings": [_tw("/h/Elsewhere/Share", "/my-files")]},
    {"sync_mappings": [_tw("/h/Share/inner", "/my-files/X")]},
], ids=["upload-same-folder", "upload-nested", "two-way-same-folder", "two-way-nested-source"])
def test_move_is_refused_when_the_target_has_a_conflicting_mapping(
        ed, host, monkeypatch, shown, tmp_path, dest_doc):
    here = _tw("/h/Share", "/my-files")
    src, dest = _ready_to_move(host, monkeypatch, ed, tmp_path, dest_doc, [here])
    before = (src.read_text(encoding="utf-8"), dest.read_text(encoding="utf-8"))
    ed.MappingEditor.on_move_mapping(host)
    assert len(shown) == 1 and "⛔" in shown[0]
    assert (src.read_text(encoding="utf-8"), dest.read_text(encoding="utf-8")) == before
    assert host.mappings == [here]


def test_move_is_refused_by_a_conflict_in_another_file_in_service(
        ed, host, monkeypatch, shown, tmp_path):
    other = tmp_path / "other.json"
    other.write_text(json.dumps({"mappings": [_m("/x/Share", "/my-files")]}), encoding="utf-8")
    here = _tw("/h/Share", "/my-files")
    src, dest = _ready_to_move(host, monkeypatch, ed, tmp_path, {"mappings": []}, [here])
    running = [str(src), str(dest), str(other)]
    monkeypatch.setattr(ed, "running_mappings_files", lambda: running)
    monkeypatch.setattr(ed, "file_in_service", lambda path, run: path == str(dest))
    ed.MappingEditor.on_move_mapping(host)
    assert len(shown) == 1 and "⛔" in shown[0] and "other.json" in shown[0]
    assert not _read(dest).get("sync_mappings")


def test_priming_a_selected_two_way_mapping_runs_the_full_check(
        ed, host, monkeypatch, shown, tmp_path):
    runs = _ready_to_run(host, monkeypatch, ed, tmp_path, [_UP, _TWO], 1)
    _yes(ed, monkeypatch)
    ed.MappingEditor.on_prime_cache(host)
    assert shown == []
    [(cmds, kind, n)] = runs
    assert kind == "prime" and n == 1
    assert cmds == [["python3", __file__, host.config_path, "-v",
                     "--accept-account-change", "--twoway-full-check",
                     "--only-source", "/h/Share"]]
    assert "--delete" not in cmds[0]


def test_priming_everything_primes_the_uploads_and_checks_the_two_way_ones(
        ed, host, monkeypatch, shown, tmp_path):
    runs = _ready_to_run(host, monkeypatch, ed, tmp_path, [_UP, _TWO])
    _yes(ed, monkeypatch)
    ed.MappingEditor.on_prime_cache(host)
    [(cmds, _kind, n)] = runs
    assert n == 2 and len(cmds) == 2
    assert "--delete" in cmds[0] and "--twoway-full-check" not in cmds[0]
    assert cmds[0][-2:] == ["--only-source", "/h/Docs"]
    assert "--twoway-full-check" in cmds[1] and "--delete" not in cmds[1]
    # Priming checks; only a reset forgets.
    assert "--twoway-reset" not in cmds[1]
    assert cmds[1][-2:] == ["--only-source", "/h/Share"]


# ── Engine end to end, on the fake Drive ─────────────────────────────────────

def test_a_mapping_saved_as_two_way_is_paused_then_syncs_with_the_full_check(
        ed, shown, fake_drive, local_tree, engine, tmp_path):
    src = local_tree({"Share/a.txt": (b"AAAA", 1_000_000_000)})
    stub = _stub(ed)
    cfg = tmp_path / "editor-mappings.json"
    _load(ed, stub, cfg, [])
    new = mk.set_sync_mode(_m(str(src / "Share"), "/my-files",
                                source_kind="local"), "twoway")
    stub.mappings.append(new)
    saved = _save(ed, stub, cfg)
    assert saved["mappings"] == [] and saved["sync_mappings"][0]["direction"] == "twoway"
    # No events probe: paused, nothing is sent.
    paused = engine(cfg, full_check=False)
    assert paused.returncode == 0, paused.stdout + paused.stderr
    assert "Two-way sync paused for" in paused.stdout
    assert fake_drive.uploads() == []
    # --twoway-full-check runs it.
    ran = engine(cfg)
    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert fake_drive.content("/my-files/Share/a.txt") == b"AAAA"


def _run_commands(ed, monkeypatch, tmp_path, codes, stop_after_first=False):
    """Drive the run loop of _orchestrated_run with a fake engine: each command
    prints one line and exits with the next code. Returns (commands run, output)."""
    run, out = [], []
    stub = types.SimpleNamespace(
        config_path=str(tmp_path / "m.json"), _append_output=out.append,
        _ui=lambda *_a: None, after=lambda *_a: None, _lock_is_busy=lambda _e: False,
        _log_path=lambda: str(tmp_path / "run.log"), _feed_output=lambda _l: None,
        _flush_pending_output=lambda: None, _extract_path=lambda _l: None,
        _prime_current="", _stop_requested=False, sync_process=None,
        _cache_memo=None, _output_pending=None, _last_shown_folder=None, _folders_shown=0,
        _current_log_path=None, _prime_running=False,
        status=types.SimpleNamespace(set=lambda *_a: None))
    for name in ("_mark_auth_connected", "_mark_auth_disconnected", "_check_auth_settled",
                 "_warn_unreadable", "_refresh_state_column", "_reread_probe_line"):
        setattr(stub, name, lambda *a, **k: None)
    for name in ("run_button", "prime_button", "reset_button", "cache_stop_button"):
        setattr(stub, name, types.SimpleNamespace(config=lambda **k: None,
                                                  configure=lambda **k: None))

    class FakeEngine:
        def __init__(self, cmd, **_k):
            run.append(cmd)
            self.returncode = codes[len(run) - 1]
            self.stdout = iter(["line\n"])
            if stop_after_first:
                stub._stop_requested = True     # the Stop button, during the first leg

        def wait(self):
            return self.returncode

    monkeypatch.setattr(ed, "_HAS_REALTIME", False)
    monkeypatch.setattr(ed, "DEFAULT_LOG_DIR", str(tmp_path))
    monkeypatch.setattr(ed, "cli_path", lambda: "proton-drive")
    monkeypatch.setattr(ed.subprocess, "Popen", FakeEngine)
    ed.MappingEditor._orchestrated_run(stub, [["reset"], ["full-check"]], "reset", 2)
    return run, "".join(out)


def test_a_failed_reset_is_still_reported_after_the_full_check(ed, monkeypatch, tmp_path):
    run, out = _run_commands(ed, monkeypatch, tmp_path, codes=[5, 0])
    assert run == [["reset"], ["full-check"]]
    assert "(code 5)" in out and "error" not in out.lower()


def test_stop_during_the_reset_skips_the_full_check(ed, monkeypatch, tmp_path):
    run, out = _run_commands(ed, monkeypatch, tmp_path, codes=[0, 0], stop_after_first=True)
    assert run == [["reset"]]
    assert "error" not in out.lower()


# ── The events probe line follows the two-way mappings of the list ───────────

def test_the_probe_line_sees_the_two_way_mappings_of_a_loaded_file(ed, shown, tmp_path):
    # Two-way entries are loaded into the list, not left aside: the probe
    # line must find them there, with the same rule as the rest of the editor.
    stub = _stub(ed)
    _load(ed, stub, tmp_path / "m.json",
          {"mappings": [_m("/h/Up", "/my-files")],
           "sync_mappings": [_tw("/h/Two", "/my-files", source_kind="local")]})
    found = ed.MappingEditor._twoway_mappings(stub)
    assert [m["source"] for m in found] == ["/h/Two"]
    assert ed.MappingEditor._probe_wanted(stub)


def test_the_probe_line_is_wanted_for_an_upload_folder_mapping(ed, shown, tmp_path):
    # The probe also checks the Proton folders of the upload mappings.
    stub = _stub(ed)
    _load(ed, stub, tmp_path / "m.json", {"mappings": [_m("/h/Up", "/my-files")]})
    assert ed.MappingEditor._twoway_mappings(stub) == []
    assert ed.MappingEditor._probe_wanted(stub)


def test_the_probe_line_is_not_wanted_without_a_folder_mapping(ed, shown, tmp_path):
    stub = _stub(ed)
    _load(ed, stub, tmp_path / "m.json",
          {"mappings": [{"type": "file", "source": "/h/f.txt",
                         "dest_parent": "/my-files"}]})
    assert not ed.MappingEditor._probe_wanted(stub)


def test_the_probe_line_follows_the_list_before_saving(ed, shown, tmp_path):
    # A mapping added in the window counts at once.
    stub = _stub(ed)
    _load(ed, stub, tmp_path / "m.json", {"mappings": []})
    assert not ed.MappingEditor._probe_wanted(stub)
    stub.mappings.append(_tw("/h/Two", "/my-files", source_kind="local"))
    assert ed.MappingEditor._probe_wanted(stub)
    mk.set_sync_mode(stub.mappings[0], "upload")
    assert ed.MappingEditor._probe_wanted(stub)


def test_refreshing_the_list_refreshes_the_probe_line(ed):
    calls = []
    rows = []
    stub = types.SimpleNamespace(
        mappings=[_tw("/h/Two", "/my-files")],
        tree=types.SimpleNamespace(get_children=lambda: (), delete=lambda *a: None,
                                   insert=lambda *a, **k: rows.append(k)),
        _mapping_state_symbol=lambda m: "",
        _cli_supports_revisions=lambda: True,
        _alert_counts=lambda: {},
        _changes_count=ed.MappingEditor._changes_count,
        _watch_states=lambda: {},
        _watch_symbol=ed.MappingEditor._watch_symbol,
        _refresh_probe_line=lambda **k: calls.append(k))
    # While the window is being built there is no probe line yet.
    ed.MappingEditor._refresh_tree(stub)
    assert calls == [] and len(rows) == 1
    stub._probe_lock = object()
    ed.MappingEditor._refresh_tree(stub)
    assert calls == [{}]


# The “Ready” column for a two-way mapping: the rule of the real-time count,
# plus ♻ when the last pass found its Proton folder gone.

def test_ready_column_follows_the_probe_and_the_reset_note(ed, host, monkeypatch, tmp_path):
    host.config_path = str(tmp_path / "m.json")
    m = {"type": "folder", "source": "/h/Share", "dest_parent": "/my-files",
         "direction": "twoway"}
    state = {"probe": False, "reset": False}
    monkeypatch.setattr(ed._TWE, "has_state", lambda mapping, path: state["probe"])
    monkeypatch.setattr(ed._TW, "needs_reset", lambda path, source: state["reset"])
    assert host._mapping_state_symbol(m, {}) == "⏳"
    state["probe"] = True
    assert host._mapping_state_symbol(m, {}) == "✅"
    # A completed full check (priming, SHA1 check) is on record: ✅✅.
    checked = {"__meta__": {"sha1_verified": {"/h/Share": 1_800_000_000}}}
    assert host._mapping_state_symbol(m, checked) == "✅✅"
    state["probe"] = False
    assert host._mapping_state_symbol(m, checked) == "⏳"
    state["probe"] = True
    state["reset"] = True
    assert host._mapping_state_symbol(m, {}) == "♻"
    file_mapping = dict(m, type="file")
    assert host._mapping_state_symbol(file_mapping, {}) == "—"


def test_ready_column_survives_a_failing_probe_read(ed, host, monkeypatch, tmp_path):
    host.config_path = str(tmp_path / "m.json")
    m = {"type": "folder", "source": "/h/Share", "dest_parent": "/my-files",
         "direction": "twoway"}

    def boom(*_a):
        raise OSError("unreadable")
    monkeypatch.setattr(ed._TW, "needs_reset", boom)
    assert host._mapping_state_symbol(m, {}) == "—"


# ── Exclusions changed while a pass runs ─────────────────────────────────────


class _Running:
    def poll(self):
        return None


def test_changing_exclusions_during_a_pass_says_they_apply_next(
        ed, host, monkeypatch, shown):
    infos = []
    monkeypatch.setattr(ed, "dlg_info", lambda *a, **k: infos.append(a[1]))
    monkeypatch.setattr(host, "_lock_is_busy", lambda *a, **k: False)
    host.sync_process = _Running()              # a pass of this window
    host._warn_exclusions_during_pass()
    assert len(infos) == 1 and "next pass" in infos[0]
    host.sync_process = None                    # a pass from elsewhere: the lock
    monkeypatch.setattr(host, "_lock_is_busy", lambda *a, **k: True)
    host._warn_exclusions_during_pass()
    assert len(infos) == 2
    monkeypatch.setattr(host, "_lock_is_busy", lambda *a, **k: False)
    host._warn_exclusions_during_pass()         # nothing running: silent
    assert len(infos) == 2
