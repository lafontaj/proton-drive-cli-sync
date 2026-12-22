"""The editor and the changes made on Proton by something else than the
application (one-way mappings, lot 2 step C).

The engine keeps them in the sync database of the mappings file; the editor
only reads them: a row of another colour than ♻, a status line when the
mapping is selected, and a window that lists them, says which folders are not
verified, and clears the signal. The editor never creates the database.
"""

import os
import types

import pytest

import syncdb


@pytest.fixture
def ed():
    return pytest.importorskip("proton_mapping_editor")


def _m(source="/h/Up", dest="/my-files/Backups", **extra):
    m = {"type": "folder", "source": source, "dest_parent": dest}
    m.update(extra)
    return m


def test_row_colours(ed):
    assert ed.row_tags("✅", True) == (ed.CHANGED_TAG,)
    assert ed.row_tags("♻", True) == (ed.ATTENTION_TAG,)       # ♻ wins
    assert ed.row_tags("✅", False) == ()
    assert ed.CHANGED_BG != ed.ATTENTION_BG


def test_the_count_is_for_one_way_folder_mappings_only(ed):
    count = ed.MappingEditor._changes_count
    counts = {"/my-files/Backups/Up": 3}
    assert count(_m(), counts) == 3
    assert count(_m(direction="twoway"), counts) == 0
    assert count(_m(type="file"), counts) == 0
    assert count(_m(dest="/my-files/Other"), counts) == 0
    assert count(_m(), {}) == 0


def _editor_host(ed, cfg):
    E = ed.MappingEditor
    host = types.SimpleNamespace(config_path=str(cfg))
    host._sync_db_path = lambda: E._sync_db_path(host)
    return host


def test_without_a_database_nothing_is_read_and_nothing_is_created(
        ed, tmp_path, monkeypatch):
    monkeypatch.setattr("config.DATA_DIR", str(tmp_path / "data"), raising=False)
    host = _editor_host(ed, tmp_path / "mappings-x.json")
    assert ed.MappingEditor._alert_counts(host) == {}
    assert not list(tmp_path.rglob("*.sync.sqlite"))


def test_the_counts_come_from_the_database(ed, tmp_path, monkeypatch):
    monkeypatch.setattr("config.DATA_DIR", str(tmp_path / "data"), raising=False)
    cfg = tmp_path / "mappings-x.json"
    with syncdb.SyncDB(syncdb.database_path(str(cfg))) as db:
        db.add_alert("/my-files/Backups/Up", "a.txt", "added", None, 10.0)
        db.add_alert("/my-files/Backups/Up", "b.txt", "removed", None, 11.0)
    host = _editor_host(ed, cfg)
    assert ed.MappingEditor._alert_counts(host) == {"/my-files/Backups/Up": 2}


def _tk(ed):
    import tkinter as tk
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    root.withdraw()
    return root


def test_the_window_lists_the_changes_and_clears_the_signal(ed, tmp_path, monkeypatch):
    monkeypatch.setattr("config.DATA_DIR", str(tmp_path / "data"), raising=False)
    cfg = tmp_path / "mappings-x.json"
    path = syncdb.database_path(str(cfg))
    with syncdb.SyncDB(path) as db:
        db.add_alert("/my-files/Backups/Up", "a.txt", "added", None, 10.0)
        db.add_alert("/my-files/Backups/Up", "n.txt", "renamed", "o.txt", 12.0)
        db.save_stream("vol", "e1", since=5.0)
        db.set_root_scope("/my-files/Backups/Up", "vol")
    root = _tk(ed)
    try:
        refreshed = []
        root._refresh_state_column = lambda: refreshed.append(True)
        import tkinter as tk
        root.status = tk.StringVar(master=root)
        dlg = ed.ProtonChangesDialog(root, _m(), path)
        rows = [dlg.list.item(i, "values") for i in dlg.list.get_children()]
        assert [r[1] for r in rows] == ["Added on Proton", "Renamed on Proton"]
        assert rows[1][2] == "o.txt  →  n.txt"
        # Never listed: the mapping's folder is not verified.
        assert str(dlg.clear_button.cget("state")) == "normal"
        dlg._clear()
        assert refreshed
        with syncdb.SyncDB(path) as db:
            assert db.alert_counts() == {}
    finally:
        root.destroy()


@pytest.mark.parametrize("size", [(1920, 1080), (1024, 600)])
def test_the_window_fits_on_the_screen(ed, tmp_path, monkeypatch, size):
    monkeypatch.setattr("config.DATA_DIR", str(tmp_path / "data"), raising=False)
    cfg = tmp_path / "mappings-x.json"
    path = syncdb.database_path(str(cfg))
    with syncdb.SyncDB(path) as db:
        for i in range(60):
            db.add_alert("/my-files/Backups/Up", "f%02d.txt" % i, "modified", None, 10.0 + i)
    root = _tk(ed)
    try:
        monkeypatch.setattr(root, "winfo_screenwidth", lambda: size[0], raising=False)
        monkeypatch.setattr(root, "winfo_screenheight", lambda: size[1], raising=False)
        dlg = ed.ProtonChangesDialog(root, _m(), path)
        dlg.winfo_screenwidth = lambda: size[0]
        dlg.winfo_screenheight = lambda: size[1]
        dlg._place()
        dlg.update_idletasks()
        geo = dlg.geometry()
        w, rest = geo.split("x", 1)
        h = rest.split("+", 1)[0]
        assert int(w) <= size[0] * 0.9 + 1 and int(h) <= size[1] * 0.9 + 1, geo
    finally:
        root.destroy()


