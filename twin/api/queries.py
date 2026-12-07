"""The reads of the twin API. Every function takes a DB-API cursor of the READ credential (twin_api: SELECT only)
and returns plain dicts. Geometry leaves the database as GeoJSON in EPSG:4326, lon/lat order, 7 decimals (02 §7).

Keyset pagination: a page is `limit` rows after an opaque cursor (the last key of the previous page); the caller
gets `next_cursor` only when another page exists. No OFFSET, no unbounded result.
"""
from __future__ import annotations

import base64
import json
import re
from typing import Optional, Sequence

from . import config
from .errors import ApiError

_TS = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}\Z")

BUILDING = "building"          # the only kind spatial lookup returns: never a dwelling or another restricted kind


# ---- cursors -------------------------------------------------------------------------------------------------------
def encode_cursor(key: Sequence) -> str:
    return base64.urlsafe_b64encode(json.dumps(list(key), separators=(",", ":")).encode()).decode().rstrip("=")


def decode_cursor(cursor: Optional[str], shape: str) -> Optional[list]:
    """`shape` names the key of the page the cursor belongs to: one letter per slot — s: text, i: integer,
    t: the timestamp text this module writes. A cursor is opaque to a client but it is still input: one that
    decodes to another shape is refused here (422), never passed to the database to fail there."""
    if cursor is None or cursor == "":
        return None
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        key = json.loads(raw)
    except (ValueError, TypeError, RecursionError):
        raise ApiError(422, "invalid_input", "cursor is not a cursor of this API") from None
    ok = isinstance(key, list) and len(key) == len(shape) and all(
        (isinstance(k, int) and not isinstance(k, bool) and 0 <= k < 2 ** 62) if kind == "i" else
        (isinstance(k, str) and len(k) <= 400 and "\x00" not in k and (kind != "t" or bool(_TS.fullmatch(k))))
        for k, kind in zip(key, shape))
    if not ok:
        raise ApiError(422, "invalid_input", "cursor is not a cursor of this API")
    return key


def _page(rows: list, limit: int, key) -> tuple[list, Optional[str]]:
    if len(rows) > limit:
        rows = rows[:limit]
        return rows, encode_cursor(key(rows[-1]))
    return rows, None


def _geojson(col: str) -> str:
    return f"ST_AsGeoJSON({col}, 7)::jsonb"


# ---- assets --------------------------------------------------------------------------------------------------------
_PROVENANCE = """jsonb_build_object('provenance_uid', pr.provenance_uid, 'source_id', pr.source_id, 'layer', pr.layer,
                 'origin_class', pr.origin_class, 'rests_on_simulation', pr.rests_on_simulation,
                 'review_state', pr.review_state, 'method', pr.method)"""
_FEATURE_COLS = ("wsp_id", "kind", "status", "geometry_version", "geometry", "provenance")
_FEATURE_SQL = f"""
    SELECT s.wsp_id, s.kind, s.status, v.version, {_geojson('v.geom')},
           CASE WHEN pr.provenance_uid IS NULL THEN NULL ELSE {_PROVENANCE} END
      FROM asset_geometry_version v
      JOIN asset s ON s.asset_uid = v.asset_uid
      LEFT JOIN provenance pr ON pr.provenance_uid = v.provenance_uid
     WHERE v.superseded_at IS NULL AND s.kind = '{BUILDING}'
       AND (%(status)s::text IS NULL OR s.status = %(status)s)
       AND (%(after)s::text IS NULL OR s.wsp_id > %(after)s)
       AND {{spatial}}
     ORDER BY s.wsp_id LIMIT %(limit)s"""    # nosec B608  # every interpolation (_geojson, _PROVENANCE, BUILDING) is a constant of this module; {spatial} is filled later from module literals; request values are bound parameters


def _features(cur, spatial: str, params: dict, status: Optional[str], cursor: Optional[str], limit: int) -> dict:
    after = decode_cursor(cursor, "s")
    cur.execute(_FEATURE_SQL.format(spatial=spatial),
                {**params, "status": status, "after": after[0] if after else None, "limit": limit + 1})
    rows = [dict(zip(_FEATURE_COLS, r)) for r in cur.fetchall()]
    for r in rows:
        if r["provenance"] is None:
            r["provenance"] = "PROVENANCE MISSING"            # 04 §7: never a default of 'verified'
    rows, nxt = _page(rows, limit, lambda r: [r["wsp_id"]])
    return {"features": rows, "count": len(rows), "next_cursor": nxt}


def assets_in_bbox(cur, bbox: Sequence[float], *, status: Optional[str], cursor: Optional[str], limit: int) -> dict:
    return _features(cur, "v.geom && ST_MakeEnvelope(%(w)s, %(s)s, %(e)s, %(n)s, 4326) "
                          "AND ST_Intersects(v.geom, ST_MakeEnvelope(%(w)s, %(s)s, %(e)s, %(n)s, 4326))",
                     dict(zip("wsen", bbox)), status, cursor, limit)


