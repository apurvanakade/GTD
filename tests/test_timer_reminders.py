import json
import os
import re
import runpy
import threading
import time
from datetime import datetime, timedelta

import pytest

import db
import gtd.reminders
from app import app
from gtd.core import local_input
from gtd.tasks import SERIES_ENTRIES
from conftest import NOW, TODAY, iso, local, seed

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # the app's folder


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


def test_timer_page_tallies_today_and_week_with_bars(client, conn):
    """Today counts only entries started since local midnight; This week counts both. Each is bars, not a table,
    the longest at full width."""
    for title, start, mins in (("dig", NOW - timedelta(hours=1), 30), ("rake", NOW - timedelta(days=1), 60)):
        db.timer_start(conn, db.add_task(conn, title, step="next", project_id=db.add_project(conn, title)), start)
        db.timer_stop(conn, start + timedelta(minutes=mins))
    conn.commit()
    html = client.get("/timer").data.decode()
    today_col = re.search(r'<section class="tally">\s*<h2>Today\s*<b>0h 30m</b></h2>(.*?)</section>', html, re.S).group(1)
    week_col = re.search(r'<section class="tally">\s*<h2>This week\s*<b>1h 30m</b></h2>(.*?)</section>', html, re.S).group(1)
    assert "dig" in today_col and "rake" not in today_col
    assert "dig" in week_col and "rake" in week_col
    assert "<table" not in today_col + week_col
    widths = [int(w) for w in re.findall(r'<span class="bar"><i style="width:\s*(\d+)%', week_col)]
    assert widths == [100, 50], widths  # rake's hour, then dig's half hour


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


def test_task_page_sets_a_reminder_in_words(client, conn):
    """Words set it; gibberish is flashed and keeps the old one; blank clears it."""
    tid = db.add_task(conn, "call", ground=1)
    client.post(f"/tasks/{tid}", data={"title": "call", "remind_at": "tomorrow 9am"})
    assert local(db.get_task(conn, tid)["remind_at"]) == datetime(2026, 10, 23, 9, 0)
    html = client.get(f"/tasks/{tid}?embed=overlay").get_data(as_text=True)
    assert 'name="remind_at" value="2026-10-23 09:00"' in html
    r = client.post(f"/tasks/{tid}", data={"title": "call", "remind_at": "gibberish"}, follow_redirects=True)
    assert "Didn&#39;t understand reminder" in r.get_data(as_text=True)
    assert local(db.get_task(conn, tid)["remind_at"]) == datetime(2026, 10, 23, 9, 0)  # kept
    client.post(f"/tasks/{tid}", data={"title": "call", "remind_at": ""})
    assert db.get_task(conn, tid)["remind_at"] is None


def test_changing_a_reminder_rearms_it(conn):
    tid = db.add_task(conn, "call", ground=1, remind_at="2026-10-22T13:00:00+00:00")
    db.mark_reminded(conn, tid, NOW)
    db.update_task(conn, tid, title="call", remind_at="2026-10-22T13:00:00+00:00")  # unchanged: stays sent
    assert db.get_task(conn, tid)["reminded_at"]
    db.update_task(conn, tid, remind_at="2026-10-23T13:00:00+00:00")
    assert db.get_task(conn, tid)["reminded_at"] is None


def test_due_reminders_are_sent_once_and_retried_on_failure(db_conn):
    from gtd.reminders import send_reminders
    due = db.add_task(db_conn, "due", ground=1, remind_at=db.iso(NOW - timedelta(minutes=1)))
    db.add_task(db_conn, "later", ground=1, remind_at=db.iso(NOW + timedelta(minutes=1)))
    db.complete_task(db_conn, db.add_task(db_conn, "done", ground=1, remind_at=db.iso(NOW - timedelta(hours=1))), TODAY)
    db.abandon_task(db_conn, db.add_task(db_conn, "dropped", remind_at=db.iso(NOW - timedelta(hours=1))))

    def fail(t, at):
        raise OSError("ntfy down")
    send_reminders(db_conn, NOW, fail)
    assert db.get_task(db_conn, due)["reminded_at"] is None
    sent = []
    send_reminders(db_conn, NOW, lambda t, at: sent.append(t))
    assert [t["title"] for t in sent] == ["due"]
    send_reminders(db_conn, NOW, lambda t, at: sent.append(t))
    assert len(sent) == 1


