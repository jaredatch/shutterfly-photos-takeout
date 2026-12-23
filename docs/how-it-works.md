# How it works

Shutterfly Photos runs on the backend of ThisLife, a service Shutterfly bought in 2013. The website talks to it over a JSON-RPC API, and this tool makes the same calls the website does. Everything here was observed on one account in December 2026, or read in the web app's public JavaScript. Shutterfly can change any of it, so treat this as a snapshot.

The numbers come from one library of 10,228 items: 9,853 photos and 375 videos, dated 1985 to 2021.

## Signing in

API calls take a Cognito ID token, a JWT that lasts about 23 hours.

A signed-in page at `photos.shutterfly.com` exposes `$sflyAuth`. Its `refreshToken` gets new ID tokens without a browser:

```
GET https://accounts.shutterfly.com/sso/v2/tokens
Cookie: CognitoIdentityServiceProvider.<clientId>.<email, URL-encoded>.refreshToken=<value>
```

The reply is a list of tokens, including a fresh `idToken`. If the email isn't URL-encoded you get an empty 204. I don't know how long a refresh token lasts. Mine renewed without trouble for the two days the recovery took.

Calling Cognito's `InitiateAuth` directly is reported to be blocked by Shutterfly's firewall, which is why the tool borrows a browser sign-in. See `auth.py`.

## Calling the API

```
POST https://cmd.thislife.com/json?method=<method>
Content-Type: application/x-www-form-urlencoded

{"method": "<method>", "params": [<token>, ...], "headers": {"X-SFLY-SubSource": "library"}, "id": null}
```

The body is a raw JSON string despite the content type. Send `Origin` and `Referer` headers for the photos site. HTTP 200 doesn't mean success: check `result.success` and `result.message`. See `Client.call` in `api.py`.

The same API has methods that delete and edit. This tool calls only the ones listed on this page.

## Listing the library

| Method | Params after the token | Returns |
|---|---|---|
| `getMomentCounts` | none | Shutterfly's own totals: `payload[0].images` and `.videos` |
| `getPaginatedMoments` | `"start"`, `"end"`, max, `false`, `false`, `""`, `true` | A page of items, newest first |
| `album.getAlbums` | library ID, `null`, `null`, `true` | The albums |
| `album.getAlbum` | album ID, `"startupItem"`, `null`, `false`, `true`, `true` | One album, with its items packed into a string |
| `getMomentSet` | a list of item IDs | Captions, notes, coordinates, faces and place tags |
| `personTag.getPersonTags` | `null`, `"face"`, `1` | Names of tagged people |
| `getLocationTags` | none | Names of tagged places |

Things that will trip you up:

- Times are Unix seconds. A range of 1900 to 2100 works, and a much earlier start is refused.
- To page, set `end` to the returned `oldestMomentTimestamp` while `morePages` is true. Don't subtract a second, or you'll skip photos that share that second. Drop the repeats by `uid`. If the timestamp stops moving, one second holds more items than a page, so ask for a bigger page. See `list_moments` in `inventory.py`.
- Accounts older than 2013 have a library ID (`life_uid`) that differs from the account ID in the token, and the album calls need the library one. Every listed item carries it.
- An album's `visible_moment_count` is capped at 10,000. Count the items instead.
- An album's packed `moments` string has 277 characters per item, with the item ID at positions 9 to 25, padded with zeros.
- List the library, not the albums. 66 of my items were in no album at all.
- `getMomentCounts` said 9,856 photos and 377 videos. Only 9,853 and 375 could be listed, by any route I found, and the per-day counts from `getSkeleton` add up to the lower number too. I never found the other five.

## The compressed copy

`moment.downloadDetails [token, uid]` returns the file name, size, a hash and a URL.

For a photo, the name, size and hash describe the original, but the URL points at a host inside Shutterfly's network. The copy you can actually fetch is the compressed one:

```
GET https://uniim1.shutterfly.com/services/download/<encrypted_id>?cn=THISLIFE
Authorization: Bearer <token>
```

For a video, the URL from `downloadDetails` is the compressed copy, and the download URL above returns only a thumbnail.

In a 36-photo sample the compressed JPEGs were a median 4.7 times smaller than the originals. Videos are compressed much harder. My 375 originals came to 19.3 GB.

## Original videos

Originals sit in archived S3 storage. Until restored, their URL answers 403 `InvalidObjectState`.

1. `moment.unfreezeMoments [token, [uids]]`, 25 at a time.
2. Wait. A first batch of 5 took about five hours. The other 370 were all ready 3 hours 20 minutes after asking. Another project saw a slow tail of 6 to 12 hours for about 5% of videos.
3. `moment.downloadDetails [token, uid, null, null, null, null, null, true]` now returns a temporary link to the original.
4. Download it and check the hash. The field is called `sha1`, but for videos it holds an MD5. All 375 of mine matched.

Shutterfly sends a "Your Shutterfly Photos video is ready for download" email per video. Restored files are reported to stay available for about 24 hours, which is why the tool checks hourly. Asking again for a video that is still restored makes it available at once. See `check_video` in `originals.py`.

