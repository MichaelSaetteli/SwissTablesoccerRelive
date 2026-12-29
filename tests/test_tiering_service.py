"""Tests for the tiering service layer (web.services / M3 Block A)."""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

from db.schema import _reset_connections_for_tests
from pipeline.config_loader import load_config
from watcher.status import State, StatusWriter, status_path_for
from web import services


@pytest.fixture(autouse=True)
def _isolated():
    _reset_connections_for_tests()
    services._reset_tiering_status_for_tests()
    yield
    _reset_connections_for_tests()
    services._reset_tiering_status_for_tests()


def _make_config(tmp_path, *, staging_root=None, retention_days=7):
    tiering = {}
    if staging_root is not None:
        tiering["staging_root"] = str(staging_root)
        tiering["retention_days"] = retention_days
    cfg = {
        "discipline": "Doppel",
        "enabled": True,
        "paths": {
            "eingang": str(tmp_path / "eingang"),
            "work":    str(tmp_path / "work"),
            "output":  str(tmp_path / "output"),
            "logs":    str(tmp_path / "logs"),
        },
        "filename_constants": {
            "jahr": "2026", "sts_nummer": "STS2",
            "turniername": "T", "disziplin": "Doppel", "part": "",
        },
        "ffmpeg": {"max_workers": 2, "max_files_per_folder": 24},
        "youtube": {},
        "tiering": tiering,
    }
    p = tmp_path / "config_doppel.json"
    p.write_text(json.dumps(cfg))
    return load_config(p)


def _write(path, name, data):
    path.mkdir(parents=True, exist_ok=True)
    (path / name).write_bytes(data)


def test_busy_when_pipeline_merging(tmp_path):
    cfg = _make_config(tmp_path)
    writer = StatusWriter(status_path_for(cfg), cfg.discipline)
    writer.update(state=State.MERGING)
    assert services.is_discipline_busy(cfg) is True
    assert services.is_system_idle({"Doppel": cfg}) is False


def test_idle_when_pipeline_idle(tmp_path):
    cfg = _make_config(tmp_path)
    assert services.is_discipline_busy(cfg) is False
    assert services.is_system_idle({"Doppel": cfg}) is True


def test_tier_refuses_without_staging_root(tmp_path):
    cfg = _make_config(tmp_path, staging_root=None)
    out = services.tier_discipline(cfg)
    assert out["ok"] is False
    assert "staging_root" in out["error"]


def test_tier_moves_work_and_output(tmp_path):
    staging = tmp_path / "hdd" / "staging"
    cfg = _make_config(tmp_path, staging_root=staging)
    _write(cfg.paths.work / "ET01", "video_001.mp4", b"A" * 4000)
    _write(cfg.paths.output, "final.mp4", b"B" * 6000)
    _archive(cfg, tmp_path)

    out = services.tier_discipline(cfg)
    assert out["ok"] is True
    assert out["bytes_freed"] == 10000
    # sources emptied, files now on the HDD staging side
    assert not (cfg.paths.work / "ET01" / "video_001.mp4").exists()
    assert list(staging.rglob("video_001.mp4"))
    assert list(staging.rglob("final.mp4"))


def test_tier_refuses_when_busy(tmp_path):
    staging = tmp_path / "hdd" / "staging"
    cfg = _make_config(tmp_path, staging_root=staging)
    _write(cfg.paths.output, "final.mp4", b"B" * 100)
    writer = StatusWriter(status_path_for(cfg), cfg.discipline)
    writer.update(state=State.MERGING)

    out = services.tier_discipline(cfg)
    assert out["ok"] is False
    assert "beschaeftigt" in out["error"]


def test_retention_sweep_runs(tmp_path):
    staging = tmp_path / "hdd" / "staging"
    cfg = _make_config(tmp_path, staging_root=staging, retention_days=7)
    staging.mkdir(parents=True)
    out = services.run_retention_sweep_for(cfg)
    assert out["ok"] is True
    assert out["deleted"] == []
    assert out["scanned"] == 0


# ---------------------------------------------------------------------------
# Originals: archive first, then tier (regression for the data loss of
# 2026-12-29: tiering -> empty archive -> sweep deleted the only copy)
# ---------------------------------------------------------------------------

DAY = 86400


def _tournament(cfg, name="Bern 2026"):
    """Active tournament of the discipline, created on first use."""
    active = services.get_active_tournament_for(cfg)
    if active:
        return active["id"]
    from db import create_tournament, open_db, set_active_tournament
    conn = open_db(services._db_path_for(cfg))
    t = create_tournament(conn, name)
    set_active_tournament(conn, cfg.discipline, t.id)
    return t.id


