# gui.py
"""Local web GUI for the beat upload pipeline.

Usage:
    python gui.py                 # opens http://127.0.0.1:8765 in your browser
    python gui.py --no-browser    # just serve (open the URL yourself)

Drag & drop beats onto the page, give each its title / BeatStars link /
publish time, hit Start. Beats are processed one at a time: render → YouTube
upload (optionally scheduled), then the local render is deleted.

Reels mode: drop finished vertical videos; each is uploaded to Buffer once
and scheduled as an Instagram Reel (normal or trial), a TikTok and a YouTube
Short (see buffer_uploader.py). Reels have their own queue, so they never
wait behind a beat render.

Background mode: once beats are queued you can close the tab. Processing
continues (the Mac is kept awake, a notification fires per beat), and the
app quits itself when the queue is empty and no page is open.

Stdlib only — no extra GUI dependencies. The server binds to localhost.
"""

import argparse
import itertools
import json
import os
import queue
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import webbrowser
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

from src.config import COLOR_SCHEMES

PORT = 8765
PAGE_GONE_GRACE = 10        # s after the last tab closes before auto-quit (if idle)
NO_PAGE_TIMEOUT = 15 * 60   # s without any page polling (crashed browser) before auto-quit
WORKER_JOIN_TIMEOUT = 20    # s to let a cancelled render/upload clean up on quit

# Created in main(), not at import: render workers use the "spawn" start
# method, which re-imports this module in every worker process.
UPLOAD_DIR = None

_jobs = {}                # id -> job dict (see _handle_submit)
_log_lines = []
_lock = threading.Lock()
_job_queue = queue.Queue()        # beats (render + upload, slow)
_reel_queue = queue.Queue()       # reels (Buffer upload + posts)
_job_ids = itertools.count(1)
_stop = threading.Event()
_instance = uuid.uuid4().hex[:8]   # lets an open page notice an app restart
_last_seen = time.monotonic()      # monotonic: doesn't jump across laptop sleep
_closed_at = None
_server = None


# ── State helpers ────────────────────────────────────────────

def _log(msg):
    line = f"{time.strftime('%H:%M:%S')} {msg}"
    print(line, flush=True)      # → ~/Library/Logs/BeatUploader.log under the .app
    with _lock:
        _log_lines.append(line)
        del _log_lines[:-500]


def _set_status(job_id, status):
    with _lock:
        _jobs[job_id]["status"] = status


def _is_active(status):
    return not (status == "done" or status == "cancelled" or status.startswith("error"))


def _busy_count():
    with _lock:
        return sum(1 for j in _jobs.values() if _is_active(j["status"]))


def _notify(msg):
    """macOS notification banner; silently skipped elsewhere."""
    if sys.platform != "darwin":
        return
    try:
        subprocess.Popen(
            ["osascript", "-e", "on run argv",
             "-e", 'display notification (item 1 of argv) with title "Beat Uploader"',
             "-e", "end run", msg],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        pass


class _KeepAwake:
    """Hold off idle sleep while jobs run, so set-and-forget batches finish."""

    def __init__(self):
        self.proc = None

    def on(self):
        if sys.platform == "darwin" and self.proc is None:
            try:
                self.proc = subprocess.Popen(["caffeinate", "-is", "-w", str(os.getpid())])
            except OSError:
                pass

    def off(self):
        if self.proc is not None:
            self.proc.terminate()
            self.proc = None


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
    from src.pipeline import render_beat, upload_beat  # heavy import, deferred

    awake = _KeepAwake()
    ran_any = False
    while not _stop.is_set():
        try:
            job_id = _job_queue.get(timeout=0.5)
        except queue.Empty:
            continue
        with _lock:
            job = dict(_jobs[job_id])
        if not _is_active(job["status"]):      # cleared/finished while queued
            continue
        awake.on()
        ran_any = True
        try:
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
                    should_stop=_stop.is_set,
                )
                with _lock:
                    _jobs[job_id]["render"] = render   # a retry can skip straight to upload

            if job["bs_upload"] and not job["beatstars_url"]:
                from beatstars_uploader import upload_track
                _set_status(job_id, "BeatStars upload")
                bs_url = upload_track(
                    job["path"], job["title"], bpm=render["bpm"], key=render["key"],
                    visibility=job["privacy"], tags=job["tags"], log=_log,
                    should_stop=_stop.is_set)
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
                    should_stop=_stop.is_set,
                )
            with _lock:
                _jobs[job_id]["status"] = "done"
                _jobs[job_id]["url"] = url
            _remove_quietly(job["path"])           # the uploaded audio copy
            verb = "rendered" if job["skip_youtube"] else (
                "scheduled" if job["publish_at"] else "uploaded")
            _notify(f"✓ {job['title']} {verb}")
        except Exception as e:
            if _stop.is_set():
                _set_status(job_id, "cancelled")
                _log(f"Cancelled: {job['title']}")
            else:
                _set_status(job_id, f"error: {e}")
                _log(f"ERROR ({job['title']}): {e}")
                _notify(f"✗ {job['title']} failed: {e}")

        if _job_queue.empty() and _busy_count() == 0:
            awake.off()
            if ran_any and not _stop.is_set():
                _log("Queue finished")
                _notify("Queue finished")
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


REEL_STATE_DIR = os.path.expanduser("~/Library/Application Support/Beat Uploader/reels")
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
        if not os.path.exists(job.get("path", "")):
            _log(f"  can't resume {job.get('title')}: its video copy is gone")
            continue
        if not job["status"].startswith("error"):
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
    with _lock:
        job = json.loads(json.dumps(_jobs[job_id]))
    if not _is_active(job["status"]):
        return False
    if job.get("asset_id") and time.time() - job["asset_at"] < ASSET_MAX_AGE:
        _set_status(job_id, READY)
        return True
    awake.on()
    try:
        org = bu.organization_id()
        _set_status(job_id, "uploading 0%")
        asset = bu.upload_video(
            job["path"], org, log=_log, should_stop=_stop.is_set, filename=job["filename"],
            progress=lambda f: _set_status(job_id, f"uploading {int(f * 100)}%"))
        _set_status(job_id, "Buffer processing")
        asset_id = bu.wait_until_ready(asset, org, log=_log, should_stop=_stop.is_set)
        with _lock:                  # a retry / later slot reuses the upload
            _jobs[job_id].update(asset_id=asset_id, asset_at=time.time(), status=READY)
        return True
    except Exception as e:
        if _stop.is_set():
            _set_status(job_id, "cancelled")
            _log(f"Cancelled: {job['title']}")
        else:
            _set_status(job_id, f"error: {e}")
            _log(f"ERROR ({job['title']}): {e}")
            _notify(f"✗ {job['title']} failed: {e}")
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
        if time.time() - job["asset_at"] > ASSET_MAX_AGE:      # Buffer drops old uploads
            with _lock:
                _jobs[job_id]["status"] = "queued"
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

        if errors:
            status = "error: " + "; ".join(errors)
            _log(f"ERROR ({job['title']}): {'; '.join(errors)}")
            _notify(f"✗ {job['title']} failed: {'; '.join(errors)}")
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
            _notify(f"✓ {job['title']} {'saved as drafts' if job['draft'] else 'scheduled'} on Buffer")
        with _lock:
            _jobs[job_id]["status"] = status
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
    awake = _KeepAwake()
    next_pass = None
    while not _stop.is_set():
        try:
            job_id = _reel_queue.get(timeout=1)
        except queue.Empty:
            job_id = None
        if job_id is not None and _upload_reel(job_id, awake):
            next_pass = 0
        if not _reel_queue.empty():
            continue
        awake.off()
        if next_pass is not None and time.monotonic() >= next_pass:
            next_pass = _schedule_pass()
    awake.off()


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
    if _channels_cache is None or refresh:
        import buffer_uploader as bu
        try:
            chans = [c for c in bu.list_channels() if c["service"] in bu.SERVICES]
            _channels_cache = {"channels": chans}
        except Exception as e:
            return {"channels": [], "error": str(e)}
    return _channels_cache


# ── Shutdown ─────────────────────────────────────────────────

def _request_shutdown(reason):
    """Stop the worker (cancels any render/upload) and the HTTP server."""
    if _stop.is_set():
        return
    _log(f"Shutting down: {reason}")
    _stop.set()
    # shutdown() blocks until serve_forever returns → never call it on the
    # serving thread itself.
    threading.Thread(target=_server.shutdown, daemon=True).start()


