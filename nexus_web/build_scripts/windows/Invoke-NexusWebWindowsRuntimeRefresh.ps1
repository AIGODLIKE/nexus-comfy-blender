# Nexus UI Web Windows runtime refresh and validation helper.
# INTENTIONAL_KEEP: standalone developer entry point for manual Windows refreshes.

[CmdletBinding()]
param(
    [string]$CefRoot = "",
    [string]$VulkanSdk = "",
    [string]$Python = "",
    [string]$VsInstallPath = "",
    [switch]$Clean,
    [switch]$SkipBuild,
    [switch]$SkipPublish,
    [switch]$SkipGate,
    [switch]$NoForceNative
)

$ErrorActionPreference = "Stop"
$OutputEncoding = [System.Text.UTF8Encoding]::new()
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new()
[Console]::InputEncoding = [System.Text.UTF8Encoding]::new()
$env:PYTHONIOENCODING = "utf-8"

$ScriptDir = Split-Path -Parent $PSCommandPath
$BuildScriptsRoot = Split-Path -Parent $ScriptDir
$WebRoot = Split-Path -Parent $BuildScriptsRoot
$NexusRoot = Split-Path -Parent $WebRoot
$LabRoot = Join-Path $NexusRoot "CEF\Win"
$LocalInstallScript = Join-Path $BuildScriptsRoot "delivery\install_local_runtime.py"
$GateScript = Join-Path $NexusRoot "qa\gate\verify.py"

function Write-Step {
    param([string]$Text)
    Write-Host ""
    Write-Host ("==> " + $Text)
}

function Merge-PathEntries {
    param([string[]]$Values)
    $seen = New-Object "System.Collections.Generic.HashSet[string]" ([StringComparer]::OrdinalIgnoreCase)
    $entries = New-Object "System.Collections.Generic.List[string]"
    foreach ($value in $Values) {
        if ([string]::IsNullOrWhiteSpace($value)) {
            continue
        }
        foreach ($entry in ($value -split ";")) {
            $trimmed = $entry.Trim()
            if ([string]::IsNullOrWhiteSpace($trimmed)) {
                continue
            }
            if ($seen.Add($trimmed)) {
                [void]$entries.Add($trimmed)
            }
        }
    }
    return ($entries -join ";")
}

function Refresh-ProcessPath {
    $userPath = [Environment]::GetEnvironmentVariable("Path", "User")
    $machinePath = [Environment]::GetEnvironmentVariable("Path", "Machine")
    $env:Path = Merge-PathEntries @($userPath, $machinePath, $env:Path)
}

function Require-Command {
    param([string]$Name)
    $command = Get-Command $Name -ErrorAction SilentlyContinue
    if ($null -eq $command) {
        throw "$Name not found on PATH."
    }
    Write-Host ("- " + $Name + ": " + $command.Source)
    return $command
}

function Get-ToolVersion {
    param([string]$Name)
    $output = & $Name --version
    $exitCode = $LASTEXITCODE
    if ($exitCode -ne 0) {
        throw "$Name --version failed, exit code $exitCode."
    }
    $version = ($output -join [Environment]::NewLine).Trim()
    if ([string]::IsNullOrWhiteSpace($version)) {
        throw "$Name --version returned no output."
    }
    return $version
}

function Resolve-VsInstallPath {
    if (-not [string]::IsNullOrWhiteSpace($VsInstallPath)) {
        return $VsInstallPath
    }
    $vswhere = Join-Path ${env:ProgramFiles(x86)} "Microsoft Visual Studio\Installer\vswhere.exe"
    if (-not (Test-Path $vswhere)) {
        throw "vswhere.exe not found. Install Visual Studio 2022 with the C++ workload."
    }
    $path = & $vswhere -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
    if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($path)) {
        throw "Visual Studio 2022 C++ toolchain not found."
    }
    return ([string]$path).Trim()
}

