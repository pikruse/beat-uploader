# packaging/runout.spec
# Everything Runout needs, Python included:  pyinstaller packaging/runout.spec
# → dist/runout, and on a Mac also dist/Runout.app
import os
import sys

from PyInstaller.utils.hooks import collect_all, collect_submodules

root = os.path.abspath(SPECPATH + "/..")
sys.path.insert(0, root)
from src.app import NAME, VERSION

mac, windows = sys.platform == "darwin", sys.platform == "win32"
datas = [(f"{root}/{f}", f) for f in ("ui", "fonts")] + [(f"{root}/LICENSE", ".")]
datas += [(f"{root}/src/daw/{f}", "src/daw") for f in ("wrappers.json", "vst3_ids.json", "live12.xml.gz")]
binaries, hidden = [], ["pedalboard"]
for package in ("librosa", "playwright", "imageio_ffmpeg"):
    d, b, h = collect_all(package)
    datas += d; binaries += b; hidden += h
hidden += collect_submodules("src")

a = Analysis([f"{root}/packaging/run.py"], pathex=[root], datas=datas, binaries=binaries, hiddenimports=hidden,
             excludes=["tkinter", "matplotlib", "IPython", "pytest", "PyQt6", "qtpy", "gi"])
exe = EXE(PYZ(a.pure), a.scripts, [("X utf8_mode=1", None, "OPTION")], exclude_binaries=True, name="runout",
          console=not (mac or windows), icon=f"{root}/packaging/icon.{'icns' if mac else 'ico'}")
folder = COLLECT(exe, a.binaries, a.datas, name="runout")
if mac:
    why = "Runout reads and saves beats and projects here."
    BUNDLE(folder, name="Runout.app", icon=f"{root}/packaging/icon.icns", bundle_identifier="io.github.pikruse.runout",
           version=VERSION.split("-")[0],          # macOS only takes numbers here
           info_plist={
               "CFBundleDisplayName": NAME,
               "LSMinimumSystemVersion": os.environ.get("MIN_MACOS", "13.5"),
               "LSApplicationCategoryType": "public.app-category.music",
               "NSHumanReadableCopyright": "Copyright 2026 Peter Kruse. GPLv3.",
               "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True},      # the window's page comes from this computer
               **{f"NS{f}FolderUsageDescription": why for f in ("Desktop", "Documents", "Downloads")}})
