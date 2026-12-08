"""How a task form's input becomes task fields (task_fields_from_form()): title marks, a leading category, contexts,
the popup's bookmark; where a task can be filed (TARGETS, STEPS); the Due, Repeats and Remind boxes' previews."""
import re
from collections import namedtuple
from datetime import date
from urllib.parse import quote

from flask import abort, flash, request, url_for

import dates
import db
import recur
from .core import DAY, WHEN, app, conn, digits, form_value, local_minute, local_now, new_project_made, today, warn


NEW = "__new__"  # project_select's "＋ New project…" option (_task.html)
SAFE_URL = ":/?#[]@!$&'*+,;=%~"  # all but ( ) and spaces, which would end a Markdown link
CONTEXT = re.compile(r"[^\W\d_][\w-]*")  # one word, starting with a letter, so @5km and @/notes stay in a title
TITLE_MARK = re.compile(r"\s([\^*!@])(\S[^\^*!@]*?)\s*$")  # one of TITLE_MARKS at the end of a title

# A new task's title can start with its category, as the Journal sends it in plain text: "Discrete Math: grade hw".
# One to three words before ": " (a longer lead-in is part of the title), when the category box is blank.
CATEGORY_LEAD = re.compile(r"([^\W\d_][^\s:^*!@]*(?: [^\s:^*!@]+){0,2}):\s+(\S.*)")

# Where a task can be filed besides a project: the drop panel's and File to's places (task_move()), smart add's
# suggestions (understand()) and the lists an H0 task is on. Each: the H0 step it gives (none for Reference), its
# name, and the endpoint of the list showing it.
Target = namedtuple("Target", "step name endpoint")
TARGETS = {"h0": Target("next", "Next", "next_view"), "waiting": Target("waiting", "Waiting", "waiting"),
           "someday": Target("someday", "Someday", "someday"), "reference": Target(None, "Reference", "reference")}
H0_STEPS = {t.step: key for key, t in TARGETS.items() if t.step}  # an H0 step: its target (next: h0)

# The steps File to allows: a project's, H0's, none for the inbox (db._fit_step()); a task with a NO_REPEAT step doesn't
# repeat (its Repeats box is off). base.html renders these rules into `data-filing` (filing_rules()), which
# static/fields.js's fitStep() reads.
STEPS = {"project": ("next", "waiting", "later"), "h0": ("next", "waiting", "someday"), "inbox": ()}
NO_REPEAT = ("waiting", "someday")
app.jinja_env.globals.update(TARGETS=TARGETS, H0_STEPS=H0_STEPS, STEPS=STEPS, NO_REPEAT=NO_REPEAT)


@app.template_global()
def filing_rules():
    """The filing rules rendered for the page's JS, as base.html's `data-filing`: `steps` (STEPS), `noRepeat`
    (NO_REPEAT), which static/fields.js's fitStep() reads, and `targets` {key: {step, name, url}} (TARGETS)."""
    return {"steps": STEPS, "noRepeat": NO_REPEAT,
            "targets": {key: {"step": t.step, "name": t.name, "url": url_for(t.endpoint)} for key, t in TARGETS.items()}}


def title_lines():
    """An add line's title, a task a line (a mind sweep typed or pasted one below the other); blank lines dropped."""
    return [line.strip() for line in (request.form.get("title") or "").splitlines() if line.strip()]


