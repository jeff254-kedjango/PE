"""County boundary references: validity, identifiers, a SPATIAL crosswalk between the two sources (names
and codes are not equivalent: OCHA KE030 is Baringo, geoBoundaries KE-30 is Nairobi), and the 05 §6.4
metrics. geoBoundaries is the operational baseline the processing extents were built from; OCHA is the
independent reference. Neither is treated as legally definitive (ADR-0012 OPEN)."""
from __future__ import annotations

from typing import Dict

from osgeo import ogr

from . import geo, spec
from .report import Report, gate


def _source_checks(name: str, src: dict, report: Report) -> None:
    feats = src["features"]
    null = sum(1 for f in feats if f["geom"] is None)
    empty = sum(1 for f in feats if f["geom"] is not None and f["geom"].IsEmpty())
    invalid = sum(1 for f in feats if f["geom"] is not None and not f["geom"].IsEmpty() and not f["geom"].IsValid())
    bad_type = sum(1 for f in feats if f["geom"] is not None
                   and ogr.GT_Flatten(f["geom"].GetGeometryType()) not in (ogr.wkbPolygon, ogr.wkbMultiPolygon))
    ds = src["source_id"]
    report.add(id=f"boundaries.{name}.count", requirement="47 county features", threshold=47,
               authority=spec.THRESHOLDS["county_features"]["authority"], measured=len(feats), status=gate(len(feats) == 47),
               dataset=ds, scope="Kenya ADM1", method="feature count")
    report.add(id=f"boundaries.{name}.geometry", requirement="no null, empty, invalid or non-polygon county geometry",
               threshold=0, authority=spec.THRESHOLDS["invalid_county_geometries"]["authority"],
               measured={"null": null, "empty": empty, "invalid": invalid, "non_polygon": bad_type},
               status=gate(null == empty == invalid == bad_type == 0), dataset=ds, scope="47 counties",
               method="OGR IsEmpty / IsValid (GEOS) / geometry type")
    codes = [f["code"] for f in feats]
    names = [geo.norm_name(f["name"]) for f in feats]
    report.add(id=f"boundaries.{name}.identifiers", requirement="county codes unique and present (names are not identifiers)",
               threshold="47 unique codes", authority="PRODUCT (source identifier field)",
               measured={"code_field": src["code_field"], "unique_codes": len(set(c for c in codes if c)),
                         "missing_codes": sum(1 for c in codes if not c), "unique_names": len(set(names))},
               status=gate(len(set(c for c in codes if c)) == 47 and all(codes)), dataset=ds, scope="47 counties",
               method="uniqueness of the source code field")
    srs = src["srs"]
    if srs is None:     # every later area / distance treats these coordinates as EPSG:4326: that is never assumed
        raise geo.CRSError(f"boundaries.{name}: the layer declares no CRS — refused (a CRS is never assumed)")
    try:
        srs.AutoIdentifyEPSG()
    except RuntimeError:
        pass
    epsg = srs.GetAuthorityCode(None)
    report.add(id=f"boundaries.{name}.crs", requirement="CRS is WGS 84 geographic (EPSG:4326)", threshold="EPSG:4326",
               authority="PRODUCT", measured=f"EPSG:{epsg}" if epsg else srs.GetName(), status=gate(epsg == "4326"),
               dataset=ds, scope="layer", method="OSR AutoIdentifyEPSG")


