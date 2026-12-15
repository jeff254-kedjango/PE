"""The M10 infrastructure contract (twin/infrastructure_contract.py), the bundle check of the ingestion and the
positional-accuracy harness — no database. Every record here is SYNTHETIC (infrastructure_support): a result is a
test of the software, never a statement about real infrastructure."""
from __future__ import annotations

import copy
import re

import pytest

from PE.twin import infrastructure_contract as C
from PE.twin import infrastructure_quality as QUALITY
from PE.twin import ingest_infrastructure as I

from .conftest import REPO
from .infrastructure_support import changed, sign, synthetic_bundle


@pytest.fixture(scope="module")
def bundle():
    return synthetic_bundle(per_cell=3)


def _refused(doc, fragment: str):
    with pytest.raises(I.Refused) as exc:
        I.check_bundle(doc)
    assert fragment in str(exc.value), str(exc.value)


def _rec(doc, family="road", i=0):
    return next(r for r in doc["records"] if r["family"] == family and r["source_record_id"].endswith(f"{i:05d}"))


def test_the_synthetic_bundle_meets_the_contract_and_is_labelled_synthetic(bundle):
    assert I.check_bundle(copy.deepcopy(bundle)) and bundle["dataset"]["synthetic"] is True
    assert bundle["dataset"]["source_id"] == "m10.synthetic_fixture" and "SYNTHETIC" in bundle["dataset"]["labels"]
    assert {r["family"] for r in bundle["records"]} == set(C.FAMILIES) and len(bundle["records"]) == 3 * 5 * 3
    assert all(r["source_record_id"].startswith("SYN-") for r in bundle["records"])


def test_the_classification_is_the_scheme_of_06_and_nothing_else():
    """06 §2 is the source: the two classes an asset record can carry are quoted from it, with their default access."""
    doc = (REPO / "docs/insar-city-digital-twin/06-security-privacy-governance.md").read_text(encoding="utf-8")
    assert "| C0 Public geographic |" in doc and "| C4 Sensitive infrastructure |" in doc
    assert re.search(r"\| C4 Sensitive infrastructure \|[^\n]*\| Institutional / authorised operator \|", doc)
    assert "C4 geometries published publicly only generalised (e.g. ≥ 500 m) or not at all" in doc
    assert set(C.SENSITIVITY) == {"C0", "C4"} and set(C.REFUSED_CLASSES) == {"C1", "C2", "C3", "C5"}
    assert C.SENSITIVITY["C0"] == {"name": "Public geographic", "default_access": "Public", "public": True}
    assert C.SENSITIVITY["C4"] == {"name": "Sensitive infrastructure", "default_access": "Institutional / authorised operator",
                                   "public": False}
    assert C.GENERALISATION_CELL_M >= 500
    assert C.FAMILIES["utility"]["must_be"] == "C4"                        # 04 §2 row 13: restricted sensitivity class
    assert [f["kind"] for f in C.FAMILIES.values()] == ["road_segment", "bridge", "dam_reservoir", "utility_asset", "facility"]
    # anything that is not C0 — an unknown class, no class — discloses nothing to a public reader
    for cls in ("C4", "C1", "C9", "", None, "public"):
        assert set(C.disclosure(cls).values()) == {"withheld", "withheld_or_generalised_cell", "refused"}, cls
    assert C.disclosure("C0")["geometry"] == "exact"


