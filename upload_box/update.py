"""Updates: follow one branch on GitHub, fall back if the new version fails.

Run by ``sts-upload-box-update.timer``. Layout::

    /opt/sts-upload-box/repo.git          bare clone
    /opt/sts-upload-box/branch            name of the branch to follow
    /opt/sts-upload-box/releases/<sha>/   one folder per version
    /opt/sts-upload-box/current           link to the running version

A new version is unpacked next to the old one, the link is switched, and the
service has to answer with the new version. If it does not, the link goes
back and that version is never tried again. Nothing is changed while cards
are being copied or uploaded.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

logger = logging.getLogger("upload_box.update")

BASE = Path("/opt/sts-upload-box")
UNIT_DIR = Path("/etc/systemd/system")
CONFIG = Path("/etc/sts-upload-box/upload_box.json")
SERVICE = "sts-upload-box.service"
HEALTH_SECONDS = 90.0


class UpdateError(Exception):
    pass


def _command(cmd: Sequence[str]) -> str:
    # Long timeout: packages may have to come over a slow line.
    done = subprocess.run(
        list(cmd), capture_output=True, text=True, timeout=1800,
        env={**os.environ, "DEBIAN_FRONTEND": "noninteractive"})
    if done.returncode:
        raise UpdateError(f"{cmd[0]}: {done.stderr.strip()[-500:]}")
    return done.stdout.strip()


def _sync() -> None:
    """Everything written so far survives a power cut from here on."""
    if hasattr(os, "sync"):
        os.sync()


def status_url(config: Path = CONFIG) -> str:
    try:
        port = json.loads(config.read_text(encoding="utf-8")).get("web_port", 80)
    except (OSError, ValueError):
        port = 80
    return f"http://127.0.0.1:{port}/api/status"


def ask_status(url: str) -> Optional[Dict[str, Any]]:
    """The box's own status document, ``None`` if it does not answer."""
    try:
        with urllib.request.urlopen(url, timeout=10) as response:
            document = json.load(response)
    except (OSError, ValueError):
        return None
    return document if isinstance(document, dict) else None


