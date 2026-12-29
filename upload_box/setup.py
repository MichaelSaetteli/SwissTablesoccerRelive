"""Guided setup of a fresh Pi. Started by ``deploy/box/install.sh``.

Asks one question after the other, checks every answer for real, and skips
what is already done, so it can be started again at any time.
"""

from __future__ import annotations

import getpass
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

from upload_box.update import BASE, CONFIG, Updater, UpdateError, ask_status, status_url

CREDENTIALS = CONFIG.with_name("credentials.json")
SSD_LABEL = "STS-SSD"
STORAGE_ROOT = Path("/mnt/sts-ssd")
SCREEN_USER = "sts-screen"
RELIVE_PORT = 8080
WIPE_WORD = "FORMATIEREN"  # typeable on any keyboard layout
STEPS = 6

# NAME is what makes lsblk nest partitions below their disk. Without it a disk
# would look unused although one of its partitions is mounted.
_LSBLK = "NAME,PATH,TYPE,TRAN,RM,SIZE,MODEL,FSTYPE,LABEL,UUID,MOUNTPOINTS"


class Stop(Exception):
    """Cannot go on; the message says what to do."""


# -- small helpers -----------------------------------------------------------

def run(*cmd: str, stdin: str = "") -> str:
    done = subprocess.run(
        list(cmd), input=stdin, capture_output=True, text=True,
        env={**os.environ, "DEBIAN_FRONTEND": "noninteractive"})
    if done.returncode:
        raise Stop(f"«{cmd[0]}» meldet einen Fehler: {done.stderr.strip()[-400:]}")
    return done.stdout


def say(text: str = "") -> None:
    print(text, flush=True)


def step(number: int, title: str) -> None:
    say(f"\n{number} von {STEPS}  {title}\n" + "-" * 50)


def ask(question: str, default: str = "") -> str:
    hint = f" [Enter = {default}]" if default else ""
    return input(f"{question}{hint}: ").strip() or default


def yes(question: str) -> bool:
    while True:
        answer = input(f"{question} (j/n): ").strip().lower()
        if answer in ("j", "ja"):
            return True
        if answer in ("n", "nein"):
            return False


