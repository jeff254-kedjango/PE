"""M8 flood layers in the twin API: coverage states, scenario metadata of the registered screening products, and what
is known at a location — never a hazard value.

    GET /v1/flood/coverage     every flood layer × county: its coverage state per dimension (ADR-0009), where the state
                               comes from (a coverage record, or the flood contract when no record exists), the reason,
                               the acquisition status and the external dependency of a layer that has no data
    GET /v1/flood/products     the registered screening products with their scenario contract: scenario and date, return
                               period (or "not established"), validation status, resolution label, CRS, units, NoData,
                               model and run, checksum, limitations
    GET /v1/flood/at           for a point: the county (or that the point is outside the served counties) and, per
                               layer, the coverage state and why no value is given

Fail closed, by construction:
  * no route returns a hazard value. A layer whose state is not validated answers with that STATE (ADR-0009), and the
    text that this is not a statement of low or no hazard; a validated layer's values are not served here either;
  * a layer × county without any coverage record is answered from the flood contract (twin/flood_contract.py) — not
    acquired / unavailable / acquired-but-unprocessed — never with silence, never with zero;
  * a coverage record that says "validated" is believed only when a product with a MEASURED CSI against independent
    real evidence stands behind it; otherwise the answer is `inconsistent_validation_record` and the value is withheld;
  * a point outside the three counties has no coverage: the answer says so.

Every route needs the Weespas session (auth.authenticate), like the rest of /v1. Product files are never served: the
distribution of products derived from the Copernicus DEM and HydroSHEDS is not cleared.
"""
from __future__ import annotations

from typing import Optional

from fastapi import Depends, Query

from PE.twin import flood_contract as C

from .auth import Principal, authenticate
from .errors import ApiError

_PRODUCTS_SQL = """
    SELECT f.product_uid::text, f.layer, u.code, u.name, f.product_class, f.resolution_m, f.resolution_label, f.crs,
           f.units, f.nodata, f.scenario_id, f.scenario, lower(f.scenario_date)::text, upper(f.scenario_date)::text,
           f.return_period, f.return_period_basis, f.validation_status, f.validation_evidence_class, f.validation_method,
           f.validation_evidence_ref, f.csi, f.model_id, f.model_version, f.run_id, f.storage_area, f.rel_path, f.sha256, f.bytes,
           f.limitations, f.attributes, g.external_generation_id, f.recorded_at, ST_AsGeoJSON(f.footprint)::json
      FROM flood_product f JOIN admin_unit u USING (admin_unit_uid)
      JOIN dataset_generation g USING (generation_uid)
     WHERE (%s::text IS NULL OR u.code = %s) AND (%s::text IS NULL OR f.layer = %s)
     ORDER BY f.recorded_at DESC, f.layer, u.code, f.scenario_id LIMIT %s"""


def _product(r) -> dict:
    a = r[29] or {}
    return {"product_uid": r[0], "layer": r[1], "county": r[2], "county_name": r[3], "product_class": r[4],
            "label": "REGIONAL SCREENING" if r[6] == "regional" else "SCREENING",
            "resolution_m": r[5], "resolution_label": r[6], "crs": r[7], "units": r[8], "nodata": r[9],
            "scenario": {"id": r[10], **(r[11] or {})}, "scenario_date": {"start": r[12], "end": r[13]},
            "return_period": r[14], "return_period_basis": r[15],
            "validation": {"status": r[16], "evidence_class": r[17], "method": r[18], "evidence_ref": r[19], "csi": r[20]},
            "model": {"id": r[21], "version": r[22]}, "run_id": r[23],
            "file": {"storage_area": r[24], "rel_path": r[25], "sha256": r[26], "bytes": r[27],
                     "served": False, "note": "distribution not cleared — files are not served"},
            "limitations": list(r[28] or []), "quantity": a.get("quantity"), "title": a.get("title"),
            "extent": a.get("extent"), "inputs": a.get("inputs"), "statements": a.get("statements"), "stats": a.get("stats"),
            "generation": r[30], "recorded_at": r[31], "footprint": r[32]}


