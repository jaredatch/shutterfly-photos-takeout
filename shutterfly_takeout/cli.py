"""Save a whole Shutterfly Photos library to your own disk, at the best quality Shutterfly will give.

  login             save a sign-in from your browser
  inventory         list everything in the library
  download          save the ordinary (compressed) copy of everything
  request-videos    ask Shutterfly to restore original videos (ready in hours, kept for about a day)
  request-photos    ask Shutterfly to prepare original photos (ready in hours to days; sends emails)
  check             collect any originals that are ready
  schedule          run `check` every hour (`unschedule` stops it)
  catalog           save captions, places and albums as spreadsheets
  status            show progress
  verify            re-read every saved file and confirm none is missing or changed

Every command can be stopped and run again. Nothing is ever deleted or changed at Shutterfly.
"""
import argparse
import contextlib
import sqlite3
import subprocess
import sys
import time
import zipfile
from pathlib import Path

from . import __version__, auth, catalog, compressed, files, inventory, originals, request, schedule
from .api import ApiError, Client
from .db import Database

COMMANDS = ("login", "inventory", "download", "request-videos", "request-photos", "check", "schedule",
            "unschedule", "catalog", "status", "verify")
PROOFS = (("hash", "proven by Shutterfly's own checksum"),
          ("direct", "identical to the item's own download, at the listed size"),
          ("size", "matched by exact size, name and picture"),
          ("picture", "matched by name and picture"),
          ("conversion", "HEIC, which Shutterfly only returns as a JPEG"),
          ("repeat", "video that arrived identical twice"))
PASTE = {"darwin": ["pbpaste"], "win32": ["powershell", "-NoProfile", "-Command", "Get-Clipboard -Raw"]}


def positive(text):
    if int(text) < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return int(text)


def when(seconds):
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(seconds))


def status(db):
    for label, sql in (
        ("items in the library", "SELECT count(*) FROM moments"),
        ("have a compressed copy", "SELECT count(DISTINCT uid) FROM files WHERE kind='compressed'"),
        ("have an original", "SELECT count(DISTINCT uid) FROM files WHERE kind='original'"),
    ):
        print(f"{db.value(sql):>8,}  {label}")
    for proof, label in PROOFS:
        count = db.value("SELECT count(*) FROM files WHERE kind='original' AND proof=?", proof)
        if count:
            print(f"{count:>8,}    {label}")
    problems = db.value("SELECT count(*) FROM files WHERE problem IS NOT NULL")
    if problems:
        print(f"{problems:>8,}  saved files that do not open cleanly (kept; listed in the database)")
    for job in db.read("SELECT * FROM jobs WHERE finished_at IS NULL ORDER BY requested_at"):
        print(f"waiting: {len(db.read(originals.WAITING, job['id'])):,} {job['kind']}, "
              f"requested {when(job['requested_at'])} (job {job['id']})")
    for kind, name in (("image", "photos"), ("video", "videos")):
        unasked = len(db.read(request.UNREQUESTED, kind))
        if unasked:
            print(f"{unasked:>8,}  {name} with no original and no open request. To ask: request-{name}")
    for run in db.read("SELECT * FROM checks ORDER BY at DESC LIMIT 1"):
        print(f"last check: {when(run['at'])}, {run['result']}")
    missing = db.value("""SELECT count(*) FROM moments m WHERE NOT EXISTS
                          (SELECT 1 FROM files f WHERE f.uid = m.uid AND f.kind = 'original')""")
    print("Every item has its original." if not missing and db.value("SELECT count(*) FROM moments") else
          f"{missing:,} items have no original yet. \"Nothing left waiting\" only means no request is open.")
    return True


