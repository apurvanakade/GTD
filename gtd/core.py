"""The Flask app and what every part of it shares: the request's connection, today and now, the same-origin check,
how a route answers (fetched(), back(), fetch_or_back()), the context processor and the template filters."""
import os
from datetime import date, datetime, timedelta, timezone

from flask import Flask, abort, flash, g, redirect, request, session, url_for

import ai
import db

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # the checkout: templates/ and static/ are here
app = Flask("app", root_path=ROOT)
app.secret_key = os.environ.get("GTD_SECRET", os.urandom(16))
GTD_URL = (os.environ.get("GTD_URL") or "").rstrip("/")  # the app's own address, so a reminder opens its task


def conn():
    if "db" not in g:
        g.db = db.connect(app.config.get("DB_PATH"))
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    c = g.pop("db", None)
    if c is not None:
        try:
            c.execute("PRAGMA optimize")  # refreshes the statistics ANALYZE made, when the data has changed enough
        finally:
            c.close()


def today():
    return app.config.get("TODAY") or date.today()


def now():
    return app.config.get("NOW") or datetime.now(timezone.utc)


def local_now():
    """Naive local time, as dates.parse_when() takes it."""
    return datetime.combine(today(), now().astimezone().time())


@app.before_request
def same_origin_only():
    """There's no login, so refuse a write another site's page makes the browser send (CSRF). Browsers say where a
    request comes from in Sec-Fetch-Site; clients that aren't browsers (the phone's ntfy buttons) don't send it."""
    if request.method == "POST" and request.headers.get("Sec-Fetch-Site", "same-origin") not in ("same-origin", "none"):
        abort(403)


# The task lists: base.html puts the capture line on them, adding to the inbox like the capture dialog.
CAPTURE_VIEWS = ("inbox", "next_view", "waiting", "someday")

# The context filter: the checkboxes on Site info (static/filter.js), kept in the `contexts` cookie as ids joined by "-".
# It holds across pages but only thins the working lists: Next, Waiting and the Calendar. Not the Inbox,
# where everything lands, nor Someday (its ideas aren't picked by context; a task's contexts are kept), the project pages, the review or the nav's dots.
FILTERED_VIEWS = ("next_view", "waiting", "calendar_view")

# A record reached by URL opens over its list: ?project=, ?horizon=, ?reference=, ?task= (a project's step over its
# project, so in that order).
OVERLAYS = (("project", "project_view"), ("horizon", "horizon_view"), ("reference", "reference_view"),
            ("task", "task_view"))
STOPPED = timedelta(minutes=10)  # how long a stopped timer's pill stays, to finish its task or start it again
DAY = "%a %b %-d"  # a date in words, as the Due and Repeats previews show it
WHEN = "%a %b %-d, %H:%M"  # a reminder time in words, as the preview and capture's flash show it


@app.context_processor
def template_globals():
    timer = db.timer_running(conn())
    # A record's page in a frame, without chrome: "overlay" (every task, project, horizon and reference item opens in
    # one). base.html leaves out the nav, bar and pill there, so their numbers aren't worked out.
    embed = request.args.get("embed")
    return {"counts": None if embed else db.counts(conn(), today()), "today": today().isoformat(),
            "timer": timer, "stopped": None if timer or embed else stopped_timer(), "embed": embed,
            "capture_line": request.endpoint in CAPTURE_VIEWS, "filtered_view": request.endpoint in FILTERED_VIEWS,
            "overlays": [] if embed else opened(),
            "open_projects": db.open_projects(conn()),  # every task form's File to (the capture dialog's on every page)
            "app_url": GTD_URL or request.host_url.rstrip("/"), "ai": ai.enabled(),
            "fetched": fetched(), "contexts": all_contexts(), "categories": db.categories(conn()), "filter_ids": [x["id"] for x in chosen_contexts()],
            "context_filter": [x["name"] for x in chosen_contexts()], "hidden_by_filter": g.get("hidden_by_filter", 0),
            "page_counts": db.context_counts(conn(), g.get("page_tasks", ()))}


