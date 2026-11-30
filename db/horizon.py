"""The horizons (H5 purpose .. H2 areas: notes of their own, apart from projects) and their links."""
from .project import get_project
from .schema import _insert, _set_row, _text, _top, _update, atomic
from .sql import CATEGORY_JOIN, LABEL, PROJECT_SELECT
from .tasks import get_task

HORIZON_FIELDS = {"level", "title", "notes"}
SINGLE_HORIZONS = ("purpose", "vision")  # exactly one note each; can't be deleted


# A horizon with its balance, outcome, vision line (an area's) and area (a goal's), each None until set.
HORIZON_SELECT = """SELECT h.*, b.balance, o.outcome, v.vision, ga.area_id FROM horizons h
  LEFT JOIN area_balance b ON b.horizon_id = h.id LEFT JOIN horizon_outcomes o ON o.horizon_id = h.id
  LEFT JOIN area_visions v ON v.horizon_id = h.id LEFT JOIN goal_areas ga ON ga.goal_id = h.id
  LEFT JOIN horizon_positions hp ON hp.horizon_id = h.id"""


def horizons(c):
    """{level: rows}, each in its dragged order (new ones on top, never-placed ones last, alphabetical); an area's
    row has its balance (None until set)."""
    rows = c.execute(f"{HORIZON_SELECT} ORDER BY hp.position IS NULL, hp.position, lower(h.title)").fetchall()
    out = {level: [] for level in ("purpose", "vision", "goal", "area")}
    for h in rows:
        out[h["level"]].append(h)
    return out


@atomic
def add_horizon(c, level, title):
    id = _insert(c, "horizons", HORIZON_FIELDS, {"level": level, "title": title})
    top = _top(c, "horizons h JOIN horizon_positions hp ON hp.horizon_id = h.id", "h.level = ?", level, col="hp.position")
    c.execute("INSERT INTO horizon_positions (horizon_id, position) VALUES (?, ?)", (id, top))
    return id


@atomic
def reorder_horizons(c, level, ids):
    """Number the goals (or areas) in the given order; other levels' ids are ignored."""
    c.executemany("""INSERT OR REPLACE INTO horizon_positions (horizon_id, position)
                     SELECT id, ? FROM horizons WHERE id = ? AND level = ?""", [(n, id, level) for n, id in enumerate(ids)])


@atomic
def update_horizon(c, id, **fields):
    _update(c, "horizons", HORIZON_FIELDS - {"level"}, id, fields)


def get_horizon(c, id):
    return c.execute(f"{HORIZON_SELECT} WHERE h.id = ?", (id,)).fetchone()


@atomic
def set_horizon_outcome(c, id, outcome):
    """A goal's or area's outcome; blank clears it."""
    _set_row(c, "horizon_outcomes", "horizon_id", id, "outcome", _text(outcome))


@atomic
def set_area_balance(c, id, balance):
    """-3 (far too little) .. 3 (far too much); None clears it."""
    _set_row(c, "area_balance", "horizon_id", id, "balance", balance)


@atomic
def set_area_vision(c, id, vision):
    """An area's line in the vision (H4): what it looks like in 3–5 years; blank clears it."""
    _level(c, id, "area")
    _set_row(c, "area_visions", "horizon_id", id, "vision", _text(vision))


def _level(c, id, *levels):
    """Raise unless horizon id exists at one of these levels."""
    row = c.execute("SELECT level FROM horizons WHERE id = ?", (id,)).fetchone()
    if not row or row["level"] not in levels:
        raise ValueError(f"horizon {id} is not a {' or '.join(levels)}")


@atomic
def set_goal_area(c, goal_id, area_id):
    """The area a goal serves; None unlinks it."""
    _level(c, goal_id, "goal")
    if area_id is not None:
        _level(c, area_id, "area")
    _set_row(c, "goal_areas", "goal_id", goal_id, "area_id", area_id)


@atomic
def link_project(c, project_id, horizon_id):
    """Hang a project under a goal or an area (moving it from wherever it was); None unlinks it."""
    if not get_project(c, project_id):
        raise ValueError(f"no project {project_id}")
    if horizon_id is not None:
        _level(c, horizon_id, "goal", "area")
    _set_row(c, "project_horizons", "project_id", project_id, "horizon_id", horizon_id)


