"""The web app: one Flask `app` (gtd.core) and every route on it, one module per part. Each module imports only the
ones before it here; importing the package registers every route."""
from . import core, forms, smart_add, lists, projects, tasks  # noqa: F401
from . import calendar_views, timer, horizons, review, autosave, reminders, chat  # noqa: F401
from .core import app  # noqa: F401
