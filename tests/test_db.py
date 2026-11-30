import os
import sqlite3
import subprocess
import sys

import pytest

import db
from app import app
from gtd.review import REVIEW_STEPS
from conftest import TODAY


def test_db_rejects_unknown_fields(conn):
    tid = db.add_task(conn, "x")
    with pytest.raises(ValueError):
        db.update_task(conn, tid, colour="red")
    assert db.search(conn, "   ") == {"tasks": [], "done": [], "projects": [], "horizons": [], "references": []}
    with pytest.raises(ValueError):
        db.update_reference(conn, 1, colour="red")
    with pytest.raises(ValueError):
        db.add_project(conn, "x", colour="red")


def test_a_transaction_takes_the_write_lock_before_reading(client, conn):
    """What a transaction reads before its first write can't change under it; and it all rolls back together."""
    other = db.connect(app.config["DB_PATH"])
    other.execute("PRAGMA busy_timeout = 0")
    with db.transaction(conn):
        conn.execute("SELECT count(*) FROM tasks").fetchone()
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            other.execute("INSERT INTO tasks (title) VALUES ('sneaked in')")
    other.rollback()
    with pytest.raises(ZeroDivisionError):
        with db.transaction(conn):
            db.add_task(conn, "outer")
            with db.transaction(conn):
                db.add_task(conn, "inner")
                1 / 0
    assert db.open_tasks(conn) == []
    other.close()


def test_an_old_database_missing_a_column_fails_at_connect(tmp_path):
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE tasks (id INTEGER PRIMARY KEY, title TEXT NOT NULL)")
    old.close()
    with pytest.raises(RuntimeError, match=r"tasks\.notes.*tasks\.state"):
        db.connect(str(path))


def test_default_db_path_sits_next_to_the_code(tmp_path):
    """Read at import, so in a fresh interpreter, run from elsewhere: next to app.py, not in db/ or the cwd."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = {k: v for k, v in os.environ.items() if k != "GTD_DB"} | {"PYTHONPATH": root}
    path = lambda env: subprocess.run([sys.executable, "-c", "import db; print(db.DB_PATH)"], cwd=tmp_path, env=env,
                                      capture_output=True, text=True, check=True).stdout.strip()
    assert path(env) == os.path.join(root, "gtd.db")
    assert path(env | {"GTD_DB": "/var/lib/apps/gtd/gtd.db"}) == "/var/lib/apps/gtd/gtd.db"


def test_connect_uses_wal_and_waits_for_locks(tmp_path):
    c = db.connect(str(tmp_path / "w.db"))
    assert c.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert c.execute("PRAGMA busy_timeout").fetchone()[0] == 5000


def test_a_routes_writes_commit_together(client, conn, monkeypatch):
    def fail(*a, **k):
        raise RuntimeError
    monkeypatch.setattr(db, "timer_start", fail)
    with pytest.raises(RuntimeError):
        client.post("/timer/start", data={"title": "brand new"})
    assert not conn.execute("SELECT 1 FROM tasks WHERE title = 'brand new'").fetchone()
    *first, last = REVIEW_STEPS
    for step in first:
        client.post(f"/review/{step}")
    monkeypatch.setattr(db, "complete_review", fail)
    with pytest.raises(RuntimeError):
        client.post(f"/review/{last}")
    assert last not in db.review_checked(conn)


def test_a_failed_complete_changes_nothing(client, conn, monkeypatch):
    tid = db.add_task(conn, "water", ground=1, recur="weekly", due_date="2026-10-01")

    def boom(*a, **k):
        raise RuntimeError("disk full")
    monkeypatch.setattr(db.tasks, "add_task", boom)
    with pytest.raises(RuntimeError):
        db.complete_task(conn, tid, TODAY)
    monkeypatch.undo()
    other = db.connect(app.config["DB_PATH"])
    assert db.get_task(other, tid)["state"] == "open"


def test_connect_creates_the_schema_once_per_file(tmp_path):
    path = str(tmp_path / "x.db")
    db.connect(path).close()
    c = db.connect(path)
    assert c.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
    c.close()
    os.remove(path)  # a file replaced (a restore, a fresh test DB) gets its schema again
    assert db.horizons(db.connect(path))["purpose"]


def test_save_text_conflict_keeps_an_outer_transactions_writes(conn):
    tid = db.add_task(conn, "a", ground=1)
    other = db.add_task(conn, "b", ground=1)
    with db.transaction(conn):
        db.update_task(conn, other, title="b2")
        assert db.save_text(conn, "tasks", tid, {"title": "mine"}, {"title": "stale"}) is not None
    assert db.get_task(conn, other)["title"] == "b2" and db.get_task(conn, tid)["title"] == "a"
