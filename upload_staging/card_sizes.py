"""Spot a card that holds far less than the others of its tournament.

Used by the upload box and by the statistics in Relive, so that both mean
the same by "far less". All tables of a tournament record for about the same
time. Much less data points at a recording that stopped early.
"""

from __future__ import annotations

from statistics import median
from typing import Dict, Hashable, Mapping, TypeVar

Key = TypeVar("Key", bound=Hashable)

# With fewer cards there is no "usual" size yet.
MIN_CARDS = 4
SMALL_SHARE = 0.5


def small_cards(sizes: Mapping[Key, int]) -> Dict[Key, int]:
    """The conspicuously small ones, each with the usual size (median)."""
    if len(sizes) < MIN_CARDS:
        return {}
    usual = int(median(sizes.values()))
    return {k: usual for k, size in sizes.items() if size < SMALL_SHARE * usual}
