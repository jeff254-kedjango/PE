"""M9 / WP-C9 — opening hours (F-18): "open now" and "next change", timezone-aware, per branch.

Contract: docs/commerce/shop-operations.md §4.4 – §4.7.

  A. The evaluation itself (commerce/core/opening_hours.py) — pure functions, explicit instants, no database and
     never the wall clock.
  B. The same rules through the API (``?at=<instant>`` everywhere, so every assertion is deterministic), the
     writes of the schedule / exceptions / settings, branch independence and who may write.

Runs on SQLite and — with COMMERCE_TEST_DB=postgres — on PostgreSQL as the restricted runtime role under the
production row-level security.
"""
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from PE.commerce.core import opening_hours as oh
from PE.commerce.main import app

from .governance_support import API, auth, make_client
from .operations_support import build_world, detail_code, ok

NBO = ZoneInfo("Africa/Nairobi")          # UTC+3, no DST
LONDON = ZoneInfo("Europe/London")
UTC = timezone.utc
TZ = "Africa/Nairobi"

# The week used throughout: Monday 2026-12-07 … Sunday 2026-12-13 (weekday 0 = Monday).
MON, TUE, WED, FRI, SAT, SUN = (date(2026, 12, d) for d in (7, 8, 9, 11, 12, 13))
NEXT_MON, NEXT_FRI = date(2026, 12, 14), date(2026, 12, 18)

WEEKDAYS_8_TO_18 = [(d, 8 * 60, 18 * 60) for d in range(5)]          # Monday – Friday 08:00–18:00
FRIDAY_NIGHT = [(4, 20 * 60, 2 * 60)]                                # Friday 20:00 – Saturday 02:00


def nbo(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=NBO)


def utc(year, month, day, hour=0, minute=0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=UTC)


def status(weekly, at, exceptions=(), tz=TZ) -> oh.Status:
    return oh.evaluate(weekly, list(exceptions), tz, at)


def assert_status(s: oh.Status, state: str, next_change):
    assert s.state == state
    assert s.open_now is (state == "open")
    if next_change is None:
        assert s.next_change_at is None and s.next_change_local is None
    else:
        assert s.next_change_at == next_change
        assert s.next_change_at.utcoffset() == timedelta(0)          # reported in UTC
        assert s.next_change_local == next_change                    # the same instant …


# ============================= A. pure evaluation =============================

def test_same_day_interval_in_nairobi():
    before = status(WEEKDAYS_8_TO_18, nbo(MON, 7))
    assert_status(before, "closed", nbo(MON, 8))
    assert before.timezone == TZ and before.evaluated_at == utc(2026, 12, 7, 4)
    # Nairobi is UTC+3: Monday 08:00 local is 05:00 UTC, and the local form carries the +03:00 offset
    assert before.next_change_at == utc(2026, 12, 7, 5)
    assert before.next_change_local.utcoffset() == timedelta(hours=3)
    assert (before.next_change_local.hour, before.next_change_local.minute) == (8, 0)
    assert_status(status(WEEKDAYS_8_TO_18, nbo(MON, 8)), "open", nbo(MON, 18))          # opening is inclusive
    assert_status(status(WEEKDAYS_8_TO_18, nbo(MON, 12, 30)), "open", nbo(MON, 18))
    assert_status(status(WEEKDAYS_8_TO_18, nbo(MON, 17, 59)), "open", nbo(MON, 18))
    assert_status(status(WEEKDAYS_8_TO_18, nbo(MON, 18)), "closed", nbo(TUE, 8))        # closing is exclusive
    assert_status(status(WEEKDAYS_8_TO_18, nbo(MON, 23)), "closed", nbo(TUE, 8))


def test_the_instant_is_converted_to_the_shop_timezone_and_a_naive_instant_is_utc():
    # 05:30 UTC on Monday is 08:30 in Nairobi → open, whatever zone the caller expressed the instant in
    assert_status(status(WEEKDAYS_8_TO_18, utc(2026, 12, 7, 5, 30)), "open", nbo(MON, 18))
    assert_status(status(WEEKDAYS_8_TO_18, datetime(2026, 12, 7, 5, 30)), "open", nbo(MON, 18))
    assert status(WEEKDAYS_8_TO_18, datetime(2026, 12, 7, 5, 30)).evaluated_at == utc(2026, 12, 7, 5, 30)
    assert_status(status(WEEKDAYS_8_TO_18, utc(2026, 12, 7, 4, 59)), "closed", nbo(MON, 8))
    # Sunday 22:00 UTC is already Monday 01:00 in Nairobi
    assert_status(status(WEEKDAYS_8_TO_18, utc(2026, 12, 6, 22)), "closed", nbo(MON, 8))


def test_a_weekday_without_an_interval_is_a_closed_day():
    assert_status(status(WEEKDAYS_8_TO_18, nbo(SAT, 12)), "closed", nbo(NEXT_MON, 8))
    assert_status(status(WEEKDAYS_8_TO_18, nbo(SUN, 12)), "closed", nbo(NEXT_MON, 8))
    assert_status(status(WEEKDAYS_8_TO_18, nbo(FRI, 19)), "closed", nbo(NEXT_MON, 8))


