"""Split ET-folders whose merged video would exceed the YouTube limit.

YouTube takes at most 12 hours per video. Each part is filled with whole
clips up to that length, the rest goes into a shorter last part. A folder
``ET03`` with 28 hours of clips is split into:

    ET03_1/   <- first 12 h (clips sorted by name)
    ET03_2/   <- next 12 h
    ET03_3/   <- remaining 4 h

If the length of a clip cannot be read, the folder is split into chunks of
``max_files`` (24 clips of 30 minutes = 12 h). Shorter folders are left
untouched. The original
``ET03`` directory is removed only if it ends up empty after the split.

This is the Linux port of ``2_OrganizeFolders.py``.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path
from typing import Callable, Iterable, List, Optional

sys.stdout.reconfigure(encoding="utf-8")

DEFAULT_MAX_FILES = 24
# Absorbs float rounding: 24 clips can add up to 12 h exactly.
ROUNDING_S = 0.01

Prober = Callable[[Path], Optional[float]]


def list_mp4_files(folder: Path) -> List[Path]:
    """Return MP4 files directly inside *folder* (case-insensitive), sorted."""
    return sorted(
        entry for entry in folder.iterdir()
        if entry.is_file() and entry.suffix.lower() == ".mp4"
    )


def chunk(files: List[Path], chunk_size: int) -> List[List[Path]]:
    """Split *files* into consecutive chunks of *chunk_size*."""
    if chunk_size <= 0:
        raise ValueError("chunk_size must be positive")
    return [files[i : i + chunk_size] for i in range(0, len(files), chunk_size)]


def group_by_duration(
    files: List[Path], durations: List[float], max_seconds: float,
) -> List[List[Path]]:
    """Fill each group with consecutive files up to *max_seconds*.

    A single file that is longer gets a group of its own.
    """
    groups: List[List[Path]] = []
    total = 0.0
    for path, seconds in zip(files, durations):
        if not groups or total + seconds > max_seconds + ROUNDING_S:
            groups.append([])
            total = 0.0
        groups[-1].append(path)
        total += seconds
    return groups


def split_folder(
    folder: Path,
    max_files: int = DEFAULT_MAX_FILES,
    *,
    max_seconds: Optional[float] = None,
    prober: Optional[Prober] = None,
) -> List[Path]:
    """Split *folder* into ``<name>_1, <name>_2, ...`` if it is too long.

    With *max_seconds* and *prober* the length decides; *max_files* is only
    the fallback when a clip's length is unknown.

    Returns the list of resulting folders. If no split was needed, returns
    ``[folder]`` unchanged.
    """
    if not folder.is_dir():
        raise NotADirectoryError(f"Not a directory: {folder}")

    mp4s = list_mp4_files(folder)
    groups: List[List[Path]] = []
    if max_seconds is not None and prober is not None:
        durations = [prober(f) for f in mp4s]
        known = [d for d in durations if d is not None]
        if len(known) == len(mp4s):
            groups = group_by_duration(mp4s, known, max_seconds)
    if not groups:
        groups = chunk(mp4s, max_files)
    if len(groups) <= 1:
        return [folder]

    parent = folder.parent
    base_name = folder.name
    new_folders: List[Path] = []

    for index, group in enumerate(groups, start=1):
        new_name = f"{base_name}_{index}"
        new_folder = parent / new_name
        new_folder.mkdir(parents=True, exist_ok=False)
        for source in group:
            shutil.move(str(source), str(new_folder / source.name))
        new_folders.append(new_folder)

    # Remove the original folder if empty (it should be, all MP4s moved out)
    try:
        # Only delete if no files remain. Other content (e.g. logs) stays.
        if not any(folder.iterdir()):
            folder.rmdir()
    except OSError:
        pass

    return new_folders


def organize_root(eingang: Path, max_files: int = DEFAULT_MAX_FILES) -> List[Path]:
    """Iterate over every direct child folder of *eingang* and split as needed.

    Returns the union of all resulting folders (split or untouched), sorted.
    """
    if not eingang.is_dir():
        raise NotADirectoryError(f"Eingang folder does not exist: {eingang}")

    results: List[Path] = []
    for entry in sorted(eingang.iterdir()):
        if not entry.is_dir():
            continue
        results.extend(split_folder(entry, max_files=max_files))
    return sorted(results)


# ---------------------------------------------------------------------------
# CLI entrypoint
# ---------------------------------------------------------------------------

def _main(argv: Iterable[str]) -> int:
    args = list(argv)
    if len(args) < 2 or len(args) > 3:
        print("Usage: python organize_folders.py <eingang-dir> [max_files]")
        return 2

    eingang = Path(args[1])
    max_files = int(args[2]) if len(args) == 3 else DEFAULT_MAX_FILES

    folders = organize_root(eingang, max_files=max_files)
    print(f"Organized {eingang}: {len(folders)} folder(s) ready for next step")
    for folder in folders:
        print(f"  {folder} ({len(list_mp4_files(folder))} mp4)")
    return 0


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv))
