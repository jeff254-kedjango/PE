"""M10 critical infrastructure in the twin API: coverage states per family and county, the PUBLIC (06 §2 class C0)
infrastructure assets, and the audited read of SENSITIVE infrastructure (class C4) — bounded, paginated, bbox-limited.

    GET /v1/infrastructure/coverage        every family × county: its coverage state (ADR-0009), where the state comes
                                           from (a coverage record, or the infrastructure contract when none exists),
                                           the reason, the catalogue sources and the external dependency
    GET /v1/infrastructure/assets          C0 assets in a bounding box (family / county filters, keyset pagination), and
                                           — only where a dataset records that decision — the generalised 1 000 m cells
                                           of C4 assets (family and cell, nothing else)
    GET /v1/infrastructure/assets/{wsp_id} one asset: C0 with the read credential; C4 only through the audited read
    GET /v1/infrastructure/restricted      [authorised] C4 assets of ONE family in ONE county (optional bbox): needs an
                                           Owner grant in the database, X-Access-Reason, and is audited per asset
    GET /v1/infrastructure/export          a GeoJSON FeatureCollection page of C0 assets; C4 is never exported
    GET /v1/infrastructure/quality         [reviewer] the quality report over what the read credential sees (C0)

Fail closed, by construction:
  * the read credential of this API cannot read a C4 row at all (twin 0026: row-level security on the register and on
    the asset identity; a missing register row or class hides the asset too). The queries below filter on C0 as well —
    the second lock;
  * a C4 asset is read only by twin_infrastructure_read_request() + twin_infrastructure_read() on the review
    credential, presenting the session authority's database assertion: the DATABASE decides who asks (never an
    argument) and whether that account holds an Owner grant for the family and county, and writes the audit rows. No
    grant exists until the Owner records one: today nobody reads C4;
  * a family without data answers with its coverage state — `not_acquired` / `unavailable` with the reason — and a
    list of assets always says that an empty or short list is NOT "no infrastructure";
  * no infrastructure layer is validated in this version: a coverage record that says so is not believed;
  * a synthetic record is labelled synthetic in every answer, and is not served at all in production.

Every route needs the Weespas session (auth.authenticate), like the rest of /v1.
"""
from __future__ import annotations

import datetime
import json
from typing import Optional

from fastapi import Depends, Header, Query, Request
from sqlalchemy.exc import DBAPIError

from PE.ops.db import assertions
from PE.twin import infrastructure_contract as C
from PE.twin import infrastructure_quality as QUALITY
from PE.twin.identity import keys as K

from . import audit, queries as Q
from .auth import Principal, authenticate, reviewer
from .errors import ApiError

PAGE_DEFAULT, PAGE_MAX = 100, 500
RESTRICTED_PAGE_MAX = 100                       # twin 0026: the database refuses more
# 06 §3: institutional / authorised operator (`authority`), platform staff break-glass (`staff`, `admin`). The role is
# necessary, never sufficient: the database requires an Owner grant for the family and county.
RESTRICTED_READ_ROLES = ("authority", "staff", "admin")
NOT_NO_INFRASTRUCTURE = ("this list holds only what is registered AND public (class C0). An empty or short list is not "
                         "'no infrastructure': see the coverage state of the family; sensitive infrastructure (class C4) "
                         "is never listed here")

_ASSET_COLUMNS = """a.wsp_id, a.status, i.family, i.asset_type, i.asset_class, i.owner_operator, i.source_date,
           i.missing_metadata, i.is_synthetic, i.geometry_type, v.version, ST_AsGeoJSON(v.geom, 7)::json, d.source_id,
           d.catalogue_ref, d.source_version, d.source_date, d.licence, u.code, i.sensitivity_class, d.evidence_kind,
           a.asset_uid::text"""
_ASSET_FROM = """FROM asset_geometry_version v
      JOIN infrastructure_asset i ON i.asset_uid = v.asset_uid
      JOIN asset a ON a.asset_uid = v.asset_uid
      JOIN infrastructure_dataset d ON d.dataset_uid = i.dataset_uid
      JOIN admin_unit u ON u.admin_unit_uid = i.admin_unit_uid"""