def task_fields_from_form(current=None, fixed=None, title=None):
    """Editable task fields present in the submitted form, read without writing anything. On an add line (no `current`
    task) the title, or `title` in its place (one of title_lines()), may end with ^due, *repeat, !remind and @context
    (split_title()). `fixed` fields win over the
    form's (an add line that files only one way). A project named in "＋ New project…" comes back as `new_project`,
    to be made by resolve_project() inside the route's transaction."""
    fields = {}
    for name in ("title", "notes", "due_date", "recur", "category"):
        if name in request.form:
            fields[name] = form_value(name)
    if title is not None:
        fields["title"] = title
    if "notes" in fields:
        fields["notes"] = fields["notes"] or ""
    raw = request.form.get("project_id")
    # The box stays posted, hidden, once another project is picked: it counts only with its own "＋ New…" option.
    new_project = form_value("new_project") if raw is None or raw == NEW else None
    if raw is not None and not (raw == NEW and not new_project):  # "＋ New project…" with no name: unchanged
        # The picker offers "h0": ground level, a deliberate choice of no project.
        if raw not in ("", "h0", NEW) and not digits(raw):
            abort(400)  # no such place
        fields["ground"] = int(raw == "h0")
        fields["project_id"] = int(raw) if digits(raw) else None
        if fields["project_id"] and not db.get_project(conn(), fields["project_id"]):
            abort(400)  # no such project
    if new_project:  # typed into the "new project" box: made by resolve_project()
        fields["new_project"], fields["project_id"], fields["ground"] = new_project, None, 0
    if request.form.get("step") in ("next", "waiting", "later", "someday"):  # a project's or H0's step; inbox items drop it
        fields["step"] = request.form["step"]
    if fixed:
        fields.update(fixed)
        if "project_id" in fixed:
            fields.pop("new_project", None)
    for name, parse in (("due_date", parse_due), ("recur", parse_recur)):
        if fields.get(name):
            fields[name] = parse(fields[name])
            if not fields[name]:
                fields.pop(name)
    if "remind_at" in request.form:
        raw = form_value("remind_at")
        if not raw:
            fields["remind_at"] = None
        elif not (current and raw == local_minute(current["remind_at"])):  # what the page showed, maybe long past: left alone
            remind_at = parse_reminder(raw)
            if remind_at:
                fields["remind_at"] = remind_at
    if current is None and fields.get("title"):
        fields["title"], typed = split_title(fields["title"])
        if not fields.get("category") and (m := CATEGORY_LEAD.match(fields["title"])):  # "Discrete Math: grade hw"
            fields["category"], fields["title"] = m.groups()
        picked = [*contexts_from_form(), *typed.pop("contexts", ())]  # contexts add up, from the picks and the title
        fields.update(typed)  # typed into the title: wins over the line's own boxes
        if picked:
            fields["contexts"] = picked
    if fields.get("recur") and not repeats(step_after(fields, current)):
        rule = fields.pop("recur")
        if not (current and rule == current["recur"]):  # a stale form posting the rule the task has: it keeps it, unsaid
            warn(f"A waiting or someday task doesn't repeat: “{rule}” dropped.")
    due = fields["due_date"] if "due_date" in fields else current and current["due_date"]  # an unreadable one was dropped
    if fields.get("recur") and not due:
        fields["due_date"] = today().isoformat()
    return fields


def resolve_project(fields):
    """Make the project task_fields_from_form() found named in "＋ New project…" and file the fields there. Call it
    inside the route's transaction, so a failure after it leaves no stray project."""
    if name := fields.pop("new_project", None):
        fields["project_id"] = new_project_made(name)
    return fields


def step_after(fields, current=None):
    """The step a task will have once `fields` are saved: db._fit_step()'s, a new project counted as a project."""
    where = {k: fields[k] for k in ("project_id", "ground", "step") if k in fields}
    if fields.get("new_project"):
        where["project_id"] = fields["new_project"]
    fitted = db._fit_step(where, current, today())
    return fitted["step"] if "step" in fitted else current and current["step"]


def repeats(step):
    """Whether a task with this step can repeat: a waiting or someday one can't (its Repeats box is off)."""
    return step not in NO_REPEAT


def parse_due(raw):
    """A due date typed in words as ISO, or None, flashed."""
    due = dates.parse(raw, today())
    if not due:
        warn(f"Didn't understand date “{raw}” – try “tomorrow”, “saturday” or “oct 30”.")
    return due and due.isoformat()


def parse_recur(raw):
    """A repeat rule, or None, flashed."""
    if not recur.parse(raw):
        warn(f"Didn't understand repeat rule “{raw}” – try “weekly” or “every 6 months”.")
        return None
    return raw


def parse_reminder(raw):
    """A reminder typed in words (local time) as a UTC ISO time, or None, flashed, when unreadable or already past."""
    when = dates.parse_when(raw, local_now())
    if not when:
        warn(f"Didn't understand reminder “{raw}” – try “tomorrow 9am”, “fri 14:00” or “in 2 hours”.")
    elif when <= local_now():
        warn(f"Reminder “{raw}” has already passed – not set.")
    else:
        return db.iso(when.astimezone())


def parse_context(raw):
    """A context name, or None, flashed: one word, starting with a letter."""
    if CONTEXT.fullmatch(raw):
        return raw
    warn(f"Didn't understand context “{raw}” – a context is one word, starting with a letter.")


