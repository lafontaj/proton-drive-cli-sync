"""The scheduled units' labels, and their rewrite when the editor opens.

The labels say what the unit does whatever the mode or the frequency. A unit
the application generated is rewritten when its label is not the one it would
write today; a unit written by hand is never rewritten for its label alone.
"""
import schedule_manager


def _units(tmp_path, monkeypatch):
    unit_dir = tmp_path / "user"
    unit_dir.mkdir()
    service = unit_dir / schedule_manager.SERVICE_NAME
    timer = unit_dir / schedule_manager.TIMER_NAME
    monkeypatch.setattr(schedule_manager, "SYSTEMD_USER_DIR", str(unit_dir))
    monkeypatch.setattr(schedule_manager, "SERVICE_PATH", str(service))
    monkeypatch.setattr(schedule_manager, "TIMER_PATH", str(timer))
    return service, timer


def _install(tmp_path, monkeypatch, service, timer, on_calendar="Sun *-*-* 03:00:00"):
    monkeypatch.setattr(schedule_manager, "_run", lambda args: (0, "active\n", ""))
    ok, _msg = schedule_manager.install_or_update(
        str(tmp_path / "mappings.json"), on_calendar=on_calendar, enable=False)
    assert ok


def test_the_labels_name_neither_a_direction_nor_a_frequency(tmp_path):
    service = schedule_manager.build_service_text(str(tmp_path / "m.json"))
    timer = schedule_manager.build_timer_text("Sun *-*-* 03:00:00")
    assert "Description=Proton Drive sync — scheduled full pass" in service
    assert "Description=Triggers the scheduled Proton Drive sync" in timer
    for text in (service, timer):
        assert "one-way" not in text and "once a day" not in text
        assert text.startswith(schedule_manager.GENERATED_MARK + "\n")


def test_units_written_today_need_nothing(tmp_path, monkeypatch):
    service, timer = _units(tmp_path, monkeypatch)
    _install(tmp_path, monkeypatch, service, timer)
    assert schedule_manager.service_needs_refresh() is False


def test_an_old_generated_service_label_is_rewritten_and_keeps_its_settings(
        tmp_path, monkeypatch):
    service, timer = _units(tmp_path, monkeypatch)
    _install(tmp_path, monkeypatch, service, timer)
    # A unit written by an earlier version: its comment, its old labels.
    old = service.read_text(encoding="utf-8")
    old = old.replace(schedule_manager.GENERATED_MARK + "\n", "")
    old = old.replace("Description=Proton Drive sync — scheduled full pass",
                      "Description=Proton Drive sync (NAS -> Proton, one-way)")
    assert "# Type=exec (et non oneshot)" in old
    service.write_text(old.replace("/mappings.json", "/mappings.json --delete"),
                       encoding="utf-8")
    timer.write_text(timer.read_text(encoding="utf-8").replace(
        "Triggers the scheduled Proton Drive sync",
        "Triggers the Proton Drive sync once a day"), encoding="utf-8")
    assert schedule_manager.service_needs_refresh() is True
    ok, _msg = schedule_manager.refresh_units()
    assert ok
    assert schedule_manager.service_needs_refresh() is False
    rewritten = service.read_text(encoding="utf-8")
    assert "one-way" not in rewritten
    assert "--delete" in rewritten
    assert "OnCalendar=Sun *-*-* 03:00:00" in timer.read_text(encoding="utf-8")
    assert "once a day" not in timer.read_text(encoding="utf-8")


def test_an_old_generated_timer_label_alone_is_rewritten(tmp_path, monkeypatch):
    service, timer = _units(tmp_path, monkeypatch)
    _install(tmp_path, monkeypatch, service, timer)
    timer.write_text(timer.read_text(encoding="utf-8").replace(
        "Triggers the scheduled Proton Drive sync",
        "Triggers the Proton Drive sync once a day"), encoding="utf-8")
    assert schedule_manager.service_needs_refresh() is True


def test_a_unit_written_by_hand_keeps_its_own_label(tmp_path, monkeypatch):
    service, timer = _units(tmp_path, monkeypatch)
    service.write_text(
        "[Unit]\nDescription=My backup\n\n[Service]\nType=exec\n"
        "ExecStart=/usr/bin/python3 /opt/app/proton_sync.py /data/m.json\n"
        "SuccessExitStatus=0 2 4\nRestartPreventExitStatus=5\n",
        encoding="utf-8")
    timer.write_text("[Unit]\nDescription=Nightly\n\n[Timer]\n"
                     "OnCalendar=*-*-* 03:00:00\n", encoding="utf-8")
    assert schedule_manager.service_needs_refresh() is False


def test_a_unit_without_restart_prevent_is_still_rewritten(tmp_path, monkeypatch):
    service, _timer = _units(tmp_path, monkeypatch)
    service.write_text(
        "[Unit]\nDescription=My backup\n\n[Service]\n"
        "ExecStart=/usr/bin/python3 /opt/app/proton_sync.py /data/m.json\n",
        encoding="utf-8")
    assert schedule_manager.service_needs_refresh() is True


def test_no_unit_needs_nothing(tmp_path, monkeypatch):
    _units(tmp_path, monkeypatch)
    assert schedule_manager.service_needs_refresh() is False
