"""Applying a twin reference result (M5.2 Workstream 2).

`python -m PE.weespas.scripts.building_references apply RESULT.json` stores the twin's outcome
next to each listing (table listing_building_identity). Properties under test:

  1. every outcome class maps to its local status: linked / already_linked / refreshed / relinked
     → `linked` with that wsp_id; unlinked / not_linked → `unlinked`, no wsp_id; conflict → the
     open reference, status `conflict`; unresolved / ambiguous / invalid → that status, NO wsp_id
     (a listing that could not be resolved is never given an identity);
  2. a result is refused as a whole — non-zero exit, nothing written — if its format is wrong,
     its SHA-256 does not verify, it is for another source, or it is a dry run;
  3. a non-canonical wsp_id is rejected for that entry (`invalid`, NULL);
  4. unknown listing ids are skipped and counted, never created;
  5. re-applying the same result changes nothing;
  6. the summary carries counts only — never a wsp_id;
  7. the model, the migration and the Alembic bookkeeping describe the same table.
"""
import copy
import json
import re
from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect

from PE.weespas.models.building_identity import ListingBuildingIdentity, VALID_STATUSES
from PE.weespas.models.property import Property
from PE.weespas.scripts import building_references as cli
from PE.weespas.services import building_reference_service as refs

from tests.building_identity_helpers import (
    entry, identity, make_listing, memory_db, result_doc, set_identity, wsp,
)

WEESPAS = Path(__file__).resolve().parents[1]


@pytest.fixture
def db():
    engine, Session = memory_db()
    s = Session()
    yield s
    s.close()
    engine.dispose()


def _rows(db):
    db.expire_all()
    return sorted((r.listing_id, r.status, r.wsp_id, r.match_method, r.result_sha256, r.checked_at)
                  for r in db.query(ListingBuildingIdentity))


# ---- 1. every outcome class ---------------------------------------------------------------------

@pytest.mark.parametrize("outcome", ["linked", "already_linked", "refreshed", "relinked"])
def test_link_outcomes_store_the_identity_as_linked(db, outcome):
    p = make_listing(db)
    summary = refs.apply_result(db, result_doc([
        entry(p.id, outcome, wsp(1), match_method="ws2:point_in_footprint")]))
    assert identity(db, p.id) == ("linked", wsp(1))
    row = refs.identity_row(db, p.id)
    assert row.match_method == "ws2:point_in_footprint" and len(row.result_sha256) == 64
    assert row.checked_at is not None
    assert summary["applied"] == {"linked": 1} and summary["changed"] == 1


@pytest.mark.parametrize("outcome,stored_wsp", [("unlinked", wsp(1)), ("not_linked", None)])
def test_unlink_outcomes_clear_the_identity(db, outcome, stored_wsp):
    p = make_listing(db, active=False)
    set_identity(db, p.id, "linked", wsp(1))
    summary = refs.apply_result(db, result_doc([entry(p.id, outcome, stored_wsp, action="unlink")]))
    assert identity(db, p.id) == ("unlinked", None)      # the twin echoes the closed id; it is not kept
    assert summary["applied"] == {"unlinked": 1}


def test_conflict_keeps_the_open_reference_and_is_not_an_established_building(db):
    p = make_listing(db)
    refs.apply_result(db, result_doc([
        entry(p.id, "conflict", None, open_reference=wsp(7), requested=wsp(8), reason="…")]))
    assert identity(db, p.id) == ("conflict", wsp(7))
    row = refs.identity_row(db, p.id)
    assert refs.established_wsp_id(row) is None and refs.resolution_of(row) == "conflict"
    assert refs.linked_wsp_ids(db, [p.id]) == {}


def test_conflict_with_a_non_canonical_open_reference_stores_no_identity(db):
    p = make_listing(db)
    refs.apply_result(db, result_doc([entry(p.id, "conflict", None, open_reference="wsp:building:nope")]))
    assert identity(db, p.id) == ("conflict", None)