def _watchdog():
    """Quit on our own once nothing is queued and no page is open."""
    while not _stop.wait(2):
        if _busy_count():
            continue
        now = time.monotonic()
        with _lock:
            seen, closed = _last_seen, _closed_at
        if closed is not None and seen <= closed and now - closed > PAGE_GONE_GRACE:
            _request_shutdown("page closed and queue empty")
        elif now - seen > NO_PAGE_TIMEOUT:
            _request_shutdown("no page open for 15 min and queue empty")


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
        from youtube_uploader import last_scheduled_publish
        yt = last_scheduled_publish(log=_log)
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

    def do_GET(self):
        global _last_seen
        path = urlparse(self.path).path
        if path == "/":
            self._send(PAGE)
        elif path == "/api/jobs":
            with _lock:
                _last_seen = time.monotonic()
                snapshot = {
                    "instance": _instance,
                    "jobs": {jid: {k: j.get(k) for k in _SNAPSHOT_KEYS[j["kind"]]}
                             for jid, j in _jobs.items()},
                    "log": list(_log_lines[-200:]),
                }
            self._json(snapshot)
        elif path == "/api/last_scheduled":
            self._json(_last_scheduled())
        elif path == "/api/buffer/channels":
            self._json(_buffer_channels(refresh="refresh" in self.path))
        elif path == "/api/buffer/capacity":
            self._json(_buffer_capacity())
        elif path == "/api/busy":           # used by the .app's quit handler
            self._send(str(_busy_count()), "text/plain")
        else:
            self._send("not found", code=404)

    def do_POST(self):
        global _closed_at
        parsed = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        size = int(self.headers.get("Content-Length", 0) or 0)

        if parsed.path in ("/api/submit", "/api/submit_reel"):
            handle = self._handle_submit if parsed.path == "/api/submit" else self._handle_reel
            try:
                self._json({"id": handle(q, size)})
            except ValueError as e:
                self.rfile.read(size)
                self._json({"error": str(e)}, 400)
            return

        self.rfile.read(size)
        if parsed.path == "/api/quit":
            self._json({"ok": True})
            _request_shutdown("quit from the page")
        elif parsed.path == "/api/bye":     # sendBeacon from a closing tab
            with _lock:
                _closed_at = time.monotonic()
            self._json({"ok": True})
        elif parsed.path == "/api/retry":
            job_id = int(q.get("id", 0) or 0)
            with _lock:
                job = _jobs.get(job_id)
                ok = bool(job) and (job["status"].startswith("error")
                                    or job["status"] == "cancelled")
                if ok:
                    job["status"] = "queued"
            if ok:
                (_reel_queue if job["kind"] == "reel" else _job_queue).put(job_id)
                _log(f"Retrying: {job['title']}"
                     + (" (upload only)" if job.get("render") else "")
                     + (" (posts only)" if job.get("asset_id") else ""))
            self._json({"ok": ok}, 200 if ok else 409)
        elif parsed.path == "/api/beatstars/login":
            def run():
                from beatstars_uploader import login
                try:
                    login(log=_log)
                except Exception as e:
                    _log(f"BeatStars login failed: {e}")
            threading.Thread(target=run, daemon=True).start()
            self._json({"ok": True})
        elif parsed.path == "/api/clear":   # drop finished jobs from the list
            with _lock:
                for jid in [jid for jid, j in _jobs.items() if not _is_active(j["status"])]:
                    _remove_quietly(_jobs.pop(jid)["path"])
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
            "producer": q.get("producer", "").strip() or "pk",
            "tags": [t.strip() for t in q.get("tags", "").split(",") if t.strip()],
            "beatstars_url": beatstars,
            "yt_title": yt_title,
            "privacy": privacy if privacy in ("public", "unlisted", "private") else "public",
            "publish_at": publish_at,
            "scheme": scheme if scheme in COLOR_SCHEMES else None,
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
        path = os.path.join(folder or UPLOAD_DIR, f"{job_id}_{filename}")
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
             "beatstars_url", "publish_at", "skip_youtube", "tags", "yt_title"),
    "reel": ("kind", "status", "url", "filename", "title", "caption", "keyword",
             "ig_mode", "collabs", "trial_delay", "yt_title", "publish_at", "channels", "draft"),
}


# ── Page ─────────────────────────────────────────────────────

SCHEME_OPTIONS = "".join(f'<option value="{k}">{v["name"]}</option>'
                         for k, v in COLOR_SCHEMES.items())