# the bounded spatial read: the bounding-box condition uses ix_asset_geometry_geom (0002); C0 only (the database's row
# security says the same); keyset pagination on the permanent identifier
ASSETS_IN_BBOX_SQL = f"""
    SELECT {_ASSET_COLUMNS}
      {_ASSET_FROM}
     WHERE v.superseded_at IS NULL AND v.geom && ST_MakeEnvelope(%s, %s, %s, %s, 4326)
       AND i.sensitivity_class = 'C0'
       AND (%s::text IS NULL OR i.family = %s) AND (%s::text IS NULL OR u.code = %s)
       AND (%s OR NOT i.is_synthetic) AND (%s::text IS NULL OR a.wsp_id > %s)
     ORDER BY a.wsp_id LIMIT %s"""
ASSET_BY_ID_SQL = f"""
    SELECT {_ASSET_COLUMNS}
      {_ASSET_FROM}
     WHERE v.superseded_at IS NULL AND a.wsp_id = %s AND i.sensitivity_class = 'C0' AND (%s OR NOT i.is_synthetic)"""
GENERALISED_IN_BBOX_SQL = """
    SELECT g.family, u.code, g.cell_size_m, g.is_synthetic, ST_AsGeoJSON(g.cell, 6)::json
      FROM infrastructure_public_generalised g JOIN admin_unit u ON u.admin_unit_uid = g.admin_unit_uid
     WHERE g.cell && ST_MakeEnvelope(%s, %s, %s, %s, 4326)
       AND (%s::text IS NULL OR g.family = %s) AND (%s::text IS NULL OR u.code = %s) AND (%s OR NOT g.is_synthetic)
       AND (g.dataset_uid::text || '|' || g.family || '|' || g.admin_unit_uid::text) = ANY (CAST((SELECT twin_infrastructure_public_cell_keys()) AS text[]))
     ORDER BY g.family, u.code, g.generalised_uid LIMIT %s"""


# the public sources of a page of public assets (0027): every C0 observation of each, with its evidence kind
SOURCES_SQL = """
    SELECT o.asset_uid::text, o.source_id, o.source_record_id, o.source_version, o.observed_on, d.evidence_kind,
           o.reconciliation, o.review_state, o.is_synthetic
      FROM infrastructure_observation o JOIN infrastructure_dataset d ON d.dataset_uid = o.dataset_uid
     WHERE o.asset_uid = ANY(%s::uuid[]) AND o.sensitivity_class = 'C0' AND (%s OR NOT o.is_synthetic)
     ORDER BY o.asset_uid, o.recorded_at, o.observation_uid"""


def _synthetic(flag: bool) -> dict:
    return {"synthetic": bool(flag), **({"synthetic_note": C.SYNTHETIC_NOTE} if flag else {})}


def _feature(r, sources: Optional[list] = None) -> dict:
    kinds = sorted({x["evidence_kind"] for x in (sources or [])} | {r[19]})
    bridge_evidence = None
    if r[2] == "bridge":
        bridge_evidence = ("structural_register_record" if "authoritative_register" in kinds
                           else "observed_feature_candidate" if "observed_feature_candidate" in kinds else None)
    return {"wsp_id": r[0], "status": r[1], "family": r[2], "asset_type": r[3],
            "bridge_subtype": C.bridge_subtype(r[2], r[3]), "evidence_kind": r[19], "bridge_evidence": bridge_evidence,
            "sources": [{k: v for k, v in x.items()} for x in (sources or [])],
            "review_pending": any(x["review_state"] == "pending_review" for x in (sources or [])),
            "sensitivity_class": r[18], "sensitivity": C.SENSITIVITY[r[18]]["name"],
            "attributes": {"asset_class": r[4], "owner_operator": r[5], "source_date": r[6],
                           "missing": list(r[7] or []),
                           "note": "an attribute that is missing was not supplied by the source; it is not a value"},
            "county": r[17], "geometry_type": r[9], "geometry_version": r[10], "geometry": r[11], "crs": C.STORAGE_CRS,
            "positional_accuracy": C.NOT_VERIFIED,
            "source": {"source_id": r[12], "catalogue_ref": r[13], "source_version": r[14], "source_date": r[15],
                       "licence": r[16]},
            **_synthetic(r[8])}


def _family(value: Optional[str]) -> Optional[str]:
    if value is not None and value not in C.FAMILIES:
        raise ApiError(422, "invalid_input", "family is one of " + ", ".join(sorted(C.FAMILIES)))
    return value


def _county(value: Optional[str]) -> Optional[str]:
    if value is not None and value not in C.COUNTIES:
        raise ApiError(422, "invalid_input", "county is one of " + ", ".join(sorted(C.COUNTIES)))
    return value


