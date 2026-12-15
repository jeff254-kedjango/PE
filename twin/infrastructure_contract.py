"""The M10 infrastructure contract of the twin (version 2): which infrastructure families exist as a CONCEPT, what an
infrastructure record must declare before it is registered, which candidate sources exist and whether any may be
ingested, how several independently governed sources are reconciled onto ONE identity, and what state a family is in
while nothing is acquired (standard library only).

Rules everything else follows (06 §2, §3, §4; 05 §6.8; 07 M10 row; ADR-0003, ADR-0004, ADR-0008, ADR-0009):

  1. SENSITIVITY IS MANDATORY AND COMES FROM 06 §2. An infrastructure asset record is `C0` (Public geographic) or `C4`
     (Sensitive infrastructure). There is no default and no other scheme. A utility asset is C4 (04 §2 row 13); a
     DAM-INTERNAL COMPONENT (06 §2: "dam internals") is C4 — by type, everywhere (contract, bundle, ingestion,
     database CHECK, API, row security) — and is never registerable as C0.
  2. FAIL CLOSED. C4 is read by an account holding a grant that rests on a VERIFIED Owner decision (an RS256
     assertion of the Project Owner's key, verified inside PostgreSQL — migration 0027), with a stated reason and an
     audit row per asset. Public presence of C4 is a 1 000 m cell, and only while a verified Owner decision for the
     dataset AND an active, verified disclosure policy for the family and county are in force. A text reference, a
     JSON field declaring itself approved or a configuration flag is never an approval.
  3. NO REAL INFRASTRUCTURE SOURCE CAN BE INGESTED IN THIS VERSION. Every candidate source (`SOURCE_CATALOGUE`) is NOT
     ACQUIRED with an unresolved licence, agreement or Owner decision; none is registered as a data source of the twin.
     OpenStreetMap tags are observable-feature CANDIDATES, never a register, and ODbL / ADR-0008 is unresolved.
  4. SYNTHETIC IS SYNTHETIC EVERYWHERE. A synthetic dataset names a synthetic source, is labelled SYNTHETIC, its
     assets are `simulated`, and it writes no coverage: it never makes a family look acquired and is never real.
  5. A MISSING LAYER IS NEVER "NO INFRASTRUCTURE". Every family × county has an explicit coverage state with its
     sources and explanation. Positional accuracy (05 §6.8) is NOT VERIFIED. No infrastructure layer is validated.
  6. ONE PHYSICAL ASSET, ONE IDENTITY, MANY SOURCES (reconciliation). Every source record is kept as an observation
     (identifier, geometry, attributes, version, observation date, checksums, lineage). Records are joined to an
     identity ONLY by an identifier: the same source record (a new version of the source) or a cross-reference the
     record itself declares. Proximity alone never merges: a nearby record of ANOTHER source without such a reference
     is held unmerged for review; conflicting values are preserved, never overwritten.
"""
from __future__ import annotations

import math
import re
import uuid as _uuid
from typing import Optional

CONTRACT_VERSION = "pe-infrastructure-contract/2"
BUNDLE_FORMAT = "pe-infrastructure-bundle/2"
SOURCE_SYSTEM = "infrastructure"
SYNTHETIC_SOURCE_ID = "m10.synthetic_fixture"
# migration 0027: two more SIMULATED sources, so that multi-source reconciliation can be tested without any real source.
# Each is synthetic; the evidence kind each may simulate is fixed (None = any).
SYNTHETIC_SOURCES = {"m10.synthetic_fixture": None, "m10.synthetic_register": "authoritative_register",
                     "m10.synthetic_candidate": "observed_feature_candidate"}
SYNTHETIC_LABEL = "SYNTHETIC"
SYNTHETIC_NOTE = "SYNTHETIC TEST FIXTURE — not a road, bridge, dam, utility or facility of the real world"
NOT_VERIFIED = "NOT VERIFIED"
COUNTIES = {"KE-30": "Nairobi", "KE-28": "Mombasa", "KE-31": "Nakuru"}
DIMENSIONS = ("geographic", "inventory", "quality", "freshness")
VALIDATED_STATES = ("validated", "validated_with_limitations")
# from least to most advanced: the state reported for a family × county is the least advanced of its dimensions
STATE_ORDER = ("unavailable", "not_acquired", "restricted", "acquisition_requested", "acquired", "processing", "outdated",
               "processed_awaiting_qc")
# The coverage state a consumer acts on (API field `coverage_state`, additive in 0027): exactly these eight values.
COVERAGE_STATES = ("acquired", "processing", "processed_awaiting_qc", "unavailable", "not_acquired", "restricted",
                   "outside_coverage", "invalid_inconsistent")
ACCEPTED_CRS = ("EPSG:4326", "EPSG:4210", "EPSG:21037", "EPSG:32736", "EPSG:32737")
STORAGE_CRS = "EPSG:4326"
GENERALISATION_CELL_M = 1000          # migration 0026 twin_infrastructure_generalise(); ≥ the 500 m of 06 §4
C4_DISCLOSURES = ("withheld", "generalised")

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
# 05 §6.8 — provisional engineering targets, NOT Owner-approved acceptance thresholds. The reference-sample rule
# (≥ 50 per class per county) is stated for roads and point facilities only; no threshold is invented for bridges,
# dams / reservoirs or utilities.
QUALITY_TARGETS = {
    "attribute_completeness_min": 0.95, "completeness_attributes": ("asset_class", "owner_operator", "source_date"),
    "sensitivity_assignment": 1.0,
    "positional_rmse_m": {"road": 5.0, "facility": 25.0},
    "reference_sample_min_per_class_per_county": 50,
    "reference_sample_families": ("road", "facility"),
    "status": "provisional (05 §6.8) — not Owner-approved acceptance thresholds",
}

# ---- dam-internal components (06 §2 "dam internals" → C4) -------------------------------------------------------------
# An engineering classification of THIS version (choice and reasons: docs/…/23 §3.1). A component inside or of a dam
# (gates, outlet works, instrumentation, galleries) is its own asset type in the dam_reservoir family, ALWAYS C4, and
# is bound to exactly ONE physical dam (`component_of`). The physical dam keeps ONE wsp_id (it may be C0: a public
# outline); its restricted detail is a linked C4 component, never a second record of the dam.
DAM_PHYSICAL_TYPES = ("dam", "dam_and_reservoir")                   # what a component can belong to
DAM_INTERNAL_TYPES = ("dam_spillway_gate", "dam_outlet_works", "dam_instrumentation", "dam_internal_gallery",
                      "dam_internal_other")
