"""WLAN through NetworkManager, for the touch display.

The password goes into a root-only profile file and never onto a command
line, where every process on the box could read it.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import threading
import uuid
from dataclasses import asdict, dataclass
from functools import partial
from pathlib import Path
from typing import Any, Dict, List, Optional

from upload_box.devices import Runner, run_command

logger = logging.getLogger("upload_box.wifi")

PROFILES = Path("/etc/NetworkManager/system-connections")

OPEN, PASSWORD, UNSUPPORTED = "open", "password", "unsupported"

# nmcli has to give up before ``run_command`` kills it.
_CONNECT_SECONDS = 40
_run_patiently = partial(run_command, timeout=_CONNECT_SECONDS + 10.0)


class WifiError(Exception):
    """Message is meant for the operator."""


@dataclass(frozen=True)
class Network:
    ssid: str
    signal: int      # 0..100
    security: str    # OPEN, PASSWORD, UNSUPPORTED
    active: bool
    wpa3_only: bool = False


def split_fields(line: str) -> List[str]:
    """One line of ``nmcli --terse``: ``:`` separates, ``\\`` escapes."""
    fields, current, chars = [], "", iter(line)
    for char in chars:
        if char == "\\":
            current += next(chars, "")
        elif char == ":":
            fields.append(current)
            current = ""
        else:
            current += char
    return fields + [current]


def _security(text: str) -> str:
    words = set(text.replace("--", "").split())
    if not words:
        return OPEN
    if "802.1X" in words or not words & {"WPA1", "WPA2", "WPA3"}:
        return UNSUPPORTED  # company login, WEP and the like
    return PASSWORD


def _escape(value: str) -> str:
    """Escape for a GLib key file, where blanks at the ends get lost."""
    value = value.replace("\\", "\\\\")
    inner = value.strip(" ")
    if not inner:
        return "\\s" * len(value)
    start = len(value) - len(value.lstrip(" "))
    end = len(value) - len(value.rstrip(" "))
    return "\\s" * start + inner + "\\s" * end


def profile_name(ssid: str) -> str:
    return "sts-box-" + hashlib.sha256(ssid.encode("utf-8")).hexdigest()[:12]


def profile(network: Network, password: str) -> str:
    """NetworkManager key file for one network."""
    name = profile_name(network.ssid)
    # As bytes: any name works, whatever characters it contains.
    ssid = "".join(f"{byte};" for byte in network.ssid.encode("utf-8"))
    lines = [
        "[connection]", f"id={name}",
        f"uuid={uuid.uuid5(uuid.NAMESPACE_DNS, name)}",
        "type=wifi", "autoconnect=true", "",
        "[wifi]", "mode=infrastructure", f"ssid={ssid}", "",
    ]
    if network.security == PASSWORD:
        lines += [
            "[wifi-security]",
            f"key-mgmt={'sae' if network.wpa3_only else 'wpa-psk'}",
            f"psk={_escape(password)}", "",
        ]
    lines += ["[ipv4]", "method=auto", "", "[ipv6]", "method=auto", ""]
    return "\n".join(lines)


def check_password(password: str) -> None:
    if re.fullmatch(r"[ -~]{8,63}", password):
        return
    if re.fullmatch(r"[0-9A-Fa-f]{64}", password):
        return
    raise WifiError("Das Passwort hat 8 bis 63 Zeichen, ohne Umlaute.")


class Wifi:
    def __init__(self, run: Runner = _run_patiently, profiles: Path = PROFILES) -> None:
        self._run = run
        self._profiles = Path(profiles)
        self._busy = threading.Lock()

    def networks(self) -> List[Network]:
        """Visible networks, the connected one first, then by signal."""
        try:
            out = self._run([
                "nmcli", "--terse", "--escape", "yes",
                "--fields", "IN-USE,SIGNAL,SECURITY,SSID",
                "device", "wifi", "list", "--rescan", "auto"])
        except OSError as exc:
            logger.warning("%s", exc)
            raise WifiError("WLAN ist nicht verfügbar.") from exc
        best: Dict[str, Network] = {}
        for line in out.splitlines():
            fields = split_fields(line)
            if len(fields) != 4 or not fields[3]:
                continue  # hidden network
            in_use, signal, security, ssid = fields
            words = set(security.split())
            network = Network(
                ssid=ssid, signal=int(signal or 0),
                security=_security(security), active=in_use == "*",
                wpa3_only="WPA3" in words and not words & {"WPA1", "WPA2"})
            known = best.get(ssid)
            # One network can have several access points.
            if known is None or (network.active, network.signal) > (
                    known.active, known.signal):
                best[ssid] = network
        return sorted(best.values(), key=lambda n: (not n.active, -n.signal))

    def overview(self) -> Dict[str, Any]:
        networks = self.networks()
        return {
            "wired": self._wired(),
            "networks": [asdict(n) for n in networks],
        }

    def _wired(self) -> bool:
        try:
            out = self._run([
                "nmcli", "--terse", "--fields", "TYPE,STATE", "device"])
        except OSError:
            return False
        return "ethernet:connected" in out.splitlines()

    def connect(self, ssid: str, password: str) -> None:
        """Connect and remember the network. A failed try leaves no trace."""
        if not self._busy.acquire(blocking=False):
            raise WifiError("Es läuft schon ein Verbindungsversuch.")
        try:
            self._connect(ssid, password)
        finally:
            self._busy.release()

    def _connect(self, ssid: str, password: str) -> None:
        network = next((n for n in self.networks() if n.ssid == ssid), None)
        if network is None:
            raise WifiError("Dieses WLAN ist nicht mehr in Reichweite.")
        if network.security == UNSUPPORTED:
            raise WifiError("Diese Art von WLAN wird nicht unterstützt.")
        if network.security == PASSWORD:
            check_password(password)

        name = profile_name(ssid)
        path = self._profiles / f"{name}.nmconnection"
        before: Optional[bytes] = path.read_bytes() if path.exists() else None
        try:
            _write_private(path, profile(network, password).encode("utf-8"))
            self._run(["nmcli", "connection", "load", str(path)])
            self._run(["nmcli", "--wait", str(_CONNECT_SECONDS),
                       "connection", "up", "id", name])
        except OSError as exc:
            logger.warning("WLAN: %s", exc)
            self._undo(path, before)
            raise WifiError(
                "Verbindung hat nicht geklappt. Stimmt das Passwort?"
                if network.security == PASSWORD
                else "Verbindung hat nicht geklappt.") from exc
        logger.info("WLAN connected")

    def _undo(self, path: Path, before: Optional[bytes]) -> None:
        try:
            if before is None:
                path.unlink(missing_ok=True)
            else:
                _write_private(path, before)
            self._run(["nmcli", "connection", "reload"])
        except OSError as exc:
            logger.warning("WLAN profile not restored: %s", exc)


def _write_private(path: Path, content: bytes) -> None:
    """Atomic, and never readable for anybody else, not even briefly."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.unlink(missing_ok=True)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(content)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
