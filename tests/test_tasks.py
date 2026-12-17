import re
import sqlite3
from datetime import date, datetime, timedelta

import pytest

import db
import recur
from conftest import FETCH, NOW, OUT_OF_RANGE, TODAY, h0_next, local, preset, seed, someday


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


def test_recurring_next_step_comes_back_as_later(client, conn):
    """Picking the next action is a conscious decision: a repeating next step's new instance is a later step."""
    pid = db.add_project(conn, "Home")
    tid = db.add_task(conn, "vacuum", step="next", project_id=pid, recur="weekly", due_date="2026-10-22")
    assert [t["id"] for t in db.agenda(conn, TODAY)] == [tid] and db.next_list(conn) == []  # dated: the calendar's
    client.post(f"/tasks/{tid}/complete", headers={"X-Requested-With": "fetch"})
    assert db.next_list(conn) == []
    (new,) = db.project_tasks(conn, pid)
    assert (new["step"], new["due_date"]) == ("later", "2026-10-29")
    assert db.get_project(conn, pid)["stalled"]  # until you pick one


def test_recurring_waiting_step_and_h0_task_keep_their_place(db_conn):
    pid = db.add_project(db_conn, "Home")
    w = db.add_task(db_conn, "chase", step="waiting", project_id=pid, recur="weekly", due_date="2026-10-22")
    h = db.add_task(db_conn, "stretch", ground=1, recur="daily", due_date="2026-10-22")
    assert db.get_task(db_conn, db.complete_task(db_conn, w, TODAY))["step"] == "waiting"
    new = db.get_task(db_conn, db.complete_task(db_conn, h, TODAY))
    assert (new["ground"], new["step"]) == (1, "next")
    hw = db.add_task(db_conn, "chase Ann", ground=1, step="waiting", recur="weekly", due_date="2026-10-22")
    assert db.get_task(db_conn, db.complete_task(db_conn, hw, TODAY))["step"] == "waiting"


def test_a_repeats_next_instance_starts_with_its_checklist_unticked(db_conn):
    notes = "Before:\n- [x] weigh\n  * [X] pulse\n1. [x]\n- [ ] sleep\n- [x]note [x] stays"
    tid = db.add_task(db_conn, "checkup", ground=1, recur="monthly", due_date="2026-10-22", notes=notes)
    new = db.get_task(db_conn, db.complete_task(db_conn, tid, TODAY))
    assert new["notes"] == "Before:\n- [ ] weigh\n  * [ ] pulse\n1. [ ]\n- [ ] sleep\n- [x]note [x] stays"
    assert db.get_task(db_conn, tid)["notes"] == notes  # the done one keeps what was ticked


def test_done_stays_on_the_page(client, conn):
    tid = db.add_task(conn, "y", step="next", ground=1)
    r = client.post(f"/tasks/{tid}/complete", headers={"Referer": f"http://localhost/tasks/{tid}"})
    assert r.headers["Location"] == f"http://localhost/tasks/{tid}" and db.get_task(conn, tid)["state"] == "done"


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
    # Straight through db.update_task too: it leaves H0 as a later step.
    g = db.add_task(conn, "h", ground=1)
    db.update_task(conn, g, project_id=pid)
    t = db.get_task(conn, g)
    assert (t["ground"], t["step"], t["project_id"]) == (0, "later", pid)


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


def _row(project_id=None, ground=0, step=None, due_date=None):
    """A current task as _fit_step() reads it."""
    return {"project_id": project_id, "ground": ground, "step": step, "due_date": due_date}


