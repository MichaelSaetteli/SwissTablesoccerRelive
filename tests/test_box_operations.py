"""Upload box: SSD mount, WLAN, updates and the guided setup, without a Pi.

What only real Linux can prove (systemd, ext4, NetworkManager's own parser)
is in ``test_box_linux.py``.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from upload_box import setup, update
from upload_box.storage import StorageMount, mounted_device
from upload_box.update import Updater, UpdateError
from upload_box.web import create_app
from upload_box.wifi import (
    Network,
    Wifi,
    WifiError,
    check_password,
    profile,
    split_fields,
)

ROOT = Path(__file__).resolve().parents[1]


# -- SSD ------------------------------------------------------------------------

class FakeSsd:
    def __init__(self, tmp_path) -> None:
        self.present = self.mounted = None
        self.calls = []
        self.fail = False
        self.mount = StorageMount(
            Path("/dev/ssd"), tmp_path / "mnt", run=self.run,
            mounted=lambda root: self.mounted, number=lambda dev: self.present)

    def run(self, cmd):
        self.calls.append(cmd[0])
        if self.fail:
            raise OSError("mount: kaputt")
        self.mounted = self.present if cmd[0] == "mount" else None
        return ""


def test_ssd_in_any_order(tmp_path) -> None:
    ssd = FakeSsd(tmp_path)
    ssd.mount.ensure()
    assert ssd.calls == []                      # not there: nothing to do
    ssd.present = (8, 1)
    ssd.mount.ensure()
    ssd.mount.ensure()
    assert ssd.calls == ["mount"]               # once, not on every tick
    ssd.present = None
    ssd.mount.ensure()
    assert ssd.calls == ["mount", "umount"]     # pulled: drop the dead mount
    ssd.present = (8, 17)
    ssd.mount.ensure()
    assert ssd.mounted == (8, 17)


def test_ssd_back_under_another_number_is_mounted_fresh(tmp_path) -> None:
    ssd = FakeSsd(tmp_path)
    ssd.present, ssd.mounted = (8, 17), (8, 1)
    ssd.mount.ensure()
    assert ssd.calls == ["umount", "mount"]


def test_ssd_error_is_logged_once_and_never_raised(tmp_path, caplog) -> None:
    ssd = FakeSsd(tmp_path)
    ssd.present, ssd.fail = (8, 1), True
    for _ in range(3):
        ssd.mount.ensure()
    assert len([r for r in caplog.records if "kaputt" in r.message]) == 1


def test_mountinfo_takes_the_topmost_mount(tmp_path) -> None:
    table = tmp_path / "mountinfo"
    table.write_text(
        "1 0 8:1 / / rw - ext4 /dev/sda1 rw\n"
        "2 1 8:17 / /mnt/x rw - ext4 /dev/sdb1 rw\n"
        "3 1 8:33 / /mnt/x rw - ext4 /dev/sdc1 rw\n", encoding="utf-8")
    assert mounted_device(Path("/mnt/x"), table) == (8, 33)
    assert mounted_device(Path("/mnt/y"), table) is None


# -- WLAN -------------------------------------------------------------------------

LIST = r"""*:70:WPA2:Halle
 :90:WPA2:Halle
 :55:WPA3:Neu\:Netz
 :50::Gast
 :45:WPA2 802.1X:Firma
 :40:WPA2 WPA3:Beides
 :99:WPA2:
