"""M11 Core in the twin API: geometric urban measurements — sunlight and shadow, building separation, building-to-parcel-
boundary distance, ward indicators and the privacy / overlooking evidence gate (twin/urban; docs 25).

    GET /v1/urban/status       what this database holds for each M11 analysis and the quality that can result
    GET /v1/urban/sun          solar position at a point and instant (NOAA / Meeus ephemeris)
    GET /v1/urban/shadow       shadows of the building prisms in a bbox at an instant
    GET /v1/urban/sunlight     direct-sun hours at a ground point over one day
    GET /v1/urban/separation   minimum distances between building footprints in a bbox
    GET /v1/urban/setbacks     building-to-parcel-boundary distances (genuine, authorised parcels only)
    GET /v1/urban/wards        indicators per admitted ward (county level only where only counties exist)
    GET /v1/urban/privacy      the overlooking evidence gate of one building — data-blocked without field / BIM evidence

Every answer carries the envelope of twin/urban/contract.py: measurement_kind "geometric", legal_status "not a
statutory/legal determination", the quality (verified / indicative / not_verified / data_blocked / unavailable), the
inputs with provenance and the σ / RMSE used, and the reason for every downgrade. Missing inputs are answered with
data_blocked / unavailable — never with silence, never with zero, never with a nominal height.

Bounded: a bbox is limited like every spatial read of this API (TWIN_API_MAX_BBOX_KM2); an analysis over more building
footprints than M11_MAX_BUILDINGS is refused (413) rather than computed on a truncated set. Every route needs the
Weespas session (auth.authenticate) and reads with the read credential in a read-only transaction.

Input source (`source=`, default `twin`, unchanged behaviour): `twin` reads building assets from this database;
`m6_candidates` reads the COMPLETE M4 candidate geometry from the LEAF tiles of the M6 output this server is configured
with (TWIN_TILES3D_ROOT; twin/urban/candidates.py) — read-only, only the tiles whose region meets the bbox, every file
checked against the tileset manifest, the same bbox and footprint limits. Every answer names its input source in
`input_source` (for the M6 source: tileset manifest SHA-256, build report, M4 execution id, D-4 internal-only note).
An M6 candidate is identified by its candidate_id (`id_kind: candidate_id`) — never presented as a wsp_id — and is
usable for geometry: its results are `not_verified` (identity), never discarded. An M6 output that the identity
registry has made stale is refused (503 content_stale), as /v1/3d refuses it. Parcels (setbacks) are always read from
this database. The terrain output (TWIN_TERRAIN_ROOT) is used as a SURFACE model only (`surface`: DSM elevation at a
point, `dsm_not_dtm`, never bare earth).
"""
from __future__ import annotations

import datetime as dt
import json
import math
from typing import Optional

from fastapi import Depends, Query

import threading

from PE.twin.identity import keys as K
from PE.twin.urban import analysis as A
from PE.twin.urban import candidates as M6
from PE.twin.urban import contract as C
from PE.twin.urban import surface as SF

from .auth import Principal, authenticate
from .errors import ApiError

M11_MAX_BUILDINGS = 1000
SUNLIGHT_RADIUS_M = 250.0
SEPARATION_MAX_DISTANCE_M = 50.0
SOURCE_TWIN, SOURCE_M6 = "twin", M6.SOURCE
SOURCE_PATTERN = r"^(twin|m6_candidates)$"
CANDIDATE_ID_PATTERN = r"^[A-Za-z0-9_.:+-]{1,100}$"
TWIN_INPUT = {"source": SOURCE_TWIN, "note": "building assets of this twin database (asset / asset_geometry_version, "
                                             "identity_admission, attribute_assertion, provenance.quality)"}

_BUILDING_COLS = """a.wsp_id, a.origin_class::text, ST_AsGeoJSON(v.geom, 8)::text,
       pr.provenance_uid::text, pr.source_id, pr.layer, pr.origin_class::text, COALESCE(pr.rests_on_simulation, false),
       pr.review_state, pr.quality, adm.evidence_class, h.value, h.unit, h.origin_class::text, h.evidence_state, h.n,
       h.recorded_at, hp.source_id, COALESCE(hp.rests_on_simulation, false), a.kind"""
_BUILDING_FROM = """FROM asset_geometry_version v
  JOIN asset a ON a.asset_uid = v.asset_uid
  LEFT JOIN provenance pr ON pr.provenance_uid = v.provenance_uid
  LEFT JOIN LATERAL (SELECT r.evidence_class FROM identity_admission ia JOIN m4_run r ON r.run_no = ia.run_no
                      WHERE ia.asset_uid = a.asset_uid) adm ON true
  LEFT JOIN LATERAL (SELECT x.value, x.unit, x.origin_class, x.evidence_state, x.recorded_at, x.provenance_uid,
                            count(*) OVER () AS n
                       FROM attribute_assertion x
                      WHERE x.asset_uid = a.asset_uid AND x.attribute = 'height_m' AND x.superseded_at IS NULL
                        AND x.evidence_state <> ALL (%(refused)s)
                      ORDER BY x.recorded_at DESC, x.assertion_uid LIMIT 1) h ON true
  LEFT JOIN provenance hp ON hp.provenance_uid = h.provenance_uid"""
_IN_BBOX = """v.geom && ST_MakeEnvelope(%(w)s, %(s)s, %(e)s, %(n)s, 4326)
   AND ST_Intersects(v.geom, ST_MakeEnvelope(%(w)s, %(s)s, %(e)s, %(n)s, 4326))"""
_NEAR = """v.geom && ST_Envelope(ST_Buffer(ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326)::geography, %(r)s * 1.1 + 1)::geometry)
   AND ST_DWithin(v.geom::geography, ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326)::geography, %(r)s)"""
