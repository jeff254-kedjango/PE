"""Celery application — production-hardened.

Queues are split by workload class so a slow analytics job can never delay
an OTP. The beat_schedule is populated in two passes (Phase 3 + Phase 4 in
Celery_Audit.md). Until then, the schedule is empty — Beat starts cleanly
but does nothing.
"""
from __future__ import annotations

import os

from celery import Celery
from celery.schedules import crontab
from datetime import timedelta

from PE.weespas.core.config import settings

celery_app = Celery(
    "weespas_tasks",
    broker=settings.celery_broker_url,
    backend=settings.celery_result_backend,
    # Fully-qualified module paths. These MUST match how the rest of the codebase
    # imports these modules (`from PE.weespas.services...`). They were previously
    # listed as bare "services.*", which made Python load each file TWICE under two
    # distinct module objects — one per name — so module-level state was duplicated
    # (e.g. property_tasks.POPULAR_CITIES existed as two separate lists) and any task
    # without an explicit `name=` registered under whichever identity imported it.
    include=[
        # Phase 0 — existing
        "PE.weespas.services.image_processing",
        "PE.weespas.services.personalization_tasks",
        # Phase 1
        "PE.weespas.services.auth_tasks",
        "PE.weespas.services.analytics_tasks",
        # Phase 2
        "PE.weespas.services.session_tasks",
        # Phase 4
        "PE.weespas.services.property_tasks",
        # Billing — M-Pesa reconciliation sweep
        "PE.weespas.services.billing_tasks",
        # §8 — metering write-offload + company-detection scoring beat job
        "PE.weespas.services.metering_service",
        "PE.weespas.services.policy_tasks",
        # InSAR footprint-verification of a listing on upload (→ status + inbox)
        "PE.weespas.services.insar_verify_tasks",
        # Monitoring — the beat → broker → worker heartbeat (ops/monitoring/probe.py)
        "PE.weespas.services.monitoring_tasks",
        # Property documents — the daily floor-plan retention sweep (reminders + the six-month rule)
        "PE.weespas.services.property_document_tasks",
    ],
)