@pytest.mark.parametrize("fields, current, want", [
    # The inbox: no step, whatever is given.
    pytest.param({"step": "next"}, None, {"step": None}, id="new inbox item drops a step"),
    pytest.param({"title": "y"}, _row(), {"title": "y", "step": None}, id="inbox item stays stepless"),
    pytest.param({"project_id": None, "ground": 0}, _row(5, 0, "next"), {"project_id": None, "ground": 0, "step": None},
                 id="leaving a project for the inbox"),
    # H0: next unless told, or already, waiting or someday.
    pytest.param({"ground": 1}, None, {"ground": 1, "step": "next"}, id="new H0 task is next"),
    pytest.param({"ground": 1, "step": "waiting"}, None, {"ground": 1, "step": "waiting"}, id="new H0 waiting"),
    pytest.param({"ground": 1, "step": "later"}, None, {"ground": 1, "step": "next"}, id="H0 has no later"),
    pytest.param({"project_id": None, "ground": 1}, _row(5, 0, "later"), {"project_id": None, "ground": 1, "step": "next"},
                 id="later step into H0 is next"),
    pytest.param({"project_id": None, "ground": 1}, _row(5, 0, "waiting"),
                 {"project_id": None, "ground": 1, "step": "waiting"}, id="waiting step into H0 stays waiting"),
    pytest.param({"title": "y"}, _row(None, 1, "someday"), {"title": "y", "step": "someday"}, id="H0 someday stays"),
    # Someday's date is its tickler: one made or becoming someday drops a date already come.
    pytest.param({"ground": 1, "step": "someday", "due_date": "2026-10-22"}, None,
                 {"ground": 1, "step": "someday", "due_date": None}, id="new someday drops today"),
    pytest.param({"ground": 1, "step": "someday", "due_date": "2026-10-23"}, None,
                 {"ground": 1, "step": "someday", "due_date": "2026-10-23"}, id="new someday keeps tomorrow"),
    pytest.param({"step": "someday"}, _row(None, 1, "next", "2026-10-01"), {"step": "someday", "due_date": None},
                 id="becoming someday drops a past date"),
    pytest.param({"due_date": "2026-10-01"}, _row(None, 1, "someday", "2026-11-01"),
                 {"due_date": "2026-10-01", "step": "someday"}, id="already someday keeps a past date"),
    # A project: a later step unless told, or already waiting; never someday; leaves H0.
    pytest.param({"project_id": 5}, None, {"project_id": 5, "ground": 0, "step": "later"}, id="new step is later"),
    pytest.param({"project_id": 5, "step": "next"}, None, {"project_id": 5, "ground": 0, "step": "next"}, id="new step told next"),
    pytest.param({"project_id": 5, "step": "someday"}, None, {"project_id": 5, "ground": 0, "step": "later"}, id="project has no someday"),
    pytest.param({"project_id": 5}, _row(None, 1, "next"), {"project_id": 5, "ground": 0, "step": "later"},
                 id="H0 next into a project is later"),
    pytest.param({"project_id": 5}, _row(None, 1, "waiting"), {"project_id": 5, "ground": 0, "step": "waiting"},
                 id="H0 waiting into a project stays waiting"),
    pytest.param({"project_id": 5, "step": "someday"}, _row(None, 1, "someday"), {"project_id": 5, "ground": 0, "step": "later"},
                 id="H0 someday into a project is later"),
    pytest.param({"project_id": 6}, _row(5, 0, "next"), {"project_id": 6, "ground": 0, "step": "later"},
                 id="next step to another project is later"),
    pytest.param({"project_id": 6, "step": "next"}, _row(5, 0, "later"), {"project_id": 6, "ground": 0, "step": "next"},
                 id="moved and told next"),
    pytest.param({"project_id": 5}, _row(5, 0, "next"), {"project_id": 5, "ground": 0}, id="same project keeps its step"),
    pytest.param({"step": ""}, _row(5, 0, "waiting"), {}, id="blank step keeps the current one"),
    pytest.param({"title": "y"}, _row(5, 0, "next"), {"title": "y"}, id="other fields leave the step alone"),
])
def test_fit_step(fields, current, want):
    assert db._fit_step(dict(fields), current, TODAY) == want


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
    """Next is the undated next actions, in one dragged order, banded by context; a dated one (any date, a repeat, a
    project's) is the calendar's: on its day, then in the Agenda while overdue (Allen's hard landscape)."""
    pid, sid = db.add_project(conn, "P"), db.add_project(conn, "S")
    for title, due in [("od", "2026-10-20"), ("td", "2026-10-22"), ("wk", "2026-10-25")]:
        db.add_task(conn, title, step="next", ground=1, due_date=due)
    db.add_task(conn, "weekly", step="next", ground=1, recur="weekly", due_date="2026-10-29")
    db.add_task(conn, "free", step="next", ground=1)  # H0: a next action with no project
    db.add_task(conn, "waiting step", step="waiting", project_id=sid)  # Waiting's
    db.add_task(conn, "another project's", step="next", project_id=sid)  # every open project's next actions
    db.add_task(conn, "step", step="next", project_id=pid)
    db.add_task(conn, "dated step", step="next", project_id=db.add_project(conn, "Q"), due_date="2026-11-02")
    db.add_task(conn, "overdue step", step="next", project_id=db.add_project(conn, "R"), due_date="2026-10-20")
    db.add_task(conn, "weekly far", step="next", recur="weekly", due_date="2026-11-30", project_id=db.add_project(conn, "W"))
    html = client.get("/next").get_data(as_text=True)
    listed = ["step", "another project&#39;s", "free"]
    assert re.findall(r'class="title"[^>]*>([^<]*)<', html) == listed  # newest first until dragged
    assert "waiting step" not in html
    assert not any(t in html for t in ("dated step", "overdue step", "weekly far"))  # dated: the calendar's
    assert '<details class="band"' in html and html.count('data-reorder="/tasks/order"') == 1  # no context: one band
    assert 'title="Ground level' in html  # H0's tag where a project's would be
    assert [t["title"] for t in db.next_list(conn)] == ["step", "another project's", "free"]
    assert not any(p["stalled"] for p in db.projects(conn))  # a dated next action is still its project's next
    counts = db.counts(conn, TODAY)
    assert (counts["agenda"], counts["overdue"]) == (3, 2)  # due today or overdue: not undated, not a far repeat
    month = client.get("/calendar?m=2026-10").get_data(as_text=True)
    assert all(t in month for t in ("od", "td", "wk", "weekly", "overdue step"))
    assert "dated step" in client.get("/calendar?m=2026-11").get_data(as_text=True)


