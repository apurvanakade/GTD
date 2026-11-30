import json
import logging
import os
import re
import sqlite3
import threading
import time
from datetime import date, datetime, timedelta, timezone

import pytest

import dates
import db
import app as app_module
import extcal
import recur
from app import HORIZON_STEPS, REVIEW_PHASES, REVIEW_STEPS, SERIES_ENTRIES, app, local_input
from conftest import NOW, TODAY, seed, someday

def h0_next(conn):
    """Every open H0 next action, repeats not yet due included."""
    return [t for t in db.tasks_with_step(conn, "next") if t["ground"]]


OUT_OF_RANGE = ("in 99999999999 days", "in 99999 weeks", "in 999999 years", "in " + "9" * 5000 + " days", "9999-12-31", "12/31/9999")

# --- recur -----------------------------------------------------------------

@pytest.mark.parametrize("rule,expected", [
    ("weekly", (1, "week")), ("every 2 weeks", (2, "week")), ("every 6 months", (6, "month")),
    ("Daily", (1, "day")), ("every year", (1, "year")), ("every 0 days", None), ("fortnightly", None),
    ("every 2 weeks after done", (2, "week")), ("weekly after completion", (1, "week")),
    ("every 12 months", (12, "month")), ("Every  10  Days ", (10, "day")),
])
def test_parse(rule, expected):
    assert recur.parse(rule) == expected


def test_next_due_keeps_anchor_and_skips_past():
    assert recur.next_due("weekly", date(2026, 10, 25), TODAY) == date(2026, 11, 1)
    assert recur.next_due("weekly", date(2026, 10, 1), TODAY) == date(2026, 10, 29)  # overdue: skip ahead
    assert recur.next_due("monthly", date(2026, 1, 31), date(2026, 1, 31)) == date(2026, 2, 28)
    assert recur.next_due("every 6 months", None, TODAY) == date(2027, 4, 22)


def test_after_done_counts_from_completion():
    rule = "every 2 weeks after done"
    assert recur.next_due(rule, date(2026, 10, 1), TODAY) == date(2026, 11, 5)  # from today, not the overdue due date
    assert recur.next_due(rule, date(2026, 12, 1), TODAY) == date(2026, 11, 5)  # even if completed early


# --- inbox processing ------------------------------------------------------

def test_capture_box_only_on_task_lists(client, conn):
    tid = db.add_task(conn, "x")
    pid = db.add_project(conn, "P")
    inbox = client.get("/inbox").data.decode()
    assert '<form method="post" action="/capture" class="add capture">' in inbox.split("<main>")[1]
    for url in ("/calendar", "/projects"):
        page = client.get(url).data
        assert b"<dialog" in page and b"class=\"add capture\"" not in page, url
    r = client.post("/capture", data={"title": "buy milk"}, headers={"Referer": "/next"}, follow_redirects=True)
    assert b"Added to the inbox: buy milk" in r.data


def test_crosslinks(client, conn):
    pid = db.add_project(conn, "Garden")
    tid = db.add_task(conn, "dig", step="next", project_id=pid)
    gid = db.add_task(conn, "stretch", step="next", ground=1)
    assert f'href="/projects/{pid}"' in client.get(f"/tasks/{tid}?embed=overlay").get_data(as_text=True)
    gpage = client.get(f"/tasks/{gid}?embed=overlay").get_data(as_text=True)
    assert 'title="Open the project"' not in gpage  # an H0 task has no project to open
    assert 'class="crumb"' not in client.get(f"/projects/{pid}?embed=overlay").get_data(as_text=True)  # its selects say where it is


# --- recurring + projects --------------------------------------------------

def test_recurring_next_step_comes_back_as_later(client, conn):
    """Picking the next action is a conscious decision: a repeating next step's new instance is a later step."""
    pid = db.add_project(conn, "Home")
    tid = db.add_task(conn, "vacuum", step="next", project_id=pid, recur="weekly", due_date="2026-10-22")
    assert [t["id"] for t in db.agenda(conn, TODAY)] == [tid] and db.next_list(conn) == []  # dated: the calendar's
    client.post(f"/tasks/{tid}/complete", headers={"X-Requested-With": "fetch"})
    assert db.next_list(conn) == []
    (new,) = db.project_tasks(conn, pid)
    assert (new["step"], new["due_date"]) == ("later", "2026-10-29")
    assert not db.has_next(conn, pid)  # stalled until you pick one


def test_recurring_waiting_step_and_h0_task_keep_their_place(client, conn):
    pid = db.add_project(conn, "Home")
    w = db.add_task(conn, "chase", step="waiting", project_id=pid, recur="weekly", due_date="2026-10-22")
    h = db.add_task(conn, "stretch", ground=1, recur="daily", due_date="2026-10-22")
    assert db.get_task(conn, db.complete_task(conn, w, TODAY))["step"] == "waiting"
    new = db.get_task(conn, db.complete_task(conn, h, TODAY))
    assert (new["ground"], new["step"]) == (1, "next")
    hw = db.add_task(conn, "chase Ann", ground=1, step="waiting", recur="weekly", due_date="2026-10-22")
    assert db.get_task(conn, db.complete_task(conn, hw, TODAY))["step"] == "waiting"


def test_project_outcome(client, conn):
    """Every open project states its desired outcome (⚠ until it does); its ✓ closes the project, asking what
    becomes of its open steps."""
    pid = db.add_project(conn, "Course")
    db.add_task(conn, "grade", step="next", project_id=pid)
    flag = lambda: db.get_project(conn, pid)["warning"]
    assert flag() == "No desired outcome" and db.counts(conn, TODAY)["flagged"] == 1
    page = client.get(f"/projects/{pid}?embed=overlay").get_data(as_text=True)
    assert 'name="outcome"' in page and 'title="No desired outcome"' in page
    assert f"/projects/{pid}/done" in page  # ✓ needs no outcome: done is done
    client.post(f"/projects/{pid}", data={"outcome": " grades submitted "})
    p = db.get_project(conn, pid)
    assert (p["outcome"], p["warning"], db.counts(conn, TODAY)["flagged"]) == ("grades submitted", None, 0)
    assert 'title="grades submitted"' in client.get("/projects").get_data(as_text=True)  # the card's tooltip
    assert "grades submitted" in client.get("/review?step=projects").get_data(as_text=True)
    client.post(f"/projects/{pid}", data={"outcome": ""})  # cleared: vague again
    assert flag() == "No desired outcome"
    db.set_project_outcome(conn, pid, "grades submitted")
    conn.commit()

    def course(title, outcome="done"):
        pid = db.add_project(conn, title)
        db.set_project_outcome(conn, pid, outcome)
        steps = [db.add_task(conn, f"{title} {s}", step=s, project_id=pid, **kw)
                 for s, kw in (("next", {"recur": "weekly", "due_date": "2026-10-22"}), ("later", {}), ("waiting", {}))]
        conn.commit()
        return pid, steps
    states = lambda steps: [db.get_task(conn, t)["state"] for t in steps]
    # with open steps, ✓ asks: the page offers marking them done or abandoning them
    page = client.get(f"/projects/{pid}?embed=overlay").get_data(as_text=True)
    assert 'name="steps" value="done"' in page and 'name="steps" value="abandoned"' in page
    a, a_steps = course("A")
    db.timer_start(conn, a_steps[0], NOW - timedelta(minutes=5))
    conn.commit()
    client.post(f"/projects/{a}/done", data={"steps": "done"})
    assert db.get_project(conn, a)["state"] == "done" and states(a_steps) == ["done"] * 3
    assert db.timer_running(conn) is None
    assert not db.project_tasks(conn, a)  # a repeating step spawns no next instance
    b, b_steps = course("B")
    client.post(f"/projects/{b}/done", data={"steps": "abandoned"})
    assert db.get_project(conn, b)["state"] == "done" and states(b_steps) == ["abandoned"] * 3
    # with none open, ✓ simply closes it
    c = db.add_project(conn, "C")
    db.set_project_outcome(conn, c, "done")
    conn.commit()
    assert 'name="steps"' not in client.get(f"/projects/{c}?embed=overlay").get_data(as_text=True)
    client.post(f"/projects/{c}/done")
    assert db.get_project(conn, c)["state"] == "done"
    # ✕ abandons it, its open steps with it; a closed project can't be closed again.
    d, d_steps = course("D")
    client.post(f"/projects/{d}/abandon")
    assert db.get_project(conn, d)["state"] == "abandoned" and states(d_steps) == ["abandoned"] * 3
    assert client.post(f"/projects/{d}/done").status_code == 400
    assert client.post(f"/projects/{c}/done", data={"steps": "bogus"}).status_code == 400


def test_projects_take_several_next_actions(client, conn):
    pid = db.add_project(conn, "P")
    a = db.add_task(conn, "a", step="next", project_id=pid)
    b = db.add_task(conn, "b", step="next", project_id=pid)  # a stays next too
    assert [db.get_task(conn, i)["step"] for i in (a, b)] == ["next", "next"]
    client.post("/capture", data={"project_id": str(pid), "title": "c"})  # "next" is chosen: a new step is later
    c = db.get_task(conn, b + 1)
    assert (c["title"], c["step"]) == ("c", "later")
    client.post(f"/tasks/{c['id']}/make-next")
    assert [db.get_task(conn, i)["step"] for i in (a, b, c["id"])] == ["next"] * 3
    client.post(f"/tasks/{b}/make-later")
    assert db.get_task(conn, b)["step"] == "later" and db.has_next(conn, pid)
    page = client.get(f"/projects/{pid}?embed=overlay").get_data(as_text=True)
    assert f'action="/tasks/{a}/make-later"' in page and f'action="/tasks/{b}/make-next"' in page
    # finishing its last next action leaves the project stalled (⚠), for you to pick the next one
    for t in (a, c["id"]):
        assert client.post(f"/tasks/{t}/complete", headers={"X-Requested-With": "fetch"}).status_code == 204
    assert not db.has_next(conn, pid) and [p["title"] for p in db.stalled_projects(conn)] == ["P"]


def test_done_then_pick_next(client, conn):
    """✓→ completes a project step and opens its project, to choose the next action there."""
    pid = db.add_project(conn, "P")
    a = db.add_task(conn, "a", step="next", project_id=pid)
    db.add_task(conn, "b", step="later", project_id=pid)
    h = db.add_task(conn, "h", step="next", ground=1)
    assert 'done-then-project' not in client.get("/next").get_data(as_text=True)  # only on the task page
    assert f'/tasks/{a}/done-then-project' in client.get(f"/tasks/{a}?embed=overlay").get_data(as_text=True)
    assert f'/tasks/{h}/done-then-project' not in client.get(f"/tasks/{h}?embed=overlay").get_data(as_text=True)  # no project
    r = client.post(f"/tasks/{a}/done-then-project", headers={"Referer": "http://localhost/next"})
    assert r.status_code == 302 and r.headers["Location"].endswith(f"/projects/{pid}")
    assert db.get_task(conn, a)["state"] == "done"
    # No project (a stale page): the frame's page isn't shown full-window; the task's list opens with it.
    r = client.post(f"/tasks/{h}/done-then-project", headers={"Referer": f"http://localhost/tasks/{h}?embed=overlay"})
    assert r.headers["Location"] == f"/next?task={h}" and db.get_task(conn, h)["state"] == "done"


def test_done_stays_on_the_page(client, conn):
    tid = db.add_task(conn, "y", step="next", ground=1)
    r = client.post(f"/tasks/{tid}/complete", headers={"Referer": f"http://localhost/tasks/{tid}"})
    assert r.headers["Location"] == f"http://localhost/tasks/{tid}" and db.get_task(conn, tid)["state"] == "done"


def test_a_project_waits_on_a_waiting_step_not_a_status(client, conn):
    """A project has no status: what it waits on is a waiting step, listed on Waiting, and that keeps it from being
    stalled. Any step made next is on Next (a waiting status once left such a step on no list at all)."""
    pid = db.add_project(conn, "Visa")
    wait = db.add_task(conn, "reply from the consulate", step="waiting", project_id=pid)
    later = db.add_task(conn, "book flights", step="later", project_id=pid)
    p = db.get_project(conn, pid)
    assert (p["state"], p["stalled"], p["warning"]) == ("open", 0, "No desired outcome")
    assert wait in [t["id"] for t in db.tasks_with_step(conn, "waiting")]
    assert "reply from the consulate" in client.get("/waiting").get_data(as_text=True)
    client.post(f"/tasks/{later}/make-next")
    assert later in [t["id"] for t in db.next_list(conn)]
    assert "book flights" in client.get("/next").get_data(as_text=True)
    client.post(f"/tasks/{later}/make-later")
    client.post(f"/tasks/{wait}/complete", headers={"X-Requested-With": "fetch"})
    p = db.get_project(conn, pid)  # nothing moves it now: neither a next action nor a waiting-for
    assert (p["stalled"], p["warning"]) == (1, "No next action, no desired outcome")
    assert [p["title"] for p in db.stalled_projects(conn)] == ["Visa"]


def test_tasks_need_a_project_or_h0(client, conn):
    pid = db.add_project(conn, "P")
    tid = db.add_task(conn, "loose", step="next", project_id=pid)
    for status in ("next", "waiting", "later"):
        db.update_task(conn, tid, step=status, project_id=pid)
        client.post(f"/tasks/{tid}", data={"step": status, "project_id": "", "recur": "weekly"})
        assert db.get_task(conn, tid)["inbox"]  # repeating doesn't exempt it
    client.post(f"/tasks/{tid}", data={"step": "next", "project_id": "h0"})
    t = db.get_task(conn, tid)
    assert (t["step"], t["ground"], t["project_id"]) == ("next", 1, None)
    assert t["due_date"] == "2026-10-22"  # a repeat is always dated: the calendar's, not Next's
    assert t["title"] in client.get("/calendar?view=agenda").get_data(as_text=True)
    assert t["title"] not in client.get("/next").get_data(as_text=True)
    client.post(f"/tasks/{tid}", data={"step": "next", "project_id": str(pid)})
    assert db.get_task(conn, tid)["ground"] == 0  # picking a project clears H0

    item = db.add_task(conn, "inbox item")
    client.post(f"/tasks/{item}", data={"title": "inbox item", "project_id": "h0"})
    assert db.get_task(conn, item)["ground"] and db.get_task(conn, item)["step"] == "next"
    assert [t["id"] for t in h0_next(conn)] == [item]
    assert "inbox item" in client.get("/horizons?level=ground").data.decode()  # H0 tasks
    assert f'href="/projects/{pid}"' in client.get("/horizons?level=projects").data.decode()  # H1 projects

    stray = db.add_task(conn, "stray wait", step="waiting")  # no project, not H0: it's an inbox item
    assert db.get_task(conn, stray)["inbox"] and stray not in [t["id"] for t in db.next_list(conn)]


def test_inbox_is_not_a_status(client, conn):
    """The inbox is every open task with neither a project nor H0; filing one into a project makes it a later step."""
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO tasks (title, state) VALUES ('x', 'inbox')")
    conn.rollback()
    client.post("/capture", data={"title": "call dentist"})
    (t,) = db.inbox_tasks(conn)
    assert t["step"] is None and client.get("/inbox").status_code == 200
    page = client.get(f"/tasks/{t['id']}?embed=overlay").get_data(as_text=True)
    assert '<label class="step" hidden>Step <select name="step" disabled>' in page  # nothing to pick until it's filed
    pid = db.add_project(conn, "Teeth")
    db.add_task(conn, "find number", step="later", project_id=pid)  # project has no next action: still later
    client.post(f"/tasks/{t['id']}", data={"title": "call dentist", "project_id": str(pid)})
    t = db.get_task(conn, t["id"])
    assert (t["step"], t["project_id"], t["inbox"]) == ("later", pid, 0) and db.inbox_tasks(conn) == []
    assert '<label class="step">Step <select name="step">' in client.get(f"/tasks/{t['id']}?embed=overlay").get_data(as_text=True)
    # Taking the project away puts it back in the inbox, whatever its status was.
    db.update_task(conn, t["id"], step="waiting")
    r = client.post(f"/tasks/{t['id']}", data={"project_id": "", "step": "waiting"}, follow_redirects=True)
    assert db.get_task(conn, t["id"])["step"] is None and b"went to the inbox" in r.data
    assert [x["id"] for x in db.inbox_tasks(conn)] == [t["id"]] and db.counts(conn, TODAY)["inbox"] == 1


def test_h0_tasks_are_next_or_waiting(client, conn):
    """An H0 task is a next action or waiting; never later. Only H0's next actions are on Next."""
    steps = {s: db.get_task(conn, db.add_task(conn, str(s), step=s, ground=1))["step"] for s in (None, "next", "waiting", "later")}
    assert steps == {None: "next", "next": "next", "waiting": "waiting", "later": "next"}
    pid = db.add_project(conn, "P")
    tid = db.add_task(conn, "w", step="waiting", project_id=pid)
    client.post(f"/tasks/{tid}", data={"project_id": "h0", "step": "waiting"})
    t = db.get_task(conn, tid)
    assert (t["ground"], t["step"], t["project_id"]) == (1, "waiting", None)  # moved: still waiting
    page = client.get(f"/tasks/{tid}?embed=overlay").get_data(as_text=True)
    assert '<option selected>waiting</option>' in page and "<option>later</option>" not in page
    client.post(f"/tasks/{tid}", data={"project_id": "h0", "step": "next"})
    assert db.get_task(conn, tid)["step"] == "next"
    client.post(f"/tasks/{db.add_task(conn, 'parcel')}", data={"project_id": "h0", "step": "waiting"})
    parcel = conn.execute("SELECT * FROM tasks WHERE title = 'parcel'").fetchone()
    assert (parcel["ground"], parcel["step"]) == (1, "waiting")
    nxt = client.get("/next").get_data(as_text=True)
    assert ">later<" in nxt and ">parcel<" not in nxt
    assert len(h0_next(conn)) == 4 and db.counts(conn, TODAY)["waiting"] == 2
    assert ">parcel<" in client.get("/waiting").get_data(as_text=True)


def test_h0_task_moving_into_a_project(client, conn):
    """Out of H0, a next action becomes a later step (next stays a conscious choice); a waiting one stays waiting."""
    pid = db.add_project(conn, "P")
    nxt = db.add_task(conn, "n", ground=1)
    wait = db.add_task(conn, "w", ground=1, step="waiting")
    first = db.add_task(conn, "first", project_id=pid, step="next")
    client.post(f"/tasks/{nxt}", data={"project_id": str(pid), "step": "next"})  # the step select untouched
    client.post("/tasks/move", data={"id": wait, "project_id": str(pid)}, headers=FETCH)
    assert [db.get_task(conn, i)["step"] for i in (nxt, wait, first)] == ["later", "waiting", "next"]
    back = db.add_task(conn, "back", project_id=pid, step="later")
    client.post("/tasks/move", data={"id": back, "project_id": "h0"}, headers=FETCH)
    assert db.get_task(conn, back)["step"] == "next"
    # The panel's task targets set the H0 step they name: Waiting makes it waiting, Next a next action even if waiting.
    client.post("/tasks/move", data={"id": [back, first], "project_id": "waiting"}, headers=FETCH)
    assert [(db.get_task(conn, i)["ground"], db.get_task(conn, i)["step"]) for i in (back, first)] == [(1, "waiting")] * 2
    client.post("/tasks/move", data={"id": wait, "project_id": "h0"}, headers=FETCH)
    assert (db.get_task(conn, wait)["ground"], db.get_task(conn, wait)["step"]) == (1, "next")


def test_every_tab_lists_one_kind(client, conn):
    """Waiting and Someday list tasks only; projects have a tab of their own."""
    wp = db.add_project(conn, "Visa")
    sp = db.add_project(conn, "Boat")
    kitchen = db.add_project(conn, "Kitchen")
    db.add_task(conn, "quote", project_id=kitchen, step="waiting")
    db.add_task(conn, "tiles", project_id=kitchen, step="later")
    db.add_task(conn, "parcel", ground=1, step="waiting")
    db.add_task(conn, "learn Italian", ground=1, step="someday")
    html = client.get("/waiting").get_data(as_text=True).split('class="drop-panel"')[0]
    assert html.index("parcel") < html.index("quote") and ">tiles<" not in html  # H0's tasks first
    assert f'href="/projects/{wp}"' not in html and "/projects/order/" not in html and "peek-all" not in html
    html = client.get("/someday").get_data(as_text=True).split('class="drop-panel"')[0]
    assert ">learn Italian<" in html and f'href="/projects/{sp}"' not in html and 'name="kind"' not in html
    assert "peek-all" not in html
    html = client.get("/projects").get_data(as_text=True).split('class="drop-panel"')[0]  # the panel lists every project
    assert all(f'href="/projects/{pid}"' in html for pid in (wp, sp, kitchen)) and ">parcel<" not in html
    assert 'data-reorder="/projects/order"' in html and "peek-all" in html
    assert 'name="status"' not in html and "<select" not in html.split("<main>")[1].split('class="tasks"')[1]
    client.post("/projects/order", data={"ids": f"{wp},{sp},{kitchen}"})
    assert [p["title"] for p in db.projects(conn)] == ["Visa", "Boat", "Kitchen"]
    r = client.post("/projects", data={"title": "Dinghy"}, headers={"Referer": "/projects"})
    assert r.location == "/projects" and db.projects(conn)[0]["title"] == "Dinghy"  # on top


def test_steps_only_exist_in_projects_and_h0(conn):
    """The database refuses a step on an inbox item, a project or H0 task without one, a later H0 task, and an H0 task
    in a project."""
    pid = db.add_project(conn, "P")
    tid = db.add_task(conn, "x", project_id=pid)
    for sql in ("UPDATE tasks SET project_id = NULL WHERE id = ?", "UPDATE tasks SET step = NULL WHERE id = ?",
                "UPDATE tasks SET ground = 1 WHERE id = ?"):
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(sql, (tid,))
    loose = db.add_task(conn, "loose", step="next")  # no project: the step is dropped
    assert db.get_task(conn, loose)["step"] is None
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE tasks SET step = 'next' WHERE id = ?", (loose,))
    h0 = db.add_task(conn, "h0", ground=1)
    for sql in ("UPDATE tasks SET step = NULL WHERE id = ?", "UPDATE tasks SET step = 'later' WHERE id = ?"):
        with pytest.raises(sqlite3.IntegrityError):  # an H0 task is next or waiting
            conn.execute(sql, (h0,))


# --- calendar + horizons -------------------------------------------------

def test_calendar_shows_each_task_once_on_its_due_date(client, conn):
    db.add_task(conn, "dentist", step="next", due_date="2026-12-03")  # in Nov grid (Sun Nov 1 .. Sat Dec 5)
    db.add_task(conn, "haircut", step="next", due_date="2026-10-28")  # before the grid
    db.add_task(conn, "plants", step="next", recur="weekly", due_date="2026-10-25")
    db.add_task(conn, "undated", step="next")
    html = client.get("/calendar?m=2026-11").data.decode()
    assert "dentist" in html and "haircut" not in html
    assert "plants" not in html  # Oct 25 is before the grid; no future copies are projected
    assert client.get("/calendar?m=2026-10").data.decode().count(">↻ plants<") == 1
    assert "undated" not in html


def test_calendar_week_view(client, conn):
    db.add_task(conn, "in week", step="next", due_date="2026-10-18")  # Sunday of the week of Thu Oct 22
    db.add_task(conn, "next week", step="next", due_date="2026-10-25")
    db.add_task(conn, "last week", step="next", due_date="2026-10-17")
    db.add_task(conn, "plants", step="next", recur="weekly", due_date="2026-10-20")
    html = client.get("/calendar?w=2026-10-22").data.decode()
    assert "in week" in html and "next week" not in html and "last week" not in html
    assert html.count(">↻ plants<") == 1
    assert html.index(">Sun<") < html.index(">Mon<")  # weeks start on Sunday
    assert "18 Oct" in html and "24 Oct" in html
    assert "w=2026-10-25" in html and "w=2026-10-11" in html  # next / previous week
    assert client.get("/calendar?w=bogus").status_code == 200
    assert client.get("/calendar?m=bogus").status_code == 200
    assert "w=2026-10-18" in client.get("/calendar").data.decode()  # month view links to this week


def test_calendar_two_week_view(client, conn):
    db.add_task(conn, "this wk", step="next", due_date="2026-10-20")
    db.add_task(conn, "next wk", step="next", due_date="2026-10-27")
    db.add_task(conn, "beyond", step="next", due_date="2026-11-01")
    html = client.get("/calendar?w=2026-10-22&n=2").data.decode()
    assert "this wk" in html and "next wk" in html and "beyond" not in html
    assert "18 Oct – 31 Oct 2026" in html and html.count("<tr>") == 3  # header + two weeks
    assert "n=2&amp;w=2026-10-25" in html and "n=2&amp;w=2026-10-11" in html  # steps a week, keeps the span
    assert "18 Oct – 31 Oct 2026" in client.get("/calendar").data.decode()  # remembered
    client.get("/calendar?w=2026-10-22")
    assert "18 Oct – 24 Oct 2026" in client.get("/calendar").data.decode()


def test_calendar_agenda(client, conn):
    """Agenda: every open task due today or overdue, from any list, oldest due first; remembered like the others."""
    assert 'class="empty clear"' in client.get("/calendar?view=agenda").data.decode()
    db.add_task(conn, "old inbox", due_date="2026-09-30")  # inbox
    db.add_task(conn, "late later", project_id=db.add_project(conn, "Garden"), step="later", due_date="2026-10-21")
    db.add_task(conn, "chase Ann", step="waiting", ground=1, due_date="2026-10-22")
    db.add_task(conn, "fix gate", step="next", ground=1, due_date="2026-10-23")
    db.add_task(conn, "no date yet", step="next", ground=1)
    done = db.add_task(conn, "finished", step="next", ground=1, due_date="2026-10-20")
    db.complete_task(conn, done, today=date(2026, 10, 22))
    html = client.get("/calendar?view=agenda").data.decode()
    assert "<h1>Agenda" in html and 'class="cal' not in html
    assert html.index("old inbox") < html.index("late later") < html.index("chase Ann")
    assert "fix gate" not in html and "no date yet" not in html and "finished" not in html
    assert "<h1>Agenda" in client.get("/calendar").data.decode()  # remembered
    assert "October 2026" in client.get("/calendar?m=2026-10").data.decode()
    assert "<h1>Agenda" not in client.get("/calendar").data.decode()


def test_calendar_remembers_the_view(client):
    assert "Oct 2026" not in client.get("/calendar").data.decode()  # month view by default
    client.get("/calendar?w=2026-11-04")
    html = client.get("/calendar").data.decode()
    assert "18 Oct – 24 Oct 2026" in html  # back to week view, on this week
    html = client.get("/calendar?m=2026-11").data.decode()
    assert "November 2026" in html
    assert "October 2026" in client.get("/calendar").data.decode()  # month view again, on this month
    client.get("/calendar?w=2026-10-22")
    r = client.post("/capture", data={"title": "x", "due_date": "2026-11-04", "project_id": "h0"},
                    headers={"Referer": "http://localhost/calendar?w=2026-10-22"})
    assert r.headers["Location"].endswith("w=2026-10-22")  # adding stays on the week you're looking at


def nav_badges(html):
    """{tab's URL: (classes, tooltip)} for the nav's count dots."""
    nav = html.split("<nav", 1)[1].split("</nav>", 1)[0]
    return {url: (cls, title) for url, cls, title in
            re.findall(r'href="([^"]*)"[^>]*>\w+ <b class="badge ([^"]*)" title="([^"]*)" aria-label="\d+"></b></a>', nav)}


def test_waiting_steps_can_be_made_next(client, conn):
    pid = db.add_project(conn, "Deck")
    db.add_task(conn, "sand", step="next", project_id=pid)
    w = db.add_task(conn, "stain arrives", step="waiting", project_id=pid)
    html = client.get(f"/projects/{pid}?embed=overlay").get_data(as_text=True)
    assert f'action="/tasks/{w}/make-next"' in html
    client.post(f"/tasks/{w}/make-next")
    assert db.get_task(conn, w)["step"] == "next"


def test_completed_steps_dont_repeat_their_project_or_step(client, conn):
    pid = db.add_project(conn, "Garden")
    db.complete_task(conn, db.add_task(conn, "buy seeds", step="later", project_id=pid), TODAY)
    done = client.get(f"/projects/{pid}?done=1&embed=overlay").get_data(as_text=True).split("<h2>Completed</h2>", 1)[1]
    assert "buy seeds" in done and 'class="proj"' not in done and ">later<" not in done
    done = client.get("/next?done=1").get_data(as_text=True).split("<h2>Completed</h2>", 1)[1]
    assert 'class="proj"' in done and ">later<" not in done  # elsewhere the project still says where it was


def test_nav_counts_are_dots(client, conn):
    html = client.get("/inbox").get_data(as_text=True)
    assert nav_badges(html) == {}  # nothing to count: no dots, not even the Calendar's 0
    for i in range(4):
        db.add_task(conn, f"inbox {i}")
    pid = db.add_project(conn, "P")  # its waiting-for (below) moves it; no outcome: flagged
    db.add_task(conn, "due", step="next", project_id=db.add_project(conn, "Q"), due_date="2026-10-22")
    db.add_task(conn, "late", step="next", ground=1, due_date="2026-10-01")
    for i in range(6):
        db.add_task(conn, f"h0 {i}", step="next", ground=1, due_date="2026-10-22")
    db.add_task(conn, "wait", step="waiting", project_id=pid)
    db.add_project(conn, "Visa")  # nothing at all: flagged twice over, counted once
    assert nav_badges(client.get("/inbox").get_data(as_text=True)) == {
        "/calendar": ("s3 hot", "8 due today or overdue"), "/waiting": ("s1", "1 waiting"),
        "/inbox": ("s2", "4 in the inbox"), "/projects": ("s2 warn", "3 need a next action or outcome")}


def test_task_lists_keep_a_dragged_order(client, conn):
    """Inbox, Next, Waiting and Someday: new arrivals on top, then as dragged; a waiting step's place on Waiting is
    its own, apart from its place in its project."""
    pid = db.add_project(conn, "P")
    a, b, c = (db.add_task(conn, t) for t in "abc")
    titles = lambda rows: [t["title"] for t in rows]
    assert titles(db.inbox_tasks(conn)) == ["c", "b", "a"]
    db.reorder_tasks(conn, [a, c, b])
    assert titles(db.inbox_tasks(conn)) == ["a", "c", "b"]
    db.update_task(conn, c, title="c!")  # an edit keeps its place
    assert titles(db.inbox_tasks(conn)) == ["a", "c!", "b"]
    w1 = db.add_task(conn, "w1", step="waiting", project_id=pid)
    db.update_task(conn, a, ground=1, step="waiting")  # filed: on top of Waiting
    assert titles(db.tasks_with_step(conn, "waiting")) == ["a", "w1"]
    db.reorder_tasks(conn, [w1, a])
    later = db.add_task(conn, "later", step="later", project_id=pid)
    db.reorder_project(conn, pid, [later, w1])
    assert titles(db.tasks_with_step(conn, "waiting")) == ["w1", "a"]  # the project's order didn't touch it
    assert titles(db.project_tasks(conn, pid)) == ["later", "w1"]
    db.abandon_task(conn, w1)
    db.revive_task(conn, w1)  # back as a later step: in no list
    db.update_task(conn, w1, step="waiting")
    assert titles(db.tasks_with_step(conn, "waiting")) == ["w1", "a"]  # back on top
    # A repeat's next instance takes its place.
    r = db.add_task(conn, "r", ground=1, step="next", recur="daily", due_date="2026-10-22")
    n = db.add_task(conn, "n", ground=1, step="next", due_date="2026-10-22")
    db.reorder_tasks(conn, [n, r])
    db.complete_task(conn, r, TODAY)
    assert [t["title"] for t in db.horizon_tree(conn)["tasks"] if t["step"] == "next"] == ["n", "r"]  # H0 next actions, in list order
    for t in db.someday_tasks(conn) + [db.get_task(conn, db.add_task(conn, "s", ground=1, step="someday"))]:
        assert t["list_position"] is not None
    html = client.get("/inbox").get_data(as_text=True)
    assert 'data-reorder="/tasks/order"' in html and 'class="grip"' in html


def test_next_lists_only_what_can_be_done_now(client, conn):
    """Next is the undated next actions, one dragged list; a dated one (any date, a repeat, a project's) is the
    calendar's: on its day, then in the Agenda while overdue (Allen's hard landscape)."""
    pid = db.add_project(conn, "P")
    for title, due in [("od", "2026-10-20"), ("td", "2026-10-22"), ("wk", "2026-10-25")]:
        db.add_task(conn, title, step="next", ground=1, due_date=due)
    db.add_task(conn, "weekly", step="next", ground=1, recur="weekly", due_date="2026-10-29")
    db.add_task(conn, "free", step="next", ground=1)
    db.add_task(conn, "step", step="next", project_id=pid)
    db.add_task(conn, "dated step", step="next", project_id=db.add_project(conn, "Q"), due_date="2026-11-02")
    html = client.get("/next").get_data(as_text=True)
    assert re.findall(r'class="title"[^>]*>([^<]*)<', html) == ["step", "free"]  # newest first until dragged
    assert '<details class="band"' not in html and html.count('data-reorder="/tasks/order"') == 1
    assert [t["title"] for t in db.next_list(conn)] == ["step", "free"]
    assert db.stalled_projects(conn) == []  # a dated next action is still its project's next
    month = client.get("/calendar?m=2026-10").get_data(as_text=True)
    assert all(t in month for t in ("od", "td", "wk", "weekly"))
    assert "dated step" in client.get("/calendar?m=2026-11").get_data(as_text=True)


def test_agenda_splits_overdue_from_today(client, conn):
    """The Agenda keeps everything due in sight: Overdue (oldest first), then Today, each counted."""
    for title, due in [("today one", "2026-10-22"), ("late", "2026-10-21"), ("oldest", "2026-10-02"),
                       ("soon", "2026-10-23")]:
        db.add_task(conn, title, step="next", ground=1, due_date=due)
    html = client.get("/calendar?view=agenda").get_data(as_text=True)
    assert re.findall(r'<h2 class="agenda-head[^"]*">(\w+) <b>(\d+)</b>', html) == [("Overdue", "2"), ("Today", "1")]
    assert html.index(">Overdue") < html.index(">oldest<") < html.index(">late<") < html.index(">Today <b>") \
        < html.index(">today one<")
    assert ">soon<" not in html
    (today_one,) = [t for t in db.agenda(conn, TODAY) if t["title"] == "today one"]
    db.complete_task(conn, today_one["id"], TODAY)
    html = client.get("/calendar?view=agenda").get_data(as_text=True)
    assert ">Today <b>" not in html and ">Overdue <b>2</b>" in html  # an empty heading isn't shown
    # ‹ Today › step it a day at a time: another day lists only what's due that day, under its date
    assert 'href="/calendar?view=agenda&amp;d=2026-10-21"' in html and 'href="/calendar?view=agenda&amp;d=2026-10-23"' in html
    html = client.get("/calendar?view=agenda&d=2026-10-23").get_data(as_text=True)
    assert re.findall(r'<h2 class="agenda-head([^"]*)">([^<]+) <b>(\d+)</b>', html) == [("", "Fri Oct 23", "1")]
    assert ">soon<" in html and ">late<" not in html and 'value="2026-10-23"' in html  # the add line dates it that day
    assert 'href="/calendar?view=agenda&amp;d=2026-10-22"' in html and 'href="/calendar?view=agenda&amp;d=2026-10-24"' in html
    html = client.get("/calendar?view=agenda&d=2026-10-21").get_data(as_text=True)
    assert re.findall(r'<h2 class="agenda-head([^"]*)">([^<]+) <b>(\d+)</b>', html) == [(" overdue", "Wed Oct 21", "1")]
    assert ">Overdue <b>2</b>" in client.get("/calendar?view=agenda&d=2026-10-22").get_data(as_text=True)  # today's date: today's Agenda
    html = client.get("/calendar?view=agenda&d=2026-10-30").get_data(as_text=True)  # an empty day still names itself
    assert '<h2 class="agenda-head">Fri Oct 30</h2>' in html and "Nothing due." in html
    html = client.get("/calendar?view=agenda&d=2027-01-01").get_data(as_text=True)  # another year's date says so
    assert '<h2 class="agenda-head">Fri Jan 1 2027</h2>' in html
    for edge in ("9999-12-31", "0001-01-01", "3001-01-01"):  # unreadable, as dates.parse has it: today's Agenda
        assert ">Overdue <b>2</b>" in client.get(f"/calendar?view=agenda&d={edge}").get_data(as_text=True)


