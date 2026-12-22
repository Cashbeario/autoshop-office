"""Command line for unattended operation: phone server, scheduled jobs, backups."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from datetime import timedelta
from pathlib import Path

from . import config, inventory, notify, phone, reports
from .context import Shop
from .util import ShopError


def run_jobs(shop: Shop, send: bool) -> dict:
    result = {"alerts": notify.generate_alerts(shop)}
    if send:
        result["delivery"] = notify.send_pending(shop)
    cutoff = (shop.now() - timedelta(days=2)).isoformat()
    with shop.tx():
        shop.conn.execute("DELETE FROM call_sessions WHERE updated_at < ?", (cutoff,))
    return result


def backup(shop: Shop, destination: Path | None = None) -> Path:
    folder = destination or shop.directory / "backups"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = folder / f"shop-{shop.now():%Y%m%d-%H%M%S}.db"
    copy = sqlite3.connect(target)
    try:
        shop.conn.backup(copy)
    finally:
        copy.close()
    os.chmod(target, 0o600)
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="autoshop", description="AutoShop Office")
    sub = parser.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init", help="create the data directory and settings")
    init.add_argument("--name", required=True)
    init.add_argument("--timezone", default="America/Chicago")
    serve = sub.add_parser("serve-phone", help="answer calls and texts")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8787)
    serve.add_argument("--insecure-dev", action="store_true", help="no signature check, localhost only")
    jobs_cmd = sub.add_parser("run-jobs", help="queue due alerts (schedule with cron)")
    jobs_cmd.add_argument("--send", action="store_true", help="also deliver queued messages")
    sub.add_parser("briefing", help="print the daily briefing")
    sub.add_parser("backup", help="write a consistent database copy")
    for name in ("import-parts", "import-labor"):
        sub.add_parser(name).add_argument("csv")
    args = parser.parse_args(argv)
    try:
        directory = config.data_dir()
        if args.command == "init":
            config.save({"shop_name": args.name, "timezone": args.timezone}, directory)
            Shop(directory).close()
            print(f"initialized {directory}")
            return 0
        if args.command == "serve-phone":
            phone.serve(directory, args.host, args.port, args.insecure_dev)
            return 0
        shop = Shop(directory, actor="cli")
        try:
            if args.command == "run-jobs":
                print(json.dumps(run_jobs(shop, args.send)))
            elif args.command == "briefing":
                print(json.dumps(reports.briefing(shop), indent=2))
            elif args.command == "backup":
                print(backup(shop))
            elif args.command == "import-parts":
                print(json.dumps(inventory.import_parts(shop, args.csv)))
            else:
                print(json.dumps(inventory.import_labor(shop, args.csv)))
        finally:
            shop.close()
    except ShopError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
