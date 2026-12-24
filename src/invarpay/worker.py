"""Asks the gateways about everything whose outcome is not known, every few seconds."""

from __future__ import annotations

import logging
import signal
import threading

from invarpay.config import load
from invarpay.office import Office

logger = logging.getLogger("invarpay")


def run(office: Office, every: float = 10, stop: threading.Event | None = None) -> None:
    stop = stop or threading.Event()
    while not stop.is_set():
        try:
            done = office.sweep()
            if any(done.values()):
                logger.info(
                    "Checked %(checked)s, no answer %(no_answer)s, refunds %(refunds)s", done
                )
        except Exception:  # the next round may work, and nothing is lost: the work is in the tables
            logger.exception("This round failed")
        stop.wait(every)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    settings = load()
    settings.check()
    office = Office(settings)
    office.create_tables()
    stop = threading.Event()
    for name in (signal.SIGTERM, signal.SIGINT):
        signal.signal(name, lambda *_: stop.set())
    logger.info("The worker is running")
    run(office, stop=stop)
    office.close()


if __name__ == "__main__":
    main()