_BUILDINGS_SQL = f"""SELECT {_BUILDING_COLS} {_BUILDING_FROM}
 WHERE v.superseded_at IS NULL AND a.kind = %(kind)s AND a.status = 'active' AND {{spatial}}
   AND GeometryType(v.geom) IN ('POLYGON', 'MULTIPOLYGON')
 ORDER BY a.wsp_id LIMIT %(limit)s"""   # nosec B608  # constants of this module only; request values are bound parameters
_PARCEL_EXTRA = "AND EXISTS (SELECT 1 FROM asset_registration g WHERE g.asset_uid = a.asset_uid AND g.access_class = 'public')"


def _num(v) -> Optional[float]:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v)) else None


def _height(value, unit, origin, state, n, recorded_at, source, h_sim) -> Optional[dict]:
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        value = {"value_m": value}
    if not isinstance(value, dict) or unit != "m":
        return {"value_m": None, "note": "height assertion not in metres / not readable"}
    return {"value_m": _num(value.get("value_m")), "sigma_m": _num(value.get("sigma_m")),
            "height_kind": value.get("height_kind") if isinstance(value.get("height_kind"), str) else None,
            "method": value.get("method") if isinstance(value.get("method"), str) else None,
            "vertical_reference": value.get("vertical_reference") if isinstance(value.get("vertical_reference"), str) else None,
            "roof_geometry": value.get("roof_geometry") if isinstance(value.get("roof_geometry"), str) else None,
            "origin_class": origin, "evidence_state": state, "conflicting": (n or 0) > 1, "source": source,
            "recorded_at": recorded_at.isoformat() if recorded_at else None, "synthetic": bool(h_sim or origin == "simulated")}


def _record(r) -> dict:
    (wsp, a_origin, geom, pv_uid, src, layer, pv_origin, sim, review, quality, ev_class, h_val, h_unit, h_origin, h_state,
     h_n, h_at, h_src, h_sim, kind) = r
    height = _height(h_val, h_unit, h_origin, h_state, h_n, h_at, h_src, h_sim)
    synthetic = (a_origin == "simulated" or bool(sim) or ev_class == "artificial_test_fixture"
                 or bool(height and height.get("synthetic")))
    admitted = ev_class == "real_data"
    status = "synthetic" if synthetic else ("admitted" if admitted else "not_admitted")
    if kind == "parcel":
        admitted, status = (not synthetic), ("synthetic" if synthetic else "registered_parcel")
    q = quality if isinstance(quality, dict) else {}
    rmse, basis = _num(q.get("positional_rmse_m")), q.get("positional_rmse_basis")
    return {"id": wsp, "geometry": json.loads(geom),
            "identity": {"status": status, "admitted": admitted, "synthetic": synthetic, "evidence_class": ev_class},
            "height": height, "positional": {"rmse_m": rmse, "basis": basis if isinstance(basis, str) and basis.strip() else None},
            "provenance": ({"provenance_uid": pv_uid, "source_id": src, "layer": layer, "origin_class": pv_origin,
                            "rests_on_simulation": bool(sim), "review_state": review} if pv_uid else "PROVENANCE MISSING")}


def _read(cur, spatial: str, params: dict, *, kind: str = "building", extra: str = "") -> list:
    sql = _BUILDINGS_SQL.format(spatial=spatial + (" " + extra if extra else ""))
    cur.execute(sql, {**params, "kind": kind, "refused": list(C.REFUSED_EVIDENCE_STATES), "limit": M11_MAX_BUILDINGS + 1})
    rows = cur.fetchall()
    if len(rows) > M11_MAX_BUILDINGS:
        raise ApiError(413, "query_too_large", f"more than {M11_MAX_BUILDINGS} {kind} footprints in the area: narrow it — "
                       "an M11 analysis is never computed on a truncated set", details={"max_buildings": M11_MAX_BUILDINGS})
    return [_record(r) for r in rows]


def _instant(at: str) -> dt.datetime:
    try:
        when = dt.datetime.fromisoformat(at.replace("Z", "+00:00"))
    except ValueError:
        raise ApiError(422, "invalid_input", "`at` is an ISO 8601 instant with a UTC offset, e.g. 2026-06-21T09:00:00Z") from None
    if when.tzinfo is None:
        raise ApiError(422, "invalid_input", "`at` needs a UTC offset (Z or ±hh:mm): a local time is not guessed")
    if not (1800 <= when.astimezone(dt.timezone.utc).year <= 2100):
        raise ApiError(422, "invalid_input", "`at` must lie between the years 1800 and 2100 (the ephemeris' stated domain)")
    return when


def _day(date: str) -> dt.date:
    try:
        d = dt.date.fromisoformat(date)
    except ValueError:
        raise ApiError(422, "invalid_input", "`date` is an ISO 8601 date, e.g. 2026-06-21") from None
    if not (1800 <= d.year <= 2100):
        raise ApiError(422, "invalid_input", "`date` must lie between the years 1800 and 2100")
    return d


def _bbox_params(vals) -> dict:
    return dict(zip("wsen", vals))


def _shadow_union(cur, result: dict) -> None:
    """The drawn shadow outline per building: the union of its sweep parts, computed by PostGIS (read-only)."""
    for f in result["features"]:
        parts = f.pop("shadow_parts", None)
        f["shadow_geometry"] = None
        if not parts:
            continue
        polys = [{"type": "Polygon", "coordinates": [ring]} for group in parts for ring in group]
        cur.execute("""SELECT ST_AsGeoJSON(ST_UnaryUnion(ST_Collect(ST_CollectionExtract(ST_MakeValid(ST_SetSRID(ST_GeomFromGeoJSON(g), 4326)), 3))), 8)
                         FROM unnest(%s::text[]) AS g""", ([json.dumps(p) for p in polys],))
        out = cur.fetchone()[0]
        f["shadow_geometry"] = json.loads(out) if out else None


