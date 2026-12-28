; Instalador por usuário (sem administrador) do Stories Pessoal.
; Compilado por scripts\build_release.ps1:
;   ISCC /DMyAppVersion=v2.3.0 /DMyFileVersion=2.3.0 installer\StoriesPessoal.iss
;
; O app guarda .env, state\, data\ e logs\ ao lado do executável. Por isso a pasta precisa ser
; gravável e nem a atualização nem a desinstalação apagam esses arquivos.

#ifndef MyAppVersion
  #define MyAppVersion "dev"
#endif
#ifndef MyFileVersion
  #define MyFileVersion "0.0.0"
#endif

; Nome, AppId, tarefa e chave podem ser trocados por /D para testar sem tocar na instalação real.
#ifndef MyAppName
  #define MyAppName "Stories Pessoal"
#endif
#ifndef MyAppId
  #define MyAppId "{{6E0B8B0E-3C54-4C0B-9B0B-7C1F5B1E2A73}"
#endif
#ifndef MyOutputName
  #define MyOutputName "StoriesPessoal-Setup-" + MyAppVersion
#endif
#define GuiExe "StoriesPessoal.exe"
#define CliExe "StoriesPessoal-CLI.exe"
#ifndef TaskName
  #define TaskName "InstagramStoriesPessoal"
#endif
#define RunKey "Software\Microsoft\Windows\CurrentVersion\Run"
#ifndef RunValue
  #define RunValue "InstagramStoriesPessoalTray"
#endif

