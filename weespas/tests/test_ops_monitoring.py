"""Monitoring foundation: the probe / alert path (ops/monitoring/probe.py), request correlation and
log redaction (ops/observability.py), readiness and metrics (core/health.py, core/metrics.py), and the
Celery heartbeat (services/monitoring_tasks.py).

Alert delivery is exercised end to end over real sockets: real HTTP endpoints that go down and come
back, a webhook receiver that records what it was sent, and the real Redis of this suite
(REDIS_URL, ci/test-backend.sh) for the heartbeat and queue-backlog checks. Nothing is mocked
between the probe and the receiver.
"""
from __future__ import annotations

import io
import json
import logging
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from PE.ops import observability as obs
from PE.ops.monitoring import probe


class _Server:
    """A real HTTP server on a free port; `status` is what GET answers, None = connection refused."""

    def __init__(self):
        outer = self
        self.status = 200
        self.received: list[dict] = []

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(outer.status)
                self.end_headers()

            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0))
                outer.received.append(json.loads(self.rfile.read(n)))
                self.send_response(204)
                self.end_headers()

            def log_message(self, *_a):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def servers():
    made = []

    def _make():
        s = _Server()
        made.append(s)
        return s

    yield _make
    for s in made:
        s.close()


def _cfg(checks, **kw):
    return {**probe.DEFAULTS, "webhooks": [{"url_env": "PE_TEST_ALERT_WEBHOOK"}], "checks": checks, **kw}


def test_an_outage_alerts_once_after_the_threshold_and_resolves(servers, monkeypatch):
    svc, sink = servers(), servers()
    monkeypatch.setenv("PE_TEST_ALERT_WEBHOOK", sink.url + "/hook")
    cfg = _cfg([{"name": "weespas-ready", "kind": "http", "url": svc.url + "/health/ready",
                 "runbook": "ops/RUNBOOKS.md#weespas-not-ready"}], failures_before_alert=2, repeat_after_s=600)
    state, out = {}, []
    assert probe.run_cycle(cfg, state, now=1000, emit=out.append) is True
    svc.status = 503
    assert probe.run_cycle(cfg, state, now=1030, emit=out.append) is False
    assert sink.received == []                                # one failure: below the threshold
    probe.run_cycle(cfg, state, now=1060, emit=out.append)
    assert [a["status"] for a in sink.received] == ["firing"]
    alert = sink.received[0]
    assert alert["check"] == "weespas-ready" and alert["severity"] == "critical"
    assert "HTTP 503" in alert["summary"] and alert["runbook"].endswith("#weespas-not-ready")
    assert alert["since"] == 1030 and "[FIRING]" in alert["text"]
    probe.run_cycle(cfg, state, now=1090, emit=out.append)    # still down: no repeat before 600 s
    assert len(sink.received) == 1
    probe.run_cycle(cfg, state, now=1700, emit=out.append)    # still down after repeat_after_s
    assert [a["status"] for a in sink.received] == ["firing", "firing"]
    svc.status = 200
    probe.run_cycle(cfg, state, now=1730, emit=out.append)
    assert [a["status"] for a in sink.received] == ["firing", "firing", "resolved"]
    probe.run_cycle(cfg, state, now=1760, emit=out.append)
    assert len(sink.received) == 3                            # healthy: silence


def test_a_dead_process_is_detected_as_unreachable(servers, monkeypatch):
    svc, sink = servers(), servers()
    monkeypatch.setenv("PE_TEST_ALERT_WEBHOOK", sink.url)
    url = svc.url + "/health/ready"
    svc.close()                                               # connection refused from now on
    cfg = _cfg([{"name": "commerce-ready", "kind": "http", "url": url, "timeout_s": 2}], failures_before_alert=1)
    probe.run_cycle(cfg, {}, now=1, emit=lambda *_: None)
    assert sink.received[0]["status"] == "firing" and "unreachable" in sink.received[0]["summary"]


def test_an_undeliverable_alert_is_reported_not_swallowed(servers, monkeypatch):
    svc = servers()
    svc.status = 500
    monkeypatch.delenv("PE_TEST_ALERT_WEBHOOK", raising=False)
    out = []
    probe.run_cycle(_cfg([{"name": "x", "kind": "http", "url": svc.url}], failures_before_alert=1),
                    {}, now=1, emit=out.append)
    events = [json.loads(o) for o in out]
    assert any(e["event"] == "alert.firing" and e["delivery_errors"] == ["PE_TEST_ALERT_WEBHOOK unset"]
               for e in events)