def test_overnight_interval_runs_into_the_next_day():
    assert oh.is_overnight(20 * 60, 2 * 60) and not oh.is_overnight(8 * 60, 18 * 60)
    assert_status(status(FRIDAY_NIGHT, nbo(FRI, 19, 59)), "closed", nbo(FRI, 20))
    assert_status(status(FRIDAY_NIGHT, nbo(FRI, 20)), "open", nbo(SAT, 2))
    assert_status(status(FRIDAY_NIGHT, nbo(FRI, 23, 59)), "open", nbo(SAT, 2))          # before midnight
    assert_status(status(FRIDAY_NIGHT, nbo(SAT, 0)), "open", nbo(SAT, 2))               # after midnight
    assert_status(status(FRIDAY_NIGHT, nbo(SAT, 1)), "open", nbo(SAT, 2))
    assert_status(status(FRIDAY_NIGHT, nbo(SAT, 1, 59)), "open", nbo(SAT, 2))
    assert_status(status(FRIDAY_NIGHT, nbo(SAT, 2)), "closed", nbo(NEXT_FRI, 20))       # 02:00 exactly: closed
    assert_status(status(FRIDAY_NIGHT, nbo(SAT, 21)), "closed", nbo(NEXT_FRI, 20))      # Saturday has no interval
    # the interval belongs to FRIDAY: Thursday night / Friday early morning it does not run
    assert_status(status(FRIDAY_NIGHT, nbo(FRI, 1)), "closed", nbo(FRI, 20))


def test_opens_equal_to_closes_is_twenty_four_hours():
    monday_24h = [(0, 8 * 60, 8 * 60)]
    assert oh.is_overnight(8 * 60, 8 * 60)
    assert_status(status(monday_24h, nbo(MON, 7, 59)), "closed", nbo(MON, 8))
    assert_status(status(monday_24h, nbo(MON, 8)), "open", nbo(TUE, 8))
    assert_status(status(monday_24h, nbo(TUE, 7, 59)), "open", nbo(TUE, 8))
    assert_status(status(monday_24h, nbo(TUE, 8)), "closed", nbo(NEXT_MON, 8))


def test_an_exception_closes_a_normally_open_day():
    closed_tuesday = [oh.DayException(TUE, True)]
    assert_status(status(WEEKDAYS_8_TO_18, nbo(TUE, 12), closed_tuesday), "closed", nbo(WED, 8))
    # the next opening skips the closed date
    assert_status(status(WEEKDAYS_8_TO_18, nbo(MON, 19), closed_tuesday), "closed", nbo(WED, 8))
    assert_status(status(WEEKDAYS_8_TO_18, nbo(MON, 12), closed_tuesday), "open", nbo(MON, 18))
    # without the exception Tuesday is an ordinary day
    assert_status(status(WEEKDAYS_8_TO_18, nbo(TUE, 12)), "open", nbo(TUE, 18))


def test_an_exception_opens_a_normally_closed_day_with_its_own_interval():
    saturday = [oh.DayException(SAT, False, 10 * 60, 14 * 60)]
    assert_status(status(WEEKDAYS_8_TO_18, nbo(FRI, 19), saturday), "closed", nbo(SAT, 10))
    assert_status(status(WEEKDAYS_8_TO_18, nbo(SAT, 9, 59), saturday), "closed", nbo(SAT, 10))
    assert_status(status(WEEKDAYS_8_TO_18, nbo(SAT, 11), saturday), "open", nbo(SAT, 14))
    assert_status(status(WEEKDAYS_8_TO_18, nbo(SAT, 14), saturday), "closed", nbo(NEXT_MON, 8))


def test_an_exception_replaces_the_weekly_intervals_of_its_date():
    short_monday = [oh.DayException(MON, False, 10 * 60, 14 * 60)]
    assert_status(status(WEEKDAYS_8_TO_18, nbo(MON, 8, 30), short_monday), "closed", nbo(MON, 10))
    assert_status(status(WEEKDAYS_8_TO_18, nbo(MON, 12), short_monday), "open", nbo(MON, 14))
    assert_status(status(WEEKDAYS_8_TO_18, nbo(MON, 15), short_monday), "closed", nbo(TUE, 8))


def test_an_exception_with_an_overnight_interval():
    sunday_night = [oh.DayException(SUN, False, 22 * 60, 3 * 60)]
    assert_status(status(WEEKDAYS_8_TO_18, nbo(SUN, 21), sunday_night), "closed", nbo(SUN, 22))
    assert_status(status(WEEKDAYS_8_TO_18, nbo(SUN, 23), sunday_night), "open", nbo(NEXT_MON, 3))
    assert_status(status(WEEKDAYS_8_TO_18, nbo(NEXT_MON, 1), sunday_night), "open", nbo(NEXT_MON, 3))
    assert_status(status(WEEKDAYS_8_TO_18, nbo(NEXT_MON, 3), sunday_night), "closed", nbo(NEXT_MON, 8))


def test_an_overnight_interval_of_the_previous_day_still_runs_into_a_closed_exception_day():
    # rule 2: an interval belongs to the date it STARTS on — Saturday's "closed" does not cut Friday's night short
    closed_saturday = [oh.DayException(SAT, True)]
    assert_status(status(FRIDAY_NIGHT, nbo(FRI, 23), closed_saturday), "open", nbo(SAT, 2))
    assert_status(status(FRIDAY_NIGHT, nbo(SAT, 1), closed_saturday), "open", nbo(SAT, 2))
    assert_status(status(FRIDAY_NIGHT, nbo(SAT, 2), closed_saturday), "closed", nbo(NEXT_FRI, 20))
    # … and the other way round: a "closed" FRIDAY removes the whole interval, including its Saturday part
    closed_friday = [oh.DayException(FRI, True)]
    assert_status(status(FRIDAY_NIGHT, nbo(FRI, 23), closed_friday), "closed", nbo(NEXT_FRI, 20))
    assert_status(status(FRIDAY_NIGHT, nbo(SAT, 1), closed_friday), "closed", nbo(NEXT_FRI, 20))


