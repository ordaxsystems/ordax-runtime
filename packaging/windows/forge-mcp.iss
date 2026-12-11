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

[Code]
function RunMigration(): Boolean;
var
  Code: Integer;
  Script: String;
  Params: String;
begin
  Script := ExpandConstant('{app}\scripts\migrate-forge-mcp.ps1');
  Params := '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' + Script + '" -NewRoot "' + ExpandConstant('{app}') + '"';
  Code := -1;
  Result := FileExists(Script) and Exec(
    ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'),
    Params, ExpandConstant('{app}'), SW_HIDE, ewWaitUntilTerminated, Code);
  Result := Result and (Code = 0);
  if not Result then Log('FORGE_MCP_MIGRATION_FAILED exit=' + IntToStr(Code));
end;

function InitializeSetup(): Boolean;
begin
  Result := GetEnv('ORDAX_RUNTIME_SUPERVISED') <> '1';
  if not Result then
    SuppressibleMsgBox('Feche o atualizador/supervisor antigo e execute o instalador Forge MCP novamente.', mbError, MB_OK, IDOK);
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
    if not RunMigration() then
      RaiseException('Forge MCP validation or migration failed. The previous installation was preserved; inspect the setup log and migration receipt.');
end;

function InitializeUninstall(): Boolean;
begin
  Result := True;
  // No scheduled task or background service belongs to the local stdio MCP.
  // The persistent Runtime state under %LOCALAPPDATA%\OrdaX is never removed.
end;