def verify(db):
    """Read every saved file again and compare it with what was recorded when it was saved."""
    rows = db.read("SELECT path, size, sha1 FROM files ORDER BY path")
    bad, bad_zips = [], []
    for number, row in enumerate(rows, 1):
        path = db.root / row["path"]
        try:
            if not path.is_file():
                bad.append(f"missing: {row['path']}")
            elif path.stat().st_size != row["size"] or files.sha1_of(path) != row["sha1"]:
                bad.append(f"changed: {row['path']}")
        except OSError as error:
            bad.append(f"unreadable ({type(error).__name__}): {row['path']}")
        if number % 1000 == 0 or number == len(rows):
            print(f"  checked {number:,} of {len(rows):,}", flush=True)
    zips = sorted(p for p in (db.root / "zips").glob("*") if p.suffix.lower() == ".zip")
    for zip_path in zips:  # zips have no recorded hash, but each carries a checksum for every file inside
        try:
            with zipfile.ZipFile(zip_path) as archive:
                broken = archive.testzip()
        except Exception:
            broken = zip_path.name
        if broken:
            bad_zips.append(f"damaged: zips/{zip_path.name}")
    for line in (bad + bad_zips)[:50]:
        print(line)
    print(f"{len(rows) - len(bad):,} of {len(rows):,} photos and videos are exactly as saved.")
    if zips:
        print(f"{len(zips) - len(bad_zips):,} of {len(zips):,} zips read through cleanly.")
    if not rows:
        print("Nothing has been saved in this library yet.")
    unsaved = db.value("""SELECT count(*) FROM moments m WHERE NOT EXISTS
                          (SELECT 1 FROM files f WHERE f.uid = m.uid)""")
    if unsaved:
        print(f"{unsaved:,} items in the library have no saved file at all. Run: shutterfly-takeout download")
    return bool(rows) and not bad and not bad_zips


def clipboard():
    """Return the clipboard's text, or None where we don't know how to read it."""
    commands = [PASTE[sys.platform]] if sys.platform in PASTE else [
        ["wl-paste"], ["xclip", "-selection", "clipboard", "-o"], ["xsel", "-b", "-o"]]
    for command in commands:
        try:
            return subprocess.run(command, capture_output=True, text=True, timeout=10, check=True).stdout
        except (OSError, subprocess.SubprocessError):
            continue
    return None