class Updater:
    def __init__(
        self,
        base: Path = BASE,
        *,
        unit_dir: Path = UNIT_DIR,
        run: Callable[[Sequence[str]], str] = _command,
        status: Callable[[], Optional[Dict[str, Any]]] = lambda: ask_status(
            status_url()),
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.base = Path(base)
        self.repo = self.base / "repo.git"
        self.releases = self.base / "releases"
        self.current = self.base / "current"
        self._trial = self.base / "trial"    # switched, not yet proven
        self._failed = self.base / "failed"  # versions never to try again
        self._unit_dir = Path(unit_dir)
        self._run = run
        self._status = status
        self._sleep = sleep
        self._clock = clock

    # -- what is there -------------------------------------------------------

    def current_sha(self) -> Optional[str]:
        try:
            return Path(os.readlink(self.current)).name
        except OSError:
            return None

    def _read(self, path: Path) -> str:
        try:
            return path.read_text(encoding="utf-8").strip()
        except OSError:
            return ""

    def fetch(self) -> str:
        """Newest commit of the followed branch."""
        branch = self._read(self.base / "branch") or "main"
        self._run(["git", "-C", str(self.repo), "fetch", "--quiet",
                   "--depth", "1", "origin", f"refs/heads/{branch}"])
        return self._run(
            ["git", "-C", str(self.repo), "rev-parse", "FETCH_HEAD"])

    # -- steps -----------------------------------------------------------------

    def unpack(self, sha: str) -> Path:
        """Put version *sha* into its folder and check that it starts."""
        target = self.releases / sha
        if target.is_dir():
            return target
        self.releases.mkdir(parents=True, exist_ok=True)
        work = self.releases / f"{sha}.new"
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir()
        archive = work / "archive.tar"
        self._run(["git", "-C", str(self.repo), "archive", "--format=tar",
                   "-o", str(archive), sha])
        self._run(["tar", "-xf", str(archive), "-C", str(work)])
        archive.unlink()
        date = self._run(["git", "-C", str(self.repo), "show", "-s",
                          "--format=%cs", sha])
        (work / "VERSION").write_text(f"{date} {sha[:7]}\n", encoding="utf-8")
        # A power cut must never leave a complete looking folder of empty files.
        _sync()
        os.replace(work, target)
        return target

    def install_packages(self, release: Path) -> None:
        """Debian packages, only when the list differs from the last one."""
        wanted = self._read(release / "deploy/box/packages.txt")
        done = self.base / "packages"
        if wanted == self._read(done):
            return
        self._run(["dpkg", "--configure", "-a"])  # after a power cut
        wait = "DPkg::Lock::Timeout=300"           # the system updates too
        self._run(["apt-get", "-o", wait, "update", "-qq"])
        self._run(
            ["apt-get", "-o", wait, "install", "-y", "-qq", *wanted.split()])
        done.write_text(wanted + "\n", encoding="utf-8")

    def check(self, release: Path) -> None:
        """The version has to load with the present settings."""
        python = ["env", "-C", str(release), "PYTHONDONTWRITEBYTECODE=1",
                  sys.executable, "-m"]
        self._run([*python, "upload_box", "--config", str(CONFIG), "--check"])
        # With a broken updater no later version could ever repair the box.
        self._run([*python, "upload_box.update", "--help"])

    def _check_new(self, sha: str, old: Optional[str]) -> None:
        try:
            self.check(self.releases / sha)
        except UpdateError:
            if old is not None:
                # Does the old one fail too, the settings are the problem and
                # not the new version: this raises, and nothing is discarded.
                self.check(self.releases / old)
            self._discard(sha)
            raise

    def switch(self, sha: str) -> None:
        link = self.base / "current.new"
        link.unlink(missing_ok=True)
        os.symlink(self.releases / sha, link)
        os.replace(link, self.current)

    def install_units(self) -> List[str]:
        """Copy the systemd units of the current version; return the changed."""
        changed = []
        for unit in sorted((self.current / "deploy/box/systemd").iterdir()):
            target = self._unit_dir / unit.name
            if self._read(unit) != self._read(target):
                tmp = target.with_name(target.name + ".new")
                shutil.copyfile(unit, tmp)
                os.replace(tmp, target)
                changed.append(unit.name)
        if changed:
            self._run(["systemctl", "daemon-reload"])
        return changed

    def _restart(self) -> None:
        changed = self.install_units()
        self._run(["systemctl", "restart", SERVICE])
        if "sts-upload-box-screen.service" in changed:
            self._run(["systemctl", "try-restart",
                       "sts-upload-box-screen.service"])

    def _healthy(self) -> bool:
        version = self._read(self.current / "VERSION")
        end = self._clock() + HEALTH_SECONDS
        while self._clock() < end:
            document = self._status()
            if document is not None and document.get("version") == version:
                return True
            self._sleep(2)
        return False

    # -- the whole thing -----------------------------------------------------

    def update(self, *, force: bool = False) -> str:
        """Bring the box up to date. Returns what happened, in German."""
        self._finish_interrupted()
        sha = self.fetch()
        old = self.current_sha()
        if sha == old:
            return "Schon aktuell"
        if sha in self._read(self._failed).split() and not force:
            return "Die neuste Version hat hier nicht funktioniert, bleibt weg"
        document = self._status()
        if document is not None and document.get("busy") and not force:
            return "Neue Version bereit, wartet auf das Ende der Arbeit"

        release = self.unpack(sha)
        self.install_packages(release)  # may fail for now: next hour again
        self._check_new(sha, old)
        self._trial.write_text(f"{sha} {old or ''}\n", encoding="utf-8")
        _sync()
        self.switch(sha)
        self._prove(sha, old)
        self._prune({sha, old or ""})
        return f"Aktualisiert auf {self._read(self.current / 'VERSION')}"

    def _finish_interrupted(self) -> None:
        """Power went off between the switch and the proof."""
        parts = self._read(self._trial).split()
        if parts and parts[0] == self.current_sha():
            self._prove(parts[0], parts[1] if len(parts) > 1 else None)
        self._trial.unlink(missing_ok=True)

    def _prove(self, sha: str, old: Optional[str]) -> None:
        try:
            self._restart()
            healthy = self._healthy()
        except UpdateError as exc:
            logger.error("%s", exc)
            healthy = False
        if not healthy and old and (self.releases / old).is_dir():
            self.switch(old)
            self._discard(sha)
            self._trial.unlink(missing_ok=True)
            self._restart()
            raise UpdateError(
                f"Version {sha[:7]} startet nicht, zurück auf {old[:7]}")
        self._trial.unlink(missing_ok=True)
        if not healthy:
            raise UpdateError(f"Version {sha[:7]} startet nicht")

    def _discard(self, sha: str) -> None:
        with self._failed.open("a", encoding="utf-8") as fh:
            fh.write(sha + "\n")
        shutil.rmtree(self.releases / sha, ignore_errors=True)

    def _prune(self, keep: set) -> None:
        for path in self.releases.iterdir():
            if path.name not in keep:
                shutil.rmtree(path, ignore_errors=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="STS-Upload-Box aktualisieren")
    parser.add_argument(
        "--force", action="store_true",
        help="auch während der Arbeit, und auch eine verworfene Version")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        print(Updater().update(force=args.force))
    except (UpdateError, OSError, subprocess.TimeoutExpired) as exc:
        print(f"Update nicht möglich: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
