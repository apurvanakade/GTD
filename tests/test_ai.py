import json
import logging
import re
import threading
import time
from datetime import datetime, timedelta

import pytest

import ai
import db
import gtd.smart_add
from app import app
from conftest import FETCH, TODAY, local, said as says, seed, use


READ = {"title": "", "category": "", "due": "", "recur": "", "remind": "", "contexts": [], "list": "", "project": "",
        "reason": ""}


NOTHING = {"changed": False, "suggestion": None, "said": [], "flashes": []}


def said(answer):
    """The read's toast as text, and its links: {text: href}."""
    return "".join(p["text"] for p in answer["said"]), {p["text"]: p["href"] for p in answer["said"] if "href" in p}


def added(client, conn, line, **form):
    """A task added by an add form's line, as a fetch (the capture dialog): its id, and the id capture() says to read."""
    r = client.post("/capture", data={"title": line, **form}, headers={"X-Requested-With": "fetch"}).get_json()
    return max(t["id"] for t in db.open_tasks(conn)), (r["reads"] or [None])[0]


def read(client, id):
    return client.post(f"/tasks/{id}/read").get_json()


def test_without_a_key_nothing_is_read_and_nothing_asks(client, conn):
    """Smart add, the review summary and the chat are all off: the app works as without them."""
    seed(conn)
    id, asked = added(client, conn, "pay rent on the first of every month")
    assert asked is None and read(client, id) == NOTHING
    client.post("/capture", data={"title": "call mum tomorrow"}, headers={"Referer": "/inbox"})
    html = client.get("/inbox").get_data(as_text=True)
    assert "data-read" not in html and "chat-bubble" not in html
    assert client.post("/chat", data={"text": "add milk"}).status_code == 400
    assert "review-summary" not in client.get("/review").get_data(as_text=True)
    assert client.post("/review/summary").status_code == 204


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
    assert sent["model"] == "claude-sonnet-5-5" and sent["output_config"]["format"]["type"] == "json_schema"
    assert [b["cache_control"] for b in sent["system"]] == [{"type": "ephemeral"}] * 2
    lists, asked = sent["system"][1]["text"], sent["messages"][0]["content"]
    assert "- Kitchen (outcome: Kitchen retiled)\n" in lists and "errands" in lists and "Discrete Math" in lists and "Done proj" not in lists
    assert "Filed in: the inbox" in asked and "Thursday 2026-10-22" in asked and "pay rent on the 1st" in asked and "2026-10-22" not in sent["system"][0]["text"]
    assert "inbox item" not in lists + asked  # no other task but each context's latest, newest first
    # Each context's latest tasks teach Claude what it's for; a repeat's instances count once, a closed task too.
    # They change with nearly every task, so they go in the message, not the cached lists, before the line.
    assert "- errands: parcel from Ann | vacuum\n" in asked and "- gone: Discrete Math: old tiles\n" in asked
    assert "parcel from Ann" not in lists and asked.index("Each context's latest tasks:") < asked.index("<line>")
    # A context is always given (a best guess at least), and only a known one, so a made-up one can't void the reading.
    assert sent["output_config"]["format"]["schema"]["properties"]["contexts"] == {
        "type": "array", "minItems": 1, "items": {"type": "string", "enum": ["errands", "gone", "morning"]}}
    assert "Always give at least one" in " ".join(ai.UNDERSTAND.split())
    # A place is always suggested for an inbox item, from what each place holds lately, and only a project that is.
    assert "Each project's latest steps:\n- Kitchen: quote from Bob | lay tiles | buy tiles\n" in asked
    assert "- Someday: juggle | write a book | sail | Languages: learn Italian\n" in asked and "- Waiting: parcel from Ann\n" in asked
    schema = sent["output_config"]["format"]["schema"]["properties"]
    assert "" not in schema["list"]["enum"] and schema["project"]["enum"] == ["", "Kitchen", "Stalled", "Waiting proj"]
    assert "always suggest the place it most likely belongs" in " ".join(ai.UNDERSTAND.split())
    vacuum = conn.execute("SELECT id FROM tasks WHERE title = 'vacuum'").fetchone()[0]
    db.complete_task(conn, vacuum, TODAY)  # its next instance keeps the contexts: still one example, now the newest
    assert db.context_examples(conn)["errands"] == ["vacuum", "Home: pay rent", "parcel from Ann"]
    assert db.context_examples(conn, most=1) == {"errands": ["vacuum"], "gone": ["Discrete Math: old tiles"],
                                                 "morning": ["vacuum"]}
    # A repeat needs a date, as on an add form: today. A list is an H0 step, suggested unless it's there already.
    fake_ai.answer = READ | {"title": "water plants", "recur": "Every  3 days", "list": "next"}
    id, _ = added(client, conn, "water plants every 3 days, next")
    answer = read(client, id)
    assert answer["suggestion"] == {"to": "h0", "place": "Next", "reason": ""} and said(answer)[1]["Next?"] == "/next"
    t = db.get_task(conn, id)
    assert (t["title"], t["recur"], t["due_date"], t["inbox"]) == ("water plants", "every 3 days", TODAY.isoformat(), 1)
    id, _ = added(client, conn, "water plants every 3 days, next", project_id="h0", step="next")
    assert read(client, id)["suggestion"] is None and "Filed in: Next" in fake_ai.calls[-1]["messages"][0]["content"]
    assert "" in fake_ai.calls[-1]["output_config"]["format"]["schema"]["properties"]["list"]["enum"]  # filed: none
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
    # A task given a context as it was added (@morning) is told so, and no other is guessed for it.
    fake_ai.answer = READ | {"title": "grade quiz", "due": "2026-10-23"}
    id, _ = added(client, conn, "grade quiz friday @morning")
    assert read(client, id)["changed"] and db.get_task(conn, id)["contexts"] == "morning"
    sent = fake_ai.calls[-1]
    assert "Contexts: morning\n<line>grade quiz friday</line>" in sent["messages"][0]["content"]
    assert sent["output_config"]["format"]["schema"]["properties"]["contexts"]["minItems"] == 0
    # A next action that gets a date leaves Next for the calendar: the answer says so.
    fake_ai.answer = READ | {"title": "ring the bank", "due": "2026-10-23"}
    id, _ = added(client, conn, "ring the bank on friday", project_id="h0", step="next")
    assert read(client, id)["flashes"] == ["Dated, so it's on the calendar, not Next: Fri Oct 23."]
    # With no contexts yet, any name Claude gives is ignored, not the reading's undoing.
    for x in db.contexts(conn):
        db.delete_context(conn, x["id"])
    fake_ai.answer = READ | {"title": "ring Ann", "due": "2026-10-23", "contexts": ["phone"]}
    id, _ = added(client, conn, "ring Ann friday")
    assert read(client, id)["changed"] and (db.get_task(conn, id)["due_date"], db.get_task(conn, id)["contexts"]) == (
        "2026-10-23", None)
    assert fake_ai.calls[-1]["output_config"]["format"]["schema"]["properties"]["contexts"] == {
        "type": "array", "items": {"type": "string"}}


