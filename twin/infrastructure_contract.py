"""The M10 infrastructure contract of the twin (version 1): which infrastructure families exist as a CONCEPT, what an
infrastructure record must declare before it is registered, which catalogue sources exist and whether any may be
ingested, and what state a family is in while nothing is acquired (standard library only).

Five rules everything else follows (06 §2, §3, §4; 05 §6.8; 07 M10 row; ADR-0003, ADR-0004, ADR-0009):

  1. SENSITIVITY IS MANDATORY AND COMES FROM 06 §2. An infrastructure asset record is `C0` (Public geographic) or `C4`
     (Sensitive infrastructure). There is no default and no other scheme: a record that does not state its class, or
     states another, is refused — here, by ingestion and by the database (migration 0026: NOT NULL, no default). A
     utility asset is C4 (04 §2 row 13; 06 §2).
  2. FAIL CLOSED. C4 is read by an account the Project Owner granted, verified by the database, with a stated reason
     and an audit row per asset. Everyone else gets nothing — or, only where a dataset records a decision to publish
     it, the family and a 1 000 m grid cell (06 §4: "generalised (e.g. ≥ 500 m) or not at all"; default: not at all).
  3. NO REAL INFRASTRUCTURE SOURCE CAN BE INGESTED IN THIS VERSION. Every catalogue source (03 §G DS-INF-001 … 008;
     03 §E DS-FLD-011 / 012 for dams) is NOT ACQUIRED with an unresolved licence or agreement; none is registered as
     a data source of the twin. `CATALOGUE[…]["ingestion_permitted"]` is False for each. OpenStreetMap tags are not an
     official register, and ODbL / ADR-0008 is unresolved.
  4. SYNTHETIC IS SYNTHETIC EVERYWHERE. A synthetic dataset names the synthetic source, is labelled SYNTHETIC, its
     assets are `simulated`, and it writes no coverage: it never makes a family look acquired and is never real.
  5. A MISSING LAYER IS NEVER "NO INFRASTRUCTURE". Every family × county has an explicit coverage state — from a
     coverage record when one exists, otherwise the state recorded HERE with its reason and its external dependency.
     Positional accuracy (05 §6.8) is NOT VERIFIED: no independent reference sample exists and the thresholds are
     provisional. No infrastructure layer has a validated state in this version.
"""
from __future__ import annotations

import math
import re
from typing import Optional

CONTRACT_VERSION = "pe-infrastructure-contract/1"
BUNDLE_FORMAT = "pe-infrastructure-bundle/1"
SOURCE_SYSTEM = "infrastructure"
SYNTHETIC_SOURCE_ID = "m10.synthetic_fixture"
SYNTHETIC_LABEL = "SYNTHETIC"
SYNTHETIC_NOTE = "SYNTHETIC TEST FIXTURE — not a road, bridge, dam, utility or facility of the real world"
NOT_VERIFIED = "NOT VERIFIED"
COUNTIES = {"KE-30": "Nairobi", "KE-28": "Mombasa", "KE-31": "Nakuru"}
DIMENSIONS = ("geographic", "inventory", "quality", "freshness")
VALIDATED_STATES = ("validated", "validated_with_limitations")
# from least to most advanced: the state reported for a family × county is the least advanced of its dimensions
STATE_ORDER = ("unavailable", "not_acquired", "restricted", "acquisition_requested", "acquired", "processing", "outdated",
               "processed_awaiting_qc")
# CRSs a source may declare (ADR-0002: storage 4326; planar 32737 / 32736; Arc 1960 4210 / 21037 for partner survey
# data). Anything else — or no CRS — is refused: a geometry is never stored on a guessed CRS.
ACCEPTED_CRS = ("EPSG:4326", "EPSG:4210", "EPSG:21037", "EPSG:32736", "EPSG:32737")
STORAGE_CRS = "EPSG:4326"
GENERALISATION_CELL_M = 1000          # migration 0026 twin_infrastructure_generalise(); ≥ the 500 m of 06 §4
C4_DISCLOSURES = ("withheld", "generalised")

