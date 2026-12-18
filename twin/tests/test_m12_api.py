"""M12 through the twin API, against a disposable PostgreSQL + PostGIS database with the real restricted credentials
(twin_api reads; twin_reviewer executes the audited owner functions): the owner's submission and review journey, the
public answer, the refusals, the two taps, and what every payload says. The session authority is the test stand-in of
twin/tests/api_support.py; building identities are DEVELOPMENT identities (admitted from an artificial fixture run —
origin simulated); owners, attestations and evidence references are SYNTHETIC. No real building, owner or file.

Criteria (docs/insar-city-digital-twin/m12/assignment-2026-12-17.md): M12-COND-2 … M12-COND-7, M12-ACC-1."""
from __future__ import annotations

import datetime as dt
import uuid

import pytest

from PE.twin.api import discovery_eligibility as rule
from PE.twin.condition import attestation as AT
from PE.twin.condition import service as CS
from PE.twin.condition import vocabulary as V

from . import m12_support as S
from .api_support import Api, SCOPE, keys, mint  # noqa: F401
from .m12_support import OTHER_OWNER, OWNER, STRANGER
from .operations_support import ops, ws1_runs, ws1_template  # noqa: F401

ATT = AT.HEADER


class Owners(Api):
    """The API with two synthetic owner accounts known to the (test) session authority."""

    def __init__(self, ops, keys, **kw):
        kw["env"] = {"TWIN_API_CONTRIBUTIONS_PER_MINUTE": "1000", **(kw.get("env") or {})}
        super().__init__(ops, keys, **kw)
        self.authority.account(OWNER, "agent")
        self.authority.account(OTHER_OWNER, "agent")

    def as_(self, sub: str, role: str = "agent", wsp: str | None = None, **att) -> dict:
        h = {"Authorization": "Bearer " + mint(self.keys, sub, role=role)}
        if wsp is not None:
            h[ATT] = S.ownership_attestation(self.keys, sub, wsp, **att)
        return h

    def submit(self, wsp: str, body: dict, headers: dict | None = None):
        return self.client.post(f"/v1/assets/{wsp}/condition/submissions", json=body, headers=headers or self.as_(OWNER, wsp=wsp))


@pytest.fixture
def api(ops, keys):
    a = Owners(ops, keys)
    yield a
    a.close()


@pytest.fixture
def buildings(api):
    """Two admitted DEVELOPMENT identities of the fixture run (origin simulated, evidence artificial_test_fixture)."""
    return [api.ops.admit(api.ops.candidate(n)).wsp_id for n in ("FAR", "SAME")]


def err(r) -> tuple:
    return r.status_code, r.json()["error"]["code"]


A = lambda attribute, value, unit="1", **kw: {"attribute": attribute, "value": value, "unit": unit, **kw}   # noqa: E731


def body(assertions, **kw) -> dict:
    return {"idempotency_key": "key-" + uuid.uuid4().hex, "basis": "owner_knowledge", "assertions": assertions, **kw}


def attr(payload: dict, name: str) -> dict:
    return next(a for a in payload["attributes"] if a["attribute"] == name)


# ---- what every answer says -------------------------------------------------------------------------------------------
def test_every_route_needs_a_session_and_the_vocabulary_says_what_a_record_is_not(api, buildings):
    w = buildings[0]
    for method, path in (("get", "/v1/condition/vocabulary"), ("get", "/v1/condition/bim/profile"), ("get", f"/v1/assets/{w}/condition"),
                         ("get", f"/v1/assets/{w}/condition?scope=owner"), ("post", f"/v1/assets/{w}/condition/owner-link"),
                         ("post", f"/v1/assets/{w}/condition/submissions"), ("get", f"/v1/assets/{w}/bim"), ("post", "/v1/condition/bim"),
                         ("post", f"/v1/assets/{w}/bim/{uuid.uuid4()}/withdrawal"), ("get", f"/v1/assets/{w}/bim/tiles/tileset.json")):
        assert err(getattr(api.client, method)(path)) == (401, "unauthenticated"), path
    voc = api.get("/v1/condition/vocabulary", headers=api.user()).json()
    assert voc["contract"] == "pe-m12-condition/1" and len(voc["attributes"]) == 12
    assert "not a professional certification" in voc["disclaimer"] and "not a safety guarantee" in voc["disclaimer"]
    assert voc["professional_verification"]["available"] is False and "M13" in voc["professional_verification"]["reason"]
    assert [p["tier"] for p in voc["precedence"]] == [1, 2, 3, 4, 5] and voc["unknown_confidence"] == "unknown"
    assert voc["evidence_states"]["submitted"] == "Submitted — not verified" and voc["provenance_missing_label"] == "PROVENANCE MISSING"
    assert all(a["unit"] and a["basis"] for a in voc["attributes"])


