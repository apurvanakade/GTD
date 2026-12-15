"""Finding things: search (every word, in titles and notes) and the search box's fuzzy suggestions."""
import fuzzy

from .sql import CATEGORY_JOIN, INBOX, LABEL, LATEST, REPEAT_KEY, STEP_ORDER, TASK_COLS, TASK_FROM, TASK_SELECT

SEARCH_LIMIT = 50  # per kind


def filing_examples(c, most=8):
    """What the person keeps where, for smart add to suggest a place by (gtd.smart_add.understand()): {place: the
    labels of its latest `most` open tasks, newest first, a repeat once}, a place being a project's id, "h0" (Next),
    "waiting" or "someday"; and "reference": the latest reference items' titles."""
    rows = c.execute(f"""SELECT place, label FROM (
        SELECT coalesce(t.project_id, t.step) AS place, {LABEL} AS label,
               row_number() OVER (PARTITION BY coalesce(t.project_id, t.step) ORDER BY max(t.id) DESC) AS n
        FROM tasks t {CATEGORY_JOIN} WHERE t.state = 'open' AND (t.project_id IS NOT NULL OR t.ground)
        GROUP BY place, label) WHERE n <= ? ORDER BY n""", (most,))
    examples = {}
    for place, label in rows:
        examples.setdefault("h0" if place == "next" else place, []).append(label)
    examples["reference"] = [r[0] for r in c.execute("SELECT title FROM reference ORDER BY id DESC LIMIT ?", (most,))]
    return examples


def _matching(q, cols):
    """WHERE clause and args: every word of q appears (case-insensitive) in one of cols."""
    words = q.split()
    if not words:
        return "0", []
    hay = " || ' ' || ".join(f"coalesce({col}, '')" for col in cols)
    like = lambda w: "%" + w.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    return " AND ".join(f"({hay}) LIKE ? ESCAPE '\\'" for _ in words), [like(w) for w in words]


def search(c, q):
    """Tasks (open, then the latest done), projects, horizons and reference whose text contains every word of q, at
    most SEARCH_LIMIT of each."""
    where, args = _matching(q, ["tk.name", "t.title", "t.notes"])
    tasks = c.execute(f"""{TASK_SELECT} WHERE t.state = 'open' AND {where} ORDER BY
        {INBOX} DESC, {STEP_ORDER},
        lower(label) LIMIT {SEARCH_LIMIT}""", args).fetchall()
    done = c.execute(f"""SELECT * FROM (SELECT {TASK_COLS}, {LATEST} {TASK_FROM} WHERE t.state != 'open' AND {where})
        WHERE nth = 1 ORDER BY completed_at DESC, id DESC LIMIT {SEARCH_LIMIT}""", args).fetchall()
    where, args = _matching(q, ["title", "notes"])
    projects = c.execute(f"""SELECT * FROM projects WHERE {where}
        ORDER BY state != 'open', lower(title) LIMIT {SEARCH_LIMIT}""", args).fetchall()
    horizons = c.execute(f"SELECT * FROM horizons WHERE {where} ORDER BY lower(title) LIMIT {SEARCH_LIMIT}", args).fetchall()
    references = c.execute(f"SELECT * FROM reference WHERE {where} ORDER BY lower(title) LIMIT {SEARCH_LIMIT}", args).fetchall()
    return {"tasks": tasks, "done": done, "projects": projects, "horizons": horizons, "references": references}


def suggest(c, q, limit=10):
    """The best fuzzy title matches among tasks (done ones too, a repeat's latest only), projects, horizons and
    reference. Titles containing every query word come first, so scattered-letter matches can't crowd them out;
    then open items before done ones."""
    cols = f"""t.id, {LABEL} AS title, tk.name AS category, t.state, t.step, t.ground, t.recur, t.project_id,
      t.completed_at, p.title AS project_title, ({INBOX}) AS inbox"""
    # Every open task; of the closed ones a repeat's latest only (LATEST, open and closed numbered apart). No notes:
    # only titles count.
    rows = [("task", r) for r in c.execute(f"""SELECT * FROM (SELECT {cols},
          row_number() OVER (PARTITION BY t.state = 'open', {REPEAT_KEY} ORDER BY t.completed_at DESC, t.id DESC) AS nth
        FROM tasks t LEFT JOIN projects p ON p.id = t.project_id {CATEGORY_JOIN})
        WHERE state = 'open' OR nth = 1 ORDER BY state != 'open', completed_at DESC, id DESC""")]
    rows += [("project", r) for r in c.execute("SELECT id, title, state FROM projects")]
    rows += [("horizon", r) for r in c.execute("SELECT id, title, level FROM horizons")]
    rows += [("reference", r) for r in c.execute("SELECT id, title FROM reference")]
    hits = [(fuzzy.score(q, r["title"]), kind, r) for kind, r in rows]
    hits = [h for h in hits if h[0] is not None]
    closed = lambda kind, r: kind in ("task", "project") and r["state"] != "open"
    hits.sort(key=lambda h: (not fuzzy.exact(q, h[2]["title"]), closed(h[1], h[2]), -h[0], h[2]["title"].lower()))
    return [(kind, r) for _, kind, r in hits[:limit]]
