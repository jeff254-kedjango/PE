"""Uploading a property document — POST /api/v1/properties/{id}/documents — and the texts shown
before a choice (GET …/documents/visibility-options).

Load-bearing properties under test:
  1. The owner uploads with an acknowledged choice (each of the three) → 201; the file is in the
     private directory (0600 in a 0700 directory), the history starts with `uploaded`.
  2. Nothing is automatically public and nothing is silently decided: without `visibility` or
     without `acknowledged`, the answer is 409 `confirmation_required` — the three choices
     explained, `private` offered — and NOTHING is stored (no row, no file).
  3. Only PDF / PNG / JPEG / WebP whose first bytes match the declared type (415); the size bound
     is enforced while streaming and leaves no partial file (413); a per-listing limit (409).
  4. Only the listing's owning agent: another agent, an ordinary user, staff, an ADMIN (no
     bypass) and an unauthenticated caller are refused, and nothing is stored.
  5. No error body repeats the file's name or the document's title.
"""
import hashlib
import stat

import pytest

from PE.weespas.core.config import settings

from tests.property_document_helpers import (
    JPEG, PDF, PNG, REQUIRED_DAYS, SIX_MONTH_END, T0, WEBP, act_as, close_env, docs_url,
    document_rows, event_rows, make_env, owner_upload, stored_files, upload,
)


@pytest.fixture
def env(monkeypatch, tmp_path):
    ctx = make_env(monkeypatch, tmp_path)
    yield ctx
    close_env(ctx)


def _nothing_stored(env) -> bool:
    return document_rows(env) == [] and stored_files(env) == []


# ---- 1. the owner uploads -----------------------------------------------------------------------

@pytest.mark.parametrize("visibility", ["public", "interested", "private"])
def test_owner_uploads_a_floor_plan_with_an_acknowledged_choice(env, visibility):
    act_as(env["owner"])
    r = upload(env, visibility=visibility, title="Ground floor")
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["visibility"] == visibility and body["kind"] == "floor_plan"
    assert body["title"] == "Ground floor" and body["original_filename"] == "plan.pdf"
    assert body["file_size"] == len(PDF) and body["sha256"] == hashlib.sha256(PDF).hexdigest()
    assert body["uploaded_at"] == T0.isoformat() and body["deleted"] is False
    assert body["availability"]["six_month_end"] == SIX_MONTH_END.isoformat()
    assert body["availability"]["required_available_days"] == REQUIRED_DAYS
    assert body["consequences"] and "storage_key" not in body
    assert r.headers["cache-control"] == "no-store"

    (row,) = document_rows(env)
    assert row.id == body["id"] and row.visibility == visibility
    assert row.property_id == env["listing"].id and row.uploaded_by_user_id == env["owner"].id
    (stored,) = stored_files(env)
    assert stored.name == row.storage_key and stored.read_bytes() == PDF
    assert stat.S_IMODE(stored.stat().st_mode) == 0o600
    assert stat.S_IMODE(env["private_dir"].stat().st_mode) == 0o700

    (event,) = event_rows(env, row.id)
    assert (event.event_type, event.visibility, event.listing_active) == ("uploaded", visibility, True)
    assert event.acknowledged_consequences is True and event.actor_user_id == env["owner"].id
    assert event.effective_at.replace(tzinfo=None) == row.uploaded_at.replace(tzinfo=None) == T0.replace(tzinfo=None)


@pytest.mark.parametrize("content,content_type,filename,ext", [
    (PDF, "application/pdf", "a.pdf", "pdf"), (PNG, "image/png", "a.png", "png"),
    (JPEG, "image/jpeg", "a.jpeg", "jpg"), (WEBP, "image/webp", "a.webp", "webp"),
])
def test_each_allowed_type_is_stored_under_a_generated_name(env, content, content_type, filename, ext):
    body = owner_upload(env, kind="other", content=content, content_type=content_type, filename=filename)
    assert body["mime_type"] == content_type and body["availability"] is None
    (stored,) = stored_files(env)
    assert stored.suffix == f".{ext}" and len(stored.stem) == 32 and stored.read_bytes() == content


def test_the_upload_records_whether_the_listing_was_active(env):
    env["listing"].is_active = False
    env["db"].commit()
    body = owner_upload(env, visibility="public")
    (event,) = event_rows(env, body["id"])
    assert event.listing_active is False
    assert any("not active" in s for s in body["consequences"])


def test_the_file_name_kept_for_the_owner_is_a_base_name(env):
    body = owner_upload(env, filename="C:\\Users\\landlord\\Desktop\\plan.pdf")
    assert body["original_filename"] == "plan.pdf"


# ---- 2. nothing without the owner's confirmed choice ---------------------------------------------

