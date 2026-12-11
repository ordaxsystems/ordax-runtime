[CmdletBinding()]
param(
    [string]$OutputDirectory = "",
    [string]$PythonVersion = "3.12.10",
    [string]$InnoCompilerPath = "C:\Users\ordax\AppData\Local\Programs\Inno Setup 6\ISCC.exe"
)
$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest
$root = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path

# BuildTools is installed on the owner PC, but cl.exe is not globally on PATH.
# Import the canonical x64 VS developer environment into this PowerShell process.
$vsWhere = "C:\Program Files (x86)\Microsoft Visual Studio\Installer\vswhere.exe"
if (-not (Test-Path -LiteralPath $vsWhere -PathType Leaf)) {
    throw "Visual Studio Installer vswhere.exe is missing"
}
$vsInstall = (& $vsWhere -latest -products "*" -property installationPath).Trim()
if ($LASTEXITCODE -ne 0 -or -not $vsInstall) { throw "Visual Studio Build Tools installation was not found" }
$vsDevCmd = Join-Path $vsInstall "Common7\Tools\VsDevCmd.bat"
if (-not (Test-Path -LiteralPath $vsDevCmd -PathType Leaf)) { throw "Visual Studio VsDevCmd.bat is missing: $vsDevCmd" }
$environmentCommand = 'call "' + $vsDevCmd + '" -arch=x64 -host_arch=x64 >nul && set'
$environmentLines = @(& cmd.exe /d /c $environmentCommand)
if ($LASTEXITCODE -ne 0) { throw "Visual Studio x64 developer environment initialization failed: $LASTEXITCODE" }
foreach ($line in $environmentLines) {
    $separator = $line.IndexOf('=')
    if ($separator -le 0) { continue }
    $name = $line.Substring(0,$separator)
    if ($name -match '^[A-Za-z_][A-Za-z0-9_]*$') {
        [Environment]::SetEnvironmentVariable($name,$line.Substring($separator + 1),'Process')
    }
}
if (-not (Get-Command cl.exe -ErrorAction SilentlyContinue)) {
    throw "Visual Studio x64 developer environment did not expose cl.exe"
}

$sourceCommit = (& git -C $root rev-parse HEAD).Trim()
if ($LASTEXITCODE -ne 0 -or $sourceCommit -cnotmatch '^[0-9a-f]{40}$') { throw "Forge MCP source commit required" }
$dirty = @(& git -C $root status --porcelain --untracked-files=all)
if ($LASTEXITCODE -ne 0 -or $dirty.Count -ne 0) { throw "Forge MCP source must be clean before packaging" }
if ($PythonVersion -cnotmatch '^\d+\.\d+\.\d+$') { throw "Pinned embedded Python version invalid" }
foreach ($tool in @('cl.exe')) { if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) { throw "Visual Studio x64 developer environment required: $tool" } }
if (-not (Test-Path -LiteralPath $InnoCompilerPath -PathType Leaf)) { throw "Pinned Inno Setup compiler is missing: $InnoCompilerPath" }
if (-not $OutputDirectory) { $OutputDirectory = Join-Path $root "dist\forge-mcp" }
$build = Join-Path $root "build\forge-mcp"
$stage = Join-Path $build "stage"
$runtime = Join-Path $stage "runtime"
$cache = Join-Path $build "cache"
$site = Join-Path $runtime "Lib\site-packages"
Remove-Item -LiteralPath $stage -Recurse -Force -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force -Path $runtime,$site,$cache,$OutputDirectory | Out-Null

# Reuse the repository's hash-pinned Python.org embeddable runtime.
$zip = & (Join-Path $PSScriptRoot 'get-locked-embedded-python.ps1') -CacheRoot $cache -PythonVersion $PythonVersion
if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $zip -PathType Leaf)) { throw "Pinned embedded Python archive unavailable" }
Expand-Archive -LiteralPath $zip -DestinationPath $runtime -Force
$stdlib = Get-ChildItem $runtime -Filter "python*.zip" | Select-Object -First 1
$pth = Get-ChildItem $runtime -Filter "python*._pth" | Select-Object -First 1
if (-not $stdlib -or -not $pth) { throw "Private CPython embedded runtime incomplete" }
@($stdlib.Name, ".", "Lib", "Lib\site-packages", "import site") | Set-Content $pth.FullName -Encoding ascii

