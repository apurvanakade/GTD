"""Tasks: made, filed, ordered, closed and revived, and the lists they show in."""
import re
from datetime import date

import recur

from .project import _open_top, project_tasks, reorder_project
from .schema import _insert, _top, _update, atomic, iso, stamp
from .sql import (AGENDA, CATEGORY_JOIN, CLOSED_SQL, DUE, INBOX, LATEST, LIST, LIST_ORDER, MAYBE, NEXT_LIST, NEXT_ORDER,
                  PLAIN_ORDER, PROJECT_SELECT, TASK_COLS, TASK_FROM, TASK_SELECT, TICKLED, WAITING_ORDER, _same_repeat)
from .tags import set_task_category, set_task_contexts
from .timer import _stop_timer_on

# State changes via complete/abandon/revive. remind_at is a UTC ISO time; reminded_at is set once it has been sent.
TASK_FIELDS = {"title", "notes", "step", "project_id", "due_date", "recur", "ground", "position", "remind_at"}


@atomic
def add_task(c, title, today=None, contexts=(), category=None, **fields):
    """`today` is for _fit_step(); `contexts`: names, made if new; `category`: set_task_category()."""
    if fields.get("project_id") and "position" not in fields:  # a new step goes to the top, under the next action
        fields["position"] = _top(c, "tasks", "project_id = ?", fields["project_id"])
    id = _insert(c, "tasks", TASK_FIELDS, _fit_step({"title": title, **fields}, today=today))
    _arrive(c, id, None)
    _reopen_project(c, id)
    _next_to_top(c, id, was_next=False)
    set_task_contexts(c, id, contexts)
    set_task_category(c, id, category)
    return id


@atomic
def update_task(c, id, today=None, **fields):
    """`today` is for _fit_step(). A `category` given is set_task_category()'s (None or blank clears it). A task
    leaving H0 loses its area (only an H0 task has one), as in send_to_inbox(). No such task: nothing happens."""
    current = get_task(c, id)
    if current is None:
        return
    if "category" in fields:
        set_task_category(c, id, fields.pop("category"))
    if fields.get("project_id") and fields["project_id"] != current["project_id"] and "position" not in fields:
        fields["position"] = _top(c, "tasks", "project_id = ?", fields["project_id"])  # filed: top of its project
    was = list_of(c, id)
    place = ("project_id", "ground", "step")
    _update(c, "tasks", TASK_FIELDS, id, _fit_step(fields, current, today))
    _arrive(c, id, was)
    moved = get_task(c, id)
    if any(moved[k] != current[k] for k in place):
        drop_suggestion(c, id)  # filed: the person has chosen
    if "remind_at" in fields and fields["remind_at"] != current["remind_at"]:
        c.execute("UPDATE tasks SET reminded_at = NULL WHERE id = ?", (id,))  # a new time is sent again
    if current["ground"]:
        c.execute("DELETE FROM task_areas WHERE task_id = ? AND (SELECT NOT ground FROM tasks WHERE id = ?)", (id, id))
    _reopen_project(c, id)
    _next_to_top(c, id, was_next=current["step"] == "next")


@atomic
def send_to_inbox(c, id):
    """Back to the inbox, to be clarified from scratch: an open task keeps only its title, category, notes and time;
    its project or H0, step, due date, repeat, reminder, contexts, area and someday review go. On top of the Inbox."""
    t = get_task(c, id)
    if t is None or t["state"] != "open":
        return False
    update_task(c, id, project_id=None, ground=0, step=None, position=None, due_date=None, recur=None, remind_at=None)
    for table in ("task_contexts", "task_areas", "task_reviews", "task_review_history"):
        c.execute(f"DELETE FROM {table} WHERE task_id = ?", (id,))
    return True


@atomic
def suggest_place(c, id, to, reason=""):
    """Offer `to` (an open project's id, or a list: task_suggestions.list) on task `id`'s row."""
    project_id, which = (int(to), None) if str(to).isdigit() else (None, to)
    c.execute("INSERT OR REPLACE INTO task_suggestions (task_id, project_id, list, reason) VALUES (?, ?, ?, ?)",
              (id, project_id, which, reason))


@atomic
def drop_suggestion(c, id):
    c.execute("DELETE FROM task_suggestions WHERE task_id = ?", (id,))


def list_of(c, id):
    return (c.execute(f"SELECT {LIST} FROM tasks t WHERE t.id = ?", (id,)).fetchone() or [None])[0]


def _arrive(c, id, was):
    """A task that has just come into a list (it was in `was`) goes to its top, like every new item."""
    now = list_of(c, id)
    if now and now != was:
        top = _top(c, "tasks t JOIN list_positions lp ON lp.task_id = t.id", f"{LIST} = ?", now, col="lp.position")
        c.execute("INSERT OR REPLACE INTO list_positions (task_id, position) VALUES (?, ?)", (id, top))


