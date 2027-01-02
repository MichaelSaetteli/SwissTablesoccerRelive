"""Upload box: what the screen says, the page itself and the report to Relive."""

from __future__ import annotations

import json
import re
import threading
import urllib.request
from pathlib import Path

import pytest

from tests.box_helpers import FakeClock, FakeHardware, make_service, settle
from tests.client_helpers import (
    TEST_PASS,
    TEST_USER,
    FlaskSessionAdapter,
    make_app,
    make_configs,
)
from upload_box import status as status_module
from upload_box.config import BoxConfig, Credentials
from upload_box.jobs import JOB_COPYING, JOB_VERIFIED, IngestJob, JobFile
from upload_box.nas_client import NasClient, NasLink
from upload_box.reporter import Reporter
from upload_box.status import StatusBoard, current_round
from upload_box.uploader import Uploader, _Held
from upload_box.web import WebServer, create_app
from web import box_status

HOUR = 3600.0


class Box:
    """Real ingest, real uploader object, no NAS: uploads are set by hand."""

    def __init__(self, tmp_path) -> None:
        self.hw = FakeHardware(tmp_path)
        self.clock = FakeClock()
        self.service = make_service(self.hw, clock=self.clock)
        self.uploader = Uploader(
            BoxConfig(storage_root=self.hw.ssd, server_url="http://nas"),
            self.service.store, credentials=Credentials("u", "p"),
            storage_ok=lambda: True, clock=self.clock)
        self.board = StatusBoard(
            self.service, self.uploader, monotonic=self.clock)

    def card(self, label, slot="sda1", files=None):
        self.hw.make_card(slot, files)
        self.hw.insert(slot, label=label, slot=slot)
        settle(self.service)

    def pull(self, slot="sda1"):
        self.hw.pull(slot)
        for _ in range(4):
            settle(self.service)

    def uploaded(self, label):
        for job in self.service.store.all():
            if job.label == label:
                self.service.store.mark_uploaded(job)

    def look(self):
        return self.board.document()

    def title(self):
        head = self.look()["headline"]
        return head["level"], head["title"]


@pytest.fixture
def box(tmp_path):
    made = Box(tmp_path)
    yield made
    made.service.stop()


# -- the sentence on the screen ----------------------------------------------

def test_empty_box_invites_to_insert_cards(box) -> None:
    settle(box.service)
    assert box.title() == ("idle", "Karten einstecken")


def test_starting_box_does_not_raise_an_alarm(box) -> None:
    assert box.title() == ("idle", "Box startet")


def test_from_copied_to_finished(box) -> None:
    box.card("ET01")
    assert box.title() == ("green", "Alle Karten dürfen raus")
    assert "eingesteckt lassen, 1 Karte wird" in box.look()["headline"]["text"]
    box.pull()
    assert box.title() == ("yellow", "Box eingesteckt lassen")
    box.uploaded("ET01")
    assert box.title() == ("green", "Alles fertig")


def test_missing_ssd_beats_everything(box) -> None:
    box.card("ET01")
    box.hw.ssd_present = False
    box.service.tick()
    assert box.title() == ("red", "SSD nicht gefunden")
    # The copy went with the SSD, so the card must not look safe any more.
    card = box.look()["cards"][0]
    assert (card["color"], card["short"]) == ("yellow", "stecken lassen")


def test_unreadable_card_is_named(box) -> None:
    box.card("ET01")
    box.hw.make_card("bad")
    box.hw.insert("bad", label="ET05", slot="sdb1")
    box.hw.mounted.discard(Path(box.hw.devices["sdb1"].mountpoint))
    for _ in range(3):
        settle(box.service)
        box.clock.now += 100
    assert box.title() == ("red", "ET05 neu einstecken")
    card = [c for c in box.look()["cards"] if c["name"] == "ET05"][0]
    assert (card["color"], card["short"]) == ("red", "neu einstecken")


def test_green_and_yellow_cards_side_by_side(box) -> None:
    box.card("ET01")
    box.hw.make_card("late")
    box.hw.insert("late", label="ET02", slot="sdb1")
    box.service._update_slots()  # seen, but not started yet
    assert box.title() == ("yellow", "Grüne Karten dürfen raus")
    assert [c["color"] for c in box.look()["cards"]] == ["green", "yellow"]