def test_adjacent_and_overlapping_intervals_are_merged():
    split_monday = [(0, 8 * 60, 12 * 60), (0, 12 * 60, 18 * 60)]
    assert_status(status(split_monday, nbo(MON, 9)), "open", nbo(MON, 18))              # ONE change, at 18:00
    assert_status(status(split_monday, nbo(MON, 12)), "open", nbo(MON, 18))
    assert_status(status(split_monday, nbo(MON, 7)), "closed", nbo(MON, 8))
    # a real gap is not merged
    lunch_break = [(0, 8 * 60, 12 * 60), (0, 13 * 60, 18 * 60)]
    assert_status(status(lunch_break, nbo(MON, 9)), "open", nbo(MON, 12))
    assert_status(status(lunch_break, nbo(MON, 12, 30)), "closed", nbo(MON, 13))
    # an overnight interval touching / overlapping the next day's first interval
    touching = [(0, 20 * 60, 8 * 60), (1, 8 * 60, 12 * 60)]
    assert_status(status(touching, nbo(MON, 21)), "open", nbo(TUE, 12))
    overlapping = oh.validate_weekly([(0, 20 * 60, 2 * 60), (1, 1 * 60, 5 * 60)])       # different weekdays: accepted
    assert_status(status(overlapping, nbo(MON, 23)), "open", nbo(TUE, 5))
    assert_status(status(overlapping, nbo(TUE, 1, 30)), "open", nbo(TUE, 5))


def test_no_schedule_and_no_exception_is_unknown_not_closed():
    s = status([], nbo(MON, 12))
    assert s.state == "unknown" and s.open_now is None
    assert s.next_change_at is None and s.next_change_local is None
    assert s.evaluated_at == utc(2026, 12, 7, 9) and s.timezone == TZ
    # a single exception is a configuration: the shop is then open or closed, never unknown
    assert_status(status([], nbo(MON, 12), [oh.DayException(MON, True)]), "closed", None)
    assert_status(status([], nbo(MON, 12), [oh.DayException(MON, False, 10 * 60, 14 * 60)]), "open", nbo(MON, 14))


def test_always_open_never_changes():
    always = [(d, 0, 0) for d in range(7)]
    for at in (nbo(MON, 0), nbo(MON, 12), nbo(SAT, 23, 59), utc(2026, 12, 31, 21)):
        assert_status(status(always, at), "open", None)


def test_next_change_beyond_the_fourteen_day_horizon_is_none():
    assert oh.HORIZON_DAYS == 14
    at = nbo(MON, 12)
    in_13_days = date(2026, 12, 20)
    in_14_days = date(2026, 12, 21)
    assert_status(status([], at, [oh.DayException(in_13_days, False, 10 * 60, 14 * 60)]), "closed",
                  nbo(in_13_days, 10))
    # 13 days 22 hours ahead: inside the window; 14 days 1 hour ahead: outside
    assert_status(status([], at, [oh.DayException(in_14_days, False, 10 * 60, 14 * 60)]), "closed",
                  nbo(in_14_days, 10))
    assert_status(status([], at, [oh.DayException(in_14_days, False, 13 * 60, 14 * 60)]), "closed", None)
    assert_status(status([], at, [oh.DayException(date(2027, 1, 15), False, 10 * 60, 14 * 60)]), "closed", None)
    # a weekly schedule whose every day is closed by an exception for the whole window
    closed_fortnight = [oh.DayException(MON + timedelta(days=n), True) for n in range(-1, 17)]
    assert_status(status(WEEKDAYS_8_TO_18, at, closed_fortnight), "closed", None)


def test_wall_clock_times_are_honoured_across_a_dst_change():
    daily = [(d, 9 * 60, 17 * 60) for d in range(7)]
    tz = "Europe/London"
    # spring: clocks go forward on Sunday 2026-03-29 (01:00 GMT → 02:00 BST)
    saturday_evening = status(daily, utc(2026, 3, 28, 18), tz=tz)
    assert_status(saturday_evening, "closed", utc(2026, 3, 29, 8))            # 09:00 BST is 08:00 UTC
    assert saturday_evening.next_change_local.utcoffset() == timedelta(hours=1)
    assert (saturday_evening.next_change_local.hour, saturday_evening.next_change_local.minute) == (9, 0)
    assert_status(status(daily, utc(2026, 3, 28, 8, 30), tz=tz), "closed", utc(2026, 3, 28, 9))   # still GMT
    assert_status(status(daily, utc(2026, 3, 29, 8, 30), tz=tz), "open", utc(2026, 3, 29, 16))    # 09:30 BST
    assert_status(status(daily, utc(2026, 3, 29, 16), tz=tz), "closed", utc(2026, 3, 30, 8))      # 17:00 BST
    # autumn: clocks go back on Sunday 2026-10-25 (02:00 BST → 01:00 GMT)
    assert_status(status(daily, utc(2026, 10, 24, 8, 30), tz=tz), "open", utc(2026, 10, 24, 16))  # 09:30 BST
    back = status(daily, utc(2026, 10, 24, 20), tz=tz)
    assert_status(back, "closed", utc(2026, 10, 25, 9))                       # 09:00 GMT is 09:00 UTC
    assert back.next_change_local.utcoffset() == timedelta(0)
    assert_status(status(daily, utc(2026, 10, 25, 8, 30), tz=tz), "closed", utc(2026, 10, 25, 9))
    # an overnight interval across the spring change ends at its WALL-CLOCK closing time (04:00 BST = 03:00 UTC)
    night = [(5, 22 * 60, 4 * 60)]
    assert_status(status(night, utc(2026, 3, 28, 23), tz=tz), "open", utc(2026, 3, 29, 3))
    assert_status(status(night, utc(2026, 3, 29, 2, 59), tz=tz), "open", utc(2026, 3, 29, 3))
    assert_status(status(night, utc(2026, 3, 29, 3), tz=tz), "closed", utc(2026, 4, 4, 21))
    # the same schedule read in Nairobi: 08:30 UTC is 11:30 there — open, closing at 17:00 EAT = 14:00 UTC
    assert_status(status(daily, utc(2026, 3, 29, 8, 30)), "open", utc(2026, 3, 29, 14))
    assert datetime(2026, 3, 29, 9, 0, tzinfo=LONDON).utcoffset() == timedelta(hours=1)


