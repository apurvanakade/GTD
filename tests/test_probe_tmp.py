import threading, time
import pytest
import db
from test_browser import row, playwright, browser, server, live, page  # noqa

pytestmark = pytest.mark.browser
READ = {"title": "", "category": "", "due": "", "recur": "", "remind": "", "contexts": [], "list": "", "project": "", "reason": ""}


def test_probe_failed_refetch_keeps_row(page, live, conn, fake_ai):
    fake_ai.answer = READ | {"title": "fix gate", "due": "2026-10-30"}
    page.goto(live + "/inbox")
    page.route(live + "/inbox", lambda r: r.fulfill(status=500, body="boom") if r.request.method == "GET" else r.continue_())
    t = page.locator("main form.capture input[name=title]")
    t.fill("fix gate by fri")
    t.press("Enter")  # posts, then redirects to /inbox: that GET would 500 too
    page.wait_for_timeout(1500)
    print("ROWS", page.locator("main li.task", has_text="fix gate").count())


def test_probe_calendar_race(page, live, conn, fake_ai):
    page.goto(live + "/calendar?m=2026-10")
    a = db.add_task(conn, "alpha", due_date="2026-10-20", ground=1, step="next")
    b = db.add_task(conn, "beta", due_date="2026-10-20", ground=1, step="next")
    page.reload()
    gets = []
    def handle(r):
        if r.request.method == "GET" and "/calendar" in r.request.url:
            gets.append(r)
            if len(gets) == 1:
                threading.Timer(1.5, lambda: None).start()
                return  # hold the first
        r.continue_()
    page.route("**/calendar?m=2026-10", handle)
    fake_ai.answer = READ | {"title": "alpha", "due": "2026-10-22"}
    page.evaluate(f"readTask({a})")
    page.wait_for_timeout(500)
    db.update_task(conn, b, due_date="2026-10-23")
    fake_ai.answer = READ | {"title": "beta", "due": "2026-10-23"}
    db.update_task(conn, a, due_date="2026-10-22")
    page.evaluate(f"readTask({b})")
    page.wait_for_timeout(800)
    gets[0].continue_()
    page.wait_for_timeout(800)
    print("BETA ON", page.locator("table.cal a.ev", has_text="beta").locator("xpath=ancestor::td").get_attribute("data-date"))


def test_probe_double_tick(page, live):
    page.goto(live + "/calendar?view=agenda")
    n = page.locator("h2.agenda-head > b").first.text_content()
    page.route("**/complete", lambda r: (time.sleep(0.4), r.continue_()))
    row(page, "vacuum").locator("form.done button").dblclick()
    page.wait_for_timeout(1500)
    print("COUNT", n, page.locator("h2.agenda-head > b").first.text_content())


def test_probe_search_esc(page, live):
    page.goto(live + "/next")
    page.route("**/search/suggest*", lambda r: (time.sleep(0.4), r.continue_()))
    page.fill(".search input", "wall")
    page.wait_for_timeout(150)
    page.locator(".search input").press("Escape")
    page.wait_for_timeout(1000)
    print("BOX HIDDEN", page.locator(".search .suggest").get_attribute("hidden"))


def test_probe_field_order(page, live, conn):
    page.goto(live + "/tasks/1?embed=overlay")
    held = []
    def handle(r):
        if r.request.method == "POST" and not held:
            held.append(r); return
        r.continue_()
    page.route("**/tasks/1", handle)
    due = page.locator("input[name=due_date]")
    due.fill("2026-11-01"); due.press("Enter")
    page.wait_for_timeout(300)
    due.fill("2026-11-05"); due.press("Enter")
    page.wait_for_timeout(500)
    held[0].continue_()
    page.wait_for_timeout(800)
    print("DUE", db.get_task(conn, 1)["due_date"])
