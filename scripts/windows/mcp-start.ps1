param(
    [switch]$Reinstall
)

$ErrorActionPreference = "Stop"
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$venv = Join-Path $repoRoot ".venv"
$python = Join-Path $venv "Scripts\python.exe"

if (-not (Test-Path $python)) {
    Write-Host "Creating virtual environment..."
    python -m venv $venv
}

$needsInstall = $Reinstall

if (-not $needsInstall) {
    & $python -c "from mcp.server.fastmcp import FastMCP; import ordax_dev_agent.product_mcp_server; print('OrdaX MCP dependencies OK')" 2>$null
    if ($LASTEXITCODE -ne 0) {
        $needsInstall = $true
    }
}

if ($needsInstall) {
    Write-Host "Installing OrdaX MCP development dependencies..."
    & $python -m pip install --upgrade pip
    & $python -m pip install -e $repoRoot --upgrade

    if ($LASTEXITCODE -ne 0) {
        throw "Failed to install OrdaX MCP development dependencies."
    }

    & $python -c "from mcp.server.fastmcp import FastMCP; import ordax_dev_agent.product_mcp_server; print('OrdaX MCP dependencies OK')"
    if ($LASTEXITCODE -ne 0) {
        throw "OrdaX MCP dependency validation failed after installation."
    }
}

Write-Host "Starting canonical OrdaX MCP..."
& $python -m ordax_dev_agent.product_mcp_server
exit $LASTEXITCODE
