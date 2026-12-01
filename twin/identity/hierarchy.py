"""M5.2 — the property hierarchy (04 §2): optional parcels, buildings, building parts and dwellings, as relations
between permanent assets, with valid time and system time.

    parcel ──contains──▶ building ──has part──▶ building_part ──has dwelling──▶ dwelling
                              └──────────────has dwelling────────────────────▶ dwelling

What is and is not stated here:

  * A building's identity does not depend on any of this. A building without a parcel, parts or dwellings is
    complete; a relation can be added, closed or corrected without touching the building's wsp_id.
  * A parcel, a part and a dwelling are assets of their own kind with their own wsp_id. Each exists only with a
    registration that names its PROVENANCE (database rule, 0009) — there is no "verified by default", and an
    asset can not claim a better origin than the record it rests on.
  * NOTHING legal is stored: no ownership, no title, no tenure, no tenant or occupant. A parcel here is a
    spatial unit some source describes; `parcel_contains_building` says a source places the building on it —
    not who owns either. An LR / title number, if a partner ever supplies one, is an asset_xref like any other
    external identifier. No parcel source exists in the catalogue today: with real data this stays empty.
  * Dwellings are RESTRICTED (04 §2, 06 §4 class C3): the database refuses a dwelling registration or relation
    that is not `restricted`; `children()` leaves them out unless the caller says the reader is authorised; the
    API audits every such read. The DPIA that 06 §2 requires before dwelling data is processed has not been done
    (owner decision D-6): the capability exists, real dwelling records must not be loaded before it is.
  * Time: `valid_from` / `valid_to` — when the relation held in the world; `recorded_at` / `superseded_at` — when
    the registry knew it. A relation is never edited: `end_relation` closes its valid time (the world changed),
    `supersede_relation` closes its system time (the registry was wrong) — the row stays either way.
  * A part or a dwelling cannot outlive its building (04 §3.4): ending a building (demolition, split, merge)
    ends its parts and dwellings (twin/identity/lifecycle.py).
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
from typing import Optional

import psycopg2

from .admission import IdempotencyConflict, NotFound
from .lifecycle import LifecycleRefused, _run

KINDS = ("parcel", "building_part", "dwelling")
RELATIONS = {"parcel_contains_building": ("parcel", "building"), "building_has_part": ("building", "building_part"),
             "building_has_dwelling": ("building", "dwelling"), "part_has_dwelling": ("building_part", "dwelling")}
RESTRICTED_RELATIONS = ("building_has_dwelling", "part_has_dwelling")
RESTRICTED_KINDS = ("dwelling",)
REAL_RESTRICTED_REFUSAL = ("twin hierarchy: a real dwelling record is not registered — the DPIA (owner decision D-6) and the "
                           "database-level access restriction (OD-12) are not decided; only simulated records are accepted")
# Attributes a unit may carry as provenance-bearing assertions (attribute_assertion). Deliberately structural only.
UNIT_ATTRIBUTES = ("level", "unit_label", "levels", "height_m", "use")
FORBIDDEN_ATTRIBUTES = ("owner", "owner_name", "tenant", "occupant", "tenure", "title", "title_number", "phone", "email",
                        "national_id", "occupants", "household")


class HierarchyRefused(RuntimeError):
    pass


def _asset(cur, wsp_id: str) -> dict:
    # FOR SHARE: an end of life of this asset in another transaction is waited for, not overtaken
    cur.execute("SELECT asset_uid::text, kind, status, origin_class::text FROM asset WHERE wsp_id = %s FOR SHARE", (wsp_id,))
    row = cur.fetchone()
    if row is None:
        raise NotFound(f"no asset {wsp_id}")
    return dict(zip(("asset_uid", "kind", "status", "origin_class"), row))


def _refused(fn):
    try:
        return fn()
    except LifecycleRefused as exc:                 # _run() reports a refusal of the database under this name
        raise HierarchyRefused(str(exc)) from None
    except psycopg2.Error as exc:
        msg = (exc.diag.message_primary if getattr(exc, "diag", None) else None) or str(exc)
        if msg.startswith("twin") or isinstance(exc, psycopg2.errors.IntegrityError):
            raise HierarchyRefused(msg) from None
        raise


def _relation_for(parent_kind: str, child_kind: str) -> str:
    for rel, (p, c) in RELATIONS.items():
        if (p, c) == (parent_kind, child_kind):
            return rel
    raise HierarchyRefused(f"twin hierarchy: a {parent_kind} has no {child_kind} relation")


def register_unit(engine, *, kind: str, provenance_uid: str, basis: str, actor_subject: str, idempotency_key: str,
                  parent_wsp_id: Optional[str] = None, geometry: Optional[str] = None, valid_from: Optional[dt.date] = None,
                  attributes: Optional[dict] = None, allow_real_restricted: bool = False) -> dict:
    """Create a parcel, a building part or a dwelling with its provenance, and — when a parent is named — its
    relation to it, in one transaction. Idempotent on `idempotency_key`. `geometry` (EWKT in EPSG:4326, optional:
    a dwelling usually has none) becomes geometry version 1. `attributes` are stored as assertions with the same
    provenance (UNIT_ATTRIBUTES only; anything about a person is refused). Returns {wsp_id, created, relation_uid}.

    A RESTRICTED kind (a dwelling) is registered only from a record that rests on simulation: a real dwelling record
    is refused unless `allow_real_restricted` is passed — which is an owner decision (D-6: the DPIA; OD-12: the
    restriction enforced in the database), not a default and not something a caller of this function decides.
    Passing it is not enough: since migration 0012 the DATABASE refuses a dwelling that does not rest on simulation
    (trg_asset_real_dwelling_gate), until the migration that implements the owner's OD-12 decision replaces it."""
    if kind not in KINDS:
        raise ValueError(f"kind is one of {', '.join(KINDS)}")
    if not 8 <= len(idempotency_key or "") <= 200:
        raise ValueError("idempotency_key must be 8..200 characters")
    attributes = dict(attributes or {})
    for name in attributes:
        if name in FORBIDDEN_ATTRIBUTES or name not in UNIT_ATTRIBUTES:
            raise HierarchyRefused(f"twin hierarchy: attribute {name!r} is not stored here (structural attributes only: "
                                   f"{', '.join(UNIT_ATTRIBUTES)}; nothing about owners, tenants or occupants)")
    access = "restricted" if kind in RESTRICTED_KINDS else "public"
    sha = hashlib.sha256(json.dumps({"kind": kind, "provenance_uid": provenance_uid, "parent": parent_wsp_id, "geometry": geometry,
                                     "valid_from": valid_from.isoformat() if valid_from else None, "attributes": attributes},
                                    sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    def fn(cur):
        cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", ("twin.hierarchy.registration:" + idempotency_key,))
        cur.execute("""SELECT s.wsp_id, r.request_sha256 FROM asset_registration r JOIN asset s ON s.asset_uid = r.asset_uid
                        WHERE r.idempotency_key = %s""", (idempotency_key,))
        row = cur.fetchone()
        if row is not None:
            if row[1] != sha:
                raise IdempotencyConflict(f"idempotency key {idempotency_key!r} already names another registration")
            return {"wsp_id": row[0], "created": False, "relation_uid": None}
        cur.execute("SELECT origin_class::text, rests_on_simulation FROM provenance WHERE provenance_uid = %s", (provenance_uid,))
        prov = cur.fetchone()
        if prov is None:
            raise HierarchyRefused("twin hierarchy: PROVENANCE MISSING — a unit is registered with the record it rests on")
        origin = "simulated" if prov[1] else prov[0]
        if origin not in ("simulated", "satellite_derived", "field_observation", "external_reference"):
            raise HierarchyRefused(f"twin hierarchy: an asset cannot have origin {origin!r}")
        if kind in RESTRICTED_KINDS and origin != "simulated" and not allow_real_restricted:
            # 06 §2 / owner decision D-6: no real dwelling record before the DPIA; and (M5.2 WS1 residual hardening,
            # OD-12) the read credential of the API can read a dwelling row straight from the database — the
            # restriction is enforced by the API, not yet by the database. Until both are decided, only records
            # that rest on simulation are registered. Nothing in this repository passes allow_real_restricted.
            raise HierarchyRefused(REAL_RESTRICTED_REFUSAL)
        parent = _asset(cur, parent_wsp_id) if parent_wsp_id else None
        relation = _relation_for(parent["kind"], kind) if parent and kind != "parcel" else None
        if parent and kind == "parcel":
            raise HierarchyRefused("twin hierarchy: a parcel has no parent here; link a building to it with link()")
        if kind != "parcel" and parent is None:
            raise HierarchyRefused(f"twin hierarchy: a {kind} belongs to a building (name its parent)")
        cur.execute("INSERT INTO asset (wsp_id, kind, origin_class, valid_from) VALUES (twin_mint_wsp_id(%s), %s, %s::data_origin, %s) "
                    "RETURNING asset_uid::text, wsp_id", (kind, kind, origin, valid_from))
        uid, wsp_id = cur.fetchone()
        cur.execute("""INSERT INTO asset_registration (asset_uid, kind, provenance_uid, basis, access_class, idempotency_key,
                                                       request_sha256, actor_subject)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""", (uid, kind, provenance_uid, basis, access, idempotency_key, sha,
                                                                    actor_subject))
        if geometry is not None:
            cur.execute("""INSERT INTO asset_geometry_version (asset_uid, version, geom, provenance_uid)
                           VALUES (%s, 1, ST_GeomFromEWKT(%s), %s)""", (uid, geometry, provenance_uid))
        for name, value in sorted(attributes.items()):
            cur.execute("""INSERT INTO attribute_assertion (asset_uid, attribute, value, unit, provenance_uid, origin_class)
                           VALUES (%s, %s, %s, %s, %s, %s::data_origin)""",
                        (uid, name, json.dumps(value), "m" if name == "height_m" else "1", provenance_uid, prov[0]))
        rel_uid = None
        if relation is not None:
            rel_uid = _link(cur, parent["asset_uid"], uid, relation, provenance_uid, basis, actor_subject, valid_from)
        return {"wsp_id": wsp_id, "created": True, "relation_uid": rel_uid}
    return _refused(lambda: _run(engine, fn))


def _link(cur, parent_uid: str, child_uid: str, relation: str, provenance_uid: str, basis: str, actor_subject: str,
          valid_from: Optional[dt.date]) -> str:
    access = "restricted" if relation in RESTRICTED_RELATIONS else "public"
    cur.execute("""INSERT INTO asset_hierarchy (parent_uid, child_uid, relation, access_class, provenance_uid, basis, actor_subject,
                                                valid_from)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING relation_uid::text""",
                (parent_uid, child_uid, relation, access, provenance_uid, basis, actor_subject, valid_from))
    return cur.fetchone()[0]


def link(engine, *, parent_wsp_id: str, child_wsp_id: str, provenance_uid: str, basis: str, actor_subject: str,
         valid_from: Optional[dt.date] = None) -> str:
    """Relate two existing assets (a parcel and a building, a building and a part, …). The relation type follows
    from the two kinds; the database refuses kinds that do not belong together, a second current parent of the
    same kind, and assets that are not active. Returns the relation id."""
    def fn(cur):
        p, c = _asset(cur, parent_wsp_id), _asset(cur, child_wsp_id)
        return _link(cur, p["asset_uid"], c["asset_uid"], _relation_for(p["kind"], c["kind"]), provenance_uid, basis,
                     actor_subject, valid_from)
    return _refused(lambda: _run(engine, fn))


def end_relation(engine, relation_uid: str, *, valid_to: dt.date) -> None:
    """The relation stopped holding in the world on `valid_to` (the parcel was subdivided, the unit was removed)."""
    def fn(cur):
        cur.execute("UPDATE asset_hierarchy SET valid_to = %s WHERE relation_uid = %s AND valid_to IS NULL", (valid_to, relation_uid))
        if cur.rowcount != 1:
            raise HierarchyRefused("twin hierarchy: no such current relation")
    return _refused(lambda: _run(engine, fn))


def supersede_relation(engine, relation_uid: str) -> None:
    """The registry was wrong about this relation: it is closed in SYSTEM time (it never held as recorded). The row
    stays; record the corrected relation with link()."""
    def fn(cur):
        cur.execute("UPDATE asset_hierarchy SET superseded_at = clock_timestamp() WHERE relation_uid = %s AND superseded_at IS NULL",
                    (relation_uid,))
        if cur.rowcount != 1:
            raise HierarchyRefused("twin hierarchy: no such relation, or it is already superseded")
    return _refused(lambda: _run(engine, fn))


_REL_COLS = ("relation_uid", "relation", "access_class", "parent_wsp_id", "parent_kind", "child_wsp_id", "child_kind",
             "child_status", "valid_from", "valid_to", "recorded_at", "superseded_at", "basis", "provenance_uid",
             "provenance_review_state", "rests_on_simulation")
_REL_SQL = """
    SELECT h.relation_uid::text, h.relation, h.access_class, p.wsp_id, p.kind, c.wsp_id, c.kind, c.status, h.valid_from, h.valid_to,
           h.recorded_at, h.superseded_at, h.basis, h.provenance_uid::text, pr.review_state, pr.rests_on_simulation
      FROM asset_hierarchy h JOIN asset p ON p.asset_uid = h.parent_uid JOIN asset c ON c.asset_uid = h.child_uid
      JOIN provenance pr ON pr.provenance_uid = h.provenance_uid
     WHERE {anchor} = %(w)s
       AND (%(restricted)s OR h.access_class = 'public')
       -- valid time: the relations that held on a date; system time: what the registry believed at an instant
       AND (%(valid_at)s::date IS NULL OR ((h.valid_from IS NULL OR h.valid_from <= %(valid_at)s::date)
                                           AND (h.valid_to IS NULL OR h.valid_to > %(valid_at)s::date)))
       AND h.recorded_at <= coalesce(%(known_at)s::timestamptz, 'infinity')
       AND (h.superseded_at IS NULL OR h.superseded_at > coalesce(%(known_at)s::timestamptz, now()))
     ORDER BY h.relation, c.wsp_id, h.recorded_at LIMIT 500"""


def _relations(conn, anchor: str, wsp_id: str, include_restricted: bool, valid_at, known_at) -> list[dict]:
    cur = conn.connection.cursor()
    cur.execute(_REL_SQL.format(anchor=anchor), {"w": wsp_id, "restricted": bool(include_restricted), "valid_at": valid_at,
                                                 "known_at": known_at})
    return [dict(zip(_REL_COLS, r)) for r in cur.fetchall()]


def children(conn, wsp_id: str, *, include_restricted: bool = False, valid_at: Optional[dt.date] = None,
             known_at: Optional[dt.datetime] = None) -> list[dict]:
    """The assets directly below `wsp_id`. Restricted relations (dwellings) are returned only with
    include_restricted=True — the caller is responsible for having authorised and audited that. `valid_at` asks
    what held on a date (default: every relation not superseded, with its interval); `known_at` asks what the
    registry believed at an instant."""
    return _relations(conn, "p.wsp_id", wsp_id, include_restricted, valid_at, known_at)


def parents(conn, wsp_id: str, *, include_restricted: bool = False, valid_at: Optional[dt.date] = None,
            known_at: Optional[dt.datetime] = None) -> list[dict]:
    """The assets directly above `wsp_id` (a building's parcel, a part's building, …)."""
    return _relations(conn, "c.wsp_id", wsp_id, include_restricted, valid_at, known_at)


def restricted_children_exist(conn, wsp_id: str) -> bool:
    """Whether restricted relations exist below an asset — the only thing an unauthorised reader is told."""
    cur = conn.connection.cursor()
    cur.execute("""SELECT EXISTS (SELECT 1 FROM asset_hierarchy h JOIN asset p ON p.asset_uid = h.parent_uid
                                   WHERE p.wsp_id = %s AND h.access_class = 'restricted' AND h.superseded_at IS NULL)""", (wsp_id,))
    return bool(cur.fetchone()[0])
