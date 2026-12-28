; EVE Trader -- Inno Setup script
;
; Turns the dist\EveTrader folder into an installer with a Start Menu
; entry, an uninstaller and an upgrade path. PyInstaller produces a
; program, not an installation: no Start Menu entry, nothing in "Installed
; apps", and no way to upgrade other than overwriting files by hand.
;
; HOW TO BUILD
;   1. pyinstaller -y eve_trader.spec       -> dist\EveTrader\EveTrader.exe
;      (-y because it asks before replacing the folder from last time)
;   2. Install Inno Setup (jrsoftware.org/isdl.php), then either open this
;      file in its compiler and press Build, or run:
;          iscc installer.iss
;   3. The installer lands in dist\installer\EveTrader-Setup-<version>.exe
;
; VERSION lives in app_identity.APP_VERSION. Keep MyAppVersion below in
; step with it -- the two are not wired together, because this file is
; read by a tool that cannot import Python, and a build script that reads
; one and writes the other would be a third place for them to disagree.
;
; WHAT THIS DOES NOT DO: sign anything. An unsigned installer still shows
; SmartScreen's "Windows protected your PC" on first run, and that is a
; certificate purchase rather than a scripting problem. Everything else
; about the install is handled here.

#define MyAppName "EVE Trader"
#define MyAppVersion "0.6.2"
#define MyAppExeName "EveTrader.exe"

[Setup]
AppId={{8D4C2E51-7F3B-4A96-9C18-2B5E7A0D6F43}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
VersionInfoVersion={#MyAppVersion}
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
; PER-USER BY DEFAULT (lowest), so the install needs no administrator
; prompt. This app writes nothing to its own directory -- the database,
; tokens and caches all live under %APPDATA%\EveTrader (see db.DATA_DIR)
; -- so there is nothing that needs machine-wide permissions, and an
; elevation prompt on a hobby tool is friction that buys nothing.
PrivilegesRequired=lowest
OutputDir=dist\installer
OutputBaseFilename=EveTrader-Setup-{#MyAppVersion}
SetupIconFile=eve_trader.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
; Upgrades: installing over an existing copy replaces the exe in place and
; keeps the Start Menu entry, rather than stacking a second entry in
; "Installed apps". AppId above is what ties versions together, so it must
; never change between releases.
; Asks for the app to be closed first if it is running. The name is the one
; app_lifecycle.py holds for as long as it does.
AppMutex=EveTraderIsRunning
DisableDirPage=auto
DisableProgramGroupPage=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Additional shortcuts:"; Flags: unchecked

[InstallDelete]
; What the last version came with, which this one may not need. Only ever
; files this installer put there: nothing of the user's is in {app}.
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "dist\EveTrader\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\Uninstall {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
; postinstall + nowait: the app opens its own window and runs until that is
; closed, so this must not wait for it to exit. skipifsilent keeps an
; unattended install unattended.
Filename: "{app}\{#MyAppExeName}"; Description: "Start {#MyAppName} now"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; Nothing listed on purpose. The uninstaller removes what it installed and
; leaves %APPDATA%\EveTrader alone -- that folder holds the user's
; database, their saved logins and months of market history, none of which
; an uninstall should silently destroy. Someone who truly wants it gone
; can delete the folder; someone reinstalling keeps everything.
