# packaging/smoke.py
"""Use a running Runout the way a person would, and check what it makes.

    python packaging/smoke.py --start dist/runout/runout       # start this build, test it, quit it
    python packaging/smoke.py --app "/Applications/Runout.app/Contents/MacOS/runout"      # test the installed app, already open

Renders two beats (mp3 and m4a), converts a small FL project to Ableton and back, saves settings,
and quits. It changes the settings of whoever runs it, so it's meant for the build machines.
"""
import argparse
import gzip
import io
import json
import re
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
AUDIO = ROOT / "test_audio.mp3"


def ffmpeg(*args):
    import imageio_ffmpeg
    return subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", *map(str, args)], capture_output=True, text=True,
                          encoding="utf-8", errors="replace")


class App:
    def __init__(self, url):
        self.url = url

    def get(self, path):
        with urlopen(self.url + path, timeout=30) as r:
            return r.read().decode("utf-8")

    def post(self, path, params=None, body=b"", refused=False):
        """refused: it should say no, and why is what you get back."""
        req = Request(f"{self.url}{path}?{urlencode(params or {})}", data=body, method="POST")
        try:
            with urlopen(req, timeout=120) as r:
                answer = json.loads(r.read())
        except HTTPError as e:
            why = e.read().decode("utf-8")
            return json.loads(why)["error"] if refused else sys.exit(f"{path}: {why}")
        return sys.exit(f"{path} should have been refused: {answer}") if refused else answer

    def wait_until_up(self, seconds=180):
        t0 = time.time()
        while time.time() - t0 < seconds:
            try:
                self.get("/api/busy")
                return time.time() - t0
            except OSError:
                time.sleep(0.5)
        sys.exit("the app never started")

    def finish(self, job, seconds=900):
        t0 = time.time()
        while time.time() - t0 < seconds:
            j = json.loads(self.get("/api/jobs"))["jobs"][str(job)]
            if j["status"] == "done":
                return j, time.time() - t0
            if j["status"].startswith("error"):
                sys.exit(f"{j['title']}: {j['status']}\n" + "\n".join(json.loads(self.get("/api/jobs"))["log"][-30:]))
            time.sleep(1)
        sys.exit(f"{j['title']} took too long: {j['status']}")


def fl_project(name):
    """A small FL zip: a drum sampler, a synth plugin with settings, an audio clip and a mixer bus."""
    from src.daw import flp, wrapper
    synth = next(t for t in wrapper.load_templates().items() if t[1]["name"] == "Serum2")
    strip = lambda n, **k: {"name": n, "color": "d22d2d", "on": True, "gain": 1.0, "pan": 0.0, "routes": {0: 1.0}, "slots": [], **k}
    chan = lambda n, i, kind, **k: {"name": n, "color": "d22d2d", "insert": i, "kind": kind, "sample": None, "plugin": None, **k}
    song = {
        "title": name, "comment": "", "tempo": 140, "sample_root": "/Users/Shared/somewhere else",
        "patterns": [{"name": "Kick", "color": "d22d2d", "channel": 0, "notes": [(b, 0.25, 60, 100) for b in range(4)]},
                     {"name": "Lead", "color": "d22d2d", "channel": 1, "notes": [(0, 2, 64, 90), (2, 2, 67, 90)]}],
        "channels": [chan("Kick", 1, "sampler", sample="kick é.wav"),
                     chan("Lead", 2, "synth", plugin=wrapper.build(synth[0], "Serum2", b"component", b"controller", True, {})),
                     chan("Loop", 3, "clip", sample="loop.wav")],
        "items": [{"start": 0, "end": 4, "row": 0, "muted": False, "pattern": 0}, {"start": 0, "end": 4, "row": 1, "muted": False, "pattern": 1},
                  {"start": 0, "end": 8, "row": 2, "muted": False, "channel": 2}],
        "rows": [{"name": n, "color": "d22d2d"} for n in ("Kick", "Lead", "Loop")],
        "inserts": {0: strip("Master", routes={}), 1: strip("Kick", gain=0.5), 2: strip("Lead", pan=-0.5), 3: strip("Loop")}}
    out = io.BytesIO()
    with tempfile.TemporaryDirectory() as tmp, zipfile.ZipFile(out, "w") as z:
        for n, (file, dur) in enumerate((("kick.wav", 0.4), ("loop.wav", 6))):
            assert ffmpeg("-y", "-i", AUDIO, "-t", dur, Path(tmp) / file).returncode == 0
            z.write(Path(tmp) / file, ("kick é.wav", "loop.wav")[n])
        z.writestr(f"{name}.flp", flp.write(song))
    return out.getvalue()


