"""python -m agent.sync [--once]   Run the sync worker (needs DATABASE_URL and `sync.enabled: true`)."""
import argparse
import asyncio
import logging


from ..db import PgPool
from ..config import load_config
from . import build_sinks
from .worker import run_forever, run_once


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--once", action="store_true", help="one delivery pass, then exit")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO)
    cfg = load_config()
    sinks = build_sinks(cfg)
    if not sinks:
        raise SystemExit("no sink is enabled: set sync.salesforce.enabled or sync.frappe.enabled in the tenant config")
    pool = PgPool(timeout_s=15)
    print(asyncio.run(run_once(pool, sinks)) if args.once else asyncio.run(run_forever(pool, sinks)))


if __name__ == "__main__":
    main()
