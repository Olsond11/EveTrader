from pathlib import Path

from PyInstaller.building.build_main import Analysis, COLLECT, EXE, PYZ
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

project_root = Path(SPECPATH)
datas = [
    (str(project_root / "templates"), "templates"),
    (str(project_root / "Schema.sql"), "."),
    # Also the exe's own icon (see icon= below); this copy is served to the
    # page as its tab icon.
    (str(project_root / "eve_trader.ico"), "."),
    # pywebview's own scripts, which it reads as each page loads. Its hook
    # collects these; the general one that ships with PyInstaller for the
    # same package doesn't, and only one of the two is used.
    *collect_data_files("webview", subdir="js"),
]

# esi_client_id.txt is deliberately NOT bundled. It is the optional
# per-install override (see auth.py's resolution order), and it belongs
# beside the installed exe where someone can create and edit it.
#
# That only became TRUE on 2026-12-11. In a build Path(__file__).parent
# is sys._MEIPASS -- the _internal folder, not the one the exe is in (and
# in the one-file builds this made until 2026-12-22, a temp directory) --
# so auth.py used to look for this file in the wrong place, and a copy
# dropped next to the exe was never read. auth._client_id_file_candidates
# now checks beside the executable first when frozen. Bundling a copy
# would be actively unhelpful: it would sit at the extraction path and
# could shadow the editable one.
#
# In a packaged build the ordinary way to set an application ID is the
# Settings page, which stores it in the database -- no file, no rebuild.

hiddenimports = [
    "dotenv",
    "jwt",
    "requests_oauthlib",
    *collect_submodules("aiohttp"),
    # The app's own window. app_window.py imports webview inside a function
    # and webview picks its Windows half by name at run time, so this says
    # it outright. Its DLLs come with it: pywebview and pythonnet both ship
    # PyInstaller hooks.
    "webview.platforms.winforms",
    "webview.platforms.edgechromium",
    "clr",
]

a = Analysis(
    [str(project_root / "app.py")],
    pathex=[str(project_root)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["pytest", "playwright"],
    noarchive=False,
)
pyz = PYZ(a.pure)
# A FOLDER, NOT ONE FILE (2026-12-22): dist\EveTrader\EveTrader.exe with
# everything it needs beside it. A single exe unpacks itself into a
# temporary folder on every start, which is the slow part of starting it,
# has antivirus read the lot again each time, and with a window of its own
# has more to unpack and more that can still be in use when it cleans up.
# One file was only ever easier to hand round by itself, and the installer
# does that.
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="EveTrader",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    # UPX OFF (2026-12-11). It was on, and it was buying the wrong thing:
    # UPX-compressed binaries draw noticeably more antivirus false
    # positives, and an unsigned PyInstaller build already attracts both
    # SmartScreen and AV attention. A few MB off a ~17MB download is not
    # worth more of that friction on the one build a new user judges the
    # app by. Turn it back on only alongside code signing, if ever.
    upx=False,
    # CONSOLE OFF (2026-12-12). It was on because the console was where a
    # startup failure, a port clash and the fallback address appeared --
    # losing that was worse than the stray window looked. app_log.install()
    # now captures all of it to %APPDATA%\EveTrader\eve_trader.log, with
    # timestamps, which is strictly better for the job the console was
    # doing: a file can be sent, a console scrolls away and is closed.
    #
    # Safe BECAUSE OF A CHECKED FACT, not an assumption: PyInstaller sets
    # sys.stdout and sys.stderr to None in windowed mode, and the usual
    # consequence is that every print() raises AttributeError. CPython's
    # print() returns silently when stdout is None (tested 2026-12-11),
    # and nothing outside the CLI tools writes to those streams directly.
    # app_log replaces them anyway, so the output has somewhere to go.
    #
    # Unhandled startup exceptions stay visible: PyInstaller shows a
    # traceback dialog in windowed mode.
    console=False,
    icon=str(project_root / "eve_trader.ico"),
)
COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="EveTrader")
