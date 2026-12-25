import hashlib
import hmac
import json
import os
import secrets
import sqlite3
from contextlib import contextmanager
from pathlib import Path


class Store:
    def __init__(self, root: Path):
        self.root = root
        self.path = root / "progress.sqlite"
        if self.path.is_symlink():
            raise RuntimeError("The progress file cannot be a link.")
        with self.connect() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS metadata(version INTEGER NOT NULL);
            INSERT INTO metadata SELECT 1 WHERE NOT EXISTS(SELECT 1 FROM metadata);
            CREATE TABLE IF NOT EXISTS learners(id TEXT PRIMARY KEY,name TEXT NOT NULL,role TEXT NOT NULL,pin TEXT NOT NULL,current_attempt TEXT,created_at TEXT DEFAULT CURRENT_TIMESTAMP);
            CREATE UNIQUE INDEX IF NOT EXISTS learner_name ON learners(lower(name));
            CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY,learner_id TEXT NOT NULL,created_at TEXT DEFAULT CURRENT_TIMESTAMP);
            CREATE TABLE IF NOT EXISTS attempts(id TEXT PRIMARY KEY,learner_id TEXT NOT NULL,lesson TEXT NOT NULL,mode TEXT NOT NULL,version TEXT NOT NULL,status TEXT NOT NULL DEFAULT 'active',hints INTEGER NOT NULL DEFAULT 0,step INTEGER NOT NULL DEFAULT 0,fixture TEXT NOT NULL,answer TEXT NOT NULL DEFAULT '',note TEXT NOT NULL DEFAULT '',checks INTEGER NOT NULL DEFAULT 0,result TEXT NOT NULL DEFAULT '{}',started_at TEXT DEFAULT CURRENT_TIMESTAMP,finished_at TEXT);
            CREATE TABLE IF NOT EXISTS free_practice(learner_id TEXT PRIMARY KEY REFERENCES learners(id),id TEXT NOT NULL UNIQUE,version TEXT NOT NULL,fixture TEXT NOT NULL,workspace TEXT NOT NULL DEFAULT '{}');
            CREATE TABLE IF NOT EXISTS prelessons(learner_id TEXT NOT NULL REFERENCES learners(id),lesson TEXT NOT NULL,version TEXT NOT NULL,revision TEXT NOT NULL,acknowledged INTEGER NOT NULL DEFAULT 0,passed INTEGER NOT NULL DEFAULT 0,PRIMARY KEY(learner_id,lesson,version,revision));
            CREATE TABLE IF NOT EXISTS breakfast_preview_unlocks(learner_id TEXT NOT NULL REFERENCES learners(id),lesson TEXT NOT NULL,version TEXT NOT NULL,created_at TEXT DEFAULT CURRENT_TIMESTAMP,PRIMARY KEY(learner_id,lesson,version));
            CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY,attempt TEXT NOT NULL,path TEXT NOT NULL,method TEXT NOT NULL,status INTEGER NOT NULL,created_at TEXT DEFAULT CURRENT_TIMESTAMP);
            CREATE TABLE IF NOT EXISTS reviews(id INTEGER PRIMARY KEY,learner_id TEXT NOT NULL,decision TEXT NOT NULL,note TEXT NOT NULL,reviewer TEXT NOT NULL,version TEXT NOT NULL,created_at TEXT DEFAULT CURRENT_TIMESTAMP);
            """)
            if "workspace" not in {row[1] for row in db.execute("PRAGMA table_info(attempts)")}:
                db.execute("ALTER TABLE attempts ADD COLUMN workspace TEXT NOT NULL DEFAULT '{}'")
            if "prelesson_revision" not in {row[1] for row in db.execute("PRAGMA table_info(attempts)")}:
                db.execute("ALTER TABLE attempts ADD COLUMN prelesson_revision TEXT")
            # Old version-only unlocks remain recorded, but NULL grants no
            # current media authority. No scored attempt/history is changed.
            if "media_revision" not in {row[1] for row in db.execute("PRAGMA table_info(breakfast_preview_unlocks)")}:
                db.execute("ALTER TABLE breakfast_preview_unlocks ADD COLUMN media_revision TEXT")
            if [r[0] for r in db.execute("SELECT version FROM metadata")] != [1]:
                raise RuntimeError("This progress file needs a newer training application.")
        if os.name == "posix":
            self.path.chmod(0o600)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    def one(self, sql, args=()):
        with self.connect() as db:
            row = db.execute(sql, args).fetchone()
            return dict(row) if row else None

    def all(self, sql, args=()):
        with self.connect() as db:
            return [dict(r) for r in db.execute(sql, args)]

    def execute(self, sql, args=()):
        with self.connect() as db:
            db.execute(sql, args)

    def learner(self, id):
        row = self.one("SELECT id,name,role,current_attempt,created_at FROM learners WHERE id=?", (id,))
        return row

    def attempt(self, learner):
        row = self.one("SELECT * FROM attempts WHERE id=? AND learner_id=?", (learner["current_attempt"], learner["id"]))
        if row:
            row["fixture"] = json.loads(row["fixture"])
            row["result"] = json.loads(row["result"])
        return row

    def free(self, learner_id):
        row = self.one("SELECT * FROM free_practice WHERE learner_id=?", (learner_id,))
        if row:
            row.update(mode="free", status="active", fixture=json.loads(row["fixture"]))
        return row

    def token(self, learner_id):
        raw = secrets.token_urlsafe(40)
        self.execute("INSERT INTO sessions(token,learner_id) VALUES (?,?)", (hashlib.sha256(raw.encode()).hexdigest(), learner_id))
        return raw

    def identify(self, raw):
        row = self.one("SELECT learner_id FROM sessions WHERE token=?", (hashlib.sha256(raw.encode()).hexdigest(),))
        return self.learner(row["learner_id"]) if row else None

    def history(self, learner_id):
        return self.all(
            "SELECT id,lesson,mode,version,status,hints,checks,step,note,result,started_at,finished_at FROM attempts WHERE learner_id=? ORDER BY started_at DESC,rowid DESC",
            (learner_id,),
        )


def hash_pin(pin, salt=None):
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", pin.encode(), bytes.fromhex(salt), 200_000).hex()
    return salt + ":" + digest


def valid_pin(pin, encoded):
    return hmac.compare_digest(hash_pin(pin, encoded.split(":")[0]), encoded)
