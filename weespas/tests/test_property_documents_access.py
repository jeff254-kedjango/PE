"""Who can see and download a property document, and what never leaks.

The owner decides per document: `public`, `private`, or `interested` (eligible interested users
only — someone who saved the listing or unlocked its location). Properties under test:

  1. the access matrix — visibility × caller × listing active / withdrawn — is the same for the
     list and for the download; administrators and staff have no bypass;
  2. every refusal for a non-owner is the 404 of a document that does not exist (no existence
     oracle), and a private document is not in a non-owner's list;
  3. the bytes downloaded are the bytes uploaded, with the protective headers;
  4. the static /uploads mount cannot serve a document, and a private directory inside the
     uploads directory is refused;
  5. changing the choice changes access immediately, both ways; the same value twice records
     nothing; an unacknowledged change is 409 and changes nothing;
  6. deletion by the owner: file gone, row kept, nobody downloads it again;
  7. listing withdrawal / reactivation enters the history;
  8. privacy: no uploader, file name, storage key or path reaches a non-owner, an error body, a
     log line, or the unchanged property endpoints.
"""
import logging

import pytest

from PE.weespas.models.property_document import PropertyDocument, PropertyDocumentEvent
from PE.weespas.services import property_document_service as documents

from tests.building_identity_helpers import make_listing
from tests.property_document_helpers import (
    API, PDF, PNG, act_as, close_env, docs_url, document_rows, event_rows, make_env,
    owner_upload, set_listing_active, stored_files, upload,
)

CALLERS = ["anonymous", "user", "saver", "revealer", "other_agent", "staff", "admin", "owner"]
INTERESTED = {"saver", "revealer"}
NOT_FOUND = {"detail": "Document not found"}


@pytest.fixture
def env(monkeypatch, tmp_path):
    ctx = make_env(monkeypatch, tmp_path)
    yield ctx
    close_env(ctx)


def _list(env, who):
    act_as(env[who])
    r = env["client"].get(docs_url(env))
    assert r.status_code == 200, r.text
    return r.json()


def _download(env, who, doc_id, listing_id=None):
    act_as(env[who])
    return env["client"].get(docs_url(env, doc_id, "file", listing_id=listing_id))


def _put(env, doc_id, **body):
    return env["client"].put(docs_url(env, doc_id, "visibility"), json=body)


def _allowed(visibility: str, who: str, active: bool) -> bool:
    """The access rule, restated."""
    if who == "owner":
        return True
    if not active:
        return False
    return visibility == "public" or (visibility == "interested" and who in INTERESTED)


# ---- 1–3. the access matrix ----------------------------------------------------------------------

@pytest.mark.parametrize("active", [True, False], ids=["active", "withdrawn"])
@pytest.mark.parametrize("who", CALLERS)
@pytest.mark.parametrize("visibility", ["public", "interested", "private"])
def test_access_matrix_for_the_list_and_the_download(env, visibility, who, active):
    doc_id = owner_upload(env, visibility=visibility, title="Ground floor")["id"]
    if not active:
        set_listing_active(env, False)
    missing = _download(env, who, "no-such-document")
    assert missing.status_code == 404 and missing.json() == NOT_FOUND

    listed = _list(env, who)
    r = _download(env, who, doc_id)
    if _allowed(visibility, who, active):
        assert [d["id"] for d in listed] == [doc_id]
        assert r.status_code == 200, r.text
        assert r.content == PDF                                   # the bytes uploaded
        assert r.headers["content-type"] == "application/pdf"
        assert r.headers["x-content-type-options"] == "nosniff"
        assert r.headers["content-disposition"].startswith("attachment")
        if visibility == "public":
            assert r.headers["cache-control"] == "no-cache"
        else:
            assert r.headers["cache-control"] == "no-store"
        if who == "owner":
            assert listed[0]["visibility"] == visibility
        else:
            assert listed[0] == {"id": doc_id, "kind": "floor_plan", "title": "Ground floor",
                                 "mime_type": "application/pdf", "file_size": len(PDF),
                                 "access": visibility}
    else:
        assert listed == []                                       # not mentioned at all
        assert r.status_code == 404
        assert r.json() == NOT_FOUND == missing.json()            # exactly a document that is not there
        assert r.headers.get("content-type") == missing.headers.get("content-type")


