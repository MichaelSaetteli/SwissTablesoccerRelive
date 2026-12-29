"""Upload box: the guided hardware check, without hardware."""

from __future__ import annotations

import upload_box.hardware_check as hc
from upload_box.devices import CardDevice


def test_trouble_lines_pick_usb_and_power_faults() -> None:
    log = (
        "usb 2-1.3: reset SuperSpeed USB device number 7 using xhci-hcd\n"
        "exFAT-fs (sda1): mounted\n"
        "hwmon hwmon3: Undervoltage detected!\n"
        "Buffer I/O error on dev sdc1, logical block 0\n"
    )
    assert len(hc.trouble_lines(log)) == 3
    assert hc.trouble_lines("usb 2-1: new SuperSpeed USB device number 3") == []


def test_storage_candidates_exclude_cards_and_system_card() -> None:
    def fs(name, fstype, **kw):
        return {"name": name, "path": f"/dev/{name}", "fstype": fstype, **kw}
    devices = [
        fs("sda", None, tran="usb", rm=True, children=[fs("sda1", "exfat")]),
        fs("sdb", None, tran="usb", rm=False, children=[fs("sdb1", "exfat")]),
        fs("mmcblk0", None, tran="mmc", rm=False, children=[fs("mmcblk0p2", "ext4")]),
    ]
    assert [d["path"] for d in hc.storage_candidates(devices)] == ["/dev/sdb1"]


def test_link_speed_is_the_slowest_link(tmp_path) -> None:
    node = tmp_path / "usb2" / "2-1" / "2-1.4" / "block" / "sda"
    node.mkdir(parents=True)
    (tmp_path / "usb2" / "speed").write_text("10000\n")
    (tmp_path / "usb2" / "2-1" / "speed").write_text("480\n")
    (tmp_path / "usb2" / "2-1" / "2-1.4" / "speed").write_text("5000\n")
    assert hc.link_speed("/dev/sda", sysfs=node.parent) == 480
    assert hc.link_speed("/dev/sda", sysfs=tmp_path / "none") is None


def test_load_reads_copies_and_reports_errors(tmp_path) -> None:
    card = tmp_path / "sda1"
    card.write_bytes(b"x" * 1000)
    out = tmp_path / "out"
    out.mkdir()
    load = hc.Load([str(card), str(tmp_path / "missing")], out)
    assert load.run(0.05) > 0
    assert (out / "sda1").stat().st_size == load.bytes[str(card)]
    assert list(load.errors) == [str(tmp_path / "missing")]


def test_detection_dialogue(monkeypatch, capsys) -> None:
    cards = [
        CardDevice("/dev/sda1", "ET01", "A", "exfat", 1),
        CardDevice("/dev/sdb1", "SANDISK", "B", "exfat", 1),
    ]
    answers = iter(["", "2", ""])
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))
    monkeypatch.setattr(hc.time, "sleep", lambda s: None)
    monkeypatch.setattr(hc, "_cards", lambda: cards)
    monkeypatch.setattr(hc, "link_speed", lambda path: 5000)
    result = hc.check_detection()
    assert result.startswith("Erkennung: 2 von 2 Karten, 1 mit gültigem Namen")
    shown = capsys.readouterr().out
    assert "Einzel, Tisch 1" in shown and "Name unbekannt" in shown


def test_tournament_estimate() -> None:
    assert hc.tournament_minutes(400) == 25