@pytest.mark.parametrize("visibility,acknowledged,selected", [
    (None, None, None),                 # no choice at all
    (None, True, None),                 # "confirmed" nothing
    ("public", None, "public"),         # chose, did not confirm
    ("public", False, "public"),
    ("interested", False, "interested"),
    ("private", None, "private"),       # even the offered default is not applied unconfirmed
])
def test_no_choice_or_no_acknowledgement_is_409_and_nothing_is_stored(env, visibility, acknowledged, selected):
    act_as(env["owner"])
    r = upload(env, visibility=visibility, acknowledged=acknowledged, title="Ground floor")
    assert r.status_code == 409, r.text
    detail = r.json()["detail"]
    assert detail["code"] == "confirmation_required"
    assert detail["default_visibility"] == "private"
    assert [o["visibility"] for o in detail["options"]] == ["public", "interested", "private"]
    for option in detail["options"]:
        assert option["who_can_see"] and option["consequences"]
        assert option["availability"]["six_month_end"] == SIX_MONTH_END.isoformat()
    private = detail["options"][2]
    assert any("it will be deleted on 10 July 2026." in s for s in private["consequences"])
    if selected is None:
        assert detail["selected"] is None
    else:
        assert detail["selected"] == next(o for o in detail["options"] if o["visibility"] == selected)
    assert _nothing_stored(env)


def test_the_confirmation_answer_for_another_kind_has_no_deletion_sentence(env):
    act_as(env["owner"])
    r = upload(env, visibility=None, acknowledged=None, kind="other")
    assert r.status_code == 409
    for option in r.json()["detail"]["options"]:
        assert "delet" not in " ".join(option["consequences"]).lower() and option["availability"] is None
    assert _nothing_stored(env)


@pytest.mark.parametrize("field,value", [("visibility", "everyone"), ("visibility", "PUBLIC"),
                                         ("kind", "selfie")])
def test_an_invalid_choice_or_kind_is_422_and_nothing_is_stored(env, field, value):
    act_as(env["owner"])
    r = upload(env, **{field: value})
    assert r.status_code == 422, r.text
    assert _nothing_stored(env)


def test_a_missing_kind_or_file_is_422(env):
    act_as(env["owner"])
    r = env["client"].post(docs_url(env), data={"visibility": "private", "acknowledged": "true"},
                           files={"file": ("plan.pdf", PDF, "application/pdf")})
    assert r.status_code == 422
    r = env["client"].post(docs_url(env), data={"kind": "floor_plan", "visibility": "private",
                                                "acknowledged": "true"})
    assert r.status_code == 422
    assert _nothing_stored(env)


