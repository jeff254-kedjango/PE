"""The seeder's tests: DISPOSABLE PostgreSQL only (and a disposable Redis where an order needs the denylist).

Run (Commerce virtualenv; the cluster and Redis from ci/lib.sh — see dev/seed/tests/run.sh):
    PE_SEED_TEST_PG_PORT=<port of a pe_start_pg cluster> [PE_SEED_TEST_REDIS_URL=redis://127.0.0.1:<port>/0] \
    python -m pytest dev/seed/tests

Without PE_SEED_TEST_PG_PORT the suite fails (never skips, never falls back to a standing database).
"""
from __future__ import annotations

import os
import subprocess  # nosec B404 — this checkout's seeder CLI, list argv
import sys
import uuid
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import stack as S


def _port() -> int:
    raw = os.environ.get("PE_SEED_TEST_PG_PORT", "").strip()
    if not raw:
        pytest.fail("PE_SEED_TEST_PG_PORT is not set: the seeder tests need a DISPOSABLE cluster (ci/lib.sh pe_start_pg)")
    port = int(raw)
    if port in (5432, 5433):
        pytest.fail("PE_SEED_TEST_PG_PORT names a standing cluster — refused")
    return port


@pytest.fixture(scope="session")
def templates(tmp_path_factory):
    cluster = S.Cluster(_port())
    return S.build_templates(cluster, tmp_path_factory.mktemp("seedwork"))


@pytest.fixture
def stack(templates, request):
    marker = getattr(request, "param", S.MARKER)
    st = S.clone(templates, uuid.uuid4().hex[:10], marker=marker)
    yield st
    S.drop(st)


@pytest.fixture
def redis_url():
    return os.environ.get("PE_SEED_TEST_REDIS_URL", "")


class Cli:
    def __init__(self, stack, state_dir, redis_url=""):
        self.stack, self.state_dir, self.redis_url = stack, state_dir, redis_url

    def env(self, **extra):
        return self.stack.seeder_env(state_dir=str(self.state_dir), redis_url=self.redis_url, **extra)

    def __call__(self, *args, py="commerce", env=None, timeout=1200):
        e = env if env is not None else self.env()
        return subprocess.run([S.python(py), "-m", "PE.dev.seed", *args], env=e, capture_output=True, text=True,
                              cwd=S.import_root(), timeout=timeout)  # nosec B603


@pytest.fixture
def cli(stack, tmp_path, redis_url):
    return Cli(stack, tmp_path / "state", redis_url)