def test_dating_a_next_action_says_it_went_to_the_calendar(client, conn):
    tid = db.add_task(conn, "call bank", step="next", ground=1)
    r = client.post(f"/tasks/{tid}", data={"due_date": "fri"}, headers={"X-Requested-With": "fetch"})
    assert any("on the calendar, not Next: Fri Oct 23" in f for f in r.get_json()["flashes"])
    assert ">call bank<" not in client.get("/next").get_data(as_text=True)
    r = client.post(f"/tasks/{tid}", data={"due_date": "sat"}, headers={"X-Requested-With": "fetch"})
    assert not any("calendar" in f for f in r.get_json()["flashes"])  # already dated: nothing new to say
    client.post(f"/tasks/{tid}", data={"due_date": ""}, headers={"X-Requested-With": "fetch"})
    assert ">call bank<" in client.get("/next").get_data(as_text=True)  # undated again: back on Next
    item = db.add_task(conn, "dentist", due_date="2026-10-30")  # an inbox item, dropped on Next: move.js toasts it
    r = client.post("/tasks/move", data={"id": item, "project_id": "h0"}, headers={"X-Requested-With": "fetch"})
    assert r.get_json()["flashes"] == ["Dated, so it's on the calendar, not Next: Fri Oct 30."]
    assert "on the calendar" not in client.get("/inbox").get_data(as_text=True)  # shown once, then gone
    item = db.add_task(conn, "vet", due_date="2026-10-31")  # from a page that redraws: the redraw shows it
    r = client.post("/tasks/move", data={"id": item, "project_id": "h0", "reload": "1"}, headers={"X-Requested-With": "fetch"})
    assert r.status_code == 204
    assert "on the calendar, not Next: Sat Oct 31" in client.get("/inbox").get_data(as_text=True)


ICS = """BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:1
SUMMARY:Standup
DTSTART:20261019T140000Z
DTEND:20261019T143000Z
RRULE:FREQ=WEEKLY;BYDAY=MO,WE
LOCATION:Room 3
END:VEVENT
BEGIN:VEVENT
UID:2
SUMMARY:Conference
DTSTART;VALUE=DATE:20261022
DTEND;VALUE=DATE:20261024
END:VEVENT
BEGIN:VEVENT
UID:3
SUMMARY:Called off
STATUS:CANCELLED
DTSTART:20261022T150000Z
DTEND:20261022T160000Z
END:VEVENT
BEGIN:VEVENT
UID:4
SUMMARY:Late show
DTSTART:20261023T000000Z
DTEND:20261023T040000Z
END:VEVENT
END:VCALENDAR
"""


@pytest.fixture
def new_york(monkeypatch):
    """Local time is the VM's zone, so event times are deterministic."""
    monkeypatch.setenv("TZ", "America/New_York")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def test_external_event_in_utc_on_the_last_day_shown_stays(client, monkeypatch, new_york):
    ics = """BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:1
SUMMARY:Late dinner
DTSTART:20261025T003000Z
DTEND:20261025T013000Z
END:VEVENT
END:VCALENDAR
"""
    monkeypatch.setattr(extcal, "fetch", lambda url: ics)
    monkeypatch.setattr(extcal, "_feeds", {})
    monkeypatch.setitem(app.config, "CALENDARS", extcal.parse_config("Mine=https://ok.test/a.ics"))
    html = client.get("/calendar?w=2026-10-22").get_data(as_text=True)  # the week ends Sat Oct 24; it's 20:30 that night
    days = {d: cell for d, cell in re.findall(r'<td data-date="([\d-]+)"(.*?)</td>', html, re.S)}
    assert "<b>20:30</b> Late dinner" in days["2026-10-24"]


def test_calendar_shows_external_events(client, conn, monkeypatch, new_york):
    fetched, both = [], threading.Barrier(2, timeout=5)

    def fetch(url):
        fetched.append(url)
        both.wait()  # the first fetches run side by side: one after the other, the first would time out here
        return ICS if "ok" in url else 1 / 0
    monkeypatch.setattr(extcal, "fetch", fetch)
    monkeypatch.setattr(extcal, "_feeds", {})
    monkeypatch.setitem(app.config, "CALENDARS", extcal.parse_config("My_Cal=webcal://ok.test/a.ics Work=https://bad.test"))
    db.add_task(conn, "dentist", step="next", ground=1, due_date="2026-10-22")
    html = client.get("/calendar?w=2026-10-22").data.decode()
    days = {d: cell for d, cell in re.findall(r'<td data-date="([\d-]+)"(.*?)</td>', html, re.S)}
    assert sorted(fetched) == ["https://bad.test", "https://ok.test/a.ics"]
    assert days["2026-10-19"].count("> Standup<") == 1 and days["2026-10-21"].count("> Standup<") == 1  # the repeat
    assert "Standup" not in days["2026-10-20"]
    assert "<b>10:00</b> Standup" in days["2026-10-19"]  # in local time
    assert 'title="My Cal · Standup · 10:00–10:30 · Room 3"' in html
    assert "Conference" in days["2026-10-22"] and "Conference" in days["2026-10-23"]  # all day, DTEND exclusive
    assert "Conference" not in days["2026-10-24"]
    assert days["2026-10-22"].index("Conference") < days["2026-10-22"].index("Late show") \
        < days["2026-10-22"].index("dentist")  # all-day, then timed, then tasks
    assert "Late show" not in days["2026-10-23"]  # 20:00–24:00 local stays on its day
    assert "Called off" not in html
    assert re.search(r'class="x-1">Work <i class="warn" title="Couldn.{1,5}t fetch: ZeroDivisionError', html)
    client.get("/calendar?w=2026-10-22")
    assert len(fetched) == 2  # cached


def test_calendar_colors_tasks_by_kind(client, conn):
    act = db.add_project(conn, "Act")
    db.add_task(conn, "nexty", step="next", project_id=act, due_date="2026-10-23")
    db.add_task(conn, "stepy", step="later", project_id=act, due_date="2026-10-23")
    db.add_task(conn, "groundy", step="next", ground=1, due_date="2026-10-23")
    someday(conn, "dreamy", "2026-10-23")  # its tickler
    db.add_task(conn, "waity", step="waiting", project_id=act, due_date="2026-10-23")
    html = client.get("/calendar").data.decode()
    for kind, title in (("next", "nexty"), ("later", "stepy"), ("next", "groundy"), ("someday", "dreamy"),
                        ("waiting", "waity")):
        assert re.search(rf'class="ev k-{kind}[^"]*">[^<]*{title}<', html), kind
    assert 'class="legend"' in html


def test_calendar_drop_moves_the_due_date(client, conn):
    tid = db.add_task(conn, "dentist", step="next", ground=1, due_date="2026-10-28")
    fetch = {"X-Requested-With": "fetch"}
    assert client.post(f"/tasks/{tid}/due", data={"due_date": "2026-11-03"}, headers=fetch).status_code == 204
    assert db.get_task(conn, tid)["due_date"] == "2026-11-03"
    assert client.post(f"/tasks/{tid}/due", data={"due_date": "bogus"}, headers=fetch).status_code == 400
    db.complete_task(conn, tid, TODAY)  # a done task can't be moved
    assert client.post(f"/tasks/{tid}/due", data={"due_date": "2026-11-05"}, headers=fetch).status_code == 400
    assert db.get_task(conn, tid)["due_date"] == "2026-11-03"


def test_calendar_month_greys_days_outside_the_month(client):
    html = client.get("/calendar?m=2026-11").data.decode()
    assert 'class="out"' in html  # Dec 1..5 trail the November grid
    assert ">26 Oct<" not in html  # month view labels days by number only


def test_calendar_add(client, conn):
    pid = db.add_project(conn, "Taxes")
    r = client.post("/capture", data={"step": "next", "title": "file taxes", "due_date": "2027-04-15",
                                       "project_id": str(pid)}, headers={"Referer": "/calendar"})
    assert r.headers["Location"] == "/calendar"
    (t,) = db.tasks_with_step(conn, "next")
    assert (t["title"], t["due_date"]) == ("file taxes", "2027-04-15")
    client.post("/capture", data={"step": "next", "title": "send forms", "due_date": "2027-04-01", "project_id": str(pid)})
    assert db.get_task(conn, t["id"])["step"] == "next"  # existing next action is kept, the new one beside it
    assert sorted(x["title"] for x in db.tasks_with_step(conn, "next")) == ["file taxes", "send forms"]
    client.post("/capture", data={"step": "next", "title": "loose", "due_date": "2027-04-02"})
    assert [x["title"] for x in db.inbox_tasks(conn)] == ["loose"]
    client.post("/capture", data={"step": "next", "title": "bins", "due_date": "2027-04-02", "recur": "weekly", "project_id": "h0"})
    assert [x["title"] for x in h0_next(conn)] == ["bins"]


def test_horizons(client, conn):
    items = db.horizons(conn)
    assert len(items["purpose"]) == 1 and len(items["vision"]) == 1  # seeded, not duplicated
    db.connect(app.config["DB_PATH"]).close()
    assert len(db.horizons(conn)["purpose"]) == 1
    client.post("/horizons", data={"level": "goal", "title": "Get promoted"})
    gid = db.horizons(conn)["goal"][-1]["id"]
    client.post(f"/autosave/horizons/{gid}", data={"notes": "Dossier by Sept", "base_notes": ""})
    assert db.get_horizon(conn, gid)["notes"] == "Dossier by Sept"
    assert client.post("/horizons", data={"level": "purpose", "title": "x"}).status_code == 400
    pid = items["purpose"][0]["id"]
    client.post(f"/horizons/{pid}/delete")
    assert db.get_horizon(conn, pid) is not None  # purpose can't be deleted
    r = client.post(f"/horizons/{gid}/delete")
    assert db.get_horizon(conn, gid) is None and r.headers["Location"] == "/horizons?level=goal"  # back to its card


ADD_LINE = re.compile(r'<form[^>]*class="add')


def horizon_card(html):
    """The one Horizons card shown: its key and its HTML, less its guide (whose prose names areas and projects)."""
    m = re.search(r'<li id="(\w+)" class="step on">(.*)</li>\s*</ol>', html, re.S)
    return m and m.group(1), m and re.sub(r'<dialog class="guide-dialog".*?</dialog>', "", m.group(2), flags=re.S)


def test_horizons_page_is_laid_out_like_the_review(client, conn):
    """The levels down the left (H5 … H0), each counting what wants attention; one card on the right, ‹ › to its
    neighbours; `?level=` picks it, else the first with something to do."""
    seed(conn)
    get = lambda q="": client.get("/horizons" + q, follow_redirects=True).get_data(as_text=True)
    # A bare or unknown ?level= redirects to the card it shows, so every action on it returns there (back()).
    for q in ("", "?level=bogus"):
        r = client.get("/horizons" + q)
        assert r.status_code == 302 and r.headers["Location"] == "/horizons?level=purpose", q
    r = client.get("/horizons?horizon=3")  # an overlay asked for keeps its place
    assert r.status_code == 302 and r.headers["Location"] == "/horizons?horizon=3&level=purpose"
    steps = lambda page: re.findall(r'<a href="/horizons\?level=(\w+)"[^>]*><span class="lv">(H\d)</span>(\w+)(?:<span class="n">(\d+)</span>)?</a>', page)
    # Purpose and vision empty (1 each); Work has no vision line; the goal lacks an outcome, Work a standard and Home
    # one too; Waiting proj serves nothing; call mum, bins, parcel from Ann, measure wall
    # and sort mail are loose.
    assert steps(get("?level=goal")) == [("purpose", "H5", "Purpose", "1"), ("vision", "H4", "Vision", "2"),
                                         ("goal", "H3", "Goals", "1"), ("area", "H2", "Areas", "2"),
                                         ("projects", "H1", "Projects", "1"), ("ground", "H0", "Actions", "5")]
    assert [k for k, _, _ in HORIZON_STEPS] == [s for s, *_ in steps(get())]
    assert horizon_card(get())[0] == "purpose" == horizon_card(get("?level=bogus"))[0]  # the first with something to do
    db.update_horizon(conn, db.horizons(conn)["purpose"][0]["id"], notes="Help people understand")
    assert horizon_card(get())[0] == "vision"
    assert re.findall(r'<li id="(\w+)" class="step', get("?level=area")) == ["area"]  # only the shown card
    top = get("?level=purpose")
    assert 'rel="prev"' not in top and '<a class="next" href="/horizons?level=vision" rel="next"' in top
    goal = get("?level=goal")
    assert 'href="/horizons?level=vision" rel="prev"' in goal and 'href="/horizons?level=area" rel="next"' in goal
    assert 'rel="next"' not in get("?level=ground")
    key, card = horizon_card(goal)
    assert key == "goal" and "Ship the kitchen" in card
    assert '<input type="hidden" name="level" value="goal">' in goal  # the page's add line adds to the card shown
    area = get("?level=area")
    assert '<input type="hidden" name="level" value="area">' in area and "Home</a>" in horizon_card(area)[1]
    for page in (top, get("?level=vision"), get("?level=projects"), get("?level=ground")):
        assert '<input type="hidden" name="level"' not in page
    # Each card's guide hides in a dialog behind a ? beside its heading.
    for page, key in ((top, "purpose"), (goal, "goal"), (area, "area")):
        assert re.findall(r"getElementById\('guide-(\w+)'\)\.showModal\(\)", page) == [key]
        assert re.findall(r'<dialog class="guide-dialog" id="guide-(\w+)">', page) == [key]
        assert "Do this" not in horizon_card(page)[1]
    purpose, vision = (db.horizons(conn)[level][0]["id"] for level in ("purpose", "vision"))
    assert f'data-autosave="/autosave/horizons/{purpose}"' in top
    assert f'data-autosave="/autosave/horizons/{vision}"' in get("?level=vision")


def test_reference(client, conn):
    """A flat list of reference items (title + notes) so reference needn't live in another app."""
    assert "Nothing filed yet" in client.get("/reference").get_data(as_text=True)
    client.post("/reference/add", data={"title": "  "}, headers={"Referer": "/reference"})
    assert db.references(conn) == []
    r = client.post("/reference/add", data={"title": "Wifi password"}, headers={"Referer": "/reference"})
    rid = db.references(conn)[0]["id"]
    assert r.headers["Location"].endswith(f"/reference/{rid}")  # a new item opens, to add its details
    r = client.post(f"/reference/{rid}", data={"title": "Wifi", "notes": "hunter2"}, headers={"Referer": f"/reference/{rid}"})
    assert r.headers["Location"].endswith(f"/reference/{rid}")  # Save stays on the page
    assert (db.get_reference(conn, rid)["title"], db.get_reference(conn, rid)["notes"]) == ("Wifi password", "")  # autosave's
    client.post(f"/autosave/reference/{rid}", data={"title": "Wifi", "base_title": "Wifi password", "base_notes": "",
                                                    "notes": "hunter2\nsee https://example.com/a?b=1 and obsidian://open?vault=j"})
    assert db.get_reference(conn, rid)["notes"].startswith("hunter2")
    listing = client.get("/reference").get_data(as_text=True)
    assert "Wifi" in listing and "hunter2" in listing  # first line of the notes
    client.post(f"/autosave/reference/{rid}", data={"title": "", "base_title": "Wifi"})
    assert db.get_reference(conn, rid)["title"] == "Wifi"  # a blank title keeps the old one
    assert client.post(f"/reference/{rid}/delete").headers["Location"].endswith("/reference")
    assert db.get_reference(conn, rid) is None
    assert client.get(f"/reference/{rid}?embed=overlay").status_code == 404


def test_search_finds_reference(client, conn):
    db.add_reference(conn, "Boiler manual", notes="model XJ-9 service code")
    assert [r["title"] for r in db.search(conn, "xj-9")["references"]] == ["Boiler manual"]
    assert "Boiler manual" in client.get("/search?q=service").get_data(as_text=True)
    hit = client.get("/search/suggest?q=boilr").get_json()[0]
    assert hit["title"] == "Boiler manual" and hit["kind"] == "reference" and hit["url"].startswith("/reference/")


# --- import ----------------------------------------------------------------

def test_search(client, conn):
    pid = db.add_project(conn, "Kitchen remodel", notes="call the plumber")
    db.add_task(conn, "Buy tiles", step="next", project_id=pid)
    db.add_task(conn, "Pick tile grout")
    done = db.add_task(conn, "Measure kitchen tiles", step="next", project_id=pid)
    db.complete_task(conn, done, TODAY)
    db.add_task(conn, "100% sure")
    r = db.search(conn, "TILE")
    assert [t["title"] for t in r["tasks"]] == ["Pick tile grout", "Buy tiles"]
    assert [t["title"] for t in r["done"]] == ["Measure kitchen tiles"]
    assert [t["title"] for t in db.search(conn, "tiles kitchen")["done"]] == ["Measure kitchen tiles"]
    assert [p["title"] for p in db.search(conn, "plumber")["projects"]] == ["Kitchen remodel"]
    assert db.search(conn, "0%")["tasks"][0]["title"] == "100% sure"
    assert db.search(conn, "_")["tasks"] == []
    page = client.get("/search?q=tile").data
    assert b"Pick tile grout" in page and b"Measure kitchen tiles" in page
    assert b"at most" not in page
    for i in range(db.SEARCH_LIMIT + 1):  # each kind is capped, and the page says so
        db.add_task(conn, f"many {i}")
        db.add_project(conn, f"many {i}")
        db.add_reference(conn, f"many {i}")
        db.add_horizon(conn, "goal", f"many {i}")
        db.complete_task(conn, db.add_task(conn, f"many done {i}"), TODAY)
    r = db.search(conn, "many")
    assert {k: len(v) for k, v in r.items()} == dict.fromkeys(("tasks", "done", "projects", "horizons", "references"), db.SEARCH_LIMIT)
    assert b"at most" in client.get("/search?q=many").data
    assert b"Nothing matches" in client.get("/search?q=zzz").data
    assert client.get("/search").status_code == 200


# --- edges -----------------------------------------------------------------

def test_saving_a_task_stays_on_its_page(client, conn):
    pid = db.add_project(conn, "P")
    tid = db.add_task(conn, "call", step="next", project_id=pid)
    # A field saves as soon as it's changed; the page stays put, with no buttons to save or leave.
    r = client.post(f"/tasks/{tid}?embed=overlay", data={"step": "waiting"})
    assert r.headers["Location"] == f"/tasks/{tid}?embed=overlay" and db.get_task(conn, tid)["step"] == "waiting"
    page = client.get(r.headers["Location"]).get_data(as_text=True)
    assert "Saved." not in page and "Save &amp; exit" not in page and "data-save-on-change" in page


def test_deleting_an_abandoned_task_goes_to_done(client, conn):
    tid = db.add_task(conn, "x", step="next", ground=1)
    r = client.post(f"/tasks/{tid}/delete", headers={"Referer": f"http://localhost/tasks/{tid}"})
    assert db.get_task(conn, tid)["state"] == "abandoned" and r.headers["Location"] == f"http://localhost/tasks/{tid}"
    r = client.post(f"/tasks/{tid}/delete")
    assert db.get_task(conn, tid) is None and r.headers["Location"] == "/done"


def test_delete_empty_project_only(client, conn):
    """As for a task: an open project's ✕ abandons it; a closed one's deletes it for good, if it never had a task."""
    empty = db.add_project(conn, "Empty")
    full = db.add_project(conn, "Full")
    db.add_task(conn, "step", step="next", project_id=full)
    page = lambda pid: client.get(f"/projects/{pid}?embed=overlay").get_data(as_text=True)
    assert "Delete for good" not in page(empty) and f"/projects/{empty}/abandon" in page(empty)
    for pid in (empty, full):
        client.post(f"/projects/{pid}/abandon")
    assert "Delete for good" in page(empty) and f"/projects/{empty}/abandon" not in page(empty)
    assert "Delete for good" not in page(full)
    finished = db.add_project(conn, "Finished")  # only done steps, no time: still not deletable, so no ✕
    db.complete_task(conn, db.add_task(conn, "step", step="next", project_id=finished), date(2026, 10, 22))
    client.post(f"/projects/{finished}/done")
    assert "Delete for good" not in page(finished)
    client.post(f"/projects/{full}/delete")
    assert db.get_project(conn, full) is not None
    r = client.post(f"/projects/{empty}/delete")
    assert db.get_project(conn, empty) is None and r.headers["Location"] == "/done"  # where it was listed
    gone = db.add_project(conn, "Gone")
    db.close_project(conn, gone, "abandoned")
    conn.commit()
    fetch = {"X-Requested-With": "fetch"}  # from its overlay (data-close), which then closes
    assert client.post(f"/projects/{gone}/delete", headers=fetch).status_code == 204 and db.get_project(conn, gone) is None
    assert client.post(f"/projects/{full}/delete", headers=fetch).status_code == 400


def test_review_next_actions_are_nexts(client, conn):
    pid = db.add_project(conn, "Trip")
    db.add_task(conn, "book flights", step="next", project_id=pid, due_date="2026-12-01")
    db.add_task(conn, "pack bags", step="later", project_id=pid)
    db.add_task(conn, "renew visa", step="next", project_id=db.add_project(conn, "Visa"))
    db.add_task(conn, "call hotel", step="next", project_id=db.add_project(conn, "Hotel"), due_date="2026-10-22")
    db.add_task(conn, "pay deposit", step="next", project_id=db.add_project(conn, "Deposit"), due_date="2026-10-21")
    db.add_task(conn, "water plants", step="next", ground=1, recur="weekly", due_date="2026-10-25")  # repeat not yet due
    nexts = card(client.get("/review").get_data(as_text=True), "nexts")
    assert "renew visa" in nexts  # Next's list: the undated ones; the dated are Look ahead's and Overdue's
    assert not any(t in nexts for t in ("pay deposit", "call hotel", "book flights", "pack bags", "water plants"))
    db.add_task(conn, "reply from Ann", step="waiting", ground=1, due_date="2026-10-30")
    db.add_task(conn, "permit from council", step="waiting", project_id=db.add_project(conn, "Permit"))
    waiting = card(client.get("/review").get_data(as_text=True), "waiting")
    assert "reply from Ann" in waiting and "2026-10-30" in waiting  # Waiting's own list: tasks only
    assert "permit from council" in waiting and ">Permit<" not in waiting
    projects = card(client.get("/review").get_data(as_text=True), "projects")
    assert "Permit</a>" in projects and "permit from council" in projects  # under its project: its waiting-for


def test_task_form_edges(client, conn):
    tid = db.add_task(conn, "t", step="next", ground=1, notes="old", recur="weekly",
                      due_date="2026-10-22")
    r = client.post(f"/tasks/{tid}", data={"title": "", "notes": "", "recur": "fortnightly"}, follow_redirects=True)
    t = db.get_task(conn, tid)
    assert (t["title"], t["notes"], t["recur"]) == ("t", "old", "weekly")  # title and notes are autosave's; bad rule ignored
    assert "understand repeat rule “fortnightly”" in r.get_data(as_text=True)
    client.post(f"/tasks/{tid}", data={"recur": "every 3 days", "due_date": ""})
    assert db.get_task(conn, tid)["due_date"] == "2026-10-22"  # a repeat needs a due date: today
    assert client.get("/tasks/999?embed=overlay").status_code == client.get("/tasks/999").status_code == 404
    assert client.post("/tasks/999/complete").status_code == 404


def test_make_next_returns_to_the_project(client, conn):
    pid = db.add_project(conn, "P")
    a = db.add_task(conn, "a", step="later", project_id=pid)
    r = client.post(f"/tasks/{a}/make-next", headers={"Referer": f"/projects/{pid}"})
    assert db.get_task(conn, a)["step"] == "next" and r.headers["Location"] == f"/projects/{pid}"
    b = db.add_task(conn, "b", step="later", project_id=pid)
    r = client.post(f"/tasks/{a}/make-later", headers={"Referer": f"/projects/{pid}"})
    assert db.get_task(conn, a)["step"] == "later" and r.headers["Location"] == f"/projects/{pid}"


def test_complete_twice_is_harmless(client, conn):
    tid = db.add_task(conn, "bins", step="next", ground=1, recur="weekly", due_date="2026-10-22")
    client.post(f"/tasks/{tid}/complete")
    client.post(f"/tasks/{tid}/complete")  # e.g. a double click
    assert len(h0_next(conn)) == 1  # only one new instance


def test_projects_create_and_close(client, conn):
    assert client.post("/projects", data={"title": "  "}).headers["Location"] == "/projects"
    client.post("/projects", data={"title": "Paint fence", "status": "waiting"})  # no status: a stray field is ignored
    pid = db.projects(conn)[0]["id"]
    p = db.get_project(conn, pid)
    assert (p["title"], p["state"]) == ("Paint fence", "open")
    client.post(f"/projects/{pid}", data={"title": "", "notes": "", "status": "done"})
    p = db.get_project(conn, pid)
    assert (p["title"], p["state"]) == ("Paint fence", "open")  # title and notes are autosave's; no status to set
    assert db.project_tasks(conn, pid) == []
    assert 'name="status"' not in client.get(f"/projects/{pid}?embed=overlay").get_data(as_text=True)
    client.post(f"/projects/{pid}/done")
    p = db.get_project(conn, pid)
    assert (p["state"], bool(p["completed_at"])) == ("done", True)
    assert client.post(f"/projects/{pid}/abandon").status_code == 400  # closed already
    assert client.post("/projects/999/done").status_code == 404
    assert client.get("/projects/999?embed=overlay").status_code == 404
    assert client.post("/capture", data={"title": "x", "project_id": "999"}).status_code == 400  # no such project


def test_project_step_without_title_is_ignored(client, conn):
    pid = db.add_project(conn, "P")
    client.post("/capture", data={"project_id": str(pid), "title": " "})
    assert db.project_tasks(conn, pid) == []
    client.post("/capture", data={"project_id": str(pid), "title": "first"})
    assert db.project_tasks(conn, pid)[0]["step"] == "later"  # "next" is always chosen, even with no next yet
    assert b'<option selected>later</option>' in client.get(f"/projects/{pid}?embed=overlay").data
    # A closed project's page files its new step there too, which reopens it
    db.close_project(conn, pid, "abandoned")
    conn.commit()
    page = client.get(f"/projects/{pid}?embed=overlay").get_data(as_text=True)
    line = page.split('<form method="post" action="/capture" class="add">')[1].split("</form>")[0]
    assert preset(line) == {"project_id": str(pid), "step": "later"}
    client.post("/capture", data={"title": "second", **preset(line)})
    assert [t["title"] for t in db.project_tasks(conn, pid) if t["state"] == "open"] == ["second"]
    assert db.get_project(conn, pid)["state"] == "open"


def test_capture_on_inbox_has_no_flash_and_blank_is_ignored(client, conn):
    r = client.post("/capture", data={"title": "milk"}, headers={"Referer": "http://localhost/inbox"},
                    follow_redirects=True)
    assert b"Added to" not in r.data and b"milk" in r.data
    client.post("/capture", data={"title": "   "})
    assert [t["title"] for t in db.inbox_tasks(conn)] == ["milk"]
    r = client.post("/capture", data={"title": "eggs"}, headers={"Referer": "http://localhost/inbox?task=1"},
                    follow_redirects=True)
    assert b"Added to" not in r.data


def test_bookmarklet_captures_a_page(client, conn):
    """The bookmarklet (in the ? overlay) opens /capture in a popup; "Bookmark link" files the page as a link in the notes."""
    assert b"javascript:" in client.get("/next").data
    html = client.get("/capture?url=https://ex.com/a_(b)&title=Ex [1]").get_data(as_text=True)
    assert "<nav" not in html and "https://ex.com/a_(b)" in html
    assert re.search(r'name="link"[^>]* checked', html) and 'name="notes"' in html  # the link is on by default
    client.post("/capture", data={"title": "with notes", "link": "https://ex.com/", "page_title": "Ex", "notes": "why"})
    assert db.inbox_tasks(conn)[0]["notes"] == "[Ex](https://ex.com/)\nwhy"
    conn.execute("DELETE FROM tasks")
    conn.commit()
    client.post("/capture", data={"title": "", "link": "https://ex.com/a_(b) c", "page_title": "Ex [1]\n"})
    client.post("/capture", data={"title": "read it", "link": "https://ex.com/", "page_title": ""})
    client.post("/capture", data={"title": "just a thought", "page_title": "Ex"})  # box unticked: no link
    assert [(t["title"], t["notes"]) for t in db.inbox_tasks(conn)] == [
        ("just a thought", ""), ("read it", "[https://ex.com/](https://ex.com/)"),
        ("Ex 1", "[Ex 1](https://ex.com/a_%28b%29%20c)")]


def test_home_and_horizon_page(client, conn):
    assert client.get("/").headers["Location"] == "/next"
    gid = db.add_horizon(conn, "goal", "Run a marathon")
    page = client.get(f"/horizons/{gid}?embed=overlay").get_data(as_text=True)
    assert "Run a marathon" in page and "Delete" in page
    vision = db.horizons(conn)["vision"][0]["id"]
    assert "Delete" not in client.get(f"/horizons/{vision}?embed=overlay").get_data(as_text=True)
    # Title and notes are autosave's: a select posting a stale form leaves them, and a bad one saves nothing.
    area = db.add_horizon(conn, "area", "Home")
    db.update_horizon(conn, gid, notes="newer")
    client.post(f"/horizons/{gid}", data={"title": "stale", "notes": "stale", "outcome": "When run", "area": area})
    g = db.get_horizon(conn, gid)
    assert (g["title"], g["notes"], g["outcome"], g["area_id"]) == ("Run a marathon", "newer", "When run", area)
    assert client.post(f"/horizons/{gid}", data={"outcome": "other", "area": gid}).status_code == 400
    assert db.get_horizon(conn, gid)["outcome"] == "When run"
    assert client.get("/horizons/999?embed=overlay").status_code == 404
    assert client.post("/horizons", data={"level": "goal", "title": " "}).status_code == 400


def test_db_rejects_unknown_fields(conn):
    tid = db.add_task(conn, "x")
    with pytest.raises(ValueError):
        db.update_task(conn, tid, colour="red")
    assert db.search(conn, "   ") == {"tasks": [], "done": [], "projects": [], "horizons": [], "references": []}
    with pytest.raises(ValueError):
        db.update_reference(conn, 1, colour="red")
    with pytest.raises(ValueError):
        db.add_project(conn, "x", colour="red")


def test_repeat_page_lists_its_past_completions(client, conn):
    """A repeating task's page folds its history under its fields: how often it was done, how often this week
    (from Monday, as the Timer's), the time tracked, then one line per completion, newest first, each opening that
    instance. A changed rule keeps the history; another task's, or one that never repeated, isn't in it."""
    t = db.add_task(conn, "Workout", ground=True, step="next", recur="weekly", due_date="2026-10-01")
    done = []
    for when, mins in (("2026-10-10 12:00:00", 30), ("2026-10-20 12:00:00", 0), ("2026-10-21 12:00:00", 60)):
        if mins:
            db.timer_start(conn, t, NOW - timedelta(minutes=mins))
            db.timer_stop(conn, NOW)
        done.append(t)
        nxt = db.complete_task(conn, t, TODAY, NOW)
        conn.execute("UPDATE tasks SET completed_at = ? WHERE id = ?", (when, t))
        t = nxt
    db.update_task(conn, t, today=TODAY, recur="every 2 days after done")
    other = db.add_task(conn, "Stretch", ground=True, step="next", recur="weekly", due_date="2026-10-01")
    db.complete_task(conn, other, TODAY, NOW)
    filed = db.add_task(conn, "Workout", ground=True, step="next", recur="weekly", due_date="2026-10-01")
    db.set_task_category(conn, filed, "Gym")  # the same title under another category is another repeat
    db.complete_task(conn, filed, TODAY, NOW)
    conn.commit()
    html = client.get(f"/tasks/{t}?embed=overlay").data.decode()
    head, rows = re.search(r'<details class="tally repeats">\s*<summary><h2>Done\s*<b>3×</b>(.*?)</summary>(.*?)</details>', html, re.S).groups()
    assert "2 this week · 1h 30m" in head
    assert re.findall(r'class="who" href="/tasks/(\d+)">([^<]+)<', rows) == [
        (str(done[2]), "Wed Oct 21"), (str(done[1]), "Tue Oct 20"), (str(done[0]), "Sat Oct 10")]
    assert re.findall(r'class="dur">([^<]*)<', rows) == ["1h 00m", "", "0h 30m"]
    # A done instance's page has it too; another repeat has its own; a task that doesn't repeat, or a repeat never
    # done, has none.
    assert "<b>3×</b>" in client.get(f"/tasks/{done[0]}?embed=overlay").data.decode()
    assert "<b>1×</b>" in client.get(f"/tasks/{other + 1}?embed=overlay").data.decode()
    assert "<b>1×</b>" in client.get(f"/tasks/{filed}?embed=overlay").data.decode()
    plain = db.add_task(conn, "Workout", ground=True, step="next")
    fresh = db.add_task(conn, "Run", ground=True, step="next", recur="weekly", due_date="2026-10-01")
    for id in (plain, fresh):
        assert 'class="tally' not in client.get(f"/tasks/{id}?embed=overlay").data.decode()


def test_next_due_skipping_ahead_does_not_drift():
    # Overdue month-end and leap-day tasks keep their day when several periods are skipped.
    assert recur.next_due("monthly", date(2026, 1, 31), TODAY) == date(2026, 10, 31)
    assert recur.next_due("every 2 years", date(2024, 2, 29), TODAY) == date(2028, 2, 29)
    assert recur.next_due("yearly", date(2024, 2, 29), TODAY) == date(2027, 2, 28)


# --- timer -----------------------------------------------------------------

def iso(dt):
    return dt.isoformat(timespec="seconds")


def test_timer_starts_from_a_task_and_starting_another_stops_it(client, conn):
    a = db.add_task(conn, "write", step="next", ground=1)
    b = db.add_task(conn, "read", step="next", ground=1)
    assert b'action="/tasks/%d/start"' % a in client.get("/next").data  # ▶ on task rows
    client.post(f"/tasks/{a}/start", headers={"Referer": "/next"})
    assert db.timer_running(conn)["task_id"] == a
    page = client.get("/inbox").get_data(as_text=True)  # the running timer shows on every page
    assert 'class="running-timer"' in page and "write" in page and "0:00" in page
    client.post(f"/tasks/{b}/start")
    entries = db.time_entries(conn)
    assert [(e["task_id"], e["end_time"] is None) for e in entries] == [(b, True), (a, False)]
    client.post("/timer/stop")
    page = client.get("/inbox").get_data(as_text=True)
    assert db.timer_running(conn) is None and 'class="running-timer"' not in page
    assert 'class="running-timer stopped"' in page  # it stays a while, to finish the task (below)
    assert client.post("/tasks/999/start").status_code == 404


def pill(client):
    m = re.search(r'<div class="running-timer stopped">(.*?)</div>', client.get("/inbox").get_data(as_text=True), re.S)
    return m and m.group(1)


