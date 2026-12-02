"""How long a floor plan has really been available to users, and what the owner is told.

A floor plan should be available to users for at least four months within the six months that
start at its upload. `public` and `interested` both count, `private` does not, and time only
counts while users could really retrieve the document. Properties under test:

  1. the owner's own examples of what does and does not meet the expectation;
  2. what does not count: private time, time while the listing is withdrawn, time after the six
     months, time after the owner deleted the document — and the `visibility` column on its own;
  3. the calendar arithmetic (month ends);
  4. the consequence texts of every choice and situation (services.describe_choice), with the
     computed dates and numbers;
  5. through the routes: what counts is what users can really download.
"""
from datetime import datetime, timedelta

import pytest

from PE.weespas.models.property_document import (
    EVENT_DELETED, EVENT_LISTING_REACTIVATED, EVENT_LISTING_WITHDRAWN, EVENT_UPLOADED,
    EVENT_VISIBILITY_CHANGED, PropertyDocument, PropertyDocumentEvent,
)
from PE.weespas.services import property_document_service as documents
from PE.weespas.services.property_document_service import add_months, availability, describe_choice

from tests.property_document_helpers import (
    REQUIRED_DAYS, SIX_MONTH_END, T0, UTC, act_as, close_env, docs_url, make_env, owner_upload,
    set_listing_active,
)

DAY = timedelta(days=1)


def _doc(visibility="private", kind="floor_plan", uploaded_at=T0, deleted_at=None):
    return PropertyDocument(id="d1", property_id="p1", kind=kind, mime_type="application/pdf",
                            file_size=1, sha256="0" * 64, visibility=visibility,
                            uploaded_at=uploaded_at, deleted_at=deleted_at)


def _ev(at, visibility, active=True, event_type=EVENT_VISIBILITY_CHANGED):
    return PropertyDocumentEvent(document_id="d1", event_type=event_type, visibility=visibility,
                                 listing_active=active, effective_at=at)


def _history(*steps):
    """[(at, visibility)] → events; the first is the upload."""
    return [_ev(at, vis, event_type=EVENT_UPLOADED if i == 0 else EVENT_VISIBILITY_CHANGED)
            for i, (at, vis) in enumerate(steps)]


# ---- 1. the owner's examples ---------------------------------------------------------------------

def test_the_window_and_the_requirement_of_the_reference_upload():
    assert documents.six_month_end(T0) == SIX_MONTH_END
    assert documents.required_available(T0) == timedelta(days=REQUIRED_DAYS)


@pytest.mark.parametrize("visibility", ["public", "interested"])
def test_four_months_public_or_interested_meets_the_expectation(visibility):
    events = _history((T0, visibility), (add_months(T0, 4), "private"))
    av = availability(_doc(), events, SIX_MONTH_END)
    assert av["expectation_met"] and av["ever_available"]
    assert av["available_days"] == REQUIRED_DAYS == av["required_available_days"]


def test_two_months_public_plus_two_months_interested_meets_the_expectation():
    events = _history((T0, "public"), (add_months(T0, 2), "interested"), (add_months(T0, 4), "private"))
    av = availability(_doc(), events, SIX_MONTH_END)
    assert av["expectation_met"] and av["available_days"] == REQUIRED_DAYS


def test_private_for_all_six_months_is_zero_and_never_available():
    av = availability(_doc(), _history((T0, "private")), SIX_MONTH_END)
    assert av["available_seconds"] == 0 and av["available_days"] == 0
    assert not av["ever_available"] and not av["expectation_met"]
    assert not av["expectation_still_reachable"] and av["window_closed"]


def test_private_two_months_then_interested_four_months_meets_the_expectation():
    start = add_months(T0, 2)
    av = availability(_doc(), _history((T0, "private"), (start, "interested")), SIX_MONTH_END)
    assert av["expectation_met"]
    # Exactly the last four months are counted, none of the private two.
    assert av["available_seconds"] == (SIX_MONTH_END - start).total_seconds()


def test_one_second_short_of_four_months_does_not_meet_it():
    events = _history((T0, "public"), (add_months(T0, 4) - timedelta(seconds=1), "private"))
    av = availability(_doc(), events, SIX_MONTH_END)
    assert not av["expectation_met"] and av["ever_available"]
    assert av["available_days"] == REQUIRED_DAYS - 1


