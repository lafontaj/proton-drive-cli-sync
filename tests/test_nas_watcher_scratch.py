"""The NAS watcher ignores the work folder the two-way engine downloads into
(``.proton-sync-download-*``), as the watcher of the computer does.

Found in production with a two-way mapping whose source is on the NAS: a file
added on Proton was downloaded through that folder, the NAS watcher queued a
marker for it, and the real-time pass found it already gone (« ⊘ dossier
disparu, sauté »). Its removal would also have sent a pass to the parent
folder for nothing. Only the file arriving at its place counts."""

import importlib.util
import os
import sys

import nas_watcher

SOURCE = "/nas/Documents/Both ways"
SCRATCH = SOURCE + "/sub/.proton-sync-download-qsnr5h64"


def _targets():
    return [{"watch_dir": SOURCE, "type": "folder", "file_name": None,
             "user": "someone", "mapping_source": SOURCE}]


def _markers(module, tmp_path, path, is_delete, is_dir):
    queue = tmp_path / "queue"
    written = module.emit_marker(path, is_delete, is_dir, _targets(),
                                 queue_dir=str(queue))
    return written


def _check(module, tmp_path):
    # The work folder appears, receives the download, and goes.
    assert _markers(module, tmp_path, SCRATCH, False, True) == []
    assert _markers(module, tmp_path, SCRATCH + "/new.odt", False, False) == []
    assert _markers(module, tmp_path, SCRATCH + "/new.odt", True, False) == []
    assert _markers(module, tmp_path, SCRATCH, True, True) == []
    # The file at its place is seen, as any change of the user.
    placed = _markers(module, tmp_path, SOURCE + "/sub/new.odt", False, False)
    assert len(placed) == 1
    # A name that only looks like it, outside the prefix, is not ignored.
    other = _markers(module, tmp_path, SOURCE + "/sub/proton-sync-download.txt",
                     False, False)
    assert len(other) == 1
    assert module.users_for_path(SCRATCH, _targets()) == set()
    assert module.users_for_path(SOURCE + "/sub", _targets()) == {"someone"}


def test_the_work_folder_of_the_engine_makes_no_marker(tmp_path):
    _check(nas_watcher, tmp_path)


def test_the_same_without_the_helpers_of_the_local_watcher(
        tmp_path, monkeypatch):
    """Deployed without local_watcher.py, the NAS watcher uses its own copy of
    the helpers: the work folder is ignored there too."""
    monkeypatch.setitem(sys.modules, "local_watcher", None)
    spec = importlib.util.spec_from_file_location(
        "nas_watcher_alone", nas_watcher.__file__)
    alone = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(alone)
    assert alone.is_engine_scratch.__module__ == "nas_watcher_alone"
    _check(alone, tmp_path)
