#define RuntimeExe "forge-mcp.exe"

#ifndef StageDir
  #error Canonical Forge MCP stage is required
#endif
#ifndef AppVersion
  #error Forge MCP version is required
#endif
#ifndef OutputDir
  #error Forge MCP output directory is required
#endif

[Setup]
; Same AppId preserves the single product identity across the OrdaX MCP rename.
AppId={{B5845369-1D88-42D2-BD77-D0F73C5DB5AE}
AppName=Forge MCP
AppVersion={#AppVersion}
AppPublisher=ORDAX
DefaultDirName={localappdata}\Programs\Forge MCP
UsePreviousAppDir=no
UsePreviousGroup=no
DefaultGroupName=Forge MCP
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir={#OutputDir}
OutputBaseFilename=Forge-MCP-Setup-{#AppVersion}-x64
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
CloseApplications=no
RestartApplications=no
UninstallDisplayName=Forge MCP
UninstallDisplayIcon={app}\{#RuntimeExe}
VersionInfoVersion={#AppVersion}
VersionInfoCompany=ORDAX
VersionInfoDescription=Forge MCP local stdio Runtime

[Files]
Source: "{#StageDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\Forge MCP - Guia"; Filename: "{sys}\notepad.exe"; Parameters: """{app}\docs\FORGE-MCP.md"""; WorkingDir: "{app}"
Name: "{group}\Forge MCP - Configuracao"; Filename: "{sys}\notepad.exe"; Parameters: """{app}\config\forge-mcp.client.json"""; WorkingDir: "{app}"
Name: "{userdesktop}\Forge MCP"; Filename: "{sys}\notepad.exe"; Parameters: """{app}\docs\FORGE-MCP.md"""; WorkingDir: "{app}"

[Code]
procedure CreateClientConfig();
var
  ConfigPath: String;
  CommandPath: String;
  Content: String;
begin
  ConfigPath := ExpandConstant('{app}\config\forge-mcp.client.json');
  CommandPath := ExpandConstant('{app}\forge-mcp.exe');
  StringChangeEx(CommandPath, '\', '\\', True);
  Content := '{"mcpServers":{"forge-mcp":{"command":"' + CommandPath + '"}}}' + #13#10;
  if not SaveStringToFile(ConfigPath, Content, False) then
    RaiseException('Unable to write the Forge MCP stdio client configuration.');
end;

function RunInstalledSmoke(): Boolean;
var
  Code: Integer;
  PythonExe: String;
  Script: String;
  Launcher: String;
  Params: String;
begin
  PythonExe := ExpandConstant('{app}\runtime\python.exe');
  Script := ExpandConstant('{app}\scripts\mcp_smoke.py');
  Launcher := ExpandConstant('{app}\forge-mcp.exe');
  Params := '-B "' + Script + '" --launcher "' + Launcher + '"';
  Code := -1;
  Result := FileExists(PythonExe) and FileExists(Script) and FileExists(Launcher) and Exec(
    PythonExe, Params, ExpandConstant('{app}'), SW_HIDE, ewWaitUntilTerminated, Code);
  Result := Result and (Code = 0);
  if not Result then Log('FORGE_MCP_INSTALLED_STDIO_SMOKE_FAILED exit=' + IntToStr(Code));
end;

function InitializeSetup(): Boolean;
begin
  Result := GetEnv('ORDAX_RUNTIME_SUPERVISED') <> '1';
  if not Result then
    SuppressibleMsgBox('Feche o atualizador/supervisor antigo e execute o instalador Forge MCP novamente.', mbError, MB_OK, IDOK);
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  // Phase 1 only: install and prove the new stdio server. Keep the old
  // Runtime task and old shortcuts untouched until the separate migration
  // preflight succeeds after the owner has validated this installation.
  if CurStep = ssPostInstall then begin
    CreateClientConfig();
    if not RunInstalledSmoke() then
      RaiseException('Forge MCP installed stdio validation failed. The previous installation, task and shortcuts were not changed.');
  end;
end;

function InitializeUninstall(): Boolean;
begin
  Result := True;
  // No scheduled task or background service belongs to the local stdio MCP.
  // The persistent Runtime state under %LOCALAPPDATA%\OrdaX is never removed.
end;