"""Natural-language dates: "tomorrow", "saturday", "next week", "in 3 days", "oct 30", "4/15", "04-15-2027" (month
first) or ISO "2026-10-30".
Reminder times add a time of day: "tomorrow 9am", "fri 14:00", "in 2 hours"."""
import calendar
import re
from datetime import date, datetime, time, timedelta

from recur import add_months

WEEKDAYS = {name.lower(): i for i, name in enumerate(calendar.day_name)}
WEEKDAYS.update({name.lower(): i for i, name in enumerate(calendar.day_abbr)})
WEEKDAYS["tues"], WEEKDAYS["thur"], WEEKDAYS["thurs"] = 1, 3, 3
MONTHS = {name.lower(): i for i, name in enumerate(calendar.month_name) if name}
MONTHS.update({name.lower(): i for i, name in enumerate(calendar.month_abbr) if name})
MONTHS["sept"] = 9
IN = re.compile(r"^in\s+(\d+)\s+(day|week|month|year)s?$")
IN_TIME = re.compile(r"^in\s+(\d+)\s+(minute|min|hour|hr)s?$")
# A time of day: "9am", "9:15 pm", "14:00", "noon". Bare "9" isn't one, so "oct 30" stays a date.
CLOCK = r"(noon|midnight|(\d{1,2})(?::(\d{2}))?\s*(am|pm)|(\d{1,2}):(\d{2}))"
TIME_LAST = re.compile(rf"(?:^|\s)(?:at\s+)?{CLOCK}$")
TIME_FIRST = re.compile(rf"^{CLOCK}(?:\s|$)")
DEFAULT_TIME = time(9, 0)  # a reminder given only a date
MONTH_DAY = re.compile(r"^(?:([a-z]+)\s+(\d{1,2})|(\d{1,2})\s+([a-z]+))(?:st|nd|rd|th)?(?:,?\s+(\d{4}))?$")
NUMERIC = re.compile(r"^(\d{1,2})([/-])(\d{1,2})(?:\2(\d{4}|\d{2}))?$")  # month first: 4/15, 04-15-2027, 4/15/27
LAST_YEAR = 3000  # later reads as a typo, and leaves a repeat room to step forward


def _dated(month, day, year, today):
    """That date, or None if there's no such day. No year means the next one: "jan 5" in October is next January,
    "feb 29" the next leap year's."""
    if year:
        try:
            return date(year, month, day)
        except ValueError:
            return None
    for y in range(today.year, today.year + 5):
        try:
            if (d := date(y, month, day)) >= today:
                return d
        except ValueError:
            pass
    return None


def parse(text, today):
    """Return a date, or None if the text isn't understood or is out of range. Weekdays mean the next one after today."""
    try:
        d = _parse(text, today)
    except (OverflowError, ValueError):
        return None
    return d if d and d.year <= LAST_YEAR else None


def _parse(text, today):
    s = " ".join((text or "").lower().replace("next ", "next_").split())
    if not s:
        return None
    try:
        return date.fromisoformat(s)
    except ValueError:
        pass
    if s == "today":
        return today
    if s == "tomorrow":
        return today + timedelta(days=1)
    if s == "yesterday":
        return today - timedelta(days=1)
    if s == "next_week":
        return today + timedelta(days=7 - today.weekday())  # next Monday
    if s == "next_month":
        return add_months(today, 1)
    if s.startswith("next_") and s[5:] in WEEKDAYS:
        s = s[5:]
    if s in WEEKDAYS:
        return today + timedelta(days=(WEEKDAYS[s] - today.weekday() - 1) % 7 + 1)
    m = IN.match(s)
    if m:
        n, unit = int(m.group(1)), m.group(2)
        if unit == "day":
            return today + timedelta(days=n)
        if unit == "week":
            return today + timedelta(weeks=n)
        return add_months(today, n * (12 if unit == "year" else 1))
    m = MONTH_DAY.match(s)
    if m:
        month = MONTHS.get(m.group(1) or m.group(4))
        day = int(m.group(2) or m.group(3))
        if month:
            return _dated(month, day, int(m.group(5)) if m.group(5) else None, today)
    m = NUMERIC.match(s)
    if m:
        year = m.group(4) and int(m.group(4))
        return _dated(int(m.group(1)), int(m.group(3)), year and (year + 2000 if year < 100 else year), today)
    return None


def _clock(m):
    if m.group(1) in ("noon", "midnight"):
        return time(12 if m.group(1) == "noon" else 0, 0)
    if m.group(4):
        h, mi = int(m.group(2)), int(m.group(3) or 0)
        if not 1 <= h <= 12 or mi > 59:
            return None
        return time(h % 12 + (12 if m.group(4) == "pm" else 0), mi)
    h, mi = int(m.group(5)), int(m.group(6))
    return time(h, mi) if h < 24 and mi < 60 else None


def parse_when(text, now):
    """Return a naive local datetime for a reminder, or None. `now` is naive local time. A date alone means
    DEFAULT_TIME; a time alone means the next one; "in N minutes|hours" counts from now."""
    try:
        when = _parse_when(text, now)
    except (OverflowError, ValueError):
        return None
    return when if when and when.year <= LAST_YEAR else None


def _later(now, delta):
    """Naive local `now` plus `delta` of real time, as naive local time: across a clock change the wall clock moves
    by more or less. `fold` marks the second of a repeated hour, so astimezone() reads it right."""
    at = now.astimezone() + delta
    local = at.astimezone().replace(tzinfo=None)
    return local if local.astimezone() == at else local.replace(fold=1)


def _parse_when(text, now):
    s = " ".join(re.sub(r"(\d)t(\d)", r"\1 \2", (text or "").lower()).split())  # ISO "2026-10-30T09:00"
    if not s:
        return None
    m = IN_TIME.match(s)
    if m:
        return _later(now, timedelta(minutes=int(m.group(1)) * (60 if m.group(2) in ("hour", "hr") else 1)))
    m = TIME_LAST.search(s) or TIME_FIRST.match(s)
    if not m:
        day = parse(s, now.date())
        return datetime.combine(day, DEFAULT_TIME) if day else None
    t = _clock(m)
    rest = (s[:m.start()] + " " + s[m.end():]).strip()
    if t is None:
        return None
    if not rest:
        when = datetime.combine(now.date(), t)
        return when if when > now else when + timedelta(days=1)
    day = parse(rest, now.date())
    return datetime.combine(day, t) if day else None
