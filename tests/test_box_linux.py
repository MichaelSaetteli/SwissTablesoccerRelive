"""Upload box against real FAT/exFAT volumes on loop devices.

Everything else fakes lsblk and mount; this proves the real commands work.
Needs Linux and root, so it only runs in the CI job "upload-box-linux".
"""

from __future__ import annotations

import os
import subprocess

import pytest

from tests.box_helpers import settle, wait_until, write_video
from upload_box.config import BoxConfig
from upload_box.devices import find_cards, read_block_devices
from upload_box.mounting import CardMounter
from upload_box.service import IngestService

pytestmark = pytest.mark.skipif(
    os.environ.get("STS_BOX_LINUX") != "1", reason="needs Linux and root")


def _sh(*cmd) -> str:
    return subprocess.run(
        [str(c) for c in cmd], check=True, capture_output=True, text=True,
    ).stdout.strip()


@pytest.fixture
def make_volume(tmp_path):
    """Create a formatted, filled volume; yields a factory for loop devices."""
    loops = []

    def _make(label: str, fstype: str) -> str:
        image = tmp_path / f"{label}.img"
        with image.open("wb") as fh:
            fh.truncate(64 * 1024 * 1024)
        loop = _sh("losetup", "--find", "--show", image)
        loops.append(loop)
        _sh(f"mkfs.{fstype}", "-n", label, loop)
        target = tmp_path / f"fill-{label}"
        target.mkdir()
        _sh("mount", loop, target)
        write_video(target, "DCIM/100PANA/0001.MP4", b"a" * 5_000_000)
        write_video(target, "DCIM/100PANA/0002.MP4", b"b" * 3_000_001)
        write_video(target, "DCIM/BACKUP.HST", b"x")
        _sh("umount", target)
        _sh("udevadm", "settle")
        return loop

    yield _make
    for loop in loops:
        subprocess.run(["losetup", "-d", loop], check=False)


def test_real_cards_end_to_end(tmp_path, make_volume) -> None:
    loops = {make_volume("ET01", "exfat"), make_volume("DT02", "vfat")}

    def cards():
        # Loop devices are neither USB nor removable; everything else is real.
        found = find_cards(
            read_block_devices(), transports=("",), require_removable=False)
        return [c for c in found if c.path in loops]

    # udev reads the names a moment after the volume appears. The box simply
    # looks again on its next pass; so does this test.
    wait_until(lambda: {c.label for c in cards()} == {"ET01", "DT02"})
    assert all(c.volume_id for c in cards())

    ssd = tmp_path / "ssd"
    ssd.mkdir()
    config = BoxConfig(
        storage_root=ssd, mount_base=tmp_path / "run",
        min_free_gb=0, require_storage_mount=False)

    for attempt in ("first", "after a restart"):
        box = IngestService(config, list_cards=cards)
        settle(box)
        views = {c.label: c for c in box.snapshot().cards}
        box.stop()
        assert {v.phase for v in views.values()} == {"safe"}, (attempt, views)

    assert (views["ET01"].discipline, views["DT02"].discipline) == ("Einzel", "Doppel")
    # The second run copied nothing: volume id and file times are stable.
    assert len(list((ssd / "cards").iterdir())) == 2
    sizes = sorted(p.stat().st_size for p in ssd.rglob("*.MP4"))
    assert sizes == [3_000_001, 3_000_001, 5_000_000, 5_000_000]
    assert str(tmp_path / "run") not in _sh("findmnt", "-rn", "-o", "TARGET")


def test_cards_are_mounted_read_only(tmp_path, make_volume) -> None:
    loop = make_volume("ET03", "exfat")
    def cards():
        found = find_cards(
            read_block_devices(), transports=("",), require_removable=False)
        return [c for c in found if c.path == loop]

    wait_until(lambda: len(cards()) == 1)
    (card,) = cards()
    mounter = CardMounter(tmp_path / "run")
    root = mounter.mount(card)
    try:
        with pytest.raises(OSError):
            (root / "x").write_text("x")
    finally:
        mounter.release(root)
    assert not root.exists()