@pytest.mark.parametrize("outcome", ["unresolved", "ambiguous", "invalid"])
def test_unestablished_outcomes_store_no_identity_even_over_an_earlier_link(db, outcome):
    p = make_listing(db)
    set_identity(db, p.id, "linked", wsp(1))
    extra = {"candidates": [wsp(2), wsp(3)]} if outcome == "ambiguous" else {}
    # Even if a result carried an identifier next to such a status, none is stored.
    refs.apply_result(db, result_doc([entry(p.id, outcome, wsp(9), reason="…", **extra)]))
    assert identity(db, p.id) == (outcome, None)
    assert refs.linked_wsp_ids(db, [p.id]) == {}


def test_an_ambiguous_listing_is_never_given_one_of_its_candidates(db):
    p = make_listing(db)
    refs.apply_result(db, result_doc([entry(p.id, "ambiguous", None, candidates=[wsp(2), wsp(3)])]))
    assert identity(db, p.id) == ("ambiguous", None)
    assert db.query(ListingBuildingIdentity).filter(ListingBuildingIdentity.wsp_id.isnot(None)).count() == 0


def test_every_outcome_in_one_result_and_the_summary_counts(db):
    listings = {s: make_listing(db) for s in
                ("linked", "already_linked", "refreshed", "relinked", "unlinked", "not_linked",
                 "conflict", "unresolved", "ambiguous", "invalid")}
    entries = [entry(p.id, s, wsp(i) if s in ("linked", "already_linked", "refreshed", "relinked") else None,
                     **({"open_reference": wsp(50)} if s == "conflict" else {}))
               for i, (s, p) in enumerate(listings.items())]
    summary = refs.apply_result(db, result_doc(entries))

    assert summary["entries"] == 10 and summary["changed"] == 10 and summary["unchanged"] == 0
    assert summary["applied"] == {"linked": 4, "unlinked": 2, "conflict": 1, "unresolved": 1,
                                  "ambiguous": 1, "invalid": 1}
    assert summary["skipped_unknown_listing"] == 0 and summary["rejected_non_canonical_wsp_id"] == 0
    assert {r.status for r in db.query(ListingBuildingIdentity)} <= set(VALID_STATUSES)


# ---- 2. refused as a whole ----------------------------------------------------------------------

def _tampered(doc):
    doc = copy.deepcopy(doc)
    doc["results"][0]["wsp_id"] = wsp(99)             # edited after the twin wrote it
    return doc


def _rehashed(doc, **changes):
    doc = {**copy.deepcopy(doc), **changes}
    doc["result_sha256"] = refs.body_sha256(doc, "result_sha256")
    return doc


@pytest.mark.parametrize("spoil", [
    _tampered,
    lambda d: _rehashed(d, source_id="commerce.shop"),
    lambda d: _rehashed(d, dry_run=True),
    lambda d: _rehashed({k: v for k, v in d.items() if k != "dry_run"}),
    lambda d: _rehashed(d, format="pe-identity-reference-bundle/1"),
    lambda d: {k: v for k, v in d.items() if k != "result_sha256"},
    lambda d: _rehashed(d, results="nope"),
    lambda d: _rehashed(d, results=d["results"] + [{"external_id": "x", "status": "teleported"}]),
    lambda d: _rehashed(d, results=d["results"] + d["results"]),
    lambda d: [d],
], ids=["tampered", "wrong-source", "dry-run", "dry-run-unstated", "wrong-format", "no-hash",
        "no-results", "unknown-status", "listing-twice", "not-an-object"])
def test_a_result_that_does_not_verify_is_refused_and_nothing_is_written(db, spoil):
    p = make_listing(db)
    set_identity(db, p.id, "unresolved", None)
    before = _rows(db)
    with pytest.raises(refs.Refused) as exc:
        refs.apply_result(db, spoil(result_doc([entry(p.id, "linked", wsp(1))])))
    assert "wsp:" not in str(exc.value)
    assert _rows(db) == before


# ---- 3. / 4. per-entry rejections ---------------------------------------------------------------

