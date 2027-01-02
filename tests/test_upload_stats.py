"""Statistics per table, compared with earlier tournaments."""

from __future__ import annotations

import pytest

from db import open_db
from db.schema import _reset_connections_for_tests
from db.tournaments import create_tournament
from db.upload_stats import table_stats
from db.uploads import create_upload_card
from tests.client_helpers import TEST_PASS, TEST_USER, make_app, make_configs
from upload_staging.card_sizes import small_cards

GB = 10 ** 9


@pytest.fixture(autouse=True)
def _isolated():
    _reset_connections_for_tests()
    yield
    _reset_connections_for_tests()


def add(conn, tid, table, gb, day, *, minutes=10, state="released",
        discipline="Einzel"):
    card = create_upload_card(
        conn, card_uuid=f"{tid}-{discipline}-{table}-{state}-{gb}",
        tournament_id=tid, table_name=table, discipline=discipline,
        expected_files=5, expected_bytes=gb * GB, staging_path="x")
    with conn:
        conn.execute(
            "UPDATE upload_cards SET state = ?, created_at = ?, released_at = ? "
            "WHERE id = ?",
            (state, f"{day}T10:00:00+01:00", f"{day}T10:{minutes}:00+01:00",
             card.id))


@pytest.fixture
def conn(tmp_path):
    made = open_db(tmp_path / "runs.db")
    bern, biel, chur = (
        create_tournament(made, n).id for n in ("Bern", "Biel", "Chur"))
    add(made, bern, "ET01", 20, "2027-01-10")
    add(made, bern, "ET02", 30, "2027-01-10")
    add(made, biel, "ET01", 30, "2027-02-10")
    add(made, chur, "ET01", 24, "2027-03-10", minutes=40)
    add(made, chur, "ET02", 10, "2027-03-10")
    add(made, chur, "ET03", 26, "2027-03-10")
    add(made, chur, "ET04", 25, "2027-03-10")
    add(made, chur, "ET05", 99, "2027-03-10", state="failed")
    add(made, chur, "ET01", 77, "2027-03-10", discipline="Doppel")
    return made


def test_latest_tournament_next_to_earlier_ones(conn) -> None:
    stats = table_stats(conn, "Einzel")
    assert [t["name"] for t in stats["tournaments"]] == ["Chur", "Biel", "Bern"]
    assert (stats["previous_name"], stats["earlier"]) == ("Biel", 2)
    rows = {r["table"]: r for r in stats["rows"]}
    assert list(rows) == ["ET01", "ET02", "ET03", "ET04"]
    one = rows["ET01"]
    assert (one["bytes"], one["files"], one["seconds"]) == (24 * GB, 5, 2400)
    assert (one["previous_bytes"], one["average_bytes"]) == (30 * GB, 25 * GB)
    # Biel had no table 2, Bern did.
    assert (rows["ET02"]["previous_bytes"], rows["ET02"]["average_bytes"]) == (None, 30 * GB)
    assert (rows["ET03"]["previous_bytes"], rows["ET03"]["average_bytes"]) == (None, None)
    assert rows["ET02"]["usual_bytes"] and not one["usual_bytes"]
    assert stats["total"]["bytes"] == 85 * GB
    assert stats["total"]["average_bytes"] == 40 * GB


def test_earlier_tournament_is_not_compared_with_later_ones(conn) -> None:
    first = table_stats(conn, "Einzel", 1)
    assert (first["earlier"], first["previous_name"]) == (0, None)
    assert first["rows"][0]["average_bytes"] is None


def test_nothing_there(conn) -> None:
    assert table_stats(conn, "Einzel", 999)["rows"] == []
    assert table_stats(conn, "Mixed") == {
        "tournaments": [], "selected": None, "rows": [], "total": None,
        "previous_name": None, "earlier": 0}


def test_few_cards_have_no_usual_size() -> None:
    assert small_cards({1: 1, 2: 100, 3: 100}) == {}
    assert small_cards({1: 1, 2: 100, 3: 100, 4: 100}) == {1: 100}


def test_endpoint(tmp_path) -> None:
    client = make_app(make_configs(tmp_path)).test_client()
    assert client.get("/api/upload-stats/Einzel").status_code == 401
    client.post("/login", data={"username": TEST_USER, "password": TEST_PASS})
    assert client.get("/api/upload-stats/Einzel").get_json()["rows"] == []
    assert client.get("/api/upload-stats/Mixed").status_code == 404
