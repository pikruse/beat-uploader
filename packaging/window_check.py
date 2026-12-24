# packaging/window_check.py
"""Open Runout's window from the code and use its page: add a beat, cancel it halfway and retry, try to close
the window, then quit. It changes the settings of whoever runs it, so it's meant for the build machines."""
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# A 14 second kick pattern, made in the page and dropped into the list like a file
ADD_BEAT = """(() => {
  const rate = 22050, n = rate * 14, d = new DataView(new ArrayBuffer(44 + n * 2));
  const text = (at, s) => [...s].forEach((c, i) => d.setUint8(at + i, c.charCodeAt(0)));
  text(0, 'RIFF'); d.setUint32(4, 36 + n * 2, true); text(8, 'WAVEfmt '); d.setUint32(16, 16, true); d.setUint16(20, 1, true); d.setUint16(22, 1, true);
  d.setUint32(24, rate, true); d.setUint32(28, rate * 2, true); d.setUint16(32, 2, true); d.setUint16(34, 16, true); text(36, 'data'); d.setUint32(40, n * 2, true);
  for (let i = 0; i < n; i++) { const s = (i % (rate / 2)) / rate; d.setInt16(44 + i * 2, 28000 * Math.exp(-6 * s) * Math.sin(2 * Math.PI * 60 * s), true); }
  addAny([new File([d.buffer], 'Window test 120.wav')]);
})()"""


def use_it(gui, window, problems):
    def until(what, test, seconds=120):
        end = time.time() + seconds
        while time.time() < end:
            if test():
                print(what, flush=True)
                return
            time.sleep(0.3)
        raise TimeoutError(what)
    try:
        until("window is ready", gui._ready.is_set)
        js = window._window.evaluate_js
        js(ADD_BEAT)
        until("the beat and its waveform show", lambda: js("items.length === 1 && !!items[0].wave"))
        js("document.querySelector('#schemes input[value=ocean]').click(); document.getElementById('skip').checked = true; document.getElementById('start').click()")
        until("it renders", lambda: js("items[0].status").startswith("rendering"))
        assert gui.app.page_choices()["opts"]["scheme"] == "ocean", "the page's choices aren't kept"
        js("[...items[0].node.querySelectorAll('button')].find(b => b.textContent === 'Cancel').click()")
        until("cancel stops it", lambda: js("items[0].status") == "cancelled", 30)
        assert not list(gui.app.RENDERS.glob("Window_test*")), "a cancelled render left its video behind"
        js("[...items[0].node.querySelectorAll('button')].find(b => b.textContent === 'Retry').click()")
        until("retry renders it again", lambda: js("items[0].status").startswith("rendering"))
        assert window._window.events.closing.set(), "the window closed in the middle of a render"
        until("closing asks first", lambda: js("document.getElementById('quitting').open"))
        js("document.getElementById('quitNow').click()")
        until("it quits", gui._stop.is_set)
    except Exception as e:
        problems.append(e)
        gui._quit()


def main():
    import gui
    from src import window
    problems = []
    sys.argv = ["gui.py", "--port", "8799"]
    threading.Thread(target=use_it, args=(gui, window, problems), daemon=True).start()
    gui.main()
    if problems:
        raise SystemExit(f"FAILED: {problems[0]!r}")
    assert not list(gui.app.RENDERS.glob("Window_test*")), "a cancelled render left its video behind"
    print("ALL FINE")


if __name__ == "__main__":              # render workers import this file again
    main()
