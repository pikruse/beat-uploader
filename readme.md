# Runout

Runout does what comes after the beat is made. It's a free desktop app for Mac and Windows.

- **Beats:** makes a video that moves with your beat, and uploads or schedules it to YouTube and BeatStars.
- **Reels:** schedules vertical videos to Instagram, TikTok and YouTube Shorts through Buffer.
- **Ableton ↔ FL:** turns an Ableton Live project into an FL Studio one, or the other way around, with
  the notes, samples, mixer and plugin settings.

![Runout rendering a beat, with two more ready to upload](docs/beats.jpg)

**Contents:** [Install](#install) · [Set up](#set-up) · [Beats](#beats) · [Reels](#reels) ·
[Ableton ↔ FL](#ableton--fl) · [Your files and logins](#your-files-and-logins) ·
[If something goes wrong](#if-something-goes-wrong) · [For developers](#for-developers) · [License](#license)

## Install

Click the file for your computer to download the newest version.

| Your computer | Download | Needs |
|---|---|---|
| Mac with an M-series chip | [`Runout-apple-silicon.pkg`](https://github.com/pikruse/runout/releases/latest/download/Runout-apple-silicon.pkg) | macOS 13.5 or newer |
| Mac with an Intel chip | [`Runout-intel.pkg`](https://github.com/pikruse/runout/releases/latest/download/Runout-intel.pkg) | macOS 13.5 or newer |
| Windows | [`Runout-Setup.exe`](https://github.com/pikruse/runout/releases/latest/download/Runout-Setup.exe) | Windows 10 or 11, 64-bit |

Not sure which Mac you have? Open the Apple menu and choose **About This Mac**. "Chip: Apple M…" means M-series.

Runout is free and isn't signed with a paid Apple or Microsoft certificate. That's why your computer warns you
the first time. The steps below get you past it once.

### Mac

1. Double-click the `.pkg` file. macOS says it couldn't check it for malware. Click **Done**, not Move to Trash.
2. Open **System Settings → Privacy & Security** and scroll down to the message about Runout. Click **Open Anyway**.
3. Enter your password, then follow the installer.
4. Open **Runout** from Applications. This time there's no warning.

The first time you use a folder, macOS may ask whether Runout can access it. Click **Allow**, or it can't read or
save projects there.

### Windows

1. If your browser holds the download back, choose **Keep**.
2. Double-click `Runout-Setup.exe`. When "Windows protected your PC" shows, click **More info**, then **Run anyway**.
3. Follow the installer. You don't need an administrator password.
4. Open **Runout** from the Start menu.

If Runout says WebView2 is missing, install it from the page that opens, then start Runout again. Windows 11 has it
built in.

### Update or remove

- **Update:** install the newer version over the old one. Your settings and logins stay.
- **Remove on a Mac:** drag Runout from Applications to the Trash.
- **Remove on Windows:** **Settings → Apps → Installed apps → Runout → Uninstall**.

Removing the app leaves your settings behind. [Your files and logins](#your-files-and-logins) says where they are.

### Coming from Beat Uploader

Runout is Beat Uploader's new name. Quit Beat Uploader, then open Runout. The first time, it brings over your logins,
settings, waiting reels and learned plugins, and opens one browser tab to fetch the choices you made on the old page.
If something is missing, run `Runout.command` from the old project folder once. The old `.env` file isn't read anymore.

## Set up

Rendering videos and converting projects work right away. The rest needs an account, and you only connect what you use.

Start in **Settings**, at the top right. Add your producer name, your socials and email for video descriptions, and the
hashtags you want under every YouTube video.

### YouTube

YouTube only lets an app upload through a Google Cloud project. Runout uses your own, which is free:

1. Go to the [Google Cloud Console](https://console.cloud.google.com) and make a project. Any name works.
2. Search for **YouTube Data API v3** and click **Enable**.
3. Open **Google Auth Platform** and fill in the app name and your email. Choose **External** as the audience.
4. Under **Audience**, add your own Google account as a **test user**.
5. Under **Clients**, click **Create client**, choose **Desktop app**, and download the JSON file.
6. In Runout, open **Settings → YouTube**, click **Choose client file** and pick that file.

The first upload opens your browser so you can sign in to Google. Google calls the app unverified, because it's your
own project. While the project is in testing, Google asks you to sign in again every 7 days.

Until YouTube is set up, Runout renders your beats and keeps the videos on your computer.

### BeatStars

1. Install [Google Chrome](https://www.google.com/chrome/) if you don't have it.
2. In the **Beats** tab, click **Connect BeatStars** and log in. The window closes itself when you're connected.

BeatStars has no official way for apps to upload, so Runout works BeatStars Studio in Chrome for you. Their terms limit
automated tools, so using this is your call. To leave it out, untick **Publish beats that have no link yet**.

### Buffer, for reels

1. Make a [Buffer](https://buffer.com) account and connect Instagram (a business or creator account), TikTok and YouTube.
2. [Create an API key](https://publish.buffer.com/settings/api).
3. Paste it into **Settings → Buffer**.

## Beats

![A video in its calm intro and in the drop](docs/video.jpg)

1. Drop your beats anywhere in the window. mp3, wav, flac, aiff, m4a and ogg work.
2. Check each beat's BPM, producers and tags. An empty BPM is detected for you, and so is the key.
3. Set publish times, or leave them empty to publish right away.
4. Click **Upload**. Beats are done one at a time.

**Name files like `NightDrive 140 pk.mp3`** and Runout fills in the name, BPM and producer.

- **Scheduling:** set *First beat* and *Days between*, then *Apply to all beats*. **Continue my schedule** starts after
  your last scheduled YouTube video, at the same time of day. The first time, Google asks for permission to read your
  schedule. Scheduled beats upload as private, and YouTube publishes them at their time.
- **Tags and titles:** *Tags for every beat* fills in all of them, and you can change single beats. The shared tags start
  empty every time you open Runout. The YouTube title is written for you until you edit it.
- **Several producers:** separate them with commas. `pk, frankii` becomes "prod pk and frankii".
- **BeatStars:** beats without a link are published there first, with title, BPM and key, and the new link goes into the
  YouTube description. BeatStars fills in genre, moods and prices from your account. It needs 320 kbps mp3s, so other
  files are converted.
- **Your own links:** copy several BeatStars links, one per line, and paste them into the first beat's link box. They
  fill in from top to bottom.
- **Leave it running:** you can minimize Runout. Your computer stays awake until it's done, and a notification tells you
  about each beat. If you close the window too early, it asks first.
- **If one fails:** click *Retry*. A finished render isn't made again.
- **Only want the video?** Tick *Render only, don't upload*. Videos are in `Movies/Runout` on a Mac and `Videos\Runout`
  on Windows.

### What's in the video

- **Song structure:** intros, drops and breakdowns are found from the low end
  (`AudioAnalyzer._analyze_structure`). Drops switch the look exactly on a
  kick, after a short wind-up. The camera changes shot on every section and
  every 8 bars.
- **First seconds:** the beat name opens large, then settles bottom-left.
- **Progress bar:** the whole beat's loudness along the bottom, so viewers can
  see the next drop coming.
- **On-screen prompts** (*Show prompts*), a few
  seconds each: "Purchase or lease" ~8 s after the first drop (only if the beat
  has a link), "Who would you hear on this?" in the first breakdown,
  "Subscribe" for the last 9 s. Beats under 45 s get none. Wording and timing:
  `_prompts` in `src/pipeline.py`.
- **Thumbnail:** a drop frame with the beat name as large as it fits, saved
  next to the mp4 as `.jpg` and set on YouTube after the upload. YouTube only
  allows custom thumbnails on phone-verified channels
  (https://www.youtube.com/verify); without that the upload still succeeds and
  the log says so.

## Reels

1. Drop finished vertical videos: mp4, mov, m4v or webm.
2. Write the caption for all of them, and change single ones where you like.
3. Set the times, then click **Schedule**.

Each video is uploaded to Buffer once and scheduled on every channel you picked. Buffer publishes them, so your computer
can be off by then.

- **Per reel:** caption (follows the default caption, `{name}` = reel name,
  until you edit it), Instagram mode, ManyChat keyword, publish time,
  YouTube title (defaults to the reel name). Blank publish time = right
  after upload.
- **Instagram:** *Reel*, *Trial Reel — auto-share* (Instagram shows it to
  followers if it does well), *Trial Reel — manual share* (you share it
  from the app), or *Reel + Trial copy*: the same video posted twice, a
  normal Reel for followers plus a trial copy for non-followers (optionally
  N hours later). Set the default in the options; change single reels in
  their row.
- **Collaborators:** the *IG collabs* box takes up to 5 Instagram usernames.
  They get a collab invite and the post shows on their profile once they
  accept. Instagram doesn't allow collaborators on trial Reels, so with
  *Reel + Trial copy* they go on the normal Reel only. For plain @mentions
  (any platform), type them in the caption.
- **ManyChat:** give a reel a keyword and the call to action
  (`Comment "{keyword}" and I'll DM you the link 📩`) is added to its
  Instagram caption (tick the box to add it on TikTok/YouTube too). In
  ManyChat, make one Instagram automation per keyword with the trigger
  *User comments on your Post or Reel → Any Post or Reel*. That covers every
  scheduled Reel, trial Reels included, with no per-post setup. Posts are
  auto-published (not Buffer reminders), which ManyChat and trial Reels need.
- **Scheduling:** *First reel* + a gap in days *or hours* → *Apply to all reels*.
- **Buffer's limit:** each channel can hold only so many scheduled posts
  (10 on the free plan; *Reel + Trial copy* uses 2 Instagram slots). The
  blocks under each channel show used slots, the ones this batch needs, and
  what's free. *If Buffer runs out of slots*:
  - A reel goes to Buffer **all or nothing**: only when every platform it
    needs has room, so IG / TikTok / YouTube always line up. With *Reel +
    Trial copy* that's at most 5 reels in Buffer at a time on the free plan.
    A note above the button says how many of these reels fit.
  - **Hold the rest** (default): reels that don't fit stay in the app as "waiting for
    Buffer slot" and are sent, earliest first, as soon as earlier posts go
    out. Keep Runout open for that. If you quit, they resume the next time you
    open it. If the computer is asleep
    past a reel's publish time, that reel posts a few minutes after it wakes.
  - **Send only what fits:** the rest stay in the list — press *Schedule*
    again later.
  `python buffer_uploader.py --channels` also shows how full each channel is.
- **Daily limits:** separately, Buffer caps posts per day for each network
  (YouTube: 1 a day). A reel whose day is already taken is refused as a whole
  with "pick another day" — change its publish time and press *Schedule*
  again. It never holds up reels on other days.
- **Test run:** tick *Save as drafts* — posts land in Buffer as
  drafts and nothing publishes.
- **Retry:** if one platform fails, *Retry* redoes only that platform and reuses
  the upload.
- Buffer limits: 1 GB per video; on the free plan 600 API calls/day
  (a reel = about 3–5 calls).

## Ableton ↔ FL

![An FL project converted to Ableton Live](docs/projects.jpg)

1. Drop a project from either program. Runout works out the direction.
2. Click **Convert**.
3. Click **Open in Live** or **Open in FL Studio**.

Conversions go to your Downloads folder unless you type another one. An earlier conversion is never overwritten.

- **Extract an Ableton zip before opening it.** From inside the zip, Live can't find the samples.
- **Missing samples:** list your kit folders under *Also look in these folders* and press *Look for the samples again*.
- **What didn't carry over** is in the project's `Conversion report.md`, track by track.

### FL to Ableton

Drop a zip (*File → Export → Zipped loop package*) or a single `.flp`. You get a Live 12
project with one set per FL arrangement.

- **Tracks:** each channel is a track, and playlist audio gets one track per mixer insert
  and row. An insert with one source folds into that track, one with several becomes a
  group, and one that others send to becomes a return.
- **Samplers** become Simplers: One-Shot, or Classic where hits ring into each other or the
  channel has a volume envelope. Slide notes become pitch bends inside the notes they slide.
- **Audio clips** keep their trim, stretch, pitch, gain and fades, and can still be edited.
- **Plugins:** VST3, Audio Unit and VST2 settings all move to the plugin's VST3, because
  most makers store the same settings in each. Where that isn't possible the plugin is
  listed, and an Audio Unit's settings are saved as an `.aupreset`.
- **Effects:** Fruity Parametric EQ 2 becomes EQ Eight (close, not identical). FL's other
  effects are listed to rebuild. A plugin mixed below 100% goes in a rack with a dry and a
  wet chain.
- **Automation:** volume, pan, sends, tempo, and an effect's mix or on/off switch. Plugin
  knobs aren't carried over.
- **Muted clips** are deactivated clips in Live. Channels the arrangement never plays are left out.

### Ableton to FL

Drop the project folder, a zip of it, or a single `.als`. In Live, run *File → Collect All
and Save* first, so samples from other folders come along. A Live Pack (`.alp`) can only be
opened by Live: double-click it to unpack it, then drop the folder.

- **Several sets in one folder:** pick one in its row, newest first. `Backup` is ignored.
- **Plugins:** VST3 settings are copied exactly. *Learn my plugins* reads your own
  FL projects (read-only) to see how FL stores each plugin you use, and keeps that
  in Runout's data folder. Plugins it hasn't
  seen get a generic record. Ones that aren't installed are listed; install them
  and reopen the project, their settings are kept.
- **Doesn't carry over:** Ableton's own devices, Max for Live, automation and
  sidechain routing.
- **How it plays the same:** loops and trims become patterns that hold exactly what
  is heard, and each audio clip is rendered with its warp, pitch, gain and fades.

### Levels

Both directions match the programs' own faders, sampler volumes and clip gains. FL plays
sampler and plugin channels below their original level by default (8.2 and 2.2 dB, per its
manual), and the converter accounts for that. FL's faders stop at about +5.6 dB and Live's
at +6 dB; louder tracks are capped and listed.

## Your files and logins

Runout has no account and no server of its own, and it doesn't track you. Files only go to the services you connect.

| What | Mac | Windows |
|---|---|---|
| Settings and logins | `~/Library/Application Support/Runout` | `%LOCALAPPDATA%\Runout` |
| Videos | `~/Movies/Runout` | `Videos\Runout` |
| Converted projects | `~/Downloads` | `Downloads` |
| Log | `~/Library/Logs/Runout.log` | `%LOCALAPPDATA%\Runout\Runout.log` |

Your Buffer key and Google and BeatStars logins are in the first folder, readable only by your own user account. Don't
share that folder. To start over, quit Runout and delete it.

## If something goes wrong

- **The window doesn't open:** look at the end of the log, listed above.
- **"Google hasn't verified this app":** it's your own project. Click **Continue**, or **Advanced** and then the link to
  your app.
- **YouTube asks you to sign in every week:** Google does that while your project is in testing.
- **The thumbnail isn't the one Runout made:** YouTube only allows custom ones on
  [phone-verified channels](https://www.youtube.com/verify).
- **"BeatStars login needed":** click **Connect BeatStars** again.
- **A BeatStars upload fails:** they may have changed their site. There's a screenshot next to the log.
- **"macOS blocked access":** turn the folder on for Runout in **System Settings → Privacy & Security → Files and Folders**.
- **A converted project misses samples:** see [Ableton ↔ FL](#ableton--fl).

Still stuck? [Open an issue](https://github.com/pikruse/runout/issues) and paste the end of the log. Check it for names or
links you'd rather keep private.

## For developers

### Run it from the code

You need Python 3.11 or 3.12.

```bash
git clone https://github.com/pikruse/runout.git
cd runout
pip install -r requirements.txt
python gui.py
```

On a Mac you can also double-click `Runout.command`. It shares settings with the installed app.

The window is a web view on a page that `gui.py` makes. The page talks to a small server inside the app, which only
answers to your own computer and stops when the window closes.

### From the command line

```bash
python main.py --audio beat.mp3 --title "NightDrive" --tags "trap,dark" --skip-youtube     # render a video
python -m src.daw.convert "My Project" --save-to ~/Beats                                   # convert a project
python buffer_uploader.py --channels                                                       # list Buffer channels
python beatstars_uploader.py --login                                                       # log in to BeatStars
```

`python main.py --help` lists the rest: colors, a short preview, scheduling and more.

### Make a release

GitHub builds all three installers on every pull request. It installs each one on a clean machine and uses it: it clicks
through a beat in the window, renders two videos, converts a project both ways and quits.

1. Set `VERSION` in `src/app.py` and merge.
2. Push a tag with the same number: `git fetch && git tag v1.0.0 origin/main && git push origin v1.0.0`.
3. The installers land in a draft release, which only you can see. Open
   [Releases](https://github.com/pikruse/runout/releases), click the pencil on the draft, then **Publish release**.
   From then on, the download links above lead to it.

### How rendering works (and why it's fast)

- A sequential pass computes the motion for every frame (cheap, no drawing).
- Frames are drawn in parallel on all but one CPU core (`src/render.py`) into a
  shared-memory ring buffer and streamed straight into ffmpeg: no pickling
  6 MB frames between processes, no intermediate files, audio muxed in the
  same pass. Each worker is held to one math thread; without that they fight
  over the cores and rendering is ~10x slower.
- On Macs the video is encoded by the hardware encoder (VideoToolbox, 12
  Mbps — same measured quality as the old x264 crf 23, ~40% larger file),
  which leaves the CPU to drawing. A 2:47 beat takes ~2 min in total (M2).
  `BEAT_ENCODER=x264` switches to the smaller-file but slower CPU encoder if your upload connection is slow; `BEAT_VT_BITRATE=10M` trades a little
  quality for size.

### Layout

- `src/app.py` — the name, version, settings and where files are kept; `src/system.py` — what differs
  between macOS and Windows; `src/window.py` — the app's window
- `packaging/` — the app bundle, the installers and the checks that run on them
- `src/pipeline.py` — analyze → render → upload, shared by the window and the command line
- `src/audio.py` — librosa analysis (BPM, key, spectrum, kicks, drops)
- `gui.py` — starts the app: the page's server and the job queues; `ui/` — the page (`scene.js` draws
  the live sphere, a small port of the visualizer)
- `src/palette.py` — one color scheme → the light and dark colors, for videos and page
- `src/visualizer.py` — motion, frame and thumbnail drawing (PIL)
- `src/render.py` — parallel rendering + ffmpeg encode
- `youtube_uploader.py` — YouTube Data API v3 upload + thumbnail
- `beatstars_uploader.py` — BeatStars Studio automation (Playwright + Chrome)
- `buffer_uploader.py` — Buffer API: upload a video, schedule Reels / TikToks / Shorts
- `src/daw/` — Ableton ↔ FL Studio. `convert.py` is the entry point and does Ableton → FL;
  `fl_to_live.py` does the other way. `als.py` / `als_write.py` read and write Live sets,
  `flp_read.py` / `flp.py` FL projects. `wrapper.py` and `states.py` handle plugins,
  `audio.py` samples. `live12.xml.gz` holds empty tracks and devices saved by Live 12
- `utils.py` — title/description (SEO) templates

## License

Copyright 2026 Peter Kruse. Runout is free software under the [GNU General Public License v3](LICENSE): you can use, change
and share it, and if you share a changed version, its code has to be available under the same license. It comes without a
warranty.

The installers include other people's work, each under its own license. The main ones:
[FFmpeg](https://ffmpeg.org) (GPL), through [imageio-ffmpeg](https://github.com/imageio/imageio-ffmpeg) ·
[pedalboard](https://github.com/spotify/pedalboard) (GPLv3) · [librosa](https://github.com/librosa/librosa) (ISC) ·
[Playwright](https://github.com/microsoft/playwright-python) (Apache 2.0) ·
[pywebview](https://github.com/r0x0r/pywebview) (BSD) ·
[Oxanium](https://github.com/sevmeyer/oxanium) (SIL Open Font License).

Runout isn't connected to Ableton, Image-Line, BeatStars, Buffer, Google, Instagram or TikTok.
