"""The timer. Every time entry belongs to a task. Times are stored in UTC and shown in local time."""
from datetime import datetime, timedelta

from flask import abort, flash, render_template, session

import db
from .core import app, back, conn, form_value, local_input, midnight, now, today


@app.route("/timer")
def timer_view():
    c = conn()
    monday = midnight(today() - timedelta(days=today().weekday()))
    return render_template("timer.html", entries=db.time_entries(c), open_tasks=db.open_tasks(c),
                           day=db.week_totals(c, midnight(today()), now()),
                           week=db.week_totals(c, monday, now()))


@app.post("/timer/start")
def timer_start():
    """Time the open task with this title, or capture it to the inbox first: everything timed is in the system."""
    c, title = conn(), form_value("title")
    if not title:
        return back("timer_view")
    t = next((t for t in db.open_tasks(c) if title.lower() in (t["label"].lower(), t["title"].lower())), None)
    with db.transaction(c):
        tid = t["id"] if t else db.add_task(c, title, today=today())
        db.timer_start(c, tid, now())
    if not t:
        flash(f"Captured to inbox: {title}")
    return back("timer_view")


@app.post("/tasks/<int:id>/start")
def task_start(id):
    t = db.get_task(conn(), id) or abort(404)
    if t["state"] == "open":
        db.timer_start(conn(), id, now())
    return back()


@app.post("/timer/stop")
def timer_stop():
    db.timer_stop(conn(), now())
    return back("timer_view")


@app.post("/timer/dismiss")
def timer_dismiss():
    """× on a stopped timer's pill: gone until another stretch is stopped."""
    e = db.timer_last(conn())
    if e:
        session["pill_dismissed"] = e["id"]
    return back("timer_view")


@app.post("/timer/<int:id>")
def entry_edit(id):
    """Only fields changed from what the form showed are saved, so untouched times keep their seconds.
    Setting an end time on the running entry stops it."""
    c = conn()
    e = db.get_entry(c, id) or abort(404)
    fields = {}
    try:
        for name, col in (("start", "start_time"), ("end", "end_time")):
            raw = form_value(name)
            if raw and raw != (e[col] and local_input(e[col])):
                t = datetime.fromisoformat(raw).astimezone()  # the form's time is local
                if t > now():
                    raise ValueError("That time is in the future.")
                fields[col] = db.iso(t)
    except ValueError as err:
        flash(str(err) if "future" in str(err) else "Didn't understand that time.")
        return back("timer_view")
    start, end = fields.get("start_time", e["start_time"]), fields.get("end_time", e["end_time"])
    if end and end < start:
        flash("The end is before the start.")
        return back("timer_view")
    db.update_entry(c, id, **fields)
    return back("timer_view")


@app.post("/timer/<int:id>/delete")
def entry_delete(id):
    db.delete_entry(conn(), id)
    return back("timer_view")
