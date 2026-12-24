# packaging/run.py
"""Where the packaged app starts."""
import multiprocessing
import sys

if __name__ == "__main__":
    multiprocessing.freeze_support()          # render workers start this same program
    from src import app
    if sys.stdout is None:                    # a Windows app without a console has nowhere to print
        app.LOG.parent.mkdir(parents=True, exist_ok=True)
        big = app.LOG.exists() and app.LOG.stat().st_size > 1 << 20
        sys.stdout = sys.stderr = open(app.LOG, "w" if big else "a", encoding="utf-8", buffering=1)
    import gui
    gui.main()
