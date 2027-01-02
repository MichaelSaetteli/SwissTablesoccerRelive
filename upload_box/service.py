"""The box's ingest loop: look at what is there, do what is missing.

``tick()`` never relies on having seen an event. Each time it compares the
present state (SSD there? which cards are in?) with the durable job records
and starts whatever is still open. That is what makes any order of power,
cards and network work, and why a restart needs no special recovery path.

Reading runs in a small thread pool, ``tick()`` in the caller's thread.
``snapshot()`` may be called from anywhere (status page, package 3).
"""

from __future__ import annotations

import logging
import os
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Set

from upload_box.config import BoxConfig
from upload_box.contents import list_videos
from upload_box.copier import (
    CopyStopped,
    SourceError,
    StorageError,
    copy_job,
    verify_job,
)
from upload_box.devices import CardDevice, find_cards, read_block_devices
from upload_box.jobs import JOB_COPYING, JOB_SUPERSEDED, IngestJob, JobStore
from upload_box.labels import parse_card_label
from upload_box.mounting import CardMounter
from upload_client.card_identity import card_uuid_from
from upload_client.mount_watcher import MountWatcher

logger = logging.getLogger("upload_box.service")

# What the operator sees per card.
PHASE_WAITING = "waiting"          # in the queue
PHASE_COPYING = "copying"
PHASE_SAFE = "safe"                # verified on the SSD: card may be removed
PHASE_EMPTY = "empty"              # no videos: card may be removed
PHASE_ERROR = "error"              # needs a hand (message says which)
PHASE_INTERRUPTED = "interrupted"  # pulled too early: plug in again

_RETRY_SECONDS = (5.0, 15.0, 60.0)
_ERROR_AFTER_ATTEMPTS = 3
_STORAGE_RETRY_SECONDS = 10.0


@dataclass(frozen=True)
class CardView:
    """One card for the status page. ``present`` = in a slot right now."""

    card_uuid: str
    label: Optional[str]
    discipline: Optional[str]
    table: Optional[str]
    present: bool
    phase: str
    message: str
    done_files: int = 0
    total_files: int = 0
    done_bytes: int = 0
    total_bytes: int = 0
    old_files: int = 0          # copied, but from an older recording session
    by_hand: bool = False       # table chosen on the page, not by the name

    @property
    def safe_to_remove(self) -> bool:
        return self.phase in (PHASE_SAFE, PHASE_EMPTY)

    @property
    def needs_assignment(self) -> bool:
        return self.table is None


@dataclass(frozen=True)
class Snapshot:
    started: bool               # False until the first look at the hardware
    storage_ok: bool
    storage_message: str
    free_bytes: int
    cards: List[CardView]


@dataclass
class _Slot:
    """Runtime state of one inserted card."""

    card: CardDevice
    card_uuid: str
    phase: str = PHASE_WAITING
    message: str = "Wartet"
    job: Optional[IngestJob] = None
    copied: int = 0              # bytes of the job, including the open file
    attempts: int = 0
    not_before: float = 0.0      # monotonic time of the next attempt
    cancel: threading.Event = field(default_factory=threading.Event)