def write_private(path: Path, document: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.unlink(missing_ok=True)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(document, fh, indent=2)
        fh.write("\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def read_json(path: Path) -> Dict[str, Any]:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return document if isinstance(document, dict) else {}


# -- 1: software ---------------------------------------------------------------

def install_software(updater: Updater) -> None:
    step(1, "Programme installieren")
    say("Das läuft von selbst und dauert ein paar Minuten.")
    sha = updater.fetch()
    release = updater.unpack(sha)
    updater.install_packages(release)
    updater.switch(sha)
    say(f"Erledigt. Version: {(release / 'VERSION').read_text().strip()}")


# -- 2: SSD --------------------------------------------------------------------

def _walk(device: Dict[str, Any]) -> List[Dict[str, Any]]:
    out = [device]
    for child in device.get("children") or []:
        out += _walk(child)
    return out


def _is(value: object) -> bool:
    return value in (True, 1, "1")


def prepared_ssd(devices: Sequence[Dict[str, Any]]) -> Optional[str]:
    """UUID of an SSD this setup has formatted before."""
    for disk in devices:
        for part in _walk(disk):
            if part.get("label") == SSD_LABEL and part.get("fstype") == "ext4":
                return part.get("uuid")
    return None


def ssd_candidates(devices: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """USB disks that are neither a card reader nor in use by the system."""
    found = []
    for disk in devices:
        if disk.get("type") != "disk" or disk.get("tran") != "usb":
            continue
        if _is(disk.get("rm")) or not int(disk.get("size") or 0):
            continue
        in_use = any(
            m for part in _walk(disk) for m in part.get("mountpoints") or [])
        if not in_use:
            found.append(disk)
    return found


def describe(disk: Dict[str, Any]) -> str:
    size = int(disk["size"]) / 1e9
    text = f"{(disk.get('model') or 'Unbekanntes Modell').strip()}, {size:.0f} GB"
    parts = [p for p in _walk(disk) if p.get("fstype")]
    if not parts:
        return text + ", leer"
    names = ", ".join(
        f"«{p['label']}»" if p.get("label") else f"ohne Namen ({p['fstype']})"
        for p in parts)
    return f"{text}, darauf: {names}"


def list_disks(*only: str) -> List[Dict[str, Any]]:
    out = run("lsblk", "--json", "--bytes", "-o", _LSBLK, *only)
    return json.loads(out)["blockdevices"]


def format_ssd(disk: str) -> str:
    """Erase *disk* and return the UUID of its new file system."""
    run("sfdisk", "--quiet", "--wipe", "always", "--wipe-partitions", "always",
        disk, stdin="label: gpt\n,,L\n")
    part = _wait_for_partition(disk)
    # No blocks reserved for root: the box is the only user.
    run("mkfs.ext4", "-q", "-F", "-m", "0", "-L", SSD_LABEL, part)
    run("udevadm", "settle")
    return run("blkid", "-s", "UUID", "-o", "value", part).strip()


def _wait_for_partition(disk: str, seconds: float = 20) -> str:
    """The kernel sees the new partition a moment later, or on request."""
    end = time.monotonic() + seconds
    while True:
        subprocess.run(["udevadm", "settle"])
        parts = [p["path"] for d in list_disks(disk) for p in _walk(d)
                 if p["type"] == "part"]
        if parts:
            return parts[0]
        if time.monotonic() > end:
            raise Stop("Die SSD reagiert nicht. Bitte aus- und wieder einstecken.")
        subprocess.run(["partx", "--update", disk], capture_output=True)
        time.sleep(1)


def prepare_ssd() -> str:
    step(2, "SSD vorbereiten")
    while True:
        devices = list_disks()
        uuid = prepared_ssd(devices)
        if uuid:
            say("Die SSD ist schon eingerichtet und bleibt, wie sie ist.")
            return uuid
        candidates = ssd_candidates(devices)
        if len(candidates) == 1:
            break
        if candidates:
            say("Es stecken mehrere Laufwerke. Bitte nur die SSD der Box "
                "eingesteckt lassen.")
        else:
            say("Keine SSD gefunden. Bitte die SSD an einen blauen "
                "USB-Anschluss des Pi stecken.")
        input("Danach Enter drücken.")
        time.sleep(3)
    disk = candidates[0]
    say(f"Gefunden: {describe(disk)}")
    say("Für die Box muss diese SSD neu formatiert werden. "
        "Alles darauf geht verloren, das lässt sich nicht rückgängig machen.")
    if ask(f"Zum Bestätigen {WIPE_WORD} eintippen, sonst Enter") != WIPE_WORD:
        raise Stop("Die SSD wurde nicht verändert. Ohne SSD geht es nicht weiter.")
    uuid = format_ssd(disk["path"])
    say("Erledigt, die SSD ist bereit.")
    return uuid


# -- 3: Tailscale ----------------------------------------------------------------

def tailscale_status() -> Dict[str, Any]:
    try:
        return json.loads(run("tailscale", "status", "--json"))
    except (Stop, OSError, ValueError):
        return {}


def install_tailscale() -> None:
    system = dict(
        line.split("=", 1) for line in
        Path("/etc/os-release").read_text(encoding="utf-8").splitlines()
        if "=" in line)
    name = system.get("VERSION_CODENAME", "trixie").strip('"')
    source = f"https://pkgs.tailscale.com/stable/debian/{name}"
    keyring = "/usr/share/keyrings/tailscale-archive-keyring.gpg"
    run("curl", "-fsSL", f"{source}.noarmor.gpg", "-o", keyring)
    run("curl", "-fsSL", f"{source}.tailscale-keyring.list",
        "-o", "/etc/apt/sources.list.d/tailscale.list")
    run("apt-get", "update", "-qq")
    run("apt-get", "install", "-y", "-qq", "tailscale")


def connect_tailscale() -> None:
    step(3, "Gesicherte Verbindung zur NAS (Tailscale)")
    if shutil.which("tailscale") is None:
        say("Tailscale wird installiert.")
        install_tailscale()
    if tailscale_status().get("BackendState") == "Running":
        say("Schon verbunden.")
        return
    say("Gleich erscheint ein Link und darunter ein QR-Code.")
    say("a) Link am PC öffnen oder den Code mit dem Handy scannen.")
    say("b) Mit deinem Tailscale-Konto anmelden und die Box bestätigen.")
    say("c) Hierher zurückkommen, es geht von selbst weiter.\n")
    # Output goes straight to the screen: it contains the link.
    code = subprocess.run([
        "tailscale", "up", "--qr", "--ssh", "--hostname=sts-upload-box",
        "--advertise-tags=tag:upload-box"]).returncode
    if code or tailscale_status().get("BackendState") != "Running":
        raise Stop(
            "Tailscale ist nicht verbunden. Steht oben «tags are invalid or "
            "not permitted», fehlt die Regel für die Box in Tailscale: "
            "docs/UPLOAD_BOX_INSTALLATION.md, Abschnitt «Tailscale».")
    say("Verbunden.")


# -- 4: Relive -------------------------------------------------------------------

def is_relive(url: str) -> bool:
    try:
        with urllib.request.urlopen(f"{url}/login", timeout=6) as response:
            return b'name="password"' in response.read(20_000)
    except (OSError, ValueError):
        return False


def find_relive(status: Dict[str, Any]) -> str:
    """Try every device in the Tailscale network for a Relive login page."""
    for peer in (status.get("Peer") or {}).values():
        name = str(peer.get("DNSName", "")).rstrip(".")
        if name and peer.get("Online") and is_relive(f"http://{name}:{RELIVE_PORT}"):
            return f"http://{name}:{RELIVE_PORT}"
    return ""


def login_problem(url: str, username: str, password: str) -> str:
    """Log in for real. Empty string if it worked."""
    from upload_box.nas_client import NasClient
    from upload_client.api_client import ApiError, AuthError
    try:
        api = NasClient(url, timeout=(10, 20))
        api.login(username, password)
        api.active_tournament()
    except AuthError:
        return "Benutzername oder Passwort stimmt nicht."
    except ApiError as exc:
        return str(exc)
    except OSError:
        return "Relive ist nicht erreichbar."
    return ""


def connect_relive() -> str:
    step(4, "Anmeldung bei Relive")
    url = str(read_json(CONFIG).get("server_url") or "")
    old = read_json(CREDENTIALS)
    if url and old and not login_problem(
            url, str(old.get("username")), str(old.get("password"))):
        say(f"Schon eingerichtet, die Anmeldung an {url} klappt.")
        return url

    say("Relive wird gesucht.")
    url = find_relive(tailscale_status())
    while not (url and is_relive(url)):
        say("Relive nicht gefunden. Läuft die NAS, und ist Tailscale darauf "
            "installiert und angemeldet?")
        name = ask("Adresse der NAS in Tailscale, oder Enter für nochmals suchen")
        if name:
            url = name if "://" in name else f"http://{name}:{RELIVE_PORT}"
        else:
            url = find_relive(tailscale_status())
    say(f"Gefunden: {url}")

    say("Jetzt deine Anmeldung für Relive. Die Box braucht sie zum Hochladen.")
    while True:
        username = ask("Benutzername", "admin")
        password = getpass.getpass("Passwort (bleibt unsichtbar): ")
        problem = login_problem(url, username, password)
        if not problem:
            break
        say(f"{problem} Bitte nochmals.")
    write_private(CREDENTIALS, {"username": username, "password": password})
    say("Stimmt, die Anmeldung klappt.")
    return url


# -- 5: services -------------------------------------------------------------------

def write_config(ssd_uuid: str, server_url: str) -> None:
    config = read_json(CONFIG)  # keep what was adjusted by hand
    config.update({
        "storage_root": str(STORAGE_ROOT),
        "storage_device": f"/dev/disk/by-uuid/{ssd_uuid}",
        "server_url": server_url,
        "credentials_file": str(CREDENTIALS),
        "web_port": 80,
    })
    write_private(CONFIG, config)


def is_enabled(unit: str) -> bool:
    return subprocess.run(
        ["systemctl", "is-enabled", "--quiet", unit]).returncode == 0


def enable_services(updater: Updater) -> None:
    step(5, "Autostart und Bildschirm")
    if is_enabled("lightdm.service"):
        say("Auf dem Pi startet der normale Desktop. Die Box braucht den "
            "Bildschirm für ihre eigene Seite.")
        if not yes("Desktop beim Start ausschalten?"):
            raise Stop("Ohne den Bildschirm geht es nicht weiter.")
        run("systemctl", "disable", "--now", "lightdm.service")
    if shutil.which("raspi-config"):
        # Without a country the WLAN stays off.
        run("raspi-config", "nonint", "do_wifi_country", "CH")
    if subprocess.run(["id", SCREEN_USER], capture_output=True).returncode:
        run("useradd", "--system", "--create-home",
            "--groups", "video,input,render", SCREEN_USER)
    updater.install_units()
    run("systemctl", "set-default", "graphical.target")
    run("systemctl", "enable", "sts-upload-box.service",
        "sts-upload-box-screen.service", "sts-upload-box-update.timer")
    run("systemctl", "restart", "sts-upload-box.service")
    run("systemctl", "start", "sts-upload-box-update.timer")
    run("systemctl", "restart", "--no-block", "sts-upload-box-screen.service")
    say("Erledigt. Die Box startet ab jetzt von selbst.")


# -- 6: check ----------------------------------------------------------------------

def final_check(
    status: Callable[[], Optional[Dict[str, Any]]], seconds: float = 60,
) -> bool:
    step(6, "Kontrolle")
    end = time.monotonic() + seconds
    while True:
        document = status() or {}
        results = {
            "Programm läuft": bool(document),
            "SSD bereit": bool(document.get("storage", {}).get("ok")),
            "Mit der NAS verbunden": bool(document.get("nas", {}).get("ok")),
        }
        if all(results.values()) or time.monotonic() > end:
            break
        time.sleep(2)
    for name, ok in results.items():
        say(f"  {'OK    ' if ok else 'FEHLT '} {name}")
    return all(results.values())


def main() -> int:
    if os.name != "posix" or os.geteuid() != 0:
        print("Bitte mit sudo starten.", file=sys.stderr)
        return 1
    say("\nSTS-Upload-Box einrichten")
    say("Dauert rund 15 Minuten. Du brauchst: die SSD am Pi, dein "
        "Tailscale-Konto und deine Anmeldung für Relive.")
    say("Abbrechen geht jederzeit mit Ctrl+C. Nochmals starten macht dort "
        "weiter, wo du warst.")
    updater = Updater(BASE)
    try:
        install_software(updater)
        ssd = prepare_ssd()
        connect_tailscale()
        url = connect_relive()
        write_config(ssd, url)
        enable_services(updater)
        good = final_check(lambda: ask_status(status_url()))
    except (Stop, UpdateError) as exc:
        say(f"\nAngehalten: {exc}")
        say("Danach denselben Befehl nochmals starten.")
        return 1
    except (KeyboardInterrupt, EOFError):
        say("\nAbgebrochen. Nochmals starten macht dort weiter.")
        return 1
    if not good:
        say("\nNoch nicht alles bereit. Schreib Claude, welche Zeile FEHLT zeigt.")
        return 1
    say("\nDein Teil ist fertig. Auf dem Bildschirm steht «Karten einstecken».")
    say("Schreib Claude im Chat: «Box ist eingerichtet».")
    return 0


if __name__ == "__main__":
    sys.exit(main())
