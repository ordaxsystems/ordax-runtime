# RETIRED PRODUCT: OrdaX MCP lifecycle retained only for legacy migration/recovery.
# Never install or reactivate it alongside Forge MCP; Forge MCP is host-managed local stdio.
# Scheduled Tasks is the Windows supervisor, not another agent or identity.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet('Install', 'Launch', 'Uninstall', 'Upgrade', 'ApplyUpgrade', 'ReconcileUpgrade')]
    [string]$Operation,
    [string]$PackagePath = '',
    [string]$PackageSha256 = '',
    [string]$ExpectedCommit = '',
    [string]$TransactionId = '',
    [string]$BootstrapPackagePath = '',
    [string]$BootstrapPackageSha256 = '',
    [string]$BootstrapCommit = ''
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$installRoot = [IO.Path]::GetFullPath((Join-Path $env:LOCALAPPDATA 'Programs\OrdaX MCP')).TrimEnd('\')
$launcher = Join-Path $installRoot 'ORDAX Runtime.exe'
$lifecycle = Join-Path $installRoot 'ordax-mcp-lifecycle.ps1'
$updatesRoot = [IO.Path]::GetFullPath((Join-Path $env:LOCALAPPDATA 'OrdaX\updates\mcp')).TrimEnd('\')
$taskName = 'OrdaX MCP'
$upgradeTaskName = 'OrdaX MCP Verified Upgrade'
$powershell = Join-Path $PSHOME 'powershell.exe'
$owner = [Security.Principal.WindowsIdentity]::GetCurrent().Name

function Read-OwnerJsonDocument {
    param([string]$Path)
    # On the Windows DEV host, the FileSystem provider's Get-Content
    # stalls on small transaction journals. Direct .NET I/O has equivalent
    # exception behavior and does not change the canonical journal format.
    $raw = [IO.File]::ReadAllText($Path, [Text.Encoding]::UTF8)
    return ($raw | ConvertFrom-Json -ErrorAction Stop)
}

function Get-OwnerArchiveSha256 {
    param([string]$Path)
    # The Get-FileHash cmdlet can stall for minutes on the Windows DEV host.
    # Preserve full SHA-256 verification with a single bounded file stream.
    $sha = [Security.Cryptography.SHA256]::Create()
    try {
        $stream = [IO.File]::Open(
            $Path, [IO.FileMode]::Open, [IO.FileAccess]::Read,
            [IO.FileShare]::Read
        )
        try {
            return [BitConverter]::ToString($sha.ComputeHash($stream)).Replace('-', '')
        } finally {
            $stream.Dispose()
        }
    } finally {
        $sha.Dispose()
    }
}

function Assert-InstalledProduct {
    if (!(Test-Path -LiteralPath $launcher -PathType Leaf)) {
        throw 'Canonical OrdaX MCP launcher is missing'
    }
    $manifestPath = Join-Path $installRoot 'product-manifest.json'
    $manifest = Read-OwnerJsonDocument -Path $manifestPath
    if ($manifest.product -cne 'OrdaX MCP' -or $manifest.runtime -cne 'ORDAX Runtime.exe') {
        throw 'Installed product provenance is not OrdaX MCP'
    }
}

function Assert-InstalledSource {
    if ([IO.Path]::GetFullPath($PSCommandPath) -ine $lifecycle) {
        throw 'Lifecycle registration must originate from the canonical OrdaX MCP installation'
    }
    Assert-InstalledProduct
}

function Assert-OurTask {
    param($Task, [string]$ExpectedScript, [string]$ExpectedOperation)
    if ($null -eq $Task) { return }
    $actions = @($Task.Actions)
    if ($actions.Count -ne 1 -or
        [IO.Path]::GetFullPath([string]$actions[0].Execute) -ine [IO.Path]::GetFullPath($powershell) -or
        [string]$actions[0].Arguments -notlike ('*-File "' + $ExpectedScript + '" -Operation ' + $ExpectedOperation + '*')) {
        throw "Scheduled task name already belongs to another action: $($Task.TaskName)"
    }
}

function Invoke-BoundedSchtasks {
    param([string[]]$Arguments)
    $start = [Diagnostics.ProcessStartInfo]::new()
    $start.FileName = Join-Path $env:SystemRoot 'System32\schtasks.exe'
    $start.Arguments = ($Arguments | ForEach-Object { '"' + $_.Replace('"','\"') + '"' }) -join ' '
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    $start.RedirectStandardOutput = $true
    $start.RedirectStandardError = $true
    $enc = [Text.Encoding]::GetEncoding([Globalization.CultureInfo]::CurrentCulture.TextInfo.OEMCodePage)
    $start.StandardOutputEncoding = $enc
    $start.StandardErrorEncoding = $enc
    $process = [Diagnostics.Process]::Start($start)
    if ($null -eq $process) { throw 'Scheduler query could not start' }
    try {
        if (!$process.WaitForExit(10000)) {
            $process.Kill()
            [void]$process.WaitForExit(2000)
            throw 'Scheduler query exceeded its 10-second deadline'
        }
        return [pscustomobject]@{
            ExitCode = $process.ExitCode
            Stdout = $process.StandardOutput.ReadToEnd()
            Stderr = $process.StandardError.ReadToEnd()
        }
    } finally { $process.Dispose() }
}
function Get-CanonicalScheduledTask {
    param([string]$Name)
    $xmlResult = Invoke-BoundedSchtasks -Arguments @('/Query','/TN',$Name,'/XML')
    if ($xmlResult.ExitCode -ne 0) {
        if ($xmlResult.ExitCode -eq 1 -and $xmlResult.Stderr -match '(?i)(cannot find|encontrar|does not exist)') {
            return $null
        }
        throw "Scheduler task metadata unavailable: $Name"
    }
    [xml]$doc = $xmlResult.Stdout
    $ns = [Xml.XmlNamespaceManager]::new($doc.NameTable)
    $ns.AddNamespace('t','http://schemas.microsoft.com/windows/2004/02/mit/task')
    $execNodes = $doc.SelectNodes('/t:Task/t:Actions/t:Exec',$ns)
    if ($execNodes.Count -ne 1) { throw "Unexpected scheduler task actions: $Name" }
    $commands = @($execNodes | ForEach-Object {
        [pscustomobject]@{
            Execute = $_.SelectSingleNode('t:Command',$ns).InnerText
            Arguments = $_.SelectSingleNode('t:Arguments',$ns).InnerText
        }
    })
    $principal = $doc.SelectSingleNode('/t:Task/t:Principals/t:Principal/t:UserId',$ns)
    $selfSid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    if ($null -eq $principal -or $principal.InnerText -cne $selfSid) {
        throw "Scheduler task owner mismatch: $Name"
    }
    $stateResult = Invoke-BoundedSchtasks -Arguments @('/Query','/TN',$Name,'/FO','CSV','/V')
    if ($stateResult.ExitCode -ne 0) { throw "Scheduler task state unavailable: $Name" }
    $rows = @($stateResult.Stdout | ConvertFrom-Csv)
    if ($rows.Count -lt 1) { throw "Scheduler task state result is empty: $Name" }
    $stateValues = @()
    foreach ($row in $rows) {
        $fields = @($row.PSObject.Properties)
        if ($fields.Count -lt 4 -or [string]$fields[1].Value -cne ('\' + $Name)) {
            throw "Scheduler task state includes another task: $Name"
        }
        $stateValues += [string]$fields[3].Value
    }
    $uniqueStates = @($stateValues | Select-Object -Unique)
    if ($uniqueStates.Count -ne 1) { throw "Inconsistent scheduler task states: $Name" }
    $stateText = $uniqueStates[0]
    $state = switch -Regex ($stateText) {
        '^(Ready|Pronto)$' { 'Ready'; break }
        '^(Running|Em execu)' { 'Running'; break }
        '^(Disabled|Desativado|Desabilitado)$' { 'Disabled'; break }
        '^(Queued|Na fila)' { 'Queued'; break }
        default { throw "Unknown scheduler task state: $Name" }
    }
    return [pscustomobject]@{
        TaskName = $Name
        State = $state
        Actions = $commands
    }
}

# The same two canonical Windows tasks are owned through schtasks.exe.
# PowerShell ScheduledTasks CIM cmdlets can hang indefinitely on the DEV host.
function Invoke-CanonicalTaskAction {
    param([string]$Name,[ValidateSet('Run','Enable','Disable','Delete','End')][string]$Action)
    if ($Name -cnotin @($taskName,$upgradeTaskName)) { throw 'Unknown canonical scheduler task' }
    if ($Action -eq 'End' -and $Name -cne $taskName) { throw 'Only the verified permanent owner task may be stopped' }
    $args = switch ($Action) {
        'Run' { @('/Run','/TN',$Name) }
        'Enable' { @('/Change','/TN',$Name,'/ENABLE') }
        'Disable' { @('/Change','/TN',$Name,'/DISABLE') }
        'End' { @('/End','/TN',$Name) }
        'Delete' { @('/Delete','/TN',$Name,'/F') }
    }
    $out = Invoke-BoundedSchtasks -Arguments $args
    if ($out.ExitCode -ne 0) { throw "Canonical scheduler $Action failed for task: $Name" }
}

function Register-CanonicalTask {
    param(
        [string]$Name, [string]$Script, [string]$Operation, [string]$WorkingDirectory,
        [string]$TransactionId = ''
    )
    if ($Name -cnotin @($taskName,$upgradeTaskName)) { throw 'Unknown canonical scheduler registration' }
    $isUpgrade = $Name -ceq $upgradeTaskName
    if (($isUpgrade -and ($Operation -cne 'ApplyUpgrade' -or $TransactionId -cnotmatch '^[0-9a-f]{32}$')) -or
        (!$isUpgrade -and ($Operation -cne 'Launch' -or $TransactionId))) {
        throw 'Scheduler operation and transaction mismatch'
    }
    if (![IO.Path]::IsPathRooted($Script) -or ![IO.Path]::IsPathRooted($WorkingDirectory)) {
        throw 'Canonical scheduler action paths must be absolute'
    }
    $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $xmlEscape = { param([string]$value) [Security.SecurityElement]::Escape($value) }
    $safeName = & $xmlEscape $Name
    $safeUser = & $xmlEscape $owner
    $safeSid = & $xmlEscape $sid
    $safeCommand = & $xmlEscape $powershell
    $args = '-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File "{0}" -Operation {1}' -f $Script, $Operation
    if ($isUpgrade) { $args += ' -TransactionId ' + $TransactionId }
    $safeArgs = & $xmlEscape $args
    $safeDirectory = & $xmlEscape $WorkingDirectory
    $startBoundary = [DateTimeOffset]::Now.AddMinutes(1).ToString('yyyy-MM-ddTHH:mm:sszzz')
    if ($isUpgrade) {
        # Run precisely once through the verified on-demand /Run handoff.
        # A scheduled trigger fires again after the journal is committed,
        # falsely reporting failure for an already-successful upgrade.
        $trigger = ''
        $limit = 'PT40M'
        $restart = ''
        $description = ''
        $priority = ''
    } else {
        $trigger = "<LogonTrigger><UserId>$safeUser</UserId></LogonTrigger><TimeTrigger><StartBoundary>$startBoundary</StartBoundary><Repetition><Interval>PT1M</Interval><Duration>P3650D</Duration><StopAtDurationEnd>true</StopAtDurationEnd></Repetition></TimeTrigger>"
        $limit = 'PT0S'
        $restart = '<RestartOnFailure><Count>999</Count><Interval>PT1M</Interval></RestartOnFailure>'
        $description = '<Description>Single OrdaX MCP Runtime: automatic launcher recovery without a second agent</Description>'
        # MCP serves interactive requests. The scheduler default (7) starts
        # its launcher and Python below normal, delaying bootstrap under I/O load.
        $priority = '<Priority>4</Priority>'
    }
    $xml = @"
<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.3" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>$description<URI>\$safeName</URI></RegistrationInfo>
  <Principals><Principal id="Author"><UserId>$safeSid</UserId><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
  <Settings>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <ExecutionTimeLimit>$limit</ExecutionTimeLimit>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    $restart
    <StartWhenAvailable>true</StartWhenAvailable>
    <UseUnifiedSchedulingEngine>true</UseUnifiedSchedulingEngine>
    $priority
  </Settings>
  <Triggers>$trigger</Triggers>
  <Actions Context="Author"><Exec><Command>$safeCommand</Command><Arguments>$safeArgs</Arguments><WorkingDirectory>$safeDirectory</WorkingDirectory></Exec></Actions>
</Task>
"@
    [xml]$parsed = $xml
    $ns = [Xml.XmlNamespaceManager]::new($parsed.NameTable)
    $ns.AddNamespace('t','http://schemas.microsoft.com/windows/2004/02/mit/task')
    $exec = $parsed.SelectNodes('/t:Task/t:Actions/t:Exec',$ns)
    if ($exec.Count -ne 1) { throw 'Canonical scheduler XML must have exactly one action' }
    New-Item -ItemType Directory -Path $updatesRoot -Force | Out-Null
    $temp = Join-Path $updatesRoot ('task.' + [guid]::NewGuid().ToString('N') + '.xml')
    [IO.File]::WriteAllText($temp,$xml,[Text.Encoding]::Unicode)
    try {
        $result = Invoke-BoundedSchtasks -Arguments @('/Create','/F','/TN',$Name,'/XML',$temp)
        if ($result.ExitCode -ne 0) { throw "Failed to register canonical scheduler task: $Name" }
    } finally {
        Remove-Item -LiteralPath $temp -Force -ErrorAction SilentlyContinue
    }
    $actual = Get-CanonicalScheduledTask -Name $Name
    if ($null -eq $actual) { throw "New canonical scheduler task is missing: $Name" }
    Assert-OurTask $actual $Script $Operation
}

function Save-Journal {
    param([string]$Path, $Journal)
    $Journal.updatedAt = [DateTime]::UtcNow.ToString('o')
    $tmp = Join-Path (Split-Path $Path -Parent) ('journal.' + [guid]::NewGuid().ToString('N') + '.next')
    $encoded = $Journal | ConvertTo-Json -Depth 6 -Compress
    [IO.File]::WriteAllText($tmp, $encoded, [Text.UTF8Encoding]::new($false))
    if (Test-Path -LiteralPath $Path) {
        # Windows PowerShell 5.1 / .NET Framework rejects a null backup path.
        # Use a unique sibling backup so the destination replacement remains
        # atomic even if the updater is interrupted between journal phases.
        $backup = Join-Path (Split-Path $Path -Parent) ('journal.' + [guid]::NewGuid().ToString('N') + '.previous')
        try {
            [IO.File]::Replace($tmp, $Path, $backup)
        } finally {
            if (Test-Path -LiteralPath $backup) {
                Remove-Item -LiteralPath $backup -Force -ErrorAction SilentlyContinue
            }
        }
    } else {
        [IO.File]::Move($tmp, $Path)
    }
}


# A single portable DEV package holds the exact installed Runtime stage.
# Validate archive paths and the in-archive source manifest before ever
# quiescing the installed MCP. This is not a second updater or identity owner.
function Assert-DevArchive {
    param([string]$ArchivePath, [string]$Commit, [string]$Destination = '')
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $zip = [IO.Compression.ZipFile]::OpenRead($ArchivePath)
    $total = [long]0
    $files = [Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase)
    try {
        if ($zip.Entries.Count -lt 10 -or $zip.Entries.Count -gt 30000) {
            throw 'Portable DEV archive entry count invalid'
        }
        foreach ($entry in $zip.Entries) {
            $relative = [string]$entry.FullName.Replace('/', '\')
            if (!$relative -or $relative.StartsWith('\') -or
                $relative -match '^[A-Za-z]:' -or $relative.Contains(':')) {
                throw 'Portable DEV archive contains an absolute or invalid path'
            }
            $segments = $relative.TrimEnd('\').Split('\')
            if ($segments -contains '..' -or $segments -contains '.') {
                throw 'Portable DEV archive contains path traversal'
            }
            $type = ([int64]$entry.ExternalAttributes -shr 16) -band 0xF000
            if ($type -eq 0xA000) { throw 'Portable DEV archive contains a symlink' }
            if ($entry.Length -lt 0 -or $entry.Length -gt 200MB) {
                throw 'Portable DEV archive contains an oversized entry'
            }
            $total += [long]$entry.Length
            if ($total -gt 1024MB) { throw 'Portable DEV archive expansion exceeds 1 GiB' }
            if (!$files.Add($relative)) { throw 'Portable DEV archive contains duplicate paths' }
            if ($Destination) {
                $full = [IO.Path]::GetFullPath((Join-Path $Destination $relative))
                $prefix = [IO.Path]::GetFullPath($Destination).TrimEnd('\') + '\'
                if (!$full.StartsWith($prefix,[StringComparison]::OrdinalIgnoreCase)) {
                    throw 'Portable DEV archive destination escaped staging root'
                }
            }
        }
        foreach ($required in @(
            'ORDAX Runtime.exe', 'product-manifest.json',
            'ordax-mcp-lifecycle.ps1', 'ordax-upgrade-quiesce.ps1',
            'runtime\python.exe', 'runtime\pythonw.exe'
        )) {
            if (!$files.Contains($required)) {
                throw "Portable DEV archive required file absent: $required"
            }
        }
        $manifestEntry = $zip.GetEntry('product-manifest.json')
        if (!$manifestEntry -or $manifestEntry.Length -gt 65536) {
            throw 'Portable DEV manifest unavailable'
        }
        $reader = [IO.StreamReader]::new($manifestEntry.Open(),[Text.Encoding]::UTF8)
        try { $manifest = $reader.ReadToEnd() | ConvertFrom-Json -ErrorAction Stop }
        finally { $reader.Dispose() }
        if ($manifest.schema -cne 'ordax.mcp-windows-candidate/1' -or
            $manifest.product -cne 'OrdaX MCP' -or
            $manifest.runtime -cne 'ORDAX Runtime.exe' -or
            $manifest.runtime_source_commit -cne $Commit -or
            $manifest.studio_required -ne $false -or
            $manifest.signed_public_release -ne $false) {
            throw 'Portable DEV archive source/provenance does not match pinned commit'
        }
    } finally { $zip.Dispose() }
    if ($Destination) {
        if (Test-Path -LiteralPath $Destination) {
            throw 'Portable DEV staging directory already exists'
        }
        # The Task Scheduler background .NET extraction can advance only
        # one copy buffer per several seconds on the DEV workstation. Reuse
        # the already installed, trusted embedded Python in a *bounded child*
        # rather than creating a second updater or changing any project data.
        # The entire ZIP was validated above, before invoking this extractor.
        $privatePython = Join-Path $installRoot 'runtime\python.exe'
        if (!(Test-Path -LiteralPath $privatePython -PathType Leaf)) {
            throw 'Installed private Runtime Python unavailable for archive extraction'
        }
        # A scheduled background task receives slower per-file I/O than an
        # interactive extraction on the DEV host. Populate directories once
        # and extract independent, prevalidated ZIP members concurrently.
        # This remains one bounded, child-owned extraction in the same updater.
        $extractCode = @'
import os
import sys
import zipfile
from concurrent.futures import ThreadPoolExecutor
with zipfile.ZipFile(sys.argv[1]) as archive:
    members = archive.infolist()
    destination = sys.argv[2]
    for member in members:
        parent = os.path.dirname(os.path.join(destination, member.filename))
        if parent:
            os.makedirs(parent, exist_ok=True)
    with ThreadPoolExecutor(max_workers=4) as pool:
        for _ in pool.map(lambda member: archive.extract(member, destination), members):
            pass
'@
        $start = [Diagnostics.ProcessStartInfo]::new()
        $start.FileName = $privatePython
        $start.Arguments = '-I -c "' + $extractCode + '" "' + $ArchivePath + '" "' + $Destination + '"'
        $start.WorkingDirectory = $installRoot
        $start.UseShellExecute = $false
        $start.CreateNoWindow = $true
        $child = [Diagnostics.Process]::Start($start)
        if ($null -eq $child) { throw 'Portable DEV archive extractor did not start' }
        try {
            # Time-bound even when Windows throttles the scheduler's I/O;
            # the ordinary path is accelerated by bounded file concurrency.
            if (!$child.WaitForExit(480000)) {
                $child.Kill()
                [void]$child.WaitForExit(5000)
                throw 'Portable DEV archive extraction exceeded its 480-second deadline'
            }
            if ($child.ExitCode -ne 0) {
                throw "Portable DEV archive extraction failed with exit code $($child.ExitCode)"
            }
        } finally { $child.Dispose() }
        foreach ($required in @(
            'ORDAX Runtime.exe', 'product-manifest.json',
            'ordax-mcp-lifecycle.ps1', 'ordax-upgrade-quiesce.ps1',
            'runtime\python.exe', 'runtime\pythonw.exe'
        )) {
            if (!(Test-Path -LiteralPath (Join-Path $Destination $required) -PathType Leaf)) {
                throw "Portable DEV extraction missing file: $required"
            }
        }
    }
}


# An old installed Runtime can only upgrade itself using an old lifecycle.
# During owner-authorized DEV recovery, accept this SAME lifecycle from a
# byte-matched, SHA-pinned portable candidate, never a hand-edited script.
# This verifies only the bootstrap controller. Assert-DevArchive separately
# validates every entry and provenance before staging anything.
function Assert-VerifiedUpgradeBootstrap {
    param([string]$ArchivePath, [string]$Commit)
    $controller = [IO.Path]::GetFullPath($PSCommandPath)
    $root = [IO.Path]::GetFullPath((Split-Path -Parent $controller)).TrimEnd('\')
    if ($root -ieq $installRoot -or
        $root.StartsWith($installRoot + '\', [StringComparison]::OrdinalIgnoreCase)) {
        throw 'External DEV upgrade bootstrap must not originate from the installed root'
    }
    if ([IO.Path]::GetFileName($controller) -cne 'ordax-mcp-lifecycle.ps1') {
        throw 'DEV upgrade bootstrap requires canonical lifecycle filename'
    }
    $rootItem = Get-Item -LiteralPath $root -ErrorAction Stop
    if (($rootItem.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
        throw 'DEV upgrade bootstrap root may not be a reparse point'
    }
    $manifest = Read-OwnerJsonDocument -Path (Join-Path $root 'product-manifest.json')
    if ($manifest.schema -cne 'ordax.mcp-windows-candidate/1' -or
        $manifest.product -cne 'OrdaX MCP' -or
        $manifest.runtime_source_commit -cne $Commit -or
        $manifest.studio_required -ne $false -or
        $manifest.signed_public_release -ne $false) {
        throw 'DEV upgrade bootstrap manifest does not match requested candidate'
    }

    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $zip = [IO.Compression.ZipFile]::OpenRead($ArchivePath)
    try {
        foreach ($name in @('product-manifest.json', 'ordax-mcp-lifecycle.ps1', 'ordax-upgrade-quiesce.ps1')) {
            $entry = $zip.GetEntry($name)
            if ($null -eq $entry -or $entry.Length -lt 1 -or $entry.Length -gt 250000) {
                throw 'DEV upgrade bootstrap missing or oversized controller file'
            }
            $path = Join-Path $root $name
            $item = Get-Item -LiteralPath $path -ErrorAction Stop
            if (!$item.PSIsContainer -and ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -eq 0) {
                $sha = [Security.Cryptography.SHA256]::Create()
                try {
                    $stream = $entry.Open()
                    try {
                        $inside = [BitConverter]::ToString($sha.ComputeHash($stream)).Replace('-', '')
                    } finally { $stream.Dispose() }
                } finally { $sha.Dispose() }
                if ((Get-OwnerArchiveSha256 -Path $path) -cne $inside) {
                    throw 'DEV upgrade bootstrap controller differs from verified archive'
                }
            } else {
                throw 'DEV upgrade bootstrap controller path is not a regular file'
            }
        }
    } finally { $zip.Dispose() }
    return $root
}

# Stage integrity is a digest of paths, sizes and bytes, verified again before
# any owner-task or installation mutation by the scheduled executor.
function Get-PreparedTreeDigest {
    param([string]$Root)
    if (!(Test-Path -LiteralPath $Root -PathType Container)) { throw 'Prepared DEV tree missing' }
    $privatePython = Join-Path $installRoot 'runtime\python.exe'
    if (!(Test-Path -LiteralPath $privatePython -PathType Leaf)) {
        throw 'Private Runtime Python unavailable for staging integrity'
    }
    $digestCode = @'
import hashlib, os, sys, time
from concurrent.futures import ThreadPoolExecutor
root = os.path.abspath(sys.argv[1])
entries = []
try:
    for base, dirs, files in os.walk(root):
        for name in dirs + files:
            if os.path.islink(os.path.join(base, name)):
                raise ValueError('Prepared DEV tree contains symlink')
        for name in files:
            path = os.path.join(base, name)
            entries.append((os.path.relpath(path, root).replace(os.sep, '/'), path))
    if not 10 <= len(entries) <= 30000:
        raise ValueError('Prepared DEV tree count invalid')
    def file_hash(entry):
        name, path = entry
        encoded = name.encode('utf-8')
        if len(encoded) > 4096:
            raise ValueError('Prepared DEV filename invalid')
        for attempt in range(4):
            try:
                with open(path, 'rb') as handle:
                    size = os.fstat(handle.fileno()).st_size
                    if size < 0 or size > 200 * 1024 * 1024:
                        raise ValueError('Prepared DEV file size invalid')
                    leaf = hashlib.sha256()
                    for chunk in iter(lambda: handle.read(1048576), b''):
                        leaf.update(chunk)
                    return encoded, size, leaf.digest()
            except OSError:
                if attempt == 3:
                    raise
                time.sleep(0.2 * (attempt + 1))
    digest = hashlib.sha256()
    with ThreadPoolExecutor(max_workers=8) as pool:
        for encoded, size, leaf in pool.map(file_hash, sorted(entries)):
            digest.update(len(encoded).to_bytes(4, 'big'))
            digest.update(encoded)
            digest.update(size.to_bytes(8, 'big'))
            digest.update(leaf)
    print(digest.hexdigest().upper())
except (OSError, ValueError) as error:
    print('ORDAX_STAGE_IO_ERROR=' + type(error).__name__, file=sys.stderr)
    sys.exit(2)
'@
    $start = [Diagnostics.ProcessStartInfo]::new()
    $start.FileName = $privatePython
    $start.Arguments = '-I -c "' + $digestCode + '" "' + $Root + '"'
    $start.WorkingDirectory = $installRoot
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    $start.RedirectStandardOutput = $true
    $start.RedirectStandardError = $true
    $child = [Diagnostics.Process]::Start($start)
    if ($null -eq $child) { throw 'Prepared DEV digest process unavailable' }
    try {
        if (!$child.WaitForExit(480000)) {
            $child.Kill()
            [void]$child.WaitForExit(5000)
            throw 'Prepared DEV digest exceeded bounded deadline'
        }
        $digest = $child.StandardOutput.ReadToEnd().Trim()
        $stderr = $child.StandardError.ReadToEnd().Trim()
        if ($child.ExitCode -ne 0 -or $digest -cnotmatch '^[0-9A-F]{64}$') {
            $category = if ($stderr -match 'ORDAX_STAGE_IO_ERROR=([A-Za-z]+)') { $Matches[1] } else { 'unknown' }
            throw ("Prepared DEV tree integrity mismatch: {0}" -f $category)
        }
        return $digest
    } finally { $child.Dispose() }
}

function Invoke-QuiesceRoot {
    param([string]$Root, [switch]$PreflightOnly, [string]$VerifiedControllerRoot = '',
        [switch]$PreserveVerifiedWorkers, [string]$ContinuityJournalPath = '', [ref]$Snapshot)
    # Candidate controller is selected only after verified archive/tree digest.
    # The process boundary remains Root (the installed owner Runtime).
    $controllerRoot = if ($VerifiedControllerRoot) { $VerifiedControllerRoot } else { $Root }
    $script = Join-Path $controllerRoot 'ordax-upgrade-quiesce.ps1'
    if (!(Test-Path -LiteralPath $script -PathType Leaf)) {
        throw 'Installed Runtime quiesce controller missing'
    }
    if ($Root.Contains('"') -or $script.Contains('"')) {
        throw 'Invalid canonical Runtime root for quiesce'
    }
    # The script checks a 25s deadline between calls, but Windows kernel
    # process enumeration/termination can block a single call indefinitely.
    # Supervise the ONE existing quiesce script from outside its process.
    $start = [Diagnostics.ProcessStartInfo]::new()
    $start.FileName = $powershell
    $start.Arguments = '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' +
        $script + '" -InstallRoot "' + $Root + '" -TimeoutSeconds 25'
    if ($PreflightOnly) { $start.Arguments += ' -PreflightOnly' }
    if ($PreserveVerifiedWorkers) { $start.Arguments += ' -PreserveVerifiedWorkers' }
    if ($ContinuityJournalPath) {
        if ($ContinuityJournalPath.Contains('"')) { throw 'Invalid continuity journal path' }
        $start.Arguments += ' -ContinuityJournalPath "' + $ContinuityJournalPath + '"'
    }
    $start.WorkingDirectory = $updatesRoot
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    $start.RedirectStandardOutput = $true
    $start.RedirectStandardError = $true
    $child = [Diagnostics.Process]::Start($start)
    if ($null -eq $child) { throw 'Canonical Runtime quiesce process did not start' }
    try {
        # Drain both output pipes while the child runs; never deadlock on logs.
        $stdoutTask = $child.StandardOutput.ReadToEndAsync()
        $stderrTask = $child.StandardError.ReadToEndAsync()
        if (!$child.WaitForExit(45000)) {
            try {
                $child.Kill()
                [void]$child.WaitForExit(5000)
            } catch {}
            throw 'ORDAX_MCP_QUIESCE_HARD_DEADLINE: owned process control exceeded 45 seconds'
        }
        if (!$stdoutTask.Wait(3000) -or !$stderrTask.Wait(3000)) {
            throw 'ORDAX_MCP_QUIESCE_OUTPUT_TIMEOUT'
        }
        $receipt = $stdoutTask.Result
        $diagnostics = $stderrTask.Result + "`n" + $receipt
        $expected = if ($PreflightOnly) { 'ORDAX_UPGRADE_SUPERVISOR_PREFLIGHT_CLEAR' } else { 'ORDAX_UPGRADE_QUIESCED' }
        if ($child.ExitCode -ne 0 -or
            $receipt -notmatch ('(?m)^' + $expected + '\s*$')) {
            # Journal only a stable category, not untrusted stderr or local paths.
            $match = [regex]::Match($diagnostics,
                '\bORDAX_UPGRADE_(?!QUIESCED\b|SUPERVISOR_PREFLIGHT_CLEAR\b)[A-Z_]{3,100}\b')
            $category = if ($match.Success) { $match.Value } else { 'ORDAX_UPGRADE_UNCLASSIFIED_FAILURE' }
            throw ("ORDAX_MCP_QUIESCE_FAILED: exit={0} preflight={1} category={2}" -f
                $child.ExitCode, $PreflightOnly, $category)
        }
        if ($null -ne $Snapshot) {
            $observed = @()
            foreach ($line in ($receipt -split '\r?\n')) {
                if ($line.StartsWith('ORDAX_UPGRADE_PRESERVED_WORKER|')) {
                    $observed += ($line.Substring('ORDAX_UPGRADE_PRESERVED_WORKER|'.Length) | ConvertFrom-Json)
                }
            }
            $Snapshot.Value = $observed
        }
        Write-Output $(if ($PreflightOnly) { 'ORDAX_MCP_SUPERVISOR_PREFLIGHT_VERIFIED' } else { 'ORDAX_MCP_QUIESCE_VERIFIED' })
    } finally { $child.Dispose() }
}

function Get-PreviousCommittedUpgrade {
    param([string]$CurrentCommit)
    $committed = @()
    foreach ($directory in @(Get-ChildItem -LiteralPath $updatesRoot -Directory -ErrorAction Stop)) {
        $journalPath = Join-Path $directory.FullName 'journal.json'
        if (!(Test-Path -LiteralPath $journalPath -PathType Leaf)) { continue }
        $entry = Read-OwnerJsonDocument -Path $journalPath
        if ($entry.schema -cne 'ordax.mcp-dev-upgrade/4' -or $entry.phase -cne 'committed') { continue }
        if ($entry.transactionId -cne $directory.Name -or
            $entry.targetCommit -cnotmatch '^[0-9a-f]{40}$' -or
            $entry.packageName -cne ("OrdaX-MCP-Dev-{0}.zip" -f $entry.targetCommit) -or
            $entry.sha256 -cnotmatch '^[0-9A-F]{64}$') {
            throw 'ORDAX_PREVIOUS_DEV_COMMITTED_JOURNAL_IDENTITY_INVALID'
        }
        try {
            $when = [DateTimeOffset]::Parse([string]$entry.updatedAt,[Globalization.CultureInfo]::InvariantCulture,[Globalization.DateTimeStyles]::AssumeUniversal)
        } catch { throw 'ORDAX_PREVIOUS_DEV_COMMITTED_JOURNAL_TIME_INVALID' }
        $committed += [pscustomobject]@{ Directory=$directory.FullName; Journal=$entry; UpdatedAt=$when }
    }
    $current = @($committed | Where-Object { $_.Journal.targetCommit -ceq $CurrentCommit })
    if ($current.Count -ne 1 -or $committed.Count -lt 2) { throw 'ORDAX_PREVIOUS_DEV_CURRENT_COMMIT_RECEIPT_MISSING' }
    $ordered = @($committed | Sort-Object -Property UpdatedAt)
    if ($ordered[-1].Journal.transactionId -cne $current[0].Journal.transactionId) {
        throw 'ORDAX_PREVIOUS_DEV_CURRENT_COMMIT_NOT_LATEST'
    }
    $prior = $ordered[-2]
    if ($prior.Journal.targetCommit -ceq $CurrentCommit) { throw 'ORDAX_PREVIOUS_DEV_PRIOR_COMMIT_INVALID' }
    $package = Join-Path $prior.Directory $prior.Journal.packageName
    if (!(Test-Path -LiteralPath $package -PathType Leaf) -or
        (([IO.File]::GetAttributes($package) -band [IO.FileAttributes]::ReparsePoint) -ne 0) -or
        (Get-OwnerArchiveSha256 -Path $package) -ine [string]$prior.Journal.sha256) {
        throw 'ORDAX_PREVIOUS_DEV_PRIOR_PACKAGE_INTEGRITY_INVALID'
    }
    Assert-DevArchive -ArchivePath $package -Commit ([string]$prior.Journal.targetCommit)
    return [pscustomobject]@{ transactionId=$prior.Journal.transactionId; sourceCommit=$prior.Journal.targetCommit; package=$package }
}

function Test-PreviousCommittedArchiveSubset {
    param([string]$PreviousRoot,[string]$ArchivePath)
    # Use the package-owned bounded verifier instead of hashing thousands of
    # files serially in this PowerShell scheduler process.
    $privatePython = Join-Path $installRoot 'runtime\python.exe'
    if (!(Test-Path -LiteralPath $privatePython -PathType Leaf)) {
        throw 'ORDAX_PREVIOUS_DEV_PRIVATE_PYTHON_UNAVAILABLE'
    }
    $controllerRoot = Split-Path -Parent $PSCommandPath
    $verifier = Join-Path $controllerRoot 'verify-previous-dev-subset.py'
    if (!(Test-Path -LiteralPath $verifier -PathType Leaf)) {
        $verifier = Join-Path (Join-Path $controllerRoot 'expanded-runtime') 'verify-previous-dev-subset.py'
    }
    if (!(Test-Path -LiteralPath $verifier -PathType Leaf) -or
        $verifier.Contains('"') -or $PreviousRoot.Contains('"') -or $ArchivePath.Contains('"')) {
        throw 'ORDAX_PREVIOUS_DEV_VERIFIER_UNAVAILABLE'
    }
    $start = [Diagnostics.ProcessStartInfo]::new()
    $start.FileName = $privatePython
    $start.Arguments = '-I "' + $verifier + '" "' + $PreviousRoot + '" "' + $ArchivePath + '"'
    $start.WorkingDirectory = $installRoot
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    $start.RedirectStandardOutput = $true
    $start.RedirectStandardError = $true
    $child = [Diagnostics.Process]::Start($start)
    if ($null -eq $child) { throw 'ORDAX_PREVIOUS_DEV_PROOF_PROCESS_UNAVAILABLE' }
    try {
        $stdoutTask = $child.StandardOutput.ReadToEndAsync()
        $stderrTask = $child.StandardError.ReadToEndAsync()
        if (!$child.WaitForExit(480000)) {
            try {
                $child.Kill()
                [void]$child.WaitForExit(5000)
            } catch {}
            throw 'ORDAX_PREVIOUS_DEV_PROOF_HARD_DEADLINE'
        }
        if (!$stdoutTask.Wait(3000) -or !$stderrTask.Wait(3000)) {
            throw 'ORDAX_PREVIOUS_DEV_PROOF_OUTPUT_TIMEOUT'
        }
        $stdout = $stdoutTask.Result.Trim()
        $stderr = $stderrTask.Result.Trim()
        if ($child.ExitCode -ne 0) {
            $match = [regex]::Match($stderr, '(?m)^(ORDAX_PREVIOUS_DEV_[A-Z_]+)')
            $category = if ($match.Success) { $match.Groups[1].Value } else { 'ORDAX_PREVIOUS_DEV_PROOF_FAILED' }
            throw $category
        }
        try {
            $proof = $stdout | ConvertFrom-Json -ErrorAction Stop
        } catch {
            throw 'ORDAX_PREVIOUS_DEV_PROOF_RECEIPT_INVALID'
        }
        if ($proof.matchedFiles -lt 10 -or $proof.runtimePython -ne $true -or $proof.totalBytes -lt 1) {
            throw 'ORDAX_PREVIOUS_DEV_ARCHIVE_SUBSET_INCOMPLETE'
        }
        return [pscustomobject]@{
            matchedFiles = [int]$proof.matchedFiles
            totalBytes = [long]$proof.totalBytes
            runtimePython = [bool]$proof.runtimePython
        }
    } finally { $child.Dispose() }
}

function Move-VerifiedCommittedPreviousRoot {
    param([string]$PreviousRoot, [string]$TransactionRoot)
    if (!(Test-Path -LiteralPath $PreviousRoot)) { return $null }
    $previousFull = [IO.Path]::GetFullPath($PreviousRoot).TrimEnd('\')
    $expectedPrevious = [IO.Path]::GetFullPath($installRoot + '.previous-dev').TrimEnd('\')
    if ($previousFull -ine $expectedPrevious -or
        !(Test-Path -LiteralPath $previousFull -PathType Container) -or
        (([IO.File]::GetAttributes($previousFull) -band [IO.FileAttributes]::ReparsePoint) -ne 0)) {
        throw 'ORDAX_PREVIOUS_DEV_ROOT_IDENTITY_UNVERIFIED'
    }
    $transactionFull = [IO.Path]::GetFullPath($TransactionRoot).TrimEnd('\')
    $updatesPrefix = [IO.Path]::GetFullPath($updatesRoot).TrimEnd('\') + '\'
    if (!$transactionFull.StartsWith($updatesPrefix,[StringComparison]::OrdinalIgnoreCase) -or
        [IO.Path]::GetPathRoot($transactionFull) -ine [IO.Path]::GetPathRoot($previousFull)) {
        throw 'ORDAX_PREVIOUS_DEV_ARCHIVE_DESTINATION_INVALID'
    }
    $archiveDestination = Join-Path $transactionFull 'superseded-previous-dev'
    if (Test-Path -LiteralPath $archiveDestination) { throw 'ORDAX_PREVIOUS_DEV_ARCHIVE_DESTINATION_EXISTS' }

    $installed = Read-OwnerJsonDocument -Path (Join-Path $installRoot 'product-manifest.json')
    if ($installed.product -cne 'OrdaX MCP' -or $installed.runtime -cne 'ORDAX Runtime.exe') {
        throw 'ORDAX_PREVIOUS_DEV_CURRENT_INSTALL_PROVENANCE_INVALID'
    }
    $prior = Get-PreviousCommittedUpgrade -CurrentCommit ([string]$installed.runtime_source_commit)
    $oldManifestPath = Join-Path $previousFull 'product-manifest.json'
    if (Test-Path -LiteralPath $oldManifestPath -PathType Leaf) {
        $oldManifest = Read-OwnerJsonDocument -Path $oldManifestPath
        if ($oldManifest.product -cne 'OrdaX MCP' -or
            $oldManifest.runtime_source_commit -cne $prior.sourceCommit) {
            throw 'ORDAX_PREVIOUS_DEV_OLD_MANIFEST_PROVENANCE_INVALID'
        }
    }
    $subsetProof = Test-PreviousCommittedArchiveSubset -PreviousRoot $previousFull -ArchivePath $prior.package

    $pending = [Collections.Generic.Stack[string]]::new()
    $pending.Push($previousFull)
    while ($pending.Count -gt 0) {
        $directoryPath = $pending.Pop()
        foreach ($child in [IO.Directory]::EnumerateDirectories($directoryPath) + [IO.Directory]::EnumerateFiles($directoryPath)) {
            if (([IO.File]::GetAttributes($child) -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
                throw 'ORDAX_PREVIOUS_DEV_REPARSE_ENTRY'
            }
            if (Test-Path -LiteralPath $child -PathType Container) { $pending.Push($child) }
        }
    }
    $prefix = $previousFull.TrimEnd('\') + '\'
    foreach ($process in @(Get-Process -Name @('ORDAX Runtime','python','pythonw') -ErrorAction SilentlyContinue)) {
        try {
            $processPath = [IO.Path]::GetFullPath([string]$process.Path)
            $birth = $process.StartTime.ToUniversalTime().Ticks
            if ($birth -le 0) { throw 'invalid_birth' }
        } catch { throw 'ORDAX_PREVIOUS_DEV_PROCESS_IDENTITY_UNVERIFIED' }
        if ($processPath.StartsWith($prefix,[StringComparison]::OrdinalIgnoreCase)) {
            throw 'ORDAX_PREVIOUS_DEV_PROCESS_STILL_RUNNING'
        }
    }
    $ownerTask = Get-CanonicalScheduledTask -Name $taskName
    if ($null -eq $ownerTask) { throw 'ORDAX_PREVIOUS_DEV_OWNER_TASK_MISSING' }
    Assert-OurTask $ownerTask $lifecycle 'Launch'
    foreach ($action in @($ownerTask.Actions)) {
        if (([string]$action.Execute + ' ' + [string]$action.Arguments).IndexOf($previousFull,[StringComparison]::OrdinalIgnoreCase) -ge 0) {
            throw 'ORDAX_PREVIOUS_DEV_OWNER_TASK_REFERENCES_OLD_ROOT'
        }
    }

    [IO.Directory]::Move($previousFull,$archiveDestination)
    return [pscustomobject]@{
        transactionId = $prior.transactionId
        sourceCommit = $prior.sourceCommit
        archiveDirectory = 'superseded-previous-dev'
        verifiedFiles = $subsetProof.matchedFiles
        verifiedBytes = $subsetProof.totalBytes
    }
}

function Invoke-RegisterAndLaunch {
    param([string]$Root)
    $script = Join-Path $Root 'ordax-mcp-lifecycle.ps1'
    & $powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $script -Operation Install
    if ($LASTEXITCODE -ne 0) { throw 'Canonical MCP scheduled recovery installation failed' }
    Invoke-CanonicalTaskAction -Name $taskName -Action Run
}

switch ($Operation) {
    'Install' {
        Assert-InstalledSource
        $existing = Get-CanonicalScheduledTask -Name $taskName
        Assert-OurTask $existing $lifecycle 'Launch'
        Register-CanonicalTask -Name $taskName -Script $lifecycle -Operation Launch -WorkingDirectory $updatesRoot
        $registered = Get-CanonicalScheduledTask -Name $taskName
        if ($null -eq $registered) { throw 'Canonical owner task not registered' }
        Assert-OurTask $registered $lifecycle 'Launch'
        # The scheduled task is now the only autostart owner. Remove old logon-only fallback.
        Remove-ItemProperty -Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run' -Name 'OrdaX MCP' -ErrorAction SilentlyContinue
        Write-Output 'ORDAX_MCP_LIFECYCLE_REGISTERED'
    }
    'Launch' {
        Assert-InstalledSource
        # Never execute files while the trusted Inno installer is replacing them.
        if (@(Get-Process -Name 'OrdaX-MCP-Setup-*' -ErrorAction SilentlyContinue).Count -gt 0) {
            Write-Output 'ORDAX_MCP_UPGRADE_IN_PROGRESS'
            return
        }
        # During an upgrade, the installer may have started this launcher
        # before the scheduled task. Adopt its process as the single owner:
        # do not repeatedly spawn duplicate launcher attempts each minute.
        $existingLaunchers = @(Get-Process -Name 'ORDAX Runtime' -ErrorAction SilentlyContinue | Where-Object {
            try { [IO.Path]::GetFullPath($_.Path) -ieq $launcher } catch { $false }
        })
        if ($existingLaunchers.Count -gt 0) {
            $existingLaunchers[0].WaitForExit()
            # Quiesce intentionally stopped it. Do not race the file replacement.
            if (@(Get-Process -Name 'OrdaX-MCP-Setup-*' -ErrorAction SilentlyContinue).Count -gt 0) {
                Write-Output 'ORDAX_MCP_UPGRADE_IN_PROGRESS'
                return
            }
        }
        # The launcher owns the singleton mutex and Python restart loop.
        # Waiting on its exact PID keeps the Task Scheduler action alive.
        $runtime = Start-Process -FilePath $launcher -WorkingDirectory $installRoot -PassThru -ErrorAction Stop
        $runtime.WaitForExit()
        if ($runtime.ExitCode -ne 0) {
            throw "OrdaX MCP supervisor ended with exit code $($runtime.ExitCode)"
        }
    }
    'Uninstall' {
        $existing = Get-CanonicalScheduledTask -Name $taskName
        Assert-OurTask $existing $lifecycle 'Launch'
        if ($null -ne $existing) {
            Invoke-CanonicalTaskAction -Name $taskName -Action Delete
        }
        Remove-ItemProperty -Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run' -Name 'OrdaX MCP' -ErrorAction SilentlyContinue
        Write-Output 'ORDAX_MCP_LIFECYCLE_UNREGISTERED'
    }
    'Upgrade' {
        # Installation and candidate both use this single canonical updater.
        # A bootstrap outside the installed root is allowed only when its
        # scripts exactly match the separately verified portable DEV archive.
        $installedController = [IO.Path]::GetFullPath($PSCommandPath) -ieq $lifecycle
        if ($installedController) { Assert-InstalledSource }
        else { Assert-InstalledProduct }
        if ($PackageSha256 -cnotmatch '^[0-9a-fA-F]{64}$' -or
            $ExpectedCommit -cnotmatch '^[0-9a-f]{40}$') {
            throw 'Exact portable DEV package SHA-256 and Runtime commit are mandatory'
        }
        if (![IO.Path]::IsPathRooted($PackagePath) -or
            !(Test-Path -LiteralPath $PackagePath -PathType Leaf) -or
            (Split-Path $PackagePath -Leaf) -cne ("OrdaX-MCP-Dev-{0}.zip" -f $ExpectedCommit)) {
            throw 'Portable DEV candidate filename/source is not canonical'
        }
        $source = Get-Item -LiteralPath $PackagePath -ErrorAction Stop
        if (($source.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0 -or
            $source.Length -lt 1000000 -or $source.Length -gt 300000000) {
            throw 'Portable DEV archive path or size invalid'
        }
        if ((Get-OwnerArchiveSha256 -Path $source.FullName) -ine $PackageSha256) {
            throw 'Portable DEV archive differs from verified CI candidate'
        }
        Assert-DevArchive -ArchivePath $source.FullName -Commit $ExpectedCommit
        $bootstrapRoot = ''
        if (!$installedController) {
            $bootstrapRoot = Assert-VerifiedUpgradeBootstrap -ArchivePath $source.FullName -Commit $ExpectedCommit
        }
        # No supervised process may be sacrificed to update the MCP, even if
        # a legacy installed quiesce controller lacked current preflight.
        Invoke-QuiesceRoot -Root $installRoot -VerifiedControllerRoot $bootstrapRoot -PreflightOnly -PreserveVerifiedWorkers
        # The previous Inno DEV attempts remain historical receipts only.
        # A live journal in either schema still forbids overlapping upgrades.
        if (Test-Path -LiteralPath $updatesRoot -PathType Container) {
            foreach ($previous in @(Get-ChildItem -LiteralPath $updatesRoot -Directory -ErrorAction Stop)) {
                $previousJournal = Join-Path $previous.FullName 'journal.json'
                if (!(Test-Path -LiteralPath $previousJournal -PathType Leaf)) { continue }
                $prior = Read-OwnerJsonDocument -Path $previousJournal
                if ($prior.schema -notin @('ordax.mcp-upgrade/1','ordax.mcp-dev-upgrade/2','ordax.mcp-dev-upgrade/3','ordax.mcp-dev-upgrade/4')) {
                    throw "Unknown MCP update journal schema: $($previous.Name)"
                }
                if ($prior.phase -in @('staged','applying')) {
                    throw "Unresolved MCP update must be reconciled: $($previous.Name)"
                }
            }
        }
        $existing = Get-CanonicalScheduledTask -Name $upgradeTaskName
        if ($existing -and $existing.State -eq 'Running') {
            throw 'Canonical MCP upgrade already running'
        }
        if ($existing) {
            $actions = @($existing.Actions)
            if ($actions.Count -ne 1 -or [string]$actions[0].Arguments -notmatch ' -Operation ApplyUpgrade ') {
                throw 'Upgrade task name belongs to another program'
            }
        }
        New-Item -Path $updatesRoot -ItemType Directory -Force | Out-Null
        $id = [guid]::NewGuid().ToString('N')
        $tx = Join-Path $updatesRoot $id
        New-Item -Path $tx -ItemType Directory -ErrorAction Stop | Out-Null
        $staged = Join-Path $tx $source.Name
        Copy-Item -LiteralPath $source.FullName -Destination $staged -ErrorAction Stop
        if ((Get-OwnerArchiveSha256 -Path $staged) -ine $PackageSha256) {
            throw 'Portable DEV archive changed during staging'
        }
        # User-initiated Upgrade prepares all files before the slower scheduled
        # task. The task must only verify their content and activate atomically.
        $expanded = Join-Path $tx 'expanded-runtime'
        try {
            Assert-DevArchive -ArchivePath $staged -Commit $ExpectedCommit -Destination $expanded
            $preparedDigest = Get-PreparedTreeDigest -Root $expanded
        } catch {
            # No published journal or task exists yet for this failed stage.
            Remove-Item -LiteralPath $tx -Recurse -Force -ErrorAction SilentlyContinue
            throw
        }
        $applyScript = Join-Path $tx 'apply.ps1'
        # Use the verified target's lifecycle, not a stale installed copy.
        Copy-Item -LiteralPath (Join-Path $expanded 'ordax-mcp-lifecycle.ps1') -Destination $applyScript -ErrorAction Stop
        $journal = [pscustomobject]@{
            schema = 'ordax.mcp-dev-upgrade/4'; transactionId = $id; phase = 'staged'
            packageName = $source.Name; sha256 = $PackageSha256.ToUpperInvariant()
            targetCommit = $ExpectedCommit; preparedTreeSha256 = $preparedDigest
            updatedAt = ''
        }
        Save-Journal (Join-Path $tx 'journal.json') $journal
        Register-CanonicalTask -Name $upgradeTaskName -Script $applyScript -Operation ApplyUpgrade -WorkingDirectory $tx -TransactionId $id
        Invoke-CanonicalTaskAction -Name $upgradeTaskName -Action Run
        Write-Output ("ORDAX_MCP_DEV_UPGRADE_QUEUED transaction={0} journal={1}" -f $id, (Join-Path $tx 'journal.json'))
    }
    'ReconcileUpgrade' {
        # Only reconcile a stopped pre-activation transaction with the
        # original owner installation still intact; never forge a success.
        # The installed 0.4.8 controller predates this operation. An external
        # controller is pinned to its own independently verified candidate;
        # the interrupted transaction archive is validated separately.
        $installedController = [IO.Path]::GetFullPath($PSCommandPath) -ieq $lifecycle
        if ($installedController) { Assert-InstalledSource }
        else { Assert-InstalledProduct }
        if ($TransactionId -cnotmatch '^[0-9a-f]{32}$') {
            throw 'Invalid interrupted upgrade transaction ID'
        }
        $tx = Join-Path $updatesRoot $TransactionId
        $journalPath = Join-Path $tx 'journal.json'
        $journal = Read-OwnerJsonDocument -Path $journalPath
        if ($journal.schema -notin @('ordax.mcp-dev-upgrade/2','ordax.mcp-dev-upgrade/3','ordax.mcp-dev-upgrade/4') -or
            $journal.transactionId -cne $TransactionId -or
            $journal.phase -notin @('staged','applying') -or
            $journal.targetCommit -cnotmatch '^[0-9a-f]{40}$') {
            throw 'Reconcile requires an exact staged or interrupted DEV transaction'
        }
        if (!$installedController) {
            if ($journal.schema -cne 'ordax.mcp-dev-upgrade/4' -or
                $journal.sha256 -cnotmatch '^[0-9A-F]{64}$' -or
                $journal.packageName -cne ("OrdaX-MCP-Dev-{0}.zip" -f $journal.targetCommit)) {
                throw 'External recovery requires an exact schema-v4 DEV candidate'
            }
            $candidatePackage = Join-Path $tx $journal.packageName
            if (!(Test-Path -LiteralPath $candidatePackage -PathType Leaf) -or
                (Get-OwnerArchiveSha256 -Path $candidatePackage) -cne $journal.sha256) {
                throw 'External recovery candidate archive integrity mismatch'
            }
            Assert-DevArchive -ArchivePath $candidatePackage -Commit $journal.targetCommit
            if (!( [IO.Path]::IsPathRooted($BootstrapPackagePath) ) -or
                $BootstrapPackageSha256 -cnotmatch '^[0-9A-Fa-f]{64}$' -or
                $BootstrapCommit -cnotmatch '^[0-9a-f]{40}$' -or
                !(Test-Path -LiteralPath $BootstrapPackagePath -PathType Leaf) -or
                (Split-Path -Leaf $BootstrapPackagePath) -cne ("OrdaX-MCP-Dev-{0}.zip" -f $BootstrapCommit)) {
                throw 'External recovery requires a separately pinned bootstrap candidate archive'
            }
            if ((Get-OwnerArchiveSha256 -Path $BootstrapPackagePath) -cne $BootstrapPackageSha256) {
                throw 'External recovery bootstrap archive integrity mismatch'
            }
            Assert-DevArchive -ArchivePath $BootstrapPackagePath -Commit $BootstrapCommit
            $verifiedBootstrap = Assert-VerifiedUpgradeBootstrap -ArchivePath $BootstrapPackagePath -Commit $BootstrapCommit
            $journal | Add-Member -NotePropertyName recoveryBootstrapCommit -NotePropertyValue $BootstrapCommit -Force
            $journal | Add-Member -NotePropertyName recoveryBootstrapSha256 -NotePropertyValue $BootstrapPackageSha256 -Force
            if ([IO.Path]::GetFullPath($PSCommandPath) -ine
                [IO.Path]::GetFullPath((Join-Path $verifiedBootstrap 'ordax-mcp-lifecycle.ps1'))) {
                throw 'External recovery controller is not the separately pinned bootstrap lifecycle'
            }
        }
        $upgrade = Get-CanonicalScheduledTask -Name $upgradeTaskName
        if ($upgrade -and $upgrade.State -in @('Running','Queued')) {
            throw 'Cannot reconcile an active canonical upgrade'
        }
        if ($upgrade) {
            # A different pending upgrade must never be reconciled by this ID.
            $actions = @($upgrade.Actions)
            $expectedApply = Join-Path $tx 'apply.ps1'
            if ($actions.Count -ne 1 -or
                [IO.Path]::GetFullPath([string]$actions[0].Execute) -ine $powershell -or
                [string]$actions[0].Arguments -notlike ('*-File "' + $expectedApply + '" -Operation ApplyUpgrade -TransactionId ' + $TransactionId + '*')) {
                throw 'Canonical upgrade task belongs to a different transaction'
            }
        }
        $previous = $installRoot + '.previous-dev'
        $superseded = Join-Path $tx 'superseded-previous-dev'
        $failed = Join-Path $tx 'failed-candidate'
        if ((Test-Path -LiteralPath $superseded) -or (Test-Path -LiteralPath $failed)) {
            throw 'Interrupted upgrade has moved Runtime directories; inspect before reconciliation'
        }
        $installed = Read-OwnerJsonDocument -Path (Join-Path $installRoot 'product-manifest.json')
        if ($installed.product -cne 'OrdaX MCP' -or
            $installed.runtime -cne 'ORDAX Runtime.exe' -or
            $installed.runtime_source_commit -cnotmatch '^[0-9a-f]{40}$' -or
            $installed.runtime_source_commit -ceq $journal.targetCommit -or
            !(Test-Path -LiteralPath $launcher -PathType Leaf)) {
            throw 'Installed Runtime provenance does not prove pre-activation recovery'
        }
        # Prove that the installed source is still the latest committed
        # installation. This is read-only and does not hash previous-dev.
        [void](Get-PreviousCommittedUpgrade -CurrentCommit ([string]$installed.runtime_source_commit))
        $preservedPreviousDev = $false
        if (Test-Path -LiteralPath $previous) {
            $previousItem = Get-Item -LiteralPath $previous -Force -ErrorAction Stop
            if (!$previousItem.PSIsContainer -or
                (($previousItem.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0)) {
                throw 'Pre-existing previous DEV root identity is unsafe'
            }
            # This directory predates activation and remains untouched. The
            # next verified candidate will prove it against its committed ZIP
            # before it may atomically move it into that new transaction.
            $preservedPreviousDev = $true
        }
        $journal.phase = 'recovery-required'
        $journal | Add-Member -NotePropertyName recoveryKind -NotePropertyValue 'pre-activation-timeout' -Force
        $journal | Add-Member -NotePropertyName activationState -NotePropertyValue 'not-started' -Force
        $journal | Add-Member -NotePropertyName installedSourceCommit -NotePropertyValue ([string]$installed.runtime_source_commit) -Force
        $journal | Add-Member -NotePropertyName preservedPreviousDevResidue -NotePropertyValue $preservedPreviousDev -Force
        $journal | Add-Member -NotePropertyName error -NotePropertyValue 'Upgrade task ended before activation; installed source remains the latest committed Runtime; original Runtime intact; pre-existing previous-dev residue was preserved without movement' -Force
        Save-Journal $journalPath $journal
        Write-Output ("ORDAX_MCP_DEV_RECOVERY_RECORDED transaction={0}" -f $TransactionId)
    }
    'ApplyUpgrade' {
        if ($TransactionId -cnotmatch '^[0-9a-f]{32}$') { throw 'Invalid upgrade transaction ID' }
        $tx = Join-Path $updatesRoot $TransactionId
        if ([IO.Path]::GetFullPath($PSCommandPath) -ine (Join-Path $tx 'apply.ps1')) {
            throw 'DEV upgrade executor did not originate from staged transaction'
        }
        $journalPath = Join-Path $tx 'journal.json'
        $journal = Read-OwnerJsonDocument -Path $journalPath
        if ($journal.schema -cne 'ordax.mcp-dev-upgrade/4' -or
            $journal.transactionId -cne $TransactionId -or
            $journal.phase -cne 'staged' -or
            $journal.sha256 -cnotmatch '^[0-9A-F]{64}$' -or
            $journal.preparedTreeSha256 -cnotmatch '^[0-9A-F]{64}$' -or
            $journal.targetCommit -cnotmatch '^[0-9a-f]{40}$' -or
            $journal.packageName -cne ("OrdaX-MCP-Dev-{0}.zip" -f $journal.targetCommit)) {
            throw 'DEV upgrade journal identity, phase or package name invalid'
        }
        $package = Join-Path $tx $journal.packageName
        if ((Get-OwnerArchiveSha256 -Path $package) -cne $journal.sha256) {
            throw 'Portable DEV staged package integrity mismatch'
        }
        # Revalidate archive and every prepared file before changing the
        # installed Runtime or its singleton scheduled owner.
        Assert-DevArchive -ArchivePath $package -Commit $journal.targetCommit
        $expanded = Join-Path $tx 'expanded-runtime'
        if ((Get-PreparedTreeDigest -Root $expanded) -cne $journal.preparedTreeSha256) {
            throw 'Prepared DEV stage changed before activation'
        }
        $journal.phase = 'applying'
        Save-Journal $journalPath $journal
        $previous = $installRoot + '.previous-dev'
        $failed = Join-Path $tx 'failed-candidate'
        $ownerDisabled = $false
        $oldMoved = $false
        $newMoved = $false
        try {
            # No installed files or tasks are touched until the entire ZIP
            # and its exact source commit have passed preflight.
            # Verified prepared tree replaces scheduled-task archive extraction.
            $reconciledPrevious = Move-VerifiedCommittedPreviousRoot -PreviousRoot $previous -TransactionRoot $tx
            if ($null -ne $reconciledPrevious) {
                $journal | Add-Member -NotePropertyName reconciledPreviousDev -NotePropertyValue $reconciledPrevious -Force
                Save-Journal $journalPath $journal
            }
            if (Test-Path -LiteralPath $previous) {
                throw 'Unresolved previous DEV Runtime directory blocks activation'
            }
            if ([IO.Path]::GetPathRoot($expanded) -ine [IO.Path]::GetPathRoot($installRoot)) {
                throw 'DEV Runtime atomic activation requires same volume'
            }
            # Recheck using the already digest-verified controller in the
            # candidate. Old installed controllers may lack -PreflightOnly.
            $preserved = @()
            Invoke-QuiesceRoot -Root $installRoot -VerifiedControllerRoot $expanded -PreflightOnly -PreserveVerifiedWorkers -Snapshot ([ref]$preserved)
            $journal | Add-Member -NotePropertyName preservedWorkers -NotePropertyValue @($preserved) -Force
            Save-Journal $journalPath $journal
            $existing = Get-CanonicalScheduledTask -Name $taskName
            Assert-OurTask $existing $lifecycle 'Launch'
            if ($existing) {
                # The previous task registered PowerShell with its current
                # directory INSIDE $installRoot. Even after the launcher PID
                # exits, that task process can still hold a directory handle
                # and make the atomic directory move fail with ERROR_SHARING_VIOLATION.
                # End only our identity-verified canonical owner task before
                # switching the installation; never terminate unrelated tasks.
                if ($existing.State -eq 'Running') {
                    Invoke-CanonicalTaskAction -Name $taskName -Action End
                    $released = $false
                    for ($attempt = 0; $attempt -lt 6; $attempt++) {
                        $observed = Get-CanonicalScheduledTask -Name $taskName
                        if ($null -eq $observed -or $observed.State -ne 'Running') {
                            $released = $true
                            break
                        }
                        Start-Sleep -Milliseconds 300
                    }
                    if (!$released) {
                        throw 'Canonical MCP owner task did not release its running process'
                    }
                }
                Invoke-CanonicalTaskAction -Name $taskName -Action Disable
                $ownerDisabled = $true
            }
            Invoke-QuiesceRoot -Root $installRoot -VerifiedControllerRoot $expanded -PreserveVerifiedWorkers -ContinuityJournalPath $journalPath
            [IO.Directory]::Move($installRoot,$previous)
            $oldMoved = $true
            [IO.Directory]::Move($expanded,$installRoot)
            $newMoved = $true
            Invoke-RegisterAndLaunch -Root $installRoot
            $healthy = $false
            $launchedAt = [DateTime]::UtcNow
            # Native bootstrap may require up to 10 minutes on a degraded
            # Windows host. Retain another two minutes for Product transport,
            # without accepting local-only readiness as upgrade success.
            $activationClock = [Diagnostics.Stopwatch]::StartNew()
            while ($activationClock.Elapsed.TotalMinutes -lt 12) {
                try {
                    $status = Invoke-RestMethod -Uri 'http://127.0.0.1:8765/readiness' -TimeoutSec 2
                    $manifest = Read-OwnerJsonDocument -Path (Join-Path $installRoot 'product-manifest.json')
                    $ownedLaunchers = @(Get-Process -Name 'ORDAX Runtime' -ErrorAction SilentlyContinue | Where-Object {
                        try { [IO.Path]::GetFullPath([string]$_.Path) -ieq $launcher -and
                              $_.StartTime.ToUniversalTime() -ge $launchedAt.AddSeconds(-5) }
                        catch { $false }
                    })
                    if ($manifest.runtime_source_commit -ceq $journal.targetCommit -and
                        $ownedLaunchers.Count -eq 1 -and
                        $status.local_dispatch_ready -eq $true -and
                        $status.runtime.state -in @('ready','busy') -and
                        $status.runtime.transport_state -eq 'connected' -and
                        $status.runtime.product_dispatch_ready -eq $true) {
                        $healthy = $true
                        break
                    }
                } catch {}
                Start-Sleep -Seconds 2
            }
            if (!$healthy) { throw 'New portable DEV MCP failed local and remote readiness' }
            Invoke-QuiesceRoot -Root $installRoot -PreflightOnly -PreserveVerifiedWorkers -ContinuityJournalPath $journalPath
            $journal.phase = 'committed'
            Save-Journal $journalPath $journal
            # DEV contains no user data under the package root; the identity
            # and grants remain in the existing persistent Owner state.
            # PowerShell Remove-Item can take longer than the 40-minute task
            # deadline when enumerating the private Windows Python tree.
            # Native directory removal is bounded and touches only the old
            # verified package, after successful activation and commit.
            try {
                if (Test-Path -LiteralPath $previous -PathType Container) {
                    if ([IO.Path]::GetFullPath($previous) -ine ($installRoot + '.previous-dev')) {
                        throw 'Committed DEV cleanup path escaped previous root'
                    }
                    if (((Get-Item -LiteralPath $previous -Force).Attributes -band
                          [IO.FileAttributes]::ReparsePoint) -ne 0) {
                        throw 'Committed DEV previous root is a reparse point'
                    }
                    $oldManifest = Read-OwnerJsonDocument -Path (Join-Path $previous 'product-manifest.json')
                    if ($oldManifest.product -cne 'OrdaX MCP' -or
                        $oldManifest.runtime_source_commit -ceq $journal.targetCommit) {
                        throw 'Committed DEV previous root provenance mismatch'
                    }
                    $cleanupStart = [Diagnostics.ProcessStartInfo]::new()
                    $cleanupStart.FileName = Join-Path $env:SystemRoot 'System32\cmd.exe'
                    $cleanupStart.Arguments = '/d /c rmdir /s /q "' + $previous + '"'
                    $cleanupStart.UseShellExecute = $false
                    $cleanupStart.CreateNoWindow = $true
                    $cleanupProcess = [Diagnostics.Process]::Start($cleanupStart)
                    if ($null -eq $cleanupProcess) { throw 'Committed DEV cleanup process unavailable' }
                    try {
                        if (!$cleanupProcess.WaitForExit(120000)) {
                            $cleanupProcess.Kill()
                            [void]$cleanupProcess.WaitForExit(5000)
                            throw 'Committed DEV cleanup exceeded 120-second bound'
                        }
                        if ($cleanupProcess.ExitCode -ne 0 -or
                            (Test-Path -LiteralPath $previous)) {
                            throw 'Committed DEV previous root could not be fully removed'
                        }
                    } finally { $cleanupProcess.Dispose() }
                }
            } catch { Write-Warning "DEV cleanup after committed activation failed: $($_.Exception.Message)" }
            $supersededPrevious = Join-Path $tx 'superseded-previous-dev'
            if (Test-Path -LiteralPath $supersededPrevious -PathType Container) {
                $cleanupState = 'deferred'
                try {
                    $expectedArchive = [IO.Path]::GetFullPath((Join-Path $tx 'superseded-previous-dev'))
                    if ([IO.Path]::GetFullPath($supersededPrevious) -ine $expectedArchive -or
                        (([IO.File]::GetAttributes($supersededPrevious) -band [IO.FileAttributes]::ReparsePoint) -ne 0)) {
                        throw 'Superseded previous DEV root identity changed'
                    }
                    $cleanupStart = [Diagnostics.ProcessStartInfo]::new()
                    $cleanupStart.FileName = Join-Path $env:SystemRoot 'System32\cmd.exe'
                    $cleanupStart.Arguments = '/d /c rmdir /s /q "' + $supersededPrevious + '"'
                    $cleanupStart.UseShellExecute = $false
                    $cleanupStart.CreateNoWindow = $true
                    $cleanupProcess = [Diagnostics.Process]::Start($cleanupStart)
                    if ($null -eq $cleanupProcess) { throw 'Superseded previous DEV cleanup process unavailable' }
                    try {
                        if (!$cleanupProcess.WaitForExit(120000)) {
                            $cleanupProcess.Kill()
                            [void]$cleanupProcess.WaitForExit(5000)
                            throw 'Superseded previous DEV cleanup exceeded 120-second bound'
                        }
                        if ($cleanupProcess.ExitCode -ne 0 -or (Test-Path -LiteralPath $supersededPrevious)) {
                            throw 'Superseded previous DEV cleanup could not be completed'
                        }
                        $cleanupState = 'removed'
                    } finally { $cleanupProcess.Dispose() }
                } catch {
                    Write-Warning "Superseded previous DEV cleanup deferred: $($_.Exception.Message)"
                }
                $journal | Add-Member -NotePropertyName reconciledPreviousDevCleanup -NotePropertyValue $cleanupState -Force
                try { Save-Journal $journalPath $journal }
                catch { Write-Warning 'Superseded previous DEV cleanup receipt could not be persisted' }
            }
            # Collection is post-commit maintenance, never part of rollback.
            # Reuse the installed package's generation implementation and its
            # existing exclusive launch fence. A busy fence defers cleanup.
            try {
                $gcStart = [Diagnostics.ProcessStartInfo]::new()
                $gcStart.FileName = Join-Path $installRoot 'runtime\python.exe'
                $gcStart.Arguments = '-B -m ordax_dev_agent.persistent_worker_generation --collect-unused'
                $gcStart.WorkingDirectory = $updatesRoot
                $gcStart.UseShellExecute = $false
                $gcStart.CreateNoWindow = $true
                $gc = [Diagnostics.Process]::Start($gcStart)
                if ($null -eq $gc) { throw 'Worker generation collection unavailable' }
                try {
                    if (!$gc.WaitForExit(120000)) {
                        $gc.Kill()
                        [void]$gc.WaitForExit(5000)
                        throw 'Worker generation collection exceeded deadline'
                    }
                    if ($gc.ExitCode -ne 0) { throw 'Worker generation collection deferred' }
                } finally { $gc.Dispose() }
            } catch { Write-Warning "DEV worker generation cleanup deferred: $($_.Exception.Message)" }
            Write-Output "ORDAX_MCP_DEV_RUNTIME_ACTIVATED commit=$($journal.targetCommit)"
        } catch {
            $failure = $_.Exception.Message
            if ($oldMoved) {
                try {
                    if ($newMoved) {
                        $running = Get-CanonicalScheduledTask -Name $taskName
                        if ($running) { Invoke-CanonicalTaskAction -Name $taskName -Action Disable }
                        # Rollback never sacrifices workers that were preserved at activation.
                        Invoke-QuiesceRoot -Root $installRoot -PreserveVerifiedWorkers
                        if (Test-Path -LiteralPath $failed) {
                            throw 'Previously failed DEV candidate directory exists'
                        }
                        [IO.Directory]::Move($installRoot,$failed)
                    }
                    if (!(Test-Path -LiteralPath $previous -PathType Container)) {
                        throw 'Verified previous DEV Runtime root unavailable for rollback'
                    }
                    [IO.Directory]::Move($previous,$installRoot)
                    Invoke-RegisterAndLaunch -Root $installRoot
                    # Verify preserved receipts with the verified transaction controller.
                    # The restored version may predate the continuity parameters.
                    if (Test-Path -LiteralPath $failed -PathType Container) {
                        Invoke-QuiesceRoot -Root $installRoot -VerifiedControllerRoot $failed -PreflightOnly -PreserveVerifiedWorkers -ContinuityJournalPath $journalPath
                    }
                } catch {
                    $failure += "; DEV rollback failed: $($_.Exception.Message)"
                }
            } elseif ($ownerDisabled) {
                try {
                    Invoke-CanonicalTaskAction -Name $taskName -Action Enable
                    Invoke-CanonicalTaskAction -Name $taskName -Action Run
                } catch { $failure += "; DEV owner resume failed: $($_.Exception.Message)" }
            }
            $journal.phase = 'recovery-required'
            $journal | Add-Member -NotePropertyName error -NotePropertyValue $failure -Force
            Save-Journal $journalPath $journal
            throw $failure
        }
    }
}
