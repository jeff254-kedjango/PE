"""The daily floor-plan sweep: reminders and the six-month retention rule
(services/property_document_tasks.run_retention_sweep).

Properties under test:
  1. a floor plan NEVER available to users in the six months after upload is deleted at six
     months — not a second earlier — file gone, row kept with the reason, history written, owner
     told once;
  2. a floor plan that was available, but for less than four months, is NOT deleted: the owner
     is told once and nothing else happens;
  3. a compliant floor plan is left alone;
  4. each warning is sent once, at the right time, and not repeated by a later sweep;
  5. documents of other kinds are never deleted or warned about;
  6. the sweep never changes who can open a document;
  7. a listing whose owner has no account is still handled;
  8. the task is registered, scheduled daily and uses the in-app inbox only.
"""
from datetime import timedelta

import pytest

from PE.weespas.core.celery_app import celery_app
from PE.weespas.core.config import settings
from PE.weespas.models.notification import KIND_PROPERTY_DOCUMENT, Notification
from PE.weespas.models.property_document import PropertyDocument
from PE.weespas.services.property_document_service import add_months
from PE.weespas.services.property_document_tasks import run_retention_sweep

from tests.building_identity_helpers import make_agent, make_listing
from tests.property_document_helpers import (
    SIX_MONTH_END, T0, change_visibility, close_env, document_rows, event_rows, make_document,
    make_env, set_listing_active, stored_files,
)

DAY = timedelta(days=1)
SECOND = timedelta(seconds=1)
# A never-available floor plan uploaded at T0 can still reach four months (120 days) until
# 12 March 2026; the availability warning leads that by 7 days, the deletion warning leads the
# six-month end (10 July 2026) by 30 days.
LAST_CHANCE = SIX_MONTH_END - 120 * DAY
ZERO = {"deleted": 0, "expectation_unmet_notified": 0, "availability_warnings": 0,
        "deletion_warnings": 0, "owner_missing": 0, "no_history": 0, "errors": 0}


@pytest.fixture
def env(monkeypatch, tmp_path):
    ctx = make_env(monkeypatch, tmp_path)
    yield ctx
    close_env(ctx)


def _sweep(env, now, **kwargs) -> dict:
    env["clock"].set(now)
    result = run_retention_sweep(env["db"], now=now, **kwargs)
    env["db"].expire_all()
    return result


def _outcome(result: dict) -> dict:
    return {k: v for k, v in result.items() if k != "examined"}


def _inbox(env, user=None) -> list[Notification]:
    env["db"].expire_all()
    user = user or env["owner"]
    return (env["db"].query(Notification).filter(Notification.user_id == user.id)
            .order_by(Notification.created_at, Notification.id).all())


def _titled(env, fragment: str) -> list[Notification]:
    return [n for n in _inbox(env) if fragment in n.title]


def _all_notifications(env) -> int:
    return env["db"].query(Notification).count()


def _row(env, doc) -> PropertyDocument:
    env["db"].expire_all()
    return env["db"].get(PropertyDocument, doc.id)


# ---- 1. never available: deleted at six months, not before ----------------------------------------

def test_a_never_available_floor_plan_is_not_deleted_one_second_before_six_months(env):
    doc = make_document(env, visibility="private", title="Ground floor")
    result = _sweep(env, SIX_MONTH_END - SECOND)
    assert result["deleted"] == 0
    row = _row(env, doc)
    assert row.deleted_at is None and row.storage_key and len(stored_files(env)) == 1
    assert [e.event_type for e in event_rows(env, doc.id)] == ["uploaded"]


