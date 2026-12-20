$ErrorActionPreference = "Stop"

$ProductName = "Nexus UI Web"
$RuntimeDirName = "nexus_web_ui_runtime"
$RuntimeExeName = "NexusWebUIRuntime.exe"
$IdentityFileName = "nexus_web_ui_runtime.json"
$ExpectedProtocol = __EXPECTED_PROTOCOL__
$ExpectedBridgeAbi = __EXPECTED_BRIDGE_ABI__
$ExpectedCefVersion = __EXPECTED_CEF_VERSION__
$ExpectedChromiumVersion = __EXPECTED_CHROMIUM_VERSION__
$RequiredEntries = __REQUIRED_ENTRIES__
$HashCheckEntries = __HASH_CHECK_ENTRIES__
$SchemaVersion = 1
$RollbackMarginBytes = 128 * 1024 * 1024
$VersionMetadataFiles = @(".DS_Store", "Thumbs.db", "desktop.ini")
$UsageDirName = "usage"
$TransactionLockName = "transaction.lock"
$UpdatePendingFileName = "update_pending.json"
$InstallPendingFileName = "install_pending.json"
$HelperStateFileName = "helper-state.json"
$ProcessTokenArgPrefix = "--nexus-web-ui-process-token="
$InUseMessage = "运行组件正在使用中，或无法安全确认使用状态；请关闭正在使用运行组件的程序后重试。"
$PendingTransactionMessage = "检测到未完成的运行组件安装或更新事务，请先恢复或完成后再重试。"
$ScriptPath = $env:NEXUS_RUNTIME_INSTALLER
$ScriptDir = Split-Path -Parent $ScriptPath
$RuntimeSrc = Join-Path $ScriptDir $RuntimeDirName

function Fail([string]$Message) {
    Write-Error $Message
    exit 1
}

