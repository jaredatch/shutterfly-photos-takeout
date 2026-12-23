"""Collect originals that Shutterfly has finished preparing.

Every file saved here records how we know what it is:

  hash        its hash equals the one Shutterfly lists for the item
  size        its size in bytes and name equal the listed ones, it has full dimensions, and it shows the
              same picture as our ordinary copy. Some photos, such as those from the iPhone app, list a
              hash that does not match even Shutterfly's own original.
  picture     as for size, except that its size in bytes differs from the listed one. About 1% of photos,
              nearly all uploaded in 2015, come back at full dimensions but roughly half the listed size.
  direct      it is identical to our own download of the item, which is fetched by the item's ID, and has
              the listed size. Once originals have been prepared, the ordinary download returns them.
  conversion  it is identical to the ordinary download. Shutterfly only hands out HEIC photos as
              full-size JPEGs, so nothing better is available.
  repeat      a video that differs from its listed hash, but arrived byte for byte the same on two
              separate downloads. The listing is wrong, not the transfer.

Anything else is kept in `unmatched/` and reported, never discarded.
"""
import hashlib
import os
import re
import shutil
import time
import zipfile
import zlib
from urllib.parse import urlsplit

import requests

from . import files
from .api import ApiError, Refused, describe
from .auth import LoginExpired

WAITING = """SELECT m.*, (SELECT sha1 FROM files c WHERE c.uid = m.uid AND c.kind = 'compressed') AS ordinary_sha1,
             (SELECT path FROM files c WHERE c.uid = m.uid AND c.kind = 'compressed') AS ordinary_path
             FROM job_items j JOIN moments m USING (uid) WHERE j.job_id = ?
             AND NOT EXISTS (SELECT 1 FROM files f WHERE f.uid = m.uid AND f.kind = 'original')
             ORDER BY m.uid"""

HOLDERS = """SELECT (SELECT sha1 FROM files c WHERE c.uid = m.uid AND c.kind = 'compressed'), m.original_sha1,
             m.original_size FROM files f JOIN moments m USING (uid) WHERE f.kind = 'original' AND f.sha1 = ?"""

# Nothing more arrives for a request this old. Restored videos last about a day; the longest wait
# Shutterfly quotes for photos is 14 days. Closing the job lets its items be requested again.
GIVE_UP_AFTER = {"videos": 3 * 86400, "photos": 30 * 86400}
UNSURE_FOR = 86400  # how long to hold a request that was cut off before Shutterfly answered
VIDEO_FORMATS = ("mov", "mp4", "avi")


def keep(db, part, row, filename, size, sha1, format, proof):
    target = (db.root / "originals" / files.folder_for(row["taken_at"])
              / files.safe_name(filename, format, row["uid"]))
    problem = files.problem_with(part, format)
    files.publish(part, target)
    files.set_date(target, row["taken_at"])
    db.save_file(target, row["uid"], "original", size, sha1, format, problem, proof)


def part_for(db, name):
    folder = db.root / "incomplete"
    folder.mkdir(exist_ok=True)
    return folder / f"{name}.part"


def check_video(client, db, row):
    """Download one video if it has been restored. Returns True when saved."""
    uid = row["uid"]
    details = client.call("moment.downloadDetails", uid, None, None, None, None, None, True)
    db.save_details(uid, details)
    try:
        stream = client.open_signed(details["url"])
    except ApiError as error:
        if "HTTP 403" in str(error):  # still in cold storage
            return False
        raise
    part = part_for(db, f"{uid}-original")
    with stream as response:
        size, sha1, format = files.receive(response, part)
    proof = "hash"
    if not files.matches(part, details.get("sha1")):
        odd = db.root / "unmatched" / f"{uid}_{sha1}"
        seen = len(list((db.root / "unmatched").glob(f"{uid}_*")))
        if not odd.exists() and seen >= 3:
            files.clear(part)
            raise files.BadDownload(f"video {uid} arrived differently {seen + 1} times. Copies are in unmatched/.")
        if not odd.exists():
            files.publish(part, odd)
            raise files.BadDownload(f"video {uid} does not match its listed hash. Kept in unmatched/; "
                                    "the next check downloads it again to compare.")
        ordinary = db.read("SELECT size, sha1 FROM files WHERE uid=? AND kind='compressed'", uid)
        if (files.sha1_of(odd) != sha1 or format not in VIDEO_FORMATS or not ordinary
                or any(size <= copy["size"] or sha1 == copy["sha1"] for copy in ordinary)):
            files.clear(part)  # an original is a video, and bigger than its compressed copy
            raise files.BadDownload(f"video {uid}: what arrived twice is not a full video. A copy is in unmatched/.")
        proof = "repeat"
    keep(db, part, row, details.get("fileName"), size, sha1, format, proof)
    return True


