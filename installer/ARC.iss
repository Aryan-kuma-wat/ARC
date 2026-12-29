; Inno Setup script for ARC. Build dist\ARC with PyInstaller first. See docs\INSTALLER.md.
; Installs for the current user only, so it never asks for administrator rights.

; The same as VERSION in arc.py.
#define AppVersion "0.9.10"

[Setup]
; Never change AppId: Windows uses it to recognize an earlier ARC.
AppId={{6E0B0C0A-5C1B-4F0B-9B53-0D2C3C0A7A41}
AppName=ARC
AppVersion={#AppVersion}
AppVerName=ARC {#AppVersion}
AppPublisher=Aryan Kumawat
AppPublisherURL=https://github.com/Aryan-kuma-wat/ARC
PrivilegesRequired=lowest
DefaultDirName={localappdata}\Programs\ARC
DisableDirPage=yes
DisableProgramGroupPage=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
; The script checks for an open ARC itself. Setup must never close one that may be in the middle of a plan.
CloseApplications=no
UninstallDisplayIcon={app}\ARC.exe
OutputDir=..\dist
OutputBaseFilename=ARC-Setup-{#AppVersion}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern

[Tasks]
Name: hotkey; Description: "Open ARC with Ctrl+Alt+K"

[InstallDelete]
; An update must not leave a module of the old version behind. Only next to an ARC.exe: /DIR= can name any folder.
Type: filesandordirs; Name: "{app}\_internal"; Check: FileExists(ExpandConstant('{app}\ARC.exe'))

[Files]
Source: "..\dist\ARC\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion
Source: "..\LICENSE"; DestDir: "{app}"; DestName: "LICENSE.txt"; Flags: ignoreversion skipifsourcedoesntexist

[Icons]
; Same name and keys as ARC-Hotkey.ps1, so that a computer never has two ARC shortcuts with the same keys.
Name: "{userprograms}\ARC"; Filename: "{app}\ARC.exe"; WorkingDir: "{%USERPROFILE}"; HotKey: "ctrl+alt+k"; Tasks: hotkey
Name: "{userprograms}\ARC"; Filename: "{app}\ARC.exe"; WorkingDir: "{%USERPROFILE}"; Tasks: not hotkey
Name: "{userprograms}\ARC Window"; Filename: "{app}\ARC-Window.exe"; WorkingDir: "{%USERPROFILE}"

[Run]
Filename: "{app}\ARC.exe"; Description: "Open ARC"; WorkingDir: "{%USERPROFILE}"; Flags: postinstall nowait skipifsilent

[Code]
const
  StillOpen = 'ARC is still open. Close it, then try again.';

{ Windows refuses to open a program file for writing while the program runs. }
function IsRunning(Name: String): Boolean;
var
  Stream: TFileStream;
begin
  Result := False;
  if FileExists(ExpandConstant('{app}\') + Name) then
  try
    Stream := TFileStream.Create(ExpandConstant('{app}\') + Name, fmOpenReadWrite or fmShareExclusive);
    Stream.Free;
  except
    Result := True;
  end;
end;

function ArcIsOpen: Boolean;
begin
  Result := IsRunning('ARC.exe') or IsRunning('ARC-Window.exe');
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  if ArcIsOpen then
    Result := StillOpen;
end;

function InitializeUninstall: Boolean;
begin
  Result := not ArcIsOpen;
  if not Result then
    SuppressibleMsgBox(StillOpen, mbError, MB_OK, IDOK);
end;