def warp_clip(als):
    """Play the audio clip a tenth faster, so converting it back has to time-stretch."""
    xml = gzip.decompress(als.read_bytes()).decode("utf-8")
    clip = re.search(r"<AudioClip .*?</AudioClip>", xml, re.S)[0]
    markers = '<WarpMarkers><WarpMarker Id="0" SecTime="0" BeatTime="0" /><WarpMarker Id="1" SecTime="5" BeatTime="10.6" /></WarpMarkers>'
    new = re.sub(r"<WarpMarkers>.*?</WarpMarkers>|<WarpMarkers />", markers, clip, flags=re.S)
    new = new.replace('<IsWarped Value="false" />', '<IsWarped Value="true" />')
    assert new != clip
    als.write_bytes(gzip.compress(xml.replace(clip, new).encode("utf-8")))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--start", help="the program to start, without its window, and test")
    ap.add_argument("--app", help="the installed program that's open: check its window, and that opening it twice doesn't start two")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-video", action="store_true", help="only settings and projects, which takes seconds")
    ap.add_argument("--save-to", help="folder for the converted projects (default: a temporary one)")
    a = ap.parse_args()
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(errors="replace")
    proc = subprocess.Popen([a.start, "--no-window", "--port", str(a.port)]) if a.start else None
    app = App(f"http://127.0.0.1:{a.port}")
    print(f"started in {app.wait_until_up():.1f} s")

    if a.app:
        while not json.loads(app.get("/api/jobs"))["window"]:
            time.sleep(1)
        assert subprocess.run([a.app], timeout=60).returncode == 0
        app.wait_until_up(1)
        print("window: open, and only once")
    try:
        urlopen(Request(app.url + "/api/settings", headers={"Host": "example.com"}), timeout=10)
        sys.exit("another website could read the settings")
    except HTTPError as e:
        assert e.code == 403

    page = app.get("/")
    assert "<title>Runout</title>" in page and "__HERE__" not in page and "ember" in page
    assert "showSettings" in app.get("/ui/app.js")

    # Only Buffer can say that a key is wrong, so this also shows that the app reaches it and trusts its certificate
    why = app.post("/api/settings", body=b'{"buffer_key": "not-a-real-key"}', refused=True)
    assert "doesn't accept this API key" in why, why
    print("Buffer: reachable")

    from src.app import save_settings
    save_settings({"buffer_key": "not-a-real-key"})
    saved = app.post("/api/settings", body=json.dumps({"producer": "Tester é", "buffer_key": ""}).encode())
    assert saved["producer"] == "Tester é" and "not-a-real" not in json.dumps(saved)
    assert saved["buffer"] is True, "an empty key field must keep the saved key"
    assert json.loads(app.get("/api/settings")) == saved
    app.post("/api/settings", body=b'{"producer": "", "hashtags": "#one"}')
    app.post("/api/sign_out", {"what": "buffer"})
    assert json.loads(app.get("/api/settings"))["buffer"] is False
    print("settings: fine")

    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        assert ffmpeg("-y", "-i", AUDIO, "-c:a", "aac", tmp / "beat.m4a").returncode == 0
        jobs = [(f, app.post("/api/submit", {"filename": f"Smoke {f.suffix[1:]} é 140.x{f.suffix}", "title": f"Smoke {f.suffix[1:]} é", "skip": "1",
                                             "producer": "" if f == AUDIO else "Someone"}, f.read_bytes())["id"]) for f in (AUDIO, tmp / "beat.m4a") if not a.no_video]
        for f, job in jobs:
            j, took = app.finish(job)
            info = ffmpeg("-i", j["url"]).stderr
            assert "1920x1080" in info and "Audio: aac" in info, info
            assert ffmpeg("-v", "error", "-i", j["url"], "-f", "null", "-").stderr == ""
            print(f"video from {f.suffix}: {re.search('Duration: (.+?),', info)[1]}, made in {took:.0f} s, {j['url']}")
        if jobs and sys.platform != "linux":
            app.post("/api/open", {"id": jobs[0][1], "what": "show"})

        save_to = Path(a.save_to) if a.save_to else tmp / "out é"
        app.post("/api/project/file", {"batch": "0" * 16, "path": "Tiny é.zip"}, fl_project("Tiny é"))
        j, _ = app.finish(app.post("/api/submit_project", {"batch": "0" * 16, "filename": "Tiny é.zip", "title": "Tiny é", "save_to": save_to})["id"])
        r = j["result"]
        assert r["to"] == "live" and not r["missing"] and r["plugins"] == 1 and r["clips"] == 3, r
        als = Path(r["open"])
        xml = gzip.decompress(als.read_bytes()).decode("utf-8")
        paths = set(re.findall(r'<Path Value="([^"]+)" />', xml))
        assert paths and all(Path(p).is_file() and "\\" not in p for p in paths if p.endswith(".wav")), paths
        print(f"FL to Ableton: {als}")

        warp_clip(als)
        for p in als.parent.rglob("*"):
            if p.suffix in (".als", ".wav"):
                app.post("/api/project/file", {"batch": "1" * 16, "path": p.relative_to(als.parent).as_posix()}, p.read_bytes())
        j, _ = app.finish(app.post("/api/submit_project", {"batch": "1" * 16, "filename": "Back", "title": "Back again é", "save_to": save_to})["id"])
        r = j["result"]
        assert r["to"] == "fl" and not r["missing"] and r["plugins"] == 1 and r["clips"] == 3, r
        from src.daw import flp
        samples = [v.decode("utf-16-le").rstrip("\0") for i, v in flp.events(Path(r["open"]).read_bytes()) if i == 196]
        assert len(samples) == 2 and all(Path(p).is_file() for p in samples), samples
        print(f"Ableton to FL: {r['open']}")

        app.post("/api/project/learn", {"folder": save_to})
        while (state := json.loads(app.get("/api/project/info"))["learning"]).startswith("reading"):
            time.sleep(0.5)
        assert not state.startswith("error"), state
        print(f"learning plugins: {state}")

    assert app.get("/api/busy") == "0"
    app.post("/api/quit")
    if proc:
        assert proc.wait(40) == 0
    else:
        for _ in range(80):
            try:
                app.get("/api/busy")
                time.sleep(0.5)
            except OSError:
                break
        else:
            sys.exit("it didn't quit")
        for _ in range(30):
            if sys.platform != "win32" or "runout.exe" not in subprocess.run(["tasklist"], capture_output=True, text=True).stdout:
                break
            time.sleep(1)
        else:
            sys.exit("its window is gone, but the program still runs")
    print("quit cleanly\nALL FINE")


if __name__ == "__main__":
    main()
