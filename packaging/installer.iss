; Astro Air Panel - Windows installer script (Inno Setup 6)
;
; Usage:
;   "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" packaging\installer.iss
; Output: dist\AstroAirPanel-Setup-<version>.exe
;
; Copy rules (same as the app itself):
;   * Plain words - "ASIAIR imaging & guiding log tool", not "SMB client";
;   * No invented claims;
;   * Sensible defaults - Program Files (64-bit), no autostart,
;     desktop shortcut is the only optional task.

#define AppName "Astro Air Panel"
#define AppVersion "2.3.4"
#define AppPublisher "Astro Air Panel"
#define AppExe "astro-air-panel.exe"

[Setup]
AppId={{7A6E1B42-8C5D-4A0E-9F31-2C4D5E6F7081}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher={#AppPublisher}
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
OutputDir=..\dist
OutputBaseFilename=AstroAirPanel-Setup-{#AppVersion}
SetupIconFile=icon.ico
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayIcon={app}\{#AppExe}
; PyInstaller onedir bundle ships every runtime - no dependency checks needed.
; **English-only wizard** (user request): pin the language so the installer
; never follows the OS locale into Chinese.

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[CustomMessages]
CreateDesktopIcon=Create a &desktop shortcut
LaunchProgram=Launch %1 now

[Files]
Source: "..\dist\astro-air-panel\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "Additional tasks:"; Flags: checkedonce

[Run]
Filename: "{app}\{#AppExe}"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; Runtime caches written inside the install dir (log mirror / render cache)
Type: filesandordirs; Name: "{app}\cache"