# ---- status / readiness --------------------------------------------------------------------------------------------
_STATUS_SQL = """
SELECT
  (SELECT count(*) FROM asset WHERE kind = 'building' AND status = 'active'),
  (SELECT count(*) FROM asset a JOIN identity_admission ia ON ia.asset_uid = a.asset_uid JOIN m4_run r ON r.run_no = ia.run_no
    WHERE a.kind = 'building' AND a.status = 'active' AND r.evidence_class = 'real_data' AND a.origin_class <> 'simulated'),
  (SELECT count(*) FROM attribute_assertion x JOIN asset a ON a.asset_uid = x.asset_uid
    WHERE a.kind = 'building' AND x.attribute = 'height_m' AND x.superseded_at IS NULL AND x.evidence_state <> ALL (%(refused)s)),
  (SELECT count(*) FROM attribute_assertion x JOIN asset a ON a.asset_uid = x.asset_uid
    WHERE a.kind = 'building' AND x.attribute = 'height_m' AND x.superseded_at IS NULL AND x.evidence_state <> ALL (%(refused)s)
      AND jsonb_typeof(x.value) = 'object' AND jsonb_typeof(x.value -> 'sigma_m') = 'number'
      AND (x.value ->> 'sigma_m')::double precision <= %(sigma)s),
  (SELECT count(*) FROM asset_geometry_version v JOIN asset a ON a.asset_uid = v.asset_uid JOIN provenance pr ON pr.provenance_uid = v.provenance_uid
    WHERE v.superseded_at IS NULL AND a.kind = 'building' AND jsonb_typeof(pr.quality -> 'positional_rmse_m') = 'number'
      AND COALESCE(pr.quality ->> 'positional_rmse_basis', '') <> ''),
  (SELECT count(*) FROM asset a JOIN asset_registration g ON g.asset_uid = a.asset_uid WHERE a.kind = 'parcel' AND a.status = 'active'
      AND g.access_class = 'public'),
  (SELECT count(*) FROM attribute_assertion x WHERE x.attribute = ANY (%(privacy)s) AND x.superseded_at IS NULL
      AND x.evidence_state = 'professionally_verified')"""


def _admin_units(cur) -> dict:
    cur.execute("""SELECT u.level, count(*) FILTER (WHERE b.legal_status <> 'test_fixture' AND NOT COALESCE(pr.rests_on_simulation, false)),
                          count(*) FILTER (WHERE b.legal_status = 'test_fixture' OR COALESCE(pr.rests_on_simulation, false))
                     FROM admin_unit u
                     JOIN LATERAL (SELECT * FROM admin_boundary_version x WHERE x.admin_unit_uid = u.admin_unit_uid
                                    ORDER BY x.version DESC LIMIT 1) b ON true
                     LEFT JOIN provenance pr ON pr.provenance_uid = b.provenance_uid
                    WHERE u.level IN ('county', 'ward') GROUP BY 1""")
    out = {"county": {"genuine": 0, "test_fixture": 0}, "ward": {"genuine": 0, "test_fixture": 0}}
    for level, genuine, fixture in cur.fetchall():
        out[level] = {"genuine": genuine, "test_fixture": fixture}
    return out


def status(cur) -> dict:
    cur.execute(_STATUS_SQL, {"refused": list(C.REFUSED_EVIDENCE_STATES), "sigma": C.HEIGHT_SIGMA_MAX_M,
                              "privacy": list(C.PRIVACY_ATTRIBUTES)})
    (buildings, admitted, heights, heights_gated, rmse, parcels, privacy) = cur.fetchone()
    units = _admin_units(cur)

    def ready(blocked_if: bool, reason: str, best: str) -> dict:
        return {"best_possible_quality": C.DATA_BLOCKED if blocked_if else best,
                "reason": reason if blocked_if else None}

    terrain_best = C.INDICATIVE if C.TERRAIN_AVAILABLE != C.TERRAIN_DTM else C.VERIFIED
    # each analysis is limited only by ITS inputs: shadow / sunlight need a height; separation needs footprints;
    # identity decides verified vs not_verified, never whether a value exists
    id_best = C.NOT_VERIFIED if admitted == 0 else C.VERIFIED
    shadow_best = C.worst(terrain_best, id_best)
    return {
        "inputs": {"active_building_assets": buildings, "admitted_real_buildings": admitted,
                   "current_height_assertions": heights, "height_assertions_meeting_sigma_gate": heights_gated,
                   "geometries_with_positional_rmse": rmse, "registered_public_parcels": parcels,
                   "privacy_evidence_assertions": privacy, "admin_units": units,
                   "terrain": {"kind": C.TERRAIN_AVAILABLE, "note": C.TERRAIN_NOTES[C.TERRAIN_AVAILABLE]}},
        "input_source": TWIN_INPUT,
        "analyses": {
            "sun": {"best_possible_quality": C.VERIFIED, "reason": None},
            "shadow": ready(heights == 0, "no building height assertion is held (a nominal height is never used)",
                            shadow_best),
            "sunlight": ready(heights == 0, "as shadow: casters need asserted heights", shadow_best),
            "separation": ready(buildings < 2, "fewer than two building footprints are held",
                                C.worst(C.VERIFIED if rmse else C.INDICATIVE, id_best)),
            "setbacks": ready(parcels == 0, "no genuine, authorised parcel boundary is held", C.INDICATIVE),
            "wards": {"best_possible_quality": C.INDICATIVE if units["ward"]["genuine"] else C.UNAVAILABLE,
                      "reason": None if units["ward"]["genuine"] else (
                          "no admitted ward boundary" + ("; county level only" if units["county"]["genuine"] else
                                                         "; no admitted county boundary either"))},
            "privacy": ready(privacy == 0, "no window/opening and floor-level evidence from field survey or BIM",
                             C.NOT_VERIFIED),
        },
        "gates": {"height_sigma_max_m": C.HEIGHT_SIGMA_MAX_M, "positional_rmse_max_m": C.POSITIONAL_RMSE_MAX_M,
                  "status": C.GATE_STATUS},
        "measurement_kind": C.MEASUREMENT_KIND, "legal_status": C.LEGAL_STATUS, "legal_note": C.LEGAL_NOTE,
        "lod": C.LOD, "lod_note": C.LOD_NOTE, "qualities": list(C.QUALITIES), "contract": C.CONTRACT_VERSION}


