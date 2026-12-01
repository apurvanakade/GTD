"""The weekly review: its ticks, scratchpad and dates, what each project and someday task was last reviewed, and the
week's digest for its summary."""
from datetime import timedelta

from .project import closed_projects, projects
from .schema import atomic, iso
from .sql import DUE, MAYBE, PLAIN_ORDER, TASK_COLS, TASK_FROM, TASK_SELECT
from .tasks import counts, done_tasks, overdue, tasks_with_step


def review_checked(c):
    return {r[0] for r in c.execute("SELECT step FROM review_checks")}


@atomic
def toggle_review_step(c, step):
    if not c.execute("DELETE FROM review_checks WHERE step = ?", (step,)).rowcount:
        c.execute("INSERT INTO review_checks (step) VALUES (?)", (step,))


@atomic
def reset_review(c):
    c.execute("DELETE FROM review_checks")


@atomic
def complete_review(c, today):
    """Record a finished review and clear the ticks for next week."""
    c.execute("INSERT INTO reviews (completed_on) VALUES (?)", (today.isoformat(),))
    c.execute("DELETE FROM review_checks")
    c.execute("UPDATE scratchpad SET cleared = ''")  # Undo is for a slip during the review; the pad's text stays


def scratchpad(c):
    return c.execute("SELECT notes, cleared FROM scratchpad").fetchone()


@atomic
def update_scratchpad(c, id, notes):
    c.execute("UPDATE scratchpad SET notes = ? WHERE id = ?", (notes, id))


@atomic
def clear_scratchpad(c):
    """Empty the pad, keeping its text for Undo (an empty pad keeps what an earlier Clear kept)."""
    c.execute("UPDATE scratchpad SET cleared = notes, notes = '' WHERE notes != ''")


@atomic
def undo_clear_scratchpad(c):
    """Put the cleared text back, above anything typed since."""
    c.execute("UPDATE scratchpad SET notes = cleared || CASE WHEN notes = '' THEN '' ELSE char(10) || notes END,"
              " cleared = '' WHERE cleared != ''")


def reviews(c):
    return [r[0] for r in c.execute("SELECT completed_on FROM reviews ORDER BY completed_on DESC, id DESC")]


def someday_tasks(c):
    """H0's someday tasks, in their list's order, each with `reviewed_at` and its due date as `tickle_on`."""
    return c.execute(f"""SELECT {TASK_COLS}, t.due_date AS tickle_on,
          (SELECT r.reviewed_at FROM task_reviews r WHERE r.task_id = t.id) AS reviewed_at
        {TASK_FROM} WHERE {MAYBE} ORDER BY {PLAIN_ORDER}""").fetchall()


def someday_to_review(c, today):
    """Someday / maybe for the weekly review: H0 someday tasks in Someday's order (a ✓ moves none); one tickled to a
    later date is out of sight until then."""
    return [t for t in someday_tasks(c) if not (t["tickle_on"] and t["tickle_on"] > today.isoformat())]


def projects_to_review(c):
    """The weekly review's project step: the open projects, flagged ones (⚠) first, then in Projects' order (a ✓
    moves none)."""
    return sorted(projects(c), key=lambda p: not p["warning"])


def review_digest(c, today, since, days=14):
    """The week's facts, for the weekly review's summary (gtd/review.py): tasks `done` since `since` (a repeat's latest
    only) and `done_projects`, what is `overdue`, the `flagged` (⚠) projects, the `waiting` tasks, the `someday`
    ideas up for review, the open dated tasks `ahead` (today to `days` on; not a someday's tickler) and how many
    items the `inbox` holds. Rows, as the review's own steps list them."""
    return {"done": done_tasks(c, since=since, once=True), "done_projects": closed_projects(c, "done", since=since),
            "overdue": overdue(c, today), "flagged": [p for p in projects(c) if p["warning"]],
            "waiting": tasks_with_step(c, "waiting"), "someday": someday_to_review(c, today),
            "ahead": dated_ahead(c, today, days), "inbox": counts(c, today)["inbox"]}


def dated_ahead(c, today, days=14, repeats=True):
    """The open dated tasks from today to `days` on, by date (not a someday's tickler); without the repeating ones
    (the routine) with repeats=False."""
    routine = "" if repeats else " AND coalesce(t.recur, '') = ''"
    return c.execute(f"""{TASK_SELECT} WHERE {DUE} AND t.due_date BETWEEN ? AND ?{routine} ORDER BY t.due_date, t.id""",
                     (today.isoformat(), (today + timedelta(days=days)).isoformat())).fetchall()


def reviewed_at(c, id, table="project"):
    """When a project (or with table="task", a task) was last looked at in a weekly review; None if never."""
    r = c.execute(f"SELECT reviewed_at FROM {table}_reviews WHERE {table}_id = ?", (id,)).fetchone()
    return r and r[0]


@atomic
def mark_reviewed(c, id, now, table="project"):
    """A project (or with table="task", an H0 someday task) looked at in a weekly review, at `now`; the review
    before goes to its history, for unmark_reviewed()."""
    c.execute(f"INSERT INTO {table}_review_history ({table}_id, reviewed_at) SELECT {table}_id, reviewed_at"
              f" FROM {table}_reviews WHERE {table}_id = ?", (id,))
    c.execute(f"INSERT OR REPLACE INTO {table}_reviews ({table}_id, reviewed_at) VALUES (?, ?)", (id, iso(now)))


@atomic
def unmark_reviewed(c, id, table="project"):
    """Undo the last review of a project (or task): the one before it, from its history, is its last again, or none.
    Returns that one's time, or None."""
    c.execute(f"DELETE FROM {table}_reviews WHERE {table}_id = ?", (id,))
    before = c.execute(f"SELECT rowid, reviewed_at FROM {table}_review_history WHERE {table}_id = ?"
                       " ORDER BY reviewed_at DESC, rowid DESC LIMIT 1", (id,)).fetchone()
    if before is None:
        return None
    c.execute(f"DELETE FROM {table}_review_history WHERE rowid = ?", (before[0],))
    c.execute(f"INSERT INTO {table}_reviews ({table}_id, reviewed_at) VALUES (?, ?)", (id, before[1]))
    return before[1]
