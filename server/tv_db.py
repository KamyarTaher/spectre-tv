"""Household state. A short transaction and a fresh connection per operation."""

from contextlib import closing, contextmanager
import json
import sqlite3
import time


class Database:
    def __init__(self, state):
        state.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = state / "library.sqlite3"
        with self.connect() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS watchlist(
                    id TEXT PRIMARY KEY, updated REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS progress(
                    id TEXT PRIMARY KEY, position REAL NOT NULL, duration REAL NOT NULL,
                    ended INTEGER NOT NULL, updated REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS metadata(
                    id TEXT PRIMARY KEY, value TEXT NOT NULL, expires REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS settings(
                    key TEXT PRIMARY KEY, value TEXT NOT NULL);
            """)

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.row_factory = sqlite3.Row
            yield db

    def state(self):
        with self.connect() as db:
            saved = dict(db.execute("SELECT id, updated FROM watchlist"))
            progress = {row["id"]: dict(row, ended=bool(row["ended"])) for row in db.execute("SELECT * FROM progress")}
        return saved, progress

    def watch(self, key, enabled):
        with self.connect() as db:
            if enabled:
                db.execute("INSERT OR REPLACE INTO watchlist VALUES (?, ?)", (key, time.time()))
            else:
                db.execute("DELETE FROM watchlist WHERE id=?", (key,))

    def save(self, key, position, duration, ended):
        with self.connect() as db:
            if position == 0 and not ended:
                db.execute("DELETE FROM progress WHERE id=?", (key,))
            else:
                db.execute("INSERT OR REPLACE INTO progress VALUES (?, ?, ?, ?, ?)",
                           (key, position, duration, ended, time.time()))

    def prefs(self, changes=None):
        with self.connect() as db:
            if changes:
                db.executemany("INSERT OR REPLACE INTO settings VALUES (?, ?)",
                               [(key, json.dumps(value)) for key, value in changes.items()])
            return {"spotlight_sound": False, **{
                key: json.loads(value) for key, value in db.execute("SELECT key, value FROM settings")}}

    def metadata(self):
        with self.connect() as db:
            return {key: (json.loads(value), expires)
                    for key, value, expires in db.execute("SELECT id, value, expires FROM metadata")}

    def cache(self, key, data, ttl):
        with self.connect() as db:
            db.execute("INSERT OR REPLACE INTO metadata VALUES (?, ?, ?)",
                       (key, json.dumps(data), time.time() + ttl))