def test_next_is_banded_by_context(client, conn):
    """Next's contexts are its lists (Allen's @calls, @home): a band per context, in the contexts' order, each task in
    its first context's only, "No context" last; each band keeps Next's dragged order."""
    ids = {t: db.add_task(conn, t, step="next", ground=1) for t in ("a", "b", "c", "d", "e")}
    for t, names in {"a": ["home"], "b": ["calls", "home"], "d": ["home"], "e": ["calls"]}.items():
        db.set_task_contexts(conn, ids[t], names)
    db.reorder_contexts(conn, [x["id"] for x in sorted(db.contexts(conn), key=lambda x: x["name"] != "home")])
    html = client.get("/next").get_data(as_text=True)
    bands = re.findall(r'<details class="band" data-band="([^"]*)"[^>]*>\s*<summary>(.*?)</summary>(.*?)</details>', html, re.S)
    assert [(key, re.sub(r"<[^>]+>", "", head).split()) for key, head, _ in bands] == [
        ("x:home", ["@home", "3"]), ("x:calls", ["@calls", "1"]), ("none", ["No", "context", "1"])]
    assert [re.findall(r'class="title"[^>]*>([^<]*)<', rows) for *_, rows in bands] == [["d", "b", "a"], ["e"], ["c"]]
    assert 'class="c-' in bands[0][1]  # the band's @ in its context's color
    client.set_cookie("contexts", str(next(x["id"] for x in db.contexts(conn) if x["name"] == "calls")))
    html = client.get("/next").get_data(as_text=True)  # filtered: by the first ticked context, so b is a call
    assert re.findall(r'data-band="([^"]*)"', html) == ["x:calls"] and re.findall(r'class="title"[^>]*>([^<]*)<', html) == ["e", "b"]


def test_saving_a_task_stays_on_its_page(client, conn):
    pid = db.add_project(conn, "P")
    tid = db.add_task(conn, "call", step="next", project_id=pid)
    # A field saves as soon as it's changed; the page stays put, with no buttons to save or leave.
    r = client.post(f"/tasks/{tid}?embed=overlay", data={"step": "waiting"})
    assert r.headers["Location"] == f"/tasks/{tid}?embed=overlay" and db.get_task(conn, tid)["step"] == "waiting"
    page = client.get(r.headers["Location"]).get_data(as_text=True)
    assert "Saved." not in page and "Save &amp; exit" not in page and "data-save-on-change" in page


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


