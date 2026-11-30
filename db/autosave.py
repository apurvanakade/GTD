"""A record page's autosave of its title and notes, with its conflict check."""
from .horizon import update_horizon
from .project import update_project
from .reference import update_reference
from .review import update_scratchpad
from .schema import atomic
from .tasks import update_task

TEXT_TABLES = {"tasks": update_task, "projects": update_project, "horizons": update_horizon, "reference": update_reference,
               "scratchpad": update_scratchpad}
TEXT_FIELDS = {"scratchpad": ("notes",)}  # the fields autosave keeps, by table; ("title", "notes") when not listed


def text_fields(table):
    return TEXT_FIELDS.get(table, ("title", "notes"))


@atomic
def save_text(c, table, id, fields, base):
    """A record page's autosave of its title and notes. A field changed elsewhere since the page last saw it
    (now neither `base` nor the new text) is a conflict: nothing is written and the current text is returned
    for the page to ask about. Otherwise writes and returns None."""
    norm = lambda s: (s or "").replace("\r\n", "\n").strip()
    row = c.execute(f"SELECT {', '.join(text_fields(table))} FROM {table} WHERE id = ?", (id,)).fetchone()
    if any(norm(row[k]) not in (norm(base.get(k)), norm(v)) for k, v in fields.items()):
        return dict(row)  # nothing written; the outermost transaction ends it
    TEXT_TABLES[table](c, id, **fields)
    return None