def assets_near_point(cur, lon: float, lat: float, radius_m: float, *, status: Optional[str], cursor: Optional[str],
                      limit: int) -> dict:
    # geodesic distance (geography): metres are never measured in degrees. The distance test alone casts the column
    # and therefore cannot use the GiST index on geom — every current footprint would be read for one click. The
    # first condition is an index-supported box that CONTAINS the search circle (the circle, buffered on the spheroid
    # and 10 % wider than asked: a superset by construction), the second decides exactly.
    return _features(cur, "v.geom && ST_Envelope(ST_Buffer(ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326)::geography, "
                          "%(r)s * 1.1 + 1)::geometry) "
                          "AND ST_DWithin(v.geom::geography, ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326)::geography, %(r)s)",
                     {"lon": lon, "lat": lat, "r": radius_m}, status, cursor, limit)


def assets_intersecting(cur, geojson: str, *, status: Optional[str], cursor: Optional[str], limit: int) -> dict:
    # the explicit `&&` (implied by ST_Intersects) is the index condition: under row-level security (twin 0018) only a
    # LEAKPROOF operator can be one, and provisioning marks the bounding-box operator so
    return _features(cur, "v.geom && ST_SetSRID(ST_GeomFromGeoJSON(%(g)s), 4326) "
                          "AND ST_Intersects(v.geom, ST_SetSRID(ST_GeomFromGeoJSON(%(g)s), 4326))", {"g": geojson}, status, cursor,
                     limit)


def geometry_facts(cur, geojson: str) -> dict:
    """What the database makes of a caller's GeoJSON geometry (validation happens before any table is read)."""
    cur.execute("""SELECT GeometryType(g), ST_IsValid(g), ST_IsEmpty(g), ST_NPoints(g),
                          ST_Area(ST_Envelope(g)::geography) / 1e6, ST_XMin(g), ST_YMin(g), ST_XMax(g), ST_YMax(g)
                     FROM (SELECT ST_SetSRID(ST_GeomFromGeoJSON(%s), 4326) AS g) x""", (geojson,))
    return dict(zip(("type", "valid", "empty", "points", "envelope_km2", "xmin", "ymin", "xmax", "ymax"), cur.fetchone()))


def bbox_km2(cur, bbox: Sequence[float]) -> float:
    cur.execute("SELECT ST_Area(ST_MakeEnvelope(%s, %s, %s, %s, 4326)::geography) / 1e6", tuple(bbox))
    return float(cur.fetchone()[0])


def asset(cur, wsp_id: str) -> Optional[dict]:
    cur.execute(f"""
        SELECT s.asset_uid::text, s.wsp_id, s.kind, s.status, s.origin_class::text, s.created_at, s.valid_from, s.valid_to,
               l.issued_at, v.version, {_geojson('v.geom')}, CASE WHEN pr.provenance_uid IS NULL THEN NULL ELSE {_PROVENANCE} END,
               (SELECT count(*) FROM asset_xref x WHERE x.asset_uid = s.asset_uid AND x.valid_to IS NULL),
               (SELECT count(*) FROM asset_geometry_version g WHERE g.asset_uid = s.asset_uid),
               (SELECT count(*) FROM asset_lineage e WHERE s.asset_uid = ANY (e.from_assets || e.to_assets)),
               (SELECT to_jsonb(a) - 'asset_uid' - 'decision_uid' - 'evidence' - 'geometry_provenance_uid'
                  FROM v_identity_admission a WHERE a.asset_uid = s.asset_uid)
          FROM asset s
          LEFT JOIN wsp_identity_ledger l ON l.wsp_id = s.wsp_id
          LEFT JOIN asset_geometry_version v ON v.asset_uid = s.asset_uid AND v.superseded_at IS NULL
          LEFT JOIN provenance pr ON pr.provenance_uid = v.provenance_uid
         WHERE s.wsp_id = %s""", (wsp_id,))   # nosec B608  # constants only
    row = cur.fetchone()
    if row is None:
        return None
    cols = ("asset_uid", "wsp_id", "kind", "status", "origin_class", "created_at", "valid_from", "valid_to", "issued_at",
            "geometry_version", "geometry", "provenance", "open_source_references", "geometry_versions", "lineage_events",
            "admission")
    return asset_record(dict(zip(cols, row)))


def asset_record(out: dict) -> dict:
    """An asset row as the API returns it (also for a row returned by the audited restricted read, twin 0018)."""
    if out["geometry"] is not None and out["provenance"] is None:
        out["provenance"] = "PROVENANCE MISSING"
    return out


