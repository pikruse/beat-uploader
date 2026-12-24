# gui.py
"""Runout: the window's page, and the queues that do the work behind it.

    python gui.py                 # opens the window
    python gui.py --no-window     # only the server (for tests)

The page is HTML and talks to a small server in this file. The server only answers to this
computer, and lives as long as the window.

Beats: each is rendered, uploaded to BeatStars and YouTube (optionally scheduled), and the local
video is deleted. One at a time, because rendering uses every core.

Reels: each finished vertical video is uploaded to Buffer once and scheduled as an Instagram Reel
(normal or trial), a TikTok and a YouTube Short (see buffer_uploader.py). They have their own
queue, so they never wait behind a render.

Projects: an Ableton Live project becomes an FL Studio one, or the other way around (see
src/daw/convert.py). Also its own queue.
"""

import argparse
import copy
import itertools
import json
import os
import queue
import re
import shutil
import signal
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
from urllib.request import Request, urlopen

from src import app, system
from src.config import COLOR_SCHEMES, FONT_DIR, pick_random_scheme
from src.palette import build_palette, ints

PORT = 8765
WORKER_JOIN_TIMEOUT = 20    # s to let a cancelled render/upload clean up on quit

# Created in main(), not at import: render workers use the "spawn" start
# method, which re-imports this module in every worker process.
UPLOAD_DIR = None

_jobs = {}                # id -> job dict (see _handle_submit)
_running = set()          # ids of the jobs a worker is busy with right now
_log_lines = []
_lock = threading.Lock()
_job_queue = queue.Queue()        # beats (render + upload, slow)
_reel_queue = queue.Queue()       # reels (Buffer upload + posts)
_project_queue = queue.Queue()    # Ableton and FL projects to convert (seconds each)
_job_ids = itertools.count(1)
_stop = threading.Event()
_ready = threading.Event()         # the window shows the page
_server = None
_workers = []                      # [(thread, seconds to wait for it when quitting)]
_window = None                     # src/window.py, once the window is open


# ── State helpers ────────────────────────────────────────────

def _log(msg):
    line = f"{time.strftime('%H:%M:%S')} {msg}"
    print(line, flush=True)      # → the log file when it runs as an app
    with _lock:
        _log_lines.append(line)
        del _log_lines[:-500]


def _is_active(status):
    return not (status == "done" or status == "cancelled" or status.startswith("error"))


def _set_status(job_id, status):
    """How far a running job is. One you cancelled keeps saying "cancelling" until it has ended."""
    with _lock:
        if not _jobs[job_id].get("cancel"):
            _jobs[job_id]["status"] = status


def _take(job_id):
    """The job a worker is about to do, or None if it was cancelled or cleared while it waited."""
    with _lock:
        job = _jobs.get(job_id)
        if not job or not _is_active(job["status"]):
            return None
        _running.add(job_id)
        return copy.deepcopy(job)


def _let_go(job_id, status, **more):
    """A worker is done with a job. If the cancel came too late to stop it, what happened still counts."""
    with _lock:
        _running.discard(job_id)
        job = _jobs[job_id]
        if job.get("cancel") and _is_active(status):
            status = "cancelled"
        job.update(more, status=status)
        if job.get("cancel"):
            job["note"] = "It was already done when you cancelled" if status == "done" else _left_behind(job)


def _cancelled(job_id):
    return bool(_jobs.get(job_id, {}).get("cancel"))        # gone if you cleared it from the list


def _stopper(job_id):
    """For the should_stop of whatever does the work: you cancelled this job, or you're quitting."""
    return lambda: _stop.is_set() or _cancelled(job_id)


def _cancel(job_ids):
    """Jobs that wait end right here. One that's being worked on ends as soon as its worker can."""
    with _lock:
        for job_id in job_ids:
            job = _jobs.get(job_id)
            if job and _is_active(job["status"]) and not job.get("cancel"):
                job["cancel"] = True
                job["status"] = "cancelling" if job_id in _running else "cancelled"
                if job["status"] == "cancelled":
                    job["note"] = _left_behind(job)
    _save_reels()


def _left_behind(job):
    """What a cancelled job had already put online, which only you can take down again."""
    if job["kind"] == "reel" and job["posts"]:
        names = [t[4] for t in _reel_targets(job) if t[0] in job["posts"]]
        return f"Already on Buffer: {', '.join(names)}. Delete it there if you don't want it"
    if job["kind"] == "beat" and job["bs_upload"] and job["beatstars_url"]:
        return "It's already on BeatStars. Delete it there if you don't want it"
    return None


def _busy_count():
    with _lock:
        return sum(1 for j in _jobs.values() if _is_active(j["status"]))


def _remove_quietly(path):
    try:
        os.remove(path)
    except OSError:
        pass


def _effective_publish_at(job):
    """The job's schedule, or None if that time has already passed (renders
    queue up, so a slot picked an hour ago can be stale by upload time)."""
    if not job["publish_at"]:
        return None
    when = datetime.fromisoformat(job["publish_at"].replace("Z", "+00:00"))
    if when <= datetime.now(timezone.utc) + timedelta(minutes=2):
        _log(f"  Scheduled time for {job['title']} already passed — publishing now ({job['privacy']})")
        return None
    return job["publish_at"]


# ── Pipeline worker (one job at a time) ──────────────────────

def _worker():
    awake = system.KeepAwake()
    ran_any = False
    while not _stop.is_set():
        try:
            job_id = _job_queue.get(timeout=0.5)
        except queue.Empty:
            continue
        job = _take(job_id)
        if not job:
            continue
        stopping = _stopper(job_id)
        awake.on()
        try:
            from src.pipeline import render_beat, upload_beat    # heavy import, deferred
            render = job.get("render")
            if not (render and os.path.exists(render["output"])):
                _set_status(job_id, "analyzing")
                render = render_beat(
                    audio=job["path"],
                    title=job["title"],
                    bpm=job["bpm"],
                    producer=job["producer"],
                    scheme=job["scheme"],
                    prompts=job.get("prompts", True),
                    has_link=bool(job["beatstars_url"] or job["bs_upload"]),
                    log=_log,
                    progress=lambda f: _set_status(job_id, f"rendering {int(f * 100)}%"),
                    should_stop=stopping,
                )
                with _lock:
                    _jobs[job_id]["render"] = render   # a retry can skip straight to upload

            if job["bs_upload"] and not job["beatstars_url"]:
                from beatstars_uploader import upload_track
                _set_status(job_id, "BeatStars upload")
                bs_url = upload_track(
                    job["path"], job["title"], bpm=render["bpm"], key=render["key"],
                    visibility=job["privacy"], tags=job["tags"], log=_log,
                    should_stop=stopping)
                with _lock:
                    _jobs[job_id]["beatstars_url"] = bs_url   # a retry won't re-upload
                job["beatstars_url"] = bs_url

            if job["skip_youtube"]:
                url = render["output"]
            else:
                _set_status(job_id, "uploading 0%")
                url = upload_beat(
                    render,
                    title=job["title"],
                    tags=job["tags"],
                    beatstars_url=job["beatstars_url"] or None,
                    yt_title=job["yt_title"],
                    privacy=job["privacy"],
                    publish_at=_effective_publish_at(job),
                    delete_after_upload=job["delete_render"],
                    log=_log,
                    progress=lambda f: _set_status(job_id, f"uploading {int(f * 100)}%"),
                    should_stop=stopping,
                )
            _let_go(job_id, "done", url=url)
            ran_any = True
            _remove_quietly(job["path"])           # the uploaded audio copy
            verb = "rendered" if job["skip_youtube"] else (
                "scheduled" if job["publish_at"] else "uploaded")
            system.notify(f"✓ {job['title']} {verb}")
        except Exception as e:
            if stopping():
                _let_go(job_id, "cancelled")
                _log(f"Cancelled: {job['title']}")
            else:
                _let_go(job_id, f"error: {e}")
                ran_any = True
                _log(f"ERROR ({job['title']}): {e}")
                system.notify(f"✗ {job['title']} failed: {e}")

        if _job_queue.empty() and _busy_count() == 0:
            awake.off()
            if ran_any and not _stop.is_set():
                _log("Queue finished")
                system.notify("Queue finished")
            ran_any = False
    awake.off()


