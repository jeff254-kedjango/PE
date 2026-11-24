"""HydroBASINS v1c and HydroRIVERS v1.0: archive content, schema, geometry, identifiers, connectivity,
an INDEPENDENT reproduction of the Level-12 upstream selection, and the river ↔ catchment relationship.
Archives are read through /vsizip/ in place."""
from __future__ import annotations

import json
import time
import zipfile
from collections import defaultdict
from pathlib import Path
from typing import Dict

from osgeo import ogr

from . import geo, spec
from .report import Report, gate

HB_FIELDS = ("HYBAS_ID", "NEXT_DOWN", "NEXT_SINK", "MAIN_BAS", "DIST_SINK", "DIST_MAIN", "SUB_AREA", "UP_AREA",
             "PFAF_ID", "ENDO", "COAST", "ORDER", "SORT")
RIVERS_MEMBER = "HydroRIVERS_v10_af.gdb"          # the geodatabase inside the archive
HR_FIELDS = ("HYRIV_ID", "NEXT_DOWN", "MAIN_RIV", "LENGTH_KM", "UPLAND_SKM", "ORD_STRA", "HYBAS_L12")


def _region_env(geoms):
    envs = [g.GetEnvelope() for g in geoms]
    return (min(e[0] for e in envs), max(e[1] for e in envs), min(e[2] for e in envs), max(e[3] for e in envs))


def _hit(e, r):
    return not (e[0] > r[1] or e[1] < r[0] or e[2] > r[3] or e[3] < r[2])


def upstream_closure(seeds, up_index) -> set:
    out, stack = set(seeds), list(seeds)
    while stack:
        for u in up_index.get(stack.pop(), ()):
            if u not in out:
                out.add(u)
                stack.append(u)
    return out


def select_upstream(county_geom, feats, up_index, region_ids):
    """Exact county intersection, then recursive upstream tracing through NEXT_DOWN (the documented method)."""
    env = county_geom.GetEnvelope()
    seeds = {i for i in region_ids if _hit(feats[i]["env"], env) and feats[i]["geom"].Intersects(county_geom)
             and geo.surface_area(feats[i]["geom"].Intersection(county_geom)) > 0}
    return seeds, upstream_closure(seeds, up_index)


