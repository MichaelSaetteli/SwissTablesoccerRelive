"""Fakes for the upload-box tests: cards, mounts and an SSD without hardware."""

from __future__ import annotations

import os
import shutil
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set

from upload_box.config import BoxConfig
from upload_box.devices import CardDevice, DeviceError
from upload_box.service import IngestService

T0 = 1_780_000_000  # fixed recording time, whole seconds


def write_video(
    root: Path, rel: str, content: bytes, *, mtime: float = T0,
) -> Path:
    path = Path(root) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    os.utime(path, (mtime, mtime))
    os.utime(path.parent, (mtime, mtime))
    return path


class FakeHardware:
    """Stands in for lsblk, mount and the SSD's mount state."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp = Path(tmp_path)
        self.ssd = self.tmp / "ssd"
        self.ssd.mkdir()
        self.ssd_present = True
        self.lsblk_broken = False
        self.devices: Dict[str, CardDevice] = {}
        self.mounted: Set[Path] = set()

    # -- what a person does ------------------------------------------------

    def make_card(self, name: str, files: Optional[Dict[str, bytes]] = None) -> Path:
        root = self.tmp / "media" / name
        root.mkdir(parents=True, exist_ok=True)
        if files is None:
            files = {
                "DCIM/100PANA/0001.MP4": b"a" * 1000,
                "DCIM/100PANA/0002.MP4": b"b" * 2000,
            }
        for rel, content in files.items():
            write_video(root, rel, content)
        return root

    def insert(
        self, medium: str, *, label: Optional[str], slot: str = "sda1",
        volume_id: Optional[str] = None,
    ) -> CardDevice:
        card = CardDevice(
            path=f"/dev/{slot}", label=label,
            volume_id=volume_id or f"ID-{medium}", fstype="exfat", size=10**9,
            mountpoint=str(self.tmp / "media" / medium),
        )
        self.devices[slot] = card
        self.mounted.add(Path(card.mountpoint))
        return card

    def pull(self, slot: str = "sda1") -> None:
        card = self.devices.pop(slot)
        self.mounted.discard(Path(card.mountpoint))

    # -- what the service sees ---------------------------------------------

    def list_cards(self) -> List[CardDevice]:
        if self.lsblk_broken:
            raise DeviceError("lsblk kaputt")
        return list(self.devices.values())

    def mount(self, card: CardDevice) -> Path:
        root = Path(card.mountpoint)
        if root not in self.mounted:
            raise OSError("no medium")
        return root

    def release(self, root: Path) -> None:
        pass

    def release_all(self) -> None:
        pass

    def is_mount(self, path: Path) -> bool:
        path = Path(path)
        return self.ssd_present if path == self.ssd else path in self.mounted


class FakeClock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def make_service(
    hw: FakeHardware, clock: Optional[FakeClock] = None, **config,
) -> IngestService:
    config.setdefault("min_free_gb", 0)
    return IngestService(
        BoxConfig(storage_root=hw.ssd, mount_base=hw.tmp / "run", **config),
        list_cards=hw.list_cards, mounter=hw, is_mount=hw.is_mount,
        clock=clock or FakeClock(),
    )


def wait_until(condition: Callable[[], bool], timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("condition not reached in time")
        time.sleep(0.005)


def settle(service: IngestService) -> None:
    """One tick, then wait until no worker is busy any more."""
    service.tick()
    wait_until(lambda: not service._active)


def phases(service: IngestService) -> Dict[Optional[str], str]:
    return {c.label: c.phase for c in service.snapshot().cards}


def copied_files(hw: FakeHardware) -> Dict[str, bytes]:
    """Every finished video on the SSD, keyed by path inside its job."""
    out: Dict[str, bytes] = {}
    for path in sorted((hw.ssd / "cards").glob("*/files/**/*")):
        if path.is_file() and path.suffix != ".partial":
            job, _, rel = path.relative_to(hw.ssd / "cards").as_posix().split("/", 2)
            out[f"{job}:{rel}"] = path.read_bytes()
    return out


def remove_ssd_content(hw: FakeHardware) -> None:
    shutil.rmtree(hw.ssd)
    hw.ssd.mkdir()
