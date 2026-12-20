# Nexus UI Web Windows native bridge minimal build.
# Run in "Developer PowerShell for VS 2022".

[CmdletBinding()]
param(
    [string]$BuildRoot = "",
    [string]$OutputRoot = "",
    [string]$LogRoot = "",
    [string]$VulkanSdk = ""
)

$ErrorActionPreference = "Stop"

$Utf8NoBom = New-Object System.Text.UTF8Encoding($false)
$ScriptDir = Split-Path -Parent $PSCommandPath
$BuildScriptsRoot = Split-Path -Parent $ScriptDir
$WebRoot = Split-Path -Parent $BuildScriptsRoot
$NexusRoot = Split-Path -Parent $WebRoot
$LabRoot = Join-Path $NexusRoot "CEF\Win"
$CSources = @(
    (Join-Path $WebRoot "native\src\common\nexus_web_page_fault.c"),
    (Join-Path $WebRoot "native\src\windows\nexus_web_bridge_windows.c"),
    (Join-Path $WebRoot "native\src\windows\nexus_web_bridge_windows_symbols.c"),
    (Join-Path $WebRoot "native\src\windows\nexus_web_bridge_windows_upstream.c"),
    (Join-Path $WebRoot "native\src\windows\nexus_web_bridge_windows_util.c"),
    (Join-Path $WebRoot "native\src\windows\nexus_web_bridge_windows_slot.c"),
    (Join-Path $WebRoot "native\src\windows\nexus_web_bridge_windows_cursor.c"),
    (Join-Path $WebRoot "native\src\windows\nexus_web_bridge_windows_teardown.c"),
    (Join-Path $WebRoot "native\src\windows\nexus_web_bridge_windows_token.c"),
    (Join-Path $WebRoot "native\src\windows\nexus_web_bridge_windows_vk.c"),
    (Join-Path $WebRoot "native\src\windows\nexus_web_bridge_windows_vk_sync.c"),
    (Join-Path $WebRoot "native\src\windows\nexus_web_bridge_windows_gl.c"),
    (Join-Path $WebRoot "native\src\windows\nexus_web_bridge_windows_gl_geometry.c"),
    (Join-Path $WebRoot "native\src\windows\nexus_web_bridge_windows_gl_quarantine.c"),
    (Join-Path $WebRoot "native\src\windows\nexus_web_bridge_windows_gl_resource.c")
)
$CppSources = @(
    (Join-Path $WebRoot "native\src\windows\nexus_web_bridge_windows_cpp_shim.cpp"),
    (Join-Path $WebRoot "native\src\windows\nexus_web_bridge_windows_resource.cpp"),
    (Join-Path $WebRoot "native\src\windows\nexus_web_bridge_windows_vk_context.cpp"),
    (Join-Path $WebRoot "native\src\windows\nexus_web_bridge_windows_vk_external.cpp"),
    (Join-Path $WebRoot "native\src\windows\nexus_web_bridge_windows_vk_resource.cpp"),
    (Join-Path $WebRoot "native\src\windows\nexus_web_bridge_windows_vk_transaction.cpp")
)
$TokenRaceFixtureSource = Join-Path $NexusRoot "qa\fixtures\windows_frame_token_claim_race.cpp"
$VkStateFixtureSource = Join-Path $NexusRoot "qa\fixtures\windows_vk_state.cpp"
$CursorLeaseFixtureSource = Join-Path $NexusRoot "qa\fixtures\windows_cursor_lease.cpp"
$IncludeRoot = Join-Path $WebRoot "native\include"
$WindowsSourceRoot = Join-Path $WebRoot "native\src\windows"
if ([string]::IsNullOrWhiteSpace($VulkanSdk)) {
    $VulkanSdk = $env:VULKAN_SDK
    if ([string]::IsNullOrWhiteSpace($VulkanSdk)) {
        $VulkanSdk = [Environment]::GetEnvironmentVariable("VULKAN_SDK", "Machine")
    }
}
$VulkanInclude = if ([string]::IsNullOrWhiteSpace($VulkanSdk)) { "" } else { Join-Path $VulkanSdk "Include" }
$VulkanLib = if ([string]::IsNullOrWhiteSpace($VulkanSdk)) { "" } else { Join-Path $VulkanSdk "Lib" }
if ([string]::IsNullOrWhiteSpace($OutputRoot)) {
    $OutputRoot = Join-Path $WebRoot "bundles\windows\x64"
}
if ([string]::IsNullOrWhiteSpace($LogRoot)) {
    $LogRoot = Join-Path $LabRoot "test\logs\build"
}
if ([string]::IsNullOrWhiteSpace($BuildRoot)) {
    $BuildRoot = Join-Path $LabRoot "test\build\windows_bridge_minimal"
}
$BridgeDll = Join-Path $OutputRoot "nexus_web_bridge_windows_x64.dll"
$Manifest = Join-Path $OutputRoot "bridge.json"
$BuildLog = Join-Path $LogRoot "20_windows_bridge_minimal_build.log"
$BridgeBaseName = "nexus_web_bridge_windows_x64"
$BridgePdb = Join-Path $BuildRoot ($BridgeBaseName + ".pdb")
$BridgeImportLib = Join-Path $BuildRoot ($BridgeBaseName + ".lib")
$BundleSidecars = @(
    (Join-Path $OutputRoot ($BridgeBaseName + ".exp")),
    (Join-Path $OutputRoot ($BridgeBaseName + ".ilk")),
    (Join-Path $OutputRoot ($BridgeBaseName + ".lib")),
    (Join-Path $OutputRoot ($BridgeBaseName + ".pdb"))
)

