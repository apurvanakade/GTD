"""Reference: information with no action attached, one flat list."""
import re

from .schema import _insert, _update, atomic

REFERENCE_FIELDS = {"title", "notes"}


def references(c):
    return c.execute("SELECT * FROM reference ORDER BY lower(title)").fetchall()


@atomic
def add_reference(c, title, **fields):
    return _insert(c, "reference", REFERENCE_FIELDS, {"title": title, **fields})


@atomic
def update_reference(c, id, **fields):
    _update(c, "reference", REFERENCE_FIELDS, id, fields)


def get_reference(c, id):
    return c.execute("SELECT * FROM reference WHERE id = ?", (id,)).fetchone()


CHECKLIST_LINE = re.compile(r"^\s*(?:[-*+]|\d+[.)]) \[[ xX]\](?: |$)", re.M)


def checklists(c):
    """Reference items holding a checklist (a `- [ ]` line), alphabetical: the weekly review's checklists step."""
    rows = c.execute("""SELECT * FROM reference WHERE notes LIKE '%[ ]%' OR notes LIKE '%[x]%'
        ORDER BY lower(title)""").fetchall()  # LIKE ignores case, so [X] too
    return [r for r in rows if CHECKLIST_LINE.search(r["notes"])]


@atomic
def delete_reference(c, id):
    c.execute("DELETE FROM reference WHERE id = ?", (id,))
