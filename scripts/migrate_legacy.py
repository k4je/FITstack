#!/usr/bin/env python3
"""One-time idempotent migration from legacy /workspace/fit CSV/JSON files into FITstack SQLite.

Run locally against your exported legacy folder (kept outside git):
  python3 scripts/migrate_legacy.py --source /path/to/legacy-fit --db ./data/fitstack.db
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sys
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fitstack.db import Database
from fitstack.grading import FIBER_RE

SKIP_MEAL_NAMES = {"total", "daily total", "totals"}


def _parse_date(raw: str) -> str | None:
    text = (raw or "").strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y"):
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _num(raw: str | None, default: float = 0.0) -> float:
    text = (raw or "").strip().replace(",", "")
    if not text:
        return default
    try:
        return float(text)
    except ValueError:
        return default


def _opt_num(raw: str | None) -> float | None:
    text = (raw or "").strip().replace(",", "")
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _hash_key(*parts: str) -> str:
    return "legacy:" + hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:24]


def migrate(source_dir: Path, db_path: Path, *, mark_meals_synced_before: str | None = None) -> dict[str, int]:
    db = Database(db_path)
    counts = {"meals": 0, "weights": 0, "workouts": 0, "daily_health": 0, "kitchen_picks": 0}
    cutoff = mark_meals_synced_before or date.today().isoformat()

    # 1. meals.csv
    meals_csv = source_dir / "meals.csv"
    if meals_csv.exists():
        with meals_csv.open(newline="", encoding="utf-8") as f:
            for idx, row in enumerate(csv.DictReader(f)):
                name = (row.get("name") or "").strip()
                if not name or name.lower() in SKIP_MEAL_NAMES:
                    continue
                d = _parse_date(row.get("date") or "")
                if not d:
                    continue
                t = (row.get("time") or "12:00").strip()[:5] or "12:00"
                notes = (row.get("notes") or "").strip()
                m = FIBER_RE.search(notes)
                fiber = float(m.group(1)) if m else 0.0
                cals = _num(row.get("calories"))
                sync_status = "synced" if d < cutoff else "pending"
                idem = _hash_key("meal", str(idx), d, t, name, str(cals))
                _, created = db.insert_meal(
                    {
                        "idempotency_key": idem,
                        "date": d,
                        "time": t,
                        "name": name,
                        "calories": cals,
                        "protein_g": _num(row.get("protein_g")),
                        "fat_g": _num(row.get("fat_g")),
                        "carbs_g": _num(row.get("carbs_g")),
                        "fiber_g": fiber,
                        "sugar_g": _opt_num(row.get("sugar_g")),
                        "notes": notes,
                        "skip_google_health": False,
                        "sync_status": sync_status,
                    }
                )
                if created:
                    counts["meals"] += 1

    # 2. weight.csv
    weight_csv = source_dir / "weight.csv"
    if weight_csv.exists():
        with weight_csv.open(newline="", encoding="utf-8") as f:
            for idx, row in enumerate(csv.DictReader(f)):
                d = _parse_date(row.get("date") or "")
                lbs = _opt_num(row.get("lbs"))
                if not d or lbs is None:
                    continue
                t = (row.get("time") or "09:00").strip()[:5] or "09:00"
                idem = _hash_key("weight", str(idx), d, t, str(lbs))
                _, created = db.insert_weight(
                    {
                        "idempotency_key": idem,
                        "date": d,
                        "time": t,
                        "lbs": lbs,
                        "notes": (row.get("notes") or "").strip(),
                        "sync_status": "synced",
                    }
                )
                if created:
                    counts["weights"] += 1

    # 3. workouts/log.csv
    workouts_csv = source_dir / "workouts" / "log.csv"
    if workouts_csv.exists():
        with workouts_csv.open(newline="", encoding="utf-8") as f:
            for idx, row in enumerate(csv.DictReader(f)):
                d = _parse_date(row.get("date") or "")
                workout = (row.get("workout") or "").strip()
                exercise = (row.get("exercise") or "").strip()
                if not d or not workout or not exercise:
                    continue
                idem = _hash_key("workout", str(idx), d, workout, exercise, str(row.get("set") or ""))
                _, created = db.insert_workout(
                    {
                        "idempotency_key": idem,
                        "date": d,
                        "workout": workout,
                        "exercise": exercise,
                        "set_label": (row.get("set") or "1").strip(),
                        "weight": (row.get("weight") or "").strip(),
                        "reps": (row.get("reps") or "").strip(),
                        "notes": (row.get("notes") or "").strip(),
                    }
                )
                if created:
                    counts["workouts"] += 1

    # 4. data/YYYY-MM-DD.json
    data_dir = source_dir / "data"
    if data_dir.is_dir():
        for path in sorted(data_dir.glob("????-??-??.json")):
            payload = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(payload, dict) and payload.get("date"):
                db.upsert_daily_health(payload)
                counts["daily_health"] += 1

    # 5. kitchen/suggestions.json
    suggestions_path = source_dir / "kitchen" / "suggestions.json"
    if suggestions_path.exists():
        picks = json.loads(suggestions_path.read_text(encoding="utf-8"))
        if isinstance(picks, dict) and isinstance(picks.get("actions"), list):
            db.set_kv("kitchen_picks", picks)
            counts["kitchen_picks"] = 1

    return counts


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--source", type=Path, required=True, help="Legacy /workspace/fit export directory")
    p.add_argument("--db", type=Path, default=Path("./data/fitstack.db"), help="Target SQLite path")
    p.add_argument(
        "--mark-synced-before",
        default=None,
        help="YYYY-MM-DD cutoff; meals before this date are marked 'synced' (default: today)",
    )
    args = p.parse_args()
    counts = migrate(args.source, args.db, mark_meals_synced_before=args.mark_synced_before)
    print(json.dumps({"migrated": counts}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
