import copy
import json
import re
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import jinja2
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import ai  # noqa: E402
import db  # noqa: E402
from app import app  # noqa: E402
import gtd.review  # noqa: E402

TODAY = date(2026, 10, 22)
NOW = datetime(2026, 10, 22, 16, 0, tzinfo=timezone.utc)


@pytest.fixture
def client(tmp_path):
    config, undefined = dict(app.config), app.jinja_env.undefined
    app.config.update(TESTING=True, DB_PATH=str(tmp_path / "t.db"), TODAY=TODAY, NOW=NOW)
    app.jinja_env.undefined = jinja2.StrictUndefined  # a typo in a template fails instead of rendering blank
    with app.test_client() as c:
        yield c
    db_path = app.config["DB_PATH"]
    app.config.clear()
    app.config.update(config, DB_PATH=db_path)  # a late request (live server, background thread) still lands in a throwaway DB
    app.jinja_env.undefined = undefined


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    """No test calls the real API, whatever the shell's environment holds, and each starts with no failed call
    remembered."""
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(gtd.review, "_summary_failed", None)  # a test's failed summary doesn't hold up the next


class FakeAI:
    """Stands in for anthropic.Anthropic: `messages.create()` records its arguments in `calls` and answers with
    `answer` as the JSON text of a response (after a thinking block, as the real one's), raises `error` if set, or
    stops with `stop_reason`; `options` holds a call's own settings (with_options()). For the chat, reply() queues
    responses, each answered once in turn before `answer` (a copy of each call's arguments is recorded, since the chat
    goes on growing its messages)."""

    def __init__(self):
        self.answer, self.calls, self.error, self.stop_reason, self.options = {}, [], None, "end_turn", {}
        self.replies = []
        self.messages = self

    def with_options(self, **options):
        self.options = options
        return self

    def reply(self, *blocks):
        """Queue a response made of these blocks (said(), use()): it asks for tools if one of them is a tool use."""
        uses = any(b.type == "tool_use" for b in blocks)
        self.replies.append(SimpleNamespace(stop_reason="tool_use" if uses else "end_turn",
                                            content=[SimpleNamespace(type="thinking", thinking=""), *blocks]))

    def create(self, **kwargs):
        self.calls.append(copy.deepcopy(kwargs))
        if self.error:
            raise self.error
        if self.replies:
            return self.replies.pop(0)
        return SimpleNamespace(stop_reason=self.stop_reason, content=[
            SimpleNamespace(type="thinking", thinking=""), SimpleNamespace(type="text", text=json.dumps(self.answer))])


def said(text):
    """A text block of a chat response (FakeAI.reply())."""
    return SimpleNamespace(type="text", text=text)


def use(tool, ref="t1", /, **input):
    """A tool use block of a chat response (FakeAI.reply()), `ref` its id."""
    return SimpleNamespace(type="tool_use", id=ref, name=tool, input=input)


@pytest.fixture
def fake_ai(monkeypatch):
    """The app with an API key, its client a FakeAI (ai.client is the seam)."""
    fake = FakeAI()
    monkeypatch.setattr(ai, "client", lambda: fake)
    return fake


@pytest.fixture
def db_conn(tmp_path):
    """A connection to a fresh DB, for tests of `db` alone: the same file `client` serves."""
    c = db.connect(str(tmp_path / "t.db"))
    yield c
    c.close()


@pytest.fixture
def conn(client, db_conn):
    """A second connection to the client's DB, for asserting through `db.*`."""
    return db_conn


def someday(c, title, due_date=None, **fields):
    """An H0 someday task with `due_date` as its tickler, past or not: add_task() drops a past one (a new someday task
    would be back in the Inbox at once), so a tickled one is made first, then dated."""
    id = db.add_task(c, title, ground=1, step="someday", today=TODAY, **fields)
    if due_date:
        db.update_task(c, id, due_date=due_date)
    return id


def h0_next(conn):
    """Every open H0 next action, repeats not yet due included."""
    return [t for t in db.tasks_with_step(conn, "next") if t["ground"]]


OUT_OF_RANGE = ("in 99999999999 days", "in 99999 weeks", "in 999999 years", "in " + "9" * 5000 + " days", "9999-12-31", "12/31/9999")


