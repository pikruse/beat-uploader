# youtube_uploader.py
"""YouTube Data API v3 — OAuth 2.0 authentication and video upload.

Setup is described in docs/accounts.md. The Google client file is kept as auth/client_secret.json in
the app's data folder (see src/app.py), and what sign_in() gets from Google as auth/token.json next to it.

Signing in is a step of its own. An upload never opens a browser: it may be running while nobody is looking.
"""

import json
import os
import random
import secrets
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, urlparse

from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload
from google_auth_oauthlib.flow import InstalledAppFlow
from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials

from src import app, system

CLIENT_SECRET = str(app.AUTH / "client_secret.json")
TOKEN_CACHE = str(app.AUTH / "token.json")
SCOPE_UPLOAD = "https://www.googleapis.com/auth/youtube.upload"
SCOPE_READ = "https://www.googleapis.com/auth/youtube.readonly"
SIGN_IN_TIMEOUT = 15 * 60

# Transient failures worth retrying a chunk for (Google's recommended set)
RETRY_STATUS = {500, 502, 503, 504}
MAX_RETRIES = 6


class UploadCancelled(Exception):
    pass


class SignInNeeded(Exception):
    def __init__(self, why="YouTube needs you to sign in again. Do that, then press Retry"):
        super().__init__(why)


# ── Signing in ───────────────────────────────────────────────

_DONE_PAGE = """<!doctype html><meta charset="utf-8"><title>Runout</title><meta name="color-scheme" content="light dark">
<body style="display:grid;place-content:center;min-height:90vh;text-align:center;font:18px system-ui"><h1>%s</h1><p>%s</p>"""


