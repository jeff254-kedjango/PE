"""Shop-floor configuration. Read from the process environment (``SHOPFLOOR_*``) at call time, so one definition
serves the API, the tests and the tools.

FIXED BY DECISION (not configurable): an unopened prompt lives exactly ``PROMPT_TTL_MS`` (10 s; plan AC-C12-1), there
is no offline prompt queue (OD-35 interim), only the customer starts a call (OD-37 interim), no call is recorded.

NEEDS OWNER DECISION — every number in ``LIMIT_DEFAULTS`` is an ENGINEERING DEFAULT proposed for the Owner
(docs/commerce/wp-c12-acceptance-record.md §9): no approved rate limit exists. They are explicit and overridable
(``SHOPFLOOR_LIMIT_<NAME>=<count>/<seconds>``) so that an approved figure is a configuration change, not a release.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

PROMPT_TTL_MS = 10_000                      # AC-C12-1 — fixed
PROMPT_BODY_MAX = 280
MESSAGE_BODY_MAX = 2_000
REPORT_NOTE_MAX = 500

IMAGE_TYPES = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}
AUDIO_TYPES = {"audio/webm": "webm", "audio/ogg": "ogg", "audio/mp4": "m4a", "audio/mpeg": "mp3",
               "audio/wav": "wav"}


@dataclass(frozen=True)
class Limit:
    count: int
    window_s: int

    def __str__(self) -> str:
        return f"{self.count}/{self.window_s}s"


# name → (limit, what it bounds, why this figure). ENGINEERING DEFAULTS — NEEDS OWNER DECISION.
LIMIT_DEFAULTS: dict[str, tuple[Limit, str, str]] = {
    "prompt_member": (Limit(6, 60), "prompts one shop member sends in one shop",
                      "a person greeting walk-in customers one at a time; 6 a minute is already brisk"),
    "prompt_member_hour": (Limit(60, 3600), "prompts one shop member sends in one shop per hour",
                           "bounds a member who stays at the per-minute ceiling"),
    "prompt_pair": (Limit(1, 60), "prompts from one shop to the SAME customer",
                    "an ignored prompt expired 10 s ago; repeating it within a minute is pestering"),
    "prompt_pair_hour": (Limit(3, 3600), "prompts from one shop to the same customer per hour",
                         "three ignored prompts in one visit is the customer's answer"),
    "prompt_customer": (Limit(4, 60), "prompts one customer receives, all shops together",
                        "a customer browsing several shops must not be shown a stream of 10-second prompts"),
    "message_conversation": (Limit(20, 60), "messages one person sends in one conversation",
                             "fast typing in short messages stays under it; a script does not"),
    "message_user": (Limit(60, 60), "messages one person sends, all conversations together",
                     "a member serving several customers at once"),
    "attachment_user": (Limit(10, 600), "attachments (images, voice notes) one person uploads",
                        "each is stored and scanned; ten in ten minutes covers showing a product from all sides"),
    "call_customer": (Limit(3, 300), "calls one customer starts to one shop",
                      "a missed call may be retried; ringing a shop repeatedly is abuse"),
    "report_user": (Limit(10, 3600), "reports one person files", "bounds flooding the moderation queue"),
}


def _env(name: str, default: str = "") -> str:
    return os.environ.get(f"SHOPFLOOR_{name}", default).strip()


def _int(name: str, default: int, lo: int, hi: int) -> int:
    try:
        return max(lo, min(hi, int(_env(name) or default)))
    except ValueError:
        return default


def limit(name: str) -> Limit:
    default = LIMIT_DEFAULTS[name][0]
    raw = _env(f"LIMIT_{name.upper()}")
    if not raw:
        return default
    try:
        count, window = raw.split("/", 1)
        return Limit(max(0, int(count)), max(1, int(window.rstrip("s"))))
    except ValueError:
        return default


def app_env() -> str:
    from PE.weespas.core.config import settings
    return (settings.app_env or "").strip().lower()


def is_production() -> bool:
    return app_env() not in {"development", "test"}


def presence_ttl_s() -> int:
    """How long a presence entry lives after the last heartbeat of the customer's open shop page."""
    return _int("PRESENCE_TTL_S", 45, 5, 300)


def authority_cache_s() -> float:
    """How long a READ authority answer of Commerce may be reused (non-sensitive permissions only). Writes — a
    prompt, a reply, answering a call — are verified with Commerce every time."""
    try:
        return max(0.0, min(30.0, float(_env("AUTHORITY_CACHE_S") or 3)))
    except ValueError:
        return 3.0