def status_candidates(cur, src: "M6.CandidateTiles", surface: "Optional[SF.Surface]") -> dict:
    """What the M6 candidate source holds for each analysis (manifest counts; parcels and privacy evidence from this
    database), and the best quality each analysis can reach with it."""
    cur.execute(_STATUS_SQL, {"refused": list(C.REFUSED_EVIDENCE_STATES), "sigma": C.HEIGHT_SIGMA_MAX_M,
                              "privacy": list(C.PRIVACY_ATTRIBUTES)})
    (_b, _a, _h, _hg, _r, parcels, _p) = cur.fetchone()
    units = _admin_units(cur)
    inv = src.inventory()
    total = sum(c["candidates"] or 0 for c in inv.values())
    heights = sum(c["source_reported_heights"] for c in inv.values())

    def ready(blocked_if: bool, reason: str, best: str) -> dict:
        return {"best_possible_quality": C.DATA_BLOCKED if blocked_if else best, "reason": reason if blocked_if else None}

    return {
        "inputs": {"m6_candidates": total, "by_county": inv, "admitted_real_buildings": 0,
                   "source_reported_heights": heights, "height_assertions_meeting_sigma_gate": 0,
                   "geometries_with_positional_rmse": 0, "registered_public_parcels": parcels,
                   "privacy_evidence_assertions_for_candidates": 0, "admin_units": units,
                   "terrain": {"kind": C.TERRAIN_AVAILABLE, "note": C.TERRAIN_NOTES[C.TERRAIN_AVAILABLE],
                               "surface_model_configured": surface is not None}},
        "input_source": src.provenance(),
        "analyses": {
            "sun": {"best_possible_quality": C.VERIFIED, "reason": None},
            "shadow": {**ready(heights == 0, "no source-reported height in the M6 output", C.NOT_VERIFIED),
                       "note": "per building: a source-reported height → height indicative (no σ), identity not_verified; "
                               "a nominal drawing height → that building data_blocked only"},
            "sunlight": {**ready(heights == 0, "no source-reported height in the M6 output", C.NOT_VERIFIED),
                         "note": C.UNKNOWN_HEIGHT_RULE},
            "separation": ready(total < 2, "fewer than two candidates", C.NOT_VERIFIED),
            "setbacks": ready(parcels == 0, "no genuine, authorised parcel boundary is held", C.NOT_VERIFIED),
            "wards": {"best_possible_quality": C.UNAVAILABLE if not units["ward"]["genuine"] else C.NOT_VERIFIED,
                      "reason": None if units["ward"]["genuine"] else "no admitted ward boundary (never zero); candidate "
                                                                       "inventory coverage at county level only"},
            "privacy": ready(True, "no window/opening and floor-level evidence exists for any M4 candidate", C.NOT_VERIFIED),
            "surface": ready(surface is None, "no terrain output configured (TWIN_TERRAIN_ROOT)", C.INDICATIVE),
        },
        "gates": {"height_sigma_max_m": C.HEIGHT_SIGMA_MAX_M, "positional_rmse_max_m": C.POSITIONAL_RMSE_MAX_M,
                  "status": C.GATE_STATUS},
        "measurement_kind": C.MEASUREMENT_KIND, "legal_status": C.LEGAL_STATUS, "legal_note": C.LEGAL_NOTE,
        "lod": C.LOD, "lod_note": C.LOD_NOTE, "qualities": list(C.QUALITIES), "contract": C.CONTRACT_VERSION}


def candidate_coverage(body: dict, src: "M6.CandidateTiles") -> dict:
    """Overlay the M6 candidate inventory coverage on a county-level ward answer: per county unit measured with the
    ADR-0012 baseline, the M4 candidates the M6 output holds for that county (manifest counts). Wording: CANDIDATE
    INVENTORY COVERAGE — not a building census, identities not admitted; outside the output's counties: unknown,
    never zero."""
    inv = src.inventory()
    by_code = {c["county_code"]: (name, c) for name, c in inv.items() if c["county_code"]}
    for u in body.get("units", []):
        if u.get("level") != "county":
            continue
        hit = by_code.get(u["code"])
        baseline = bool((u.get("boundary") or {}).get("operational_baseline"))
        if hit and baseline:
            name, c = hit
            r = [C.NOT_ADMITTED_REASON, M6.COUNTY_PARTITION_NOTE,
                 "candidate inventory completeness not validated: a lower bound of what exists, not a census"]
            if src.synthetic:
                r.insert(0, C.SYNTHETIC_REASON)
            u["candidate_inventory_coverage"] = {
                "m6_county": name, "m4_candidates": c["candidates"], "source_reported_heights": c["source_reported_heights"],
                **C.envelope(C.NOT_VERIFIED, r, method=C.method("M6 tileset manifest counts per county"),
                             limitations=["candidate inventory coverage — not a building census"])}
        else:
            why = ("the county boundary is not the ADR-0012 operational baseline" if hit else
                   "this county is not covered by the M6 output (Nairobi, Mombasa, Nakuru only)")
            u["candidate_inventory_coverage"] = {"m6_county": hit[0] if hit else None, "m4_candidates": None, **C.envelope(
                C.UNAVAILABLE, [why + ": candidate inventory coverage unknown — never zero"],
                method=C.method("M6 tileset manifest counts per county"), limitations=["coverage absent"])}
    body["m6_candidate_inventory"] = {"by_county": inv, "note": M6.COUNTY_PARTITION_NOTE,
                                      "wording": "candidate inventory coverage (not a census; identities not admitted)"}
    return body


