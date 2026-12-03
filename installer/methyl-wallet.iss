; Inno Setup script for Methyl Wallet.
; Build: run build.ps1 (or: iscc installer\methyl-wallet.iss after PyInstaller).
; Output: installer\Output\MethylWallet-Setup-<version>.exe
;
; The installer only installs the program. Wallet data (encrypted vault, address
; list) lives in %APPDATA%\Methyl Wallet and is NEVER removed by the uninstaller.

#define AppName "Methyl Wallet"
#ifndef AppVersion
  #define AppVersion "0.7.0"
#endif

[Setup]
AppId={{7D3E2B1C-4F6A-4C8E-9A51-3E0B6D2F9C47}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=The Methyl Wallet authors
AppPublisherURL=https://github.com/etiennebs/methyl-wallet
AppSupportURL=https://github.com/etiennebs/methyl-wallet/issues
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
LicenseFile=..\LICENSE
OutputDir=Output
OutputBaseFilename=MethylWallet-Setup-{#AppVersion}
SetupIconFile=..\assets\icon.ico
UninstallDisplayIcon={app}\Methyl Wallet.exe
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequiredOverridesAllowed=dialog

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "german"; MessagesFile: "compiler:Languages\German.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "..\dist\Methyl Wallet\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\Methyl Wallet.exe"
Name: "{group}\Uninstall {#AppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\Methyl Wallet.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\Methyl Wallet.exe"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent
; in-app update: the wallet starts the installer with /SILENT /RELAUNCH and quits; reopen it afterwards
Filename: "{app}\Methyl Wallet.exe"; Flags: nowait runasoriginaluser; Check: IsRelaunch

[Code]
function IsRelaunch: Boolean;
var
  i: Integer;
begin
  Result := False;
  for i := 1 to ParamCount do
    if CompareText(ParamStr(i), '/RELAUNCH') = 0 then
      Result := True;
end;

[Messages]
english.FinishedLabel=Methyl Wallet is installed.%n%nYour wallet data will be stored in %APPDATA%\Methyl Wallet and is kept if you uninstall. Back up your 24 recovery words on paper.
german.FinishedLabel=Methyl Wallet ist installiert.%n%nDeine Wallet-Daten liegen in %APPDATA%\Methyl Wallet und bleiben bei einer Deinstallation erhalten. Sichere deine 24 Wiederherstellungswörter auf Papier.
