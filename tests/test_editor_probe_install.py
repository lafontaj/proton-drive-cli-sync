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
