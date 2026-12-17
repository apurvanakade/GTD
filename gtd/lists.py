"""The lists: Inbox, Next, Waiting, Someday, Reference, Done and search; the context filter (filtered()) and its
routes; the "Show completed" toggle."""
from datetime import timedelta
from urllib.parse import urlsplit

from flask import abort, flash, g, get_flashed_messages, redirect, render_template, request, url_for

import db
from .core import (FILTERED_VIEWS, OVERLAYS, all_contexts, app, back, chosen_contexts, conn, fetch_or_back, form_ids, form_value,
                   horizon_url, local_date, midnight, today, warn)
from .forms import CATEGORY_LEAD, context_name, contexts_from_form, task_fields_from_form

DONE_DAYS = 7  # Done lists what was closed in this many days, today included


@app.route("/nav")
def nav():
    """Just the nav, for refreshing its dots after a change made in place (refreshNav() in static/net.js)."""
    return render_template("_nav.html")


@app.route("/")
def home():
    return redirect(url_for("next_view"))


@app.route("/inbox")
def inbox():
    """One task list: the inbox items, and the someday tasks whose tickler date has come, back to be decided."""
    return render_template("inbox.html", tasks=db.inbox_list(conn(), today()))


@app.route("/next")
def next_view():
    done, tasks = completed(), filtered(db.next_list(conn()))
    return render_template("next.html", tasks=tasks, groups=context_groups(tasks),
                           **{**done, "done_tasks": filtered(done["done_tasks"])})


def context_groups(tasks):
    """Next's sub-lists (Allen's @calls, @home): one per context, in the contexts' order, then "No context", each as
    (key, context name or None, rows) in the list's order. A task is in one band only: its first context's, or with
    the filter on, its first ticked context's, so a filtered page shows only the ticked contexts' bands. The key (its
    fold's memory) is `x:` and the name, a context's name being unique whatever the case; `none` for no context."""
    chosen = {x["name"].lower() for x in chosen_contexts()}
    order = [x["name"] for x in all_contexts() if not chosen or x["name"].lower() in chosen]
    place = {n.lower(): i for i, n in enumerate(order)}
    groups = {}
    for t in tasks:
        mine = [place[n.lower()] for n in (t["contexts"] or "").split() if n.lower() in place]
        groups.setdefault(min(mine) if mine else len(order), []).append(t)
    return [(f"x:{order[i].lower()}", order[i], groups[i]) if i < len(order) else ("none", None, groups[i])
            for i in sorted(groups)]


@app.route("/waiting")
def waiting():
    """Waiting tasks, H0's and project steps, in one dragged order: a project waits by a waiting step."""
    c = conn()
    return render_template("waiting.html", tasks=filtered(db.tasks_with_step(c, "waiting")))


def hide_tickled(rows):
    """Someday's tasks without those tickled to a later date, unless ?tickled=1 asks for them,
    and the template variables for that toggle."""
    later = lambda x: x["tickle_on"] and x["tickle_on"] > today().isoformat()
    show = request.args.get("tickled") == "1"
    return ([x for x in rows if show or not later(x)],
            {"tickled": sum(map(bool, map(later, rows))), "show_tickled": show, "tickled_url": toggle_url(show, "tickled")})


@app.route("/someday")
def someday():
    """H0's someday tasks; what's tickled to a later date is out of sight until then."""
    tasks, toggle = hide_tickled(db.someday_tasks(conn()))
    return render_template("someday.html", tasks=tasks, groups=someday_groups(tasks),
                           **toggle)


def someday_groups(tasks):
    """Someday's sub-lists (Allen's themed someday lists): one per category, A to Z, then "Other" for those with none,
    each as (key, name, rows) in the list's order. A row's label is its bare title, since its band names the category.
    The key (its fold's memory) is `c:` and the casefolded name, unique as a category has one spelling whatever the
    case (db.set_task_category()); `none` for "Other", so a category named "Other" is a band of its own."""
    groups = {}
    for t in tasks:
        groups.setdefault(t["category"] or "", []).append({**dict(t), "label": t["title"]})
    names = sorted(groups, key=lambda n: (not n, n.casefold()))
    return [(f"c:{n.casefold()}" if n else "none", n or "Other", groups[n]) for n in names]