# 06 §2, the rows that describe an asset record (quoted in docs/…/23-m10-critical-infrastructure.md §4)
SENSITIVITY = {
    "C0": {"name": "Public geographic", "default_access": "Public", "public": True},
    "C4": {"name": "Sensitive infrastructure", "default_access": "Institutional / authorised operator", "public": False},
}
REFUSED_CLASSES = {
    "C1": "Public-derived analytics — an analytic product, not an asset record",
    "C2": "Personal — an infrastructure record names an organisation, never a person",
    "C3": "Sensitive personal — not an infrastructure class",
    "C5": "Professional evidence — inspection records are M13, not an asset class",
}
# 05 §6.8 — provisional engineering targets, NOT Owner-approved acceptance thresholds
QUALITY_TARGETS = {
    "attribute_completeness_min": 0.95, "completeness_attributes": ("asset_class", "owner_operator", "source_date"),
    "sensitivity_assignment": 1.0,
    "positional_rmse_m": {"road": 5.0, "facility": 25.0},
    "reference_sample_min_per_class_per_county": 50,
    "status": "provisional (05 §6.8) — not Owner-approved acceptance thresholds",
}

# family → the asset kind of 0002 / 04 §2, the types the register accepts, the geometry types, its coverage layer and
# the catalogue entries that could one day supply it. The type vocabulary is an engineering vocabulary of this
# version (the SOURCE's own class is kept verbatim in `asset_class`); a new type needs a migration.
FAMILIES = {
    "road": {
        "kind": "road_segment", "layer": "infrastructure_roads", "title": "Roads (segments)",
        "types": ("road_segment",), "geometry": ("LineString", "MultiLineString"),
        "sources": ("DS-INF-001", "DS-INF-002", "DS-INF-003"), "must_be": None},
    "bridge": {
        "kind": "bridge", "layer": "infrastructure_bridges", "title": "Bridges and culverts",
        "types": ("road_bridge", "rail_bridge", "footbridge", "culvert", "other"),
        "geometry": ("LineString", "MultiLineString", "Polygon", "MultiPolygon"), "sources": ("DS-INF-004",), "must_be": None},
    "dam_reservoir": {
        "kind": "dam_reservoir", "layer": "infrastructure_dams_reservoirs", "title": "Dams and reservoirs",
        "types": ("dam", "reservoir", "dam_and_reservoir"), "geometry": ("Polygon", "MultiPolygon", "LineString"),
        "sources": ("DS-FLD-011", "DS-FLD-012"), "must_be": None},
    "utility": {
        "kind": "utility_asset", "layer": "infrastructure_utilities", "title": "Utility assets (power, water, sanitation)",
        "types": ("power_line", "power_substation", "power_plant", "water_pipeline", "water_treatment", "water_storage",
                  "water_pumping", "sanitation_pipeline", "wastewater_treatment", "other"),
        "geometry": ("Point", "LineString", "MultiLineString", "Polygon", "MultiPolygon"),
        "sources": ("DS-INF-005", "DS-INF-006"), "must_be": "C4"},
    "facility": {
        "kind": "facility", "layer": "infrastructure_facilities", "title": "Facilities (health, schools, other)",
        "types": ("health_facility", "school", "other"), "geometry": ("Point", "Polygon", "MultiPolygon"),
        "sources": ("DS-INF-007", "DS-INF-008"), "must_be": None},
}
KINDS = tuple(f["kind"] for f in FAMILIES.values())
LAYERS = {f["layer"]: name for name, f in FAMILIES.items()}

