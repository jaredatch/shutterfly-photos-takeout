"""Save files without ever overwriting one or leaving a partial file that looks finished."""
import hashlib
import math
import os
import re
import shutil
from datetime import datetime, timedelta
from pathlib import Path

from PIL import Image, ImageOps

EXTENSIONS = {"jpeg": ".jpg", "png": ".png", "gif": ".gif", "heic": ".heic", "tiff": ".tif", "bmp": ".bmp",
              "webp": ".webp", "mov": ".mov", "mp4": ".mp4", "avi": ".avi"}
ALIASES = {".jpeg": ".jpg", ".tiff": ".tif", ".heif": ".heic", ".m4v": ".mp4", ".3gp": ".mp4", ".qt": ".mov"}
PILLOW_READS = {"jpeg", "png", "gif", "tiff", "bmp", "webp"}


class BadDownload(Exception):
    """What arrived is not a complete photo or video."""


def sniff(head):
    """Name a file's format from its first bytes, or return None."""
    if head[4:8] == b"ftyp":
        brand = head[8:12]
        if brand in (b"heic", b"heix", b"mif1", b"msf1", b"heim", b"heis", b"hevc"):
            return "heic"
        return "mov" if brand == b"qt  " else "mp4"
    if head[4:8] in (b"moov", b"mdat", b"wide", b"free", b"skip"):
        return "mov"
    if head[:4] == b"RIFF":
        return {b"WEBP": "webp", b"AVI ": "avi"}.get(head[8:12])
    for magic, name in ((b"\xff\xd8\xff", "jpeg"), (b"\x89PNG\r\n", "png"), (b"GIF8", "gif"),
                        (b"II*\0", "tiff"), (b"MM\0*", "tiff"), (b"BM", "bmp")):
        if head.startswith(magic):
            return name
    return None


def safe_name(filename, format, uid):
    """Build '<uid>_<original name>', with an extension that matches the actual bytes."""
    name = re.sub(r"[^\w .()+-]", "_", Path((filename or "").replace("\\", "/")).name).strip(" .")
    stem, extension = os.path.splitext(name)
    actual = EXTENSIONS.get(format)
    if actual and ALIASES.get(extension.lower(), extension.lower()) != actual:
        extension = actual
    return f"{uid}_{stem[:150].rstrip(' .') or 'untitled'}{extension}"


def digest_of(path, algorithm="sha1"):
    digest = hashlib.new(algorithm)
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sha1_of(path):
    return digest_of(path, "sha1")


def matches(path, listed):
    """Compare a file with the hash Shutterfly lists: SHA1 for photos, MD5 (in the same field) for videos."""
    algorithm = {32: "md5", 40: "sha1"}.get(len(listed or ""))
    return bool(algorithm) and digest_of(path, algorithm) == listed.lower()


def dimensions(path):
    """Return an image's (short side, long side), or None. Rotation does not matter."""
    try:
        with Image.open(path) as image:
            return tuple(sorted(image.size))
    except Exception:
        return None


def likeness(one, other):
    """How alike two pictures look: 1 is the same, and 0 also covers a picture that cannot be read.

    Ignores size, compression and shifts in colour or contrast.
    """
    small = []
    for path in (one, other):
        try:
            with Image.open(path) as image:
                image.draft("RGB", (256, 256))  # decode JPEGs at low resolution; much faster
                pixels = ImageOps.exif_transpose(image).convert("L").resize((32, 32), Image.Resampling.BOX).tobytes()
        except Exception:
            return 0.0
        mean = sum(pixels) / len(pixels)
        small.append([value - mean for value in pixels])
    one, other = small
    spread = math.sqrt(sum(a * a for a in one) * sum(b * b for b in other))
    return sum(a * b for a, b in zip(one, other)) / spread if spread else 0.0


def receive(response, part):
    """Stream a response to `part`. Returns (size, sha1, format)."""
    digest, size, head = hashlib.sha1(), 0, b""
    clear(part)
    with open(part, "wb") as f:
        for chunk in response.iter_content(1 << 18):
            head = (head + chunk[:32])[:32] if len(head) < 32 else head
            f.write(chunk)
            digest.update(chunk)
            size += len(chunk)
        f.flush()
        os.fsync(f.fileno())
    expected = response.headers.get("Content-Length")
    if expected and "Content-Encoding" not in response.headers and int(expected) != size:
        raise BadDownload(f"got {size} of {expected} bytes")
    if not size:
        raise BadDownload("empty file")
    format = sniff(head)
    if format is None and head.lstrip()[:1] in (b"{", b"<"):
        raise BadDownload("got an error page instead of a file")
    return size, digest.hexdigest(), format


def looks_like_text(path):
    """Whether a file with no recognised format reads as plain text, such as an error message."""
    with open(path, "rb") as f:
        head = f.read(512)
    return all(byte in (9, 10, 13) or 32 <= byte < 127 for byte in head)


def problem_with(path, format):
    """Fully decode an image. Returns a description if something is wrong, else None."""
    if format is None:
        return "unrecognised format"
    if format in PILLOW_READS:
        try:
            with Image.open(path) as image:
                image.load()
        except Exception as error:
            return f"does not decode: {type(error).__name__}"
    return None


def publish(part, target):
    """Move `part` to `target`, failing rather than replacing a different file."""
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        try:
            os.link(part, target)  # unlike rename, this refuses to overwrite
        except FileExistsError:
            raise
        except OSError:  # exFAT and FAT drives have no hard links
            copy_new(part, target)
    except FileExistsError:
        if target.stat().st_size == 0 and not hard_links(part, target):
            os.replace(part, target)  # an empty file is a claim left by an interrupted copy_new, never a photo
            return
        if sha1_of(part) != sha1_of(target):
            raise BadDownload(f"a different file already exists at {target.name}") from None
    try:
        os.unlink(part)
    except OSError:  # the file is safely in place; `clear` deals with the leftover name later
        pass


def clear(part):
    """Remove a leftover working file before its name is reused.

    After a crash a leftover can be a second name for a file already saved. Writing into it would change
    the saved file; removing the name does not.
    """
    try:
        os.unlink(part)
    except FileNotFoundError:
        pass


def hard_links(part, target):
    """Whether this folder supports hard links, in which case an empty file was not left by copy_new."""
    probe = target.with_name(f"{target.name}.{os.getpid()}.probe")
    try:
        os.link(part, probe)
    except FileExistsError:
        return True
    except OSError:
        return False
    finally:
        clear(probe)
    return True


def copy_new(source, target):
    """Copy to a path that must not exist yet, for drives without hard links.

    The copy is made under a working name. The final name is then claimed with an empty file, which the
    system creates only if nothing is there, and the finished copy replaces that claim. So a file that
    someone else put at the final name is never replaced, and a copy cut short never looks finished.
    """
    unfinished = target.with_name(f"{target.name}.{os.getpid()}.part")
    try:
        with open(source, "rb") as src, open(unfinished, "wb") as out:
            shutil.copyfileobj(src, out, 1 << 20)
            out.flush()
            os.fsync(out.fileno())
        os.close(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL))
        os.replace(unfinished, target)
    except BaseException:
        clear(unfinished)
        raise


def folder_for(taken_at):
    """The year folder for a Unix time. Works before 1970, which Windows' own clock functions refuse."""
    if taken_at is None:
        return "undated"
    return str((datetime(1970, 1, 1) + timedelta(seconds=taken_at)).year)


def set_date(path, taken_at):
    """Give a file its photo's date, where the system allows it."""
    if taken_at is not None:
        try:
            os.utime(path, (taken_at, taken_at))
        except (OSError, OverflowError, ValueError):
            pass