New-Item -ItemType Directory -Force -Path $LogRoot | Out-Null
New-Item -ItemType Directory -Force -Path $BuildRoot | Out-Null
New-Item -ItemType Directory -Force -Path $OutputRoot | Out-Null

function Add-Log {
    param([string]$Text = "")
    Write-Host $Text
    [System.IO.File]::AppendAllText($BuildLog, $Text + [Environment]::NewLine, $Utf8NoBom)
}

function Get-Sha256Hex {
    param([string]$Path)
    $getFileHash = Get-Command Get-FileHash -ErrorAction SilentlyContinue
    if ($null -ne $getFileHash) {
        return (Get-FileHash -Algorithm SHA256 $Path).Hash.ToLowerInvariant()
    }
    $stream = [System.IO.File]::OpenRead($Path)
    try {
        $sha256 = [System.Security.Cryptography.SHA256]::Create()
        try {
            $hash = $sha256.ComputeHash($stream)
            return [System.BitConverter]::ToString($hash).Replace("-", "").ToLowerInvariant()
        } finally {
            $sha256.Dispose()
        }
    } finally {
        $stream.Dispose()
    }
}

if (Test-Path $BuildLog) {
    Remove-Item $BuildLog -Force
}

Add-Log "Nexus UI Web Windows native bridge minimal build"
Add-Log ("Time: " + (Get-Date -Format "yyyy-MM-dd HH:mm:ss"))
Add-Log ""
Add-Log "- Sources:"
foreach ($Source in ($CSources + $CppSources)) {
    Add-Log ("  - " + $Source)
}
if (-not (Test-Path $TokenRaceFixtureSource)) {
    Add-Log ("ERROR: token race fixture not found: " + $TokenRaceFixtureSource)
    exit 2
}
if (-not (Test-Path $VkStateFixtureSource)) {
    Add-Log ("ERROR: Vulkan state fixture not found: " + $VkStateFixtureSource)
    exit 2
}
if (-not (Test-Path $CursorLeaseFixtureSource)) {
    Add-Log ("ERROR: cursor lease fixture not found: " + $CursorLeaseFixtureSource)
    exit 2
}
Add-Log ("- IncludeRoot: " + $IncludeRoot)
Add-Log ("- VulkanSdk: " + $VulkanSdk)
Add-Log ("- OutputRoot: " + $OutputRoot)
Add-Log ("- BridgeDll: " + $BridgeDll)
Add-Log ""

