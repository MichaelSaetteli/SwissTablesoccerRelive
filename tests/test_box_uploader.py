"""Upload box: queue and transfer against the REAL server code over HTTP.

The Flask app runs in waitress on localhost, so the streamed multipart
requests, the login and every state change are the real thing.
"""

from __future__ import annotations

import json
import shutil
import threading
import time
import tracemalloc

import pytest
from waitress.server import create_server

from db import open_db
from db.uploads import list_upload_cards, transition
from tests.box_helpers import (
    T0,
    FakeClock,
    FakeHardware,
    make_service,
    settle,
    wait_until,
    write_video,
)
from tests.client_helpers import (
    TEST_PASS,
    TEST_USER,
    make_app,
    make_configs,
    setup_tournament,
)
from upload_box.config import (
    BoxConfig,
    ConfigError,
    Credentials,
    load_credentials,
)
from upload_box.nas_client import MultipartFile, NasClient, UploadPaused
from upload_box.route import Route
from upload_box.uploader import Uploader, upload_uuid
from upload_client.api_client import ApiError

DAY = 86400
HOME = "192.168.1.20"
PONG = f"pong from nas (100.64.0.1) via {HOME}:41641 in 11ms\n"


class Nas:
    """The real server on a local port, plus a look into its folders."""

    def __init__(self, tmp_path) -> None:
        self.tmp = tmp_path / "nas"
        self.tmp.mkdir()
        self.configs = make_configs(self.tmp)
        self.tournament = setup_tournament(self.configs)
        self.server = create_server(
            make_app(self.configs), host="127.0.0.1", port=0, threads=4)
        self.url = f"http://127.0.0.1:{self.server.effective_port}"
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.server.close()

    def conn(self):
        return open_db(self.tmp / "runs.db")

    def cards(self):
        return list_upload_cards(self.conn())

    def folder(self, discipline: str, table: str):
        return self.tmp / f"eingang_{discipline.lower()}" / table

    def files(self, discipline: str, table: str):
        folder = self.folder(discipline, table)
        return {p.name: p.read_bytes() for p in sorted(folder.glob("*"))}


@pytest.fixture
def nas(tmp_path):
    server = Nas(tmp_path)
    yield server
    server.close()


class Box:
    """Ingest and uploader on fake hardware, driven step by step."""

    def __init__(self, tmp_path, nas) -> None:
        self.hw = FakeHardware(tmp_path)
        self.nas = nas
        self.clock = FakeClock()
        self.client_class = NasClient
        self.at_home = False
        self.urls = []  # one per attempt
        self.restart()

    def restart(self) -> None:
        self.ingest = make_service(self.hw, clock=self.clock)
        self.uploader = Uploader(
            BoxConfig(storage_root=self.hw.ssd, server_url=self.nas.url),
            self.ingest.store,
            credentials=Credentials(TEST_USER, TEST_PASS),
            storage_ok=lambda: self.ingest.storage_ok,
            connect=self.connect,
            route=Route(
                self.nas.url, ping=lambda host: PONG if self.at_home else "",
                answers=lambda url: True, clock=self.clock),
            clock=self.clock,
        )
        settle(self.ingest)

    def connect(self, url, **kw):
        self.urls.append(url)
        # The home address leads to the same server here.
        return self.client_class(url.replace(HOME, "127.0.0.1"), **kw)

    def card(self, medium, label, slot="sda1", files=None):
        root = self.hw.make_card(medium, files)
        self.hw.insert(medium, label=label, slot=slot)
        settle(self.ingest)
        return root

    def view(self, label):
        (job,) = [j for j in self.ingest.store.all() if j.label == label]
        return self.uploader.view(job)


@pytest.fixture
def box(tmp_path, nas):
    made = Box(tmp_path, nas)
    yield made
    made.uploader.stop()
    made.ingest.stop()


def breaking_client(fail_on_file: int, error: Exception):
    """A client whose n-th file transfer dies halfway, once."""
    calls = []

    class Breaking(NasClient):
        def upload_chunk(self, *args, **kw):
            calls.append(kw["relative_name"])
            if len(calls) == fail_on_file:
                raise error
            return super().upload_chunk(*args, **kw)

    return Breaking, calls


def test_verified_card_ends_up_released_in_the_right_folder(box, nas) -> None:
    box.card("a", "DT07")
    assert box.view("DT07").state == "queued"
    assert box.uploader.step()
    assert nas.files("Doppel", "ET07") == {
        "0001.MP4": b"a" * 1000, "0002.MP4": b"b" * 2000}
    (row,) = nas.cards()
    assert (row.state, row.discipline, row.table_name) == ("released", "Doppel", "ET07")
    view = box.view("DT07")
    assert (view.state, view.sent_bytes) == ("done", 3000)
    assert box.uploader.link.ok
    assert not box.uploader.step()  # nothing left

    box.restart()
    assert not box.uploader.step()  # and it stays done


