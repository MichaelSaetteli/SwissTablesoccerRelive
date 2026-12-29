"""Upload box: the whole ingest loop against fake cards and a fake SSD.

These tests are the operator's situations: cards before the SSD, pulled too
early, plugged in twice, power cut, unknown name, damaged file.
"""

from __future__ import annotations

import json
import shutil
import threading

import pytest

import upload_box.copier as copier
import upload_box.service as service_module
from tests.box_helpers import (
    FakeClock,
    FakeHardware,
    copied_files,
    make_service,
    phases,
    remove_ssd_content,
    settle,
    wait_until,
    write_video,
)


@pytest.fixture
def hw(tmp_path):
    return FakeHardware(tmp_path)


@pytest.fixture
def start(hw):
    """Start (and restart) the box; all instances are stopped at the end."""
    running = []

    def _start(**kw):
        service = make_service(hw, **kw)
        running.append(service)
        return service

    yield _start
    for service in running:
        service.stop()


@pytest.fixture
def copies(monkeypatch):
    """Record every file that is really read from a card."""
    seen = []
    real = copier._copy_file

    def recording(source, target, file, on_bytes, should_stop):
        seen.append(file.rel)
        return real(source, target, file, on_bytes, should_stop)

    monkeypatch.setattr(copier, "_copy_file", recording)
    return seen


def only_card(service):
    (card,) = service.snapshot().cards
    return card


def test_card_is_copied_verified_and_released(hw, start) -> None:
    hw.make_card("a")
    hw.insert("a", label="DT07")
    box = start()
    settle(box)

    card = only_card(box)
    assert card.phase == "safe" and card.safe_to_remove
    assert (card.discipline, card.table) == ("Doppel", "ET07")
    assert (card.done_files, card.total_files) == (2, 2)
    assert card.done_bytes == card.total_bytes == 3000
    assert copied_files(hw) == {
        "DT07_vol-ID-a_1:DCIM/100PANA/0001.MP4": b"a" * 1000,
        "DT07_vol-ID-a_1:DCIM/100PANA/0002.MP4": b"b" * 2000,
    }
    assert not list(hw.ssd.rglob("*.partial"))


def test_many_cards_respect_the_parallel_limit(hw, start, monkeypatch) -> None:
    for n in range(1, 9):
        hw.make_card(f"c{n}")
        hw.insert(f"c{n}", label=f"ET{n:02d}", slot=f"sd{n}")
    now = peak = 0
    lock = threading.Lock()
    both = threading.Event()
    real = service_module.copy_job

    def counting(*args, **kw):
        nonlocal now, peak
        with lock:
            now += 1
            peak = max(peak, now)
            if now == 2:
                both.set()
        both.wait(5)
        try:
            return real(*args, **kw)
        finally:
            with lock:
                now -= 1

    monkeypatch.setattr(service_module, "copy_job", counting)
    box = start(max_parallel_cards=2)
    settle(box)
    assert peak == 2
    assert set(phases(box).values()) == {"safe"}
    assert len(phases(box)) == 8


def test_cards_before_ssd(hw, start) -> None:
    hw.ssd_present = False
    hw.make_card("a")
    hw.insert("a", label="ET01")
    box = start()
    settle(box)
    assert not box.snapshot().storage_ok
    assert phases(box) == {"ET01": "waiting"}
    assert not (hw.ssd / "cards").exists()  # nothing lands on the system card

    hw.ssd_present = True
    settle(box)
    assert phases(box) == {"ET01": "safe"}


def test_same_card_is_never_copied_twice(hw, start, copies) -> None:
    hw.make_card("a")
    hw.insert("a", label="ET01")
    box = start()
    settle(box)
    hw.pull()
    for _ in range(3):
        settle(box)
    hw.insert("a", label="ET01", slot="sdx1")  # another slot
    settle(box)
    assert only_card(box).message == "Schon eingelesen, darf raus"

    again = start()  # and after a restart
    settle(again)
    assert only_card(again).phase == "safe"
    assert len(copies) == 2


def test_card_stays_known_after_its_videos_left_the_ssd(hw, start, copies) -> None:
    hw.make_card("a")
    hw.insert("a", label="ET01")
    box = start()
    settle(box)
    for files in (hw.ssd / "cards").glob("*/files"):
        shutil.rmtree(files)  # what package 2 does after the upload
    again = start()
    settle(again)
    assert only_card(again).phase == "safe"
    assert len(copies) == 2