def test_offline_matters_only_when_the_cards_are_done(box) -> None:
    box.card("ET01")
    box.uploader.link.set(False, "NAS nicht erreichbar", unreachable=True)
    look = box.look()
    assert look["headline"]["title"] == "Keine Verbindung zur NAS"
    assert "Netzwerkkabel" in look["headline"]["text"]
    assert look["nas"] == {"ok": False, "message": "NAS nicht erreichbar"}
    # A refused login is nothing the operator can fix with a cable.
    box.uploader.link.set(False, "Anmeldung an der NAS abgelehnt")
    assert "Michael" in box.look()["headline"]["text"]
    box.uploaded("ET01")
    assert box.title() == ("green", "Alles fertig")


def test_unknown_name_may_go_but_is_reported(box) -> None:
    box.card("SANDISK32")
    look = box.look()
    assert look["cards"][0]["color"] == "green"
    assert look["headline"]["level"] == "yellow"
    assert look["headline"]["title"] == "Tisch wählen für SANDISK32"
    assert look["cards"][0]["can_assign"]
    assert "SANDISK32: Name unbekannt" in look["notices"][0]


def test_finished_only_when_every_card_is_on_the_nas(box) -> None:
    box.card("ET01", slot="sda1")
    box.card("ET02", slot="sdb1")
    [second] = [j for j in box.service.store.all() if j.label == "ET02"]
    box.uploader._hold(second, _Held("Auf der NAS abgebrochen"))
    assert box.title() == ("green", "Alle Karten dürfen raus")  # ET01 is moving
    box.uploaded("ET01")
    assert box.title() == ("yellow", "1 Karte nicht hochgeladen")
    assert "ET02" in box.look()["headline"]["text"]
    box.pull("sda1")
    box.pull("sdb1")
    assert box.title() == ("yellow", "1 Karte nicht hochgeladen")


def test_card_without_a_table_keeps_asking_for_two_days() -> None:
    unclear = job("unclear", 0, table=None)
    assert current_round([unclear], 30 * HOUR) == [unclear]
    assert current_round([unclear], 100 * HOUR) == []


def test_far_less_data_than_the_others_is_pointed_out(box) -> None:
    for number, size in enumerate((900, 1000, 1100, 300), 1):
        box.card(f"ET0{number}", slot=f"sd{number}",
                 files={"DCIM/1/a.MP4": b"x" * size})
    [notice] = box.look()["notices"]
    assert notice.startswith("ET04: nur ")


def test_closing_sentence_sums_up_the_round(box) -> None:
    box.card("ET01")
    box.uploaded("ET01")
    assert box.look()["headline"]["text"].endswith("1 Karte, 0.0 GB in 1 min.")
    assert status_module.size_text(612e9) == "612 GB"
    assert status_module.size_text(1.24e12) == "1.2 TB"
    assert status_module.duration_text(4 * HOUR + 600) == "4 h 10 min"


def test_held_card_asks_for_help_unless_time_solves_it(box) -> None:
    box.card("ET01")
    [job] = box.service.store.all()
    box.uploader._hold(job, _Held("Kein aktives Einzel-Turnier in Relive"))
    assert box.title() == ("yellow", "1 Karte nicht hochgeladen")
    assert "Kein aktives" in box.look()["notices"][0]
    # Asking the NAS again every minute must not make the screen flicker.
    box.uploader._current = job.id
    assert box.title() == ("yellow", "1 Karte nicht hochgeladen")
    box.uploader._sent = 1
    assert box.title() == ("green", "Alle Karten dürfen raus")
    box.uploader._current = None
    box.uploader._hold(job, _Held("Die NAS verarbeitet noch", needs_help=False))
    assert box.title() == ("green", "Alle Karten dürfen raus")


def test_empty_card_is_no_problem(box) -> None:
    box.card(None, files={})
    look = box.look()
    assert look["cards"][0]["short"] == "leer, darf raus"
    assert look["notices"] == []
    assert look["progress"]["cards"] == 0


