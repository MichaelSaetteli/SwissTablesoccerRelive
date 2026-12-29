"""Tests for watcher.folder_watcher (event-driven rev).

We never spin up a real watchdog observer here. The two seams under
test are:

  * ``check_and_trigger`` - the public method that decides whether to
    invoke the runner, given the current eingang contents.
  * ``_on_event`` - the watchdog event hook, exercised through a
    ``FakeTimer`` so we can verify scheduling/rescheduling without
    actually waiting for ``quiet_seconds`` to pass.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Callable, List

from pipeline.config_loader import load_config
from tests.conftest import make_mp4
from watcher.folder_watcher import FolderWatcher
from watcher.status import StatusWriter, status_path_for


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------

class FakeTimer:
    """Drop-in for ``threading.Timer`` that does not actually wait.

    Tests call ``fire()`` to simulate the timer expiring, so the assert
    can run synchronously without sleeping ``quiet_seconds``.
    """

    instances: List["FakeTimer"] = []

    def __init__(self, seconds: float, fn: Callable[[], None]) -> None:
        self.seconds = seconds
        self.fn = fn
        self.cancelled = False
        self.started = False
        self.daemon = True
        FakeTimer.instances.append(self)

    def start(self) -> None:
        self.started = True

    def cancel(self) -> None:
        self.cancelled = True

    def fire(self) -> None:
        if not self.cancelled:
            self.fn()


def _fake_factory(seconds: float, fn: Callable[[], None]) -> FakeTimer:
    return FakeTimer(seconds, fn)


class StubRunner:
    """Records every call. Mimics pipeline_runner.run_pipeline signature."""

    def __init__(self, raise_exc: Exception | None = None) -> None:
        self.calls: List[str] = []
        self.raise_exc = raise_exc

    def __call__(self, config):
        self.calls.append(config.discipline)
        if self.raise_exc is not None:
            raise self.raise_exc
        return StatusWriter(status_path_for(config), config.discipline)


def _build_watcher(config_path: Path, *, runner: StubRunner) -> tuple:
    cfg = load_config(config_path)
    FakeTimer.instances = []
    watcher = FolderWatcher(
        cfg,
        quiet_seconds=10.0,
        runner=runner,
        timer_factory=_fake_factory,
    )
    return watcher, cfg


# ---------------------------------------------------------------------------
# check_and_trigger
# ---------------------------------------------------------------------------

def test_check_and_trigger_skips_when_eingang_empty(
    doppel_config_path: Path,
) -> None:
    runner = StubRunner()
    watcher, cfg = _build_watcher(doppel_config_path, runner=runner)
    cfg.paths.eingang.mkdir(parents=True)

    assert watcher.check_and_trigger() is False
    assert runner.calls == []


def test_check_and_trigger_fires_when_folders_present(
    doppel_config_path: Path,
) -> None:
    runner = StubRunner()
    watcher, cfg = _build_watcher(doppel_config_path, runner=runner)
    cfg.paths.eingang.mkdir(parents=True)
    (cfg.paths.eingang / "ET03").mkdir()
    make_mp4(cfg.paths.eingang / "ET03", "video.mp4")

    assert watcher.check_and_trigger() is True
    assert runner.calls == ["Doppel"]


def test_check_and_trigger_swallows_run_error(doppel_config_path: Path) -> None:
    """Run errors must not crash the watcher loop."""
    from watcher.pipeline_runner import PipelineRunError

    runner = StubRunner(raise_exc=PipelineRunError("already running"))
    watcher, cfg = _build_watcher(doppel_config_path, runner=runner)
    cfg.paths.eingang.mkdir(parents=True)
    (cfg.paths.eingang / "ET03").mkdir()
    make_mp4(cfg.paths.eingang / "ET03", "v.mp4")

    fired = watcher.check_and_trigger()
    assert fired is False  # raised + swallowed
    assert runner.calls == ["Doppel"]
    assert any("skipped" in line.lower() for line in watcher._writer.status.log_tail)


# ---------------------------------------------------------------------------
# _on_event scheduling
# ---------------------------------------------------------------------------

def test_on_event_schedules_timer(doppel_config_path: Path) -> None:
    runner = StubRunner()
    watcher, cfg = _build_watcher(doppel_config_path, runner=runner)
    cfg.paths.eingang.mkdir(parents=True)

    watcher._on_event()
    timers = FakeTimer.instances
    assert len(timers) == 1
    assert timers[0].seconds == 10.0
    assert timers[0].started is True
    assert timers[0].cancelled is False


def test_on_event_cancels_pending_timer_and_reschedules(
    doppel_config_path: Path,
) -> None:
    """A second event must cancel the in-flight timer and start a new one."""
    runner = StubRunner()
    watcher, cfg = _build_watcher(doppel_config_path, runner=runner)
    cfg.paths.eingang.mkdir(parents=True)

    watcher._on_event()
    watcher._on_event()
    watcher._on_event()

    assert len(FakeTimer.instances) == 3
    # The first two were cancelled, the third is the live one.
    assert FakeTimer.instances[0].cancelled is True
    assert FakeTimer.instances[1].cancelled is True
    assert FakeTimer.instances[2].cancelled is False


def test_timer_fire_triggers_pipeline(doppel_config_path: Path) -> None:
    """When the timer expires it must (eventually) invoke the runner."""
    runner = StubRunner()
    watcher, cfg = _build_watcher(doppel_config_path, runner=runner)
    cfg.paths.eingang.mkdir(parents=True)
    (cfg.paths.eingang / "ET03").mkdir()
    make_mp4(cfg.paths.eingang / "ET03", "v.mp4")

    watcher._on_event()
    # FakeTimer.fire() calls _fire_deferred_check, which spawns a daemon
    # thread. Wait briefly for it to complete.
    FakeTimer.instances[-1].fire()
    for _ in range(40):
        if runner.calls:
            break
        threading.Event().wait(0.05)
    assert runner.calls == ["Doppel"]


def test_stop_cancels_pending_timer(doppel_config_path: Path) -> None:
    runner = StubRunner()
    watcher, cfg = _build_watcher(doppel_config_path, runner=runner)
    cfg.paths.eingang.mkdir(parents=True)

    watcher._on_event()
    pending = FakeTimer.instances[-1]
    assert pending.cancelled is False

    # stop() with no observer set is fine (we never started watchdog).
    watcher.stop()
    assert pending.cancelled is True
    # Subsequent events are ignored.
    watcher._on_event()
    assert len(FakeTimer.instances) == 1


# ---------------------------------------------------------------------------
# Cards that arrive while the pipeline cannot start
# ---------------------------------------------------------------------------

def _watcher_with_card(config_path: Path, runner) -> tuple:
    watcher, cfg = _build_watcher(config_path, runner=runner)
    cfg.paths.eingang.mkdir(parents=True)
    (cfg.paths.eingang / "ET04").mkdir()
    make_mp4(cfg.paths.eingang / "ET04", "v.mp4")
    return watcher, cfg


def test_card_waits_for_the_running_pipeline(doppel_config_path: Path) -> None:
    from watcher.pipeline_runner import PipelineNotReadyError

    runner = StubRunner(raise_exc=PipelineNotReadyError("already running"))
    watcher, _ = _watcher_with_card(doppel_config_path, runner)

    assert watcher.check_and_trigger() is False
    assert [t.started for t in FakeTimer.instances] == [True]

    runner.raise_exc = None
    assert watcher.check_and_trigger() is True
    assert len(FakeTimer.instances) == 1


def test_waiting_leaves_the_status_of_the_running_card_alone(
    doppel_config_path: Path,
) -> None:
    from watcher import pipeline_runner
    from watcher.status import State, read_status

    watcher, cfg = _watcher_with_card(
        doppel_config_path, pipeline_runner.run_pipeline)
    StatusWriter(status_path_for(cfg), "Doppel").update(state=State.MERGING)

    lock = pipeline_runner._lock_for(cfg)
    assert lock.acquire(blocking=False)
    try:
        assert watcher.check_and_trigger() is False
    finally:
        lock.release()
    assert read_status(status_path_for(cfg)).state == State.MERGING
    assert len(FakeTimer.instances) == 1


def test_card_waits_while_paused(doppel_config_path: Path) -> None:
    from db import open_db, set_paused
    from watcher.pipeline_runner import run_pipeline

    watcher, cfg = _watcher_with_card(doppel_config_path, run_pipeline)
    set_paused(open_db(cfg.source_path.parent / "runs.db"), "Doppel", True)

    assert watcher.check_and_trigger() is False
    assert len(FakeTimer.instances) == 1


def test_real_error_is_not_retried_and_stays_visible(
    monkeypatch, doppel_config_path: Path,
) -> None:
    from watcher import pipeline_runner
    from watcher.status import State, read_status

    def no_space(folders, output_dir):
        raise pipeline_runner.PipelineRunError("Not enough free space")

    monkeypatch.setattr(pipeline_runner, "check_disk_space", no_space)
    watcher, cfg = _watcher_with_card(
        doppel_config_path, pipeline_runner.run_pipeline)

    assert watcher.check_and_trigger() is False
    assert FakeTimer.instances == []
    status = read_status(status_path_for(cfg))
    assert status.state == State.ERROR
    assert "free space" in status.error


def test_start_picks_up_a_card_that_is_already_there(
    doppel_config_path: Path,
) -> None:
    watcher, _ = _watcher_with_card(doppel_config_path, StubRunner())
    watcher.start()
    try:
        assert FakeTimer.instances and FakeTimer.instances[-1].started
    finally:
        watcher.stop()
