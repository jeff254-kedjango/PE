"""M11 Core — the geometric analyses: shadow at an instant, direct-sun hours at a ground point, building separation and
building-to-parcel-boundary distance. Every result carries the envelope of twin/urban/contract.py.

Input: plain building records (from the twin database — twin/api/urban.py — or from files — twin/urban/realdata.py):

    {"id": str, "geometry": GeoJSON Polygon/MultiPolygon in lon/lat (WGS 84),
     "identity": {"status": "admitted" | "not_admitted" | "synthetic", "admitted": bool, "synthetic": bool},
     "height": None | {"value_m", "sigma_m", "height_kind", "source", ...},
     "positional": {"rmse_m": float | None, "basis": str | None},
     "provenance": {...} | str,
     "ground_z": float | None}      # bare-earth elevation of the base — only with a genuine DTM

Shadow model (ray casting): a ground point P at elevation zP is in a building's shadow when the ray from P towards the
sun first enters the footprint at horizontal distance t with  t · tan(apparent sun elevation) ≤ roof_z − zP,
roof_z = ground_z(building) + height. With a flat ground plane (no DTM) zP = ground_z = 0. The drawn shadow outline of a
building at an instant is the Minkowski sum of its footprint with the shadow vector −h / tan(e) · û (û towards the sun);
its union is computed by the caller (PostGIS) from `sweep_parts`.
"""
from __future__ import annotations

import datetime as dt
import math
from typing import Optional

from . import contract as Q
from . import geometry as G
from . import solar as S

SHADOW_METHOD = "ray casting from LoD1 prisms (footprint × asserted height) on a ground plane; solar position: " + S.ALGORITHM
SEPARATION_METHOD = "minimum planar distance between footprint polygons (edge-to-edge) in a local WGS 84 tangent frame"
MIN_SUN_ELEVATION_DEG = 1.0          # below this the sun is treated as not giving a bounded shadow (reported, not drawn)
MAX_SHADOW_M = 1000.0
COMMON_LIMITATIONS = (
    "LoD1 prisms only: no roof shapes, eaves, balconies, parapets",
    "no vegetation, no terrain horizon beyond the modelled buildings, no clouds or atmosphere beyond refraction",
    G.FRAME_NOTE,
)


def _sun_dict(sun: S.SunPosition) -> dict:
    return {"azimuth_deg": round(sun.azimuth_deg, 4), "elevation_deg": round(sun.elevation_deg, 4),
            "apparent_elevation_deg": round(sun.apparent_elevation_deg, 4), "zenith_deg": round(sun.zenith_deg, 4),
            "declination_deg": round(sun.declination_deg, 4), "equation_of_time_min": round(sun.equation_of_time_min, 4)}


def sun_answer(when: dt.datetime, lat: float, lon: float) -> dict:
    sun = S.sun_position(when, lat, lon)
    in_domain = S.within_stated_accuracy_domain(when, lat)
    q, reasons = (Q.VERIFIED, []) if in_domain else (
        Q.INDICATIVE, [f"outside the algorithm's stated accuracy domain (years {S.VALID_YEARS[0]}–{S.VALID_YEARS[1]}, "
                       f"|latitude| ≤ {S.VALID_ABS_LATITUDE:g}°)"])
    return {"at": when.astimezone(dt.timezone.utc).isoformat(), "lat": lat, "lon": lon, "sun": _sun_dict(sun),
            "sun_up": sun.apparent_elevation_deg > 0,
            **Q.envelope(q, reasons, method=Q.method(S.ALGORITHM, reference=S.ALGORITHM_REF,
                                                     stated_accuracy_deg=S.STATED_ACCURACY_DEG),
                         limitations=["solar position only: says nothing about obstruction",
                                      "UT used for TT (ΔT ignored); no topocentric parallax; standard-atmosphere refraction"])}