# ── Reel worker (Buffer) ─────────────────────────────────────

REEL_SERVICE_NAMES = {"instagram": "IG", "tiktok": "TikTok", "youtube": "YT"}

# Instagram mode → the IG posts to make: [(post key, Buffer IG mode)].
# "both_*" posts the same video twice: a normal Reel plus a trial copy.
IG_POSTS = {
    "reel": [("instagram", "reel")],
    "trial_auto": [("instagram", "trial_auto")],
    "trial_manual": [("instagram", "trial_manual")],
    "both_manual": [("instagram", "reel"), ("instagram_trial", "trial_manual")],
    "both_auto": [("instagram", "reel"), ("instagram_trial", "trial_auto")],
}
IG_USERNAME = re.compile(r"^[A-Za-z0-9._]{1,30}$")


def _reel_targets(job):
    """[(post key, service, channel id, IG mode or None, label)] for a job."""
    out = []
    for service, channel in job["channels"].items():
        if service == "instagram":
            for key, mode in IG_POSTS[job["ig_mode"]]:
                out.append((key, service, channel, mode, "IG" if mode == "reel" else "IG trial"))
        else:
            out.append((service, service, channel, None, REEL_SERVICE_NAMES[service]))
    return out
ASSET_MAX_AGE = 6 * 86400   # Buffer deletes unattached uploads after 7 days


def _reel_text(job, service):
    """Caption + ManyChat call-to-action (Instagram only, unless cta_all)."""
    text = job["caption"]
    if job["cta"] and (service == "instagram" or job["cta_all"]):
        text = f"{text}\n\n{job['cta']}" if text else job["cta"]
    return text


def _reel_due(job, quiet=False):
    """UTC publish time for Buffer: the chosen time, or ~now when it's blank
    or has already passed (the upload can take a while)."""
    soon = datetime.now(timezone.utc) + timedelta(minutes=3)
    if job["publish_at"]:
        when = datetime.fromisoformat(job["publish_at"].replace("Z", "+00:00"))
        if when > soon:
            return when
        if not quiet:
            _log(f"  Publish time for {job['title']} already passed — posting in a few minutes")
    return soon


REEL_STATE_DIR = str(app.DATA / "reels")
REEL_STATE_FILE = "reels.json"
WAIT_MIN, WAIT_MAX = 5 * 60, 60 * 60   # s between Buffer checks while reels wait for a slot
READY = "ready to schedule"


def _pending_targets(job):
    return [t for t in _reel_targets(job) if t[0] not in job["posts"]]


def _reel_dues(job, targets, quiet=False):
    """{post key: UTC publish datetime} for *targets*."""
    base = _reel_due(job, quiet)
    return {t[0]: base + timedelta(hours=job["trial_delay"] if t[0] == "instagram_trial" else 0)
            for t in targets}


def _buffer_time(when):
    return when.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _daily_limit_problem(targets, dues, queued=()):
    """Why a reel can't go out on its day (a network's posts-per-day cap is
    used up), or None. *queued*: (channel, due) of posts this app has yet to
    send, which Buffer can't know about."""
    import buffer_uploader as bu
    by_due = {}
    for t in targets:
        by_due.setdefault(dues[t[0]], []).append(t)
    for due, group in by_due.items():
        day = due.astimezone().date()
        try:
            limits = bu.daily_limits({t[2] for t in group}, _buffer_time(due))
        except Exception as e:
            _log(f"  Buffer: couldn't check daily limits ({e})")
            continue
        for ch in dict.fromkeys(t[2] for t in group):
            limit, used = limits.get(ch, (None, 0))
            if limit is None:
                continue
            used += sum(1 for c, d in queued if c == ch and d.astimezone().date() == day)
            if used + sum(1 for t in targets if t[2] == ch
                          and dues[t[0]].astimezone().date() == day) > limit:
                name = REEL_SERVICE_NAMES[next(t[1] for t in group if t[2] == ch)]
                return (f"{name} allows {limit} post{'s' if limit != 1 else ''} a day through Buffer "
                        f"and {day:%b} {day.day} is taken — pick another day")
    return None


def _save_reels():
    """Persist unfinished reels (incl. ones waiting for a Buffer slot) so they
    survive quitting / restarting the app. Their videos live in REEL_STATE_DIR."""
    with _lock:
        keep = [dict(j) for j in _jobs.values() if j["kind"] == "reel" and j["status"] != "done"]
    path = os.path.join(REEL_STATE_DIR, REEL_STATE_FILE)
    try:
        with open(path + ".tmp", "w") as f:
            json.dump(keep, f)
        os.replace(path + ".tmp", path)
    except OSError as e:
        _log(f"  couldn't save the reel queue: {e}")


def _load_reels():
    """Bring back reels that were still waiting/queued when the app last quit."""
    path = os.path.join(REEL_STATE_DIR, REEL_STATE_FILE)
    try:
        with open(path) as f:
            saved = json.load(f)
    except (OSError, ValueError):
        return
    n = 0
    for job in saved:
        job["path"] = os.path.join(REEL_STATE_DIR, os.path.basename(job.get("path") or "gone"))
        if not os.path.exists(job["path"]):
            _log(f"  can't resume {job.get('title')}: its video copy is gone")
            continue
        if job.get("cancel"):                          # by you: it must not go out after all
            job["status"] = "cancelled"
        elif not job["status"].startswith("error"):
            job["status"] = "queued"
        job_id = next(_job_ids)
        with _lock:
            _jobs[job_id] = job
        if job["status"] == "queued":
            _reel_queue.put(job_id)
        n += 1
    if n:
        _log(f"Resumed {n} reel(s) from last time")