def test_complete_twice_is_harmless(client, conn):
    tid = db.add_task(conn, "bins", step="next", ground=1, recur="weekly", due_date="2026-10-22")
    client.post(f"/tasks/{tid}/complete")
    client.post(f"/tasks/{tid}/complete")  # e.g. a double click
    assert len(h0_next(conn)) == 1  # only one new instance


def test_capture_on_inbox_has_no_flash_and_blank_is_ignored(client, conn):
    r = client.post("/capture", data={"title": "milk"}, headers={"Referer": "http://localhost/inbox"},
                    follow_redirects=True)
    assert b"Added to" not in r.data and b"milk" in r.data
    client.post("/capture", data={"title": "   "})
    assert [t["title"] for t in db.inbox_tasks(conn)] == ["milk"]
    r = client.post("/capture", data={"title": "eggs"}, headers={"Referer": "http://localhost/inbox?task=1"},
                    follow_redirects=True)
    assert b"Added to" not in r.data


def test_capture_adds_a_task_a_line(client, conn):
    """A title of several lines (a mind sweep) adds a task a line, in the order typed, each with its own marks and the
    form's boxes, blank lines skipped, in one flash. One "＋ New project…" takes them all; a box's warning shows once, as does the filter's."""
    r = client.post("/capture", data={"title": "milk\r\n\n  eggs @shop \nbread\n", "due_date": "fri"},
                    headers={"Referer": "http://localhost/projects"}, follow_redirects=True)
    assert [(t["title"], t["due_date"], t["contexts"]) for t in db.inbox_tasks(conn)] == [
        ("milk", "2026-10-23", None), ("eggs", "2026-10-23", "shop"), ("bread", "2026-10-23", None)]
    assert "Added to the inbox: milk · due 2026-10-23; eggs · due 2026-10-23 · @shop; bread · due 2026-10-23" in r.get_data(as_text=True)
    client.post("/capture", data={"title": "sweep\nsort", "project_id": "__new__", "new_project": "Loft"})
    loft = [p for p in db.open_projects(conn) if p["title"] == "Loft"]
    assert len(loft) == 1 and [t["title"] for t in db.open_steps(conn)[loft[0]["id"]]] == ["sweep", "sort"]
    r = client.post("/capture", data={"title": "ask Al\nask Bo", "project_id": "h0", "step": "waiting",
                                      "recur": "weekly"}, headers={"Referer": "http://localhost/projects"},
                    follow_redirects=True)
    assert r.get_data(as_text=True).count("“weekly” dropped") == 1
    db.add_task(conn, "seen", contexts=["home"])
    client.set_cookie("contexts", str(next(x["id"] for x in db.contexts(conn) if x["name"] == "home")))
    r = client.post("/capture", data={"title": "run\nswim", "project_id": "h0", "step": "next", "context": "gym"},
                    headers={"Referer": "http://localhost/next"}, follow_redirects=True)
    assert r.get_data(as_text=True).count("but the filter hides it") == 1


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


def test_deleting_a_task_abandons_it_then_deletes_it_for_good(client, conn):
    t = db.add_task(conn, "x", step="next", ground=1)
    client.post(f"/tasks/{t}/start")
    r = client.post(f"/tasks/{t}/delete", headers={"Referer": f"http://localhost/tasks/{t}"})
    assert db.get_task(conn, t)["state"] == "abandoned" and db.get_task(conn, t)["completed_at"]
    assert r.headers["Location"] == f"http://localhost/tasks/{t}"  # abandoned: stays on the page
    assert db.timer_running(conn) is None and len(db.time_entries(conn)) == 1  # stopped, time kept
    r = client.post(f"/tasks/{t}/delete")  # deleting an abandoned task is a hard delete
    assert db.get_task(conn, t) is None and db.time_entries(conn) == []
    assert r.headers["Location"] == "/done"  # its page is gone: to Done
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


