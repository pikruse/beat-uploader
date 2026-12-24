# packaging/runout.spec
# Everything Runout needs in one folder, Python included:  pyinstaller packaging/runout.spec
import sys
from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules

root = SPECPATH + "/.."
datas = [(f"{root}/{f}", f) for f in ("ui", "fonts")] + [(f"{root}/src/daw/{f}", "src/daw") for f in ("wrappers.json", "vst3_ids.json", "live12.xml.gz")]
binaries, hidden = [], ["pedalboard"]
for package in ("librosa", "playwright", "imageio_ffmpeg"):
    d, b, h = collect_all(package)
    datas += d; binaries += b; hidden += h
hidden += collect_submodules("src")

a = Analysis([f"{root}/packaging/run.py"], pathex=[root], datas=datas, binaries=binaries, hiddenimports=hidden,
             excludes=["tkinter", "matplotlib", "IPython", "pytest"])
exe = EXE(PYZ(a.pure), a.scripts, [("X utf8_mode=1", None, "OPTION")], exclude_binaries=True, name="runout",
          console=sys.platform != "win32", icon=f"{root}/packaging/icon.ico" if sys.platform == "win32" else None)
COLLECT(exe, a.binaries, a.datas, name="runout")
