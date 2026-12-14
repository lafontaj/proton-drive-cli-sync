"""The assistant's page of the events probe: its install button is greyed when
the version this application expects is in place, and active otherwise, so the
page keeps the same layout in every case. The page before it says that it is
the CLI that connects."""

import types

import pytest


@pytest.fixture
def sw():
    pytest.importorskip("proton_mapping_editor")
    return pytest.importorskip("setup_wizard")


def _host(sw, root):
    from tkinter import ttk
    import tkinter as tk
    host = types.SimpleNamespace(
        probe_install_btn=ttk.Button(root, text="install"),
        probe_dot=tk.StringVar(master=root),
        probe_msg=tk.StringVar(master=root),
        _page_ok={},
        app=types.SimpleNamespace(_account_email="a@b",
                                  _refresh_probe_line=lambda force: None))
    host._refresh_nav = lambda: None

    def run(work, done):
        # The real _run: work() in a thread, an exception handed to done().
        try:
            res = work()
        except Exception as exc:
            res = exc
        done(res)
    host._run = run
    return host


def _greyed(button):
    return "disabled" in button.state()


def test_the_install_button_follows_the_installed_version(sw, monkeypatch):
    import tkinter as tk
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    try:
        root.withdraw()
        TWE = sw.twoway_events
        host = _host(sw, root)
        signed = {"state": "signed-in", "primary": "a@b",
                  "same_account": True}
        monkeypatch.setattr(TWE, "check_session",
                            lambda account, force=False: dict(signed))
        cases = [((TWE.PROBE_OK, TWE.PROBE_VERSION), True, True),
                 ((TWE.PROBE_OTHER, "0.6.0-alpha"), False, False),
                 ((TWE.PROBE_MISSING, None), False, False),
                 ((TWE.PROBE_OK, TWE.PROBE_VERSION), True, True)]
        for state, greyed, ok in cases:
            monkeypatch.setattr(TWE, "probe_install_state",
                                lambda s=state: s)
            sw.SetupWizard._check_probe(host)
            assert _greyed(host.probe_install_btn) is greyed, state
            assert bool(host._page_ok.get("probe")) is ok, state
        # A check that fails leaves the button usable.
        def boom():
            raise OSError("no")
        monkeypatch.setattr(TWE, "probe_install_state", boom)
        sw.SetupWizard._check_probe(host)
        assert not _greyed(host.probe_install_btn)
    finally:
        root.destroy()


def test_the_login_page_names_the_cli(sw):
    import inspect
    src = inspect.getsource(sw.SetupWizard)
    assert '_("Connect the Proton Drive CLI")' in src
    assert '_("CLI connected to Proton.")' in src
    assert "connects on its own, at the next step." in src
