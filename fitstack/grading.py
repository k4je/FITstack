"""Authoritative Sleep / Activity / Food / Overall grading engine for FITstack.

Ported from kitchen/build.py and driven by configurable goals while preserving
the exact rubric, breakpoints, weeknight/weekend sleep rules, and food drag hints.
"""

from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

DEFAULT_GOALS: dict[str, Any] = {
    "sleep_target_min": 420,
    "weeknight_bed_cutoff": "22:00",
    "weeknight_late_bed": "23:00",
    "weekend_wake_grace_min": 60,
    "movie_night_weekdays": [4, 5],  # Friday, Saturday
    "baseline_steps": 6174,
    "baseline_azm": 36,
    "protein_target_g": 140,
    "fiber_target_g": 30,
    "calorie_low_kcal": 1500,
    "calorie_high_kcal": 2600,
    "food_quality": {
        "exempt_keywords": ["hash brown", "diet coke"],
        "ding_item_keywords": [
            "fruit snack",
            "candy",
            "muffin",
            "cookie",
            "pastry",
            "cake",
            "ice cream",
            "fried",
        ],
        "ding_ingredients": {
            "ranch": {"kcal_per": 70, "unit": "tbsp", "default_qty": 2},
            "sour cream": {"kcal_per": 30, "unit": "tbsp", "default_qty": 2},
        },
    },
    "coaching_commitments": [
        "Daily black coffee pot (~10 kcal) is assumed finished by 10:00 AM unless already logged.",
        "Creatine 5 g daily is logged and tracked (including in Google Health).",
        "Sunday-morning weigh-ins only.",
        "Morning check-ins are data and score only (no pep talk).",
        "Household meals are gluten-free.",
    ],
}

FOOD_WEIGHTS = (
    ("protein", 0.25),
    ("quality", 0.25),
    ("energy", 0.20),
    ("fiber", 0.15),
    ("timing", 0.15),
)
DRINK_SKIP_KCAL = 40

LIFT_MARKERS = ("strength", "weight training", "weight_training", "upper a", "upper b")
PRACTICE_NAME_MARKERS = ("track practice", "sprint", "track")
EASY_CARDIO_MARKERS = ("walk", "bike", "spin", "elliptical")
TRAINING_MARKERS = (
    "strength",
    "weight training",
    "weight_training",
    "track practice",
    "sprint",
    "upper a",
    "upper b",
)

GRADE_POINTS = {
    "A+": 4.3,
    "A": 4.0,
    "A-": 3.7,
    "B+": 3.3,
    "B": 3.0,
    "B-": 2.7,
    "C+": 2.3,
    "C": 2.0,
    "C-": 1.7,
    "D+": 1.3,
    "D": 1.0,
    "D-": 0.7,
    "F": 0.0,
}
POINTS_BREAKS = (
    (4.15, "A+"),
    (3.85, "A"),
    (3.50, "A-"),
    (3.15, "B+"),
    (2.85, "B"),
    (2.50, "B-"),
    (2.15, "C+"),
    (1.85, "C"),
    (1.50, "C-"),
    (1.15, "D+"),
    (0.85, "D"),
    (0.50, "D-"),
    (0.00, "F"),
)
GRADE_ORDER = ["F", "D-", "D", "D+", "C-", "C", "C+", "B-", "B", "B+", "A-", "A", "A+"]
FIBER_RE = re.compile(r"fiber\s*[=~]?\s*(\d+(?:\.\d+)?)\s*g?", re.I)


def merge_goals(custom: dict[str, Any] | None) -> dict[str, Any]:
    merged = dict(DEFAULT_GOALS)
    if not custom:
        return merged
    for k, v in custom.items():
        if v is not None:
            merged[k] = v
    fq = dict(DEFAULT_GOALS["food_quality"])
    if isinstance(custom.get("food_quality"), dict):
        fq.update(custom["food_quality"])
    merged["food_quality"] = fq
    return merged


