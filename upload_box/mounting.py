"""Mount cards read-only.

Read-only matters twice: the box can never damage a recording, and a card
may be pulled at any moment without leaving a dirty file system behind.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from upload_box.devices import CardDevice, Runner, run_command

logger = logging.getLogger("upload_box.mounting")

# ro: see above. The others: never execute anything that sits on a card.
MOUNT_OPTIONS = "ro,nosuid,nodev,noexec"
# FAT stores local time without a zone. Without a fixed one, file times would
# shift by an hour after a clock change and copied files would look new.
_EXTRA_OPTIONS = {"vfat": ",tz=UTC"}


class CardMounter:
    def __init__(self, base: Path, run: Runner = run_command) -> None:
        self.base = Path(base)
        self._run = run

    def mount(self, card: CardDevice) -> Path:
        """Make the card readable and return its root. Raises ``OSError``."""
        own = self.base / card.key
        if card.mountpoint:
            current = Path(card.mountpoint)
            if current.parent != self.base:
                return current  # a desktop was faster: read from its mount
            # Leftover, possibly of the card that was in this slot before.
            # Never read through it: that could mix two cards.
            self.release(current)
        own.mkdir(parents=True, exist_ok=True)
        self._run([
            "mount", "-t", card.fstype,
            "-o", MOUNT_OPTIONS + _EXTRA_OPTIONS.get(card.fstype, ""),
            card.path, str(own),
        ])
        return own

    def release(self, root: Path) -> None:
        """Drop one of our mounts, even if the card is already gone."""
        root = Path(root)
        if root.parent != self.base:
            return  # not ours
        try:
            # Lazy: a pulled card would otherwise leave a busy, dead mount.
            self._run(["umount", "--lazy", str(root)])
        except OSError as exc:
            logger.debug("umount %s: %s", root, exc)
        try:
            os.rmdir(root)  # refuses non-empty dirs, so it cannot delete data
        except OSError as exc:
            logger.debug("rmdir %s: %s", root, exc)

    def release_all(self) -> None:
        """Clean up mounts a previous run left behind (crash, kill)."""
        if self.base.is_dir():
            for child in sorted(self.base.iterdir()):
                self.release(child)
