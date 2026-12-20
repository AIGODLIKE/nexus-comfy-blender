# Nexus UI Web Windows CEF runtime build.
# Run in "Developer PowerShell for VS 2022".

[CmdletBinding()]
param(
    [string]$CefRoot = "",
    [string]$BuildRoot = "",
    [string]$InstallRoot = "",
    [string]$LogRoot = "",
    [string]$ResultRoot = "",
    [ValidateSet("Debug", "Release")]
    [string]$Config = "Release",
    [string]$Python = "",
    [string]$SourceIdentityPath = "",
    [string]$ExternalInputsPath = "",
    [ValidateRange(1, 64)]
    [int]$BuildParallelism = 2,
    [switch]$NoInstall,
    [switch]$SkipSmoke,
    [switch]$CheckContracts,
    [switch]$Clean
)

$ErrorActionPreference = "Stop"

$Utf8NoBom = New-Object System.Text.UTF8Encoding($false)
$ScriptDir = Split-Path -Parent $PSCommandPath
$BuildScriptsRoot = Split-Path -Parent $ScriptDir
$WebRoot = Split-Path -Parent $BuildScriptsRoot
$NexusRoot = Split-Path -Parent $WebRoot
$LabRoot = Join-Path $NexusRoot "CEF\Win"
if ([string]::IsNullOrWhiteSpace($CefRoot)) {
    $CefRoot = Join-Path $LabRoot "cef_windows_x64"
}
$SourceRoot = Join-Path $WebRoot "cef\helper_src\windows\runtime"
$SourceRootCMake = $SourceRoot.Replace("\", "/")
$CefRootCMake = $CefRoot.Replace("\", "/")

if ([string]::IsNullOrWhiteSpace($BuildRoot)) {
    $BuildRoot = Join-Path $LabRoot "nexus_web_ui_runtime_build"
}
if ([string]::IsNullOrWhiteSpace($InstallRoot)) {
    $InstallRoot = Join-Path $BuildRoot "install\nexus_web_ui_runtime"
}
if ([string]::IsNullOrWhiteSpace($LogRoot)) {
    $LogRoot = Join-Path $LabRoot "test\logs\build"
}
if ([string]::IsNullOrWhiteSpace($ResultRoot)) {
    $ResultRoot = Join-Path $LabRoot "test\results\nexus_web_ui_runtime"
}
if ([string]::IsNullOrWhiteSpace($Python)) {
    $Python = Join-Path $NexusRoot ".venv\Scripts\python.exe"
    if (-not (Test-Path $Python)) {
        $Python = "python"
    }
}
$SmokeCefRoot = Join-Path $ResultRoot "cef_root"
$SmokeCacheRoot = Join-Path $SmokeCefRoot "process_cache"
$SmokeResourceRoot = Join-Path $ResultRoot "resource_smoke"
$SmokeAckFile = Join-Path $ResultRoot "control_ack.log"
$SmokeStdout = Join-Path $ResultRoot "helper.stdout.log"
$SmokeStderr = Join-Path $ResultRoot "helper.stderr.log"
$BuildLog = Join-Path $LogRoot "nexus_web_ui_runtime_build.log"
$HelperLog = Join-Path $ResultRoot "nexus_web_ui_runtime.log"
$HelperJson = Join-Path $ResultRoot "nexus_web_ui_runtime.json"
$BuiltExe = Join-Path $BuildRoot ($Config + "\NexusWebUIRuntime.exe")
$InstalledExe = Join-Path $InstallRoot "NexusWebUIRuntime.exe"
$BuildProof = Join-Path $InstallRoot "nexus_web_ui_runtime_build_proof.json"
$PackageScript = Join-Path $ScriptDir "package_runtime.py"
$BuildProofScript = Join-Path $ScriptDir "build_proof.py"
$ContractGenerator = Join-Path $BuildScriptsRoot "generators\native_contracts.py"
$EmbeddedSourceGenerator = Join-Path $BuildScriptsRoot "generators\embedded_sources.py"
$HelperProtocolGenerator = Join-Path $BuildScriptsRoot "generators\helper_protocols.py"
$SmokeScript = Join-Path $ScriptDir "helper_smoke.py"

New-Item -ItemType Directory -Force -Path $LogRoot | Out-Null
if (-not $SkipSmoke) {
    New-Item -ItemType Directory -Force -Path $ResultRoot | Out-Null
    New-Item -ItemType Directory -Force -Path $SmokeCefRoot | Out-Null
    New-Item -ItemType Directory -Force -Path $SmokeCacheRoot | Out-Null
    New-Item -ItemType Directory -Force -Path $SmokeResourceRoot | Out-Null
}
if (-not $NoInstall) {
    New-Item -ItemType Directory -Force -Path $InstallRoot | Out-Null
}

function Add-Log {
    param([string]$Text = "")
    Write-Host $Text
    [System.IO.File]::AppendAllText($BuildLog, $Text + [Environment]::NewLine, $Utf8NoBom)
}

function Wait-File {
    param(
        [string]$Path,
        [int]$TimeoutMs = 5000
    )
    $deadline = (Get-Date).AddMilliseconds($TimeoutMs)
    while ((Get-Date) -lt $deadline) {
        if (Test-Path $Path) {
            return $true
        }
        Start-Sleep -Milliseconds 100
    }
    return (Test-Path $Path)
}

function Invoke-SmokeHelper {
    $smokeArgs = @(
        "-m",
        "nexus_web.build_scripts.windows.helper_smoke",
        $InstalledExe,
        $ResultRoot,
        $SmokeCefRoot,
        $SmokeCacheRoot,
        $SmokeAckFile,
        $SmokeStdout,
        $SmokeStderr,
        $SmokeResourceRoot
    )
    $previousErrorActionPreference = $ErrorActionPreference
    Push-Location $NexusRoot
    try {
        $ErrorActionPreference = "Continue"
        $output = & $Python @smokeArgs 2>&1
        $status = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previousErrorActionPreference
        Pop-Location
    }
    foreach ($line in $output) {
        Add-Log ([string]$line)
    }
    if ($status -ne 0) {
        Add-Log "ERROR: helper frame smoke failed."
        exit $status
    }
}
foreach ($path in @(
    $BuildLog,
    $HelperLog,
    $HelperJson,
    $SmokeAckFile,
    $SmokeStdout,
    $SmokeStderr
)) {
    if (Test-Path $path) {
        Remove-Item $path -Force
    }
}

Add-Log "Nexus UI Web Windows CEF runtime"
Add-Log ("Time: " + (Get-Date -Format "yyyy-MM-dd HH:mm:ss"))
Add-Log ""
Add-Log ("- NexusRoot: " + $NexusRoot)
Add-Log ("- LabRoot: " + $LabRoot)
Add-Log ("- CefRoot: " + $CefRoot)
Add-Log ("- SourceRoot: " + $SourceRoot)
Add-Log ("- BuildRoot: " + $BuildRoot)
Add-Log ("- InstallRoot: " + $InstallRoot)
Add-Log ("- ResultRoot: " + $ResultRoot)
Add-Log ("- Config: " + $Config)
Add-Log ("- BuildParallelism: " + $BuildParallelism)
Add-Log ("- Python: " + $Python)
Add-Log ("- NoInstall: " + $NoInstall)
Add-Log ("- SkipSmoke: " + $SkipSmoke)
Add-Log ("- CheckContracts: " + $CheckContracts)
Add-Log ("- Clean: " + $Clean)
Add-Log ""

if ($NoInstall -and -not $SkipSmoke) {
    Add-Log "ERROR: -NoInstall requires -SkipSmoke."
    exit 2
}
if (-not (Test-Path (Join-Path $SourceRoot "CMakeLists.txt"))) {
    Add-Log "ERROR: Nexus UI Web runtime source not found."
    exit 2
}
if (-not (Test-Path (Join-Path $CefRoot ($Config + "\libcef.dll")))) {
    Add-Log ("ERROR: CEF " + $Config + "\libcef.dll not found.")
    exit 2
}
if (-not $NoInstall -and -not (Test-Path $PackageScript)) {
    Add-Log "ERROR: Windows runtime package script not found."
    exit 2
}
if (-not $NoInstall -and -not (Test-Path $BuildProofScript)) {
    Add-Log "ERROR: Windows build proof script not found."
    exit 2
}
if (-not $NoInstall -and ([string]::IsNullOrWhiteSpace($SourceIdentityPath) -or -not (Test-Path $SourceIdentityPath))) {
    Add-Log "ERROR: formal source identity manifest is required for an installable Helper build."
    exit 2
}
if (-not $NoInstall -and ([string]::IsNullOrWhiteSpace($ExternalInputsPath) -or -not (Test-Path $ExternalInputsPath))) {
    Add-Log "ERROR: formal external-input manifest is required for an installable Helper build."
    exit 2
}
if (-not (Test-Path $ContractGenerator)) {
    Add-Log "ERROR: native bridge contract generator not found."
    exit 2
}
if (-not (Test-Path $EmbeddedSourceGenerator)) {
    Add-Log "ERROR: embedded source generator not found."
    exit 2
}
if (-not (Test-Path $HelperProtocolGenerator)) {
    Add-Log "ERROR: Helper protocol generator not found."
    exit 2
}
if (-not $SkipSmoke -and -not (Test-Path $SmokeScript)) {
    Add-Log "ERROR: Windows helper smoke script not found."
    exit 2
}

$cmake = Get-Command cmake.exe -ErrorAction SilentlyContinue
if ($null -eq $cmake) {
    Add-Log "ERROR: cmake.exe not found."
    exit 2
}
$NinjaPath = ""
if (-not [string]::IsNullOrWhiteSpace($env:VSINSTALLDIR)) {
    $VsNinja = Join-Path $env:VSINSTALLDIR "Common7\IDE\CommonExtensions\Microsoft\CMake\Ninja\ninja.exe"
    if (Test-Path -LiteralPath $VsNinja) {
        $NinjaPath = (Resolve-Path -LiteralPath $VsNinja).Path
    }
}
if ([string]::IsNullOrWhiteSpace($NinjaPath)) {
    $ninja = Get-Command ninja.exe -ErrorAction SilentlyContinue
    if ($null -eq $ninja) {
        Add-Log "ERROR: ninja.exe not found."
        exit 2
    }
    $NinjaPath = $ninja.Source
}
$NinjaPathCMake = $NinjaPath.Replace("\", "/")
$cl = Get-Command cl.exe -ErrorAction SilentlyContinue
if ($null -eq $cl) {
    Add-Log "ERROR: cl.exe not found. Run this script in Developer PowerShell for VS 2022."
    exit 2
}

Add-Log "Tools"
Add-Log ("- cmake.exe: " + $cmake.Source)
Add-Log ("- ninja.exe: " + $NinjaPath)
Add-Log ("- cl.exe: " + $cl.Source)
Add-Log ""

Add-Log "Check embedded source carriers"
$embeddedOutput = & $Python $EmbeddedSourceGenerator --check 2>&1
$embeddedExit = $LASTEXITCODE
foreach ($line in $embeddedOutput) {
    Add-Log ([string]$line)
}
if ($embeddedExit -ne 0) {
    Add-Log ("ERROR: embedded source carrier check failed, exit code " + $embeddedExit)
    exit $embeddedExit
}

Add-Log "Check generated Helper protocol projections"
$helperProtocolOutput = & $Python $HelperProtocolGenerator --check 2>&1
$helperProtocolExit = $LASTEXITCODE
foreach ($line in $helperProtocolOutput) {
    Add-Log ([string]$line)
}
if ($helperProtocolExit -ne 0) {
    Add-Log ("ERROR: Helper protocol projection check failed, exit code " + $helperProtocolExit)
    exit $helperProtocolExit
}

$contractArgs = @($ContractGenerator)
if ($CheckContracts) {
    Add-Log "Check native bridge contracts"
    $contractArgs += "--check"
} else {
    Add-Log "Generate native bridge contracts"
}
Add-Log ($Python + " " + ($contractArgs -join " "))
$contractOutput = & $Python @contractArgs 2>&1
$contractExit = $LASTEXITCODE
foreach ($line in $contractOutput) {
    Add-Log ([string]$line)
}
if ($contractExit -ne 0) {
    Add-Log ("ERROR: native bridge contract generation/check failed, exit code " + $contractExit)
    exit $contractExit
}
Add-Log ""

if ($Clean -and (Test-Path $BuildRoot)) {
    Remove-Item -Recurse -Force $BuildRoot
}
New-Item -ItemType Directory -Force -Path $BuildRoot | Out-Null

Add-Log "Configure"
$configureArgs = @(
    "--fresh",
    "-S", $SourceRootCMake,
    "-B", $BuildRoot,
    "-G", "Ninja",
    "-DCMAKE_MAKE_PROGRAM=$NinjaPathCMake",
    "-DCMAKE_BUILD_TYPE=$Config",
    "-DCEF_ROOT=$CefRootCMake"
)
Add-Log ("cmake " + ($configureArgs -join " "))
$configureOutput = & cmake.exe @configureArgs 2>&1
$configureExit = $LASTEXITCODE
foreach ($line in $configureOutput) {
    Add-Log ([string]$line)
}
if ($configureExit -ne 0) {
    Add-Log ("ERROR: cmake configure failed, exit code " + $configureExit)
    exit $configureExit
}

Add-Log ""
Add-Log "Build"
$buildArgs = @(
    "--build", $BuildRoot,
    "--config", $Config,
    "--target", "NexusWebUIRuntime",
    "--parallel", $BuildParallelism
)
Add-Log ("cmake " + ($buildArgs -join " "))
$buildOutput = & cmake.exe @buildArgs 2>&1
$buildExit = $LASTEXITCODE
foreach ($line in $buildOutput) {
    Add-Log ([string]$line)
}
if ($buildExit -ne 0) {
    Add-Log ("ERROR: cmake build failed, exit code " + $buildExit)
    exit $buildExit
}

Add-Log "Run common Helper behavior checks"
$commonCheckArgs = @(
    "--build", $BuildRoot,
    "--config", $Config,
    "--target", "NexusWebHelperCommonCheck",
    "--parallel", $BuildParallelism
)
$commonCheckOutput = & cmake.exe @commonCheckArgs 2>&1
$commonCheckExit = $LASTEXITCODE
foreach ($line in $commonCheckOutput) {
    Add-Log ([string]$line)
}
if ($commonCheckExit -ne 0) {
    Add-Log ("ERROR: common Helper behavior checks failed, exit code " + $commonCheckExit)
    exit $commonCheckExit
}

if (-not (Test-Path $BuiltExe)) {
    Add-Log ("ERROR: helper exe not produced: " + $BuiltExe)
    exit 3
}

if ($NoInstall) {
    Add-Log ("Built helper exe: " + $BuiltExe)
    Add-Log "DONE"
    exit 0
}

if (Test-Path $InstallRoot) {
    Remove-Item -Recurse -Force $InstallRoot
}
New-Item -ItemType Directory -Force -Path $InstallRoot | Out-Null

$RuntimeRoot = Join-Path $BuildRoot $Config
Get-ChildItem -Path $RuntimeRoot -Force | ForEach-Object {
    Copy-Item -Recurse -Force $_.FullName (Join-Path $InstallRoot $_.Name)
}
& icacls.exe $InstallRoot /grant "*S-1-15-2-2:(OI)(CI)(RX)" | Out-Null
if ($LASTEXITCODE -ne 0) {
    throw "Cannot prepare Windows runtime sandbox read access."
}
Add-Log ("Installed helper exe: " + $InstalledExe)

Add-Log ""
Add-Log "Create runtime build proof"
$proofArgs = @(
    $BuildProofScript,
    "--helper", $InstalledExe,
    "--source-identity", $SourceIdentityPath,
    "--external-inputs", $ExternalInputsPath,
    "--config", $Config,
    "--output", $BuildProof
)
Add-Log ($Python + " " + ($proofArgs -join " "))
$proofOutput = & $Python @proofArgs 2>&1
$proofExit = $LASTEXITCODE
foreach ($line in $proofOutput) {
    Add-Log ([string]$line)
}
if ($proofExit -ne 0) {
    Add-Log ("ERROR: runtime build proof creation failed, exit code " + $proofExit)
    exit $proofExit
}

Add-Log ""
Add-Log "Sync runtime package metadata"
$metadataArgs = @(
    $PackageScript,
    "--metadata-only",
    "--helper-dir", $InstallRoot,
    "--cef-root", $CefRoot,
    "--build-proof", $BuildProof
)
Add-Log ($Python + " " + ($metadataArgs -join " "))
$metadataOutput = & $Python @metadataArgs 2>&1
$metadataExit = $LASTEXITCODE
foreach ($line in $metadataOutput) {
    Add-Log ([string]$line)
}
if ($metadataExit -ne 0) {
    Add-Log ("ERROR: runtime package metadata sync failed, exit code " + $metadataExit)
    exit $metadataExit
}

if ($SkipSmoke) {
    Add-Log "Skipped helper frame smoke"
    Add-Log "DONE"
    exit 0
}

Add-Log ""
Add-Log "Run helper frame smoke"
[System.IO.File]::WriteAllText($SmokeAckFile, "", $Utf8NoBom)
Invoke-SmokeHelper
Add-Log ("- helper log: " + $HelperLog)
Add-Log "- create_surface ack received"
Add-Log "- quit ack received"

foreach ($path in @($SmokeStdout, $SmokeStderr)) {
    if (Test-Path $path) {
        foreach ($line in (Get-Content -Encoding UTF8 $path)) {
            if (-not [string]::IsNullOrWhiteSpace($line)) {
                Add-Log ([string]$line)
            }
        }
    }
}

if (Wait-File $HelperJson) {
    Add-Log ("- helper json: " + $HelperJson)
} else {
    Add-Log ("ERROR: helper json not found: " + $HelperJson)
    exit 4
}

$json = Get-Content -Raw -Encoding UTF8 $HelperJson | ConvertFrom-Json
Add-Log ("status: " + $json.status)
Add-Log ("ok: " + $json.ok)
Add-Log ("cef_accelerated_count: " + $json.cef_accelerated_count)
Add-Log ("copy_success_count: " + $json.copy_success_count)
Add-Log ("frame_publish_success_count: " + $json.frame_publish_success_count)
Add-Log ("frame_publish_p50_ms: " + $json.frame_publish_p50_ms)

if (-not $json.ok) {
    Add-Log "ERROR: Nexus UI Web runtime did not pass."
    exit 5
}
if ($json.copy_success_count -le 0) {
    Add-Log "ERROR: helper smoke did not copy any frame."
    exit 5
}
if ($json.frame_publish_success_count -le 0) {
    Add-Log "ERROR: helper smoke did not publish any frame descriptor."
    exit 5
}

Add-Log "DONE"