@pytest.mark.parametrize("who", ["anonymous", "user", "other_agent", "staff", "admin"])
def test_a_private_document_does_not_appear_in_a_non_owners_list(env, who):
    public = owner_upload(env, visibility="public", title="Shared plan")["id"]
    private = owner_upload(env, visibility="private", title="Hidden plan")["id"]
    interested = owner_upload(env, visibility="interested", title="For interested people")["id"]
    act_as(env[who])
    r = env["client"].get(docs_url(env))
    assert [d["id"] for d in r.json()] == [public]
    assert private not in r.text and interested not in r.text
    assert "Hidden plan" not in r.text and "For interested people" not in r.text
    assert r.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("who", ["saver", "revealer"])
def test_an_interested_user_sees_public_and_interested_documents_only(env, who):
    public = owner_upload(env, visibility="public")["id"]
    private = owner_upload(env, visibility="private")["id"]
    interested = owner_upload(env, visibility="interested")["id"]
    listed = _list(env, who)
    assert {d["id"]: d["access"] for d in listed} == {public: "public", interested: "interested"}
    assert _download(env, who, private).status_code == 404


def test_interest_is_per_listing(env):
    """Saving / unlocking ONE listing opens nothing on another."""
    other = make_listing(env["db"], agent=env["owner_agent"], title="Second listing")
    act_as(env["owner"])
    r = upload(env, visibility="interested", listing_id=other.id)
    assert r.status_code == 201
    doc_id = r.json()["id"]
    for who in ("saver", "revealer"):
        assert _download(env, who, doc_id, listing_id=other.id).status_code == 404
        act_as(env[who])
        assert env["client"].get(docs_url(env, listing_id=other.id)).json() == []


def test_a_user_stops_being_interested_when_the_saved_listing_is_removed(env):
    from PE.weespas.models.analytics import Favorite
    doc_id = owner_upload(env, visibility="interested")["id"]
    assert _download(env, "saver", doc_id).status_code == 200
    env["db"].query(Favorite).delete()
    env["db"].commit()
    assert _download(env, "saver", doc_id).status_code == 404
    env["revealed"].clear()                                       # the unlock window ended
    assert _download(env, "revealer", doc_id).status_code == 404


def test_is_interested_is_the_single_rule(env):
    db, listing = env["db"], env["listing"]
    assert documents.is_interested(db, None, listing) is False
    assert documents.is_interested(db, env["user"], listing) is False
    assert documents.is_interested(db, env["admin"], listing) is False
    assert documents.is_interested(db, env["saver"], listing) is True
    assert documents.is_interested(db, env["revealer"], listing) is True


