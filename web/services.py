"""High-level operations the Flask routes call into.

Keeps the route handlers thin so the same logic is unit-testable without
spinning up a Flask test client.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional

from pipeline.config_loader import (
    FilenameConstants,
    PipelineConfig,
    save_config,
)
from pipeline.merge_ffmpeg import list_finished_videos
from watcher.pipeline_runner import (
    PipelineRunError,
    run_pipeline,
)
from watcher.status import (
    PipelineStatus,
    State,
    StatusWriter,
    read_status,
    status_path_for,
)
from youtube.metadata_builder import (
    VideoMetadata,
    build_upload_batch,
    new_playlist_title,
    quota_hint,
    upload_warnings,
)
from youtube.upload_history import (
    UploadHistory,
    UploadHistoryError,
    load_upload_history,
    playlist_key,
    set_upload_again,
    upload_history_path_for,
)
from youtube.upload_status import (
    UploadState,
    UploadStatus,
    UploadStatusWriter,
    read_upload_status,
    upload_status_path_for,
)


Runner = Callable[[PipelineConfig], StatusWriter]


# ---------------------------------------------------------------------------
# Status / files
# ---------------------------------------------------------------------------

def get_status(config: PipelineConfig) -> PipelineStatus:
    """Return the current persisted status (or a fresh idle one)."""
    existing = read_status(status_path_for(config))
    if existing is not None:
        return existing
    return PipelineStatus(discipline=config.discipline)


def list_output_files(config: PipelineConfig) -> List[Dict[str, object]]:
    """List ``output/*.mp4`` files with size and mtime, sorted by name."""
    return [
        {
            "name": p.name,
            "size_bytes": p.stat().st_size,
            "mtime": p.stat().st_mtime,
        }
        for p in list_finished_videos(config.paths.output)
    ]


def resolve_output_file(config: PipelineConfig, filename: str) -> Optional[Path]:
    """Safely resolve *filename* inside the configured output directory.

    Returns ``None`` if the file does not exist or escapes the directory
    (path-traversal protection).
    """
    output_dir = config.paths.output.resolve()
    candidate = (output_dir / filename).resolve()
    try:
        candidate.relative_to(output_dir)
    except ValueError:
        return None
    if not candidate.is_file():
        return None
    return candidate


# ---------------------------------------------------------------------------
# Manual pipeline trigger
# ---------------------------------------------------------------------------

def start_run_async(
    config: PipelineConfig,
    runner: Runner = run_pipeline,
) -> threading.Thread:
    """Spawn a daemon thread that runs the pipeline once.

    The per-discipline lock inside ``run_pipeline`` is the source of truth
    for "is a run already in progress" - if it is, the thread raises
    ``PipelineRunError`` and exits silently (the failure is also recorded
    in the status file).
    """
    def _target() -> None:
        try:
            runner(config)
        except PipelineRunError:
            # Already-running case is not an error worth crashing the thread.
            pass

    thread = threading.Thread(
        target=_target,
        name=f"manual-run-{config.discipline}",
        daemon=True,
    )
    thread.start()
    return thread


# ---------------------------------------------------------------------------
# YouTube config (Schritt 3 only persists; upload comes in Schritt 4)
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Filename constants (operator-defined per processing run)
# ---------------------------------------------------------------------------

FILENAME_FIELDS = (
    "jahr",
    "sts_nummer",
    "turniername",
    "disziplin",
    "part",
)


def get_filename_config(config: PipelineConfig) -> Dict[str, str]:
    return config.filename_constants.as_dict()


def update_filename_config(
    config: PipelineConfig, payload: Dict[str, object],
) -> Dict[str, str]:
    """Merge *payload* into ``config.filename_constants`` and persist atomically.

    Unknown keys are ignored so a malformed front-end payload cannot
    pollute the config. Empty strings are allowed (e.g. ``part`` is
    intentionally optional).
    """
    current = config.filename_constants.as_dict()
    for key in FILENAME_FIELDS:
        if key in payload:
            value = payload[key]
            current[key] = "" if value is None else str(value).strip()
    config.filename_constants = FilenameConstants(**current)
    save_config(config)
    return get_filename_config(config)


YOUTUBE_FIELDS = (
    "tournament_name",
    "date",
    "location",
    "title_template",
    "description_template",
    "playlist_id",
    "playlist_create_new",
    "playlist_new_title",
)


def get_youtube_config(config: PipelineConfig) -> Dict[str, object]:
    return {key: config.youtube.get(key, "") for key in YOUTUBE_FIELDS}


def update_youtube_config(
    config: PipelineConfig, payload: Dict[str, object],
) -> Dict[str, object]:
    """Merge *payload* into ``config.youtube`` and persist atomically.

    Unknown keys are ignored on purpose so a malformed front-end payload
    cannot pollute the config with arbitrary data.
    """
    cleaned: Dict[str, object] = {}
    for key in YOUTUBE_FIELDS:
        if key in payload:
            value = payload[key]
            if key == "playlist_create_new":
                cleaned[key] = bool(value)
            else:
                cleaned[key] = "" if value is None else str(value)
    config.youtube.update(cleaned)
    save_config(config)
    return get_youtube_config(config)


# ---------------------------------------------------------------------------
# YouTube upload (preview + run)
# ---------------------------------------------------------------------------

# Type aliases for injection points (tests pass fakes here).
ServiceFactory = Callable[[PipelineConfig], object]
UploadRunner = Callable[[object, PipelineConfig, UploadStatusWriter], object]


def get_upload_preview(config: PipelineConfig) -> Dict[str, object]:
    """Return a JSON-serialisable preview of titles + descriptions.

    The Web-Interface shows this list before the operator commits to an
    upload so they can sanity-check the generated metadata.
    """
    files = list_output_files(config)
    file_names = [str(entry["name"]) for entry in files]
    metadata: List[VideoMetadata] = build_upload_batch(config, file_names)
    warnings: List[str] = []
    try:
        history = load_upload_history(upload_history_path_for(config))
    except UploadHistoryError as exc:
        history = UploadHistory()
        warnings.append(str(exc))

    rows: List[Dict[str, object]] = []
    pending = 0
    unlinked = 0
    for meta, entry in zip(metadata, files):
        row = meta.to_dict()
        known = history.videos.get(meta.file)
        row["video_id"] = known.video_id if known else ""
        row["again"] = bool(known and known.again)
        row["uploaded"] = history.is_uploaded(
            meta.file, int(entry["size_bytes"]),  # type: ignore[call-overload]
        )
        if row["uploaded"]:
            assert known is not None
            # What is on YouTube, not what the templates would say today.
            row["title"] = known.title or meta.title
            unlinked += not known.in_playlist
        else:
            pending += 1
            if known is not None:
                reason = (
                    "ist schon auf YouTube" if known.again
                    else "hat sich seit dem letzten Upload geändert"
                )
                warnings.append(
                    f"«{meta.file}» {reason} und wird nochmals hochgeladen. "
                    f"Das bisherige Video bleibt auf YouTube."
                )
        rows.append(row)

    has_work = bool(pending or unlinked)
    playlist = new_playlist_title(config) if has_work else ""
    return {
        "files": rows,
        "quota_hint": quota_hint(pending),
        "playlist": playlist,
        "playlist_exists": playlist_key(config, playlist) in history.playlists,
        "warnings": (upload_warnings(config) if pending else []) + warnings,
        "total": len(file_names),
        "pending": pending,
        "has_work": has_work,
    }


def mark_upload_again(config: PipelineConfig, filename: str, again: bool) -> bool:
    """Operator decision to upload a finished video once more (or not)."""
    return set_upload_again(upload_history_path_for(config), filename, again)


def get_upload_status(config: PipelineConfig) -> UploadStatus:
    existing = read_upload_status(upload_status_path_for(config))
    return existing or UploadStatus(discipline=config.discipline)


def _parse_iso(ts: Optional[str]):
    from datetime import datetime
    try:
        return datetime.fromisoformat(ts) if ts else None
    except (TypeError, ValueError):
        return None


def compute_upload_throughput(
    status: UploadStatus, total_bytes: int,
) -> Dict[str, object]:
    """Effective upload speed + ETA derived from an UploadStatus (B1).

    UploadStatus tracks file counts + percent but not bytes, so we
    approximate uploaded bytes as ``total_bytes * overall-fraction``.
    That is plenty for a live speed gauge; exact per-file byte tracking
    is not worth the plumbing. Throughput is the average over the elapsed
    upload window (``updated_at - started_at``), expressed in Mbit/s.
    """
    total_files = status.total_files or 0
    fraction = 0.0
    if total_files > 0:
        fraction = (
            status.completed_files
            + (status.current_progress_percent or 0.0) / 100.0
        ) / total_files
        fraction = max(0.0, min(1.0, fraction))
    uploaded_bytes = int(total_bytes * fraction)

    start = _parse_iso(status.started_at)
    end = _parse_iso(status.updated_at)
    elapsed_s = (end - start).total_seconds() if (start and end) else 0.0

    mbit_s: Optional[float] = None
    eta_seconds: Optional[float] = None
    if elapsed_s > 0 and uploaded_bytes > 0:
        rate = uploaded_bytes / elapsed_s          # bytes/s
        mbit_s = round(rate * 8 / 1_000_000, 2)
        remaining = max(0, total_bytes - uploaded_bytes)
        eta_seconds = round(remaining / rate, 1) if rate > 0 else None

    return {
        "state": status.state,
        "total_bytes": total_bytes,
        "uploaded_bytes": uploaded_bytes,
        "percent": round(fraction * 100, 1),
        "mbit_s": mbit_s,
        "eta_seconds": eta_seconds,
    }


def get_upload_throughput_for(config: PipelineConfig) -> Dict[str, object]:
    """Live upload throughput for the dashboard, from status + output sizes.

    Videos skipped by the current run do not count.
    """
    status = get_upload_status(config)
    try:
        history = load_upload_history(upload_history_path_for(config))
    except UploadHistoryError:
        history = UploadHistory()  # the preview reports it, keep the page alive

    def skipped(name: str, size_bytes: int) -> bool:
        return (
            history.is_uploaded(name, size_bytes)
            and history.videos[name].video_id not in status.uploaded_video_ids
        )

    total_bytes = sum(
        int(f["size_bytes"]) for f in list_output_files(config)
        if not skipped(str(f["name"]), int(f["size_bytes"]))
    )
    return compute_upload_throughput(status, total_bytes)


def _default_service_factory(config: PipelineConfig) -> object:
    """Build a real Google YouTube service from the saved token."""
    from youtube.oauth_setup import build_youtube_service, load_credentials

    if config.source_path is None:
        raise RuntimeError("config.source_path is None - cannot locate token")
    token_path = config.source_path.parent / "youtube_token.json"
    creds = load_credentials(token_path)
    if creds is None:
        raise RuntimeError(
            f"No valid YouTube credentials at {token_path}. Run "
            f"'python -m youtube.oauth_setup <client_secrets.json> {token_path}' "
            f"on a machine with a browser, then copy the token to the NAS."
        )
    return build_youtube_service(creds)


def _default_upload_runner(
    service: object,
    config: PipelineConfig,
    writer: UploadStatusWriter,
) -> object:
    from youtube.youtube_uploader import UploadError, upload_batch

    try:
        return upload_batch(service, config, writer=writer)
    except UploadError as exc:
        # "Already running" is reported via the status file by upload_batch
        # itself - swallow here so the daemon thread exits cleanly without
        # an unhandled stack trace in the logs.
        if "already running" in str(exc):
            return None
        raise


def start_upload_async(
    config: PipelineConfig,
    *,
    service_factory: ServiceFactory = _default_service_factory,
    upload_runner: UploadRunner = _default_upload_runner,
) -> threading.Thread:
    """Spawn a daemon thread that uploads every output file to YouTube.

    *service_factory* and *upload_runner* are injection points so tests
    can run the full Web flow without hitting Google.
    """
    writer = UploadStatusWriter(
        upload_status_path_for(config), config.discipline,
    )

    def _target() -> None:
        try:
            service = service_factory(config)
            upload_runner(service, config, writer)
        except Exception as exc:
            writer.fail(f"{type(exc).__name__}: {exc}")
            writer.append_log(f"Upload aborted: {exc}")

    thread = threading.Thread(
        target=_target,
        name=f"upload-{config.discipline}",
        daemon=True,
    )
    thread.start()
    return thread


# ===========================================================================
# Dashboard services (Auftrag 4 M1: Tournaments + Runs + Storage + Archive)
# ===========================================================================

def _db_path_for(config: PipelineConfig) -> Optional[Path]:
    """The dashboard DB lives next to the config files."""
    if config.source_path is None:
        return None
    return config.source_path.parent / "runs.db"


# ---- Tournaments ----------------------------------------------------------

def list_tournaments_for(config: PipelineConfig) -> List[Dict[str, object]]:
    """All Tournaments visible to the dashboard, newest first."""
    from db import open_db, list_tournaments
    db_path = _db_path_for(config)
    if db_path is None:
        return []
    conn = open_db(db_path)
    return [t.to_dict() for t in list_tournaments(conn)]


_INT_TOURNAMENT_FIELDS = (
    "max_workers", "expected_cards_doppel", "expected_cards_einzel",
)


def _coerce_int_fields(clean: Dict[str, object]) -> None:
    """Coerce numeric tournament fields to int; drop unparseable ones."""
    for key in _INT_TOURNAMENT_FIELDS:
        if key in clean:
            try:
                clean[key] = int(clean[key])  # type: ignore[arg-type]
            except (TypeError, ValueError):
                del clean[key]


def create_tournament_for(
    config: PipelineConfig, payload: Dict[str, object],
) -> Optional[Dict[str, object]]:
    """Insert a Tournament from a UI payload; clean unknown keys."""
    from db import create_tournament, open_db
    db_path = _db_path_for(config)
    if db_path is None:
        return None
    conn = open_db(db_path)
    name = str(payload.get("name") or "").strip()
    if not name:
        return None
    allowed = ("date", "location", "organizer", "disciplines",
               "youtube_channel", "visibility_default", "video_prefix",
               "description_template", "tags", "max_workers",
               "expected_cards_doppel", "expected_cards_einzel")
    clean = {k: payload[k] for k in allowed if k in payload}
    _coerce_int_fields(clean)
    t = create_tournament(conn, name, **clean)
    return t.to_dict()


def update_tournament_for(
    config: PipelineConfig, tournament_id: int, payload: Dict[str, object],
) -> Optional[Dict[str, object]]:
    from db import open_db, update_tournament
    db_path = _db_path_for(config)
    if db_path is None:
        return None
    conn = open_db(db_path)
    allowed = ("name", "date", "location", "organizer", "disciplines",
               "youtube_channel", "visibility_default", "video_prefix",
               "description_template", "tags", "max_workers",
               "expected_cards_doppel", "expected_cards_einzel")
    clean = {k: payload[k] for k in allowed if k in payload}
    _coerce_int_fields(clean)
    updated = update_tournament(conn, tournament_id, **clean)
    return updated.to_dict() if updated else None


def set_active_tournament_for(
    config: PipelineConfig, discipline: str, tournament_id: int,
) -> bool:
    """Pin a Tournament as 'active' for *discipline*."""
    from db import get_tournament, open_db, set_active_tournament
    db_path = _db_path_for(config)
    if db_path is None:
        return False
    conn = open_db(db_path)
    if get_tournament(conn, tournament_id) is None:
        return False
    set_active_tournament(conn, discipline, tournament_id)
    return True


def get_active_tournament_for(
    config: PipelineConfig,
) -> Optional[Dict[str, object]]:
    from db import get_active_tournament, open_db
    db_path = _db_path_for(config)
    if db_path is None:
        return None
    conn = open_db(db_path)
    t = get_active_tournament(conn, config.discipline)
    return t.to_dict() if t else None


# ---- Run history ----------------------------------------------------------

def get_run_history_for(
    config: PipelineConfig, *, limit: int = 50,
) -> Dict[str, object]:
    """Recent runs + simple aggregates for the dashboard."""
    from db import list_tournaments, open_db
    from db.runs import list_runs
    db_path = _db_path_for(config)
    if db_path is None:
        return {"runs": [], "stats": {}}
    conn = open_db(db_path)
    runs = list_runs(conn, discipline=config.discipline, limit=limit)

    total_in = sum(r.input_bytes for r in runs)
    total_out = sum(r.output_bytes for r in runs)
    total_duration_s = 0.0
    for r in runs:
        total_duration_s += sum(p.duration_s for p in r.phases)
    avg_throughput_gbph = (
        (total_in / 1024 ** 3) / (total_duration_s / 3600)
        if total_duration_s > 0 else 0.0
    )

    return {
        "runs": [r.to_dict() for r in runs],
        "stats": {
            "total_runs": len(runs),
            "total_input_bytes": total_in,
            "total_output_bytes": total_out,
            "total_duration_s": round(total_duration_s, 1),
            "avg_throughput_gbph": round(avg_throughput_gbph, 1),
            "failed_runs": sum(1 for r in runs if r.state == "error"),
        },
    }


# ---- Processing-time estimate (M3 / B2) -----------------------------------

# eingang can hold 1-2 TB across many files; the dashboard polls every 3 s,
# so we cache the directory scan and only re-measure every _BACKLOG_TTL_S.
_BACKLOG_TTL_S = 30.0
_backlog_cache: Dict[str, tuple] = {}


def _eingang_backlog_bytes(config: PipelineConfig) -> int:
    """Sum of .mp4 bytes still waiting in eingang, cached for _BACKLOG_TTL_S."""
    eingang = config.paths.eingang
    key = str(eingang)
    now = time.monotonic()
    cached = _backlog_cache.get(key)
    if cached is not None and (now - cached[0]) < _BACKLOG_TTL_S:
        return cached[1]

    total = 0
    if eingang.is_dir():
        for p in eingang.rglob("*.mp4"):
            try:
                if p.is_file():
                    total += p.stat().st_size
            except OSError:
                continue
    _backlog_cache[key] = (now, total)
    return total


def get_processing_estimate_for(config: PipelineConfig) -> Dict[str, object]:
    """Estimated processing time for the footage currently in eingang.

    ``input_bytes`` is the measured eingang backlog; ``total_seconds`` is
    ``None`` while the estimator is still calibrating (no completed run with
    a known size yet).
    """
    from db import estimate_processing, open_db
    backlog = _eingang_backlog_bytes(config)
    db_path = _db_path_for(config)
    if db_path is None:
        return {
            "input_bytes": backlog, "total_seconds": None,
            "per_phase": [], "sample_runs": 0, "calibrating": True,
        }
    conn = open_db(db_path)
    est = estimate_processing(conn, backlog, discipline=config.discipline)
    return est.to_dict()


def _reset_backlog_cache_for_tests() -> None:
    _backlog_cache.clear()


# ---- Tiering / Auto-Cleanup (M3 / Block A) --------------------------------

_BUSY_PIPELINE_STATES = {
    State.MOVING, State.ORGANIZING, State.RENAMING, State.MERGING,
}
_BUSY_UPLOAD_STATES = {UploadState.PREPARING, UploadState.UPLOADING}

# In-memory tiering status per discipline; the UI polls it via /api/state.
_tiering_status: Dict[str, Dict[str, object]] = {}
_tiering_lock = threading.Lock()


def is_discipline_busy(config: PipelineConfig) -> bool:
    """True while this discipline is mid-pipeline or mid-upload."""
    if get_status(config).state in _BUSY_PIPELINE_STATES:
        return True
    if get_upload_status(config).state in _BUSY_UPLOAD_STATES:
        return True
    return False


def is_system_idle(configs: Dict[str, PipelineConfig]) -> bool:
    """True only when no discipline is processing or uploading."""
    return not any(is_discipline_busy(c) for c in configs.values())


def get_tiering_status(config: PipelineConfig) -> Dict[str, object]:
    with _tiering_lock:
        return dict(_tiering_status.get(
            config.discipline, {"state": "idle"}
        ))


def _set_tiering_status(discipline: str, **fields: object) -> None:
    with _tiering_lock:
        cur = dict(_tiering_status.get(discipline, {"state": "idle"}))
        cur.update(fields)
        _tiering_status[discipline] = cur


def _originals_held_message(active: Dict[str, object]) -> str:
    """Why originals stay on the SSD; shown to the operator as-is.

    Names the active tournament: an archive made under another tournament
    ID does not count, which is hard to guess without seeing the ID.
    """
    if not active.get("id"):
        return (
            "Die Originale bleiben auf der SSD, weil kein Turnier aktiv ist. "
            "Bitte zuerst das Turnier aktiv setzen und im Tab System "
            "archivieren."
        )
    return (
        "Die Originale bleiben auf der SSD, weil sie fuer das aktive Turnier "
        f"{active.get('name')} (ID {active['id']}) noch nicht vollstaendig "
        "archiviert sind. Bitte zuerst im Tab System archivieren."
    )


def _confirmed_archive_dirs(
    config: PipelineConfig, *, tournament_id: int, discipline: str,
) -> List[Path]:
    """Archive folders whose latest run for this discipline succeeded.

    Only the latest run per folder counts: if a later one failed or is
    still running, the folder is in doubt. Runs that found no files changed
    nothing and are ignored. Folders inside the staging root are no
    permanent archive (the sweep deletes them) and never count.
    """
    from db import open_db

    db_path = _db_path_for(config)
    if db_path is None:
        return []
    rows = open_db(db_path).execute(
        "SELECT tournament_id, archive_path, state, files_verified, "
        "       files_total FROM archives "
        "WHERE LOWER(discipline) = LOWER(?) AND archive_path != '' "
        "  AND files_total > 0 ORDER BY id DESC",
        (discipline,),
    ).fetchall()

    staging = config.tiering_staging_root
    staging = staging.resolve() if staging is not None else None
    seen = set()
    confirmed: List[Path] = []
    for row in rows:
        if row["archive_path"] in seen:
            continue
        seen.add(row["archive_path"])
        path = Path(row["archive_path"])
        if staging is not None:
            resolved = path.resolve()
            if resolved == staging or staging in resolved.parents:
                continue
        if (row["state"] == "done"
                and row["tournament_id"] == tournament_id
                and row["files_verified"] >= row["files_total"]):
            confirmed.append(path)
    return confirmed


def originals_archived(
    config: PipelineConfig,
    *,
    tournament_id: Optional[int],
    originals_dir: Path,
    folder_name: str,
) -> bool:
    """True only if every file in *originals_dir* is in a confirmed archive.

    *folder_name* is the archive's sub-folder, e.g. ``work_doppel``. A
    ``done`` row alone proves too little: that archive may hold only the
    merged videos, or cards may have been added since.
    """
    from archive import files_missing_from_archive

    if tournament_id is None or "_" not in folder_name:
        return False
    archives = _confirmed_archive_dirs(
        config, tournament_id=tournament_id,
        discipline=folder_name.split("_", 1)[1],
    )
    if not archives:
        return False
    return not files_missing_from_archive(
        originals_dir, [a / folder_name for a in archives],
    )


def tier_discipline(
    config: PipelineConfig,
    *,
    roles=("work", "output"),
) -> Dict[str, object]:
    """Verified move of this discipline's work_/output_ dirs to HDD staging.

    Synchronous core (used by the async wrapper + tests). Refuses to run
    while the discipline is busy, and is a no-op error when no staging root
    is configured.

    Originals (``work``) stay on the SSD until they are archived; the result
    then carries a ``notice`` for the operator. ``output`` moves regardless,
    it can be rebuilt from the originals.
    """
    from archive import list_payload_files, stage_to_hdd

    staging_root = config.tiering_staging_root
    if staging_root is None:
        return {"ok": False, "error": "tiering.staging_root nicht konfiguriert"}
    if is_discipline_busy(config):
        return {"ok": False, "error": "Disziplin ist beschaeftigt"}

    active = get_active_tournament_for(config) or {}
    tournament_name = str(active.get("name") or f"Untagged-{config.discipline}")
    tournament_id = active.get("id")
    role_dirs = {"work": config.paths.work, "output": config.paths.output}

    results: Dict[str, object] = {}
    bytes_freed = 0
    notice: Optional[str] = None
    for role in roles:
        src = role_dirs.get(role)
        if src is None or not src.is_dir() or not list_payload_files(src):
            continue
        if role == "work" and not originals_archived(
            config, tournament_id=tournament_id, originals_dir=src,
            folder_name=f"work_{config.discipline.lower()}",
        ):
            notice = _originals_held_message(active)
            continue
        res = stage_to_hdd(
            tournament_name=tournament_name, discipline=config.discipline,
            role=role, source_dir=src, staging_root=staging_root,
            tournament_id=tournament_id,
        )
        results[role] = {
            "state": res.state,
            "files_verified": res.files_verified,
            "bytes_copied": res.bytes_copied,
            "error": res.error,
        }
        if res.state == "done":
            bytes_freed += res.bytes_copied
    ok = all(r["state"] == "done" for r in results.values()) if results else True
    return {
        "ok": ok, "tournament": tournament_name,
        "roles": results, "bytes_freed": bytes_freed, "notice": notice,
    }


def tier_discipline_with_status(
    config: PipelineConfig, *, roles=("work", "output"),
) -> None:
    """Run tier_discipline and record the outcome for get_tiering_status.

    Used by the manual button and by the auto-tiering scheduler, so that
    originals held back in the background are visible in the UI too.
    """
    _set_tiering_status(
        config.discipline, state="running", error=None, notice=None,
        roles=list(roles), finished_at=None,
    )
    try:
        out = tier_discipline(config, roles=roles)
        _set_tiering_status(
            config.discipline,
            state="done" if out.get("ok") else "error",
            error=out.get("error"),
            notice=out.get("notice"),
            bytes_freed=out.get("bytes_freed", 0),
            tournament=out.get("tournament"),
            finished_at=_now_iso(),
        )
    except Exception as exc:  # background work - never crash silently
        _set_tiering_status(
            config.discipline, state="error",
            error=str(exc), finished_at=_now_iso(),
        )


def tier_discipline_async(config: PipelineConfig, *, roles=("work", "output")):
    """Run the tiering in a daemon thread; UI polls get_tiering_status."""
    # Set before the thread starts so the first poll already sees it.
    _set_tiering_status(
        config.discipline, state="running", error=None, notice=None,
        roles=list(roles), finished_at=None,
    )
    t = threading.Thread(
        target=tier_discipline_with_status, args=(config,),
        kwargs={"roles": roles},
        name=f"tier-{config.discipline}", daemon=True,
    )
    t.start()
    return t


def run_retention_sweep_for(config: PipelineConfig) -> Dict[str, object]:
    """Delete staged tournament folders older than the configured retention.

    Folders with originals that are not archived yet are kept and listed
    under ``kept`` (also in the tiering status, for the daily sweep).
    """
    from archive import sweep_staging

    staging_root = config.tiering_staging_root
    if staging_root is None:
        return {"ok": False, "error": "tiering.staging_root nicht konfiguriert"}

    def _archived(tournament_dir: Path, originals_dir: Path) -> bool:
        return originals_archived(
            config, tournament_id=_staged_tournament_id(tournament_dir),
            originals_dir=originals_dir, folder_name=originals_dir.name,
        )

    res = sweep_staging(
        staging_root, retention_days=config.tiering_retention_days,
        originals_archived=_archived,
    )
    _set_tiering_status(
        config.discipline, kept=[Path(p).name for p in res.kept],
    )
    return {
        "ok": True, "deleted": res.deleted, "kept": res.kept,
        "bytes_freed": res.bytes_freed, "scanned": res.scanned,
    }


def _staged_tournament_id(tournament_dir: Path) -> Optional[int]:
    """Tournament a staged folder belongs to, from its archiv_meta.json."""
    try:
        meta = json.loads(
            (tournament_dir / "archiv_meta.json").read_text(encoding="utf-8")
        )
        return int(meta["tournament_id"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _now_iso() -> str:
    from pipeline.status_file import now_iso
    return now_iso()


def _reset_tiering_status_for_tests() -> None:
    with _tiering_lock:
        _tiering_status.clear()


# ---- Internet speedtest (M3 / B3) -----------------------------------------

def _data_dir_for(configs: Dict[str, PipelineConfig]) -> Optional[Path]:
    """The shared data dir (where configs + the speedtest result live)."""
    for cfg in configs.values():
        if cfg.source_path is not None:
            return cfg.source_path.parent
    return None


def get_last_speedtest(configs: Dict[str, PipelineConfig]) -> Optional[Dict[str, object]]:
    """The most recent persisted speedtest result, or None if never run."""
    from watcher.speedtest import read_speedtest, speedtest_path_for
    data_dir = _data_dir_for(configs)
    if data_dir is None:
        return None
    result = read_speedtest(speedtest_path_for(data_dir))
    return result.to_dict() if result else None


def run_and_store_speedtest(
    configs: Dict[str, PipelineConfig],
) -> Optional[Dict[str, object]]:
    """Run the Ookla speedtest and persist it next to the configs."""
    from watcher.speedtest import (
        run_speedtest, speedtest_path_for, write_speedtest,
    )
    data_dir = _data_dir_for(configs)
    if data_dir is None:
        return None
    result = run_speedtest()
    write_speedtest(speedtest_path_for(data_dir), result)
    return result.to_dict()


# ---- Storage --------------------------------------------------------------

_storage_watcher_cache: Dict[str, object] = {}


def get_storage_watcher(volume_paths: List[Path]):
    """Lazy singleton - we want one watcher per process, not one per request."""
    from watcher.storage_watcher import StorageWatcher
    key = ",".join(sorted(str(p) for p in volume_paths))
    w = _storage_watcher_cache.get(key)
    if w is None:
        w = StorageWatcher(volume_paths)
        w.start()
        _storage_watcher_cache[key] = w
    return w


def _reset_storage_watchers_for_tests() -> None:
    """Stop + clear all cached watchers. Only used by pytest fixtures."""
    for w in list(_storage_watcher_cache.values()):
        try:
            w.stop()                                           # type: ignore[attr-defined]
        except Exception:
            pass
    _storage_watcher_cache.clear()


def get_storage_snapshot(volume_paths: List[Path]) -> Dict[str, object]:
    watcher = get_storage_watcher(volume_paths)
    return watcher.snapshot().to_dict()


# ---- Archive --------------------------------------------------------------

def _archive_sources_for(config: PipelineConfig) -> Dict[str, Dict[str, Path]]:
    # work_ holds the originals after the pipeline's eingang->work move;
    # without it the archive would miss every original from a completed
    # run. eingang_ stays in the plan as a safety net for runs that were
    # aborted before the move (originals still sit there).
    return {
        config.discipline: {
            "eingang": config.paths.eingang,
            "work":    config.paths.work,
            "output":  config.paths.output,
        },
    }


def _archive_plan_message(plan) -> Optional[str]:
    """What the operator should know before starting; None = nothing special."""
    from archive import EMPTY_ARCHIVE_MESSAGE
    if not plan.files:
        return EMPTY_ARCHIVE_MESSAGE
    if plan.part > 1:
        return (
            "Im bisherigen Archiv-Ordner liegen schon andere Dateien mit "
            "gleichem Namen. Damit nichts ueberschrieben wird, kommt diese "
            f"Archivierung in den eigenen Ordner {Path(plan.archive_root).name}."
        )
    return None


def build_archive_plan_for(
    config: PipelineConfig,
    *,
    tournament_id: int,
    archive_root: Path,
) -> Optional[Dict[str, object]]:
    """Dry-run plan for the operator's confirmation dialog."""
    from db import get_tournament, open_db
    from archive import build_archive_plan
    db_path = _db_path_for(config)
    if db_path is None:
        return None
    conn = open_db(db_path)
    t = get_tournament(conn, tournament_id)
    if t is None:
        return None

    sources = _archive_sources_for(config)
    try:
        plan = build_archive_plan(
            tournament_name=t.name,
            tournament_id=t.id,
            archive_root=archive_root,
            sources=sources,
        )
    except Exception as exc:
        return {"error": str(exc)}
    return {
        "tournament_name": plan.tournament_name,
        "archive_root": plan.archive_root,
        "total_files": plan.total_files,
        "total_bytes": plan.total_bytes,
        "total_gb": round(plan.total_bytes / 1024 ** 3, 2),
        "message": _archive_plan_message(plan),
    }


def start_archive_async(
    config: PipelineConfig,
    *,
    tournament_id: int,
    archive_root: Path,
    delete_source: bool = True,
) -> threading.Thread:
    """Run the archive in a daemon thread; UI polls runs.db for status."""
    from archive import build_archive_plan, execute_archive
    from db import get_tournament, open_db, update_tournament

    db_path = _db_path_for(config)

    def _target() -> None:
        if db_path is None:
            return
        conn = open_db(db_path)
        t = get_tournament(conn, tournament_id)
        if t is None:
            return
        sources = _archive_sources_for(config)
        try:
            plan = build_archive_plan(
                tournament_name=t.name,
                tournament_id=t.id,
                archive_root=archive_root,
                sources=sources,
            )
            with conn:
                cur = conn.execute(
                    "INSERT INTO archives "
                    "(tournament_id, archive_path, started_at, state, "
                    " bytes_copied, files_total, discipline) "
                    "VALUES (?, ?, ?, 'running', 0, ?, ?)",
                    (tournament_id, plan.archive_root, __import__(
                        "pipeline.status_file", fromlist=["now_iso"]
                    ).now_iso(), plan.total_files, config.discipline),
                )
                archive_row_id = cur.lastrowid

            result = execute_archive(plan, delete_source=delete_source)

            with conn:
                conn.execute(
                    "UPDATE archives SET "
                    " finished_at = ?, state = ?, bytes_copied = ?, "
                    " files_verified = ?, error = ? "
                    "WHERE id = ?",
                    (result.finished_at, result.state, result.bytes_copied,
                     result.files_verified, result.error, archive_row_id),
                )

            if result.state == "done":
                update_tournament(
                    conn, tournament_id,
                    archived_at=result.finished_at,
                    archive_path=plan.archive_root,
                )
        except Exception as exc:                   # pragma: no cover - defensive
            try:
                with conn:
                    conn.execute(
                        "INSERT INTO archives "
                        "(tournament_id, archive_path, started_at, "
                        " state, error, discipline) "
                        "VALUES (?, '', '', 'error', ?, ?)",
                        (tournament_id, str(exc), config.discipline),
                    )
            except Exception:
                pass

    thread = threading.Thread(
        target=_target, name=f"archive-{config.discipline}", daemon=True,
    )
    thread.start()
    return thread


def list_archives_for(config: PipelineConfig) -> List[Dict[str, object]]:
    from db import open_db
    db_path = _db_path_for(config)
    if db_path is None:
        return []
    conn = open_db(db_path)
    rows = conn.execute(
        "SELECT a.*, t.name AS tournament_name FROM archives a "
        "JOIN tournaments t ON t.id = a.tournament_id "
        "ORDER BY a.started_at DESC, a.id DESC LIMIT 50"
    ).fetchall()
    return [dict(r) for r in rows]


# ===========================================================================
# M2: Manual pipeline control (Pause / Resume / Restart / Bulk)
# ===========================================================================

def is_pipeline_paused(config: PipelineConfig) -> bool:
    from db import is_paused, open_db
    db_path = _db_path_for(config)
    if db_path is None:
        return False
    return is_paused(open_db(db_path), config.discipline)


def set_pipeline_paused(
    config: PipelineConfig, paused: bool,
) -> bool:
    from db import open_db, set_paused
    db_path = _db_path_for(config)
    if db_path is None:
        return False
    set_paused(open_db(db_path), config.discipline, paused)
    return True


def list_jobs_for(
    config: PipelineConfig,
    *,
    states: Optional[List[str]] = None,
    limit: int = 200,
) -> List[Dict[str, object]]:
    """Job-style view of the runs table: state + priority sort."""
    from db import list_jobs, open_db
    db_path = _db_path_for(config)
    if db_path is None:
        return []
    return list_jobs(
        open_db(db_path),
        discipline=config.discipline, states=states, limit=limit,
    )


def restart_job_async(
    config: PipelineConfig,
    *,
    run_id: int,
    from_phase: str = "merge",
) -> threading.Thread:
    """Spawn a daemon thread that restarts one run.

    The daemon swallows ``PipelineRunError`` so the API can report 202
    immediately while the operator polls /api/history for the result.
    """
    from watcher.pipeline_runner import PipelineRunError, restart_run

    def _target() -> None:
        try:
            restart_run(config, run_id, from_phase=from_phase)
        except PipelineRunError:
            pass        # error state is already persisted via the writer

    thread = threading.Thread(
        target=_target,
        name=f"restart-{config.discipline}-{run_id}",
        daemon=True,
    )
    thread.start()
    return thread


def bulk_restart_async(
    config: PipelineConfig,
    *,
    run_ids: List[int],
    from_phase: str = "merge",
) -> threading.Thread:
    """Restart many runs sequentially. The per-discipline pipeline lock
    serialises them automatically inside ``restart_run``."""
    from watcher.pipeline_runner import PipelineRunError, restart_run

    def _target() -> None:
        for rid in run_ids:
            try:
                restart_run(config, rid, from_phase=from_phase)
            except PipelineRunError:
                # Keep going - one bad job should not block the bulk run.
                continue

    thread = threading.Thread(
        target=_target,
        name=f"bulk-restart-{config.discipline}",
        daemon=True,
    )
    thread.start()
    return thread


def update_job_for(
    config: PipelineConfig,
    *,
    run_id: int,
    payload: Dict[str, object],
) -> bool:
    """Apply UI-driven mutations to one Run (priority + paused only)."""
    from db import open_db, set_run_paused, set_run_priority
    db_path = _db_path_for(config)
    if db_path is None:
        return False
    conn = open_db(db_path)
    ok = True
    if "priority" in payload:
        try:
            ok = set_run_priority(conn, run_id, int(payload["priority"])) and ok
        except (TypeError, ValueError):
            ok = False
    if "paused" in payload:
        ok = set_run_paused(conn, run_id, bool(payload["paused"])) and ok
    return ok
