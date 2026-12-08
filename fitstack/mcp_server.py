"""Streamable HTTP MCP server wrapping FitStackService (zero external dependencies)."""

from __future__ import annotations

import json
from typing import Any

from fitstack import __version__
from fitstack.service import ConflictError, FitStackService, NotFoundError, ValidationError

SUPPORTED_PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")

MCP_TOOLS: list[dict[str, Any]] = [
    {
        "name": "log_meal",
        "description": (
            "Log a meal or supplement immediately to FITstack with first-class fiber_g and optional sugar_g. "
            "Pass a client-generated idempotency_key (UUID) on every call to prevent duplicates. "
            "All entries sync to Google Health unless skip_google_health=true is explicitly passed."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "date": {"type": "string", "description": "YYYY-MM-DD (defaults to today ET)"},
                "time": {"type": "string", "description": "HH:MM in local time"},
                "name": {"type": "string", "description": "Food display name"},
                "calories": {"type": "number"},
                "protein_g": {"type": "number"},
                "fat_g": {"type": "number"},
                "carbs_g": {"type": "number"},
                "fiber_g": {"type": "number", "default": 0},
                "sugar_g": {"type": "number"},
                "meal_type": {
                    "type": "string",
                    "description": "BREAKFAST, LUNCH, DINNER, SNACK, etc. (inferred if omitted)",
                },
                "notes": {"type": "string"},
                "skip_google_health": {"type": "boolean", "default": False},
                "already_synced": {
                    "type": "boolean",
                    "default": False,
                    "description": "Set true when backfilling historical meals already present in Google Health so FITstack never re-pushes them.",
                },
                "idempotency_key": {"type": "string", "description": "Unique client UUID"},
            },
            "required": ["name", "calories", "protein_g", "fat_g", "carbs_g"],
        },
    },
    {
        "name": "correct_meal",
        "description": (
            "Update a previously logged meal by id. Allowed freely while pending sync. "
            "If already synced to Google Health, pass sync_recreate=true to batchDelete and recreate."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "meal_id": {"type": "string"},
                "date": {"type": "string"},
                "time": {"type": "string"},
                "name": {"type": "string"},
                "calories": {"type": "number"},
                "protein_g": {"type": "number"},
                "fat_g": {"type": "number"},
                "carbs_g": {"type": "number"},
                "fiber_g": {"type": "number"},
                "sugar_g": {"type": "number"},
                "meal_type": {"type": "string"},
                "notes": {"type": "string"},
                "skip_google_health": {"type": "boolean"},
                "sync_recreate": {"type": "boolean", "default": False},
            },
            "required": ["meal_id"],
        },
    },
    {
        "name": "delete_meal",
        "description": (
            "Delete a meal by id. Allowed freely while pending sync. "
            "If already synced to Google Health, pass delete_from_google=true to call :batchDelete."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "meal_id": {"type": "string"},
                "delete_from_google": {"type": "boolean", "default": False},
            },
            "required": ["meal_id"],
        },
    },
    {
        "name": "log_weight",
        "description": "Log a Sunday morning weigh-in (lbs) and write through to Google Health.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "date": {"type": "string", "description": "YYYY-MM-DD"},
                "time": {"type": "string", "description": "HH:MM"},
                "lbs": {"type": "number"},
                "notes": {"type": "string"},
                "skip_google_health": {
                    "type": "boolean",
                    "default": False,
                    "description": "Set true to store locally only without pushing to Google Health.",
                },
                "already_synced": {
                    "type": "boolean",
                    "default": False,
                    "description": "Set true when backfilling historical weigh-ins already in Google Health.",
                },
                "idempotency_key": {"type": "string"},
            },
            "required": ["lbs"],
        },
    },
    {
        "name": "log_workout",
        "description": "Log strength/lift sets (single set or batch sets array) for Activity grading and progression tracking.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "date": {"type": "string", "description": "YYYY-MM-DD"},
                "workout": {"type": "string", "description": "Workout label, e.g. Upper A"},
                "exercise": {"type": "string"},
                "set": {"type": "string", "description": "Set number or range, e.g. 1 or 1-3"},
                "weight": {"type": "string", "description": "Load, e.g. 115, BW, 80lb band"},
                "reps": {"type": "string"},
                "notes": {"type": "string"},
                "sets": {
                    "type": "array",
                    "description": "Optional batch of set objects for one workout",
                    "items": {"type": "object"},
                },
                "idempotency_key": {"type": "string"},
            },
            "required": ["workout"],
        },
    },
    {
        "name": "get_workouts",
        "description": "Fetch recent lift logs (filterable by date range) to inform workout coaching.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "date": {"type": "string"},
                "start_date": {"type": "string"},
                "end_date": {"type": "string"},
                "limit": {"type": "integer", "default": 50},
            },
        },
    },
    {
        "name": "get_daily_totals",
        "description": "Get running daily totals (calories, protein, fat, carbs, fiber, net carbs, sugar) and meal list for a date.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "date": {"type": "string", "description": "YYYY-MM-DD (defaults to today ET)"},
            },
        },
    },
    {
        "name": "get_eod_summary",
        "description": "Get end-of-day macro progress vs targets plus likely missing items (creatine, coffee, dinner).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "date": {"type": "string", "description": "YYYY-MM-DD (defaults to today ET)"},
            },
        },
    },
    {
        "name": "get_day",
        "description": (
            "Get unified health snapshot for a civil date (sleep starting that evening, steps, AZM, "
            "calories burned, RHR, HRV, evening HR, exercises, weight, meals, workouts, grades)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "date": {"type": "string", "description": "YYYY-MM-DD (defaults to yesterday ET)"},
            },
        },
    },
    {
        "name": "get_goals",
        "description": "Fetch current grading targets, food quality rules, and coaching commitments.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "set_goals",
        "description": "Update grading targets, food quality rules, or coaching commitments.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "goals": {"type": "object", "description": "Goal fields to merge and save"},
            },
            "required": ["goals"],
        },
    },
    {
        "name": "get_kitchen_picks",
        "description": "Fetch current Kitchen Picks household meal board content served on pi-server.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "update_kitchen_picks",
        "description": (
            "Update Kitchen Picks content served directly on pi-server (gluten-free; 3-8 actions each with 'do'). "
            "Changes appear immediately without Google Drive."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "kitchen_picks": {"type": "object"},
            },
            "required": ["kitchen_picks"],
        },
    },
    {
        "name": "write_journal",
        "description": "Append a private coaching note, check-in summary, or grade snapshot (never shown on Kitchen Picks).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "date": {"type": "string"},
                "kind": {"type": "string", "enum": ["coaching", "check-in", "eod", "note"]},
                "body": {"type": "string"},
                "grade": {"type": "object"},
                "idempotency_key": {"type": "string"},
            },
            "required": ["body"],
        },
    },
    {
        "name": "list_pending_sync",
        "description": (
            "List meals and weigh-ins staged for Google Health sync, along with the "
            "scheduled daily batch-sync time and next run timestamp."
        ),
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "run_daily_check",
        "description": (
            "Finalize yesterday (or target date), duplicate-check and push pending meals/supplements to Google Health "
            "(including fiber & sugar), pull Pixel Watch data through today, "
            "grade the day, and return the grade strip and any sync errors."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "date": {"type": "string", "description": "Date to close (defaults to yesterday ET)"},
                "sync_google": {"type": "boolean", "default": True},
                "pull_google": {"type": "boolean", "default": True},
            },
        },
    },
]


