"""Unit tests for Google Health API v4 client (fiber/sugar, list, batchDelete, redaction, tokens)."""

from __future__ import annotations

import io
import json
import os
import stat
import tempfile
import time
import unittest
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from fitstack.google_health import (
    NUTRITION_WRITE_SCOPE,
    WEIGHT_WRITE_SCOPE,
    GoogleHealthClient,
    build_nutrition_payload,
    redact,
    save_tokens,
)

TZ = ZoneInfo("America/New_York")


class _FakeResponse:
    def __init__(self, payload: dict):
        self._buf = io.BytesIO(json.dumps(payload).encode("utf-8"))
        self.status = 200

    def read(self) -> bytes:
        return self._buf.read()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class GoogleHealthTests(unittest.TestCase):
    def test_build_nutrition_payload_includes_fiber_and_sugar(self) -> None:
        dt = datetime(2026, 12, 6, 12, 30, tzinfo=TZ)
        body = build_nutrition_payload(
            name="Chicken & beans",
            local_dt=dt,
            calories=620,
            protein_g=52,
            fat_g=16,
            carbs_g=64,
            fiber_g=14,
            sugar_g=4,
        )
        nl = body["nutritionLog"]
        self.assertEqual(nl["mealType"], "LUNCH")
        self.assertEqual(nl["energy"]["kcal"], 620.0)
        nutrients = {n["nutrient"]: n["quantity"]["grams"] for n in nl["nutrients"]}
        self.assertEqual(nutrients["PROTEIN"], 52.0)
        self.assertEqual(nutrients["DIETARY_FIBER"], 14.0)
        self.assertEqual(nutrients["SUGAR"], 4.0)

    def test_redact_strips_tokens_and_secrets(self) -> None:
        raw = (
            'Authorization: Bearer ya29.abcdefghijklmnopqrstuvwx '
            'refresh_token=1//abcdefghijklmnopqrstuvwx '
            '"client_secret": "super-secret-val"'
        )
        cleaned = redact(raw)
        self.assertNotIn("ya29.", cleaned)
        self.assertNotIn("1//", cleaned)
        self.assertNotIn("super-secret-val", cleaned)
        self.assertIn("[redacted]", cleaned)

    def test_save_tokens_permissions_and_backup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "tokens.json"
            save_tokens(p, {"access_token": "old"}, backup=False)
            self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o600)
            save_tokens(p, {"access_token": "new"}, backup=True)
            bak = Path(tmp) / "tokens.bak.json"
            self.assertTrue(bak.exists())
            self.assertEqual(stat.S_IMODE(os.stat(bak).st_mode), 0o600)
            self.assertEqual(json.loads(bak.read_text())["access_token"], "old")
            self.assertEqual(json.loads(p.read_text())["access_token"], "new")

    def test_list_nutrition_uses_plain_list_and_batch_delete_posts_names(self) -> None:
        calls: list[tuple[str, str, dict | None]] = []

        def fake_opener(req, timeout=60):
            body = json.loads(req.data.decode()) if req.data else None
            calls.append((req.get_method(), req.full_url, body))
            if "nutrition-log/dataPoints:batchDelete" in req.full_url:
                return _FakeResponse({})
            if "nutrition-log/dataPoints" in req.full_url and req.get_method() == "GET":
                return _FakeResponse(
                    {
                        "dataPoints": [
                            {
                                "name": "users/me/dataTypes/nutrition-log/dataPoints/dp-123",
                                "nutritionLog": {
                                    "foodDisplayName": "Whey shake",
                                    "mealType": "BREAKFAST",
                                    "interval": {
                                        "civilStartTime": {
                                            "date": {"year": 2026, "month": 12, "day": 6},
                                            "time": {"hours": 7, "minutes": 30, "seconds": 0},
                                        }
                                    },
                                    "energy": {"kcal": 150},
                                    "totalCarbohydrate": {"grams": 5},
                                    "totalFat": {"grams": 2},
                                    "nutrients": [
                                        {"nutrient": "PROTEIN", "quantity": {"grams": 30}},
                                        {"nutrient": "DIETARY_FIBER", "quantity": {"grams": 2}},
                                    ],
                                },
                            }
                        ]
                    }
                )
            return _FakeResponse({})

        with tempfile.TemporaryDirectory() as tmp:
            tokens_path = Path(tmp) / "tokens.json"
            save_tokens(
                tokens_path,
                {
                    "access_token": "valid-access-token",
                    "refresh_token": "valid-refresh-token",
                    "expires_in": 3600,
                    "obtained_at": int(time.time()),
                    "scope": f"{NUTRITION_WRITE_SCOPE} {WEIGHT_WRITE_SCOPE}",
                },
            )
            client = GoogleHealthClient(
                tokens_path=tokens_path,
                client_id="cid",
                client_secret="csec",
                opener=fake_opener,
            )
            logs = client.list_nutrition_logs(date(2026, 12, 6), date(2026, 12, 6))
            self.assertEqual(len(logs), 1)
            self.assertEqual(
                logs[0]["resource_name"], "users/me/dataTypes/nutrition-log/dataPoints/dp-123"
            )
            self.assertEqual(logs[0]["fiber_g"], 2.0)
            # Confirm plain list endpoint (NOT :reconcile) was called
            self.assertNotIn(":reconcile", calls[0][1])

            client.batch_delete_nutrition([logs[0]["resource_name"]])
            self.assertEqual(calls[-1][0], "POST")
            self.assertIn(":batchDelete", calls[-1][1])
            self.assertEqual(
                calls[-1][2],
                {"names": ["users/me/dataTypes/nutrition-log/dataPoints/dp-123"]},
            )


if __name__ == "__main__":
    unittest.main()
