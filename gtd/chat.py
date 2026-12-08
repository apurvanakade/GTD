"""The chat bubble: the person asks Claude (ai.CHAT_MODEL) in plain words to change their data, and it does, with the
tools here (TOOLS). Writes go through db's functions, so the app's rules hold (a step's fitting, a repeat's next
instance, a project reopened); reads are SQL, read only (query()). One conversation, the app's not the browser's:
kept beside the database (chat_file()) until "New chat" or until it is STALE. A turn is a stream of JSON lines
(chat_send()); each change made is one of them, linked to its record."""
import json
import logging
import os
import sqlite3
import tempfile
import threading
import time
from datetime import datetime

from flask import Response, request, stream_with_context, url_for

import ai
import dates
import db
import recur
from .core import app, conn, local_now, now, today
from .forms import CONTEXT, NO_REPEAT
from .tasks import landing

log = logging.getLogger(__name__)
STALE = 3600  # seconds: a conversation untouched this long isn't continued
STEPS = 12  # the most calls to Claude in one turn
ROWS = 100  # the most rows query() answers with
CELL = 500  # characters of one value query() answers with
busy = threading.Lock()  # one turn at a time


class Wrong(Exception):
    """A tool call that can't be done: its message goes back to Claude as the tool's error."""


# ------------------------------------------------------------------ the tools

WHERE = {"type": "string", "enum": ["inbox", "next", "waiting", "someday", "project"],
         "description": "inbox; next, waiting or someday: H0 (no project) with that step; project: a step of project_id"}
TASK_FIELDS = {
    "title": {"type": "string"},
    "notes": {"type": "string", "description": "Markdown; replaces the notes"},
    "where": WHERE,
    "project_id": {"type": "integer", "description": "with where=project"},
    "step": {"type": "string", "enum": ["next", "waiting", "later"],
             "description": "a project step's; later unless the person asks for next or waiting"},
    "due": {"type": "string", "description": "in words or YYYY-MM-DD; a someday task's tickler; \"\" clears"},
    "recur": {"type": "string", "description": "daily|weekly|monthly|yearly, \"every N days|weeks|months|years\", "
                                               "optionally + \" after done\"; \"\" clears"},
    "remind": {"type": "string", "description": "when to send a phone reminder, local time; \"\" clears"},
    "category": {"type": "string", "description": "a word or two; \"\" clears"},
    "contexts": {"type": "array", "items": {"type": "string"}, "description": "one-word names; replaces the task's"},
    "serves": {"type": ["integer", "null"], "description": "an H0 task's goal or area (horizons id); null unlinks"},
}
SERVES = {"type": ["integer", "null"], "description": "the goal or area (horizons id) it serves; null unlinks"}
WHEN = {"type": "string", "description": "local time, YYYY-MM-DD HH:MM"}


def tool(name, description, properties, required=()):
    return {"name": name, "description": description,
            "input_schema": {"type": "object", "properties": properties, "required": list(required),
                             "additionalProperties": False}}


