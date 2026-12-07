"""Unit tests for FITstack's Sleep, Activity, Food, and Overall grading engine."""

from __future__ import annotations

import unittest
from datetime import date, datetime
from zoneinfo import ZoneInfo

from fitstack.grading import (
    activity_grade,
    energy_grade,
    format_grade_strip,
    grade_day,
    sleep_grade,
)

TZ = ZoneInfo("America/New_York")


class GradingTests(unittest.TestCase):
    def test_sleep_duration_and_weeknight_bedtime_penalties(self) -> None:
        # 7h10 asleep, 20m awake, in bed at 21:45 on a Tuesday -> A
        g = sleep_grade(
            430,
            20,
            sleep_start=datetime(2026, 12, 1, 21, 45, tzinfo=TZ),
            night=date(2026, 12, 1),
        )
        self.assertEqual(g, "A")

        # Same duration, in bed at 22:15 on a weeknight -> drops 1 step to A-
        g_late1 = sleep_grade(
            430,
            20,
            sleep_start=datetime(2026, 12, 1, 22, 15, tzinfo=TZ),
            night=date(2026, 12, 1),
        )
        self.assertEqual(g_late1, "A-")

        # In bed at 23:15 on a weeknight -> drops 2 steps to B+
        g_late2 = sleep_grade(
            430,
            20,
            sleep_start=datetime(2026, 12, 1, 23, 15, tzinfo=TZ),
            night=date(2026, 12, 1),
        )
        self.assertEqual(g_late2, "B+")

    def test_sleep_awake_penalties_and_movie_night_wake_grace(self) -> None:
        # 6h50 (B+), awake 95 min removes plus -> B
        self.assertEqual(sleep_grade(410, 95), "B")
        # 6h50 (B+), awake 185 min drops two steps -> B-
        self.assertEqual(sleep_grade(410, 185), "B-")

        # Friday movie night: 23:30 bedtime NOT penalized if wake is within 60 min of 06:00 weekday wake
        from datetime import time

        g_ok = sleep_grade(
            425,
            15,
            sleep_start=datetime(2026, 12, 4, 23, 30, tzinfo=TZ),
            sleep_end=datetime(2026, 12, 5, 6, 45, tzinfo=TZ),
            movie_night=True,
            weekday_wake=time(6, 0),
            night=date(2026, 12, 4),
        )
        self.assertEqual(g_ok, "A")

        # Sleeping in 80 min past weekday wake on Saturday morning drops 1 step -> A-
        g_late_wake = sleep_grade(
            425,
            15,
            sleep_start=datetime(2026, 12, 4, 23, 30, tzinfo=TZ),
            sleep_end=datetime(2026, 12, 5, 7, 20, tzinfo=TZ),
            movie_night=True,
            weekday_wake=time(6, 0),
            night=date(2026, 12, 4),
        )
        self.assertEqual(g_late_wake, "A-")

    def test_activity_floors(self) -> None:
        # Training day with low steps still gets A- floor
        self.assertEqual(activity_grade(2500, 10, training_day=True), "A-")
        # Rest day with very low steps gets C floor
        self.assertEqual(activity_grade(1000, 0, training_day=False), "C")
        # Hitting baseline steps & AZM gets A
        self.assertEqual(activity_grade(9000, 50, training_day=False), "A")

    def test_energy_range_and_step_downs(self) -> None:
        self.assertEqual(energy_grade(1500), "A")
        self.assertEqual(energy_grade(2100), "A")
        self.assertEqual(energy_grade(2600), "A")
        self.assertEqual(energy_grade(2650), "A-")
        self.assertEqual(energy_grade(2850), "B+")
        self.assertEqual(energy_grade(1450), "A-")

    def test_full_grade_day_with_exempt_items_and_wake_date_sleep(self) -> None:
        day = date(2026, 12, 5)  # Saturday
        health = {
            "2026-12-05": {
                "date": "2026-12-05",
                "steps": 9313,
                "active_zone_minutes": {"total": 74},
                "total_calories_kcal": 2633.7,
                "exercises": [{"start": "2026-12-05T17:01:02", "display_name": "Strength training"}],
            },
            # Night starting Dec 5 is stored on Dec 6!
            "2026-12-06": {
                "date": "2026-12-06",
                "sleep": {
                    "start": "2026-12-05T22:39:00",
                    "end": "2026-12-06T05:31:00",
                    "minutes_asleep": 378,
                    "minutes_awake": 34,
                },
            },
        }
        meals = [
            # Exempt items should NOT ding quality
            {
                "date": "2026-12-05",
                "time": "10:00",
                "name": "McDonald's hash brown",
                "calories": 140,
                "protein_g": 1,
                "fat_g": 8,
                "carbs_g": 15,
                "fiber_g": 1,
                "notes": "",
            },
            {
                "date": "2026-12-05",
                "time": "10:00",
                "name": "Diet Coke",
                "calories": 0,
                "protein_g": 0,
                "fat_g": 0,
                "carbs_g": 0,
                "fiber_g": 0,
                "notes": "",
            },
            # Pre-fuel 2 hours before 17:01 lift
            {
                "date": "2026-12-05",
                "time": "15:00",
                "name": "Whey shake + berries",
                "calories": 350,
                "protein_g": 45,
                "fat_g": 4,
                "carbs_g": 35,
                "fiber_g": 8,
                "notes": "",
            },
            # Dinner well before 22:39 sleep
            {
                "date": "2026-12-05",
                "time": "19:00",
                "name": "Chicken bowl with black beans",
                "calories": 1200,
                "protein_g": 110,
                "fat_g": 35,
                "carbs_g": 95,
                "fiber_g": 12,
                "notes": "",
            },
            # Skipped drink right before bed should not trigger 'ate late'
            {
                "date": "2026-12-05",
                "time": "22:10",
                "name": "Liquid Death Doctor Death",
                "calories": 10,
                "protein_g": 0,
                "fat_g": 0,
                "carbs_g": 2,
                "fiber_g": 0,
                "notes": "",
            },
        ]

        report = grade_day(
            day,
            meals=meals,
            health_by_date=health,
            workout_dates=set(),
            practice_dates=set(),
            tz=TZ,
        )
        self.assertEqual(report["activity_letter"], "A")
        self.assertEqual(report["food_parts"]["quality"], "A")
        self.assertEqual(report["food_parts"]["protein"], "A")
        self.assertEqual(report["food_parts"]["energy"], "A")
        self.assertEqual(report["food_parts"]["timing"], "A")
        self.assertEqual(report["food_hint"], "fiber low")
        self.assertIsNotNone(report["overall"])

        strip = format_grade_strip(report)
        self.assertIn("Yesterday:", strip)
        self.assertIn("156g protein, fiber low", strip)
        self.assertIn("9,313 steps", strip)


if __name__ == "__main__":
    unittest.main()
