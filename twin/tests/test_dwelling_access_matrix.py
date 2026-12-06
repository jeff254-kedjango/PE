"""Dwelling-level records: the access matrix (privacy requirements PRIV-DWL-01 … PRIV-DWL-04 of
docs/privacy/privacy-traceability.md; owner decisions OD-12 and D-6 are OPEN).

One explicit outcome — allow or deny — for every actor and every operation on a dwelling record, at the twin API
configured as production requires (TWIN_IDENTITY_REVIEW_GRANT=explicit: a role alone grants nothing) and at the
database, with the audit evidence each outcome must leave. The dwelling is SYNTHETIC (it rests on simulation): no
real dwelling record can exist (migration 0012; test_database_privilege_boundary.py).

  actor                                   read by identifier        list / spatial   create / change / delete   export
  unauthenticated                         deny (401)                deny (401)       deny                       none exists
  user · agent · professional             deny (404 = not found)    not included     deny                       none exists
  property owner · shop owner             deny — an ownership relation is not modelled in the twin (owner decision D-5)
  staff, no explicit grant                deny (404)                not included     deny                       none exists
  administrator, no explicit grant        deny (404) — the admin role alone opens nothing
  explicitly granted reviewer (delegate)  allow WITH a stated reason, each read audited; without a reason deny (400)
  the same reviewer after revocation      deny (404); after the session is revoked deny (401)
  twin_api · twin_reviewer (database)     no write of any kind. READ: 0 dwelling rows (twin 0018: row-level security,
                                          PRIV-DWL-03 — until 2026-12-05 this row read "allowed: the KNOWN GAP of OD-12")
  twin_reviewer (database), audited       one record, only through twin_restricted_read(): a reason and the audit row
                                          in the same transaction
  twin_worker (database)                  reads every row; writes simulated dwellings only (the database refuses a real one)

Set TWIN_DWELLING_ACCESS_MATRIX_OUT to keep the measured matrix as JSON, and TWIN_DWELLING_GATE_LATENCY_OUT to keep
the latency of the gate (a DEV-class measurement on a throwaway cluster through the in-process test client: a
baseline, not a target).
"""
from __future__ import annotations

import json
import os
import statistics
import time

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from PE.twin.api import config as api_config
from PE.twin.identity import hierarchy as H

from .api_support import Api, keys, mint  # noqa: F401
from .operations_support import SCENARIO, ops, point, simulated_provenance, ws1_runs, ws1_template  # noqa: F401
from .test_twin_api_hardening import GHOST, REASON, units

READS = {"": "asset.read_restricted", "/xrefs": "xrefs.read_restricted", "/geometry-versions": "geometry_versions.read_restricted",
         "/lineage": "lineage.read_restricted", "/attributes": "attributes.read_restricted"}
GRANTED, UNGRANTED_STAFF, ADMIN = "weespas-user-0042", "weespas-staff-0099", "weespas-admin-0001"
EXPLICIT = {"TWIN_IDENTITY_REVIEW_GRANT": "explicit", "TWIN_IDENTITY_REVIEWER_SUBJECTS": GRANTED}


def bearer(keys, sub: str, role: str) -> dict:      # noqa: F811
    return {"Authorization": "Bearer " + mint(keys, sub, role=role)}


@pytest.fixture
def matrix_api(ops, keys):      # noqa: F811
    a = Api(ops, keys, env=EXPLICIT)
    for sub, role in ((UNGRANTED_STAFF, "staff"), ("weespas-agent-0011", "agent"), ("weespas-owner-0012", "user"),
                      ("weespas-shop-0013", "user")):
        a.authority.account(sub, role)
    yield a
    a.close()


def actors(keys) -> dict:      # noqa: F811
    """Every signed-in actor of the matrix that must be DENIED. Property and shop owners are ordinary accounts: the twin
    models no ownership relation to a dwelling (owner decision D-5), so owning a property or a shop opens nothing."""
    return {
        "ordinary user": bearer(keys, "weespas-user-0007", "user"),
        "realtor / agent": bearer(keys, "weespas-agent-0011", "agent"),
        "professional": bearer(keys, "weespas-pro-0003", "professional"),
        "property owner": bearer(keys, "weespas-owner-0012", "user"),
        "shop owner": bearer(keys, "weespas-shop-0013", "user"),
        "staff without an explicit grant": bearer(keys, UNGRANTED_STAFF, "staff"),
        "administrator without an explicit grant": bearer(keys, ADMIN, "admin"),
    }