def zip_name(job_id, number, url):
    """A name for a job's zip that stays the same if Shutterfly lists the zips in another order."""
    path = urlsplit(url).path
    name = re.sub(r"[^\w.-]", "_", os.path.basename(path))
    if name.lower().endswith(".zip"):
        return f"{job_id}-{name[:-4]}.zip"
    if path.strip("/"):  # no usable name: use a short code made from the address
        return f"{job_id}-{hashlib.sha1(path.encode()).hexdigest()[:8]}.zip"
    return f"{job_id}-{number}.zip"


def zip_paths(db, job_id, archives):
    """Where each of a job's zips is kept. Two zips that Shutterfly names alike still get their own file."""
    names = [zip_name(job_id, number, archive["url"]) for number, archive in enumerate(archives, 1)]
    paths = []
    for name, archive in zip(names, archives):
        if names.count(name) > 1:  # tell them apart by their full address, which does not depend on the order
            where = hashlib.sha1(urlsplit(archive["url"]).path.encode()).hexdigest()[:8]
            name = f"{job_id}-{where}-{name.split('-', 1)[1]}"
        paths.append(db.root / "zips" / name)
    if len(set(paths)) != len(paths):
        raise files.BadDownload("Shutterfly listed the same zip twice; not guessing which is which")
    return paths


def check_photos(client, db, job_id):
    """Download a finished photo job's zips and match their contents.

    Returns (number saved, job is over, something obtainable could not be saved or read this time).
    """
    info = client.call("moment.getDownloadMultipleJobInfo", int(job_id))
    archives = info.get("archives") or []
    if info.get("status") != "COMPLETED" or not info.get("originals") or not archives:
        return 0, False, False
    zips = []
    for archive, zip_path in zip(archives, zip_paths(db, job_id, archives)):
        if not zip_path.exists():
            part = part_for(db, zip_path.name)
            with client.open_signed(archive["url"]) as response:
                files.receive(response, part)
            files.publish(part, zip_path)
        zips.append(zip_path)
    db.write("UPDATE jobs SET zips=? WHERE id=?", [(len(zips), str(job_id))])
    return unpack_all(db, job_id, zips, complete=True)


def unpack_all(db, job_id, zips, complete):
    """Go through a job's zips twice: first files proven by hash, across every zip, then the rest.

    That way a file is never given to an item on weaker evidence while its proven owner sits in a later zip.
    The second pass waits until every one of the job's zips is here and has been read cleanly.
    """
    saved, over, blocked = 0, True, False
    for exact_only in (True, False):
        if not exact_only and not (complete and over):
            return saved, False, blocked
        for zip_path in list(zips):
            count, clean, stuck = unpack(db, job_id, zip_path, exact_only)
            saved += count
            blocked = blocked or stuck or not clean
            over = over and clean and not stuck
            if not clean:  # set it aside, so the next check downloads a fresh one
                files.publish(zip_path, zip_path.with_name(f"{zip_path.name}.damaged-{int(time.time())}"))
                zips.remove(zip_path)
    return saved, over, blocked


def unpack_again(db):
    """Match the zips already on disk once more, without contacting Shutterfly. Returns the number saved."""
    saved = 0
    for job in db.read("SELECT * FROM jobs WHERE kind='photos' ORDER BY requested_at"):
        zips = sorted((db.root / "zips").glob(f"{job['id']}-*.zip"))
        if zips and db.read(WAITING, job["id"]):
            saved += unpack_all(db, job["id"], zips, complete=len(zips) == job["zips"])[0]
    return saved


def stem(filename):
    return os.path.splitext(filename or "")[0].lower()


def same_name(listed, in_zip):
    """Extensions can differ, and Shutterfly numbers repeated names inside a zip: "IMG_1 (2).jpg"."""
    return stem(listed) in (stem(in_zip), re.sub(r" \(\d+\)$", "", stem(in_zip)))


# See files.likeness. In a real library, 4,747 of 4,748 originals with a proven hash scored 0.993 or more
# against their ordinary copy. Two frames taken moments apart scored 0.971.
SAME_PICTURE = 0.99


def trusted_copy(db, row):
    """Whether an item's ordinary copy is on disk and still the file we downloaded. It is our evidence."""
    try:
        return bool(row["ordinary_path"]) and files.sha1_of(db.root / row["ordinary_path"]) == row["ordinary_sha1"]
    except OSError:
        return False