def capture_ntfy(monkeypatch, gtd_url="https://home.example.ts.net"):
    """Point ntfy() at a fake urlopen; returns the list each request's URL and JSON body land in."""
    import json
    got = []

    def urlopen(req, timeout):
        got.append({"url": req.full_url, "json": json.loads(req.data), "timeout": timeout})
    monkeypatch.setattr(gtd.reminders.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(gtd.reminders, "NTFY_URL", "http://127.0.0.1:5007/gtd")
    monkeypatch.setattr(gtd.reminders, "GTD_URL", gtd_url)
    return got


def test_ntfy_publishes_title_context_link_and_buttons(client, conn, monkeypatch):
    from gtd.reminders import ntfy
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
    from gtd.reminders import ntfy
    got = capture_ntfy(monkeypatch, gtd_url="")
    db.add_task(conn, "water plants", ground=1, due_date="2026-10-22", remind_at=db.iso(NOW))
    db.add_task(conn, "stray thought", remind_at=db.iso(NOW))
    with app.test_request_context():
        for t in db.due_reminders(conn, NOW):
            ntfy(t, NOW)
    assert [g["json"]["message"] for g in got] == ["H0 · due 2026-10-22", "Inbox"]
    assert all("click" not in g["json"] and "actions" not in g["json"] for g in got)


def test_a_late_reminder_says_when_it_was_due(client, conn, monkeypatch):
    from gtd.reminders import ntfy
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


def test_a_rejected_reminder_is_given_up_but_a_server_error_is_retried(db_conn):
    import urllib.error
    from gtd.reminders import send_reminders
    tid = db.add_task(db_conn, "call", ground=1, remind_at=db.iso(NOW))

    def http(code):
        def send(t, at):
            raise urllib.error.HTTPError("http://ntfy", code, "no", {}, None)
        return send
    send_reminders(db_conn, NOW, http(503))
    send_reminders(db_conn, NOW, http(429))  # rate limited: try again
    assert db.get_task(db_conn, tid)["reminded_at"] is None
    send_reminders(db_conn, NOW, http(400))  # it would never be accepted
    assert db.get_task(db_conn, tid)["reminded_at"] == db.iso(NOW)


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


def test_rows_show_a_bell_for_a_reminder_still_to_come(client, conn):
    ids = seed(conn)
    html = client.get("/next").get_data(as_text=True)
    bell = re.search(r'<li class="task[^>]*data-id="%d".*?</li>' % ids["mail"], html, re.S).group(0)
    assert '<span class="remind" title="Reminder 2026-10-23' in bell and "🔔" in bell
    sent = re.search(r'<li class="task[^>]*data-id="4".*?</li>', client.get("/waiting").get_data(as_text=True),
                     re.S).group(0)  # "quote from Bob": already sent
    assert '<span class="remind"></span>' in sent


def test_a_project_add_line_takes_a_bang_time(client, conn):
    pid = db.add_project(conn, "Kitchen")
    client.post("/capture", data={"project_id": str(pid), "title": "call plumber  !in 30 min"})
    t = db.project_tasks(conn, pid)[0]
    assert t["title"] == "call plumber" and t["remind_at"] == db.iso(NOW + timedelta(minutes=30))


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
        gtd.reminders.reminder_loop()
    assert opened == [app.config["DB_PATH"]]
    started = []
    monkeypatch.setattr(threading, "Thread", lambda **k: type("T", (), {"start": lambda self: started.append(k["name"])})())
    monkeypatch.setattr(gtd.reminders, "NTFY_URL", "http://ntfy/gtd")
    monkeypatch.setenv("GTD_DEBUG", "1")
    monkeypatch.delenv("WERKZEUG_RUN_MAIN", raising=False)
    gtd.reminders.start_reminders()  # the debug reloader's watcher: its child serves, and sends
    assert started == []
    monkeypatch.setenv("WERKZEUG_RUN_MAIN", "true")
    gtd.reminders.start_reminders()
    monkeypatch.delenv("GTD_DEBUG")
    monkeypatch.delenv("WERKZEUG_RUN_MAIN")
    runpy.run_path(os.path.join(ROOT, "app.py"))  # imported (gunicorn's app:app, a script): no thread
    assert len(started) == 1
    logged = []
    worker = type("W", (), {"log": type("L", (), {"info": lambda self, m: logged.append(m)})()})()
    runpy.run_path(os.path.join(ROOT, "gunicorn.conf.py"))["post_worker_init"](worker)  # gunicorn's worker
    assert started == ["reminders", "reminders"] and logged == ["reminder thread started"]
    monkeypatch.setattr(gtd.reminders, "NTFY_URL", None)
    gtd.reminders.start_reminders()
    assert len(started) == 2