def successors(cur, asset_uid: str) -> list[dict]:
    """Where an identity that ended leads: the assets that replaced it, by following the lineage."""
    cur.execute("""
        WITH RECURSIVE nxt AS (
            SELECT unnest(l.to_assets) AS uid, l.event_type, 1 AS depth FROM asset_lineage l
             WHERE %(u)s::uuid = ANY (l.from_assets) AND l.event_type IN ('split', 'merge', 'replaced_by', 'duplicate_correction')
            UNION
            SELECT unnest(l.to_assets), l.event_type, n.depth + 1 FROM asset_lineage l JOIN nxt n ON n.uid = ANY (l.from_assets)
             WHERE l.event_type IN ('split', 'merge', 'replaced_by', 'duplicate_correction') AND n.depth < 20)
        SELECT DISTINCT s.wsp_id, s.status, n.event_type, n.depth FROM nxt n JOIN asset s ON s.asset_uid = n.uid
         WHERE s.asset_uid <> %(u)s::uuid ORDER BY n.depth, s.wsp_id""", {"u": asset_uid})
    return [dict(zip(("wsp_id", "status", "via", "depth"), r)) for r in cur.fetchall()]


# Native references that say where a LISTING is (twin/identity/references.py RESTRICTED_SOURCES): which building a
# listing is in is private by default (privacy policy PRIV-DEF-02). They are shown to identity reviewers only.
RESTRICTED_REFERENCE_SOURCES = ["weespas.property"]


def xrefs(cur, asset_uid: str, *, cursor: Optional[str], limit: int, restricted: bool = False) -> dict:
    after = decode_cursor(cursor, "sst")
    cur.execute("""
        SELECT x.source_id, x.external_id, x.source_version, x.match_method, x.match_confidence, x.review_state, x.valid_from,
               x.valid_to, x.valid_to IS NULL, r.source_native_id, ds.name, ds.licence_verified,
               to_char(x.valid_from AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US')
          FROM asset_xref x JOIN data_source ds ON ds.source_id = x.source_id
          LEFT JOIN source_record r ON r.source_record_key = x.external_id
         WHERE x.asset_uid = %(u)s AND (%(all)s OR x.source_id <> ALL (%(hidden)s))
           AND (%(a0)s::text IS NULL OR (x.source_id, x.external_id, x.valid_from) > (%(a0)s, %(a1)s, %(a2)s::timestamp AT TIME ZONE 'UTC'))
         ORDER BY x.source_id, x.external_id, x.valid_from LIMIT %(limit)s""",
                {"u": asset_uid, "a0": after[0] if after else None, "a1": after[1] if after else None,
                 "a2": after[2] if after else None, "limit": limit + 1, "all": restricted,
                 "hidden": RESTRICTED_REFERENCE_SOURCES})
    cols = ("source_id", "external_id", "source_version", "match_method", "match_confidence", "review_state", "valid_from",
            "valid_to", "open", "source_native_id", "source_name", "licence_verified", "_k")
    return _xref_page([dict(zip(cols, r)) for r in cur.fetchall()], limit)


def _xref_page(rows: list, limit: int) -> dict:
    rows, nxt = _page(rows, limit, lambda r: [r["source_id"], r["external_id"], r["_k"]])
    for r in rows:
        del r["_k"]
    return {"items": rows, "count": len(rows), "next_cursor": nxt}


def xref_page(rows: list, *, cursor: Optional[str], limit: int) -> dict:
    """A page of the references returned by the audited restricted read (all of them, in key order): the same
    cursor and the same page as xrefs() gives for the rows it can read."""
    after = decode_cursor(cursor, "sst")
    if after:
        rows = [r for r in rows if (r["source_id"], r["external_id"], r["_k"]) > tuple(after)]
    return _xref_page(rows[:limit + 1], limit)


def geometry_versions(cur, asset_uid: str) -> list[dict]:
    cur.execute(f"""
        SELECT v.version, {_geojson('v.geom')}, encode(sha256(ST_AsEWKB(v.geom)), 'hex'), v.valid_from, v.valid_to, v.recorded_at,
               v.superseded_at, v.superseded_at IS NULL, CASE WHEN pr.provenance_uid IS NULL THEN NULL ELSE {_PROVENANCE} END,
               ST_Area(v.geom::geography)
          FROM asset_geometry_version v LEFT JOIN provenance pr ON pr.provenance_uid = v.provenance_uid
         WHERE v.asset_uid = %s ORDER BY v.version DESC LIMIT %s""", (asset_uid, config.DETAIL_MAX))   # nosec B608  # constants only
    cols = ("version", "geometry", "geometry_sha256", "valid_from", "valid_to", "recorded_at", "superseded_at", "current",
            "provenance", "area_m2")
    return geometry_version_rows([dict(zip(cols, r)) for r in reversed(cur.fetchall())])   # the newest DETAIL_MAX, oldest first


