"""The engine's header counts the two-way mappings, and numbers them after the
upload ones: "N entry(ies)", "Mapping 1/N", ..., "Two-way mapping N/N"."""

import json
import re


def _m(source, dest, **extra):
    m = {"type": "folder", "source": str(source), "dest_parent": dest}
    m.update(extra)
    return m


def _tw(source, dest, **extra):
    extra.setdefault("source_kind", "local")
    return _m(source, dest, direction="twoway", **extra)


def _write(tmp_path, upload, sync):
    path = tmp_path / "m.json"
    path.write_text(json.dumps({"mappings": upload, "sync_mappings": sync}),
                    encoding="utf-8")
    return path


def _header(out):
    hit = re.search(r"== Proton Drive sync — (\d+) entry\(ies\)", out)
    assert hit, out
    return int(hit.group(1))


def _numbers(out):
    """[(kind, i, n), ...] in the order of the log."""
    found = []
    for line in out.splitlines():
        hit = re.match(r"▶ (Mapping|Two-way mapping) (\d+)/(\d+)", line)
        if hit:
            found.append((hit.group(1), int(hit.group(2)), int(hit.group(3))))
    return found


def _tree(local_tree):
    return local_tree({
        "Up1/a.txt": (b"A", 1_000_000_000),
        "Up2/b.txt": (b"B", 1_000_000_000),
        "Two/c.txt": (b"C", 1_000_000_000),
    })


def test_header_and_numbering_cover_both_kinds(local_tree, engine, tmp_path):
    src = _tree(local_tree)
    cfg = _write(tmp_path,
                 [_m(src / "Up1", "/my-files/U1"), _m(src / "Up2", "/my-files/U2")],
                 [_tw(src / "Two", "/my-files/T")])
    result = engine(cfg)
    out = result.stdout
    assert result.returncode == 0, out + result.stderr
    assert _header(out) == 3
    assert _numbers(out) == [("Mapping", 1, 3), ("Mapping", 2, 3),
                             ("Two-way mapping", 3, 3)]


def test_two_way_only(local_tree, engine, tmp_path):
    src = _tree(local_tree)
    cfg = _write(tmp_path, [], [_tw(src / "Two", "/my-files/T")])
    result = engine(cfg)
    out = result.stdout
    assert result.returncode == 0, out + result.stderr
    assert _header(out) == 1
    assert _numbers(out) == [("Two-way mapping", 1, 1)]


def test_a_skipped_two_way_entry_is_not_counted(local_tree, engine, tmp_path):
    """An entry the pass does not run keeps its "⏭" line and no number."""
    src = _tree(local_tree)
    cfg = _write(tmp_path, [_m(src / "Up1", "/my-files/U1")],
                 [_tw(src / "Two", "/my-files/T"),
                  _m(src / "Up2", "/my-files/X", direction="download")])
    result = engine(cfg)
    out = result.stdout
    assert result.returncode == 0, out + result.stderr
    assert "unknown direction" in out
    assert _header(out) == 2
    assert _numbers(out) == [("Mapping", 1, 2), ("Two-way mapping", 2, 2)]


def test_only_source_restricts_both_kinds(local_tree, engine, tmp_path):
    src = _tree(local_tree)
    cfg = _write(tmp_path,
                 [_m(src / "Up1", "/my-files/U1"), _m(src / "Up2", "/my-files/U2")],
                 [_tw(src / "Two", "/my-files/T")])
    result = engine(cfg, "--only-source", src / "Up1",
                    "--only-source", src / "Two")
    out = result.stdout
    assert result.returncode == 0, out + result.stderr
    assert _header(out) == 3
    assert "Restricted to 2 selected mapping(s) (of 3)." in out
    assert _numbers(out) == [("Mapping", 1, 2), ("Two-way mapping", 2, 2)]


def test_upload_only_is_unchanged(local_tree, engine, tmp_path):
    src = _tree(local_tree)
    cfg = _write(tmp_path,
                 [_m(src / "Up1", "/my-files/U1"), _m(src / "Up2", "/my-files/U2")],
                 [])
    result = engine(cfg)
    out = result.stdout
    assert result.returncode == 0, out + result.stderr
    assert _header(out) == 2
    assert _numbers(out) == [("Mapping", 1, 2), ("Mapping", 2, 2)]