def _upload_reel(job_id, awake):
    """Get the video into Buffer (or reuse a recent upload). True = ready to schedule."""
    import buffer_uploader as bu
    job, stopping = _take(job_id), _stopper(job_id)
    if not job:
        return False
    if job.get("asset_id") and time.time() - job["asset_at"] < ASSET_MAX_AGE:
        _let_go(job_id, READY)
        return True
    awake.on()
    try:
        org = bu.organization_id()
        _set_status(job_id, "uploading 0%")
        asset = bu.upload_video(
            job["path"], org, log=_log, should_stop=stopping, filename=job["filename"],
            progress=lambda f: _set_status(job_id, f"uploading {int(f * 100)}%"))
        _set_status(job_id, "Buffer processing")
        asset_id = bu.wait_until_ready(asset, org, log=_log, should_stop=stopping)
        _let_go(job_id, READY, asset_id=asset_id, asset_at=time.time())       # a retry / later slot reuses the upload
        return True
    except Exception as e:
        if stopping():
            _let_go(job_id, "cancelled" if _cancelled(job_id) else "queued")     # quitting: it goes on next time
            _log(f"Cancelled: {job['title']}" if _cancelled(job_id) else f"Stopped for now: {job['title']}")
        else:
            _let_go(job_id, f"error: {e}")
            _log(f"ERROR ({job['title']}): {e}")
            system.notify(f"✗ {job['title']} failed: {e}")
        return False
    finally:
        _save_reels()


def _schedule_pass():
    """Schedule every uploaded reel that has room in Buffer, earliest publish
    time first; the rest wait for a slot. Returns when to check again
    (monotonic s), or None if nothing is waiting."""
    import buffer_uploader as bu
    with _lock:
        ready = [(jid, json.loads(json.dumps(j))) for jid, j in _jobs.items()
                 if j["kind"] == "reel" and (j["status"] == READY or j["status"].startswith("waiting"))]
    if not ready:
        return None
    ready.sort(key=lambda r: (r[1]["publish_at"] or "", r[0]))   # blank (= now) first

    limit, sched = None, {}
    if any(not j["draft"] for _, j in ready):
        try:
            org = bu.organization_id()
            limit, sched = bu.scheduled_limit(org), bu.scheduled_posts(org)
        except Exception as e:
            _log(f"  Buffer: couldn't check free slots ({e}) — trying again in {WAIT_MIN // 60} min")
            return time.monotonic() + WAIT_MIN
    free = {ch: limit - len(d) for ch, d in sched.items()} if limit else {}
    full_channels = set()
    held = set()          # channels held for an earlier waiting reel

    for job_id, job in ready:
        if _stop.is_set():
            break
        if not _take(job_id):                                  # cancelled since this pass started
            continue
        if time.time() - job["asset_at"] > ASSET_MAX_AGE:      # Buffer drops old uploads
            _let_go(job_id, "queued")
            _reel_queue.put(job_id)
            continue
        blocked, errors = [], []
        pending = _pending_targets(job)
        if not job["draft"] and limit:
            # All or nothing: a reel goes to Buffer only when every platform has
            # room, so the platforms never drift apart. A waiting reel also holds
            # its channels, so later reels can't jump ahead of it.
            need = {}
            for t in pending:
                need[t[2]] = need.get(t[2], 0) + 1
            short = {ch for ch, n in need.items() if free.get(ch, limit) < n}
            if short or held & set(need):
                blocked = list(dict.fromkeys(t[4] for t in pending if t[2] in short)) \
                    or ["behind an earlier reel"]
                full_channels |= short
                held |= set(need)
                pending = []
        dues = _reel_dues(job, pending) if pending else {}
        if pending and not job["draft"]:
            # Waiting for a slot can't fix a used-up day, so this is an error and
            # holds nothing: reels on other days still go out.
            problem = _daily_limit_problem(pending, dues)
            if problem:
                errors.append(problem)
                pending = []
        for key, service, channel, ig_mode, name in pending:
            if _cancelled(job_id):
                break
            due = _buffer_time(dues[key])
            _set_status(job_id, f"scheduling {name}")
            try:
                meta = bu.post_metadata(service, ig_mode=ig_mode or "reel",
                                        yt_title=job["yt_title"], yt_privacy=job["yt_privacy"],
                                        collaborators=job["collabs"])
                post_id = bu.create_post(channel, _reel_text(job, service), job["asset_id"],
                                         due_at=due, metadata=meta, draft=job["draft"])
            except bu.LimitReached:        # Buffer is fuller than our count said
                free[channel] = 0
                blocked.append(name)
                full_channels.add(channel)
                continue
            except Exception as e:
                errors.append(f"{name}: {e}")
                _log(f"  {name} failed: {e}")
                continue
            if not job["draft"] and limit:
                free[channel] = free.get(channel, limit) - 1
                sched.setdefault(channel, []).append(due)
            with _lock:
                _jobs[job_id]["posts"][key] = post_id
            job["posts"][key] = post_id
            collab = (f" with @{', @'.join(job['collabs'])}"
                      if service == "instagram" and ig_mode == "reel" and job["collabs"] else "")
            _log(f"  {job['title']} → {name}{collab}: "
                 + ("draft saved" if job["draft"] else "scheduled " + due))

        if _cancelled(job_id) and _pending_targets(job):
            _let_go(job_id, "cancelled")
            _log(f"Cancelled: {job['title']}")
            continue
        if errors:
            status = "error: " + "; ".join(errors)
            _log(f"ERROR ({job['title']}): {'; '.join(errors)}")
            system.notify(f"✗ {job['title']} failed: {'; '.join(errors)}")
        elif blocked and job.get("when_full") == "stop":
            status = f"error: Buffer is full ({', '.join(blocked)}) — retry once a post has gone out"
            _log(f"  {job['title']}: Buffer full for {', '.join(blocked)} — not sent (stop mode)")
        elif blocked:
            status = ("waiting — behind an earlier reel" if blocked == ["behind an earlier reel"]
                      else f"waiting for Buffer slot: {', '.join(blocked)}")
            if not job["status"].startswith("waiting"):
                _log(f"  {job['title']}: Buffer full for {', '.join(blocked)} — waits for a free slot")
        else:
            status = "done"
            with _lock:
                _jobs[job_id]["url"] = ("draft: " if job["draft"] else "") + \
                    " · ".join(t[4] for t in _reel_targets(job))
            _remove_quietly(job["path"])
            system.notify(f"✓ {job['title']} {'saved as drafts' if job['draft'] else 'scheduled'} on Buffer")
        _let_go(job_id, status)
    _save_reels()

    if not full_channels:
        return None
    # A slot opens when a channel's earliest scheduled post goes out: check
    # just after that (within WAIT_MIN..WAIT_MAX).
    now = datetime.now(timezone.utc)
    frees = [datetime.fromisoformat(sched[ch][0].replace("Z", "+00:00"))
             for ch in full_channels if sched.get(ch)]
    wait = min(((t - now).total_seconds() + 120 for t in frees), default=WAIT_MAX)
    return time.monotonic() + min(max(wait, WAIT_MIN), WAIT_MAX)