def test_m12_cond_7_owner_submission_and_review_journey_end_to_end(api, buildings):
    """M12-COND-7 / M12-COND-5: the verified owner submits assertions with evidence references; the system validates the
    building identity, the attribute, value and unit, records provenance and the evidence state, keeps earlier assertions,
    exposes the current value with its source and quality state — and records the access and change events."""
    w = buildings[0]
    b1 = body([A("construction_year", 1998, "year"), A("construction_material", "reinforced_concrete", confidence=0.6),
               A("occupancy_status", "occupied")], basis="document", evidence=[S.evidence_ref(3)], statement="as on the completion certificate")
    first = api.submit(w, b1)
    assert first.status_code == 201, first.text
    out = first.json()
    assert out["evidence_state"] == "submitted" and out["evidence_state_label"] == "Submitted — not verified" and out["verified"] is False
    assert out["development_data"] is True and out["development_label"] == "Development data"
    assert "not a professional certification" in out["disclaimer"] and out["professional_verification"]["available"] is False
    assert out["submission"]["replay"] is False and len(out["submission"]["assertions"]) == 3
    # review: the owner reads the records back (no attestation needed while the link is in force)
    r = api.get(f"/v1/assets/{w}/condition?scope=owner", headers=api.as_(OWNER))
    assert r.status_code == 200 and r.headers["Cache-Control"] == "no-store"
    view = r.json()
    assert (view["scope"], view["audited"], view["wsp_id"]) == ("owner", True, w)
    assert view["building"]["eligible"] is True and view["building"]["environment"] == "development"
    assert view["development_data"] is True and view["development_label"] == "Development data" and "not a real-data admission" in view["development_note"]
    assert len(view["attributes"]) == 12                                       # every vocabulary attribute, recorded or not
    year = attr(view, "construction_year")
    cur = year["current"]
    assert (year["state"], cur["value"], cur["unit"], year["has_conflict"]) == ("recorded", 1998, "year", False)
    # M12-COND-5: the assertion carries identity, attribute, value + unit, provenance, confidence, evidence state, both times
    assert cur["assertion_uid"] and cur["recorded_at"] and cur["superseded_at"] is None and "valid_from" in cur and "valid_to" in cur
    assert (cur["confidence"], cur["confidence_label"]) == (None, "unknown")   # unknown stays unknown
    assert (cur["evidence_state"], cur["verified"], cur["source_category"], cur["precedence_tier"]) == ("submitted", False, "owner_submitted", 2)
    prov = cur["provenance"]
    assert prov["state"] == "present" and prov["source_id"] == "owner.property_condition" and prov["access_class"] == "owner"
    assert prov["source_version"] == out["submission"]["submission_uid"] and "basis: document" in prov["method"]
    assert any("not a professional certification" in x for x in cur["limitations"]) and any("DEVELOPMENT DATA" in x for x in cur["limitations"])
    assert cur["submission"]["submitted_by_caller"] is True and cur["submission"]["evidence_items"] == 1
    assert attr(view, "construction_material")["current"]["confidence"] == 0.6
    assert attr(view, "roof_material")["state"] == "not_recorded" and attr(view, "roof_material")["current"] is None
    sub = view["submissions"][0]
    assert sub["evidence"] == [S.evidence_ref(3)] and sub["statement"] == "as on the completion certificate" and sub["basis"] == "document"
    # the same submission again: the recorded one answers (200), nothing is written twice
    again = api.submit(w, b1)
    assert again.status_code == 200 and again.json()["submission"]["replay"] is True
    assert again.json()["submission"]["submission_uid"] == out["submission"]["submission_uid"]
    # every change and read is on the audit trail, under the verified subject
    trail = api.ops.rows("""SELECT r.action, r.subject FROM restricted_access_audit r JOIN asset a USING (asset_uid)
                             WHERE a.wsp_id = :w ORDER BY r.at""", w=w)
    assert [t[0] for t in trail] == ["condition.owner_link.attested", "condition.submitted", "condition.condition.read_owner"]
    assert {t[1] for t in trail} == {OWNER}


