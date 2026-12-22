; Один пользователь Windows. Конфигурация, ключи и чаты лежат вне каталога приложения.
#ifndef SmokeRoot
  #define Base "{localappdata}\Programs\studio-agent"
  #define AgentData "{localappdata}\studio-agent"
  #define MutexName "Local\StudioAgent"
  #define RunKey "Software\Microsoft\Windows\CurrentVersion\Run"
#else
  #define Base SmokeRoot + "\Programs\studio-agent"
  #define AgentData SmokeRoot + "\studio-agent"
  #define MutexName "Local\StudioAgentTest-" + SmokeId
  #define RunKey "Software\StudioAgentSetupTest." + SmokeId + "\Run"
#endif

[Setup]
AppId=Studio.Agent{#AppSuffix}
AppName=Studio Agent
AppVersion={#Version}
VersionInfoVersion={#Version}.0
VersionInfoDescription=Studio Agent
DefaultDirName={#Base}\desktop
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
UsePreviousAppDir=no
DisableDirPage=yes
DisableProgramGroupPage=yes
DisableWelcomePage=no
WizardStyle=modern
SetupIconFile={#SourceRoot}\studio_agent\studio-agent.ico
UninstallDisplayIcon={app}\Studio Agent.exe
CloseApplications=no
RestartApplications=no
SetupMutex={#MutexName}-Setup
OutputBaseFilename=studio-agent-setup
Compression=lzma2/fast
SolidCompression=yes
#ifdef SmokeRoot
CreateUninstallRegKey=no
#endif

[Languages]
Name: "ru"; MessagesFile: "compiler:Languages\Russian.isl"
Name: "en"; MessagesFile: "compiler:Default.isl"

[CustomMessages]
ru.Ready=Мост подключит этот компьютер к Studio. В установщик входит локальная сборка Antigravity CLI. Для входа в Google откройте вкладку «Агенты» в окне моста.%n%nЕсли мост уже работает, дождитесь завершения заданий и выберите «Выход» в меню значка. Настройки, PIN и привязка компьютера сохранятся.
en.Ready=Connect this computer to Studio. This installer includes a local build of Antigravity CLI. Sign in with Google on the Agents tab in Studio Agent.%n%nIf Studio Agent is running, wait for active jobs to finish and exit from the tray. Your settings, PIN and device registration will be preserved.
ru.Open=Открыть Studio Agent
en.Open=Open Studio Agent
ru.CheckFailed=Не удалось запустить компоненты Studio Agent. Установка будет отменена.
en.CheckFailed=Studio Agent could not start its components. Setup will roll back.
ru.Busy=Дождитесь завершения заданий и выйдите из Studio Agent через меню значка в трее.
en.Busy=Wait for active jobs to finish and exit Studio Agent from the system tray.

[Files]
; pip записывает в консольные обёртки и direct_url.json локальный путь машины сборки.
Source: "{#SourceRoot}\*"; DestDir: "{app}"; Excludes: "\Studio Agent.exe,\antigravity-cli\*,\.venv\Scripts\Scripts\*,direct_url.json,*.pyc"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#SourceRoot}\antigravity-cli\agy.exe"; DestDir: "{#AgentData}\antigravity-cli"; Flags: ignoreversion
Source: "{#SourceRoot}\Studio Agent.exe"; DestDir: "{app}"; Flags: ignoreversion; AfterInstall: CheckBridge

[Icons]
#ifndef SmokeRoot
Name: "{userprograms}\Studio Agent"; Filename: "{app}\Studio Agent.exe"; WorkingDir: "{app}"; AppUserModelID: Studio.Agent
#else
Name: "{#SmokeRoot}\Programs\Studio Agent"; Filename: "{app}\Studio Agent.exe"; WorkingDir: "{app}"; AppUserModelID: Studio.Agent.Test
#endif

[Run]
#ifndef SmokeRoot
Filename: "{app}\Studio Agent.exe"; Description: "{cm:Open}"; Flags: nowait postinstall skipifsilent
#endif

[Code]
var
  Guard: THandle;

function CreateMutexW(Attributes: Integer; Owner: Boolean; Name: String): THandle;
  external 'CreateMutexW@kernel32.dll stdcall';
function CloseHandle(Handle: THandle): Boolean;
  external 'CloseHandle@kernel32.dll stdcall';

procedure InitializeWizard;
begin
  WizardForm.WelcomeLabel2.Caption := CustomMessage('Ready');
end;

function AcquireGuard: Boolean;
begin
  if Guard <> 0 then begin Result := True; exit; end;
  Guard := CreateMutexW(0, False, '{#MutexName}');
  Result := (Guard <> 0) and (DLLGetLastError <> 183);
  if not Result and (Guard <> 0) then begin
    CloseHandle(Guard);
    Guard := 0;
  end;
end;

procedure ReleaseGuard;
begin
  if Guard <> 0 then CloseHandle(Guard);
  Guard := 0;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  if not AcquireGuard then Result := CustomMessage('Busy');
end;

procedure CheckBridge;
var
  Code: Integer;
begin
  if not Exec(ExpandConstant('{app}\.venv\Scripts\python.exe'),
    '-I -B -c "import sys; sys.path.insert(0, ''.''); import studio_agent.app, tkinter, claude_agent_sdk; from studio_agent.native import core; from studio_agent import antigravity_cli; from pathlib import Path; assert core.VERSION == ''{#Version}''; assert antigravity_cli.find(Path(sys.argv[1]))" "' + ExpandConstant('{#AgentData}') + '"',
    ExpandConstant('{app}'), SW_HIDE, ewWaitUntilTerminated, Code) or (Code <> 0) then
    RaiseException(CustomMessage('CheckFailed'));
  if not Exec(ExpandConstant('{app}\Studio Agent.exe'), '--probe', ExpandConstant('{app}'),
    SW_HIDE, ewWaitUntilTerminated, Code) or (Code <> 0) then RaiseException(CustomMessage('CheckFailed'));
end;

function OwnStartup(Value: String): Boolean;
var
  Dir, Base, Parent, Releases: String;
begin
  Result := False;
  if Copy(Value, 1, 1) <> '"' then exit;
  Delete(Value, 1, 1);
  if Pos('"', Value) = 0 then exit;
  Dir := ExtractFileDir(Copy(Value, 1, Pos('"', Value)-1));
  if CompareText(ExtractFileName(Dir), 'Scripts') = 0 then Dir := ExtractFileDir(ExtractFileDir(Dir));
  Base := ExpandConstant('{#Base}');
  Parent := ExtractFileDir(Dir);
  Releases := Base + '\releases';
  if (CompareText(Dir, Base) <> 0) and (CompareText(Dir, ExpandConstant('{app}')) <> 0)
     and ((CompareText(Parent, Releases) <> 0) or (Pos('release-', ExtractFileName(Dir)) <> 1)) then exit;
  Result := (CompareText(Value, Dir + '\Studio Agent.exe"') = 0) or
            (CompareText(Value, Dir + '\.venv\Scripts\pythonw.exe" "' + Dir + '\studio_agent.pyw"') = 0);
end;

procedure CurStepChanged(Step: TSetupStep);
var
  Value: String;
begin
  if Step = ssPostInstall then begin
    if RegQueryStringValue(HKCU, '{#RunKey}', 'StudioAgent', Value) and OwnStartup(Value) then
      RegWriteStringValue(HKCU, '{#RunKey}', 'StudioAgent', ExpandConstant('"{app}\Studio Agent.exe"'));
    ReleaseGuard;
  end;
end;

procedure DeinitializeSetup;
begin
  ReleaseGuard;
end;

function InitializeUninstall: Boolean;
begin
  Result := AcquireGuard;
  if not Result then SuppressibleMsgBox(CustomMessage('Busy'), mbError, MB_OK, IDOK);
end;

procedure CurUninstallStepChanged(Step: TUninstallStep);
var
  Value: String;
begin
  if Step = usUninstall then begin
    if RegQueryStringValue(HKCU, '{#RunKey}', 'StudioAgent', Value) and OwnStartup(Value) then begin
      if not RegDeleteValue(HKCU, '{#RunKey}', 'StudioAgent') then Log('Startup removal failed');
    end;
  end;
end;

procedure DeinitializeUninstall;
begin
  ReleaseGuard;
end;