TYPE_RULES = {t: {"must_be": "C4", "component_of": DAM_PHYSICAL_TYPES, "generalisable": False,
                  "geometry": ("Point", "LineString", "MultiLineString", "Polygon", "MultiPolygon")}
              for t in DAM_INTERNAL_TYPES}
# bridges: what a public consumer is told the bridge IS (additive API field `bridge_subtype`)
BRIDGE_SUBTYPES = {"road_bridge": "road", "rail_bridge": "railway", "footbridge": "pedestrian", "culvert": "culvert",
                   "other": "other"}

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
        "types": ("dam", "reservoir", "dam_and_reservoir", *DAM_INTERNAL_TYPES), "geometry": ("Polygon", "MultiPolygon", "LineString"),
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

# ---- evidence kinds: what a source's record IS ---------------------------------------------------------------------------
EVIDENCE_KINDS = {
    "authoritative_register": "a record of an authorised register (national / county / railway / agency) as the register "
                              "keeps it — for a bridge: a structural register record",
    "observed_feature_candidate": "a feature observed and mapped by a third party (e.g. an OpenStreetMap bridge / culvert "
                                  "tag) — a CANDIDATE: it says something is there, never what it is structurally",
    "operator_network_record": "a record of the network operator (power, water, sanitation) — C4",
    "facility_registry": "a record of an official facility registry (health, education)",
}
BRIDGE_EVIDENCE = {"authoritative_register": "structural_register_record",
                   "observed_feature_candidate": "observed_feature_candidate"}
# Reconciliation parameters. ENGINEERING REVIEW TRIGGERS of this version — never quality thresholds and never a reason
# to merge: within REVIEW_PROXIMITY_M a record of ANOTHER source without a declared identifier is held unmerged for
# review; within DUPLICATE_LOOKING_M two distinct records of the SAME source are both kept and flagged for review.
REVIEW_PROXIMITY_M = 50.0
DUPLICATE_LOOKING_M = 1.0
RECONCILIATIONS = ("new_identity", "same_source_record", "declared_cross_reference", "unmerged_review")

_NO = "NOT ACQUIRED"
# 03 §G (and §E for dams) as recorded on 2026-11-24 and re-checked on 2026-12-15. Kept as the DS-level view (document
# 03 rows; the default ADR-0009 state); the per-source, per-field catalogue is SOURCE_CATALOGUE below.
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

# ---- the candidate-source catalogue: every field evidence-backed or explicitly marked ------------------------------------
# A field value is EITHER one of the MARKERS at its start (what is not known, and why), OR a recorded value followed by
# its evidence in brackets — a section of document 03, an ADR, document 06 or 23. Nothing here was verified online by
# this work (no network was used, no provider was contacted); "(S)" in document 03 means a secondary source.
# test_infrastructure_sources.py checks that 100 % of the fields of every entry are populated or marked.
MARKERS = ("NOT VERIFIED", "UNAVAILABLE", "PARTNER-DEPENDENT")
SOURCE_FIELDS = ("provider", "dataset", "official_url", "acquisition_method", "acquisition_date", "version_source_date",
                 "licence", "permitted_uses", "attribution", "share_alike", "internal_storage_derivative_restrictions",
                 "redistribution_public_display", "coverage", "geometry_types", "crs", "attributes_limitations",
                 "provenance_checksums", "acquisition_possible", "outstanding")
_NA = "NOT ACQUIRED [03 §G.1, re-checked on the build host 2026-12-15: no infrastructure dataset on disk]"
_CHK = ("NOT VERIFIED — nothing acquired; at acquisition the twin records the bundle SHA-256, a SHA-256 per source record "
        "and per source geometry, the source version and observation date (migration 0027 infrastructure_observation)")
_PD = "PARTNER-DEPENDENT — set by the data-sharing agreement, none exists [03 §G; risk R-01]"
_NV = "NOT VERIFIED"
_NOT_IN_03 = "NOT VERIFIED — not catalogued in document 03; named as a candidate on 2026-12-15, no evidence collected"


def _partner(provider: str, dataset: str, families, *, refs=(), evidence_kind: str, coverage: str = _PD,
             outstanding: str, provider_evidence: str = "", geometry: str = _PD, limits: str = _PD) -> dict:
    return {"provider": provider + (f" {provider_evidence}" if provider_evidence else ""), "dataset": dataset,
            "official_url": "UNAVAILABLE — no dataset URL found" + (f" [03 {refs[0]}]" if refs else " (not catalogued in 03)"),
            "acquisition_method": _PD, "acquisition_date": _NA, "version_source_date": _PD, "licence": _PD,
            "permitted_uses": _PD, "attribution": _PD, "share_alike": _PD, "internal_storage_derivative_restrictions": _PD,
            "redistribution_public_display": _PD, "coverage": coverage, "geometry_types": geometry, "crs": _PD,
            "attributes_limitations": limits, "provenance_checksums": _CHK,
            "acquisition_possible": "PARTNER-DEPENDENT — only under a data-sharing agreement and an Owner authorisation",
            "outstanding": outstanding, "families": tuple(families), "evidence_kind": evidence_kind,
            "catalogue_refs": tuple(r.split()[-1] for r in refs), "ingestion_permitted": False}


