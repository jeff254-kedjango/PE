"""Readiness of a twin database: schema version, PostGIS capability, required SRIDs and indexes,
identity marker and — for a runtime credential — the effective privileges of the session.

    python -m PE.twin.schema_check --role runtime      # TWIN_DATABASE_URL (twin_worker / twin_api)
    python -m PE.twin.schema_check --role migration    # TWIN_MIGRATION_DATABASE_URL (as twin_owner)

Every reader and writer of the twin database calls `ready()` before its first statement and
refuses to work on any finding (fail closed): a runtime pointed at the Weespas or commerce database
— or at a twin database of another release — finds no matching identity marker / schema version
and stops before reading or writing anything. Exit status: 0 ready, 1 findings, 2 error.
"""
from __future__ import annotations

import argparse
import sys
from typing import Optional

from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import SQLAlchemyError

from PE.ops.db import privileges as P

MIN_POSTGIS_MAJOR = 3
REQUIRED_SRIDS = (4326, 3857, 32736, 32737, 4210, 21037)
# Tables each schema version must provide (cumulative).
TABLES_BY_VERSION = {
    0: ("twin_database_identity", "twin_schema_migrations"),
    1: ("data_source", "dataset_generation", "publication_event", "active_publication", "processing_run",
        "processing_input", "simulation_run", "satellite_product", "provenance", "admin_unit",
        "admin_boundary_version", "coverage_record"),
    2: ("asset", "asset_geometry_version", "asset_xref", "asset_lineage", "attribute_assertion", "observation",
        "field_observation_detail", "observation_review"),
    3: ("admin_unit_source_code", "hydro_catchment", "processing_extent"),
    5: ("hydro_river", "hydro_catchment_river_status", "raster_asset"),
    6: ("m4_run", "m4_import", "m4_import_dataset", "m4_import_batch", "m4_import_event", "source_release", "source_file",
        "source_record", "m4_source_occurrence", "m4_source_footprint", "m4_footprint_key", "m4_rejected_record",
        "m4_candidate",
        "m4_candidate_member", "m4_match_pair", "m4_shared_origin_pair", "m4_coverage_flag", "m4_diagnostic_record",
        "m4_stage_occurrence", "m4_stage_footprint", "m4_stage_rejected", "m4_stage_candidate", "m4_stage_member",
        "m4_stage_pair", "m4_stage_shared_origin", "m4_stage_coverage_flag", "m4_stage_diagnostic"),
    7: ("wsp_identity_ledger", "match_validation", "identity_policy", "identity_decision", "identity_admission",
        "identity_admission_member", "match_label_set", "match_label"),
    9: ("match_run", "match_proposal", "adjudication_request", "identity_adjudication", "identity_resolution",
        "identity_resolution_member", "asset_registration", "asset_hierarchy", "restricted_access_audit"),
    15: ("match_config", "match_config_promotion", "match_calibration", "match_evaluation", "identity_resolution_reversal"),
    16: ("contribution_submission", "contribution_original", "contribution_result", "contribution_dataset_version",
         "contribution_event"),
    17: ("identity_operation_authority",),
    # 18 adds no table: row-level security on eight existing tables and the audited reviewer read
    # (row_security_findings below).
    21: ("twin_operator_designation", "restricted_read_request", "match_label_set_legacy"),
    # 22 adds no table: row-level security on contribution_submission and twin_operator_designation for the
    # contribution credential (contribution_row_security_findings below).
    # 23 (M8 flood screening): the register of flood screening products with their scenario contract.
    23: ("flood_product",),
    # 24 (M8 closure): the Owner's approvals for formal flood validation (empty) and the validation evidence of a product.
    24: ("flood_validation_approval", "flood_validation_evidence"),
    # 25 (M9 landslide screening): the register of landslide terrain screening products — no validated state exists.
    25: ("landslide_product",),
    # 26 (M10 infrastructure): the ingested datasets, the register of infrastructure assets (mandatory sensitivity class),
    # the generalised public cells of C4 assets, the Owner's grants to read C4 and the committed restricted-read requests.
    26: ("infrastructure_dataset", "infrastructure_public_generalised", "infrastructure_asset",
         "infrastructure_access_grant", "infrastructure_read_request"),
    # 27 (M10 reconciliation, 2026-12-15): the verified Project-Owner decisions, the restricted disclosure policies, the
    # dam-internal component links and every source observation of an infrastructure asset.
    27: ("twin_owner_decision", "infrastructure_disclosure_policy", "infrastructure_component", "infrastructure_observation"),
    # 28 (M12 building condition, 2026-12-17): the controlled vocabulary of condition attributes, the expiring ownership
    # links, the owner submissions with their evidence references, and the register of IFC submissions / BIM products.
    28: P.TWIN_CONDITION_TABLES,
}
# The spatial indexes queries depend on: (version, index, table, access method).
SPATIAL_INDEXES = (
    (1, "ix_admin_boundary_geom", "admin_boundary_version", "gist"),
    (2, "ix_asset_geometry_geom", "asset_geometry_version", "gist"),
    (2, "ix_observation_geom", "observation", "gist"),
    (3, "ix_hydro_catchment_geom", "hydro_catchment", "gist"),
    (3, "ix_processing_extent_geom", "processing_extent", "gist"),
    (5, "ix_hydro_river_geom", "hydro_river", "gist"),
    (5, "ix_raster_asset_footprint", "raster_asset", "gist"),
    (6, "ix_m4_candidate_geom", "m4_candidate", "gist"),
    (23, "ix_flood_product_footprint", "flood_product", "gist"),
    (25, "ix_landslide_product_footprint", "landslide_product", "gist"),
    # 26: the bounded public read of generalised C4 cells; the asset reads use ix_asset_geometry_geom (version 2)
    (26, "ix_infrastructure_public_generalised_cell", "infrastructure_public_generalised", "gist"),
    # 27: every source observation's geometry (reconciliation candidates; review)
    (27, "ix_infrastructure_observation_geom", "infrastructure_observation", "gist"),
)


