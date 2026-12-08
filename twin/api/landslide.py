"""M9 landslide layers in the twin API: coverage states, metadata of the registered terrain screening products, and
what is known at a location — never a susceptibility value, never a class, never a product file.

    GET /v1/landslide/coverage   every landslide layer × county: its coverage state per dimension (ADR-0009), where the
                                 state comes from (a coverage record, or the landslide contract when no record
                                 exists), the reason, the acquisition status and the external dependency of a layer
                                 that has no data
    GET /v1/landslide/products   the registered screening products with their contract: labels (REGIONAL, PROVISIONAL,
                                 UNVALIDATED), scenario and epoch, validation status (NOT VERIFIED — DATA-BLOCKED),
                                 resolution, CRS, units, NoData, model and run, checksum, method, inputs, limitations
    GET /v1/landslide/at         for a point: the county (or that the point is outside the served counties) and, per
                                 layer, the coverage state and why no value is given

Fail closed, by construction:
  * no route returns a susceptibility value or an index value. Every answer carries the coverage STATE (ADR-0009) and
    the text that a missing value is not low susceptibility and not a stable slope;
  * a layer × county without any coverage record is answered from the landslide contract — not acquired / unavailable /
    acquired-but-unprocessed — never with silence, never with zero;
  * NO landslide layer can be validated in this version (twin/landslide_contract.py rule 3). A coverage record that
    says 'validated' or 'validated_with_limitations' is NOT BELIEVED, whoever wrote it and whatever stands beside it:
    the answer is `inconsistent_validation_record` and the value stays withheld. (The database refuses such a record
    in the first place — migration 0025; this is the second lock.);
  * a product row is disclosed as NOT VERIFIED whatever it holds; a row that held anything else is reported as
    inconsistent, never as validated;
  * a point outside the three counties has no coverage: the answer says so.

Every route needs the Weespas session (auth.authenticate), like the rest of /v1. Product files are never served: the
distribution of products derived from the Copernicus DEM and HydroSHEDS is not cleared.
"""
from __future__ import annotations

from typing import Optional

from fastapi import Depends, Query

from PE.twin import landslide_contract as C

from .auth import Principal, authenticate
from .errors import ApiError

_PRODUCTS_SQL = """
    SELECT f.product_uid::text, f.layer, u.code, u.name, f.product_class, f.resolution_m, f.resolution_label, f.crs,
           f.units, f.nodata, f.scenario_id, f.scenario, lower(f.scenario_date)::text, upper(f.scenario_date)::text,
           f.kind, f.labels, f.validation_status, f.validation_evidence_class, f.validation_method, f.validation_reason,
           f.auc, f.model_id, f.model_version, f.run_id, f.storage_area, f.rel_path, f.sha256, f.bytes,
           f.limitations, f.attributes, g.external_generation_id, f.recorded_at, ST_AsGeoJSON(f.footprint)::json,
           f.surface_model
      FROM landslide_product f JOIN admin_unit u USING (admin_unit_uid)
      JOIN dataset_generation g USING (generation_uid)
     WHERE (%s::text IS NULL OR u.code = %s) AND (%s::text IS NULL OR f.layer = %s)
     ORDER BY f.recorded_at DESC, f.layer, u.code, f.scenario_id LIMIT %s"""


