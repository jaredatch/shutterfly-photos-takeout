"""Ask Shutterfly to prepare originals. This is the only module that queues work there.

Each batch is written to the database before it is sent. If a run is cut off, the next one can see what
may already have been asked for, and does not ask twice.
"""
import time

from .api import ApiError, Refused, describe, redact
from .auth import LoginExpired

# Failures that mean the request never reached Shutterfly's queue.
NOT_SENT = (Refused, LoginExpired, ConnectionError)

PHOTOS_PER_JOB = 500  # the web app's limit
VIDEOS_PER_CALL = 25

UNREQUESTED = """SELECT uid FROM moments m WHERE type = ?
    AND NOT EXISTS (SELECT 1 FROM files f WHERE f.uid = m.uid AND f.kind = 'original')
    AND NOT EXISTS (SELECT 1 FROM job_items i JOIN jobs j ON j.id = i.job_id
                    WHERE i.uid = m.uid AND j.finished_at IS NULL)"""
HALF_DONE = "SELECT id FROM jobs WHERE id LIKE 'export-%' AND finished_at IS NULL ORDER BY requested_at"


class Gone(Refused):
    """A download job that will never finish. Its reservation has been dropped."""


def fill_details(client, db, limit=None):
    """Fetch the name, size and hash of photos whose details failed during `download`."""
    missed = 0
    for row in db.read("SELECT uid FROM moments WHERE type='image' AND (details_at IS NULL OR filename IS NULL) "
                       "ORDER BY taken_at DESC, uid")[:limit]:
        try:
            details = client.call("moment.downloadDetails", row["uid"])
            if not isinstance(details, dict) or not details.get("fileName"):
                raise ApiError("moment.downloadDetails: the reply had no file name")
            db.save_details(row["uid"], details)
        except ApiError as error:
            missed += 1
            db.save_failure(row["uid"], "details", describe(error))
    return missed


def finish(client, db, held, pause, patience):
    """Take a batch from its download job to an originals job, and record Shutterfly's ID for it."""
    export = int(held.split("-", 1)[1])
    deadline = time.time() + patience
    while True:
        try:
            status = str((client.call("moment.getDownloadMultipleJobInfo", export) or {}).get("status") or "")
        except Refused as error:
            status = f"unknown to Shutterfly ({error})"
        if status == "COMPLETED":
            break
        if any(word in status.upper() for word in ("FAIL", "ERROR", "CANCEL", "UNKNOWN TO")):
            db.drop_job(held)  # nothing will come of it; free its photos to be asked for again
            raise Gone(f"job {export} is {redact(status)}")
        if time.time() > deadline:
            raise ApiError(f"job {export} did not finish in {patience // 60} minutes; run this again later")
        time.sleep(pause)
    # From here until Shutterfly's answer is saved, a crash leaves "asked-": sent or not, we cannot tell,
    # so it is never sent again. `check` releases it after a day.
    held = db.rename_job(held, f"asked-{export}")
    try:
        job = client.call("moment.downloadOriginals", export)["jobId"]
    except NOT_SENT:
        db.rename_job(held, f"export-{export}", restart=False)
        raise
    return db.rename_job(held, job)


def photos(client, db, limit=None, pause=5, patience=600):
    """Request photo originals in batches. Emails the account owner about twice per batch.

    `client` must not retry: a repeated request would queue the same work twice.
    """
    for row in db.read(HALF_DONE):  # batches a previous run started and did not finish
        try:
            print(f"Finished an earlier batch (job {finish(client, db, row['id'], pause, patience)})", flush=True)
        except Gone as error:
            print(f"An earlier batch came to nothing ({error}); its photos will be asked for again.")
    missed = fill_details(client, db, limit)
    if missed:
        print(f"{missed:,} photos are left out because Shutterfly would not give their details. "
              "Run this again later to include them.")
    without_copy = db.value("""SELECT count(*) FROM moments m WHERE type='image' AND NOT EXISTS
                               (SELECT 1 FROM files f WHERE f.uid = m.uid AND f.kind = 'compressed')""")
    if without_copy:
        print(f"Note: {without_copy:,} photos have no compressed copy yet. Finish `download` first if you can: "
              "the copy is what confirms many originals.")
    uids = [r["uid"] for r in db.read(UNREQUESTED + " AND filename IS NOT NULL ORDER BY taken_at DESC, uid",
                                      "image")][:limit]
    if not uids:
        print("No photos left to ask for.")
    for start in range(0, len(uids), PHOTOS_PER_JOB):
        batch = uids[start:start + PHOTOS_PER_JOB]
        held = f"pending-{time.time_ns()}"
        db.save_job(held, "photos", batch)
        try:
            export = client.call("moment.downloadMultiple", batch, None)["jobId"]
        except NOT_SENT:
            db.drop_job(held)
            raise
        held = db.rename_job(held, f"export-{export}")
        job = finish(client, db, held, pause, patience)
        print(f"Requested {start + len(batch):,} of {len(uids):,} photos (job {job})", flush=True)
        time.sleep(pause)
    return True


def videos(client, db, limit=None, pause=5):
    """Restore video originals. They stay available for only about a day, so hourly checks must be on."""
    uids = [r["uid"] for r in db.read(UNREQUESTED + " ORDER BY taken_at DESC, uid", "video")][:limit]
    if not uids:
        print("No videos left to ask for.")
    for start in range(0, len(uids), VIDEOS_PER_CALL):
        batch = uids[start:start + VIDEOS_PER_CALL]
        held = f"videos-{time.time_ns()}"
        db.save_job(held, "videos", batch)
        try:
            client.call("moment.unfreezeMoments", batch)
        except NOT_SENT:
            db.drop_job(held)
            raise
        print(f"Requested {start + len(batch):,} of {len(uids):,} videos", flush=True)
        time.sleep(pause)
    return True
