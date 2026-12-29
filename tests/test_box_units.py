"""Upload box: card names, lsblk parsing, mounting, contents, settings."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from tests.box_helpers import T0, write_video
from upload_box.config import ConfigError, load_config
from upload_box.contents import list_videos
from upload_box.devices import CardDevice, DeviceError, find_cards, read_block_devices
from upload_box.labels import CardAssignment, parse_card_label
from upload_box.mounting import CardMounter

DAY = 86400


@pytest.mark.parametrize("label, expected", [
    ("ET01", CardAssignment("Einzel", "ET01")),
    ("DT01", CardAssignment("Doppel", "ET01")),
    ("dt24 ", CardAssignment("Doppel", "ET24")),
    ("ET99", CardAssignment("Einzel", "ET99")),
])
def test_valid_card_names(label, expected) -> None:
    assert parse_card_label(label) == expected


@pytest.mark.parametrize("label", [
    None, "", "ET00", "ET1", "ET001", "E01", "XT01", "SANDISK32", "ET01 A",
    "NO NAME", "ET٠١",
])
def test_everything_else_is_unknown(label) -> None:
    assert parse_card_label(label) is None


def _disk(name, *, rm=True, tran="usb", fstype=None, children=None, **kw):
    return {
        "name": name, "path": f"/dev/{name}", "type": "disk", "rm": rm,
        "tran": tran, "fstype": fstype, "label": None, "uuid": None,
        "size": 64_000_000_000, "mountpoint": None,
        "children": children or [], **kw,
    }


def _part(name, label, fstype="exfat", uuid="1A2B-3C4D", **kw):
    return {
        "name": name, "path": f"/dev/{name}", "type": "part", "rm": True,
        "tran": None, "fstype": fstype, "label": label, "uuid": uuid,
        "size": 64_000_000_000, "mountpoint": None, **kw,
    }


def test_find_cards_picks_only_removable_usb_media() -> None:
    devices = [
        _disk("sda", children=[_part("sda1", "ET01")]),
        _disk("sdb", rm="1", children=[_part("sdb1", "DT07", "vfat")]),
        _disk("sdc", fstype="exfat", label="ET09", uuid="9-9"),  # no partitions
        _disk("sdd", size=0),                                    # empty slot
        _disk("sde", rm=False, children=[_part("sde1", "SSD")]),  # USB SSD
        _disk("sdf", children=[_part("sdf1", "data", "ext4")]),
        _disk("mmcblk0", tran="mmc", children=[_part("mmcblk0p1", "bootfs", "vfat")]),
    ]
    assert [(c.path, c.label) for c in find_cards(devices)] == [
        ("/dev/sda1", "ET01"), ("/dev/sdb1", "DT07"), ("/dev/sdc", "ET09"),
    ]


def test_card_key_changes_with_the_medium() -> None:
    def key(uuid):
        return CardDevice("/dev/sda1", "ET01", uuid, "exfat", 1).key
    assert key("AAAA-0001") != key("AAAA-0002")
    assert key("AAAA-0001") == "sda1-AAAA-0001"


@pytest.mark.parametrize("output", ["", "{}", "[]", '{"blockdevices"'])
def test_unreadable_device_list_is_an_error_not_an_empty_reader(output) -> None:
    with pytest.raises(DeviceError):
        read_block_devices(lambda cmd: output)


class _Commands:
    def __init__(self) -> None:
        self.calls = []

    def __call__(self, cmd) -> str:
        self.calls.append(list(cmd))
        return ""


def _card(**kw) -> CardDevice:
    return CardDevice("/dev/sda1", "ET01", "AAAA-0001", "exfat", 1, **kw)


def test_mount_is_read_only(tmp_path) -> None:
    run = _Commands()
    root = CardMounter(tmp_path, run).mount(_card())
    assert root == tmp_path / "sda1-AAAA-0001"
    (cmd,) = run.calls
    assert cmd[:3] == ["mount", "-t", "exfat"]
    assert "ro" in cmd[4].split(",")
    assert cmd[-2:] == ["/dev/sda1", str(root)]


def test_mount_uses_a_mount_made_by_the_desktop(tmp_path) -> None:
    run = _Commands()
    mounter = CardMounter(tmp_path / "own", run)
    root = mounter.mount(_card(mountpoint=str(tmp_path / "desktop")))
    assert root == tmp_path / "desktop"
    mounter.release(root)
    assert run.calls == []  # neither mounted nor unmounted by us


def test_mount_never_reads_through_the_previous_cards_mount(tmp_path) -> None:
    run = _Commands()
    stale = tmp_path / "sda1-OLD"
    root = CardMounter(tmp_path, run).mount(_card(mountpoint=str(stale)))
    assert root == tmp_path / "sda1-AAAA-0001"
    assert [c[0] for c in run.calls] == ["umount", "mount"]
    assert run.calls[0][-1] == str(stale)


def test_list_videos_only_mp4_no_side_files(tmp_path) -> None:
    for rel in (
        "DCIM/100PANA/0002.MP4", "DCIM/100PANA/0001.mp4",
        "DCIM/100PANA/._0001.mp4", "DCIM/BACKUP.HST", "notes.txt",
        ".Trashes/x.mp4", "$RECYCLE.BIN/y.mp4", "loose.mp4",
    ):
        write_video(tmp_path, rel, b"x")
    assert [f.rel for f in list_videos(tmp_path)] == [
        "DCIM/100PANA/0001.mp4", "DCIM/100PANA/0002.MP4", "loose.mp4",
    ]


def test_list_videos_marks_old_recordings_but_keeps_them(tmp_path) -> None:
    write_video(tmp_path, "DCIM/100PANA/0001.mp4", b"x", mtime=T0 - 30 * DAY)
    write_video(tmp_path, "DCIM/101PANA/0001.mp4", b"y", mtime=T0)
    write_video(tmp_path, "DCIM/102PANA/0001.mp4", b"z", mtime=T0 + DAY)
    assert [(f.rel, f.old) for f in list_videos(tmp_path)] == [
        ("DCIM/100PANA/0001.mp4", True),
        ("DCIM/101PANA/0001.mp4", False),
        ("DCIM/102PANA/0001.mp4", False),
    ]


def test_list_videos_raises_when_a_folder_is_unreadable(tmp_path, monkeypatch) -> None:
    write_video(tmp_path, "DCIM/100PANA/0001.mp4", b"x")
    write_video(tmp_path, "DCIM/101PANA/0001.mp4", b"y")
    real = os.scandir

    def flaky(path):
        if str(path).endswith("101PANA"):
            raise OSError(5, "Input/output error")
        return real(path)

    monkeypatch.setattr(os, "scandir", flaky)
    with pytest.raises(OSError):
        list_videos(tmp_path)


def test_example_config_is_valid() -> None:
    path = Path(__file__).parent.parent / "config" / "upload_box.example.json"
    config = load_config(path)
    assert config.max_parallel_cards == 4
    assert config.require_storage_mount


@pytest.mark.parametrize("raw", [
    {}, [], {"storage_root": "/x", "max_paralel_cards": 2},
    {"storage_root": "/x", "max_parallel_cards": 0},
    {"storage_root": "/x", "max_parallel_cards": "4"},
    {"storage_root": "/x", "poll_seconds": 0},
])
def test_bad_config_is_rejected(tmp_path, raw) -> None:
    path = tmp_path / "c.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(path)