def geometry_version_rows(out: list) -> list[dict]:
    for r in out:
        r["provenance"] = r["provenance"] or "PROVENANCE MISSING"
    return out


def lineage(cur, asset_uid: str, *, restricted: bool = False) -> list[dict]:
    cur.execute("""
        SELECT l.event_uid::text, l.event_type, l.change_class, l.effective_date, l.recorded_at, l.actor_subject,
               l.adjudication_request_uid::text, l.evidence_ref,
               ARRAY(SELECT s.wsp_id FROM asset s WHERE s.asset_uid = ANY (l.from_assets) ORDER BY 1),
               ARRAY(SELECT s.wsp_id FROM asset s WHERE s.asset_uid = ANY (l.to_assets) ORDER BY 1)
          FROM asset_lineage l WHERE %s::uuid = ANY (l.from_assets || l.to_assets)
         ORDER BY l.recorded_at DESC, l.event_seq DESC LIMIT %s""", (asset_uid, config.DETAIL_MAX))
    cols = ("event_uid", "event_type", "change_class", "effective_date", "recorded_at", "actor_subject",
            "adjudication_request_uid", "evidence_ref", "from", "to")
    return lineage_events([dict(zip(cols, r)) for r in reversed(cur.fetchall())], restricted=restricted)   # oldest first


def lineage_events(events: list, *, restricted: bool = False) -> list[dict]:
    out = []
    for e in events:
        try:                                   # M5.1 / M5.2 write {"actor", "reason", "evidence_ref"} as JSON text
            ref = json.loads(e.pop("evidence_ref"))
            e["reason"], e["actor"] = ref.get("reason"), ref.get("actor")
        except (ValueError, AttributeError):
            ref, e["reason"], e["actor"] = {}, None, None
        if e["event_type"] in ("source_reference_added", "source_reference_removed"):
            try:                               # M5.2 WS2: which identifier namespace the reference belongs to
                e["reference_source"] = json.loads(ref.get("evidence_ref") or "{}").get("source_id")
            except (ValueError, AttributeError):
                e["reference_source"] = None
            if not restricted and e["reference_source"] in RESTRICTED_REFERENCE_SOURCES:
                continue                       # that a listing refers to this building is for identity reviewers only
        out.append(e)
    return out


def attributes(cur, asset_uid: str) -> list[dict]:
    cur.execute("""
        SELECT c.attribute, c.value, c.unit, c.confidence, c.evidence_state, c.origin_class::text, c.tier, c.has_conflict,
               c.live_assertions, c.valid_from, c.valid_to, c.recorded_at, pr.source_id, pr.review_state, pr.rests_on_simulation
          FROM v_attribute_current c LEFT JOIN provenance pr ON pr.provenance_uid = c.provenance_uid
         WHERE c.asset_uid = %s ORDER BY c.attribute LIMIT %s""", (asset_uid, config.DETAIL_MAX))
    cols = ("attribute", "value", "unit", "confidence", "evidence_state", "origin_class", "precedence_tier", "has_conflict",
            "live_assertions", "valid_from", "valid_to", "recorded_at", "source_id", "provenance_review_state",
            "rests_on_simulation")
    return attribute_rows([dict(zip(cols, r)) for r in cur.fetchall()])


def attribute_rows(out: list) -> list[dict]:
    for r in out:
        if r["source_id"] is None:
            r["provenance"] = "PROVENANCE MISSING"
        if r["confidence"] is None:
            r["confidence"] = "UNKNOWN"                     # 04 §5: NULL is unknown, never 1
    return out


def resolve_xref(cur, source_id: str, external_id: str, *, restricted: bool = False) -> list[dict]:
    if source_id in RESTRICTED_REFERENCE_SOURCES and not restricted:
        return []                      # the same answer as an identifier that was never registered: nothing is confirmed
    cur.execute("""SELECT s.wsp_id, s.kind, s.status, x.source_version, x.match_method, x.review_state, x.valid_from, x.valid_to,
                          x.valid_to IS NULL
                     FROM asset_xref x JOIN asset s ON s.asset_uid = x.asset_uid
                    WHERE x.source_id = %s AND x.external_id = %s AND s.kind = %s
                    ORDER BY x.valid_to IS NOT NULL, x.valid_from DESC LIMIT 50""", (source_id, external_id, BUILDING))
    cols = ("wsp_id", "kind", "status", "source_version", "match_method", "review_state", "valid_from", "valid_to", "open")
    return [dict(zip(cols, r)) for r in cur.fetchall()]


