"""M5.2 Workstream 2 — shops and the permanent building identity (``wsp_id``).

The twin issues ``wsp_id``; commerce exports references (shop id + point), and applies the twin's
result. Asserts the contract of services/building_identity.py and its three read routes:

  * export — the ``pe-identity-reference-bundle/1`` shape, its SHA-256, shop-id order, mode 0600;
  * apply — every outcome class, idempotent re-apply, and the refusals (tampered, another source,
    dry run, malformed) that write NOTHING; a non-canonical wsp_id is never stored; an unknown shop
    id is skipped, never created; a shop's native id never changes;
  * POST /shops/by-building — LINKED shops only, exact match, several shops per building,
    canonical input only (422), bounded, auth fails closed;
  * GET /shops/{id}/building and the additive ``wsp_id`` on /shops/by-property.
"""
import hashlib
import json
import stat
from datetime import datetime, timedelta, timezone
from pathlib import Path

import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from PE.commerce.main import app
from PE.commerce.models.seller import Seller, Shop
from PE.commerce.schemas.catalog import SHOPS_BY_BUILDING_BATCH_MAX
from PE.commerce.scripts import building_references as cli
from PE.commerce.services import building_identity as bi
from PE.commerce.services import proximity

_BY_BUILDING = "/api/v1/shops/by-building"
_BY_PROPERTY = "/api/v1/shops/by-property"

_KEYS = Path(__file__).resolve().parents[2] / "dev" / "keys"
_PRIVATE = (_KEYS / "insar_jwt_private.pem").read_text()

# Canonical identifiers: kind + a 26-character Crockford ULID (first character 0-7).
WSP_A = "wsp:building:01HZX3KQ8RM5T7V9W2Y4A6B8CD"
WSP_B = "wsp:building:01HZX3KQ8RM5T7V9W2Y4A6B8CE"
WSP_C = "wsp:building:01HZX3KQ8RM5T7V9W2Y4A6B8CF"
NOT_CANONICAL = (
    "wsp:building:01hzx3kq8rm5t7v9w2y4a6b8cd",     # lower case
    "wsp:building:01HZX3KQ8RM5T7V9W2Y4A6B8C",      # 25 characters
    "wsp:building:81HZX3KQ8RM5T7V9W2Y4A6B8CD",     # first character above 7
    "wsp:building:01HZX3KQ8RM5T7V9W2Y4A6B8CI",     # I is not in the alphabet
    "building:01HZX3KQ8RM5T7V9W2Y4A6B8CD",         # no wsp: prefix
    " wsp:building:01HZX3KQ8RM5T7V9W2Y4A6B8CD",    # leading space
    "wsp:building:01HZX3KQ8RM5T7V9W2Y4A6B8CD\n",   # trailing newline
    "",
)


def _mint(scope="commerce_trade", scopes=("read:feed",), sub="u1", exp_min=10):
    payload = {
        "sub": sub,
        "role": "user",
        "scope": scope,
        "scopes": list(scopes),
        "exp": datetime.now(timezone.utc) + timedelta(minutes=exp_min),
    }
    return jwt.encode(payload, _PRIVATE, algorithm="RS256")


def _shop(db, *, name, shop_id=None, property_uuid=None, category=None, lat=-1.29, lng=36.82,
          wsp_id=None, status=None) -> Shop:
    seller = Seller(user_uuid="seller-" + name, display_name=name)
    db.add(seller)
    db.flush()
    shop = Shop(seller_id=seller.id, name=name, property_uuid=property_uuid, category=category,
                wsp_id=wsp_id, building_identity_status=status)
    if shop_id is not None:
        shop.id = shop_id
    proximity.set_location(shop, lat, lng)
    db.add(shop)
    db.flush()
    return shop