SOURCE_CATALOGUE = {
    "SRC-OSM-INF": {
        "provider": "OpenStreetMap contributors, HOT export [03 §G DS-INF-003]",
        "dataset": "OSM roads (HOT export); OSM bridge / culvert tags as observable-feature CANDIDATES [03 §G DS-INF-003, DS-INF-004]",
        "official_url": "https://data.humdata.org/dataset/hotosm_ken_roads (as recorded) [03 §G DS-INF-003]",
        "acquisition_method": "Download SHP / GPKG as recorded [03 §G DS-INF-003] — BLOCKED: not exercised before ADR-0008 and an Owner authorisation",
        "acquisition_date": _NA,
        "version_source_date": "Modified 2025-04-01 as recorded (S) [03 §G DS-INF-003]",
        "licence": "ODbL [03 §G DS-INF-003; ADR-0008]",
        "permitted_uses": "NOT VERIFIED — whether the twin's registry is a derivative database under ODbL is undecided (ADR-0008, Q-08)",
        "attribution": "NOT VERIFIED — the attribution terms were not read for this project (legal review Q-08)",
        "share_alike": "ODbL share-alike; its consequence for the twin is undecided [03 §B DS-BLD-001; ADR-0008]",
        "internal_storage_derivative_restrictions": "NOT VERIFIED — pending legal review (ADR-0008); keep as a segregated layer (proposed direction, not settled)",
        "redistribution_public_display": "NOT VERIFIED — pending legal review; nothing OSM-derived is published (ADR-0008)",
        "coverage": "Kenya; completeness uneven [03 §G DS-INF-003; 03 §B DS-BLD-006]",
        "geometry_types": "Line (roads) [03 §G DS-INF-003]; geometry of bridge / culvert tags NOT VERIFIED",
        "crs": _NV,
        "attributes_limitations": "No bridge structure data; `bridge=yes` is only a proxy, not a register [03 §G DS-INF-003, DS-INF-004]",
        "provenance_checksums": _CHK,
        "acquisition_possible": "BLOCKED — ADR-0008 is open and no Owner authorisation exists [ADR-0008; 23 §11]",
        "outstanding": "ADR-0008 legal decision (Q-08); Owner authorisation to acquire and use; registration of the source by a reviewed migration [ADR-0008; 23 §11]",
        "families": ("road", "bridge"), "evidence_kind": "observed_feature_candidate",
        "catalogue_refs": ("DS-INF-003",), "ingestion_permitted": False},
    "SRC-OSM-FAC": {
        "provider": "OpenStreetMap contributors [03 §I DS-COM-002; 03 §G DS-INF-008]",
        "dataset": "OSM facilities (health, schools, other amenities) as observable-feature CANDIDATES [03 §G DS-INF-008; 03 §I DS-COM-002]",
        "official_url": "https://www.openstreetmap.org/copyright (licence page, as recorded) [03 §I DS-COM-002]; extract URL NOT VERIFIED",
        "acquisition_method": "Download PBF as recorded [03 §I DS-COM-002] — BLOCKED: not exercised before ADR-0008 and an Owner authorisation",
        "acquisition_date": _NA,
        "version_source_date": "Continuous as recorded [03 §I DS-COM-002]; a dated extract NOT VERIFIED",
        "licence": "ODbL [03 §G DS-INF-008; 03 §I DS-COM-002]",
        "permitted_uses": "NOT VERIFIED — pending legal review (ADR-0008, Q-08)",
        "attribution": "NOT VERIFIED — attribution terms not read for this project",
        "share_alike": "ODbL share-alike; consequence undecided [ADR-0008]",
        "internal_storage_derivative_restrictions": "NOT VERIFIED — pending legal review (ADR-0008)",
        "redistribution_public_display": "NOT VERIFIED — pending legal review; nothing OSM-derived is published (ADR-0008)",
        "coverage": "All counties, uneven [03 §I DS-COM-002]",
        "geometry_types": "Point as recorded [03 §I DS-COM-002; 03 §G DS-INF-008]",
        "crs": _NV,
        "attributes_limitations": "Not an official register [03 §G DS-INF-008, G.1]",
        "provenance_checksums": _CHK,
        "acquisition_possible": "BLOCKED — ADR-0008 is open and no Owner authorisation exists [ADR-0008]",
        "outstanding": "ADR-0008 decision; Owner authorisation; an official register is preferred [03 §G DS-INF-008]",
        "families": ("facility",), "evidence_kind": "observed_feature_candidate",
        "catalogue_refs": ("DS-INF-008", "DS-COM-002"), "ingestion_permitted": False},
    "SRC-KRB": {
        "provider": "Kenya Roads Board via ENERGYDATA.INFO [03 §G DS-INF-001]",
        "dataset": "Kenya road network, 2017 data year [03 §G DS-INF-001]",
        "official_url": "https://energydata.info/dataset/kenya-roads-1 (as recorded; not re-opened) [03 §G DS-INF-001]",
        "acquisition_method": "Download GeoJSON / SHP as recorded [03 §G DS-INF-001]; never exercised",
        "acquisition_date": _NA,
        "version_source_date": "2017 data; page updated 2023-11-28 as recorded (S) [03 §G DS-INF-001]",
        "licence": "CC BY 4.0 as recorded (S) — licence page not read [03 §G DS-INF-001]",
        "permitted_uses": "NOT VERIFIED — licence text not read",
        "attribution": "NOT VERIFIED — required attribution text not read",
        "share_alike": "NOT VERIFIED — licence text not read",
        "internal_storage_derivative_restrictions": "NOT VERIFIED — licence text not read",
        "redistribution_public_display": "NOT VERIFIED — licence text not read",
        "coverage": "Kenya as recorded [03 §G DS-INF-001]",
        "geometry_types": "Line as recorded [03 §G DS-INF-001]",
        "crs": _NV,
        "attributes_limitations": "Agency / class attributes NOT VERIFIED; 2017 data year [03 §G DS-INF-001]",
        "provenance_checksums": _CHK,
        "acquisition_possible": "NOT VERIFIED — a public route is recorded but its licence is unverified; needs an Owner authorisation [23 §11]",
        "outstanding": "Licence verification; Owner authorisation to acquire; registration by a reviewed migration [23 §11]",
        "families": ("road",), "evidence_kind": "authoritative_register",
        "catalogue_refs": ("DS-INF-001",), "ingestion_permitted": False},
    "SRC-KENHA": _partner("Kenya National Highways Authority (KeNHA) [03 §G DS-INF-002, DS-INF-004]",
                          "National road network and bridge register [03 §G DS-INF-002, DS-INF-004]", ("road", "bridge"),
                          refs=("§G DS-INF-002", "§G DS-INF-004"), evidence_kind="authoritative_register",
                          outstanding="A data-sharing agreement (risk R-01); classification of bridge records (C0 / C4); Owner authorisation [03 §G; 23 §11]",
                          limits="PDF maps only were found; no dataset [03 §G DS-INF-002]"),
    "SRC-KURA": _partner("Kenya Urban Roads Authority (KURA) [03 §G DS-INF-002, DS-INF-004]",
                         "Urban road network and bridge register [03 §G DS-INF-002, DS-INF-004]", ("road", "bridge"),
                         refs=("§G DS-INF-002", "§G DS-INF-004"), evidence_kind="authoritative_register",
                         outstanding="A data-sharing agreement (risk R-01); Owner authorisation [03 §G; 23 §11]",
                         limits="PDF maps only were found; no dataset [03 §G DS-INF-002]"),
    "SRC-KERRA": _partner("Kenya Rural Roads Authority (KeRRA) [03 §G DS-INF-002, DS-INF-004]",
                          "Rural road network and bridge register [03 §G DS-INF-002, DS-INF-004]", ("road", "bridge"),
                          refs=("§G DS-INF-002", "§G DS-INF-004"), evidence_kind="authoritative_register",
                          outstanding="A data-sharing agreement (risk R-01); Owner authorisation [03 §G; 23 §11]",
                          limits="PDF maps only were found; no dataset [03 §G DS-INF-002]"),
    "SRC-COUNTY-INFRA": {**_partner("NOT VERIFIED — the county infrastructure / roads departments of Nairobi, Mombasa and Nakuru; which department holds records is unknown",
                                    "NOT VERIFIED — county road, bridge and culvert inventories; that any exists is unknown", ("road", "bridge"),
                                    evidence_kind="authoritative_register",
                                    outstanding="PARTNER-DEPENDENT — identify the holder in each county; a data-sharing agreement; Owner authorisation [23 §11]"),
                         "coverage": _NOT_IN_03, "geometry_types": _NOT_IN_03, "attributes_limitations": _NOT_IN_03},
    "SRC-RAIL-BRIDGE": {**_partner("NOT VERIFIED — Kenya Railways and other authorised bridge-register holders",
                                   "NOT VERIFIED — railway bridge and culvert records and other authorised structural registers; that a GIS register exists is unknown",
                                   ("bridge",), evidence_kind="authoritative_register",
                                   outstanding="PARTNER-DEPENDENT — identify the register holder; a data-sharing agreement; Owner authorisation [23 §11]"),
                        "coverage": _NOT_IN_03, "geometry_types": _NOT_IN_03, "attributes_limitations": _NOT_IN_03},
    "SRC-NWHSA": _partner("National Water Harvesting and Storage Authority (NWHSA) [03 §E DS-FLD-011]",
                          "Dams and reservoirs register [03 §E DS-FLD-011]", ("dam_reservoir",), refs=("§E DS-FLD-011",),
                          evidence_kind="authoritative_register",
                          coverage="Kenya as recorded for NWHSA / WRA [03 §E DS-FLD-011]",
                          geometry="Point as recorded [03 §E DS-FLD-011]",
                          limits="Web map only; no GIS download found; dam internals are C4 [03 §E DS-FLD-011; 06 §2]",
                          outstanding="A partnership / data-sharing agreement; which dam information is C4 (OD-M10-2); Owner authorisation [03 §E; 23 §11]"),
    "SRC-WRA": {**_partner("Water Resources Authority (WRA) [03 §E DS-FLD-011]",
                           "Dams register / web map [03 §E DS-FLD-011]", ("dam_reservoir",), refs=("§E DS-FLD-011",),
                           evidence_kind="authoritative_register",
                           coverage="Kenya as recorded for NWHSA / WRA [03 §E DS-FLD-011]",
                           geometry="Point as recorded [03 §E DS-FLD-011]",
                           limits="Web map only; no GIS download found [03 §E DS-FLD-011]",
                           outstanding="A partnership / data-sharing agreement; Owner authorisation [03 §E; 23 §11]"),
                "official_url": "https://www.waterauthority.go.ke/dams/ (web map page as recorded for 'NWHSA / WRA'; not re-opened) [03 §E DS-FLD-011]"},
    "SRC-AQUASTAT": {
        "provider": "FAO AQUASTAT [03 §E DS-FLD-012]",
        "dataset": "Geo-referenced database on dams [03 §E DS-FLD-012]",
        "official_url": "https://open.africa/dataset/geo-referenced-database-on-dams (as recorded; a mirror — FAO's own page NOT VERIFIED) [03 §E DS-FLD-012]",
        "acquisition_method": "Download CSV as recorded [03 §E DS-FLD-012]; never exercised",
        "acquisition_date": _NA,
        "version_source_date": _NV,
        "licence": _NV,
        "permitted_uses": _NV, "attribution": _NV, "share_alike": _NV, "internal_storage_derivative_restrictions": _NV,
        "redistribution_public_display": _NV,
        "coverage": "Africa as recorded; large dams only [03 §E DS-FLD-012]",
        "geometry_types": "Point as recorded [03 §E DS-FLD-012]",
        "crs": _NV,
        "attributes_limitations": "Large dams only; points, no reservoir outline [03 §E DS-FLD-012]",
        "provenance_checksums": _CHK,
        "acquisition_possible": "NOT VERIFIED — licence unverified; needs an Owner authorisation [23 §11]",
        "outstanding": "Licence verification; Owner authorisation [03 §E; 23 §11]",
        "families": ("dam_reservoir",), "evidence_kind": "authoritative_register",
        "catalogue_refs": ("DS-FLD-012",), "ingestion_permitted": False},
    "SRC-KPLC": {
        "provider": "Kenya Power (KPLC) via ENERGYDATA.INFO [03 §G DS-INF-005]",
        "dataset": "Kenya electricity network, 2020 release [03 §G DS-INF-005]",
        "official_url": "https://energydata.info/dataset/kenya-kenya-electricity-network (as recorded; not re-opened) [03 §G DS-INF-005]",
        "acquisition_method": "Download GeoJSON / SHP as recorded [03 §G DS-INF-005]; never exercised",
        "acquisition_date": _NA,
        "version_source_date": "2020 release as recorded [03 §G DS-INF-005]",
        "licence": "One layer reported CC0 (S); others NOT VERIFIED [03 §G DS-INF-005]",
        "permitted_uses": "NOT VERIFIED per layer; network data is C4 (sensitive) whatever its licence [06 §2]",
        "attribution": _NV, "share_alike": _NV,
        "internal_storage_derivative_restrictions": "NOT VERIFIED — C4: institutional / authorised operator only [06 §2, §3]",
        "redistribution_public_display": "NOT VERIFIED — never public: C4; at most a generalised 1 000 m cell under a verified Owner decision [06 §4; 0027]",
        "coverage": "Kenya as recorded [03 §G DS-INF-005]",
        "geometry_types": "Line / point as recorded [03 §G DS-INF-005]",
        "crs": _NV,
        "attributes_limitations": "Outdated; sensitive [03 §G DS-INF-005]",
        "provenance_checksums": _CHK,
        "acquisition_possible": "NOT VERIFIED — licence per layer unverified; needs an operator agreement for C4 use and an Owner authorisation [23 §11]",
        "outstanding": "Licence per layer; agreement with KPLC / KETRACO on C4 use; Owner authorisation [03 §G; 23 §11]",
        "families": ("utility",), "evidence_kind": "operator_network_record",
        "catalogue_refs": ("DS-INF-005",), "ingestion_permitted": False},
    "SRC-KETRACO": {**_partner("Kenya Electricity Transmission Company (KETRACO) [23 §11]",
                               "NOT VERIFIED — transmission network records; that a GIS dataset exists is unknown", ("utility",),
                               evidence_kind="operator_network_record",
                               outstanding="An operator agreement on C4 network data; Owner authorisation [23 §11]"),
                    "coverage": _NOT_IN_03, "geometry_types": _NOT_IN_03,
                    "attributes_limitations": "C4 by family (utility) [04 §2 row 13; 06 §2]"},
    "SRC-COUNTY-WSS": _partner("The water and sewerage companies of Nairobi, Mombasa and Nakuru (legal names NOT VERIFIED) [03 §G DS-INF-006]",
                               "Water and sanitation networks [03 §G DS-INF-006]", ("utility",), refs=("§G DS-INF-006",),
                               evidence_kind="operator_network_record",
                               limits="Sensitive (C4) [03 §G DS-INF-006; 06 §2]",
                               outstanding="Data-sharing agreements with the three companies; C4 access decisions; Owner authorisation [03 §G; 23 §11]"),
    "SRC-WTP-OPERATORS": {**_partner("NOT VERIFIED — the operators of water / wastewater treatment and pumping plants in each county",
                                     "NOT VERIFIED — treatment and pumping plant records; that any GIS record exists is unknown", ("utility",),
                                     evidence_kind="operator_network_record",
                                     outstanding="PARTNER-DEPENDENT — identify the operators; agreements; Owner authorisation [23 §11]"),
                          "coverage": _NOT_IN_03, "geometry_types": _NOT_IN_03,
                          "attributes_limitations": "C4 by family (utility) [04 §2 row 13; 06 §2]"},
    "SRC-KMHFR": {
        "provider": "Ministry of Health — Kenya Master Health Facility Registry [03 §G DS-INF-007]",
        "dataset": "Kenya Master Health Facility Registry (KMHFR) [03 §G DS-INF-007]",
        "official_url": "https://kmhfr.health.go.ke (as recorded; not re-opened) [03 §G DS-INF-007]",
        "acquisition_method": "API / REST / CSV as recorded; API login NOT VERIFIED [03 §G DS-INF-007]",
        "acquisition_date": _NA,
        "version_source_date": "Live register as recorded [03 §G DS-INF-007]",
        "licence": _NV, "permitted_uses": _NV, "attribution": _NV, "share_alike": _NV,
        "internal_storage_derivative_restrictions": _NV, "redistribution_public_display": _NV,
        "coverage": "Kenya as recorded [03 §G DS-INF-007]",
        "geometry_types": "Point as recorded [03 §G DS-INF-007]",
        "crs": _NV,
        "attributes_limitations": "Coordinate quality varies [03 §G DS-INF-007]",
        "provenance_checksums": _CHK,
        "acquisition_possible": "NOT VERIFIED — terms of use and API access unverified; needs an Owner authorisation [23 §11]",
        "outstanding": "Ministry of Health terms of use; API access; Owner authorisation [03 §G; 23 §11]",
        "families": ("facility",), "evidence_kind": "facility_registry",
        "catalogue_refs": ("DS-INF-007",), "ingestion_permitted": False},
    "SRC-MOH-REGISTERS": {**_partner("NOT VERIFIED — Ministry of Health registers other than KMHFR",
                                     "NOT VERIFIED — other health facility registers; that any exists is unknown", ("facility",), evidence_kind="facility_registry",
                                     outstanding="NOT VERIFIED — identify the register; terms of use; Owner authorisation [23 §11]"),
                          "coverage": _NOT_IN_03, "geometry_types": _NOT_IN_03, "attributes_limitations": _NOT_IN_03},
    "SRC-MOE-REGISTERS": {**_partner("Ministry of Education [03 §G DS-INF-008]",
                                     "Official school register [03 §G DS-INF-008]", ("facility",), refs=("§G DS-INF-008",),
                                     evidence_kind="facility_registry",
                                     limits="Official register NOT VERIFIED (source unknown) [03 §G DS-INF-008]",
                                     outstanding="Identify the official register; terms of use; Owner authorisation [03 §G; 23 §11]"),
                          "acquisition_method": "NOT VERIFIED — no access route known [03 §G DS-INF-008]",
                          "acquisition_possible": "NOT VERIFIED — the official register is unknown [03 §G DS-INF-008]"},
    "SRC-MICROSOFT": {
        "provider": "Microsoft [03 §B DS-BLD-004, DS-BLD-005]",
        "dataset": "Building footprints (Global ML; Kenya / Nigeria) — NOT an infrastructure source [03 §B DS-BLD-004, DS-BLD-005]",
        "official_url": "https://github.com/microsoft/GlobalMLBuildingFootprints and https://github.com/microsoft/KenyaNigeriaBuildingFootprints (as recorded) [03 §B DS-BLD-004, DS-BLD-005]",
        "acquisition_method": "GitHub / Azure download as recorded [03 §B DS-BLD-004] — for buildings (M4), never for infrastructure",
        "acquisition_date": "NOT VERIFIED for M10 — the M4 building inventory's holdings are recorded under M4, not here [ADR-0008 D-1 note]",
        "version_source_date": "Irregular releases; Kenya imagery 2020–21 as recorded [03 §B DS-BLD-004, DS-BLD-005]",
        "licence": "ODbL as recorded in 03 (S); the acquired LICENSE file states CDLA-Permissive-2.0 — NOT VERIFIED [ADR-0008 D-1 note]",
        "permitted_uses": "NOT VERIFIED — a building-footprint licence is not a permission to derive or publish infrastructure [ADR-0008 D-1 note]",
        "attribution": _NV, "share_alike": "NOT VERIFIED — depends on which licence applies (ADR-0008)",
        "internal_storage_derivative_restrictions": "NOT VERIFIED (ADR-0008); D-1 admits footprints for identity only",
        "redistribution_public_display": "NOT VERIFIED — nothing derived may be published on the strength of D-1 [ADR-0008 D-1 note]",
        "coverage": "Global; Kenya 14,748,685 buildings as recorded (S) [03 §B DS-BLD-004, DS-BLD-005]",
        "geometry_types": "Polygon (vector footprints) as recorded [03 §B DS-BLD-004]",
        "crs": _NV,
        "attributes_limitations": "Buildings only: no road, bridge, dam, utility or facility class [03 §B DS-BLD-004]",
        "provenance_checksums": _CHK,
        "acquisition_possible": "NO for M10 — not an infrastructure record; its licence grants no infrastructure permission [ADR-0008 D-1 note]",
        "outstanding": "None for M10 (not a candidate infrastructure source); ADR-0008 for any other use [ADR-0008]",
        "families": (), "evidence_kind": "observed_feature_candidate",
        "catalogue_refs": ("DS-BLD-004", "DS-BLD-005"), "ingestion_permitted": False},
    "SRC-GOOGLE": {
        "provider": "Google [ADR-0008 D-1 note; 03 §B DS-BLD-002]",
        "dataset": "Google Maps / map services — NOT a source; Google Open Buildings is a building source (M4) [ADR-0008 D-1 note; 03 §B DS-BLD-002]",
        "official_url": "UNAVAILABLE — no Google infrastructure dataset is a candidate; map services are not scraped [ADR-0008 D-1 note]",
        "acquisition_method": "UNAVAILABLE — scraping Google Maps or bypassing a service's terms is not authorised [ADR-0008 D-1 note]",
        "acquisition_date": "UNAVAILABLE — never acquired, never to be scraped [ADR-0008 D-1 note]",
        "version_source_date": "UNAVAILABLE — not a source",
        "licence": "NOT VERIFIED — map-service terms not read; Open Buildings (buildings only) CC BY 4.0 or ODbL as recorded [03 §B DS-BLD-002]",
        "permitted_uses": "UNAVAILABLE — no use as an infrastructure source [ADR-0008 D-1 note]",
        "attribution": "UNAVAILABLE — not a source", "share_alike": "UNAVAILABLE — not a source",
        "internal_storage_derivative_restrictions": "UNAVAILABLE — nothing is stored",
        "redistribution_public_display": "UNAVAILABLE — nothing is displayed",
        "coverage": "UNAVAILABLE — not a source", "geometry_types": "UNAVAILABLE — not a source",
        "crs": "UNAVAILABLE — not a source", "attributes_limitations": "UNAVAILABLE — not a source",
        "provenance_checksums": "UNAVAILABLE — nothing is acquired",
        "acquisition_possible": "NO — no scraping; no Google infrastructure dataset is a candidate [ADR-0008 D-1 note]",
        "outstanding": "None — excluded by rule [ADR-0008 D-1 note]",
        "families": (), "evidence_kind": "observed_feature_candidate",
        "catalogue_refs": ("DS-BLD-002",), "ingestion_permitted": False},
}
# the pathways of a family (bridges: an observable-feature candidate AND an authorised register — 23 §4.1)
PATHWAYS = {fam: {kind: tuple(sid for sid, e in SOURCE_CATALOGUE.items() if fam in e["families"] and e["evidence_kind"] == kind)
                  for kind in EVIDENCE_KINDS} for fam in FAMILIES}