def _scalar(conn: Connection, sql: str, **kw):
    return conn.execute(text(sql), kw).scalar()


def postgis_facts(conn: Connection) -> dict:
    """Server, PostGIS, GEOS and PROJ versions as the database reports them (None if absent)."""
    out = {"server_version": _scalar(conn, "SHOW server_version"),
           "server_version_num": int(_scalar(conn, "SHOW server_version_num"))}
    if not _scalar(conn, "SELECT 1 FROM pg_extension WHERE extname = 'postgis'"):
        return {**out, "postgis": None}
    out["postgis_extension"] = _scalar(conn, "SELECT extversion FROM pg_extension WHERE extname = 'postgis'")
    out["postgis"] = _scalar(conn, "SELECT postgis_lib_version()")
    out["geos"] = _scalar(conn, "SELECT postgis_geos_version()")
    out["proj"] = _scalar(conn, "SELECT postgis_proj_version()")
    out["full"] = _scalar(conn, "SELECT postgis_full_version()")
    return out


def findings(conn: Connection, model: P.RoleModel = P.TWIN, *, expected_version: Optional[int] = None) -> list[str]:
    """Everything that makes this database not a ready twin database at `expected_version`
    (default: the latest migration of this release). Reads catalogs only."""
    from PE.twin import migrate as M
    want = M.latest_version() if expected_version is None else expected_version
    out: list[str] = []
    facts = postgis_facts(conn)
    if facts["server_version_num"] < 140000:
        out.append(f"PostgreSQL {facts['server_version']} is older than the required 14")
    if not facts.get("postgis"):
        return out + ["PostGIS is not installed"]
    if int(str(facts["postgis"]).split(".")[0]) < MIN_POSTGIS_MAJOR:
        out.append(f"PostGIS {facts['postgis']} is older than the required {MIN_POSTGIS_MAJOR}")
    if not facts.get("proj"):
        out.append("PostGIS reports no PROJ library: coordinate transformations are unavailable")
    have_srids = {r[0] for r in conn.execute(text("SELECT srid FROM spatial_ref_sys WHERE srid = ANY(:s)"),
                                             {"s": list(REQUIRED_SRIDS)})}
    out += [f"spatial_ref_sys lacks SRID {s}" for s in REQUIRED_SRIDS if s not in have_srids]

    marker = M.database_identity(conn)
    if marker is None:
        return out + ["no twin identity marker: this is not a twin database (or its schema is not installed)"]
    if marker["purpose"] != M.PURPOSE:
        out.append(f"identity marker purpose {marker['purpose']!r} is not {M.PURPOSE!r}")
    versions = sorted(M.applied(conn))
    if versions != list(range(0, want + 1)):
        out.append(f"schema versions applied {versions}, this release expects 0..{want}")
    out += M.drift(conn, M.migrations())
    present = set(M.own_tables(conn, model.schema))
    for v in range(0, want + 1):
        out += [f"table {t} (schema version {v}) is missing" for t in TABLES_BY_VERSION.get(v, ()) if t not in present]
    # one catalog read for all required indexes (each is still checked individually)
    ams = {(i, t): am for i, t, am in conn.execute(text("""
               SELECT i.relname, t.relname, a.amname FROM pg_class i JOIN pg_index x ON x.indexrelid = i.oid
                 JOIN pg_class t ON t.oid = x.indrelid JOIN pg_am a ON a.oid = i.relam
                WHERE i.relname = ANY(:i)"""), {"i": [s_[1] for s_ in SPATIAL_INDEXES]})}
    for v, idx, table, method in SPATIAL_INDEXES:
        if v > want:
            continue
        am = ams.get((idx, table))
        if am != method:
            out.append(f"spatial index {idx} on {table} is {'missing' if am is None else am}, expected {method}")
    if want >= P.TWIN_ROW_SECURITY_VERSION:
        out += row_security_findings(conn, model, version=want)
    if want >= P.TWIN_CONTRIBUTION_ROW_SECURITY_VERSION:
        out += contribution_row_security_findings(conn, model)
    if want >= P.TWIN_INFRASTRUCTURE_VERSION:
        out += infrastructure_row_security_findings(conn, model)
    if want >= P.TWIN_INFRASTRUCTURE_RECONCILIATION_VERSION:
        out += infrastructure_reconciliation_findings(conn, model)
    if want >= P.TWIN_CONDITION_VERSION:
        out += condition_findings(conn, model)
    # A transformation round trip proves the PROJ grids and pipelines the schema relies on work.
    try:
        err = _scalar(conn, """SELECT ST_Distance(p, ST_Transform(ST_Transform(p, 32737), 4326))
                                 FROM (SELECT ST_SetSRID(ST_MakePoint(36.8219, -1.2921), 4326) AS p) x""")
        if err is None or float(err) > 1e-9:
            out.append(f"EPSG:4326 → 32737 → 4326 round trip error {err} degrees exceeds 1e-9")
    except SQLAlchemyError as exc:                    # pragma: no cover — reported, not raised
        out.append(f"coordinate transformation failed: {type(exc).__name__}")
    return out


