"""SSD->HDD tiering + retention (Dashboard M3 / Block A).

Two operations, built on the verified archiver primitive so we never
delete an SSD file that did not land intact on the HDD:

1. ``stage_to_hdd`` moves one discipline's ``work_*`` (raw input, after
   the merge) or ``output_*`` (finished video, after a confirmed upload)
   into ``staging_root/<prefix-slug>/<role>_<discipline>/``. It reuses
   ``build_archive_plan`` + ``execute_archive(delete_source=True)``, i.e.
   copy -> SHA-256 verify -> only then delete the source. A failed verify
   aborts before any deletion.

2. ``sweep_staging`` is the retention sweeper: it deletes whole staged
   tournament folders once they are older than ``retention_days``. The
   age is taken from the folder's ``archiv_meta.json`` timestamp (written
   by ``execute_archive``), falling back to the directory mtime. The
   *caller* is responsible for only invoking this while the system is
   idle and at most once per day - this function just does the deletion.

Raw camera originals exist only once. ``sweep_staging`` therefore keeps
every folder that still holds originals unless the caller proves, via
``originals_archived``, that they are in the permanent archive.
``files_missing_from_archive`` is the per-file check behind that proof.
"""

from __future__ import annotations

import json
import shutil
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterable, List, Optional

from archive.archiver import ArchiveResult, build_archive_plan, execute_archive
from pipeline.status_file import now_iso

# Roles that may be tiered to the HDD. 'work' holds the raw camera input
# after the eingang->work move; 'output' holds the merged videos.
STAGEABLE_ROLES = ("work", "output")

# Folder prefixes (``<role>_<discipline>``) that hold camera originals.
# Merged videos ('output') can be rebuilt from these, not the other way round.
ORIGINAL_ROLES = ("work", "eingang")

# shutil.copy2 keeps the mtime; allow for coarse filesystem timestamps.
_MTIME_TOLERANCE_S = 2.0

# Called with (tournament_dir, originals_dir); True = safely archived.
OriginalsArchivedFn = Callable[[Path, Path], bool]


def list_payload_files(source_dir: Path) -> List[Path]:
    """All files below *source_dir*, without Synology's ``@eaDir`` metadata."""
    source_dir = Path(source_dir)
    return [
        p for p in sorted(source_dir.rglob("*"))
        if p.is_file() and "@eaDir" not in p.relative_to(source_dir).parts
    ]


def files_missing_from_archive(
    source_dir: Path, archived_dirs: Iterable[Path],
) -> List[Path]:
    """Files in *source_dir* without a counterpart in any of *archived_dirs*.

    A counterpart has the same relative path, size and mtime. The content
    itself was SHA-256-verified when the archive was written; name and size
    alone would not do, because every run renames its clips to
    ``video_001.mp4`` and cameras split recordings at a fixed size.
    """
    source_dir = Path(source_dir)
    dirs = [Path(d) for d in archived_dirs]
    missing: List[Path] = []
    for src in list_payload_files(source_dir):
        want = src.stat()
        rel = src.relative_to(source_dir)
        for d in dirs:
            try:
                have = (d / rel).stat()
            except OSError:
                continue
            if (have.st_size == want.st_size and
                    abs(have.st_mtime - want.st_mtime) <= _MTIME_TOLERANCE_S):
                break
        else:
            missing.append(src)
    return missing


def stage_to_hdd(
    *,
    tournament_name: str,
    discipline: str,
    role: str,
    source_dir: Path,
    staging_root: Path,
    tournament_id: Optional[int] = None,
    delete_source: bool = True,
) -> ArchiveResult:
    """Verified move of *source_dir* into the tournament's staging folder."""
    if role not in STAGEABLE_ROLES:
        raise ValueError(f"role must be one of {STAGEABLE_ROLES}, got {role!r}")
    staging_root = Path(staging_root)
    staging_root.mkdir(parents=True, exist_ok=True)
    plan = build_archive_plan(
        tournament_name=tournament_name,
        archive_root=staging_root,
        sources={discipline: {role: Path(source_dir)}},
        tournament_id=tournament_id,
    )
    if not plan.files:
        # Nothing to move is fine here (unlike for an archive). Leave the
        # folder's meta alone, or its retention clock would start over.
        ts = now_iso()
        return ArchiveResult(
            plan=plan, started_at=ts, finished_at=ts, duration_s=0.0,
            state="done", bytes_copied=0, files_verified=0, files_failed=0,
        )
    return execute_archive(plan, delete_source=delete_source)


# ---------------------------------------------------------------------------
# Retention sweeper
# ---------------------------------------------------------------------------

@dataclass
class SweepResult:
    deleted: List[str] = field(default_factory=list)
    bytes_freed: int = 0
    scanned: int = 0
    # Expired, but kept: they hold originals without a confirmed archive.
    kept: List[str] = field(default_factory=list)


def _dir_size(path: Path) -> int:
    total = 0
    for p in path.rglob("*"):
        try:
            if p.is_file():
                total += p.stat().st_size
        except OSError:
            continue
    return total


def _iso_to_epoch(ts: Optional[str]) -> Optional[float]:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts).timestamp()
    except (TypeError, ValueError):
        return None


def staged_age_epoch(tournament_dir: Path) -> Optional[float]:
    """Best-effort 'when was this staged' epoch for retention decisions.

    Prefers the archiver's meta timestamp (``ssd_freigegeben_am`` is the
    last action, else ``archiviert_am``); falls back to the directory's
    own mtime when no meta is present.
    """
    meta = tournament_dir / "archiv_meta.json"
    if meta.is_file():
        try:
            data = json.loads(meta.read_text(encoding="utf-8"))
            ts = data.get("ssd_freigegeben_am") or data.get("archiviert_am")
            epoch = _iso_to_epoch(ts)
            if epoch is not None:
                return epoch
        except (OSError, ValueError):
            pass
    try:
        return tournament_dir.stat().st_mtime
    except OSError:
        return None


def _has_unarchived_originals(
    tournament_dir: Path, originals_archived: Optional[OriginalsArchivedFn],
) -> bool:
    for sub in sorted(tournament_dir.iterdir()):
        if not sub.is_dir() or sub.name.split("_", 1)[0] not in ORIGINAL_ROLES:
            continue
        if not list_payload_files(sub):
            continue
        if originals_archived is None or not originals_archived(
            tournament_dir, sub,
        ):
            return True
    return False


def sweep_staging(
    staging_root: Path,
    *,
    retention_days: float,
    now: Optional[float] = None,
    originals_archived: Optional[OriginalsArchivedFn] = None,
) -> SweepResult:
    """Delete staged tournament folders older than *retention_days*.

    A folder with originals is kept whole (and reported in ``kept``) unless
    *originals_archived* confirms each of its originals directories. Without
    that callback nothing counts as confirmed.
    """
    staging_root = Path(staging_root)
    result = SweepResult()
    if not staging_root.is_dir():
        return result

    now = time.time() if now is None else now
    cutoff = now - retention_days * 86400.0

    for entry in sorted(staging_root.iterdir()):
        if not entry.is_dir():
            continue
        result.scanned += 1
        age_epoch = staged_age_epoch(entry)
        if age_epoch is None or age_epoch >= cutoff:
            continue
        try:
            keep = _has_unarchived_originals(entry, originals_archived)
        except OSError:
            keep = True                 # cannot tell -> never delete
        if keep:
            result.kept.append(str(entry))
            continue
        freed = _dir_size(entry)
        try:
            shutil.rmtree(entry)
        except OSError:
            continue
        result.deleted.append(str(entry))
        result.bytes_freed += freed
    return result
