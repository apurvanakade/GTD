"""The schema, connections and transactions, and the low-level write helpers every other part uses."""
import functools
import os
import sqlite3
import zlib
from contextlib import contextmanager
from datetime import timezone

# On the server GTD_DB points to /var/lib/apps/gtd/gtd.db; locally `GTD dev` points it to dev.db. The default sits next
# to the code (the folder holding this package).
DB_PATH = os.environ.get("GTD_DB") or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "gtd.db")

# A project, like a task, has a state: open, done, or abandoned (given up; on Done, revivable). It has no status: what
# it waits on is a waiting step. A task has a state and, inside a project or H0, a step: a project's are "next",
# "waiting" or "later" (an open project needs a next or waiting one, each chosen); an H0 task (ground level) is "next", "waiting" or
# "someday" (a single someday / maybe item). Inbox items (neither a project nor H0) have no step.
SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
  id INTEGER PRIMARY KEY,
  title TEXT NOT NULL,
  notes TEXT NOT NULL DEFAULT '',
  state TEXT NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'done', 'abandoned')),
  position INTEGER,
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  completed_at TEXT
);
CREATE TABLE IF NOT EXISTS tasks (
  id INTEGER PRIMARY KEY,
  title TEXT NOT NULL,
  notes TEXT NOT NULL DEFAULT '',
  state TEXT NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'done', 'abandoned')),
  step TEXT CHECK (step IN ('next', 'waiting', 'later', 'someday')),
  project_id INTEGER REFERENCES projects(id) ON DELETE SET NULL,
  due_date TEXT,
  recur TEXT,
  ground INTEGER NOT NULL DEFAULT 0,
  position INTEGER,
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  completed_at TEXT,
  remind_at TEXT,
  reminded_at TEXT,
  CHECK ((step IS NULL) = (project_id IS NULL AND NOT ground)),
  CHECK (NOT (ground AND project_id IS NOT NULL)),
  CHECK (NOT (ground AND step = 'later')),
  CHECK (ground OR step != 'someday')
);
CREATE INDEX IF NOT EXISTS tasks_state ON tasks(state);
CREATE INDEX IF NOT EXISTS tasks_project ON tasks(project_id);
CREATE INDEX IF NOT EXISTS tasks_open ON tasks(project_id) WHERE state = 'open';
CREATE INDEX IF NOT EXISTS tasks_due ON tasks(due_date);
CREATE INDEX IF NOT EXISTS tasks_open_due ON tasks(due_date) WHERE state = 'open';
CREATE INDEX IF NOT EXISTS tasks_title ON tasks(title);
CREATE TABLE IF NOT EXISTS horizons (
  id INTEGER PRIMARY KEY,
  level TEXT NOT NULL CHECK (level IN ('purpose', 'vision', 'goal', 'area')),
  title TEXT NOT NULL,
  notes TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
INSERT INTO horizons (level, title) SELECT 'purpose', 'Purpose & principles'
  WHERE NOT EXISTS (SELECT 1 FROM horizons WHERE level = 'purpose');
INSERT INTO horizons (level, title) SELECT 'vision', 'Vision'
  WHERE NOT EXISTS (SELECT 1 FROM horizons WHERE level = 'vision');
-- Reference: information with no action attached, one flat list.
CREATE TABLE IF NOT EXISTS reference (
  id INTEGER PRIMARY KEY,
  title TEXT NOT NULL,
  notes TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
-- Time tracking: every entry belongs to a task. Times are UTC ISO-8601; no end_time means running.
CREATE TABLE IF NOT EXISTS time_entries (
  id INTEGER PRIMARY KEY,
  task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
  start_time TEXT NOT NULL,
  end_time TEXT
);
CREATE INDEX IF NOT EXISTS time_entries_task ON time_entries(task_id);
CREATE INDEX IF NOT EXISTS time_entries_end ON time_entries(end_time);
CREATE INDEX IF NOT EXISTS time_entries_start ON time_entries(start_time);
-- Weekly review: the steps ticked so far, and the date of each finished review.
CREATE TABLE IF NOT EXISTS review_checks (step TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS reviews (id INTEGER PRIMARY KEY, completed_on TEXT NOT NULL);
-- The review's scratchpad (Collect loose ends, Mind sweep): one row. `cleared` is the text its last Clear removed,
-- kept for Undo until the next Clear, an Undo, or the review's end.
CREATE TABLE IF NOT EXISTS scratchpad (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  notes TEXT NOT NULL DEFAULT '',
  cleared TEXT NOT NULL DEFAULT ''
);
INSERT INTO scratchpad (id) SELECT 1 WHERE NOT EXISTS (SELECT 1 FROM scratchpad);
-- When each project, and each H0 someday task, was last looked at in a weekly review (UTC, iso()). Tables of their
-- own, not columns, so the live DB needs no ALTER.
CREATE TABLE IF NOT EXISTS project_reviews (
  project_id INTEGER PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
  reviewed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS task_reviews (
  task_id INTEGER PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,
  reviewed_at TEXT NOT NULL
);
-- The reviews before each one's last, so the review's ✓ can be undone (unmark_reviewed()) back to the one before.
CREATE TABLE IF NOT EXISTS project_review_history (
  project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  reviewed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS task_review_history (
  task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
  reviewed_at TEXT NOT NULL
);
-- A project's desired outcome: what done looks like. A table of its own, like project_reviews.
CREATE TABLE IF NOT EXISTS project_outcomes (
  project_id INTEGER PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
  outcome TEXT NOT NULL
);
-- A goal's or area's outcome: what done (goal) or kept up (area) looks like. A table of its own, like project_outcomes.
CREATE TABLE IF NOT EXISTS horizon_outcomes (
  horizon_id INTEGER PRIMARY KEY REFERENCES horizons(id) ON DELETE CASCADE,
  outcome TEXT NOT NULL
);
-- An area of focus's balance, set on its page: -3 far too little attention, 0 balanced, 3 far too much. A table of its
-- own, like project_outcomes; no row means not set.
CREATE TABLE IF NOT EXISTS area_balance (
  horizon_id INTEGER PRIMARY KEY REFERENCES horizons(id) ON DELETE CASCADE,
  balance INTEGER NOT NULL CHECK (balance BETWEEN -3 AND 3)
);
-- A task's place in the list it's in (Inbox, Next, Waiting, Someday: list_of()), dragged on that page. A table of its
-- own, not tasks.position, which is a step's place in its project: a waiting step is in both, in different orders.
CREATE TABLE IF NOT EXISTS list_positions (
  task_id INTEGER PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,
  position INTEGER NOT NULL
);
-- A goal's or area's place in its list on Horizons, dragged there. A table of its own (no ALTER on the live DB); no
-- row sorts last, alphabetically.
CREATE TABLE IF NOT EXISTS horizon_positions (
  horizon_id INTEGER PRIMARY KEY REFERENCES horizons(id) ON DELETE CASCADE,
  position INTEGER NOT NULL
);
-- The horizons' links, set only on Horizons, each child under one parent at most: an area's vision line (H4 is built
-- from them), a goal's area, a project's goal or area, an H0 task's goal or area. Tables of their own (no ALTER).
CREATE TABLE IF NOT EXISTS area_visions (
  horizon_id INTEGER PRIMARY KEY REFERENCES horizons(id) ON DELETE CASCADE,
  vision TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS goal_areas (
  goal_id INTEGER PRIMARY KEY REFERENCES horizons(id) ON DELETE CASCADE,
  area_id INTEGER NOT NULL REFERENCES horizons(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS project_horizons (
  project_id INTEGER PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
  horizon_id INTEGER NOT NULL REFERENCES horizons(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS task_areas (
  task_id INTEGER PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,
  area_id INTEGER NOT NULL REFERENCES horizons(id) ON DELETE CASCADE
);
-- Contexts: a task's tags, made by first use, kept in the order dragged on Site info. Tasks only. One word each
-- (the title mark @name ends at a space), one spelling whatever the case.
CREATE TABLE IF NOT EXISTS contexts (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL UNIQUE COLLATE NOCASE,
  position INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS task_contexts (
  task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
  context_id INTEGER NOT NULL REFERENCES contexts(id) ON DELETE CASCADE,
  PRIMARY KEY (task_id, context_id)
);
CREATE INDEX IF NOT EXISTS task_contexts_context ON task_contexts(context_id);
-- A task's category: a word or two its title is filed under ("Discrete Math"), shown before it as "Discrete Math: …".
-- Any task, one at most; not a project. A table of its own (no ALTER). One spelling whatever the case (set_task_category()).
CREATE TABLE IF NOT EXISTS task_categories (
  task_id INTEGER PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,
  name TEXT NOT NULL COLLATE NOCASE
);
-- A repeat's completion and the next instance it made, so revive_task() takes back exactly that one. Completions from
-- before this table have no row (revive_task() guesses them). A deleted next instance sets next_id NULL, keeping the
-- row: revive_task() then takes back nothing (task ids are reused, so a bare id could name an unrelated new task).
CREATE TABLE IF NOT EXISTS repeat_spawns (
  done_id INTEGER PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,
  next_id INTEGER REFERENCES tasks(id) ON DELETE SET NULL
);
-- Where smart add thinks a task might go, offered on its row until answered: a project, or a list (gtd/forms.py's
-- TARGETS). Gone once dismissed, or the task is moved or closed (db.tasks).
CREATE TABLE IF NOT EXISTS task_suggestions (
  task_id INTEGER PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,
  project_id INTEGER REFERENCES projects(id) ON DELETE CASCADE,
  list TEXT CHECK (list IN ('h0', 'waiting', 'someday', 'reference')),
  reason TEXT NOT NULL DEFAULT '',
  CHECK ((project_id IS NULL) != (list IS NULL))
);
CREATE UNIQUE INDEX IF NOT EXISTS time_entries_one_running ON time_entries((end_time IS NULL)) WHERE end_time IS NULL;
"""
# Stored in the file's user_version once SCHEMA has run on it, so a connection skips it until SCHEMA changes.
SCHEMA_VERSION = zlib.crc32(SCHEMA.encode()) & 0x7FFFFFFF


class Connection(sqlite3.Connection):
    depth = 0  # how many atomic() calls are under way; the outermost one commits


def connect(path=None):
    c = sqlite3.connect(path or DB_PATH, factory=Connection)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys = ON")
    c.execute("PRAGMA busy_timeout = 5000")  # gunicorn threads share the file; wait for a lock instead of failing
    c.execute("PRAGMA journal_mode = WAL")
    if c.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
        _check_columns(c)
        c.executescript(SCHEMA)
        c.execute("ANALYZE")  # without statistics SQLite picks tasks_state over the narrower indexes
        c.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    return c


def _check_columns(c):
    """SCHEMA only creates missing tables: an existing table missing a column it now has would fail in SCHEMA's
    indexes or later, on some query. Fail first instead, naming the columns (a schema change SCHEMA can't make is run
    by hand)."""
    want = sqlite3.connect(":memory:")
    want.executescript(SCHEMA)
    missing = []
    for (table,) in want.execute("SELECT name FROM sqlite_master WHERE type = 'table'"):
        have = {r[1] for r in c.execute(f"PRAGMA table_info({table})")}
        if have:  # an existing table; SCHEMA makes a missing one
            missing += [f"{table}.{r[1]}" for r in want.execute(f"PRAGMA table_info({table})") if r[1] not in have]
    want.close()
    if missing:
        c.close()
        raise RuntimeError(f"the database lacks columns the code needs: {', '.join(missing)}")


@contextmanager
def transaction(c):
    """Everything inside commits together or not at all. Nests: only the outermost one commits. The outermost one
    takes the write lock at once (BEGIN IMMEDIATE), so what it reads before its first write can't change under it
    (sqlite3 would begin only at the first write)."""
    if not c.depth and not c.in_transaction:
        c.execute("BEGIN IMMEDIATE")
    c.depth += 1
    try:
        yield
    except BaseException:
        c.depth -= 1
        if not c.depth:
            c.rollback()
        raise
    c.depth -= 1
    if not c.depth:
        c.commit()


def atomic(fn):
    """A db function whose writes all land, or none do."""
    @functools.wraps(fn)
    def run(c, *args, **kwargs):
        with transaction(c):
            return fn(c, *args, **kwargs)
    return run


def _insert(c, table, allowed, fields):
    unknown = set(fields) - allowed
    if unknown:
        raise ValueError(f"unknown fields: {unknown}")
    cols = ", ".join(fields)
    marks = ", ".join("?" * len(fields))
    cur = c.execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", list(fields.values()))
    return cur.lastrowid


def _update(c, table, allowed, id, fields):
    unknown = set(fields) - allowed
    if unknown:
        raise ValueError(f"unknown fields: {unknown}")
    if fields:
        sets = ", ".join(f"{k} = ?" for k in fields)
        c.execute(f"UPDATE {table} SET {sets} WHERE id = ?", [*fields.values(), id])


def _top(c, table, where, *args, col="position"):
    """A position above every row of a list (`col` over `table` WHERE `where`), so what arrives in it shows first."""
    return c.execute(f"SELECT coalesce(min({col}), 0) - 1 FROM {table} WHERE {where}", args).fetchone()[0]


def _set_row(c, table, key, id, col, value):
    """A one-row-per-record side table (project_outcomes, area_balance, goal_areas, …): record `id`'s `col` is now
    `value`, or its row goes when `value` is None."""
    if value is None:
        c.execute(f"DELETE FROM {table} WHERE {key} = ?", (id,))
    else:
        c.execute(f"INSERT OR REPLACE INTO {table} ({key}, {col}) VALUES (?, ?)", (id, value))


def _text(value):
    """A typed text as stored: stripped, None if blank (so _set_row() clears it)."""
    return (value or "").strip() or None


def iso(dt):
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def stamp(dt):
    """A datetime as SQLite's datetime('now') writes it (UTC, a space before the time), to compare with
    completed_at; None is before every stamp."""
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S") if dt else ""
