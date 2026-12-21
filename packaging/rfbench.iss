; RF Bench Windows installer (Inno Setup 6).
;   iscc /DAppVersion=0.6.1 /DSourceDir=..\dist\RFBench /DOutputDir=..\ packaging\rfbench.iss
;
; Installs for the current user by default (no admin rights; %LOCALAPPDATA%\Programs\RF Bench),
; so the "sdk" folder stays writable for the vendor DLLs. An administrator can choose
; "all users" (Program Files) in the first page. Installing a newer version updates in place.
; The vendor DLLs copied into "sdk" are kept on updates and on uninstall.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#ifndef SourceDir
  #define SourceDir "..\dist\RFBench"
#endif
#ifndef OutputDir
  #define OutputDir ".."
#endif

[Setup]
AppId={{3B83D355-C327-4279-9259-71C4ECFAD8C6}
AppName=RF Bench
AppVersion={#AppVersion}
AppVerName=RF Bench {#AppVersion}
AppPublisher=RF Bench
AppPublisherURL=https://github.com/2AB5/RFBench
AppSupportURL=https://github.com/2AB5/RFBench/issues
AppUpdatesURL=https://github.com/2AB5/RFBench/releases
DefaultDirName={autopf}\RF Bench
DefaultGroupName=RF Bench
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir={#OutputDir}
OutputBaseFilename=RFBench-{#AppVersion}-win64-setup
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
UninstallDisplayIcon={app}\RFBench.exe
UninstallDisplayName=RF Bench {#AppVersion}
CloseApplications=yes
RestartApplications=no
InfoAfterFile=installer-after.txt
VersionInfoVersion={#AppVersion}
VersionInfoDescription=RF Bench installer

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
; Replace the program files on update; never touch DLLs the user put into "sdk".
Source: "{#SourceDir}\*"; DestDir: "{app}"; Excludes: "sdk\*.dll,sdk\*.so*,sdk\*.dylib"; \
  Flags: ignoreversion recursesubdirs createallsubdirs

[Dirs]
Name: "{app}\sdk"; Flags: uninsneveruninstall

[InstallDelete]
; Program files of the previous version (PyInstaller's folder); sdk is left alone.
Type: filesandordirs; Name: "{app}\_internal"

[Icons]
Name: "{autoprograms}\RF Bench"; Filename: "{app}\RFBench.exe"; WorkingDir: "{app}"
Name: "{autoprograms}\RF Bench SDK folder (vendor DLLs)"; Filename: "{app}\sdk"
Name: "{autodesktop}\RF Bench"; Filename: "{app}\RFBench.exe"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\sdk"; Description: "Open the sdk folder (copy the Signal Hound DLLs here)"; \
  Flags: postinstall shellexec skipifsilent unchecked
Filename: "{app}\RFBench.exe"; Description: "{cm:LaunchProgram,RF Bench}"; Flags: nowait postinstall skipifsilent
