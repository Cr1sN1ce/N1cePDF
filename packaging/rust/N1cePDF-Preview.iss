; Builds the Rust preview alongside the Python 1.x application.
; Invoked by build-rust-windows.ps1. No automatic launch or file association.
#ifndef AppVersion
  #define AppVersion "2.0.0-alpha.1"
#endif
#ifndef NumericVersion
  #define NumericVersion "2.0.0.0"
#endif
#ifndef StageDir
  #define StageDir "..\..\dist-rust\N1cePDF-2Preview"
#endif
#ifndef ReleaseDir
  #define ReleaseDir "..\..\release-rust"
#endif
#define AppName "N1cePDF 2 Preview"
#define AppExeName "n1cepdf.exe"
#define AppGuid "{{3E983C7B-1C2B-4696-A13F-681990B47E5C}"

[Setup]
AppId={#AppGuid}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=Cr1sN1ce
AppPublisherURL=https://github.com/Cr1sN1ce/N1cePDF
VersionInfoVersion={#NumericVersion}
VersionInfoProductName={#AppName}
VersionInfoDescription=N1cePDF Rust preview installer
VersionInfoCompany=Cr1sN1ce
DefaultDirName={localappdata}\Programs\N1cePDF-2Preview
DefaultGroupName={#AppName}
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
UsePreviousAppDir=yes
DisableDirPage=no
DisableProgramGroupPage=yes
DisableWelcomePage=no
DisableReadyPage=no
WizardStyle=modern
SetupIconFile=..\..\assets\n1cepdf.ico
UninstallDisplayIcon={app}\n1cepdf.ico
UninstallDisplayName={#AppName}
OutputDir={#ReleaseDir}
OutputBaseFilename=N1cePDF-2Preview-Setup-{#AppVersion}-win-x64
Compression=lzma2
SolidCompression=yes
CloseApplications=yes
RestartApplications=no
ChangesAssociations=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"

[Tasks]
Name: "startmenuicon"; Description: "Create a Start Menu shortcut"; GroupDescription: "Shortcuts:"
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"; Flags: unchecked

[Files]
Source: "{#StageDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{userprograms}\{#AppName}"; Filename: "{app}\{#AppExeName}"; IconFilename: "{app}\n1cepdf.ico"; Tasks: startmenuicon; AppUserModelID: "N1cePDF.RustPreview"
Name: "{userdesktop}\{#AppName}"; Filename: "{app}\{#AppExeName}"; IconFilename: "{app}\n1cepdf.ico"; Tasks: desktopicon; AppUserModelID: "N1cePDF.RustPreview"

[Code]
function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  if DirExists(ExpandConstant('{app}\_internal')) then
    Result := 'This folder contains the Python edition of N1cePDF. Choose a separate folder for the Rust preview.';
end;