def test_validate_weekly_sorts_and_refuses_bad_schedules():
    assert oh.validate_weekly([]) == []
    assert oh.validate_weekly([(4, 1200, 120), (0, 720, 1080), (0, 480, 720)]) == [
        (0, 480, 720), (0, 720, 1080), (4, 1200, 120)]                                   # adjacent is not overlap
    three = [(2, 0, 60), (2, 120, 180), (2, 240, 300)]
    assert oh.validate_weekly(three) == three

    def refused(intervals) -> str:
        with pytest.raises(oh.HoursError) as exc:
            oh.validate_weekly(intervals)
        return exc.value.code

    assert refused([(7, 480, 1080)]) == "weekday-invalid"
    assert refused([(-1, 480, 1080)]) == "weekday-invalid"
    assert refused([(0, 480, 1080), (9, 480, 1080)]) == "weekday-invalid"
    assert refused(three + [(2, 360, 420)]) == "hours-too-many-intervals"
    assert refused([(0, 480, 720), (0, 660, 900)]) == "hours-overlap"
    assert refused([(0, 480, 720), (0, 480, 720)]) == "hours-overlap"                    # the same interval twice
    assert refused([(0, 480, 1080), (0, 600, 660)]) == "hours-overlap"                   # one inside the other
    # an overnight interval overlaps every later interval that starts on the same weekday
    assert refused([(0, 20 * 60, 2 * 60), (0, 22 * 60, 23 * 60)]) == "hours-overlap"
    assert refused([(0, 8 * 60, 8 * 60), (0, 9 * 60, 10 * 60)]) == "hours-overlap"       # 24 hours + another
    assert refused([(0, 480, 1440)]) == "time-invalid"
    assert issubclass(oh.HoursError, ValueError)


def test_parse_hhmm():
    assert oh.parse_hhmm("00:00") == 0 and oh.parse_hhmm("08:05") == 485 and oh.parse_hhmm("23:59") == 1439
    assert oh.format_hhmm(485) == "08:05" and oh.format_hhmm(0) == "00:00" and oh.format_hhmm(1439) == "23:59"
    for bad in ("24:00", "8:00", "ab:cd", "12:60", "0800", "08-00", "", " 8:00", "08:00:00", None, 800):
        with pytest.raises(oh.HoursError) as exc:
            oh.parse_hhmm(bad)
        assert exc.value.code == "time-invalid", bad


def test_valid_timezone():
    assert oh.valid_timezone("Africa/Nairobi") and oh.valid_timezone("Europe/London") and oh.valid_timezone("UTC")
    for bad in ("Mars/Olympus", "", "Africa/Nairobi" * 6, None, "../etc/passwd"):
        assert not oh.valid_timezone(bad), bad


# ============================= B. through the API =============================

@pytest.fixture
def client(db_session):
    """The API on the test database. In production every request has its OWN session, closed when the request
    ends (core/database.py get_db) — whatever a refused request left pending in it (the permission engine's
    "allowed" decision row, added before the body / the service refused the write) is discarded with it. The tests
    share ONE session across requests, so the end of a refused request is modelled here: a response ≥ 400 rolls
    the session back. Without it that pending row is flushed by the NEXT request, under another principal."""
    c = make_client(db_session)
    send = c.request

    def request(*args, **kwargs):
        response = send(*args, **kwargs)
        if response.status_code >= 400:
            db_session.rollback()
        return response

    c.request = request
    yield c
    app.dependency_overrides.clear()


@pytest.fixture
def world(client):
    return build_world(client, "oh")


WEEK_BODY = {"weekly": [{"weekday": 0, "opens": "08:00", "closes": "18:00"},
                        {"weekday": 4, "opens": "20:00", "closes": "02:00"}]}
STATUS_KEYS = {"state", "open_now", "next_change_at", "next_change_local", "evaluated_at", "timezone"}


def z(when: datetime) -> str:
    return when.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def instant(text):
    return None if text is None else datetime.fromisoformat(text.replace("Z", "+00:00"))


def put_hours(client, who, shop_id, body):
    return client.put(f"{API}/shops/{shop_id}/hours", json=body, headers=auth(who))


def put_exception(client, who, shop_id, on_date, body):
    return client.put(f"{API}/shops/{shop_id}/hours/exceptions/{on_date}", json=body, headers=auth(who))


def delete_exception(client, who, shop_id, on_date):
    return client.delete(f"{API}/shops/{shop_id}/hours/exceptions/{on_date}", headers=auth(who))


def patch_settings(client, who, shop_id, body):
    return client.patch(f"{API}/shops/{shop_id}/settings", json=body, headers=auth(who))


def get_hours(client, who, shop_id, at: datetime):
    return client.get(f"{API}/shops/{shop_id}/hours", params={"at": z(at)}, headers=auth(who))


def hours(client, who, shop_id, at: datetime) -> dict:
    return ok(get_hours(client, who, shop_id, at))


def api_status(client, who, shop_id, at: datetime):
    """(state, open_now, next_change_at) of the shop at ``at``, as the public route reports it."""
    s = hours(client, who, shop_id, at)["status"]
    assert set(s) == STATUS_KEYS
    assert instant(s["evaluated_at"]) == at
    if s["next_change_at"] is None:
        assert s["next_change_local"] is None
    else:
        assert instant(s["next_change_local"]) == instant(s["next_change_at"])
    return s["state"], s["open_now"], instant(s["next_change_at"])


