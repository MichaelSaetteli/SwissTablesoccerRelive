"""Tests for watcher.pipeline_runner."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import List

import pytest

from pipeline.config_loader import load_config
from tests.conftest import make_mp4
from watcher.pipeline_runner import (
    PipelineRunError,
    detect_folders,
    run_pipeline,
)
from watcher.status import State, status_path_for


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

class FakeFFmpegRunner:
    """Records invocations and writes a stub output file."""

    def __init__(self, returncode: int = 0, stderr: str = "") -> None:
        self.returncode = returncode
        self.stderr = stderr
        self.calls: List[List[str]] = []

    def __call__(self, cmd):
        self.calls.append(list(cmd))
        output = Path(cmd[-1])
        if self.returncode == 0:
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(b"\x00")
        return subprocess.CompletedProcess(
            args=cmd, returncode=self.returncode,
            stdout="", stderr=self.stderr,
        )


def _populate_eingang(eingang: Path, folders_with_counts: dict) -> None:
    eingang.mkdir(parents=True, exist_ok=True)
    for name, count in folders_with_counts.items():
        folder = eingang / name
        folder.mkdir()
        for i in range(1, count + 1):
            make_mp4(folder, f"src_{i:03d}.mp4")


# ---------------------------------------------------------------------------
# detect_folders
# ---------------------------------------------------------------------------

def test_detect_folders_returns_sorted_dirs_only(tmp_path: Path) -> None:
    eingang = tmp_path / "eingang"
    eingang.mkdir()
    (eingang / "ET05").mkdir()
    (eingang / "ET03").mkdir()
    make_mp4(eingang, "stray.mp4")

    folders = detect_folders(eingang)
    assert [f.name for f in folders] == ["ET03", "ET05"]


def test_detect_folders_ignores_folders_of_the_nas(tmp_path: Path) -> None:
    for name in ("@eaDir", "#recycle", ".tmp", "ET01", "Tisch 1"):
        (tmp_path / name).mkdir()
    assert [f.name for f in detect_folders(tmp_path)] == ["ET01", "Tisch 1"]


def test_detect_folders_missing_dir(tmp_path: Path) -> None:
    assert detect_folders(tmp_path / "missing") == []


# ---------------------------------------------------------------------------
# Full happy-path run
# ---------------------------------------------------------------------------

def test_run_pipeline_happy_path(monkeypatch, doppel_config_path: Path) -> None:
    cfg = load_config(doppel_config_path)
    _populate_eingang(cfg.paths.eingang, {"ET03": 5, "ET04": 3})

    runner = FakeFFmpegRunner(returncode=0)
    # Patch the default ffmpeg invocation
    from pipeline import merge_ffmpeg
    monkeypatch.setattr(merge_ffmpeg, "_default_runner", runner)

    writer = run_pipeline(cfg)
    s = writer.status

    assert s.state == State.DONE
    assert s.error is None
    assert sorted(s.folders_detected) == ["ET03", "ET04"]
    assert sorted(s.folders_processed) == ["ET03", "ET04"]
    assert len(s.output_files) == 2
    # Output files must follow the briefing schema
    # Non-split folder (5 mp4s) -> no auto Part suffix.
    assert any("T03 Seetal Doppel.mp4" in name for name in s.output_files)
    assert any("T04 Seetal Doppel.mp4" in name for name in s.output_files)
    # Eingang must be empty after the move step
    assert detect_folders(cfg.paths.eingang) == []
    # Status file was persisted
    assert status_path_for(cfg).is_file()


def test_run_pipeline_no_folders_keeps_idle(doppel_config_path: Path) -> None:
    cfg = load_config(doppel_config_path)
    cfg.paths.eingang.mkdir(parents=True)

    writer = run_pipeline(cfg)
    s = writer.status

    assert s.state == State.IDLE
    assert s.folders_detected == []
    assert s.error is None


def test_run_pipeline_disabled_raises(doppel_config_path: Path) -> None:
    cfg = load_config(doppel_config_path)
    cfg.enabled = False
    with pytest.raises(PipelineRunError):
        run_pipeline(cfg)


def test_run_pipeline_ffmpeg_failure_marks_error(
    monkeypatch, doppel_config_path: Path,
) -> None:
    cfg = load_config(doppel_config_path)
    _populate_eingang(cfg.paths.eingang, {"ET03": 2})

    failing = FakeFFmpegRunner(returncode=1, stderr="boom")
    from pipeline import merge_ffmpeg
    monkeypatch.setattr(merge_ffmpeg, "_default_runner", failing)

    writer = run_pipeline(cfg)
    s = writer.status

    assert s.state == State.ERROR
    assert s.error is not None
    assert "ET03" in s.error or "1 of 1" in s.error


def test_run_pipeline_splits_oversize_folder(
    monkeypatch, doppel_config_path: Path,
) -> None:
    cfg = load_config(doppel_config_path)
    # 50 mp4s in a single ET-folder -> must split into 3 (24, 24, 2)
    _populate_eingang(cfg.paths.eingang, {"ET03": 50})

    runner = FakeFFmpegRunner(returncode=0)
    from pipeline import merge_ffmpeg
    monkeypatch.setattr(merge_ffmpeg, "_default_runner", runner)

    writer = run_pipeline(cfg)
    s = writer.status

    assert s.state == State.DONE
    assert sorted(s.folders_processed) == ["ET03_1", "ET03_2", "ET03_3"]
    assert len(s.output_files) == 3
    # Each merge must have a video_*.mp4 list - one ffmpeg call per resulting folder
    assert len(runner.calls) == 3


def test_concurrent_run_for_same_discipline_is_rejected(
    monkeypatch, doppel_config_path: Path,
) -> None:
    """A second invocation while the lock is held must raise immediately."""
    cfg = load_config(doppel_config_path)
    _populate_eingang(cfg.paths.eingang, {"ET03": 1})

    from watcher import pipeline_runner
    lock = pipeline_runner._lock_for(cfg)
    assert lock.acquire(blocking=False)
    try:
        with pytest.raises(PipelineRunError):
            run_pipeline(cfg)
    finally:
        lock.release()


# ---------------------------------------------------------------------------
# One card after the other (work/ keeps the originals until tiering)
# ---------------------------------------------------------------------------

def _runs(cfg) -> List[tuple]:
    from db import open_db
    from db.runs import list_runs
    runs = list_runs(open_db(cfg.source_path.parent / "runs.db"))
    return sorted((r.id, r.folder_name, r.state) for r in runs)


def _names_and_states(cfg) -> List[tuple]:
    return [(name, state) for _, name, state in _runs(cfg)]


def _use_ffmpeg(monkeypatch, runner) -> None:
    from pipeline import merge_ffmpeg
    monkeypatch.setattr(merge_ffmpeg, "_default_runner", runner)


def test_new_card_does_not_merge_earlier_cards_again(
    monkeypatch, doppel_config_path: Path,
) -> None:
    cfg = load_config(doppel_config_path)
    ffmpeg = FakeFFmpegRunner()
    _use_ffmpeg(monkeypatch, ffmpeg)
    _populate_eingang(cfg.paths.eingang, {"ET01": 27})
    run_pipeline(cfg)
    ffmpeg.calls.clear()

    _populate_eingang(cfg.paths.eingang, {"ET02": 2})
    s = run_pipeline(cfg).status

    assert s.state == State.DONE
    assert s.folders_processed == ["ET02"]
    assert len(ffmpeg.calls) == 1
    assert _names_and_states(cfg) == [
        ("ET01_1", "done"), ("ET01_2", "done"), ("ET02", "done"),
    ]


def test_broken_card_does_not_fail_the_next_card(
    monkeypatch, doppel_config_path: Path,
) -> None:
    cfg = load_config(doppel_config_path)
    _use_ffmpeg(monkeypatch, FakeFFmpegRunner(returncode=1))
    _populate_eingang(cfg.paths.eingang, {"ET01": 1})
    assert run_pipeline(cfg).status.state == State.ERROR

    _use_ffmpeg(monkeypatch, FakeFFmpegRunner())
    _populate_eingang(cfg.paths.eingang, {"ET02": 1})
    s = run_pipeline(cfg).status

    assert s.state == State.DONE
    assert _names_and_states(cfg) == [("ET01", "error"), ("ET02", "done")]
    # Kept for the restart button.
    assert (cfg.paths.work / "ET01" / "video_001.mp4").is_file()


def test_interrupted_card_is_picked_up_with_the_next_one(
    monkeypatch, doppel_config_path: Path,
) -> None:
    """A container stop in the middle of a merge must not lose the card."""
    from watcher import pipeline_runner

    class Killed(BaseException):
        pass

    def die(*args, **kwargs):
        raise Killed

    cfg = load_config(doppel_config_path)
    _populate_eingang(cfg.paths.eingang, {"ET01": 27})
    with monkeypatch.context() as m:
        m.setattr(pipeline_runner, "merge_all", die)
        with pytest.raises(Killed):
            run_pipeline(cfg)
    assert _names_and_states(cfg) == [
        ("ET01_1", "running"), ("ET01_2", "running")]

    _use_ffmpeg(monkeypatch, FakeFFmpegRunner())
    _populate_eingang(cfg.paths.eingang, {"ET02": 1})
    s = run_pipeline(cfg).status
    assert sorted(s.folders_processed) == ["ET01_1", "ET01_2", "ET02"]


def test_card_that_never_got_a_run_is_picked_up(
    monkeypatch, doppel_config_path: Path,
) -> None:
    """Stopped after the move, before the split: still unsplit in work."""
    cfg = load_config(doppel_config_path)
    _use_ffmpeg(monkeypatch, FakeFFmpegRunner())
    _populate_eingang(cfg.paths.work, {"ET01": 27, "@eaDir": 1})
    _populate_eingang(cfg.paths.eingang, {"ET02": 1})

    s = run_pipeline(cfg).status

    assert s.state == State.DONE
    assert sorted(s.folders_processed) == ["ET01_1", "ET01_2", "ET02"]


def test_changing_the_tournament_does_not_merge_old_cards_again(
    monkeypatch, doppel_config_path: Path,
) -> None:
    from db import create_tournament, open_db, set_active_tournament
    cfg = load_config(doppel_config_path)
    _use_ffmpeg(monkeypatch, FakeFFmpegRunner())
    _populate_eingang(cfg.paths.eingang, {"ET01": 1})
    run_pipeline(cfg)

    conn = open_db(cfg.source_path.parent / "runs.db")
    t = create_tournament(conn, name="Next", date="2027-01-01")
    set_active_tournament(conn, "Doppel", t.id)
    _populate_eingang(cfg.paths.eingang, {"ET02": 1})
    assert run_pipeline(cfg).status.folders_processed == ["ET02"]


def test_more_clips_for_a_table_merge_that_table_again(
    monkeypatch, doppel_config_path: Path,
) -> None:
    cfg = load_config(doppel_config_path)
    _use_ffmpeg(monkeypatch, FakeFFmpegRunner())
    _populate_eingang(cfg.paths.eingang, {"ET01": 2, "ET02": 1})
    run_pipeline(cfg)
    _populate_eingang(cfg.paths.eingang, {"ET01": 1})

    s = run_pipeline(cfg).status

    assert s.folders_processed == ["ET01"]
    assert len(list((cfg.paths.work / "ET01").glob("video_*.mp4"))) == 3


def test_card_that_cannot_be_prepared_does_not_block_the_others(
    monkeypatch, doppel_config_path: Path,
) -> None:
    """Second oversize card for a table: ET01_1 is taken already."""
    cfg = load_config(doppel_config_path)
    _use_ffmpeg(monkeypatch, FakeFFmpegRunner())
    _populate_eingang(cfg.paths.eingang, {"ET01": 27})
    run_pipeline(cfg)

    _populate_eingang(cfg.paths.eingang, {"ET01": 27, "ET02": 1})
    s = run_pipeline(cfg).status
    assert s.state == State.ERROR and "ET01" in s.error
    assert _names_and_states(cfg)[2:] == [("ET01", "error"), ("ET02", "done")]
    assert len(list((cfg.paths.work / "ET01").glob("*.mp4"))) == 27

    _populate_eingang(cfg.paths.eingang, {"ET03": 1})
    assert run_pipeline(cfg).status.state == State.DONE