@atomic
def reorder_tasks(c, ids):
    """A task list's dragged rows (Inbox, a band of Next, Waiting, Someday, what the context filter leaves of them), in
    their new order: they take the places those rows hold in the whole list, so its other rows don't move. Rows of
    several lists (the Inbox's tickled someday tasks) each reorder their own list. Those in no list (closed ones) are
    ignored."""
    lists = {}
    for id in ids:
        if which := list_of(c, id):
            lists.setdefault(which, []).append(id)
    for which, moved in lists.items():
        _reorder_list(c, which, moved)


def _reorder_list(c, which, moved):
    whole = [r[0] for r in c.execute(f"""SELECT t.id FROM tasks t LEFT JOIN list_positions lp ON lp.task_id = t.id
        WHERE {LIST} = ? ORDER BY {LIST_ORDER[which]}""", (which,))]
    here = set(whole) & set(moved)
    order = iter([id for id in moved if id in here])
    placed = [next(order) if id in here else id for id in whole]
    c.executemany("INSERT OR REPLACE INTO list_positions (task_id, position) VALUES (?, ?)",
                  [(id, n) for n, id in enumerate(placed)])


def _reopen_project(c, id):
    """A done or abandoned project with an open task (a step revived) isn't closed any more: it comes back open,
    like a revived project."""
    p = c.execute(f"""SELECT id FROM projects WHERE state IN {CLOSED_SQL}
        AND id = (SELECT project_id FROM tasks WHERE id = ? AND state = 'open')""", (id,)).fetchone()
    if p:
        c.execute("UPDATE projects SET state = 'open', completed_at = NULL, position = ? WHERE id = ?",
                  (_open_top(c), p["id"]))


def _fit_step(fields, current=None, today=None):
    """An inbox item has no step, and drops any it's given. An H0 task is next, waiting or someday: next unless
    told or already one of the others (a later step arriving from a project is next). One joining a project leaves
    H0 and becomes a later step unless told otherwise, or already waiting. A someday H0 task's date is its tickler,
    so one made someday, or becoming someday, drops a date that has already come (`today`, else the system's date),
    or it would be back in the Inbox at once. One already someday keeps a date set to a past day: tickled now."""
    project_id = fields["project_id"] if "project_id" in fields else current and current["project_id"]
    ground = fields["ground"] if "ground" in fields else current and current["ground"]
    if not project_id and not ground:
        fields["step"] = None
        return fields
    step = fields.get("step") or (current and current["step"])
    if not project_id:
        fields["step"] = step if step in ("waiting", "someday") else "next"
        due = fields["due_date"] if "due_date" in fields else current and current["due_date"]
        day = (today or date.today()).isoformat()
        if fields["step"] == "someday" and due and due <= day and not (current and current["step"] == "someday"):
            fields["due_date"] = None
        return fields
    if "project_id" in fields:
        moved = current and (current["ground"] or current["project_id"] != fields["project_id"])
        if moved and fields.get("step") in (None, "someday"):  # its next isn't this project's
            fields["step"] = "waiting" if current["step"] == "waiting" else "later"
        fields["ground"] = 0
    if fields.get("step") == "someday":  # H0's only
        fields["step"] = "later"
    if not fields.get("step") and not (current and current["step"]):
        fields["step"] = "later"
    elif "step" in fields and not fields["step"]:
        fields.pop("step")
    return fields


def _next_to_top(c, id, was_next):
    """A step that has just become next moves to the top of its project, the others shifting down in order."""
    t = get_task(c, id)
    if was_next or not t or t["state"] != "open" or t["step"] != "next" or not t["project_id"]:
        return
    reorder_project(c, t["project_id"], [id, *(s["id"] for s in project_tasks(c, t["project_id"]) if s["id"] != id)])


def get_task(c, id):
    return c.execute(f"{TASK_SELECT} WHERE t.id = ?", (id,)).fetchone()


@atomic
def delete_task(c, id):
    """Hard delete, time included. The UI abandons a task first; only an abandoned one is deleted for good."""
    c.execute("DELETE FROM tasks WHERE id = ?", (id,))


@atomic
def abandon_task(c, id, now=None):
    """A soft delete (stopping its timer): the open task leaves every list but stays on Done, revivable. A closed
    one stays as it is."""
    if not c.execute("SELECT 1 FROM tasks WHERE id = ? AND state = 'open'", (id,)).fetchone():
        return
    _stop_timer_on(c, "task_id", id, now)
    drop_suggestion(c, id)
    c.execute("UPDATE tasks SET state = 'abandoned', completed_at = datetime('now') WHERE id = ?", (id,))


