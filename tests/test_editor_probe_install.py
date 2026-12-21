"""The editor's line of the events probe: a probe missing, too old, or of
another version than the one this version expects offers to install it; a
probe in place offers to sign it in when needed."""

import types

import pytest


@pytest.fixture
def ed():
    return pytest.importorskip("proton_mapping_editor")


def _host(ed, root):
    from tkinter import ttk
    import tkinter as tk
    row = ttk.Frame(root)
    host = types.SimpleNamespace(
        probe_status=tk.StringVar(master=root),
        probe_label=ttk.Label(row),
        probe_btn=ttk.Button(row, text="login"),
        probe_install_btn=ttk.Button(row, text="install"),
        mappings=[{"type": "folder", "source": "/h/Up",
                   "dest_parent": "/my-files"}],
        _account_email="a@b", _probe_doc=None)
    E = ed.MappingEditor
    host._probe_wanted = lambda: True
    host._twoway_mappings = lambda: []
    host._probe_needs_login = lambda doc: E._probe_needs_login(host, doc)
    host._probe_text = lambda doc: E._probe_text(host, doc)
    host._probe_text_one_way = E._probe_text_one_way
    return host


def _shown(button):
    return bool(button.winfo_manager())


def test_the_install_button_and_the_line(ed):
    import tkinter as tk
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    try:
        root.withdraw()
        E, TWE = ed.MappingEditor, ed._TWE
        host = _host(ed, root)
        signed = {"state": "signed-in", "primary": "a@b", "emails": ["a@b"]}
        # The expected version, signed in: no button.
        E._paint_probe_line(host, dict(signed, install=(TWE.PROBE_OK,
                                                        TWE.PROBE_VERSION)))
        assert not _shown(host.probe_install_btn) and not _shown(host.probe_btn)
        # Another version: said, and offered, even signed in.
        E._paint_probe_line(host, dict(signed, install=(TWE.PROBE_OTHER,
                                                        "0.6.0-alpha")))
        assert "0.6.0-alpha" in host.probe_status.get()
        assert TWE.PROBE_VERSION in host.probe_status.get()
        assert _shown(host.probe_install_btn) and not _shown(host.probe_btn)
        # Missing: install, not sign in.
        E._paint_probe_line(host, {"state": "missing"})
        assert _shown(host.probe_install_btn) and not _shown(host.probe_btn)
        # In place, signed out: sign in.
        E._paint_probe_line(host, {"state": "signed-out",
                                   "install": (TWE.PROBE_OK,
                                               TWE.PROBE_VERSION)})
        assert _shown(host.probe_btn) and not _shown(host.probe_install_btn)
    finally:
        root.destroy()


def test_after_installing_the_dialog_says_what_is_left_to_do(ed):
    E = ed.MappingEditor
    host = types.SimpleNamespace()
    host._probe_needs_login = lambda doc: E._probe_needs_login(host, doc)
    advice = lambda doc: E._probe_install_advice(host, doc)
    # Already signed in to the CLI's account: nothing to do, and said.
    assert "a@b" in advice({"state": "signed-in", "primary": "a@b",
                            "same_account": True})
    assert "Next" not in advice({"state": "signed-in", "primary": "a@b",
                                 "same_account": True})
    # Not signed in: sign it in.
    assert advice({"state": "signed-out"}).startswith("Next, sign it in")
    # Another account: named, and sign it in with the CLI's.
    other = advice({"state": "signed-in", "primary": "x@y",
                    "same_account": False})
    assert "x@y" in other and "CLI" in other
    # Its session could not be read: nothing (the probe line says why).
    assert advice({"state": "error"}) == ""
    assert advice(None) == ""


def test_from_the_assistant_the_advice_names_the_button_of_its_page(ed):
    """The assistant's probe page has its own “Sign in…” button; the line of
    the probe in the editor is not on screen there."""
    E = ed.MappingEditor
    host = types.SimpleNamespace()
    host._probe_needs_login = lambda doc: E._probe_needs_login(host, doc)
    here = lambda doc: E._probe_install_advice(host, doc, True)
    assert here({"state": "signed-out"}) == (
        "Next, sign it in to your Proton account: “Sign in…” on this page.")
    other = here({"state": "signed-in", "primary": "x@y",
                  "same_account": False})
    assert "x@y" in other and "“Sign in…” on this page" in other
    assert "line of the probe" not in other
    assert "a@b" in here({"state": "signed-in", "primary": "a@b",
                          "same_account": True})


def test_the_status_bar_stays_short(ed, monkeypatch):
    import tkinter as tk
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    try:
        root.withdraw()
        E, TWE = ed.MappingEditor, ed._TWE
        host = _host(ed, root)
        host.status = tk.StringVar(master=root)
        host._ui = lambda fn: fn()
        host._refresh_probe_line = lambda force=False: None
        host._probe_install_advice = (
            lambda doc, here=False: E._probe_install_advice(host, doc, here))
        shown = {}
        monkeypatch.setattr(ed, "dlg_confirm", lambda *a, **k: True)
        monkeypatch.setattr(ed, "dlg_success",
                            lambda parent, msg, **k: shown.update(ok=msg))
        monkeypatch.setattr(ed, "dlg_error",
                            lambda parent, msg, **k: shown.update(err=msg))

        class Now:
            def __init__(self, target, daemon=None):
                self.target = target

            def start(self):
                self.target()
        monkeypatch.setattr(ed.threading, "Thread", Now)
        monkeypatch.setattr(TWE, "check_session", lambda account, force=False: {
            "state": "signed-in", "primary": "a@b", "same_account": True})
        long_path = "/home/someone/a/long/folder/proton-sync-events"
        monkeypatch.setattr(TWE, "install_probe", lambda progress=None: (
            True, "Events probe %s installed: %s" % (TWE.PROBE_VERSION,
                                                     long_path), long_path))
        E.on_install_probe(host)
        assert host.status.get() == "Events probe %s installed." % (
            TWE.PROBE_VERSION)
        assert long_path in shown["ok"] and "already signed in" in shown["ok"]
        monkeypatch.setattr(TWE, "install_probe", lambda progress=None: (
            False, "could not be downloaded from https://x/y: 404", None))
        E.on_install_probe(host)
        assert host.status.get() == "The events probe was not installed."
        assert "404" in shown["err"]
    finally:
        root.destroy()