PATHWAYS = {fam: {k: v for k, v in p.items() if v} for fam, p in PATHWAYS.items()}

STATEMENT = ("Infrastructure coverage states. No real infrastructure dataset is acquired: a family without data is NOT "
             "'no infrastructure' — nothing is known. Sensitive infrastructure (06 §2 class C4) is never returned to a "
             "public reader. Positional accuracy is NOT VERIFIED (no independent reference sample).")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}\Z")
_SHA = re.compile(r"^[0-9a-f]{64}\Z")
_SOURCE_ID = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+)+\Z")
_RECORD_ID = re.compile(r"^[!-~]{1,200}\Z")
_COMPLETENESS = QUALITY_TARGETS["completeness_attributes"]
DATASET_FIELDS = ("source_id", "catalogue_ref", "source_version", "source_date", "licence", "licence_state", "agreement_ref",
                  "synthetic", "labels", "crs", "generator", "c4_public_disclosure", "c4_disclosure_decision_uid",
                  "evidence_kind")
RECORD_FIELDS = ("source_record_id", "family", "asset_type", "sensitivity_class", "sensitivity_basis", "county_iso",
                 "asset_class", "owner_operator", "source_date", "missing_metadata", "geometry", "synthetic",
                 "component_of", "same_as", "geometry_uncertainty_m", "source_attributes")


