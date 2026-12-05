"""M7 at the twin publication boundary (PE.twin.publish_insar): the epoch gate, the provisional 90-day
freshness limit, and building summaries keyed by the permanent identity the twin's OWN registry resolves.

The generations are CONTRACT FIXTURES built by the InSAR system's own helpers (tests/insar_fixture_builder.py):
real manifest entries over fake hashed inputs, synthetic values. They show that the boundary behaves as
specified. They are not observations, and nothing here is real-data verification.
"""
from __future__ import annotations

import hashlib
import json
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import text

from PE.twin import publish_insar as PUB
from PE.twin.identity import references as XR

from .api_support import Api, api, keys, mint  # noqa: F401
from .conftest import writable_copy
from .identity_support import importer_env, package_alias  # noqa: F401
from .operations_support import MS_SCENARIO, SCENARIO, ops, point, simulated_provenance, ws1_runs, ws1_template  # noqa: F401

NOW = date(2026, 12, 4)                     # the fixtures' "today": gaps stack ends 2026-12-01, measured 2026-05-01


def _pub(db, data_dir, **kw):
    eng = db.worker()
    try:
        return PUB.publish(eng, Path(data_dir), now=NOW, **kw)
    finally:
        eng.dispose()


def _q(db, sql, **kw):
    with db.superuser().connect() as c:
        return c.execute(text(sql), kw).all()


# ---- the ≥ 24-epoch gate ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("forge,msg", [
    (lambda q: q["stacks"][0].update(n_epochs=12), "measured velocity from 12 epochs .* at least 24 are required"),
    (lambda q: (q.pop("stacks"), q.update(n_epochs=23)), "measured velocity from 23 epochs"),
    (lambda q: (q.pop("stacks"), q.pop("n_epochs")), "records no epoch count"),
])
def test_a_measured_generation_below_the_epoch_floor_is_refused_and_nothing_is_written(twin, insar_fixtures, tmp_path, forge, msg):
    d = writable_copy(insar_fixtures["measured_dir"], tmp_path / "short")
    gen = d / "generations" / insar_fixtures["generation_m"]
    m = json.loads((gen / "manifest.json").read_text())
    for layer in ("velocity", "displacement_time_series", "coherence"):
        forge(m["aois"]["huruma"]["layers"][layer]["quality"])
    raw = json.dumps(m).encode()
    (gen / "manifest.json").write_bytes(raw)
    ptr = json.loads((d / "active.json").read_text())
    ptr["manifest_sha256"] = hashlib.sha256(raw).hexdigest()                    # a CONSISTENT forgery
    (d / "active.json").write_text(json.dumps(ptr))
    with pytest.raises(PUB.Refused, match=msg):
        _pub(twin, d, aois=["huruma"], expect_origin="satellite_derived")
    assert _q(twin, "SELECT count(*) FROM dataset_generation")[0][0] == 0
    assert _q(twin, "SELECT count(*) FROM observation")[0][0] == 0
    assert [r[0] for r in _q(twin, "SELECT action FROM publication_event")] == ["refused"]


def test_the_epoch_count_of_every_stack_is_published_with_the_provenance(twin, insar_fixtures):
    _pub(twin, insar_fixtures["measured_dir"], aois=["huruma"], expect_origin="satellite_derived")
    q = _q(twin, "SELECT quality FROM provenance WHERE layer = 'velocity'")[0][0]
    assert q["n_epochs"] == 24 and q["min_epochs"] == 24 and q["external_validation"] == "NOT VALIDATED"
    assert [(s["stack"], s["n_epochs"], s["meets_min_epochs"], s["gap_check"]) for s in q["stacks"]] == [
        ("huruma_ASCENDING_57", 24, True, "within_limit")]
    sat = _q(twin, "SELECT quality FROM satellite_product")[0][0]
    assert sat["stacks"][0]["n_epochs"] == 24


# ---- freshness: the provisional 90-day limit ----------------------------------------------------------------------