# ---- wards ---------------------------------------------------------------------------------------------------------
_UNITS_SQL = """
WITH RECURSIVE scope AS (
    SELECT admin_unit_uid, code, level, name, parent_uid FROM admin_unit WHERE %(county)s::text IS NOT NULL AND code = %(county)s
    UNION ALL
    SELECT u.admin_unit_uid, u.code, u.level, u.name, u.parent_uid FROM admin_unit u JOIN scope s ON u.parent_uid = s.admin_unit_uid
)
SELECT u.admin_unit_uid::text, u.code, u.level, u.name, p.code, b.legal_status, COALESCE(b.rests_on_simulation, false),
       b.source_id, b.version, ST_Area(b.geom::geography), b.boundary_uid::text, b.provenance_uid::text, b.held_sources
  FROM admin_unit u
  -- the boundary version a unit is measured with: for a county the ADR-0012 operational baseline, chosen BY SOURCE
  -- (never "the highest version", which is the OCHA cross-check when ingest_m3 loaded both); a test-fixture boundary is
  -- taken only as what it is (labelled synthetic). Anything else is reported, not used (see ward_indicators).
  JOIN LATERAL (SELECT x.*, xp.source_id, xp.rests_on_simulation,
                       (SELECT array_agg(DISTINCT yp.source_id ORDER BY yp.source_id) FROM admin_boundary_version y
                          JOIN provenance yp ON yp.provenance_uid = y.provenance_uid WHERE y.admin_unit_uid = u.admin_unit_uid) AS held_sources
                  FROM admin_boundary_version x JOIN provenance xp ON xp.provenance_uid = x.provenance_uid
                 WHERE x.admin_unit_uid = u.admin_unit_uid
                 ORDER BY (u.level = 'county' AND xp.source_id = ANY (%(baseline)s)) DESC, (x.legal_status = 'test_fixture') DESC,
                          x.version DESC
                 LIMIT 1) b ON true
  LEFT JOIN admin_unit p ON p.admin_unit_uid = u.parent_uid
 WHERE u.level = %(level)s AND (%(county)s::text IS NULL OR u.admin_unit_uid IN (SELECT admin_unit_uid FROM scope))
   AND (%(after)s::text IS NULL OR u.code > %(after)s)
 ORDER BY u.code LIMIT %(limit)s"""
_UNIT_INDICATORS_SQL = """
SELECT count(*),
       count(*) FILTER (WHERE r.evidence_class = 'real_data' AND a.origin_class <> 'simulated' AND NOT COALESCE(pr.rests_on_simulation, false)),
       count(*) FILTER (WHERE a.origin_class = 'simulated' OR COALESCE(pr.rests_on_simulation, false)
                           OR r.evidence_class = 'artificial_test_fixture'),
       COALESCE(sum(ST_Area(v.geom::geography)), 0)
  FROM admin_boundary_version b
  JOIN asset_geometry_version v ON v.geom && b.geom AND ST_Covers(b.geom, ST_PointOnSurface(v.geom))
  JOIN asset a ON a.asset_uid = v.asset_uid
  LEFT JOIN provenance pr ON pr.provenance_uid = v.provenance_uid
  LEFT JOIN identity_admission ia ON ia.asset_uid = a.asset_uid
  LEFT JOIN m4_run r ON r.run_no = ia.run_no
 WHERE b.boundary_uid = %(b)s::uuid AND v.superseded_at IS NULL AND a.kind = 'building' AND a.status = 'active'"""


def _inventory_validated(cur, unit_uid: str) -> bool:
    cur.execute("""SELECT 1 FROM v_coverage_current WHERE layer = %s AND admin_unit_uid = %s::uuid AND dimension = 'inventory'
                      AND state IN ('validated', 'validated_with_limitations') AND NOT rests_on_simulation""",
                (C.BUILDING_INVENTORY_COVERAGE_LAYER, unit_uid))
    return cur.fetchone() is not None


