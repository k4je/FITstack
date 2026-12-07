"""HTTP server exposing FITstack REST API (/api/*), Streamable HTTP MCP (/mcp), and private Web UI."""

from __future__ import annotations

import hmac
import json
import logging
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from fitstack import __version__
from fitstack.config import Settings
from fitstack.mcp_server import MCPHandler
from fitstack.service import ConflictError, FitStackService, NotFoundError, ValidationError
from fitstack.web import render_dashboard, render_kitchen_picks

log = logging.getLogger("fitstack.server")


class FitStackHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address: tuple[str, int], service: FitStackService, settings: Settings):
        self.service = service
        self.settings = settings
        self.mcp = MCPHandler(service)
        super().__init__(server_address, FitStackRequestHandler)


class FitStackRequestHandler(BaseHTTPRequestHandler):
    server: FitStackHTTPServer

    def log_message(self, fmt: str, *args: Any) -> None:
        log.info("%s - %s", self.address_string(), fmt % args)

    # --- Helpers ---

    def _is_funnel_request(self) -> bool:
        val = (self.headers.get("Tailscale-Funnel-Request") or "").strip()
        return bool(val and val != "0" and val.lower() != "false")

    def _check_bearer_auth(self) -> bool:
        expected = self.server.settings.api_token
        if not expected:
            return True
        auth = (self.headers.get("Authorization") or "").strip()
        if not auth.lower().startswith("bearer "):
            return False
        supplied = auth[7:].strip()
        return hmac.compare_digest(supplied, expected)

    def _send_json(
        self,
        status: int,
        payload: Any,
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        body = json.dumps(payload, indent=2).encode("utf-8") if payload is not None else b""
        self.send_response(status)
        if body:
            self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _send_sse_json(self, status: int, payload: Any) -> None:
        data = f"event: message\ndata: {json.dumps(payload)}\n\n".encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _send_html(self, status: int, html_text: str) -> None:
        body = html_text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self) -> Any:
        length = int(self.headers.get("Content-Length") or "0")
        if length <= 0:
            return {}
        if length > 2 * 1024 * 1024:
            raise ValidationError("Request body exceeds 2 MB limit.")
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError as e:
            raise ValidationError(f"Invalid JSON body: {e}") from e

    def _require_api_auth(self) -> bool:
        if not self._check_bearer_auth():
            self._send_json(
                HTTPStatus.UNAUTHORIZED,
                {"error": "Unauthorized", "message": "Valid Bearer token required."},
                extra_headers={"WWW-Authenticate": 'Bearer realm="FITstack"'},
            )
            return False
        return True

    def _require_private_ui(self) -> bool:
        if self.server.settings.block_ui_on_funnel and self._is_funnel_request():
            self._send_json(
                HTTPStatus.FORBIDDEN,
                {
                    "error": "Forbidden",
                    "message": "Kitchen Picks and Health Dashboard are private to home LAN and Tailnet.",
                },
            )
            return False
        return True

    # --- Dispatch ---

    def do_GET(self) -> None:
        self._dispatch("GET")

    def do_POST(self) -> None:
        self._dispatch("POST")

    def do_PUT(self) -> None:
        self._dispatch("PUT")

    def do_PATCH(self) -> None:
        self._dispatch("PATCH")

    def do_DELETE(self) -> None:
        self._dispatch("DELETE")

    def do_OPTIONS(self) -> None:
        self.send_response(HTTPStatus.NO_CONTENT)
        self.send_header("Allow", "GET, POST, PUT, PATCH, DELETE, OPTIONS")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _dispatch(self, method: str) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path.rstrip("/") or "/"
        query = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items() if v}

        try:
            # Public healthcheck
            if method == "GET" and path == "/healthz":
                self._send_json(
                    200,
                    {"status": "ok", "service": "FITstack", "version": __version__},
                )
                return

            # Private Web UI (LAN / Tailnet only)
            if method == "GET" and path in ("/", "/kitchen"):
                if not self._require_private_ui():
                    return
                self._send_html(200, render_kitchen_picks(self.server.service))
                return

            if method == "GET" and path == "/dashboard":
                if not self._require_private_ui():
                    return
                days = int(query.get("days") or "30")
                self._send_html(200, render_dashboard(self.server.service, days=days))
                return

            # Streamable HTTP MCP endpoint
            if path == "/mcp":
                if not self._require_api_auth():
                    return
                if method == "POST":
                    body = self._read_json_body()
                    status, resp = self.server.mcp.handle_payload(body)
                    if resp is None:
                        self._send_json(status, None)
                        return
                    accept = (self.headers.get("Accept") or "").lower()
                    if "text/event-stream" in accept and "application/json" not in accept:
                        self._send_sse_json(status, resp)
                    else:
                        self._send_json(status, resp)
                    return
                if method == "DELETE":
                    self._send_json(204, None)
                    return
                self._send_json(
                    405,
                    {"error": "MethodNotAllowed", "message": "Use POST /mcp for MCP JSON-RPC calls."},
                    extra_headers={"Allow": "POST, DELETE, OPTIONS"},
                )
                return

            # Authenticated REST API (/api/*)
            if path.startswith("/api/"):
                if not self._require_api_auth():
                    return
                self._handle_api(method, path, query)
                return

            self._send_json(404, {"error": "NotFound", "message": f"No route for {method} {path}"})

        except ValidationError as e:
            self._send_json(400, {"error": "ValidationError", "message": str(e)})
        except NotFoundError as e:
            self._send_json(404, {"error": "NotFound", "message": str(e)})
        except ConflictError as e:
            self._send_json(409, {"error": "Conflict", "message": str(e)})
        except Exception as e:
            log.exception("Unhandled error for %s %s", method, path)
            self._send_json(500, {"error": "InternalServerError", "message": str(e)})

    def _handle_api(self, method: str, path: str, query: dict[str, str]) -> None:
        s = self.server.service

        # Meals
        if path == "/api/meals" and method == "POST":
            res = s.log_meal(self._read_json_body())
            self._send_json(201 if res["created"] else 200, res)
            return

        if path == "/api/meals/totals" and method == "GET":
            self._send_json(200, s.get_daily_totals(query.get("date")))
            return

        if path.startswith("/api/meals/"):
            meal_id = urllib.parse.unquote(path[len("/api/meals/"):])
            if method == "PATCH":
                self._send_json(200, s.correct_meal(meal_id, self._read_json_body()))
                return
            if method == "DELETE":
                del_gh = (query.get("delete_from_google") or "").lower() in ("1", "true", "yes")
                self._send_json(200, s.delete_meal(meal_id, delete_from_google=del_gh))
                return

        # Weights
        if path == "/api/weights":
            if method == "POST":
                res = s.log_weight(self._read_json_body())
                self._send_json(201 if res["created"] else 200, res)
                return
            if method == "GET":
                self._send_json(
                    200,
                    {
                        "weights": s.db.list_weights(
                            start_date=query.get("start_date"),
                            end_date=query.get("end_date"),
                        )
                    },
                )
                return

        # Workouts
        if path == "/api/workouts":
            if method == "POST":
                self._send_json(201, s.log_workout(self._read_json_body()))
                return
            if method == "GET":
                self._send_json(
                    200,
                    {
                        "workouts": s.get_workouts(
                            day=query.get("date"),
                            start_date=query.get("start_date"),
                            end_date=query.get("end_date"),
                            limit=int(query.get("limit") or "100"),
                        )
                    },
                )
                return

        # Day snapshot
        if path.startswith("/api/days/") and method == "GET":
            day_token = path[len("/api/days/"):]
            if day_token == "today":
                day_str = s.today_local().isoformat()
            elif day_token == "yesterday":
                day_str = None
            else:
                day_str = day_token
            self._send_json(200, s.get_day(day_str))
            return

        # End-of-day wrap-up summary
        if path == "/api/eod-summary" and method == "GET":
            self._send_json(200, s.get_eod_summary(query.get("date")))
            return

        # Goals
        if path == "/api/goals":
            if method == "GET":
                self._send_json(200, s.get_goals())
                return
            if method == "PUT":
                self._send_json(200, s.set_goals(self._read_json_body()))
                return

        # Kitchen Picks
        if path == "/api/kitchen-picks":
            if method == "GET":
                self._send_json(200, s.get_kitchen_picks())
                return
            if method == "PUT":
                self._send_json(200, s.update_kitchen_picks(self._read_json_body()))
                return

        # Journal
        if path == "/api/journal":
            if method == "POST":
                res = s.write_journal(self._read_json_body())
                self._send_json(201 if res["created"] else 200, res)
                return
            if method == "GET":
                self._send_json(200, {"entries": s.list_journal(limit=int(query.get("limit") or "30"))})
                return

        # Sync & Daily Check
        if path == "/api/sync/pending" and method == "GET":
            self._send_json(200, s.list_pending_sync())
            return

        if path == "/api/daily-check":
            if method == "POST":
                body = self._read_json_body()
                self._send_json(
                    200,
                    s.run_daily_check(
                        target_date=body.get("date"),
                        sync_google=bool(body.get("sync_google", True)),
                        pull_google=bool(body.get("pull_google", True)),
                        notify_webhook=bool(body.get("notify_webhook", False)),
                    ),
                )
                return
            if method == "GET":
                self._send_json(
                    200,
                    s.run_daily_check(
                        target_date=query.get("date"),
                        sync_google=False,
                        pull_google=False,
                        notify_webhook=False,
                    ),
                )
                return

        # Dashboard JSON
        if path == "/api/dashboard" and method == "GET":
            self._send_json(200, s.get_dashboard_data(days=int(query.get("days") or "30")))
            return

        self._send_json(404, {"error": "NotFound", "message": f"Unknown API endpoint: {method} {path}"})