def test_reviving_a_repeat_takes_back_exactly_its_own_next_instance(db_conn):
    """The next instance a completion made, whatever was edited on it since; never another one of the repeat."""
    t = db.add_task(db_conn, "water plants", step="next", ground=1, recur="weekly", due_date="2026-10-22")
    second = db.complete_task(db_conn, t, TODAY)
    db.update_task(db_conn, second, recur="every 2 weeks")  # its rule edited
    db.revive_task(db_conn, t)
    assert db.get_task(db_conn, second) is None and db.get_task(db_conn, t)["state"] == "open"
    # A chain #1 → #2 → #3: reviving #1 brings it back, and #3 (#2's) stays.
    second = db.complete_task(db_conn, t, TODAY)
    third = db.complete_task(db_conn, second, TODAY)
    db.revive_task(db_conn, t)
    assert {r["id"] for r in db.open_tasks(db_conn)} == {t, third}
    db.revive_task(db_conn, second)  # and #2 takes back #3
    assert {r["id"] for r in db.open_tasks(db_conn)} == {t, second}
    # #2's next instance deleted for good: its id goes to the next task added, and reviving #2 takes back nothing.
    third = db.complete_task(db_conn, second, TODAY)
    db.delete_task(db_conn, third)
    unrelated = db.add_task(db_conn, "call mom", step="next", ground=1)
    another = db.add_task(db_conn, "water plants", step="next", ground=1, recur="weekly", due_date="2026-10-29")
    db.revive_task(db_conn, second)
    assert db.get_task(db_conn, unrelated) and db.get_task(db_conn, another)


def test_reviving_a_repeat_completed_before_spawns_were_kept(db_conn):
    """A completion with no repeat_spawns row (from before it existed): the first open untimed instance made since."""
    t = db.add_task(db_conn, "water plants", step="next", ground=1, recur="weekly", due_date="2026-10-22", category="Home")
    other = db.add_task(db_conn, "water plants", step="next", ground=1, recur="weekly", due_date="2026-10-29")  # no category
    new = db.complete_task(db_conn, t, TODAY)
    db_conn.execute("DELETE FROM repeat_spawns")
    db_conn.commit()
    db.revive_task(db_conn, t)
    assert db.get_task(db_conn, new) is None and db.get_task(db_conn, other)["state"] == "open"


def test_a_repeat_is_its_title_category_and_place_whatever_its_rule(db_conn):
    """Search, suggest, History and revive group a repeat's instances alike: rule changes don't split it, a category does."""
    a = db.add_task(db_conn, "stretch", step="next", ground=1, recur="daily", due_date="2026-10-22")
    b = db.complete_task(db_conn, a, TODAY)
    db.update_task(db_conn, b, recur="weekly")
    c_ = db.complete_task(db_conn, b, TODAY)
    other = db.add_task(db_conn, "stretch", step="next", ground=1, recur="daily", due_date="2026-10-22", category="Gym")
    db.complete_task(db_conn, other, TODAY)
    assert len(db.repeat_history(db_conn, db.get_task(db_conn, c_), NOW)) == 2
    assert sorted(t["category"] or "" for t in db.search(db_conn, "stretch")["done"]) == ["", "Gym"]
    done = [r for kind, r in db.suggest(db_conn, "stretch") if kind == "task" and r["state"] == "done"]
    assert sorted(r["title"] for r in done) == ["Gym: stretch", "stretch"]


def test_a_new_someday_task_drops_a_date_already_come(client, conn):
    """Its date is its tickler: one already come would put it back in the Inbox at once (a repeat's first date, today)."""
    for title, box in (("stretch", {"recur": "weekly"}), ("learn Greek", {"due_date": "today"})):
        client.post("/someday/add", data={"title": title, **box})
    assert db.inbox_list(conn, TODAY) == []
    assert {t["title"]: t["due_date"] for t in db.tasks_with_step(conn, "someday")} == {"stretch": None, "learn Greek": None}
    future = db.add_task(conn, "sail", ground=1, step="someday", due_date="2026-11-01", today=TODAY)
    assert db.get_task(conn, future)["due_date"] == "2026-11-01"  # a later one is kept


def test_closed_and_missing_tasks_are_left_alone(db_conn):
    t = db.add_task(db_conn, "x")
    db.complete_task(db_conn, t, TODAY)
    db.abandon_task(db_conn, t)
    assert db.get_task(db_conn, t)["state"] == "done"  # done stays done
    db.update_task(db_conn, 999, category="Ghost")
    assert not db_conn.execute("SELECT 1 FROM task_categories").fetchone()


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