def test_a_task_added_by_a_reloading_form_is_named_on_the_page_once(client, conn, fake_ai):
    page = {"Referer": "/inbox", "Sec-Fetch-Site": "same-origin"}  # a browser's form
    client.post("/capture", data={"title": "call mum tomorrow"}, headers=page)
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
    # Several lines (a mind sweep): each line's task is asked for, in the order typed, one with an @context too.
    r = client.post("/capture", data={"title": "water plants\nfeed cat @home\nwalk dog"}, headers=FETCH).get_json()
    new = {t["title"]: t["id"] for t in db.inbox_tasks(conn)}
    assert r["reads"] == [new["water plants"], new["feed cat"], new["walk dog"]]


def test_a_task_from_a_client_that_isnt_a_browser_is_read_on_the_server(client, conn, fake_ai, monkeypatch, caplog):
    """Journal posts a plain form from its server: no Sec-Fetch-Site (every browser sends it), no X-Requested-With.
    No JS will ask task_read(), so capture() reads it on a thread of its own, with its own connection."""
    seed(conn)
    threads = []

    def run(work):  # a real thread, outside any request, joined so the test can look
        threads.append(threading.Thread(target=work))
        threads[-1].start()
        threads[-1].join()
    monkeypatch.setattr(gtd.smart_add, "in_background", run)
    fake_ai.answer = READ | {"title": "pay rent", "due": "2026-11-01", "list": "project", "project": "Kitchen"}
    r = client.post("/capture", data={"title": "pay rent on the 1st for the kitchen"})
    assert r.status_code == 302 and len(threads) == 1 and len(fake_ai.calls) == 1
    t = db.get_task(conn, max(t["id"] for t in db.open_tasks(conn)))
    # Read as an add form's would be; where it goes is only a suggestion, kept on its row for the next page.
    assert (t["title"], t["due_date"], t["inbox"]) == ("pay rent", "2026-11-01", 1)
    assert "→ Kitchen" in client.get("/inbox").get_data(as_text=True)
    assert "data-read" not in client.get("/inbox").get_data(as_text=True)  # no page asks again
    # Only a title smart add reads (readable()): not a long one.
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
    monkeypatch.setattr(gtd.smart_add, "apply_reading", broken)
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
    assert added(client, conn, "x" * 501)[1] is None  # no one-liner: not to be read
    assert client.post("/capture", data={"link": "https://ex.com/", "page_title": "Ex"}, headers={"X-Requested-With": "fetch"}).get_json()["reads"] == []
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