def test_new_recordings_on_a_known_card_are_added(hw, start) -> None:
    root = hw.make_card("a")
    hw.insert("a", label="ET01")
    box = start()
    settle(box)
    write_video(root, "DCIM/100PANA/0003.MP4", b"c" * 10)
    again = start()
    settle(again)
    new = [k for k in copied_files(hw) if "_2:" in k]
    assert new == ["ET01_vol-ID-a_2:DCIM/100PANA/0003.MP4"]


def test_pulled_card_resumes_where_it_was(hw, start, copies, monkeypatch) -> None:
    hw.make_card("a")
    hw.insert("a", label="ET01")
    box = start()
    recording = copier._copy_file
    pulled = []

    def pull_during_second(source, target, file, on_bytes, should_stop):
        if file.rel.endswith("0002.MP4") and not pulled:
            pulled.append(1)
            hw.pull()
            raise copier.SourceError("no medium")
        return recording(source, target, file, on_bytes, should_stop)

    monkeypatch.setattr(copier, "_copy_file", pull_during_second)
    settle(box)
    assert not only_card(box).safe_to_remove
    for _ in range(3):
        settle(box)
    card = only_card(box)
    assert card.phase == "interrupted" and not card.present
    assert (card.done_files, card.total_files) == (1, 2)

    hw.insert("a", label="ET01")
    settle(box)
    assert only_card(box).phase == "safe"
    assert copies == ["DCIM/100PANA/0001.MP4", "DCIM/100PANA/0002.MP4"]


def test_quick_replug_never_runs_two_workers_on_one_card(
    hw, start, monkeypatch,
) -> None:
    hw.make_card("a")
    hw.insert("a", label="ET01")
    entered, leave = [], threading.Event()
    real = service_module.copy_job

    def slow(*args, **kw):
        entered.append(1)
        leave.wait(10)
        return real(*args, **kw)

    monkeypatch.setattr(service_module, "copy_job", slow)
    box = start()
    box.tick()
    wait_until(lambda: entered)
    hw.pull()
    for _ in range(3):
        box.tick()
    hw.insert("a", label="ET01")
    box.tick()
    assert len(entered) == 1  # the old worker has not let go yet
    leave.set()
    wait_until(lambda: not box._active)
    settle(box)
    assert only_card(box).phase == "safe"


def test_lost_mount_is_not_an_empty_card(hw, start) -> None:
    hw.make_card("a", files={})
    hw.insert("a", label="ET01")
    box = start()
    settle(box)
    assert phases(box) == {"ET01": "empty"}

    hw.make_card("b", files={})
    hw.insert("b", label="ET02", slot="sdb1")
    hw.mount = lambda card: (hw.mounted.discard(hw.tmp / "media" / "b"),
                             hw.tmp / "media" / "b")[1]
    settle(box)
    assert phases(box)["ET02"] == "waiting"


def test_power_cut_between_rename_and_record(hw, start, copies) -> None:
    hw.make_card("a")
    hw.insert("a", label="ET01")
    settle(start())
    record = hw.ssd / "cards" / "ET01_vol-ID-a_1" / "job.json"
    raw = json.loads(record.read_text(encoding="utf-8"))
    raw["state"], raw["verified_at"] = "copying", None
    for file in raw["files"]:
        file["done"] = False
    record.write_text(json.dumps(raw), encoding="utf-8")
    second = record.parent / "files/DCIM/100PANA/0002.MP4"
    second.rename(second.with_name("0002.MP4.partial"))
    copies.clear()

    box = start()
    settle(box)
    assert only_card(box).phase == "safe"
    assert copies == ["DCIM/100PANA/0002.MP4"]  # the finished file is kept
    assert not list(hw.ssd.rglob("*.partial"))


def test_damaged_record_affects_only_its_own_card(hw, start, copies) -> None:
    for name, label, slot in (("a", "ET01", "sda1"), ("b", "ET02", "sdb1")):
        hw.make_card(name)
        hw.insert(name, label=label, slot=slot)
    settle(start())
    copies.clear()
    (hw.ssd / "cards" / "ET01_vol-ID-a_1" / "job.json").write_text("{half")
    box = start()
    settle(box)
    assert phases(box) == {"ET01": "safe", "ET02": "safe"}
    assert len(copies) == 2  # only ET01 again, into a new folder
    assert (hw.ssd / "cards" / "ET01_vol-ID-a_2").is_dir()