@pytest.mark.parametrize("page", ["/inbox", "/next", "/waiting", "/someday"])
def test_every_task_lists_add_line_adds_to_the_inbox(client, conn, page):
    """The task lists' one line has the task page's File to and Step, preset to the inbox on every list, so nothing is
    filed unprocessed; only a deliberate pick files it elsewhere."""
    html = client.get(page).get_data(as_text=True)
    line = html.split('<form method="post" action="/capture" class="add capture">')[1].split("</form>")[0]
    assert preset(line) == {"project_id": ""}
    assert 'value="reference"' not in line  # Reference has its own add line
    r = client.post("/capture", data={"title": "here", **preset(line)}, headers={"Referer": f"http://localhost{page}"})
    assert r.headers["Location"] == f"http://localhost{page}"  # stays where it was added
    assert db.inbox_tasks(conn)[0]["title"] == "here"
    # Out of sight on the other lists, so they say where it went; the Inbox shows it.
    assert ("Added to the inbox: here" in client.get(page).get_data(as_text=True)) == (page != "/inbox")


def test_done_page_lists_finished_tasks_and_projects(client, conn):
    seed(conn)
    page = client.get("/done").get_data(as_text=True)
    assert "old tiles" in page and "Done proj" in page
    page = page.split("<main>")[1]  # not the capture dialog's File to
    finished = page.split("<h2>Abandoned")[0]
    assert "buy tiles" not in page and "Kitchen" not in finished.split("Projects")[-1]
    assert "dropped idea" in page.split("<h2>Abandoned")[1]
    assert re.search(r'class="row-btn"><button[^>]*>Revive', finished)  # done rows revive too, not Make next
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
    assert db.get_task(conn, b_next)["step"] == "next" and "next" not in [s["step"] for s in db.project_tasks(conn, a)]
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


TASK_FIELDS = {"title", "notes", "project_id", "new_project", "step", "due_date", "recur", "remind_at", "context",
               "new_context"}


@pytest.mark.parametrize("page, forms, file_to, step", [
    ("/inbox", 2, "", None), ("/next", 2, "", None), ("/waiting", 2, "", None),
    ("/someday", 2, "", None), ("/projects", 1, "", None), ("/capture", 1, "", None),
    ("/calendar", 3, "h0", "next"), ("/projects/1?embed=overlay", 1, "1", "later"),
])
def test_every_task_add_form_has_every_field(client, conn, page, forms, file_to, step):
    """Every line and dialog adding a task (the capture line, its dialog, the popup, a project's, the calendar's
    line and day) offers the task page's fields, File to and Step too, preset to the inbox, or on a project page and the
    calendar to the page's own place; all post to /capture, which files it there."""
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


@pytest.mark.parametrize("title, flashed", [
    ("pay rent ^nov 1 *monthly", None), ("call back !tomorrow 3pm", None),  # only @context is a mark; smart add reads the rest
    ("a @ b", None), ("mail bob@x.com", None), ("call @home about taxes", None),  # not a trailing " @word"
    ("walk @5km", "Didn&#39;t understand context"), ("walk @5km @home", "Didn&#39;t understand context"),
])
def test_an_unreadable_mark_stays_in_the_title_and_warns(client, conn, title, flashed):
    html = client.post("/capture", data={"title": title}, follow_redirects=True).get_data(as_text=True)
    t = conn.execute("SELECT * FROM tasks ORDER BY id DESC").fetchone()
    title = title.removesuffix(" @home")  # usable marks after the first unusable one still peel off
    assert (t["title"], t["due_date"], t["recur"], t["remind_at"]) == (title, None, None, None)
    assert flashed in html if flashed else "understand" not in html


def test_every_add_line_warns_of_what_it_couldnt_read(client, conn):
    def warned(data):
        return client.post("/capture", data=data, headers={"X-Requested-With": "fetch"}).get_json()
    plain = warned({"title": "fine @home"})
    assert plain["warned"] is False and "understand" not in " ".join(plain["flashes"])
    for data, words in [({"title": "a @5km"}, "understand context"), ({"title": "b", "remind_at": "blah"}, "understand reminder"),
                        ({"title": "c", "new_context": "5km"}, "understand context")]:
        r = warned(data)
        assert r["warned"] is True and words in " ".join(r["flashes"]), data
    assert db.inbox_tasks(conn)[2]["title"] == "a @5km"  # the mark that couldn't apply stays in the title