def test_a_stopped_timer_stays_as_a_pill_to_finish_resume_or_dismiss(client, conn):
    tid = db.add_task(conn, "write", step="next", ground=1, today=TODAY)
    db.timer_start(conn, tid, NOW - timedelta(minutes=25))
    client.post("/timer/stop")
    p = pill(client)
    assert f'href="/tasks/{tid}"' in p and "0:25:00" in p
    assert f'action="/tasks/{tid}/complete"' in p and f'action="/tasks/{tid}/start"' in p and 'action="/timer/dismiss"' in p
    client.post("/timer/dismiss")
    assert pill(client) is None
    db.timer_start(conn, tid, NOW - timedelta(minutes=5))  # a new stretch, stopped: shown again
    client.post("/timer/stop")
    assert "0:05:00" in pill(client)
    client.post(f"/tasks/{tid}/complete")
    assert pill(client) is None  # finished: nothing left to do with it


def test_a_stopped_timer_pill_goes_after_ten_minutes(client, conn):
    tid = db.add_task(conn, "write", step="next", ground=1, today=TODAY)
    db.timer_start(conn, tid, NOW - timedelta(minutes=30))
    db.timer_stop(conn, NOW - timedelta(minutes=9))
    assert pill(client)
    db.update_entry(conn, db.time_entries(conn)[0]["id"], end_time=db.iso(NOW - timedelta(minutes=11)))
    assert pill(client) is None


def test_timer_page_start_uses_a_task_or_captures_to_inbox(client, conn):
    t = db.add_task(conn, "Write report", step="next", ground=1)
    client.post("/timer/start", data={"title": "write REPORT "})
    assert db.timer_running(conn)["task_id"] == t
    r = client.post("/timer/start", data={"title": "Yoga"}, follow_redirects=True)
    (yoga,) = db.inbox_tasks(conn)
    assert yoga["title"] == "Yoga" and db.timer_running(conn)["task_id"] == yoga["id"]
    assert "Captured to inbox: Yoga" in r.get_data(as_text=True)
    client.post("/timer/start", data={"title": " "})
    assert db.timer_running(conn)["task_id"] == yoga["id"]  # blank: nothing changes


def test_completing_the_running_task_stops_its_timer(client, conn):
    t = db.add_task(conn, "bins", step="next", ground=1, recur="weekly", due_date="2026-10-22")
    other = db.add_task(conn, "x", step="next", ground=1)
    client.post(f"/tasks/{t}/start")
    client.post(f"/tasks/{other}/complete")
    assert db.timer_running(conn)["task_id"] == t  # another task: timer keeps running
    client.post(f"/tasks/{t}/complete")
    assert db.timer_running(conn) is None
    assert db.get_entry(conn, db.time_entries(conn)[0]["id"])["end_time"] == iso(NOW)


def test_deleting_a_task_abandons_it_then_deletes_it_for_good(client, conn):
    t = db.add_task(conn, "x", step="next", ground=1)
    client.post(f"/tasks/{t}/start")
    client.post(f"/tasks/{t}/delete")
    assert db.get_task(conn, t)["state"] == "abandoned" and db.get_task(conn, t)["completed_at"]
    assert db.timer_running(conn) is None and len(db.time_entries(conn)) == 1  # stopped, time kept
    client.post(f"/tasks/{t}/delete")  # deleting an abandoned task is a hard delete
    assert db.get_task(conn, t) is None and db.time_entries(conn) == []
    d = db.add_task(conn, "y", step="next", ground=1)
    client.post(f"/tasks/{d}/complete")
    page = client.get(f"/tasks/{d}?embed=overlay").get_data(as_text=True)
    assert f"/tasks/{d}/revive" in page and "Delete for good" in page  # a done task's page: ↺ and ✕, as abandoned
    client.post(f"/tasks/{d}/delete")  # so is a done one's
    assert db.get_task(conn, d) is None


def test_abandoned_tasks_leave_every_list_and_show_on_done(client, conn):
    pid = db.add_project(conn, "P")
    t = db.add_task(conn, "forgotten idea", step="next", project_id=pid)
    client.post(f"/tasks/{t}/delete")
    assert db.project_tasks(conn, pid) == [] and db.open_tasks(conn) == []
    assert "forgotten idea" not in client.get("/next").get_data(as_text=True)
    page = client.get(f"/projects/{pid}?done=1&embed=overlay").get_data(as_text=True)
    assert "forgotten idea" not in page.split("<h2>Abandoned")[0] and "forgotten idea" in page.split("<h2>Abandoned")[1]
    done = client.get("/done").get_data(as_text=True)
    assert "Abandoned" in done and "forgotten idea" in done and f"/tasks/{t}/revive" in done
    assert "forgotten idea" in client.get("/search?q=forgotten").get_data(as_text=True)
    # Completing an abandoned task does nothing.
    client.post(f"/tasks/{t}/complete")
    assert db.get_task(conn, t)["state"] == "abandoned"


@pytest.mark.parametrize("close", ["delete", "complete"])
def test_revive_brings_a_closed_task_back_where_it_was(client, conn, close):
    """Done and abandoned are the same but for the name: either revives the same way."""
    pid = db.add_project(conn, "P")
    t = db.add_task(conn, "x", step="next", project_id=pid)
    h0, loose = db.add_task(conn, "h", step="waiting", ground=1), db.add_task(conn, "loose")
    for i in (t, h0, loose):
        client.post(f"/tasks/{i}/{close}")
    r = client.post(f"/tasks/{t}/revive")
    task = db.get_task(conn, t)
    assert task["state"] == "open" and task["step"] == "later" and task["completed_at"] is None and task["project_id"] == pid
    assert r.headers["Location"] == "/next"  # no Referer: the default
    client.post(f"/tasks/{h0}/revive")
    client.post(f"/tasks/{loose}/revive")
    assert (db.get_task(conn, h0)["ground"], db.get_task(conn, h0)["step"]) == (1, "waiting")
    assert db.get_task(conn, loose)["inbox"]  # an inbox item comes back to the inbox
    page = client.get(f"/tasks/{t}?embed=overlay").get_data(as_text=True)
    assert f"/tasks/{t}/complete" in page and f"/tasks/{t}/revive" not in page  # open again: ✓, no ↺
    client.post(f"/tasks/{t}/revive")  # already open (a stale page): nothing to say
    assert "Revived." not in client.get("/next").get_data(as_text=True)
    assert client.post("/tasks/999/revive").status_code == 404


def test_reviving_a_done_repeat_takes_back_its_next_instance(client, conn):
    t = db.add_task(conn, "water plants", step="next", ground=1, recur="weekly", due_date="2026-10-22")
    client.post(f"/tasks/{t}/complete")
    client.post(f"/tasks/{t}/revive")
    assert [r["title"] for r in db.open_tasks(conn)] == ["water plants"] and db.get_task(conn, t)["state"] == "open"
    client.post(f"/tasks/{t}/complete")
    timed = db.open_tasks(conn)[0]["id"]
    db.timer_start(conn, timed, NOW - timedelta(minutes=5))
    db.timer_stop(conn, NOW)
    client.post(f"/tasks/{t}/revive")  # an instance with time on it is kept
    assert sorted(r["id"] for r in db.open_tasks(conn)) == [t, timed]


def test_reviving_a_repeat_takes_back_exactly_its_own_next_instance(client, conn):
    """The next instance a completion made, whatever was edited on it since; never another one of the repeat."""
    t = db.add_task(conn, "water plants", step="next", ground=1, recur="weekly", due_date="2026-10-22")
    second = db.complete_task(conn, t, TODAY)
    db.update_task(conn, second, recur="every 2 weeks")  # its rule edited
    db.revive_task(conn, t)
    assert db.get_task(conn, second) is None and db.get_task(conn, t)["state"] == "open"
    # A chain #1 → #2 → #3: reviving #1 brings it back, and #3 (#2's) stays.
    second = db.complete_task(conn, t, TODAY)
    third = db.complete_task(conn, second, TODAY)
    db.revive_task(conn, t)
    assert {r["id"] for r in db.open_tasks(conn)} == {t, third}
    db.revive_task(conn, second)  # and #2 takes back #3
    assert {r["id"] for r in db.open_tasks(conn)} == {t, second}
    # #2's next instance deleted for good: its id goes to the next task added, and reviving #2 takes back nothing.
    third = db.complete_task(conn, second, TODAY)
    db.delete_task(conn, third)
    unrelated = db.add_task(conn, "call mom", step="next", ground=1)
    another = db.add_task(conn, "water plants", step="next", ground=1, recur="weekly", due_date="2026-10-29")
    db.revive_task(conn, second)
    assert db.get_task(conn, unrelated) and db.get_task(conn, another)


def test_reviving_a_repeat_completed_before_spawns_were_kept(client, conn):
    """A completion with no repeat_spawns row (from before it existed): the first open untimed instance made since."""
    t = db.add_task(conn, "water plants", step="next", ground=1, recur="weekly", due_date="2026-10-22", category="Home")
    other = db.add_task(conn, "water plants", step="next", ground=1, recur="weekly", due_date="2026-10-29")  # no category
    new = db.complete_task(conn, t, TODAY)
    conn.execute("DELETE FROM repeat_spawns")
    conn.commit()
    db.revive_task(conn, t)
    assert db.get_task(conn, new) is None and db.get_task(conn, other)["state"] == "open"


def test_a_repeat_is_its_title_category_and_place_whatever_its_rule(client, conn):
    """Search, suggest, History and revive group a repeat's instances alike: rule changes don't split it, a category does."""
    a = db.add_task(conn, "stretch", step="next", ground=1, recur="daily", due_date="2026-10-22")
    b = db.complete_task(conn, a, TODAY)
    db.update_task(conn, b, recur="weekly")
    c_ = db.complete_task(conn, b, TODAY)
    other = db.add_task(conn, "stretch", step="next", ground=1, recur="daily", due_date="2026-10-22", category="Gym")
    db.complete_task(conn, other, TODAY)
    assert len(db.repeat_history(conn, db.get_task(conn, c_), NOW)) == 2
    assert sorted(t["category"] or "" for t in db.search(conn, "stretch")["done"]) == ["", "Gym"]
    done = [r for kind, r in db.suggest(conn, "stretch") if kind == "task" and r["state"] == "done"]
    assert sorted(r["title"] for r in done) == ["Gym: stretch", "stretch"]


def test_leaving_h0_unlinks_the_area(client, conn):
    area = db.add_horizon(conn, "area", "Home")
    t = db.add_task(conn, "fix gate", step="next", ground=1)
    db.link_task(conn, t, area)
    db.update_task(conn, t, project_id=db.add_project(conn, "Garden"))
    db.update_task(conn, t, project_id=None, ground=1)
    assert not conn.execute("SELECT 1 FROM task_areas WHERE task_id = ?", (t,)).fetchone()


def test_a_new_someday_task_drops_a_date_already_come(client, conn):
    """Its date is its tickler: one already come would put it back in the Inbox at once (a repeat's first date, ^today)."""
    for title in ("stretch *weekly", "learn Greek ^today"):
        client.post("/someday/add", data={"title": title})
    assert db.inbox_list(conn, TODAY) == []
    assert {t["title"]: t["due_date"] for t in db.tasks_with_step(conn, "someday")} == {"stretch": None, "learn Greek": None}
    future = db.add_task(conn, "sail", ground=1, step="someday", due_date="2026-11-01", today=TODAY)
    assert db.get_task(conn, future)["due_date"] == "2026-11-01"  # a later one is kept


def test_closed_and_missing_tasks_are_left_alone(client, conn):
    t = db.add_task(conn, "x")
    db.complete_task(conn, t, TODAY)
    db.abandon_task(conn, t)
    assert db.get_task(conn, t)["state"] == "done"  # done stays done
    db.update_task(conn, 999, category="Ghost")
    assert not conn.execute("SELECT 1 FROM task_categories").fetchone()


def test_a_transaction_takes_the_write_lock_before_reading(client, conn):
    """What a transaction reads before its first write can't change under it; and it all rolls back together."""
    other = db.connect(app.config["DB_PATH"])
    other.execute("PRAGMA busy_timeout = 0")
    with db.transaction(conn):
        conn.execute("SELECT count(*) FROM tasks").fetchone()
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            other.execute("INSERT INTO tasks (title) VALUES ('sneaked in')")
    other.rollback()
    with pytest.raises(ZeroDivisionError):
        with db.transaction(conn):
            db.add_task(conn, "outer")
            with db.transaction(conn):
                db.add_task(conn, "inner")
                1 / 0
    assert db.open_tasks(conn) == []
    other.close()


def test_an_old_database_missing_a_column_fails_at_connect(tmp_path):
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE tasks (id INTEGER PRIMARY KEY, title TEXT NOT NULL)")
    old.close()
    with pytest.raises(RuntimeError, match=r"tasks\.notes.*tasks\.state"):
        db.connect(str(path))


def test_edit_and_delete_time_entries(client, conn):
    t = db.add_task(conn, "x", step="next", ground=1)
    eid = db.timer_start(conn, t, NOW - timedelta(hours=2, seconds=-17))
    db.timer_stop(conn, NOW - timedelta(hours=1, seconds=-5))
    before = dict(db.get_entry(conn, eid))
    start, end = (local_input(before[k]) for k in ("start_time", "end_time"))
    client.post(f"/timer/{eid}", data={"start": start, "end": end})
    assert dict(db.get_entry(conn, eid)) == before  # an unchanged save keeps the seconds
    for bad in ({"start": start, "end": local_input(iso(NOW - timedelta(hours=3)))},  # end before start
                {"start": local_input(iso(NOW + timedelta(hours=1))), "end": end},   # in the future
                {"start": "nonsense", "end": end}):
        r = client.post(f"/timer/{eid}", data=bad, follow_redirects=True)
        assert r.status_code == 200 and dict(db.get_entry(conn, eid)) == before, bad
    new_start = local_input(iso(NOW - timedelta(hours=4)))
    client.post(f"/timer/{eid}", data={"start": new_start, "end": end})
    assert local_input(db.get_entry(conn, eid)["start_time"]) == new_start
    running = db.timer_start(conn, t, NOW - timedelta(minutes=5))
    client.post(f"/timer/{running}", data={"start": local_input(iso(NOW - timedelta(minutes=5))),
                                           "end": local_input(iso(NOW - timedelta(minutes=1)))})
    assert db.timer_running(conn) is None  # an end time stops it
    client.post(f"/timer/{eid}/delete")
    assert db.get_entry(conn, eid) is None
    assert client.post("/timer/999", data={}).status_code == 404


def test_task_page_edits_its_own_time_entries(client, conn):
    t, other = (db.add_task(conn, n, step="next", ground=1) for n in ("x", "y"))
    old = db.timer_start(conn, t, NOW - timedelta(hours=3))
    db.timer_stop(conn, NOW - timedelta(hours=2))
    db.timer_start(conn, other, NOW - timedelta(hours=2))
    new = db.timer_start(conn, t, NOW - timedelta(hours=1))  # running, so listed first
    page = client.get(f"/tasks/{t}?embed=overlay").get_data(as_text=True)
    forms = re.findall(r'<form method="post" action="/timer/(\d+)" class="entry', page)
    assert forms == [str(new), str(old)]  # only its own, the running one first
    assert 'class="entry-task"' not in page and "Start this task again" not in page  # every row is this task's
    assert f'formaction="/timer/{old}/delete"' in page
    here = f"/tasks/{t}?embed=overlay"
    new_start = local_input(iso(NOW - timedelta(hours=4)))
    r = client.post(f"/timer/{old}", data={"start": new_start, "end": local_input(db.get_entry(conn, old)["end_time"])},
                    headers={"Referer": here})
    assert r.location.endswith(here) and local_input(db.get_entry(conn, old)["start_time"]) == new_start
    assert client.post(f"/timer/{old}/delete", headers={"Referer": here}).location.endswith(here)
    assert db.get_entry(conn, old) is None
    db.delete_entry(conn, new)
    assert "Time entries" not in client.get(f"/tasks/{t}?embed=overlay").get_data(as_text=True)  # none: no heading
    r = db.add_task(conn, "journal", step="next", ground=1, recur="every day", due_date="2026-10-21")
    past = db.timer_start(conn, r, NOW - timedelta(days=1))
    db.timer_stop(conn, NOW - timedelta(days=1, minutes=-20))
    client.post(f"/tasks/{r}/complete")
    nxt = next(x["id"] for x in db.open_tasks(conn) if x["title"] == "journal")
    page = client.get(f"/tasks/{nxt}?embed=overlay").get_data(as_text=True)
    own, fold = page.split('<details class="series-entries">')
    assert "Time entries" in own and f'action="/timer/{past}"' in fold  # its past instances' entries, folded
    assert "Other instances' entries · 1<" in fold and "Latest" not in fold
    now_ = db.timer_start(conn, nxt, NOW - timedelta(minutes=5))
    page = client.get(f"/tasks/{r}?embed=overlay").get_data(as_text=True)  # a done instance's page
    own, fold = page.split('<details class="series-entries">')
    assert f'action="/timer/{past}"' in own and f'action="/timer/{now_}"' in fold  # the open instance's too
    db.timer_stop(conn, NOW)
    for i in range(SERIES_ENTRIES):  # more than the fold lists: it says so
        db.timer_start(conn, nxt, NOW - timedelta(days=30, minutes=-i))
        db.timer_stop(conn, NOW - timedelta(days=30, minutes=-i - 0.5))
    fold = client.get(f"/tasks/{r}?embed=overlay").get_data(as_text=True).split('<details class="series-entries">')[1]
    assert f"· {SERIES_ENTRIES}+<" in fold and f"Latest {SERIES_ENTRIES}<" in fold
    assert fold.count('class="entry') == SERIES_ENTRIES


def test_time_totals_on_task_project_and_timer_pages(client, conn):
    pid = db.add_project(conn, "Kitchen")
    a = db.add_task(conn, "measure", step="next", project_id=pid)
    b = db.add_task(conn, "tile", step="later", project_id=pid)
    h0 = db.add_task(conn, "stretch", step="next", ground=1)
    db.timer_start(conn, h0, NOW - timedelta(days=30))  # last month: not this week
    db.timer_stop(conn, NOW - timedelta(days=30) + timedelta(minutes=5))
    db.timer_start(conn, a, NOW - timedelta(minutes=90))
    db.timer_start(conn, b, NOW - timedelta(minutes=30))  # stops a after 60 min
    db.complete_task(conn, a, TODAY, NOW)  # done tasks still count toward the project
    db.timer_start(conn, h0, NOW - timedelta(minutes=10))  # stops b after 20 min
    assert "1h 00m" in client.get(f"/tasks/{a}?embed=overlay").get_data(as_text=True)
    assert "1h 20m" in client.get(f"/projects/{pid}?embed=overlay").get_data(as_text=True)
    page = client.get("/timer").get_data(as_text=True)
    assert "Kitchen" in page and "1h 20m" in page and "H0 · ground level" in page and "0h 10m" in page
    assert db.week_totals(conn, NOW - timedelta(days=1), NOW) == [("Kitchen", 4800), ("H0 · ground level", 600)]  # by project


def test_task_page_timer_sits_on_the_title_line(client, conn):
    """▶ and the time spent sit on the title line, with the other icons."""
    pid = db.add_project(conn, "Kitchen")
    t = db.add_task(conn, "measure", step="next", project_id=pid)
    h0 = db.add_task(conn, "stretch", ground=1)
    db.timer_start(conn, t, NOW - timedelta(minutes=90))
    db.timer_stop(conn, NOW - timedelta(minutes=30))
    line = lambda tid: (lambda p: p[p.index('class="title-line"'):p.index('<textarea')])(client.get(f"/tasks/{tid}?embed=overlay").get_data(as_text=True))
    for tid in (t, h0):
        assert 'class="task-timer"' in line(tid) and "Start the timer" in line(tid)
    assert "1h 00m" in line(t)
    client.post(f"/tasks/{t}/start")
    assert "Stop the timer" in line(t) and 'data-seconds="3600"' in line(t)
    db.complete_task(conn, t, TODAY, NOW)
    assert "1h 00m" in line(t) and "Start the timer" not in line(t)  # done: time shown, no ▶


def test_every_record_opens_only_in_a_frame(client, conn):
    """No record has a page of its own: /tasks/<id> goes to the task's list with ?task=<id> (a step: over its project,
    ?project=<id>&task=<id>), /projects/<id> to its list, /horizons/<id> to its card, /reference/<id> to Reference.
    Their overlays frame ?embed=overlay, the whole page, which names its parent for Ctrl+↑ (<link rel="up">)."""
    seed(conn)
    home = lambda path: client.get(path).location
    assert home("/tasks/2") == "/projects?project=1&task=2"  # a project's step: over its project
    assert home("/tasks/7") == "/next?task=7"  # H0 next action
    assert home("/tasks/1") == "/inbox?task=1"
    waiting = conn.execute("SELECT id FROM tasks WHERE ground AND step = 'waiting' AND state = 'open'").fetchone()[0]
    someday = conn.execute("SELECT id FROM tasks WHERE step = 'someday' AND state = 'open'").fetchone()[0]
    done = db.add_task(conn, "posted it", ground=1, step="next")
    db.complete_task(conn, done, TODAY, NOW)
    assert (home(f"/tasks/{waiting}"), home(f"/tasks/{someday}"), home(f"/tasks/{done}")) \
        == (f"/waiting?task={waiting}", f"/someday?task={someday}", f"/done?task={done}")
    closed = db.closed_projects(conn, "done")[0]["id"]
    assert home("/projects/1") == "/projects?project=1"
    assert home(f"/projects/{closed}") == f"/done?project={closed}"
    gid = db.add_horizon(conn, "goal", "Run a marathon")
    rid = db.add_reference(conn, "Wifi")
    assert home(f"/horizons/{gid}") == f"/horizons?level=goal&horizon={gid}"
    assert home(f"/reference/{rid}") == f"/reference?reference={rid}"
    assert client.post("/reference/add", data={"title": "Bike"}).location.startswith("/reference/")  # then over Reference
    page = client.get("/projects?project=1&task=2").get_data(as_text=True)  # stacked: the step over its project
    assert page.index('src="/projects/1?embed=overlay"') < page.index('src="/tasks/2?embed=overlay"')
    assert '<dialog class="overlay"' not in client.get("/next").get_data(as_text=True)
    up = lambda path: re.search(r'<link rel="up" href="([^"]*)">', client.get(path + "?embed=overlay").get_data(as_text=True))[1]
    assert (up("/tasks/2"), up("/tasks/7"), up("/projects/1"), up(f"/projects/{closed}")) \
        == ("/projects/1", "/next", "/projects", "/done")
    assert (up(f"/horizons/{gid}"), up(f"/reference/{rid}")) == ("/horizons?level=goal", "/reference")
    task = client.get("/tasks/2?embed=overlay").get_data(as_text=True)  # "buy tiles", not running
    assert 'class="embed"' in task and "<base" not in task  # its forms and links stay in the frame
    assert 'name="project_id"' in task and "Start the timer" in task and 'class="overlay"' not in task
    tid = db.add_task(conn, "ring Bob")
    assert client.post(f"/tasks/{tid}?embed=overlay", data={"recur": "weekly"}).location.endswith(f"/tasks/{tid}?embed=overlay")
    # A project's own forms stay in its frame (back to it); deleting it closes the overlay, as a task's does.
    pid = db.add_project(conn, "Empty")
    db.close_project(conn, pid, "abandoned")
    conn.commit()
    assert re.search(r'formaction="/projects/\d+/delete" data-close', client.get(f"/projects/{pid}?embed=overlay").get_data(as_text=True))
    frame = f"http://localhost/projects/{pid}?embed=overlay"
    assert client.post("/capture", data={"project_id": str(pid), "title": "x"}, headers={"Referer": frame}).location == frame


def test_filing_a_task_to_reference_from_its_page(client, conn):
    """The task page's File to has Reference: the task becomes an item, shown in the task's frame. Add lines don't."""
    tid = db.add_task(conn, "wifi code", notes="abc123")
    assert '<option value="reference">' in client.get(f"/tasks/{tid}?embed=overlay").get_data(as_text=True)
    assert "File to" in client.get(f"/tasks/{tid}?embed=overlay").get_data(as_text=True)
    assert '<option value="reference">' not in client.get("/calendar").get_data(as_text=True).split('name="project_id"')[1].split("</select>")[0]
    r = client.post(f"/tasks/{tid}?embed=overlay", data={"project_id": "reference"})
    item = [x for x in db.references(conn) if x["title"] == "wifi code"][0]
    assert item["notes"] == "abc123" and db.get_task(conn, tid) is None
    assert r.location == f"/reference/{item['id']}?embed=overlay"


def test_task_to_project(client, conn):
    """⤴ on an open task's page makes it a blank project titled with its label (`Category: title`), its notes and
    Horizons link kept; the task goes (abandoned if it has time, so the time stays) and the frame shows the project."""
    area = db.add_horizon(conn, "area", "Home")
    t = db.add_task(conn, "fix shed", notes="roof leaks", category="diy")
    page = client.get(f"/tasks/{t}?embed=overlay").get_data(as_text=True)
    assert f'formaction="/tasks/{t}/to-project?embed=overlay"' in page  # the frame shows the project as an overlay
    r = client.post(f"/tasks/{t}/to-project?embed=overlay")
    p = [x for x in db.open_projects(conn) if x["title"] == "Diy: fix shed"][0]
    assert (p["notes"], db.get_task(conn, t)) == ("roof leaks", None)
    assert r.location == f"/projects/{p['id']}?embed=overlay"
    assert db.open_projects(conn)[0]["id"] == p["id"]  # on top
    assert db.project_tasks(conn, p["id"]) == []  # blank
    h0 = db.add_task(conn, "paint fence", step="next", ground=1)
    db.link_task(conn, h0, area)
    db.timer_start(conn, h0, NOW - timedelta(hours=1))
    db.timer_stop(conn, NOW)
    client.post(f"/tasks/{h0}/to-project")
    q = [x for x in db.open_projects(conn) if x["title"] == "paint fence"][0]
    assert db.get_task(conn, h0)["state"] == "abandoned" and round(db.task_seconds(conn, h0, NOW)) == 3600
    assert conn.execute("SELECT horizon_id FROM project_horizons WHERE project_id = ?", (q["id"],)).fetchone()[0] == area
    assert client.post(f"/tasks/{h0}/to-project").status_code == 400  # an open task only
    assert "to-project" not in client.get(f"/tasks/{h0}?embed=overlay").get_data(as_text=True)


def test_reference_item_back_to_the_inbox(client, conn):
    """↩ on an item (its row, on Reference and Search, and its page) undoes filing a task to Reference: an inbox task with the title, the
    label's category and the notes, on top of the Inbox; the item goes. From its page, the frame shows the task."""
    tid = db.add_task(conn, "grade hw", category="discrete math", notes="ch. 3")
    client.post(f"/tasks/{tid}?embed=overlay", data={"project_id": "reference"})
    item = [x for x in db.references(conn) if x["title"] == "Discrete Math: grade hw"][0]["id"]
    assert f'action="/reference/{item}/to-inbox"' in client.get("/reference").get_data(as_text=True)
    assert f'action="/reference/{item}/to-inbox"' in client.get("/search?q=grade").get_data(as_text=True)  # same row
    page = client.get(f"/reference/{item}?embed=overlay").get_data(as_text=True)
    assert f'formaction="/reference/{item}/to-inbox?embed=overlay"' in page
    r = client.post(f"/reference/{item}/to-inbox?embed=overlay")
    t = db.inbox_list(conn, TODAY)[0]
    assert (t["title"], t["category"], t["notes"], t["inbox"]) == ("grade hw", "Discrete Math", "ch. 3", 1)
    assert r.location == f"/tasks/{t['id']}?embed=overlay" and db.get_reference(conn, item) is None
    plain = db.add_reference(conn, "router password", notes="hunter2")
    r = client.post(f"/reference/{plain}/to-inbox", headers={"Referer": "/reference"})
    assert r.location.endswith("/reference") and db.get_reference(conn, plain) is None
    t = db.inbox_list(conn, TODAY)[0]
    assert (t["title"], t["category"], t["notes"]) == ("router password", None, "hunter2")
    assert client.post(f"/reference/{plain}/to-inbox").status_code == 404


def test_new_project_from_task_form(client, conn):
    tid = db.add_task(conn, "ring Bob")
    r = client.post(f"/tasks/{tid}", data={"project_id": "__new__", "new_project": " Garden ", "step": "next"})
    assert r.status_code in (200, 302)
    t = db.get_task(conn, tid)
    p = conn.execute("SELECT * FROM projects WHERE title = 'Garden'").fetchone()
    assert p and p["state"] == "open"
    assert t["project_id"] == p["id"] and not t["ground"] and t["step"] == "next"
    assert b'name="new_project"' in client.get(f"/tasks/{tid}?embed=overlay").data


def test_new_option_without_a_name_picks_nothing(client, conn):
    """The pickers' "＋ New…" option only reveals the name box; picked with the box left empty, it's no choice."""
    tid = db.add_task(conn, "ring Bob")
    html = client.get(f"/tasks/{tid}?embed=overlay").data.decode()
    assert html.count('value="__new__"') == 1
    client.post(f"/tasks/{tid}", data={"project_id": "__new__", "new_project": ""})
    t = db.get_task(conn, tid)
    assert t["project_id"] is None and not t["ground"]
    assert not conn.execute("SELECT 1 FROM projects WHERE title = '__new__'").fetchone()


def test_project_cards_are_plain(client, conn):
    """A project card is its title (⚠ when stalled): no progress fill, step count or idle fade."""
    pid = db.add_project(conn, "Garden")
    db.complete_task(conn, db.add_task(conn, "buy seeds", step="later", project_id=pid), TODAY)
    html = client.get("/projects").data.decode()
    row = re.search(r'<li class="task[^"]*" data-id="%d"(?:(?!</li>).)*' % pid, html, re.S).group(0)
    assert "⚠ Garden" in row and "--done" not in row and "open</span>" not in row and "idle" not in row

def test_project_lists_carry_each_projects_open_steps(client, conn):
    """The Projects tab's rows fold out their open steps, each linking to its task page; no add line."""
    pid = db.add_project(conn, "Garden")
    dig = db.add_task(conn, "dig", step="next", project_id=pid)
    db.complete_task(conn, db.add_task(conn, "buy seeds", step="later", project_id=pid), TODAY)
    conn.commit()
    html = client.get("/projects").data.decode()
    steps = re.search(r'<ul class="steps">(.*?)</ul>', html, re.S).group(1)
    assert f'href="/tasks/{dig}"' in steps and "dig" in steps
    assert "<form" not in steps and "buy seeds" not in steps
    assert 'class="peek"' in html and 'aria-expanded="false"' in html
    # In the project page's order: next actions first, marked, though the later step was added on top.
    db.add_task(conn, "plan beds", step="later", project_id=pid)
    conn.commit()
    steps = re.search(r'<ul class="steps">(.*?)</ul>', client.get("/projects").data.decode(), re.S).group(1)
    assert re.search(r'<li class="next"[^>]*>(<span class="grip".*?</span>)?<a [^>]*>dig</a>.*<li[^>]*>(<span class="grip".*?</span>)?<a [^>]*>plan beds</a>', steps, re.S)


def test_timer_week_totals_have_bars(client, conn):
    for title, hours in (("dig", 2), ("rake", 1)):
        db.timer_start(conn, db.add_task(conn, title, step="next", project_id=db.add_project(conn, title)),
                       NOW - timedelta(hours=hours))
        db.timer_stop(conn, NOW - timedelta(hours=hours) + timedelta(minutes=30 * hours))
    conn.commit()
    html = client.get("/timer").data.decode()
    widths = [int(w) for w in re.findall(r'<span class="bar"><i style="width:\s*(\d+)%', html)]
    assert widths and widths[0] == 100 and min(widths) < 100, widths


def test_timer_today_tally_beside_week(client, conn):
    """Today counts only entries started since local midnight; This week counts both."""
    for title, start in (("dig", NOW - timedelta(hours=1)), ("rake", NOW - timedelta(days=1))):
        db.timer_start(conn, db.add_task(conn, title, step="next", project_id=db.add_project(conn, title)), start)
        db.timer_stop(conn, start + timedelta(minutes=30))
    conn.commit()
    html = client.get("/timer").data.decode()
    today_col = re.search(r'<section class="tally">\s*<h2>Today\s*<b>0h 30m</b></h2>(.*?)</section>', html, re.S).group(1)
    week_col = re.search(r'<section class="tally">\s*<h2>This week\s*<b>1h 00m</b></h2>(.*?)</section>', html, re.S).group(1)
    assert "dig" in today_col and "rake" not in today_col
    assert "dig" in week_col and "rake" in week_col
    assert "<table" not in today_col + week_col  # bars, not a table


def test_project_page_times_each_step(client, conn):
    """A project page tallies time like the Timer page: the total, then one bar per step, longest first,
    done steps included; untimed steps aren't listed. Each label opens its task."""
    pid = db.add_project(conn, "Kitchen")
    for title, mins in (("measure", 30), ("order", 90), ("idle", 0)):
        t = db.add_task(conn, title, step="later", project_id=pid)
        if mins:
            db.timer_start(conn, t, NOW - timedelta(minutes=mins))
            db.timer_stop(conn, NOW)
    done = db.add_task(conn, "sketch", step="later", project_id=pid)
    db.timer_start(conn, done, NOW - timedelta(minutes=60))
    db.timer_stop(conn, NOW)
    db.complete_task(conn, done, TODAY, NOW)
    html = client.get(f"/projects/{pid}?embed=overlay").data.decode()
    # Folded: only the total shows until its "Show split" is clicked.
    tally = re.search(r'<details class="tally wide">\s*<summary><h2>Time\s*<b>3h 00m</b>.*?</summary>(.*?)</details>', html, re.S).group(1)
    assert re.findall(r'class="who"[^>]*>([^<]+)<', tally) == ["order", "sketch", "measure"]
    assert re.findall(r'width:\s*(\d+)%', tally) == ["100", "67", "33"]
    assert f'href="/tasks/{done}"' in tally and "idle" not in tally
    assert "spent" not in html  # the total lives in the tally now
    empty = db.add_project(conn, "Untimed")
    assert 'class="tally"' not in client.get(f"/projects/{empty}?embed=overlay").data.decode()


# --- natural-language dates --------------------------------------------------

@pytest.mark.parametrize("text,expected", [  # TODAY is Thursday 2026-10-22
    ("tomorrow", date(2026, 10, 23)), ("Today", TODAY), ("yesterday", date(2026, 10, 21)),
    ("saturday", date(2026, 10, 24)), ("sat", date(2026, 10, 24)), ("next saturday", date(2026, 10, 24)),
    ("thursday", date(2026, 10, 29)),  # same weekday means next week
    ("monday", date(2026, 10, 26)), ("next week", date(2026, 10, 26)), ("next month", date(2026, 11, 22)),
    ("in 3 days", date(2026, 10, 25)), ("in 2 weeks", date(2026, 11, 5)), ("in 1 month", date(2026, 11, 22)),
    ("oct 30", date(2026, 10, 30)), ("30 Oct", date(2026, 10, 30)), ("jan 5", date(2027, 1, 5)),
    ("jan 5 2028", date(2028, 1, 5)), ("2026-12-01", date(2026, 12, 1)),
    ("04-15-2027", date(2027, 4, 15)), ("4/15/2027", date(2027, 4, 15)), ("4/15/27", date(2027, 4, 15)),
    ("12/25", date(2026, 12, 25)), ("1-5", date(2027, 1, 5)),  # month first; no year means the next one
    ("feb 30", None), ("2/30", None), ("13-01-2027", None), ("blah", None), ("", None),
    *((text, None) for text in OUT_OF_RANGE),
])
def test_natural_dates(text, expected):
    assert dates.parse(text, TODAY) == expected