class ContractViolation(ValueError):
    """A dataset or record that does not meet the infrastructure contract — refused, nothing is registered."""


def must_be(family: str, asset_type: Optional[str]) -> Optional[str]:
    """The class a record of this family and type MUST carry (None: stated per record)."""
    rule = TYPE_RULES.get(asset_type or "")
    return rule["must_be"] if rule else FAMILIES[family]["must_be"]


def is_dam_internal(asset_type: Optional[str]) -> bool:
    return asset_type in DAM_INTERNAL_TYPES


def geometry_types(family: str, asset_type: Optional[str] = None) -> tuple:
    rule = TYPE_RULES.get(asset_type or "")
    return rule["geometry"] if rule else FAMILIES[family]["geometry"]


def bridge_subtype(family: str, asset_type: str) -> Optional[str]:
    return BRIDGE_SUBTYPES.get(asset_type) if family == "bridge" else None


def coverage_state(adr_state: str, family: str, *, refused: bool = False) -> str:
    """The eight-value coverage state of the API for an ADR-0009 state. Anything not understood is
    `invalid_inconsistent` (fail closed); a C4-only family that is held is `restricted` for a public reader."""
    if refused or adr_state in VALIDATED_STATES or adr_state not in STATE_ORDER:
        return "invalid_inconsistent"
    if adr_state == "acquisition_requested":
        return "not_acquired"
    if adr_state == "outdated":
        adr_state = "acquired"
    if adr_state in ("acquired", "processing", "processed_awaiting_qc") and FAMILIES[family]["must_be"] == "C4":
        return "restricted"
    return adr_state


