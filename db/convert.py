"""A record turned into another kind: a task into a reference item or a project, a reference item into a task."""
from .horizon import link_project
from .reference import add_reference, delete_reference, get_reference
from .schema import atomic
from .tasks import abandon_task, add_task, delete_task, get_task
from .timer import task_seconds


def _let_go(c, id, now):
    """A task turned into something else goes: deleted, or abandoned when it has time on it, so the time is kept."""
    if task_seconds(c, id, now):
        abandon_task(c, id, now)
    else:
        delete_task(c, id)


@atomic
def task_to_reference(c, ids, now):
    """Not actionable after all: each task becomes a reference item (title, notes) and goes (_let_go()). Returns the
    items' ids."""
    items = []
    for id in ids:
        t = get_task(c, id)
        items.append(add_reference(c, t["label"], notes=t["notes"]))
        _let_go(c, id, now)
    return items


@atomic
def task_to_project(c, id, pid, now):
    """More than one step after all: an open task's new project `pid` (made by the caller, titled with its label and
    with its notes) takes its Horizons link (goal or area), and the task goes (_let_go())."""
    if row := c.execute("SELECT area_id FROM task_areas WHERE task_id = ?", (id,)).fetchone():
        link_project(c, pid, row[0])
    _let_go(c, id, now)


@atomic
def reference_to_inbox(c, id, title, category=None):
    """↩: an item needing action after all becomes an inbox task (title, category, notes) and goes. The task's id."""
    tid = add_task(c, title, category=category, notes=get_reference(c, id)["notes"])
    delete_reference(c, id)
    return tid