# ---- building preparation ------------------------------------------------------------------------------------------
class Prepared:
    """A building in the local frame with its gates evaluated."""

    def __init__(self, b: dict, frame: G.LocalFrame, terrain_kind: str):
        self.b = b
        self.id = b["id"]
        self.polys = [frame.polygon_xy(p) for p in G.polygons_from_geojson(b["geometry"])]
        self.bboxes = [G.bbox(p) for p in self.polys]
        self.id_q, self.id_reasons = Q.identity_gate(b.get("identity", {}))
        self.h_q, self.h_reasons, self.h_usable = Q.height_gate(b.get("height"))
        self.height = (b.get("height") or {}).get("value_m") if self.h_usable else None
        use_dtm = terrain_kind == Q.TERRAIN_DTM and b.get("ground_z") is not None
        self.ground_z = float(b["ground_z"]) if use_dtm else 0.0
        self.roof_z = self.ground_z + self.height if self.height is not None else None

    def quality(self, terrain_q: str) -> str:
        return Q.worst(self.id_q, self.h_q, terrain_q)

    def by_input(self, terrain_q: str, solar_q: Optional[str] = None) -> dict:
        return Q.quality_by_input(identity=self.id_q, height=self.h_q, terrain=terrain_q, solar=solar_q)

    def reasons(self, terrain_reasons: list) -> list:
        return self.id_reasons + self.h_reasons + terrain_reasons


def _frame_for(buildings: list, origin: Optional[tuple] = None) -> G.LocalFrame:
    if origin:
        return G.LocalFrame(*origin)
    lons, lats = [], []
    for b in buildings:
        for poly in G.polygons_from_geojson(b["geometry"]):
            for x, y in poly[0]:
                lons.append(x)
                lats.append(y)
    return G.LocalFrame((min(lons) + max(lons)) / 2, (min(lats) + max(lats)) / 2)


def _sun_unit(sun: S.SunPosition) -> tuple:
    a = math.radians(sun.azimuth_deg)
    return (math.sin(a), math.cos(a))           # x east, y north


# ---- shadows at an instant -----------------------------------------------------------------------------------------
def _solar_q(when: dt.datetime, lat: float) -> tuple:
    if S.within_stated_accuracy_domain(when, lat):
        return Q.VERIFIED, []
    return Q.INDICATIVE, [f"outside the solar algorithm's stated accuracy domain (years {S.VALID_YEARS[0]}–"
                          f"{S.VALID_YEARS[1]}, |latitude| ≤ {S.VALID_ABS_LATITUDE:g}°)"]


def collection_quality(qs: list, n_label: str = "buildings") -> tuple:
    """Overall quality of a per-item collection WITHOUT a global block: the worst quality among the items that carry a
    value; data_blocked only when no item has one. -> (quality, summary reasons)."""
    valued = [q for q in qs if q not in Q.WITHHOLDS_VALUE]
    blocked = len(qs) - len(valued)
    reasons = []
    if blocked:
        reasons.append(f"{blocked} of {len(qs)} {n_label} have no value for their OWN missing input (per item, see each "
                       f"item's reasons); the other {n_label} are not affected")
    return (Q.worst(*valued) if valued else Q.DATA_BLOCKED), reasons