def _product(r) -> dict:
    a = r[29] or {}
    # what the row holds is a declaration; this API states the validation of the version, not of the row
    claims = r[16] != C.NOT_VERIFIED or r[17] != "none" or r[20] is not None or list(r[15] or []) != list(C.LABELS)
    return {"product_uid": r[0], "layer": r[1], "county": r[2], "county_name": r[3], "product_class": r[4], "kind": r[14],
            "label": "REGIONAL · PROVISIONAL · UNVALIDATED", "labels": list(C.LABELS),
            "resolution_m": r[5], "resolution_label": r[6], "crs": r[7], "units": r[8], "nodata": r[9],
            "surface_model": r[33], "surface_note": "Digital SURFACE Model (buildings and canopy included) — not bare earth",
            "scenario": {"id": r[10], **(r[11] or {})}, "scenario_date": {"start": r[12], "end": r[13]},
            "validation": {"status": C.NOT_VERIFIED, "gate": C.VALIDATION_GATE, "evidence_class": "none", "auc": None,
                           "method": r[18], "reason": r[19], "provisional_target_auc": C.AUC_TARGET_PROVISIONAL,
                           "target_status": "provisional (05 §6.7) — not an Owner-approved acceptance threshold"},
            "record_consistent": not claims,
            "model": {"id": r[21], "version": r[22]}, "run_id": r[23],
            "file": {"storage_area": r[24], "rel_path": r[25], "sha256": r[26], "bytes": r[27],
                     "served": False, "note": "distribution not cleared — files are not served"},
            "limitations": list(r[28] or []), "quantity": a.get("quantity"), "title": a.get("title"), "method": a.get("method"),
            "extent": a.get("extent"), "inputs": a.get("inputs"), "statements": a.get("statements"),
            "coverage_statistics": {k: (a.get("stats") or {}).get(k) for k in
                                    ("valid_cells", "domain_cells", "nodata_cells_in_domain", "valid_fraction_of_domain",
                                     "nodata_percent_of_domain")},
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
        raise ApiError(422, "invalid_input", "layer is not a landslide layer of this API")
    return value


def _least_advanced(states: list) -> str:
    """The least advanced of the dimension states; a state this contract does not know is treated as the least."""
    return min(states, key=lambda s: C.STATE_ORDER.index(s) if s in C.STATE_ORDER else -1)


def coverage(cur, county: Optional[str] = None, layer: Optional[str] = None) -> list:
    """One entry per landslide layer × county. `state` is the state a consumer must act on; `value` is always withheld."""
    cur.execute("""SELECT c.layer, u.code, c.dimension::text, c.state::text, c.fraction, c.evaluated_at, c.evidence_ref,
                          c.limitations
                     FROM v_coverage_current c JOIN admin_unit u USING (admin_unit_uid)
                    WHERE c.layer LIKE 'landslide\\_%%' AND u.code = ANY(%s)""", (list(C.COUNTIES),))
    recorded: dict = {}
    for lay, code, dim, state, frac, at, ref, lims in cur.fetchall():
        recorded.setdefault((lay, code), {})[dim] = {"state": state, "fraction": frac, "evaluated_at": at, "evidence_ref": ref,
                                                     "limitations": list(lims or [])}
    cur.execute("""SELECT f.layer, u.code, count(*),
                          count(*) FILTER (WHERE f.validation_status <> 'NOT VERIFIED' OR f.validation_evidence_class <> 'none'
                                              OR f.auc IS NOT NULL)
                     FROM landslide_product f JOIN admin_unit u USING (admin_unit_uid) GROUP BY 1, 2""")
    products = {(lay, code): (n, claiming) for lay, code, n, claiming in cur.fetchall()}
    out = []
    for lay, spec in sorted(C.LAYERS.items()):
        if layer and lay != layer:
            continue
        for iso, name in sorted(C.COUNTIES.items()):
            if county and iso != county:
                continue
            dims = recorded.get((lay, iso))
            n_products, claiming = products.get((lay, iso), (0, 0))
            default = C.default_state(lay, iso)
            if not dims:
                state, source = default["state"], "landslide_contract_default"
                entry = {"reason": default["reason"], "acquisition_status": default.get("acquisition_status"),
                         "external_dependency": default.get("external_dependency"), "dimensions": {}}
            else:
                source = "coverage_record"
                states = [dims[d]["state"] for d in C.DIMENSIONS if d in dims]
                if not states:
                    state = default["state"]
                elif any(s in C.VALIDATED_STATES or s not in C.STATE_ORDER for s in states) or claiming:
                    # no landslide layer is validated in this version: such a record is not believed, whoever wrote it
                    state, source = "inconsistent_validation_record", "coverage_record_refused"
                else:
                    state = _least_advanced(states)
                no_product = n_products == 0
                entry = {"reason": default["reason"] if no_product else None,
                         "acquisition_status": default.get("acquisition_status") if no_product else None,
                         "external_dependency": default.get("external_dependency") if no_product else None,
                         "dimensions": {d: dims[d] for d in C.DIMENSIONS if d in dims}}
            if claiming and state != "inconsistent_validation_record":
                state, source = "inconsistent_validation_record", "product_record_refused"
            out.append({"layer": lay, "title": spec["title"], "kind": spec["kind"], "units": spec["units"],
                        "catalogue_sources": spec["sources"], "county": iso, "county_name": name, "state": state,
                        "state_source": source, "products": n_products, "validation": C.VALIDATION_GATE,
                        **entry, **C.disclosure(state)})
    return out


def register(app, settings, *, reading, responses=None) -> None:
    @app.get("/v1/landslide/coverage", tags=["landslide"], responses=responses,
             summary="Coverage state of every landslide layer per county — the state, never a susceptibility value")
    def landslide_coverage(p: Principal = Depends(authenticate), county: Optional[str] = Query(None, max_length=10),
                           layer: Optional[str] = Query(None, max_length=80)):
        with reading() as cur:
            rows = coverage(cur, _county(county), _layer(layer))
        return {"statement": C.STATEMENT, "counties": C.COUNTIES, "dimensions": list(C.DIMENSIONS),
                "disclosable_states": list(C.DISCLOSABLE_STATES), "validation": C.VALIDATION_GATE, "coverage": rows}

    @app.get("/v1/landslide/products", tags=["landslide"], responses=responses,
             summary="Registered landslide terrain screening products — REGIONAL, PROVISIONAL, UNVALIDATED (metadata only)")
    def landslide_products(p: Principal = Depends(authenticate), county: Optional[str] = Query(None, max_length=10),
                           layer: Optional[str] = Query(None, max_length=80), limit: int = Query(100, ge=1, le=500)):
        county, layer = _county(county), _layer(layer)
        with reading() as cur:
            cur.execute(_PRODUCTS_SQL, (county, county, layer, layer, limit))
            rows = [_product(r) for r in cur.fetchall()]
            states = {(c["layer"], c["county"]): c for c in coverage(cur, county, layer)}
        for r in rows:
            c = states[(r["layer"], r["county"])]
            r["coverage_state"] = c["state"] if r["record_consistent"] else "inconsistent_validation_record"
            r.update({k: c[k] for k in ("value", "value_status", "value_reason")})
        return {"statement": C.STATEMENT, "validation": C.VALIDATION_GATE, "products": rows, "count": len(rows), "limit": limit}

    @app.get("/v1/landslide/at", tags=["landslide"], responses=responses,
             summary="What is known about landslide layers at a point: the coverage state per layer — never a susceptibility value")
    def landslide_at(p: Principal = Depends(authenticate), lon: float = Query(..., ge=-180, le=180),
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
                        "note": "the point is outside the counties this twin holds landslide layers for (or their "
                                "boundaries are not ingested): nothing is known here, which is not a statement of low or no "
                                "landslide susceptibility"}
            rows = [c for code in codes for c in coverage(cur, code, layer)]
        return {"statement": C.STATEMENT, "point": {"lon": lon, "lat": lat, "crs": "EPSG:4326"}, "counties": codes,
                "layers": [{k: c[k] for k in ("layer", "title", "kind", "county", "state", "state_source", "reason",
                                              "acquisition_status", "external_dependency", "products", "validation", "value",
                                              "value_status", "value_reason")} for c in rows],
                "note": "states are per county (regional screening); no value is given for the point — the products cover "
                        "the processing extent beyond the county boundary, but a point outside the counties is not answered"}