def hydrobasins(root: Path, report: Report, targets: Dict, extents_by_county: Dict, work: Path, perf) -> Dict:
    t0 = time.monotonic()
    arch = root / spec.HYDROBASINS_ARCHIVE
    with zipfile.ZipFile(arch) as z:
        names = set(z.namelist())
        bad_crc = z.testzip()
    missing = [f"hybas_af_lev{lv:02d}_v1c{ext}" for lv in range(1, 13) for ext in (".shp", ".shx", ".dbf", ".prj")
               if f"hybas_af_lev{lv:02d}_v1c{ext}" not in names]
    report.add(id="hydrology.hydrobasins.archive", requirement="archive CRCs valid; levels 01–12 with .shp/.shx/.dbf/.prj",
               threshold="0 missing / 0 CRC errors", authority="PRODUCT (HydroBASINS v1c standard)",
               measured={"members": len(names), "crc_error": bad_crc, "missing_members": missing},
               status=gate(bad_crc is None and not missing), dataset="hydrobasins_africa_v1c", scope="archive",
               method="zipfile.testzip + member list")
    region = _region_env(list(extents_by_county.values()) + list(targets["ocha"].values()))
    levels = {}
    l12 = {}
    for lv in range(1, 13):
        ds = ogr.Open(f"/vsizip/{arch}/hybas_af_lev{lv:02d}_v1c.shp", 0)
        lyr = ds.GetLayer(0)
        defn = lyr.GetLayerDefn()
        fields = [defn.GetFieldDefn(i).GetName() for i in range(defn.GetFieldCount())]
        srs = lyr.GetSpatialRef()
        srs.AutoIdentifyEPSG()
        ids, nd, null, empty, invalid, region_n, region_invalid, types = set(), {}, 0, 0, 0, 0, 0, defaultdict(int)
        dup = 0
        full = lv == spec.HYDROBASINS_LEVEL      # full geometry-validity scan of the selection level
        for f in lyr:
            hid = f.GetFieldAsInteger64("HYBAS_ID")
            if hid in ids:
                dup += 1
            ids.add(hid)
            nd[hid] = f.GetFieldAsInteger64("NEXT_DOWN")
            g = f.GetGeometryRef()
            if g is None:
                null += 1
                continue
            types[{ogr.wkbPolygon: "POLYGON", ogr.wkbMultiPolygon: "MULTIPOLYGON"}.get(
                ogr.GT_Flatten(g.GetGeometryType()), ogr.GeometryTypeToName(g.GetGeometryType()))] += 1
            if g.IsEmpty():
                empty += 1
                continue
            e = g.GetEnvelope()
            inr = _hit(e, region)
            if full or inr:
                v = g.IsValid()
                if not v:
                    invalid += 1
                    region_invalid += inr
            region_n += inr
            if full and inr:
                l12[hid] = {"env": e, "geom": geo.repair(g.Clone())[0], "source_valid": bool(v), "next_down": nd[hid],
                            **{k: f.GetField(k) for k in ("SUB_AREA", "UP_AREA", "PFAF_ID", "MAIN_BAS", "ORDER", "COAST", "ENDO")}}
        if full:
            l12_nd = dict(nd)                  # file order: the reverse index below is built from it (no second read)
        dangling = sum(1 for d in nd.values() if d != 0 and d not in ids)
        levels[f"{lv:02d}"] = {"features": len(ids), "duplicate_ids": dup, "null": null, "empty": empty,
                               "invalid_" + ("all" if full else "in_region"): invalid if full else region_invalid,
                               "in_region": region_n, "dangling_next_down": dangling, "geometry_types": dict(types),
                               "fields_ok": all(k in fields for k in HB_FIELDS), "epsg": srs.GetAuthorityCode(None)}
        ds = None
    report.add(id="hydrology.hydrobasins.schema", requirement="all 12 levels: required attributes, EPSG:4326, polygon geometries",
               threshold="12 / 12", authority="PRODUCT (HydroBASINS v1c technical documentation)",
               measured={k: {"fields_ok": v["fields_ok"], "epsg": v["epsg"], "types": v["geometry_types"]} for k, v in levels.items()},
               status=gate(all(v["fields_ok"] and v["epsg"] == "4326" and set(v["geometry_types"]) <= {"POLYGON", "MULTIPOLYGON"}
                               for v in levels.values())),
               dataset="hydrobasins_africa_v1c", scope="levels 01–12", method="OGR layer definition / geometry type")
    report.add(id="hydrology.hydrobasins.identifiers", requirement="HYBAS_ID unique; every NEXT_DOWN ≠ 0 names an existing basin",
               threshold=0, authority="PRODUCT (topology)", measured={k: {"dup": v["duplicate_ids"], "dangling": v["dangling_next_down"]}
                                                                      for k, v in levels.items()},
               status=gate(all(v["duplicate_ids"] == 0 and v["dangling_next_down"] == 0 for v in levels.values())),
               dataset="hydrobasins_africa_v1c", scope="levels 01–12 (Africa)", method="full attribute scan")
    inval = {k: v.get("invalid_all", v.get("invalid_in_region")) for k, v in levels.items()}
    report.add(id="hydrology.hydrobasins.geometry", requirement="no null/empty geometry; invalid geometries counted (full scan at L12, study region at L01–11)",
               threshold="0 null/empty; invalid reported", authority="PRODUCT",
               measured={"null": sum(v["null"] for v in levels.values()), "empty": sum(v["empty"] for v in levels.values()),
                         "invalid": inval},
               status=gate(all(v["null"] == v["empty"] == 0 for v in levels.values())), dataset="hydrobasins_africa_v1c",
               scope="L12 all 230k features; L01–11 study region", method="GEOS IsValid",
               note="Invalid source polygons are counted, never modified; the polygons M3 uses are checked (and repaired in a derived "
                    "copy where needed) by hydrology.hydrobasins.selected_geometry / repaired_derivative.")

    # independent reproduction of the selection
    up = defaultdict(list)
    for hid, f in l12.items():
        up[f["next_down"]].append(hid)
    # upstream tracing must see basins outside the region bbox too: rebuild the full up-index from attributes
    full_up = defaultdict(list)
    for hid, down in l12_nd.items():
        full_up[down].append(hid)
    recorded = _recorded_selection(work)
    sel, sens = {}, {}
    region_ids = list(l12)
    for county in spec.COUNTIES:
        seeds, closure = select_upstream(targets["geoboundaries"][county], l12, full_up, region_ids)
        sel[county] = {"seeds": sorted(seeds), "closure": sorted(closure)}
        rec = set(recorded.get(county, ()))
        outside = sorted(closure - set(l12))
        report.add(id=f"hydrology.hydrobasins.selection.{county.lower()}",
                   requirement=f"{county}: independently reproduced Level-12 upstream selection equals the recorded selection",
                   threshold=f"identical ({spec.EXPECTED_SELECTED_BASINS.get(county, 'recorded')} basins)",
                   authority="APPROVED (07 M3 row: processing extent ⊇ upstream catchments)",
                   measured={"seeds": len(seeds), "closure": len(closure), "recorded": len(rec),
                             "only_reproduced": len(closure - rec), "only_recorded": len(rec - closure),
                             "closure_outside_region_bbox": len(outside)},
                   status=gate(closure == rec and len(rec) == spec.EXPECTED_SELECTED_BASINS.get(county, len(rec)) and not outside
                               and bool(rec)),
                   dataset="hydrobasins_africa_v1c", scope=f"{county}, Level 12",
                   method="exact intersection with the geoBoundaries county (area > 0), then recursive NEXT_DOWN reversal",
                   evidence="~/.local/share/pe-m3-work/hydrobasins-fullscan-validation.json (recorded selected_ids)")
        leaks = [u for b in closure for u in full_up.get(b, ()) if u not in closure]
        report.add(id=f"hydrology.hydrobasins.closure.{county.lower()}",
                   requirement=f"{county}: selection is upstream-closed (no basin outside it drains into it)", threshold=0,
                   authority="APPROVED (07 M3 row)", measured={"inflows_from_outside": len(leaks)}, status=gate(not leaks),
                   dataset="hydrobasins_africa_v1c", scope=f"{county}, Level 12", method="NEXT_DOWN reverse adjacency")
        os_, oc = select_upstream(targets["ocha"][county], l12, full_up, region_ids)
        useeds = seeds | os_
        uclos = upstream_closure(useeds, full_up)
        sel[county].update({"union_seeds": sorted(useeds), "union_closure": sorted(uclos)})
        uleaks = [u for b in uclos for u in full_up.get(b, ()) if u not in uclos]
        report.add(id=f"hydrology.hydrobasins.union_selection.{county.lower()}",
                   requirement=f"{county}: ADR-0012 union-policy selection (basins intersecting either county source, recursive upstream) "
                               "is reproducible, inside the loaded region and upstream-closed",
                   threshold="0 outside region / 0 inflows", authority="APPROVED (ADR-0012 'processing extent is the union of sources'; 07 M3 row)",
                   measured={"seeds_geoboundaries": len(seeds), "seeds_ocha": len(os_), "seeds_union": len(useeds), "closure": len(uclos),
                             "closure_outside_region": len(uclos - set(l12)), "inflows_from_outside": len(uleaks),
                             "added_vs_geoboundaries_only": len(uclos - closure)},
                   status=gate(bool(uclos) and not (uclos - set(l12)) and not uleaks), dataset="hydrobasins_africa_v1c",
                   scope=f"{county}, Level 12", method="exact intersection (area > 0) with each county source; union of seeds; NEXT_DOWN reversal")
        sens[county] = {"ocha_seeds": len(os_), "ocha_closure": len(oc), "added_by_ocha": sorted(oc - closure),
                        "removed_by_ocha": sorted(closure - oc),
                        "added_sub_area_km2": sum(l12[i]["SUB_AREA"] for i in oc - closure if i in l12)}
        report.add(id=f"hydrology.hydrobasins.boundary_sensitivity.{county.lower()}",
                   requirement=f"{county}: effect of using OCHA instead of geoBoundaries on the upstream selection",
                   threshold="reported", authority="INFORMATIONAL (boundary sensitivity, M3 brief §4)",
                   measured={k: (len(v) if isinstance(v, list) else v) for k, v in sens[county].items()},
                   status="INFORMATIONAL", dataset="hydrobasins_africa_v1c", scope=county, method="same method, OCHA county")
    perf["hydrobasins"] = {"seconds": time.monotonic() - t0, "files": 1, "bytes_read": arch.stat().st_size}
    keep = {i for s in sel.values() for i in s["closure"]} | {i for s in sel.values() for i in s["union_closure"]}
    sel_invalid = sorted(i for i in keep if i in l12 and not l12[i]["source_valid"])
    report.add(id="hydrology.hydrobasins.selected_geometry",
               requirement="selected (union-policy) Level-12 geometries are valid as used: invalid source polygons repaired in a derived copy",
               threshold="0 invalid after repair", authority="PRODUCT (geometry validity for overlay)",
               measured={"selected": len(keep), "invalid_in_source": len(sel_invalid),
                         "invalid_after_repair": sum(1 for i in keep if i in l12 and not l12[i]["geom"].IsValid())},
               status=gate(all(l12[i]["geom"].IsValid() for i in keep if i in l12)), dataset="hydrobasins_africa_v1c",
               scope="selected basins", method="GEOS IsValid before / after MakeValid", note=", ".join(map(str, sel_invalid[:10])))
    return {"levels": levels, "selection": sel, "ocha_sensitivity": sens,
            "basins": {hid: {k: v for k, v in f.items() if k not in ("env",)} for hid, f in l12.items() if hid in keep}}


