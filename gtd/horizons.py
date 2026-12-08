"""Horizons: purpose, vision, goals, areas, and what hangs under them."""
from flask import abort, flash, redirect, render_template, request, url_for

import db
from .core import app, back, conn, digits, fetch_or_back, form_ids, form_value, new_project_made, today
from .forms import resolve_project, task_fields_from_form, title_lines
from .tasks import landing


# An area's balance, -3 .. 3: how much attention it gets against what it needs.
BALANCE = {-3: "Far too little", -2: "Too little", -1: "A bit too little", 0: "Balanced",
           1: "A bit too much", 2: "Too much", 3: "Far too much"}

# The Horizons page's steps, top down, one card each in horizons.html: (key, level, name). Its `?level=` is the key.
HORIZON_STEPS = (("purpose", "H5", "Purpose"), ("vision", "H4", "Vision"), ("goal", "H3", "Goals"),
                 ("area", "H2", "Areas"), ("projects", "H1", "Projects"), ("ground", "H0", "Actions"))
HORIZON_KEYS = tuple(key for key, _, _ in HORIZON_STEPS)

# What a goal's or area's add line can make under it (the kind select's options).
HORIZON_ADDS = {"goal": ("project", "action"), "area": ("project", "action", "goal")}


def horizon_todo(tree):
    """{step: how many things on its card want attention}: an empty purpose or vision note, an area with no vision
    line, a goal or area with a ⚠, an open project or an H0 action serving nothing."""
    blank = lambda h: not (h["notes"] or "").strip()
    return {"purpose": int(blank(tree["purpose"])),
            "vision": int(blank(tree["vision"])) + sum(not a["h"]["vision"] for a in tree["areas"]),
            "goal": sum(bool(g["warning"]) for g in tree["goals"]),
            "area": sum(bool(a["warning"]) for a in tree["areas"]),
            "projects": sum(p["horizon_id"] is None for p in tree["projects"]),
            "ground": sum(t["horizon_id"] is None for t in tree["tasks"])}


@app.route("/horizons")
def horizons_view():
    """Steps down the left (H5 … H0, each with what wants attention counted), one card on the right: `?level=`. A bare
    or unknown one redirects to the first with something to do, else purpose, so the URL (and so the Referer every
    action on the card returns to, `back()`) always names the card: fixing its last ⚠ doesn't jump to another."""
    c = conn()
    tree = db.horizon_tree(c)
    todo = horizon_todo(tree)
    step = request.args.get("level")
    if step not in HORIZON_KEYS:
        step = next((key for key in HORIZON_KEYS if todo[key]), "purpose")
        return redirect(url_for("horizons_view", **{**request.args, "level": step}))
    return render_template("horizons.html", balance_words=BALANCE, steps=HORIZON_STEPS, keys=HORIZON_KEYS, step=step,
                           tree=tree, todo=todo, adds=HORIZON_ADDS)


@app.post("/horizons/<int:id>/add")
def horizon_add(id):
    """A goal's or area's add line on Horizons: a new project (`kind=project`), H0 next action (`action`) or,
    under an area, goal (`goal`), already linked here. The action's File to and Step are preset to H0 next: adding it
    here is the decision to do it. A title of several lines adds one a line (title_lines()), in the order typed."""
    c = conn()
    h = db.get_horizon(c, id) or abort(404)
    kind = request.form.get("kind")
    if kind not in HORIZON_ADDS.get(h["level"], ()):
        abort(400)
    made = None  # a project "＋ New project…" made for the first action: the others join it
    with db.transaction(c):
        for title in reversed(title_lines()):  # each goes on top: the last first keeps the order typed
            if kind == "project":
                db.link_project(c, new_project_made(title), id)
            elif kind == "goal":
                db.set_goal_area(c, db.add_horizon(c, "goal", title), id)
            else:  # filed as its File to and Step say (H0 next, preset); only an H0 task hangs here
                fields = task_fields_from_form(title=title)
                if made:
                    fields.pop("new_project", None)
                    fields["project_id"] = made
                elif fields.get("new_project"):
                    made = resolve_project(fields)["project_id"]
                tid = db.add_task(c, fields.pop("title"), today=today(), **fields)
                t = db.get_task(c, tid)
                if t["ground"]:
                    db.link_task(c, tid, id)
                else:
                    flash(f"Added to {landing(t)[0]}: {t['label']}, not under {h['title']}: only H0 actions hang "
                          f"under a goal or area.")
    return back("horizons_view")