# Install the exact Windows runtime dependency lock; no build backend or
# Platform checkout is involved in this local-only stdio product.
$hostPython = (Get-Command python.exe -ErrorAction Stop).Source
$packageVersion = & $hostPython -c "import sys,tomllib; print(tomllib.load(open(sys.argv[1],'rb'))['project']['version'])" (Join-Path $root "pyproject.toml")
if ($LASTEXITCODE -ne 0 -or $packageVersion -cnotmatch '^\d+\.\d+\.\d+$') { throw "Invalid Forge MCP package version" }
$dependencyLock = Join-Path $root "packaging\windows\forge-mcp-requirements.lock.txt"
if (-not (Test-Path -LiteralPath $dependencyLock -PathType Leaf)) { throw "Forge MCP dependency lock is missing" }
& $hostPython -m pip install --disable-pip-version-check --no-compile --no-deps --only-binary=:all: --target $site -r $dependencyLock
if ($LASTEXITCODE -ne 0) { throw "Forge MCP locked dependency installation failed" }

foreach ($package in @("ordax_dev_agent","mcp_blender_unity","ordax_core","ordax_connector")) {
    $packageSource = Join-Path $root $package
    $packageTarget = Join-Path $site $package
    New-Item -ItemType Directory -Force -Path $packageTarget | Out-Null
    Get-ChildItem -LiteralPath $packageSource -Force |
        Copy-Item -Destination $packageTarget -Recurse -Force
}
Get-ChildItem -LiteralPath $site -Directory -Filter "__pycache__" -Recurse -Force |
    Remove-Item -Recurse -Force
Get-ChildItem -LiteralPath $site -File -Recurse -Force |
    Where-Object { $_.Extension -in @(".pyc",".pyo") } |
    Remove-Item -Force

# Supply distribution metadata without a build-system install. Only the
# forge-mcp console entrypoint is published into the private runtime.
$distInfo = Join-Path $site ("ordax_runtime-" + $packageVersion + ".dist-info")
New-Item -ItemType Directory -Force -Path $distInfo | Out-Null
$metadata = @(
    "Metadata-Version: 2.1",
    "Name: ordax-runtime",
    "Version: $packageVersion",
    "Summary: Forge MCP local stdio Runtime",
    "Requires-Python: >=3.11",
    ""
) -join [Environment]::NewLine
$entryPoints = @(
    "[console_scripts]",
    "forge-mcp = ordax_dev_agent.mcp_server:main",
    ""
) -join [Environment]::NewLine
$topLevel = @("ordax_dev_agent","mcp_blender_unity","ordax_core","ordax_connector","") -join [Environment]::NewLine
[IO.File]::WriteAllText((Join-Path $distInfo "METADATA"),$metadata,[Text.UTF8Encoding]::new($false))
[IO.File]::WriteAllText((Join-Path $distInfo "entry_points.txt"),$entryPoints,[Text.UTF8Encoding]::new($false))
[IO.File]::WriteAllText((Join-Path $distInfo "top_level.txt"),$topLevel,[Text.UTF8Encoding]::new($false))

& $hostPython (Join-Path $root "scripts\windows\prune-forge-mcp-package.py") $site
if ($LASTEXITCODE -ne 0) { throw "Forge MCP local-only package pruning failed" }

# Compile a console-subsystem stdio forwarder. It inherits the MCP host's
# stdin/stdout/stderr and launches only the local Python module.
$launcher = Join-Path $stage "forge-mcp.exe"
$launcherObject = Join-Path $build "forge_mcp_launcher.obj"
& cl.exe /nologo /O2 /W4 /MT /DUNICODE /D_UNICODE "/Fo:$launcherObject" "/Fe:$launcher" (Join-Path $root "packaging\windows\forge_mcp_launcher.c") /link /SUBSYSTEM:CONSOLE
if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $launcher -PathType Leaf)) { throw "Forge MCP stdio launcher compilation failed" }

