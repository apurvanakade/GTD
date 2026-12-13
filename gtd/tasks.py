"""Tasks: every add form (capture()), filing by drop panel and nav tab (task_move(), task_to_tab(), file_task()),
the task page (task_view()) and its buttons."""
from datetime import date, timedelta
from urllib.parse import urlsplit

from flask import abort, flash, g, get_flashed_messages, redirect, render_template, request, session, url_for

import db
from .core import (WHEN, app, back, conn, fetch_or_back, fetched, form_ids, form_value, local_date, local_minute,
                   new_project_made, now, short_date, today)
from .forms import (H0_STEPS, TARGETS, bookmark, on_calendar, orphaned, resolve_project, task_fields_from_form,
                    title_lines)
from .smart_add import read_later, readable
from .lists import stay_in_view
from .projects import project_home


SERIES_ENTRIES = 100  # a repeat's page: its other instances' latest entries


@app.get("/capture")
def capture_page():
    """The bookmarklet's popup (bookmarklet() in base.html's ? overlay): capture from any web page, its link too."""
    return render_template("capture.html", embed="popup", url=request.args.get("url", ""),
                           page_title=request.args.get("title", ""))


def landing(t):
    """Where a new task is listed, as (its name, the pages listing it)."""
    if t["inbox"]:
        return "the inbox", {url_for("inbox")}
    pages = {url_for("calendar_view")} if t["due_date"] else set()
    if t["step"] == "waiting":
        pages.add(url_for("waiting"))
    if t["project_id"]:
        if t["step"] == "next" and not t["due_date"] and t["project_state"] == "open":
            pages.add(url_for("next_view"))  # Next lists open projects' undated next actions too
        return t["project_title"], pages | {url_for("project_view", id=t["project_id"])}
    if t["step"] == "next":
        return ("the calendar", pages) if t["due_date"] else ("Next", {url_for("next_view")})
    target = TARGETS[H0_STEPS[t["step"]]]
    return target.name, pages | {url_for(target.endpoint)}


@app.post("/capture")
def capture():
    """Every task add form (the task lists' line, the capture dialog and popup, a project page's, the calendar's line
    and its day dialog), and Journal's plain POST: the task goes where its File to and Step put it, the inbox when File
    to is blank. A title of several lines (title_lines()) adds a task a line, in the order typed, each with its own
    marks and the form's boxes. A title smart add reads (readable()) is read by the page's JS (task_read()), or for a
    client that isn't a browser, with no JS, on a thread of its own (read_later())."""
    c = conn()
    lines = title_lines()
    if not (lines or form_value("link")):  # nothing to add: answer before reading the form
        return {"flashes": [], "warned": False, "reads": []} if fetched() else back()
    here = urlsplit(request.referrer or "").path
    added = {}  # where each new task went, unless the page lists it: {place: [what was added there]}
    reads = []  # the new tasks' ids whose titles are to be read in plain words (task_read())
    made = None  # a project "＋ New project…" made for the first line: the others join it
    with db.transaction(c):
        for typed in reversed(lines or [None]):  # each goes on top: the last first keeps the order typed
            fields = task_fields_from_form(title=typed)
            bookmark(fields)
            if made:
                fields.pop("new_project", None)
                fields["project_id"] = made
            elif fields.get("new_project"):
                made = resolve_project(fields)["project_id"]
            id = db.add_task(c, fields.pop("title"), today=today(), **fields)
            t = db.get_task(c, id)
            place, pages = landing(t)
            if here in pages and stay_in_view(fields):  # on a filtered list showing it: the filter's contexts
                db.set_task_contexts(c, id, fields["contexts"])
                t = db.get_task(c, id)
            if here not in pages:  # else the page shows it
                parts = [t["label"]]
                if fields.get("due_date"):
                    parts.append(f"due {fields['due_date']}")
                if fields.get("recur"):
                    parts.append(f"↻ {fields['recur']}")
                if fields.get("remind_at"):
                    parts.append(f"reminder {local_minute(fields['remind_at'], WHEN)}")
                parts += [f"@{name}" for name in (t["contexts"] or "").split()]
                added.setdefault(place, []).insert(0, " · ".join(parts))
            if readable(typed):
                reads.insert(0, id)
    for place, what in added.items():
        flash(f"Added to {place}: {'; '.join(what)}")
    if not fetched() and "Sec-Fetch-Site" not in request.headers:  # not a browser (Journal): no JS will ask
        for id in reads:
            read_later(id)
        reads = []
    if fetched():  # the capture dialog, in the background: whatever is open under it stays
        return {"flashes": get_flashed_messages(), "warned": g.get("warned", False), "reads": reads}
    if reads:  # the page the form goes back to asks (base.html's data-read)
        session["read"] = [*session.get("read", []), *reads][-20:]
    return back()


