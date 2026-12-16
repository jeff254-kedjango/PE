"""M11 — the quality / label contract and its gates (twin/urban/contract.py): σ ≤ 1.5 m height gate, RMSE ≤ 1 m
positional gate (both provisional), DSM ≠ DTM, no LoD2 claim, privacy only with genuine field / BIM evidence, and the
envelope every output carries. Pure functions; synthetic inputs only."""
from __future__ import annotations

import datetime as dt

import pytest

from PE.twin.urban import analysis as A
from PE.twin.urban import contract as C


def test_quality_order_and_worst():
    assert C.QUALITIES == ("verified", "indicative", "not_verified", "data_blocked", "unavailable")
    assert C.worst(C.VERIFIED, C.INDICATIVE) == C.INDICATIVE
    assert C.worst(C.INDICATIVE, C.NOT_VERIFIED, C.VERIFIED) == C.NOT_VERIFIED
    assert C.worst(C.DATA_BLOCKED, C.UNAVAILABLE) == C.UNAVAILABLE
    assert C.worst() == C.UNAVAILABLE


def test_envelope_always_geometric_never_legal_and_names_downgrades():
    e = C.envelope(C.INDICATIVE, ["because"], inputs=[{"x": 1}])
    assert e["measurement_kind"] == "geometric" and e["legal_status"] == "not a statutory/legal determination"
    assert "legal determination" in e["legal_note"] and e["quality_reasons"] == ["because"] and not e["value_withheld"]
    assert C.envelope(C.DATA_BLOCKED, ["x"])["value_withheld"] and C.envelope(C.UNAVAILABLE, ["x"])["value_withheld"]
    with pytest.raises(ValueError, match="reason"):
        C.envelope(C.INDICATIVE, [])
    assert C.envelope(C.VERIFIED, [])["quality_reasons"] == []


@pytest.mark.parametrize("height,quality,usable,needle", [
    (None, C.DATA_BLOCKED, False, "no height assertion"),
    ({"value_m": 3.0, "height_kind": "nominal"}, C.DATA_BLOCKED, False, "nominal"),
    ({"value_m": -2.0, "sigma_m": 0.1}, C.DATA_BLOCKED, False, "not a usable"),
    ({"value_m": float("nan"), "sigma_m": 0.1}, C.DATA_BLOCKED, False, "not a usable"),
    ({"value_m": 12.0}, C.INDICATIVE, True, "σ not stated"),
    ({"value_m": 12.0, "sigma_m": 1.51}, C.INDICATIVE, True, "exceeds the σ ≤ 1.5 m"),
    ({"value_m": 12.0, "sigma_m": 1.5}, C.VERIFIED, True, None),
    ({"value_m": 12.0, "sigma_m": 0.2, "height_kind": "source_reported"}, C.INDICATIVE, True, "source-reported"),
    ({"value_m": 12.0, "sigma_m": 0.2, "conflicting": True}, C.INDICATIVE, True, "conflicting"),
])
def test_height_sigma_gate(height, quality, usable, needle):
    q, reasons, ok = C.height_gate(height)
    assert (q, ok) == (quality, usable)
    if needle:
        assert any(needle in r for r in reasons), reasons
    else:
        assert reasons == []


def test_terrain_gate_dsm_is_not_a_dtm():
    assert C.terrain_gate(C.TERRAIN_DTM) == (C.VERIFIED, [])
    q, reasons = C.terrain_gate(C.TERRAIN_DSM_ONLY)
    assert q == C.INDICATIVE and "NOT a DTM" in reasons[0] and "not used as bare earth" in reasons[0]
    assert C.terrain_gate(C.TERRAIN_NONE)[0] == C.INDICATIVE
    assert C.TERRAIN_AVAILABLE == C.TERRAIN_DSM_ONLY            # what this twin holds: GLO-30, a DSM


def test_positional_gate():
    assert C.positional_gate(0.8, "reference sample n=120, 2026") == (C.VERIFIED, [], 0.1)
    q, r, res = C.positional_gate(0.8, None)
    assert q == C.INDICATIVE and res == 1.0 and "not assessed" in r[0]          # a number without a basis is not accepted
    q, r, res = C.positional_gate(3.2, "ref")
    assert q == C.INDICATIVE and res == 4.0 and "exceeds" in r[0]
    assert C.positional_gate(None, None)[0] == C.INDICATIVE
    assert C.report_distance(3.26, 0.1) == 3.3 and C.report_distance(3.26, 1.0) == 3.0 and C.report_distance(5.0, 4.0) == 4.0


def test_identity_gate():
    assert C.identity_gate({"admitted": True}) == (C.VERIFIED, [])
    assert C.identity_gate({"admitted": False}) == (C.NOT_VERIFIED, [C.NOT_ADMITTED_REASON])
    assert C.identity_gate({"admitted": True, "synthetic": True}) == (C.NOT_VERIFIED, [C.SYNTHETIC_REASON])


def test_privacy_gate_never_infers():
    st, q, reasons = C.privacy_gate({})
    assert (st, q) == ("data_blocked", C.DATA_BLOCKED) and "never inferred" in reasons[0]
    assert C.privacy_gate({"window_openings": True})[1] == C.DATA_BLOCKED       # floors missing
    st, q, reasons = C.privacy_gate({"window_openings": True, "floor_levels": True})
    assert (st, q) == ("evidence_present", C.NOT_VERIFIED) and "no overlooking analysis is implemented" in reasons[0]


def test_lod_statement_never_claims_lod2():
    assert "no LoD2 claim" in C.lod_statement(None)["lod_note"]
    s = C.lod_statement({"value_m": 9, "roof_geometry": "gabled (field note)"})
    assert s["lod"].startswith("LoD1") and "no LoD2 claim" in s["lod_note"]


def test_the_shadow_of_an_admitted_building_without_dtm_is_at_best_indicative():
    geom = {"type": "Polygon", "coordinates": [[[36.8, -1.3], [36.8001, -1.3], [36.8001, -1.2999], [36.8, -1.2999], [36.8, -1.3]]]}
    b = {"id": "b", "geometry": geom, "identity": {"admitted": True}, "height": {"value_m": 9.0, "sigma_m": 0.4},
         "positional": {}}
    out = A.shadows([b], dt.datetime(2026, 12, 16, 9, tzinfo=dt.timezone.utc))      # default terrain: what the twin has
    f = out["features"][0]
    assert f["quality"] == C.INDICATIVE and any("NOT a DTM" in r for r in f["quality_reasons"])
    assert out["terrain"] == C.TERRAIN_NOTES[C.TERRAIN_DSM_ONLY]
    assert out["sun"] is not None and f["shadow_length_m"] > 0


def test_gate_thresholds_are_the_documented_provisional_values():
    assert C.HEIGHT_SIGMA_MAX_M == 1.5 and C.POSITIONAL_RMSE_MAX_M == 1.0
    assert "provisional" in C.GATE_STATUS and "not an Owner-approved" in C.GATE_STATUS
