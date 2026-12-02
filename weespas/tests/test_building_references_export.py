"""Reference export for the permanent building identity (M5.2 Workstream 2).

`python -m PE.weespas.scripts.building_references export --out FILE` writes the bundle the twin's
worker registers (format: twin/identity/references.py). Properties under test:

  1. every ACTIVE listing with an address is a `link` carrying its EXACT stored point (never the
     fuzzed one), lon = longitude;
  2. an INACTIVE (soft-deleted) listing is not linked; if it still holds an identity it is an
     `unlink`, and once that is applied it is no longer exported;
  3. the bundle is the contract: format / source / producer / version / actor, each listing once,
     ordered by listing id, and `bundle_sha256` verifies with the twin's own canonical hash;
  4. the file is mode 0600 and a path inside the repository is refused (nothing written);
  5. the export is deterministic, and what it prints carries no coordinate and no identity.
"""
import hashlib
import json
import os
import stat
from pathlib import Path

import pytest

from PE.weespas.scripts import building_references as cli
from PE.weespas.services import building_reference_service as refs
from PE.weespas.services import geo_fuzz

from tests.building_identity_helpers import make_listing, memory_db, set_identity, wsp

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture
def db():
    engine, Session = memory_db()
    s = Session()
    yield s
    s.close()
    engine.dispose()


