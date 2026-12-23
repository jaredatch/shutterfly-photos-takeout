"""List the whole library, then check the list against Shutterfly's own totals and albums."""
import json

PAGE_SIZE = 2000  # what the web app asks for
MAX_PAGE_SIZE = 200_000
EARLIEST, LATEST = -2_208_988_800, 4_102_444_800  # 1900 to 2100; much wider is refused


class IncompleteListing(Exception):
    pass


def list_moments(client, start=EARLIEST, end=LATEST, page_size=PAGE_SIZE):
    """Yield pages of items, newest first.

    Each page starts at the last page's oldest timestamp, so photos sharing that second are not
    skipped. That repeats some items, and callers must drop duplicates by uid.
    """
    size = page_size
    while True:
        page = client.call("getPaginatedMoments", str(start), str(end), size, False, False, "", True)
        if not page:  # an empty library or range comes back as []
            return
        if not isinstance(page.get("moments"), list):
            raise IncompleteListing("Shutterfly returned a page in a format we don't read.")
        yield page["moments"]
        if not page.get("morePages"):
            return
        oldest = int(page["oldestMomentTimestamp"])
        if oldest < end:
            end, size = oldest, page_size
        elif size < MAX_PAGE_SIZE:
            size *= 4  # one second holds more items than a page
        else:
            raise IncompleteListing(f"Listing is stuck at timestamp {end}.")


def packed_uids(packed):
    """Read item IDs from an album's packed string of 277-character records."""
    if len(packed) % 277:
        raise IncompleteListing("An album's item list has an unexpected length.")
    return [packed[i + 9:i + 25].lstrip("0") for i in range(0, len(packed), 277)]


def run(client, db, life_uid=None):
    for page in list_moments(client):
        db.save_moments(page)
        print(f"  listed {db.value('SELECT count(*) FROM moments'):,} items", flush=True)

    # Albums belong to a library ID. Older accounts have one that differs from the account's own ID;
    # every listed item carries it.
    for row in db.read("SELECT listing FROM moments LIMIT 1"):
        life_uid = life_uid or json.loads(row["listing"]).get("life_uid")
    if not life_uid:
        print("  No library ID found, so albums are skipped.")
    for entry in (client.call("album.getAlbums", life_uid, None, None, True) or [[]])[0] if life_uid else []:
        story = entry["story"]
        album = client.call("album.getAlbum", story["uid"], "startupItem", None, False, True, True)
        uids = packed_uids(album.get("moments") or "")
        db.write("INSERT OR REPLACE INTO albums VALUES (?,?,?)",
                 [(story["uid"], story["name"], story.get("visible_moment_count"))])
        db.write("INSERT OR IGNORE INTO album_items VALUES (?,?)", [(story["uid"], uid) for uid in uids])

    totals = client.call("getMomentCounts")
    return report(db, totals[0])


def report(db, totals):
    """Print the comparison and return True only when nothing is unexplained."""
    ok = True
    for kind, key in (("image", "images"), ("video", "videos")):
        ours = db.value("SELECT count(*) FROM moments WHERE type=?", kind)
        theirs = int(totals[key])
        ok &= ours == theirs
        print(f"  {key}: listed {ours:,}, Shutterfly says {theirs:,}{'' if ours == theirs else '  <-- DIFFERENT'}")
    if not ok:
        print("  Run this again. A small gap that stays is known: Shutterfly's total has counted a few\n"
              "  more items than it will list or show.")
    strays = db.value("""SELECT count(DISTINCT uid) FROM album_items
                         WHERE uid NOT IN (SELECT uid FROM moments)""")
    loose = db.value("SELECT count(*) FROM moments WHERE uid NOT IN (SELECT uid FROM album_items)")
    print(f"  in an album but missing from the listing: {strays:,}{'  <-- CHECK' if strays else ''}")
    print(f"  in the library but in no album: {loose:,}")
    return ok and not strays