TOOLS = [
    tool("query", "Read the database: one SQLite SELECT (or WITH). Answers with at most 100 rows as JSON.",
         {"sql": {"type": "string"}}, ["sql"]),
    tool("add_task", "Add a task. Without `where` it goes to the inbox.", TASK_FIELDS, ["title"]),
    tool("update_task", "Change an open task: only the fields given. where=inbox sends it back to be processed from "
         "scratch (it keeps only title, category and notes); where=reference turns it into a reference item.",
         {"id": {"type": "integer"}, **TASK_FIELDS,
          "where": {**WHERE, "enum": [*WHERE["enum"], "reference"]}}, ["id"]),
    tool("set_task_state", "complete (a repeating task makes its next instance), abandon (= delete) or revive a task.",
         {"id": {"type": "integer"}, "action": {"type": "string", "enum": ["complete", "abandon", "revive"]}},
         ["id", "action"]),
    tool("add_project", "Add a project.", {"title": {"type": "string"}, "outcome": {"type": "string"},
                                           "notes": {"type": "string"}, "serves": SERVES}, ["title"]),
    tool("update_project", "Change a project: only the fields given; \"\" clears the outcome.",
         {"id": {"type": "integer"}, "title": {"type": "string"}, "outcome": {"type": "string"},
          "notes": {"type": "string"}, "serves": SERVES}, ["id"]),
    tool("set_project_state", "Close a project as done or abandoned (its open steps close with it), or revive one.",
         {"id": {"type": "integer"}, "action": {"type": "string", "enum": ["done", "abandon", "revive"]}},
         ["id", "action"]),
    tool("add_reference", "Add a reference item.", {"title": {"type": "string"}, "notes": {"type": "string"}},
         ["title"]),
    tool("update_reference", "Change a reference item: only the fields given.",
         {"id": {"type": "integer"}, "title": {"type": "string"}, "notes": {"type": "string"}}, ["id"]),
    tool("add_horizon", "Add a goal (H3) or an area of focus (H2).",
         {"level": {"type": "string", "enum": ["goal", "area"]}, "title": {"type": "string"},
          "outcome": {"type": "string", "description": "a goal's \"done when\", an area's standard"},
          "notes": {"type": "string"}, "serves": {**SERVES, "description": "a goal's area (horizons id)"}},
         ["level", "title"]),
    tool("update_horizon", "Change a horizon: only the fields given. The purpose and vision are one note each "
         "(notes); outcome is a goal's or area's; vision (its line in the vision) and balance an area's; serves a goal's.",
         {"id": {"type": "integer"}, "title": {"type": "string"}, "notes": {"type": "string"},
          "outcome": {"type": "string", "description": "\"\" clears"},
          "vision": {"type": "string", "description": "\"\" clears"},
          "balance": {"type": ["integer", "null"], "minimum": -3, "maximum": 3,
                      "description": "-3 far too little attention .. 0 balanced .. 3 far too much; null clears"},
          "serves": {**SERVES, "description": "a goal's area (horizons id); null unlinks"}}, ["id"]),
    tool("delete_horizon", "Delete a goal or area for good (what serves it stays, unlinked).",
         {"id": {"type": "integer"}}, ["id"]),
    tool("update_context", "Rename a context; a name another context has merges the two.",
         {"id": {"type": "integer"}, "name": {"type": "string"}}, ["id", "name"]),
    tool("delete_context", "Delete a context for good (its tasks stay, without it).", {"id": {"type": "integer"}},
         ["id"]),
    tool("timer", "start timing an open task (stopping what's running), or stop the timer.",
         {"action": {"type": "string", "enum": ["start", "stop"]}, "task_id": {"type": "integer"}}, ["action"]),
    tool("update_time_entry", "Change a time entry's start or end (setting the running one's end stops it).",
         {"id": {"type": "integer"}, "start": WHEN, "end": WHEN}, ["id"]),
    tool("delete_time_entry", "Delete a time entry.", {"id": {"type": "integer"}}, ["id"]),
    tool("move", "Reorder a list: move one item to its top or bottom, or before or after another of the same list. "
         "task: in its task list (Inbox, Next, Waiting or Someday); step: among its project's open steps (next "
         "actions stay first); project: the open projects; goal, area, context: theirs.",
         {"kind": {"type": "string", "enum": ["task", "step", "project", "goal", "area", "context"]},
          "id": {"type": "integer"}, "to": {"type": "string", "enum": ["top", "bottom", "before", "after"]},
          "other_id": {"type": "integer", "description": "with before or after"}}, ["kind", "id", "to"]),
]

READS = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, getattr(sqlite3, "SQLITE_RECURSIVE", 33)}


