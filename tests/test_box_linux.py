"""Upload box against real volumes, NetworkManager's parser and systemd.

Everything else fakes these commands; this proves the real ones work.
Needs Linux and root, so it only runs in the CI job "upload-box-linux".
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.box_helpers import settle, wait_until, write_video
from upload_box import setup, update
from upload_box.config import BoxConfig
from upload_box.devices import find_cards, read_block_devices
from upload_box.mounting import CardMounter
from upload_box.service import IngestService
from upload_box.storage import StorageMount, device_number, mounted_device
from upload_box.wifi import Network, profile

REPO = Path(__file__).resolve().parents[1]

pytestmark = pytest.mark.skipif(
    os.environ.get("STS_BOX_LINUX") != "1", reason="needs Linux and root")


def _sh(*cmd) -> str:
    return subprocess.run(
        [str(c) for c in cmd], check=True, capture_output=True, text=True,
    ).stdout.strip()


@pytest.fixture
def make_volume(tmp_path):
    """Create a formatted, filled volume; yields a factory for loop devices."""
    loops = []

    def _make(label: str, fstype: str) -> str:
        image = tmp_path / f"{label}.img"
        with image.open("wb") as fh:
            fh.truncate(64 * 1024 * 1024)
        loop = _sh("losetup", "--find", "--show", image)
        loops.append(loop)
        _sh(f"mkfs.{fstype}", "-n", label, loop)
        target = tmp_path / f"fill-{label}"
        target.mkdir()
        _sh("mount", loop, target)
        write_video(target, "DCIM/100PANA/0001.MP4", b"a" * 5_000_000)
        write_video(target, "DCIM/100PANA/0002.MP4", b"b" * 3_000_001)
        write_video(target, "DCIM/BACKUP.HST", b"x")
        _sh("umount", target)
        _sh("udevadm", "settle")
        return loop

    yield _make
    for loop in loops:
        subprocess.run(["losetup", "-d", loop], check=False)


def test_real_cards_end_to_end(tmp_path, make_volume) -> None:
    loops = {make_volume("ET01", "exfat"), make_volume("DT02", "vfat")}

    def cards():
        # Loop devices are neither USB nor removable; everything else is real.
        found = find_cards(
            read_block_devices(), transports=("",), require_removable=False)
        return [c for c in found if c.path in loops]

    # udev reads the names a moment after the volume appears. The box simply
    # looks again on its next pass; so does this test.
    try:
        wait_until(lambda: {c.label for c in cards()} == {"ET01", "DT02"}, 20)
    except AssertionError:
        pytest.fail(_sh("lsblk", "-o", "PATH,TYPE,TRAN,RM,FSTYPE,LABEL,UUID"))
    assert all(c.volume_id for c in cards())

    ssd = tmp_path / "ssd"
    ssd.mkdir()
    config = BoxConfig(
        storage_root=ssd, mount_base=tmp_path / "run",
        min_free_gb=0, require_storage_mount=False)

    for attempt in ("first", "after a restart"):
        box = IngestService(config, list_cards=cards)
        settle(box)
        views = {c.label: c for c in box.snapshot().cards}
        box.stop()
        assert {v.phase for v in views.values()} == {"safe"}, (attempt, views)

    assert (views["ET01"].discipline, views["DT02"].discipline) == ("Einzel", "Doppel")
    # The second run copied nothing: volume id and file times are stable.
    assert len(list((ssd / "cards").iterdir())) == 2
    sizes = sorted(p.stat().st_size for p in ssd.rglob("*.MP4"))
    assert sizes == [3_000_001, 3_000_001, 5_000_000, 5_000_000]
    assert str(tmp_path / "run") not in _sh("findmnt", "-rn", "-o", "TARGET")


def test_cards_are_mounted_read_only(tmp_path, make_volume) -> None:
    loop = make_volume("ET03", "exfat")
    def cards():
        found = find_cards(
            read_block_devices(), transports=("",), require_removable=False)
        return [c for c in found if c.path == loop]

    wait_until(lambda: len(cards()) == 1)
    (card,) = cards()
    mounter = CardMounter(tmp_path / "run")
    root = mounter.mount(card)
    try:
        with pytest.raises(OSError):
            (root / "x").write_text("x")
    finally:
        mounter.release(root)
    assert not root.exists()


# -- operation: SSD, WLAN profiles, services, updates --------------------------

@pytest.fixture
def blank_disk(tmp_path):
    image = tmp_path / "ssd.img"
    with image.open("wb") as fh:
        fh.truncate(256 * 1024 * 1024)
    loop = _sh("losetup", "--find", "--show", "--partscan", image)
    yield loop
    subprocess.run(["losetup", "-d", loop], check=False)


def test_ssd_is_formatted_and_mounted(tmp_path, blank_disk) -> None:
    try:
        uuid = setup.format_ssd(blank_disk)
    except setup.Stop as exc:
        pytest.fail(f"{exc}\n{_sh('lsblk', blank_disk)}")
    device = Path("/dev/disk/by-uuid") / uuid
    wait_until(device.exists)
    root = tmp_path / "ssd-mount"
    storage = StorageMount(device, root)
    storage.ensure()
    try:
        assert os.path.ismount(root)
        assert mounted_device(root) == device_number(device)
        # Mounted: the setup must recognise it, and never offer to wipe it.
        (disk,) = setup.list_disks(blank_disk)
        assert setup.prepared_ssd([disk]) == uuid
        assert setup.ssd_candidates([{**disk, "type": "disk", "tran": "usb"}]) == []
        (root / "x").write_text("x")
        storage.ensure()  # already there: must not mount a second time
        assert _sh("findmnt", "-rn", "-o", "TARGET").split().count(str(root)) == 1
        # The device vanishes: the dead mount goes too.
        StorageMount(tmp_path / "no-device", root).ensure()
        assert not os.path.ismount(root)
    finally:
        subprocess.run(["umount", "--lazy", str(root)], capture_output=True)


@pytest.mark.parametrize("ssid, password", [
    ("Halle", "geheim123"),
    ("Café; mit \\ und ünicode", "a;b#c\\d\"e'f=g"),
    (" Rand ", "  vorne und hinten  "),
    ("Viel", "        "),
    ("Komisch[x]", "\\s\\n\\t$HOME%s"),
])
def test_network_manager_understands_our_profile(ssid, password) -> None:
    """NetworkManager itself reads the file and tells what it understood."""
    text = profile(Network(ssid, 50, "password", False), password)
    done = subprocess.run(
        ["nmcli", "--offline", "connection", "modify",
         "connection.autoconnect-priority", "1"],
        input=text, capture_output=True, text=True, check=True)
    parser = GLibKeyFile(done.stdout)
    assert parser.get("wifi-security", "psk") == password
    assert parser.get("wifi-security", "key-mgmt") == "wpa-psk"
    assert parser.ssid() == ssid


class GLibKeyFile:
    """Reads NetworkManager's answer with GLib, not with our own rules."""

    def __init__(self, text: str) -> None:
        self._text = text

    def _glib(self, call: str) -> str:
        code = (
            "import sys, json\n"
            "from gi.repository import GLib\n"
            "k = GLib.KeyFile()\n"
            "text = sys.stdin.read()\n"
            "k.load_from_data(text, len(text.encode()), GLib.KeyFileFlags.NONE)\n"
            f"print(json.dumps({call}))\n")
        try:
            return json.loads(subprocess.run(
                ["/usr/bin/python3", "-c", code], input=self._text,
                capture_output=True, text=True, check=True).stdout)
        except subprocess.CalledProcessError as exc:
            pytest.fail(f"{exc.stderr}\n{self._text}")

    def get(self, group: str, key: str) -> str:
        return self._glib(f"k.get_string({group!r}, {key!r})")

    def ssid(self) -> str:
        raw = self._glib("k.get_string('wifi', 'ssid')")
        numbers = raw.rstrip(";").split(";")
        if all(n.isdigit() for n in numbers) and raw.endswith(";"):
            return bytes(int(n) for n in numbers).decode("utf-8")
        return raw.replace("\\;", ";")


