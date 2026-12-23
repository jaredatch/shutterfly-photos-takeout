"""Download the compressed copy of every item: the insurance copy."""
import threading
from concurrent.futures import ThreadPoolExecutor

from . import files
from .api import ApiError, describe
from .auth import LoginExpired

TODO = """SELECT uid, encrypted_id, type, taken_at FROM moments m
          WHERE NOT EXISTS (SELECT 1 FROM files f WHERE f.uid = m.uid AND f.kind = 'compressed')
          ORDER BY taken_at DESC"""


def save_one(client, db, row):
    uid, details = row["uid"], {}
    try:
        details = client.call("moment.downloadDetails", uid)
        if not isinstance(details, dict):
            details = {}
        if row["type"] == "image" and details.get("fileName"):  # for a video, these describe the compressed copy
            db.save_details(uid, details)
    except ApiError as error:
        if row["type"] != "image":
            raise
        db.save_failure(uid, "details", describe(error))  # the photo matters more than its details

    parts = db.root / "incomplete"
    parts.mkdir(exist_ok=True)
    part = parts / f"{uid}.part"
    if row["type"] == "image":
        stream = client.open_photo(row["encrypted_id"])
    else:
        stream = client.open_signed(details["url"])
    with stream as response:
        size, sha1, format = files.receive(response, part)
    if format is None and files.looks_like_text(part):
        files.clear(part)
        raise files.BadDownload("got a message instead of a file")
    problem = files.problem_with(part, format)
    target = (db.root / "compressed" / files.folder_for(row["taken_at"])
              / files.safe_name(details.get("fileName"), format, uid))
    files.publish(part, target)
    files.set_date(target, row["taken_at"])
    db.save_file(target, uid, "compressed", size, sha1, format, problem)
    return size


def run(client, db, workers=2, limit=None):
    """Download everything still missing. Returns True when nothing is left."""
    rows = db.read(TODO)[:limit]
    stop, lock = threading.Event(), threading.Lock()
    tally = {"saved": 0, "failed": 0, "bytes": 0}
    expired = []
    print(f"{len(rows):,} to download", flush=True)

    def work(row):
        if stop.is_set():
            return
        try:
            size = save_one(client, db, row)
        except LoginExpired as error:
            stop.set()
            expired.append(error)
            return
        except Exception as error:
            size = None
            db.save_failure(row["uid"], "compressed", describe(error)
                            if isinstance(error, (ApiError, files.BadDownload, OSError)) else type(error).__name__)
        with lock:
            tally["saved" if size is not None else "failed"] += 1
            tally["bytes"] += size or 0
            done = tally["saved"] + tally["failed"]
            if done % 100 == 0 or done == len(rows):
                print(f"  {done:,}/{len(rows):,}  {tally['bytes'] / 1e9:.2f} GB  failed {tally['failed']}", flush=True)

    with ThreadPoolExecutor(workers) as pool:
        list(pool.map(work, rows))
    if expired:
        raise expired[0]
    left = len(db.read(TODO))
    print(f"Saved {tally['saved']:,}, failed {tally['failed']:,}, still missing {left:,}")
    return not left