# ---- 2. what does not count ----------------------------------------------------------------------

def test_time_while_the_listing_is_withdrawn_does_not_count():
    events = [
        _ev(T0, "public", event_type=EVENT_UPLOADED),
        _ev(T0 + 30 * DAY, "public", active=False, event_type=EVENT_LISTING_WITHDRAWN),
        _ev(T0 + 60 * DAY, "public", active=True, event_type=EVENT_LISTING_REACTIVATED),
    ]
    av = availability(_doc("public"), events, T0 + 90 * DAY)
    assert av["available_days"] == 60                       # 30 before + 30 after; not the 30 withdrawn
    during = availability(_doc("public"), events[:2], T0 + 45 * DAY)
    assert during["available_days"] == 30 and not during["currently_available"]


def test_a_document_uploaded_to_a_withdrawn_listing_is_not_available():
    events = [_ev(T0, "public", active=False, event_type=EVENT_UPLOADED)]
    av = availability(_doc("public"), events, SIX_MONTH_END)
    assert av["available_seconds"] == 0 and not av["ever_available"]


def test_time_after_the_six_months_does_not_count():
    av = availability(_doc("public"), _history((T0, "public")), SIX_MONTH_END + 100 * DAY)
    assert av["available_seconds"] == (SIX_MONTH_END - T0).total_seconds()
    assert av["window_closed"] and av["expectation_met"]
    late = _history((T0, "private"), (SIX_MONTH_END + DAY, "public"))
    av = availability(_doc("public"), late, SIX_MONTH_END + 100 * DAY)
    assert av["available_seconds"] == 0 and not av["ever_available"]


def test_a_document_deleted_by_the_owner_stops_counting():
    deleted_at = T0 + 10 * DAY
    events = [_ev(T0, "public", event_type=EVENT_UPLOADED),
              _ev(deleted_at, "public", event_type=EVENT_DELETED)]
    av = availability(_doc("public", deleted_at=deleted_at), events, T0 + 50 * DAY)
    assert av["available_days"] == 10
    assert not av["expectation_still_reachable"] and not av["currently_available"]


def test_the_visibility_column_alone_is_never_trusted():
    """The numbers come from the history: a row that merely SAYS public has earned nothing."""
    av = availability(_doc("public"), _history((T0, "private")), SIX_MONTH_END)
    assert av["available_seconds"] == 0 and not av["ever_available"]


def test_still_reachable_until_exactly_four_months_before_the_end():
    last_chance = SIX_MONTH_END - timedelta(days=REQUIRED_DAYS)
    history = _history((T0, "private"))
    assert availability(_doc(), history, last_chance)["expectation_still_reachable"]
    assert not availability(_doc(), history, last_chance + timedelta(seconds=1))["expectation_still_reachable"]


def test_a_naive_timestamp_from_sqlite_is_read_as_utc():
    naive = T0.replace(tzinfo=None)
    events = [_ev(naive, "public", event_type=EVENT_UPLOADED)]
    av = availability(_doc("public", uploaded_at=naive), events, T0 + 3 * DAY)
    assert av["available_days"] == 3 and av["six_month_end"] == SIX_MONTH_END


# ---- 3. the calendar -----------------------------------------------------------------------------

def test_add_months_clamps_to_the_end_of_the_month():
    assert add_months(datetime(2026, 8, 31, 12, tzinfo=UTC), 6) == datetime(2027, 2, 28, 12, tzinfo=UTC)
    assert add_months(datetime(2027, 8, 31, 12, tzinfo=UTC), 6) == datetime(2028, 2, 29, 12, tzinfo=UTC)
    assert add_months(datetime(2026, 10, 31, tzinfo=UTC), 4) == datetime(2027, 2, 28, tzinfo=UTC)
    assert add_months(datetime(2026, 11, 15, tzinfo=UTC), 2) == datetime(2027, 1, 15, tzinfo=UTC)
    assert add_months(datetime(2026, 12, 2, tzinfo=UTC), 0) == datetime(2026, 12, 2, tzinfo=UTC)


def test_four_months_is_the_length_of_the_first_four_calendar_months():
    assert documents.required_available(datetime(2026, 1, 10, tzinfo=UTC)).days == 120   # Jan–May
    assert documents.required_available(datetime(2026, 3, 1, tzinfo=UTC)).days == 122    # Mar–Jul
    assert documents.required_available(datetime(2026, 5, 1, tzinfo=UTC)).days == 123    # May–Sep