def clear_clipboard():
    """Try not to leave the sign-in sitting on the clipboard. Returns whether it was cleared."""
    commands = {"darwin": [["pbcopy"]], "win32": [["clip"]]}.get(sys.platform, [
        ["wl-copy", "--clear"], ["xsel", "-b", "-c"], ["xclip", "-selection", "clipboard", "-i"]])
    for command in commands:
        try:  # no pipes for output: xclip stays running in the background and would hold them open
            subprocess.run(command, input="", text=True, timeout=10, check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
        except (OSError, subprocess.SubprocessError):
            continue
    return False


def login(session):
    if not sys.stdin.isatty():  # piped in: pbpaste | shutterfly-takeout login
        session.save(sys.stdin.read())
        print("Signed in. The sign-in renews itself.")
        return True
    print("1. In Chrome, Edge or Firefox, sign in at https://photos.shutterfly.com and wait for your\n"
          "   photos to appear.\n"
          "2. Open the browser's console: press F12 (on a Mac, Option-Command-J in Chrome), then click\n"
          "   the Console tab. If the browser warns about pasting, type the words it asks for.\n"
          "3. Paste this line into the console and press Enter. It copies your sign-in to the clipboard:\n\n"
          f"{auth.SNIPPET}\n\n"
          "   Treat what it copies like a password. It is saved on this computer only, and is sent\n"
          "   only to Shutterfly.\n")
    input("4. Press Enter here when that is done. ")
    text = clipboard()
    if text is None:
        print("Could not read the clipboard on this system. Paste the copied text into a new file, send that\n"
              "file to this command's input (in most terminals: shutterfly-takeout login < the-file),\n"
              "then delete the file.")
        return False
    session.save(text)
    print("Signed in. The sign-in renews itself.")
    print("The clipboard has been cleared." if clear_clipboard() else
          "Your sign-in is still on the clipboard. Copy something else to replace it.")
    return True


@contextlib.contextmanager
def only_one(db, job="check"):
    """Hold a lock so two runs of the same job never work on the same files or send the same request.

    Different jobs use different working files, so a download can run beside the hourly check.
    The system frees the lock on exit or crash.
    """
    lock = sqlite3.connect(db.root / f"{job}.lock", timeout=0, isolation_level=None)
    try:
        try:
            lock.execute("BEGIN EXCLUSIVE")
            free = True
        except sqlite3.OperationalError:
            free = False
        yield free
    finally:
        lock.close()


def check(client, db, again=False):
    result = "stopped unexpectedly"
    print(f"--- {when(time.time())}", flush=True)
    try:
        if again:  # works from the zips on disk; Shutterfly is not contacted
            result = f"matched {originals.unpack_again(db):,} more from the zips already saved"
        else:
            done = originals.check(client, db)
            result = "nothing left waiting" if done else "still waiting"
    except auth.LoginExpired:
        result = "SIGN-IN NEEDED"
        raise
    except ConnectionError as error:
        result = str(error)
        raise
    finally:
        db.write("INSERT INTO checks VALUES (?,?)", [(int(time.time()), result)])
    print(result.capitalize() + ".")
    return True


def main(argv=None):
    parser = argparse.ArgumentParser(prog="shutterfly-takeout", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=COMMANDS, metavar="command")
    parser.add_argument("--to", type=Path, default=Path.home() / "Shutterfly-Takeout",
                        help="where to save the library (default: Shutterfly-Takeout in your home folder)")
    parser.add_argument("--workers", type=int, default=2, choices=range(1, 5), metavar="N",
                        help="downloads at once, 1 to 4 (default: 2)")
    parser.add_argument("--limit", type=positive, help="stop after this many items; handy for a first try")
    parser.add_argument("--again", action="store_true",
                        help="with check: match the zips already saved once more, without contacting Shutterfly")
    parser.add_argument("--version", action="version", version=__version__)
    args = parser.parse_args(argv)
    library = args.to.expanduser().resolve()

    session = auth.Login()
    if args.command == "login":
        return login(session)
    if args.command == "unschedule":
        return schedule.remove()
    if args.command in ("status", "verify") and not (library / "library.sqlite").is_file():
        print(f"There is no library at {library}. Check the folder given with --to.")
        return False
    if args.command in ("status", "verify"):
        looking = Database(library, readonly=True)
        return status(looking) if args.command == "status" else verify(looking)
    if args.command == "schedule":  # an hourly check aimed at the wrong folder would let restored videos expire
        if not (library / "library.sqlite").is_file() or not Database(library, readonly=True).value(
                "SELECT count(*) FROM moments"):
            print(f"There is no library at {library} yet, so there is nothing to check. Run `shutterfly-takeout "
                  "inventory` first, and give `schedule` the same --to as your other commands.")
            return False
        return schedule.install(library)
    db = Database(library)
    job = "request" if args.command.startswith("request-") else args.command
    with only_one(db, job) as free:
        if not free:
            print(f"Another `{args.command}` is still running on this library.")
            return args.command == "check"  # the hourly check quietly gives way; anything else reports it
        if args.command.startswith("request-"):
            client = Client(session, retries=0)
            ask = request.photos if args.command == "request-photos" else request.videos
            return ask(client, db, args.limit)
        client = Client(session)
        if args.command == "download":
            return compressed.run(client, db, args.workers, args.limit)
        if args.command == "catalog":
            return catalog.run(client, db, args.limit)
        if args.command == "check":
            return check(client, db, args.again)
        return inventory.run(client, db, session.session().get("life_uid"))


def run():
    """The command-line entry point: turn expected failures into plain messages."""
    for stream in (sys.stdout, sys.stderr):  # a file name the terminal cannot show must not stop a run
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    try:
        sys.exit(0 if main() else 1)
    except auth.LoginExpired as error:
        sys.exit(f"Sign-in needed: {error}\nEverything saved so far is kept.")
    except sqlite3.OperationalError as error:
        sys.exit(f"Stopped: {error}")
    except (ApiError, ConnectionError, inventory.IncompleteListing) as error:
        sys.exit(f"Stopped: {error}\nEverything saved so far is kept. Run the same command again to continue.")
    except KeyboardInterrupt:
        sys.exit("\nStopped. Everything saved so far is kept. Run the same command again to continue.")
