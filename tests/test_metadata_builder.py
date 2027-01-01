"""Tests for youtube.metadata_builder."""

from __future__ import annotations

from pathlib import Path

from pipeline.config_loader import load_config
from youtube.metadata_builder import (
    DAILY_QUOTA,
    UNITS_PER_UPLOAD,
    build_context,
    build_upload_batch,
    build_video_metadata,
    extract_kamera,
    new_playlist_title,
    quota_hint,
    safe_format,
    upload_warnings,
)


# ---- safe_format ----------------------------------------------------------

def test_safe_format_substitutes_known_keys() -> None:
    out = safe_format(
        "{turniername} {disziplin} {kamera} Part {nummer}",
        {"turniername": "Seetal", "disziplin": "Doppel",
         "kamera": "T01", "nummer": "1"},
    )
    assert out == "Seetal Doppel T01 Part 1"


def test_safe_format_unknown_keys_become_empty() -> None:
    out = safe_format("a={a} b={b}", {"a": "X"})
    assert out == "a=X b="


def test_safe_format_handles_no_placeholders() -> None:
    assert safe_format("plain text", {}) == "plain text"


# ---- extract_kamera -------------------------------------------------------

def test_extract_kamera_from_briefing_filename() -> None:
    assert extract_kamera("2026 STS2 T01 Seetal Doppel.mp4") == "T01"


def test_extract_kamera_with_part() -> None:
    assert extract_kamera("2026 STS2 T03 Seetal Doppel Part 2.mp4") == "T03"


def test_extract_kamera_short_filename() -> None:
    assert extract_kamera("toofew.mp4") == ""


# ---- build_context --------------------------------------------------------

def test_build_context_uses_yt_tournament_when_set(doppel_config_path: Path) -> None:
    cfg = load_config(doppel_config_path)
    cfg.youtube["tournament_name"] = "STS Bern 2026"
    cfg.youtube["date"] = "17. Mai 2026"
    cfg.youtube["location"] = "Bern, Schweiz"
    ctx = build_context(cfg, "2026 STS2 T01 Seetal Doppel.mp4", nummer=3)

    assert ctx == {
        "turniername": "STS Bern 2026",
        "disziplin": "Doppel",
        "datum": "17. Mai 2026",
        "ort": "Bern, Schweiz",
        "kamera": "T01",
        "nummer": "3",
    }


def test_build_context_falls_back_to_filename_constant_turniername(
    doppel_config_path: Path,
) -> None:
    cfg = load_config(doppel_config_path)
    cfg.youtube["tournament_name"] = ""  # not configured for YouTube
    ctx = build_context(cfg, "2026 STS2 T07 Seetal Doppel.mp4", nummer=1)
    # Falls back to the filename constant "Seetal".
    assert ctx["turniername"] == "Seetal"


# ---- build_video_metadata --------------------------------------------------

def test_build_video_metadata_renders_full_template(doppel_config_path: Path) -> None:
    cfg = load_config(doppel_config_path)
    cfg.youtube["tournament_name"] = "STS Bern 2026"
    cfg.youtube["date"] = "17. Mai 2026"
    cfg.youtube["location"] = "Bern"
    cfg.youtube["title_template"] = "{turniername} {disziplin} {kamera} Part {nummer}"
    cfg.youtube["description_template"] = (
        "Aufnahme vom {datum} in {ort}. Kamera: {kamera}."
    )
    meta = build_video_metadata(cfg, "2026 STS2 T01 Seetal Doppel.mp4", nummer=2)

    # Not split: the position in the batch is not a part number.
    assert meta.title == "STS Bern 2026 Doppel T01"
    assert meta.description == "Aufnahme vom 17. Mai 2026 in Bern. Kamera: T01."
    assert meta.context["nummer"] == "2"


def test_build_video_metadata_truncates_title(doppel_config_path: Path) -> None:
    cfg = load_config(doppel_config_path)
    cfg.youtube["title_template"] = "X" * 200
    meta = build_video_metadata(cfg, "2026 STS2 T01 a b.mp4", nummer=1)
    assert len(meta.title) == 100  # YouTube hard limit


# ---- build_upload_batch ----------------------------------------------------

def test_build_upload_batch_assigns_sequential_nummer(doppel_config_path: Path) -> None:
    cfg = load_config(doppel_config_path)
    cfg.youtube["title_template"] = "{kamera}#{nummer}"
    files = [
        "2026 STS2 T01 Seetal Doppel.mp4",
        "2026 STS2 T02 Seetal Doppel.mp4",
        "2026 STS2 T03 Seetal Doppel.mp4",
    ]
    batch = build_upload_batch(cfg, files)
    titles = [m.title for m in batch]
    assert titles == ["T01#1", "T02#2", "T03#3"]


