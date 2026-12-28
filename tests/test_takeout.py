import base64
import hashlib
import io
import json
import csv
import os
import sys
import time
import zipfile

from pathlib import Path

import pytest
from PIL import Image

from shutterfly_takeout import auth, catalog, compressed, files, inventory, originals, request, schedule
from shutterfly_takeout.api import ApiError, Client
from shutterfly_takeout.db import Database


def picture(color, side):
    """A photo with some structure: a bar whose position depends on the colour."""
    image, row = Image.new("RGB", (side, side), color), ["red", "blue", "green"].index(color)
    image.paste("white", (0, row * side // 4, side, (row + 1) * side // 4))
    return image


def jpeg(color="red"):
    out = io.BytesIO()
    picture(color, 64).save(out, "JPEG")
    return out.getvalue()


def moment(uid, taken=1_400_000_000, kind="image"):
    return {"uid": uid, "moment_date": str(taken), "moment_type": kind, "created": "1500000000",
            "orig_width": 64, "orig_height": 64, "encrypted_id": uid}


class Response:
    def __init__(self, body, length=None):
        self.body = body
        self.headers = {"Content-Length": str(len(body) if length is None else length)}

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def iter_content(self, size):
        for i in range(0, len(self.body), 100):
            yield self.body[i:i + 100]


class Shutterfly:
    """Stands in for the server: paged listing, details and downloads."""

    def __init__(self, moments=(), bodies=None, page=None):
        self.moments = sorted(moments, key=lambda m: -int(m["moment_date"]))
        self.bodies, self.page, self.downloads = bodies or {}, page, []

    def call(self, method, *params):
        if method == "getPaginatedMoments":
            start, end, size = int(params[0]), int(params[1]), self.page or params[2]
            hits = [m for m in self.moments if start <= int(m["moment_date"]) <= end]
            if not hits:
                return []
            page = hits[:max(size, params[2]) if params[2] > inventory.PAGE_SIZE else size]
            return {"moments": page, "morePages": len(page) < len(hits),
                    "oldestMomentTimestamp": int(page[-1]["moment_date"])}
        if method == "moment.downloadDetails":
            return {"fileName": "IMG_0001.JPG", "fileSize": "999", "sha1": "ABC", "contentType": "image/jpeg", "url": params[0]}
        raise AssertionError(method)

    def open_photo(self, uid):
        self.downloads.append(uid)
        return self.bodies[uid]

    open_signed = open_photo


@pytest.fixture
def db(tmp_path):
    return Database(tmp_path / "library")


def photos(db):
    return sorted(p for p in (db.root / "compressed").rglob("*") if p.is_file())


def test_listing_keeps_photos_that_share_a_timestamp(db):
    moments = [moment(str(i), 1000 - i // 3) for i in range(1, 30)]
    server = Shutterfly(moments, page=4)
    for page in inventory.list_moments(server):
        db.save_moments(page)
    assert db.value("SELECT count(*) FROM moments") == 29


def test_listing_survives_a_burst_bigger_than_a_page(db):
    server = Shutterfly([moment(str(i), 1000) for i in range(1, 30)], page=4)
    for page in inventory.list_moments(server):
        db.save_moments(page)
    assert db.value("SELECT count(*) FROM moments") == 29


def test_report_flags_a_short_listing(db, capsys):
    db.save_moments([moment("1")])
    assert inventory.report(db, {"images": 1, "videos": 0})
    assert not inventory.report(db, {"images": 2, "videos": 0})
    assert "DIFFERENT" in capsys.readouterr().out


def test_truncated_album_string_is_an_error():
    with pytest.raises(inventory.IncompleteListing):
        inventory.packed_uids("x" * 300)


def test_same_filename_makes_two_files_and_reruns_do_nothing(db):
    db.save_moments([moment("1"), moment("2")])
    server = Shutterfly(bodies={"1": Response(jpeg("red")), "2": Response(jpeg("blue"))})
    assert compressed.run(server, db)
    assert [p.name for p in photos(db)] == ["1_IMG_0001.JPG", "2_IMG_0001.JPG"]
    assert int(photos(db)[0].stat().st_mtime) == 1_400_000_000
    assert compressed.run(server, db)
    assert sorted(server.downloads) == ["1", "2"]


@pytest.mark.parametrize("bad", [Response(jpeg(), length=99999), Response(b""),
                                 Response(b'{"result":{"success":false}}')])
def test_bad_downloads_are_never_kept_as_photos(db, bad):
    db.save_moments([moment("1")])
    assert not compressed.run(Shutterfly(bodies={"1": bad}), db)
    assert not (db.root / "compressed").exists()
    assert db.value("SELECT count(*) FROM failures") == 1
    assert compressed.run(Shutterfly(bodies={"1": Response(jpeg())}), db)


def test_restart_after_a_crash_between_saving_and_recording(db):
    db.save_moments([moment("1")])
    server = Shutterfly(bodies={"1": Response(jpeg())})
    compressed.run(server, db)
    db.write("DELETE FROM files WHERE uid=?", [("1",)])
    assert compressed.run(server, db)
    assert len(photos(db)) == 1


def test_an_existing_different_file_is_left_alone(db):
    db.save_moments([moment("1")])
    target = db.root / "compressed" / "2014" / "1_IMG_0001.JPG"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"precious")
    assert not compressed.run(Shutterfly(bodies={"1": Response(jpeg())}), db)
    assert target.read_bytes() == b"precious"


def test_damaged_image_is_kept_but_flagged(db):
    db.save_moments([moment("1")])
    compressed.run(Shutterfly(bodies={"1": Response(jpeg()[:400])}), db)
    assert len(photos(db)) == 1
    assert "decode" in db.value("SELECT problem FROM files")


def test_drives_without_hard_links_still_never_overwrite(tmp_path, mocker):
    mocker.patch("shutterfly_takeout.files.os.link", side_effect=OSError("not supported"))
    part, target = tmp_path / "a.part", tmp_path / "photos" / "a.jpg"
    part.write_bytes(b"new")
    files.publish(part, target)
    assert target.read_bytes() == b"new" and not part.exists()
    part.write_bytes(b"other")
    with pytest.raises(files.BadDownload):
        files.publish(part, target)
    assert target.read_bytes() == b"new"


def test_photos_dated_before_1970_get_a_year_folder():
    assert files.folder_for(-473_385_600) == "1955"
    assert files.folder_for(None) == "undated"


def test_names_are_safe_and_extensions_match_the_bytes():
    assert files.safe_name("IMG_1.HEIC", "jpeg", "7") == "7_IMG_1.jpg"
    assert files.safe_name("../../etc/x.jpeg", "jpeg", "7") == "7_x.jpeg"
    assert files.safe_name(None, "mov", "7") == "7_untitled.mov"


def token(expires):
    body = base64.urlsafe_b64encode(json.dumps({"exp": expires}).encode()).decode().rstrip("=")
    return f"h.{body}.s"


SESSION = json.dumps({"refresh": "r", "client": "c", "user": "me@example.com", "life_uid": "1"})


def renewal(mocker, *replies):
    return mocker.patch("shutterfly_takeout.auth.requests.get", side_effect=list(replies))


def fresh(hours=23):
    return Reply(200, [{"name": "x.idToken", "value": token(time.time() + hours * 3600)}])


def test_login_is_private_and_renews_itself(tmp_path, mocker):
    get = renewal(mocker, fresh(), fresh())
    login = auth.Login(tmp_path / "config")
    login.save(SESSION)
    assert "me%40example.com.refreshToken=r" in get.call_args.kwargs["headers"]["Cookie"]
    if sys.platform != "win32":  # Windows keeps files private through the user's profile folder instead
        assert [p.stat().st_mode & 0o777 for p in (login.token_path, login.session_path)] == [0o600, 0o600]
    first = login.get()
    assert get.call_count == 1
    login.token_path.write_text(token(time.time() + 600))
    assert login.get() != token(time.time() + 600) and get.call_count == 2
    assert first


def test_an_outage_uses_the_remaining_time_but_a_refusal_asks_for_sign_in(tmp_path, mocker):
    login = auth.Login(tmp_path)
    login.session_path.write_text(SESSION)
    soon = token(time.time() + 600)
    login.token_path.write_text(soon)
    renewal(mocker, Reply(503))
    assert login.get() == soon
    login.token_path.write_text(token(time.time() - 5))
    renewal(mocker, Reply(503))
    with pytest.raises(ConnectionError):
        login.get()
    renewal(mocker, Reply(204))
    with pytest.raises(auth.LoginExpired):
        login.get()


def test_bad_login_text_is_not_saved(tmp_path):
    login = auth.Login(tmp_path)
    with pytest.raises(auth.LoginExpired):
        login.save("oops")
    assert not login.session_path.exists()


class Reply:
    def __init__(self, status, body=None):
        self.status_code, self.body = status, body

    def json(self):
        return self.body

    def close(self):
        pass


class Tokens:
    count = 0

    def get(self):
        self.count += 1
        return f"token{self.count}"


def test_retries_use_a_fresh_token_and_errors_hide_it(mocker):
    mocker.patch("shutterfly_takeout.api.time.sleep")
    client = Client(Tokens(), retries=1)
    post = mocker.patch.object(client.http, "post", side_effect=[
        Reply(503), Reply(200, {"result": {"success": True, "payload": 5}})])
    assert client.call("x") == 5
    assert "token2" in post.call_args.kwargs["data"]
    post.side_effect = [Reply(200, {"result": {"success": False, "message": "Invalid token."}})]
    with pytest.raises(auth.LoginExpired):
        client.call("x")
    post.side_effect = [Reply(200, {"result": {"success": False, "message": "Moment not found"}})]
    with pytest.raises(ApiError, match="Moment not found") as error:
        client.call("x")
    assert "token4" not in str(error.value)


def test_video_details_are_not_recorded_as_the_original(db):
    db.save_moments([moment("1", kind="video")])
    body = b"\0\0\0\x14ftypqt  " + b"\0" * 500
    assert compressed.run(Shutterfly(bodies={"1": Response(body)}), db)
    assert db.value("SELECT original_size FROM moments") is None
    assert photos(db)[0].name == "1_IMG_0001.mov"


class OriginalsServer:
    def __init__(self, entries=None, video=None, sha1=None):
        self.video, self.sha1 = video, sha1
        self.info = {"status": "", "originals": True, "archives": None}
        if entries:
            out = io.BytesIO()
            with zipfile.ZipFile(out, "w") as z:
                for name, body in entries:
                    z.writestr(name, body)
            self.zip = out.getvalue()
            self.info = {"status": "COMPLETED", "originals": True, "archives": [{"url": "zip"}]}

    def call(self, method, *params):
        if method == "moment.getDownloadMultipleJobInfo":
            return self.info
        return {"fileName": "a.mov", "fileSize": "1", "sha1": self.sha1, "url": "video"}

    def open_signed(self, url):
        if url == "zip":
            return Response(self.zip)
        if self.video is None:
            raise ApiError("file download: HTTP 403")
        return Response(self.video)


def ordinary_copy(db, uid, color):
    path = db.root / f"{uid}.jpg"
    picture(color, 32).save(path, "JPEG")
    db.save_file(path, uid, "compressed", path.stat().st_size, files.sha1_of(path), "jpeg", None)


def photo_job(db, bodies):
    db.save_moments([moment(uid) for uid in bodies])
    for uid, body in bodies.items():
        db.save_details(uid, {"fileName": "IMG.JPG", "fileSize": len(body), "sha1": hashlib.sha1(body).hexdigest()})
    db.save_job(55, "photos", list(bodies))


def test_originals_are_matched_by_content_including_duplicates(db):
    red, blue = jpeg("red"), jpeg("blue")
    photo_job(db, {"1": red, "2": blue, "3": red})
    server = OriginalsServer([("IMG.JPG", blue), ("IMG (1).JPG", red)])
    assert originals.check(server, db)
    saved = {r["uid"]: r["sha1"] for r in db.read("SELECT * FROM files WHERE kind='original'")}
    assert saved == {"1": hashlib.sha1(red).hexdigest(), "2": hashlib.sha1(blue).hexdigest(),
                     "3": hashlib.sha1(red).hexdigest()}
    assert len(list((db.root / "zips").glob("55-*.zip"))) == 1


def test_an_altered_photo_is_reported_and_set_aside(db, capsys):
    photo_job(db, {"1": jpeg("red")})
    ordinary_copy(db, "1", "red")
    server = OriginalsServer([("IMG.JPG", jpeg("green"))])
    assert originals.check(server, db)  # the job is over: waiting longer brings nothing new
    assert "could not place 1" in capsys.readouterr().out
    assert db.value("SELECT count(*) FROM files WHERE kind='original'") == 0
    assert [p.read_bytes() for p in (db.root / "unmatched" / "55").iterdir()] == [jpeg("green")]
    assert len(db.read(request.UNREQUESTED, "image")) == 1  # so it can be asked for again


def test_saved_zips_can_be_matched_again_without_the_server(db):
    body = jpeg("red")
    db.save_moments([moment("1")])
    db.save_details("1", {"fileName": "IMG_1.JPG", "fileSize": len(body), "sha1": "0" * 40})
    db.save_job(55, "photos", ["1"])
    originals.check(OriginalsServer([("IMG_1.jpg", body)]), db)  # no ordinary copy yet, so no way to tell
    assert originals.unpack_again(db) == 0
    ordinary_copy(db, "1", "red")
    assert originals.unpack_again(db) == 1
    assert db.value("SELECT proof FROM files WHERE kind='original'") == "size"


def test_one_blocked_entry_does_not_stop_the_rest_of_a_zip(db):
    red, blue = jpeg("red"), jpeg("blue")
    db.save_moments([moment("1"), moment("2")])
    db.save_details("1", {"fileName": "A.JPG", "fileSize": 1, "sha1": hashlib.sha1(red).hexdigest()})
    db.save_details("2", {"fileName": "B.JPG", "fileSize": 1, "sha1": hashlib.sha1(blue).hexdigest()})
    db.save_job(55, "photos", ["1", "2"])
    squatter = db.root / "originals" / "2014" / "1_A.JPG"
    squatter.parent.mkdir(parents=True)
    squatter.write_bytes(b"precious")
    originals.check(OriginalsServer([("A.JPG", red), ("B.JPG", blue)]), db)
    assert squatter.read_bytes() == b"precious"
    assert [r["uid"] for r in db.read("SELECT uid FROM files WHERE kind='original'")] == ["2"]


def test_unfinished_jobs_wait(db):
    photo_job(db, {"1": jpeg()})
    assert not originals.check(OriginalsServer(), db)
    assert db.value("SELECT count(*) FROM failures") == 0


def test_videos_wait_until_restored_and_must_match(db):
    body = b"\0\0\0\x14ftypqt  " + b"\0" * 500
    db.save_moments([moment("9", kind="video")])
    db.save_job("v1", "videos", ["9"])
    good = hashlib.md5(body).hexdigest()  # what Shutterfly really lists for videos
    assert not originals.check(OriginalsServer(sha1=good), db)
    assert not originals.check(OriginalsServer(video=body, sha1="0" * 40), db)
    assert len(list((db.root / "unmatched").iterdir())) == 1
    assert originals.check(OriginalsServer(video=body, sha1=good), db)
    assert Path(db.value("SELECT path FROM files")).as_posix() == "originals/2014/9_a.mov"


def test_a_video_that_arrives_identical_twice_is_kept_despite_a_wrong_listed_hash(db):
    body = b"\0\0\0\x14ftypqt  " + b"\0" * 500
    db.save_moments([moment("9", kind="video")])
    db.save_job("v1", "videos", ["9"])
    server = OriginalsServer(video=body, sha1="0" * 32)
    for _ in range(2):  # with no compressed copy to compare sizes with, twice the same is not enough
        assert not originals.check(server, db)
    db.save_file(db.root / "small.mov", "9", "compressed", 100, "c" * 40, "mov", None)
    assert originals.check(server, db)
    assert db.value("SELECT proof FROM files WHERE kind='original'") == "repeat"


def test_a_video_cut_short_the_same_way_twice_is_not_kept(db):
    stub = b"\0\0\0\x14ftypqt  " + b"\0" * 20
    db.save_moments([moment("9", kind="video")])
    db.save_job("v1", "videos", ["9"])
    db.save_file(db.root / "small.mov", "9", "compressed", 5000, "c" * 40, "mov", None)
    server = OriginalsServer(video=stub, sha1="0" * 32)
    for _ in range(3):
        assert not originals.check(server, db)
    assert db.value("SELECT count(*) FROM files WHERE kind='original'") == 0


def test_a_request_that_never_arrives_is_closed_so_it_can_be_made_again(db, capsys):
    db.save_moments([moment("9", kind="video")])
    db.save_job("v1", "videos", ["9"])
    assert not originals.check(OriginalsServer(), db)
    db.write("UPDATE jobs SET requested_at=?", [(time.time() - 4 * 86400,)])
    assert originals.check(OriginalsServer(), db)
    assert "request-videos" in capsys.readouterr().out
    assert len(db.read(request.UNREQUESTED, "video")) == 1


class RequestServer:
    def __init__(self, fail_at=None, first_job=100, error=None):
        from shutterfly_takeout.api import Refused
        self.calls, self.fail_at, self.jobs, self.error = [], fail_at, first_job, error or Refused

    def call(self, method, *params):
        self.calls.append((method, params))
        if method == "moment.getDownloadMultipleJobInfo":
            return {"status": "COMPLETED"}
        if len([c for c in self.calls if c[0] == method]) == self.fail_at and method == "moment.downloadOriginals":
            raise self.error("refused")
        self.jobs += 1
        return {"jobId": self.jobs}


def test_photos_are_requested_once_in_batches_and_resume_after_a_failure(db, mocker):
    mocker.patch.object(request, "PHOTOS_PER_JOB", 2)
    for uid in "12345":
        db.save_moments([moment(uid)])
        db.save_details(uid, {"fileName": "a.jpg", "fileSize": 1, "sha1": uid * 40})
    db.save_moments([moment("6"), moment("7", kind="video")])
    with pytest.raises(ApiError):
        request.photos(RequestServer(fail_at=2), db, pause=0)
    # The second batch got as far as a download job. It is held under that job's ID, not asked for afresh.
    assert db.value("SELECT count(*) FROM jobs WHERE id LIKE 'export-%'") == 1
    server = RequestServer(first_job=200)
    request.photos(server, db, pause=0)
    assert [c[0] for c in server.calls].count("moment.downloadMultiple") == 1  # only the batch never sent
    assert sorted(r["uid"] for r in db.read("SELECT uid FROM job_items")) == list("12345")
    assert db.value("SELECT count(*) FROM jobs WHERE id LIKE 'export-%' OR id LIKE 'pending-%'") == 0
    queued = [c for c in server.calls if c[0] != "moment.downloadDetails"]
    request.photos(server, db, pause=0)  # photo 6 still has no details, so they are asked for again; no more
    assert [c for c in server.calls if c[0] != "moment.downloadDetails"] == queued


def test_the_final_step_is_never_repeated_when_its_answer_was_lost(db):
    db.save_moments([moment("1")])
    db.save_details("1", {"fileName": "a.jpg", "fileSize": 1, "sha1": "1" * 40})
    server = RequestServer(fail_at=1, error=ApiError)  # a timeout: Shutterfly may have queued it
    with pytest.raises(ApiError):
        request.photos(server, db, pause=0)
    assert db.value("SELECT count(*) FROM jobs WHERE id LIKE 'asked-%'") == 1
    request.photos(server, db, pause=0)
    assert [c[0] for c in server.calls].count("moment.downloadOriginals") == 1
    db.write("UPDATE jobs SET requested_at=?", [(time.time() - 2 * 86400,)])
    originals.check(OriginalsServer(), db)
    assert len(db.read(request.UNREQUESTED, "image")) == 1


def test_a_request_cut_off_before_the_answer_is_not_sent_twice(db, capsys):
    class Dies(RequestServer):
        def call(self, method, *params):
            if method in ("moment.downloadMultiple", "moment.unfreezeMoments"):
                self.calls.append((method, params))
                raise KeyboardInterrupt  # sent, but we never learn the answer
            return super().call(method, *params)

    db.save_moments([moment("1"), moment("7", kind="video")])
    db.save_details("1", {"fileName": "a.jpg", "fileSize": 1, "sha1": "1" * 40})
    for ask in (request.photos, request.videos):
        server = Dies()
        with pytest.raises(KeyboardInterrupt):
            ask(server, db, pause=0)
        ask(server, db, pause=0)
        assert len([c for c in server.calls if c[0] != "moment.downloadDetails"]) == 1
    originals.check(OriginalsServer(), db)
    assert "held for a day" in capsys.readouterr().out
    db.write("UPDATE jobs SET requested_at=?", [(time.time() - 2 * 86400,)])
    originals.check(OriginalsServer(), db)
    assert len(db.read(request.UNREQUESTED, "image")) == 1


def test_a_refused_request_frees_its_items_and_missing_details_are_fetched(db):
    from shutterfly_takeout.api import Refused

    class Server(RequestServer):
        def call(self, method, *params):
            if method == "moment.downloadDetails":
                return {"fileName": "a.jpg", "fileSize": 1, "sha1": "1" * 40}
            if method == "moment.downloadMultiple" and not self.calls:
                self.calls.append(method)
                raise Refused("Job pending")
            return super().call(method, *params)

    db.save_moments([moment("1")])  # its details failed during download
    server = Server()
    with pytest.raises(Refused):
        request.photos(server, db, pause=0)
    assert db.value("SELECT count(*) FROM jobs") == 0
    request.photos(server, db, pause=0)
    assert db.value("SELECT count(*) FROM job_items") == 1


def test_videos_are_requested_once(db):
    db.save_moments([moment(str(i), kind="video") for i in range(30)] + [moment("99")])
    server = RequestServer()
    request.videos(server, db, pause=0)
    assert [len(c[1][0]) for c in server.calls] == [25, 5]
    request.videos(server, db, pause=0)
    assert len(server.calls) == 2


def test_scheduled_job_holds_no_login(tmp_path):
    job = schedule.job(tmp_path)
    assert job["ProgramArguments"][1:4] == ["-m", "shutterfly_takeout", "check"]
    assert "token" not in json.dumps(job).lower()


def test_photo_with_a_wrong_listed_hash_is_placed_by_size_name_and_dimensions(db):
    body = jpeg("red")
    db.save_moments([moment("1"), moment("2")])
    for uid, name in (("1", "IMG_1.JPG"), ("2", "IMG_2.JPG")):
        db.save_details(uid, {"fileName": name, "fileSize": len(body), "sha1": "0" * 40})
        ordinary_copy(db, uid, "red")
    db.save_job(55, "photos", ["1", "2"])
    originals.check(OriginalsServer([("IMG_1.jpg", body)]), db)
    assert [tuple(r) for r in db.read("SELECT uid, proof FROM files WHERE kind='original'")] == [("1", "size")]


def test_numbered_names_and_repeat_uploads_are_placed(db):
    red, blue = jpeg("red"), jpeg("blue")
    db.save_moments([moment(uid) for uid in "123"])
    for uid, body, color in (("1", red, "red"), ("2", blue, "blue"), ("3", red, "red")):
        db.save_details(uid, {"fileName": "Adjustments.plist", "fileSize": len(body), "sha1": "0" * 40})
        ordinary_copy(db, uid, color)
    db.save_job(55, "photos", ["1", "2", "3"])
    assert originals.check(OriginalsServer([("Adjustments.jpg", blue), ("Adjustments (1).jpg", red)]), db)
    saved = {r["uid"]: (r["sha1"], r["proof"]) for r in db.read("SELECT * FROM files WHERE kind='original'")}
    assert saved == {"1": (hashlib.sha1(red).hexdigest(), "size"), "2": (hashlib.sha1(blue).hexdigest(), "size"),
                     "3": (hashlib.sha1(red).hexdigest(), "size")}


def test_full_size_picture_with_an_unexpected_file_size_is_labelled(db):
    db.save_moments([moment("1")])
    db.save_details("1", {"fileName": "IMG_1.JPG", "fileSize": 5, "sha1": "0" * 40})
    ordinary_copy(db, "1", "red")
    db.save_job(55, "photos", ["1"])
    assert originals.check(OriginalsServer([("IMG_1.jpg", jpeg("red"))]), db)
    assert db.value("SELECT proof FROM files WHERE kind='original'") == "picture"


def test_same_named_photos_go_to_the_right_items(db):
    red, blue = jpeg("red"), jpeg("blue")
    db.save_moments([moment("1"), moment("2")])
    db.save_details("1", {"fileName": "IMG_1.JPG", "fileSize": len(red), "sha1": "0" * 40})
    db.save_details("2", {"fileName": "IMG_1.jpg", "fileSize": 5, "sha1": "0" * 40})
    ordinary_copy(db, "1", "red")
    ordinary_copy(db, "2", "blue")
    db.save_job(55, "photos", ["1", "2"])
    assert originals.check(OriginalsServer([("IMG_1.jpg", blue), ("IMG_1 (1).jpg", red)]), db)
    saved = {r["uid"]: (r["sha1"], r["proof"]) for r in db.read("SELECT * FROM files WHERE kind='original'")}
    assert saved == {"1": (hashlib.sha1(red).hexdigest(), "size"), "2": (hashlib.sha1(blue).hexdigest(), "picture")}


def test_size_alone_is_not_enough(db):
    body = jpeg("red")
    db.save_moments([{**moment("1"), "orig_width": 4000}, moment("2")])
    db.save_details("1", {"fileName": "IMG_1.JPG", "fileSize": len(body), "sha1": "0" * 40})
    db.save_details("2", {"fileName": "OTHER.JPG", "fileSize": len(body), "sha1": "0" * 40})
    ordinary_copy(db, "1", "red")
    db.save_job(55, "photos", ["1", "2"])
    originals.check(OriginalsServer([("IMG_1.jpg", body)]), db)
    assert db.value("SELECT count(*) FROM files WHERE kind='original'") == 0


def test_heic_conversion_counts_but_a_compressed_jpeg_does_not(db):
    body = {"1": jpeg("red"), "2": jpeg("blue")}
    db.save_moments([moment("1"), moment("2")])
    for uid, name in (("1", "IMG_1.HEIC"), ("2", "IMG_2.JPG")):
        db.save_details(uid, {"fileName": name, "fileSize": 5, "sha1": "0" * 40})
        sha1 = hashlib.sha1(body[uid]).hexdigest()
        db.save_file(db.root / uid, uid, "compressed", 1, sha1, "jpeg", None)
    db.save_job(55, "photos", ["1", "2"])
    originals.check(OriginalsServer([("IMG_1.jpg", body["1"]), ("IMG_2.jpg", body["2"])]), db)
    assert [tuple(r) for r in db.read("SELECT uid, proof FROM files WHERE kind='original'")] == [("1", "conversion")]


def test_only_one_check_runs_at_a_time(db):
    from shutterfly_takeout.cli import only_one
    with only_one(db) as first, only_one(db) as second:
        assert first and not second
    with only_one(db) as again:
        assert again


def test_albums_are_found_without_a_library_id_from_the_browser(db):
    class Server(Shutterfly):
        def call(self, method, *params):
            if method == "album.getAlbums":
                assert params[0] == "77"
                return [[{"story": {"uid": "a1", "name": "Trip", "visible_moment_count": 1}}]]
            if method == "album.getAlbum":
                return {"moments": "x" * 9 + "0" * 15 + "1" + "x" * 252}
            if method == "getMomentCounts":
                return [{"images": 1, "videos": 0}]
            return super().call(method, *params)

    assert inventory.run(Server([{**moment("1"), "life_uid": "77"}]), db)
    assert [tuple(r) for r in db.read("SELECT album_id, uid FROM album_items")] == [("a1", "1")]


def test_catalog_lists_captions_places_and_albums(db):
    class Server:
        def call(self, method, *params):
            if method == "personTag.getPersonTags":
                return [{"uid": "p1", "name": "Ada"}]
            if method == "getLocationTags":
                raise ApiError("refused")  # names are a bonus; the rest must still be written
            assert method == "getMomentSet"
            return [{"uid": uid, "caption_text": "Grandma\u2019s 80th", "lat": "44.9", "long": "-93.2", "rating": 5,
                     "faces": [{"person_tag_uid": "p1"}, {"person_tag_uid": None}, {"person_tag_uid": "p1"}],
                     "location_taggings": [{"location_tag_uid": "x", "admin_level": 2}]}
                    for uid in params[0]]

    db.save_moments([moment("1"), moment("2", taken=-473_385_600)])
    ordinary_copy(db, "1", "red")
    db.write("INSERT INTO albums VALUES (?,?,?)", [("a1", "Trip", 1), ("a2", "Best", 1)])
    db.write("INSERT INTO album_items VALUES (?,?)", [("a1", "1"), ("a2", "1"), ("a1", "gone")])
    assert catalog.run(Server(), db)
    with open(db.root / "catalog.csv", newline="", encoding="utf-8-sig") as f:
        rows = {row["id"]: row for row in csv.DictReader(f)}
    assert rows["1"]["albums"] == "Best; Trip" and rows["1"]["caption"] == "Grandma\u2019s 80th"
    assert (rows["1"]["people"], rows["1"]["places"], rows["1"]["latitude"]) == ("Ada", "", "44.9")
    assert rows["1"]["compressed file"] == "1.jpg" and rows["2"]["taken"].startswith("1955-01-01")
    with open(db.root / "albums.csv", newline="", encoding="utf-8-sig") as f:
        assert [row["file"] for row in csv.DictReader(f)] == ["1.jpg", "1.jpg"]


def test_hourly_line_for_cron_survives_spaces_in_paths(tmp_path):
    line = schedule.cron_line(tmp_path / "My Photos")
    log = str(Path("My Photos") / "logs" / "check.log")  # written with backslashes when the tests run on Windows
    assert line.startswith("0 * * * * cd ") and "'" in line and log in line


def test_login_reads_the_clipboard_and_then_clears_it(tmp_path, mocker):
    from shutterfly_takeout import cli
    renewal(mocker, fresh())
    mocker.patch.object(cli.sys.stdin, "isatty", return_value=True, create=True)
    mocker.patch("builtins.input", return_value="")
    mocker.patch.object(cli, "clipboard", return_value=SESSION)
    cleared = mocker.patch.object(cli, "clear_clipboard")
    login = auth.Login(tmp_path)
    assert cli.login(login) and cleared.called
    assert login.session()["refresh"] == "r"
    mocker.patch.object(cli, "clipboard", return_value=None)  # a system with no clipboard tool
    assert not cli.login(login)


def test_a_saved_original_is_not_given_to_a_lookalike_on_a_second_pass(db):
    body = jpeg("red")
    db.save_moments([moment("1"), moment("2")])
    db.save_details("1", {"fileName": "IMG_1.JPG", "fileSize": 5, "sha1": "0" * 40})
    db.save_details("2", {"fileName": "IMG_1.JPG", "fileSize": 5, "sha1": hashlib.sha1(body).hexdigest()})
    ordinary_copy(db, "1", "red")
    db.save_job(55, "photos", ["1", "2"])
    originals.check(OriginalsServer([("IMG_1.jpg", body)]), db)
    assert originals.unpack_again(db) == 0
    assert [r["uid"] for r in db.read("SELECT uid FROM files WHERE kind='original'")] == ["2"]


def test_a_leftover_working_name_cannot_change_a_saved_file(db):
    red, blue = jpeg("red"), jpeg("blue")
    photo_job(db, {"1": red, "2": blue})
    originals.check(OriginalsServer([("IMG.JPG", red)]), db)
    saved = db.root / db.value("SELECT path FROM files WHERE uid='1'")
    for name in ("55-entry.part", "55-copy.part"):  # as left behind when a run is killed at the wrong moment
        os.link(saved, db.root / "incomplete" / name)
    second = db.root / "second.zip"
    with zipfile.ZipFile(second, "w") as z:
        z.writestr("IMG.JPG", blue)
    assert originals.unpack(db, 55, second) == (1, True, False)
    assert saved.read_bytes() == red


def test_a_damaged_zip_is_set_aside_and_other_jobs_still_run(db):
    red = jpeg("red")
    photo_job(db, {"1": red})
    db.save_moments([moment("9", kind="video")])
    db.save_job("v1", "videos", ["9"])
    db.write("UPDATE jobs SET requested_at = requested_at + 5 WHERE id='v1'", [()])
    video = b"\0\0\0\x14ftypqt  " + b"\0" * 500
    server = OriginalsServer([("IMG.JPG", red)], video=video, sha1=hashlib.md5(video).hexdigest())
    good, server.zip = server.zip, server.zip.replace(red[100:200], b"\xff" * 100)
    assert not originals.check(server, db)
    assert db.value("SELECT count(*) FROM files WHERE kind='original' AND uid='9'") == 1
    assert len(list((db.root / "zips").glob("*.damaged-*"))) == 1
    server.zip = good
    assert originals.check(server, db)


def test_a_copy_cut_short_never_takes_the_final_name(tmp_path, mocker):
    source, target = tmp_path / "a.part", tmp_path / "a.jpg"
    source.write_bytes(b"photo")
    mocker.patch("shutterfly_takeout.files.shutil.copyfileobj", side_effect=OSError("disk pulled"))
    with pytest.raises(OSError):
        files.copy_new(source, target)
    assert not target.exists()


def test_errors_inside_a_locked_check_are_not_disguised(db):
    from shutterfly_takeout.cli import only_one
    import sqlite3
    with pytest.raises(sqlite3.OperationalError, match="real"):
        with only_one(db):
            raise sqlite3.OperationalError("real")


def with_note(body, note):
    """The same picture with different bytes, as two exports of one photo have."""
    out = io.BytesIO()
    Image.open(io.BytesIO(body)).save(out, "JPEG", comment=note)
    return out.getvalue()


def test_a_proven_owner_later_in_the_zips_keeps_its_file(db):
    first, second = with_note(jpeg("red"), b"one"), with_note(jpeg("red"), b"two")
    assert len(first) == len(second) and first != second
    db.save_moments([moment("1"), moment("2")])
    db.save_details("1", {"fileName": "IMG_1.JPG", "fileSize": len(first), "sha1": "0" * 40})
    db.save_details("2", {"fileName": "IMG_1.JPG", "fileSize": len(second), "sha1": hashlib.sha1(second).hexdigest()})
    for uid in "12":
        ordinary_copy(db, uid, "red")
    db.save_job(55, "photos", ["1", "2"])
    assert originals.check(OriginalsServer([("IMG_1.jpg", first), ("IMG_1 (1).jpg", second)]), db)
    saved = {r["uid"]: (r["sha1"], r["proof"]) for r in db.read("SELECT * FROM files WHERE kind='original'")}
    assert saved == {"1": (hashlib.sha1(first).hexdigest(), "size"), "2": (hashlib.sha1(second).hexdigest(), "hash")}


def test_lookalikes_with_different_listings_never_share_a_file(db):
    body = with_note(jpeg("red"), b"one")
    db.save_moments([moment("1"), moment("2")])
    db.save_details("1", {"fileName": "IMG_1.JPG", "fileSize": len(body), "sha1": "0" * 40})
    db.save_details("2", {"fileName": "IMG_1.JPG", "fileSize": len(body), "sha1": "1" * 40})
    for uid in "12":
        ordinary_copy(db, uid, "red")
    db.save_job(55, "photos", ["1", "2"])
    originals.check(OriginalsServer([("IMG_1.jpg", body)]), db)
    assert db.value("SELECT count(*) FROM files WHERE kind='original'") == 0


def test_a_full_disk_keeps_the_job_open_instead_of_calling_it_finished(db, mocker):
    photo_job(db, {"1": jpeg("red")})
    server = OriginalsServer([("IMG.JPG", jpeg("red"))])
    mocker.patch.object(originals, "keep", side_effect=OSError(28, "No space left on device"))
    assert not originals.check(server, db)
    assert db.value("SELECT count(*) FROM jobs WHERE finished_at IS NULL") == 1
    mocker.stopall()
    assert originals.check(server, db)


def test_zips_keep_their_identity_when_shutterfly_reorders_them():
    link = "https://example.com/jobs/55/Archive2.zip?X-Amz-Signature=secret"
    assert originals.zip_name(55, 1, link) == "55-Archive2.zip"
    assert originals.zip_name(55, 1, "https://example.com/get/abc?sig=1") == originals.zip_name(55, 2, "https://example.com/get/abc?sig=2")
    assert originals.zip_name(55, 1, "https://example.com/get/abc") != originals.zip_name(55, 1, "https://example.com/get/abd")


def test_an_error_page_that_arrives_twice_is_not_a_video(db):
    db.save_moments([moment("9", kind="video")])
    db.save_job("v1", "videos", ["9"])
    server = OriginalsServer(video=b"Backend busy, try again later", sha1="0" * 32)
    for _ in range(3):
        assert not originals.check(server, db)
    assert db.value("SELECT count(*) FROM files") == 0


def test_error_text_never_carries_a_link_or_a_token(db, mocker):
    import requests
    from shutterfly_takeout.api import describe
    secret = "https://s3.example.com/a.mov?X-Amz-Signature=abc123"
    assert describe(requests.ConnectionError(f"Max retries exceeded with url: {secret}")) == "ConnectionError"
    assert "abc123" not in describe(OSError(f"cannot open {secret}"))
    client = Client(Tokens(), retries=0)
    jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2lnbmF0dXJl"
    mocker.patch.object(client.http, "post", side_effect=[
        Reply(200, {"result": {"success": False, "message": f"Bad value {jwt} at {secret}"}})])
    with pytest.raises(ApiError) as error:
        client.call("x")
    assert "eyJ" not in str(error.value) and "abc123" not in str(error.value)


def test_verify_notices_a_missing_or_changed_file(db, capsys):
    from shutterfly_takeout import cli
    db.save_moments([moment("1"), moment("2")])
    compressed.run(Shutterfly(bodies={"1": Response(jpeg("red")), "2": Response(jpeg("blue"))}), db)
    assert cli.verify(db)
    first, second = photos(db)
    second.unlink()
    first.write_bytes(b"x" * first.stat().st_size)
    assert not cli.verify(db)
    out = capsys.readouterr().out
    assert "missing: " in out and "changed: " in out


def test_two_downloads_cannot_run_on_one_library(db):
    from shutterfly_takeout.cli import only_one
    with only_one(db, "download") as first, only_one(db, "download") as second, only_one(db, "check") as other:
        assert first and not second and other


def test_the_same_upload_in_two_jobs_gets_its_original_both_times(db):
    body = jpeg("red")
    db.save_moments([moment("1"), moment("2")])
    for uid in "12":
        db.save_details(uid, {"fileName": "IMG_1.JPG", "fileSize": len(body), "sha1": "0" * 40})
        ordinary_copy(db, uid, "red")
    db.save_job(55, "photos", ["1"])
    db.save_job(56, "photos", ["2"])
    assert originals.check(OriginalsServer([("IMG_1.jpg", body)]), db)
    assert sorted(r["uid"] for r in db.read("SELECT uid FROM files WHERE kind='original'")) == ["1", "2"]


def test_a_large_quicktime_file_is_not_mistaken_for_an_error_page(tmp_path):
    body = b"\x3c\x00\x00\x00mdat" + b"\0" * 100  # a first block of about 1 GB starts with the byte for "<"
    assert files.receive(Response(body), tmp_path / "a.part")[2] == "mov"


def test_a_request_that_was_never_sent_holds_nothing(db):
    class SignedOut(RequestServer):
        def call(self, method, *params):
            raise auth.LoginExpired("sign in again")

    db.save_moments([moment("1"), moment("7", kind="video")])
    db.save_details("1", {"fileName": "a.jpg", "fileSize": 1, "sha1": "1" * 40})
    for ask in (request.photos, request.videos):
        with pytest.raises(auth.LoginExpired):
            ask(SignedOut(), db, pause=0)
    assert db.value("SELECT count(*) FROM jobs") == 0


def test_two_zips_with_one_name_are_both_kept(db):
    archives = [{"url": "https://x/1/photos.zip?sig=a"}, {"url": "https://x/2/photos.zip?sig=b"}]
    paths = originals.zip_paths(db, 55, archives)
    assert len(set(paths)) == 2 and "sig" not in str(paths)
    assert originals.zip_paths(db, 55, archives[::-1]) == paths[::-1]  # the order does not matter


def test_an_old_job_is_not_given_up_on_while_shutterfly_cannot_be_reached(db):
    class Offline(OriginalsServer):
        def call(self, method, *params):
            raise ApiError("gave up after 5 tries (ConnectTimeout)")

    photo_job(db, {"1": jpeg()})
    db.save_moments([moment("9", kind="video")])
    db.save_job("v1", "videos", ["9"])
    db.write("UPDATE jobs SET requested_at=?", [(time.time() - 40 * 86400,)])
    assert not originals.check(Offline(), db)
    assert db.value("SELECT count(*) FROM jobs WHERE finished_at IS NULL") == 2


def test_a_damaged_token_file_is_replaced_from_the_saved_sign_in(tmp_path, mocker):
    renewal(mocker, fresh())
    login = auth.Login(tmp_path)
    login.session_path.write_text(SESSION)
    login.token_path.write_text("")
    assert login.get().startswith("h.")


def test_a_file_that_looks_like_two_waiting_photos_goes_to_neither(db):
    body = with_note(jpeg("red"), b"one")
    db.save_moments([moment("1"), moment("2")])
    db.save_details("1", {"fileName": "IMG_1.JPG", "fileSize": len(body), "sha1": "0" * 40})
    db.save_details("2", {"fileName": "IMG_1.JPG", "fileSize": 5, "sha1": "1" * 40})
    for uid, quality in (("1", 90), ("2", 60)):  # the same picture saved twice: alike, but different files
        path = db.root / f"{uid}.jpg"
        picture("red", 32).save(path, "JPEG", quality=quality)
        db.save_file(path, uid, "compressed", path.stat().st_size, files.sha1_of(path), "jpeg", None)
    db.save_job(55, "photos", ["1", "2"])
    originals.check(OriginalsServer([("IMG_1.jpg", body)]), db)
    assert db.value("SELECT count(*) FROM files WHERE kind='original'") == 0
    assert len(list((db.root / "unmatched" / "55").iterdir())) == 1


def test_a_compressed_copy_changed_on_disk_is_not_used_as_evidence(db):
    body = jpeg("blue")
    db.save_moments([moment("1")])
    db.save_details("1", {"fileName": "IMG_1.JPG", "fileSize": len(body), "sha1": "0" * 40})
    ordinary_copy(db, "1", "red")
    picture("blue", 32).save(db.root / "1.jpg", "JPEG")  # someone swapped the file afterwards
    db.save_job(55, "photos", ["1"])
    originals.check(OriginalsServer([("IMG_1.jpg", body)]), db)
    assert db.value("SELECT count(*) FROM files WHERE kind='original'") == 0


def test_a_message_is_not_saved_as_a_photo_and_is_tried_again(db):
    db.save_moments([moment("1")])
    assert not compressed.run(Shutterfly(bodies={"1": Response(b"Service unavailable. Try again later.")}), db)
    assert not (db.root / "compressed").exists()
    assert compressed.run(Shutterfly(bodies={"1": Response(jpeg())}), db)


def test_links_are_never_stored_and_an_unclear_reply_is_not_a_refusal(db, mocker):
    from shutterfly_takeout.api import Refused, redact, without_links
    assert "sig" not in redact("see HTTPS://s3.example.com/a?sig=1 and s3://bucket/key?sig=2")
    db.save_moments([{**moment("1"), "thumb": "HTTPS://cdn.example.com/t.jpg?sig=1", "nested": [{"u": "http://x/?sig=2"}]}])
    assert "sig" not in db.value("SELECT listing FROM moments")
    assert without_links({"name": "Ada"}) == {"name": "Ada"}
    client = Client(Tokens(), retries=0)
    mocker.patch.object(client.http, "post", side_effect=[Reply(200, {}), Reply(200, {"result": {"success": False}})])
    with pytest.raises(ApiError) as unclear:
        client.call("x")
    assert not isinstance(unclear.value, Refused)
    with pytest.raises(Refused):
        client.call("x")


def test_an_old_job_stays_open_while_this_computer_cannot_save(db, mocker):
    photo_job(db, {"1": jpeg("red")})
    db.write("UPDATE jobs SET requested_at=?", [(time.time() - 40 * 86400,)])
    mocker.patch.object(originals, "keep", side_effect=OSError(28, "No space left on device"))
    assert not originals.check(OriginalsServer([("IMG.JPG", jpeg("red"))]), db)


def test_an_old_job_whose_zips_are_gone_is_closed(db):
    class Gone(OriginalsServer):
        def open_signed(self, url):
            raise ApiError("file download: HTTP 403")

    photo_job(db, {"1": jpeg("red")})
    db.write("UPDATE jobs SET requested_at=?", [(time.time() - 40 * 86400,)])
    assert originals.check(Gone([("IMG.JPG", jpeg("red"))]), db)
    assert len(db.read(request.UNREQUESTED, "image")) == 1


def test_verify_and_status_refuse_a_folder_that_is_not_a_library(tmp_path, capsys):
    from shutterfly_takeout import cli
    assert not cli.main(["verify", "--to", str(tmp_path / "typo")])
    assert not cli.main(["status", "--to", str(tmp_path / "typo")])
    assert not (tmp_path / "typo").exists()
    assert "no library" in capsys.readouterr().out


def test_schedule_refuses_a_folder_that_is_not_a_library(tmp_path, db, capsys, monkeypatch):
    from shutterfly_takeout import cli
    installed = []
    monkeypatch.setattr(schedule, "install", installed.append)
    assert not cli.main(["schedule", "--to", str(tmp_path / "typo")])
    assert not (tmp_path / "typo").exists()
    assert not cli.main(["schedule", "--to", str(db.root)])  # a library with nothing listed yet
    assert "no library" in capsys.readouterr().out and not installed
    db.save_moments([moment("1")])
    cli.main(["schedule", "--to", str(db.root)])
    assert installed == [db.root.resolve()]


def test_weaker_matching_waits_until_every_zip_has_been_read(db):
    # Item 2's file is proven by hash but sits in a second zip that arrived damaged. Item 1's file must not
    # be handed to item 2 in the meantime, however well it fits.
    first, second = with_note(jpeg("red"), b"one"), with_note(jpeg("red"), b"two")
    db.save_moments([moment("1"), moment("2")])
    db.save_details("1", {"fileName": "IMG_1.JPG", "fileSize": 5, "sha1": "0" * 40})
    db.save_details("2", {"fileName": "IMG_1.JPG", "fileSize": len(first), "sha1": hashlib.sha1(second).hexdigest()})
    ordinary_copy(db, "2", "red")
    db.save_job(55, "photos", ["1", "2"])
    good, bad = db.root / "55-1.zip", db.root / "55-2.zip"
    with zipfile.ZipFile(good, "w") as z:
        z.writestr("IMG_1.jpg", first)
    bad.write_bytes(b"not a zip")
    assert originals.unpack_all(db, 55, [good, bad], complete=True)[:2] == (0, False)
    assert originals.unpack_all(db, 55, [good], complete=False)[:2] == (0, False)  # some zips not here yet
    assert db.value("SELECT count(*) FROM files WHERE kind='original'") == 0


def test_resuming_a_batch_days_later_restarts_the_one_day_hold(db):
    db.save_moments([moment("1")])
    db.save_details("1", {"fileName": "a.jpg", "fileSize": 1, "sha1": "1" * 40})
    db.save_job("export-100", "photos", ["1"])
    db.write("UPDATE jobs SET requested_at=?", [(time.time() - 3 * 86400,)])
    with pytest.raises(ApiError):
        request.photos(RequestServer(fail_at=1, error=ApiError), db, pause=0)
    originals.check(OriginalsServer(), db)
    assert db.value("SELECT count(*) FROM jobs WHERE id='asked-100' AND finished_at IS NULL") == 1


def test_verify_reads_a_backup_without_writing_to_it(db, capsys):
    from shutterfly_takeout import cli
    db.save_moments([moment("1")])
    compressed.run(Shutterfly(bodies={"1": Response(jpeg("red"))}), db)
    (db.root / "zips").mkdir()
    for number in range(3):
        (db.root / "zips" / f"9-{number}.zip").write_bytes(b"PK broken")
    db._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    db._db.close()
    # SQLite's own scratch files (-shm, -wal) hold no saved data, and older versions touch them on any read.
    before = {p: p.stat().st_mtime_ns for p in db.root.rglob("*")
              if p.is_file() and not p.name.endswith(("-shm", "-wal"))}
    assert not cli.main(["verify", "--to", str(db.root)])
    out = capsys.readouterr().out
    assert "1 of 1 photos and videos" in out and "0 of 3 zips" in out
    assert {p: p.stat().st_mtime_ns for p in before} == before
    assert cli.main(["status", "--to", str(db.root)])


def test_a_damaged_sign_in_file_asks_for_a_new_sign_in(tmp_path):
    login = auth.Login(tmp_path)
    login.session_path.write_text("{half")
    with pytest.raises(auth.LoginExpired):
        login.get()
    assert files.safe_name("x" * 149 + " tail", None, "7") == "7_" + "x" * 149


def test_a_file_identical_to_the_items_own_download_is_its_original(db):
    # Once Shutterfly has prepared originals, the ordinary download returns the original itself.
    body = jpeg("red")
    db.save_moments([moment("1")])
    db.save_details("1", {"fileName": "IMG_1.JPG", "fileSize": len(body), "sha1": "0" * 40})
    db.save_file(db.root / "1.jpg", "1", "compressed", len(body), hashlib.sha1(body).hexdigest(), "jpeg", None)
    db.save_job(55, "photos", ["1"])
    assert originals.check(OriginalsServer([("IMG_1.jpg", body)]), db)
    assert db.value("SELECT proof FROM files WHERE kind='original'") == "direct"


def test_a_photo_without_a_trustworthy_copy_blocks_weaker_matches_for_its_name(db):
    body = jpeg("red")
    db.save_moments([moment("1"), moment("2")])
    for uid in "12":
        db.save_details(uid, {"fileName": "IMG_1.JPG", "fileSize": len(body) + int(uid), "sha1": uid * 40})
    ordinary_copy(db, "1", "red")  # item 2's copy never downloaded, so the file could be item 2's
    db.save_job(55, "photos", ["1", "2"])
    originals.check(OriginalsServer([("IMG_1.jpg", body)]), db)
    assert db.value("SELECT count(*) FROM files WHERE kind='original'") == 0


def test_a_redirect_or_a_vague_reply_never_repeats_or_releases_a_request(mocker):
    from shutterfly_takeout.api import Refused, without_links
    client = Client(Tokens(), retries=0)
    post = mocker.patch.object(client.http, "post", side_effect=[
        Reply(307), Reply(200, {"result": {"message": "Queued"}})])
    for _ in range(2):
        with pytest.raises(ApiError) as error:
            client.call("moment.downloadOriginals", 1)
        assert not isinstance(error.value, Refused)
    assert post.call_count == 2 and post.call_args.kwargs["allow_redirects"] is False
    assert "sig" not in without_links({"note": "see https://x.example/a?sig=1 for more"})["note"]


def test_two_identical_compressed_videos_are_not_an_original(db):
    body = b"\0\0\0\x14ftypqt  " + b"\0" * 500
    db.save_moments([moment("9", kind="video")])
    db.save_job("v1", "videos", ["9"])
    db.save_file(db.root / "small.mov", "9", "compressed", len(body), hashlib.sha1(body).hexdigest(), "mov", None)
    server = OriginalsServer(video=body, sha1="0" * 32)
    for _ in range(3):
        assert not originals.check(server, db)
    assert db.value("SELECT count(*) FROM files WHERE kind='original'") == 0


def test_a_failed_export_or_an_empty_details_reply_does_not_strand_photos(db):
    class Server(RequestServer):
        def call(self, method, *params):
            if method == "moment.downloadDetails":
                return {}
            if method == "moment.getDownloadMultipleJobInfo":
                return {"status": "FAILED"}
            return super().call(method, *params)

    db.save_moments([moment("1"), moment("2")])
    db.save_details("1", {"fileName": "a.jpg", "fileSize": 1, "sha1": "1" * 40})
    with pytest.raises(ApiError):
        request.photos(Server(), db, pause=0)
    assert db.value("SELECT count(*) FROM jobs") == 0
    assert db.value("SELECT details_at FROM moments WHERE uid='2'") is None


def test_a_step_three_refusal_keeps_the_download_job_but_a_dead_job_is_dropped(db):
    from shutterfly_takeout.api import Refused
    db.save_moments([moment("1")])
    db.save_details("1", {"fileName": "a.jpg", "fileSize": 1, "sha1": "1" * 40})
    db.save_job("export-100", "photos", ["1"])
    server = RequestServer(fail_at=1)  # Shutterfly says no to the originals step, for now
    with pytest.raises(Refused):
        request.photos(server, db, pause=0)
    assert db.value("SELECT id FROM jobs") == "export-100"
    assert "moment.downloadMultiple" not in [c[0] for c in server.calls]

    class Forgotten(RequestServer):
        def call(self, method, *params):
            if method == "moment.getDownloadMultipleJobInfo" and params[0] == 100:
                raise Refused("no such job")
            return super().call(method, *params)

    request.photos(Forgotten(first_job=300), db, pause=0)
    assert db.value("SELECT id FROM jobs") == "302"


def test_an_old_job_gets_more_time_when_something_arrived_but_could_not_be_read(db):
    photo_job(db, {"1": jpeg("red")})
    db.write("UPDATE jobs SET requested_at=?", [(time.time() - 40 * 86400,)])
    server = OriginalsServer([("IMG.JPG", jpeg("red"))])
    good, server.zip = server.zip, b"PK not a zip"
    assert not originals.check(server, db)  # damaged on arrival: set aside, and the job stays open
    server.zip = good
    assert originals.check(server, db)
    assert db.value("SELECT count(*) FROM files WHERE kind='original'") == 1


def test_small_things_from_the_last_review(db, mocker, tmp_path):
    assert originals.zip_name(55, 1, "https://x/a/Archive1.ZIP") == "55-Archive1.zip"
    client = Client(Tokens(), retries=0)
    mocker.patch.object(client.http, "post", side_effect=[Reply(200, {"error": "bad gateway"})])
    with pytest.raises(ApiError):
        client.call("x")
    part, target = tmp_path / "a.part", tmp_path / "a.jpg"
    part.write_bytes(b"new")
    target.write_bytes(b"")
    (tmp_path / f"a.jpg.{os.getpid()}.probe").write_bytes(b"left over")
    with pytest.raises(files.BadDownload):  # hard links work here, so the empty file is someone's, not our claim
        files.publish(part, target)
    assert target.read_bytes() == b""

    class Empty(Shutterfly):
        def call(self, method, *params):
            return {} if method == "moment.downloadDetails" else super().call(method, *params)

    db.save_moments([moment("1")])
    compressed.run(Empty(bodies={"1": Response(jpeg())}), db)
    assert db.value("SELECT details_at FROM moments") is None and len(photos(db)) == 1
