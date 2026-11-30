import re
import threading
from datetime import date

import db
import extcal
from app import app
from conftest import NOW, TODAY, h0_next, seed, someday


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


def test_calendar_shows_an_overdue_repeat_only_on_its_due_date(client, conn):
    db.add_task(conn, "overdue daily", ground=1, recur="daily", due_date="2026-10-15")
    assert client.get("/calendar?w=2026-10-15").get_data(as_text=True).count(">↻ overdue daily<") == 1
    assert "overdue daily" not in client.get("/calendar?w=2026-10-22").get_data(as_text=True)


def test_one_definition_of_due(db_conn):
    """Overdue, the Agenda, the nav's counts and the review's digest agree: every open dated task, wherever it is
    (inbox, any step, H0, an open project), except a someday task, whose date is its tickler (back in the Inbox)."""
    ids = seed(db_conn)
    chase = db.add_task(db_conn, "chase the permit", project_id=ids["waiting"], step="waiting", due_date="2026-10-01")
    later = db.add_task(db_conn, "later overdue", project_id=ids["waiting"], step="later", due_date="2026-10-01")
    loose = db.add_task(db_conn, "inbox overdue", due_date="2026-10-02")
    tickler = someday(db_conn, "tickled idea", "2026-10-03")
    closed = db.add_project(db_conn, "Closed")
    gone = db.add_task(db_conn, "closed project's step", project_id=closed, step="next", due_date="2026-10-04")
    db.close_project(db_conn, closed, "abandoned")
    overdue = [t["id"] for t in db.overdue(db_conn, TODAY)]
    assert {chase, later, loose} <= set(overdue) and tickler not in overdue and gone not in overdue
    assert "buy tiles" in [t["title"] for t in db.overdue(db_conn, TODAY)]
    agenda = db.agenda(db_conn, TODAY)
    assert [t["id"] for t in agenda if t["due_date"] < TODAY.isoformat()] == overdue
    counts = db.counts(db_conn, TODAY)
    assert (counts["overdue"], counts["agenda"]) == (len(overdue), len(agenda))
    assert [t["id"] for t in db.review_digest(db_conn, TODAY, NOW)["overdue"]] == overdue
    assert tickler in [t["id"] for t in db.inbox_list(db_conn, TODAY)]  # where a tickled someday task is instead


def test_a_task_finished_late_isnt_shown_as_overdue(client, conn):
    tid = db.add_task(conn, "late", ground=1, step="next", due_date="2026-10-01")
    assert 'class="task overdue" data-id="%d"' % tid in client.get("/calendar?view=agenda").get_data(as_text=True)
    db.complete_task(conn, tid, TODAY)
    assert 'class="task overdue"' not in client.get("/done").get_data(as_text=True)


def test_calendar_survives_the_ends_of_time(client):
    for q in ("w=9999-12-31", "m=9999-12", "m=0001-01", "w=0001-01-01", "w=0001-01-08", "w=3001-01-01&n=2"):
        r = client.get(f"/calendar?{q}")
        assert r.status_code == 200, q
        assert "October 2026" in r.get_data(as_text=True) or "Oct 2026" in r.get_data(as_text=True), q  # today's
