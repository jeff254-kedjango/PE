"""WP-C11 (2026-12-17) — ``discovery_eligibility`` of GET /v1/assets/{wsp_id}: contract ``pe-twin-discovery-eligibility/1``.

THE TWO-TAP RULE at the identity authority (twin/api/discovery_eligibility.py): the same registry record is answered by
the environment's own allowlist — production admits real-data origins only; development additionally admits
DEVELOPMENT identities (origin ``simulated`` / a non-real admission), always flagged ``development_data``.

Two kinds of test, labelled:
  * UNIT (no database): ``evaluate`` over hand-written asset records — every lifecycle condition, both taps, including
    the real-data positive path (no real-data identity exists in any test registry, so that path is unit-only);
  * API on a DISPOSABLE test registry (tests/api_support.py; SYNTHETIC fixtures — every identity there is origin
    ``simulated`` with an ``artificial_test_fixture`` admission, i.e. a development-class identity).
"""
from __future__ import annotations

import datetime as dt

import pytest
from fastapi.testclient import TestClient

from PE.twin.api import discovery_eligibility as D
from PE.twin.api.app import create_app
from PE.twin.identity import hierarchy as H
from PE.twin.identity import lifecycle as L

from .api_support import SCOPE, api, keys, reviewer_engine  # noqa: F401
from .operations_support import ops, simulated_provenance, ws1_runs, ws1_template  # noqa: F401
from .test_identity_matching import setup_scenarios

NOW = dt.datetime(2026, 12, 17, 12, 0, tzinfo=dt.timezone.utc)
WSP = "wsp:building:01J0C11TEST0000000000000A1"
OTHER = "wsp:building:01J0C11TEST0000000000000B3"


def record(**over) -> dict:
    """A GENUINE-shaped asset record (unit fixture — it names no real building)."""
    base = {"wsp_id": WSP, "kind": "building", "status": "active", "origin_class": "external_reference",
            "created_at": NOW - dt.timedelta(days=30), "valid_from": NOW - dt.timedelta(days=30), "valid_to": None,
            "issued_at": NOW - dt.timedelta(days=30), "provenance": {"rests_on_simulation": False},
            "admission": {"evidence_class": "real_data", "admitted_at": NOW - dt.timedelta(days=30)}}
    return {**base, **over}


def verdict(rec, successors=(), production=True):
    return D.evaluate(rec, list(successors), production=production, now=NOW)


# ----------------------------- UNIT: the lifecycle, both taps -----------------------------

@pytest.mark.parametrize("production", [True, False])
def test_unit_a_real_data_admitted_active_permanent_current_identity_is_eligible_on_both_taps(production):
    v = verdict(record(), production=production)
    assert v["contract"] == "pe-twin-discovery-eligibility/1"
    assert v["eligible"] is True and v["reasons"] == [] and v["development_data"] is False
    assert v["environment"] == ("production" if production else "development")
    assert (v["permanent"], v["valid_now"], v["current_identities"], v["admission_present"]) == (True, True, 1, True)
    assert v["origin_class"] == "external_reference" and v["evidence_class"] == "real_data"
    assert set(v["origin_allowlist"]) == ({"satellite_derived", "field_observation", "external_reference"} if production
                                          else {"satellite_derived", "field_observation", "external_reference", "simulated"})


