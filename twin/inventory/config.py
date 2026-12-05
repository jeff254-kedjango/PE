"""Static configuration of the M4 inventory: target counties, the source registry (identity, catalogue
reference and licence record of each source) and the processing parameters.

Every threshold here is PROVISIONAL (05 §6 / 04 §3.3–§4) unless marked PROPOSED, which means the
project documents are silent and the value is this implementation's proposal, not an approved one.
All of them are part of the run configuration, hashed into `processing_run_id`.
"""
from __future__ import annotations

import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

STORAGE_CRS = "EPSG:4326"     # ADR-0002: storage and exchange
METRIC_CRS = "EPSG:32737"     # ADR-0002: planar measurement, matching

# Operational county identifiers come from geoBoundaries (ADR-0012 owner decision, M3).
COUNTIES = {
    "nairobi": {"name": "Nairobi", "iso": "KE-30", "codab_pcode": "KE047"},
    "nakuru": {"name": "Nakuru", "iso": "KE-31", "codab_pcode": "KE032"},
    "mombasa": {"name": "Mombasa", "iso": "KE-28", "codab_pcode": "KE001"},
}

LICENSING_STATE = {
    # ADR-0008 states. No owner authorisation is recorded for the M4 sources (the M3 authorisation
    # covered the M3 sources only), and no legal review has happened: nothing here is a clearance.
    "internal_use": "not_recorded_for_m4_sources",
    "distribution_clearance": "pending_legal_review",
    "legal_review": "pending",
}

SOURCES = {
    "google": {
        "source_key": "google",
        "id_prefix": "gob",
        "source_id": "footprints.google_open_buildings",
        "catalogue_ref": "DS-BLD-002",
        "name": "Google Open Buildings V3 polygons (S2 level-4 CSV shards)",
        "provider": "Google Research",
        "source_release": "v3",
        "source_crs": "EPSG:4326 (WGS 84 lon/lat WKT, per provider documentation)",
        "native_id_kind": "full_plus_code (NOT unique within the release — never a key by itself)",
        "confidence_kind": "source_model_confidence (provider ML score, 0.65–1.0; not a probability of existence)",
        "observed_range": "UNKNOWN (imagery dates are not in the acquired files)",
        "licence_id": "licence:google_open_buildings_v3",
        "licence_statement": "CC BY 4.0 or ODbL 1.0 at the user's choice — provider statement as recorded in 03 "
                             "(DS-BLD-002, evidence grade S); the licence text is NOT in the acquisition directory",
        "licence_evidence_files": [],
        "share_alike": "only if the ODbL option is chosen",
        "attribution": "Google Open Buildings (W. Sirko et al. 2021)",
    },
    "microsoft": {
        "source_key": "microsoft",
        "id_prefix": "msb",
        "source_id": "footprints.microsoft_global_ml_buildings",
        "catalogue_ref": "DS-BLD-004",
        "name": "Microsoft Global ML Building Footprints (GeoJSON-lines in .csv.gz parts)",
        "provider": "Microsoft",
        "source_release": "UNKNOWN",   # replaced by the release found in the acquisition manifest / links file
        "source_crs": "EPSG:4326 (GeoJSON, RFC 7946 lon/lat)",
        "native_id_kind": "none (the files carry no feature identifier)",
        "confidence_kind": "none in the acquired files (properties.confidence is null)",
        "observed_range": "UNKNOWN (imagery dates are not in the acquired files)",
        "licence_id": "licence:microsoft_global_ml_buildings",
        "licence_statement": "acquired microsoft/LICENSE states: 'licensed by Microsoft under CLDA Permissive 2.0' "
                             "[sic — presumably CDLA-Permissive-2.0]; 03 (DS-BLD-004) recorded ODbL with a possible "
                             "change as NOT VERIFIED. The origin URL of the LICENSE file is not in the manifest",
        "licence_evidence_files": ["microsoft/LICENSE"],
        "share_alike": "none stated in the acquired LICENSE file; ODbL would apply if the older terms govern",
        "attribution": "Microsoft Global ML Building Footprints",
    },
    "osm": {
        "source_key": "osm",
        "id_prefix": "osm",
        "source_id": "footprints.osm",
        "catalogue_ref": "DS-BLD-006",
        "name": "OpenStreetMap buildings (Kenya PBF extract)",
        "provider": "OpenStreetMap contributors",
        "source_release": "UNKNOWN",   # replaced by the replication timestamp read from the PBF header
        "source_crs": "EPSG:4326 (OSM node lon/lat, WGS 84)",
        "native_id_kind": "osm element (way/<id> or relation/<id>)",
        "confidence_kind": "none (volunteered data carries no confidence)",
        "observed_range": "UNKNOWN (per-element timestamps are not read; the extract timestamp bounds them above)",
        "licence_id": "licence:osm_odbl",
        "licence_statement": "ODbL 1.0 (03 DS-BLD-006, evidence grade S); no licence file is in the acquisition directory",
        "licence_evidence_files": [],
        "share_alike": "YES — ODbL share-alike; whether derived matches/candidates form a derivative database is "
                       "OPEN (Q-08, ADR-0008)",
        "attribution": "© OpenStreetMap contributors",
    },
    # 1.3.0 — the third source category of Owner decision D-1 (approved 4 December 2026): building documents and
    # footprint information HELD BY THE PROJECT. Optional: it is ingested only when a run selects it (RunConfig.sources)
    # and the acquisition manifest lists files with source = "project". A run that does not select it is unchanged —
    # same rows, same processing_run_id.
    "project": {
        "source_key": "project",
        "id_prefix": "prj",
        "source_id": "footprints.project_held",
        "catalogue_ref": "NOT APPLICABLE",
        "name": "Project-held building documents and footprint information (GeoJSON-lines, one Feature per line)",
        "provider": "Weespas PE (held by the project; the originator of each document is recorded in the acquisition manifest)",
        "source_release": "UNKNOWN",   # replaced by the `source_release` the acquisition manifest states for the files
        "source_crs": "EPSG:4326 (GeoJSON, RFC 7946 lon/lat)",
        "native_id_kind": "none (records are addressed by file and line)",
        "confidence_kind": "none unless properties.confidence is given by the document",
        "observed_range": "UNKNOWN (stated per document, if at all)",
        "licence_id": "licence:project_held",
        "licence_statement": "per document, as recorded in the acquisition manifest; NOT VERIFIED. A document whose terms "
                             "forbid keeping its geometry is not placed in the acquisition",
        "licence_evidence_files": [],
        "share_alike": "per document",
        "attribution": "per document",
    },
}

