"""The box's own web page: full screen on the touch display, or on a phone.

No login: it shows table names and progress, nothing else, and only to
somebody in the same network as the box. The one thing that can be changed,
the WLAN, is reserved for the touch display itself.
"""

from __future__ import annotations

import logging
import socket
import threading
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from flask import Flask, Response, jsonify, request, send_from_directory

from upload_box.wifi import Wifi, WifiError

logger = logging.getLogger("upload_box.web")

_STATIC = Path(__file__).parent / "static"


def own_address() -> str:
    """Address of the box in the local network, "" without one."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        try:
            # Only asks the routing table, nothing is sent. The target is a
            # reserved documentation address.
            sock.connect(("192.0.2.1", 9))
            return str(sock.getsockname()[0])
        except OSError:
            return ""


def is_own_screen() -> bool:
    """True for the touch display, False for a phone in the network."""
    return request.remote_addr in ("127.0.0.1", "::1")


def create_app(
    document: Callable[[], Dict[str, Any]], wifi: Optional[Wifi] = None,
) -> Flask:
    app = Flask(__name__, static_folder=str(_STATIC), static_url_path="/static")
    app.config["MAX_CONTENT_LENGTH"] = 16 * 1024

    @app.get("/")
    def index() -> Response:
        return send_from_directory(_STATIC, "status.html")

    @app.get("/api/status")
    def status() -> Response:
        # A phone already knows the address, the display tells it.
        own = is_own_screen()
        return jsonify({
            **document(),
            "address": own_address() if own else "",
            "wifi_setup": own and wifi is not None,
        })

    @app.get("/wlan")
    def wifi_page() -> Response:
        return send_from_directory(_STATIC, "wifi.html")

    @app.route("/api/wifi", methods=["GET", "POST"])
    def wifi_api():
        if wifi is None or not is_own_screen():
            return jsonify({"error": "Nur am Bildschirm der Box möglich."}), 403
        try:
            if request.method == "GET":
                return jsonify(wifi.overview())
            wanted = request.get_json(silent=True)
            if not isinstance(wanted, dict):
                return jsonify({"error": "Ungültige Anfrage."}), 400
            wifi.connect(
                str(wanted.get("ssid", "")), str(wanted.get("password", "")))
            return jsonify({"ok": True})
        except WifiError as exc:
            return jsonify({"error": str(exc)}), 409

    @app.after_request
    def headers(response: Response) -> Response:
        # After an update the screen must not keep showing the old page.
        response.headers["Cache-Control"] = "no-cache"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Content-Security-Policy"] = "default-src 'self'"
        return response

    return app


class WebServer:
    """Runs the app in a background thread."""

    def __init__(self, app: Flask, host: str, port: int) -> None:
        from waitress.server import create_server
        self._server = create_server(app, host=host, port=port, threads=4)
        self.port = int(self._server.effective_port)  # a str at times
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        self._thread = threading.Thread(
            target=self._server.run, name="web", daemon=True)
        self._thread.start()
        logger.info("Status page on port %d", self.port)

    def stop(self) -> None:
        self._server.close()
