"""Unit tests (no PostgreSQL server) of the database production-readiness controls —
docs/production-readiness/DATABASE_REMEDIATION_REPORT.md. The server-side behaviour of the same code
is proven in tests/postgres/ (test_provisioning_safety, test_legacy_adoption, test_backup_hardening).
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import secrets
import time
from pathlib import Path

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, text

from PE.ops import preflight
from PE.ops.backup import pg_backup
from PE.ops.db import connection_security as CS
from PE.ops.db import privileges as P

VERSIONS = Path(__file__).resolve().parents[1] / "migrations" / "versions"


# ---- role model ------------------------------------------------------------------------------

def test_role_model_counts_and_shape():
    # COMMERCE: the separated runtime roles of the Commerce isolation work (owner decisions OD-27 / OD-28,
    # 2026-12-05) — 4 readwrite and 2 readonly roles besides owner, migrator and backup.
    # + the NOLOGIN <service>_verifier (M7 security hardening, 2026-12-06): it owns the database assertion verifier
    # (schema pe_auth) and nothing else — docs/production-readiness/DATABASE_IDENTITY_ASSERTIONS.md. Its privileges on
    # a real database: tests/postgres/test_verifier_role_boundary.py.
    assert P.WEESPAS.all_roles == ("weespas_owner", "weespas_migrator", "weespas_app", "weespas_worker",
                                   "weespas_authority", "weespas_backup", "weespas_verifier")
    assert len(P.COMMERCE.all_roles) == 10 and P.COMMERCE.all_roles[-1] == "commerce_verifier"
    for m in (P.WEESPAS, P.COMMERCE):
        # the verifier is not a credential anything connects with, and not one of the roles that receive table grants
        assert m.verifier and m.verifier not in m.login_roles and m.verifier not in m.runtime
        assert m.verifier not in (m.owner, m.migrator, m.backup, *m.readwrite, *m.readonly, *m.submitter_roles)
        assert m.with_prefix("x_").verifier == "x_" + m.verifier
    assert P.WEESPAS.readwrite == ("weespas_app", "weespas_worker") and P.WEESPAS.readonly == ("weespas_authority",)
    assert P.COMMERCE.readwrite == ("commerce_app", "commerce_sweeper", "commerce_references", "commerce_staff")
    # WP-C8 (M8): the two read-only purpose roles became submitters of ONE table — they read as before and may INSERT
    # only their own purpose record (service_purpose_records, AC-C8-8: every cross-shop service operation is recorded)
    assert P.COMMERCE.readonly == () and P.COMMERCE.submitter_roles == ("commerce_ranking", "commerce_weesstock")
    assert {r: P.COMMERCE.submitter_tables(r) for r in P.COMMERCE.submitter_roles} == {
        "commerce_ranking": ("service_purpose_records",), "commerce_weesstock": ("service_purpose_records",)}
    for m in (P.WEESPAS, P.COMMERCE):
        assert m.owner not in m.login_roles and m.migrator in m.login_roles and m.backup in m.login_roles
        assert set(m.runtime).isdisjoint({m.owner, m.migrator, m.backup, m.verifier})
        pm = m.with_prefix("x_")
        assert all(r.startswith("x_") for r in pm.all_roles) and len(pm.all_roles) == len(m.all_roles)
    assert P.COMMERCE.extensions == ("postgis", "pg_trgm")
    # property_document_access_log: the record of every document access and action (c1d2e3f4a5b6).
    assert set(P.WEESPAS.append_only) == {"notification_audit", "payment_ledger", "property_document_events",
                                          "property_document_access_log"}
    # business_identity_events: the append-only audit of Commerce WP-C7 (M7, commit 3a43f04). The pin had not followed
    # the model — this suite failed on that commit as it stood.
    # building_reviewer_designations: append-only and migration-only since OD-27 / OD-28 (2026-12-05).
    # permission_decisions, service_purpose_records: the attribution and purpose logs of WP-C8 (M8).
    # M9 operations (models/operations.py): stock, catalogue and shop-order history is append-only too.
    assert set(P.COMMERCE.append_only) == {"order_events", "receipts", "business_identity_events",
                                           "building_reviewer_designations", "permission_decisions",
                                           "service_purpose_records",
                                           "inventory_ledger", "stock_transfers", "catalogue_events",
                                           "shop_order_lines", "shop_order_events",
                                           # M10 / WP-C10 (commerce/models/finance.py): the financial records of a
                                           # shop order, the delegations and their revocations, the shop receipts,
                                           # the receipt outbox, its delivery attempts, the statutory references
                                           "financial_records", "financial_delegations",
                                           "financial_delegation_revocations", "shop_receipts", "receipt_outbox",
                                           "receipt_delivery_attempts", "receipt_statutory_references",
                                           # Owner decisions (commerce/models/owner_decisions.py) and the
                                           # development-pathway records (commerce/models/development.py: the
                                           # provenance labels, placements and simulated sales of seeded data) are
                                           # append-only as well. The pin had not followed the model (2026-12-17).
                                           "owner_decisions", "synthetic_provenance", "dev_shop_placements",
                                           "dev_simulated_sales"}
    # every Weespas guard has its trigger SHAPE pinned (events + level), not only its name
    assert all(g.tgtype is not None for g in P.WEESPAS.guards)
    shapes = {}
    for g in P.WEESPAS.guards:
        if g.table in P.WEESPAS.append_only and g.function.endswith("_append_only"):
            shapes.setdefault(g.table, set()).add(g.tgtype)
    # d2e3f4a5b6c7 (M7 security hardening): the document history carries ONE more guard, of another kind — at COMMIT
    # a listing withdrawal / reactivation event must agree with the listing's actual state (AFTER INSERT, per row).
    assert [(g.trigger, g.function, g.tgtype) for g in P.WEESPAS.guards
            if g.table == "property_document_events" and not g.function.endswith("_append_only")] == [
        ("trg_property_document_events_listing_state", "property_document_events_listing_state_check", 1 | 4)]
    assert shapes == {
        "notification_audit": {P.APPEND_ONLY_TGTYPE},
        "payment_ledger": {P.APPEND_ONLY_TGTYPE},
        # a row guard (UPDATE, DELETE) and a statement guard (TRUNCATE): together the same three events
        "property_document_events": {P.ROW_BEFORE_UPDATE_DELETE_TGTYPE, P.STATEMENT_BEFORE_TRUNCATE_TGTYPE},
        "property_document_access_log": {P.ROW_BEFORE_UPDATE_DELETE_TGTYPE, P.STATEMENT_BEFORE_TRUNCATE_TGTYPE},
    }
    assert (P.ROW_BEFORE_UPDATE_DELETE_TGTYPE | P.STATEMENT_BEFORE_TRUNCATE_TGTYPE) & ~1 == P.APPEND_ONLY_TGTYPE


def test_role_model_rejects_bad_or_duplicate_names():
    with pytest.raises(ValueError):
        P.RoleModel(service="x", owner="Bad-Name", migrator="m", readwrite=(), readonly=(), backup="b")
    with pytest.raises(ValueError):
        P.RoleModel(service="x", owner="a", migrator="a", readwrite=(), readonly=(), backup="b")


# ---- connection security ---------------------------------------------------------------------

@pytest.fixture
def ca_file(tmp_path):
    # A REAL (throwaway) CA certificate: since G2 a CA file must hold a certificate the TLS library
    # loads — the former placeholder body ("synthetic") was accepted only because of that defect.
    from .tls_certs import TestCA
    return str(TestCA(tmp_path / "pki").cert_path)


@pytest.mark.parametrize("url, sslmode, expect", [
    ("postgresql+psycopg2://u:p@db.internal/weespas", "", "requires sslmode=verify-full"),
    ("postgresql+psycopg2://u:p@db.internal/weespas?sslmode=require", "", "sslmode=require"),
    ("postgresql+psycopg2://u:p@db.internal/weespas?sslmode=verify-ca", "", "sslmode=verify-ca"),
    ("postgresql+psycopg2://u:p@10.0.0.5/weespas?sslmode=prefer", "", "sslmode=prefer"),
    ("postgresql+psycopg2://u:p@db.internal/weespas?sslmode=verify-full", "disable", "sslmode=disable"),
])
def test_remote_production_links_without_verified_tls_are_refused(url, sslmode, expect, ca_file):
    pol = CS.link_policy(url, sslmode=sslmode, sslrootcert=ca_file, production=True)
    assert not pol.local and any(expect in f for f in pol.findings), pol.findings
    assert all("p@" not in f for f in pol.findings)                     # never the password


def test_verify_full_needs_an_existing_ca_file(ca_file):
    url = "postgresql+psycopg2://u@db.internal/weespas?sslmode=verify-full"
    assert any("no CA certificate" in f for f in CS.link_policy(url, production=True).findings)
    assert any("does not exist" in f for f in CS.link_policy(url, sslrootcert="/nonexistent/ca.crt",
                                                              production=True).findings)
    assert CS.link_policy(url, sslrootcert=ca_file, production=True).findings == []
    assert CS.link_policy(url + f"&sslrootcert={ca_file}", production=True).findings == []
    assert CS.link_policy(url, sslrootcert="system", production=True).findings == []


@pytest.mark.parametrize("url", ["postgresql+psycopg2://u@127.0.0.1:5432/w", "postgresql+psycopg2://u@localhost/w",
                                 "postgresql+psycopg2://u@[::1]/w", "postgresql+psycopg2://u@/w?host=/run/postgresql",
                                 "postgresql+psycopg2://u@/w"])
def test_local_links_are_not_on_a_network(url):
    pol = CS.link_policy(url, production=True)
    assert pol.local and pol.findings == [] and not pol.tls_applicable


def test_development_remote_links_are_not_refused_but_unknown_modes_are():
    assert CS.link_policy("postgresql://u@db.internal/w", production=False).findings == []
    assert any("unknown sslmode" in f for f in CS.link_policy("postgresql://u@db/w?sslmode=bogus", production=False).findings)


def test_connect_args_carry_the_explicit_tls_settings():
    assert CS.connect_args_for("", "") == {}
    assert CS.connect_args_for("Verify-Full", "/etc/ca.crt") == {"sslmode": "verify-full", "sslrootcert": "/etc/ca.crt"}


def test_hba_rules_are_judged():
    rules = [
        (1, "local", ["all"], ["all"], None, None, "trust", None),
        (2, "host", ["all"], ["all"], "127.0.0.1", "255.255.255.255", "scram-sha-256", None),
        (3, "host", ["all"], ["all"], "0.0.0.0", "0.0.0.0", "md5", None),
        (4, "hostssl", ["weespas"], ["weespas_app"], "10.20.0.0", "255.255.255.0", "scram-sha-256", None),
        (5, "host", ["all"], ["all"], "10.0.0.0", "255.0.0.0", "trust", None),
        (6, "hostssl", ["all"], ["all"], "::1", None, "scram-sha-256", "syntax error"),
        (7, "host", ["all"], ["all"], "0.0.0.0", "0.0.0.0", "reject", None),
    ]
    found = CS.hba_findings(rules)
    joined = " | ".join(found)
    assert "line 1: local connections use trust" in joined
    assert "line 3: host uses md5" in joined and "line 3: non-loopback host rule" in joined
    assert "line 3: host rule open to every address" in joined
    assert "line 5: host 10.0.0.0 uses trust" in joined
    assert "line 6: the rule has an error" in joined
    assert not any(f.startswith("pg_hba line 2:") or f.startswith("pg_hba line 4:") or f.startswith("pg_hba line 7:")
                   for f in found)


def test_weespas_settings_refuse_a_remote_production_database_without_verified_tls(ca_file):
    from PE.weespas.core.config import Settings
    key = secrets.token_urlsafe(48)
    with pytest.raises(ValidationError, match="production requires sslmode=verify-full"):
        Settings(_env_file=None, database_url="postgresql+psycopg2://u@db.internal/w", secret_key=key, app_env="production")
    with pytest.raises(ValidationError, match="AUTHORITY_DATABASE_URL"):
        Settings(_env_file=None, database_url="postgresql+psycopg2://u@127.0.0.1/w", secret_key=key,
                 app_env="production", authority_database_url="postgresql+psycopg2://a@db.internal/w")
    s = Settings(_env_file=None, database_url="postgresql+psycopg2://u@db.internal/w", secret_key=key,
                 app_env="production", database_sslmode="verify-full", database_sslrootcert=ca_file)
    assert s.database_sslmode == "verify-full"
    Settings(_env_file=None, database_url="postgresql+psycopg2://u@db.internal/w", secret_key="k", app_env="development")


def test_weespas_engines_receive_the_tls_settings(monkeypatch, ca_file):
    from PE.weespas.core import database
    monkeypatch.setattr(database.settings, "database_sslmode", "verify-full")
    monkeypatch.setattr(database.settings, "database_sslrootcert", ca_file)
    seen = []
    monkeypatch.setattr(database, "create_engine", lambda url, **kw: seen.append(kw) or create_engine("sqlite://"))
    database.make_request_engine("postgresql+psycopg2://u@db.internal/w")
    monkeypatch.setattr(database.event, "listen", lambda *a, **k: None)
    database.make_authority_engine("postgresql+psycopg2://u@db.internal/w")
    for kw in seen:
        assert kw["connect_args"]["sslmode"] == "verify-full" and kw["connect_args"]["sslrootcert"] == ca_file
        assert "connect_timeout" in kw["connect_args"]                     # the liveness bounds are kept
    assert len(seen) == 2


# ---- backup tool rules -----------------------------------------------------------------------

def test_version_compatibility_rules():
    pg_backup.check_dump_tools(18, 14)
    pg_backup.check_dump_tools(14, 14)
    with pytest.raises(pg_backup.IncompatibleTools, match="cannot dump a PostgreSQL 18"):
        pg_backup.check_dump_tools(14, 18)
    pg_backup.check_restore_tools(14, 14, dump_major=14, source_major=14)
    pg_backup.check_restore_tools(16, 16, dump_major=14, source_major=14)          # upgrade path
    with pytest.raises(pg_backup.IncompatibleTools, match="newer than the target server"):
        pg_backup.check_restore_tools(18, 14, dump_major=14, source_major=14)       # this environment
    with pytest.raises(pg_backup.IncompatibleTools, match="older than the backup's source"):
        pg_backup.check_restore_tools(14, 14, dump_major=18, source_major=18)
    with pytest.raises(pg_backup.IncompatibleTools, match="cannot read an archive"):
        pg_backup.check_restore_tools(14, 16, dump_major=16, source_major=14)


def _passfile(tmp_path, mode=0o600, content=None):
    p = tmp_path / "pass"
    p.write_text(content if content is not None else secrets.token_urlsafe(24))
    p.chmod(mode)
    return p


def test_passphrase_file_rules(tmp_path):
    good = _passfile(tmp_path)
    pg_backup.check_passphrase_file(str(good))
    good.chmod(0o640)
    with pytest.raises(RuntimeError, match="group / others"):
        pg_backup.check_passphrase_file(str(good))
    good.chmod(0o600)
    link = tmp_path / "link"
    link.symlink_to(good)
    with pytest.raises(RuntimeError, match="regular file"):
        pg_backup.check_passphrase_file(str(link))
    with pytest.raises(RuntimeError, match="does not exist"):
        pg_backup.check_passphrase_file(str(tmp_path / "missing"))
    empty = tmp_path / "empty"
    empty.write_text("")
    empty.chmod(0o600)
    with pytest.raises(RuntimeError, match="empty"):
        pg_backup.check_passphrase_file(str(empty))


def _fake_set(dest: Path, stem: str, payload: bytes, pf: Path, mtime: float | None = None) -> Path:
    clear = dest / f".{stem}.partial"
    clear.write_bytes(payload)
    enc = dest / f"{stem}.dump.gpg"
    pg_backup.encrypt(clear, enc, str(pf))
    man = dest / f"{stem}.manifest.json"
    man.write_text(json.dumps({"file": enc.name, "bytes": enc.stat().st_size, "sha256": pg_backup.sha256(enc),
                               "sha256_plain": pg_backup.sha256(clear)}))
    clear.unlink()
    if mtime:
        for f in (enc, man):
            os.utime(f, (mtime, mtime))
    return man


def test_verify_set_detects_tampering_and_a_wrong_passphrase(tmp_path):
    pf = _passfile(tmp_path)
    man = _fake_set(tmp_path, "weespas-20260101T000000Z", b"PGDMP synthetic dump", pf)
    v = pg_backup.verify_set(man, str(pf))
    assert v["ok"] and len(v["checks"]) == 2
    # Since C1 this set is NOT "verified": it records no pg_dump version, so no compatible pg_restore
    # can be selected and the archive was not listed — the state says so instead of passing.
    assert v["state"] == "incomplete" and v["complete"] is False and v["not_verified"]
    other = tmp_path / "other"
    other.write_text("wrong-passphrase")
    other.chmod(0o600)
    assert not pg_backup.verify_set(man, str(other))["ok"]
    enc = tmp_path / "weespas-20260101T000000Z.dump.gpg"
    data = bytearray(enc.read_bytes())
    data[len(data) // 2] ^= 0x01
    enc.write_bytes(bytes(data))
    v = pg_backup.verify_set(man, str(pf))
    assert not v["ok"] and any("SHA-256 does not match" in e for e in v["errors"])
    enc.unlink()
    assert any("missing" in e for e in pg_backup.verify_set(man)["errors"])


def test_pruning_never_removes_the_only_valid_copy(tmp_path):
    pf = _passfile(tmp_path)
    old = time.time() - 30 * 86400
    a = _fake_set(tmp_path, "weespas-20260101T000000Z", b"A", pf, mtime=old)
    # newer, INCOMPLETE sets (artifact missing / wrong size): not recovery copies
    (tmp_path / "weespas-20260102T000000Z.manifest.json").write_text(json.dumps({"file": "gone.gpg", "bytes": 5}))
    (tmp_path / "weespas-20260103T000000Z.manifest.json").write_text("{not json")
    assert pg_backup.prune(tmp_path, "weespas", keep_days=1, keep_min=1, now=time.time()) == []
    assert a.exists()                                         # the only valid copy survives
    b = _fake_set(tmp_path, "weespas-20260104T000000Z", b"B", pf, mtime=old + 10)
    removed = pg_backup.prune(tmp_path, "weespas", keep_days=1, keep_min=1, now=time.time())
    assert removed == ["weespas-20260101T000000Z"] and not a.exists() and b.exists()
    assert (tmp_path / "weespas-20260102T000000Z.manifest.json").exists()   # incomplete sets left for inspection
    with pytest.raises(ValueError, match="at least 1"):
        pg_backup.prune(tmp_path, "weespas", keep_days=1, keep_min=0, now=time.time())


def test_tool_major_reads_client_versions(tmp_path):
    fake = tmp_path / "pg_dump"
    fake.write_text("#!/bin/sh\necho 'pg_dump (PostgreSQL) 18.6 (Ubuntu 18.6-1.pgdg22.04+1)'\n")
    fake.chmod(0o755)
    assert pg_backup.tool_major(str(fake)) == 18
    fake.write_text("#!/bin/sh\necho 'not a postgres tool'\n")
    with pytest.raises(pg_backup.IncompatibleTools):
        pg_backup.tool_major(str(fake))
    import glob
    for real in glob.glob("/usr/lib/postgresql/*/bin/pg_dump"):    # whatever is installed, too
        assert pg_backup.tool_major(real) == int(Path(real).parts[-3])


# ---- preflight classification ------------------------------------------------------------------

def _ns(tmp_path, **kw):
    d = dict(backup_status=None, backup_max_age_s=3600, require_offsite=False, restore_drill_status=None,
             drill_max_age_s=35 * 86400, server_check_status=None, server_check_max_age_s=7 * 86400)
    d.update(kw)
    return argparse.Namespace(**d)


def test_preflight_never_turns_missing_evidence_into_a_pass(tmp_path):
    r = preflight.Results()
    preflight.operational_checks(r, _ns(tmp_path))
    assert {n: s for n, s, _ in r.rows} == {"backup": "NOT VERIFIED", "backup-offsite": "NOT VERIFIED",
                                            "restore-drill": "NOT VERIFIED", "server-hardening": "NOT VERIFIED"}
    assert set(r.failed()) == {"NOT VERIFIED"}
    # unreadable file given → FAIL (it was supposed to be there)
    bad = tmp_path / "x.json"
    bad.write_text("{")
    r = preflight.Results()
    preflight.operational_checks(r, _ns(tmp_path, backup_status=bad, restore_drill_status=bad))
    assert r.status("backup") == "FAIL" and r.status("restore-drill") == "FAIL"


def test_preflight_classifies_backup_and_drill_states(tmp_path):
    now = time.time()
    st = tmp_path / "latest.json"
    dr = tmp_path / "drill.json"
    sc = tmp_path / "server.json"
    cases = [
        ({"status": "ok", "local": "ok", "offsite": "ok", "recovery_point_epoch": now - 60}, "PASS", "PASS"),
        ({"status": "ok", "local": "ok", "offsite": "not configured", "recovery_point_epoch": now - 60}, "PASS", "NOT VERIFIED"),
        ({"status": "failed", "local": "ok", "offsite": "failed: x", "recovery_point_epoch": now - 60}, "PASS", "FAIL"),
        ({"status": "failed", "local": "failed", "offsite": "not attempted", "recovery_point_epoch": 0}, "FAIL", "FAIL"),
        ({"status": "ok", "local": "ok", "offsite": "ok", "recovery_point_epoch": now - 7200}, "FAIL", "PASS"),
    ]
    dr.write_text(json.dumps({"ok": True, "finished_at": now - 86400, "rto_seconds": 3}))
    sc.write_text(json.dumps({"ok": True, "findings": [], "not_verified": [], "finished_at": now}))
    for status, b, o in cases:
        st.write_text(json.dumps(status))
        r = preflight.Results()
        preflight.operational_checks(r, _ns(tmp_path, backup_status=st, restore_drill_status=dr,
                                            server_check_status=sc), now=now)
        assert (r.status("backup"), r.status("backup-offsite")) == (b, o), status
    r = preflight.Results()
    st.write_text(json.dumps(cases[1][0]))
    preflight.operational_checks(r, _ns(tmp_path, backup_status=st, require_offsite=True), now=now)
    assert r.status("backup-offsite") == "FAIL"
    dr.write_text(json.dumps({"ok": True, "finished_at": now - 60 * 86400}))
    r = preflight.Results()
    preflight.operational_checks(r, _ns(tmp_path, restore_drill_status=dr), now=now)
    assert r.status("restore-drill") == "FAIL"                 # too old
    sc.write_text(json.dumps({"ok": False, "findings": ["ssl is 'off'"], "not_verified": [], "finished_at": now}))
    r = preflight.Results()
    preflight.operational_checks(r, _ns(tmp_path, server_check_status=sc), now=now)
    assert r.status("server-hardening") == "FAIL"
    sc.write_text(json.dumps({"ok": False, "findings": [], "not_verified": ["pg_hba not readable"], "finished_at": now}))
    r = preflight.Results()
    preflight.operational_checks(r, _ns(tmp_path, server_check_status=sc), now=now)
    assert r.status("server-hardening") == "NOT VERIFIED"


def test_the_verdict_requires_every_check_to_pass_or_not_apply():
    r = preflight.Results()
    r.add("a", "PASS", "")
    r.add("b", "NOT APPLICABLE", "")
    assert r.failed() == {}
    for bad in ("FAIL", "BLOCKED", "NOT VERIFIED"):
        r2 = preflight.Results()
        r2.add("a", "PASS", "")
        r2.add("c", bad, "")
        assert r2.failed() == {bad: ["c"]}
    with pytest.raises(AssertionError):
        r.add("d", "OK", "")                                  # only the five statuses exist


# ---- schema comparison -------------------------------------------------------------------------

def test_model_family_reads_the_declared_type_not_the_dialect_impl():
    from sqlalchemy import BigInteger, Float, Integer, Numeric, String
    from sqlalchemy.dialects import postgresql
    from PE.ops.db.schema_compare import model_family
    d = postgresql.dialect()
    assert model_family(Float(), d) == "float"                 # PG's impl of Float is a Numeric subclass
    assert model_family(Numeric(9, 6), d) == "numeric"
    assert model_family(BigInteger().with_variant(Integer(), "sqlite"), d) == "integer"
    assert model_family(String(32), d) == "string"


# ---- c9d0e1f2a3b4: the legacy precondition and the counted scrub --------------------------------

def _load_c9d0():
    path = next(VERSIONS.glob("c9d0e1f2a3b4_*.py"))
    spec = importlib.util.spec_from_file_location("c9d0_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _run_upgrade(conn, mod):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    ctx = MigrationContext.configure(conn)
    with Operations.context(ctx):
        mod.upgrade()


def test_c9d0_refuses_a_users_table_without_the_pending_columns(tmp_path, caplog):
    mod = _load_c9d0()
    eng = create_engine(f"sqlite:///{tmp_path / 'legacy.db'}")
    with eng.begin() as c:
        c.execute(text("CREATE TABLE users (id varchar PRIMARY KEY, otp_code varchar(6), otp_expires_at timestamp)"))
        c.execute(text("INSERT INTO users VALUES ('u1', '123456', '2026-01-01')"))
    with eng.begin() as c, pytest.raises(RuntimeError, match="lacks the baseline column.*pending_phone.*adopt-legacy"):
        _run_upgrade(c, mod)
    with eng.connect() as c:                                   # nothing changed
        cols = [r[1] for r in c.execute(text("PRAGMA table_info(users)"))]
        assert "phone_verified_at" not in cols
        assert c.execute(text("SELECT otp_code FROM users")).scalar() == "123456"
    eng.dispose()


def test_c9d0_scrubs_exactly_the_approved_fields_and_counts_them(tmp_path, caplog):
    import logging
    mod = _load_c9d0()
    eng = create_engine(f"sqlite:///{tmp_path / 'ok.db'}")
    with eng.begin() as c:
        c.execute(text("CREATE TABLE users (id varchar PRIMARY KEY, name varchar, otp_code varchar(6), "
                       "otp_expires_at timestamp, pending_phone varchar, pending_email varchar, "
                       "pending_contact_otp_hash varchar, pending_contact_expires_at timestamp, "
                       "pending_contact_kind varchar)"))
        c.execute(text("INSERT INTO users VALUES ('u1','A','111111','2026-01-01',NULL,NULL,NULL,NULL,NULL),"
                       "('u2','B',NULL,NULL,'+254700000999',NULL,'hash','2026-01-01','phone'),"
                       "('u3','C',NULL,NULL,'+254700000998',NULL,NULL,NULL,'phone')"))
    with caplog.at_level(logging.INFO, logger="alembic.runtime.migration"), eng.begin() as c:
        _run_upgrade(c, mod)
    assert "scrubbed legacy plaintext login codes on 1 user row(s) and pending contact-change codes on 1" in caplog.text
    with eng.connect() as c:
        rows = {r[0]: tuple(r[1:]) for r in c.execute(text(
            "SELECT id, name, otp_code, otp_expires_at, pending_phone, pending_contact_otp_hash, phone_verified_at FROM users"))}
    assert rows == {"u1": ("A", None, None, None, None, None), "u2": ("B", None, None, None, None, None),
                    # a pending change WITHOUT a code hash is not a credential: left as it was
                    "u3": ("C", None, None, "+254700000998", None, None)}
    eng.dispose()