BOUNDARY_SOURCE = {
    "source_id": "boundaries.geoboundaries_ken_adm1",
    "catalogue_ref": "DS-ADM-001",
    "legal_status": "derived",        # 04 §7: official / de facto / derived — NOT an official survey boundary
    "licence_id": "licence:geoboundaries_ken_adm1",
    "licence_statement": "'Public Domain' as declared by the aggregator's metadata (licensor not established; 03 §M3)",
}
CROSSCHECK_BOUNDARY_SOURCE = {
    "source_id": "boundaries.ocha_codab_ken",
    "catalogue_ref": "DS-ADM-002",
    "legal_status": "derived",
    "licence_id": "licence:ocha_codab_ken",
    "licence_statement": "CC BY-IGO as recorded in the M3 source metadata",
}


@dataclass(frozen=True)
class Params:
    # ---- geometry (04 §4) ----
    min_area_m2: float = 4.0                 # PROVISIONAL (04 §4)
    coord_grid_deg: float = 1e-7             # 04 §4: coordinates rounded to 1e-7°
    large_area_m2: float = 50_000.0          # PROPOSED: QA flag only, never an exclusion
    bbox_margin_deg: float = 0.02            # prefilter margin around the processing-extent bbox (~2.2 km)
    piece_grid_deg: float = 0.02             # county extent is cut into grid pieces for the exact test
    # ---- matching (04 §3.3) ----
    match_iou: float = 0.5                   # PROVISIONAL rule baseline: IoU ≥ 0.5 …
    match_centroid_m: float = 3.0            # … and centroid ≤ 3 m → c = 0.9
    band_likely_same: float = 0.85           # PROVISIONAL 'auto-merge' band (M4 never merges; see matching.py)
    band_review: float = 0.5                 # PROVISIONAL review band lower bound
    containment_overlap: float = 0.5         # PROPOSED: overlap-of-smaller that counts as 'covers'
    partial_iou: float = 0.2                 # PROPOSED: lower bound of the 'partial overlap' rule
    conflict_hausdorff_m: float = 5.0        # PROPOSED: material shape conflict (equals the 05 §6.1 P90 offset)
    representative_priority: tuple = ("google", "microsoft", "osm")   # PROPOSED (licence-driven, not a quality claim)
    # ---- shared-origin diagnostic (no project document defines it; review safeguard only) ----
    shared_origin_min_iou: float = 0.98          # PROPOSED: cross-source IoU at or above which a pair is 'near-identical'
    shared_origin_max_hausdorff_m: float = 0.5   # PROPOSED: … and boundary Hausdorff distance at or below this (m)
    # ---- sampling frame (05 §6.1 names the strata but does not define them) ----
    stratum_urban_min_per_cell: int = 100    # PROPOSED: candidates per H3 res-9 cell (≈ 0.105 km²)
    stratum_peri_urban_min_per_cell: int = 10
    # ---- H3 (ADR-0002 / 02 §4.3) ----
    h3_partition_res: int = 5
    h3_coverage_res: int = 9
    h3_match_res: int = 12

    def as_dict(self) -> dict:
        d = asdict(self)
        d["representative_priority"] = list(self.representative_priority)
        return d


@dataclass(frozen=True)
class RunConfig:
    raw_root: Path
    out_root: Path
    sources: tuple = ("google", "microsoft", "osm")
    crosscheck_boundary: Path | None = None
    params: Params = field(default_factory=Params)
    memory_limit: str = "3GB"
    threads: int = 4
    keep_work: bool = False


def default_raw_root() -> Path:
    return Path(os.environ.get("PE_M4_DATA_ROOT", Path.home() / ".local/share/pe-m4-building-inventory"))


def default_crosscheck_boundary() -> Path | None:
    """OCHA COD-AB ADM1 acquired for M3 (ADR-0012: the processing extent is the union of sources)."""
    root = Path(os.environ.get("PE_M3_DATA_ROOT", Path.home() / ".local/share/pe-m3-inputs"))
    p = root / "boundaries/ocha_codab/ken_admin_boundaries.geojson.zip"
    return p if p.is_file() else None
