# packaging/run.py
"""Where the packaged app starts."""
import multiprocessing
import os
import sys


def log_to_file():
    """An app without a terminal has nowhere to print, so print to its log."""
    from src import app
    app.LOG.parent.mkdir(parents=True, exist_ok=True)
    big = app.LOG.exists() and app.LOG.stat().st_size > 1 << 20
    log = open(app.LOG, "w" if big else "a", encoding="utf-8", buffering=1)
    if sys.platform != "win32":
        os.dup2(log.fileno(), 1)              # ffmpeg and other helpers print here too
        os.dup2(log.fileno(), 2)
    sys.stdout = sys.stderr = log


if __name__ == "__main__":
    multiprocessing.freeze_support()          # render workers start this same program
    if "--no-window" not in sys.argv:
        log_to_file()
    import gui
    gui.main()