def test_units_are_valid() -> None:
    units = sorted((REPO / "deploy/box/systemd").iterdir())
    done = subprocess.run(
        ["systemd-analyze", "verify", *map(str, units)],
        capture_output=True, text=True)
    # Programs that only exist on the Pi are fine, everything else is not.
    problems = [
        line for line in done.stderr.splitlines()
        if "sts-upload-box" in line and "is not executable" not in line]
    assert problems == []


def test_service_update_and_rollback_with_real_systemd(tmp_path) -> None:
    """Install, update, break and roll back exactly as on the Pi."""
    if os.environ.get("STS_BOX_SYSTEMD") != "1":
        pytest.skip("changes /etc and /opt, only for a throw-away machine")
    github = tmp_path / "github"
    shutil.copytree(REPO, github, ignore=shutil.ignore_patterns(".git", ".venv"))
    (github / "deploy/box/packages.txt").write_text("python3-flask\n")
    patience = github / "upload_box/update.py"
    patience.write_text(patience.read_text(encoding="utf-8").replace(
        "HEALTH_SECONDS = 90.0", "HEALTH_SECONDS = 15.0"), encoding="utf-8")

    def git(*args) -> str:
        return _sh("git", "-C", github, "-c", "user.name=t",
                   "-c", "user.email=t@example.org", *args)

    def publish(message: str) -> str:
        git("add", "-A")
        git("commit", "-q", "--allow-empty", "-m", message)
        return git("rev-parse", "HEAD")

    git("init", "-q", "-b", "main")
    first = publish("first")

    base = update.BASE
    base.mkdir(parents=True)
    _sh("git", "init", "-q", "--bare", base / "repo.git")
    _sh("git", "-C", base / "repo.git", "remote", "add", "origin", github.as_uri())
    storage = tmp_path / "storage"
    storage.mkdir()
    update.CONFIG.parent.mkdir(parents=True)
    update.CONFIG.write_text(json.dumps({
        "storage_root": str(storage), "require_storage_mount": False}))

    updater = update.Updater()
    updater.unpack(updater.fetch())
    updater.switch(first)
    updater.install_units()
    _sh("systemctl", "start", update.SERVICE)

    def answer():
        return update.ask_status(update.status_url()) or {}

    def start_update() -> bool:
        return subprocess.run(
            ["systemctl", "start", "sts-upload-box-update.service"]).returncode == 0

    try:
        wait_until(lambda: first[:7] in answer().get("version", ""), timeout=30)
        assert answer()["headline"]["title"] == "Karten einstecken"

        second = publish("second")
        assert start_update()
        assert updater.current_sha() == second
        assert second[:7] in answer()["version"]

        # Passes the check before the switch, but dies when it runs.
        service = github / "upload_box/service.py"
        good = service.read_text(encoding="utf-8")
        service.write_text(good.replace(
            "    def run(self) -> None:",
            "    def run(self) -> None:\n        raise SystemExit(3)\n\n"
            "    def _old_run(self) -> None:"), encoding="utf-8")
        publish("broken")
        assert not start_update()
        assert updater.current_sha() == second
        wait_until(lambda: second[:7] in answer().get("version", ""), timeout=30)

        # A version that does not even load never gets switched on.
        service.write_text("syntax error", encoding="utf-8")
        publish("worse")
        assert not start_update()
        assert updater.current_sha() == second

        # Neither does one that would run but could never update again.
        service.write_text(good, encoding="utf-8")
        patience.write_text(patience.read_text(encoding="utf-8").replace(
            "import argparse\n", "import argparse\nimport does_not_exist\n"),
            encoding="utf-8")
        publish("no way back")
        assert not start_update()
        assert updater.current_sha() == second

        # Killed: systemd brings it back.
        _sh("systemctl", "kill", "--signal=KILL", update.SERVICE)
        wait_until(lambda: not answer(), timeout=10)
        wait_until(lambda: bool(answer()), timeout=30)
    finally:
        print(subprocess.run(
            ["journalctl", "--no-pager", "-n", "80", "-u", "sts-upload-box*"],
            capture_output=True, text=True).stdout)
        subprocess.run(["systemctl", "stop", update.SERVICE])