def test_the_unlock_path_is_decided_by_the_real_entitlement_store_and_ends_with_the_window(
        env, auth_redis_url, monkeypatch):
    """The established rule — signed in, and has saved the listing OR holds an ACTIVE location
    unlock for it — with the unlock read from the real entitlement store (Redis; the other tests
    replace that read with a set): an unlock counts for the listing it was made for and for no
    other, and stops counting when its window ends or the store cannot be read."""
    from redis import Redis
    from redis.exceptions import RedisError
    from PE.weespas.models.analytics import Favorite
    from PE.weespas.services import entitlement_service as ent
    from PE.weespas.services.billing_tiers import HOOK_TIER
    from tests.building_identity_helpers import make_user

    url, owned = auth_redis_url
    client = Redis.from_url(url, decode_responses=True, socket_connect_timeout=2, socket_timeout=2)
    if owned:
        client.flushdb()
    monkeypatch.undo()                       # the REAL is_revealed (make_env had replaced it) …
    monkeypatch.setattr(ent, "redis_client", client)
    monkeypatch.setattr(ent, "_redis", lambda: client)
    try:
        db, listing = env["db"], env["listing"]
        other = make_listing(db, agent=env["owner_agent"], title="Another block")
        buyer = make_user(db)
        assert documents.is_interested(db, buyer, listing) is False          # signed in is not enough
        ent.grant_window(buyer.id, HOOK_TIER.code, txn_id="t-1")
        assert documents.is_interested(db, buyer, listing) is False          # a window without a reveal
        assert ent.reveal(buyer.id, listing.id).outcome is ent.RevealOutcome.REVEALED
        assert documents.is_interested(db, buyer, listing) is True           # the active unlock
        assert documents.is_interested(db, buyer, other) is False            # … of THAT listing only
        assert documents.is_interested(db, env["user"], listing) is False    # … of THAT user only
        assert documents.is_interested(db, None, listing) is False           # never without an account
        # Either condition is enough, and neither needs the other.
        assert db.query(Favorite).filter_by(user_id=buyer.id).count() == 0
        assert documents.is_interested(db, env["saver"], listing) is True
        assert ent.is_revealed(env["saver"].id, listing.id) is False
        # The window ends (its keys expire together): the unlock no longer counts.
        for key in (ent._window_key(buyer.id), ent._unlocked_key(buyer.id)):
            assert client.pexpire(key, 1) == 1
        import time
        deadline = time.monotonic() + 5
        while client.exists(ent._window_key(buyer.id), ent._unlocked_key(buyer.id)):
            assert time.monotonic() < deadline
            time.sleep(0.01)
        assert documents.is_interested(db, buyer, listing) is False
        # A store that cannot be read grants nothing (fail closed); the saved listing still counts.
        ent.grant_window(buyer.id, HOOK_TIER.code, txn_id="t-2")
        ent.reveal(buyer.id, listing.id)
        assert documents.is_interested(db, buyer, listing) is True

        class _Down:
            def sismember(self, *a, **k):
                raise RedisError("down")

        monkeypatch.setattr(ent, "_redis", lambda: _Down())
        assert documents.is_interested(db, buyer, listing) is False
        assert documents.is_interested(db, env["saver"], listing) is True
    finally:
        if owned:
            client.flushdb()
        client.close()


def test_unknown_listing_and_a_document_of_another_listing_are_the_same_404(env):
    doc_id = owner_upload(env, visibility="public")["id"]
    other = make_listing(env["db"], agent=env["owner_agent"])
    for who in ("anonymous", "user", "admin", "owner"):
        assert _download(env, who, doc_id, listing_id="no-such-listing").json() == NOT_FOUND
        wrong = _download(env, who, doc_id, listing_id=other.id)      # right id, wrong listing
        assert wrong.status_code == 404 and wrong.json() == NOT_FOUND
    act_as(None)
    assert env["client"].get(docs_url(env, listing_id="no-such-listing")).status_code == 404
    assert env["client"].get(docs_url(env, listing_id=other.id)).json() == []


def test_a_listing_with_no_accessible_documents_lists_empty(env):
    assert _list(env, "anonymous") == []
    owner_upload(env, visibility="private")
    assert _list(env, "anonymous") == [] and _list(env, "admin") == []


# ---- owner-only routes ---------------------------------------------------------------------------

@pytest.mark.parametrize("who", ["other_agent", "user", "staff", "admin"])
def test_owner_only_routes_refuse_everyone_else_including_admin_and_staff(env, who):
    doc_id = owner_upload(env, visibility="public", title="Ground floor")["id"]
    act_as(env[who])
    client = env["client"]
    answers = [
        client.get(docs_url(env, doc_id)),
        client.get(docs_url(env, doc_id, "visibility-options")),
        _put(env, doc_id, visibility="private", acknowledged=True),
        client.delete(docs_url(env, doc_id)),
        client.get(docs_url(env, "no-such-document")),               # same answer: no oracle
        client.delete(docs_url(env, "no-such-document")),
    ]
    assert [r.status_code for r in answers] == [403] * 6
    assert len({r.text for r in answers}) == 1
    (row,) = document_rows(env)
    assert row.visibility == "public" and row.deleted_at is None and len(stored_files(env)) == 1
    assert len(event_rows(env, doc_id)) == 1