def test_task_form_accepts_words_for_due_date(client, conn):
    pid = db.add_project(conn, "P")
    tid = db.add_task(conn, "call", step="next", project_id=pid)
    client.post(f"/tasks/{tid}", data={"title": "call", "due_date": "saturday"})
    assert db.get_task(conn, tid)["due_date"] == "2026-10-24"
    client.post(f"/tasks/{tid}", data={"title": "call", "due_date": "gibberish"})  # keeps the old date
    assert db.get_task(conn, tid)["due_date"] == "2026-10-24"
    client.post(f"/tasks/{tid}", data={"due_date": "gibberish", "recur": "weekly"})  # with a repeat too
    assert db.get_task(conn, tid)["due_date"] == "2026-10-24"
    client.post(f"/tasks/{tid}", data={"recur": "weekly"})  # no Due box posted: its date stays
    assert db.get_task(conn, tid)["due_date"] == "2026-10-24"
    client.post(f"/tasks/{tid}", data={"due_date": "", "recur": "weekly"})  # cleared: a repeat needs one
    assert db.get_task(conn, tid)["due_date"] == "2026-10-22"


def test_background_save_answers_how_it_read_the_boxes(client, conn):
    """So the page replaces "3pm" or "today", which would read differently if posted again later."""
    tid = db.add_task(conn, "call", ground=1, step="next")
    saved = lambda **form: client.post(f"/tasks/{tid}", data=form, headers=FETCH).get_json()["saved"]
    remind = local(db.iso(NOW + timedelta(hours=2))).strftime("%Y-%m-%d %H:%M")
    assert saved(due_date="saturday", remind_at="in 2 hours") == {"due_date": "2026-10-24", "remind_at": remind}
    assert saved(due_date="gibberish", remind_at="gibberish") == {}  # unreadable: left in the box to fix
    assert saved(due_date="", remind_at="") == {"due_date": "", "remind_at": ""}


def test_due_date_box_has_a_calendar_picker(client, conn):
    pid = db.add_project(conn, "P")
    tid = db.add_task(conn, "call", step="next", project_id=pid)
    html = client.get(f"/tasks/{tid}?embed=overlay").get_data(as_text=True)
    assert 'name="due_date"' in html and 'class="pick"' in html and 'type="date" class="picker"' in html


def test_next_tab_lists_the_undated_next_actions(client, conn):
    pid, sid = db.add_project(conn, "P"), db.add_project(conn, "S")
    db.add_task(conn, "undated", step="next", project_id=pid)
    db.add_task(conn, "weekly far", step="next", recur="weekly", due_date="2026-11-30", project_id=db.add_project(conn, "Q"))
    db.add_task(conn, "overdue one", step="next", due_date="2026-10-20", project_id=db.add_project(conn, "R"))
    db.add_task(conn, "waiting step", step="waiting", project_id=sid)  # Waiting's
    db.add_task(conn, "another project's", step="next", project_id=sid)  # every open project's next actions
    db.add_task(conn, "ground", step="next", ground=1)  # H0: a next action with no project
    db.add_task(conn, "ground soon", step="next", ground=1, due_date="2026-10-22")
    html = client.get("/next").get_data(as_text=True)
    assert "waiting step" not in html and ">undated<" in html and ">another project&#39;s<" in html
    assert not any(t in html for t in ("ground soon", "overdue one", "weekly far"))  # dated: the calendar's
    assert ">ground<" in html and 'title="Ground level' in html  # H0's tag where a project's would be
    counts = db.counts(conn, TODAY)
    assert (counts["agenda"], counts["overdue"]) == (2, 1)  # due today or overdue: not undated, not a far repeat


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


@pytest.mark.parametrize("page, file_to, step", [("/inbox", "", None), ("/next", "h0", "next"),
                                                 ("/waiting", "h0", "waiting"), ("/someday", "h0", "someday")])
def test_every_task_lists_add_line_files_to_its_own_list(client, conn, page, file_to, step):
    """The task lists' one line has the task page's File to and Step, preset to the page's own list: what's added there
    lands on it, and any other pick files it there instead (the inbox when blank)."""
    html = client.get(page).get_data(as_text=True)
    line = html.split('<form method="post" action="/capture" class="add capture">')[1].split("</form>")[0]
    assert preset(line) == ({"project_id": file_to, "step": step} if step else {"project_id": file_to})
    assert 'value="reference"' not in line  # Reference has its own add line
    r = client.post("/capture", data={"title": "here", **preset(line)}, headers={"Referer": f"http://localhost{page}"})
    assert r.headers["Location"] == f"http://localhost{page}"  # stays where it was added
    shown = client.get(page).get_data(as_text=True)
    assert ">here<" in shown and "Added to" not in shown  # on this list, so nothing to say
    t = conn.execute("SELECT * FROM tasks WHERE title = 'here'").fetchone()
    assert (t["step"], t["ground"], t["project_id"]) == (step, int(bool(step)), None)
    client.post("/capture", data={"title": "loose", "project_id": ""}, headers={"Referer": f"http://localhost{page}"})
    assert db.inbox_tasks(conn)[0]["title"] == "loose"
    # Out of sight on the other lists, so they say where it went; the Inbox shows it.
    assert ("Added to the inbox: loose" in client.get(page).get_data(as_text=True)) == (page != "/inbox")


def test_default_db_path_sits_next_to_the_code(monkeypatch):
    import importlib
    monkeypatch.delenv("GTD_DB", raising=False)
    try:
        assert importlib.reload(db).DB_PATH == os.path.join(os.path.dirname(os.path.abspath(db.__file__)), "gtd.db")
        monkeypatch.setenv("GTD_DB", "/var/lib/apps/gtd/gtd.db")
        assert importlib.reload(db).DB_PATH == "/var/lib/apps/gtd/gtd.db"
    finally:
        monkeypatch.undo()
        importlib.reload(db)


def test_connect_uses_wal_and_waits_for_locks(tmp_path):
    c = db.connect(str(tmp_path / "w.db"))
    assert c.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert c.execute("PRAGMA busy_timeout").fetchone()[0] == 5000


def test_reorder_project_tasks(client, conn):
    ids = seed(conn)
    titles = lambda: [t["title"] for t in db.project_tasks(conn, ids["active"])]
    assert titles() == ["buy tiles", "quote from Bob", "lay tiles"]  # never dragged: newest first
    r = client.post(f"/projects/{ids['active']}/order", data={"ids": "2,3,4"}, headers={"X-Requested-With": "fetch"})
    assert r.status_code == 204
    assert titles() == ["buy tiles", "lay tiles", "quote from Bob"]
    assert db.get_task(conn, 2)["step"] == "next"  # order only, statuses untouched
    db.add_task(conn, "grout", step="later", project_id=ids["active"])
    assert titles()[1] == "grout"  # new steps go to the top, under the next action
    # Ids from another project are ignored.
    before = db.get_task(conn, 8)["position"]
    client.post(f"/projects/{ids['active']}/order", data={"ids": "8,5,4,3,2"})
    assert titles() == ["buy tiles", "grout", "quote from Bob", "lay tiles"] and db.get_task(conn, 8)["position"] == before


def test_becoming_next_moves_a_step_to_the_top(client, conn):
    pid = db.add_project(conn, "P")
    a, b, c, d = (db.add_task(conn, t, step="later", project_id=pid) for t in "abcd")
    titles = lambda: [t["title"] for t in db.project_tasks(conn, pid)]
    db.reorder_project(conn, pid, [a, b, c, d])
    client.post(f"/tasks/{c}/make-next")
    assert titles() == ["c", "a", "b", "d"]  # the rest shift down in order, not swapped
    client.post(f"/tasks/{d}", data={"title": "d", "step": "next", "project_id": pid})  # the task page's step picker
    assert titles() == ["d", "c", "a", "b"]
    db.add_task(conn, "e", step="next", project_id=pid)
    assert titles()[0] == "e"
    e = db.project_tasks(conn, pid)[0]["id"]
    db.reorder_project(conn, pid, [b, a, e, c, d])
    assert titles() == ["e", "c", "d", "b", "a"]  # next actions show first even if dragged down, then the rest
    db.reorder_project(conn, pid, [c, e, d, b, a])
    assert titles() == ["c", "e", "d", "b", "a"]  # next actions keep their dragged order among themselves
    db.update_task(conn, a, title="a!")  # saving without touching the step keeps the dragged order
    db.update_task(conn, e, step="next")  # already next: nothing renumbered
    assert titles() == ["c", "e", "d", "b", "a!"]


def test_project_next_actions_are_pinned_on_top(client, conn):
    ids = seed(conn)
    more = db.add_task(conn, "order grout", step="next", project_id=ids["active"])
    page = client.get(f"/projects/{ids['active']}?embed=overlay").get_data(as_text=True)
    rows = re.findall(r'<li class="task[^"]*" data-id="(\d+)"( data-pinned)?>\s*<span class="grip" title="([^"]*)"', page)
    pinned, other = (" data-pinned", "Drag to reorder next actions"), ("", "Drag to reorder")
    assert rows[:2] == [(str(more), *pinned), ("2", *pinned)] and sorted(rows[2:]) == [("3", *other), ("4", *other)]


def test_done_page_lists_finished_tasks_and_projects(client, conn):
    seed(conn)
    page = client.get("/done").get_data(as_text=True)
    assert "old tiles" in page and "Done proj" in page
    page = page.split("<main>")[1]  # not the capture dialog's File to
    finished = page.split("<h2>Abandoned")[0]
    assert "buy tiles" not in page and "Kitchen" not in finished.split("Projects")[-1]
    assert "dropped idea" in page.split("<h2>Abandoned")[1]
    assert 'href="/done"' in client.get("/next").get_data(as_text=True)
    # Only the last 7 days (local), done ones in Today and Past week; a repeat's done instances once, the latest.
    stamp = lambda id, at, table="tasks": conn.execute(f"UPDATE {table} SET completed_at = ? WHERE id = ?", (at, id))
    week, old = (db.add_task(conn, t, step="next", ground=1) for t in ("swept porch", "ancient chore"))
    for t in (week, old):
        db.complete_task(conn, t, TODAY)
    stamp(week, "2026-10-16 12:00:00")  # 6 days back: still in
    stamp(old, "2026-10-14 12:00:00")
    old_proj = db.add_project(conn, "Old proj")
    db.close_project(conn, old_proj, "done")
    stamp(old_proj, "2026-10-01 12:00:00", "projects")
    dropped = db.add_task(conn, "old dropped", step="next", ground=1)
    db.abandon_task(conn, dropped)
    stamp(dropped, "2026-10-01 12:00:00")
    plants = db.add_task(conn, "water plants", step="next", ground=1, recur="daily", due_date="2026-10-21")
    db.complete_task(conn, plants, TODAY)
    db.complete_task(conn, conn.execute("SELECT id FROM tasks WHERE title = 'water plants' AND state = 'open'")
                     .fetchone()[0], TODAY)
    conn.commit()
    page = client.get("/done").get_data(as_text=True)
    assert "ancient chore" not in page and "Old proj" not in page and "old dropped" not in page
    today_band, past = page.split('data-band="today"')[1].split('data-band="week"')
    assert "Done proj" in today_band and "old tiles" in today_band and "swept porch" in past.split("<h2>Abandoned")[0]
    assert page.count(">water plants<") == 1


def test_done_toggle_on_lists(client, conn):
    ids = seed(conn)
    older = db.add_task(conn, "older step", step="next", project_id=ids["active"])
    db.complete_task(conn, older, TODAY - timedelta(days=3))
    conn.execute("UPDATE tasks SET completed_at = '2026-10-19 09:00:00' WHERE id = ?", (older,))
    newer = db.add_task(conn, "newer step", step="next", project_id=ids["active"])
    db.complete_task(conn, newer, TODAY)
    conn.execute("UPDATE tasks SET completed_at = '2026-10-22 09:00:00' WHERE id = ?", (newer,))
    conn.commit()
    grounded = db.add_task(conn, "swept porch", step="next", ground=1)
    db.complete_task(conn, grounded, TODAY)

    def page(url):
        return client.get(url).get_data(as_text=True)

    project = f"/projects/{ids['active']}?embed=overlay"
    assert "older step" not in page(project) and "Show completed" in page(project)
    shown = page(project + "&done=1")
    assert shown.index("newer step") < shown.index("older step")  # newest completion first
    assert "old tiles" not in shown and "Hide completed" in shown
    assert f'href="{project}">Hide completed' in shown  # the toggle really hides
    assert f'href="/projects/{ids['active']}?done=1&amp;embed=overlay">Show completed' in page(project)  # in the frame
    assert 'href="/next?done=1">Show completed' in page("/next")
    assert 'href="/next?done=1">Show completed' in page("/next?task=7")  # doesn't reopen the overlay
    assert 'href="/next">Hide completed' in page("/next?done=1")
    assert "2026-10-22" in shown and "2026-10-19" in shown  # completion dates are shown
    assert "2026-10-22" in page("/done")
    assert "swept porch" in page("/next?done=1") and "swept porch" not in page("/next")
    assert "newer step" in page("/next?done=1")
    assert "Done proj" in page("/projects?done=1") and "Done proj" not in page("/projects")
    # a done row can't be ticked off again (that would re-spawn a repeating task)
    assert 'class="done"' not in page("/next?done=1").split("Completed")[-1]


def test_top_bar_is_the_same_on_every_page(client, conn):
    """Switching tabs must not move the search box or capture button around."""
    ids = seed(conn)
    conn.commit()
    bar = lambda url: re.search(r'<div class="bar">.*?</div>', client.get(url).data.decode(), re.S).group(0)
    first = bar("/inbox")
    for url in ("/next", "/projects", f"/projects?project={ids['active']}", "/waiting", "/calendar", "/timer", "/review"):
        assert bar(url) == first, url


def test_add_project_step_with_due_repeat_and_notes(client, conn):
    pid = db.add_project(conn, "Garden")
    conn.commit()
    page = client.get(f"/projects/{pid}?embed=overlay").data
    for field in (b'name="due_date"', b'name="recur"', b'name="notes"'):
        assert field in page
    client.post("/capture", data={"project_id": str(pid), "title": "water plants", "step": "next",
                                             "due_date": "tomorrow", "recur": "every 3 days", "notes": "the ferns"})
    t = conn.execute("SELECT * FROM tasks WHERE title='water plants'").fetchone()
    assert (t["project_id"], t["due_date"], t["recur"], t["notes"]) == (pid, "2026-10-23", "every 3 days", "the ferns")


def test_fuzzy_score():
    import fuzzy
    assert fuzzy.score("bt", "buy tiles") is not None          # letters in order, gaps allowed
    assert fuzzy.score("tb", "buy tiles") is None              # out of order
    assert fuzzy.score("TIL", "buy tiles") is not None         # case-insensitive
    assert fuzzy.score("tiles buy", "buy tiles") is not None   # each word on its own
    assert fuzzy.score("", "anything") is None
    # substring beats scattered letters; word start beats mid-word; shorter title wins ties
    assert fuzzy.score("til", "buy tiles") > fuzzy.score("til", "the itinerary list")
    assert fuzzy.score("ti", "tiles") > fuzzy.score("ti", "the ice")
    assert fuzzy.score("vac", "vacuum") > fuzzy.score("vac", "vacuum the whole house")


def test_search_suggest(client, conn):
    seed(conn)
    for word, url in (("vision", "/horizons?level=vision"), ("purpose", "/horizons?level=purpose")):
        assert [s["url"] for s in client.get(f"/search/suggest?q={word}").get_json() if s["kind"] == word] == [url]
        assert f'href="{url}"' in client.get(f"/search?q={word}").get_data(as_text=True)
    r = client.get("/search/suggest?q=tils").get_json()
    titles = [s["title"] for s in r]
    assert titles[:2] == ["buy tiles", "lay tiles"]           # open tasks before the done one
    assert "Discrete Math: old tiles" in titles
    by = {s["title"]: s for s in r}
    assert by["buy tiles"]["url"] == "/tasks/2" and by["buy tiles"]["kind"] == "next"
    assert by["Discrete Math: old tiles"]["kind"] == "done"
    kitchen = next(s for s in client.get("/search/suggest?q=kitchn").get_json() if s["title"] == "Kitchen")
    assert kitchen["url"].startswith("/projects/") and kitchen["kind"] == "project"
    assert client.get("/search/suggest?q=").get_json() == []
    assert client.get("/search/suggest?q=zzzz").get_json() == []
    assert len(client.get("/search/suggest?q=e").get_json()) <= 10


def test_suggest_puts_a_done_substring_match_above_open_scattered_ones(client, conn):
    """Open titles with t-i-m-e-r scattered in them mustn't crowd out a done task that says "timer"."""
    for i in range(12):
        db.add_task(conn, f"make third midterm {i}")
    t = db.add_task(conn, "move the timer arrow")
    db.complete_task(conn, t, date(2026, 10, 22))
    for i in range(250):  # older done tasks than the cap used to reach
        db.complete_task(conn, db.add_task(conn, f"filler {i}"), date(2026, 10, 22))
    conn.execute("UPDATE tasks SET completed_at = '2020-01-01 00:00:00' WHERE id = ?", (t,))
    conn.commit()
    titles = [s["title"] for s in client.get("/search/suggest?q=timer").get_json()]
    assert titles[0] == "move the timer arrow"


def test_add_a_next_action_on_the_calendar(client, conn):
    garden, busy = db.add_project(conn, "Garden"), db.add_project(conn, "Busy")
    db.add_task(conn, "first", step="next", project_id=busy)
    conn.commit()
    for title, project in (("dig", str(garden)), ("second", str(busy)), ("loose", ""), ("sweep", "h0"), ("  ", "h0")):
        r = client.post("/capture", data={"step": "next", "title": title, "project_id": project, "due_date": "2026-10-30"}, follow_redirects=True)
        assert (b"Added to the inbox" in r.data) == (title == "loose")
    assert conn.execute("SELECT COUNT(*) FROM tasks WHERE trim(title) = ''").fetchone()[0] == 0  # blank: nothing added
    status = {t["title"]: t for t in conn.execute("SELECT * FROM tasks").fetchall()}
    assert status["dig"]["step"] == "next"
    assert status["second"]["step"] == "next"  # a next action, beside Busy's other
    assert status["first"]["step"] == "next"
    assert status["loose"]["project_id"] is None and not status["loose"]["ground"]  # an inbox item, to be processed
    assert status["sweep"]["step"] == "next" and status["sweep"]["ground"]


def test_nav_groups_tabs_by_kind_of_list(client):
    """Working minute by minute, lists of tasks, the projects (each tab one kind); then the weekly-review pages
    and Reference."""
    nav = client.get("/next").data.decode().split("<nav>")[1].split("</nav>")[0]
    groups = [re.findall(r'<a href="([^"]*)"', g) for g in re.findall(r'<span class="(?:group|aux)"[^>]*>(.*?)</span>', nav, re.S)]
    assert groups == [["/timer", "/calendar"], ["/inbox", "/next", "/waiting", "/someday"],
                      ["/projects"], ["/review", "/horizons", "/done", "/reference"]]
    assert re.search(r'<a href="/projects"[^>]*>Projects', nav)
    on = lambda url: re.findall(r'<a href="([^"]*)" class="on"', client.get(url).data.decode().split("</nav>")[0])
    assert (on("/waiting"), on("/projects")) == (["/waiting"], ["/projects"])


def test_review_is_a_checklist_you_finish(client, conn):
    steps = REVIEW_STEPS
    html = client.get("/review").get_data(as_text=True)
    assert all(f'href="/review?step={s}"' in html for s in steps) and 'class="done' not in html
    assert "No weekly reviews yet." in html
    client.post(f"/review/{steps[0]}")
    assert db.review_checked(conn) == {steps[0]}
    r = client.post(f"/review/{steps[0]}")  # ticking again unticks, and stays on that step
    assert db.review_checked(conn) == set() and r.headers["Location"] == f"/review?step={steps[0]}"
    assert 'action="/review/reset"' not in html  # nothing ticked: nothing to start over
    for s in steps[:2]:
        client.post(f"/review/{s}")
    assert 'action="/review/reset"' in client.get("/review").get_data(as_text=True)
    r = client.post("/review/reset")  # a stale half-done review: start over, nothing recorded
    assert db.review_checked(conn) == set() and db.reviews(conn) == [] and r.headers["Location"] == "/review"
    for s in steps[:-1]:
        client.post(f"/review/{s}")
    html = client.get("/review").get_data(as_text=True)
    assert html.count('class="done') == len(steps) - 1  # every step but the last ticked in the step list
    assert '<button class="primary">Finish review</button>' in html  # the last one left finishes it
    assert db.reviews(conn) == []
    r = client.post(f"/review/{steps[-1]}", follow_redirects=True)
    html = r.get_data(as_text=True)
    assert "Weekly review completed on Thu 22 Oct 2026." in html
    assert db.reviews(conn) == ["2026-10-22"] and db.review_checked(conn) == set()  # fresh for next week
    assert "Thu Oct 22 · today" in html.split("Last review", 1)[1]
    assert client.post("/review/bogus").status_code == 404


def step_card(html, step):
    """The one review step shown, and its key."""
    m = re.search(r'<li id="(\w+)" class="step on[^"]*">(.*?)</li>\s*(?=<li id=|</ol>)', html, re.S)
    return m and m.group(1), m and m.group(2)


def test_review_shows_one_step_at_a_time(client, conn):
    seed(conn)  # sweep is ticked
    client.post("/review/inbox")
    html = client.get("/review").get_data(as_text=True)
    assert html.count('class="step on') == 1
    assert step_card(html, "overdue")[0] == "overdue"  # the first unticked step
    assert 'href="/review?step=inbox" class="done">Inbox to zero' in html  # step list: ticked, then current
    assert 'href="/review?step=overdue" class="on" aria-current="step">Overdue<span class="n">1</span>' in html
    assert '<button class="primary">Done</button>' in html and 'Done · undo' not in html
    key, card = step_card(html, "overdue")
    assert "buy tiles" in card and "Nothing to do." not in card
    key, card = step_card(client.get("/review?step=projects").get_data(as_text=True), "projects")
    assert "⚠ Stalled" in card  # no next action
    html = client.get("/review?step=inbox").get_data(as_text=True)
    key, card = step_card(html, "inbox")
    assert 'href="/inbox"' in card  # dealt with on the Inbox page
    assert 'Done · undo' in card and 'class="done on"' in html  # ticked: Done undoes it
    r = client.post("/review/overdue")  # ticking moves on to the next unticked step
    assert r.headers["Location"] == "/review"
    assert step_card(client.get("/review").get_data(as_text=True), "nexts")[0] == "nexts"
    for t in db.inbox_tasks(conn):
        db.abandon_task(conn, t["id"])
    assert db.counts(conn, TODAY)["inbox"] == 1  # a tickled someday task is back in it too
    for t in db.inbox_list(conn, TODAY):
        db.update_task(conn, t["id"], due_date=None)
    key, card = step_card(client.get("/review?step=inbox").get_data(as_text=True), "inbox")
    assert "Nothing to do." in card
    assert client.get("/review?step=bogus").status_code == 200  # falls back to the first unticked


def test_review_prev_next_links(client, conn):
    html = client.get("/review?step=overdue").get_data(as_text=True)
    assert 'href="/review?step=inbox" rel="prev"' in html and 'href="/review?step=nexts" rel="next"' in html
    assert 'rel="prev" title="Previous (left arrow)">‹ Inbox to zero<' in html  # named, not bare arrows
    first = client.get("/review?step=inbox").get_data(as_text=True)
    assert 'rel="prev"' not in first and 'href="/review?step=overdue" rel="next"' in first
    last = client.get("/review?step=sweep").get_data(as_text=True)
    assert 'rel="next"' not in last and 'href="/review?step=collect" rel="prev"' in last


def test_review_shows_only_the_last_review(client, conn):
    # TODAY is Thu 22 Oct 2026; an older year's date carries its year.
    db.complete_review(conn, TODAY - timedelta(days=400))
    assert '<p class="last-review">Wed Sep 17 2025 · 13mo ago</p>' in client.get("/review").get_data(as_text=True)
    for days in (21, 3):
        db.complete_review(conn, TODAY - timedelta(days=days))
    html = client.get("/review").get_data(as_text=True).split("Last review", 1)[1].split("</aside>")[0]
    assert '<p class="last-review">Mon Oct 19 · 3d ago</p>' in html and html.count("<p") == 1  # the earlier ones not listed


def test_actions_stay_on_the_page_they_were_made_on(client, conn):
    """Nothing jumps elsewhere unless you follow a link or press "Save & exit"."""
    def loc(r):
        return r.headers["Location"].removeprefix("http://localhost")
    pid = db.add_project(conn, "P")
    a = db.add_task(conn, "a", step="next", project_id=pid)
    b = db.add_task(conn, "b", step="later", project_id=pid)
    task_page = f"http://localhost/tasks/{a}?back=/someday"
    # Finishing a project's next action: the row just fades, from a list or the task page.
    assert client.post(f"/tasks/{b}/make-next").status_code == 302
    assert client.post(f"/tasks/{b}/complete", headers={"X-Requested-With": "fetch"}).status_code == 204
    r = client.post(f"/tasks/{a}/complete", data={"next": "/someday"}, headers={"Referer": task_page})
    assert loc(r) == f"/tasks/{a}?back=/someday"
    # Abandon and revive from the task page stay on it.
    c = db.add_task(conn, "c", step="next", project_id=pid)
    page = f"http://localhost/tasks/{c}"
    assert loc(client.post(f"/tasks/{c}/delete", data={"next": "/next"}, headers={"Referer": page})) == f"/tasks/{c}"
    assert loc(client.post(f"/tasks/{c}/revive", headers={"Referer": "http://localhost/done"})) == "/done"
    # From its overlay (a fetch), delete for good answers 204: the overlay closes, back to the page under it.
    client.post(f"/tasks/{c}/delete", headers={"Referer": page})
    assert client.post(f"/tasks/{c}/delete", headers={"X-Requested-With": "fetch"}).status_code == 204 and db.get_task(conn, c) is None
    # A project's outcome changed, or the project closed and revived, stays where it was changed.
    r = client.post(f"/projects/{pid}", data={"outcome": "done"}, headers={"Referer": page})
    assert loc(r) == f"/tasks/{c}"
    project_page = f"http://localhost/projects/{pid}"
    for action in ("abandon", "revive", "done", "revive"):
        assert loc(client.post(f"/projects/{pid}/{action}", headers={"Referer": project_page})) == f"/projects/{pid}", action
    # Creating a project or a horizon stays on the list.
    assert loc(client.post("/projects", data={"title": "New"}, headers={"Referer": "http://localhost/projects"})) == "/projects"
    r = client.post("/horizons", data={"level": "goal", "title": "G"}, headers={"Referer": "http://localhost/horizons"})
    assert loc(r) == "/horizons"
    # The calendar stays on the month you're looking at, whatever the new task's date.
    r = client.post("/capture", data={"step": "next", "title": "x", "due_date": "2027-04-15", "project_id": "h0"},
                    headers={"Referer": "http://localhost/calendar?m=2026-10"})
    assert loc(r) == "/calendar?m=2026-10"


def test_favicon(client):
    html = client.get("/next").get_data(as_text=True)
    assert 'rel="icon"' in html
    r = client.get("/static/favicon.svg")
    assert r.status_code == 200 and b"<svg" in r.data


def test_reference_page_shows_a_url_once(client, conn):
    rid = db.add_reference(conn, title="Site", notes="https://example.com")
    html = client.get(f"/reference/{rid}?embed=overlay").get_data(as_text=True)
    assert html.count("https://example.com") == 1  # the notes editor shows and opens it; no second list


# --- review fixes (2026-10-24) ----------------------------------------------


def test_reviving_a_project_clears_its_completion(client, conn):
    pid = db.add_project(conn, "P")
    db.close_project(conn, pid, "done")
    assert db.get_project(conn, pid)["completed_at"]
    db.revive_project(conn, pid)
    assert db.get_project(conn, pid)["completed_at"] is None


def test_completion_dates_show_in_local_time(client, conn, monkeypatch):
    import time
    monkeypatch.setenv("TZ", "America/New_York")
    time.tzset()
    try:
        t = db.add_task(conn, "late night", ground=1)
        db.complete_task(conn, t, TODAY)
        conn.execute("UPDATE tasks SET completed_at = '2026-10-23 01:30:00' WHERE id = ?", (t,))  # 21:30 on the 22nd
        conn.commit()
        html = client.get("/next?done=1").get_data(as_text=True)
        assert "2026-10-22" in html and "2026-10-23" not in html
    finally:
        monkeypatch.undo()
        time.tzset()


def test_calendar_shows_an_overdue_repeat_only_on_its_due_date(client, conn):
    db.add_task(conn, "overdue daily", ground=1, recur="daily", due_date="2026-10-15")
    assert client.get("/calendar?w=2026-10-15").get_data(as_text=True).count(">↻ overdue daily<") == 1
    assert "overdue daily" not in client.get("/calendar?w=2026-10-22").get_data(as_text=True)


@pytest.mark.parametrize("rule,after", [
    ("every 2 weeks after  done", True), ("weekly after done", True), ("Daily after completion", True),
    ("every 2 weeks", False), ("monthly", False),
])
def test_after_done_matches_the_parser(rule, after):
    assert recur.parse(rule) and recur.after_done(rule) == after


def test_toggle_url_survives_a_clashing_query_arg(client, conn):
    pid = db.add_project(conn, "P")
    assert client.get(f"/projects/{pid}?id=99&embed=overlay").status_code == 200


def test_new_project_is_not_created_without_a_task(client, conn):
    client.post("/capture", data={"step": "next", "title": " ", "project_id": "__new__", "new_project": "Ghost"})
    pid = db.add_project(conn, "P")
    t = db.add_task(conn, "t", project_id=pid, step="next")
    client.post(f"/tasks/{t}", data={"title": "t", "due_date": "bogus date", "project_id": "__new__", "new_project": "Real"})
    assert [p["title"] for p in db.open_projects(conn)] == ["Real", "P"]  # the task page still files it


def test_h0_task_can_join_a_project_directly(client, conn):
    pid = db.add_project(conn, "P")
    g = db.add_task(conn, "h", ground=1)
    db.update_task(conn, g, project_id=pid)
    t = db.get_task(conn, g)
    assert (t["ground"], t["step"], t["project_id"]) == (0, "later", pid)


def test_one_definition_of_due(client, conn):
    """Overdue, the Agenda, the nav's counts and the review's digest agree: every open dated task, wherever it is
    (inbox, any step, H0, an open project), except a someday task, whose date is its tickler (back in the Inbox)."""
    ids = seed(conn)
    chase = db.add_task(conn, "chase the permit", project_id=ids["waiting"], step="waiting", due_date="2026-10-01")
    later = db.add_task(conn, "later overdue", project_id=ids["waiting"], step="later", due_date="2026-10-01")
    loose = db.add_task(conn, "inbox overdue", due_date="2026-10-02")
    tickler = someday(conn, "tickled idea", "2026-10-03")
    closed = db.add_project(conn, "Closed")
    gone = db.add_task(conn, "closed project's step", project_id=closed, step="next", due_date="2026-10-04")
    db.close_project(conn, closed, "abandoned")
    overdue = [t["id"] for t in db.overdue(conn, TODAY)]
    assert {chase, later, loose} <= set(overdue) and tickler not in overdue and gone not in overdue
    assert "buy tiles" in [t["title"] for t in db.overdue(conn, TODAY)]
    agenda = db.agenda(conn, TODAY)
    assert [t["id"] for t in agenda if t["due_date"] < TODAY.isoformat()] == overdue
    counts = db.counts(conn, TODAY)
    assert (counts["overdue"], counts["agenda"]) == (len(overdue), len(agenda))
    assert [t["id"] for t in db.review_digest(conn, TODAY, NOW)["overdue"]] == overdue
    assert tickler in [t["id"] for t in db.inbox_list(conn, TODAY)]  # where a tickled someday task is instead


def test_next_repeat_keeps_its_place_in_the_project(client, conn):
    pid = db.add_project(conn, "P")
    a = db.add_task(conn, "a", project_id=pid, step="next", recur="weekly", due_date="2026-10-22")
    b = db.add_task(conn, "b", project_id=pid, step="later")
    db.reorder_project(conn, pid, [a, b])
    new = db.complete_task(conn, a, TODAY)
    assert [t["id"] for t in db.project_tasks(conn, pid)] == [new, b]
    assert db.get_task(conn, new)["step"] == "later"


def test_project_page_rows_line_up(client, conn):
    """Every open step shows its step, and the step, date and action slots exist on every row, so columns line up."""
    pid = db.add_project(conn, "Columns")
    db.add_task(conn, "n", step="next", project_id=pid, due_date="2026-10-30")
    db.add_task(conn, "w", step="waiting", project_id=pid)
    db.add_task(conn, "l", step="later", project_id=pid)
    html = client.get(f"/projects/{pid}?embed=overlay").get_data(as_text=True)
    rows = re.findall(r'<li class="task.*?</li>', html, re.S)
    assert len(rows) == 3
    for row, step in zip(rows, ("next", "later", "waiting")):
        assert f'<span class="step">{step}</span>' in row
        assert row.count('class="date"') == 1
        assert row.count('class="set-step"') == 1


def test_projects_reorder(client, conn):
    """Project rows keep the order they're dragged to; new ones go first. A closed project's id is ignored."""
    a, b, c = (db.add_project(conn, t) for t in ("a", "b", "c"))
    closed = db.add_project(conn, "closed")
    db.close_project(conn, closed, "done")
    assert [p["title"] for p in db.projects(conn)] == ["c", "b", "a"]
    assert client.post("/projects/order", data={"ids": f"{c},{closed},{a},{b}"},
                       headers={"X-Requested-With": "fetch"}).status_code == 204
    assert [p["title"] for p in db.projects(conn)] == ["c", "a", "b"]
    assert db.get_project(conn, closed)["position"] is None
    html = client.get("/projects").get_data(as_text=True)
    assert 'data-reorder="/projects/order"' in html and html.count('class="grip"') == 3


@pytest.mark.parametrize("level", ["goal", "area"])
def test_horizons_reorder(client, conn, level):
    """Goals and areas keep the order they're dragged to; new ones go first; the other level is ignored."""
    other = "area" if level == "goal" else "goal"
    old = [h["title"] for h in db.horizons(conn)[level]]
    a, b, c = (db.add_horizon(conn, level, t) for t in ("zz a", "zz b", "zz c"))
    o = db.add_horizon(conn, other, "zz other")
    assert [h["title"] for h in db.horizons(conn)[level]] == ["zz c", "zz b", "zz a", *old]
    assert client.post(f"/horizons/order/{level}", data={"ids": f"{a},{o},{c},{b}"},
                       headers={"X-Requested-With": "fetch"}).status_code == 204
    assert [h["title"] for h in db.horizons(conn)[level]][:3] == ["zz a", "zz c", "zz b"]
    assert [h["title"] for h in db.horizons(conn)[other]][0] == "zz other"
    html = client.get(f"/horizons?level={level}").get_data(as_text=True)
    assert f'data-reorder="/horizons/order/{level}"' in html


def test_revived_project_goes_to_the_top(client, conn):
    a, b, s = db.add_project(conn, "a"), db.add_project(conn, "b"), db.add_project(conn, "s")
    db.close_project(conn, s, "done")
    db.reorder_projects(conn, [a, b])
    db.revive_project(conn, s)
    assert [p["title"] for p in db.projects(conn)] == ["s", "a", "b"]


# --- autosave --------------------------------------------------------------

@pytest.mark.parametrize("kind,add,get", [
    ("tasks", lambda c: db.add_task(c, "Old", notes="a"), db.get_task),
    ("projects", lambda c: db.add_project(c, "Old", notes="a"), db.get_project),
    ("horizons", lambda c: db.add_horizon(c, "goal", "Old"), db.get_horizon),
    ("reference", lambda c: db.add_reference(c, "Old", notes="a"), db.get_reference),
])
def test_autosave_writes_only_the_fields_sent(client, conn, kind, add, get):
    id = add(conn)
    before = get(conn, id)
    r = client.post(f"/autosave/{kind}/{id}", data={"notes": "new notes\n", "base_notes": before["notes"]})
    assert r.status_code == 200
    assert get(conn, id)["notes"] == "new notes" and get(conn, id)["title"] == "Old"
    assert client.get(f"/autosave/{kind}/{id}").json == {"title": "Old", "notes": "new notes"}