def row_security_findings(conn: Connection, model: P.RoleModel = P.TWIN, *, version: Optional[int] = None) -> list[str]:
    """Migration 0018 (PRIV-DWL-03, OD-12 option (b)): the database itself hides dwelling rows. A twin database where
    a dwelling-bearing table lacks row security, its FORCE, or exactly its three policies (an extra PERMISSIVE policy
    would open every row), or where the audited reviewer read is missing or not pinned, is not ready. Catalogs only."""
    out: list[str] = []
    s = model.schema
    tables = {name: (rls, force) for name, rls, force in conn.execute(text("""
        SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
         WHERE n.nspname = :s AND c.relname = ANY(:t) AND c.relkind IN ('r', 'p')"""), {"s": s, "t": list(P.TWIN_ROW_SECURITY_TABLES)})}
    policies: dict = {}
    for table, name, cmd, permissive, roles, qual, check in conn.execute(text("""
            SELECT c.relname, p.polname, p.polcmd::text, p.polpermissive,
                   ARRAY(SELECT CASE WHEN r = 0 THEN 'public' ELSE pg_get_userbyid(r) END FROM unnest(p.polroles) r ORDER BY 1),
                   coalesce(pg_get_expr(p.polqual, p.polrelid), ''), coalesce(pg_get_expr(p.polwithcheck, p.polrelid), '')
              FROM pg_policy p JOIN pg_class c ON c.oid = p.polrelid JOIN pg_namespace n ON n.oid = c.relnamespace
             WHERE n.nspname = :s AND c.relname = ANY(:t)"""), {"s": s, "t": list(P.TWIN_ROW_SECURITY_TABLES)}):
        policies.setdefault(table, {})[name] = (cmd, permissive, list(roles), qual, check)
    worker, owner = model.readwrite[0], model.owner
    for t in P.TWIN_ROW_SECURITY_TABLES:
        rls, force = tables.get(t, (False, False))
        if not rls:
            out.append(f"row-level security is not enabled on {t} (dwelling rows would be readable by every credential)")
        if not force:
            out.append(f"row-level security is not FORCED on {t} (the owner's views would return dwelling rows)")
        have = policies.get(t, {})
        want = {f"{t}_{p}" for p in P.TWIN_ROW_SECURITY_POLICIES}
        # 0026 (M10): ONE additional policy on asset and on wsp_identity_ledger — RESTRICTIVE, so it can only narrow.
        # It is expected from version 26 on (infrastructure_row_security_findings checks that it is restrictive and
        # what it says); on an earlier version it is as unexpected as any other policy.
        infra = P.TWIN_INFRASTRUCTURE_RESTRICTIVE_POLICIES.get(t)
        if infra and (version is None or version >= P.TWIN_INFRASTRUCTURE_VERSION):
            want_all = want | {infra}
        else:
            want_all = want
        # 0028 (M12): ONE additional policy on attribute_assertion — RESTRICTIVE as well (condition_findings checks it)
        cond = P.TWIN_CONDITION_RESTRICTIVE_POLICIES.get(t)
        if cond and (version is None or version >= P.TWIN_CONDITION_VERSION):
            want_all = want_all | {cond}
        for extra in sorted(set(have) - want_all):
            out.append(f"unexpected row-security policy {extra} on {t}")
        for missing in sorted(want - set(have)):
            out.append(f"row-security policy {missing} on {t} is missing")
        expect = {f"{t}_public": ("r", ["public"]), f"{t}_registrar": ("*", [worker]), f"{t}_owner": ("*", [owner])}
        for name, (cmd, roles) in expect.items():
            if name in have:
                got_cmd, permissive, got_roles, qual, _check = have[name]
                if (got_cmd, got_roles, permissive) != (cmd, roles, True):
                    out.append(f"row-security policy {name} on {t} applies to {got_cmd}/{','.join(got_roles)}, expected {cmd}/{','.join(roles)}")
                if name.endswith("_public") and qual.strip("() ").lower() in ("", "true"):
                    out.append(f"row-security policy {name} on {t} restricts nothing")
    verified = version is None or version >= P.TWIN_VERIFIED_IDENTITY_VERSION
    readers = ((P.TWIN_RESTRICTED_READ_REQUEST_FUNCTION, P.TWIN_RESTRICTED_READ_FUNCTION) if verified
               else (P.TWIN_RESTRICTED_READ_FUNCTION_0018,))
    for signature in readers:
        fn = conn.execute(text("""SELECT p.prosecdef, pg_get_userbyid(p.proowner),
                                         coalesce(array_to_string(p.proconfig, ',') LIKE '%search_path=%', false)
                                    FROM pg_proc p WHERE p.oid = to_regprocedure(:f)"""), {"f": f"{s}.{signature}"}).first()
        name = signature.split("(")[0]
        if fn is None:
            out.append(f"the audited reviewer read {signature} is missing")
        elif tuple(fn) != (True, owner, True):
            out.append(f"{name} is not a SECURITY DEFINER function of {owner} with a pinned search_path")
    if verified:
        # 0021: the spoofable reader of 0018 (the reviewer as arguments) must be gone, and the verifier present
        if conn.execute(text("SELECT to_regprocedure(:f)"), {"f": f"{s}.{P.TWIN_RESTRICTED_READ_FUNCTION_0018}"}).scalar():
            out.append("0018's twin_restricted_read(…, subject, role, …) still exists: a reviewer could be named by the caller")
        from PE.ops.db import assertions
        if assertions.installed_version(conn) != assertions.VERSION:
            out.append("the database assertion verifier (pe_auth) is missing or outdated: provision the role model "
                       "(python -m PE.ops.db provision --service twin)")
    return out