def query(c, sql):
    """The rows of one read-only statement, as JSON: anything but reading (a write, a PRAGMA, ATTACH) is refused by
    SQLite itself, through the authorizer."""
    c.set_authorizer(lambda action, *_: sqlite3.SQLITE_OK if action in READS else sqlite3.SQLITE_DENY)
    try:
        cur = c.execute(sql)
        rows = cur.fetchmany(ROWS + 1)
    except sqlite3.Error as e:
        raise Wrong(f"SQLite: {e}")
    finally:
        c.set_authorizer(None)
    cols = [d[0] for d in cur.description or ()]
    cut = lambda v: v[:CELL] + "…" if isinstance(v, str) and len(v) > CELL else v
    out = [dict(zip(cols, map(cut, r))) for r in rows[:ROWS]]
    more = f"\n(only the first {ROWS} rows)" if len(rows) > ROWS else ""
    return json.dumps(out, ensure_ascii=False) + more


def due(raw):
    if raw == "":
        return None
    d = dates.parse(raw, today())
    if not d:
        raise Wrong(f"Unreadable date {raw!r}.")
    return d.isoformat()


def rule(raw):
    if raw == "":
        return None
    if not recur.parse(raw):
        raise Wrong(f"Unreadable repeat rule {raw!r}: daily, weekly, monthly, yearly or every N days/weeks/months/years.")
    return raw


def reminder(raw):
    if raw == "":
        return None
    when = dates.parse_when(raw, local_now())
    if not when:
        raise Wrong(f"Unreadable reminder time {raw!r}.")
    if when <= local_now():
        raise Wrong(f"Reminder time {raw!r} has passed.")
    return db.iso(when.astimezone())


def context_names(names):
    names = [n.strip().removeprefix("@") for n in names]
    if bad := [n for n in names if not CONTEXT.fullmatch(n)]:
        raise Wrong(f"Not a context name (one word, starting with a letter): {', '.join(bad)}.")
    return names


def task_fields(c, args, current=None):
    """The db.update_task() fields for a tool's arguments; raises Wrong for one that can't be."""
    fields = {k: args[k] for k in ("title", "notes") if k in args}
    if "title" in fields and not fields["title"].strip():
        raise Wrong("A title can't be blank.")
    where, step = args.get("where"), args.get("step")
    if where is None and step:  # a new step where it is: in its project, or H0
        where = "project" if current and current["project_id"] else step
    if where == "inbox":
        fields.update(project_id=None, ground=0)
    elif where in ("next", "waiting", "someday"):
        fields.update(project_id=None, ground=1, step=where)
    elif where == "project":
        pid = args.get("project_id") or (current and current["project_id"])
        if not pid or not db.get_project(c, pid):
            raise Wrong(f"No project {pid}." if pid else "where=project needs project_id.")
        if step not in (None, "next", "waiting", "later"):
            raise Wrong("A project step is next, waiting or later.")
        moved = not current or current["project_id"] != pid
        fields.update(project_id=pid, ground=0)
        if step or moved:
            fields["step"] = step or ("waiting" if current and current["step"] == "waiting" else "later")
    if "due" in args:
        fields["due_date"] = due(args["due"])
    if "recur" in args:
        fields["recur"] = rule(args["recur"])
    if "remind" in args:
        fields["remind_at"] = reminder(args["remind"])
    if "category" in args:
        fields["category"] = args["category"].strip() or None
    after = db._fit_step({k: fields[k] for k in ("project_id", "ground", "step") if k in fields}, current, today())
    after = after.get("step", current and current["step"])
    if fields.get("recur") and after in NO_REPEAT:
        raise Wrong("A waiting or someday task doesn't repeat.")
    has_due = fields["due_date"] if "due_date" in fields else current and current["due_date"]
    if fields.get("recur") and not has_due:
        fields["due_date"] = today().isoformat()  # a repeat is always dated
    return fields


def task_line(c, id, verb):
    t = db.get_task(c, id)
    return f"{verb} “{t['label']}”", url_for("task_view", id=id)