def test_a_never_available_floor_plan_is_deleted_at_six_months_and_the_owner_is_told_once(env):
    doc = make_document(env, visibility="private", title="Ground floor")
    key = doc.storage_key
    result = _sweep(env, SIX_MONTH_END)
    assert result["deleted"] == 1 and result["errors"] == 0

    assert stored_files(env) == [] and not (env["private_dir"] / key).exists()       # the file is gone
    row = _row(env, doc)                                                             # the row is kept
    assert row.deletion_reason == "never_available_6_months" and row.storage_key is None
    assert row.deleted_at.replace(tzinfo=None) == SIX_MONTH_END.replace(tzinfo=None)
    assert row.visibility == "private"                                               # the choice untouched
    events = event_rows(env, doc.id)
    assert [e.event_type for e in events] == ["uploaded", "deleted"]
    assert events[1].detail == "never_available_6_months" and events[1].actor_user_id is None

    deletion_notices = [n for n in _inbox(env) if n.title == "Your floor plan was deleted"]
    assert len(deletion_notices) == 1
    notice = deletion_notices[0]
    assert notice.kind == KIND_PROPERTY_DOCUMENT == "property_document"
    assert ("was deleted because it was not made available to users in the six months after you "
            "uploaded it.") in notice.body
    assert "Ground floor" in notice.body and notice.link == f"/properties/{env['listing'].id}"
    assert key not in notice.body and "plan.pdf" not in notice.body

    before = _all_notifications(env)
    for later in (SIX_MONTH_END, SIX_MONTH_END + DAY, SIX_MONTH_END + 400 * DAY):     # idempotent
        assert _outcome(_sweep(env, later)) == ZERO
    assert _all_notifications(env) == before
    assert len(event_rows(env, doc.id)) == 2


def test_a_floor_plan_public_only_while_the_listing_was_withdrawn_was_never_available(env):
    """What counts is what users could really retrieve: `public` on a withdrawn listing is not."""
    set_listing_active(env, False)
    doc = make_document(env, visibility="public")
    assert _sweep(env, SIX_MONTH_END - SECOND)["deleted"] == 0
    assert _sweep(env, SIX_MONTH_END)["deleted"] == 1
    assert _row(env, doc).deletion_reason == "never_available_6_months" and stored_files(env) == []


def test_a_missing_file_does_not_stop_the_deletion(env):
    doc = make_document(env, visibility="private")
    stored_files(env)[0].unlink()
    assert _sweep(env, SIX_MONTH_END)["deleted"] == 1
    assert _row(env, doc).deleted_at is not None


def test_a_floor_plan_made_available_in_the_last_second_is_not_deleted(env):
    doc = make_document(env, visibility="private")
    change_visibility(env, doc, "interested", SIX_MONTH_END - SECOND)
    assert _sweep(env, SIX_MONTH_END + DAY)["deleted"] == 0
    assert _row(env, doc).deleted_at is None and len(stored_files(env)) == 1


def test_the_deletion_is_decided_on_the_stored_history_not_on_a_stale_read(env):
    """The owner's change landed after the sweep read its batch: the fresh history wins."""
    from PE.weespas.services import property_document_tasks as tasks
    doc = make_document(env, visibility="private")
    stale = event_rows(env, doc.id)                                 # what the batch read
    change_visibility(env, doc, "interested", SIX_MONTH_END - DAY)  # ...then the owner acted
    counts = dict.fromkeys(("deleted", "owner_missing"), 0)
    changed = tasks._process(env["db"], env["db"].get(PropertyDocument, doc.id), stale,
                             env["listing"], env["owner"], SIX_MONTH_END, counts)
    assert changed is False and counts["deleted"] == 0
    assert _row(env, doc).deleted_at is None and len(stored_files(env)) == 1
    assert _all_notifications(env) == 0


def test_a_floor_plan_with_no_history_is_never_deleted(env):
    """Deletion needs evidence: a row whose history is missing is reported, not deleted."""
    from PE.weespas.models.property_document import PropertyDocumentEvent
    doc = make_document(env, visibility="private")
    env["db"].query(PropertyDocumentEvent).delete()            # (simulated loss; the app never does this)
    env["db"].commit()
    result = _sweep(env, SIX_MONTH_END + DAY)
    assert result["deleted"] == 0 and result["no_history"] == 1
    assert _row(env, doc).deleted_at is None and len(stored_files(env)) == 1


# ---- 2. available, but less than four months: reported, kept ---------------------------------------