def associations(report: Report, targets: Dict, extents: Dict, basins: Dict, selection: Dict, derived_root: Path) -> Dict:
    """Catchment ↔ county associations (02 §4.5: natural_unit ↔ admin unit as intersection area fractions), the
    catchments' containment in the corrected extents, and the repaired-catchment derivative's integrity."""
    from . import derived
    out = {}
    for county in spec.COUNTIES:
        ext_ea = geo.to_equal_area(extents[county])
        gb, oc = geo.to_equal_area(targets["geoboundaries"][county]), geo.to_equal_area(targets["ocha"][county])
        rows, outside = [], 0.0
        for i in selection[county]["union_closure"]:
            b = geo.to_equal_area(basins[i]["geom"])
            a = b.GetArea()
            o = geo.surface_area(b.Difference(ext_ea)) / 1e6
            outside = max(outside, o)
            rows.append({"hybas_id": i, "area_km2": a / 1e6, "frac_in_county_geoboundaries": geo.surface_area(b.Intersection(gb)) / a,
                         "frac_in_county_ocha": geo.surface_area(b.Intersection(oc)) / a, "outside_extent_km2": o,
                         "seed": i in set(selection[county]["union_seeds"])})
        # seeds: the selection's own predicate (intersection area > 0 in EPSG:4326 with either county source)
        seeds_ok = all(any(geo.surface_area(basins[r["hybas_id"]]["geom"].Intersection(targets[s][county])) > 0
                           for s in ("geoboundaries", "ocha")) for r in rows if r["seed"])
        report.add(id=f"hydrology.hydrobasins.associations.{county.lower()}",
                   requirement=f"{county}: every selected catchment lies inside the corrected extent; every seed intersects a county source; "
                               "area fractions recorded", threshold="0 km² outside (< 0.001 numerical); seeds 100 %",
                   authority="APPROVED (07 M3 row: processing extent ⊇ upstream catchments; 02 §4.5)",
                   measured={"catchments": len(rows), "seeds": sum(r["seed"] for r in rows), "max_outside_km2": outside,
                             "fully_in_county_gb": sum(1 for r in rows if r["frac_in_county_geoboundaries"] > 0.999999),
                             "upstream_only": sum(1 for r in rows if r["frac_in_county_geoboundaries"] == 0 and r["frac_in_county_ocha"] == 0)},
                   status=gate(bool(rows) and outside < 1e-3 and seeds_ok), dataset="hydrobasins_africa_v1c", scope=county,
                   method="EPSG:6933 overlays per catchment")
        out[county] = rows
    v = derived.verify(derived_root, spec.CATCHMENTS_PRODUCT)
    ok, detail = False, {}
    if v["registered"] and not v["missing"] and not v["mismatched"]:
        doc = json.loads((derived_root / spec.DERIVED_CATCHMENTS).read_text())
        ids = {f["properties"]["hybas_id"] for f in doc["features"]}
        want = {i for s in selection.values() for i in s["union_closure"]}
        invalid = [f["properties"]["hybas_id"] for f in doc["features"]
                   if not ogr.CreateGeometryFromJson(json.dumps(f["geometry"])).IsValid()]
        src_invalid = {i for i in want if i in basins and not basins[i]["source_valid"]}
        recorded = {int(k) for k in v["record"].get("repairs", {})}
        detail = {"features": len(ids), "expected": len(want), "invalid": len(invalid), "repairs_recorded": len(recorded),
                  "invalid_in_source": len(src_invalid), "coordinate_rounding_repairs": sorted(v["record"].get("rounding_repairs", {}))}
        ok = ids == want and not invalid and recorded == src_invalid
    report.add(id="hydrology.hydrobasins.repaired_derivative", requirement="the selected-catchment derivative is registered, intact, complete, "
               "valid, and records exactly the repairs of the invalid source polygons (the source archive is unchanged)",
               threshold="all", authority="APPROVED (M3 remediation C3)", measured={k: v[k] for k in ("registered", "files", "missing", "mismatched")} | detail,
               status=gate(ok), dataset="hydrobasins_africa_v1c", scope=spec.DERIVED_CATCHMENTS, method="derived manifest + feature comparison")
    report.sections["catchment_associations"] = out
    return out


