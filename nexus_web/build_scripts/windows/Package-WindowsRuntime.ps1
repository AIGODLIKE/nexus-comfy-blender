# Nexus UI Web Windows runtime package builder.
# INTENTIONAL_KEEP: standalone developer entry point for manual Windows packaging.

$ErrorActionPreference = "Stop"

$Utf8NoBom = New-Object System.Text.UTF8Encoding($false)
[Console]::OutputEncoding = $Utf8NoBom
$OutputEncoding = $Utf8NoBom

$ScriptDir = Split-Path -Parent $PSCommandPath
$BuildScriptsRoot = Split-Path -Parent $ScriptDir
$WebRoot = Split-Path -Parent $BuildScriptsRoot
$NexusRoot = Split-Path -Parent $WebRoot
$Python = Join-Path $NexusRoot ".venv\Scripts\python.exe"

if (-not (Test-Path $Python)) {
    $Python = "python"
}

& $Python (Join-Path $ScriptDir "package_runtime.py") @args
exit $LASTEXITCODE
