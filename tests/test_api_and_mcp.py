"""End-to-end tests for FITstack REST API, Streamable HTTP MCP, Web UI, Funnel guard, scheduler, and migration."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from fitstack.config import Settings
from fitstack.db import Database
from fitstack.scheduler import DailyScheduler
from fitstack.server import FitStackHTTPServer
from fitstack.service import FitStackService
from scripts.migrate_legacy import migrate


class _MockGoogleClient:
    """In-memory Google Health stub verifying duplicate checks, creatine skip, and batchDelete."""

    def __init__(self) -> None:
        self.logged_meals: list[dict] = []
        self.logged_weights: list[dict] = []
        self.deleted_names: list[str] = []
        self.remote_nutrition: list[dict] = []

    def is_configured(self) -> bool:
        return True

    def list_nutrition_logs(self, start: date, end_inclusive: date) -> list[dict]:
        return list(self.remote_nutrition)

    def log_meal(self, **kwargs) -> dict:
        idx = len(self.logged_meals) + 1
        rname = f"users/me/dataTypes/nutrition-log/dataPoints/mock-{idx}"
        self.logged_meals.append({**kwargs, "resource_name": rname})
        return {"resource_name": rname, "meal_type": kwargs.get("meal_type") or "SNACK"}

    def batch_delete_nutrition(self, names: list[str]) -> dict:
        self.deleted_names.extend(names)
        return {"deleted": len(names)}

    def log_weight(self, **kwargs) -> dict:
        rname = f"users/me/dataTypes/weight/dataPoints/w-{len(self.logged_weights) + 1}"
        self.logged_weights.append({**kwargs, "resource_name": rname})
        return {"resource_name": rname}

    def pull_days(self, start: date, end_inclusive: date):
        return (
            [
                {
                    "date": start.isoformat(),
                    "timezone": "America/New_York",
                    "sleep": None,
                    "sleep_sessions": [],
                    "steps": 8500,
                    "active_zone_minutes": {"fat_burn": 40, "cardio": 12, "peak": 0, "total": 52},
                    "total_calories_kcal": 2550.0,
                    "resting_heart_rate": {"bpm": 54, "calculation_method": "WITH_SLEEP"},
                    "daily_hrv": {"rmssd_ms": 48.0},
                    "evening_heart_rate": None,
                    "weight": None,
                    "body_fat": None,
                    "exercises": [],
                },
                {
                    "date": end_inclusive.isoformat(),
                    "timezone": "America/New_York",
                    "sleep": {
                        "start": f"{start.isoformat()}T21:45:00",
                        "end": f"{end_inclusive.isoformat()}T05:15:00",
                        "minutes_asleep": 425,
                        "minutes_awake": 25,
                    },
                    "sleep_sessions": [],
                    "steps": 1200,
                    "active_zone_minutes": None,
                    "total_calories_kcal": None,
                    "resting_heart_rate": None,
                    "daily_hrv": None,
                    "evening_heart_rate": None,
                    "weight": None,
                    "body_fat": None,
                    "exercises": [],
                },
            ],
            {},
        )


class ApiMcpWebIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.settings = Settings(
            host="127.0.0.1",
            port=0,
            timezone_name="America/New_York",
            data_dir=root,
            db_path=root / "fitstack.db",
            backup_dir=root / "backups",
            api_token="test-secret-token",
            google_client_id="",
            google_client_secret="",
            tokens_path=root / "tokens.json",
            client_id_path=root / "client_id.txt",
            scheduler_enabled=False,
            morning_check_time="08:00",
            eod_wrapup_time="20:00",
            backup_time="03:00",
            backup_keep_days=7,
            morning_webhook_url="",
            morning_webhook_secret="",
            eod_webhook_url="",
            eod_webhook_secret="",
            block_ui_on_funnel=True,
        )
        self.db = Database(self.settings.db_path)
        self.mock_gh = _MockGoogleClient()
        self.service = FitStackService(self.db, self.settings, google_client=self.mock_gh)
        self.httpd = FitStackHTTPServer(("127.0.0.1", 0), self.service, self.settings)
        self.port = self.httpd.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.tmp.cleanup()

    def _req(
        self,
        method: str,
        path: str,
        *,
        body: dict | None = None,
        token: str | None = "test-secret-token",
        headers: dict[str, str] | None = None,
    ) -> tuple[int, str]:
        hdrs = dict(headers or {})
        if token:
            hdrs["Authorization"] = f"Bearer {token}"
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        req = urllib.request.Request(f"{self.base_url}{path}", data=data, method=method, headers=hdrs)
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, resp.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8")

    def test_auth_and_tailscale_funnel_guard(self) -> None:
        # Healthz is public
        status, text = self._req("GET", "/healthz", token=None)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(text)["service"], "FITstack")

        # API rejects missing/wrong bearer token
        status, _ = self._req("GET", "/api/goals", token=None)
        self.assertEqual(status, 401)
        status, _ = self._req("GET", "/api/goals", token="wrong-token")
        self.assertEqual(status, 401)

        # Kitchen Picks and Dashboard work on LAN (no Funnel header)
        status, html_kp = self._req("GET", "/", token=None)
        self.assertEqual(status, 200)
        self.assertIn("Kitchen Picks", html_kp)
        self.assertIn("Gluten-Free", html_kp)
        self.assertIn("Grocery Picker", html_kp)

        status, html_dash = self._req("GET", "/dashboard", token=None)
        self.assertEqual(status, 200)
        self.assertIn("Personal Health Dashboard", html_dash)
        self.assertIn("Creatine", html_dash)

        # Funnel header blocks UI with 403 while allowing authenticated API
        status, _ = self._req("GET", "/", token=None, headers={"Tailscale-Funnel-Request": "?1"})
        self.assertEqual(status, 403)
        status, _ = self._req("GET", "/dashboard", token=None, headers={"Tailscale-Funnel-Request": "?1"})
        self.assertEqual(status, 403)
        status, _ = self._req("GET", "/api/goals", headers={"Tailscale-Funnel-Request": "?1"})
        self.assertEqual(status, 200)

    def test_idempotent_meals_creatine_skip_sync_and_post_sync_guard(self) -> None:
        # Log meal twice with same idempotency_key
        meal_payload = {
            "date": "2026-12-06",
            "time": "08:00",
            "name": "Whey protein",
            "calories": 150,
            "protein_g": 30,
            "fat_g": 2,
            "carbs_g": 5,
            "fiber_g": 1,
            "idempotency_key": "uuid-whey-1",
        }
        s1, b1 = self._req("POST", "/api/meals", body=meal_payload)
        self.assertEqual(s1, 201)
        s2, b2 = self._req("POST", "/api/meals", body=meal_payload)
        self.assertEqual(s2, 200)
        self.assertEqual(json.loads(b1)["meal"]["id"], json.loads(b2)["meal"]["id"])
        self.assertFalse(json.loads(b2)["created"])
        meal_id = json.loads(b1)["meal"]["id"]

        # Log creatine -> logged AND synced to Google Health by default
        sc, bc = self._req(
            "POST",
            "/api/meals",
            body={
                "date": "2026-12-06",
                "time": "08:05",
                "name": "Creatine 5g",
                "calories": 0,
                "protein_g": 0,
                "fat_g": 0,
                "carbs_g": 0,
                "idempotency_key": "uuid-creatine-1",
            },
        )
        self.assertEqual(sc, 201)
        creatine = json.loads(bc)["meal"]
        self.assertFalse(creatine["skip_google_health"])
        self.assertEqual(creatine["sync_status"], "pending")

        # Explicit skip_google_health=True still skips when requested
        ss, bs = self._req(
            "POST",
            "/api/meals",
            body={
                "date": "2026-12-06",
                "time": "08:06",
                "name": "Local note item",
                "calories": 0,
                "protein_g": 0,
                "fat_g": 0,
                "carbs_g": 0,
                "skip_google_health": True,
                "idempotency_key": "uuid-skip-1",
            },
        )
        self.assertEqual(ss, 201)
        self.assertEqual(json.loads(bs)["meal"]["sync_status"], "skipped")

        # Backfilling with already_synced=True stores as synced without pushing to Google Health
        sh, bh = self._req(
            "POST",
            "/api/meals",
            body={
                "date": "2026-12-01",
                "time": "12:00",
                "name": "Historical lunch",
                "calories": 500,
                "protein_g": 45,
                "fat_g": 15,
                "carbs_g": 40,
                "fiber_g": 8,
                "already_synced": True,
                "idempotency_key": "uuid-hist-1",
            },
        )
        self.assertEqual(sh, 201)
        self.assertEqual(json.loads(bh)["meal"]["sync_status"], "synced")

        # Edit before sync succeeds
        sp, bp = self._req("PATCH", f"/api/meals/{meal_id}", body={"calories": 160, "fiber_g": 2})
        self.assertEqual(sp, 200)
        self.assertEqual(json.loads(bp)["meal"]["calories"], 160.0)
        self.assertEqual(json.loads(bp)["daily_totals"]["net_carbs_g"], 3.0)

        # Run daily check for 2026-12-06 -> pushes whey + creatine (skips explicit local-only item)
        sd, bd = self._req("POST", "/api/daily-check", body={"date": "2026-12-06"})
        self.assertEqual(sd, 200)
        dc = json.loads(bd)
        self.assertEqual(len(self.mock_gh.logged_meals), 2)
        self.assertEqual(self.mock_gh.logged_meals[0]["name"], "Whey protein")
        self.assertEqual(self.mock_gh.logged_meals[0]["fiber_g"], 2.0)
        self.assertEqual(self.mock_gh.logged_meals[1]["name"], "Creatine 5g")
        self.assertIn("Yesterday:", dc["grade_strip"])
        # Confirm get_day hides wake-date sleep quirk (Dec 6 night lives on Dec 7 in Google Health)
        sday, bday = self._req("GET", "/api/days/2026-12-06")
        self.assertEqual(sday, 200)
        self.assertEqual(json.loads(bday)["sleep"]["minutes_asleep"], 425)

        # Running daily check a second time must NOT duplicate in Google Health
        self._req("POST", "/api/daily-check", body={"date": "2026-12-06"})
        self.assertEqual(len(self.mock_gh.logged_meals), 2)

        # Mutating a synced meal without sync_recreate returns 409 Conflict
        s_conf, _ = self._req("PATCH", f"/api/meals/{meal_id}", body={"calories": 180})
        self.assertEqual(s_conf, 409)

        # Mutating with sync_recreate=True calls batchDelete + recreates
        s_rec, _ = self._req(
            "PATCH", f"/api/meals/{meal_id}", body={"calories": 180, "sync_recreate": True}
        )
        self.assertEqual(s_rec, 200)
        self.assertEqual(len(self.mock_gh.deleted_names), 1)
        self.assertEqual(len(self.mock_gh.logged_meals), 3)

    def test_mcp_streamable_http_protocol_and_tools(self) -> None:
        # 1. initialize
        s, b = self._req(
            "POST",
            "/mcp",
            body={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-03-26", "capabilities": {}},
            },
        )
        self.assertEqual(s, 200)
        init = json.loads(b)["result"]
        self.assertEqual(init["serverInfo"]["name"], "FITstack")

        # 2. notifications/initialized -> 202 Accepted
        s, _ = self._req(
            "POST",
            "/mcp",
            body={"jsonrpc": "2.0", "method": "notifications/initialized"},
        )
        self.assertEqual(s, 202)

        # 3. tools/list
        s, b = self._req(
            "POST",
            "/mcp",
            body={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        )
        self.assertEqual(s, 200)
        tool_names = {t["name"] for t in json.loads(b)["result"]["tools"]}
        self.assertIn("log_meal", tool_names)
        self.assertIn("log_workout", tool_names)
        self.assertIn("get_eod_summary", tool_names)
        self.assertIn("update_kitchen_picks", tool_names)

        # 4. tools/call -> log_workout + write_journal + get_eod_summary
        s, b = self._req(
            "POST",
            "/mcp",
            body={
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "log_workout",
                    "arguments": {
                        "date": "2026-12-07",
                        "workout": "Upper A",
                        "sets": [
                            {"exercise": "bench press", "set": "1-3", "weight": "135", "reps": "8"},
                        ],
                    },
                },
            },
        )
        self.assertEqual(s, 200)
        res = json.loads(b)["result"]
        self.assertFalse(res["isError"])
        self.assertEqual(res["structuredContent"]["workout"], "Upper A")

        # Write a private journal entry and verify it NEVER leaks into Kitchen Picks HTML
        self._req(
            "POST",
            "/api/journal",
            body={"date": "2026-12-07", "kind": "coaching", "body": "PRIVATE_COACHING_SECRET_42"},
        )
        _, kp_html = self._req("GET", "/", token=None)
        self.assertNotIn("PRIVATE_COACHING_SECRET_42", kp_html)

        # EOD summary reports missing items
        s, b = self._req(
            "POST",
            "/mcp",
            body={
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "get_eod_summary", "arguments": {"date": "2026-12-07"}},
            },
        )
        eod = json.loads(b)["result"]["structuredContent"]
        self.assertTrue(any("Creatine" in m for m in eod["possible_missing_items"]))

    def test_grok_qa_fixes_weight_skip_gluten_guard_and_blank_set(self) -> None:
        # 1. log_weight with skip_google_health=True and already_synced=True never calls Google Health
        before = len(self.mock_gh.logged_weights)
        s1, b1 = self._req(
            "POST",
            "/api/weights",
            body={"date": "2026-12-06", "time": "09:50", "lbs": 175.0, "already_synced": True},
        )
        self.assertEqual(s1, 201)
        self.assertEqual(json.loads(b1)["weight"]["sync_status"], "synced")
        s2, b2 = self._req(
            "POST",
            "/api/weights",
            body={"date": "2026-12-07", "time": "09:00", "lbs": 174.8, "skip_google_health": True},
        )
        self.assertEqual(s2, 201)
        self.assertEqual(json.loads(b2)["weight"]["sync_status"], "skipped")
        self.assertEqual(len(self.mock_gh.logged_weights), before)

        # 2. Gluten-free guardrail blocks plain 'panko' but allows 'GF panko'
        base_picks = {
            "title": "Kitchen Picks",
            "actions": [
                {"do": "Hit protein target"},
                {"do": "Add fiber at lunch"},
                {"do": "Wrap up dinner by 8 PM"},
            ],
            "dinner_ideas": {
                "items": [{"name": "Baked salmon", "notes": "Top with panko and herbs"}]
            },
        }
        sb, bb = self._req("PUT", "/api/kitchen-picks", body=base_picks)
        self.assertEqual(sb, 400)
        self.assertIn("panko", bb.lower())

        base_picks["dinner_ideas"]["items"][0]["notes"] = "Top with GF panko and herbs"
        sg, _ = self._req("PUT", "/api/kitchen-picks", body=base_picks)
        self.assertEqual(sg, 200)

        # 3. Blank set on lift stays blank (not replaced by list position)
        sw, bw = self._req(
            "POST",
            "/api/workouts",
            body={
                "date": "2026-12-07",
                "workout": "Upper A",
                "sets": [
                    {"exercise": "bench press", "set": "1", "weight": "135", "reps": "8"},
                    {"exercise": "warmup note", "set": "", "weight": "", "reps": "", "notes": "shoulder mobility"},
                ],
            },
        )
        self.assertEqual(sw, 201)
        entries = json.loads(bw)["entries"]
        self.assertEqual(entries[0]["set_label"], "1")
        self.assertEqual(entries[1]["set_label"], "")

    def test_scheduler_fires_once_per_day_and_creates_backup(self) -> None:
        sched = DailyScheduler(self.service, self.settings)
        tz = ZoneInfo("America/New_York")
        t_am = datetime(2026, 12, 7, 8, 0, tzinfo=tz)
        self.assertEqual(sched.tick(t_am), ["morning"])
        self.assertEqual(sched.tick(t_am), [])  # idempotent within same day

        t_eod = datetime(2026, 12, 7, 20, 0, tzinfo=tz)
        self.assertEqual(sched.tick(t_eod), ["eod"])

        t_bk = datetime(2026, 12, 7, 3, 0, tzinfo=tz)
        self.assertEqual(sched.tick(t_bk), ["backup"])
        backups = list(self.settings.backup_dir.glob("fitstack-*.db.gz"))
        self.assertEqual(len(backups), 1)

    def test_list_pending_sync_includes_schedule_hint(self) -> None:
        s, b = self._req("GET", "/api/sync/pending")
        self.assertEqual(s, 200)
        data = json.loads(b)
        self.assertIn("meals", data)
        self.assertIn("weights", data)
        self.assertEqual(data["scheduled_sync_time"], "08:00 America/New_York")
        self.assertFalse(data["scheduler_enabled"])
        self.assertIsNone(data["next_scheduled_sync"])
        self.assertIn("run_daily_check", data["note"])

        # Verify next_scheduled_sync calculation when scheduler is enabled
        enabled_settings = Settings(
            **{**self.settings.__dict__, "scheduler_enabled": True, "morning_check_time": "07:15"}
        )
        svc = FitStackService(self.db, enabled_settings, google_client=self.mock_gh)
        tz = ZoneInfo("America/New_York")
        before = datetime(2026, 12, 8, 6, 40, tzinfo=tz)
        after = datetime(2026, 12, 8, 7, 20, tzinfo=tz)
        self.assertEqual(svc._next_scheduled_sync_iso(before), "2026-12-08T07:15:00-05:00")
        self.assertEqual(svc._next_scheduled_sync_iso(after), "2026-12-09T07:15:00-05:00")
        pending = svc.list_pending_sync()
        self.assertTrue(pending["scheduler_enabled"])
        self.assertEqual(pending["scheduled_sync_time"], "07:15 America/New_York")
        self.assertIn("07:15 America/New_York", pending["note"])

    def test_dashboard_renders_upgraded_charts_recovery_and_food_tabs(self) -> None:
        today = self.service.today_local()
        for offset, (hrv, rhr, steps, cals_burn, bed_hr) in enumerate(
            [
                (40.0, 60.0, 5200, 2300, 22),
                (45.0, 58.0, 7100, 2500, 21),
                (52.0, 56.0, 8400, 2650, 21),
                (48.0, 57.0, 6400, 2400, 23),
            ]
        ):
            d = today - timedelta(days=3 - offset)
            d_str = d.isoformat()
            nxt_str = (d + timedelta(days=1)).isoformat()
            self.db.upsert_daily_health(
                {
                    "date": d_str,
                    "steps": steps,
                    "total_calories_kcal": cals_burn,
                    "resting_heart_rate": {"bpm": rhr},
                    "daily_hrv": {"rmssd_ms": hrv},
                    "sleep": {
                        "start": f"{(d - timedelta(days=1)).isoformat()}T{bed_hr:02d}:30:00-05:00",
                        "minutes_asleep": 430,
                        "minutes_awake": 18,
                    },
                }
            )
            if offset == 3:
                self.db.upsert_daily_health(
                    {
                        "date": nxt_str,
                        "sleep": {
                            "start": f"{d_str}T21:45:00-05:00",
                            "minutes_asleep": 440,
                            "minutes_awake": 15,
                        },
                    }
                )
        yday = (today - timedelta(days=1)).isoformat()
        self._req(
            "POST",
            "/api/meals",
            body={
                "date": yday,
                "time": "12:00",
                "name": "Yesterday chicken bowl",
                "calories": 650,
                "protein_g": 55,
                "fat_g": 18,
                "carbs_g": 60,
                "fiber_g": 12,
                "idempotency_key": "dash-yday-1",
            },
        )
        status, html_dash = self._req("GET", "/dashboard?days=14", token=None)
        self.assertEqual(status, 200)
        self.assertIn("Heart Rate Variability", html_dash)
        self.assertNotIn("ms RMSSD", html_dash)
        self.assertIn("Higher = better recovery", html_dash)
        self.assertIn("Lower = better recovery", html_dash)
        self.assertIn("Daily Calories", html_dash)
        self.assertIn("readout-hrv", html_dash)
        self.assertIn("readout-rhr", html_dash)
        self.assertIn("avg 46", html_dash)
        self.assertIn("switchFoodDay('yesterday')", html_dash)
        self.assertIn("Yesterday chicken bowl", html_dash)
        self.assertIn("Avg bed", html_dash)

    def test_legacy_migration_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as src_tmp:
            src = Path(src_tmp)
            (src / "workouts").mkdir()
            (src / "data").mkdir()
            (src / "kitchen").mkdir()
            (src / "meals.csv").write_text(
                "date,time,name,calories,protein_g,fat_g,carbs_g,sugar_g,notes\n"
                "2026-12-05,10:00,McDonald's hash brown,140,1,8,15,,fiber=1g\n"
                "2026-12-05,08:00,Creatine 5g,0,0,0,0,,\n"
                "2026-12-05,,TOTAL,140,1,8,15,,fiber ~1 g\n",
                encoding="utf-8",
            )
            (src / "weight.csv").write_text(
                "date,time,lbs,notes\n2026-12-06,09:50,175.0,Sunday morning\n",
                encoding="utf-8",
            )
            (src / "workouts" / "log.csv").write_text(
                "date,workout,exercise,set,weight,reps,notes\n"
                "2026-12-01,Upper A,bench press,1,115,8,good\n",
                encoding="utf-8",
            )
            target_db = Path(self.tmp.name) / "migrated.db"
            c1 = migrate(src, target_db, mark_meals_synced_before="2026-12-07")
            self.assertEqual(c1["meals"], 2)  # TOTAL row skipped!
            self.assertEqual(c1["weights"], 1)
            self.assertEqual(c1["workouts"], 1)

            # Second run inserts zero duplicates
            c2 = migrate(src, target_db, mark_meals_synced_before="2026-12-07")
            self.assertEqual(c2["meals"], 0)
            self.assertEqual(c2["weights"], 0)
            self.assertEqual(c2["workouts"], 0)

            mdb = Database(target_db)
            meals = mdb.list_meals(day="2026-12-05")
            by_name = {m["name"]: m for m in meals}
            self.assertEqual(by_name["McDonald's hash brown"]["fiber_g"], 1.0)
            self.assertEqual(by_name["McDonald's hash brown"]["sync_status"], "synced")
            self.assertEqual(by_name["Creatine 5g"]["sync_status"], "synced")


if __name__ == "__main__":
    unittest.main()