def _recorded_selection(work: Path) -> Dict[str, list]:
    for name in ("hydrobasins-fullscan-validation.json", "hydrobasins-level-assessment.json"):
        p = work / name
        if p.exists():
            d = json.loads(p.read_text())
            lv = d.get("levels", {}).get("12", {})
            s = lv.get("selected_ids") or lv.get("county_upstream_ids")
            if isinstance(s, dict):
                return {k: [int(x) for x in v] for k, v in s.items()}
    return {}


APPROVED_UNATTRIBUTED = {1120044500, 1120047610, 1122079580, 1122080990}     # owner decision, brief §3.6


def hydrorivers(root: Path, report: Report, extents_by_county: Dict, basins: Dict, selection: Dict, perf, approvals=None) -> Dict:
    t0 = time.monotonic()
    arch = root / spec.HYDRORIVERS_ARCHIVE
    with zipfile.ZipFile(arch) as z:
        bad_crc = z.testzip()
        members = len(z.namelist())
    ds = ogr.Open(f"/vsizip/{arch}/{RIVERS_MEMBER}", 0)
    if ds is None:
        report.add(id="hydrology.hydrorivers.archive", requirement="file geodatabase opens", threshold="opens",
                   authority="PRODUCT", measured=None, status="BLOCKED", dataset="hydrorivers_africa_v10", scope="archive",
                   method="OGR OpenFileGDB")
        return {}
    lyr = ds.GetLayer(0)
    defn = lyr.GetLayerDefn()
    fields = [defn.GetFieldDefn(i).GetName() for i in range(defn.GetFieldCount())]
    srs = lyr.GetSpatialRef()
    srs.AutoIdentifyEPSG()
    report.add(id="hydrology.hydrorivers.archive", requirement="archive CRCs valid; geodatabase opens with the documented schema and EPSG:4326",
               threshold="valid", authority="PRODUCT (HydroRIVERS v1.0 technical documentation)",
               measured={"members": members, "crc_error": bad_crc, "layer": lyr.GetName(), "features": lyr.GetFeatureCount(),
                         "fields_ok": all(k in fields for k in HR_FIELDS), "epsg": srs.GetAuthorityCode(None)},
               status=gate(bad_crc is None and all(k in fields for k in HR_FIELDS) and srs.GetAuthorityCode(None) == "4326"),
               dataset="hydrorivers_africa_v10", scope="archive", method="zipfile.testzip + OGR OpenFileGDB")
    region = _region_env(list(extents_by_county.values()))
    ids, nd, dup = set(), {}, 0
    reaches = {}
    lyr.ResetReading()
    for f in lyr:
        rid = f.GetFieldAsInteger64("HYRIV_ID")
        if rid in ids:
            dup += 1
        ids.add(rid)
        nd[rid] = f.GetFieldAsInteger64("NEXT_DOWN")
        g = f.GetGeometryRef()
        if g is not None and _hit(g.GetEnvelope(), region):
            reaches[rid] = {"geom": g.Clone(), "next_down": nd[rid], "basin": f.GetFieldAsInteger64("HYBAS_L12"),
                            "length_km": f.GetField("LENGTH_KM"), "upland_skm": f.GetField("UPLAND_SKM"),
                            "main_riv": f.GetFieldAsInteger64("MAIN_RIV"), "ord_stra": f.GetField("ORD_STRA")}
    ds = None
    dangling = sum(1 for d in nd.values() if d != 0 and d not in ids)
    null = sum(1 for r in reaches.values() if r["geom"] is None or r["geom"].IsEmpty())
    invalid = sum(1 for r in reaches.values() if r["geom"] is not None and not r["geom"].IsValid())
    types = sorted({{ogr.wkbLineString: "LINESTRING", ogr.wkbMultiLineString: "MULTILINESTRING"}.get(
        ogr.GT_Flatten(r["geom"].GetGeometryType()), ogr.GeometryTypeToName(r["geom"].GetGeometryType())) for r in reaches.values()})
    report.add(id="hydrology.hydrorivers.network", requirement="HYRIV_ID unique; every NEXT_DOWN ≠ 0 names an existing reach",
               threshold=0, authority="PRODUCT (topology)", measured={"reaches": len(ids), "duplicate_ids": dup, "dangling_next_down": dangling},
               status=gate(dup == 0 and dangling == 0), dataset="hydrorivers_africa_v10", scope="Africa", method="full attribute scan")
    report.add(id="hydrology.hydrorivers.geometry", requirement="study-region reaches are valid, non-empty line geometries",
               threshold=0, authority="PRODUCT", measured={"reaches_in_region": len(reaches), "null_or_empty": null,
                                                           "invalid": invalid, "types": types},
               status=gate(null == 0 and invalid == 0 and set(types) <= {"LINESTRING", "MULTILINESTRING"}),
               dataset="hydrorivers_africa_v10", scope="study-region bbox", method="GEOS IsValid")
    rel, dispositions = {}, {}
    for county in spec.COUNTIES:
        sel = set(selection[county].get("union_closure") or selection[county]["closure"])
        inset = {i: r for i, r in reaches.items() if r["basin"] in sel}
        ext = extents_by_county[county]
        length_in = sum(r["geom"].Intersection(ext).Length() for r in inset.values())
        length_all = sum(r["geom"].Length() for r in inset.values()) or 1.0
        in_own = 0.0
        for r in inset.values():
            b = basins.get(r["basin"])
            if b:
                in_own += r["geom"].Intersection(b["geom"]).Length()
        inflow = [i for i, r in reaches.items() if r["basin"] not in sel and r["next_down"] in inset]
        outlets = [i for i, r in inset.items() if r["next_down"] not in inset]
        basins_with_river = len({r["basin"] for r in inset.values()})
        rel[county] = {"reaches": len(inset), "length_inside_extent_pct": 100 * length_in / length_all,
                       "length_in_own_basin_pct": 100 * in_own / length_all, "inflows_from_outside": len(inflow),
                       "outlet_reaches": len(outlets), "selected_basins_with_river": basins_with_river, "selected_basins": len(sel)}
        without = sorted(sel - {r["basin"] for r in inset.values()})
        small = [b for b in without if b in basins and (basins[b].get("UP_AREA") or 0) < 10.0]
        unexplained = [b for b in without if b not in small]
        crossings = {}
        for b in without:
            if b not in basins:
                continue
            bg, be = basins[b]["geom"], basins[b]["geom"].GetEnvelope()
            crossings[b] = sorted((i, r["basin"]) for i, r in reaches.items()
                                  if _hit(r["geom"].GetEnvelope(), be) and r["geom"].Intersects(bg))
        dispositions[county] = {str(b): {"attributed_reaches": 0, "up_area_km2": (basins.get(b) or {}).get("UP_AREA"),
                                         "explained_by_upland_lt_10km2": b in small,
                                         "geometric_crossings_by_other_basins_reaches": [{"hyriv_id": i, "attributed_hybas_l12": h}
                                                                                         for i, h in crossings.get(b, [])]}
                                for b in without}
        rel[county].update({"basins_without_reach": len(without), "explained_by_upland_lt_10km2": len(small),
                            "not_explained_by_upland_threshold": unexplained,
                            "outflow_reaches_next_down_outside_selection": len(outlets)})
        from .approvals import Approvals
        approved = APPROVED_UNATTRIBUTED if (approvals or Approvals.load()).get("hydrorivers_unattributed_catchments") else set()
        st = ("PASS" if not unexplained else
              "PASS_WITH_LIMITATIONS" if set(unexplained) <= APPROVED_UNATTRIBUTED else "NOT_VERIFIED")
        report.add(id=f"hydrology.hydrorivers.omissions.{county.lower()}",
                   requirement=f"{county}: every selected catchment without an attributed HydroRIVERS reach is explained by the product's "
                               "selection rule (streams start where upstream area > 10 km² or discharge > 0.1 m³/s) or is an owner-approved, "
                               "listed data-source limitation; no reach is reassigned and no geometry invented",
                   threshold="explained by UP_AREA < 10 km², or one of the owner-approved catchments",
                   authority="PRODUCT (HydroRIVERS Technical Documentation v1.0 §2) + OWNER-APPROVED limitation "
                             "(hydrorivers_unattributed_catchments, M3 final remediation brief §3.6)",
                   measured={"without_reach": len(without), "explained": len(small), "unattributed_listed": unexplained,
                             "geometric_crossings": {str(b): len(c) for b, c in crossings.items()}},
                   status=st, approval_id="hydrorivers_unattributed_catchments" if st == "PASS_WITH_LIMITATIONS" else "",
                   dataset="hydrorivers_africa_v10", scope=county,
                   method="HYBAS_L12 join (source attribution); geometric intersection recorded separately",
                   note=("No HydroRIVERS reach is attributed to these catchments in the acquired version; each is crossed by reaches attributed "
                         "to other catchments (kept with their source attribution). Absence of an attributed reach does not establish that no "
                         "physical watercourse exists: HydroRIVERS omits streams below its extraction thresholds and is not a complete stream "
                         "inventory." if unexplained else "") + ("" if set(unexplained) <= approved or not unexplained else
                                                                " Not all are owner-approved."))
        report.add(id=f"hydrology.hydrorivers.relationship.{county.lower()}",
                   requirement=f"{county}: reaches of the selected catchments lie in the processing extent and their basins; no reach outside drains in",
                   threshold={"inside_extent_pct": 99.9, "inflows_from_outside": 0},
                   authority="PROPOSED (river ↔ catchment consistency; no approved threshold)", measured=rel[county],
                   status=gate(rel[county]["length_inside_extent_pct"] >= 99.9 and not inflow),
                   dataset="hydrorivers_africa_v10", scope=county,
                   method="HYBAS_L12 join; share of reach length inside the extent; NEXT_DOWN inflows from reaches of non-selected basins",
                   note="length_in_own_basin_pct is informational: reaches follow the 15-arc-second network and cross the vector basin "
                        "border near confluences. HydroRIVERS only maps rivers with upland ≥ 10 km² or discharge ≥ 0.1 m³/s, so "
                        "basins without a reach are expected.")
    perf["hydrorivers"] = {"seconds": time.monotonic() - t0, "files": 1, "bytes_read": arch.stat().st_size}
    allsel = {b for c in spec.COUNTIES for b in (selection[c].get("union_closure") or selection[c]["closure"])}
    exts = list(extents_by_county.values())
    keep = {i: r for i, r in reaches.items()
            if r["basin"] in allsel or any(_hit(r["geom"].GetEnvelope(), e.GetEnvelope()) and r["geom"].Intersects(e) for e in exts)}
    return {"relationship": rel, "reaches_in_region": len(reaches), "reaches_total": len(ids), "dispositions": dispositions,
            "reaches": keep}