def test_oldest_card_goes_first(box, nas) -> None:
    box.card("b", "ET02", slot="sdb1")
    box.card("a", "ET01", slot="sda1")
    assert [j.label for j in box.uploader.queue()] == ["ET02", "ET01"]


def test_unknown_card_is_never_uploaded(box, nas) -> None:
    box.card("a", "SANDISK32")
    assert not box.uploader.step()
    assert nas.cards() == []
    assert "Kartenname unbekannt" in box.view("SANDISK32").message


def test_network_drop_resumes_with_the_missing_file(box, nas) -> None:
    box.client_class, calls = breaking_client(2, ConnectionError("gone"))
    box.card("a", "ET01")
    box.uploader.step()
    assert not box.uploader.link.ok
    assert box.view("ET01").state == "queued"
    assert not box.uploader.step()  # waits instead of hammering
    box.clock.now += 20
    box.restart()  # even across a power cut
    box.uploader.step()
    assert calls == ["0001.MP4", "0002.MP4", "0002.MP4"]
    assert len(nas.files("Einzel", "ET01")) == 2


def test_lost_home_network_goes_on_through_tailscale(box, nas) -> None:
    box.client_class, calls = breaking_client(2, ConnectionError("gone"))
    box.at_home = True
    box.card("a", "ET01")
    home = nas.url.replace("127.0.0.1", HOME)
    box.uploader.step()
    box.clock.now += 20
    box.uploader.step()
    assert box.urls == [home, nas.url]
    assert calls == ["0001.MP4", "0002.MP4", "0002.MP4"]  # nothing twice
    assert box.view("ET01").state == "done"
    assert nas.files("Einzel", "ET01") == {
        "0001.MP4": b"a" * 1000, "0002.MP4": b"b" * 2000}


def test_back_home_the_rest_goes_directly(box, nas) -> None:
    box.client_class, calls = breaking_client(2, ConnectionError("gone"))
    box.card("a", "ET01")
    box.uploader.step()
    box.at_home = True
    box.clock.now += 20
    box.uploader.step()
    assert box.urls == [nas.url, nas.url.replace("127.0.0.1", HOME)]
    assert calls == ["0001.MP4", "0002.MP4", "0002.MP4"]
    assert box.view("ET01").state == "done"


def test_nas_unreachable_from_the_start(box, nas) -> None:
    box.card("a", "ET01")
    nas.close()
    box.uploader._route = Route("http://127.0.0.1:9", ping=lambda host: "")
    box.uploader.step()
    assert box.uploader.link.ok is False
    assert box.uploader.link.message == "NAS nicht erreichbar"


def test_wrong_password_is_reported_without_showing_it(box, nas) -> None:
    box.card("a", "ET01")
    box.uploader._credentials = Credentials(TEST_USER, "falsch-geheim")
    box.uploader.step()
    assert "Anmeldung" in box.uploader.link.message
    assert "falsch-geheim" not in box.uploader.link.message
    assert "falsch-geheim" not in repr(box.uploader._credentials)


def test_no_active_tournament_holds_only_that_discipline(box, nas) -> None:
    with nas.conn() as conn:
        conn.execute(
            "DELETE FROM active_tournament WHERE discipline = 'Einzel'")
    box.card("a", "ET01", slot="sda1")
    box.card("b", "DT02", slot="sdb1")
    box.uploader.step()
    box.uploader.step()
    assert "Kein aktives Einzel-Turnier" in box.view("ET01").message
    assert box.view("DT02").state == "done"


def test_second_card_for_a_table_waits(box, nas) -> None:
    box.card("a", "ET01", slot="sda1")
    box.uploader.step()
    nas.folder("Einzel", "ET01").rename(nas.tmp / "in_work")  # pipeline took it
    box.card("b", "ET01", slot="sdb1", files={"DCIM/1/9.MP4": b"zzz"})
    box.uploader.step()
    second = [j for j in box.ingest.store.all() if j.uploaded_at is None][0]
    assert "schon eine andere Karte" in box.uploader.view(second).message
    assert not nas.folder("Einzel", "ET01").exists()
    # The same table in the other discipline is a different table.
    box.card("c", "DT01", slot="sdc1")
    box.uploader.step()
    assert box.view("DT01").state == "done"


