"""Which way to the NAS: straight through the home network, or Tailscale.

Tailscale always works, but encrypting costs the NAS about half the speed.
At home that is wasted, so there the videos go straight to its local address.

That address comes from Tailscale itself. A ping proves, at this moment and
with the key of the NAS, where the NAS answers. Simply trying the known home
address would not do: in a hall the same address can belong to a stranger,
who would then be sent the Relive password.
"""

from __future__ import annotations

import ipaddress
import logging
import re
import subprocess
import time
import urllib.request
from typing import Callable, Optional
from urllib.parse import urlsplit

logger = logging.getLogger("upload_box.route")

# After trouble on the direct way, the next attempts take Tailscale.
AVOID_SECONDS = 120.0

# "pong from nas (100.64.0.1) via 192.168.1.20:41641 in 11ms". A relayed
# answer says "via DERP(fra)", so it does not match.
_DIRECT_PONG = re.compile(r" via (\d+\.\d+\.\d+\.\d+):\d+ in ")


def is_relive(url: str) -> bool:
    try:
        with urllib.request.urlopen(f"{url}/login", timeout=6) as response:
            return b'name="password"' in response.read(20_000)
    except (OSError, ValueError):
        return False


def tailscale_ping(host: str) -> str:
    """Stops at the first direct answer. Empty string without Tailscale."""
    try:
        return subprocess.run(
            ["tailscale", "ping", "--c=5", "--timeout=2s", host],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, timeout=20, encoding="utf-8",
            errors="replace").stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def local_address(pongs: str) -> Optional[str]:
    """Where the NAS answered, if that was inside a private network."""
    found = _DIRECT_PONG.findall(pongs)
    if not found:
        return None
    try:
        address = ipaddress.ip_address(found[-1])
    except ValueError:
        return None
    return str(address) if address.is_private else None


class Route:
    def __init__(
        self,
        server_url: str,
        *,
        ping: Callable[[str], str] = tailscale_ping,
        answers: Callable[[str], bool] = is_relive,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._server_url = server_url
        self._ping = ping
        self._answers = answers
        self._clock = clock
        self._avoid_until = float("-inf")
        self._last = ""

    def pick(self) -> str:
        """The address to use now. Asked again for every card."""
        url = self._direct() or self._server_url
        if url != self._last:
            logger.info(
                "Way to the NAS: %s", "configured address"
                if url == self._server_url else f"direct, {url}")
            self._last = url
        return url

    def failed(self, url: str) -> None:
        """The connection to *url* broke."""
        if url != self._server_url:
            self._avoid_until = self._clock() + AVOID_SECONDS

    def _direct(self) -> Optional[str]:
        server = urlsplit(self._server_url)
        # https: the certificate is not valid for the bare address.
        if server.scheme != "http" or not server.hostname:
            return None
        if self._clock() < self._avoid_until:
            return None
        address = local_address(self._ping(server.hostname))
        if address is None:
            return None
        url = f"http://{address}:{server.port or 80}"
        # The firewall of the NAS may allow Relive through Tailscale only.
        return url if self._answers(url) else None