@app.post("/someday/add")
def someday_add():
    """The review's new ideas: an H0 someday task."""
    if form_value("title"):
        fields = task_fields_from_form(fixed={"project_id": None, "ground": 1, "step": "someday"})
        db.add_task(conn(), fields.pop("title"), today=today(), **fields)
    return back("someday")


def filtered(tasks):
    """These tasks minus those in none of the checked contexts; all of them with none checked. Every task the page
    lists, shown or not, is noted for the context menu's counts (`page_tasks`)."""
    g.page_tasks = g.get("page_tasks", set()) | {t["id"] for t in tasks}
    chosen = chosen_contexts()
    if not chosen:
        return tasks
    keep = db.tasks_in_contexts(conn(), [x["id"] for x in chosen])
    shown = [t for t in tasks if t["id"] in keep]
    g.hidden_by_filter = g.get("hidden_by_filter", 0) + len(tasks) - len(shown)
    return shown


def stay_in_view(fields):
    """A task added on a filtered list takes the checked contexts, or it would vanish as it's added. A @mark wins; if
    that leaves it hidden, it says so. True when it gave the task the filter's contexts."""
    if urlsplit(request.referrer or "").path not in map(url_for, FILTERED_VIEWS):
        return
    chosen = [x["name"] for x in chosen_contexts()]
    if chosen and "contexts" not in fields:
        fields["contexts"] = chosen
        return True
    elif chosen and not {n.lower() for n in fields["contexts"]} & {n.lower() for n in chosen}:
        warn(f"Added @{' @'.join(fields['contexts'])}, but the filter hides it.")  # once, for several lines


@app.post("/tasks/<int:id>/contexts")
def task_contexts(id):
    """The task page's context picks."""
    db.get_task(conn(), id) or abort(404)
    db.set_task_contexts(conn(), id, contexts_from_form())
    return fetch_or_back()


@app.post("/contexts/order")
def contexts_order():
    """Site info's list, dragged."""
    db.reorder_contexts(conn(), form_ids())
    return fetch_or_back()


@app.post("/contexts/<int:id>/rename")
def context_rename(id):
    """Site info's name box, in the background: a name another context has merges into that one. Answers what the row
    now is."""
    x = db.get_context(conn(), id) or abort(404)
    name = context_name(request.form.get("name"))
    if not form_value("name"):
        warn("A context needs a name.")
    x = db.get_context(conn(), db.rename_context(conn(), id, name) if name else id)
    return {"id": x["id"], "name": x["name"], "open": x["open"], "flashes": get_flashed_messages()}


@app.post("/contexts/<int:id>/delete")
def context_delete(id):
    """Site info's ✕, once confirmed: its tasks stay."""
    db.get_context(conn(), id) or abort(404)
    db.delete_context(conn(), id)
    return fetch_or_back()


def toggle_url(show, arg="done"):
    """This page's URL with ?done (or another flag) flipped, keeping other query args."""
    args = {k: v for k, v in request.args.items()
            if k != arg and k not in request.view_args and k not in dict(OVERLAYS)}  # not reopening an overlay
    flip = {} if show else {arg: 1}
    return url_for(request.endpoint, **request.view_args, **flip, **args)


def completed(abandoned=False, **filters):
    """Template variables for the "Show completed" toggle (?done=1): the done tasks, newest completion first, and with
    abandoned=True the abandoned ones too, listed below them."""
    show = request.args.get("done") == "1"
    return {"show_done": show, "done_tasks": db.done_tasks(conn(), **filters) if show else [],
            "abandoned_tasks": db.done_tasks(conn(), state="abandoned", **filters) if show and abandoned else [],
            "toggle_url": toggle_url(show)}


