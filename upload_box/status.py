"""One document that says how the box is doing.

The touchscreen, a phone and the report to Relive all show this same
document, so they can never contradict each other. What the operator should
do is decided here (``headline``) and not in the page.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Deque, Dict, List, Optional, Sequence, Tuple

from upload_box.jobs import (
    JOB_COPYING,
    JOB_SUPERSEDED,
    JOB_VERIFIED,
    IngestJob,
)
from upload_box.labels import CardAssignment
from upload_box.nas_client import NasLink
from upload_box.service import (
    PHASE_COPYING,
    PHASE_EMPTY,
    PHASE_ERROR,
    PHASE_INTERRUPTED,
    CardView,
    IngestService,
    Snapshot,
)
from upload_box.uploader import (
    UPLOAD_DONE,
    UPLOAD_HELD,
    UPLOAD_QUEUED,
    UPLOAD_RUNNING,
    Uploader,
    UploadView,
)
from upload_staging.card_sizes import small_cards

SLOTS = 24

GREEN, YELLOW, RED, IDLE = "green", "yellow", "red", "idle"

# Cards belong to the same round (usually one tournament) as long as the box
# was never without work for longer than this.
_ROUND_GAP = 12 * 3600.0
# After this time a card that was pulled too early stops asking for itself.
# It is still continued should it ever come back.
_FORGET_INTERRUPTED = 48 * 3600.0

_RATE_WINDOW = 300.0
_RATE_MIN_SECONDS = 20.0


@dataclass(frozen=True)
class Card:
    """A card as shown: what the ingest and what the upload say about it."""

    view: CardView
    upload: Optional[UploadView]
    # Without the SSD the card may be the only copy left: nothing is safe.
    storage_ok: bool = True
    # Somebody at the box can solve it by choosing the table.
    can_assign: bool = False

    @property
    def color(self) -> str:
        """Only answers "may I pull this card?"."""
        if self.view.phase in (PHASE_ERROR, PHASE_INTERRUPTED):
            return RED
        if self.view.safe_to_remove and self.storage_ok:
            return GREEN
        return YELLOW

    @property
    def name(self) -> str:
        view = self.view
        if view.by_hand and view.discipline and view.table:
            return CardAssignment(view.discipline, view.table).card_name
        return view.label or "ohne Namen"

    @property
    def short(self) -> str:
        """Fits on a tile."""
        view = self.view
        if view.phase == PHASE_INTERRUPTED:
            return "fehlt"
        if view.phase == PHASE_ERROR:
            return "neu einstecken"
        if not self.storage_ok:
            return "stecken lassen"
        if view.phase == PHASE_EMPTY:
            return "leer, darf raus"
        if view.safe_to_remove:
            return "darf raus"
        if view.phase == PHASE_COPYING and view.total_bytes:
            return f"{int(100 * view.done_bytes / view.total_bytes)} %"
        return "wartet"

    def to_dict(self) -> Dict[str, Any]:
        view = self.view
        return {
            "id": view.card_uuid, "can_assign": self.can_assign,
            "name": self.name, "discipline": view.discipline,
            "table": view.table, "present": view.present,
            "color": self.color, "short": self.short,
            "message": view.message if self.storage_ok else "SSD fehlt",
            "files": view.total_files, "old_files": view.old_files,
            "bytes": view.total_bytes,
            "upload": self.upload.state if self.upload else None,
            "upload_message": self.upload.message if self.upload else "",
        }


def read_version() -> str:
    """Written by update.py next to the package; a checkout has none."""
    try:
        return (Path(__file__).resolve().parents[1] / "VERSION").read_text(
            encoding="utf-8").strip()
    except OSError:
        return "Entwicklung"


# -- which jobs belong together ---------------------------------------------

def current_round(jobs: Sequence[IngestJob], now: float) -> List[IngestJob]:
    """The jobs of the present round; empty once it is long finished."""
    batch: List[IngestJob] = []
    busy_until = float("-inf")
    for job in sorted(jobs, key=lambda j: j.created_at):
        if job.created_at > busy_until + _ROUND_GAP:
            batch = []
        batch.append(job)
        busy_until = max(busy_until, _busy_until(job, now))
    return batch if now <= busy_until + _ROUND_GAP else []


def _busy_until(job: IngestJob, now: float) -> float:
    if job.state == JOB_COPYING:
        return job.created_at if _forgotten(job, now) else now
    if job.uploaded_at is not None:
        return job.uploaded_at
    if _uploadable(job):
        return now
    # Copied, but nobody has said where it belongs. Ask for a while.
    since = job.verified_at or job.created_at
    return now if now - since <= _FORGET_INTERRUPTED else since


def _forgotten(job: IngestJob, now: float) -> bool:
    return job.state == JOB_COPYING and now - job.created_at > _FORGET_INTERRUPTED


def _uploadable(job: IngestJob) -> bool:
    return not job.needs_assignment and bool(job.upload_files)


# -- what the operator should do --------------------------------------------

def headline(
    snapshot: Snapshot, cards: Sequence[Card], *,
    pending: int, moving: int, round_done: bool, link: Optional[NasLink],
    summary: str = "",
) -> Dict[str, str]:
    """The one sentence on the screen. The first thing that applies wins.

    *pending* jobs are not on the NAS yet; *moving* of them get there without
    anybody's help.
    """
    if not snapshot.started:
        return _say(IDLE, "Box startet", "Einen Moment bitte.")
    if not snapshot.storage_ok:
        return _say(RED, "SSD nicht gefunden",
                    "Stecker der SSD prüfen. Karten stecken lassen.")

    broken = [c for c in cards if c.color == RED]
    if len(broken) == 1:
        card = broken[0]
        if card.view.phase == PHASE_INTERRUPTED:
            return _say(RED, f"{card.name} wieder einstecken",
                        "Die Karte war noch nicht fertig kopiert.")
        return _say(RED, f"{card.name} neu einstecken",
                    "Die Karte ist nicht lesbar. Hilft es nicht: Karte "
                    "beiseitelegen und Michael melden.")
    if broken:
        return _say(RED, f"{len(broken)} Karten neu einstecken",
                    ", ".join(c.name for c in broken))

    present = [c for c in cards if c.view.present]
    if any(c.color == YELLOW for c in present):
        if any(c.color == GREEN for c in present):
            return _say(YELLOW, "Grüne Karten dürfen raus",
                        "Gelbe Karten noch stecken lassen.")
        return _say(YELLOW, "Karten werden kopiert",
                    "Bitte noch keine Karte herausziehen.")

    unclear = [c for c in cards if c.can_assign]
    if unclear:
        count = f"für {unclear[0].name}" if len(unclear) == 1 \
            else f"für {len(unclear)} Karten"
        return _say(YELLOW, f"Tisch wählen {count}",
                    "Zu welchem Tisch gehört diese Karte? Unten antippen."
                    if len(unclear) == 1 else
                    "Zu welchen Tischen gehören diese Karten? Unten antippen.")
    if pending and link is not None and link.ok is False:
        text = ("Netzwerkkabel zum Router prüfen. Die Videos sind sicher "
                "auf der Box." if link.unreachable else
                f"{link.message}. Bitte Michael melden.")
        return _say(RED, "Keine Verbindung zur NAS", text)
    if moving:
        left = "1 Karte wird" if moving == 1 else f"{moving} Karten werden"
        text = f"Box eingesteckt lassen, {left} noch hochgeladen."
        if present:
            return _say(GREEN, "Alle Karten dürfen raus", text)
        return _say(YELLOW, "Box eingesteckt lassen",
                    f"{left} noch hochgeladen.")
    stuck = [c for c in cards if c.upload is not None and c.upload.needs_help]
    if stuck:
        count = "1 Karte" if len(stuck) == 1 else f"{len(stuck)} Karten"
        return _say(YELLOW, f"{count} nicht hochgeladen",
                    "Box eingesteckt lassen und Michael melden: "
                    f"{', '.join(c.name for c in stuck)}.")
    if round_done:
        text = ("Karten und Box dürfen ausgesteckt werden." if present
                else "Die Box darf ausgesteckt werden.")
        return _say(GREEN, "Alles fertig", f"{text} {summary}".strip())
    if present:
        return _say(GREEN, "Alle Karten dürfen raus", "")
    return _say(IDLE, "Karten einstecken",
                "Alle Karten in die Docks stecken. Der Rest läuft von selbst.")


def _say(level: str, title: str, text: str) -> Dict[str, str]:
    return {"level": level, "title": title, "text": text}


def size_text(count: float) -> str:
    """1.5 GB, 25 GB, 1.2 TB"""
    if count >= 999.5e9:
        return f"{count / 1e12:.1f} TB"
    return f"{count / 1e9:.0f} GB" if count >= 9.95e9 else f"{count / 1e9:.1f} GB"


def duration_text(seconds: float) -> str:
    minutes = max(1, round(seconds / 60))
    if minutes < 60:
        return f"{minutes} min"
    return f"{minutes // 60} h {minutes % 60} min" if minutes % 60 \
        else f"{minutes // 60} h"


def round_summary(jobs: Sequence[IngestJob]) -> str:
    """One closing sentence, from the first card found to the last upload."""
    done = [j.uploaded_at for j in jobs if j.uploaded_at is not None]
    if not done:
        return ""
    cards = len({j.card_uuid for j in jobs})
    size = sum(f.size for j in jobs for f in j.upload_files)
    took = max(done) - min(j.created_at for j in jobs)
    return (f"{'1 Karte' if cards == 1 else f'{cards} Karten'}, "
            f"{size_text(size)} in {duration_text(took)}.")


def small_card_sizes(jobs: Sequence[IngestJob]) -> Dict[str, Tuple[int, int]]:
    """Per card uuid: own and usual size, for cards with far less data."""
    sizes: Dict[str, Dict[str, int]] = {}
    for job in jobs:
        if job.state == JOB_VERIFIED and job.discipline is not None:
            of_kind = sizes.setdefault(job.discipline, {})
            of_kind[job.card_uuid] = of_kind.get(job.card_uuid, 0) + sum(
                f.size for f in job.upload_files)
    return {
        uuid: (of_kind[uuid], usual)
        for of_kind in sizes.values()
        for uuid, usual in small_cards(of_kind).items()
    }


def notices(
    cards: Sequence[Card], *, upload_enabled: bool,
    small: Optional[Dict[str, Tuple[int, int]]] = None,
) -> List[str]:
    """What deserves a look beside the one sentence at the top."""
    out: List[str] = []
    if not upload_enabled:
        out.append("Kein Server eingerichtet: Die Box kopiert nur.")
    for card in cards:
        view = card.view
        if view.needs_assignment and view.phase != PHASE_EMPTY:
            out.append(
                f"{card.name}: Name unbekannt. Hochgeladen wird erst, wenn "
                "der Tisch gewählt ist." if card.can_assign else
                f"{card.name}: Name unbekannt. Die Videos werden kopiert, "
                "aber nicht hochgeladen.")
        elif card.upload is not None and card.upload.state == UPLOAD_HELD:
            out.append(f"{card.name}: {card.upload.message}")
        if view.by_hand:
            out.append(f"{card.name}: Tisch von Hand gewählt, die Karte heisst "
                       f"«{view.label or 'ohne Namen'}».")
        if small and view.card_uuid in small:
            own, usual = small[view.card_uuid]
            out.append(
                f"{card.name}: nur {size_text(own)}, üblich sind "
                f"{size_text(usual)}. Bitte nachsehen, ob die Kamera bis zum "
                "Schluss aufgenommen hat.")
        if "Platz" in view.message:
            out.append(f"{card.name}: {view.message}")
    return out


# -- the document ------------------------------------------------------------

class StatusBoard:
    """Builds the document. ``document()`` may be called from any thread."""

    def __init__(
        self,
        service: IngestService,
        uploader: Optional[Uploader],
        *,
        name: str = "Upload-Box",
        clock: Callable[[], float] = time.time,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._service = service
        self._uploader = uploader
        self._name = name
        self._version = read_version()
        self._clock = clock
        self._monotonic = monotonic
        self._lock = threading.Lock()
        self._samples: Deque[Tuple[float, int]] = deque()

    def document(self) -> Dict[str, Any]:
        now = self._clock()
        snapshot = self._service.snapshot()
        jobs = [j for j in self._service.store.all()
                if j.state != JOB_SUPERSEDED]
        batch = current_round(jobs, now)
        cards = self._cards(snapshot, jobs, batch, now)
        link = self._uploader.link if self._uploader else None

        wanted = [j for j in batch if _uploadable(j)]
        pending = [j for j in wanted if j.uploaded_at is None
                   and j.state != JOB_COPYING]
        views = [self._uploader.view(j) for j in pending] \
            if self._uploader else []
        progress = self._progress(cards, batch, wanted)
        working = any(c.view.present and c.color == YELLOW for c in cards)
        return {
            "name": self._name,
            "version": self._version,
            # An update waits until this is false.
            "busy": working or bool(self._uploader and self._uploader.busy),
            "headline": headline(
                snapshot, cards, link=link,
                pending=len(views),
                moving=sum(1 for v in views if v and not v.needs_help),
                round_done=bool(wanted) and all(
                    j.uploaded_at is not None for j in wanted),
                summary=round_summary(wanted)),
            "notices": notices(
                cards, upload_enabled=self._uploader is not None,
                small=small_card_sizes(batch)),
            "slots": SLOTS,
            "cards": [c.to_dict() for c in cards],
            "progress": progress,
            "storage": {
                "ok": snapshot.storage_ok, "message": snapshot.storage_message,
                "free_bytes": snapshot.free_bytes,
            },
            "nas": {
                "ok": link.ok if link else None,
                "message": link.message if link else "Kein Server eingerichtet",
            },
        }

    def _cards(
        self, snapshot: Snapshot, jobs: Sequence[IngestJob],
        batch: Sequence[IngestJob], now: float,
    ) -> List[Card]:
        """Everything inserted, plus the pulled cards of this round."""
        in_round = {j.card_uuid for j in batch if not _forgotten(j, now)}
        by_card: Dict[str, List[IngestJob]] = {}
        for job in jobs:
            by_card.setdefault(job.card_uuid, []).append(job)
        return [
            Card(view, self._upload_of(by_card.get(view.card_uuid, [])),
                 snapshot.storage_ok,
                 self._uploader is not None and any(
                     map(self._uploader.can_assign,
                         by_card.get(view.card_uuid, []))))
            for view in snapshot.cards
            if view.present or view.card_uuid in in_round
        ]

    def _upload_of(self, jobs: Sequence[IngestJob]) -> Optional[UploadView]:
        """A card can have several jobs: show the one that matters most."""
        if self._uploader is None:
            return None
        views = [v for v in map(self._uploader.view, jobs) if v is not None]
        order = (UPLOAD_RUNNING, UPLOAD_HELD, UPLOAD_QUEUED, UPLOAD_DONE)
        return min(views, key=lambda v: order.index(v.state), default=None)

    def _progress(
        self, cards: Sequence[Card], batch: Sequence[IngestJob],
        wanted: Sequence[IngestJob],
    ) -> Dict[str, Any]:
        live = {
            c.view.card_uuid: c.view.done_bytes for c in cards
            if c.view.present and c.view.phase == PHASE_COPYING}
        copied = sum(
            live.get(j.card_uuid, j.done_bytes)
            if j.state == JOB_COPYING else j.total_bytes for j in batch)
        views = (
            [self._uploader.view(j) for j in wanted] if self._uploader else [])
        sent = sum(v.sent_bytes for v in views if v is not None)
        to_send = sum(f.size for j in wanted for f in j.upload_files)
        filled = [c for c in cards if c.view.phase != PHASE_EMPTY]
        return {
            "cards": len(filled),
            "cards_copied": sum(1 for c in filled if c.view.safe_to_remove),
            "cards_uploaded": sum(
                1 for c in filled if c.upload and c.upload.state == UPLOAD_DONE),
            "copied_bytes": copied,
            "copy_bytes": sum(j.total_bytes for j in batch),
            "sent_bytes": sent,
            "send_bytes": to_send,
            "seconds_left": self._seconds_left(sent, to_send),
        }

    def _seconds_left(self, sent: int, total: int) -> Optional[int]:
        """From the speed of the last minutes; ``None`` while unknown."""
        now = self._monotonic()
        with self._lock:
            samples = self._samples
            if samples and sent < samples[-1][1]:
                samples.clear()  # another round, or a card is sent again
            samples.append((now, sent))
            while now - samples[0][0] > _RATE_WINDOW:
                samples.popleft()
            seconds = now - samples[0][0]
            moved = sent - samples[0][1]
        if seconds < _RATE_MIN_SECONDS or moved <= 0 or sent >= total:
            return None
        return int((total - sent) * seconds / moved)