function Expand-UserPath([string]$RawPath) {
    if ([string]::IsNullOrEmpty($RawPath) -or (-not $RawPath.StartsWith("~"))) { return $RawPath }
    $sepIdx = $RawPath.IndexOfAny(@('\', '/'))
    $prefixLen = if ($sepIdx -lt 0) { $RawPath.Length } else { $sepIdx }
    $userHome = [Environment]::GetEnvironmentVariable("USERPROFILE")
    if ([string]::IsNullOrEmpty($userHome)) {
        $homePath = [Environment]::GetEnvironmentVariable("HOMEPATH")
        if ([string]::IsNullOrEmpty($homePath)) { return $RawPath }
        $homeDrive = [Environment]::GetEnvironmentVariable("HOMEDRIVE")
        $userHome = if ([string]::IsNullOrEmpty($homeDrive)) { $homePath } else { Join-Path $homeDrive $homePath }
    }
    if ($prefixLen -gt 1) {
        $targetUser = $RawPath.Substring(1, $prefixLen - 1)
        $currentUser = [Environment]::GetEnvironmentVariable("USERNAME")
        if ($targetUser -ne $currentUser) {
            if ($currentUser -ne (Split-Path -Leaf $userHome)) { return $RawPath }
            $userHome = Join-Path (Split-Path -Parent $userHome) $targetUser
        }
    }
    return ($userHome + $RawPath.Substring($prefixLen))
}

function User-Root() {
    $override = [Environment]::GetEnvironmentVariable("NEXUS_WEB_UI_HOME")
    if (-not [string]::IsNullOrWhiteSpace($override)) {
        return [System.IO.Path]::GetFullPath((Expand-UserPath $override))
    }
    $localAppData = [Environment]::GetFolderPath("LocalApplicationData")
    if ([string]::IsNullOrWhiteSpace($localAppData)) {
        Fail "无法定位 LOCALAPPDATA。"
    }
    return (Join-Path $localAppData $ProductName)
}

function Runtime-Root() {
    return (Join-Path (User-Root) "runtime\packages\windows-x64\v1")
}

function Runtime-DataRoot() {
    $override = [Environment]::GetEnvironmentVariable("NEXUS_WEB_UI_DATA_DIR")
    $base = if (-not [string]::IsNullOrWhiteSpace($override)) { [System.IO.Path]::GetFullPath((Expand-UserPath $override)) } else { User-Root }
    return (Join-Path $base "runtime_data\v1")
}

function Test-IsReparsePoint($Item) {
    return (($Item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0)
}

function Test-JsonInt($Value) {
    return ($Value -is [int] -or $Value -is [long])
}

function Get-PathItemOrNull([string]$Path) {
    try {
        return (Get-Item -LiteralPath $Path -Force -ErrorAction Stop)
    } catch [System.Management.Automation.ItemNotFoundException] {
        return $null
    }
}

function Open-ExclusiveLock([string]$Path, [string]$Root) {
    Assert-SafeRuntimePath $Path $Root
    try {
        $existing = Get-PathItemOrNull $Path
        if (($null -ne $existing) -and ((Test-IsReparsePoint $existing) -or $existing.PSIsContainer)) {
            Fail $InUseMessage
        }
        $stream = [System.IO.File]::Open($Path, [System.IO.FileMode]::OpenOrCreate, [System.IO.FileAccess]::ReadWrite, [System.IO.FileShare]::ReadWrite)
    } catch { Fail $InUseMessage }
    try {
        $stream.Lock(0, 1)
        return $stream
    } catch {
        $stream.Dispose()
        Fail $InUseMessage
    }
}

function Close-ExclusiveLock($Stream) {
    if ($null -eq $Stream) { return }
    try {
        try { $Stream.Unlock(0, 1) } catch { }
    } finally {
        $Stream.Dispose()
    }
}

function Test-FileLockHeld([string]$Path) {
    try {
        $item = Get-PathItemOrNull $Path
        if ($null -eq $item) { return $false }
        if ((Test-IsReparsePoint $item) -or $item.PSIsContainer) { return $true }
        $stream = [System.IO.File]::Open($Path, [System.IO.FileMode]::Open, [System.IO.FileAccess]::ReadWrite, [System.IO.FileShare]::ReadWrite)
        try {
            $stream.Lock(0, 1)
            try { return $false } finally { $stream.Unlock(0, 1) }
        } finally { $stream.Dispose() }
    } catch [System.IO.FileNotFoundException] {
        return $false
    } catch {
        return $true
    }
}

function Test-PendingTransactionExists([string]$Root) {
    foreach ($name in @($UpdatePendingFileName, $InstallPendingFileName)) {
        try {
            if ($null -ne (Get-PathItemOrNull (Join-Path $Root $name))) { return $true }
        } catch { return $true }
    }
    return $false
}

function Test-UsageLeasesInUse([string]$Root) {
    $usageRoot = Join-Path $Root $UsageDirName
    try {
        $usageItem = Get-PathItemOrNull $usageRoot
        if ($null -eq $usageItem) { return $false }
        if ((Test-IsReparsePoint $usageItem) -or (-not $usageItem.PSIsContainer)) { return $true }
        Assert-SafeRuntimePath $usageRoot $Root
        $packageDirs = @(Get-ChildItem -LiteralPath $usageRoot -Force -ErrorAction Stop)
    } catch { return $true }
    foreach ($packageDir in $packageDirs) {
        if (($VersionMetadataFiles -contains $packageDir.Name) -and (-not (Test-IsReparsePoint $packageDir)) -and (-not $packageDir.PSIsContainer)) {
            continue
        }
        if ((Test-IsReparsePoint $packageDir) -or (-not $packageDir.PSIsContainer)) { return $true }
        try {
            $entries = @(Get-ChildItem -LiteralPath $packageDir.FullName -Force -ErrorAction Stop)
        } catch { return $true }
        foreach ($entry in $entries) {
            if ($entry.Extension.Equals(".lock", [System.StringComparison]::OrdinalIgnoreCase) -and (Test-FileLockHeld $entry.FullName)) {
                return $true
            }
        }
    }
    return $false
}

function Test-LegacyRecordInUse([string]$StatePath) {
    # The tree probe treats I/O, decoding and parser failures as unknown occupancy.
    $bytes = [System.IO.File]::ReadAllBytes($StatePath)
    $text = [System.Text.UTF8Encoding]::new($false, $true).GetString($bytes)
    if (-not $text.TrimStart().StartsWith("{")) { return $true }
    $raw = ConvertFrom-Json -InputObject $text -ErrorAction Stop
    $fields = [System.Collections.Generic.Dictionary[string,object]]::new([StringComparer]::Ordinal)
    foreach ($field in $raw.PSObject.Properties) {
        if ($field.Value -is [Array] -or $field.Value -is [System.Management.Automation.PSCustomObject]) { return $true }
        $fields[$field.Name] = $field.Value
    }
    $token = $fields["process_token"]
    $group = $fields["helper_process_group"]
    $targetPid = $fields["helper_pid"]
    if ($fields["runtime_id"] -isnot [string] -or $fields["executable"] -isnot [string] -or -not $fields["executable"]) { return $true }
    if ($null -ne $token -and ($token -isnot [string] -or -not $token)) { return $true }
    if (-not (Test-JsonInt $targetPid) -or $targetPid -le 0 -or $targetPid -gt [int]::MaxValue) { return $true }
    if (-not (Test-JsonInt $fields["host_pid"]) -or ($null -ne $group -and -not (Test-JsonInt $group))) { return $true }
    return (Test-LegacyProcessAlive $fields)
}

function Test-PidAlive([int]$TargetPid) {
    try {
        $proc = [System.Diagnostics.Process]::GetProcessById($TargetPid)
        try { return (-not $proc.HasExited) } finally { $proc.Dispose() }
    } catch [System.ArgumentException] {
        return $false
    } catch { return $true }
}

function Test-CommandMatchesHelper([string]$CommandLine, [string]$Executable, [string]$ProcessToken) {
    $trimmed = $CommandLine.TrimStart()
    $starts = $false
    foreach ($candidate in @($Executable, "`"$Executable`"", "'$Executable'")) {
        if ($trimmed.Equals($candidate, [System.StringComparison]::OrdinalIgnoreCase)) { $starts = $true; break }
        if ($trimmed.StartsWith($candidate, [System.StringComparison]::OrdinalIgnoreCase) -and $trimmed.Length -gt $candidate.Length -and [char]::IsWhiteSpace($trimmed[$candidate.Length])) {
            $starts = $true; break
        }
    }
    if (-not $starts) { return $false }
    if ([string]::IsNullOrEmpty($ProcessToken)) { return $true }
    $pattern = "(?<!\S)" + [regex]::Escape("$ProcessTokenArgPrefix$ProcessToken") + "(?!\S)"
    return ($CommandLine -cmatch $pattern)
}

function Test-LegacyProcessAlive($State) {
    $targetPid = [int]$State["helper_pid"]
    if (-not (Test-PidAlive $targetPid)) { return $false }
    try {
        $cim = Get-CimInstance -ClassName Win32_Process -Filter "ProcessId = $targetPid" -ErrorAction Stop
    } catch { return $true }
    $expectedName = Split-Path -Leaf $State["executable"]
    if (-not [string]::IsNullOrWhiteSpace($cim.Name) -and -not [string]::IsNullOrWhiteSpace($expectedName) -and -not $cim.Name.Equals($expectedName, [System.StringComparison]::OrdinalIgnoreCase)) {
        return $false
    }
    if ([string]::IsNullOrWhiteSpace($cim.CommandLine)) { return (Test-PidAlive $targetPid) }
    return (Test-CommandMatchesHelper $cim.CommandLine $State["executable"] $State["process_token"])
}

function Resolve-DirKey($Item) {
    $resolved = $Item.FullName
    if (Test-IsReparsePoint $Item) {
        $target = if ($Item.Target -is [array]) { $Item.Target[0] } else { [string]$Item.Target }
        if (-not [string]::IsNullOrWhiteSpace($target)) {
            $clean = $target -replace '^(\\\\\?\\|\\\?\?\\)', ''
            if ($clean -ne $target -and $clean.StartsWith('UNC\', [System.StringComparison]::OrdinalIgnoreCase)) { $clean = '\\' + $clean.Substring(4) }
            if (-not [System.IO.Path]::IsPathRooted($clean)) { $clean = Join-Path (Split-Path -Parent $Item.FullName) $clean }
            $resolved = $clean
        }
    }
    return [System.IO.Path]::GetFullPath($resolved)
}

function Test-LegacyHelperTreeInUse($BaseItem, $Seen) {
    $pending = [System.Collections.Stack]::new()
    $pending.Push(@{ Item = $BaseItem; UnderHelpers = $false; Ancestors = @{} })
    try {
        while ($pending.Count -gt 0) {
            $branch = $pending.Pop()
            $dir = $branch.Item
            $key = Resolve-DirKey $dir
            if ($branch.Ancestors.ContainsKey($key) -or -not [System.IO.Directory]::Exists($key)) { return $true }
            $inState = $branch.UnderHelpers -and $dir.Name -eq "state"
            if (-not $Seen.Add("$($branch.UnderHelpers)|$inState|$key")) { continue }
            $ancestors = $branch.Ancestors.Clone()
            $ancestors[$key] = $true
            foreach ($entry in (Get-ChildItem -LiteralPath $key -Force -ErrorAction Stop)) {
                if ($inState -and $entry.Name -eq $HelperStateFileName) {
                    if ($entry.PSIsContainer -or (Test-IsReparsePoint $entry)) { return $true }
                    if (Test-LegacyRecordInUse $entry.FullName) { return $true }
                } elseif ($entry.PSIsContainer) {
                    $pending.Push(@{ Item = $entry; UnderHelpers = ($branch.UnderHelpers -or $entry.Name -eq "helpers"); Ancestors = $ancestors })
                } elseif (($branch.UnderHelpers -and $entry.Name -eq "state") -or
                          ((Test-IsReparsePoint $entry) -and -not [System.IO.File]::Exists((Resolve-DirKey $entry)))) {
                    return $true
                }
            }
        }
    } catch { return $true }
    return $false
}

function Get-LegacyBase([string]$Path) {
    $candidate = $Path
    while ($true) {
        $item = Get-PathItemOrNull $candidate
        if ($null -ne $item) {
            if (-not $item.PSIsContainer -or -not [System.IO.Directory]::Exists((Resolve-DirKey $item))) {
                throw "Unreadable legacy helper directory: $candidate"
            }
            if ($candidate -eq $Path) { return $item }
            return $null
        }
        $parent = [System.IO.Directory]::GetParent($candidate)
        if ($null -eq $parent) { throw "Missing legacy helper root: $Path" }
        $candidate = $parent.FullName
    }
}

function Test-LegacyHelperInUse() {
    $dataRoot = Runtime-DataRoot
    $seen = [System.Collections.Generic.HashSet[string]]::new([StringComparer]::Ordinal)
    try {
        foreach ($folder in @("runtimes", "processes")) {
            $item = Get-LegacyBase (Join-Path $dataRoot $folder)
            if ($null -ne $item -and (Test-LegacyHelperTreeInUse $item $seen)) { return $true }
        }
    } catch { return $true }
    return $false
}

function Assert-RuntimeNotInUse([string]$Root) {
    if ((Test-UsageLeasesInUse $Root) -or (Test-LegacyHelperInUse)) { Fail $InUseMessage }
    if (Test-PendingTransactionExists $Root) { Fail $PendingTransactionMessage }
}

function Get-IdentityValue($Payload, [string]$Field) {
    $property = $Payload.PSObject.Properties[$Field]
    if ($null -eq $property) {
        Fail "Windows 运行包身份文件缺少字段：$Field"
    }
    return $property.Value
}

function Package-EntryPath([string]$Root, [string]$RelativePath) {
    if ([System.IO.Path]::IsPathRooted($RelativePath) -or $RelativePath.Contains("..") -or $RelativePath.Contains(":")) {
        Fail "Windows 运行包身份文件包含不安全路径：$RelativePath"
    }
    return (Join-Path $Root ($RelativePath.Replace("/", [System.IO.Path]::DirectorySeparatorChar)))
}

function Validate-RuntimeSource([string]$RuntimePath) {
    if ((Split-Path -Leaf $RuntimePath) -ne $RuntimeDirName -or -not (Test-Path -LiteralPath $RuntimePath -PathType Container)) {
        Fail "Windows 运行包必须是 $RuntimeDirName：$RuntimePath"
    }
    $exePath = Join-Path $RuntimePath $RuntimeExeName
    if (-not (Test-Path -LiteralPath $exePath -PathType Leaf)) {
        Fail "Windows 运行包缺少 helper：$exePath"
    }
    $identityPath = Join-Path $RuntimePath $IdentityFileName
    if (-not (Test-Path -LiteralPath $identityPath -PathType Leaf)) {
        Fail "Windows 运行包缺少身份文件：$identityPath"
    }
    try {
        $identity = Get-Content -LiteralPath $identityPath -Raw -Encoding UTF8 | ConvertFrom-Json
    } catch {
        Fail "Windows 运行包身份文件无法读取：$($_.Exception.Message)"
    }
    $expectedFields = @{
        "schema_version" = $SchemaVersion
        "status" = "ready"
        "kind" = "windows_nexus_web_ui_runtime"
        "platform" = "windows"
        "arch" = "x64"
        "web_protocol" = $ExpectedProtocol
        "bridge_abi" = $ExpectedBridgeAbi
        "cef_version" = $ExpectedCefVersion
        "chromium_version" = $ExpectedChromiumVersion
        "helper_executable" = $RuntimeExeName
    }
    foreach ($field in $expectedFields.Keys) {
        $actual = Get-IdentityValue $identity $field
        if ($actual -ne $expectedFields[$field]) {
            Fail "Windows 运行包身份文件字段不匹配：$field"
        }
    }
    $identityRequiredEntries = Get-IdentityValue $identity "required_entries"
    foreach ($entry in $RequiredEntries) {
        if ($identityRequiredEntries -notcontains $entry) {
            Fail "Windows 运行包身份文件缺少必要条目：$entry"
        }
        $entryPath = Package-EntryPath $RuntimePath $entry
        if (-not (Test-Path -LiteralPath $entryPath)) {
            Fail "Windows 运行包缺少必要条目：$entry"
        }
    }
    $fileHashes = Get-IdentityValue $identity "file_sha256"
    foreach ($entry in $HashCheckEntries) {
        $hashProperty = $fileHashes.PSObject.Properties[$entry]
        if ($null -eq $hashProperty -or -not ($hashProperty.Value -is [string])) {
            Fail "Windows 运行包身份文件缺少摘要：$entry"
        }
        $entryPath = Package-EntryPath $RuntimePath $entry
        if ((File-Sha256 $entryPath) -ne $hashProperty.Value.ToLowerInvariant()) {
            Fail "Windows 运行包摘要不匹配：$entry"
        }
    }
}

__RELEASE_GUARD__

function Directory-SizeBytes([string]$Root) {
    $total = 0L
    Get-ChildItem -LiteralPath $Root -Recurse -Force -File | ForEach-Object {
        $total += $_.Length
    }
    return $total
}

function Ensure-DiskSpace([string]$Root, [long]$PackageBytes) {
    $required = [Math]::Max($PackageBytes * 3 + $RollbackMarginBytes, $RollbackMarginBytes)
    $drive = (Get-Item -LiteralPath $Root -Force).PSDrive
    if ($drive.Free -lt $required) {
        Fail "磁盘空间不足：需要 $required bytes，可用 $($drive.Free) bytes。"
    }
}

function Assert-SafeRuntimePath([string]$Path, [string]$Root) {
    $rootFull = [System.IO.Path]::GetFullPath($Root).TrimEnd([System.IO.Path]::DirectorySeparatorChar)
    $pathFull = [System.IO.Path]::GetFullPath($Path)
    $rootPrefix = $rootFull + [System.IO.Path]::DirectorySeparatorChar
    if (-not $pathFull.StartsWith($rootPrefix, [System.StringComparison]::OrdinalIgnoreCase)) {
        Fail "公共运行包路径逃逸：$Path"
    }
    $relative = $pathFull.Substring($rootPrefix.Length)
    $current = $rootFull
    foreach ($part in $relative.Split([System.IO.Path]::DirectorySeparatorChar)) {
        if ([string]::IsNullOrWhiteSpace($part)) {
            continue
        }
        $current = Join-Path $current $part
        $item = Get-PathItemOrNull $current
        if (($null -ne $item) -and (Test-IsReparsePoint $item)) {
            Fail "公共运行包路径包含不安全链接：$current"
        }
    }
}

function Utc-Stamp() {
    return (Get-Date).ToUniversalTime().ToString("yyyyMMddTHHmmssZ")
}

function Unix-Milliseconds() {
    return [int64]([DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds())
}

function Short-Id() {
    return ([guid]::NewGuid().ToString("N").Substring(0, 8))
}

function New-PackageId() {
    return "nexus-web-ui-runtime-windows-x64-local-install-$(Utc-Stamp)-$(Short-Id)"
}

function New-InstallId() {
    return "install-windows-x64-$(Utc-Stamp)-$(Short-Id)"
}

function Write-AtomicJson([string]$Path, [hashtable]$Payload) {
    $directory = Split-Path -Parent $Path
    New-Item -ItemType Directory -Force -Path $directory | Out-Null
    $ordered = [ordered]@{}
    foreach ($key in ($Payload.Keys | Sort-Object)) {
        $ordered[$key] = $Payload[$key]
    }
    $json = ($ordered | ConvertTo-Json -Depth 4) + "`n"
    $tempPath = Join-Path $directory (".{0}.tmp.{1}.{2}" -f (Split-Path -Leaf $Path), $PID, (Short-Id))
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    try {
        $stream = [System.IO.File]::Open($tempPath, [System.IO.FileMode]::CreateNew, [System.IO.FileAccess]::Write, [System.IO.FileShare]::None)
        try {
            $writer = New-Object System.IO.StreamWriter($stream, $utf8NoBom)
            try {
                $writer.Write($json)
                $writer.Flush()
                $stream.Flush($true)
            } finally {
                $writer.Dispose()
            }
        } finally {
            $stream.Dispose()
        }
        if (Test-Path -LiteralPath $Path) {
            $backupPath = Join-Path $directory (".{0}.bak.{1}.{2}" -f (Split-Path -Leaf $Path), $PID, (Short-Id))
            [System.IO.File]::Replace($tempPath, $Path, $backupPath)
            if (Test-Path -LiteralPath $backupPath) {
                try {
                    Remove-Item -LiteralPath $backupPath -Force -ErrorAction Stop
                } catch {
                    Write-Warning "JSON 旧备份清理失败，可稍后手动删除：$backupPath"
                }
            }
        } else {
            [System.IO.File]::Move($tempPath, $Path)
        }
    } catch {
        if (Test-Path -LiteralPath $tempPath) {
            Remove-Item -LiteralPath $tempPath -Force
        }
        throw
    }
}

function Remove-InactiveRuntimeVersions([string]$VersionsDir, [string]$KeepVersionDir, [string]$Root, $Previous) {
    if (-not (Test-Path -LiteralPath $VersionsDir)) {
        Fail "运行包 versions 目录不存在：$VersionsDir"
    }
    Assert-SafeRuntimePath $VersionsDir $Root
    Assert-SafeRuntimePath $KeepVersionDir $Root
    $keepFull = [System.IO.Path]::GetFullPath($KeepVersionDir).TrimEnd([System.IO.Path]::DirectorySeparatorChar)
    $keepName = Split-Path -Leaf $KeepVersionDir
    if (-not $keepName.StartsWith("nexus-web-ui-runtime-windows-x64-", [System.StringComparison]::OrdinalIgnoreCase)) {
        Fail "当前运行包版本 ID 不匹配：$keepName"
    }
    if (-not (Test-Path -LiteralPath $KeepVersionDir -PathType Container)) {
        Fail "当前运行包版本目录不存在：$KeepVersionDir"
    }
    $keepPackageRoot = Join-Path $KeepVersionDir $RuntimeDirName
    Assert-SafeRuntimePath $keepPackageRoot $Root
    if (-not (Test-Path -LiteralPath $keepPackageRoot -PathType Container)) {
        Fail "当前运行包主体不存在：$keepPackageRoot"
    }
    $readyPath = Join-Path $KeepVersionDir "ready.json"
    Assert-SafeRuntimePath $readyPath $Root
    if (-not (Test-Path -LiteralPath $readyPath -PathType Leaf)) {
        Fail "当前运行包版本缺少 ready 哨兵：$readyPath"
    }

    foreach ($entry in $Previous.Metadata) {
        Assert-SafeRuntimePath $entry.FullName $Root
        try {
            Remove-Item -LiteralPath $entry.FullName -Force -ErrorAction Stop
        } catch {
            Fail "新运行包已激活，但版本目录元数据清理失败：$($entry.FullName)"
        }
    }
    foreach ($entry in $Previous.Versions) {
        Assert-RuntimeNotInUse $Root
        Assert-SafeRuntimePath $entry.FullName $Root
        try {
            Remove-Item -LiteralPath $entry.FullName -Recurse -Force -ErrorAction Stop
        } catch {
            Fail "新运行包已激活，但旧运行包清理失败；请关闭正在使用运行包的程序后重试：$($entry.FullName)"
        }
    }

    $remaining = @(Get-ChildItem -LiteralPath $VersionsDir -Force)
    if ($remaining.Count -ne 1) {
        Fail "新运行包已激活，但 versions 目录没有收敛为单版本。"
    }
    $remainingFull = [System.IO.Path]::GetFullPath($remaining[0].FullName).TrimEnd([System.IO.Path]::DirectorySeparatorChar)
    if (-not $remainingFull.Equals($keepFull, [System.StringComparison]::OrdinalIgnoreCase)) {
        Fail "新运行包已激活，但 versions 目录保留的不是 current.json 指向版本。"
    }
    return $Previous.Versions.Count
}

function Install-Runtime([string]$SourceDir) {
    $root = Runtime-Root
    $versionsDir = Join-Path $root "versions"
    $stagingDir = Join-Path $root "staging"
    $txLockPath = Join-Path $root $TransactionLockName
    $lockPath = Join-Path $root "install.lock"
    $packageId = New-PackageId
    $installId = New-InstallId
    $stagingPath = Join-Path $stagingDir $installId
    $versionDir = Join-Path $versionsDir $packageId
    $stagingRuntime = Join-Path $stagingPath $RuntimeDirName
    $versionRuntime = Join-Path $versionDir $RuntimeDirName
    $packageBytes = Directory-SizeBytes $SourceDir

    New-Item -ItemType Directory -Force -Path $root | Out-Null
    Assert-SafeRuntimePath $stagingPath $root
    Assert-SafeRuntimePath $versionDir $root

    $txLockStream = Open-ExclusiveLock $txLockPath $root
    try {
        $lockStream = Open-ExclusiveLock $lockPath $root
        $ownsStaging = $false
        $ownsUnpublishedVersion = $false
        try {
            Assert-RuntimeNotInUse $root
            Ensure-DiskSpace $root $packageBytes
            if (Test-Path -LiteralPath $versionDir) {
                Fail "运行包版本目录已存在：$versionDir"
            }
            New-Item -ItemType Directory -Force -Path $stagingDir | Out-Null
            New-Item -ItemType Directory -Path $stagingPath -ErrorAction Stop | Out-Null
            $ownsStaging = $true
            Copy-Item -LiteralPath $SourceDir -Destination $stagingPath -Recurse -Force
            Validate-RuntimeSource $stagingRuntime
            New-Item -ItemType Directory -Force -Path $versionsDir | Out-Null
            $previous = Get-PreviousRuntimeEntries $versionsDir $root
            Assert-InstalledReleases $stagingRuntime $previous.Versions $root
            try {
                [IO.Directory]::Move($stagingPath, $versionDir)
                $ownsStaging = $false
                $ownsUnpublishedVersion = $true
                & icacls.exe $versionRuntime /grant "*S-1-15-2-2:(OI)(CI)(RX)" | Out-Null
                if ($LASTEXITCODE -ne 0) {
                    throw "无法准备 Windows 运行组件沙箱读取权限。"
                }
                Write-AtomicJson (Join-Path $versionDir "ready.json") @{
                    "package_id" = $packageId
                    "schema_version" = $SchemaVersion
                    "written_at_unix_ms" = Unix-Milliseconds
                }
                # A pre-lease helper may have started while the package was copied.
                Assert-RuntimeNotInUse $root
                Write-AtomicJson (Join-Path $root "current.json") @{
                    "package_id" = $packageId
                    "schema_version" = $SchemaVersion
                    "written_at_unix_ms" = Unix-Milliseconds
                }
                $ownsUnpublishedVersion = $false
            } catch {
                if ($ownsUnpublishedVersion) {
                    Remove-Item -LiteralPath $versionDir -Recurse -Force
                }
                throw
            }
            $removedVersions = Remove-InactiveRuntimeVersions $versionsDir $versionDir $root $previous
            if ($removedVersions -gt 0) {
                Write-Host "已清理旧运行包版本：$removedVersions 个。"
            }
        } finally {
            if ($ownsStaging) {
                Remove-Item -LiteralPath $stagingPath -Recurse -Force
            }
            Close-ExclusiveLock $lockStream
        }
    } finally {
        Close-ExclusiveLock $txLockStream
    }
    return $versionRuntime
}

Validate-RuntimeSource $RuntimeSrc
$installedRuntime = Install-Runtime $RuntimeSrc
Write-Host "运行包已安装：$installedRuntime"
Write-Host "current.json 已更新：$(Join-Path (Runtime-Root) 'current.json')"
Write-Host "运行包复制成功。"
Write-Host '安装完成。请回到 Web 面板点击“重新检测”。'
