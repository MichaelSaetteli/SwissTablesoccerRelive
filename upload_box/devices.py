"""Find SD cards on Linux via ``lsblk``.

``upload_client.mounts`` relies on a desktop having mounted the cards and
knows no serial on Linux. The box has no desktop, so it looks at the block
devices itself. ``lsblk`` delivers everything needed in one call: volume
name, volume id (stable per formatted card), removable flag and mount point.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator, List, Optional, Sequence, Tuple

CARD_FILESYSTEMS = ("vfat", "exfat")
_COLUMNS = "NAME,PATH,TYPE,FSTYPE,LABEL,UUID,SIZE,RM,TRAN,MODEL,MOUNTPOINT"
_TIMEOUT = 20

# Runs a command and returns stdout; raises OSError on any failure.
Runner = Callable[[Sequence[str]], str]


class DeviceError(OSError):
    """The device list could not be read (this is not "no cards")."""


@dataclass(frozen=True)
class CardDevice:
    """One readable file system on a removable USB medium."""

    path: str                  # /dev/sda1
    label: Optional[str]
    volume_id: Optional[str]   # FAT/exFAT volume serial, e.g. "1A2B-3C4D"
    fstype: str
    size: int
    mountpoint: Optional[str] = None  # set if something already mounted it

    @property
    def key(self) -> str:
        """Identifies *this medium in this slot*.

        Contains the volume id, so swapping two cards in one slot between
        two polls is still seen as one card leaving and another arriving.
        """
        raw = f"{Path(self.path).name}-{self.volume_id or self.label or 'x'}"
        return "".join(c if c.isalnum() or c in "-_" else "_" for c in raw)


def run_command(cmd: Sequence[str], timeout: float = _TIMEOUT) -> str:
    try:
        done = subprocess.run(
            list(cmd), check=True, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout,
        )
    except subprocess.CalledProcessError as exc:
        raise OSError(
            f"{cmd[0]}: {(exc.stderr or '').strip() or exc.returncode}"
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise OSError(f"{cmd[0]}: timeout") from exc
    return done.stdout


def read_block_devices(run: Runner = run_command) -> List[dict]:
    """Return lsblk's device tree. Raises ``DeviceError`` if unreadable."""
    try:
        raw = json.loads(run(["lsblk", "--json", "--bytes", "-o", _COLUMNS]))
        devices = raw["blockdevices"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise DeviceError(f"Geräteliste nicht lesbar: {exc}") from exc
    return devices


def _flag(value: object) -> bool:
    # util-linux prints real booleans; older versions print "0" / "1".
    return value in (True, 1, "1")


def _filesystems(node: dict) -> Iterator[dict]:
    """The node itself (card without partition table) and its partitions."""
    yield node
    for child in node.get("children") or []:
        yield from _filesystems(child)


def find_cards(
    devices: Sequence[dict], *, transports: Tuple[str, ...] = ("usb",),
    require_removable: bool = True,
) -> List[CardDevice]:
    """Pick the SD cards out of lsblk's tree.

    Card readers report their media as removable, USB SSDs do not. Requiring
    the flag keeps an unmounted exFAT storage SSD from being read as a card.
    """
    cards: List[CardDevice] = []
    for disk in devices:
        if require_removable and not _flag(disk.get("rm")):
            continue
        if (disk.get("tran") or "") not in transports:
            continue
        for fs in _filesystems(disk):
            if fs.get("fstype") not in CARD_FILESYSTEMS:
                continue
            cards.append(CardDevice(
                path=fs["path"],
                label=(fs.get("label") or "").strip() or None,
                volume_id=fs.get("uuid") or None,
                fstype=fs["fstype"],
                size=int(fs.get("size") or 0),
                mountpoint=fs.get("mountpoint") or None,
            ))
    return sorted(cards, key=lambda c: c.path)