def test_autosave_refuses_a_field_changed_elsewhere(client, conn):
    id = db.add_reference(conn, "Mine", notes="base")
    db.update_reference(conn, id, notes="theirs")
    r = client.post(f"/autosave/reference/{id}", data={"notes": "mine", "base_notes": "base"})
    assert r.status_code == 409
    assert r.json == {"title": "Mine", "notes": "theirs"}
    assert db.get_reference(conn, id)["notes"] == "theirs"
    # The same text on both sides isn't a conflict, and neither is another field changing.
    assert client.post(f"/autosave/reference/{id}", data={"notes": "theirs", "base_notes": "base"}).status_code == 200
    assert client.post(f"/autosave/reference/{id}", data={"title": "T", "base_title": "Mine"}).status_code == 200
    assert db.get_reference(conn, id)["title"] == "T"


def test_autosave_ignores_a_blank_title_and_a_missing_record(client, conn):
    id = db.add_reference(conn, "Keep")
    assert client.post(f"/autosave/reference/{id}", data={"title": " ", "base_title": "Keep"}).status_code == 200
    assert db.get_reference(conn, id)["title"] == "Keep"
    assert client.post("/autosave/reference/999", data={"notes": "x", "base_notes": ""}).status_code == 404


def test_review_scratchpad(client, conn):
    """One pad on both loose-ends steps (only the shown card's): autosaved, kept until cleared; Clear keeps the text
    for Undo, which puts it back above anything typed since; the review's end drops what Undo would bring back."""
    assert 'name="notes"' not in step_card(client.get("/review?step=horizons").get_data(as_text=True), "x")[1]
    for step in ("collect", "sweep"):
        assert 'data-autosave="/autosave/scratchpad/1"' in step_card(client.get(f"/review?step={step}").get_data(as_text=True), "x")[1]
    assert client.post("/autosave/scratchpad/1", data={"notes": "dentist\nshed\n", "base_notes": ""}).status_code == 200
    assert client.get("/autosave/scratchpad/1").json == {"notes": "dentist\nshed"}
    assert client.post("/autosave/scratchpad/1", data={"notes": "x", "base_notes": "stale"}).status_code == 409
    assert client.post("/autosave/scratchpad/2", data={"notes": "x", "base_notes": ""}).status_code == 404
    assert ">dentist\nshed</textarea>" in client.get("/review?step=sweep").get_data(as_text=True)
    assert "Undo clear" not in client.get("/review?step=sweep").get_data(as_text=True)
    r = client.post("/review/scratchpad/clear", headers={"Referer": "/review?step=sweep"})
    assert r.location.endswith("/review?step=sweep")
    assert tuple(db.scratchpad(conn)) == ("", "dentist\nshed")
    client.post("/review/scratchpad/clear")  # clearing an empty pad keeps what Undo would bring back
    assert "Undo clear" in client.get("/review?step=sweep").get_data(as_text=True)
    db.update_scratchpad(conn, 1, "bike")
    client.post("/review/scratchpad/undo")
    assert tuple(db.scratchpad(conn)) == ("dentist\nshed\nbike", "")
    client.post("/review/scratchpad/clear")
    for step in REVIEW_STEPS:
        client.post(f"/review/{step}")
    assert tuple(db.scratchpad(conn)) == ("", "")


def test_project_page_hides_completed_by_default(client, conn):
    pid = db.add_project(conn, "P")
    t = db.add_task(conn, "Finished step", step="next", project_id=pid)
    db.complete_task(conn, t, TODAY)
    assert "Finished step" not in client.get(f"/projects/{pid}?embed=overlay").get_data(as_text=True)
    assert "Finished step" in client.get(f"/projects/{pid}?done=1&embed=overlay").get_data(as_text=True)


FETCH = {"X-Requested-With": "fetch"}


def test_inbox_drag_moves_an_item_into_a_project(client, conn):
    a, b = db.add_task(conn, "a"), db.add_task(conn, "b")
    pid = db.add_project(conn, "P")
    db.add_task(conn, "p next", project_id=pid, step="next")
    r = client.post("/tasks/move", data={"id": a, "project_id": str(pid)}, headers=FETCH)
    assert r.status_code == 204 and "X-Projects-Changed" not in r.headers
    assert (db.get_task(conn, a)["project_id"], db.get_task(conn, a)["step"]) == (pid, "later")
    assert db.get_task(conn, b)["inbox"]
    assert b"Moved" not in client.get("/inbox").data  # no flash left over for the next page
    # Dropped on "＋ New…" with a name: a new project.
    r = client.post("/tasks/move", data={"id": b, "new_project": "Fresh"}, headers=FETCH)
    assert r.status_code == 204 and r.headers["X-Projects-Changed"] == "1"  # the page redraws its project lists
    fresh = [p for p in db.open_projects(conn) if p["title"] == "Fresh"]
    assert len(fresh) == 1 and db.get_task(conn, b)["project_id"] == fresh[0]["id"]


def test_inbox_drag_edges(client, conn):
    a = db.add_task(conn, "a")
    pid = db.add_project(conn, "P")
    filed = db.add_task(conn, "filed", project_id=pid, step="next")
    other = db.add_project(conn, "Other")
    # No project: it stays in the inbox.
    assert client.post("/tasks/move", data={"id": a, "project_id": ""}, headers=FETCH).status_code == 400
    assert db.get_task(conn, a)["inbox"]
    # H0 is a choice too.
    assert client.post("/tasks/move", data={"id": a, "project_id": "h0"}, headers=FETCH).status_code == 204
    assert db.get_task(conn, a)["ground"] == 1
    # A finished task is left alone, and no project is created for it.
    db.complete_task(conn, filed, TODAY)
    assert client.post("/tasks/move", data={"id": filed, "project_id": str(other)}, headers=FETCH).status_code == 400
    assert client.post("/tasks/move", data={"id": filed, "new_project": "Ghost"},
                       headers=FETCH).status_code == 400
    assert db.get_task(conn, filed)["project_id"] == pid
    assert not [p for p in db.open_projects(conn) if p["title"] == "Ghost"]


def test_dragging_moves_any_open_task_between_projects(client, conn):
    a, b = db.add_project(conn, "A"), db.add_project(conn, "B")
    nxt = db.add_task(conn, "a next", project_id=a, step="next")
    wait = db.add_task(conn, "a waiting", project_id=a, step="waiting")
    b_next = db.add_task(conn, "b next", project_id=b, step="next")
    move = lambda id, target: client.post("/tasks/move", data={"id": id, "project_id": target}, headers=FETCH).status_code
    # A next action lands as a later step: B keeps its own next, A stalls until you pick one.
    assert move(nxt, str(b)) == 204
    assert (db.get_task(conn, nxt)["project_id"], db.get_task(conn, nxt)["step"]) == (b, "later")
    assert db.get_task(conn, b_next)["step"] == "next" and not db.has_next(conn, a)
    # A waiting step stays waiting, so it stays on the Waiting list.
    assert move(wait, str(b)) == 204
    assert (db.get_task(conn, wait)["project_id"], db.get_task(conn, wait)["step"]) == (b, "waiting")
    # Dropped on its own project: nothing changes, not even its step.
    assert move(b_next, str(b)) == 204 and db.get_task(conn, b_next)["step"] == "next"
    # Out to H0 and back into a project.
    assert move(b_next, "h0") == 204
    assert (db.get_task(conn, b_next)["ground"], db.get_task(conn, b_next)["step"], db.get_task(conn, b_next)["project_id"]) == (1, "next", None)
    assert move(b_next, str(a)) == 204
    assert (db.get_task(conn, b_next)["ground"], db.get_task(conn, b_next)["step"]) == (0, "later")
    # A project step not worth doing is kept as reference.
    assert move(wait, "reference") == 204 and db.get_task(conn, wait) is None
    assert [r["title"] for r in db.references(conn)] == ["a waiting"]


def test_a_task_dropped_on_a_nav_tab_goes_where_it_means(client, conn):
    """/tasks/to/<tab>, the nav's drop targets: Next and Waiting keep a step in its project, Someday is always H0's,
    Inbox sends it back, Done completes, Timer times one task, Reference files it. All or none."""
    p = db.add_project(conn, "P")
    sd = db.add_project(conn, "Dream")
    later = db.add_task(conn, "a later", project_id=p, step="later")
    dream = db.add_task(conn, "a dream step", project_id=sd, step="later")
    item = db.add_task(conn, "an item")
    to = lambda tab, *ids, **extra: client.post(f"/tasks/to/{tab}", data={"id": [str(i) for i in ids], **extra}, headers=FETCH)
    where = lambda id: (lambda t: (t["project_id"], t["ground"], t["step"]))(db.get_task(conn, id))
    assert to("next", later).status_code == 204 and where(later) == (p, 0, "next")  # its project's next action
    assert db.project_tasks(conn, p)[0]["id"] == later
    assert to("waiting", later).status_code == 204 and where(later) == (p, 0, "waiting")
    assert to("next", dream).status_code == 204  # any project's step: its next action, on Next
    assert where(dream) == (sd, 0, "next") and dream in [t["id"] for t in db.next_list(conn)]
    assert to("next", dream, reload="1").status_code == 204  # already next: nothing, and a redraw waits for flashes
    assert to("waiting", item).status_code == 204 and where(item) == (None, 1, "waiting")  # no project: H0
    assert to("someday", later).status_code == 204 and where(later) == (None, 1, "someday")  # someday is H0's only
    # A tickled someday task (back in the Inbox) dropped on Someday goes back to sleep, undated.
    db.update_task(conn, later, due_date="2026-10-20")
    assert to("someday", later).status_code == 204
    assert where(later) == (None, 1, "someday") and db.get_task(conn, later)["due_date"] is None
    db.update_task(conn, item, due_date="2026-10-25", recur="weekly")
    assert to("inbox", item).get_json()["flashes"] == ["Back in the inbox, cleared to its title and notes."]
    t = db.get_task(conn, item)
    assert t["inbox"] and not t["due_date"] and not t["recur"]
    assert to("timer", item, later).status_code == 400  # one task at a time
    assert to("timer", item).status_code == 204 and db.timer_running(conn)["task_id"] == item
    assert to("done", item, later).status_code == 204
    assert [db.get_task(conn, i)["state"] for i in (item, later)] == ["done", "done"]
    assert to("next", item).status_code == 400  # closed: nothing moves
    assert to("reference", dream).status_code == 204 and db.get_task(conn, dream) is None
    assert [r["title"] for r in db.references(conn)] == ["a dream step"]
    assert client.post("/tasks/to/calendar", data={"id": later}, headers=FETCH).status_code == 404


def test_a_project_dropped_on_done_closes_it(client, conn):
    """A project row dropped on Done (static/app.js) posts its ✓ in the background: done, its open steps too."""
    p = db.add_project(conn, "P")
    step = db.add_task(conn, "s", project_id=p, step="next")
    r = client.post(f"/projects/{p}/done", headers=FETCH)
    assert r.status_code == 204 and not r.data  # its row leaves in place: no flash waits for the next page
    assert db.get_project(conn, p)["state"] == "done" and db.get_task(conn, step)["state"] == "done"
    assert client.post(f"/projects/{p}/done", headers=FETCH).status_code == 400  # closed
    assert "data-project-drop" in client.get("/projects").get_data(as_text=True).split("</nav>")[0]


def test_every_task_list_has_the_drop_panel(client, conn):
    """The panel follows the nav: the task tabs (Next, Waiting, Someday), the open projects under Projects, then
    Reference. Where the page's tasks already are isn't offered. The Projects tab has it too, for its cards'
    folded-out steps, each with a grip."""
    ids = seed(conn)
    for url, current in (("/inbox", None), ("/next", None), ("/waiting", "waiting"), ("/someday?tickled=1", "someday"),
                         ("/projects", None)):
        html = client.get(url).get_data(as_text=True)
        assert 'class="drop-panel"' in html and 'class="pin-panel"' in html and ">File to<" in html, url
        panel = html.split('class="drop-panel"')[1].split("</aside>")[0]
        targets = re.findall(r'data-project="([^"]+)"', panel)
        projects = ["__new__", *(str(p["id"]) for p in db.projects(conn))]
        assert targets == [t for t in ["h0", "waiting", "someday", *projects, "reference"] if t != current], url
        assert re.findall(r"<h3>(?:<a [^>]*>)?([\w /()]+)(?:</a>)?</h3>", panel) == ["Tasks (no project)", "Projects"], url
        if url.startswith("/projects"):
            steps = sorted(str(t["id"]) for ts in db.open_steps(conn).values() for t in ts)
            assert steps and sorted(re.findall(r'<li[^>]* data-id="(\d+)"><span class="grip"', html)) == steps, url


def test_inbox_lists_projects_as_drop_targets_and_has_no_tick_boxes(client, conn):
    db.add_task(conn, "a")
    pid = db.add_project(conn, "P")
    html = client.get("/inbox").data.decode()
    for target in (str(pid), "h0", "__new__"):
        assert f'data-project="{target}"' in html
    assert 'type="checkbox"' not in html


# --- review fixes (2026-10-27) ---------------------------------------------

def test_horizons_has_one_add_line_with_a_level(client, conn):
    html = client.get("/horizons?level=area").get_data(as_text=True)
    assert len(re.findall(r'<form[^>]*class="add', html)) == 1
    client.post("/horizons", data={"level": "area", "title": "Health"})
    assert [h["title"] for h in db.horizons(conn)["area"]] == ["Health"]


def test_search_lists_projects_and_task_rows(client, conn):
    pid = db.add_project(conn, "Tile shop")
    done = db.add_task(conn, "tile order", step="next", project_id=pid)
    db.complete_task(conn, done, TODAY)
    html = client.get("/search?q=tile").get_data(as_text=True)
    assert re.search(r'<h2>Projects</h2>\s*<ul class="tasks">', html)
    done_part = html.split("<h2>Done</h2>")[1]
    assert 'class="check"' in done_part and 'class="name"' in done_part  # row(): ✓ and the project after the title


def test_waiting_lists_no_projects(client, conn):
    pid = db.add_project(conn, "Visa")
    db.add_task(conn, "book flights", step="later", project_id=pid)
    html = client.get("/waiting").get_data(as_text=True)
    assert f'href="/projects/{pid}"' not in html and "empty clear" in html


def test_revive_buttons_are_not_make_next(client, conn):
    seed(conn)
    done = client.get("/done").get_data(as_text=True)
    assert re.search(r'class="row-btn"><button[^>]*>Revive', done.split("<h2>Abandoned")[0])  # done rows too


def test_style_has_no_dead_or_undefined_variables():
    css = open(os.path.join(os.path.dirname(db.__file__), "static", "style.css")).read()
    templates = os.path.join(os.path.dirname(db.__file__), "templates")
    inline = "".join(open(os.path.join(templates, f)).read() for f in os.listdir(templates))
    defined = set(re.findall(r"(--[\w-]+):", css)) | set(re.findall(r'style="(--[\w-]+):', inline))  # set per element
    used = set(re.findall(r"var\((--[\w-]+)", css))
    assert used - defined == set()
    assert defined - used == set()


def test_project_pickers_are_one_list(client, conn):
    assert db.open_projects(conn) == []
    assert 'value="__new__"' in client.get("/inbox").get_data(as_text=True)  # "＋ New…" even with none
    ids = seed(conn)
    pid = db.add_project(conn, "Another")
    db.reorder_projects(conn, [pid, ids["active"], ids["stalled"], ids["waiting"]])  # dragged first on Projects, so first here too
    # In the Projects tab's order, under one heading. No done or abandoned one.
    assert [p["title"] for p in db.open_projects(conn)] == ["Another", "Kitchen", "Stalled", "Waiting proj"]
    expected = [("Projects", [str(p["id"]) for p in db.open_projects(conn)])]

    def groups(html, group, item):
        return [(label, re.findall(item, body)) for label, body in re.findall(group, html, re.S)]

    db.add_task(conn, "loose")
    task = client.get("/tasks/1?embed=overlay").data.decode()
    assert groups(task, r'<optgroup label="([\w ]+)">(.*?)</optgroup>', r'<option value="(\d+)"') == expected
    inbox = client.get("/inbox").data.decode()
    assert groups(inbox, r'<section class="group"><h3>(?:<a [^>]*>)?([\w ]+)(?:</a>)?</h3>(.*?)</section>', r'data-project="(\d+)"') == expected
    assert "· someday" not in task and "Dropped proj" not in task + inbox and "Done proj" not in task + inbox
    # The task page has one H0: its step select picks next, waiting or someday.
    assert task.count('value="h0"') == 1 and 'value="waiting"' not in task.split('name="project_id"')[1].split("</select>")[0]
    # "＋ New project…" once, in both.
    assert task.count('value="__new__"') == 1 and inbox.count('data-project="__new__"') == 1
    assert "__new__waiting" not in task + inbox
    # It makes a project, from a drop or the task page.
    a, b = db.add_task(conn, "renew visa"), db.add_task(conn, "boat")
    assert client.post("/tasks/move", data={"id": a, "project_id": "__new__", "new_project": "Visa"},
                       headers=FETCH).status_code == 204
    client.post(f"/tasks/{b}", data={"project_id": "__new__", "new_project": "Sailing"})
    for id, title in ((a, "Visa"), (b, "Sailing")):
        t = db.get_task(conn, id)
        p = db.get_project(conn, t["project_id"])
        assert (p["title"], p["state"], t["step"]) == (title, "open", "later"), title




# --- reminders ---------------------------------------------------------------

def local(iso):
    """A stored UTC time as a naive local datetime, so assertions hold in any timezone."""
    return datetime.fromisoformat(iso).astimezone().replace(tzinfo=None)


AT = datetime(2026, 10, 22, 14, 30)  # Thursday afternoon, local


@pytest.mark.parametrize("text, expected", [
    ("tomorrow 9am", datetime(2026, 10, 23, 9, 0)), ("fri 14:00", datetime(2026, 10, 23, 14, 0)),
    ("oct 30 at 5pm", datetime(2026, 10, 30, 17, 0)), ("sat 9:15 pm", datetime(2026, 10, 24, 21, 15)),
    ("9am tomorrow", datetime(2026, 10, 23, 9, 0)), ("tomorrow noon", datetime(2026, 10, 23, 12, 0)),
    ("today 12am", datetime(2026, 10, 22, 0, 0)), ("today 12pm", datetime(2026, 10, 22, 12, 0)),
    ("5pm", datetime(2026, 10, 22, 17, 0)), ("9am", datetime(2026, 10, 23, 9, 0)),  # the next one
    ("tomorrow", datetime(2026, 10, 23, 9, 0)), ("in 2 hours", datetime(2026, 10, 22, 16, 30)),
    ("in 30 min", datetime(2026, 10, 22, 15, 0)), ("in 3 days", datetime(2026, 10, 25, 9, 0)),
    ("2026-10-30 09:00", datetime(2026, 10, 30, 9, 0)), ("2026-10-30T18:45", datetime(2026, 10, 30, 18, 45)),
    ("04-15-2027 10am", datetime(2027, 4, 15, 10, 0)), ("11/2 at 5pm", datetime(2026, 11, 2, 17, 0)),
    ("tomorrow 25:00", None), ("tomorrow 13pm", None), ("blah 9am", None), ("blah", None), ("", None),
    ("in 99999999999 hours", None), *((text, None) for text in OUT_OF_RANGE),
])
def test_natural_times(text, expected):
    assert dates.parse_when(text, AT) == expected


def test_in_hours_counts_real_hours_across_a_clock_change(new_york):
    when = dates.parse_when("in 2 hours", datetime(2026, 11, 1, 0, 30))  # 00:30 EDT; two hours on is 01:30 EST
    assert when.astimezone() == datetime(2026, 11, 1, 6, 30, tzinfo=timezone.utc)
    assert dates.parse_when("in 30 min", datetime(2026, 11, 1, 1, 50, fold=1)) == datetime(2026, 11, 1, 2, 20)


def test_feb_29_means_the_next_one():
    assert dates.parse("feb 29", date(2027, 10, 1)) == date(2028, 2, 29)
    assert dates.parse("feb 29", date(2026, 10, 1)) == date(2028, 2, 29)
    assert dates.parse("feb 29", date(2028, 1, 1)) == date(2028, 2, 29)
    assert dates.parse("feb 29 2027", date(2026, 10, 1)) is None


def test_task_page_sets_a_reminder_in_words(client, conn):
    tid = db.add_task(conn, "call", ground=1)
    client.post(f"/tasks/{tid}", data={"title": "call", "remind_at": "tomorrow 9am"})
    assert local(db.get_task(conn, tid)["remind_at"]) == datetime(2026, 10, 23, 9, 0)
    html = client.get(f"/tasks/{tid}?embed=overlay").get_data(as_text=True)
    assert 'name="remind_at" value="2026-10-23 09:00"' in html
    client.post(f"/tasks/{tid}", data={"title": "call", "remind_at": "gibberish"}, follow_redirects=True)
    assert local(db.get_task(conn, tid)["remind_at"]) == datetime(2026, 10, 23, 9, 0)  # kept
    client.post(f"/tasks/{tid}", data={"title": "call", "remind_at": ""})
    assert db.get_task(conn, tid)["remind_at"] is None


def test_an_unparseable_reminder_is_flashed(client, conn):
    tid = db.add_task(conn, "call", ground=1)
    r = client.post(f"/tasks/{tid}", data={"title": "call", "remind_at": "gibberish"}, follow_redirects=True)
    assert "Didn&#39;t understand reminder" in r.get_data(as_text=True)


def test_changing_a_reminder_rearms_it(conn):
    tid = db.add_task(conn, "call", ground=1, remind_at="2026-10-22T13:00:00+00:00")
    db.mark_reminded(conn, tid, NOW)
    db.update_task(conn, tid, title="call", remind_at="2026-10-22T13:00:00+00:00")  # unchanged: stays sent
    assert db.get_task(conn, tid)["reminded_at"]
    db.update_task(conn, tid, remind_at="2026-10-23T13:00:00+00:00")
    assert db.get_task(conn, tid)["reminded_at"] is None


def test_due_reminders_are_sent_once_and_retried_on_failure(client, conn):
    from app import send_reminders
    due = db.add_task(conn, "due", ground=1, remind_at=db.iso(NOW - timedelta(minutes=1)))
    db.add_task(conn, "later", ground=1, remind_at=db.iso(NOW + timedelta(minutes=1)))
    db.complete_task(conn, db.add_task(conn, "done", ground=1, remind_at=db.iso(NOW - timedelta(hours=1))), TODAY)
    db.abandon_task(conn, db.add_task(conn, "dropped", remind_at=db.iso(NOW - timedelta(hours=1))))

    def fail(t, at):
        raise OSError("ntfy down")
    send_reminders(conn, NOW, fail)
    assert db.get_task(conn, due)["reminded_at"] is None
    sent = []
    send_reminders(conn, NOW, lambda t, at: sent.append(t))
    assert [t["title"] for t in sent] == ["due"]
    send_reminders(conn, NOW, lambda t, at: sent.append(t))
    assert len(sent) == 1


