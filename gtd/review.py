"""The weekly review: its steps, the ✓ that marks a project or someday task reviewed, the scratchpad, and the
summary Claude writes of the last seven days (make_summary())."""
import json
import os
import tempfile
from datetime import date, timedelta

from flask import abort, flash, redirect, render_template, request, url_for

import ai
import db
from .core import ago, app, back, conn, fetched, local_date, midnight, now, short_date, today


# The weekly review's steps in sections: Allen's get current split in two (actions, then plans), get creative (ideas),
# and get clear (loose ends) moved last, so the review starts from what's already captured and gathering new loose
# ends, often nothing, comes at the end. (section, ((key, name), …)); review.html lists them by name down its left
# side and has one card per key.
REVIEW_PHASES = (
    ("Actions", (("inbox", "Inbox to zero"), ("overdue", "Overdue"), ("nexts", "Next actions"),
                 ("waiting", "Waiting-fors"))),
    ("Plans", (("ahead", "Look ahead"), ("projects", "Projects"), ("checklists", "Checklists"))),
    ("Ideas", (("someday", "Someday / maybe"), ("creative", "New ideas"), ("horizons", "Horizons"))),
    ("Loose ends", (("collect", "Collect loose ends"), ("sweep", "Mind sweep"))),
)
REVIEW_NAMES = {key: name for _, steps in REVIEW_PHASES for key, name in steps}
REVIEW_STEPS = tuple(REVIEW_NAMES)

# The weekly review's summary (make_summary(); its prompt is ai.SUMMARIZE).
SUMMARY_PARTS = (("moved", "Done"), ("slipping", "Slipping"), ("ahead", "Ahead"))  # the report's sections, in order
SUMMARY_FIGURES = (("done", "Tasks done"), ("done_projects", "Projects done"), ("overdue", "Overdue"),
                   ("waiting", "Waiting"), ("inbox", "Inbox"))  # the report's counts, from the digest, not from Claude
SUMMARY_MOST = 40  # the rows of each kind the digest lists; the rest are counted
SUMMARY_RETRY = timedelta(minutes=10)  # after no answer, how long the page doesn't ask on its own
_summary_failed = None  # when make_summary() last got no answer (this process)


def long_date(iso):
    """A date for a flash: Sun 22 Nov 2026."""
    return date.fromisoformat(iso).strftime("%a %-d %b %Y")


@app.route("/review")
def review():
    c = conn()
    checked = db.review_checked(c)
    step = request.args.get("step")
    if step not in REVIEW_STEPS:  # the first step still to do
        step = next((s for s in REVIEW_STEPS if s not in checked), REVIEW_STEPS[0])
    past = [date.fromisoformat(d) for d in db.reviews(c)]  # newest first
    return render_template("review.html", projects=db.projects_to_review(c),
                           open_steps=db.open_steps(c),
                           overdue=db.overdue(c, today()), someday=db.someday_to_review(c, today()),
                           nexts=db.next_list(c), waiting=db.tasks_with_step(c, "waiting"),
                           checklists=db.checklists(c), seen=seen, unseen=unseen, scratchpad=db.scratchpad(c),
                           phases=REVIEW_PHASES, names=REVIEW_NAMES, steps=REVIEW_STEPS, step=step,
                           checked=checked, past=past, summary=shown_summary(saved_summary()) if ai.enabled() else None)


def summary_file():
    """The week's summary, kept beside the database (no new column): one JSON file, replaced each week."""
    return os.path.join(os.path.dirname(os.path.abspath(app.config.get("DB_PATH") or db.DB_PATH)), "review-summary.json")


def week():
    return "{}-W{:02d}".format(*today().isocalendar()[:2])