def test_m12_cond_2_history_and_conflicts_are_exposed_never_dropped(api, buildings):
    w = buildings[0]
    one = api.submit(w, body([A("storeys_above_ground", 3)])).json()["submission"]
    assert api.submit(w, body([A("storeys_above_ground", 5)]), api.as_(OTHER_OWNER, wsp=w, prop="prop-0002")).status_code == 201
    view = api.get(f"/v1/assets/{w}/condition?scope=owner", headers=api.as_(OWNER)).json()
    s = attr(view, "storeys_above_ground")
    assert s["has_conflict"] is True and s["current"]["value"] == 5             # the most recent within the tier is current …
    assert [c["value"] for c in s["conflicts"]] == [3] and s["conflicts"][0]["live"] is True      # … and the other value is listed
    assert {h["value"] for h in s["history"]} == {3, 5} and len(s["history"]) == 2
    assert s["conflicts"][0]["submission"]["submitted_by_caller"] is True and s["current"]["submission"]["submitted_by_caller"] is False
    # a correction supersedes the owner's own earlier assertion: it leaves the live set and stays in the history
    old = one["assertions"][0]["assertion_uid"]
    assert api.submit(w, body([A("storeys_above_ground", 5, supersedes=old)])).status_code == 201
    s = attr(api.get(f"/v1/assets/{w}/condition?scope=owner", headers=api.as_(OWNER)).json(), "storeys_above_ground")
    assert s["has_conflict"] is False and s["conflicts"] == [] and len(s["history"]) == 3
    closed = next(h for h in s["history"] if h["assertion_uid"] == old)
    assert closed["live"] is False and closed["superseded_at"] and closed["value"] == 3
    # nobody supersedes someone else's assertion
    theirs = next(h for h in s["history"] if h["submission"]["submitted_by_caller"] is False)["assertion_uid"]
    assert err(api.submit(w, body([A("storeys_above_ground", 9, supersedes=theirs)]))) == (409, "conflict")


def test_the_api_validates_identity_attribute_value_and_unit(api, buildings):
    w = buildings[0]
    for bad, want in ((body([A("construction_year", 1998, "m")]), (422, "invalid_input")),
                      (body([A("construction_year", 2999, "year")]), (422, "invalid_input")),
                      (body([A("construction_material", "gold")]), (422, "invalid_input")),
                      (body([A("is_it_safe", True)]), (422, "invalid_input")),
                      (body([A("insar_vertical_velocity", -1.0, "mm/yr")]), (422, "invalid_input")),
                      (body([A("primary_use", "residential")], basis="photograph"), (422, "invalid_input")),
                      (body([]), (422, "invalid_input")), ({"assertions": "x"}, (422, "invalid_input"))):
        assert err(api.submit(w, bad)) == want, bad
    r = api.client.post(f"/v1/assets/{w}/condition/submissions", content=b"{not json", headers={**api.as_(OWNER, wsp=w), "Content-Type": "application/json"})
    assert err(r) == (422, "invalid_input")
    # the key can travel in the Idempotency-Key header; a key reused for other content is a conflict
    b = {"basis": "owner_knowledge", "assertions": [A("primary_use", "residential")]}
    h = {**api.as_(OWNER, wsp=w), "Idempotency-Key": "header-key-0001"}
    assert api.client.post(f"/v1/assets/{w}/condition/submissions", json=b, headers=h).status_code == 201
    assert api.client.post(f"/v1/assets/{w}/condition/submissions", json=b, headers=h).status_code == 200
    assert err(api.client.post(f"/v1/assets/{w}/condition/submissions", json={**b, "basis": "document", "evidence": [S.evidence_ref(1)]}, headers=h)) == (409, "conflict")
    # identity: not a building identifier, an identifier nobody has, a candidate id
    for bad_id, want in (("wsp:dwelling:" + "0" * 26, 422), ("wsp:building:" + "0" * 26, 404), ("m4:cand:17", 422)):
        assert api.get(f"/v1/assets/{bad_id}/condition", headers=api.user()).status_code == want, bad_id
        assert api.submit(bad_id, body([A("primary_use", "residential")]), api.as_(OWNER, wsp=bad_id)).status_code in (want, 403), bad_id
    # nothing of a refused submission was recorded
    view = api.get(f"/v1/assets/{w}/condition?scope=owner", headers=api.as_(OWNER)).json()
    assert [a["attribute"] for a in view["attributes"] if a["state"] == "recorded"] == ["primary_use"]