def opened():
    """The overlays a page opens with, bottom first: their frames' URLs."""
    return [url_for(view, id=id, embed="overlay") for kind, view in OVERLAYS
            if (id := request.args.get(kind, type=int))]


def stopped_timer():
    """The entry just stopped, while its pill stays: its task still open, within STOPPED, and not dismissed (×)."""
    e = db.timer_last(conn())
    if (e and e["task_state"] == "open" and now() - datetime.fromisoformat(e["end_time"]) <= STOPPED
            and session.get("pill_dismissed") != e["id"]):
        return e


def form_value(name):
    """Stripped form value, or None when blank."""
    return (request.form.get(name) or "").strip() or None


def digits(s):
    """Whether `s` is a whole number in ASCII digits: str.isdigit() also takes "²", which int() refuses."""
    return s.isascii() and s.isdigit()


def form_ids():
    """A drag-and-drop's ids in their new order (the form's comma-separated `ids`); 400 for one that isn't an id."""
    ids = [i.strip() for i in request.form.get("ids", "").split(",") if i.strip()]
    if not all(map(digits, ids)):
        abort(400)
    return [int(i) for i in ids]


def new_project_made(title, **fields):
    """Every new project is made here, so a background save that made one tells its page (projects_changed())."""
    g.projects_changed = True
    return db.add_project(conn(), title, **fields)


@app.after_request
def projects_changed(r):
    """The page's project lists (project_select(), places() as the drop panel and the File to menu) are stale once a project is made in the
    background: the header has refreshProjects() in static/net.js redraw them all."""
    if g.get("projects_changed"):
        r.headers["X-Projects-Changed"] = "1"
    return r


def fetched():
    """A background save by the page's JS (X-Requested-With: fetch), which updates the page itself."""
    return request.headers.get("X-Requested-With") == "fetch"


def warn(message):
    """Something typed couldn't be read or won't show. A flash, once a request (several lines added at once read the
    same boxes), and the bookmarklet's popup stays open to show it (capture())."""
    g.warned = True
    if message not in g.setdefault("warnings", set()):
        g.warnings.add(message)
        flash(message)


def back(default="next_view", **args):
    """Stay on the page the form was on: nothing jumps elsewhere unless you follow a link or "Save & exit"."""
    return redirect(request.referrer or url_for(default, **args))


def fetch_or_back(default="next_view", **args):
    """A done write's answer: 204 to a fetch (fetched(): the page's JS updates the page itself), else back()."""
    return ("", 204) if fetched() else back(default, **args)


def midnight(d):
    """The local midnight starting day `d`, as an aware time."""
    return datetime.combine(d, datetime.min.time()).astimezone()


def all_contexts():
    """db.contexts(), read once per page: it asks for them several times (Site info, the filter, the menu). A POST
    reads them afresh, since it may have changed them."""
    if request.method != "GET":
        return db.contexts(conn())
    if "contexts" not in g:
        g.contexts = db.contexts(conn())
    return g.contexts


CONTEXT_COLORS = 6  # .c-0 … .c-5 in style.css


@app.template_global()
def ctx_class(names):
    """The color class ("c-N", or "" for none) of the first of these contexts (space-separated, as a task's `contexts`)
    in the contexts' order. A context's color is its place in that order counted from the bottom: a new context, made
    on top, recolors none of the others, and any six next to each other never share one."""
    if "context_places" not in g or request.method != "GET":
        contexts = all_contexts()
        g.context_places = {x["name"].lower(): (i, len(contexts) - 1 - i) for i, x in enumerate(contexts)}
    found = [g.context_places[n.lower()] for n in (names or "").split() if n.lower() in g.context_places]
    return f"c-{min(found)[1] % CONTEXT_COLORS}" if found else ""


def chosen_contexts():
    """The contexts checked, in their order; a deleted one's id means nothing."""
    ids = request.cookies.get("contexts", "").split("-")
    return [x for x in all_contexts() if str(x["id"]) in ids]