def saved_summary():
    """This ISO week's summary as make_summary() saved it, or None (one saved in an older shape too)."""
    try:
        with open(summary_file(), encoding="utf-8") as f:
            saved = json.load(f)
        date.fromisoformat(saved["since"]), date.fromisoformat(saved["made"])
        return saved if saved["week"] == week() and isinstance(saved["parts"], dict) and isinstance(saved["figures"], dict) else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def make_summary():
    """Ask Claude for the summary of the seven days ending today from the review's digest (db.review_digest(): titles,
    dates and warnings, no notes) and save it with those days and the digest's counts; None, saving nothing, with no
    key or no usable answer. Its decisions keep only tasks and projects the digest listed."""
    global _summary_failed
    since = today() - timedelta(days=6)
    d = db.review_digest(conn(), today(), midnight(since))

    def task(t, *more):
        where = t["project_title"] or ("Inbox" if t["inbox"] else "H0")
        return ", ".join([f"task {t['id']}: {t['label']} ({where})", *[m for m in more if m]])

    def day(iso):  # a date in words, so Claude copies the weekday and never computes it
        return iso and short_date(date.fromisoformat(iso))

    def due(t):
        return t["due_date"] and f"due {day(t['due_date'])}"

    sections = (
        ("Finished in these seven days", [task(t) for t in d["done"]] + [f"project {p['id']}: {p['title']} (the whole project)" for p in d["done_projects"]]),
        ("Overdue", [task(t, due(t)) for t in d["overdue"]]),
        ("Projects with a warning", [f"project {p['id']}: {p['title']}: {p['warning']}" for p in d["flagged"]]),
        ("Waiting for", [task(t, t["due_date"] and f"follow up {day(t['due_date'])}") for t in d["waiting"]]),
        ("Dated in the next two weeks", [task(t, due(t), t["recur"] and f"repeats {t['recur']}") for t in d["ahead"]]),
        ("Someday ideas", [task(t) for t in d["someday"]]))
    known = {"task": {t["id"] for k in ("overdue", "waiting", "ahead", "someday") for t in d[k][:SUMMARY_MOST]},
             "project": {p["id"] for p in d["flagged"][:SUMMARY_MOST]}}
    asked = (f"Today: {short_date(today())}\nThe seven days: {short_date(since)} to today\n"
             f"Inbox: {d['inbox']} items\n\n") + "\n\n".join(
        f"{name}:\n" + ("\n".join(f"- {line}" for line in lines[:SUMMARY_MOST]) or "- nothing")
        + (f"\n- and {len(lines) - SUMMARY_MOST} more" if len(lines) > SUMMARY_MOST else "") for name, lines in sections)
    a = ai.ask_json(ai.SUMMARIZE, asked, ai.SUMMARY, max_tokens=4000, timeout=30)
    parts = {k: " ".join(a[k].split()) for k, _ in SUMMARY_PARTS if a and isinstance(a.get(k), str) and a[k].strip()}
    if not parts:
        _summary_failed = now()
        return None
    decisions = []
    for x in a["decisions"] if isinstance(a.get("decisions"), list) else []:
        if isinstance(x, dict) and x.get("id") in known.get(x.get("kind"), ()) and (x["kind"], x["id"]) not in [(k, i) for k, i, _ in decisions]:
            decisions.append((x["kind"], x["id"], " ".join(x["why"].split())[:200] if isinstance(x.get("why"), str) else ""))
    figures = {k: d[k] if k == "inbox" else len(d[k]) for k, _ in SUMMARY_FIGURES}
    saved = {"week": week(), "since": since.isoformat(), "made": today().isoformat(), "figures": figures,
             "parts": parts, "decisions": decisions}
    # A temp file of its own beside it, then replaced in one step: two writers at once can't mix their halves.
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=os.path.dirname(summary_file()), prefix=".summary-",
                                     suffix=".tmp", delete=False) as f:
        json.dump(saved, f)
    try:
        os.replace(f.name, summary_file())
    except OSError:
        os.unlink(f.name)
        raise
    _summary_failed = None
    return saved


