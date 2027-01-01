"""Which output videos are already on YouTube.

``upload_status_*.json`` describes the last run only and is reset by the
next one. This file outlives the runs, so an upload can skip finished
videos and continue after an abort instead of starting over.

One file per discipline, next to the config::

    uploaded_videos_doppel.json
    {
      "videos":    {"2026 STS2 T01 Seetal Doppel.mp4": {"size_bytes": ..., ...}},
      "playlists": {"2026 STS2 Seetal | STS Seetal Doppel": "PL..."}
    }

A video counts as uploaded when name *and* size match: a table merged
again with more cards keeps its name but is a different video.

An unreadable file raises ``UploadHistoryError``. Treating it as empty
would upload a whole tournament twice.
"""

from __future__ import annotations

import json
import os
import sys
import threading
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Dict, Iterator

from pipeline.config_loader import PipelineConfig
from pipeline.status_file import now_iso

sys.stdout.reconfigure(encoding="utf-8")


class UploadHistoryError(RuntimeError):
    """The list of uploaded videos exists but cannot be read."""


@dataclass
class UploadedVideo:
    size_bytes: int
    video_id: str
    title: str = ""
    playlist_id: str = ""
    # False while the video is on YouTube but adding it to its playlist failed.
    in_playlist: bool = True
    uploaded_at: str = ""
    # Set by the operator to upload the video once more.
    again: bool = False


@dataclass
class UploadHistory:
    videos: Dict[str, UploadedVideo] = field(default_factory=dict)
    playlists: Dict[str, str] = field(default_factory=dict)

    def is_uploaded(self, name: str, size_bytes: int) -> bool:
        """True if an upload run should skip this file."""
        entry = self.videos.get(name)
        return (
            entry is not None
            and not entry.again
            and entry.size_bytes == size_bytes
        )


def upload_history_path_for(config: PipelineConfig) -> Path:
    if config.source_path is None:
        raise ValueError(
            "config.source_path is None - cannot derive upload history path"
        )
    return (
        config.source_path.parent
        / f"uploaded_videos_{config.discipline.lower()}.json"
    )


def playlist_key(config: PipelineConfig, title: str) -> str:
    """Same title in another year must not continue last year's playlist."""
    consts = config.filename_constants
    return f"{consts.jahr} {consts.sts_nummer} {consts.turniername} | {title}"


# ---------------------------------------------------------------------------
# Read / write
# ---------------------------------------------------------------------------

# Every change is load + modify + save under this lock, so a click on
# "Nochmals hochladen" during an upload cannot drop a fresh entry.
_lock = threading.Lock()


def load_upload_history(path: Path) -> UploadHistory:
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return UploadHistory()
    except OSError as exc:
        raise _unreadable(path, exc) from exc

    known = {f.name for f in fields(UploadedVideo)}
    try:
        data = json.loads(raw)
        return UploadHistory(
            videos={
                name: UploadedVideo(
                    **{k: v for k, v in entry.items() if k in known}
                )
                for name, entry in data["videos"].items()
            },
            playlists=dict(data["playlists"]),
        )
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise _unreadable(path, exc) from exc


def _unreadable(path: Path, exc: Exception) -> UploadHistoryError:
    return UploadHistoryError(
        f"Die Liste der hochgeladenen Videos ist nicht lesbar ({path}: {exc}). "
        f"Es wird nichts hochgeladen, damit keine Videos doppelt auf YouTube "
        f"landen."
    )


@contextmanager
def _changing(path: Path) -> Iterator[UploadHistory]:
    with _lock:
        history = load_upload_history(path)
        yield history
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        with tmp.open("w", encoding="utf-8") as fh:
            json.dump(asdict(history), fh, ensure_ascii=False, indent=2)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)


def record_video(
    path: Path, name: str, *, size_bytes: int, video_id: str,
    title: str, playlist_id: str,
) -> None:
    """Remember a finished upload that is not in its playlist yet."""
    with _changing(path) as history:
        history.videos[name] = UploadedVideo(
            size_bytes=size_bytes,
            video_id=video_id,
            title=title,
            playlist_id=playlist_id,
            in_playlist=not playlist_id,
            uploaded_at=now_iso(),
        )


def record_in_playlist(path: Path, name: str, playlist_id: str) -> None:
    with _changing(path) as history:
        history.videos[name].playlist_id = playlist_id
        history.videos[name].in_playlist = True


def record_playlist(path: Path, key: str, playlist_id: str) -> None:
    with _changing(path) as history:
        history.playlists[key] = playlist_id


def set_upload_again(path: Path, name: str, again: bool) -> bool:
    """Mark a video for another upload. False if it was never uploaded."""
    with _changing(path) as history:
        entry = history.videos.get(name)
        if entry is None:
            return False
        entry.again = again
        return True