def test_a_floor_plan_available_for_one_day_is_not_deleted_and_the_owner_is_told_once(env):
    doc = make_document(env, visibility="public", title="Ground floor")
    change_visibility(env, doc, "private", T0 + DAY)
    result = _sweep(env, SIX_MONTH_END)
    assert result["deleted"] == 0 and result["expectation_unmet_notified"] == 1

    row = _row(env, doc)
    assert row.deleted_at is None and row.deletion_reason is None and row.storage_key
    assert row.visibility == "private" and len(stored_files(env)) == 1
    assert row.expectation_unmet_notified_at.replace(tzinfo=None) == SIX_MONTH_END.replace(tzinfo=None)
    assert [e.event_type for e in event_rows(env, doc.id)] == ["uploaded", "visibility_changed"]
    notices = [n for n in _inbox(env) if "less than 4 months" in n.title]
    assert len(notices) == 1
    assert "was available to users for 1 day of the 120 days expected" in notices[0].body
    assert "It has not been deleted." in notices[0].body

    before = _all_notifications(env)
    for later in (SIX_MONTH_END, SIX_MONTH_END + 30 * DAY):
        assert _outcome(_sweep(env, later)) == ZERO
    assert _all_notifications(env) == before
    assert _row(env, doc).deleted_at is None and len(stored_files(env)) == 1


def test_one_second_short_of_four_months_is_reported_not_deleted(env):
    doc = make_document(env, visibility="interested")
    change_visibility(env, doc, "private", add_months(T0, 4) - SECOND)
    result = _sweep(env, SIX_MONTH_END)
    assert (result["deleted"], result["expectation_unmet_notified"]) == (0, 1)
    (notice,) = _titled(env, "less than 4 months")
    assert "119 days of the 120 days expected" in notice.body
    assert _row(env, doc).deleted_at is None


# ---- 3. compliant ----------------------------------------------------------------------------------

@pytest.mark.parametrize("visibility", ["public", "interested"])
def test_a_compliant_floor_plan_gets_nothing(env, visibility):
    doc = make_document(env, visibility=visibility)
    for now in (T0, T0 + 60 * DAY, LAST_CHANCE, SIX_MONTH_END - 30 * DAY, SIX_MONTH_END - SECOND,
                SIX_MONTH_END, SIX_MONTH_END + 90 * DAY):
        assert _outcome(_sweep(env, now)) == ZERO, now
    assert _all_notifications(env) == 0
    row = _row(env, doc)
    assert row.deleted_at is None and row.visibility == visibility and len(stored_files(env)) == 1
    assert (row.availability_warning_sent_at, row.deletion_warning_sent_at,
            row.expectation_unmet_notified_at) == (None, None, None)


def test_four_months_then_private_is_compliant_and_gets_nothing(env):
    doc = make_document(env, visibility="public")
    change_visibility(env, doc, "private", add_months(T0, 4))
    for now in (add_months(T0, 4) + DAY, SIX_MONTH_END - DAY, SIX_MONTH_END, SIX_MONTH_END + DAY):
        assert _outcome(_sweep(env, now)) == ZERO
    assert _all_notifications(env) == 0 and _row(env, doc).deleted_at is None


# ---- 4. the warnings -------------------------------------------------------------------------------

def test_the_availability_warning_is_sent_once_when_four_months_are_about_to_be_out_of_reach(env):
    doc = make_document(env, visibility="private", title="Ground floor")
    lead = timedelta(days=settings.property_document_availability_warning_days)
    assert lead == 7 * DAY
    for early in (T0, T0 + 30 * DAY, LAST_CHANCE - lead - SECOND):
        assert _outcome(_sweep(env, early)) == ZERO
    assert _inbox(env) == []

    at = LAST_CHANCE - lead
    assert _sweep(env, at)["availability_warnings"] == 1
    (warning,) = _inbox(env)
    assert warning.title == "Make your floor plan available to users" and warning.kind == "property_document"
    assert "choose public or interested users only" in warning.body
    assert "Interested users only also counts." in warning.body
    assert "make it available by 12 March 2026" in warning.body                # by when
    assert "it will be deleted on 10 July 2026." in warning.body               # never available: the date
    assert _row(env, doc).availability_warning_sent_at.replace(tzinfo=None) == at.replace(tzinfo=None)

    for again in (at, at + DAY, LAST_CHANCE + DAY, SIX_MONTH_END - 40 * DAY):   # not repeated
        assert _outcome(_sweep(env, again)) == ZERO
    assert len(_inbox(env)) == 1
    assert _row(env, doc).visibility == "private" and _row(env, doc).deleted_at is None


