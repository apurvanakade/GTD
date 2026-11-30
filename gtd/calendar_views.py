"""The calendar: month, week (or two) and Agenda; a task dragged to another day."""
import os
from collections import defaultdict
from datetime import date, timedelta

from flask import abort, make_response, render_template, request

import dates
import db
import extcal
import recur
from .core import app, conn, fetch_or_back, short_date, today
from .lists import filtered


CALENDARS = extcal.parse_config(os.environ.get("GTD_CALENDARS"))  # [(name, ics url)] shown on the calendar


def sunday(d):
    """The Sunday starting d's calendar week."""
    return d - timedelta(days=(d.weekday() + 1) % 7)


@app.post("/tasks/<int:id>/due")
def task_due(id):
    """The calendar's drag-and-drop moves an open task to the day it was dropped on."""
    c = conn()
    t = db.get_task(c, id) or abort(404)
    try:
        due = date.fromisoformat(request.form.get("due_date", "")).isoformat()
    except ValueError:
        abort(400)
    if t["state"] != "open":
        abort(400)
    db.update_task(c, id, today=today(), due_date=due)
    return fetch_or_back("calendar_view")


def calendar_page(view, **context):
    """calendar.html with ‹ This week › and ‹ This month ›'s targets, remembering `view` (month, week, 2weeks or
    agenda) in the `cal_view` cookie, which a bare /calendar opens."""
    resp = make_response(render_template("calendar.html", this_week=sunday(today()).isoformat(),
                                         this_month=today().strftime("%Y-%m"), **context))
    resp.set_cookie("cal_view", view, max_age=365 * 86400, samesite="Lax")
    return resp


def shown_on_calendar(d):
    """Whether the calendar can show day `d`, else it shows today: up to dates.LAST_YEAR, as dates.parse() reads, and
    not in the first month of year 1, so the weeks around it and ‹ › can always be worked out."""
    return date(1, 2, 1) <= d and d.year <= dates.LAST_YEAR


@app.route("/calendar")
def calendar_view():
    week = None
    # A bare /calendar opens the last view used (cookie `cal_view`); an explicit ?w=, ?m= or ?view=agenda sets it.
    # ?n=2 makes the week view two weeks (this one and the next), for planning.
    cookie = request.cookies.get("cal_view")
    if request.args.get("view") == "agenda" or (not {"w", "m"} & request.args.keys() and cookie == "agenda"):
        return agenda_view()
    if "w" in request.args or ("m" not in request.args and cookie in ("week", "2weeks")):
        span = 2 if request.args.get("n") == "2" or ("w" not in request.args and cookie == "2weeks") else 1
        try:
            week = date.fromisoformat(request.args.get("w", ""))
        except ValueError:
            week = today()
        if not shown_on_calendar(week):
            week = today()
        week = sunday(week)
        first = week.replace(day=1)
        start, end = week, week + timedelta(days=7 * span - 1)
    else:
        span = 0
        try:
            first = date.fromisoformat(request.args.get("m", "") + "-01")
        except ValueError:
            first = today().replace(day=1)
        if not shown_on_calendar(first):
            first = today().replace(day=1)
        last = recur.add_months(first, 1) - timedelta(days=1)
        start, end = sunday(first), sunday(last) + timedelta(days=6)
    by_day = defaultdict(list)  # iso date -> [task]; a repeat shows only on its due date, no future copies
    for t in filtered(db.dated_tasks(conn(), start, end)):
        by_day[t["due_date"]].append(t)
    calendars = app.config.get("CALENDARS", CALENDARS)
    events, cal_errors = extcal.events(calendars, start, end)
    weeks = [[start + timedelta(days=7 * w + i) for i in range(7)] for w in range(((end - start).days + 1) // 7)]
    if week:
        prev, next_ = ((week + timedelta(days=d)).isoformat() for d in (-7, 7))
    else:
        prev, next_ = (recur.add_months(first, d).strftime("%Y-%m") for d in (-1, 1))
    return calendar_page(("2weeks" if span == 2 else "week") if week else "month", agenda=None, day=None, first=first,
                         week=week, span=span, end=end, weeks=weeks, by_day=by_day, events=events,
                         calendars=[name for name, _ in calendars], cal_errors=dict(cal_errors), prev=prev, next=next_)


@app.template_filter()
def agenda_split(tasks, day):
    """The Agenda's lists. Today's: (Overdue, due before today), (Today, due today). Another day's: that day's alone."""
    if day != today():
        return [(short_date(day), tasks)]
    iso = day.isoformat()
    return [("Overdue", [t for t in tasks if t["due_date"] < iso]), ("Today", [t for t in tasks if t["due_date"] == iso])]


def agenda_view():
    """The calendar's Agenda: every open task due today or overdue, from every list, oldest due first.
    ?d= shows another day instead (‹ Today › step it): the open tasks due that day."""
    try:
        day = date.fromisoformat(request.args.get("d", ""))
    except ValueError:
        day = today()
    if not shown_on_calendar(day):
        day = today()
    c = conn()
    tasks = db.agenda(c, day) if day == today() else db.dated_tasks(c, day, day)
    return calendar_page("agenda", agenda=filtered(tasks), day=day, week=None, span=0,
                         prev=(day - timedelta(days=1)).isoformat(), next=(day + timedelta(days=1)).isoformat())
