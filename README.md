<div align="center">

# Shutterfly Photos Takeout

**Get your photos out of Shutterfly. All of them, originals included.**

[![Tests](https://github.com/jaredatch/shutterfly-photos-takeout/actions/workflows/tests.yml/badge.svg)](https://github.com/jaredatch/shutterfly-photos-takeout/actions/workflows/tests.yml)
![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue)
[![MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

</div>

I had 10,228 family photos and videos in Shutterfly, some going back over a decade. Back when it was ThisLife, before Shutterfly acquired it and subsequently made it awful.

Very quickly it became clear my photos, which didn't exist anywhere but in Shutterfly, were effectively held hostage. Shutterfly has no "download all" feature. You can download up to 500 photos at a time, but that gives you shrunken and compressed photos.

So that would be 21 rounds of selecting 500 photos at a time and clicking download, only to end up with the worse copy of everything. Enshittification at its best.

This tool was my solution, the get-out-of-jail-free card for all my irreplaceable photos. It saves your whole Shutterfly Photos library to your own computer, then (and most importantly) gets Shutterfly to hand back the original files too. All 10,228 of mine came back, 43.5 GB of originals. The numbers on this page come from that one run.

It only reads from your account and asks Shutterfly to prepare downloads. Nothing there is deleted or changed, and on your disk it never overwrites or removes a photo.

You do have to type commands into a terminal, which sounds worse than it is. Every command is here to copy and paste, and any step can be stopped and picked up later. Most of the time goes to waiting on Shutterfly: mine took about fourteen hours from the first download to the last original.

At the end of the day, I decided to make this project public just in case it can help anyone else liberate their photos from Shutterfly.

Unofficial. Not affiliated with Shutterfly, obviously.

## What you get

**Every photo and video, whether or not it's in an album.** The first pass saves the same compressed files the website gives you, so you're holding a copy of everything before the slow part starts.

**The originals.** Shutterfly keeps them in cold storage and prepares them when asked. Its own notice says 7 to 14 days. Mine were ready in about 5 hours.

**What isn't stored inside the files.** Albums, captions, notes, ratings, and the people and places you tagged, saved as spreadsheets.

**Proof.** Photo originals come back with nothing but a file name, and a library can hold plenty of different photos called `IMG_0042.jpg`. The tool records how it confirmed each one. Anything it can't be sure of goes in a folder named `unmatched/` for you to look through, because it doesn't guess.

## Before you start

Your Shutterfly account has to be active. Shutterfly archives an account that hasn't ordered anything in 18 months, and an archived account can look at its photos but can't download them. Any order brings it back, and the cheapest print counts. Yes, that means buying something to get your own photos back.

Leave room for about twice the size of your originals, because the compressed copies and Shutterfly's zip files are kept too. My 43.5 GB of originals took 75 GB. Use a drive plugged into the computer. Network drives and the tool's database don't get along, so avoid them.

Your computer should be able to stay awake for a few hours at a time. If it nods off, nothing is lost, and running the same command again picks up where it stopped.

Last, you need Python 3.9 or newer:

- **Mac:** press ⌘-Space, type `Terminal` and press Return, then type `python3 --version`. If Python isn't there, macOS offers to install Apple's developer tools, which include it.
- **Windows:** install it from [python.org](https://www.python.org/downloads/) and tick "Add python.exe to PATH".
- **Linux:** Python is usually there already. On Debian or Ubuntu you may also need `sudo apt install python3-venv`.

I've only run this on a Mac. Windows and Linux pass the automated tests but haven't met a real library yet, so if you try one, please [tell me how it went](https://github.com/jaredatch/shutterfly-photos-takeout/issues).

## Install

Click the green **Code** button at the top of this page, choose **Download ZIP**, and unzip it. Move the `shutterfly-photos-takeout-master` folder into your home folder (on a Mac, Finder's Go menu has Home). On a Mac, don't leave it in Downloads, or the hourly check won't be allowed to run from there.

Then, in Terminal on a Mac or Linux:

```sh
cd ~/shutterfly-photos-takeout-master
python3 -m venv .venv
.venv/bin/pip install .
```

On Windows, open the Start menu, type `PowerShell`, and run:

```powershell
cd ~\shutterfly-photos-takeout-master
py -m venv .venv
.venv\Scripts\pip install .
```

If you use git, `git clone https://github.com/jaredatch/shutterfly-photos-takeout.git` works just as well. The folder is then called `shutterfly-photos-takeout`, without the `-master`.

The commands below are written for a Mac. On Windows, type `.venv\Scripts\shutterfly-takeout` wherever you see `.venv/bin/shutterfly-takeout`. The tool's own messages say just `shutterfly-takeout`, so add the same prefix to those.

If you close the terminal window and come back later, run the `cd` line again before anything else.

Everything is saved to a folder called `Shutterfly-Takeout` in your home folder. To use another folder or drive, add `--to /path/to/folder` to the end of every command. On a Mac you can type `--to ` and drag the folder into the Terminal window to fill in the path.

## Rescue your library

Any step can be stopped with Ctrl-C and run again, and it picks up where it left off.

### 1. Sign in

```sh
.venv/bin/shutterfly-takeout login
```

This walks you through it: sign in to Shutterfly in Chrome, Edge or Firefox, paste one line into the browser's console, then come back and press Enter. The tool reads your sign-in from the clipboard.

Your browser may warn you about pasting things into the console, and it's right to. Type the phrase it asks for. This line copies your Shutterfly sign-in to the clipboard and does nothing else.

What it copies works like a password for your photos. It's saved on your computer in a file only your user account can read, and it's sent to Shutterfly and nowhere else. The file isn't encrypted, so [delete it when you're done](#when-youre-finished). The sign-in renews itself, and you shouldn't have to do this twice.

### 2. List everything

```sh
.venv/bin/shutterfly-takeout inventory
```

Listing my 10,000 items took under a minute. It checks what it found against Shutterfly's own totals. If Shutterfly's number is a handful higher, you've met the same mystery I did: it counted five more items than it would list or show anywhere. I never found them.

### 3. Save the compressed copy

```sh
.venv/bin/shutterfly-takeout download
```

This is the long, boring step, and it's the one that makes everything after it safe. You end up with a copy of your whole library, and the tool later uses these copies to confirm which original belongs to which photo.

It downloads two files at a time and prints progress every 100. Mine took a little over an hour. To try it on a few photos first, add `--limit 20` to the end.

### 4. Ask for original videos

No videos? Skip to step 5.

```sh
.venv/bin/shutterfly-takeout request-videos
.venv/bin/shutterfly-takeout schedule
```

Restored videos only stay available for about a day, so turn on the hourly check right after you ask. Mine were ready about three and a half hours later.

Shutterfly emails you once for every video as it becomes ready. I got more than 300 of those. You can ignore them all.

On a Mac, `schedule` sets up the hourly check for you, and it runs whenever the Mac is awake and you're logged in. On Linux it prints a line to add to your crontab, and on Windows a command to paste into Command Prompt (not PowerShell).

### 5. Ask for original photos

```sh
.venv/bin/shutterfly-takeout request-photos
```

This step means more email. Shutterfly takes photos in batches of 500 and emails you about twice per batch: once straight away with a link to compressed copies, and again when the originals are ready. My 9,853 photos brought about 44 emails. You don't need to click anything in them.

If you skipped step 4, run `.venv/bin/shutterfly-takeout schedule` now, so the hourly check is on.

If this step gets cut off, run it again. It finishes any batch it had started and won't ask for the same one twice.

### 6. Collect

The hourly check picks up whatever is ready, so mostly you wait. To look in on it:

```sh
.venv/bin/shutterfly-takeout check
.venv/bin/shutterfly-takeout status
```

You're done when `status` says "Every item has its original." A check that ends with "Nothing left waiting" only means no request is still open. If some items have no original, `status` tells you which command asks again, and anything that arrived but couldn't be matched is in `unmatched/`.

Then turn the hourly check off:

```sh
.venv/bin/shutterfly-takeout unschedule
```

On a Mac that stops it. On Windows and Linux it prints the command that does.

### 7. Save captions and albums

```sh
.venv/bin/shutterfly-takeout catalog
```

You get `catalog.csv` (one row per photo or video) and `albums.csv` (one row per photo per album). Both open in Excel or Numbers. Do it before you let the account lapse, because none of this is inside the photo files.

## Where things end up

| Folder or file | What's in it |
|---|---|
| `originals/2019/` | The original files, by the year they were taken. This is the folder to import into Photos, Google Photos or wherever they're going next. |
| `compressed/2019/` | The compressed copies from step 3. Kept even after the original arrives. |
| `zips/` | The zip files of originals, exactly as Shutterfly sent them. |
| `unmatched/` | Anything that arrived but couldn't be tied to a photo with confidence. |
| `catalog.csv`, `albums.csv` | Albums, captions, notes, people and places. |
| `library.sqlite` | The tool's own record of every item and file. |

You'll also see `logs/`, `incomplete/` and a few `.lock` files. Those are the tool's working files and are normal.

File names start with Shutterfly's ID for the item, like `1234567890123456_IMG_0042.jpg`, so two different photos with the same name can't collide. Each file's modified date is set to the day the photo was taken, which helps with photos that carry no date inside. 329 of mine didn't.

After you copy the folder to another drive, you can confirm nothing was damaged on the way:

```sh
.venv/bin/shutterfly-takeout verify --to /path/to/the/copy
```

It reads every photo and video again and compares it with what was recorded when it was saved, then reads through each zip. Files in `unmatched/` aren't covered.

### When you're finished

Once you've checked your import and made a second backup, `compressed/` and `zips/` are yours to delete. The tool won't do it for you.

Delete the saved sign-in too. On a Mac or Linux:

```sh
rm -r ~/.config/shutterfly-takeout
```

On Windows, in PowerShell:

```powershell
Remove-Item -Recurse ~\.config\shutterfly-takeout
```

## Questions

**Could this get my Shutterfly account in trouble?**
It makes the same requests the website makes, two downloads at a time, and I saw no warnings or limits on mine. That's one account, though, and Shutterfly doesn't publish any of this, so I can't promise.

**Do I need to put everything in one album first?**
No. It lists your whole library directly, and albums are only read so they can go in the spreadsheet. I'd painstakingly put everything into one big album, 500 photos at a time, before I knew that. It missed 68 of them.

**How does it know which original goes with which photo?**
About half of mine were proven by a checksum Shutterfly lists for each item. The rest were confirmed by size, name, and a comparison of the picture itself against the compressed copy from step 3. A file that can't be confirmed goes to `unmatched/` and is reported. If a later version gets better at matching, `.venv/bin/shutterfly-takeout check --again` goes through the zips you already have without contacting Shutterfly. The full rules are in [how it works](docs/how-it-works.md#which-file-belongs-to-which-photo).

**Why did my HEIC photos come back as JPEGs?**
Shutterfly doesn't hand HEIC files back. All 838 of mine came back as JPEGs, and for 642 of them the "original" was the same file as the compressed copy. Nothing better is on offer.

**Does my computer have to stay on the whole time?**
No, but it has to be awake to download anything. The videos are the part not to sleep through, since they're only available for about a day once restored. If you miss some, `request-videos` asks again for only those.

**Does it save photo books and other projects?**
No. It saves photos and videos, plus their albums, captions and tags.

**Can I close my Shutterfly account afterward?**
That's your call. I'd keep it until the originals are imported somewhere, you've looked through them, and there's a second backup. After that, Shutterfly has nothing of yours left to hold hostage.

## If something goes wrong

- **"Sign-in needed"**: run `login` again. Nothing saved is lost.
- **"Stopped: ..."**: usually Shutterfly or your connection having a bad moment. Run the same command again.
- **Originals never arrived**: a video request is closed after three days and a photo request after thirty. `status` shows what has no original, and `request-videos` or `request-photos` asks again for only those.
- **The console line gives an error**: wait for your photos to finish loading on the page, and check that the address bar says `photos.shutterfly.com` or `photos3.shutterfly.com`.

For anything else, [open an issue](https://github.com/jaredatch/shutterfly-photos-takeout/issues). Shutterfly can change how this works at any time, and an issue is how I'll find out.

## How it works

[docs/how-it-works.md](docs/how-it-works.md) has the API calls, what I learned about originals, and the dead ends. It's for anyone who wants to build on this or check my work.

## Credits

This started from [JoshBurke/Shutterfly-Album-Downloader](https://github.com/JoshBurke/Shutterfly-Album-Downloader), which showed the API could be driven from a script. The way to restore videos comes from [rickyolivarez/shutterly-download-claude](https://github.com/rickyolivarez/shutterly-download-claude), and [jordanpatton/shutter-cli](https://github.com/jordanpatton/shutter-cli) documents sign-in renewal and careful paging. If you'd rather go straight to Google Photos, look at [Austin37AF/shutterfly-image-downloader](https://github.com/Austin37AF/shutterfly-image-downloader).

## License

[MIT](LICENSE). This is an independent project with no connection to Shutterfly. Use it on your own account.
