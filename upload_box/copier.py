"""Copy one card's files to the SSD and verify them.

Every file goes to ``<name>.partial``, is flushed to the disk and only then
renamed (INV-4). A file with its final name is therefore always complete,
even after a power cut; an interrupted file is started again from zero.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Callable, List

from upload_box.jobs import PARTIAL_SUFFIX, IngestJob, JobFile, JobStore, fsync_dir

logger = logging.getLogger("upload_box.copier")

_BLOCK = 4 * 1024 * 1024
_MTIME_TOLERANCE_NS = 2_000_000_000  # FAT stores mtimes in 2 s steps


class SourceError(OSError):
    """Reading from the card failed (pulled, or damaged)."""


class StorageError(OSError):
    """Writing to the SSD failed (unplugged, full, or damaged)."""


class CopyStopped(Exception):
    """Copying was asked to stop; the job resumes later."""


def _is_complete(path: Path, file: JobFile) -> bool:
    try:
        stat = path.stat()
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise StorageError(f"SSD nicht lesbar: {exc}") from exc
    return (
        stat.st_size == file.size
        and abs(stat.st_mtime_ns - file.mtime_ns) <= _MTIME_TOLERANCE_NS
    )


def _copy_file(
    source: Path,
    target: Path,
    file: JobFile,
    on_bytes: Callable[[int], None],
    should_stop: Callable[[], bool],
) -> None:
    partial = target.with_name(target.name + PARTIAL_SUFFIX)
    try:
        src = source.open("rb", buffering=0)
    except OSError as exc:
        raise SourceError(f"{file.rel}: {exc}") from exc
    with src:
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            dst = partial.open("wb", buffering=0)
        except OSError as exc:
            raise StorageError(f"SSD nicht beschreibbar: {exc}") from exc
        copied = 0
        try:
            with dst:
                while True:
                    if should_stop():
                        raise CopyStopped()
                    try:
                        block = src.read(_BLOCK)
                    except OSError as exc:
                        raise SourceError(f"{file.rel}: {exc}") from exc
                    if not block:
                        break
                    view = memoryview(block)
                    while view:
                        view = view[dst.write(view):]
                    copied += len(block)
                    on_bytes(len(block))
                if copied != file.size:
                    raise SourceError(
                        f"{file.rel}: {copied} statt {file.size} Bytes gelesen")
                os.fsync(dst.fileno())
            os.utime(partial, ns=(file.mtime_ns, file.mtime_ns))
            os.replace(partial, target)
            fsync_dir(target.parent)
        except (SourceError, CopyStopped):
            raise
        except OSError as exc:
            raise StorageError(f"SSD nicht beschreibbar: {exc}") from exc


def copy_job(
    store: JobStore,
    job: IngestJob,
    card_root: Path,
    *,
    on_bytes: Callable[[int], None] = lambda n: None,
    should_stop: Callable[[], bool] = lambda: False,
) -> None:
    """Copy whatever *job* is still missing.

    An unreadable file does not hold up the others: everything that can be
    saved is saved first, then ``SourceError`` reports what is missing.
    """
    failed: List[str] = []
    for file in job.files:
        if should_stop():
            raise CopyStopped()
        if file.done:
            continue
        if not store.has_folder(job):
            raise StorageError("SSD nicht gefunden")
        target = store.path_of(job, file)
        if _is_complete(target, file):
            on_bytes(file.size)  # finished just before a power cut
        else:
            sent = 0

            def count(n: int) -> None:
                nonlocal sent
                sent += n
                on_bytes(n)

            try:
                _copy_file(
                    Path(card_root) / file.rel, target, file, count,
                    should_stop)
            except SourceError as exc:
                logger.warning("%s: %s", job.id, exc)
                on_bytes(-sent)
                failed.append(file.rel)
                continue
        try:
            store.mark_done(job, file)
        except OSError as exc:
            raise StorageError(f"SSD nicht beschreibbar: {exc}") from exc
    if failed:
        raise SourceError(
            f"{len(failed)} von {len(job.files)} Videos nicht lesbar "
            f"(z.B. {failed[0]})")


def verify_job(store: JobStore, job: IngestJob) -> None:
    """Check count and size of all files on the SSD. Raises ``StorageError``.

    A file that is missing or has the wrong size loses its "done" mark, so
    the next attempt copies it again.
    """
    bad = [
        f for f in job.files if not _is_complete(store.path_of(job, f), f)
    ]
    if not bad:
        return
    for file in bad:
        file.done = False
    try:
        store.save(job)
    except OSError as exc:
        raise StorageError(f"SSD nicht beschreibbar: {exc}") from exc
    raise StorageError(
        f"Prüfung fehlgeschlagen: {len(bad)} von {len(job.files)} Videos "
        f"fehlen auf der SSD oder haben die falsche Grösse")