def test_unknown_name_is_copied_and_reported(hw, start) -> None:
    hw.make_card("a")
    hw.insert("a", label="SANDISK32")
    box = start()
    settle(box)
    card = only_card(box)
    assert card.phase == "safe" and card.needs_assignment
    assert len(copied_files(hw)) == 2
    (job,) = box.store.all()
    assert job.needs_assignment


def test_renaming_an_unknown_card_assigns_it(hw, start, copies) -> None:
    hw.make_card("a")
    hw.insert("a", label="NO NAME")
    settle(start())
    hw.insert("a", label="ET05")
    box = start()
    settle(box)
    (job,) = box.store.all()
    assert (job.discipline, job.table) == ("Einzel", "ET05")
    assert len(copies) == 2


def test_two_cards_with_the_same_name_stay_apart(hw, start) -> None:
    for name, slot in (("a", "sda1"), ("b", "sdb1")):
        hw.make_card(name)
        hw.insert(name, label="ET01", slot=slot)
    box = start()
    settle(box)
    assert len(box.snapshot().cards) == 2
    assert len(copied_files(hw)) == 4


def test_swapped_card_in_the_same_slot(hw, start) -> None:
    hw.make_card("a")
    hw.make_card("b")
    hw.insert("a", label="ET01")
    box = start()
    settle(box)
    hw.pull()
    hw.insert("b", label="ET02")  # swapped between two polls
    settle(box)
    cards = {c.label: (c.present, c.phase) for c in box.snapshot().cards}
    assert cards == {"ET01": (False, "safe"), "ET02": (True, "safe")}


def test_one_bad_file_does_not_hold_up_the_others(hw, start, monkeypatch) -> None:
    hw.make_card("a")
    hw.insert("a", label="ET01")
    real = copier._copy_file

    def bad_sector(source, target, file, on_bytes, should_stop):
        if file.rel.endswith("0001.MP4"):
            raise copier.SourceError("I/O error")
        return real(source, target, file, on_bytes, should_stop)

    monkeypatch.setattr(copier, "_copy_file", bad_sector)
    clock = FakeClock()
    box = start(clock=clock)
    for _ in range(5):
        settle(box)
        clock.now += 60
    card = only_card(box)
    assert card.phase == "error" and not card.safe_to_remove
    assert "0001.MP4" in card.message
    assert card.done_files == 1
    assert list(copied_files(hw)) == ["ET01_vol-ID-a_1:DCIM/100PANA/0002.MP4"]


def test_retry_waits_and_does_not_hammer(hw, start, copies) -> None:
    hw.make_card("a")
    hw.insert("a", label="ET01")
    clock = FakeClock()
    box = start(clock=clock)
    calls = []
    hw.mount = lambda card: calls.append(1) or (_ for _ in ()).throw(OSError("x"))
    settle(box)
    settle(box)
    assert len(calls) == 1
    clock.now += 6
    settle(box)
    assert len(calls) == 2


def test_ssd_too_small(hw, start) -> None:
    hw.make_card("a")
    hw.insert("a", label="ET01")
    box = start(min_free_gb=10**9)
    settle(box)
    card = only_card(box)
    assert card.phase == "waiting" and "Platz" in card.message
    assert copied_files(hw) == {}


def test_ssd_failure_is_not_blamed_on_the_card(hw, start, monkeypatch) -> None:
    hw.make_card("a")
    hw.insert("a", label="ET01")
    clock = FakeClock()
    box = start(clock=clock)
    real = copier.os.fsync

    def broken(fd):
        raise OSError(5, "I/O error")

    monkeypatch.setattr(copier.os, "fsync", broken)
    for _ in range(5):
        settle(box)
        clock.now += 60
    assert only_card(box).phase == "waiting"
    assert "SSD" in only_card(box).message
    monkeypatch.setattr(copier.os, "fsync", real)
    settle(box)
    assert only_card(box).phase == "safe"


def test_other_ssd_makes_the_card_prove_itself_again(hw, start) -> None:
    hw.make_card("a")
    hw.insert("a", label="ET01")
    box = start()
    settle(box)
    hw.ssd_present = False
    settle(box)
    remove_ssd_content(hw)
    hw.ssd_present = True
    settle(box)
    assert phases(box) == {"ET01": "safe"}
    assert len(copied_files(hw)) == 2


