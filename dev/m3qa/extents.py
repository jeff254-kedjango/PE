"""M3 processing extents. The acquisition-stage artifact (geography/m3_processing_extents_level12_buffer2km.geojson,
buffered 2000 units in EPSG:6933 — 1,733–2,307 m on the ground) is SUPERSEDED and preserved unchanged. The
corrected extents are built by `build_corrected` into the DERIVED area (ADR-0012 union policy, 2 km ground
buffer in a local azimuthal-equidistant CRS) and validated by `validate_corrected`: identity, reproduced
selection, containment, in-memory rebuild, and the ground distance measured exactly per sampled point."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Dict

from osgeo import ogr


from . import geo, spec
from .report import Report, gate


# ---- remediation: corrected (geodesic) processing extents, built into the DERIVED area ---------------------

def build_corrected(data_root: Path, derived_root: Path, targets: Dict) -> Dict:
    """Builds the corrected processing extents under the ADR-0012 union policy, buffered 2 km on the ground,
    plus the repaired-catchment derivative; writes both into the derived area and registers them. The source
    archives are only read (via /vsizip/)."""
    from . import derived, hydrology
    arch = data_root / spec.HYDROBASINS_ARCHIVE
    cores = [targets["geoboundaries"][c] for c in spec.COUNTIES] + [targets["ocha"][c] for c in spec.COUNTIES]
    env = geo.union(cores).GetEnvelope()
    region = (env[0] - 3.0, env[1] + 3.0, env[2] - 3.0, env[3] + 3.0)      # generous: upstream catchments
    l12 = hydrology.load_l12(arch, region)
    sel = hydrology.union_policy_selection(targets, l12)
    repairs, cat_feats, rounding = {}, [], {}
    ids = sorted({i for s in sel.values() for i in s["closure"]})
    geoms = {}
    for i in ids:
        f = l12["feats"][i]
        g, rec = geo.repair(f["geom"])
        geoms[i] = g
        if rec["repaired"]:
            repairs[str(i)] = rec
        cat_feats.append({"type": "Feature", "properties": {
            "hybas_id": i, "next_down": f["next_down"], "main_bas": f["MAIN_BAS"], "pfaf_id": f["PFAF_ID"],
            "sub_area_km2": f["SUB_AREA"], "up_area_km2": f["UP_AREA"], "source_valid": f["valid"],
            "repaired": rec["repaired"], "repair_method": rec.get("method"),
            "counties": [c for c in spec.COUNTIES if i in set(sel[c]["closure"])]},
            "geometry": geo.export_valid(g, 9, rounding.setdefault(str(i), []))})
    rounding = {k: v for k, v in rounding.items() if v}
    feats, meta = [], {}
    for county in spec.COUNTIES:
        core = geo.union([targets["geoboundaries"][county], targets["ocha"][county]] + [geoms[i] for i in sel[county]["closure"]])
        ext, params = geo.geodesic_buffer(core, spec.BUFFER_M, spec.BUFFER_SEGMENTS)
        meta[county] = {"core_area_km2": geo.area_km2(core), "extent_area_km2": geo.area_km2(ext), **params}
        feats.append({"type": "Feature", "properties": {
            "county": county, "iso": spec.GEOBOUNDARIES_ISO[county], "level": 12, "buffer_m": spec.BUFFER_M,
            "basins": len(sel[county]["closure"]), "basin_ids": sel[county]["closure"],
            "seeds_geoboundaries": len(sel[county]["seeds_geoboundaries"]), "seeds_ocha": len(sel[county]["seeds_ocha"]),
            "boundary_policy": spec.BOUNDARY_POLICY, "buffer_method": params["method"],
            "segments_per_quadrant": params["segments_per_quadrant"], "aeqd_centre_lonlat": params["aeqd_centre_lonlat"],
            "status": "GENERATED_PENDING_ACCEPTANCE", "supersedes": spec.EXTENTS},
            "geometry": geo.export_valid(ext, 9)})
    out_e, out_c = derived_root / spec.DERIVED_EXTENTS, derived_root / spec.DERIVED_CATCHMENTS
    out_e.parent.mkdir(parents=True, exist_ok=True)
    out_c.parent.mkdir(parents=True, exist_ok=True)
    out_e.write_text(json.dumps({"type": "FeatureCollection", "name": spec.EXTENTS_PRODUCT, "features": feats}, sort_keys=True) + "\n")
    out_c.write_text(json.dumps({"type": "FeatureCollection", "name": spec.CATCHMENTS_PRODUCT, "features": cat_feats}, sort_keys=True) + "\n")
    inputs = {p: derived.sha256_file(data_root / p) for p in (spec.HYDROBASINS_ARCHIVE, spec.GEOBOUNDARIES_ARCHIVE, spec.OCHA_ARCHIVE)}
    derived.register(derived_root, spec.CATCHMENTS_PRODUCT, [out_c], inputs={spec.HYDROBASINS_ARCHIVE: inputs[spec.HYDROBASINS_ARCHIVE]},
                     parameters={"level": 12, "selection": "union policy (see extents product)",
                                 "repair": "GEOS MakeValid on invalid source polygons; valid polygons unchanged"},
                     description="Level-12 HydroBASINS v1c catchments selected for the M3 processing extents, with invalid "
                                 "source geometries repaired (source archive unchanged)", kind="vector",
                     extra={"repairs": repairs, "rounding_repairs": rounding, "source_level12_features": l12["total"], "selected": len(ids)})
    derived.register(derived_root, spec.EXTENTS_PRODUCT, [out_e], inputs=inputs,
                     parameters={"buffer_m": spec.BUFFER_M, "segments_per_quadrant": spec.BUFFER_SEGMENTS,
                                 "boundary_policy": spec.BOUNDARY_POLICY, "hydrobasins_level": 12, "per_county": meta,
                                 "selection": {c: {k: len(v) for k, v in s.items()} for c, s in sel.items()}},
                     description="Corrected M3 processing extents: county (geoBoundaries ∪ OCHA) ∪ Level-12 upstream "
                                 "catchments, buffered 2 km on the ground (local AEQD); supersedes the EPSG:6933 artifact "
                                 "(preserved unchanged)", kind="vector")
    return {"selection": sel, "repairs": repairs, "rounding_repairs": rounding, "path": out_e, "meta": meta}


def load_corrected(derived_root: Path) -> Dict[str, ogr.Geometry]:
    doc = json.loads((derived_root / spec.DERIVED_EXTENTS).read_text())
    return {f["properties"]["county"]: geo.make_valid(ogr.CreateGeometryFromJson(json.dumps(f["geometry"])))
            for f in doc["features"]}, {f["properties"]["county"]: f["properties"] for f in doc["features"]}


def validate_corrected(root: Path, derived_root: Path, report: Report, targets: Dict, basins: Dict, union_sel: Dict,
                       original: Dict, approvals=None) -> Dict:
    """Checks of the corrected (derived) processing extents. `basins` are the validator's OWN Level-12 basins (repaired
    where invalid) and `union_sel` its OWN reproduction of the ADR-0012 union-policy selection."""
    from . import derived
    ds = "m3_processing_extents_corrected"
    v = derived.verify(derived_root, spec.EXTENTS_PRODUCT)
    report.add(id="extents.registered", requirement="corrected extents registered in the derived area; file size and SHA-256 intact",
               threshold="registered, 0 missing / mismatched", authority="APPROVED (M3 remediation §7: generated products recorded with checksums)",
               measured={k: v[k] for k in ("registered", "files", "missing", "mismatched")},
               status=gate(v["registered"] and not v["missing"] and not v["mismatched"]), dataset=ds, scope=spec.DERIVED_EXTENTS,
               method="derived-manifest.json")
    if not (v["registered"] and not v["missing"] and not v["mismatched"]):
        return {}
    ext, props = load_corrected(derived_root)
    report.add(id="extents.identity", requirement="exactly the 3 target counties with their geoBoundaries ISO codes, Level 12, 2 km, ADR-0012 union policy",
               threshold="3/3", authority="APPROVED (3/3 target counties; 2 km (02 §4.5); Level 12; ADR-0012)",
               measured={c: {k: props.get(c, {}).get(k) for k in ("iso", "basins", "buffer_m", "level", "segments_per_quadrant")} for c in spec.COUNTIES},
               status=gate(set(ext) == set(spec.COUNTIES) and all(props[c]["iso"] == spec.GEOBOUNDARIES_ISO[c] and props[c]["buffer_m"] == spec.BUFFER_M
                                                                  and props[c]["level"] == 12 and "union" in props[c]["boundary_policy"]
                                                                  for c in spec.COUNTIES)),
               dataset=ds, scope="3 features", method="attributes")
    report.add(id="extents.geometry", requirement="valid, non-empty (multi)polygons in EPSG:4326 (GeoJSON)", threshold="valid",
               authority="PRODUCT", measured={c: {"valid": g.IsValid(), "empty": g.IsEmpty(), "type": g.GetGeometryName(),
                                                  "area_km2": geo.area_km2(g)} for c, g in ext.items()},
               status=gate(all(g.IsValid() and not g.IsEmpty() for g in ext.values())), dataset=ds, scope="3 features", method="GEOS IsValid")
    results = {}
    for county in spec.COUNTIES:
        g = ext[county]
        sel = union_sel[county]["closure"]
        same = sorted(props[county]["basin_ids"]) == sorted(sel)
        report.add(id=f"extents.selection.{county.lower()}", requirement=f"{county}: the extent's basin list equals the validator's independent "
                   "reproduction of the union-policy upstream closure", threshold="identical", authority="APPROVED (07 M3 row; ADR-0012)",
                   measured={"artifact": len(props[county]["basin_ids"]), "reproduced": len(sel),
                             "only_artifact": len(set(props[county]["basin_ids"]) - set(sel)), "only_reproduced": len(set(sel) - set(props[county]["basin_ids"]))},
                   status=gate(same and bool(sel)), dataset=ds, scope=county, method="set comparison")
        core = geo.union([targets["geoboundaries"][county], targets["ocha"][county]] + [basins[i]["geom"] for i in sel if i in basins])
        missing = geo.surface_area(geo.to_equal_area(core).Difference(geo.to_equal_area(g))) / 1e6
        report.add(id=f"extents.contains_core.{county.lower()}", requirement=f"{county}: extent contains both county geometries and every selected catchment",
                   threshold="0 km² outside (< 0.001 km² numerical)", authority=spec.THRESHOLDS["extent_contains_upstream"]["authority"],
                   measured={"core_area_km2": geo.area_km2(core), "core_outside_extent_km2": missing}, status=gate(missing < 1e-3),
                   dataset=ds, scope=county, method="area(core − extent), EPSG:6933")
        rebuilt, _ = geo.geodesic_buffer(core, spec.BUFFER_M, props[county]["segments_per_quadrant"])
        sym = geo.surface_area(geo.to_equal_area(rebuilt).SymDifference(geo.to_equal_area(g))) / 1e6
        report.add(id=f"extents.reproducible.{county.lower()}", requirement=f"{county}: rebuilding from the sources with the recorded parameters "
                   "reproduces the artifact", threshold="symmetric difference < 0.001 km²", authority="PRODUCT (determinism)",
                   measured={"symmetric_difference_km2": sym}, status=gate(sym < 1e-3), dataset=ds, scope=county,
                   method="in-memory rebuild (same core, AEQD buffer) vs stored geometry")
        m = geo.measure_ground_buffer(g, core)
        from .approvals import Approvals
        appr = (approvals or Approvals.load()).threshold(spec.BUFFER_TOLERANCE["approval_id"])
        tol = float(appr) if appr is not None else spec.BUFFER_TOLERANCE["value_m"]
        m["max_abs_error_m"] = max(abs(m["min_m"] - spec.BUFFER_M), abs(m["max_m"] - spec.BUFFER_M)) if m["samples"] else None
        within = m["samples"] > 0 and m["samples_inside_core"] == 0 and m["max_abs_error_m"] <= tol
        report.add(id=f"extents.buffer.{county.lower()}", requirement=f"{county}: every point of every extent ring lies 2 km (ground distance) from "
                   "the core, in every direction: |distance − 2000 m| ≤ tolerance at every sample", threshold={"distance_m": spec.BUFFER_M, "tolerance_m": tol},
                   authority=("OWNER-APPROVED tolerance (buffer_tolerance_1m, M3 final remediation brief §3.2); 2 km (02 §4.5)" if appr is not None
                              else f"APPROVED 2 km (02 §4.5); tolerance {spec.BUFFER_TOLERANCE['authority']}"),
                   measured={k: m[k] for k in ("samples", "spacing_m", "samples_inside_core", "min_m", "p01_m", "median_m", "mean_m", "p99_m",
                                               "max_m", "max_abs_error_m")}
                   | {"sectors": {k: {"n": s["n"], "min_m": s["min_m"], "max_m": s["max_m"]} for k, s in m["sectors"].items()}},
                   status=("PASS" if within and appr is not None else "PASS_WITH_LIMITATIONS" if within else "FAIL"),
                   approval_id="" if appr is not None else spec.BUFFER_TOLERANCE["approval_id"],
                   dataset=ds, scope=county, method=m["method"],
                   note="" if within else f"maximum absolute error {m['max_abs_error_m']} m exceeds {tol} m or samples fall inside the core")
        results[county] = {"buffer": m, "area_km2": geo.area_km2(g), "core_area_km2": geo.area_km2(core)}
        if county in original:
            o = original[county]
            om = geo.measure_ground_buffer(o, core)
            report.add(id=f"extents.original_artifact.{county.lower()}", requirement=f"{county}: the superseded EPSG:6933 artifact, measured against "
                       "the same core (for the record)", threshold="reported", authority="INFORMATIONAL (superseded input, preserved)",
                       measured={k: om[k] for k in ("samples", "samples_inside_core", "min_m", "median_m", "max_m")}
                       | {"added_km2": geo.surface_area(geo.to_equal_area(g).Difference(geo.to_equal_area(o))) / 1e6,
                          "removed_km2": geo.surface_area(geo.to_equal_area(o).Difference(geo.to_equal_area(g))) / 1e6},
                       status="INFORMATIONAL", dataset="m3_processing_extents_level12_buffer2km", scope=county,
                       method="same measurement as extents.buffer")
            results[county]["original_buffer"] = om
    report.sections["extents"] = results
    return {"extents": ext, "props": props}
