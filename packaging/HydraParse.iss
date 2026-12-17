; HydraParse installer (Inno Setup 6). Built by packaging\build_release.py, which passes
; AppVersion, AppName, AppPublisher, SourceDir, OutputDir and IconFile.
;
; - Installs per user into %LOCALAPPDATA%\Programs\HydraParse: no admin rights needed,
;   and the app folder stays writable.
; - Upgrades in place (same AppId): run a newer setup over the old one. Projects,
;   databases, lookups and settings live outside the app folder and are kept.
; - Optional "Start HydraParse when I sign in to Windows" for monitoring PCs.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#ifndef AppName
  #define AppName "HydraParse"
#endif
#ifndef AppPublisher
  #define AppPublisher "Green Rebel MetOcean"
#endif

[Setup]
AppId={{6F3C2A51-8B7E-4C1D-9E2F-5A4B3C2D1E0F}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#AppPublisher}
DefaultDirName={localappdata}\Programs\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir={#OutputDir}
OutputBaseFilename={#AppName}-Setup-{#AppVersion}
SetupIconFile={#IconFile}
UninstallDisplayIcon={app}\{#AppName}.exe
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes
RestartApplications=no

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Shortcuts:"
Name: "autostart"; Description: "Start {#AppName} when I sign in to Windows (for monitoring PCs)"; GroupDescription: "Monitoring:"; Flags: unchecked

[Files]
; A new version replaces the whole app folder (no stale files from older builds)
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[InstallDelete]
Type: filesandordirs; Name: "{app}\_internal"

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppName}.exe"; WorkingDir: "{app}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppName}.exe"; WorkingDir: "{app}"; Tasks: desktopicon
Name: "{userstartup}\{#AppName}"; Filename: "{app}\{#AppName}.exe"; WorkingDir: "{app}"; Tasks: autostart

[Run]
Filename: "{app}\{#AppName}.exe"; Description: "Start {#AppName} now"; Flags: nowait postinstall skipifsilent