## Original photos

The website calls this "Prepare Originals". It is three calls:

| Step | Method | Params after the token |
|---|---|---|
| 1. Make a download job | `moment.downloadMultiple` | `[uid, ...]`, `null` |
| 2. Read a job | `moment.getDownloadMultipleJobInfo` | job ID |
| 3. Ask for the originals | `moment.downloadOriginals` | job ID from step 1 |

- Step 1 takes up to 500 photos and finishes within seconds. Its zips hold compressed copies and aren't worth downloading. It sends an email.
- Step 3 returns a new job ID. Step 2 on that ID shows `"originals": true` with an empty status while you wait, then `COMPLETED` with `archives`, a list of zip links. Each read issues fresh links, so the emails aren't needed.
- The dialog says originals take 7 to 14 days. Mine took about five hours.
- Shutterfly accepted 22 jobs in one afternoon, all waiting at once. Each took about 18 seconds to request.
- A 500-photo job comes back as 10 zips of 50. Inside a zip, repeated names are numbered: `IMG_0042 (2).jpg`.
- A finished job sends a second email.

I don't know how long finished originals stay downloadable. See `request.py` and `check_photos` in `originals.py`.

None of these calls can be safely repeated, since a second `downloadOriginals` queues the work and the emails again. So `request.py` writes each batch to the database before sending it, and never retries. A batch that got as far as step 1 is resumed from there on the next run. One whose answer to step 1 or step 3 was lost is held for a day and then released, because the tool can't tell whether Shutterfly queued it.

## Which file belongs to which photo

A zip gives you file names and bytes. Names repeat, and different photos can share a name and a timestamp, so matching needs more than the name. `unpack_all` in `originals.py` goes through all of a job's zips twice: first to place every file proven by hash, then for the rest, so a weaker match can't take a file whose proven owner is in a later zip. `identify` tries these in order:

1. **Hash.** The file's SHA1 equals the listed one. This held for 4,751 photos.
2. **Size.** For another 4,316, including most iPhone uploads, the listed hash matches nothing, not even Shutterfly's own original, but the size matches to the byte. I don't know what that hash is of. The tool also requires the same name, at least the full pixel dimensions, and the same picture as the compressed copy.
3. **Picture.** 144 photos, nearly all uploaded in 2015, came back at full dimensions but about half the listed size. They look recompressed on Shutterfly's side. Same checks as above, without the size.
4. **Direct.** A day after the originals above were prepared, a fresh run found that the ordinary photo download (the "compressed copy" URL) now returned the original itself, byte for byte, for all 12 photos tried. That download is fetched by item ID, so a zip file identical to it belongs to that item for certain, and the listed size shows it is the original. I don't know how long this lasts. It also means a `compressed/` folder filled after originals were prepared can hold originals.
5. **Conversion.** 642 of 838 HEIC photos came back as the same JPEG the normal download gives. The other 196 matched their listed hash, but were JPEGs too, despite the name.

"The same picture" means `likeness` in `files.py`: both images are shrunk to 32 by 32 greyscale and correlated. Of 4,748 originals already proven by hash, 4,747 scored 0.993 or higher against their compressed copy, while two burst frames taken moments apart scored 0.971. The threshold is 0.99. An earlier version compared colours instead and filed one photo under a neighbour with the same name, which is why this one exists. When a file looks like more than one waiting photo, it goes to `unmatched/` and no item gets it, even if its size fits one of them. The compressed copy is re-hashed before it is used as evidence. Several items share one file only when Shutterfly lists them identically (the same upload made twice).

The dimensions Shutterfly lists are wrong for a few items, so the shape is taken from the compressed copy.

## Storage rules

- Download to a temporary name, check the bytes, then link the file into place. A hard link refuses to replace an existing file, where a rename would overwrite it. See `publish` in `files.py`.
- Trust the bytes for the file type, not the extension.
- Keep everything: the compressed copy after the original arrives, the zips, and anything unexpected.
- Record every file in SQLite with its size, SHA1 and proof.

## Account rules

From Shutterfly's help pages, December 2026:

- An order at least every 18 months keeps an account active. Any product counts.
- Lapsed accounts are archived. Photos stay visible but can't be downloaded or shared until the next order. Shutterfly says they aren't deleted.
- Website downloads are limited to 500 items at a time.

## Dead ends

- The photo URL in `downloadDetails` points at `unifetchcloud.internal.shutterfly.com`, which isn't reachable from outside.
- The 8-parameter `downloadDetails` call that works for videos doesn't return photo originals.
- The "high resolution" zip from step 1 is no better than the normal download, and smaller for HEIC photos.
- Some compressed JPEGs carry the text `ImageProxyWorker generated proxy` or `PixSense`, but many don't, so its absence proves nothing.
- `defrostMoments` exists in the web app, but nothing there calls it. I left it alone.

## Not tested yet

- Windows and Linux, beyond the automated tests.
- A library much larger than 10,000 items.
- An account that has never placed an order, or one that is already archived.
- How long refresh tokens and finished originals last.

If you learn any of these, an issue or pull request would help the next person.
