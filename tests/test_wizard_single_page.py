"""The assistant opened for the events probe alone (from the window of what is
new, after an update) shows that page with one button, « Finish », which
closes it: no Back, no Next into the rest of the setup, no Close beside it,
no step counter, and not the box that only decides what Next waits for.
Opened in full, the assistant keeps its buttons and that box."""

import pytest


@pytest.fixture
def parts(monkeypatch, tmp_path):
    ui = pytest.importorskip("proton_mapping_editor")
    sw = pytest.importorskip("setup_wizard")
    import tkinter as tk
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    root.withdraw()
    root.config_path = str(tmp_path / "mappings-test.json")
    monkeypatch.setattr(sw.schedule_manager, "read_service_mappings_path",
                        lambda: None)
    monkeypatch.setattr(sw.realtime_manager, "read_units_mappings_path",
                        lambda: None)
    # No probe, no CLI on this machine: the page checks start, nothing more.
    monkeypatch.setattr(sw.SetupWizard, "_check_probe", lambda self: None)
    yield sw, ui, root
    root.destroy()


def _shown(widget):
    return bool(widget.winfo_manager())


def test_the_probe_alone_has_one_finish_button(parts):
    sw, ui, root = parts
    w = sw.SetupWizard(root, ui, start="probe")
    try:
        root.update_idletasks()
        assert w._page_name() == "probe"
        assert _shown(w.btn_next)
        assert w.btn_next.cget("text") == sw._("Finish")
        assert "disabled" not in w.btn_next.state()
        assert not _shown(w.btn_back)
        assert not _shown(w.btn_cancel)
        assert w.head_step.cget("text") == ""
        assert not _shown(w.probe_check)
        w._set_busy(True)               # a check running keeps the button
        w._set_busy(False)
        assert w.btn_next.cget("text") == sw._("Finish")
        w.btn_next.invoke()
        assert not w.winfo_exists()
    finally:
        if w.winfo_exists():
            w.destroy()


def test_the_full_assistant_keeps_its_buttons(parts):
    sw, ui, root = parts
    w = sw.SetupWizard(root, ui, start="welcome")
    try:
        root.update_idletasks()
        assert _shown(w.btn_next) and _shown(w.btn_back) and _shown(w.btn_cancel)
        assert w.btn_next.cget("text") == sw._("Next ›")
        w._index = sw.PAGES.index("probe")
        w._show()
        assert w.btn_next.cget("text") == sw._("Next ›")
        assert w.head_step.cget("text") != ""
        assert _shown(w.probe_check)
    finally:
        w.destroy()
