"""The M3 processing-extent artifact: identity, provenance, catchment relationship, buffer construction,
coverage — measured on the ground (local azimuthal-equidistant distances), not in projected units.

The artifact is never regenerated or overwritten here. Where it fails, a CANDIDATE correction (geodesic
2 km buffer of county ∪ selected catchments, built per county in a local AEQD CRS) is written to the
output directory for review, with the original preserved for traceability."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Dict


from . import geo, spec
from .report import Report, gate


def run(root: Path, report: Report, targets: Dict, basins: Dict, selection: Dict, out_dir: Path) -> Dict:
    feats, srs = geo.extents(root)
    srs.AutoIdentifyEPSG()
    by = {f.get("county"): f for f in feats}
    report.add(id="extents.identity", requirement="exactly the 3 target counties with their geoBoundaries ISO codes, Level 12, 2 km",
               threshold="3/3", authority="APPROVED (3/3 target counties; 2 km; Level 12)",
               measured={c: {k: by.get(c, {}).get(k) for k in ("iso", "basins", "buffer_m", "level")} for c in spec.COUNTIES},
               status=gate(len(feats) == 3 and all(c in by and by[c].get("iso") == spec.GEOBOUNDARIES_ISO[c]
                                                   and int(by[c].get("buffer_m") or 0) == 2000 and str(by[c].get("level")) == "12"
                                                   and int(by[c].get("basins") or 0) == spec.EXPECTED_SELECTED_BASINS.get(c, len(selection[c]["closure"]))
                                                   for c in spec.COUNTIES)),
               dataset="m3_processing_extents_level12_buffer2km", scope="3 features", method="attributes")
    report.add(id="extents.geometry", requirement="valid, non-empty multipolygons in EPSG:4326", threshold="valid",
               authority="PRODUCT", measured={c: {"valid": by[c]["geom"].IsValid(), "type": by[c]["geom"].GetGeometryName(),
                                                  "bounds": list(by[c]["geom"].GetEnvelope())} for c in by},
               status=gate(srs.GetAuthorityCode(None) == "4326" and all(by[c]["geom"].IsValid() and not by[c]["geom"].IsEmpty() for c in by)),
               dataset="m3_processing_extents_level12_buffer2km", scope="3 features", method="GEOS IsValid; CRS")
    results, candidates = {}, {}
    for county in spec.COUNTIES:
        ext = by[county]["geom"]
        sel = selection[county]["closure"]
        core = geo.union([targets["geoboundaries"][county]] + [basins[i]["geom"] for i in sel])
        a = geo.to_equal_area(core)
        missing = geo.surface_area(a.Difference(geo.to_equal_area(ext))) / 1e6
        report.add(id=f"extents.contains_core.{county.lower()}",
                   requirement=f"{county}: extent contains the county and every selected upstream catchment",
                   threshold="0 km² outside", authority=spec.THRESHOLDS["extent_contains_upstream"]["authority"],
                   measured={"core_area_km2": a.GetArea() / 1e6, "core_outside_extent_km2": missing},
                   status=gate(missing < 1e-3), dataset="m3_processing_extents_level12_buffer2km", scope=county,
                   method="area(county ∪ catchments − extent), EPSG:6933")
        d = geo.geodesic_buffer_distance_stats(ext, core)
        report.add(id=f"extents.buffer.{county.lower()}",
                   requirement=f"{county}: every point of the extent boundary is 2 km (ground distance) from county ∪ catchments",
                   threshold={"min_m": 2000 - 5, "max_m": 2000 + 5}, authority=spec.THRESHOLDS["buffer_m"]["authority"],
                   measured=d, status=gate(d["min_m"] >= 1995 and d["max_m"] <= 2005),
                   dataset="m3_processing_extents_level12_buffer2km", scope=county,
                   method="distance from sampled extent-boundary points to the core in a local azimuthal-equidistant CRS",
                   note="The artifact buffered by 2000 m in EPSG:6933 (cylindrical equal-AREA, standard parallel 30°): at ~0° latitude "
                        "that is ≈ 2.31 km east-west but ≈ 1.73 km north-south on the ground. Equal-area is not equidistant."
                        if d["min_m"] < 1995 else "")
        # OCHA consequence
        oc = geo.to_equal_area(targets["ocha"][county])
        ocha_out = geo.surface_area(oc.Difference(geo.to_equal_area(ext))) / 1e6
        report.add(id=f"extents.ocha_consequence.{county.lower()}",
                   requirement=f"{county}: area of the OCHA county outside the geoBoundaries-based extent", threshold="reported",
                   authority="INFORMATIONAL (boundary sensitivity)",
                   measured={"ocha_area_outside_extent_km2": ocha_out, "pct_of_ocha_county": 100 * ocha_out / (oc.GetArea() / 1e6)},
                   status="INFORMATIONAL", dataset="m3_processing_extents_level12_buffer2km", scope=county, method="EPSG:6933 overlay")
        # candidate correction: geodesic 2 km in a local AEQD CRS
        aeqd = geo.aeqd_for(core)
        cand = geo.transformed(geo.transformed(core, aeqd).Buffer(spec.BUFFER_M, 32), geo.WGS84, aeqd)
        cand = geo.make_valid(cand)
        cd = geo.geodesic_buffer_distance_stats(cand, core)
        grow = geo.surface_area(geo.to_equal_area(cand).Difference(geo.to_equal_area(ext))) / 1e6
        shrink = geo.surface_area(geo.to_equal_area(ext).Difference(geo.to_equal_area(cand))) / 1e6
        candidates[county] = cand
        results[county] = {"existing_bounds": list(ext.GetEnvelope()), "candidate_bounds": list(cand.GetEnvelope()),
                           "candidate_buffer_m": cd, "candidate_adds_km2": grow, "candidate_removes_km2": shrink,
                           "existing_area_km2": geo.area_km2(ext), "candidate_area_km2": geo.area_km2(cand),
                           "ocha_outside_existing_km2": ocha_out}
        report.add(id=f"extents.candidate.{county.lower()}", requirement=f"{county}: candidate corrected extent (geodesic 2 km) — for review",
                   threshold="reported", authority="INFORMATIONAL (proposed correction; original preserved)",
                   measured={k: results[county][k] for k in ("candidate_adds_km2", "candidate_removes_km2", "candidate_area_km2")}
                   | {"candidate_min_m": cd["min_m"], "candidate_max_m": cd["max_m"]},
                   status="INFORMATIONAL", dataset="m3_processing_extents_level12_buffer2km", scope=county,
                   method="core buffered 2000 m in a local AEQD CRS, 32 segments per quadrant")
    # write the candidate for review (never into the data root)
    out = out_dir / "candidate_m3_processing_extents_level12_geodesic2km.geojson"
    fc = {"type": "FeatureCollection", "name": "CANDIDATE — not accepted, for review",
          "features": [{"type": "Feature", "properties": {"county": c, "iso": spec.GEOBOUNDARIES_ISO[c], "level": 12,
                                                          "basins": len(selection[c]["closure"]), "buffer_m": 2000,
                                                          "buffer_method": "geodesic (local azimuthal equidistant)",
                                                          "boundary_source": "geoBoundaries KEN ADM1 (operational baseline)",
                                                          "status": "CANDIDATE_PENDING_REVIEW"},
                        "geometry": json.loads(g.ExportToJson(["COORDINATE_PRECISION=7"]))} for c, g in candidates.items()]}
    out.write_text(json.dumps(fc) + "\n")
    report.sections["extents"] = results
    return {"existing": {c: by[c]["geom"] for c in spec.COUNTIES}, "candidate": candidates, "candidate_path": str(out),
            "attributes": {c: {k: v for k, v in by[c].items() if k != "geom"} for c in spec.COUNTIES}}