def contribution_row_security_findings(conn: Connection, model: P.RoleModel = P.TWIN) -> list[str]:
    """Migration 0022 (M7 least privilege): the contribution credential reads only the submissions and the designation
    of the database-verified session. A twin database where one of the two tables lacks row security, a policy of
    P.TWIN_CONTRIBUTION_ROW_SECURITY is missing or applies to other roles or commands, the contributor's policy
    restricts nothing or does not read the verified session, or an extra policy exists (a PERMISSIVE one would open
    every row), is not ready. Catalogs only."""
    out: list[str] = []
    s = model.schema
    prefix = model.owner[: -len("twin_owner")] if model.owner.endswith("twin_owner") else ""
    wanted = P.TWIN_CONTRIBUTION_ROW_SECURITY
    enabled = {name for (name,) in conn.execute(text("""
        SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
         WHERE n.nspname = :s AND c.relname = ANY(:t) AND c.relkind IN ('r', 'p') AND c.relrowsecurity"""),
        {"s": s, "t": list(wanted)})}
    policies: dict = {}
    for table, name, cmd, permissive, roles, qual, check in conn.execute(text("""
            SELECT c.relname, p.polname, p.polcmd::text, p.polpermissive,
                   ARRAY(SELECT CASE WHEN r = 0 THEN 'public' ELSE pg_get_userbyid(r) END FROM unnest(p.polroles) r ORDER BY 1),
                   coalesce(pg_get_expr(p.polqual, p.polrelid), ''), coalesce(pg_get_expr(p.polwithcheck, p.polrelid), '')
              FROM pg_policy p JOIN pg_class c ON c.oid = p.polrelid JOIN pg_namespace n ON n.oid = c.relnamespace
             WHERE n.nspname = :s AND c.relname = ANY(:t)"""), {"s": s, "t": list(wanted)}):
        policies.setdefault(table, {})[name] = (cmd, permissive, list(roles), qual, check)
    for t, specs in wanted.items():
        if t not in enabled:
            out.append(f"row-level security is not enabled on {t} (the contribution credential would read every row)")
        have = policies.get(t, {})
        want = {f"{t}_{suffix}": (cmd, sorted(prefix + r for r in roles), restricts) for suffix, cmd, roles, restricts in specs}
        for extra in sorted(set(have) - set(want)):
            out.append(f"unexpected row-security policy {extra} on {t}")
        for name, (cmd, roles, restricts) in want.items():
            if name not in have:
                out.append(f"row-security policy {name} on {t} is missing")
                continue
            got_cmd, permissive, got_roles, qual, check = have[name]
            if (got_cmd, got_roles, permissive) != (cmd, roles, True):
                out.append(f"row-security policy {name} on {t} applies to {got_cmd}/{','.join(got_roles)}, "
                           f"expected {cmd}/{','.join(roles)}")
            if restricts:
                # the contributor's policy: bound to the verified session, in what it reads AND in what it writes
                for expr in ((qual, check) if cmd == "*" else (qual,)):
                    if "twin_verified_session()" not in expr:
                        out.append(f"row-security policy {name} on {t} is not bound to the verified session")
                        break
    return out