def test_the_add_syntax_is_shown_where_tasks_are_added(client, conn):
    hint = "@home context · Math: first, category"
    pid = db.add_project(conn, "P")
    for url in ("/inbox", "/next", "/waiting"):
        assert client.get(url).get_data(as_text=True).count(hint) == 2, url  # its add line, and the capture dialog
    assert client.get("/calendar").get_data(as_text=True).count(hint) == 3  # the day's dialog too
    assert client.get(f"/projects/{pid}?embed=overlay").get_data(as_text=True).count(hint) == 1  # in a frame: no dialog
    assert client.get("/projects").get_data(as_text=True).count(hint) == 1  # the dialog only
    assert "<kbd>@home</kbd>" in client.get("/next").get_data(as_text=True)  # the ? overlay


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


def test_task_rows_show_their_project(client, conn):
    ids = seed(conn)
    db.add_task(conn, "grout", step="next", project_id=ids["active"])  # undated: on Next
    page = client.get("/next").get_data(as_text=True)
    assert f'<a class="proj" href="/projects/{ids["active"]}">Kitchen</a>' in page


def test_completing_a_repeat_twice_at_once_spawns_one_instance(db_conn, monkeypatch):
    tid = db.add_task(db_conn, "water", ground=1, recur="weekly", due_date="2026-10-01")
    stale = db.get_task(db_conn, tid)  # what a second, concurrent request read before the first wrote
    db.complete_task(db_conn, tid, TODAY)
    monkeypatch.setattr(db.tasks, "get_task", lambda c, id: stale)
    assert db.complete_task(db_conn, tid, TODAY) is None
    monkeypatch.undo()
    assert db_conn.execute("SELECT count(*) FROM tasks WHERE title = 'water'").fetchone()[0] == 2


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
    assert 'type="checkbox"' not in html  # ticked by its ✓, no tick boxes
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


def test_a_waiting_or_someday_task_doesnt_repeat(client, conn):
    """A repeat on a waiting or someday task is dropped, and said (as smart add leaves one out): its Repeats box is off."""
    p = db.add_project(conn, "Boat")
    add = lambda **f: client.post("/capture", data=f, headers=FETCH).get_json()
    for i, form in enumerate(({"project_id": "h0", "step": "waiting"}, {"project_id": "h0", "step": "someday"},
                              {"project_id": str(p), "step": "waiting"})):
        said = add(title=f"x{i}", recur="weekly", **form)
        t = conn.execute("SELECT id FROM tasks WHERE title = ?", (f"x{i}",)).fetchone()
        t = db.get_task(conn, t[0])
        assert (t["recur"], t["due_date"]) == (None, None), form  # no rule, and no date given for it
        assert said["warned"] and any("“weekly” dropped" in m for m in said["flashes"]), said
    add(title="y", recur="monthly", project_id="h0", step="waiting")  # the box too
    assert db.get_task(conn, conn.execute("SELECT id FROM tasks WHERE title = 'y'").fetchone()[0])["recur"] is None
    add(title="z", recur="weekly", project_id="h0", step="next")  # a next action keeps it
    assert db.get_task(conn, conn.execute("SELECT id FROM tasks WHERE title = 'z'").fetchone()[0])["recur"] == "weekly"
    client.post("/someday/add", data={"title": "idea", "recur": "weekly"})  # the review's new ideas
    idea = db.get_task(conn, conn.execute("SELECT id FROM tasks WHERE title = 'idea'").fetchone()[0])
    assert (idea["step"], idea["recur"]) == ("someday", None)
    # The task page: a rule posted with a waiting step (a stale form) isn't set; the one it had stays.
    t = db.add_task(conn, "t", ground=1, step="next")
    client.post(f"/tasks/{t}", data={"project_id": "h0", "step": "waiting", "recur": "weekly"})
    assert (db.get_task(conn, t)["step"], db.get_task(conn, t)["recur"]) == ("waiting", None)