def run(root, report: Report) -> Dict:
    b = geo.boundaries(root)
    for name in ("geoboundaries", "ocha"):
        _source_checks(name, b[name], report)
    gb, oc = b["geoboundaries"]["features"], b["ocha"]["features"]
    for f in gb + oc:
        f["ea"] = geo.to_equal_area(geo.make_valid(f["geom"]))
        f["area_km2"] = f["ea"].GetArea() / 1e6

    # spatial crosswalk: each geoBoundaries county ↔ the OCHA county of maximum IoU
    cross, inter_sum, union_sum = [], 0.0, 0.0
    for g in gb:
        best = None
        env = g["ea"].GetEnvelope()
        for o in oc:
            e2 = o["ea"].GetEnvelope()
            if e2[0] > env[1] or e2[1] < env[0] or e2[2] > env[3] or e2[3] < env[2]:
                continue
            inter = geo.surface_area(g["ea"].Intersection(o["ea"])) / 1e6
            if inter <= 0:
                continue
            iou = inter / (g["area_km2"] + o["area_km2"] - inter)
            if best is None or iou > best["iou"]:
                best = {"ocha": o, "iou": iou, "inter": inter}
        if best is None:              # no spatial counterpart (e.g. an invalid / misplaced geometry)
            cross.append({"geoboundaries_name": g["name"], "geoboundaries_code": g["code"], "geoboundaries_id": g["source_id"],
                          "ocha_name": None, "ocha_pcode": None, "iou": 0.0, "area_gb_km2": g["area_km2"], "area_ocha_km2": 0.0,
                          "intersection_km2": 0.0, "symmetric_difference_km2": g["area_km2"], "symdiff_pct_of_union": 100.0,
                          "symdiff_pct_of_geoboundaries": 100.0, "name_match": False, "code_digits_equal": False})
            union_sum += g["area_km2"]
            continue
        o = best["ocha"]
        uni = g["area_km2"] + o["area_km2"] - best["inter"]
        sym = uni - best["inter"]
        inter_sum += best["inter"]
        union_sum += uni
        cross.append({"geoboundaries_name": g["name"], "geoboundaries_code": g["code"], "geoboundaries_id": g["source_id"],
                      "ocha_name": o["name"], "ocha_pcode": o["code"], "iou": best["iou"],
                      "area_gb_km2": g["area_km2"], "area_ocha_km2": o["area_km2"], "intersection_km2": best["inter"],
                      "symmetric_difference_km2": sym, "symdiff_pct_of_union": 100 * sym / uni,
                      "symdiff_pct_of_geoboundaries": 100 * sym / g["area_km2"],
                      "name_match": geo.norm_name(g["name"]) == geo.norm_name(o["name"]),
                      "code_digits_equal": g["code"].split("-")[-1].lstrip("0") == o["code"][2:].lstrip("0")})
    pcodes = [c["ocha_pcode"] for c in cross]
    cross_matched = [c for c in cross if c["ocha_pcode"]]
    one_to_one = None not in pcodes and len(set(pcodes)) == len(pcodes) == 47
    report.add(id="boundaries.crosswalk.one_to_one", requirement="every geoBoundaries county matches exactly one OCHA county spatially",
               threshold="47 one-to-one", authority="PRODUCT (crosswalk integrity)",
               measured={"matched": len(cross_matched), "distinct_ocha": len(set(p for p in pcodes if p)),
                         "min_iou": min(c["iou"] for c in cross)},
               status=gate(one_to_one and min(c["iou"] for c in cross) > 0.5), dataset="boundaries",
               scope="47 counties", method="maximum intersection-over-union in EPSG:6933")
    name_diff = [f"{c['geoboundaries_name']} ↔ {c['ocha_name']}" for c in cross if not c["name_match"]]
    report.add(id="boundaries.crosswalk.names", requirement="name differences between matched counties are recorded",
               threshold="reported", authority="INFORMATIONAL", measured=name_diff, status="INFORMATIONAL",
               dataset="boundaries", scope="47 counties", method="normalised name comparison of spatial matches")
    code_equal = sum(1 for c in cross if c["code_digits_equal"])
    report.sections.setdefault("boundaries_unmatched", [c["geoboundaries_code"] for c in cross if c["ocha_pcode"] is None])
    report.add(id="boundaries.crosswalk.codes", requirement="source codes are retained and not assumed equivalent",
               threshold="reported", authority="INFORMATIONAL",
               measured={"matched_counties_with_equal_code_digits": code_equal, "of": 47,
                         "example": next((f"{c['geoboundaries_name']}: {c['geoboundaries_code']} vs {c['ocha_pcode']}"
                                          for c in cross if not c["code_digits_equal"]), None)},
               status="INFORMATIONAL", dataset="boundaries", scope="47 counties", method="numeric part comparison",
               note="Different code systems: never join the sources on codes or names; use the spatial crosswalk.")
    report.add(id="boundaries.discrepancy.national", requirement="national area-weighted IoU between the sources",
               threshold="reported", authority="INFORMATIONAL (05 §6.4 inter-source discrepancy)",
               measured={"area_weighted_iou_pct": 100 * inter_sum / union_sum}, status="INFORMATIONAL",
               dataset="boundaries", scope="Kenya", method="Σ intersection / Σ union, EPSG:6933")

    targets = {"geoboundaries": {}, "ocha": {}}
    by_iso = {f["code"]: f for f in gb}
    for county in spec.COUNTIES:
        g = by_iso.get(spec.GEOBOUNDARIES_ISO[county])
        ok = g is not None and geo.norm_name(g["name"]) == geo.norm_name(county)
        report.add(id=f"boundaries.targets.{county.lower()}", requirement=f"{county} present in both sources",
                   threshold="present", authority="APPROVED (3/3 target counties)",
                   measured={"geoboundaries": g["code"] if g else None,
                             "ocha": next((c["ocha_pcode"] for c in cross if g and c["geoboundaries_code"] == g["code"]), None)},
                   status=gate(ok), dataset="boundaries", scope=county, method="geoBoundaries shapeISO + spatial crosswalk")
        if not ok:
            continue
        c = next(c for c in cross if c["geoboundaries_code"] == g["code"])
        o = next(o for o in oc if o["code"] == c["ocha_pcode"])
        targets["geoboundaries"][county] = geo.make_valid(g["geom"])
        targets["ocha"][county] = geo.make_valid(o["geom"])
        report.add(id=f"boundaries.discrepancy.{county.lower()}", requirement=f"{county}: inter-source discrepancy reported",
                   threshold="reported (km², %)", authority="INFORMATIONAL (05 §6.4)",
                   measured={k: c[k] for k in ("area_gb_km2", "area_ocha_km2", "intersection_km2", "symmetric_difference_km2",
                                               "symdiff_pct_of_union", "symdiff_pct_of_geoboundaries", "iou")},
                   status="INFORMATIONAL", dataset="boundaries", scope=county, method="EPSG:6933 overlay")

    # 05 §6.4: containment in the parent and sibling gaps / overlaps (OCHA has its ADM0; geoBoundaries ADM0 not acquired)
    a0 = geo.to_equal_area(geo.make_valid(b["ocha_admin0"]["features"][0]["geom"]))
    a0_area = a0.GetArea() / 1e6
    for name, feats in (("ocha", oc), ("geoboundaries", gb)):
        contained = [100 * geo.surface_area(f["ea"].Intersection(a0)) / 1e6 / f["area_km2"] for f in feats]
        overlap = 0.0
        for i, f in enumerate(feats):
            for h in feats[i + 1:]:
                if f["ea"].Intersects(h["ea"]):
                    overlap += geo.surface_area(f["ea"].Intersection(h["ea"])) / 1e6
        u = geo.union([f["ea"] for f in feats])
        gap = max(0.0, geo.surface_area(a0.Difference(u)) / 1e6)
        same = name == "ocha"
        report.add(id=f"boundaries.{name}.containment",
                   requirement="every county ≥ 99.5 % inside the national parent", threshold=99.5,
                   authority=spec.THRESHOLDS["child_in_parent_pct"]["authority"],
                   measured={"min_pct": min(contained), "counties_below": sum(1 for x in contained if x < 99.5),
                             "parent": "OCHA ADM0"},
                   status=gate(min(contained) >= 99.5) if same else "INFORMATIONAL", dataset=f"boundaries.{name}",
                   scope="47 counties", method="area(county ∩ ADM0) / area(county), EPSG:6933",
                   note="" if same else "geoBoundaries ADM0 not acquired: measured against the OCHA parent, informational only")
        # gaps a source can show on its own: holes enclosed inside the union of its counties
        enclosed = sum(geo.surface_area(_ring_polygon(u, i, j)) for i, j in _interior_rings(u)) / 1e6
        own_area = geo.surface_area(u) / 1e6
        report.add(id=f"boundaries.{name}.siblings",
                   requirement="gaps and overlaps between sibling counties ≤ 0.1 % of the parent area", threshold=0.1,
                   authority=spec.THRESHOLDS["sibling_gap_overlap_pct"]["authority"],
                   measured={"overlap_km2": overlap, "overlap_pct": 100 * overlap / a0_area,
                             "enclosed_gap_km2": enclosed, "enclosed_gap_pct": 100 * enclosed / own_area,
                             "gap_km2_vs_ocha_adm0": gap, "gap_pct_vs_ocha_adm0": 100 * gap / a0_area},
                   status=(gate(100 * overlap / a0_area <= 0.1 and 100 * gap / a0_area <= 0.1) if same
                           else gate(100 * overlap / a0_area <= 0.1 and 100 * enclosed / own_area <= 0.1)),
                   dataset=f"boundaries.{name}", scope="47 counties",
                   method="pairwise intersections; gaps: OCHA — ADM0 − ∪ counties; geoBoundaries — holes enclosed by ∪ counties "
                          "(no geoBoundaries ADM0 acquired; the gap against the OCHA outline is reported, not gated)")
    for c in cross:
        c.pop("_", None)
    report.sections["boundaries"] = {"crosswalk": cross, "national_area_weighted_iou_pct": 100 * inter_sum / union_sum,
                                     "ocha_admin0_area_km2": a0_area}
    authority(report)
    return {"targets": targets, "crosswalk": cross, "raw": b}