def test_no_text_uses_sharp_s(box) -> None:
    source = "".join(
        p.read_text(encoding="utf-8")
        for p in Path(status_module.__file__).parent.rglob("*")
        if p.suffix in (".py", ".html", ".js", ".css"))
    assert "ß" not in source


# -- rounds and progress -------------------------------------------------------

def job(name, created, *, uploaded=None, state=JOB_VERIFIED, table="ET01"):
    return IngestJob(
        id=name, card_uuid=name, label=name, discipline="Einzel", table=table,
        files=[JobFile("a.mp4", 10, 0, done=True)], state=state,
        created_at=created, verified_at=created, uploaded_at=uploaded)


def test_last_tournament_does_not_count_any_more() -> None:
    old = job("old", 0, uploaded=HOUR)
    new = job("new", 100 * HOUR)
    assert current_round([old, new], 101 * HOUR) == [new]
    assert current_round([old], 2 * HOUR) == [old]
    assert current_round([old], 100 * HOUR) == []


def test_open_upload_keeps_the_round_together() -> None:
    first = job("first", 0)  # still not uploaded after two days
    second = job("second", 48 * HOUR)
    assert current_round([first, second], 49 * HOUR) == [first, second]


def test_lost_card_stops_nagging() -> None:
    lost = job("lost", 0, state=JOB_COPYING)
    assert current_round([lost], 10 * HOUR) == [lost]
    assert current_round([lost], 100 * HOUR) == []


def test_time_left_follows_the_speed(box) -> None:
    board = box.board
    assert board._seconds_left(0, 1000) is None
    box.clock.now += 100
    assert board._seconds_left(100, 1000) == 900
    assert board._seconds_left(1000, 1000) is None
    assert board._seconds_left(10, 1000) is None  # started over


def test_progress_counts_cards_and_bytes(box) -> None:
    box.card("ET01", slot="sda1")
    box.card("ET02", slot="sdb1")
    box.uploaded("ET01")
    p = box.look()["progress"]
    assert (p["cards"], p["cards_copied"], p["cards_uploaded"]) == (2, 2, 1)
    assert (p["copied_bytes"], p["copy_bytes"]) == (6000, 6000)
    assert (p["sent_bytes"], p["send_bytes"]) == (3000, 6000)


# -- the page --------------------------------------------------------------------

def test_page_and_status_are_served(box) -> None:
    server = WebServer(create_app(box.look), "127.0.0.1", 0)
    server.start()
    try:
        base = f"http://127.0.0.1:{server.port}"
        page = urllib.request.urlopen(base + "/", timeout=5).read().decode()
        for path in re.findall(r'(?:href|src)="(/[^"]+)"', page):
            assert urllib.request.urlopen(base + path, timeout=5).status == 200
        data = json.load(urllib.request.urlopen(base + "/api/status", timeout=5))
        assert data["headline"]["title"]
    finally:
        server.stop()


def test_only_the_own_screen_is_told_the_address(box) -> None:
    client = create_app(box.look).test_client()
    phone = {"REMOTE_ADDR": "192.168.1.77"}
    assert client.get("/api/status", environ_base=phone).get_json()["address"] == ""


def test_page_script_uses_only_existing_elements() -> None:
    static = Path(status_module.__file__).parent / "static"
    ids = set(re.findall(r'id="([^"]+)"', (static / "status.html").read_text("utf-8")))
    used = set(re.findall(r'\bel\("([^"]+)"\)', (static / "status.js").read_text("utf-8")))
    assert used <= ids
    page = set(re.findall(r'id="([^"]+)"', (static / "table.html").read_text("utf-8")))
    assert set(re.findall(
        r'\bel\("([^"]+)"\)', (static / "table.js").read_text("utf-8"))) <= page
    assert {"copy-bar", "copy-text", "send-bar", "send-text"} <= ids


# -- the report to Relive ----------------------------------------------------------

@pytest.fixture
def relive(tmp_path):
    folder = tmp_path / "nas"
    folder.mkdir()
    app = make_app(make_configs(folder))
    app.folder = folder
    return app