def shadows(buildings: list, when: dt.datetime, *, terrain_kind: str = Q.TERRAIN_AVAILABLE,
            extra_limitations: tuple = ()) -> dict:
    """Per building: the shadow vector at `when` and the parts of its drawn shadow outline (lon/lat rings), gated per
    building on ITS height (and identity, terrain). A building without a usable height is data_blocked on its own; it
    never blocks another building's shadow or the collection."""
    t_q, t_reasons = Q.terrain_gate(terrain_kind)
    lims = tuple(COMMON_LIMITATIONS) + tuple(extra_limitations)
    if not buildings:
        return {"features": [], "sun": None, **Q.envelope(
            Q.DATA_BLOCKED, ["no building footprint in this area to cast a shadow from"],
            method=Q.method(SHADOW_METHOD), limitations=lims, terrain=Q.TERRAIN_NOTES[terrain_kind])}
    frame = _frame_for(buildings)
    sun = S.sun_position(when, frame.lat0, frame.lon0)
    s_q, s_reasons = _solar_q(when, frame.lat0)
    u = _sun_unit(sun)
    e = sun.apparent_elevation_deg
    feats, qs, all_reasons, by_height = [], [], [], {}
    for b in buildings:
        p = Prepared(b, frame, terrain_kind)
        q, reasons = Q.worst(p.quality(t_q), s_q), p.reasons(t_reasons) + s_reasons
        f = {"id": p.id, "lod": Q.lod_statement(b.get("height")), "shadow_length_m": None, "shadow_azimuth_deg": None,
             "shadow_parts": None}
        if b.get("id_kind"):
            f["id_kind"] = b["id_kind"]
        if b.get("surface"):
            f["surface"] = b["surface"]
        if b.get("height_note"):
            f["height_note"] = b["height_note"]
        if e <= MIN_SUN_ELEVATION_DEG:
            q = Q.worst(q, Q.DATA_BLOCKED) if e <= 0 else q
            reasons = reasons + (["sun below the horizon: no direct-sun shadow"] if e <= 0 else
                                 [f"sun elevation {e:.2f}° ≤ {MIN_SUN_ELEVATION_DEG:g}°: shadow not bounded, not drawn"])
        elif p.h_usable:
            length = p.height / math.tan(math.radians(e))
            truncated = length > MAX_SHADOW_M
            length_used = min(length, MAX_SHADOW_M)
            v = (-u[0] * length_used, -u[1] * length_used)
            f["shadow_length_m"] = round(length_used, 2)
            f["shadow_azimuth_deg"] = round((sun.azimuth_deg + 180.0) % 360.0, 4)
            f["shadow_parts"] = [[frame.ring_lonlat(part) for part in G.sweep_parts(poly[0], v)] for poly in p.polys]
            if truncated:
                reasons = reasons + [f"shadow longer than {MAX_SHADOW_M:g} m: truncated"]
                q = Q.worst(q, Q.INDICATIVE)
            if any(len(poly) > 1 for poly in p.polys):
                reasons = reasons + ["the drawn outline fills courtyards (holes); point analysis treats them exactly"]
        f.update(Q.envelope(q, reasons, inputs=[Q.building_input(b, role="caster")], method=Q.method(SHADOW_METHOD),
                            limitations=lims, quality_by_input=p.by_input(t_q, s_q)))
        feats.append(f)
        qs.append(q)
        by_height[p.h_q] = by_height.get(p.h_q, 0) + 1
        all_reasons += reasons
    overall, summary = collection_quality(qs)
    return {"at": when.astimezone(dt.timezone.utc).isoformat(), "sun": _sun_dict(sun), "features": feats,
            "counts": {q: qs.count(q) for q in Q.QUALITIES},
            "height_quality_counts": {q: by_height.get(q, 0) for q in Q.QUALITIES},
            **Q.envelope(overall, summary + all_reasons, method=Q.method(SHADOW_METHOD, reference=S.ALGORITHM_REF),
                         limitations=lims, terrain=Q.TERRAIN_NOTES[terrain_kind],
                         frame_origin={"lon": frame.lon0, "lat": frame.lat0})}


def _casters(prepared: list) -> list:
    return [p for p in prepared if p.roof_z is not None]


def shadowed_by(point: tuple, z_point: float, casters: list, sun: S.SunPosition) -> Optional[str]:
    """The id of a building whose prism blocks the sun at a ground point, or None (the first found, deterministic)."""
    e = sun.apparent_elevation_deg
    if e <= 0:
        return "(below horizon)"
    tan_e = math.tan(math.radians(e))
    u = _sun_unit(sun)
    for c in casters:
        rise = c.roof_z - z_point
        if rise <= 0:
            continue
        reach = rise / tan_e
        for poly, (x0, y0, x1, y1) in zip(c.polys, c.bboxes):
            # the footprint must be within `reach` of the point, on the sun side
            if x0 - reach > point[0] or x1 + reach < point[0] or y0 - reach > point[1] or y1 + reach < point[1]:
                continue
            t = G.ray_entry_distance(point, u, poly)
            if t is not None and t > 0 and t * tan_e <= rise:
                return c.id
    return None