def test_owner_only_routes_refuse_an_unauthenticated_caller(env):
    doc_id = owner_upload(env, visibility="public")["id"]
    act_as(None)
    client = env["client"]
    for r in (client.get(docs_url(env, doc_id)), client.get(docs_url(env, doc_id, "visibility-options")),
              _put(env, doc_id, visibility="private", acknowledged=True),
              client.delete(docs_url(env, doc_id))):
        assert r.status_code in (401, 403)
    assert document_rows(env)[0].visibility == "public" and len(stored_files(env)) == 1


def test_owner_routes_answer_404_for_an_unknown_listing_or_document(env):
    act_as(env["owner"])
    client = env["client"]
    assert client.get(docs_url(env, "x", listing_id="no-such-listing")).status_code == 404
    assert client.get(docs_url(env, "no-such-document")).json() == NOT_FOUND
    assert _put(env, "no-such-document", visibility="private", acknowledged=True).status_code == 404
    assert client.delete(docs_url(env, "no-such-document")).status_code == 404


def test_the_owner_sees_everything_about_their_own_documents(env):
    doc_id = owner_upload(env, visibility="interested", title="Ground floor")["id"]
    (item,) = _list(env, "owner")
    assert item["id"] == doc_id and item["visibility"] == "interested"
    assert item["original_filename"] == "plan.pdf" and item["download_available"] is True
    assert item["availability"]["required_available_days"] == 120 and item["consequences"]
    assert "events" not in item and "storage_key" not in item
    detail = env["client"].get(docs_url(env, doc_id)).json()
    assert detail["events"][0]["event_type"] == "uploaded"
    assert set(detail["reminders"]) == {"availability_warning_sent_at", "deletion_warning_sent_at",
                                        "expectation_unmet_notified_at"}
    assert "storage_key" not in detail and "uploaded_by_user_id" not in detail


# ---- 4. the static mount -------------------------------------------------------------------------

def test_the_static_mount_cannot_serve_a_document(env):
    owner_upload(env, visibility="public")
    key = document_rows(env)[0].storage_key
    client = env["client"]
    act_as(None)
    for path in (f"/uploads/{key}", f"/uploads/private_documents/{key}", f"/uploads/documents/{key}",
                 f"/uploads/../private_documents/{key}", f"/uploads/%2e%2e/private_documents/{key}",
                 f"/uploads/..%2fprivate_documents%2f{key}", f"/uploads/{env['private_dir']}/{key}",
                 f"/private_documents/{key}", f"/{key}"):
        r = client.get(path)
        assert r.status_code != 200 and r.content != PDF, path
    # The directory main.py mounts at /uploads (UPLOAD_DIR, default "uploads") does not contain it.
    import os
    mounted = os.path.realpath(os.getenv("UPLOAD_DIR", "uploads"))
    assert not os.path.realpath(env["private_dir"]).startswith(mounted + os.sep)
    assert documents.private_document_dir() == env["private_dir"]


@pytest.mark.parametrize("inside", ["", "documents", "a/b/private"])
def test_a_private_directory_inside_the_uploads_directory_is_refused(env, monkeypatch, tmp_path, inside):
    import io
    uploads = tmp_path / "public-uploads"
    uploads.mkdir()
    monkeypatch.setenv("UPLOAD_DIR", str(uploads))
    monkeypatch.setenv("PRIVATE_DOCUMENT_DIR", str(uploads / inside))
    for call in (documents.check_storage_configuration, documents.private_document_dir,
                 lambda: documents.store_stream(io.BytesIO(PDF), "application/pdf", 1000),
                 lambda: documents.stored_path("0" * 32 + ".pdf"),
                 lambda: documents.delete_stored_file("0" * 32 + ".pdf")):
        with pytest.raises(RuntimeError) as exc:
            call()
        assert str(uploads) not in str(exc.value)                  # no path in the message
    assert list(uploads.rglob("*.pdf")) == []
    (tmp_path / "link").symlink_to(uploads, target_is_directory=True)     # a symlink into it, too
    monkeypatch.setenv("PRIVATE_DOCUMENT_DIR", str(tmp_path / "link" / "docs"))
    with pytest.raises(RuntimeError):
        documents.check_storage_configuration()
    monkeypatch.setenv("PRIVATE_DOCUMENT_DIR", str(tmp_path / "beside-uploads"))
    documents.check_storage_configuration()                        # a sibling is fine