def test_titles_carry_the_part_of_the_table(doppel_config_path: Path) -> None:
    cfg = load_config(doppel_config_path)
    files = [
        "2026 STS2 T01 Seetal Doppel (Part 1).mp4",
        "2026 STS2 T01 Seetal Doppel (Part 2).mp4",
        "2026 STS2 T02 Seetal Doppel.mp4",
        "2026 STS2 T03 Seetal Doppel Part 1.mp4",  # merged by an older version
    ]
    want = ["Seetal T01 (Part 1)", "Seetal T01 (Part 2)",
            "Seetal T02", "Seetal T03 (Part 1)"]
    for template in ("{turniername} {kamera}",
                     "{turniername} {kamera} Part {nummer}",
                     "{turniername} {kamera} (Part {nummer})"):
        cfg.youtube["title_template"] = template
        assert [m.title for m in build_upload_batch(cfg, files)] == want


def test_part_survives_a_title_that_is_too_long(doppel_config_path: Path) -> None:
    cfg = load_config(doppel_config_path)
    cfg.youtube["title_template"] = "X" * 200
    meta = build_video_metadata(cfg, "2026 STS2 T01 a b (Part 2).mp4", nummer=1)
    assert len(meta.title) == 100
    assert meta.title.endswith("X (Part 2)")


def test_build_upload_batch_empty_input(doppel_config_path: Path) -> None:
    cfg = load_config(doppel_config_path)
    assert build_upload_batch(cfg, []) == []


# ---- quota_hint -----------------------------------------------------------

def test_quota_hint_zero() -> None:
    assert quota_hint(0) == ""


def test_quota_hint_within_limit() -> None:
    msg = quota_hint(3)
    assert "3 Uploads" in msg or "3 von" in msg or "(3 " in msg
    assert str(3 * UNITS_PER_UPLOAD) in msg


def test_quota_hint_above_limit_is_warning() -> None:
    n = (DAILY_QUOTA // UNITS_PER_UPLOAD) + 1
    msg = quota_hint(n)
    assert "Achtung" in msg or "Quota" in msg


# ---- upload_warnings ------------------------------------------------------

def _config_for_warnings(path: Path, **youtube):
    cfg = load_config(path)
    cfg.youtube.clear()
    cfg.youtube.update({
        "title_template": "{turniername} {disziplin} {kamera}",
        "description_template": "Aufnahme vom {datum} in {ort}.",
        "playlist_create_new": True,
    })
    cfg.youtube.update(youtube)
    return cfg


def test_warnings_name_every_empty_field(doppel_config_path: Path) -> None:
    # As on the NAS on 2027-01-01: "Aufnahme vom  in ."
    cfg = _config_for_warnings(
        doppel_config_path, tournament_name="", date=" ", location="")
    warnings = " ".join(upload_warnings(cfg))
    assert "Turniername fehlt" in warnings
    assert cfg.filename_constants.turniername in warnings
    assert "Datum fehlt" in warnings
    assert "Ort fehlt" in warnings


def test_no_warning_when_everything_is_filled(doppel_config_path: Path) -> None:
    cfg = _config_for_warnings(
        doppel_config_path,
        tournament_name="STS Bern", date="17. Mai 2026", location="Bern")
    assert upload_warnings(cfg) == []


def test_fields_the_templates_do_not_use_are_not_asked_for(
    doppel_config_path: Path,
) -> None:
    cfg = _config_for_warnings(
        doppel_config_path, title_template="{kamera}", description_template="",
        playlist_create_new=False)
    assert upload_warnings(cfg) == []


def test_empty_title_template_is_reported(doppel_config_path: Path) -> None:
    cfg = _config_for_warnings(
        doppel_config_path, title_template="", description_template="",
        playlist_create_new=False)
    assert any("Titel" in w for w in upload_warnings(cfg))


# ---- new_playlist_title ---------------------------------------------------

def test_playlist_title_falls_back_when_the_tournament_name_is_empty(
    doppel_config_path: Path,
) -> None:
    cfg = _config_for_warnings(doppel_config_path, tournament_name="")
    consts = cfg.filename_constants
    assert new_playlist_title(cfg) == f"{consts.turniername} {consts.disziplin}"
    cfg.youtube["tournament_name"] = "STS Bern"
    assert new_playlist_title(cfg) == f"STS Bern {consts.disziplin}"
    cfg.youtube["playlist_new_title"] = "Eigener Titel"
    assert new_playlist_title(cfg) == "Eigener Titel"
    cfg.youtube["playlist_create_new"] = False
    assert new_playlist_title(cfg) == ""