def test_a_stale_stack_is_registered_with_its_age_but_not_activated(twin, insar_fixtures):
    out = _pub(twin, insar_fixtures["measured_dir"], aois=["huruma"], expect_origin="satellite_derived")
    f = out["aois"][0]["freshness"]
    assert out["stale_aois"] == ["huruma"] and out["activated"] is False
    assert (f["state"], f["last_acquisition"], f["age_days"], f["limit_days"], f["limit_status"]) == (
        "stale", "2026-05-01", 217, 90, "provisional")
    assert _q(twin, "SELECT count(*) FROM active_publication")[0][0] == 0


def test_activating_a_stale_stack_is_refused_and_recorded(twin, insar_fixtures):
    with pytest.raises(PUB.Refused, match=r"huruma: the newest acquisition \(2026-05-01\) is 217 days old .* 90-day freshness limit"):
        _pub(twin, insar_fixtures["measured_dir"], aois=["huruma"], expect_origin="satellite_derived", activate_it=True)
    assert _q(twin, "SELECT count(*) FROM dataset_generation")[0][0] == 0        # refused before anything was written
    assert _q(twin, "SELECT count(*) FROM active_publication")[0][0] == 0
    ev = _q(twin, "SELECT action, reason FROM publication_event")
    assert len(ev) == 1 and ev[0][0] == "refused" and "--allow-stale" in ev[0][1]


def test_an_explicit_override_activates_a_stale_stack_and_says_so_in_the_event(twin, insar_fixtures):
    out = _pub(twin, insar_fixtures["measured_dir"], aois=["huruma"], expect_origin="satellite_derived",
               activate_it=True, allow_stale=True)
    assert out["activated"] is True and out["stale_aois"] == ["huruma"]
    ev = _q(twin, "SELECT reason FROM publication_event WHERE action = 'activated'")
    assert len(ev) == 1 and "--allow-stale (stale: huruma)" in ev[0][0]
    assert _q(twin, "SELECT scope FROM active_publication") == [("aoi:huruma",)]


def test_a_fresh_stack_and_simulated_data_activate_without_an_override(twin, insar_fixtures):
    out = _pub(twin, insar_fixtures["gaps_dir"], aois=["huruma"], expect_origin="satellite_derived", activate_it=True)
    assert out["stale_aois"] == [] and out["aois"][0]["freshness"]["state"] == "fresh"
    assert out["aois"][0]["freshness"]["age_days"] == 3
    sim = _pub(twin, insar_fixtures["synthetic_dir"], expect_origin="simulated", activate_it=True)
    assert sim["stale_aois"] == [] and {a["freshness"]["state"] for a in sim["aois"]} == {"not_applicable"}
    assert all("allow-stale" not in r[0] for r in _q(twin, "SELECT reason FROM publication_event WHERE action = 'activated'"))


def test_the_same_stack_goes_stale_with_time(twin, insar_fixtures):
    eng = twin.worker()
    try:
        with pytest.raises(PUB.Refused, match="freshness limit"):
            PUB.publish(eng, Path(insar_fixtures["gaps_dir"]), aois=["huruma"], expect_origin="satellite_derived",
                        activate_it=True, now=date(2027, 3, 2))                  # 91 days after 2026-12-01
        ok = PUB.publish(eng, Path(insar_fixtures["gaps_dir"]), aois=["huruma"], expect_origin="satellite_derived",
                         activate_it=True, now=date(2027, 3, 1))                 # exactly 90 days: within the limit
        assert ok["stale_aois"] == []
    finally:
        eng.dispose()


# ---- building summaries keyed by wsp_id ------------------------------------------------------------------------------

def _link(ops, **kw) -> dict:
    eng = ops.worker()
    try:
        return XR.link(eng, actor="test", reason="synthetic reference", **kw)
    finally:
        eng.dispose()


def _summaries(ops, data_dir, generation, code="huruma") -> dict:
    eng = ops.worker()
    try:
        with eng.connect() as conn:
            return PUB.building_summaries(conn, PUB.Generation(Path(data_dir), generation), code)
    finally:
        eng.dispose()