def ward_indicators(cur, county: Optional[str], cursor_after: Optional[str], limit: int) -> dict:
    units = _admin_units(cur)
    level = "ward" if (units["ward"]["genuine"] or units["ward"]["test_fixture"]) else "county"
    scope_note = None
    if level == "county":
        scope_note = ("wards unavailable: no admitted ward boundary is held — county level only" if
                      (units["county"]["genuine"] or units["county"]["test_fixture"]) else None)
    if not any(units[lv]["genuine"] or units[lv]["test_fixture"] for lv in ("ward", "county")):
        return {"level": None, "units": [], "next_cursor": None, **C.envelope(
            C.UNAVAILABLE, ["no admitted ward or county boundary is held in this twin database: ward indicators are "
                            "unavailable (unavailable is not zero)"],
            method=C.method("counts and footprint areas of active building assets whose point-on-surface lies in the unit"),
            limitations=["coverage absent"])}
    cur.execute(_UNITS_SQL, {"county": county, "level": level, "after": cursor_after, "limit": limit + 1,
                             "baseline": list(C.COUNTY_BASELINE_SOURCES)})
    rows = cur.fetchall()
    rows, more = rows[:limit], len(rows) > limit
    nxt = rows[-1][1] if more else None
    out, qs, reasons_all = [], [], []
    for uid, code, lv, name, parent, legal, sim, src, ver, area_m2, b_uid, pv_uid, held in rows:
        baseline = src in C.COUNTY_BASELINE_SOURCES
        boundary = {"legal_status": legal, "source_id": src, "version": ver, "provenance_uid": pv_uid,
                    "operational_baseline": baseline, "held_sources": list(held or [])}
        b_input = [{"role": "unit boundary", **boundary}]
        if lv == "county" and not baseline and legal != "test_fixture":
            r = [f"the ADR-0012 operational baseline boundary ({', '.join(C.COUNTY_BASELINE_SOURCES)}) is not held for "
                 f"this county (held: {', '.join(held or []) or 'none'}): no other source is used in its place"]
            out.append({"code": code, "level": lv, "name": name, "parent": parent, "boundary": boundary,
                        "indicators": None, "zero_status": None,
                        **C.envelope(C.UNAVAILABLE, r, inputs=b_input, method=C.method("boundary selection by source"),
                                     limitations=["coverage absent"])})
            qs.append(C.UNAVAILABLE)
            reasons_all += r
            continue
        cur.execute(_UNIT_INDICATORS_SQL, {"b": b_uid})
        total, admitted, synthetic, fp_area = cur.fetchone()
        not_admitted = total - admitted - synthetic
        genuine_unit = legal != "test_fixture" and not sim
        validated = _inventory_validated(cur, uid)
        reasons = []
        q = C.VERIFIED
        if not genuine_unit:
            q, reasons = C.worst(q, C.NOT_VERIFIED), reasons + ["unit boundary is a " + C.SYNTHETIC_REASON]
        if legal == "derived":
            q, reasons = C.worst(q, C.INDICATIVE), reasons + ["boundary legal_status 'derived' (third-party compilation, "
                                                             "not an official survey)"]
        if synthetic or not_admitted:
            q, reasons = C.worst(q, C.NOT_VERIFIED), reasons + [f"{synthetic} synthetic and {not_admitted} non-admitted "
                                                               "building assets are counted"]
        value = {"building_assets": total, "admitted_real_buildings": admitted, "synthetic_buildings": synthetic,
                 "not_admitted_buildings": not_admitted, "footprint_area_m2": round(float(fp_area), 1),
                 "unit_area_m2": round(float(area_m2), 1),
                 "built_fraction": round(float(fp_area) / float(area_m2), 6) if area_m2 else None}
        if total == 0:
            if validated:
                reasons.append("genuine zero: the building inventory coverage of this unit is validated")
                zero = "genuine_zero"
            else:
                q = C.worst(q, C.UNAVAILABLE)
                reasons.append("no building asset is held in this unit and its building inventory coverage is not "
                               "validated: UNKNOWN, not zero")
                zero, value = "unknown_not_zero", None
        else:
            zero = None
            if not validated:
                q = C.worst(q, C.INDICATIVE)
                reasons.append("building inventory completeness not validated for this unit: counts are a lower bound")
        out.append({"code": code, "level": lv, "name": name, "parent": parent, "boundary": boundary,
                    "indicators": value, "zero_status": zero,
            **C.envelope(q, reasons, inputs=b_input, method=C.method("active building assets whose point-on-surface lies in the unit "
                                                     "(PostGIS ST_Covers); geodesic areas"),
                         limitations=["counts what the twin holds — not a census",
                                      "indicators use footprints as delivered (no height, no use class)"])})
        qs.append(q)
        reasons_all += reasons
    if scope_note:
        reasons_all.insert(0, scope_note)
    overall = C.worst(*qs) if qs else C.UNAVAILABLE
    if not qs:
        reasons_all.append("no unit in the requested scope")
    if scope_note:
        overall = C.worst(overall, C.INDICATIVE)
    return {"level": level, "scope_note": scope_note, "units": out, "next_cursor": nxt,
            **C.envelope(overall, reasons_all, method=C.method("per-unit counts and areas"),
                         limitations=["indicators only for admitted boundaries held in this database"])}


# ---- privacy -------------------------------------------------------------------------------------------------------
def privacy(cur, wsp_id: str) -> dict:
    cur.execute("SELECT asset_uid::text FROM asset WHERE wsp_id = %s AND kind = 'building'", (wsp_id,))
    row = cur.fetchone()
    if row is None:
        raise ApiError(404, "not_found", "No building has this identifier")
    cur.execute("""SELECT x.attribute, x.origin_class::text, x.value, COALESCE(p.rests_on_simulation, false)
                     FROM attribute_assertion x LEFT JOIN provenance p ON p.provenance_uid = x.provenance_uid
                    WHERE x.asset_uid = %s::uuid AND x.attribute = ANY (%s) AND x.superseded_at IS NULL
                      AND x.evidence_state = 'professionally_verified'""", (row[0], list(C.PRIVACY_ATTRIBUTES)))
    evidence, ignored = {}, []
    for attr, origin, value, sim in cur.fetchall():
        bim = origin == "external_reference" and isinstance(value, dict) and value.get("basis") == "bim"
        if sim or origin == "simulated":
            ignored.append(f"{attr}: synthetic evidence ignored")
        elif origin == "field_observation" or bim:
            evidence[attr] = True
        else:
            ignored.append(f"{attr}: origin {origin} is neither a field observation nor BIM — not accepted")
    st, q, reasons = C.privacy_gate(evidence)
    return {"wsp_id": wsp_id, "status": st, "overlooking": None,
            "evidence": {a: bool(evidence.get(a)) for a in C.PRIVACY_ATTRIBUTES},
            **C.envelope(q, reasons + ignored, method=C.method("evidence gate only (02 §7.4)"),
                         limitations=["no overlooking value is computed in this version",
                                      "window / floor information is never inferred from footprints, heights or imagery"])}


def privacy_candidate(candidate_id: str) -> dict:
    """The overlooking evidence gate for an M4 candidate: window / floor evidence attaches to a building asset of this
    twin (field survey or BIM); no candidate has any — data_blocked, nothing inferred."""
    st, q, reasons = C.privacy_gate({})
    return {"candidate_id": candidate_id, "id_kind": "candidate_id", "wsp_id": None, "status": st, "overlooking": None,
            "evidence": {a: False for a in C.PRIVACY_ATTRIBUTES},
            **C.envelope(q, reasons + ["an M4 candidate carries no window/opening or floor-level evidence (evidence "
                                       "attaches to an admitted building asset); its existence is not looked up"],
                         method=C.method("evidence gate only (02 §7.4)"),
                         limitations=["no overlooking value is computed in this version",
                                      "window / floor information is never inferred from footprints, heights or imagery"])}