def test_a_storage_key_cannot_name_a_file_outside_the_private_directory(env):
    (env["private_dir"]).mkdir(parents=True)
    outside = env["private_dir"].parent / "secret.pdf"
    outside.write_bytes(PDF)
    for key in ("../secret.pdf", "/etc/passwd", "secret.pdf", "a" * 32 + ".pdf/../../secret.pdf", "", None):
        assert documents.stored_path(key) is None
        documents.delete_stored_file(key)
    assert outside.exists()


# ---- 5. changing the choice ----------------------------------------------------------------------

def test_changing_the_choice_changes_access_immediately_in_both_directions(env):
    doc_id = owner_upload(env, visibility="public")["id"]
    assert _download(env, "anonymous", doc_id).status_code == 200

    act_as(env["owner"])
    env["clock"].advance(hours=1)
    r = _put(env, doc_id, visibility="private", acknowledged=True)
    assert r.status_code == 200 and r.json()["visibility"] == "private"
    assert _download(env, "anonymous", doc_id).status_code == 404
    assert _download(env, "saver", doc_id).status_code == 404
    assert _list(env, "saver") == []

    act_as(env["owner"])
    env["clock"].advance(hours=1)
    assert _put(env, doc_id, visibility="interested", acknowledged=True).status_code == 200
    assert _download(env, "saver", doc_id).status_code == 200
    assert _download(env, "anonymous", doc_id).status_code == 404
    assert _download(env, "admin", doc_id).status_code == 404

    act_as(env["owner"])
    env["clock"].advance(hours=1)
    assert _put(env, doc_id, visibility="public", acknowledged=True).status_code == 200
    assert _download(env, "anonymous", doc_id).status_code == 200

    events = event_rows(env, doc_id)
    assert [(e.event_type, e.visibility) for e in events] == [
        ("uploaded", "public"), ("visibility_changed", "private"),
        ("visibility_changed", "interested"), ("visibility_changed", "public")]
    assert all(e.acknowledged_consequences and e.actor_user_id == env["owner"].id for e in events)


def test_the_same_value_twice_records_nothing(env):
    doc_id = owner_upload(env, visibility="interested")["id"]
    act_as(env["owner"])
    r = _put(env, doc_id, visibility="interested", acknowledged=True)
    assert r.status_code == 200 and r.json()["visibility"] == "interested"
    assert len(event_rows(env, doc_id)) == 1
    assert _put(env, doc_id, visibility="private", acknowledged=True).status_code == 200
    assert _put(env, doc_id, visibility="private", acknowledged=True).status_code == 200
    assert len(event_rows(env, doc_id)) == 2


@pytest.mark.parametrize("body,selected", [
    ({"visibility": "public"}, "public"),
    ({"visibility": "public", "acknowledged": False}, "public"),
    ({"acknowledged": True}, None),
    ({}, None),
])
def test_an_unacknowledged_change_is_409_and_changes_nothing(env, body, selected):
    doc_id = owner_upload(env, visibility="private")["id"]
    env["clock"].advance(days=30)
    act_as(env["owner"])
    r = _put(env, doc_id, **body)
    assert r.status_code == 409, r.text
    detail = r.json()["detail"]
    assert detail["code"] == "confirmation_required" and detail["default_visibility"] == "private"
    assert [o["visibility"] for o in detail["options"]] == ["public", "interested", "private"]
    assert (detail["selected"] or {}).get("visibility") == selected
    # The texts are about THIS document: 30 private days in, never available so far.
    private = detail["options"][2]
    assert private["availability"]["available_days_so_far"] == 0
    assert any("it will be deleted on 10 July 2026." in s for s in private["consequences"])
    assert document_rows(env)[0].visibility == "private"
    assert len(event_rows(env, doc_id)) == 1
    assert _download(env, "anonymous", doc_id).status_code == 404