@app.post("/horizons/serve")
def horizon_serve():
    """Horizons' "Serves …" selects: hang a project (`kind=project`) or H0 action (`task`), `id`, under the goal or
    area `horizon`, or a goal (`goal`) under the area `horizon` (blank: under none)."""
    c = conn()
    link = {"project": db.link_project, "task": db.link_task, "goal": db.set_goal_area}.get(request.form.get("kind"))
    id, horizon = request.form.get("id", ""), request.form.get("horizon", "")
    if not link or not digits(id) or horizon and not digits(horizon):
        abort(400)
    try:
        link(c, int(id), int(horizon) if horizon else None)
    except ValueError:
        abort(400)
    return fetch_or_back("horizons_view")


@app.post("/horizons")
def horizon_create():
    level, title = request.form.get("level"), form_value("title")
    if level not in ("goal", "area") or not title:
        abort(400)
    db.add_horizon(conn(), level, title)
    return back("horizons_view")


@app.post("/horizons/order/<any(goal, area):level>")
def horizons_order(level):
    """A goal or area list's drag-and-drop sends the ids in their new order."""
    db.reorder_horizons(conn(), level, form_ids())
    return "", 204


@app.route("/horizons/<int:id>", methods=["GET", "POST"])
def horizon_view(id):
    c = conn()
    h = db.get_horizon(c, id) or abort(404)
    if request.method == "POST":  # title and notes are autosave's, as on the task page
        with db.transaction(c):
            if "outcome" in request.form and h["level"] in ("goal", "area"):
                db.set_horizon_outcome(c, id, request.form["outcome"])
            if "area" in request.form and h["level"] == "goal":
                area = request.form["area"]
                try:
                    db.set_goal_area(c, id, int(area) if area else None)
                except ValueError:
                    abort(400)
        flash("Saved.")
        return back()
    up = url_for("horizon_view", id=h["area_id"]) if h["area_id"] else url_for("horizons_view", level=h["level"])
    if not request.args.get("embed"):  # opens over its Horizons card, like a task over its list
        return redirect(url_for("horizons_view", level=h["level"], horizon=id))
    areas = db.horizons(c)["area"] if h["level"] == "goal" else []
    links = db.horizon_links(c, h) if h["level"] in ("goal", "area") else None
    return render_template("horizon.html", h=h, balance_words=BALANCE, up=up, areas=areas, links=links)


@app.post("/horizons/<int:id>/link")
def horizon_link(id):
    """Hang a project or H0 task (under a goal or area), or a goal (under an area), here: `kind` and `add` (its id),
    from the goal's or area's page; `remove` unlinks one from here. A child has one parent, so linking moves it."""
    c = conn()
    h = db.get_horizon(c, id) or abort(404)
    kind, add, remove = request.form.get("kind"), request.form.get("add", ""), request.form.get("remove", "")
    link = {"project": db.link_project, "task": db.link_task, "goal": db.set_goal_area}.get(kind)
    target = add or remove
    if not link or target and not digits(target):
        abort(400)
    linked = db.horizon_links(c, h)[kind + "s"] if h["level"] in ("goal", "area") else []
    if add or target and any(x["id"] == int(target) for x in linked):  # a remove only unlinks it from here; "＋ …" alone, nothing
        try:
            link(c, int(target), id if add else None)
        except ValueError:
            abort(400)
    return fetch_or_back()


@app.post("/horizons/<int:id>/vision")
def horizon_vision(id):
    """An area's vision line, from the purpose & vision card, saved as it's left."""
    h = db.get_horizon(conn(), id) or abort(404)
    if h["level"] != "area":
        abort(400)
    db.set_area_vision(conn(), id, request.form.get("vision"))
    return fetch_or_back()


@app.post("/horizons/<int:id>/balance")
def horizon_balance(id):
    """An area's meter, saved as it's dragged (static/misc.js); blank clears it."""
    h = db.get_horizon(conn(), id) or abort(404)
    value = request.form.get("balance", "").strip()
    if h["level"] != "area" or value and not (digits(value.removeprefix("-")) and int(value) in BALANCE):
        abort(400)
    db.set_area_balance(conn(), id, int(value) if value else None)
    return fetch_or_back()


@app.post("/horizons/<int:id>/delete")
def horizon_delete(id):
    h = db.get_horizon(conn(), id) or abort(404)
    db.delete_horizon(conn(), id)
    return redirect(url_for("horizons_view", level=h["level"]))