"""


class FakeNm:
    def __init__(self, tmp_path) -> None:
        self.folder = tmp_path
        self.fail_up = False
        self.commands = []

    def __call__(self, cmd):
        self.commands.append(list(cmd))
        if "list" in cmd:
            return LIST
        if "up" in cmd and self.fail_up:
            raise OSError("nmcli: Secrets were required, but not provided")
        if cmd[-1] == "device":
            return "wifi:connected\nethernet:connected\n"
        return ""


def test_networks_are_read_sorted_and_merged(tmp_path) -> None:
    nets = Wifi(FakeNm(tmp_path), tmp_path).networks()
    assert [n.ssid for n in nets] == ["Halle", "Neu:Netz", "Gast", "Firma", "Beides"]
    assert nets[0].active
    assert [n.security for n in nets] == [
        "password", "password", "open", "unsupported", "password"]
    assert [n.wpa3_only for n in nets] == [False, True, False, False, False]


def test_escaped_fields() -> None:
    assert split_fields(r"a\:b:c\\d:") == ["a:b", "c\\d", ""]


def test_connecting_keeps_the_password_off_the_command_line(tmp_path) -> None:
    nm = FakeNm(tmp_path)
    Wifi(nm, tmp_path).connect("Halle", "geheim123")
    (path,) = tmp_path.glob("*.nmconnection")
    assert "psk=geheim123" in path.read_text(encoding="utf-8")
    assert "geheim123" not in str(nm.commands)
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o600


def test_failed_try_restores_the_old_profile(tmp_path, caplog) -> None:
    nm = FakeNm(tmp_path)
    wifi = Wifi(nm, tmp_path)
    nm.fail_up = True
    with pytest.raises(WifiError, match="Passwort"):
        wifi.connect("Halle", "falsch-falsch")
    assert list(tmp_path.iterdir()) == []
    nm.fail_up = False
    wifi.connect("Halle", "richtig-1")
    nm.fail_up = True
    with pytest.raises(WifiError):
        wifi.connect("Halle", "falsch-falsch")
    (path,) = tmp_path.iterdir()
    assert "psk=richtig-1" in path.read_text(encoding="utf-8")
    assert "falsch-falsch" not in caplog.text


def test_impossible_wishes_are_refused(tmp_path) -> None:
    wifi = Wifi(FakeNm(tmp_path), tmp_path)
    for ssid, password in (
            ("Weg", "geheim123"), ("Firma", "geheim123"), ("Halle", "kurz"),
            ("Halle", "mit\nZeilenumbruch")):
        with pytest.raises(WifiError):
            wifi.connect(ssid, password)
    assert list(tmp_path.iterdir()) == []


def test_password_rules() -> None:
    check_password("a" * 63)
    check_password("0f" * 32)
    for bad in ("a" * 7, "z" * 64, "umlaut-ä-1"):
        with pytest.raises(WifiError):
            check_password(bad)


def test_profile_of_open_and_wpa3_networks() -> None:
    assert "[wifi-security]" not in profile(Network("G", 1, "open", False), "")
    assert "key-mgmt=sae" in profile(
        Network("N", 1, "password", False, wpa3_only=True), "geheim123")


def test_wifi_only_from_the_own_screen(tmp_path) -> None:
    client = create_app(dict, Wifi(FakeNm(tmp_path), tmp_path)).test_client()
    phone = {"REMOTE_ADDR": "192.168.1.77"}
    wish = {"ssid": "Halle", "password": "geheim123"}
    assert client.get("/api/wifi", environ_base=phone).status_code == 403
    assert client.post("/api/wifi", json=wish, environ_base=phone).status_code == 403
    assert list(tmp_path.iterdir()) == []
    seen = client.get("/api/wifi").get_json()
    assert seen["wired"] and seen["networks"][0]["ssid"] == "Halle"
    assert client.post("/api/wifi", data="x").status_code == 400
    assert client.post("/api/wifi", json=wish).get_json() == {"ok": True}
    refused = client.post("/api/wifi", json={"ssid": "Halle", "password": "kurz"})
    assert refused.status_code == 409 and "8 bis 63" in refused.get_json()["error"]


# -- updates ----------------------------------------------------------------------

def _git(cwd, *args) -> str:
    return subprocess.run(
        ["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@example.org",
         "-c", "commit.gpgsign=false", *args],
        check=True, capture_output=True, text=True).stdout.strip()


class Github:
    """A real git repository standing in for GitHub."""

    def __init__(self, tmp_path) -> None:
        self.dir = tmp_path / "github"
        (self.dir / "deploy/box/systemd").mkdir(parents=True)
        (self.dir / "deploy/box/packages.txt").write_text("python3\n")
        _git(self.dir, "init", "-q", "-b", "main")

    def publish(self, text: str) -> str:
        unit = self.dir / "deploy/box/systemd/sts-upload-box.service"
        unit.write_text(text + "\n")
        _git(self.dir, "add", "-A")
        _git(self.dir, "commit", "-q", "-m", text)
        return _git(self.dir, "rev-parse", "HEAD")


class Pi:
    def __init__(self, tmp_path, github) -> None:
        self.base = tmp_path / "opt"
        self.units = tmp_path / "units"
        self.units.mkdir()
        self.base.mkdir()
        _git(tmp_path, "init", "-q", "--bare", str(self.base / "repo.git"))
        _git(self.base / "repo.git", "remote", "add", "origin",
             github.dir.as_uri())
        self.broken = set()   # versions that do not start
        self.failing = set()  # commands with one of these words fail
        self.busy = False
        self.commands = []
        self.now = 0.0
        self.updater = Updater(
            self.base, unit_dir=self.units, run=self.run, status=self.status,
            sleep=self.sleep, clock=lambda: self.now)

    def run(self, cmd):
        if cmd[0] in ("git", "tar"):
            return update._command(cmd)
        text = " ".join(map(str, cmd))
        self.commands.append(text)
        if any(word in text for word in self.failing):
            raise UpdateError(f"{cmd[0]}: kaputt")
        return ""

    def sleep(self, seconds):
        self.now += seconds

    def status(self):
        if self.running() in self.broken:
            return None
        version = (self.base / "current" / "VERSION").read_text().strip()
        return {"version": version, "busy": self.busy}

    def running(self):
        return self.updater.current_sha()

    def install(self):
        sha = self.updater.fetch()
        self.updater.unpack(sha)
        self.updater.switch(sha)


@pytest.fixture
def github(tmp_path):
    return Github(tmp_path)


@pytest.fixture
def pi(tmp_path, github):
    if os.name != "posix":
        pytest.skip("Windows cannot replace a link to a folder")
    github.publish("one")
    box = Pi(tmp_path, github)
    box.install()
    return box


def test_update_switches_and_cleans_up(pi, github) -> None:
    first = pi.running()
    assert pi.updater.update() == "Schon aktuell"
    second = github.publish("two")
    assert pi.updater.update().startswith("Aktualisiert auf ")
    assert pi.running() == second
    assert (pi.units / "sts-upload-box.service").read_text() == "two\n"
    third = github.publish("three")
    pi.updater.update()
    kept = {p.name for p in (pi.base / "releases").iterdir()}
    assert kept == {second, third} and first not in kept


def test_broken_version_is_rolled_back_and_not_tried_again(pi, github) -> None:
    good = pi.running()
    bad = github.publish("bad")
    pi.broken.add(bad)
    with pytest.raises(UpdateError, match="zurück auf"):
        pi.updater.update()
    assert pi.running() == good
    assert (pi.units / "sts-upload-box.service").read_text() == "one\n"
    assert "funktioniert" in pi.updater.update()
    fixed = github.publish("fixed")
    pi.updater.update()
    assert pi.running() == fixed


def test_update_waits_while_the_box_works(pi, github) -> None:
    before = pi.running()
    github.publish("two")
    pi.busy = True
    assert "wartet" in pi.updater.update()
    assert pi.running() == before
    pi.updater.update(force=True)
    assert pi.running() != before


def test_power_cut_between_switch_and_proof(pi, github) -> None:
    good = pi.running()
    bad = github.publish("bad")
    pi.broken.add(bad)
    prove = pi.updater._prove
    pi.updater._prove = lambda *a: (_ for _ in ()).throw(KeyboardInterrupt)
    with pytest.raises(KeyboardInterrupt):
        pi.updater.update()
    assert pi.running() == bad          # that is how the power cut left it
    pi.updater._prove = prove
    with pytest.raises(UpdateError):
        pi.updater.update()
    assert pi.running() == good


def test_packages_are_installed_only_when_the_list_changed(pi, github) -> None:
    github.publish("two")
    pi.updater.update()
    assert any("apt-get" in c and "install" in c for c in pi.commands)
    pi.commands.clear()
    github.publish("three")
    pi.updater.update()
    assert not any(c.startswith("apt-get") for c in pi.commands)


def test_temporary_trouble_does_not_condemn_a_version(pi, github) -> None:
    good = pi.running()
    new = github.publish("two")
    # Mirror down, or the login file is damaged: not the new version's fault.
    for trouble in ("apt-get", "--check"):
        pi.failing = {trouble}
        with pytest.raises(UpdateError):
            pi.updater.update()
        assert pi.running() == good
    pi.failing = set()
    pi.updater.update()
    assert pi.running() == new


def test_version_that_does_not_load_is_never_switched_on(pi, github) -> None:
    good = pi.running()
    bad = github.publish("two")
    pi.failing = {f"{bad} "}  # its folder, as in "env -C <folder> ..."
    with pytest.raises(UpdateError):
        pi.updater.update()
    pi.failing = set()
    assert pi.running() == good
    assert "funktioniert" in pi.updater.update()


# -- guided setup -------------------------------------------------------------------

def disk(path="/dev/sda", **extra):
    return {"path": path, "type": "disk", "tran": "usb", "rm": False,
            "size": 10**12, "model": "T7", "mountpoints": [None], **extra}


def test_only_a_free_usb_disk_may_be_formatted() -> None:
    system = disk("/dev/sdb", children=[{"path": "/dev/sdb1", "mountpoints": ["/"]}])
    reader = disk("/dev/sdc", rm=True)
    internal = disk("/dev/nvme0n1", tran="nvme")
    empty_slot = disk("/dev/sdd", size=0)
    found = setup.ssd_candidates([system, reader, internal, empty_slot, disk()])
    assert [d["path"] for d in found] == ["/dev/sda"]


def test_prepared_ssd_is_recognised() -> None:
    part = {"path": "/dev/sda1", "type": "part", "label": "STS-SSD",
            "fstype": "ext4", "uuid": "u-1"}
    assert setup.prepared_ssd([disk(children=[part])]) == "u-1"
    assert setup.prepared_ssd([disk()]) is None


def test_the_person_sees_what_is_on_the_ssd() -> None:
    part = {"path": "/dev/sda1", "fstype": "ntfs", "label": "Ferienfotos"}
    assert "«Ferienfotos»" in setup.describe(disk(children=[part]))
    assert setup.describe(disk()) == "T7, 1000 GB, leer"


def test_without_the_exact_word_nothing_is_formatted(monkeypatch) -> None:
    monkeypatch.setattr(setup, "list_disks", lambda: [disk()])
    monkeypatch.setattr(setup, "format_ssd", lambda d: pytest.fail("formatted"))
    for answer in ("", "ja", "formatieren"):
        monkeypatch.setattr("builtins.input", lambda _q, a=answer: a)
        with pytest.raises(setup.Stop, match="nicht verändert"):
            setup.prepare_ssd()


def test_settings_made_by_hand_survive_a_second_setup(tmp_path, monkeypatch) -> None:
    path = tmp_path / "upload_box.json"
    monkeypatch.setattr(setup, "CONFIG", path)
    path.write_text(json.dumps({"max_parallel_cards": 6}), encoding="utf-8")
    setup.write_config("u-1", "http://nas:8080")
    from upload_box.config import load_config
    config = load_config(path)
    assert config.max_parallel_cards == 6
    assert config.storage_device == Path("/dev/disk/by-uuid/u-1")


def test_relive_is_found_among_the_devices(monkeypatch) -> None:
    status = {"Peer": {
        "a": {"DNSName": "laptop.x.ts.net.", "Online": True},
        "b": {"DNSName": "nas.x.ts.net.", "Online": True}}}
    monkeypatch.setattr(setup, "is_relive", lambda url: "//nas." in url)
    assert setup.find_relive(status) == "http://nas.x.ts.net:8080"
    assert setup.find_relive({}) == ""


def test_final_check_names_what_is_missing(capsys) -> None:
    good = {"storage": {"ok": True}, "nas": {"ok": True}}
    assert setup.final_check(lambda: good, seconds=0)
    assert not setup.final_check(
        lambda: {**good, "nas": {"ok": False}}, seconds=0)
    assert "FEHLT  Mit der NAS verbunden" in capsys.readouterr().out


# -- files for the Pi ------------------------------------------------------------------

def test_files_for_the_pi_fit_together() -> None:
    units = {p.name for p in (ROOT / "deploy/box/systemd").iterdir()}
    source = (ROOT / "upload_box/setup.py").read_text(encoding="utf-8")
    for unit in units - {"sts-upload-box-update.service"}:
        assert unit in source, f"{unit} is never enabled"
    assert update.SERVICE in units
    for path in (ROOT / "deploy/box").rglob("*"):
        if path.is_file():
            assert b"\r" not in path.read_bytes(), f"{path} has Windows line ends"


def test_wifi_page_script_uses_only_existing_elements() -> None:
    import re
    static = ROOT / "upload_box/static"
    ids = set(re.findall(r'id="([^"]+)"', (static / "wifi.html").read_text("utf-8")))
    used = set(re.findall(r'\bel\("([^"]+)"\)', (static / "wifi.js").read_text("utf-8")))
    assert used <= ids


def test_wifi_keyboard_can_type_every_password() -> None:
    script = (ROOT / "upload_box/static/wifi.js").read_text("utf-8")
    block = script.split("const LAYOUTS = ", 1)[1].split("};", 1)[0] + "}"
    keys = " "
    for line in block.splitlines():
        if ":" in line and "[" in line:
            keys += "".join(json.loads(line.split(":", 1)[1].strip().rstrip(",")))
    assert {chr(c) for c in range(32, 127)} <= set(keys)