def infrastructure_row_security_findings(conn: Connection, model: P.RoleModel = P.TWIN) -> list[str]:
    """Migration 0026 (M10 Core; 06 §2 C4): the database itself hides sensitive infrastructure. A twin database where
    the register lacks row security, its FORCE or exactly its three policies (an extra PERMISSIVE policy would open
    every row), where its public policy is not the C0 allow-list, where asset or wsp_identity_ledger lacks its
    RESTRICTIVE infrastructure policy (or it is permissive, or names no register), where the register's sensitivity
    class is nullable or has a default, or where an audited infrastructure-read function is missing or not pinned,
    is not ready. Catalogs only."""
    out: list[str] = []
    s, reg = model.schema, P.TWIN_INFRASTRUCTURE_REGISTER
    worker, owner = model.readwrite[0], model.owner
    watched = [reg, *P.TWIN_INFRASTRUCTURE_RESTRICTIVE_POLICIES]
    flags = conn.execute(text("""
        SELECT c.relrowsecurity, c.relforcerowsecurity FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
         WHERE n.nspname = :s AND c.relname = :t AND c.relkind IN ('r', 'p')"""), {"s": s, "t": reg}).first()
    if flags is None:
        return [f"table {reg} is missing: sensitive infrastructure has no register"]
    if not flags[0]:
        out.append(f"row-level security is not enabled on {reg} (C4 infrastructure would be readable by every credential)")
    if not flags[1]:
        out.append(f"row-level security is not FORCED on {reg} (the owner's views would return C4 infrastructure)")
    policies: dict = {}
    for table, name, cmd, permissive, roles, qual in conn.execute(text("""
            SELECT c.relname, p.polname, p.polcmd::text, p.polpermissive,
                   ARRAY(SELECT CASE WHEN r = 0 THEN 'public' ELSE pg_get_userbyid(r) END FROM unnest(p.polroles) r ORDER BY 1),
                   coalesce(pg_get_expr(p.polqual, p.polrelid), '')
              FROM pg_policy p JOIN pg_class c ON c.oid = p.polrelid JOIN pg_namespace n ON n.oid = c.relnamespace
             WHERE n.nspname = :s AND c.relname = ANY(:t)"""), {"s": s, "t": watched}):
        policies.setdefault(table, {})[name] = (cmd, permissive, list(roles), qual)
    have = policies.get(reg, {})
    expect = {f"{reg}_public": ("r", ["public"]), f"{reg}_registrar": ("*", [worker]), f"{reg}_owner": ("*", [owner])}
    for extra in sorted(set(have) - set(expect)):
        out.append(f"unexpected row-security policy {extra} on {reg}")
    for name, (cmd, roles) in expect.items():
        if name not in have:
            out.append(f"row-security policy {name} on {reg} is missing")
            continue
        got_cmd, permissive, got_roles, qual = have[name]
        if (got_cmd, got_roles, permissive) != (cmd, roles, True):
            out.append(f"row-security policy {name} on {reg} applies to {got_cmd}/{','.join(got_roles)}, expected {cmd}/{','.join(roles)}")
        if name.endswith("_public") and ("sensitivity_class" not in qual or "'C0'" not in qual or "C4" in qual
                                         or " OR " in qual.upper()):
            out.append(f"row-security policy {name} on {reg} is not the C0 allow-list")
    for table, name in P.TWIN_INFRASTRUCTURE_RESTRICTIVE_POLICIES.items():
        got = policies.get(table, {}).get(name)
        if got is None:
            out.append(f"row-security policy {name} on {table} is missing (C4 infrastructure identities would be readable)")
            continue
        cmd, permissive, roles, qual = got
        if permissive:
            out.append(f"row-security policy {name} on {table} is PERMISSIVE: it would open rows instead of narrowing them")
        if (cmd, roles) != ("r", ["public"]):
            out.append(f"row-security policy {name} on {table} applies to {cmd}/{','.join(roles)}, expected r/public")
        if any(k not in qual for k in P.TWIN_INFRASTRUCTURE_KINDS) or "twin_restricted_record_reader()" not in qual \
                or ("infrastructure_asset" if table == "asset" else "asset") not in qual:
            out.append(f"row-security policy {name} on {table} does not bind every infrastructure kind to its register row")
    col = conn.execute(text("""
        SELECT a.attnotnull, d.adbin IS NOT NULL FROM pg_attribute a
          JOIN pg_class c ON c.oid = a.attrelid JOIN pg_namespace n ON n.oid = c.relnamespace
          LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
         WHERE n.nspname = :s AND c.relname = :t AND a.attname = 'sensitivity_class' AND NOT a.attisdropped"""),
        {"s": s, "t": reg}).first()
    if col is None or not col[0] or col[1]:
        out.append(f"{reg}.sensitivity_class is missing, nullable or has a default: an asset could be stored unclassified")
    for signature in (P.TWIN_INFRASTRUCTURE_READ_REQUEST_FUNCTION, P.TWIN_INFRASTRUCTURE_READ_FUNCTION):
        fn = conn.execute(text("""SELECT p.prosecdef, pg_get_userbyid(p.proowner),
                                         coalesce(array_to_string(p.proconfig, ',') LIKE '%search_path=%', false)
                                    FROM pg_proc p WHERE p.oid = to_regprocedure(:f)"""), {"f": f"{s}.{signature}"}).first()
        if fn is None:
            out.append(f"the audited infrastructure read {signature} is missing")
        elif tuple(fn) != (True, owner, True):
            out.append(f"{signature.split('(')[0]} is not a SECURITY DEFINER function of {owner} with a pinned search_path")
    return out


