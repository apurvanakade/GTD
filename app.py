"""The entry point: gunicorn serves `app:app` (gunicorn.conf.py starts the reminder thread), and `uv run app.py` is the
bare dev server. The app itself is the gtd package."""
import os

from gtd import app  # noqa: F401
from gtd.reminders import start_reminders

if __name__ == "__main__":
    start_reminders()
    app.run(host=os.environ.get("GTD_HOST", "127.0.0.1"), port=int(os.environ.get("GTD_PORT", 5005)),
            debug=bool(os.environ.get("GTD_DEBUG")))
