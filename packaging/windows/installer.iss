; Inno Setup 6 script for TESS Studio (per-user install, no admin rights needed).
; Build with packaging\windows\build.ps1 -Installer, or via GitHub Actions.
#define AppVersion GetEnv("TESS_STUDIO_VERSION")
#if AppVersion == ""
  #define AppVersion "1.0.0"
#endif

[Setup]
AppId={{6C1E7D52-4F0B-4B3E-9C1A-7E5D2A9B1F30}
AppName=TESS Studio
AppVersion={#AppVersion}
AppPublisher=TESS Studio
DefaultDirName={localappdata}\Programs\TESS Studio
DefaultGroupName=TESS Studio
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\..\build
OutputBaseFilename=TESS_Studio_Setup
SetupIconFile=tess_studio.ico
UninstallDisplayIcon={app}\tess_studio.ico
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern

[Languages]
Name: "czech"; MessagesFile: "compiler:Languages\Czech.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "..\..\build\app\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
; pythonw = no console window; the app opens in the default browser.
Name: "{autoprograms}\TESS Studio"; Filename: "{app}\python\pythonw.exe"; Parameters: "-X utf8 ""{app}\studio.py"""; WorkingDir: "{app}"; IconFilename: "{app}\tess_studio.ico"
Name: "{autoprograms}\TESS Studio (s výpisem pro řešení problémů)"; Filename: "{app}\python\python.exe"; Parameters: "-X utf8 ""{app}\studio.py"""; WorkingDir: "{app}"; IconFilename: "{app}\tess_studio.ico"
Name: "{autodesktop}\TESS Studio"; Filename: "{app}\python\pythonw.exe"; Parameters: "-X utf8 ""{app}\studio.py"""; WorkingDir: "{app}"; IconFilename: "{app}\tess_studio.ico"; Tasks: desktopicon

[Run]
Filename: "{app}\python\pythonw.exe"; Parameters: "-X utf8 ""{app}\studio.py"""; WorkingDir: "{app}"; Description: "{cm:LaunchProgram,TESS Studio}"; Flags: postinstall nowait skipifsilent

[UninstallDelete]
; Only the program folder (incl. Python caches). Your data folders and
; settings in %APPDATA%\TESS Studio are never touched.
Type: filesandordirs; Name: "{app}"
