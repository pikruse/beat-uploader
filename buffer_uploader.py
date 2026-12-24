# buffer_uploader.py
"""Schedule one video as a Reel / TikTok / YouTube Short through Buffer.

Uses Buffer's GraphQL API (https://developers.buffer.com) with a personal
API key: create one at https://publish.buffer.com/settings/api and add it in the
app's Settings. With several Buffer organizations the first one is used, unless
buffer_org in settings.json (see src/app.py) names another.

    python buffer_uploader.py --channels      # check the key, list channels

The video is uploaded to Buffer once (tus protocol) and the same asset is
attached to one post per channel. Buffer publishes at the scheduled time, so
nothing needs to stay running here afterwards.

Stdlib only, except for certifi: see _trusted().
"""

import base64
import functools
import http.client
import json
import os
import ssl
import time
from urllib.parse import urljoin, urlparse

import certifi

from src import app

API_URL = "https://api.buffer.com"
UPLOAD_URL = "https://uploads.buffer.com/uploads"
SINGLE_UPLOAD_MAX = 95 * 1024 * 1024   # Buffer: one request up to 100 MB
CHUNK = 48 * 1024 * 1024               # bigger files go up in parts (Buffer's example size)
MAX_VIDEO = 1024 * 1024 * 1024         # Buffer's video limit (1 GB)
SEND_PIECE = 1 << 20                   # bytes per socket write (progress granularity)
TIMEOUT = 120
READY_TIMEOUT = 20 * 60                # s to wait for Buffer to process a video
USER_AGENT = f"{app.NAME}/{app.VERSION}"

# Networks this app posts reels to → Buffer channel `service` value
SERVICES = ("instagram", "tiktok", "youtube")

YT_MUSIC_CATEGORY = "10"
DEFAULT_SCHEDULED_LIMIT = 10           # free plan, per channel (used if Buffer won't say)


class BufferError(RuntimeError):
    pass


class Cancelled(BufferError):
    pass


class KeyRefused(BufferError):
    def __init__(self):
        super().__init__("Buffer doesn't accept this API key. Copy it again, or create a new one")


class LimitReached(BufferError):
    """The channel already has as many scheduled posts as the plan allows."""


class Enum(str):
    """A GraphQL enum value: written bare (reel), not quoted ("reel")."""


def api_key():
    key = app.settings()["buffer_key"]
    if not key:
        raise BufferError("not connected yet. Add your key in Settings")
    return key


# ── GraphQL ──────────────────────────────────────────────────

