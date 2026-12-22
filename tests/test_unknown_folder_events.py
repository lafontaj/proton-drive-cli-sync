"""An event about an item the base knows, in a folder the base does not know
by its id.

Found in production: a file the engine had just replaced (and listed again)
was signalled « removed from Proton » when the stream reported it, because
the folder it is in had been listed but never recorded as a node itself
(that happens only when ITS parent is listed). Two corrections:

- a listing records the listed folder itself, by the id its items carry as
  their parent (``parentUid``);
- an item whose old folder and new folder are both unknown by id stays where
  it was: the base cannot tell that it moved.

An item that leaves a folder the base knows by id, for one it does not
know, has really left: it is still forgotten (and signalled by the caller)."""

import syncdb
import twoway_events

ROOT = "/my-files/Backups/Up"
DEEP = ROOT + "/a/b"


def _db(tmp_path):
    return syncdb.SyncDB(str(tmp_path / "base.sqlite"))


def _file(uid, name="x.txt"):
    return {"name": name, "uid": uid, "type": "file", "claimed_size": 3}


def _event(uid, name, parent_uid, kind="node_updated"):
    return {"type": kind, "nodeUid": uid,
            "node": {"uid": uid, "name": name, "parentUid": parent_uid,
                     "type": "file", "trashed": False, "size": 3}}


def test_a_listing_records_the_listed_folder_by_its_parent_id(tmp_path):
    with _db(tmp_path) as db:
        db.record_listing(DEEP, [_file("u1")], 100.0, "fold-b")
        folder = db.node_at(DEEP)
        assert folder is not None
        assert folder["uid"] == "fold-b" and folder["type"] == "folder"
        assert db.node("u1")["remote_path"] == DEEP + "/x.txt"
        # The stream now finds the folder of an item that changes in it.
        twoway_events._apply_event(db, _event("u2", "y.txt", "fold-b",
                                              "node_created"), 200.0)
        assert db.node("u2")["remote_path"] == DEEP + "/y.txt"
        assert db.node("u1") is not None


def test_a_listing_without_the_folder_id_records_its_items_only(tmp_path):
    with _db(tmp_path) as db:
        db.record_listing(DEEP, [_file("u1")], 100.0)
        assert db.node_at(DEEP) is None
        assert db.node("u1") is not None


def test_a_folder_listed_again_under_another_id_is_a_new_folder(tmp_path):
    with _db(tmp_path) as db:
        db.record_listing(DEEP, [_file("u1")], 100.0, "fold-b")
        db.record_listing(DEEP, [_file("u9")], 200.0, "fold-new")
        assert db.node_at(DEEP)["uid"] == "fold-new"
        assert db.node("fold-b") is None
        assert db.node("u1") is None
        assert db.node("u9")["remote_path"] == DEEP + "/x.txt"


def test_an_item_whose_folders_are_both_unknown_stays_in_place(tmp_path):
    """The production case: the folder was listed before listings recorded
    it; the item changes, its event names a parent the base cannot find."""
    with _db(tmp_path) as db:
        db.record_listing(DEEP, [_file("u1")], 100.0)        # folder not known
        twoway_events._apply_event(db, _event("u1", "x.txt", "fold-b"), 200.0)
        node = db.node("u1")
        assert node is not None and node["remote_path"] == DEEP + "/x.txt"
        # Renamed in place: the new name is kept, in the same folder.
        twoway_events._apply_event(db, _event("u1", "z.txt", "fold-b"), 300.0)
        assert db.node("u1")["remote_path"] == DEEP + "/z.txt"


def test_an_item_that_leaves_a_known_folder_for_an_unknown_one_is_gone(
        tmp_path):
    with _db(tmp_path) as db:
        db.record_listing(DEEP, [_file("u1")], 100.0, "fold-b")
        twoway_events._apply_event(db, _event("u1", "x.txt", "elsewhere"),
                                   200.0)
        assert db.node("u1") is None
        assert db.node_at(DEEP)["uid"] == "fold-b"


def test_a_trashed_item_is_forgotten_even_in_an_unknown_folder(tmp_path):
    with _db(tmp_path) as db:
        db.record_listing(DEEP, [_file("u1")], 100.0)
        event = _event("u1", "x.txt", "fold-b")
        event["node"]["trashed"] = True
        twoway_events._apply_event(db, event, 200.0)
        assert db.node("u1") is None


def test_a_known_item_missing_here_is_only_signalled_for_new_content():
    """An item the base knew at that place, now missing here, was not added
    on Proton: only another content (revision or SHA-1) is worth a signal."""
    before = {"type": "file", "revision_uid": "r1", "sha1": "aa"}
    same = {"type": "file", "revision_uid": "r1", "sha1": "aa"}
    assert not twoway_events._content_changed(before, same)
    assert twoway_events._content_changed(before, dict(same, revision_uid="r2"))
    assert twoway_events._content_changed(before, dict(same, sha1="bb"))
    assert not twoway_events._content_changed(before, {"type": "file"})
    assert not twoway_events._content_changed(
        {"type": "folder"}, {"type": "folder", "revision_uid": "x"})