@pytest.mark.parametrize("change, fragment", [
    (lambda r: r.pop("sensitivity_class"), "sensitivity_class is mandatory"),
    (lambda r: r.update(sensitivity_class=None), "sensitivity_class is mandatory"),
    (lambda r: r.update(sensitivity_class=""), "sensitivity_class is mandatory"),
    (lambda r: r.update(sensitivity_class="public"), "not a class of 06 §2"),
    (lambda r: r.update(sensitivity_class="c0"), "not a class of 06 §2"),
    (lambda r: r.update(sensitivity_class="C2"), "sensitivity class C2 is refused"),
    (lambda r: r.update(sensitivity_class="C5"), "sensitivity class C5 is refused"),
    (lambda r: r.update(sensitivity_basis=" "), "sensitivity_basis"),
    (lambda r: r.pop("source_record_id"), "no source lineage"),
    (lambda r: r.update(source_record_id="has space"), "no source lineage"),
    (lambda r: r.update(family="pipeline"), "family 'pipeline' is not one of"),
    (lambda r: r.update(asset_type="motorway"), "is not a road type"),
    (lambda r: r.update(county_iso="KE-47"), "not a county of this twin"),
    (lambda r: r.pop("geometry"), "geometry is mandatory"),
    (lambda r: r.update(geometry={"type": "Point", "coordinates": [36.8, -1.3]}), "a road is one of"),
    (lambda r: r.update(geometry={"type": "LineString", "coordinates": [[36.8, -1.3]]}), "at least two positions"),
    (lambda r: r.update(geometry={"type": "LineString", "coordinates": [[36.8, -1.3], [float("nan"), 0]]}), "finite numbers"),
    (lambda r: r.update(geometry={"type": "LineString", "coordinates": [[-1.3, 136.8], [-1.31, 136.81]]}), "outside EPSG:4326"),
    (lambda r: r["geometry"].update(crs={"type": "name", "properties": {"name": "EPSG:21037"}}), "without a CRS or foreign members"),
    (lambda r: r.update(owner_operator=None), "null AND named in missing_metadata"),
    (lambda r: r.update(owner_operator=""), "owner_operator is empty"),
    (lambda r: r.update(missing_metadata=["asset_class"]), "null AND named in missing_metadata"),
    (lambda r: r.update(source_date="30/06/2026"), "source_date is an ISO date"),
    (lambda r: r.update(synthetic=False), "the synthetic flag of a record is its dataset's"),
    (lambda r: r.update(verified=True), "only the fields of"),
])
def test_a_record_that_breaks_the_contract_refuses_the_whole_bundle(bundle, change, fragment):
    _refused(changed(bundle, lambda d: change(_rec(d))), fragment)


def test_a_utility_asset_is_sensitive_infrastructure_and_cannot_be_declared_public(bundle):
    _refused(changed(bundle, lambda d: _rec(d, "utility").update(sensitivity_class="C0")), "a utility asset is C4")


@pytest.mark.parametrize("change, fragment", [
    (lambda d: d.pop("licence_state"), "field 'licence_state' is missing"),
    (lambda d: d.pop("licence"), "field 'licence' is missing"),
    (lambda d: d.pop("source_date"), "field 'source_date' is missing"),
    (lambda d: d.pop("source_version"), "field 'source_version' is missing"),
    (lambda d: d.pop("crs"), "field 'crs' is missing"),
    (lambda d: d.update(crs="EPSG:3857"), "is not one of"),
    (lambda d: d.update(crs="WGS84"), "is not one of"),
    (lambda d: d.pop("synthetic"), "field 'synthetic' is missing"),
    (lambda d: d.update(labels=["TEST FIXTURE"]), "a synthetic dataset names a synthetic source"),
    (lambda d: d.update(source_id="roads.krb"), "a synthetic dataset names a synthetic source"),
    (lambda d: d.update(licence_state="verified_permits_ingestion"), "a synthetic dataset names a synthetic source"),
    (lambda d: d.pop("evidence_kind"), "field 'evidence_kind' is missing"),
    (lambda d: d.update(evidence_kind="osm"), "evidence_kind is one of"),
    (lambda d: d.update(source_id="m10.synthetic_candidate"), "simulates evidence kind 'observed_feature_candidate' only"),
    (lambda d: d.pop("generator"), "records its generator"),
    (lambda d: d.update(c4_public_disclosure="exact"), "c4_public_disclosure is one of"),
    (lambda d: d.update(c4_public_disclosure="generalised"), "needs c4_disclosure_decision_uid"),
    # a TEXT reference is not proof, and a bundle cannot declare itself approved
    (lambda d: d.update(c4_public_disclosure="generalised", c4_disclosure_decision_ref="OWNER-APPROVED-2026-12-15"),
     "an approval or authorisation is never a field of a bundle"),
    (lambda d: d.update(c4_public_disclosure="generalised", c4_disclosure_decision_uid="approved by the Owner"),
     "needs c4_disclosure_decision_uid"),
    (lambda d: d.update(owner_approval={"approved": True, "by": "Project Owner", "reference": "OD-M10-3"}),
     "an approval or authorisation is never a field of a bundle"),
    (lambda d: d.update(c4_disclosure_decision_uid="7d6c1f5e-0000-4000-8000-000000000001"),
     "only with c4_public_disclosure = 'generalised'"),
])
def test_a_dataset_header_without_source_licence_date_crs_or_synthetic_flag_is_refused(bundle, change, fragment):
    _refused(changed(bundle, lambda d: change(d["dataset"])), fragment)