# ---- 4. the consequence texts --------------------------------------------------------------------

def _text(choice) -> str:
    return " ".join(choice["consequences"])


def test_public_says_anyone_can_open_it_and_that_it_counts():
    c = describe_choice(None, "floor_plan", "public", T0)
    assert c["visibility"] == "public" and c["counts_towards_availability"] is True
    assert c["who_can_see"] == "Anyone using Weespas can open this document."
    assert "Anyone using Weespas can open this document." in c["consequences"]
    assert "This counts as making the document available to users." in c["consequences"]
    assert "will be deleted" not in _text(c)


def test_interested_says_it_is_not_public_and_that_it_counts():
    c = describe_choice(None, "floor_plan", "interested", T0)
    assert c["counts_towards_availability"] is True
    assert "It is not public." in c["who_can_see"]
    assert "they saved it or unlocked its location" in c["who_can_see"]
    assert "This counts as making the document available to users." in c["consequences"]
    assert "will be deleted" not in _text(c)


def test_private_with_no_prior_availability_names_the_exact_deletion_date():
    c = describe_choice(None, "floor_plan", "private", T0)
    assert c["counts_towards_availability"] is False
    assert "Only you can open this document. Other users cannot see it." in c["consequences"]
    assert "Time spent private does not count as making the document available to users." in c["consequences"]
    assert ("If this floor plan is never made available to users, it will be deleted on 10 July 2026."
            in c["consequences"])
    assert "You can choose interested users only instead of public and it still counts." in c["consequences"]
    block = c["availability"]
    assert block["uploaded_at"] == T0.isoformat()
    assert block["six_month_end"] == SIX_MONTH_END.isoformat() == block["deletion_date_if_never_available"]
    assert block["required_available_days"] == REQUIRED_DAYS == block["days_still_needed"]
    assert block["available_days_so_far"] == 0
    assert block["never_available_so_far"] is True and block["expectation_still_reachable"] is True


@pytest.mark.parametrize("visibility", ["public", "interested", "private"])
def test_every_floor_plan_choice_states_the_four_in_six_months_rule(visibility):
    c = describe_choice(None, "floor_plan", visibility, T0)
    assert ("A floor plan should be available to users for at least 4 months during the 6 months "
            "after you upload it. Public and interested-users-only both count.") in c["consequences"]
    assert c["availability"] is not None


@pytest.mark.parametrize("kind", ["building_plan", "other"])
@pytest.mark.parametrize("visibility", ["public", "interested", "private"])
def test_other_kinds_carry_no_deletion_sentence(kind, visibility):
    c = describe_choice(None, kind, visibility, T0)
    assert "delet" not in _text(c).lower() and "4 months" not in _text(c)
    assert c["availability"] is None
    assert c["who_can_see"] in c["consequences"]
    existing = _doc("private", kind=kind)
    later = describe_choice(existing, kind, visibility, SIX_MONTH_END + DAY, events=_history((T0, "private")))
    assert "delet" not in _text(later).lower() and later["availability"] is None


def test_a_previously_available_floor_plan_made_private_is_told_it_will_not_be_deleted():
    doc, history = _doc("public"), _history((T0, "public"))
    c = describe_choice(doc, "floor_plan", "private", T0 + 30 * DAY, events=history)
    text = _text(c)
    assert "So far it has been available to users for 30 days." in text
    assert "It needs 90 days more before 10 July 2026." in text
    assert ("It will not be deleted under the six-month rule, because it has already been "
            "available to users.") in c["consequences"]
    assert "will be deleted on" not in text
    block = c["availability"]
    assert (block["available_days_so_far"], block["days_still_needed"]) == (30, 90)
    assert block["never_available_so_far"] is False and block["deletion_date_if_never_available"] is None


def test_keeping_it_available_states_the_numbers_without_a_deletion_threat():
    c = describe_choice(_doc("public"), "floor_plan", "interested", T0 + 30 * DAY,
                        events=_history((T0, "public")))
    assert "So far it has been available to users for 30 days. It needs 90 days more before 10 July 2026." in _text(c)
    assert "delet" not in _text(c).lower()


