import re

import pytest

import db
from app import app
from gtd.horizons import HORIZON_STEPS
from conftest import TODAY, chips, horizon_card, seed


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
    # One add line, its level the card's.
    html = client.get("/horizons?level=area").get_data(as_text=True)
    assert len(re.findall(r'<form[^>]*class="add', html)) == 1
    client.post("/horizons", data={"level": "area", "title": "Health"})
    assert [h["title"] for h in db.horizons(conn)["area"]] == ["Health"]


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


def test_leaving_h0_unlinks_the_area(db_conn):
    area = db.add_horizon(db_conn, "area", "Home")
    t = db.add_task(db_conn, "fix gate", step="next", ground=1)
    db.link_task(db_conn, t, area)
    db.update_task(db_conn, t, project_id=db.add_project(db_conn, "Garden"))
    db.update_task(db_conn, t, project_id=None, ground=1)
    assert not db_conn.execute("SELECT 1 FROM task_areas WHERE task_id = ?", (t,)).fetchone()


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


def test_horizon_tree(db_conn):
    """What hangs under each goal and area, why one is ⚠, and every open project and H0 action with its parent."""
    ids = seed(db_conn)
    t = db.horizon_tree(db_conn)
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
    db.link_project(db_conn, ids["active"], None)
    parcel = db_conn.execute("SELECT id FROM tasks WHERE title = 'parcel from Ann'").fetchone()[0]
    db.link_task(db_conn, parcel, ids["goal"])
    assert db.horizon_tree(db_conn)["goals"][0]["warning"] == "Nothing moving it, No desired outcome"
    db.link_project(db_conn, ids["waiting"], ids["goal"])  # moved only by its waiting-for: still moving
    assert db.horizon_tree(db_conn)["goals"][0]["warning"] == "No desired outcome"
    db.link_project(db_conn, ids["waiting"], None)
    db.link_task(db_conn, parcel, None)
    db.link_task(db_conn, ids["vacuum"], ids["goal"])  # an H0 action can serve a goal too
    db.set_horizon_outcome(db_conn, ids["goal"], "Kitchen done")
    db.set_goal_area(db_conn, ids["goal"], None)
    t = db.horizon_tree(db_conn)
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
    # Several lines: one each, in the order typed.
    add(goal, kind="action", title="Prime\nPaint")
    under = [t["title"] for t in db.horizon_tree(conn)["tasks"] if t["horizon_id"] == goal]
    assert under.index("Prime") < under.index("Paint")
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