def dropped():
    """A drop's answer (task_move(), task_to_tab()), to a fetch: 204, or the flashes as JSON for it to toast; with
    `reload` (a page that redraws itself) always 204, the flashes waiting for the redrawn page."""
    flashes = [] if request.form.get("reload") else get_flashed_messages()
    return {"flashes": flashes} if flashes else ("", 204)


@app.post("/tasks/move")
def task_move():
    """The drop panel on every task list: move the dropped open tasks (one row, or several shift-selected, in page
    order) to a task tab (H0's Next, Waiting or Someday: that step), a project (a new one too) or Reference, all or
    none. Into a project a task lands as a later step, since the project picks its next; a waiting task stays
    waiting. Dropped where it already is, nothing changes. Called by fetch, which updates the
    page itself: 204, or the flashes (on_calendar()) as JSON for it to toast. A page that redraws itself instead posts `reload`: always
    204, and the redrawn page shows them."""
    c = conn()
    tasks = [db.get_task(c, id) for id in request.form.getlist("id", type=int)]
    if not tasks or not all(t and t["state"] == "open" for t in tasks):  # e.g. a stale tab: finished since
        abort(400)
    if request.form.get("project_id") == "reference":  # not actionable: kept as a reference item instead
        db.task_to_reference(c, [t["id"] for t in tasks], now())
        return dropped()
    target = TARGETS.get(request.form.get("project_id"))
    h0_step = target and target.step  # a task tab: that H0 step
    with db.transaction(c):
        if h0_step:
            project_id = None
        else:
            fields = resolve_project(task_fields_from_form())
            if orphaned(fields.get("project_id"), fields.get("ground")):
                abort(400)
            project_id = fields["project_id"]
        for t in reversed(tasks):  # each goes to the top of its list: the last first keeps the page's order
            file_task(c, t, project_id, h0_step)
    return dropped()


def file_task(c, t, project_id, step=None):
    """File open task `t`, as a drop on the drop panel or a nav tab does, saying if it went to the calendar.
    Into project `project_id`: there as `step`, or, coming from elsewhere, a later step (its next isn't this project's),
    unless it's waiting. With no project: an H0 task of `step` (next, waiting or someday). Already there, nothing
    changes, but a tickled someday task (back in the Inbox) filed this way loses its tickler, which has done its job:
    to Someday it goes back to sleep, undated, and elsewhere its past date isn't a due date to be overdue on."""
    tickled = t["step"] == "someday" and t["due_date"] and t["due_date"] <= today().isoformat()
    if project_id:
        if project_id != t["project_id"]:
            fields = {"project_id": project_id, "ground": 0, "step": step or ("waiting" if t["step"] == "waiting" else "later")}
        elif step and step != t["step"]:
            fields = {"step": step}
        else:
            return
    elif t["ground"] and t["step"] == step and not tickled:
        return
    else:
        fields = {"project_id": None, "ground": 1, "step": step}
    if tickled:
        fields["due_date"] = None
    db.update_task(c, t["id"], today=today(), **fields)
    on_calendar(t, db.get_task(c, t["id"]))


@app.get("/tasks/file-to")
def file_to():
    """The File to menu a task row's → opens (places('menu') in _task.html, static/filemenu.js): the drop panel's places, filed
    to through task_move()."""
    return render_template("file_menu.html")