@pytest.fixture
def new_york(monkeypatch):
    """Local time is the VM's zone, so event times are deterministic."""
    monkeypatch.setenv("TZ", "America/New_York")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def horizon_card(html):
    """The one Horizons card shown: its key and its HTML, less its guide (whose prose names areas and projects)."""
    m = re.search(r'<li id="(\w+)" class="step on">(.*)</li>\s*</ol>', html, re.S)
    return m and m.group(1), m and re.sub(r'<dialog class="guide-dialog".*?</dialog>', "", m.group(2), flags=re.S)


def iso(dt):
    return dt.isoformat(timespec="seconds")


def preset(form):
    """An add form's File to and Step as it's shown: each select's selected option, the Step only when enabled."""
    out = {}
    for name in ("project_id", "step"):
        s = re.search(rf'<select name="{name}"([^>]*)>(.*?)</select>', form, re.S)
        if s and "disabled" not in s.group(1):
            o = re.search(r'<option(?: value="([^"]*)")? selected>([^<]*)', s.group(2)) \
                or re.search(r'<option(?: value="([^"]*)")?>([^<]*)', s.group(2))  # none selected: the first
            out[name] = o.group(1) if o.group(1) is not None else o.group(2)
    return out


def step_card(html, step):
    """The one review step shown, and its key."""
    m = re.search(r'<li id="(\w+)" class="step on[^"]*">(.*?)</li>\s*(?=<li id=|</ol>)', html, re.S)
    return m and m.group(1), m and m.group(2)


FETCH = {"X-Requested-With": "fetch"}


def local(iso):
    """A stored UTC time as a naive local datetime, so assertions hold in any timezone."""
    return datetime.fromisoformat(iso).astimezone().replace(tzinfo=None)


def chips(page):
    """The titles of a goal's or area's linked records, by kind: {"goal": [...], "project": [...], "task": [...]}."""
    out = {}
    for kind, body in re.findall(r'<form[^>]*class="chip[^"]*">\s*<input type="hidden" name="kind" value="(\w+)">(.*?)</form>', page, re.S):
        out.setdefault(kind, []).append(re.search(r'<a [^>]*>(?:⚠ )?([^<]*)</a>', body).group(1))
    return out


def card(html, step):
    """A review step's card."""
    return re.search(rf'<li id="{step}".*?</li>\s*(?=<li id=|</ol>)', html, re.S).group(0)



