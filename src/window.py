# src/window.py
"""Runout's own window: a web view showing the page that gui.py makes.

macOS draws it with WebKit and Windows with WebView2, both part of the system.
"""
import threading

import webview

from src import app, system

WEBVIEW2 = "https://developer.microsoft.com/microsoft-edge/webview2/consumer/"
_window = None


def available():
    """Windows 10 can lack WebView2. Say so, instead of opening a window that stays blank."""
    if not system.WINDOWS:
        return True
    from webview.platforms import winforms
    if winforms.renderer == "edgechromium":
        return True
    import ctypes
    ctypes.windll.user32.MessageBoxW(None, "Runout needs Microsoft's WebView2, which is missing on this computer. Its download page "
                                     "opens when you close this message. Install it, then open Runout again.", app.NAME, 0x30)
    system.open_url(WEBVIEW2)
    return False


def show():
    """Bring the window to the front, also when it's minimized."""
    if _window:
        _window.restore()
        _window.show()


def hide():
    """Take the window off the screen. In full screen it has to leave that first: macOS would go on showing the
    window's Space without it, which is a black screen until the program ends."""
    if not _window:
        return
    if _full_screen():
        from PyObjCTools import AppHelper
        _window.events.restored.clear()
        AppHelper.callAfter(_window.native.toggleFullScreen_, None)
        _window.events.restored.wait(3)
    _window.hide()


def _full_screen():
    if not system.MAC:
        return False
    import AppKit
    return bool(_window.native.styleMask() & AppKit.NSWindowStyleMaskFullScreen)


def reload():
    if _window:
        _window.load_url(_window.original_url)


def close():
    """Close it for good, without asking."""
    if _window:
        _window.destroy()


def run(url, background, busy, stop, ready=lambda: None):
    """Show the window. Returns once it's closed.

    busy(): is anything still going? Then the page asks before quitting.
    stop(): ends the server and workers. Called before the window goes, because quitting from the
            menu on a Mac ends the program right there.
    """
    global _window
    if system.MAC:
        _mac_file_picker()

    def ask():
        show()
        _window.evaluate_js("askToQuit()")

    def closing():
        if not busy():
            if system.MAC and not _full_screen():
                _window.native.orderOut_(None)       # at once; hide() would only do it after stop()
            stop()
            return True
        threading.Thread(target=ask, daemon=True).start()     # this thread has to let go of the window first
        return False

    room = _screen_size()
    width, height = min(1360, room[0] - 40), min(880, room[1] - 40)
    # macOS centers it by itself
    x, y = ((room[0] - width) // 2, (room[1] - height) // 2) if system.WINDOWS else (None, None)
    _window = webview.create_window(app.NAME, url, width=width, height=height, x=x, y=y, min_size=(min(700, width), min(560, height)),
                                    background_color=background, text_select=True)
    _window.events.closing += closing
    _window.events.loaded += ready
    webview.start(private_mode=False, storage_path=str(app.DATA / "window"))


def _screen_size():
    """How large a window can be next to the Dock or taskbar, in the units a page uses."""
    if system.MAC:
        import AppKit
        size = AppKit.NSScreen.mainScreen().visibleFrame().size
        return int(size.width), int(size.height)
    if system.WINDOWS:
        import ctypes
        from ctypes import wintypes
        area = wintypes.RECT()
        ctypes.windll.user32.SetProcessDPIAware()              # pywebview does this too; before it, sizes are made up
        ctypes.windll.user32.SystemParametersInfoW(0x30, 0, ctypes.byref(area), 0)      # SPI_GETWORKAREA
        scale = ctypes.windll.user32.GetDpiForSystem() / 96
        return int((area.right - area.left) / scale), int((area.bottom - area.top) / scale)
    return 1400, 920


def _mac_file_picker():
    """pywebview's picker can't choose folders, so give the page a plain macOS one that can."""
    import AppKit
    import objc
    from webview.platforms.cocoa import BrowserView

    class BrowserDelegate(objc.Category(BrowserView.BrowserDelegate)):
        def webView_runOpenPanelWithParameters_initiatedByFrame_completionHandler_(self, view, wanted, frame, done):
            panel = AppKit.NSOpenPanel.openPanel()
            panel.setAllowsMultipleSelection_(wanted.allowsMultipleSelection())
            panel.setCanChooseDirectories_(wanted.allowsDirectories())
            panel.setCanChooseFiles_(not wanted.allowsDirectories())
            if wanted.respondsToSelector_("_allowedFileExtensions") and wanted._allowedFileExtensions():
                panel.setAllowedFileTypes_(wanted._allowedFileExtensions())
            done(panel.URLs() if panel.runModal() == AppKit.NSModalResponseOK else None)
