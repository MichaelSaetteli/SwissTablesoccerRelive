"""Durable record of what was copied from which card.

One job = one card's set of files, stored next to the data on the SSD::

    <storage>/cards/ET01_vol-1A2B-3C4D_1/job.json
    <storage>/cards/ET01_vol-1A2B-3C4D_1/files/DCIM/100PANA/0001.MP4

``upload_client.StateStore`` keeps all cards in one JSON file and starts
empty when that file is damaged. After a power cut that would forget every
card at once, so the box keeps one small file per job; a damaged one never
affects the others. The record outlives the video files: it is what
prevents a card from being copied twice.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Set, Tuple

from upload_box.contents import SourceFile
from upload_box.labels import CardAssignment

logger = logging.getLogger("upload_box.jobs")

JOB_COPYING = "copying"        # incomplete; resumed when the card is back
JOB_VERIFIED = "verified"      # complete on the SSD, card may be reused
JOB_SUPERSEDED = "superseded"  # card content changed before it was complete

PARTIAL_SUFFIX = ".partial"


@dataclass
class JobFile:
    rel: str
    size: int
    mtime_ns: int
    old: bool = False
    done: bool = False

    @property
    def identity(self) -> Tuple[str, int, int]:
        return (self.rel, self.size, self.mtime_ns)


@dataclass
class IngestJob:
    id: str
    card_uuid: str
    label: Optional[str]
    discipline: Optional[str]    # None: unknown card name, needs assignment
    table: Optional[str]
    files: List[JobFile] = field(default_factory=list)
    state: str = JOB_COPYING
    created_at: float = 0.0
    verified_at: Optional[float] = None
    uploaded_at: Optional[float] = None  # accepted and released on the NAS
    files_removed: bool = False          # videos deleted here to make room
    by_hand: bool = False                # table chosen on the page, not by name

    @property
    def upload_files(self) -> List[JobFile]:
        """What belongs on the NAS: everything but old recordings."""
        return [f for f in self.files if not f.old]

    @property
    def needs_assignment(self) -> bool:
        return self.table is None

    @property
    def total_bytes(self) -> int:
        return sum(f.size for f in self.files)

    @property
    def done_bytes(self) -> int:
        return sum(f.size for f in self.files if f.done)

    @property
    def done_files(self) -> int:
        return sum(1 for f in self.files if f.done)

    @property
    def old_files(self) -> int:
        return sum(1 for f in self.files if f.old)

    @property
    def assignment(self) -> Optional[CardAssignment]:
        if self.discipline is None or self.table is None:
            return None
        return CardAssignment(self.discipline, self.table)

    def assign(self, assignment: Optional[CardAssignment]) -> None:
        self.discipline = assignment.discipline if assignment else None
        self.table = assignment.table if assignment else None

    @classmethod
    def from_dict(cls, raw: dict) -> "IngestJob":
        # After going back to an older version there may be fields it does not
        # know. That must not make it forget the card.
        known = {f.name for f in fields(cls)}
        data = {k: v for k, v in raw.items() if k in known}
        data["files"] = [JobFile(**f) for f in data["files"]]
        return cls(**data)


def fsync_dir(path: Path) -> None:
    """Make a rename survive a power cut (POSIX only, no-op on Windows)."""
    if os.name != "posix":
        return
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_json_atomic(path: Path, document: dict) -> None:
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        json.dump(document, fh, indent=1)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    fsync_dir(path.parent)


def _safe_name(text: str) -> str:
    return "".join(c if c.isalnum() or c in "-" else "-" for c in text)[:40]


class JobStore:
    """All jobs on the SSD. Thread-safe; every change is on disk on return."""

    def __init__(self, storage_root: Path) -> None:
        self.cards_dir = Path(storage_root) / "cards"
        self._jobs: Dict[str, IngestJob] = {}
        self._lock = threading.RLock()

    def load(self) -> None:
        """(Re)read everything, e.g. after the SSD was plugged in again."""
        jobs: Dict[str, IngestJob] = {}
        # No parents=True anywhere here: if the SSD is gone this has to fail,
        # not quietly create the folders on the system card.
        self.cards_dir.mkdir(exist_ok=True)
        for path in sorted(self.cards_dir.glob("*/job.json")):
            try:
                job = IngestJob.from_dict(
                    json.loads(path.read_text(encoding="utf-8")))
            except (ValueError, KeyError, TypeError, AttributeError) as exc:
                # The videos stay on the SSD. The card is simply read again.
                logger.error("Damaged job record %s: %s", path, exc)
                continue
            jobs[job.id] = job
        with self._lock:
            self._jobs = jobs

    def all(self) -> List[IngestJob]:
        with self._lock:
            return sorted(self._jobs.values(), key=lambda j: j.id)

    def has_folder(self, job: IngestJob) -> bool:
        """False once the SSD (and with it the job's folder) is gone."""
        return (self.cards_dir / job.id).is_dir()

    def files_dir(self, job: IngestJob) -> Path:
        return self.cards_dir / job.id / "files"

    def path_of(self, job: IngestJob, file: JobFile) -> Path:
        return self.files_dir(job) / file.rel

    def save(self, job: IngestJob) -> None:
        with self._lock:
            write_json_atomic(
                self.cards_dir / job.id / "job.json", asdict(job))
            self._jobs[job.id] = job

    def mark_done(self, job: IngestJob, file: JobFile) -> None:
        with self._lock:
            file.done = True
            self.save(job)

    def mark_verified(self, job: IngestJob) -> None:
        with self._lock:
            job.state = JOB_VERIFIED
            job.verified_at = time.time()
            self.save(job)

    def assign_by_hand(self, job: IngestJob, assignment: CardAssignment) -> None:
        with self._lock:
            job.assign(assignment)
            job.by_hand = True
            self.save(job)

    def mark_uploaded(self, job: IngestJob) -> None:
        with self._lock:
            job.uploaded_at = time.time()
            self.save(job)

    def make_room(self, enough: Callable[[], bool]) -> None:
        """Delete videos that are safely on the NAS, oldest first.

        They stay as a second copy for as long as there is space. Old
        recordings were never uploaded, so they are never deleted.
        """
        with self._lock:
            done = sorted(
                (j for j in self._jobs.values()
                 if j.uploaded_at is not None and not j.files_removed),
                key=lambda j: j.uploaded_at or 0.0)
            for job in done:
                if enough():
                    return
                logger.info("Making room: removing uploaded videos of %s", job.id)
                for file in job.upload_files:
                    self.path_of(job, file).unlink(missing_ok=True)
                job.files_removed = True
                self.save(job)

    def open_job(
        self,
        card_uuid: str,
        label: Optional[str],
        assignment: Optional[CardAssignment],
        files: Sequence[SourceFile],
    ) -> Optional[IngestJob]:
        """Return the job that still has to run for this card, or ``None``.

        * everything already copied -> ``None``
        * interrupted before -> the same job, finished files kept
        * new recordings on a known card -> a new job with only those files
        """
        with self._lock:
            mine = [j for j in self._jobs.values() if j.card_uuid == card_uuid]
            known: Set[Tuple[str, int, int]] = {
                f.identity
                for j in mine if j.state == JOB_VERIFIED for f in j.files
            }
            pending = [f for f in files if f.identity not in known]
            if not pending:
                self._adopt_name(mine, label, assignment)
                for job in mine:
                    # Its missing videos were deleted from the card.
                    if job.state == JOB_COPYING:
                        self._supersede(job)
                return None

            for job in mine:
                if job.state != JOB_COPYING:
                    continue
                if self._continues(job, pending):
                    done = {f.identity for f in job.files if f.done}
                    job.files = _job_files(pending, done)
                    job.label = label
                    if not job.by_hand:
                        job.assign(assignment)
                    self.save(job)
                    return job
                self._supersede(job)

            return self._create(card_uuid, label, assignment, pending)

    def _supersede(self, job: IngestJob) -> None:
        logger.warning(
            "Card %s changed before job %s was complete; the files copied so "
            "far stay on the SSD", job.label, job.id)
        job.state = JOB_SUPERSEDED
        self.save(job)

    @staticmethod
    def _continues(job: IngestJob, pending: Sequence[SourceFile]) -> bool:
        """True if every finished file of *job* is still on the card."""
        on_card = {f.identity for f in pending}
        return all(f.identity in on_card for f in job.files if f.done)

    def _adopt_name(
        self,
        jobs: Sequence[IngestJob],
        label: Optional[str],
        assignment: Optional[CardAssignment],
    ) -> None:
        """A card with an unknown name was renamed: assign its copied jobs."""
        if assignment is None:
            return
        for job in jobs:
            if job.state == JOB_VERIFIED and job.needs_assignment:
                job.label = label
                job.assign(assignment)
                self.save(job)

    def _create(
        self,
        card_uuid: str,
        label: Optional[str],
        assignment: Optional[CardAssignment],
        files: Sequence[SourceFile],
    ) -> IngestJob:
        stem = f"{_safe_name(label or 'ohne-Namen')}_{_safe_name(card_uuid)}"
        number = 1
        while True:
            job_id = f"{stem}_{number}"
            try:
                (self.cards_dir / job_id).mkdir()
                break
            except FileExistsError:
                number += 1
        fsync_dir(self.cards_dir)
        job = IngestJob(
            id=job_id, card_uuid=card_uuid, label=label,
            discipline=None, table=None,
            files=_job_files(files, set()), created_at=time.time(),
        )
        job.assign(assignment)
        self.save(job)
        return job


def _job_files(
    files: Sequence[SourceFile], done: Set[Tuple[str, int, int]],
) -> List[JobFile]:
    return [
        JobFile(f.rel, f.size, f.mtime_ns, old=f.old, done=f.identity in done)
        for f in files
    ]