def _parse_hhmm(value: str, fallback: time) -> time:
    try:
        parts = value.strip().split(":")
        return time(int(parts[0]), int(parts[1]))
    except (ValueError, IndexError, AttributeError):
        return fallback


def parse_local_dt(value: str | None, tz: ZoneInfo) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).strip())
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=tz)
    return dt.astimezone(tz)


def parse_meal_dt(day: date, time_str: str, tz: ZoneInfo) -> datetime | None:
    text = (time_str or "").strip()
    if not text:
        return None
    for fmt in ("%H:%M", "%H:%M:%S", "%I:%M %p", "%I:%M%p"):
        try:
            t = datetime.strptime(text, fmt).time()
            return datetime.combine(day, t, tz)
        except ValueError:
            continue
    return None


def bump_grade(letter: str, steps: int) -> str:
    if letter not in GRADE_ORDER:
        return letter
    idx = GRADE_ORDER.index(letter) + steps
    return GRADE_ORDER[max(0, min(len(GRADE_ORDER) - 1, idx))]


def points_to_letter(points: float) -> str:
    for threshold, letter in POINTS_BREAKS:
        if points >= threshold:
            return letter
    return "F"


def average_grades(letters: list[str]) -> str | None:
    usable = [g for g in letters if g in GRADE_POINTS]
    if not usable:
        return None
    return points_to_letter(sum(GRADE_POINTS[g] for g in usable) / len(usable))


def _plus_minus(base: str, frac: float) -> str:
    if frac >= 0.75:
        return bump_grade(base, 1)
    if frac < 0.25:
        return bump_grade(base, -1)
    return base


def band_grade(ratio: float | None, cap: str = "A") -> str | None:
    if ratio is None:
        return None
    if ratio >= 1.0:
        letter = "A"
    elif ratio >= 0.8:
        letter = _plus_minus("B", (ratio - 0.8) / 0.2)
    elif ratio >= 0.6:
        letter = _plus_minus("C", (ratio - 0.6) / 0.2)
    elif ratio >= 0.4:
        letter = _plus_minus("D", (ratio - 0.4) / 0.2)
    else:
        letter = "F"
    if GRADE_ORDER.index(letter) > GRADE_ORDER.index(cap):
        return cap
    return letter


def weighted_grades(parts: list[tuple[str, float]]) -> str | None:
    usable = [(g, w) for g, w in parts if g in GRADE_POINTS and w > 0]
    if not usable:
        return None
    total_w = sum(w for _, w in usable)
    return points_to_letter(sum(GRADE_POINTS[g] * w for g, w in usable) / total_w)


def sleep_duration_only(asleep: int, target_min: int = 420) -> str:
    if asleep >= target_min:
        return "A"
    if asleep >= 4 * 60:
        hours = asleep // 60
        base = {6: "B", 5: "C", 4: "D"}.get(hours, "B" if hours > 6 else "F")
        if base == "F":
            return "F"
        return _plus_minus(base, (asleep % 60) / 60)
    return "F"


def _apply_wake(letter: str, awake: int) -> str:
    if awake >= 180:
        dropped = bump_grade(letter, -1)
        if letter.endswith("+"):
            dropped = bump_grade(dropped, -1)
        return dropped
    if awake >= 90 and letter.endswith("+"):
        return letter[0]
    return letter


