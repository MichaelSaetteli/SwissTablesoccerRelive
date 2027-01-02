"""Upload box: somebody at the box says which table a card belongs to."""

from __future__ import annotations

import json
import time

import pytest

from tests.test_box_uploader import Box, nas  # noqa: F401 - nas is a fixture
from upload_box.assign import Assigner, AssignError
from upload_box.jobs import JobStore
from upload_box.labels import guess_assignment, make_assignment
from upload_box.status import StatusBoard
from upload_box.web import create_app

NEW = {"DCIM/101PANA/0009.MP4": b"n" * 500}


@pytest.fixture
def box(tmp_path, nas):  # noqa: F811
    made = Box(tmp_path, nas)
    made.assigner = Assigner(made.ingest.store, made.uploader)
    made.board = StatusBoard(made.ingest, made.uploader)
    yield made
    made.uploader.stop()
    made.ingest.stop()


def uuid_of(box, label):
    return [c.card_uuid for c in box.ingest.snapshot().cards if c.label == label][0]


def title(box):
    return box.board.document()["headline"]["title"]


@pytest.mark.parametrize("label, expected", [
    ("E02", ("Einzel", 2)), ("et 2", ("Einzel", 2)), ("D-07", ("Doppel", 7)),
    ("Doppel 12", ("Doppel", 12)), ("SANDISK32", None), ("DISK12", None),
    ("EOS5", None), ("E0", None), ("E123", None), (None, None),
])
def test_guess_from_a_misspelt_name(label, expected) -> None:
    guess = guess_assignment(label)
    assert (guess and (guess.discipline, guess.number)) == expected


@pytest.mark.parametrize("discipline, number", [
    ("Einzel", 0), ("Einzel", 100), ("Einzel", "2"), ("Einzel", True),
    ("Mixed", 2), (None, 2), (["Einzel"], 2),
])
def test_nonsense_is_no_table(discipline, number) -> None:
    assert make_assignment(discipline, number) is None


def test_card_with_a_wrong_name_gets_uploaded(box, nas) -> None:  # noqa: F811
    box.card("a", "E02")
    assert title(box) == "Tisch wählen für E02"
    card = uuid_of(box, "E02")
    question = box.assigner.describe(card)
    assert question["guess"] == {"discipline": "Einzel", "number": 2}
    assert (question["files"], question["bytes"]) == (2, 3000)

    box.assigner.assign(card, "Einzel", 2)
    assert title(box) == "Alle Karten dürfen raus"
    assert box.uploader.step()
    assert set(nas.files("Einzel", "ET02")) == {"0001.MP4", "0002.MP4"}
    look = box.board.document()
    assert look["headline"]["title"] == "Alles fertig"
    assert look["cards"][0]["name"] == "ET02"
    assert "von Hand gewählt, die Karte heisst «E02»" in look["notices"][0]
    with pytest.raises(AssignError):
        box.assigner.assign(card, "Einzel", 3)  # too late


def test_choice_survives_a_restart_and_the_card_coming_back(box) -> None:
    box.card("a", "SANDISK32")
    box.assigner.assign(uuid_of(box, "SANDISK32"), "Doppel", 5)
    box.hw.pull()
    box.restart()
    box.hw.insert("a", label="SANDISK32")
    box.ingest.tick()
    [job] = box.ingest.store.all()
    assert (job.discipline, job.table, job.by_hand) == ("Doppel", "ET05", True)


def test_choice_while_the_card_is_still_being_copied(box) -> None:
    box.card("a", "SANDISK32")
    [job] = box.ingest.store.all()
    job.state, job.files[1].done = "copying", False  # pulled half way
    box.ingest.store.save(job)
    box.assigner.assign(job.card_uuid, "Einzel", 4)
    again = box.ingest.store.open_job(
        job.card_uuid, "SANDISK32", None, job.files)
    assert again is job and job.table == "ET04"


