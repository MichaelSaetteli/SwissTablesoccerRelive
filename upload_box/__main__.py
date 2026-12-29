"""Run the box: ``sudo python3 -m upload_box --config upload_box.json``."""

from __future__ import annotations

import argparse
import logging
import signal
import sys
from pathlib import Path

from upload_box.config import ConfigError, load_config
from upload_box.service import IngestService


def main() -> int:
    parser = argparse.ArgumentParser(description="STS-Upload-Box")
    parser.add_argument("--config", type=Path, required=True)
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        config = load_config(args.config)
    except ConfigError as exc:
        print(f"Einstellungen: {exc}", file=sys.stderr)
        return 2

    service = IngestService(config)

    def on_signal(_signum: int, _frame: object) -> None:
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, on_signal)
    try:
        service.run()
    except KeyboardInterrupt:
        pass
    finally:
        service.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
