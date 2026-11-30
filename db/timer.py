"""Time tracking: the timer, time entries and their totals, and a repeat's history."""
from datetime import datetime, timezone

from .schema import _insert, _update, atomic, iso
from .sql import CATEGORY_JOIN, INBOX, LABEL, STEP_ORDER, TASK_SELECT, _same_repeat

ENTRY_FIELDS = {"task_id", "start_time", "end_time"}
# `title`: the task's label (LABEL), as lists show it.
ENTRY_SELECT = f"""SELECT e.*, {LABEL} AS title, t.state AS task_state, t.ground, t.project_id, p.title AS project_title,
  ({INBOX}) AS inbox FROM time_entries e JOIN tasks t ON t.id = e.task_id LEFT JOIN projects p ON p.id = t.project_id
  {CATEGORY_JOIN}"""
SECONDS = "(julianday(coalesce(e.end_time, ?)) - julianday(e.start_time)) * 86400"


def timer_running(c):
    return c.execute(f"{ENTRY_SELECT} WHERE e.end_time IS NULL").fetchone()


def _stop_timer_on(c, key, id, now=None):
    """Stop the timer if it's running on this task (`key` "task_id") or on a step of this project ("project_id")."""
    running = timer_running(c)
    if running and running[key] == id:
        timer_stop(c, now or datetime.now(timezone.utc))


def timer_last(c):
    """The entry stopped last."""
    return c.execute(f"{ENTRY_SELECT} WHERE e.end_time IS NOT NULL ORDER BY e.end_time DESC, e.id DESC LIMIT 1").fetchone()


def time_entries(c, limit=200, task_ids=None):
    """The running entry first, then the rest, newest first; every task's, or only these tasks'. limit=None: all."""
    ids = sorted(set(task_ids or ()))
    where, args = (f"WHERE e.task_id IN ({','.join('?' * len(ids))})", ids) if task_ids is not None else ("", ())
    return c.execute(f"{ENTRY_SELECT} {where} ORDER BY e.end_time IS NOT NULL, e.start_time DESC LIMIT ?",
                     (*args, -1 if limit is None else limit)).fetchall()


def get_entry(c, id):
    return c.execute("SELECT * FROM time_entries WHERE id = ?", (id,)).fetchone()


@atomic
def timer_start(c, task_id, now):
    """Start timing a task, stopping whatever was running. Returns the new entry's id."""
    timer_stop(c, now)
    return _insert(c, "time_entries", ENTRY_FIELDS, {"task_id": task_id, "start_time": iso(now)})


@atomic
def timer_stop(c, now):
    c.execute("UPDATE time_entries SET end_time = ? WHERE end_time IS NULL", (iso(now),))


@atomic
def update_entry(c, id, **fields):
    _update(c, "time_entries", ENTRY_FIELDS, id, fields)


@atomic
def delete_entry(c, id):
    c.execute("DELETE FROM time_entries WHERE id = ?", (id,))


def task_seconds(c, task_id, now):
    return c.execute(f"SELECT coalesce(sum({SECONDS}), 0) FROM time_entries e WHERE e.task_id = ?",
                     (iso(now), task_id)).fetchone()[0]


def repeat_history(c, t, now):
    """A repeating task's past completions, newest first: [(completed_at, seconds tracked, task id)]. Its instances
    are the done repeats with its title and category in its project (or H0, or the inbox), whatever their rule, so
    changing the rule keeps the history; renaming it or changing its category starts a new one. Empty for a task that
    doesn't repeat."""
    if not t["recur"]:
        return []
    same, args = _same_repeat(t)
    rows = c.execute(f"""SELECT t.id, t.completed_at,
          coalesce((SELECT sum({SECONDS}) FROM time_entries e WHERE e.task_id = t.id), 0) AS secs
        FROM tasks t {CATEGORY_JOIN} WHERE t.state = 'done' AND {same} ORDER BY t.completed_at DESC, t.id DESC""",
                     (iso(now), *args)).fetchall()
    return [(r["completed_at"], round(r["secs"]), r["id"]) for r in rows]


def repeat_instances(c, t):
    """The ids of a repeating task's other instances, open and done, matched as repeat_history() matches them; empty
    for a task that doesn't repeat."""
    if not t["recur"]:
        return []
    same, args = _same_repeat(t)
    rows = c.execute(f"""SELECT t.id FROM tasks t {CATEGORY_JOIN} WHERE t.state IN ('open', 'done') AND {same}
          AND t.id != ?""", (*args, t["id"])).fetchall()
    return [r["id"] for r in rows]


def step_totals(c, project_id, now):
    """[(task label, seconds, task id)] for a project's timed tasks, done ones included, most time first."""
    rows = c.execute(f"""SELECT t.id, {LABEL} AS title, sum({SECONDS}) AS secs FROM time_entries e
        JOIN tasks t ON t.id = e.task_id {CATEGORY_JOIN} WHERE t.project_id = ? GROUP BY t.id ORDER BY secs DESC, t.id""", (iso(now), project_id)).fetchall()
    return [(r["title"], round(r["secs"]), r["id"]) for r in rows]


def week_totals(c, since, now):
    """[(project title, or H0 / inbox, seconds)] for entries started since `since`, most time first."""
    rows = c.execute(f"""SELECT CASE WHEN p.id IS NOT NULL THEN p.title
          WHEN t.ground THEN 'H0 · ground level' WHEN t.state = 'open' THEN 'Inbox (unprocessed)' ELSE '(no project)' END
          AS label, sum({SECONDS}) AS secs
        FROM time_entries e JOIN tasks t ON t.id = e.task_id LEFT JOIN projects p ON p.id = t.project_id
        WHERE e.start_time >= ? GROUP BY label ORDER BY secs DESC""", (iso(now), iso(since))).fetchall()
    return [(r["label"], round(r["secs"])) for r in rows]


def open_tasks(c):
    """Every open task, for the timer's picker: next actions first."""
    return c.execute(f"""{TASK_SELECT} WHERE t.state = 'open' ORDER BY {STEP_ORDER}, lower(label)""").fetchall()
