"""Guided hardware check on the Pi: ``sudo python3 -m upload_box.hardware_check``.

Answers the three open questions from docs/KONZEPT.md with the same device
code the box uses: (1) are docks and card names recognised, (2) do three docks
run stably behind one hub, (3) how fast does the Pi copy to the SSD.

Cards are only read, straight from the block device. On the SSD the check
writes into one folder of its own and removes it afterwards. The state is
kept in ``pruefung-stand.json``, so a second start continues.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from upload_box.devices import CardDevice, find_cards, read_block_devices
from upload_box.labels import parse_card_label

STATE_FILE = Path("pruefung-stand.json")
REPORT_FILE = Path("pruefbericht.txt")
# Load faults of a hub (heat, power) take a while to show up.
STABILITY_SECONDS = 180
SPEED_SECONDS = 15
CARD_GB = 25
_BLOCK = 4 * 1024 * 1024

_KERNEL_TROUBLE = re.compile(
    r"reset .*USB device|I/O error|USB disconnect|over-?current|"
    r"under-?voltage|device descriptor read|not responding", re.IGNORECASE)


def trouble_lines(log: str) -> List[str]:
    """Kernel messages that point at an unstable dock, cable or supply."""
    return [ln.strip() for ln in log.splitlines() if _KERNEL_TROUBLE.search(ln)]


def link_speed(device: str, sysfs: Path = Path("/sys/class/block")) -> Optional[int]:
    """Slowest USB link between the Pi and *device* in Mbit/s."""
    speeds = []
    node = (sysfs / Path(device).name).resolve()
    for parent in node.parents:
        try:
            speeds.append(int(float((parent / "speed").read_text())))
        except (OSError, ValueError):
            continue
    return min(speeds) if speeds else None


def storage_candidates(devices: Sequence[dict]) -> List[dict]:
    """USB file systems that are not SD cards, i.e. the external SSD."""
    cards = {c.path for c in find_cards(devices)}
    found = []
    for disk in devices:
        if disk.get("tran") != "usb":
            continue
        for fs in [disk] + list(disk.get("children") or []):
            if fs.get("fstype") and fs["path"] not in cards:
                found.append(fs)
    return found


def tournament_minutes(mb_per_s: float, cards: int = 24) -> float:
    return cards * CARD_GB * 1000 / mb_per_s / 60


class Load:
    """Reads several cards at once, optionally writing them to the SSD."""

    def __init__(self, devices: Sequence[str], target: Optional[Path] = None) -> None:
        self.devices = list(devices)
        self.target = target
        self.bytes: Dict[str, int] = {d: 0 for d in devices}
        self.errors: Dict[str, str] = {}

    def _work(self, device: str, deadline: float) -> None:
        out = None
        try:
            with open(device, "rb", buffering=0) as src:
                if self.target is not None:
                    out = open(self.target / Path(device).name, "wb", buffering=0)
                while time.monotonic() < deadline:
                    block = src.read(_BLOCK)
                    if not block:
                        if self.bytes[device] == 0:
                            raise OSError("keine Daten")
                        src.seek(0)
                        continue
                    if hasattr(os, "posix_fadvise"):
                        # Keep the cache out of it, or the numbers are fiction.
                        os.posix_fadvise(
                            src.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
                    if out is not None:
                        out.write(block)
                    self.bytes[device] += len(block)
                if out is not None:
                    os.fsync(out.fileno())
        except OSError as exc:
            self.errors[device] = str(exc)
        finally:
            if out is not None:
                out.close()

    def run(self, seconds: float, tick: Callable[[float], None] = lambda s: None) -> float:
        """Run for *seconds*; returns MB/s including the final flush."""
        start = time.monotonic()
        threads = [
            threading.Thread(target=self._work, args=(d, start + seconds))
            for d in self.devices
        ]
        for thread in threads:
            thread.start()
        while any(t.is_alive() for t in threads):
            time.sleep(0.2)
            tick(max(0.0, start + seconds - time.monotonic()))
        elapsed = time.monotonic() - start
        return sum(self.bytes.values()) / 1e6 / elapsed


# -- dialogue ---------------------------------------------------------------

def _say(text: str = "") -> None:
    print(text, flush=True)


def _ask(text: str) -> str:
    return input(f"\n{text} ").strip().lower()


def _countdown(left: float) -> None:
    print(f"\r   noch {int(left):3d} Sekunden ", end="", flush=True)


def _kernel_log(since: float) -> str:
    done = subprocess.run(
        ["journalctl", "-k", "--no-pager", "-o", "cat", "--since", f"@{int(since)}"],
        capture_output=True, text=True, check=False)
    return done.stdout


def _cards() -> List[CardDevice]:
    return find_cards(read_block_devices())


def check_detection() -> str:
    _say("\n=== 1 von 3: Werden Docks und Karten erkannt? ===\n")
    _say("a) Stecke die SSD direkt an einen blauen USB-Anschluss des Pi.")
    _say("b) Stecke den USB-Verteiler an den anderen blauen Anschluss.")
    _say("c) Hänge die drei Docks an den Verteiler und schalte ihre Netzteile ein.")
    _say("d) Stecke alle SD-Karten ein, die du hast. Auf den Karten wird nichts verändert.")
    while True:
        answer = _ask("Wie viele Karten stecken jetzt? Zahl eingeben, dann Enter:")
        if not answer.isdigit() or int(answer) == 0:
            _say("Bitte eine Zahl eingeben, zum Beispiel 6.")
            continue
        expected = int(answer)
        _say("Ich suche die Karten ...")
        time.sleep(4)
        cards = _cards()
        slow = 0
        for card in cards:
            target = parse_card_label(card.label)
            meaning = (
                f"{target.discipline}, Tisch {int(target.table[2:])}"
                if target else "Name unbekannt (erwartet z.B. ET01 oder DT01)")
            speed = link_speed(card.path)
            if speed is not None and speed < 5000:
                slow += 1
                meaning += "  ACHTUNG: nur USB-2-Tempo"
            _say(f"   {card.label or '(ohne Namen)':<12} {meaning}")
        named = sum(1 for c in cards if parse_card_label(c.label))
        _say(f"\nGefunden: {len(cards)} von {expected} Karten, "
             f"davon {named} mit gültigem Namen.")
        if slow:
            _say("Karten mit USB-2-Tempo: anderes Kabel oder blauen Anschluss nehmen.")
        if len(cards) == expected:
            _say("Stimmt, alle Karten sind erkannt.")
        else:
            _say("Es fehlen Karten oder es sind zu viele. Prüfe, ob die Netzteile der "
                 "Docks an sind und die Karten ganz drin stecken.")
        if not cards:
            _ask("Ohne Karten geht es nicht weiter. Enter, dann suche ich nochmals:")
            continue
        if _ask("Enter = weiter, n und Enter = nochmals suchen:") != "n":
            return (f"Erkennung: {len(cards)} von {expected} Karten, {named} mit "
                    f"gültigem Namen, {slow} nur mit USB-2-Tempo")


def check_stability() -> str:
    cards = _cards()
    if not cards:
        raise RuntimeError("Keine Karten gefunden")
    _say("\n=== 2 von 3: Laufen die Docks stabil? ===\n")
    _say(f"Ich lese jetzt {STABILITY_SECONDS // 60} Minuten lang von allen "
         f"{len(cards)} Karten gleichzeitig.")
    _say("Bitte bis zum Schluss nichts aus- oder einstecken.")
    _ask("Enter = los:")
    since = time.time()
    load = Load([c.path for c in cards])
    rate = load.run(STABILITY_SECONDS, _countdown)
    lost = {c.key for c in cards} - {c.key for c in _cards()}
    trouble = trouble_lines(_kernel_log(since))
    _say(f"\r   {rate:.0f} MB/s über alle Karten zusammen.      ")
    if not (load.errors or lost or trouble):
        _say("Stimmt, alles lief ohne Fehler.")
    else:
        _say(f"Nicht stabil: {len(load.errors)} Karten mit Lesefehler, "
             f"{len(lost)} verschwunden, {len(trouble)} Meldungen vom System.")
        for line in trouble[:5]:
            _say(f"   {line}")
    result = (f"Stabilität: {len(cards)} Karten gleichzeitig, {rate:.0f} MB/s, "
              f"{len(load.errors)} Lesefehler, {len(lost)} verschwunden, "
              f"{len(trouble)} Systemmeldungen")
    return "\n".join([result] + [f"   {ln}" for ln in trouble[:5]])


def _choose_storage() -> dict:
    while True:
        found = storage_candidates(read_block_devices())
        if len(found) == 1:
            return found[0]
        if not found:
            _ask("Ich finde die SSD nicht (oder sie ist nicht formatiert). "
                 "Einstecken, dann Enter:")
            continue
        _say("Welches ist die SSD?")
        for number, fs in enumerate(found, 1):
            _say(f"   {number}) {fs.get('label') or '(ohne Namen)'}, "
                 f"{int(fs.get('size') or 0) / 1e9:.0f} GB, {fs['fstype']}")
        answer = _ask("Zahl eingeben, dann Enter:")
        if answer.isdigit() and 1 <= int(answer) <= len(found):
            return found[int(answer) - 1]


def check_speed() -> str:
    _say("\n=== 3 von 3: Wie schnell kopiert der Pi auf die SSD? ===\n")
    storage = _choose_storage()
    _say(f"SSD: {storage.get('label') or storage['path']}. Ich lege dort einen eigenen "
         "Ordner an und lösche ihn am Schluss. Alles andere bleibt unberührt.")
    own_mount = None
    root = storage.get("mountpoint")
    if not root:
        own_mount = root = tempfile.mkdtemp(prefix="sts-ssd-")
        done = subprocess.run(["mount", storage["path"], root],
                              capture_output=True, text=True, check=False)
        if done.returncode != 0:
            os.rmdir(root)
            raise RuntimeError(f"SSD nicht einbindbar: {done.stderr.strip()}")
    lines: List[Tuple[int, float]] = []
    folder = None
    try:
        if shutil.disk_usage(root).free < 20e9:
            raise RuntimeError("Auf der SSD sind weniger als 20 GB frei")
        folder = Path(tempfile.mkdtemp(prefix="sts-pruefung-", dir=root))
        cards = [c.path for c in _cards()]
        for count in (1, 2, 4, 8):
            if count > len(cards):
                break
            load = Load(cards[:count], folder)
            rate = load.run(SPEED_SECONDS, _countdown)
            if load.errors:
                raise RuntimeError(f"Kopieren fehlgeschlagen: {load.errors}")
            _say(f"\r   {count} Karten gleichzeitig: {rate:.0f} MB/s, "
                 f"24 Karten in {tournament_minutes(rate):.0f} Minuten")
            lines.append((count, rate))
            for path in folder.iterdir():
                path.unlink()
    finally:
        if folder is not None:
            shutil.rmtree(folder, ignore_errors=True)
        if own_mount:
            subprocess.run(["umount", own_mount], check=False)
            os.rmdir(own_mount)
    if not lines:
        raise RuntimeError("Keine Karten gefunden")
    return "Tempo auf die SSD (" + storage["fstype"] + "): " + ", ".join(
        f"{count} Karten {rate:.0f} MB/s" for count, rate in lines)


CHECKS = [
    ("erkennung", check_detection),
    ("stabilitaet", check_stability),
    ("tempo", check_speed),
]


def main() -> int:
    if not hasattr(os, "geteuid") or os.geteuid() != 0:
        print("Bitte am Pi mit sudo starten: sudo python3 -m upload_box.hardware_check",
              file=sys.stderr)
        return 2
    try:
        results = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        results = {}
    _say("Hardware-Prüfung der Upload-Box. Dauert rund 10 Minuten.")
    _say("Du brauchst: Pi, SSD, USB-Verteiler, Docks mit Netzteil und die SD-Karten.")
    for name, check in CHECKS:
        if name in results:
            _say(f"\nSchon erledigt: {results[name]}")
            if _ask("Enter = so lassen, n und Enter = nochmals prüfen:") != "n":
                continue
        while True:
            try:
                results[name] = check()
                break
            except (OSError, RuntimeError) as exc:
                _say(f"\nDas hat nicht geklappt: {exc}")
                if _ask("Enter = nochmals versuchen, s und Enter = überspringen:") == "s":
                    results[name] = f"{name}: übersprungen ({exc})"
                    break
        STATE_FILE.write_text(json.dumps(results), encoding="utf-8")
    report = "\n".join(results[name] for name, _ in CHECKS)
    REPORT_FILE.write_text(report + "\n", encoding="utf-8")
    _say("\n=== Dein Teil ist fertig ===\n")
    _say(report)
    _say(f"\nDas steht auch in {REPORT_FILE.resolve()}.")
    _say("Kopiere diese Zeilen in den Chat. Claude stellt danach ein, wie viele "
         "Karten die Box gleichzeitig liest.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (KeyboardInterrupt, EOFError):
        _say("\nAbgebrochen. Nochmals starten macht dort weiter, wo du warst.")
        sys.exit(130)
