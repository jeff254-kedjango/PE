"""The background-job heartbeat (ops/README.md, "Monitoring").

Beat schedules `monitoring.heartbeat` every minute; a worker running it stamps the current time
into Redis. ops/monitoring/probe.py alerts when that stamp is older than its threshold — which
catches, end to end, a dead beat, a broker that does not deliver, no worker consuming the
`default` queue, or a backlog so deep that a one-minute task waits minutes. No database access,
no arguments, nothing personal.
"""
from __future__ import annotations

import time

from PE.weespas.core.celery_app import celery_app

HEARTBEAT_KEY = "pe:monitor:celery_heartbeat"


@celery_app.task(name="monitoring.heartbeat", ignore_result=True)
def heartbeat() -> None:
    from PE.weespas.services.otp_service import _redis
    _redis().set(HEARTBEAT_KEY, f"{time.time():.3f}", ex=86400)