def _county(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    if value not in C.COUNTIES:
        raise ApiError(422, "invalid_input", "county is one of " + ", ".join(sorted(C.COUNTIES)))
    return value


def _layer(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    if value not in C.LAYERS:
        raise ApiError(422, "invalid_input", "layer is not a flood layer of this API")
    return value


def coverage(cur, county: Optional[str] = None, layer: Optional[str] = None) -> list:
    """One entry per flood layer × county. `state` is the state a consumer must act on; `value` is always withheld
    or not served."""
    cur.execute("""SELECT c.layer, u.code, c.dimension::text, c.state::text, c.fraction, c.evaluated_at, c.evidence_ref,
                          c.limitations, c.generation_uid::text
                     FROM v_coverage_current c JOIN admin_unit u USING (admin_unit_uid)
                    WHERE c.layer LIKE 'flood\\_%%' AND u.code = ANY(%s)""", (list(C.COUNTIES),))
    recorded: dict = {}
    for lay, code, dim, state, frac, at, ref, lims, gen in cur.fetchall():
        recorded.setdefault((lay, code), {})[dim] = {"state": state, "fraction": frac, "evaluated_at": at, "evidence_ref": ref,
                                                     "limitations": list(lims or []), "generation_uid": gen}
    cur.execute("""SELECT f.layer, u.code, f.generation_uid::text, count(*),
                          count(*) FILTER (WHERE f.validation_status = 'MEASURED' AND f.validation_evidence_class = 'independent_real'
                                             AND f.csi >= %s)
                     FROM flood_product f JOIN admin_unit u USING (admin_unit_uid) GROUP BY 1, 2, 3""", (C.CSI_THRESHOLD,))
    products: dict = {}
    for lay, code, gen, n, measured in cur.fetchall():
        e = products.setdefault((lay, code), {"count": 0, "measured_generations": set()})
        e["count"] += n
        if measured:
            e["measured_generations"].add(gen)
    out = []
    for lay, spec in sorted(C.LAYERS.items()):
        if layer and lay != layer:
            continue
        for iso, name in sorted(C.COUNTIES.items()):
            if county and iso != county:
                continue
            dims = recorded.get((lay, iso))
            prod = products.get((lay, iso), {"count": 0, "measured_generations": set()})
            default = C.default_state(lay, iso)
            if not dims:
                state, source = default["state"], "flood_contract_default"
                entry = {"reason": default["reason"], "acquisition_status": default.get("acquisition_status"),
                         "external_dependency": default.get("external_dependency"), "dimensions": {}}
            else:
                source = "coverage_record"
                states = [dims[d]["state"] for d in C.DIMENSIONS if d in dims]
                weakest = [s for s in states if s not in C.DISCLOSABLE_STATES]
                complete = all(d in dims for d in C.DIMENSIONS)
                if weakest:
                    state = weakest[0]
                elif not complete:
                    state = default["state"]
                elif not all(dims[d]["generation_uid"] in prod["measured_generations"] for d in C.DIMENSIONS):
                    # "validated" without a measured, independent validation behind it is not believed
                    state, source = "inconsistent_validation_record", "coverage_record_refused"
                else:
                    state = "validated_with_limitations" if "validated_with_limitations" in states else "validated"
                # a layer × county WITHOUT a product keeps saying why it has none, and what it depends on
                no_product = prod["count"] == 0
                entry = {"reason": default["reason"] if no_product else None,
                         "acquisition_status": default.get("acquisition_status") if no_product else None,
                         "external_dependency": default.get("external_dependency") if no_product else None,
                         "dimensions": {d: {k: v for k, v in dims[d].items() if k != "generation_uid"} for d in C.DIMENSIONS if d in dims}}
            out.append({"layer": lay, "title": spec["title"], "kind": spec["kind"], "units": spec["units"],
                        "catalogue_sources": spec["sources"], "county": iso, "county_name": name, "state": state,
                        "state_source": source, "products": prod["count"], **entry, **C.disclosure(state)})
    return out


def register(app, settings, *, reading, responses=None) -> None:
    @app.get("/v1/flood/coverage", tags=["flood"], responses=responses,
             summary="Coverage state of every flood layer per county — the state, never a hazard value")
    def flood_coverage(p: Principal = Depends(authenticate), county: Optional[str] = Query(None, max_length=10),
                       layer: Optional[str] = Query(None, max_length=80)):
        with reading() as cur:
            rows = coverage(cur, _county(county), _layer(layer))
        return {"statement": C.STATEMENT, "counties": C.COUNTIES, "dimensions": list(C.DIMENSIONS),
                "disclosable_states": list(C.DISCLOSABLE_STATES), "coverage": rows}

    @app.get("/v1/flood/products", tags=["flood"], responses=responses,
             summary="Registered flood screening products with their scenario contract (metadata only)")
    def flood_products(p: Principal = Depends(authenticate), county: Optional[str] = Query(None, max_length=10),
                       layer: Optional[str] = Query(None, max_length=80), limit: int = Query(100, ge=1, le=500)):
        county, layer = _county(county), _layer(layer)
        with reading() as cur:
            cur.execute(_PRODUCTS_SQL, (county, county, layer, layer, limit))
            rows = [_product(r) for r in cur.fetchall()]
            states = {(c["layer"], c["county"]): c for c in coverage(cur, county, layer)}
        for r in rows:
            c = states[(r["layer"], r["county"])]
            r["coverage_state"] = c["state"]
            r.update({k: c[k] for k in ("value", "value_status", "value_reason")})
        return {"statement": C.STATEMENT, "products": rows, "count": len(rows), "limit": limit}

    @app.get("/v1/flood/at", tags=["flood"], responses=responses,
             summary="What is known about flood layers at a point: the coverage state per layer — never a hazard value")
    def flood_at(p: Principal = Depends(authenticate), lon: float = Query(..., ge=-180, le=180),
                 lat: float = Query(..., ge=-90, le=90), layer: Optional[str] = Query(None, max_length=80)):
        layer = _layer(layer)
        with reading() as cur:
            cur.execute("""SELECT DISTINCT u.code FROM admin_boundary_version b JOIN admin_unit u USING (admin_unit_uid)
                            WHERE u.code = ANY(%s) AND ST_Covers(b.geom, ST_SetSRID(ST_MakePoint(%s, %s), 4326)) ORDER BY 1""",
                        (list(C.COUNTIES), lon, lat))
            codes = [r[0] for r in cur.fetchall()]
            if not codes:
                return {"statement": C.STATEMENT, "point": {"lon": lon, "lat": lat, "crs": "EPSG:4326"}, "counties": [],
                        "coverage_state": "no_coverage_record", "layers": [], **C.disclosure(None),
                        "note": "the point is outside the counties this twin holds flood layers for (or their boundaries "
                                "are not ingested): nothing is known here, which is not a statement of low or no flood hazard"}
            rows = [c for code in codes for c in coverage(cur, code, layer)]
        return {"statement": C.STATEMENT, "point": {"lon": lon, "lat": lat, "crs": "EPSG:4326"}, "counties": codes,
                "layers": [{k: c[k] for k in ("layer", "title", "county", "state", "state_source", "reason", "acquisition_status",
                                              "external_dependency", "products", "value", "value_status", "value_reason")}
                           for c in rows],
                "note": "states are per county (regional screening); no value is given for the point"}
