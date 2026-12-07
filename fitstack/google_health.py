"""Google Health API v4 client for FITstack.

Preserves proven Google Health v4 quirks (14-day caps, snake/camel filter fallbacks,
wake-date sleep attribution, atomic mode-600 token refresh) and adds:
  - DIETARY_FIBER and SUGAR in nutrition-log nutrients[]
  - Plain list() on nutrition-log (returns resource names for dedup & batchDelete)
  - batchDelete support for post-sync nutrition corrections
  - exchange_code() helper for OAuth setup / re-consent
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

API_BASE = "https://health.googleapis.com/v4"
TOKEN_URL = "https://oauth2.googleapis.com/token"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
REDIRECT_URI = "https://www.google.com"

READ_SCOPES = [
    "https://www.googleapis.com/auth/googlehealth.activity_and_fitness.readonly",
    "https://www.googleapis.com/auth/googlehealth.sleep.readonly",
    "https://www.googleapis.com/auth/googlehealth.health_metrics_and_measurements.readonly",
    "https://www.googleapis.com/auth/googlehealth.nutrition.readonly",
]
NUTRITION_WRITE_SCOPE = (
    "https://www.googleapis.com/auth/googlehealth.nutrition.writeonly"
)
WEIGHT_WRITE_SCOPE = (
    "https://www.googleapis.com/auth/googlehealth.health_metrics_and_measurements.writeonly"
)
WRITE_SCOPES = (NUTRITION_WRITE_SCOPE, WEIGHT_WRITE_SCOPE)

MEAL_TYPES = (
    "MEAL_TYPE_UNSPECIFIED",
    "BEFORE_BREAKFAST",
    "BREAKFAST",
    "BEFORE_LUNCH",
    "LUNCH",
    "BEFORE_DINNER",
    "DINNER",
    "AFTER_DINNER",
    "SNACK",
    "ANYTIME",
)

ROLLUP_MAX_DAYS = {
    "calories-in-heart-rate-zone": 14,
    "heart-rate": 14,
    "active-minutes": 14,
    "total-calories": 14,
}
ROLLUP_MAX_DAYS_DEFAULT = 90
EXPIRY_SKEW_SEC = 60


class GoogleHealthError(Exception):
    """Base error for Google Health API / OAuth operations."""


class ApiError(GoogleHealthError):
    def __init__(self, status: int, body: str, url: str):
        self.status = status
        self.body = body
        self.url = url
        super().__init__(f"HTTP {status} for {url}: {body}")


class MissingScopeError(GoogleHealthError):
    """Raised when the current OAuth token lacks a required write scope."""


def redact(text: str) -> str:
    """Strip tokens, secrets, and Authorization values from a string."""
    if not text:
        return text
    text = re.sub(r"(?i)(authorization:\s*bearer\s+)\S+", r"\1[redacted]", text)
    text = re.sub(
        r"(?i)((?:access_token|refresh_token|client_secret|id_token|token)=)[^&\s]+",
        r"\1[redacted]",
        text,
    )
    text = re.sub(
        r'(?i)("(?:access_token|refresh_token|client_secret|id_token)"\s*:\s*")[^"]*"',
        r'\1[redacted]"',
        text,
    )
    text = re.sub(r"\bya29\.[A-Za-z0-9._~/-]{20,}\b", "[redacted]", text)
    text = re.sub(r"\b1//[A-Za-z0-9._~/-]{20,}\b", "[redacted]", text)
    return text


def _to_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return None


def _to_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def date_to_civil(d: date, hours: int = 0, minutes: int = 0, seconds: int = 0) -> dict[str, Any]:
    return {
        "date": {"year": d.year, "month": d.month, "day": d.day},
        "time": {"hours": hours, "minutes": minutes, "seconds": seconds, "nanos": 0},
    }


def civil_date(obj: dict[str, Any] | None) -> date | None:
    if not obj:
        return None
    d = obj.get("date") or obj
    try:
        return date(int(d["year"]), int(d["month"]), int(d["day"]))
    except (KeyError, TypeError, ValueError):
        return None


def civil_datetime_str(obj: dict[str, Any] | None) -> str | None:
    if not obj:
        return None
    d = civil_date(obj)
    if d is None:
        return None
    t = obj.get("time") or {}
    return (
        f"{d.isoformat()}T"
        f"{int(t.get('hours') or 0):02d}:"
        f"{int(t.get('minutes') or 0):02d}:"
        f"{int(t.get('seconds') or 0):02d}"
    )


def parse_rfc3339(ts: str) -> datetime:
    if ts.endswith("Z"):
        ts = ts[:-1] + "+00:00"
    return datetime.fromisoformat(ts)


def local_from_physical(
    ts: str | None, utc_offset: str | None, tz: ZoneInfo
) -> datetime | None:
    if not ts:
        return None
    dt = parse_rfc3339(ts)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    if utc_offset:
        m = re.fullmatch(r"(-?\d+(?:\.\d+)?)s", str(utc_offset).strip())
        if m:
            off = timezone(timedelta(seconds=float(m.group(1))))
            return dt.astimezone(off)
    return dt.astimezone(tz)


def grams_to_lbs(grams: float) -> float:
    return grams / 453.59237


def lbs_to_grams(lbs: float) -> float:
    return lbs * 453.59237


def fmt_utc(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def utc_offset_str(local_dt: datetime) -> str:
    offset = local_dt.utcoffset()
    return f"{int(offset.total_seconds())}s" if offset is not None else "-18000s"


def infer_meal_type(local_dt: datetime) -> str:
    hour = local_dt.hour
    if 5 <= hour < 10:
        return "BREAKFAST"
    if 11 <= hour < 15:
        return "LUNCH"
    if 17 <= hour < 21:
        return "DINNER"
    return "SNACK"


def consent_scopes(include_write: bool = True) -> list[str]:
    scopes = list(READ_SCOPES)
    if include_write:
        for scope in WRITE_SCOPES:
            if scope not in scopes:
                scopes.append(scope)
    return scopes


def build_consent_url(client_id: str, include_write: bool = True) -> str:
    params = {
        "client_id": client_id,
        "redirect_uri": REDIRECT_URI,
        "response_type": "code",
        "access_type": "offline",
        "prompt": "consent",
        "scope": " ".join(consent_scopes(include_write)),
    }
    return AUTH_URL + "?" + urllib.parse.urlencode(params)


def token_has_scope(tokens: dict[str, Any], scope: str) -> bool:
    raw = tokens.get("scope") or ""
    return scope in raw.split()


def token_expired(tokens: dict[str, Any], skew: int = EXPIRY_SKEW_SEC) -> bool:
    obtained = tokens.get("obtained_at")
    expires_in = tokens.get("expires_in")
    if obtained is None or expires_in is None:
        return True
    try:
        return time.time() >= float(obtained) + float(expires_in) - skew
    except (TypeError, ValueError):
        return True


def save_tokens(path: Path, data: dict[str, Any], *, backup: bool = False) -> None:
    path = Path(path).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    if backup and path.exists():
        bak = path.with_name(path.stem + ".bak" + path.suffix)
        shutil.copy2(path, bak)
        os.chmod(bak, stat.S_IRUSR | stat.S_IWUSR)
    fd, tmp = tempfile.mkstemp(prefix=".tokens.", suffix=".tmp", dir=str(path.parent))
    try:
        os.fchmod(fd, stat.S_IRUSR | stat.S_IWUSR)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def exchange_auth_code(
    auth_code: str,
    *,
    client_id: str,
    client_secret: str,
    tokens_path: Path,
) -> dict[str, Any]:
    """Exchange a Google OAuth authorization code and save tokens.json (mode 600)."""
    if not client_id:
        raise GoogleHealthError("Google OAuth client_id is not configured.")
    if not client_secret:
        raise GoogleHealthError("GOOGLE_HEALTH_CLIENT_SECRET is not set.")
    body = urllib.parse.urlencode(
        {
            "grant_type": "authorization_code",
            "code": auth_code.strip(),
            "redirect_uri": REDIRECT_URI,
            "client_id": client_id,
            "client_secret": client_secret,
        }
    ).encode()
    req = urllib.request.Request(
        TOKEN_URL,
        data=body,
        method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            payload = json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="replace")
        raise ApiError(e.code, redact(err_body), TOKEN_URL) from None
    payload["obtained_at"] = int(time.time())
    save_tokens(tokens_path, payload, backup=True)
    return payload


def _parse_duration_seconds(value: str) -> float:
    m = re.fullmatch(r"(-?\d+(?:\.\d+)?)s", str(value).strip())
    if not m:
        raise ValueError(f"Invalid duration: {value!r}")
    return float(m.group(1))


def closed_open_filter(
    field: str, start: date, end_exclusive: date, with_time: bool = False
) -> str:
    if with_time:
        lo = f"{start.isoformat()}T00:00:00"
        hi = f"{end_exclusive.isoformat()}T00:00:00"
    else:
        lo = start.isoformat()
        hi = end_exclusive.isoformat()
    return f'{field} >= "{lo}" AND {field} < "{hi}"'


def build_nutrition_payload(
    *,
    name: str,
    local_dt: datetime,
    calories: float,
    protein_g: float,
    fat_g: float,
    carbs_g: float,
    fiber_g: float | None = None,
    sugar_g: float | None = None,
    meal_type: str | None = None,
) -> dict[str, Any]:
    """Construct the Google Health API v4 anonymous-food nutritionLog payload."""
    end_local = local_dt + timedelta(minutes=1)
    mt = (meal_type or infer_meal_type(local_dt)).upper()
    if mt not in MEAL_TYPES:
        raise ValueError(f"Invalid meal_type {mt!r}; expected one of {MEAL_TYPES}")
    off = utc_offset_str(local_dt)

    nutrients: list[dict[str, Any]] = [
        {"nutrient": "PROTEIN", "quantity": {"grams": float(protein_g)}},
    ]
    if fiber_g is not None and float(fiber_g) > 0:
        nutrients.append(
            {"nutrient": "DIETARY_FIBER", "quantity": {"grams": float(fiber_g)}}
        )
    if sugar_g is not None and float(sugar_g) >= 0:
        nutrients.append(
            {"nutrient": "SUGAR", "quantity": {"grams": float(sugar_g)}}
        )

    return {
        "nutritionLog": {
            "interval": {
                "startTime": fmt_utc(local_dt),
                "startUtcOffset": off,
                "endTime": fmt_utc(end_local),
                "endUtcOffset": off,
            },
            "foodDisplayName": name,
            "mealType": mt,
            "energy": {"kcal": float(calories)},
            "totalCarbohydrate": {"grams": float(carbs_g)},
            "totalFat": {"grams": float(fat_g)},
            "nutrients": nutrients,
        }
    }


def _extract_steps(p: dict[str, Any]) -> int | None:
    return _to_int((p.get("steps") or {}).get("countSum"))


def _extract_calories(p: dict[str, Any]) -> float | None:
    return _to_float((p.get("totalCalories") or {}).get("kcalSum"))


def _extract_azm(p: dict[str, Any]) -> dict[str, int] | None:
    azm = p.get("activeZoneMinutes") or {}
    if not azm:
        return None
    fat = _to_int(azm.get("sumInFatBurnHeartZone")) or 0
    cardio = _to_int(azm.get("sumInCardioHeartZone")) or 0
    peak = _to_int(azm.get("sumInPeakHeartZone")) or 0
    return {"fat_burn": fat, "cardio": cardio, "peak": peak, "total": fat + cardio + peak}


def _index_daily_rollup(points: list[dict[str, Any]], extractor) -> dict[date, Any]:
    out: dict[date, Any] = {}
    for p in points:
        d = civil_date(p.get("civilStartTime"))
        if d is None:
            continue
        val = extractor(p)
        if val is not None:
            out[d] = val
    return out


def _summarize_sleep(session: dict[str, Any], tz: ZoneInfo) -> dict[str, Any]:
    interval = session.get("interval") or {}
    start_local = civil_datetime_str(interval.get("civilStartTime"))
    end_local = civil_datetime_str(interval.get("civilEndTime"))
    if start_local is None:
        dt = local_from_physical(interval.get("startTime"), interval.get("startUtcOffset"), tz)
        start_local = dt.strftime("%Y-%m-%dT%H:%M:%S") if dt else None
    if end_local is None:
        dt = local_from_physical(interval.get("endTime"), interval.get("endUtcOffset"), tz)
        end_local = dt.strftime("%Y-%m-%dT%H:%M:%S") if dt else None
    summary = session.get("summary") or {}
    stages = {}
    for row in summary.get("stagesSummary") or []:
        typ = row.get("type")
        if typ:
            stages[str(typ).lower()] = {
                "minutes": _to_int(row.get("minutes")),
                "count": _to_int(row.get("count")),
            }
    meta = session.get("metadata") or {}
    minutes_asleep = _to_int(summary.get("minutesAsleep"))
    minutes_in_period = _to_int(summary.get("minutesInSleepPeriod"))
    total = minutes_asleep if minutes_asleep is not None else minutes_in_period
    return {
        "start": start_local,
        "end": end_local,
        "type": session.get("type"),
        "main_sleep": bool(meta.get("mainSleep") if "mainSleep" in meta else meta.get("main")),
        "manually_edited": meta.get("manuallyEdited"),
        "stages_status": meta.get("stagesStatus"),
        "minutes_asleep": minutes_asleep,
        "minutes_in_sleep_period": minutes_in_period,
        "minutes_awake": _to_int(summary.get("minutesAwake")),
        "minutes_to_fall_asleep": _to_int(summary.get("minutesToFallAsleep")),
        "minutes_after_wake_up": _to_int(summary.get("minutesAfterWakeUp")),
        "total_minutes": total,
        "stages": stages,
    }


def _pick_main_sleep(sessions: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not sessions:
        return None
    mains = [s for s in sessions if s.get("main_sleep")]
    pool = mains or sessions
    return max(pool, key=lambda s: s.get("total_minutes") or 0)


def _summarize_exercise(ex: dict[str, Any], tz: ZoneInfo) -> dict[str, Any]:
    interval = ex.get("interval") or {}
    start_local = civil_datetime_str(interval.get("civilStartTime"))
    end_local = civil_datetime_str(interval.get("civilEndTime"))
    if start_local is None:
        dt = local_from_physical(interval.get("startTime"), interval.get("startUtcOffset"), tz)
        start_local = dt.strftime("%Y-%m-%dT%H:%M:%S") if dt else None
    if end_local is None:
        dt = local_from_physical(interval.get("endTime"), interval.get("endUtcOffset"), tz)
        end_local = dt.strftime("%Y-%m-%dT%H:%M:%S") if dt else None
    metrics = ex.get("metricsSummary") or {}
    return {
        "start": start_local,
        "end": end_local,
        "exercise_type": ex.get("exerciseType"),
        "display_name": ex.get("displayName"),
        "active_duration": ex.get("activeDuration"),
        "calories_kcal": _to_float(metrics.get("caloriesKcal")),
        "steps": _to_int(metrics.get("steps")),
        "average_hr": _to_int(metrics.get("averageHeartRateBeatsPerMinute")),
        "active_zone_minutes": _to_int(metrics.get("activeZoneMinutes")),
        "distance_mm": _to_float(metrics.get("distanceMillimeters")),
        "notes": ex.get("notes"),
    }


def _sample_civil_date(sample: dict[str, Any], tz: ZoneInfo) -> date | None:
    st = sample.get("sampleTime") or {}
    d = civil_date(st.get("civilTime"))
    if d:
        return d
    dt = local_from_physical(st.get("physicalTime"), st.get("utcOffset"), tz)
    return dt.date() if dt else None


def _sample_civil_datetime(sample: dict[str, Any], tz: ZoneInfo) -> str | None:
    st = sample.get("sampleTime") or {}
    s = civil_datetime_str(st.get("civilTime"))
    if s:
        return s
    dt = local_from_physical(st.get("physicalTime"), st.get("utcOffset"), tz)
    return dt.strftime("%Y-%m-%dT%H:%M:%S") if dt else None


class GoogleHealthClient:
    """Google Health API v4 client with automatic token refresh and stdlib HTTP."""

    def __init__(
        self,
        *,
        tokens_path: Path,
        client_id: str,
        client_secret: str,
        tz_name: str = "America/New_York",
        opener: Any = None,
    ):
        self.tokens_path = Path(tokens_path)
        self.client_id = client_id
        self.client_secret = client_secret
        self.tz_name = tz_name
        self.tz = ZoneInfo(tz_name)
        self._opener = opener or urllib.request.urlopen
        self.tokens: dict[str, Any] = {}

    def is_configured(self) -> bool:
        return bool(self.client_id and self.tokens_path.exists())

    def _load_tokens(self) -> dict[str, Any]:
        if not self.tokens_path.exists():
            raise GoogleHealthError(
                f"OAuth tokens file not found at {self.tokens_path}. Run OAuth setup first."
            )
        with self.tokens_path.open(encoding="utf-8") as f:
            self.tokens = json.load(f)
        return self.tokens

    def _refresh_access_token(self) -> dict[str, Any]:
        if not self.client_secret:
            raise GoogleHealthError("GOOGLE_HEALTH_CLIENT_SECRET is not set.")
        refresh = self.tokens.get("refresh_token")
        if not refresh:
            raise GoogleHealthError("tokens.json has no refresh_token; re-consent is required.")
        body = urllib.parse.urlencode(
            {
                "grant_type": "refresh_token",
                "refresh_token": refresh,
                "client_id": self.client_id,
                "client_secret": self.client_secret,
            }
        ).encode()
        req = urllib.request.Request(
            TOKEN_URL,
            data=body,
            method="POST",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        try:
            with self._opener(req, timeout=60) as resp:
                payload = json.loads(resp.read().decode())
        except urllib.error.HTTPError as e:
            err_body = e.read().decode("utf-8", errors="replace")
            raise ApiError(e.code, redact(err_body), TOKEN_URL) from None

        updated = dict(self.tokens)
        for key in (
            "access_token",
            "refresh_token",
            "expires_in",
            "token_type",
            "scope",
            "refresh_token_expires_in",
        ):
            if key in payload:
                updated[key] = payload[key]
        updated["obtained_at"] = int(time.time())
        save_tokens(self.tokens_path, updated, backup=False)
        self.tokens = updated
        return updated

    def _ensure_token(self, force: bool = False) -> str:
        if not self.tokens:
            self._load_tokens()
        if force or token_expired(self.tokens):
            self._refresh_access_token()
        token = self.tokens.get("access_token")
        if not token:
            raise GoogleHealthError("No access_token available after refresh.")
        return str(token)

    def request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        _retried: bool = False,
    ) -> dict[str, Any]:
        token = self._ensure_token()
        full_url = url
        if params:
            q = {k: v for k, v in params.items() if v is not None and v != ""}
            if q:
                full_url = url + ("&" if "?" in url else "?") + urllib.parse.urlencode(q)
        data = None
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
        }
        if json_body is not None:
            data = json.dumps(json_body).encode()
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(full_url, data=data, method=method, headers=headers)
        try:
            with self._opener(req, timeout=120) as resp:
                raw = resp.read()
                return json.loads(raw.decode()) if raw else {}
        except urllib.error.HTTPError as e:
            err_body = e.read().decode("utf-8", errors="replace")
            if e.code == 401 and not _retried:
                self._ensure_token(force=True)
                return self.request(
                    method, url, params=params, json_body=json_body, _retried=True
                )
            raise ApiError(e.code, redact(err_body), redact(full_url)) from None

    def list_pages(
        self,
        data_type: str,
        *,
        reconcile: bool = False,
        filter_expr: str | None = None,
        page_size: int | None = None,
    ) -> list[dict[str, Any]]:
        suffix = ":reconcile" if reconcile else ""
        url = f"{API_BASE}/users/me/dataTypes/{data_type}/dataPoints{suffix}"
        params: dict[str, Any] = {}
        if filter_expr:
            params["filter"] = filter_expr
        if page_size:
            params["pageSize"] = page_size
        items: list[dict[str, Any]] = []
        page_token = None
        while True:
            if page_token:
                params["pageToken"] = page_token
            else:
                params.pop("pageToken", None)
            payload = self.request("GET", url, params=params)
            items.extend(payload.get("dataPoints") or [])
            page_token = payload.get("nextPageToken") or None
            if not page_token:
                break
        return items

    def _try_list(
        self,
        data_type: str,
        filters: list[str],
        *,
        reconcile: bool,
        page_size: int | None = None,
    ) -> tuple[list[dict[str, Any]], str | None]:
        last_error: ApiError | None = None
        for expr in filters:
            try:
                pts = self.list_pages(
                    data_type, reconcile=reconcile, filter_expr=expr, page_size=page_size
                )
                return pts, None
            except ApiError as e:
                last_error = e
                if e.status in (400, 404) and len(filters) > 1:
                    continue
                return [], f"HTTP {e.status}: {e.body}"
        if last_error:
            return [], f"HTTP {last_error.status}: {last_error.body}"
        return [], "unknown error"

    def daily_rollup(
        self, data_type: str, start: date, end_exclusive: date
    ) -> list[dict[str, Any]]:
        max_days = ROLLUP_MAX_DAYS.get(data_type, ROLLUP_MAX_DAYS_DEFAULT)
        points: list[dict[str, Any]] = []
        cur = start
        while cur < end_exclusive:
            nxt = min(cur + timedelta(days=max_days), end_exclusive)
            body: dict[str, Any] = {
                "range": {"start": date_to_civil(cur), "end": date_to_civil(nxt)},
                "windowSizeDays": 1,
            }
            url = f"{API_BASE}/users/me/dataTypes/{data_type}/dataPoints:dailyRollUp"
            page_token = None
            while True:
                if page_token:
                    body["pageToken"] = page_token
                else:
                    body.pop("pageToken", None)
                payload = self.request("POST", url, json_body=body)
                points.extend(payload.get("rollupDataPoints") or [])
                page_token = payload.get("nextPageToken") or None
                if not page_token:
                    break
            cur = nxt
        return points

    def rollup(
        self,
        data_type: str,
        start_utc: datetime,
        end_utc: datetime,
        window_size: str,
    ) -> list[dict[str, Any]]:
        max_days = ROLLUP_MAX_DAYS.get(data_type, ROLLUP_MAX_DAYS_DEFAULT)
        points: list[dict[str, Any]] = []
        cur = start_utc
        max_delta = timedelta(days=max_days)
        window_sec = _parse_duration_seconds(window_size)
        max_page = max(1, int((max_days * 86400) // window_sec)) if window_sec else 1440
        while cur < end_utc:
            nxt = min(cur + max_delta, end_utc)
            body: dict[str, Any] = {
                "range": {"startTime": fmt_utc(cur), "endTime": fmt_utc(nxt)},
                "windowSize": window_size,
                "pageSize": max_page,
            }
            url = f"{API_BASE}/users/me/dataTypes/{data_type}/dataPoints:rollUp"
            page_token = None
            while True:
                if page_token:
                    body["pageToken"] = page_token
                else:
                    body.pop("pageToken", None)
                payload = self.request("POST", url, json_body=body)
                points.extend(payload.get("rollupDataPoints") or [])
                page_token = payload.get("nextPageToken") or None
                if not page_token:
                    break
            cur = nxt
        return points

    # --- Nutrition read / write / delete ---

    def list_nutrition_logs(self, start: date, end_inclusive: date) -> list[dict[str, Any]]:
        """List nutrition-log points via plain list() so data-point resource names are included."""
        end_exclusive = end_inclusive + timedelta(days=1)
        filters = [
            closed_open_filter("nutrition_log.interval.civil_start_time", start, end_exclusive, with_time=False),
            closed_open_filter("nutritionLog.interval.civilStartTime", start, end_exclusive, with_time=False),
            closed_open_filter("nutrition_log.interval.civil_start_time", start, end_exclusive, with_time=True),
        ]
        pts, err = self._try_list("nutrition-log", filters, reconcile=False, page_size=100)
        if err:
            # Fallback to unfiltered list and filter client-side if API rejects filter syntax.
            pts = self.list_pages("nutrition-log", reconcile=False, page_size=100)
        results: list[dict[str, Any]] = []
        for p in pts:
            nl = p.get("nutritionLog") or {}
            interval = nl.get("interval") or {}
            start_local = civil_datetime_str(interval.get("civilStartTime"))
            if start_local is None:
                dt = local_from_physical(
                    interval.get("startTime"), interval.get("startUtcOffset"), self.tz
                )
                start_local = dt.strftime("%Y-%m-%dT%H:%M:%S") if dt else None
            if start_local:
                try:
                    d = date.fromisoformat(start_local[:10])
                    if d < start or d > end_inclusive:
                        continue
                except ValueError:
                    pass
            nutrients_map: dict[str, float] = {}
            for n in nl.get("nutrients") or []:
                key = n.get("nutrient")
                grams = _to_float((n.get("quantity") or {}).get("grams"))
                if key and grams is not None:
                    nutrients_map[str(key)] = grams
            results.append(
                {
                    "resource_name": p.get("name"),
                    "food_display_name": nl.get("foodDisplayName") or "",
                    "meal_type": nl.get("mealType"),
                    "start": start_local,
                    "calories": _to_float((nl.get("energy") or {}).get("kcal")),
                    "carbs_g": _to_float((nl.get("totalCarbohydrate") or {}).get("grams")),
                    "fat_g": _to_float((nl.get("totalFat") or {}).get("grams")),
                    "protein_g": nutrients_map.get("PROTEIN"),
                    "fiber_g": nutrients_map.get("DIETARY_FIBER"),
                    "sugar_g": nutrients_map.get("SUGAR"),
                }
            )
        return results

    def log_meal(
        self,
        *,
        name: str,
        local_dt: datetime,
        calories: float,
        protein_g: float,
        fat_g: float,
        carbs_g: float,
        fiber_g: float | None = None,
        sugar_g: float | None = None,
        meal_type: str | None = None,
    ) -> dict[str, Any]:
        self._ensure_token()
        if not token_has_scope(self.tokens, NUTRITION_WRITE_SCOPE):
            raise MissingScopeError(f"Token lacks required scope {NUTRITION_WRITE_SCOPE}")
        body = build_nutrition_payload(
            name=name,
            local_dt=local_dt,
            calories=calories,
            protein_g=protein_g,
            fat_g=fat_g,
            carbs_g=carbs_g,
            fiber_g=fiber_g,
            sugar_g=sugar_g,
            meal_type=meal_type,
        )
        url = f"{API_BASE}/users/me/dataTypes/nutrition-log/dataPoints"
        payload = self.request("POST", url, json_body=body)
        point = payload["response"] if isinstance(payload.get("response"), dict) else payload
        return {
            "resource_name": point.get("name") or payload.get("name") or "",
            "meal_type": body["nutritionLog"]["mealType"],
            "raw": payload,
        }

    def batch_delete_nutrition(self, resource_names: list[str]) -> dict[str, Any]:
        """Delete anonymous nutrition logs via :batchDelete (no HTTP DELETE exists in v4)."""
        names = [n for n in resource_names if n]
        if not names:
            return {"deleted": 0}
        self._ensure_token()
        if not token_has_scope(self.tokens, NUTRITION_WRITE_SCOPE):
            raise MissingScopeError(f"Token lacks required scope {NUTRITION_WRITE_SCOPE}")
        url = f"{API_BASE}/users/me/dataTypes/nutrition-log/dataPoints:batchDelete"
        return self.request("POST", url, json_body={"names": names})

    def log_weight(self, *, lbs: float, local_dt: datetime) -> dict[str, Any]:
        self._ensure_token()
        if not token_has_scope(self.tokens, WEIGHT_WRITE_SCOPE):
            raise MissingScopeError(f"Token lacks required scope {WEIGHT_WRITE_SCOPE}")
        grams = lbs_to_grams(float(lbs))
        if grams < 0 or grams > 1_000_000:
            raise ValueError(f"weightGrams out of range [0, 1000000]: {grams}")
        body = {
            "weight": {
                "weightGrams": grams,
                "sampleTime": {
                    "physicalTime": fmt_utc(local_dt),
                    "utcOffset": utc_offset_str(local_dt),
                },
            }
        }
        url = f"{API_BASE}/users/me/dataTypes/weight/dataPoints"
        payload = self.request("POST", url, json_body=body)
        point = payload["response"] if isinstance(payload.get("response"), dict) else payload
        return {
            "resource_name": point.get("name") or payload.get("name") or "",
            "grams": grams,
            "lbs": lbs,
            "raw": payload,
        }

    # --- Pull daily Pixel Watch metrics ---

    def pull_days(
        self, start: date, end_inclusive: date
    ) -> tuple[list[dict[str, Any]], dict[str, str]]:
        """Pull all daily Pixel Watch metrics for [start, end_inclusive]."""
        if end_inclusive < start:
            raise ValueError("end_inclusive must be >= start")
        end_exclusive = end_inclusive + timedelta(days=1)
        errors: dict[str, str] = {}

        steps_by_day: dict[date, Any] = {}
        try:
            steps_by_day = _index_daily_rollup(
                self.daily_rollup("steps", start, end_exclusive), _extract_steps
            )
        except ApiError as e:
            errors["steps"] = f"HTTP {e.status}: {e.body}"

        azm_by_day: dict[date, Any] = {}
        try:
            azm_by_day = _index_daily_rollup(
                self.daily_rollup("active-zone-minutes", start, end_exclusive), _extract_azm
            )
        except ApiError as e:
            errors["active-zone-minutes"] = f"HTTP {e.status}: {e.body}"

        cal_by_day: dict[date, Any] = {}
        try:
            cal_by_day = _index_daily_rollup(
                self.daily_rollup("total-calories", start, end_exclusive), _extract_calories
            )
        except ApiError as e:
            errors["total-calories"] = f"HTTP {e.status}: {e.body}"

        # Sleep (reconcile with list fallback; attributed to wake civil date)
        sleep_by_day: dict[date, list[dict[str, Any]]] = {}
        sleep_filters = [
            closed_open_filter("sleep.interval.civil_end_time", start, end_exclusive, with_time=False)
        ]
        pts, err = self._try_list("sleep", sleep_filters, reconcile=True, page_size=25)
        if err:
            pts2, err2 = self._try_list("sleep", sleep_filters, reconcile=False, page_size=25)
            if err2:
                errors["sleep"] = err
            else:
                pts, err = pts2, None
        if not err:
            for p in pts:
                session = p.get("sleep")
                if not isinstance(session, dict):
                    continue
                summary = _summarize_sleep(session, self.tz)
                end = summary.get("end")
                try:
                    d = date.fromisoformat(end[:10]) if end else None
                except ValueError:
                    d = None
                if d is not None and start <= d <= end_inclusive:
                    sleep_by_day.setdefault(d, []).append(summary)

        # Resting HR
        rhr_by_day: dict[date, dict[str, Any]] = {}
        rhr_filters = [
            closed_open_filter("daily_resting_heart_rate.date", start, end_exclusive),
            closed_open_filter("dailyRestingHeartRate.date", start, end_exclusive),
        ]
        pts, err = self._try_list("daily-resting-heart-rate", rhr_filters, reconcile=True)
        if err:
            errors["daily-resting-heart-rate"] = err
        else:
            for p in pts:
                rec = p.get("dailyRestingHeartRate")
                if not isinstance(rec, dict):
                    continue
                d = civil_date(rec.get("date"))
                if d is not None and start <= d <= end_inclusive:
                    rhr_by_day[d] = {
                        "bpm": _to_int(rec.get("beatsPerMinute")),
                        "calculation_method": (
                            rec.get("dailyRestingHeartRateMetadata") or {}
                        ).get("calculationMethod"),
                    }

        # HRV
        hrv_by_day: dict[date, dict[str, Any]] = {}
        hrv_filters = [
            closed_open_filter("daily_heart_rate_variability.date", start, end_exclusive),
            closed_open_filter("dailyHeartRateVariability.date", start, end_exclusive),
        ]
        pts, err = self._try_list("daily-heart-rate-variability", hrv_filters, reconcile=True)
        if err:
            errors["daily-heart-rate-variability"] = err
        else:
            for p in pts:
                rec = p.get("dailyHeartRateVariability")
                if not isinstance(rec, dict):
                    continue
                d = civil_date(rec.get("date"))
                if d is not None and start <= d <= end_inclusive:
                    hrv_by_day[d] = {
                        "rmssd_ms": _to_float(rec.get("averageHeartRateVariabilityMilliseconds")),
                        "non_rem_hr_bpm": _to_int(rec.get("nonRemHeartRateBeatsPerMinute")),
                        "entropy": _to_float(rec.get("entropy")),
                        "deep_sleep_rmssd_ms": _to_float(
                            rec.get("deepSleepRootMeanSquareOfSuccessiveDifferencesMilliseconds")
                        ),
                    }

        # Weight
        weight_by_day: dict[date, list[dict[str, Any]]] = {}
        weight_filters = [
            closed_open_filter("weight.sample_time.civil_time", start, end_exclusive, with_time=True),
            closed_open_filter("weight.sample_time.civil_time", start, end_exclusive, with_time=False),
        ]
        pts, err = self._try_list("weight", weight_filters, reconcile=True)
        if err:
            errors["weight"] = err
        else:
            for p in pts:
                rec = p.get("weight")
                if not isinstance(rec, dict):
                    continue
                d = _sample_civil_date(rec, self.tz)
                if d is not None and start <= d <= end_inclusive:
                    grams = _to_float(rec.get("weightGrams"))
                    weight_by_day.setdefault(d, []).append(
                        {
                            "time": _sample_civil_datetime(rec, self.tz),
                            "grams": grams,
                            "kg": round(grams / 1000.0, 2) if grams is not None else None,
                            "lbs": round(grams_to_lbs(grams), 1) if grams is not None else None,
                            "notes": rec.get("notes"),
                        }
                    )

        # Body fat
        fat_by_day: dict[date, list[dict[str, Any]]] = {}
        fat_filters = [
            closed_open_filter("body_fat.sample_time.civil_time", start, end_exclusive, with_time=True),
            closed_open_filter("body_fat.sample_time.civil_time", start, end_exclusive, with_time=False),
        ]
        pts, err = self._try_list("body-fat", fat_filters, reconcile=True)
        if err:
            errors["body-fat"] = err
        else:
            for p in pts:
                rec = p.get("bodyFat")
                if not isinstance(rec, dict):
                    continue
                d = _sample_civil_date(rec, self.tz)
                if d is not None and start <= d <= end_inclusive:
                    fat_by_day.setdefault(d, []).append(
                        {
                            "time": _sample_civil_datetime(rec, self.tz),
                            "percentage": _to_float(rec.get("percentage")),
                        }
                    )

        # Exercises
        ex_by_day: dict[date, list[dict[str, Any]]] = {}
        ex_filters = [
            closed_open_filter("exercise.interval.civil_start_time", start, end_exclusive, with_time=False)
        ]
        pts, err = self._try_list("exercise", ex_filters, reconcile=True, page_size=25)
        if err:
            errors["exercise"] = err
        else:
            for p in pts:
                rec = p.get("exercise")
                if not isinstance(rec, dict):
                    continue
                summary = _summarize_exercise(rec, self.tz)
                st = summary.get("start")
                try:
                    d = date.fromisoformat(st[:10]) if st else None
                except ValueError:
                    d = None
                if d is not None and start <= d <= end_inclusive:
                    ex_by_day.setdefault(d, []).append(summary)

        # Evening heart rate (18:00-24:00 local hourly rollup)
        evening_by_day: dict[date, dict[str, Any]] = {}
        start_local = datetime(start.year, start.month, start.day, 18, 0, 0, tzinfo=self.tz)
        end_local = datetime(
            end_exclusive.year, end_exclusive.month, end_exclusive.day, 0, 0, 0, tzinfo=self.tz
        )
        try:
            pts = self.rollup("heart-rate", start_local, end_local, "3600s")
            buckets_by_day: dict[date, list[dict[str, Any]]] = {}
            for p in pts:
                hr = p.get("heartRate") or {}
                avg = _to_float(hr.get("beatsPerMinuteAvg"))
                mx = _to_float(hr.get("beatsPerMinuteMax"))
                mn = _to_float(hr.get("beatsPerMinuteMin"))
                if avg is None and mx is None and mn is None:
                    continue
                st = p.get("startTime")
                if not st:
                    continue
                local = local_from_physical(st, None, self.tz)
                if local is None or local.hour < 18:
                    continue
                d = local.date()
                if start <= d <= end_inclusive:
                    buckets_by_day.setdefault(d, []).append(
                        {
                            "hour_start": local.strftime("%Y-%m-%dT%H:%M:%S"),
                            "avg_bpm": round(avg, 1) if avg is not None else None,
                            "min_bpm": round(mn, 1) if mn is not None else None,
                            "max_bpm": round(mx, 1) if mx is not None else None,
                        }
                    )
            for d, buckets in buckets_by_day.items():
                buckets.sort(key=lambda b: b["hour_start"])
                avgs = [b["avg_bpm"] for b in buckets if b.get("avg_bpm") is not None]
                maxes = [b["max_bpm"] for b in buckets if b.get("max_bpm") is not None]
                evening_by_day[d] = {
                    "avg_bpm": round(sum(avgs) / len(avgs), 1) if avgs else None,
                    "max_bpm": max(maxes) if maxes else None,
                    "hourly": buckets,
                }
        except ApiError as e:
            errors["heart-rate"] = f"HTTP {e.status}: {e.body}"

        days_out: list[dict[str, Any]] = []
        cur = start
        while cur <= end_inclusive:
            sessions = sorted(sleep_by_day.get(cur) or [], key=lambda s: s.get("start") or "")
            w_logs = sorted(weight_by_day.get(cur) or [], key=lambda w: w.get("time") or "")
            bf_logs = sorted(fat_by_day.get(cur) or [], key=lambda w: w.get("time") or "")
            days_out.append(
                {
                    "date": cur.isoformat(),
                    "timezone": self.tz_name,
                    "sleep": _pick_main_sleep(sessions),
                    "sleep_sessions": sessions,
                    "steps": steps_by_day.get(cur),
                    "active_zone_minutes": azm_by_day.get(cur),
                    "total_calories_kcal": (
                        round(cal_by_day[cur], 1)
                        if cal_by_day.get(cur) is not None
                        else None
                    ),
                    "resting_heart_rate": rhr_by_day.get(cur),
                    "daily_hrv": hrv_by_day.get(cur),
                    "evening_heart_rate": evening_by_day.get(cur),
                    "weight": {**w_logs[-1], "logs": w_logs} if w_logs else None,
                    "body_fat": {**bf_logs[-1], "logs": bf_logs} if bf_logs else None,
                    "exercises": sorted(
                        ex_by_day.get(cur) or [], key=lambda e: e.get("start") or ""
                    ),
                }
            )
            cur += timedelta(days=1)

        return days_out, errors