PAGE = r"""<!doctype html>
<html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Beat Uploader</title>
<link rel="icon" href="data:image/svg+xml,<svg xmlns=%22http://www.w3.org/2000/svg%22 viewBox=%220 0 100 100%22><text y=%22.9em%22 font-size=%2290%22>🎧</text></svg>">
<style>
  :root {
    color-scheme: dark;
    --bg: #0f1116; --card: #161a22; --card2: #1b202b; --border: #262c39;
    --text: #e9ecf2; --dim: #8b94a7;
    --acc1: #7c5cff; --acc2: #4f9cff;
    --grad: linear-gradient(120deg, var(--acc1), var(--acc2));
    --ok: #4ade80; --err: #f87171; --warn: #fbbf24;
  }
  * { box-sizing: border-box; }
  body {
    font-family: -apple-system, "SF Pro Text", "Segoe UI", sans-serif;
    background:
      radial-gradient(900px 400px at 80% -10%, rgba(124,92,255,.14), transparent),
      radial-gradient(700px 300px at 10% -10%, rgba(79,156,255,.10), transparent),
      var(--bg);
    color: var(--text); max-width: 980px; margin: 0 auto; padding: 32px 20px 60px;
  }
  header { display: flex; align-items: baseline; gap: 12px; margin-bottom: 22px; }
  h1 {
    font-size: 22px; letter-spacing: 4px; margin: 0; font-weight: 800;
    background: var(--grad); -webkit-background-clip: text;
    background-clip: text; color: transparent;
  }
  header small { color: var(--dim); letter-spacing: 1px; }

  #drop, .dropzone {
    border: 2px dashed #38415a; border-radius: 16px; padding: 42px 20px;
    text-align: center; color: var(--dim); cursor: pointer;
    transition: all .18s ease; margin-bottom: 18px; background: rgba(255,255,255,.015);
  }
  #drop .icon, .dropzone .icon { font-size: 34px; display: block; margin-bottom: 8px;
                filter: grayscale(.4); transition: all .18s ease; }
  #drop .hint, .dropzone .hint { font-size: 12px; opacity: .7; }
  #drop.over, #drop:hover, .dropzone.over, .dropzone:hover {
    border-color: var(--acc1); color: var(--text);
    background: rgba(124,92,255,.06);
    box-shadow: 0 0 0 4px rgba(124,92,255,.08), 0 10px 40px -18px rgba(124,92,255,.5);
  }
  #drop.over .icon, #drop:hover .icon, .dropzone.over .icon, .dropzone:hover .icon { transform: translateY(-3px) scale(1.12); filter: none; }

  .card { background: var(--card); border: 1px solid var(--border);
          border-radius: 14px; margin-bottom: 18px; overflow: hidden; }
  .cardHead { display: flex; justify-content: space-between; align-items: center;
              padding: 10px 14px 0; font-size: 11px; color: var(--dim); }
  .cardHead button { background: none; border: 1px solid var(--border); color: var(--dim);
                     border-radius: 8px; padding: 4px 10px; font-size: 11px; cursor: pointer; }
  .cardHead button:hover { color: var(--text); border-color: var(--acc1); }

  table { width: 100%; border-collapse: collapse; }
  th { text-align: left; color: var(--dim); font-size: 10px; letter-spacing: 1.5px;
       text-transform: uppercase; padding: 10px 14px 6px; }
  td { padding: 8px 14px; border-top: 1px solid var(--border); font-size: 14px;
       vertical-align: middle; }
  td.file { color: var(--dim); font: 12px ui-monospace, monospace; max-width: 190px;
            overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  tr.detailRow td { border-top: 0; padding: 0 14px 12px; }
  .detail { display: flex; gap: 10px; align-items: center; margin-bottom: 6px; }
  .detail input {
    background: var(--card2); color: var(--text); font-size: 12px;
    border: 1px solid var(--border); border-radius: 7px; padding: 5px 8px; outline: 0;
  }
  .detail input:focus { border-color: var(--acc1); }
  .detail input:disabled { color: var(--dim); background: transparent; }
  .detail input.bs { flex: 1.4; min-width: 0; font-family: ui-monospace, "SF Mono", monospace; }
  .detail input.tags { flex: 1; min-width: 0; }
  .detail input.yt { flex: 1; min-width: 0; font-family: ui-monospace, "SF Mono", monospace; }
  .detail input.custom { border-color: var(--acc1); }
  .detail .reset { background: none; border: 0; color: var(--acc2); cursor: pointer;
                   font-size: 13px; padding: 0 2px; }
  .detail .count { font: 10px ui-monospace, monospace; color: var(--dim); min-width: 44px; }
  .detail .count.over { color: var(--err); }
  .detail input.bad { border-color: var(--err); }
  .detail label { font-size: 10px; letter-spacing: 1.5px; text-transform: uppercase;
                  color: var(--dim); }
  .preview { font: 11px ui-monospace, "SF Mono", monospace; color: #66708a;
             overflow-wrap: anywhere; }
  .preview b { color: #8b94a7; font-weight: 600; }
  .preview .sched { color: var(--acc2); }
  .preview .warn { color: var(--warn); }
  td > input {
    width: 100%; background: transparent; color: var(--text); font-size: 14px;
    border: 0; border-bottom: 1px solid transparent; padding: 4px 2px; outline: 0;
  }
  td > input:hover:not(:disabled) { border-bottom-color: var(--border); }
  td > input:focus { border-bottom-color: var(--acc1); }
  td > input:disabled { color: var(--dim); }

  .pill { display: inline-block; font-size: 11px; font-weight: 600; padding: 3px 10px;
          border-radius: 99px; letter-spacing: .5px; max-width: 220px;
          overflow: hidden; text-overflow: ellipsis; white-space: nowrap; vertical-align: middle; }
  .pill.queued  { background: #262c39; color: var(--dim); }
  .pill.busy    { background: rgba(79,156,255,.15); color: var(--acc2); }
  .pill.done    { background: rgba(74,222,128,.14); color: var(--ok); }
  .pill.error   { background: rgba(248,113,113,.14); color: var(--err); }
  .bar { width: 100px; height: 6px; background: #262c39; border-radius: 99px;
         overflow: hidden; display: inline-block; vertical-align: middle; margin-right: 8px; }
  .bar > div { height: 100%; background: var(--grad); border-radius: 99px;
               transition: width .4s ease; }
  .pct { font-size: 11px; color: var(--acc2); font-weight: 600; }
  td .x { background: none; border: 0; color: var(--dim); cursor: pointer;
          font-size: 14px; padding: 2px 6px; border-radius: 6px; }
  td .x:hover { color: var(--err); background: rgba(248,113,113,.1); }
  td .x.retry:hover { color: var(--acc2); background: rgba(79,156,255,.1); }

  .opts { display: grid; grid-template-columns: repeat(3, 1fr); gap: 14px; padding: 16px; }
  .opts label { display: block; font-size: 10px; letter-spacing: 1.5px;
                text-transform: uppercase; color: var(--dim); margin-bottom: 5px; }
  .opts input, .opts select, .opts button {
    width: 100%; background: var(--card2); color: var(--text); font-size: 13px;
    border: 1px solid var(--border); border-radius: 8px; padding: 8px 10px; outline: 0;
    transition: border-color .15s;
  }
  .opts input:focus, .opts select:focus { border-color: var(--acc1); }
  .opts .row { display: flex; gap: 8px; }
  .opts .row input[type=number] { width: 64px; flex: none; }
  .opts .row button { width: auto; cursor: pointer; white-space: nowrap; }
  .opts .row button:hover { border-color: var(--acc1); }
  .opts .check { display: flex; align-items: center; gap: 8px; }
  .opts .check input { width: auto; accent-color: var(--acc1); }
  .opts .check label { margin: 0; text-transform: none; font-size: 13px;
                       letter-spacing: 0; color: var(--text); }
  .opts .span2 { grid-column: span 2; }
  .opts .check button.mini { width: auto; padding: 4px 9px; font-size: 11px; cursor: pointer;
                             color: var(--dim); margin-left: auto; }
  .opts .check button.mini:hover { color: var(--text); border-color: var(--acc1); }

  #start, .startBtn {
    width: 100%; padding: 14px; font-size: 15px; font-weight: 700; letter-spacing: 1px;
    border: 0; border-radius: 12px; background: var(--grad); color: white; cursor: pointer;
    transition: all .15s ease; box-shadow: 0 8px 24px -10px rgba(124,92,255,.55);
  }
  #start:hover:not(:disabled), .startBtn:hover:not(:disabled) { transform: translateY(-1px);
    box-shadow: 0 12px 30px -10px rgba(124,92,255,.7); }
  #start:disabled, .startBtn:disabled { background: #262c39; color: #566; cursor: default; box-shadow: none; }

  #log {
    background: #0b0d11; border: 1px solid var(--border); border-radius: 12px;
    padding: 12px 14px; height: 190px; overflow-y: auto;
    font: 11px/1.6 ui-monospace, "SF Mono", monospace; color: #7fd1a0;
    white-space: pre-wrap; margin-top: 18px;
  }
  #modes { margin-left: auto; display: flex; gap: 4px; background: var(--card);
           border: 1px solid var(--border); border-radius: 10px; padding: 3px; }
  #modes button { background: none; border: 0; color: var(--dim); font-size: 12px;
                  font-weight: 600; letter-spacing: 1px; padding: 6px 14px; border-radius: 7px;
                  cursor: pointer; }
  #modes button.on { background: var(--grad); color: white; }
  .detail textarea {
    flex: 1; min-width: 0; min-height: 54px; resize: vertical; font: 12px/1.4 -apple-system, sans-serif;
    background: var(--card2); color: var(--text); border: 1px solid var(--border);
    border-radius: 7px; padding: 5px 8px; outline: 0;
  }
  .detail textarea:focus { border-color: var(--acc1); }
  .detail textarea.custom { border-color: var(--acc1); }
  .detail textarea:disabled { color: var(--dim); background: transparent; }
  .detail select { background: var(--card2); color: var(--text); font-size: 12px;
                   border: 1px solid var(--border); border-radius: 7px; padding: 5px 6px; }
  .detail select.custom { border-color: var(--acc1); }
  .detail input.kw { width: 110px; }
  .detail input.collab { flex: 1; min-width: 0; }
  .opts textarea { width: 100%; min-height: 64px; resize: vertical; background: var(--card2);
                   color: var(--text); font: 13px/1.4 -apple-system, sans-serif;
                   border: 1px solid var(--border); border-radius: 8px; padding: 8px 10px; outline: 0; }
  .opts textarea:focus { border-color: var(--acc1); }
  .opts .row select { width: auto; flex: none; }
  .opts .hint { font-size: 11px; color: var(--dim); margin-top: 5px; line-height: 1.45; }
  .opts .hint b { color: var(--text); font-weight: 600; }
  .opts .span3 { grid-column: span 3; }
  footer { margin-top: 14px; text-align: center; font-size: 11px; color: var(--dim); }
  footer a { color: var(--dim); }
  footer a:hover { color: var(--err); }
  a { color: var(--acc2); }
  @media (max-width: 720px) {
    .opts { grid-template-columns: 1fr; }
    .opts .span2, .opts .span3 { grid-column: auto; }
  }
</style></head>
<body>
<header><h1>BEAT UPLOADER</h1><small id="modeSub">render → YouTube</small>
  <nav id="modes"><button data-mode="beats" class="on">BEATS</button><button data-mode="reels">REELS</button></nav></header>

<section id="beatsMode">
<div id="drop">
  <span class="icon">🎵</span>
  Drag &amp; drop beats here
  <div class="hint">or click to browse — mp3 / wav / flac / aiff / m4a / ogg</div>
</div>
<input type="file" id="file" multiple accept="audio/*" hidden>

<div class="card" id="queueCard" hidden>
<div class="cardHead"><span>Tip: paste several BeatStars links (one per line) into the first row — they fill down in order.</span>
  <button id="clearDone" hidden>Clear finished</button></div>
<table id="queue">
  <thead><tr><th>File</th><th>Beat title</th><th style="width:64px">BPM</th>
    <th style="width:150px" title="comma-separated, e.g. pk, frankii">Prod / co-prods</th><th style="width:170px">Status</th><th style="width:36px"></th></tr></thead>
  <tbody></tbody>
</table>
</div>

<div class="card"><div class="opts">
  <div><label>Tags</label><input id="tags" placeholder="trap, dark, ambient"></div>
  <div><label>Privacy (unscheduled beats)</label><select id="privacy">
    <option>public</option><option>unlisted</option><option>private</option></select></div>
  <div><label>Color scheme</label><select id="scheme"><option value="">Random</option>__SCHEMES__</select></div>

  <div><label>Default BeatStars link</label><input id="defBeatstars" placeholder="store link, for beats left blank"></div>
  <div class="span2"><label>Schedule — first beat at, then one every N days</label>
    <div class="row"><input type="datetime-local" id="schedStart">
      <input type="number" id="schedEvery" min="0" step="1" value="1" title="days between beats">
      <button id="schedApply">Apply to beats</button>
      <button id="schedAfter" title="Start one interval after your last scheduled YouTube video (or queued beat)">⏭ After last scheduled</button></div></div>

  <div class="check"><input type="checkbox" id="bsUpload" checked><label for="bsUpload">Upload to BeatStars (beats without a link)</label>
    <button id="bsConnect" class="mini" title="Opens Chrome to log in to BeatStars">Connect BeatStars</button></div>
  <div class="check"><input type="checkbox" id="deleteRender" checked><label for="deleteRender">Delete render after upload</label></div>
  <div class="check" title="A few seconds each: lease link, 'who would you hear on this?', subscribe"><input type="checkbox" id="prompts" checked><label for="prompts">On-screen prompts (link, comment, subscribe)</label></div>
  <div class="check"><input type="checkbox" id="skip"><label for="skip">Render only (skip YouTube)</label></div>
</div></div>

<button id="start">▶&nbsp;&nbsp;START</button>
</section>

<section id="reelsMode" hidden>
<div id="rdrop" class="dropzone">
  <span class="icon">🎬</span>
  Drag &amp; drop reels here
  <div class="hint">or click to browse — mp4 / mov / m4v / webm · scheduled on Instagram, TikTok and YouTube Shorts through Buffer</div>
</div>
<input type="file" id="rfile" multiple accept="video/*" hidden>

<div class="card" id="rqueueCard" hidden>
<div class="cardHead"><span>Purple border = edited for this reel (↺ goes back to the shared default).</span>
  <button id="rclearDone" hidden>Clear finished</button></div>
<table id="rqueue">
  <thead><tr><th>File</th><th>Reel name</th><th style="width:200px">Status</th><th style="width:36px"></th></tr></thead>
  <tbody></tbody>
</table>
</div>

<div class="card"><div class="opts">
  <div><label>Instagram</label><select id="chInstagram" class="chan" data-service="instagram"></select></div>
  <div><label>TikTok</label><select id="chTiktok" class="chan" data-service="tiktok"></select></div>
  <div><label>YouTube Shorts</label><select id="chYoutube" class="chan" data-service="youtube"></select></div>

  <div class="span3"><label>Default caption — {name} = reel name</label>
    <textarea id="rcaption" placeholder="new beat out now 🔥 #typebeat #producer"></textarea></div>

  <div class="span2"><label>ManyChat call to action — added when a reel has a keyword; {keyword} = the keyword</label>
    <input id="rcta" value='Comment "{keyword}" and I&#39;ll DM you the link 📩'>
    <div class="hint">In ManyChat: one Instagram automation per keyword, trigger <b>User comments on your Post or Reel → Any Post or Reel</b>, with that keyword.
      Then every scheduled Reel (normal or trial) is covered — no per-post setup. <span id="rkwSummary"></span></div></div>
  <div><label>Instagram default</label><select id="rigMode">
    <option value="reel">Reel (followers + feed)</option>
    <option value="trial_auto">Trial Reel — auto-share if it does well</option>
    <option value="trial_manual">Trial Reel — I share it manually</option>
    <option value="both_manual">Reel + Trial copy — trial shared manually</option>
    <option value="both_auto">Reel + Trial copy — trial auto-shares</option></select>
    <div class="row" style="margin-top:8px;align-items:center"><input type="number" id="rtrialDelay" min="0" max="168" step="1" value="0">
      <span class="hint" style="margin:0">hours between the Reel and its trial copy</span></div>
    <div class="check" style="margin-top:10px"><input type="checkbox" id="rctaAll"><label for="rctaAll">Call to action on TikTok / YouTube too</label></div></div>

  <div class="span2"><label>Schedule — first reel at, then one every N</label>
    <div class="row"><input type="datetime-local" id="rschedStart">
      <input type="number" id="rschedEvery" min="0" step="1" value="1" title="gap between reels">
      <select id="rschedUnit"><option value="days">days</option><option value="hours">hours</option></select>
      <button id="rschedApply">Apply to reels</button></div></div>
  <div><label>YouTube privacy</label><select id="rytPrivacy">
    <option>public</option><option>unlisted</option><option>private</option></select></div>

  <div><label>When Buffer is full</label><select id="rwhenFull">
    <option value="wait">Wait — send each reel when a slot frees up</option>
    <option value="stop">Stop — only send the reels that fit</option></select></div>
  <div class="span2"><label>Buffer slots</label><div id="rcap" class="hint" style="margin-top:2px">—</div></div>

  <div class="check"><input type="checkbox" id="rdraft"><label for="rdraft">Save as Buffer drafts (test run — nothing publishes)</label></div>
  <div class="check"><button id="rreload" class="mini" style="margin-left:0">↻ Reload Buffer channels &amp; slots</button></div>
</div></div>

<button id="rstart" class="startBtn">▶&nbsp;&nbsp;SCHEDULE ON BUFFER</button>
</section>
<pre id="log">waiting…</pre>
<footer>Close this tab anytime — queued beats keep processing in the background and the app quits itself when done.
  · <a href="#" id="quit">quit now</a></footer>

<script>
const $ = id => document.getElementById(id);
const items = [];
const drop = $('drop'), fileInput = $('file'), queueCard = $('queueCard');
const tbody = document.querySelector('#queue tbody');
const startBtn = $('start'), logBox = $('log');
const AUDIO_RE = /\.(mp3|wav|flac|aiff?|m4a|ogg)$/i;
const URL_RE = /^https?:\/\/\S+$/i;
const isActive = s => !(s === 'done' || s === 'cancelled' || /^error/.test(s));
const canRetry = it => it.jobId && !it.orphan && (/^error/.test(it.status) || it.status === 'cancelled');

// ── Remember shared options between sessions ──
const OPT_IDS = ['tags', 'privacy', 'scheme', 'defBeatstars', 'schedEvery', 'bsUpload', 'deleteRender', 'prompts', 'skip'];
function loadOpts() {
  try {
    const o = JSON.parse(localStorage.getItem('beat-uploader-opts') || '{}');
    for (const k of OPT_IDS) if (k in o) {
      const el = $(k);
      if (el.type === 'checkbox') el.checked = !!o[k]; else el.value = o[k];
    }
  } catch (e) {}
}
function saveOpts() {
  try {
    const o = {};
    for (const k of OPT_IDS) { const el = $(k); o[k] = el.type === 'checkbox' ? el.checked : el.value; }
    localStorage.setItem('beat-uploader-opts', JSON.stringify(o));
  } catch (e) {}
}
loadOpts();
OPT_IDS.forEach(k => $(k).addEventListener('change', saveOpts));

// Client-side messages survive the 1s server-log refresh
let serverLog = [];
const clientLines = [];
function updateLog() {
  const atBottom = logBox.scrollTop + logBox.clientHeight >= logBox.scrollHeight - 8;
  const all = serverLog.concat(clientLines);
  logBox.textContent = all.length ? all.join('\n') : 'waiting…';
  if (atBottom) logBox.scrollTop = logBox.scrollHeight;
}
function clientLog(s) {
  clientLines.push('[ui] ' + s);
  if (clientLines.length > 50) clientLines.shift();
  updateLog();
}
window.addEventListener('error', e => clientLog('page error: ' + e.message));

// Beat files are named "<name> <bpm> <producer>", e.g. "NightDrive 140 pk.mp3".
// The bpm token anchors the split: everything before is the beat name,
// everything after is the producer(s). Falls back to the whole stem as title.
function parseBeatFilename(filename) {
  const stem = filename.replace(/\.[^.]+$/, '').replace(/[_-]+/g, ' ').trim();
  const tokens = stem.split(/\s+/);
  let bpmIdx = -1, bpm = null;
  for (let i = 1; i < tokens.length; i++) {   // bpm is never the first token
    const m = tokens[i].match(/^(\d{2,3})(bpm)?$/i);
    if (m && +m[1] >= 40 && +m[1] <= 300) { bpmIdx = i; bpm = m[1]; }
  }
  if (bpmIdx < 0) return { title: stem, bpm: null, producer: null };
  return {
    title: tokens.slice(0, bpmIdx).join(' ') || stem,
    bpm: bpm,
    // filenames already carry the credit ("... 140 prod pk") — strip it,
    // the title/overlay templates add their own "prod"
    producer: tokens.slice(bpmIdx + 1).join(' ').replace(/^prod\.?\s+/i, '') || null,
  };
}

// Mirrors utils.format_youtube_title (keep the two in sync)
function formatYtTitle(title, bpm, producer, tags) {
  const clean = s => (s || '').replace(/[<>]/g, '').trim();
  title = clean(title);
  const bpmNum = clean(bpm).toLowerCase().replace('bpm', '').trim() || 'auto';
  const prods = clean(producer).split(',')
    .map(p => clean(p).replace(/^prod\.?\s+/i, '')).filter(Boolean);
  const prodPart = prods.length <= 1 ? (prods[0] || '')
    : prods.slice(0, -1).join(', ') + ' and ' + prods[prods.length - 1];
  const tagPart = clean(tags).split(',').map(clean).filter(Boolean).join(' x ');
  const candidates = [
    `[Free] ${tagPart ? tagPart + ' ' : ''}type beat - "${title}" ${bpmNum} bpm, prod ${prodPart}`,
    `[Free] type beat - "${title}" ${bpmNum} bpm, prod ${prodPart}`,
    `[Free] type beat - "${title}" ${bpmNum} bpm`,
  ];
  for (const c of candidates) if (c.length <= 100) return c;
  return candidates[2].slice(0, 100);
}

// <input type=datetime-local> wants local "YYYY-MM-DDTHH:MM"
function toLocalInput(d) {
  const p = n => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}`;
}
const fmtWhen = v => new Date(v).toLocaleString([], { weekday: 'short', month: 'short',
  day: 'numeric', hour: 'numeric', minute: '2-digit' });

function addFiles(files) {
  const rejected = [];
  for (const f of files) {
    if (!AUDIO_RE.test(f.name)) { rejected.push(f.name); continue; }
    if (items.some(it => it.name === f.name && !it.jobId)) continue;
    const parsed = parseBeatFilename(f.name);
    items.push({
      file: f, name: f.name,
      title: parsed.title, bpm: parsed.bpm, producer: parsed.producer,
      beatstars: '', publishAt: '',
      tags: null, ytTitle: null,          // null = follow shared tags / auto title
      jobId: null, status: 'ready', url: null,
    });
  }
  if (rejected.length) clientLog('ignored (not an audio file): ' + rejected.join(', '));
  render();
}

function itemFromServer(jid, j) {
  return {
    file: null, name: j.filename, title: j.title, bpm: j.bpm, producer: j.producer,
    beatstars: j.beatstars_url || '',
    publishAt: j.publish_at ? toLocalInput(new Date(j.publish_at)) : '',
    tags: (j.tags || []).join(', '), ytTitle: j.yt_title || null,
    jobId: jid, status: j.status, url: j.url,
  };
}

function statusCell(it) {
  const td = document.createElement('td');
  const m = it.status.match(/^(rendering|uploading) (\d+)%/);
  if (it.url && /^http/.test(it.url)) {
    const a = document.createElement('a');
    a.href = it.url; a.target = '_blank'; a.textContent = it.url.replace(/^https?:\/\//, '');
    td.appendChild(a);
  } else if (m) {
    const bar = document.createElement('span'); bar.className = 'bar';
    const fill = document.createElement('div'); fill.style.width = m[2] + '%';
    bar.appendChild(fill);
    const pct = document.createElement('span'); pct.className = 'pct';
    pct.textContent = (m[1] === 'uploading' ? '↑ ' : '') + m[2] + '%';
    td.append(bar, pct);
  } else {
    const pill = document.createElement('span');
    const cls = it.status === 'done' ? 'done'
              : /^error/.test(it.status) || it.status === 'cancelled' ? 'error'
              : it.status === 'queued' || /^ready/.test(it.status) ? 'queued' : 'busy';
    pill.className = 'pill ' + cls;
    pill.textContent = it.status === 'done' && it.url ? '✓ ' + it.url : it.status;
    pill.title = it.status;
    td.appendChild(pill);
  }
  return td;
}

// Per-beat values that follow the shared ones until edited
const effTags = it => it.tags !== null ? it.tags : $('tags').value;
const autoTitle = it => formatYtTitle(it.title, it.bpm, it.producer || 'pk', effTags(it));
const effTitle = it => it.ytTitle !== null ? it.ytTitle : autoTitle(it);
const badTitle = t => !t.trim() || t.length > 100 || /[<>]/.test(t);

function render() {
  queueCard.hidden = items.length === 0;
  $('clearDone').hidden = !items.some(it => it.jobId && (it.orphan || !isActive(it.status)));
  tbody.innerHTML = '';
  items.forEach((it, i) => {
    const locked = !!it.jobId;
    const mkInput = (value, placeholder, onChange, type) => {
      const inp = document.createElement('input');
      if (type) inp.type = type;
      inp.value = value || '';
      inp.placeholder = placeholder;
      inp.disabled = locked;
      inp.oninput = () => { onChange(inp.value); it.updatePreview(); };
      return inp;
    };
    const cell = el => { const td = document.createElement('td'); td.append(el); return td; };

    const tr = document.createElement('tr');
    const tdFile = document.createElement('td');
    tdFile.className = 'file';
    tdFile.textContent = it.name;
    tdFile.title = it.name;

    const tdAct = document.createElement('td');
    if (!locked) {
      const b = document.createElement('button');
      b.className = 'x'; b.textContent = '✕'; b.title = 'remove';
      b.onclick = () => { items.splice(i, 1); render(); };
      tdAct.appendChild(b);
    } else if (canRetry(it)) {
      const b = document.createElement('button');
      b.className = 'x retry'; b.textContent = '↻'; b.title = 'retry (skips the render if it already finished)';
      b.onclick = () => retry(it);
      tdAct.appendChild(b);
    }
    it.statusTd = statusCell(it);
    tr.append(tdFile,
              cell(mkInput(it.title, 'Beat name…', v => { it.title = v; })),
              cell(mkInput(it.bpm, 'auto', v => { it.bpm = v; })),
              cell(mkInput(it.producer, 'pk, co-prod…', v => { it.producer = v; })),
              it.statusTd, tdAct);

    // Detail rows: BeatStars link + tags + publish time, then the editable YouTube title
    const trD = document.createElement('tr');
    trD.className = 'detailRow';
    const tdD = document.createElement('td');
    tdD.colSpan = 6;
    const line = document.createElement('div');
    line.className = 'detail';
    const bs = mkInput(it.beatstars, 'BeatStars link (blank = upload / default link)', v => { it.beatstars = v.trim(); });
    bs.className = 'bs';
    const markBad = () => bs.classList.toggle('bad', !!it.beatstars && !URL_RE.test(it.beatstars));
    bs.addEventListener('input', markBad);
    markBad();
    // Pasting several links fills this row and the ones below it, in order
    bs.onpaste = e => {
      const urls = (e.clipboardData.getData('text') || '').split(/\s+/).filter(s => URL_RE.test(s));
      if (urls.length < 2) return;
      e.preventDefault();
      const targets = items.slice(i).filter(x => !x.jobId);
      targets.forEach((x, k) => { if (k < urls.length) x.beatstars = urls[k]; });
      const extra = urls.length - targets.length;
      clientLog(`filled ${Math.min(urls.length, targets.length)} BeatStars links in order`
                + (extra > 0 ? ` (${extra} extra ignored)` : ''));
      render();
    };
    const pubLabel = document.createElement('label');
    pubLabel.textContent = 'Publish';
    const pub = mkInput(it.publishAt, '', v => { it.publishAt = v; }, 'datetime-local');
    pub.title = 'blank = publish as soon as uploaded';

    // A small ↺ that drops a per-beat override back to the shared/auto value
    const mkReset = (title, onReset) => {
      const b = document.createElement('button');
      b.className = 'reset'; b.textContent = '↺'; b.title = title;
      b.onclick = e => { e.preventDefault(); onReset(); it.updatePreview(); };
      return b;
    };
    const tagsInp = mkInput(effTags(it), 'tags for this beat', v => { it.tags = v; });
    tagsInp.className = 'tags';
    tagsInp.title = 'Tags for this beat (title, YouTube tags, description). Starts as the shared tags.';
    const tagsReset = mkReset('use the shared tags again', () => { it.tags = null; });
    line.append(bs, tagsInp, tagsReset, pubLabel, pub);

    // Editable YouTube title: auto-generated until you type in it
    const line2 = document.createElement('div');
    line2.className = 'detail';
    const ytLabel = document.createElement('label');
    ytLabel.textContent = 'YT title';
    const ytInp = mkInput(effTitle(it), '', v => { it.ytTitle = v; });
    ytInp.className = 'yt';
    ytInp.title = 'Edit to override the generated YouTube title (max 100 chars, no < >)';
    const ytReset = mkReset('back to the auto-generated title', () => { it.ytTitle = null; });
    const count = document.createElement('span');
    count.className = 'count';
    line2.append(ytLabel, ytInp, ytReset, count);

    const prev = document.createElement('div');
    prev.className = 'preview';
    it.updatePreview = () => {
      // Follow shared values unless overridden (never fight the user's typing)
      const tagsCustom = it.tags !== null, ytCustom = it.ytTitle !== null;
      if (!tagsCustom && document.activeElement !== tagsInp) tagsInp.value = effTags(it);
      if (!ytCustom && document.activeElement !== ytInp) ytInp.value = autoTitle(it);
      tagsInp.classList.toggle('custom', tagsCustom);
      ytInp.classList.toggle('custom', ytCustom);
      tagsReset.hidden = !tagsCustom || locked;
      ytReset.hidden = !ytCustom || locked;
      const t = effTitle(it);
      count.textContent = t.length + '/100';
      count.classList.toggle('over', badTitle(t));
      ytInp.classList.toggle('bad', badTitle(t));

      prev.innerHTML = '';
      const add = (cls, text) => {
        const s = document.createElement('span'); s.className = cls; s.textContent = text; prev.append(s);
      };
      if (it.publishAt) add('sched', '⏰ ' + fmtWhen(it.publishAt) + ' (private until then)  ');
      if (!it.beatstars && $('bsUpload').checked)
        add('sched', '↑ BeatStars upload, link added automatically');
      else if (!it.beatstars && !$('defBeatstars').value.trim() && !$('skip').checked)
        add('warn', 'no BeatStars link');
    };
    it.updatePreview();
    tdD.append(line, line2, prev);
    trD.appendChild(tdD);
    tbody.append(tr, trD);
  });
}

// Shared fields feed the previews too
['tags', 'defBeatstars', 'skip', 'bsUpload'].forEach(id => $(id).addEventListener('input',
  () => items.forEach(it => it.updatePreview && it.updatePreview())));

// Swap only the status cell so polling never steals focus from an input
function refreshStatus(it) {
  if (!it.statusTd) return;
  const fresh = statusCell(it);
  it.statusTd.replaceWith(fresh);
  it.statusTd = fresh;
}

drop.onclick = () => fileInput.click();
fileInput.onchange = () => { addFiles(fileInput.files); fileInput.value = ''; };
drop.ondragover = e => { e.preventDefault(); drop.classList.add('over'); };
drop.ondragleave = () => drop.classList.remove('over');
drop.ondrop = e => { e.preventDefault(); drop.classList.remove('over'); addFiles(e.dataTransfer.files); };

function applySchedule() {
  const targets = items.filter(it => !it.jobId);
  if (!targets.length) { clientLog('add beats first, then apply the schedule'); return; }
  const start = $('schedStart').value;
  if (!start) {
    targets.forEach(it => { it.publishAt = ''; });
    clientLog('schedule cleared — beats publish as soon as they upload');
  } else {
    const every = Math.max(0, Math.round(+$('schedEvery').value || 0));
    targets.forEach((it, k) => {
      const d = new Date(start);
      d.setDate(d.getDate() + k * every);    // calendar days: keeps the hour across DST
      it.publishAt = toLocalInput(d);
    });
    clientLog(`scheduled ${targets.length} beat(s) from ${fmtWhen(start)}, every ${every} day(s)`);
  }
  render();
}
$('schedApply').onclick = applySchedule;

$('schedAfter').onclick = async () => {
  if (!items.some(it => !it.jobId)) { clientLog('add beats first, then schedule them'); return; }
  const btn = $('schedAfter');
  btn.disabled = true;
  clientLog('looking up your last scheduled upload… (first time: approve read access in the Google window)');
  try {
    const r = await (await fetch('/api/last_scheduled')).json();
    if (r.error) clientLog(r.error);
    if (!r.last) {
      clientLog('nothing scheduled after now — pick a start time and press Apply');
      return;
    }
    const every = Math.max(1, Math.round(+$('schedEvery').value || 1));
    const d = new Date(r.last);
    d.setDate(d.getDate() + every);            // same time of day, N days later
    $('schedStart').value = toLocalInput(d);
    clientLog(`last scheduled: ${fmtWhen(r.last)} (${r.source === 'queue' ? 'queued here' : 'YouTube'})`
              + ` — new beats start ${fmtWhen(d)}, every ${every} day(s)`);
    applySchedule();
  } catch (e) {
    clientLog('schedule lookup failed: ' + e.message);
  } finally {
    btn.disabled = false;
  }
};

startBtn.onclick = async () => {
  const pending = items.filter(it => !it.jobId);
  if (!pending.length) {
    clientLog('nothing to start — drop some beats in first');
    drop.classList.add('over'); setTimeout(() => drop.classList.remove('over'), 600);
    return;
  }
  const skip = $('skip').checked;
  const defLink = $('defBeatstars').value.trim();
  const bsUp = $('bsUpload').checked && !skip;
  const problems = [];
  for (const it of pending) {
    const link = it.beatstars || defLink;
    if (link && !URL_RE.test(link)) problems.push(`"${it.title}": BeatStars link isn't a URL`);
    if (!skip && badTitle(effTitle(it)))
      problems.push(`"${it.title}": YouTube title must be 1–100 characters, no < or >`);
    if (!skip && it.publishAt && new Date(it.publishAt) <= new Date())
      problems.push(`"${it.title}": publish time is in the past`);
  }
  if (problems.length) { problems.forEach(p => clientLog('fix first — ' + p)); return; }

  startBtn.disabled = true;
  try {
    for (const it of pending) {
      const qs = new URLSearchParams({
        filename: it.name,
        title: it.title,
        bpm: it.bpm || '',
        producer: it.producer || '',
        tags: effTags(it),
        yt_title: it.ytTitle !== null ? it.ytTitle.trim() : '',
        beatstars: it.beatstars || (bsUp ? '' : defLink),
        bs: bsUp ? '1' : '',
        privacy: $('privacy').value,
        publish_at: !skip && it.publishAt ? new Date(it.publishAt).toISOString() : '',
        scheme: $('scheme').value,
        skip: skip ? '1' : '',
        del: $('deleteRender').checked ? '1' : '',
        prompts: $('prompts').checked ? '1' : '0',
      });
      it.status = 'sending'; render();
      try {
        const resp = await fetch('/api/submit?' + qs, { method: 'POST', body: it.file });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok) throw new Error(data.error || 'server said ' + resp.status);
        it.jobId = data.id;
        it.status = 'queued';
      } catch (e) {
        it.status = 'error: ' + e.message;
        clientLog('submit failed for "' + it.title + '": ' + e.message);
      }
      render();
    }
    if (pending.some(it => it.jobId))
      clientLog('queued — you can close this tab; processing continues in the background');
  } finally {
    startBtn.disabled = false;
  }
};

async function retry(it, rerender = render) {
  const resp = await fetch('/api/retry?id=' + it.jobId, { method: 'POST' }).catch(() => null);
  if (resp && resp.ok) { it.status = 'queued'; rerender(); }
  else clientLog('retry failed for "' + it.title + '"');
}

$('bsConnect').onclick = async e => {
  e.preventDefault();
  await fetch('/api/beatstars/login', { method: 'POST' }).catch(() => {});
  clientLog('opening Chrome — log in to BeatStars there; the window closes itself once connected');
};

// ═══════════════ Reels mode (Buffer → IG / TikTok / Shorts) ═══════════════
const reels = [];
const rtbody = document.querySelector('#rqueue tbody');
const VIDEO_RE = /\.(mp4|mov|m4v|webm|avi)$/i;
const SERVICES = ['instagram', 'tiktok', 'youtube'];
const SVC_NAME = { instagram: 'IG', tiktok: 'TikTok', youtube: 'YT' };
const chanSel = { instagram: $('chInstagram'), tiktok: $('chTiktok'), youtube: $('chYoutube') };
const IG_LABEL = { reel: 'Reel', trial_auto: 'Trial Reel (auto-share)', trial_manual: 'Trial Reel (manual share)',
                   both_manual: 'Reel + Trial copy (manual share)', both_auto: 'Reel + Trial copy (auto-share)' };
const IG_USER_RE = /^[A-Za-z0-9._]{1,30}$/;
const parseCollabs = s => (s || '').split(/[\s,]+/).map(c => c.replace(/^@+/, '')).filter(Boolean);
let channelsLoaded = false;

function setMode(m) {
  $('beatsMode').hidden = m !== 'beats';
  $('reelsMode').hidden = m !== 'reels';
  document.querySelectorAll('#modes button').forEach(b => b.classList.toggle('on', b.dataset.mode === m));
  $('modeSub').textContent = m === 'reels' ? 'Buffer → IG · TikTok · Shorts' : 'render → YouTube';
  try { localStorage.setItem('beat-uploader-mode', m); } catch (e) {}
  if (m === 'reels' && !channelsLoaded) loadChannels(false);
}
document.querySelectorAll('#modes button').forEach(b => { b.onclick = () => setMode(b.dataset.mode); });

const R_OPT_IDS = ['rcaption', 'rcta', 'rctaAll', 'rigMode', 'rtrialDelay', 'rschedEvery', 'rschedUnit', 'rytPrivacy', 'rdraft', 'rwhenFull'];
function loadROpts() {
  try {
    const o = JSON.parse(localStorage.getItem('beat-uploader-reel-opts') || '{}');
    for (const k of R_OPT_IDS) if (k in o) {
      const el = $(k);
      if (el.type === 'checkbox') el.checked = !!o[k]; else el.value = o[k];
    }
  } catch (e) {}
}
function saveROpts() {
  try {
    const o = {};
    for (const k of R_OPT_IDS) { const el = $(k); o[k] = el.type === 'checkbox' ? el.checked : el.value; }
    localStorage.setItem('beat-uploader-reel-opts', JSON.stringify(o));
  } catch (e) {}
}
loadROpts();
R_OPT_IDS.forEach(k => $(k).addEventListener('change', saveROpts));
['rcaption', 'rcta', 'rctaAll', 'rigMode', 'rtrialDelay', 'rdraft'].forEach(id => $(id).addEventListener('input',
  () => reels.forEach(it => it.updatePreview && it.updatePreview())));

function saveChannels() {
  try {
    const o = {};
    SERVICES.forEach(s => { o[s] = chanSel[s].value; });
    localStorage.setItem('beat-uploader-channels', JSON.stringify(o));
  } catch (e) {}
}
SERVICES.forEach(s => chanSel[s].addEventListener('change', () => { saveChannels(); renderReels(); }));

async function loadChannels(refresh) {
  SERVICES.forEach(s => { chanSel[s].innerHTML = '<option value="">loading…</option>'; });
  let r;
  try { r = await (await fetch('/api/buffer/channels' + (refresh ? '?refresh=1' : ''))).json(); }
  catch (e) { r = { channels: [], error: e.message }; }
  let saved = {};
  try { saved = JSON.parse(localStorage.getItem('beat-uploader-channels') || '{}'); } catch (e) {}
  for (const s of SERVICES) {
    const sel = chanSel[s];
    const mine = (r.channels || []).filter(c => c.service === s);
    sel.innerHTML = '';
    sel.add(new Option(mine.length ? '— off —' : (r.error ? '— Buffer not connected —' : '— no channel in Buffer —'), ''));
    for (const c of mine)
      sel.add(new Option((c.displayName || c.name) + (c.isQueuePaused ? ' (queue paused)' : ''), c.id));
    const first = mine[0] ? mine[0].id : '';
    sel.value = s in saved ? saved[s] : first;          // '' saved = you turned it off
    if (saved[s] && sel.value !== saved[s]) sel.value = first;   // saved channel is gone
  }
  if (r.error) clientLog('Buffer: ' + r.error);
  else {
    channelsLoaded = true;
    loadCapacity();
    clientLog('Buffer: ' + (r.channels || []).map(c => `${c.service} "${c.displayName || c.name}"`).join(', ')
              || 'Buffer: no Instagram / TikTok / YouTube channels — connect them in Buffer, then ↻');
  }
  renderReels();
}
$('rreload').onclick = e => { e.preventDefault(); loadChannels(true); };

// ── Buffer's scheduled-post limit (per channel) ──
let capacity = null;
// Buffer posts a reel needs per channel id ("Reel + Trial copy" = 2 on Instagram)
function needsFor(it, chans) {
  const n = {};
  for (const [s, id] of Object.entries(chans))
    n[id] = (n[id] || 0) + (s === 'instagram' && effIg(it).startsWith('both') ? 2 : 1);
  return n;
}
// Free slots per channel id = limit − scheduled in Buffer − still to send from this app
function freeSlots(cap) {
  const free = {};
  for (const s of SERVICES) {
    const id = chanSel[s].value;
    if (!id) continue;
    const c = cap.channels[id] || { scheduled: 0 };
    free[id] = cap.limit - c.scheduled - (cap.pending[id] || 0);
  }
  return free;
}
// Reels (in publish order) that fit on EVERY selected platform; stops at the
// first one that doesn't, so nothing jumps the queue.
function reelsThatFit(list, chans, free) {
  free = Object.assign({}, free);
  const out = [];
  for (const it of list.slice().sort((a, b) => (a.publishAt || '').localeCompare(b.publishAt || ''))) {
    const need = needsFor(it, chans);
    if (Object.entries(need).some(([id, n]) => (free[id] || 0) < n)) break;
    Object.entries(need).forEach(([id, n]) => { free[id] -= n; });
    out.push(it);
  }
  return out;
}
async function fetchCapacity() {
  const r = await (await fetch('/api/buffer/capacity')).json();
  if (r.error) throw new Error(r.error);
  capacity = r;
  return r;
}
function showCapacity() {
  const el = $('rcap');
  if (!capacity) { el.textContent = '—'; return; }
  const free = freeSlots(capacity), chans = activeChannels();
  const need = {};
  reels.filter(it => !it.jobId).forEach(it => {
    for (const [id, n] of Object.entries(needsFor(it, chans))) need[id] = (need[id] || 0) + n;
  });
  const parts = [], nexts = [];
  for (const [s, id] of Object.entries(chans)) {
    const f = free[id], c = capacity.channels[id] || {};
    parts.push(`${SVC_NAME[s]} ${Math.max(f, 0)}/${capacity.limit} free` + (need[id] ? ` (batch needs ${need[id]})` : ''));
    if (f <= 0 && c.next) nexts.push(c.next);
  }
  let text = parts.join(' · ') || 'no channel selected';
  const waiting = reels.filter(it => !it.jobId);
  if (waiting.length) {
    const fits = reelsThatFit(waiting, chans, free).length;
    text = `room for ${fits} of these ${waiting.length} reel(s) on every platform — ` + text;
  }
  if (nexts.length) text += ` — next slot opens ${fmtWhen(nexts.sort()[0])}, when that post goes out`;
  el.textContent = text;
  el.style.color = Object.entries(chans).some(([, id]) => (need[id] || 0) > free[id]) ? 'var(--warn)' : '';
}
async function loadCapacity() {
  try { await fetchCapacity(); } catch (e) { $('rcap').textContent = "couldn't read Buffer's limits: " + e.message; return; }
  showCapacity();
}

const activeChannels = () => {
  const o = {};
  SERVICES.forEach(s => { if (chanSel[s].value) o[s] = chanSel[s].value; });
  return o;
};

// Per-reel values follow the shared defaults until edited (null = follow)
const effCaption = it => it.caption !== null ? it.caption : $('rcaption').value.split('{name}').join(it.title);
const effIg = it => it.igMode !== null ? it.igMode : $('rigMode').value;
const effYt = it => it.ytTitle !== null ? it.ytTitle : it.title;
const ctaFor = it => it.keyword.trim() ? $('rcta').value.split('{keyword}').join(it.keyword.trim()) : '';
// Mirrors gui._reel_text (keep the two in sync)
function reelText(it, service) {
  const caption = effCaption(it).trim(), cta = ctaFor(it).trim();
  if (cta && (service === 'instagram' || $('rctaAll').checked)) return caption ? caption + '\n\n' + cta : cta;
  return caption;
}
const hashtagCount = t => (t.match(/#/g) || []).length;

function reelProblems(it, chans) {
  const p = [];
  for (const s of Object.keys(chans)) {
    const t = reelText(it, s);
    if ((s === 'instagram' || s === 'tiktok') && t.length > 2200) p.push(`${SVC_NAME[s]} caption is over 2200 characters`);
    if (s === 'instagram' && hashtagCount(t) > 30) p.push('Instagram allows at most 30 hashtags');
    if (s === 'youtube' && /[<>]/.test(t)) p.push("YouTube descriptions can't contain < or >");
  }
  if (chans.youtube && badTitle(effYt(it))) p.push('YouTube title must be 1–100 characters, no < or >');
  const collabs = chans.instagram ? parseCollabs(it.collabs) : [];
  if (collabs.length > 5) p.push('Instagram allows at most 5 collaborators');
  const badUser = collabs.find(c => !IG_USER_RE.test(c));
  if (badUser) p.push(`"${badUser}" isn't an Instagram username`);
  if (collabs.length && effIg(it).startsWith('trial'))
    p.push('trial Reels can\'t have collaborators — use "Reel + Trial copy" (collabs go on the normal Reel)');
  if (it.publishAt && new Date(it.publishAt) <= new Date()) p.push('publish time is in the past');
  return p;
}

function addReels(files) {
  const rejected = [];
  for (const f of files) {
    if (!VIDEO_RE.test(f.name)) { rejected.push(f.name); continue; }
    if (reels.some(it => it.name === f.name && !it.jobId)) continue;
    reels.push({
      file: f, name: f.name,
      title: f.name.replace(/\.[^.]+$/, '').replace(/[_-]+/g, ' ').trim(),
      caption: null, igMode: null, ytTitle: null,     // null = follow the shared default
      keyword: '', collabs: '', publishAt: '',
      jobId: null, status: 'ready', url: null,
    });
  }
  if (rejected.length) clientLog('ignored (not a video): ' + rejected.join(', '));
  renderReels();
}

function reelFromServer(jid, j) {
  return {
    file: null, name: j.filename, title: j.title,
    caption: j.caption || '', igMode: j.ig_mode, ytTitle: j.yt_title || null,
    keyword: j.keyword || '', channels: j.channels || {}, draft: j.draft,
    collabs: (j.collabs || []).map(c => '@' + c).join(', '), trialDelay: j.trial_delay || 0,
    publishAt: j.publish_at ? toLocalInput(new Date(j.publish_at)) : '',
    jobId: jid, status: j.status, url: j.url,
  };
}

function renderReels() {
  $('rqueueCard').hidden = reels.length === 0;
  $('rclearDone').hidden = !reels.some(it => it.jobId && (it.orphan || !isActive(it.status)));
  renderKwSummary();
  rtbody.innerHTML = '';
  reels.forEach((it, i) => {
    const locked = !!it.jobId;
    const chans = locked ? (it.channels || {}) : activeChannels();
    const mkInput = (value, placeholder, onChange, type) => {
      const inp = document.createElement('input');
      if (type) inp.type = type;
      inp.value = value || '';
      inp.placeholder = placeholder;
      inp.disabled = locked;
      inp.oninput = () => { onChange(inp.value); it.updatePreview(); };
      return inp;
    };
    const mkReset = (title, onReset) => {
      const b = document.createElement('button');
      b.className = 'reset'; b.textContent = '↺'; b.title = title;
      b.onclick = e => { e.preventDefault(); onReset(); it.updatePreview(); };
      return b;
    };
    const mkLabel = t => { const l = document.createElement('label'); l.textContent = t; return l; };
    const cell = el => { const td = document.createElement('td'); td.append(el); return td; };

    const tr = document.createElement('tr');
    const tdFile = document.createElement('td');
    tdFile.className = 'file'; tdFile.textContent = it.name; tdFile.title = it.name;
    const tdAct = document.createElement('td');
    if (!locked) {
      const b = document.createElement('button');
      b.className = 'x'; b.textContent = '✕'; b.title = 'remove';
      b.onclick = () => { reels.splice(i, 1); renderReels(); };
      tdAct.appendChild(b);
    } else if (canRetry(it)) {
      const b = document.createElement('button');
      b.className = 'x retry'; b.textContent = '↻';
      b.title = 'retry (only the platforms that failed; reuses the Buffer upload)';
      b.onclick = () => retry(it, renderReels);
      tdAct.appendChild(b);
    }
    it.statusTd = statusCell(it);
    tr.append(tdFile, cell(mkInput(it.title, 'Reel name…', v => { it.title = v; })), it.statusTd, tdAct);

    const trD = document.createElement('tr');
    trD.className = 'detailRow';
    const tdD = document.createElement('td');
    tdD.colSpan = 4;

    // Caption (follows the default caption until edited)
    const line1 = document.createElement('div');
    line1.className = 'detail';
    const cap = document.createElement('textarea');
    cap.value = effCaption(it);
    cap.placeholder = 'caption (hashtags go here too)';
    cap.disabled = locked;
    cap.oninput = () => { it.caption = cap.value; it.updatePreview(); };
    const capReset = mkReset('use the default caption again', () => { it.caption = null; });
    line1.append(cap, capReset);

    // Instagram: mode + collaborators
    const lineIg = document.createElement('div');
    lineIg.className = 'detail';
    // ManyChat keyword · publish time
    const line2 = document.createElement('div');
    line2.className = 'detail';
    const ig = document.createElement('select');
    for (const [v, t] of Object.entries(IG_LABEL)) ig.add(new Option('IG: ' + t, v));
    ig.value = effIg(it);
    ig.disabled = locked;
    ig.onchange = () => { it.igMode = ig.value; it.updatePreview(); };
    const igReset = mkReset('use the Instagram default again', () => { it.igMode = null; });
    const collab = mkInput(it.collabs, '@collab1, @collab2 (Instagram collaborators, up to 5)', v => { it.collabs = v; });
    collab.className = 'collab';
    collab.title = 'Invited as Instagram collaborators on the normal Reel (they accept the invite in the app). '
                 + 'For @mentions, just type them in the caption.';
    const kw = mkInput(it.keyword, 'e.g. BEAT', v => { it.keyword = v; renderKwSummary(); });
    kw.className = 'kw';
    kw.title = 'ManyChat comment keyword — adds the call to action to the caption';
    const pub = mkInput(it.publishAt, '', v => { it.publishAt = v; }, 'datetime-local');
    pub.title = 'blank = post right after upload';
    lineIg.append(ig, igReset, mkLabel('IG collabs'), collab);
    line2.append(mkLabel('ManyChat'), kw, mkLabel('Publish'), pub);

    // YouTube title
    const line3 = document.createElement('div');
    line3.className = 'detail';
    const yt = mkInput(effYt(it), '', v => { it.ytTitle = v; });
    yt.className = 'yt';
    const ytReset = mkReset('back to the reel name', () => { it.ytTitle = null; });
    const count = document.createElement('span');
    count.className = 'count';
    line3.append(mkLabel('YT title'), yt, ytReset, count);

    const prev = document.createElement('div');
    prev.className = 'preview';
    it.updatePreview = () => {
      if (it.caption === null && document.activeElement !== cap) cap.value = effCaption(it);
      if (it.igMode === null) ig.value = effIg(it);
      if (it.ytTitle === null && document.activeElement !== yt) yt.value = effYt(it);
      cap.classList.toggle('custom', it.caption !== null);
      ig.classList.toggle('custom', it.igMode !== null);
      yt.classList.toggle('custom', it.ytTitle !== null);
      capReset.hidden = it.caption === null || locked;
      igReset.hidden = it.igMode === null || locked || !chans.instagram;
      ytReset.hidden = it.ytTitle === null || locked;
      lineIg.hidden = !chans.instagram;
      line3.hidden = !chans.youtube;
      const t = effYt(it);
      count.textContent = t.length + '/100';
      count.classList.toggle('over', badTitle(t));
      yt.classList.toggle('bad', badTitle(t));

      prev.innerHTML = '';
      const add = (cls, text) => {
        const sp = document.createElement('span'); sp.className = cls; sp.textContent = text; prev.append(sp);
      };
      const names = Object.keys(chans).map(s => s === 'instagram' ? 'IG ' + IG_LABEL[effIg(it)] : SVC_NAME[s]);
      const delay = locked ? it.trialDelay : Math.max(0, Math.round(+$('rtrialDelay').value || 0));
      if (chans.instagram && effIg(it).startsWith('both') && delay) names[0] += ` (trial ${delay}h later)`;
      if (!names.length) { add('warn', 'no Buffer channel selected'); return; }
      const draft = locked ? it.draft : $('rdraft').checked;
      add('sched', (draft ? '📝 drafts: ' : '⏰ ' + (it.publishAt ? fmtWhen(it.publishAt) : 'right after upload') + ' → ')
                   + names.join(' · ') + '  ');
      if (chans.instagram) {
        const igText = reelText(it, 'instagram');
        add(igText.length > 2200 || hashtagCount(igText) > 30 ? 'warn' : '',
            `IG caption ${igText.length}/2200, ${hashtagCount(igText)} #  `);
      }
      const collabs = parseCollabs(it.collabs);
      if (chans.instagram && collabs.length) add('', '🤝 ' + collabs.map(c => '@' + c).join(' ') + '  ');
      if (it.keyword.trim()) add('', '💬 ManyChat "' + it.keyword.trim() + '"');
      else if (chans.instagram) add('', '💬 no ManyChat keyword');
      for (const p of locked ? [] : reelProblems(it, chans)) add('warn', '  ⚠ ' + p);
    };
    it.updatePreview();
    tdD.append(line1, lineIg, line2, line3, prev);
    trD.appendChild(tdD);
    rtbody.append(tr, trD);
  });
}
function renderKwSummary() {
  showCapacity();
  const kws = [...new Set(reels.filter(it => !it.jobId && it.keyword.trim()).map(it => it.keyword.trim()))];
  $('rkwSummary').textContent = kws.length ? 'This batch uses: ' + kws.join(', ') + '.' : '';
}

const rdrop = $('rdrop'), rfileInput = $('rfile');
rdrop.onclick = () => rfileInput.click();
rfileInput.onchange = () => { addReels(rfileInput.files); rfileInput.value = ''; };
rdrop.ondragover = e => { e.preventDefault(); rdrop.classList.add('over'); };
rdrop.ondragleave = () => rdrop.classList.remove('over');
rdrop.ondrop = e => { e.preventDefault(); rdrop.classList.remove('over'); addReels(e.dataTransfer.files); };

$('rschedApply').onclick = () => {
  const targets = reels.filter(it => !it.jobId);
  if (!targets.length) { clientLog('add reels first, then apply the schedule'); return; }
  const start = $('rschedStart').value;
  if (!start) {
    targets.forEach(it => { it.publishAt = ''; });
    clientLog('schedule cleared — reels post right after they upload');
  } else {
    const every = Math.max(0, Math.round(+$('rschedEvery').value || 0));
    const unit = $('rschedUnit').value;
    targets.forEach((it, k) => {
      const d = new Date(start);
      if (unit === 'hours') d.setHours(d.getHours() + k * every);
      else d.setDate(d.getDate() + k * every);    // calendar days: keeps the hour across DST
      it.publishAt = toLocalInput(d);
    });
    clientLog(`scheduled ${targets.length} reel(s) from ${fmtWhen(start)}, every ${every} ${unit}`);
  }
  renderReels();
};

$('rstart').onclick = async () => {
  const pending = reels.filter(it => !it.jobId);
  if (!pending.length) {
    clientLog('nothing to schedule — drop some reels in first');
    rdrop.classList.add('over'); setTimeout(() => rdrop.classList.remove('over'), 600);
    return;
  }
  const chans = activeChannels();
  if (!Object.keys(chans).length) { clientLog('fix first — pick at least one Buffer channel'); return; }
  const problems = [];
  for (const it of pending) reelProblems(it, chans).forEach(p => problems.push(`"${it.title}": ${p}`));
  if (problems.length) { problems.forEach(p => clientLog('fix first — ' + p)); return; }

  const btn = $('rstart');
  btn.disabled = true;
  try {
    // Buffer allows only so many scheduled posts per channel. Reels go out in
    // publish-time order; "stop" sends only the ones that fit, "wait" sends all
    // and the app holds the rest until slots free up.
    let toSend = pending;
    const draft = $('rdraft').checked, stop = $('rwhenFull').value === 'stop';
    if (!draft) {
      try { await fetchCapacity(); } catch (e) { clientLog("couldn't read Buffer's limits: " + e.message); }
      if (capacity) {
        const order = pending.slice().sort((a, b) => (a.publishAt || '').localeCompare(b.publishAt || ''));
        const fits = reelsThatFit(order, chans, freeSlots(capacity)).length;
        const over = order.slice(fits);
        if (over.length && stop) {
          toSend = order.slice(0, fits);
          clientLog(`Buffer is full after ${fits} reel(s) — ${over.length} not sent, still in the list `
                    + '(press Schedule again once earlier posts have gone out)');
          over.forEach(it => { it.status = 'ready — Buffer full'; });
        } else if (over.length) {
          clientLog(`${fits} reel(s) fit on every platform now; ${over.length} will wait and go to Buffer `
                    + 'together on all platforms as earlier posts go out — keep Beat Uploader running');
        }
      }
    }
    for (const it of toSend) {
      const qs = new URLSearchParams({
        filename: it.name,
        title: it.title,
        caption: effCaption(it).trim(),
        keyword: it.keyword.trim(),
        cta: ctaFor(it).trim(),
        cta_all: $('rctaAll').checked ? '1' : '',
        ig_mode: effIg(it),
        collabs: chans.instagram ? parseCollabs(it.collabs).join(',') : '',
        trial_delay: String(Math.max(0, Math.round(+$('rtrialDelay').value || 0))),
        yt_title: effYt(it).trim(),
        yt_privacy: $('rytPrivacy').value,
        publish_at: it.publishAt ? new Date(it.publishAt).toISOString() : '',
        draft: $('rdraft').checked ? '1' : '',
        when_full: $('rwhenFull').value,
      });
      for (const [s, id] of Object.entries(chans)) qs.set('ch_' + s, id);
      it.status = 'sending'; renderReels();
      try {
        const resp = await fetch('/api/submit_reel?' + qs, { method: 'POST', body: it.file });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok) throw new Error(data.error || 'server said ' + resp.status);
        it.jobId = data.id;
        it.status = 'queued';
        it.channels = chans; it.draft = $('rdraft').checked;
        it.trialDelay = Math.max(0, Math.round(+$('rtrialDelay').value || 0));
      } catch (e) {
        it.status = 'error: ' + e.message;
        clientLog('submit failed for "' + it.title + '": ' + e.message);
      }
      renderReels();
    }
    if (toSend.some(it => it.jobId))
      clientLog('queued — you can close this tab; reels keep uploading to Buffer in the background');
  } finally {
    btn.disabled = false;
    renderReels();
    setTimeout(loadCapacity, 4000);
  }
};

async function clearFinished() {
  await fetch('/api/clear', { method: 'POST' }).catch(() => {});
  for (const list of [items, reels])
    for (let i = list.length - 1; i >= 0; i--)
      if (list[i].jobId && (list[i].orphan || !isActive(list[i].status))) list.splice(i, 1);
  render(); renderReels();
}
$('clearDone').onclick = clearFinished;
$('rclearDone').onclick = clearFinished;

// Slots free up as posts go out: refresh the readout every few minutes
setInterval(() => { if (!$('reelsMode').hidden && channelsLoaded) loadCapacity(); }, 3 * 60 * 1000);

setMode((() => { try { return localStorage.getItem('beat-uploader-mode') || 'beats'; } catch (e) { return 'beats'; } })());

let pollTimer = null;
$('quit').onclick = async e => {
  e.preventDefault();
  const n = items.concat(reels).filter(it => it.jobId && !it.orphan && isActive(it.status)).length;
  if (n && !confirm(`${n} beat(s)/reel(s) still processing. Quitting cancels ${n > 1 ? 'them' : 'it'}. Quit anyway?`)) return;
  clearInterval(pollTimer);
  await fetch('/api/quit', { method: 'POST' }).catch(() => {});
  document.body.innerHTML = '<p style="text-align:center;margin-top:40vh;color:#8b94a7">Beat Uploader closed — you can close this tab.</p>';
};

// Tell the server this tab is gone, so it can quit once the queue is empty
addEventListener('pagehide', () => { try { navigator.sendBeacon('/api/bye'); } catch (e) {} });

let serverLost = false, instance = null;
async function poll() {
  let data;
  try {
    data = await (await fetch('/api/jobs')).json();
  } catch (e) {
    if (!serverLost) {
      serverLost = true;
      clientLog('lost connection to the local server — relaunch Beat Uploader, then reload this page');
    }
    return;
  }
  if (serverLost) { serverLost = false; clientLog('server reconnected'); }

  let rebuild = false, rebuildReels = false;
  if (instance !== data.instance) {
    if (instance !== null) {
      // The app restarted: its job ids now mean different beats/reels.
      for (const list of [items, reels])
        for (let i = list.length - 1; i >= 0; i--) {
          const it = list[i];
          if (!it.jobId || it.orphan) continue;
          if (it.status === 'done') it.orphan = true;
          else if (it.file) { it.jobId = null; it.status = 'ready'; }
          else list.splice(i, 1);
        }
      clientLog('app restarted — unfinished beats/reels are back to "ready"; press Start to resend them');
      rebuild = rebuildReels = true;
    }
    instance = data.instance;
  }
  for (const [id, j] of Object.entries(data.jobs)) {
    const jid = +id;
    const isReel = j.kind === 'reel';
    const list = isReel ? reels : items;
    const it = list.find(x => x.jobId === jid && !x.orphan);
    if (!it) {                                   // e.g. after a reload
      list.push(isReel ? reelFromServer(jid, j) : itemFromServer(jid, j));
      if (isReel) rebuildReels = true; else rebuild = true;
      continue;
    }
    if (j.status !== it.status || j.url !== it.url) {
      const retryBefore = canRetry(it);
      it.status = j.status; it.url = j.url;
      if (canRetry(it) !== retryBefore || !isActive(it.status)) {
        if (isReel) rebuildReels = true; else rebuild = true;
      } else refreshStatus(it);
    }
  }
  if (rebuild) render();
  if (rebuildReels) renderReels();
  serverLog = data.log;
  updateLog();
}
poll();
pollTimer = setInterval(poll, 1000);
</script>
</body></html>
""".replace("__SCHEMES__", SCHEME_OPTIONS)