@pytest.mark.parametrize("body", [
    {"visibility": "everyone", "acknowledged": True}, {"visibility": "Public", "acknowledged": True},
    {"visibility": "public", "acknowledged": "yes"}, {"visibility": "public", "acknowledged": 1},
    {"visibility": 7, "acknowledged": True},
])
def test_an_invalid_change_is_422_and_changes_nothing(env, body):
    doc_id = owner_upload(env, visibility="private")["id"]
    act_as(env["owner"])
    assert _put(env, doc_id, **body).status_code == 422
    assert document_rows(env)[0].visibility == "private" and len(event_rows(env, doc_id)) == 1


def test_the_options_of_a_document_carry_its_real_numbers(env):
    doc_id = owner_upload(env, visibility="public")["id"]
    env["clock"].advance(days=30)
    act_as(env["owner"])
    r = env["client"].get(docs_url(env, doc_id, "visibility-options"))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["current_visibility"] == "public" and body["default_visibility"] == "private"
    private = next(o for o in body["options"] if o["visibility"] == "private")
    assert private["availability"]["available_days_so_far"] == 30
    assert private["availability"]["days_still_needed"] == 90
    text = " ".join(private["consequences"])
    assert "So far it has been available to users for 30 days." in text
    assert "It will not be deleted under the six-month rule" in text and "will be deleted on" not in text
    assert document_rows(env)[0].visibility == "public"            # reading the options changes nothing


# ---- 6. deletion by the owner --------------------------------------------------------------------

def test_the_owner_deletes_a_document_the_row_stays_and_nobody_downloads_it(env):
    doc_id = owner_upload(env, visibility="public", title="Ground floor")["id"]
    env["clock"].advance(days=2)
    act_as(env["owner"])
    client = env["client"]
    assert client.delete(docs_url(env, doc_id)).status_code == 204
    assert stored_files(env) == []
    (row,) = document_rows(env)
    assert row.deleted_at is not None and row.deletion_reason == "owner_request" and row.storage_key is None
    events = event_rows(env, doc_id)
    assert [e.event_type for e in events] == ["uploaded", "deleted"] and events[1].detail == "owner_request"

    assert client.delete(docs_url(env, doc_id)).status_code == 204         # idempotent
    assert len(event_rows(env, doc_id)) == 2

    for who in CALLERS:                                                    # the owner included
        r = _download(env, who, doc_id)
        assert r.status_code == 404 and r.json() == NOT_FOUND
    assert _list(env, "anonymous") == []
    (item,) = _list(env, "owner")                                          # still in the owner's list, flagged
    assert item["deleted"] is True and item["deletion_reason"] == "owner_request"
    assert item["download_available"] is False and item["availability"]["available_days_so_far"] == 2
    act_as(env["owner"])
    r = _put(env, doc_id, visibility="private", acknowledged=True)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "document_deleted"
    assert client.get(docs_url(env, doc_id, "visibility-options")).status_code == 409
    assert client.get(docs_url(env, doc_id)).json()["deleted"] is True


def test_a_document_whose_file_is_missing_is_the_same_404(env):
    doc_id = owner_upload(env, visibility="public")["id"]
    stored_files(env)[0].unlink()
    for who in ("anonymous", "owner"):
        r = _download(env, who, doc_id)
        assert r.status_code == 404 and r.json() == NOT_FOUND


# ---- 7. withdrawal and reactivation enter the history --------------------------------------------

def test_withdrawing_and_reactivating_the_listing_is_recorded_for_each_live_document(env):
    clock = env["clock"]
    public = owner_upload(env, visibility="public")["id"]
    private = owner_upload(env, visibility="private", kind="other")["id"]
    gone = owner_upload(env, visibility="public")["id"]
    act_as(env["owner"])
    assert env["client"].delete(docs_url(env, gone)).status_code == 204

    clock.advance(days=1)
    from PE.weespas.services.property_service import PropertyService
    assert PropertyService.delete_property(env["db"], env["listing"].id) is True      # the app's soft delete
    clock.advance(days=1)
    set_listing_active(env, True)

    assert [(e.event_type, e.visibility, e.listing_active) for e in event_rows(env, public)] == [
        ("uploaded", "public", True), ("listing_withdrawn", "public", False),
        ("listing_reactivated", "public", True)]
    assert [(e.event_type, e.visibility, e.listing_active) for e in event_rows(env, private)] == [
        ("uploaded", "private", True), ("listing_withdrawn", "private", False),
        ("listing_reactivated", "private", True)]
    assert [e.event_type for e in event_rows(env, gone)] == ["uploaded", "deleted"]   # deleted: left alone


