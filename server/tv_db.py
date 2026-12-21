"""Household state. A short transaction and a fresh connection per operation."""

from contextlib import closing, contextmanager, suppress
import json
import sqlite3
import time

PROBE_TTL = 7 * 24 * 60 * 60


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
                CREATE TABLE IF NOT EXISTS probes(
                    identity TEXT PRIMARY KEY, value TEXT NOT NULL, updated REAL NOT NULL, specs TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS probe_summaries ON probes(updated, identity, specs);
                CREATE TABLE IF NOT EXISTS settings(
                    key TEXT PRIMARY KEY, value TEXT NOT NULL);
            """)

    @contextmanager
    def connect(self, timeout=5):
        with closing(sqlite3.connect(self.path, timeout=timeout)) as db, db:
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

    def cached_probe(self, identity):
        now = time.time()
        with self.connect(timeout=.1) as db:
            return db.execute("SELECT value, specs FROM probes WHERE identity=? AND updated>? AND updated<=?",
                              (identity, now - PROBE_TTL, now)).fetchone()

    def cache_probe(self, identity, value, specs):
        now = time.time()
        with self.connect(timeout=.1) as db:
            db.execute("DELETE FROM probes WHERE updated<=?", (now - PROBE_TTL,))
            db.execute("INSERT OR REPLACE INTO probes(identity, value, updated, specs) VALUES (?, ?, ?, ?)",
                       (identity, value, now, json.dumps(specs)))

    def probe_specs(self, identity=None):
        """Read the small covering index instead of loading every title's Matroska Cues."""
        now = time.time()
        query = "SELECT identity, specs FROM probes WHERE updated>? AND updated<=?"
        args = (now - PROBE_TTL, now)
        if identity is not None:
            query += " AND identity=?"
            args += (identity,)
        result = {}
        with suppress(sqlite3.Error), self.connect(timeout=.1) as db:
            for key, value in db.execute(query, args):
                with suppress(TypeError, ValueError, RecursionError):
                    specs = json.loads(value)
                    if (isinstance(specs, dict) and set(specs) == {"resolution", "video", "audio", "duration"}
                            and type(specs["duration"]) is int and 0 <= specs["duration"] <= 86400
                            and all(isinstance(specs[k], str) for k in ("resolution", "video", "audio"))):
                        result[key] = specs
        return result