def test_backup_freshness(tmp_path, servers, monkeypatch):
    sink = servers()
    monkeypatch.setenv("PE_TEST_ALERT_WEBHOOK", sink.url)
    status = tmp_path / "latest.json"
    cfg = _cfg([{"name": "weespas-backup", "kind": "backup_status", "path": str(status), "max_age_s": 3600}],
               failures_before_alert=1)
    state = {}
    assert probe.run_cycle(cfg, state, now=10_000, emit=lambda *_: None) is False      # no file yet
    assert "no readable status file" in sink.received[-1]["summary"]
    status.write_text(json.dumps({"status": "ok", "recovery_point_epoch": 9_000}))
    assert probe.run_cycle(cfg, state, now=10_000, emit=lambda *_: None) is True
    assert sink.received[-1]["status"] == "resolved"
    assert probe.run_cycle(cfg, state, now=12_601, emit=lambda *_: None) is False      # 3601 s old
    assert "recovery point age 3601s" in sink.received[-1]["summary"]
    status.write_text(json.dumps({"status": "failed", "recovery_point_epoch": 12_600}))
    state.clear()
    assert probe.run_cycle(cfg, state, now=12_601, emit=lambda *_: None) is False
    assert "last backup failed" in sink.received[-1]["summary"]


@pytest.fixture
def real_redis():
    url = os.environ.get("REDIS_URL", "")
    import redis
    if not url:
        pytest.fail("REDIS_URL must name the suite's private Redis (ci/test-backend.sh weespas)")
    r = redis.Redis.from_url(url, decode_responses=True, socket_timeout=2)
    r.ping()
    yield url, r


def test_the_celery_heartbeat_is_written_by_the_task_and_read_by_the_probe(real_redis, monkeypatch, servers):
    import redis

    from PE.weespas.services import monitoring_tasks, otp_service
    url, r = real_redis
    sink = servers()
    monkeypatch.setenv("PE_TEST_ALERT_WEBHOOK", sink.url)
    monkeypatch.setattr(otp_service, "_client", redis.Redis.from_url(url, decode_responses=True))
    r.delete(monitoring_tasks.HEARTBEAT_KEY)
    cfg = _cfg([{"name": "celery-heartbeat", "kind": "redis_key_age", "redis_url": url,
                 "key": monitoring_tasks.HEARTBEAT_KEY, "max_age_s": 300}], failures_before_alert=1)
    state = {}
    assert probe.run_cycle(cfg, state, emit=lambda *_: None) is False
    assert "no heartbeat recorded" in sink.received[-1]["summary"]
    monitoring_tasks.heartbeat.run()                          # what a worker does every minute
    assert probe.run_cycle(cfg, state, emit=lambda *_: None) is True
    assert sink.received[-1]["status"] == "resolved"
    assert probe.run_cycle(cfg, state, now=time.time() + 301, emit=lambda *_: None) is False
    from PE.weespas.core.celery_app import celery_app
    sched = {e["task"]: e["schedule"] for e in celery_app.conf.beat_schedule.values()}
    assert sched["monitoring.heartbeat"].total_seconds() == 60


def test_queue_backlog(real_redis):
    url, r = real_redis
    key = "pe-test-backlog-" + os.urandom(4).hex()
    try:
        r.rpush(key, *["x"] * 5)
        cfg = _cfg([{"name": "backlog", "kind": "redis_list_len", "redis_url": url, "keys": [key], "max": 4}],
                   webhooks=[])
        out = []
        assert probe.run_cycle(cfg, {}, emit=out.append) is False
        assert f"deepest {key}=5 (max 4)" in out[-1]
        r.ltrim(key, 0, 2)
        assert probe.run_cycle(cfg, {}, emit=lambda *_: None) is True
    finally:
        r.delete(key)


def test_the_probe_cli_exit_status_and_persisted_state(tmp_path, servers, monkeypatch):
    svc = servers()
    cfg_path = tmp_path / "probe.json"
    cfg_path.write_text(json.dumps({"state_file": str(tmp_path / "state.json"), "webhooks": [],
                                    "checks": [{"name": "svc", "kind": "http", "url": svc.url}]}))
    assert probe.main(["--config", str(cfg_path), "--once"]) == 0
    svc.status = 503
    assert probe.main(["--config", str(cfg_path), "--once"]) == 1
    assert json.loads((tmp_path / "state.json").read_text())["svc"]["failures"] == 1
    cfg_path.write_text(json.dumps({"checks": [{"name": "bad", "kind": "nope"}]}))
    assert probe.main(["--config", str(cfg_path), "--once"]) == 2


# ---- logs: request ids and redaction ------------------------------------------------------------

def _b64(raw: bytes) -> str:
    import base64
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


# Credential-SHAPED values built at run time, so no credential-like literal sits in the source (the
# repository's secret scanner would rightly flag one). All are synthetic.
_FAKE_JWT = ".".join([_b64(b'{"alg":"RS256"}'), _b64(b'{"sub":"user-1","sid":"x"}'), _b64(b"signature-bytes")])
_FAKE_SECRET = "abcdefgh" + "12345678"