@pytest.mark.parametrize("bad", [
    "wsp:building:01HZX5K3QJ8M9N2P4R6S7T8V0",          # 25 characters
    "wsp:building:81HZX5K3QJ8M9N2P4R6S7T8V01",         # first character beyond 7 (overflow)
    "wsp:building:01HZX5K3QJ8M9N2P4R6S7T8VIL",         # I and L are not Crockford
    "wsp:building:01hzx5k3qj8m9n2p4r6s7t8v01",         # lower case
    "WSP:building:01HZX5K3QJ8M9N2P4R6S7T8V01",
    "wsp:building:01HZX5K3QJ8M9N2P4R6S7T8V01\n",
    "building-17", "", None, 17,
])
def test_a_non_canonical_wsp_id_is_rejected_for_that_entry_only(db, bad):
    p, q = make_listing(db), make_listing(db)
    set_identity(db, p.id, "linked", wsp(1))
    summary = refs.apply_result(db, result_doc([entry(p.id, "linked", bad), entry(q.id, "linked", wsp(2))]))
    assert identity(db, p.id) == ("invalid", None)      # the earlier link is not kept either
    assert identity(db, q.id) == ("linked", wsp(2))
    assert summary["rejected_non_canonical_wsp_id"] == 1
    assert summary["applied"] == {"linked": 1, "invalid": 1}


def test_unknown_listings_are_skipped_and_counted_never_created(db):
    p = make_listing(db)
    properties_before = db.query(Property).count()
    summary = refs.apply_result(db, result_doc([
        entry(p.id, "linked", wsp(1)), entry("no-such-listing", "linked", wsp(2)),
        entry("another-unknown", "unresolved")]))
    assert summary["skipped_unknown_listing"] == 2 and summary["applied"] == {"linked": 1}
    assert db.query(Property).count() == properties_before
    assert [r.listing_id for r in db.query(ListingBuildingIdentity)] == [p.id]


# ---- 5. idempotent ------------------------------------------------------------------------------

def test_reapplying_the_same_result_changes_nothing(db):
    a, b, c = make_listing(db), make_listing(db), make_listing(db)
    doc = result_doc([entry(a.id, "linked", wsp(1), match_method="ws2:point_in_footprint"),
                      entry(b.id, "ambiguous", None, candidates=[wsp(2), wsp(3)]),
                      entry(c.id, "linked", "not-canonical"), entry("unknown", "linked", wsp(4))])
    first = refs.apply_result(db, doc)
    after_first = _rows(db)
    second = refs.apply_result(db, json.loads(json.dumps(doc)))

    assert first["changed"] == 3 and first["unchanged"] == 0
    assert second["changed"] == 0 and second["unchanged"] == 3
    assert second["applied"] == first["applied"]
    assert _rows(db) == after_first                      # including checked_at


def test_a_later_result_replaces_the_earlier_outcome(db):
    p = make_listing(db)
    refs.apply_result(db, result_doc([entry(p.id, "linked", wsp(1))]))
    refs.apply_result(db, result_doc([entry(p.id, "relinked", wsp(2), previous=wsp(1))]))
    assert identity(db, p.id) == ("linked", wsp(2))
    assert db.query(ListingBuildingIdentity).count() == 1


def test_a_failure_part_way_rolls_the_whole_result_back(db, monkeypatch):
    a, b = make_listing(db), make_listing(db)
    set_identity(db, a.id, "unresolved", None)
    before = _rows(db)
    calls = {"n": 0}
    real = refs._local_outcome

    def explode(e):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("boom")
        return real(e)

    monkeypatch.setattr(refs, "_local_outcome", explode)
    with pytest.raises(RuntimeError):
        refs.apply_result(db, result_doc([entry(a.id, "linked", wsp(1)), entry(b.id, "linked", wsp(2))]))
    assert _rows(db) == before


# ---- 6. the command and its summary -------------------------------------------------------------

@pytest.fixture
def cli_db(db, monkeypatch):
    from PE.weespas.core import database
    monkeypatch.setattr(database, "SessionLocal", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)
    return db


def test_command_applies_and_its_summary_leaks_no_identity(cli_db, tmp_path, capsys):
    a, b = make_listing(cli_db), make_listing(cli_db)
    path = tmp_path / "result.json"
    path.write_text(json.dumps(result_doc([
        entry(a.id, "linked", wsp(1)), entry(b.id, "conflict", None, open_reference=wsp(2)),
        entry("unknown", "linked", wsp(3))])))

    assert cli.main(["apply", str(path)]) == 0
    captured = capsys.readouterr()
    summary = json.loads(captured.out)
    assert summary["applied"] == {"linked": 1, "conflict": 1} and summary["skipped_unknown_listing"] == 1
    for text in (captured.out, captured.err):
        assert "wsp:" not in text and a.id not in text and b.id not in text
    assert identity(cli_db, a.id) == ("linked", wsp(1))


