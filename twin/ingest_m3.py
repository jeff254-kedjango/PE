"""Integration of the M3 environmental and geographic foundation into the twin database.

    export TWIN_DATABASE_URL=postgresql+psycopg2://twin_worker@db:5432/twin
    python -m PE.twin.ingest_m3 BUNDLE.json                 # ingest
    python -m PE.twin.ingest_m3 BUNDLE.json --verify-only   # post-ingestion verification only

BUNDLE.json is written by the M3 validator (`PYTHONPATH=dev python3 -m m3qa validate --out DIR`,
DIR/ingest-bundle.json). It carries the gate of every layer — inventory, technical QA and licence checks
together, plus the layers it depends on. This module re-derives acceptance from the bundle and ingests ONLY
accepted layers:

  ACCEPTED  = gate PASS, or gate PASS_WITH_LIMITATIONS with the owner approval reference(s) recorded in the
              bundle — AND every layer it depends on is ACCEPTED (an extent needs its boundaries and catchments);
  accepted  → records ingested; provenance review_state 'auto_checked' (PASS) or 'reviewed' (owner-approved
              limitation); coverage 'validated' / 'validated_with_limitations';
  otherwise → no geographic or operational record; provenance and hashed inputs are still registered (the gap
              stays traceable) with review_state 'unreviewed', the gate and the failing checks as limitations.

Administrative units, boundary versions, the code crosswalk and coverage records all hang on the operational
boundary layer (geoBoundaries): without its acceptance none of them is written.

Format 3 adds HydroRIVERS reaches (with their SOURCE basin attribution), the disposition of selected catchments
without an attributed reach, a register of every integrated raster file, and each layer's licensing states
(internal-use authorisation separate from external distribution clearance, which stays pending legal review).

Everything is written in ONE transaction (all or nothing), as the runtime role, after the readiness
gate (schema_check.ready). Rows are written in set-based batches (one INSERT … SELECT FROM jsonb_to_recordset per
table) — the same rows, constraints, triggers and guards as row-by-row inserts, far fewer round trips. Re-ingesting the same bundle is a no-op (generation keyed by the bundle's
SHA-256); a new bundle is a new generation — earlier boundary versions, catchments and extents remain.
Rasters are not copied into the database (ADR-0001): their files are recorded as hashed inputs.
Exit status: 0 done / verified, 1 refused or verification findings, 2 usage / configuration / connection.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Dict

from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import SQLAlchemyError

SOURCE_SYSTEM = "m3_environmental"
BUNDLE_FORMAT = "pe-m3-ingest-bundle/3"
# v2 bundles (no rivers / raster assets / distribution sections) are still accepted so a bundle can be re-ingested by
# this release unchanged; the acceptance rules are identical. v1 (pre-remediation gates) is refused.
SUPPORTED_FORMATS = ("pe-m3-ingest-bundle/2", BUNDLE_FORMAT)
RASTER_LAYERS = ("dem_glo30", "worldcover_2021", "soilgrids_2", "chirps_v3_monthly", "slope_dsm_glo30")
ACCEPTED = ("PASS", "PASS_WITH_LIMITATIONS")
COUNTRY_CODE = "KE"
COVERAGE_LAYERS = ("dem_glo30", "worldcover_2021", "soilgrids_2", "chirps_v3_monthly", "slope_dsm_glo30")
DERIVED_LAYERS = ("processing_extents", "slope_dsm_glo30")
OPERATIONAL_BOUNDARY = "boundaries_geoboundaries"
# accepted QA gate → coverage state (ADR-0009); anything else is 'processed_awaiting_qc'
COVERAGE_STATE = dict(zip(ACCEPTED, ("validated", "validated_with_limitations")))


class Refused(RuntimeError):
    pass


def accepted(layers: dict, name: str, _seen=None) -> bool:
    """A layer is accepted when its gate is PASS, or PASS_WITH_LIMITATIONS with recorded owner approvals, and every
    layer it depends on is accepted. Missing fields never mean acceptance."""
    _seen = set() if _seen is None else _seen
    lay = layers.get(name)
    if not lay or name in _seen:
        return False
    _seen.add(name)
    g = lay.get("gate")
    own = g == "PASS" or (g == "PASS_WITH_LIMITATIONS" and bool(lay.get("approvals")))
    return own and all(accepted(layers, d, _seen) for d in (lay.get("dependencies") or {}))


def review_state(layers: dict, name: str) -> str:
    if not accepted(layers, name):
        return "unreviewed"
    return "reviewed" if layers[name]["gate"] == "PASS_WITH_LIMITATIONS" else "auto_checked"


def load_bundle(path: Path) -> dict:
    """Read and authenticate the bundle: format and the SHA-256 it declares over its own content."""
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise Refused(f"bundle unreadable: {exc}") from exc
    if doc.get("format") not in SUPPORTED_FORMATS:
        raise Refused(f"bundle format {doc.get('format')!r} is not one of {SUPPORTED_FORMATS!r}")
    declared = doc.get("bundle_sha256")
    body = {k: v for k, v in doc.items() if k not in ("bundle_sha256", "acceptance")}
    actual = hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    if declared != actual:
        raise Refused("bundle content does not match its declared SHA-256 (edited after validation?)")
    need = ("layers", "files", "boundaries", "extents", "catchments", "coverage")
    if doc["format"] == BUNDLE_FORMAT:
        need += ("rivers", "catchment_river_status", "raster_assets")
    for key in need:
        if key not in doc:
            raise Refused(f"bundle lacks {key!r}")
    return doc


def _x(conn: Connection, sql: str, **kw):
    return conn.execute(text(sql), kw)


def _arr(items) -> str:
    return "{" + ",".join('"' + str(i).replace("\\", "\\\\").replace('"', '\\"') + '"' for i in items) + "}"


def _rows(conn: Connection, sql: str, rows: list, **kw):
    """One set-based statement over `rows` (a JSON array bound as :rows)."""
    if not rows:
        return None
    return conn.execute(text(sql), {"rows": json.dumps(rows), **kw})


def _register(conn, doc: dict) -> (str, bool):
    sha = doc["bundle_sha256"]
    ext_id = f"m3-{sha[:20]}"
    row = _x(conn, "SELECT generation_uid::text, manifest_sha256 FROM dataset_generation WHERE source_system = :s "
                   "AND external_generation_id = :g", s=SOURCE_SYSTEM, g=ext_id).first()
    if row:
        if row[1] != sha:
            raise Refused(f"generation {ext_id} is registered with another bundle hash")
        return row[0], False
    origins = sorted({"external_reference", "derived"})
    slim = {"format": doc["format"], "layers": doc["layers"], "acceptance": doc.get("acceptance"),
            "crosswalk": doc.get("crosswalk"), "counties_operational_codes": doc.get("counties_operational_codes"),
            "file_count": len(doc["files"]), "distribution_clearance": doc.get("distribution_clearance")}
    uid = _x(conn, """INSERT INTO dataset_generation (source_system, external_generation_id, manifest_sha256, manifest_schema_version,
                          created_at, producer, origin_summary, manifest)
                      VALUES (:s, :g, :h, 1, now(), CAST(:p AS jsonb), CAST(:o AS data_origin[]), CAST(:m AS jsonb))
                      RETURNING generation_uid::text""",
             s=SOURCE_SYSTEM, g=ext_id, h=sha, p=json.dumps({"tool": "dev/m3qa + twin.ingest_m3", "bundle_format": doc["format"]}),
             o="{" + ",".join(origins) + "}", m=json.dumps(slim)).scalar()
    _x(conn, "INSERT INTO publication_event (generation_uid, source_system, scope, action, reason) "
             "VALUES (CAST(:g AS uuid), :s, 'generation', 'registered', :r)",
       g=uid, s=SOURCE_SYSTEM, r=f"bundle sha256 {sha}; decision {(doc.get('acceptance') or {}).get('decision')}")
    return uid, True


def _layer_provenance(conn, gen_uid: str, doc: dict) -> Dict[str, str]:
    out, inputs = {}, []
    for name, lay in sorted(doc["layers"].items()):
        kind = "derivation" if name in DERIVED_LAYERS else "ingest"
        run = _x(conn, """INSERT INTO processing_run (generation_uid, scope, run_kind, tool, tool_version, config_id, parameters)
                          VALUES (CAST(:g AS uuid), :s, :k, 'dev/m3qa', :tv, :c, CAST(:p AS jsonb)) RETURNING run_uid::text""",
                 g=gen_uid, s=f"m3:{name}", k=kind, tv=doc["format"], c=f"sha256:{doc['bundle_sha256']}",
                 p=json.dumps({"gate_checks": lay["gate_checks"], "dependencies": lay.get("dependencies") or {}})).scalar()
        inputs += [{"r": run, "p": p, "h": doc["files"][p]["sha256"], "b": doc["files"][p].get("bytes")} for p in lay["inputs"]]
        origin = "derived" if name in DERIVED_LAYERS else "external_reference"
        lims = list(lay.get("limitations") or []) or ["none recorded"]
        ok = accepted(doc["layers"], name)
        if not ok:
            lims.append(f"M3 gate {lay['gate']}: not accepted for use (failing checks: {', '.join(lay.get('failing_checks') or []) or '—'}; "
                        f"dependencies: {json.dumps(lay.get('dependencies') or {}, sort_keys=True)})")
        lims += [f"approved limitation: {x}" for x in lay.get("approved_limitations") or []] if ok else []
        dist = lay.get("distribution")
        if dist:
            lims.append(f"external distribution: {dist.get('clearance')} — no publication, customer export or commercial redistribution")
        out[name] = _x(conn, """
            INSERT INTO provenance (generation_uid, scope, layer, origin_class, basis_origins, source_id, source_classification, source_ref,
                                    run_uid, run_kind, method, limitations, spatial_resolution_m, crs, quality, review_state)
            VALUES (CAST(:g AS uuid), :s, :l, CAST(:o AS data_origin), CAST(:b AS data_origin[]), :src, :sc, :ref, CAST(:r AS uuid),
                    :rk, :m, CAST(:lim AS text[]), :res, :crs, CAST(:q AS jsonb), :rs)
            RETURNING provenance_uid::text""",
            g=gen_uid, s=f"m3:{name}", l=name, o=origin, b="{external_reference}",
            src=lay["source_id"], sc=f"m3_gate:{lay['gate']}", ref=lay["dataset"], r=run, rk=kind,
            m="M3 acquisition / derivation + dev/m3qa validation", lim=_arr(lims), res=lay.get("resolution_m"), crs=lay.get("crs"),
            q=json.dumps({"m3_gate": lay["gate"], "own_gate": lay.get("own_gate"), "gate_checks": lay["gate_checks"],
                          "failing_checks": lay.get("failing_checks") or [], "dependencies": lay.get("dependencies") or {},
                          "accepted": ok, "approvals": lay.get("approvals") or [], "units": lay.get("units"),
                          "nodata": lay.get("nodata"), "uncertainty": lay.get("uncertainty"),
                          **({"internal_use": lay.get("internal_use"), "distribution": dist} if dist else {})}),
            rs=review_state(doc["layers"], name)).scalar()
    _rows(conn, """INSERT INTO processing_input (run_uid, input_path, sha256, bytes, role)
                   SELECT CAST(x.r AS uuid), x.p, x.h, x.b, 'source_file' FROM jsonb_to_recordset(CAST(:rows AS jsonb))
                       AS x(r text, p text, h text, b bigint)""", inputs)
    return out


_SUB_T = {}


def _admin_units(conn, doc: dict, prov: Dict[str, str], gates: Dict[str, str]) -> Dict[str, str]:
    """Kenya + 47 counties keyed by the geoBoundaries (ISO 3166-2) code; OCHA PCODEs as crosswalk rows;
    one boundary version per source. Nothing is written unless the operational boundary layer is accepted;
    a source's codes and geometries need that source's own acceptance too."""
    if not accepted(doc["layers"], OPERATIONAL_BOUNDARY):
        return {}
    _x(conn, "INSERT INTO admin_unit (code, level, name) VALUES (:c, 'country', 'Kenya') ON CONFLICT (code) DO NOTHING", c=COUNTRY_CODE)
    country = _x(conn, "SELECT admin_unit_uid::text FROM admin_unit WHERE code = :c", c=COUNTRY_CODE).scalar()
    gb = sorted((b for b in doc["boundaries"] if b["source"] == "geoboundaries"), key=lambda b: b["code"])
    _rows(conn, """INSERT INTO admin_unit (code, level, name, parent_uid)
                   SELECT x.c, 'county', x.n, CAST(:p AS uuid) FROM jsonb_to_recordset(CAST(:rows AS jsonb)) AS x(c text, n text)
                   ON CONFLICT (code) DO NOTHING""", [{"c": b["code"], "n": b["name"]} for b in gb], p=country)
    units = dict(_x(conn, "SELECT code, admin_unit_uid::text FROM admin_unit WHERE code = ANY(:c)", c=[b["code"] for b in gb]).all())
    cross = {c["ocha_pcode"]: c for c in doc.get("crosswalk", []) if c.get("ocha_pcode")}
    versions = {"geoboundaries": doc["layers"]["boundaries_geoboundaries"], "ocha": doc["layers"]["boundaries_ocha"]}
    codes, geoms = [], []
    for b in sorted(doc["boundaries"], key=lambda b: (b["source"], b["code"])):
        layer = "boundaries_geoboundaries" if b["source"] == "geoboundaries" else "boundaries_ocha"
        lay = versions[b["source"]]
        if not accepted(doc["layers"], layer):
            continue
        if b["source"] == "geoboundaries":
            unit, method, iou = units[b["code"]], "source of the operational code", None
        else:
            c = cross.get(b["code"])
            if not c:
                continue
            unit, method, iou = units[c["geoboundaries_code"]], "spatial max-IoU crosswalk", c["iou"]
        ver = next(iter(sorted({doc["files"][p]["source_version"] for p in lay["inputs"] if doc["files"][p].get("source_version")})), "UNKNOWN")
        codes.append({"u": unit, "s": lay["source_id"], "v": ver, "c": b["code"], "n": b["name"], "m": method, "i": iou, "p": prov[layer]})
        geoms.append({"u": unit, "s": lay["source_id"], "o": len(geoms), "g": json.dumps(b["geometry"]), "p": prov[layer]})
    _rows(conn, """INSERT INTO admin_unit_source_code (admin_unit_uid, source_id, source_version, source_code, source_name,
                       match_method, match_iou, provenance_uid)
                   SELECT CAST(x.u AS uuid), x.s, x.v, x.c, x.n, x.m, x.i, CAST(x.p AS uuid)
                     FROM jsonb_to_recordset(CAST(:rows AS jsonb)) AS x(u text, s text, v text, c text, n text, m text, i double precision, p text)
                   ON CONFLICT (source_id, source_version, source_code) DO NOTHING""", codes)
    import time as _t
    _t0 = _t.perf_counter()
    res = _rows(conn, """
        WITH x AS (SELECT CAST(r.u AS uuid) AS u, r.s, r.o, CAST(r.p AS uuid) AS p,
                          ST_Multi(ST_SetSRID(ST_GeomFromGeoJSON(r.g), 4326)) AS geom
                     FROM jsonb_to_recordset(CAST(:rows AS jsonb)) AS r(u text, s text, o int, g text, p text)),
             n AS (SELECT x.* FROM x WHERE NOT EXISTS (
                      SELECT 1 FROM admin_boundary_version v JOIN provenance pp ON pp.provenance_uid = v.provenance_uid
                       WHERE v.admin_unit_uid = x.u AND pp.source_id = x.s AND ST_OrderingEquals(v.geom, x.geom))),
             m AS (SELECT admin_unit_uid, max(version) AS mv FROM admin_boundary_version GROUP BY 1)
        INSERT INTO admin_boundary_version (admin_unit_uid, version, geom, provenance_uid, legal_status, valid_from)
        SELECT n.u, COALESCE(m.mv, 0) + row_number() OVER (PARTITION BY n.u ORDER BY n.o), n.geom, n.p, 'derived', CURRENT_DATE
          FROM n LEFT JOIN m ON m.admin_unit_uid = n.u
        RETURNING boundary_uid""", geoms)
    if res is not None:
        res.all()
    _SUB_T["boundary_versions"] = _t.perf_counter() - _t0
    return units


def _catchments_and_extents(conn, gen_uid, doc, prov, gates, units) -> Dict[str, int]:
    n = {"catchments": 0, "extents": 0}
    if accepted(doc["layers"], "hydrobasins_l12") and units:
        rows = [{"lv": c["level"], "id": c["hybas_id"], "nd": c["next_down"], "mb": c["main_bas"], "pf": c["pfaf_id"], "sa": c["sub_area_km2"],
                 "ua": c["up_area_km2"], "g": json.dumps(c["geometry"])} for c in doc["catchments"]]
        _rows(conn, """INSERT INTO hydro_catchment (generation_uid, level, hybas_id, next_down, main_bas, pfaf_id, sub_area_km2, up_area_km2,
                           geom, provenance_uid)
                       SELECT CAST(:g AS uuid), x.lv, x.id, x.nd, x.mb, x.pf, x.sa, x.ua, ST_Multi(ST_SetSRID(ST_GeomFromGeoJSON(x.g), 4326)),
                              CAST(:p AS uuid)
                         FROM jsonb_to_recordset(CAST(:rows AS jsonb))
                           AS x(lv smallint, id bigint, nd bigint, mb bigint, pf bigint, sa double precision, ua double precision, g text)""",
              rows, g=gen_uid, p=prov["hydrobasins_l12"])
        n["catchments"] = len(rows)
    gate = doc["layers"]["processing_extents"]["gate"]
    if accepted(doc["layers"], "processing_extents"):
        rows = []
        for e in doc["extents"]:
            if e.get("gate") != gate or e["iso"] not in units:
                continue
            bm = e.get("buffer_ground_m") or {}
            rows.append({"u": units[e["iso"]], "g": json.dumps(e["geometry"]), "b": "{" + ",".join(map(str, e["basin_ids"])) + "}",
                         "bm": e["buffer_m"], "meth": e.get("buffer_method") or "UNRECORDED", "mn": bm.get("min_m"), "mx": bm.get("max_m"),
                         "a": json.dumps({"attributes": e.get("attributes"), "status": e.get("status"), "boundary_policy": e.get("boundary_policy"),
                                          "buffer_ground_m": bm, "approvals": doc["layers"]["processing_extents"].get("approvals") or [],
                                          "dependencies": doc["layers"]["processing_extents"].get("dependencies") or {}})})
        _rows(conn, """INSERT INTO processing_extent (generation_uid, admin_unit_uid, geom, boundary_source_id, hydrobasins_level, basin_ids,
                           buffer_m, buffer_method, buffer_ground_min_m, buffer_ground_max_m, status, qa_gate, acceptance, provenance_uid)
                       SELECT CAST(:g AS uuid), CAST(x.u AS uuid), ST_Multi(ST_SetSRID(ST_GeomFromGeoJSON(x.geom), 4326)),
                              'm3.geoboundaries_ken_adm1', 12, CAST(x.b AS bigint[]), x.bm, x.meth, x.mn, x.mx, 'PROVISIONAL', :q,
                              CAST(x.a AS jsonb), CAST(:p AS uuid)
                         FROM jsonb_to_recordset(CAST(:rows AS jsonb))
                           AS x(u text, geom text, b text, bm double precision, meth text, mn double precision, mx double precision, a text)""",
              [{**r, "geom": r.pop("g")} for r in rows], g=gen_uid, q=gate, p=prov["processing_extents"])
        n["extents"] = len(rows)
    return n


def _rivers(conn, gen_uid, doc, prov, units, n_catchments) -> Dict[str, int]:
    """HydroRIVERS reaches (source attribution kept) and the dispositions of catchments without an attributed reach."""
    n = {"rivers": 0, "catchment_river_status": 0}
    if doc["format"] != BUNDLE_FORMAT or not units or not accepted(doc["layers"], "hydrorivers"):
        return n
    rows = [{"id": r["hyriv_id"], "nd": r["next_down"], "mr": r["main_riv"], "hb": r["hybas_l12"], "lk": r["length_km"],
             "up": r["upland_skm"], "os": r["ord_stra"], "sel": r["basin_selected"], "g": json.dumps(r["geometry"])} for r in doc["rivers"]]
    _rows(conn, """INSERT INTO hydro_river (generation_uid, hyriv_id, next_down, main_riv, hybas_l12, length_km, upland_skm, ord_stra,
                       basin_selected, geom, provenance_uid)
                   SELECT CAST(:g AS uuid), x.id, x.nd, x.mr, x.hb, x.lk, x.up, x.os, x.sel,
                          ST_Multi(ST_SetSRID(ST_GeomFromGeoJSON(x.g), 4326)), CAST(:p AS uuid)
                     FROM jsonb_to_recordset(CAST(:rows AS jsonb))
                       AS x(id bigint, nd bigint, mr bigint, hb bigint, lk double precision, up double precision, os smallint, sel boolean, g text)""",
          rows, g=gen_uid, p=prov["hydrorivers"])
    n["rivers"] = len(rows)
    if n_catchments:
        appr = [a for a in doc["layers"]["hydrorivers"].get("approvals") or [] if a.startswith("hydrorivers_unattributed_catchments")]
        st = []
        for s in doc["catchment_river_status"]:
            if s["explained_by_upland_lt_10km2"]:
                disp = "no attributed reach — below the HydroRIVERS extraction threshold (UP_AREA < 10 km²)"
            else:
                disp = ("no HydroRIVERS reach attributed in the acquired version — owner-approved data-source limitation; absence of an "
                        "attributed reach does not establish the absence of a physical watercourse")
            st.append({"id": s["hybas_id"], "c": doc["counties_operational_codes"][s["county"]], "a": s["attributed_reaches"],
                       "x": json.dumps(s["geometric_crossings_by_other_basins_reaches"]), "d": disp,
                       "ar": None if s["explained_by_upland_lt_10km2"] else (appr[0] if appr else None)})
        _rows(conn, """INSERT INTO hydro_catchment_river_status (generation_uid, level, hybas_id, county_code, attributed_reaches,
                           geometric_crossings, disposition, approval_ref, provenance_uid)
                       SELECT CAST(:g AS uuid), 12, x.id, x.c, x.a, CAST(x.x AS jsonb), x.d, x.ar, CAST(:p AS uuid)
                         FROM jsonb_to_recordset(CAST(:rows AS jsonb)) AS x(id bigint, c text, a int, x text, d text, ar text)""",
              st, g=gen_uid, p=prov["hydrorivers"])
        n["catchment_river_status"] = len(st)
    return n


def _raster_assets(conn, gen_uid, doc, prov, units) -> int:
    if doc["format"] != BUNDLE_FORMAT or not units:
        return 0
    rows = [{"l": a["layer"], "ds": a["dataset"], "ar": a["area"], "p": a["path"], "h": a["sha256"], "b": a["bytes"], "crs": a["crs"],
             "x0": a["bbox_wgs84"][0], "y0": a["bbox_wgs84"][1], "x1": a["bbox_wgs84"][2], "y1": a["bbox_wgs84"][3],
             "lo": a["period"][0], "hi": a["period"][1], "at": json.dumps(a["attributes"]), "pv": prov[a["layer"]]}
            for a in doc["raster_assets"] if accepted(doc["layers"], a["layer"])]
    _rows(conn, """INSERT INTO raster_asset (generation_uid, layer, dataset, storage_area, rel_path, sha256, bytes, crs, footprint, period,
                       attributes, provenance_uid)
                   SELECT CAST(:g AS uuid), x.l, x.ds, x.ar, x.p, x.h, x.b, x.crs, ST_MakeEnvelope(x.x0, x.y0, x.x1, x.y1, 4326),
                          daterange(x.lo, x.hi, '[)'), CAST(x.at AS jsonb), CAST(x.pv AS uuid)
                     FROM jsonb_to_recordset(CAST(:rows AS jsonb))
                       AS x(l text, ds text, ar text, p text, h text, b bigint, crs text, x0 double precision, y0 double precision,
                            x1 double precision, y1 double precision, lo date, hi date, at text, pv text)""", rows, g=gen_uid)
    return len(rows)


def _coverage(conn, gen_uid, doc, gates, units) -> int:
    if not units:
        return 0
    cty = doc["counties_operational_codes"]
    rows = []
    for c in doc["coverage"]:
        layer = c["layer"]
        if layer not in COVERAGE_LAYERS or cty.get(c["county"]) not in units:
            continue
        gate = gates[layer]
        ok = accepted(doc["layers"], layer)
        state = COVERAGE_STATE[gate] if ok else "processed_awaiting_qc"
        lims = list(doc["layers"][layer].get("limitations") or [])
        if not ok:
            lims.append(f"M3 gate {gate} (not accepted): {', '.join(doc['layers'][layer].get('failing_checks') or []) or 'dependency not accepted'}")
        for dim, frac in (("geographic", c.get("coverage_pct")), ("quality", None if c.get("nodata_pct") is None
                                                                    else 100.0 - c["nodata_pct"])):
            if frac is None:
                continue
            rows.append({"l": f"{layer}:{c['zone']}", "u": units[cty[c["county"]]], "d": dim, "s": state, "f": min(1.0, max(0.0, frac / 100.0)),
                         "e": f"m3qa bundle {doc['bundle_sha256'][:16]}: {c['county']} {c['zone']}", "lim": _arr(lims)})
    _rows(conn, """INSERT INTO coverage_record (layer, admin_unit_uid, dimension, state, fraction, origin_basis, generation_uid,
                       evaluated_at, evidence_ref, limitations)
                   SELECT x.l, CAST(x.u AS uuid), CAST(x.d AS coverage_dimension), CAST(x.s AS coverage_state), x.f,
                          '{external_reference}', CAST(:g AS uuid), now(), x.e, CAST(x.lim AS text[])
                     FROM jsonb_to_recordset(CAST(:rows AS jsonb))
                       AS x(l text, u text, d text, s text, f double precision, e text, lim text)""", rows, g=gen_uid)
    return len(rows)


def ingest(engine, doc: dict, *, check_ready: bool = True) -> dict:
    from PE.twin import schema_check
    with engine.begin() as conn:
        if check_ready:
            found = schema_check.ready(conn)
            if found:
                raise Refused("twin database not ready: " + "; ".join(found[:8]))
        gen_uid, new = _register(conn, doc)
        if not new:
            return {"generation_uid": gen_uid, "registered": False, "status": "already ingested"}
        import time as _t
        tm, t0 = {}, _t.perf_counter()

        def lap(k):
            nonlocal t0
            t1 = _t.perf_counter()
            tm[k] = t1 - t0
            t0 = t1
        gates = {k: v["gate"] for k, v in doc["layers"].items()}
        prov = _layer_provenance(conn, gen_uid, doc); lap("provenance_and_inputs")
        units = _admin_units(conn, doc, prov, gates); lap("admin_units_boundaries")
        n = _catchments_and_extents(conn, gen_uid, doc, prov, gates, units); lap("catchments_extents")
        n.update(_rivers(conn, gen_uid, doc, prov, units, n["catchments"])); lap("rivers")
        n["raster_assets"] = _raster_assets(conn, gen_uid, doc, prov, units); lap("raster_assets")
        n["coverage_records"] = _coverage(conn, gen_uid, doc, gates, units); lap("coverage")
        n["timings_s"] = {**tm, **{f"admin_units_boundaries.{k}": v for k, v in _SUB_T.items()}}
        n["input_files"] = sum(len(v["inputs"]) for v in doc["layers"].values())
        n["admin_units"] = len(units)
        return {"generation_uid": gen_uid, "registered": True, "gates": gates,
                "accepted_layers": sorted(k for k in doc["layers"] if accepted(doc["layers"], k)), **n}


VERIFY = {
    "boundary_rows_without_source_and_version": """
        SELECT count(*) FROM admin_boundary_version b JOIN provenance p ON p.provenance_uid = b.provenance_uid
         WHERE p.source_id IS NULL OR NOT EXISTS (SELECT 1 FROM admin_unit_source_code s
                WHERE s.admin_unit_uid = b.admin_unit_uid AND s.source_id = p.source_id AND s.source_version <> '')""",
    "catchments_without_provenance": "SELECT count(*) FROM hydro_catchment c LEFT JOIN provenance p USING (provenance_uid) WHERE p.provenance_uid IS NULL",
    "extents_not_containing_their_catchments": """
        SELECT count(*) FROM processing_extent e JOIN hydro_catchment c ON c.generation_uid = e.generation_uid AND c.hybas_id = ANY (e.basin_ids)
         WHERE ST_Area(ST_Difference(c.geom, e.geom)::geography) > 1""",
    "m3_layers_without_hashed_inputs": """
        SELECT count(*) FROM provenance p WHERE p.scope LIKE 'm3:%'
           AND NOT EXISTS (SELECT 1 FROM processing_input i WHERE i.run_uid = p.run_uid)""",
    "coverage_validated_without_accepted_gate": """
        SELECT count(*) FROM coverage_record c JOIN dataset_generation g USING (generation_uid)
          JOIN provenance p ON p.generation_uid = g.generation_uid AND p.layer = split_part(c.layer, ':', 1)
         WHERE c.state IN ('validated', 'validated_with_limitations') AND p.review_state NOT IN ('auto_checked', 'reviewed')""",
    "accepted_records_from_unaccepted_layers": """
        SELECT (SELECT count(*) FROM admin_boundary_version b JOIN provenance p USING (provenance_uid) WHERE p.scope LIKE 'm3:%'
                   AND p.review_state = 'unreviewed')
             + (SELECT count(*) FROM hydro_catchment c JOIN provenance p USING (provenance_uid) WHERE p.review_state = 'unreviewed')
             + (SELECT count(*) FROM processing_extent e JOIN provenance p USING (provenance_uid) WHERE p.review_state = 'unreviewed')
             + (SELECT count(*) FROM admin_unit_source_code s JOIN provenance p USING (provenance_uid) WHERE p.review_state = 'unreviewed')
             + (SELECT count(*) FROM hydro_river r JOIN provenance p USING (provenance_uid) WHERE p.review_state = 'unreviewed')
             + (SELECT count(*) FROM hydro_catchment_river_status s JOIN provenance p USING (provenance_uid) WHERE p.review_state = 'unreviewed')
             + (SELECT count(*) FROM raster_asset a JOIN provenance p USING (provenance_uid) WHERE p.review_state = 'unreviewed')""",
    "rivers_without_provenance": "SELECT count(*) FROM hydro_river r LEFT JOIN provenance p USING (provenance_uid) WHERE p.provenance_uid IS NULL",
    "unattributed_status_for_catchments_with_attributed_reaches": """
        SELECT count(*) FROM hydro_catchment_river_status s
         WHERE EXISTS (SELECT 1 FROM hydro_river r WHERE r.generation_uid = s.generation_uid AND r.hybas_l12 = s.hybas_id)""",
    "unattributed_catchments_without_owner_approval": """
        SELECT count(*) FROM hydro_catchment_river_status s WHERE s.disposition LIKE '%owner-approved%' AND s.approval_ref IS NULL""",
    "raster_assets_not_in_hashed_inputs": """
        SELECT count(*) FROM raster_asset a JOIN provenance p USING (provenance_uid)
         WHERE NOT EXISTS (SELECT 1 FROM processing_input i WHERE i.run_uid = p.run_uid AND i.sha256 = a.sha256
                             AND (i.input_path = a.rel_path OR i.input_path = 'derived:' || a.rel_path))""",
    "limitations_accepted_without_owner_approval": """
        SELECT count(*) FROM provenance p WHERE p.scope LIKE 'm3:%' AND p.source_classification = 'm3_gate:PASS_WITH_LIMITATIONS'
           AND (p.review_state = 'auto_checked'
                OR (p.review_state = 'reviewed' AND jsonb_array_length(COALESCE(p.quality -> 'approvals', '[]'::jsonb)) = 0))""",
    "unaccepted_gates_marked_reviewed": """
        SELECT count(*) FROM provenance p WHERE p.scope LIKE 'm3:%' AND p.review_state IN ('auto_checked', 'reviewed')
           AND (p.source_classification NOT IN ('m3_gate:PASS', 'm3_gate:PASS_WITH_LIMITATIONS')
                OR (p.quality ->> 'accepted')::boolean IS NOT TRUE)""",
    "extents_with_unaccepted_dependencies": """
        SELECT count(*) FROM processing_extent e JOIN provenance pe ON pe.provenance_uid = e.provenance_uid
          JOIN provenance d ON d.generation_uid = pe.generation_uid
                           AND d.layer IN (SELECT jsonb_object_keys(pe.quality -> 'dependencies'))
         WHERE d.review_state NOT IN ('auto_checked', 'reviewed')""",
}


def verify(engine) -> Dict[str, int]:
    with engine.connect() as conn:
        return {k: int(conn.execute(text(q)).scalar()) for k, q in VERIFY.items()}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m PE.twin.ingest_m3", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("bundle", type=Path)
    ap.add_argument("--verify-only", action="store_true")
    a = ap.parse_args(argv)
    from PE.twin import db
    try:
        eng = db.runtime_engine(verify=True, application_name="twin-ingest-m3")
    except (db.ConfigurationError, db.NotReady) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    try:
        out = {}
        if not a.verify_only:
            out["ingest"] = ingest(eng, load_bundle(a.bundle), check_ready=False)
        out["verification"] = verify(eng)
    except Refused as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 1
    except SQLAlchemyError as exc:
        detail = getattr(exc, "orig", None) or exc
        print(f"error: {type(detail).__name__}: {str(detail).strip()}", file=sys.stderr)
        return 2
    finally:
        eng.dispose()
    print(json.dumps(out, indent=2, default=str))
    return 1 if any(out["verification"].values()) else 0


if __name__ == "__main__":
    sys.exit(main())