def test_the_options_route_explains_the_three_choices_before_any_upload(env):
    act_as(env["owner"])
    r = env["client"].get(docs_url(env, "visibility-options"), params={"kind": "floor_plan"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["default_visibility"] == "private" and body["kind"] == "floor_plan"
    assert [o["visibility"] for o in body["options"]] == ["public", "interested", "private"]
    assert body["options"][1]["counts_towards_availability"] is True
    assert "It is not public." in body["options"][1]["who_can_see"]
    assert body["options"][2]["availability"]["deletion_date_if_never_available"] == SIX_MONTH_END.isoformat()
    assert r.headers["cache-control"] == "no-store"
    other = env["client"].get(docs_url(env, "visibility-options"), params={"kind": "other"}).json()
    assert all(o["availability"] is None for o in other["options"])
    assert env["client"].get(docs_url(env, "visibility-options"), params={"kind": "x"}).status_code == 422
    assert env["client"].get(docs_url(env, "visibility-options")).status_code == 422
    assert _nothing_stored(env)


# ---- 3. what may be uploaded ---------------------------------------------------------------------

@pytest.mark.parametrize("content,content_type,filename", [
    (b"GIF89a....", "image/gif", "plan.gif"),                 # a type that is not allowed
    (b"<html>", "text/html", "plan.html"),
    (PDF, "application/octet-stream", "plan.pdf"),            # undeclared
    (PNG, "application/pdf", "plan.pdf"),                     # declared PDF, bytes say PNG
    (b"MZ\x90\x00 not a pdf", "application/pdf", "plan.pdf"),
    (PDF, "image/png", "plan.png"),
    (b"RIFF\x10\x00\x00\x00WAVEfmt ", "image/webp", "plan.webp"),
    (b"", "application/pdf", "plan.pdf"),                     # empty
])
def test_a_wrong_type_or_mismatching_content_is_415_and_nothing_is_stored(env, content, content_type, filename):
    act_as(env["owner"])
    r = upload(env, content=content, content_type=content_type, filename=filename)
    assert r.status_code == 415, r.text
    assert _nothing_stored(env)


def test_too_large_is_413_and_leaves_no_partial_file(env, monkeypatch):
    monkeypatch.setattr(settings, "property_document_max_bytes", 16)
    act_as(env["owner"])
    r = upload(env, content=PDF + b"x" * 64)
    assert r.status_code == 413, r.text
    assert _nothing_stored(env)
    r = upload(env, content=b"%PDF-1.4\n" + b"x" * 7)        # exactly the bound
    assert r.status_code == 201, r.text


def test_the_default_size_bound_is_20_mb_and_30_documents_per_listing():
    assert settings.property_document_max_bytes == 20 * 1024 * 1024
    assert settings.property_document_max_per_listing == 30
    assert settings.property_document_availability_warning_days == 7
    assert settings.property_document_deletion_warning_days == 30


def test_the_per_listing_limit_counts_only_documents_that_are_not_deleted(env, monkeypatch):
    monkeypatch.setattr(settings, "property_document_max_per_listing", 1)
    first = owner_upload(env, visibility="private")
    r = upload(env, visibility="private")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "document_limit_reached"
    assert len(document_rows(env)) == 1 and len(stored_files(env)) == 1
    assert env["client"].delete(docs_url(env, first["id"])).status_code == 204
    assert upload(env, visibility="private").status_code == 201


def test_a_title_longer_than_the_column_is_422(env):
    act_as(env["owner"])
    assert upload(env, title="x" * 161).status_code == 422
    assert _nothing_stored(env)
    assert upload(env, title="x" * 160).status_code == 201


# ---- 4. only the owner ---------------------------------------------------------------------------

@pytest.mark.parametrize("who", ["other_agent", "user", "staff", "admin"])
def test_nobody_but_the_owner_uploads_and_nothing_is_stored(env, who):
    act_as(env[who])
    r = upload(env, visibility="public")
    assert r.status_code == 403, r.text
    r = upload(env, visibility=None, acknowledged=None)       # not even the consequence texts
    assert r.status_code == 403 and "confirmation_required" not in r.text
    r = env["client"].get(docs_url(env, "visibility-options"), params={"kind": "floor_plan"})
    assert r.status_code == 403
    assert _nothing_stored(env)


def test_an_unauthenticated_upload_is_refused_and_nothing_is_stored(env):
    act_as(None)
    r = upload(env, visibility="public")
    assert r.status_code in (401, 403), r.text
    r = env["client"].post(docs_url(env), data={"kind": "floor_plan", "visibility": "public",
                                                "acknowledged": "true"},
                           files={"file": ("plan.pdf", PDF, "application/pdf")},
                           headers={"Authorization": "Bearer not-a-token"})
    assert r.status_code == 401
    r = env["client"].get(docs_url(env, "visibility-options"), params={"kind": "floor_plan"})
    assert r.status_code in (401, 403)
    assert _nothing_stored(env)


def test_refusals_mirror_the_building_identity_route(env):
    """404 for an unknown listing, 403 (the same body) for a listing that is not the caller's."""
    client, lid = env["client"], env["listing"].id
    act_as(env["other_agent"])
    theirs = client.get(f"/api/v1/properties/{lid}/building-identity")
    ours = upload(env, visibility="public")
    assert theirs.status_code == ours.status_code == 403 and theirs.json() == ours.json()
    unknown_theirs = client.get("/api/v1/properties/no-such-listing/building-identity")
    unknown_ours = upload(env, visibility="public", listing_id="no-such-listing")
    assert unknown_theirs.status_code == unknown_ours.status_code == 404
    assert unknown_theirs.json() == unknown_ours.json()
    assert _nothing_stored(env)


def test_an_admin_who_is_the_owning_agent_uploads_as_the_owner(env):
    from PE.weespas.models.user import UserRole
    env["owner"].role = UserRole.ADMIN
    env["db"].commit()
    act_as(env["owner"])
    assert upload(env, visibility="private").status_code == 201


# ---- 5. error bodies -----------------------------------------------------------------------------

def test_error_bodies_do_not_repeat_the_file_name_or_the_title(env, monkeypatch):
    name, title = "tenant-register-jane-doe.pdf", "Flat 4B tenant list"
    act_as(env["owner"])
    refusals = [
        upload(env, visibility=None, acknowledged=None, filename=name, title=title),            # 409
        upload(env, visibility="everyone", filename=name, title=title),                         # 422
        upload(env, content=PNG, filename=name, title=title),                                   # 415
        upload(env, content=b"GIF89a", content_type="image/gif", filename=name, title=title),   # 415
    ]
    monkeypatch.setattr(settings, "property_document_max_bytes", 4)
    refusals.append(upload(env, filename=name, title=title))                                     # 413
    act_as(env["admin"])
    refusals.append(upload(env, filename=name, title=title))                                     # 403
    assert [r.status_code for r in refusals] == [409, 422, 415, 415, 413, 403]
    for r in refusals:
        assert name not in r.text and "jane" not in r.text and title not in r.text, r.status_code
        assert str(env["private_dir"]) not in r.text
    assert _nothing_stored(env)
