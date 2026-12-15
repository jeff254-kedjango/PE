"""M10 critical infrastructure through the twin API (twin/api/infrastructure.py): coverage states, the public (class
C0) assets, and the fail-closed rules for sensitive infrastructure (class C4) — never listed, never exported, read
only under an Owner grant the DATABASE checks, with a reason, audited per asset. Throwaway clusters; every record,
county square, operator and grant is SYNTHETIC (infrastructure_support): this tests the software, not any real
infrastructure dataset — none is acquired."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import text

from PE.twin import infrastructure_contract as C

from .api_support import Api, keys, mint  # noqa: F401
from .infrastructure_support import (AUTHORITY, OTHER_AUTHORITY, compact_box, county_squares, generalisation_decision, grant,
                                     ingest, insert_grant, publish_generalised, q, revoke_owner_key, synthetic_bundle)
from .test_twin_api_residual_hardening import prod_env

PER_CELL = 12
N_C0_CELL = {"road": 12, "bridge": 12, "dam_reservoir": 12, "utility": 0, "facility": 8}
# the box that holds every synthetic record of the Nairobi square (a placement box, not a boundary): about 87 km²
BOX = ",".join(str(v) for v in compact_box("KE-30"))
ROUTES = ("/v1/infrastructure/coverage", f"/v1/infrastructure/assets?bbox={BOX}", f"/v1/infrastructure/export?bbox={BOX}",
          "/v1/infrastructure/restricted?county=KE-30&family=utility", "/v1/infrastructure/quality",
          "/v1/infrastructure/assets/wsp:utility_asset:" + "0" * 26)
FORBIDDEN_IN_PUBLIC = ("SYN-KE-30-utility", "power_substation", "water_pipeline")


def err(r) -> tuple:
    return r.status_code, r.json()["error"]["code"]


def _api(db, keys, **env):
    a = Api(SimpleNamespace(db=db, worker=db.worker), keys, review=True, env={"TWIN_API_MAX_BBOX_KM2": "100", **env})
    a.authority.account(AUTHORITY, "authority")
    a.authority.account(OTHER_AUTHORITY, "authority")
    a.db = db
    return a


def _as(api, subject: str, role: str, reason: str | None = None) -> dict:
    h = {"Authorization": "Bearer " + mint(api.keys, subject, role=role)}
    return {**h, "X-Access-Reason": reason} if reason else h


@pytest.fixture
def bare(twin, keys):
    """A twin database with NOTHING in it: no county, no coverage record, no infrastructure record."""
    a = _api(twin, keys)
    yield a
    a.close()


@pytest.fixture
def infra_api(twin, keys):
    twin.units = county_squares(twin)
    ingest(twin, synthetic_bundle(per_cell=PER_CELL))
    a = _api(twin, keys)
    yield a
    a.close()


def _one(db, family, cls, iso="KE-30"):
    return q(db, """SELECT a.wsp_id, i.source_record_id FROM infrastructure_asset i JOIN asset a USING (asset_uid)
                     JOIN admin_unit u USING (admin_unit_uid) WHERE i.family = :f AND i.sensitivity_class = :c AND u.code = :iso
                    ORDER BY a.wsp_id LIMIT 1""", f=family, c=cls, iso=iso)[0]


def test_every_infrastructure_route_needs_a_session_and_none_writes(bare):
    for path in ROUTES:
        assert err(bare.client.get(path)) == (401, "unauthenticated"), path
        for method in ("post", "put", "patch", "delete"):
            assert getattr(bare.client, method)(path.split("?")[0], headers=bare.user()).status_code == 405, (method, path)


def test_without_any_record_every_family_has_an_explicit_state_never_no_infrastructure(bare):
    body = bare.get("/v1/infrastructure/coverage", headers=bare.user()).json()
    assert "NOT 'no infrastructure'" in body["statement"] and "NOT VERIFIED" in body["validation"]
    assert body["classification"] == {"C0": {"name": "Public geographic", "default_access": "Public"},
                                      "C4": {"name": "Sensitive infrastructure", "default_access": "Institutional / authorised operator"}}
    rows = body["coverage"]
    assert len(rows) == 15 and {r["family"] for r in rows} == set(C.FAMILIES) and {r["county"] for r in rows} == set(C.COUNTIES)
    for r in rows:
        assert r["state"] in ("not_acquired", "unavailable") and r["state_source"] == "infrastructure_contract_default"
        assert r["acquisition_status"] == "NOT ACQUIRED" and r["reason"] and r["external_dependency"] and r["catalogue_sources"]
        assert r["public_records"]["real"] == 0 and r["positional_accuracy"] == "NOT VERIFIED"
        assert "NOT 'no infrastructure'" in r["meaning"]
    by = {(r["family"], r["county"]): r["state"] for r in rows}
    assert by[("road", "KE-30")] == "not_acquired" and by[("bridge", "KE-31")] == "unavailable"
    only = bare.get("/v1/infrastructure/coverage", headers=bare.user(), county="KE-28", family="utility").json()["coverage"]
    assert [(r["family"], r["county"]) for r in only] == [("utility", "KE-28")] and "DS-INF-005" in only[0]["reason"]
    assert err(bare.get("/v1/infrastructure/coverage", family="pipeline")) == (422, "invalid_input")
    assert err(bare.get("/v1/infrastructure/coverage", county="KE-47")) == (422, "invalid_input")
    # an empty list is not an empty world: the answer says so and carries the state
    listing = bare.get("/v1/infrastructure/assets", headers=bare.user(), bbox=BOX, family="road").json()
    assert listing["features"] == [] and listing["count"] == 0 and "not 'no infrastructure'" in listing["note"]
    assert listing["restricted"]["cells"] == [] and "NOT 'no sensitive infrastructure'" in listing["restricted"]["note"]
    assert {c["state"] for c in listing["coverage"]} == {"not_acquired"}


def test_synthetic_records_never_change_a_coverage_state_and_are_labelled_everywhere(infra_api):
    rows = infra_api.get("/v1/infrastructure/coverage", headers=infra_api.user(), county="KE-30").json()["coverage"]
    for r in rows:                                                   # 60 synthetic records in the county — still not acquired
        assert r["state"] in ("not_acquired", "unavailable") and r["state_source"] == "infrastructure_contract_default"
        assert r["public_records"]["real"] == 0 and r["public_records"]["synthetic"] == N_C0_CELL[r["family"]]
    body = infra_api.get("/v1/infrastructure/assets", headers=infra_api.user(), bbox=BOX).json()
    assert body["count"] == sum(N_C0_CELL.values()) and body["next_cursor"] is None
    for f in body["features"]:
        assert f["synthetic"] is True and "SYNTHETIC TEST FIXTURE" in f["synthetic_note"]
        assert f["sensitivity_class"] == "C0" and f["positional_accuracy"] == "NOT VERIFIED" and f["crs"] == "EPSG:4326"
        assert f["source"]["source_id"] == "m10.synthetic_fixture" and f["county"] == "KE-30"
    # a coverage record that claims more than this version can know is not believed
    with infra_api.db.superuser().begin() as c:
        c.execute(text("ALTER TABLE coverage_record DISABLE TRIGGER trg_coverage_record_infrastructure_check"))
        c.execute(text("INSERT INTO coverage_record (layer, admin_unit_uid, dimension, state, origin_basis, evaluated_at, evidence_ref) "
                       "SELECT 'infrastructure_roads', admin_unit_uid, 'quality', 'validated', '{external_reference}', now(), 'by hand' "
                       "FROM admin_unit WHERE code = 'KE-30'"))
        c.execute(text("ALTER TABLE coverage_record ENABLE TRIGGER trg_coverage_record_infrastructure_check"))
    road = infra_api.get("/v1/infrastructure/coverage", county="KE-30", family="road").json()["coverage"][0]
    assert road["state"] == "inconsistent_coverage_record" and road["state_source"] == "coverage_record_refused"


def test_the_public_list_is_bounded_paginated_and_holds_class_c0_only_for_every_role(infra_api):
    api = infra_api
    listings = {}
    for name, headers in (("user", api.user()), ("staff", api.staff()), ("admin", api.admin()),
                          ("authority", _as(api, AUTHORITY, "authority", "a reason does not widen the public list"))):
        r = api.get("/v1/infrastructure/assets", headers=headers, bbox=BOX)
        assert r.status_code == 200, name
        listings[name] = sorted(f["wsp_id"] for f in r.json()["features"])
        assert not any(s in r.text for s in FORBIDDEN_IN_PUBLIC) and "utility" not in {f["family"] for f in r.json()["features"]}
        assert {f["sensitivity_class"] for f in r.json()["features"]} == {"C0"}
    assert len(set(map(tuple, listings.values()))) == 1                     # no role sees more through the public route
    public = set(listings["user"])
    c4 = {r[0] for r in q(api.db, "SELECT a.wsp_id FROM infrastructure_asset i JOIN asset a USING (asset_uid) WHERE i.sensitivity_class = 'C4'")}
    assert c4 and not public & c4
    # filters and keyset pagination
    fac = api.get("/v1/infrastructure/assets", bbox=BOX, family="facility").json()
    assert fac["count"] == 8 and {f["asset_type"] for f in fac["features"]} == {"health_facility"}
    assert api.get("/v1/infrastructure/assets", bbox=BOX, county="KE-28").json()["count"] == 0
    seen, cursor, pages = [], None, 0
    while True:
        page = api.get("/v1/infrastructure/assets", bbox=BOX, family="road", limit=5, **({"cursor": cursor} if cursor else {})).json()
        seen += [f["wsp_id"] for f in page["features"]]
        pages += 1
        assert page["count"] <= 5 and page["bounds"]["limit"] == 5
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert pages == 3 and len(seen) == len(set(seen)) == 12 and seen == sorted(seen)
    # bounds
    assert err(api.get("/v1/infrastructure/assets")) == (422, "invalid_input")                       # a bbox is mandatory
    assert err(api.get("/v1/infrastructure/assets", bbox="35.0,-2.0,38.0,1.0")) == (413, "query_too_large")
    assert err(api.get("/v1/infrastructure/assets", bbox="36.9,-1.2,36.8,-1.3")) == (422, "invalid_input")
    assert err(api.get("/v1/infrastructure/assets", bbox=BOX, family="pipeline")) == (422, "invalid_input")
    assert err(api.get("/v1/infrastructure/assets", bbox=BOX, cursor="' OR 1=1 --")) == (422, "invalid_input")
    assert api.get("/v1/infrastructure/assets", bbox=BOX, limit=100000).json()["bounds"]["limit"] == 500


def test_a_sensitive_asset_does_not_exist_for_a_reader_without_authority_on_any_route(infra_api):
    api = infra_api
    c4, c4_record = _one(api.db, "utility", "C4")
    c0, c0_record = _one(api.db, "road", "C0")
    unknown = "wsp:utility_asset:" + "0" * 26
    assert api.get(f"/v1/infrastructure/assets/{c0}", headers=api.user()).json()["wsp_id"] == c0
    for headers in (api.user(), _as(api, "weespas-user-0007", "user", "curious")):
        for wsp in (c4, unknown):                                     # the same answer for "restricted" and "does not exist"
            assert err(api.get(f"/v1/infrastructure/assets/{wsp}", headers=headers)) == (404, "not_found")
    # the generic asset routes of the API (any kind) do not serve it either: the database hides the identity itself
    for path in (f"/v1/assets/{c4}", f"/v1/assets/{c4}/xrefs", f"/v1/assets/{c4}/geometry-versions", f"/v1/assets/{c4}/attributes",
                 f"/v1/assets/{c4}/lineage"):
        for headers in (api.user(), api.staff(), api.admin()):
            assert err(api.get(path, headers=headers)) == (404, "not_found"), path
    assert api.get(f"/v1/assets/{c0}", headers=api.user()).status_code == 200
    resolve = lambda rid: api.get("/v1/xrefs/resolve", source_id="m10.synthetic_fixture", external_id=rid).json()["assets"]  # noqa: E731
    assert resolve(c4_record) == []                 # (that route resolves BUILDING references only: a C0 road is not listed either)
    assert resolve(c0_record) == []
    assert err(api.get("/v1/infrastructure/assets/wsp:building:" + "0" * 26)) == (404, "not_found")
    assert err(api.get("/v1/infrastructure/assets/not-an-id")) == (422, "invalid_input")
    # a role that could be authorised, without a grant: refused by the database — for an existing and an invented id alike
    for subject, role in ((AUTHORITY, "authority"), ("weespas-user-0042", "staff"), ("weespas-admin-0001", "admin")):
        for wsp in (c4, unknown):
            assert err(api.get(f"/v1/infrastructure/assets/{wsp}", headers=_as(api, subject, role, "no grant exists"))) == (403, "forbidden")
        assert err(api.get(f"/v1/infrastructure/assets/{c4}", headers=_as(api, subject, role))) == (400, "invalid_request")
    assert q(api.db, "SELECT count(*) FROM restricted_access_audit") == [(0,)]


def test_restricted_infrastructure_is_read_through_the_api_only_under_a_grant_with_a_reason_and_is_audited(infra_api):
    api = infra_api
    c4, _ = _one(api.db, "utility", "C4")
    area = dict(county="KE-30", family="utility")
    why = "network outage coordination (synthetic test)"
    assert err(api.get("/v1/infrastructure/restricted", headers=api.user(), **area)) == (403, "forbidden")
    assert err(api.get("/v1/infrastructure/restricted", headers=_as(api, AUTHORITY, "authority"), **area)) == (400, "invalid_request")
    assert err(api.get("/v1/infrastructure/restricted", headers=_as(api, AUTHORITY, "authority", why), **area)) == (403, "forbidden")
    grant(api.db, AUTHORITY, "utility", "KE-30")                    # TEST FIXTURE: stands in for an Owner decision
    r = api.get("/v1/infrastructure/restricted", headers=_as(api, AUTHORITY, "authority", why), **area)
    assert r.status_code == 200
    body = r.json()
    assert body["sensitivity_class"] == "C4" and body["audited"] is True and body["capability"] == "institutional_read"
    assert body["count"] == PER_CELL and body["next_cursor"] is None and body["positional_accuracy"] == "NOT VERIFIED"
    for a in body["assets"]:
        assert a["family"] == "utility" and a["sensitivity_class"] == "C4" and a["geometry"]["coordinates"]
        assert a["synthetic"] is True and "SYNTHETIC TEST FIXTURE" in a["synthetic_note"] and "owner_operator" in a
    audit = q(api.db, "SELECT subject, role, action, reason, request_id FROM restricted_access_audit ORDER BY at")
    assert len(audit) == 1 + PER_CELL and {a[:2] for a in audit} == {(AUTHORITY, "authority")} and {a[3] for a in audit} == {why}
    assert {a[4] for a in audit} == {r.headers["X-Request-ID"]}                       # traceable to the HTTP request
    # one asset, by identifier
    one = api.get(f"/v1/infrastructure/assets/{c4}", headers=_as(api, AUTHORITY, "authority", why))
    assert one.status_code == 200 and one.json()["wsp_id"] == c4 and one.json()["audited"] is True
    # the grant is for this family and county, and for this account: nothing else opens
    hdr = _as(api, AUTHORITY, "authority", why)
    assert err(api.get("/v1/infrastructure/restricted", headers=hdr, county="KE-28", family="utility")) == (403, "forbidden")
    assert err(api.get("/v1/infrastructure/restricted", headers=hdr, county="KE-30", family="facility")) == (403, "forbidden")
    assert err(api.get("/v1/infrastructure/restricted", headers=_as(api, OTHER_AUTHORITY, "authority", why), **area)) == (403, "forbidden")
    assert err(api.get("/v1/infrastructure/restricted", headers=api.staff() | {"X-Access-Reason": why}, **area)) == (403, "forbidden")
    elsewhere, _ = _one(api.db, "utility", "C4", "KE-28")
    assert err(api.get(f"/v1/infrastructure/assets/{elsewhere}", headers=hdr)) == (404, "not_found")
    # bounds of the restricted route: the page size is capped, a bounding box narrows, the cursor continues
    assert err(api.get("/v1/infrastructure/restricted", headers=hdr, limit=101, **area)) == (422, "invalid_input")
    page = api.get("/v1/infrastructure/restricted", headers=hdr, limit=5, **area).json()
    assert page["count"] == 5 and page["next_cursor"]
    nxt = api.get("/v1/infrastructure/restricted", headers=hdr, limit=5, cursor=page["next_cursor"], **area).json()
    assert not {a["wsp_id"] for a in nxt["assets"]} & {a["wsp_id"] for a in page["assets"]}
    assert api.get("/v1/infrastructure/restricted", headers=hdr, bbox="36.66,-1.45,36.67,-1.44", **area).json()["count"] == 0
    # the public routes are unchanged by the grant: the authorised account still gets no C4 there
    assert not any(s in api.get("/v1/infrastructure/assets", headers=hdr, bbox=BOX).text for s in FORBIDDEN_IN_PUBLIC)
    # a withdrawn grant ends the access at once
    grant(api.db, AUTHORITY, "utility", "KE-30", action="withdraw")
    assert err(api.get("/v1/infrastructure/restricted", headers=hdr, **area)) == (403, "forbidden")


def test_exports_hold_public_records_only_and_restricted_infrastructure_is_never_exported(infra_api):
    api = infra_api
    grant(api.db, AUTHORITY, "utility", "KE-30")
    fc = api.get("/v1/infrastructure/export", headers=api.user(), bbox=BOX).json()
    assert fc["type"] == "FeatureCollection" and fc["count"] == sum(N_C0_CELL.values()) and fc["restricted"] == {"class": "C4", "exported": False}
    assert {f["properties"]["sensitivity_class"] for f in fc["features"]} == {"C0"} and all(f["properties"]["synthetic"] for f in fc["features"])
    assert not any(s in str(fc) for s in FORBIDDEN_IN_PUBLIC)
    for headers in (api.user(), api.admin(), _as(api, AUTHORITY, "authority", "even with a grant and a reason")):
        assert err(api.get("/v1/infrastructure/export", headers=headers, bbox=BOX, include_restricted="true")) == (403, "export_refused")
    assert err(api.get("/v1/infrastructure/export", bbox="35.0,-2.0,38.0,1.0")) == (413, "query_too_large")


def test_the_quality_report_route_is_for_reviewers_and_says_what_it_cannot_see(infra_api):
    api = infra_api
    assert err(api.get("/v1/infrastructure/quality", headers=api.user())) == (403, "forbidden")
    assert err(api.get("/v1/infrastructure/quality", headers=_as(api, AUTHORITY, "authority"))) == (403, "forbidden")
    rep = api.get("/v1/infrastructure/quality", headers=api.staff()).json()
    assert "class C0 records only" in rep["scope"] and "NOT counted" in rep["scope"]
    s = rep["summary"]
    assert s["real_records"] == 0 and s["synthetic_records"] == sum(N_C0_CELL.values()) * 3
    assert s["positional_accuracy"] == "NOT VERIFIED" and s["attribute_completeness"] == "NOT RUN" and s["freshness"] == "NOT VERIFIED"
    assert {c["evidence"] for c in rep["cells"] if c["family"] == "utility"} == {"none"}


def test_generalised_presence_of_sensitive_assets_is_a_cell_and_nothing_else(twin, keys):
    twin.units = county_squares(twin)
    ingest(twin, synthetic_bundle(per_cell=PER_CELL, c4_public_disclosure="generalised",
                                  decision_uid=generalisation_decision(twin)))        # a SYNTHETIC verified Owner decision
    api = _api(twin, keys)
    try:
        # 0027: a decided dataset shows nothing until a disclosure policy for the family and county is active too
        assert api.get("/v1/infrastructure/assets", headers=api.user(), bbox=BOX).json()["restricted"]["cells"] == []
        publish_generalised(twin)
        body = api.get("/v1/infrastructure/assets", headers=api.user(), bbox=BOX).json()
        cells = body["restricted"]["cells"]
        assert cells and body["restricted"]["cell_size_m"] == 1000 and {c["family"] for c in cells} == {"utility", "facility"}
        for c in cells:
            assert set(c) == {"family", "county", "cell_size_m", "cell", "synthetic", "synthetic_note"}
            assert c["cell"]["type"] == "Polygon" and len(c["cell"]["coordinates"][0]) == 5 and c["cell_size_m"] == 1000
            xs = [p[0] for p in c["cell"]["coordinates"][0]]
            assert 0.008 < max(xs) - min(xs) < 0.010                    # about 1 km of longitude at the equator, not a position
        assert not any(s in str(body) for s in FORBIDDEN_IN_PUBLIC) and {f["sensitivity_class"] for f in body["features"]} == {"C0"}
        # the Owner key is revoked: every decision signed with it falls, and the cells with them
        revoke_owner_key(twin)
        assert api.get("/v1/infrastructure/assets", headers=api.user(), bbox=BOX).json()["restricted"]["cells"] == []
    finally:
        api.close()


def test_a_production_instance_serves_no_synthetic_record(twin, keys):
    twin.units = county_squares(twin)
    ingest(twin, synthetic_bundle(per_cell=PER_CELL, c4_public_disclosure="generalised", decision_uid=generalisation_decision(twin)))
    publish_generalised(twin)
    c0, _ = _one(twin, "road", "C0")
    api = _api(twin, keys, **{k: v for k, v in prod_env(keys).items() if k not in ("TWIN_JWT_PUBLIC_KEY_PATH", "TWIN_JWT_SCOPE")})
    try:
        body = api.get("/v1/infrastructure/assets", headers=api.user(), bbox=BOX).json()
        assert body["features"] == [] and body["restricted"]["cells"] == [] and "not 'no infrastructure'" in body["note"]
        assert api.get("/v1/infrastructure/export", headers=api.user(), bbox=BOX).json()["features"] == []
        assert err(api.get(f"/v1/infrastructure/assets/{c0}", headers=api.user())) == (404, "not_found")
        rows = api.get("/v1/infrastructure/coverage", headers=api.user()).json()["coverage"]
        assert {r["public_records"]["synthetic"] for r in rows} == {0} and {r["state"] for r in rows} <= {"not_acquired", "unavailable"}
    finally:
        api.close()


def test_the_openapi_contract_documents_the_infrastructure_paths(bare):
    paths = bare.client.get("/openapi.json").json()["paths"]
    for p in ("/v1/infrastructure/coverage", "/v1/infrastructure/assets", "/v1/infrastructure/assets/{wsp_id}",
              "/v1/infrastructure/restricted", "/v1/infrastructure/export", "/v1/infrastructure/quality"):
        assert set(paths[p]) == {"get"}, p


# ---- 2026-12-15 reconciliation (0027): additive response fields, verified authority, restricted status ------------------------

def test_the_coverage_answer_has_fifteen_explained_states_with_sources_and_the_additive_fields(bare):
    body = bare.get("/v1/infrastructure/coverage", headers=bare.user()).json()
    assert body["coverage_states"] == list(C.COVERAGE_STATES)
    rows = body["coverage"]
    assert len(rows) == 15
    for r in rows:
        assert r["coverage_state"] in C.COVERAGE_STATES and r["coverage_state"] in ("not_acquired", "unavailable")
        assert "never 'no infrastructure'" in r["explanation"] and r["pathways"] and r["sources"]
        for s_ in r["sources"]:
            assert set(s_) == {"source", "provider", "evidence_kind", "catalogue_refs", "acquisition_date", "acquisition_possible",
                               "outstanding", "ingestion_permitted"}
            assert s_["ingestion_permitted"] is False and s_["acquisition_date"] == "NOT ACQUIRED"
    bridge = next(r for r in rows if r["family"] == "bridge" and r["county"] == "KE-30")
    assert set(bridge["pathways"]) == {"observed_feature_candidate", "authoritative_register"}
    out = __import__("os").environ.get("TWIN_M10_COVERAGE_OUT")
    if out:                                                       # the 15 family × county states, as the API answers them
        with open(out, "w", encoding="utf-8") as fh:
            __import__("json").dump({"evidence": "disposable PostgreSQL with NO infrastructure record (the state of every standing "
                                                 "database); answered by GET /v1/infrastructure/coverage",
                                     "coverage_states": body["coverage_states"],
                                     "rows": [{k: r[k] for k in ("family", "county", "state", "coverage_state", "state_source",
                                                                 "explanation", "pathways")} | {"sources": [x["source"] for x in r["sources"]]}
                                              for r in rows]}, fh, indent=1)
    # the listing carries the eight-value state too (additive)
    listing = bare.get("/v1/infrastructure/assets", headers=bare.user(), bbox=BOX).json()
    assert {c["coverage_state"] for c in listing["coverage"]} <= {"not_acquired", "unavailable"}


def test_public_features_carry_the_additive_fields_and_nothing_restricted(infra_api):
    body = infra_api.get("/v1/infrastructure/assets", headers=infra_api.user(), bbox=BOX).json()
    for f in body["features"]:
        assert {"bridge_subtype", "evidence_kind", "bridge_evidence", "sources", "review_pending"} <= set(f)
        assert f["evidence_kind"] == "authoritative_register" and len(f["sources"]) == 1
        src = f["sources"][0]
        assert set(src) == {"source_id", "source_record_id", "source_version", "observed_on", "evidence_kind", "reconciliation",
                            "review_state", "synthetic"}
        assert src["reconciliation"] == "new_identity" and src["synthetic"] is True
        assert (f["bridge_subtype"] == "road") == (f["family"] == "bridge")
        assert (f["bridge_evidence"] == "structural_register_record") == (f["family"] == "bridge")
    one = infra_api.get(f"/v1/infrastructure/assets/{body['features'][0]['wsp_id']}", headers=infra_api.user()).json()
    assert one["sources"] and "bridge_subtype" in one
    fc = infra_api.get("/v1/infrastructure/export", headers=infra_api.user(), bbox=BOX).json()
    assert all("sources" in f["properties"] for f in fc["features"]) and not any(s in str(fc) for s in FORBIDDEN_IN_PUBLIC)
    rep = infra_api.get("/v1/infrastructure/quality", headers=infra_api.staff()).json()
    assert len(rep["datasets"]) == 1 and rep["datasets"][0]["evidence"] == "synthetic_fixture"
    d = rep["datasets"][0]
    assert d["observations"] == sum(N_C0_CELL.values()) * 3 and d["c4_observations"] == 0     # what the read credential sees
    assert d["positional_accuracy"]["status"] == "NOT VERIFIED" and d["attribute_completeness"]["status"] == "NOT VERIFIED"


def test_a_text_approval_is_no_grant_and_a_revoked_owner_key_ends_every_c4_read(infra_api):
    from PE.ops.db import assertions as A  # noqa: F401
    api = infra_api
    area = dict(county="KE-30", family="utility")
    why = "network outage coordination (synthetic test)"
    hdr = _as(api, AUTHORITY, "authority", why)
    # a non-empty approval_reference alone is refused by the database (no Owner decision)
    import pytest as _pytest
    from sqlalchemy.exc import DBAPIError
    with _pytest.raises(DBAPIError) as exc:
        insert_grant(api.db, AUTHORITY, "utility", "KE-30", approval_reference="OWNER APPROVED 2026-12-15 (text)")
    assert exc.value.orig.pgcode == "42501" and "verified Project-Owner decision" in str(exc.value.orig)
    refused = api.get("/v1/infrastructure/restricted", headers=hdr, **area)
    assert err(refused) == (403, "forbidden") and "SYN-" not in refused.text and "wsp:" not in refused.text
    grant(api.db, AUTHORITY, "utility", "KE-30")                       # on a SYNTHETIC verified decision
    ok = api.get("/v1/infrastructure/restricted", headers=hdr, **area).json()
    assert ok["count"] == PER_CELL and ok["authority"]["owner_decision_uid"] and ok["authority"]["grant_uid"]
    revoke_owner_key(api.db)                                          # the Owner key is withdrawn
    gone = api.get("/v1/infrastructure/restricted", headers=hdr, **area)
    assert err(gone) == (403, "forbidden") and "SYN-" not in gone.text and "wsp:" not in gone.text
    c4, _ = _one(api.db, "utility", "C4")
    assert err(api.get(f"/v1/infrastructure/assets/{c4}", headers=hdr)) == (403, "forbidden")


def test_every_route_answers_errors_without_disclosing_anything(infra_api):
    api = infra_api
    for path, params, want in (
            ("/v1/infrastructure/assets", {"bbox": "a,b,c,d"}, (422, "invalid_input")),
            ("/v1/infrastructure/assets", {"bbox": BOX, "limit": 0}, (422, "invalid_input")),
            ("/v1/infrastructure/assets", {"bbox": BOX, "county": "KE-99"}, (422, "invalid_input")),
            ("/v1/infrastructure/export", {"bbox": BOX, "family": "x"}, (422, "invalid_input")),
            ("/v1/infrastructure/export", {"bbox": BOX, "cursor": "wsp:x"}, (422, "invalid_input")),
            ("/v1/infrastructure/restricted", {"county": "KE-30"}, (422, "invalid_input")),
            ("/v1/infrastructure/restricted", {"county": "KE-99", "family": "utility"}, (422, "invalid_input")),
            ("/v1/infrastructure/coverage", {"family": "bridges"}, (422, "invalid_input"))):
        r = api.get(path, headers=api.user(), **params)
        assert err(r) == want, (path, params, r.text)
        assert not any(s in r.text for s in FORBIDDEN_IN_PUBLIC)
    # a page of the export is bounded and continues by cursor
    page = api.get("/v1/infrastructure/export", headers=api.user(), bbox=BOX, family="road", limit=5).json()
    assert page["count"] == 5 and page["next_cursor"] and page["bounds"]["limit"] == 5
    nxt = api.get("/v1/infrastructure/export", headers=api.user(), bbox=BOX, family="road", limit=5, cursor=page["next_cursor"]).json()
    assert not {f["id"] for f in nxt["features"]} & {f["id"] for f in page["features"]}