celery_app.conf.update(
    # Serialization
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="Africa/Nairobi",
    enable_utc=True,
    # Reliability
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    # Time limits — a hung task (a wedged feed pull, a stuck media encode) must
    # never pin a worker forever. Weespas tasks are short (OTP, analytics, feeds,
    # media), so the soft limit raises SoftTimeLimitExceeded (catchable → cleanup)
    # well before the hard limit SIGKILLs the worker as a backstop. Env-overridable.
    task_soft_time_limit=int(os.environ.get("CELERY_TASK_SOFT_TIME_LIMIT", "120")),
    task_time_limit=int(os.environ.get("CELERY_TASK_TIME_LIMIT", "180")),
    # Publishing is done from REQUEST handlers (services/celery_helpers.safe_delay:
    # metering, notifications, fan-out), and safe_delay's inline fallback only helps if
    # `.delay()` FAILS. Kombu's Redis transport has no connect timeout by default, so an
    # unreachable broker blocked each publish attempt for the kernel's TCP connect
    # timeout — times the publish retries — before falling back, stalling the request.
    # Bound it: a short connect/read timeout and a single publish retry, so a broker
    # outage costs a request a few seconds and degrades to the inline path.
    broker_transport_options={
        "socket_connect_timeout": float(os.environ.get("CELERY_BROKER_CONNECT_TIMEOUT", "2")),
    },
    redis_socket_connect_timeout=float(os.environ.get("CELERY_BROKER_CONNECT_TIMEOUT", "2")),
    task_publish_retry_policy={
        "max_retries": 1, "interval_start": 0, "interval_step": 0.2, "interval_max": 0.2,
    },
    # Throughput — workers prefetch 4 tasks per concurrency slot. Tuned for
    # short tasks (OTP, log writes, cache invalidations) where overhead per
    # fetch matters more than fairness across queues.
    worker_prefetch_multiplier=4,
    # Queue routing — one queue per workload class so analytics never blocks
    # an OTP. Workers in scripts/run_workers.sh subscribe to a single queue.
    task_default_queue="default",
    task_routes={
        "auth.*":         {"queue": "auth"},
        "analytics.*":    {"queue": "analytics"},
        "feeds.*":        {"queue": "feeds"},
        "media.*":        {"queue": "media"},
        "session.*":      {"queue": "default"},
        # Legacy task names from the original 2 modules — keep on default
        # so existing image/video uploads continue to work unchanged.
        "process_property_image":         {"queue": "media"},
        "process_property_images_batch":  {"queue": "media"},
        "process_property_video":         {"queue": "media"},
    },
    # Beat schedule — populated by Phase 3 (analytics) + Phase 4 (feeds).
    # Until each feature flag flips on, these tasks are no-ops at the
    # router layer; Beat firing them is harmless.
    beat_schedule={
        # ---- Phase 3: analytics aggregators ----
        "summary-hourly":             {"task": "analytics.aggregate_summary",     "schedule": crontab(minute=7),  "args": ["30d"]},
        "summary-hourly-all":         {"task": "analytics.aggregate_summary",     "schedule": crontab(minute=8),  "args": ["all"]},
        "categories-hourly":          {"task": "analytics.aggregate_categories",  "schedule": crontab(minute=12), "args": ["30d"]},
        "prices-hourly":              {"task": "analytics.aggregate_prices",      "schedule": crontab(minute=17), "args": ["30d"]},
        "heatmaps-hourly":            {"task": "analytics.aggregate_heatmaps",    "schedule": crontab(minute=22), "args": ["30d"]},
        "engagement-daily":           {"task": "analytics.compute_engagement",    "schedule": crontab(hour=2, minute=15), "args": ["30d"]},
        "agent-rank-hourly":          {"task": "analytics.compute_agent_rank",    "schedule": crontab(minute=27), "args": ["30d"]},
        "agent-funnel-hourly":        {"task": "analytics.compute_agent_funnel",  "schedule": crontab(minute=32), "args": ["30d"]},
        "listing-benchmarks-nightly": {"task": "analytics.compute_listing_benchmarks", "schedule": crontab(hour=3, minute=0), "args": ["30d"]},
        "agent-prop-counts":          {"task": "analytics.refresh_agent_prop_counts",  "schedule": timedelta(minutes=5)},
        # Staff-eligibility precompute — backs the "Become Staff" gate on
        # ProfilePage. 15-min cadence: eligibility moves slowly (a 91st-day
        # crossover is only meaningful once per agent), so paying more
        # frequent SQL scans here would be pure waste. See
        # `services/analytics_tasks.py:refresh_staff_eligibility` for
        # full rationale.
        "staff-eligibility":          {"task": "analytics.refresh_staff_eligibility", "schedule": timedelta(minutes=15)},
        # ---- Phase 4: feed warmers ----
        "featured-warm":              {"task": "feeds.warm_featured",            "schedule": timedelta(minutes=10)},
        "popular-anon-feeds":         {"task": "feeds.warm_popular_anon_feeds",  "schedule": timedelta(minutes=2)},
        "trending-counts":            {"task": "feeds.warm_trending_counts",     "schedule": timedelta(minutes=5)},
        # Housekeeping: demote featured promotions whose expiry has passed (the read
        # path already hides them; this just keeps the stored flag honest). Off-:00.
        "featured-expire":            {"task": "feeds.expire_featured",          "schedule": crontab(minute="9,39")},
        # ---- Billing: reconcile STK payments whose callback was lost ----
        # No-op when billing isn't configured; cheap (bounded batch, only pending
        # intents in a 90s–1h age window). 2-min cadence keeps a paid-but-uncallback'd
        # user waiting at most ~2 min for their window.
        "billing-reconcile":          {"task": "billing.reconcile_pending",       "schedule": timedelta(minutes=2)},
        # ---- §8: company-detection — recompute usage profiles ----
        # Slow cadence: commercial-scale use is a rolling pattern, not per-request.
        # Bounded — only recomputes users with a commercial event in the window.
        "usage-profiles":             {"task": "policy.recompute_usage_profiles", "schedule": timedelta(minutes=30)},
        # ---- Monitoring: end-to-end liveness of beat + broker + a default-queue worker ----
        "monitoring-heartbeat":       {"task": "monitoring.heartbeat",            "schedule": timedelta(minutes=1)},
        # ---- Property documents: floor-plan reminders and the six-month retention rule ----
        # Daily, at a quiet minute (03:40 Africa/Nairobi). Idempotent: each reminder is sent once
        # and a deletion happens once, so a missed or repeated run changes nothing else.
        "documents-retention-sweep":  {"task": "documents.retention_sweep",       "schedule": crontab(hour=3, minute=40)},
    },
    # Result expiry — we mostly use ignore_result=True; keep what remains short.
    result_expires=3600,
)