def test_every_actor_and_operation_on_a_dwelling_record_has_an_explicit_outcome(matrix_api, keys):      # noqa: F811
    api, ops_ = matrix_api, matrix_api.ops
    b = ops_.admit(ops_.candidate("FAR"))
    dw = units(ops_, b.wsp_id)["dwelling"]
    audit_rows = lambda: ops_.scalar("SELECT count(*) FROM restricted_access_audit")   # noqa: E731
    lon, lat = point(SCENARIO["FAR"])
    matrix: dict = {}

    # ---- unauthenticated: nothing, on every route -------------------------------------------------------------------
    out = {}
    for path in READS:
        r = api.client.get(f"/v1/assets/{dw}{path}")
        assert r.status_code == 401, (path, r.text)
        out["read" + path] = "deny (401)"
    assert api.client.get("/v1/assets", params={"lon": lon, "lat": lat, "radius_m": 50}).status_code == 401
    out["list / spatial"] = "deny (401)"
    matrix["unauthenticated"] = out

    # ---- every signed-in actor without an explicit grant: indistinguishable from an identifier never issued ----------
    for name, who in actors(keys).items():
        out = {}
        for path in READS:
            got, ghost = api.client.get(f"/v1/assets/{dw}{path}", headers=who), api.client.get(f"/v1/assets/{GHOST}{path}", headers=who)
            assert got.status_code == ghost.status_code == 404, (name, path, got.text)
            assert got.json()["error"] == ghost.json()["error"] or got.json()["error"]["message"] == ghost.json()["error"]["message"]
            # a stated reason opens nothing for an actor who is not granted
            assert api.client.get(f"/v1/assets/{dw}{path}", headers={**who, **REASON}).status_code == 404, (name, path)
            out["read" + path] = "deny (404, as not found)"
        found = api.client.get("/v1/assets", headers=who, params={"lon": lon, "lat": lat, "radius_m": 50})
        assert found.status_code == 200 and dw not in [f["wsp_id"] for f in found.json()["features"]], name
        out["list / spatial"] = "dwelling not included"
        h = api.client.get(f"/v1/assets/{b.wsp_id}/hierarchy", headers=who, params={"include_restricted": "true"})
        assert h.status_code in (200, 403) and dw not in h.text, (name, h.text)
        out["hierarchy of the building"] = "dwelling not disclosed"
        matrix[name] = out
    assert audit_rows() == 0                                    # a refused read is not a restricted read: nothing was served

    # ---- no actor can create, change, delete or export a dwelling through the API ------------------------------------
    everyone = {**actors(keys), "explicitly granted reviewer": {**bearer(keys, GRANTED, "staff"), **REASON}}
    for name, who in everyone.items():
        for method in ("post", "put", "patch", "delete"):
            r = getattr(api.client, method)(f"/v1/assets/{dw}", headers=who, **({} if method == "delete" else {"json": {"status": "retired"}}))
            assert r.status_code in (403, 404, 405), (name, method, r.status_code)
        for path in ("/export", "/download"):
            assert api.client.get(f"/v1/assets/{dw}{path}", headers=who).status_code == 404, (name, path)
        matrix.setdefault(name, {}).update({"create / change / delete": "deny (no such operation)", "export / download": "deny (no such operation)"})
    assert ops_.scalar("SELECT status FROM asset WHERE wsp_id = :w", w=dw) == "active"

    # ---- the explicitly granted reviewer: a reason, and a record of every read ---------------------------------------
    granted = bearer(keys, GRANTED, "staff")
    out = matrix["explicitly granted reviewer"]
    for n, (path, action) in enumerate(READS.items(), start=1):
        assert api.client.get(f"/v1/assets/{dw}{path}", headers=granted).status_code == 400          # no reason: no data, no record
        assert audit_rows() == 2 * (n - 1)                       # 0021: per read, the committed request and the read
        r = api.client.get(f"/v1/assets/{dw}{path}", headers={**granted, **REASON, "X-Request-ID": f"req-matrix-{n:04d}"})
        assert r.status_code == 200, (path, r.text)
        assert ops_.rows("SELECT subject, role, action, reason, request_id FROM restricted_access_audit ORDER BY at DESC LIMIT 1") == [
            (GRANTED, "staff", action, REASON["X-Access-Reason"], f"req-matrix-{n:04d}")]
        out["read" + path] = "allow with a reason; audited"
    assert audit_rows() == 2 * len(READS)
    # the audit record holds who, what, which record and why — no token, no credential, nothing about a person in the dwelling
    cols = [r[0] for r in ops_.rows("SELECT column_name FROM information_schema.columns WHERE table_name = 'restricted_access_audit' ORDER BY 1")]
    assert cols == sorted(["audit_uid", "subject", "role", "action", "asset_uid", "reason", "request_id", "at", "recorded_by"]), cols
    dump = json.dumps(ops_.rows("SELECT subject, role, action, reason, request_id, recorded_by FROM restricted_access_audit"), default=str)
    assert "Bearer" not in dump and "eyJ" not in dump and "password" not in dump.lower()

    # ---- revocation: the grant withdrawn, then the session revoked ----------------------------------------------------
    api.app.state.settings = api_config.load({**api.env, "TWIN_IDENTITY_REVIEWER_SUBJECTS": ""})
    for path in READS:
        assert api.client.get(f"/v1/assets/{dw}{path}", headers={**granted, **REASON}).status_code == 404, path
    assert audit_rows() == 2 * len(READS)                       # nothing was served after the grant was withdrawn
    matrix["reviewer after the grant is withdrawn"] = {"read" + p: "deny (404)" for p in READS}
    api.app.state.settings = api_config.load({**api.env})       # granted again …
    assert api.client.get(f"/v1/assets/{dw}", headers={**granted, **REASON}).status_code == 200
    api.authority.account(GRANTED, "staff", active=False)       # … and the Weespas session authority revokes the session
    for path in READS:
        assert api.client.get(f"/v1/assets/{dw}{path}", headers={**granted, **REASON}).status_code == 401, path
    assert audit_rows() == 2 * len(READS) + 2
    matrix["reviewer after the session is revoked"] = {"read" + p: "deny (401)" for p in READS}

    # ---- service identities, at the database -------------------------------------------------------------------------
    db = ops_.db
    engines = {"twin_api": db.engine("twin_api"), "twin_reviewer": db.engine("twin_reviewer")}
    try:
        for role, eng in engines.items():
            out = {}
            for op, sql in (("create", "INSERT INTO asset (wsp_id, kind, origin_class) VALUES (twin_mint_wsp_id('dwelling'), 'dwelling', 'simulated')"),
                            ("change", "UPDATE asset SET status = 'retired' WHERE kind = 'dwelling'"),
                            ("delete", "DELETE FROM asset WHERE kind = 'dwelling'"),
                            ("change the registration", "UPDATE asset_registration SET access_class = 'public' WHERE kind = 'dwelling'"),
                            ("rewrite the audit", "DELETE FROM restricted_access_audit"),
                            ("export to a program", "COPY (SELECT * FROM asset WHERE kind = 'dwelling') TO PROGRAM 'cat'")):
                with pytest.raises(DBAPIError, match="permission denied|must be superuser|pg_execute_server_program"):
                    with eng.begin() as c:
                        c.execute(text(sql))
                out[op] = "deny"
            with eng.connect() as c:                             # twin 0018: the database restricts the read (until 2026-12-05
                n = c.execute(text("SELECT count(*) FROM asset WHERE kind = 'dwelling'")).scalar()      # the KNOWN GAP: n == 1)
                total = c.execute(text("SELECT count(*) FROM asset")).scalar()
            assert n == 0 and total == ops_.scalar("SELECT count(*) FROM asset WHERE kind <> 'dwelling'"), (role, n, total)
            out["read"] = "deny — 0 dwelling rows (row-level security, twin 0018); buildings as before"
            matrix[f"service identity {role} (database)"] = out
    finally:
        for e in engines.values():
            e.dispose()

    path = os.environ.get("TWIN_DWELLING_ACCESS_MATRIX_OUT", "").strip()
    if path:
        with open(path, "w") as f:
            json.dump({"what": "dwelling record access matrix, measured by twin/tests/test_dwelling_access_matrix.py on a synthetic "
                               "dwelling; API in explicit-grant mode", "matrix": matrix}, f, indent=1)


