"""Saving a one-way mapping with deletion whose Proton folder already holds
something: its first pass would send to the trash what is missing locally.
The editor reads that folder once (first level) and says so, with three
choices: enable anyway, save without deletion, or go back."""

import types

import pytest


@pytest.fixture
def ed():
    return pytest.importorskip("proton_mapping_editor")


def _ex(ed, names=(), patterns=()):
    return ed._ENGINE.Exclusions(list(names), list(patterns))


def test_what_would_go_and_what_was_not_checked(ed):
    remote = {"old.txt": {"type": "file"}, "Gone": {"type": "folder"},
              "same.txt": {"type": "file"}, "Both": {"type": "folder"},
              "Thumbs.db": {"type": "file"}, "cache": {"type": "folder"}}
    local = {"same.txt": False, "Both": True, "Thumbs.db": False,
             "cache": True}
    # Thumbs.db is excluded here: excluded locally, it counts as missing, so
    # its copy on Proton goes (the engine's rule), unless kept.
    leaving, common = ed.destination_overwrite(
        remote, local, _ex(ed, names=["Thumbs.db"]))
    # A folder ends with "/" so that it is told from a file in the list.
    assert leaving == ["Gone/", "Thumbs.db", "old.txt"]
    assert common == ["Both/", "cache/"]
    leaving, _ = ed.destination_overwrite(
        remote, local, _ex(ed, names=["Thumbs.db"]),
        keep_excluded=_ex(ed, names=["Thumbs.db"]))
    assert "Thumbs.db" not in leaving
    # A local file of the name of a Proton folder: kept (same name), but it is
    # not a common subfolder.
    leaving, common = ed.destination_overwrite(
        {"x": {"type": "folder"}}, {"x": False}, _ex(ed))
    assert leaving == [] and common == []


def test_the_proton_folder_is_read_once(ed, fake_drive, tmp_path):
    src = tmp_path / "Docs"
    (src / "Both").mkdir(parents=True)
    (src / "here.txt").write_text("h")
    # Not on Proton yet: nothing to say.
    res = ed.check_destination_content("/my-files", str(src), _ex(ed))
    assert res["state"] == "absent"
    fake_drive.seed_file("/my-files/Docs/old.txt", b"o")
    fake_drive.seed_file("/my-files/Docs/here.txt", b"h")
    fake_drive.seed_file("/my-files/Docs/Both/inner.txt", b"i")
    res = ed.check_destination_content("/my-files", str(src), _ex(ed))
    assert res["state"] == "ok"
    assert res["remote"] == "/my-files/Docs"
    assert res["leaving"] == ["old.txt"] and res["common"] == ["Both/"]


def _host(ed, root, monkeypatch, result, choice):
    import tkinter as tk
    from tkinter import ttk
    host = types.SimpleNamespace(
        global_exclusions={"names": [], "patterns": []},
        status=tk.StringVar(master=root))
    host._ui = lambda fn: fn()
    monkeypatch.setattr(ed, "check_destination_content",
                        lambda *a, **k: dict(result))
    asked = []

    def choose(parent, message, **k):
        asked.append(message)
        return choice
    monkeypatch.setattr(ed, "dlg_choice", choose)
    monkeypatch.setattr(ed, "dlg_confirm",
                        lambda parent, message, **k: asked.append(message) or True)
    monkeypatch.setattr(ed, "_safe_grab", lambda w: None)

    class Now:
        def __init__(self, target, daemon=None):
            self.target = target

        def start(self):
            self.target()
    monkeypatch.setattr(ed.threading, "Thread", Now)
    dlg = tk.Toplevel(root)
    ok = ttk.Button(dlg, text="OK")
    allow = tk.BooleanVar(master=root, value=True)
    calls = []
    ed.MappingEditor._check_new_mirror(
        host, dlg, ok, "/h/Docs", "/my-files", None, False, allow,
        lambda checked=False: calls.append(checked))
    return asked, allow, calls, ok


@pytest.mark.parametrize("choice, allowed, saved", [
    ("ok", True, [True]), ("alt", False, [True]), (None, True, [])])
def test_the_three_choices(ed, monkeypatch, choice, allowed, saved):
    import tkinter as tk
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    try:
        root.withdraw()
        asked, allow, calls, ok = _host(
            ed, root, monkeypatch,
            {"state": "ok", "remote": "/my-files/Docs",
             "leaving": ["a", "b", "c", "d", "e", "f", "g", "h", "i", "j"],
             "common": ["Both/"]},
            choice)
        assert len(asked) == 1
        assert "/my-files/Docs" in asked[0]
        lines = asked[0].splitlines()
        # The names stand outside the sentences, one per line.
        assert "10 item(s) there are not in your local folder:" in lines
        assert "    • a" in lines and "    • h" in lines
        assert "    • i" not in lines and "    … and 2 more" in lines
        assert "1 subfolder(s) exist on both sides:" in lines
        assert "    • Both/" in lines
        assert allow.get() is allowed
        assert calls == saved
        assert "disabled" not in ok.state()
    finally:
        root.destroy()