def infrastructure_reconciliation_findings(conn: Connection, model: P.RoleModel = P.TWIN) -> list[str]:
    """Migration 0027 (M10 reconciliation): the generalised public cells and the source observations are hidden by the
    database itself — row security ENABLED and FORCED with exactly the three policies of the 0018 pattern, the public
    one bound to what decides (the verified decisions in force; the caller's readable C4-free register). The dam-internal
    CHECK must be present, and the Owner-decision verifier must read pe_auth. Catalogs only."""
    out: list[str] = []
    s = model.schema
    worker, owner = model.readwrite[0], model.owner
    tables = list(P.TWIN_INFRASTRUCTURE_ROW_SECURITY_0027)
    flags = {n: (r, f) for n, r, f in conn.execute(text("""
        SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
         WHERE n.nspname = :s AND c.relname = ANY(:t) AND c.relkind IN ('r', 'p')"""), {"s": s, "t": tables})}
    policies: dict = {}
    for table, name, cmd, permissive, roles, qual in conn.execute(text("""
            SELECT c.relname, p.polname, p.polcmd::text, p.polpermissive,
                   ARRAY(SELECT CASE WHEN r = 0 THEN 'public' ELSE pg_get_userbyid(r) END FROM unnest(p.polroles) r ORDER BY 1),
                   coalesce(pg_get_expr(p.polqual, p.polrelid), '')
              FROM pg_policy p JOIN pg_class c ON c.oid = p.polrelid JOIN pg_namespace n ON n.oid = c.relnamespace
             WHERE n.nspname = :s AND c.relname = ANY(:t)"""), {"s": s, "t": tables}):
        policies.setdefault(table, {})[name] = (cmd, permissive, list(roles), qual)
    for t, binds in P.TWIN_INFRASTRUCTURE_ROW_SECURITY_0027.items():
        rls, force = flags.get(t, (False, False))
        if not rls:
            out.append(f"row-level security is not enabled on {t} (C4 infrastructure would be readable by every credential)")
        if not force:
            out.append(f"row-level security is not FORCED on {t}")
        have = policies.get(t, {})
        expect = {f"{t}_public": ("r", ["public"]), f"{t}_registrar": ("*", [worker]), f"{t}_owner": ("*", [owner])}
        for extra in sorted(set(have) - set(expect)):
            out.append(f"unexpected row-security policy {extra} on {t}")
        for name, (cmd, roles) in expect.items():
            if name not in have:
                out.append(f"row-security policy {name} on {t} is missing")
                continue
            got_cmd, permissive, got_roles, qual = have[name]
            if (got_cmd, got_roles, permissive) != (cmd, roles, True):
                out.append(f"row-security policy {name} on {t} applies to {got_cmd}/{','.join(got_roles)}, expected {cmd}/{','.join(roles)}")
            if name.endswith("_public") and (binds not in qual or " OR " in qual.upper()):
                out.append(f"row-security policy {name} on {t} is not bound to {binds}")
    if not _scalar(conn, """SELECT 1 FROM pg_constraint c JOIN pg_class t ON t.oid = c.conrelid JOIN pg_namespace n ON n.oid = t.relnamespace
                             WHERE n.nspname = :s AND t.relname = 'infrastructure_asset' AND c.conname = 'infrastructure_asset_dam_internal_is_c4'
                               AND c.contype = 'c' AND c.convalidated""", s=s):
        out.append("infrastructure_asset_dam_internal_is_c4 is missing: a dam-internal component could be stored as C0")
    src = _scalar(conn, "SELECT prosrc FROM pg_proc WHERE oid = to_regprocedure(:f)", f=f"{s}.twin_owner_decision_verify()")
    if not src or "pe_auth.claims('pe-db:twin')" not in src or "pe-project-owner" not in src:
        out.append("twin_owner_decision_verify() does not verify the Project Owner's assertion (pe_auth.claims)")
    return out


