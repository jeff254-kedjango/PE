"""The Owner's own pre-migration backup, restored into a DISPOSABLE cluster shaped like the standing development
cluster (the role model already provisioned cluster-wide, the legacy login role `commerce`, a `postgres` superuser,
databases owned by their owner roles with PUBLIC's CONNECT revoked, no Weespas database), then upgraded by the one
command.

Collected only when PE_ENV_OWNER_BACKUP_DIR names the directory holding commerce.dump and twin.dump (conftest.py): the
backup is a private file outside the repository. The standing cluster itself is never contacted.
"""
from __future__ import annotations

import subprocess  # nosec B404 — pg_restore of the given dump files into the test's own cluster
from pathlib import Path

import pytest

from PE.ops.db import privileges as P

from . import stack
from .stack import show

BACKUP = stack.OWNER_BACKUP_DIR
COUNTED = {"commerce": ("shops", "sellers", "listings", "users_cache", "orders", "businesses"),
           "twin": ("twin_schema_migrations", "admin_unit", "asset", "m4_run", "identity_admission",
                    "identity_policy")}


def _restore(c: stack.Cluster, service: str) -> None:
    model = P.MODELS[service]
    dump = BACKUP / f"{service}.dump"
    assert dump.is_file(), f"{dump} is missing (PE_ENV_OWNER_BACKUP_DIR)"
    c.createdb(service)
    r = subprocess.run([str(c.bin / "pg_restore"), "-h", "127.0.0.1", "-p", str(c.port), "-U", "pe", "-d", service,  # nosec B603
                        "--exit-on-error", str(dump)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-3000:]
    # the database-level state a dump does not carry (as `provision` left it on the standing cluster)
    stmts = [f"ALTER DATABASE {service} OWNER TO {model.owner}", f"REVOKE ALL ON DATABASE {service} FROM PUBLIC"]
    stmts += [f"GRANT CONNECT ON DATABASE {service} TO {r_}" for r_ in model.login_roles]
    if service == "commerce":
        stmts.append("GRANT CONNECT ON DATABASE commerce TO commerce")
    c.sql("postgres", *stmts)
    # … and the schema's owner: a PostgreSQL 14 dump carries the ACL of schema public but not its ownership (on the
    # standing cluster it is the owner role — read there by the doctor: "ownership schema: <svc>_owner")
    c.sql(service, f"ALTER SCHEMA public OWNER TO {model.owner}")
    # … and PostGIS's two composite types, which `provision` hands to the owner role and an extension restore
    # re-creates as the restoring superuser (standing cluster, read-only: geometry_dump / valid_detail are owned by
    # <svc>_owner in both databases)
    c.sql(service, f"ALTER TYPE public.geometry_dump OWNER TO {model.owner}",
          f"ALTER TYPE public.valid_detail OWNER TO {model.owner}")


# The reference table the migrations themselves ADD rows to (0025 – 0028 register data sources): an exact row count
# cannot hold across an upgrade, so the property asserted is the one that matters — no pre-existing row disappears.
REFERENCE_KEYS = {"data_source": "source_id"}      # 0025 – 0028 each INSERT sources; no migration after 0015 adds a policy


def _reference_rows(c: stack.Cluster) -> dict:
    return {t: {r[0] for r in c.sql("twin", f"SELECT {key} FROM {t}")}  # nosec B608 — fixed names
            for t, key in REFERENCE_KEYS.items()}


def _counts(c: stack.Cluster) -> dict:
    out = {}
    for db, tables in COUNTED.items():
        for t in tables:
            if c.scalar(db, f"SELECT to_regclass('public.{t}') IS NOT NULL"):
                out[f"{db}.{t}"] = c.scalar(db, f"SELECT count(*) FROM {t}")  # nosec B608 — fixed names
    return out


@pytest.fixture
def standing_copy(cluster):
    c = cluster
    c.sql("postgres", "CREATE ROLE postgres SUPERUSER LOGIN", "CREATE ROLE commerce LOGIN")
    for service in ("commerce", "twin", "weespas"):          # the roles are cluster-wide: create them once
        c.createdb(f"roles_{service}")
        c.provision(service, f"roles_{service}")
        c.sql("postgres", f"DROP DATABASE roles_{service}", autocommit=True)
    _restore(c, "commerce")
    _restore(c, "twin")
    return c


def test_the_owners_backup_upgrades_with_the_migration_credentials_alone_and_keeps_every_row(standing_copy):
    c = standing_copy
    c.write_env(admin=False)                                 # no superuser: what the Owner has day to day
    rows, ref = _counts(c), _reference_rows(c)
    assert rows["commerce.shops"] > 0 and rows["twin.twin_schema_migrations"] > 0, rows
    assert ref["data_source"], ref

    d = c.tool("doctor")
    assert d.returncode == 1, show(d)
    for needle in ("BEHIND", "database 'weespas' does not exist on 127.0.0.1",
                   "other login roles with CONNECT: commerce"):
        assert needle in d.stdout, f"missing {needle!r}\n{show(d)}"

    r = c.tool("upgrade", "--only", "twin", "--only", "commerce")
    assert r.returncode == 0, show(r)
    assert r.stdout.count("not needed") == 2 and "FAILED" not in r.stdout
    assert "twin: migrate apply" in r.stdout and "commerce: db_migrate apply" in r.stdout
    assert r.stdout.count("VERDICT     READY") == 2
    assert _counts(c) == {**rows, "twin.twin_schema_migrations": _counts(c)["twin.twin_schema_migrations"]}
    after_ref = _reference_rows(c)
    for t in REFERENCE_KEYS:
        assert ref[t] <= after_ref[t], f"{t}: pre-existing reference rows disappeared: {sorted(ref[t] - after_ref[t])}"
    from PE.twin import migrate as M
    assert c.scalar("twin", "SELECT max(version) FROM twin_schema_migrations") == M.latest_version()

    before = c.fingerprint()
    again = c.tool("upgrade", "--only", "twin", "--only", "commerce")
    assert again.returncode == 0, show(again)
    assert c.fingerprint() == before                         # re-run: no change

    # Weespas: the cluster has the roles but no database — without a superuser the run refuses, and says what to do
    r = c.tool("upgrade")
    assert r.returncode == 3 and "weespas" in r.stderr and "PE_DEV_DB_ADMIN_URL" in r.stderr, show(r)
    assert c.fingerprint() == before


def test_the_owners_backup_plus_a_superuser_url_becomes_fully_ready_in_one_command(standing_copy):
    c = standing_copy
    c.write_env(extra={k: v for k, v in c.keys().items() if "WEESPAS_API" in k})   # the authority key is in the dump
    rows, ref = _counts(c), _reference_rows(c)
    r = c.tool("upgrade")
    assert r.returncode == 0, show(r)
    after_ref = _reference_rows(c)
    for t in REFERENCE_KEYS:
        assert ref[t] <= after_ref[t], f"{t}: pre-existing reference rows disappeared: {sorted(ref[t] - after_ref[t])}"
    assert "weespas: create database weespas" in r.stdout and "weespas: db_migrate install" in r.stdout
    assert "RESULT: READY" in r.stdout and r.stdout.count("VERDICT     READY") == 3
    after = _counts(c)
    assert {k: v for k, v in after.items() if k != "twin.twin_schema_migrations"} == \
           {k: v for k, v in rows.items() if k != "twin.twin_schema_migrations"}
    before = c.fingerprint()
    again = c.tool("upgrade")
    assert again.returncode == 0 and "RESULT: READY" in again.stdout, show(again)
    assert c.fingerprint() == before
    assert Path(BACKUP / "commerce.dump").stat().st_size > 0   # the backup itself was only read
