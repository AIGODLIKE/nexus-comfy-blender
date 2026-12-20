function File-Sha256([string]$Path) {
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}

function Get-VerifiedRelease([string]$RuntimePath, [string]$Root) {
    $releaseName = "nexus_runtime_release.json"
    $path = Join-Path $RuntimePath $releaseName
    $card = Join-Path $RuntimePath $IdentityFileName
    Assert-SafeRuntimePath $path $Root
    Assert-SafeRuntimePath $card $Root
    $identity = Get-Content -LiteralPath $card -Raw -Encoding UTF8 | ConvertFrom-Json
    $hashes = Get-IdentityValue $identity "file_sha256"
    if ($hashes -isnot [PSCustomObject]) { Fail "无法核验组件身份。请核对安装包或联系维护者。" }
    $digests = @($hashes.PSObject.Properties | Where-Object {
        $parts = @($_.Name.Replace([char]92, [char]47).Split("/") | Where-Object { $_ -ne "." -and $_ -ne "" })
        $parts.Count -eq 1 -and $parts[0] -ceq $releaseName
    })
    if ($digests.Count -eq 0 -and -not (Test-Path -LiteralPath $path)) { return }
    if ($digests.Count -ne 1 -or -not (Test-Path -LiteralPath $path -PathType Leaf)) {
        Fail "组件发行号与身份文件不符。请核对安装包或联系维护者。"
    }
    $data = [IO.File]::ReadAllBytes($path)
    $sha = [Security.Cryptography.SHA256]::Create()
    try { $digest = [BitConverter]::ToString($sha.ComputeHash($data)).Replace("-", "").ToLowerInvariant() }
    finally { $sha.Dispose() }
    if ($digest -cne $digests[0].Value) {
        Fail "组件发行号与身份文件不符。请核对安装包或联系维护者。"
    }
    $raw = [Text.UTF8Encoding]::new($false, $true).GetString($data)
    # Two literal fields, in either order. Reject duplicate keys on Windows PowerShell 5.
    $schema = '"schema_version"\s*:\s*1'
    $number = '"version"\s*:\s*"(?<v>(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2})"'
    if (-not ($raw -cmatch "^\s*\{\s*(?:$schema\s*,\s*$number|$number\s*,\s*$schema)\s*\}\s*$") -or $Matches.v.Length -gt 64) {
        Fail "无法识别组件发行记录。"
    }
    return $Matches.v
}

function Assert-NewerRelease($Candidate, [string]$Installed) {
    if ($null -ne $Candidate) {
        $next = $Candidate.Split(".")
        $prior = $Installed.Split(".")
        for ($i = 0; $i -lt 3; $i++) {
            $order = ([bigint]$next[$i]).CompareTo([bigint]$prior[$i])
            if ($order -gt 0) { return }
            if ($order -lt 0) { break }
        }
    }
    Fail "保留已装运行组件 $Installed。请选择更高版本；同版本修复请参阅随包说明。"
}

function Get-PreviousRuntimeEntries([string]$VersionsDir, [string]$Root) {
    $inactive = @()
    $metadataFiles = @()
    foreach ($entry in (Get-ChildItem -LiteralPath $VersionsDir -Force)) {
        if (($VersionMetadataFiles -contains $entry.Name) -and (-not $entry.PSIsContainer)) {
            Assert-SafeRuntimePath $entry.FullName $Root
            $metadataFiles += $entry
            continue
        }
        if (-not $entry.Name.StartsWith("nexus-web-ui-runtime-windows-x64-", [System.StringComparison]::OrdinalIgnoreCase)) {
            Fail "存在无法识别的条目，停止清理旧运行包：$($entry.FullName)"
        }
        if (-not $entry.PSIsContainer) {
            Fail "旧运行包不是目录，停止清理：$($entry.FullName)"
        }
        Assert-SafeRuntimePath $entry.FullName $Root
        $inactive += $entry
    }

    return [PSCustomObject]@{ Versions = $inactive; Metadata = $metadataFiles }
}

function Test-SameRuntimeTree($Left, $Right) {
    if ((Test-IsReparsePoint $Left) -or (Test-IsReparsePoint $Right) -or $Left.PSIsContainer -ne $Right.PSIsContainer) {
        return $false
    }
    if (-not $Left.PSIsContainer) {
        return ($Left.Length -eq $Right.Length -and (File-Sha256 $Left.FullName) -ceq (File-Sha256 $Right.FullName))
    }
    $remaining = [Collections.Generic.Dictionary[string,object]]::new([StringComparer]::Ordinal)
    foreach ($child in (Get-ChildItem -LiteralPath $Right.FullName -Force)) {
        $remaining.Add($child.Name, $child)
    }
    foreach ($child in (Get-ChildItem -LiteralPath $Left.FullName -Force)) {
        if (-not $remaining.ContainsKey($child.Name) -or -not (Test-SameRuntimeTree $child $remaining[$child.Name])) { return $false }
        [void]$remaining.Remove($child.Name)
    }
    return $remaining.Count -eq 0
}

function Test-InterruptedInstall($Entry, [string]$StagingRuntime) {
    if ($Entry.Name -cnotmatch '^nexus-web-ui-runtime-windows-x64-local-install-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{8}$') { return $false }
    foreach ($child in (Get-ChildItem -LiteralPath $Entry.FullName -Force)) {
        if ($child.Name -ceq $RuntimeDirName) { continue }
        if ($child.PSIsContainer -or (Test-IsReparsePoint $child)) { return $false }
        if ($VersionMetadataFiles -notcontains $child.Name -and $child.Name -cne "ready.json" -and
            $child.Name -cnotmatch '^\.ready\.json\.tmp\.[0-9]+\.[0-9a-f]{8}$') { return $false }
    }
    $package = Join-Path $Entry.FullName $RuntimeDirName
    return Test-SameRuntimeTree (Get-Item -LiteralPath $StagingRuntime -Force) (Get-Item -LiteralPath $package -Force)
}

function Assert-InstalledReleases([string]$StagingRuntime, $Versions, [string]$Root) {
    $candidate = Get-VerifiedRelease $StagingRuntime $Root
    $current = Join-Path $Root "current.json"
    Assert-SafeRuntimePath $current $Root
    foreach ($entry in $Versions) {
        $package = Join-Path $entry.FullName $RuntimeDirName
        Assert-SafeRuntimePath $package $Root
        if (Test-Path -LiteralPath $package) {
            $installed = Get-VerifiedRelease $package $Root
            if ($null -ne $installed) {
                # Only an identical, unpublished standalone copy can be retried at the same release.
                if ($candidate -ceq $installed -and $null -eq (Get-PathItemOrNull $current) -and
                    (Test-InterruptedInstall $entry $StagingRuntime)) { continue }
                Assert-NewerRelease $candidate $installed
            }
        }
    }
}