@pytest.mark.parametrize("secret, raw", [
    (_FAKE_JWT, "decode failed for " + _FAKE_JWT),
    ("Zk3j9QpL2mN8xR4tV6wY", "Authorization: Bearer Zk3j9QpL2mN8xR4tV6wY"),
    ("s3cr3t-p4ss", "connect postgresql+psycopg2://weespas_app:s3cr3t-p4ss@db:5432/weespas failed"),
    ("hunter22", 'payload {"password": "hunter22", "email": "a@b.c"}'),
    (_FAKE_SECRET, "X-Service-Secret" + "=" + _FAKE_SECRET),
    ("0123456789abcdef", "redis://:0123456789abcdef@cache:6379/0"),
    ("tok_live_9f8e7d6c", "retry with token=tok_live_9f8e7d6c&x=1"),
])
def test_credentials_never_reach_the_log_output(secret, raw):
    buf = io.StringIO()
    h = logging.StreamHandler(buf)
    h.addFilter(obs.RequestIdFilter())
    h.addFilter(obs.RedactingFilter())
    h.setFormatter(obs.JsonFormatter("weespas"))
    lg = logging.getLogger("pe.test.redaction")
    lg.addHandler(h)
    lg.propagate = False
    try:
        lg.warning("%s", raw)
        try:
            raise RuntimeError(raw)
        except RuntimeError:
            lg.exception("failure")
    finally:
        lg.removeHandler(h)
    out = buf.getvalue()
    assert secret not in out, out
    assert "[REDACTED" in out
    for line in out.strip().splitlines():
        assert json.loads(line)["service"] == "weespas"


def test_request_ids_are_propagated_and_logged(caplog):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    seen = []
    app = FastAPI()

    @app.get("/items/{item_id}")
    def item(item_id: str):
        logging.getLogger("pe.test.handler").warning("handling")
        return {"rid": obs.request_id_var.get()}

    app.add_middleware(obs.RequestContext, on_complete=lambda *a: seen.append(a))
    c = TestClient(app)
    caplog.set_level(logging.INFO)
    r = c.get("/items/secret-looking-id?token=abc", headers={"X-Request-ID": "caller-req-0001"})
    assert r.headers["x-request-id"] == "caller-req-0001" == r.json()["rid"]
    rec = [x for x in caplog.records if x.name == "pe.access"][-1]
    assert rec.route == "/items/{item_id}" and rec.status == 200 and rec.method == "GET"
    assert "secret-looking-id" not in rec.getMessage() and "token" not in json.dumps(rec.__dict__, default=str)
    assert seen[-1][:3] == ("GET", "/items/{item_id}", 200)
    r2 = c.get("/items/1", headers={"X-Request-ID": "bad id with spaces\r\n"})
    assert r2.headers["x-request-id"] != "bad id with spaces" and len(r2.headers["x-request-id"]) == 32
    assert c.get("/nope").headers["x-request-id"]
    assert seen[-1][1:3] == ("<unmatched>", 404)


# ---- the Weespas app: readiness and metrics -----------------------------------------------------

@pytest.fixture
def client():
    from fastapi.testclient import TestClient

    from PE.weespas.main import app
    return TestClient(app)


def test_metrics_are_off_without_a_token_and_bearer_only_with_one(client, monkeypatch):
    from PE.weespas.core.config import settings
    monkeypatch.setattr(settings, "metrics_token", "")
    assert client.get("/metrics").status_code == 404
    monkeypatch.setattr(settings, "metrics_token", "m" * 40)
    assert client.get("/metrics").status_code == 401
    assert client.get("/metrics", headers={"Authorization": "Bearer wrong"}).status_code == 401
    client.get("/health")
    r = client.get("/metrics", headers={"Authorization": "Bearer " + "m" * 40})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/plain")
    body = r.text
    assert 'weespas_http_requests_total{method="GET",route="/health",status="200"}' in body
    assert "weespas_http_request_duration_seconds_bucket" in body
    assert 'weespas_db_pool_connections{pool="request",state="size"}' in body
    assert "m" * 40 not in body


def test_readiness_names_the_failing_dependency(client, monkeypatch):
    from PE.weespas.core import health
    from PE.weespas.services import otp_service, session_authority
    monkeypatch.setitem(health.STATE, "schema", "verified")
    monkeypatch.setattr(session_authority, "primary_reachable", lambda db: {"primary": True})

    class _Up:
        def ping(self):
            return True

    class _Down:
        def ping(self):
            raise ConnectionError("redis://:pw@x")

    monkeypatch.setattr(otp_service, "_redis", lambda: _Up())
    r = client.get("/health/ready")
    assert r.status_code == 200 and r.json() == {"status": "ready", "checks": {
        "database": "ok", "redis": "ok", "schema": "verified"}}
    monkeypatch.setattr(otp_service, "_redis", lambda: _Down())
    r = client.get("/health/ready")
    assert r.status_code == 503 and r.json()["checks"]["redis"] == "unavailable (ConnectionError)"
    assert "pw" not in r.text
    monkeypatch.setattr(otp_service, "_redis", lambda: _Up())
    monkeypatch.setitem(health.STATE, "schema", "not checked")
    assert client.get("/health/ready").status_code == 503


def test_task_failures_are_logged_without_their_arguments(caplog):
    from celery.signals import task_failure
    caplog.set_level(logging.ERROR, logger="pe.celery")

    class _T:
        name = "billing.reconcile_pending"

    task_failure.send(sender=_T(), task_id="t-1", exception=ValueError("+254700000001 token=abc"),
                      args=("+254700000001",), kwargs={})
    rec = [r for r in caplog.records if r.name == "pe.celery"][-1]
    msg = rec.getMessage()
    assert msg == "celery.task_failed task=billing.reconcile_pending id=t-1 exc=ValueError"