@pytest.mark.parametrize("ref", sorted(C.CATALOGUE))
def test_no_real_catalogue_source_may_be_ingested(bundle, ref):
    """03 §G (and §E for dams): every source is NOT ACQUIRED with an unresolved licence or agreement. A bundle that
    presents the synthetic records as a real source — whatever it claims about its licence — is refused."""
    assert C.CATALOGUE[ref]["ingestion_permitted"] is False and C.CATALOGUE[ref]["acquisition"] == "NOT ACQUIRED"

    def as_real(d):
        d["dataset"].update(source_id="infra.claimed_real", catalogue_ref=ref, synthetic=False, labels=["official"],
                            licence_state="verified_permits_ingestion", licence="claimed", agreement_ref="claimed")
        d["dataset"].pop("generator")
    _refused(changed(bundle, as_real), f"{ref} (")
    assert C.ingestion_permitted({"synthetic": False, "catalogue_ref": ref})[0] is False
    assert C.ingestion_permitted({"synthetic": False, "catalogue_ref": "DS-INF-999"})[0] is False
    # a dataset that is not synthetic cannot borrow the synthetic source either
    _refused(changed(bundle, lambda d: d["dataset"].update(synthetic=False)), "cannot name the synthetic source")


def test_the_catalogue_matches_document_03_as_recorded():
    doc = (REPO / "docs/insar-city-digital-twin/03-data-source-catalogue.md").read_text(encoding="utf-8")
    for ref in C.CATALOGUE:
        row = next(line for line in doc.splitlines() if line.startswith(f"| {ref} |"))
        assert "NOT ACQUIRED" in row, ref
        assert C.CATALOGUE[ref]["status"].split(" (")[0] in row, ref
    assert {s for f in C.FAMILIES.values() for s in f["sources"]} == set(C.CATALOGUE)


def test_a_bundle_is_bound_to_its_hash_format_and_contract_version(bundle):
    edited = copy.deepcopy(bundle)
    _rec(edited)["sensitivity_class"] = "C4"                               # edited after signing
    _refused(edited, "does not match its declared SHA-256")
    _refused(changed(bundle, lambda d: d.update(format="pe-infrastructure-bundle/0")), "bundle format")
    _refused(changed(bundle, lambda d: d.update(contract_version="pe-infrastructure-contract/1")), "contract version")
    _refused(changed(bundle, lambda d: d.update(format="pe-infrastructure-bundle/1")), "bundle format")
    _refused(changed(bundle, lambda d: d.update(records=[])), "no records")
    _refused(changed(bundle, lambda d: d["records"].append(copy.deepcopy(d["records"][0]))), "appears more than once")
    _refused(sign({"format": C.BUNDLE_FORMAT, "contract_version": C.CONTRACT_VERSION, "dataset": None, "records": [{}]}),
             "dataset: is not an object")


def test_without_data_every_family_has_an_explicit_state_and_a_named_dependency():
    for fam in C.FAMILIES:
        for iso in C.COUNTIES:
            d = C.default_state(fam, iso)
            assert d["state"] in ("not_acquired", "unavailable") and d["acquisition_status"] == "NOT ACQUIRED"
            assert d["reason"] and d["external_dependency"] and d["catalogue_sources"]
    assert C.default_state("bridge", "KE-30")["state"] == "unavailable"       # no register, no route (DS-INF-004)
    assert C.default_state("road", "KE-30")["state"] == "not_acquired"        # a public route exists, never exercised
    with pytest.raises(KeyError):
        C.default_state("road", "KE-47")
    assert "not" in C.STATEMENT and "'no infrastructure'" in C.STATEMENT


