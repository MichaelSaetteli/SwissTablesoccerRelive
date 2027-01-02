"""Queue: bring every verified card to the NAS, one after the other.

Runs in its own thread next to the ingest. The queue is not stored anywhere:
it is simply every job that is verified but not uploaded yet, so nothing can
get out of step after a restart.

The transfer itself is ``upload_client.UploadEngine``. Around it, this module
first asks the NAS what it already has. The NAS knows best: after a power cut
the local record may be one step behind.

One card at a time: a home connection is full with one stream, and this way
the first tables are finished early instead of all of them late.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Sequence

from upload_box.config import BoxConfig, Credentials
from upload_box.copier import StorageError
from upload_box.jobs import (
    JOB_SUPERSEDED,
    JOB_VERIFIED,
    IngestJob,
    JobStore,
)
from upload_box.labels import CardAssignment
from upload_box.nas_client import NasClient, NasLink, UploadPaused
from upload_box.route import Route
from upload_client.api_client import ApiClient, ApiError, AuthError, ManifestRejected
from upload_client.manifest import CardManifest, build_manifest
from upload_client.marker import CardMarker
from upload_client.state_store import StateStore
from upload_client.upload_engine import (
    CLIENT_FAILED,
    CardProgress,
    UploadEngine,
    UploadInterrupted,
)

logger = logging.getLogger("upload_box.uploader")

UPLOAD_QUEUED = "queued"
UPLOAD_RUNNING = "uploading"
UPLOAD_HELD = "held"      # waits for something or somebody, see the message
UPLOAD_DONE = "done"      # handed over to the pipeline on the NAS

_IDLE_SECONDS = 2.0
_OFFLINE_SECONDS = 15.0
_HELD_SECONDS = 60.0
_REJECTED_SECONDS = 600.0
# After this many failures in a row a card lets the others go first. It may
# be the card and not the NAS.
_PATIENCE = 3

# Server states in which a card occupies its table.
_OCCUPYING = ("uploading", "verified", "released")


class _Held(Exception):
    """This card cannot go now; try again after *seconds*."""

    def __init__(
        self, message: str, seconds: float = _HELD_SECONDS,
        *, needs_help: bool = True, table_taken: bool = False,
    ) -> None:
        super().__init__(message)
        self.seconds = seconds
        self.needs_help = needs_help
        self.table_taken = table_taken


@dataclass(frozen=True)
class UploadView:
    state: str
    message: str
    sent_bytes: int
    total_bytes: int
    # Held until somebody does something. False if time alone solves it.
    needs_help: bool = False


def upload_uuid(job: IngestJob) -> str:
    """The id the NAS knows this upload by.

    Bound to the content, not only to the card. A bare card or job id could
    come back with other videos (new SSD, same card) and the NAS would answer
    "already have that" for recordings it has never seen.
    """
    content = json.dumps([
        job.discipline, job.table,
        [[f.rel, f.size, f.mtime_ns] for f in job.upload_files],
    ])
    return f"{job.id}-{hashlib.sha256(content.encode()).hexdigest()[:12]}"


class Uploader:
    def __init__(
        self,
        config: BoxConfig,
        store: JobStore,
        *,
        credentials: Credentials,
        storage_ok: Callable[[], bool],
        connect: Optional[Callable[..., ApiClient]] = None,
        route: Optional[Route] = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._config = config
        self._store = store
        self._credentials = credentials
        self._storage_ok = storage_ok
        self._connect = connect or NasClient
        self._route = route or Route(config.server_url)
        self._url = config.server_url            # in use for the current card
        self._clock = clock
        self._stopping = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._current: Optional[str] = None      # job id
        self._sent = 0
        self._held: Dict[str, _Held] = {}        # job id -> why
        self._not_before: Dict[str, float] = {}  # job id -> monotonic time
        self._failures: Dict[str, int] = {}      # job id -> in a row
        self._offline_until = 0.0
        self.link = NasLink()

    # -- thread ------------------------------------------------------------

    def start(self) -> None:
        self._thread = threading.Thread(
            target=self._run, name="uploader", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stopping.set()
        if self._thread is not None:
            self._thread.join(timeout=30)

    def _run(self) -> None:
        while not self._stopping.is_set():
            try:
                worked = self.step()
            except Exception:  # noqa: BLE001 - the box must never give up
                logger.exception("Unexpected error, trying again")
                worked = False
            if not worked:
                self._stopping.wait(_IDLE_SECONDS)

    # -- queue -------------------------------------------------------------

    def queue(self) -> List[IngestJob]:
        """Everything that still has to go, oldest first."""
        return sorted(
            (j for j in self._store.all()
             if j.state == JOB_VERIFIED and j.uploaded_at is None
             and not j.needs_assignment and j.upload_files),
            key=lambda j: j.verified_at or 0.0)

    def step(self) -> bool:
        """Handle the next card that is due. False if there was none."""
        now = self._clock()
        if not self._storage_ok() or now < self._offline_until:
            return False
        for job in self.queue():
            if now >= self._not_before.get(job.id, 0.0):
                self._attempt(job)
                return True
        return False

    def _attempt(self, job: IngestJob) -> None:
        with self._lock:
            self._current, self._sent = job.id, 0
        try:
            self._process(job)
            self._held.pop(job.id, None)
            self._failures.pop(job.id, None)
            logger.info("%s: handed over to the NAS", job.id)
        except UploadPaused:
            pass
        except _Held as exc:
            self._hold(job, exc)
        except StorageError as exc:
            self._hold(job, _Held(str(exc)))
        except AuthError as exc:
            self._offline(job, f"Anmeldung an der NAS abgelehnt: {exc}")
        except ApiError as exc:
            if exc.status_code is not None and 400 <= exc.status_code < 500 \
                    and exc.status_code != 401:
                self._hold(job, _Held(
                    f"Von der NAS abgelehnt: {exc}", _REJECTED_SECONDS))
            else:
                self._offline(job, f"NAS meldet einen Fehler: {exc}")
        except OSError as exc:
            logger.info("NAS unreachable: %s", exc)
            self._route.failed(self._url)
            self._offline(job, "NAS nicht erreichbar", unreachable=True)
        except Exception as exc:  # noqa: BLE001 - must not stop the others
            logger.exception("%s: unexpected error", job.id)
            self._hold(job, _Held(
                f"Unerwarteter Fehler: {type(exc).__name__}",
                _REJECTED_SECONDS))
        finally:
            with self._lock:
                self._current = None

    def _hold(self, job: IngestJob, why: _Held) -> None:
        if str(self._held.get(job.id)) != str(why):
            logger.warning("%s held: %s", job.id, why)
        self._held[job.id] = why
        self._not_before[job.id] = self._clock() + why.seconds

    def _offline(
        self, job: IngestJob, message: str, *, unreachable: bool = False,
    ) -> None:
        failures = self._failures.get(job.id, 0) + 1
        self._failures[job.id] = failures
        if failures >= _PATIENCE:
            self._not_before[job.id] = self._clock() + _HELD_SECONDS
        self.link.set(False, message, unreachable=unreachable)
        self._offline_until = self._clock() + _OFFLINE_SECONDS

    # -- one card ----------------------------------------------------------

    def _process(self, job: IngestJob) -> None:
        """Bring *job* from wherever it is to "released" on the NAS."""
        self._url = self._route.pick()
        api = self._connect(
            self._url,
            on_bytes=self._count, should_stop=self._stopping.is_set)
        api.login(self._credentials.username, self._credentials.password)
        self.link.set(True, "Verbunden")

        records = StateStore(self._config.storage_root / "uploads.json")
        engine = UploadEngine(api, records)
        uuid = upload_uuid(job)
        rows = api.status(discipline=job.discipline)
        row = self._find_row(rows, uuid, engine.load(uuid))
        if row is None:
            records.remove(uuid)  # the NAS does not know it (any more)
            tournament = self._tournament(api, job)
            self._check_table_is_free(job, uuid, rows, tournament["id"])
        else:
            tournament = {"id": row["tournament_id"], "name": ""}
        state = row["state"] if row else None

        if state == "cancelled":
            raise _Held("Auf der NAS abgebrochen", _REJECTED_SECONDS)
        if state == "failed":
            row = self._recheck(api, row)
            state = row["state"] if row else state
        if state not in ("verified", "released"):
            row = self._send(engine, records, job, uuid, tournament, state)
        if row["state"] != "released":
            self._release(api, row)
        self._store.mark_uploaded(job)
        records.remove(uuid)

    @staticmethod
    def _find_row(
        rows: List[dict], uuid: str, progress: Optional[CardProgress],
    ) -> Optional[dict]:
        # The engine may have registered the card under a uuid of its own. The
        # row number alone proves nothing: after a restored database it can
        # belong to another card.
        known = {uuid, progress.server_card_uuid if progress else uuid}
        for row in rows:
            if row["card_uuid"] in known:
                return row
        return None

    @staticmethod
    def _tournament(api: ApiClient, job: IngestJob) -> Dict[str, Any]:
        active = api.active_tournament().get("disciplines", {})
        tournament = active.get(job.discipline)
        if not tournament:
            raise _Held(f"Kein aktives {job.discipline}-Turnier in Relive")
        return tournament

    @staticmethod
    def _check_table_is_free(
        job: IngestJob, uuid: str, rows: List[dict], tournament_id: int,
    ) -> None:
        """A second card for a table would overwrite the first one's video."""
        for row in rows:
            if (row["tournament_id"] == tournament_id
                    and row["table_name"] == job.table
                    and row["card_uuid"] != uuid
                    and row["state"] in _OCCUPYING):
                raise _Held(
                    f"Für {job.discipline}, Tisch {int(job.table[2:])} ist "
                    f"schon eine andere Karte auf der NAS", table_taken=True)

    def _manifest(self, job: IngestJob) -> CardManifest:
        """What to send: the job's files without old recordings."""
        folders = {
            f.rel.split("/")[1] for f in job.upload_files
            if f.rel.upper().startswith("DCIM/")
        }
        only = folders if any(f.old for f in job.files) else None
        try:
            manifest = build_manifest(
                self._store.files_dir(job), selected_subdirs=only)
        except OSError as exc:
            raise StorageError(f"SSD nicht lesbar: {exc}") from exc
        wanted = job.upload_files
        if (manifest.total_files != len(wanted)
                or manifest.total_bytes != sum(f.size for f in wanted)):
            raise StorageError("Videos auf der SSD sind nicht vollständig")
        return manifest

    def _send(
        self, engine: UploadEngine, records: StateStore, job: IngestJob,
        uuid: str, tournament: Dict[str, Any], server_state: Optional[str],
    ) -> dict:
        manifest = self._manifest(job)
        marker = CardMarker(
            card_uuid=uuid, tournament_id=int(tournament["id"]),
            tournament_name=str(tournament.get("name", "")),
            discipline=job.discipline or "", table=job.table or "")
        progress = engine.load(uuid)
        if progress is not None:
            if server_state == "failed":
                # Checked again and still wrong: the engine sends everything.
                progress.state = CLIENT_FAILED
                records.put(uuid, progress.to_dict())
            else:
                done = set(progress.sent)
                self._count(sum(
                    f.size for f in manifest.files if f.relative_name in done))
        try:
            progress = engine.upload(marker, manifest)
        except UploadInterrupted as exc:
            if isinstance(exc.cause, (FileNotFoundError, PermissionError)):
                raise StorageError(f"SSD nicht lesbar: {exc.cause}") from exc
            raise exc.cause
        if progress.state == CLIENT_FAILED:
            raise _Held(
                f"Prüfung auf der NAS fehlgeschlagen: {progress.error}",
                _REJECTED_SECONDS)
        return {"id": progress.server_card_id, "state": progress.state}

    @staticmethod
    def _recheck(api: ApiClient, row: dict) -> Optional[dict]:
        """Let the NAS count again before sending 25 GB a second time.

        A card also ends up "failed" when only its hand-over was refused; its
        files are all there then. ``None`` means they really are not.
        """
        api.reopen(row["id"])
        try:
            return api.finish_upload(row["id"])
        except ManifestRejected:
            return None

    def _release(self, api: ApiClient, row: dict) -> None:
        # Not engine.release(): it reports success even if the NAS refused.
        (result,) = api.release([row["id"]])
        if result["state"] == "released":
            return
        self._recheck(api, result)
        raise _Held(
            "Die NAS verarbeitet diesen Tisch noch: "
            f"{result.get('error_message') or 'Übergabe abgelehnt'}",
            needs_help=False)

    def _count(self, sent: int) -> None:
        self._sent += sent

    # -- table chosen by hand ------------------------------------------------

    def can_assign(self, job: IngestJob) -> bool:
        """True if somebody at the box can solve this by naming the table."""
        if (job.state == JOB_SUPERSEDED or job.uploaded_at is not None
                or not job.upload_files):
            return False
        if job.needs_assignment:
            return True
        held = self._held.get(job.id)
        # New recordings on a card that was uploaded before collide with the
        # card itself. Its table is right, so choosing another would be wrong.
        return held is not None and held.table_taken and not any(
            other.card_uuid == job.card_uuid and other.uploaded_at is not None
            and other.assignment == job.assignment
            for other in self._store.all())

    def assign(
        self, jobs: Sequence[IngestJob], assignment: CardAssignment,
    ) -> bool:
        """Store the choice and try at once. False while a job is in use."""
        with self._lock:
            if any(job.id == self._current for job in jobs):
                return False
            for job in jobs:
                self._store.assign_by_hand(job, assignment)
                self._held.pop(job.id, None)
                self._not_before.pop(job.id, None)
                logger.info("%s: assigned by hand to %s, %s",
                            job.id, assignment.discipline, assignment.table)
        return True

    # -- read model --------------------------------------------------------

    @property
    def busy(self) -> bool:
        with self._lock:
            return self._current is not None

    def view(self, job: IngestJob) -> Optional[UploadView]:
        """Upload state of one job, ``None`` if it is not up for upload."""
        if job.state != JOB_VERIFIED:
            return None
        total = sum(f.size for f in job.upload_files)
        if job.uploaded_at is not None:
            return UploadView(UPLOAD_DONE, "Auf der NAS", total, total)
        if job.needs_assignment:
            return UploadView(
                UPLOAD_HELD, "Kartenname unbekannt, Zuordnung fehlt", 0, total,
                needs_help=True)
        if not job.upload_files:
            return UploadView(
                UPLOAD_HELD, "Nur alte Aufnahmen", 0, total, needs_help=True)
        held = self._held.get(job.id)
        with self._lock:
            # A held card is asked about again every minute. That alone is no
            # upload, or the screen would flicker.
            if self._current == job.id and (held is None or self._sent):
                return UploadView(
                    UPLOAD_RUNNING, "Wird hochgeladen",
                    min(self._sent, total), total)
        if held is not None:
            return UploadView(
                UPLOAD_HELD, str(held), 0, total, needs_help=held.needs_help)
        return UploadView(UPLOAD_QUEUED, "Wartet auf Upload", 0, total)