def add_task(c, args):
    fields = task_fields(c, {"where": "inbox", **args})
    title = fields.pop("title")
    contexts = context_names(args.get("contexts", []))
    id = db.add_task(c, title, today=today(), contexts=contexts, **fields)
    if "serves" in args:
        db.link_task(c, id, args["serves"])
    text, href = task_line(c, id, "Added")
    return f"Added task {id}.", (f"{text} to {landing(db.get_task(c, id))[0]}", href)


def open_task(c, id):
    t = db.get_task(c, id)
    if not t:
        raise Wrong(f"No task {id}.")
    return t


def update_task(c, args):
    t = open_task(c, args["id"])
    if t["state"] != "open":
        raise Wrong(f"Task {t['id']} is {t['state']}: revive it first.")
    if args.get("where") == "reference":
        item = db.task_to_reference(c, [t["id"]], now())[0]
        return f"Task {t['id']} is now reference item {item}.", (f"Filed “{t['label']}” to Reference",
                                                                 url_for("reference_view", id=item))
    if args.get("where") == "inbox":
        db.send_to_inbox(c, t["id"])
        t = db.get_task(c, t["id"])
        args = {k: v for k, v in args.items() if k in ("id", "title", "notes", "category")}
    fields = task_fields(c, {k: v for k, v in args.items() if k != "id"}, t)
    if "contexts" in args:
        db.set_task_contexts(c, t["id"], context_names(args["contexts"]))
    db.update_task(c, t["id"], today=today(), **fields)
    if "serves" in args:
        db.link_task(c, t["id"], args["serves"])
    text, href = task_line(c, t["id"], "Changed")
    return f"Changed task {t['id']}.", (f"{text} · {landing(db.get_task(c, t['id']))[0]}", href)


def set_task_state(c, args):
    t, action = open_task(c, args["id"]), args["action"]
    if action == "revive":
        if t["state"] == "open":
            raise Wrong(f"Task {t['id']} is open.")
        db.revive_task(c, t["id"])
        text, href = task_line(c, t["id"], "Revived")
        return f"Revived task {t['id']}.", (text, href)
    if t["state"] != "open":
        raise Wrong(f"Task {t['id']} is already {t['state']}.")
    if action == "complete":
        new = db.complete_task(c, t["id"], today(), now())
        said = f"Done task {t['id']}." + (f" Its next instance is task {new}." if new else "")
        return said, (f"Done “{t['label']}”", url_for("task_view", id=t["id"]))
    db.abandon_task(c, t["id"], now())
    return f"Abandoned task {t['id']}.", (f"Abandoned “{t['label']}”", url_for("task_view", id=t["id"]))


def project(c, id):
    p = db.get_project(c, id)
    if not p:
        raise Wrong(f"No project {id}.")
    return p


def add_project(c, args):
    if not args["title"].strip():
        raise Wrong("A title can't be blank.")
    id = db.add_project(c, args["title"], notes=args.get("notes", ""))
    if args.get("outcome"):
        db.set_project_outcome(c, id, args["outcome"])
    if "serves" in args:
        db.link_project(c, id, args["serves"])
    return f"Added project {id}.", (f"Added project “{args['title']}”", url_for("project_view", id=id))


def update_project(c, args):
    p = project(c, args["id"])
    fields = {k: args[k] for k in ("title", "notes") if k in args}
    if fields:
        if "title" in fields and not fields["title"].strip():
            raise Wrong("A title can't be blank.")
        db.update_project(c, p["id"], **fields)
    if "outcome" in args:
        db.set_project_outcome(c, p["id"], args["outcome"])
    if "serves" in args:
        db.link_project(c, p["id"], args["serves"])
    title = fields.get("title", p["title"])
    return f"Changed project {p['id']}.", (f"Changed project “{title}”", url_for("project_view", id=p["id"]))


