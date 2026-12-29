"""Tests for pipeline.organize_folders."""

from __future__ import annotations

from pathlib import Path

import pytest

from pipeline.organize_folders import (
    chunk,
    list_mp4_files,
    organize_root,
    split_folder,
)
from tests.conftest import make_mp4


def _make_folder_with_mp4s(parent: Path, name: str, count: int) -> Path:
    folder = parent / name
    folder.mkdir(parents=True)
    for i in range(1, count + 1):
        make_mp4(folder, f"original_{i:03d}.mp4")
    return folder


# ---- chunk ----------------------------------------------------------------

def test_chunk_exact_multiple() -> None:
    files = [Path(f"f{i}") for i in range(48)]
    groups = chunk(files, 24)
    assert len(groups) == 2
    assert all(len(g) == 24 for g in groups)


def test_chunk_with_remainder() -> None:
    files = [Path(f"f{i}") for i in range(50)]
    groups = chunk(files, 24)
    assert [len(g) for g in groups] == [24, 24, 2]


def test_chunk_invalid_size() -> None:
    with pytest.raises(ValueError):
        chunk([Path("a")], 0)


# ---- split_folder ---------------------------------------------------------

def test_split_folder_under_threshold_unchanged(tmp_path: Path) -> None:
    folder = _make_folder_with_mp4s(tmp_path, "ET03", 20)

    result = split_folder(folder, max_files=24)

    assert result == [folder]
    assert folder.is_dir()
    assert len(list_mp4_files(folder)) == 20


def test_split_folder_over_threshold_creates_subfolders(tmp_path: Path) -> None:
    folder = _make_folder_with_mp4s(tmp_path, "ET03", 48)

    result = split_folder(folder, max_files=24)

    names = [p.name for p in result]
    assert names == ["ET03_1", "ET03_2"]
    for sub in result:
        assert len(list_mp4_files(sub)) == 24
    assert not folder.exists()  # original empty -> removed


def test_split_folder_with_remainder(tmp_path: Path) -> None:
    folder = _make_folder_with_mp4s(tmp_path, "ET05", 50)

    result = split_folder(folder, max_files=24)

    counts = [len(list_mp4_files(sub)) for sub in result]
    assert counts == [24, 24, 2]


def test_split_folder_keeps_alphabetical_order(tmp_path: Path) -> None:
    folder = tmp_path / "ET03"
    folder.mkdir()
    for name in ["c.mp4", "a.mp4", "b.mp4"]:
        make_mp4(folder, name)

    result = split_folder(folder, max_files=2)

    # Sorted alphabetically: a, b, c -> first group [a,b], second [c]
    first = [p.name for p in list_mp4_files(result[0])]
    second = [p.name for p in list_mp4_files(result[1])]
    assert first == ["a.mp4", "b.mp4"]
    assert second == ["c.mp4"]


def test_split_folder_not_a_directory(tmp_path: Path) -> None:
    file_path = make_mp4(tmp_path, "not_a_folder.mp4")
    with pytest.raises(NotADirectoryError):
        split_folder(file_path)


# ---- organize_root --------------------------------------------------------

def test_organize_root_handles_mixed_folders(tmp_path: Path) -> None:
    eingang = tmp_path / "eingang"
    eingang.mkdir()
    _make_folder_with_mp4s(eingang, "ET03", 50)  # will split to 3
    _make_folder_with_mp4s(eingang, "ET04", 10)  # untouched
    # A non-folder entry should be ignored
    make_mp4(eingang, "stray.mp4")

    result = organize_root(eingang, max_files=24)
    names = sorted(p.name for p in result)

    assert names == ["ET03_1", "ET03_2", "ET03_3", "ET04"]


def test_organize_root_missing(tmp_path: Path) -> None:
    with pytest.raises(NotADirectoryError):
        organize_root(tmp_path / "missing")


# ---- split by length (YouTube: 12 h per video) ----------------------------

HOUR = 3600.0


def _split_hours(tmp_path: Path, clips: list) -> list:
    folder = _make_folder_with_mp4s(tmp_path, "ET03", len(clips))
    lengths = dict(zip([f.name for f in list_mp4_files(folder)], clips))
    parts = split_folder(folder, max_files=24, max_seconds=12 * HOUR,
                         prober=lambda f: lengths[f.name])
    return [(p.name, sum(lengths[f.name] for f in list_mp4_files(p)) / HOUR)
            for p in parts]


def test_28_hours_become_12_12_and_4(tmp_path: Path) -> None:
    assert _split_hours(tmp_path, [HOUR / 2] * 56) == [
        ("ET03_1", 12), ("ET03_2", 12), ("ET03_3", 4)]


def test_exactly_12_hours_stay_one_video(tmp_path: Path) -> None:
    # Lengths of a real card from the NAS.
    clips = [1800.96] * 22 + [1789.44] * 2
    assert [name for name, _ in _split_hours(tmp_path, clips)] == ["ET03"]


def test_long_clips_are_split_below_24_files(tmp_path: Path) -> None:
    assert _split_hours(tmp_path, [HOUR] * 20) == [("ET03_1", 12), ("ET03_2", 8)]


def test_short_clips_are_not_split_at_24_files(tmp_path: Path) -> None:
    assert _split_hours(tmp_path, [HOUR / 6] * 60) == [("ET03", 10)]


def test_a_part_never_exceeds_the_limit_and_keeps_the_order(tmp_path: Path) -> None:
    parts = _split_hours(tmp_path, [0.7 * HOUR] * 40)
    assert [round(h, 1) for _, h in parts] == [11.9, 11.9, 4.2]


def test_unknown_length_falls_back_to_the_file_count(tmp_path: Path) -> None:
    folder = _make_folder_with_mp4s(tmp_path, "ET03", 27)
    parts = split_folder(folder, max_files=24, max_seconds=12 * HOUR,
                         prober=lambda f: None)
    assert [len(list_mp4_files(p)) for p in parts] == [24, 3]