@app.template_filter()
def local_date(utc):
    """The local date of a SQLite datetime('now') stamp, which is UTC: a task finished at 9pm is done today."""
    return datetime.fromisoformat(utc).replace(tzinfo=timezone.utc).astimezone().date().isoformat() if utc else ""


@app.template_filter()
def short_date(d):
    """The last review's date, as the Due preview's (DAY): Sun Nov 15, with the year when it isn't this one."""
    return d.strftime(DAY if d.year == today().year else DAY + " %Y")


@app.template_filter()
def days_ago(d):
    """How long ago a local date was: today, 3d ago, 2w ago, 4mo ago."""
    days = (today() - d).days
    return "today" if days <= 0 else f"{days}d ago" if days < 14 else f"{days // 7}w ago" if days < 60 else f"{days // 30}mo ago"


@app.template_filter()
def ago(utc):
    """How long ago a UTC stamp was, by local date: today, 3d ago, 2w ago, 4mo ago; never without one."""
    return days_ago(date.fromisoformat(local_date(utc))) if utc else "never"


@app.template_filter("local_input")
def local_input(iso):
    """A stored UTC time as the local "YYYY-MM-DDTHH:MM" a datetime-local input shows."""
    return datetime.fromisoformat(iso).astimezone().strftime("%Y-%m-%dT%H:%M")


@app.template_filter("local_minute")
def local_minute(iso, fmt="%Y-%m-%d %H:%M"):
    """A stored UTC time as the local "YYYY-MM-DD HH:MM" the reminder box shows and dates.parse_when() reads back."""
    return iso and datetime.fromisoformat(iso).astimezone().strftime(fmt)


@app.template_filter("hm")
def hm(seconds):
    m = round(seconds or 0) // 60
    return f"{m // 60}h {m % 60:02d}m"


@app.template_filter("hms")
def hms(seconds):
    s = max(0, int(seconds or 0))
    return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}"


@app.template_filter("elapsed")
def elapsed(iso):
    return hms((now() - datetime.fromisoformat(iso)).total_seconds())


@app.template_filter("epoch_ms")
def epoch_ms(iso):
    return int(datetime.fromisoformat(iso).timestamp() * 1000)


@app.template_global()
def horizon_url(h):
    """Where a horizon opens: a goal's or area's overlay, or purpose's or vision's card."""
    if h["level"] in ("goal", "area"):
        return url_for("horizon_view", id=h["id"])
    return url_for("horizons_view", level=h["level"])


# static/*.js are ES modules. Each one's URL carries its file's mtime (?v=), through base.html's import map, so a page
# loads every module from the same deploy: a module cached from before one can't run beside the new ones. What a
# stamped URL serves never changes, so the browser keeps it (STAMPED_MAX_AGE) instead of asking again on every page;
# the modules then run as soon as the page is in, as the plain scripts did. The pages that load their own
# (move_panel()'s move.js, calendar.html's calendar.js) aren't preloaded everywhere.
OWN_PAGES = ("move.js", "calendar.js")
STAMPED_MAX_AGE = 365 * 24 * 3600


def send_file_max_age(_filename):
    """How long the browser keeps a static file: a stamped one (?v=) a year; anything else is asked for again
    (Flask's default, a conditional request)."""
    return STAMPED_MAX_AGE if request.args.get("v") else None


app.get_send_file_max_age = send_file_max_age


@app.template_global()
def js_url(name):
    """A static module's URL, stamped with its file's mtime."""
    return url_for("static", filename=name, v=int(os.path.getmtime(os.path.join(app.static_folder, name))))


@app.template_global()
def js_modules():
    """base.html's import map, `urls` {plain URL: stamped URL} for every static/*.js, and `preload`, the stamped URLs
    of what static/app.js imports (every module but OWN_PAGES and app.js itself)."""
    names = sorted(n for n in os.listdir(app.static_folder) if n.endswith(".js"))
    urls = {url_for("static", filename=n): js_url(n) for n in names}
    return {"urls": urls, "preload": [js_url(n) for n in names if n not in (*OWN_PAGES, "app.js")]}