def summary_answer(headline="", themes=(), questions=()):
    return {"headline": headline, "themes": [{"name": n, "gist": g} for n, g in themes],
            "questions": [{"kind": k, "id": i, "ask": a} for k, i, a in questions]}


def test_review_summary(client, conn, fake_ai, tmp_path):
    seed(conn)
    assert 'class="review-summary" data-load hidden' in client.get("/review").get_data(as_text=True)  # none yet: asked for by JS
    fake_ai.answer = summary_answer(" A quiet  week. ", [("Home", "Kettle descaled"), ("", "no name"), ("Work", "  ")], [
        ("task", 2, "Still buying them?"), ("project", 2, "What is the next step?"), ("task", 999, "no such task"),
        ("project", 4, "not in the digest"), ("task", 2, "said twice"), ("task", 7, "dated ahead: not a decision")])
    fake_ai.answer["questions"] += [{"kind": "goal", "id": 1, "ask": ""}, "junk"]
    r = client.post("/review/summary")
    html = r.get_data(as_text=True)
    assert r.status_code == 200 and "Written Thu Oct 22" in html
    assert '<span class="range">Fri Oct 16 – Thu Oct 22</span>' in html  # the seven days it covers
    # The headline, the digest's counts, the themes that say something, then the dated tasks ahead that don't repeat.
    assert '<p class="headline">A quiet week.</p>' in html
    assert re.findall(r"<div><dt>([^<]+)</dt><dd>([^<]+)</dd></div>", html) == [
        ("Tasks done", "2"), ("Projects done", "1"), ("Overdue", "1"), ("Waiting", "3"), ("Inbox", "3"), ("Home", "Kettle descaled")]
    ahead = re.search(r'<dl class="rows ahead">(.*?)</dl>', html).group(1)
    assert [(day, re.findall(r'<a href="/tasks/\d+">([^<]+)</a>', tasks)) for day, tasks in
            re.findall(r"<dt>([^<]+)</dt><dd>(.*?)</dd>", ahead)] == [
        ("Thu Oct 22", ["quote from Bob"]), ("Sat Oct 24", ["call mum"]), ("Tue Oct 27", ["parcel from Ann"])]  # no vacuum, no bins
    assert re.findall(r'<li><a href="(/\w+/\d+)">([^<]+)</a><span class="hint">([^<]+)<', html) == [
        ("/tasks/2", "buy tiles", "Still buying them?"), ("/projects/2", "Stalled", "What is the next step?")]
    sent = fake_ai.calls[0]
    assert sent["model"] == ai.SUMMARY_MODEL == "claude-sonnet-5-5"
    asked = sent["messages"][0]["content"]
    assert "task 2: buy tiles (Kitchen), due Thu Oct 1 (3w ago)" in asked and "project 2: Stalled: No next action, no desired outcome" in asked
    assert "parcel from Ann (H0), added today, follow up Tue Oct 27\n" in asked  # how long ago it was written down; not "since"
    assert "Done proj" in asked and "descale kettle" in asked and "Inbox: 3" in asked and "Today: Thu Oct 22\n" in asked
    assert "2026-" not in asked  # every date in words: Claude copies a weekday, never works one out
    assert "The seven days: Fri Oct 16 to today" in asked
    assert "from email" not in asked and "Plumber" not in asked  # no notes, no reference
    assert sent["system"][0]["cache_control"] == {"type": "ephemeral"} and fake_ai.options == {"timeout": 60}
    # Kept for the week, in a file beside the database: the page shows it, and it isn't asked again.
    assert (tmp_path / "review-summary.json").exists()
    page = client.get("/review").get_data(as_text=True)
    assert "A quiet week." in page and "data-load" not in page and client.post("/review/summary").status_code == 200
    assert len(fake_ai.calls) == 1
    db.complete_task(conn, 2, TODAY)  # decided since: no longer listed
    db.complete_task(conn, 7, TODAY)  # Ahead is as it is now, not as it was written
    page = client.get("/review").get_data(as_text=True)
    assert "Still buying them?" not in page and "call mum" not in page
    fake_ai.answer = summary_answer(themes=[("Work", "Second take.")])  # themes alone will do
    html = client.post("/review/summary", data={"fresh": "1"}).get_data(as_text=True)  # ↻
    assert "<dt>Work</dt><dd>Second take.</dd>" in html and "headline" not in html and len(fake_ai.calls) == 2
    fake_ai.error = TimeoutError("slow")  # a failed ↻ keeps the one there is
    assert client.post("/review/summary", data={"fresh": "1"}).status_code == 204
    assert "Second take." in client.get("/review").get_data(as_text=True)
    app.config["TODAY"] = TODAY + timedelta(days=4)  # Monday: a new week, and no answer
    assert client.post("/review/summary").status_code == 204
    page = client.get("/review").get_data(as_text=True)
    assert "Second take." not in page and 'class="review-summary" data-load hidden' in page
    n = len(fake_ai.calls)
    assert client.post("/review/summary").status_code == 204 and len(fake_ai.calls) == n  # not asked again straight away
    fake_ai.error, fake_ai.answer = None, summary_answer(" ", questions=[("task", 4, "Chase Bob?")])  # no headline, no themes: none
    assert client.post("/review/summary", data={"fresh": "1"}).status_code == 204
    # One saved in an older shape (the paragraphs before) isn't shown: the page asks for a new one.
    (tmp_path / "review-summary.json").write_text(json.dumps({"week": "2026-W44", "since": "2026-10-20", "made": "2026-10-26",
                                                               "figures": {}, "parts": {"moved": "Old shape."}, "decisions": []}))
    page = client.get("/review").get_data(as_text=True)
    assert "Old shape." not in page and 'class="review-summary" data-load hidden' in page