class _M6Access:
    """The configured M6 candidate output and terrain, opened lazily, checked for currency on every use."""

    def __init__(self, app, settings):
        self.app, self.settings = app, settings
        self.lock = threading.Lock()
        self._src, self._surface, self._surface_error = None, None, None

    def source(self) -> "M6.CandidateTiles":
        if not self.settings.tiles3d_root:
            raise ApiError(503, "content_unavailable", "No M6 candidate tile output is configured on this server "
                                                       "(TWIN_TILES3D_ROOT): source=m6_candidates is unavailable")
        currency = getattr(self.app.state, "tiles3d_currency", None)
        if currency is not None and currency.check()["refused"]:
            raise ApiError(503, "content_stale", "The M6 output on this server was built before a change of the identity "
                                                 "registry: it is not used until it is rebuilt")
        with self.lock:
            if self._src is None:
                try:
                    self._src = M6.CandidateTiles(self.settings.tiles3d_root)
                except M6.SourceError as exc:
                    raise ApiError(503, "content_unavailable", f"The M6 output cannot be read: {exc}") from None
            return self._src

    def surface(self) -> "Optional[SF.Surface]":
        if not self.settings.terrain_root:
            return None
        with self.lock:
            if self._surface is None and self._surface_error is None:
                try:
                    self._surface = SF.Surface(self.settings.terrain_root)
                except SF.SurfaceError as exc:
                    self._surface_error = str(exc)
            return self._surface

    def surface_at(self, lon: float, lat: float) -> dict:
        sf = self.surface()
        if sf is None:
            reason = ("no terrain output is configured on this server (TWIN_TERRAIN_ROOT)" if not self._surface_error
                      else f"the terrain output cannot be read: {self._surface_error}")
            return {"point": {"lon": lon, "lat": lat}, "surface_kind": C.DSM_NOT_DTM, "dsm_elevation_m": None,
                    **C.envelope(C.UNAVAILABLE, [reason + ": no surface elevation (unavailable, never 0 m)"],
                                 method=C.method(C.SURFACE_METHOD))}
        try:
            return sf.sample(lon, lat)
        except SF.SurfaceError as exc:
            raise ApiError(503, "content_unavailable", f"The terrain output cannot be read: {exc}") from None

    def _guard(self, fn):
        try:
            return fn()
        except M6.TooMany as exc:
            raise ApiError(413, "query_too_large", f"more than {exc.limit} candidate footprints in the area: narrow it — "
                           "an M11 analysis is never computed on a truncated set", details={"max_buildings": exc.limit}) from None
        except M6.SourceError as exc:
            raise ApiError(503, "content_unavailable", f"The M6 output cannot be read: {exc}") from None

    def in_bbox(self, vals) -> tuple:
        src = self.source()
        recs, stats = self._guard(lambda: src.buildings_in_bbox(tuple(vals), limit=M11_MAX_BUILDINGS))
        return recs, self.input(src, stats)

    def near(self, lon: float, lat: float, radius_m: float) -> tuple:
        src = self.source()
        recs, stats = self._guard(lambda: src.buildings_near(lon, lat, radius_m, limit=M11_MAX_BUILDINGS))
        return recs, self.input(src, stats)

    @staticmethod
    def input(src, stats: dict) -> dict:
        return {**src.provenance(), "read": {k: stats[k] for k in ("leaf_tiles_read", "candidates_in_tiles_read",
                                                                   "candidates_selected", "duplicates_dropped",
                                                                   "source_reported_heights", "nominal_heights")},
                "tiles_read": [{"county": t["county"], "uri": t["uri"], "sha256": t["sha256"]} for t in stats["tiles"]]}