foreach ($Source in ($CSources + $CppSources)) {
    if (-not (Test-Path $Source)) {
        Add-Log ("ERROR: bridge source not found: " + $Source)
        exit 2
    }
}
if ([string]::IsNullOrWhiteSpace($VulkanSdk) -or -not (Test-Path (Join-Path $VulkanInclude "vulkan\vulkan.h"))) {
    Add-Log "ERROR: Vulkan SDK headers not found."
    exit 2
}
if (-not (Test-Path (Join-Path $VulkanLib "vulkan-1.lib"))) {
    Add-Log "ERROR: Vulkan SDK import library not found."
    exit 2
}

$cl = Get-Command cl.exe -ErrorAction SilentlyContinue
if ($null -eq $cl) {
    Add-Log "ERROR: cl.exe not found. Run this script in Developer PowerShell for VS 2022."
    exit 2
}
Add-Log ("cl.exe: " + $cl.Source)
Add-Log ""

$Python = Join-Path $NexusRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $Python)) { throw "Repository Python environment is required for native provenance." }
$ProofScript = Join-Path $ScriptDir "bridge_build_proof.py"
$ProofInputs = Join-Path $BuildRoot "bridge-inputs.json"
& $Python -B $ProofScript freeze --output $OutputRoot --record $ProofInputs --vulkan $VulkanSdk
if ($LASTEXITCODE -ne 0) { throw "Cannot freeze Windows bridge inputs." }

Push-Location $BuildRoot
try {
    $Objects = @()
    $compileOutput = @()
    $compileExit = 0
    foreach ($Source in $CSources) {
        $Object = Join-Path $BuildRoot ([IO.Path]::GetFileNameWithoutExtension($Source) + ".obj")
        $Objects += $Object
        $compileArgs = @(
            "/nologo",
            "/c",
            "/TC",
            "/std:c17",
            "/W4",
            "/WX",
            "/Zi",
            "/O2",
            "/I", $IncludeRoot,
            "/I", $VulkanInclude,
            "/Fo:$Object",
            $Source
        )
        Add-Log ("cl " + ($compileArgs -join " "))
        $oneOutput = & cl.exe @compileArgs 2>&1
        $compileOutput += $oneOutput
        $compileExit = $LASTEXITCODE
        if ($compileExit -ne 0) {
            break
        }
    }
    if ($compileExit -eq 0) {
        foreach ($Source in $CppSources) {
            $Object = Join-Path $BuildRoot ([IO.Path]::GetFileNameWithoutExtension($Source) + ".obj")
            $Objects += $Object
            $compileArgs = @(
                "/nologo",
                "/c",
                "/TP",
                "/std:c++17",
                "/EHsc",
                "/W4",
                "/WX",
                "/Zi",
                "/O2",
                "/I", $IncludeRoot,
                "/I", $VulkanInclude,
                "/Fo:$Object",
                $Source
            )
            Add-Log ("cl " + ($compileArgs -join " "))
            $oneOutput = & cl.exe @compileArgs 2>&1
            $compileOutput += $oneOutput
            $compileExit = $LASTEXITCODE
            if ($compileExit -ne 0) {
                break
            }
        }
    }
    if ($compileExit -eq 0) {
        $linkArgs = @(
            "/nologo",
            "/LD"
        ) + $Objects + @(
        "/Fe:$BridgeDll",
        "/link",
        "/NOLOGO",
        "/DEBUG:FULL",
        "/INCREMENTAL:NO",
        "/PDB:$BridgePdb",
        "/PDBALTPATH:%_PDB%",
        "/IMPLIB:$BridgeImportLib",
        "/LIBPATH:$VulkanLib",
        "vulkan-1.lib",
        "bcrypt.lib",
        "opengl32.lib",
        "gdi32.lib",
        "user32.lib",
        "comctl32.lib",
        "d3d11.lib",
        "dxgi.lib",
        "dxguid.lib"
        )
        Add-Log ("cl " + ($linkArgs -join " "))
        $linkOutput = & cl.exe @linkArgs 2>&1
        $compileOutput += $linkOutput
        $compileExit = $LASTEXITCODE
    }
} finally {
    Pop-Location
}
foreach ($line in $compileOutput) {
    Add-Log ([string]$line)
}
if ($compileExit -ne 0) {
    Add-Log ("ERROR: cl.exe failed, exit code " + $compileExit)
    exit $compileExit
}
foreach ($sidecar in $BundleSidecars) {
    if (Test-Path $sidecar) {
        Remove-Item $sidecar -Force
    }
}
if (-not (Test-Path $BridgeDll)) {
    Add-Log "ERROR: bridge dll was not produced."
    exit 3
}