def test_the_deletion_warning_is_sent_once_with_the_exact_date(env):
    doc = make_document(env, visibility="private", title="Ground floor")
    lead = timedelta(days=settings.property_document_deletion_warning_days)
    assert lead == 30 * DAY
    _sweep(env, LAST_CHANCE)                                                     # the availability warning
    assert len(_inbox(env)) == 1
    assert _outcome(_sweep(env, SIX_MONTH_END - lead - SECOND)) == ZERO

    at = SIX_MONTH_END - lead
    assert _sweep(env, at)["deletion_warnings"] == 1
    (warning,) = _titled(env, "will be deleted on")
    assert warning.title == "Your floor plan will be deleted on 10 July 2026"
    assert "it will be deleted on 10 July 2026." in warning.body
    assert "choose public or interested users only" in warning.body
    assert "Interested users only also counts." in warning.body
    assert _row(env, doc).deletion_warning_sent_at.replace(tzinfo=None) == at.replace(tzinfo=None)

    for again in (at, at + DAY, SIX_MONTH_END - SECOND):
        assert _outcome(_sweep(env, again)) == ZERO
    assert len(_inbox(env)) == 2
    assert _row(env, doc).deleted_at is None                                    # a warning deletes nothing

    assert _sweep(env, SIX_MONTH_END)["deleted"] == 1                           # then the rule applies
    assert [n.title for n in _inbox(env)].count("Your floor plan was deleted") == 1
    assert len(_inbox(env)) == 3


def test_acting_on_the_warning_prevents_the_deletion(env):
    doc = make_document(env, visibility="private")
    _sweep(env, SIX_MONTH_END - 30 * DAY)
    change_visibility(env, doc, "interested", SIX_MONTH_END - 29 * DAY)          # the owner's own change
    result = _sweep(env, SIX_MONTH_END)
    assert result["deleted"] == 0 and result["expectation_unmet_notified"] == 1
    (notice,) = _titled(env, "less than 4 months")
    assert "29 days of the 120 days expected" in notice.body and "It has not been deleted." in notice.body
    assert _row(env, doc).deleted_at is None and len(stored_files(env)) == 1


def test_a_previously_available_floor_plan_is_warned_without_a_deletion_threat(env):
    doc = make_document(env, visibility="public")
    change_visibility(env, doc, "private", T0 + 30 * DAY)
    latest_start = SIX_MONTH_END - 90 * DAY                                      # 90 days still needed
    assert _outcome(_sweep(env, latest_start - 7 * DAY - SECOND)) == ZERO
    assert _sweep(env, latest_start - 7 * DAY)["availability_warnings"] == 1
    (warning,) = _inbox(env)
    assert "So far it has been available for 30 days of the 120 days expected." in warning.body
    assert "make it available by 11 April 2026" in warning.body
    assert "delet" not in warning.body.lower()
    for later in (SIX_MONTH_END - 30 * DAY, SIX_MONTH_END - DAY):                # never a deletion warning
        assert _outcome(_sweep(env, later)) == ZERO
    result = _sweep(env, SIX_MONTH_END)
    assert (result["deleted"], result["expectation_unmet_notified"]) == (0, 1)
    assert _row(env, doc).deleted_at is None and _row(env, doc).deletion_warning_sent_at is None


def test_a_floor_plan_that_is_available_now_is_not_warned(env):
    doc = make_document(env, visibility="private")
    change_visibility(env, doc, "public", T0 + DAY)
    for now in (T0 + 2 * DAY, LAST_CHANCE, SIX_MONTH_END - 10 * DAY, SIX_MONTH_END - SECOND):
        assert _outcome(_sweep(env, now)) == ZERO
    assert _inbox(env) == []
    assert _outcome(_sweep(env, SIX_MONTH_END)) == ZERO                          # 180 days ≥ 120: met


def test_a_warning_already_overdue_says_four_months_are_out_of_reach(env):
    doc = make_document(env, visibility="private")
    assert _sweep(env, T0 + 100 * DAY)["availability_warnings"] == 1            # first sweep is late
    (warning,) = _inbox(env)
    assert "It is no longer possible to reach 4 months before 10 July 2026" in warning.body
    assert "choose public or interested users only" in warning.body
    assert "it will be deleted on 10 July 2026." in warning.body
    assert _row(env, doc).deleted_at is None


