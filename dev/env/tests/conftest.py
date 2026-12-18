"""dev/env tests: every test gets its own DISPOSABLE cluster (stack.Cluster). No test is ever skipped: a missing
PostgreSQL server or service environment is a failure. The Owner-backup scenario needs the backup directory
(PE_ENV_OWNER_BACKUP_DIR, a private file outside the repository): without it that FILE is not collected at all — it is
then simply not part of the run (and must not be reported as run)."""
from __future__ import annotations

import os

import pytest

from . import stack

collect_ignore = [] if os.environ.get("PE_ENV_OWNER_BACKUP_DIR") else ["test_owner_backup_upgrade.py"]


@pytest.fixture
def cluster():
    c = stack.Cluster()
    try:
        yield c
    finally:
        c.destroy()


@pytest.fixture(scope="module")
def shared_cluster():
    c = stack.Cluster()
    try:
        yield c
    finally:
        c.destroy()


@pytest.fixture(scope="session")
def golden():
    """ONE fresh cluster brought to READY by the tool under test (dev/env upgrade, with throwaway development keys),
    then stopped cleanly. Tests that start from a ready environment work on private copies of it (`ready`)."""
    c = stack.Cluster()
    try:
        c.write_env(extra=c.keys())
        r = c.tool("upgrade")
        assert r.returncode == 0, stack.show(r)
        assert "RESULT: READY" in r.stdout
        c.stop("fast")
        yield c
    finally:
        c.destroy()


@pytest.fixture
def ready(golden):
    c = stack.Cluster(clone_of=golden)
    try:
        c.write_env(extra=c.keys())
        yield c
    finally:
        c.destroy()