def could_obstruct(point: tuple, z_point: float, unknown: list, sun: S.SunPosition) -> Optional[str]:
    """The id of a building WITHOUT a usable height whose footprint the ray from the point towards the sun crosses
    within the plausible reach (MAX_PLAUSIBLE_HEIGHT_M / tan e): such a building could block the sun at that instant."""
    e = sun.apparent_elevation_deg
    if e <= 0:
        return None
    tan_e = math.tan(math.radians(e))
    reach = (Q.MAX_PLAUSIBLE_HEIGHT_M - min(z_point, 0.0)) / tan_e
    u = _sun_unit(sun)
    for c in unknown:
        for poly, (x0, y0, x1, y1) in zip(c.polys, c.bboxes):
            if x0 - reach > point[0] or x1 + reach < point[0] or y0 - reach > point[1] or y1 + reach < point[1]:
                continue
            t = G.ray_entry_distance(point, u, poly)
            if t is not None and t > 0 and t <= reach:
                return c.id
    return None


def sunlight_hours(lon: float, lat: float, day: dt.date, buildings: list, *, step_min: int = 10,
                   terrain_kind: str = Q.TERRAIN_AVAILABLE, radius_m: float = 250.0, ground_z: Optional[float] = None,
                   empty_means_open: bool = False, extra_limitations: tuple = ()) -> dict:
    """Direct-sun hours at a ground point over one day (geometric, cloudless), sampled every `step_min` minutes over the
    24 h of the local solar day (UTC midnight shifted by −lon/15 h).

    No building within the radius gives NO value (data_blocked) unless `empty_means_open` — the caller's statement that
    the scene is complete (an isolated test scene, or an area whose building inventory coverage is validated): the
    absence of registered buildings is not the absence of buildings.

    Buildings without a usable height (contract.UNKNOWN_HEIGHT_RULE): at each sun-up instant the point is SHADED if a
    building with a height blocks the ray; otherwise UNDETERMINED if the ray crosses the footprint of a building without
    a height (it could be of any height); otherwise LIT. Any undetermined instant withholds the point's value
    (data_blocked, with the bounds the unknown heights leave); with none, the value is computed from the buildings
    with heights and the height-less buildings do not affect its quality (they provably cannot change it)."""
    t_q, t_reasons = Q.terrain_gate(terrain_kind)
    frame = G.LocalFrame(lon, lat)
    p_xy = (0.0, 0.0)
    prepared = [Prepared(b, frame, terrain_kind) for b in buildings]
    inside = [p for p in prepared if any(G.point_in_polygon(p_xy, poly) for poly in p.polys)]
    start = dt.datetime(day.year, day.month, day.day, tzinfo=dt.timezone.utc) - dt.timedelta(hours=lon / 15.0)
    samples = int(round(24 * 60 / step_min))
    z = float(ground_z) if (terrain_kind == Q.TERRAIN_DTM and ground_z is not None) else 0.0
    method = Q.method(SHADOW_METHOD, step_min=step_min, radius_m=radius_m, sampling="midpoint of each step",
                      unknown_height_rule=Q.UNKNOWN_HEIGHT_RULE)
    lims = list(COMMON_LIMITATIONS) + [f"casters beyond {radius_m:g} m of the point are not modelled"] + list(extra_limitations)
    s_q, s_reasons = _solar_q(start + dt.timedelta(hours=12), lat)
    suns = [S.sun_position(start + dt.timedelta(minutes=(k + 0.5) * step_min), lat, lon) for k in range(samples)]
    up = sum(1 for sun in suns if sun.apparent_elevation_deg > 0)
    unknown = [p for p in prepared if not p.h_usable]
    base = {"point": {"lon": lon, "lat": lat}, "date": day.isoformat(),
            "sun_above_horizon_hours": round(up * step_min / 60.0, 3), "direct_sun_hours": None,
            "buildings_considered": len(prepared), "buildings_without_usable_height": len(unknown)}
    if inside:
        return {**base, **Q.envelope(Q.DATA_BLOCKED, [f"the point lies inside building footprint {inside[0].id}: "
                                                      "no ground-level sunlight is defined there"],
                                     method=method, limitations=lims)}
    if not prepared and not empty_means_open:
        return {**base, **Q.envelope(Q.DATA_BLOCKED, [
            f"no building footprint is held within {radius_m:g} m: the absence of registered buildings is not the absence "
            "of buildings (building inventory completeness not validated), so no direct-sun value is given"],
            method=method, limitations=lims, terrain=Q.TERRAIN_NOTES[terrain_kind])}
    casters = _casters(prepared)
    lit = undetermined = 0
    obstructing: dict = {}
    for sun in suns:
        if sun.apparent_elevation_deg <= 0 or shadowed_by(p_xy, z, casters, sun) is not None:
            continue
        who = could_obstruct(p_xy, z, unknown, sun) if unknown else None
        if who is None:
            lit += 1
        else:
            undetermined += 1
            obstructing[who] = obstructing.get(who, 0) + 1
    inputs = [Q.building_input(p.b, role="caster" if p.h_usable else "footprint without usable height")
              for p in prepared]
    id_q = Q.worst(*[p.id_q for p in prepared]) if prepared else None
    h_q = Q.worst(*[p.h_q for p in casters]) if casters else None
    check = {"rule": Q.UNKNOWN_HEIGHT_RULE, "sun_up_samples": up, "undetermined_samples": undetermined,
             "buildings_without_usable_height": len(unknown),
             "could_obstruct": [{"id": k, "samples": v} for k, v in sorted(obstructing.items())][:20],
             "could_obstruct_count": len(obstructing)}
    if undetermined:
        reasons = [f"{undetermined} of {up} sun-up instants: the ray towards the sun crosses the footprint of "
                   f"{len(obstructing)} building(s) without a usable height, which could be of any height — the point's "
                   "direct-sun value is withheld (only this point; the bounds are given)"]
        return {**base, "obstruction_check": check,
                "direct_sun_hours_bounds": {"min": round(lit * step_min / 60.0, 3),
                                            "max": round((lit + undetermined) * step_min / 60.0, 3),
                                            "basis": "min: every undetermined instant shaded; max: every undetermined "
                                                     "instant lit — among the modelled footprints only"},
                **Q.envelope(Q.DATA_BLOCKED, reasons, inputs=inputs, method=method, limitations=lims,
                             terrain=Q.TERRAIN_NOTES[terrain_kind],
                             quality_by_input=Q.quality_by_input(identity=id_q, height=Q.DATA_BLOCKED, terrain=t_q,
                                                                 solar=s_q))}
    q = Q.worst(t_q, s_q, *[x for x in (id_q, h_q) if x])
    reasons = t_reasons + s_reasons + [r for p in prepared for r in p.id_reasons] + [r for p in casters for r in p.h_reasons]
    if unknown:
        reasons.append(f"{len(unknown)} building(s) without a usable height lie within {radius_m:g} m, but no sun ray "
                       "from this point crosses their footprints on this day: they cannot change the value")
    return {**base, "direct_sun_hours": round(lit * step_min / 60.0, 3), "obstruction_check": check,
            **Q.envelope(q, reasons, inputs=inputs, method=method, limitations=lims, terrain=Q.TERRAIN_NOTES[terrain_kind],
                         quality_by_input=Q.quality_by_input(identity=id_q, height=h_q, terrain=t_q, solar=s_q))}