def family_sources(family: str) -> list:
    """The candidate sources of a family, as the coverage answer lists them (no URL, no licence text: the summary)."""
    return [{"source": sid, "provider": e["provider"].split(" [")[0], "evidence_kind": e["evidence_kind"],
             "catalogue_refs": list(e["catalogue_refs"]), "acquisition_date": "NOT ACQUIRED",
             "acquisition_possible": e["acquisition_possible"].split(" [")[0], "outstanding": e["outstanding"].split(" [")[0],
             "ingestion_permitted": e["ingestion_permitted"]}
            for sid, e in SOURCE_CATALOGUE.items() if family in e["families"]]


def default_state(family: str, county_iso: str) -> dict:
    """The state of a family × county for which no coverage record exists (never a statement about the world): the
    most advanced state any of its catalogue sources supports — today `not_acquired` or `unavailable`."""
    if county_iso not in COUNTIES:
        raise KeyError(county_iso)
    spec = FAMILIES[family]
    entries = [(s, CATALOGUE[s]) for s in spec["sources"]]
    state = "not_acquired" if any(e["state"] == "not_acquired" for _s, e in entries) else "unavailable"
    pathways = PATHWAYS.get(family, {})
    explanation = (f"No {spec['title'].lower()} dataset is acquired for {COUNTIES[county_iso]}: "
                   + "; ".join(f"{kind.replace('_', ' ')} pathway ({', '.join(ids)}) not acquired" for kind, ids in pathways.items())
                   + ". A missing record is never 'no infrastructure'.")
    return {"state": state, "acquisition_status": _NO,
            "reason": "; ".join(f"{s}: {e['blocker']}" for s, e in entries),
            "external_dependency": "; ".join(f"{s}: {e['dependency']}" for s, e in entries),
            "catalogue_sources": [s for s, _e in entries], "explanation": explanation,
            "pathways": {k: list(v) for k, v in pathways.items()}}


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


