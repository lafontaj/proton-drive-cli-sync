"""The window that tells an existing installation what a new version changes.

Shown once, at the editor's start, to an installation that already had
settings and has not seen this level of news; closing it marks it seen. A new
installation goes through the setup wizard and never sees it. “Connect the
probe…” opens the wizard on its probe page."""
import pytest

import config

tk = pytest.importorskip("tkinter")


@pytest.fixture
def ed(isolated_home):
    return pytest.importorskip("proton_mapping_editor")


@pytest.fixture
def host(ed, monkeypatch):
    try:
        obj = ed.MappingEditor.__new__(ed.MappingEditor)
        tk.Tk.__init__(obj)
    except tk.TclError:
        pytest.skip("no display")
    obj.withdraw()
    yield obj
    try:
        obj.destroy()
    except tk.TclError:
        pass


def _answers(ed, monkeypatch, answer):
    shown, opened = [], []
    monkeypatch.setattr(ed, "dlg_confirm",
                        lambda _w, text, **k: shown.append((text, k)) or answer)
    return shown, opened


def test_an_existing_installation_sees_the_news_once(ed, host, monkeypatch):
    config.set_seen_news(0)
    shown, opened = _answers(ed, monkeypatch, False)
    host.on_setup_wizard = lambda start="welcome": opened.append(start)
    ed.MappingEditor._maybe_show_news(host)
    assert len(shown) == 1 and not opened
    text, kwargs = shown[0]
    assert "events probe" in text and "🔍 Check these folders" in text
    assert kwargs["ok_text"] == "Connect the probe…"
    assert config.seen_news() == ed.MappingEditor.NEWS_LEVEL
    ed.MappingEditor._maybe_show_news(host)
    assert len(shown) == 1                      # closed: never again


def test_connect_the_probe_opens_the_wizard_on_its_probe_page(
        ed, host, monkeypatch):
    config.set_seen_news(0)
    shown, opened = _answers(ed, monkeypatch, True)
    host.on_setup_wizard = lambda start="welcome": opened.append(start)
    ed.MappingEditor._maybe_show_news(host)
    assert opened == ["probe"]


def test_the_news_wait_for_another_open_dialog(ed, host, monkeypatch):
    config.set_seen_news(0)
    shown, _opened = _answers(ed, monkeypatch, False)
    other = tk.Toplevel(host)
    later = []
    host.after = lambda ms, fn: later.append(ms)
    ed.MappingEditor._maybe_show_news(host)
    assert shown == [] and later == [1000]
    assert config.seen_news() == 0
    other.destroy()


def test_a_new_installation_is_marked_seen(ed, host):
    config.set_seen_news(0)
    ed.MappingEditor._mark_news_seen(host)
    assert config.seen_news() == ed.MappingEditor.NEWS_LEVEL