def _sha(doc: dict, key: str) -> str:
    """The twin's canonical hash, written out independently of the service under test."""
    body = {k: v for k, v in doc.items() if k != key}
    return hashlib.sha256(
        json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()


def _result(entries, *, source_id="commerce.shop", dry_run=False, **extra) -> dict:
    """A ``pe-identity-reference-result/1`` as the twin writes it (twin/identity/references.py): each
    entry echoes its reference's ``action`` and ``source_state``. The default state is that of a shop
    whose point never changed (revision 0) — ``mapped`` for a link, ``unmapped`` for an unlink; a test
    that changed the point names the state itself. (tests/test_building_reference_binding.py builds
    results from real exported bundles.)"""
    results = [{"action": "link", "wsp_id": None, **e} for e in entries]
    for r in results:
        r.setdefault("source_state", "unmapped:0" if r["action"] == "unlink" else "mapped:0")
    counts = {}
    for r in results:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    doc = {
        "format": "pe-identity-reference-result/1", "bundle_sha256": "0" * 64, "source_id": source_id,
        "source_version": "UNKNOWN", "producer": "commerce", "dry_run": dry_run, "replace": False,
        "references": len(results), "counts": counts, "changed": 0, "results": results, **extra,
    }
    doc["result_sha256"] = _sha(doc, "result_sha256")
    return doc


def _state(db, shop_id):
    db.expire_all()
    s = db.query(Shop).filter(Shop.id == shop_id).one()
    return s.wsp_id, s.building_identity_status


def _snapshot(db):
    db.expire_all()
    return sorted(
        (s.id, s.wsp_id, s.building_identity_status, s.building_identity_checked_at)
        for s in db.query(Shop).all()
    )


# ----------------------------- model / schema -----------------------------

def test_new_shop_is_unchecked_and_keeps_its_native_id(db_session):
    shop = _shop(db_session, name="Corner Shop")
    db_session.commit()
    assert shop.id and shop.wsp_id is None
    assert shop.building_identity_status is None and shop.building_identity_checked_at is None


def test_additive_ddl_adds_the_columns_and_index_idempotently():
    from PE.commerce.core.database import _ADDITIVE_DDL
    for stmt in (
        "ALTER TABLE shops ADD COLUMN IF NOT EXISTS wsp_id VARCHAR(64)",
        "ALTER TABLE shops ADD COLUMN IF NOT EXISTS building_identity_status VARCHAR(16)",
        "ALTER TABLE shops ADD COLUMN IF NOT EXISTS building_identity_checked_at TIMESTAMPTZ",
        "CREATE INDEX IF NOT EXISTS ix_shops_wsp_id ON shops (wsp_id)",
    ):
        assert stmt in _ADDITIVE_DDL
    cols = Shop.__table__.c
    assert cols.wsp_id.nullable and cols.building_identity_status.nullable
    assert cols.building_identity_checked_at.nullable and cols.building_identity_checked_at.type.timezone
    assert not cols.wsp_id.unique                       # several shops may share one building
    assert "ix_shops_wsp_id" in {i.name for i in Shop.__table__.indexes}


@pytest.mark.parametrize("value", NOT_CANONICAL)
def test_non_canonical_identifiers_are_not_canonical(value):
    assert not bi.is_canonical_wsp_id(value)


def test_canonical_identifier_is_canonical():
    assert bi.is_canonical_wsp_id(WSP_A)
    assert not bi.is_canonical_wsp_id(None) and not bi.is_canonical_wsp_id(7)


# ----------------------------- export -----------------------------

def test_export_bundle_shape_order_and_sha(db_session):
    _shop(db_session, name="B", shop_id="shop-b", lat=-1.30, lng=36.83)
    _shop(db_session, name="A", shop_id="shop-a", lat=-1.29, lng=36.82, wsp_id=WSP_A, status="linked")
    db_session.commit()

    doc, stats = bi.export_bundle(db_session)
    assert set(doc) == {"format", "source_id", "producer", "source_version", "actor", "references",
                        "bundle_sha256"}
    assert doc["format"] == "pe-identity-reference-bundle/1"
    assert doc["source_id"] == "commerce.shop" and doc["producer"] == "commerce"
    assert doc["source_version"] == "UNKNOWN"
    assert isinstance(doc["actor"], str) and doc["actor"].strip()
    # one link per shop, ordered by shop id; lon is the shop's lng, lat its lat; nothing else rides
    # (WP-C7 hardening: + the location state the reference is exported for — status and revision)
    assert doc["references"] == [
        {"external_id": "shop-a", "action": "link", "lon": 36.82, "lat": -1.29, "source_state": "mapped:0"},
        {"external_id": "shop-b", "action": "link", "lon": 36.83, "lat": -1.30, "source_state": "mapped:0"},
    ]
    assert doc["bundle_sha256"] == _sha(doc, "bundle_sha256")
    assert stats == {"references": 2, "skipped_unexportable": 0}


def test_export_never_asserts_a_wsp_id(db_session):
    """An already-linked shop is still exported by its POINT: the twin decides, commerce asserts nothing."""
    _shop(db_session, name="A", shop_id="shop-a", wsp_id=WSP_A, status="linked")
    db_session.commit()
    doc, _ = bi.export_bundle(db_session)
    assert all("wsp_id" not in r for r in doc["references"])


def test_export_skips_an_id_the_twin_cannot_carry(db_session):
    _shop(db_session, name="A", shop_id="shop-a")
    _shop(db_session, name="Odd", shop_id="odd id/with space")
    _shop(db_session, name="Srk", shop_id="srk1:looks-like-a-record-key")
    db_session.commit()
    doc, stats = bi.export_bundle(db_session)
    assert [r["external_id"] for r in doc["references"]] == ["shop-a"]
    assert stats == {"references": 1, "skipped_unexportable": 2}


def test_export_of_no_shops_is_an_empty_valid_bundle(db_session):
    doc, stats = bi.export_bundle(db_session)
    assert doc["references"] == [] and doc["bundle_sha256"] == _sha(doc, "bundle_sha256")
    assert stats["references"] == 0


def test_export_writes_nothing_to_the_database(db_session):
    _shop(db_session, name="A", shop_id="shop-a")
    db_session.commit()
    before = _snapshot(db_session)
    bi.export_bundle(db_session)
    assert not db_session.dirty and not db_session.new
    assert _snapshot(db_session) == before


# ----------------------------- apply: outcomes -----------------------------

@pytest.mark.parametrize("outcome", ["linked", "already_linked", "refreshed", "relinked"])
def test_apply_link_outcomes_store_the_wsp_id(db_session, outcome):
    _shop(db_session, name="A", shop_id="shop-a")
    db_session.commit()
    summary = bi.apply_result(db_session, _result([{"external_id": "shop-a", "status": outcome, "wsp_id": WSP_A}]))
    assert _state(db_session, "shop-a") == (WSP_A, "linked")
    assert summary["counts"] == {"linked": 1} and summary["changed"] == 1
    assert db_session.query(Shop).filter(Shop.id == "shop-a").one().building_identity_checked_at is not None


@pytest.mark.parametrize("outcome, wsp_id", [("unlinked", WSP_A), ("not_linked", None)])
def test_apply_unlink_outcomes_clear_the_wsp_id(db_session, outcome, wsp_id):
    """EXPECTATION CHANGED (WP-C7 hardening). This test used to apply an unlink outcome to a shop that
    was MAPPED and LINKED and expect its building to be cleared — the confirmed defect: any stale or
    mismatched unlink answer could clear a current association. An unlink outcome answers an exported
    ``unlink``, which exists only for a shop WITHOUT a point; so:
      * an unmapped shop (here still carrying a stored building) is cleared to ``unlinked``;
      * the same answer for a shop that is mapped is refused for that shop and changes nothing."""
    unmapped = _shop(db_session, name="A", shop_id="shop-a", wsp_id=WSP_A, status="linked")
    _shop(db_session, name="B", shop_id="shop-b", wsp_id=WSP_B, status="linked")
    db_session.commit()
    unmapped.lat = unmapped.lng = unmapped.geog = None
    unmapped.location_status = "unmapped"                              # the point is removed: revision 1
    db_session.commit()
    doc = _result([
        {"external_id": "shop-a", "action": "unlink", "status": outcome, "wsp_id": wsp_id, "source_state": "unmapped:1"},
        {"external_id": "shop-b", "action": "unlink", "status": outcome, "wsp_id": wsp_id},
    ])
    summary = bi.apply_result(db_session, doc)
    assert _state(db_session, "shop-a") == (None, "unlinked")
    assert _state(db_session, "shop-b") == (WSP_B, "linked")           # mapped: not cleared
    assert summary["counts"] == {"unlinked": 1}
    assert (summary["skipped_stale"], summary["skipped_stale_shop_ids"]) == (1, ["shop-b"])


@pytest.mark.parametrize("outcome", ["unresolved", "ambiguous", "invalid"])
def test_apply_not_linked_outcomes_stay_explicitly_not_linked(db_session, outcome):
    """No building: wsp_id is NULL and the status says why — also for a shop that WAS linked, and
    also when the twin lists candidates or still holds an open reference (nothing is guessed)."""
    _shop(db_session, name="A", shop_id="shop-a", wsp_id=WSP_A, status="linked")
    db_session.commit()
    doc = _result([{"external_id": "shop-a", "status": outcome, "reason": "…",
                    "candidates": [WSP_B, WSP_C], "open_reference": WSP_A}])
    summary = bi.apply_result(db_session, doc)
    assert _state(db_session, "shop-a") == (None, outcome)
    assert summary["counts"] == {outcome: 1}


def test_apply_conflict_keeps_the_open_reference_under_status_conflict(db_session):
    _shop(db_session, name="A", shop_id="shop-a")
    _shop(db_session, name="B", shop_id="shop-b", wsp_id=WSP_B, status="linked")
    db_session.commit()
    doc = _result([
        {"external_id": "shop-a", "status": "conflict", "open_reference": WSP_A, "requested": WSP_C},
        {"external_id": "shop-b", "status": "conflict", "reason": "an open reference was registered concurrently"},
    ])
    summary = bi.apply_result(db_session, doc)
    assert _state(db_session, "shop-a") == (WSP_A, "conflict")      # what the twin holds, not what was requested
    assert _state(db_session, "shop-b") == (None, "conflict")       # no open_reference given: nothing kept
    assert summary["counts"] == {"conflict": 2}


@pytest.mark.parametrize("bad", [v for v in NOT_CANONICAL] + [None, 17])
def test_apply_refuses_a_non_canonical_wsp_id_for_that_entry(db_session, bad):
    _shop(db_session, name="A", shop_id="shop-a")
    _shop(db_session, name="B", shop_id="shop-b")
    _shop(db_session, name="C", shop_id="shop-c")
    db_session.commit()
    doc = _result([
        {"external_id": "shop-a", "status": "linked", "wsp_id": bad},
        {"external_id": "shop-b", "status": "linked", "wsp_id": WSP_B},
        {"external_id": "shop-c", "status": "conflict", "open_reference": bad if bad is not None else "x"},
    ])
    summary = bi.apply_result(db_session, doc)
    assert _state(db_session, "shop-a") == (None, "invalid")
    assert _state(db_session, "shop-b") == (WSP_B, "linked")        # the other entries still apply
    assert _state(db_session, "shop-c") == (None, "invalid")
    assert summary["rejected_non_canonical_wsp_id"] == 2
    assert summary["counts"] == {"invalid": 2, "linked": 1}


def test_apply_skips_unknown_shops_and_never_creates_one(db_session):
    _shop(db_session, name="A", shop_id="shop-a")
    db_session.commit()
    doc = _result([
        {"external_id": "shop-a", "status": "linked", "wsp_id": WSP_A},
        {"external_id": "shop-gone", "status": "linked", "wsp_id": WSP_B},
    ])
    summary = bi.apply_result(db_session, doc)
    assert summary["skipped_unknown_shops"] == 1 and summary["skipped_unknown_shop_ids"] == ["shop-gone"]
    assert summary["counts"] == {"linked": 1}
    assert [s.id for s in db_session.query(Shop).all()] == ["shop-a"]
    assert db_session.query(Shop).filter(Shop.wsp_id == WSP_B).count() == 0


def test_apply_twice_changes_nothing_the_second_time(db_session):
    _shop(db_session, name="A", shop_id="shop-a")
    _shop(db_session, name="B", shop_id="shop-b")
    _shop(db_session, name="C", shop_id="shop-c")
    db_session.commit()
    doc = _result([
        {"external_id": "shop-a", "status": "linked", "wsp_id": WSP_A},
        {"external_id": "shop-b", "status": "unresolved"},
        {"external_id": "shop-c", "status": "conflict", "open_reference": WSP_C},
    ])
    first = bi.apply_result(db_session, doc)
    assert first["changed"] == 3 and first["unchanged"] == 0
    after_first = _snapshot(db_session)

    second = bi.apply_result(db_session, doc)
    assert second["changed"] == 0 and second["unchanged"] == 3
    assert second["counts"] == first["counts"]
    assert _snapshot(db_session) == after_first                     # incl. the checked_at timestamps


def test_apply_leaves_native_ids_and_every_other_field_unchanged(db_session):
    shop = _shop(db_session, name="A", shop_id="shop-a", property_uuid="bld-1", category="grocery",
                 lat=-1.31, lng=36.84)
    db_session.commit()
    before = (shop.id, shop.seller_id, shop.name, shop.property_uuid, shop.category, shop.lat, shop.lng)
    bi.apply_result(db_session, _result([{"external_id": "shop-a", "status": "linked", "wsp_id": WSP_A}]))
    db_session.expire_all()
    s = db_session.query(Shop).one()
    assert (s.id, s.seller_id, s.name, s.property_uuid, s.category, s.lat, s.lng) == before
    assert s.id != s.wsp_id


def test_apply_of_more_entries_than_one_lookup_chunk(db_session):
    n = bi._IN_CHUNK + 7
    for i in range(n):
        _shop(db_session, name=f"S{i}", shop_id=f"shop-{i:04d}")
    db_session.commit()
    doc = _result([{"external_id": f"shop-{i:04d}", "status": "linked", "wsp_id": WSP_A} for i in range(n)])
    summary = bi.apply_result(db_session, doc)
    assert summary["changed"] == n and summary["counts"] == {"linked": n}
    assert db_session.query(Shop).filter(Shop.wsp_id == WSP_A).count() == n


# ----------------------------- apply: refusals (nothing written) -----------------------------

def _refused(db, doc):
    before = _snapshot(db)
    with pytest.raises(bi.Refused):
        bi.apply_result(db, doc)
    assert _snapshot(db) == before


def _one_linked(db):
    _shop(db, name="A", shop_id="shop-a")
    db.commit()
    return [{"external_id": "shop-a", "status": "linked", "wsp_id": WSP_A}]


def test_tampered_result_refused(db_session):
    doc = _result(_one_linked(db_session))
    doc["results"][0]["wsp_id"] = WSP_B                 # edited after the twin wrote it
    _refused(db_session, doc)


def test_result_without_or_with_wrong_sha_refused(db_session):
    doc = _result(_one_linked(db_session))
    _refused(db_session, {k: v for k, v in doc.items() if k != "result_sha256"})
    _refused(db_session, {**doc, "result_sha256": "0" * 64})


def test_wrong_format_refused(db_session):
    entries = _one_linked(db_session)
    doc = _result(entries)
    doc["format"] = "pe-identity-reference-bundle/1"
    doc["result_sha256"] = _sha(doc, "result_sha256")
    _refused(db_session, doc)
    _refused(db_session, ["not", "a", "document"])


@pytest.mark.parametrize("source_id", ["weespas.property", "insar.building_id", "commerce.listing", None])
def test_result_of_another_source_refused(db_session, source_id):
    _refused(db_session, _result(_one_linked(db_session), source_id=source_id))


def test_dry_run_result_refused(db_session):
    entries = _one_linked(db_session)
    _refused(db_session, _result(entries, dry_run=True))
    doc = _result(entries)
    del doc["dry_run"]                                  # not known to be a real run
    doc["result_sha256"] = _sha(doc, "result_sha256")
    _refused(db_session, doc)


def test_unknown_outcome_or_duplicate_entry_refuses_the_whole_result(db_session):
    _shop(db_session, name="A", shop_id="shop-a")
    _shop(db_session, name="B", shop_id="shop-b")
    db_session.commit()
    _refused(db_session, _result([
        {"external_id": "shop-a", "status": "linked", "wsp_id": WSP_A},
        {"external_id": "shop-b", "status": "nearest_building", "wsp_id": WSP_B},
    ]))
    _refused(db_session, _result([
        {"external_id": "shop-a", "status": "linked", "wsp_id": WSP_A},
        {"external_id": "shop-a", "status": "linked", "wsp_id": WSP_B},
    ]))


# ----------------------------- CLI -----------------------------

@pytest.fixture
def cli_db(db_session, monkeypatch):
    """The CLI opens its own session (core.database.SessionLocal): point it at the test database."""
    from PE.commerce.core import database
    monkeypatch.setattr(database, "SessionLocal", sessionmaker(bind=db_session.get_bind()))
    return db_session


def test_cli_export_writes_a_private_verifiable_bundle(cli_db, tmp_path, capsys):
    _shop(cli_db, name="A", shop_id="shop-a", lat=-1.29, lng=36.82)
    cli_db.commit()
    out = tmp_path / "bundle.json"
    out.write_text("stale")
    out.chmod(0o644)                                    # an existing, world-readable file is tightened

    assert cli.main(["export", "--out", str(out)]) == 0
    assert stat.S_IMODE(out.stat().st_mode) == 0o600
    doc = json.loads(out.read_text())
    assert doc["bundle_sha256"] == _sha(doc, "bundle_sha256")
    assert doc["references"] == [{"external_id": "shop-a", "action": "link", "lon": 36.82, "lat": -1.29,
                                  "source_state": "mapped:0"}]
    printed = capsys.readouterr().out
    summary = json.loads(printed)
    assert summary["references"] == 1 and summary["bundle_sha256"] == doc["bundle_sha256"]
    assert "36.82" not in printed and "-1.29" not in printed       # no coordinates on stdout


def test_cli_apply_prints_a_summary_and_is_idempotent(cli_db, tmp_path, capsys):
    _shop(cli_db, name="A", shop_id="shop-a")
    _shop(cli_db, name="B", shop_id="shop-b")
    cli_db.commit()
    path = tmp_path / "result.json"
    path.write_text(json.dumps(_result([
        {"external_id": "shop-a", "status": "linked", "wsp_id": WSP_A},
        {"external_id": "shop-b", "status": "ambiguous", "candidates": [WSP_B, WSP_C]},
        {"external_id": "shop-zz", "status": "linked", "wsp_id": WSP_C},
    ])))

    assert cli.main(["apply", str(path)]) == 0
    first = json.loads(capsys.readouterr().out)
    assert first["counts"] == {"linked": 1, "ambiguous": 1}
    assert first["changed"] == 2 and first["skipped_unknown_shops"] == 1
    assert _state(cli_db, "shop-a") == (WSP_A, "linked")
    assert _state(cli_db, "shop-b") == (None, "ambiguous")
    snap = _snapshot(cli_db)

    assert cli.main(["apply", str(path)]) == 0
    second = json.loads(capsys.readouterr().out)
    assert second["changed"] == 0 and second["unchanged"] == 2
    assert _snapshot(cli_db) == snap


@pytest.mark.parametrize("mutate", [
    lambda d: d["results"][0].__setitem__("wsp_id", WSP_B),         # tampered
    lambda d: (d.__setitem__("source_id", "weespas.property"),
               d.__setitem__("result_sha256", _sha(d, "result_sha256"))),
    lambda d: (d.__setitem__("dry_run", True),
               d.__setitem__("result_sha256", _sha(d, "result_sha256"))),
    lambda d: (d.__setitem__("format", "pe-identity-reference-result/2"),
               d.__setitem__("result_sha256", _sha(d, "result_sha256"))),
])
def test_cli_apply_refusals_exit_non_zero_and_write_nothing(cli_db, tmp_path, capsys, mutate):
    _shop(cli_db, name="A", shop_id="shop-a")
    cli_db.commit()
    doc = _result([{"external_id": "shop-a", "status": "linked", "wsp_id": WSP_A}])
    mutate(doc)
    path = tmp_path / "result.json"
    path.write_text(json.dumps(doc))

    assert cli.main(["apply", str(path)]) == 2
    captured = capsys.readouterr()
    assert captured.out == "" and "refused" in captured.err
    assert _state(cli_db, "shop-a") == (None, None)


def test_cli_apply_of_a_missing_or_unparsable_file_is_refused(cli_db, tmp_path, capsys):
    assert cli.main(["apply", str(tmp_path / "absent.json")]) == 2
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    assert cli.main(["apply", str(bad)]) == 2
    assert capsys.readouterr().out == ""


# ----------------------------- POST /shops/by-building -----------------------------

def test_two_shops_in_one_building_are_both_returned(client, db_session):
    a = _shop(db_session, name="Shop A", property_uuid="bld-1", category="grocery", wsp_id=WSP_A, status="linked")
    b = _shop(db_session, name="Shop B", wsp_id=WSP_A, status="linked")
    _shop(db_session, name="Elsewhere", wsp_id=WSP_B, status="linked")
    db_session.commit()

    resp = client.post(_BY_BUILDING, json={"wsp_ids": [WSP_A]})
    assert resp.status_code == 200
    body = resp.json()
    assert body["truncated"] is False
    # M7 (WP-C7, 2026-12-04): each shop is its own item with its own business_id and the published
    # location details (none set here) — the pre-M7 fields are unchanged.
    no_details = {"floor": None, "unit": None, "shop_number": None, "entrance": None, "wayfinding": None}
    assert sorted(body["shops"], key=lambda s: s["name"]) == [
        {"wsp_id": WSP_A, "shop_id": a.id, "business_id": a.business_id, "name": "Shop A", "category": "grocery",
         **no_details},
        {"wsp_id": WSP_A, "shop_id": b.id, "business_id": b.business_id, "name": "Shop B", "category": None,
         **no_details},
    ]
    assert a.business_id and b.business_id and a.business_id != b.business_id   # two sellers, two businesses


def test_by_building_carries_no_coordinates_or_owner(client, db_session):
    _shop(db_session, name="Shop A", wsp_id=WSP_A, status="linked", lat=-1.30, lng=36.83)
    db_session.commit()
    s = client.post(_BY_BUILDING, json={"wsp_ids": [WSP_A]}).json()["shops"][0]
    # M7 (WP-C7, 2026-12-04): + business_id and the published location details; still no coordinates,
    # no owner, no seller, and nothing private to the business.
    assert set(s) == {"wsp_id", "shop_id", "business_id", "name", "category",
                      "floor", "unit", "shop_number", "entrance", "wayfinding"}


@pytest.mark.parametrize("status", ["unresolved", "ambiguous", "conflict", "invalid", "unlinked", None])
def test_only_linked_shops_are_returned(client, db_session, status):
    """A stored wsp_id under any status but ``linked`` (a conflict keeps the twin's open reference)
    never places a shop in a building."""
    _shop(db_session, name="Disputed", wsp_id=WSP_A, status=status)
    db_session.commit()
    resp = client.post(_BY_BUILDING, json={"wsp_ids": [WSP_A]})
    assert resp.status_code == 200 and resp.json()["shops"] == []


def test_unknown_building_gives_no_rows_and_no_guess(client, db_session):
    _shop(db_session, name="Shop A", wsp_id=WSP_A, status="linked")
    db_session.commit()
    resp = client.post(_BY_BUILDING, json={"wsp_ids": [WSP_B, WSP_C]})    # WSP_B differs by one character
    assert resp.status_code == 200 and resp.json() == {"shops": [], "truncated": False}


def test_duplicate_input_is_not_inflated(client, db_session):
    _shop(db_session, name="Shop A", wsp_id=WSP_A, status="linked")
    db_session.commit()
    resp = client.post(_BY_BUILDING, json={"wsp_ids": [WSP_A, WSP_A, WSP_A]})
    assert len(resp.json()["shops"]) == 1


@pytest.mark.parametrize("bad", NOT_CANONICAL)
def test_non_canonical_input_is_422(client, db_session, bad):
    _shop(db_session, name="Shop A", wsp_id=WSP_A, status="linked")
    db_session.commit()
    assert client.post(_BY_BUILDING, json={"wsp_ids": [WSP_A, bad]}).status_code == 422


@pytest.mark.parametrize("body", [
    {"wsp_ids": []}, {}, {"wsp_ids": WSP_A}, {"wsp_ids": [17]}, {"wsp_ids": [None]},
    {"wsp_ids": [WSP_A] * (SHOPS_BY_BUILDING_BATCH_MAX + 1)},
])
def test_batch_bounds_are_422(client, body):
    assert client.post(_BY_BUILDING, json=body).status_code == 422


def test_full_batch_accepted(client):
    resp = client.post(_BY_BUILDING, json={"wsp_ids": [WSP_A] * SHOPS_BY_BUILDING_BATCH_MAX})
    assert resp.status_code == 200


def test_result_is_bounded_and_says_so(db_session):
    for i in range(5):
        _shop(db_session, name=f"S{i}", shop_id=f"shop-{i}", wsp_id=WSP_A, status="linked")
    db_session.commit()
    rows, truncated = bi.shops_by_building(db_session, [WSP_A], limit=3)
    assert [r.id for r in rows] == ["shop-0", "shop-1", "shop-2"] and truncated is True
    rows, truncated = bi.shops_by_building(db_session, [WSP_A], limit=5)
    assert len(rows) == 5 and truncated is False


# ----------------------------- GET /shops/{id}/building -----------------------------

@pytest.mark.parametrize("stored, status, expect", [
    (WSP_A, "linked", (WSP_A, "linked")),
    (WSP_A, "conflict", (WSP_A, "conflict")),
    (None, "conflict", (None, "conflict")),
    (None, "unresolved", (None, "unresolved")),
    (None, "ambiguous", (None, "ambiguous")),
    (None, "invalid", (None, "invalid")),
    (None, "unlinked", (None, "unlinked")),
    (None, None, (None, "unchecked")),
])
def test_shop_building_reports_identity_and_status(client, db_session, stored, status, expect):
    shop = _shop(db_session, name="Shop A", wsp_id=stored, status=status)
    db_session.commit()
    resp = client.get(f"/api/v1/shops/{shop.id}/building")
    assert resp.status_code == 200
    assert resp.json() == {"shop_id": shop.id, "wsp_id": expect[0], "status": expect[1]}


def test_shop_building_unknown_shop_404(client, db_session):
    resp = client.get("/api/v1/shops/does-not-exist/building")
    assert resp.status_code == 404
    assert "wsp_id" not in resp.json()


def test_shop_building_after_apply(client, db_session):
    shop = _shop(db_session, name="Shop A")
    db_session.commit()
    assert client.get(f"/api/v1/shops/{shop.id}/building").json()["status"] == "unchecked"
    bi.apply_result(db_session, _result([{"external_id": shop.id, "status": "linked", "wsp_id": WSP_A}]))
    assert client.get(f"/api/v1/shops/{shop.id}/building").json() == {
        "shop_id": shop.id, "wsp_id": WSP_A, "status": "linked"}
    assert [s["shop_id"] for s in client.post(_BY_BUILDING, json={"wsp_ids": [WSP_A]}).json()["shops"]] == [shop.id]


# ----------------------------- additive fields on existing responses -----------------------------

def test_by_property_carries_wsp_id(client, db_session):
    _shop(db_session, name="Linked", property_uuid="bld-1", category="grocery", wsp_id=WSP_A, status="linked")
    _shop(db_session, name="Disputed", property_uuid="bld-2", wsp_id=WSP_B, status="conflict")
    _shop(db_session, name="Unchecked", property_uuid="bld-3")
    db_session.commit()

    resp = client.post(_BY_PROPERTY, json={"property_uuids": ["bld-1", "bld-2", "bld-3"]})
    assert resp.status_code == 200
    by_name = {s["name"]: s for s in resp.json()["shops"]}
    assert by_name["Linked"]["wsp_id"] == WSP_A
    assert by_name["Disputed"]["wsp_id"] is None        # a disputed reference is not the shop's building
    assert by_name["Unchecked"]["wsp_id"] is None
    # additive: the existing fields are exactly as before, and still no coordinates
    linked = by_name["Linked"]
    assert set(linked) == {"property_uuid", "shop_id", "name", "category", "wsp_id"}
    assert (linked["property_uuid"], linked["category"]) == ("bld-1", "grocery")


def test_shop_out_carries_identity_additively():
    from PE.commerce.schemas.catalog import to_shop_out
    now = datetime.now(timezone.utc)
    base = dict(id="shop-a", seller_id="s1", name="A", description=None, contact=None, avatar_url=None,
                banner_url=None, category=None, handle=None, property_uuid=None, lat=-1.29, lng=36.82,
                created_at=now)
    linked = to_shop_out(Shop(**base, wsp_id=WSP_A, building_identity_status="linked"))
    assert (linked.id, linked.wsp_id, linked.building_identity_status) == ("shop-a", WSP_A, "linked")
    disputed = to_shop_out(Shop(**base, wsp_id=WSP_A, building_identity_status="conflict"))
    assert (disputed.wsp_id, disputed.building_identity_status) == (None, "conflict")
    fresh = to_shop_out(Shop(**base))
    assert (fresh.wsp_id, fresh.building_identity_status) == (None, None)


# ----------------------------- auth (real token verification, no principal override) -----------------------------

@pytest.fixture
def raw_client():
    app.dependency_overrides.clear()
    yield TestClient(app, raise_server_exceptions=False)
    app.dependency_overrides.clear()


def test_by_building_missing_token_401(raw_client):
    assert raw_client.post(_BY_BUILDING, json={"wsp_ids": [WSP_A]}).status_code == 401


def test_by_building_wrong_audience_token_rejected(raw_client):
    # A correctly-signed telemetry token must not authenticate commerce (scope confusion, S2).
    token = _mint(scope="insar_telemetry", scopes=())
    resp = raw_client.post(_BY_BUILDING, json={"wsp_ids": [WSP_A]},
                           headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 401


def test_shop_building_missing_token_401(raw_client):
    assert raw_client.get("/api/v1/shops/any/building").status_code == 401


def test_shop_building_wrong_audience_token_rejected(raw_client):
    token = _mint(scope="insar_telemetry", scopes=())
    resp = raw_client.get("/api/v1/shops/any/building", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 401


def test_read_token_is_enough_for_both_routes(raw_client, db_session):
    """Same trust class as /shops/by-property: a read:feed commerce token, no create:trades."""
    from PE.commerce.core.database import get_db

    shop = _shop(db_session, name="Shop A", wsp_id=WSP_A, status="linked")
    db_session.commit()
    app.dependency_overrides[get_db] = lambda: (yield db_session)
    headers = {"Authorization": f"Bearer {_mint()}"}
    resp = raw_client.post(_BY_BUILDING, json={"wsp_ids": [WSP_A]}, headers=headers)
    assert resp.status_code == 200 and [s["shop_id"] for s in resp.json()["shops"]] == [shop.id]
    resp = raw_client.get(f"/api/v1/shops/{shop.id}/building", headers=headers)
    assert resp.status_code == 200 and resp.json()["wsp_id"] == WSP_A