def check_geometry(geometry, family: str, crs: str, asset_type: Optional[str] = None) -> None:
    """Structure, type for the family (and type), finite coordinates and — for EPSG:4326 — lon/lat ranges. Validity
    (self-intersection, ring closure) and the transformation are checked by PostGIS before anything is written."""
    if not isinstance(geometry, dict) or set(geometry) - {"type", "coordinates", "bbox"}:
        raise ContractViolation("geometry is a GeoJSON geometry without a CRS or foreign members: the CRS is the dataset's")
    allowed = geometry_types(family, asset_type)
    if geometry.get("type") not in allowed:
        raise ContractViolation(f"geometry type {geometry.get('type')!r}: a {family} is one of {list(allowed)}")
    pts = _positions(geometry)
    t = geometry["type"]
    if t in ("LineString",) and len(pts) < 2:
        raise ContractViolation("a line has at least two positions")
    if crs in ("EPSG:4326", "EPSG:4210") and any(not (-180 <= p[0] <= 180 and -90 <= p[1] <= 90) for p in pts):
        raise ContractViolation(f"coordinates are outside {crs} lon/lat ranges (axis order? another CRS?)")


def _is_uuid(v) -> bool:
    try:
        return isinstance(v, str) and str(_uuid.UUID(v)) == v.lower()
    except ValueError:
        return False


def check_dataset(d) -> None:
    """The dataset header: source identity, version, source date, licence state, synthetic flag, CRS, evidence kind,
    and — for public generalisation of C4 — the identifier of a VERIFIED Owner decision (never a text reference)."""
    def bad(msg):
        raise ContractViolation(f"dataset: {msg}")

    if not isinstance(d, dict):
        bad("is not an object")
    for key in ("source_id", "catalogue_ref", "source_version", "source_date", "licence", "licence_state", "synthetic",
                "labels", "crs", "c4_public_disclosure", "evidence_kind"):
        if d.get(key) is None or d.get(key) == "":
            bad(f"field {key!r} is missing")
    extra = sorted(set(d) - set(DATASET_FIELDS))
    if extra:
        bad(f"carries {extra}: an approval or authorisation is never a field of a bundle — public generalisation of C4 rests "
            f"on a VERIFIED Owner decision recorded in the database (c4_disclosure_decision_uid); only the fields of "
            f"{CONTRACT_VERSION} are accepted")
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
    if d["evidence_kind"] not in EVIDENCE_KINDS:
        bad(f"evidence_kind is one of {list(EVIDENCE_KINDS)}")
    if d["synthetic"]:
        if d["source_id"] not in SYNTHETIC_SOURCES or SYNTHETIC_LABEL not in d["labels"] or d["licence_state"] != "synthetic_no_licence":
            bad(f"a synthetic dataset names a synthetic source ({sorted(SYNTHETIC_SOURCES)}), carries the label "
                f"{SYNTHETIC_LABEL!r} and the licence state 'synthetic_no_licence'")
        fixed = SYNTHETIC_SOURCES[d["source_id"]]
        if fixed and d["evidence_kind"] != fixed:
            bad(f"the synthetic source {d['source_id']!r} simulates evidence kind {fixed!r} only")
        g = d.get("generator")
        if not isinstance(g, dict) or not g.get("tool") or not isinstance(g.get("seed"), int) or isinstance(g.get("seed"), bool):
            bad("a synthetic dataset records its generator (tool and seed)")
    else:
        if d["source_id"] in SYNTHETIC_SOURCES or SYNTHETIC_LABEL in d["labels"] or d.get("generator"):
            bad("a dataset that is not synthetic cannot name the synthetic source, label or a generator")
        if d["licence_state"] != "verified_permits_ingestion":
            bad(f"licence state {d['licence_state']!r} does not permit ingestion")
    if d["c4_public_disclosure"] not in C4_DISCLOSURES:
        bad(f"c4_public_disclosure is one of {list(C4_DISCLOSURES)}")
    if d["c4_public_disclosure"] == "generalised" and not _is_uuid(d.get("c4_disclosure_decision_uid")):
        bad("publishing generalised presence of C4 assets needs c4_disclosure_decision_uid — the identifier of a VERIFIED "
            "Owner decision recorded in the database (06 §4; the default is 'withheld'); a text reference is not proof")
    if d["c4_public_disclosure"] == "withheld" and d.get("c4_disclosure_decision_uid") is not None:
        bad("c4_disclosure_decision_uid is given only with c4_public_disclosure = 'generalised'")
    ok, why = ingestion_permitted(d)
    if not ok:
        bad(why)