def _twin_sha(doc: dict) -> str:
    """The hash exactly as twin/identity/references.py body_sha256 computes it (re-stated here on
    purpose: the test must not verify the exporter with the exporter's own function)."""
    body = {k: v for k, v in doc.items() if k != "bundle_sha256"}
    return hashlib.sha256(
        json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()


def test_active_listing_is_linked_by_its_exact_point(db):
    p = make_listing(db, lat=-1.283456, lon=36.823456)
    bundle, counts = refs.build_bundle(db, actor="tester")

    assert bundle["references"] == [
        {"external_id": p.id, "action": "link", "lon": 36.823456, "lat": -1.283456}]
    # The exact point, not the public (fuzzed) one.
    assert (bundle["references"][0]["lat"], bundle["references"][0]["lon"]) \
        != geo_fuzz.fuzz_coords(-1.283456, 36.823456, listing_id=p.id)
    assert counts["link"] == 1 and counts["unlink"] == 0 and counts["references"] == 1


def test_bundle_matches_the_contract_and_its_hash_verifies(db):
    make_listing(db)
    bundle, _ = refs.build_bundle(db, actor="  ops@example  ")

    assert set(bundle) == {"format", "source_id", "producer", "source_version", "actor",
                           "references", "bundle_sha256"}
    assert bundle["format"] == "pe-identity-reference-bundle/1"
    assert bundle["source_id"] == "weespas.property" and bundle["producer"] == "weespas"
    assert bundle["source_version"] == "UNKNOWN" and bundle["actor"] == "ops@example"
    assert bundle["bundle_sha256"] == _twin_sha(bundle)
    # ...and it still verifies after the JSON round trip the twin performs when it loads the file.
    again = json.loads(json.dumps(bundle, indent=1, sort_keys=True, ensure_ascii=False))
    assert again["bundle_sha256"] == _twin_sha(again)


def test_inactive_listing_is_not_linked_and_a_listing_without_address_is_absent(db):
    active = make_listing(db)
    make_listing(db, active=False)                      # withdrawn, never had an identity
    make_listing(db, with_address=False)                # no point: nothing to send
    bundle, _ = refs.build_bundle(db, actor="t")
    assert [r["external_id"] for r in bundle["references"]] == [active.id]


def test_inactive_listing_holding_an_identity_is_unlinked(db):
    gone_linked = make_listing(db, active=False)
    set_identity(db, gone_linked.id, "linked", wsp(1))
    gone_conflict = make_listing(db, active=False)      # the twin still holds an open reference
    set_identity(db, gone_conflict.id, "conflict", wsp(2))
    gone_unresolved = make_listing(db, active=False)    # holds no identity: nothing to close
    set_identity(db, gone_unresolved.id, "unresolved", None)

    bundle, counts = refs.build_bundle(db, actor="t")
    assert sorted((r["external_id"], r["action"]) for r in bundle["references"]) == sorted(
        [(gone_linked.id, "unlink"), (gone_conflict.id, "unlink")])
    assert all(set(r) == {"external_id", "action"} for r in bundle["references"])   # no point
    assert counts["unlink"] == 2 and counts["link"] == 0


def test_an_applied_unlink_is_not_exported_again(db):
    gone = make_listing(db, active=False)
    set_identity(db, gone.id, "unlinked", None)         # what applying `unlinked` leaves
    bundle, _ = refs.build_bundle(db, actor="t")
    assert bundle["references"] == []


def test_each_listing_once_ordered_by_listing_id_and_deterministic(db):
    ids = [make_listing(db, lat=-1.2 - i / 1000, lon=36.8 + i / 1000).id for i in range(7)]
    gone = make_listing(db, active=False)
    set_identity(db, gone.id, "linked", wsp(3))

    first, _ = refs.build_bundle(db, actor="t")
    second, _ = refs.build_bundle(db, actor="t")
    listed = [r["external_id"] for r in first["references"]]
    assert listed == sorted(ids + [gone.id]) and len(set(listed)) == len(listed)
    assert first == second and first["bundle_sha256"] == second["bundle_sha256"]


def test_a_listing_id_the_twin_would_not_accept_is_skipped_and_counted(db):
    ok = make_listing(db)
    make_listing(db, listing_id="bad id/with space")
    bundle, counts = refs.build_bundle(db, actor="t")
    assert [r["external_id"] for r in bundle["references"]] == [ok.id]
    assert counts["skipped_invalid_listing_id"] == 1


def test_export_without_an_actor_is_refused(db):
    with pytest.raises(refs.Refused):
        refs.build_bundle(db, actor="   ")


def test_file_is_owner_only_even_over_an_existing_readable_file(db, tmp_path):
    make_listing(db)
    out = tmp_path / "bundle.json"
    out.write_text("old")
    os.chmod(out, 0o644)
    refs.export_bundle(db, out, actor="t")

    assert stat.S_IMODE(out.stat().st_mode) == 0o600
    doc = json.loads(out.read_text())
    assert doc["bundle_sha256"] == _twin_sha(doc) and len(doc["references"]) == 1


@pytest.mark.parametrize("inside", ["weespas/bundle.json", "bundle.json", "docs/x/bundle.json"])
def test_a_path_inside_the_repository_is_refused_and_nothing_is_written(db, inside):
    make_listing(db)
    target = REPO / inside
    assert not target.exists()
    with pytest.raises(refs.Refused):
        refs.export_bundle(db, target, actor="t")
    assert not target.exists() and not target.parent.joinpath("bundle.json").exists()


def test_a_symlink_into_the_repository_is_refused(db, tmp_path):
    make_listing(db)
    (tmp_path / "into_repo").symlink_to(REPO / "weespas")
    with pytest.raises(refs.Refused):
        refs.export_bundle(db, tmp_path / "into_repo" / "bundle.json", actor="t")
    assert not (REPO / "weespas" / "bundle.json").exists()
    link = tmp_path / "link.json"
    link.symlink_to(tmp_path / "elsewhere.json")
    with pytest.raises(refs.Refused):
        refs.export_bundle(db, link, actor="t")
    assert not (tmp_path / "elsewhere.json").exists()


# ---- the command ------------------------------------------------------------------------------

@pytest.fixture
def cli_db(db, monkeypatch):
    """The command opens its own session (core.database.SessionLocal): point it at this database."""
    from PE.weespas.core import database
    monkeypatch.setattr(database, "SessionLocal", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)
    return db


def test_command_exports_and_prints_counts_only(cli_db, tmp_path, capsys):
    p = make_listing(cli_db, lat=-1.283456, lon=36.823456)
    gone = make_listing(cli_db, active=False)
    set_identity(cli_db, gone.id, "linked", wsp(4))
    out = tmp_path / "refs.json"

    assert cli.main(["export", "--out", str(out), "--actor", "ops"]) == 0
    printed = capsys.readouterr().out
    summary = json.loads(printed)
    assert summary["link"] == 1 and summary["unlink"] == 1 and summary["references"] == 2
    # Counts only: no coordinate, no identity, no listing id.
    assert "36.82" not in printed and "1.28" not in printed and "wsp:" not in printed
    assert p.id not in printed and gone.id not in printed

    doc = json.loads(out.read_text())
    assert stat.S_IMODE(out.stat().st_mode) == 0o600
    assert doc["actor"] == "ops" and summary["bundle_sha256"] == doc["bundle_sha256"] == _twin_sha(doc)


def test_command_refuses_a_repository_path_with_a_non_zero_exit(cli_db, capsys):
    make_listing(cli_db)
    target = REPO / "weespas" / "refs.json"
    assert cli.main(["export", "--out", str(target)]) == 2
    captured = capsys.readouterr()
    assert captured.out == "" and "inside the repository" in captured.err
    assert not target.exists()