def _reel_worker():
    """Uploads reels one at a time; once the upload queue is empty, schedules
    everything uploaded. Reels that don't fit in Buffer are re-tried when
    their channel's next post goes out."""
    awake = system.KeepAwake()
    next_pass = None
    while not _stop.is_set():
        try:
            job_id = _reel_queue.get(timeout=1)
        except queue.Empty:
            job_id = None
        if _stop.is_set():
            break
        if job_id is not None and _upload_reel(job_id, awake):
            next_pass = 0
        if not _reel_queue.empty():
            continue
        awake.off()
        if next_pass is not None and time.monotonic() >= next_pass:
            next_pass = _schedule_pass()
    awake.off()


# ── Project worker (Ableton Live ↔ FL Studio) ────────────────

FL_PROJECTS = system.tilde(system.DOCUMENTS / "Image-Line/FL Studio/Projects")
SAVE_FOLDER = system.tilde(system.DOWNLOADS)       # where conversions go when no folder is given
PROJECT_EXTS = (".als", ".flp", ".zip", ".wav", ".aif", ".aiff", ".flac", ".mp3", ".ogg", ".m4a")
BATCH_ID = re.compile(r"^[0-9a-f]{16}$")
_learning = {"status": ""}        # "reading 40%" while learning plugins, then how it went


def _friendly(e):
    if isinstance(e, PermissionError) and system.MAC:
        return (f"macOS blocked access to {e.filename or 'that folder'}. Allow it in System Settings, "
                "Privacy & Security, Files and Folders")
    return str(e)


def _project_worker():
    while not _stop.is_set():
        try:
            job_id = _project_queue.get(timeout=0.5)
        except queue.Empty:
            continue
        job = _take(job_id)
        if not job:
            continue
        _set_status(job_id, "converting")
        try:
            from src.daw.convert import convert    # heavy import, deferred
            result = convert(
                job["source"], job["save_to"], title=job["title"], pick=job["pick"],
                extra=job["samples"], as_zip=job["as_zip"], log=_log,
                progress=lambda f: _set_status(job_id, f"converting {int(f * 100)}%"),
                should_stop=_stopper(job_id))
            _let_go(job_id, "done", url=result["output"], result=result)
            system.notify(f"✓ {job['title']} converted to {'Ableton Live' if result['to'] == 'live' else 'FL Studio'}")
        except Exception as e:
            if _stopper(job_id)():
                _let_go(job_id, "cancelled")
                _log(f"Cancelled: {job['title']}")
            else:
                _let_go(job_id, f"error: {_friendly(e)}")
                _log(f"ERROR ({job['title']}): {_friendly(e)}")
                system.notify(f"✗ {job['title']} failed: {_friendly(e)}")


def _learn_plugins(folder):
    """Remember how FL stores each VST3 in the user's own projects (runs in its own thread)."""
    try:
        from src.daw import wrapper
        new = wrapper.learn(folder, should_stop=_stop.is_set,
                            progress=lambda f: _learning.update(status=f"reading {int(f * 100)}%"))
        _learning["status"] = (f"Learned {len(new)} new plugin{'s' if len(new) != 1 else ''}" if new
                               else "Nothing new, it already knew them all")
        _log(f"Plugins learned from {folder}: {', '.join(new) or 'nothing new'}")
    except Exception as e:
        _learning["status"] = f"error: {_friendly(e)}"
        _log(f"Learning plugins failed: {_friendly(e)}")


def _open_result(job, what):
    """Open what a job made in its program, or show it in its folder."""
    result = job.get("result") or {"output": job.get("url")}
    path = result.get("open") if what == "open" else result.get("output")
    if not path or not os.path.exists(path):
        _bad("it isn't there any more")
    if what == "open" and not system.open_path(path):
        _bad(f"nothing on this computer opens {os.path.splitext(path)[1]} files")
    if what != "open" and not system.show_path(path):
        _bad(f"look for it at {path}")


# ── Accounts: YouTube, BeatStars and Buffer ──────────────────

_signing_in = {}                   # "youtube" / "beatstars" -> {stop: Event, thread, url} while you're at it
_sign_in_problem = {}              # "youtube" / "beatstars" / "buffer" -> why it isn't connected, if there's more to say


def _accounts():
    """What the page shows, asked every second, so this only looks at which files are there."""
    def state(what, ready, signed_in):
        now = "waiting" if what in _signing_in else "in" if os.path.exists(app.AUTH / signed_in) else "out"
        return {"state": now if ready else "setup", "problem": _sign_in_problem.get(what, "") if now == "out" else ""}
    trouble = _sign_in_problem.get("buffer") or ""          # Buffer has a key instead of a sign-in
    return {"youtube": state("youtube", os.path.exists(app.AUTH / "client_secret.json"), "token.json"),
            "beatstars": state("beatstars", True, "beatstars-cookies.json"),
            "buffer": {"state": "in" if app.settings()["buffer_key"] and not trouble else "out", "problem": trouble}}


def _look_in():
    """At the start: a sign-in may have ended since last time, and the page should say so before you need it.
    BeatStars has to wait for the next upload, because asking takes a whole Chrome."""
    if os.path.exists(app.AUTH / "token.json"):
        _check_youtube()
    if app.settings()["buffer_key"]:
        _buffer_channels()


def _check_youtube():
    """Ask Google whether the sign-in still works. It ends every 7 days while a Google project is in testing, and
    you want to know when you press Upload, not when the video is done."""
    from youtube_uploader import TOKEN_CACHE, signed_in
    had = os.path.exists(TOKEN_CACHE)
    try:
        signed_in()
        if had and not os.path.exists(TOKEN_CACHE):
            _sign_in_problem["youtube"] = "Google ended the last sign-in. Sign in again"
    except Exception as e:             # offline, for example: an upload tries again
        _log(f"  Couldn't check the YouTube sign-in: {e}")
    return _accounts()


def _sign_in(what):
    """Start signing in. If that's going on already, only show YouTube's page again."""
    with _lock:
        going = _signing_in.get(what)
        if not going:
            going = _signing_in[what] = {"stop": threading.Event(), "url": None}
            _sign_in_problem.pop(what, None)
            going["thread"] = threading.Thread(target=_signing, args=(what, going), daemon=True)
            going["thread"].start()
        elif going["url"]:
            system.open_url(going["url"])
    return _accounts()


def _signing(what, going):
    problem = ""
    try:
        if what == "youtube":
            from youtube_uploader import sign_in
            sign_in(log=_log, should_stop=going["stop"].is_set, opened=lambda url: going.update(url=url))
        else:
            from beatstars_uploader import login
            login(log=_log, should_stop=going["stop"].is_set)
    except Exception as e:
        if not going["stop"].is_set():
            problem = str(e)
            _log(f"  {'YouTube' if what == 'youtube' else 'BeatStars'}: {e}")
    with _lock:
        _sign_in_problem[what] = problem
        del _signing_in[what]
    if _window and not going["stop"].is_set():
        _window.show()                 # you're in the browser now, so come back


def _stop_signing_in(what, seconds=5):
    with _lock:
        going = _signing_in.get(what)
    if going:
        going["stop"].set()
        going["thread"].join(seconds)