def test_put_hours_replaces_the_schedule_and_marks_overnight_intervals(client, world):
    w = world
    branch = ok(put_hours(client, w["owner"], w["a"], WEEK_BODY))
    assert branch["shop_id"] == w["a"]
    assert branch["hours"]["weekly"] == [
        {"weekday": 0, "opens": "08:00", "closes": "18:00", "overnight": False},
        {"weekday": 4, "opens": "20:00", "closes": "02:00", "overnight": True}]
    public = hours(client, w["customer"], w["a"], nbo(MON, 12))
    assert public["weekly"] == branch["hours"]["weekly"]
    # a Manager REPLACES the whole schedule (nothing of the previous one is left); the intervals come back sorted
    replaced = ok(put_hours(client, w["manager"], w["a"], {"weekly": [
        {"weekday": 2, "opens": "13:00", "closes": "17:00"},
        {"weekday": 2, "opens": "09:00", "closes": "12:00"},
        {"weekday": 6, "opens": "06:00", "closes": "06:00"}]}))
    expected = [{"weekday": 2, "opens": "09:00", "closes": "12:00", "overnight": False},
                {"weekday": 2, "opens": "13:00", "closes": "17:00", "overnight": False},
                {"weekday": 6, "opens": "06:00", "closes": "06:00", "overnight": True}]      # opens == closes: 24 h
    assert replaced["hours"]["weekly"] == expected
    assert hours(client, w["customer"], w["a"], nbo(MON, 12))["weekly"] == expected
    # the Manager of this branch may too; an empty list removes the schedule → the shop is "unknown" again
    assert ok(put_hours(client, w["manager_a"], w["a"], {"weekly": []}))["hours"]["weekly"] == []
    public = hours(client, w["customer"], w["a"], nbo(MON, 12))
    assert public["weekly"] == [] and public["status"]["state"] == "unknown"


def test_public_hours_report_open_now_and_the_next_change(client, world):
    w = world
    ok(put_hours(client, w["owner"], w["a"], WEEK_BODY))
    public = hours(client, w["customer"], w["a"], nbo(MON, 12))
    assert set(public) == {"shop_id", "timezone", "weekly", "exceptions", "status", "fulfilment"}
    assert public["shop_id"] == w["a"] and public["timezone"] == TZ and public["exceptions"] == []
    # the defaults of a shop that never set its settings
    assert public["fulfilment"] == {"collection_offered": True, "delivery_offered": False,
                                    "preparation_minutes": None}
    assert public["status"]["timezone"] == TZ
    assert public["status"]["next_change_at"] == "2026-12-07T15:00:00Z"                  # 18:00 in Nairobi
    assert public["status"]["next_change_local"] == "2026-12-07T18:00:00+03:00"
    assert public["status"]["evaluated_at"] == "2026-12-07T09:00:00Z"
    who = w["customer"]
    assert api_status(client, who, w["a"], nbo(MON, 12)) == ("open", True, nbo(MON, 18))
    assert api_status(client, who, w["a"], nbo(MON, 7)) == ("closed", False, nbo(MON, 8))
    assert api_status(client, who, w["a"], nbo(MON, 18)) == ("closed", False, nbo(FRI, 20))
    assert api_status(client, who, w["a"], nbo(WED, 12)) == ("closed", False, nbo(FRI, 20))    # a closed weekday
    # overnight: Friday 20:00 → Saturday 02:00
    assert api_status(client, who, w["a"], nbo(FRI, 23)) == ("open", True, nbo(SAT, 2))
    assert api_status(client, who, w["a"], nbo(SAT, 1)) == ("open", True, nbo(SAT, 2))
    assert api_status(client, who, w["a"], nbo(SAT, 2)) == ("closed", False, nbo(NEXT_MON, 8))
    # an instant given with an offset is the same instant
    r = client.get(f"{API}/shops/{w['a']}/hours", params={"at": "2026-12-12T01:00:00+03:00"}, headers=auth(who))
    assert ok(r)["status"]["state"] == "open" and r.json()["status"]["evaluated_at"] == "2026-12-11T22:00:00Z"
    # without ``at`` the status is evaluated now: still a complete, coherent answer
    now = ok(client.get(f"{API}/shops/{w['a']}/hours", headers=auth(who)))["status"]
    assert now["state"] in ("open", "closed") and now["open_now"] is (now["state"] == "open")
    assert now["next_change_at"] is not None
    # any signed-in person reads it: a member, a stranger
    for person in (w["staff_a"], w["outsider"], w["manager_b"]):
        assert api_status(client, person, w["a"], nbo(MON, 12)) == ("open", True, nbo(MON, 18))
    assert client.get(f"{API}/shops/{w['a']}/hours").status_code == 401                  # no token-less route


def test_an_unconfigured_shop_is_unknown_and_an_unknown_shop_is_404(client, world):
    w = world
    public = hours(client, w["customer"], w["b"], nbo(MON, 12))
    assert public["weekly"] == [] and public["exceptions"] == []
    assert public["status"] == {"state": "unknown", "open_now": None, "next_change_at": None,
                                "next_change_local": None, "evaluated_at": "2026-12-07T09:00:00Z", "timezone": TZ}
    r = get_hours(client, w["customer"], "no-such-shop", nbo(MON, 12))
    assert r.status_code == 404 and r.json() == {"detail": {"code": "not-found"}}
    r = client.get(f"{API}/shops/{w['a']}/hours", params={"at": "yesterday"}, headers=auth(w["customer"]))
    assert r.status_code == 422