class IngestService:
    def __init__(
        self,
        config: BoxConfig,
        *,
        list_cards: Optional[Callable[[], Sequence[CardDevice]]] = None,
        mounter: Optional[CardMounter] = None,
        is_mount: Callable[[Path], bool] = os.path.ismount,
        prepare_storage: Callable[[], None] = lambda: None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.config = config
        self.store = JobStore(config.storage_root)
        self._list_cards = list_cards or (
            lambda: find_cards(read_block_devices()))
        self._mounter = mounter or CardMounter(config.mount_base)
        self._is_mount = is_mount
        self._prepare_storage = prepare_storage
        self._clock = clock
        self._lock = threading.RLock()
        self._slots: Dict[str, _Slot] = {}
        # Cards a worker is dealing with. Kept apart from the slots: a pulled
        # card loses its slot at once, its worker needs a moment to notice.
        self._active: Set[str] = set()
        self._current: Dict[str, CardDevice] = {}
        self._devices_ok = True
        self._watcher = MountWatcher(lambda: [Path(k) for k in self._current])
        self._pool = ThreadPoolExecutor(
            max_workers=config.max_parallel_cards, thread_name_prefix="ingest")
        self._stopping = threading.Event()
        self._storage_ok = False
        self._storage_message = "SSD noch nicht geprüft"
        self._storage_checked = False

    # -- main loop ---------------------------------------------------------

    def run(self) -> None:
        """Block until ``stop()`` is called."""
        self._mounter.release_all()
        while not self._stopping.is_set():
            try:
                self.tick()
            except Exception:  # noqa: BLE001 - the box must never give up
                logger.exception("Unexpected error, trying again")
            self._stopping.wait(self.config.poll_seconds)

    def stop(self) -> None:
        """Stop reading and wait for the threads. Open jobs resume later."""
        self._stopping.set()
        self._pool.shutdown(wait=True)

    def tick(self) -> None:
        self._check_storage()
        self._update_slots()
        if self._storage_ok:
            self._start_due_cards()

    # -- storage -----------------------------------------------------------

    def _check_storage(self) -> None:
        root = self.config.storage_root
        self._prepare_storage()
        problem = None
        if self.config.require_storage_mount and not self._is_mount(root):
            problem = "SSD nicht gefunden"
        elif not root.is_dir():
            problem = f"Ordner {root} fehlt"
        elif not self._storage_ok:
            try:
                self.store.load()
            except OSError as exc:
                problem = f"SSD nicht lesbar: {exc}"
        if problem is None and not self._storage_ok:
            logger.info("Storage ready: %s", root)
            self._recheck_all_cards()
        elif problem is not None and problem != self._storage_message:
            logger.error("Storage: %s", problem)
        self._storage_checked = True
        self._storage_ok = problem is None
        self._storage_message = problem or "SSD bereit"

    def _recheck_all_cards(self) -> None:
        """It may be another SSD: what was safe before has to be proven again."""
        with self._lock:
            for slot in self._slots.values():
                if slot.card_uuid not in self._active:
                    slot.phase, slot.message = PHASE_WAITING, "Wartet"
                    slot.job, slot.not_before = None, 0.0

    def _free_bytes(self) -> int:
        try:
            return shutil.disk_usage(self.config.storage_root).free
        except OSError:
            return 0

    def _check_space(self, slot: _Slot, job: IngestJob) -> None:
        """Raise unless this job fits next to all the running ones."""
        with self._lock:
            others = sum(
                s.job.total_bytes - s.copied for s in self._slots.values()
                if s is not slot and s.phase == PHASE_COPYING and s.job
            )
        reserve = int(self.config.min_free_gb * 1e9)
        needed = job.total_bytes - job.done_bytes

        def enough() -> bool:
            return self._free_bytes() >= needed + others + reserve

        if not enough():
            try:
                self.store.make_room(enough)
            except OSError as exc:
                raise StorageError(f"SSD nicht beschreibbar: {exc}") from exc
        if not enough():
            raise StorageError("Zu wenig Platz auf der SSD, wartet auf den Upload")

    # -- cards -------------------------------------------------------------

    def _update_slots(self) -> None:
        try:
            cards = list(self._list_cards())
        except OSError as exc:
            # "Could not look" is not "all cards were pulled".
            if self._devices_ok:
                logger.warning("%s", exc)
            self._devices_ok = False
            return
        self._devices_ok = True
        self._current = {card.key: card for card in cards}
        change = self._watcher.poll()

        gone = {str(p) for p in change.removed}
        with self._lock:
            by_path = {card.path: key for key, card in self._current.items()}
            for key, slot in self._slots.items():
                # Another card is already in this slot: no need to wait for
                # the watcher to confirm the removal.
                if by_path.get(slot.card.path, key) != key:
                    gone.add(key)
            for key in gone:
                slot = self._slots.pop(key, None)
                if slot is not None:
                    logger.info("%s removed (%s)", slot.card.label, slot.phase)
                    slot.cancel.set()
            for key, card in self._current.items():
                if key in self._slots:
                    self._slots[key].card = card  # fresh mount point
                    continue
                logger.info("%s found at %s", card.label, card.path)
                self._slots[key] = _Slot(card=card, card_uuid=card_uuid_from(
                    serial=card.volume_id, label=card.label, root=Path(key)))

    def _start_due_cards(self) -> None:
        now = self._clock()
        with self._lock:
            ordered = sorted(
                self._slots.values(), key=lambda s: s.card.label or "~")
            for slot in ordered:
                if slot.phase in (PHASE_SAFE, PHASE_EMPTY):
                    continue
                if now < slot.not_before or slot.card_uuid in self._active:
                    continue
                self._active.add(slot.card_uuid)
                self._pool.submit(self._ingest, slot)

    def _ingest(self, slot: _Slot) -> None:
        """Worker: one attempt to bring one card safely onto the SSD."""
        done_before = slot.job.done_files if slot.job else 0
        try:
            self._ingest_once(slot)
        except CopyStopped:
            self._set(slot, PHASE_WAITING, "Unterbrochen, geht weiter")
        except StorageError as exc:
            logger.error("%s: %s", slot.card.label, exc)
            slot.not_before = self._clock() + _STORAGE_RETRY_SECONDS
            self._set(slot, PHASE_WAITING, str(exc))
        except Exception as exc:  # noqa: BLE001 - a Future would hide it
            if not isinstance(exc, OSError):
                logger.exception("%s: unexpected error", slot.card.label)
            progressed = bool(slot.job and slot.job.done_files > done_before)
            slot.attempts = 1 if progressed else slot.attempts + 1
            delay = _RETRY_SECONDS[
                min(slot.attempts, len(_RETRY_SECONDS)) - 1]
            slot.not_before = self._clock() + delay
            logger.warning(
                "%s: attempt %d failed: %s",
                slot.card.label, slot.attempts, exc)
            if slot.attempts >= _ERROR_AFTER_ATTEMPTS:
                self._set(slot, PHASE_ERROR,
                          f"Karte nicht lesbar, neu einstecken. {exc}")
            else:
                self._set(slot, PHASE_WAITING, "Lesefehler, neuer Versuch")
        finally:
            with self._lock:
                self._active.discard(slot.card_uuid)

    def _ingest_once(self, slot: _Slot) -> None:
        def should_stop() -> bool:
            return self._stopping.is_set() or slot.cancel.is_set()

        if should_stop():
            raise CopyStopped()
        root = self._mounter.mount(slot.card)
        try:
            files = self._list_card(root)
            if not files:
                self._set(slot, PHASE_EMPTY, "Keine Videos auf der Karte")
                return
            try:
                job = self.store.open_job(
                    slot.card_uuid, slot.card.label,
                    parse_card_label(slot.card.label), files)
            except OSError as exc:
                raise StorageError(f"SSD nicht beschreibbar: {exc}") from exc
            if job is None:
                self._set(slot, PHASE_SAFE, "Schon eingelesen, darf raus")
                return
            with self._lock:
                slot.job = job
                slot.copied = job.done_bytes
            self._check_space(slot, job)
            self._set(slot, PHASE_COPYING, "Wird kopiert, nicht entfernen")

            def on_bytes(count: int) -> None:
                slot.copied += count

            copy_job(self.store, job, root,
                     on_bytes=on_bytes, should_stop=should_stop)
            # Count again on the card itself: only what is still listed there
            # and complete on the SSD makes the card safe to remove.
            if {f.identity for f in self._list_card(root)} != {
                f.identity for f in files
            }:
                raise SourceError("Inhalt der Karte hat sich geändert")
            verify_job(self.store, job)
            try:
                self.store.mark_verified(job)
            except OSError as exc:
                raise StorageError(f"SSD nicht beschreibbar: {exc}") from exc
            self._set(slot, PHASE_SAFE, "Fertig kopiert, darf raus")
        finally:
            # Always unmount: a finished card is idle, and after a read error
            # the next attempt starts with a fresh mount.
            self._mounter.release(root)

    def _list_card(self, root: Path) -> list:
        """List the videos, but never mistake a lost mount for an empty card."""
        try:
            files = list_videos(root)
        except OSError as exc:
            raise SourceError(f"Karte nicht lesbar: {exc}") from exc
        if not self._is_mount(root):
            raise SourceError("Karte ist nicht mehr da")
        return files

    def _set(self, slot: _Slot, phase: str, message: str) -> None:
        with self._lock:
            slot.phase, slot.message = phase, message
        logger.info("%s: %s (%s)", slot.card.label or "?", phase, message)

    # -- read model --------------------------------------------------------

    @property
    def storage_ok(self) -> bool:
        return self._storage_ok

    def snapshot(self) -> Snapshot:
        with self._lock:
            slots = list(self._slots.values())
        jobs = [j for j in self.store.all() if j.state != JOB_SUPERSEDED]
        latest = {j.card_uuid: j for j in sorted(
            jobs, key=lambda j: (j.state == JOB_COPYING, j.created_at))}

        views = {
            s.card_uuid: self._view_slot(s, latest.get(s.card_uuid))
            for s in slots
        }
        for uuid, job in latest.items():
            if uuid not in views:
                views[uuid] = _view_absent(job)
        return Snapshot(
            started=self._storage_checked,
            storage_ok=self._storage_ok,
            storage_message=self._storage_message,
            free_bytes=self._free_bytes() if self._storage_ok else 0,
            cards=sorted(
                views.values(), key=lambda v: (v.label or "~", v.card_uuid)),
        )

    @staticmethod
    def _view_slot(slot: _Slot, job: Optional[IngestJob]) -> CardView:
        job = slot.job or job
        by_hand = job is not None and job.by_hand
        target = job.assignment if job is not None and by_hand \
            else parse_card_label(slot.card.label)
        finished = slot.phase == PHASE_SAFE
        return CardView(
            card_uuid=slot.card_uuid, label=slot.card.label,
            discipline=target.discipline if target else None,
            table=target.table if target else None,
            present=True, phase=slot.phase, message=slot.message,
            done_files=job.done_files if job else 0,
            total_files=len(job.files) if job else 0,
            done_bytes=(
                0 if job is None else job.done_bytes
                if finished or slot.job is None
                else min(slot.copied, job.total_bytes)),
            total_bytes=job.total_bytes if job else 0,
            old_files=job.old_files if job else 0,
            by_hand=by_hand,
        )


def _view_absent(job: IngestJob) -> CardView:
    interrupted = job.state == JOB_COPYING
    return CardView(
        card_uuid=job.card_uuid, label=job.label, discipline=job.discipline,
        table=job.table, present=False,
        phase=PHASE_INTERRUPTED if interrupted else PHASE_SAFE,
        message=(
            "Zu früh entfernt, bitte wieder einstecken" if interrupted
            else "Fertig kopiert"),
        done_files=job.done_files, total_files=len(job.files),
        done_bytes=job.done_bytes, total_bytes=job.total_bytes,
        old_files=job.old_files, by_hand=job.by_hand,
    )
