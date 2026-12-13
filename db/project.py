"""Projects: made, closed, revived, listed, ordered, and their steps."""
from .schema import _insert, _set_row, _text, _top, _update, atomic, stamp
from .sql import CLOSED, CLOSED_SQL, PROJECT_ORDER, PROJECT_SELECT, TASK_SELECT
from .timer import _stop_timer_on

PROJECT_FIELDS = {"title", "notes"}  # state changes via close_project/revive_project


def _open_top(c):
    """A position above every open project: where a new or reopened one goes."""
    return _top(c, "projects", "state = 'open'")


@atomic
def add_project(c, title, **fields):
    top = _open_top(c)  # a new project goes to the top
    id = _insert(c, "projects", PROJECT_FIELDS, {"title": title, **fields})
    c.execute("UPDATE projects SET position = ? WHERE id = ?", (top, id))
    return id


@atomic
def update_project(c, id, **fields):
    _update(c, "projects", PROJECT_FIELDS, id, fields)


def project_deletable(c, id):
    """Only an empty project (no tasks at all, done and abandoned ones included) can be deleted."""
    return not c.execute("SELECT 1 FROM tasks WHERE project_id = ?", (id,)).fetchone()


@atomic
def delete_project(c, id):
    if not project_deletable(c, id):
        return False
    c.execute("DELETE FROM projects WHERE id = ?", (id,))
    return True


@atomic
def close_project(c, id, state, steps=None, now=None):
    """Close a project, done or abandoned: it and its open steps (marked `steps`, else as the project) close together
    (one shared completed_at, to the millisecond so no step closed on its own matches, tells revive which steps it
    took down), its timer is stopped and its time kept, the steps' suggestions dropped. Directly, not through complete_task(): a repeat spawns no
    next one. It leaves every list and picker for Done."""
    p = get_project(c, id)
    if not p or p["state"] in CLOSED:
        return
    _stop_timer_on(c, "project_id", id, now)
    at = c.execute("SELECT strftime('%Y-%m-%d %H:%M:%f', 'now')").fetchone()[0]
    c.execute("""DELETE FROM task_suggestions
        WHERE task_id IN (SELECT id FROM tasks WHERE project_id = ? AND state = 'open')""", (id,))
    c.execute("UPDATE tasks SET state = ?, completed_at = ? WHERE project_id = ? AND state = 'open'",
              (steps or state, at, id))
    c.execute("UPDATE projects SET state = ?, completed_at = ?, position = NULL WHERE id = ?", (state, at, id))


@atomic
def revive_project(c, id):
    """A done or abandoned project comes back open, on top, with the steps closed along with it as later steps (so
    stalled, until a next action or waiting-for is picked)."""
    p = get_project(c, id)
    if not p or p["state"] not in CLOSED:
        return
    c.execute(f"""UPDATE tasks SET state = 'open', step = 'later', completed_at = NULL
        WHERE project_id = ? AND state IN {CLOSED_SQL} AND completed_at = ?""", (id, p["completed_at"]))
    c.execute("""UPDATE projects SET state = 'open', completed_at = NULL, position = ?
        WHERE id = ?""", (_open_top(c), id))


def closed_projects(c, state, limit=100, since=None):
    """Done (or abandoned) projects, newest first; with `since` (a datetime), only those closed since."""
    return c.execute("""SELECT * FROM projects WHERE state = ? AND completed_at >= ?
        ORDER BY completed_at DESC, id DESC LIMIT ?""", (state, stamp(since), limit)).fetchall()


def get_project(c, id):
    return c.execute(f"{PROJECT_SELECT} WHERE p.id = ?", (id,)).fetchone()


def projects(c):
    """The open projects (the Projects tab) in the order dragged, new ones on top."""
    return c.execute(f"{PROJECT_SELECT} WHERE p.state = 'open' ORDER BY p.position, p.id").fetchall()


def open_projects(c):
    """Every open project, for pickers (the task dropdown, the drop panel, File to), in the Projects tab's drag
    order. Done and abandoned ones are closed: revive one to file into it."""
    return c.execute("SELECT * FROM projects WHERE state = 'open' ORDER BY position, id").fetchall()


@atomic
def set_project_outcome(c, id, outcome):
    """A project's desired outcome; blank clears it."""
    _set_row(c, "project_outcomes", "project_id", id, "outcome", _text(outcome))


@atomic
def reorder_projects(c, ids):
    """Number the open projects in the given order; closed projects' ids are ignored."""
    c.executemany("UPDATE projects SET position = ? WHERE id = ? AND state = 'open'",
                  [(n, id) for n, id in enumerate(ids)])


def project_tasks(c, project_id):
    """Open steps: the next action first, then the order dragged on the project page, new steps on top."""
    return c.execute(f"""{TASK_SELECT} WHERE t.project_id = ? AND t.state = 'open'
        ORDER BY {PROJECT_ORDER}""", (project_id,)).fetchall()


def open_steps(c):
    """{project id: its open steps in project-page order}, for every open project."""
    steps = {}
    for t in c.execute(f"""{TASK_SELECT} WHERE p.state = 'open' AND t.state = 'open' ORDER BY {PROJECT_ORDER}"""):
        steps.setdefault(t["project_id"], []).append(t)
    return steps


@atomic
def reorder_project(c, project_id, ids):
    """Number the project's tasks in the given order; ids from other projects are ignored."""
    c.executemany("UPDATE tasks SET position = ? WHERE id = ? AND project_id = ?",
                  [(n, id, project_id) for n, id in enumerate(ids)])