# ---- positional accuracy: the harness fails closed --------------------------------------------------------------------
REAL = {"source": "survey (invented for this test)", "independent": True, "synthetic": False, "evidence_ref": "TEST-ONLY"}


@pytest.mark.parametrize("offsets, reference, reason", [
    ([1.0] * 60, None, "no independent reference sample exists"),
    ([1.0] * 60, {**REAL, "synthetic": True}, "synthetic"),
    ([1.0] * 60, {k: v for k, v in REAL.items() if k != "synthetic"}, "does not state that it is real"),
    ([1.0] * 60, {**REAL, "independent": False}, "not independent"),
    ([1.0] * 60, {**REAL, "source": ""}, "not named"),
    ([1.0] * 49, REAL, "at least 50 per class per county"),
    ([], REAL, "no usable offsets"),
    ([1.0] * 59 + [float("inf")], REAL, "no usable offsets"),
    ([1.0] * 59 + [-1.0], REAL, "no usable offsets"),
])
def test_positional_accuracy_is_not_verified_without_a_named_independent_real_reference_sample(offsets, reference, reason):
    out = QUALITY.positional_accuracy("road", offsets, reference)
    assert out["status"] == "NOT VERIFIED" and out["rmse_m"] is None and any(reason in r for r in out["reasons"]), out


def test_positional_accuracy_is_never_pass_and_has_no_target_for_families_the_specification_does_not_name():
    out = QUALITY.positional_accuracy("road", [3.0] * 30 + [4.0] * 30, REAL)        # arithmetic of the harness only
    assert out["status"] == "MEASURED" and out["rmse_m"] == pytest.approx(3.536, abs=1e-3) and out["within_provisional_target"]
    assert "not an acceptance" in out["reasons"][0] and "provisional" in out["target_status"]
    assert QUALITY.positional_accuracy("facility", [30.0] * 50, REAL)["within_provisional_target"] is False
    assert "PASS" not in {QUALITY.positional_accuracy(f, [1.0] * 60, REAL)["status"] for f in C.FAMILIES}
    for fam in ("bridge", "dam_reservoir", "utility"):
        out = QUALITY.positional_accuracy(fam, [1.0] * 60, REAL)
        assert out["status"] == "NOT VERIFIED" and any("no positional target" in r for r in out["reasons"])
        # the ≥ 50-per-class-per-county rule is the roads' and point facilities' only: none is invented for this family
        assert out["required_n"] is None and any("no reference-sample rule" in r for r in out["reasons"])
    assert QUALITY.positional_accuracy("road", [1.0] * 60, REAL)["required_n"] == 50
    assert QUALITY.positional_accuracy("facility", [1.0] * 60, REAL)["required_n"] == 50
    assert C.QUALITY_TARGETS["reference_sample_families"] == ("road", "facility")


# ---- dam-internal components: C4 by type, bound to ONE physical dam ----------------------------------------------------

def _dam_bundle(**component):
    dam = {"source_record_id": "SYN-DAM-1", "family": "dam_reservoir", "asset_type": "dam", "sensitivity_class": "C0",
           "sensitivity_basis": "synthetic fixture rule", "county_iso": "KE-31", "asset_class": "SYNTHETIC", "owner_operator": "SYNTHETIC",
           "source_date": "2026-06-30", "missing_metadata": [],
           "geometry": {"type": "Polygon", "coordinates": [[[36.1, -0.3], [36.102, -0.3], [36.102, -0.298], [36.1, -0.298], [36.1, -0.3]]]}}
    gate = {**dam, "source_record_id": "SYN-DAM-1-GATE", "asset_type": "dam_spillway_gate", "sensitivity_class": "C4",
            "component_of": {"source_record_id": "SYN-DAM-1"}, "geometry": {"type": "Point", "coordinates": [36.101, -0.299]}}
    gate.update(component)
    return synthetic_bundle(records=[dam, gate])


