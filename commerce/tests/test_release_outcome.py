"""Owner requirement (2026-12-05) — a release with unapplied stale entries is not an unqualified success.

``apply_result`` refuses a stale entry for its shop (the point changed after the export) and never forces it
through. Its summary now says what the release WAS — ``status: complete`` or ``status: partial`` — and counts the
requested changes that were applied (``applied_entries``) apart from those that were not (``not_applied_stale``);
the CLI exits 0 for complete and EXIT_PARTIAL (3) for partial, for the operator and for the release gate.
Repeated applies are idempotent, and concurrent releases of one result open no duplicate review or event.
"""
import json
import threading

import pytest
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from PE.commerce.models.business import BusinessIdentityEvent, ShopBuildingReview
from PE.commerce.scripts import building_references as cli
from PE.commerce.services import building_identity as bi

from tests.test_building_reference_binding import P1, P2, _patch, _state, _twin
from tests.test_business_identity import WSP_A, WSP_B, _shop, client  # noqa: F401


@pytest.fixture
def cli_db(db_session, monkeypatch):
    from PE.commerce.core import database
    monkeypatch.setattr(database, "SessionLocal", sessionmaker(bind=db_session.get_bind()))
    return db_session


def _export_result(tmp_path, capsys, name, outcomes=None):
    bundle = tmp_path / f"{name}-bundle.json"
    assert cli.main(["export", "--out", str(bundle)]) == 0
    capsys.readouterr()
    result = tmp_path / f"{name}-result.json"
    result.write_text(json.dumps(_twin(json.loads(bundle.read_text()), outcomes)))
    return result


def test_all_applied_is_complete_exit_0_and_a_repeat_is_idempotent(client, cli_db, tmp_path, capsys):
    a, b = _shop(client, "owner-1", "A"), _shop(client, "owner-2", "B", lat=P2[0], lng=P2[1])
    cli_db.rollback()
    result = _export_result(tmp_path, capsys, "r1")
    assert cli.main(["apply", str(result)]) == cli.EXIT_DONE == 0
    summary = json.loads(capsys.readouterr().out)
    assert (summary["status"], summary["applied_entries"], summary["not_applied_stale"], summary["changed"]) == \
        ("complete", 2, 0, 2)
    assert cli.main(["apply", str(result)]) == 0                                # the same release again
    again = json.loads(capsys.readouterr().out)
    assert (again["status"], again["changed"], again["unchanged"], again["applied_entries"]) == ("complete", 0, 2, 2)
    assert _state(cli_db, a["id"]) == (WSP_A, "linked") and _state(cli_db, b["id"]) == (WSP_A, "linked")


def test_a_release_with_a_stale_entry_is_partial_exit_3_and_never_forced(client, cli_db, tmp_path, capsys):
    a, b = _shop(client, "owner-1", "A"), _shop(client, "owner-2", "B", lat=P2[0], lng=P2[1])
    cli_db.rollback()
    result = _export_result(tmp_path, capsys, "r1", {})
    _patch(client, "owner-2", b["id"], lat=P1[0], lng=P1[1])                     # b moves after the export
    cli_db.rollback()
    assert cli.main(["apply", str(result)]) == cli.EXIT_PARTIAL == 3
    captured = capsys.readouterr()
    summary = json.loads(captured.out)
    assert (summary["status"], summary["applied_entries"], summary["not_applied_stale"], summary["skipped_stale"],
            summary["skipped_stale_shop_ids"], summary["changed"]) == ("partial", 1, 1, 1, [b["id"]], 1)
    assert summary["counts"] == {"linked": 1}                                   # the stale one is not counted
    assert "PARTIAL" in captured.err and "NOT applied" in captured.err
    assert _state(cli_db, a["id"]) == (WSP_A, "linked") and _state(cli_db, b["id"]) == (None, None)
    assert cli.main(["apply", str(result)]) == 3                                # still partial: nothing forced
    capsys.readouterr()
    assert _state(cli_db, b["id"]) == (None, None)
    fresh = _export_result(tmp_path, capsys, "r2")                              # a new round: complete
    assert cli.main(["apply", str(fresh)]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "complete"
    assert _state(cli_db, b["id"]) == (WSP_A, "linked")


def test_concurrent_releases_of_one_result_open_no_duplicate_review_or_event(client, db_session):
    """PostgreSQL: four releases of the SAME result at once (row locks on the shops; each on its own connection of
    the references credential). SQLite: one writer at a time, the same outcome sequentially."""
    a = _shop(client, "owner-1", "A")
    bundle, _ = bi.export_bundle(db_session)
    bi.apply_result(db_session, _twin(bundle))                                  # a is established in WSP_A
    bundle, _ = bi.export_bundle(db_session)
    doc = _twin(bundle, {a["id"]: {"status": "relinked", "wsp_id": WSP_B}})     # the registry now says WSP_B
    db_session.commit()
    business = db_session.execute(text("SELECT business_id FROM shops WHERE id = :i"), {"i": a["id"]}).scalar()
    db_session.rollback()
    from PE.commerce.core import tenancy
    engine = tenancy.purpose_engine("references")
    outcomes, errors = [], []

    def release():
        try:
            if engine is None:
                outcomes.append(bi.apply_result(db_session, doc))
                return
            with sessionmaker(bind=engine)() as s:
                outcomes.append(bi.apply_result(s, doc))
        except Exception as exc:                                                # noqa: BLE001
            errors.append(repr(exc))

    if engine is None:
        for _ in range(4):
            release()
    else:
        threads = [threading.Thread(target=release) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    assert errors == [] and len(outcomes) == 4
    assert all(o["status"] == "complete" for o in outcomes)
    assert sum(o["reviews_opened"] for o in outcomes) == 1                      # one review, whoever came first
    db_session.expire_all()
    reviews = db_session.query(ShopBuildingReview).filter(ShopBuildingReview.shop_id == a["id"]).all()
    assert [(r.state, r.previous_wsp_id, r.proposed_wsp_id) for r in reviews] == [("open", WSP_A, WSP_B)]
    opened = db_session.query(BusinessIdentityEvent).filter(
        BusinessIdentityEvent.event == "shop_building_review_opened").count()
    assert opened == 1
    assert db_session.execute(text("SELECT business_id, wsp_id, building_identity_status FROM shops WHERE id = :i"),
                              {"i": a["id"]}).one() == (business, WSP_A, "review")
