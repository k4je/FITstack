"""Core business logic for FITstack (contract §9 + workouts, Kitchen Picks, EOD, Dashboard)."""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from fitstack.config import Settings
from fitstack.db import Database
from fitstack.google_health import (
    GoogleHealthClient,
    GoogleHealthError,
    infer_meal_type,
    lbs_to_grams,
)
from fitstack.grading import (
    DEFAULT_GOALS,
    format_grade_strip,
    grade_day,
    merge_goals,
)
from fitstack.webhooks import post_webhook

REPO_ROOT = Path(__file__).resolve().parent.parent


class ValidationError(ValueError):
    """Raised when caller input violates the FITstack contract."""


class ConflictError(Exception):
    """Raised when mutating an irreversible synced record without force/recreate."""


class NotFoundError(Exception):
    """Raised when a requested entity does not exist."""


def _validate_date(value: str | None, fallback: date) -> str:
    if not value:
        return fallback.isoformat()
    try:
        return date.fromisoformat(value.strip()).isoformat()
    except ValueError as e:
        raise ValidationError(f"Invalid date {value!r}; expected YYYY-MM-DD") from e


def _validate_time(value: str | None, default: str = "12:00") -> str:
    raw = (value or "").strip() or default
    for fmt in ("%H:%M", "%H:%M:%S"):
        try:
            t = datetime.strptime(raw, fmt).time()
            return t.strftime("%H:%M")
        except ValueError:
            continue
    raise ValidationError(f"Invalid time {raw!r}; expected HH:MM or HH:MM:SS")


_GLUTEN_TERMS = re.compile(
    r"\b("
    r"panko|wheat|barley|rye|seitan|farro|couscous|orzo|bulgur|spelt|"
    r"breadcrumbs?|croutons?|soy\s+sauce|flour|pasta|noodles?|tortillas?|"
    r"bread|bagels?|pita|pretzels?|crackers?"
    r")\b",
    re.I,
)
_GF_SAFE_PHRASES = re.compile(
    r"(?i)(gluten[-\s]?free|\bgf\b|tamari|coconut\s+aminos|"
    r"(?:almond|coconut|rice|oat|chickpea|tapioca|cassava)\s+flour|"
    r"corn\s+tortillas?|rice\s+noodles?|"
    r"(?:chickpea|lentil|bean|brown\s+rice|rice)\s+pasta|"
    r"buckwheat|no\s+bread|skip\s+the\s+bread|without\s+bread)"
)


def _find_gluten_violations(picks_doc: dict[str, Any]) -> list[str]:
    """Scan Kitchen Picks recommendations (not food_quality ding lists) for unqualified gluten items."""
    entries: list[tuple[str, str]] = []
    for idx, act in enumerate(picks_doc.get("actions") or []):
        if isinstance(act, dict):
            entries.append((f"actions[{idx}].do", str(act.get("do") or "")))
            entries.append((f"actions[{idx}].why", str(act.get("why") or "")))
    keep = picks_doc.get("keep_stocked") or {}
    if isinstance(keep, dict):
        for aisle, items in keep.items():
            for idx, text in enumerate(items or []):
                entries.append((f"keep_stocked.{aisle}[{idx}]", str(text)))
    for section in ("snacks", "swaps"):
        raw = picks_doc.get(section)
        items = raw.get("items") if isinstance(raw, dict) else raw
        for idx, text in enumerate(items or []):
            entries.append((f"{section}[{idx}]", str(text)))
    dinners_raw = picks_doc.get("dinner_ideas")
    dinners = dinners_raw.get("items") if isinstance(dinners_raw, dict) else dinners_raw
    for idx, item in enumerate(dinners or []):
        if isinstance(item, dict):
            combo = f"{item.get('name') or ''} — {item.get('notes') or ''}"
            entries.append((f"dinner_ideas[{idx}]", combo))
        else:
            entries.append((f"dinner_ideas[{idx}]", str(item)))

    violations: list[str] = []
    for loc, text in entries:
        if not text:
            continue
        if _GF_SAFE_PHRASES.search(text):
            continue
        matches = sorted({m.group(1).lower() for m in _GLUTEN_TERMS.finditer(text)})
        if matches:
            violations.append(f"{loc} contains unqualified {', '.join(matches)}")
    return violations


def _normalize_dedup_key(name: str, time_hhmm: str, calories: float) -> tuple[str, str, int]:
    norm = re.sub(r"\s+", " ", (name or "").strip().lower())
    return (norm, (time_hhmm or "")[:5], int(round(float(calories or 0))))