@app.post("/tasks/to/<any(timer, inbox, next, waiting, someday, done, reference):tab>")
def task_to_tab(tab):
    """Open task rows dropped on a nav tab (static/lists.js), all or none, as that tab means it: Timer times it (one
    task), Inbox sends it back to be clarified (↩), Next and Waiting make it that step, in its project if it has
    one, else H0; Someday makes it an H0 someday task (a tickled one undated, back to sleep), Done completes it,
    Reference files it there. Fetch only: 204, or the flashes as JSON; with `reload` always 204, the flashes waiting
    for the redrawn page."""
    c = conn()
    tasks = [db.get_task(c, id) for id in request.form.getlist("id", type=int)]
    if not tasks or not all(t and t["state"] == "open" for t in tasks) or (tab == "timer" and len(tasks) > 1):
        abort(400)
    with db.transaction(c):
        if tab == "timer":
            db.timer_start(c, tasks[0]["id"], now())
        elif tab == "done":
            for t in tasks:
                db.complete_task(c, t["id"], today(), now())
        elif tab == "reference":
            db.task_to_reference(c, [t["id"] for t in tasks], now())
        elif tab == "inbox":
            sent = [db.send_to_inbox(c, t["id"]) for t in reversed(tasks) if not t["inbox"]]
            if sent:
                flash(f"Back in the inbox, cleared to {'its' if len(sent) == 1 else 'their'} title and notes.")
        else:  # a project's step stays in its project as that step (a project has no someday step: it becomes H0's)
            for t in reversed(tasks):  # each arrives on top: the last first keeps the page's order
                file_task(c, t, t["project_id"] if tab != "someday" else None, tab)
    return dropped()


@app.post("/tasks/<int:id>/unsuggest")
def unsuggest(id):
    """× on a row's suggestion: turned down for good."""
    db.drop_suggestion(conn(), id)
    return fetch_or_back()


@app.post("/tasks/order")
def tasks_order():
    """A task list's drag-and-drop (Inbox, Next, Waiting, Someday) sends its task ids in their new order."""
    db.reorder_tasks(conn(), form_ids())
    return fetch_or_back()


@app.route("/tasks/<int:id>", methods=["GET", "POST"])
def task_view(id):
    c = conn()
    t = db.get_task(c, id) or abort(404)
    if request.method == "POST":
        if request.form.get("project_id") == "reference" and t["state"] == "open":  # File to's Reference: as a drop on it
            item = db.task_to_reference(c, [id], now())[0]
            return redirect(url_for("reference_view", id=item, embed=request.args.get("embed")))
        # Title and notes are autosave's, with its conflict check: a select posting this stale form leaves them.
        fields = {k: v for k, v in task_fields_from_form(t).items() if k not in ("title", "notes")}
        project_id = fields["project_id"] if "project_id" in fields else t["project_id"]
        ground = fields["ground"] if "ground" in fields else t["ground"]
        moved = fields.get("new_project") or (project_id, bool(ground)) != (t["project_id"], bool(t["ground"]))
        if moved and "step" in fields and fields["step"] == t["step"]:
            fields.pop("step")  # moved, with the step select untouched: it lands as a move does (db._fit_step())
        if not t["inbox"] and t["state"] == "open" and not fields.get("new_project"):
            orphaned(project_id, ground, say="this")
        with db.transaction(c):
            db.update_task(c, id, today=today(), **resolve_project(fields))
        on_calendar(t, db.get_task(c, id))
        if fetched():  # a field saved in the background: its messages, and how the boxes read (static/fields.js shows them, so
            saved = db.get_task(c, id)  # words like "3pm" aren't read again, later, by the next post of this form)
            shown = {"due_date": saved["due_date"], "remind_at": local_minute(saved["remind_at"]), "category": saved["category"]}
            return {"flashes": get_flashed_messages(), "saved": {k: v or "" for k, v in shown.items() if k in fields}}
        return redirect(url_for("task_view", id=id, embed=request.args.get("embed")))
    if not request.args.get("embed"):  # a task has no page of its own: its list, with it open over it
        return redirect(task_home(t, task=id))
    up = url_for("project_view", id=t["project_id"]) if t["project_id"] else task_home(t)
    # Its time entries, all of them; a repeat's other instances' (open and done) folded under them, the latest
    # SERIES_ENTRIES (older ones are on each instance's page, through History).
    entries = db.time_entries(c, task_ids=[id], limit=None)
    others = db.time_entries(c, task_ids=db.repeat_instances(c, t), limit=SERIES_ENTRIES + 1)
    return render_template("task.html", t=t, seconds=db.task_seconds(c, id, now()), entries=entries,
                           series=others[:SERIES_ENTRIES], series_capped=len(others) > SERIES_ENTRIES,
                           series_limit=SERIES_ENTRIES, up=up, **repeat_history(c, t))