@atomic
def revive_task(c, id):
    """A done or abandoned task (the same but for the name) comes back where it was: a later step of its project, an
    H0 task (next, waiting or someday, as it was), or an inbox item. A done project it belongs to is reopened, since it
    has an open task again. A done repeat takes back the next instance its completion made (repeat_spawns), if that is
    still open with no time on it; nothing if it was deleted (next_id NULL). A completion from before repeat_spawns:
    the first such open instance made since."""
    t = get_task(c, id)
    if t is None or t["state"] == "open":
        return
    untouched = "n.state = 'open' AND NOT EXISTS (SELECT 1 FROM time_entries e WHERE e.task_id = n.id)"
    spawn = c.execute("SELECT next_id FROM repeat_spawns WHERE done_id = ?", (id,)).fetchone()
    if spawn:  # a row with next_id NULL (the instance was deleted) takes back nothing, never falls back to the guess
        c.execute(f"DELETE FROM tasks WHERE id = (SELECT n.id FROM tasks n WHERE n.id = ? AND {untouched})", (spawn[0],))
        c.execute("DELETE FROM repeat_spawns WHERE done_id = ?", (id,))
    elif t["state"] == "done" and t["recur"]:
        same, args = _same_repeat(t, "n")
        c.execute(f"""DELETE FROM tasks WHERE id = (SELECT n.id FROM tasks n {CATEGORY_JOIN.replace("t.id", "n.id")}
            WHERE {untouched} AND {same} AND n.id > ? AND n.created_at >= ? ORDER BY n.id LIMIT 1)""",
                  (*args, id, t["completed_at"]))
    c.execute("""UPDATE tasks SET state = 'open', step = CASE WHEN project_id IS NULL THEN step ELSE 'later' END,
        completed_at = NULL WHERE id = ?""", (id,))
    _arrive(c, id, None)
    _reopen_project(c, id)


# A ticked checklist box ("- [x]", as notes.js's TICKED_ALL): a repeat's next instance starts with it unticked.
TICKED = re.compile(r"^(\s*(?:[-*+]|\d+[.)]) \[)[xX](\](?: |$))", re.M)


@atomic
def complete_task(c, id, today, now=None):
    """Mark done (stopping its timer); a recurring task spawns its next instance. Returns the new task id or None.
    A next step's instance comes back as a later step: picking the next action stays a conscious decision. Its notes'
    checklist starts unticked.
    Like abandoning, it leaves the task where it was (an inbox item stays one), so revive_task() undoes it."""
    t = get_task(c, id)
    if t is None or t["state"] != "open":
        return None
    _stop_timer_on(c, "task_id", id, now)
    if not c.execute("""UPDATE tasks SET state = 'done', completed_at = datetime('now')
            WHERE id = ? AND state = 'open'""", (id,)).rowcount:
        return None  # finished meanwhile (a second tap, the phone's Done button): one next instance only
    drop_suggestion(c, id)
    new_id = None
    if recur.parse(t["recur"]):
        due = date.fromisoformat(t["due_date"]) if t["due_date"] else None
        next_due = recur.next_due(t["recur"], due, today)
        step = "later" if t["step"] == "next" and t["project_id"] else t["step"]
        notes = t["notes"] and TICKED.sub(r"\1 \2", t["notes"])
        new_id = add_task(c, t["title"], today=today, notes=notes, step=step, project_id=t["project_id"],
                          ground=t["ground"], recur=t["recur"], position=t["position"], due_date=next_due.isoformat(),
                          category=t["category"])
        c.execute("INSERT INTO task_areas (task_id, area_id) SELECT ?, area_id FROM task_areas WHERE task_id = ?",
                  (new_id, id))  # and keeps its area
        c.execute("INSERT INTO task_contexts (task_id, context_id) SELECT ?, context_id FROM task_contexts WHERE task_id = ?",
                  (new_id, id))  # and its contexts
        if t["list_position"] is not None:  # the next instance takes this one's place in its list
            c.execute("UPDATE list_positions SET position = ? WHERE task_id = ?", (t["list_position"], new_id))
        c.execute("INSERT OR REPLACE INTO repeat_spawns (done_id, next_id) VALUES (?, ?)", (id, new_id))
    return new_id


def due_reminders(c, now):
    """Open tasks whose reminder time has come and that haven't been sent yet."""
    return c.execute(f"""{TASK_SELECT} WHERE t.state = 'open' AND t.reminded_at IS NULL AND t.remind_at <= ?
        ORDER BY t.remind_at, t.id""", (iso(now),)).fetchall()