# ---- separation ----------------------------------------------------------------------------------------------------
def _near_pairs(boxes: list, d: float):
    """Index pairs (i < j) whose bboxes (each a list of part bboxes) come within `d`: a uniform grid, not n²."""
    cell = max(d * 2.0, 25.0)
    grid: dict = {}
    for i, bbs in enumerate(boxes):
        x0, y0 = min(b[0] for b in bbs), min(b[1] for b in bbs)
        x1, y1 = max(b[2] for b in bbs), max(b[3] for b in bbs)
        for gx in range(int(math.floor((x0 - d) / cell)), int(math.floor((x1 + d) / cell)) + 1):
            for gy in range(int(math.floor((y0 - d) / cell)), int(math.floor((y1 + d) / cell)) + 1):
                grid.setdefault((gx, gy), []).append(i)
    seen = set()
    for members in grid.values():
        for a in range(len(members)):
            for b in range(a + 1, len(members)):
                i, j = members[a], members[b]
                key = (i, j) if i < j else (j, i)
                if key in seen:
                    continue
                seen.add(key)
                yield key


def separation(buildings: list, *, max_distance_m: float = 30.0, max_pairs: int = 2000,
               extra_limitations: tuple = ()) -> dict:
    """Minimum distance between every pair of footprints closer than `max_distance_m` and each building's nearest
    neighbour (within the set). Reported to the resolution its positional accuracy supports."""
    if len(buildings) < 2:
        return {"pairs": [], "nearest": [], **Q.envelope(
            Q.DATA_BLOCKED, ["fewer than two building footprints in this area"], method=Q.method(SEPARATION_METHOD),
            limitations=[G.FRAME_NOTE])}
    frame = _frame_for(buildings)
    prep = []
    for b in buildings:
        polys = [frame.polygon_xy(p) for p in G.polygons_from_geojson(b["geometry"])]
        pos = b.get("positional") or {}
        pq, preasons, res = Q.positional_gate(pos.get("rmse_m"), pos.get("basis"))
        iq, ireasons = Q.identity_gate(b.get("identity", {}))
        prep.append((b, polys, [G.bbox(p) for p in polys], pq, preasons, res, iq, ireasons))
    pairs, truncated = [], False
    nearest: dict = {}
    for i, j in sorted(_near_pairs([p[2] for p in prep], max_distance_m)):
        pi, bbi = prep[i][1], prep[i][2]
        pj, bbj = prep[j][1], prep[j][2]
        if not any(a[0] - max_distance_m <= c[2] and c[0] - max_distance_m <= a[2] and a[1] - max_distance_m <= c[3]
                   and c[1] - max_distance_m <= a[3] for a in bbi for c in bbj):
            continue
        d = min(G.polygon_distance(x, y) for x in pi for y in pj)
        if d > max_distance_m:
            continue
        for a, other in ((i, j), (j, i)):
            if a not in nearest or d < nearest[a][1]:
                nearest[a] = (other, d)
        if len(pairs) >= max_pairs:
            truncated = True
            continue
        pairs.append((i, j, d))
    out_pairs, qs, all_reasons = [], [], []
    for i, j, d in pairs:
        out = _pair(prep[i], prep[j], d)
        out_pairs.append(out)
        qs.append(out["quality"])
        all_reasons += out["quality_reasons"]
    out_nearest = [{"id": prep[a][0]["id"], "nearest_id": prep[o][0]["id"],
                    "distance_m": Q.report_distance(d, max(prep[a][5], prep[o][5])),
                    "quality": Q.worst(prep[a][3], prep[o][3], prep[a][6], prep[o][6]),
                    "quality_by_input": Q.quality_by_input(identity=Q.worst(prep[a][6], prep[o][6]),
                                                           positional=Q.worst(prep[a][3], prep[o][3]))}
                   for a, (o, d) in sorted(nearest.items())]
    if not out_pairs:
        overall, all_reasons = Q.VERIFIED if all(p[3] == Q.VERIFIED and p[6] == Q.VERIFIED for p in prep) else Q.worst(
            *[Q.worst(p[3], p[6]) for p in prep]), [r for p in prep for r in p[4] + p[7]]
    else:
        overall = Q.worst(*qs)
    if truncated:
        all_reasons.append(f"more than {max_pairs} pairs: list truncated (narrow the area)")
    return {"max_distance_m": max_distance_m, "pairs": out_pairs, "nearest": out_nearest, "truncated": truncated,
            "counts": {q: qs.count(q) for q in Q.QUALITIES},
            **Q.envelope(overall, all_reasons, method=Q.method(SEPARATION_METHOD), limitations=[
                G.FRAME_NOTE, "footprint outlines as delivered by their source (roof-print vs wall-line not known)",
                "pairs and nearest neighbours only among the footprints in the requested area", *extra_limitations])}


