"""Read by gunicorn from the directory it starts in (the checkout): the reminder thread starts in the worker that
serves the app, once it's booted, never on import (so not in a test, a script or gunicorn's master)."""


def post_worker_init(worker):
    from gtd.reminders import start_reminders
    if start_reminders():
        worker.log.info("reminder thread started")