def test_occupied_folder_waits_and_does_not_send_again(box, nas) -> None:
    class Counting(NasClient):
        sent = []

        def upload_chunk(self, *args, **kw):
            self.sent.append(kw["relative_name"])
            return super().upload_chunk(*args, **kw)

    box.client_class = Counting
    blocker = nas.folder("Einzel", "ET01")
    blocker.mkdir(parents=True)
    box.card("a", "ET01")
    box.uploader.step()
    assert box.view("ET01").state == "held"
    assert [c.state for c in nas.cards()] == ["verified"]
    blocker.rmdir()
    box.clock.now += 61
    box.uploader.step()
    assert box.view("ET01").state == "done"
    assert Counting.sent == ["0001.MP4", "0002.MP4"]


def test_answer_lost_after_the_nas_verified(box, nas) -> None:
    class LostAnswer(NasClient):
        lost = []

        def finish_upload(self, card_id):
            result = super().finish_upload(card_id)
            if not self.lost:
                self.lost.append(1)
                raise ConnectionError("answer lost")
            return result

    box.client_class = LostAnswer
    box.card("a", "ET01")
    box.uploader.step()
    box.clock.now += 20
    box.uploader.step()
    assert box.view("ET01").state == "done"


def test_answer_lost_after_the_nas_released(box, nas) -> None:
    class LostAnswer(NasClient):
        lost = []

        def release(self, ids):
            result = super().release(ids)
            if not self.lost:
                self.lost.append(1)
                raise ConnectionError("answer lost")
            return result

    box.client_class = LostAnswer
    box.card("a", "ET01")
    box.uploader.step()
    nas.folder("Einzel", "ET01").rename(nas.tmp / "in_work")
    box.clock.now += 20
    box.uploader.step()
    assert box.view("ET01").state == "done"
    assert len(nas.cards()) == 1


def test_file_damaged_on_the_nas_is_sent_again(box, nas) -> None:
    class Truncating(NasClient):
        done = []

        def finish_upload(self, card_id):
            if not self.done:
                self.done.append(1)
                (row,) = nas.cards()
                next((nas.tmp / "staging_einzel").rglob("0001.MP4")).write_bytes(b"x")
            return super().finish_upload(card_id)

    box.client_class = Truncating
    box.card("a", "ET01")
    box.uploader.step()
    assert "Prüfung auf der NAS fehlgeschlagen" in box.view("ET01").message
    box.clock.now += 601
    box.uploader.step()
    assert nas.files("Einzel", "ET01")["0001.MP4"] == b"a" * 1000


def test_cancelled_on_the_nas_stays_cancelled(box, nas) -> None:
    box.client_class, _ = breaking_client(2, ConnectionError("gone"))
    box.card("a", "ET01")
    box.uploader.step()
    (row,) = nas.cards()
    transition(nas.conn(), row.id, "cancelled")
    box.clock.now += 20
    box.uploader.step()
    assert "abgebrochen" in box.view("ET01").message
    assert len(nas.cards()) == 1


def test_old_recordings_are_left_out_and_never_deleted(box, nas) -> None:
    root = box.hw.make_card("a", files={})
    write_video(root, "DCIM/100PANA/0001.MP4", b"old", mtime=T0 - 60 * DAY)
    write_video(root, "DCIM/101PANA/0001.MP4", b"new")
    box.hw.insert("a", label="ET01")
    settle(box.ingest)
    box.uploader.step()
    assert nas.files("Einzel", "ET01") == {"0001.MP4": b"new"}
    box.ingest.store.make_room(lambda: False)
    left = [p.read_bytes() for p in box.hw.ssd.rglob("*.MP4")]
    assert left == [b"old"]


def test_room_is_made_only_from_uploaded_cards(box, nas) -> None:
    box.card("a", "ET01", slot="sda1")
    box.uploader.step()
    box.card("b", "ET02", slot="sdb1")
    box.ingest.store.make_room(lambda: False)
    (first, second) = box.ingest.store.all()
    assert first.files_removed and not second.files_removed
    assert len(list(box.hw.ssd.rglob("*.MP4"))) == 2
    box.uploader.step()
    assert box.view("ET02").state == "done"


def test_same_card_with_other_videos_gets_another_id(box, nas) -> None:
    box.card("a", "ET01")
    (job,) = box.ingest.store.all()
    before = upload_uuid(job)
    job.files[0].mtime_ns += 1
    assert upload_uuid(job) != before


