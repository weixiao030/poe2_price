param(
    [string]$Poe1Dir = "",
    [ValidateSet("auto", "localization", "zh-CN", "zh-TW", "config")]
    [string]$Poe1LanguageMode = "auto",
    [switch]$SkipExtract,
    [switch]$NoInstall,
    [switch]$SkipGameDirectoryMutex,
    [ValidateSet("", "all", "currency", "uniques", "none")]
    [string]$PatchScope = "",
    [bool]$PriceColors = $true,
    [ValidatePattern('\A(?:|(?:auto|[0-9a-fA-F]{6})(?:,(?:auto|[0-9a-fA-F]{6})){4})\z')]
    [string]$PricePalette = "",
    [string]$League = "",
    [string]$PoeCurrencySeason = "",
    [ValidateSet("", "auto", "fixed")][string]$LeagueMode = "",
    [bool]$LeagueIsCurrent = $true
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8

. (Join-Path $PSScriptRoot "poe1_patch_common.ps1")

$CodeToolsRoot = ConvertTo-Poe2LongPath -Path $PSScriptRoot
if ([string]::IsNullOrWhiteSpace($env:POE2_PATCH_ROOT)) {
    $RepoRoot = ConvertTo-Poe2LongPath -Path (Resolve-Path -LiteralPath (Join-Path $CodeToolsRoot "..")).Path
}
else {
    $RepoRoot = ConvertTo-Poe2LongPath -Path (Resolve-Path -LiteralPath $env:POE2_PATCH_ROOT).Path
}
Set-Location -LiteralPath $RepoRoot
$script:PatchVersion = "v1.1.25"
$script:GameDirectoryMutex = $null

function Resolve-Poe1UpdateDirectory {
    param([string]$Requested)

    if (-not [string]::IsNullOrWhiteSpace($Requested)) {
        return (Resolve-PoePatchManualSelection -RequestedGameVersion poe1 -Path $Requested).Path
    }
    $Candidates = @(Get-Poe1GameDirectoryCandidates -PreferredRoot (Split-Path -Parent $RepoRoot))
    if ($Candidates.Count -eq 1) { return [string]$Candidates[0].Path }
    if ($Candidates.Count -eq 0) {
        throw "没有找到 POE1 客户端，请从统一界面手动选择游戏目录。"
    }
    throw "检测到多个 POE1 客户端，请从统一界面选择本次要更新的客户端。"
}

function Publish-Poe1BuildStage {
    param(
        [Parameter(Mandatory = $true)][string]$Stage,
        [Parameter(Mandatory = $true)][string]$Destination
    )

    New-Item -ItemType Directory -Force -Path $Destination | Out-Null
    $StageFull = [System.IO.Path]::GetFullPath($Stage).TrimEnd('\', '/') + [System.IO.Path]::DirectorySeparatorChar
    foreach ($File in @(Get-ChildItem -LiteralPath $Stage -Recurse -File)) {
        $Relative = $File.FullName.Substring($StageFull.Length)
        $Target = Join-Path $Destination $Relative
        Copy-Poe2FileAtomically -Source $File.FullName -Destination $Target | Out-Null
    }
    # A cached result has no live CSVs. A recovered source has no error
    # JSON. Retire only known reports that no longer describe this build.
    $Reports = @("prices.csv", "matched_prices_detail.csv", "missing_prices.csv",
        "unique_word_prices_detail.csv", "missing_unique_word_prices.csv",
        "local_base_price_coverage.csv", "poe_ninja_variant_quotes.csv", "price_patch.report.json")
    foreach ($Source in @("poe_ninja", "poe2scout", "poedb_economy", "poecurrency_cn")) {
        $Reports += @("$($Source)_raw.json", "$($Source)_error.json")
    }
    foreach ($Name in $Reports) {
        $OldReport = Join-Path $Destination $Name
        if (-not (Test-Path -LiteralPath (Join-Path $Stage $Name)) -and
            (Test-Path -LiteralPath $OldReport -PathType Leaf)) {
            Remove-Item -LiteralPath $OldReport -Force -ErrorAction SilentlyContinue
        }
    }
}

function Publish-Poe1CachedResult {
    param([string]$CacheZip, $Metadata, $InstallInfo, [string]$Stage, [string]$Destination)

    New-Item -ItemType Directory -Force -Path $Stage | Out-Null
    $StagedZip = Join-Path $Stage "POE1物价补丁.zip"
    Copy-Poe2FileAtomically -Source $CacheZip -Destination $StagedZip | Out-Null
    if ((Get-FileHash -LiteralPath $StagedZip -Algorithm SHA256).Hash -ne $Metadata.zip_sha256) {
        throw "POE1 缓存包在校验后发生了变化。"
    }
    $Archive = [System.IO.Compression.ZipFile]::OpenRead($StagedZip)
    try {
        $Base = $Archive.GetEntry($InstallInfo.TcBaseItemsPath.Replace('\', '/'))
        $Words = $Archive.GetEntry($InstallInfo.TcWordsPath.Replace('\', '/'))
        [System.IO.Compression.ZipFileExtensions]::ExtractToFile($Base, (Join-Path $Stage "baseitemtypes.patched.datc64"))
        [System.IO.Compression.ZipFileExtensions]::ExtractToFile($Words, (Join-Path $Stage "words.patched.datc64"))
    }
    finally { $Archive.Dispose() }
    Write-Poe1JsonAtomically -Path (Join-Path $Stage "summary.json") -Value ([ordered]@{
        game_version = "poe1"
        primary_source_status = "cached"
        cache_saved_at_utc = $Metadata.saved_at_utc
        patch_scope = $Metadata.patch_scope
        price_source = $Metadata.price_source
        primary_source_used = $Metadata.primary_source_used
        source_rows_added = $Metadata.source_rows_added
        league = $Metadata.league
        poecurrency_season = $Metadata.poecurrency_season
        league_is_current = $Metadata.league_is_current
        colorize_price = $Metadata.colorize_price
        color_thresholds = $Metadata.color_thresholds
        unique_color_thresholds = $Metadata.unique_color_thresholds
        matched_items = $Metadata.matched_items
        unique_words_patched = $Metadata.unique_words_patched
    })
    Publish-Poe1BuildStage -Stage $Stage -Destination $Destination
}
function Get-Poe1PriceCacheKey {
    param(
        [string]$OutputKey, [string]$InstallKind, [string]$Language, [string]$Scope,
        [string]$Source, [string]$LeagueCacheToken, [bool]$IsCurrent, [bool]$Colorize = $true, [string]$Palette = ""
    )
    # Short ASCII directory names keep atomic replacement paths below MAX_PATH.
    $Identity = [string]::Join('|', @(
            'poe1-color-v2', $Palette, $OutputKey, $InstallKind, $Language, $Scope, $Source, $LeagueCacheToken, $IsCurrent, $Colorize
        ))
    if ($Source -eq "poecurrency-cn" -and $Scope -in @("all", "currency")) {
        $Identity += "|cn-market-v1"
    }
    return (Get-Poe2TextSha256Hex -Text $Identity).Substring(0, 32)
}

function Get-Poe1MatchingCacheMetadata {
    param([string]$Path, [string]$Key)
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return $null }
    try {
        $Metadata = Get-Content -LiteralPath $Path -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($Metadata.game_version -eq "poe1" -and $Metadata.cache_key -eq $Key -and
            $Metadata.zip_sha256 -match '^[a-f0-9]{64}$') {
            return $Metadata
        }
    }
    catch { Write-Warning "POE1 缓存记录无法读取：$($_.Exception.Message)" }
    return $null
}

function Test-Poe1CacheUsable {
    param(
        [Parameter(Mandatory = $true)][string]$CacheZip,
        $Metadata,
        [Parameter(Mandatory = $true)][string]$CurrentBaseItems,
        [Parameter(Mandatory = $true)][string]$CurrentWords,
        [Parameter(Mandatory = $true)]$InstallInfo,
        [Parameter(Mandatory = $true)][string]$RepoRoot
    )

    if ($null -eq $Metadata -or -not (Test-Path -LiteralPath $CacheZip -PathType Leaf)) { return $false }
    try {
        if ($Metadata.baseitems_path -ne $InstallInfo.TcBaseItemsPath -or
            $Metadata.words_path -ne $InstallInfo.TcWordsPath -or
            $Metadata.zip_sha256 -ne (Get-FileHash -LiteralPath $CacheZip -Algorithm SHA256).Hash) { return $false }
        Assert-Poe1PatchZipCompatible -ZipPath $CacheZip -InstallInfo $InstallInfo `
            -CurrentBaseItems $CurrentBaseItems -CurrentWords $CurrentWords -RepoRoot $RepoRoot
        return $true
    }
    catch {
        Write-Warning "忽略不可用的 POE1 价格缓存：$($_.Exception.Message)"
        return $false
    }
}

function Write-Poe1Bundles2InstalledState {
    param([Parameter(Mandatory = $true)][string]$RestoreZip, $Fingerprint = $null)

    if ($null -eq $Fingerprint) { $Fingerprint = Get-Poe1Bundles2MutationFingerprint -Poe1Dir $Poe1Dir }
    $RestoreHash = (Get-FileHash -LiteralPath $RestoreZip -Algorithm SHA256 -ErrorAction Stop).Hash.ToLowerInvariant()
    $PreviousState = Get-Poe1Bundles2InstalledState -Path $Poe1Bundles2InstalledStatePath -InstallInfo $InstallInfo
    if ($PreviousState -and $PreviousState.restore_zip_sha256 -eq $RestoreHash -and
        $PreviousState.bundles2_fingerprint.inventory_sha256 -eq $Fingerprint.inventory_sha256) {
        return $Fingerprint
    }
    Write-Poe1JsonAtomically -Path $Poe1Bundles2InstalledStatePath -Value ([ordered]@{
            kind = "poe1-price-patch-bundles2-installed-state"
            version = 1
            updated_at = (Get-Date).ToUniversalTime().ToString("o", [System.Globalization.CultureInfo]::InvariantCulture)
            install_kind = $InstallInfo.InstallKind
            target_path = $InstallInfo.TcBaseItemsPath
            restore_zip_sha256 = $RestoreHash
            bundles2_fingerprint = $Fingerprint
        })
    return $Fingerprint
}

function Publish-Poe1PhysicalRestoreZip {
    param([Parameter(Mandatory = $true)][string]$Source)

    $SourceFull = (Resolve-Path -LiteralPath $Source).Path
    $DestinationFull = [System.IO.Path]::GetFullPath($PersistentPhysicalRestore)
    if (-not $SourceFull.Equals($DestinationFull, [System.StringComparison]::OrdinalIgnoreCase)) {
        Copy-Poe2FileAtomically -Source $SourceFull -Destination $DestinationFull | Out-Null
    }
    Assert-Poe1PhysicalRestoreZip -ZipPath $DestinationFull -InstallInfo $InstallInfo `
        -CurrentBaseItems $Extracted.LocalizedBaseItems -RepoRoot $RepoRoot -Poe1Dir $Poe1Dir | Out-Null
    return $DestinationFull
}

function New-CleanPoe1PhysicalRestoreZipFromPatchedState {
    param([Parameter(Mandatory = $true)][string]$OutputZip)

    $TempRoot = Join-Path $env:TEMP ([string]::Concat("poe1_clean_restore_migration_", [Guid]::NewGuid().ToString("N")))
    $SandboxRoot = Join-Path $TempRoot "sandbox"
    $SandboxBundles2 = Join-Path $SandboxRoot "Bundles2"
    $CleanBaseItems = ""
    try {
        Write-Host "正在离线清理旧 POE1 价格层并重建安全还原基线；真实游戏文件不会被修改..." -ForegroundColor Yellow
        Assert-Poe2GameFilesAvailable -Poe2Dir $Poe1Dir -IndexPath (Join-Path $Poe1Dir "Bundles2\_.index.bin")
        $MigrationPrecondition = Get-Poe1Bundles2MutationFingerprint -Poe1Dir $Poe1Dir
        New-Item -ItemType Directory -Force -Path $SandboxBundles2 | Out-Null
        foreach ($Name in @("_.index.bin", "_.index.high.bin", "_.index.low.bin", ".index.dbg")) {
            $Source = Join-Path $Poe1Dir ("Bundles2\" + $Name)
            if (Test-Path -LiteralPath $Source -PathType Leaf) {
                Copy-Item -LiteralPath $Source -Destination (Join-Path $SandboxBundles2 $Name) -Force
            }
        }
        Assert-Poe1File -Path (Join-Path $SandboxBundles2 "_.index.bin") -Name "沙盒 Bundles2\_.index.bin"
        $SourceLib = Join-Path $Poe1Dir "Bundles2\LibGGPK3"
        if (Test-Path -LiteralPath $SourceLib -PathType Container) {
            Copy-Item -LiteralPath $SourceLib -Destination $SandboxBundles2 -Recurse -Force
        }
        Assert-Poe1Bundles2MutationFingerprintCurrent -Expected $MigrationPrecondition -Poe1Dir $Poe1Dir | Out-Null

        $MigrationDotnet = Ensure-DotNet8Runtime -RepoRoot $RepoRoot
        Invoke-Poe1LogicalRestoreWithRetry -Poe1Dir $SandboxRoot -InstallInfo $InstallInfo `
            -LogicalRestoreZip $LogicalRestoreZip -RepoRoot $RepoRoot -Dotnet $MigrationDotnet
        $CleanBaseItems = Get-Poe1ZipEntryTempFile -ZipPath $LogicalRestoreZip -EntryName $InstallInfo.TcBaseItemsPath
        $Created = New-Poe1PhysicalRestoreZip -Poe1Dir $SandboxRoot -InstallInfo $InstallInfo `
            -CurrentBaseItems $CleanBaseItems -OutputZip $OutputZip -RepoRoot $RepoRoot -OfficialBaseDir $Poe1Dir
        Assert-Poe1PhysicalRestoreZip -ZipPath $Created -InstallInfo $InstallInfo `
            -CurrentBaseItems $CleanBaseItems -RepoRoot $RepoRoot `
            -Poe1Dir $SandboxRoot -OfficialBaseDir $Poe1Dir -RequireCurrentPhysical | Out-Null
        Assert-Poe1Bundles2MutationFingerprintCurrent -Expected $MigrationPrecondition -Poe1Dir $Poe1Dir | Out-Null
        Write-Host "POE1 干净还原基线已在离线沙盒中重建并验证。" -ForegroundColor Green
        return $Created
    }
    finally {
        if (-not [string]::IsNullOrWhiteSpace($CleanBaseItems) -and (Test-Path -LiteralPath $CleanBaseItems -PathType Leaf)) {
            Remove-Item -LiteralPath $CleanBaseItems -Force -ErrorAction SilentlyContinue
        }
        if (Test-Path -LiteralPath $TempRoot -PathType Container) {
            Remove-Item -LiteralPath $TempRoot -Recurse -Force -ErrorAction SilentlyContinue
        }
    }
}

function New-CleanPoe1LogicalRestoreZipFromPatchedState {
    param(
        [Parameter(Mandatory = $true)][string]$CurrentBaseItems,
        [Parameter(Mandatory = $true)][string]$CurrentWords,
        [Parameter(Mandatory = $true)][string]$OutputZip
    )

    $TempRoot = Join-Path $env:TEMP ([string]::Concat("poe1_logical_restore_migration_", [Guid]::NewGuid().ToString("N")))
    $CleanLayerZip = Join-Path $TempRoot "clean-layer.zip"
    $CleanBaseItems = Join-Path $TempRoot "baseitemtypes.clean.datc64"
    $CleanWords = Join-Path $TempRoot "words.clean.datc64"
    try {
        New-Item -ItemType Directory -Force -Path $TempRoot | Out-Null
        Write-Host "没有可用的 POE1 专属基线，正在只清理本工具价格标记并离线重建..." -ForegroundColor Yellow
        $Python = Ensure-PythonRequests -RepoRoot $RepoRoot
        $Result = Invoke-Poe2Python -Python $Python -ArgumentList @(
            (Join-Path $CodeToolsRoot "build_poe1_price_patch.py"),
            "--patch-scope", "none",
            "--fallback-price-sources", "none",
            "--tc-baseitems", $CurrentBaseItems,
            "--tc-words", $CurrentWords,
            "--out-dir", $TempRoot,
            "--output-zip", $CleanLayerZip,
            "--patched-dat", $CleanBaseItems,
            "--patched-words", $CleanWords,
            "--game-path", $InstallInfo.TcBaseItemsPath,
            "--words-game-path", $InstallInfo.TcWordsPath,
            "--patch-script", (Join-Path $CodeToolsRoot "poe2_name_price_patch.py"),
            "--no-uniques",
            "--strict-feature-cleanup"
        )
        if ($Result.ExitCode -ne 0) {
            throw "POE1 自动清理迁移失败，退出码：$($Result.ExitCode)。$($Result.Text)"
        }
        Assert-Poe1File -Path $CleanBaseItems -Name "清理后的 POE1 BaseItemTypes"
        Assert-Poe1File -Path $CleanWords -Name "清理后的 POE1 Words"
        if (Test-Poe1BaseItemsLookPatched -SourceDat $CleanBaseItems -RepoRoot $RepoRoot) {
            throw "POE1 清理后的 BaseItemTypes 仍包含价格标记。"
        }
        if (Test-Poe1WordsLookPatched -SourceWords $CleanWords -RepoRoot $RepoRoot) {
            throw "POE1 清理后的 Words 仍包含价格标记。"
        }
        if (-not (Test-Poe1BaseItemsCompatible -LeftDat $CleanBaseItems -RightDat $CurrentBaseItems -RepoRoot $RepoRoot)) {
            throw "POE1 清理后的 BaseItemTypes 结构发生了非预期变化。"
        }
        $Created = New-Poe1LogicalRestoreZip -BaseItems $CleanBaseItems -Words $CleanWords `
            -OutputZip $OutputZip -InstallInfo $InstallInfo -RepoRoot $RepoRoot
        if (-not (Test-Poe1LogicalRestoreZip -ZipPath $Created -InstallInfo $InstallInfo `
                -CurrentBaseItems $CurrentBaseItems -CurrentWords $CurrentWords -RepoRoot $RepoRoot)) {
            throw "POE1 自动生成的专属还原基线未通过最终校验。"
        }
        return $Created
    }
    finally {
        if (Test-Path -LiteralPath $TempRoot -PathType Container) {
            Remove-Item -LiteralPath $TempRoot -Recurse -Force -ErrorAction SilentlyContinue
        }
    }
}

function Ensure-Poe1PhysicalRestoreZip {
    param([Parameter(Mandatory = $true)][bool]$SourceLooksPatched, [ref]$ReusedFingerprint)

    $InstalledState = Get-Poe1Bundles2InstalledState -Path $Poe1Bundles2InstalledStatePath -InstallInfo $InstallInfo
    $Candidates = New-Object System.Collections.Generic.List[object]
    foreach ($Name in $PhysicalRestoreNames) {
        foreach ($Path in @((Join-Path $PersistentDir $Name), (Join-Path $RestoreDir $Name))) {
            if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { continue }
            try {
                $Manifest = Assert-Poe1PhysicalRestoreZip -ZipPath $Path -InstallInfo $InstallInfo `
                    -CurrentBaseItems $Extracted.LocalizedBaseItems -RepoRoot $RepoRoot -Poe1Dir $Poe1Dir
                $Resolved = (Resolve-Path -LiteralPath $Path).Path
                # The persistent copy is first. Once its full ZIP digest and
                # installed fingerprint match, other copies are byte-identical
                # or stale. Do not decompress a second full LibGGPK3 backup.
                if ($InstalledState -and (Test-Poe1Bundles2InstalledStateCurrent `
                        -State $InstalledState -RestoreZip $Resolved -Poe1Dir $Poe1Dir)) {
                    if (-not $Resolved.Equals([IO.Path]::GetFullPath($PersistentPhysicalRestore), [StringComparison]::OrdinalIgnoreCase)) {
                        $Resolved = Publish-Poe1PhysicalRestoreZip -Source $Resolved
                    }
                    if ($null -ne $ReusedFingerprint) { $ReusedFingerprint.Value = $InstalledState.bundles2_fingerprint }
                    return $Resolved
                }
                $Candidates.Add([pscustomobject]@{
                        Path = $Resolved
                        Manifest = $Manifest
                    })
            }
            catch {
                Write-Warning "忽略不可用的 POE1 真实还原包：$($_.Exception.Message)"
            }
        }
    }

    if ($null -ne $InstalledState) {
        Write-Warning "未找到与上次安装状态匹配的真实还原包，将刷新安全还原基线。$script:LastPoe1Bundles2InstalledStateError"
    }

    $CurrentCandidates = New-Object System.Collections.Generic.List[object]
    foreach ($Candidate in $Candidates) {
        try {
            Assert-Poe1PhysicalRestoreCurrent -Manifest $Candidate.Manifest -Poe1Dir $Poe1Dir | Out-Null
            $CurrentCandidates.Add($Candidate)
        }
        catch {
            # Stale pre-install snapshots are migrated below when the active
            # DAT still contains this tool's price layer.
        }
    }
    if ($CurrentCandidates.Count -gt 0) {
        $Selected = @($CurrentCandidates | Sort-Object { (Get-Item -LiteralPath $_.Path).LastWriteTimeUtc } -Descending)[0]
        return Publish-Poe1PhysicalRestoreZip -Source $Selected.Path
    }

    if ($SourceLooksPatched) {
        $Migrated = New-CleanPoe1PhysicalRestoreZipFromPatchedState -OutputZip $PhysicalRestoreOut
        return Publish-Poe1PhysicalRestoreZip -Source $Migrated
    }

    Write-Host "正在备份 Bundles2 索引与 LibGGPK3；首次运行可能需要一些时间..." -ForegroundColor Yellow
    $Created = New-Poe1PhysicalRestoreZip -Poe1Dir $Poe1Dir -InstallInfo $InstallInfo `
        -CurrentBaseItems $Extracted.LocalizedBaseItems -OutputZip $PhysicalRestoreOut -RepoRoot $RepoRoot
    return Publish-Poe1PhysicalRestoreZip -Source $Created
}

try {
    $Poe1Dir = Resolve-Poe1UpdateDirectory -Requested $Poe1Dir
    if (-not $SkipGameDirectoryMutex) {
        $script:GameDirectoryMutex = Enter-Poe2GameDirectoryMutex -Poe2Dir $Poe1Dir
    }
    try {
        Save-PoePatchGameDirectory -GameVersion poe1 -GameDirectory $Poe1Dir | Out-Null
        Save-Poe1LanguageMode -LanguageMode $Poe1LanguageMode | Out-Null
    }
    catch {
        Write-Warning "无法保存最近使用的 POE1 目录，本次更新仍会继续：$($_.Exception.Message)"
    }

    if ([string]::IsNullOrWhiteSpace($PatchScope)) { $PatchScope = "all" }
    $InstallInfo = Get-Poe1InstallInfo -GameDirectory $Poe1Dir -LanguageMode $Poe1LanguageMode
    $DisplayLanguage = Get-Poe1DisplayLanguageName -Name $InstallInfo.LanguageName
    $IsChinaClient = [bool]$InstallInfo.IsChina -or [string]$InstallInfo.InstallKind -like "POE1-CN-*"
    if ($PatchScope -ne "none") {
        $SelectedLeague = Resolve-PoePatchLeagueSelection -GameVersion "poe1" `
            -League $League -PoeCurrencySeason $PoeCurrencySeason -LeagueMode $LeagueMode `
            -LeagueIsCurrent $LeagueIsCurrent -China:$IsChinaClient -TimeoutSeconds 10
        $League = [string]$SelectedLeague.PoeNinjaLeague
        $PoeCurrencySeason = [string]$SelectedLeague.PoeCurrencySeason
        $LeagueIsCurrent = if ($IsChinaClient) { [bool]$SelectedLeague.UseCurrentEndpoint } else { [bool]$SelectedLeague.IsCurrent }
        Write-Host "价格赛季：$(if ($SelectedLeague.Value) { $SelectedLeague.Value } else { '国服当前赛季' })" -ForegroundColor Cyan
        if ($SelectedLeague.DiscoveryFallback) { Write-Warning $SelectedLeague.DiscoveryMessage }
        if ($IsChinaClient -and $League) { Write-Host "国际服补缺参考：$League" -ForegroundColor Cyan }
    }
    $CanUseSeasonCache = $PatchScope -ne "none" -and (-not $IsChinaClient -or -not [string]::IsNullOrWhiteSpace($PoeCurrencySeason))
    $PriceSource = if ($IsChinaClient) {
        "poecurrency-cn"
    }
    else {
        "poe-ninja"
    }
    $OutputKey = Get-Poe1PatchOutputKey -Poe1Dir $Poe1Dir
    $ClientOutputRoot = Join-Path $RepoRoot ("output\poe1\" + $OutputKey)
    $DatDir = Join-Path $ClientOutputRoot "dat_files_latest"
    $OutDir = Join-Path $ClientOutputRoot "price_patch_latest"
    $RestoreDir = Join-Path $ClientOutputRoot "restore"
    $LogicalRestoreName = Get-Poe1LogicalRestoreZipName -InstallInfo $InstallInfo
    $PhysicalRestoreName = Get-Poe1PhysicalRestoreZipName -InstallInfo $InstallInfo
    $PhysicalRestoreNames = @(Get-Poe1PhysicalRestoreZipCandidateNames -InstallInfo $InstallInfo)
    $LogicalRestoreOut = Join-Path $RestoreDir $LogicalRestoreName
    $PhysicalRestoreOut = Join-Path $RestoreDir $PhysicalRestoreName
    $PersistentDir = Join-Path $Poe1Dir ".poe1-price-patch"
    $PersistentLogicalRestore = Join-Path $PersistentDir $LogicalRestoreName
    $PersistentPhysicalRestore = Join-Path $PersistentDir $PhysicalRestoreName
    $Poe1Bundles2InstalledStatePath = Get-Poe1Bundles2InstalledStatePath -PersistentDir $PersistentDir -InstallInfo $InstallInfo
    $PatchZip = Join-Path $OutDir "POE1物价补丁.zip"
    $PatchFolderZip = Join-Path $RepoRoot "POE1物价补丁.zip"
    $PatchedDat = Join-Path $OutDir "baseitemtypes.patched.datc64"
    $PatchedWords = Join-Path $OutDir "words.patched.datc64"

    Write-Host "POE1 物价补丁更新器 $script:PatchVersion" -ForegroundColor Green
    Write-Host "游戏目录：$Poe1Dir"
    Write-Host "客户端  ：$($InstallInfo.DisplayName)" -ForegroundColor Cyan
    Write-Host "安装模式：$($InstallInfo.Mode)" -ForegroundColor Cyan
    $ConfiguredLanguageText = if ([string]::IsNullOrWhiteSpace([string]$InstallInfo.ConfiguredLanguage)) { "未读取到" } else { [string]$InstallInfo.ConfiguredLanguage }
    Write-Host "配置语言：$ConfiguredLanguageText" -ForegroundColor Cyan
    Write-Host "写入语言：$DisplayLanguage ($($InstallInfo.EffectiveLanguageCode))" -ForegroundColor Cyan
    Write-Host "语言模式：$($InstallInfo.LanguageMode)；$($InstallInfo.LanguageSelectionReason)" -ForegroundColor Cyan
    Write-Host "价格单位：混沌石 / 神圣石 (C/D)" -ForegroundColor Cyan
    Write-Host "更新范围：$PatchScope" -ForegroundColor Cyan
    $SourceLabel = if ($PatchScope -eq "uniques") { "poe.ninja 传奇参考价" }
        elseif ($PatchScope -eq "none") { "仅清除价签" }
        else { $PriceSource }
    Write-Host "数据来源：$SourceLabel" -ForegroundColor Cyan
    if ($InstallInfo.LanguageDefaulted) { Write-Warning $InstallInfo.LanguageDefaultReason }

    Assert-Poe1File -Path (Join-Path $CodeToolsRoot "build_poe1_price_patch.py") -Name "POE1 价格构建器"
    Assert-Poe1File -Path (Join-Path $CodeToolsRoot "poe2_name_price_patch.py") -Name "DAT 写入器"
    if ($InstallInfo.Mode -eq "Bundles2") {
        Assert-Poe1File -Path (Join-Path $Poe1Dir "Bundles2\_.index.bin") -Name "Bundles2\_.index.bin"
    }
    else {
        Assert-Poe1File -Path (Join-Path $Poe1Dir "Content.ggpk") -Name "Content.ggpk"
    }

    New-Item -ItemType Directory -Force -Path $DatDir, $OutDir, $RestoreDir | Out-Null
    if (-not $SkipExtract) {
        Write-Poe1Step "从 $($InstallInfo.Mode) 精确提取 POE1 DAT"
        $Extracted = Invoke-Poe1ExtractDatFiles -Poe1Dir $Poe1Dir -InstallInfo $InstallInfo `
            -RepoRoot $RepoRoot -DestinationDirectory $DatDir
    }
    else {
        $Extracted = [pscustomobject]@{
            LocalizedBaseItems = Join-Path $DatDir $InstallInfo.LanguageFileSlug
            LocalizedWords = Join-Path $DatDir $InstallInfo.WordsFileSlug
            EnglishBaseItems = Join-Path $DatDir (($InstallInfo.EnBaseItemsPath -replace '/', '_'))
            EnglishWords = Join-Path $DatDir (($InstallInfo.EnWordsPath -replace '/', '_'))
        }
    }
    Assert-Poe1File -Path $Extracted.LocalizedBaseItems -Name "$DisplayLanguage BaseItemTypes.datc64"
    Assert-Poe1File -Path $Extracted.LocalizedWords -Name "$DisplayLanguage Words.datc64"
    $CurrentDat = Get-Poe1DatInspection -RepoRoot $RepoRoot -BaseItems $Extracted.LocalizedBaseItems -Words $Extracted.LocalizedWords
    $CurrentBasePatched = $CurrentDat.baseitems.patched
    $CurrentWordsPatched = $CurrentDat.words.patched

    Write-Poe1Step "准备独立 POE1 还原底板"
    $LogicalRestoreZip = ""
    # Clean names may come from a newer localization with unchanged DAT structure.
    # Reuse the previous baseline only while our own price layer is present.
    $LogicalRestoreCandidates = @()
    if ($CurrentBasePatched -or $CurrentWordsPatched) {
        $LogicalRestoreCandidates = @($PersistentLogicalRestore, $LogicalRestoreOut)
    }
    foreach ($Candidate in $LogicalRestoreCandidates) {
        if (Test-Poe1LogicalRestoreZip -ZipPath $Candidate -InstallInfo $InstallInfo `
            -CurrentBaseItems $Extracted.LocalizedBaseItems -CurrentWords $Extracted.LocalizedWords -RepoRoot $RepoRoot) {
            $LogicalRestoreZip = (Resolve-Path -LiteralPath $Candidate).Path
            break
        }
    }
    if ([string]::IsNullOrWhiteSpace($LogicalRestoreZip)) {
        if ($CurrentBasePatched -or $CurrentWordsPatched) {
            try {
                $LogicalRestoreZip = New-CleanPoe1LogicalRestoreZipFromPatchedState `
                    -CurrentBaseItems $Extracted.LocalizedBaseItems `
                    -CurrentWords $Extracted.LocalizedWords `
                    -OutputZip $LogicalRestoreOut
            }
            catch {
                throw "POE1 专属基线缺失，自动清理迁移也无法通过严格校验：$($_.Exception.Message)。为避免损坏游戏，已拒绝写入；请通过游戏平台校验/修复后重试。"
            }
        }
        else {
            $LogicalRestoreZip = New-Poe1LogicalRestoreZip -BaseItems $Extracted.LocalizedBaseItems `
                -Words $Extracted.LocalizedWords -OutputZip $LogicalRestoreOut -InstallInfo $InstallInfo -RepoRoot $RepoRoot
        }
    }
    if (-not $NoInstall) {
        New-Item -ItemType Directory -Force -Path $PersistentDir | Out-Null
        if (-not ([System.IO.Path]::GetFullPath($LogicalRestoreZip)).Equals(
                [System.IO.Path]::GetFullPath($PersistentLogicalRestore),
                [System.StringComparison]::OrdinalIgnoreCase
            )) {
            Copy-Poe2FileAtomically -Source $LogicalRestoreZip -Destination $PersistentLogicalRestore | Out-Null
        }
        $LogicalRestoreZip = $PersistentLogicalRestore
    }

    $PhysicalRestoreZip = ""
    $Poe1Bundles2WritePrecondition = $null
    $ReusedFingerprint = $null
    if ($InstallInfo.Mode -eq "Bundles2" -and -not $NoInstall) {
        $PhysicalRestoreZip = Ensure-Poe1PhysicalRestoreZip `
            -SourceLooksPatched ($CurrentBasePatched -or $CurrentWordsPatched) -ReusedFingerprint ([ref]$ReusedFingerprint)
        $Poe1Bundles2WritePrecondition = if ($ReusedFingerprint) { $ReusedFingerprint }
            else { Get-Poe1Bundles2MutationFingerprint -Poe1Dir $Poe1Dir }
    }

    Write-Poe1Step "获取实时 POE1 价格并生成 C/D 补丁"
    $Python = Ensure-PythonRequests -RepoRoot $RepoRoot
    $LeagueCacheToken = Get-PoePatchLeagueCacheToken -ScoutLeague $League -PoeNinjaLeague $League -PoeCurrencySeason $PoeCurrencySeason
    $CacheKey = Get-Poe1PriceCacheKey -OutputKey $OutputKey -InstallKind $InstallInfo.InstallKind `
        -Language $InstallInfo.EffectiveLanguageCode -Scope $PatchScope -Source $PriceSource `
        -LeagueCacheToken $LeagueCacheToken -IsCurrent $LeagueIsCurrent -Colorize $PriceColors -Palette $PricePalette
    $CacheDir = Join-Path $RepoRoot ("output\poe1_price_patch_cache\" + $CacheKey)
    $CachedPatchZip = Join-Path $CacheDir "POE1物价补丁.zip"
    $CacheMetadata = Join-Path $CacheDir "metadata.json"
    $Previous = if ($CanUseSeasonCache) { Get-Poe1MatchingCacheMetadata -Path $CacheMetadata -Key $CacheKey }
    $BuildStage = Join-Path $ClientOutputRoot ([string]::Concat(".build-", [Guid]::NewGuid().ToString("N")))
    New-Item -ItemType Directory -Force -Path $BuildStage | Out-Null
    $BuildFailed = $false
    $BuildFailure = ""
    $PriceNotice = ""
    try {
        $StagePatchZip = Join-Path $BuildStage "POE1物价补丁.zip"
        $StagePatchedDat = Join-Path $BuildStage "baseitemtypes.patched.datc64"
        $StagePatchedWords = Join-Path $BuildStage "words.patched.datc64"
        $BuilderArgs = @(
            (Join-Path $CodeToolsRoot "build_poe1_price_patch.py"),
            "--price-source", $PriceSource,
            "--tc-baseitems", $Extracted.LocalizedBaseItems,
            "--tc-words", $Extracted.LocalizedWords,
            "--out-dir", $BuildStage,
            "--published-zip", $PatchZip,
            "--patch-scope", $PatchScope,
            "--league-is-current", $(if ($LeagueIsCurrent) { "true" } else { "false" }),
            "--output-zip", $StagePatchZip,
            "--patched-dat", $StagePatchedDat,
            "--patched-words", $StagePatchedWords,
            "--game-path", $InstallInfo.TcBaseItemsPath,
            "--words-game-path", $InstallInfo.TcWordsPath,
            "--patch-script", (Join-Path $CodeToolsRoot "poe2_name_price_patch.py")
        )
        if (-not [string]::IsNullOrWhiteSpace([string]$Extracted.EnglishBaseItems) -and
            (Test-Path -LiteralPath $Extracted.EnglishBaseItems -PathType Leaf)) {
            $BuilderArgs += @("--en-baseitems", $Extracted.EnglishBaseItems)
        }
        if (-not [string]::IsNullOrWhiteSpace([string]$Extracted.EnglishWords) -and
            (Test-Path -LiteralPath $Extracted.EnglishWords -PathType Leaf)) {
            $BuilderArgs += @("--en-words", $Extracted.EnglishWords)
        }
        else {
            # Localized Words also carries an English identity in each row.
            # Never consult the default English table from a previous client.
            $BuilderArgs += @("--en-words", $Extracted.LocalizedWords)
        }
        if ($Previous -and $Previous.patched_base_sha256 -eq $CurrentDat.baseitems.sha256 -and
            $Previous.patched_words_sha256 -eq $CurrentDat.words.sha256) {
            $BuilderArgs += "--preserve-unmatched"
        }
        if ($Previous -and [int]$Previous.source_rows_added.poe2scout -gt 0) {
            $BuilderArgs += @("--previous-base-source", "poe2scout")
        }
        if ($CurrentBasePatched -or $CurrentWordsPatched) {
            $BuilderArgs += @("--baseline-zip", $LogicalRestoreZip)
        }
        if (-not $PriceColors) { $BuilderArgs += "--no-colorize-price" }
        elseif ($PricePalette) { $BuilderArgs += @("--price-palette", $PricePalette) }
        if (-not [string]::IsNullOrWhiteSpace($League)) {
            $BuilderArgs += @(
                "--league", $League,
                "--fallback-price-sources", "poe2scout"
            )
        }
        if ($PriceSource -eq "poecurrency-cn") {
            $BuilderArgs += @("--poecurrency-summary-url", (Get-PoePatchChinaSummaryUrl -GameVersion poe1 -Season $PoeCurrencySeason -UseCurrentEndpoint $LeagueIsCurrent))
            if (-not $League) { $BuilderArgs += @("--no-international-reference", "--fallback-price-sources", "none") }
        }
        $Result = Invoke-Poe2Python -Python $Python -ArgumentList $BuilderArgs
        if ($Result.ExitCode -ne 0) {
            throw "POE1 实时价格构建失败，退出码：$($Result.ExitCode)。$($Result.Text)"
        }
        Assert-Poe1File -Path $StagePatchZip -Name "POE1物价补丁.zip"
        Assert-Poe1PatchZipCompatible -ZipPath $StagePatchZip -InstallInfo $InstallInfo `
            -CurrentBaseItems $Extracted.LocalizedBaseItems -CurrentWords $Extracted.LocalizedWords -RepoRoot $RepoRoot
    }
    catch {
        $BuildFailed = $true
        $BuildFailure = $_.Exception.Message
    }

    if (-not $BuildFailed) {
        Assert-Poe1File -Path (Join-Path $BuildStage "POE1物价补丁.zip") -Name "POE1物价补丁.zip"
        Publish-Poe1BuildStage -Stage $BuildStage -Destination $OutDir
        $Summary = Get-Content -LiteralPath (Join-Path $BuildStage "summary.json") -Raw -Encoding UTF8 | ConvertFrom-Json
        if (@($Summary.feature_degradations).Count -gt 0) {
            $PriceNotice = "uniques-unavailable"
        }
        elseif ($Summary.partial_prices) {
            $PriceNotice = "partial"
        }
        if ($CanUseSeasonCache -and -not $PriceNotice) {
            New-Item -ItemType Directory -Force -Path $CacheDir | Out-Null
            Copy-Poe2FileAtomically -Source $PatchZip -Destination $CachedPatchZip | Out-Null
            Write-Poe1JsonAtomically -Path $CacheMetadata -Value ([ordered]@{
                    game_version = "poe1"
                    cache_key = $CacheKey
                    colorize_price = $PriceColors
                    color_thresholds = $Summary.color_thresholds
                    unique_color_thresholds = $Summary.unique_color_thresholds
                    matched_items = $Summary.matched_items
                    unique_words_patched = $Summary.unique_words_patched
                    zip_sha256 = (Get-FileHash -LiteralPath $CachedPatchZip -Algorithm SHA256).Hash
                    patched_base_sha256 = (Get-FileHash -LiteralPath $StagePatchedDat -Algorithm SHA256).Hash
                    patched_words_sha256 = (Get-FileHash -LiteralPath $StagePatchedWords -Algorithm SHA256).Hash
                    patch_scope = $PatchScope
                    price_source = $PriceSource
                    primary_source_used = $Summary.primary_source_used
                    source_rows_added = $Summary.source_rows_added
                    league = $League
                    poecurrency_season = $PoeCurrencySeason
                    league_is_current = [bool]$LeagueIsCurrent
                    install_kind = [string]$InstallInfo.InstallKind
                    baseitems_path = [string]$InstallInfo.TcBaseItemsPath
                    words_path = [string]$InstallInfo.TcWordsPath
                    compatibility_sha256 = [string]$CurrentDat.baseitems.signature.compatibility_sha256
                    saved_at_utc = (Get-Date).ToUniversalTime().ToString("o")
                })
        }
    }
    else {
        Write-Warning "实时构建失败：$BuildFailure"
        if ($CanUseSeasonCache -and (Test-Poe1CacheUsable -CacheZip $CachedPatchZip -Metadata $Previous `
            -CurrentBaseItems $Extracted.LocalizedBaseItems -CurrentWords $Extracted.LocalizedWords `
            -InstallInfo $InstallInfo -RepoRoot $RepoRoot)) {
            Write-Warning "已使用当前客户端、语言和范围完全匹配的 POE1 缓存。"
            Publish-Poe1CachedResult -CacheZip $CachedPatchZip -Metadata $Previous -InstallInfo $InstallInfo `
                -Stage (Join-Path $BuildStage "cached") -Destination $OutDir
            $PriceNotice = "cached"
        }
        else {
            throw "实时价格与兼容缓存均不可用，本次未修改 POE1 游戏文件。原始错误：$BuildFailure"
        }
    }
    Copy-Poe2FileAtomically -Source $PatchZip -Destination $PatchFolderZip | Out-Null
    Write-Host "本轮报告：$(Join-Path $OutDir 'summary.json')"

    if ($NoInstall) {
        if ($PriceNotice) { Write-Output "__POE1_PRICES__$PriceNotice" }
        Write-Host "NoInstall 已启用：补丁与还原包已生成，未修改任何 POE1 游戏文件。" -ForegroundColor Yellow
        Write-Host "补丁包：$PatchZip"
        return
    }

    # Identical prices should not rewrite a multi-GB archive every hour.
    # Re-read both live resources against the verified ZIP before reporting
    # success. A failed read here must never trigger a rollback of untouched data.
    if (-not $SkipExtract -and
        $CurrentDat.baseitems.sha256 -eq (Get-FileHash -LiteralPath $PatchedDat -Algorithm SHA256).Hash -and
        $CurrentDat.words.sha256 -eq (Get-FileHash -LiteralPath $PatchedWords -Algorithm SHA256).Hash) {
        Write-Poe1Step "价签没有变化，跳过写入并复核当前 POE1 资源"
        Assert-Poe1PatchApplied -Poe1Dir $Poe1Dir -InstallInfo $InstallInfo -PatchZip $PatchZip -RepoRoot $RepoRoot
        if ($InstallInfo.Mode -eq "Bundles2" -and -not $ReusedFingerprint -and ($CurrentBasePatched -or $CurrentWordsPatched)) {
            # A migrated baseline still needs to be bound to the files it describes.
            Write-Poe1Bundles2InstalledState -RestoreZip $PhysicalRestoreZip -Fingerprint $Poe1Bundles2WritePrecondition | Out-Null
        }
        if ($PriceNotice) { Write-Output "__POE1_PRICES__$PriceNotice" }
        Write-Host "POE1 价签已是最新，已通过读回校验。" -ForegroundColor Green
        $global:LASTEXITCODE = 0
        return
    }
    Write-Poe1Step "写入并读回校验 POE1 补丁"
    $Dotnet = Ensure-DotNet8Runtime -RepoRoot $RepoRoot
    if ($InstallInfo.Mode -eq "Bundles2") {
        Assert-Poe1PhysicalRestoreZip -ZipPath $PhysicalRestoreZip -InstallInfo $InstallInfo `
            -CurrentBaseItems $Extracted.LocalizedBaseItems -RepoRoot $RepoRoot -Poe1Dir $Poe1Dir | Out-Null
        Assert-Poe1Bundles2MutationFingerprintCurrent `
            -Expected $Poe1Bundles2WritePrecondition `
            -Poe1Dir $Poe1Dir | Out-Null
    }
    try {
        Invoke-Poe1PatchWithRetry -Poe1Dir $Poe1Dir -InstallInfo $InstallInfo -PatchZip $PatchZip `
            -RepoRoot $RepoRoot -Dotnet $Dotnet
        if ($InstallInfo.Mode -eq "Bundles2") {
            Write-Poe1Bundles2InstalledState -RestoreZip $PhysicalRestoreZip | Out-Null
        }
    }
    catch {
        $InstallFailure = $_.Exception.Message
        if ($InstallInfo.Mode -eq "Bundles2") {
            $CurrentFingerprint = $null
            try { $CurrentFingerprint = Get-Poe1Bundles2MutationFingerprint -Poe1Dir $Poe1Dir } catch { }
            if ($null -ne $CurrentFingerprint -and
                $CurrentFingerprint.IndexSha256 -eq $Poe1Bundles2WritePrecondition.IndexSha256 -and
                $CurrentFingerprint.LibBundleHash -eq $Poe1Bundles2WritePrecondition.LibBundleHash) {
                throw "POE1 写入失败，游戏文件未发生变化，无需恢复：$InstallFailure"
            }
        }
        Write-Warning "POE1 写入失败，正在自动恢复已验证的还原基线：$InstallFailure"
        try {
            if ($InstallInfo.Mode -eq "Bundles2") {
                Restore-Poe1PhysicalBundles2 -Poe1Dir $Poe1Dir -ZipPath $PhysicalRestoreZip `
                    -InstallInfo $InstallInfo -CurrentBaseItems $Extracted.LocalizedBaseItems -RepoRoot $RepoRoot
            }
            else {
                Invoke-Poe1LogicalRestoreWithRetry -Poe1Dir $Poe1Dir -InstallInfo $InstallInfo `
                    -LogicalRestoreZip $LogicalRestoreZip -RepoRoot $RepoRoot -Dotnet $Dotnet
            }
        }
        catch {
            throw "POE1 写入失败，自动恢复也失败。写入错误：$InstallFailure；恢复错误：$($_.Exception.Message)"
        }
        throw "POE1 写入失败，但已自动恢复并通过校验：$InstallFailure"
    }
    if ($PriceNotice) { Write-Output "__POE1_PRICES__$PriceNotice" }
    Write-Host "POE1 物价补丁已安装并通过读回校验。" -ForegroundColor Green
    $global:LASTEXITCODE = 0
}
catch {
    Write-Host ""
    Write-Host "POE1 更新失败：$($_.Exception.Message)" -ForegroundColor Red
    exit 1
}
finally {
    if (-not [string]::IsNullOrWhiteSpace([string]$BuildStage) -and
        (Test-Path -LiteralPath $BuildStage -PathType Container)) {
        Remove-Item -LiteralPath $BuildStage -Recurse -Force -ErrorAction SilentlyContinue
    }
    if ($null -ne $script:GameDirectoryMutex) {
        try { $script:GameDirectoryMutex.ReleaseMutex() } catch { }
        $script:GameDirectoryMutex.Dispose()
    }
}