def _archive(cfg, tmp_path, *, delete_source=False, root="archiv"):
    root = tmp_path / "hdd" / root
    root.mkdir(parents=True, exist_ok=True)
    services.start_archive_async(
        cfg, tournament_id=_tournament(cfg), archive_root=root,
        delete_source=delete_source,
    ).join(timeout=30)
    return services.list_archives_for(cfg)


def _execute(cfg, sql, *args):
    from db import open_db
    open_db(services._db_path_for(cfg)).execute(sql, args)


def _expire(staging, days=8):
    """Backdate every staged folder past the retention period."""
    for meta in staging.glob("*/archiv_meta.json"):
        data = json.loads(meta.read_text(encoding="utf-8"))
        old = datetime.fromtimestamp(
            time.time() - days * DAY, tz=timezone.utc).isoformat()
        data["archiviert_am"] = data["ssd_freigegeben_am"] = old
        meta.write_text(json.dumps(data), encoding="utf-8")


def _setup(tmp_path):
    staging = tmp_path / "hdd" / "staging"
    cfg = _make_config(tmp_path, staging_root=staging)
    _tournament(cfg)
    _write(cfg.paths.work / "ET01", "video_001.mp4", b"A" * 4000)
    return cfg, staging, cfg.paths.work / "ET01" / "video_001.mp4"


def _stage_work_unguarded(cfg, staging, tournament_id="active"):
    """Reproduce a folder staged by a version without the guard."""
    from archive import stage_to_hdd
    if tournament_id == "active":
        tournament_id = _tournament(cfg)
    return stage_to_hdd(
        tournament_name="Bern 2026", discipline=cfg.discipline, role="work",
        source_dir=cfg.paths.work, staging_root=staging,
        tournament_id=tournament_id,
    )


def test_tier_holds_originals_back_until_archived(tmp_path):
    cfg, staging, original = _setup(tmp_path)
    _write(cfg.paths.output, "final.mp4", b"B" * 6000)

    out = services.tier_discipline(cfg)
    assert out["ok"] is True
    assert f"Bern 2026 (ID {_tournament(cfg)})" in out["notice"]
    assert "zuerst im Tab System archivieren" in out["notice"]
    assert original.exists()
    assert list(staging.rglob("final.mp4"))          # videos still move
    assert not list(staging.rglob("video_001.mp4"))

    # The archive still finds the originals afterwards.
    rows = _archive(cfg, tmp_path)
    assert rows[0]["state"] == "done"
    assert rows[0]["files_total"] == 1

    out = services.tier_discipline(cfg)
    assert out["notice"] is None
    assert not original.exists()
    assert list(staging.rglob("video_001.mp4"))

    # ... and once archived, the staged copy may expire.
    _expire(staging)
    out = services.run_retention_sweep_for(cfg)
    assert len(out["deleted"]) == 1
    assert out["kept"] == []
    assert list((tmp_path / "hdd" / "archiv").rglob("video_001.mp4"))


def test_archive_with_only_videos_does_not_release_originals(tmp_path):
    cfg, _staging, original = _setup(tmp_path)
    data = original.read_bytes()
    original.unlink()
    _write(cfg.paths.output, "final.mp4", b"B")
    assert _archive(cfg, tmp_path)[0]["state"] == "done"

    original.write_bytes(data)
    assert services.tier_discipline(cfg)["notice"]
    assert original.exists()


def test_originals_added_after_the_archive_are_held_back(tmp_path):
    cfg, _staging, original = _setup(tmp_path)
    _archive(cfg, tmp_path)
    _write(cfg.paths.work / "ET02", "video_001.mp4", b"late")

    assert services.tier_discipline(cfg)["notice"]
    assert original.exists()
    assert (cfg.paths.work / "ET02" / "video_001.mp4").exists()


@pytest.mark.parametrize("sql", [
    "UPDATE archives SET state = 'error'",
    "UPDATE archives SET state = 'running'",
    "UPDATE archives SET files_verified = 0",
    "UPDATE archives SET discipline = 'Einzel'",
    "UPDATE archives SET discipline = NULL",
    # a later failed run into the same folder may have damaged it
    "INSERT INTO archives (tournament_id, archive_path, started_at, state, "
    "files_total, discipline) SELECT tournament_id, archive_path, started_at, "
    "'error', files_total, discipline FROM archives",
])
def test_unconfirmed_archive_does_not_release_originals(tmp_path, sql):
    cfg, _staging, original = _setup(tmp_path)
    _archive(cfg, tmp_path)
    _execute(cfg, sql)
    assert services.tier_discipline(cfg)["notice"]
    assert original.exists()


def test_archive_of_another_tournament_does_not_count(tmp_path):
    cfg, _staging, original = _setup(tmp_path)
    _archive(cfg, tmp_path)
    from db import create_tournament, open_db, set_active_tournament
    conn = open_db(services._db_path_for(cfg))
    other = create_tournament(conn, "Zug 2026")
    set_active_tournament(conn, cfg.discipline, other.id)
    assert services.tier_discipline(cfg)["notice"]
    assert original.exists()