def condition_findings(conn: Connection, model: P.RoleModel = P.TWIN) -> list[str]:
    """Migration 0028 (M12 building condition; 06 §2–§3: owner-controlled C2 / C3 records). A twin database where an
    assertion with non-public provenance is readable by the API's credentials (the RESTRICTIVE policy on
    attribute_assertion is missing, permissive, or does not read the provenance access class), where the audited owner
    path is missing or not a pinned SECURITY DEFINER function of the owner, or where the vocabulary is empty, is not
    ready. Catalogs and the reference table only."""
    out: list[str] = []
    s, owner = model.schema, model.owner
    for table, name in P.TWIN_CONDITION_RESTRICTIVE_POLICIES.items():
        row = conn.execute(text("""
            SELECT p.polcmd::text, p.polpermissive, coalesce(pg_get_expr(p.polqual, p.polrelid), '')
              FROM pg_policy p JOIN pg_class c ON c.oid = p.polrelid JOIN pg_namespace n ON n.oid = c.relnamespace
             WHERE n.nspname = :s AND c.relname = :t AND p.polname = :p"""), {"s": s, "t": table, "p": name}).first()
        if row is None:
            out.append(f"row-security policy {name} on {table} is missing (owner-controlled condition assertions would be readable)")
            continue
        cmd, permissive, qual = row
        if permissive or cmd != "r":
            out.append(f"row-security policy {name} on {table} is not a RESTRICTIVE SELECT policy")
        if "access_class" not in qual or "provenance" not in qual or "twin_restricted_record_reader()" not in qual:
            out.append(f"row-security policy {name} on {table} does not bind a row to the access class of its provenance")
    for signature in P.TWIN_CONDITION_DEFINER_FUNCTIONS:
        fn = conn.execute(text("""SELECT p.prosecdef, pg_get_userbyid(p.proowner),
                                         coalesce(array_to_string(p.proconfig, ',') LIKE '%search_path=%', false)
                                    FROM pg_proc p WHERE p.oid = to_regprocedure(:f)"""), {"f": f"{s}.{signature}"}).first()
        if fn is None:
            out.append(f"the audited owner function {signature} is missing")
        elif tuple(fn) != (True, owner, True):
            out.append(f"{signature.split('(')[0]} is not a SECURITY DEFINER function of {owner} with a pinned search_path")
    if not conn.execute(text("SELECT to_regprocedure(:f)"), {"f": f"{s}.twin_professional_verification_available()"}).scalar():
        out.append("twin_professional_verification_available() is missing: a condition assertion could be recorded as professionally verified")
    return out


