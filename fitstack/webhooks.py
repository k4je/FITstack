"""Signed webhook delivery for Grok Bot routines (8 AM check-in & 8 PM EOD wrap-up)."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
import urllib.error
import urllib.request
from typing import Any


def sign_payload(body_bytes: bytes, secret: str, timestamp: int | None = None) -> tuple[str, str]:
    """Compute HMAC-SHA256 signature headers for a webhook payload."""
    ts = str(int(time.time()) if timestamp is None else timestamp)
    signed = f"{ts}.".encode("utf-8") + body_bytes
    sig = hmac.new(secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()
    return ts, f"sha256={sig}"


def post_webhook(
    url: str,
    payload: dict[str, Any],
    *,
    secret: str = "",
    timeout: int = 30,
    opener: Any = None,
) -> dict[str, Any]:
    """POST JSON to a Grok Bot routine webhook with optional HMAC-SHA256 signing."""
    if not url:
        return {"sent": False, "reason": "webhook_url_not_configured"}
    body_bytes = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "FITstack/0.1",
    }
    if secret:
        ts, sig = sign_payload(body_bytes, secret)
        headers["Authorization"] = f"Bearer {secret}"
        headers["X-FITstack-Timestamp"] = ts
        headers["X-FITstack-Signature"] = sig
        headers["X-Webhook-Secret"] = secret

    req = urllib.request.Request(url, data=body_bytes, method="POST", headers=headers)
    fn = opener or urllib.request.urlopen
    try:
        with fn(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200)
            raw = resp.read().decode("utf-8", errors="replace")
            return {"sent": True, "status": status, "response": raw[:500]}
    except urllib.error.HTTPError as e:
        err = e.read().decode("utf-8", errors="replace")
        return {"sent": False, "status": e.code, "error": err[:500]}
    except Exception as e:
        return {"sent": False, "error": str(e)}
