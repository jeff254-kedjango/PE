"""Permanent building identity for shops (M5.2 Workstream 2) — export references, apply the twin's result.

The twin issues the permanent building identity (``wsp_id``, ``wsp:building:<ULID>``). Commerce never
writes to the twin and holds no credential of its database. The boundary is two files:

  1. ``export_bundle``  — a ``pe-identity-reference-bundle/1``: one ``link`` reference per shop, its
     native ``shops.id`` and its stored point (lon = ``lng``, lat = ``lat``).
  2. the twin's worker registers the references (``python -m PE.twin.identity link-references``) and
     writes a ``pe-identity-reference-result/1``.
  3. ``apply_result``   — stores each shop's ``wsp_id`` and outcome next to the shop, in ONE transaction.

What this module never does: derive a ``wsp_id``, pick a "nearest" building, or treat a shop id as an
identity. A shop id is a REFERENCE to a building; ``shops.id`` stays the shop's identifier and several
shops may share one ``wsp_id``. A reference the twin did not link stays explicitly not linked:

    twin outcome                                   → stored wsp_id            local status
    linked · already_linked · refreshed · relinked → the result's wsp_id      linked
    unlinked · not_linked                          → NULL                     unlinked
    conflict                                       → the twin's open_reference (or NULL)   conflict
    unresolved · ambiguous · invalid               → NULL                     the same word
    any of the above with a NON-canonical wsp_id   → NULL                     invalid

A result is refused as a whole (nothing written) when its format is wrong, its ``result_sha256`` does
not verify, it is another application's (``source_id``), it is a dry run, or an entry is malformed or
inconsistent (below). Shop ids in a result that commerce does not have are skipped and counted — never
created. Applying the same result again changes nothing. The formats and outcome names are those of
``twin/identity/references.py`` (authoritative).

Which shop state a result answers for (WP-C7 hardening) — a valid hash is not a current result
------------------------------------------------------------------------------------------------
``result_sha256`` proves the document was not edited after the twin wrote it. It does NOT prove the
answer is still about the shop as it is: between export and apply the owner may have moved, placed or
removed the shop's point — and then the answer is for a place the shop no longer is. So:

  * every exported reference carries ``source_state`` = ``mapped:<n>`` or ``unmapped:<n>``, where ``n``
    is ``shops.location_revision`` — counted by the DATABASE on every change of the point, for every
    writer (models/seller.py). The twin echoes it, with the ``action``, in the result entry;
  * the DOCUMENT is checked before anything is written (``check_result``): every entry names its
    ``action`` and ``source_state``; the pair (action, status) is one the twin writes — ``unlink`` is
    answered ``unlinked`` / ``not_linked`` / ``invalid`` and nothing else, and a ``link`` is never
    answered with an unlink outcome; ``unlink`` goes with an ``unmapped`` state and ``link`` with a
    ``mapped`` one; the entry count is the declared one. Anything else refuses the whole document;
  * each ENTRY is applied only if its ``source_state`` is the shop's state NOW, read under a row lock
    (``SELECT … FOR UPDATE`` on PostgreSQL — a concurrent change of the point by the owner either
    committed before, and the entry is stale, or waits and then ends the association itself:
    services/businesses.py locks the same row). A stale entry is refused for that one shop: nothing
    about the shop changes, no review is opened, no event is written; it is counted and listed
    (``skipped_stale``). The other entries apply. An unlink outcome therefore only ever reaches a shop
    that is unmapped now, in exactly the revision that was exported — the owner's own doing.

Why a stale entry does not refuse the whole document: a round covers every shop (up to 200 000) and
takes minutes to hours; some owner will have moved some shop in between. Refusing everything would
make rounds unappliable exactly when the platform is busy, and the entries that ARE current are each
verified on their own. It is the rule an unknown shop id already follows. What is all-or-nothing is
the transaction: any error rolls back every entry.

What this binding does not do: authenticate the twin. The result is not signed; whoever can write the
result file and run ``apply`` can write any internally consistent document for the current revisions.
That boundary is the operator's file and credential handling, as before.

M7 (WP-C7, F-06 / D-R7) — a building event never moves a shop or touches a business
------------------------------------------------------------------------------------------------
The twin owns buildings and their lifecycle; commerce owns businesses and shops. A registry event
(two identities found to be one building, a physical merge, a split, a retirement) can make a result
say something NEW about a shop whose building was already ESTABLISHED here. ``apply_result`` then:

    result for a shop with established building A        → what is stored            reported
    a link to ANOTHER building B (any linked outcome)    → nothing changes the        review ``building_changed``
                                                           building: wsp_id stays A,  (A → B)
                                                           status ``review``
    conflict (the twin holds A, the point now names B)   → A, status conflict         review ``building_changed``
                                                           (as before M7)             (A → B)
    unresolved · ambiguous · invalid (no building now)   → NULL, the same word        review ``building_ended``
                                                           (as before M7)             (A → none)
    a link that would repeat the location key of another → nothing changes            review ``duplicate_location``
    shop of the SAME business (building, floor, unit)

So the one thing that would MOVE a shop — pointing it at another building — is never applied by a
result: it waits, as a ``shop_building_reviews`` row, for a named person (``accept_review``). Every
such entry is reported in the apply summary (``review_required``, ``building_changes``) and as an
append-only ``business_identity_events`` row. No path here reads or writes ``shops.business_id`` or a
``businesses`` row: a building merge is never a business merge, a transfer or a de-duplication.
A shop with no point (``location_status`` 'unmapped') is exported as ``unlink``: it is in no building.

Attribution of an accepted review: ``accept_review`` records the free-text label the operator typed
(``--actor``) AND, separately, what the system itself can vouch for — the database login the tool is
connected as and the operating-system account running it. The label is never evidence of identity.
Since 2026-12-05 (OD-30, Owner direction) a review is accepted ONLY by a reviewer the Project Owner designated,
identified by the subject Weespas verified (services/reviewer_authority.py); the label, the database login and
the OS account remain supporting audit evidence.

Privacy: a bundle holds shop ids and points — it is written owner-only (mode 0600). Nothing here logs
a coordinate.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from PE.commerce.core.database import utcnow
from PE.commerce.models.business import REVIEW_ACCEPTED, REVIEW_OPEN, ShopBuildingReview
from PE.commerce.models.seller import LOCATION_MAPPED, LOCATION_UNMAPPED, Shop
from PE.commerce.services import businesses, reviewer_authority
from PE.commerce.services.reviewer_authority import ReviewerRefused, VerifiedReviewer  # noqa: F401  (re-exported)

BUNDLE_FORMAT = "pe-identity-reference-bundle/1"
RESULT_FORMAT = "pe-identity-reference-result/1"
SOURCE_ID = "commerce.shop"
PRODUCER = "commerce"
SOURCE_VERSION = "UNKNOWN"          # commerce has no dataset generations
EXPORT_ACTOR = "commerce building_references export"
APPLY_ACTOR = "commerce building_references apply"
MAX_REFERENCES = 200_000            # the twin refuses a larger bundle

# One spelling per identifier (twin/identity/keys.py): kind, then a 26-character Crockford ULID
# whose first character is 0-7.
_CANONICAL_WSP_ID = re.compile(r"wsp:[a-z_]+:[0-7][0-9A-HJKMNP-TV-Z]{25}")
# What the twin accepts as a native identifier (twin/identity/references.py EXTERNAL_ID).
_EXTERNAL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}")

# Local statuses (Shop.building_identity_status). UNCHECKED is the API's word for NULL, never stored.
LINKED, UNLINKED, CONFLICT = "linked", "unlinked", "conflict"
UNRESOLVED, AMBIGUOUS, INVALID = "unresolved", "ambiguous", "invalid"
UNCHECKED = "unchecked"
# M7: a change to an ESTABLISHED building was reported, not applied; wsp_id is the building held.
REVIEW = "review"
LOCAL_STATUSES = (LINKED, UNLINKED, CONFLICT, UNRESOLVED, AMBIGUOUS, INVALID, REVIEW)
# Review kinds (ShopBuildingReview.kind).
BUILDING_CHANGED, BUILDING_ENDED, DUPLICATE_LOCATION = "building_changed", "building_ended", "duplicate_location"

_LINKED_OUTCOMES = frozenset({"linked", "already_linked", "refreshed", "relinked"})
_UNLINKED_OUTCOMES = frozenset({"unlinked", "not_linked"})
_NOT_LINKED_OUTCOMES = frozenset({UNRESOLVED, AMBIGUOUS, INVALID})
_OUTCOMES = _LINKED_OUTCOMES | _UNLINKED_OUTCOMES | _NOT_LINKED_OUTCOMES | {CONFLICT}
# What the twin answers to which request (twin/identity/references.py link_tx / unlink_tx / _guarded).
# ``invalid`` can answer either (the registry refused the reference). An unlink outcome answers an
# unlink only, and an unlink is never answered with a link, a conflict or a point outcome.
ACTION_LINK, ACTION_UNLINK = "link", "unlink"
_OUTCOMES_OF_ACTION = {
    ACTION_LINK: _LINKED_OUTCOMES | {CONFLICT, UNRESOLVED, AMBIGUOUS, INVALID},
    ACTION_UNLINK: _UNLINKED_OUTCOMES | {INVALID},
}
# ``source_state``: the shop's location state a reference was exported for — "<location_status>:<location_revision>".
_SOURCE_STATE = re.compile(r"(mapped|unmapped):(0|[1-9][0-9]{0,17})")
_STATE_OF_ACTION = {ACTION_LINK: LOCATION_MAPPED, ACTION_UNLINK: LOCATION_UNMAPPED}
ACTOR_LABEL_MAX = 200               # the operator's free-text label on an accepted review

_IN_CHUNK = 500                     # shop ids per IN (...) when applying a result
_SKIPPED_SAMPLE = 20                # unknown shop ids listed in the summary (the count is exact)
_CHANGES_SAMPLE = 50                # building changes listed in the summary (the count is exact)
_STALE_SAMPLE = 50                  # stale shop ids listed in the summary (the count is exact)


# The outcome of ``apply_result`` (its summary's ``status``) and the CLI's exit status for it.
STATUS_COMPLETE, STATUS_PARTIAL = "complete", "partial"


class Refused(RuntimeError):
    """The document as a whole is not accepted — nothing was written."""


def is_canonical_wsp_id(value) -> bool:
    return isinstance(value, str) and _CANONICAL_WSP_ID.fullmatch(value) is not None


def body_sha256(doc: dict, key: str) -> str:
    """SHA-256 of the document without ``key``, in the twin's canonical JSON."""
    body = {k: v for k, v in doc.items() if k != key}
    return hashlib.sha256(
        json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()


def write_private(path: Path, doc: dict) -> None:
    """Write ``doc`` as an owner-only (0600) JSON file: a bundle says where every shop is."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=1, sort_keys=True, ensure_ascii=False)
        f.write("\n")
    os.chmod(path, 0o600)           # an existing file keeps its old mode through O_CREAT


# ----------------------------- export -----------------------------

def _exportable(shop_id, lat, lng) -> bool:
    """A reference the twin can read at all: a native id in its grammar and a finite point. (Whether
    the point lies in a building is the twin's decision, not ours.)"""
    if not isinstance(shop_id, str) or shop_id.startswith("srk1:") or not _EXTERNAL_ID.fullmatch(shop_id):
        return False
    return all(isinstance(v, (int, float)) and math.isfinite(v) for v in (lat, lng))


def source_state(location_status: str | None, location_revision: int | None) -> str:
    """The token that names one location state of a shop: ``mapped:<n>`` / ``unmapped:<n>``."""
    kind = LOCATION_MAPPED if location_status == LOCATION_MAPPED else LOCATION_UNMAPPED
    return f"{kind}:{int(location_revision or 0)}"


def export_bundle(db: Session, *, actor: str = EXPORT_ACTOR) -> tuple[dict, dict]:
    """(bundle, stats) — one ``link`` reference per shop, ordered by shop id, each with the shop's
    stored point and the ``source_state`` (location status + revision) the reference is exported for —
    the twin echoes it and ``apply_result`` applies the answer to that state only. Read-only.

    Every shop WITH a point is exported as ``link`` (commerce has no closed / deleted shop state).
    A shop with NO point (M7: ``location_status`` 'unmapped') is exported as ``unlink`` — it is in no
    building, so a reference the twin may still hold from an earlier point is closed; for a shop that
    never had one the twin answers ``not_linked`` and changes nothing. A shop whose id the twin's
    grammar cannot carry, or whose point is not finite, is left out and counted in
    ``stats["skipped_unexportable"]`` (it stays unchecked) — never exported under another id."""
    references, skipped = [], 0
    rows = (db.query(Shop.id, Shop.lat, Shop.lng, Shop.location_status, Shop.location_revision)
            .order_by(Shop.id).yield_per(1000))
    for shop_id, lat, lng, location_status, revision in rows:
        state = source_state(location_status, revision)
        if location_status != LOCATION_MAPPED and _exportable(shop_id, 0.0, 0.0):
            references.append({"external_id": shop_id, "action": ACTION_UNLINK, "source_state": state})
            continue
        if not _exportable(shop_id, lat, lng):
            skipped += 1
            continue
        references.append({"external_id": shop_id, "action": ACTION_LINK, "lon": float(lng), "lat": float(lat),
                           "source_state": state})
    if len(references) > MAX_REFERENCES:
        raise Refused(f"{len(references)} shops exceed the twin's limit of {MAX_REFERENCES} references per bundle")
    doc = {
        "format": BUNDLE_FORMAT,
        "source_id": SOURCE_ID,
        "producer": PRODUCER,
        "source_version": SOURCE_VERSION,
        "actor": actor,
        "references": references,
    }
    doc["bundle_sha256"] = body_sha256(doc, "bundle_sha256")
    return doc, {"references": len(references), "skipped_unexportable": skipped}


# ----------------------------- apply -----------------------------

def load_result(path: Path) -> dict:
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise Refused(f"result unreadable: {exc}") from exc
    return check_result(doc)


def check_result(doc) -> dict:
    """The result document, or Refused. Checks the whole document BEFORE anything is written."""
    if not isinstance(doc, dict) or doc.get("format") != RESULT_FORMAT:
        raise Refused(f"not a {RESULT_FORMAT} document")
    declared = doc.get("result_sha256")
    if not isinstance(declared, str) or declared != body_sha256(doc, "result_sha256"):
        raise Refused("result content does not match its declared SHA-256 (edited after the twin wrote it?)")
    if doc.get("source_id") != SOURCE_ID:
        raise Refused(f"source {doc.get('source_id')!r}: commerce applies results for {SOURCE_ID!r} only")
    if doc.get("dry_run") is not False:
        raise Refused("a dry-run result registered nothing in the twin and is not applied")
    results = doc.get("results")
    if not isinstance(results, list):
        raise Refused("results is not a list")
    declared_count = doc.get("references")
    if isinstance(declared_count, bool) or not isinstance(declared_count, int) or declared_count != len(results):
        raise Refused("the result does not hold the number of entries it declares (references)")
    seen = set()
    for r in results:
        if not isinstance(r, dict) or not isinstance(r.get("external_id"), str):
            raise Refused("every result entry has an external_id")
        shown = r["external_id"][:60]
        status, action, state = r.get("status"), r.get("action"), r.get("source_state")
        if not isinstance(status, str) or status not in _OUTCOMES:
            raise Refused(f"unknown outcome {str(status)[:40]!r} in the result")
        if r["external_id"] in seen:
            raise Refused(f"external_id {shown!r} appears twice in the result")
        seen.add(r["external_id"])
        # The entry must say what was ASKED (action) and for which state of the shop (source_state),
        # and the answer must be one the twin gives to that request. A hash over an inconsistent
        # document is still a valid hash: these are refused here, before anything is written.
        if not isinstance(action, str) or action not in _OUTCOMES_OF_ACTION:
            raise Refused(f"entry {shown!r} names no action (link | unlink): what the outcome answers is unknown")
        if status not in _OUTCOMES_OF_ACTION[action]:
            raise Refused(f"entry {shown!r}: outcome {status!r} is not an answer to the action {action!r}")
        match = _SOURCE_STATE.fullmatch(state) if isinstance(state, str) else None
        if match is None:
            raise Refused(f"entry {shown!r} does not name the shop state it answers for (source_state): "
                          "export a new bundle and have the twin process it with a release that echoes it")
        if match.group(1) != _STATE_OF_ACTION[action]:
            raise Refused(f"entry {shown!r}: action {action!r} does not go with the state {state[:40]!r}")
    return doc


def _decide(entry: dict) -> tuple[str | None, str, bool]:
    """(wsp_id to store, local status, was a non-canonical wsp_id refused) for one result entry."""
    outcome = entry["status"]
    if outcome in _LINKED_OUTCOMES:
        wsp_id = entry.get("wsp_id")
        return (wsp_id, LINKED, False) if is_canonical_wsp_id(wsp_id) else (None, INVALID, True)
    if outcome in _UNLINKED_OUTCOMES:
        return None, UNLINKED, False
    if outcome == CONFLICT:
        held = entry.get("open_reference")       # what the twin still holds open; absent on a race
        if held is None:
            return None, CONFLICT, False
        return (held, CONFLICT, False) if is_canonical_wsp_id(held) else (None, INVALID, True)
    return None, outcome, False                  # unresolved | ambiguous | invalid: no building


def _established(shop: Shop, review: ShopBuildingReview | None) -> str | None:
    """The building already established for the shop here — the one a result must not silently
    replace: its ``wsp_id`` while linked or held under review; otherwise the building an OPEN review
    still names as the previous one (a reported change stays pending until a person accepts it,
    whatever later results say)."""
    if shop.building_identity_status in (LINKED, REVIEW):
        return shop.wsp_id
    return review.previous_wsp_id if review is not None else None


def _open_reviews(db: Session, shop_ids: list[str]) -> dict[str, ShopBuildingReview]:
    """shop id → its open review (one query per chunk; the newest if there were ever two)."""
    rows = (db.query(ShopBuildingReview)
            .filter(ShopBuildingReview.shop_id.in_(shop_ids), ShopBuildingReview.state == REVIEW_OPEN)
            .order_by(ShopBuildingReview.created_at, ShopBuildingReview.id).all())
    return {r.shop_id: r for r in rows}


def _report(db: Session, shop: Shop, current: ShopBuildingReview | None, *, kind: str, previous: str | None,
            proposed: str | None, outcome: str, result_sha256: str, actor: str, reported: list[dict],
            recorded_by: dict | None = None) -> bool:
    """File the building change for review (once: an open review saying the same is kept, one saying
    something else is superseded by this). Returns whether a NEW review was opened."""
    item = {"shop_id": shop.id, "business_id": shop.business_id, "kind": kind,
            "previous_wsp_id": previous, "proposed_wsp_id": proposed, "twin_outcome": outcome}
    reported.append(item)
    if current is not None and (current.kind, current.previous_wsp_id, current.proposed_wsp_id,
                                current.twin_outcome) == (kind, previous, proposed, outcome):
        return False
    businesses.supersede_open_reviews(db, shop.id, by=f"twin result {result_sha256[:16]}")
    db.add(ShopBuildingReview(shop_id=shop.id, business_id=shop.business_id, kind=kind, previous_wsp_id=previous,
                              proposed_wsp_id=proposed, twin_outcome=outcome, result_sha256=result_sha256,
                              shop_source_state=source_state(shop.location_status, shop.location_revision)))
    businesses.record_event(db, business_id=shop.business_id, shop_id=shop.id, actor=actor, actor_kind="operator",
                            event="shop_building_review_opened",
                            detail={k: v for k, v in item.items() if k not in ("shop_id", "business_id")}
                            | {"result_sha256": result_sha256}
                            | ({"recorded_by": recorded_by} if recorded_by else {}))
    db.flush()
    return True


def _lock_shops(db: Session, shop_ids: list[str]) -> dict[str, Shop]:
    """shop id → the shop as it is NOW, its row locked until the transaction ends (PostgreSQL:
    ``FOR UPDATE``, in id order so two writers cannot deadlock on a pair; a writer holding the row —
    the owner changing the point — is waited for and its committed state is what comes back).
    ``populate_existing``: never a copy this session loaded earlier. SQLite has no row locks; its one
    writer at a time gives the same order of events."""
    rows = (db.query(Shop).filter(Shop.id.in_(shop_ids)).order_by(Shop.id)
            .populate_existing().with_for_update().all())
    return {s.id: s for s in rows}


def apply_result(db: Session, doc: dict, *, actor: str = APPLY_ACTOR) -> dict:
    """Store the outcome of every CURRENT entry of a twin result next to its shop — one transaction,
    committed here; any error rolls everything back. Returns the summary the CLI prints (counts only,
    plus bounded samples of unknown shop ids, stale shop ids and the building changes reported for
    review — shop, business and building ids are public, points are not included).

    The document is checked first (``check_result``: nothing is written for an inconsistent one). Then,
    per entry, under a lock on the shop's row: an entry whose ``source_state`` is not the shop's
    location state now is STALE — the answer is for where the shop used to be — and is refused for that
    shop: nothing about it changes (module docstring). An unlink outcome is therefore stored only on a
    shop that is unmapped now, in the exported revision; it can never clear a mapped shop.

    M7: an entry that would point a shop with an ESTABLISHED building at another building is NOT
    applied — it is reported for review (module docstring). ``business_id`` is never written here."""
    check_result(doc)
    entries = doc["results"]
    sha = doc["result_sha256"]
    counts = {s: 0 for s in LOCAL_STATUSES}
    changed = unchanged = non_canonical = opened = 0
    unknown: list[str] = []
    stale: list[str] = []
    reported: list[dict] = []
    now = utcnow()
    recorded_by = system_principal(db)

    def store(shop: Shop, wsp_id: str | None, status: str) -> None:
        nonlocal changed, unchanged
        counts[status] += 1
        if shop.wsp_id == wsp_id and shop.building_identity_status == status:
            unchanged += 1                       # a re-apply: nothing is written, not even the time
            return
        shop.wsp_id = wsp_id
        shop.building_identity_status = status
        shop.building_identity_checked_at = now
        changed += 1

    try:
        for start in range(0, len(entries), _IN_CHUNK):
            chunk = entries[start:start + _IN_CHUNK]
            shops = _lock_shops(db, [e["external_id"] for e in chunk])
            reviews = _open_reviews(db, list(shops))
            for entry in chunk:
                shop = shops.get(entry["external_id"])
                if shop is None:                 # not ours (or since removed): never created
                    unknown.append(entry["external_id"])
                    continue
                # Is this answer about the shop as it is now? The state it was exported for must be
                # the locked row's state — and, independently of the token, an unlink is only ever
                # taken for a shop that has no point now and a link for one that has.
                if entry["source_state"] != source_state(shop.location_status, shop.location_revision) \
                        or shop.location_status != _STATE_OF_ACTION[entry["action"]]:
                    stale.append(shop.id)        # refused for this shop: nothing is read further or written
                    continue
                wsp_id, status, refused = _decide(entry)
                non_canonical += refused
                review = reviews.get(shop.id)
                established = _established(shop, review)
                report = dict(outcome=entry["status"], result_sha256=sha, actor=actor, reported=reported,
                              recorded_by=recorded_by)

                if status == UNLINKED:           # the shop's own doing (it has no point): nothing to review
                    store(shop, wsp_id, status)
                elif status == LINKED and established is not None and wsp_id != established:
                    # The one thing that would MOVE the shop. Not applied: A is held, B is proposed.
                    opened += _report(db, shop, review, kind=BUILDING_CHANGED, previous=established,
                                      proposed=wsp_id, **report)
                    store(shop, established, REVIEW)
                elif status == LINKED and businesses.duplicate_location(
                        db, shop, wsp_id=wsp_id, floor=shop.floor, unit=shop.unit):
                    # Linking it would make two shops of ONE business claim one (building, floor, unit).
                    opened += _report(db, shop, review, kind=DUPLICATE_LOCATION, previous=established,
                                      proposed=wsp_id, **report)
                    store(shop, established, REVIEW)
                elif status == LINKED:
                    if review is not None:       # the twin confirms the established building: nothing pending
                        businesses.supersede_open_reviews(db, shop.id, by=f"twin result {sha[:16]}")
                    store(shop, wsp_id, status)
                    db.flush()                   # visible to the duplicate check of a later entry
                elif shop.building_identity_status == REVIEW:
                    # Held under review and the twin still does not confirm the held building: the
                    # shop stays exactly as it is until the review is accepted or superseded.
                    store(shop, shop.wsp_id, REVIEW)
                else:
                    if established is not None:
                        # The registry no longer establishes the shop's building (retired, split,
                        # merged away) or disputes it. The shop is moved NOWHERE — it becomes
                        # explicitly not linked, as before M7 — and the change is reported.
                        requested = entry.get("requested") if status == CONFLICT else None
                        proposed = requested if is_canonical_wsp_id(requested) and requested != established else None
                        opened += _report(db, shop, review, kind=BUILDING_CHANGED if proposed else BUILDING_ENDED,
                                          previous=established, proposed=proposed, **report)
                    store(shop, wsp_id, status)
        db.commit()
    except Exception:
        db.rollback()
        raise
    applied_entries = len(entries) - len(unknown) - len(stale)
    return {
        # The OUTCOME of the release for the operator and the release gate (Owner requirement, 2026-12-05):
        # ``complete`` — every entry for a shop commerce has was stored (or found already stored);
        # ``partial``  — at least one requested change was NOT applied because it is stale (the shop's point
        #                changed after the export). Never an unqualified success: the CLI exits
        #                EXIT_PARTIAL (3), and a new round (export → twin → apply) must follow.
        # Stale entries are never forced through and never counted as applied (``applied_entries``).
        "status": STATUS_PARTIAL if stale else STATUS_COMPLETE,
        # True = the transaction committed (whatever ``status`` says) — kept for existing readers.
        "applied": True,
        "applied_entries": applied_entries,
        "not_applied_stale": len(stale),
        "result_sha256": sha,
        "source_id": SOURCE_ID,
        "entries": len(entries),
        "counts": {k: v for k, v in counts.items() if v},
        "changed": changed,
        "unchanged": unchanged,
        "rejected_non_canonical_wsp_id": non_canonical,
        "skipped_unknown_shops": len(unknown),
        "skipped_unknown_shop_ids": unknown[:_SKIPPED_SAMPLE],
        # Entries that answer for a location state the shop is no longer in (its point changed after
        # the bundle was exported): refused for that shop, nothing written. Exact count, bounded list.
        # Not zero ⇒ run another round (export → twin → apply) for the shops' current state.
        "skipped_stale": len(stale),
        "skipped_stale_shop_ids": stale[:_STALE_SAMPLE],
        # M7: building changes that were REPORTED for review instead of moving a shop (exact count,
        # bounded list). No entry changed a business_id — this function never writes one.
        "review_required": len(reported),
        "reviews_opened": opened,
        "building_changes": reported[:_CHANGES_SAMPLE],
    }


# ----------------------------- reviews (M7) -----------------------------

def _review_out(r: ShopBuildingReview) -> dict:
    return {"review_id": r.id, "shop_id": r.shop_id, "business_id": r.business_id, "kind": r.kind,
            "previous_wsp_id": r.previous_wsp_id, "proposed_wsp_id": r.proposed_wsp_id,
            "twin_outcome": r.twin_outcome, "result_sha256": r.result_sha256, "state": r.state,
            "created_at": r.created_at.isoformat() if r.created_at else None,
            "resolved_at": r.resolved_at.isoformat() if r.resolved_at else None, "resolved_by": r.resolved_by}


def open_reviews(db: Session, *, limit: int = 500) -> list[dict]:
    """The building changes awaiting review, oldest first (read-only)."""
    rows = (db.query(ShopBuildingReview).filter(ShopBuildingReview.state == REVIEW_OPEN)
            .order_by(ShopBuildingReview.created_at, ShopBuildingReview.id).limit(limit).all())
    return [_review_out(r) for r in rows]


def system_principal(db: Session) -> dict:
    """What the SYSTEM can vouch for about whoever is running an operator tool — recorded next to, and
    never instead of, the label the operator types:

      * ``db_session_user`` — the login role PostgreSQL authenticated for this connection, and
        ``db_current_user`` — the role in force (they differ after SET ROLE);
      * ``os_user`` / ``os_uid`` — the operating-system account of the process (from the effective uid,
        not from an environment variable anybody can set).

    This identifies a CREDENTIAL and an ACCOUNT, not a person: today every operator tool connects with
    the one runtime role (ops/db/privileges.py COMMERCE.readwrite) and may run under a shared service
    account. Commerce has no per-operator identity yet — who may accept a review, and how that person
    is authenticated, is an open owner decision (OD-30, with the WP-C8 roles). Until then
    ``assurance`` says exactly what this is."""
    out: dict = {"assurance": "database credential and OS account only; no personal identity verified"}
    if db.get_bind().dialect.name == "postgresql":
        row = db.execute(text("SELECT session_user, current_user")).one()
        out["db_session_user"], out["db_current_user"] = str(row[0]), str(row[1])
    else:
        out["db_session_user"] = out["db_current_user"] = None          # SQLite (development): no database login
    try:
        import pwd
        uid = os.geteuid()
        out["os_uid"] = uid
        out["os_user"] = pwd.getpwuid(uid).pw_name
    except (ImportError, KeyError, OSError, AttributeError):          # no passwd entry / not POSIX
        out.setdefault("os_uid", None)
        out["os_user"] = None
    return out


def _actor_label(actor) -> str:
    """The operator's label, cleaned — or Refused. It is free text: bounded and printable so the audit
    row is readable, and NOT an authenticated identity (see ``system_principal``)."""
    if not isinstance(actor, str) or not actor.strip():
        raise Refused("a review is accepted by a named person (--actor)")
    label = " ".join(actor.split())
    if len(label) > ACTOR_LABEL_MAX or not label.isprintable():
        raise Refused(f"the --actor label is printable text of at most {ACTOR_LABEL_MAX} characters")
    return label


def _record_refusal(db: Session, review_id: str, *, label: str | None, refused: "ReviewerRefused") -> bool:
    """Append the refusal of an operator to the audit log of the review's business (its own transaction, after the
    refused one rolled back). Nothing is recorded for an id that names no review (there is no business to file it
    under); the CLI still refuses. Returns whether a row was written."""
    try:
        found = db.query(ShopBuildingReview.shop_id, ShopBuildingReview.business_id).filter(
            ShopBuildingReview.id == review_id).one_or_none()
        if found is None:
            db.rollback()
            return False
        businesses.record_event(
            db, business_id=found[1], shop_id=found[0], actor=label or "unidentified operator", actor_kind="operator",
            event="shop_building_review_refused",
            detail={"review_id": review_id, "decision": "accept", "reason": refused.reason,
                    "reviewer_subject": refused.subject, "reviewer_verified": bool(refused.evidence),
                    "reviewer_verification": refused.evidence or None, "actor_label_verified": False,
                    "recorded_by": system_principal(db)})
        db.commit()
        return True
    except Exception:
        db.rollback()
        raise


def accept_review(db: Session, review_id: str, *, actor: str, reviewer: "VerifiedReviewer | None" = None) -> dict:
    """An operator applies ONE reported building change to ONE shop — the only way a shop's
    established building is ever replaced. Refused (nothing written) unless the review is open, the
    shop is still in the state the review was filed for, the twin itself LINKED the shop to the
    proposed building (a ``conflict`` means the registry still holds the old reference: settle it
    there first — ``link-references --replace`` — and apply that result), and the link would not
    duplicate a sibling shop's location key. A ``building_ended`` review changed nothing that is still
    pending: accepting it acknowledges it. The shop's business is not touched.

    Authority (OD-30, Owner direction of 2026-12-05): ``reviewer`` is the operator's identity as WEESPAS verified it
    (services/reviewer_authority.py ``verify_reviewer_token``), and it must hold a designation of the Project Owner
    in force (``building_reviewer_designations``). No reviewer, an undesignated one, or a withdrawn designation →
    Refused, nothing changes, and the refusal is appended to the review's business log
    (``shop_building_review_refused``). No role (staff, admin, Manager) grants it.

    Attribution: ``actor`` is the label the operator typed — required, recorded as ``resolved_by`` and
    as the event's ``actor``, and NOT verified; the verified subject, how it was verified and the designation
    are recorded beside it (``reviewer_subject``, ``reviewer_verification``, ``designation_id``). What the system can verify (the database login, the OS
    account: ``system_principal``) is recorded separately in the append-only event (``recorded_by``)
    and returned. The shop's row and the review's row are locked for the decision (PostgreSQL), so an
    owner moving the shop at the same moment either superseded the review first or waits."""
    label = _actor_label(actor)
    try:
        # OD-30 (Owner direction): only a reviewer the Project Owner designated decides — identified by the subject
        # Weespas verified, never by the label, a role or the database credential. Checked first; refused → recorded.
        designation = reviewer_authority.require_designated(db, reviewer)
    except reviewer_authority.ReviewerRefused as refused:
        db.rollback()
        _record_refusal(db, review_id, label=label, refused=refused)
        raise Refused(f"not authorised: {refused.reason}") from None
    try:
        found = db.query(ShopBuildingReview.shop_id).filter(ShopBuildingReview.id == review_id).one_or_none()
        if found is None:
            raise Refused("no open review with that id")
        # OD-30 at the DATABASE (post-checkpoint hardening): the reviewer's `building_review` assertion is presented in
        # THIS transaction; the acceptance guard on shop_building_reviews refuses the write without a verified,
        # designated reviewer — whatever this process believes (core/rls.py REVIEW_GUARD_DDL).
        reviewer_authority.present(db, reviewer)
        shop = _lock_shops(db, [found[0]])[found[0]]             # the shop first: the order every writer uses
        review = (db.query(ShopBuildingReview).filter(ShopBuildingReview.id == review_id)
                  .populate_existing().with_for_update().one_or_none())
        if review is None or review.state != REVIEW_OPEN:
            raise Refused("no open review with that id")
        recorded_by = system_principal(db)
        business_before = shop.business_id
        if review.kind != BUILDING_ENDED:
            if review.twin_outcome not in _LINKED_OUTCOMES or not is_canonical_wsp_id(review.proposed_wsp_id):
                raise Refused(f"the twin reported {review.twin_outcome!r}, not a link to the proposed building: "
                              "settle the reference in the twin first, then apply its result")
            # The proposal was made for one state of the shop: held under review, on the building the
            # review names as the previous one, at the point it had then. Anything else — a point
            # changed by any writer, a later result — and the proposal is no longer about this shop.
            now_state = source_state(shop.location_status, shop.location_revision)
            if (shop.building_identity_status != REVIEW or shop.wsp_id != review.previous_wsp_id
                    or shop.location_status != LOCATION_MAPPED
                    or (review.shop_source_state is not None and review.shop_source_state != now_state)):
                raise Refused("the shop is no longer in the state this review was filed for: "
                              "run a new reference round and review what it reports")
            if businesses.duplicate_location(db, shop, wsp_id=review.proposed_wsp_id, floor=shop.floor, unit=shop.unit):
                raise Refused("another shop of the same business has this floor / unit in that building: "
                              "the owner corrects the shop location first")
            shop.wsp_id = review.proposed_wsp_id
            shop.building_identity_status = LINKED
            shop.building_identity_checked_at = utcnow()
        review.state, review.resolved_at, review.resolved_by = REVIEW_ACCEPTED, utcnow(), label
        authority = {"reviewer_subject": reviewer.subject, "reviewer_verification": reviewer.evidence(),
                     "designation_id": designation.id, "designation_approval_reference": designation.approval_reference}
        businesses.record_event(db, business_id=shop.business_id, shop_id=shop.id, actor=label, actor_kind="operator",
                                event="shop_building_review_accepted",
                                detail={"review_id": review.id, "kind": review.kind,
                                        "previous_wsp_id": review.previous_wsp_id,
                                        "proposed_wsp_id": review.proposed_wsp_id,
                                        "actor_label_verified": False, "recorded_by": recorded_by, **authority})
        if shop.business_id != business_before:          # cannot happen: nothing above writes it
            raise RuntimeError("a building review must never change a shop's business")
        db.commit()
    except DBAPIError as exc:
        db.rollback()
        if getattr(exc.orig, "pgcode", None) in ("42501", "28000"):
            # the DATABASE refused: no valid building_review assertion, or no designation in force at commit time
            message = str(exc.orig).splitlines()[0]
            refused = reviewer_authority.ReviewerRefused(f"the database refused the acceptance ({message})",
                                                         subject=reviewer.subject, evidence=reviewer.evidence())
            _record_refusal(db, review_id, label=label, refused=refused)
            raise Refused(f"not authorised: {refused.reason}") from None
        raise
    except Exception:
        db.rollback()                                # also releases the row locks of a refusal
        raise
    return {"accepted": True, **_review_out(review),
            "attribution": {"actor_label": label, "actor_label_verified": False, "recorded_by": recorded_by,
                            "reviewer_subject": reviewer.subject, "reviewer_verified_by": reviewer.authority,
                            "designation_id": designation.id}}


# ----------------------------- reads -----------------------------

def linked_wsp_id(shop) -> str | None:
    """The shop's building — only when the twin LINKED it. A reference in conflict or not linked is
    never presented as the shop's building."""
    return shop.wsp_id if shop.building_identity_status == LINKED else None


def shops_by_building(db: Session, wsp_ids: list[str], *, limit: int) -> tuple[list[Shop], bool]:
    """(shops LINKED to any of ``wsp_ids``, truncated?) — one indexed IN (``Shop.wsp_id``), exact
    match only, ordered (wsp_id, shop id) and cut at ``limit`` rows. The caller validates and caps the
    batch (schemas.SHOPS_BY_BUILDING_BATCH_MAX). ``wsp_id`` is not unique: every shop of a building
    comes back, each as its own row with its own ``business_id`` — never collapsed by building."""
    unique = list(dict.fromkeys(wsp_ids))
    if not unique:
        return [], False
    rows = (
        db.query(Shop)
        # M7: only a shop with a point is discoverable in a building (an unmapped shop holds no link).
        .filter(Shop.wsp_id.in_(unique), Shop.building_identity_status == LINKED,
                Shop.location_status == LOCATION_MAPPED)
        .order_by(Shop.wsp_id, Shop.id)
        .limit(limit + 1)
        .all()
    )
    return rows[:limit], len(rows) > limit