@pytest.mark.parametrize("spoil", [
    _tampered, lambda d: _rehashed(d, source_id="commerce.shop"), lambda d: _rehashed(d, dry_run=True),
], ids=["tampered", "wrong-source", "dry-run"])
def test_command_refuses_with_a_non_zero_exit_and_writes_nothing(cli_db, tmp_path, capsys, spoil):
    p = make_listing(cli_db)
    path = tmp_path / "result.json"
    path.write_text(json.dumps(spoil(result_doc([entry(p.id, "linked", wsp(1))]))))

    assert cli.main(["apply", str(path)]) == 2
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err.startswith("refused: ")
    assert "wsp:" not in captured.err
    assert identity(cli_db, p.id) is None


def test_command_refuses_an_unreadable_result(cli_db, tmp_path, capsys):
    path = tmp_path / "result.json"
    path.write_text('{"format": "pe-identity-reference-result/1", "results": [{"wsp_id": "' + wsp(1) + '"')
    assert cli.main(["apply", str(path)]) == 2
    assert cli.main(["apply", str(tmp_path / "missing.json")]) == 2
    assert "wsp:" not in capsys.readouterr().err


# ---- lifecycle: a moved point makes the identity stale -------------------------------------------

def test_the_update_request_has_no_location_field():
    """Coordinates cannot be changed through the API after creation — the premise of keeping an
    identity until the next export. If a location field is ever added, this fails on purpose:
    that path must mark the identity stale (building_reference_service.mark_stale)."""
    from PE.weespas.schemas.property import PropertyUpdateRequest
    fields = set(getattr(PropertyUpdateRequest, "model_fields", None)
                 or PropertyUpdateRequest.__fields__)
    assert not fields & {"latitude", "longitude", "lat", "lon", "address", "location_name",
                         "city", "county", "street_address"}


def test_moving_a_listings_point_marks_its_identity_stale(db):
    moved, renamed, other = make_listing(db), make_listing(db), make_listing(db)
    for i, p in enumerate((moved, renamed, other)):
        set_identity(db, p.id, "linked", wsp(i))

    moved.address.latitude = -1.300001            # an ORM write of the coordinates
    renamed.address.location_name = "Kileleshwa"  # not a coordinate
    renamed.address.latitude = float(renamed.address.latitude)   # the same point, re-written
    db.commit()

    assert identity(db, moved.id) == ("unresolved", None)
    assert identity(db, renamed.id) == ("linked", wsp(1))
    assert identity(db, other.id) == ("linked", wsp(2))
    assert refs.linked_wsp_ids(db, [moved.id, renamed.id, other.id]) == {renamed.id: wsp(1), other.id: wsp(2)}


def test_mark_stale_and_soft_delete(db):
    p = make_listing(db)
    set_identity(db, p.id, "linked", wsp(1))
    from PE.weespas.services.property_service import PropertyService

    assert PropertyService.delete_property(db, p.id) is True        # soft delete keeps the row…
    assert identity(db, p.id) == ("linked", wsp(1))
    assert refs.linked_wsp_ids(db, [p.id]) == {}                      # …but lookups ignore it
    bundle, _ = refs.build_bundle(db, actor="t")                      # …and the next export unlinks
    assert bundle["references"] == [{"external_id": p.id, "action": "unlink"}]

    assert refs.mark_stale(db, p.id) is True and refs.mark_stale(db, p.id) is False
    db.commit()
    assert identity(db, p.id) == ("unresolved", None)
    assert refs.mark_stale(db, "no-such-listing") is False


# ---- 7. model == migration == Alembic bookkeeping ------------------------------------------------

REVISION = "f9a0b1c2d3e4"
MIGRATION = WEESPAS / "migrations" / "versions" / f"{REVISION}_listing_building_identity.py"


def _describe(engine):
    insp = inspect(engine)
    name = "listing_building_identity"
    cols = {c["name"]: (str(c["type"]), c["nullable"]) for c in insp.get_columns(name)}
    fks = [(fk["constrained_columns"], fk["referred_table"], fk["referred_columns"],
            (fk.get("options") or {}).get("ondelete")) for fk in insp.get_foreign_keys(name)]
    idx = sorted((i["name"], tuple(i["column_names"]), bool(i["unique"])) for i in insp.get_indexes(name))
    return cols, insp.get_pk_constraint(name)["constrained_columns"], fks, idx