def test_summaries_resolve_wsp_id_through_the_registry_and_report_the_rest_unresolved(ops, insar_fixtures):
    gen, dead = insar_fixtures["generation_g"], insar_fixtures["unmeasured_building_ids"]
    b, other = ops.admit(ops.candidate("FAR")), ops.admit(ops.candidate("DUP"))
    _pub(ops, insar_fixtures["gaps_dir"], aois=["huruma"], expect_origin="satellite_derived")
    n = insar_fixtures["counts"][gen]["huruma"]["buildings"]
    before = _summaries(ops, insar_fixtures["gaps_dir"], gen)
    assert before["counts"]["buildings"] == n == len(before["summaries"])        # every building is listed
    assert before["counts"]["identity_resolved"] == 0 and before["counts"]["identity_unresolved"] == n
    assert all(r["wsp_id"] is None and r["identity_state"] == "unresolved" for r in before["summaries"])
    ids = [r["native"]["building_id"] for r in before["summaries"]]
    measured_id = next(i for i in ids if i not in dead)
    # the registry links two native references of THIS generation, and one of ANOTHER generation
    assert _link(ops, source_id="insar.building_id", external_id=f"insar:huruma:building:{measured_id}",
                 source_version=gen, wsp_id=b.wsp_id)["status"] == "linked"
    assert _link(ops, source_id="insar.building_id", external_id=f"insar:huruma:building:{dead[0]}",
                 source_version=gen, wsp_id=other.wsp_id)["status"] == "linked"
    stale_ref = next(i for i in ids if i not in dead and i != measured_id)
    assert _link(ops, source_id="insar.building_id", external_id=f"insar:huruma:building:{stale_ref}",
                 source_version="gen-of-another-day", wsp_id=b.wsp_id)["status"] == "linked"
    doc = _summaries(ops, insar_fixtures["gaps_dir"], gen)
    rows = {r["native"]["building_id"]: r for r in doc["summaries"]}
    assert doc["counts"]["identity_resolved"] == 2 and doc["counts"]["identity_unresolved"] == n - 2
    assert rows[measured_id]["wsp_id"] == b.wsp_id and rows[measured_id]["identity_state"] == "resolved"
    assert rows[measured_id]["reference_review_state"] == "unreviewed"
    assert rows[dead[0]]["wsp_id"] == other.wsp_id
    assert rows[stale_ref]["wsp_id"] is None and rows[stale_ref]["identity_state"] == "unresolved"   # another generation's reference
    # native ids and source footprint ids are kept beside the identity, never replaced by it
    assert rows[measured_id]["native"] == {"external_id": f"insar:huruma:building:{measured_id}", "building_id": measured_id,
                                           "aoi_code": "huruma", "footprint_source": "open_buildings",
                                           "source_footprint_id": {"open_buildings_id": rows[measured_id]["native"]["source_footprint_id"]["open_buildings_id"],
                                                                   "osm_id": None}}
    assert rows[measured_id]["native"]["source_footprint_id"]["open_buildings_id"].startswith("ob-huruma-")
    assert all(str(r["native"]["building_id"]) not in str(r["wsp_id"] or "") or r["wsp_id"] is None for r in doc["summaries"])
    assert doc["generation"] == gen and doc["manifest_sha256"] == hashlib.sha256(
        (Path(insar_fixtures["gaps_dir"]) / "generations" / gen / "manifest.json").read_bytes()).hexdigest()
    assert doc["external_validation"] == "NOT VALIDATED" and "asset_xref" in doc["identity_mechanism"]
    # nothing was written by reading: no asset, no observation changed
    assert ops.scalar("SELECT count(*) FROM observation WHERE asset_uid IS NOT NULL") == 0
    # an identity that ENDED is not the building's current identity: D-1 withdrawal of an incorrect footprint retires
    # it and leaves the reference open as the record — the summary says "ended", never "resolved" (2026-12-05)
    from PE.twin.identity import lifecycle as L
    eng = ops.worker()
    try:
        L.withdraw_incorrect_footprint(eng, other.wsp_id, actor="test", reason="the outline is a shadow (synthetic)",
                                       kind="not_a_building")
    finally:
        eng.dispose()
    doc = _summaries(ops, insar_fixtures["gaps_dir"], gen)
    rows = {r["native"]["building_id"]: r for r in doc["summaries"]}
    assert (rows[dead[0]]["wsp_id"], rows[dead[0]]["identity_state"]) == (None, "ended")
    assert rows[dead[0]]["ended_identity"] == {"wsp_id": other.wsp_id, "status": "retired"}
    assert rows[measured_id]["wsp_id"] == b.wsp_id and rows[measured_id]["identity_state"] == "resolved"
    assert (doc["counts"]["identity_resolved"], doc["counts"]["identity_ended"], doc["counts"]["identity_unresolved"]) == (1, 1, n - 2)


