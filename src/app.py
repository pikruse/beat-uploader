# src/app.py
"""The app's name, where it keeps things, and what the user has set.

Nothing is written next to the code, because an installed app can't change its own folder:

    DATA      settings, logins, the page's last choices, reels waiting for Buffer, plugins it learned from your FL projects
    RENDERS   finished videos
    LOG       what the app printed
"""
import json
import os
import shutil
import subprocess
from pathlib import Path

from src import system

NAME, VERSION = "Runout", "1.1.0-beta.2"        # with a "-beta.1" it's a pre-release, see docs/developers.md
ROOT = Path(__file__).resolve().parent.parent       # the code, with ui/ and fonts/

DATA = system.APP_DATA / NAME
LOG = (Path.home() / "Library/Logs" if system.MAC else DATA) / f"{NAME}.log"
RENDERS = system.VIDEOS / NAME
AUTH = DATA / "auth"                                # YouTube and BeatStars logins
SETTINGS = DATA / "settings.json"
PAGE = DATA / "page.json"                           # what was last chosen on the page: colors, captions, schedule...

DEFAULTS = {
    "producer": "",                                 # the credit when a beat's file name has none
    "email": "", "instagram": "", "tiktok": "",     # for the video description
    "hashtags": "#typebeat #beats #instrumental #freebeat #underground #hiphop #rap #trap #lofi #chill #dark "
                "#emotional #melodic",
    "buffer_key": "", "buffer_org": "",
}


def settings():
    try:
        return {**DEFAULTS, **json.loads(SETTINGS.read_text(encoding="utf-8"))}
    except (OSError, ValueError):
        return dict(DEFAULTS)


def save_settings(changes):
    new = {**settings(), **{k: str(v).strip() for k, v in changes.items() if k in DEFAULTS}}
    write_private(SETTINGS, json.dumps(new, indent=1))


def page_choices():
    try:
        return json.loads(PAGE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_page_choices(changes):
    write_private(PAGE, json.dumps({**page_choices(), **changes}))


def write_private(path, text):
    """Write a file only this user can read, replacing the old one in one go."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


# ── Moving in from Beat Uploader, this app's old name ────────
# It kept logins and .env next to its code, and the rest in its own Application Support folder.

OLD_DATA = system.APP_DATA / "Beat Uploader"
OLD_ENV = {"CONTACT_EMAIL": "email", "INSTAGRAM": "instagram", "TIKTOK": "tiktok",
           "BUFFER_API_KEY": "buffer_key", "BUFFER_ORG_ID": "buffer_org"}
OLD_BUILT_IN = {"producer": "pk", "hashtags": DEFAULTS["hashtags"].replace("#freebeat", "#freebeat #prod_pk #pk #glo")}


def _old_folder(search):
    """The folder the old version ran from, or None."""
    spots = [ROOT]
    if search and system.MAC:                       # the installed app is somewhere else, so ask Spotlight
        for name in ("Beat Uploader.command", "Runout.command"):
            out = subprocess.run(["mdfind", f'kMDItemFSName == "{name}"'], capture_output=True, text=True).stdout
            spots += [Path(line).parent for line in out.splitlines()]
    return next((s for s in spots if (s / "auth").is_dir() or (s / ".env").is_file()), None)


def _move_data(first, log):
    if first and OLD_DATA.is_dir():
        OLD_DATA.rename(DATA)                       # moved, not copied, so waiting reels can't post twice
        log(f"Moved {OLD_DATA} to {DATA}")


def _copy_logins(first, log):
    old = _old_folder(first)
    if old and (old / "auth").is_dir() and not AUTH.exists():
        shutil.copytree(old / "auth", AUTH, symlinks=True, ignore=shutil.ignore_patterns("Singleton*", "*Cache*"))
        log(f"Copied your logins from {old / 'auth'}")
    if old and not SETTINGS.exists():
        env = old / ".env"
        rows = [line.partition("=") for line in env.read_text(encoding="utf-8").splitlines()] if env.is_file() else []
        found = {OLD_ENV[k.strip()]: v.strip().strip("'\"") for k, _, v in rows if k.strip() in OLD_ENV}
        save_settings({**OLD_BUILT_IN, **found})
        log(f"Copied your settings from {old}")


def move_in(log=print):
    """Bring over what the old version saved. Does nothing once that's done, or if there's nothing."""
    first = not DATA.exists()
    for step in (_move_data, _copy_logins):
        try:
            step(first, log)
        except OSError as e:                        # e.g. macOS was told not to allow the old folder
            log(f"Couldn't bring everything over from Beat Uploader: {e}")
    DATA.mkdir(parents=True, exist_ok=True)
    DATA.chmod(0o700)                               # logins are in here
