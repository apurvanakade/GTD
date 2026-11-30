import re
from datetime import datetime, timedelta

import db
from app import REVIEW_PHASES, REVIEW_STEPS
from conftest import FETCH, NOW, TODAY, card, seed, someday, step_card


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


def test_new_ideas_add_line_makes_a_someday_task(client, conn):
    r = client.post("/someday/add", data={"title": "learn Italian ^dec 1"})
    assert r.headers["Location"].endswith("/someday")
    t = db.someday_tasks(conn)[0]
    assert (t["title"], t["ground"], t["step"], t["tickle_on"]) == ("learn Italian", 1, "someday", "2026-12-01")
    client.post("/someday/add", data={"title": "  "})
    assert len(db.someday_tasks(conn)) == 1
    html = client.get("/someday?tickled=1").get_data(as_text=True)
    assert f'href="/tasks/{t["id"]}"' in html and 'class="drop-panel"' in html  # drag one to commit to it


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


def test_review_digest_is_the_weeks_facts(db_conn):
    seed(db_conn)
    since = datetime.combine(TODAY - timedelta(days=6), datetime.min.time()).astimezone()
    d = db.review_digest(db_conn, TODAY, since)
    titles = {k: [r["title"] for r in rows] for k, rows in d.items() if k != "inbox"}
    assert titles["done"] == ["descale kettle", "old tiles"] and titles["done_projects"] == ["Done proj"]
    assert titles["overdue"] == ["buy tiles"] and titles["flagged"] == ["Stalled"]
    assert set(titles["waiting"]) == {"quote from Bob", "parked step", "parcel from Ann"}
    assert titles["ahead"] == ["quote from Bob", "vacuum", "call mum", "parcel from Ann", "bins"]  # today to two weeks on
    assert set(titles["someday"]) == {"learn Italian", "juggle", "sail"}  # not the one tickled to later
    assert d["inbox"] == 3  # with the tickled one
