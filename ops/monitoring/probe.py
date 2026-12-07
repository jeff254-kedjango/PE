"""Active health probe and alert dispatcher for the Weespas services (ops/README.md, "Monitoring").

    python3 -m PE.ops.monitoring.probe --config /etc/pe/probe.json --once    # cron / systemd timer
    python3 -m PE.ops.monitoring.probe --config /etc/pe/probe.json --loop    # long-running

Standard library only: it runs on any host with Python 3.10, outside the services it watches (a
probe inside a dead process reports nothing). Each cycle runs every check of the config:

  http            GET a URL (the services' /health/ready); healthy = the expected status within
                  the timeout
  redis_key_age   a Unix timestamp stored in a Redis key is younger than max_age_s (the Celery
                  heartbeat: beat → broker → worker, end to end)
  redis_list_len  every listed Redis list (Celery queues) is at most `max` long (backlog)
  backup_status   a backup status file (ops/backup/pg_backup.sh) says "ok" and its recovery point is
                  younger than max_age_s

A check alerts after `failures_before_alert` consecutive failures (no paging on one blip), re-alerts
every `repeat_after_s` while it stays down, and sends one RESOLVED when it recovers. Alerts are JSON
POSTs to every webhook whose URL is in the named environment variable (a secret; never in the
config file): {"status", "check", "severity", "summary", "runbook", "since", "text"} — `text` makes
it postable to Slack / Teams / Mattermost incoming webhooks as is. State persists in `state_file`, so
--once runs keep it across invocations. Output: one JSON line per check per cycle on stdout. Exit
status of --once: 0 all healthy, 1 a critical check is failing, 2 configuration error.
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable, Optional

DEFAULTS = {"interval_s": 30, "failures_before_alert": 2, "repeat_after_s": 1800, "timeout_s": 5}


# ---- a minimal Redis client (RESP2): PING / GET / LLEN, TCP or unix socket ------------------------

class _Redis:
    def __init__(self, url: str, timeout: float):
        u = urllib.parse.urlparse(url)
        if u.scheme == "unix":
            self.addr, family = u.path, socket.AF_UNIX
            db = int(urllib.parse.parse_qs(u.query).get("db", ["0"])[0])
        elif u.scheme in ("redis", ""):
            self.addr, family = (u.hostname or "127.0.0.1", u.port or 6379), socket.AF_INET
            db = int((u.path or "/0").lstrip("/") or 0)
        else:
            raise ValueError(f"unsupported Redis URL scheme {u.scheme!r} (redis:// or unix://)")
        self.sock = socket.socket(family, socket.SOCK_STREAM)
        self.sock.settimeout(timeout)
        self.sock.connect(self.addr)
        self.buf = b""
        if u.password:
            self.cmd("AUTH", *([urllib.parse.unquote(u.username)] if u.username else []),
                     urllib.parse.unquote(u.password))
        if db:
            self.cmd("SELECT", str(db))

    def _line(self) -> bytes:
        while b"\r\n" not in self.buf:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("Redis closed the connection")
            self.buf += chunk
        line, self.buf = self.buf.split(b"\r\n", 1)
        return line

    def cmd(self, *args: str):
        out = b"*%d\r\n" % len(args) + b"".join(b"$%d\r\n%s\r\n" % (len(a.encode()), a.encode()) for a in args)
        self.sock.sendall(out)
        line = self._line()
        kind, rest = line[:1], line[1:]
        if kind == b"-":
            raise RuntimeError(f"Redis error: {rest.decode(errors='replace')[:80]}")
        if kind in (b"+", b":"):
            return int(rest) if kind == b":" else rest.decode()
        if kind == b"$":
            n = int(rest)
            if n < 0:
                return None
            while len(self.buf) < n + 2:
                chunk = self.sock.recv(65536)
                if not chunk:
                    raise ConnectionError("Redis closed the connection")
                self.buf += chunk
            val, self.buf = self.buf[:n], self.buf[n + 2:]
            return val.decode()
        raise RuntimeError(f"unexpected Redis reply type {kind!r}")

    def close(self):
        self.sock.close()


def _redis_url(check: dict) -> str:
    env = check.get("redis_url_env")
    url = os.environ.get(env, "") if env else check.get("redis_url", "")
    if not url:
        raise ValueError(f"{check['name']}: no Redis URL ({env or 'redis_url'} unset)")
    return url


# ---- checks: each returns (healthy, short detail); never raises -----------------------------------

def check_http(c: dict, now: float) -> tuple[bool, str]:
    req = urllib.request.Request(c["url"], headers={"User-Agent": "pe-probe/1", "X-Request-ID": f"probe-{int(now)}"})
    try:
        with urllib.request.urlopen(req, timeout=c.get("timeout_s", DEFAULTS["timeout_s"])) as r:  # nosec B310  # the check's "url" from the operator's --config file; not derived from any response or request
            code = r.status
    except urllib.error.HTTPError as e:
        code = e.code
    except (urllib.error.URLError, OSError) as e:
        reason = getattr(e, "reason", e)
        return False, f"unreachable ({type(reason).__name__})"
    want = int(c.get("expect_status", 200))
    return code == want, f"HTTP {code}"


def check_redis_key_age(c: dict, now: float) -> tuple[bool, str]:
    try:
        r = _Redis(_redis_url(c), c.get("timeout_s", DEFAULTS["timeout_s"]))
        try:
            raw = r.cmd("GET", c["key"])
        finally:
            r.close()
    except (OSError, RuntimeError, ValueError, ConnectionError) as e:
        return False, f"redis unavailable ({type(e).__name__})"
    if raw is None:
        return False, "no heartbeat recorded"
    age = now - float(raw)
    return age <= c["max_age_s"], f"age {age:.0f}s (max {c['max_age_s']}s)"


def check_redis_list_len(c: dict, now: float) -> tuple[bool, str]:
    try:
        r = _Redis(_redis_url(c), c.get("timeout_s", DEFAULTS["timeout_s"]))
        try:
            lens = {k: int(r.cmd("LLEN", k)) for k in c["keys"]}
        finally:
            r.close()
    except (OSError, RuntimeError, ValueError, ConnectionError) as e:
        return False, f"redis unavailable ({type(e).__name__})"
    worst = max(lens.items(), key=lambda kv: kv[1]) if lens else ("-", 0)
    return worst[1] <= c["max"], f"deepest {worst[0]}={worst[1]} (max {c['max']})"


def check_backup_status(c: dict, now: float) -> tuple[bool, str]:
    try:
        st = json.loads(Path(c["path"]).read_text())
    except (OSError, ValueError) as e:
        return False, f"no readable status file ({type(e).__name__})"
    if st.get("status") != "ok":
        return False, f"last backup {st.get('status', 'unknown')}"
    age = now - float(st.get("recovery_point_epoch", 0))
    return age <= c["max_age_s"], f"recovery point age {age:.0f}s (max {c['max_age_s']}s)"


CHECKS: dict[str, Callable[[dict, float], tuple[bool, str]]] = {
    "http": check_http, "redis_key_age": check_redis_key_age,
    "redis_list_len": check_redis_list_len, "backup_status": check_backup_status,
}


# ---- alerting ------------------------------------------------------------------------------------

def _post(url: str, payload: dict, timeout: float) -> Optional[str]:
    data = json.dumps(payload).encode()
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json",
                                                          "User-Agent": "pe-probe/1"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:  # nosec B310  # webhook URL from the operator's environment (url_env); not derived from any response or request
            return None if 200 <= r.status < 300 else f"HTTP {r.status}"
    except (urllib.error.URLError, OSError) as e:
        return type(getattr(e, "reason", e)).__name__


def notify(cfg: dict, payload: dict) -> list[str]:
    """POST to every configured webhook; returns the delivery errors (never the URL)."""
    errors = []
    for hook in cfg.get("webhooks", []):
        url = os.environ.get(hook["url_env"], "")
        if not url:
            errors.append(f"{hook['url_env']} unset")
            continue
        err = _post(url, payload, cfg.get("timeout_s", DEFAULTS["timeout_s"]))
        if err:
            errors.append(f"{hook['url_env']}: {err}")
    return errors


def run_cycle(cfg: dict, state: dict, now: Optional[float] = None, emit=print) -> bool:
    """One pass over every check; mutates `state`. Returns True when no CRITICAL check is failing
    (whether or not it has alerted yet)."""
    now = time.time() if now is None else now
    threshold = int(cfg.get("failures_before_alert", DEFAULTS["failures_before_alert"]))
    repeat = float(cfg.get("repeat_after_s", DEFAULTS["repeat_after_s"]))
    all_ok = True
    for c in cfg["checks"]:
        name, severity = c["name"], c.get("severity", "critical")
        healthy, detail = CHECKS[c["kind"]](c, now)
        s = state.setdefault(name, {"failures": 0, "firing": False, "since": None, "notified_at": None})
        event = None
        if healthy:
            if s["firing"]:
                event = "resolved"
            s.update(failures=0, firing=False, since=None, notified_at=None)
        else:
            s["failures"] += 1
            s["since"] = s["since"] or now
            if severity == "critical":
                all_ok = False
            if s["failures"] >= threshold and (not s["firing"] or now - (s["notified_at"] or 0) >= repeat):
                event = "firing"
                s["firing"] = True
        if event:
            summary = f"{name}: {detail}" if event == "firing" else f"{name} recovered ({detail})"
            payload = {"status": event, "check": name, "severity": severity, "summary": summary,
                       "runbook": c.get("runbook", "ops/RUNBOOKS.md"), "since": s["since"] or now,
                       "sent_at": now, "text": f"[{event.upper()}] [{severity}] {summary} — runbook: "
                                               f"{c.get('runbook', 'ops/RUNBOOKS.md')}"}
            errors = notify(cfg, payload)
            if event == "firing":
                s["notified_at"] = now
            emit(json.dumps({"ts": now, "event": f"alert.{event}", "check": name, "delivery_errors": errors}))
        emit(json.dumps({"ts": now, "event": "check", "check": name, "healthy": healthy, "detail": detail,
                         "consecutive_failures": s["failures"]}))
    return all_ok


def _load(path: str) -> dict:
    cfg = {**DEFAULTS, **json.loads(Path(path).read_text())}
    for c in cfg.get("checks", []):
        if c.get("kind") not in CHECKS:
            raise ValueError(f"check {c.get('name')!r}: unknown kind {c.get('kind')!r}")
    return cfg


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", required=True)
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--once", action="store_true")
    mode.add_argument("--loop", action="store_true")
    a = ap.parse_args(argv)
    try:
        cfg = _load(a.config)
    except (OSError, ValueError, KeyError) as e:
        print(f"probe: bad config: {e}", file=sys.stderr)
        return 2
    state_path = Path(cfg.get("state_file", "probe-state.json"))
    state = json.loads(state_path.read_text()) if state_path.exists() else {}
    while True:
        ok = run_cycle(cfg, state)
        tmp = state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state))
        tmp.replace(state_path)
        sys.stdout.flush()
        if a.once:
            return 0 if ok else 1
        time.sleep(float(cfg["interval_s"]))


if __name__ == "__main__":
    sys.exit(main())
