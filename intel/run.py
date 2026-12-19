"""Entry point: `python -m intel.run` (loop forever) or `python -m intel.run --once`.

Every `news.interval_minutes` it refreshes news; once per `fundamentals.refresh_hours`
it refreshes the whitelist. Writes heartbeat.json so Docker can tell it is alive.
"""
from __future__ import annotations

import argparse
import logging
import sys
import time

from .fundamentals import run_fundamentals
from .news import run_news_cycle
from .settings import load_settings
from .state import iso, utcnow, write_json_atomic


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="News + fundamentals service for the spot bot")
    ap.add_argument("--user-data", default=None, help="user_data dir (default /freqtrade/user_data)")
    ap.add_argument("--once", action="store_true", help="run one cycle and exit")
    ap.add_argument("--force-fundamentals", action="store_true")
    args = ap.parse_args(argv)

    logging.basicConfig(level=logging.INFO, stream=sys.stdout,
                        format="%(asctime)s %(name)s %(levelname)s %(message)s")
    log = logging.getLogger("intel")
    cfg = load_settings(args.user_data)
    from pathlib import Path
    out = Path(cfg["output_dir"])
    log.info("intel service starting, output=%s, cryptopanic=%s", out,
             "on" if cfg["news"].get("cryptopanic_token") else "off")

    force = args.force_fundamentals
    while True:
        started = time.monotonic()
        try:
            run_fundamentals(cfg, force=force)
            force = False
        except Exception:  # noqa: BLE001
            log.exception("fundamentals cycle crashed")
        try:
            run_news_cycle(cfg)
        except Exception:  # noqa: BLE001
            log.exception("news cycle crashed")
        write_json_atomic(out / "heartbeat.json", {"at": iso(utcnow())})
        if args.once:
            return 0
        sleep_s = max(30.0, cfg["news"]["interval_minutes"] * 60 - (time.monotonic() - started))
        time.sleep(sleep_s)
        cfg = load_settings(args.user_data)  # pick up config edits without restart


if __name__ == "__main__":
    sys.exit(main())