# ---- candidates (reviewer) -----------------------------------------------------------------------------------------
def candidate(cur, processing_run_id: str, candidate_id: str) -> Optional[dict]:
    cur.execute(f"""
        SELECT v.processing_run_id, v.evidence_class, v.candidate_id, v.county_key, v.m4_candidate_status, v.m4_review_required,
               v.member_count, v.n_sources, v.candidate_state, v.wsp_id, v.asset_status, v.resolved_by, v.resolved_at,
               c.review_reasons, c.member_sources, c.detection_confidence, c.match_confidence, c.source_corroboration,
               c.identity_status, {_geojson('c.geom')}, c.geometry_sha256, c.run_no
          FROM v_candidate_resolution v JOIN m4_candidate c ON c.run_no = v.run_no AND c.candidate_id = v.candidate_id
         WHERE v.processing_run_id = %s AND v.candidate_id = %s""", (processing_run_id, candidate_id))   # nosec B608  # _geojson() of a literal column; values are bound
    row = cur.fetchone()
    if row is None:
        return None
    cols = ("processing_run_id", "evidence_class", "candidate_id", "county_key", "m4_candidate_status", "m4_review_required",
            "member_count", "n_sources", "candidate_state", "wsp_id", "asset_status", "resolved_by", "resolved_at",
            "m4_review_reasons", "member_sources", "detection_confidence", "m4_match_confidence", "source_corroboration",
            "m4_identity_status", "geometry", "geometry_sha256", "run_no")
    out = dict(zip(cols, row))
    out["members"] = candidate_members(cur, out.pop("run_no"), candidate_id)
    out["identity"] = ("permanent identity " + out["wsp_id"]) if out["wsp_id"] else "none — a run-scoped candidate, not a permanent identity"
    return out


def candidate_members(cur, run_no: int, candidate_id: str) -> list[dict]:
    cur.execute(f"""
        SELECT f.footprint_id, f.source_id, f.source_key, f.source_record_key, f.source_native_id, sr.source_release, sf.file_path,
               r.source_locator, m.is_representative, f.source_confidence, f.source_height_m, f.geometry_sha256, f.geometry_ops,
               f.geometry_valid_in_source, f.area_utm37s_m2, f.licence_id, {_geojson('f.geom')},
               (SELECT s.wsp_id FROM asset_xref x JOIN asset s ON s.asset_uid = x.asset_uid
                 WHERE x.external_id = f.source_record_key AND x.source_id = f.source_id AND x.valid_to IS NULL)
          FROM m4_candidate_member m
          JOIN m4_source_footprint f ON f.run_no = m.run_no AND f.footprint_id = m.footprint_id
          JOIN source_record r ON r.source_record_key = f.source_record_key
          JOIN source_file sf ON sf.file_no = r.file_no JOIN source_release sr ON sr.release_no = sf.release_no
         WHERE m.run_no = %s AND m.candidate_id = %s ORDER BY f.source_key, f.source_record_key""", (run_no, candidate_id))  # nosec B608  # _geojson() of a literal column; values are bound
    cols = ("footprint_id", "source_id", "source_key", "source_record_key", "source_native_id", "source_release", "source_file",
            "source_locator", "is_representative", "source_confidence", "source_height_m", "geometry_sha256", "geometry_ops",
            "geometry_valid_in_source", "area_m2", "licence_id", "geometry", "referenced_by_wsp_id")
    return [dict(zip(cols, r)) for r in cur.fetchall()]


# ---- proposals and the review queue (reviewer) ---------------------------------------------------------------------
_PROPOSAL_COLS = ("proposal_uid", "proposal_seq", "proposal_kind", "state", "band", "score", "score_kind", "rule",
                  "proposed_relation", "review_required", "authority", "relationship", "county_key", "processing_run_id",
                  "candidate_id", "a_wsp_id", "a_status", "b_wsp_id", "b_status", "evidence_fingerprint", "created_at",
                  "adjudication_uid", "adjudicated_outcome", "decided_at", "supersedes_proposal_uid", "prior_adjudication_uid",
                  "centroid")
_PROPOSAL_SQL = """
    SELECT p.proposal_uid::text, p.proposal_seq, p.proposal_kind, v.state, p.band, p.score, p.score_kind, p.rule,
           p.proposed_relation, p.review_required, p.authority, p.relationship, p.county_key, r.processing_run_id,
           p.candidate_id, sa.wsp_id, sa.status, sb.wsp_id, sb.status, p.evidence_fingerprint, p.created_at,
           v.adjudication_uid::text, v.adjudicated_outcome, v.decided_at, p.supersedes_proposal_uid::text,
           p.prior_adjudication_uid::text,
           (SELECT ST_AsGeoJSON(ST_PointOnSurface(g.geom), 7)::jsonb FROM asset_geometry_version g
             WHERE g.asset_uid = p.b_asset_uid AND g.version = p.b_geometry_version)
      FROM match_proposal p
      JOIN v_match_proposal_state v ON v.proposal_uid = p.proposal_uid
      JOIN asset sb ON sb.asset_uid = p.b_asset_uid
      LEFT JOIN asset sa ON sa.asset_uid = p.a_asset_uid
      LEFT JOIN m4_run r ON r.run_no = p.run_no"""