class MCPHandler:
    """Stateless JSON-RPC 2.0 handler for Streamable HTTP MCP."""

    def __init__(self, service: FitStackService):
        self.service = service

    def handle_payload(self, payload: Any) -> tuple[int, Any]:
        """Process a single JSON-RPC message or batch array. Returns (http_status, body_or_None)."""
        if isinstance(payload, list):
            if not payload:
                return 400, self._error(None, -32600, "Empty batch")
            responses = []
            for item in payload:
                resp = self._handle_one(item)
                if resp is not None:
                    responses.append(resp)
            if not responses:
                return 202, None
            return 200, responses

        if not isinstance(payload, dict):
            return 400, self._error(None, -32600, "Invalid JSON-RPC request")

        resp = self._handle_one(payload)
        if resp is None:
            return 202, None
        return 200, resp

    def _handle_one(self, msg: Any) -> dict[str, Any] | None:
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or "method" not in msg:
            return self._error(msg.get("id") if isinstance(msg, dict) else None, -32600, "Invalid Request")

        req_id = msg.get("id")
        method = str(msg["method"])
        params = msg.get("params") or {}

        # Notifications have no `id` and expect no JSON-RPC reply (HTTP 202)
        if req_id is None and method.startswith("notifications/"):
            return None

        if method == "initialize":
            client_ver = str(params.get("protocolVersion") or "2025-03-26")
            proto = (
                client_ver
                if client_ver in SUPPORTED_PROTOCOL_VERSIONS
                else SUPPORTED_PROTOCOL_VERSIONS[0]
            )
            return self._result(
                req_id,
                {
                    "protocolVersion": proto,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "FITstack", "version": __version__},
                },
            )

        if method == "ping":
            return self._result(req_id, {})

        if method == "tools/list":
            return self._result(req_id, {"tools": MCP_TOOLS})

        if method == "tools/call":
            tool_name = str(params.get("name") or "")
            args = params.get("arguments") or {}
            if not isinstance(args, dict):
                return self._error(req_id, -32602, "Tool arguments must be an object")
            try:
                output = self._call_tool(tool_name, args)
                return self._result(
                    req_id,
                    {
                        "content": [{"type": "text", "text": json.dumps(output, indent=2)}],
                        "structuredContent": output,
                        "isError": False,
                    },
                )
            except KeyError:
                return self._error(req_id, -32601, f"Unknown tool: {tool_name}")
            except (ValidationError, ConflictError, NotFoundError) as e:
                err_payload = {"error": type(e).__name__, "message": str(e)}
                return self._result(
                    req_id,
                    {
                        "content": [{"type": "text", "text": json.dumps(err_payload, indent=2)}],
                        "structuredContent": err_payload,
                        "isError": True,
                    },
                )
            except Exception as e:
                err_payload = {"error": "InternalError", "message": str(e)}
                return self._result(
                    req_id,
                    {
                        "content": [{"type": "text", "text": json.dumps(err_payload, indent=2)}],
                        "structuredContent": err_payload,
                        "isError": True,
                    },
                )

        if req_id is None:
            return None
        return self._error(req_id, -32601, f"Method not found: {method}")

    def _call_tool(self, name: str, args: dict[str, Any]) -> Any:
        s = self.service
        if name == "log_meal":
            return s.log_meal(args)
        if name == "correct_meal":
            patch = dict(args)
            meal_id = str(patch.pop("meal_id", "")).strip()
            if not meal_id:
                raise ValidationError("meal_id is required")
            return s.correct_meal(meal_id, patch)
        if name == "delete_meal":
            meal_id = str(args.get("meal_id") or "").strip()
            if not meal_id:
                raise ValidationError("meal_id is required")
            return s.delete_meal(meal_id, delete_from_google=bool(args.get("delete_from_google", False)))
        if name == "log_weight":
            return s.log_weight(args)
        if name == "log_workout":
            return s.log_workout(args)
        if name == "get_workouts":
            return {
                "workouts": s.get_workouts(
                    day=args.get("date"),
                    start_date=args.get("start_date"),
                    end_date=args.get("end_date"),
                    limit=int(args.get("limit") or 50),
                )
            }
        if name == "get_daily_totals":
            return s.get_daily_totals(args.get("date"))
        if name == "get_eod_summary":
            return s.get_eod_summary(args.get("date"))
        if name == "get_day":
            return s.get_day(args.get("date"))
        if name == "get_goals":
            return s.get_goals()
        if name == "set_goals":
            goals_doc = args.get("goals") if "goals" in args else args
            return s.set_goals(goals_doc)
        if name == "get_kitchen_picks":
            return s.get_kitchen_picks()
        if name == "update_kitchen_picks":
            picks_doc = args.get("kitchen_picks") if "kitchen_picks" in args else args
            return s.update_kitchen_picks(picks_doc)
        if name == "write_journal":
            return s.write_journal(args)
        if name == "list_pending_sync":
            return s.list_pending_sync()
        if name == "run_daily_check":
            return s.run_daily_check(
                target_date=args.get("date"),
                sync_google=bool(args.get("sync_google", True)),
                pull_google=bool(args.get("pull_google", True)),
                notify_webhook=False,
            )
        raise KeyError(name)

    @staticmethod
    def _result(req_id: Any, result: Any) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    @staticmethod
    def _error(req_id: Any, code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}