_NO = "NOT ACQUIRED"
# 03 §G (and §E for dams) as recorded on 2026-11-24 and re-checked on 2026-12-15 (no infrastructure dataset is on disk;
# no entry is registered in data_source). `state`: the ADR-0009 state while nothing is acquired — `not_acquired` where
# the catalogue names a route that was never exercised, `unavailable` where no dataset or route is known.
CATALOGUE = {
    "DS-INF-001": {"dataset": "Kenya road network (KRB 2017 data year) via ENERGYDATA.INFO", "family": "road",
                   "status": "PUBLIC-DOWNLOAD (S)", "acquisition": _NO, "licence": "CC BY 4.0 (S) — page not read; NOT VERIFIED",
                   "state": "not_acquired", "ingestion_permitted": False,
                   "blocker": "not acquired; licence text not verified; 2017 data year; agency / class attributes NOT VERIFIED",
                   "dependency": "licence verification of DS-INF-001, the Project Owner's authorisation to acquire and to use "
                                 "it internally, and its registration as a data source by a reviewed migration"},
    "DS-INF-002": {"dataset": "KeNHA / KURA / KeRRA road networks", "family": "road", "status": "PARTNER-DEPENDENT",
                   "acquisition": _NO, "licence": "NOT VERIFIED", "state": "unavailable", "ingestion_permitted": False,
                   "blocker": "no dataset found (PDF maps only); needs a data-sharing agreement (risk R-01)",
                   "dependency": "a data-sharing agreement with KeNHA / KURA / KeRRA"},
    "DS-INF-003": {"dataset": "OSM roads (HOT export)", "family": "road", "status": "PUBLIC-DOWNLOAD (S)", "acquisition": _NO,
                   "licence": "ODbL — share-alike; ADR-0008 unresolved", "state": "not_acquired", "ingestion_permitted": False,
                   "blocker": "not acquired; ODbL share-alike consequences undecided (ADR-0008); OSM tags are not an official "
                              "register; no bridge structure data",
                   "dependency": "the ADR-0008 licensing decision (legal review) and the Project Owner's authorisation"},
    "DS-INF-004": {"dataset": "Bridges register (KeNHA / KURA / KeRRA)", "family": "bridge", "status": "PARTNER-DEPENDENT",
                   "acquisition": _NO, "licence": "NOT VERIFIED", "state": "unavailable", "ingestion_permitted": False,
                   "blocker": "source unknown; OSM `bridge=yes` is only a proxy, not a register",
                   "dependency": "a data-sharing agreement with KeNHA / KURA / KeRRA for their bridge registers"},
    "DS-INF-005": {"dataset": "Kenya electricity network (KPLC via ENERGYDATA.INFO, 2020 release)", "family": "utility",
                   "status": "PUBLIC-DOWNLOAD (S)", "acquisition": _NO,
                   "licence": "one layer reported CC0 (S); others NOT VERIFIED", "state": "not_acquired",
                   "ingestion_permitted": False,
                   "blocker": "not acquired; licence NOT VERIFIED per layer; outdated; SENSITIVE (C4)",
                   "dependency": "licence verification per layer, the Project Owner's authorisation, and an agreement with the "
                                 "operator (KPLC / KETRACO) on the use of network data classed C4"},
    "DS-INF-006": {"dataset": "Water and sanitation networks (Nairobi / Mombasa / Nakuru water companies)", "family": "utility",
                   "status": "PARTNER-DEPENDENT", "acquisition": _NO, "licence": "NOT VERIFIED", "state": "unavailable",
                   "ingestion_permitted": False, "blocker": "source unknown; needs an agreement; SENSITIVE (C4)",
                   "dependency": "data-sharing agreements with the three water and sewerage companies"},
    "DS-INF-007": {"dataset": "Kenya Master Health Facility Registry (KMHFR)", "family": "facility",
                   "status": "CATALOGUE-VISIBLE", "acquisition": _NO, "licence": "NOT VERIFIED", "state": "not_acquired",
                   "ingestion_permitted": False,
                   "blocker": "not acquired; licence NOT VERIFIED; API login NOT VERIFIED; coordinate quality varies",
                   "dependency": "the Ministry of Health's terms of use (licence verification) and the Project Owner's "
                                 "authorisation"},
    "DS-INF-008": {"dataset": "Schools (Ministry of Education / OSM)", "family": "facility", "status": "NOT VERIFIED",
                   "acquisition": _NO, "licence": "official: NOT VERIFIED; OSM: ODbL (ADR-0008 unresolved)",
                   "state": "unavailable", "ingestion_permitted": False,
                   "blocker": "official register NOT VERIFIED (source unknown); the OSM alternative is not an official register "
                              "and is ODbL",
                   "dependency": "an official school register from the Ministry of Education, or the ADR-0008 decision for OSM"},
    "DS-FLD-011": {"dataset": "Dams and reservoirs register (NWHSA / WRA)", "family": "dam_reservoir",
                   "status": "PARTNER-DEPENDENT", "acquisition": _NO, "licence": "NOT VERIFIED", "state": "unavailable",
                   "ingestion_permitted": False, "blocker": "web map only; no GIS download found; needs a partnership",
                   "dependency": "a data-sharing agreement with NWHSA / the Water Resources Authority"},
    "DS-FLD-012": {"dataset": "FAO AQUASTAT geo-referenced dams", "family": "dam_reservoir", "status": "CATALOGUE-VISIBLE",
                   "acquisition": _NO, "licence": "NOT VERIFIED", "state": "not_acquired", "ingestion_permitted": False,
                   "blocker": "not acquired; licence NOT VERIFIED; large dams only (points, no reservoir outline)",
                   "dependency": "licence verification of DS-FLD-012 and the Project Owner's authorisation"},
}
STATEMENT = ("Infrastructure coverage states. No real infrastructure dataset is acquired: a family without data is NOT "
             "'no infrastructure' — nothing is known. Sensitive infrastructure (06 §2 class C4) is never returned to a "
             "public reader. Positional accuracy is NOT VERIFIED (no independent reference sample).")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}\Z")
