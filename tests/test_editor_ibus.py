"""The editor turns IBus off before it creates its window.

Tk opens its input context while it creates the window and waits for IBus to
answer it; an IBus in a bad state then freezes the whole window. The editor
sets XMODIFIERS to "@im=none" first, only when the variable names IBus.
"""

import os

import pytest


@pytest.fixture
def started(monkeypatch):
    """Run main() with a stand-in window that records XMODIFIERS at the
    moment the real window would be created."""
    ed = pytest.importorskip("proton_mapping_editor")
    seen = {}

    class Window:
        def __init__(self, *_a, **_k):
            seen["at_creation"] = os.environ.get("XMODIFIERS")

        def mainloop(self):
            pass

    monkeypatch.setattr(ed, "MappingEditor", Window)
    monkeypatch.setattr(ed, "_try_become_primary", lambda: object())
    monkeypatch.setattr(ed, "_start_singleton_listener", lambda *_a: None)
    monkeypatch.setattr(ed.sys, "argv", ["proton_mapping_editor.py"])

    def run(value):
        if value is None:
            monkeypatch.delenv("XMODIFIERS", raising=False)
        else:
            monkeypatch.setenv("XMODIFIERS", value)
        ed.main()
        return seen["at_creation"]
    return run


def test_ibus_is_turned_off_before_the_window_exists(started):
    assert started("@im=ibus") == "@im=none"


def test_another_input_method_is_left_alone(started):
    assert started("@im=fcitx") == "@im=fcitx"


def test_no_variable_stays_no_variable(started):
    assert started(None) is None
