#!/usr/bin/env python3
"""A FAKE external receipt-channel provider for the running-services receipt verification (WP-C10; driven by
tests/test_receipt_cross_service_processes.py — never used by an application, never a real provider).

No FCM, SMS-receipt or WhatsApp client exists in the repository (weespas/services/receipt_channels.py ``PROVIDERS`` is
empty) and none is added here. To verify WHEN Weespas would hand a receipt message to an external channel — only with
the channel enabled AND the customer's recorded consent, never as a fallback — the test stack needs something that
stands where a provider would stand and records what it was handed, without sending anything. This file is both
halves of that stand-in:

  1. THE FAKE ADAPTER PROCESS (run as a script, standard library only, its own operating-system process):

         python receipt_cross_service_fake_channels.py --listen PORT

     It binds 127.0.0.1 ONLY and sends nothing anywhere: it records each attempted hand-over and answers according to
     the channel's mode — ``accept`` (200 {"accepted": true}), ``refuse`` (200 {"accepted": false}) or ``unavailable``
     (503). Routes (JSON):
         POST /send/{push|sms|whatsapp}   {"recipient", "event_id", "title", "body"}    — what a provider would be given
         GET  /log                        every hand-over attempt [{seq, at, channel, recipient, event_id, title,
                                          body, mode, outcome}]
         POST /mode                       {"channel": c, "mode": accept|refuse|unavailable}
         GET  /stats

  2. THE WEESPAS LAUNCHER (imported by uvicorn inside the Weespas interpreter:
     ``uvicorn --app-dir <this directory> receipt_cross_service_fake_channels:app``). ``app`` is the REAL Weespas
     application (PE.weespas.main:app), unchanged, after registering for push / SMS / WhatsApp a provider that POSTs
     the hand-over to the fake adapter process — exactly what the in-process suites do when they register fakes
     (weespas/tests/test_notification_channels.py). It refuses to start unless
       * APP_ENV is ``test``, and
       * RECEIPT_XS_FAKE_CHANNELS_URL is ``http://127.0.0.1:<port>`` (loopback, nothing else).
     Whether a provider is CALLED stays entirely the decision of the real code under test
     (receipt_channels.deliver: configuration, RecordedConsent, precedence).

Synthetic recipients only. No credential, no device token, no telephone number is read or sent: the hand-over carries
the recipient's Weespas account id, the event id and the rendered preview (the shop's name alone).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import threading
import time

HOST = "127.0.0.1"
CHANNELS = ("push", "sms", "whatsapp")
MODES = ("accept", "refuse", "unavailable")
ENV_URL = "RECEIPT_XS_FAKE_CHANNELS_URL"
_LOOPBACK_URL = re.compile(r"^http://127\.0\.0\.1:(\d{2,5})$")


# ------------------------------------------------------------------ 2. the Weespas launcher (ASGI entry) ----------

def _register_fake_providers():
    """Register the loopback fake for every external channel in THIS (Weespas) process and return the real app."""
    import urllib.error
    import urllib.request

    if os.environ.get("APP_ENV", "").strip().lower() != "test":
        raise RuntimeError("the fake receipt channels are for APP_ENV=test only")
    base = os.environ.get(ENV_URL, "").strip()
    if not _LOOPBACK_URL.fullmatch(base):
        raise RuntimeError(f"{ENV_URL} must be http://127.0.0.1:<port> (loopback only)")
    from PE.weespas.main import app as weespas_app
    from PE.weespas.services import receipt_channels as channels

    # no proxy from the environment is ever consulted: the request goes to loopback or nowhere
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def provider_for(channel: str):
        def hand_over(user, preview, event) -> bool:
            body = json.dumps({"recipient": str(user.id), "event_id": event.get("event_id"),
                               "title": preview.title, "body": preview.body}).encode()
            req = urllib.request.Request(f"{base}/send/{channel}", data=body, method="POST",
                                         headers={"Content-Type": "application/json"})
            with opener.open(req, timeout=5) as r:           # 503 / refused connection → raises → "provider-error"
                return bool(json.loads(r.read()).get("accepted"))
        return hand_over

    for channel in channels.EXTERNAL:
        channels.PROVIDERS[channel] = provider_for(channel)
    return weespas_app


def __getattr__(name: str):                                   # ``uvicorn …:app`` — built on first use, in Weespas only
    if name == "app":
        app = _register_fake_providers()
        globals()["app"] = app
        return app
    raise AttributeError(name)


# ------------------------------------------------------------------ 1. the fake adapter process -------------------

class Ledger:
    def __init__(self):
        self.lock = threading.Lock()
        self.log: list[dict] = []
        self.modes = {c: "accept" for c in CHANNELS}

    def attempt(self, channel: str, payload: dict) -> tuple[int, dict]:
        with self.lock:
            mode = self.modes[channel]
            outcome = {"accept": "accepted", "refuse": "refused", "unavailable": "unavailable"}[mode]
            self.log.append({"seq": len(self.log) + 1, "at": time.time(), "channel": channel,
                             "recipient": str(payload.get("recipient")), "event_id": str(payload.get("event_id")),
                             "title": str(payload.get("title", ""))[:400], "body": str(payload.get("body", ""))[:2000],
                             "mode": mode, "outcome": outcome})
        if mode == "unavailable":
            return 503, {"detail": "synthetic provider outage"}
        return 200, {"accepted": mode == "accept"}

    def stats(self) -> dict:
        with self.lock:
            by: dict[str, int] = {}
            for e in self.log:
                k = f"{e['channel']}:{e['outcome']}"
                by[k] = by.get(k, 0) + 1
            return {"attempts": len(self.log), "by_channel_outcome": by, "modes": dict(self.modes),
                    "sends_to_any_real_provider": 0}


def serve(port: int) -> None:
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    ledger = Ledger()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):                   # one line per request on stdout (the process log)
            sys.stdout.write("fake-channels %s\n" % (fmt % args))
            sys.stdout.flush()

        def _answer(self, status: int, body) -> None:
            raw = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _json(self) -> dict:
            n = int(self.headers.get("Content-Length") or 0)
            try:
                got = json.loads(self.rfile.read(n) or b"{}")
            except ValueError:
                got = {}
            return got if isinstance(got, dict) else {}

        def do_GET(self):                                     # noqa: N802
            if self.path == "/log":
                with ledger.lock:
                    return self._answer(200, list(ledger.log))
            if self.path == "/stats":
                return self._answer(200, ledger.stats())
            self._answer(404, {"detail": "not found"})

        def do_POST(self):                                    # noqa: N802
            body = self._json()
            if self.path == "/mode":
                if body.get("channel") not in CHANNELS or body.get("mode") not in MODES:
                    return self._answer(422, {"detail": "channel / mode unknown"})
                with ledger.lock:
                    ledger.modes[body["channel"]] = body["mode"]
                return self._answer(200, {"modes": dict(ledger.modes)})
            if self.path.startswith("/send/") and self.path[len("/send/"):] in CHANNELS:
                status, answer = ledger.attempt(self.path[len("/send/"):], body)
                return self._answer(status, answer)
            self._answer(404, {"detail": "not found"})

    server = ThreadingHTTPServer((HOST, port), Handler)       # 127.0.0.1 only
    server.daemon_threads = True
    print(f"fake-channels listening on {HOST}:{port} (records hand-overs; sends nothing)", flush=True)
    server.serve_forever()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--listen", type=int, required=True)
    a = ap.parse_args(argv)
    serve(a.listen)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
