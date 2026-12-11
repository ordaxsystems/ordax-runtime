[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][string]$NewRoot,
    [string]$OldRoot = (Join-Path $env:LOCALAPPDATA 'Programs\OrdaX MCP'),
    [switch]$PreflightOnly
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$NewRoot = [IO.Path]::GetFullPath($NewRoot).TrimEnd('\')
$OldRoot = [IO.Path]::GetFullPath($OldRoot).TrimEnd('\')
$stateRoot = Join-Path $env:LOCALAPPDATA 'OrdaX'
$updatesRoot = Join-Path $stateRoot 'updates\mcp'
$taskName = 'OrdaX MCP'
$upgradeTaskName = 'OrdaX MCP Verified Upgrade'
$shell = New-Object -ComObject WScript.Shell

function Read-Json([string]$Path) {
    return ([IO.File]::ReadAllText($Path, [Text.Encoding]::UTF8) | ConvertFrom-Json -ErrorAction Stop)
}
function Get-Sha256([string]$Path) {
    $sha = [Security.Cryptography.SHA256]::Create()
    try {
        $stream = [IO.File]::Open($Path,[IO.FileMode]::Open,[IO.FileAccess]::Read,[IO.FileShare]::Read)
        try { return [BitConverter]::ToString($sha.ComputeHash($stream)).Replace('-','').ToLowerInvariant() }
        finally { $stream.Dispose() }
    } finally { $sha.Dispose() }
}
function Get-StableStateSnapshot {
    $items = [ordered]@{}
    $fixed = @(
        (Join-Path $stateRoot 'DevAgent\agent-settings.json'),
        (Join-Path $stateRoot 'DevAgent\device-token.cloudflare-v3.txt')
    )
    foreach ($file in $fixed) {
        if (Test-Path -LiteralPath $file -PathType Leaf) {
            $items[[IO.Path]::GetFullPath($file)] = Get-Sha256 $file
        }
    }
    foreach ($base in @((Join-Path $stateRoot 'worker-generations'),
                        (Join-Path $stateRoot 'DevAgent\device-processes'),
                        (Join-Path $stateRoot 'DevAgent\processes'))) {
        if (!(Test-Path -LiteralPath $base -PathType Container)) { continue }
        foreach ($file in Get-ChildItem -LiteralPath $base -File -Recurse -Force -ErrorAction Stop) {
            if (($file.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { throw "State snapshot encountered a reparse point: $($file.FullName)" }
            $items[[IO.Path]::GetFullPath($file.FullName)] = Get-Sha256 $file.FullName
        }
    }
    return $items
}
function Get-TaskXml([string]$Name) {
    $lines = & (Join-Path $env:SystemRoot 'System32\schtasks.exe') /Query /TN ('\' + $Name) /XML 2>$null
    if ($LASTEXITCODE -ne 0) { return $null }
    return ($lines -join "`n")
}
function Get-Task([string]$Name) {
    try { return Get-ScheduledTask -TaskName $Name -ErrorAction Stop }
    catch {
        if ($_.FullyQualifiedErrorId -like 'NoMatchingCimInstance,*' -or $_.Exception.Message -match '(?i)cannot find|not found|could not find') { return $null }
        throw
    }
}
function Assert-OldTaskOwnership($Task) {
    if ($null -eq $Task) { return }
    $actions = @($Task.Actions)
    $expectedScript = Join-Path $OldRoot 'ordax-mcp-lifecycle.ps1'
    if ($actions.Count -ne 1 -or
        [IO.Path]::GetFullPath([string]$actions[0].Execute) -ine (Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe') -or
        [string]$actions[0].Arguments -notlike ('*-File "' + $expectedScript + '" -Operation Launch*')) {
        throw 'The OrdaX MCP scheduled task is not the expected legacy supervisor; refusing to alter it.'
    }
}
function Assert-UpgradeTaskCommitted($Task, $OldManifest) {
    if ($null -eq $Task) { return $null }
    if ([string]$Task.State -eq 'Running') { throw 'The legacy verified-upgrade task is still running.' }
    $actions = @($Task.Actions)
    if ($actions.Count -ne 1 -or
        [IO.Path]::GetFullPath([string]$actions[0].Execute) -ine (Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe')) {
        throw 'Unexpected legacy upgrade task action.'
    }
    $arguments = [string]$actions[0].Arguments
    $match = [regex]::Match($arguments, '(?i)updates\\mcp\\([0-9a-f]{32})\\apply\.ps1')
    if (!$match.Success -or $arguments -notmatch '-Operation ApplyUpgrade' -or $arguments -notmatch ('-TransactionId ' + $match.Groups[1].Value)) {
        throw 'Legacy verified-upgrade task does not point to a canonical transaction.'
    }
    $transaction = $match.Groups[1].Value.ToLowerInvariant()
    $journalPath = Join-Path (Join-Path $updatesRoot $transaction) 'journal.json'
    if (!(Test-Path -LiteralPath $journalPath -PathType Leaf)) { throw 'Legacy upgrade task journal is missing.' }
    $journal = Read-Json $journalPath
    if ($journal.phase -cne 'committed' -or $journal.transactionId -cne $transaction -or
        $journal.targetCommit -cne $OldManifest.runtime_source_commit) {
        throw 'Legacy upgrade task does not reference the currently committed installed Runtime.'
    }
    return $transaction
}
function Assert-JournalsQuiescent {
    $recovery = @()
    if (!(Test-Path -LiteralPath $updatesRoot -PathType Container)) { return $recovery }
    $known = @('ordax.mcp-upgrade/1','ordax.mcp-dev-upgrade/2','ordax.mcp-dev-upgrade/3','ordax.mcp-dev-upgrade/4')
    foreach ($directory in Get-ChildItem -LiteralPath $updatesRoot -Directory -ErrorAction Stop) {
        $journalPath = Join-Path $directory.FullName 'journal.json'
        if (!(Test-Path -LiteralPath $journalPath -PathType Leaf)) { continue }
        $journal = Read-Json $journalPath
        if ($journal.schema -notin $known -or $journal.phase -notin @('committed','recovery-required','failed','rolled-back','staged','applying')) {
            throw "Unknown or malformed legacy update journal: $($directory.Name)"
        }
        if ($journal.phase -in @('staged','applying')) {
            throw "An active legacy update transaction blocks migration: $($directory.Name) ($($journal.phase))"
        }
        if ($journal.phase -eq 'recovery-required') {
            $recovery += [pscustomobject]@{
                transactionId=$directory.Name; schema=$journal.schema;
                targetCommit=[string]$journal.targetCommit; phase=[string]$journal.phase
            }
        }
    }
    return $recovery
}
function Invoke-Quiesce([switch]$Preflight) {
    $script = Join-Path $OldRoot 'ordax-upgrade-quiesce.ps1'
    if (!(Test-Path -LiteralPath $script -PathType Leaf)) { throw 'The installed legacy quiesce controller is missing.' }
    $args = @('-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass','-File',$script,
              '-InstallRoot',$OldRoot,'-TimeoutSeconds','45','-PreserveVerifiedWorkers')
    if ($Preflight) { $args += '-PreflightOnly' }
    & (Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe') @args
    if ($LASTEXITCODE -ne 0) { throw "Legacy Runtime quiesce failed (exit=$LASTEXITCODE)." }
}
function New-ForgeShortcuts {
    $programs = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Forge MCP'
    New-Item -ItemType Directory -Force -Path $programs | Out-Null
    $desktop = Join-Path $env:USERPROFILE 'Desktop'
    $notepad = Join-Path $env:SystemRoot 'System32\notepad.exe'
    $guide = Join-Path $NewRoot 'docs\FORGE-MCP.md'
    $client = Join-Path $NewRoot 'config\forge-mcp.client.json'
    foreach ($spec in @(
        @{Path=(Join-Path $programs 'Forge MCP - Guia.lnk');Target=$notepad;Args=('"' + $guide + '"')},
        @{Path=(Join-Path $programs 'Forge MCP - Configuracao.lnk');Target=$notepad;Args=('"' + $client + '"')},
        @{Path=(Join-Path $desktop 'Forge MCP.lnk');Target=$notepad;Args=('"' + $guide + '"')})) {
        $shortcut = $shell.CreateShortcut($spec.Path)
        $shortcut.TargetPath = $spec.Target
        $shortcut.Arguments = $spec.Args
        $shortcut.WorkingDirectory = $NewRoot
        $shortcut.Description = 'Forge MCP - servidor local stdio sem login'
        $shortcut.Save()
    }
}
function Remove-VerifiedForgeShortcuts {
    $paths = @(
        (Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Forge MCP\Forge MCP - Guia.lnk'),
        (Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Forge MCP\Forge MCP - Configuracao.lnk'),
        (Join-Path $env:USERPROFILE 'Desktop\Forge MCP.lnk')
    )
    $notepad = [IO.Path]::GetFullPath((Join-Path $env:SystemRoot 'System32\notepad.exe'))
    foreach ($path in $paths) {
        if (!(Test-Path -LiteralPath $path -PathType Leaf)) { continue }
        $shortcut = $shell.CreateShortcut($path)
        $target = [IO.Path]::GetFullPath([string]$shortcut.TargetPath)
        $arguments = [string]$shortcut.Arguments
        if ($target -ieq $notepad -and
            ($arguments.IndexOf($NewRoot,[StringComparison]::OrdinalIgnoreCase) -ge 0)) {
            Remove-Item -LiteralPath $path -Force
        }
    }
    $group = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Forge MCP'
    if ((Test-Path -LiteralPath $group -PathType Container) -and
        (@(Get-ChildItem -LiteralPath $group -Force).Count -eq 0)) {
        Remove-Item -LiteralPath $group -Force
    }
}
function Backup-LegacyShortcuts([string]$BackupRoot) {
    New-Item -ItemType Directory -Force -Path $BackupRoot | Out-Null
    $paths = @(
        (Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\OrdaX MCP\Iniciar ou reativar OrdaX MCP.lnk'),
        (Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\OrdaX MCP\OrdaX MCP.lnk'),
        (Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\OrdaX MCP\Forge MCP - Guia.lnk'),
        (Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\OrdaX MCP\Forge MCP - Configuracao.lnk'),
        (Join-Path $env:USERPROFILE 'Desktop\OrdaX MCP.lnk')
    )
    $notepad = [IO.Path]::GetFullPath((Join-Path $env:SystemRoot 'System32\notepad.exe'))
    foreach ($path in $paths) {
        if (!(Test-Path -LiteralPath $path -PathType Leaf)) { continue }
        $shortcut = $shell.CreateShortcut($path)
        $target = [IO.Path]::GetFullPath([string]$shortcut.TargetPath)
        $arguments = [string]$shortcut.Arguments
        $legacyOwned = $target.StartsWith($OldRoot + '\',[StringComparison]::OrdinalIgnoreCase)
        $misplacedForgeOwned = $target -ieq $notepad -and
            $arguments.IndexOf($NewRoot,[StringComparison]::OrdinalIgnoreCase) -ge 0
        if (!$legacyOwned -and !$misplacedForgeOwned) {
            throw "Shortcut target is not owned by either verified installation: $path"
        }
        $programsRoot = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs'
        $relative = if ($path.StartsWith($programsRoot,[StringComparison]::OrdinalIgnoreCase)) {
            'StartMenu\' + $path.Substring($programsRoot.Length).TrimStart('\')
        } else {
            'Desktop\' + [IO.Path]::GetFileName($path)
        }
        $backup = Join-Path $BackupRoot $relative
        New-Item -ItemType Directory -Force -Path (Split-Path $backup -Parent) | Out-Null
        Copy-Item -LiteralPath $path -Destination $backup -Force
    }
    $historicalForge = Join-Path $env:USERPROFILE 'Desktop\OrdaX Forge.lnk'
    if (Test-Path -LiteralPath $historicalForge -PathType Leaf) {
        $shortcut = $shell.CreateShortcut($historicalForge)
        $target = [string]$shortcut.TargetPath
        $arguments = [string]$shortcut.Arguments
        if ($target -ieq (Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe') -and
            $arguments -like '*\GitHub\forge\apps\forge\product\scripts\open-forge-ui.ps1*') {
            Copy-Item -LiteralPath $historicalForge -Destination (Join-Path $BackupRoot 'Desktop\OrdaX Forge.lnk') -Force
        }
    }
}
function Restore-LegacyShortcuts([string]$BackupRoot) {
    $desktopBackup = Join-Path $BackupRoot 'Desktop'
    if (Test-Path $desktopBackup) {
        New-Item -ItemType Directory -Force -Path (Join-Path $env:USERPROFILE 'Desktop') | Out-Null
        Copy-Item -Path (Join-Path $desktopBackup '*') -Destination (Join-Path $env:USERPROFILE 'Desktop') -Force -Recurse
    }
    $startBackup = Join-Path $BackupRoot 'StartMenu'
    if (Test-Path $startBackup) {
        $destination = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs'
        New-Item -ItemType Directory -Force -Path $destination | Out-Null
        Copy-Item -Path (Join-Path $startBackup '*') -Destination $destination -Force -Recurse
    }
}
function Remove-VerifiedLegacyShortcuts {
    $paths = @(
        (Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\OrdaX MCP\Iniciar ou reativar OrdaX MCP.lnk'),
        (Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\OrdaX MCP\OrdaX MCP.lnk'),
        (Join-Path $env:USERPROFILE 'Desktop\OrdaX MCP.lnk')
    )
    foreach ($path in $paths) {
        if (!(Test-Path -LiteralPath $path -PathType Leaf)) { continue }
        $shortcut = $shell.CreateShortcut($path)
        $target = [IO.Path]::GetFullPath([string]$shortcut.TargetPath)
        if ($target.StartsWith($OldRoot + '\',[StringComparison]::OrdinalIgnoreCase)) {
            Remove-Item -LiteralPath $path -Force
        } else { throw "Legacy shortcut target is not owned by the old installation: $path" }
    }
    $misplacedForge = @(
        (Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\OrdaX MCP\Forge MCP - Guia.lnk'),
        (Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\OrdaX MCP\Forge MCP - Configuracao.lnk')
    )
    $notepad = [IO.Path]::GetFullPath((Join-Path $env:SystemRoot 'System32\notepad.exe'))
    foreach ($path in $misplacedForge) {
        if (!(Test-Path -LiteralPath $path -PathType Leaf)) { continue }
        $shortcut = $shell.CreateShortcut($path)
        $target = [IO.Path]::GetFullPath([string]$shortcut.TargetPath)
        $arguments = [string]$shortcut.Arguments
        if ($target -ieq $notepad -and
            $arguments.IndexOf($NewRoot,[StringComparison]::OrdinalIgnoreCase) -ge 0) {
            Remove-Item -LiteralPath $path -Force
        } else { throw "Misplaced Forge shortcut is not owned by the new installation: $path" }
    }
    $oldGroup = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\OrdaX MCP'
    if (Test-Path -LiteralPath $oldGroup -PathType Container) {
        if (@(Get-ChildItem -LiteralPath $oldGroup -Force).Count -eq 0) { Remove-Item -LiteralPath $oldGroup -Force }
    }
    $historicalForge = Join-Path $env:USERPROFILE 'Desktop\OrdaX Forge.lnk'
    if (Test-Path -LiteralPath $historicalForge -PathType Leaf) {
        $shortcut = $shell.CreateShortcut($historicalForge)
        $target = [string]$shortcut.TargetPath
        $arguments = [string]$shortcut.Arguments
        if ($target -ieq (Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe') -and
            $arguments -like '*\GitHub\forge\apps\forge\product\scripts\open-forge-ui.ps1*') {
            Remove-Item -LiteralPath $historicalForge -Force
        }
    }
}

# Validate the newly installed local-only product before touching the old task.
$manifestPath = Join-Path $NewRoot 'product-manifest.json'
if (!(Test-Path -LiteralPath $manifestPath -PathType Leaf)) { throw 'Forge MCP install manifest is missing.' }
$newManifest = Read-Json $manifestPath
if ($newManifest.schema -cne 'forge.mcp-windows/1' -or $newManifest.product -cne 'Forge MCP' -or
    $newManifest.transport -cne 'stdio' -or $newManifest.authentication -cne 'none' -or
    $newManifest.account_authority -cne 'none' -or $null -ne $newManifest.remote_endpoint -or
    $newManifest.scheduled_task -ne $false -or $newManifest.entrypoint -cne 'forge-mcp.exe') {
    throw 'Forge MCP manifest is not local-only or contains a remote authority.'
}
$launcher = Join-Path $NewRoot 'forge-mcp.exe'
$python = Join-Path $NewRoot 'runtime\python.exe'
$smoke = Join-Path $NewRoot 'scripts\mcp_smoke.py'
foreach ($file in @($launcher,$python,$smoke,(Join-Path $NewRoot 'docs\FORGE-MCP.md'))) {
    if (!(Test-Path -LiteralPath $file -PathType Leaf)) { throw "Forge MCP installation is incomplete: $file" }
}
$site = Join-Path $NewRoot 'runtime\Lib\site-packages'
foreach ($legacy in @('ordax_device_agent','ordax_studio')) {
    if (Test-Path -LiteralPath (Join-Path $site $legacy)) { throw "Legacy product package remains in Forge MCP installation: $legacy" }
}
foreach ($legacy in @('main.py','product_mcp_server.py','product_mcp.py','owner_device_connect_gui.py','owner_grants_cli.py')) {
    if (Test-Path -LiteralPath (Join-Path $site (Join-Path 'ordax_dev_agent' $legacy))) { throw "Legacy remote/auth module remains in Forge MCP installation: $legacy" }
}
& $python -B $smoke --launcher $launcher
if ($LASTEXITCODE -ne 0) { throw "Installed Forge MCP stdio smoke test failed (exit=$LASTEXITCODE)." }

$clientConfig = [ordered]@{mcpServers=[ordered]@{'forge-mcp'=[ordered]@{command=$launcher}}}
$clientPath = Join-Path $NewRoot 'config\forge-mcp.client.json'
$clientConfig | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $clientPath -Encoding UTF8
$parsedClient = Read-Json $clientPath
if ($parsedClient.mcpServers.'forge-mcp'.command -cne $launcher) { throw 'Installed Forge MCP client configuration failed verification.' }

$oldManifest = $null
$oldManifestHash = $null
$oldTaskXml = $null
$oldTaskHash = $null
$upgradeTransaction = $null
$recoveryJournals = @()
$oldTask = $null
$upgradeTask = $null
$oldTaskWasDisabled = $false
$oldTaskWasDeleted = $false
$upgradeTaskWasDeleted = $false
$taskXmlBackup = $null
$legacyShortcutBackup = $null
$migrationId = [guid]::NewGuid().ToString('N')
$migrationRoot = Join-Path $stateRoot ("migrations\forge-mcp\" + $migrationId)
New-Item -ItemType Directory -Force -Path $migrationRoot | Out-Null
$stateBefore = Get-StableStateSnapshot
try {
    if (Test-Path -LiteralPath $OldRoot -PathType Container) {
        $oldManifestPath = Join-Path $OldRoot 'product-manifest.json'
        if (!(Test-Path -LiteralPath $oldManifestPath -PathType Leaf)) { throw 'Legacy OrdaX MCP manifest is missing.' }
        $oldManifest = Read-Json $oldManifestPath
        $oldManifestHash = Get-Sha256 $oldManifestPath
        if ($oldManifest.product -cne 'OrdaX MCP' -or $oldManifest.account_authority -cne 'ordax-platform' -or
            $oldManifest.control_plane_provenance.endpoint -cne 'https://mcp.ordax.com.br/mcp') {
            throw 'Installed legacy product provenance differs from the expected authenticated OrdaX MCP.'
        }
        $oldTask = Get-Task $taskName
        Assert-OldTaskOwnership $oldTask
        $oldTaskXml = Get-TaskXml $taskName
        if ($oldTask -and !$oldTaskXml) { throw 'Cannot export the legacy OrdaX MCP task for rollback.' }
        if ($oldTaskXml) {
            $taskXmlBackup = Join-Path $migrationRoot 'legacy-task.xml'
            [IO.File]::WriteAllText($taskXmlBackup,$oldTaskXml,[Text.Encoding]::UTF8)
            $oldTaskHash = Get-Sha256 $taskXmlBackup
        }
        $upgradeTask = Get-Task $upgradeTaskName
        $upgradeTransaction = Assert-UpgradeTaskCommitted $upgradeTask $oldManifest
        $recoveryJournals = @(Assert-JournalsQuiescent)
        Invoke-Quiesce -Preflight
    }
    if ($PreflightOnly) {
        Remove-Item -LiteralPath $migrationRoot -Recurse -Force -ErrorAction SilentlyContinue
        Write-Output 'FORGE_MCP_MIGRATION_PREFLIGHT=PASS'
        Write-Output "FORGE_MCP_LEGACY_TASK_PRESENT=$([bool]$oldTask)"
        Write-Output "FORGE_MCP_COMMITTED_UPGRADE_TRANSACTION=$upgradeTransaction"
        Write-Output "FORGE_MCP_RECOVERY_REQUIRED_JOURNALS=$($recoveryJournals.Count)"
        return
    }

    $oldManifestVersion = $null
    $oldManifestRuntimeCommit = $null
    $oldAccountAuthority = $null
    $oldRemoteEndpoint = $null
    if ($null -ne $oldManifest) {
        $oldManifestVersion = [string]$oldManifest.version
        $oldManifestRuntimeCommit = [string]$oldManifest.runtime_source_commit
        $oldAccountAuthority = [string]$oldManifest.account_authority
        $oldRemoteEndpoint = [string]$oldManifest.control_plane_provenance.endpoint
    }
    $legacyShortcutBackup = Join-Path $migrationRoot 'legacy-shortcuts'
    $migrationRecord = [ordered]@{
        schema='forge.mcp-install-migration/1'; migrationId=$migrationId; phase='applying';
        createdAtUtc=[DateTime]::UtcNow.ToString('o'); oldProduct='OrdaX MCP'; newProduct='Forge MCP';
        oldManifestSha256=$oldManifestHash; oldManifestVersion=$oldManifestVersion;
        oldManifestRuntimeCommit=$oldManifestRuntimeCommit;
        oldAccountAuthority=$oldAccountAuthority;
        oldRemoteEndpoint=$oldRemoteEndpoint;
        oldTaskXmlSha256=$oldTaskHash;
        committedUpgradeTransaction=$upgradeTransaction; preservedRecoveryRequiredJournals=$recoveryJournals;
        stateRoot=$stateRoot; stateBefore=$stateBefore; newManifestSha256=(Get-Sha256 $manifestPath);
        localStdioSmoke='passed'; authentication='none'; remoteEndpoint=$null;
        scheduledTaskReplacement='none: stdio is launched by the MCP host, not Task Scheduler';
        oldInstallRootRetained=$OldRoot; oldInstallMoved=$false;
        legacyShortcutBackup=$legacyShortcutBackup
    }
    $receiptPath = Join-Path $migrationRoot 'migration.json'
    $migrationRecord | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $receiptPath -Encoding UTF8

    Backup-LegacyShortcuts $legacyShortcutBackup
    if ($oldTask) {
        Disable-ScheduledTask -TaskName $taskName -ErrorAction Stop | Out-Null
        $oldTaskWasDisabled = $true
        try { Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue } catch {}
    }
    if (Test-Path -LiteralPath $OldRoot -PathType Container) {
        Invoke-Quiesce
        $remaining = @(Get-Process -Name 'ORDAX Runtime' -ErrorAction SilentlyContinue | Where-Object {
            try { [IO.Path]::GetFullPath([string]$_.Path).StartsWith($OldRoot + '\',[StringComparison]::OrdinalIgnoreCase) } catch { $false }
        })
        if ($remaining.Count -gt 0) { throw 'Legacy Runtime process is still active after verified quiesce.' }
        if ($oldTask) {
            Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction Stop
            $oldTaskWasDeleted = $true
        }
    }
    if ($upgradeTask) {
        if ([string]$upgradeTask.State -eq 'Running') { throw 'Legacy upgrade task became active during migration.' }
        Unregister-ScheduledTask -TaskName $upgradeTaskName -Confirm:$false -ErrorAction Stop
        $upgradeTaskWasDeleted = $true
    }
    New-ForgeShortcuts
    Remove-VerifiedLegacyShortcuts

    $stateAfter = Get-StableStateSnapshot
    $beforeJson = $stateBefore | ConvertTo-Json -Depth 5 -Compress
    $afterJson = $stateAfter | ConvertTo-Json -Depth 5 -Compress
    if ($beforeJson -cne $afterJson) { throw 'Durable Runtime state or persistent worker generation hashes changed during migration.' }
    if ((Get-Task $taskName) -or (Get-Task $upgradeTaskName)) { throw 'A legacy OrdaX MCP scheduled task remains registered.' }
    if (!(Test-Path -LiteralPath (Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Forge MCP\Forge MCP - Guia.lnk'))) { throw 'Forge MCP Start Menu guide shortcut missing.' }
    if (!(Test-Path -LiteralPath (Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Forge MCP\Forge MCP - Configuracao.lnk'))) { throw 'Forge MCP Start Menu configuration shortcut missing.' }
    if (!(Test-Path -LiteralPath (Join-Path $env:USERPROFILE 'Desktop\Forge MCP.lnk'))) { throw 'Forge MCP desktop shortcut missing.' }

    $migrationRecord.phase='committed'
    $migrationRecord.completedAtUtc=[DateTime]::UtcNow.ToString('o')
    $migrationRecord.stateAfter=$stateAfter
    $migrationRecord.legacyTaskRemoved=$oldTaskWasDeleted
    $migrationRecord.legacyUpgradeTaskRemoved=$upgradeTaskWasDeleted
    $migrationRecord.newShortcutsVerified=$true
    $migrationRecord.legacyInstallRetainedAsRollback=$true
    $migrationRecord.preservedRecoveryRequiredJournals=$recoveryJournals
    $migrationRecord | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $receiptPath -Encoding UTF8
    Write-Output "FORGE_MCP_MIGRATION=COMMITTED"
    Write-Output "FORGE_MCP_MIGRATION_RECEIPT=$receiptPath"
    Write-Output "FORGE_MCP_LEGACY_RECOVERY_JOURNALS=$($recoveryJournals.Count)"
    Write-Output "FORGE_MCP_LEGACY_INSTALL_RETAINED=$OldRoot"
} catch {
    $failure = $_.Exception.Message
    if ($PreflightOnly) {
        Remove-Item -LiteralPath $migrationRoot -Recurse -Force -ErrorAction SilentlyContinue
        throw
    }
    try { Remove-VerifiedForgeShortcuts } catch {}
    if ($legacyShortcutBackup -and (Test-Path -LiteralPath $legacyShortcutBackup)) {
        try { Restore-LegacyShortcuts $legacyShortcutBackup } catch {}
    }
    if ($oldTaskWasDeleted -and $taskXmlBackup -and (Test-Path -LiteralPath $taskXmlBackup)) {
        & (Join-Path $env:SystemRoot 'System32\schtasks.exe') /Create /TN $taskName /XML $taskXmlBackup /F | Out-Null
        if ($LASTEXITCODE -eq 0) { try { Enable-ScheduledTask -TaskName $taskName -ErrorAction Stop | Out-Null; Start-ScheduledTask -TaskName $taskName -ErrorAction Stop } catch {} }
    } elseif ($oldTaskWasDisabled) {
        try { Enable-ScheduledTask -TaskName $taskName -ErrorAction Stop | Out-Null; Start-ScheduledTask -TaskName $taskName -ErrorAction Stop } catch {}
    }
    $failureRecord = [ordered]@{schema='forge.mcp-install-migration/1';migrationId=$migrationId;phase='failed';failedAtUtc=[DateTime]::UtcNow.ToString('o');error=$failure;oldTaskRestorationAttempted=($oldTaskWasDeleted -or $oldTaskWasDisabled);oldInstallRetained=$true}
    $failureRecord | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath (Join-Path $migrationRoot 'migration-failed.json') -Encoding UTF8
    throw
}