def context_name(raw):
    """A name typed in a box (a task's new context, a rename): spaces become hyphens. None, flashed, if it can't be one;
    blank if blank, with nothing to say."""
    name = re.sub(r"\s+", "-", (raw or "").strip().removeprefix("@"))
    return name and parse_context(name)


def contexts_from_form():
    """The form's context words (`context`, one per tick) and a new one's name (`new_context`)."""
    picks = [context_name(raw) for raw in [*request.form.getlist("context"), request.form.get("new_context")]]
    return [name for name in picks if name]


# An add line's title can end with these, in any order: "pay rent ^nov 1 *monthly !oct 30 9am @home". Each needs a
# space before it and none after, so "Yes! do it", "a @ b", "mail bob@x.com" and a bare "!3pm" stay plain titles. Only
# @context can be given more than once. All on the number row, typed with shift.
TITLE_MARKS = {"^": ("due_date", parse_due), "*": ("recur", parse_recur), "!": ("remind_at", parse_reminder),
               "@": ("contexts", parse_context)}


def split_title(title):
    """(title, fields) with the trailing marks peeled off the end. The first unusable one (and all before it) stays
    in the title, so nothing typed is lost, and is flashed."""
    fields = {}
    while m := TITLE_MARK.search(title):
        name, parse = TITLE_MARKS[m.group(1)]
        if name != "contexts" and name in fields:
            warn(f"Only one {m.group(1)} mark: “{m.group(1)}{m.group(2)}” stays in the title.")
            break
        value = parse(m.group(2))
        if not value:
            break
        if name == "contexts":
            fields.setdefault(name, []).append(value)
        else:
            fields[name] = value
        title = title[:m.start()].rstrip()
    return title, fields


def orphaned(project_id, ground, say=None):
    """Open tasks need a project unless marked H0 (ground level); those with neither are inbox items. With `say`
    ("it", "this"), flashes where it went."""
    if not project_id and not ground:
        if say:
            flash(f"No project and not H0 · ground level, so {say} went to the inbox to be processed.")
        return True
    return False


def on_calendar(before, after):
    """A next action that just got a date (or a dated task just made one) leaves Next for the calendar: say where it
    went, so it doesn't seem lost. Next lists only the undated ones (db.NEXT_LIST)."""
    if after["state"] == "open" and after["step"] == "next" and after["due_date"] and not after["inbox"] \
            and not (before["step"] == "next" and before["due_date"]):
        flash(f"Dated, so it's on the calendar, not Next: {date.fromisoformat(after['due_date']).strftime('%a %b %-d')}.")


def bookmark(fields):
    """The popup's "Bookmark link": the page goes on top of the notes as a Markdown link, its title the task's if none."""
    link = form_value("link")
    if not link:
        return
    name = re.sub(r"\s+", " ", re.sub(r"[\[\]]", "", request.form.get("page_title", ""))).strip() or link
    fields["title"] = fields.get("title") or name
    fields["notes"] = "\n".join(filter(None, [f"[{name}]({quote(link, safe=SAFE_URL)})", fields.get("notes")]))


def describe_recur(rule):
    """A repeat rule in plain words: "every 2 weeks after done"."""
    n, unit = recur.parse(rule)
    return f"every {unit if n == 1 else f'{n} {unit}s'}" + (" after done" if recur.after_done(rule) else "")


@app.route("/parse/<kind>")
def parse_preview(kind):
    """The task page's live previews of how its Due, Repeats and Remind boxes read. A repeat's next date steps from
    the Due box (`due`), as completing the task would; with no date it gets today, as saving would."""
    q = request.args.get("q") or ""
    if kind == "due":
        d = dates.parse(q, today())
        return {"reads": d and d.strftime(DAY), "past": False}
    if kind == "recur":
        if not recur.parse(q):
            return {"reads": None, "past": False}
        due = dates.parse(request.args.get("due") or "", today()) or today()
        after = " if done today" if recur.after_done(q) else ""
        return {"reads": f"{describe_recur(q)} · next {recur.next_due(q, due, today()).strftime(DAY)}{after}", "past": False}
    if kind == "remind":
        when = dates.parse_when(q, local_now())
        return {"reads": when and when.strftime(WHEN), "past": bool(when and when <= local_now())}
    abort(404)
