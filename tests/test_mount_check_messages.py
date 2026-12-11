"""mount_check says what it finds, in words that can be translated; the
caller says what follows (deletions disabled, wipe refused...)."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import mount_check  # noqa: E402


def test_the_reasons_are_translatable_and_state_only(tmp_path):
    missing = str(tmp_path / "nope")
    ok, reason = mount_check.source_is_safe_for_delete(missing, "nfs")
    assert not ok and reason == "source not found: " + missing
    ok, reason = mount_check.source_is_safe_for_delete(str(tmp_path), None)
    assert not ok and "source type not declared" in reason
    assert "refus" not in reason.lower()


def test_a_source_declared_nfs_but_on_a_local_disk(tmp_path):
    ok, reason = mount_check.source_is_safe_for_delete(str(tmp_path), "nfs")
    assert not ok
    assert reason.startswith("source declared as NFS but now carried by ")
    assert "NAS disconnected?" in reason
    assert "Suppressions" not in reason and "blocked" not in reason


def test_the_detection_detail_is_translatable(tmp_path):
    info = mount_check.detect_source_kind(str(tmp_path))
    assert info["readable"]
    assert info["detail"].startswith(("Detected as LOCAL", "Detected as NFS"))
    assert mount_check.detect_source_kind(str(tmp_path / "x"))["detail"] == (
        "Source not found: " + str(tmp_path / "x"))


def test_mount_check_uses_gettext():
    import inspect
    source = inspect.getsource(mount_check)
    assert "from i18n import _" in source
    assert "for _ in" not in source     # would hide gettext inside the function