def capture_ntfy(monkeypatch, gtd_url="https://home.example.ts.net"):
    """Point ntfy() at a fake urlopen; returns the list each request's URL and JSON body land in."""
    import json
    import app as app_module
    got = []

    def urlopen(req, timeout):
        got.append({"url": req.full_url, "json": json.loads(req.data), "timeout": timeout})
    monkeypatch.setattr(app_module.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(app_module, "NTFY_URL", "http://127.0.0.1:5007/gtd")
    monkeypatch.setattr(app_module, "GTD_URL", gtd_url)
    return got


def test_ntfy_publishes_title_context_link_and_buttons(client, conn, monkeypatch):
    from app import ntfy
    got = capture_ntfy(monkeypatch)
    pid = db.add_project(conn, "Kitchen")
    tid = db.add_task(conn, "call plumber ☎", project_id=pid, step="next", due_date="2026-10-30",
                      notes="\n  ask about the leak  \nsecond line", remind_at=db.iso(NOW))
    with app.test_request_context():
        ntfy(db.due_reminders(conn, NOW)[0], NOW)
    base = "https://home.example.ts.net"
    assert got == [{"url": "http://127.0.0.1:5007/", "timeout": 10, "json": {
        "topic": "gtd", "title": "call plumber ☎", "message": "Kitchen · due 2026-10-30\nask about the leak",
        "tags": ["bell"], "click": f"{base}/tasks/{tid}",
        "actions": [
            {"action": "http", "label": "Done", "url": f"{base}/tasks/{tid}/complete", "method": "POST",
             "headers": {"X-Requested-With": "fetch"}, "clear": True},
            {"action": "http", "label": "Snooze 15m", "url": f"{base}/tasks/{tid}/snooze", "method": "POST",
             "clear": True}]}}]


def test_ntfy_names_h0_and_inbox_and_has_no_buttons_without_an_address(client, conn, monkeypatch):
    from app import ntfy
    got = capture_ntfy(monkeypatch, gtd_url="")
    db.add_task(conn, "water plants", ground=1, due_date="2026-10-22", remind_at=db.iso(NOW))
    db.add_task(conn, "stray thought", remind_at=db.iso(NOW))
    with app.test_request_context():
        for t in db.due_reminders(conn, NOW):
            ntfy(t, NOW)
    assert [g["json"]["message"] for g in got] == ["H0 · due 2026-10-22", "Inbox"]
    assert all("click" not in g["json"] and "actions" not in g["json"] for g in got)


def test_a_late_reminder_says_when_it_was_due(client, conn, monkeypatch):
    from app import ntfy
    got = capture_ntfy(monkeypatch)
    at = datetime(2026, 10, 22, 14, 0).astimezone()
    db.add_task(conn, "on time", remind_at=db.iso(at - timedelta(minutes=1)))
    db.add_task(conn, "late", remind_at=db.iso(at - timedelta(minutes=30)))
    db.add_task(conn, "days late", remind_at=db.iso(at - timedelta(days=2)))
    with app.test_request_context():
        for t in db.due_reminders(conn, at):
            ntfy(t, at)
    assert {g["json"]["title"]: g["json"]["message"] for g in got} == {
        "on time": "Inbox", "late": "Inbox\nLate: was due 13:30", "days late": "Inbox\nLate: was due 2026-10-20 14:00"}


def test_snooze_pushes_the_reminder_15_minutes_from_now_and_rearms_it(client, conn):
    tid = db.add_task(conn, "call", ground=1, remind_at=db.iso(NOW - timedelta(minutes=5)))
    db.mark_reminded(conn, tid, NOW)
    assert client.post(f"/tasks/{tid}/snooze").status_code == 204
    t = db.get_task(conn, tid)
    assert t["remind_at"] == db.iso(NOW + timedelta(minutes=15)) and t["reminded_at"] is None
    assert client.post("/tasks/999/snooze").status_code == 404


def test_snoozing_a_finished_task_does_nothing(client, conn):
    tid = db.add_task(conn, "call", ground=1, remind_at=db.iso(NOW))
    db.complete_task(conn, tid, TODAY)
    assert client.post(f"/tasks/{tid}/snooze").status_code == 204
    assert db.get_task(conn, tid)["remind_at"] == db.iso(NOW)


def test_the_notifications_done_button_completes_the_task(client, conn):
    tid = db.add_task(conn, "call", ground=1, remind_at=db.iso(NOW))
    assert client.post(f"/tasks/{tid}/complete", headers={"X-Requested-With": "fetch"}).status_code == 204
    assert db.get_task(conn, tid)["state"] == "done"


def test_a_rejected_reminder_is_given_up_but_a_server_error_is_retried(client, conn):
    import urllib.error
    from app import send_reminders
    tid = db.add_task(conn, "call", ground=1, remind_at=db.iso(NOW))

    def http(code):
        def send(t, at):
            raise urllib.error.HTTPError("http://ntfy", code, "no", {}, None)
        return send
    send_reminders(conn, NOW, http(503))
    send_reminders(conn, NOW, http(429))  # rate limited: try again
    assert db.get_task(conn, tid)["reminded_at"] is None
    send_reminders(conn, NOW, http(400))  # it would never be accepted
    assert db.get_task(conn, tid)["reminded_at"] == db.iso(NOW)


def test_a_reminder_in_the_past_is_refused_unless_unchanged(client, conn):
    past = db.iso(NOW - timedelta(hours=1))
    tid = db.add_task(conn, "call", ground=1, remind_at=past)
    db.mark_reminded(conn, tid, NOW)
    shown = datetime.fromisoformat(past).astimezone().strftime("%Y-%m-%d %H:%M")
    r = client.post(f"/tasks/{tid}", data={"title": "call", "remind_at": shown}, follow_redirects=True)
    assert "has already passed" not in r.get_data(as_text=True)
    assert db.get_task(conn, tid)["reminded_at"]  # untouched: not re-sent
    r = client.post(f"/tasks/{tid}", data={"title": "call", "remind_at": "yesterday 9am"}, follow_redirects=True)
    assert "has already passed" in r.get_data(as_text=True)
    assert db.get_task(conn, tid)["remind_at"] == past


def test_date_previews_read_the_text_back(client):  # today is Thu Oct 22
    when = local(db.iso(NOW + timedelta(hours=2)))
    assert client.get("/parse/remind?q=in 2 hours").get_json() == {"reads": when.strftime("%a %b %-d, %H:%M"), "past": False}
    assert client.get("/parse/remind?q=yesterday").get_json() == {"reads": "Wed Oct 21, 09:00", "past": True}
    assert client.get("/parse/remind?q=gibberish").get_json() == {"reads": None, "past": False}
    assert client.get("/parse/due?q=tomorrow").get_json() == {"reads": "Fri Oct 23", "past": False}
    assert client.get("/parse/due?q=2026-10-30").get_json() == {"reads": "Fri Oct 30", "past": False}
    assert client.get("/parse/due?q=gibberish").get_json() == {"reads": None, "past": False}


def test_out_of_range_dates_and_repeats_are_refused_not_a_crash(client, conn):
    for text in OUT_OF_RANGE:
        for kind in ("due", "remind"):
            assert client.get(f"/parse/{kind}", query_string={"q": text}).get_json()["reads"] is None
        assert client.post("/capture", data={"title": f"x ^{text}"}).status_code == 302  # not lost
    tid = db.add_task(conn, "t", ground=1, step="next", due_date="2026-10-22")
    for rule in ("every 101 years", "every 1201 months", "every 5201 weeks", "every 36501 days", "every 99999 years",
                 "every " + "9" * 5000 + " days"):
        assert recur.parse(rule) is None
        assert client.get("/parse/recur", query_string={"q": rule}).get_json()["reads"] is None
        client.post(f"/tasks/{tid}", data={"recur": rule})
        assert db.get_task(conn, tid)["recur"] is None
    client.post(f"/tasks/{tid}", data={"recur": "every 100 years"})  # the longest still completes
    assert client.post(f"/tasks/{tid}/complete").status_code == 302
    assert db.get_task(conn, tid)["state"] == "done"
    assert conn.execute("SELECT due_date FROM tasks WHERE title = 't' AND state = 'open'").fetchone()["due_date"] == "2126-10-22"


def test_repeat_preview_reads_the_rule_and_the_next_date(client):  # today is Thu Oct 22
    def reads(q, due=""):
        return client.get("/parse/recur", query_string={"q": q, "due": due}).get_json()["reads"]
    assert reads("weekly") == "every week · next Thu Oct 29"  # no due date: it gets today
    assert reads("Every 2 Weeks", "oct 30") == "every 2 weeks · next Fri Nov 13"
    assert reads("every 2 weeks", "2026-10-01") == "every 2 weeks · next Thu Oct 29"  # overdue: the first one after today
    assert reads("monthly after done", "oct 30") == "every month after done · next Sun Nov 22 if done today"
    assert reads("every 2 weeks", "gibberish") == "every 2 weeks · next Thu Nov 5"
    assert reads("fortnightly") is None
    assert client.get("/parse/nonsense?q=x").status_code == 404


def test_rows_show_a_bell_for_a_reminder_still_to_come(client, conn):
    ids = seed(conn)
    html = client.get("/next").get_data(as_text=True)
    bell = re.search(r'<li class="task[^>]*data-id="%d".*?</li>' % ids["mail"], html, re.S).group(0)
    assert '<span class="remind" title="Reminder 2026-10-23' in bell and "🔔" in bell
    sent = re.search(r'<li class="task[^>]*data-id="4".*?</li>', client.get("/waiting").get_data(as_text=True),
                     re.S).group(0)  # "quote from Bob": already sent
    assert '<span class="remind"></span>' in sent


TASK_FIELDS = {"title", "notes", "project_id", "new_project", "step", "due_date", "recur", "remind_at", "context",
               "new_context"}


@pytest.mark.parametrize("page, forms, file_to, step", [
    ("/inbox", 2, "", None), ("/next", 2, "h0", "next"), ("/waiting", 2, "h0", "waiting"),
    ("/someday", 2, "h0", "someday"), ("/projects", 1, "", None), ("/capture", 1, "", None),
    ("/calendar", 3, "h0", "next"), ("/projects/1?embed=overlay", 1, "1", "later"),
])
def test_every_task_add_form_has_every_field(client, conn, page, forms, file_to, step):
    """Every line and dialog adding a task (the capture line, its dialog, the popup, a project's, the calendar's
    line and day) offers the task page's fields, File to and Step too, preset to the page's own place (the capture
    dialog and popup: the inbox); all post to /capture, which files it there."""
    pid = db.add_project(conn, "Kitchen")
    db.add_task(conn, "seen", contexts=["home"])
    html = client.get(page).get_data(as_text=True)
    found = re.findall(r'<form [^>]*action="/capture"[^>]*>.*?</form>', html, re.S)
    assert len(found) == forms
    for form in found:
        assert TASK_FIELDS <= set(re.findall(r'name="(\w+)"', form)), form
        assert all(f'data-parse="{k}"' in form for k in ("due", "recur", "remind"))  # each previewed, as on the task page
    shown = [preset(f) for f in found]
    own = {"project_id": file_to, **({"step": step} if step else {})}
    assert shown[-1] == own and all(s in (own, {"project_id": ""}) for s in shown)  # the dialog: the inbox
    repeats = step not in ("waiting", "someday")  # else Repeats is off, as on the task page
    assert ('disabled title="Not while' in found[-1]) == (not repeats)
    client.post("/capture", data={"title": "call bob @phone", "notes": "about the leak", "remind_at": "tomorrow 3pm",
                                  "context": "home", "new_context": "at desk", "due_date": "2026-10-30",
                                  **({"recur": "weekly"} if repeats else {}), **shown[-1]})
    t = conn.execute("SELECT * FROM tasks WHERE title = 'call bob'").fetchone()
    assert (t["notes"], t["recur"], t["due_date"]) == ("about the leak", "weekly" if repeats else None, "2026-10-30")
    assert (t["project_id"], t["ground"], t["step"]) == (pid if file_to == "1" else None, int(file_to == "h0"), step)
    assert local(t["remind_at"]) == datetime(2026, 10, 23, 15, 0)
    assert {r["name"] for r in conn.execute("SELECT name FROM contexts c JOIN task_contexts x ON x.context_id = c.id "
                                            "WHERE x.task_id = ?", (t["id"],))} == {"home", "at-desk", "phone"}


def test_capture_with_its_boxes_left_blank(client, conn):
    r = client.post("/capture", data={"title": "plain", "remind_at": "", "new_context": ""}, follow_redirects=True)
    assert r.status_code == 200 and "reminder" not in r.get_data(as_text=True)
    assert db.inbox_tasks(conn)[0]["remind_at"] is None


def test_a_project_add_line_takes_a_bang_time(client, conn):
    pid = db.add_project(conn, "Kitchen")
    client.post("/capture", data={"project_id": str(pid), "title": "call plumber  !in 30 min"})
    t = db.project_tasks(conn, pid)[0]
    assert t["title"] == "call plumber" and t["remind_at"] == db.iso(NOW + timedelta(minutes=30))


@pytest.mark.parametrize("url, data, typed, title, due, rule, remind", [
    ("/capture", {}, "call back !tomorrow 3pm", "call back", None, None, datetime(2026, 10, 23, 15, 0)),
    ("/capture", {"due_date": "2026-10-30", "project_id": "h0", "step": "next"}, "call back !tomorrow 3pm", "call back", "2026-10-30", None, datetime(2026, 10, 23, 15, 0)),
    ("/capture", {}, "Cancel dashpass !04-15-2027 10am", "Cancel dashpass", None, None, datetime(2027, 4, 15, 10, 0)),
    ("/capture", {}, "pay rent *monthly !oct 30 9am ^nov 1", "pay rent", "2026-11-01", "monthly", datetime(2026, 10, 30, 9, 0)),  # any order
    ("/capture", {"project_id": "h0", "step": "next"}, "pay rent *monthly !oct 30 9am ^nov 1", "pay rent", "2026-11-01", "monthly", datetime(2026, 10, 30, 9, 0)),
    ("/capture", {}, "water plants *every 3 days", "water plants", "2026-10-22", "every 3 days", None),  # a repeat needs a date: today
])
def test_title_marks_set_their_fields(client, conn, url, data, typed, title, due, rule, remind):
    client.post(url, data={"title": typed, **data})
    t = conn.execute("SELECT * FROM tasks WHERE title = ?", (title,)).fetchone()
    assert (t["due_date"], t["recur"], t["remind_at"] and local(t["remind_at"])) == (due, rule, remind)


@pytest.mark.parametrize("title, flashed", [
    ("Yes! do it", None), ("wow !", None), ("!3pm", None),  # not a trailing " !time" after a title
    ("call back !blah", "Didn&#39;t understand reminder"), ("call back !yesterday", "has already passed"),
    ("call back !sometime next spring", "Didn&#39;t understand reminder"),  # several words too
    ("pay rent ^blah", "Didn&#39;t understand date"), ("pay rent *sometimes", "Didn&#39;t understand repeat rule"),
    ("a @ b", None), ("5 * 3", None), ("mail bob@x.com", None),
    ("Call ^home about taxes", "Didn&#39;t understand date"), ("fix it *really soon", "Didn&#39;t understand repeat rule"),
    ("walk @5km", "Didn&#39;t understand context"), ("call @home about taxes", "Didn&#39;t understand context"),
])
def test_an_unreadable_mark_stays_in_the_title_and_warns(client, conn, title, flashed):
    html = client.post("/capture", data={"title": title}, follow_redirects=True).get_data(as_text=True)
    t = conn.execute("SELECT * FROM tasks ORDER BY id DESC").fetchone()
    assert (t["title"], t["due_date"], t["recur"], t["remind_at"]) == (title, None, None, None)
    assert flashed in html if flashed else "understand" not in html and "has already passed" not in html


def test_every_add_line_warns_of_what_it_couldnt_read(client, conn):
    def warned(data):
        return client.post("/capture", data=data, headers={"X-Requested-With": "fetch"}).get_json()
    plain = warned({"title": "fine ^fri"})
    assert plain["warned"] is False and "understand" not in " ".join(plain["flashes"])
    for data, words in [({"title": "a ^fri ^sat"}, "Only one ^"), ({"title": "b", "remind_at": "blah"}, "understand reminder"),
                        ({"title": "c", "new_context": "5km"}, "understand context")]:
        r = warned(data)
        assert r["warned"] is True and words in " ".join(r["flashes"]), data
    assert db.inbox_tasks(conn)[2]["title"] == "a ^fri"  # the mark that couldn't apply stays in the title


def test_the_add_syntax_is_shown_where_tasks_are_added(client, conn):
    hint = "^fri due · *weekly repeat · !3pm remind"
    pid = db.add_project(conn, "P")
    for url in ("/inbox", "/next", "/waiting"):
        assert client.get(url).get_data(as_text=True).count(hint) == 2, url  # its add line, and the capture dialog
    assert client.get("/calendar").get_data(as_text=True).count(hint) == 3  # the day's dialog too
    assert client.get(f"/projects/{pid}?embed=overlay").get_data(as_text=True).count(hint) == 1  # in a frame: no dialog
    assert client.get("/projects").get_data(as_text=True).count(hint) == 1  # the dialog only
    assert "<kbd>@home</kbd>" in client.get("/next").get_data(as_text=True)  # the ? overlay


def test_capture_confirms_the_reminder(client, conn):
    html = client.post("/capture", data={"title": "call back !tomorrow 3pm"}, follow_redirects=True).get_data(as_text=True)
    assert "Added to the inbox: call back · reminder Fri Oct 23, 15:00" in html
    html = client.post("/capture", data={"title": "pay rent ^nov 1 *monthly"}, follow_redirects=True).get_data(as_text=True)
    assert "Added to the inbox: pay rent · due 2026-11-01 · ↻ monthly" in html


def test_the_task_page_title_keeps_its_bang(client, conn):
    tid = db.add_task(conn, "call", ground=1)
    client.post(f"/autosave/tasks/{tid}", data={"title": "call !3pm", "base_title": "call"})
    t = db.get_task(conn, tid)
    assert t["title"] == "call !3pm" and t["remind_at"] is None


def test_a_repeats_next_instance_has_no_reminder(conn):
    remind = db.iso(datetime(2026, 10, 28, 18, 0).astimezone())
    tid = db.add_task(conn, "bins", ground=1, recur="weekly", due_date="2026-10-29", remind_at=remind)
    new = db.get_task(conn, db.complete_task(conn, tid, TODAY))
    assert new["due_date"] == "2026-11-05" and new["remind_at"] is None


def test_new_items_go_to_the_top(client, conn):
    """Whatever arrives in a list (added, filed, moved there) shows first."""
    ids = seed(conn)
    client.post("/capture", data={"title": "fresh inbox"})
    assert db.inbox_tasks(conn)[0]["title"] == "fresh inbox"
    db.add_task(conn, "fresh wait", project_id=ids["active"], step="waiting")
    assert db.tasks_with_step(conn, "waiting")[0]["title"] == "fresh wait"
    db.add_task(conn, "fresh next", project_id=ids["stalled"], step="next")
    undated = [t["title"] for t in db.next_list(conn) if not t["due_date"]]
    assert undated[0] == "fresh next"
    db.add_task(conn, "fresh h0", ground=1, step="next")
    assert [t["title"] for t in db.next_list(conn) if not t["due_date"]][0] == "fresh h0"
    steps = lambda: [t["title"] for t in db.project_tasks(conn, ids["active"])]
    db.reorder_project(conn, ids["active"], [t["id"] for t in db.project_tasks(conn, ids["active"])])
    db.add_task(conn, "fresh step", step="later", project_id=ids["active"])
    assert steps()[1] == "fresh step"  # right under the pinned next action
    loose = db.add_task(conn, "loose")
    db.update_task(conn, loose, project_id=ids["active"])  # filed from the inbox
    assert steps()[1] == "loose"
    a = db.add_project(conn, "a")
    db.reorder_projects(conn, [p["id"] for p in db.projects(conn)])
    z = db.add_project(conn, "zzz")
    assert db.projects(conn)[0]["id"] == z
    db.close_project(conn, a, "done")
    db.revive_project(conn, a)
    assert db.projects(conn)[0]["id"] == a


# --- abandoned projects, inbox → reference -----------------------------------

def close_via(client, pid, close, **kw):
    """A project page's ✓ (done) or ✕ (abandoned)."""
    return client.post(f"/projects/{pid}/{'done' if close == 'done' else 'abandon'}", **kw)


@pytest.mark.parametrize("close", ["abandoned", "done"])
def test_closing_a_project_closes_its_open_steps_and_lists_it_on_done(client, conn, close):
    """Done and abandoned are the same but for the name: either closes the project with its open steps."""
    pid = db.add_project(conn, "Boat")
    a = db.add_task(conn, "a", step="next", project_id=pid, recur="weekly", due_date="2026-10-22")
    b = db.add_task(conn, "b", step="later", project_id=pid)
    done = db.add_task(conn, "finished", step="later", project_id=pid)
    db.complete_task(conn, done, TODAY)
    earlier = db.add_task(conn, "dropped before", step="later", project_id=pid)
    db.abandon_task(conn, earlier)
    client.post(f"/tasks/{a}/start")
    r = close_via(client, pid, close, headers={"Referer": f"/projects/{pid}"})
    assert r.headers["Location"] == f"/projects/{pid}"  # no jump
    p = db.get_project(conn, pid)
    assert p["state"] == close and p["completed_at"] and p["position"] is None
    assert [db.get_task(conn, i)["state"] for i in (a, b, done)] == [close, close, "done"]
    assert not db.project_tasks(conn, pid)  # a repeating step spawns no next instance
    assert db.timer_running(conn) is None and len(db.time_entries(conn)) == 1  # stopped, time kept
    # It leaves every list and picker, and Done lists it (not the steps it took down), revivable.
    assert ">Boat<" not in client.get("/projects").get_data(as_text=True)
    assert not [p for p in db.open_projects(conn) if p["id"] == pid]
    page = client.get("/done").get_data(as_text=True).split("<h2>Abandoned")[close == "abandoned"]
    assert "Boat" in page and f"/projects/{pid}/revive" in page and ">a<" not in page
    assert "Boat" in client.get("/projects?done=1").get_data(as_text=True)
    project_page = client.get(f"/projects/{pid}?done=1&embed=overlay").get_data(as_text=True)
    assert f"/projects/{pid}/revive" in project_page and f"/projects/{pid}/done" not in project_page
    assert f'href="/tasks/{a}"' in project_page and f"/tasks/{a}/revive" in project_page  # its steps, each revivable
    # Revive (Done's button, or the page's ↺): back with the steps it took down; one closed before stays closed.
    client.post(f"/projects/{pid}/revive")
    p = db.get_project(conn, pid)
    assert p["state"] == "open" and p["completed_at"] is None
    assert [(db.get_task(conn, i)["state"], db.get_task(conn, i)["step"]) for i in (a, b, done, earlier)] == [
        ("open", "later"), ("open", "later"), ("done", "later"), ("abandoned", "later")]


@pytest.mark.parametrize("close", ["abandoned", "done"])
def test_close_and_revive(client, conn, close):
    pid = db.add_project(conn, "P")
    page = client.post(f"/projects/{pid}/revive", follow_redirects=True).get_data(as_text=True)  # not closed: nothing happens
    assert db.get_project(conn, pid)["state"] == "open" and "Revived" not in page
    close_via(client, pid, close)
    assert close_via(client, pid, close).status_code == 400  # twice: still the first time
    first = db.get_project(conn, pid)["completed_at"]
    assert db.get_project(conn, pid)["state"] == close and first
    # A save of its page (no status) leaves it closed.
    client.post(f"/projects/{pid}", data={"title": "P", "outcome": "x"})
    assert db.get_project(conn, pid)["state"] == close
    # ✓ done marking its open steps abandoned revives the same way, with its steps.
    r = db.add_project(conn, "R")
    v = db.add_task(conn, "v", step="next", project_id=r)
    client.post(f"/projects/{r}/done", data={"steps": close})
    assert (db.get_project(conn, r)["state"], db.get_task(conn, v)["state"]) == ("done", close)
    page = client.post(f"/projects/{r}/revive", follow_redirects=True).get_data(as_text=True)
    assert db.get_project(conn, r)["state"] == "open" and db.get_task(conn, v)["state"] == "open"
    assert db.get_project(conn, r)["completed_at"] is None
    assert "Revived: pick its next action." in page
    assert client.post("/projects/999/revive").status_code == 404

@pytest.mark.parametrize("close", ["abandoned", "done"])
def test_reviving_one_step_of_a_closed_project_brings_the_project_back(client, conn, close):
    pid = db.add_project(conn, "P")
    t = db.add_task(conn, "t", step="next", project_id=pid)
    close_via(client, pid, close)
    client.post(f"/tasks/{t}/revive")
    p = db.get_project(conn, pid)
    assert (p["state"], p["completed_at"], p["stalled"]) == ("open", None, 1) and db.get_task(conn, t)["state"] == "open"
    assert db.projects(conn)[0]["id"] == pid  # on top of Projects, stalled until a next action is picked
    # So does an open task joining it.
    close_via(client, pid, close)
    a = db.add_task(conn, "a")
    assert client.post("/tasks/move", data={"id": a, "project_id": str(pid)}, headers=FETCH).status_code < 300  # with the unread flashes of the posts above
    assert db.get_project(conn, pid)["state"] == "open"
    # A closed task joining it doesn't.
    close_via(client, pid, close)
    c = db.add_task(conn, "c")
    db.complete_task(conn, c, TODAY)
    db.update_task(conn, c, project_id=pid)
    assert db.get_project(conn, pid)["state"] == close


@pytest.mark.parametrize("close", ["abandoned", "done"])
def test_task_page_of_a_closed_project_keeps_its_project(client, conn, close):
    pid = db.add_project(conn, "Gone")
    t = db.add_task(conn, "t", step="next", project_id=pid)
    close_via(client, pid, close)
    assert db.get_project(conn, pid)["state"] == close
    html = client.get(f"/tasks/{t}?embed=overlay").get_data(as_text=True)
    assert f'<option value="{pid}" selected>Gone</option>' in html
    client.post(f"/tasks/{t}", data={"title": "t", "project_id": str(pid)})
    assert db.get_task(conn, t)["project_id"] == pid


def test_inbox_item_dropped_on_reference_becomes_one(client, conn):
    a = db.add_task(conn, "wifi password", notes="hunter2")
    timed = db.add_task(conn, "timed")
    db.timer_start(conn, timed, NOW - timedelta(hours=1))
    db.timer_stop(conn, NOW)
    assert 'data-project="reference"' in client.get("/inbox").get_data(as_text=True)
    assert client.post("/tasks/move", data={"id": a, "project_id": "reference"}, headers=FETCH).status_code == 204
    assert [(r["title"], r["notes"]) for r in db.references(conn)] == [("wifi password", "hunter2")]
    assert db.get_task(conn, a) is None  # it isn't a task any more
    # One with time on it is abandoned instead, so its time stays.
    assert client.post("/tasks/move", data={"id": timed, "project_id": "reference"}, headers=FETCH).status_code == 204
    assert db.get_task(conn, timed)["state"] == "abandoned" and len(db.time_entries(conn)) == 1
    assert len(db.references(conn)) == 2
    # Not a finished one.
    filed = db.add_task(conn, "h", ground=1)
    db.complete_task(conn, filed, TODAY)
    assert client.post("/tasks/move", data={"id": filed, "project_id": "reference"}, headers=FETCH).status_code == 400
    assert len(db.references(conn)) == 2


def test_done_inbox_item_stays_out_of_h0(conn):
    """Done is abandoned by another name: a finished inbox item isn't filed anywhere, so it revives into the inbox."""
    t = db.add_task(conn, "loose end")
    new = db.add_task(conn, "loose repeat", recur="weekly")
    db.complete_task(conn, t, date(2026, 10, 22))
    instance = db.complete_task(conn, new, date(2026, 10, 22))
    assert (db.get_task(conn, t)["ground"], db.get_task(conn, t)["step"]) == (0, None)
    assert db.get_task(conn, instance)["inbox"]  # the next instance still waits in the inbox

def test_projects_tab_is_a_flat_list(client, conn):
    seed(conn)
    db.add_project(conn, "Desk")
    page = client.get("/projects").get_data(as_text=True)
    assert page.count('data-reorder="/projects/order"') == 1 and page.count("data-projects-list") == 1


def test_an_area_is_a_note_on_horizons(client, conn):
    ids = seed(conn)
    page = client.get(f"/horizons/{ids['area']}?embed=overlay").get_data(as_text=True)
    assert "Clean and calm" in page and "Archive" not in page and 'aria-label="Delete"' in page
    card = horizon_card(client.get("/horizons?level=area").get_data(as_text=True))[1]
    assert "⚠ Home</a>" in card and 'title="No standard"' in card
    assert "Ship the kitchen</a>" in card and ">vacuum</a>" in card  # what hangs under it
    assert "Clean and calm" not in card and 'class="balance unset"' in card  # its slider, not the notes' first line
    assert 'placeholder="Kept up when…"' in page
    client.post(f"/horizons/{ids['area']}", data={"title": "Home", "notes": "x", "outcome": " Tidy weekly "})
    assert db.get_horizon(conn, ids["area"])["outcome"] == "Tidy weekly"
    assert 'value="Tidy weekly"' in client.get(f"/horizons/{ids['area']}?embed=overlay").get_data(as_text=True)
    client.post(f"/horizons/{ids['area']}", data={"title": "Home", "notes": "x", "outcome": ""})  # blank clears it
    assert db.get_horizon(conn, ids["area"])["outcome"] is None
    goal = db.add_horizon(conn, "goal", "Tenure")
    assert 'placeholder="Done when…"' in client.get(f"/horizons/{goal}?embed=overlay").get_data(as_text=True)
    pid = db.horizons(conn)["purpose"][0]["id"]
    assert 'name="outcome"' not in client.get(f"/horizons/{pid}?embed=overlay").get_data(as_text=True)
    assert client.post(f"/horizons/{ids['area']}/delete").headers["Location"] == "/horizons?level=area"
    assert not db.get_horizon(conn, ids["area"])


def test_an_area_has_a_balance_meter(client, conn):
    """Each area is set from far too little (-3) through balanced (0) to far too much (3), on its page or on H2."""
    ids = seed(conn)
    area = ids["area"]
    assert 'class="balance' in client.get(f"/horizons/{area}?embed=overlay").get_data(as_text=True)
    assert client.post(f"/horizons/{area}/balance", data={"balance": "-2"}, headers={"X-Requested-With": "fetch"}).status_code == 204
    assert db.horizons(conn)["area"][0]["balance"] == -2
    page = client.get(f"/horizons/{area}?embed=overlay").get_data(as_text=True)
    assert 'value="-2"' in page and "Too little" in page
    card = horizon_card(client.get("/horizons?level=area").get_data(as_text=True))[1]
    assert f'data-url="/horizons/{area}/balance"' in card and 'value="-2"' in card and "Too little" in card
    for bad in ("4", "-4", "x"):
        assert client.post(f"/horizons/{area}/balance", data={"balance": bad}).status_code == 400
    goal = db.horizons(conn)["goal"][0]["id"]
    assert client.post(f"/horizons/{goal}/balance", data={"balance": "0"}).status_code == 400  # areas only
    assert 'class="balance' not in client.get(f"/horizons/{goal}?embed=overlay").get_data(as_text=True)
    client.post(f"/horizons/{area}/balance", data={"balance": ""})  # cleared
    assert db.horizons(conn)["area"][0]["balance"] is None
    client.post(f"/horizons/{area}/balance", data={"balance": "3"})
    client.post(f"/horizons/{area}/delete")
    assert not conn.execute("SELECT * FROM area_balance WHERE horizon_id = ?", (area,)).fetchall()


def chips(page):
    """The titles of a goal's or area's linked records, by kind: {"goal": [...], "project": [...], "task": [...]}."""
    out = {}
    for kind, body in re.findall(r'<form[^>]*class="chip[^"]*">\s*<input type="hidden" name="kind" value="(\w+)">(.*?)</form>', page, re.S):
        out.setdefault(kind, []).append(re.search(r'<a [^>]*>(?:⚠ )?([^<]*)</a>', body).group(1))
    return out


def test_horizons_link_up_and_down(client, conn):
    """Areas are the spine: a goal serves an area, a project or H0 action hangs under a goal or an area;
    one parent each, set only from the goal's or area's page."""
    ids = seed(conn)
    home, work, goal, kitchen, stalled = ids["area"], ids["work"], ids["goal"], ids["active"], ids["stalled"]
    page = lambda id: client.get(f"/horizons/{id}?embed=overlay").get_data(as_text=True)
    assert chips(page(home)) == {"goal": ["Ship the kitchen"], "task": ["vacuum"]}
    assert chips(page(goal)) == {"project": ["Kitchen"]} and f'<option value="{home}" selected>Serves Home</option>' in page(goal)
    assert chips(page(work)) == {"project": ["Stalled"], "task": ["descale kettle"]} and 'title="No next action, no desired outcome"' in page(work)
    assert "Stalled · now under Work</option>" in page(home)  # linking one here would move it
    link = lambda id, **f: client.post(f"/horizons/{id}/link", data=f, headers={"X-Requested-With": "fetch"})
    assert link(home, kind="project", add=stalled).status_code == 204  # moved: one parent
    assert chips(page(home))["project"] == ["Stalled"] and "project" not in chips(page(work))
    link(work, kind="project", remove=stalled)  # not here: nothing happens
    assert conn.execute("SELECT horizon_id FROM project_horizons WHERE project_id = ?", (stalled,)).fetchone()[0] == home
    link(home, kind="project", remove=stalled)
    assert "project" not in chips(page(home))
    link(work, kind="goal", add=goal)  # a goal's area, set from the area too
    assert db.get_horizon(conn, goal)["area_id"] == work
    client.post(f"/horizons/{goal}", data={"title": "Ship the kitchen", "notes": "", "area": ""})  # or its own page
    assert db.get_horizon(conn, goal)["area_id"] is None
    task = lambda title: conn.execute("SELECT id FROM tasks WHERE title = ?", (title,)).fetchone()[0]
    italian = task("learn Italian")
    for bad in (dict(kind="task", add=task("buy tiles")), dict(kind="task", add=task("inbox item")),  # no H0 tasks
                dict(kind="task", add=999), dict(kind="goal", add=home), dict(kind="bogus", add=1), dict(kind="project", add="x")):
        assert link(home, **bad).status_code == 400, bad
    assert link(goal, kind="task", add=ids["vacuum"]).status_code == 204  # an H0 action can serve a goal too
    assert chips(page(goal))["task"] == ["vacuum"] and "task" not in chips(page(home))
    link(home, kind="task", add=ids["vacuum"])
    assert link(goal, kind="goal", add=goal).status_code == 400
    purpose = db.horizons(conn)["purpose"][0]["id"]
    assert link(purpose, kind="project", add=kitchen).status_code == 400
    assert client.post(f"/horizons/{goal}", data={"title": "x", "notes": "", "area": str(goal)}).status_code == 400
    link(home, kind="task", add=italian)  # an H0 someday task can be linked, though the map shows next and waiting
    # A repeat's next instance stays under its area.
    new = db.complete_task(conn, ids["vacuum"], TODAY)
    assert conn.execute("SELECT area_id FROM task_areas WHERE task_id = ?", (new,)).fetchone()[0] == home
    # An area's vision line: only on the Vision card, which lists them under the vision.
    assert 'name="vision"' not in client.get(f"/horizons/{home}?embed=overlay").get_data(as_text=True)
    client.post(f"/horizons/{work}/vision", data={"vision": " Teaching what I love "})
    assert db.get_horizon(conn, work)["vision"] == "Teaching what I love"
    vision = client.get("/horizons?level=vision").get_data(as_text=True)
    assert ">A calm house we love</textarea>" in vision and ">Teaching what I love</textarea>" in vision
    assert f'action="/horizons/{work}/vision" data-background' in vision
    client.post(f"/horizons/{home}/vision", data={"vision": ""})  # blank clears it
    assert db.get_horizon(conn, home)["vision"] is None
    assert client.post(f"/horizons/{goal}/vision", data={"vision": "x"}).status_code == 400  # areas only
    # Deleting an area drops its links, not what hung from it.
    client.post(f"/horizons/{home}/delete")
    assert not conn.execute("SELECT * FROM task_areas WHERE area_id = ?", (home,)).fetchall()
    assert db.get_task(conn, ids["vacuum"])


def test_horizon_tree(client, conn):
    """What hangs under each goal and area, why one is ⚠, and every open project and H0 action with its parent."""
    ids = seed(conn)
    t = db.horizon_tree(conn)
    titles = lambda rows: [r["title"] for r in rows]
    (goal,), (home, work) = t["goals"], t["areas"]
    assert goal["h"]["title"] == "Ship the kitchen" and goal["area"] == "Home" and titles(goal["projects"]) == ["Kitchen"]
    assert goal["warning"] == "No desired outcome"  # Kitchen (open) moves it, it serves Home
    assert [g["h"]["title"] for g in home["goals"]] == ["Ship the kitchen"] and titles(home["tasks"]) == ["vacuum"]
    assert home["warning"] == "No standard" and titles(work["projects"]) == ["Stalled"]
    loose = lambda rows: {r["title"] for r in rows if r["horizon_id"] is None}
    assert loose(t["projects"]) == {"Waiting proj"}  # closed ones aren't there
    assert loose(t["tasks"]) == {"call mum", "Home: bins", "parcel from Ann", "measure wall", "Home: sort mail"}  # next and waiting H0 actions only
    assert "buy tiles" not in titles(t["tasks"])  # a project's steps aren't H0 actions
    # Nothing moving a goal: only an H0 waiting-for under it; then an H0 next action moves it, as any open project does.
    db.link_project(conn, ids["active"], None)
    parcel = conn.execute("SELECT id FROM tasks WHERE title = 'parcel from Ann'").fetchone()[0]
    db.link_task(conn, parcel, ids["goal"])
    assert db.horizon_tree(conn)["goals"][0]["warning"] == "Nothing moving it, No desired outcome"
    db.link_project(conn, ids["waiting"], ids["goal"])  # moved only by its waiting-for: still moving
    assert db.horizon_tree(conn)["goals"][0]["warning"] == "No desired outcome"
    db.link_project(conn, ids["waiting"], None)
    db.link_task(conn, parcel, None)
    db.link_task(conn, ids["vacuum"], ids["goal"])  # an H0 action can serve a goal too
    db.set_horizon_outcome(conn, ids["goal"], "Kitchen done")
    db.set_goal_area(conn, ids["goal"], None)
    t = db.horizon_tree(conn)
    assert t["goals"][0]["warning"] == "Serves no area" and titles(t["goals"][0]["tasks"]) == ["vacuum"]
    assert t["areas"][0]["warning"] == "Nothing under it, No standard"


def test_horizons_add_under_a_goal_or_area(client, conn):
    """A goal's or area's add line makes a project (active), an H0 next action or, under an area, a goal, linked
    there; the Projects, Actions and Goals cards' "Serves …" selects move one under another goal or area, or none."""
    ids = seed(conn)
    goal, home = ids["goal"], ids["area"]
    add = lambda id, **f: client.post(f"/horizons/{id}/add", data={"project_id": "h0", "step": "next", **f},
                                      headers={"Referer": "/horizons?level=goal"})  # an action's preset File to, Step
    r = add(goal, kind="project", title="Order cabinets")
    assert r.status_code == 302 and r.headers["Location"] == "/horizons?level=goal"  # stays on the card
    p = next(p for p in db.horizon_tree(conn)["projects"] if p["title"] == "Order cabinets")
    assert p["horizon_id"] == goal and db.get_project(conn, p["id"])["state"] == "open"
    add(goal, kind="action", title="Measure the wall @home")
    a = next(t for t in db.horizon_tree(conn)["tasks"] if t["title"] == "Measure the wall")
    assert a["horizon_id"] == goal and a["step"] == "next"
    assert db.get_task(conn, a["id"])["ground"] and db.get_task(conn, a["id"])["contexts"] == "home"
    # Filed elsewhere (its File to), it isn't H0, so it can't hang here: it says so
    r = add(goal, kind="action", title="Sand the wall", project_id=str(ids["active"]), step="later")
    t = conn.execute("SELECT * FROM tasks WHERE title = 'Sand the wall'").fetchone()
    assert (t["project_id"], t["step"]) == (ids["active"], "later") and "not under" in client.get(r.headers["Location"]).get_data(as_text=True)
    # It's a task add line: every task add form's fields, posted as on any other.
    add(goal, kind="action", title="Buy paint", category="Decor", notes="white", due_date="2027-01-05", context="home")
    t = db.get_task(conn, next(t["id"] for t in db.horizon_tree(conn)["tasks"] if t["title"] == "Decor: Buy paint"))
    assert (t["category"], t["notes"], t["due_date"], t["contexts"]) == ("Decor", "white", "2027-01-05", "home")
    add(home, kind="goal", title="Garden in bloom")
    g = next(g for g in db.horizons(conn)["goal"] if g["title"] == "Garden in bloom")
    assert g["area_id"] == home
    assert add(goal, kind="goal", title="x").status_code == 400  # a goal under a goal
    assert add(goal, kind="bogus", title="x").status_code == 400
    assert add(db.horizons(conn)["purpose"][0]["id"], kind="project", title="x").status_code == 400
    before = len(db.horizon_tree(conn)["projects"])
    add(goal, kind="project", title="  ")  # blank: nothing
    assert len(db.horizon_tree(conn)["projects"]) == before
    card = client.get("/horizons?level=goal").get_data(as_text=True)
    assert f'action="/horizons/{goal}/add"' in card and "Order cabinets" in card and "Measure the wall" in card
    under = re.search(rf'<form method="post" action="/horizons/{goal}/add".*?</form>', card, re.S).group(0)
    for field in ('name="category"', 'name="notes"', 'name="due_date"', 'name="recur"', 'name="remind_at"',
                  'name="context"', 'class="hint marks"'):
        assert field in under, field
    assert re.search(r'<div class="where">\s*<label>Kind <select name="kind">', under)  # the kind is its where column
    assert f'action="/horizons/{home}/add"' in client.get("/horizons?level=area").get_data(as_text=True)
    serve = lambda **f: client.post("/horizons/serve", data=f, headers={"X-Requested-With": "fetch"})
    assert serve(kind="project", id=ids["waiting"], horizon=home).status_code == 204
    assert db.horizon_links(conn, db.get_horizon(conn, home))["projects"][-1]["id"] == ids["waiting"]
    serve(kind="project", id=ids["waiting"], horizon="")
    assert not any(p["id"] == ids["waiting"] for p in db.horizon_links(conn, db.get_horizon(conn, home))["projects"])
    serve(kind="goal", id=goal, horizon=ids["work"])
    assert db.get_horizon(conn, goal)["area_id"] == ids["work"]
    for bad in (dict(kind="goal", id=goal, horizon=goal), dict(kind="task", id=ids["active"], horizon=home),
                dict(kind="bogus", id=1, horizon=home), dict(kind="project", id="x", horizon=home),
                dict(kind="project", id=ids["active"], horizon="x")):
        assert serve(**bad).status_code == 400, bad
    page = client.get("/horizons?level=ground").get_data(as_text=True)
    assert page.index("call mum") < page.index("vacuum")  # loose ones first
    assert f'<input type="hidden" name="id" value="{ids["vacuum"]}">' in page


def test_task_rows_show_their_project(client, conn):
    ids = seed(conn)
    db.add_task(conn, "grout", step="next", project_id=ids["active"])  # undated: on Next
    page = client.get("/next").get_data(as_text=True)
    assert f'<a class="proj" href="/projects/{ids["active"]}">Kitchen</a>' in page

def test_project_page_lists_its_abandoned_steps_below_completed(client, conn):
    pid = db.add_project(conn, "Garden")
    done = db.add_task(conn, "weeded", step="later", project_id=pid)
    db.complete_task(conn, done, TODAY)
    dropped = db.add_task(conn, "pond", step="later", project_id=pid)
    db.abandon_task(conn, dropped)
    page = client.get(f"/projects/{pid}?done=1&embed=overlay").get_data(as_text=True)
    completed, abandoned = page.split("<h2>Completed")[1].split("<h2>Abandoned")
    assert ">weeded<" in completed and ">pond<" not in completed
    assert ">pond<" in abandoned and f"/tasks/{dropped}/revive" in abandoned
    # Hidden with the completed ones; absent when there are none.
    assert "<h2>Abandoned" not in client.get(f"/projects/{pid}?embed=overlay").get_data(as_text=True)
    other = db.add_project(conn, "Empty")
    assert "<h2>Abandoned" not in client.get(f"/projects/{other}?done=1&embed=overlay").get_data(as_text=True)


# --- review fixes (2026-10-30) ---------------------------------------------

def test_cross_site_posts_are_refused(client, conn):
    tid = db.add_task(conn, "t", ground=1)
    assert client.post(f"/tasks/{tid}/delete", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert client.post(f"/tasks/{tid}/delete", headers={"Sec-Fetch-Site": "same-site"}).status_code == 403
    assert db.get_task(conn, tid)["state"] == "open"
    # The app's own pages, and clients that send neither header (ntfy's buttons), still work.
    assert client.post(f"/tasks/{tid}/snooze", headers={"Sec-Fetch-Site": "same-origin"}).status_code == 204
    assert client.post(f"/tasks/{tid}/complete", headers={"X-Requested-With": "fetch"}).status_code == 204
    assert client.get("/next", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 200  # links in are fine


def test_new_project_option_without_a_name_keeps_the_project(client, conn):
    pid = db.add_project(conn, "P")
    tid = db.add_task(conn, "t", project_id=pid)
    client.post(f"/tasks/{tid}", data={"project_id": "__new__", "new_project": "", "step": "waiting"})
    t = db.get_task(conn, tid)
    assert (t["project_id"], t["step"]) == (pid, "waiting")
    # A name left in the hidden box, then another project picked: the pick wins, and no project is made.
    other = db.add_project(conn, "Q")
    client.post(f"/tasks/{tid}", data={"project_id": other, "new_project": "stale"})
    assert db.get_task(conn, tid)["project_id"] == other
    assert not conn.execute("SELECT 1 FROM projects WHERE title = 'stale'").fetchone()


@pytest.mark.parametrize("step, lands", [("next", "later"), ("later", "later"), ("waiting", "waiting")])
def test_moving_a_step_to_another_project_lands_as_a_drag_does(client, conn, step, lands):
    a, b = db.add_project(conn, "A"), db.add_project(conn, "B")
    tid = db.add_task(conn, "t", project_id=a, step=step)
    client.post(f"/tasks/{tid}", data={"project_id": b, "step": step})  # the step select untouched
    assert (db.get_task(conn, tid)["project_id"], db.get_task(conn, tid)["step"]) == (b, lands)
    client.post(f"/tasks/{tid}", data={"project_id": a, "step": "next"})  # picked with it: a conscious choice
    assert (db.get_task(conn, tid)["project_id"], db.get_task(conn, tid)["step"]) == (a, "next")


def test_a_routes_writes_commit_together(client, conn, monkeypatch):
    def fail(*a, **k):
        raise RuntimeError
    monkeypatch.setattr(db, "timer_start", fail)
    with pytest.raises(RuntimeError):
        client.post("/timer/start", data={"title": "brand new"})
    assert not conn.execute("SELECT 1 FROM tasks WHERE title = 'brand new'").fetchone()
    *first, last = REVIEW_STEPS
    for step in first:
        client.post(f"/review/{step}")
    monkeypatch.setattr(db, "complete_review", fail)
    with pytest.raises(RuntimeError):
        client.post(f"/review/{last}")
    assert last not in db.review_checked(conn)


def test_a_task_finished_late_isnt_shown_as_overdue(client, conn):
    tid = db.add_task(conn, "late", ground=1, step="next", due_date="2026-10-01")
    assert 'class="task overdue" data-id="%d"' % tid in client.get("/calendar?view=agenda").get_data(as_text=True)
    db.complete_task(conn, tid, TODAY)
    assert 'class="task overdue"' not in client.get("/done").get_data(as_text=True)


def test_completing_a_repeat_twice_at_once_spawns_one_instance(client, conn, monkeypatch):
    tid = db.add_task(conn, "water", ground=1, recur="weekly", due_date="2026-10-01")
    stale = db.get_task(conn, tid)  # what a second, concurrent request read before the first wrote
    db.complete_task(conn, tid, TODAY)
    monkeypatch.setattr(db, "get_task", lambda c, id: stale)
    assert db.complete_task(conn, tid, TODAY) is None
    monkeypatch.undo()
    assert conn.execute("SELECT count(*) FROM tasks WHERE title = 'water'").fetchone()[0] == 2


def test_a_failed_complete_changes_nothing(client, conn, monkeypatch):
    tid = db.add_task(conn, "water", ground=1, recur="weekly", due_date="2026-10-01")

    def boom(*a, **k):
        raise RuntimeError("disk full")
    monkeypatch.setattr(db, "add_task", boom)
    with pytest.raises(RuntimeError):
        db.complete_task(conn, tid, TODAY)
    monkeypatch.undo()
    other = db.connect(app.config["DB_PATH"])
    assert db.get_task(other, tid)["state"] == "open"


def test_record_page_selects_leave_title_and_notes_to_autosave(client, conn):
    """A select on a task or project page submits its whole form; a stale tab's title and notes mustn't overwrite
    edits saved elsewhere. Autosave (with its conflict check) owns them."""
    pid = db.add_project(conn, "P", notes="new elsewhere")
    tid = db.add_task(conn, "t", project_id=pid, notes="new elsewhere")
    client.post(f"/tasks/{tid}", data={"title": "stale", "notes": "stale", "step": "waiting"})
    client.post(f"/projects/{pid}", data={"title": "stale", "notes": "stale", "outcome": "fixed"})
    t, p = db.get_task(conn, tid), db.get_project(conn, pid)
    assert (t["title"], t["notes"], t["step"]) == ("t", "new elsewhere", "waiting")
    assert (p["title"], p["notes"], p["outcome"]) == ("P", "new elsewhere", "fixed")


def test_connect_creates_the_schema_once_per_file(tmp_path):
    path = str(tmp_path / "x.db")
    db.connect(path).close()
    c = db.connect(path)
    assert c.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
    c.close()
    os.remove(path)  # a file replaced (a restore, a fresh test DB) gets its schema again
    assert db.horizons(db.connect(path))["purpose"]


def test_nav_partial_has_the_counts(client, conn):
    seed(conn)
    html = client.get("/nav").get_data(as_text=True)
    assert html.lstrip().startswith("<nav") and "badge" in html and "<main" not in html


def test_every_project_step_and_listed_project_has_a_position(client, conn):
    """Lists sort by position alone, so nothing may leave one without (done and abandoned projects aren't listed)."""
    seed(conn)
    assert not conn.execute("SELECT 1 FROM tasks WHERE project_id IS NOT NULL AND position IS NULL").fetchone()
    assert not conn.execute("SELECT 1 FROM projects WHERE state = 'open' AND position IS NULL").fetchone()


def test_the_task_pages_project_link_stands_out(client, conn):
    pid = db.add_project(conn, "P")
    tid = db.add_task(conn, "step", project_id=pid)
    assert f'class="open-project" href="/projects/{pid}"' in client.get(f"/tasks/{tid}?embed=overlay").get_data(as_text=True)


def test_h0_tasks_need_no_date(client, conn):
    """H0 tasks are dated only when given one: made there, moved there, revived, or their date cleared."""
    client.post("/capture", data={"title": "captured", "project_id": "h0"})
    client.post("/capture", data={"step": "next", "title": "calendar added", "project_id": "h0"})
    client.post("/someday/add", data={"title": "idea"})
    for title in ("captured", "calendar added", "idea"):
        assert conn.execute("SELECT due_date FROM tasks WHERE title = ?", (title,)).fetchone()[0] is None, title
    inbox = db.add_task(conn, "filed")
    client.post("/tasks/move", data={"id": inbox, "project_id": "h0"}, headers={"X-Requested-With": "fetch"})
    assert db.get_task(conn, inbox)["due_date"] is None
    picked = db.add_task(conn, "picked")
    client.post(f"/tasks/{picked}", data={"project_id": "h0"})
    assert db.get_task(conn, picked)["due_date"] is None
    dated = db.add_task(conn, "dated", ground=1, due_date="2026-11-05", today=TODAY)
    client.post(f"/tasks/{dated}", data={"due_date": ""}, headers={"X-Requested-With": "fetch"})
    assert db.get_task(conn, dated)["due_date"] is None
    db.abandon_task(conn, dated)
    db.revive_task(conn, dated)
    assert db.get_task(conn, dated)["due_date"] is None
    assert ">dated<" in client.get("/next").get_data(as_text=True)  # undated again: on Next


def test_several_tasks_move_together(client, conn):
    """Shift-selected rows dragged at once: one request, one transaction, in the page's order."""
    a, b, c = db.add_task(conn, "a"), db.add_task(conn, "b"), db.add_task(conn, "c")
    pid = db.add_project(conn, "P")
    db.add_task(conn, "p next", project_id=pid, step="next")
    assert client.post("/tasks/move", data={"id": [a, b], "project_id": str(pid)}, headers=FETCH).status_code == 204
    assert [t["title"] for t in db.project_tasks(conn, pid)] == ["p next", "a", "b"]
    assert db.get_task(conn, c)["inbox"]
    # A new project is made once for all of them.
    d = db.add_task(conn, "d")
    assert client.post("/tasks/move", data={"id": [c, d], "new_project": "Fresh"}, headers=FETCH).status_code == 204
    assert db.get_task(conn, c)["project_id"] == db.get_task(conn, d)["project_id"]
    assert sum(p["title"] == "Fresh" for p in db.open_projects(conn)) == 1
    # One that's no longer open: nothing moves.
    db.complete_task(conn, c, TODAY)
    assert client.post("/tasks/move", data={"id": [d, c], "project_id": "h0"}, headers=FETCH).status_code == 400
    assert not db.get_task(conn, d)["ground"]
    # To Reference, each becomes an item.
    e, f = db.add_task(conn, "e"), db.add_task(conn, "f")
    assert client.post("/tasks/move", data={"id": [e, f], "project_id": "reference"}, headers=FETCH).status_code == 204
    assert {"e", "f"} <= {r["title"] for r in db.references(conn)} and not db.get_task(conn, e)


# --- someday / maybe, the tickler, the full weekly review ------------------

def card(html, step):
    """A review step's card."""
    return re.search(rf'<li id="{step}".*?</li>\s*(?=<li id=|</ol>)', html, re.S).group(0)


def test_review_starts_from_whats_captured():
    """Allen's get current (split into actions and plans, from the inbox) first, get creative, get clear last."""
    assert [p for p, _ in REVIEW_PHASES] == ["Actions", "Plans", "Ideas", "Loose ends"]
    assert REVIEW_STEPS == ("inbox", "overdue", "nexts", "waiting", "ahead", "projects", "checklists",
                            "someday", "creative", "horizons", "collect", "sweep")


def test_review_projects_step(client, conn):
    seen = db.add_project(conn, "seen")
    db.add_task(conn, "paint", step="next", project_id=seen)
    db.add_task(conn, "sand", step="next", project_id=seen)
    db.add_task(conn, "prime", step="later", project_id=seen)
    db.set_project_outcome(conn, seen, "fence painted")
    db.mark_reviewed(conn, seen, NOW - timedelta(days=1))
    stuck = db.add_project(conn, "stuck")
    db.set_project_outcome(conn, stuck, "unstuck")
    vague = db.add_project(conn, "vague")
    db.add_task(conn, "think", step="next", project_id=vague)
    fresh = db.add_project(conn, "fresh")
    db.set_project_outcome(conn, fresh, "fresh start")
    db.add_task(conn, "call", step="next", project_id=fresh)
    parked = db.add_project(conn, "parked")
    db.set_project_outcome(conn, parked, "reply in")
    db.add_task(conn, "permit from council", step="waiting", project_id=parked)
    html = client.get("/review?step=projects").get_data(as_text=True)
    c = card(html, "projects")
    # Flagged first, then in Projects' order (newest on top): a ✓ never moves a row, so the list stays put.
    assert re.findall(r'href="/projects/\d+"[^>]*>(?:⚠ )?([^<]*)</a>', c) == ["vague", "stuck", "parked", "fresh", "seen"]
    assert c.count('class="icon seen"') == 1  # seen's ✓, reviewed this week, is marked
    assert '"No next action">⚠ stuck' in c and '"No desired outcome">⚠ vague' in c
    assert "→ fence painted" in c and all(t in c for t in ("paint", "sand", "call")) and "prime" not in c  # next actions
    assert "permit from council" in c  # and waiting-fors, not later steps
    assert 'Projects<span class="n">4</span>' in html  # not looked at this week, counted in the step list
    assert f'action="/projects/{stuck}/reviewed"' in c
    r = client.post(f"/projects/{stuck}/reviewed", headers={"Referer": "/review?step=projects"})
    assert r.status_code == 302 and r.location.endswith("/review?step=projects")
    assert db.get_project(conn, stuck)["reviewed_at"] == db.iso(NOW)
    assert client.post(f"/projects/{fresh}/reviewed", headers=FETCH).json == {"seen": True, "ago": "today"}  # for app.js
    assert db.get_project(conn, fresh)["reviewed_at"] == db.iso(NOW)
    # A blue ✓ again undoes it: the review before comes back, or none.
    assert client.post(f"/projects/{seen}/reviewed", headers=FETCH).json == {"seen": False, "ago": "never"}
    assert db.get_project(conn, seen)["reviewed_at"] is None  # its only review was this week's
    client.post(f"/projects/{fresh}/reviewed", headers=FETCH)
    assert db.get_project(conn, fresh)["reviewed_at"] is None
    assert client.post("/projects/999/reviewed").status_code == 404


def test_review_checklists_and_new_ideas(client, conn):
    pack = db.add_reference(conn, "Packing", notes="- [ ] passport\n- [x] charger")
    db.add_reference(conn, "Plumber", notes="call Sam - [ ] not a line")
    assert [r["title"] for r in db.checklists(conn)] == ["Packing"]
    c = card(client.get("/review?step=checklists").get_data(as_text=True), "checklists")
    assert f'href="/reference/{pack}"' in c and "Plumber" not in c
    html = client.get("/review?step=creative").get_data(as_text=True)  # the add line, above the deck
    assert html.index('action="/someday/add"') < html.index('<ol class="deck') and 'name="kind"' not in html
    assert 'action="/someday/add"' not in client.get("/review?step=someday").get_data(as_text=True)
    r = client.post("/someday/add", data={"title": "learn Italian"}, headers={"Referer": "/review?step=creative"})
    assert r.location.endswith("/review?step=creative") and db.someday_tasks(conn)[0]["title"] == "learn Italian"


def test_a_checklist_line_may_end_at_its_box(conn):
    db.add_reference(conn, "Bare", notes="- [ ]\n- [x]")
    assert [r["title"] for r in db.checklists(conn)] == ["Bare"]


def test_projects_know_when_they_are_stalled(conn):
    """Stalled: open with neither a next action nor a waiting-for. A later step alone doesn't move a project."""
    stuck, going = db.add_project(conn, "stuck"), db.add_project(conn, "going")
    db.add_task(conn, "someday maybe", step="later", project_id=stuck)
    db.add_task(conn, "paint", step="next", project_id=going)
    parked = db.add_project(conn, "parked")
    db.add_task(conn, "reply from Ann", step="waiting", project_id=parked)
    closed = db.add_project(conn, "closed")
    db.close_project(conn, closed, "done")
    rows = {p["title"]: p for p in db.projects(conn)}
    assert (rows["stuck"]["stalled"], rows["going"]["stalled"], rows["parked"]["stalled"]) == (1, 0, 0)
    assert [p["id"] for p in db.stalled_projects(conn)] == [stuck]
    assert db.get_project(conn, closed)["stalled"] == 0


def test_someday_hides_what_is_tickled_to_a_later_date(client, conn):
    seed(conn)
    html = client.get("/someday").get_data(as_text=True).split('class="drop-panel"')[0]
    assert "write a book" not in html  # out of sight until its date
    assert ">sail<" in html  # its date has come: shown (and in the Inbox)
    assert ">learn Italian<" in html
    assert re.search(r'href="/someday\?tickled=1" title="1 [^"]*">Show tickled<', html)  # tasks only
    shown = client.get("/someday?tickled=1").get_data(as_text=True)
    assert "write a book" in shown and re.search(r'href="/someday"[^>]*>Hide tickled<', shown)


def test_someday_bands_by_category(client, conn):
    # One band per category, A to Z whatever the case, "Other" (no category) last, apart from a category named so; a
    # row shows its bare title.
    for title, cat in [("lathe", "workshop"), ("rumi", "Books"), ("kite", None), ("bench", "Workshop"), ("dune", "books"), ("plan", "other")]:
        db.add_task(conn, title, ground=1, step="someday", category=cat, today=TODAY)
    html = client.get("/someday").get_data(as_text=True).split('class="drop-panel"')[0]
    bands = re.findall(r'data-band="([^"]+)" open>\s*<summary>([^<]+) <b>(\d+)</b>', html)
    assert bands == [("c:books", "Books", "2"), ("c:other", "Other", "1"), ("c:workshop", "Workshop", "2"), ("none", "Other", "1")]
    books = html.split('data-band="c:books"')[1].split("</details>")[0]
    assert ">dune<" in books and ">rumi<" in books and "Books:" not in books
    assert books.index(">dune<") < books.index(">rumi<")  # the list's own order: newest on top
    assert html.count('data-reorder="/tasks/order"') == 4  # each band is dragged in on its own


def test_h0_tasks_can_be_someday(client, conn):
    t = db.add_task(conn, "learn Italian", ground=1, step="someday", today=TODAY)
    assert (db.get_task(conn, t)["step"], db.get_task(conn, t)["due_date"]) == ("someday", None)  # not dated: no tickler
    # Not on H0 or in its count; on Someday and in its count.
    assert t not in [x["id"] for x in h0_next(conn)] and db.counts(conn, TODAY)["someday"] == 1
    html = client.get(f"/tasks/{t}?embed=overlay").get_data(as_text=True)
    assert "<option selected>someday</option>" in html and ">Tickler</span>" in html
    # Becoming someday drops a date already come (it would be back in the Inbox at once), keeps one to come.
    n = db.add_task(conn, "call", ground=1, due_date=TODAY.isoformat(), today=TODAY)
    client.post(f"/tasks/{n}", data={"step": "someday"})
    assert (db.get_task(conn, n)["step"], db.get_task(conn, n)["due_date"]) == ("someday", None)
    later = db.add_task(conn, "paint", ground=1, due_date="2026-12-01", today=TODAY)
    db.update_task(conn, later, step="someday", today=TODAY)
    assert db.get_task(conn, later)["due_date"] == "2026-12-01"
    client.post(f"/tasks/{n}", data={"step": "next"})  # committed to: an H0 next action, still undated
    assert (db.get_task(conn, n)["step"], db.get_task(conn, n)["due_date"]) == ("next", None)
    # Someday is H0's only: a project step can't be, and one filed from someday is a later step.
    p = db.add_project(conn, "Boat")
    assert db.get_task(conn, db.add_task(conn, "x", project_id=p, step="someday"))["step"] == "later"
    client.post(f"/tasks/{t}", data={"project_id": str(p), "step": "someday"})
    assert (db.get_task(conn, t)["project_id"], db.get_task(conn, t)["step"], db.get_task(conn, t)["ground"]) == (p, "later", 0)
    with pytest.raises(sqlite3.IntegrityError):  # the schema says so too
        conn.execute("UPDATE tasks SET step = 'someday', ground = 0 WHERE id = ?", (t,))


def test_new_ideas_add_line_makes_a_someday_task(client, conn):
    r = client.post("/someday/add", data={"title": "learn Italian ^dec 1"})
    assert r.headers["Location"].endswith("/someday")
    t = db.someday_tasks(conn)[0]
    assert (t["title"], t["ground"], t["step"], t["tickle_on"]) == ("learn Italian", 1, "someday", "2026-12-01")
    client.post("/someday/add", data={"title": "  "})
    assert len(db.someday_tasks(conn)) == 1
    html = client.get("/someday?tickled=1").get_data(as_text=True)
    assert f'href="/tasks/{t["id"]}"' in html and 'class="drop-panel"' in html  # drag one to commit to it


@pytest.mark.parametrize("step", ["someday", "waiting"])
def test_someday_and_waiting_task_pages_disable_repeats_and_keep_the_rule(client, conn, step):
    t = db.add_task(conn, "idea", ground=1, step=step, recur="weekly", due_date="2026-12-01")
    recur_box = lambda: re.search(r'<input name="recur"[^>]*>', client.get(f"/tasks/{t}?embed=overlay").get_data(as_text=True))[0]
    assert 'value="weekly"' in recur_box() and " disabled" in recur_box()
    client.post(f"/tasks/{t}", data={"due_date": "2026-12-01", "step": step, "project_id": "h0"})
    assert db.get_task(conn, t)["recur"] == "weekly"  # a disabled box isn't posted: the rule stays
    client.post(f"/tasks/{t}", data={"due_date": "2026-12-01", "step": "next", "project_id": "h0"})
    assert " disabled" not in recur_box()


def test_tasks_move_to_and_from_someday(client, conn):
    p = db.add_project(conn, "Boat")
    a = db.add_task(conn, "a", notes="x", recur="weekly", due_date="2026-12-01")
    b = db.add_task(conn, "b", project_id=p, step="next")
    html = client.get("/inbox").get_data(as_text=True)
    assert html.count('data-project="someday"') == 1  # one target, beside H0
    assert client.post("/tasks/move", data={"id": [a, b], "project_id": "someday"}, headers=FETCH).status_code == 204
    for id in (a, b):  # kept whole: notes, dates and repeats come along
        t = db.get_task(conn, id)
        assert (t["ground"], t["project_id"], t["step"], t["state"]) == (1, None, "someday", "open")
    assert (db.get_task(conn, a)["notes"], db.get_task(conn, a)["due_date"]) == ("x", "2026-12-01")
    assert 'data-project="someday"' not in client.get("/someday?tickled=1").get_data(as_text=True)  # already there
    client.post("/tasks/move", data={"id": a, "project_id": "h0"}, headers=FETCH)  # committed to, at ground level
    assert db.get_task(conn, a)["step"] == "next"
    client.post("/tasks/move", data={"id": b, "project_id": str(p)}, headers=FETCH)  # or as a project's step
    assert (db.get_task(conn, b)["step"], db.get_task(conn, b)["ground"]) == ("later", 0)
    # A tickled one (back in the Inbox) goes back to sleep, undated, from the drop panel's Someday as from the nav's.
    for drop in (lambda id: client.post("/tasks/move", data={"id": id, "project_id": "someday"}, headers=FETCH),
                 lambda id: client.post("/tasks/to/someday", data={"id": id}, headers=FETCH)):
        tickled = someday(conn, "tickled", "2026-10-20")
        assert drop(tickled).status_code == 204
        t = db.get_task(conn, tickled)
        assert (t["step"], t["due_date"]) == ("someday", None) and tickled not in [x["id"] for x in db.inbox_list(conn, TODAY)]
    # Committed to from the Inbox, its tickler (not a due date) goes too, so it isn't overdue at once: on Next, or in a project.
    for target in ("h0", str(p)):
        tickled = someday(conn, "tickled", "2026-10-20")
        client.post("/tasks/move", data={"id": tickled, "project_id": target}, headers=FETCH)
        assert db.get_task(conn, tickled)["due_date"] is None
        assert tickled not in [x["id"] for x in db.agenda(conn, TODAY)]


def test_tickled_tasks_come_back_to_the_inbox(client, conn):
    due = someday(conn, "learn Italian", "2026-10-22")
    later = someday(conn, "read Dune", "2026-11-01")
    plain = db.add_task(conn, "sail", ground=1, step="someday")
    item = db.add_task(conn, "call plumber")
    # One task list, the same rows as everywhere: tickled someday tasks first, then the inbox items.
    assert [t["title"] for t in db.inbox_list(conn, TODAY)] == ["learn Italian", "call plumber"]
    assert db.counts(conn, TODAY)["inbox"] == 2
    html = client.get("/inbox").get_data(as_text=True)
    assert len(re.findall(r'<ul class="tasks', html.split("<main")[1].split('class="drop-panel')[0])) == 1
    row = re.search(rf'<li class="task[^"]*" data-id="{due}".*?</li>', html, re.S).group(0)
    assert 'class="grip"' in row and 'class="done"' in row and 'class="start"' in row  # ticks, drags, times
    assert f'action="/tasks/{due}/to-inbox"' in row and "H0 · someday" not in html  # ↩ clears it into a plain item
    assert f'href="/tasks/{later}"' not in html and f'href="/tasks/{plain}"' not in html
    # A mixed drag saves each list's own order: the inbox items' and the someday tasks'.
    other = someday(conn, "old idea", "2026-10-01")
    second = db.add_task(conn, "buy milk")
    assert [t["title"] for t in db.inbox_list(conn, TODAY)] == ["old idea", "learn Italian", "buy milk", "call plumber"]
    client.post("/tasks/order", data={"ids": f"{item},{due},{second},{other}"}, headers=FETCH)
    assert [t["title"] for t in db.inbox_list(conn, TODAY)] == ["learn Italian", "old idea", "call plumber", "buy milk"]
    client.post(f"/tasks/{due}", data={"step": "next"})  # a task leaves the list by its date or its step
    assert due not in [t["id"] for t in db.inbox_list(conn, TODAY)]


def test_review_someday_step_lists_tasks_and_hides_tickled_ones(client, conn):
    old = db.add_task(conn, "old task", ground=1, step="someday")
    db.mark_reviewed(conn, old, NOW - timedelta(days=40), table="task")
    never = db.add_task(conn, "never task", ground=1, step="someday")
    someday(conn, "hidden task", "2026-12-01")
    back = someday(conn, "back task", "2026-10-22")
    db.mark_reviewed(conn, back, NOW - timedelta(days=3), table="task")
    html = client.get("/review?step=someday").get_data(as_text=True)
    c = card(html, "someday")
    # In Someday's order (new on top), whenever each was reviewed: a ✓ never moves a row.
    assert re.findall(r'href="/tasks/\d+">([^<]*)</a>', c) == ["back task", "never task", "old task"]
    assert c.count('class="icon seen"') == 1  # back task's ✓, reviewed this week
    assert all(w in c for w in ("never", "5w ago", "3d ago"))
    assert 'href="/someday"' in c and "/projects/" not in c and "<h3>" not in c
    assert "hidden task" not in c and 'Someday / maybe<span class="n">2</span>' in html
    r = client.post(f"/tasks/{never}/reviewed", headers={"Referer": "/review?step=someday"})
    assert r.location.endswith("/review?step=someday")
    assert next(t for t in db.someday_tasks(conn) if t["id"] == never)["reviewed_at"] == db.iso(NOW)
    assert client.post(f"/tasks/{old}/reviewed", headers=FETCH).json == {"seen": True, "ago": "today"}  # for app.js
    reviewed = lambda id: next(t for t in db.someday_tasks(conn) if t["id"] == id)["reviewed_at"]
    assert reviewed(old) == db.iso(NOW)
    assert client.post(f"/tasks/{old}/reviewed", headers=FETCH).json == {"seen": False, "ago": "5w ago"}  # undone
    assert reviewed(old) == db.iso(NOW - timedelta(days=40))
    client.post(f"/tasks/{old}/reviewed", headers=FETCH)  # and redoes it
    assert reviewed(old) == db.iso(NOW)
    assert client.post("/tasks/999/reviewed").status_code == 404


def test_someday_tasks_are_searchable(client, conn):
    t = db.add_task(conn, "learn Italian", notes="grammar", ground=1, step="someday")
    html = client.get("/search?q=grammar").get_data(as_text=True)
    assert "<h2>Someday / maybe</h2>" in html and f"/tasks/{t}" in html
    assert any(s["url"] == f"/tasks/{t}" and s["kind"] == "someday" for s in client.get("/search/suggest?q=italian").json)


def test_suggest_and_search_list_a_repeat_once(client, conn):
    """A daily task leaves a done copy each day; they mustn't crowd the suggestions or the done results."""
    t = db.add_task(conn, "take vitamins", ground=1, recur="daily")
    for _ in range(12):
        t = db.complete_task(conn, t, TODAY)
    kinds = [s["kind"] for s in client.get("/search/suggest?q=vitamins").get_json()]
    assert kinds == ["next", "done"]
    assert len(db.search(conn, "vitamins")["done"]) == 1


def test_save_text_conflict_keeps_an_outer_transactions_writes(conn):
    tid = db.add_task(conn, "a", ground=1)
    other = db.add_task(conn, "b", ground=1)
    with db.transaction(conn):
        db.update_task(conn, other, title="b2")
        assert db.save_text(conn, "tasks", tid, {"title": "mine"}, {"title": "stale"}) is not None
    assert db.get_task(conn, other)["title"] == "b2" and db.get_task(conn, tid)["title"] == "a"


def test_an_embedded_task_page_has_no_chrome(client, conn):
    tid = db.add_task(conn, "x", ground=1)
    html = client.get(f"/tasks/{tid}?embed=overlay").get_data(as_text=True)
    assert "<nav" not in html and 'class="bar"' not in html and "capture-dialog" not in html
    assert 'name="title"' in html


# --- contexts --------------------------------------------------------------

def names(conn, title):
    """The contexts of the open task with this title."""
    t = conn.execute("SELECT id FROM tasks WHERE title = ? AND state = 'open'", (title,)).fetchone()
    return sorted((db.get_task(conn, t["id"])["contexts"] or "").split())


def test_title_mark_sets_contexts(client, conn):
    r = client.post("/capture", data={"title": "call bob @home ^fri @phone"}, follow_redirects=True)
    assert names(conn, "call bob") == ["home", "phone"] and db.inbox_tasks(conn)[0]["due_date"]
    assert "@home" in r.get_data(as_text=True) and "@phone" in r.get_data(as_text=True)  # capture's flash echoes it
    client.post("/capture", data={"title": "other @HOME"})  # one context whatever the case: the first spelling stays
    assert names(conn, "other") == ["home"] and len(db.contexts(conn)) == 2
    for title in ("walk @5km", "call @home about taxes", "see @/notes", "@home", "mail bob@x"):  # none is a context
        client.post("/capture", data={"title": title})
        assert names(conn, title) == [], title
    pid = db.add_project(conn, "P")
    client.post("/capture", data={"project_id": str(pid), "title": "step @desk"})
    client.post("/someday/add", data={"title": "s @desk"})
    client.post("/capture", data={"step": "next", "title": "c @desk", "due_date": "2026-10-23", "project_id": "h0"})
    assert all(names(conn, t) == ["desk"] for t in ("step", "s", "c"))
    # The task page's title stays as typed; a repeat's next instance keeps its contexts; a revived task too.
    tid = db.add_task(conn, "weekly @x", contexts=["gym"], ground=1, step="next", recur="weekly", due_date="2026-10-22")
    client.post(f"/tasks/{tid}", data={"title": "weekly @x"})
    assert db.get_task(conn, tid)["contexts"] == "gym"
    db.complete_task(conn, tid, TODAY)
    assert names(conn, "weekly @x") == ["gym"]
    db.revive_task(conn, tid)
    assert db.get_task(conn, tid)["contexts"] == "gym"


def test_task_page_picks_contexts(client, conn):
    tid = db.add_task(conn, "t", contexts=["home"])
    db.add_task(conn, "u", contexts=["desk"])
    html = client.get(f"/tasks/{tid}?embed=overlay").get_data(as_text=True)
    assert re.search(r'name="context" value="home" checked', html) and re.search(r'name="context" value="desk">', html)
    assert 'name="new_context"' in html
    fetch = {"X-Requested-With": "fetch"}
    assert client.post(f"/tasks/{tid}/contexts", data={"context": ["desk"], "new_context": "@deep work"},
                       headers=fetch).status_code == 204  # one word, however it's typed
    assert sorted(db.get_task(conn, tid)["contexts"].split()) == ["deep-work", "desk"]
    assert client.post(f"/tasks/{tid}/contexts", headers=fetch).status_code == 204
    assert db.get_task(conn, tid)["contexts"] is None
    assert [x["name"] for x in db.contexts(conn)][0] == "deep-work"  # kept, and new ones on top
    assert client.post("/tasks/999/contexts", headers=fetch).status_code == 404
    assert "@desk" in client.get("/inbox").get_data(as_text=True)  # the row shows them


def test_context_filter_is_global_but_for_the_working_lists_only(client, conn):
    ids = seed(conn)
    x = {r["name"]: r["id"] for r in db.contexts(conn)}
    main = lambda url: client.get(url).get_data(as_text=True).split("<main>")[1]  # the timer's pill names "call mum" too
    client.set_cookie("contexts", str(x["morning"]))
    next_html = main("/next")
    assert ">measure wall<" in next_html and ">Home: sort mail<" not in next_html
    assert 'class="ctx-filter"' in next_html and "@morning" in next_html
    assert ">parcel from Ann<" not in main("/waiting")
    someday = main("/someday?tickled=1")  # not filtered: Someday doesn't need it, though "learn Italian" keeps morning
    assert ">learn Italian<" in someday and ">write a book<" in someday and 'class="ctx-filter"' not in someday
    cal = main("/calendar?m=2026-10")
    assert ">buy tiles<" in cal and "call mum<" not in cal
    # Several checked: any of them. A deleted context's id means nothing; none left, no filter.
    client.set_cookie("contexts", f"{x['morning']}-{x['errands']}-999")
    html = main("/waiting")
    assert ">parcel from Ann<" in html and ">quote from Bob<" not in html
    client.set_cookie("contexts", "999")
    assert ">Home: sort mail<" in main("/next")
    # Not on the inbox (where everything lands), the project pages, the review or Done; their counts are the whole truth.
    client.set_cookie("contexts", str(x["errands"]))
    assert ">inbox item<" in main("/inbox")
    assert ">lay tiles<" in main(f"/projects/{ids['active']}?embed=overlay")
    assert ">Home: sort mail<" in main("/review?step=nexts")
    assert 'class="ctx-filter"' not in main("/inbox")
    assert 'class="ctx-filter"' not in main("/projects")
    # The chip's quick menu is on the filtered pages only; with no filter the chip is a quiet @.
    assert 'class="ctx-menu"' in client.get("/next").get_data(as_text=True)
    assert 'class="ctx-menu"' not in client.get("/inbox").get_data(as_text=True)
    client.delete_cookie("contexts")
    assert 'class="ctx-open idle"' in main("/waiting")
    # Its counts are the page's own tasks in each context, filtered out or not; a task elsewhere doesn't count.
    db.add_task(conn, "solo inbox", contexts=["solo"])
    db.add_task(conn, "solo next", ground=1, step="next", contexts=["solo"])
    count = lambda html: re.search(r'@solo</span><span class="count"[^>]*>(\d*)<', html)[1]
    assert count(client.get("/next").get_data(as_text=True)) == "1"
    assert count(client.get("/waiting").get_data(as_text=True)) == ""
    client.set_cookie("contexts", str(x["errands"]))
    assert count(client.get("/next").get_data(as_text=True)) == "1"
    # An emptied list says so, rather than claiming it's clear.
    client.set_cookie("contexts", str(x["gone"]))
    html = main("/next")
    assert 'class="empty clear"' not in html and "Nothing in this context." in html
    html = main("/waiting")
    assert 'class="empty clear"' not in html and "Nothing in this context." in html
    assert "Nothing in this context." not in main("/inbox")
    done = db.add_task(conn, "done morning", ground=1, step="next", contexts=["morning"])
    db.complete_task(conn, done, TODAY)
    client.set_cookie("contexts", str(x["errands"]))
    assert ">done morning<" not in main("/next?done=1")  # Show completed too


def test_a_task_added_on_a_filtered_list_stays_in_view(client, conn):
    db.add_task(conn, "t", contexts=["home"])
    home = db.contexts(conn)[0]["id"]
    client.set_cookie("contexts", str(home))
    on = lambda page: {"Referer": f"http://localhost{page}"}
    client.post("/capture", data={"step": "next", "title": "d", "project_id": "h0", "due_date": "2026-10-23"}, headers=on("/calendar"))
    assert names(conn, "d") == ["home"]
    r = client.post("/capture", data={"step": "next", "title": "e @desk", "project_id": "h0", "due_date": "2026-10-23"},
                    headers=on("/calendar"), follow_redirects=True)
    assert names(conn, "e") == ["desk"] and "hides" in r.get_data(as_text=True)  # a mark wins, and it's told
    client.post("/capture", data={"title": "f"}, headers=on("/next"))  # the inbox isn't filtered
    client.post("/someday/add", data={"title": "g"}, headers=on("/review"))  # the review isn't filtered
    pid = db.add_project(conn, "P")
    client.post("/capture", data={"project_id": str(pid), "title": "h"}, headers=on("/next"))  # a later step: not on Next
    assert all(names(conn, t) == [] for t in "fgh")
    # Next's and Waiting's own line (preset to their list) keep what they add in view
    for page, step, title in (("/next", "next", "i"), ("/waiting", "waiting", "j")):
        client.post("/capture", data={"project_id": "h0", "step": step, "title": title}, headers=on(page))
        assert names(conn, title) == ["home"]
    # An active project's undated next action is on Next too, so it stays in view, unflashed
    r = client.post("/capture", data={"project_id": str(pid), "step": "next", "title": "k"}, headers=on("/next"),
                    follow_redirects=True)
    assert names(conn, "k") == ["home"] and "Added to P: k" not in r.get_data(as_text=True)


def test_reordering_a_filtered_list_leaves_the_hidden_rows_in_place(client, conn):
    a, b, c, d = (db.add_task(conn, t, ground=1, step="next", contexts=["x"] if t in "ac" else []) for t in "abcd")
    titles = lambda: [t["title"] for t in db.next_list(conn)]
    assert titles() == ["d", "c", "b", "a"]
    client.set_cookie("contexts", str(db.contexts(conn)[0]["id"]))
    client.post("/tasks/order", data={"ids": f"{a},{c}"}, headers={"X-Requested-With": "fetch"})  # c,a → a,c
    assert titles() == ["d", "a", "b", "c"]  # they swapped slots; b and d didn't move


def test_managing_contexts_on_site_info(client, conn):
    fetch = {"X-Requested-With": "fetch"}
    html = client.get("/next").get_data(as_text=True)
    assert ">Site info</h2>" in html and "Keyboard shortcuts" in html and 'class="context-list"' not in html
    t = db.add_task(conn, "t", contexts=["a"])
    u = db.add_task(conn, "u", contexts=["b"])
    db.add_task(conn, "v", contexts=["a", "b"])
    db.complete_task(conn, db.add_task(conn, "w", contexts=["a"]), TODAY)
    rows = {x["name"]: x for x in db.contexts(conn)}
    assert [x["name"] for x in db.contexts(conn)] == ["b", "a"] and rows["a"]["open"] == 2  # new ones on top, open tasks counted
    html = client.get("/next").get_data(as_text=True)
    assert 'class="context-list" data-reorder="/contexts/order"' in html and 'value="a"' in html
    assert client.post("/contexts/order", data={"ids": f"{rows['a']['id']},{rows['b']['id']}"}, headers=fetch).status_code == 204
    assert [x["name"] for x in db.contexts(conn)] == ["a", "b"]
    # Rename: one word, the tasks follow; blank or unusable, nothing changes.
    r = client.post(f"/contexts/{rows['a']['id']}/rename", data={"name": " deep work "}, headers=fetch)
    assert r.json["name"] == "deep-work" and r.json["id"] == rows["a"]["id"] and db.get_task(conn, t)["contexts"] == "deep-work"
    for bad in ("", "5km", "a/b"):
        r = client.post(f"/contexts/{rows['a']['id']}/rename", data={"name": bad}, headers=fetch)
        assert r.json["name"] == "deep-work" and r.json["flashes"]
    # Renamed onto another: they merge, a task with both keeping just the one.
    r = client.post(f"/contexts/{rows['b']['id']}/rename", data={"name": "DEEP-WORK"}, headers=fetch)
    assert r.json == {"id": rows["a"]["id"], "name": "deep-work", "open": 3, "flashes": []}
    assert [x["name"] for x in db.contexts(conn)] == ["deep-work"] and db.get_task(conn, u)["contexts"] == "deep-work"
    assert names(conn, "v") == ["deep-work"]
    # Delete: the context goes, its tasks stay.
    assert client.post(f"/contexts/{rows['a']['id']}/delete", headers=fetch).status_code == 204
    assert db.contexts(conn) == [] and db.get_task(conn, t)["contexts"] is None and db.get_task(conn, t)["state"] == "open"
    assert client.post("/contexts/999/rename", data={"name": "x"}, headers=fetch).status_code == 404


# --- categories ------------------------------------------------------------

def test_a_task_category(client, conn):
    """A task's category is a box of its own before the title, shown before it in every list as "Category: title";
    one spelling whatever the case; offered from every task, closed ones too; kept by a repeat's next instance;
    found by search."""
    seed(conn)
    page = client.get("/next").get_data(as_text=True)
    assert ">Home: sort mail</a>" in page
    offered = json.loads(re.search(r'data-categories="([^"]*)"', page).group(1).replace("&#34;", '"'))
    assert set(offered) == {"Home", "Discrete Math", "Languages"}  # "Discrete Math" is on a done task only
    assert 'name="category"' in page  # the capture line's box
    client.post("/capture", data={"title": "grade hw", "category": " discrete   math: "})
    t = db.inbox_tasks(conn)[0]
    assert (t["title"], t["category"], t["label"]) == ("grade hw", "Discrete Math", "Discrete Math: grade hw")
    assert db.categories(conn)[0] == "Discrete Math"  # most used first
    # The task page: the two boxes; the category saves in the background and reads back as stored.
    frame = client.get(f"/tasks/{t['id']}?embed=overlay").get_data(as_text=True)
    assert 'name="category" value="Discrete Math"' in frame and 'name="title" value="grade hw"' in frame
    r = client.post(f"/tasks/{t['id']}?embed=overlay", data={"category": "home"}, headers={"X-Requested-With": "fetch"})
    assert r.get_json()["saved"]["category"] == "Home"
    # Title case: each word's first letter capitalized, the rest left as typed.
    r = client.post(f"/tasks/{t['id']}?embed=overlay", data={"category": "office  chores for AMS 210:"},
                    headers={"X-Requested-With": "fetch"})
    assert r.get_json()["saved"]["category"] == "Office Chores For AMS 210"
    # One stored before title case takes it, on every task under it, once it's used again.
    other = db.add_task(conn, "fix door")
    conn.execute("UPDATE task_categories SET name = 'office chores for AMS 210' WHERE task_id = ?", (t["id"],))
    db.set_task_category(conn, other, "OFFICE chores for AMS 210")
    assert {db.get_task(conn, i)["category"] for i in (t["id"], other)} == {"Office Chores For AMS 210"}
    # Whatever the case beyond ASCII too (SQLite's NOCASE folds only ASCII).
    conn.execute("UPDATE task_categories SET name = 'école' WHERE task_id = ?", (t["id"],))
    db.set_task_category(conn, other, "ÉCOLE")
    assert {db.get_task(conn, i)["category"] for i in (t["id"], other)} == {"École"}
    client.post(f"/tasks/{t['id']}?embed=overlay", data={"category": ""}, headers={"X-Requested-With": "fetch"})
    assert db.get_task(conn, t["id"])["label"] == "grade hw"
    assert not client.post(f"/tasks/{t['id']}?embed=overlay", data={"due_date": "fri"}, headers={"X-Requested-With": "fetch"}) \
        .get_json()["saved"].get("category")  # not posted: left alone
    # A repeat's next instance keeps it; search and suggestions find it by its category.
    bins = conn.execute("SELECT id FROM tasks WHERE title = 'bins' AND state = 'open'").fetchone()
    new = db.complete_task(conn, bins["id"], TODAY)
    assert db.get_task(conn, new)["label"] == "Home: bins"
    assert [x["label"] for x in db.search(conn, "home bins")["tasks"]] == ["Home: bins"]
    assert client.get("/search/suggest?q=home bin").get_json()[0]["title"] == "Home: bins"
    # Timed, it's named so too.
    client.post(f"/tasks/{new}/start")
    assert "Home: bins" in client.get("/timer").get_data(as_text=True)


def test_a_new_tasks_title_can_start_with_its_category(client, conn):
    """Plain text, as the Journal sends it: "Category: title" and the title marks. A category is a word or three
    before ": "; a longer lead-in, or a filled category box, leaves the title as typed."""
    client.post("/capture", data={"title": "Discrete Math: grade hw ^fri *weekly !tomorrow 9am @home @desk"})
    t = db.inbox_tasks(conn)[0]
    assert (t["category"], t["title"], t["due_date"], t["recur"], sorted(t["contexts"].split())) == \
        ("Discrete Math", "grade hw", "2026-10-23", "weekly", ["desk", "home"])
    assert t["remind_at"] == db.iso(datetime(2026, 10, 23, 9, 0).astimezone())
    for title in ("I wonder about this: maybe", "see http://x.com", "Note:no space", ": nothing before"):
        client.post("/capture", data={"title": title})
        t = db.inbox_tasks(conn)[0]
        assert (t["category"], t["title"]) == (None, title)
    client.post("/capture", data={"title": "Re: lunch", "category": "Home"})  # the box wins
    t = db.inbox_tasks(conn)[0]
    assert (t["category"], t["title"]) == ("Home", "Re: lunch")


def test_send_to_inbox_keeps_only_title_category_and_notes(client, conn):
    """↩ puts a buried task back in the inbox, on top, to clarify from scratch: project, step, dates, repeat,
    reminder, contexts, area and review go; title, category, notes and time stay. Not offered on an inbox item."""
    area = db.add_horizon(conn, "area", "Home")
    pid = db.add_project(conn, "Kitchen")
    db.add_task(conn, "old inbox item")
    t = db.add_task(conn, "grout", step="next", project_id=pid, due_date="2026-10-30", recur="weekly",
                    remind_at="2026-10-30T13:00:00+00:00", notes="white", contexts=["home"], category="diy")
    db.timer_start(conn, t, NOW - timedelta(hours=1))
    db.timer_stop(conn, NOW)
    h0 = someday(conn, "someday idea", "2026-12-01")
    db.link_task(conn, h0, area)
    db.mark_reviewed(conn, h0, NOW, table="task")
    page = client.get(f"/projects/{pid}?embed=overlay").get_data(as_text=True)
    assert f'action="/tasks/{t}/to-inbox"' in page
    assert f'action="/tasks/{t}/to-inbox"' in client.get(f"/tasks/{t}?embed=overlay").get_data(as_text=True)
    r = client.post(f"/tasks/{t}/to-inbox", headers={"Referer": f"/projects/{pid}"})
    assert r.status_code == 302 and r.location.endswith(f"/projects/{pid}")
    x = db.get_task(conn, t)
    assert x["inbox"] and (x["project_id"], x["step"], x["ground"], x["due_date"], x["recur"], x["remind_at"],
                           x["contexts"]) == (None, None, 0, None, None, None, None)
    assert (x["title"], x["category"], x["notes"], x["state"]) == ("grout", "Diy", "white", "open")
    assert round(db.task_seconds(conn, t, NOW)) == 3600
    assert db.inbox_list(conn, TODAY)[0]["id"] == t  # on top
    client.post(f"/tasks/{h0}/to-inbox")
    assert conn.execute("SELECT count(*) FROM task_areas WHERE task_id = ?", (h0,)).fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM task_reviews WHERE task_id = ?", (h0,)).fetchone()[0] == 0
    inbox = client.get("/inbox").get_data(as_text=True)
    assert f'action="/tasks/{t}/to-inbox"' not in inbox and 'class="to-inbox"' in inbox  # the slot, no button
    assert f'action="/tasks/{t}/to-inbox"' not in client.get(f"/tasks/{t}?embed=overlay").get_data(as_text=True)
    db.complete_task(conn, t, TODAY)
    client.post(f"/tasks/{t}/to-inbox")
    assert db.get_task(conn, t)["state"] == "done"  # a closed task stays closed


# --- smart add (ai.py) -----------------------------------------------------

READ = {"title": "", "category": "", "due": "", "recur": "", "remind": "", "contexts": [], "list": "", "project": "",
        "reason": ""}
NOTHING = {"changed": False, "suggestion": None, "said": [], "flashes": []}


def said(answer):
    """The read's toast as text, and its links: {text: href}."""
    return "".join(p["text"] for p in answer["said"]), {p["text"]: p["href"] for p in answer["said"] if "href" in p}


def added(client, conn, line, **form):
    """A task added by an add form's line, as a fetch (the capture dialog): its id, and the id capture() says to read."""
    r = client.post("/capture", data={"title": line, **form}, headers={"X-Requested-With": "fetch"}).get_json()
    return max(t["id"] for t in db.open_tasks(conn)), r["read"]


def read(client, id):
    return client.post(f"/tasks/{id}/read").get_json()


def test_without_a_key_nothing_is_read_and_nothing_asks(client, conn):
    id, asked = added(client, conn, "pay rent on the first of every month")
    assert asked is None and read(client, id) == NOTHING
    client.post("/capture", data={"title": "call mum tomorrow"}, headers={"Referer": "/inbox"})
    html = client.get("/inbox").get_data(as_text=True)
    assert "data-read" not in html


def test_a_new_task_is_added_as_typed_then_read(client, conn, fake_ai):
    seed(conn)
    fake_ai.answer = READ | {"title": "pay rent", "due": "2026-11-01", "remind": "2026-10-31 09:00",
                             "list": "project", "project": "kitchen", "contexts": ["@Errands", "morning"], "category": "home",
                             "reason": " part of  the kitchen "}
    line = "pay rent on the 1st, remind me the day before, waiting"
    id, asked = added(client, conn, line)
    assert asked == id and not fake_ai.calls  # added at once, as typed: nothing waits for Claude
    t = db.get_task(conn, id)
    assert (t["title"], t["inbox"], t["due_date"]) == (line, 1, None)
    answer = read(client, id)
    t = db.get_task(conn, id)
    # What it says is set; where it says it goes is only suggested: it stays in the inbox.
    assert (t["label"], t["due_date"], t["contexts"], t["inbox"], t["project_id"], t["step"]) == (
        "Home: pay rent", "2026-11-01", "errands morning", 1, None, None)
    assert local(t["remind_at"]) == datetime(2026, 10, 31, 9, 0)
    assert answer["changed"] and answer["suggestion"] == {"to": "1", "place": "Kitchen", "reason": "part of the kitchen"}
    text, links = said(answer)
    assert text.startswith("Read: Home: pay rent · due Sun Nov 1 · 🔔 ") and text.endswith(" · @errands @morning · → Kitchen?")
    assert links == {"Home: pay rent": f"/tasks/{id}", "Kitchen?": "/projects/1"}  # each opens its overlay
    sent = fake_ai.calls[0]
    assert sent["model"] == "claude-haiku-5-5" and sent["output_config"]["format"]["type"] == "json_schema"
    assert [b["cache_control"] for b in sent["system"]] == [{"type": "ephemeral"}] * 2
    lists, asked = sent["system"][1]["text"], sent["messages"][0]["content"]
    assert "Kitchen (outcome: Kitchen retiled)" in lists and "errands" in lists and "Discrete Math" in lists and "Done proj" not in lists
    assert "Filed in: the inbox" in asked and "Thursday 2026-10-22" in asked and "pay rent on the 1st" in asked and "2026-10-22" not in sent["system"][0]["text"]
    assert "inbox item" not in lists + asked  # no other task is sent
    # A repeat needs a date, as on an add form: today. A list is an H0 step, suggested unless it's there already.
    fake_ai.answer = READ | {"title": "water plants", "recur": "Every  3 days", "list": "next"}
    id, _ = added(client, conn, "water plants every 3 days, next")
    answer = read(client, id)
    assert answer["suggestion"] == {"to": "h0", "place": "Next", "reason": ""} and said(answer)[1]["Next?"] == "/next"
    t = db.get_task(conn, id)
    assert (t["title"], t["recur"], t["due_date"], t["inbox"]) == ("water plants", "every 3 days", TODAY.isoformat(), 1)
    id, _ = added(client, conn, "water plants every 3 days, next", project_id="h0", step="next")
    assert read(client, id)["suggestion"] is None and "Filed in: Next" in fake_ai.calls[-1]["messages"][0]["content"]
    # A repeat isn't suggested for Waiting or Someday, whose Repeats box is off; what's read is still set.
    fake_ai.answer = READ | {"title": "water plants", "recur": "weekly", "list": "someday"}
    id, _ = added(client, conn, "water plants weekly someday")
    answer = read(client, id)
    assert answer["changed"] and answer["suggestion"] is None and db.get_task(conn, id)["recur"] == "weekly"
    # A guess, with nothing read: Reference, or a project by its outcome; one the app doesn't have is left out.
    fake_ai.answer = READ | {"title": "wifi password is hunter2", "list": "reference", "reason": "nothing to do"}
    id, _ = added(client, conn, "wifi password is hunter2")
    answer = read(client, id)
    assert answer["suggestion"] == {"to": "reference", "place": "Reference", "reason": "nothing to do"}
    assert said(answer)[1]["Reference?"] == "/reference" and db.get_task(conn, id)["title"] == "wifi password is hunter2"
    for wrong in ({"list": "project", "project": "Garden"}, {"list": "project", "project": "Done proj"}, {"list": "later"}):
        fake_ai.answer = READ | {"title": "grout colour"} | wrong
        assert read(client, added(client, conn, "grout colour")[0]) == NOTHING
    # Only a place read: the title stays as typed, since the suggestion may be turned down.
    fake_ai.answer = READ | {"title": "book flights", "list": "project", "project": "Kitchen"}
    id, _ = added(client, conn, "book flights for the kitchen someday")
    answer = read(client, id)
    assert answer | {"said": []} == NOTHING | {"suggestion": {"to": "1", "place": "Kitchen", "reason": ""}}
    assert said(answer)[0] == "Read: book flights for the kitchen someday · → Kitchen?"
    assert db.get_task(conn, id)["title"] == "book flights for the kitchen someday"
    id, _ = added(client, conn, "book flights for the kitchen someday", project_id="1")  # there already: nothing to suggest
    assert read(client, id)["suggestion"] is None
    # A place and a date: the date's words leave the title, the place's stay (the answer keeps them, UNDERSTAND).
    fake_ai.answer = READ | {"title": "buy tiles for the kitchen", "due": "2026-10-23", "list": "project", "project": "Kitchen"}
    id, _ = added(client, conn, "buy tiles for the kitchen friday")
    assert read(client, id)["suggestion"]["to"] == "1"
    t = db.get_task(conn, id)
    assert (t["title"], t["due_date"], t["inbox"]) == ("buy tiles for the kitchen", "2026-10-23", 1)
    assert "Keep the words that name a project or a list" in fake_ai.calls[-1]["system"][0]["text"]
    # A leading "Category: " is the form's to read (CATEGORY_LEAD); the rest is read, the category kept.
    fake_ai.answer = READ | {"title": "grade hw", "due": "2026-10-23", "category": "discrete math"}
    id, _ = added(client, conn, "Discrete Math: grade hw friday")
    assert read(client, id)["changed"] and db.get_task(conn, id)["label"] == "Discrete Math: grade hw"
    # A category or context the line clearly belongs to is set though not named: it moves nothing, the title stays.
    seed(conn)
    fake_ai.answer = READ | {"title": "grade induction quiz", "category": "discrete math", "contexts": ["morning"]}
    id, _ = added(client, conn, "grade induction quiz")
    assert read(client, id)["changed"]
    t = db.get_task(conn, id)
    assert (t["label"], t["contexts"]) == ("Discrete Math: grade induction quiz", "morning")
    prompt = fake_ai.calls[-1]["system"][0]["text"]
    assert "Never infer" not in prompt and "clearly belongs to" in prompt
    # A next action that gets a date leaves Next for the calendar: the answer says so.
    fake_ai.answer = READ | {"title": "ring the bank", "due": "2026-10-23"}
    id, _ = added(client, conn, "ring the bank on friday", project_id="h0", step="next")
    assert read(client, id)["flashes"] == ["Dated, so it's on the calendar, not Next: Fri Oct 23."]


def test_a_task_added_by_a_reloading_form_is_named_on_the_page_once(client, conn, fake_ai):
    page = {"Referer": "/inbox", "Sec-Fetch-Site": "same-origin"}  # a browser's form
    client.post("/capture", data={"title": "call mum tomorrow"}, headers=page)
    client.post("/capture", data={"title": "pay rent ^nov 1"}, headers=page)  # marked by hand: read by its marks
    ids = [t["id"] for t in db.inbox_tasks(conn)]
    assert "data-read" not in client.get("/inbox", headers=FETCH).get_data(as_text=True)  # a background refetch: not for it
    html = client.get("/inbox").get_data(as_text=True)
    assert f'data-read="{min(ids)}"' in html
    assert "data-read" not in client.get("/inbox").get_data(as_text=True)  # asked for once
    assert not fake_ai.calls  # the page's JS asks, not the server
    # A flash left queued (a background save that flashed and answered 204) waits for the page too, not a refetch.
    with client.session_transaction() as s:
        s["_flashes"] = [("message", "Saved in the background.")]
    assert "Saved in the background." not in client.get("/inbox", headers=FETCH).get_data(as_text=True)
    assert "Saved in the background." in client.get("/inbox").get_data(as_text=True)


def test_a_task_from_a_client_that_isnt_a_browser_is_read_on_the_server(client, conn, fake_ai, monkeypatch, caplog):
    """Journal posts a plain form from its server: no Sec-Fetch-Site (every browser sends it), no X-Requested-With.
    No JS will ask task_read(), so capture() reads it on a thread of its own, with its own connection."""
    seed(conn)
    threads = []

    def run(work):  # a real thread, outside any request, joined so the test can look
        threads.append(threading.Thread(target=work))
        threads[-1].start()
        threads[-1].join()
    monkeypatch.setattr(app_module, "in_background", run)
    fake_ai.answer = READ | {"title": "pay rent", "due": "2026-11-01", "list": "project", "project": "Kitchen"}
    r = client.post("/capture", data={"title": "pay rent on the 1st for the kitchen"})
    assert r.status_code == 302 and len(threads) == 1 and len(fake_ai.calls) == 1
    t = db.get_task(conn, max(t["id"] for t in db.open_tasks(conn)))
    # Read as an add form's would be; where it goes is only a suggestion, and nobody is there to take it: dropped.
    assert (t["title"], t["due_date"], t["inbox"]) == ("pay rent", "2026-11-01", 1)
    assert "data-read" not in client.get("/inbox").get_data(as_text=True)  # no page asks again
    # Only a title smart add reads (readable()): one marked by hand is read by its marks.
    client.post("/capture", data={"title": "pay rent ^nov 1"})
    client.post("/capture", data={"title": "x" * 501})
    # GTD's own page reads by its JS, as before: a fetch, or a browser's reloading form.
    client.post("/capture", data={"title": "call mum"}, headers={"X-Requested-With": "fetch"})
    client.post("/capture", data={"title": "call mum"}, headers={"Sec-Fetch-Site": "same-origin", "Referer": "/inbox"})
    assert len(threads) == 1 and len(fake_ai.calls) == 1
    # No answer (ask_json() swallows the API's error) leaves the task as typed.
    fake_ai.error = TimeoutError("slow")
    client.post("/capture", data={"title": "ring the bank friday"})
    assert len(threads) == 2
    assert db.get_task(conn, max(t["id"] for t in db.open_tasks(conn)))["title"] == "ring the bank friday"

    # Anything raised on the thread is logged, never raised.
    def broken(c, id):
        raise RuntimeError("broken")
    monkeypatch.setattr(app_module, "apply_reading", broken)
    with caplog.at_level(logging.ERROR):
        assert client.post("/capture", data={"title": "ring the vet monday"}).status_code == 302
    assert len(threads) == 3 and "reading task" in caplog.text and "broken" in caplog.text


@pytest.mark.parametrize("answer", [
    {"title": "call mum"},  # nothing read out of it
    {"title": ""}, {"title": 5},
    {"title": "pay rent", "due": "the 32nd"}, {"title": "pay rent", "recur": "every other tuesday"},  # unreadable
    {"title": "pay rent", "remind": "2026-10-22 09:00"},  # already past
    {"title": "pay rent", "contexts": ["nowhere"]}, {"title": "pay rent", "category": "Money"},
    {"title": "pay rent", "contexts": "errands"},
    {"title": "call"},  # reworded, nothing read out of it
    {"title": "Errands: call mum", "category": "Home"},  # a leading category the answer doesn't take
])
def test_an_answer_that_cant_be_used_leaves_the_task_as_typed(client, conn, fake_ai, answer):
    """Nothing typed is lost: the words of a field that can't be set would be gone from the title."""
    seed(conn)
    fake_ai.answer = READ | answer
    id, _ = added(client, conn, "call mum")
    assert read(client, id) == NOTHING and db.get_task(conn, id)["title"] == "call mum"


@pytest.mark.parametrize("form, answer", [
    ({"category": "Home"}, {"category": "Discrete Math"}),  # typed in its box otherwise
    ({"project_id": "h0", "step": "waiting"}, {"recur": "weekly"}),  # a waiting task doesn't repeat
    ({"project_id": "h0", "step": "someday"}, {"recur": "weekly", "due": "2026-10-23"}),
])
def test_what_the_task_already_says_otherwise_leaves_it_as_typed(client, conn, fake_ai, form, answer):
    seed(conn)
    fake_ai.answer = READ | {"title": "grade hw"} | answer
    id, _ = added(client, conn, "grade hw on friday", **form)
    before = dict(db.get_task(conn, id))
    assert read(client, id) == NOTHING and dict(db.get_task(conn, id)) == before


def test_what_the_title_says_wins_over_the_boxes(client, conn, fake_ai):
    """As a title mark wins over its box (task_fields_from_form()): the Calendar's line always posts a Due."""
    seed(conn)
    fake_ai.answer = READ | {"title": "dentist", "due": "2026-10-23", "recur": "yearly", "remind": "2026-10-23 08:00",
                             "category": "home"}
    id, _ = added(client, conn, "dentist friday yearly, remind me at 8", due_date="2026-10-22", recur="monthly",
                  remind_at="2026-10-30 09:00", category="Home", project_id="h0", step="next")
    assert read(client, id)["changed"]
    t = db.get_task(conn, id)
    assert (t["label"], t["due_date"], t["recur"]) == ("Home: dentist", "2026-10-23", "yearly")
    assert local(t["remind_at"]) == datetime(2026, 10, 23, 8, 0)
    # Claude is told the box's category, so it doesn't guess another, which would leave the whole line as typed.
    user = fake_ai.calls[-1]["messages"][0]["content"]
    assert "Category: Home" in str(user)
    fake_ai.answer = READ | {"title": "call mum", "due": "2026-10-23"}
    id, _ = added(client, conn, "call mum friday")
    read(client, id)
    assert "Category:" not in str(fake_ai.calls[-1]["messages"][0]["content"])


def test_reading_gives_up_quietly(client, conn, fake_ai):
    id, _ = added(client, conn, "pay rent tomorrow")
    fake_ai.error = TimeoutError("slow")
    assert read(client, id) == NOTHING
    fake_ai.error, fake_ai.stop_reason = None, "refusal"
    assert read(client, id) == NOTHING
    fake_ai.stop_reason, fake_ai.answer = "end_turn", ["not", "an", "object"]
    assert read(client, id) == NOTHING and db.get_task(conn, id)["title"] == "pay rent tomorrow"
    n = len(fake_ai.calls)
    for line in ("pay rent ^nov 1", "x" * 501):  # marked by hand, or no one-liner: not to be read
        assert added(client, conn, line)[1] is None
    assert client.post("/capture", data={"link": "https://ex.com/", "page_title": "Ex"}, headers={"X-Requested-With": "fetch"}).get_json()["read"] is None
    db.complete_task(conn, id, TODAY)
    assert client.post(f"/tasks/{id}/read").status_code == 404 and client.post("/tasks/999/read").status_code == 404
    assert len(fake_ai.calls) == n
    # Retitled while Claude was reading: left alone.
    id, _ = added(client, conn, "ring the bank on friday")
    fake_ai.answer = READ | {"title": "ring the bank", "due": "2026-10-23"}
    ask = fake_ai.create

    def retitled(**kw):
        db.update_task(conn, id, title="ring the bank on monday")
        return ask(**kw)
    fake_ai.create = retitled
    assert read(client, id) == NOTHING and db.get_task(conn, id)["due_date"] is None


def test_review_digest_is_the_weeks_facts(client, conn):
    seed(conn)
    since = datetime.combine(TODAY - timedelta(days=6), datetime.min.time()).astimezone()
    d = db.review_digest(conn, TODAY, since)
    titles = {k: [r["title"] for r in rows] for k, rows in d.items() if k != "inbox"}
    assert titles["done"] == ["descale kettle", "old tiles"] and titles["done_projects"] == ["Done proj"]
    assert titles["overdue"] == ["buy tiles"] and titles["flagged"] == ["Stalled"]
    assert set(titles["waiting"]) == {"quote from Bob", "parked step", "parcel from Ann"}
    assert titles["ahead"] == ["quote from Bob", "vacuum", "call mum", "parcel from Ann", "bins"]  # today to two weeks on
    assert set(titles["someday"]) == {"learn Italian", "juggle", "sail"}  # not the one tickled to later
    assert d["inbox"] == 3  # with the tickled one


def test_review_summary(client, conn, fake_ai, tmp_path):
    seed(conn)
    assert 'class="review-summary" data-load hidden' in client.get("/review").get_data(as_text=True)  # none yet: asked for by JS
    fake_ai.answer = {"moved": " A quiet  week. ", "slipping": "", "ahead": "Bins on Fri Oct 23.", "decisions": [
        {"kind": "task", "id": 2, "why": "three weeks overdue"}, {"kind": "project", "id": 2, "why": "no next action"},
        {"kind": "task", "id": 999, "why": "no such task"}, {"kind": "project", "id": 4, "why": "not in the digest"},
        {"kind": "task", "id": 2, "why": "said twice"}, {"kind": "goal", "id": 1, "why": ""}, "junk"]}
    r = client.post("/review/summary")
    html = r.get_data(as_text=True)
    assert r.status_code == 200 and "Written Thu Oct 22" in html
    assert '<span class="range">Fri Oct 16 – Thu Oct 22</span>' in html  # the seven days it covers
    # A report: the digest's counts, then the parts that say something, each under its label.
    assert re.findall(r"<div><dt>([^<]+)</dt><dd>([^<]+)</dd></div>", html) == [
        ("Tasks done", "2"), ("Projects done", "1"), ("Overdue", "1"), ("Waiting", "3"), ("Inbox", "3"),
        ("Done", "A quiet week."), ("Ahead", "Bins on Fri Oct 23.")]
    assert re.findall(r'<a href="(/\w+/\d+)">([^<]+)</a><span class="hint">([^<]+)<', html) == [
        ("/tasks/2", "buy tiles", "three weeks overdue"), ("/projects/2", "Stalled", "no next action")]
    sent = fake_ai.calls[0]
    asked = sent["messages"][0]["content"]
    assert "task 2: buy tiles (Kitchen), due Thu Oct 1" in asked and "project 2: Stalled: No next action, no desired outcome" in asked
    assert "parcel from Ann (H0), follow up Tue Oct 27\n" in asked and "since" not in asked  # no age: nothing records when it began waiting
    assert "Done proj" in asked and "descale kettle" in asked and "Inbox: 3" in asked and "Today: Thu Oct 22\n" in asked
    assert "2026-" not in asked  # every date in words: Claude copies a weekday, never works one out
    assert "The seven days: Fri Oct 16 to today" in asked
    assert "from email" not in asked and "Plumber" not in asked  # no notes, no reference
    assert sent["system"][0]["cache_control"] == {"type": "ephemeral"} and fake_ai.options == {"timeout": 30}
    # Kept for the week, in a file beside the database: the page shows it, and it isn't asked again.
    assert (tmp_path / "review-summary.json").exists()
    page = client.get("/review").get_data(as_text=True)
    assert "A quiet week." in page and "data-load" not in page and client.post("/review/summary").status_code == 200
    assert len(fake_ai.calls) == 1
    db.complete_task(conn, 2, TODAY)  # decided since: no longer listed
    assert "three weeks overdue" not in client.get("/review").get_data(as_text=True)
    fake_ai.answer = {"moved": "", "slipping": "Second take.", "ahead": "", "decisions": []}
    assert "<dt>Slipping</dt><dd>Second take.</dd>" in client.post("/review/summary", data={"fresh": "1"}).get_data(as_text=True)  # ↻
    assert len(fake_ai.calls) == 2
    fake_ai.error = TimeoutError("slow")  # a failed ↻ keeps the one there is
    assert client.post("/review/summary", data={"fresh": "1"}).status_code == 204
    assert "Second take." in client.get("/review").get_data(as_text=True)
    app.config["TODAY"] = TODAY + timedelta(days=4)  # Monday: a new week, and no answer
    assert client.post("/review/summary").status_code == 204
    page = client.get("/review").get_data(as_text=True)
    assert "Second take." not in page and 'class="review-summary" data-load hidden' in page
    n = len(fake_ai.calls)
    assert client.post("/review/summary").status_code == 204 and len(fake_ai.calls) == n  # not asked again straight away
    fake_ai.error, fake_ai.answer = None, {"moved": "", "slipping": " ", "ahead": "", "decisions": []}  # an empty one is none
    assert client.post("/review/summary", data={"fresh": "1"}).status_code == 204
    # One saved before it was a report (a single text, no days or counts) isn't shown: the page asks for a new one.
    (tmp_path / "review-summary.json").write_text(json.dumps({"week": "2026-W44", "made": "2026-10-26", "summary": "Old shape.", "decisions": []}))
    page = client.get("/review").get_data(as_text=True)
    assert "Old shape." not in page and 'class="review-summary" data-load hidden' in page


def test_review_is_unchanged_without_a_key(client, conn):
    seed(conn)
    assert "review-summary" not in client.get("/review").get_data(as_text=True)
    assert client.post("/review/summary").status_code == 204


def test_a_waiting_or_someday_task_doesnt_repeat(client, conn):
    """A repeat on a waiting or someday task is dropped, and said (as smart add leaves one out): its Repeats box is off."""
    p = db.add_project(conn, "Boat")
    add = lambda **f: client.post("/capture", data=f, headers=FETCH).get_json()
    for i, form in enumerate(({"project_id": "h0", "step": "waiting"}, {"project_id": "h0", "step": "someday"},
                              {"project_id": str(p), "step": "waiting"})):
        said = add(title=f"x{i} *weekly", **form)
        t = conn.execute("SELECT id FROM tasks WHERE title = ?", (f"x{i}",)).fetchone()
        t = db.get_task(conn, t[0])
        assert (t["recur"], t["due_date"]) == (None, None), form  # no rule, and no date given for it
        assert said["warned"] and any("“weekly” dropped" in m for m in said["flashes"]), said
    add(title="y", recur="monthly", project_id="h0", step="waiting")  # the box too
    assert db.get_task(conn, conn.execute("SELECT id FROM tasks WHERE title = 'y'").fetchone()[0])["recur"] is None
    add(title="z *weekly", project_id="h0", step="next")  # a next action keeps it
    assert db.get_task(conn, conn.execute("SELECT id FROM tasks WHERE title = 'z'").fetchone()[0])["recur"] == "weekly"
    client.post("/someday/add", data={"title": "idea *weekly"})  # the review's new ideas
    idea = db.get_task(conn, conn.execute("SELECT id FROM tasks WHERE title = 'idea'").fetchone()[0])
    assert (idea["step"], idea["recur"]) == ("someday", None)
    # The task page: a rule posted with a waiting step (a stale form) isn't set; the one it had stays.
    t = db.add_task(conn, "t", ground=1, step="next")
    client.post(f"/tasks/{t}", data={"project_id": "h0", "step": "waiting", "recur": "weekly"})
    assert (db.get_task(conn, t)["step"], db.get_task(conn, t)["recur"]) == ("waiting", None)


def test_a_new_project_is_made_in_the_same_transaction_as_its_task(client, conn, monkeypatch):
    """"＋ New project…" makes the project inside the route's transaction: a failure after it leaves no stray project."""
    t = db.add_task(conn, "t")

    def broken(*a, **k):
        raise RuntimeError("boom")
    monkeypatch.setattr(db, "add_task", broken)
    with pytest.raises(RuntimeError):
        client.post("/capture", data={"title": "x", "project_id": "__new__", "new_project": "Ghost"})
    monkeypatch.setattr(db, "update_task", broken)
    with pytest.raises(RuntimeError):
        client.post(f"/tasks/{t}", data={"project_id": "__new__", "new_project": "Phantom"})
    assert [p["title"] for p in db.projects(conn)] == []


def test_calendar_survives_the_ends_of_time(client):
    for q in ("w=9999-12-31", "m=9999-12", "m=0001-01", "w=0001-01-01", "w=0001-01-08", "w=3001-01-01&n=2"):
        r = client.get(f"/calendar?{q}")
        assert r.status_code == 200, q
        assert "October 2026" in r.get_data(as_text=True) or "Oct 2026" in r.get_data(as_text=True), q  # today's


def test_non_ascii_digits_are_refused(client, conn):
    t = db.add_task(conn, "t")
    assert client.post(f"/tasks/{t}", data={"project_id": "²"}).status_code == 400
    assert client.post("/tasks/order", data={"ids": f"{t},²"}, headers=FETCH).status_code == 400
    ids = seed(conn)
    serve = lambda **f: client.post("/horizons/serve", data=f, headers=FETCH)
    assert serve(kind="project", id="²", horizon=ids["area"]).status_code == 400
    assert client.post(f"/horizons/{ids['area']}/link", data={"kind": "project", "add": "²"}).status_code == 400
    assert client.post(f"/horizons/{ids['area']}/balance", data={"balance": "-²"}).status_code == 400


def test_the_summary_is_written_through_a_temp_file_of_its_own(client, conn, fake_ai, tmp_path):
    (tmp_path / "review-summary.json.tmp").mkdir()  # another writer's fixed temp name in the way
    fake_ai.answer = {"moved": "A week.", "slipping": "", "ahead": "", "decisions": []}
    assert client.post("/review/summary").status_code == 200
    assert json.loads((tmp_path / "review-summary.json").read_text())["parts"]
    assert sorted(p.name for p in tmp_path.iterdir() if "summary" in p.name) == ["review-summary.json", "review-summary.json.tmp"]


def test_the_reminder_thread_uses_the_apps_db_and_skips_the_reloaders_parent(client, monkeypatch):
    opened = []

    class Stop(BaseException):
        pass

    def connect(path=None):
        opened.append(path)
        raise Stop
    monkeypatch.setattr(db, "connect", connect)
    monkeypatch.setattr(time, "sleep", lambda s: None)
    with pytest.raises(Stop):
        app_module.reminder_loop()
    assert opened == [app.config["DB_PATH"]]
    started = []
    monkeypatch.setattr(threading, "Thread", lambda **k: type("T", (), {"start": lambda self: started.append(k["name"])})())
    monkeypatch.setattr(app_module, "NTFY_URL", "http://ntfy/gtd")
    monkeypatch.setenv("GTD_DEBUG", "1")
    monkeypatch.delenv("WERKZEUG_RUN_MAIN", raising=False)
    app_module.start_reminders()  # the debug reloader's watcher: its child serves, and sends
    assert started == []
    monkeypatch.setenv("WERKZEUG_RUN_MAIN", "true")
    app_module.start_reminders()
    monkeypatch.delenv("GTD_DEBUG")
    monkeypatch.delenv("WERKZEUG_RUN_MAIN")
    app_module.start_reminders()  # gunicorn
    assert started == ["reminders", "reminders"]
    monkeypatch.setattr(app_module, "NTFY_URL", None)
    app_module.start_reminders()
    assert len(started) == 2