# ---- Worker start-up: the same database verification as the API (core/schema_check.py) ------------
# A Celery worker / beat is a runtime database consumer like the API: in production
# (DATABASE_SCHEMA_STARTUP=verify) it refuses to start unless the schema is at this release, the
# guard triggers are in force and DATABASE_URL connects as a restricted runtime role (the separated
# model gives the workers their own: weespas_worker — ops/README.md). Workers never create tables.
from celery.signals import worker_init  # noqa: E402


@worker_init.connect
def _verify_database_on_worker_start(**_kw) -> None:
    if settings.schema_startup_mode != "verify":
        return
    from PE.weespas.core.database import engine
    from PE.weespas.core.schema_check import DatabaseNotReady, verify_database
    from sqlalchemy.exc import SQLAlchemyError
    try:
        verify_database(engine)
    except (DatabaseNotReady, SQLAlchemyError) as exc:
        # Celery's signal dispatch logs and SWALLOWS an Exception from a receiver; SystemExit is not
        # one, so this stops the worker before it consumes a task. An unreachable database is a
        # refusal too: the credential was never checked (the supervisor restarts the worker).
        raise SystemExit(f"weespas worker refusing to start: {type(exc).__name__}: "
                         f"{getattr(exc, 'findings', None) or 'database unreachable'}") from exc
    finally:
        # worker_init runs in the MAIN process, before the prefork pool forks its children. The
        # connection the check used stays in the pool, and every child would inherit it: several
        # processes on ONE PostgreSQL session — interleaved protocol, wrong results, "PGRES_TUPLES_OK
        # and no message", hung tasks, an INSERT that commits or rolls back inside another task's
        # transaction (found on real workers: dev/e2e/celery_worker_check.py, M7 §12). Close it here.
        engine.dispose()


# ---- Each pool child opens its own database connections ------------------------------------------------
# Belt and braces for anything else the main process may have connected before the fork: a child
# forgets (never closes — the parent may still use them) every inherited pooled connection.
from celery.signals import worker_process_init  # noqa: E402


@worker_process_init.connect
def _fresh_database_pools_in_child(**_kw) -> None:
    from PE.weespas.core.database import authority_engine, engine
    for eng in (engine, authority_engine):
        eng.dispose(close=False)



# ---- Failure visibility (ops/README.md, "Monitoring") -------------------------------------------------
# One structured line per failed or retried task — task name, id and exception TYPE only (arguments
# and messages can carry phone numbers or tokens) — for log-based alerting (ops/RUNBOOKS.md).
import logging as _logging  # noqa: E402

from celery.signals import task_failure, task_retry  # noqa: E402

_task_log = _logging.getLogger("pe.celery")


@task_failure.connect
def _log_task_failure(sender=None, task_id=None, exception=None, **_kw) -> None:
    _task_log.error("celery.task_failed task=%s id=%s exc=%s", getattr(sender, "name", sender), task_id,
                    type(exception).__name__)


@task_retry.connect
def _log_task_retry(sender=None, request=None, reason=None, **_kw) -> None:
    _task_log.warning("celery.task_retry task=%s id=%s reason=%s", getattr(sender, "name", sender),
                      getattr(request, "id", None), type(reason).__name__)


if (settings.app_env or "").strip().lower() not in {"development", "test"} or os.environ.get("LOG_FORMAT"):
    from celery.signals import setup_logging  # noqa: E402

    @setup_logging.connect
    def _structured_worker_logs(**_kw) -> None:
        """Connected = Celery leaves logging to us: the same JSON + redaction as the API."""
        from PE.ops.observability import configure_logging
        configure_logging("weespas-worker")