def test_date_exceptions_override_the_weekly_schedule(client, world):
    w = world
    who = w["customer"]
    ok(put_hours(client, w["owner"], w["a"], {"weekly": [
        {"weekday": d, "opens": "08:00", "closes": "18:00"} for d in range(5)]}))
    assert api_status(client, who, w["a"], nbo(TUE, 12)) == ("open", True, nbo(TUE, 18))
    # a closed date (the times of a closed exception are not kept)
    branch = ok(put_exception(client, w["owner"], w["a"], "2026-12-08",
                              {"closed": True, "opens": "10:00", "closes": "14:00", "note": "  Public   holiday "}))
    closed = {"date": "2026-12-08", "closed": True, "opens": None, "closes": None, "note": "Public holiday"}
    assert branch["hours"]["exceptions"] == [closed]
    assert hours(client, who, w["a"], nbo(MON, 12))["exceptions"] == [closed]
    assert api_status(client, who, w["a"], nbo(TUE, 12)) == ("closed", False, nbo(WED, 8))
    assert api_status(client, who, w["a"], nbo(MON, 19)) == ("closed", False, nbo(WED, 8))     # skips the date
    # the same date again: an upsert, now with an interval (by the Manager of the branch)
    branch = ok(put_exception(client, w["manager_a"], w["a"], "2026-12-08",
                              {"closed": False, "opens": "10:00", "closes": "14:00", "note": None}))
    short = {"date": "2026-12-08", "closed": False, "opens": "10:00", "closes": "14:00", "note": None}
    assert branch["hours"]["exceptions"] == [short]
    assert api_status(client, who, w["a"], nbo(TUE, 9)) == ("closed", False, nbo(TUE, 10))
    assert api_status(client, who, w["a"], nbo(TUE, 12)) == ("open", True, nbo(TUE, 14))
    assert api_status(client, who, w["a"], nbo(TUE, 15)) == ("closed", False, nbo(WED, 8))
    # a normally closed day opened by an exception with an OVERNIGHT interval
    ok(put_exception(client, w["manager"], w["a"], "2026-12-13", {"closed": False, "opens": "22:00",
                                                                  "closes": "03:00"}))
    assert api_status(client, who, w["a"], nbo(SUN, 12)) == ("closed", False, nbo(SUN, 22))
    assert api_status(client, who, w["a"], nbo(NEXT_MON, 1)) == ("open", True, nbo(NEXT_MON, 3))
    assert api_status(client, who, w["a"], nbo(NEXT_MON, 3)) == ("closed", False, nbo(NEXT_MON, 8))
    # the public list: today (shop-local, at ``at``) onwards, in date order
    assert [e["date"] for e in hours(client, who, w["a"], nbo(MON, 12))["exceptions"]] == ["2026-12-08", "2026-12-13"]
    assert [e["date"] for e in hours(client, who, w["a"], nbo(TUE, 23))["exceptions"]] == ["2026-12-08", "2026-12-13"]
    assert [e["date"] for e in hours(client, who, w["a"], nbo(WED, 0))["exceptions"]] == ["2026-12-13"]
    # refusals: a missing time, a time that is not HH:MM, a date that is not one, an unknown field
    for body in ({"closed": False}, {"closed": False, "opens": "10:00"}, {"closed": False, "closes": "14:00"}):
        r = put_exception(client, w["owner"], w["a"], "2026-12-09", body)
        assert (r.status_code, detail_code(r)) == (422, "exception-interval-required"), body
    r = put_exception(client, w["owner"], w["a"], "2026-12-09", {"closed": False, "opens": "24:00", "closes": "02:00"})
    assert (r.status_code, detail_code(r)) == (422, "time-invalid")
    assert put_exception(client, w["owner"], w["a"], "2026-12-09", {"closed": False, "opens": "8:00",
                                                                    "closes": "14:00"}).status_code == 422
    assert put_exception(client, w["owner"], w["a"], "2026-12-09", {"closed": True, "note": "x" * 201}
                         ).status_code == 422
    assert put_exception(client, w["owner"], w["a"], "2026-12-09", {"closed": True, "shop_id": w["b"]}
                         ).status_code == 422
    assert put_exception(client, w["owner"], w["a"], "2026-12-09", {}).status_code == 422
    assert put_exception(client, w["owner"], w["a"], "next-tuesday", {"closed": True}).status_code == 422
    assert [e["date"] for e in hours(client, who, w["a"], nbo(MON, 12))["exceptions"]] == ["2026-12-08", "2026-12-13"]
    # DELETE: 204, then the weekly schedule of that date applies again; a second DELETE finds nothing
    r = delete_exception(client, w["owner"], w["a"], "2026-12-08")
    assert r.status_code == 204 and not r.content
    assert api_status(client, who, w["a"], nbo(TUE, 15)) == ("open", True, nbo(TUE, 18))
    r = delete_exception(client, w["owner"], w["a"], "2026-12-08")
    assert (r.status_code, detail_code(r)) == (404, "exception-not-found")
    r = delete_exception(client, w["manager"], w["a"], "2027-01-01")
    assert (r.status_code, detail_code(r)) == (404, "exception-not-found")
    assert [e["date"] for e in hours(client, who, w["a"], nbo(MON, 12))["exceptions"]] == ["2026-12-13"]


def test_an_overnight_interval_still_runs_into_a_closed_exception_date_through_the_api(client, world):
    w = world
    ok(put_hours(client, w["owner"], w["a"], WEEK_BODY))
    ok(put_exception(client, w["owner"], w["a"], "2026-12-12", {"closed": True}))
    assert api_status(client, w["customer"], w["a"], nbo(SAT, 1)) == ("open", True, nbo(SAT, 2))
    assert api_status(client, w["customer"], w["a"], nbo(SAT, 2)) == ("closed", False, nbo(NEXT_MON, 8))
    # a shop with ONLY an exception is configured: closed, not unknown
    ok(put_exception(client, w["owner"], w["b"], "2026-12-12", {"closed": True}))
    assert api_status(client, w["customer"], w["b"], nbo(MON, 12)) == ("closed", False, None)


