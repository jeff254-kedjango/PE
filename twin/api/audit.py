"""Security audit events of the twin API: one JSON object per line on the logger `twin.api.audit`.

    {"event": "auth.denied", "status": 401, "code": "unauthenticated", "reason": "invalid_token",
     "request_id": "…", "method": "GET", "route": "/v1/assets/{wsp_id}", "client": "203.0.113.9", …}

What is recorded, and what never is:

  * every refused authentication (401), every refused authorisation (403), every request refused because the
    session authority could not answer (503) or a limit was reached (429), and every reviewer operation that
    was accepted (a decision filed, a restricted record read);
  * who (the subject and role the session authority reported — present only once a token's signature was verified),
    what (the event, the route TEMPLATE, the proposal / decision / asset reference), the outcome, and the
    correlation context (request id, client address, a 16-hex-digit fingerprint of the token);
  * never a token, an Authorization header, a secret, a key, an idempotency key, a request body or a query string.
    The route is the template (`/v1/assets/{wsp_id}`), so a path a client invents does not reach the log either.

These lines are operational evidence for detection. They are NOT the durable record of an identity decision or of a
restricted read: those are rows in the database (adjudication_request / identity_adjudication /
restricted_access_audit), written in the same transaction as, or before, the thing they record.

Integrity and exhaustion:

  * one event is one line: values are JSON-encoded (a newline or control character in a value cannot start a
    second line), strings are cut at 200 characters, unknown field names are refused in code;
  * a client that is refused over and over does not fill the log: each (client, reason) gets `burst` lines per
    `window_s`; what is over the budget is counted and reported in ONE `audit.suppressed` line when the window
    ends. The table of budgets is bounded; beyond it, denials share one overflow budget.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from typing import Optional

logger = logging.getLogger("twin.api.audit")

FIELDS = ("status", "code", "reason", "request_id", "method", "route", "client", "subject", "role", "session_id",
          "token_fp", "proposal_uid", "request_uid", "submission_uid", "asset_uid", "wsp_id", "outcome", "merge_kind", "replay", "action",
          "suppressed", "window_s", "detail")
_MAX_VALUE = 200


def _clean(value):
    if isinstance(value, bool) or value is None or isinstance(value, (int, float)):
        return value
    return str(value)[:_MAX_VALUE]


def record(event: str, **fields) -> dict:
    unknown = set(fields) - set(FIELDS)
    if unknown:
        raise ValueError(f"not an audit field: {sorted(unknown)}")
    return {"event": event, "at": round(time.time(), 3), **{k: _clean(v) for k, v in fields.items() if v is not None}}


def emit(event: str, **fields) -> None:
    # ensure_ascii: every control character and line separator leaves as an escape — one event, one line
    logger.info(json.dumps(record(event, **fields), separators=(",", ":"), ensure_ascii=True, sort_keys=True))


class DenialLog:
    """Budgeted logging of refusals: `burst` lines per (client, reason) per `window_s`, then one summary."""

    def __init__(self, burst: int = 20, window_s: float = 60.0, max_keys: int = 4096, clock=time.monotonic):
        self.burst, self.window_s, self.max_keys, self._clock = burst, window_s, max_keys, clock
        self._lock = threading.Lock()
        self._state: dict[tuple, list] = {}          # key -> [window start, lines written, lines suppressed]

    def _flush(self, key: tuple, st: list) -> None:
        if st[2]:
            emit("audit.suppressed", client=key[0], reason=key[1], suppressed=st[2], window_s=self.window_s)

    def denied(self, event: str, *, client: Optional[str], reason: str, **fields) -> bool:
        """Emit the event unless this (client, reason) is over its budget. True when a line was written."""
        now, key = self._clock(), (client or "unknown", reason)
        with self._lock:
            if key not in self._state and len(self._state) >= self.max_keys:
                # drop finished windows; if the table is still full, this denial shares the overflow budget
                for k in [k for k, st in self._state.items() if now - st[0] >= self.window_s]:
                    self._flush(k, self._state.pop(k))
                if len(self._state) >= self.max_keys:
                    key = ("(overflow)", reason)
            st = self._state.setdefault(key, [now, 0, 0])
            if now - st[0] >= self.window_s:
                self._flush(key, st)
                st[0], st[1], st[2] = now, 0, 0
            if st[1] >= self.burst:
                st[2] += 1
                return False
            st[1] += 1
        emit(event, client=client, reason=reason, **fields)
        return True

    def flush(self) -> None:
        with self._lock:
            for key, st in self._state.items():
                self._flush(key, st)
                st[2] = 0
