"""Smart add: a new task's title read by Claude (understand(), apply_reading()) and what it set said back
(read_said()); for a client with no JS, read on a thread of its own (read_later())."""
import threading
from datetime import date

from flask import abort, get_flashed_messages, session, url_for

import ai
import dates
import db
import recur
from .core import WHEN, app, conn, digits, fetched, local_minute, local_now, short_date, today
from .forms import CATEGORY_LEAD, H0_STEPS, NO_REPEAT, TARGETS, on_calendar, repeats


@app.template_global()
def reads():
    """The tasks just added from this browser whose titles are still to be read (capture()), once: base.html puts
    them in the page's `data-read`, and static/smartadd.js asks task_read() for each. Not on a page the JS fetches in the
    background (X-Requested-With: fetch) to redraw a part of the one shown, which would take them unasked."""
    return [] if fetched() else session.pop("read", [])


def understand(line, c, category=None, filed="the inbox", has=()):
    """What a line typed as a new task's title says in plain words ("pay rent on the 1st every month"), as the values
    an add form's boxes would take: {title, due_date, recur, remind_at, contexts, category}, only those it says, plus a
    category the task clearly belongs to though the line doesn't name it and, when there are contexts, always one at
    least: Claude's best guess (labels: they move nothing; ai.understood() allows only known ones; with no contexts
    yet, whatever names come back are ignored), and where it might go: `suggestion` {to, place, reason} (`to` a target
    of task_move(): a project's id, h0, waiting, someday or reference; `place` its name). {} when nothing is read (no
    field or place, even if Claude reworded the title), no answer (ai.ask_json()), or a field in it the app can't set
    (an unreadable date, an unknown context): its words would be gone from the title, so the line stays as typed. A
    suggestion the app can't offer (an unknown project; Waiting or Someday for a repeat, whose Repeats box is off
    there) is only left out. `filed` is where the task was added (filed_in()): Claude always guesses a place for an
    inbox item, and names one for another only when the line does. Sent, cached (ai.ask_json()'s `context`): the open
    projects' names and outcomes, the contexts' and categories' names. Sent each time, in the message: what each
    project, list and context holds lately (db.filing_examples(), db.context_examples()), which teach Claude how the
    person files, then the time, where it was filed, the task's `category` and contexts (`has`) when it has them (so
    none is guessed), and the line. `c` is a connection of the caller's (apply_reading() may run outside a request)."""
    open_projects = db.projects(c)
    projects = {p["title"].lower(): p for p in reversed(open_projects)}  # of two alike, the upper one
    contexts = {x["name"].lower(): x["name"] for x in db.contexts(c)}
    categories = {name.lower(): name for name in db.categories(c)}
    tagged, filed_there = db.context_examples(c), db.filing_examples(c)

    def section(name, items):
        return f"{name}:\n" + "\n".join(f"- {v}" for v in sorted(items, key=str.lower))

    def latest(names, examples):  # "Kitchen: buy tiles | measure wall", each name with its examples, if any
        return [n + ": " + " | ".join(examples[k]) for k, n in names if examples.get(k)]
    lists = "\n\n".join((  # rarely changing: cached
        section("Projects", [p["title"] + (f" (outcome: {p['outcome']})" if p["outcome"] else "") for p in open_projects]),
        section("Contexts", contexts.values()), section("Categories", categories.values())))
    lately = "\n\n".join((  # changes with nearly every task: sent each time
        section("Each project's latest steps", latest([(p["id"], p["title"]) for p in open_projects], filed_there)),
        section("Each list's latest tasks", [t.name + (": " + " | ".join(filed_there[to]) if filed_there.get(to) else "")
                                             for to, t in TARGETS.items()]),
        section("Each context's latest tasks", latest([(n, n) for n in contexts.values()], tagged))))
    given = (f"\nCategory: {category}" if category else "") + (f"\nContexts: {' '.join(has)}" if has else "")
    a = ai.ask_json(ai.UNDERSTAND, f"{lately}\n\nNow: {local_now():%A %Y-%m-%d %H:%M}\nFiled in: {filed}{given}\n"
                    f"<line>{line}</line>",
                    ai.understood(contexts.values(), {p["title"] for p in open_projects}, guess=not has,
                                  place=filed == "the inbox"), context=lists)
    if not a or not all(isinstance(a.get(k), str) for k in ai.UNDERSTOOD["required"] if k != "contexts"):
        return {}
    said = {k: " ".join(v.split()) for k, v in a.items() if isinstance(v, str)}
    names = a.get("contexts")
    if not said["title"] or not isinstance(names, list) or not all(isinstance(n, str) for n in names):
        return {}
    read = {"title": said["title"]}
    try:
        if said["due"]:
            read["due_date"] = dates.parse(said["due"], today()).isoformat()
        if said["recur"]:
            read["recur"] = said["recur"].lower() if recur.parse(said["recur"]) else None
        if said["remind"]:
            when = dates.parse_when(said["remind"], local_now())
            read["remind_at"] = when.strftime("%Y-%m-%d %H:%M") if when > local_now() else None
        if names and contexts:  # with no contexts yet, any name is made up: none is read
            read["contexts"] = [contexts[n.removeprefix("@").lower()] for n in names]
        if said["category"]:
            read["category"] = categories[said["category"].lower()]
    except (KeyError, AttributeError, TypeError):  # no such context or category; a date not read
        return {}
    if "category" in read and (m := CATEGORY_LEAD.match(read["title"])):  # "Discrete Math: grade hw"
        if m[1].lower() != read["category"].lower():  # two categories: the box would leave the lead as words
            return {}
        read["title"] = m[2]  # its box takes it, or the label would say it twice
    if None in read.values():
        return {}
    to = place = None
    if said["list"] == "project" and (p := projects.get(said["project"].lower())):
        to, place = str(p["id"]), p["title"]
    elif said["list"] in (*H0_STEPS, "reference") and not ("recur" in read and said["list"] in NO_REPEAT):
        to = H0_STEPS.get(said["list"], said["list"])  # a list's target: Next's is h0
        place = TARGETS[to].name
    if to:
        read["suggestion"] = {"to": to, "place": place, "reason": said["reason"][:200]}
    return read if len(read) > 1 else {}  # no field or place read (named or a label it belongs to), even if reworded


