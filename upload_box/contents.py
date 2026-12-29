"""List the videos on a card and tell old leftovers from new recordings.

``upload_client.manifest.build_manifest`` walks with ``Path.rglob``, which
silently skips folders it cannot read on newer Python versions. For the box
that would be fatal: a card with a read error would look complete, turn
green and be wiped. This walk raises instead.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from upload_client.dcim import DcimFolder, default_selected_names
from upload_client.manifest import VIDEO_SUFFIXES

_SKIPPED_DIRS = {"$recycle.bin", "system volume information"}


@dataclass(frozen=True)
class SourceFile:
    """One video on the card. All three fields together identify it."""

    rel: str        # POSIX path relative to the card root
    size: int
    mtime_ns: int
    old: bool = False  # from an older recording session, see mark_old()

    @property
    def identity(self) -> Tuple[str, int, int]:
        return (self.rel, self.size, self.mtime_ns)


def _raise(exc: OSError) -> None:
    raise exc


def list_videos(root: Path) -> List[SourceFile]:
    """All ``.mp4`` files below *root* in walk order. Raises ``OSError``."""
    root = Path(root)
    found: List[SourceFile] = []
    for folder, dirs, names in os.walk(root, onerror=_raise):
        dirs[:] = [
            d for d in dirs
            if not d.startswith(".") and d.lower() not in _SKIPPED_DIRS
        ]
        for name in names:
            # "._x.mp4" are macOS side files, not recordings.
            if name.startswith(".") or not name.lower().endswith(VIDEO_SUFFIXES):
                continue
            path = Path(folder) / name
            stat = path.stat()
            found.append(SourceFile(
                rel=path.relative_to(root).as_posix(),
                size=stat.st_size, mtime_ns=stat.st_mtime_ns,
            ))
    return _mark_old(root, sorted(found, key=lambda f: f.rel))


def _dcim_folder(rel: str) -> Optional[str]:
    parts = rel.split("/")
    if len(parts) >= 3 and parts[0].upper() == "DCIM":
        return "/".join(parts[:2])
    return None


def _mark_old(root: Path, files: List[SourceFile]) -> List[SourceFile]:
    """Flag files outside the newest DCIM cluster (gap of more than 3 days).

    Same rule as the Windows tool (docs/UPLOAD_CLIENT_INGEST.md). The box
    still copies them - nobody is asked, so nothing may get lost - but they
    are marked to be left out of the upload.
    """
    groups: Dict[str, List[SourceFile]] = {}
    for file in files:
        folder = _dcim_folder(file.rel)
        if folder is not None:
            groups.setdefault(folder, []).append(file)
    folders = [
        DcimFolder(
            path=root / rel, name=rel,
            created=datetime.fromtimestamp((root / rel).stat().st_mtime),
            video_count=len(members), video_bytes=sum(f.size for f in members),
        )
        for rel, members in groups.items()
    ]
    old: Set[str] = set(groups) - default_selected_names(folders)
    if not old:
        return files
    return [
        SourceFile(f.rel, f.size, f.mtime_ns, old=_dcim_folder(f.rel) in old)
        for f in files
    ]
