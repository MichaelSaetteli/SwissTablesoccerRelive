"""Tell Relive every 30 seconds how the box is doing.

Purely informative: nothing on the box waits for it, and a failed report is
simply replaced by the next one.
"""

from __future__ import annotations

import logging
import threading
from typing import Any, Callable, Dict, Optional

from upload_box.config import Credentials
from upload_box.nas_client import NasClient, NasLink
from upload_client.api_client import ApiError, AuthError

logger = logging.getLogger("upload_box.reporter")

REPORT_SECONDS = 30.0
_TIMEOUT = (10, 30)


class Reporter:
    def __init__(
        self,
        server_url: str,
        document: Callable[[], Dict[str, Any]],
        *,
        credentials: Credentials,
        link: NasLink,
        uploading: Callable[[], bool],
        connect: Callable[..., NasClient] = NasClient,
    ) -> None:
        self._server_url = server_url
        self._document = document
        self._credentials = credentials
        self._link = link
        self._uploading = uploading
        self._connect = connect
        self._api: Optional[NasClient] = None  # None: log in first
        self._outdated = False
        self._stopping = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        self._thread = threading.Thread(
            target=self._run, name="reporter", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        # Not joined: a report may hang for its full timeout, and there is
        # nothing to lose.
        self._stopping.set()

    def _run(self) -> None:
        while not self._stopping.is_set():
            try:
                self.report()
            except Exception:  # noqa: BLE001 - the box must never give up
                logger.exception("Unexpected error, trying again")
            self._stopping.wait(REPORT_SECONDS)

    def report(self) -> bool:
        """Send one report. False if it did not arrive."""
        try:
            self._send()
        except AuthError as exc:
            self._result(False, f"Anmeldung an der NAS abgelehnt: {exc}")
        except ApiError as exc:
            if exc.status_code != 404:
                self._result(False, f"NAS meldet einen Fehler: {exc}")
                return False
            # An older Relive without this endpoint: uploads work all the same.
            self._result(True, "Verbunden")
            if not self._outdated:
                logger.warning("Relive does not know /api/box/status yet")
            self._outdated = True
        except OSError as exc:
            logger.info("Report not sent: %s", exc)
            self._api = None
            self._result(False, "NAS nicht erreichbar", unreachable=True)
        else:
            self._outdated = False
            self._result(True, "Verbunden")
            return True
        return False

    def _send(self) -> None:
        if self._api is not None:
            try:
                self._api.report_status(self._document())
                return
            except ApiError as exc:
                if exc.status_code != 401:
                    raise
                self._api = None  # session expired, e.g. Relive restarted
        api = self._connect(self._server_url, timeout=_TIMEOUT)
        api.login(self._credentials.username, self._credentials.password)
        self._api = api
        api.report_status(self._document())

    def _result(self, ok: bool, message: str, *, unreachable: bool = False) -> None:
        # A full line can delay a report. While videos are moving, the
        # uploader knows better whether the NAS is there.
        if not self._uploading():
            self._link.set(ok, message, unreachable=unreachable)