def test_a_withdrawn_listing_is_told_to_reactivate_not_to_change_the_choice(env):
    doc = make_document(env, visibility="public")
    env["clock"].set(T0 + 10 * DAY)
    set_listing_active(env, False)
    latest_start = SIX_MONTH_END - 110 * DAY
    assert _sweep(env, latest_start - 7 * DAY)["availability_warnings"] == 1
    (warning,) = _inbox(env)
    assert "Reactivate the listing" in warning.body
    assert "choose public or interested users only" not in warning.body and "delet" not in warning.body.lower()
    assert _row(env, doc).visibility == "public"


def test_the_lead_times_are_settings(env, monkeypatch):
    monkeypatch.setattr(settings, "property_document_availability_warning_days", 20)
    monkeypatch.setattr(settings, "property_document_deletion_warning_days", 60)
    make_document(env, visibility="private")
    assert _outcome(_sweep(env, LAST_CHANCE - 20 * DAY - SECOND)) == ZERO
    assert _sweep(env, LAST_CHANCE - 20 * DAY)["availability_warnings"] == 1
    assert _outcome(_sweep(env, SIX_MONTH_END - 60 * DAY - SECOND)) == ZERO
    assert _sweep(env, SIX_MONTH_END - 60 * DAY)["deletion_warnings"] == 1


# ---- 5. other kinds --------------------------------------------------------------------------------

@pytest.mark.parametrize("kind", ["other", "building_plan"])
def test_never_available_documents_of_other_kinds_are_never_deleted_or_warned(env, kind):
    doc = make_document(env, kind=kind, visibility="private")
    for now in (LAST_CHANCE, SIX_MONTH_END - 30 * DAY, SIX_MONTH_END, SIX_MONTH_END + 365 * DAY):
        result = _sweep(env, now)
        assert _outcome(result) == ZERO and result["examined"] == 0
    assert _all_notifications(env) == 0
    row = _row(env, doc)
    assert row.deleted_at is None and row.storage_key and len(stored_files(env)) == 1
    assert (row.availability_warning_sent_at, row.deletion_warning_sent_at,
            row.expectation_unmet_notified_at) == (None, None, None)
    assert [e.event_type for e in event_rows(env, doc.id)] == ["uploaded"]


# ---- 6. the sweep never changes a choice -----------------------------------------------------------

def test_the_sweep_changes_no_visibility(env):
    """Never switched to public / interested to satisfy the expectation — or to anything else."""
    never = make_document(env, visibility="private")
    briefly = make_document(env, visibility="public")
    change_visibility(env, briefly, "private", T0 + DAY)
    fine = make_document(env, visibility="interested")
    other = make_document(env, kind="other", visibility="private")
    before = {d.id: d.visibility for d in document_rows(env)}
    for now in (T0 + DAY, LAST_CHANCE, SIX_MONTH_END - 30 * DAY, SIX_MONTH_END, SIX_MONTH_END + DAY):
        _sweep(env, now)
    assert {d.id: d.visibility for d in document_rows(env)} == before
    assert [e.event_type for e in event_rows(env, other.id)] == ["uploaded"]
    assert [e.event_type for e in event_rows(env, briefly.id)] == ["uploaded", "visibility_changed"]
    assert [e.event_type for e in event_rows(env, fine.id)] == ["uploaded"]
    assert _row(env, never).deleted_at is not None                 # only the never-available floor plan
    assert [d.id for d in document_rows(env) if d.deleted_at is not None] == [never.id]


# ---- 7. an owner without an account ----------------------------------------------------------------

def test_a_document_whose_owner_has_no_account_is_still_handled(env):
    orphan_agent = make_agent(env["db"])                           # an agent no user is linked to
    listing = make_listing(env["db"], agent=orphan_agent)
    unowned = make_listing(env["db"], agent=None)                  # a listing with no agent at all
    docs = [make_document(env, visibility="private", listing=listing),
            make_document(env, visibility="private", listing=unowned)]

    result = _sweep(env, SIX_MONTH_END - 30 * DAY)                 # warnings: nobody to tell
    assert result["deletion_warnings"] == 0 and result["availability_warnings"] == 0
    assert result["owner_missing"] == 4 and result["errors"] == 0
    for doc in docs:                                               # left unsent, so they can still go out
        row = _row(env, doc)
        assert row.deletion_warning_sent_at is None and row.availability_warning_sent_at is None

    result = _sweep(env, SIX_MONTH_END)
    assert result["deleted"] == 2 and result["owner_missing"] == 2 and result["errors"] == 0
    assert _all_notifications(env) == 0 and stored_files(env) == []
    for doc in docs:
        assert _row(env, doc).deletion_reason == "never_available_6_months"


