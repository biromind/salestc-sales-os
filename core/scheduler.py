"""Tiny daily scheduler for the Sales Manager.

Runs inside the web app as a daemon thread. At the configured plan time it
generates the day's tasks; at the digest time it writes the end-of-day report.
"""

from __future__ import annotations

import threading
from datetime import date, datetime

from core import manager
from core.db import get_conn, get_setting


class DailyScheduler(threading.Thread):
    def __init__(self, interval: int = 30) -> None:
        super().__init__(name="sales-os-scheduler", daemon=True)
        self.interval = interval
        self._stop_event = threading.Event()
        self._last_plan_day: str | None = None
        self._last_digest_day: str | None = None

    def stop(self) -> None:
        self._stop_event.set()

    def _run_plan(self, day: str) -> None:
        with get_conn() as conn:
            result = manager.generate_daily_plan(conn, day)
        self._last_plan_day = day
        if result["created"]:
            print(f"[scheduler] daily plan created for {day} ({result['created']} tasks)")

    def _run_digest(self, day: str) -> None:
        with get_conn() as conn:
            manager.daily_digest(conn, day)
        self._last_digest_day = day
        print(f"[scheduler] daily digest generated for {day}")

    def run(self) -> None:
        # Catch up on startup so the dashboard is never empty on day one.
        today = date.today().isoformat()
        now_hm = datetime.now().strftime("%H:%M")
        self._run_plan(today)

        with get_conn() as conn:
            plan_time = get_setting(conn, "plan_time", "08:00") or "08:00"
            digest_time = get_setting(conn, "digest_time", "18:00") or "18:00"

        # Starting after hours should not fire an empty digest immediately.
        if now_hm >= digest_time:
            self._last_digest_day = today

        while not self._stop_event.wait(self.interval):
            today = date.today().isoformat()
            now_hm = datetime.now().strftime("%H:%M")

            if today != self._last_plan_day or (now_hm >= plan_time and self._last_plan_day != today):
                self._run_plan(today)

            if now_hm >= digest_time and self._last_digest_day != today:
                self._run_digest(today)

    def status(self) -> dict:
        return {
            "running": self.is_alive(),
            "last_plan_day": self._last_plan_day,
            "last_digest_day": self._last_digest_day,
        }
