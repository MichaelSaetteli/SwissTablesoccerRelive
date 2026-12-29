"""Settings of the box, read from one JSON file (like the pipeline configs)."""

from __future__ import annotations

import json
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Optional


class ConfigError(ValueError):
    """The settings file is missing, malformed or has a bad value."""


@dataclass(frozen=True)
class BoxConfig:
    storage_root: Path                     # where the SSD is mounted
    mount_base: Path = Path("/run/sts-upload-box/cards")
    max_parallel_cards: int = 4            # cards read at the same time
    poll_seconds: float = 1.5
    min_free_gb: float = 5.0               # always kept free on the SSD
    # Refuse to run when storage_root is a plain folder: with the SSD
    # unplugged the box would otherwise fill up its own system card.
    require_storage_mount: bool = True
    # Block device of the SSD. Set: the box mounts it itself, whenever it
    # appears. None: something else does.
    storage_device: Optional[Path] = None
    server_url: str = ""                   # empty: only copy, never upload
    credentials_file: Path = Path("/etc/sts-upload-box/credentials.json")
    name: str = "Upload-Box"               # shown in Relive
    web_port: int = 80                     # status page; 0: none

    def __post_init__(self) -> None:
        if not 1 <= self.max_parallel_cards <= 24:
            raise ConfigError("max_parallel_cards muss zwischen 1 und 24 liegen")
        if self.poll_seconds <= 0:
            raise ConfigError("poll_seconds muss grösser als 0 sein")
        if self.min_free_gb < 0:
            raise ConfigError("min_free_gb darf nicht negativ sein")
        if not 0 <= self.web_port <= 65535:
            raise ConfigError("web_port muss zwischen 0 und 65535 liegen")
        if self.server_url and not self.server_url.startswith(
                ("http://", "https://")):
            raise ConfigError("server_url muss mit http:// oder https:// beginnen")


@dataclass(frozen=True)
class Credentials:
    username: str
    password: str = field(repr=False)


def load_credentials(path: Path) -> Credentials:
    """Read the Relive login. Never part of an error message."""
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        return Credentials(str(raw["username"]), str(raw["password"]))
    except OSError as exc:
        raise ConfigError(f"{path} ist nicht lesbar") from exc
    except (ValueError, KeyError, TypeError):
        raise ConfigError(
            f"{path} ist beschädigt (erwartet username und password)") from None


def load_config(path: Path) -> BoxConfig:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigError(f"{path} ist nicht lesbar: {exc}") from exc
    if not isinstance(raw, dict) or not raw.get("storage_root"):
        raise ConfigError(f"{path}: storage_root fehlt")
    unknown = set(raw) - {f.name for f in fields(BoxConfig)}
    if unknown:
        # A typo must not silently fall back to a default.
        raise ConfigError(
            f"{path}: unbekannte Einstellung {', '.join(sorted(unknown))}")
    for key in (
            "storage_root", "mount_base", "storage_device", "credentials_file"):
        if raw.get(key) is not None:
            raw[key] = Path(raw[key])
    try:
        return BoxConfig(**raw)
    except TypeError as exc:
        raise ConfigError(f"{path}: {exc}") from exc
