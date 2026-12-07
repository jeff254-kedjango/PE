"""CRS validation of the twin's coordinate rules (ADR-0002) at representative locations of the three
counties — including western Nakuru, beyond the UTM zone 37 boundary at 36°E — measured in the
database (PostGIS + its PROJ) and checked against an INDEPENDENT geodesic reference (Vincenty's
inverse formula on WGS 84, implemented below in pure Python; agreement with PostGIS geography is
itself one of the checks).

    python -m PE.twin.crs_validation --url-env TWIN_DATABASE_URL --out report.json

The locations are TEST COORDINATES chosen to represent each area; they are not boundary vertices or
geographic records and are never stored. Every measured number is written to the report; the only
pass/fail conditions are the ones a coordinate system must meet to be used at all (no failed
transformation, millimetre round trips, agreement of the two geodesic computations). How large the
planar distortion is — and what that means for which CRS to use where — is reported, not hidden
behind a threshold (docs/insar-city-digital-twin/08-m2-spatial-foundation.md §8).
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
from datetime import datetime, timezone

from sqlalchemy import create_engine, text
from sqlalchemy.pool import NullPool

# (name, county, lon, lat, why) — approximate test positions, decimal degrees WGS 84.
LOCATIONS = (
    ("nairobi_cbd", "Nairobi", 36.8219, -1.2921, "dense urban core; 2.18° west of the zone-37 central meridian"),
    ("nairobi_west_karen", "Nairobi", 36.7073, -1.3194, "western Nairobi"),
    ("mombasa_island", "Mombasa", 39.6682, -4.0435, "coastal; 0.67° east of the zone-37 central meridian"),
    ("nakuru_town", "Nakuru", 36.0800, -0.3031, "just east of the UTM 36/37 boundary"),
    ("nakuru_zone_boundary", "Nakuru", 36.0000, -0.3500, "on the UTM zone 36/37 boundary (36°E)"),
    ("nakuru_west_kuresoi", "Nakuru", 35.5500, -0.4500, "western Nakuru, ~0.45° inside zone 36"),
    ("naivasha", "Nakuru", 36.4300, -0.7170, "southern Nakuru (Lake Naivasha)"),
)
PLANAR = (32737, 32736)          # WGS 84 / UTM 37S (ADR-0002) and 36S for comparison
BASELINE_M = 1000.0              # east-west and north-south test baselines
ROUND_TRIPS = 1000               # repeated transformations: numerical stability

# WGS 84
_A = 6378137.0
_F = 1 / 298.257223563
_B = _A * (1 - _F)


def vincenty_m(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    """Geodesic distance on WGS 84 (Vincenty 1975 inverse; ≲0.5 mm for non-antipodal points)."""
    L = math.radians(lon2 - lon1)
    U1 = math.atan((1 - _F) * math.tan(math.radians(lat1)))
    U2 = math.atan((1 - _F) * math.tan(math.radians(lat2)))
    sinU1, cosU1, sinU2, cosU2 = math.sin(U1), math.cos(U1), math.sin(U2), math.cos(U2)
    lam = L
    for _ in range(200):
        sin_l, cos_l = math.sin(lam), math.cos(lam)
        sin_s = math.hypot(cosU2 * sin_l, cosU1 * sinU2 - sinU1 * cosU2 * cos_l)
        if sin_s == 0:
            return 0.0
        cos_s = sinU1 * sinU2 + cosU1 * cosU2 * cos_l
        sigma = math.atan2(sin_s, cos_s)
        sin_a = cosU1 * cosU2 * sin_l / sin_s
        cos2a = 1 - sin_a ** 2
        cos2sm = cos_s - 2 * sinU1 * sinU2 / cos2a if cos2a else 0.0
        C = _F / 16 * cos2a * (4 + _F * (4 - 3 * cos2a))
        prev = lam
        lam = L + (1 - C) * _F * sin_a * (sigma + C * sin_s * (cos2sm + C * cos_s * (-1 + 2 * cos2sm ** 2)))
        if abs(lam - prev) < 1e-13:
            break
    else:
        raise ArithmeticError("Vincenty inverse did not converge")
    u2 = cos2a * (_A ** 2 - _B ** 2) / _B ** 2
    A = 1 + u2 / 16384 * (4096 + u2 * (-768 + u2 * (320 - 175 * u2)))
    B = u2 / 1024 * (256 + u2 * (-128 + u2 * (74 - 47 * u2)))
    ds = B * sin_s * (cos2sm + B / 4 * (cos_s * (-1 + 2 * cos2sm ** 2)
                                         - B / 6 * cos2sm * (-3 + 4 * sin_s ** 2) * (-3 + 4 * cos2sm ** 2)))
    return _B * A * (sigma - ds)


def _offset_deg(lat: float, metres: float) -> tuple[float, float]:
    """Degrees of longitude and latitude spanning ~`metres` at `lat` (only to place test points)."""
    return metres / (111320.0 * math.cos(math.radians(lat))), metres / 110574.0


def _point(conn, sql: str, **kw):
    return conn.execute(text(sql), kw).one()


def validate_location(conn, name, county, lon, lat, why) -> dict:
    dlon, dlat = _offset_deg(lat, BASELINE_M)
    r: dict = {"name": name, "county": county, "lon": lon, "lat": lat, "why": why,
               "zone_by_longitude": int((lon + 180) // 6) + 1, "failures": []}
    pt = "ST_SetSRID(ST_MakePoint(:lon, :lat), 4326)"
    for srid in (*PLANAR, 21037, 3857):
        try:
            x, y, back = _point(conn, f"""
                SELECT ST_X(t), ST_Y(t),
                       ST_Distance(ST_Transform(t, 4326)::geography, {pt}::geography)
                  FROM (SELECT ST_Transform({pt}, :srid) AS t) q""", lon=lon, lat=lat, srid=srid)  # nosec B608  # only the local literal `pt` (a fragment with :lon/:lat placeholders) is interpolated; lon, lat and srid are bound
            r[f"epsg_{srid}"] = {"x": x, "y": y, "round_trip_error_m": back}
        except Exception as exc:  # noqa: BLE001 — a failed transformation is the finding
            r["failures"].append(f"EPSG:4326 → {srid}: {type(exc).__name__}: {exc}")
            conn.rollback()
    # Repeated round trips: does the error accumulate?
    p = (lon, lat)
    for _ in range(ROUND_TRIPS):
        p = _point(conn, "SELECT ST_X(g), ST_Y(g) FROM (SELECT ST_Transform(ST_Transform(ST_SetSRID("
                         "ST_MakePoint(:x, :y), 4326), 32737), 4326) AS g) q", x=p[0], y=p[1])
    r["drift_after_round_trips_m"] = vincenty_m(lon, lat, p[0], p[1])
    r["round_trips"] = ROUND_TRIPS
    # 1 km baselines: geodesic (Vincenty, PostGIS geography) vs planar (UTM 37S, 36S).
    for label, (lon2, lat2) in (("east_west", (lon + dlon, lat)), ("north_south", (lon, lat + dlat))):
        geod = vincenty_m(lon, lat, lon2, lat2)
        geog, *planar = _point(conn, f"""
            SELECT ST_Distance(a::geography, b::geography),
                   ST_Distance(ST_Transform(a, 32737), ST_Transform(b, 32737)),
                   ST_Distance(ST_Transform(a, 32736), ST_Transform(b, 32736))
              FROM (SELECT {pt} AS a, ST_SetSRID(ST_MakePoint(:lon2, :lat2), 4326) AS b) q""",  # nosec B608  # only the local literal `pt` (a fragment with :lon/:lat placeholders) is interpolated; all coordinates are bound
                               lon=lon, lat=lat, lon2=lon2, lat2=lat2)
        r[f"baseline_{label}"] = {
            "geodesic_vincenty_m": geod, "geodesic_postgis_geography_m": geog,
            "postgis_vs_vincenty_mm": (geog - geod) * 1000,
            **{f"planar_{s}_m": v for s, v in zip(PLANAR, planar)},
            **{f"planar_{s}_error_m_per_km": (v - geod) / geod * 1000 for s, v in zip(PLANAR, planar)},
            **{f"planar_{s}_error_ppm": (v - geod) / geod * 1e6 for s, v in zip(PLANAR, planar)}}
    # ~1 km² cell: geodesic area vs planar area.
    ga, *pa = _point(conn, """
        SELECT ST_Area(c::geography), ST_Area(ST_Transform(c, 32737)), ST_Area(ST_Transform(c, 32736))
          FROM (SELECT ST_MakeEnvelope(:lon, :lat, :lon + :dl, :lat + :dt, 4326) AS c) q""",
                     lon=lon, lat=lat, dl=dlon, dt=dlat)
    r["area_1km2"] = {"geodesic_m2": ga, **{f"planar_{s}_m2": v for s, v in zip(PLANAR, pa)},
                      **{f"planar_{s}_error_pct": (v - ga) / ga * 100 for s, v in zip(PLANAR, pa)}}
    # An 80 m InSAR-scale cell defined in EPSG:32737 (HyP3 grids are UTM 37S): its corners survive
    # 32737 → 4326 → 32737 (compatibility of the analytical grids with 4326 storage).
    x0, y0 = r["epsg_32737"]["x"], r["epsg_32737"]["y"]
    err = _point(conn, """
        SELECT max(ST_Distance(c, ST_Transform(ST_Transform(c, 4326), 32737)))
          FROM (SELECT (ST_DumpPoints(ST_MakeEnvelope(:x, :y, :x + 80, :y + 80, 32737))).geom AS c) q""",
                 x=x0, y=y0)[0]
    r["insar_cell_80m_corner_round_trip_m"] = err
    # Datum: the same numbers read as Arc 1960 instead of WGS 84 (a mislabelled partner dataset).
    off = _point(conn, f"""SELECT ST_Distance(ST_Transform(ST_SetSRID(ST_MakePoint(:lon, :lat), 4210), 4326)::geography,
                                              {pt}::geography)""", lon=lon, lat=lat)[0]
    r["arc1960_vs_wgs84_offset_m"] = off
    return r


def run(url: str) -> dict:
    eng = create_engine(url, poolclass=NullPool)
    try:
        with eng.connect() as conn:
            facts = conn.execute(text("SELECT current_setting('server_version'), postgis_lib_version(), "
                                      "postgis_proj_version(), postgis_geos_version()")).one()
            results = [validate_location(conn, *loc) for loc in LOCATIONS]
    finally:
        eng.dispose()
    failures = [f"{r['name']}: {f}" for r in results for f in r["failures"]]
    checks = {
        "transformation_failures": len(failures),
        "max_round_trip_error_m": max(r[f"epsg_{s}"]["round_trip_error_m"] for r in results
                                      for s in (*PLANAR, 21037, 3857) if f"epsg_{s}" in r),
        "max_drift_after_round_trips_m": max(r["drift_after_round_trips_m"] for r in results),
        "max_postgis_vs_vincenty_mm": max(abs(r[f"baseline_{b}"]["postgis_vs_vincenty_mm"])
                                          for r in results for b in ("east_west", "north_south")),
        "max_insar_cell_round_trip_m": max(r["insar_cell_80m_corner_round_trip_m"] for r in results),
    }
    ok = (checks["transformation_failures"] == 0 and checks["max_round_trip_error_m"] < 1e-3
          and checks["max_drift_after_round_trips_m"] < 1e-3 and checks["max_postgis_vs_vincenty_mm"] < 1.0
          and checks["max_insar_cell_round_trip_m"] < 1e-3)
    return {"generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "environment": {"postgresql": facts[0], "postgis": facts[1], "proj": facts[2], "geos": facts[3]},
            "tolerances": {"round_trip_m": 1e-3, "drift_after_round_trips_m": 1e-3,
                           "postgis_vs_vincenty_mm": 1.0, "insar_cell_round_trip_m": 1e-3},
            "checks": checks, "failures": failures, "ok": ok, "locations": results}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m PE.twin.crs_validation", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url-env", default="TWIN_DATABASE_URL")
    ap.add_argument("--out", help="write the JSON report here")
    a = ap.parse_args(argv)
    url = os.environ.get(a.url_env, "")
    if not url.startswith("postgresql"):
        print(f"error: {a.url_env} must hold a PostgreSQL URL (any PostGIS database)", file=sys.stderr)
        return 2
    rep = run(url)
    out = json.dumps(rep, indent=2)
    if a.out:
        with open(a.out, "w") as f:
            f.write(out + "\n")
    print(json.dumps({"ok": rep["ok"], "checks": rep["checks"], "failures": rep["failures"]}, indent=2))
    return 0 if rep["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
