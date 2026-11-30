import re
from datetime import date, timedelta

import pytest

import db
from conftest import FETCH, NOW, TODAY, preset, seed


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


def test_make_next_returns_to_the_project(client, conn):
    pid = db.add_project(conn, "P")
    a = db.add_task(conn, "a", step="later", project_id=pid)
    r = client.post(f"/tasks/{a}/make-next", headers={"Referer": f"/projects/{pid}"})
    assert db.get_task(conn, a)["step"] == "next" and r.headers["Location"] == f"/projects/{pid}"
    b = db.add_task(conn, "b", step="later", project_id=pid)
    r = client.post(f"/tasks/{a}/make-later", headers={"Referer": f"/projects/{pid}"})
    assert db.get_task(conn, a)["step"] == "later" and r.headers["Location"] == f"/projects/{pid}"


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


def test_reviving_a_project_clears_its_completion(db_conn):
    pid = db.add_project(db_conn, "P")
    db.close_project(db_conn, pid, "done")
    assert db.get_project(db_conn, pid)["completed_at"]
    db.revive_project(db_conn, pid)
    assert db.get_project(db_conn, pid)["completed_at"] is None


def test_new_project_is_not_created_without_a_task(client, conn):
    client.post("/capture", data={"step": "next", "title": " ", "project_id": "__new__", "new_project": "Ghost"})
    pid = db.add_project(conn, "P")
    t = db.add_task(conn, "t", project_id=pid, step="next")
    client.post(f"/tasks/{t}", data={"title": "t", "due_date": "bogus date", "project_id": "__new__", "new_project": "Real"})
    assert [p["title"] for p in db.open_projects(conn)] == ["Real", "P"]  # the task page still files it


def test_next_repeat_keeps_its_place_in_the_project(db_conn):
    pid = db.add_project(db_conn, "P")
    a = db.add_task(db_conn, "a", project_id=pid, step="next", recur="weekly", due_date="2026-10-22")
    b = db.add_task(db_conn, "b", project_id=pid, step="later")
    db.reorder_project(db_conn, pid, [a, b])
    new = db.complete_task(db_conn, a, TODAY)
    assert [t["id"] for t in db.project_tasks(db_conn, pid)] == [new, b]
    assert db.get_task(db_conn, new)["step"] == "later"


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


def test_revived_project_goes_to_the_top(db_conn):
    a, b, s = db.add_project(db_conn, "a"), db.add_project(db_conn, "b"), db.add_project(db_conn, "s")
    db.close_project(db_conn, s, "done")
    db.reorder_projects(db_conn, [a, b])
    db.revive_project(db_conn, s)
    assert [p["title"] for p in db.projects(db_conn)] == ["s", "a", "b"]


def test_project_page_hides_completed_by_default(client, conn):
    pid = db.add_project(conn, "P")
    t = db.add_task(conn, "Finished step", step="next", project_id=pid)
    db.complete_task(conn, t, TODAY)
    assert "Finished step" not in client.get(f"/projects/{pid}?embed=overlay").get_data(as_text=True)
    assert "Finished step" in client.get(f"/projects/{pid}?done=1&embed=overlay").get_data(as_text=True)


def test_a_project_dropped_on_done_closes_it(client, conn):
    """A project row dropped on Done (static/app.js) posts its ✓ in the background: done, its open steps too."""
    p = db.add_project(conn, "P")
    step = db.add_task(conn, "s", project_id=p, step="next")
    r = client.post(f"/projects/{p}/done", headers=FETCH)
    assert r.status_code == 204 and not r.data  # its row leaves in place: no flash waits for the next page
    assert db.get_project(conn, p)["state"] == "done" and db.get_task(conn, step)["state"] == "done"
    assert client.post(f"/projects/{p}/done", headers=FETCH).status_code == 400  # closed
    assert "data-project-drop" in client.get("/projects").get_data(as_text=True).split("</nav>")[0]


def test_waiting_lists_no_projects(client, conn):
    pid = db.add_project(conn, "Visa")
    db.add_task(conn, "book flights", step="later", project_id=pid)
    html = client.get("/waiting").get_data(as_text=True)
    assert f'href="/projects/{pid}"' not in html and "empty clear" in html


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


def test_projects_tab_is_a_flat_list(client, conn):
    seed(conn)
    db.add_project(conn, "Desk")
    page = client.get("/projects").get_data(as_text=True)
    assert page.count('data-reorder="/projects/order"') == 1 and page.count("data-projects-list") == 1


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


def test_every_project_step_and_listed_project_has_a_position(db_conn):
    """Lists sort by position alone, so nothing may leave one without (done and abandoned projects aren't listed)."""
    seed(db_conn)
    assert not db_conn.execute("SELECT 1 FROM tasks WHERE project_id IS NOT NULL AND position IS NULL").fetchone()
    assert not db_conn.execute("SELECT 1 FROM projects WHERE state = 'open' AND position IS NULL").fetchone()


def test_the_task_pages_project_link_stands_out(client, conn):
    pid = db.add_project(conn, "P")
    tid = db.add_task(conn, "step", project_id=pid)
    assert f'class="open-project" href="/projects/{pid}"' in client.get(f"/tasks/{tid}?embed=overlay").get_data(as_text=True)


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