def shown_summary(saved):
    """A saved summary as the page shows it: the days it covers (`since` to `made`, the day it was written), its
    `figures` and `parts`, each (label, value), and its decisions still open, each (url, title, why)."""
    if not saved:
        return None
    c, decisions = conn(), []
    for kind, id, why in saved["decisions"]:
        r = db.get_task(c, id) if kind == "task" else db.get_project(c, id)
        if r and r["state"] == "open":
            decisions.append((url_for(f"{kind}_view", id=id), r["label"] if kind == "task" else r["title"], why))
    return {"since": date.fromisoformat(saved["since"]), "made": date.fromisoformat(saved["made"]),
            "figures": [(label, saved["figures"].get(k, 0)) for k, label in SUMMARY_FIGURES],
            "parts": [(label, saved["parts"][k]) for k, label in SUMMARY_PARTS if saved["parts"].get(k)],
            "decisions": decisions}


@app.post("/review/summary")
def review_summary():
    """The Review page's summary block (static/misc.js, with an API key only), as HTML: this week's, written now if
    there is none yet, or again with `fresh` (its ↻). 204 when there's no answer: the page keeps what it shows. After
    no answer the page's own asking waits SUMMARY_RETRY; ↻ always asks."""
    fresh = bool(request.form.get("fresh"))
    saved = None if fresh else saved_summary()
    if not saved and ai.enabled() and (fresh or not (_summary_failed and now() - _summary_failed < SUMMARY_RETRY)):
        saved = make_summary()
    return render_template("_review_summary.html", summary=shown_summary(saved)) if saved else ("", 204)


def seen(r):
    """Whether the review has looked at this project or someday task in the last week (its ✓ shows it)."""
    return seen_at(r["reviewed_at"])


def seen_at(utc):
    return bool(utc) and (today() - date.fromisoformat(local_date(utc))).days < 7


def toggle_reviewed(id, table):
    """The review's ✓: marks it reviewed now; if it already was this week (a blue ✓), undoes that instead, back to
    a review before this week, or none. Answers how it now reads."""
    c = conn()
    with db.transaction(c):
        if not seen_at(db.reviewed_at(c, id, table)):
            db.mark_reviewed(c, id, now(), table=table)
        else:
            while seen_at(db.unmark_reviewed(c, id, table)):
                pass
    at = db.reviewed_at(c, id, table)
    return {"seen": seen_at(at), "ago": ago(at)}  # for static/misc.js, which marks it in place


def unseen(rows):
    """How many of these (projects, someday tasks) the review hasn't looked at in the last week."""
    return sum(not seen(r) for r in rows)


@app.post("/projects/<int:id>/reviewed")
def project_reviewed(id):
    """The review's projects step: this project has been looked at now (or, again, not: toggle_reviewed())."""
    db.get_project(conn(), id) or abort(404)
    answer = toggle_reviewed(id, "project")
    return answer if fetched() else back("review")


@app.post("/tasks/<int:id>/reviewed")
def task_reviewed(id):
    """The review's someday step: this H0 someday task has been looked at now (or, again, not: toggle_reviewed())."""
    db.get_task(conn(), id) or abort(404)
    answer = toggle_reviewed(id, "task")
    return answer if fetched() else back("review")


@app.post("/review/scratchpad/clear")
def scratchpad_clear():
    """Empty the review's scratchpad; Undo brings the text back."""
    db.clear_scratchpad(conn())
    return back("review")


@app.post("/review/scratchpad/undo")
def scratchpad_undo():
    db.undo_clear_scratchpad(conn())
    return back("review")


@app.post("/review/reset")
def review_reset():
    """Start the review over: untick every step (a half-done one gone stale); no review is recorded."""
    db.reset_review(conn())
    return redirect(url_for("review"))


@app.route("/review/<step>", methods=["POST"])
def review_tick(step):
    """Tick or untick a review step. Ticking the last one finishes the review."""
    if step not in REVIEW_STEPS:
        abort(404)
    c = conn()
    with db.transaction(c):
        db.toggle_review_step(c, step)
        checked = db.review_checked(c)
        finished = checked >= set(REVIEW_STEPS)
        if finished:
            db.complete_review(c, today())
    if finished:
        flash(f"Weekly review completed on {long_date(today().isoformat())}.")
        return redirect(url_for("review"))
    return redirect(url_for("review") if step in checked else url_for("review", step=step))