def set_project_state(c, args):
    p, action = project(c, args["id"]), args["action"]
    href = url_for("project_view", id=p["id"])
    if action == "revive":
        if p["state"] == "open":
            raise Wrong(f"Project {p['id']} is open.")
        db.revive_project(c, p["id"])
        return f"Revived project {p['id']}.", (f"Revived project “{p['title']}”", href)
    if p["state"] != "open":
        raise Wrong(f"Project {p['id']} is already {p['state']}.")
    db.close_project(c, p["id"], "done" if action == "done" else "abandoned", now=now())
    word = "Done" if action == "done" else "Abandoned"
    return f"{word} project {p['id']}.", (f"{word} project “{p['title']}”", href)


def add_reference(c, args):
    if not args["title"].strip():
        raise Wrong("A title can't be blank.")
    id = db.add_reference(c, args["title"], notes=args.get("notes", ""))
    return f"Added reference item {id}.", (f"Added “{args['title']}” to Reference", url_for("reference_view", id=id))


def update_reference(c, args):
    item = db.get_reference(c, args["id"])
    if not item:
        raise Wrong(f"No reference item {args['id']}.")
    fields = {k: args[k] for k in ("title", "notes") if k in args}
    if "title" in fields and not fields["title"].strip():
        raise Wrong("A title can't be blank.")
    db.update_reference(c, item["id"], **fields)
    title = fields.get("title", item["title"])
    return f"Changed reference item {item['id']}.", (f"Changed “{title}”", url_for("reference_view", id=item["id"]))


def horizon(c, id):
    h = db.get_horizon(c, id)
    if not h:
        raise Wrong(f"No horizon {id}.")
    return h


def horizon_line(c, id, verb):
    h = db.get_horizon(c, id)
    return f"{verb} {h['level']} “{h['title']}”", url_for("horizon_view", id=id)


def add_horizon(c, args):
    level, title = args["level"], args["title"].strip()
    if level not in ("goal", "area"):
        raise Wrong("Only goals and areas can be added.")
    if not title:
        raise Wrong("A title can't be blank.")
    if args.get("serves") is not None and level != "goal":
        raise Wrong("Only a goal serves an area.")
    id = db.add_horizon(c, level, title)
    if args.get("notes"):
        db.update_horizon(c, id, notes=args["notes"])
    if args.get("outcome"):
        db.set_horizon_outcome(c, id, args["outcome"])
    if args.get("serves") is not None:
        db.set_goal_area(c, id, args["serves"])
    return f"Added {level} {id}.", horizon_line(c, id, "Added")


def update_horizon(c, args):
    h = horizon(c, args["id"])
    owns = {"outcome": ("goal", "area"), "vision": ("area",), "balance": ("area",), "serves": ("goal",)}
    if bad := [k for k, levels in owns.items() if k in args and h["level"] not in levels]:
        raise Wrong(f"A {h['level']} has no {', '.join(bad)}.")
    if args.get("balance") is not None and args["balance"] not in range(-3, 4):
        raise Wrong("A balance is -3 .. 3.")
    fields = {k: args[k] for k in ("title", "notes") if k in args}
    if "title" in fields and not fields["title"].strip():
        raise Wrong("A title can't be blank.")
    if fields:
        db.update_horizon(c, h["id"], **fields)
    if "outcome" in args:
        db.set_horizon_outcome(c, h["id"], args["outcome"])
    if "vision" in args:
        db.set_area_vision(c, h["id"], args["vision"])
    if "balance" in args:
        db.set_area_balance(c, h["id"], args["balance"])
    if "serves" in args:
        db.set_goal_area(c, h["id"], args["serves"])
    return f"Changed {h['level']} {h['id']}.", horizon_line(c, h["id"], "Changed")


