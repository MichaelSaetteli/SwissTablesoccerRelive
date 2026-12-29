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


def parse_card_label(label: Optional[str]) -> Optional[CardAssignment]:
    """Return the assignment for a card name, or ``None`` if it is unknown."""
    match = _LABEL_RE.fullmatch((label or "").strip().upper())
    if match is None or match.group(2) == "00":
        return None
    return CardAssignment(
        discipline=_DISCIPLINE[match.group(1)],
        table=f"ET{match.group(2)}",
    )
