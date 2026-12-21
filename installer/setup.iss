; Inno Setup script. Built by .github/workflows/build.yml after PyInstaller has produced
; dist\jd-installer-bot\ (the bot with Python and every library bundled) and dist\jd-notify.exe.
; Nothing else needs to be installed on the target PC.

#ifndef AppVersion
  #define AppVersion "dev"
#endif

[Setup]
AppId={{B3F1C7A2-6D5E-4A8B-9C10-7E2D4F5A6B13}
AppName=JD Installer Bot
AppVersion={#AppVersion}
AppPublisher=Gruzz
DefaultDirName={autopf}\JD Installer Bot
DefaultGroupName=JD Installer Bot
DisableProgramGroupPage=yes
; (the Start menu folder is still created; this just skips the wizard page asking about it)
PrivilegesRequired=admin
ArchitecturesInstallIn64BitMode=x64
OutputDir=..\installer-out
OutputBaseFilename=JDInstallerBot-Setup-{#AppVersion}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
UninstallDisplayIcon={app}\jd-installer-bot.exe

[Files]
Source: "..\dist\jd-installer-bot\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion
Source: "..\dist\jd-notify.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\README.md"; DestDir: "{app}"; Flags: ignoreversion

[Dirs]
; config.json and bot.log live here so they can be edited without admin rights.
Name: "{commonappdata}\JDInstallerBot"; Permissions: users-modify

[Tasks]
Name: "autostart"; Description: "Start the bot automatically when I sign in (runs as administrator)"
Name: "contextmenu"; Description: "Add ""Install with JD Installer Bot"" to the right-click menu of folders and .exe files"

[Registry]
; Right-click a folder or an .exe > "Install with JD Installer Bot" asks the running bot to post the Run/Pick prompt.
Root: HKLM; Subkey: "Software\Classes\Directory\shell\JDInstallerBot"; ValueType: string; ValueName: ""; ValueData: "Install with JD Installer Bot"; Flags: uninsdeletekey; Tasks: contextmenu
Root: HKLM; Subkey: "Software\Classes\Directory\shell\JDInstallerBot"; ValueType: string; ValueName: "Icon"; ValueData: "{app}\jd-installer-bot.exe"; Tasks: contextmenu
Root: HKLM; Subkey: "Software\Classes\Directory\shell\JDInstallerBot\command"; ValueType: string; ValueName: ""; ValueData: """{app}\jd-notify.exe"" --manual ""%1"""; Tasks: contextmenu
Root: HKLM; Subkey: "Software\Classes\SystemFileAssociations\.exe\shell\JDInstallerBot"; ValueType: string; ValueName: ""; ValueData: "Install with JD Installer Bot"; Flags: uninsdeletekey; Tasks: contextmenu
Root: HKLM; Subkey: "Software\Classes\SystemFileAssociations\.exe\shell\JDInstallerBot"; ValueType: string; ValueName: "Icon"; ValueData: "{app}\jd-installer-bot.exe"; Tasks: contextmenu
Root: HKLM; Subkey: "Software\Classes\SystemFileAssociations\.exe\shell\JDInstallerBot\command"; ValueType: string; ValueName: ""; ValueData: """{app}\jd-notify.exe"" --manual ""%1"""; Tasks: contextmenu

[Icons]
; The exe asks for admin rights itself (UAC prompt), so this works with a normal double-click.
Name: "{group}\JD Installer Bot"; Filename: "{app}\jd-installer-bot.exe"
Name: "{group}\Edit bot settings"; Filename: "notepad.exe"; Parameters: """{commonappdata}\JDInstallerBot\config.json"""
Name: "{group}\View bot log"; Filename: "notepad.exe"; Parameters: """{commonappdata}\JDInstallerBot\bot.log"""
Name: "{group}\JDownloader Event Scripter snippet"; Filename: "notepad.exe"; Parameters: """{app}\jd_event_script.js"""
Name: "{group}\Uninstall JD Installer Bot"; Filename: "{uninstallexe}"

[Run]
Filename: "schtasks.exe"; Parameters: "/Create /TN ""JD Installer Bot"" /TR ""\""{app}\jd-installer-bot.exe\"""" /SC ONLOGON /RL HIGHEST /F"; Flags: runhidden; Tasks: autostart
; runascurrentuser: by default a postinstall program is started as the original, non-elevated user, which
; fails with "requires elevation" because the bot needs admin rights. The installer is already elevated.
Filename: "{app}\jd-installer-bot.exe"; Description: "Start the bot now"; Flags: nowait postinstall skipifsilent runascurrentuser
; Self-updates run this installer silently with /RESTARTBOT=1, and the old bot has been stopped, so start the new one.
Filename: "{app}\jd-installer-bot.exe"; Flags: nowait runascurrentuser; Check: RestartBotRequested

[UninstallRun]
Filename: "schtasks.exe"; Parameters: "/Delete /TN ""JD Installer Bot"" /F"; Flags: runhidden; RunOnceId: "DeleteTask"
Filename: "taskkill.exe"; Parameters: "/F /IM jd-installer-bot.exe"; Flags: runhidden; RunOnceId: "KillBot"

[Code]
var
  CfgPage: TInputQueryWizardPage;

function RestartBotRequested: Boolean;
begin
  Result := ExpandConstant('{param:RESTARTBOT|0}') = '1';
end;

function ConfigPath: String;
begin
  Result := ExpandConstant('{commonappdata}\JDInstallerBot\config.json');
end;

function AllDigits(const S: String): Boolean;
var
  I: Integer;
begin
  Result := Length(S) > 0;
  for I := 1 to Length(S) do
  begin
    if (S[I] < '0') or (S[I] > '9') then
    begin
      Result := False;
      Exit;
    end;
  end;
end;

procedure InitializeWizard;
begin
  CfgPage := CreateInputQueryPage(wpSelectTasks,
    'Discord settings',
    'Use your own Discord bot',
    'Create a bot at https://discord.com/developers/applications and add it to your private server (see the README). ' +
    'With Developer Mode on in Discord, right-click a channel or your own name and choose Copy ID.');
  CfgPage.Add('Bot token:', True);
  CfgPage.Add('Channel ID (where the bot posts):', False);
  CfgPage.Add('Your Discord user ID (the only account allowed to click):', False);
  CfgPage.Add('Folder for the "Install to" button:', False);
  CfgPage.Values[3] := 'C:\Games';
end;

function ShouldSkipPage(PageID: Integer): Boolean;
begin
  // On upgrades keep the existing settings; they can be edited from the Start menu.
  Result := (PageID = CfgPage.ID) and FileExists(ConfigPath);
end;

function NextButtonClick(CurPageID: Integer): Boolean;
begin
  Result := True;
  if CurPageID = CfgPage.ID then
  begin
    if Trim(CfgPage.Values[0]) = '' then
    begin
      MsgBox('Enter the bot token.', mbError, MB_OK);
      Result := False;
    end
    else if not AllDigits(Trim(CfgPage.Values[1])) then
    begin
      MsgBox('The channel ID should be numbers only.', mbError, MB_OK);
      Result := False;
    end
    else if not AllDigits(Trim(CfgPage.Values[2])) then
    begin
      MsgBox('Your user ID should be numbers only.', mbError, MB_OK);
      Result := False;
    end
    else if Trim(CfgPage.Values[3]) = '' then
    begin
      MsgBox('Enter a folder for the "Install to" button.', mbError, MB_OK);
      Result := False;
    end;
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  RC: Integer;
begin
  // Stop a running copy so its files can be replaced on upgrade.
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM jd-installer-bot.exe', '', SW_HIDE, ewWaitUntilTerminated, RC);
  Result := '';
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usPostUninstall then
  begin
    if (not UninstallSilent) and DirExists(ExpandConstant('{commonappdata}\JDInstallerBot')) then
    begin
      if MsgBox('Also delete your saved settings (including the bot token) and the log?',
                mbConfirmation, MB_YESNO) = IDYES then
      begin
        DelTree(ExpandConstant('{commonappdata}\JDInstallerBot'), True, True, True);
      end;
    end;
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Cfg, Root, Js, AppEsc: String;
begin
  if CurStep = ssPostInstall then
  begin
    if (not FileExists(ConfigPath)) and (Trim(CfgPage.Values[0]) <> '') then
    begin
      Root := Trim(CfgPage.Values[3]);
      StringChangeEx(Root, '\', '\\', True);
      Cfg := '{' + #13#10 +
        '  "token": "' + Trim(CfgPage.Values[0]) + '",' + #13#10 +
        '  "channel_id": "' + Trim(CfgPage.Values[1]) + '",' + #13#10 +
        '  "user_ids": ["' + Trim(CfgPage.Values[2]) + '"],' + #13#10 +
        '  "port": 8765,' + #13#10 +
        '  "default_install_root": "' + Root + '"' + #13#10 +
        '}' + #13#10;
      SaveStringToFile(ConfigPath, Cfg, False);
    end;

    // Ready-to-paste JDownloader Event Scripter snippet with this install's path filled in.
    AppEsc := ExpandConstant('{app}');
    StringChangeEx(AppEsc, '\', '\\', True);
    Js := '// JDownloader > Settings > Extensions > Event Scripter. Add this ONE script, then add it a second time' + #13#10 +
      '// (or copy it) so you have one entry per trigger:' + #13#10 +
      '//   1. trigger "Archive Extraction Finished"  (rar/zip/7z downloads: the exe only exists after extraction)' + #13#10 +
      '//   2. trigger "Package Finished"  (optional: downloads that are a plain .exe)' + #13#10 +
      '// The same code works for both triggers.' + #13#10 +
      'var folder = null;' + #13#10 +
      'try { folder = String(archive.getFolder()); } catch (e) {}' + #13#10 +
      'if (!folder) { try { folder = String(package.getDownloadFolder()); } catch (e) {} }' + #13#10 +
      'if (folder) { callAsync(function () {}, "' + AppEsc + '\\jd-notify.exe", folder); }' + #13#10;
    SaveStringToFile(ExpandConstant('{app}\jd_event_script.js'), Js, False);
  end;
end;