# ---- access (M12-ACC-1) -------------------------------------------------------------------------------------------------
def test_m12_acc_1_only_the_attested_owner_reads_or_writes_owner_records(api, buildings):
    w, other = buildings
    assert api.submit(w, body([A("occupancy_status", "vacant"), A("construction_year", 2011, "year")], basis="photograph",
                              evidence=[S.evidence_ref(9, "photo")])).status_code == 201
    # the attestation: needed for a write, for THIS session's subject, THIS building, from the Weespas key, short-lived
    refusals = {
        "none": api.as_(OTHER_OWNER),
        "for another subject": {**api.as_(OTHER_OWNER), ATT: S.ownership_attestation(api.keys, OWNER, w)},
        "for another building": {**api.as_(OTHER_OWNER), ATT: S.ownership_attestation(api.keys, OTHER_OWNER, other)},
        "expired": api.as_(OTHER_OWNER, wsp=w, ttl_s=-5, iat_offset=-60),
        "too long-lived": api.as_(OTHER_OWNER, wsp=w, ttl_s=3600),
        "a session token is not an attestation": {**api.as_(OTHER_OWNER), ATT: mint(api.keys, OTHER_OWNER, role="agent")},
        "another scope": api.as_(OTHER_OWNER, wsp=w, scope="commerce_trade"),
        "signed by another key": api.as_(OTHER_OWNER, wsp=w, key=api.keys["foreign_private"]),
        "bad property": api.as_(OTHER_OWNER, wsp=w, prop="has space"),
    }
    for why, headers in refusals.items():
        assert err(api.submit(w, body([A("primary_use", "commercial")]), headers)) == (403, "forbidden"), why
        assert err(api.client.post(f"/v1/assets/{w}/condition/owner-link", headers=headers)) == (403, "forbidden"), why
    # an attestation presented with another account's SESSION is refused too (the session decides who is asking)
    stolen = {"Authorization": "Bearer " + mint(api.keys, STRANGER, role="user"), ATT: S.ownership_attestation(api.keys, OWNER, w)}
    assert err(api.submit(w, body([A("primary_use", "commercial")]), stolen)) == (403, "forbidden")
    # reading: every other session — user, another owner, staff, admin — gets one answer, and no data
    for who in (api.user(), api.as_(OTHER_OWNER), api.staff(), api.admin()):
        for path in (f"/v1/assets/{w}/condition?scope=owner", f"/v1/assets/{w}/bim", f"/v1/assets/{w}/bim/tiles/tileset.json"):
            r = api.get(path, headers=who)
            assert r.status_code in (403, 503) and "occupancy" not in r.text and "vacant" not in r.text, path
        assert err(api.get(f"/v1/assets/{w}/condition?scope=owner", headers=who)) == (403, "forbidden")
    # the owner of ONE building has no reach to another
    assert err(api.get(f"/v1/assets/{other}/condition?scope=owner", headers=api.as_(OWNER))) == (403, "forbidden")
    # PUBLIC answers carry no C2 / C3 information — and do not say whether any exists
    for who in (api.user(), api.staff(), api.as_(OWNER)):
        pub = api.get(f"/v1/assets/{w}/condition", headers=who).json()
        assert pub["scope"] == "public" and [a["attribute"] for a in pub["attributes"]] == ["insar_vertical_velocity"]
        assert pub["attributes"][0]["state"] == "not_recorded" and "submissions" not in pub and "audited" not in pub
        assert pub == {**api.get(f"/v1/assets/{other}/condition", headers=who).json(), "wsp_id": w}    # identical to a building with no records
        text = api.get(f"/v1/assets/{w}/condition", headers=who).text + api.get(f"/v1/assets/{w}/attributes", headers=who).text \
            + api.get(f"/v1/assets/{w}", headers=who).text + api.get(f"/v1/assets/{w}/observations", headers=who).text
        for secret in ("vacant", "occupancy_status", "construction_year", "owner.property_condition", OWNER, f"{9:064x}"):
            assert secret not in text, secret
    assert api.get(f"/v1/assets/{w}/attributes", headers=api.staff()).json()["attributes"] == []
    # refusals are audit events; nothing was written for anyone but the owner
    assert api.ops.scalar("SELECT count(DISTINCT subject) FROM condition_submission") == 1
    assert api.ops.scalar("SELECT count(*) FROM restricted_access_audit WHERE subject <> :o AND action LIKE 'condition.%'", o=OWNER) == 0