def test_archive_inside_the_staging_root_does_not_count(tmp_path):
    """The sweep would delete that 'archive' as well."""
    cfg, staging, original = _setup(tmp_path)
    assert _archive(cfg, tmp_path, root="staging")[0]["state"] == "done"
    assert services.tier_discipline(cfg)["notice"]
    assert original.exists()

    original.unlink()
    _expire(staging)
    out = services.run_retention_sweep_for(cfg)
    assert out["deleted"] == []
    assert list(staging.rglob("video_001.mp4"))


def test_tier_without_active_tournament_says_so(tmp_path):
    staging = tmp_path / "hdd" / "staging"
    cfg = _make_config(tmp_path, staging_root=staging)
    _write(cfg.paths.work / "ET01", "video_001.mp4", b"A")
    assert "kein Turnier aktiv" in services.tier_discipline(cfg)["notice"]
    assert (cfg.paths.work / "ET01" / "video_001.mp4").exists()


@pytest.mark.parametrize("tournament_id", ["active", None])
def test_sweep_keeps_already_staged_originals(tmp_path, tournament_id):
    cfg, staging, original = _setup(tmp_path)
    _stage_work_unguarded(cfg, staging, tournament_id)
    assert not original.exists()
    _expire(staging)

    out = services.run_retention_sweep_for(cfg)
    assert out["deleted"] == []
    assert len(out["kept"]) == 1
    assert list(staging.rglob("video_001.mp4"))
    # visible in the UI, also after the unattended daily sweep
    status = services.get_tiering_status(cfg)
    assert status["state"] == "idle"
    assert status["kept"] == [Path(out["kept"][0]).name]


def test_empty_archive_is_an_error_and_keeps_tournament_open(tmp_path):
    staging = tmp_path / "hdd" / "staging"
    cfg = _make_config(tmp_path, staging_root=staging)
    rows = _archive(cfg, tmp_path)
    assert rows[0]["state"] == "error"
    assert "Nichts zu archivieren" in rows[0]["error"]
    assert services.get_active_tournament_for(cfg)["archived_at"] is None


def test_empty_archive_run_does_not_revoke_an_earlier_one(tmp_path):
    cfg, staging, _original = _setup(tmp_path)
    _archive(cfg, tmp_path)
    _stage_work_unguarded(cfg, staging)
    assert _archive(cfg, tmp_path)[0]["state"] == "error"
    _expire(staging)
    assert len(services.run_retention_sweep_for(cfg)["deleted"]) == 1


def test_auto_tiering_holds_originals_and_says_so(tmp_path):
    """The path tiering.auto_enabled takes, with the real services."""
    from watcher.tiering_scheduler import TieringScheduler

    cfg, staging, original = _setup(tmp_path)
    cfg.tiering["auto_enabled"] = True
    _write(cfg.paths.output, "final.mp4", b"B")
    TieringScheduler(
        {"Doppel": cfg},
        idle_fn=services.is_system_idle,
        sweep_fn=services.run_retention_sweep_for,
        stage_fn=services.tier_discipline_with_status,
        upload_info_fn=lambda _cfg: ("done", "t1"),
    ).tick()

    assert original.exists()
    assert list(staging.rglob("final.mp4"))
    status = services.get_tiering_status(cfg)
    assert status["state"] == "done"
    assert "Originale bleiben auf der SSD" in status["notice"]


def test_second_archive_keeps_the_first_and_both_count_as_proof(tmp_path):
    """Second day, same table: nothing is overwritten, tiering works."""
    cfg, staging, original = _setup(tmp_path)
    _archive(cfg, tmp_path, delete_source=True)
    _write(original.parent, original.name, b"sunday")
    _write(cfg.paths.work / "ET02", "video_001.mp4", b"other table")

    plan = services.build_archive_plan_for(
        cfg, tournament_id=_tournament(cfg),
        archive_root=tmp_path / "hdd" / "archiv",
    )
    assert plan["archive_root"].endswith("_2")
    assert "eigenen Ordner" in plan["message"]

    rows = _archive(cfg, tmp_path)
    assert [r["state"] for r in rows] == ["done", "done"]
    contents = {p.read_bytes() for p in
                (tmp_path / "hdd" / "archiv").rglob("ET01/video_001.mp4")}
    assert contents == {b"A" * 4000, b"sunday"}

    # A mix of files from both archive folders is still fully covered.
    first = next(Path(r["archive_path"]) for r in rows
                 if not r["archive_path"].endswith("_2"))
    import shutil
    shutil.copy2(first / "work_doppel" / "ET01" / "video_001.mp4", original)
    assert services.tier_discipline(cfg)["notice"] is None
    assert not original.exists()