def _check_ref(v, what: str, bad) -> None:
    if not isinstance(v, dict) or set(v) != {"source_id", "source_record_id"} \
            or not _SOURCE_ID.match(str(v.get("source_id"))) or not _RECORD_ID.match(str(v.get("source_record_id") or "")):
        bad(f"{what} is {{source_id, source_record_id}} of a source record")


def check_record(r, dataset: dict) -> None:
    """Raises ContractViolation naming the first rule a record breaks."""
    def bad(msg):
        raise ContractViolation(f"record {r.get('source_record_id') if isinstance(r, dict) else None!r}: {msg}")

    if not isinstance(r, dict):
        raise ContractViolation("a record is not an object")
    if not _RECORD_ID.match(str(r.get("source_record_id") or "")):
        bad("no source lineage: source_record_id (the record's identifier in its source) is mandatory")
    cls = r.get("sensitivity_class")
    if cls is None or cls == "":
        bad("sensitivity_class is mandatory (06 §2: C0 or C4) — there is no default")
    if cls in REFUSED_CLASSES:
        bad(f"sensitivity class {cls} is refused for an asset record: {REFUSED_CLASSES[cls]}")
    if cls not in SENSITIVITY:
        bad(f"sensitivity class {cls!r} is not a class of 06 §2 for an asset record (C0 or C4)")
    if len(str(r.get("sensitivity_basis") or "").strip()) < 3:
        bad("sensitivity_basis (who or what assigned the class) is mandatory")
    fam = FAMILIES.get(r.get("family"))
    if fam is None:
        bad(f"family {r.get('family')!r} is not one of {sorted(FAMILIES)}")
    if r.get("asset_type") not in fam["types"]:
        bad(f"asset_type {r.get('asset_type')!r} is not a {r['family']} type ({list(fam['types'])})")
    required = must_be(r["family"], r["asset_type"])
    if required and cls != required:
        if is_dam_internal(r["asset_type"]):
            bad(f"a dam-internal component ({r['asset_type']}) is C4 (06 §2 'dam internals'): class {cls} is refused")
        bad(f"a {r['family']} asset is {required} (04 §2; 06 §2): class {cls} is refused")
    if is_dam_internal(r["asset_type"]):
        if r.get("component_of") is None:
            bad("a dam-internal component names the ONE physical dam it belongs to (component_of)")
        if not isinstance(r["component_of"], dict) or set(r["component_of"]) != {"source_record_id"} \
                or not _RECORD_ID.match(str(r["component_of"].get("source_record_id") or "")):
            bad("component_of is {source_record_id} of the physical dam in the same source")
        if r["component_of"]["source_record_id"] == r["source_record_id"]:
            bad("a component is not its own dam")
    elif r.get("component_of") is not None:
        bad("only a dam-internal component names a component_of")
    if r.get("county_iso") not in COUNTIES:
        bad(f"county {r.get('county_iso')!r} is not a county of this twin ({sorted(COUNTIES)})")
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
    if r.get("geometry") is None:
        bad("geometry is mandatory")
    try:
        check_geometry(r["geometry"], r["family"], dataset["crs"], r["asset_type"])
    except ContractViolation as exc:
        bad(str(exc))
    if "synthetic" in r and r["synthetic"] is not dataset["synthetic"]:
        bad("the synthetic flag of a record is its dataset's")
    # ---- reconciliation inputs: a cross-reference the record itself declares, uncertainty, verbatim attributes -------
    same = r.get("same_as")
    if same is not None:
        if not isinstance(same, list) or not 1 <= len(same) <= 10:
            bad("same_as is a list of 1 to 10 cross-references")
        for ref in same:
            _check_ref(ref, "a same_as entry", bad)
            if ref["source_id"] == dataset["source_id"]:
                bad("same_as names a record of ANOTHER source: a record of the same source is matched by its own identifier")
    u = r.get("geometry_uncertainty_m")
    if u is not None and not (_finite(u) and u >= 0):
        bad("geometry_uncertainty_m is a non-negative number of metres stated by the source (or absent: NOT VERIFIED)")
    attrs = r.get("source_attributes")
    if attrs is not None:
        if not isinstance(attrs, dict) or len(attrs) > 50 or any(not isinstance(k, str) or not 1 <= len(k) <= 64 for k in attrs) \
                or any(not (v is None or isinstance(v, (bool, int, float)) or (isinstance(v, str) and len(v) <= 300))
                       for v in attrs.values()):
            bad("source_attributes is an object of at most 50 scalar attributes, kept verbatim")
    extra = sorted(set(r) - set(RECORD_FIELDS))
    if extra:
        bad(f"carries {extra}: only the fields of {CONTRACT_VERSION} are registered")


def check_components(records: list) -> None:
    """Across a bundle: a component's dam, when it is in the same bundle, is a physical dam of the same county. (A
    dam registered earlier from the same source is resolved by the ingestion against the database.)"""
    by_id = {r["source_record_id"]: r for r in records}
    for r in records:
        if not is_dam_internal(r.get("asset_type")):
            continue
        parent = by_id.get(r["component_of"]["source_record_id"])
        if parent is None:
            continue
        if parent["family"] != "dam_reservoir" or parent["asset_type"] not in DAM_PHYSICAL_TYPES:
            raise ContractViolation(f"record {r['source_record_id']!r}: component_of names {parent['source_record_id']!r}, which is "
                                    f"not a physical dam ({list(DAM_PHYSICAL_TYPES)})")
        if parent["county_iso"] != r["county_iso"]:
            raise ContractViolation(f"record {r['source_record_id']!r}: a component is reported under the county of its dam")


def disclosure(sensitivity_class: Optional[str]) -> dict:
    """What a PUBLIC reader is given of a record of a class. Anything but C0 — including an unknown or missing class —
    is nothing."""
    if sensitivity_class == "C0":
        return {"attributes": "disclosed", "operator": "disclosed", "geometry": "exact", "export": "paged"}
    return {"attributes": "withheld", "operator": "withheld", "geometry": "withheld_or_generalised_cell", "export": "refused"}