def test_weekly_schedule_refusals_leave_the_schedule_as_it_was(client, world):
    w = world
    before = ok(put_hours(client, w["owner"], w["a"], WEEK_BODY))["hours"]["weekly"]

    def day(*pairs, weekday=1):
        return {"weekly": [{"weekday": weekday, "opens": o, "closes": c} for o, c in pairs]}

    for body in (day(("08:00", "12:00"), ("11:00", "15:00")),
                 day(("20:00", "02:00"), ("22:00", "23:00")),            # an overnight one overlaps a later one
                 day(("08:00", "12:00"), ("08:00", "12:00"))):
        r = put_hours(client, w["owner"], w["a"], body)
        assert (r.status_code, detail_code(r)) == (422, "hours-overlap"), body
    r = put_hours(client, w["owner"], w["a"], day(("06:00", "07:00"), ("08:00", "09:00"), ("10:00", "11:00"),
                                                  ("12:00", "13:00")))
    assert (r.status_code, detail_code(r)) == (422, "hours-too-many-intervals")
    for bad in ("24:00", "12:60"):
        r = put_hours(client, w["owner"], w["a"], day((bad, "13:00")))
        assert (r.status_code, detail_code(r)) == (422, "time-invalid"), bad
    for body in (day(("08:00", "12:00"), weekday=7), day(("08:00", "12:00"), weekday=-1), day(("8:00", "12:00")),
                 day(("ab:cd", "12:00")), {}, {"weekly": None}, {"weekly": [], "timezone": "Europe/London"},
                 {"weekly": [{"weekday": 1, "opens": "08:00", "closes": "12:00", "shop_id": w["b"]}]}):
        assert put_hours(client, w["owner"], w["a"], body).status_code == 422, body
    assert hours(client, w["customer"], w["a"], nbo(MON, 12))["weekly"] == before
    # three intervals on one day, two of them adjacent, are fine
    three = ok(put_hours(client, w["owner"], w["a"], day(("06:00", "08:00"), ("08:00", "12:00"), ("14:00", "18:00"))))
    assert len(three["hours"]["weekly"]) == 3
    assert api_status(client, w["customer"], w["a"], nbo(TUE, 7)) == ("open", True, nbo(TUE, 12))


def test_settings_timezone_fulfilment_and_preparation_time(client, world):
    w = world
    who = w["customer"]
    ok(put_hours(client, w["owner"], w["a"], {"weekly": [{"weekday": 0, "opens": "08:00", "closes": "18:00"}]}))
    at = utc(2026, 12, 7, 6)                                  # 09:00 in Nairobi, 06:00 in London
    assert api_status(client, who, w["a"], at) == ("open", True, utc(2026, 12, 7, 15))
    branch = ok(patch_settings(client, w["owner"], w["a"], {"timezone": "Europe/London"}))
    assert branch["shop_id"] == w["a"] and branch["settings"]["timezone"] == "Europe/London"
    assert branch["settings"]["collection_offered"] is True and branch["settings"]["delivery_offered"] is False
    # the same weekly schedule, now read on London's wall clock
    assert api_status(client, who, w["a"], at) == ("closed", False, utc(2026, 12, 7, 8))
    public = hours(client, who, w["a"], utc(2026, 12, 7, 9))
    assert public["timezone"] == "Europe/London" and public["status"]["timezone"] == "Europe/London"
    assert public["status"]["state"] == "open" and public["status"]["next_change_at"] == "2026-12-07T18:00:00Z"
    assert instant(public["status"]["next_change_local"]).utcoffset() == timedelta(0)
    # DST through the API: Monday 2027-03-29 is in British Summer Time — 08:00 local is 07:00 UTC
    assert api_status(client, who, w["a"], utc(2027, 3, 29, 6, 30)) == ("closed", False, utc(2027, 3, 29, 7))
    assert api_status(client, who, w["a"], utc(2027, 3, 29, 7)) == ("open", True, utc(2027, 3, 29, 17))
    # an unknown zone is refused and changes nothing
    for bad in ("Mars/Olympus", "Nairobi", "EAT+3"):
        r = patch_settings(client, w["owner"], w["a"], {"timezone": bad})
        assert (r.status_code, detail_code(r)) == (422, "timezone-invalid"), bad
    assert patch_settings(client, w["owner"], w["a"], {"timezone": None}).status_code == 422
    assert patch_settings(client, w["owner"], w["a"], {"timezone": ""}).status_code == 422
    assert hours(client, who, w["a"], at)["timezone"] == "Europe/London"
    # fulfilment: at least one method stays offered
    r = patch_settings(client, w["manager"], w["a"], {"collection_offered": False})
    assert (r.status_code, detail_code(r)) == (409, "fulfilment-method-required")
    r = patch_settings(client, w["manager"], w["a"], {"collection_offered": False, "delivery_offered": False})
    assert (r.status_code, detail_code(r)) == (409, "fulfilment-method-required")
    assert hours(client, who, w["a"], at)["fulfilment"] == {"collection_offered": True, "delivery_offered": False,
                                                            "preparation_minutes": None}
    ok(patch_settings(client, w["manager"], w["a"], {"delivery_offered": True, "collection_offered": False,
                                                     "preparation_minutes": 20}))
    assert hours(client, who, w["a"], at)["fulfilment"] == {"collection_offered": False, "delivery_offered": True,
                                                            "preparation_minutes": 20}
    r = patch_settings(client, w["manager"], w["a"], {"delivery_offered": False})
    assert (r.status_code, detail_code(r)) == (409, "fulfilment-method-required")
    assert patch_settings(client, w["manager"], w["a"], {"collection_offered": None}).status_code == 422
    # preparation_minutes: 0 … 10080, or null
    for bad in (-1, 10081, "soon", 1.5):
        assert patch_settings(client, w["manager_a"], w["a"], {"preparation_minutes": bad}).status_code == 422, bad
    for good in (0, 10080, None):
        branch = ok(patch_settings(client, w["manager_a"], w["a"], {"preparation_minutes": good}))
        assert branch["settings"]["preparation_minutes"] == good
        assert hours(client, who, w["a"], at)["fulfilment"]["preparation_minutes"] == good
    # a PATCH changes only what it names; an empty body and an unknown field are refused
    assert branch["settings"]["timezone"] == "Europe/London" and branch["settings"]["delivery_offered"] is True
    assert patch_settings(client, w["owner"], w["a"], {}).status_code == 422
    for unknown in ({"delivery_charge_cents": 100}, {"timezone": TZ, "shop_id": w["b"]}, {"business_id": "x"}):
        assert patch_settings(client, w["owner"], w["a"], unknown).status_code == 422, unknown
    assert hours(client, who, w["a"], at)["timezone"] == "Europe/London"