def test_the_production_tap_refuses_development_identities(ops, keys):
    """THE TWO-TAP RULE (TWIN_ENV): the same code in production accepts only a genuine, admitted, real-data identity.
    Every identity a test database can hold is a development identity — so production refuses them all, in the API
    (the eligibility rule) and again in the database. (The positive production path needs a real-data admitted identity:
    none exists anywhere reachable — NOT RUN.)"""
    w = ops.admit(ops.candidate("FAR")).wsp_id
    asset = {"wsp_id": w, "kind": "building", "status": "active", "issued_at": dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc), "valid_from": dt.date(2026, 1, 1),
             "valid_to": None, "origin_class": "simulated", "admission": {"evidence_class": "artificial_test_fixture"},
             "provenance": {"rests_on_simulation": True}}
    prod, dev = rule.evaluate(asset, [], production=True), rule.evaluate(asset, [], production=False)
    assert prod["eligible"] is False and "development-identity-refused" in prod["reasons"]
    assert dev["eligible"] is True and dev["development_data"] is True
    real = rule.evaluate({**asset, "origin_class": "external_reference", "admission": {"evidence_class": "real_data"},
                          "provenance": {"rests_on_simulation": False}}, [], production=True)
    assert real["eligible"] is True and real["development_data"] is False       # the rule's production path (a synthetic record of the shape)
    a = Owners(ops, keys, env={"TWIN_ENV": "production", "TWIN_WEESPAS_URL": "https://weespas.invalid",
                               "TWIN_WEESPAS_INTROSPECTION_SECRET": "x" * 40})
    try:
        h = lambda sub, wsp=None: a.as_(sub, wsp=wsp)                          # noqa: E731
        pub = a.client.get(f"/v1/assets/{w}/condition", headers=h(OWNER))
        assert pub.status_code == 200 and pub.json()["building"]["eligible"] is False and pub.json()["building"]["environment"] == "production"
        r = a.client.post(f"/v1/assets/{w}/condition/submissions", json=body([A("primary_use", "residential")]), headers=h(OWNER, w))
        assert err(r) == (409, "building_not_eligible") and "development-identity-refused" in r.json()["error"]["details"]["building"]["reasons"]
        assert err(a.client.post(f"/v1/assets/{w}/condition/owner-link", headers=h(OWNER, w))) == (409, "building_not_eligible")
        assert ops.scalar("SELECT count(*) FROM property_owner_link") == 0 and ops.scalar("SELECT count(*) FROM condition_submission") == 0
    finally:
        a.close()