@app.route("/reference")
def reference():
    return render_template("reference.html", items=db.references(conn()))


@app.post("/reference/add")
def reference_add():
    title = form_value("title")
    if title:  # a new item opens at once, so its details can go straight in
        return redirect(url_for("reference_view", id=db.add_reference(conn(), title)))
    return back("reference")


@app.route("/reference/<int:id>", methods=["GET", "POST"])
def reference_view(id):
    c = conn()
    r = db.get_reference(c, id) or abort(404)
    if request.method == "POST":  # Enter's hidden Save: title and notes are autosave's, with its conflict check
        return back("reference")
    if not request.args.get("embed"):  # opens over Reference, like a task over its list
        return redirect(url_for("reference", reference=id))
    return render_template("reference_item.html", r=r, up=url_for("reference"))


@app.post("/reference/<int:id>/to-inbox")
def reference_to_inbox(id):
    """↩: needs action after all, so back to the inbox as a task, the reverse of filing one to Reference: a title's
    `Category: ` lead (a filed task's label) is its category again. From its page the frame shows the task, to clarify."""
    c = conn()
    r = db.get_reference(c, id) or abort(404)
    title, category = r["title"], None
    if m := CATEGORY_LEAD.match(title):
        category, title = m.groups()
    tid = db.reference_to_inbox(c, id, title, category)
    flash(f"In the inbox: {db.get_task(c, tid)['label']}")
    if request.args.get("embed"):
        return redirect(url_for("task_view", id=tid, embed=request.args["embed"]))
    return back("reference")


@app.post("/reference/<int:id>/delete")
def reference_delete(id):
    db.delete_reference(conn(), id)
    return redirect(url_for("reference"))


@app.route("/done")
def done():
    """The last DONE_DAYS days' closed projects and tasks (a repeat's latest only), done ones split by done_bands."""
    c = conn()
    since = midnight(today() - timedelta(days=DONE_DAYS - 1))
    closed = lambda state: dict(projects=db.closed_projects(c, state, limit=-1, since=since),
                                tasks=db.done_tasks(c, limit=-1, state=state, since=since, once=True))
    return render_template("done.html", done=closed("done"), abandoned=closed("abandoned"))


@app.template_filter()
def done_bands(closed):
    """Done's rows as (key, label, [(is_project, row)]), Today then Past week, projects first; empty ones left out."""
    rows = [(True, p) for p in closed["projects"]] + [(False, t) for t in closed["tasks"]]
    now = [r for r in rows if local_date(r[1]["completed_at"]) >= today().isoformat()]
    out = [("today", "Today", now), ("week", "Past week", [r for r in rows if r not in now])]
    return [b for b in out if b[2]]


@app.route("/search")
def search():
    q = (request.args.get("q") or "").strip()
    results = db.search(conn(), q) if q else None
    capped = bool(results) and any(len(rows) >= db.SEARCH_LIMIT for rows in results.values())
    return render_template("search.html", q=q, results=results, capped=capped, limit=db.SEARCH_LIMIT)


@app.route("/search/suggest")
def search_suggest():
    """JSON for the search box's dropdown: [{title, url, kind, meta}]."""
    out = []
    for kind, r in db.suggest(conn(), request.args.get("q") or ""):
        if kind == "task":
            out.append({"title": r["title"], "url": url_for("task_view", id=r["id"]),
                         "kind": r["state"] if r["state"] != "open" else "inbox" if r["inbox"] else r["step"],  # next, waiting, later, someday
                         "meta": r["project_title"] or ""})
        elif kind == "project":
            out.append({"title": r["title"], "url": url_for("project_view", id=r["id"]), "kind": "project",
                        "meta": "" if r["state"] == "open" else r["state"]})
        elif kind == "reference":
            out.append({"title": r["title"], "url": url_for("reference_view", id=r["id"]), "kind": "reference",
                        "meta": ""})
        else:
            out.append({"title": r["title"], "url": horizon_url(r), "kind": r["level"], "meta": ""})
    return out