def _interior_rings(g):
    t = ogr.GT_Flatten(g.GetGeometryType())
    polys = [g] if t == ogr.wkbPolygon else [g.GetGeometryRef(i) for i in range(g.GetGeometryCount())]
    for i, p in enumerate(polys):
        for j in range(1, p.GetGeometryCount()):
            yield i, j


def _ring_polygon(g, i, j):
    t = ogr.GT_Flatten(g.GetGeometryType())
    p = g if t == ogr.wkbPolygon else g.GetGeometryRef(i)
    out = ogr.Geometry(ogr.wkbPolygon)
    out.AddGeometry(p.GetGeometryRef(j).Clone())
    return out


def authority(report: Report) -> None:
    """ADR-0012: neither source is established as the legally authoritative boundary. The interim operational policy
    (geoBoundaries baseline cross-checked with COD-AB) is a residual limitation the project owner must accept."""
    report.add(id="boundaries.authority", requirement="county boundaries traceable to an authoritative source (ADR-0012)",
               threshold="authoritative source, or owner acceptance of the interim policy", authority="APPROVED (ADR-0012; R-01)",
               measured={"geoboundaries": "aggregator release of RCMRD data (KEN-ADM1-32016919)",
                         "ocha": "HDX caveat: 'not an official administrative layer from the National authorities'",
                         "survey_of_kenya": "not acquired (incomplete .part download only)"},
               status="PASS_WITH_LIMITATIONS", approval_id="boundary_authority_adr0012", dataset="boundaries", scope="Kenya ADM1",
               method="source metadata review",
               note="Interim policy ADR-0012: geoBoundaries operational baseline, cross-checked with OCHA COD-AB; processing extents use "
                    "the union of both. No legal authority is claimed for either.")


def targets_only(root) -> Dict:
    """The target-county geometries of both sources (same crosswalk logic as `run`; checks discarded)."""
    b = run(root, Report())
    if any(len(b["targets"][s]) != len(spec.COUNTIES) for s in ("geoboundaries", "ocha")):
        raise RuntimeError("target counties not resolved in both boundary sources")
    return b["targets"]