$TokenRaceFixtureObject = Join-Path $BuildRoot "windows_frame_token_claim_race.obj"
$TokenRaceFixtureExe = Join-Path $BuildRoot "windows_frame_token_claim_race.exe"
$TokenObject = Join-Path $BuildRoot "nexus_web_bridge_windows_token.obj"
$fixtureCompileArgs = @(
    "/nologo",
    "/c",
    "/TP",
    "/std:c++17",
    "/EHsc",
    "/W4",
    "/WX",
    "/O2",
    "/I", $IncludeRoot,
    "/Fo:$TokenRaceFixtureObject",
    $TokenRaceFixtureSource
)
Add-Log ("cl " + ($fixtureCompileArgs -join " "))
$fixtureOutput = & cl.exe @fixtureCompileArgs 2>&1
foreach ($line in $fixtureOutput) {
    Add-Log ([string]$line)
}
if ($LASTEXITCODE -ne 0) {
    Add-Log "ERROR: token race fixture compilation failed."
    exit $LASTEXITCODE
}
$fixtureLinkArgs = @(
    "/nologo",
    $TokenRaceFixtureObject,
    $TokenObject,
    "/Fe:$TokenRaceFixtureExe"
)
Add-Log ("cl " + ($fixtureLinkArgs -join " "))
$fixtureOutput = & cl.exe @fixtureLinkArgs 2>&1
foreach ($line in $fixtureOutput) {
    Add-Log ([string]$line)
}
if ($LASTEXITCODE -ne 0) {
    Add-Log "ERROR: token race fixture link failed."
    exit $LASTEXITCODE
}
Add-Log ("run " + $TokenRaceFixtureExe)
& $TokenRaceFixtureExe
if ($LASTEXITCODE -ne 0) {
    Add-Log ("ERROR: token race fixture failed, exit code " + $LASTEXITCODE)
    exit $LASTEXITCODE
}
Add-Log "token race fixture: PASS"

$VkStateFixtureObject = Join-Path $BuildRoot "windows_vk_state.obj"
$VkStateFixtureExe = Join-Path $BuildRoot "windows_vk_state.exe"
$vkStateFixtureCompileArgs = @(
    "/nologo",
    "/c",
    "/TP",
    "/std:c++17",
    "/EHsc",
    "/W4",
    "/WX",
    "/O2",
    "/I", $WindowsSourceRoot,
    "/Fo:$VkStateFixtureObject",
    $VkStateFixtureSource
)
Add-Log ("cl " + ($vkStateFixtureCompileArgs -join " "))
$vkStateFixtureOutput = & cl.exe @vkStateFixtureCompileArgs 2>&1
foreach ($line in $vkStateFixtureOutput) {
    Add-Log ([string]$line)
}
if ($LASTEXITCODE -ne 0) {
    Add-Log "ERROR: Vulkan state fixture compilation failed."
    exit $LASTEXITCODE
}
$vkStateFixtureLinkArgs = @(
    "/nologo",
    $VkStateFixtureObject,
    "/Fe:$VkStateFixtureExe"
)
Add-Log ("cl " + ($vkStateFixtureLinkArgs -join " "))
$vkStateFixtureOutput = & cl.exe @vkStateFixtureLinkArgs 2>&1
foreach ($line in $vkStateFixtureOutput) {
    Add-Log ([string]$line)
}
if ($LASTEXITCODE -ne 0) {
    Add-Log "ERROR: Vulkan state fixture link failed."
    exit $LASTEXITCODE
}
Add-Log ("run " + $VkStateFixtureExe)
& $VkStateFixtureExe
if ($LASTEXITCODE -ne 0) {
    Add-Log ("ERROR: Vulkan state fixture failed, exit code " + $LASTEXITCODE)
    exit $LASTEXITCODE
}
Add-Log "Vulkan state fixture: PASS"