# Package only the local stdio server and the existing Runtime capabilities.
New-Item -ItemType Directory -Force -Path (Join-Path $stage "docs"),(Join-Path $stage "config"),(Join-Path $stage "scripts") | Out-Null
Copy-Item (Join-Path $root "docs\FORGE-MCP.md") (Join-Path $stage "docs\FORGE-MCP.md")
Copy-Item (Join-Path $root "config\forge-mcp.example.json") (Join-Path $stage "config\forge-mcp.example.json")
Copy-Item (Join-Path $root "scripts\mcp_smoke.py") (Join-Path $stage "scripts\mcp_smoke.py")
Copy-Item (Join-Path $root "scripts\windows\migrate-forge-mcp.ps1") (Join-Path $stage "scripts\migrate-forge-mcp.ps1")
Copy-Item (Join-Path $root "scripts\windows\ordax-upgrade-quiesce.ps1") (Join-Path $stage "scripts\ordax-upgrade-quiesce.ps1")

$privatePython = Join-Path $runtime "python.exe"
& $privatePython -B -c "from ordax_dev_agent.mcp_server import mcp, registry; assert mcp.name == 'Forge MCP'; c=registry().config; assert c.product_mcp_url is None and c.product_wake_enabled is False; print('FORGE_MCP_LOCAL_RUNTIME_IMPORT=PASS')"
if ($LASTEXITCODE -ne 0) { throw "Forge MCP local-only runtime import failed" }
$workerJson = & $privatePython -B -m ordax_dev_agent.persistent_worker_generation --inventory $runtime
if ($LASTEXITCODE -ne 0) { throw "Forge MCP persistent worker inventory failed" }
$worker = ($workerJson -join "`n") | ConvertFrom-Json

$packageVersion = & $hostPython -c "import sys,tomllib; print(tomllib.load(open(sys.argv[1],'rb'))['project']['version'])" (Join-Path $root "pyproject.toml")
if ($LASTEXITCODE -ne 0 -or $packageVersion -cnotmatch '^\d+\.\d+\.\d+$') { throw "Invalid Forge MCP package version" }
$manifest = [ordered]@{
    schema = "forge.mcp-windows/1"
    product = "Forge MCP"
    version = $packageVersion
    runtime_version = $packageVersion
    runtime_source_commit = $sourceCommit
    entrypoint = "forge-mcp.exe"
    transport = "stdio"
    authentication = "none"
    account_authority = "none"
    remote_endpoint = $null
    scheduled_task = $false
    startup = "mcp-host-managed-stdio"
    state_root = "%LOCALAPPDATA%\OrdaX\DevAgent"
    persistent_worker = $worker
    signed_public_release = $false
}
$manifest | ConvertTo-Json -Depth 9 | Set-Content (Join-Path $stage "product-manifest.json") -Encoding UTF8

# Test the exact staged launcher and package before creating an installer.
& $privatePython -B (Join-Path $stage "scripts\mcp_smoke.py") --launcher $launcher
if ($LASTEXITCODE -ne 0) { throw "Staged Forge MCP stdio smoke test failed" }

# Runtime imports above create bytecode caches; keep the redistributable deterministic.
Get-ChildItem -LiteralPath $runtime -Directory -Filter "__pycache__" -Recurse -Force |
    Remove-Item -Recurse -Force
Get-ChildItem -LiteralPath $runtime -File -Recurse -Force |
    Where-Object { $_.Extension -in @(".pyc",".pyo") } |
    Remove-Item -Force

$installerVersion = $packageVersion.Trim()
& $InnoCompilerPath /Qp "/DStageDir=$stage" "/DAppVersion=$installerVersion" "/DOutputDir=$OutputDirectory" (Join-Path $root "packaging\windows\forge-mcp.iss")
if ($LASTEXITCODE -ne 0) { throw "Forge MCP Inno Setup compilation failed" }
$installer = Join-Path $OutputDirectory "Forge-MCP-Setup-$installerVersion-x64.exe"
if (-not (Test-Path -LiteralPath $installer -PathType Leaf)) { throw "Forge MCP installer artifact missing" }
$hash = (Get-FileHash -LiteralPath $installer -Algorithm SHA256).Hash.ToLowerInvariant()
Write-Output "FORGE_MCP_INSTALLER=$installer"
Write-Output "FORGE_MCP_INSTALLER_SHA256=$hash"
Write-Output "FORGE_MCP_SOURCE_COMMIT=$sourceCommit"
Write-Output "FORGE_MCP_AUTHENTICATION=NONE"
Write-Output "FORGE_MCP_TRANSPORT=STDIO"
Write-Output "FORGE_MCP_SCHEDULED_TASK=NONE (stdio is MCP-host managed)"