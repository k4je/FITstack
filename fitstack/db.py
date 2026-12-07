"""SQLite persistence layer for FITstack (WAL mode, idempotent writes, online backups)."""

from __future__ import annotations

import gzip
import json
import shutil
import sqlite3
import tempfile
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS meals (
    id TEXT PRIMARY KEY,
    idempotency_key TEXT UNIQUE,
    date TEXT NOT NULL,
    time TEXT NOT NULL,
    name TEXT NOT NULL,
    calories REAL NOT NULL,
    protein_g REAL NOT NULL,
    fat_g REAL NOT NULL,
    carbs_g REAL NOT NULL,
    fiber_g REAL NOT NULL DEFAULT 0.0,
    sugar_g REAL,
    meal_type TEXT,
    notes TEXT NOT NULL DEFAULT '',
    skip_google_health INTEGER NOT NULL DEFAULT 0,
    sync_status TEXT NOT NULL DEFAULT 'pending',
    google_point_name TEXT,
    sync_error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_meals_date_time ON meals(date, time);
CREATE INDEX IF NOT EXISTS idx_meals_sync_status ON meals(sync_status, date);

CREATE TABLE IF NOT EXISTS weights (
    id TEXT PRIMARY KEY,
    idempotency_key TEXT UNIQUE,
    date TEXT NOT NULL,
    time TEXT NOT NULL,
    lbs REAL NOT NULL,
    grams REAL NOT NULL,
    notes TEXT NOT NULL DEFAULT '',
    sync_status TEXT NOT NULL DEFAULT 'pending',
    google_point_name TEXT,
    sync_error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_weights_date ON weights(date);

CREATE TABLE IF NOT EXISTS workouts (
    id TEXT PRIMARY KEY,
    idempotency_key TEXT UNIQUE,
    date TEXT NOT NULL,
    workout TEXT NOT NULL,
    exercise TEXT NOT NULL,
    set_label TEXT NOT NULL DEFAULT '1',
    weight TEXT NOT NULL DEFAULT '',
    reps TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_workouts_date ON workouts(date);

CREATE TABLE IF NOT EXISTS daily_health (
    date TEXT PRIMARY KEY,
    timezone TEXT NOT NULL DEFAULT 'America/New_York',
    steps INTEGER,
    azm_total INTEGER,
    azm_fat_burn INTEGER,
    azm_cardio INTEGER,
    azm_peak INTEGER,
    total_calories_kcal REAL,
    resting_hr INTEGER,
    hrv_rmssd_ms REAL,
    evening_hr_avg REAL,
    evening_hr_max REAL,
    weight_lbs REAL,
    body_fat_pct REAL,
    sleep_start TEXT,
    sleep_end TEXT,
    minutes_asleep INTEGER,
    minutes_awake INTEGER,
    payload_json TEXT NOT NULL,
    pulled_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS kv_store (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS journal (
    id TEXT PRIMARY KEY,
    idempotency_key TEXT UNIQUE,
    date TEXT NOT NULL,
    kind TEXT NOT NULL,
    body TEXT NOT NULL,
    grade_json TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_journal_date ON journal(date);

CREATE TABLE IF NOT EXISTS daily_grades (
    date TEXT PRIMARY KEY,
    overall TEXT,
    sleep_letter TEXT,
    activity_letter TEXT,
    food_letter TEXT,
    food_hint TEXT,
    grade_strip TEXT,
    report_json TEXT NOT NULL,
    computed_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sync_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_type TEXT NOT NULL,
    target_date TEXT,
    status TEXT NOT NULL,
    details_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def new_id() -> str:
    return str(uuid.uuid4())


class Database:
    """Thread-safe SQLite wrapper with WAL mode and structured CRUD helpers."""

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._write_lock = threading.RLock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=10000")
        return conn

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def write(self) -> Iterator[sqlite3.Connection]:
        with self._write_lock:
            conn = self._connect()
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def _init_schema(self) -> None:
        with self.write() as conn:
            conn.executescript(SCHEMA_SQL)

    # --- Meals ---

    @staticmethod
    def _meal_row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["skip_google_health"] = bool(d["skip_google_health"])
        d["net_carbs_g"] = round(max(0.0, float(d["carbs_g"]) - float(d["fiber_g"])), 1)
        return d

    def get_meal(self, meal_id: str) -> dict[str, Any] | None:
        with self.read() as conn:
            row = conn.execute("SELECT * FROM meals WHERE id = ?", (meal_id,)).fetchone()
            return self._meal_row_to_dict(row) if row else None

    def get_meal_by_idempotency_key(self, key: str) -> dict[str, Any] | None:
        with self.read() as conn:
            row = conn.execute(
                "SELECT * FROM meals WHERE idempotency_key = ?", (key,)
            ).fetchone()
            return self._meal_row_to_dict(row) if row else None

    def insert_meal(self, meal: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        """Insert a meal idempotently. Returns (meal_dict, created_bool)."""
        idem = meal.get("idempotency_key")
        with self.write() as conn:
            if idem:
                existing = conn.execute(
                    "SELECT * FROM meals WHERE idempotency_key = ?", (idem,)
                ).fetchone()
                if existing:
                    return self._meal_row_to_dict(existing), False
            now = utc_now_iso()
            meal_id = meal.get("id") or new_id()
            skip = 1 if meal.get("skip_google_health") else 0
            sync_status = meal.get("sync_status") or ("skipped" if skip else "pending")
            conn.execute(
                """
                INSERT INTO meals (
                    id, idempotency_key, date, time, name,
                    calories, protein_g, fat_g, carbs_g, fiber_g, sugar_g,
                    meal_type, notes, skip_google_health, sync_status,
                    google_point_name, sync_error, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    meal_id,
                    idem,
                    meal["date"],
                    meal["time"],
                    meal["name"],
                    float(meal["calories"]),
                    float(meal["protein_g"]),
                    float(meal["fat_g"]),
                    float(meal["carbs_g"]),
                    float(meal.get("fiber_g") or 0.0),
                    float(meal["sugar_g"]) if meal.get("sugar_g") is not None else None,
                    meal.get("meal_type"),
                    meal.get("notes") or "",
                    skip,
                    sync_status,
                    meal.get("google_point_name"),
                    meal.get("sync_error"),
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM meals WHERE id = ?", (meal_id,)).fetchone()
            return self._meal_row_to_dict(row), True

    def update_meal(self, meal_id: str, fields: dict[str, Any]) -> dict[str, Any] | None:
        allowed = {
            "date",
            "time",
            "name",
            "calories",
            "protein_g",
            "fat_g",
            "carbs_g",
            "fiber_g",
            "sugar_g",
            "meal_type",
            "notes",
            "skip_google_health",
            "sync_status",
            "google_point_name",
            "sync_error",
        }
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            return self.get_meal(meal_id)
        if "skip_google_health" in updates:
            updates["skip_google_health"] = 1 if updates["skip_google_health"] else 0
        updates["updated_at"] = utc_now_iso()
        cols = ", ".join(f"{k} = ?" for k in updates)
        vals = list(updates.values()) + [meal_id]
        with self.write() as conn:
            cur = conn.execute(f"UPDATE meals SET {cols} WHERE id = ?", vals)
            if cur.rowcount == 0:
                return None
            row = conn.execute("SELECT * FROM meals WHERE id = ?", (meal_id,)).fetchone()
            return self._meal_row_to_dict(row) if row else None

    def delete_meal(self, meal_id: str) -> bool:
        with self.write() as conn:
            cur = conn.execute("DELETE FROM meals WHERE id = ?", (meal_id,))
            return cur.rowcount > 0

    def list_meals(
        self,
        *,
        day: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        sync_status: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if day is not None:
            clauses.append("date = ?")
            params.append(day)
        if start_date is not None:
            clauses.append("date >= ?")
            params.append(start_date)
        if end_date is not None:
            clauses.append("date <= ?")
            params.append(end_date)
        if sync_status is not None:
            clauses.append("sync_status = ?")
            params.append(sync_status)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self.read() as conn:
            rows = conn.execute(
                f"SELECT * FROM meals {where} ORDER BY date ASC, time ASC, created_at ASC",
                params,
            ).fetchall()
            return [self._meal_row_to_dict(r) for r in rows]

    # --- Weights ---

    def insert_weight(self, weight: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        idem = weight.get("idempotency_key")
        with self.write() as conn:
            if idem:
                existing = conn.execute(
                    "SELECT * FROM weights WHERE idempotency_key = ?", (idem,)
                ).fetchone()
                if existing:
                    return dict(existing), False
            now = utc_now_iso()
            wid = weight.get("id") or new_id()
            lbs = float(weight["lbs"])
            grams = float(weight.get("grams") or round(lbs * 453.59237, 2))
            conn.execute(
                """
                INSERT INTO weights (
                    id, idempotency_key, date, time, lbs, grams, notes,
                    sync_status, google_point_name, sync_error, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    wid,
                    idem,
                    weight["date"],
                    weight["time"],
                    lbs,
                    grams,
                    weight.get("notes") or "",
                    weight.get("sync_status") or "pending",
                    weight.get("google_point_name"),
                    weight.get("sync_error"),
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM weights WHERE id = ?", (wid,)).fetchone()
            return dict(row), True

    def update_weight(self, weight_id: str, fields: dict[str, Any]) -> dict[str, Any] | None:
        allowed = {"sync_status", "google_point_name", "sync_error", "notes", "lbs", "grams"}
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            return None
        updates["updated_at"] = utc_now_iso()
        cols = ", ".join(f"{k} = ?" for k in updates)
        vals = list(updates.values()) + [weight_id]
        with self.write() as conn:
            conn.execute(f"UPDATE weights SET {cols} WHERE id = ?", vals)
            row = conn.execute("SELECT * FROM weights WHERE id = ?", (weight_id,)).fetchone()
            return dict(row) if row else None

    def list_weights(
        self,
        *,
        start_date: str | None = None,
        end_date: str | None = None,
        sync_status: str | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if start_date:
            clauses.append("date >= ?")
            params.append(start_date)
        if end_date:
            clauses.append("date <= ?")
            params.append(end_date)
        if sync_status:
            clauses.append("sync_status = ?")
            params.append(sync_status)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        lim = f"LIMIT {int(limit)}" if limit else ""
        with self.read() as conn:
            rows = conn.execute(
                f"SELECT * FROM weights {where} ORDER BY date ASC, time ASC {lim}",
                params,
            ).fetchall()
            return [dict(r) for r in rows]

    # --- Workouts ---

    def insert_workout(self, entry: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        idem = entry.get("idempotency_key")
        with self.write() as conn:
            if idem:
                existing = conn.execute(
                    "SELECT * FROM workouts WHERE idempotency_key = ?", (idem,)
                ).fetchone()
                if existing:
                    return dict(existing), False
            now = utc_now_iso()
            wid = entry.get("id") or new_id()
            conn.execute(
                """
                INSERT INTO workouts (
                    id, idempotency_key, date, workout, exercise,
                    set_label, weight, reps, notes, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    wid,
                    idem,
                    entry["date"],
                    entry["workout"],
                    entry["exercise"],
                    str(entry["set_label"]) if entry.get("set_label") is not None else (
                        str(entry["set"]) if entry.get("set") is not None else ""
                    ),
                    str(entry.get("weight") if entry.get("weight") is not None else ""),
                    str(entry.get("reps") if entry.get("reps") is not None else ""),
                    entry.get("notes") or "",
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM workouts WHERE id = ?", (wid,)).fetchone()
            return dict(row), True

    def list_workouts(
        self,
        *,
        day: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if day:
            clauses.append("date = ?")
            params.append(day)
        if start_date:
            clauses.append("date >= ?")
            params.append(start_date)
        if end_date:
            clauses.append("date <= ?")
            params.append(end_date)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        order = "ORDER BY date DESC, created_at ASC"
        lim = f"LIMIT {int(limit)}" if limit else ""
        with self.read() as conn:
            rows = conn.execute(
                f"SELECT * FROM workouts {where} {order} {lim}",
                params,
            ).fetchall()
            return [dict(r) for r in rows]

    def workout_dates(self) -> set[str]:
        with self.read() as conn:
            rows = conn.execute("SELECT DISTINCT date FROM workouts").fetchall()
            return {r["date"] for r in rows}

    # --- Daily Health ---

    def upsert_daily_health(self, day_payload: dict[str, Any]) -> None:
        day_str = day_payload["date"]
        sleep = day_payload.get("sleep") or {}
        azm = day_payload.get("active_zone_minutes") or {}
        rhr = day_payload.get("resting_heart_rate") or {}
        hrv = day_payload.get("daily_hrv") or {}
        eve = day_payload.get("evening_heart_rate") or {}
        weight = day_payload.get("weight") or {}
        bf = day_payload.get("body_fat") or {}
        now = utc_now_iso()
        with self.write() as conn:
            conn.execute(
                """
                INSERT INTO daily_health (
                    date, timezone, steps, azm_total, azm_fat_burn, azm_cardio, azm_peak,
                    total_calories_kcal, resting_hr, hrv_rmssd_ms, evening_hr_avg, evening_hr_max,
                    weight_lbs, body_fat_pct, sleep_start, sleep_end, minutes_asleep, minutes_awake,
                    payload_json, pulled_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(date) DO UPDATE SET
                    timezone = excluded.timezone,
                    steps = excluded.steps,
                    azm_total = excluded.azm_total,
                    azm_fat_burn = excluded.azm_fat_burn,
                    azm_cardio = excluded.azm_cardio,
                    azm_peak = excluded.azm_peak,
                    total_calories_kcal = excluded.total_calories_kcal,
                    resting_hr = excluded.resting_hr,
                    hrv_rmssd_ms = excluded.hrv_rmssd_ms,
                    evening_hr_avg = excluded.evening_hr_avg,
                    evening_hr_max = excluded.evening_hr_max,
                    weight_lbs = excluded.weight_lbs,
                    body_fat_pct = excluded.body_fat_pct,
                    sleep_start = excluded.sleep_start,
                    sleep_end = excluded.sleep_end,
                    minutes_asleep = excluded.minutes_asleep,
                    minutes_awake = excluded.minutes_awake,
                    payload_json = excluded.payload_json,
                    pulled_at = excluded.pulled_at
                """,
                (
                    day_str,
                    day_payload.get("timezone") or "America/New_York",
                    day_payload.get("steps"),
                    azm.get("total") if isinstance(azm, dict) else None,
                    azm.get("fat_burn") if isinstance(azm, dict) else None,
                    azm.get("cardio") if isinstance(azm, dict) else None,
                    azm.get("peak") if isinstance(azm, dict) else None,
                    day_payload.get("total_calories_kcal"),
                    rhr.get("bpm") if isinstance(rhr, dict) else None,
                    hrv.get("rmssd_ms") if isinstance(hrv, dict) else None,
                    eve.get("avg_bpm") if isinstance(eve, dict) else None,
                    eve.get("max_bpm") if isinstance(eve, dict) else None,
                    weight.get("lbs") if isinstance(weight, dict) else None,
                    bf.get("percentage") if isinstance(bf, dict) else None,
                    sleep.get("start") if isinstance(sleep, dict) else None,
                    sleep.get("end") if isinstance(sleep, dict) else None,
                    sleep.get("minutes_asleep") if isinstance(sleep, dict) else None,
                    sleep.get("minutes_awake") if isinstance(sleep, dict) else None,
                    json.dumps(day_payload),
                    now,
                ),
            )

    def get_daily_health(self, day_str: str) -> dict[str, Any] | None:
        with self.read() as conn:
            row = conn.execute(
                "SELECT payload_json FROM daily_health WHERE date = ?", (day_str,)
            ).fetchone()
            return json.loads(row["payload_json"]) if row else None

    def list_daily_health(
        self, start_date: str | None = None, end_date: str | None = None
    ) -> dict[str, dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if start_date:
            clauses.append("date >= ?")
            params.append(start_date)
        if end_date:
            clauses.append("date <= ?")
            params.append(end_date)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self.read() as conn:
            rows = conn.execute(
                f"SELECT date, payload_json FROM daily_health {where} ORDER BY date ASC",
                params,
            ).fetchall()
            return {r["date"]: json.loads(r["payload_json"]) for r in rows}

    # --- KV Store (goals, kitchen_picks) ---

    def get_kv(self, key: str) -> Any | None:
        with self.read() as conn:
            row = conn.execute(
                "SELECT value_json FROM kv_store WHERE key = ?", (key,)
            ).fetchone()
            return json.loads(row["value_json"]) if row else None

    def set_kv(self, key: str, value: Any) -> dict[str, Any]:
        now = utc_now_iso()
        with self.write() as conn:
            conn.execute(
                """
                INSERT INTO kv_store (key, value_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value_json = excluded.value_json,
                    updated_at = excluded.updated_at
                """,
                (key, json.dumps(value), now),
            )
        return {"key": key, "updated_at": now}

    # --- Journal ---

    def insert_journal(self, entry: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        idem = entry.get("idempotency_key")
        with self.write() as conn:
            if idem:
                existing = conn.execute(
                    "SELECT * FROM journal WHERE idempotency_key = ?", (idem,)
                ).fetchone()
                if existing:
                    return self._journal_row_to_dict(existing), False
            now = utc_now_iso()
            jid = entry.get("id") or new_id()
            grade_json = (
                json.dumps(entry["grade"]) if entry.get("grade") is not None else None
            )
            conn.execute(
                """
                INSERT INTO journal (
                    id, idempotency_key, date, kind, body, grade_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    jid,
                    idem,
                    entry["date"],
                    entry.get("kind") or "note",
                    entry["body"],
                    grade_json,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM journal WHERE id = ?", (jid,)).fetchone()
            return self._journal_row_to_dict(row), True

    @staticmethod
    def _journal_row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["grade"] = json.loads(d["grade_json"]) if d.get("grade_json") else None
        d.pop("grade_json", None)
        return d

    def list_journal(self, *, limit: int = 30) -> list[dict[str, Any]]:
        with self.read() as conn:
            rows = conn.execute(
                "SELECT * FROM journal ORDER BY date DESC, created_at DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
            return [self._journal_row_to_dict(r) for r in rows]

    # --- Daily Grades ---

    def upsert_daily_grade(self, day_str: str, report: dict[str, Any], grade_strip: str) -> None:
        now = utc_now_iso()
        serializable = dict(report)
        if hasattr(serializable.get("day"), "isoformat"):
            serializable["day"] = serializable["day"].isoformat()
        with self.write() as conn:
            conn.execute(
                """
                INSERT INTO daily_grades (
                    date, overall, sleep_letter, activity_letter, food_letter,
                    food_hint, grade_strip, report_json, computed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(date) DO UPDATE SET
                    overall = excluded.overall,
                    sleep_letter = excluded.sleep_letter,
                    activity_letter = excluded.activity_letter,
                    food_letter = excluded.food_letter,
                    food_hint = excluded.food_hint,
                    grade_strip = excluded.grade_strip,
                    report_json = excluded.report_json,
                    computed_at = excluded.computed_at
                """,
                (
                    day_str,
                    report.get("overall"),
                    report.get("sleep_letter"),
                    report.get("activity_letter"),
                    report.get("food_letter"),
                    report.get("food_hint"),
                    grade_strip,
                    json.dumps(serializable),
                    now,
                ),
            )

    def list_daily_grades(self, *, start_date: str | None = None, end_date: str | None = None) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if start_date:
            clauses.append("date >= ?")
            params.append(start_date)
        if end_date:
            clauses.append("date <= ?")
            params.append(end_date)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self.read() as conn:
            rows = conn.execute(
                f"SELECT * FROM daily_grades {where} ORDER BY date ASC",
                params,
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["report"] = json.loads(d.pop("report_json"))
                out.append(d)
            return out

    # --- Sync Runs ---

    def record_sync_run(
        self, run_type: str, status: str, details: dict[str, Any], target_date: str | None = None
    ) -> int:
        now = utc_now_iso()
        with self.write() as conn:
            cur = conn.execute(
                """
                INSERT INTO sync_runs (run_type, target_date, status, details_json, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (run_type, target_date, status, json.dumps(details), now),
            )
            return int(cur.lastrowid)

    # --- Online Backup ---

    def backup(self, backup_dir: Path, keep_days: int = 30) -> Path:
        """Create a consistent gzip-compressed online backup of the SQLite DB."""
        backup_dir = Path(backup_dir)
        backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        final_path = backup_dir / f"fitstack-{stamp}.db.gz"

        with tempfile.NamedTemporaryFile(dir=str(backup_dir), suffix=".db", delete=False) as tmp:
            tmp_path = Path(tmp.name)

        try:
            with self.read() as src:
                dst = sqlite3.connect(str(tmp_path))
                try:
                    src.backup(dst)
                finally:
                    dst.close()
            with tmp_path.open("rb") as f_in, gzip.open(final_path, "wb") as f_out:
                shutil.copyfileobj(f_in, f_out)
        finally:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass

        # Prune backups older than keep_days
        cutoff = datetime.now(timezone.utc) - timedelta(days=max(1, keep_days))
        for existing in sorted(backup_dir.glob("fitstack-*.db.gz")):
            try:
                mtime = datetime.fromtimestamp(existing.stat().st_mtime, tz=timezone.utc)
                if mtime < cutoff:
                    existing.unlink()
            except OSError:
                pass

        return final_path