def test_a_dam_internal_component_is_c4_bound_to_one_physical_dam_and_never_c0():
    assert set(C.DAM_INTERNAL_TYPES) <= set(C.FAMILIES["dam_reservoir"]["types"])
    assert all(C.must_be("dam_reservoir", t) == "C4" for t in C.DAM_INTERNAL_TYPES)
    assert C.must_be("dam_reservoir", "dam") is None and C.must_be("utility", "other") == "C4"
    assert I.check_bundle(_dam_bundle())                                                    # positive: C4, linked, a point
    for change, fragment in (
            ({"sensitivity_class": "C0"}, "a dam-internal component (dam_spillway_gate) is C4"),
            ({"sensitivity_class": None}, "sensitivity_class is mandatory"),
            ({"component_of": None}, "names the ONE physical dam it belongs to"),
            ({"component_of": {"source_record_id": "SYN-DAM-1-GATE"}}, "is not its own dam"),
            ({"component_of": {"wsp_id": "wsp:dam_reservoir:X"}}, "component_of is {source_record_id}"),
            ({"asset_type": "dam_outlet_works", "sensitivity_class": "C0"}, "is C4"),
            ({"asset_type": "dam_instrumentation", "sensitivity_class": "C0"}, "is C4"),
            ({"asset_type": "dam_internal_gallery", "sensitivity_class": "C0"}, "is C4"),
            ({"county_iso": "KE-30", "geometry": {"type": "Point", "coordinates": [36.8, -1.3]}}, "county of its dam")):
        _refused(_dam_bundle(**change), fragment)
    # the dam a component names must be a PHYSICAL dam; a reservoir or another component is not
    def as_reservoir(d):
        d["records"][0]["asset_type"] = "reservoir"
    _refused(changed(_dam_bundle(), as_reservoir), "not a physical dam")
    # only a dam-internal component names a component_of
    def dam_with_parent(d):
        d["records"][0]["component_of"] = {"source_record_id": "SYN-OTHER"}
    _refused(changed(_dam_bundle(), dam_with_parent), "only a dam-internal component names a component_of")
    # anything but C0 is nothing for a public reader
    assert C.disclosure("C4")["geometry"] == "withheld_or_generalised_cell"
    assert C.TYPE_RULES["dam_spillway_gate"]["generalisable"] is False


@pytest.mark.parametrize("change, fragment", [
    (lambda r: r.update(same_as=[{"source_id": "m10.synthetic_fixture", "source_record_id": "X"}]), "names a record of ANOTHER source"),
    (lambda r: r.update(same_as=[]), "same_as is a list of 1 to 10"),
    (lambda r: r.update(same_as=[{"source_id": "m10.synthetic_register"}]), "a same_as entry is"),
    (lambda r: r.update(geometry_uncertainty_m=-1), "geometry_uncertainty_m"),
    (lambda r: r.update(geometry_uncertainty_m=float("nan")), "geometry_uncertainty_m"),
    (lambda r: r.update(source_attributes={"k": {"nested": 1}}), "source_attributes"),
])
def test_reconciliation_inputs_are_checked(bundle, change, fragment):
    _refused(changed(bundle, lambda d: change(_rec(d))), fragment)


def test_coverage_states_are_the_eight_of_the_api_and_fail_closed():
    assert C.COVERAGE_STATES == ("acquired", "processing", "processed_awaiting_qc", "unavailable", "not_acquired", "restricted",
                                 "outside_coverage", "invalid_inconsistent")
    assert C.coverage_state("validated", "road") == "invalid_inconsistent" == C.coverage_state("whatever", "road")
    assert C.coverage_state("acquired", "road", refused=True) == "invalid_inconsistent"
    assert C.coverage_state("acquired", "utility") == "restricted" and C.coverage_state("acquired", "road") == "acquired"
    assert C.coverage_state("acquisition_requested", "road") == "not_acquired"
    assert {C.coverage_state(s, f) for s in C.STATE_ORDER for f in C.FAMILIES} <= set(C.COVERAGE_STATES)
