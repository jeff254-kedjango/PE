"""The prefork worker must never share one database connection between processes.

Found on real Celery workers (dev/e2e/celery_worker_check.py, M7 §12): `worker_init` verifies the database
(core/schema_check.verify_database) in the worker's MAIN process, before the prefork pool forks its
children, and the connection it used stayed in the pool. Every child inherited it, so two children ran their
tasks over ONE PostgreSQL session: `metering.record_event` reported success while its row was never written
(its INSERT ran inside another task's transaction, which rolled back), `policy.recompute_usage_profiles`
failed with "error with status PGRES_TUPLES_OK and no message from the libpq", and `insar.verify_listing`
hung until the soft time limit. The parent now closes its pool after the check, and each child drops any
inherited pooled connection at `worker_process_init`.
"""
from __future__ import annotations

import pytest
from celery.signals import worker_process_init

from PE.weespas.core import celery_app as celery_module
from PE.weespas.core import database, schema_check


class _Engine:
    def __init__(self):
        self.dispose_calls = []

    def dispose(self, close=True):
        self.dispose_calls.append(close)


@pytest.fixture
def verify_mode(monkeypatch):
    monkeypatch.setattr(type(celery_module.settings), "schema_startup_mode", property(lambda self: "verify"))
    fake = _Engine()
    monkeypatch.setattr(database, "engine", fake)
    return fake


def test_worker_init_closes_the_pool_it_used_before_the_fork(verify_mode, monkeypatch):
    seen = []
    monkeypatch.setattr(schema_check, "verify_database", lambda eng: seen.append(eng))
    celery_module._verify_database_on_worker_start()
    assert seen == [verify_mode]
    assert verify_mode.dispose_calls == [True]          # closed in the parent: nothing left to inherit


def test_worker_init_closes_the_pool_when_it_refuses_to_start(verify_mode, monkeypatch):
    def refuse(_eng):
        raise schema_check.DatabaseNotReady(["role is a superuser"])
    monkeypatch.setattr(schema_check, "verify_database", refuse)
    with pytest.raises(SystemExit):
        celery_module._verify_database_on_worker_start()
    assert verify_mode.dispose_calls == [True]


def test_each_pool_child_forgets_inherited_connections(monkeypatch):
    req, auth = _Engine(), _Engine()
    monkeypatch.setattr(database, "engine", req)
    monkeypatch.setattr(database, "authority_engine", auth)
    receivers = [r() if callable(r) else r for _, r in worker_process_init.receivers]
    assert any(getattr(r, "__name__", "") == "_fresh_database_pools_in_child" for r in receivers)
    celery_module._fresh_database_pools_in_child()
    # close=False: drop the references without closing sockets the parent process may still use.
    assert req.dispose_calls == [False] and auth.dispose_calls == [False]