def delete_horizon(c, args):
    h = horizon(c, args["id"])
    if h["level"] not in ("goal", "area"):
        raise Wrong(f"The {h['level']} can't be deleted.")
    db.delete_horizon(c, h["id"])
    return f"Deleted {h['level']} {h['id']}.", (f"Deleted {h['level']} “{h['title']}”", None)


def context(c, id):
    x = db.get_context(c, id)
    if not x:
        raise Wrong(f"No context {id}.")
    return x


def update_context(c, args):
    x = context(c, args["id"])
    name = context_names([args["name"]])[0]
    into = db.get_context(c, db.rename_context(c, x["id"], name))
    if into["id"] != x["id"]:
        return f"Merged context {x['id']} into {into['id']}.", (f"Merged @{x['name']} into @{into['name']}", None)
    return f"Renamed context {x['id']}.", (f"Renamed @{x['name']} to @{name}", None)


def delete_context(c, args):
    x = context(c, args["id"])
    db.delete_context(c, x["id"])
    return f"Deleted context {x['id']}.", (f"Deleted @{x['name']}", None)


def timer(c, args):
    if args["action"] == "stop":
        running = db.timer_running(c)
        if not running:
            raise Wrong("The timer isn't running.")
        db.timer_stop(c, now())
        return "Stopped the timer.", (f"Stopped the timer on “{running['title']}”", url_for("timer_view"))
    if "task_id" not in args:
        raise Wrong("start needs task_id.")
    t = open_task(c, args["task_id"])
    if t["state"] != "open":
        raise Wrong(f"Task {t['id']} is {t['state']}.")
    db.timer_start(c, t["id"], now())
    return f"Timing task {t['id']}.", (f"Started the timer on “{t['label']}”", url_for("timer_view"))


def past_time(raw):
    try:
        when = datetime.fromisoformat(raw.strip()).astimezone()  # a time without a zone is local
    except ValueError:
        raise Wrong(f"Unreadable time {raw!r}: YYYY-MM-DD HH:MM, local.") from None
    if when > now():
        raise Wrong(f"{raw} is in the future.")
    return db.iso(when)


def entry(c, id):
    e = db.get_entry(c, id)
    if not e:
        raise Wrong(f"No time entry {id}.")
    return e


def update_time_entry(c, args):
    e = entry(c, args["id"])
    fields = {col: past_time(args[k]) for k, col in (("start", "start_time"), ("end", "end_time")) if k in args}
    start, end = fields.get("start_time", e["start_time"]), fields.get("end_time", e["end_time"])
    if end and end < start:
        raise Wrong("The end is before the start.")
    db.update_entry(c, e["id"], **fields)
    t = db.get_task(c, e["task_id"])
    return f"Changed time entry {e['id']}.", (f"Changed a time entry of “{t['label']}”", url_for("timer_view"))


def delete_time_entry(c, args):
    e = entry(c, args["id"])
    t = db.get_task(c, e["task_id"])
    db.delete_entry(c, e["id"])
    return f"Deleted time entry {e['id']}.", (f"Deleted a time entry of “{t['label']}”", url_for("timer_view"))


def in_order(c, kind, id):
    """The list an item is in: its ids in order, a function putting them in a new order, the item's name and link."""
    if kind in ("task", "step"):
        t = open_task(c, id)
        name, href = f"“{t['label']}”", url_for("task_view", id=id)
        if kind == "step":
            if t["state"] != "open" or not t["project_id"]:
                raise Wrong(f"Task {id} is not an open project step.")
            pid = t["project_id"]
            ids = [r["id"] for r in db.project_tasks(c, pid)]
            return ids, lambda ids: db.reorder_project(c, pid, ids), name, href
        which = db.list_of(c, id)
        if not which:
            raise Wrong(f"Task {id} is in no task list (closed, or a later step: use kind=step).")
        ids = [r[0] for r in c.execute(f"""SELECT t.id FROM tasks t LEFT JOIN list_positions lp ON lp.task_id = t.id
            WHERE {db.LIST} = ? ORDER BY {db.LIST_ORDER[which]}""", (which,))]
        return ids, lambda ids: db.reorder_tasks(c, ids), name, href
    if kind == "project":
        p = project(c, id)
        ids = [r["id"] for r in db.open_projects(c)]
        return ids, lambda ids: db.reorder_projects(c, ids), f"“{p['title']}”", url_for("project_view", id=id)
    if kind in ("goal", "area"):
        h = horizon(c, id)
        ids = [r["id"] for r in db.horizons(c)[kind]]
        return ids, lambda ids: db.reorder_horizons(c, kind, ids), f"“{h['title']}”", url_for("horizon_view", id=id)
    x = context(c, id)
    return [r["id"] for r in db.contexts(c)], lambda ids: db.reorder_contexts(c, ids), f"@{x['name']}", None


