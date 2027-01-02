"""Run the box: ``sudo python3 -m upload_box --config upload_box.json``."""

from __future__ import annotations

import argparse
import logging
import signal
import sys
from pathlib import Path

from upload_box.assign import Assigner
from upload_box.config import ConfigError, load_config, load_credentials
from upload_box.reporter import Reporter
from upload_box.service import IngestService
from upload_box.status import StatusBoard
from upload_box.storage import StorageMount
from upload_box.uploader import Uploader
from upload_box.web import WebServer, create_app
from upload_box.wifi import Wifi


def main() -> int:
    parser = argparse.ArgumentParser(description="STS-Upload-Box")
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument(
        "--check", action="store_true",
        help="only check that program and settings load")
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

    if args.check:
        return 0

    storage = {}
    if config.storage_device is not None:
        storage["prepare_storage"] = StorageMount(
            config.storage_device, config.storage_root).ensure
    service = IngestService(config, **storage)
    uploader = None
    if credentials is not None:
        uploader = Uploader(
            config, service.store, credentials=credentials,
            storage_ok=lambda: service.storage_ok)
    board = StatusBoard(service, uploader, name=config.name)

    # Everything beside the ingest. Started in this order, stopped in reverse.
    helpers = []
    if config.web_port:
        try:
            helpers.append(WebServer(
                create_app(
                    board.document, Wifi(),
                    Assigner(service.store, uploader) if uploader else None),
                "0.0.0.0", config.web_port))
        except OSError as exc:
            # Copying matters more than the page.
            logging.error("No status page on port %d: %s", config.web_port, exc)
    if uploader is not None and credentials is not None:
        helpers.append(uploader)
        helpers.append(Reporter(
            config.server_url, board.document, credentials=credentials,
            link=uploader.link, uploading=lambda: uploader.busy))

    def on_signal(_signum: int, _frame: object) -> None:
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, on_signal)
    try:
        for helper in helpers:
            helper.start()
        service.run()
    except KeyboardInterrupt:
        pass
    finally:
        for helper in reversed(helpers):
            helper.stop()
        service.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
