"""SQL fragments the queries share: a task's columns, the lists' conditions and orders, a project's warnings, a
repeat's instances."""

# Open tasks need a project unless deliberately marked H0 (ground level); the ones with neither are the inbox.
INBOX = "t.state = 'open' AND t.project_id IS NULL AND NOT t.ground"
# A task as every list shows it: its category, if any, before its title. `tk` is task_categories.
LABEL = "coalesce(tk.name || ': ', '') || t.title"
CATEGORY_JOIN = "LEFT JOIN task_categories tk ON tk.task_id = t.id"
# `contexts`: its context names, space-separated, in their dragged order; NULL with none. `category`: NULL with none;
# `label`: LABEL, what lists show (the task page edits title and category apart). `suggest_to`: where smart add suggests
# it goes (an open project's id, or a list), NULL with none.
TASK_COLS = f"""t.*, tk.name AS category, {LABEL} AS label, p.title AS project_title, p.state AS project_state, ({INBOX}) AS inbox,
  lp.position AS list_position, (SELECT group_concat(name, ' ') FROM (SELECT x.name FROM task_contexts tc
    JOIN contexts x ON x.id = tc.context_id WHERE tc.task_id = t.id ORDER BY x.position)) AS contexts,
  coalesce(CAST(sp.id AS TEXT), sg.list) AS suggest_to, sp.title AS suggest_project, sg.reason AS suggest_reason"""
TASK_FROM = f"""FROM tasks t LEFT JOIN projects p ON p.id = t.project_id LEFT JOIN list_positions lp ON lp.task_id = t.id
  {CATEGORY_JOIN} LEFT JOIN task_suggestions sg ON sg.task_id = t.id
  LEFT JOIN projects sp ON sp.id = sg.project_id AND sp.state = 'open'"""
TASK_SELECT = f"SELECT {TASK_COLS} {TASK_FROM}"
# The list an open task is in: inbox, next, waiting or someday (its step), or none (a later step, a closed task).
LIST = "CASE WHEN t.state != 'open' OR t.step = 'later' THEN NULL ELSE coalesce(t.step, 'inbox') END"
# Every task list's order: as dragged, new arrivals on top; tasks never placed (from before lists had an order) after
# those, in the list's old order.
LISTED = "lp.position IS NULL, lp.position"
# Next's order (and Horizons' ground card, dated ones too): as dragged; unplaced ones soonest due first, undated last.
NEXT_ORDER = f"{LISTED}, t.due_date IS NULL, t.due_date, t.created_at DESC, t.id DESC"
PLAIN_ORDER = f"{LISTED}, t.created_at DESC, t.id DESC"  # Inbox's and Someday's
WAITING_ORDER = f"{LISTED}, NOT t.ground, t.created_at DESC, t.id DESC"  # unplaced ones H0's first
LIST_ORDER = {"inbox": PLAIN_ORDER, "next": NEXT_ORDER, "waiting": WAITING_ORDER, "someday": PLAIN_ORDER}
# A project's open steps, on its page and folded out on Projects: the next actions first, then as dragged, new on top.
PROJECT_ORDER = "t.step = 'next' DESC, t.position, t.id DESC"

# An H0 someday task: a single someday / maybe item. Its due date is its tickler: out of sight until then.
MAYBE = "t.state = 'open' AND t.step = 'someday'"
# H0 someday tasks whose tickler date (?, today) has come: back in the Inbox until dealt with.
TICKLED = f"{MAYBE} AND t.due_date <= ?"
# Next actions: H0's and open projects'. Next lists only the undated ones, what can be done now; a dated one (every
# repeat) is a calendar item, on the Calendar on its day and in the Agenda from then on (Allen's hard landscape).
# NEXT, DUE and AGENDA need the task's project joined as `p`.
NEXT = "t.state = 'open' AND t.step = 'next' AND (t.ground OR p.state = 'open')"
NEXT_LIST = f"{NEXT} AND t.due_date IS NULL"
# A dated task that counts as due: open, wherever it is (inbox, any step, an open project), except a someday task, whose
# date is its tickler (TICKLED: back in the Inbox on the day, not due). The Agenda, the Calendar's nav dot, overdue()
# and the review's "ahead" all use it.
DUE = "t.state = 'open' AND t.due_date IS NOT NULL AND coalesce(t.step, '') != 'someday' AND (t.project_id IS NULL OR p.state = 'open')"
AGENDA = f"{DUE} AND t.due_date <= ?"  # the Agenda and the Calendar's nav dot: due today or overdue
STEP_ORDER = """CASE WHEN t.step = 'next' THEN 0 WHEN t.step = 'waiting' THEN 1 WHEN t.step = 'later' THEN 2
  WHEN t.step = 'someday' THEN 3 ELSE 4 END"""

CLOSED = ("done", "abandoned")  # the same but for the name: either closes a project with its open steps
CLOSED_SQL = f"({', '.join(repr(s) for s in CLOSED)})"  # for `state IN {CLOSED_SQL}`

REVIEWED = "(SELECT r.reviewed_at FROM project_reviews r WHERE r.project_id = p.id) AS reviewed_at"
# A project with its last review and desired outcome; `stalled` (open with neither a next action nor a waiting-for:
# nothing moves it); `vague` (open with no desired outcome); and `warning`, why it shows ⚠ (either or both), else NULL.
PROJECT_SELECT = f"""SELECT *, CASE WHEN stalled AND vague THEN 'No next action, no desired outcome'
    WHEN stalled THEN 'No next action' WHEN vague THEN 'No desired outcome' END AS warning
  FROM (SELECT p.*, {REVIEWED}, o.outcome,
    (p.state = 'open' AND NOT EXISTS (SELECT 1 FROM tasks n WHERE n.project_id = p.id AND n.state = 'open'
      AND n.step IN ('next', 'waiting'))) AS stalled,
    (p.state = 'open' AND o.outcome IS NULL) AS vague
  FROM projects p LEFT JOIN project_outcomes o ON o.project_id = p.id) p"""


def _same_repeat(t, alias="t"):
    """A repeat's instances: the repeating tasks with its title and category in its project (or H0, or the inbox),
    whatever their rule, so changing the rule keeps them one repeat; renaming it or changing its category starts a new
    one. (SQL, args) for `alias` (tasks) and its task_categories joined as `tk`; REPEAT_KEY groups rows the same way."""
    a = alias
    return (f"coalesce({a}.recur, '') != '' AND {a}.title = ? AND tk.name IS ? AND {a}.project_id IS ? AND {a}.ground = ?",
            (t["title"], t["category"], t["project_id"], t["ground"]))


# A repeat's instances share this PARTITION BY key (as _same_repeat() matches them; tk.name is NOCASE); any other task
# is its own. LATEST numbers each one's rows newest first: `nth = 1` keeps a repeat's latest closed instance only.
REPEAT_KEY = "CASE WHEN coalesce(t.recur, '') = '' THEN t.id END, t.title, tk.name, t.project_id, t.ground"
LATEST = f"row_number() OVER (PARTITION BY {REPEAT_KEY} ORDER BY t.completed_at DESC, t.id DESC) AS nth"
