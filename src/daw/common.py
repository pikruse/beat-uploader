# src/daw/common.py
"""Small helpers both converters use."""
import math
import os
import re
import time
import zipfile
from pathlib import Path

MAX_UNPACKED = 8 << 30        # refuse zips that unpack to more than this


class Cancelled(Exception):
    pass


def clean(name):
    """A name that is safe for files on macOS and Windows."""
    return re.sub(r"\s+", " ", re.sub(r"[^\w .-]", " ", name)).strip(" .") or "untitled"


def db(gain):
    return 20 * math.log10(gain) if gain > 0 else -math.inf


def unpack(path, into, kinds):
    """Unzip only files with these extensions, keeping their dates."""
    with zipfile.ZipFile(path) as z:
        if sum(i.file_size for i in z.infolist()) > MAX_UNPACKED:
            raise ValueError("this zip is too large to unpack")
        for i in z.infolist():
            if Path(i.filename).suffix.lower() in kinds and "__MACOSX" not in i.filename:
                out = Path(z.extract(i, into))     # extract() drops absolute paths and ".."
                try:
                    stamp = max(0, time.mktime(i.date_time + (0, 0, -1)))
                except (OverflowError, ValueError):
                    stamp = 0
                os.utime(out, (stamp, stamp))


def free_path(folder, name, suffix=""):
    """Never overwrite an earlier conversion: it may have been worked on since."""
    n, p = 1, Path(folder) / f"{name}{suffix}"
    while p.exists():
        n += 1
        p = Path(folder) / f"{name} {n}{suffix}"
    return p


def save_zip(folder, dest, inside="", notes=None):
    """Zip a folder, appearing under its final name only once it's complete. notes: {file name: text} to put beside it."""
    part = dest.with_name(dest.name + ".part")
    with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(p for p in folder.rglob("*") if p.is_file()):
            z.write(f, Path(inside) / f.relative_to(folder))
        for name, text in (notes or {}).items():
            z.writestr(name, text)
    os.replace(part, dest)
