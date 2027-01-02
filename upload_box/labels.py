"""Strict card-name rule of the box: ``ET01`` = Einzel, ``DT01`` = Doppel.

The Windows tool accepts any label that ends in a number, because the
operator confirms the discipline there. The box asks nobody, so a lenient
match would be dangerous: a factory label such as ``SANDISK32`` would turn
into table 32. Anything that is not exactly ``ETnn`` / ``DTnn`` is therefore
"unknown": copied, but never uploaded on its own.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

_LABEL_RE = re.compile(r"([ED])T(\d{2})", re.ASCII)
_DISCIPLINE = {"E": "Einzel", "D": "Doppel"}


@dataclass(frozen=True)
class CardAssignment:
    """Where a card belongs. ``table`` is always ``ETnn`` (INV-5)."""

    discipline: str
    table: str

    @property
    def number(self) -> int:
        return int(self.table[2:])

    @property
    def card_name(self) -> str:
        """The name the card should have had."""
        return f"{self.discipline[0]}{self.table[1:]}"


def parse_card_label(label: Optional[str]) -> Optional[CardAssignment]:
    """Return the assignment for a card name, or ``None`` if it is unknown."""
    match = _LABEL_RE.fullmatch((label or "").strip().upper())
    if match is None or match.group(2) == "00":
        return None
    return CardAssignment(
        discipline=_DISCIPLINE[match.group(1)],
        table=f"ET{match.group(2)}",
    )


def make_assignment(discipline: object, number: object) -> Optional[CardAssignment]:
    """From what somebody picked on the page, ``None`` if it is nonsense."""
    if discipline not in _DISCIPLINE.values() or type(number) is not int:
        return None
    if not 1 <= number <= 99:
        return None
    return CardAssignment(discipline=str(discipline), table=f"ET{number:02d}")


_GUESS_RE = re.compile(
    r"(E|ET|EINZEL|D|DT|DOPPEL)[ _-]*0*([1-9]\d?)", re.ASCII)


def guess_assignment(label: Optional[str]) -> Optional[CardAssignment]:
    """What a misspelt name probably means (``E02``, ``et 2``).

    Only ever a suggestion that a person confirms, see the module text.
    """
    match = _GUESS_RE.fullmatch((label or "").strip().upper())
    if match is None:
        return None
    return make_assignment(_DISCIPLINE[match.group(1)[0]], int(match.group(2)))