def test_four_months_no_longer_reachable_is_said_plainly():
    now = T0 + 100 * DAY                                   # 81 days left; 120 are needed
    history = _history((T0, "private"))
    public = describe_choice(_doc(), "floor_plan", "public", now, events=history)
    assert "It is no longer possible to reach 4 months of availability before 10 July 2026" in _text(public)
    assert public["availability"]["expectation_still_reachable"] is False
    assert "will be deleted" not in _text(public)          # choosing public makes it available
    private = describe_choice(_doc(), "floor_plan", "private", now, events=history)
    assert "It is no longer possible to reach 4 months" in _text(private)
    assert "it will be deleted on 10 July 2026." in _text(private)


def test_an_expectation_already_met_is_stated_and_private_is_then_safe():
    history = _history((T0, "public"))
    c = describe_choice(_doc("public"), "floor_plan", "private", add_months(T0, 4) + DAY, events=history)
    assert "This floor plan has already been available to users for the expected 4 months." in c["consequences"]
    assert "will be deleted on" not in _text(c) and "It will not be deleted" in _text(c)
    assert c["availability"]["days_still_needed"] == 0 and c["availability"]["expectation_met"] is True


def test_a_choice_that_counts_on_a_withdrawn_listing_is_explained_honestly():
    c = describe_choice(None, "floor_plan", "public", T0, listing_active=False)
    assert "Your listing is not active at the moment" in _text(c)
    assert "it will be deleted on 10 July 2026." in _text(c)
    assert "instead of public" not in _text(c)             # the choice already is public


def test_the_texts_use_plain_words_only():
    jargon = ("visibility", "enum", "retention", "acknowledg", "null", "true", "false", "uuid", "utc")
    for kind in ("floor_plan", "other"):
        for visibility in ("public", "interested", "private"):
            for sentence in describe_choice(None, kind, visibility, T0)["consequences"]:
                assert not any(word in sentence.lower() for word in jargon), sentence
                assert sentence.endswith(".")


# ---- 5. through the routes: what counts is what users can really download ------------------------

@pytest.fixture
def env(monkeypatch, tmp_path):
    ctx = make_env(monkeypatch, tmp_path)
    yield ctx
    close_env(ctx)


def _available_days(env, doc_id) -> int:
    act_as(env["owner"])
    r = env["client"].get(docs_url(env, doc_id))
    assert r.status_code == 200, r.text
    return r.json()["availability"]["available_days_so_far"]


def _download_status(env, who, doc_id) -> int:
    act_as(env[who])
    return env["client"].get(docs_url(env, doc_id, "file")).status_code


def test_only_time_users_could_really_download_the_document_counts(env):
    clock = env["clock"]
    doc_id = owner_upload(env, visibility="interested")["id"]
    assert _download_status(env, "saver", doc_id) == 200

    clock.advance(days=10)
    set_listing_active(env, False)                         # withdrawn: nobody but the owner gets it
    clock.advance(days=20)
    assert _download_status(env, "saver", doc_id) == 404
    assert _available_days(env, doc_id) == 10              # the 20 withdrawn days earned nothing

    set_listing_active(env, True)
    clock.advance(days=5)
    assert _download_status(env, "saver", doc_id) == 200
    assert _available_days(env, doc_id) == 15

    act_as(env["owner"])                                   # private again: the count stops
    r = env["client"].put(docs_url(env, doc_id, "visibility"),
                          json={"visibility": "private", "acknowledged": True})
    assert r.status_code == 200, r.text
    clock.advance(days=40)
    assert _download_status(env, "saver", doc_id) == 404
    assert _available_days(env, doc_id) == 15


def test_the_owner_view_reports_the_history_behind_the_numbers(env):
    clock = env["clock"]
    doc_id = owner_upload(env, visibility="public")["id"]
    clock.advance(days=3)
    set_listing_active(env, False)
    clock.advance(days=3)
    set_listing_active(env, True)
    act_as(env["owner"])
    body = env["client"].get(docs_url(env, doc_id)).json()
    assert [(e["event_type"], e["visibility"], e["listing_active"]) for e in body["events"]] == [
        ("uploaded", "public", True), ("listing_withdrawn", "public", False),
        ("listing_reactivated", "public", True)]
    assert body["events"][0]["acknowledged_consequences"] is True
    assert body["events"][0]["effective_at"] == T0.isoformat() == body["uploaded_at"]
    assert body["availability"]["available_days_so_far"] == 3