$CursorLeaseFixtureObject = Join-Path $BuildRoot "windows_cursor_lease.obj"
$CursorLeaseFixtureExe = Join-Path $BuildRoot "windows_cursor_lease.exe"
$cursorFixtureCompileArgs = @(
    "/nologo",
    "/c",
    "/TP",
    "/std:c++17",
    "/EHsc",
    "/W4",
    "/WX",
    "/O2",
    "/I", $IncludeRoot,
    "/Fo:$CursorLeaseFixtureObject",
    $CursorLeaseFixtureSource
)
Add-Log ("cl " + ($cursorFixtureCompileArgs -join " "))
$cursorFixtureOutput = & cl.exe @cursorFixtureCompileArgs 2>&1
foreach ($line in $cursorFixtureOutput) {
    Add-Log ([string]$line)
}
if ($LASTEXITCODE -ne 0) {
    Add-Log "ERROR: cursor lease fixture compilation failed."
    exit $LASTEXITCODE
}
$cursorFixtureLinkArgs = @(
    "/nologo",
    $CursorLeaseFixtureObject,
    "user32.lib",
    "/Fe:$CursorLeaseFixtureExe"
)
Add-Log ("cl " + ($cursorFixtureLinkArgs -join " "))
$cursorFixtureOutput = & cl.exe @cursorFixtureLinkArgs 2>&1
foreach ($line in $cursorFixtureOutput) {
    Add-Log ([string]$line)
}
if ($LASTEXITCODE -ne 0) {
    Add-Log "ERROR: cursor lease fixture link failed."
    exit $LASTEXITCODE
}
Add-Log ("run " + $CursorLeaseFixtureExe)
& $CursorLeaseFixtureExe $BridgeDll
if ($LASTEXITCODE -ne 0) {
    Add-Log ("ERROR: cursor lease fixture failed, exit code " + $LASTEXITCODE)
    exit $LASTEXITCODE
}
Add-Log "cursor lease fixture: PASS"

# bridge_filename/bridge_abi mirror nexus_web/native/abi.py, the single source
# of truth. PowerShell cannot import the Python constant; the loader cross-checks
# this manifest against supported_bridge_abi() at load time, so a drift here
# fails loudly there rather than silently.
$sha = Get-Sha256Hex $BridgeDll
$payload = [ordered]@{
    schema_version = 1
    status = "ready"
    platform = "windows"
    arch = "x64"
    bridge_filename = "nexus_web_bridge_windows_x64.dll"
    bridge_abi = 10
    sha256 = $sha
}
$manifestText = ($payload | ConvertTo-Json -Depth 3)
$manifestText = $manifestText -replace '    "', '  "'
$manifestText = $manifestText -replace '":  ', '": '
$manifestText = ($manifestText -replace "`r`n", "`n") + "`n"
[System.IO.File]::WriteAllText($Manifest, $manifestText, $Utf8NoBom)

Add-Log ("sha256: " + $sha)
Add-Log ("manifest: " + $Manifest)
& $Python -B $ProofScript seal --output $OutputRoot --record $ProofInputs --vulkan $VulkanSdk
if ($LASTEXITCODE -ne 0) { throw "Cannot seal Windows bridge provenance." }
Add-Log "DONE"
