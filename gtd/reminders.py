"""Reminders: a background thread posts each due reminder to ntfy, which pushes it to the phone. Only with NTFY_URL
set. Started by start_reminders(): from gunicorn's post_worker_init (gunicorn.conf.py; one worker, so one thread)
or by app.py's dev server, never on import."""
import json
import os
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

from flask import abort

import db
from .core import GTD_URL, app, conn, now, today

NTFY_URL = os.environ.get("NTFY_URL")  # the ntfy topic reminders are POSTed to; unset (dev, tests): none are sent
LATE = timedelta(minutes=2)  # a reminder sent later than this (the app was down) says when it was due
SNOOZE = timedelta(minutes=15)


def ntfy(t, at):
    """Publish as JSON (any title, no header encoding): the title, then the task's project and due date, the first
    line of its notes, and a late note. With GTD_URL: a tap opens the task; Done and Snooze buttons call the app."""
    lines = [(t["project_title"] or ("H0" if t["ground"] else "Inbox")) + (f" · due {t['due_date']}" if t["due_date"] else "")]
    lines += [line.strip() for line in (t["notes"] or "").splitlines() if line.strip()][:1]
    due = datetime.fromisoformat(t["remind_at"])
    if at - due > LATE:
        due, local_at = due.astimezone(), at.astimezone()
        lines.append("Late: was due " + due.strftime("%H:%M" if due.date() == local_at.date() else "%Y-%m-%d %H:%M"))
    base, topic = NTFY_URL.rsplit("/", 1)
    msg = {"topic": topic, "title": t["label"], "message": "\n".join(lines), "tags": ["bell"]}
    if GTD_URL:
        task = f"{GTD_URL}/tasks/{t['id']}"
        msg["click"] = task
        msg["actions"] = [  # an ntfy "http" action: the phone makes the request without opening anything
            {"action": "http", "label": "Done", "url": f"{task}/complete", "method": "POST",
             "headers": {"X-Requested-With": "fetch"}, "clear": True},
            {"action": "http", "label": "Snooze 15m", "url": f"{task}/snooze", "method": "POST", "clear": True}]
    urllib.request.urlopen(urllib.request.Request(base + "/", data=json.dumps(msg).encode(),
                                                  headers={"Content-Type": "application/json"}), timeout=10)


def send_reminders(c, at, send):
    """Send every due reminder. One ntfy rejects (4xx but 429) is given up, marked sent; any other failure stays
    unsent and is tried again next time."""
    for t in db.due_reminders(c, at):
        try:
            send(t, at)
        except urllib.error.HTTPError as err:
            if 400 <= err.code < 500 and err.code != 429:
                app.logger.error("reminder %s rejected, given up: %s", t["id"], err)
                db.mark_reminded(c, t["id"], at)
            else:
                app.logger.warning("reminder %s not sent: %s", t["id"], err)
        except OSError as err:
            app.logger.warning("reminder %s not sent: %s", t["id"], err)
        else:
            db.mark_reminded(c, t["id"], at)


@app.post("/tasks/<int:id>/snooze")
def snooze(id):
    """The notification's Snooze button: remind again in SNOOZE. A finished task stays as it is."""
    c = conn()
    t = db.get_task(c, id) or abort(404)
    if t["state"] == "open":
        db.update_task(c, id, today=today(), remind_at=db.iso(now() + SNOOZE))
    return "", 204


def reminder_loop():
    while True:
        time.sleep(60 - time.time() % 60)  # on the minute, so a 9:00 reminder comes at 9:00
        try:
            c = db.connect(app.config.get("DB_PATH"))
            try:
                send_reminders(c, datetime.now(timezone.utc), ntfy)
            finally:
                c.close()
        except Exception:
            app.logger.exception("reminders")


def start_reminders():
    """With NTFY_URL, the reminder thread: one per process serving the app (gunicorn's worker, app.py's dev server).
    Not in the debug reloader's watcher (GTD_DEBUG, run by app.run() without WERKZEUG_RUN_MAIN), whose child serves
    and sends, or each would send. Whether it started one."""
    if NTFY_URL and not (os.environ.get("GTD_DEBUG") and os.environ.get("WERKZEUG_RUN_MAIN") != "true"):
        threading.Thread(target=reminder_loop, daemon=True, name="reminders").start()
        return True
    return False