@pytest.mark.parametrize("over, reason", [
    ({"status": "retired"}, "inactive"),
    ({"status": "demolished", "valid_to": NOW - dt.timedelta(days=1)}, "expired"),
    ({"valid_to": NOW - dt.timedelta(seconds=1)}, "expired"),
    ({"valid_to": NOW}, "expired"),                                     # the end instant itself is already outside
    ({"valid_to": "not-a-date"}, "expired"),                            # an unreadable end is not "open-ended"
    ({"valid_from": NOW + dt.timedelta(days=1)}, "not-yet-valid"),
    ({"valid_from": "soon"}, "validity-unknown"),                       # a set but unreadable start is not current
    ({"valid_from": dt.date(2027, 1, 1)}, "not-yet-valid"),
    ({"valid_to": dt.date(2026, 12, 17)}, "expired"),                   # registry dates: ended on its end date
    ({"issued_at": None}, "not-permanent"),                             # no ledger issue: provisional
    ({"admission": None}, "not-admitted"),
    ({"kind": "building_part"}, "not-building"),
    ({"wsp_id": "m4cand:9a014dfc261d:c97031fbfb0c2bced71c"}, "not-canonical-building-identity"),   # a candidate id
    ({"wsp_id": "wsp:dwelling:01J0C11TEST0000000000000A1"}, "not-canonical-building-identity"),
    ({"origin_class": "derived"}, "origin-not-allowlisted"),
    ({"origin_class": "unavailable"}, "origin-not-allowlisted"),
    ({"origin_class": None}, "origin-not-allowlisted"),
    ({"origin_class": "something_new"}, "origin-not-allowlisted"),
])
@pytest.mark.parametrize("production", [True, False])
def test_unit_every_missing_or_failed_condition_withholds_on_both_taps(over, reason, production):
    v = verdict(record(**over), production=production)
    assert v["eligible"] is False and reason in v["reasons"], v


def test_unit_registry_dates_an_open_start_is_current_and_an_end_date_in_the_future_is_not_expired():
    v = verdict(record(valid_from=None))
    assert v["eligible"] is True and v["valid_now"] is True
    v = verdict(record(valid_from=dt.date(2020, 1, 1), valid_to=dt.date(2026, 12, 18)))
    assert v["eligible"] is True and v["valid_now"] is True


def test_unit_zero_one_or_several_current_identities():
    active = {"wsp_id": OTHER, "status": "active", "via": "replaced_by", "depth": 1}
    ended = {"wsp_id": OTHER, "status": "retired", "via": "replaced_by", "depth": 1}
    # exactly one — itself
    assert verdict(record(), [ended])["current_identities"] == 1 and verdict(record(), [ended])["eligible"] is True
    # zero: an ended identity with no active successor
    v = verdict(record(status="retired"), [ended])
    assert v["current_identities"] == 0 and "no-current-identity" in v["reasons"] and v["eligible"] is False
    # one, but ANOTHER identity: superseded — appearing in a current-identity answer is not enough
    v = verdict(record(status="replaced"), [active])
    assert v["current_identities"] == 1 and {"superseded", "inactive"} <= set(v["reasons"]) and v["eligible"] is False
    # several: it stands AND leads to an active successor — ambiguous, withheld
    v = verdict(record(), [active])
    assert v["current_identities"] == 2 and v["reasons"] == ["ambiguous-current-identity"] and v["eligible"] is False


def test_unit_development_identities_per_tap():
    dev = record(origin_class="simulated", admission={"evidence_class": "artificial_test_fixture"})
    d = verdict(dev, production=False)
    assert d["eligible"] is True and d["development_data"] is True and d["environment"] == "development"
    p = verdict(dev, production=True)
    assert p["eligible"] is False and p["development_data"] is True
    assert {"development-identity-refused", "evidence-not-real-data"} <= set(p["reasons"])
    # a non-simulated origin admitted from a non-real run: development data — eligible only in development
    sample = record(admission={"evidence_class": "real_data_sample"})
    assert verdict(sample, production=True)["reasons"] == ["evidence-not-real-data"]
    assert verdict(sample, production=False)["eligible"] is True and verdict(sample, production=False)["development_data"] is True
    # geometry resting on simulation: the same
    sim_geom = record(provenance={"rests_on_simulation": True})
    assert verdict(sim_geom, production=True)["reasons"] == ["rests-on-simulation"]
    assert verdict(sim_geom, production=False)["development_data"] is True
    # a development identity still obeys the lifecycle in development
    assert verdict({**dev, "status": "retired"}, production=False)["eligible"] is False
    assert verdict({**dev, "admission": None}, production=False)["eligible"] is False