@atomic
def link_task(c, task_id, horizon_id):
    """Hang an H0 task under a goal or an area (moving it from wherever it was); None unlinks it. Its table keeps the
    old name, task_areas (no ALTER on the live DB): its area_id holds a goal's or an area's id."""
    t = get_task(c, task_id)
    if not t or not t["ground"]:
        raise ValueError(f"task {task_id} is not an H0 task")
    if horizon_id is not None:
        _level(c, horizon_id, "goal", "area")
    _set_row(c, "task_areas", "task_id", task_id, "area_id", horizon_id)


# The open projects and H0 tasks the horizons' links show: closed ones drop out (their links stay, for a revive).
LINKED_PROJECTS = f"""SELECT p.id, p.title, p.warning, p.outcome, ph.horizon_id, u.title AS under
  FROM ({PROJECT_SELECT}) p LEFT JOIN project_horizons ph ON ph.project_id = p.id
  LEFT JOIN horizons u ON u.id = ph.horizon_id
  WHERE p.state = 'open' ORDER BY p.position, p.id"""
LINKED_TASKS = f"""SELECT t.id, {LABEL} AS title, t.step, t.due_date, ta.area_id AS horizon_id, u.title AS under FROM tasks t
  LEFT JOIN task_areas ta ON ta.task_id = t.id LEFT JOIN horizons u ON u.id = ta.area_id
  LEFT JOIN list_positions lp ON lp.task_id = t.id {CATEGORY_JOIN}
  WHERE t.state = 'open' AND t.ground AND t.step IN ('next', 'waiting')
  ORDER BY t.step != 'next', lp.position IS NULL, lp.position, t.id"""


def horizon_links(c, h):
    """What a goal's or area's page links to: {goals (an area's), projects, tasks (H0 actions), and for each the ones
    not linked here, to add (more_goals, more_projects, more_tasks)}. Each project and task row says where it is (`under`)."""
    projects = c.execute(LINKED_PROJECTS).fetchall()
    tasks = c.execute(LINKED_TASKS).fetchall()
    goals = horizons(c)["goal"] if h["level"] == "area" else []
    return {"goals": [g for g in goals if g["area_id"] == h["id"]],
            "more_goals": [g for g in goals if g["area_id"] != h["id"]],
            "projects": [p for p in projects if p["horizon_id"] == h["id"]],
            "tasks": [t for t in tasks if t["horizon_id"] == h["id"]],
            "more_projects": [p for p in projects if p["horizon_id"] != h["id"]],
            "more_tasks": [t for t in tasks if t["horizon_id"] != h["id"]]}


def horizon_tree(c):
    """Everything the Horizons page shows: {purpose, vision (their rows), goals, areas, projects, tasks}.
    Each goal and area is a dict: its row (`h`), a goal's area's title (`area`), what hangs under it (`goals`, an area's; `projects` and `tasks`, open
    ones) and `warning`, why it's ⚠ ("" if not): a goal with nothing moving it (no open project or H0 next action),
    serving no area, or with no "Done when…"; an area with nothing under it, or no standard. `projects` and `tasks`
    are every open project and H0 next or waiting action, each with `horizon_id` (None: loose, serving nothing)."""
    hs = horizons(c)
    projects = c.execute(LINKED_PROJECTS).fetchall()
    tasks = c.execute(LINKED_TASKS).fetchall()
    under = lambda rows, id: [r for r in rows if r["horizon_id"] == id]
    warn = lambda *checks: ", ".join(text for bad, text in checks if bad)
    area_titles = {a["id"]: a["title"] for a in hs["area"]}
    goals = []
    for g in hs["goal"]:
        ps, ts = under(projects, g["id"]), under(tasks, g["id"])
        moving = bool(ps) or any(t["step"] == "next" for t in ts)
        goals.append({"h": g, "area": area_titles.get(g["area_id"]), "projects": ps, "tasks": ts, "warning": warn(
            (not moving, "Nothing moving it"), (not g["area_id"], "Serves no area"), (not g["outcome"], "No desired outcome"))})
    areas = []
    for a in hs["area"]:
        gs = [g for g in goals if g["h"]["area_id"] == a["id"]]
        ps, ts = under(projects, a["id"]), under(tasks, a["id"])
        areas.append({"h": a, "goals": gs, "projects": ps, "tasks": ts, "warning": warn(
            (not (gs or ps or ts), "Nothing under it"), (not a["outcome"], "No standard"))})
    return {"purpose": hs["purpose"][0], "vision": hs["vision"][0], "goals": goals, "areas": areas,
            "projects": projects, "tasks": tasks}


@atomic
def delete_horizon(c, id):
    """Purpose and vision can't be deleted."""
    c.execute("DELETE FROM horizons WHERE id = ? AND level NOT IN ('purpose', 'vision')", (id,))
