"""Connections to commerce's PostgreSQL are bounded (core/database.connect_args).

Without these, a database host that stops answering blocks a new connection for the kernel's SYN
retries (~130 s) and a query on an established one until TCP retransmission gives up (~15 min):
every request thread waits and commerce stops answering. The behaviour itself — a vanished
database becomes an error in seconds — is exercised against real PostgreSQL with packet loss by
dev/e2e/db_partition_check.py; this pins the settings that produce it.
"""
from PE.commerce.core import database
from PE.commerce.core.config import settings


def test_postgres_connections_get_a_connect_timeout_and_liveness_bounds():
    args = database.connect_args("postgresql+psycopg2://u@db.internal/commerce")
    assert args["connect_timeout"] >= 1
    assert args["keepalives"] == 1 and args["keepalives_idle"] >= 1 and args["keepalives_interval"] >= 1
    assert args["tcp_user_timeout"] == settings.db_tcp_user_timeout_ms > 0


def test_sqlite_gets_none():
    assert database.connect_args("sqlite://") == {}


def test_a_database_that_cannot_be_reached_is_a_503_not_a_500(client):
    """main.py database_unavailable: the real driver error of an unreachable PostgreSQL becomes
    503 + Retry-After — predictable for clients and monitoring — instead of an unhandled 500."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from PE.commerce.core.database import get_db
    from PE.commerce.main import app

    dead = create_engine("postgresql+psycopg2://nobody@127.0.0.1:1/none", connect_args={"connect_timeout": 1})

    def _dead_db():
        db = Session(bind=dead)
        try:
            yield db
        finally:
            db.close()
    app.dependency_overrides[get_db] = _dead_db
    r = client.get("/api/v1/me/saves")
    assert r.status_code == 503, (r.status_code, r.text)
    assert r.headers.get("retry-after") == "2"
    dead.dispose()
