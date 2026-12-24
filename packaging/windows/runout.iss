; packaging/windows/runout.iss
; dist\runout (from runout.spec) → dist\Runout-Setup.exe:  iscc /DVersion=1.0.0 packaging\windows\runout.iss
[Setup]
AppId={{6E0B6C1C-6A0E-4B58-9C5B-2B7A7C0E3F51}
AppName=Runout
AppVersion={#Version}
AppPublisher=prod_pk
AppPublisherURL=https://github.com/pikruse/runout
DefaultDirName={autopf}\Runout
; Just for this user, so nobody needs an administrator password
PrivilegesRequired=lowest
DisableProgramGroupPage=yes
DisableDirPage=yes
LicenseFile=..\..\LICENSE
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
SetupIconFile=..\icon.ico
UninstallDisplayIcon={app}\runout.exe
WizardStyle=modern
Compression=lzma2
SolidCompression=yes
CloseApplications=yes
OutputDir=..\..\dist
OutputBaseFilename=Runout-Setup

[InstallDelete]
; Leftovers of an older version would be loaded along with the new one
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "..\..\dist\runout\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Tasks]
Name: desktop; Description: "Put Runout on the desktop"

[Icons]
; src/system.py sends notifications as "Runout", which Windows looks up here
Name: "{autoprograms}\Runout"; Filename: "{app}\runout.exe"; AppUserModelID: "Runout"
Name: "{autodesktop}\Runout"; Filename: "{app}\runout.exe"; AppUserModelID: "Runout"; Tasks: desktop

[Run]
Filename: "{app}\runout.exe"; Description: "Open Runout"; Flags: postinstall nowait skipifsilent