@pytest.mark.parametrize("result", [
    {"state": "absent", "remote": "/my-files/Docs"},
    {"state": "ok", "remote": "/my-files/Docs", "leaving": [], "common": []}])
def test_nothing_to_say(ed, monkeypatch, result):
    import tkinter as tk
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    try:
        root.withdraw()
        asked, allow, calls, _ok = _host(ed, root, monkeypatch, result, None)
        assert asked == [] and calls == [True] and allow.get() is True
    finally:
        root.destroy()


def test_a_failed_read_does_not_block(ed, monkeypatch):
    import tkinter as tk
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    try:
        root.withdraw()
        asked, allow, calls, _ok = _host(
            ed, root, monkeypatch,
            {"state": "failed", "remote": "/my-files/Docs", "error": "offline"},
            None)
        assert len(asked) == 1 and "could not be read" in asked[0]
        assert calls == [True]
    finally:
        root.destroy()


def test_three_buttons_fit_and_answer(ed):
    import tkinter as tk
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    try:
        root.withdraw()
        seen = {}

        def press_alt():
            for w in root.winfo_children():
                if isinstance(w, ed.StyledDialog):
                    buttons = []

                    def walk(widget):
                        for c in widget.winfo_children():
                            if isinstance(c, tk.Button):
                                buttons.append(c)
                            walk(c)
                    walk(w)
                    # Positions are only real once the dialog is shown: on a
                    # loaded display, try again a little later.
                    if (not w.winfo_viewable() or len(buttons) < 3
                            or any(b.winfo_width() <= 1 for b in buttons)):
                        root.after(50, press_alt)
                        return
                    # Left to right: back, the second choice, the main one.
                    order = sorted(buttons, key=lambda b: b.winfo_rootx())
                    seen["texts"] = [b.cget("text") for b in order]
                    seen["fits"] = all(
                        b.winfo_rootx() >= w.winfo_rootx()
                        and b.winfo_rootx() + b.winfo_width()
                        <= w.winfo_rootx() + w.winfo_width() for b in order)
                    order[1].invoke()
                    return
            root.after(50, press_alt)
        root.after(50, press_alt)
        got = ed.dlg_choice(root, "Message", title="T",
                            ok_text="Enable deletion anyway, please",
                            alt_text="Save this mapping without deletion",
                            cancel_text="Go back to the mapping")
        assert got == "alt"
        assert seen["texts"] == ["Go back to the mapping",
                                 "Save this mapping without deletion",
                                 "Enable deletion anyway, please"]
        assert seen["fits"]
    finally:
        root.destroy()


def test_the_editor_writes_its_trace_on_request(tmp_path):
    """`kill -USR1` makes the editor write where each of its threads is, in a
    file, without stopping it: a rare freeze can then be examined where it
    happens. Run in a separate process: the handler stays registered for the
    whole life of a process."""
    import os
    import signal
    import subprocess
    import sys
    import time
    pytest.importorskip("tkinter")
    if not hasattr(signal, "SIGUSR1"):
        pytest.skip("no SIGUSR1 here")
    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    trace = tmp_path / "trace.txt"
    ready = tmp_path / "ready"
    code = (
        "import sys, time, threading\n"
        "sys.path.insert(0, %r)\n"
        "import proton_mapping_editor as ed\n"
        "out = ed._install_trace_on_signal(%r)\n"
        "def waiting_here():\n"
        "    threading.Event().wait(30)\n"
        "threading.Thread(target=waiting_here, daemon=True).start()\n"
        "open(%r, 'w').close()\n"
        "time.sleep(30)\n") % (repo, str(trace), str(ready))
    proc = subprocess.Popen([sys.executable, "-c", code])
    try:
        for _ in range(200):
            if ready.exists():
                break
            time.sleep(0.05)
        assert ready.exists()
        proc.send_signal(signal.SIGUSR1)
        for _ in range(100):
            if "waiting_here" in trace.read_text():
                break
            time.sleep(0.05)
        text = trace.read_text()
        assert text.startswith("proton_mapping_editor pid %d" % proc.pid)
        assert "waiting_here" in text          # every thread, not only main
        assert proc.poll() is None             # still running
    finally:
        proc.kill()
        proc.wait()