def test_the_summary_is_written_through_a_temp_file_of_its_own(client, conn, fake_ai, tmp_path):
    (tmp_path / "review-summary.json.tmp").mkdir()  # another writer's fixed temp name in the way
    fake_ai.answer = summary_answer("A week.")
    assert client.post("/review/summary").status_code == 200
    assert json.loads((tmp_path / "review-summary.json").read_text())["headline"] == "A week."
    assert sorted(p.name for p in tmp_path.iterdir() if "summary" in p.name) == ["review-summary.json", "review-summary.json.tmp"]


def chat(client, text, **form):
    """One chat turn: its events, as the stream gives them."""
    r = client.post("/chat", data={"text": text, **form})
    assert r.status_code == 200 and r.mimetype == "application/x-ndjson"
    return [json.loads(line) for line in r.get_data(as_text=True).splitlines()]


def told(call):
    """The tool results the last message of a call to Claude carries: {tool_use_id: (content, is_error)}."""
    return {b["tool_use_id"]: (b["content"], b.get("is_error", False)) for b in call["messages"][-1]["content"]}


def test_chat(client, conn, fake_ai, tmp_path):
    """The chat bubble: Claude reads with SQL and changes the data through db's functions, so the app's rules hold;
    the conversation goes on across turns until New chat or until it's stale."""
    s = seed(conn)
    assert 'class="chat-bubble' in client.get("/inbox").get_data(as_text=True)
    garden = conn.execute("SELECT max(id) FROM projects").fetchone()[0] + 1
    fake_ai.reply(use("query", sql="SELECT id, title FROM projects WHERE title = 'Kitchen'"))
    fake_ai.reply(use("add_task", "a", title="buy grout", where="project", project_id=1, due="friday", contexts=["shop"]),
                  use("set_task_state", "b", id=5, action="complete"),  # vacuum, weekly
                  use("add_project", "c", title="Garden", outcome="Lawn reseeded"))
    fake_ai.reply(says("All three done."))
    asked = "add buy grout to the kitchen for friday @shop, tick off vacuum, new project Garden"
    events = chat(client, asked, page="/next", open="/tasks/2")
    grout = next(t["id"] for t in db.open_tasks(conn) if t["title"] == "buy grout")
    assert events == [
        {"type": "change", "text": "Added “buy grout” to Kitchen", "href": f"/tasks/{grout}"},
        {"type": "change", "text": "Done “vacuum”", "href": "/tasks/5"},
        {"type": "change", "text": "Added project “Garden”", "href": f"/projects/{garden}"},
        {"type": "text", "text": "All three done."},
        {"type": "done", "changed": True}]
    t = db.get_task(conn, grout)
    assert (t["step"], t["due_date"], t["contexts"]) == ("later", "2026-10-23", "shop")  # a new step is later: next is a choice
    assert db.get_task(conn, 5)["state"] == "done"
    assert [x["due_date"] for x in db.open_tasks(conn) if x["title"] == "vacuum"] == ["2026-10-29"]  # its next instance
    assert db.get_project(conn, garden)["outcome"] == "Lawn reseeded"
    first = fake_ai.calls[0]
    assert first["model"] == ai.CHAT_MODEL == "claude-haiku-5-5" and fake_ai.options == {"timeout": ai.CHAT_TIMEOUT}
    [message] = first["messages"]
    assert re.fullmatch(r"\[Thu 2026-10-22 \d\d:\d\d; page /next; open /tasks/2\]\n" + asked, message["content"])
    assert "CREATE TABLE IF NOT EXISTS tasks" in first["system"][0]["text"] and first["cache_control"] == {"type": "ephemeral"}
    assert {x["name"] for x in first["tools"]} >= {"query", "add_task", "update_task", "set_task_state"}
    assert told(fake_ai.calls[1]) == {"t1": ('[{"id": 1, "title": "Kitchen"}]', False)}
    assert set(told(fake_ai.calls[2])) == {"a", "b", "c"}  # every result of one response in one message

    # The next turn goes on from the last. Reading never writes; a waiting task doesn't repeat; a bad date is Claude's to fix.
    fake_ai.reply(use("query", sql="UPDATE tasks SET title = 'x'"), use("query", "t2", sql=f"ATTACH '{tmp_path}/x.db' AS x"))
    fake_ai.reply(use("update_task", id=grout, where="waiting", recur="weekly"),
                  use("update_task", "t2", id=grout, due="someday soon"), use("update_task", "t3", id=999, title="x"))
    fake_ai.reply(says("I couldn't."))
    assert chat(client, "now make it weekly") == [{"type": "text", "text": "I couldn't."}, {"type": "done", "changed": False}]
    assert len(fake_ai.calls[3]["messages"]) == 7  # turn one's six, and this one
    errors = told(fake_ai.calls[4])
    assert all(bad for _, bad in errors.values()) and "not authorized" in errors["t1"][0] and "not authorized" in errors["t2"][0]
    assert told(fake_ai.calls[5]) == {"t1": ("A waiting or someday task doesn't repeat.", True),
                                      "t2": ("Unreadable date 'someday soon'.", True), "t3": ("No task 999.", True)}
    assert "x" not in {t["title"] for t in db.open_tasks(conn)} and db.get_task(conn, grout)["step"] == "later"
    assert not (tmp_path / "x.db").exists()

    # Filing: to H0 waiting keeps its date; back to the inbox drops all but title, category and notes; to Reference.
    fake_ai.reply(use("update_task", id=grout, where="waiting"))
    fake_ai.reply(says(""))
    chat(client, "I'm waiting on it")
    t = db.get_task(conn, grout)
    assert (t["project_id"], t["ground"], t["step"], t["due_date"]) == (None, 1, "waiting", "2026-10-23")
    fake_ai.reply(use("update_task", id=grout, where="inbox", category="Home"), use("update_task", "t2", id=1, where="reference"))
    fake_ai.reply(says(""))
    events = chat(client, "back to the inbox, and the inbox item is reference")
    t = db.get_task(conn, grout)
    assert (t["inbox"], t["due_date"], t["contexts"], t["label"]) == (1, None, None, "Home: buy grout")
    assert db.get_task(conn, 1) is None and events[1]["text"] == "Filed “inbox item” to Reference"

    # Horizons: a goal serving Home, Work's balance and vision line, a project under the goal; each level's own fields,
    # an H0 task alone hanging under one, purpose kept.
    fake_ai.reply(use("add_horizon", "a", level="goal", title="Grow food", outcome="A bed of greens", serves=s["area"]),
                  use("update_horizon", "b", id=s["work"], balance=-2, vision="Calm weeks"),
                  use("update_horizon", "c", id=s["goal"], vision="x"), use("update_task", "d", id=3, serves=s["goal"]),
                  use("delete_horizon", "e", id=db.horizons(conn)["purpose"][0]["id"]))
    fake_ai.reply(says(""))
    events = chat(client, "a goal to grow food under Home; Work gets too little attention")
    grow = next(g["id"] for g in db.horizons(conn)["goal"] if g["title"] == "Grow food")
    assert [e.get("text") for e in events] == ["Added goal “Grow food”", "Changed area “Work”", None]
    assert events[0]["href"] == f"/horizons/{grow}"
    g, w = db.get_horizon(conn, grow), db.get_horizon(conn, s["work"])
    assert (g["area_id"], g["outcome"], w["balance"], w["vision"]) == (s["area"], "A bed of greens", -2, "Calm weeks")
    errors = told(fake_ai.calls[-1])
    assert errors["c"] == ("A goal has no vision.", True) and errors["d"] == ("task 3 is not an H0 task", True)
    assert errors["e"] == ("The purpose can't be deleted.", True)
    vacuum = next(t["id"] for t in db.open_tasks(conn) if t["title"] == "vacuum")  # the next instance, serving Home too
    serves = lambda: conn.execute("SELECT area_id FROM task_areas WHERE task_id = ?", (vacuum,)).fetchone()
    assert serves()[0] == s["area"]
    fake_ai.reply(use("update_project", id=s["stalled"], serves=grow), use("update_task", "t2", id=vacuum, serves=None))
    fake_ai.reply(says(""))
    chat(client, "Stalled serves the new goal; vacuum serves nothing")
    assert conn.execute("SELECT horizon_id FROM project_horizons WHERE project_id = ?", (s["stalled"],)).fetchone()[0] == grow
    assert serves() is None

    # Contexts: a rename onto another's name merges; a delete; a name that can't be one.
    ids = {x["name"]: x["id"] for x in db.contexts(conn)}
    fake_ai.reply(use("update_context", id=ids["errands"], name="@morning"), use("delete_context", "t2", id=ids["gone"]),
                  use("update_context", "t3", id=ids["morning"], name="two words"))
    fake_ai.reply(says(""))
    events = chat(client, "fold errands into morning, drop gone")
    assert events[:2] == [{"type": "change", "text": "Merged @errands into @morning", "href": None},
                          {"type": "change", "text": "Deleted @gone", "href": None}]
    assert [x["name"] for x in db.contexts(conn)] == ["shop", "morning"] and "two words" in told(fake_ai.calls[-1])["t3"][0]
    assert db.get_task(conn, vacuum)["contexts"] == "morning"

    # The timer: stop what's running, nothing to stop, start another; an entry's times (local), never ahead or reversed.
    measure = next(t["id"] for t in db.open_tasks(conn) if t["title"] == "measure wall")
    fake_ai.reply(use("timer", action="stop"), use("timer", "t2", action="stop"),
                  use("timer", "t3", action="start", task_id=measure),
                  use("update_time_entry", "t4", id=1, start="2026-10-21 09:00"),
                  use("update_time_entry", "t5", id=1, end="2026-10-25 09:00"),
                  use("update_time_entry", "t6", id=1, end="2026-10-20 09:00"), use("delete_time_entry", "t7", id=2))
    fake_ai.reply(says(""))
    events = chat(client, "stop the timer, time measuring the wall, fix yesterday's entry")
    assert [e["text"] for e in events if e["type"] == "change"] == [
        "Stopped the timer on “call mum”", "Started the timer on “measure wall”", "Changed a time entry of “buy tiles”",
        "Deleted a time entry of “call mum”"]
    assert db.timer_running(conn)["task_id"] == measure and db.get_entry(conn, 2) is None
    assert db.get_entry(conn, 1)["start_time"] == db.iso(datetime(2026, 10, 21, 9, 0).astimezone())
    errors = told(fake_ai.calls[-1])
    assert errors["t2"] == ("The timer isn't running.", True) and errors["t5"] == ("2026-10-25 09:00 is in the future.", True)
    assert errors["t6"] == ("The end is before the start.", True)

    # Moves: in a task list, among a project's steps, the projects, the areas, the contexts.
    mail = next(t["id"] for t in db.open_tasks(conn) if t["title"] == "sort mail")
    fake_ai.reply(use("move", kind="task", id=mail, to="after", other_id=measure),
                  use("move", "t2", kind="project", id=s["stalled"], to="top"),
                  use("move", "t3", kind="area", id=s["work"], to="before", other_id=s["area"]),
                  use("move", "t4", kind="step", id=4, to="bottom"),
                  use("move", "t5", kind="task", id=3, to="top"), use("move", "t6", kind="project", id=1, to="before"))
    fake_ai.reply(says(""))
    events = chat(client, "sort mail after measure wall, Stalled first, Work above Home, Bob's quote last")
    assert [e["text"] for e in events if e["type"] == "change"] == [
        "Moved “Home: sort mail” after “measure wall”", "Moved “Stalled” to the top", "Moved “Work” before “Home”",
        "Moved “quote from Bob” to the bottom"]
    nexts = [t["id"] for t in db.next_list(conn)]
    assert nexts.index(mail) == nexts.index(measure) + 1
    assert db.open_projects(conn)[0]["id"] == s["stalled"]
    assert [h["id"] for h in db.horizons(conn)["area"]] == [s["work"], s["area"]]
    assert [t["id"] for t in db.project_tasks(conn, s["active"])][-1] == 4
    errors = told(fake_ai.calls[-1])
    assert "use kind=step" in errors["t5"][0] and errors["t6"] == ("before needs other_id.", True)

    # A failed call: nothing of the turn is kept, so the conversation stays valid.
    kept = json.loads((tmp_path / "chat.json").read_text())["messages"]
    fake_ai.error = TimeoutError("slow")
    assert chat(client, "hello")[0] == {"type": "error", "text": "Claude couldn't be reached. Nothing more was changed."}
    assert json.loads((tmp_path / "chat.json").read_text())["messages"] == kept
    fake_ai.error = None
    # Cut off asking for a tool, or the page left mid-turn: no tool use is kept without its result.
    fake_ai.reply(use("add_task", title="half", where="inbox"))
    fake_ai.replies[-1].stop_reason = "max_tokens"
    assert chat(client, "add half")[-2] == {"type": "error", "text": "Claude stopped (max_tokens)."}
    assert json.loads((tmp_path / "chat.json").read_text())["messages"] == kept
    fake_ai.reply(use("add_task", title="left", where="inbox"))
    fake_ai.reply(says("Added."))
    r = client.post("/chat", data={"text": "add left"}, buffered=False)
    assert json.loads(next(iter(r.response)))["type"] == "change"
    r.close()
    assert json.loads((tmp_path / "chat.json").read_text())["messages"] == kept
    fake_ai.replies.clear()

    # Untouched for over an hour: a new conversation.
    (tmp_path / "chat.json").write_text(json.dumps({"messages": kept, "used": time.time() - 7200}))
    fake_ai.reply(says("Hi."))
    assert chat(client, "hello")[0] == {"type": "fresh"} and len(fake_ai.calls[-1]["messages"]) == 1
    # New chat forgets it.
    assert client.post("/chat/new").status_code == 204 and not (tmp_path / "chat.json").exists()