def test_new_recordings_on_the_card_are_asked_about_again(box) -> None:
    root = box.card("a", "E02")
    box.assigner.assign(uuid_of(box, "E02"), "Einzel", 2)
    box.uploader.step()
    box.hw.pull()
    for _ in range(4):
        box.ingest.tick()
    path = root / "DCIM/100PANA/0003.MP4"
    path.write_bytes(b"new")
    box.hw.insert("a", label="E02")
    from tests.box_helpers import settle
    settle(box.ingest)
    assert title(box) == "Tisch wählen für E02"


def test_taken_table_is_refused(box) -> None:
    box.card("a", "ET01", slot="sda1")
    box.card("b", "E01", slot="sdb1", files=NEW)
    card = uuid_of(box, "E01")
    question = box.assigner.describe(card)
    assert question["taken"] == {"Einzel": [1], "Doppel": []}
    assert question["guess"] is None  # would be the taken one
    with pytest.raises(AssignError, match="schon eine andere Karte"):
        box.assigner.assign(card, "Einzel", 1)
    box.assigner.assign(card, "Doppel", 1)


def test_second_card_for_a_table_can_be_moved(box, nas) -> None:  # noqa: F811
    box.card("a", "ET01", slot="sda1")
    box.uploader.step()
    nas.folder("Einzel", "ET01").rename(nas.tmp / "in_work")
    box.card("b", "ET01", slot="sdb1", files=NEW)
    box.uploader.step()
    assert title(box) == "Tisch wählen für ET01"
    [second] = [j for j in box.ingest.store.all() if j.uploaded_at is None]
    assert box.assigner.describe(second.card_uuid)["conflict"] == "Einzel, Tisch 1"
    box.assigner.assign(second.card_uuid, "Einzel", 3)
    assert box.uploader.step()  # at once, not after the usual wait
    assert nas.files("Einzel", "ET03") == {"0009.MP4": b"n" * 500}


def test_more_videos_on_an_uploaded_card_are_no_wrong_table(box, nas) -> None:  # noqa: F811
    root = box.card("a", "ET01")
    box.uploader.step()
    nas.folder("Einzel", "ET01").rename(nas.tmp / "in_work")
    box.hw.pull()
    for _ in range(4):
        box.ingest.tick()
    (root / "DCIM/100PANA/0003.MP4").write_bytes(b"new")
    box.hw.insert("a", label="ET01")
    from tests.box_helpers import settle
    settle(box.ingest)
    box.uploader.step()
    assert title(box) == "1 Karte nicht hochgeladen"


def test_no_change_while_the_upload_is_looking_at_the_card(box) -> None:
    box.card("a", "E02")
    [job] = box.ingest.store.all()
    box.uploader._current = job.id
    with pytest.raises(AssignError, match="nochmals"):
        box.assigner.assign(job.card_uuid, "Einzel", 2)
    assert job.table is None


def test_page_works_from_a_phone_but_only_with_json(box) -> None:
    box.card("a", "E02")
    card = uuid_of(box, "E02")
    client = create_app(box.board.document, assigner=box.assigner).test_client()
    phone = {"REMOTE_ADDR": "192.168.1.77"}
    assert client.get("/tisch", environ_base=phone).status_code == 200
    assert client.get(
        f"/api/assign?card={card}", environ_base=phone).get_json()["name"] == "E02"
    wanted = {"card": card, "discipline": "Einzel", "number": 2}
    # What a foreign page could send without being asked.
    assert client.post("/api/assign", data=json.dumps(wanted),
                       content_type="text/plain").status_code == 400
    assert client.post("/api/assign", json={**wanted, "number": "x"}).status_code == 409
    assert client.post("/api/assign", json={**wanted, "card": "?"}).status_code == 409
    assert client.post(
        "/api/assign", json=wanted, environ_base=phone).get_json() == {"ok": True}
    assert create_app(box.board.document).test_client().get(
        "/api/assign").status_code == 403


def test_record_of_a_newer_version_is_still_readable(box) -> None:
    box.card("a", "ET01")
    [path] = (box.hw.ssd / "cards").glob("*/job.json")
    raw = json.loads(path.read_text("utf-8"))
    path.write_text(json.dumps({**raw, "from_the_future": time.time()}), "utf-8")
    store = JobStore(box.hw.ssd)
    store.load()
    assert [j.label for j in store.all()] == ["ET01"]