def proposals(cur, *, state: Optional[str], band: Optional[str], kind: Optional[str], county: Optional[str],
              review_required: Optional[bool], wsp_id: Optional[str], cursor: Optional[str], limit: int) -> dict:
    after = decode_cursor(cursor, "i")
    cur.execute(_PROPOSAL_SQL + """
     WHERE (%(state)s::text IS NULL OR v.state = %(state)s)
       AND (%(band)s::text IS NULL OR p.band = %(band)s)
       AND (%(kind)s::text IS NULL OR p.proposal_kind = %(kind)s)
       AND (%(county)s::text IS NULL OR p.county_key = %(county)s)
       AND (%(rr)s::boolean IS NULL OR p.review_required = %(rr)s)
       AND (%(wsp)s::text IS NULL OR %(wsp)s IN (sa.wsp_id, sb.wsp_id))
       AND (%(after)s::bigint IS NULL OR p.proposal_seq > %(after)s)
     ORDER BY p.proposal_seq LIMIT %(limit)s""",
                {"state": state, "band": band, "kind": kind, "county": county, "rr": review_required, "wsp": wsp_id,
                 "after": after[0] if after else None, "limit": limit + 1})
    rows = [dict(zip(_PROPOSAL_COLS, r)) for r in cur.fetchall()]
    rows, nxt = _page(rows, limit, lambda r: [r["proposal_seq"]])
    return {"items": rows, "count": len(rows), "next_cursor": nxt}


def queue_summary(cur) -> dict:
    cur.execute("""SELECT count(*), count(*) FILTER (WHERE p.band = 'auto_match_band'), count(*) FILTER (WHERE p.band = 'review_band'),
                          count(*) FILTER (WHERE p.band = 'not_comparable'), count(DISTINCT (p.run_no, p.candidate_id))
                     FROM match_proposal p JOIN v_match_proposal_state v ON v.proposal_uid = p.proposal_uid
                    WHERE v.state = 'open' AND p.review_required""")
    row = cur.fetchone()
    return dict(zip(("open_items", "in_automatic_band", "in_review_band", "not_comparable", "candidate_groups"), row))


_OUTCOMES = {"candidate_asset": [
    {"outcome": "same", "meaning": "the candidate's source records describe this asset's building: they are registered on it"},
    {"outcome": "different", "meaning": "two distinct buildings: nothing changes; this pair is not proposed again on the same evidence"},
    {"outcome": "split", "meaning": "the asset is really several structures: it ends and each named candidate becomes a new identity"},
    {"outcome": "merge", "merge_kind": "physical_merge",
     "meaning": "separate structures became one new structure: the named assets end and the candidate becomes the new identity"},
    {"outcome": "not_a_building", "meaning": "the candidate (or the named asset) is not a building; source records stay on record"}],
    "asset_asset": [
    {"outcome": "merge", "merge_kind": "duplicate_correction",
     "meaning": "one unchanged building with two identities: the earlier-created identity is kept (then the lexically smaller "
                "wsp_id), the other is retired and its references are carried over"},
    {"outcome": "merge", "merge_kind": "physical_merge",
     "meaning": "separate structures became one new structure: both identities end; a named candidate becomes the new identity"},
    {"outcome": "different", "meaning": "two distinct buildings: nothing changes; this pair is not proposed again on the same evidence"},
    {"outcome": "not_a_building", "meaning": "the named asset is not a building: it is retired; its references stay on record"}]}


