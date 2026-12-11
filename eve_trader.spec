from pathlib import Path

from PyInstaller.building.build_main import Analysis, EXE, PYZ
from PyInstaller.utils.hooks import collect_submodules

project_root = Path(SPECPATH)
datas = [
    (str(project_root / "templates"), "templates"),
    (str(project_root / "Schema.sql"), "."),
]

# esi_client_id.txt is deliberately NOT bundled. It is the optional
# per-install override (see auth.py's resolution order), and it belongs
# beside the installed exe where someone can create and edit it.
#
# That only became TRUE on 2026-12-11. In a onefile build
# Path(__file__).parent is sys._MEIPASS -- the temp directory the archive
# unpacks into, not the install folder -- so auth.py used to look for
# this file somewhere the user could neither see nor write, and a copy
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
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="EveTrader",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    # UPX OFF (2026-12-11). It was on, and it was buying the wrong thing:
    # UPX-compressed binaries draw noticeably more antivirus false
    # positives, and an unsigned PyInstaller onefile already attracts both
    # SmartScreen and AV attention. A few MB off a ~17MB download is not
    # worth more of that friction on the one build a new user judges the
    # app by. Turn it back on only alongside code signing, if ever.
    upx=False,
    # Console stays ON. It is not polish-free -- a window sits behind the
    # app -- but it is where a startup failure, a port clash and the
    # "listening at ..." fallback address actually appear, and losing
    # those costs more than the tidiness gains while this is still going
    # to a handful of people. The browser now opens on its own
    # (app.open_browser_when_ready), so nobody has to read the console to
    # use the app; it is a diagnostic, not the interface. Revisit with
    # pywebview, or console=False plus a log file, once failures are rare.
    console=True,
    icon=str(project_root / "eve_trader.ico"),
)