def pct(values: list, q: float) -> float:
    s = sorted(values)
    return s[min(len(s) - 1, max(0, int(round(q * len(s) + 0.5)) - 1))]             # nearest rank (05 §1.3)


def test_the_latency_of_the_dwelling_gate_is_measured(matrix_api, keys):      # noqa: F811
    """A baseline, not a limit: the time of the three outcomes of the gate against an unrestricted read of the same
    route. The reviewer's read is a COMMITTED request and then the read, on the reviewer credential, each presenting the
    session authority's database assertion (twin 0021: who reads is verified by the database, and a rollback of the
    read cannot erase who asked and why)."""
    api, ops_ = matrix_api, matrix_api.ops
    b = ops_.admit(ops_.candidate("FAR"))
    dw = units(ops_, b.wsp_id)["dwelling"]
    n = int(os.environ.get("TWIN_DWELLING_GATE_LATENCY_SAMPLES", "60"))
    user, granted = bearer(keys, "weespas-user-0007", "user"), {**bearer(keys, GRANTED, "staff"), **REASON}
    cases = {"public building, signed-in user (no gate consequence)": (f"/v1/assets/{b.wsp_id}", user, 200),
             "dwelling, denied (ordinary user)": (f"/v1/assets/{dw}", user, 404),
             "dwelling, reviewer without a reason (refused)": (f"/v1/assets/{dw}", bearer(keys, GRANTED, "staff"), 400),
             "dwelling, granted reviewer with a reason (audited)": (f"/v1/assets/{dw}", granted, 200)}
    results = {}
    for name, (url, headers, status) in cases.items():
        for _ in range(10):                                      # warm-up, discarded
            assert api.client.get(url, headers=headers).status_code == status
        times = []
        t_all = time.perf_counter()
        for _ in range(n):
            t0 = time.perf_counter()
            r = api.client.get(url, headers=headers)
            times.append((time.perf_counter() - t0) * 1000.0)
            assert r.status_code == status
        wall = time.perf_counter() - t_all
        results[name] = {"samples": n, "p50_ms": round(pct(times, 0.50), 3), "p95_ms": round(pct(times, 0.95), 3),
                         "p99_ms": round(pct(times, 0.99), 3), "mean_ms": round(statistics.fmean(times), 3),
                         "requests_per_second_sequential": round(n / wall, 1), "errors": 0}
    # every granted read left its record — the measurement did not bypass the audit
    assert ops_.scalar("SELECT count(*) FROM restricted_access_audit") == 2 * (n + 10)      # request + read each

    # The database gate (migration 0012) is a row trigger with a WHEN clause on every INSERT into asset. Its cost on the
    # write path that is ALLOWED — registering a simulated dwelling — is measured against the same registrations with
    # the trigger disabled (by the superuser, on this throwaway database only).
    def register(count: int, tag: str) -> list:
        prov = simulated_provenance(ops_.db, label=f"gate-cost-{tag}")
        w = ops_.worker()
        out_ = []
        try:
            for i in range(count):
                t0 = time.perf_counter()
                r = H.register_unit(w, kind="dwelling", provenance_uid=prov, basis="synthetic", actor_subject=GRANTED,
                                    idempotency_key=f"gate-cost-{tag}-{i:05d}", parent_wsp_id=b.wsp_id, attributes={"level": 1})
                out_.append((time.perf_counter() - t0) * 1000.0)
                assert r["created"]
        finally:
            w.dispose()
        return out_

    m = max(20, n // 2)
    register(5, "warm")
    su = ops_.db.superuser()
    try:
        with_gate = register(m, "on")
        with su.begin() as c:
            c.execute(text("ALTER TABLE asset DISABLE TRIGGER trg_asset_real_dwelling_gate"))
        try:
            without_gate = register(m, "off")
        finally:
            with su.begin() as c:
                c.execute(text("ALTER TABLE asset ENABLE TRIGGER trg_asset_real_dwelling_gate"))
    finally:
        su.dispose()
    write_path = {"what": "register_unit(kind='dwelling', simulated) — one transaction each, as twin_worker", "samples_each": m,
                  "gate_enabled": {"p50_ms": round(pct(with_gate, 0.50), 3), "p95_ms": round(pct(with_gate, 0.95), 3)},
                  "gate_disabled": {"p50_ms": round(pct(without_gate, 0.50), 3), "p95_ms": round(pct(without_gate, 0.95), 3)},
                  "p50_difference_ms": round(pct(with_gate, 0.50) - pct(without_gate, 0.50), 3)}
    base = results["public building, signed-in user (no gate consequence)"]["p50_ms"]
    doc = {"what": "latency of the dwelling access gate of the twin API (GET /v1/assets/{wsp_id})", "class": "DEV — baseline, not a target",
           "method": "in-process test client (no network), throwaway PostgreSQL cluster of the twin test suite, fake session authority, "
                     "10 warm-up requests discarded, sequential requests, nearest-rank percentiles",
           "load_average_1_5_15": list(os.getloadavg()), "cpu_count": os.cpu_count(), "results": results,
           "database_gate_on_the_allowed_write_path": write_path,
           "overhead_p50_ms_against_public_read": {k: round(v["p50_ms"] - base, 3) for k, v in results.items()}}
    path = os.environ.get("TWIN_DWELLING_GATE_LATENCY_OUT", "").strip()
    if path:
        with open(path, "w") as f:
            json.dump(doc, f, indent=1)
    assert all(v["samples"] == n for v in results.values())
