"""Run the box: ``sudo python3 -m upload_box --config upload_box.json``."""

from __future__ import annotations

import argparse
import logging
import signal
import sys
from pathlib import Path

from upload_box.config import ConfigError, load_config, load_credentials
from upload_box.service import IngestService
from upload_box.uploader import Uploader


def main() -> int:
    parser = argparse.ArgumentParser(description="STS-Upload-Box")
    parser.add_argument("--config", type=Path, required=True)
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        config = load_config(args.config)
        credentials = (
            load_credentials(config.credentials_file)
            if config.server_url else None)
    except ConfigError as exc:
        print(f"Einstellungen: {exc}", file=sys.stderr)
        return 2

    service = IngestService(config)
    uploader = None
    if credentials is not None:
        uploader = Uploader(
            config, service.store, credentials=credentials,
            storage_ok=lambda: service.storage_ok)

    def on_signal(_signum: int, _frame: object) -> None:
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, on_signal)
    try:
        if uploader is not None:
            uploader.start()
        service.run()
    except KeyboardInterrupt:
        pass
    finally:
        if uploader is not None:
            uploader.stop()
        service.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
