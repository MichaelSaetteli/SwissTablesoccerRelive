"""Let the person at the box say which table a card belongs to.

Needed when the card's name is unknown (``E02`` instead of ``ET02``), or
when another card already holds the table it names. The card itself is never
written to; the choice is stored with the copy on the SSD.
"""

from __future__ import annotations

import time
from typing import Any, Callable, Dict, List, Optional

from upload_box.jobs import JOB_SUPERSEDED, IngestJob, JobStore
from upload_box.labels import (
    CardAssignment,
    guess_assignment,
    make_assignment,
)
from upload_box.status import current_round
from upload_box.uploader import Uploader


class AssignError(Exception):
    """Not possible; the message is for the person at the box."""


class Assigner:
    def __init__(
        self, store: JobStore, uploader: Uploader,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._store = store
        self._uploader = uploader
        self._clock = clock

    def describe(self, card_uuid: str) -> Dict[str, Any]:
        """What the page needs to ask the question."""
        jobs = self._open_jobs(card_uuid)
        taken = self._taken(card_uuid)
        guess = guess_assignment(jobs[0].label) if all(
            j.needs_assignment for j in jobs) else None
        if guess and guess.number in taken[guess.discipline]:
            guess = None
        return {
            "name": jobs[0].label or "ohne Namen",
            "files": sum(len(j.upload_files) for j in jobs),
            "bytes": sum(f.size for j in jobs for f in j.upload_files),
            "conflict": next((
                f"{j.discipline}, Tisch {int((j.table or 'ET00')[2:])}"
                for j in jobs if not j.needs_assignment), ""),
            "guess": {"discipline": guess.discipline, "number": guess.number}
            if guess else None,
            "taken": taken,
        }

    def assign(self, card_uuid: str, discipline: Any, number: Any) -> None:
        target = make_assignment(discipline, number)
        if target is None:
            raise AssignError("Diesen Tisch gibt es nicht.")
        jobs = self._open_jobs(card_uuid)
        if target.number in self._taken(card_uuid)[target.discipline]:
            raise AssignError(
                f"{target.discipline}, Tisch {target.number} hat schon eine "
                "andere Karte.")
        if not self._uploader.assign(jobs, target):
            raise AssignError(
                "Die Box fragt gerade die NAS. Bitte gleich nochmals tippen.")

    def _open_jobs(self, card_uuid: str) -> List[IngestJob]:
        jobs = [j for j in self._store.all()
                if j.card_uuid == card_uuid and self._uploader.can_assign(j)]
        if not jobs:
            raise AssignError("Diese Karte ist schon zugeordnet.")
        return jobs

    def _taken(self, card_uuid: str) -> Dict[str, List[int]]:
        """Tables that other cards of this round have already.

        Only what this box knows. The NAS has the last word: if a card of
        another box is there, the upload is held and the page asks again.
        """
        jobs = [j for j in self._store.all() if j.state != JOB_SUPERSEDED]
        taken: Dict[str, List[int]] = {"Einzel": [], "Doppel": []}
        for job in current_round(jobs, self._clock()):
            if job.card_uuid == card_uuid or self._uploader.can_assign(job):
                continue
            target: Optional[CardAssignment] = job.assignment
            if target is not None:
                taken[target.discipline].append(target.number)
        return {k: sorted(set(v)) for k, v in taken.items()}