def _migration_module():
    import importlib.util
    spec = importlib.util.spec_from_file_location("listing_building_identity_migration", MIGRATION)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_migration_creates_exactly_the_models_table_and_downgrades_cleanly():
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    mod = _migration_module()
    assert mod.revision == REVISION and mod.down_revision == "e8f9a0b1c2d3"

    by_model = create_engine("sqlite://")
    Property.__table__.create(by_model)
    ListingBuildingIdentity.__table__.create(by_model)

    by_migration = create_engine("sqlite://")
    Property.__table__.create(by_migration)
    with by_migration.begin() as conn:
        with Operations.context(MigrationContext.configure(conn)):
            mod.upgrade()
            mod.upgrade()                                # after a create_all that got there first: a no-op
    described = _describe(by_migration)
    assert described == _describe(by_model)
    cols, pk, fks, idx = described
    assert set(cols) == {"listing_id", "wsp_id", "status", "match_method", "result_sha256", "checked_at"}
    assert pk == ["listing_id"] and fks == [(["listing_id"], "properties", ["id"], "CASCADE")]
    assert idx == [("ix_listing_building_identity_wsp_id", ("wsp_id",), False)]
    assert {n for n, (_t, nullable) in cols.items() if not nullable} == {"listing_id", "status", "checked_at"}

    with by_migration.begin() as conn:
        with Operations.context(MigrationContext.configure(conn)):
            mod.downgrade()
    assert not inspect(by_migration).has_table("listing_building_identity")


def test_the_revision_follows_the_previous_one_and_the_table_is_managed():
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    from PE.weespas.core.database import Base

    script = ScriptDirectory.from_config(Config(str(WEESPAS / "alembic.ini")))
    # No longer the head; its own place in the chain is unchanged. What follows it, in order, up to the head (the
    # head assertions live in tests/test_property_documents_migration.py): property documents, the append-only guard
    # on their history, row-level security, and the verified document principal (d2e3f4a5b6c7, M7 security hardening).
    heads = script.get_heads()
    assert len(heads) == 1 and heads != [REVISION]
    assert script.get_revision(REVISION).down_revision == "e8f9a0b1c2d3"
    following, rev = [], script.get_revision(heads[0])
    while rev.revision != REVISION:
        following.append(rev.revision)
        rev = script.get_revision(rev.down_revision)
    # … and the shop floor (e3f4a5b6c7d8, M12 / WP-C12), then platform memos (f4a5b6c7d8e9).
    assert following[::-1] == ["a0b1c2d3e4f5", "b0c1d2e3f4a5", "c1d2e3f4a5b6", "d2e3f4a5b6c7", "e3f4a5b6c7d8",
                               "f4a5b6c7d8e9"]
    # The migration MODEL, not a count somebody has to remember to bump: one unbranched chain from one base to one
    # head, every revision file part of it (none omitted, duplicated or disconnected), no merge points.
    revisions = list(script.walk_revisions())
    files = sorted(p.name for p in (WEESPAS / "migrations" / "versions").glob("*.py"))
    assert len(revisions) == len(files) == len({r.revision for r in revisions})
    assert script.get_bases() == ["25fdd2cab350"]
    assert all(isinstance(r.down_revision, (str, type(None))) for r in revisions)       # no merge revision
    assert all(len(r.nextrev) <= 1 for r in revisions)                                  # no branch point
    walked, rev = 0, script.get_revision(heads[0])
    while rev is not None:                                                              # head → base reaches them all
        walked += 1
        rev = script.get_revision(rev.down_revision) if rev.down_revision else None
    assert walked == len(revisions) == 22, "a revision was added or removed: verify its parent, then update this pin"

    env = (WEESPAS / "migrations" / "env.py").read_text()
    managed = set(re.findall(r'"([a-z_]+)"', re.search(r"MANAGED_TABLES = \{(.*?)\}", env, re.S).group(1)))
    assert "listing_building_identity" in managed
    assert "listing_building_identity" in Base.metadata.tables      # registered like every model
