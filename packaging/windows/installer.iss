; Inno Setup 6 script for TauFit (per-user install, no admin rights needed).
; Build with packaging\windows\build.ps1 -Installer, or via GitHub Actions.
#define AppVersion GetEnv("TAUFIT_VERSION")
#if AppVersion == ""
  #define AppVersion "1.0.0"
#endif

[Setup]
AppId={{6C1E7D52-4F0B-4B3E-9C1A-7E5D2A9B1F30}
AppName=TauFit
AppVersion={#AppVersion}
AppPublisher=TauFit
DefaultDirName={localappdata}\Programs\TauFit
DefaultGroupName=TauFit
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\..\build
OutputBaseFilename=TauFit_Setup
SetupIconFile=taufit.ico
UninstallDisplayIcon={app}\taufit.ico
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
Name: "{autoprograms}\TauFit"; Filename: "{app}\python\pythonw.exe"; Parameters: "-X utf8 ""{app}\taufit.py"""; WorkingDir: "{app}"; IconFilename: "{app}\taufit.ico"
Name: "{autoprograms}\TauFit (náhradní okno)"; Filename: "{app}\python\pythonw.exe"; Parameters: "-X utf8 ""{app}\taufit.py"" --app-window"; WorkingDir: "{app}"; IconFilename: "{app}\taufit.ico"
Name: "{autoprograms}\TauFit (s výpisem pro řešení problémů)"; Filename: "{app}\python\python.exe"; Parameters: "-X utf8 ""{app}\taufit.py"""; WorkingDir: "{app}"; IconFilename: "{app}\taufit.ico"
Name: "{autodesktop}\TauFit"; Filename: "{app}\python\pythonw.exe"; Parameters: "-X utf8 ""{app}\taufit.py"""; WorkingDir: "{app}"; IconFilename: "{app}\taufit.ico"; Tasks: desktopicon

[Run]
Filename: "{app}\python\pythonw.exe"; Parameters: "-X utf8 ""{app}\taufit.py"""; WorkingDir: "{app}"; Description: "{cm:LaunchProgram,TauFit}"; Flags: postinstall nowait skipifsilent

[UninstallDelete]
; Only the program folder (incl. Python caches). Your data folders and
; settings in %APPDATA%\TauFit are never touched.
Type: filesandordirs; Name: "{app}"

[Code]
// Before installing or updating: end TauFit processes running from the install folder
// (also stuck ones from older versions). Files in use could not be replaced and
// the installation would be left half old, half new. Other programs are not touched.
procedure StopRunningTauFit();
var
  ResultCode: Integer;
begin
  Exec(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'),
    '-NoProfile -ExecutionPolicy Bypass -Command "Get-Process | Where-Object { $_.Path -like ''' +
    ExpandConstant('{app}') + '\*'' } | Stop-Process -Force"',
    '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  StopRunningTauFit();
  Result := '';
end;

function InitializeUninstall(): Boolean;
begin
  StopRunningTauFit();
  Result := True;
end;