def move(c, args):
    kind, id, to, other = args["kind"], args["id"], args["to"], args.get("other_id")
    ids, reorder, name, href = in_order(c, kind, id)
    if id not in ids:
        raise Wrong(f"{kind} {id} is in no open list to reorder.")
    ids.remove(id)
    if to in ("before", "after"):
        if other not in ids:
            raise Wrong(f"{kind} {other} isn't in the same list." if other else f"{to} needs other_id.")
        at = ids.index(other) + (to == "after")
    else:
        at = 0 if to == "top" else len(ids)
    ids.insert(at, id)
    reorder(ids)
    where = {"top": "to the top", "bottom": "to the bottom"}.get(to) or f"{to} {in_order(c, kind, other)[2]}"
    return f"Moved {kind} {id} {where}.", (f"Moved {name} {where}", href)


WRITES = {"add_task": add_task, "update_task": update_task, "set_task_state": set_task_state,
          "add_project": add_project, "update_project": update_project, "set_project_state": set_project_state,
          "add_reference": add_reference, "update_reference": update_reference, "add_horizon": add_horizon,
          "update_horizon": update_horizon, "delete_horizon": delete_horizon, "update_context": update_context,
          "delete_context": delete_context, "timer": timer, "update_time_entry": update_time_entry,
          "delete_time_entry": delete_time_entry, "move": move}


def run_tool(c, name, args):
    """(what Claude is told, the chat's line (text, href) or None). Each write is one transaction: all or nothing."""
    if name == "query":
        return query(c, args.get("sql", "")), None
    if name not in WRITES:
        raise Wrong(f"No tool {name}.")
    try:
        with db.transaction(c):
            return WRITES[name](c, args)
    except ValueError as e:  # db's own refusal (a link to the wrong level, a task not H0): nothing was written
        raise Wrong(str(e)) from None


# ------------------------------------------------------------------ the conversation

def chat_file():
    """The conversation, kept beside the database like the review's summary."""
    return os.path.join(os.path.dirname(os.path.abspath(app.config.get("DB_PATH") or db.DB_PATH)), "chat.json")


def saved():
    """The conversation's messages, as the API takes them, and when it was last used; ([], None) for none."""
    try:
        with open(chat_file(), encoding="utf-8") as f:
            kept = json.load(f)
        return list(kept["messages"]), float(kept["used"])
    except (OSError, ValueError, KeyError, TypeError):
        return [], None


def save(messages):
    """Through a temp file of its own, replaced in one step, as the review's summary."""
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=os.path.dirname(chat_file()), prefix=".chat-",
                                     suffix=".tmp", delete=False) as f:
        json.dump({"messages": messages, "used": time.time()}, f, ensure_ascii=False)
    try:
        os.replace(f.name, chat_file())
    except OSError:
        os.unlink(f.name)
        raise


def forget():
    try:
        os.remove(chat_file())
    except FileNotFoundError:
        pass


def plain(block):
    """A response's content block as the dict a request takes back (thinking blocks unchanged, signature included)."""
    if hasattr(block, "to_dict"):
        return block.to_dict()
    return {k: v for k, v in vars(block).items() if v is not None}