def _open_browser(url):
    """Open *url* in the default browser.

    Python's webbrowser module shells out to osascript on macOS, which can
    silently do nothing when we're launched from the .app bundle's shell
    context — /usr/bin/open works from anywhere."""
    if sys.platform == "darwin":
        subprocess.Popen(["/usr/bin/open", url])
    else:
        webbrowser.open(url)


def main():
    global UPLOAD_DIR, _server
    ap = argparse.ArgumentParser(description="Beat Uploader web GUI")
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--no-browser", action="store_true", help="don't open a browser tab")
    args = ap.parse_args()

    if sys.platform == "darwin":
        # The YouTube sign-in flow uses webbrowser too — route it through
        # /usr/bin/open for the same reason as _open_browser.
        webbrowser.register("macos-open", None,
                            webbrowser.GenericBrowser(["/usr/bin/open", "%s"]), preferred=True)

    try:
        server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    except OSError:
        # Port busy. If it's another instance of us, just open its page;
        # otherwise fall back to a random free port.
        import urllib.request
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{args.port}/api/busy", timeout=1)
            print(f"Already running — opening http://127.0.0.1:{args.port}", flush=True)
            if not args.no_browser:
                _open_browser(f"http://127.0.0.1:{args.port}")
            return
        except Exception:
            server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    _server = server
    port = server.server_address[1]
    UPLOAD_DIR = tempfile.mkdtemp(prefix="beat-uploader-")
    os.makedirs(REEL_STATE_DIR, exist_ok=True)
    _load_reels()

    # Dock quit / `kill` / closing the Terminal window → same clean shutdown
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, lambda signum, frame: _request_shutdown(signal.Signals(signum).name))

    worker = threading.Thread(target=_worker, daemon=True)
    worker.start()
    reel_worker = threading.Thread(target=_reel_worker, daemon=True)
    reel_worker.start()
    threading.Thread(target=_watchdog, daemon=True).start()

    url = f"http://127.0.0.1:{port}"
    print(f"Beat Uploader GUI: {url}  (Ctrl-C or the page's quit link to stop)", flush=True)
    if not args.no_browser:
        threading.Timer(0.5, lambda: _open_browser(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        _stop.set()
    finally:
        # Let a cancelled render/upload finish cleaning up (kills ffmpeg and
        # the render pool, deletes the partial mp4) before the process exits.
        worker.join(WORKER_JOIN_TIMEOUT)
        reel_worker.join(5)
        _save_reels()
        server.server_close()
        shutil.rmtree(UPLOAD_DIR, ignore_errors=True)
        print("Beat Uploader stopped", flush=True)


if __name__ == "__main__":
    main()
