"""Several threads on one runs.db: waitress requests, watcher, archive, tiering.

Every thread calls ``open_db()`` for itself, as the web and watcher code does.
Nobody may get an exception, another thread's row or another thread's new id.
"""

from __future__ import annotations

import threading
import time
from collections import Counter
from pathlib import Path
from typing import Callable, List

import pytest

from db import create_tournament, db_path_for, is_paused, open_db, set_paused
from db import schema
from db.runs import start_run
from db.schema import _reset_connections_for_tests

SECONDS = 2.0


@pytest.fixture(autouse=True)
def _clean_connections():
    _reset_connections_for_tests()
    yield
    _reset_connections_for_tests()


def _hammer(workers: List[Callable[[], None]]) -> Counter:
    """Run every worker in its own thread for SECONDS; count what went wrong."""
    problems: Counter = Counter()
    lock = threading.Lock()
    barrier = threading.Barrier(len(workers))

    def _loop(work: Callable[[], None]) -> None:
        barrier.wait()
        deadline = time.monotonic() + SECONDS
        while time.monotonic() < deadline:
            try:
                work()
            except Exception as exc:  # the point is to collect all of them
                with lock:
                    problems[f"{type(exc).__name__}: {exc}"] += 1

    threads = [threading.Thread(target=_loop, args=(w,)) for w in workers]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert not any(t.is_alive() for t in threads), "a database thread hangs"
    return problems


def test_parallel_reads_return_the_right_answer(tmp_path: Path) -> None:
    db = db_path_for(tmp_path)
    set_paused(open_db(db), "Doppel", True)
    set_paused(open_db(db), "Einzel", False)

    def _reader(discipline: str, expected: bool) -> Callable[[], None]:
        def _read() -> None:
            assert is_paused(open_db(db), discipline) is expected, (
                f"{discipline} reads the wrong pause flag"
            )
        return _read

    problems = _hammer([_reader("Doppel", True), _reader("Einzel", False)] * 4)
    assert not problems, problems.most_common(5)


@pytest.mark.parametrize("journal_mode", ["wal", "delete"])
def test_parallel_writes_keep_their_own_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, journal_mode: str,
) -> None:
    """"delete" is the fallback where the mount cannot back WAL (Synology)."""
    monkeypatch.setattr(
        schema, "_set_journal_mode",
        lambda conn: conn.execute(f"PRAGMA journal_mode = {journal_mode}"),
    )
    db = db_path_for(tmp_path)
    tournament = create_tournament(open_db(db), "Threads")
    set_paused(open_db(db), "Doppel", True)
    saved: List[tuple] = []

    def _writer(number: int) -> Callable[[], None]:
        counter = iter(range(1, 10**9))

        def _write() -> None:
            size = number * 10**6 + next(counter)
            run = start_run(
                open_db(db), tournament_id=tournament.id, discipline="Doppel",
                folder_name=f"ET{size}", input_bytes=size,
            )
            saved.append((run.id, f"ET{size}", size))
        return _write

    def _read() -> None:
        assert is_paused(open_db(db), "Doppel"), "paused reads as not paused"

    problems = _hammer([_writer(n) for n in range(1, 5)] + [_read] * 4)
    assert not problems, problems.most_common(5)

    # All threads are done, so this read itself cannot be disturbed.
    _reset_connections_for_tests()
    stored = {
        (r["id"], r["folder_name"], r["input_bytes"])
        for r in open_db(db).execute("SELECT * FROM runs")
    }
    assert saved, "no thread managed to write"
    assert stored == set(saved)


def test_each_thread_has_its_own_connection(tmp_path: Path) -> None:
    db = db_path_for(tmp_path)
    mine = open_db(db)
    assert open_db(db) is mine

    others: List[object] = []
    thread = threading.Thread(target=lambda: others.append(open_db(db)))
    thread.start()
    thread.join(timeout=30)
    assert len(others) == 1
    assert others[0] is not mine