def test_ssd_unplugged_while_copying_leaves_no_trace_on_the_system_card(
    hw, start, monkeypatch,
) -> None:
    hw.make_card("a")
    hw.insert("a", label="ET01")
    real = service_module.copy_job

    def unplug_first(*args, **kw):
        hw.ssd_present = False
        remove_ssd_content(hw)  # the empty mount point on the system card
        return real(*args, **kw)

    monkeypatch.setattr(service_module, "copy_job", unplug_first)
    box = start()
    settle(box)
    settle(box)
    assert phases(box) == {"ET01": "waiting"}
    assert list(hw.ssd.iterdir()) == []


def test_open_job_ends_when_its_videos_were_deleted(hw, start, monkeypatch) -> None:
    root = hw.make_card("a")
    hw.insert("a", label="ET01")
    settle(start())
    new = write_video(root, "DCIM/100PANA/0003.MP4", b"c")

    def unreadable(*args):
        raise copier.SourceError("I/O error")

    monkeypatch.setattr(copier, "_copy_file", unreadable)
    settle(start())
    new.unlink()
    box = start()
    settle(box)
    assert only_card(box).phase == "safe"
    hw.pull()
    for _ in range(3):
        settle(box)
    assert only_card(box).phase == "safe"


def test_failed_device_listing_keeps_everything(hw, start) -> None:
    hw.make_card("a")
    hw.insert("a", label="ET01")
    box = start()
    settle(box)
    hw.lsblk_broken = True
    for _ in range(6):
        settle(box)
    assert only_card(box).present


def test_short_read_never_counts_as_done(hw, start, monkeypatch) -> None:
    hw.make_card("a")
    hw.insert("a", label="ET01")
    real = service_module.list_videos

    def too_big(root):
        return [type(f)(f.rel, f.size + 1, f.mtime_ns) for f in real(root)]

    monkeypatch.setattr(service_module, "list_videos", too_big)
    box = start()
    settle(box)
    assert not only_card(box).safe_to_remove
    assert copied_files(hw) == {}


def test_verification_catches_a_file_missing_on_the_ssd(hw, start, monkeypatch) -> None:
    hw.make_card("a")
    hw.insert("a", label="ET01")
    clock = FakeClock()
    box = start(clock=clock)
    real = service_module.copy_job
    lost = []

    def lose_one(store, job, root, **kw):
        real(store, job, root, **kw)
        if not lost:
            lost.append(store.path_of(job, job.files[0]))
            lost[0].unlink()

    monkeypatch.setattr(service_module, "copy_job", lose_one)
    settle(box)
    assert not only_card(box).safe_to_remove
    assert "Prüfung fehlgeschlagen" in only_card(box).message
    clock.now += 60
    settle(box)
    assert only_card(box).phase == "safe"
    assert len(copied_files(hw)) == 2


def test_card_changed_before_it_was_complete(hw, start, monkeypatch) -> None:
    root = hw.make_card("a")
    hw.insert("a", label="ET01")
    real = copier._copy_file

    def only_first(source, target, file, on_bytes, should_stop):
        if file.rel.endswith("0002.MP4"):
            raise copier.SourceError("pulled")
        return real(source, target, file, on_bytes, should_stop)

    monkeypatch.setattr(copier, "_copy_file", only_first)
    settle(start())
    monkeypatch.setattr(copier, "_copy_file", real)
    write_video(root, "DCIM/100PANA/0001.MP4", b"NEW")  # recorded over it

    box = start()
    settle(box)
    assert only_card(box).phase == "safe"
    files = copied_files(hw)
    assert files["ET01_vol-ID-a_1:DCIM/100PANA/0001.MP4"] == b"a" * 1000
    assert files["ET01_vol-ID-a_2:DCIM/100PANA/0001.MP4"] == b"NEW"
    assert files["ET01_vol-ID-a_2:DCIM/100PANA/0002.MP4"] == b"b" * 2000


def test_stop_interrupts_a_running_copy(hw, start, monkeypatch) -> None:
    hw.make_card("a", files={"DCIM/100PANA/0001.MP4": b"x" * 5000})
    hw.insert("a", label="ET01")
    monkeypatch.setattr(copier, "_BLOCK", 1)
    box = start()
    box.tick()
    wait_until(lambda: only_card(box).done_bytes > 0)
    box.stop()
    assert not only_card(box).safe_to_remove
    assert copied_files(hw) == {}

    monkeypatch.undo()
    again = start()
    settle(again)
    assert only_card(again).phase == "safe"
