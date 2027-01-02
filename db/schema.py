"""SQLite schema + connection helper.

One DB per deployment, located alongside the operator's configs. Every
thread (web requests, watcher, archive, tiering) gets its own
``Connection`` from ``open_db``. Sharing one is not safe: Python caches
prepared statements per connection, so two threads running the same SQL
overwrite each other's parameters and rows, and ``lastrowid`` may belong
to the other thread. Between connections SQLite's own locking applies.

WAL mode is on so readers never block the writer (typical case: Web-UI
polling history while a run is in progress).
"""

from __future__ import annotations

import os
import sqlite3
import sys
import threading
from pathlib import Path
from typing import Dict, Set

sys.stdout.reconfigure(encoding="utf-8")


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS tournaments (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    name                 TEXT    NOT NULL,
    date                 TEXT,            -- ISO 8601 date or NULL
    location             TEXT    DEFAULT '',
    organizer            TEXT    DEFAULT '',
    disciplines          TEXT    DEFAULT 'Doppel,Einzel',  -- CSV
    youtube_channel      TEXT    DEFAULT '',
    visibility_default   TEXT    DEFAULT 'private',
    video_prefix         TEXT    DEFAULT '',
    description_template TEXT    DEFAULT '',
    tags                 TEXT    DEFAULT '',
    max_workers          INTEGER DEFAULT 4,
    created_at           TEXT    NOT NULL,
    is_auto_created      INTEGER NOT NULL DEFAULT 0,
    archived_at          TEXT,
    archive_path         TEXT
);