def test_notifications_go_to_the_listing_owners_account_only(env):
    make_document(env, visibility="private")
    _sweep(env, SIX_MONTH_END)
    assert len(_inbox(env)) == 1
    for other in ("other_agent", "user", "saver", "staff", "admin"):
        assert _inbox(env, env[other]) == []


# ---- batches, isolation ----------------------------------------------------------------------------

def test_every_floor_plan_is_reached_in_small_batches(env):
    docs = [make_document(env, visibility="private", uploaded_at=T0 + timedelta(minutes=i)) for i in range(5)]
    docs.append(make_document(env, visibility="private", uploaded_at=T0))        # same instant as the first
    result = _sweep(env, SIX_MONTH_END + DAY, limit=2)
    assert result["examined"] == 6 and result["deleted"] == 6 and result["errors"] == 0
    assert stored_files(env) == [] and all(_row(env, d).deleted_at is not None for d in docs)


def test_one_failing_document_does_not_stop_the_others(env, monkeypatch):
    from PE.weespas.services import property_document_tasks as tasks
    bad = make_document(env, visibility="private", uploaded_at=T0)
    good = make_document(env, visibility="private", uploaded_at=T0 + timedelta(minutes=1))
    bad_key = bad.storage_key
    real = tasks.documents.delete_stored_file

    def _fails_for_one(key):
        if key == bad_key:
            raise OSError("disk fault")
        return real(key)

    monkeypatch.setattr(tasks.documents, "delete_stored_file", _fails_for_one)
    result = _sweep(env, SIX_MONTH_END + DAY)
    assert result["errors"] == 1 and result["deleted"] == 1
    assert _row(env, bad).deleted_at is None and _row(env, bad).storage_key == bad_key
    assert _row(env, good).deleted_at is not None
    monkeypatch.setattr(tasks.documents, "delete_stored_file", real)
    assert _sweep(env, SIX_MONTH_END + 2 * DAY)["deleted"] == 1                  # retried by the next sweep
    assert _row(env, bad).deleted_at is not None


def test_a_deleted_floor_plan_is_not_downloadable_and_is_flagged_in_the_owners_list(env):
    from tests.property_document_helpers import act_as, docs_url
    doc = make_document(env, visibility="private", title="Ground floor")
    _sweep(env, SIX_MONTH_END)
    act_as(env["owner"])
    client = env["client"]
    assert client.get(docs_url(env, doc.id, "file")).json() == {"detail": "Document not found"}
    (item,) = client.get(docs_url(env)).json()
    assert item["deleted"] is True and item["deletion_reason"] == "never_available_6_months"
    assert item["download_available"] is False


# ---- 8. the task -----------------------------------------------------------------------------------

def test_the_sweep_task_is_registered_named_and_scheduled_daily():
    from celery.schedules import crontab
    from PE.weespas.services.property_document_tasks import retention_sweep
    celery_app.loader.import_default_modules()
    assert retention_sweep.name == "documents.retention_sweep"
    assert retention_sweep.name in celery_app.tasks
    assert "PE.weespas.services.property_document_tasks" in celery_app.conf.include
    entries = [e for e in celery_app.conf.beat_schedule.values() if e["task"] == "documents.retention_sweep"]
    assert len(entries) == 1
    assert entries[0]["schedule"] == crontab(hour=3, minute=40)                  # once a day
    route = celery_app.amqp.router.route({}, retention_sweep.name)
    assert str(route["queue"].name) == "default"


def test_the_task_body_runs_the_sweep_on_its_own_session(env, monkeypatch):
    from PE.weespas.services import property_document_tasks as tasks
    doc = make_document(env, visibility="private")
    env["clock"].set(SIX_MONTH_END)

    class _Session:
        """The test's session, not closed by the task."""
        def __getattr__(self, name):
            return getattr(env["db"], name)

        def close(self):
            pass

    monkeypatch.setattr(tasks, "SessionLocal", lambda: _Session())
    result = tasks.retention_sweep()
    assert result["deleted"] == 1 and _row(env, doc).deleted_at is not None


def test_the_notification_kind_fits_the_inbox_columns():
    assert len(KIND_PROPERTY_DOCUMENT) <= 32