_SHA = re.compile(r"^[0-9a-f]{64}\Z")
_SOURCE_ID = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+)+\Z")
_RECORD_ID = re.compile(r"^[!-~]{1,200}\Z")
_COMPLETENESS = QUALITY_TARGETS["completeness_attributes"]


class ContractViolation(ValueError):
    """A dataset or record that does not meet the infrastructure contract — refused, nothing is registered."""


def default_state(family: str, county_iso: str) -> dict:
    """The state of a family × county for which no coverage record exists (never a statement about the world): the
    most advanced state any of its catalogue sources supports — today `not_acquired` or `unavailable`."""
    if county_iso not in COUNTIES:
        raise KeyError(county_iso)
    spec = FAMILIES[family]
    entries = [(s, CATALOGUE[s]) for s in spec["sources"]]
    state = "not_acquired" if any(e["state"] == "not_acquired" for _s, e in entries) else "unavailable"
    return {"state": state, "acquisition_status": _NO,
            "reason": "; ".join(f"{s}: {e['blocker']}" for s, e in entries),
            "external_dependency": "; ".join(f"{s}: {e['dependency']}" for s, e in entries),
            "catalogue_sources": [s for s, _e in entries]}


def ingestion_permitted(dataset: dict) -> tuple:
    """(permitted, reason). A synthetic dataset is permitted as synthetic. A real one only when its catalogue entry
    permits ingestion — none does in this version."""
    if dataset.get("synthetic") is True:
        return True, "synthetic fixture: recorded as synthetic, never as real"
    ref = dataset.get("catalogue_ref")
    entry = CATALOGUE.get(ref)
    if entry is None:
        return False, f"catalogue reference {ref!r} is not an infrastructure source of 03-data-source-catalogue.md"
    if not entry["ingestion_permitted"]:
        return False, (f"{ref} ({entry['dataset']}) may not be ingested: {entry['acquisition']}; licence {entry['licence']}; "
                       f"{entry['blocker']}. Needed: {entry['dependency']}")
    return True, f"{ref}: licence state verified"          # unreachable in this version (rule 3)