# ----------------------------- API: the disposable TEST registry (development-class identities) -----------------------------

def _prod_client(api):
    env = {"TWIN_ENV": "production", "TWIN_JWT_PUBLIC_KEY_PATH": str(api.keys["public_path"]), "TWIN_JWT_SCOPE": SCOPE,
           "TWIN_WEESPAS_URL": "https://weespas.invalid", "TWIN_WEESPAS_INTROSPECTION_SECRET": "x" * 40}
    read, review = api.ops.db.api(), reviewer_engine(api.ops.db)
    return TestClient(create_app(env, read_engine=read, review_engine=review, authority=api.authority)), (read, review)


def test_api_development_tap_admits_a_development_identity_flagged_and_production_refuses_the_same_record(api):
    s = setup_scenarios(api.ops)
    far = s["assets"]["FAR"].wsp_id
    for headers in (None, api.user()):                       # the verdict is the same for every reader
        body = api.get(f"/v1/assets/{far}", headers=headers).json()
        e = body["discovery_eligibility"]
        assert e["contract"] == "pe-twin-discovery-eligibility/1" and e["environment"] == "development"
        assert e["eligible"] is True and e["reasons"] == []
        assert e["development_data"] is True and e["origin_class"] == "simulated" == body["origin_class"]
        assert e["evidence_class"] == "artificial_test_fixture" and "simulated" in e["origin_allowlist"]
        assert (e["permanent"], e["valid_now"], e["current_identities"], e["admission_present"]) == (True, True, 1, True)
    user = api.get(f"/v1/assets/{far}", headers=api.user()).json()
    assert "admission" not in user                           # the evidence itself stays reviewers-only
    client, engines = _prod_client(api)
    try:
        with client:
            r = client.get(f"/v1/assets/{far}", headers=api.user())
            assert r.status_code == 200, r.text
            p = r.json()["discovery_eligibility"]
            assert p["environment"] == "production" and p["eligible"] is False and p["development_data"] is True
            assert {"development-identity-refused", "evidence-not-real-data"} <= set(p["reasons"])
            assert "simulated" not in p["origin_allowlist"]
    finally:
        for e_ in engines:
            e_.dispose()


def test_api_a_retired_identity_and_one_without_admission_are_withheld_and_a_candidate_id_is_refused(api):
    s = setup_scenarios(api.ops)
    far, same = s["assets"]["FAR"].wsp_id, s["assets"]["SAME"].wsp_id
    w = api.ops.worker()
    try:
        L.demolish(w, far, actor="c11-test", reason="TEST FIXTURE: withdrawn", effective_date=dt.date.today())
        prov = simulated_provenance(api.ops.db)
        part = H.register_unit(w, kind="building_part", provenance_uid=prov, basis="synthetic", actor_subject="c11-test",
                               idempotency_key="c11-elig-part-01", parent_wsp_id=same, attributes={"levels": 1})
    finally:
        w.dispose()
    e = api.get(f"/v1/assets/{far}").json()["discovery_eligibility"]
    assert e["eligible"] is False and "inactive" in e["reasons"] and "no-current-identity" in e["reasons"]
    assert e["current_identities"] == 0
    e = api.get(f"/v1/assets/{part['wsp_id']}").json()["discovery_eligibility"]
    assert e["eligible"] is False and {"not-building", "not-admitted", "not-canonical-building-identity"} <= set(e["reasons"])
    # a run-scoped candidate id presented as a permanent identity never resolves
    cand = api.ops.candidate("SAME")
    r = api.get(f"/v1/assets/{cand}")
    assert r.status_code == 422 and "discovery_eligibility" not in r.text
    assert api.get("/v1/assets/wsp:building:01J0C11TEST0000000000000ZZ").status_code in (404, 422)