def repeat_history(c, t):
    """A repeating task's past completions for its page's tally: one (local date, seconds, task id) each, newest
    first, and how many were this week (from Monday, as the Timer's)."""
    done = [(date.fromisoformat(local_date(at)), secs, id) for at, secs, id in db.repeat_history(c, t, now())]
    monday = today() - timedelta(days=today().weekday())
    return {"history": [(short_date(d), secs, id) for d, secs, id in done],
            "this_week": sum(d >= monday for d, _, _ in done)}


def task_home(t, **args):
    """The list a task is opened over when it's reached by URL (a reminder's tap, a new tab): over its project, else
    the list it's on, else Done."""
    if t["project_id"]:
        return project_home(db.get_project(conn(), t["project_id"]), **args)
    if t["state"] != "open":
        return url_for("done", **args)
    if t["inbox"]:
        return url_for("inbox", **args)
    return url_for(TARGETS[H0_STEPS.get(t["step"], "h0")].endpoint, **args)


@app.post("/tasks/<int:id>/complete")
def complete(id):
    c = conn()
    db.get_task(c, id) or abort(404)
    db.complete_task(c, id, today(), now())
    return fetch_or_back()


@app.post("/tasks/<int:id>/done-then-project")
def complete_then_project(id):
    """✓→: finish a step and open its project, to pick the next action. The one deliberate jump."""
    c = conn()
    t = db.get_task(c, id) or abort(404)
    db.complete_task(c, id, today(), now())
    # It's pressed in a task's frame but opens a page: with no project (a stale frame), the task's list, with it open.
    return redirect(url_for("project_view", id=t["project_id"]) if t["project_id"] else task_home(t, task=id))


@app.post("/tasks/<int:id>/delete")
def delete(id):
    """Abandons the task (it stays on Done, revivable; its page stays, showing Revive); deleting a done or abandoned
    task deletes it for good, and from its overlay (a fetch) the overlay then closes (data-close, static/overlays.js)."""
    c = conn()
    t = db.get_task(c, id)
    if t and t["state"] != "open":
        db.delete_task(c, id)
    elif t:
        db.abandon_task(c, id, now())
        if not fetched():
            return back()  # an abandoned task's page still shows it, with Revive
    return ("", 204) if fetched() else redirect(url_for("done"))  # where closed tasks are listed; its page is gone


@app.post("/tasks/<int:id>/revive")
def revive(id):
    c = conn()
    t = db.get_task(c, id) or abort(404)
    if t["state"] != "open":  # already open (a stale page): nothing to say
        db.revive_task(c, id)
        flash("Revived.")
    return back()


@app.post("/tasks/<int:id>/make-next")
def make_next(id):
    c = conn()
    db.get_task(c, id) or abort(404)
    db.update_task(c, id, today=today(), step="next")
    return back()


@app.post("/tasks/<int:id>/make-later")
def make_later(id):
    """A project's next action back to a later step (an H0 task has no later: it stays next)."""
    c = conn()
    db.get_task(c, id) or abort(404)
    db.update_task(c, id, today=today(), step="later")
    return back()


@app.post("/tasks/<int:id>/to-inbox")
def to_inbox(id):
    """↩: back to the inbox to be clarified from scratch, keeping only title, category and notes (db.send_to_inbox())."""
    c = conn()
    db.get_task(c, id) or abort(404)
    if db.send_to_inbox(c, id):
        flash("Back in the inbox, cleared to its title and notes.")
    return back()


@app.post("/tasks/<int:id>/to-project")
def to_project(id):
    """⤴: more than one step after all, so a blank project (new_project_made()) titled with the task's label, with its
    notes, which then takes the task's place (db.task_to_project()). The frame shows the project, to add its steps, as
    File to's Reference shows the item."""
    c = conn()
    t = db.get_task(c, id) or abort(404)
    if t["state"] != "open":
        abort(400)
    with db.transaction(c):
        pid = new_project_made(t["label"], notes=t["notes"])
        db.task_to_project(c, id, pid, now())
    flash(f"Now a project: {db.get_project(c, pid)['title']}")
    return redirect(url_for("project_view", id=pid, embed=request.args.get("embed")))