def _cursor(value: Optional[str]) -> Optional[str]:
    if value is not None and not K.WSP_ID_RE.fullmatch(value):
        raise ApiError(422, "invalid_input", "cursor is not a cursor of this API")
    return value


def _least_advanced(states: list) -> str:
    return min(states, key=lambda s: C.STATE_ORDER.index(s) if s in C.STATE_ORDER else -1)


def coverage(cur, county: Optional[str] = None, family: Optional[str] = None, *, include_synthetic: bool = True) -> list:
    """One entry per family × county. `state` is what a consumer must act on. Registered-record counts are of what the
    read credential sees (C0) — C4 counts are not disclosed."""
    cur.execute("""SELECT c.layer, u.code, c.dimension::text, c.state::text, c.fraction, c.evaluated_at, c.evidence_ref,
                          c.limitations, c.origin_basis::text[]
                     FROM v_coverage_current c JOIN admin_unit u USING (admin_unit_uid)
                    WHERE c.layer LIKE 'infrastructure\\_%%' AND u.code = ANY(%s)""", (list(C.COUNTIES),))
    recorded: dict = {}
    for lay, code, dim, state, frac, at, ref, lims, basis in cur.fetchall():
        recorded.setdefault((lay, code), {})[dim] = {"state": state, "fraction": frac, "evaluated_at": at, "evidence_ref": ref,
                                                     "limitations": list(lims or []), "origin_basis": list(basis or [])}
    cur.execute("""SELECT i.family, u.code, i.is_synthetic, count(*) FROM infrastructure_asset i
                     JOIN admin_unit u USING (admin_unit_uid) WHERE i.sensitivity_class = 'C0' GROUP BY 1, 2, 3""")
    counts: dict = {}
    for fam, code, syn, n in cur.fetchall():
        counts.setdefault((fam, code), {})["synthetic" if syn else "real"] = n
    out = []
    for fam, spec in C.FAMILIES.items():
        if family and fam != family:
            continue
        for iso, name in sorted(C.COUNTIES.items()):
            if county and iso != county:
                continue
            default = C.default_state(fam, iso)
            dims = recorded.get((spec["layer"], iso))
            if not dims:
                state, source, shown = default["state"], "infrastructure_contract_default", {}
            else:
                states = [d["state"] for d in dims.values()]
                if any(s in C.VALIDATED_STATES or s not in C.STATE_ORDER for s in states) \
                        or any("simulated" in d["origin_basis"] for d in dims.values()):
                    # no infrastructure layer is validated, and synthetic records are never coverage: not believed
                    state, source = "inconsistent_coverage_record", "coverage_record_refused"
                else:
                    state, source = _least_advanced(states), "coverage_record"
                shown = dims
            n = counts.get((fam, iso), {})
            out.append({"family": fam, "layer": spec["layer"], "title": spec["title"], "county": iso, "county_name": name,
                        "state": state, "state_source": source, "dimensions": shown,
                        "coverage_state": C.coverage_state(state, fam, refused=source == "coverage_record_refused"),
                        "explanation": default["explanation"], "pathways": default["pathways"],
                        "sources": C.family_sources(fam),
                        "acquisition_status": default["acquisition_status"], "reason": default["reason"],
                        "external_dependency": default["external_dependency"], "catalogue_sources": default["catalogue_sources"],
                        "public_records": {"real": n.get("real", 0),
                                           "synthetic": n.get("synthetic", 0) if include_synthetic else 0,
                                           "note": "class C0 records only; a synthetic record is a software fixture and never "
                                                   "changes the coverage state; class C4 counts are not disclosed"},
                        "positional_accuracy": C.NOT_VERIFIED,
                        "meaning": "no data for this family here is NOT 'no infrastructure' — nothing is known"})
    return out