def gql_value(v):
    """Python value → GraphQL input literal. Inline literals (instead of
    $variables) mean we never have to name Buffer's input types."""
    if isinstance(v, Enum):
        return str(v)
    if isinstance(v, bool):
        return "true" if v else "false"
    if v is None:
        return "null"
    if isinstance(v, (int, float)):
        return json.dumps(v)
    if isinstance(v, str):
        return json.dumps(v)        # JSON string escapes are valid GraphQL
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(gql_value(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{" + ", ".join(f"{k}: {gql_value(x)}" for k, x in v.items()
                               if x is not None) + "}"
    raise TypeError(f"can't send {type(v).__name__} to GraphQL")


@functools.cache
def _trusted():
    """Which certificates to trust: this computer's, and the list that comes with certifi. The installed app has its
    own Python, which on a Mac doesn't find the computer's list."""
    context = ssl.create_default_context()
    context.load_verify_locations(certifi.where())
    return context


def _request(method, url, body=None, headers=None, progress=None, base_offset=0, total=None, should_stop=None, key=None):
    """One HTTPS request; *body* may be bytes or (file, length). Returns
    (status, headers, body bytes). Reports bytes sent through *progress*;
    *should_stop* ends it halfway through a file."""
    u = urlparse(url)
    conn = http.client.HTTPSConnection(u.netloc, timeout=TIMEOUT, context=_trusted())
    try:
        conn.putrequest(method, u.path + (f"?{u.query}" if u.query else ""))
        hdrs = {"Authorization": f"Bearer {key or api_key()}", "User-Agent": USER_AGENT}
        hdrs.update(headers or {})
        if isinstance(body, tuple):
            fh, length = body
        else:
            fh, length = None, len(body or b"")
        hdrs["Content-Length"] = str(length)
        for k, v in hdrs.items():
            conn.putheader(k, v)
        conn.endheaders()
        if fh is not None:
            sent = 0
            while sent < length:
                if should_stop and should_stop():
                    raise Cancelled("upload cancelled")
                piece = fh.read(min(SEND_PIECE, length - sent))
                if not piece:
                    raise BufferError("video file got shorter while uploading")
                conn.send(piece)
                sent += len(piece)
                if progress and total:
                    progress((base_offset + sent) / total)
        elif body:
            conn.send(body)
        resp = conn.getresponse()
        return resp.status, {k.lower(): v for k, v in resp.getheaders()}, resp.read()
    except OSError as e:
        raise BufferError(f"couldn't reach Buffer. Check your internet connection ({e})") from e
    finally:
        conn.close()


def gql(query, retries=3, key=None):
    """Run a GraphQL document; returns its `data`. Retries on 429/5xx. *key*: instead of the saved one."""
    payload = json.dumps({"query": query}).encode()
    for attempt in range(retries + 1):
        status, headers, body = _request(
            "POST", API_URL, payload, {"Content-Type": "application/json"}, key=key)
        if status == 429 or status >= 500:
            if attempt < retries:
                wait = int(headers.get("retry-after", "0") or 0) or 5 * 2 ** attempt
                time.sleep(min(wait, 120))
                continue
        if status == 401:
            raise KeyRefused()
        try:
            data = json.loads(body or b"{}")
        except ValueError:
            raise BufferError(f"Buffer API: HTTP {status}: {body[:200]!r}")
        if data.get("errors"):
            raise BufferError("Buffer API: " + "; ".join(
                e.get("message", str(e)) for e in data["errors"]))
        if status >= 400:
            raise BufferError(f"Buffer API: HTTP {status}")
        return data.get("data") or {}
    raise BufferError("Buffer API: rate limited — try again in a few minutes")


# ── Account / channels ───────────────────────────────────────

def check_key(key):
    """Raises KeyRefused if Buffer doesn't accept this key, before it replaces one that works."""
    if not key.isascii() or len(key.split()) != 1:             # not something you can send as a key at all
        raise KeyRefused()
    gql("query { account { organizations { id } } }", retries=0, key=key)


def organization_id():
    org = app.settings()["buffer_org"]
    if org:
        return org
    orgs = gql("query { account { organizations { id name } } }")["account"]["organizations"]
    if not orgs:
        raise BufferError("this Buffer account has no organization")
    return orgs[0]["id"]


def list_channels(org_id=None):
    """[{id, name, displayName, service, isQueuePaused}] for the organization."""
    org_id = org_id or organization_id()
    q = ("query { channels(input: {organizationId: %s}) "
         "{ id name displayName service isQueuePaused } }" % gql_value(org_id))
    return gql(q)["channels"]


def scheduled_posts(org_id=None):
    """{channel id: [dueAt, ...] sorted} for every scheduled (not yet sent) post."""
    org_id = org_id or organization_id()
    out, after = {}, None
    for _ in range(100):                      # 100 pages × 50 — far past any plan limit
        page = f", after: {gql_value(after)}" if after else ""
        q = ("query { posts(first: 50%s, input: {organizationId: %s, filter: {status: [scheduled]}}) "
             "{ edges { node { channelId dueAt } } pageInfo { hasNextPage endCursor } } }"
             % (page, gql_value(org_id)))
        res = gql(q)["posts"]
        for e in res["edges"]:
            out.setdefault(e["node"]["channelId"], []).append(e["node"]["dueAt"])
        if not res["pageInfo"]["hasNextPage"]:
            break
        after = res["pageInfo"]["endCursor"]
    return {ch: sorted(d for d in dues if d) for ch, dues in out.items()}


def scheduled_limit(org_id=None):
    """How many posts each channel may have scheduled on this plan."""
    org_id = org_id or organization_id()
    try:
        orgs = gql("query { account { organizations { id limits { scheduledPosts } } } }")
        for o in orgs["account"]["organizations"]:
            if o["id"] == org_id and o.get("limits", {}).get("scheduledPosts"):
                return int(o["limits"]["scheduledPosts"])
    except BufferError:
        pass
    return DEFAULT_SCHEDULED_LIMIT


def daily_limits(channel_ids, due_at):
    """{channel id: (limit or None, posts already sent + scheduled)} for the day
    around *due_at*. Separate from scheduled_limit: this is a per-day cap for
    each network (e.g. YouTube 1/day), and an empty queue doesn't lift it."""
    q = ("query { dailyPostingLimits(input: {channelIds: %s, date: %s}) "
         "{ channelId limit scheduled sent } }"
         % (gql_value(list(channel_ids)), gql_value(due_at)))
    return {s["channelId"]: (s["limit"], (s["scheduled"] or 0) + (s["sent"] or 0))
            for s in gql(q)["dailyPostingLimits"]}


# ── Upload (tus 1.0.0) ───────────────────────────────────────

def _tus_metadata(filename, org_id):
    b64 = lambda s: base64.b64encode(s.encode()).decode()
    return f"filename {b64(filename)},organizationId {b64(org_id)}"


def _asset_from(body, what):
    try:
        asset = json.loads(body)
    except ValueError:
        raise BufferError(f"{what}: unexpected reply {body[:200]!r}")
    if not asset.get("id"):
        raise BufferError(f"{what}: no asset id in {asset}")
    return asset


def upload_video(path, org_id, log=print, progress=None, should_stop=None, filename=None):
    """Upload *path* to Buffer; returns the asset dict (id, status, ...)."""
    size = os.path.getsize(path)
    filename = filename or os.path.basename(path)
    if size > MAX_VIDEO:
        raise BufferError(f"{filename} is {size / 2**30:.1f} GB — Buffer's limit is 1 GB")
    base = {"Tus-Resumable": "1.0.0", "Upload-Length": str(size),
            "Upload-Metadata": _tus_metadata(filename, org_id)}
    octet = {"Content-Type": "application/offset+octet-stream"}
    log(f"  Buffer: uploading {filename} ({size / 2**20:.0f} MB)")

    with open(path, "rb") as fh:
        if size <= SINGLE_UPLOAD_MAX:          # creation-with-upload, one request
            status, _, body = _request("POST", UPLOAD_URL, (fh, size), {**base, **octet},
                                       progress=progress, total=size, should_stop=should_stop)
            if status not in (200, 201):
                raise BufferError(f"upload failed: HTTP {status} {body[:200]!r}")
            return _asset_from(body, "upload")

        status, headers, body = _request("POST", UPLOAD_URL, b"", base)
        if status != 201 or "location" not in headers:
            raise BufferError(f"upload start failed: HTTP {status} {body[:200]!r}")
        part_url = urljoin(UPLOAD_URL, headers["location"])
        offset = 0
        while offset < size:
            n = min(CHUNK, size - offset)
            status, _, body = _request(
                "PATCH", part_url, (fh, n),
                {"Tus-Resumable": "1.0.0", "Upload-Offset": str(offset), **octet},
                progress=progress, base_offset=offset, total=size, should_stop=should_stop)
            offset += n
            if status == 200 or (status == 201 and offset >= size):
                return _asset_from(body, "upload")
            if status != 204:
                raise BufferError(f"upload part failed: HTTP {status} {body[:200]!r}")
        raise BufferError("upload finished without Buffer returning the asset")


def wait_until_ready(asset, org_id, log=print, should_stop=None):
    """Poll until Buffer has processed the asset (5 s, doubling, max 60 s)."""
    status, delay, waited = asset.get("status", "ready"), 5, 0
    while status == "processing":
        if waited > READY_TIMEOUT:
            raise BufferError("Buffer is still processing the video after 20 min")
        end = time.monotonic() + delay
        while time.monotonic() < end:
            if should_stop and should_stop():
                raise Cancelled("cancelled")
            time.sleep(0.2)
        waited += delay
        delay = min(delay * 2, 60)
        q = ("query { assets(input: {organizationId: %s, ids: [%s]}) "
             "{ edges { node { id status type } } } }"
             % (gql_value(org_id), gql_value(asset["id"])))
        edges = gql(q)["assets"]["edges"]
        status = edges[0]["node"]["status"] if edges else "missing"
        log(f"  Buffer: video {status}")
    if status != "ready":
        raise BufferError(f"Buffer couldn't process the video (status: {status}) — upload it again")
    return asset["id"]


# ── Posts ────────────────────────────────────────────────────

IG_MODES = {                       # app value → trialReelGraduationStrategy
    "reel": None,
    "trial_auto": "automatic",     # Instagram shares it with followers if it does well
    "trial_manual": "manual",      # you share it with followers from the app
}


def post_metadata(service, ig_mode="reel", yt_title=None, yt_privacy="public", collaborators=()):
    """The per-network `metadata` block for a vertical video. Instagram
    *collaborators* (≤5 usernames) only go on normal Reels: Instagram doesn't
    allow them on trial Reels."""
    if service == "instagram":
        trial = IG_MODES[ig_mode]
        ig = {"type": Enum("reel"),
              # a trial Reel goes to non-followers first, not to the feed
              "shouldShareToFeed": trial is None}
        if trial:
            ig["trialReelGraduationStrategy"] = Enum(trial)
        elif collaborators:
            ig["collaborators"] = list(collaborators)[:5]
        return {"instagram": ig}
    if service == "youtube":
        return {"youtube": {"title": yt_title, "type": Enum("short"),
                            "privacy": Enum(yt_privacy), "categoryId": YT_MUSIC_CATEGORY,
                            "madeForKids": False}}
    return None                    # TikTok: caption only for video posts


def create_post(channel_id, text, asset_id, due_at=None, metadata=None, draft=False):
    """Schedule one post. *due_at* = ISO-8601 UTC, or None for the next free
    slot in the channel's Buffer queue. Returns the Buffer post id."""
    inp = {
        "text": text,
        "channelId": channel_id,
        "schedulingType": Enum("automatic"),   # auto-publish (ManyChat + trial Reels need it)
        "mode": Enum("customScheduled" if due_at else "addToQueue"),
        "dueAt": due_at,
        "assets": [{"video": {"id": asset_id}}],
        "metadata": metadata,
    }
    if draft:
        inp["saveToDraft"] = True
    q = ("mutation { createPost(input: %s) { __typename "
         "... on PostActionSuccess { post { id dueAt } } "
         "... on MutationError { message } } }" % gql_value(inp))
    res = gql(q)["createPost"]
    if not res.get("post"):
        msg = res.get("message") or f"createPost failed: {res}"
        # Buffer uses LimitReachedError for other caps too (e.g. posts per day);
        # only a full queue is cured by waiting for a slot.
        if "scheduled posts limit" in msg.lower():
            raise LimitReached(msg)
        raise BufferError(msg)
    return res["post"]["id"]


def iso_utc(when):
    """'2026-12-20T15:00:00Z' → Buffer's '2026-12-20T15:00:00.000Z'."""
    if when and when.endswith("Z") and "." not in when:
        return when[:-1] + ".000Z"
    return when


def main():
    import argparse
    ap = argparse.ArgumentParser(description="Buffer helper")
    ap.add_argument("--channels", action="store_true", help="check the API key and list channels")
    args = ap.parse_args()
    if args.channels:
        org = organization_id()
        limit, sched = scheduled_limit(org), scheduled_posts(org)
        print(f"organization {org}  (up to {limit} scheduled posts per channel)")
        for c in list_channels(org):
            flag = "  (queue paused)" if c.get("isQueuePaused") else ""
            n = len(sched.get(c["id"], []))
            print(f"  {c['service']:<10} {c.get('displayName') or c['name']:<30} {c['id']}"
                  f"  {n}/{limit} scheduled{flag}")
    else:
        ap.print_help()


if __name__ == "__main__":
    main()