def test_shutdown_pauses_a_running_upload(box, nas) -> None:
    started = threading.Event()

    class Slow(NasClient):
        def __init__(self, *args, **kw):
            stop = kw["should_stop"]

            def slow_stop():
                started.set()
                time.sleep(0.01)
                return stop()

            super().__init__(*args, **{**kw, "should_stop": slow_stop})

    box.client_class = Slow
    box.card("a", "ET01", files={"DCIM/1/1.MP4": b"x" * 20_000_000})
    box.uploader.start()
    wait_until(started.is_set)
    box.uploader.stop()
    assert not box.uploader._thread.is_alive()
    assert box.view("ET01").state == "queued"

    box.client_class = NasClient
    box.restart()
    box.uploader.step()
    assert box.view("ET01").state == "done"


def test_ingest_and_upload_run_side_by_side(box, nas) -> None:
    box.uploader.start()
    for n in range(1, 7):
        box.card(f"c{n}", f"ET{n:02d}", slot=f"sd{n}")
    wait_until(lambda: not box.uploader.queue(), timeout=30)
    assert {c.state for c in nas.cards()} == {"released"}
    assert len(nas.cards()) == 6


def test_unreadable_video_blames_the_ssd_and_lets_others_pass(box, nas) -> None:
    class BadSsd(NasClient):
        def upload_chunk(self, card_id, *, relative_name, fileobj, filename=None):
            if box.uploader._current.startswith("ET01"):
                class Broken:
                    fileno = fileobj.fileno

                    def read(self, _size):
                        raise OSError(5, "Input/output error")
                fileobj = Broken()
            return super().upload_chunk(
                card_id, relative_name=relative_name, fileobj=fileobj,
                filename=filename)

    box.client_class = BadSsd
    box.card("a", "ET01", slot="sda1")
    box.card("b", "ET02", slot="sdb1")
    box.uploader.step()
    assert "SSD nicht lesbar" in box.view("ET01").message
    box.uploader.step()
    assert box.view("ET02").state == "done"


@pytest.mark.parametrize("error", [
    ApiError("kaputt", status_code=500), ValueError("überraschend")])
def test_one_failing_card_does_not_block_the_queue(box, nas, error) -> None:
    class Failing(NasClient):
        def start_upload(self, **kw):
            if kw["table_name"] == "ET01":
                raise error
            return super().start_upload(**kw)

    box.client_class = Failing
    box.card("a", "ET01", slot="sda1")
    box.card("b", "ET02", slot="sdb1")
    for _ in range(5):
        box.uploader.step()
        box.clock.now += 16
    assert box.view("ET02").state == "done"
    assert box.view("ET01").state != "done"


def test_reused_row_number_is_not_mistaken_for_this_card(box, nas) -> None:
    """The NAS got an older database back; our row number is another card's."""
    box.client_class, _ = breaking_client(2, ConnectionError("gone"))
    box.card("a", "ET01")
    box.uploader.step()
    (row,) = nas.cards()
    with nas.conn() as conn:
        conn.execute(
            "UPDATE upload_cards SET card_uuid = 'other', table_name = 'ET09', "
            "state = 'released' WHERE id = ?", (row.id,))
    shutil.rmtree(nas.tmp / "staging_einzel")
    box.clock.now += 20
    box.uploader.step()
    assert box.view("ET01").state == "done"
    assert len(nas.files("Einzel", "ET01")) == 2


def test_big_file_is_streamed_not_loaded(tmp_path) -> None:
    video = tmp_path / "big.mp4"
    with video.open("wb") as fh:
        fh.truncate(200_000_000)
    seen = []
    with video.open("rb") as fh:
        body = MultipartFile(
            "big.mp4", "big.mp4", fh,
            on_bytes=seen.append, should_stop=lambda: False)
        tracemalloc.start()
        read = 0
        while True:
            part = body.read(1024 * 1024)
            if not part:
                break
            read += len(part)
        peak = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
    assert read == len(body)
    assert sum(seen) == 200_000_000
    assert peak < 10_000_000


def test_multipart_stops_when_asked(tmp_path) -> None:
    video = tmp_path / "a.mp4"
    video.write_bytes(b"x")
    with video.open("rb") as fh:
        body = MultipartFile(
            "a", "a", fh, on_bytes=lambda n: None, should_stop=lambda: True)
        with pytest.raises(UploadPaused):
            body.read(10)


def test_credentials_errors_never_contain_the_password(tmp_path) -> None:
    path = tmp_path / "cred.json"
    path.write_text(json.dumps({"password": "geheim"}), encoding="utf-8")
    with pytest.raises(ConfigError) as err:
        load_credentials(path)
    assert "geheim" not in str(err.value)
    path.write_text('{"username": "a", "password": "geheim"', encoding="utf-8")
    with pytest.raises(ConfigError) as err:
        load_credentials(path)
    assert "geheim" not in str(err.value)
    with pytest.raises(ConfigError):
        BoxConfig(storage_root=tmp_path, server_url="nas:8080")
