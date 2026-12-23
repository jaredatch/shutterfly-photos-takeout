"""Save what is not inside the photo files: captions, notes, ratings, places, people and albums.

Writes two spreadsheets to the library folder. They are rebuilt on every run, from the database.
"""
import csv
import json
import os
from datetime import datetime, timedelta

from .api import ApiError, without_links

BATCH = 100
TODO = "SELECT uid FROM moments WHERE metadata IS NULL ORDER BY taken_at DESC, uid"
ITEMS = """SELECT m.*,
    (SELECT path FROM files f WHERE f.uid = m.uid AND f.kind = 'original' ORDER BY saved_at LIMIT 1) AS original,
    (SELECT proof FROM files f WHERE f.uid = m.uid AND f.kind = 'original' ORDER BY saved_at LIMIT 1) AS proof,
    (SELECT path FROM files f WHERE f.uid = m.uid AND f.kind = 'compressed' ORDER BY saved_at LIMIT 1) AS compressed
    FROM moments m ORDER BY m.taken_at, m.uid"""
ALBUMS = """SELECT a.name, i.uid FROM album_items i JOIN albums a ON a.id = i.album_id
            WHERE i.uid IN (SELECT uid FROM moments) ORDER BY a.name, i.uid"""
# Items refer to people and places by ID. These calls list the names behind the IDs.
NAME_LISTS = (("person", "personTag.getPersonTags", (None, "face", 1)), ("place", "getLocationTags", ()))


def fetch(client, db, limit=None):
    """Read the details of every item that has none saved yet."""
    uids = [row["uid"] for row in db.read(TODO)][:limit]
    for start in range(0, len(uids), BATCH):
        found = client.call("getMomentSet", uids[start:start + BATCH]) or []
        db.write("UPDATE moments SET metadata=? WHERE uid=?",
                 [(json.dumps(without_links(moment)), str(moment["uid"])) for moment in found
                  if isinstance(moment, dict) and moment.get("uid")])
        print(f"  read details for {min(start + BATCH, len(uids)):,} of {len(uids):,}", flush=True)
    for kind, method, params in NAME_LISTS:
        try:
            listed = client.call(method, *params) or []
        except ApiError as error:  # the photos' own details matter more than these
            print(f"  could not read {kind} names: {error}")
            continue
        db.write("INSERT OR REPLACE INTO names VALUES (?,?,?,?)",
                 [(kind, str(entry["uid"]), entry.get("name"), json.dumps(without_links(entry))) for entry in listed
                  if isinstance(entry, dict) and entry.get("uid")])
    return not db.read(TODO)


def named(known, taggings, key, between="; "):
    """The names behind a list of taggings, most specific place first, without repeats."""
    taggings = sorted((t for t in taggings or [] if isinstance(t, dict)), key=lambda t: -(t.get("admin_level") or 0))
    found = []
    for tagging in taggings:
        name = (known.get(tagging.get(key)) or "").strip()
        if name and name not in found:
            found.append(name)
    return between.join(found)


def taken(seconds):
    if seconds is None:
        return ""
    return (datetime(1970, 1, 1) + timedelta(seconds=seconds)).strftime("%Y-%m-%d %H:%M:%S")


def write_csv(path, header, rows):
    """Replace a spreadsheet in one step. utf-8-sig lets Excel read accents and emoji."""
    part = path.with_name(path.name + ".part")
    with open(part, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(header)
        writer.writerows(rows)
    try:
        os.replace(part, path)
    except PermissionError:
        raise ApiError(f"could not replace {path.name}. Close it in your spreadsheet program first") from None


def write(db):
    albums = {}
    for name, uid in db.read(ALBUMS):
        albums.setdefault(uid, []).append(name or "untitled")
    items = db.read(ITEMS)
    people = {row["uid"]: row["name"] for row in db.read("SELECT * FROM names WHERE kind='person'")}
    places = {row["uid"]: row["name"] for row in db.read("SELECT * FROM names WHERE kind='place'")}
    rows = []
    for item in items:
        more = json.loads(item["metadata"] or "{}")
        rows.append([
            item["uid"], item["type"], taken(item["taken_at"]), item["filename"] or more.get("original_filename") or "",
            item["original"] or "", item["proof"] or "", item["compressed"] or "",
            "; ".join(albums.get(item["uid"], [])), more.get("caption_text") or "", more.get("note") or "",
            more.get("rating") or "", more.get("lat") or "", more.get("long") or "",
            named(people, (more.get("faces") or []) + (more.get("person_taggings") or []), "person_tag_uid"),
            named(places, more.get("location_taggings"), "location_tag_uid", ", ")])
    write_csv(db.root / "catalog.csv",
              ["id", "type", "taken", "original name", "original file", "how the original was matched",
               "compressed file", "albums", "caption", "note", "rating", "latitude", "longitude", "people",
               "places"], rows)
    place = {item["uid"]: item["original"] or item["compressed"] or "" for item in items}
    write_csv(db.root / "albums.csv", ["album", "id", "file"],
              [[name or "untitled", uid, place[uid]] for name, uid in db.read(ALBUMS)])
    print(f"Wrote catalog.csv ({len(rows):,} items) and albums.csv ({len(albums):,} items in albums) "
          f"to {db.root}")


def run(client, db, limit=None):
    complete = fetch(client, db, limit)
    write(db)
    return complete