def register(app, settings, *, reading, review_engine, rid, audit_fields, check_bbox, responses=None) -> None:
    serve_synthetic = not settings.production           # a synthetic record is never served by a production instance

    def _limit(limit: Optional[int], cap: int = PAGE_MAX, default: int = PAGE_DEFAULT) -> int:
        return min(default if limit is None else limit, cap, settings.max_features)

    def _sources(cur, rows) -> dict:
        if not rows:
            return {}
        cur.execute(SOURCES_SQL, ([r[20] for r in rows], serve_synthetic))
        out: dict = {}
        for a, sid, rid, ver, obs, ek, rec, rev, syn in cur.fetchall():
            out.setdefault(a, []).append({"source_id": sid, "source_record_id": rid, "source_version": ver,
                                          "observed_on": obs, "evidence_kind": ek, "reconciliation": rec,
                                          "review_state": rev, "synthetic": bool(syn)})
        return out

    def _page(cur, bbox: list, family, county, cursor, n: int) -> dict:
        cur.execute(ASSETS_IN_BBOX_SQL, (*bbox, family, family, county, county, serve_synthetic, cursor, cursor, n + 1))
        rows = cur.fetchall()
        src = _sources(cur, rows[:n])
        feats = [_feature(r, src.get(r[20], [])) for r in rows[:n]]
        return {"features": feats, "count": len(feats), "next_cursor": feats[-1]["wsp_id"] if len(rows) > n else None}

    def _generalised(cur, bbox: list, family, county, n: int) -> dict:
        cur.execute(GENERALISED_IN_BBOX_SQL, (*bbox, family, family, county, county, serve_synthetic, n + 1))
        rows = cur.fetchall()
        return {"class": "C4", "disclosure": "generalised cells only where a dataset records that decision; otherwise withheld",
                "cell_size_m": C.GENERALISATION_CELL_M,
                "cells": [{"family": r[0], "county": r[1], "cell_size_m": r[2], "cell": r[4], **_synthetic(r[3])} for r in rows[:n]],
                "truncated": len(rows) > n,
                "note": "a cell says that at least one sensitive asset of the family lies within it — no identifier, type, "
                        "operator, count or position. No cell is NOT 'no sensitive infrastructure'"}

    def _bounds(n: int) -> dict:
        return {"limit": n, "page_max": min(PAGE_MAX, settings.max_features), "max_bbox_km2": settings.max_bbox_km2,
                "crs": C.STORAGE_CRS, "families": sorted(C.FAMILIES)}

    def _restricted(p: Principal, request: Request, scope: dict, reason: Optional[str], *, hide_as_not_found: bool):
        """A read of C4 infrastructure, the only way the database allows (twin 0026): two transactions on the review
        credential, each presenting the session authority's database assertion. The database takes WHO reads from the
        assertion, requires an Owner grant for the family and county, and writes the audit rows."""
        action = f"infrastructure.{scope['mode']}.read_restricted"
        if p.role not in RESTRICTED_READ_ROLES:
            if hide_as_not_found:
                raise ApiError(404, "not_found", "No infrastructure asset has this identifier",
                               audit={"reason": "restricted_infrastructure_not_disclosed", "action": action})
            raise ApiError(403, "forbidden", "Restricted infrastructure is limited to authorised operators under agreement",
                           audit={"reason": "not_an_authorised_role", "action": action})
        if not reason or len(reason.strip()) < 3:
            raise ApiError(400, "invalid_request", "Reading restricted infrastructure needs a reason (X-Access-Reason)")
        if review_engine is None:
            raise ApiError(503, "restricted_read_unavailable", "The restricted read path is not configured on this instance")
        if not p.db_assertion:
            raise ApiError(503, "authorization_unavailable", "Authentication is temporarily unavailable",
                           headers={"Retry-After": "2"}, audit={"reason": "no_database_assertion", "action": action})
        try:
            with review_engine.begin() as conn:
                assertions.establish(conn, p.db_assertion, assertions.AUD_TWIN)
                req = conn.exec_driver_sql("SELECT twin_infrastructure_read_request(%s::jsonb, %s, %s)",
                                           (json.dumps(scope), reason.strip(), rid(request))).scalar()
            if req is None:
                return None
            with review_engine.begin() as conn:
                assertions.establish(conn, p.db_assertion, assertions.AUD_TWIN)
                doc = conn.exec_driver_sql("SELECT twin_infrastructure_read(%s)", (req,)).scalar()
        except DBAPIError as exc:
            code = getattr(getattr(exc, "orig", None), "pgcode", None)
            if code in ("42501", "28000"):
                # no verified session, a role that may not, or no Owner grant in force for the family and county
                raise ApiError(403, "forbidden", "This account may not read restricted infrastructure",
                               audit={"reason": "restricted_infrastructure_refused_by_database", "action": action}) from None
            if code in ("22023", "22P02"):
                raise ApiError(422, "invalid_input", "The request is not valid") from None
            raise
        # application-level second lock (0027): a C4 answer rests on a grant whose VERIFIED Owner decision the database
        # re-checked in force; an answer that does not name one is refused, whatever the database returned
        authority = doc.get("authority") or {}
        if not authority.get("owner_decision_uid") or not authority.get("grant_uid"):
            raise ApiError(403, "forbidden", "This account may not read restricted infrastructure",
                           audit={"reason": "restricted_infrastructure_without_owner_decision", "action": action})
        # the durable record is the database's audit rows; this line is for detection (the reason stays in the database)
        audit.emit("infrastructure.restricted_read", action=action, request_uid=doc.get("request_uid"),
                   detail=f"family={doc.get('family')} returned={doc.get('count')}", **audit_fields(request))
        return doc

    def _restricted_view(doc: dict) -> dict:
        return {"sensitivity_class": "C4", "sensitivity": C.SENSITIVITY["C4"]["name"], "audited": True,
                "capability": doc["capability"], "family": doc["family"], "count": doc["count"], "limit": doc["limit"],
                "authority": {"grant_uid": doc["authority"]["grant_uid"],
                              "owner_decision_uid": doc["authority"]["owner_decision_uid"]},
                "next_cursor": doc["next_after"], "positional_accuracy": C.NOT_VERIFIED,
                "assets": [{**{k: v for k, v in a.items() if k != "synthetic"}, **_synthetic(a["synthetic"]),
                            "crs": C.STORAGE_CRS, "positional_accuracy": C.NOT_VERIFIED} for a in doc["assets"]],
                "note": "restricted infrastructure, read under a grant resting on a verified Owner decision; every asset returned is recorded with the "
                        "reader, the reason and the time. Do not redistribute."}

    @app.get("/v1/infrastructure/coverage", tags=["infrastructure"], responses=responses,
             summary="Coverage state of every infrastructure family per county — a missing layer is never 'no infrastructure'")
    def infrastructure_coverage(p: Principal = Depends(authenticate), county: Optional[str] = Query(None, max_length=10),
                                family: Optional[str] = Query(None, max_length=40)):
        with reading() as cur:
            rows = coverage(cur, _county(county), _family(family), include_synthetic=serve_synthetic)
        return {"statement": C.STATEMENT, "counties": C.COUNTIES, "families": {k: v["title"] for k, v in C.FAMILIES.items()},
                "dimensions": list(C.DIMENSIONS), "contract": C.CONTRACT_VERSION, "coverage_states": list(C.COVERAGE_STATES),
                "classification": {k: {"name": v["name"], "default_access": v["default_access"]} for k, v in C.SENSITIVITY.items()},
                "validation": f"{C.NOT_VERIFIED} — no independent reference sample; thresholds provisional (05 §6.8)",
                "coverage": rows}

    @app.get("/v1/infrastructure/assets", tags=["infrastructure"], responses=responses,
             summary="Public (class C0) infrastructure assets in a bounding box; sensitive infrastructure is never listed")
    def infrastructure_assets(p: Principal = Depends(authenticate),
                              bbox: str = Query(..., description="west,south,east,north (EPSG:4326)", max_length=120),
                              family: Optional[str] = Query(None, max_length=40), county: Optional[str] = Query(None, max_length=10),
                              limit: Optional[int] = Query(None, ge=1), cursor: Optional[str] = Query(None, max_length=80)):
        family, county, cursor, n = _family(family), _county(county), _cursor(cursor), _limit(limit)
        with reading() as cur:
            box = check_bbox(cur, bbox)
            out = _page(cur, box, family, county, cursor, n)
            cells = _generalised(cur, box, family, county, n)
            states = coverage(cur, county, family, include_synthetic=serve_synthetic)
        return {**out, "bounds": _bounds(n), "restricted": cells, "note": NOT_NO_INFRASTRUCTURE,
                "coverage": [{k: c[k] for k in ("family", "county", "state", "state_source", "reason", "coverage_state")} for c in states]}

    @app.get("/v1/infrastructure/export", tags=["infrastructure"], responses=responses,
             summary="GeoJSON page of public (class C0) infrastructure assets — sensitive infrastructure is never exported")
    def infrastructure_export(p: Principal = Depends(authenticate),
                              bbox: str = Query(..., max_length=120), family: Optional[str] = Query(None, max_length=40),
                              county: Optional[str] = Query(None, max_length=10), limit: Optional[int] = Query(None, ge=1),
                              cursor: Optional[str] = Query(None, max_length=80), include_restricted: bool = Query(False)):
        if include_restricted:
            # no bulk path for C4 exists in this version, for any role: an export cannot be audited per recipient
            raise ApiError(403, "export_refused", "Restricted infrastructure (class C4) is not exported",
                           audit={"reason": "restricted_infrastructure_export_refused", "action": "infrastructure.export"})
        family, county, cursor, n = _family(family), _county(county), _cursor(cursor), _limit(limit)
        with reading() as cur:
            out = _page(cur, check_bbox(cur, bbox), family, county, cursor, n)
        return {"type": "FeatureCollection",
                "features": [{"type": "Feature", "id": f["wsp_id"], "geometry": f["geometry"],
                              "properties": {k: v for k, v in f.items() if k != "geometry"}} for f in out["features"]],
                "count": out["count"], "next_cursor": out["next_cursor"], "bounds": _bounds(n), "crs": C.STORAGE_CRS,
                "restricted": {"class": "C4", "exported": False}, "note": NOT_NO_INFRASTRUCTURE}

    @app.get("/v1/infrastructure/restricted", tags=["infrastructure"], responses=responses,
             summary="[authorised operator / staff break-glass] Sensitive (class C4) infrastructure of one family in one "
                     "county — Owner grant, stated reason, audited per asset")
    def infrastructure_restricted(request: Request, p: Principal = Depends(authenticate),
                                  county: str = Query(..., max_length=10), family: str = Query(..., max_length=40),
                                  bbox: Optional[str] = Query(None, max_length=120),
                                  limit: int = Query(50, ge=1, le=RESTRICTED_PAGE_MAX),
                                  cursor: Optional[str] = Query(None, max_length=80),
                                  x_access_reason: Optional[str] = Header(None, max_length=500)):
        scope = {"mode": "area", "county": _county(county), "family": _family(family), "limit": limit, "after": _cursor(cursor)}
        if bbox is not None:
            with reading() as cur:
                scope["bbox"] = check_bbox(cur, bbox)
        doc = _restricted(p, request, scope, x_access_reason, hide_as_not_found=False)
        return {"county": county, **_restricted_view(doc)}

    @app.get("/v1/infrastructure/quality", tags=["infrastructure"], responses=responses,
             summary="[reviewer] Quality and completeness report over the records this API's read credential sees (class C0)")
    def infrastructure_quality(p: Principal = Depends(reviewer)):
        with reading() as cur:
            cur.execute(QUALITY.CELLS_SQL)
            cells = cur.fetchall()
            cur.execute(QUALITY.UNCLASSIFIED_SQL)
            unclassified = cur.fetchall()
            cur.execute(QUALITY.DATASETS_SQL)
            datasets = cur.fetchall()
        out = QUALITY.build(cells, unclassified,
                            scope="twin API read credential: class C0 records only — class C4 records are not visible to "
                                  "this credential and are NOT counted; the full report is "
                                  "`python -m PE.twin.infrastructure_quality` as the registrar")
        out["datasets"] = QUALITY.dataset_quality(datasets, datetime.date.today())
        if not serve_synthetic:
            out["cells"] = [c for c in out["cells"] if c["evidence"] != "synthetic_fixture"]
            out["datasets"] = [d for d in out["datasets"] if d["evidence"] != "synthetic_fixture"]
        return out

    @app.get("/v1/infrastructure/assets/{wsp_id}", tags=["infrastructure"], responses=responses,
             summary="An infrastructure asset: class C0 as stored; class C4 only under an Owner grant, with a reason, audited")
    def infrastructure_asset(wsp_id: str, request: Request, p: Principal = Depends(authenticate),
                             x_access_reason: Optional[str] = Header(None, max_length=500)):
        m = K.WSP_ID_RE.fullmatch(wsp_id)
        if not m:
            raise ApiError(422, "invalid_input", "wsp_id is not a permanent identifier (wsp:<kind>:<ULID>)")
        if m.group(1) not in C.KINDS:
            raise ApiError(404, "not_found", "No infrastructure asset has this identifier")
        with reading() as cur:
            cur.execute(ASSET_BY_ID_SQL, (wsp_id, serve_synthetic))
            row = cur.fetchone()
            src = _sources(cur, [row]) if row is not None else {}
        if row is not None:
            return _feature(row, src.get(row[20], []))
        # not public: it does not exist, has no class, is synthetic on a production instance — or is class C4. The
        # read credential cannot tell which (row security); only the audited read can.
        doc = _restricted(p, request, {"mode": "asset", "wsp_id": wsp_id}, x_access_reason, hide_as_not_found=True)
        if doc is None or not doc["assets"]:
            raise ApiError(404, "not_found", "No infrastructure asset has this identifier")
        view = _restricted_view(doc)
        return {**view["assets"][0], "sensitivity": view["sensitivity"], "audited": True, "note": view["note"]}
