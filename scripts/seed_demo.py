#!/usr/bin/env python3
"""Seed a temporary demo SQLite database with 14 days of fictional FITstack data for UI preview."""

from __future__ import annotations

import argparse
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fitstack.config import Settings
from fitstack.db import Database
from fitstack.service import FitStackService


def seed_demo(db_path: Path) -> None:
    settings = Settings.from_env()
    db = Database(db_path)
    svc = FitStackService(db, settings)
    today = svc.today_local()

    # 14 days of fictional watch + meal + grade data
    for offset in range(14, -1, -1):
        d = today - timedelta(days=offset)
        d_str = d.isoformat()
        is_lift = offset in (13, 10, 7, 4, 1)
        steps = 6200 + ((offset * 743) % 4800)
        azm_total = 32 + ((offset * 13) % 45)
        asleep = 375 + ((offset * 17) % 75)
        awake = 22 + ((offset * 7) % 35)
        bed_hr = 21 if offset % 3 != 0 else 22
        bed_min = 35 + ((offset * 11) % 20)
        prev = d - timedelta(days=1)

        db.upsert_daily_health(
            {
                "date": d_str,
                "timezone": settings.timezone_name,
                "sleep": {
                    "start": f"{prev.isoformat()}T{bed_hr:02d}:{bed_min:02d}:00",
                    "end": f"{d_str}T05:35:00",
                    "minutes_asleep": asleep,
                    "minutes_awake": awake,
                },
                "sleep_sessions": [],
                "steps": steps,
                "active_zone_minutes": {
                    "fat_burn": int(azm_total * 0.7),
                    "cardio": int(azm_total * 0.25),
                    "peak": int(azm_total * 0.05),
                    "total": azm_total,
                },
                "total_calories_kcal": round(2350 + (steps * 0.05), 1),
                "resting_heart_rate": {"bpm": 53 + (offset % 4), "calculation_method": "WITH_SLEEP"},
                "daily_hrv": {"rmssd_ms": round(41.0 + ((offset * 5) % 16), 1)},
                "evening_heart_rate": {"avg_bpm": 62.0, "max_bpm": 78.0, "hourly": []},
                "weight": None,
                "body_fat": None,
                "exercises": (
                    [{"start": f"{d_str}T17:00:00", "display_name": "Strength training"}]
                    if is_lift
                    else []
                ),
            }
        )

        # Meals
        sync_st = "synced" if offset > 0 else "pending"
        sample_meals = [
            ("07:30", "Black coffee (6-cup pot)", 10, 0, 0, 0, 0, sync_st, False),
            ("08:00", "Whey protein shake + berries", 240, 34, 3, 20, 6, sync_st, False),
            ("08:05", "Creatine 5g", 0, 0, 0, 0, 0, sync_st, False),
            ("10:00", "Hash brown + Diet Coke", 140, 1, 8, 15, 1, sync_st, False),
            ("12:45", "Grilled chicken & black bean bowl", 640, 56, 18, 62, 14, sync_st, False),
        ]
        if offset > 0:
            sample_meals.append(
                ("18:30", "Salmon, roasted broccoli & sweet potato", 780, 55, 28, 68, 9, sync_st, False)
            )
        for idx, (t, name, cal, p, f, c, fib, st, skip) in enumerate(sample_meals):
            db.insert_meal(
                {
                    "idempotency_key": f"demo:{d_str}:{idx}",
                    "date": d_str,
                    "time": t,
                    "name": name,
                    "calories": cal,
                    "protein_g": p,
                    "fat_g": f,
                    "carbs_g": c,
                    "fiber_g": fib,
                    "skip_google_health": skip,
                    "sync_status": st,
                }
            )

    # Sunday weigh-ins (4 weeks)
    for w_idx, lbs in enumerate((178.4, 177.2, 176.1, 175.0)):
        wd = (today - timedelta(days=(3 - w_idx) * 7)).isoformat()
        db.insert_weight(
            {
                "idempotency_key": f"demo:weight:{w_idx}",
                "date": wd,
                "time": "09:30",
                "lbs": lbs,
                "notes": "Sunday morning weigh-in",
                "sync_status": "synced",
            }
        )

    # Sample lift sessions
    lift_days = [today - timedelta(days=4), today - timedelta(days=1)]
    for li, ld in enumerate(lift_days):
        wname = "Upper A" if li == 0 else "Upper B"
        sets = (
            [
                ("bench press", "1-3", "135", "8", "solid reps"),
                ("incline DB press", "1-3", "45", "12", "controlled"),
                ("band pull-aparts", "1-3", "band", "15", "warmup/posture"),
            ]
            if li == 0
            else [
                ("pull-ups", "1-3", "BW", "8", "clean tempo"),
                ("DB overhead press", "1-3", "35", "10", ""),
                ("DB rows", "1-3", "55", "10", "each side"),
            ]
        )
        for si, (ex, sl, wt, reps, notes) in enumerate(sets):
            db.insert_workout(
                {
                    "idempotency_key": f"demo:wo:{li}:{si}",
                    "date": ld.isoformat(),
                    "workout": wname,
                    "exercise": ex,
                    "set_label": sl,
                    "weight": wt,
                    "reps": reps,
                    "notes": notes,
                }
            )


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db", type=Path, default=Path("/tmp/fitstack-demo.db"))
    args = p.parse_args()
    seed_demo(args.db)
    print(f"Seeded demo database at {args.db}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