def _sign_out(what):
    global _channels_cache
    _stop_signing_in(what)
    _sign_in_problem.pop(what, None)
    if what == "youtube":
        from youtube_uploader import sign_out
        sign_out()
    elif what == "buffer":
        app.save_settings({"buffer_key": ""})
        _channels_cache = None
    else:
        from beatstars_uploader import BeatStarsError, disconnect
        try:
            disconnect()
        except BeatStarsError as e:
            _bad(str(e))
    return _accounts()


# ── Settings ─────────────────────────────────────────────────

SHOWN_SETTINGS = ("producer", "email", "instagram", "tiktok", "hashtags")


def _settings():
    """What the page shows. Keys and logins never go back to it, only whether they're there."""
    mine = app.settings()
    return {**{k: mine[k] for k in SHOWN_SETTINGS}, "buffer": bool(mine["buffer_key"]),
            "youtube": os.path.exists(app.AUTH / "client_secret.json")}


def _save_settings(body):
    global _channels_cache
    try:
        new = json.loads(body)
        assert isinstance(new, dict)
    except (ValueError, AssertionError):
        _bad("couldn't read those settings")
    key, problem = str(new.pop("buffer_key", None) or "").strip(), None
    if key:                                        # left empty: keep the one we have
        import buffer_uploader as bu
        try:
            bu.check_key(key)
        except bu.KeyRefused as e:
            _bad(str(e))
        except Exception as e:                     # offline, for example. It may be a good key, so keep it
            problem = f"Your key is saved, but it isn't checked yet: {e}"
            _log(f"  {problem}")
        new["buffer_key"] = key
        _sign_in_problem["buffer"] = problem
    app.save_settings({k: v for k, v in new.items() if k in SHOWN_SETTINGS + ("buffer_key",)})
    _channels_cache = None
    return _settings()


def _save_page(body, old):
    try:
        new = {k: v for k, v in json.loads(body).items() if k in ("opts", "channels", "mode", "reel-opts", "project-opts")}
    except (ValueError, AttributeError):
        _bad("couldn't read those choices")
    if not old:
        app.save_page_choices(new)
    elif new and not app.page_choices():               # from the browser: only if nothing was chosen here yet
        app.save_page_choices(new)
        if _window:
            _window.reload()
    return {"ok": True}


def _save_youtube_client(body):
    """The OAuth client file from Google Cloud. A different one needs a new sign-in."""
    try:
        ok = {"client_id", "client_secret"} <= set(json.loads(body)["installed"])
    except (ValueError, KeyError, TypeError):
        ok = False
    if not ok:
        _bad("that isn't a Google client file for a desktop app")
    _stop_signing_in("youtube")
    app.write_private(app.AUTH / "client_secret.json", body.decode())
    _remove_quietly(app.AUTH / "token.json")
    _sign_in_problem.pop("youtube", None)
    return _settings()


def _buffer_capacity():
    """Free scheduled-post slots per channel, minus what this app still has to send."""
    import buffer_uploader as bu
    try:
        org = bu.organization_id()
        limit, sched = bu.scheduled_limit(org), bu.scheduled_posts(org)
    except Exception as e:
        return {"error": str(e)}
    pending = {}
    with _lock:
        for j in _jobs.values():
            if j["kind"] == "reel" and not j["draft"] and _is_active(j["status"]):
                for t in _pending_targets(j):
                    pending[t[2]] = pending.get(t[2], 0) + 1
    return {"limit": limit, "pending": pending,
            "channels": {ch: {"scheduled": len(d), "next": d[0] if d else None}
                         for ch, d in sched.items()}}


_channels_cache = None


def _buffer_channels(refresh=False):
    global _channels_cache
    if not app.settings()["buffer_key"]:
        return {"channels": [], "error": "not connected yet", "accounts": _accounts()}
    if _channels_cache is None or refresh:
        import buffer_uploader as bu
        try:
            chans = [c for c in bu.list_channels() if c["service"] in bu.SERVICES]
            _channels_cache = {"channels": chans}
            _sign_in_problem.pop("buffer", None)
        except Exception as e:
            if isinstance(e, bu.KeyRefused):
                _sign_in_problem["buffer"], _channels_cache = str(e), None
            _log(f"  Channels: {e}")
            return {"channels": [], "error": str(e), "accounts": _accounts()}
    return _channels_cache


# ── Shutdown ─────────────────────────────────────────────────

_stopping = threading.Lock()


def _shut_down():
    """End the server and the workers. A cancelled render or upload gets time to clean up after itself
    (stop ffmpeg and the render pool, delete the partial video)."""
    with _stopping:
        if _stop.is_set():
            return
        _log("Shutting down")
        _stop.set()
        for q in (_job_queue, _reel_queue, _project_queue):
            q.put(None)                                # wake the ones that have nothing to do
        for what in list(_signing_in):
            _stop_signing_in(what)
        _server.shutdown()
        for worker, patience in _workers:
            worker.join(patience)
        _save_reels()
        _server.server_close()
        shutil.rmtree(UPLOAD_DIR, ignore_errors=True)
        print(f"{app.NAME} stopped", flush=True)


def _quit():
    """Quit without asking, even if something is still going. The window goes first, because cleaning up can take a while."""
    if _window:
        _window.hide()
    _shut_down()
    if _window:
        _window.close()


def _last_scheduled():
    """Latest scheduled publish time across YouTube and this app's queue."""
    def parse(t):
        return datetime.fromisoformat(t.replace("Z", "+00:00"))
    with _lock:
        cands = [(j["publish_at"], "queue") for j in _jobs.values()
                 if j["kind"] == "beat" and j["publish_at"]
                 and (j["status"] == "done" or _is_active(j["status"]))]
    out = {"last": None, "source": None}
    try:
        from youtube_uploader import SignInNeeded, last_scheduled_publish
        try:
            yt = last_scheduled_publish()
        except SignInNeeded:
            return {**out, "sign_in": True}
        if yt:
            cands.append((yt, "youtube"))
    except Exception as e:
        out["error"] = f"couldn't read your YouTube schedule: {e}"
        _log(f"  {out['error']}")
    now = datetime.now(timezone.utc)
    cands = [c for c in cands if parse(c[0]) > now]
    if cands:
        out["last"], out["source"] = max(cands, key=lambda c: parse(c[0]))
    return out


# ── HTTP handler ─────────────────────────────────────────────