def proposal(cur, proposal_uid: str) -> Optional[dict]:
    cur.execute(_PROPOSAL_SQL + " WHERE p.proposal_uid = %s", (proposal_uid,))
    row = cur.fetchone()
    if row is None:
        return None
    out = dict(zip(_PROPOSAL_COLS, row))
    cur.execute(f"""
        SELECT p.features, p.m4_pairs, p.a_source_records, p.b_source_records, p.a_geometry_version, p.a_geometry_sha256,
               p.b_geometry_version, p.b_geometry_sha256, p.method_id, p.config_sha256, mr.config, mr.match_run_uid::text,
               mr.started_at, p.run_no, p.a_asset_uid::text, p.b_asset_uid::text,
               (SELECT {_geojson('g.geom')} FROM asset_geometry_version g WHERE g.asset_uid = p.b_asset_uid AND g.version = p.b_geometry_version),
               (SELECT {_geojson('g.geom')} FROM asset_geometry_version g WHERE g.asset_uid = p.a_asset_uid AND g.version = p.a_geometry_version),
               (SELECT {_geojson('c.geom')} FROM m4_candidate c WHERE c.run_no = p.run_no AND c.candidate_id = p.candidate_id),
               (SELECT g.version FROM asset_geometry_version g WHERE g.asset_uid = p.b_asset_uid AND g.superseded_at IS NULL),
               (SELECT g.version FROM asset_geometry_version g WHERE g.asset_uid = p.a_asset_uid AND g.superseded_at IS NULL)
          FROM match_proposal p JOIN match_run mr ON mr.match_run_uid = p.match_run_uid WHERE p.proposal_uid = %s""",   # nosec B608  # constants only
                (proposal_uid,))
    (features, m4_pairs, a_rec, b_rec, a_ver, a_sha, b_ver, b_sha, method, cfg_sha, cfg, mr_uid, mr_at, run_no, a_uid, b_uid,
     b_geom, a_asset_geom, cand_geom, b_now, a_now) = cur.fetchone()
    out["evidence"] = {
        "features": features, "m4_pairs": m4_pairs,
        "method": {"method_id": method, "config_sha256": cfg_sha, "config": cfg, "match_run_uid": mr_uid, "computed_at": mr_at},
        # 2026-12-04 (D-2 approved): the bands are no longer "enabling nothing" — where the automatic mode operates, an
        # unambiguous automatic-band match of a candidate with one building is applied without a reviewer.
        "score_meaning": "an UNCALIBRATED rule-baseline rank (04 §3.3) — not a probability; the bands are provisional. "
                         "A proposal shown here waits for a reviewer's decision (an unambiguous match may be applied "
                         "automatically where the automatic mode operates — Owner decision D-2)"}
    a = {"kind": "candidate" if out["proposal_kind"] == "candidate_asset" else "asset", "source_records": a_rec,
         "geometry_sha256": a_sha, "geometry": cand_geom if cand_geom is not None else a_asset_geom}
    if a["kind"] == "candidate":
        a.update({"processing_run_id": out["processing_run_id"], "candidate_id": out["candidate_id"],
                  "identity": "none — a run-scoped candidate, not a permanent identity",
                  "members": candidate_members(cur, run_no, out["candidate_id"])})
    else:
        a.update({"wsp_id": out["a_wsp_id"], "status": out["a_status"], "geometry_version": a_ver,
                  "current_geometry_version": a_now, "identity": "permanent identity"})
    out["a"] = a
    out["b"] = {"kind": "asset", "wsp_id": out["b_wsp_id"], "status": out["b_status"], "source_records": b_rec,
                "geometry_version": b_ver, "current_geometry_version": b_now, "geometry_sha256": b_sha, "geometry": b_geom,
                "identity": "permanent identity"}
    out["version_binding"] = {
        "evidence_fingerprint": out["evidence_fingerprint"],
        "bound_to": "the candidate's member source records (source, release, file, record) and geometry; the asset's id, "
                    "geometry version and geometry hash",
        "evidence_is_current": (b_now == b_ver) and (a_uid is None or a_now == a_ver)}
    out["allowed_outcomes"] = _with_authority(cur, _OUTCOMES[out["proposal_kind"]], [u for u in (a_uid, b_uid) if u]) \
        if out["state"] == "open" else []
    out["decision_status"] = ("PROPOSAL — not an identity decision" if out["state"] == "open" else
                              f"DECIDED: {out['adjudicated_outcome']}" if out["state"] == "adjudicated" else
                              f"CLOSED ({out['state']})")
    # other candidates overlapping the same asset(s): what a reviewer needs to name the children of a split
    cur.execute("""
        SELECT DISTINCT r.processing_run_id, q.candidate_id, q.band, q.score, q.proposal_uid::text, sb.wsp_id
          FROM match_proposal q JOIN v_match_proposal_state v ON v.proposal_uid = q.proposal_uid
          JOIN asset sb ON sb.asset_uid = q.b_asset_uid JOIN m4_run r ON r.run_no = q.run_no
         WHERE q.b_asset_uid = %s AND q.proposal_kind = 'candidate_asset' AND v.state = 'open' ORDER BY 2 LIMIT 50""", (b_uid,))
    out["related_open_candidates"] = [dict(zip(("processing_run_id", "candidate_id", "band", "score", "proposal_uid", "b_wsp_id"), r))
                                      for r in cur.fetchall()]
    if out["candidate_id"]:
        cur.execute("""
            SELECT DISTINCT sb.wsp_id, q.band, q.score, q.proposal_uid::text
              FROM match_proposal q JOIN v_match_proposal_state v ON v.proposal_uid = q.proposal_uid
              JOIN asset sb ON sb.asset_uid = q.b_asset_uid
             WHERE q.run_no = %s AND q.candidate_id = %s AND v.state = 'open' ORDER BY 1 LIMIT 50""", (run_no, out["candidate_id"]))
        out["related_open_assets"] = [dict(zip(("wsp_id", "band", "score", "proposal_uid"), r)) for r in cur.fetchall()]
    else:
        out["related_open_assets"] = []
    return out


