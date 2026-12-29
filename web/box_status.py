"""Last status report of the upload box (``POST /api/box/status``).

One small JSON file next to the configs, replaced as a whole. It is a
snapshot that the next report overwrites 30 seconds later, not history, so it
does not belong into the database.
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional

FILE_NAME = "box_status.json"
MAX_REPORT_BYTES = 256 * 1024
# Four missed reports: the box is off or has no connection.
SILENT_AFTER_SECONDS = 120

_lock = threading.Lock()


def is_valid(report: Any) -> bool:
    """Enough structure for the page to rely on."""
    return (
        isinstance(report, dict)
        and isinstance(report.get("headline"), dict)
        and isinstance(report.get("progress"), dict)
        and isinstance(report.get("notices"), list)
        and isinstance(report.get("cards"), list)
        and all(isinstance(card, dict) for card in report["cards"])
    )


def save(
    data_dir: Path, report: Dict[str, Any],
    clock: Callable[[], float] = time.time,
) -> None:
    path = Path(data_dir) / FILE_NAME
    tmp = path.with_name(path.name + ".tmp")
    with _lock:
        tmp.write_text(
            json.dumps({"received_at": clock(), "report": report}),
            encoding="utf-8")
        os.replace(tmp, path)


def load(
    data_dir: Path, clock: Callable[[], float] = time.time,
) -> Optional[Dict[str, Any]]:
    """The last report and its age, ``None`` if no box ever reported."""
    try:
        with _lock:
            stored = json.loads(
                (Path(data_dir) / FILE_NAME).read_text(encoding="utf-8"))
        age = max(0.0, clock() - float(stored["received_at"]))
        report = stored["report"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not is_valid(report):
        return None
    return {
        "report": report,
        "received_at": stored["received_at"],
        "age_seconds": int(age),
        "silent": age > SILENT_AFTER_SECONDS,
    }