def test_a_building_without_a_measured_pixel_is_unobserved_in_the_summaries_never_stable(ops, insar_fixtures):
    gen, dead = insar_fixtures["generation_g"], insar_fixtures["unmeasured_building_ids"]
    out = _pub(ops, insar_fixtures["gaps_dir"], aois=["huruma"], expect_origin="satellite_derived")
    n = insar_fixtures["counts"][gen]["huruma"]["buildings"]
    assert out["aois"][0]["buildings_with_velocity"] == n - len(dead)            # no observation was written for them
    doc = _summaries(ops, insar_fixtures["gaps_dir"], gen)
    rows = {r["native"]["building_id"]: r for r in doc["summaries"]}
    assert doc["counts"]["unobserved"] == len(dead) == 3 and doc["counts"]["measured"] == n - 3 and doc["counts"]["simulated"] == 0
    for bid in dead:
        m = rows[bid]["measurement"]
        assert m == {"state": "unobserved", "coverage_state": "unavailable", "deformation_origin": "unavailable",
                     "velocity_mm_yr": None, "velocity_sigma_mm_yr": None, "coherence_mean": None, "trend_r2": None,
                     "closure_rms_rad": None}
        assert rows[bid]["horizontal_drift"] == "unavailable"
    seen = next(r for r in doc["summaries"] if r["native"]["building_id"] not in dead)
    assert seen["measurement"]["state"] == "measured" and seen["measurement"]["coverage_state"] == "processed_awaiting_qc"
    assert seen["measurement"]["velocity_sigma_mm_yr"] > 0 and seen["measurement"]["velocity_mm_yr"] is not None
    assert seen["horizontal_drift"] == "unavailable"                               # single look: no horizontal drift
    assert "stable" not in json.dumps([rows[b] for b in dead]).lower()


def test_simulated_summaries_are_labelled_simulated_and_stale_ones_outdated(ops, insar_fixtures):
    _pub(ops, insar_fixtures["synthetic_dir"], aois=["huruma"], expect_origin="simulated")
    sim = _summaries(ops, insar_fixtures["synthetic_dir"], insar_fixtures["generation_b"])
    assert sim["deformation_origin"] == "simulated" and sim["counts"]["measured"] == 0
    assert {r["measurement"]["coverage_state"] for r in sim["summaries"]} <= {"not_acquired", "unavailable"}
    assert {r["measurement"]["state"] for r in sim["summaries"]} <= {"simulated", "unobserved"}
    _pub(ops, insar_fixtures["measured_dir"], aois=["huruma"], expect_origin="satellite_derived")
    old = _summaries(ops, insar_fixtures["measured_dir"], insar_fixtures["generation_m"])
    assert old["freshness"]["state"] == "stale"
    assert {r["measurement"]["coverage_state"] for r in old["summaries"]} == {"outdated"}


def test_summaries_of_an_unknown_aoi_are_refused(ops, insar_fixtures):
    with pytest.raises(PUB.Refused, match="has no AOI"):
        _summaries(ops, insar_fixtures["synthetic_dir"], insar_fixtures["generation_b"], code="atlantis")
