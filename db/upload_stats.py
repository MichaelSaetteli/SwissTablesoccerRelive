"""Upload statistics per table, compared with earlier tournaments.

Everything comes from ``upload_cards``: size and number of files were
registered when the upload started, ``released_at`` was set when the NAS had
checked the card. No extra bookkeeping, so it also works for the past.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Any, Dict, List, Optional

from upload_staging.card_sizes import small_cards


def _seconds(start: Optional[str], end: Optional[str]) -> float:
    try:
        return max(0.0, (
            datetime.fromisoformat(str(end))
            - datetime.fromisoformat(str(start))).total_seconds())
    except (TypeError, ValueError):
        return 0.0


def _tournaments(
    conn: sqlite3.Connection, discipline: str,
) -> List[Dict[str, Any]]:
    """Every tournament with finished uploads, oldest first, with its tables."""
    found: Dict[int, Dict[str, Any]] = {}
    for row in conn.execute(
        "SELECT c.tournament_id, t.name, c.table_name, c.expected_files, "
        "       c.expected_bytes, c.created_at, c.released_at "
        "FROM upload_cards c JOIN tournaments t ON t.id = c.tournament_id "
        "WHERE c.discipline = ? AND c.state = 'released' "
        "ORDER BY c.id", (discipline,),
    ).fetchall():  # at once: other threads share this connection
        entry = found.setdefault(row["tournament_id"], {
            "id": row["tournament_id"], "name": row["name"],
            "started_at": row["created_at"], "tables": {}})
        table = entry["tables"].setdefault(
            row["table_name"], {"files": 0, "bytes": 0, "seconds": 0.0})
        table["files"] += int(row["expected_files"] or 0)
        table["bytes"] += int(row["expected_bytes"] or 0)
        table["seconds"] += _seconds(row["created_at"], row["released_at"])
    return list(found.values())


def table_stats(
    conn: sqlite3.Connection, discipline: str,
    tournament_id: Optional[int] = None,
) -> Dict[str, Any]:
    """Statistics of one tournament, by default of the latest one.

    ``previous_bytes`` is the same table in the tournament right before,
    ``average_bytes`` its mean over all earlier ones that had this table.
    """
    everything = _tournaments(conn, discipline)
    names = [{"id": t["id"], "name": t["name"], "started_at": t["started_at"]}
             for t in reversed(everything)]
    wanted = tournament_id if tournament_id is not None else (
        names[0]["id"] if names else None)
    position = next(
        (i for i, t in enumerate(everything) if t["id"] == wanted), None)
    if position is None:
        return {"tournaments": names, "selected": None, "rows": [],
                "total": None, "previous_name": None, "earlier": 0}

    tables = everything[position]["tables"]
    earlier = [t["tables"] for t in everything[:position]]
    small = small_cards({name: t["bytes"] for name, t in tables.items()})
    rows = []
    for name in sorted(tables):
        past = [t[name]["bytes"] for t in earlier if name in t]
        rows.append({
            "table": name, **tables[name],
            "previous_bytes":
                earlier[-1].get(name, {}).get("bytes") if earlier else None,
            "average_bytes": sum(past) / len(past) if past else None,
            "usual_bytes": small.get(name),
        })

    def total(of: Dict[str, Dict[str, Any]], key: str) -> float:
        return sum(t[key] for t in of.values())

    return {
        "tournaments": names, "selected": wanted, "rows": rows,
        "earlier": len(earlier),
        "previous_name": everything[position - 1]["name"] if earlier else None,
        "total": {
            "files": total(tables, "files"), "bytes": total(tables, "bytes"),
            "seconds": total(tables, "seconds"),
            "previous_bytes": total(earlier[-1], "bytes") if earlier else None,
            "average_bytes": sum(
                total(t, "bytes") for t in earlier) / len(earlier)
            if earlier else None,
        },
    }