# ---- routes --------------------------------------------------------------------------------------------------------
def register(app, settings, *, reading, check_bbox, responses=None) -> None:
    m6 = _M6Access(app, settings)
    src_q = Query(SOURCE_TWIN, pattern=SOURCE_PATTERN, description="input source: twin (this database, default) | "
                  "m6_candidates (the complete M4 candidate geometry of the configured M6 output; read-only)")

    @app.get("/v1/urban/status", tags=["urban"], responses=responses,
             summary="M11: what this twin holds for each geometric urban analysis, and the best quality it allows")
    def urban_status(p: Principal = Depends(authenticate), source: str = src_q):
        if source == SOURCE_M6:
            src = m6.source()
            with reading() as cur:
                return status_candidates(cur, src, m6.surface())
        with reading() as cur:
            return status(cur)

    @app.get("/v1/urban/sun", tags=["urban"], responses=responses,
             summary="M11: solar position at a point and instant (NOAA / Meeus ephemeris) — geometric")
    def urban_sun(p: Principal = Depends(authenticate), lon: float = Query(..., ge=-180, le=180),
                  lat: float = Query(..., ge=-90, le=90), at: str = Query(..., max_length=40),
                  surface: bool = Query(False, description="also give the DSM surface elevation at the point "
                                                           "(its own envelope; dsm_not_dtm)")):
        out = A.sun_answer(_instant(at), lat, lon)
        if surface:
            out["surface"] = m6.surface_at(lon, lat)
        return out

    @app.get("/v1/urban/shadow", tags=["urban"], responses=responses,
             summary="M11: shadows of the LoD1 building prisms in a bbox at an instant — geometric, gated on height σ")
    def urban_shadow(p: Principal = Depends(authenticate), bbox: str = Query(..., max_length=120),
                     at: str = Query(..., max_length=40), source: str = src_q):
        when = _instant(at)
        with reading() as cur:
            vals = check_bbox(cur, bbox)
            if source == SOURCE_M6:
                buildings, inp = m6.in_bbox(vals)
                result = A.shadows(buildings, when, extra_limitations=(M6.FOOTPRINT_NOTE,))
            else:
                buildings, inp = _read(cur, _IN_BBOX, _bbox_params(vals)), TWIN_INPUT
                result = A.shadows(buildings, when)
            _shadow_union(cur, result)
        if not buildings:
            result["quality_reasons"].append("no active building asset with a footprint in this bbox" if source == SOURCE_TWIN
                                             else "no M6 candidate footprint meets this bbox")
        return {"bbox": vals, "input_source": inp, **result}

    @app.get("/v1/urban/sunlight", tags=["urban"], responses=responses,
             summary="M11: direct-sun hours at a ground point over one day — geometric, cloudless, gated")
    def urban_sunlight(p: Principal = Depends(authenticate), lon: float = Query(..., ge=-180, le=180),
                       lat: float = Query(..., ge=-90, le=90), date: str = Query(..., max_length=10),
                       step_min: int = Query(10, ge=5, le=60), source: str = src_q):
        day = _day(date)
        if source == SOURCE_M6:
            buildings, inp = m6.near(lon, lat, SUNLIGHT_RADIUS_M)
            out = A.sunlight_hours(lon, lat, day, buildings, step_min=step_min, radius_m=SUNLIGHT_RADIUS_M,
                                   extra_limitations=(M6.FOOTPRINT_NOTE,))
        else:
            with reading() as cur:
                buildings = _read(cur, _NEAR, {"lon": lon, "lat": lat, "r": SUNLIGHT_RADIUS_M})
            inp = TWIN_INPUT
            out = A.sunlight_hours(lon, lat, day, buildings, step_min=step_min, radius_m=SUNLIGHT_RADIUS_M)
        return {**out, "input_source": inp, "surface": m6.surface_at(lon, lat)}

    @app.get("/v1/urban/separation", tags=["urban"], responses=responses,
             summary="M11: minimum distances between building footprints in a bbox — geometric, gated on positional RMSE")
    def urban_separation(p: Principal = Depends(authenticate), bbox: str = Query(..., max_length=120),
                         max_distance_m: float = Query(20.0, gt=0, le=SEPARATION_MAX_DISTANCE_M), source: str = src_q):
        with reading() as cur:
            vals = check_bbox(cur, bbox)
            if source == SOURCE_TWIN:
                buildings = _read(cur, _IN_BBOX, _bbox_params(vals))
        if source == SOURCE_M6:
            buildings, inp = m6.in_bbox(vals)
            return {"bbox": vals, "input_source": inp,
                    **A.separation(buildings, max_distance_m=max_distance_m, extra_limitations=(M6.FOOTPRINT_NOTE,))}
        return {"bbox": vals, "input_source": TWIN_INPUT, **A.separation(buildings, max_distance_m=max_distance_m)}

    @app.get("/v1/urban/setbacks", tags=["urban"], responses=responses,
             summary="M11: building-to-parcel-boundary distances — genuine authorised parcels only; never compliance")
    def urban_setbacks(p: Principal = Depends(authenticate), bbox: str = Query(..., max_length=120), source: str = src_q):
        inp = TWIN_INPUT
        with reading() as cur:
            vals = check_bbox(cur, bbox)
            params = _bbox_params(vals)
            parcels = _read(cur, _IN_BBOX, params, kind="parcel", extra=_PARCEL_EXTRA)
            buildings = []
            if parcels and source == SOURCE_TWIN:
                buildings = _read(cur, _IN_BBOX, params)
        if source == SOURCE_M6:
            src = m6.source()
            inp = {**src.provenance(), "parcels_from": "this twin database (registered public parcels)"}
            if parcels:
                buildings, inp = m6.in_bbox(vals)
                inp = {**inp, "parcels_from": "this twin database (registered public parcels)"}
        return {"bbox": vals, "parcels": len(parcels), "input_source": inp, **A.parcel_distances(buildings, parcels)}

    @app.get("/v1/urban/wards", tags=["urban"], responses=responses,
             summary="M11: indicators per admitted ward (county level only where only counties exist) — unavailable ≠ 0")
    def urban_wards(p: Principal = Depends(authenticate), county: Optional[str] = Query(None, max_length=20, pattern=r"^[A-Za-z0-9_.:-]+$"),
                    cursor: Optional[str] = Query(None, max_length=40, pattern=r"^[A-Za-z0-9_.:-]+$"),
                    limit: int = Query(50, ge=1, le=200), source: str = src_q):
        src = m6.source() if source == SOURCE_M6 else None
        with reading() as cur:
            body = ward_indicators(cur, county, cursor, limit)
        if src is not None:
            return {**candidate_coverage(body, src), "input_source": src.provenance()}
        return {**body, "input_source": TWIN_INPUT}

    @app.get("/v1/urban/privacy", tags=["urban"], responses=responses,
             summary="M11: privacy / overlooking evidence gate of one building — data-blocked without field / BIM evidence")
    def urban_privacy(p: Principal = Depends(authenticate), wsp_id: Optional[str] = Query(None, max_length=60),
                      candidate_id: Optional[str] = Query(None, max_length=100, pattern=CANDIDATE_ID_PATTERN),
                      source: str = src_q):
        if source == SOURCE_M6:
            if not candidate_id or wsp_id:
                raise ApiError(422, "invalid_input", "source=m6_candidates takes a candidate_id (never a wsp_id)")
            src = m6.source()
            return {**privacy_candidate(candidate_id), "input_source": src.provenance()}
        if not wsp_id or not K.WSP_ID_RE.fullmatch(wsp_id):
            raise ApiError(422, "invalid_input", "wsp_id is not a permanent identifier (wsp:<kind>:<ULID>)")
        with reading() as cur:
            return {**privacy(cur, wsp_id), "input_source": TWIN_INPUT}


__all__ = ["register", "status", "status_candidates", "ward_indicators", "candidate_coverage", "privacy",
           "privacy_candidate", "M11_MAX_BUILDINGS"]
