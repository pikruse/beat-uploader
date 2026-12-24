# Runout

What happens after the beat is made:

- **Beats:** renders a video that moves with the beat, and uploads or schedules it to YouTube and BeatStars.
- **Reels:** schedules vertical videos to Instagram, TikTok and YouTube Shorts through Buffer.
- **Ableton ↔ FL:** turns an Ableton Live project into an FL Studio one, or the other way around.

It runs on your own computer and opens as a page in your browser.

## Install

Get the file for your computer from the [latest release](https://github.com/pikruse/beat-uploader/releases/latest).
Runout isn't signed with a paid Apple or Microsoft certificate, so both systems warn you the first time.

| Computer | File | Needs |
|---|---|---|
| Mac with an M-series chip | `Runout-apple-silicon.pkg` | macOS 13.5 or newer |
| Mac with an Intel chip | `Runout-intel.pkg` | macOS 13.5 or newer |
| Windows | `Runout-Setup.exe` | Windows 10 or 11, 64-bit |

**On a Mac:**
1. Double-click the `.pkg`. macOS says it can't check it for malware. Click **Done**, not Move to Trash.
2. Open **System Settings → Privacy & Security**, scroll down to the message about Runout, and click **Open Anyway**.
3. Enter your password and follow the installer. Runout is now in Applications, and opens without the warning.

**On Windows:**
1. If the browser holds the download back, choose **Keep**.
2. Double-click it. When "Windows protected your PC" shows, click **More info**, then **Run anyway**.
3. Follow the installer. Runout is now in the Start menu.

To update, install the newer version over the old one. Your settings and logins stay.

## Set up

Everything is under **Settings** at the top of the page. The converter and video rendering need no setup.

### YouTube

Uploads go through a Google Cloud project of your own:

1. In the [Google Cloud Console](https://console.cloud.google.com), make a project and turn on **YouTube Data API v3**.
2. Under **Google Auth Platform**, set up the consent screen and add your own Google account as a test user.
3. Under **Clients**, create one of the type **Desktop app** and download its JSON file.
4. In Runout, open **Settings → YouTube → Choose client file** and pick that file.

The first upload opens a Google sign-in. While your Google project is in testing, Google asks again every 7 days.
Until YouTube is set up, beats are rendered and kept on your computer.

### Buffer

1. In Buffer, connect Instagram (a business or creator account), TikTok and YouTube.
2. [Create an API key](https://publish.buffer.com/settings/api) and paste it into **Settings → Buffer**.

### BeatStars

In the Beats tab, click **Connect BeatStars** and log in. Needs Google Chrome.

### Coming from Beat Uploader

Runout is the new name of Beat Uploader. The first time it opens, it brings over your logins, settings, waiting
reels and learned plugins. Quit Beat Uploader first. If something didn't come over, double-click `Runout.command`
in the old project folder once. The old `.env` isn't read anymore, so change things in Settings.

## Beats

Drop beats anywhere on the page, then fill in each one's name / BPM / producers, **BeatStars link** and
optional **publish time**. The column on the right holds what every beat
shares: schedule, tags, visibility, BeatStars, colors, and "Delete the video
file after upload" (on by default). Videos are saved in `Movies/Runout`
(`Videos\Runout` on Windows).

The page looks like the videos. The frame at the top is calm while nothing is
running; once a beat renders it shows that beat's name, colors and waveform
filling up. Light or dark follows your computer's setting.

- **BeatStars upload:** with "Publish beats that have no link yet" on (default), each beat
  without a link is published to BeatStars after it renders — mp3 master,
  title, detected BPM + key, same visibility as YouTube; BeatStars' autofill
  and your account defaults handle genre/moods/license prices. The new
  link goes into the YouTube description. BeatStars' Tags get the beat's
  own tags (first 3 — BeatStars' limit). Chrome runs in the background with
  its window minimized off-screen, so nothing pops up or steals focus
  (`python beatstars_uploader.py --upload … --show` to watch it).
  First time, or when it says the login expired: click **Connect BeatStars**
  (or `python beatstars_uploader.py --login`). BeatStars needs 320 kbps mp3s;
  lower-bitrate files are converted automatically.
- **Per-beat tags, title, co-prods:** each beat has its own Tags box (starts
  as the shared tags and follows them until you edit it; the shared tags
  start empty every time you open the page) and an editable
  **YT title** line (auto-generated until you type in it; *Use shared* / *Write it for me* undo an edit).
  Co-producers go in *Producers*, comma-separated —
  `pk, frankii` becomes "prod pk and frankii".
- **Batch links:** copy several BeatStars links (one per line) and paste them
  into the first beat's link box — they fill down the list in order.
- **Scheduling:** set *First beat* + *Days between* and hit *Apply to all
  beats*, or set times per beat. **Continue my schedule** continues from
  your latest scheduled YouTube video (or beat already queued in the app):
  first new beat N days after it, same time of day. The first time, Google
  asks once for read-only YouTube access so the app can see your schedule. Scheduled beats upload as private and YouTube
  publishes them at that time.
- **Set and forget:** after Start you can close the tab. Beats keep
  processing (the computer is kept awake, a notification fires per beat) and the
  app quits itself once the queue is empty. Reopen the page any time to see
  progress — the queue is shown again.
- **Retry:** a failed beat gets a *Retry* button; if its render had finished, only
  the upload is redone.
- **Quitting:** *Quit* on the page, or from the Dock on a Mac. Both ask first if
  beats are still processing.

Files named `<name> <bpm> <producer>` (e.g. `NightDrive 140 prod pk.mp3`,
underscores/hyphens fine, a "prod" prefix is stripped) are parsed
automatically into the per-beat fields, with the final YouTube title shown
under each beat. Missing bpm falls back to auto-detection;
a missing producer becomes the name in Settings.

## Reels (Instagram · TikTok · YouTube Shorts via Buffer)

Click **Reels** at the top of the page. Drop finished vertical videos
(mp4 / mov / m4v / webm); each one is uploaded to Buffer once and scheduled
on every channel you picked. Buffer publishes them, so your computer
doesn't need to stay on afterwards. [Set up Buffer](#buffer) first.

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
    out. Keep Runout running (it stays open on its own while
    reels wait; if you quit, they resume next launch). If the computer is asleep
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

Click **Ableton ↔ FL** at the top of the page and drop a project from either program.
You get one for the other, with the same notes, arrangement, mixer routing, samples and
plugin settings. The app works out the direction itself.

- **Save as:** a folder that opens straight away, or a zip to send to someone. It goes to
  `~/Downloads` unless you pick another folder. An earlier conversion is never overwritten.
- **Extract an Ableton zip before opening it.** From inside the zip, Live can't find the
  samples. A note in the zip says so, and which set to open.
- **Missing samples:** list your kit folders under *Also look in these folders* and press
  *Look for the samples again*.
- **What didn't carry over** is in the project's `Conversion report.md`, per track.

`python -m src.daw.convert "My Project" --save-to ~/Beats` does the same from the
command line.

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

## The video

- **Song structure:** intros, drops and breakdowns are found from the low end
  (`AudioAnalyzer._analyze_structure`). Drops switch the look exactly on a
  kick, after a short wind-up. The camera changes shot on every section and
  every 8 bars.
- **First seconds:** the beat name opens large, then settles bottom-left.
- **Progress bar:** the whole beat's loudness along the bottom, so viewers can
  see the next drop coming.
- **On-screen prompts** (checkbox in the GUI, `--no-prompts` in the CLI), a few
  seconds each: "Purchase or lease" ~8 s after the first drop (only if the beat
  has a link), "Who would you hear on this?" in the first breakdown,
  "Subscribe" for the last 9 s. Beats under 45 s get none. Wording and timing:
  `_prompts` in `src/pipeline.py`.
- **Thumbnail:** a drop frame with the beat name as large as it fits, saved
  next to the mp4 as `.jpg` and set on YouTube after the upload. YouTube only
  allows custom thumbnails on phone-verified channels
  (https://www.youtube.com/verify); without that the upload still succeeds and
  the log says so.

## Run it from the code

```bash
pip install -r requirements.txt
python gui.py
```

On a Mac you can also double-click `Runout.command`. It shares settings with the installed app. The BeatStars and
Buffer helpers work on their own too: `python beatstars_uploader.py --help`, `python buffer_uploader.py --channels`.

If something fails, look in the log: `~/Library/Logs/Runout.log`, or `%LOCALAPPDATA%\Runout\Runout.log` on Windows.

### Make the installers

`.github/workflows/build.yml` builds all three on GitHub, installs each one on a clean machine and uses the app it
installed (`packaging/smoke.py`). It runs on every pull request. To release:

1. Set `VERSION` in `src/app.py` and merge.
2. Push a tag with the same number: `git tag v1.0.0 && git push origin v1.0.0`.
3. The installers land in a draft release on GitHub. Check it, then press **Publish**.

### Render from the command line

```bash
python main.py --audio beat.mp3 --title "TimeTraveller" --tags "trap,dark" \
    --beatstars-url https://beatstars.com/... 
```

Useful flags: `--skip-youtube` (render only), `--scheme cyber`, `--duration 30`
(preview), `--privacy unlisted`, `--workers N`, `--publish-at "2026-11-20 15:00"`
(schedule, local time), `--delete-render`, `--no-prompts`. BPM and key are auto-detected
unless overridden with `--bpm` / `--key`.

`media_processor.py` is a render-only alias (same as `--skip-youtube`).

## How rendering works (and why it's fast)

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

## Layout

- `src/app.py` — the name, version, settings and where files are kept; `src/system.py` — what differs
  between macOS and Windows
- `packaging/` — the app bundle, the installers and the check that runs on them
- `src/pipeline.py` — analyze → render → upload, shared by CLI and GUI
- `src/audio.py` — librosa analysis (BPM, key, spectrum, kicks, drops)
- `gui.py` — local web server and job queues; `ui/` — its page (`scene.js` draws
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