def _bad(msg):
    raise ValueError(msg)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # silence per-request stderr noise
        pass

    def _send(self, body, ctype="text/html; charset=utf-8", code=200):
        data = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _json(self, obj, code=200):
        self._send(json.dumps(obj), "application/json", code)

    def _static(self, name):
        if name in UI_FILES:
            folder, ctype = UI_DIR, UI_FILES[name]
        elif re.fullmatch(r"Oxanium-[A-Za-z]+\.ttf", name):
            folder, ctype = FONT_DIR, "font/ttf"
        else:
            return self._send("not found", code=404)
        try:
            with open(os.path.join(folder, name), "rb") as f:
                self._send(f.read(), ctype)
        except OSError:
            self._send("not found", code=404)

    def _from_here(self):
        """Only pages this server made may talk to it. A website could otherwise point its own name at
        this computer (DNS rebinding) and read or queue things."""
        host, origin = self.headers.get("Host"), self.headers.get("Origin")
        ours = {f"{name}:{self.server.server_port}" for name in ("127.0.0.1", "localhost")}
        if host in ours and (not origin or urlparse(origin).netloc == host):
            return True
        self.close_connection = True
        self._json({"error": "not allowed from another site"}, 403)

    def do_GET(self):
        if not self._from_here():
            return
        path = urlparse(self.path).path
        if path == "/":
            self._send(_page())
        elif path == "/old":
            self._static("old.html")
        elif path.startswith("/ui/"):
            self._static(path[len("/ui/"):])
        elif path == "/api/jobs":
            with _lock:
                snapshot = {
                    "jobs": {jid: {k: j.get(k) for k in _SNAPSHOT_KEYS[j["kind"]]}
                             for jid, j in _jobs.items()},
                    "log": list(_log_lines[-200:]),
                    "window": _ready.is_set(),
                    "accounts": _accounts(),
                }
            self._json(snapshot)
        elif path == "/api/last_scheduled":
            self._json(_last_scheduled())
        elif path == "/api/buffer/channels":
            self._json(_buffer_channels(refresh="refresh" in self.path))
        elif path == "/api/buffer/capacity":
            self._json(_buffer_capacity())
        elif path == "/api/project/info":
            from src.daw.wrapper import known_plugins
            self._json({"plugins": known_plugins(), "learning": _learning["status"],
                        "save_to": SAVE_FOLDER, "fl_projects": FL_PROJECTS})
        elif path == "/api/settings":
            self._json(_settings())
        elif path == "/api/busy":
            self._send(str(_busy_count()), "text/plain")
        else:
            self._send("not found", code=404)

    def do_POST(self):
        if not self._from_here():
            return
        parsed = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        size = int(self.headers.get("Content-Length", 0) or 0)

        handle = {"/api/submit": self._handle_submit, "/api/submit_reel": self._handle_reel,
                  "/api/project/file": self._handle_project_file, "/api/submit_project": self._handle_project,
                  "/api/project/again": self._handle_project_again, "/api/open": self._handle_open,
                  "/api/sign_in": lambda q, size: _sign_in(_account(q)), "/api/sign_out": lambda q, size: _sign_out(_account(q, "youtube", "beatstars", "buffer")),
                  "/api/sign_in/cancel": lambda q, size: _stop_signing_in(_account(q)) or _accounts(),
                  "/api/youtube/check": lambda q, size: _check_youtube(),
                  "/api/page": lambda q, size: _save_page(self._body(size), old="old" in q),
                  "/api/settings": lambda q, size: _save_settings(self._body(size)),
                  "/api/youtube_client": lambda q, size: _save_youtube_client(self._body(size))}.get(parsed.path)
        if handle:
            self._unread = size
            try:
                done = handle(q, size)
                self._json(done if isinstance(done, dict) else {"id": done})
            except ValueError as e:
                self.rfile.read(self._unread)
                self._json({"error": str(e)}, 400)
            return

        self.rfile.read(size)
        if parsed.path == "/api/quit":
            self._json({"ok": True})
            threading.Thread(target=_quit).start()      # not daemon: it outlives the server it stops
        elif parsed.path == "/api/show":    # someone opened Runout a second time
            if _window:
                _window.show()
            self._json({"ok": True})
        elif parsed.path == "/api/cancel":
            _cancel([int(i) for i in q.get("ids", "").split(",") if i.isdigit()])
            self._json({"ok": True})
        elif parsed.path == "/api/retry":
            job_id = int(q.get("id", 0) or 0)
            with _lock:
                job = _jobs.get(job_id)
                ok = bool(job) and (job["status"].startswith("error")
                                    or job["status"] == "cancelled")
                if ok:
                    job.update(status="queued", cancel=False, note=None)
            if ok:
                (_reel_queue if job["kind"] == "reel" else _job_queue).put(job_id)
                _log(f"Retrying: {job['title']}"
                     + (" (upload only)" if job.get("render") else "")
                     + (" (posts only)" if job.get("asset_id") else ""))
            self._json({"ok": ok}, 200 if ok else 409)
        elif parsed.path == "/api/project/learn":
            busy = _learning["status"].startswith("reading")
            if not busy:
                _learning["status"] = "reading 0%"
                threading.Thread(target=_learn_plugins, args=(q.get("folder", "").strip() or FL_PROJECTS,),
                                 daemon=True).start()
            self._json({"ok": not busy})
        elif parsed.path == "/api/clear":   # drop finished jobs from the list
            with _lock:
                for jid in [jid for jid, j in _jobs.items() if not _is_active(j["status"])]:
                    job = _jobs.pop(jid)
                    if job["kind"] == "project":
                        shutil.rmtree(job["path"], ignore_errors=True)   # the uploaded copy
                    else:
                        _remove_quietly(job["path"])
            _save_reels()
            self._json({"ok": True})
        else:
            self._send("not found", code=404)

    def _handle_submit(self, q, size):
        filename = os.path.basename(q.get("filename", "beat.mp3"))
        title = q.get("title", "").strip() or os.path.splitext(filename)[0]

        beatstars = q.get("beatstars", "").strip()
        if beatstars and not beatstars.startswith(("http://", "https://")):
            _bad(f'BeatStars link for "{title}" isn\'t a URL')

        yt_title = q.get("yt_title", "").strip() or None
        if yt_title and (len(yt_title) > 100 or "<" in yt_title or ">" in yt_title):
            _bad(f'YouTube title for "{title}" must be ≤100 characters with no < or >')

        publish_at = _parse_publish_at(q, title)
        job_id = next(_job_ids)
        audio_path = self._save_body(job_id, filename, size)

        scheme = q.get("scheme", "")
        privacy = q.get("privacy", "public")
        job = {
            "kind": "beat",
            "path": audio_path,
            "filename": filename,
            "title": title,
            "bpm": q.get("bpm", "").strip() or None,
            "producer": q.get("producer", "").strip() or app.settings()["producer"],
            "tags": [t.strip() for t in q.get("tags", "").split(",") if t.strip()],
            "beatstars_url": beatstars,
            "yt_title": yt_title,
            "privacy": privacy if privacy in ("public", "unlisted", "private") else "public",
            "publish_at": publish_at,
            # "random" is picked here so the page can show the beat in its real colours
            "scheme": scheme if scheme in COLOR_SCHEMES else pick_random_scheme()[0],
            "skip_youtube": q.get("skip") == "1",
            "delete_render": q.get("del") == "1",
            "prompts": q.get("prompts", "1") == "1",
            "bs_upload": q.get("bs") == "1" and not beatstars and q.get("skip") != "1",
            "status": "queued",
            "url": None,
            "render": None,
        }
        with _lock:
            _jobs[job_id] = job
        _job_queue.put(job_id)
        _log(f"Queued: {title} ({filename})"
             + (f" — scheduled {publish_at}" if publish_at else "")
             + ("" if beatstars or job["bs_upload"] else " — no BeatStars link"))
        return job_id

    def _save_body(self, job_id, filename, size, folder=None):
        return self._write_body(os.path.join(folder or UPLOAD_DIR, f"{job_id}_{filename}"), filename, size)

    def _write_body(self, path, filename, size):
        with open(path, "wb") as f:
            remaining = size
            while remaining > 0:
                chunk = self.rfile.read(min(remaining, 1 << 20))
                if not chunk:
                    break
                f.write(chunk)
                remaining -= len(chunk)
        if remaining:
            _remove_quietly(path)
            _bad(f"{filename}: upload to the app was cut off")
        return path

    # A Live project arrives file by file into its own folder ("batch"), so a
    # dropped folder keeps its layout. submit_project then queues that folder.
    def _batch_dir(self, q):
        batch = q.get("batch", "")
        if not BATCH_ID.match(batch):
            _bad("bad project id")
        return os.path.join(UPLOAD_DIR, "projects", batch)

    def _handle_project_file(self, q, size):
        parts = q.get("path", "").split("/")
        if any(p in ("", ".", "..") or "\\" in p or "\0" in p for p in parts):
            _bad("bad file name")
        if os.path.splitext(parts[-1])[1].lower() not in PROJECT_EXTS:
            _bad(f"{parts[-1]} isn't part of an Ableton or FL project")
        path = os.path.join(self._batch_dir(q), *parts)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self._write_body(path, parts[-1], size)
        if q.get("mtime", "").isdigit():           # keeps "newest set" meaningful
            os.utime(path, (int(q["mtime"]) / 1000,) * 2)
        return parts[-1]

    def _handle_project(self, q, size):
        folder = self._batch_dir(q)
        try:
            top = os.listdir(folder)
        except OSError:
            _bad("nothing was uploaded")
        filename = os.path.basename(q.get("filename", "")) or "Project"
        title = q.get("title", "").strip() or os.path.splitext(filename)[0]
        save_to = os.path.expanduser(q.get("save_to", "").strip() or SAVE_FOLDER)
        if not os.path.isabs(save_to):
            _bad("the save folder must be a full path, like ~/Documents/Beats")
        zips = [f for f in top if f.lower().endswith(".zip")]
        job_id = next(_job_ids)
        job = {
            "kind": "project",
            "path": folder,
            "source": os.path.join(folder, zips[0]) if zips else folder,
            "filename": filename,
            "title": title,
            "pick": q.get("pick", "").strip() or None,
            "save_to": save_to,
            "as_zip": q.get("zip") == "1",
            "samples": _folders(q.get("samples", "")),
            "status": "queued",
            "url": None,
            "result": None,
        }
        with _lock:
            _jobs[job_id] = job
        _project_queue.put(job_id)
        _log(f"Queued to convert: {title} ({filename})")
        return job_id

    def _project_job(self, q):
        with _lock:
            job = _jobs.get(int(q.get("id", 0) or 0))
        if not job or job["kind"] != "project":
            _bad("that project is gone from the list")
        return job

    def _handle_project_again(self, q, size):
        """Convert once more, e.g. after a failure or with a folder that has the missing samples."""
        job, folders = self._project_job(q), _folders(q.get("samples", ""))
        with _lock:
            if _is_active(job["status"]):
                _bad("it's still converting")
            job.update(samples=folders, status="queued", url=None, result=None, cancel=False)
        _project_queue.put(int(q["id"]))
        _log(f"Converting again: {job['title']}")
        return q["id"]

    def _handle_open(self, q, size):
        with _lock:
            job = _jobs.get(int(q.get("id", 0) or 0))
        _open_result(job or _bad("it's gone from the list"), q.get("what"))
        return q["id"]

    def _body(self, size, most=1 << 20):
        self._unread = 0
        if size > most:
            self.close_connection = True
            _bad("that file is too large")
        return self.rfile.read(size)

    def _handle_reel(self, q, size):
        filename = os.path.basename(q.get("filename", "reel.mp4"))
        if os.path.splitext(filename)[1].lower() not in VIDEO_EXTS:
            _bad(f"{filename} isn't a video Buffer accepts (mp4 / mov / m4v / webm / avi)")
        title = q.get("title", "").strip() or os.path.splitext(filename)[0]

        channels = {s: q[f"ch_{s}"].strip() for s in ("instagram", "tiktok", "youtube")
                    if q.get(f"ch_{s}", "").strip()}
        if not channels:
            _bad("pick at least one Buffer channel (Instagram / TikTok / YouTube)")

        job = {
            "kind": "reel",
            "filename": filename,
            "title": title,
            "caption": q.get("caption", "").strip(),
            "keyword": q.get("keyword", "").strip(),
            "cta": q.get("cta", "").strip(),
            "cta_all": q.get("cta_all") == "1",
            "ig_mode": q.get("ig_mode", "reel"),
            "collabs": [c.lstrip("@") for c in re.split(r"[\s,]+", q.get("collabs", "")) if c.lstrip("@")],
            "trial_delay": min(max(int(q.get("trial_delay") or 0), 0), 168),
            "yt_title": q.get("yt_title", "").strip() or title,
            "yt_privacy": q.get("yt_privacy", "public"),
            "publish_at": _parse_publish_at(q, title),
            "channels": channels,
            "draft": q.get("draft") == "1",
            "when_full": "stop" if q.get("when_full") == "stop" else "wait",
            "status": "queued",
            "url": None,
            "asset_id": None,
            "asset_at": 0,
            "posts": {},
        }
        if job["ig_mode"] not in IG_POSTS:
            _bad(f'bad Instagram mode for "{title}"')
        if "instagram" not in channels:
            job["collabs"] = []
        if len(job["collabs"]) > 5:
            _bad(f'"{title}": Instagram allows at most 5 collaborators')
        for c in job["collabs"]:
            if not IG_USERNAME.match(c):
                _bad(f'"{title}": "{c}" isn\'t an Instagram username')
        if job["collabs"] and job["ig_mode"].startswith("trial"):
            _bad(f'"{title}": trial Reels can\'t have collaborators — use "Reel + Trial copy" '
                 '(collaborators go on the normal Reel)')
        if job["yt_privacy"] not in ("public", "unlisted", "private"):
            job["yt_privacy"] = "public"
        for service in channels:
            text = _reel_text(job, service)
            if service in ("instagram", "tiktok") and len(text) > 2200:
                _bad(f'"{title}": {REEL_SERVICE_NAMES[service]} caption is over 2200 characters')
            if service == "instagram" and text.count("#") > 30:
                _bad(f'"{title}": Instagram allows at most 30 hashtags')
        if "youtube" in channels:
            yt = job["yt_title"]
            if len(yt) > 100 or "<" in yt or ">" in yt:
                _bad(f'YouTube title for "{title}" must be ≤100 characters with no < or >')
            if "<" in _reel_text(job, "youtube") or ">" in _reel_text(job, "youtube"):
                _bad(f'"{title}": YouTube descriptions can\'t contain < or >')
        if not job["draft"]:
            with _lock:
                others = [dict(j) for j in _jobs.values() if j["kind"] == "reel"
                          and not j["draft"] and _is_active(j["status"])]
            queued = []
            for j in others:
                left = _pending_targets(j)
                dues = _reel_dues(j, left, quiet=True)
                queued += [(t[2], dues[t[0]]) for t in left]
            targets = _reel_targets(job)
            problem = _daily_limit_problem(targets, _reel_dues(job, targets, quiet=True), queued)
            if problem:
                _bad(problem)

        job_id = next(_job_ids)
        job["path"] = self._save_body(job_id, filename, size, folder=REEL_STATE_DIR)
        with _lock:
            _jobs[job_id] = job
        _save_reels()
        _reel_queue.put(job_id)
        ig = {"trial_auto": " — IG trial (auto-share)", "trial_manual": " — IG trial (manual share)",
              "both_auto": " — IG Reel + trial copy (auto-share)",
              "both_manual": " — IG Reel + trial copy (manual share)"}
        _log(f"Queued reel: {title} → {', '.join(REEL_SERVICE_NAMES[s] for s in channels)}"
             + (ig.get(job["ig_mode"], "") if "instagram" in channels else "")
             + (f" — scheduled {job['publish_at']}" if job["publish_at"] else "")
             + (f" — collab @{', @'.join(job['collabs'])}" if job["collabs"] else "")
             + (f" — ManyChat keyword {job['keyword']}" if job["keyword"] else "")
             + (" — DRAFTS" if job["draft"] else ""))
        return job_id


