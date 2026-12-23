"""The SQLite record of what is in the library and what we have on disk."""
import json
import sqlite3
import threading
import time
from pathlib import Path

from .api import without_links

SCHEMA = """
CREATE TABLE IF NOT EXISTS moments (
    uid TEXT PRIMARY KEY, encrypted_id TEXT, type TEXT, taken_at INTEGER, uploaded_at INTEGER,
    width INTEGER, height INTEGER, listing TEXT NOT NULL, first_seen INTEGER NOT NULL,
    filename TEXT, content_type TEXT, original_size INTEGER, original_sha1 TEXT, details_at INTEGER,
    metadata TEXT);
CREATE TABLE IF NOT EXISTS albums (id TEXT PRIMARY KEY, name TEXT, shown_count INTEGER);
CREATE TABLE IF NOT EXISTS album_items (
    album_id TEXT NOT NULL, uid TEXT NOT NULL, PRIMARY KEY (album_id, uid));
CREATE TABLE IF NOT EXISTS files (
    path TEXT PRIMARY KEY, uid TEXT NOT NULL, kind TEXT NOT NULL CHECK (kind IN ('compressed','original')),
    size INTEGER NOT NULL, sha1 TEXT NOT NULL, format TEXT, problem TEXT, saved_at INTEGER NOT NULL,
    proof TEXT);
CREATE INDEX IF NOT EXISTS files_uid ON files (uid, kind);
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY, kind TEXT NOT NULL CHECK (kind IN ('photos','videos')),
    requested_at INTEGER NOT NULL, finished_at INTEGER, zips INTEGER);
CREATE TABLE IF NOT EXISTS job_items (
    job_id TEXT NOT NULL, uid TEXT NOT NULL, PRIMARY KEY (job_id, uid));
CREATE TABLE IF NOT EXISTS checks (at INTEGER NOT NULL, result TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS names (
    kind TEXT NOT NULL CHECK (kind IN ('person','place')), uid TEXT NOT NULL, name TEXT, details TEXT NOT NULL,
    PRIMARY KEY (kind, uid));
CREATE TABLE IF NOT EXISTS failures (
    uid TEXT NOT NULL, step TEXT NOT NULL, error TEXT NOT NULL, at INTEGER NOT NULL);
"""


class Database:
    """Shared by the worker threads; every write is its own transaction."""

    def __init__(self, root, readonly=False):
        self.root = Path(root)
        self._lock = threading.RLock()
        if readonly:  # for looking at a library, or a backup of one, without changing a byte of it
            self._db = self._open_readonly()
            self._db.row_factory = sqlite3.Row
            return
        self.root.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.root / "library.sqlite", check_same_thread=False, timeout=60)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(SCHEMA)
        for table, column in (("files", "proof"), ("moments", "metadata"), ("jobs", "zips")):  # added later
            if column not in [c["name"] for c in self._db.execute(f"PRAGMA table_info({table})")]:
                self._db.execute(f"ALTER TABLE {table} ADD COLUMN {column}")

    def _open_readonly(self):
        address = (self.root / "library.sqlite").resolve().as_uri()
        for mode in ("mode=ro", "immutable=1"):  # the second works on a disc that cannot be written at all
            wal = self.root / "library.sqlite-wal"
            if mode == "immutable=1" and wal.is_file() and wal.stat().st_size:
                break  # that way of opening would silently leave out the newest records
            db = sqlite3.connect(f"{address}?{mode}", uri=True, check_same_thread=False, timeout=60)
            try:
                db.execute("SELECT count(*) FROM moments").fetchone()
                return db
            except sqlite3.OperationalError:
                db.close()
        raise sqlite3.OperationalError(
            "This library's database cannot be read here. If this is a read-only copy, it was made while the "
            "tool was running: copy the folder again once nothing is running, or make the copy writable.")

    def write(self, sql, rows):
        with self._lock, self._db:
            self._db.executemany(sql, rows)

    def read(self, sql, *params):
        with self._lock:
            return self._db.execute(sql, params).fetchall()

    def value(self, sql, *params):
        return self.read(sql, *params)[0][0]

    def save_moments(self, moments):
        now = int(time.time())

        def number(value):
            return int(value) if value not in (None, "") else None

        self.write(
            """INSERT INTO moments (uid, encrypted_id, type, taken_at, uploaded_at, width, height, listing, first_seen)
               VALUES (?,?,?,?,?,?,?,?,?)
               ON CONFLICT (uid) DO UPDATE SET encrypted_id=excluded.encrypted_id, type=excluded.type,
                 taken_at=excluded.taken_at, uploaded_at=excluded.uploaded_at, width=excluded.width,
                 height=excluded.height, listing=excluded.listing""",
            [(m["uid"], m.get("encrypted_id"), m.get("moment_type"), number(m.get("moment_date")),
              number(m.get("created")), m.get("orig_width"), m.get("orig_height"), json.dumps(without_links(m)), now)
             for m in moments])

    def save_details(self, uid, details):
        size = details.get("fileSize")
        self.write(
            """UPDATE moments SET filename=?, content_type=?, original_size=?, original_sha1=?, details_at=?
               WHERE uid=?""",
            [(details.get("fileName"), details.get("contentType"), int(size) if size else None,
              (details.get("sha1") or "").lower() or None, int(time.time()), uid)])

    def save_file(self, path, uid, kind, size, sha1, format, problem, proof=None):
        self.write("INSERT INTO files VALUES (?,?,?,?,?,?,?,?,?)",
                   [(Path(path).relative_to(self.root).as_posix(), uid, kind, size, sha1, format, problem,
                     int(time.time()), proof)])

    def save_job(self, job_id, kind, uids):
        with self._lock, self._db:
            self._db.execute("INSERT INTO jobs (id, kind, requested_at) VALUES (?,?,?)", (str(job_id), kind, int(time.time())))
            self._db.executemany("INSERT INTO job_items VALUES (?,?)", [(str(job_id), uid) for uid in uids])

    def rename_job(self, old, new, restart=True):
        """Move a job to its next stage or to the ID Shutterfly assigned, keeping its items.

        The clock restarts with each stage, since the waits are counted from when a stage began.
        """
        with self._lock, self._db:
            self._db.execute("UPDATE jobs SET id=? WHERE id=?", (str(new), old))
            if restart:
                self._db.execute("UPDATE jobs SET requested_at=? WHERE id=?", (int(time.time()), str(new)))
            self._db.execute("UPDATE job_items SET job_id=? WHERE job_id=?", (str(new), old))
        return str(new)

    def drop_job(self, job_id):
        """Forget a request that Shutterfly refused, so its items can be asked for again."""
        with self._lock, self._db:
            self._db.execute("DELETE FROM job_items WHERE job_id=?", (job_id,))
            self._db.execute("DELETE FROM jobs WHERE id=?", (job_id,))

    def save_failure(self, uid, step, error):
        self.write("INSERT INTO failures VALUES (?,?,?,?)", [(uid, step, str(error), int(time.time()))])