def _pair(a, b, d: float) -> dict:
    (ba, _, _, pqa, pra, resa, iqa, ira), (bb, _, _, pqb, prb, resb, iqb, irb) = a, b
    res = max(resa, resb)
    def _rmse(rec):           # an RMSE counts only with its stated basis (contract.positional_gate)
        pos = rec.get("positional") or {}
        return pos.get("rmse_m") if pos.get("basis") else None
    unc = Q.pair_uncertainty_m(_rmse(ba), _rmse(bb))
    q = Q.worst(pqa, pqb, iqa, iqb)
    return {"a": ba["id"], "b": bb["id"], "distance_m": Q.report_distance(d, res), "resolution_m": res,
            "uncertainty_m": None if unc is None else round(unc, 2), "touching_or_overlapping": d == 0.0,
            **Q.envelope(q, pra + prb + ira + irb, inputs=[Q.building_input(ba, role="footprint"),
                                                          Q.building_input(bb, role="footprint")],
                         method=Q.method(SEPARATION_METHOD), limitations=[G.FRAME_NOTE],
                         quality_by_input=Q.quality_by_input(identity=Q.worst(iqa, iqb), positional=Q.worst(pqa, pqb)))}


# ---- building ↔ parcel boundary ------------------------------------------------------------------------------------
def parcel_distances(buildings: list, parcels: list) -> dict:
    """Geometric distance from each footprint to the boundary of the genuine, authorised parcel that contains its
    centroid. No parcel → data_blocked. Never a setback-compliance statement."""
    if not parcels:
        return {"distances": [], **Q.envelope(
            Q.DATA_BLOCKED, ["no genuine, authorised parcel boundary is held for this area: building-to-parcel-boundary "
                             "(setback geometry) cannot be measured"], method=Q.method(SEPARATION_METHOD),
            limitations=[Q.LEGAL_NOTE])}
    frame = _frame_for(buildings + parcels) if buildings else _frame_for(parcels)
    pp = [(p, [frame.polygon_xy(x) for x in G.polygons_from_geojson(p["geometry"])]) for p in parcels]
    out, qs, reasons = [], [], []
    for b in buildings:
        polys = [frame.polygon_xy(x) for x in G.polygons_from_geojson(b["geometry"])]
        c = G.centroid(polys[0])
        host = next(((p, pl) for p, pl in pp for poly in pl if G.point_in_polygon(c, poly)), None)
        if host is None:
            continue
        p, pl = host
        d = min(G.boundary_distance(poly, ring) for poly in polys for hp in pl for ring in hp)
        bpos, ppos = b.get("positional") or {}, p.get("positional") or {}
        bq, br, bres = Q.positional_gate(bpos.get("rmse_m"), bpos.get("basis"))
        pq, prr, pres = Q.positional_gate(ppos.get("rmse_m"), ppos.get("basis"))
        iq, ir = Q.identity_gate(b.get("identity", {}))
        jq, jr = Q.identity_gate(p.get("identity", {}))
        q = Q.worst(bq, pq, iq, jq)
        res = max(bres, pres)
        r = br + prr + ir + jr
        out.append({"building": b["id"], "parcel": p["id"], "distance_to_parcel_boundary_m": Q.report_distance(d, res),
                    "resolution_m": res, **Q.envelope(q, r, inputs=[Q.building_input(b, role="footprint"),
                                                                    Q.building_input(p, role="parcel")],
                                                      method=Q.method(SEPARATION_METHOD), limitations=[Q.LEGAL_NOTE],
                                                      quality_by_input=Q.quality_by_input(
                                                          identity=iq, parcel=jq, positional=Q.worst(bq, pq)))})
        qs.append(q)
        reasons += r
    if not out:
        return {"distances": [], **Q.envelope(Q.DATA_BLOCKED, ["no building footprint lies within a held parcel"],
                                              method=Q.method(SEPARATION_METHOD), limitations=[Q.LEGAL_NOTE])}
    return {"distances": out, **Q.envelope(Q.worst(*qs), reasons, method=Q.method(SEPARATION_METHOD),
                                           limitations=[Q.LEGAL_NOTE])}
