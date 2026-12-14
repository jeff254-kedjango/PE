"""A broker outage must not stall the request that publishes a task.

safe_delay() (services/celery_helpers.py) is called from request handlers and falls
back to running the task inline when `.delay()` raises. That only protects the request
if `.delay()` fails FAST: kombu's Redis transport has no connect timeout by default, so
against an unreachable broker each publish attempt blocked for the kernel's TCP connect
timeout (measured: minutes) times the publish retries.
"""
import os

from PE.weespas.core.celery_app import celery_app


def test_broker_connect_is_bounded():
    opts = celery_app.conf.broker_transport_options or {}
    assert 0 < float(opts.get("socket_connect_timeout", 0)) <= 5
    assert 0 < float(celery_app.conf.redis_socket_connect_timeout or 0) <= 5


def test_publish_retries_are_bounded():
    policy = celery_app.conf.task_publish_retry_policy or {}
    assert policy.get("max_retries") is not None and policy["max_retries"] <= 1


def test_test_suite_never_publishes_to_a_local_stack():
    """A test's .delay() must not reach the developer's running workers (they write to the real database)."""
    url = str(celery_app.conf.broker_url or "")
    assert url.startswith("memory://") or os.environ.get("WEESPAS_TEST_CELERY_BROKER_URL"), url
