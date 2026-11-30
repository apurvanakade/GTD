"""Autosave of a record's title and notes (static/autosave.js), with its conflict check."""
from flask import abort, request

import db
from .core import app, conn


@app.route("/autosave/<any(tasks, projects, horizons, reference, scratchpad):kind>/<int:id>", methods=["GET", "POST"])
def autosave(kind, id):
    """A record page's title and notes save themselves (static/autosave.js); the review's scratchpad has only notes.
    Each change comes with the text the page last saw (`base_<field>`); 409 with the current text when someone else
    changed it since."""
    c = conn()
    names = db.text_fields(kind)
    row = c.execute(f"SELECT {', '.join(names)} FROM {kind} WHERE id = ?", (id,)).fetchone() or abort(404)
    if request.method == "GET":
        return dict(row)
    fields = {k: request.form[k].replace("\r\n", "\n").strip() for k in names if k in request.form}
    if not fields.get("title", True):
        fields.pop("title")  # a title can't be blank; keep the old one until there's a new one
    theirs = db.save_text(c, kind, id, fields, {k: request.form.get("base_" + k) for k in fields})
    return (theirs, 409) if theirs else {}