def test_a_suggestion_stays_on_its_row_until_answered(client, conn, fake_ai):
    """Saved with the task, so every page and device shows it; dismissing, filing or closing the task spends it."""
    seed(conn)
    fake_ai.answer = READ | {"title": "grout colour", "list": "project", "project": "Kitchen", "reason": "tiles"}

    def suggested(line="grout colour"):
        id, _ = added(client, conn, line)
        read(client, id)
        return id

    def chip(id, path="/inbox"):
        html = client.get(path).get_data(as_text=True)
        row = re.search(rf'<li class="task[^>]*data-id="{id}".*?</li>', html, re.S)
        return row and 'class="suggestion"' in row[0] and row[0]

    id = suggested()
    assert 'data-to="1"' in chip(id) and 'title="tiles"' in chip(id) and "→ Kitchen" in chip(id)
    db.update_project(conn, 1, title="Bathroom")
    assert "→ Bathroom" in chip(id)  # the place's name as it is now
    db.update_project(conn, 1, title="Kitchen")
    db.update_task(conn, id, title="grout color")  # not a move: it stays
    assert chip(id)
    assert client.post(f"/tasks/{id}/unsuggest", headers=FETCH).status_code == 204
    assert not chip(id)
    for spend in (lambda i: client.post("/tasks/move", data={"id": i, "project_id": "someday"}, headers=FETCH),
                  lambda i: client.post(f"/tasks/{i}/complete"),
                  lambda i: client.post(f"/tasks/{i}/delete")):
        id = suggested()
        spend(id)
        assert not conn.execute("SELECT 1 FROM task_suggestions WHERE task_id = ?", (id,)).fetchone()
    step = db.add_task(conn, "tile samples", step="later", project_id=2)
    db.suggest_place(conn, step, 1, "tiles")
    db.close_project(conn, 2, "done")  # closes its steps too
    db.revive_project(conn, 2)
    assert not db.get_task(conn, step)["suggest_to"]
    id = suggested()
    db.close_project(conn, 1, "done")
    assert not chip(id)  # a closed project is no place to file
    fake_ai.answer = READ | {"title": "wifi code", "list": "reference"}
    assert 'data-to="reference"' in chip(suggested("wifi code"))