def test_one_branch_never_changes_another(client, world):
    w = world
    at = nbo(MON, 12)
    # branch B has its own schedule, exception and settings
    ok(put_hours(client, w["manager_b"], w["b"], {"weekly": [{"weekday": 0, "opens": "09:00", "closes": "17:00"},
                                                             {"weekday": 5, "opens": "21:00", "closes": "01:00"}]}))
    ok(put_exception(client, w["manager_b"], w["b"], "2026-12-25", {"closed": True, "note": "Christmas"}))
    ok(patch_settings(client, w["manager_b"], w["b"], {"preparation_minutes": 45, "delivery_offered": True}))
    before = get_hours(client, w["customer"], w["b"], at)
    assert before.status_code == 200 and before.json()["status"]["state"] == "open"
    unconfigured_a = hours(client, w["customer"], w["a"], at)
    assert unconfigured_a["status"]["state"] == "unknown" and unconfigured_a["exceptions"] == []
    assert unconfigured_a["fulfilment"]["preparation_minutes"] is None                   # B's settings are B's
    # everything of branch A is now set, changed and removed
    ok(put_hours(client, w["owner"], w["a"], WEEK_BODY))
    ok(put_exception(client, w["owner"], w["a"], "2026-12-25", {"closed": False, "opens": "10:00", "closes": "13:00"}))
    ok(put_exception(client, w["manager_a"], w["a"], "2026-12-07", {"closed": True}))
    ok(patch_settings(client, w["owner"], w["a"], {"timezone": "Europe/London", "preparation_minutes": 5,
                                                   "delivery_offered": True, "collection_offered": False}))
    assert hours(client, w["customer"], w["a"], at)["status"]["state"] == "closed"
    after = get_hours(client, w["customer"], w["b"], at)
    assert after.status_code == 200 and after.content == before.content                 # byte-identical
    assert delete_exception(client, w["owner"], w["a"], "2026-12-25").status_code == 204
    ok(put_hours(client, w["manager"], w["a"], {"weekly": []}))
    after = get_hours(client, w["customer"], w["b"], at)
    assert after.content == before.content
    assert [e["date"] for e in after.json()["exceptions"]] == ["2026-12-25"]
    # the exception of B on the same date is B's: A's DELETE above did not remove it, and A no longer has one
    r = delete_exception(client, w["owner"], w["a"], "2026-12-25")
    assert (r.status_code, detail_code(r)) == (404, "exception-not-found")
    # and the other way round: B's writes leave A as it is
    a_before = get_hours(client, w["customer"], w["a"], at)
    ok(put_hours(client, w["manager_b"], w["b"], {"weekly": []}))
    assert delete_exception(client, w["manager_b"], w["b"], "2026-12-25").status_code == 204
    ok(patch_settings(client, w["manager_b"], w["b"], {"timezone": "Asia/Tokyo"}))
    assert get_hours(client, w["customer"], w["a"], at).content == a_before.content


def test_who_may_write_hours_and_settings(client, world):
    w = world
    ok(put_hours(client, w["owner"], w["a"], WEEK_BODY))
    ok(put_exception(client, w["owner"], w["a"], "2026-12-25", {"closed": True}))
    at = nbo(MON, 12)
    before = get_hours(client, w["customer"], w["a"], at).content

    def attempts(who):
        return [put_hours(client, who, w["a"], {"weekly": []}),
                put_exception(client, who, w["a"], "2026-12-26", {"closed": True}),
                delete_exception(client, who, w["a"], "2026-12-25"),
                patch_settings(client, who, w["a"], {"timezone": "Europe/London"})]

    # Staff of the shop: a member, but every Staff bundle is empty under the production safe minimum
    assert [(r.status_code, detail_code(r)) for r in attempts(w["staff_a"])] == [(403, "permission-denied")] * 4
    # not a member of the shop: the uniform 404 — a stranger, a customer, the Manager of ANOTHER branch
    for who in (w["outsider"], w["customer"], w["manager_b"]):
        assert [(r.status_code, detail_code(r)) for r in attempts(who)] == [(404, "not-found")] * 4, who
    # a shop that does not exist answers the same
    r = put_hours(client, w["owner"], "no-such-shop", {"weekly": []})
    assert (r.status_code, detail_code(r)) == (404, "not-found")
    # no token: 401
    assert client.put(f"{API}/shops/{w['a']}/hours", json={"weekly": []}).status_code == 401
    assert get_hours(client, w["customer"], w["a"], at).content == before               # nothing was written
    # the Manager of branch B writes B, and the Manager of branch A writes A
    assert ok(put_hours(client, w["manager_b"], w["b"], WEEK_BODY))["shop_id"] == w["b"]
    r = put_hours(client, w["manager_a"], w["b"], {"weekly": []})
    assert (r.status_code, detail_code(r)) == (404, "not-found")
    assert ok(patch_settings(client, w["manager_a"], w["a"], {"preparation_minutes": 15}))["settings"][
        "preparation_minutes"] == 15
    # the business-wide Manager and the Owner write both
    for who in (w["manager"], w["owner"]):
        for branch_id in (w["a"], w["b"]):
            assert ok(put_exception(client, who, branch_id, "2026-12-31", {"closed": True}))["shop_id"] == branch_id
