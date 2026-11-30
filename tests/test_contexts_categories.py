import json
import re
from datetime import datetime

import db
from conftest import TODAY, seed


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