def grant_ttl_s() -> int:
    """How long the database keeps a verified member's row access open (security.py ``sf_member_grants``)."""
    return _int("GRANT_TTL_S", 60, 5, 600)


def ring_timeout_s() -> int:
    return _int("CALL_RING_TIMEOUT_S", 30, 5, 120)


def connect_timeout_s() -> int:
    return _int("CALL_CONNECT_TIMEOUT_S", 30, 5, 120)


def call_max_s() -> int:
    return _int("CALL_MAX_S", 3600, 60, 4 * 3600)


def image_max_bytes() -> int:
    return _int("IMAGE_MAX_BYTES", 8 * 1024 * 1024, 1024, 25 * 1024 * 1024)


def audio_max_bytes() -> int:
    return _int("AUDIO_MAX_BYTES", 5 * 1024 * 1024, 1024, 25 * 1024 * 1024)


def voice_note_max_s() -> int:
    return _int("VOICE_NOTE_MAX_S", 120, 5, 600)


def attachment_root() -> Path:
    """The PRIVATE attachment directory: ``quarantine/`` and ``released/``. Never under the public /uploads mount."""
    raw = _env("ATTACHMENT_DIR")
    root = Path(raw).expanduser().resolve() if raw else Path(__file__).resolve().parent.parent / "private_shopfloor"
    from PE.weespas.core import media_storage
    try:
        root.relative_to(media_storage.upload_root().resolve())
    except ValueError:
        return root
    raise RuntimeError("SHOPFLOOR_ATTACHMENT_DIR must not be inside the public media root (UPLOAD_DIR)")


def scanner_name() -> str:
    """``clamd`` (production), ``local-test`` (development / test only), or empty: no scanner → nothing is released."""
    return _env("SCANNER").lower()


def clamd_address() -> str:
    """``unix:/run/clamav/clamd.ctl`` or ``tcp:127.0.0.1:3310``."""
    return _env("CLAMD_ADDRESS", "unix:/run/clamav/clamd.ctl")


def redis_url() -> str:
    from PE.weespas.core.config import settings
    return _env("REDIS_URL") or settings.redis_url


def require_volatile_prompt_store() -> bool:
    """Refuse to hold a prompt body in a Redis that writes snapshots or an append-only file (the body would reach a
    disk and outlive its 10 seconds). Always enforced in production; elsewhere when SHOPFLOOR_REQUIRE_VOLATILE_REDIS=1."""
    if _env("REQUIRE_VOLATILE_REDIS").lower() in ("1", "true", "yes"):
        return True
    return is_production()                       # production: always (no setting switches it off)


def pseudonym_secret() -> bytes:
    from PE.weespas.core.config import settings
    return (_env("PSEUDONYM_SECRET") or settings.secret_key).encode()


def ice_servers(user_id: str, now: Optional[float] = None) -> list[dict]:
    """The ICE servers a browser is given for a call — the TURN integration boundary.

    ``SHOPFLOOR_ICE_SERVERS``: a JSON list in the RTCIceServer shape (STUN urls, or TURN urls with static
    credentials). ``SHOPFLOOR_TURN_URLS`` (comma-separated) + ``SHOPFLOOR_TURN_SECRET``: time-limited TURN credentials
    in the "REST API" form coturn verifies with ``use-auth-secret`` — minted here, per user, valid
    ``SHOPFLOOR_TURN_TTL_S``; the secret never leaves the server. Neither set (development): no server at all — the
    browsers exchange host candidates only, which connects on one machine / one LAN and nowhere else."""
    import base64
    import hashlib
    import hmac
    import time
    servers: list[dict] = []
    raw = _env("ICE_SERVERS")
    if raw:
        try:
            parsed = json.loads(raw)
            servers.extend(s for s in parsed if isinstance(s, dict) and s.get("urls"))
        except ValueError:
            pass
    urls = [u.strip() for u in _env("TURN_URLS").split(",") if u.strip()]
    secret = _env("TURN_SECRET")
    if urls and secret:
        ttl = _int("TURN_TTL_S", 600, 60, 3600)
        username = f"{int((now or time.time()) + ttl)}:{user_id}"
        credential = base64.b64encode(hmac.new(secret.encode(), username.encode(), hashlib.sha1).digest()).decode()
        servers.append({"urls": urls, "username": username, "credential": credential})
    return servers
