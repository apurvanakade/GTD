"""The Projects tab and a project's page: order, close, revive, delete."""
from flask import abort, flash, redirect, render_template, request, url_for

import db
from .core import app, back, conn, fetch_or_back, fetched, form_ids, form_value, new_project_made, now
from .lists import completed, toggle_url


@app.route("/projects")
def projects_view():
    """The Projects tab: every open project. It offers the closed ones too (?done=1)."""
    c = conn()
    show = request.args.get("done") == "1"
    return render_template("projects.html", projects=db.projects(c), steps=db.open_steps(c),
                           show_done=show, toggle_url=toggle_url(show),
                           done_projects=[p for s in db.CLOSED for p in db.closed_projects(c, s)] if show else [])


@app.post("/projects/order")
def projects_order():
    """The Projects tab's drag-and-drop sends the project ids in their new order."""
    db.reorder_projects(conn(), form_ids())
    return fetch_or_back()


@app.post("/projects")
def project_create():
    """The Projects tab's add line: a new project, on top."""
    if title := form_value("title"):
        new_project_made(title)
    return back("projects_view")


def project_list(p, **args):
    """The list a project is on: Projects while open, else Done."""
    return url_for("projects_view" if p["state"] == "open" else "done", **args)


def project_home(p, **args):
    """What a project reached by URL opens as: its list, with its overlay (?project=<id>) over it."""
    return project_list(p, project=p["id"], **args)


@app.route("/projects/<int:id>", methods=["GET", "POST"])
def project_view(id):
    c = conn()
    p = db.get_project(c, id) or abort(404)
    if request.method == "POST":  # the desired outcome; title and notes are autosave's, as on the task page
        if "outcome" in request.form:
            db.set_project_outcome(c, id, request.form["outcome"])
        return back()
    if not request.args.get("embed"):  # a project opens over its list, like a task
        return redirect(project_home(p))
    return render_template("project.html", p=p, up=project_list(p), tasks=db.project_tasks(c, id),
                           deletable=db.project_deletable(c, id),
                           times=db.step_totals(c, id, now()), **completed(abandoned=True, project_id=id))


@app.post("/projects/<int:id>/<any(done, abandon):how>")
def project_close(id, how):
    """A project's ✓ (done: its open steps marked done or abandoned, `steps`, as its page asked) or ✕ (abandoned, its
    open steps with it), or a project row dropped on Done (done). Open projects only; it's on Done, revivable. A fetch
    (the nav drop) gets 204 and no flash: the row leaves in place."""
    c = conn()
    p = db.get_project(c, id) or abort(404)
    state = "done" if how == "done" else "abandoned"
    steps = request.form.get("steps", state)
    if steps not in db.CLOSED or p["state"] != "open":
        abort(400)
    n = len(db.project_tasks(c, id))
    db.close_project(c, id, state, steps, now())
    if fetched():
        return "", 204
    word = "marked done" if steps == "done" else "abandoned"
    flash(f"{state.capitalize()}: “{p['title']}”" + (f", {n} open step{'s' * (n > 1)} {word}." if n else "."))
    return back()


@app.post("/projects/<int:id>/revive")
def project_revive(id):
    c = conn()
    p = db.get_project(c, id) or abort(404)
    if p["state"] != "open":  # already open (a stale page): nothing to say
        db.revive_project(c, id)
        flash("Revived: pick its next action.")
    return back()


@app.post("/projects/<int:id>/delete")
def project_delete(id):
    """Deletes a project that never had a task for good; from its overlay (a fetch) the overlay then closes
    (data-close, static/overlays.js), as a task's delete for good does."""
    c = conn()
    p = db.get_project(c, id) or abort(404)
    if db.delete_project(c, id):
        flash(f"Deleted “{p['title']}”.")
        return ("", 204) if fetched() else redirect(url_for("done"))  # where closed projects are listed
    flash("Only a project that never had tasks can be deleted: mark it done or abandoned instead.")
    return ("", 400) if fetched() else back()


@app.post("/projects/<int:id>/order")
def project_order(id):
    """The project page's drag-and-drop sends the task ids in their new order."""
    c = conn()
    db.get_project(c, id) or abort(404)
    db.reorder_project(c, id, form_ids())
    return fetch_or_back()