def _account(q, *known):
    what = q.get("what")
    return what if what in (known or ("youtube", "beatstars")) else _bad("no such account")


def _folders(text):
    """Extra sample folders, one per line."""
    out = [os.path.expanduser(line.strip()) for line in text.splitlines() if line.strip()]
    for f in out:
        if not os.path.isdir(f):
            _bad(f"there's no folder at {f}")
    return out


def _parse_publish_at(q, title):
    """The submitted publish time as UTC 'YYYY-MM-DDTHH:MM:SSZ', or None."""
    publish_at = q.get("publish_at", "").strip() or None
    if publish_at:
        try:
            when = datetime.fromisoformat(publish_at.replace("Z", "+00:00"))
        except ValueError:
            _bad(f'bad publish time for "{title}"')
        if when.tzinfo is None or when <= datetime.now(timezone.utc):
            _bad(f'publish time for "{title}" is in the past')
        publish_at = when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return publish_at


VIDEO_EXTS = (".mp4", ".mov", ".m4v", ".webm", ".avi")

_SNAPSHOT_KEYS = {
    "beat": ("kind", "status", "url", "filename", "title", "bpm", "producer",
             "beatstars_url", "publish_at", "skip_youtube", "tags", "yt_title", "scheme", "bs_upload", "note"),
    "reel": ("kind", "status", "url", "filename", "title", "caption", "keyword",
             "ig_mode", "collabs", "trial_delay", "yt_title", "publish_at", "channels", "draft", "note"),
    "project": ("kind", "status", "url", "filename", "title", "as_zip", "result"),
}