def where_from(page, opened):
    """The message's first line: now, the page, and the record open over it."""
    line = f"[{local_now():%a %Y-%m-%d %H:%M}; page {page or '/'}"
    return line + (f"; open {opened}]" if opened else "]")


def turn(c, messages, text):
    """One turn: Claude answers `text`, calling tools until it's done. Yields the chat's events; `messages` grows
    with the turn (left as it was if the turn fails: no call, cut off, too many steps; so the conversation stays valid)."""
    start = len(messages)
    messages.append({"role": "user", "content": text})
    system = ai.CHAT + "\n\nThe schema:\n" + db.SCHEMA
    for _ in range(STEPS):
        r = ai.converse(system, TOOLS, messages)
        if r is None:
            del messages[start:]
            yield {"type": "error", "text": "Claude couldn't be reached. Nothing more was changed."}
            return
        messages.append({"role": "assistant", "content": [plain(b) for b in r.content]})
        said = "".join(b.text for b in r.content if b.type == "text").strip()
        if said:
            yield {"type": "text", "text": said}
        if r.stop_reason != "tool_use":
            if r.stop_reason not in ("end_turn", "stop_sequence"):  # cut off, maybe mid tool use: not kept
                del messages[start:]
                yield {"type": "error", "text": f"Claude stopped ({r.stop_reason})."}
            return
        results = []
        for b in r.content:
            if b.type != "tool_use":
                continue
            try:
                told, line = run_tool(c, b.name, b.input or {})
                results.append({"type": "tool_result", "tool_use_id": b.id, "content": told})
                if line:
                    yield {"type": "change", "text": line[0], "href": line[1]}
            except Wrong as e:
                results.append({"type": "tool_result", "tool_use_id": b.id, "content": str(e), "is_error": True})
            except Exception as e:  # a bug or a constraint: Claude is told, the turn goes on
                log.exception("chat: %s", b.name)
                results.append({"type": "tool_result", "tool_use_id": b.id, "content": f"Failed: {e}", "is_error": True})
        messages.append({"role": "user", "content": results})
    del messages[start:]
    yield {"type": "error", "text": "Stopped: that took too many steps."}


@app.post("/chat")
def chat_send():
    """One turn of the chat, as JSON lines: fresh (the conversation was too old to go on), text, change, error, then
    done (with `changed`: the page should show what changed). The page reloads to show a change (static/chat.js), so
    a project made here needs no X-Projects-Changed (which a streamed answer couldn't send anyway)."""
    text = (request.form.get("text") or "").strip()
    if not text or not ai.enabled():
        return ("", 400)
    page, opened = request.form.get("page", ""), request.form.get("open", "")

    def lines():
        if not busy.acquire(blocking=False):  # here, not before: a stream never read never runs its finally
            yield json.dumps({"type": "error", "text": "Still working on the last message."}) + "\n"
            yield json.dumps({"type": "done", "changed": False}) + "\n"
            return
        try:
            c, changed = conn(), False
            messages, used = saved()
            if used and time.time() - used > STALE:
                messages = []
                yield json.dumps({"type": "fresh"}) + "\n"
            # Saved only once the turn has run to its end (a failed one has cut itself back): a page left mid-turn
            # closes this at a yield, maybe between a tool use and its result, and the file stays as before the turn.
            for event in turn(c, messages, f"{where_from(page, opened)}\n{text}"):
                changed = changed or event["type"] == "change"
                yield json.dumps(event, ensure_ascii=False) + "\n"
            save(messages)
            yield json.dumps({"type": "done", "changed": changed}) + "\n"
        finally:
            busy.release()

    return Response(stream_with_context(lines()), mimetype="application/x-ndjson")


@app.post("/chat/new")
def chat_new():
    """New chat: the conversation is forgotten."""
    forget()
    return ("", 204)
