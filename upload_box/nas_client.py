"""``ApiClient`` that streams a video instead of loading it into memory.

``requests`` builds a multipart body in RAM. With videos of 3 GB that is
fine on a laptop but not on a Pi, so the one call that sends a file is
replaced here. The endpoint and the request format stay exactly the same.
"""

from __future__ import annotations

import logging
import os
import uuid
from typing import Any, BinaryIO, Callable, Dict, Optional

from upload_box.copier import StorageError
from upload_client.api_client import ApiClient

logger = logging.getLogger("upload_box.nas")

# (connect, answer). While sending, a dead line is noticed by the connect
# timeout; after the last byte the NAS only has to store the file.
TIMEOUT = (10, 300)


class UploadPaused(OSError):
    """The box is shutting down; the upload continues after the next start."""


class NasLink:
    """Is the NAS there? Shared by everything that talks to it."""

    def __init__(self) -> None:
        self.ok: Optional[bool] = None  # None: not tried yet
        self.message = "Verbindung wird geprüft"
        self.unreachable = False        # a network problem, not a refusal

    def set(self, ok: bool, message: str, *, unreachable: bool = False) -> None:
        if message != self.message:
            logger.log(logging.INFO if ok else logging.WARNING, message)
        self.ok, self.message, self.unreachable = ok, message, unreachable


class MultipartFile:
    """A file-like multipart body with a known length."""

    def __init__(
        self,
        relative_name: str,
        filename: str,
        fileobj: BinaryIO,
        *,
        on_bytes: Callable[[int], None],
        should_stop: Callable[[], bool],
    ) -> None:
        boundary = uuid.uuid4().hex
        quoted = "".join(
            f"%{ord(c):02X}" if c in '"\r\n' else c for c in filename)
        self.content_type = f"multipart/form-data; boundary={boundary}"
        self._head = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="relative_name"\r\n\r\n'
            f"{relative_name}\r\n"
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="{quoted}"\r\n'
            f"Content-Type: application/octet-stream\r\n\r\n"
        ).encode("utf-8")
        self._tail = f"\r\n--{boundary}--\r\n".encode("ascii")
        self._file = fileobj
        self._left = os.fstat(fileobj.fileno()).st_size
        self._length = len(self._head) + self._left + len(self._tail)
        self._on_bytes = on_bytes
        self._should_stop = should_stop
        # Why reading failed. ``requests`` turns every OSError it meets while
        # sending into "connection lost", which would blame the network.
        self.problem: Optional[OSError] = None

    def __len__(self) -> int:
        return self._length

    def read(self, size: int = -1) -> bytes:
        try:
            return self._read(size)
        except OSError as exc:
            self.problem = exc
            raise

    def _read(self, size: int) -> bytes:
        if self._should_stop():
            raise UploadPaused("Upload angehalten")
        if self._head:
            part = self._head if size < 0 else self._head[:size]
            self._head = self._head[len(part):]
            return part
        if self._left:
            want = self._left if size < 0 else min(size, self._left)
            try:
                part = self._file.read(want)
            except OSError as exc:
                raise StorageError(f"SSD nicht lesbar: {exc}") from exc
            if not part:
                raise StorageError("Video auf der SSD ist kürzer als erwartet")
            self._left -= len(part)
            self._on_bytes(len(part))
            return part
        part = self._tail if size < 0 else self._tail[:size]
        self._tail = self._tail[len(part):]
        return part


class NasClient(ApiClient):
    def __init__(
        self,
        base_url: str,
        *,
        session: Optional[Any] = None,
        on_bytes: Callable[[int], None] = lambda n: None,
        should_stop: Callable[[], bool] = lambda: False,
        timeout: Any = TIMEOUT,
    ) -> None:
        super().__init__(base_url, session=session, timeout=timeout)
        self._on_bytes = on_bytes
        self._should_stop = should_stop

    def upload_chunk(
        self,
        card_id: int,
        *,
        relative_name: str,
        fileobj: BinaryIO,
        filename: Optional[str] = None,
    ) -> Dict[str, Any]:
        body = MultipartFile(
            relative_name, filename or relative_name, fileobj,
            on_bytes=self._on_bytes, should_stop=self._should_stop)
        try:
            resp = self._session.post(
                self._url(f"/api/upload/{card_id}/chunk"),
                data=body, headers={"Content-Type": body.content_type},
                timeout=self.timeout,
            )
        except OSError:
            if body.problem is not None:
                raise body.problem
            raise
        return self._expect(resp, what="Datei hochladen", codes=(200,))

    def report_status(self, document: Dict[str, Any]) -> None:
        resp = self._session.post(
            self._url("/api/box/status"), json=document, timeout=self.timeout)
        self._expect(resp, what="Stand melden", codes=(200,))