def _wait_for_google(state):
    """A tiny web server for the page Google sends the browser to afterwards. Returns (server, answer, done):
    once *done* is set, *answer* holds Google's reply. It answers every request in its own thread, because a
    browser may open spare connections first, or ask for an icon."""
    answer, done = {}, threading.Event()

    class Page(BaseHTTPRequestHandler):
        def do_GET(self):
            q = {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
            ours = q.get("state") == state and ("code" in q or "error" in q)
            text = _DONE_PAGE % (("You're signed in", "Go back to Runout. You can close this tab.") if "code" in q
                                 else ("You're not signed in", "Go back to Runout to try again. You can close this tab."))
            self.send_response(200 if ours else 404)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            if ours:
                self.wfile.write(text.encode())
                answer.update(q)
                done.set()

        def log_message(self, *args):
            pass

    server = system.LocalServer(("127.0.0.1", 0), Page)
    threading.Thread(target=server.serve_forever, args=(0.1,), daemon=True).start()
    return server, answer, done


def sign_in(log=print, should_stop=None, opened=None, timeout_s=SIGN_IN_TIMEOUT):
    """Ask Google in the browser, and keep what it answers. Raises when it doesn't work out.

    opened: called with the page's address, so it can be opened once more if the tab got lost.
    """
    if not os.path.exists(CLIENT_SECRET):
        raise SignInNeeded("YouTube isn't set up yet. Add your Google client file in Settings")
    # Both at once, so looking up the schedule later doesn't need a second sign-in
    flow = InstalledAppFlow.from_client_secrets_file(CLIENT_SECRET, [SCOPE_UPLOAD, SCOPE_READ])
    state = secrets.token_urlsafe(24)
    server, answer, done = _wait_for_google(state)
    try:
        flow.redirect_uri = f"http://127.0.0.1:{server.server_port}/"
        url, _ = flow.authorization_url(state=state)
        log("  Sign in to YouTube in your browser")
        system.open_url(url)
        if opened:
            opened(url)
        end = time.monotonic() + timeout_s
        while not done.wait(0.2):
            if should_stop and should_stop():
                raise UploadCancelled("sign-in cancelled")
            if time.monotonic() > end:
                raise SignInNeeded("Google never answered. Sign in again")
    finally:
        server.shutdown()
        server.server_close()
    if "code" not in answer:
        raise SignInNeeded("Google says you didn't allow it. Sign in again and choose Continue" if answer["error"] == "access_denied"
                           else f"Google refused the sign-in ({answer['error']})")

    os.environ["OAUTHLIB_RELAX_TOKEN_SCOPE"] = "1"        # people can untick a permission: look at what came back instead
    token = flow.fetch_token(code=answer["code"])
    granted = token.get("scope") or []
    granted = granted.split() if isinstance(granted, str) else list(granted)
    if SCOPE_UPLOAD not in granted:
        raise SignInNeeded("Google didn't get your OK for uploads. Sign in again and tick every box")
    app.write_private(TOKEN_CACHE, json.dumps({**json.loads(flow.credentials.to_json()), "scopes": granted}))
    log("  Signed in to YouTube")


def signed_in(need=(SCOPE_UPLOAD,)):
    """Credentials that work right now, or None if you have to sign in (again). Asks Google when they're old,
    and forgets them when Google no longer takes them: revoked, or 7 days old in a project that's still in testing."""
    try:
        creds = Credentials.from_authorized_user_file(TOKEN_CACHE)
    except (OSError, ValueError):
        return None
    if not set(need) <= set(creds.scopes or []):
        return None
    if not creds.valid:
        try:
            creds.refresh(Request())
        except RefreshError as e:
            if e.retryable:
                raise
            sign_out()
            return None
        app.write_private(TOKEN_CACHE, creds.to_json())
    return creds


def sign_out():
    try:
        os.remove(TOKEN_CACHE)
    except OSError:
        pass


def _service(need=(SCOPE_UPLOAD,)):
    creds = signed_in(need)
    if not creds:
        raise SignInNeeded()
    return build("youtube", "v3", credentials=creds)


# ── Videos ───────────────────────────────────────────────────

def last_scheduled_publish(recent=50):
    """Latest future publishAt among your most recent uploads (scheduled
    videos are private with a publish time), as an RFC 3339 string, or None."""
    from datetime import datetime, timezone
    yt = _service(need=(SCOPE_UPLOAD, SCOPE_READ))
    chan = yt.channels().list(part="contentDetails", mine=True).execute()
    if not chan.get("items"):
        return None
    uploads = chan["items"][0]["contentDetails"]["relatedPlaylists"]["uploads"]
    items = yt.playlistItems().list(part="contentDetails", playlistId=uploads,
                                    maxResults=min(recent, 50)).execute().get("items", [])
    ids = [it["contentDetails"]["videoId"] for it in items]
    if not ids:
        return None
    now = datetime.now(timezone.utc)
    best = None
    for v in yt.videos().list(part="status", id=",".join(ids)).execute().get("items", []):
        at = v.get("status", {}).get("publishAt")
        if not at:
            continue
        when = datetime.fromisoformat(at.replace("Z", "+00:00"))
        if when > now and (best is None or when > best):
            best = when
    return best.strftime("%Y-%m-%dT%H:%M:%SZ") if best else None


class _Stream:
    """The video file, except that reading it stops as soon as you cancel. A chunk can take minutes to send."""

    def __init__(self, file, should_stop):
        self.file, self.should_stop = file, should_stop
        self.seek, self.tell = file.seek, file.tell

    def read(self, n=-1):
        if self.should_stop():
            raise UploadCancelled("upload cancelled")
        return self.file.read(n)


class _Video(MediaFileUpload):
    def __init__(self, path, should_stop, **options):
        super().__init__(path, **options)
        self.should_stop = should_stop or (lambda: False)

    def stream(self):
        return _Stream(super().stream(), self.should_stop)


def upload_video(
    file_path: str,
    title: str,
    description: str = "",
    tags: list[str] | None = None,
    category_id: str = "10",      # Music
    privacy: str = "unlisted",
    publish_at: str | None = None,
    log=print,
    progress=None,
    should_stop=None,
    thumbnail: str | None = None,
) -> str:
    """Upload a video to YouTube and return its URL.

    Args:
        file_path:    Path to the .mp4 file.
        title:        Video title.
        description:  Video description.
        tags:         List of keyword tags.
        category_id:  YouTube category (10 = Music).
        privacy:      unlisted | public | private.
        publish_at:   RFC 3339 UTC time ("2026-11-20T20:00:00Z"). When set,
                      the video uploads as private and YouTube publishes it
                      at that time (privacy is ignored).
        progress:     optional callable(frac in [0, 1]).
        should_stop:  optional callable; returning True aborts the upload. YouTube makes no video of half a file.
        thumbnail:    optional .jpg to set as the custom thumbnail.

    Returns:
        Full YouTube video URL (https://youtu.be/<id>).
    """
    if not os.path.exists(file_path):
        raise FileNotFoundError(f"Video not found: {file_path}")

    youtube = _service()

    status = {"privacyStatus": privacy, "selfDeclaredMadeForKids": False}
    if publish_at:
        status["privacyStatus"] = "private"   # required by the API for publishAt
        status["publishAt"] = publish_at

    body = {
        "snippet": {
            "title": title,
            "description": description,
            "tags": tags or [],
            "categoryId": category_id,
        },
        "status": status,
    }

    # 32 MB chunks: fewer request round-trips than the default while still
    # giving progress updates and resumability.
    media = _Video(file_path, should_stop, mimetype="video/mp4", resumable=True,
                   chunksize=32 * 1024 * 1024)

    request = youtube.videos().insert(
        part="snippet,status",
        body=body,
        media_body=media,
    )

    log("  Uploading to YouTube...")
    response = None
    retries = 0
    while response is None:
        if should_stop and should_stop():
            raise UploadCancelled("upload cancelled")
        try:
            chunk_status, response = request.next_chunk()
            retries = 0
        except RefreshError as e:
            raise SignInNeeded() from e
        except (HttpError, ConnectionError, socket.timeout, TimeoutError) as e:
            transient = (not isinstance(e, HttpError)
                         or e.resp.status in RETRY_STATUS)
            if not transient or retries >= MAX_RETRIES:
                raise
            retries += 1
            wait = min(60, 2 ** retries) + random.random()
            log(f"  Upload hiccup ({e.__class__.__name__}), retry {retries}/{MAX_RETRIES} in {wait:.0f}s")
            end = time.monotonic() + wait
            while time.monotonic() < end and not (should_stop and should_stop()):
                time.sleep(0.2)
            continue
        if chunk_status:
            frac = chunk_status.progress()
            log(f"  Upload progress: {int(frac * 100)}%")
            if progress:
                progress(frac)

    video_id = response["id"]
    url = f"https://youtu.be/{video_id}"
    log(f"  Upload complete: {url}")
    if publish_at:
        log(f"  Scheduled to go public at {publish_at}")
    if thumbnail and os.path.exists(thumbnail):
        # The video is already up: never raise here, or a retry would upload it twice
        try:
            youtube.thumbnails().set(
                videoId=video_id,
                media_body=MediaFileUpload(thumbnail, mimetype="image/jpeg")).execute()
            log("  Custom thumbnail set")
        except Exception as e:
            log(f"  Couldn't set the thumbnail (the video itself is fine): {e}")
            if isinstance(e, HttpError) and e.resp.status == 403:
                log("  Custom thumbnails need a phone-verified channel: https://www.youtube.com/verify")
    return url