def make_reporter(box, app, password=TEST_PASS, uploading=False):
    client = app.test_client()

    def connect(url, **kw):
        return NasClient(url, session=FlaskSessionAdapter(client, url), **kw)

    return Reporter(
        "http://nas", box.look, credentials=Credentials(TEST_USER, password),
        link=box.uploader.link, uploading=lambda: uploading, connect=connect)


def read_box(app):
    client = app.test_client()
    client.post("/login", data={"username": TEST_USER, "password": TEST_PASS})
    return client.get("/api/box/status").get_json()["box"]


def test_report_arrives_in_relive(box, relive) -> None:
    assert read_box(relive) is None
    box.card("ET01")
    reporter = make_reporter(box, relive)
    assert reporter.report() and reporter.report()
    seen = read_box(relive)
    assert seen["report"]["cards"][0]["name"] == "ET01"
    assert not seen["silent"] and seen["age_seconds"] < 60
    assert box.uploader.link.ok


def test_session_lost_logs_in_again(box, relive) -> None:
    reporter = make_reporter(box, relive)
    assert reporter.report()
    relive.secret_key = "restarted"
    assert reporter.report()


def test_wrong_password_shows_on_the_box(box, relive) -> None:
    assert not make_reporter(box, relive, password="falsch").report()
    assert box.uploader.link.ok is False
    assert "Anmeldung" in box.uploader.link.message
    assert "falsch" not in box.uploader.link.message


def test_unreachable_nas(box) -> None:
    reporter = Reporter(
        "http://127.0.0.1:9", box.look, credentials=Credentials("u", "p"),
        link=box.uploader.link, uploading=lambda: False)
    assert not reporter.report()
    assert box.uploader.link.unreachable


def test_slow_report_does_not_contradict_a_running_upload(box) -> None:
    box.uploader.link.set(True, "Verbunden")
    reporter = Reporter(
        "http://127.0.0.1:9", box.look, credentials=Credentials("u", "p"),
        link=box.uploader.link, uploading=lambda: True)
    assert not reporter.report()
    assert box.uploader.link.ok


def test_older_relive_without_the_endpoint_is_fine(box, relive) -> None:
    def gone():
        return "", 404

    relive.view_functions["api.api_box_status"] = gone
    assert not make_reporter(box, relive).report()
    assert box.uploader.link.ok


def test_silent_box_is_noticed(tmp_path) -> None:
    report = {"headline": {}, "progress": {}, "notices": [], "cards": []}
    box_status.save(tmp_path, report, clock=lambda: 1000.0)
    assert not box_status.load(tmp_path, clock=lambda: 1060.0)["silent"]
    late = box_status.load(tmp_path, clock=lambda: 1200.0)
    assert late["silent"] and late["age_seconds"] == 200


def test_damaged_file_counts_as_no_report(tmp_path) -> None:
    (tmp_path / box_status.FILE_NAME).write_text("{", encoding="utf-8")
    assert box_status.load(tmp_path) is None


def test_endpoint_needs_login_and_a_valid_report(relive) -> None:
    client = relive.test_client()
    assert client.get("/api/box/status").status_code == 401
    assert client.post("/api/box/status", json={}).status_code == 401
    client.post("/login", data={"username": TEST_USER, "password": TEST_PASS})
    assert client.post("/api/box/status", json={"cards": "x"}).status_code == 400
    assert client.post("/api/box/status", data="nonsense").status_code == 400
    big = {"headline": {}, "progress": {}, "cards": [], "notices": ["x" * 300_000]}
    assert client.post("/api/box/status", json=big).status_code == 413
    assert not (relive.folder / box_status.FILE_NAME).exists()


def test_reporter_thread_stops(box, relive) -> None:
    reporter = make_reporter(box, relive)
    reported = threading.Event()
    original = reporter.report
    reporter.report = lambda: (original(), reported.set())[0]
    reporter.start()
    assert reported.wait(5)
    reporter.stop()
    reporter._thread.join(5)
    assert not reporter._thread.is_alive()