def same_picture(db, part, row):
    """Whether a file is a full-size version of an item's ordinary copy.

    The listed dimensions are only a minimum: for a few items they are wrong, so the shape comes from the copy.
    """
    if not trusted_copy(db, row):
        return False
    copy = db.root / row["ordinary_path"]
    ours, theirs = files.dimensions(part), files.dimensions(copy)
    listed = (row["width"] or 0) * (row["height"] or 0)
    if not ours or not theirs or ours[0] * ours[1] < max(listed, theirs[0] * theirs[1]):
        return False
    return abs(ours[1] / ours[0] - theirs[1] / theirs[0]) < 0.01 and files.likeness(part, copy) >= SAME_PICTURE


def identify(db, rows, part, filename, size, sha1, exact_only=False):
    """Return (items this file belongs to, proof). Items is empty when it cannot be placed."""
    # The same photo uploaded twice has one hash and several items; each gets its own copy.
    found = [r for r in rows if r["original_sha1"] == sha1]
    if found:
        return found, "hash"
    named = [r for r in rows if same_name(r["filename"], filename)]
    # Our own download of an item is fetched by its ID, so a file identical to it is that item's for certain.
    # Once originals have been prepared, that download is the original itself: the size shows which it is.
    own = [r for r in named if r["ordinary_sha1"] == sha1]
    if own and all(r["original_size"] == size for r in own):
        return own, "direct"
    if exact_only:
        return [], None
    if own and all((r["filename"] or "").lower().endswith((".heic", ".heif")) for r in own):
        return own, "conversion"
    if own:
        return [], None  # it is that item's ordinary copy and no better, so it is nobody else's original either
    # The rest is weaker evidence, and only as good as the copies we compare with. If any waiting photo of
    # this name has no trustworthy copy, it cannot be ruled out as the owner.
    if not named or not all(trusted_copy(db, r) for r in named):
        return [], None
    # A file already saved for one item is offered only to its exact twins: items that Shutterfly lists
    # identically. Without this, a second pass over a zip could give it to a look-alike that is still waiting.
    holders = {tuple(h) for h in db.read(HOLDERS, sha1)}
    if holders:
        named = [r for r in named if (r["ordinary_sha1"], r["original_sha1"], r["original_size"]) in holders]
    found = [r for r in named if same_picture(db, part, r)]
    if len({r["ordinary_sha1"] for r in found}) > 1:
        return [], None  # it looks like more than one of the waiting photos; a matching size is not enough
    for proof, fits in (("size", [r for r in found if r["original_size"] == size]), ("picture", found)):
        # Several items may share a file only when Shutterfly lists them as the same upload twice: the same
        # picture with the same listed hash and size. Look-alikes with different listings are left alone.
        if len({(r["ordinary_sha1"], r["original_sha1"], r["original_size"]) for r in fits}) == 1:
            return fits, proof
    return [], None


def unpack(db, job_id, zip_path, exact_only=False):
    """Match a zip's contents to the job's items.

    Returns (number saved, whether the zip read cleanly, whether saving was blocked on this computer).
    """
    saved, unmatched, clean, blocked = 0, [], True, False
    try:
        archive = zipfile.ZipFile(zip_path)
    except (zipfile.BadZipFile, OSError) as error:
        print(f"  {zip_path.name}: {type(error).__name__}")
        return 0, False, False
    with archive:
        for entry in archive.infolist():
            if entry.is_dir():
                continue
            name = os.path.basename(entry.filename.replace("\\", "/"))
            try:
                kept, placed, stuck = unpack_entry(db, job_id, archive, entry, name, exact_only)
            except (LoginExpired, KeyboardInterrupt):
                raise
            except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError, RuntimeError) as error:
                clean = False  # the zip itself is bad
                db.save_failure(str(job_id), "zip entry", f"{name}: {describe(error)}")
                print(f"  {zip_path.name}: could not read {name} ({type(error).__name__})")
                continue
            except Exception as error:  # a full disk, for one: the zip is fine, so keep the job open
                blocked = True
                db.save_failure(str(job_id), "zip entry", f"{name}: {describe(error)}")
                print(f"  {zip_path.name}: could not save {name} ({describe(error)})")
                continue
            saved += kept
            blocked = blocked or stuck
            if not placed and not exact_only:
                unmatched.append(name)
    if unmatched:
        print(f"  {zip_path.name}: could not place {len(unmatched)} files, now in unmatched/{job_id}: "
              f"{', '.join(unmatched[:5])}")
    return saved, clean, blocked


