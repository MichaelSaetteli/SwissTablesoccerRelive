"""Mount the external SSD, whenever it shows up.

Not done with /etc/fstab: that only helps when the SSD is there at boot. The
box has to cope with an SSD that is plugged in later, or pulled and put back.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Callable, Optional, Tuple

from upload_box.devices import Runner, run_command

logger = logging.getLogger("upload_box.storage")

_OPTIONS = "noatime,nosuid,nodev,noexec"
_MOUNTINFO = Path("/proc/self/mountinfo")

DeviceNumber = Tuple[int, int]


def mounted_device(
    root: Path, mountinfo: Path = _MOUNTINFO,
) -> Optional[DeviceNumber]:
    """Number of the device mounted at *root*, ``None`` if there is none."""
    found = None
    for line in mountinfo.read_text(encoding="utf-8").splitlines():
        parts = line.split()
        if parts[4] == root.as_posix():
            major, minor = parts[2].split(":")
            found = (int(major), int(minor))  # the last one is on top
    return found


def device_number(device: Path) -> Optional[DeviceNumber]:
    try:
        number = os.stat(device).st_rdev
    except OSError:
        return None
    return os.major(number), os.minor(number)


class StorageMount:
    """Keeps *device* mounted at *root*. ``ensure()`` never raises."""

    def __init__(
        self, device: Path, root: Path, run: Runner = run_command,
        *,
        mounted: Callable[[Path], Optional[DeviceNumber]] = mounted_device,
        number: Callable[[Path], Optional[DeviceNumber]] = device_number,
    ) -> None:
        self._device = Path(device)
        self._root = Path(root)
        self._run = run
        self._mounted = mounted
        self._number = number
        self._last_error = ""

    def ensure(self) -> None:
        try:
            self._ensure()
            self._last_error = ""
        except OSError as exc:
            if str(exc) != self._last_error:  # tried again on every tick
                logger.error("SSD: %s", exc)
            self._last_error = str(exc)

    def _ensure(self) -> None:
        present = self._number(self._device)
        current = self._mounted(self._root)
        if current is not None and current != present:
            # Pulled, or back under another number: the old mount is dead.
            logger.warning("SSD is gone, dropping its mount")
            self._run(["umount", "--lazy", str(self._root)])
            current = None
        if current is None and present is not None:
            self._root.mkdir(parents=True, exist_ok=True)
            self._run(["mount", "-t", "ext4", "-o", _OPTIONS,
                       str(self._device), str(self._root)])
            logger.info("SSD mounted at %s", self._root)