def ready(conn: Connection, model: P.RoleModel = P.TWIN) -> list[str]:
    """What a RUNTIME session (twin_worker / twin_api) must see before it touches anything: a ready
    schema at this release AND a connected role with no more than runtime privileges."""
    return findings(conn, model) + P.runtime_self_check(
        conn, append_only=model.append_only, guards=model.guards, schema=model.schema,
        migration_only=model.migration_only)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m PE.twin.schema_check", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--role", choices=("runtime", "migration"), default="runtime")
    ap.add_argument("--prefix", default="")
    a = ap.parse_args(argv)
    model = P.TWIN.with_prefix(a.prefix) if a.prefix else P.TWIN
    from PE.twin import db
    try:
        if a.role == "runtime":
            eng = db.runtime_engine(verify=False)
        else:
            eng = db.migration_engine(model)
        with eng.connect() as conn:
            found = ready(conn, model) if a.role == "runtime" else findings(conn, model)
            facts = postgis_facts(conn)
        eng.dispose()
    except (db.ConfigurationError, SQLAlchemyError) as exc:
        detail = getattr(exc, "orig", None) or exc
        print(f"error: {type(detail).__name__}: {str(detail).strip()}", file=sys.stderr)
        return 2
    print(f"PostgreSQL {facts['server_version']}; PostGIS {facts.get('postgis')}; "
          f"GEOS {facts.get('geos')}; PROJ {facts.get('proj')}")
    for f in found:
        print(f"FINDING {f}")
    print("twin schema: " + (f"{len(found)} finding(s)" if found else "READY"))
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