def unpack_entry(db, job_id, archive, entry, name, exact_only):
    """Returns (number of items given this file, whether it is accounted for, whether saving was blocked)."""
    part = part_for(db, f"{job_id}-entry")
    files.clear(part)
    with archive.open(entry) as source, open(part, "wb") as out:
        shutil.copyfileobj(source, out, 1 << 20)
        out.flush()
        os.fsync(out.fileno())
    sha1, size = files.sha1_of(part), part.stat().st_size
    with open(part, "rb") as f:
        format = files.sniff(f.read(32))
    rows, proof = identify(db, db.read(WAITING, job_id), part, name, size, sha1, exact_only)
    kept, stuck = 0, False
    for row in rows:
        copy = part_for(db, f"{job_id}-copy")
        files.clear(copy)
        shutil.copyfile(part, copy)
        try:
            keep(db, copy, row, name, size, sha1, format, proof)
            kept += 1
        except (files.BadDownload, OSError) as error:
            stuck = True
            db.save_failure(row["uid"], "original", describe(error))
            print(f"  {name}: {describe(error)}")
    if exact_only or rows or db.value("SELECT count(*) FROM files WHERE kind='original' AND sha1=?", sha1):
        files.clear(part)  # still inside the zip, which we keep
        return kept, True, stuck
    try:
        files.publish(part, db.root / "unmatched" / str(job_id) / files.safe_name(name, format, sha1[:8]))
    except files.BadDownload:
        files.clear(part)
    return kept, False, stuck


def out_of_reach(error):
    """Whether an error means Shutterfly could not be asked, as opposed to it answering with a no.

    A refused link (HTTP 403, 404, 410) is an answer: the file is gone, and waiting will not bring it back.
    """
    if isinstance(error, (files.BadDownload, KeyError, TypeError)):
        return False
    if isinstance(error, ApiError):
        return not isinstance(error, Refused) and not re.search(r"HTTP 4(0[34]|10)\b", str(error))
    return True


def check(client, db):
    """Look at every open job once. Returns True when none are left waiting."""
    for job in db.read("SELECT * FROM jobs WHERE finished_at IS NULL ORDER BY requested_at"):
        rows, saved, over, reached, blocked = db.read(WAITING, job["id"]), 0, False, True, False
        age = time.time() - job["requested_at"]
        unsure, half_done = job["id"].startswith(("pending-", "asked-")), job["id"].startswith("export-")
        try:
            if unsure or half_done:
                pass  # Shutterfly has given no job to look at yet; see request.py
            elif job["kind"] == "photos":
                saved, over, blocked = check_photos(client, db, job["id"])
            else:
                for row in rows:
                    try:
                        saved += check_video(client, db, row)
                    except (LoginExpired, ConnectionError):
                        raise
                    except (ApiError, files.BadDownload, OSError, KeyError, TypeError) as error:
                        reached = reached and not out_of_reach(error)
                        blocked = blocked or isinstance(error, files.BadDownload)
                        db.save_failure(row["uid"], "original", describe(error))
                        print(f"  video {row['uid']}: {describe(error)}")
        except (LoginExpired, ConnectionError):
            raise
        except Exception as error:  # one job's trouble must not stop the jobs after it
            reached = not out_of_reach(error)
            blocked = blocked or isinstance(error, files.BadDownload) or (
                isinstance(error, OSError) and not isinstance(error, requests.RequestException))
            db.save_failure(job["id"], "job", describe(error))
            print(f"  job {job['id']}: {describe(error)}")
        left = len(db.read(WAITING, job["id"]))
        note = f"{left} still waiting, {age / 86400:.1f} days old"
        if half_done:
            note = f"{left} not sent yet. To finish this batch, run: request-photos"
        elif unsure and age > UNSURE_FOR:
            note, over = f"{left} were cut off while being requested. To ask again, run: request-photos", True
        elif unsure:
            note = (f"{left} were cut off while being requested. If Shutterfly got the request, asking again "
                    "now would send it twice, so they are held for a day")
        elif left and blocked:
            note = f"{left} could not be saved on this computer; see above. They will be tried again"
        elif left and over:
            note = f"{left} did not come back or could not be matched"
        elif left and reached and age > GIVE_UP_AFTER[job["kind"]] * (2 if blocked else 1):
            # Never while Shutterfly is out of reach. And twice as long when something did arrive this time
            # but could not be read or saved: a damaged zip, a transfer cut short, a full disk.
            note, over = f"{left} never arrived. To ask again, run: request-{job['kind']}", True
        if not left or over:
            db.write("UPDATE jobs SET finished_at=? WHERE id=?", [(int(time.time()), job["id"])])
            note = note if left else "complete"
        print(f"{job['kind']} job {job['id']}: saved {saved} now, {note}", flush=True)
    return not db.value("SELECT count(*) FROM jobs WHERE finished_at IS NULL")
