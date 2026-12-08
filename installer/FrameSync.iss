; Instalador do Frame Sync (Inno Setup 6)
; Made by @pedrovieirafilm

#define AppName "Frame Sync"
#define AppVersion "1.2.2"
#define AppPublisher "Frame Club - @pedrovieirafilm"
#define AppURL "https://instagram.com/pedrovieirafilm"

[Setup]
AppId={{4CF5A1D6-F624-4CF5-A0E8-3014F33EB301}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#AppPublisher}
AppPublisherURL={#AppURL}
DefaultDirName={autopf}\Frame Sync
DefaultGroupName=Frame Sync
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=..\dist
OutputBaseFilename=FrameSync-Setup-{#AppVersion}
SetupIconFile=..\assets\icon.ico
UninstallDisplayIcon={app}\FrameSync.exe
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
LicenseFile=..\LICENSE

[Languages]
Name: "brazilianportuguese"; MessagesFile: "compiler:Languages\BrazilianPortuguese.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "..\dist\FrameSync\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\Frame Sync"; Filename: "{app}\FrameSync.exe"
Name: "{group}\{cm:UninstallProgram,Frame Sync}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\Frame Sync"; Filename: "{app}\FrameSync.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\FrameSync.exe"; Description: "{cm:LaunchProgram,Frame Sync}"; Flags: nowait postinstall skipifsilent
