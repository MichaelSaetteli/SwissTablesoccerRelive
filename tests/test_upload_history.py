"""Uploads skip finished videos and continue after an abort."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any, List

import pytest

from pipeline.config_loader import PipelineConfig, load_config
from tests.conftest import make_mp4
from tests.test_youtube_uploader import (
    FakeYouTubeService, _FakeExecRequest, _patch_media, _seed_outputs,
)
from web import services
from youtube.upload_history import (
    UploadHistoryError,
    load_upload_history,
    record_video,
    set_upload_again,
    upload_history_path_for,
)
from youtube.upload_status import (
    UploadState, UploadStatusWriter, upload_status_path_for,
)
from youtube.youtube_uploader import BatchResult, upload_batch

T01 = "2026 STS2 T01 Seetal Doppel.mp4"
T02 = "2026 STS2 T02 Seetal Doppel.mp4"
T03 = "2026 STS2 T03 Seetal Doppel.mp4"


class Service(FakeYouTubeService):
    """Keeps its playlists between runs and can fail on demand."""

    def __init__(self) -> None:
        super().__init__()
        self.deleted: List[str] = []
        self.fail_upload_of = ""
        self.fail_linking = False

    def videos(self) -> Any:
        outer, real = self, super().videos()

        class Videos:
            def insert(self, *, part: str, body: Any, media_body: Any) -> Any:
                title = body["snippet"]["title"]
                if outer.fail_upload_of and outer.fail_upload_of in title:
                    raise RuntimeError("quotaExceeded")
                return real.insert(part=part, body=body, media_body=media_body)
        return Videos()

    def playlists(self) -> Any:
        outer, real = self, super().playlists()

        class Playlists:
            insert = staticmethod(real.insert)

            def list(self, *, part: str, id: str) -> _FakeExecRequest:
                known = [
                    {"id": p["id"]} for p in outer.playlist_calls
                    if p["id"] == id and id not in outer.deleted
                ]
                return _FakeExecRequest({"items": known})
        return Playlists()

    def playlistItems(self) -> Any:  # noqa: N802 - mirror Google API
        if self.fail_linking:
            raise RuntimeError("backendError")
        return super().playlistItems()

    @property
    def titles(self) -> List[str]:
        return [c["body"]["snippet"]["title"] for c in self.insert_calls]

    @property
    def links(self) -> List[tuple]:
        return [
            (c["body"]["snippet"]["playlistId"],
             c["body"]["snippet"]["resourceId"]["videoId"])
            for c in self.playlist_item_calls
        ]


@pytest.fixture
def cfg(monkeypatch, doppel_config_path: Path) -> PipelineConfig:
    _patch_media(monkeypatch)
    config = load_config(doppel_config_path)
    config.youtube.update({
        "playlist_create_new": True, "playlist_new_title": "STS Seetal Doppel",
        "title_template": "{kamera} #{nummer}", "description_template": "",
    })
    _seed_outputs(config, [T01, T02, T03])
    return config


def _run(service: Service, cfg: PipelineConfig) -> BatchResult:
    writer = UploadStatusWriter(upload_status_path_for(cfg), "Doppel")
    return upload_batch(service, cfg, writer=writer)


def _status(cfg: PipelineConfig) -> Any:
    return services.get_upload_status(cfg)


# ---- skipping --------------------------------------------------------------

def test_second_run_uploads_nothing_and_ends_cleanly(cfg) -> None:
    service = Service()
    _run(service, cfg)
    _run(service, cfg)

    assert service.titles == ["T01 #1", "T02 #2", "T03 #3"]
    assert len(service.playlist_calls) == 1
    assert len(service.links) == 3
    assert _status(cfg).state == UploadState.DONE
    assert _status(cfg).total_files == 0


def test_new_video_joins_the_same_playlist_with_its_own_number(cfg) -> None:
    (cfg.paths.output / T02).unlink()
    service = Service()
    _run(service, cfg)
    make_mp4(cfg.paths.output, T02)
    _run(service, cfg)

    assert service.titles == ["T01 #1", "T03 #2", "T02 #2"]
    assert {playlist for playlist, _ in service.links} == {"PL_FAKE_1"}


def test_remerged_video_with_other_size_is_uploaded_again(cfg) -> None:
    service = Service()
    _run(service, cfg)
    make_mp4(cfg.paths.output, T02, b"more cards")
    _run(service, cfg)
    assert service.titles[3:] == ["T02 #2"]


def test_upload_again_applies_once(cfg) -> None:
    service = Service()
    _run(service, cfg)
    assert set_upload_again(upload_history_path_for(cfg), T01, True)
    _run(service, cfg)
    _run(service, cfg)
    assert service.titles[3:] == ["T01 #1"]


# ---- aborts ----------------------------------------------------------------

def test_abort_continues_with_the_missing_videos(cfg) -> None:
    service = Service()
    service.fail_upload_of = "T02"
    with pytest.raises(RuntimeError):
        _run(service, cfg)
    assert _status(cfg).state == UploadState.ERROR

    service.fail_upload_of = ""
    result = _run(service, cfg)

    assert service.titles == ["T01 #1", "T02 #2", "T03 #3"]
    assert [u.file for u in result.uploads] == [T02, T03]
    assert len(service.playlist_calls) == 1
    assert [video for _, video in service.links] == ["VID001", "VID002", "VID003"]
    assert _status(cfg).total_files == _status(cfg).completed_files == 2


def test_failed_playlist_link_is_made_up_for_without_a_new_upload(cfg) -> None:
    service = Service()
    service.fail_linking = True
    with pytest.raises(RuntimeError):
        _run(service, cfg)
    assert service.titles == ["T01 #1"]

    service.fail_linking = False
    _run(service, cfg)
    assert service.titles == ["T01 #1", "T02 #2", "T03 #3"]
    assert sorted(service.links) == [
        ("PL_FAKE_1", "VID001"), ("PL_FAKE_1", "VID002"), ("PL_FAKE_1", "VID003"),
    ]


def test_link_of_the_last_video_is_made_up_for(cfg) -> None:
    """Nothing left to upload, but one video still misses its playlist."""
    for name in (T02, T03):
        (cfg.paths.output / name).unlink()
    service = Service()
    service.fail_linking = True
    with pytest.raises(RuntimeError):
        _run(service, cfg)
    assert services.get_upload_preview(cfg)["has_work"] is True

    service.fail_linking = False
    _run(service, cfg)
    assert service.links == [("PL_FAKE_1", "VID001")]
    assert len(service.insert_calls) == 1
    assert services.get_upload_preview(cfg)["has_work"] is False


def test_abort_before_the_first_video_keeps_the_playlist(cfg) -> None:
    service = Service()
    service.fail_upload_of = "T01"
    for _ in range(2):
        with pytest.raises(RuntimeError):
            _run(service, cfg)
    assert len(service.playlist_calls) == 1


# ---- playlists -------------------------------------------------------------

def test_deleted_playlist_is_replaced(cfg) -> None:
    service = Service()
    service.fail_upload_of = "T02"
    with pytest.raises(RuntimeError):
        _run(service, cfg)
    service.fail_upload_of = ""
    service.deleted = ["PL_FAKE_1"]
    assert _run(service, cfg).playlist_id == "PL_FAKE_2"


def test_same_title_in_another_year_gets_its_own_playlist(cfg) -> None:
    service = Service()
    _run(service, cfg)
    cfg.filename_constants = replace(cfg.filename_constants, jahr="2027")
    make_mp4(cfg.paths.output, "2027 STS2 T01 Seetal Doppel.mp4")
    assert _run(service, cfg).playlist_id == "PL_FAKE_2"


# ---- the list itself -------------------------------------------------------

@pytest.mark.parametrize("content", ["", "{", "[]", '{"videos": {}}', '{"videos": {"a": 1}, "playlists": {}}'])
def test_unreadable_list_uploads_nothing(cfg, content: str) -> None:
    path = upload_history_path_for(cfg)
    path.write_text(content, encoding="utf-8")
    service = Service()
    with pytest.raises(UploadHistoryError):
        _run(service, cfg)
    assert service.insert_calls == [] and service.playlist_calls == []
    assert path.read_text(encoding="utf-8") == content

    preview = services.get_upload_preview(cfg)
    assert any("nicht lesbar" in w for w in preview["warnings"])
    services.get_upload_throughput_for(cfg)  # must not break the dashboard


def test_list_keeps_entries_of_a_newer_version_readable(cfg) -> None:
    path = upload_history_path_for(cfg)
    path.write_text(
        '{"videos": {"a.mp4": {"size_bytes": 1, "video_id": "x", "later": 1}},'
        ' "playlists": {}}', encoding="utf-8",
    )
    assert load_upload_history(path).is_uploaded("a.mp4", 1)


# ---- unfinished merges -----------------------------------------------------

def test_running_merge_is_neither_listed_nor_uploaded(cfg) -> None:
    make_mp4(cfg.paths.output, ".2026 STS2 T04 Seetal Doppel.partial.mp4")
    service = Service()
    _run(service, cfg)
    assert len(service.insert_calls) == 3
    assert [f["name"] for f in services.list_output_files(cfg)] == [T01, T02, T03]


# ---- preview + throughput --------------------------------------------------

def test_preview_shows_what_is_left(cfg) -> None:
    service = Service()
    service.fail_upload_of = "T02"
    with pytest.raises(RuntimeError):
        _run(service, cfg)

    cfg.youtube["title_template"] = "{kamera} neu"
    preview = services.get_upload_preview(cfg)
    assert [f["uploaded"] for f in preview["files"]] == [True, False, False]
    assert [f["title"] for f in preview["files"]] == ["T01 #1", "T02 neu", "T03 neu"]
    assert preview["pending"] == 2
    assert "2 Uploads" in preview["quota_hint"]
    assert preview["playlist_exists"] is True


def test_preview_after_everything_is_uploaded(cfg) -> None:
    cfg.youtube["title_template"] = "{kamera} {datum}"
    _run(Service(), cfg)
    preview = services.get_upload_preview(cfg)
    assert preview["has_work"] is False
    assert preview["warnings"] == [] and preview["quota_hint"] == ""


def test_preview_warns_before_a_duplicate(cfg) -> None:
    _run(Service(), cfg)
    services.mark_upload_again(cfg, T01, True)
    make_mp4(cfg.paths.output, T02, b"more cards")
    warnings = services.get_upload_preview(cfg)["warnings"]
    assert len(warnings) == 2
    assert "ist schon auf YouTube" in warnings[0]
    assert "geändert" in warnings[1]


def test_throughput_ignores_skipped_videos(cfg) -> None:
    make_mp4(cfg.paths.output, T01, b"x" * 1000)
    record_video(
        upload_history_path_for(cfg), T01, size_bytes=1000, video_id="old",
        title="", playlist_id="",
    )
    assert services.get_upload_throughput_for(cfg)["total_bytes"] == 2
    _run(Service(), cfg)
    # The two videos of this run still count after they are finished.
    assert services.get_upload_throughput_for(cfg)["total_bytes"] == 2