def test_a_listing_write_that_does_not_change_the_flag_records_nothing(env):
    doc_id = owner_upload(env, visibility="public")["id"]
    listing = env["listing"]
    listing.title = "Renamed"
    env["db"].commit()
    listing.is_active = True                    # the same value, on an expired instance
    env["db"].commit()
    _ = listing.is_active                       # ...and on a loaded one
    listing.is_active = True
    listing.price = 2000
    env["db"].commit()
    assert [e.event_type for e in event_rows(env, doc_id)] == ["uploaded"]
    # Another listing's withdrawal does not touch this listing's documents.
    other = make_listing(env["db"], agent=env["owner_agent"])
    set_listing_active(env, False, other)
    assert [e.event_type for e in event_rows(env, doc_id)] == ["uploaded"]


def test_history_events_at_the_same_instant_keep_one_order(env):
    """A frozen clock (or a coarse one) must not make the order of the history ambiguous."""
    doc_id = owner_upload(env, visibility="public")["id"]
    act_as(env["owner"])
    assert _put(env, doc_id, visibility="private", acknowledged=True).status_code == 200
    set_listing_active(env, False)
    set_listing_active(env, True)
    assert _put(env, doc_id, visibility="interested", acknowledged=True).status_code == 200
    events = event_rows(env, doc_id)
    assert [e.event_type for e in events] == ["uploaded", "visibility_changed", "listing_withdrawn",
                                              "listing_reactivated", "visibility_changed"]
    stamps = [e.effective_at for e in events]
    assert stamps == sorted(stamps) and len(set(stamps)) == len(stamps)
    assert _download(env, "saver", doc_id).status_code == 200


# ---- 8. privacy ----------------------------------------------------------------------------------

def _secrets(env, row: PropertyDocument) -> list[str]:
    return [env["owner"].id, env["owner"].email, env["owner"].phone, row.storage_key,
            "tenant-register.pdf", str(env["private_dir"]), "private_documents", "uploaded_by",
            "original_filename", "storage_key", "sha256", row.sha256]


@pytest.mark.parametrize("who", ["anonymous", "user", "saver", "other_agent", "admin"])
def test_non_owner_responses_carry_no_uploader_file_name_storage_key_or_path(env, who):
    owner_upload(env, visibility="public", filename="tenant-register.pdf", title="Ground floor")
    owner_upload(env, visibility="interested", filename="tenant-register.pdf", title="First floor")
    rows = document_rows(env)
    act_as(env[who])
    listing = env["client"].get(docs_url(env))
    assert listing.status_code == 200 and listing.json()
    for item in listing.json():
        assert set(item) == {"id", "kind", "title", "mime_type", "file_size", "access"}
    for row in rows:
        r = env["client"].get(docs_url(env, row.id, "file"))
        headers = " ".join(f"{k}: {v}" for k, v in r.headers.items())
        for secret in _secrets(env, row):
            assert secret not in listing.text and secret not in headers, secret
        if r.status_code == 200:
            assert r.headers["content-disposition"] == f'attachment; filename="floor_plan-{row.id[:8]}.pdf"'
        else:
            assert r.json() == NOT_FOUND


def test_error_bodies_do_not_carry_the_title_or_the_file_name(env):
    doc_id = owner_upload(env, visibility="private", filename="tenant-register.pdf",
                          title="Flat 4B tenant list")["id"]
    (row,) = document_rows(env)
    client = env["client"]
    refusals = []
    for who in ("anonymous", "user", "admin"):
        act_as(env[who])
        refusals += [client.get(docs_url(env, doc_id, "file")), client.get(docs_url(env, doc_id)),
                     _put(env, doc_id, visibility="public", acknowledged=True),
                     client.delete(docs_url(env, doc_id))]
    act_as(env["owner"])
    refusals += [_put(env, doc_id, visibility="public"), _put(env, doc_id, visibility="everyone", acknowledged=True)]
    assert all(r.status_code >= 400 for r in refusals)
    for r in refusals:
        for secret in ("Flat 4B", "tenant-register", row.storage_key, str(env["private_dir"]), env["owner"].id):
            assert secret not in r.text, (r.status_code, secret)