class FitStackService:
    """Single source of truth for REST API, MCP server, scheduler, CLI, and Web UI."""

    def __init__(
        self,
        db: Database,
        settings: Settings,
        google_client: GoogleHealthClient | None = None,
    ):
        self.db = db
        self.settings = settings
        self.google = google_client or GoogleHealthClient(
            tokens_path=settings.tokens_path,
            client_id=settings.resolve_client_id(),
            client_secret=settings.google_client_secret,
            tz_name=settings.timezone_name,
        )
        self._seed_defaults()

    def today_local(self) -> date:
        return datetime.now(self.settings.tz).date()

    def _seed_defaults(self) -> None:
        if self.db.get_kv("goals") is None:
            goals_file = REPO_ROOT / "config" / "goals.example.json"
            data = (
                json.loads(goals_file.read_text(encoding="utf-8"))
                if goals_file.exists()
                else dict(DEFAULT_GOALS)
            )
            self.db.set_kv("goals", data)
        if self.db.get_kv("kitchen_picks") is None:
            picks_file = REPO_ROOT / "config" / "suggestions.example.json"
            if picks_file.exists():
                data = json.loads(picks_file.read_text(encoding="utf-8"))
            else:
                data = {
                    "title": "Kitchen Picks",
                    "practice_dates": [],
                    "actions": [
                        {"do": "Hit protein target with lean whole foods.", "why": "Daily target 140 g."},
                        {"do": "Add a high-fiber side at lunch and dinner.", "why": "Daily target 30 g."},
                        {"do": "Finish dinner at least 2 hours before bed.", "why": "Supports sleep recovery."},
                    ],
                    "keep_stocked": {"protein": [], "produce": [], "pantry": []},
                    "snacks": {"items": []},
                    "dinner_ideas": {"items": []},
                    "swaps": {"items": []},
                }
            self.db.set_kv("kitchen_picks", data)

    # --- Meals (§9) ---

    def log_meal(self, payload: dict[str, Any]) -> dict[str, Any]:
        name = str(payload.get("name") or "").strip()
        if not name:
            raise ValidationError("Meal 'name' is required.")
        day_str = _validate_date(payload.get("date"), self.today_local())
        time_str = _validate_time(
            payload.get("time"),
            default=datetime.now(self.settings.tz).strftime("%H:%M"),
        )
        for req_num in ("calories", "protein_g", "fat_g", "carbs_g"):
            if payload.get(req_num) is None:
                raise ValidationError(f"Field '{req_num}' is required.")

        # Respect explicit skip_google_health flag (default False — log everything including creatine).
        skip_gh = bool(payload.get("skip_google_health", False))
        already_synced = bool(payload.get("already_synced", False))
        sync_status = "synced" if already_synced else ("skipped" if skip_gh else "pending")

        local_dt = datetime.combine(
            date.fromisoformat(day_str),
            datetime.strptime(time_str, "%H:%M").time(),
            tzinfo=self.settings.tz,
        )
        meal_type = payload.get("meal_type") or infer_meal_type(local_dt)

        meal, created = self.db.insert_meal(
            {
                "id": payload.get("id"),
                "idempotency_key": payload.get("idempotency_key"),
                "date": day_str,
                "time": time_str,
                "name": name,
                "calories": float(payload["calories"]),
                "protein_g": float(payload["protein_g"]),
                "fat_g": float(payload["fat_g"]),
                "carbs_g": float(payload["carbs_g"]),
                "fiber_g": float(payload.get("fiber_g") or 0.0),
                "sugar_g": float(payload["sugar_g"]) if payload.get("sugar_g") is not None else None,
                "meal_type": str(meal_type).upper(),
                "notes": str(payload.get("notes") or "").strip(),
                "skip_google_health": skip_gh,
                "sync_status": sync_status,
            }
        )
        totals = self.get_daily_totals(day_str)
        return {"meal": meal, "created": created, "daily_totals": totals}

    def correct_meal(self, meal_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        existing = self.db.get_meal(meal_id)
        if not existing:
            raise NotFoundError(f"Meal {meal_id!r} not found.")

        sync_recreate = bool(patch.pop("sync_recreate", False))
        if existing["sync_status"] == "synced":
            if not sync_recreate:
                raise ConflictError(
                    "Meal is already synced to Google Health (anonymous logs cannot be PATCHed). "
                    "Pass sync_recreate=true to batchDelete and recreate it in Google Health, "
                    "or log a compensating adjustment."
                )
            # Delete old Google Health point if we have its resource name, then re-queue/re-sync.
            if existing.get("google_point_name") and self.google.is_configured():
                self.google.batch_delete_nutrition([existing["google_point_name"]])

        updates: dict[str, Any] = {}
        if "date" in patch and patch["date"] is not None:
            updates["date"] = _validate_date(str(patch["date"]), self.today_local())
        if "time" in patch and patch["time"] is not None:
            updates["time"] = _validate_time(str(patch["time"]))
        for str_k in ("name", "notes", "meal_type"):
            if str_k in patch and patch[str_k] is not None:
                updates[str_k] = str(patch[str_k]).strip()
        for num_k in ("calories", "protein_g", "fat_g", "carbs_g", "fiber_g"):
            if num_k in patch and patch[num_k] is not None:
                updates[num_k] = float(patch[num_k])
        if "sugar_g" in patch:
            updates["sugar_g"] = float(patch["sugar_g"]) if patch["sugar_g"] is not None else None
        if "skip_google_health" in patch and patch["skip_google_health"] is not None:
            updates["skip_google_health"] = bool(patch["skip_google_health"])
            if existing["sync_status"] in ("pending", "skipped"):
                updates["sync_status"] = "skipped" if updates["skip_google_health"] else "pending"

        if existing["sync_status"] == "synced" and sync_recreate:
            updates["sync_status"] = "pending"
            updates["google_point_name"] = None
            updates["sync_error"] = None

        updated = self.db.update_meal(meal_id, updates)
        assert updated is not None

        if existing["sync_status"] == "synced" and sync_recreate and not updated["skip_google_health"]:
            if self.google.is_configured():
                self._push_single_meal(updated)
                updated = self.db.get_meal(meal_id) or updated

        return {
            "meal": updated,
            "daily_totals": self.get_daily_totals(updated["date"]),
        }

    def delete_meal(self, meal_id: str, *, delete_from_google: bool = False) -> dict[str, Any]:
        existing = self.db.get_meal(meal_id)
        if not existing:
            raise NotFoundError(f"Meal {meal_id!r} not found.")
        if existing["sync_status"] == "synced":
            if not delete_from_google:
                raise ConflictError(
                    "Meal is already synced to Google Health. Pass delete_from_google=true "
                    "to remove it via Google Health :batchDelete."
                )
            if existing.get("google_point_name") and self.google.is_configured():
                self.google.batch_delete_nutrition([existing["google_point_name"]])

        self.db.delete_meal(meal_id)
        return {
            "deleted": True,
            "meal_id": meal_id,
            "date": existing["date"],
            "daily_totals": self.get_daily_totals(existing["date"]),
        }

    def get_daily_totals(self, day_str: str | None = None) -> dict[str, Any]:
        d = _validate_date(day_str, self.today_local())
        items = self.db.list_meals(day=d)
        calories = round(sum(float(m["calories"]) for m in items), 1)
        protein = round(sum(float(m["protein_g"]) for m in items), 1)
        fat = round(sum(float(m["fat_g"]) for m in items), 1)
        carbs = round(sum(float(m["carbs_g"]) for m in items), 1)
        fiber = round(sum(float(m["fiber_g"]) for m in items), 1)
        net_carbs = round(max(0.0, carbs - fiber), 1)
        sugars = [float(m["sugar_g"]) for m in items if m.get("sugar_g") is not None]
        sugar = round(sum(sugars), 1) if sugars else None
        return {
            "date": d,
            "item_count": len(items),
            "calories": calories,
            "protein_g": protein,
            "fat_g": fat,
            "carbs_g": carbs,
            "fiber_g": fiber,
            "net_carbs_g": net_carbs,
            "sugar_g": sugar,
            "items": items,
        }

    def get_eod_summary(self, day_str: str | None = None) -> dict[str, Any]:
        """Return today's running totals, progress vs targets, and missing-item nudges."""
        d = _validate_date(day_str, self.today_local())
        totals = self.get_daily_totals(d)
        goals = self.get_goals()
        names_blob = " | ".join(
            f"{m['name']} {m['notes']}".lower() for m in totals["items"]
        )
        missing: list[str] = []
        if "creatine" not in names_blob:
            missing.append("Creatine (5 g)")
        if "coffee" not in names_blob:
            missing.append("Morning black coffee pot (~10 kcal)")
        has_dinner = any(
            (m.get("meal_type") == "DINNER") or (str(m.get("time") or "") >= "17:00")
            for m in totals["items"]
        )
        if not has_dinner:
            missing.append("Dinner (nothing logged at/after 5:00 PM)")

        protein_target = float(goals.get("protein_target_g", 140))
        fiber_target = float(goals.get("fiber_target_g", 30))
        return {
            "date": d,
            "totals": totals,
            "targets": {
                "protein_g": protein_target,
                "protein_remaining_g": round(max(0.0, protein_target - totals["protein_g"]), 1),
                "fiber_g": fiber_target,
                "fiber_remaining_g": round(max(0.0, fiber_target - totals["fiber_g"]), 1),
                "calorie_low_kcal": goals.get("calorie_low_kcal", 1500),
                "calorie_high_kcal": goals.get("calorie_high_kcal", 2600),
            },
            "possible_missing_items": missing,
        }

    # --- Weights (§9) ---

    def log_weight(self, payload: dict[str, Any]) -> dict[str, Any]:
        if payload.get("lbs") is None:
            raise ValidationError("Field 'lbs' is required.")
        lbs = float(payload["lbs"])
        if lbs <= 0 or lbs > 1000:
            raise ValidationError("Weight 'lbs' must be between 0 and 1000.")
        day_str = _validate_date(payload.get("date"), self.today_local())
        time_str = _validate_time(payload.get("time"), default="09:00")
        grams = round(lbs_to_grams(lbs), 2)

        already_synced = bool(payload.get("already_synced", False))
        skip_gh = bool(payload.get("skip_google_health", False))
        initial_status = "synced" if already_synced else ("skipped" if skip_gh else "pending")
        weight, created = self.db.insert_weight(
            {
                "id": payload.get("id"),
                "idempotency_key": payload.get("idempotency_key"),
                "date": day_str,
                "time": time_str,
                "lbs": lbs,
                "grams": grams,
                "notes": str(payload.get("notes") or "").strip(),
                "sync_status": initial_status,
            }
        )

        sync_now = payload.get("sync_google", not (already_synced or skip_gh))
        if sync_now and weight["sync_status"] == "pending" and self.google.is_configured():
            local_dt = datetime.combine(
                date.fromisoformat(day_str),
                datetime.strptime(time_str, "%H:%M").time(),
                tzinfo=self.settings.tz,
            )
            try:
                res = self.google.log_weight(lbs=lbs, local_dt=local_dt)
                weight = self.db.update_weight(
                    weight["id"],
                    {
                        "sync_status": "synced",
                        "google_point_name": res.get("resource_name"),
                        "sync_error": None,
                    },
                ) or weight
            except GoogleHealthError as e:
                weight = self.db.update_weight(
                    weight["id"], {"sync_status": "error", "sync_error": str(e)}
                ) or weight

        return {"weight": weight, "created": created}

    # --- Workouts (Extension) ---

    def log_workout(self, payload: dict[str, Any]) -> dict[str, Any]:
        day_str = _validate_date(payload.get("date"), self.today_local())
        workout_name = str(payload.get("workout") or "").strip()
        if not workout_name:
            raise ValidationError("Field 'workout' is required (e.g. 'Upper A').")

        # Support either a single set entry OR a batch `sets: [...]` list
        sets_input = payload.get("sets")
        if isinstance(sets_input, list) and sets_input:
            entries = []
            base_idem = payload.get("idempotency_key")
            for idx, item in enumerate(sets_input):
                ex = str(item.get("exercise") or "").strip()
                if not ex:
                    raise ValidationError(f"sets[{idx}].exercise is required.")
                item_idem = item.get("idempotency_key") or (
                    f"{base_idem}:{idx}" if base_idem else None
                )
                raw_set = item.get("set") if "set" in item else item.get("set_label")
                row, _ = self.db.insert_workout(
                    {
                        "idempotency_key": item_idem,
                        "date": day_str,
                        "workout": workout_name,
                        "exercise": ex,
                        "set_label": "" if raw_set is None else str(raw_set),
                        "weight": item.get("weight", ""),
                        "reps": item.get("reps", ""),
                        "notes": item.get("notes", ""),
                    }
                )
                entries.append(row)
            return {"date": day_str, "workout": workout_name, "entries": entries}

        exercise = str(payload.get("exercise") or "").strip()
        if not exercise:
            raise ValidationError("Field 'exercise' (or 'sets' array) is required.")
        raw_set = payload.get("set") if "set" in payload else payload.get("set_label")
        row, created = self.db.insert_workout(
            {
                "id": payload.get("id"),
                "idempotency_key": payload.get("idempotency_key"),
                "date": day_str,
                "workout": workout_name,
                "exercise": exercise,
                "set_label": "" if raw_set is None else str(raw_set),
                "weight": payload.get("weight", ""),
                "reps": payload.get("reps", ""),
                "notes": payload.get("notes", ""),
            }
        )
        return {"entry": row, "created": created}

    def get_workouts(
        self,
        *,
        day: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        return self.db.list_workouts(
            day=day, start_date=start_date, end_date=end_date, limit=limit
        )

    # --- Goals, Kitchen Picks, Journal ---

    def get_goals(self) -> dict[str, Any]:
        return merge_goals(self.db.get_kv("goals"))

    def set_goals(self, goals_doc: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(goals_doc, dict):
            raise ValidationError("Goals payload must be a JSON object.")
        merged = merge_goals(goals_doc)
        self.db.set_kv("goals", merged)
        return merged

    def get_kitchen_picks(self) -> dict[str, Any]:
        return self.db.get_kv("kitchen_picks") or {}

    def update_kitchen_picks(self, picks_doc: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(picks_doc, dict):
            raise ValidationError("Kitchen Picks payload must be a JSON object.")
        actions = picks_doc.get("actions")
        if not isinstance(actions, list) or not (3 <= len(actions) <= 8):
            raise ValidationError("Kitchen Picks 'actions' must contain 3 to 8 items.")
        for i, item in enumerate(actions):
            if not isinstance(item, dict) or not str(item.get("do") or "").strip():
                raise ValidationError(f"actions[{i}] requires a non-empty 'do' string.")
        if self.get_goals().get("gluten_free", True):
            violations = _find_gluten_violations(picks_doc)
            if violations:
                raise ValidationError(
                    "Gluten-free guardrail blocked Kitchen Picks update. "
                    "Qualify as gluten-free (e.g. 'GF panko') or swap out: "
                    + "; ".join(violations)
                )
        self.db.set_kv("kitchen_picks", picks_doc)
        return picks_doc

    def write_journal(self, payload: dict[str, Any]) -> dict[str, Any]:
        body = str(payload.get("body") or "").strip()
        if not body:
            raise ValidationError("Journal 'body' is required.")
        day_str = _validate_date(payload.get("date"), self.today_local())
        kind = str(payload.get("kind") or "note").strip().lower()
        if kind not in ("coaching", "check-in", "eod", "note"):
            raise ValidationError("Journal 'kind' must be coaching, check-in, eod, or note.")
        entry, created = self.db.insert_journal(
            {
                "id": payload.get("id"),
                "idempotency_key": payload.get("idempotency_key"),
                "date": day_str,
                "kind": kind,
                "body": body,
                "grade": payload.get("grade"),
            }
        )
        return {"entry": entry, "created": created}

    def list_journal(self, limit: int = 30) -> list[dict[str, Any]]:
        return self.db.list_journal(limit=limit)

    def _next_scheduled_sync_iso(self, now_local: datetime | None = None) -> str | None:
        if not self.settings.scheduler_enabled:
            return None
        now = now_local or datetime.now(self.settings.tz)
        try:
            sched_time = datetime.strptime(self.settings.morning_check_time, "%H:%M").time()
        except ValueError:
            return None
        today_run = datetime.combine(now.date(), sched_time, tzinfo=self.settings.tz)
        if today_run <= now:
            next_run = datetime.combine(
                now.date() + timedelta(days=1), sched_time, tzinfo=self.settings.tz
            )
        else:
            next_run = today_run
        return next_run.isoformat()

    def list_pending_sync(self) -> dict[str, Any]:
        sched_label = f"{self.settings.morning_check_time} {self.settings.timezone_name}"
        next_sync = self._next_scheduled_sync_iso()
        if self.settings.scheduler_enabled:
            note = (
                f"Meals stay pending during the day so edits/deletes remain free, and yesterday's "
                f"meals batch-sync to Google Health during the daily check at {sched_label}"
                + (f" (next run: {next_sync}). " if next_sync else ". ")
                + "Pending items for yesterday before that time, or for today, are normal and waiting for the scheduled run."
            )
        else:
            note = (
                "Automatic daily scheduler is disabled; call run_daily_check to push pending "
                "meals to Google Health."
            )
        return {
            "meals": self.db.list_meals(sync_status="pending"),
            "weights": self.db.list_weights(sync_status="pending"),
            "scheduler_enabled": self.settings.scheduler_enabled,
            "scheduled_sync_time": sched_label,
            "next_scheduled_sync": next_sync,
            "note": note,
        }

    # --- Unified Day View (hides Google's wake-date sleep quirk!) ---

    def get_day(self, day_str: str | None = None) -> dict[str, Any]:
        d_str = _validate_date(day_str, self.today_local() - timedelta(days=1))
        d = date.fromisoformat(d_str)
        nxt_str = (d + timedelta(days=1)).isoformat()

        day_health = self.db.get_daily_health(d_str) or {}
        next_health = self.db.get_daily_health(nxt_str) or {}
        night_sleep = next_health.get("sleep")

        meals_totals = self.get_daily_totals(d_str)
        workouts = self.db.list_workouts(day=d_str)
        weights = self.db.list_weights(start_date=d_str, end_date=d_str)
        grade_report = self.compute_grade_for_day(d)

        return {
            "date": d_str,
            "timezone": self.settings.timezone_name,
            "sleep": night_sleep,  # Night starting on `day` (hidden wake-date quirk)
            "steps": day_health.get("steps"),
            "active_zone_minutes": day_health.get("active_zone_minutes"),
            "total_calories_kcal": day_health.get("total_calories_kcal"),
            "resting_heart_rate": day_health.get("resting_heart_rate"),
            "daily_hrv": day_health.get("daily_hrv"),
            "evening_heart_rate": day_health.get("evening_heart_rate"),
            "exercises": day_health.get("exercises") or [],
            "weight": day_health.get("weight") or (weights[-1] if weights else None),
            "body_fat": day_health.get("body_fat"),
            "meals": meals_totals,
            "workouts": workouts,
            "grade": grade_report,
            "grade_strip": format_grade_strip(grade_report, label=d_str),
        }

    def compute_grade_for_day(self, day: date) -> dict[str, Any]:
        # Load 22-day health window so Fri/Sat movie nights can compute median weekday wake
        start_win = (day - timedelta(days=21)).isoformat()
        end_win = (day + timedelta(days=1)).isoformat()
        health_map = self.db.list_daily_health(start_date=start_win, end_date=end_win)
        meals = self.db.list_meals(day=day.isoformat())
        picks = self.get_kitchen_picks()
        practice_dates = set(str(x) for x in (picks.get("practice_dates") or []))
        return grade_day(
            day,
            meals=meals,
            health_by_date=health_map,
            workout_dates=self.db.workout_dates(),
            practice_dates=practice_dates,
            goals=self.get_goals(),
            suggestions_food_quality=picks.get("food_quality"),
            tz=self.settings.tz,
        )

    # --- Google Health Sync & Daily Check ---

    def _push_single_meal(self, meal: dict[str, Any]) -> dict[str, Any]:
        local_dt = datetime.combine(
            date.fromisoformat(meal["date"]),
            datetime.strptime(meal["time"][:5], "%H:%M").time(),
            tzinfo=self.settings.tz,
        )
        res = self.google.log_meal(
            name=meal["name"],
            local_dt=local_dt,
            calories=float(meal["calories"]),
            protein_g=float(meal["protein_g"]),
            fat_g=float(meal["fat_g"]),
            carbs_g=float(meal["carbs_g"]),
            fiber_g=float(meal.get("fiber_g") or 0.0),
            sugar_g=meal.get("sugar_g"),
            meal_type=meal.get("meal_type"),
        )
        self.db.update_meal(
            meal["id"],
            {
                "sync_status": "synced",
                "google_point_name": res.get("resource_name"),
                "sync_error": None,
            },
        )
        return res

    def sync_meals_for_date(self, target_day: date) -> dict[str, Any]:
        day_str = target_day.isoformat()
        pending = [
            m
            for m in self.db.list_meals(day=day_str)
            if m["sync_status"] in ("pending", "error") and not m["skip_google_health"]
        ]
        summary: dict[str, Any] = {
            "date": day_str,
            "attempted": len(pending),
            "synced": 0,
            "deduped": 0,
            "errors": [],
        }
        if not pending:
            return summary
        if not self.google.is_configured():
            summary["errors"].append("Google Health OAuth is not configured on pi-server.")
            return summary

        # Duplicate check via plain list() (returns resource names!)
        existing_by_sig: dict[tuple[str, str, int], str] = {}
        try:
            remote_logs = self.google.list_nutrition_logs(target_day, target_day)
            for r in remote_logs:
                start = r.get("start") or ""
                hhmm = start[11:16] if len(start) >= 16 else ""
                sig = _normalize_dedup_key(
                    str(r.get("food_display_name") or ""), hhmm, float(r.get("calories") or 0)
                )
                existing_by_sig[sig] = str(r.get("resource_name") or "")
        except GoogleHealthError as e:
            summary["errors"].append(f"Duplicate-check list failed: {e}")

        for meal in pending:
            sig = _normalize_dedup_key(meal["name"], meal["time"], meal["calories"])
            if sig in existing_by_sig:
                self.db.update_meal(
                    meal["id"],
                    {
                        "sync_status": "synced",
                        "google_point_name": existing_by_sig[sig] or None,
                        "sync_error": None,
                    },
                )
                summary["deduped"] += 1
                continue
            try:
                self._push_single_meal(meal)
                summary["synced"] += 1
            except GoogleHealthError as e:
                self.db.update_meal(
                    meal["id"], {"sync_status": "error", "sync_error": str(e)}
                )
                summary["errors"].append(f"{meal['name']}: {e}")

        return summary

    def pull_google_health(self, start: date, end_inclusive: date) -> dict[str, Any]:
        if not self.google.is_configured():
            return {"pulled": 0, "errors": {"oauth": "Google Health OAuth not configured"}}
        days, errors = self.google.pull_days(start, end_inclusive)
        for day_payload in days:
            self.db.upsert_daily_health(day_payload)
        self.db.record_sync_run(
            "pull",
            "partial" if errors else "ok",
            {"start": start.isoformat(), "end": end_inclusive.isoformat(), "errors": errors},
            target_date=end_inclusive.isoformat(),
        )
        return {"pulled": len(days), "errors": errors}

    def run_daily_check(
        self,
        *,
        target_date: str | None = None,
        sync_google: bool = True,
        pull_google: bool = True,
        notify_webhook: bool = False,
    ) -> dict[str, Any]:
        """Finalize yesterday, push pending meals, pull watch data through today, grade, and optionally notify Grok."""
        default_day = self.today_local() - timedelta(days=1)
        d_str = _validate_date(target_date, default_day)
        target_day = date.fromisoformat(d_str)

        sync_result = (
            self.sync_meals_for_date(target_day)
            if sync_google
            else {"skipped": True, "errors": []}
        )
        # Pull yesterday AND today so last night's sleep (wake date = today) is included!
        pull_result = (
            self.pull_google_health(target_day, target_day + timedelta(days=1))
            if pull_google
            else {"skipped": True, "errors": {}}
        )

        report = self.compute_grade_for_day(target_day)
        strip = format_grade_strip(report, label="Yesterday")
        self.db.upsert_daily_grade(d_str, report, strip)

        day_snapshot = self.get_day(d_str)
        has_errors = bool(sync_result.get("errors")) or bool(pull_result.get("errors"))
        result: dict[str, Any] = {
            "date": d_str,
            "grade_strip": strip,
            "grade": report,
            "meal_sync": sync_result,
            "health_pull": pull_result,
            "totals": day_snapshot["meals"],
            "sleep": day_snapshot["sleep"],
            "steps": day_snapshot["steps"],
            "active_zone_minutes": day_snapshot["active_zone_minutes"],
            "resting_heart_rate": day_snapshot["resting_heart_rate"],
            "daily_hrv": day_snapshot["daily_hrv"],
        }

        if notify_webhook and self.settings.morning_webhook_url:
            result["webhook"] = post_webhook(
                self.settings.morning_webhook_url,
                {
                    "event": "morning_daily_check",
                    "date": d_str,
                    "grade_strip": strip,
                    "grade": report,
                    "totals": {
                        k: v for k, v in day_snapshot["meals"].items() if k != "items"
                    },
                    "sleep": day_snapshot["sleep"],
                    "steps": day_snapshot["steps"],
                    "resting_heart_rate": day_snapshot["resting_heart_rate"],
                    "daily_hrv": day_snapshot["daily_hrv"],
                    "sync_errors": sync_result.get("errors") or [],
                },
                secret=self.settings.morning_webhook_secret,
            )

        self.db.record_sync_run(
            "daily_check",
            "partial" if has_errors else "ok",
            {"grade_strip": strip, "meal_sync": sync_result, "pull_errors": pull_result.get("errors")},
            target_date=d_str,
        )
        return result

    def run_eod_wrapup(
        self, *, target_date: str | None = None, notify_webhook: bool = False
    ) -> dict[str, Any]:
        d_str = _validate_date(target_date, self.today_local())
        summary = self.get_eod_summary(d_str)
        if notify_webhook and self.settings.eod_webhook_url:
            summary["webhook"] = post_webhook(
                self.settings.eod_webhook_url,
                {"event": "eod_wrapup", **summary},
                secret=self.settings.eod_webhook_secret,
            )
        self.db.record_sync_run("eod_wrapup", "ok", {"date": d_str}, target_date=d_str)
        return summary

    # --- Dashboard Aggregation ---

    def get_dashboard_data(self, days: int = 30) -> dict[str, Any]:
        today = self.today_local()
        start = today - timedelta(days=max(1, days) - 1)
        start_str = start.isoformat()
        today_str = today.isoformat()
        tomorrow_str = (today + timedelta(days=1)).isoformat()

        health_map = self.db.list_daily_health(start_date=start_str, end_date=tomorrow_str)
        all_meals = self.db.list_meals(start_date=start_str, end_date=today_str)
        meals_by_day: dict[str, list[dict[str, Any]]] = {}
        for m in all_meals:
            meals_by_day.setdefault(m["date"], []).append(m)

        weights_local = self.db.list_weights(start_date=(today - timedelta(days=180)).isoformat())
        workouts = self.db.list_workouts(limit=60)
        goals = self.get_goals()
        picks = self.get_kitchen_picks()
        practice_dates = set(str(x) for x in (picks.get("practice_dates") or []))
        workout_dates = self.db.workout_dates()

        series: list[dict[str, Any]] = []
        cur = start
        while cur <= today:
            d_str = cur.isoformat()
            nxt_str = (cur + timedelta(days=1)).isoformat()
            h = health_map.get(d_str) or {}
            nh = health_map.get(nxt_str) or {}
            day_meals = meals_by_day.get(d_str) or []
            sleep = nh.get("sleep") or {}
            rhr = h.get("resting_heart_rate") or {}
            hrv = h.get("daily_hrv") or {}
            azm = h.get("active_zone_minutes") or {}

            cals = round(sum(float(m["calories"]) for m in day_meals), 1) if day_meals else None
            prot = round(sum(float(m["protein_g"]) for m in day_meals), 1) if day_meals else None
            fib = round(sum(float(m["fiber_g"]) for m in day_meals), 1) if day_meals else None
            carbs = round(sum(float(m["carbs_g"]) for m in day_meals), 1) if day_meals else None
            net_c = round(max(0.0, (carbs or 0.0) - (fib or 0.0)), 1) if day_meals else None

            grade_rep = grade_day(
                cur,
                meals=day_meals,
                health_by_date=health_map,
                workout_dates=workout_dates,
                practice_dates=practice_dates,
                goals=goals,
                suggestions_food_quality=picks.get("food_quality"),
                tz=self.settings.tz,
            )

            creatine_logged = any(
                "creatine" in f"{m['name']} {m['notes']}".lower() for m in day_meals
            )
            series.append(
                {
                    "date": d_str,
                    "steps": h.get("steps"),
                    "azm": azm.get("total") if isinstance(azm, dict) else azm,
                    "calories_burned": h.get("total_calories_kcal"),
                    "resting_hr": rhr.get("bpm") if isinstance(rhr, dict) else None,
                    "hrv_ms": hrv.get("rmssd_ms") if isinstance(hrv, dict) else None,
                    "sleep_min": sleep.get("minutes_asleep"),
                    "sleep_awake_min": sleep.get("minutes_awake"),
                    "sleep_start": sleep.get("start"),
                    "calories_in": cals,
                    "protein_g": prot,
                    "fiber_g": fib,
                    "net_carbs_g": net_c,
                    "creatine_logged": creatine_logged,
                    "overall_grade": grade_rep.get("overall"),
                    "sleep_grade": grade_rep.get("sleep_letter"),
                    "activity_grade": grade_rep.get("activity_letter"),
                    "food_grade": grade_rep.get("food_letter"),
                    "food_hint": grade_rep.get("food_hint"),
                    "training": grade_rep.get("training"),
                }
            )
            cur += timedelta(days=1)

        # Combine local weights + Google Health weights for the weight trend chart
        weight_points_map: dict[str, float] = {}
        for d_str, h in health_map.items():
            w = h.get("weight") or {}
            if w.get("lbs") is not None:
                weight_points_map[d_str] = float(w["lbs"])
        for w in weights_local:
            weight_points_map[w["date"]] = float(w["lbs"])
        weight_series = [
            {"date": d, "lbs": weight_points_map[d]} for d in sorted(weight_points_map)
        ]

        yesterday = today - timedelta(days=1)
        yesterday_str = yesterday.isoformat()
        yesterday_grade = self.compute_grade_for_day(yesterday)

        return {
            "today": today_str,
            "yesterday": yesterday_str,
            "today_totals": self.get_daily_totals(today_str),
            "yesterday_totals": self.get_daily_totals(yesterday_str),
            "yesterday_grade": yesterday_grade,
            "yesterday_grade_strip": format_grade_strip(yesterday_grade, label="Yesterday"),
            "sync_schedule": {
                "scheduler_enabled": self.settings.scheduler_enabled,
                "morning_check_time": self.settings.morning_check_time,
                "timezone": self.settings.timezone_name,
                "scheduled_sync_time": f"{self.settings.morning_check_time} {self.settings.timezone_name}",
                "next_scheduled_sync": self._next_scheduled_sync_iso(),
            },
            "goals": goals,
            "series": series,
            "weights": weight_series,
            "recent_workouts": workouts[:30],
        }
