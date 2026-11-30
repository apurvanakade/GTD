from datetime import date, datetime, timezone

import pytest

import dates
import recur
from conftest import OUT_OF_RANGE, TODAY


@pytest.mark.parametrize("rule,expected", [
    ("weekly", (1, "week")), ("every 2 weeks", (2, "week")), ("every 6 months", (6, "month")),
    ("Daily", (1, "day")), ("every year", (1, "year")), ("every 0 days", None), ("fortnightly", None),
    ("every 2 weeks after done", (2, "week")), ("weekly after completion", (1, "week")),
    ("every 12 months", (12, "month")), ("Every  10  Days ", (10, "day")),
])
def test_parse(rule, expected):
    assert recur.parse(rule) == expected


def test_next_due_keeps_anchor_and_skips_past():
    assert recur.next_due("weekly", date(2026, 10, 25), TODAY) == date(2026, 11, 1)
    assert recur.next_due("weekly", date(2026, 10, 1), TODAY) == date(2026, 10, 29)  # overdue: skip ahead
    assert recur.next_due("monthly", date(2026, 1, 31), date(2026, 1, 31)) == date(2026, 2, 28)
    assert recur.next_due("every 6 months", None, TODAY) == date(2027, 4, 22)


def test_after_done_counts_from_completion():
    rule = "every 2 weeks after done"
    assert recur.next_due(rule, date(2026, 10, 1), TODAY) == date(2026, 11, 5)  # from today, not the overdue due date
    assert recur.next_due(rule, date(2026, 12, 1), TODAY) == date(2026, 11, 5)  # even if completed early


def test_next_due_skipping_ahead_does_not_drift():
    # Overdue month-end and leap-day tasks keep their day when several periods are skipped.
    assert recur.next_due("monthly", date(2026, 1, 31), TODAY) == date(2026, 10, 31)
    assert recur.next_due("every 2 years", date(2024, 2, 29), TODAY) == date(2028, 2, 29)
    assert recur.next_due("yearly", date(2024, 2, 29), TODAY) == date(2027, 2, 28)


@pytest.mark.parametrize("text,expected", [  # TODAY is Thursday 2026-10-22
    ("tomorrow", date(2026, 10, 23)), ("Today", TODAY), ("yesterday", date(2026, 10, 21)),
    ("saturday", date(2026, 10, 24)), ("sat", date(2026, 10, 24)), ("next saturday", date(2026, 10, 24)),
    ("thursday", date(2026, 10, 29)),  # same weekday means next week
    ("monday", date(2026, 10, 26)), ("next week", date(2026, 10, 26)), ("next month", date(2026, 11, 22)),
    ("in 3 days", date(2026, 10, 25)), ("in 2 weeks", date(2026, 11, 5)), ("in 1 month", date(2026, 11, 22)),
    ("oct 30", date(2026, 10, 30)), ("30 Oct", date(2026, 10, 30)), ("jan 5", date(2027, 1, 5)),
    ("jan 5 2028", date(2028, 1, 5)), ("2026-12-01", date(2026, 12, 1)),
    ("04-15-2027", date(2027, 4, 15)), ("4/15/2027", date(2027, 4, 15)), ("4/15/27", date(2027, 4, 15)),
    ("12/25", date(2026, 12, 25)), ("1-5", date(2027, 1, 5)),  # month first; no year means the next one
    ("feb 30", None), ("2/30", None), ("13-01-2027", None), ("blah", None), ("", None),
    *((text, None) for text in OUT_OF_RANGE),
])
def test_natural_dates(text, expected):
    assert dates.parse(text, TODAY) == expected


@pytest.mark.parametrize("rule,after", [
    ("every 2 weeks after  done", True), ("weekly after done", True), ("Daily after completion", True),
    ("every 2 weeks", False), ("monthly", False),
])
def test_after_done_matches_the_parser(rule, after):
    assert recur.parse(rule) and recur.after_done(rule) == after


AT = datetime(2026, 10, 22, 14, 30)  # Thursday afternoon, local


@pytest.mark.parametrize("text, expected", [
    ("tomorrow 9am", datetime(2026, 10, 23, 9, 0)), ("fri 14:00", datetime(2026, 10, 23, 14, 0)),
    ("oct 30 at 5pm", datetime(2026, 10, 30, 17, 0)), ("sat 9:15 pm", datetime(2026, 10, 24, 21, 15)),
    ("9am tomorrow", datetime(2026, 10, 23, 9, 0)), ("tomorrow noon", datetime(2026, 10, 23, 12, 0)),
    ("today 12am", datetime(2026, 10, 22, 0, 0)), ("today 12pm", datetime(2026, 10, 22, 12, 0)),
    ("5pm", datetime(2026, 10, 22, 17, 0)), ("9am", datetime(2026, 10, 23, 9, 0)),  # the next one
    ("tomorrow", datetime(2026, 10, 23, 9, 0)), ("in 2 hours", datetime(2026, 10, 22, 16, 30)),
    ("in 30 min", datetime(2026, 10, 22, 15, 0)), ("in 3 days", datetime(2026, 10, 25, 9, 0)),
    ("2026-10-30 09:00", datetime(2026, 10, 30, 9, 0)), ("2026-10-30T18:45", datetime(2026, 10, 30, 18, 45)),
    ("04-15-2027 10am", datetime(2027, 4, 15, 10, 0)), ("11/2 at 5pm", datetime(2026, 11, 2, 17, 0)),
    ("tomorrow 25:00", None), ("tomorrow 13pm", None), ("blah 9am", None), ("blah", None), ("", None),
    ("in 99999999999 hours", None), *((text, None) for text in OUT_OF_RANGE),
])
def test_natural_times(text, expected):
    assert dates.parse_when(text, AT) == expected


def test_in_hours_counts_real_hours_across_a_clock_change(new_york):
    when = dates.parse_when("in 2 hours", datetime(2026, 11, 1, 0, 30))  # 00:30 EDT; two hours on is 01:30 EST
    assert when.astimezone() == datetime(2026, 11, 1, 6, 30, tzinfo=timezone.utc)
    assert dates.parse_when("in 30 min", datetime(2026, 11, 1, 1, 50, fold=1)) == datetime(2026, 11, 1, 2, 20)


def test_feb_29_means_the_next_one():
    assert dates.parse("feb 29", date(2027, 10, 1)) == date(2028, 2, 29)
    assert dates.parse("feb 29", date(2026, 10, 1)) == date(2028, 2, 29)
    assert dates.parse("feb 29", date(2028, 1, 1)) == date(2028, 2, 29)
    assert dates.parse("feb 29 2027", date(2026, 10, 1)) is None