def seed(c):
    """One of everything the UI can show, so pages render every branch. Deterministic ids."""
    goal = db.add_horizon(c, "goal", "Ship the kitchen")
    area = db.add_horizon(c, "area", "Home")
    db.update_horizon(c, area, notes="Clean and calm\nsecond line")
    work = db.add_horizon(c, "area", "Work")
    db.set_area_balance(c, work, 1)  # an area's meter set; Home's isn't
    db.reorder_horizons(c, "area", [area, work])
    active = db.add_project(c, "Kitchen", notes="tiles\nand grout")
    stalled = db.add_project(c, "Stalled")
    waiting = db.add_project(c, "Waiting proj")  # moved only by a waiting-for
    db.set_project_outcome(c, waiting, "permit granted")
    done = db.add_project(c, "Done proj")  # marked done once its step is
    db.suggest_place(c, db.add_task(c, "inbox item", notes="from email"), active, "for the kitchen")
    db.add_task(c, "buy tiles", step="next", project_id=active, due_date="2026-10-01")
    db.add_task(c, "lay tiles", step="later", project_id=active)
    db.add_task(c, "quote from Bob", step="waiting", project_id=active, due_date="2026-10-22",
                remind_at="2026-10-22T13:00:00+00:00")
    vacuum = db.add_task(c, "vacuum", step="next", ground=1, recur="weekly", due_date="2026-10-22")
    db.add_task(c, "bins", step="next", ground=1, recur="every 2 weeks", due_date="2026-11-03")
    db.add_task(c, "call mum", step="next", ground=1, due_date="2026-10-24", remind_at="2026-10-23T13:00:00+00:00")
    db.add_task(c, "parked step", step="waiting", project_id=waiting)
    db.add_task(c, "legacy orphan", step="next")
    finished = db.add_task(c, "old tiles", step="next", project_id=done)
    db.complete_task(c, finished, TODAY)
    db.close_project(c, done, "done")
    db.abandon_task(c, db.add_task(c, "dropped idea", step="later", project_id=active))
    db.add_reference(c, "Plumber", notes="Ask for Sam\nhttps://example.com/plumber")
    db.add_reference(c, "Packing", notes="- [ ] passport\n- [x] charger")  # a checklist
    db.set_project_outcome(c, active, "Kitchen retiled")  # "Stalled" has none: ⚠ for both reasons
    db.timer_start(c, 2, NOW - timedelta(hours=2))  # "buy tiles"
    db.timer_stop(c, NOW - timedelta(hours=1))
    db.timer_start(c, 7, NOW - timedelta(minutes=10))  # "call mum", still running
    db.mark_reviewed(c, waiting, NOW - timedelta(days=15))  # reviewed 2 weeks ago
    db.mark_reminded(c, 4, NOW)  # "quote from Bob": sent; "call mum" still to come
    db.complete_review(c, TODAY - timedelta(days=7))
    db.toggle_review_step(c, "sweep")  # this week's review under way
    db.update_scratchpad(c, 1, "call the bank")  # the pad: cleared once (so Undo clear shows), then new text
    db.clear_scratchpad(c)
    db.update_scratchpad(c, 1, "book the dentist")
    dropped = db.add_project(c, "Dropped proj")
    db.add_task(c, "given-up step", step="next", project_id=dropped)
    db.close_project(c, dropped, "abandoned")
    db.add_task(c, "parcel from Ann", ground=1, step="waiting", due_date="2026-10-27")  # H0, waiting
    italian = db.add_task(c, "learn Italian", notes="evenings", ground=1, step="someday")  # H0, someday
    someday(c, "sail", TODAY.isoformat())  # tickled: back in the Inbox
    someday(c, "write a book", "2026-12-01")  # out of sight until then
    db.mark_reviewed(c, italian, NOW - timedelta(days=3), table="task")
    # Next's own: undated H0 next actions (a dated one is the calendar's), one with a reminder still to come.
    measure = db.add_task(c, "measure wall", step="next", ground=1)
    mail = db.add_task(c, "sort mail", step="next", ground=1, remind_at="2026-10-23T13:00:00+00:00")
    # The horizons' links: Home's vision line, the goal serving Home, Kitchen moving the goal, Stalled under Work, vacuum
    # Home's upkeep. Waiting proj and the other H0 actions serve nothing: loose on the map.
    db.set_area_vision(c, area, "A calm house we love")
    db.set_goal_area(c, goal, area)
    db.link_project(c, active, goal)
    db.link_project(c, stalled, work)
    db.link_task(c, vacuum, area)
    # Contexts: morning on next actions and a someday task, errands on a waiting task too, gone on nothing still open.
    db.set_task_contexts(c, 2, ["morning"])  # "buy tiles"
    db.set_task_contexts(c, measure, ["morning"])
    db.set_task_contexts(c, italian, ["morning"])
    db.set_task_contexts(c, vacuum, ["morning", "errands"])
    parcel = c.execute("SELECT id FROM tasks WHERE title = 'parcel from Ann'").fetchone()[0]
    db.set_task_contexts(c, parcel, ["errands"])
    db.set_task_contexts(c, finished, ["gone"])
    # Categories: on a repeat (its next instance keeps it), and on a closed task alone (still offered).
    bins = c.execute("SELECT id FROM tasks WHERE title = 'bins'").fetchone()[0]
    db.set_task_category(c, bins, "Home")
    db.set_task_category(c, mail, "Home")
    db.set_task_category(c, finished, "Discrete Math")
    db.set_task_category(c, italian, "Languages")  # Someday's bands: "Languages", then "Other" for "juggle"
    db.add_task(c, "juggle", ground=1, step="someday")
    # A repeat done once, so its page (and the done instance's) shows the history; Work's upkeep, so it isn't loose.
    kettle = db.add_task(c, "descale kettle", step="next", ground=1, recur="weekly", due_date="2026-11-10")
    db.link_task(c, kettle, work)
    db.complete_task(c, kettle, TODAY)
    return {"active": active, "stalled": stalled, "waiting": waiting, "done": done,
            "dropped": dropped, "area": area, "work": work, "goal": goal, "vacuum": vacuum,
            "measure": measure, "mail": mail}