def _finite(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def _positions(geometry: dict):
    """Every position of a GeoJSON geometry, or ContractViolation for a structure that is not one."""
    t, c = geometry.get("type"), geometry.get("coordinates")
    depth = {"Point": 0, "LineString": 1, "MultiLineString": 2, "Polygon": 2, "MultiPolygon": 3}.get(t)
    if depth is None:
        raise ContractViolation(f"geometry type {t!r} is not accepted")

    def walk(node, d):
        if d == 0:
            if not (isinstance(node, list) and len(node) in (2, 3) and all(_finite(v) for v in node)):
                raise ContractViolation("a position is [x, y] of finite numbers")
            yield node
        else:
            if not isinstance(node, list) or not node:
                raise ContractViolation("geometry coordinates are empty or malformed")
            for child in node:
                yield from walk(child, d - 1)
    return list(walk(c, depth))


def check_geometry(geometry, family: str, crs: str) -> None:
    """Structure, type for the family, finite coordinates and — for EPSG:4326 — lon/lat ranges. Validity (self-
    intersection, ring closure) and the transformation are checked by PostGIS before anything is written."""
    if not isinstance(geometry, dict) or set(geometry) - {"type", "coordinates", "bbox"}:
        raise ContractViolation("geometry is a GeoJSON geometry without a CRS or foreign members: the CRS is the dataset's")
    if geometry.get("type") not in FAMILIES[family]["geometry"]:
        raise ContractViolation(f"geometry type {geometry.get('type')!r}: a {family} is one of {list(FAMILIES[family]['geometry'])}")
    pts = _positions(geometry)
    t = geometry["type"]
    if t in ("LineString",) and len(pts) < 2:
        raise ContractViolation("a line has at least two positions")
    if crs == "EPSG:4326" and any(not (-180 <= p[0] <= 180 and -90 <= p[1] <= 90) for p in pts):
        raise ContractViolation("coordinates are outside EPSG:4326 lon/lat ranges (axis order? another CRS?)")
    if crs == "EPSG:4210" and any(not (-180 <= p[0] <= 180 and -90 <= p[1] <= 90) for p in pts):
        raise ContractViolation("coordinates are outside EPSG:4210 lon/lat ranges")


def check_dataset(d) -> None:
    """The dataset header: source identity, version, source date, licence state, synthetic flag, CRS."""
    def bad(msg):
        raise ContractViolation(f"dataset: {msg}")

    if not isinstance(d, dict):
        bad("is not an object")
    for key in ("source_id", "catalogue_ref", "source_version", "source_date", "licence", "licence_state", "synthetic",
                "labels", "crs", "c4_public_disclosure"):
        if d.get(key) is None or d.get(key) == "":
            bad(f"field {key!r} is missing")
    if not _SOURCE_ID.match(str(d["source_id"])):
        bad("source_id is not a data-source identifier")
    if not _DATE.match(str(d["source_date"])):
        bad("source_date is an ISO date")
    if d["crs"] not in ACCEPTED_CRS:
        bad(f"CRS {d['crs']!r} is not one of {list(ACCEPTED_CRS)}: a geometry is never stored on an unknown CRS")
    if not isinstance(d["synthetic"], bool):
        bad("synthetic is true or false")
    if not isinstance(d["labels"], list) or not all(isinstance(x, str) for x in d["labels"]):
        bad("labels is a list of strings")
    if d["synthetic"]:
        if d["source_id"] != SYNTHETIC_SOURCE_ID or SYNTHETIC_LABEL not in d["labels"] or d["licence_state"] != "synthetic_no_licence":
            bad(f"a synthetic dataset names the source {SYNTHETIC_SOURCE_ID!r}, carries the label {SYNTHETIC_LABEL!r} and the "
                f"licence state 'synthetic_no_licence'")
        g = d.get("generator")
        if not isinstance(g, dict) or not g.get("tool") or not isinstance(g.get("seed"), int) or isinstance(g.get("seed"), bool):
            bad("a synthetic dataset records its generator (tool and seed)")
    else:
        if d["source_id"] == SYNTHETIC_SOURCE_ID or SYNTHETIC_LABEL in d["labels"] or d.get("generator"):
            bad("a dataset that is not synthetic cannot name the synthetic source, label or a generator")
        if d["licence_state"] != "verified_permits_ingestion":
            bad(f"licence state {d['licence_state']!r} does not permit ingestion")
    if d["c4_public_disclosure"] not in C4_DISCLOSURES:
        bad(f"c4_public_disclosure is one of {list(C4_DISCLOSURES)}")
    if d["c4_public_disclosure"] == "generalised" and len(str(d.get("c4_disclosure_decision_ref") or "").strip()) < 3:
        bad("publishing generalised presence of C4 assets needs the reference of the decision that allows it "
            "(06 §4; the default is 'withheld')")
    ok, why = ingestion_permitted(d)
    if not ok:
        bad(why)


def check_record(r, dataset: dict) -> None:
    """Raises ContractViolation naming the first rule a record breaks."""
    def bad(msg):
        raise ContractViolation(f"record {r.get('source_record_id') if isinstance(r, dict) else None!r}: {msg}")

    if not isinstance(r, dict):
        raise ContractViolation("a record is not an object")
    # ---- source lineage ------------------------------------------------------------------------------------------------
    if not _RECORD_ID.match(str(r.get("source_record_id") or "")):
        bad("no source lineage: source_record_id (the record's identifier in its source) is mandatory")
    # ---- sensitivity: mandatory, from 06 §2, never defaulted ----------------------------------------------------------
    cls = r.get("sensitivity_class")
    if cls is None or cls == "":
        bad("sensitivity_class is mandatory (06 §2: C0 or C4) — there is no default")
    if cls in REFUSED_CLASSES:
        bad(f"sensitivity class {cls} is refused for an asset record: {REFUSED_CLASSES[cls]}")
    if cls not in SENSITIVITY:
        bad(f"sensitivity class {cls!r} is not a class of 06 §2 for an asset record (C0 or C4)")
    if len(str(r.get("sensitivity_basis") or "").strip()) < 3:
        bad("sensitivity_basis (who or what assigned the class) is mandatory")
    # ---- classification ------------------------------------------------------------------------------------------------
    fam = FAMILIES.get(r.get("family"))
    if fam is None:
        bad(f"family {r.get('family')!r} is not one of {sorted(FAMILIES)}")
    if r.get("asset_type") not in fam["types"]:
        bad(f"asset_type {r.get('asset_type')!r} is not a {r['family']} type ({list(fam['types'])})")
    if fam["must_be"] and cls != fam["must_be"]:
        bad(f"a {r['family']} asset is {fam['must_be']} (04 §2; 06 §2): class {cls} is refused")
    if r.get("county_iso") not in COUNTIES:
        bad(f"county {r.get('county_iso')!r} is not a county of this twin ({sorted(COUNTIES)})")
    # ---- attributes: unknown is null AND declared missing — never an empty string, never a guess ------------------------
    missing = r.get("missing_metadata")
    if not isinstance(missing, list) or any(m not in _COMPLETENESS for m in missing):
        bad(f"missing_metadata is a list naming which of {list(_COMPLETENESS)} are unknown")
    for key in _COMPLETENESS:
        v = r.get(key)
        if isinstance(v, str) and not v.strip():
            bad(f"{key} is empty: an unknown value is null and named in missing_metadata")
        if (v is None) != (key in missing):
            bad(f"{key}: a value that is unknown is null AND named in missing_metadata (and only then)")
    if r.get("source_date") is not None and not _DATE.match(str(r["source_date"])):
        bad("source_date is an ISO date")
    for key in ("asset_class", "owner_operator"):
        if r.get(key) is not None and (not isinstance(r[key], str) or len(r[key]) > 300):
            bad(f"{key} is text of at most 300 characters")
    # ---- geometry and CRS ----------------------------------------------------------------------------------------------
    if r.get("geometry") is None:
        bad("geometry is mandatory")
    try:
        check_geometry(r["geometry"], r["family"], dataset["crs"])
    except ContractViolation as exc:
        bad(str(exc))
    # ---- a record cannot classify itself as real -----------------------------------------------------------------------
    if "synthetic" in r and r["synthetic"] is not dataset["synthetic"]:
        bad("the synthetic flag of a record is its dataset's")
    extra = sorted(set(r) - {"source_record_id", "family", "asset_type", "sensitivity_class", "sensitivity_basis", "county_iso",
                             "asset_class", "owner_operator", "source_date", "missing_metadata", "geometry", "synthetic"})
    if extra:
        bad(f"carries {extra}: only the fields of {CONTRACT_VERSION} are registered")


def disclosure(sensitivity_class: Optional[str]) -> dict:
    """What a PUBLIC reader is given of a record of a class. Anything but C0 — including an unknown or missing class —
    is nothing."""
    if sensitivity_class == "C0":
        return {"attributes": "disclosed", "operator": "disclosed", "geometry": "exact", "export": "paged"}
    return {"attributes": "withheld", "operator": "withheld", "geometry": "withheld_or_generalised_cell", "export": "refused"}