def test_the_tracking_symbol(ed):
    """The “Tracking” column: a state, not an alert — ✅ complete, ⏳ folders
    left to check, — when it does not apply or the stream is not followed."""
    sym = ed.MappingEditor._watch_symbol
    root = "/my-files/Backups/Up"
    assert sym(_m(), {root: 0}) == "✅"
    assert sym(_m(), {root: 2}) == "⏳"
    assert sym(_m(), {root: None}) == "—"          # stream not followed
    assert sym(_m(), {}) == "—"                    # no database
    assert sym(_m(direction="twoway"), {root: 0}) == "—"
    assert sym(_m(type="file"), {root: 0}) == "—"
    # Never a row colour: the tags depend on the alerts alone.
    assert ed.row_tags("✅", False) == ()


def test_the_tracking_states_come_from_the_database(ed, tmp_path, monkeypatch):
    monkeypatch.setattr("config.DATA_DIR", str(tmp_path / "data"), raising=False)
    cfg = tmp_path / "mappings-x.json"
    up, other = "/my-files/Backups/Up", "/my-files/Backups/Other"
    with syncdb.SyncDB(syncdb.database_path(str(cfg))) as db:
        db.record_listing(up, [], seen_at=1.0)            # before the stream
        db.record_listing(up + "/sub", [], seen_at=2.0)
        db.save_stream("vol", "e1", since=5.0)
        db.set_root_scope(up, "vol")
        db.set_root_scope(other, "vol")
        db.record_listing(other, [], seen_at=6.0)         # after it
    host = _editor_host(ed, cfg)
    host._excluded_test = lambda mapping: None
    host.mappings = [_m(), _m(source="/h/Other"), _m(source="/h/Two",
                                                    direction="twoway")]
    states = ed.MappingEditor._watch_states(host)
    assert states == {up: 2, other: 0}
    host.mappings = [_m(source="/h/None")]                # not followed
    assert ed.MappingEditor._watch_states(host) == {
        "/my-files/Backups/None": None}


def test_an_excluded_folder_is_never_waited_for(ed, tmp_path, monkeypatch):
    """A folder whose name is excluded is never read by a pass: it does not
    count among the folders to verify (it would stay ⏳ for ever)."""
    monkeypatch.setattr("config.DATA_DIR", str(tmp_path / "data"), raising=False)
    cfg = tmp_path / "mappings-x.json"
    up = "/my-files/Backups/Up"
    with syncdb.SyncDB(syncdb.database_path(str(cfg))) as db:
        db.save_stream("vol", "e1", since=5.0)
        db.set_root_scope(up, "vol")
        db.record_listing(up, [{"name": "node_modules", "uid": "n1",
                                "type": "folder"}], seen_at=6.0)
    host = _editor_host(ed, cfg)
    host.global_exclusions = {"names": ["node_modules"], "patterns": []}
    host._excluded_test = lambda m: ed.MappingEditor._excluded_test(host, m)
    host.mappings = [_m()]
    assert ed.MappingEditor._watch_states(host) == {up: 0}
    host.global_exclusions = {"names": [], "patterns": []}
    assert ed.MappingEditor._watch_states(host) == {up: 1}


def _texts(widget):
    out = []
    for child in widget.winfo_children():
        try:
            out.append(str(child.cget("text")))
        except Exception:
            pass
        out.extend(_texts(child))
    return out


@pytest.mark.parametrize("partly", [True, False])
def test_the_window_says_how_far_the_check_has_gone(ed, tmp_path, monkeypatch,
                                                     partly):
    """Asked in production: after a check stopped half-way, the window says
    the mapping was partly analysed and that the check resumes; before any
    folder is verified, it says the check can be stopped and resumed."""
    monkeypatch.setattr("config.DATA_DIR", str(tmp_path / "data"), raising=False)
    cfg = tmp_path / "mappings-x.json"
    path = syncdb.database_path(str(cfg))
    root_path = "/my-files/Backups/Up"
    with syncdb.SyncDB(path) as db:
        db.save_stream("vol", "e1", since=5.0)
        db.set_root_scope(root_path, "vol")
        db.record_listing(root_path, [{"name": "sub", "uid": "s", "type": "folder"}],
                          1.0)
        db.record_listing(root_path + "/sub", [], 10.0 if partly else 1.0)
    root = _tk(ed)
    try:
        dlg = ed.ProtonChangesDialog(root, _m(), path)
        text = " ".join(_texts(dlg))
        if partly:
            assert "1 folder(s) out of 2 are already verified" in text
            assert "resumes the analysis where it was" in text
        else:
            assert "starts the analysis; if you stop it" in text
        assert "A pass that reads everything again" not in text
    finally:
        root.destroy()
