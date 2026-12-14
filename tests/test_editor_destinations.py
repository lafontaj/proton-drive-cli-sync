"""The editor and the Proton folder of a one-way mapping marked ♻.

The engine marks a one-way mapping whose Proton folder is gone, in the trash
or moved (key __meta__/dest_missing of the cache, for that folder). The editor
shows ♻ in the “Ready” column, colours the whole row, and says in the status
bar what happened and the way out. The mark is for the mapping's CURRENT
destination: changing the destination clears it at once.
"""

import types

import pytest


@pytest.fixture
def ed():
    return pytest.importorskip("proton_mapping_editor")


def _m(source="/h/Up", dest="/my-files/Backups", **extra):
    m = {"type": "folder", "source": source, "dest_parent": dest}
    m.update(extra)
    return m


def _cache(missing="trashed", now_at=None, remote="/my-files/Backups/Up",
           source="/h/Up"):
    entry = {"remote": remote, "missing": missing}
    if now_at:
        entry["now_at"] = now_at
    return {"__meta__": {"dest_missing": {source: entry}},
            source: {"sig": {"remote_folder": remote}, "subtree_complete": True}}


def test_a_marked_upload_mapping_shows_reset_and_a_coloured_row(ed):
    E = ed.MappingEditor
    host = types.SimpleNamespace(_dest_missing_mark=E._dest_missing_mark,
                                 _effective_excl_fingerprint=lambda m: None,
                                 _sha1_verified_at=lambda m, d: None)
    assert E._mapping_state_symbol(host, _m(), _cache()) == "♻"
    assert ed.row_tags("♻") == (ed.ATTENTION_TAG,)
    assert ed.row_tags("✅") == ()
    assert ed.row_tags("⏳") == ()


def test_the_mark_is_for_the_current_destination_only(ed):
    E = ed.MappingEditor
    assert E._dest_missing_mark(_m(), _cache()) is not None
    assert E._dest_missing_mark(_m(dest="/my-files/Archive"), _cache()) is None
    assert E._dest_missing_mark(_m(), {}) is None
    assert E._dest_missing_mark(_m(), {"__meta__": "broken"}) is None


@pytest.mark.parametrize("missing, now_at, words", [
    ("trashed", None, ["Proton trash", "♻ Reset mapping"]),
    ("moved", "/my-files/Archive/Up",
     ["it is now /my-files/Archive/Up", "Set the destination to /my-files/Archive"]),
    ("moved", "/my-files/Backups/Other",
     ["moved and renamed", "Rename it back to Up on Proton"]),
    ("moved", None, ["out of “My files”"]),
    ("gone", None, ["no longer exists", "♻ Reset mapping"]),
])
def test_the_status_bar_says_what_happened_and_the_way_out(ed, missing, now_at, words):
    E = ed.MappingEditor
    host = types.SimpleNamespace(_dest_missing_mark=E._dest_missing_mark,
                                 _read_cache_data=lambda: {})
    text = E._reset_reason(host, _m(), _cache(missing, now_at))
    for word in words:
        assert word in text, text


def test_without_two_way_mappings_a_missing_probe_is_not_a_fault(ed):
    E = ed.MappingEditor
    host = types.SimpleNamespace(_twoway_mappings=lambda: [],
                                 _probe_text_one_way=E._probe_text_one_way)
    text, colour = E._probe_text(host, {"state": "missing"})
    assert "not checked" in text and "paused" not in text
    assert colour == "#555577"
    text, colour = E._probe_text(host, {"state": "signed-out"})
    assert "not signed in" in text and "not checked" in text
    assert colour == "#e8a200"
    text, _colour = E._probe_text(host, {"state": "signed-in", "primary": "a@b"})
    assert text.endswith("a@b")


def test_with_a_two_way_mapping_the_probe_line_speaks_of_the_pause(ed):
    E = ed.MappingEditor
    host = types.SimpleNamespace(_twoway_mappings=lambda: [_m(direction="twoway")],
                                 _probe_text_one_way=E._probe_text_one_way)
    text, _colour = E._probe_text(host, {"state": "missing"})
    assert "two-way sync paused" in text


def test_the_row_colour_follows_the_state_column(ed, tmp_path, monkeypatch):
    """Built for real under Xvfb: the tag is set on insertion and kept in step
    by the periodic refresh of the state column."""
    import tkinter as tk
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    try:
        root.withdraw()
        from tkinter import ttk
        tree = ttk.Treeview(root, columns=("state", "watch"), show="headings")
        tree.tag_configure(ed.ATTENTION_TAG, background=ed.ATTENTION_BG)
        state = {"symbol": "♻"}
        host = types.SimpleNamespace(
            tree=tree, mappings=[_m()], _read_cache_data=lambda: {},
            _mapping_state_symbol=lambda m, d=None: state["symbol"],
            _alert_counts=lambda: {},
            _changes_count=ed.MappingEditor._changes_count,
            _watch_states=lambda: {},
            _watch_symbol=ed.MappingEditor._watch_symbol)
        tree.insert("", "end", iid="0", values=("", ""))
        ed.MappingEditor._refresh_state_column(host)
        assert list(tree.item("0", "tags")) == [ed.ATTENTION_TAG]
        state["symbol"] = "✅"
        ed.MappingEditor._refresh_state_column(host)
        assert not tree.item("0", "tags")
    finally:
        root.destroy()
