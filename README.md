<div align="center">

# Shutterfly Photos Takeout

**Get your photos out of Shutterfly. All of them, originals included.**

[![Tests](https://github.com/jaredatch/shutterfly-photos-takeout/actions/workflows/tests.yml/badge.svg)](https://github.com/jaredatch/shutterfly-photos-takeout/actions/workflows/tests.yml)
![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue)
[![MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

[Install](#install) · [Rescue your library](#rescue-your-library) · [If something goes wrong](#if-something-goes-wrong) · [Questions](#questions)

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

Every photo and video in your library, whether or not it's in an album. The first pass saves the same compressed files the website gives you, so you're holding a copy of everything before the slow part starts. Then come the originals, which Shutterfly keeps in cold storage and prepares when asked. Albums, captions, notes, ratings, and the people and places you tagged are saved as spreadsheets. Photo books and other projects aren't included.

Photo originals come back with nothing but a file name, and a library can hold plenty of different photos called `IMG_0042.jpg`. The tool records how it confirmed each one. Anything it can't be sure of goes in a folder named `unmatched/` for you to look through, because it doesn't guess.

One catch: Shutterfly doesn't hand back HEIC files, the format iPhones use. All 838 of mine came back as JPEGs, and for 642 of them the "original" was the same file as the compressed copy.

## Before you start

Your Shutterfly account has to be active. Shutterfly archives an account that hasn't ordered anything in 18 months, and an archived account can look at its photos but can't download them. Any order brings it back, and the cheapest print counts. Yes, that means buying something to get your own photos back.

Leave room for about twice the size of your originals, because the compressed copies and Shutterfly's zip files are kept too. My 43.5 GB of originals took 75 GB. Use a drive inside the computer or plugged into it. Network drives and the tool's database don't get along, so avoid them.

Your computer should be able to stay awake for a few hours at a time. If it nods off, nothing is lost, and running the same command again picks up where it stopped.

I've only run this on a Mac. Windows and Linux pass the automated tests but haven't met a real library yet, so if you try one, please [tell me how it went](https://github.com/jaredatch/shutterfly-photos-takeout/issues).

## Install

Click the green **Code** button at the top of this page, choose **Download ZIP**, and unzip it. Move the `shutterfly-photos-takeout-master` folder into your home folder (on a Mac, Finder's Go menu has Home). On a Mac, don't leave it in Downloads, or the hourly check won't be allowed to run from there.

On a Mac, press ⌘-Space, type `Terminal` and press Return. Type `python3 --version` to check you have Python 3.9 or newer. If it isn't there, macOS offers to install Apple's developer tools, which include it. Then run:

```sh
cd ~/shutterfly-photos-takeout-master
python3 -m venv .venv
.venv/bin/pip install .
```

<details>
<summary><b>On Windows</b></summary>

Install Python 3.9 or newer from [python.org](https://www.python.org/downloads/) and tick "Add python.exe to PATH".

If unzipping left you with a folder inside a folder of the same name, move the inner one into your home folder. Then open the Start menu, type `PowerShell`, and run:

```powershell
cd ~\shutterfly-photos-takeout-master
py -m venv .venv
.venv\Scripts\pip install .
```

The commands below are written for a Mac. Wherever you see `.venv/bin/shutterfly-takeout`, type `.venv\Scripts\shutterfly-takeout` instead. Everything after it stays the same.

</details>

<details>
<summary><b>On Linux</b></summary>

Python is usually there already. On Debian or Ubuntu you may also need `sudo apt install python3-venv`. Then run the same three commands as on a Mac, in a terminal.

</details>

If you use git, `git clone https://github.com/jaredatch/shutterfly-photos-takeout.git` works just as well. The folder is then called `shutterfly-photos-takeout`, without the `-master`.

If you close the terminal window and come back later, run the `cd` line again before anything else. The tool's own messages shorten its name to just `shutterfly-takeout`, so put `.venv/bin/` in front when you type one of those (`.venv\Scripts\` on Windows).

Everything is saved to a folder called `Shutterfly-Takeout` in your home folder. To use another folder or drive, add `--to /path/to/folder` to the end of every command, `schedule` included. On a Mac you can type `--to ` and drag the folder into the Terminal window to fill in the path. If you type a path with spaces in it, put quotes around it. I kept my library in my home folder, so the hourly check hasn't been tried with one on an external drive.

## Rescue your library

Any step can be stopped with Ctrl-C and run again, and it picks up where it left off.

### 1. Sign in

```sh
.venv/bin/shutterfly-takeout login
```

This walks you through it: sign in to Shutterfly in Chrome, Edge or Firefox (not Safari), paste one line into the browser's console, then come back and press Enter. The tool reads your sign-in from the clipboard.

Your browser may warn you about pasting things into the console, and it's right to. Type the phrase it asks for. This line copies your Shutterfly sign-in to the clipboard and does nothing else.

What it copies works like a password for your photos. It's saved on your computer in a file only your user account can read, and it's sent to Shutterfly and nowhere else. The file isn't encrypted, so [delete it when you're done](#8-finish-up). The sign-in renews itself, and you shouldn't have to do this twice.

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

It downloads two files at a time and prints progress every 100. Mine took a little over an hour. To try it on a few photos first, add `--limit 20` to the end. When you're happy, run it again without `--limit 20` to get the rest, and wait for it to say `still missing 0` before moving on.

### 4. Turn on the hourly check

```sh
.venv/bin/shutterfly-takeout schedule
```

This collects originals as Shutterfly gets them ready, so you don't have to keep watch. That matters most for videos, which are only available for about a day once restored.

On a Mac it runs every hour while the Mac is awake and you're logged in. On Windows it prints a command to paste into Command Prompt (not PowerShell), and on Linux a line to add with `crontab -e`.

### 5. Ask for the originals

If you have videos, ask for them first. If you don't, this just says so.

```sh
.venv/bin/shutterfly-takeout request-videos
```

Shutterfly emails you once for every video as it becomes ready. I got more than 300 of those. You can ignore them all. My videos were ready about three and a half hours later.

Then ask for the photos. There's no need to wait for the videos.

```sh
.venv/bin/shutterfly-takeout request-photos
```

This means more email. Shutterfly takes photos in batches of 500 and emails you about twice per batch: once straight away with a link to compressed copies, and again when the originals are ready. My 9,853 photos brought about 44 emails. You don't need to click anything in them. Shutterfly's notice says to allow 7 to 14 days. My photos were ready in about 5 hours.

If a request gets cut off, run the same command again. It picks up any batch it had started and never sends one twice. If it can't tell whether Shutterfly got a batch, it waits a day before letting those be asked for again.

### 6. Collect

The hourly check picks up whatever is ready, so mostly you wait. To see how it's going:

```sh
.venv/bin/shutterfly-takeout status
```

To fetch whatever is ready right now instead of waiting for the next hour, run `.venv/bin/shutterfly-takeout check`.

Keep going until `status` says "Every item has its original." If some items have no original, `status` tells you which command asks again, and anything that arrived but couldn't be matched is in `unmatched/`.

### 7. Save captions and albums

```sh
.venv/bin/shutterfly-takeout catalog
```

You get `catalog.csv` (one row per photo or video) and `albums.csv` (one row per photo per album). Both open in Excel or Numbers. Do it before you let the account lapse, because none of this is inside the photo files.

### 8. Finish up

Turn the hourly check off:

```sh
.venv/bin/shutterfly-takeout unschedule
```

On a Mac that stops it. On Windows and Linux it prints the command that does.

Then delete the saved sign-in. On a Mac or Linux:

```sh
rm -r ~/.config/shutterfly-takeout
```

On Windows, in PowerShell:

```powershell
Remove-Item -Recurse ~\.config\shutterfly-takeout
```

After you copy the whole folder to another drive, you can confirm nothing was damaged on the way (no sign-in needed):

```sh
.venv/bin/shutterfly-takeout verify --to /path/to/the/copy
```

It reads every photo, video and zip again and compares them with what was recorded when they were saved. Files in `unmatched/` aren't covered.

Once you've checked your import and made a second backup, `compressed/` and `zips/` are yours to delete. The tool won't do it for you.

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

## If something goes wrong

- **"Sign-in needed"**: run `login` again. Nothing saved is lost.
- **"Stopped: ..."**: usually Shutterfly or your connection having a bad moment. Run the same command again.
- **Originals never arrived**: a video request is closed after three days and a photo request after thirty. `status` shows what has no original, and `request-videos` or `request-photos` asks again for only those.
- **The console line gives an error**: wait for your photos to finish loading on the page, and check that the address bar says `photos.shutterfly.com` or `photos3.shutterfly.com`.

For anything else, [open an issue](https://github.com/jaredatch/shutterfly-photos-takeout/issues). Shutterfly can change how this works at any time, and an issue is how I'll find out. Please leave your sign-in, anything the console line copied, and any download links out of it. They work like a password.

## Questions

<details>
<summary>Could this get my Shutterfly account in trouble?</summary>

It makes the same requests the website makes, two downloads at a time, and I saw no warnings or limits on mine. That's one account, though, and Shutterfly doesn't publish any of this, so I can't promise.

</details>

<details>
<summary>Do I need to put everything in one album first?</summary>

No. It lists your whole library directly, and albums are only read so they can go in the spreadsheet. I'd painstakingly put everything into one big album, 500 photos at a time, before I knew that. It missed 68 of them.

</details>

<details>
<summary>How does it know which original goes with which photo?</summary>

About half of mine were proven by a checksum Shutterfly lists for each item. The rest were confirmed by size, name, and a comparison of the picture itself against the compressed copy from step 3. A file that can't be confirmed goes to `unmatched/` and is reported. If a later version gets better at matching, `.venv/bin/shutterfly-takeout check --again` goes through the zips you already have without contacting Shutterfly. The full rules are in [how it works](docs/how-it-works.md#which-file-belongs-to-which-photo).

</details>

<details>
<summary>Does my computer have to stay on the whole time?</summary>

No, but it has to be awake to download anything. The videos are the part not to sleep through, since they're only available for about a day once restored. If you miss some, `request-videos` asks again for only those.

</details>

<details>
<summary>Can I close my Shutterfly account afterward?</summary>

That's your call. I'd keep it until the originals are imported somewhere, you've looked through them, and there's a second backup. After that, Shutterfly has nothing of yours left to hold hostage.

</details>

## How it works

[docs/how-it-works.md](docs/how-it-works.md) has the API calls, what I learned about originals, and the dead ends. It's for anyone who wants to build on this or check my work.

## Credits

This started from [JoshBurke/Shutterfly-Album-Downloader](https://github.com/JoshBurke/Shutterfly-Album-Downloader), which showed the API could be driven from a script. The way to restore videos comes from [rickyolivarez/shutterly-download-claude](https://github.com/rickyolivarez/shutterly-download-claude), and [jordanpatton/shutter-cli](https://github.com/jordanpatton/shutter-cli) documents sign-in renewal and careful paging. If you'd rather go straight to Google Photos, look at [Austin37AF/shutterfly-image-downloader](https://github.com/Austin37AF/shutterfly-image-downloader).

## License

[MIT](LICENSE). This is an independent project with no connection to Shutterfly. Use it on your own account.