@atomic
def mark_reminded(c, id, now):
    c.execute("UPDATE tasks SET reminded_at = ? WHERE id = ?", (iso(now), id))


def tasks_with_step(c, step):
    """Open tasks at this step (project and H0 tasks; inbox items have none), in their list's order (Waiting's:
    unplaced ones H0's first, newest first)."""
    return c.execute(f"{TASK_SELECT} WHERE t.state = 'open' AND t.step = ? ORDER BY {WAITING_ORDER}", (step,)).fetchall()


def inbox_tasks(c):
    return c.execute(f"{TASK_SELECT} WHERE {INBOX} ORDER BY {PLAIN_ORDER}").fetchall()


def inbox_list(c, today):
    """The Inbox page's one task list: the someday tasks whose tickler date has come (in Someday's order), then the
    inbox items. Each keeps its own list's order (reorder_tasks())."""
    return c.execute(f"{TASK_SELECT} WHERE {TICKLED} ORDER BY {PLAIN_ORDER}",
                     (today.isoformat(),)).fetchall() + inbox_tasks(c)


def next_list(c):
    """The Next tab: the undated next actions, H0's and open projects', in its order. Dated ones are the calendar's."""
    return c.execute(f"{TASK_SELECT} WHERE {NEXT_LIST} ORDER BY {NEXT_ORDER}").fetchall()


def overdue(c, today):
    """The due tasks (DUE) whose day has passed, oldest first: the Agenda's overdue part."""
    return c.execute(f"""{TASK_SELECT} WHERE {DUE} AND t.due_date < ?
        ORDER BY t.due_date, t.created_at DESC, t.id DESC""", (today.isoformat(),)).fetchall()


def counts(c, today):
    one = lambda sql, *a: c.execute(sql, a).fetchone()[0]
    dated = "FROM tasks t LEFT JOIN projects p ON p.id = t.project_id"  # AGENDA needs the project as `p`
    return {
        "inbox": one(f"SELECT count(*) FROM tasks t WHERE {INBOX}") + one(f"SELECT count(*) FROM tasks t WHERE {TICKLED}", today.isoformat()),
        "agenda": one(f"SELECT count(*) {dated} WHERE {AGENDA}", today.isoformat()),
        "overdue": one(f"SELECT count(*) {dated} WHERE {AGENDA} AND t.due_date < ?", today.isoformat(), today.isoformat()),
        "waiting": one("SELECT count(*) FROM tasks WHERE state = 'open' AND step = 'waiting'"),
        "someday": one(f"SELECT count(*) FROM tasks t WHERE {MAYBE}"),
        # The Projects tab's: the open projects lacking a next action (or waiting-for) or a desired outcome.
        "flagged": one(f"SELECT count(*) FROM ({PROJECT_SELECT}) WHERE warning IS NOT NULL"),
    }


def done_tasks(c, limit=100, project_id=None, ground=None, state="done", since=None, once=False):
    """Finished (or, with state="abandoned", abandoned) tasks, newest first; optionally only one project's,
    or only H0 (ground=1) / non-H0 (ground=0), or (`since`, a datetime) only those closed since; `once`: a repeat's
    latest only. Without a project, the steps a closed project took down with it are left out (Done lists the project)."""
    where, args = "t.state = ? AND t.completed_at >= ?", [state, stamp(since)]
    if project_id is None:
        where += f" AND NOT (coalesce(p.state IN {CLOSED_SQL}, 0) AND t.completed_at = p.completed_at)"
    else:
        where += " AND t.project_id = ?"
        args.append(project_id)
    if ground is not None:
        where += " AND t.ground = ?"
        args.append(ground)
    if once:
        return c.execute(f"""SELECT * FROM (SELECT {TASK_COLS}, {LATEST} {TASK_FROM} WHERE {where})
            WHERE nth = 1 ORDER BY completed_at DESC, id DESC LIMIT ?""", (*args, limit)).fetchall()
    return c.execute(f"{TASK_SELECT} WHERE {where} ORDER BY t.completed_at DESC, t.id DESC LIMIT ?",
                     (*args, limit)).fetchall()


# --- calendar --------------------------------------------------------------

def agenda(c, today):
    """Every open task due today or before, wherever it is (inbox, any step, any project), oldest due first."""
    return c.execute(f"""{TASK_SELECT} WHERE {AGENDA}
        ORDER BY t.due_date, t.created_at DESC, t.id DESC""", (today.isoformat(),)).fetchall()


def dated_tasks(c, start, end):
    return c.execute(f"""{TASK_SELECT} WHERE t.state = 'open' AND t.due_date BETWEEN ? AND ?
        ORDER BY t.due_date, t.created_at DESC, t.id DESC""", (start.isoformat(), end.isoformat())).fetchall()