_GATED = {("split", None): "split", ("merge", "physical_merge"): "physical_merge"}
AUTHORITY_NOTE = ("not authorised: who may record this and whether a second person must confirm are open Owner decisions "
                  "(OD-6, OD-16); a request for it is refused")


def gated_operation(outcome: str, merge_kind: Optional[str]) -> Optional[str]:
    return _GATED.get((outcome, merge_kind if outcome == "merge" else None))


def operation_authority(cur, operation: str, asset_uids: list) -> dict:
    """Whether a destructive operation on these identities is authorised (twin 0017: identity_operation_authority)."""
    cur.execute("SELECT s, twin_identity_operation_authorised(%s, s) FROM twin_identity_operation_scope(%s::uuid[]) s",
                (operation, list(asset_uids)))
    scope, ok = cur.fetchone()
    return {"operation": operation, "scope": scope, "authorised": bool(ok)}


def proposal_operation_authority(cur, proposal_uid: str, operation: str) -> Optional[dict]:
    cur.execute("SELECT a_asset_uid::text, b_asset_uid::text FROM match_proposal WHERE proposal_uid = %s", (proposal_uid,))
    row = cur.fetchone()
    if row is None:
        return None
    return operation_authority(cur, operation, [u for u in row if u])


def _with_authority(cur, outcomes: list, asset_uids: list) -> list:
    """The outcomes of a proposal, each saying whether a request for it can be applied at all: a split and a physical
    merge need an authority the Owner has not given (they are listed, not hidden — a reviewer sees why)."""
    out, seen = [], {}
    for o in outcomes:
        op = gated_operation(o["outcome"], o.get("merge_kind"))
        if op is None:
            out.append({**o, "authorised": True})
            continue
        if op not in seen:
            seen[op] = operation_authority(cur, op, asset_uids)["authorised"]
        out.append({**o, "authorised": seen[op], **({} if seen[op] else {"not_authorised_reason": AUTHORITY_NOTE})})
    return out


def proposal_fingerprint(cur, proposal_uid: str) -> Optional[tuple]:
    cur.execute("""SELECT p.evidence_fingerprint, v.state, v.adjudicated_outcome FROM match_proposal p
                     JOIN v_match_proposal_state v ON v.proposal_uid = p.proposal_uid WHERE p.proposal_uid = %s""", (proposal_uid,))
    return cur.fetchone()


def insar_observations(cur, asset_uid: str, *, limit: int) -> dict:
    """The InSAR observations of the building records that currently refer to this asset (M5.2 WS2). Read-time join:
    observation rows are append-only and are never re-pointed — an observation belongs to the producer's subject
    (`subject_ref`) in ONE dataset generation, and reaches the asset only through an OPEN `insar.building_id`
    reference that names the same subject AND the same generation. Values, units, times and provenance are returned
    exactly as stored. A superseded observation is not returned."""
    cur.execute("""
        SELECT o.observation_uid::text, o.subject_ref, g.external_generation_id, o.quantity, o.value, o.value_text, o.unit,
               o.uncertainty, o.uncertainty_kind, o.observed_at, lower(o.observed_range), upper(o.observed_range),
               o.origin_class::text, o.method, o.provenance_uid::text, x.match_method, x.review_state
          FROM asset_xref x
          JOIN observation o ON o.subject_ref = x.external_id
          JOIN provenance p ON p.provenance_uid = o.provenance_uid
          JOIN dataset_generation g ON g.generation_uid = p.generation_uid
         WHERE x.asset_uid = %(u)s AND x.source_id = 'insar.building_id' AND x.valid_to IS NULL
           AND g.source_system = 'insar' AND g.external_generation_id = x.source_version
           AND NOT EXISTS (SELECT 1 FROM observation n WHERE n.supersedes_observation_uid = o.observation_uid)
         ORDER BY g.external_generation_id, o.subject_ref, o.quantity, o.observation_uid LIMIT %(limit)s""",
                {"u": asset_uid, "limit": limit + 1})
    cols = ("observation_uid", "subject_ref", "generation_id", "quantity", "value", "value_text", "unit", "uncertainty",
            "uncertainty_kind", "observed_at", "observed_from", "observed_to", "origin_class", "method", "provenance_uid",
            "reference_match_method", "reference_review_state")
    rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    return {"observations": rows[:limit], "count": min(len(rows), limit), "truncated": len(rows) > limit}
