import json
import os
import re
import time
from datetime import date

import pytest

import db
from conftest import FETCH, NOW, TODAY, seed

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # the app's folder


def test_crosslinks(client, conn):
    pid = db.add_project(conn, "Garden")
    tid = db.add_task(conn, "dig", step="next", project_id=pid)
    gid = db.add_task(conn, "stretch", step="next", ground=1)
    assert f'href="/projects/{pid}"' in client.get(f"/tasks/{tid}?embed=overlay").get_data(as_text=True)
    gpage = client.get(f"/tasks/{gid}?embed=overlay").get_data(as_text=True)
    assert 'title="Open the project"' not in gpage  # an H0 task has no project to open
    assert 'class="crumb"' not in client.get(f"/projects/{pid}?embed=overlay").get_data(as_text=True)  # its selects say where it is


def nav_badges(html):
    """{tab's URL: (classes, tooltip)} for the nav's count dots."""
    nav = html.split("<nav", 1)[1].split("</nav>", 1)[0]
    return {url: (cls, title) for url, cls, title in
            re.findall(r'href="([^"]*)"[^>]*>\w+ <b class="badge ([^"]*)" title="([^"]*)" aria-label="\d+"></b></a>', nav)}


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
    assert "<nav" not in task and 'class="bar"' not in task and "capture-dialog" not in task  # no chrome
    assert 'name="title"' in task
    tid = db.add_task(conn, "ring Bob")
    assert client.post(f"/tasks/{tid}?embed=overlay", data={"recur": "weekly"}).location.endswith(f"/tasks/{tid}?embed=overlay")
    # A project's own forms stay in its frame (back to it); deleting it closes the overlay, as a task's does.
    pid = db.add_project(conn, "Empty")
    db.close_project(conn, pid, "abandoned")
    conn.commit()
    assert re.search(r'formaction="/projects/\d+/delete" data-close', client.get(f"/projects/{pid}?embed=overlay").get_data(as_text=True))
    frame = f"http://localhost/projects/{pid}?embed=overlay"
    assert client.post("/capture", data={"project_id": str(pid), "title": "x"}, headers={"Referer": frame}).location == frame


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


def test_top_bar_is_the_same_on_every_page(client, conn):
    """Switching tabs must not move the search box or capture button around."""
    ids = seed(conn)
    conn.commit()
    bar = lambda url: re.search(r'<div class="bar">.*?</div>', client.get(url).data.decode(), re.S).group(0)
    first = bar("/inbox")
    for url in ("/next", "/projects", f"/projects?project={ids['active']}", "/waiting", "/calendar", "/timer", "/review"):
        assert bar(url) == first, url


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
    """The static files: the favicon, and the modules, every static/*.js in the page's import map, stamped (?v=),
    a stamped URL kept by the browser for a year and the plain one asked for again."""
    html = client.get("/next").get_data(as_text=True)
    assert 'rel="icon"' in html
    r = client.get("/static/favicon.svg")
    assert r.status_code == 200 and b"<svg" in r.data
    imports = json.loads(re.search(r'<script type="importmap">(.*?)</script>', html, re.S).group(1))["imports"]
    names = sorted(n for n in os.listdir(os.path.join(ROOT, "static")) if n.endswith(".js"))
    assert sorted(imports) == [f"/static/{n}" for n in names] and "/static/net.js" in imports
    assert all(re.fullmatch(rf"{re.escape(k)}\?v=\d+", v) for k, v in imports.items())
    stamped = client.get(imports["/static/net.js"])
    assert stamped.status_code == 200 and "max-age=31536000" in stamped.headers.get("Cache-Control", "")
    plain = client.get("/static/net.js")
    assert plain.status_code == 200 and "max-age=31536000" not in plain.headers.get("Cache-Control", "")


def test_reference_page_shows_a_url_once(client, conn):
    rid = db.add_reference(conn, title="Site", notes="https://example.com")
    html = client.get(f"/reference/{rid}?embed=overlay").get_data(as_text=True)
    assert html.count("https://example.com") == 1  # the notes editor shows and opens it; no second list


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


def test_toggle_url_survives_a_clashing_query_arg(client, conn):
    pid = db.add_project(conn, "P")
    assert client.get(f"/projects/{pid}?id=99&embed=overlay").status_code == 200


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


def test_search_lists_projects_and_task_rows(client, conn):
    pid = db.add_project(conn, "Tile shop")
    done = db.add_task(conn, "tile order", step="next", project_id=pid)
    db.complete_task(conn, done, TODAY)
    html = client.get("/search?q=tile").get_data(as_text=True)
    assert re.search(r'<h2>Projects</h2>\s*<ul class="tasks">', html)
    done_part = html.split("<h2>Done</h2>")[1]
    assert 'class="check"' in done_part and 'class="name"' in done_part  # row(): ✓ and the project after the title


def test_style_has_no_dead_or_undefined_variables():
    css = open(os.path.join(ROOT, "static", "style.css")).read()
    templates = os.path.join(ROOT, "templates")
    inline = "".join(open(os.path.join(templates, f)).read() for f in os.listdir(templates))
    defined = set(re.findall(r"(--[\w-]+):", css)) | set(re.findall(r'style="(--[\w-]+):', inline))  # set per element
    used = set(re.findall(r"var\((--[\w-]+)", css))
    assert used - defined == set()
    assert defined - used == set()


def test_cross_site_posts_are_refused(client, conn):
    tid = db.add_task(conn, "t", ground=1)
    assert client.post(f"/tasks/{tid}/delete", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert client.post(f"/tasks/{tid}/delete", headers={"Sec-Fetch-Site": "same-site"}).status_code == 403
    assert db.get_task(conn, tid)["state"] == "open"
    # The app's own pages, and clients that send neither header (ntfy's buttons), still work.
    assert client.post(f"/tasks/{tid}/snooze", headers={"Sec-Fetch-Site": "same-origin"}).status_code == 204
    assert client.post(f"/tasks/{tid}/complete", headers={"X-Requested-With": "fetch"}).status_code == 204
    assert client.get("/next", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 200  # links in are fine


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


def test_nav_partial_has_the_counts(client, conn):
    seed(conn)
    html = client.get("/nav").get_data(as_text=True)
    assert html.lstrip().startswith("<nav") and "badge" in html and "<main" not in html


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


def test_non_ascii_digits_are_refused(client, conn):
    t = db.add_task(conn, "t")
    assert client.post(f"/tasks/{t}", data={"project_id": "²"}).status_code == 400
    assert client.post("/tasks/order", data={"ids": f"{t},²"}, headers=FETCH).status_code == 400
    ids = seed(conn)
    serve = lambda **f: client.post("/horizons/serve", data=f, headers=FETCH)
    assert serve(kind="project", id="²", horizon=ids["area"]).status_code == 400
    assert client.post(f"/horizons/{ids['area']}/link", data={"kind": "project", "add": "²"}).status_code == 400
    assert client.post(f"/horizons/{ids['area']}/balance", data={"balance": "-²"}).status_code == 400