def filed_in(t):
    """Where a task is, in words, for understand()."""
    if t["inbox"]:
        return "the inbox"
    return f"the project {t['project_title']}" if t["project_id"] else TARGETS[H0_STEPS[t["step"]]].name


def readable(line):
    """A new task's title smart add reads: with an API key, at most 500 characters."""
    return bool(ai.enabled() and line and len(line) <= 500)


def apply_reading(c, id):
    """Read open task `id`'s title in plain words (understand()) and set what it says on the task: its due date, repeat,
    reminder, category and contexts, the title losing those words. Where it might go (a project, Next, Waiting,
    Someday, Reference) is never acted on: it is kept for the task's row (db.suggest_place()) and returned as a `suggestion` {to, place, reason} (`to` a target of
    task_move()), unless the task is there already.
    Nothing typed is lost: all it read is set or none of it is. A due date, repeat or reminder read replaces the task's
    own, as a title mark wins over its box; a category the task has otherwise, a repeat on a waiting or someday task,
    or a title edited since leaves the task as it is. The title keeps the words naming a place (ai.UNDERSTAND), and with
    only a place read it stays as typed, since the suggestion may be turned down. Needs no request (read_later()).
    Returns None when nothing was read or set, else {before, after, changed, suggestion}."""
    t = db.get_task(c, id)
    if not t or t["state"] != "open" or not readable(t["title"]):
        return None
    line = t["title"]
    read = understand(line, c, t["category"], filed_in(t), (t["contexts"] or "").split())  # asked outside any transaction: it can take seconds
    if not read:
        return None
    fields, suggestion = {}, None
    with db.transaction(c):
        before = t = db.get_task(c, id)
        if not t or t["state"] != "open" or t["title"] != line:  # closed or retitled meanwhile
            return None
        if "due_date" in read:
            fields["due_date"] = read["due_date"]
        if "recur" in read:
            fields["recur"] = read["recur"]
            if not (t["due_date"] or fields.get("due_date")):
                fields["due_date"] = today().isoformat()  # as an add form does: a repeat needs a date
        if "remind_at" in read:
            fields["remind_at"] = db.iso(dates.parse_when(read["remind_at"], local_now()).astimezone())
        if "category" in read:
            fields["category"] = read["category"]
        # Typed into the title: wins over the line's own boxes (task_fields_from_form()), so a due date, repeat or
        # reminder read replaces the task's. A category is one box, not a reading: another one there keeps it as typed.
        if t["category"] and "category" in fields and t["category"].lower() != fields["category"].lower() \
                or "recur" in fields and not repeats(t["step"]):
            return None
        mine = (t["contexts"] or "").split()
        more = [n for n in read.get("contexts", ()) if n not in mine]
        if fields or more:
            db.update_task(c, id, today=today(), title=read["title"], **fields)
            if more:
                db.set_task_contexts(c, id, [*mine, *more])
            t = db.get_task(c, id)
        if s := read.get("suggestion"):
            to = s["to"]
            if digits(to):
                there = t["project_id"] == int(to)
            else:
                there = not t["inbox"] and not t["project_id"] and t["step"] == TARGETS[to].step
            if not there:
                suggestion = s
                db.suggest_place(c, id, s["to"], s["reason"])
    if not (fields or more or suggestion):
        return None
    return {"before": before, "after": t, "changed": bool(fields or more), "suggestion": suggestion}


