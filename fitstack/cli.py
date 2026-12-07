"""CLI entry point for FITstack (serve, consent-url, exchange-code, pull, daily-check, backup)."""

from __future__ import annotations

import argparse
import json
import logging
import signal
import sys
import threading
from datetime import date, timedelta
from pathlib import Path

from fitstack.config import Settings
from fitstack.db import Database
from fitstack.google_health import build_consent_url, exchange_auth_code
from fitstack.scheduler import DailyScheduler
from fitstack.server import FitStackHTTPServer
from fitstack.service import FitStackService


def _build_service(settings: Settings) -> FitStackService:
    db = Database(settings.db_path)
    return FitStackService(db, settings)


def cmd_serve(args: argparse.Namespace, settings: Settings) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    if args.db or args.no_scheduler:
        from dataclasses import replace

        settings = replace(
            settings,
            db_path=args.db.resolve() if args.db else settings.db_path,
            scheduler_enabled=False if args.no_scheduler else settings.scheduler_enabled,
        )
    service = _build_service(settings)
    scheduler = DailyScheduler(service, settings)
    host = args.host or settings.host
    port = args.port or settings.port
    httpd = FitStackHTTPServer((host, port), service, settings)

    shutting_down = threading.Event()

    def _shutdown(_sig, _frame):
        if shutting_down.is_set():
            return
        shutting_down.set()
        logging.getLogger("fitstack").info("Shutting down FITstack...")
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    scheduler.start()
    logging.getLogger("fitstack").info("FITstack listening on http://%s:%d", host, port)
    try:
        httpd.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        pass
    finally:
        scheduler.stop()
        httpd.server_close()
    return 0


def cmd_consent_url(args: argparse.Namespace, settings: Settings) -> int:
    cid = settings.resolve_client_id()
    if not cid:
        print("Error: set GOOGLE_HEALTH_CLIENT_ID or provide client_id.txt", file=sys.stderr)
        return 1
    print(build_consent_url(cid, include_write=not args.readonly))
    return 0


def cmd_exchange_code(args: argparse.Namespace, settings: Settings) -> int:
    cid = settings.resolve_client_id()
    payload = exchange_auth_code(
        args.code,
        client_id=cid,
        client_secret=settings.google_client_secret,
        tokens_path=settings.tokens_path,
    )
    print(f"Saved OAuth tokens (mode 600) to {settings.tokens_path}")
    print(f"Scopes: {payload.get('scope', '')}")
    return 0


def cmd_pull(args: argparse.Namespace, settings: Settings) -> int:
    service = _build_service(settings)
    today = service.today_local()
    start = date.fromisoformat(args.start) if args.start else (today - timedelta(days=1))
    end = date.fromisoformat(args.end) if args.end else today
    res = service.pull_google_health(start, end)
    print(json.dumps(res, indent=2))
    return 1 if res.get("errors") else 0


def cmd_daily_check(args: argparse.Namespace, settings: Settings) -> int:
    service = _build_service(settings)
    res = service.run_daily_check(
        target_date=args.date,
        sync_google=not args.no_sync,
        pull_google=not args.no_pull,
        notify_webhook=args.notify,
    )
    print(json.dumps(res, indent=2))
    return 0


def cmd_backup(_args: argparse.Namespace, settings: Settings) -> int:
    db = Database(settings.db_path)
    out = db.backup(settings.backup_dir, keep_days=settings.backup_keep_days)
    print(f"Backup written to {out}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="fitstack", description="FITstack backend & MCP server")
    p.add_argument("--env-file", type=Path, default=None, help="Optional path to .env file")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("serve", help="Run the HTTP API, MCP server, scheduler, and Web UI")
    s.add_argument("--host", default=None)
    s.add_argument("--port", type=int, default=None)
    s.add_argument("--db", type=Path, default=None, help="Override SQLite DB path")
    s.add_argument("--no-scheduler", action="store_true", help="Disable background scheduler")
    s.set_defaults(func=cmd_serve)

    c = sub.add_parser("consent-url", help="Print the Google OAuth consent URL")
    c.add_argument("--readonly", action="store_true", help="Request readonly scopes only")
    c.set_defaults(func=cmd_consent_url)

    ex = sub.add_parser("exchange-code", help="Exchange an OAuth authorization code for tokens.json")
    ex.add_argument("--code", required=True, help="Authorization code from redirect URL")
    ex.set_defaults(func=cmd_exchange_code)

    pl = sub.add_parser("pull", help="Pull Pixel Watch data from Google Health into SQLite")
    pl.add_argument("--start", default=None, help="Start YYYY-MM-DD (default: yesterday)")
    pl.add_argument("--end", default=None, help="End YYYY-MM-DD (default: today)")
    pl.set_defaults(func=cmd_pull)

    dc = sub.add_parser("daily-check", help="Run the morning finalize/sync/pull/grade pipeline")
    dc.add_argument("--date", default=None, help="Target date YYYY-MM-DD (default: yesterday)")
    dc.add_argument("--no-sync", action="store_true", help="Skip pushing meals to Google Health")
    dc.add_argument("--no-pull", action="store_true", help="Skip pulling from Google Health")
    dc.add_argument("--notify", action="store_true", help="Send morning webhook after check")
    dc.set_defaults(func=cmd_daily_check)

    bk = sub.add_parser("backup", help="Create a compressed SQLite online backup")
    bk.set_defaults(func=cmd_backup)
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    settings = Settings.from_env(args.env_file)
    return args.func(args, settings)


if __name__ == "__main__":
    sys.exit(main())