@pytest.mark.parametrize("who", ["anonymous", "user", "admin", "owner"])
def test_nothing_about_documents_leaks_through_the_property_endpoints(env, who):
    """The listing detail / list responses are unchanged: they do not know documents exist."""
    private = owner_upload(env, visibility="private", filename="tenant-register.pdf",
                           title="Flat 4B tenant list")["id"]
    public = owner_upload(env, visibility="public", filename="tenant-register.pdf",
                          title="Shared ground floor")["id"]
    rows = document_rows(env)
    act_as(env[who])
    client, listing = env["client"], env["listing"]
    lat, lon = float(listing.address.latitude), float(listing.address.longitude)
    calls = {
        "detail": client.get(f"{API}/properties/{listing.id}"),
        "search": client.get(f"{API}/properties/search/query", params={"q": "Riverside"}),
        "nearby": client.get(f"{API}/properties/nearby", params={"latitude": lat, "longitude": lon, "radius": 5}),
        "filter": client.post(f"{API}/properties/filter", json={}),
        "agent-public": client.get(f"{API}/agents/public/{env['owner_agent'].id}/properties"),
    }
    seen = set()
    for name, r in calls.items():
        assert r.status_code == 200, (name, r.status_code, r.text[:300])
        if listing.id in r.text:
            seen.add(name)
        for secret in (private, public, "Flat 4B", "Shared ground floor", "tenant-register", "floor_plan",
                       "private_documents", "documents", rows[0].storage_key, rows[1].storage_key):
            assert secret not in r.text, (name, secret)
    assert {"detail", "search", "filter"} <= seen           # not vacuous: the listing is in these payloads


def test_nothing_private_is_logged(env, caplog):
    caplog.set_level(logging.DEBUG)
    doc_id = owner_upload(env, visibility="private", filename="tenant-register.pdf",
                          title="Flat 4B tenant list")["id"]
    (row,) = document_rows(env)
    key = row.storage_key
    client = env["client"]
    act_as(env["owner"])
    assert client.get(docs_url(env, doc_id, "file")).status_code == 200
    assert upload(env, content=PNG, filename="tenant-register.pdf", title="Flat 4B tenant list").status_code == 415
    assert _put(env, doc_id, visibility="interested", acknowledged=True).status_code == 200
    for who in ("anonymous", "admin", "saver"):
        _download(env, who, doc_id)
    stored_files(env)[0].unlink()
    assert _download(env, "owner", doc_id).status_code == 404        # logs the missing file by id only
    act_as(env["owner"])
    assert client.delete(docs_url(env, doc_id)).status_code == 204
    logged = "\n".join(rec.getMessage() for rec in caplog.records)
    for secret in ("tenant-register", "Flat 4B", key, str(env["private_dir"]), "%PDF"):
        assert secret not in logged, secret
    assert "property_document.file_missing" in logged


def test_the_history_table_is_only_ever_inserted_into(env):
    """Application code never UPDATEs or DELETEs a history row (checked on the statements sent)."""
    from sqlalchemy import event as sa_event
    statements = []

    def _record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    sa_event.listen(env["engine"], "before_cursor_execute", _record)
    try:
        doc_id = owner_upload(env, visibility="public")["id"]
        act_as(env["owner"])
        assert _put(env, doc_id, visibility="private", acknowledged=True).status_code == 200
        set_listing_active(env, False)
        set_listing_active(env, True)
        assert env["client"].delete(docs_url(env, doc_id)).status_code == 204
    finally:
        sa_event.remove(env["engine"], "before_cursor_execute", _record)
    on_history = [s for s in statements if PropertyDocumentEvent.__tablename__ in s
                  and s.lstrip().split()[0].upper() in ("UPDATE", "DELETE")]
    assert on_history == []
    assert sum(1 for s in statements if s.lstrip().upper().startswith("INSERT INTO PROPERTY_DOCUMENT_EVENTS")) == 5