def typical_weekday_wake(
    day: date, health_by_date: dict[str, dict[str, Any]], tz: ZoneInfo
) -> time | None:
    wakes: list[int] = []
    for i in range(0, 21):
        morning = day - timedelta(days=i)
        if morning.weekday() >= 5:
            continue
        payload = health_by_date.get(morning.isoformat()) or {}
        end = parse_local_dt((payload.get("sleep") or {}).get("end"), tz)
        if end is not None:
            wakes.append(end.hour * 60 + end.minute)
    if not wakes:
        return None
    wakes.sort()
    n = len(wakes)
    mid = wakes[n // 2] if n % 2 else (wakes[n // 2 - 1] + wakes[n // 2]) // 2
    return time(mid // 60, mid % 60)


def sleep_grade(
    asleep_min: float,
    awake_min: float | None,
    *,
    sleep_start: datetime | None = None,
    sleep_end: datetime | None = None,
    movie_night: bool = False,
    weekday_wake: time | None = None,
    night: date | None = None,
    goals: dict[str, Any] | None = None,
) -> str:
    g = merge_goals(goals)
    asleep = int(round(asleep_min))
    awake = 0 if awake_min is None else int(round(awake_min))
    letter = _apply_wake(sleep_duration_only(asleep, int(g["sleep_target_min"])), awake)
    if movie_night:
        if sleep_end is not None and weekday_wake is not None:
            wake_min = sleep_end.hour * 60 + sleep_end.minute
            typ = weekday_wake.hour * 60 + weekday_wake.minute
            if wake_min - typ > int(g["weekend_wake_grace_min"]):
                letter = bump_grade(letter, -1)
        return letter
    if sleep_start is not None:
        night_date = night if night is not None else sleep_start.date()
        if night is None and sleep_start.hour < 12:
            night_date = sleep_start.date() - timedelta(days=1)
        cutoff_t = _parse_hhmm(str(g["weeknight_bed_cutoff"]), time(22, 0))
        late_t = _parse_hhmm(str(g["weeknight_late_bed"]), time(23, 0))
        cutoff = datetime.combine(night_date, cutoff_t, tzinfo=sleep_start.tzinfo)
        late = datetime.combine(night_date, late_t, tzinfo=sleep_start.tzinfo)
        if sleep_start >= late:
            letter = bump_grade(letter, -2)
        elif sleep_start >= cutoff:
            letter = bump_grade(letter, -1)
    return letter


def activity_grade(
    steps: float | None,
    azm: float | None,
    training_day: bool,
    goals: dict[str, Any] | None = None,
) -> str | None:
    g = merge_goals(goals)
    grades = []
    if steps is not None:
        grades.append(band_grade(steps / float(g["baseline_steps"]), cap="A"))
    if azm is not None:
        grades.append(band_grade(azm / float(g["baseline_azm"]), cap="A"))
    grades = [x for x in grades if x]
    if not grades:
        return "A-" if training_day else None
    letter = average_grades(grades)
    if letter and GRADE_ORDER.index(letter) > GRADE_ORDER.index("A"):
        letter = "A"
    if training_day and (letter is None or GRADE_POINTS[letter] < GRADE_POINTS["A-"]):
        return "A-"
    if not training_day and letter and GRADE_POINTS[letter] < GRADE_POINTS["C"]:
        return "C"
    return letter


def is_skipped_drink(item: dict[str, Any]) -> bool:
    kcal = float(item.get("calories") or 0)
    if kcal >= DRINK_SKIP_KCAL:
        return False
    text = f"{item.get('name') or ''} {item.get('notes') or ''}".lower()
    return bool(re.search(r"liquid death|diet coke|sparkling|\brekt\b|\bwater\b|creatine|coffee", text))


def _ingredient_qty(text: str, name: str, unit: str, default: float) -> float:
    unit_pat = r"tbsp|tablespoons?" if unit == "tbsp" else re.escape(unit) + r"s?"
    match = re.search(
        rf"(\d+(?:\.\d+)?)\s*(?:{unit_pat})\s+(?:of\s+)?{re.escape(name)}", text, re.I
    )
    if match:
        return float(match.group(1))
    match = re.search(
        rf"{re.escape(name)}\s*[,(]?\s*(\d+(?:\.\d+)?)\s*(?:{unit_pat})", text, re.I
    )
    if match:
        return float(match.group(1))
    return default


def item_quality_calories(item: dict[str, Any], rules: dict[str, Any]) -> tuple[float, float, float]:
    kcal = float(item.get("calories") or 0)
    text = f"{item.get('name') or ''} {item.get('notes') or ''}".lower()
    exempt_kw = [str(x).lower() for x in rules.get("exempt_keywords") or []]
    ding_kw = [str(x).lower() for x in rules.get("ding_item_keywords") or []]
    if any(k in text for k in exempt_kw):
        return 0.0, 0.0, kcal
    if any(k in text for k in ding_kw):
        return 0.0, kcal, 0.0
    ding = 0.0
    for name, spec in (rules.get("ding_ingredients") or {}).items():
        if name.lower() not in text:
            continue
        per = float(spec.get("kcal_per") or 0)
        default_qty = float(spec.get("default_qty") or 1)
        unit = str(spec.get("unit") or "tbsp")
        ding += _ingredient_qty(text, name, unit, default_qty) * per
    ding = min(kcal, ding)
    return max(0.0, kcal - ding), ding, 0.0


def quality_grade(items: list[dict[str, Any]], rules: dict[str, Any]) -> str | None:
    good = ding = 0.0
    for item in items:
        g, d, _ = item_quality_calories(item, rules)
        good += g
        ding += d
    if good + ding <= 0:
        return None
    return band_grade(good / (good + ding), cap="A")


def energy_grade(eaten: float | None, goals: dict[str, Any] | None = None) -> str | None:
    if eaten is None:
        return None
    g = merge_goals(goals)
    low = float(g["calorie_low_kcal"])
    high = float(g["calorie_high_kcal"])
    if low <= eaten <= high:
        return "A"
    if eaten > high:
        steps = int((eaten - high) // 200) + 1
        return bump_grade("A", -steps)
    steps = int((low - eaten) // 200) + 1
    return bump_grade("A", -steps)


def _exercise_name(ex: dict[str, Any]) -> str:
    return " ".join(
        str(ex.get(k) or "")
        for k in ("display_name", "exercise_type", "activity_name", "name", "notes")
    ).lower()


def training_session_starts(
    day: date,
    day_health: dict[str, Any] | None,
    practice_dates: set[str],
    tz: ZoneInfo,
) -> list[datetime]:
    exercises = (day_health or {}).get("exercises") or []
    starts: list[datetime] = []
    unmatched: list[tuple[datetime, str]] = []
    for ex in exercises:
        if not isinstance(ex, dict):
            continue
        start = parse_local_dt(ex.get("start"), tz)
        if start is None:
            continue
        name = _exercise_name(ex)
        if any(m in name for m in LIFT_MARKERS + PRACTICE_NAME_MARKERS):
            starts.append(start)
        else:
            unmatched.append((start, name))
    if day.isoformat() in practice_dates and not starts:
        for start, name in unmatched:
            if any(m in name for m in EASY_CARDIO_MARKERS):
                continue
            if 14 <= start.hour <= 16:
                starts.append(start)
    return sorted(starts)


def timing_grade(
    items: list[dict[str, Any]],
    day: date,
    sleep_start: datetime | None,
    session_starts: list[datetime],
    tz: ZoneInfo,
) -> tuple[str | None, str | None]:
    parts: list[str] = []
    issues: list[tuple[int, str]] = []
    last: datetime | None = None
    for item in items:
        if is_skipped_drink(item):
            continue
        dt = parse_meal_dt(day, str(item.get("time") or ""), tz)
        if dt and (last is None or dt > last):
            last = dt
    if sleep_start is not None and last is not None:
        hours = (sleep_start - last).total_seconds() / 3600.0
        if hours >= 2.0:
            parts.append("A")
        elif hours >= 1.5:
            parts.append("B")
            issues.append((1, "ate late"))
        elif hours >= 1.0:
            parts.append("C")
            issues.append((2, "ate late"))
        elif hours >= 0.5:
            parts.append("D")
            issues.append((3, "ate late"))
        else:
            parts.append("F")
            issues.append((4, "ate late"))
    if session_starts:
        fueled = False
        for start in session_starts:
            for item in items:
                if is_skipped_drink(item):
                    continue
                dt = parse_meal_dt(day, str(item.get("time") or ""), tz)
                if dt is None:
                    continue
                hours = (start - dt).total_seconds() / 3600.0
                if 1.0 <= hours <= 3.0:
                    fueled = True
                    break
            if fueled:
                break
        if fueled:
            parts.append("A")
        else:
            parts.append("D")
            issues.append((3, "missed pre-fuel"))
    if not parts:
        return None, None
    letter = average_grades(parts)
    issue = sorted(issues, key=lambda x: -x[0])[0][1] if issues else None
    return letter, issue


def food_drag_hint(part_letters: dict[str, str], timing_issue: str | None) -> str | None:
    gaps: list[tuple[float, str]] = []
    for name, weight in FOOD_WEIGHTS:
        letter = part_letters.get(name)
        if not letter or letter in {"A", "A+"}:
            continue
        gaps.append((weight * (GRADE_POINTS["A"] - GRADE_POINTS[letter]), name))
    if not gaps:
        return None
    name = sorted(gaps, key=lambda x: -x[0])[0][1]
    return {
        "fiber": "fiber low",
        "protein": "protein low",
        "quality": "quality",
        "energy": "energy",
        "timing": timing_issue or "timing",
    }.get(name, name)


def grade_day(
    day: date,
    *,
    meals: list[dict[str, Any]],
    health_by_date: dict[str, dict[str, Any]],
    workout_dates: set[str],
    practice_dates: set[str],
    goals: dict[str, Any] | None = None,
    suggestions_food_quality: dict[str, Any] | None = None,
    tz: ZoneInfo = ZoneInfo("America/New_York"),
) -> dict[str, Any]:
    g = merge_goals(goals)
    fq_rules = dict(g["food_quality"])
    if isinstance(suggestions_food_quality, dict):
        for k in ("exempt_keywords", "ding_item_keywords"):
            if isinstance(suggestions_food_quality.get(k), list) and suggestions_food_quality[k]:
                fq_rules[k] = suggestions_food_quality[k]
        if isinstance(suggestions_food_quality.get("ding_ingredients"), dict) and suggestions_food_quality["ding_ingredients"]:
            fq_rules["ding_ingredients"] = suggestions_food_quality["ding_ingredients"]

    day_str = day.isoformat()
    next_str = (day + timedelta(days=1)).isoformat()
    day_health = health_by_date.get(day_str) or {}
    next_health = health_by_date.get(next_str) or {}

    # Sleep starting on `day` lives on `day + 1` in Google Health
    sleep_obj = next_health.get("sleep") or {}
    sleep_start = parse_local_dt(sleep_obj.get("start"), tz)
    sleep_end = parse_local_dt(sleep_obj.get("end"), tz)
    asleep_min = sleep_obj.get("minutes_asleep")
    awake_min = sleep_obj.get("minutes_awake")
    if sleep_start is not None and sleep_start.date() not in (day, day + timedelta(days=1)):
        asleep_min = None
        sleep_start = None
        sleep_end = None

    movie_night = day.weekday() in list(g["movie_night_weekdays"])
    weekday_wake = typical_weekday_wake(day, health_by_date, tz) if movie_night else None
    sleep_letter = (
        sleep_grade(
            float(asleep_min),
            float(awake_min) if awake_min is not None else 0.0,
            sleep_start=sleep_start,
            sleep_end=sleep_end,
            movie_night=movie_night,
            weekday_wake=weekday_wake,
            night=day,
            goals=g,
        )
        if asleep_min is not None
        else None
    )

    steps = day_health.get("steps")
    azm_block = day_health.get("active_zone_minutes") or {}
    azm = azm_block.get("total") if isinstance(azm_block, dict) else azm_block
    burned = day_health.get("total_calories_kcal")

    ex_blob = " ".join(_exercise_name(ex) for ex in (day_health.get("exercises") or []) if isinstance(ex, dict))
    training = (
        day_str in workout_dates
        or day_str in practice_dates
        or any(marker in ex_blob for marker in TRAINING_MARKERS)
    )
    activity_letter = activity_grade(steps, azm, training, goals=g)

    # Food
    items = [m for m in meals if m.get("date") == day_str]
    calories = round(sum(float(m.get("calories") or 0) for m in items), 1) if items else None
    protein = round(sum(float(m.get("protein_g") or 0) for m in items), 1) if items else None
    fiber = round(sum(float(m.get("fiber_g") or 0) for m in items), 1) if items else None
    sessions = training_session_starts(day, day_health, practice_dates, tz)

    part_letters: dict[str, str] = {}
    timing_issue: str | None = None
    if items:
        if protein is not None:
            pl = band_grade(protein / float(g["protein_target_g"]), cap="A")
            if pl:
                part_letters["protein"] = pl
        ql = quality_grade(items, fq_rules)
        if ql:
            part_letters["quality"] = ql
        el = energy_grade(calories, goals=g)
        if el:
            part_letters["energy"] = el
        if fiber is not None:
            fl = band_grade(fiber / float(g["fiber_target_g"]), cap="A")
            if fl:
                part_letters["fiber"] = fl
        tl, timing_issue = timing_grade(items, day, sleep_start, sessions, tz)
        if tl:
            part_letters["timing"] = tl

    weighted = [(part_letters[name], w) for name, w in FOOD_WEIGHTS if name in part_letters]
    food_letter = weighted_grades(weighted)
    hint = food_drag_hint(part_letters, timing_issue)
    if hint == "energy" and calories is not None:
        hint = "overeating" if calories > float(g["calorie_high_kcal"]) else "under-eating"

    pillar_letters = [x for x in (sleep_letter, activity_letter, food_letter) if x]
    overall = average_grades(pillar_letters) if len(pillar_letters) == 3 else None

    return {
        "day": day_str,
        "overall": overall,
        "sleep_letter": sleep_letter,
        "sleep_min": asleep_min,
        "sleep_awake": awake_min,
        "sleep_start": sleep_obj.get("start") if asleep_min is not None else None,
        "sleep_end": sleep_obj.get("end") if asleep_min is not None else None,
        "activity_letter": activity_letter,
        "steps": steps,
        "azm": azm,
        "training": training,
        "food_letter": food_letter,
        "food_hint": hint,
        "food_parts": part_letters,
        "protein_g": protein,
        "fiber_g": fiber,
        "calories": calories,
        "burned": burned,
    }


def format_sleep(asleep_min: float) -> str:
    total = int(round(asleep_min))
    return f"{total // 60}h{total % 60:02d}"


def format_grams(value: float, suffix: str) -> str:
    if abs(value - round(value)) < 0.05:
        return f"{int(round(value))}g {suffix}"
    return f"{value:.1f}g {suffix}"


def format_grade_strip(report: dict[str, Any], label: str = "Yesterday") -> str:
    bits: list[str] = []
    if report.get("overall"):
        bits.append(f"{label}: {report['overall']}")
    else:
        bits.append(f"{label}:")

    if report.get("sleep_letter") and report.get("sleep_min") is not None:
        bits.append(f"Sleep {report['sleep_letter']} ({format_sleep(report['sleep_min'])})")
    elif report.get("sleep_letter"):
        bits.append(f"Sleep {report['sleep_letter']}")
    else:
        bits.append("Sleep —")

    if report.get("activity_letter") and report.get("steps") is not None:
        bits.append(
            f"Activity {report['activity_letter']} ({int(round(report['steps'])):,} steps)"
        )
    elif report.get("activity_letter"):
        bits.append(f"Activity {report['activity_letter']}")
    else:
        bits.append("Activity —")

    if report.get("food_letter") and report.get("protein_g") is not None:
        detail = format_grams(report["protein_g"], "protein")
        hint = report.get("food_hint")
        if hint and hint != "protein low":
            detail = f"{detail}, {hint}"
        bits.append(f"Food {report['food_letter']} ({detail})")
    elif report.get("food_letter"):
        hint = report.get("food_hint")
        bits.append(
            f"Food {report['food_letter']} ({hint})" if hint else f"Food {report['food_letter']}"
        )
    else:
        bits.append("Food —")

    head, *rest = bits
    return head + " · " + " · ".join(rest)
