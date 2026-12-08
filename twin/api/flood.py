"""M8 flood layers in the twin API: coverage states, scenario metadata of the registered screening products, and what
is known at a location — never a hazard value.

    GET /v1/flood/coverage     every flood layer × county: its coverage state per dimension (ADR-0009), where the state
                               comes from (a coverage record, or the flood contract when no record exists), the reason,
                               the acquisition status and the external dependency of a layer that has no data
    GET /v1/flood/products     the registered screening products with their scenario contract: scenario and date, return
                               period (or "not established"), validation status (what is VERIFIED — never what a
                               product declares), resolution label, CRS, units, NoData, model and run, checksum,
                               limitations
    GET /v1/flood/at           for a point: the county (or that the point is outside the served counties) and, per
                               layer, the coverage state and why no value is given

Fail closed, by construction:
  * no route returns a hazard value. A layer whose state is not validated answers with that STATE (ADR-0009), and the
    text that this is not a statement of low or no hazard; a validated layer's values are not served here either;
  * a layer × county without any coverage record is answered from the flood contract (twin/flood_contract.py) — not
    acquired / unavailable / acquired-but-unprocessed — never with silence, never with zero;
  * a coverage record that says "validated" is believed only when, for every dimension, a product of that layer,
    county and generation has a VERIFIED FORMAL PASS behind it — an evidence row the database verifies at the time of
    the request (v_flood_formal_validation, migration 0024: the exact product, record hash, independent observation,
    the Project Owner's approvals of exactly the rule scored and the threshold in force, PASS, no formal FAIL). A
    product's own validation_status / CSI columns are declarations and decide nothing. Otherwise the answer is
    `inconsistent_validation_record` and the value is withheld. Plain "validated" is never believed for a flood layer;
  * a product is reported NOT VERIFIED unless such a formal result exists; a declared score without one is not
    repeated; an EXPLORATORY comparison is reported as exploratory, with the statement that it is not a validation
    result and says nothing about flood hazard;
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


_EVIDENCE_SQL = """
    SELECT e.product_uid::text, e.evidence_uid::text, e.result_class, e.acceptance, e.csi, e.threshold, e.rule_layer, e.rule_op,
           e.rule_value, e.record_sha256, e.observation_sha256, e.observation_source, e.recorded_at,
           twin_flood_evidence_refusal(e) IS NULL
             AND (e.result_class <> 'formal' OR twin_flood_trusted_writer(e.recorded_by)) AS verified,
           coalesce(v.elevates, false), coalesce(v.formal_fail, 0)
      FROM flood_validation_evidence e LEFT JOIN v_flood_formal_validation v USING (product_uid)
     WHERE e.product_uid = ANY(%s::uuid[])
     ORDER BY e.recorded_at, e.evidence_uid"""
_EXPLORATORY = ("EXPLORATORY comparison with an independently mapped extent: reported, NOT a validation result and not an "
                "acceptance — the binary-extent rule and / or the CSI threshold have no Project Owner approval in force. It "
                "says nothing about flood hazard at any place.")
_DECLARED = ("the product record DECLARES a measured validation, and no verified formal validation evidence stands behind "
             "it: the declaration is not believed and its score is not repeated")


def _validation(declared: tuple, evidence: list) -> dict:
    """What is VERIFIED about a product's validation. `declared`: the product's own columns (status, evidence class,
    method, evidence reference, CSI) — a declaration, reported as such and never as a result. `evidence`: its
    flood_validation_evidence rows as the database verifies them now."""
    status, _cls, method, _ref, _csi = declared
    rows = []
    for (_p, uid, result_class, acceptance, csi, threshold, layer, op, value, sha, obs_sha, obs, at, verified, _el, _ff) in evidence:
        formal = result_class == "formal"
        rows.append({"evidence_uid": uid, "verified": bool(verified),
                     "result_class": result_class if verified else "not_verified",
                     "acceptance": (acceptance if formal else C.NOT_VERIFIED) if verified else C.NOT_VERIFIED,
                     "csi": csi if verified else None, "threshold": threshold if verified and formal else None,
                     # the rule's number is a cut-off of the screening INDEX (never under the key `value`: no hazard
                     # value is ever served, and nothing here is one)
                     "rule": {"layer": layer, "op": op, "cutoff": value}, "record_sha256": sha,
                     "observation": {"source_id": (obs or {}).get("source_id"), "event": (obs or {}).get("event"),
                                     "event_date": (obs or {}).get("event_date"), "sha256": obs_sha},
                     "recorded_at": at,
                     "statement": ("the evidence record does not verify (altered, not of this product, or an approval is "
                                   "no longer in force): withheld" if not verified
                                   else _EXPLORATORY if not formal
                                   else f"FORMAL {acceptance} of a regional SCREENING product for one documented event under "
                                        "the Project Owner's approved rule and threshold — not a validated hydraulic model, "
                                        "not a statement of low or no flood hazard")})
    elevates = bool(evidence) and bool(evidence[0][14])
    failed = bool(evidence) and int(evidence[0][15]) > 0
    formal_rows = [r for r in rows if r["verified"] and r["result_class"] == "formal"]
    if elevates:
        out_status, cls = "FORMAL PASS", "formal"
    elif failed:
        out_status, cls = "FORMAL FAIL", "formal"
    else:
        out_status = C.NOT_VERIFIED
        cls = "exploratory" if any(r["verified"] and r["result_class"] == "exploratory" for r in rows) else "none"
    last = formal_rows[-1] if formal_rows and cls == "formal" else None
    return {"status": out_status, "result_class": cls, "evidence_class": "independent_real" if last else "none",
            "method": method, "evidence_ref": f"flood_validation_evidence {last['evidence_uid']}" if last else None,
            "csi": last["csi"] if last else None, "evidence": rows,
            "declared_unverified": None if status == C.NOT_VERIFIED or last else {"status": status, "believed": False,
                                                                                   "note": _DECLARED}}


def _product(r, evidence: list) -> dict:
    a = r[29] or {}
    return {"product_uid": r[0], "layer": r[1], "county": r[2], "county_name": r[3], "product_class": r[4],
            "label": "REGIONAL SCREENING" if r[6] == "regional" else "SCREENING",
            "resolution_m": r[5], "resolution_label": r[6], "crs": r[7], "units": r[8], "nodata": r[9],
            "scenario": {"id": r[10], **(r[11] or {})}, "scenario_date": {"start": r[12], "end": r[13]},
            "return_period": r[14], "return_period_basis": r[15],
            "validation": _validation((r[16], r[17], r[18], r[19], r[20]), evidence),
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
    # which generation of a layer × county holds a product with a formal PASS the database verifies NOW (no column of
    # flood_product — validation_status, csi — takes part: those are declarations)
    cur.execute("""SELECT f.layer, u.code, f.generation_uid::text, count(*), count(*) FILTER (WHERE v.elevates)
                     FROM flood_product f JOIN admin_unit u USING (admin_unit_uid)
                     LEFT JOIN v_flood_formal_validation v USING (product_uid) GROUP BY 1, 2, 3""")
    products: dict = {}
    for lay, code, gen, n, proven in cur.fetchall():
        e = products.setdefault((lay, code), {"count": 0, "proven_generations": set()})
        e["count"] += n
        if proven:
            e["proven_generations"].add(gen)
    out = []
    for lay, spec in sorted(C.LAYERS.items()):
        if layer and lay != layer:
            continue
        for iso, name in sorted(C.COUNTIES.items()):
            if county and iso != county:
                continue
            dims = recorded.get((lay, iso))
            prod = products.get((lay, iso), {"count": 0, "proven_generations": set()})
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
                elif "validated" in states or not all(dims[d]["generation_uid"] in prod["proven_generations"] for d in C.DIMENSIONS):
                    # "validated" without a verified formal PASS of a product of that generation behind EVERY dimension
                    # is not believed; plain "validated" never is (flood layers are regional screening)
                    state, source = "inconsistent_validation_record", "coverage_record_refused"
                else:
                    state = "validated_with_limitations"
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
            found = cur.fetchall()
            evidence: dict = {}
            if found:
                cur.execute(_EVIDENCE_SQL, ([r[0] for r in found],))
                for e in cur.fetchall():
                    evidence.setdefault(e[0], []).append(e)
            rows = [_product(r, evidence.get(r[0], [])) for r in found]
            states = {(c["layer"], c["county"]): c for c in coverage(cur, county, layer)}
        for r in rows:
            c = states[(r["layer"], r["county"])]
            state = c["state"]
            if state in C.DISCLOSABLE_STATES and r["validation"]["status"] != "FORMAL PASS":
                # the layer × county is validated through ANOTHER product: this one is not, and does not borrow the state
                state = "processed_awaiting_qc"
            r["coverage_state"] = state
            r.update(C.disclosure(state))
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