CREATE TABLE IF NOT EXISTS active_tournament (
    discipline    TEXT    PRIMARY KEY,    -- 'Doppel' or 'Einzel'
    tournament_id INTEGER NOT NULL,
    FOREIGN KEY (tournament_id) REFERENCES tournaments(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS runs (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    tournament_id   INTEGER NOT NULL,
    discipline      TEXT    NOT NULL,
    folder_name     TEXT    NOT NULL,    -- 'ET01', 'ET01_1', ...
    started_at      TEXT    NOT NULL,
    finished_at     TEXT,
    state           TEXT    NOT NULL DEFAULT 'running',
    input_bytes     INTEGER DEFAULT 0,
    output_bytes    INTEGER DEFAULT 0,
    output_filename TEXT    DEFAULT '',
    error           TEXT,
    -- M2: priority + paused flag enable manual queue control.
    priority        INTEGER NOT NULL DEFAULT 50,
    paused          INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY (tournament_id) REFERENCES tournaments(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_runs_tournament ON runs(tournament_id);
CREATE INDEX IF NOT EXISTS idx_runs_discipline ON runs(discipline);
CREATE INDEX IF NOT EXISTS idx_runs_started    ON runs(started_at);
CREATE INDEX IF NOT EXISTS idx_runs_priority   ON runs(priority);

CREATE TABLE IF NOT EXISTS run_phases (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id      INTEGER NOT NULL,
    phase       TEXT    NOT NULL,        -- 'move'|'organize'|'rename'|'merge'
    started_at  TEXT    NOT NULL,
    finished_at TEXT    NOT NULL,
    duration_s  REAL    NOT NULL,
    FOREIGN KEY (run_id) REFERENCES runs(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_run_phases_run ON run_phases(run_id);

-- M2: one row per discipline holding manual-control flags.
-- 'paused=1' makes run_pipeline refuse to start until resumed.
CREATE TABLE IF NOT EXISTS pipeline_control (
    discipline TEXT PRIMARY KEY,
    paused     INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS archives (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    tournament_id   INTEGER NOT NULL,
    archive_path    TEXT    NOT NULL,
    started_at      TEXT    NOT NULL,
    finished_at     TEXT,
    state           TEXT    NOT NULL,    -- 'running'|'done'|'error'
    bytes_copied    INTEGER DEFAULT 0,
    files_verified  INTEGER DEFAULT 0,
    files_total     INTEGER DEFAULT 0,
    error           TEXT,
    -- NULL on rows written before this column existed: such a row never
    -- counts as proof that a discipline's originals are archived.
    discipline      TEXT,
    FOREIGN KEY (tournament_id) REFERENCES tournaments(id) ON DELETE CASCADE
);

-- Upload-staging (Issue #15): one row per SD card upload session.
-- The client tool POSTs upload-start with a freshly minted card_uuid,
-- streams chunks into the staging directory, then either:
--   * triggers upload-finish -> state=verified, operator releases later
--   * triggers upload-finish with auto_release=1 -> state=released directly
-- The atomic rename staging_path -> final_path is what hands the folder
-- to the watcher.
CREATE TABLE IF NOT EXISTS upload_cards (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    card_uuid       TEXT    NOT NULL UNIQUE,
    tournament_id   INTEGER NOT NULL,
    table_name      TEXT    NOT NULL,        -- 'ET01', 'ET02', ...
    discipline      TEXT    NOT NULL,        -- 'Doppel'|'Einzel'
    state           TEXT    NOT NULL,        -- uploading|verified|released|failed|cancelled|interrupted
    expected_files  INTEGER NOT NULL DEFAULT 0,
    expected_bytes  INTEGER NOT NULL DEFAULT 0,
    received_files  INTEGER NOT NULL DEFAULT 0,
    received_bytes  INTEGER NOT NULL DEFAULT 0,
    staging_path    TEXT    NOT NULL,        -- absolute path to staging dir
    final_path      TEXT,                    -- populated after release
    auto_release    INTEGER NOT NULL DEFAULT 0,
    error_message   TEXT,
    created_at      TEXT    NOT NULL,
    updated_at      TEXT    NOT NULL,
    released_at     TEXT,
    FOREIGN KEY (tournament_id) REFERENCES tournaments(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_upload_cards_tournament ON upload_cards(tournament_id);
CREATE INDEX IF NOT EXISTS idx_upload_cards_state      ON upload_cards(state);
CREATE INDEX IF NOT EXISTS idx_upload_cards_discipline ON upload_cards(discipline);
"""


# How long a statement waits while another connection holds the lock. Without
# WAL a few parallel writers already exceeded Python's default of 5 s.
BUSY_TIMEOUT_S = 30.0

# Journal mode and schema are set up once per path, by whichever thread comes
# first. The connections themselves live in the thread that opened them and
# close when it ends.
_init_lock = threading.Lock()
_initialised: Set[str] = set()
_local = threading.local()


def db_path_for(config_dir: Path) -> Path:
    """Default DB path: alongside the operator's configs."""
    return Path(config_dir) / "runs.db"


def open_db(path: Path) -> sqlite3.Connection:
    """Return the calling thread's own connection to *path*.

    Repeated calls from one thread return the same connection. Do not hand
    it to another thread - that one calls ``open_db`` itself (sqlite3 raises
    ``ProgrammingError`` otherwise).
    """
    path = Path(path)
    key = str(path.resolve())
    connections: Dict[str, sqlite3.Connection] = _local.__dict__.setdefault(
        "connections", {}
    )
    conn = connections.get(key)
    if conn is None:
        conn = _connect(path, key)
        connections[key] = conn
    return conn


def _connect(path: Path, key: str) -> sqlite3.Connection:
    with _init_lock:
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(
            str(path),
            timeout=BUSY_TIMEOUT_S,
            # Autocommit: every statement is its own transaction, and
            # ``with conn:`` does not open one. Writing several statements
            # all-or-nothing needs an explicit BEGIN.
            isolation_level=None,
            detect_types=sqlite3.PARSE_DECLTYPES,
        )
        conn.row_factory = sqlite3.Row
        if key not in _initialised:
            # Stored in the DB file, so later connections inherit it.
            _set_journal_mode(conn)
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.execute("PRAGMA foreign_keys = ON")
        if key not in _initialised:
            ensure_schema(conn)
            _initialised.add(key)
        return conn


def _set_journal_mode(conn: sqlite3.Connection) -> None:
    """Enable WAL where possible, else fall back to the rollback journal.

    WAL gives readers-don't-block-writer, but it needs an mmap-able
    ``-shm`` sidecar file. On Synology Docker bind-mounts that mmap can
    fail (the host filesystem works fine, but the same path through the
    container's bind-mount does not support shared-memory WAL). When that
    happens SQLite either refuses the PRAGMA or, worse, accepts it and
    then throws ``disk I/O error`` on the first write.

    DELETE (the default rollback journal) needs no ``-shm`` and works on
    every filesystem. Our load is low and writes are serialised by the
    per-discipline locks anyway, so losing WAL concurrency costs us
    nothing. We probe WAL, verify it actually stuck with a trivial write,
    and fall back to DELETE on any failure.
    """
    try:
        result = conn.execute("PRAGMA journal_mode = WAL").fetchone()
        active = str(result[0]).lower() if result else ""
        if active == "wal":
            # Verify WAL is truly usable: a checkpoint touches the -shm/-wal
            # files. If the mount cannot back them, this raises here rather
            # than on the first real INSERT.
            conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
            return
    except sqlite3.Error:
        pass
    # WAL not usable -> rollback journal.
    try:
        conn.execute("PRAGMA journal_mode = DELETE")
    except sqlite3.Error:
        pass


def ensure_schema(conn: sqlite3.Connection) -> None:
    """Idempotent: create all tables/indexes if missing, then run migrations.

    SQLite's ``CREATE TABLE IF NOT EXISTS`` does not add new columns to
    an existing table, so we follow up with ``ALTER TABLE ... ADD COLUMN``
    for any column an older deployment may not yet have. Each ALTER is
    guarded by a PRAGMA check so we stay idempotent.
    """
    conn.executescript(SCHEMA_SQL)

    # ---- Migration: M2 adds priority + paused on runs ----
    existing_cols = {row["name"] for row in conn.execute("PRAGMA table_info(runs)")}
    if "priority" not in existing_cols:
        conn.execute(
            "ALTER TABLE runs ADD COLUMN priority INTEGER NOT NULL DEFAULT 50"
        )
    if "paused" not in existing_cols:
        conn.execute(
            "ALTER TABLE runs ADD COLUMN paused INTEGER NOT NULL DEFAULT 0"
        )

    # ---- Migration: Issue #15 adds expected_cards per discipline on tournaments ----
    tournament_cols = {
        row["name"] for row in conn.execute("PRAGMA table_info(tournaments)")
    }
    if "expected_cards_doppel" not in tournament_cols:
        conn.execute(
            "ALTER TABLE tournaments ADD COLUMN "
            "expected_cards_doppel INTEGER NOT NULL DEFAULT 0"
        )
    if "expected_cards_einzel" not in tournament_cols:
        conn.execute(
            "ALTER TABLE tournaments ADD COLUMN "
            "expected_cards_einzel INTEGER NOT NULL DEFAULT 0"
        )

    # ---- Migration: archives remember which discipline they cover ----
    archive_cols = {
        row["name"] for row in conn.execute("PRAGMA table_info(archives)")
    }
    if "discipline" not in archive_cols:
        conn.execute("ALTER TABLE archives ADD COLUMN discipline TEXT")


# ---------------------------------------------------------------------------
# Test helper
# ---------------------------------------------------------------------------

def _reset_connections_for_tests() -> None:
    """Forget all connections of all threads without closing them.

    Background daemon threads (e.g. bulk-restart workers) may still be using
    theirs after teardown - closing it here would race them and raise
    ``sqlite3.ProgrammingError``. Python's GC reclaims each connection once
    nothing references it.
    """
    global _local
    with _init_lock:
        _initialised.clear()
        _local = threading.local()
