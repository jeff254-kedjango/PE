"""
SMS service — delivery of one-time codes.

Two providers, chosen by `settings.sms_provider`:

  * "africastalking" (default) — real SMS via Africa's Talking when AT_API_KEY is
    set (sandbox with AT_USERNAME=sandbox, production credentials via env vars).
    With no API key the message is NOT delivered and the call returns False.
  * "test_outbox" — appends the message to a local file instead of sending. For
    automated tests and local development only; `core.config` refuses to boot
    with it unless APP_ENV is development/test.

SECURITY: a one-time code is a credential. It must never appear in an application
log, whatever the provider or debug setting — this module logs only the masked
recipient and the outcome. (It used to log the full code whenever AT_API_KEY was
unset, which put live login codes in the log of any misconfigured deployment.)
"""

import json
import logging
import os
from datetime import datetime, timezone

from PE.weespas.core.config import settings

logger = logging.getLogger(__name__)


def _ensure_254(phone: str) -> str:
    """Normalize a Kenyan phone number to +254... format."""
    digits = "".join(c for c in phone if c.isdigit())
    if digits.startswith("0") and len(digits) == 10:
        digits = "254" + digits[1:]
    elif not digits.startswith("254"):
        digits = "254" + digits
    return "+" + digits


def mask_phone(phone: str) -> str:
    """'+254712345678' → '+254•••••678'. Safe for logs and for on-screen hints."""
    p = phone or ""
    if len(p) <= 7:
        return "•" * len(p)
    return p[:4] + "•" * (len(p) - 7) + p[-3:]


def _write_test_outbox(recipient: str, otp_code: str, message: str) -> bool:
    """Append one JSON line to the test outbox (0600). Never used in production —
    Settings._validate_sms_provider refuses to boot otherwise. Re-checked here so a
    monkeypatched/hand-built settings object can't route a real code to disk."""
    env = (settings.app_env or "").strip().lower()
    path = (settings.sms_test_outbox_path or "").strip()
    if (env not in {"development", "test"} or not path or settings.cookie_secure
            or "uploads" in os.path.normpath(path).split(os.sep)):
        logger.error("test SMS outbox refused: not a development/test environment")
        return False
    record = {
        "to": recipient,
        "code": otp_code,
        "message": message,
        "at": datetime.now(timezone.utc).isoformat(),
    }
    try:
        # O_NOFOLLOW: never write through a symlink planted at the outbox path.
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record) + "\n")
    except OSError as exc:
        logger.error("test SMS outbox write failed: %s", exc)
        return False
    logger.info("one-time code written to the test outbox for %s", mask_phone(recipient))
    return True


def send_otp(phone: str, otp_code: str) -> bool:
    """Deliver a one-time code by SMS. Returns True if it was handed to a provider,
    False otherwise. The code itself is never logged."""
    recipient = _ensure_254(phone)
    minutes = max(int(settings.otp_ttl_s) // 60, 1)
    message = f"Your Weespas verification code is: {otp_code}. Expires in {minutes} minutes."

    if settings.is_test_outbox:
        return _write_test_outbox(recipient, otp_code, message)

    if not settings.at_api_key:
        logger.warning(
            "AT_API_KEY not set — one-time code for %s was NOT delivered",
            mask_phone(recipient),
        )
        return False

    try:
        import africastalking  # lazy import — only needed when key is configured

        africastalking.initialize(settings.at_username, settings.at_api_key)
        sms = africastalking.SMS
        # `sender_id` only set in prod; sandbox ignores it. Passing an empty
        # string causes AT to return InvalidSenderId, so we omit the kwarg
        # entirely when no sender is configured.
        sender = settings.at_sender_id.strip() if settings.at_sender_id else ""
        if sender:
            response = sms.send(message, [recipient], sender_id=sender)
        else:
            response = sms.send(message, [recipient])

        recipients = response.get("SMSMessageData", {}).get("Recipients", [])
        if recipients and recipients[0].get("status") == "Success":
            logger.info("OTP SMS sent to %s", mask_phone(recipient))
            return True

        # The provider response echoes the message body (which contains the code)
        # in some error shapes — log only the per-recipient status, never the body.
        status = recipients[0].get("status") if recipients else "no-recipient"
        logger.error("SMS send failed for %s: status=%s", mask_phone(recipient), status)
        return False
    except Exception as exc:
        # Exception text from the SDK can include the request payload; log the type only.
        logger.error("SMS service error for %s: %s", mask_phone(recipient), type(exc).__name__)
        return False
