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
"""
from __future__ import annotations

import datetime as dt
import json
import math
from typing import Optional

from fastapi import Depends, Query

from PE.twin.identity import keys as K
from PE.twin.urban import analysis as A
from PE.twin.urban import contract as C

from .auth import Principal, authenticate
from .errors import ApiError

M11_MAX_BUILDINGS = 1000
SUNLIGHT_RADIUS_M = 250.0
SEPARATION_MAX_DISTANCE_M = 50.0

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

    shadow_best = C.INDICATIVE if C.TERRAIN_AVAILABLE != C.TERRAIN_DTM else C.VERIFIED
    return {
        "inputs": {"active_building_assets": buildings, "admitted_real_buildings": admitted,
                   "current_height_assertions": heights, "height_assertions_meeting_sigma_gate": heights_gated,
                   "geometries_with_positional_rmse": rmse, "registered_public_parcels": parcels,
                   "privacy_evidence_assertions": privacy, "admin_units": units,
                   "terrain": {"kind": C.TERRAIN_AVAILABLE, "note": C.TERRAIN_NOTES[C.TERRAIN_AVAILABLE]}},
        "analyses": {
            "sun": {"best_possible_quality": C.VERIFIED, "reason": None},
            "shadow": ready(admitted == 0 or heights == 0, "no admitted real building with a height assertion" if admitted
                            else "no admitted real building identity is held (M5)", shadow_best),
            "sunlight": ready(admitted == 0 or heights == 0, "as shadow: casters need admitted footprints and asserted "
                              "heights", shadow_best),
            "separation": ready(admitted == 0, "no admitted real building identity is held (M5)",
                                C.VERIFIED if rmse else C.INDICATIVE),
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


# ---- routes --------------------------------------------------------------------------------------------------------
def register(app, settings, *, reading, check_bbox, responses=None) -> None:
    @app.get("/v1/urban/status", tags=["urban"], responses=responses,
             summary="M11: what this twin holds for each geometric urban analysis, and the best quality it allows")
    def urban_status(p: Principal = Depends(authenticate)):
        with reading() as cur:
            return status(cur)

    @app.get("/v1/urban/sun", tags=["urban"], responses=responses,
             summary="M11: solar position at a point and instant (NOAA / Meeus ephemeris) — geometric")
    def urban_sun(p: Principal = Depends(authenticate), lon: float = Query(..., ge=-180, le=180),
                  lat: float = Query(..., ge=-90, le=90), at: str = Query(..., max_length=40)):
        return A.sun_answer(_instant(at), lat, lon)

    @app.get("/v1/urban/shadow", tags=["urban"], responses=responses,
             summary="M11: shadows of the LoD1 building prisms in a bbox at an instant — geometric, gated on height σ")
    def urban_shadow(p: Principal = Depends(authenticate), bbox: str = Query(..., max_length=120),
                     at: str = Query(..., max_length=40)):
        when = _instant(at)
        with reading() as cur:
            vals = check_bbox(cur, bbox)
            buildings = _read(cur, _IN_BBOX, _bbox_params(vals))
            result = A.shadows(buildings, when)
            _shadow_union(cur, result)
        if not buildings:
            result["quality_reasons"].append("no active building asset with a footprint in this bbox")
        return {"bbox": vals, **result}

    @app.get("/v1/urban/sunlight", tags=["urban"], responses=responses,
             summary="M11: direct-sun hours at a ground point over one day — geometric, cloudless, gated")
    def urban_sunlight(p: Principal = Depends(authenticate), lon: float = Query(..., ge=-180, le=180),
                       lat: float = Query(..., ge=-90, le=90), date: str = Query(..., max_length=10),
                       step_min: int = Query(10, ge=5, le=60)):
        day = _day(date)
        with reading() as cur:
            buildings = _read(cur, _NEAR, {"lon": lon, "lat": lat, "r": SUNLIGHT_RADIUS_M})
        return A.sunlight_hours(lon, lat, day, buildings, step_min=step_min, radius_m=SUNLIGHT_RADIUS_M)

    @app.get("/v1/urban/separation", tags=["urban"], responses=responses,
             summary="M11: minimum distances between building footprints in a bbox — geometric, gated on positional RMSE")
    def urban_separation(p: Principal = Depends(authenticate), bbox: str = Query(..., max_length=120),
                         max_distance_m: float = Query(20.0, gt=0, le=SEPARATION_MAX_DISTANCE_M)):
        with reading() as cur:
            vals = check_bbox(cur, bbox)
            buildings = _read(cur, _IN_BBOX, _bbox_params(vals))
        return {"bbox": vals, **A.separation(buildings, max_distance_m=max_distance_m)}

    @app.get("/v1/urban/setbacks", tags=["urban"], responses=responses,
             summary="M11: building-to-parcel-boundary distances — genuine authorised parcels only; never compliance")
    def urban_setbacks(p: Principal = Depends(authenticate), bbox: str = Query(..., max_length=120)):
        with reading() as cur:
            vals = check_bbox(cur, bbox)
            params = _bbox_params(vals)
            parcels = _read(cur, _IN_BBOX, params, kind="parcel", extra=_PARCEL_EXTRA)
            buildings = _read(cur, _IN_BBOX, params) if parcels else []
        return {"bbox": vals, "parcels": len(parcels), **A.parcel_distances(buildings, parcels)}

    @app.get("/v1/urban/wards", tags=["urban"], responses=responses,
             summary="M11: indicators per admitted ward (county level only where only counties exist) — unavailable ≠ 0")
    def urban_wards(p: Principal = Depends(authenticate), county: Optional[str] = Query(None, max_length=20, pattern=r"^[A-Za-z0-9_.:-]+$"),
                    cursor: Optional[str] = Query(None, max_length=40, pattern=r"^[A-Za-z0-9_.:-]+$"),
                    limit: int = Query(50, ge=1, le=200)):
        with reading() as cur:
            return ward_indicators(cur, county, cursor, limit)

    @app.get("/v1/urban/privacy", tags=["urban"], responses=responses,
             summary="M11: privacy / overlooking evidence gate of one building — data-blocked without field / BIM evidence")
    def urban_privacy(p: Principal = Depends(authenticate), wsp_id: str = Query(..., max_length=60)):
        if not K.WSP_ID_RE.fullmatch(wsp_id):
            raise ApiError(422, "invalid_input", "wsp_id is not a permanent identifier (wsp:<kind>:<ULID>)")
        with reading() as cur:
            return privacy(cur, wsp_id)


__all__ = ["register", "status", "ward_indicators", "privacy", "M11_MAX_BUILDINGS"]
