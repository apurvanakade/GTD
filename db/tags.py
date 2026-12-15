"""A task's tags: its contexts and its category."""
import re

from .schema import _top, atomic
from .sql import CATEGORY_JOIN, LABEL

# --- contexts --------------------------------------------------------------

CONTEXT_SELECT = """SELECT x.*, (SELECT count(*) FROM task_contexts tc JOIN tasks t ON t.id = tc.task_id
    WHERE tc.context_id = x.id AND t.state = 'open') AS open FROM contexts x"""


def contexts(c):
    """Every context in its dragged order, new ones on top, with `open`, its open tasks."""
    return c.execute(f"{CONTEXT_SELECT} ORDER BY x.position, x.id").fetchall()


def context_examples(c, most=8):
    """What each context is used for: {name: the labels of its latest `most` tasks, open or closed, newest first, a
    repeat's instances once}, for smart add to pick a new task's contexts by (gtd.smart_add.understand())."""
    rows = c.execute(f"""SELECT name, label FROM (
        SELECT x.name, {LABEL} AS label, row_number() OVER (PARTITION BY x.id ORDER BY max(t.id) DESC) AS n
        FROM contexts x JOIN task_contexts tc ON tc.context_id = x.id JOIN tasks t ON t.id = tc.task_id {CATEGORY_JOIN}
        GROUP BY x.id, label) WHERE n <= ? ORDER BY name, n""", (most,))
    examples = {}
    for name, label in rows:
        examples.setdefault(name, []).append(label)
    return examples


def _context_id(c, name):
    """A context by name, whatever the case; made, on top of the list, the first time it's used."""
    row = c.execute("SELECT id FROM contexts WHERE name = ?", (name,)).fetchone()
    if row:
        return row["id"]
    return c.execute("INSERT INTO contexts (name, position) VALUES (?, ?)",
                     (name, _top(c, "contexts", "1"))).lastrowid


@atomic
def set_task_contexts(c, id, names):
    """A task's contexts are now exactly these names."""
    c.execute("DELETE FROM task_contexts WHERE task_id = ?", (id,))
    c.executemany("INSERT OR IGNORE INTO task_contexts (task_id, context_id) VALUES (?, ?)",
                  [(id, _context_id(c, name)) for name in names])


def tasks_in_contexts(c, ids):
    """The ids of tasks in any of these contexts."""
    marks = ", ".join("?" * len(ids))
    return {r[0] for r in c.execute(f"SELECT task_id FROM task_contexts WHERE context_id IN ({marks})", list(ids))}


def context_counts(c, task_ids):
    """How many of these tasks each context has: {context id: count}, a context with none left out."""
    if not task_ids:
        return {}
    marks = ", ".join("?" * len(task_ids))
    return dict(c.execute(f"SELECT context_id, count(*) FROM task_contexts WHERE task_id IN ({marks}) GROUP BY context_id",
                          list(task_ids)).fetchall())


def get_context(c, id):
    return c.execute(f"{CONTEXT_SELECT} WHERE x.id = ?", (id,)).fetchone()


@atomic
def rename_context(c, id, name):
    """Rename a context, or, if another already has that name, merge it into that one. Returns the id it ends up as."""
    other = c.execute("SELECT id FROM contexts WHERE name = ? AND id != ?", (name, id)).fetchone()
    if not other:
        c.execute("UPDATE contexts SET name = ? WHERE id = ?", (name, id))
        return id
    c.execute("""INSERT OR IGNORE INTO task_contexts (task_id, context_id)
        SELECT task_id, ? FROM task_contexts WHERE context_id = ?""", (other["id"], id))
    delete_context(c, id)
    return other["id"]


@atomic
def delete_context(c, id):
    """The context goes; its tasks stay, without it."""
    c.execute("DELETE FROM contexts WHERE id = ?", (id,))


@atomic
def reorder_contexts(c, ids):
    c.executemany("UPDATE contexts SET position = ? WHERE id = ?", [(n, id) for n, id in enumerate(ids)])


# --- categories ------------------------------------------------------------

def category_name(raw):
    """A category as typed, tidied: spaces collapsed, a trailing colon dropped (it's shown with one), each word's first
    letter capitalized (the rest left as typed: "AMS 210", "iPad" → "IPad"). '' if blank."""
    name = re.sub(r"\s+", " ", raw or "").strip().rstrip(":").strip()
    return " ".join(w[:1].upper() + w[1:] for w in name.split(" ")) if name else ""


@atomic
def set_task_category(c, id, name):
    """A task's category is now this name (None or blank: none), in title case (category_name()). A name used before,
    whatever its case, keeps the spelling it's used with most, title-cased, and every task under it takes that
    spelling, so one category never splits in two (and one stored before title case heals once it's used)."""
    name = category_name(name)
    c.execute("DELETE FROM task_categories WHERE task_id = ?", (id,))
    if name:
        # Matched by Python's casefold(), not the column's NOCASE, which folds only ASCII ("école" vs "École").
        spellings = [r["name"] for r in c.execute("""SELECT name FROM task_categories GROUP BY name COLLATE BINARY
            ORDER BY count(*) DESC, max(task_id) DESC""") if r["name"].casefold() == name.casefold()]
        name = category_name(spellings[0]) if spellings else name
        c.executemany("UPDATE task_categories SET name = ? WHERE name = ? COLLATE BINARY",
                      [(name, s) for s in spellings])
        c.execute("INSERT INTO task_categories (task_id, name) VALUES (?, ?)", (id, name))


def categories(c):
    """Every category any task has had (done and abandoned ones too: they're lasting), most used first, then the
    latest used: what the category box offers."""
    return [r[0] for r in c.execute("""SELECT name FROM task_categories GROUP BY name
        ORDER BY count(*) DESC, max(task_id) DESC""")]
