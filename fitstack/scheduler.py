"""Lightweight in-process scheduler for 8 AM daily check, 8 PM EOD wrap-up, and 3 AM backup."""

from __future__ import annotations

import logging
import threading
from datetime import datetime

from fitstack.config import Settings
from fitstack.service import FitStackService

log = logging.getLogger("fitstack.scheduler")


class DailyScheduler:
    """Checks local civil clock every 20 seconds and triggers each daily job once per date."""

    def __init__(self, service: FitStackService, settings: Settings):
        self.service = service
        self.settings = settings
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_run: dict[str, str] = {}

    def start(self) -> None:
        if not self.settings.scheduler_enabled:
            log.info("Scheduler disabled via FITSTACK_SCHEDULER_ENABLED=false")
            return
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="fitstack-scheduler", daemon=True)
        self._thread.start()
        log.info(
            "Scheduler started (morning=%s, eod=%s, backup=%s, tz=%s)",
            self.settings.morning_check_time,
            self.settings.eod_wrapup_time,
            self.settings.backup_time,
            self.settings.timezone_name,
        )

    def stop(self) -> None:
        self._stop.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=3)

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick(datetime.now(self.settings.tz))
            except Exception:
                log.exception("Unexpected error in scheduler tick")
            self._stop.wait(20.0)

    def tick(self, now_local: datetime) -> list[str]:
        """Run any jobs matching now_local's HH:MM that haven't run today. Returns fired job names."""
        day_str = now_local.date().isoformat()
        hhmm = now_local.strftime("%H:%M")
        fired: list[str] = []

        if hhmm == self.settings.morning_check_time and self._last_run.get("morning") != day_str:
            self._last_run["morning"] = day_str
            fired.append("morning")
            try:
                res = self.service.run_daily_check(notify_webhook=True)
                log.info("Morning daily check complete: %s", res.get("grade_strip"))
            except Exception:
                log.exception("Morning daily check failed")

        if hhmm == self.settings.eod_wrapup_time and self._last_run.get("eod") != day_str:
            self._last_run["eod"] = day_str
            fired.append("eod")
            try:
                self.service.run_eod_wrapup(notify_webhook=True)
                log.info("EOD wrap-up complete for %s", day_str)
            except Exception:
                log.exception("EOD wrap-up failed")

        if hhmm == self.settings.backup_time and self._last_run.get("backup") != day_str:
            self._last_run["backup"] = day_str
            fired.append("backup")
            try:
                path = self.service.db.backup(
                    self.settings.backup_dir, keep_days=self.settings.backup_keep_days
                )
                self.service.db.record_sync_run("backup", "ok", {"path": str(path)}, target_date=day_str)
                log.info("Nightly SQLite backup written to %s", path)
            except Exception:
                log.exception("Nightly SQLite backup failed")

        return fired
