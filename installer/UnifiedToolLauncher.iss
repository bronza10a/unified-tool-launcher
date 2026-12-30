; Inno Setup 6 script for Unified Tool Launcher (Hybrid Portable + Installer mode)
; Supports per-user (%LocalAppData%\Programs\UnifiedToolLauncher, no UAC)
; and all-users (Program Files, with UAC) installation via dialog.

#ifndef MyAppName
  #define MyAppName "Unified Tool Launcher"
#endif
#ifndef MyAppVersion
  #define MyAppVersion "2.1.1"
#endif
#ifndef MyAppPublisher
  #define MyAppPublisher "bronza10a"
#endif
#ifndef MyAppURL
  #define MyAppURL "https://github.com/bronza10a/unified-tool-launcher"
#endif
#ifndef MyAppExeName
  #define MyAppExeName "UnifiedToolLauncher.exe"
#endif
#ifndef MySourceExe
  #define MySourceExe "..\dist\UnifiedToolLauncher.exe"
#endif
#ifndef MyOutputDir
  #define MyOutputDir "..\dist"
#endif
#ifndef MyIconFile
  #define MyIconFile "..\assets\app.ico"
#endif

[Setup]
AppId={{8F3B9C1A-4D2E-4A7B-9E12-6C5F8A0D3E11}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} v{#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}
AppUpdatesURL={#MyAppURL}/releases
DefaultDirName={autopf}\UnifiedToolLauncher
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=auto
UsePreviousAppDir=yes
UsePreviousTasks=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir={#MyOutputDir}
OutputBaseFilename=UnifiedToolLauncher_Setup
SetupIconFile={#MyIconFile}
UninstallDisplayIcon={app}\{#MyAppExeName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
CloseApplicationsFilter={#MyAppExeName}
RestartApplications=no
ArchitecturesInstallIn64BitMode=x64compatible
VersionInfoVersion={#MyAppVersion}.0
VersionInfoProductName={#MyAppName}
VersionInfoDescription={#MyAppName} Setup

[Languages]
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[CustomMessages]
russian.TaskStartMenu=Добавить ярлыки в меню «Пуск»
russian.TaskDesktopIcon=Создать ярлык на Рабочем столе
russian.TaskAutostart=Автозапуск с Windows (свёрнуто в трей)
russian.TaskInitDirs=Инициализировать структуру папок (data\, scripts\, backups\, cache\, themes\, logs\)
russian.TaskKeepData=Сохранить пользовательские данные и скрипты при обновлении (рекомендуется)
russian.GroupShortcuts=Ярлыки и запуск:
russian.GroupData=Данные и каталоги:
russian.LaunchApp=Запустить {#MyAppName} после установки
russian.UninstallKeepDataPrompt=Удалить также папку с пользовательскими настройками, темами, профилями и скриптами?%n%nЕсли выбрать «Нет», ваши данные останутся в сохранности для будущей переустановки.

english.TaskStartMenu=Add Start Menu shortcuts
english.TaskDesktopIcon=Create a Desktop shortcut
english.TaskAutostart=Start automatically with Windows (minimized to tray)
english.TaskInitDirs=Initialize folder structure (data\, scripts\, backups\, cache\, themes\, logs\)
english.TaskKeepData=Preserve user data and scripts when updating (recommended)
english.GroupShortcuts=Shortcuts and startup:
english.GroupData=Data and folders:
english.LaunchApp=Launch {#MyAppName} after installation
english.UninstallKeepDataPrompt=Do you also want to delete your user settings, themes, profiles, and scripts folder?%n%nIf you select No, your data will be kept safe for future reinstalls.

[Tasks]
Name: "startmenu"; Description: "{cm:TaskStartMenu}"; GroupDescription: "{cm:GroupShortcuts}"
Name: "desktopicon"; Description: "{cm:TaskDesktopIcon}"; GroupDescription: "{cm:GroupShortcuts}"
Name: "autostart"; Description: "{cm:TaskAutostart}"; GroupDescription: "{cm:GroupShortcuts}"; Flags: unchecked
Name: "initdirs"; Description: "{cm:TaskInitDirs}"; GroupDescription: "{cm:GroupData}"
Name: "keepdata"; Description: "{cm:TaskKeepData}"; GroupDescription: "{cm:GroupData}"

[Files]
; Only the executable binary is replaced during installation/update.
; User data (data\, settings.json, tools.json, themes\, scripts\, backups\) is NEVER overwritten.
Source: "{#MySourceExe}"; DestDir: "{app}"; Flags: ignoreversion

[Dirs]
; Portable data\ next to exe when NOT installing into protected Program Files
Name: "{app}\data"; Tasks: initdirs; Check: IsPortableInstallDir
Name: "{app}\data\scripts"; Tasks: initdirs; Check: IsPortableInstallDir
Name: "{app}\data\backups"; Tasks: initdirs; Check: IsPortableInstallDir
Name: "{app}\data\cache"; Tasks: initdirs; Check: IsPortableInstallDir
Name: "{app}\data\themes"; Tasks: initdirs; Check: IsPortableInstallDir
Name: "{app}\data\logs"; Tasks: initdirs; Check: IsPortableInstallDir
Name: "{app}\data\disk_sweep"; Tasks: initdirs; Check: IsPortableInstallDir
Name: "{app}\data\net_doctor"; Tasks: initdirs; Check: IsPortableInstallDir

; %APPDATA%\UnifiedToolLauncher when installing for all users into Program Files
Name: "{userappdata}\UnifiedToolLauncher"; Tasks: initdirs; Check: not IsPortableInstallDir
Name: "{userappdata}\UnifiedToolLauncher\scripts"; Tasks: initdirs; Check: not IsPortableInstallDir
Name: "{userappdata}\UnifiedToolLauncher\backups"; Tasks: initdirs; Check: not IsPortableInstallDir
Name: "{userappdata}\UnifiedToolLauncher\cache"; Tasks: initdirs; Check: not IsPortableInstallDir
Name: "{userappdata}\UnifiedToolLauncher\themes"; Tasks: initdirs; Check: not IsPortableInstallDir
Name: "{userappdata}\UnifiedToolLauncher\logs"; Tasks: initdirs; Check: not IsPortableInstallDir
Name: "{userappdata}\UnifiedToolLauncher\disk_sweep"; Tasks: initdirs; Check: not IsPortableInstallDir
Name: "{userappdata}\UnifiedToolLauncher\net_doctor"; Tasks: initdirs; Check: not IsPortableInstallDir

; Update staging & logs in %LocalAppData%\UnifiedToolLauncher
Name: "{localappdata}\UnifiedToolLauncher\updates"
Name: "{localappdata}\UnifiedToolLauncher\logs"

[Icons]
Name: "{autoprograms}\{#MyAppName}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: startmenu
Name: "{autoprograms}\{#MyAppName}\Удалить {#MyAppName}"; Filename: "{uninstallexe}"; Tasks: startmenu
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "UnifiedToolLauncher"; ValueData: """{app}\{#MyAppExeName}"" --minimized"; Tasks: autostart; Flags: uninsdeletevalue

[Run]
; Manual interactive install: checked checkbox on finish page
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchApp}"; Flags: nowait postinstall skipifsilent
; Silent auto-update (/SILENT or /VERYSILENT): automatically relaunch updated launcher
Filename: "{app}\{#MyAppExeName}"; Flags: nowait skipifnotsilent

[Code]
function IsUnderDir(const Path, Root: string): Boolean;
var
  P, R: string;
begin
  Result := False;
  if Root = '' then
    Exit;
  P := Lowercase(AddBackslash(ExpandConstant(Path)));
  R := Lowercase(AddBackslash(Root));
  Result := Pos(R, P) = 1;
end;

function IsPortableInstallDir: Boolean;
var
  AppDir: string;
begin
  AppDir := ExpandConstant('{app}');
  Result := (not IsUnderDir(AppDir, GetEnv('ProgramFiles'))) and
            (not IsUnderDir(AppDir, GetEnv('ProgramFiles(x86)'))) and
            (not IsUnderDir(AppDir, GetEnv('ProgramW6432'))) and
            (not IsUnderDir(AppDir, GetEnv('SystemRoot')));
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  PortableDataDir: string;
  AppDataDir: string;
  PromptNeeded: Boolean;
begin
  if CurUninstallStep <> usPostUninstall then
    Exit;

  // Always remove autostart entry created by installer if present
  RegDeleteValue(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Run', 'UnifiedToolLauncher');

  if UninstallSilent then
    Exit;

  PortableDataDir := ExpandConstant('{app}\data');
  AppDataDir := ExpandConstant('{userappdata}\UnifiedToolLauncher');
  PromptNeeded := DirExists(PortableDataDir) or DirExists(AppDataDir);
  if not PromptNeeded then
    Exit;

  // Default button is NO (MB_DEFBUTTON2) so user data is kept safe unless explicitly confirmed
  if MsgBox(CustomMessage('UninstallKeepDataPrompt'), mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
  begin
    if DirExists(PortableDataDir) then
      DelTree(PortableDataDir, True, True, True);
    if DirExists(AppDataDir) then
      DelTree(AppDataDir, True, True, True);
  end;
end;