[Setup]
AppId={#MyAppId}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher=playertwo1
AppPublisherURL=https://github.com/playertwo1/instagram-stories-pessoal
AppUpdatesURL=https://github.com/playertwo1/instagram-stories-pessoal/releases
VersionInfoVersion={#MyFileVersion}
DefaultDirName={code:DefaultDir}
DisableDirPage=no
AppendDefaultDirName=no
DirExistsWarning=no
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
CloseApplications=no
RestartApplications=no
OutputDir=..\release_dist
OutputBaseFilename={#MyOutputName}
SetupIconFile=..\stories_app\ui\app_icon.ico
UninstallDisplayIcon={app}\{#GuiExe}
UninstallDisplayName={#MyAppName}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern

[Languages]
Name: "ptbr"; MessagesFile: "compiler:Languages\BrazilianPortuguese.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; Flags: unchecked

[Files]
Source: "..\dist\{#GuiExe}"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\dist\{#CliExe}"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\.env.example"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\docs\OPERACAO_E_FALHAS.md"; DestDir: "{app}\docs"; Flags: ignoreversion
Source: "..\docs\APP_BANDEJA_WINDOWS.md"; DestDir: "{app}\docs"; Flags: ignoreversion
Source: "..\docs\APP_BANDEJA_WINDOWS_V2.md"; DestDir: "{app}\docs"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#GuiExe}"; WorkingDir: "{app}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#GuiExe}"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#GuiExe}"; WorkingDir: "{app}"; Description: "{cm:LaunchProgram,{#MyAppName}}"; Flags: nowait postinstall skipifsilent

[Code]
var
  Installed: Boolean;

{ Se o painel portátil já inicia com o Windows, sugere a mesma pasta para manter os dados. }
function DefaultDir(Param: String): String;
var
  Command: String;
  Last: Integer;
begin
  Result := ExpandConstant('{localappdata}\Programs\StoriesPessoal');
  if RegQueryStringValue(HKCU, '{#RunKey}', '{#RunValue}', Command) then
  begin
    Last := Pos('\{#GuiExe}"', Command);
    if (Last > 2) and (Command[1] = '"') then
    begin
      Command := Copy(Command, 2, Last - 2);
      if FileExists(Command + '\{#GuiExe}') then
        Result := Command;
    end;
  end;
end;

{ Um executável em uso não pode ser aberto para escrita. }
function InUse(const Path: String): Boolean;
var
  Stream: TFileStream;
begin
  Result := False;
  if not FileExists(Path) then
    Exit;
  try
    Stream := TFileStream.Create(Path, fmOpenReadWrite or fmShareExclusive);
    Stream.Free;
  except
    Result := True;
  end;
end;

function AppInUse(const Dir: String): Boolean;
begin
  Result := InUse(Dir + '\{#GuiExe}') or InUse(Dir + '\{#CliExe}');
end;

function WaitUntilFree(const Dir: String; Seconds: Integer): Boolean;
var
  I: Integer;
begin
  for I := 1 to Seconds * 2 do
  begin
    if not AppInUse(Dir) then
    begin
      Result := True;
      Exit;
    end;
    Sleep(500);
  end;
  Result := not AppInUse(Dir);
end;

{ Nunca encerra o app à força: matar um envio no meio deixaria o resultado incerto. }
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Seconds: Integer;
begin
  Result := '';
  if WizardSilent then
    Seconds := 60
  else
    Seconds := 3;
  if not WaitUntilFree(ExpandConstant('{app}'), Seconds) then
    Result := 'O Stories Pessoal ainda está aberto ou publicando. Feche pela bandeja (Sair), ' +
      'espere o envio agendado terminar e execute o instalador de novo.';
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
    Installed := True;
end;

{ Na atualização pelo painel, reabre o app mesmo se a instalação não pôde continuar. }
procedure DeinitializeSetup;
var
  Dir, StateDir, MarkerPath: String;
  Code: Integer;
begin
  if ExpandConstant('{param:RELAUNCH|0}') <> '1' then
    Exit;
  Dir := ExpandConstant('{param:DIR|}');
  if Dir <> '' then
  begin
    StateDir := Dir + '\state';
    MarkerPath := StateDir + '\update_handoff_failed.txt';
    if Installed then
      DeleteFile(MarkerPath)
    else
    begin
      ForceDirectories(StateDir);
      SaveStringToFile(MarkerPath, 'failed', False);
      Log('Atualização não concluída; versão anterior mantida.');
    end;
    if FileExists(Dir + '\{#GuiExe}') and not InUse(Dir + '\{#GuiExe}') then
      if not Exec(Dir + '\{#GuiExe}', '', Dir, SW_SHOWNORMAL, ewNoWait, Code) then
        Log('Falha ao reabrir o painel: ' + SysErrorMessage(Code));
  end;
end;

function InitializeUninstall: Boolean;
begin
  { O Windows pode segurar o executável por alguns segundos depois de o painel fechar. }
  Result := WaitUntilFree(ExpandConstant('{app}'), 10);
  if not Result then
    SuppressibleMsgBox('Feche o Stories Pessoal pela bandeja (Sair) e espere qualquer envio terminar antes de desinstalar.',
      mbError, MB_OK, IDOK);
end;

{ Remove só a inicialização e a tarefa que apontam para esta pasta. Dados pessoais ficam. }
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  AppDir, Command, XmlPath: String;
  Xml: AnsiString;
  Code: Integer;
begin
  if CurUninstallStep <> usUninstall then
    Exit;
  AppDir := Lowercase(ExpandConstant('{app}\'));
  if RegQueryStringValue(HKCU, '{#RunKey}', '{#RunValue}', Command) then
    if Pos(AppDir, Lowercase(Command)) > 0 then
      RegDeleteValue(HKCU, '{#RunKey}', '{#RunValue}');
  XmlPath := ExpandConstant('{%TEMP}\stories-pessoal-task.xml');
  if Exec(ExpandConstant('{cmd}'), '/C schtasks /Query /TN {#TaskName} /XML > "' + XmlPath + '" 2>nul',
    '', SW_HIDE, ewWaitUntilTerminated, Code) and (Code = 0) then
    if LoadStringFromFile(XmlPath, Xml) then
      if Pos(AppDir, Lowercase(String(Xml))) > 0 then
        Exec(ExpandConstant('{sys}\schtasks.exe'), '/Delete /F /TN {#TaskName}', '', SW_HIDE, ewWaitUntilTerminated, Code);
  DeleteFile(XmlPath);
end;