@app.post("/tasks/<int:id>/read")
def task_read(id):
    """Smart add (static/smartadd.js, with an API key only): a task is added at once, as typed, and this then reads its
    title and sets what it says (apply_reading()). Answers {changed, suggestion, said, flashes}: `said` is what it did,
    as parts {text, href?} (read_said()), toasted whenever the task changed, on any page (the calendar's grid too), and
    for a suggestion alone where no row shows it; `suggestion` is for the row to offer."""
    c = conn()
    t = db.get_task(c, id)
    if not t or t["state"] != "open":
        abort(404)
    r = apply_reading(c, id)
    if not r:
        return {"changed": False, "suggestion": None, "said": [], "flashes": []}
    if r["changed"]:
        on_calendar(r["before"], r["after"])
    return {"changed": r["changed"], "suggestion": r["suggestion"], "said": read_said(r["after"], r["suggestion"]),
            "flashes": get_flashed_messages()}


def in_background(work):
    """Run `work` on a thread of its own, so the request doesn't wait on it (the tests run it at once)."""
    threading.Thread(target=work, daemon=True, name="read").start()


def read_later(id):
    """Smart add for a client that isn't the page's JS (Journal's plain POST /capture): read task `id` on a thread of
    its own (apply_reading()), with its own connection, as the reminder thread has, so the client never waits on
    Claude."""
    def work():
        try:
            c = db.connect(app.config.get("DB_PATH"))
            try:
                apply_reading(c, id)
            finally:
                c.close()
        except Exception:
            app.logger.exception("reading task %s", id)
    in_background(work)


def read_said(t, suggestion):
    """What smart add did, for its toast: parts {text, href?} (static/net.js toast()), the task and the projects it
    names linked, so a click opens their overlays: Read: Bills: pay rent · due Tue Dec 1 · ↻ monthly · in Home · → Kitchen?"""
    parts = [{"text": "Read: "}, {"text": t["label"], "href": url_for("task_view", id=t["id"])}]
    if t["due_date"]:
        parts.append({"text": f" · due {short_date(date.fromisoformat(t['due_date']))}"})
    if t["recur"]:
        parts.append({"text": f" · ↻ {t['recur']}"})
    if t["remind_at"]:
        parts.append({"text": f" · 🔔 {local_minute(t['remind_at'], WHEN)}"})
    if t["contexts"]:
        parts.append({"text": " · " + " ".join(f"@{n}" for n in t["contexts"].split())})
    if t["project_id"]:
        parts += [{"text": " · in "}, {"text": t["project_title"], "href": url_for("project_view", id=t["project_id"])}]
    if suggestion:
        to = suggestion["to"]
        href = url_for("project_view", id=int(to)) if digits(to) else url_for(TARGETS[to].endpoint)
        parts += [{"text": " · → "}, {"text": f"{suggestion['place']}?", "href": href}]
    return parts