function Enter-VsDevShell {
    if (Get-Command cl.exe -ErrorAction SilentlyContinue) {
        return
    }
    $installPath = Resolve-VsInstallPath
    $devCmd = Join-Path $installPath "Common7\Tools\VsDevCmd.bat"
    if (-not (Test-Path $devCmd)) {
        throw "Visual Studio Developer Command Prompt launcher not found: $devCmd"
    }
    $envLines = & cmd.exe /s /c "`"$devCmd`" -arch=x64 -host_arch=x64 >nul && set"
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to load Visual Studio developer environment."
    }
    $importedNames = New-Object "System.Collections.Generic.HashSet[string]" ([StringComparer]::OrdinalIgnoreCase)
    foreach ($line in $envLines) {
        $separator = $line.IndexOf("=")
        if ($separator -le 0) {
            continue
        }
        $name = $line.Substring(0, $separator)
        $value = $line.Substring($separator + 1)
        if (-not $importedNames.Add($name)) {
            continue
        }
        [Environment]::SetEnvironmentVariable($name, $value, "Process")
    }
    if (-not (Get-Command cl.exe -ErrorAction SilentlyContinue)) {
        throw "cl.exe not found after loading Visual Studio developer environment."
    }
}

function Resolve-Python {
    if (-not [string]::IsNullOrWhiteSpace($Python)) {
        return $Python
    }
    $repoPython = Join-Path $NexusRoot ".venv\Scripts\python.exe"
    if (Test-Path $repoPython) {
        return $repoPython
    }
    return "python"
}

if ([string]::IsNullOrWhiteSpace($CefRoot)) {
    $CefRoot = Join-Path $LabRoot "cef_windows_x64"
}
if ([string]::IsNullOrWhiteSpace($VulkanSdk)) {
    $VulkanSdk = $env:VULKAN_SDK
    if ([string]::IsNullOrWhiteSpace($VulkanSdk)) {
        $VulkanSdk = [Environment]::GetEnvironmentVariable("VULKAN_SDK", "Machine")
    }
    if ([string]::IsNullOrWhiteSpace($VulkanSdk)) {
        $VulkanSdk = "C:\VulkanSDK\1.4.350.0"
    }
}
$Python = Resolve-Python

Write-Step "Refresh process environment"
Refresh-ProcessPath
Enter-VsDevShell

Write-Step "Check required tools"
Require-Command "node.exe" | Out-Null
Require-Command "npm.cmd" | Out-Null
Require-Command "cmake.exe" | Out-Null
Require-Command "ninja.exe" | Out-Null
Require-Command "cl.exe" | Out-Null
Write-Host ("- Python: " + $Python)
Write-Host ("- Node version: " + (Get-ToolVersion "node.exe"))
Write-Host ("- npm version: " + (Get-ToolVersion "npm.cmd"))

Write-Step "Check runtime inputs"
if (-not (Test-Path (Join-Path $CefRoot "Release\libcef.dll"))) {
    throw "CEF Release\libcef.dll not found under: $CefRoot"
}
if (-not (Test-Path (Join-Path $VulkanSdk "Include\vulkan\vulkan.h"))) {
    throw "Vulkan header not found under: $VulkanSdk"
}
if (-not (Test-Path (Join-Path $VulkanSdk "Lib\vulkan-1.lib"))) {
    throw "Vulkan import lib not found under: $VulkanSdk"
}
Write-Host ("- CefRoot: " + $CefRoot)
Write-Host ("- VulkanSdk: " + $VulkanSdk)

if ($SkipBuild -xor $SkipPublish) {
    throw "Windows build and publication are one formal transaction; -SkipBuild and -SkipPublish must be used together."
}

if (-not $SkipBuild) {
    Write-Step "Build and publish the formal Windows runtime transaction"
    $installArgs = @(
        $LocalInstallScript,
        "--config", "Release",
        "--cef-root", $CefRoot,
        "--vulkan-sdk", $VulkanSdk,
        "--vs-root", (Resolve-VsInstallPath),
        "--run-windows-smoke"
    )
    if ($Clean) {
        $installArgs += "--clean-build"
    }
    & $Python @installArgs
    if ($LASTEXITCODE -ne 0) {
        throw "Formal Windows runtime transaction failed, exit code $LASTEXITCODE."
    }
}

if (-not $SkipGate) {
    Write-Step "Run full gate"
    if (-not $NoForceNative) {
        $env:GATE_FORCE_NATIVE = "1"
    }
    & $Python $GateScript full
    if ($LASTEXITCODE -ne 0) {
        throw "Full gate failed, exit code $LASTEXITCODE."
    }
}

Write-Step "Done"
