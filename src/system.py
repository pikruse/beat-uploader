# src/system.py
"""Everything that works differently on macOS and Windows."""
import os
import subprocess
import sys
import webbrowser
from http.server import ThreadingHTTPServer
from pathlib import Path
from socketserver import TCPServer

MAC, WINDOWS = sys.platform == "darwin", sys.platform == "win32"
# Without this, every ffmpeg call would flash a console window on Windows
QUIET = {"creationflags": subprocess.CREATE_NO_WINDOW} if WINDOWS else {}


# ── Folders ──────────────────────────────────────────────────

def _user_folder(key, name):
    """Windows lets people (and OneDrive) move Documents, Downloads and Videos, so ask where they are."""
    if WINDOWS:
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as k:
                return Path(os.path.expandvars(winreg.QueryValueEx(k, key)[0]))
        except OSError:
            pass
    return Path.home() / name


DOWNLOADS = _user_folder("{374DE290-123F-4565-9164-39C4925E467B}", "Downloads")
DOCUMENTS = _user_folder("Personal", "Documents")
VIDEOS = _user_folder("My Video", "Movies" if MAC else "Videos")
APP_DATA = (Path.home() / "Library/Application Support" if MAC
            else Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local") if WINDOWS
            else Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share"))

VST3_DIRS = ([Path("/Library/Audio/Plug-Ins/VST3"), Path.home() / "Library/Audio/Plug-Ins/VST3"] if not WINDOWS
             else [Path(os.environ.get("CommonProgramFiles", r"C:\Program Files\Common Files")) / "VST3",
                   APP_DATA / "Programs/Common/VST3"])
# What %FLStudioFactoryData% stands for in an FL project; the newest FL wins
FL_FACTORY = (os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "Image-Line", "FL Studio*") if WINDOWS
              else "/Applications/FL Studio*.app/Contents/Resources/FL")


def tilde(path):
    """A path the way people write it: ~/Downloads."""
    path, home = str(path), str(Path.home())
    return "~" + path[len(home):] if not WINDOWS and path.startswith(home + os.sep) else path


def dark_mode():
    """Is the system in dark mode? For the window's color in the moment before the page is there."""
    try:
        if MAC:
            return subprocess.run(["defaults", "read", "-g", "AppleInterfaceStyle"], capture_output=True, text=True).stdout.strip() == "Dark"
        if WINDOWS:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
                return winreg.QueryValueEx(k, "AppsUseLightTheme")[0] == 0
    except OSError:
        pass
    return False


# ── Opening things ───────────────────────────────────────────

def open_path(path):
    """Open a file in its program. False if nothing opens it."""
    if WINDOWS:
        try:
            os.startfile(path)
            return True
        except OSError:
            return False
    return subprocess.run(["/usr/bin/open" if MAC else "xdg-open", str(path)], capture_output=True).returncode == 0


def show_path(path):
    """Show a file in Finder or File Explorer."""
    if WINDOWS:
        subprocess.Popen(f'explorer /select,"{path}"')      # its exit code means nothing
        return True
    if MAC:
        return subprocess.run(["/usr/bin/open", "-R", str(path)], capture_output=True).returncode == 0
    return open_path(os.path.dirname(path))


def open_url(url):
    """webbrowser goes through osascript on a Mac, which can silently do nothing inside an .app;
    /usr/bin/open always works."""
    if MAC:
        subprocess.Popen(["/usr/bin/open", url])
    else:
        webbrowser.open(url)


class LocalServer(ThreadingHTTPServer):
    """A web server only this computer can reach."""
    daemon_threads = True
    # On Windows this setting would let a second Runout take over the port of the first
    allow_reuse_address = not WINDOWS

    def server_bind(self):
        """HTTPServer also looks up this computer's name on the network here, which makes macOS ask the
        user about "devices on local networks"."""
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address


# ── Notifications ────────────────────────────────────────────

# 'Runout' is the ID the installer gives the Start menu shortcut; Windows only shows notes from IDs it knows
_TOAST = """
$m = [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
$x = $m::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText01)
[void]$x.GetElementsByTagName('text')[0].AppendChild($x.CreateTextNode($env:RUNOUT_NOTE))
$m::CreateToastNotifier('Runout').Show([Windows.UI.Notifications.ToastNotification]::new($x))
"""


def notify(text):
    if MAC:
        cmd = ["osascript", "-e", "on run argv", "-e", 'display notification (item 1 of argv) with title "Runout"', "-e", "end run", text]
    elif WINDOWS:
        cmd = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", _TOAST]
    else:
        return
    try:
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env={**os.environ, "RUNOUT_NOTE": text}, **QUIET)
    except OSError:
        pass


# ── Staying awake ────────────────────────────────────────────

class KeepAwake:
    """Hold off idle sleep while jobs run, so batches finish on their own.
    Windows ties this to the calling thread, so call on() and off() from the same one."""

    def __init__(self):
        self.proc = None

    def on(self):
        if WINDOWS:
            self._windows(0x80000001)                       # keep going, system required
        elif MAC and self.proc is None:
            try:
                self.proc = subprocess.Popen(["caffeinate", "-is", "-w", str(os.getpid())])
            except OSError:
                pass

    def off(self):
        if WINDOWS:
            self._windows(0x80000000)
        elif self.proc is not None:
            self.proc.terminate()
            self.proc = None

    @staticmethod
    def _windows(flags):
        import ctypes
        ctypes.windll.kernel32.SetThreadExecutionState(ctypes.c_uint(flags))