# ── Page (ui/) ───────────────────────────────────────────────

UI_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ui")
UI_FILES = {
    "style.css": "text/css; charset=utf-8",
    "scene.js": "text/javascript; charset=utf-8",
    "app.js": "text/javascript; charset=utf-8",
    "icon.svg": "image/svg+xml",
    "old.html": "text/html; charset=utf-8",
}


def _palettes():
    """Every scheme's colours for the page: {key: {name, light: {...}, dark: {...}}}."""
    out = {}
    for key, scheme in COLOR_SCHEMES.items():
        pal = build_palette(scheme)
        out[key] = {"name": scheme["name"],
                    "light": {k: ints(v[0]) for k, v in pal.items()},
                    "dark": {k: ints(v[1]) for k, v in pal.items()}}
    return out


def _page():
    with open(os.path.join(UI_DIR, "index.html"), encoding="utf-8") as f:
        page = f.read()
    here = {"mac": system.MAC, "windows": system.WINDOWS, "version": app.VERSION, "renders": system.tilde(app.RENDERS),
            "saved": app.page_choices()}
    return page.replace("__PALETTES__", json.dumps(_palettes())).replace("__HERE__", json.dumps(here).replace("<", "\\u003c"))


def main():
    global UPLOAD_DIR, _server, _window
    ap = argparse.ArgumentParser(description=app.NAME)
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--no-window", action="store_true", help="only run the server")
    args = ap.parse_args()

    for stream in (sys.stdout, sys.stderr):        # a Windows console can't print every character
        if stream:
            stream.reconfigure(errors="replace")

    try:
        _server = system.LocalServer(("127.0.0.1", args.port), Handler)
    except OSError:
        if _show_running(args.port):
            return
        _server = system.LocalServer(("127.0.0.1", 0), Handler)      # something else has that port
    url = f"http://127.0.0.1:{_server.server_port}"
    server = threading.Thread(target=_server.serve_forever, args=(0.1,), daemon=True)
    server.start()
    app.move_in(log=_log)
    if not args.no_window:
        from src import window
        if not window.available():
            return
        _window = window
    UPLOAD_DIR = tempfile.mkdtemp(prefix="runout-")
    os.makedirs(REEL_STATE_DIR, exist_ok=True)
    _load_reels()

    for work, patience in ((_worker, WORKER_JOIN_TIMEOUT), (_reel_worker, 5), (_project_worker, 5)):
        _workers.append((threading.Thread(target=work, daemon=True), patience))
        _workers[-1][0].start()
    threading.Thread(target=_look_in, daemon=True).start()
    print(f"{app.NAME} {app.VERSION} at {url}", flush=True)

    if _window:
        _ask_browser_for_old_choices(url)
        light, dark = build_palette(COLOR_SCHEMES["ember"])["bg"]
        _window.run(url, "#%02x%02x%02x" % tuple(ints(dark if system.dark_mode() else light)), stop=_shut_down,
                    busy=lambda: not _stop.is_set() and _busy_count(), ready=_ready.set)
    else:
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: threading.Thread(target=_shut_down).start())
        while server.is_alive():
            server.join(0.5)
    _shut_down()


def _show_running(port):
    """Is Runout open already? Then bring its window to the front."""
    try:
        with urlopen(Request(f"http://127.0.0.1:{port}/api/show", method="POST"), timeout=3) as r:
            return r.status == 200
    except OSError:
        return False


def _ask_browser_for_old_choices(url):
    """Runout used to be a browser tab, and its page choices were kept by the browser. Someone who has
    settings but no choices comes from there: open a small page once that hands them over."""
    if app.PAGE.exists():
        return
    used_before = app.SETTINGS.exists() or app.AUTH.exists()
    app.save_page_choices({})
    if used_before and url.endswith(f":{PORT}"):          # browsers keep them per address
        system.open_url(url + "/old")


if __name__ == "__main__":
    main()