# ---- remediation: Level-12 selection under the ADR-0012 union policy, repaired derivatives ----------------

def load_l12(arch: Path, region) -> Dict:
    """Level-12 basins whose envelope meets `region` (raw source geometry, validity flag, attributes) and the
    FULL Africa-wide reverse NEXT_DOWN index (upstream tracing must see basins outside the region too).
    Two passes: the reverse index from attributes only (geometry decoding skipped), then the region's features
    through OGR's rectangle filter, re-tested with the same envelope rule. Any basin a closure needs that is
    not loaded makes union_policy_selection fail loudly (never a silent difference)."""
    path = f"/vsizip/{arch}/hybas_af_lev{spec.HYDROBASINS_LEVEL:02d}_v1c.shp"
    ds = ogr.Open(path, 0)
    lyr = ds.GetLayer(0)
    defn = lyr.GetLayerDefn()
    keep = {"HYBAS_ID", "NEXT_DOWN"}
    lyr.SetIgnoredFields(["OGR_GEOMETRY"] + [defn.GetFieldDefn(i).GetName() for i in range(defn.GetFieldCount())
                                             if defn.GetFieldDefn(i).GetName() not in keep])
    full_up, total = defaultdict(list), 0
    for f in lyr:
        total += 1
        full_up[f.GetFieldAsInteger64("NEXT_DOWN")].append(f.GetFieldAsInteger64("HYBAS_ID"))
    lyr.SetIgnoredFields([])
    lyr.SetSpatialFilterRect(region[0], region[2], region[1], region[3])
    feats = {}
    for f in lyr:
        g = f.GetGeometryRef()
        if g is None or g.IsEmpty():
            continue
        e = g.GetEnvelope()
        if _hit(e, region):
            hid = f.GetFieldAsInteger64("HYBAS_ID")
            feats[hid] = {"env": e, "geom": g.Clone(), "next_down": f.GetFieldAsInteger64("NEXT_DOWN"), "valid": g.IsValid(),
                          **{k: f.GetField(k) for k in ("SUB_AREA", "UP_AREA", "PFAF_ID", "MAIN_BAS", "ORDER", "COAST", "ENDO")}}
    ds = None
    return {"feats": feats, "full_up": full_up, "total": total}


def union_policy_selection(targets: Dict, l12: Dict) -> Dict[str, dict]:
    """ADR-0012 interim policy: the processing extent is the union of the boundary sources. Seeds are the basins
    intersecting EITHER county geometry (area > 0); the closure follows NEXT_DOWN upstream recursively.
    Selection geometry tests use the repaired basin geometry (invalid source polygons are repaired first)."""
    feats = {h: {**f, "geom": geo.repair(f["geom"])[0] if not f["valid"] else f["geom"]} for h, f in l12["feats"].items()}
    out = {}
    for county in spec.COUNTIES:
        s_gb, _ = select_upstream(targets["geoboundaries"][county], feats, l12["full_up"], list(feats))
        s_oc, _ = select_upstream(targets["ocha"][county], feats, l12["full_up"], list(feats))
        seeds = s_gb | s_oc
        closure = upstream_closure(seeds, l12["full_up"])
        outside = sorted(closure - set(feats))
        if outside:
            raise RuntimeError(f"{county}: {len(outside)} upstream basins lie outside the loaded region; enlarge it")
        out[county] = {"seeds_geoboundaries": sorted(s_gb), "seeds_ocha": sorted(s_oc), "seeds": sorted(seeds),
                       "closure": sorted(closure)}
    return out