# ---- what a payload never claims (M12-COND-4, M12-COND-6) -------------------------------------------------------------------
def test_m12_cond_4_missing_provenance_and_unknown_confidence_never_yield_verified():
    base = {"attribute": "construction_year", "value": 1990, "unit": "year", "origin_class": "field_observation", "precedence_tier": 2}
    missing = CS.shape_assertion({**base, "evidence_state": "professionally_verified", "confidence": 1.0, "provenance": None}, owner_scope=True)
    assert missing["provenance_state"] == "PROVENANCE MISSING" and missing["provenance"] == {"state": "PROVENANCE MISSING", "present": False}
    assert missing["verified"] is False and missing["source_category"] == "unknown" and "PROVENANCE MISSING" in missing["limitations"][0]
    empty = CS.shape_assertion({**base, "evidence_state": "professionally_verified", "confidence": 1.0, "provenance": {"source_id": None}}, owner_scope=False)
    assert empty["provenance_state"] == "PROVENANCE MISSING" and empty["verified"] is False
    unknown = CS.shape_assertion({**base, "evidence_state": "submitted", "confidence": None,
                                  "provenance": {"source_id": "owner.property_condition", "access_class": "owner", "limitations": ["x"]}}, owner_scope=False)
    assert (unknown["confidence"], unknown["confidence_label"], unknown["verified"]) == (None, "unknown", False)
    assert unknown["provenance"]["source_version"] == "UNKNOWN"                # an unknown version is flagged, not invented
    # only a professionally verified assertion WITH provenance is verified — whatever its confidence
    for state in ("submitted", "under_review", "contested", "rejected", "superseded", "not_applicable", None):
        for conf in (None, 0.0, 1.0):
            got = CS.shape_assertion({**base, "evidence_state": state, "confidence": conf, "provenance": {"source_id": "x.y"}}, owner_scope=False)
            assert got["verified"] is False, (state, conf)
    assert V.is_verified(evidence_state="professionally_verified", provenance_present=True) is True
    assert V.is_verified(evidence_state="professionally_verified", provenance_present=False) is False


def test_m12_cond_6_source_categories_are_distinguished_from_existing_origin_and_evidence_fields():
    cat = V.source_category
    assert cat(origin_class="field_observation", evidence_state="submitted", source_id=V.OWNER_SOURCE) == "owner_submitted"
    assert cat(origin_class="field_observation", evidence_state="professionally_verified", source_id="field.weespas_personnel") == "professional_verification"
    assert cat(origin_class="external_reference", evidence_state="not_applicable", source_id="county.records", access_class="institutional") == "authoritative_institution"
    assert cat(origin_class="satellite_derived", evidence_state="not_applicable", source_id="insar.sentinel1.hyp3_mintpy") == "remote_sensing_measurement"
    assert cat(origin_class="derived", evidence_state="not_applicable", source_id="insar.postprocess") == "model_derived"
    assert cat(origin_class="external_reference", evidence_state="submitted", source_id="footprints.osm") == "surveyed_or_reference"
    # simulated wins over every other label: a synthetic value is never presented as a measurement or a verification
    assert cat(origin_class="simulated", evidence_state="professionally_verified", source_id="insar.simulation.seed_synthetic") == "simulated"
    assert cat(origin_class="derived", evidence_state="not_applicable", source_id="insar.postprocess", rests_on_simulation=True) == "simulated"
    assert cat(origin_class=None, evidence_state="submitted", source_id=None) == "unknown"
    assert set(V.SOURCE_CATEGORIES) == {"professional_verification", "owner_submitted", "authoritative_institution", "surveyed_or_reference",
                                        "remote_sensing_measurement", "model_derived", "simulated", "unknown"}


def test_m12_insar_1_public_answer_labels_simulated_insar_and_never_calls_it_evidence(api, buildings):
    from PE.twin.condition import insar as INSAR
    w, bare = buildings
    S.link_insar_velocity(api.ops.db, w, -6.5, generation="gen-m12-api-sim")
    pub = api.get(f"/v1/assets/{w}/condition", headers=api.user()).json()
    ins = pub["remote_sensing"]["insar"]
    assert ins["state"] == "synthetic_only" and "not condition evidence" in ins["detail"] and "not a safety certification" in ins["rule"]
    assert "satellite_derived" in ins["dependency"] and pub["attributes"][0]["state"] == "not_recorded"    # nothing recorded from it
    assert api.get(f"/v1/assets/{bare}/condition", headers=api.user()).json()["remote_sensing"]["insar"]["state"] == "no_linked_measurement"
    wk = api.ops.worker()
    try:
        INSAR.derive(wk, production=False)                                     # the development tap records it — as SIMULATED
    finally:
        wk.dispose()
    cur = api.get(f"/v1/assets/{w}/condition", headers=api.user()).json()["attributes"][0]["current"]
    assert (cur["value"], cur["unit"], cur["source_category"], cur["precedence_tier"], cur["verified"]) == (-6.5, "mm/yr", "simulated", 5, False)
    assert cur["provenance"]["rests_on_simulation"] is True and cur["confidence_label"] == "unknown"
    assert "not an observation of the real world" in cur["source_category_label"]
