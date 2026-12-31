function ConvertTo-Poe2LongPath {
    param([string]$Path)

    if ([string]::IsNullOrWhiteSpace($Path)) {
        return $Path
    }

    $Candidate = $Path.Trim()
    if ($Candidate -notmatch '^(?:[A-Za-z]:[\\/]|\\\\)') {
        return $Path
    }

    $HadExtendedPrefix = $false
    $HadExtendedUnc = $false
    $Working = $Candidate
    if ($Working.StartsWith('\\?\UNC\', [System.StringComparison]::OrdinalIgnoreCase)) {
        $HadExtendedPrefix = $true
        $HadExtendedUnc = $true
        $Working = '\\' + $Working.Substring(8)
    }
    elseif ($Working.StartsWith('\\?\', [System.StringComparison]::Ordinal)) {
        $HadExtendedPrefix = $true
        $Working = $Working.Substring(4)
    }

    $Normalized = $Working
    try {
        # In Windows PowerShell 5.1 (.NET Framework 4.x), Path.GetFullPath calls
        # Win32 GetLongPathName internally without needing Add-Type / csc.exe.
        $Normalized = [System.IO.Path]::GetFullPath($Working)
    }
    catch {
        $Normalized = $Working
    }

    # If any 8.3 short segment with '~' remains (e.g. PowerShell 7 / .NET Core),
    # expand existing segments using built-in Directory.GetFileSystemEntries (FindFirstFileW).
    if ($Normalized.IndexOf('~') -ge 0) {
        try {
            $Root = [System.IO.Path]::GetPathRoot($Normalized)
            if (-not [string]::IsNullOrEmpty($Root)) {
                $Rest = $Normalized.Substring($Root.Length).TrimStart('\', '/')
                if (-not [string]::IsNullOrEmpty($Rest)) {
                    $Segments = $Rest.Split([char[]]@('\', '/'), [System.StringSplitOptions]::RemoveEmptyEntries)
                    $Current = $Root
                    $CanProbe = [System.IO.Directory]::Exists($Current)
                    foreach ($Segment in $Segments) {
                        $ResolvedSegment = $Segment
                        if ($CanProbe) {
                            $NextCandidate = [System.IO.Path]::Combine($Current, $Segment)
                            if ($Segment.IndexOf('~') -ge 0 -and $Segment.IndexOfAny([char[]]@('*', '?')) -lt 0) {
                                try {
                                    $Entries = [System.IO.Directory]::GetFileSystemEntries($Current, $Segment)
                                    if ($null -ne $Entries -and $Entries.Length -gt 0) {
                                        $LeafName = [System.IO.Path]::GetFileName($Entries[0])
                                        if (-not [string]::IsNullOrWhiteSpace($LeafName)) {
                                            $ResolvedSegment = $LeafName
                                            $NextCandidate = [System.IO.Path]::Combine($Current, $ResolvedSegment)
                                        }
                                    }
                                }
                                catch {
                                }
                            }
                            $CanProbe = [System.IO.Directory]::Exists($NextCandidate)
                            $Current = $NextCandidate
                        }
                        else {
                            $Current = [System.IO.Path]::Combine($Current, $ResolvedSegment)
                        }
                    }
                    $Normalized = $Current
                }
            }
        }
        catch {
        }
    }

    if ($HadExtendedPrefix) {
        if ($HadExtendedUnc -and $Normalized.StartsWith('\\', [System.StringComparison]::Ordinal)) {
            return '\\?\UNC\' + $Normalized.Substring(2)
        }
        if (-not $Normalized.StartsWith('\\?\', [System.StringComparison]::Ordinal)) {
            return '\\?\' + $Normalized
        }
    }
    return $Normalized
}

function Test-Poe2UsableTempDirectory {
    param(
        [string]$Dir,
        [switch]$Create,
        [switch]$RejectSystemRoot
    )

    if ([string]::IsNullOrWhiteSpace($Dir)) {
        return $false
    }

    $Normalized = $Dir.Trim()
    if ($Normalized -notmatch '^[A-Za-z]:\\$') {
        $Normalized = $Normalized.TrimEnd('\', '/')
    }

    if ($RejectSystemRoot) {
        $SysRoot = if (-not [string]::IsNullOrWhiteSpace($env:SystemRoot)) {
            $env:SystemRoot
        }
        elseif (-not [string]::IsNullOrWhiteSpace($env:windir)) {
            $env:windir
        }
        else {
            "C:\Windows"
        }
        $SysPrefix = $SysRoot.Trim().TrimEnd('\', '/').ToLowerInvariant()
        $Lower = $Normalized.ToLowerInvariant()
        if ($Lower -eq $SysPrefix -or $Lower.StartsWith($SysPrefix + '\')) {
            return $false
        }
    }

    try {
        if ($Create -and -not [System.IO.Directory]::Exists($Normalized)) {
            [System.IO.Directory]::CreateDirectory($Normalized) | Out-Null
        }
        if (-not [System.IO.Directory]::Exists($Normalized)) {
            return $false
        }
        $Probe = [System.IO.Path]::Combine($Normalized, (".poe_tmp_probe_" + [Guid]::NewGuid().ToString("N") + ".tmp"))
        try {
            [System.IO.File]::WriteAllText($Probe, "ok", [System.Text.Encoding]::ASCII)
            $ReadBack = [System.IO.File]::ReadAllText($Probe, [System.Text.Encoding]::ASCII)
            return ($ReadBack -eq "ok")
        }
        finally {
            try {
                if ([System.IO.File]::Exists($Probe)) {
                    [System.IO.File]::Delete($Probe)
                }
            }
            catch {
            }
        }
    }
    catch {
        return $false
    }
}

function Initialize-Poe2LongTempEnvironment {
    $TrimNonRoot = {
        param([string]$Dir)
        if ([string]::IsNullOrWhiteSpace($Dir)) { return $Dir }
        if ($Dir -match '^[A-Za-z]:\\$') { return $Dir }
        return $Dir.TrimEnd('\', '/')
    }

    $ResolvedTemp = $null
    if (-not [string]::IsNullOrWhiteSpace($env:TEMP)) {
        $Candidate = & $TrimNonRoot (ConvertTo-Poe2LongPath -Path $env:TEMP)
        if (Test-Poe2UsableTempDirectory -Dir $Candidate -RejectSystemRoot) {
            $ResolvedTemp = $Candidate
        }
    }

    $ResolvedTmp = $null
    if (-not [string]::IsNullOrWhiteSpace($env:TMP)) {
        $Candidate = & $TrimNonRoot (ConvertTo-Poe2LongPath -Path $env:TMP)
        if (Test-Poe2UsableTempDirectory -Dir $Candidate -RejectSystemRoot) {
            $ResolvedTmp = $Candidate
        }
    }

    if ([string]::IsNullOrWhiteSpace($ResolvedTemp)) {
        if (-not [string]::IsNullOrWhiteSpace($ResolvedTmp)) {
            $ResolvedTemp = $ResolvedTmp
        }
        else {
            try {
                $DotNetTemp = & $TrimNonRoot (ConvertTo-Poe2LongPath -Path ([System.IO.Path]::GetTempPath()))
                if (Test-Poe2UsableTempDirectory -Dir $DotNetTemp -RejectSystemRoot) {
                    $ResolvedTemp = $DotNetTemp
                }
            }
            catch {
            }
        }
    }

    if ([string]::IsNullOrWhiteSpace($ResolvedTemp)) {
        $LocalAppData = [Environment]::GetFolderPath([Environment+SpecialFolder]::LocalApplicationData)
        if (-not [string]::IsNullOrWhiteSpace($LocalAppData)) {
            $FallbackTemp = & $TrimNonRoot (ConvertTo-Poe2LongPath -Path (Join-Path $LocalAppData "Temp"))
            if (Test-Poe2UsableTempDirectory -Dir $FallbackTemp -Create -RejectSystemRoot) {
                $ResolvedTemp = $FallbackTemp
            }
        }
    }

    if ([string]::IsNullOrWhiteSpace($ResolvedTemp) -and -not [string]::IsNullOrWhiteSpace($env:POE2_PATCH_ROOT)) {
        $PatchFallbackTemp = & $TrimNonRoot (ConvertTo-Poe2LongPath -Path (Join-Path $env:POE2_PATCH_ROOT "output\tmp"))
        if (Test-Poe2UsableTempDirectory -Dir $PatchFallbackTemp -Create) {
            $ResolvedTemp = $PatchFallbackTemp
        }
    }

    if ([string]::IsNullOrWhiteSpace($ResolvedTemp)) {
        foreach ($Raw in @($env:TEMP, $env:TMP)) {
            if ([string]::IsNullOrWhiteSpace($Raw)) { continue }
            $Candidate = & $TrimNonRoot (ConvertTo-Poe2LongPath -Path $Raw)
            if (Test-Poe2UsableTempDirectory -Dir $Candidate) {
                $ResolvedTemp = $Candidate
                break
            }
        }
    }

    if (-not [string]::IsNullOrWhiteSpace($ResolvedTemp)) {
        $env:TEMP = $ResolvedTemp
    }
    if (-not [string]::IsNullOrWhiteSpace($ResolvedTmp)) {
        $env:TMP = $ResolvedTmp
    }
    elseif (-not [string]::IsNullOrWhiteSpace($ResolvedTemp)) {
        $env:TMP = $ResolvedTemp
    }
}

function Remove-Poe2TempPath {
    param([string]$Path)

    if ([string]::IsNullOrWhiteSpace($Path)) {
        return
    }

    $Target = ConvertTo-Poe2LongPath -Path $Path
    try {
        if ([System.IO.File]::Exists($Target)) {
            try {
                $Attrs = [System.IO.File]::GetAttributes($Target)
                if (($Attrs -band [System.IO.FileAttributes]::ReadOnly) -ne 0) {
                    [System.IO.File]::SetAttributes($Target, ($Attrs -band (-bnot [System.IO.FileAttributes]::ReadOnly)))
                }
            }
            catch {
            }
            [System.IO.File]::Delete($Target)
            return
        }

        if ([System.IO.Directory]::Exists($Target)) {
            try {
                [System.IO.Directory]::Delete($Target, $true)
                return
            }
            catch {
                try {
                    foreach ($Item in [System.IO.Directory]::EnumerateFileSystemEntries($Target, "*", [System.IO.SearchOption]::AllDirectories)) {
                        try {
                            $Attrs = [System.IO.File]::GetAttributes($Item)
                            if (($Attrs -band [System.IO.FileAttributes]::ReadOnly) -ne 0) {
                                [System.IO.File]::SetAttributes($Item, ($Attrs -band (-bnot [System.IO.FileAttributes]::ReadOnly)))
                            }
                        }
                        catch {
                        }
                    }
                    [System.IO.Directory]::Delete($Target, $true)
                    return
                }
                catch {
                }
            }
            Remove-Item -LiteralPath $Target -Recurse -Force -ErrorAction SilentlyContinue
        }
    }
    catch {
    }
}

Initialize-Poe2LongTempEnvironment

function Get-Poe2PatchName {
    param([Parameter(Mandatory = $true)][string]$Name)

    switch ($Name) {
        "InstallerDir" {
            return [string]::Concat(
                [char]0x4E00, [char]0x952E, [char]0x5B89, [char]0x88C5,
                [char]0x7279, [char]0x6B8A, [char]0x8865, [char]0x4E01,
                [char]0x5DE5, [char]0x5177
            )
        }
        "InstallerExe" {
            return [string]::Concat((Get-Poe2PatchName "InstallerDir"), ".exe")
        }
        "LegacyPatchZip" {
            return [string]::Concat([char]0x8865, [char]0x4E01, ".zip")
        }
        "PricePatchZip" {
            return [string]::Concat([char]0x7269, [char]0x4EF7, [char]0x8865, [char]0x4E01, ".zip")
        }
        "RestorePatchZip" {
            return [string]::Concat(
                [char]0x8FD8, [char]0x539F, [char]0x7269, [char]0x4EF7,
                [char]0x8865, [char]0x4E01, ".zip"
            )
        }
        "ChinaRestorePatchZip" {
            return [string]::Concat(
                [char]0x56FD, [char]0x670D, [char]0x8FD8, [char]0x539F,
                [char]0x5305, ".zip"
            )
        }
        "IntlRestorePatchZip" {
            return [string]::Concat(
                [char]0x56FD, [char]0x9645, [char]0x670D, [char]0x8FD8,
                [char]0x539F, [char]0x8865, [char]0x4E01, ".zip"
            )
        }
        "PhysicalRestorePatchZip" {
            return [string]::Concat(
                [char]0x771F, [char]0x5B9E, [char]0x8FD8, [char]0x539F,
                [char]0x7269, [char]0x4EF7, [char]0x8865, [char]0x4E01,
                ".zip"
            )
        }
        default {
            throw "Unknown patch name: $Name"
        }
    }
}

function Get-GgpkExtractorFailureSuggestions {
    return @(
        "请确认工具目录里的 vcruntime140.dll 没有被杀毒软件误删。",
        "如果系统还没安装 Microsoft Visual C++ 2015-2022 x64 运行库，请先安装或修复后再重试。",
        "如果仍然失败，把下方日志路径里的内容一起发给作者排查。"
    )
}

function Test-GgpkExtractorMissingRuntimeDependency {
    param([string]$Text)

    if ([string]::IsNullOrWhiteSpace($Text)) {
        return $false
    }

    return ($Text -match 'DllNotFoundException|oo2core|VCRUNTIME140|api-ms-win-crt')
}

function Get-Poe2FixedRestorePatchZipName {
    param([Parameter(Mandatory = $true)]$InstallInfo)

    $Kind = ([string]$InstallInfo.InstallKind -replace '[^A-Za-z0-9_-]+', '_')
    $LanguageCode = [string]$InstallInfo.ConfigLanguage
    if ([string]::IsNullOrWhiteSpace($LanguageCode)) {
        $LanguageCode = [string]$InstallInfo.LanguageName
    }
    $Language = ($LanguageCode -replace '[^A-Za-z0-9_-]+', '_')
    return "POE2还原补丁_${Kind}_${Language}.zip"
}

function Get-Poe2RestorePatchZipCandidateNames {
    param([Parameter(Mandatory = $true)]$InstallInfo)

    $LegacyName = if ([bool]$InstallInfo.IsChina -or [string]$InstallInfo.InstallKind -like "CN-*") {
        Get-Poe2PatchName "ChinaRestorePatchZip"
    }
    else {
        Get-Poe2PatchName "IntlRestorePatchZip"
    }
    return @(
        (Get-Poe2FixedRestorePatchZipName -InstallInfo $InstallInfo),
        $LegacyName
    ) | Select-Object -Unique
}

function Test-Poe2LegacyRestorePatchZipName {
    param([Parameter(Mandatory = $true)][string]$Path)

    $Name = Split-Path -Leaf $Path
    return $Name -in @(
        (Get-Poe2PatchName "ChinaRestorePatchZip"),
        (Get-Poe2PatchName "IntlRestorePatchZip"),
        (Get-Poe2PatchName "RestorePatchZip")
    )
}

function Get-Poe2FixedPhysicalRestorePatchZipName {
    param([Parameter(Mandatory = $true)]$InstallInfo)

    $Kind = ([string]$InstallInfo.InstallKind -replace '[^A-Za-z0-9_-]+', '_')
    $LanguageCode = [string]$InstallInfo.ConfigLanguage
    if ([string]::IsNullOrWhiteSpace($LanguageCode)) {
        $LanguageCode = [string]$InstallInfo.LanguageName
    }
    $Language = ($LanguageCode -replace '[^A-Za-z0-9_-]+', '_')
    return "POE2真实还原补丁_${Kind}_${Language}.zip"
}

function Get-Poe2PhysicalRestorePatchZipCandidateNames {
    param([Parameter(Mandatory = $true)]$InstallInfo)

    return @(
        (Get-Poe2FixedPhysicalRestorePatchZipName -InstallInfo $InstallInfo),
        (Get-Poe2PatchName "PhysicalRestorePatchZip")
    ) | Select-Object -Unique
}

function Get-Poe2PatchOutputKey {
    param([Parameter(Mandatory = $true)][string]$Poe2Dir)

    $Normalized = [System.IO.Path]::GetFullPath($Poe2Dir).TrimEnd('\', '/').ToUpperInvariant()
    $Bytes = [System.Text.Encoding]::UTF8.GetBytes($Normalized)
    $Sha256 = [System.Security.Cryptography.SHA256]::Create()
    try {
        $Hash = [System.BitConverter]::ToString($Sha256.ComputeHash($Bytes)).Replace("-", "").ToLowerInvariant()
    }
    finally {
        $Sha256.Dispose()
    }
    return $Hash.Substring(0, 16)
}

function Get-Poe2NormalizedFullPath {
    param([Parameter(Mandatory = $true)][string]$Path)

    return [System.IO.Path]::GetFullPath($Path).TrimEnd(
        [System.IO.Path]::DirectorySeparatorChar,
        [System.IO.Path]::AltDirectorySeparatorChar
    )
}

function Test-Poe2PathInside {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$Root
    )

    $FullPath = Get-Poe2NormalizedFullPath $Path
    $FullRoot = Get-Poe2NormalizedFullPath $Root
    $RootPrefix = $FullRoot + [System.IO.Path]::DirectorySeparatorChar
    return ($FullPath -eq $FullRoot -or $FullPath.StartsWith($RootPrefix, [System.StringComparison]::OrdinalIgnoreCase))
}

function Assert-Poe2PathInside {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$Root,
        [string]$Message = "Refusing to access path outside expected folder"
    )

    $FullPath = Get-Poe2NormalizedFullPath $Path
    if (-not (Test-Poe2PathInside -Path $FullPath -Root $Root)) {
        throw "$Message`: $FullPath"
    }
    return $FullPath
}

function Test-Poe2ValidGgpkFile {
    param([Parameter(Mandatory = $true)][string]$Path)

    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        return $false
    }
    try {
        $Info = Get-Item -LiteralPath $Path -ErrorAction Stop
        if ($Info.Length -lt 12) {
            return $false
        }
        $Stream = [System.IO.File]::Open(
            $Path,
            [System.IO.FileMode]::Open,
            [System.IO.FileAccess]::Read,
            [System.IO.FileShare]::ReadWrite
        )
        try {
            $Header = New-Object byte[] 8
            $Read = $Stream.Read($Header, 0, 8)
            return (
                $Read -eq 8 -and
                $Header[4] -eq 0x47 -and
                $Header[5] -eq 0x47 -and
                $Header[6] -eq 0x50 -and
                $Header[7] -eq 0x4B
            )
        }
        finally {
            $Stream.Dispose()
        }
    }
    catch {
        return $false
    }
}

function Test-Poe2Bundles2PlatformClient {
    param([Parameter(Mandatory = $true)][string]$Poe2Dir)

    if (Test-Poe2ChinaClient -Poe2Dir $Poe2Dir) {
        return $true
    }
    foreach ($Relative in @(
        "PathOfExileSteam.exe",
        "PathOfExile_x64Steam.exe",
        "PathOfExileEGS.exe",
        "PathOfExile_x64EGS.exe",
        "steam_api64.dll",
        "EOSSDK-Win64-Shipping.dll",
        ".egstore"
    )) {
        if (Test-Path -LiteralPath (Join-Path $Poe2Dir $Relative)) {
            return $true
        }
    }
    return $false
}

function Get-Poe2GameMode {
    param([Parameter(Mandatory = $true)][string]$Poe2Dir)

    $ContentGgpk = Join-Path $Poe2Dir "Content.ggpk"
    $Bundles2Index = Join-Path $Poe2Dir "Bundles2\_.index.bin"
    $HasGgpk = Test-Path -LiteralPath $ContentGgpk -PathType Leaf
    $HasBundles2 = Test-Path -LiteralPath $Bundles2Index -PathType Leaf

    if ($HasGgpk -and $HasBundles2) {
        # WeGame (CN), Steam, and Epic clients always run on Bundles2\_.index.bin.
        # A stray, placeholder, or third-party-created Content.ggpk alongside
        # Bundles2 must not hijack client detection into Intl-Standalone-GGPK.
        if (Test-Poe2Bundles2PlatformClient -Poe2Dir $Poe2Dir) {
            return "Bundles2"
        }
        if (-not (Test-Poe2ValidGgpkFile -Path $ContentGgpk)) {
            return "Bundles2"
        }
        return "GGPK"
    }
    elseif ($HasGgpk) {
        if ((Test-Poe2ChinaClient -Poe2Dir $Poe2Dir) -and -not (Test-Poe2ValidGgpkFile -Path $ContentGgpk)) {
            throw "检测到国服 WeGame 目录缺少 Bundles2\_.index.bin，请先在 WeGame 中校验或修复游戏文件后再试。"
        }
        return "GGPK"
    }
    elseif ($HasBundles2) {
        return "Bundles2"
    }
    else {
        throw "无法检测 POE2 游戏目录：请选择直接包含 Content.ggpk 或 Bundles2\_.index.bin 的游戏根目录。"
    }
}

function Test-Poe2GameDirectory {
    param([string]$Path)

    if ([string]::IsNullOrWhiteSpace($Path)) {
        return $false
    }

    try {
        $Candidate = [Environment]::ExpandEnvironmentVariables($Path.Trim().Trim('"'))
        if (-not (Test-Path -LiteralPath $Candidate -PathType Container -ErrorAction Stop)) {
            return $false
        }

        $Resolved = (Resolve-Path -LiteralPath $Candidate -ErrorAction Stop).Path
        return (
            (Test-Path -LiteralPath (Join-Path $Resolved "Content.ggpk") -PathType Leaf -ErrorAction Stop) -or
            (Test-Path -LiteralPath (Join-Path $Resolved "Bundles2\_.index.bin") -PathType Leaf -ErrorAction Stop)
        )
    }
    catch {
        return $false
    }
}

function Get-PoeGggRegistryInstallLocations {
    param(
        [ValidateSet("poe1", "poe2")]
        [string]$GameVersion
    )

    $SubKey = if ($GameVersion -eq "poe1") { "Path of Exile" } else { "Path of Exile 2" }
    $RegistryPaths = @(
        "HKCU:\Software\GrindingGearGames\$SubKey",
        "HKLM:\SOFTWARE\GrindingGearGames\$SubKey",
        "HKLM:\SOFTWARE\WOW6432Node\GrindingGearGames\$SubKey"
    )
    $Results = New-Object System.Collections.ArrayList

    foreach ($RegistryPath in $RegistryPaths) {
        $Entry = Get-ItemProperty -LiteralPath $RegistryPath -ErrorAction SilentlyContinue
        if ($null -eq $Entry) {
            continue
        }
        foreach ($PropertyName in @("InstallLocation", "InstallPath", "Path", "GamePath")) {
            $Value = [string]$Entry.$PropertyName
            if ([string]::IsNullOrWhiteSpace($Value)) {
                continue
            }
            [void]$Results.Add([pscustomobject]@{
                    Path         = $Value
                    RegistryPath = $RegistryPath
                    PropertyName = $PropertyName
                })
        }
    }

    return @($Results)
}

function ConvertTo-Poe2GameDirectoryPath {
    param([string]$Path)

    if ([string]::IsNullOrWhiteSpace($Path)) {
        return $null
    }

    try {
        $Candidate = [Environment]::ExpandEnvironmentVariables($Path.Trim())
        if ($Candidate -match '^\s*"([^"]+)"(?:,\s*-?\d+)?\s*$') {
            $Candidate = $Matches[1]
        }
        else {
            $Candidate = ($Candidate -replace ',\s*-?\d+\s*$', '').Trim().Trim('"')
        }

        if (Test-Path -LiteralPath $Candidate -PathType Leaf -ErrorAction Stop) {
            $Candidate = Split-Path -Parent (Resolve-Path -LiteralPath $Candidate).Path
        }

        for ($Depth = 0; $Depth -lt 3 -and -not [string]::IsNullOrWhiteSpace($Candidate); $Depth += 1) {
            if (Test-Poe2GameDirectory -Path $Candidate) {
                return (Resolve-Path -LiteralPath $Candidate).Path
            }
            $Parent = Split-Path -Parent $Candidate
            if ([string]::IsNullOrWhiteSpace($Parent) -or $Parent -eq $Candidate) {
                break
            }
            $Candidate = $Parent
        }
    }
    catch {
        return $null
    }

    return $null
}

function Test-Poe2GameDisplayName {
    param([string]$Name)

    if ([string]::IsNullOrWhiteSpace($Name)) {
        return $false
    }

    return ($Name.Trim() -match '(?i)(?:Path\s+of\s+Exile\s*(?:2|II)|流放之路\s*(?:2|[:：]?\s*降临)|(?:^|[^A-Z0-9])POE\s*2(?:[^A-Z0-9]|$))')
}

function Get-Poe2SettingsPath {
    param([string]$SettingsPath = "")

    if (-not [string]::IsNullOrWhiteSpace($SettingsPath)) {
        return [System.IO.Path]::GetFullPath([Environment]::ExpandEnvironmentVariables($SettingsPath.Trim().Trim('"')))
    }

    $LocalAppData = [Environment]::GetFolderPath([Environment+SpecialFolder]::LocalApplicationData)
    if ([string]::IsNullOrWhiteSpace($LocalAppData)) {
        return $null
    }
    return (Join-Path $LocalAppData "Poe2PricePatch\settings.json")
}

function Get-Poe2SavedGameDirectory {
    param([string]$SettingsPath = "")

    try {
        $StatePath = Get-Poe2SettingsPath -SettingsPath $SettingsPath
        if ([string]::IsNullOrWhiteSpace($StatePath) -or -not (Test-Path -LiteralPath $StatePath -PathType Leaf)) {
            return $null
        }

        $State = Get-Content -LiteralPath $StatePath -Raw -Encoding UTF8 -ErrorAction Stop | ConvertFrom-Json -ErrorAction Stop
        return (ConvertTo-Poe2GameDirectoryPath -Path ([string]$State.game_directory))
    }
    catch {
        return $null
    }
}

function Save-Poe2GameDirectory {
    param(
        [Parameter(Mandatory = $true)][string]$Poe2Dir,
        [string]$SettingsPath = ""
    )

    $Resolved = ConvertTo-Poe2GameDirectoryPath -Path $Poe2Dir
    if ([string]::IsNullOrWhiteSpace($Resolved)) {
        throw "无法保存无效的 POE2 游戏目录：$Poe2Dir"
    }

    $StatePath = ConvertTo-Poe2LongPath -Path (Get-Poe2SettingsPath -SettingsPath $SettingsPath)
    if ([string]::IsNullOrWhiteSpace($StatePath)) {
        return $Resolved
    }

    $StateDir = Split-Path -Parent $StatePath
    New-Item -ItemType Directory -Force -Path $StateDir | Out-Null
    $TempPath = Join-Path $StateDir ([string]::Concat("settings-", [Guid]::NewGuid().ToString("N"), ".tmp"))
    $Json = [pscustomobject]@{
        version        = 1
        game_directory = $Resolved
        saved_at_utc   = (Get-Date).ToUniversalTime().ToString("o")
    } | ConvertTo-Json

    try {
        [System.IO.File]::WriteAllText($TempPath, $Json, (New-Object System.Text.UTF8Encoding($false)))
        if (Test-Path -LiteralPath $StatePath -PathType Leaf) {
            try {
                [System.IO.File]::Replace($TempPath, $StatePath, $null)
            }
            catch {
                Move-Item -LiteralPath $TempPath -Destination $StatePath -Force
            }
        }
        else {
            [System.IO.File]::Move($TempPath, $StatePath)
        }
    }
    finally {
        Remove-Poe2TempPath -Path $TempPath
    }

    return $Resolved
}

function Enter-Poe2GameDirectoryMutex {
    param([Parameter(Mandatory = $true)][string]$Poe2Dir)

    $Resolved = ConvertTo-Poe2GameDirectoryPath -Path $Poe2Dir
    if ([string]::IsNullOrWhiteSpace($Resolved)) {
        throw "无法为无效的 POE2 游戏目录创建运行锁：$Poe2Dir"
    }

    $Normalized = $Resolved.TrimEnd([System.IO.Path]::DirectorySeparatorChar, [System.IO.Path]::AltDirectorySeparatorChar).ToUpperInvariant()
    $Sha256 = [System.Security.Cryptography.SHA256]::Create()
    try {
        $Digest = $Sha256.ComputeHash([System.Text.Encoding]::UTF8.GetBytes($Normalized))
    }
    finally {
        $Sha256.Dispose()
    }
    $Token = [string]::Concat(($Digest | ForEach-Object { $_.ToString("X2") }))
    $Mutex = New-Object System.Threading.Mutex($false, ("Local\Poe2PricePatch-Game-" + $Token))
    $Taken = $false
    try {
        $Taken = $Mutex.WaitOne(0)
    }
    catch [System.Threading.AbandonedMutexException] {
        $Taken = $true
    }

    if (-not $Taken) {
        $Mutex.Dispose()
        throw "同一游戏目录的物价补丁正在运行，请等待当前更新或还原完成后再试：$Resolved"
    }
    return $Mutex
}

function Get-Poe2GameDirectoryCandidates {
    param(
        [string]$PreferredRoot = "",
        [string[]]$AdditionalPaths = @(),
        [string[]]$AdditionalWeGameRoots = @(),
        [string]$SettingsPath = "",
        [switch]$IgnoreSavedDirectory,
        [switch]$SkipSystemGameDiscovery
    )

    $Results = New-Object System.Collections.ArrayList
    $SeenPaths = @{}

    function Add-Poe2GameDirectoryCandidate {
        param(
            [string]$Path,
            [string]$Source,
            [int]$Priority
        )

        $Resolved = ConvertTo-Poe2GameDirectoryPath -Path $Path
        if ([string]::IsNullOrWhiteSpace($Resolved)) {
            return
        }

        $Key = $Resolved.TrimEnd([System.IO.Path]::DirectorySeparatorChar, [System.IO.Path]::AltDirectorySeparatorChar).ToUpperInvariant()
        if ([string]::IsNullOrWhiteSpace($Key)) {
            $Key = $Resolved.ToUpperInvariant()
        }
        if ($SeenPaths.ContainsKey($Key)) {
            return
        }
        $SeenPaths[$Key] = $true
        try {
            $GameMode = Get-Poe2GameMode -Poe2Dir $Resolved
        }
        catch {
            return
        }
        [void]$Results.Add([pscustomobject]@{
                Path     = $Resolved
                Source   = $Source
                Mode     = $GameMode
                Priority = $Priority
            })
    }

    Add-Poe2GameDirectoryCandidate -Path $PreferredRoot -Source "补丁文件夹上一级" -Priority 0
    foreach ($Path in @($AdditionalPaths)) {
        Add-Poe2GameDirectoryCandidate -Path $Path -Source "附加候选路径" -Priority 5
    }
    if (-not $IgnoreSavedDirectory) {
        Add-Poe2GameDirectoryCandidate `
            -Path (Get-Poe2SavedGameDirectory -SettingsPath $SettingsPath) `
            -Source "最近使用的游戏目录" `
            -Priority 8
    }
    foreach ($VariableName in @("POE2_GAME_DIR", "POE2_DIR")) {
        Add-Poe2GameDirectoryCandidate `
            -Path ([Environment]::GetEnvironmentVariable($VariableName)) `
            -Source "环境变量 $VariableName" `
            -Priority 6
    }

    if (-not $SkipSystemGameDiscovery) {
        foreach ($Entry in @(Get-PoeGggRegistryInstallLocations -GameVersion poe2)) {
            Add-Poe2GameDirectoryCandidate `
                -Path ([string]$Entry.Path) `
                -Source "GGG 官服注册表" `
                -Priority 15
        }
    }

    $UninstallRoots = @(
        "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*",
        "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*",
        "HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*"
    )
    if (-not $SkipSystemGameDiscovery) {
        foreach ($Root in $UninstallRoots) {
            foreach ($Entry in @(Get-ItemProperty -Path $Root -ErrorAction SilentlyContinue)) {
                $DisplayName = [string]$Entry.DisplayName
                if (-not (Test-Poe2GameDisplayName -Name $DisplayName)) {
                    continue
                }
                foreach ($PropertyName in @("InstallLocation", "DisplayIcon", "InstallSource")) {
                    Add-Poe2GameDirectoryCandidate `
                        -Path ([string]$Entry.$PropertyName) `
                        -Source "已安装程序：$DisplayName" `
                        -Priority 20
                }
            }
        }
    }

    $WeGameLibraries = New-Object System.Collections.ArrayList
    $SeenWeGameLibraries = @{}
    function Add-WeGameLibrary {
        param([string]$Path)

        if ([string]::IsNullOrWhiteSpace($Path)) {
            return
        }

        try {
            $Expanded = [Environment]::ExpandEnvironmentVariables($Path.Trim().Trim('"'))
            if (Test-Path -LiteralPath $Expanded -PathType Leaf -ErrorAction Stop) {
                $Expanded = Split-Path -Parent (Resolve-Path -LiteralPath $Expanded -ErrorAction Stop).Path
            }
            $Parent = Split-Path -Parent $Expanded
            $Candidates = New-Object System.Collections.ArrayList
            [void]$Candidates.Add($Expanded)
            [void]$Candidates.Add((Join-Path $Expanded "rail_apps"))
            [void]$Candidates.Add((Join-Path $Expanded "WeGameApps\rail_apps"))
            if (-not [string]::IsNullOrWhiteSpace($Parent)) {
                [void]$Candidates.Add((Join-Path $Parent "WeGameApps\rail_apps"))
            }
            foreach ($Candidate in $Candidates) {
                if ([string]::IsNullOrWhiteSpace($Candidate) -or
                    -not (Test-Path -LiteralPath $Candidate -PathType Container -ErrorAction Stop)) {
                    continue
                }
                $Resolved = (Resolve-Path -LiteralPath $Candidate -ErrorAction Stop).Path
                $Key = $Resolved.ToUpperInvariant()
                if (-not $SeenWeGameLibraries.ContainsKey($Key)) {
                    $SeenWeGameLibraries[$Key] = $true
                    [void]$WeGameLibraries.Add($Resolved)
                }
            }
        }
        catch {
            return
        }
    }

    foreach ($Path in @($AdditionalWeGameRoots)) {
        Add-WeGameLibrary -Path $Path
    }
    if (-not $SkipSystemGameDiscovery) {
        foreach ($VariableName in @("WEGAME_GAME_ROOT", "WEGAME_APPS_ROOT", "TENCENT_GAME_ROOT")) {
            Add-WeGameLibrary -Path ([Environment]::GetEnvironmentVariable($VariableName))
        }
        foreach ($WeGameRegistryPath in @(
                "HKCU:\Software\Tencent\WeGame",
                "HKLM:\SOFTWARE\Tencent\WeGame",
                "HKLM:\SOFTWARE\WOW6432Node\Tencent\WeGame"
            )) {
            $WeGameEntry = Get-ItemProperty -Path $WeGameRegistryPath -ErrorAction SilentlyContinue
            if ($null -eq $WeGameEntry) {
                continue
            }
            foreach ($PropertyName in @("InstallPath", "InstallLocation", "Path", "RootPath", "GamePath", "GameRoot")) {
                Add-WeGameLibrary -Path ([string]$WeGameEntry.$PropertyName)
            }
        }
        foreach ($Root in $UninstallRoots) {
            foreach ($Entry in @(Get-ItemProperty -Path $Root -ErrorAction SilentlyContinue)) {
                if ([string]$Entry.DisplayName -notmatch '(?i)(?:WeGame|腾讯游戏平台)') {
                    continue
                }
                foreach ($PropertyName in @("InstallLocation", "DisplayIcon", "InstallSource")) {
                    Add-WeGameLibrary -Path ([string]$Entry.$PropertyName)
                }
            }
        }
        foreach ($Drive in @([System.IO.DriveInfo]::GetDrives())) {
            try {
                if (-not $Drive.IsReady -or $Drive.DriveType -notin @([System.IO.DriveType]::Fixed, [System.IO.DriveType]::Removable)) {
                    continue
                }
                Add-Poe2GameDirectoryCandidate -Path $Drive.RootDirectory.FullName -Source "磁盘根目录" -Priority 45
                foreach ($Relative in @(
                        "WeGameApps\rail_apps",
                        "Program Files\WeGameApps\rail_apps",
                        "Program Files (x86)\WeGameApps\rail_apps",
                        "Tencent Games",
                        "腾讯游戏"
                    )) {
                    Add-WeGameLibrary -Path (Join-Path $Drive.RootDirectory.FullName $Relative)
                }
            }
            catch {
                continue
            }
        }
    }

    foreach ($Library in @($WeGameLibraries)) {
        if (Test-Poe2GameDisplayName -Name (Split-Path -Leaf $Library)) {
            Add-Poe2GameDirectoryCandidate -Path $Library -Source "WeGame 游戏库" -Priority 25
        }
        foreach ($Directory in @(Get-ChildItem -LiteralPath $Library -Directory -ErrorAction SilentlyContinue)) {
            if (Test-Poe2GameDisplayName -Name $Directory.Name) {
                Add-Poe2GameDirectoryCandidate -Path $Directory.FullName -Source "WeGame 游戏库" -Priority 25
            }
        }
    }

    if ($SkipSystemGameDiscovery) {
        return @($Results | Sort-Object Priority, Path)
    }

    $SteamRoots = New-Object System.Collections.ArrayList
    $SeenSteamRoots = @{}
    function Add-SteamRoot {
        param([string]$Path)

        if ([string]::IsNullOrWhiteSpace($Path)) {
            return
        }
        try {
            $Resolved = [System.IO.Path]::GetFullPath([Environment]::ExpandEnvironmentVariables($Path.Trim().Trim('"')))
            if (-not (Test-Path -LiteralPath $Resolved -PathType Container)) {
                return
            }
            $Key = $Resolved.ToUpperInvariant()
            if (-not $SeenSteamRoots.ContainsKey($Key)) {
                $SeenSteamRoots[$Key] = $true
                [void]$SteamRoots.Add($Resolved)
            }
        }
        catch {
            return
        }
    }

    Add-SteamRoot -Path (Join-Path ${env:ProgramFiles(x86)} "Steam" -ErrorAction SilentlyContinue)
    Add-SteamRoot -Path (Join-Path $env:ProgramFiles "Steam" -ErrorAction SilentlyContinue)
    foreach ($SteamRegistry in @(
            @{ Path = "HKCU:\Software\Valve\Steam"; Name = "SteamPath" },
            @{ Path = "HKLM:\SOFTWARE\WOW6432Node\Valve\Steam"; Name = "InstallPath" },
            @{ Path = "HKLM:\SOFTWARE\Valve\Steam"; Name = "InstallPath" }
        )) {
        $SteamEntry = Get-ItemProperty -Path $SteamRegistry.Path -ErrorAction SilentlyContinue
        if ($null -ne $SteamEntry) {
            Add-SteamRoot -Path ([string]$SteamEntry.($SteamRegistry.Name))
        }
    }

    $SteamLibraries = New-Object System.Collections.ArrayList
    $SeenSteamLibraries = @{}
    function Add-SteamLibrary {
        param([string]$Path)

        if ([string]::IsNullOrWhiteSpace($Path)) {
            return
        }
        try {
            $Resolved = [System.IO.Path]::GetFullPath($Path)
            $Key = $Resolved.ToUpperInvariant()
            if (-not $SeenSteamLibraries.ContainsKey($Key)) {
                $SeenSteamLibraries[$Key] = $true
                [void]$SteamLibraries.Add($Resolved)
            }
        }
        catch {
            return
        }
    }

    foreach ($SteamRoot in @($SteamRoots)) {
        Add-SteamLibrary -Path $SteamRoot
        $LibraryConfig = Join-Path $SteamRoot "steamapps\libraryfolders.vdf"
        if (Test-Path -LiteralPath $LibraryConfig -PathType Leaf) {
            foreach ($Line in @(Get-Content -LiteralPath $LibraryConfig -Encoding UTF8 -ErrorAction SilentlyContinue)) {
                if ($Line -match '^\s*"(?:path|\d+)"\s+"([^"]+)"') {
                    Add-SteamLibrary -Path $Matches[1].Replace('\\', '\')
                }
            }
        }
    }

    foreach ($Library in @($SteamLibraries)) {
        $SteamApps = Join-Path $Library "steamapps"
        Add-Poe2GameDirectoryCandidate `
            -Path (Join-Path $SteamApps "common\Path of Exile 2") `
            -Source "Steam 游戏库" `
            -Priority 30

        foreach ($Manifest in @(Get-ChildItem -LiteralPath $SteamApps -Filter "appmanifest_*.acf" -File -ErrorAction SilentlyContinue)) {
            $ManifestText = Get-Content -LiteralPath $Manifest.FullName -Raw -Encoding UTF8 -ErrorAction SilentlyContinue
            $ManifestName = ""
            if ($ManifestText -match '(?im)^\s*"name"\s+"([^"]+)"') {
                $ManifestName = $Matches[1]
            }
            if ((Test-Poe2GameDisplayName -Name $ManifestName) -and
                $ManifestText -match '(?im)^\s*"installdir"\s+"([^"]+)"') {
                Add-Poe2GameDirectoryCandidate `
                    -Path (Join-Path $SteamApps ("common\" + $Matches[1])) `
                    -Source "Steam 清单" `
                    -Priority 30
            }
        }
    }

    $ProgramDataRoot = $env:ProgramData
    if ([string]::IsNullOrWhiteSpace($ProgramDataRoot)) {
        $ProgramDataRoot = [Environment]::GetFolderPath("CommonApplicationData")
    }
    $EpicManifestRoot = Join-Path $ProgramDataRoot "Epic\EpicGamesLauncher\Data\Manifests" -ErrorAction SilentlyContinue
    foreach ($Manifest in @(Get-ChildItem -LiteralPath $EpicManifestRoot -Filter "*.item" -File -ErrorAction SilentlyContinue)) {
        try {
            $Item = Get-Content -LiteralPath $Manifest.FullName -Raw -Encoding UTF8 | ConvertFrom-Json
            if (Test-Poe2GameDisplayName -Name ([string]$Item.DisplayName)) {
                Add-Poe2GameDirectoryCandidate `
                    -Path ([string]$Item.InstallLocation) `
                    -Source "Epic 游戏清单" `
                    -Priority 40
            }
        }
        catch {
            continue
        }
    }

    foreach ($StandardPath in @(
            (Join-Path $env:ProgramFiles "Grinding Gear Games\Path of Exile 2" -ErrorAction SilentlyContinue),
            (Join-Path ${env:ProgramFiles(x86)} "Grinding Gear Games\Path of Exile 2" -ErrorAction SilentlyContinue),
            (Join-Path $env:LocalAppData "Programs\Path of Exile 2" -ErrorAction SilentlyContinue)
        )) {
        Add-Poe2GameDirectoryCandidate -Path $StandardPath -Source "常见安装位置" -Priority 50
    }

    return @($Results | Sort-Object Priority, Path)
}

function Resolve-Poe2GameDirectorySelection {
    param(
        [ValidateSet("auto", "manual")]
        [string]$Mode = "auto",
        [string]$ManualPath = "",
        [string]$PreferredRoot = "",
        [string[]]$AdditionalPaths = @(),
        [string[]]$AdditionalWeGameRoots = @(),
        [string]$SettingsPath = "",
        [switch]$IgnoreSavedDirectory,
        [switch]$SkipSystemGameDiscovery
    )

    if ($Mode -eq "manual") {
        $Resolved = ConvertTo-Poe2GameDirectoryPath -Path $ManualPath
        if ([string]::IsNullOrWhiteSpace($Resolved)) {
            throw "手动选择的文件夹不是有效的 POE2 游戏根目录。请选择包含 Content.ggpk 或 Bundles2\_.index.bin 的文件夹。"
        }
        return $Resolved
    }

    $Candidates = @(Get-Poe2GameDirectoryCandidates `
            -PreferredRoot $PreferredRoot `
            -AdditionalPaths $AdditionalPaths `
            -AdditionalWeGameRoots $AdditionalWeGameRoots `
            -SettingsPath $SettingsPath `
            -IgnoreSavedDirectory:$IgnoreSavedDirectory `
            -SkipSystemGameDiscovery:$SkipSystemGameDiscovery)
    if ($Candidates.Count -eq 0) {
        throw "自动识别失败。请切换到手动选择，并选择包含 Content.ggpk 或 Bundles2\_.index.bin 的 POE2 游戏根目录。"
    }

    $ExplicitCandidates = @($Candidates | Where-Object { [int]$_.Priority -lt 20 })
    if ($ExplicitCandidates.Count -gt 0) {
        return [string]$ExplicitCandidates[0].Path
    }
    if ($Candidates.Count -gt 1) {
        $CandidateText = [string]::Join("；", @($Candidates | ForEach-Object { [string]$_.Path }))
        throw "自动识别到多个 POE2 客户端，无法安全判断要操作哪一个。请切换到手动选择：$CandidateText"
    }
    return [string]$Candidates[0].Path
}

function Show-Poe2GameDirectorySelectionDialog {
    param(
        [string]$Title = "POE2 物价补丁",
        [string]$PreferredRoot = "",
        [string]$InitialPoe2Dir = "",
        [string]$ActionText = "请选择要操作的 POE2 游戏目录。"
    )

    Add-Type -AssemblyName System.Windows.Forms
    Add-Type -AssemblyName System.Drawing

    $Form = New-Object System.Windows.Forms.Form
    $Form.Text = $Title
    $Form.StartPosition = [System.Windows.Forms.FormStartPosition]::CenterScreen
    $Form.FormBorderStyle = [System.Windows.Forms.FormBorderStyle]::FixedDialog
    $Form.MaximizeBox = $false
    $Form.MinimizeBox = $false
    $Form.ClientSize = New-Object System.Drawing.Size(620, 272)

    $ActionLabel = New-Object System.Windows.Forms.Label
    $ActionLabel.Text = $ActionText
    $ActionLabel.Location = New-Object System.Drawing.Point(22, 18)
    $ActionLabel.Size = New-Object System.Drawing.Size(576, 22)
    $Form.Controls.Add($ActionLabel)

    $AutoRadio = New-Object System.Windows.Forms.RadioButton
    $AutoRadio.Text = "自动识别游戏文件夹（推荐）"
    $AutoRadio.Location = New-Object System.Drawing.Point(24, 52)
    $AutoRadio.AutoSize = $true
    $Form.Controls.Add($AutoRadio)

    $ManualRadio = New-Object System.Windows.Forms.RadioButton
    $ManualRadio.Text = "手动选择游戏文件夹"
    $ManualRadio.Location = New-Object System.Drawing.Point(266, 52)
    $ManualRadio.AutoSize = $true
    $Form.Controls.Add($ManualRadio)

    $PathTextBox = New-Object System.Windows.Forms.TextBox
    $PathTextBox.Location = New-Object System.Drawing.Point(24, 84)
    $PathTextBox.Size = New-Object System.Drawing.Size(462, 25)
    $PathTextBox.Text = $InitialPoe2Dir
    $Form.Controls.Add($PathTextBox)

    $BrowseButton = New-Object System.Windows.Forms.Button
    $BrowseButton.Text = "浏览..."
    $BrowseButton.Location = New-Object System.Drawing.Point(500, 82)
    $BrowseButton.Size = New-Object System.Drawing.Size(96, 28)
    $Form.Controls.Add($BrowseButton)

    $StatusLabel = New-Object System.Windows.Forms.Label
    $StatusLabel.Location = New-Object System.Drawing.Point(24, 120)
    $StatusLabel.Size = New-Object System.Drawing.Size(572, 44)
    $StatusLabel.AutoEllipsis = $true
    $Form.Controls.Add($StatusLabel)

    $WarningLabel = New-Object System.Windows.Forms.Label
    $WarningLabel.Text = "电脑上有多个客户端时，请使用手动选择，避免更新或还原到错误目录。"
    $WarningLabel.Location = New-Object System.Drawing.Point(24, 170)
    $WarningLabel.Size = New-Object System.Drawing.Size(572, 22)
    $WarningLabel.ForeColor = [System.Drawing.Color]::DarkOrange
    $Form.Controls.Add($WarningLabel)

    $ConfirmButton = New-Object System.Windows.Forms.Button
    $ConfirmButton.Text = "确定"
    $ConfirmButton.Location = New-Object System.Drawing.Point(396, 218)
    $ConfirmButton.Size = New-Object System.Drawing.Size(96, 30)
    $Form.Controls.Add($ConfirmButton)

    $CancelButton = New-Object System.Windows.Forms.Button
    $CancelButton.Text = "取消"
    $CancelButton.Location = New-Object System.Drawing.Point(500, 218)
    $CancelButton.Size = New-Object System.Drawing.Size(96, 30)
    $CancelButton.DialogResult = [System.Windows.Forms.DialogResult]::Cancel
    $Form.Controls.Add($CancelButton)
    $Form.AcceptButton = $ConfirmButton
    $Form.CancelButton = $CancelButton

    $SetStatus = {
        param([string]$Text, [bool]$IsError)
        $StatusLabel.Text = $Text
        $StatusLabel.ForeColor = if ($IsError) { [System.Drawing.Color]::Firebrick } else { [System.Drawing.Color]::DarkGreen }
    }

    $RefreshAuto = {
        try {
            $DetectedPath = Resolve-Poe2GameDirectorySelection -Mode "auto" -PreferredRoot $PreferredRoot
            $AutoRadio.Tag = $DetectedPath
            $PathTextBox.Text = $DetectedPath
            $InstallInfo = Get-Poe2InstallInfo -Poe2Dir $DetectedPath
            & $SetStatus "已自动识别：$($InstallInfo.DisplayName)" $false
        }
        catch {
            $AutoRadio.Tag = $null
            $PathTextBox.Text = ""
            & $SetStatus $_.Exception.Message $true
        }
    }

    $RefreshManual = {
        $ResolvedPath = ConvertTo-Poe2GameDirectoryPath -Path $PathTextBox.Text
        if ([string]::IsNullOrWhiteSpace($ResolvedPath)) {
            & $SetStatus "请选择包含 Content.ggpk 或 Bundles2\_.index.bin 的游戏根目录。" $true
        }
        else {
            $InstallInfo = Get-Poe2InstallInfo -Poe2Dir $ResolvedPath
            & $SetStatus "有效游戏目录：$($InstallInfo.DisplayName)" $false
        }
    }

    $RefreshMode = {
        $IsManual = [bool]$ManualRadio.Checked
        $PathTextBox.Enabled = $IsManual
        $BrowseButton.Enabled = $IsManual
        if ($IsManual) {
            & $RefreshManual
        }
        else {
            & $RefreshAuto
        }
    }

    $AutoRadio.Add_CheckedChanged({
            if ($AutoRadio.Checked) {
                & $RefreshMode
            }
        })
    $ManualRadio.Add_CheckedChanged({
            if ($ManualRadio.Checked) {
                & $RefreshMode
            }
        })
    $PathTextBox.Add_TextChanged({
            if ($ManualRadio.Checked) {
                & $RefreshManual
            }
        })
    $BrowseButton.Add_Click({
            $FolderDialog = New-Object System.Windows.Forms.FolderBrowserDialog
            $FolderDialog.Description = "选择 POE2 游戏根目录"
            $FolderDialog.ShowNewFolderButton = $false
            if (-not [string]::IsNullOrWhiteSpace($PathTextBox.Text) -and
                (Test-Path -LiteralPath $PathTextBox.Text -PathType Container)) {
                $FolderDialog.SelectedPath = $PathTextBox.Text
            }
            elseif (Test-Path -LiteralPath $PreferredRoot -PathType Container) {
                $FolderDialog.SelectedPath = $PreferredRoot
            }
            try {
                if ($FolderDialog.ShowDialog($Form) -eq [System.Windows.Forms.DialogResult]::OK) {
                    $ManualRadio.Checked = $true
                    $PathTextBox.Text = $FolderDialog.SelectedPath
                }
            }
            finally {
                $FolderDialog.Dispose()
            }
        })
    $ConfirmButton.Add_Click({
            try {
                $PathMode = if ($ManualRadio.Checked) { "manual" } else { "auto" }
                $SelectedPath = if ($PathMode -eq "manual") {
                    Resolve-Poe2GameDirectorySelection -Mode "manual" -ManualPath $PathTextBox.Text
                }
                else {
                    Resolve-Poe2GameDirectorySelection -Mode "auto" -PreferredRoot $PreferredRoot
                }
                $Form.Tag = [pscustomobject]@{
                    Poe2Dir  = $SelectedPath
                    PathMode = $PathMode
                }
                $Form.DialogResult = [System.Windows.Forms.DialogResult]::OK
                $Form.Close()
            }
            catch {
                [System.Windows.Forms.MessageBox]::Show(
                    $Form,
                    $_.Exception.Message,
                    "游戏目录无效",
                    [System.Windows.Forms.MessageBoxButtons]::OK,
                    [System.Windows.Forms.MessageBoxIcon]::Warning
                ) | Out-Null
            }
        })

    $AutoRadio.Checked = $true
    try {
        $Result = $Form.ShowDialog()
        $Selection = $Form.Tag
    }
    finally {
        $Form.Dispose()
    }
    if ($Result -ne [System.Windows.Forms.DialogResult]::OK -or $null -eq $Selection) {
        throw "已取消游戏目录选择。"
    }
    return $Selection
}

function Test-Poe2ChinaClient {
    param([Parameter(Mandatory = $true)][string]$Poe2Dir)

    $Score = 0
    foreach ($Relative in @(
        "wegame.ini",
        "rail_api64.dll",
        "rail_files",
        "WeGameLauncher",
        "TCLS",
        "AntiCheatExpert",
        "QQOpenSDK.dll",
        "poe2_helper_sdk.dll",
        "Tenio"
    )) {
        if (Test-Path -LiteralPath (Join-Path $Poe2Dir $Relative)) {
            $Score += 1
        }
    }

    if ((Get-ChildItem -LiteralPath $Poe2Dir -Filter "MSDK*.dll" -File -ErrorAction SilentlyContinue | Select-Object -First 1)) {
        $Score += 1
    }

    $NormalizedDir = $Poe2Dir.TrimEnd('\', '/')
    if ($NormalizedDir -match '(?i)(?:^|[\\/])(?:WeGameApps|rail_apps)(?:[\\/]|$)') {
        $Score += 1
    }
    $Leaf = Split-Path -Leaf $NormalizedDir
    if ($Leaf -match '(?:流放之路\s*[：:]?\s*降临|流放之路\s*\(\d+\)|\((?:2002052|2000185|511)\))') {
        $Score += 1
    }

    return ($Score -ge 2)
}

function Get-Poe2LanguageDisplayName {
    param([string]$Name)

    switch ($Name) {
        "English" { return "English" }
        "Traditional Chinese" { return "繁体中文" }
        "Simplified Chinese" { return "简体中文" }
        default { return $Name }
    }
}

function Get-Poe2DefaultLanguageInfo {
    param(
        [string]$LanguageCode = "zh-TW",
        [Parameter(Mandatory = $true)][string]$ReasonPrefix
    )

    if ([string]::IsNullOrWhiteSpace($LanguageCode)) {
        $LanguageCode = "zh-TW"
    }

    $Fallback = Get-Poe2LanguageInfoFromCode -LanguageCode $LanguageCode
    $DisplayName = Get-Poe2LanguageDisplayName $Fallback.Name

    return [pscustomobject]@{
        Code          = $Fallback.Code
        Name          = $Fallback.Name
        Path          = $Fallback.Path
        Defaulted     = $true
        DefaultReason = "$ReasonPrefix，已回退到 $DisplayName。可通过 POE2_PATCH_LANGUAGE 手动指定语言。"
    }
}

function Get-Poe2LanguageInfoFromCode {
    param(
        [string]$LanguageCode,
        [string]$DefaultLanguageCode = "zh-TW"
    )

    $CodeText = ""
    if (-not [string]::IsNullOrWhiteSpace($LanguageCode)) {
        $CodeText = $LanguageCode.Trim()
    }
    $Code = $CodeText.ToLowerInvariant().Replace("_", "-")

    if ([string]::IsNullOrWhiteSpace($CodeText)) {
        return Get-Poe2DefaultLanguageInfo -LanguageCode $DefaultLanguageCode -ReasonPrefix "未读取到 POE2 语言配置"
    }

    if ($Code -in @("en", "en-us", "en-gb", "english")) {
        return [pscustomobject]@{
            Code = $(if ([string]::IsNullOrWhiteSpace($LanguageCode)) { "en" } else { $LanguageCode })
            Name = "English"
            Path = "data/balance/baseitemtypes.datc64"
        }
    }
    if ($Code -in @("zh-tw", "zh-hant", "traditional chinese", "traditional-chinese", "tc")) {
        return [pscustomobject]@{
            Code = $(if ([string]::IsNullOrWhiteSpace($LanguageCode)) { "zh-TW" } else { $LanguageCode })
            Name = "Traditional Chinese"
            Path = "data/balance/traditional chinese/baseitemtypes.datc64"
        }
    }
    if ($Code -in @("zh-cn", "zh-hans", "simplified chinese", "simplified-chinese", "sc")) {
        return [pscustomobject]@{
            Code = $(if ([string]::IsNullOrWhiteSpace($LanguageCode)) { "zh-CN" } else { $LanguageCode })
            Name = "Simplified Chinese"
            Path = "data/balance/simplified chinese/baseitemtypes.datc64"
        }
    }
    if ($Code -like "ja*") {
        return [pscustomobject]@{
            Code = $LanguageCode
            Name = "Japanese"
            Path = "data/balance/japanese/baseitemtypes.datc64"
        }
    }
    if ($Code -like "ko*") {
        return [pscustomobject]@{
            Code = $LanguageCode
            Name = "Korean"
            Path = "data/balance/korean/baseitemtypes.datc64"
        }
    }
    if ($Code -like "ru*") {
        return [pscustomobject]@{
            Code = $LanguageCode
            Name = "Russian"
            Path = "data/balance/russian/baseitemtypes.datc64"
        }
    }
    if ($Code -like "fr*") {
        return [pscustomobject]@{
            Code = $LanguageCode
            Name = "French"
            Path = "data/balance/french/baseitemtypes.datc64"
        }
    }
    if ($Code -like "de*") {
        return [pscustomobject]@{
            Code = $LanguageCode
            Name = "German"
            Path = "data/balance/german/baseitemtypes.datc64"
        }
    }
    if ($Code -like "es*") {
        return [pscustomobject]@{
            Code = $LanguageCode
            Name = "Spanish"
            Path = "data/balance/spanish/baseitemtypes.datc64"
        }
    }
    if ($Code -like "pt*") {
        return [pscustomobject]@{
            Code = $LanguageCode
            Name = "Portuguese"
            Path = "data/balance/portuguese/baseitemtypes.datc64"
        }
    }
    if ($Code -like "th*") {
        return [pscustomobject]@{
            Code = $LanguageCode
            Name = "Thai"
            Path = "data/balance/thai/baseitemtypes.datc64"
        }
    }

    return Get-Poe2DefaultLanguageInfo -LanguageCode $DefaultLanguageCode -ReasonPrefix "无法识别 POE2 语言代码 '$CodeText'"
}

function Get-Poe2ConfigLanguage {
    param([string]$Poe2Dir = "")

    if (-not [string]::IsNullOrWhiteSpace($env:POE2_PATCH_LANGUAGE)) {
        return $env:POE2_PATCH_LANGUAGE
    }

    $MyGames = Join-Path ([Environment]::GetFolderPath("MyDocuments")) "My Games\Path of Exile 2"
    if (-not (Test-Path -LiteralPath $MyGames -PathType Container)) {
        return $null
    }

    $ConfigFiles = @(Get-ChildItem -LiteralPath $MyGames -File -Filter "poe2_production*_Config.ini" -ErrorAction SilentlyContinue)
    if (-not [string]::IsNullOrWhiteSpace($Poe2Dir) -and (Test-Path -LiteralPath $Poe2Dir -PathType Container)) {
        # A machine can have both the international and WeGame clients.  Do not
        # let a recently used China-client config select the language for an
        # international installation.  China installs force zh-CN later in
        # Get-Poe2InstallInfo, so preferring their matching config is harmless.
        $IsChinaInstall = Test-Poe2ChinaClient -Poe2Dir $Poe2Dir
        $ConfigFiles = @($ConfigFiles | Sort-Object @{
                    Expression = {
                        $LooksChina = $_.Name -match '(?i)(?:china|wegame|tencent|(?:^|[_-])cn(?:[_-]|$))'
                        if ($LooksChina -eq $IsChinaInstall) { 0 } else { 1 }
                    }
                }, @{ Expression = { $_.LastWriteTimeUtc }; Descending = $true })
    }
    else {
        $ConfigFiles = @($ConfigFiles | Sort-Object LastWriteTimeUtc -Descending)
    }

    foreach ($Config in $ConfigFiles) {
        $InLanguageSection = $false
        foreach ($Line in (Get-Content -LiteralPath $Config.FullName -Encoding UTF8 -ErrorAction SilentlyContinue)) {
            $Trimmed = $Line.Trim()
            if ($Trimmed -match '^\[(.+)\]$') {
                $InLanguageSection = ($Matches[1] -ieq "LANGUAGE")
                continue
            }
            if ($InLanguageSection -and $Trimmed -match '^language\s*=\s*(.+)$') {
                return $Matches[1].Trim()
            }
        }
    }

    return $null
}

function Get-Poe2WordsPathFromBaseItemsPath {
    param([Parameter(Mandatory = $true)][string]$BaseItemsPath)

    if ($BaseItemsPath -notmatch 'baseitemtypes\.datc64$') {
        throw "Cannot derive Words path from BaseItemTypes path: $BaseItemsPath"
    }

    return ($BaseItemsPath -replace 'baseitemtypes\.datc64$', 'words.datc64')
}

function Get-Poe2EndgameMapsPathFromBaseItemsPath {
    param([Parameter(Mandatory = $true)][string]$BaseItemsPath)

    if ($BaseItemsPath -notmatch 'baseitemtypes\.datc64$') {
        throw "Cannot derive EndgameMaps path from BaseItemTypes path: $BaseItemsPath"
    }

    return ($BaseItemsPath -replace 'baseitemtypes\.datc64$', 'endgamemaps.datc64')
}

function Get-Poe2KnownBaseItemsPaths {
    return @(
        "data/balance/baseitemtypes.datc64",
        "data/balance/traditional chinese/baseitemtypes.datc64",
        "data/balance/simplified chinese/baseitemtypes.datc64",
        "data/balance/japanese/baseitemtypes.datc64",
        "data/balance/korean/baseitemtypes.datc64",
        "data/balance/russian/baseitemtypes.datc64",
        "data/balance/french/baseitemtypes.datc64",
        "data/balance/german/baseitemtypes.datc64",
        "data/balance/spanish/baseitemtypes.datc64",
        "data/balance/portuguese/baseitemtypes.datc64",
        "data/balance/thai/baseitemtypes.datc64"
    )
}

function Get-Poe2KnownEndgameMapsPaths {
    return (Get-Poe2KnownBaseItemsPaths | ForEach-Object {
            Get-Poe2EndgameMapsPathFromBaseItemsPath -BaseItemsPath $_
        })
}

function Test-Poe2UniqueWordsSupported {
    param([Parameter(Mandatory = $true)][string]$WordsPath)

    return ($WordsPath -match '(^|/)words\.datc64$')
}

function Get-Poe2InstallInfo {
    param([Parameter(Mandatory = $true)][string]$Poe2Dir)

    $Mode = Get-Poe2GameMode -Poe2Dir $Poe2Dir
    $IsChina = Test-Poe2ChinaClient -Poe2Dir $Poe2Dir
    $ConfigLanguage = Get-Poe2ConfigLanguage -Poe2Dir $Poe2Dir
    $DefaultLanguageCode = if ($IsChina) { "zh-CN" } else { "zh-TW" }
    $LanguageInfo = Get-Poe2LanguageInfoFromCode -LanguageCode $ConfigLanguage -DefaultLanguageCode $DefaultLanguageCode
    $LanguagePath = $LanguageInfo.Path
    $LanguageName = $LanguageInfo.Name
    $LanguageDefaulted = [bool]$LanguageInfo.Defaulted
    $LanguageDefaultReason = [string]$LanguageInfo.DefaultReason
    $InstallKind = "Intl-Bundles2"
    $DisplayName = "国际服 Steam/Epic Bundles2"

    if ($Mode -eq "GGPK") {
        $InstallKind = "Intl-Standalone-GGPK"
        $DisplayName = "国际服官方 GGPK"
    }
    elseif ($IsChina) {
        $InstallKind = "CN-WeGame-Bundles2"
        $DisplayName = "国服 WeGame Bundles2"
        $LanguagePath = "data/balance/simplified chinese/baseitemtypes.datc64"
        $LanguageName = "Simplified Chinese"
        $ConfigLanguage = "zh-CN"
        $LanguageDefaulted = $false
        $LanguageDefaultReason = ""
    }

    return [pscustomobject]@{
        Mode             = $Mode
        InstallKind      = $InstallKind
        DisplayName      = $DisplayName
        IsChina          = $IsChina
        ConfigLanguage   = $(if ($LanguageDefaulted -or [string]::IsNullOrWhiteSpace($ConfigLanguage)) { $LanguageInfo.Code } else { $ConfigLanguage })
        EnBaseItemsPath  = "data/balance/baseitemtypes.datc64"
        TcBaseItemsPath  = $LanguagePath
        TcWordsPath      = (Get-Poe2WordsPathFromBaseItemsPath -BaseItemsPath $LanguagePath)
        TcEndgameMapsPath = (Get-Poe2EndgameMapsPathFromBaseItemsPath -BaseItemsPath $LanguagePath)
        LanguageName     = $LanguageName
        LanguageFileSlug = ($LanguagePath -replace '/', '_')
        WordsFileSlug    = ((Get-Poe2WordsPathFromBaseItemsPath -BaseItemsPath $LanguagePath) -replace '/', '_')
        EndgameMapsFileSlug = ((Get-Poe2EndgameMapsPathFromBaseItemsPath -BaseItemsPath $LanguagePath) -replace '/', '_')
        LanguageDefaulted = $LanguageDefaulted
        LanguageDefaultReason = $LanguageDefaultReason
    }
}

function Get-Bundles2Paths {
    param([Parameter(Mandatory = $true)][string]$Poe2Dir)

    $Bundles2Dir = Join-Path $Poe2Dir "Bundles2"
    $IndexBin = Join-Path $Bundles2Dir "_.index.bin"
    $InstallInfo = Get-Poe2InstallInfo -Poe2Dir $Poe2Dir

    return @{
        Bundles2Dir  = $Bundles2Dir
        IndexBin     = $IndexBin
        EnBaseItems  = "data/balance/baseitemtypes.datc64"
        TcBaseItems  = $InstallInfo.TcBaseItemsPath
        TcEndgameMaps = $InstallInfo.TcEndgameMapsPath
    }
}

function Get-Poe2Sha256Hex {
    param([Parameter(Mandatory = $true)][string]$Path)

    $Stream = [System.IO.File]::Open(
        $Path,
        [System.IO.FileMode]::Open,
        [System.IO.FileAccess]::Read,
        [System.IO.FileShare]::Read
    )
    $Sha = [System.Security.Cryptography.SHA256]::Create()
    try {
        return [System.BitConverter]::ToString($Sha.ComputeHash($Stream)).Replace("-", "").ToLowerInvariant()
    }
    finally {
        $Sha.Dispose()
        $Stream.Dispose()
    }
}

function Get-Poe2TextSha256Hex {
    param([Parameter(Mandatory = $true)][string]$Text)

    $Sha = [System.Security.Cryptography.SHA256]::Create()
    try {
        $Bytes = [System.Text.Encoding]::UTF8.GetBytes($Text)
        return [System.BitConverter]::ToString($Sha.ComputeHash($Bytes)).Replace("-", "").ToLowerInvariant()
    }
    finally {
        $Sha.Dispose()
    }
}

$script:Poe2ZipIntegrityAddTypeFailed = $false
$script:Poe2Crc32Table = $null

function Get-Poe2Crc32Table {
    if ($null -ne $script:Poe2Crc32Table) {
        return ,$script:Poe2Crc32Table
    }
    $Table = New-Object 'int64[]' 256
    for ($i = 0; $i -lt 256; $i++) {
        [int64]$v = $i
        for ($bit = 0; $bit -lt 8; $bit++) {
            if (($v -band 1L) -ne 0L) {
                $v = (0xedb88320L) -bxor ($v -shr 1)
            }
            else {
                $v = $v -shr 1
            }
        }
        $Table[$i] = $v
    }
    $script:Poe2Crc32Table = $Table
    return ,$script:Poe2Crc32Table
}

function Read-Poe2ZipCentralDirectoryCrc32Pure {
    param([Parameter(Mandatory = $true)][string]$ZipPath)

    $CentralDirectorySignature = [uint32]0x02014b50
    $Zip64EndOfCentralDirectorySignature = [uint32]0x06064b50
    $Zip64LocatorSignature = [uint32]0x07064b50
    $Stream = New-Object System.IO.FileStream($ZipPath, [System.IO.FileMode]::Open, [System.IO.FileAccess]::Read, [System.IO.FileShare]::Read)
    try {
        $Reader = New-Object System.IO.BinaryReader($Stream, [System.Text.Encoding]::UTF8, $true)
        try {
            $SearchLength = [int][Math]::Min($Stream.Length, [long]65557)
            $Tail = New-Object 'byte[]' $SearchLength
            $Stream.Position = $Stream.Length - $SearchLength
            $Offset = 0
            while ($Offset -lt $Tail.Length) {
                $Read = $Stream.Read($Tail, $Offset, $Tail.Length - $Offset)
                if ($Read -eq 0) {
                    throw (New-Object System.IO.EndOfStreamException("ZIP end-of-central-directory search was truncated."))
                }
                $Offset += $Read
            }
            $EocdOffset = [long]-1
            for ($i = $Tail.Length - 22; $i -ge 0; $i--) {
                if ($Tail[$i] -eq 0x50 -and $Tail[$i + 1] -eq 0x4b -and $Tail[$i + 2] -eq 0x05 -and $Tail[$i + 3] -eq 0x06) {
                    $EocdOffset = $Stream.Length - $SearchLength + $i
                    break
                }
            }
            if ($EocdOffset -lt 0) {
                throw (New-Object System.IO.InvalidDataException("ZIP end-of-central-directory record was not found."))
            }

            $Stream.Position = $EocdOffset + 4
            $DiskNumber = $Reader.ReadUInt16()
            $CentralDirectoryDisk = $Reader.ReadUInt16()
            $null = $Reader.ReadUInt16()
            [uint64]$EntryCount = $Reader.ReadUInt16()
            $CentralDirectorySize32 = $Reader.ReadUInt32()
            [uint64]$CentralDirectoryOffset = $Reader.ReadUInt32()
            if ($DiskNumber -ne 0 -or $CentralDirectoryDisk -ne 0) {
                throw (New-Object System.IO.InvalidDataException("Multi-disk ZIP archives are not supported."))
            }

            if ($EntryCount -eq [uint16]::MaxValue -or $CentralDirectorySize32 -eq [uint32]::MaxValue -or $CentralDirectoryOffset -eq [uint32]::MaxValue) {
                if ($EocdOffset -lt 20) {
                    throw (New-Object System.IO.InvalidDataException("ZIP64 locator is missing."))
                }
                $Stream.Position = $EocdOffset - 20
                if ($Reader.ReadUInt32() -ne $Zip64LocatorSignature) {
                    throw (New-Object System.IO.InvalidDataException("ZIP64 locator is invalid."))
                }
                $Zip64Disk = $Reader.ReadUInt32()
                $Zip64Offset = $Reader.ReadInt64()
                $TotalDisks = $Reader.ReadUInt32()
                if ($Zip64Disk -ne 0 -or $TotalDisks -ne 1 -or $Zip64Offset -lt 0) {
                    throw (New-Object System.IO.InvalidDataException("Multi-disk ZIP64 archives are not supported."))
                }
                $Stream.Position = $Zip64Offset
                if ($Reader.ReadUInt32() -ne $Zip64EndOfCentralDirectorySignature) {
                    throw (New-Object System.IO.InvalidDataException("ZIP64 end-of-central-directory record is invalid."))
                }
                $null = $Reader.ReadUInt64()
                $null = $Reader.ReadUInt16()
                $null = $Reader.ReadUInt16()
                $Zip64DiskNumber = $Reader.ReadUInt32()
                $Zip64CentralDisk = $Reader.ReadUInt32()
                $null = $Reader.ReadUInt64()
                $EntryCount = $Reader.ReadUInt64()
                $null = $Reader.ReadUInt64()
                $CentralDirectoryOffset = $Reader.ReadUInt64()
                if ($Zip64DiskNumber -ne 0 -or $Zip64CentralDisk -ne 0) {
                    throw (New-Object System.IO.InvalidDataException("Multi-disk ZIP64 archives are not supported."))
                }
            }

            if ($CentralDirectoryOffset -gt [uint64]$Stream.Length -or $EntryCount -gt [uint64][int]::MaxValue) {
                throw (New-Object System.IO.InvalidDataException("ZIP central directory points outside the archive."))
            }
            $Stream.Position = [long]$CentralDirectoryOffset
            $Result = New-Object 'System.Collections.Generic.Dictionary[string,string]' ([System.StringComparer]::Ordinal)
            for ([uint64]$Index = 0; $Index -lt $EntryCount; $Index++) {
                if ($Reader.ReadUInt32() -ne $CentralDirectorySignature) {
                    throw (New-Object System.IO.InvalidDataException("ZIP central directory entry is invalid."))
                }
                $null = $Reader.ReadUInt16()
                $null = $Reader.ReadUInt16()
                $Flags = $Reader.ReadUInt16()
                $null = $Reader.ReadUInt16()
                $null = $Reader.ReadUInt16()
                $null = $Reader.ReadUInt16()
                $Crc = $Reader.ReadUInt32()
                $null = $Reader.ReadUInt32()
                $null = $Reader.ReadUInt32()
                $NameLength = $Reader.ReadUInt16()
                $ExtraLength = $Reader.ReadUInt16()
                $CommentLength = $Reader.ReadUInt16()
                $null = $Reader.ReadUInt16()
                $null = $Reader.ReadUInt16()
                $null = $Reader.ReadUInt32()
                $null = $Reader.ReadUInt32()
                $NameBytes = $Reader.ReadBytes($NameLength)
                if ($NameBytes.Length -ne $NameLength) {
                    throw (New-Object System.IO.EndOfStreamException("ZIP entry name is truncated."))
                }
                $Encoding = if (($Flags -band 0x0800) -ne 0) { [System.Text.Encoding]::UTF8 } else { [System.Text.Encoding]::ASCII }
                $Name = $Encoding.GetString($NameBytes)
                if ($Result.ContainsKey($Name)) {
                    throw (New-Object System.IO.InvalidDataException("ZIP contains a duplicate entry: " + $Name))
                }
                $Result.Add($Name, $Crc.ToString("x8"))
                $SkipBytes = [long]$ExtraLength + [long]$CommentLength
                if (($Stream.Position + $SkipBytes) -gt $Stream.Length) {
                    throw (New-Object System.IO.InvalidDataException("ZIP central directory entry is truncated."))
                }
                $Stream.Position += $SkipBytes
            }
            return ,$Result
        }
        finally {
            $Reader.Dispose()
        }
    }
    finally {
        $Stream.Dispose()
    }
}

function Compute-Poe2StreamIntegrityPure {
    param(
        [Parameter(Mandatory = $true)][System.IO.Stream]$Stream,
        [switch]$CrcOnly
    )

    $Table = Get-Poe2Crc32Table
    [int64]$Crc = 0xffffffffL
    [long]$Length = 0
    $Buffer = New-Object 'byte[]' 65536
    $Sha = if ($CrcOnly) { $null } else { [System.Security.Cryptography.SHA256]::Create() }
    try {
        while (($Read = $Stream.Read($Buffer, 0, $Buffer.Length)) -gt 0) {
            if ($null -ne $Sha) {
                $null = $Sha.TransformBlock($Buffer, 0, $Read, $Buffer, 0)
            }
            for ($i = 0; $i -lt $Read; $i++) {
                $Crc = $Table[(($Crc -bxor [int64]$Buffer[$i]) -band 0xffL)] -bxor ($Crc -shr 8)
            }
            $Length += $Read
        }
        $CrcHex = "{0:x8}" -f (($Crc -bxor 0xffffffffL) -band 0xffffffffL)
        if ($CrcOnly) {
            return $CrcHex
        }
        $null = $Sha.TransformFinalBlock((New-Object 'byte[]' 0), 0, 0)
        $ShaHex = [System.BitConverter]::ToString($Sha.Hash).Replace("-", "").ToLowerInvariant()
        return [pscustomobject]@{
            Crc32 = $CrcHex
            Sha256 = $ShaHex
            Length = $Length
        }
    }
    finally {
        if ($null -ne $Sha) {
            $Sha.Dispose()
        }
    }
}

function Initialize-Poe2ZipIntegrityType {
    if ($env:POE2_DISABLE_ADD_TYPE -eq "1") {
        return $false
    }
    if ($null -ne ("Poe2ZipIntegrity" -as [type])) {
        return $true
    }
    if ($script:Poe2ZipIntegrityAddTypeFailed) {
        return $false
    }

    try {
        Add-Type -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.IO;
using System.Security.Cryptography;
using System.Text;

public static class Poe2ZipIntegrity
{
    private const uint CentralDirectorySignature = 0x02014b50u;
    private const uint EndOfCentralDirectorySignature = 0x06054b50u;
    private const uint Zip64EndOfCentralDirectorySignature = 0x06064b50u;
    private const uint Zip64LocatorSignature = 0x07064b50u;
    private static readonly uint[] CrcTable = BuildCrcTable();

    private static uint[] BuildCrcTable()
    {
        uint[] table = new uint[256];
        for (uint i = 0; i < table.Length; i++)
        {
            uint value = i;
            for (int bit = 0; bit < 8; bit++)
                value = (value & 1u) != 0u ? 0xedb88320u ^ (value >> 1) : value >> 1;
            table[i] = value;
        }
        return table;
    }

    public static string ComputeFileCrc32(string path)
    {
        uint crc = 0xffffffffu;
        byte[] buffer = new byte[1024 * 1024];
        using (FileStream stream = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read))
        {
            int read;
            while ((read = stream.Read(buffer, 0, buffer.Length)) > 0)
            {
                for (int i = 0; i < read; i++)
                    crc = CrcTable[(crc ^ buffer[i]) & 0xffu] ^ (crc >> 8);
            }
        }
        return (~crc).ToString("x8");
    }

    public static string ComputeStreamIntegrity(Stream stream)
    {
        uint crc = 0xffffffffu;
        long length = 0;
        byte[] buffer = new byte[1024 * 1024];
        using (SHA256 sha = SHA256.Create())
        {
            int read;
            while ((read = stream.Read(buffer, 0, buffer.Length)) > 0)
            {
                sha.TransformBlock(buffer, 0, read, buffer, 0);
                for (int i = 0; i < read; i++)
                    crc = CrcTable[(crc ^ buffer[i]) & 0xffu] ^ (crc >> 8);
                length += read;
            }
            sha.TransformFinalBlock(new byte[0], 0, 0);
            string hash = BitConverter.ToString(sha.Hash).Replace("-", "").ToLowerInvariant();
            return (~crc).ToString("x8") + "|" + hash + "|" + length.ToString();
        }
    }

    public static Dictionary<string, string> ReadCentralDirectoryCrc32(string zipPath)
    {
        using (FileStream stream = new FileStream(zipPath, FileMode.Open, FileAccess.Read, FileShare.Read))
        using (BinaryReader reader = new BinaryReader(stream, Encoding.UTF8, true))
        {
            long eocdOffset = FindEndOfCentralDirectory(stream);
            stream.Position = eocdOffset + 4;
            ushort diskNumber = reader.ReadUInt16();
            ushort centralDirectoryDisk = reader.ReadUInt16();
            reader.ReadUInt16();
            ulong entryCount = reader.ReadUInt16();
            uint centralDirectorySize32 = reader.ReadUInt32();
            ulong centralDirectoryOffset = reader.ReadUInt32();
            if (diskNumber != 0 || centralDirectoryDisk != 0)
                throw new InvalidDataException("Multi-disk ZIP archives are not supported.");

            if (entryCount == ushort.MaxValue || centralDirectorySize32 == uint.MaxValue || centralDirectoryOffset == uint.MaxValue)
            {
                if (eocdOffset < 20)
                    throw new InvalidDataException("ZIP64 locator is missing.");
                stream.Position = eocdOffset - 20;
                if (reader.ReadUInt32() != Zip64LocatorSignature)
                    throw new InvalidDataException("ZIP64 locator is invalid.");
                uint zip64Disk = reader.ReadUInt32();
                long zip64Offset = reader.ReadInt64();
                uint totalDisks = reader.ReadUInt32();
                if (zip64Disk != 0 || totalDisks != 1 || zip64Offset < 0)
                    throw new InvalidDataException("Multi-disk ZIP64 archives are not supported.");

                stream.Position = zip64Offset;
                if (reader.ReadUInt32() != Zip64EndOfCentralDirectorySignature)
                    throw new InvalidDataException("ZIP64 end-of-central-directory record is invalid.");
                reader.ReadUInt64();
                reader.ReadUInt16();
                reader.ReadUInt16();
                uint zip64DiskNumber = reader.ReadUInt32();
                uint zip64CentralDisk = reader.ReadUInt32();
                reader.ReadUInt64();
                entryCount = reader.ReadUInt64();
                reader.ReadUInt64();
                centralDirectoryOffset = reader.ReadUInt64();
                if (zip64DiskNumber != 0 || zip64CentralDisk != 0)
                    throw new InvalidDataException("Multi-disk ZIP64 archives are not supported.");
            }

            if (centralDirectoryOffset > (ulong)stream.Length || entryCount > int.MaxValue)
                throw new InvalidDataException("ZIP central directory points outside the archive.");
            stream.Position = (long)centralDirectoryOffset;
            Dictionary<string, string> result = new Dictionary<string, string>(StringComparer.Ordinal);
            for (ulong index = 0; index < entryCount; index++)
            {
                if (reader.ReadUInt32() != CentralDirectorySignature)
                    throw new InvalidDataException("ZIP central directory entry is invalid.");
                reader.ReadUInt16();
                reader.ReadUInt16();
                ushort flags = reader.ReadUInt16();
                reader.ReadUInt16();
                reader.ReadUInt16();
                reader.ReadUInt16();
                uint crc = reader.ReadUInt32();
                reader.ReadUInt32();
                reader.ReadUInt32();
                ushort nameLength = reader.ReadUInt16();
                ushort extraLength = reader.ReadUInt16();
                ushort commentLength = reader.ReadUInt16();
                reader.ReadUInt16();
                reader.ReadUInt16();
                reader.ReadUInt32();
                reader.ReadUInt32();
                byte[] nameBytes = reader.ReadBytes(nameLength);
                if (nameBytes.Length != nameLength)
                    throw new EndOfStreamException("ZIP entry name is truncated.");
                string name = ((flags & 0x0800) != 0 ? Encoding.UTF8 : Encoding.ASCII).GetString(nameBytes);
                if (result.ContainsKey(name))
                    throw new InvalidDataException("ZIP contains a duplicate entry: " + name);
                result.Add(name, crc.ToString("x8"));
                long skipBytes = (long)extraLength + commentLength;
                if (stream.Position + skipBytes > stream.Length)
                    throw new InvalidDataException("ZIP central directory entry is truncated.");
                stream.Position += skipBytes;
            }
            return result;
        }
    }

    private static long FindEndOfCentralDirectory(FileStream stream)
    {
        int searchLength = (int)Math.Min(stream.Length, 65557L);
        byte[] tail = new byte[searchLength];
        stream.Position = stream.Length - searchLength;
        int offset = 0;
        while (offset < tail.Length)
        {
            int read = stream.Read(tail, offset, tail.Length - offset);
            if (read == 0)
                throw new EndOfStreamException("ZIP end-of-central-directory search was truncated.");
            offset += read;
        }
        for (int i = tail.Length - 22; i >= 0; i--)
        {
            if (tail[i] == 0x50 && tail[i + 1] == 0x4b && tail[i + 2] == 0x05 && tail[i + 3] == 0x06)
                return stream.Length - searchLength + i;
        }
        throw new InvalidDataException("ZIP end-of-central-directory record was not found.");
    }
}
'@
        return ($null -ne ("Poe2ZipIntegrity" -as [type]))
    }
    catch {
        $script:Poe2ZipIntegrityAddTypeFailed = $true
        return $false
    }
}

function Get-Poe2ZipEntryCrc32Map {
    param([Parameter(Mandatory = $true)][string]$Path)

    if ($env:POE2_DISABLE_ADD_TYPE -ne "1" -and $null -ne ("Poe2ZipIntegrity" -as [type])) {
        return ,([Poe2ZipIntegrity]::ReadCentralDirectoryCrc32($Path))
    }
    return ,(Read-Poe2ZipCentralDirectoryCrc32Pure -ZipPath $Path)
}

function Get-Poe2FileCrc32Hex {
    param([Parameter(Mandatory = $true)][string]$Path)

    if (Initialize-Poe2ZipIntegrityType) {
        return [Poe2ZipIntegrity]::ComputeFileCrc32($Path)
    }
    $Stream = New-Object System.IO.FileStream($Path, [System.IO.FileMode]::Open, [System.IO.FileAccess]::Read, [System.IO.FileShare]::Read)
    try {
        return (Compute-Poe2StreamIntegrityPure -Stream $Stream -CrcOnly)
    }
    finally {
        $Stream.Dispose()
    }
}

function Get-Poe2ZipEntryStreamIntegrity {
    param([Parameter(Mandatory = $true)]$Entry)

    $UseCompiled = Initialize-Poe2ZipIntegrityType
    $Stream = $Entry.Open()
    try {
        if ($UseCompiled) {
            $Parts = [Poe2ZipIntegrity]::ComputeStreamIntegrity($Stream).Split('|')
            if ($Parts.Count -ne 3) {
                throw "无法计算 ZIP 条目完整性：$($Entry.FullName)"
            }
            return [pscustomobject]@{
                Crc32 = $Parts[0]
                Sha256 = $Parts[1]
                Length = [long]$Parts[2]
            }
        }
        return (Compute-Poe2StreamIntegrityPure -Stream $Stream)
    }
    finally {
        $Stream.Dispose()
    }
}

function Set-Poe2LogicalRestoreManifest {
    param(
        [Parameter(Mandatory = $true)][string]$ZipPath,
        [Parameter(Mandatory = $true)]$InstallInfo,
        [Parameter(Mandatory = $true)]$BaseItemsSignature,
        [string]$BaselineKind = "clean-game-files"
    )

    if (-not (Test-Path -LiteralPath $ZipPath -PathType Leaf)) {
        throw "POE2 逻辑还原包不存在：$ZipPath"
    }
    Add-Type -AssemblyName System.IO.Compression
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $ExpectedPaths = @(
        "data/balance/baseitemtypes.datc64",
        [string]$InstallInfo.TcBaseItemsPath,
        [string]$InstallInfo.TcWordsPath,
        [string]$InstallInfo.TcEndgameMapsPath
    ) | Where-Object { -not [string]::IsNullOrWhiteSpace($_) } | ForEach-Object { $_.Replace('\', '/') } | Select-Object -Unique

    $RestoreFiles = New-Object System.Collections.Generic.List[object]
    $ReadArchive = [System.IO.Compression.ZipFile]::OpenRead($ZipPath)
    try {
        foreach ($EntryPath in $ExpectedPaths) {
            $Entry = $ReadArchive.GetEntry($EntryPath)
            if ($null -eq $Entry) {
                if ($EntryPath -eq ([string]$InstallInfo.TcBaseItemsPath).Replace('\', '/')) {
                    throw "POE2 逻辑还原包缺少 BaseItemTypes：$EntryPath"
                }
                continue
            }
            $Integrity = Get-Poe2ZipEntryStreamIntegrity -Entry $Entry
            $RestoreFiles.Add([pscustomobject][ordered]@{
                    path = $EntryPath
                    length = [long]$Integrity.Length
                    sha256 = ([string]$Integrity.Sha256).ToLowerInvariant()
                })
        }
    }
    finally {
        $ReadArchive.Dispose()
    }

    $Manifest = [ordered]@{
        kind = "poe2-price-patch-logical-restore"
        version = 2
        created_at_utc = (Get-Date).ToUniversalTime().ToString("o")
        baseline_kind = $BaselineKind
        game_version = "poe2"
        install_kind = [string]$InstallInfo.InstallKind
        mode = [string]$InstallInfo.Mode
        config_language = [string]$InstallInfo.ConfigLanguage
        baseitems_path = [string]$InstallInfo.TcBaseItemsPath
        words_path = [string]$InstallInfo.TcWordsPath
        endgamemaps_path = [string]$InstallInfo.TcEndgameMapsPath
        baseitems_signature = $BaseItemsSignature
        restore_files = $RestoreFiles.ToArray()
    }

    $Archive = [System.IO.Compression.ZipFile]::Open($ZipPath, [System.IO.Compression.ZipArchiveMode]::Update)
    try {
        $Existing = $Archive.GetEntry("poe2-restore-manifest.json")
        if ($null -ne $Existing) {
            $Existing.Delete()
        }
        $Entry = $Archive.CreateEntry("poe2-restore-manifest.json", [System.IO.Compression.CompressionLevel]::Optimal)
        $Writer = New-Object System.IO.StreamWriter($Entry.Open(), (New-Object System.Text.UTF8Encoding($false)))
        try {
            $Writer.Write(($Manifest | ConvertTo-Json -Depth 16))
        }
        finally {
            $Writer.Dispose()
        }
    }
    finally {
        $Archive.Dispose()
    }
    return $Manifest
}

function Assert-Poe2LogicalRestoreManifest {
    param(
        [Parameter(Mandatory = $true)][string]$ZipPath,
        [Parameter(Mandatory = $true)]$InstallInfo,
        [switch]$AllowLegacyWithoutManifest
    )

    if (-not (Test-Path -LiteralPath $ZipPath -PathType Leaf)) {
        throw "POE2 逻辑还原包不存在：$ZipPath"
    }
    Add-Type -AssemblyName System.IO.Compression
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $Archive = [System.IO.Compression.ZipFile]::OpenRead($ZipPath)
    try {
        $ManifestEntry = $Archive.GetEntry("poe2-restore-manifest.json")
        if ($null -eq $ManifestEntry) {
            if ($AllowLegacyWithoutManifest) {
                return $null
            }
            throw "POE2 逻辑还原包缺少作用域 manifest，拒绝把未知客户端的备份写入当前游戏。"
        }
        $Reader = New-Object System.IO.StreamReader($ManifestEntry.Open(), [System.Text.Encoding]::UTF8)
        try {
            $Manifest = $Reader.ReadToEnd() | ConvertFrom-Json
        }
        finally {
            $Reader.Dispose()
        }
        if ([string]$Manifest.kind -ne "poe2-price-patch-logical-restore" -or [int]$Manifest.version -ne 2) {
            throw "POE2 逻辑还原包 manifest 类型或版本无效。"
        }
        foreach ($Scope in @(
                @("install_kind", [string]$InstallInfo.InstallKind),
                @("mode", [string]$InstallInfo.Mode),
                @("config_language", [string]$InstallInfo.ConfigLanguage),
                @("baseitems_path", [string]$InstallInfo.TcBaseItemsPath),
                @("words_path", [string]$InstallInfo.TcWordsPath),
                @("endgamemaps_path", [string]$InstallInfo.TcEndgameMapsPath)
            )) {
            $Property = [string]$Scope[0]
            $Expected = [string]$Scope[1]
            $Actual = [string]$Manifest.$Property
            if (-not $Actual.Equals($Expected, [System.StringComparison]::OrdinalIgnoreCase)) {
                throw "POE2 逻辑还原包作用域不匹配：$Property 为 $Actual，当前需要 $Expected。"
            }
        }

        $Allowed = @{}
        foreach ($Path in @(
                "data/balance/baseitemtypes.datc64",
                [string]$InstallInfo.TcBaseItemsPath,
                [string]$InstallInfo.TcWordsPath,
                [string]$InstallInfo.TcEndgameMapsPath
            )) {
            if (-not [string]::IsNullOrWhiteSpace($Path)) {
                $Allowed[$Path.Replace('\', '/').ToLowerInvariant()] = $true
            }
        }
        $Seen = @{}
        foreach ($Descriptor in @($Manifest.restore_files)) {
            $Path = ([string]$Descriptor.path).Replace('\', '/')
            $Key = $Path.ToLowerInvariant()
            if (-not $Allowed.ContainsKey($Key)) {
                throw "POE2 逻辑还原包 manifest 包含越界条目：$Path"
            }
            if ($Seen.ContainsKey($Key)) {
                throw "POE2 逻辑还原包 manifest 包含重复条目：$Path"
            }
            $Seen[$Key] = $true
            $Entry = $Archive.GetEntry($Path)
            if ($null -eq $Entry) {
                throw "POE2 逻辑还原包缺少 manifest 声明的文件：$Path"
            }
            $Integrity = Get-Poe2ZipEntryStreamIntegrity -Entry $Entry
            if ([long]$Descriptor.length -ne [long]$Integrity.Length -or
                -not ([string]$Descriptor.sha256).Equals([string]$Integrity.Sha256, [System.StringComparison]::OrdinalIgnoreCase)) {
                throw "POE2 逻辑还原包完整性校验失败：$Path"
            }
        }
        $BaseKey = ([string]$InstallInfo.TcBaseItemsPath).Replace('\', '/').ToLowerInvariant()
        if (-not $Seen.ContainsKey($BaseKey)) {
            throw "POE2 逻辑还原包 manifest 未声明 BaseItemTypes。"
        }
        foreach ($Entry in @($Archive.Entries | Where-Object { -not [string]::IsNullOrEmpty($_.Name) })) {
            if ([string]$Entry.FullName -eq "poe2-restore-manifest.json") {
                continue
            }
            $Key = ([string]$Entry.FullName).Replace('\', '/').ToLowerInvariant()
            if (-not $Seen.ContainsKey($Key)) {
                throw "POE2 逻辑还原包包含当前作用域之外的文件：$($Entry.FullName)"
            }
        }
        return $Manifest
    }
    finally {
        $Archive.Dispose()
    }
}

function Get-Poe2PhysicalBaseFingerprint {
    param([Parameter(Mandatory = $true)][string]$Poe2Dir)

    $GameRoot = (Resolve-Path -LiteralPath $Poe2Dir).Path
    $Bundles2Root = Join-Path $GameRoot "Bundles2"
    if (-not (Test-Path -LiteralPath $Bundles2Root -PathType Container)) {
        throw "无法读取 Bundles2 官方底板：目录不存在：$Bundles2Root"
    }

    $Executables = @(Get-ChildItem -LiteralPath $GameRoot -Filter "PathOfExile*.exe" -File -ErrorAction Stop | Sort-Object Name)
    $TopLevelBundles = @(Get-ChildItem -LiteralPath $Bundles2Root -Filter "*.bundle.bin" -File -ErrorAction Stop | Sort-Object Name)
    if ($Executables.Count -eq 0) {
        throw "无法确认官方底板：游戏根目录没有 PathOfExile*.exe。"
    }
    if ($TopLevelBundles.Count -eq 0) {
        throw "无法确认官方底板：Bundles2 顶层没有 *.bundle.bin。"
    }

    $Records = New-Object System.Collections.Generic.List[object]
    foreach ($File in $Executables) {
        $Records.Add([pscustomobject][ordered]@{
                path = $File.Name
                length = [long]$File.Length
                last_write_time_utc = $File.LastWriteTimeUtc.ToString("o", [System.Globalization.CultureInfo]::InvariantCulture)
            })
    }
    foreach ($File in $TopLevelBundles) {
        $Records.Add([pscustomobject][ordered]@{
                path = "Bundles2/$($File.Name)"
                length = [long]$File.Length
                last_write_time_utc = $File.LastWriteTimeUtc.ToString("o", [System.Globalization.CultureInfo]::InvariantCulture)
            })
    }

    $SortedRecords = @($Records | Sort-Object @{ Expression = { ([string]$_.path).ToLowerInvariant() } })
    $CanonicalLines = @($SortedRecords | ForEach-Object {
            "{0}|{1}|{2}" -f ([string]$_.path).ToLowerInvariant(), [long]$_.length, [string]$_.last_write_time_utc
        })
    $Canonical = [string]::Join("`n", $CanonicalLines)

    return [pscustomobject][ordered]@{
        version = 1
        algorithm = "path-length-last-write-time-utc-v1"
        files = $SortedRecords
        inventory_sha256 = Get-Poe2TextSha256Hex -Text $Canonical
    }
}

function Get-Poe2Bundles2MutationFingerprint {
    param([Parameter(Mandatory = $true)][string]$Bundles2Dir)

    $Root = (Resolve-Path -LiteralPath $Bundles2Dir).Path
    $RootPrefix = $Root.TrimEnd(
        [System.IO.Path]::DirectorySeparatorChar,
        [System.IO.Path]::AltDirectorySeparatorChar
    ) + [System.IO.Path]::DirectorySeparatorChar
    $Files = New-Object System.Collections.Generic.List[object]

    foreach ($Relative in @("_.index.bin", "_.index.high.bin", "_.index.low.bin", ".index.dbg")) {
        $Path = Join-Path $Root $Relative
        if (Test-Path -LiteralPath $Path -PathType Leaf) {
            $Files.Add((Get-Item -LiteralPath $Path -ErrorAction Stop))
        }
    }
    $LibDir = Join-Path $Root "LibGGPK3"
    if (Test-Path -LiteralPath $LibDir -PathType Container) {
        foreach ($File in @(Get-ChildItem -LiteralPath $LibDir -Recurse -File -ErrorAction Stop | Sort-Object FullName)) {
            $Files.Add($File)
        }
    }

    if (-not ($Files | Where-Object { $_.FullName.Equals((Join-Path $Root "_.index.bin"), [System.StringComparison]::OrdinalIgnoreCase) } | Select-Object -First 1)) {
        throw "无法确认 Bundles2 写入状态：_.index.bin 不存在。"
    }

    $Records = @($Files | ForEach-Object {
            $Relative = $_.FullName.Substring($RootPrefix.Length).Replace("\", "/")
            [pscustomobject][ordered]@{
                path = $Relative
                length = [long]$_.Length
                sha256 = Get-Poe2Sha256Hex -Path $_.FullName
            }
        } | Sort-Object @{ Expression = { ([string]$_.path).ToLowerInvariant() } })
    $Canonical = [string]::Join("`n", @($Records | ForEach-Object {
                "{0}|{1}|{2}" -f ([string]$_.path).ToLowerInvariant(), [long]$_.length, ([string]$_.sha256).ToLowerInvariant()
            }))
    return [pscustomobject][ordered]@{
        version = 1
        algorithm = "path-length-sha256-v1"
        files = $Records
        inventory_sha256 = Get-Poe2TextSha256Hex -Text $Canonical
    }
}

function Assert-Poe2Bundles2MutationFingerprintCurrent {
    param(
        [Parameter(Mandatory = $true)]$Expected,
        [Parameter(Mandatory = $true)][string]$Bundles2Dir
    )

    if ($null -eq $Expected -or [int]$Expected.version -ne 1 -or [string]$Expected.algorithm -ne "path-length-sha256-v1") {
        throw "真实还原包缺少可识别的 Bundles2 写入前状态指纹。"
    }
    $Current = Get-Poe2Bundles2MutationFingerprint -Bundles2Dir $Bundles2Dir
    if (@($Expected.files).Count -ne @($Current.files).Count) {
        throw "Bundles2 状态已并发变化：文件数量与本次写入准备时不同。请等待游戏平台更新完成并完全关闭游戏与启动器后重试。"
    }
    $ExpectedHash = [string]$Expected.inventory_sha256
    if ($ExpectedHash -notmatch '^[0-9a-fA-F]{64}$' -or -not $ExpectedHash.Equals([string]$Current.inventory_sha256, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "Bundles2 状态已并发变化：索引或 LibGGPK3 内容与本次写入准备时不同。请等待游戏平台更新完成并完全关闭游戏与启动器后重试。"
    }
    return $Current
}

function ConvertTo-Poe2UtcDateTimeOffset {
    param(
        [Parameter(Mandatory = $true)]$Text,
        [string]$Name = "timestamp"
    )

    if ($Text -is [System.DateTimeOffset]) {
        return $Text.ToUniversalTime()
    }
    if ($Text -is [System.DateTime]) {
        return [System.DateTimeOffset]$Text.ToUniversalTime()
    }

    [System.DateTimeOffset]$Parsed = [System.DateTimeOffset]::MinValue
    $TextValue = [string]$Text
    $Ok = [System.DateTimeOffset]::TryParse(
        $TextValue,
        [System.Globalization.CultureInfo]::InvariantCulture,
        [System.Globalization.DateTimeStyles]::RoundtripKind,
        [ref]$Parsed
    )
    if (-not $Ok) {
        throw "无法解析真实还原包的 $Name：$TextValue"
    }
    return $Parsed.ToUniversalTime()
}

function Assert-Poe2PhysicalRestoreManifestCurrent {
    param(
        [Parameter(Mandatory = $true)]$Manifest,
        [Parameter(Mandatory = $true)][string]$Poe2Dir,
        [int]$LegacyClockToleranceSeconds = 5
    )

    if ([string]$Manifest.kind -ne "poe2-price-patch-physical-restore") {
        throw "真实还原包 manifest kind 无效。"
    }

    try {
        $ManifestVersion = [int]$Manifest.version
    }
    catch {
        throw "真实还原包 manifest version 无法解析。"
    }
    $Current = Get-Poe2PhysicalBaseFingerprint -Poe2Dir $Poe2Dir

    if ($ManifestVersion -eq 2) {
        $Expected = $Manifest.base_fingerprint
        if ($null -eq $Expected -or [int]$Expected.version -ne 1) {
            throw "真实还原包 v2 缺少可识别的官方底板指纹。"
        }

        $ExpectedFiles = @($Expected.files)
        $CurrentFiles = @($Current.files)
        if ($ExpectedFiles.Count -ne $CurrentFiles.Count) {
            throw "真实还原包已过期：官方底板文件数量已变化（备份 $($ExpectedFiles.Count)，当前 $($CurrentFiles.Count)）。"
        }

        $CurrentByPath = @{}
        foreach ($File in $CurrentFiles) {
            $CurrentByPath[([string]$File.path).ToLowerInvariant()] = $File
        }
        $Seen = @{}
        foreach ($File in $ExpectedFiles) {
            $Relative = [string]$File.path
            if ([string]::IsNullOrWhiteSpace($Relative)) {
                throw "真实还原包 v2 的官方底板指纹包含空路径。"
            }
            $Key = $Relative.ToLowerInvariant()
            if ($Seen.ContainsKey($Key)) {
                throw "真实还原包 v2 的官方底板指纹包含重复路径：$Relative"
            }
            $Seen[$Key] = $true
            if (-not $CurrentByPath.ContainsKey($Key)) {
                throw "真实还原包已过期：官方底板文件已删除或改名：$Relative"
            }

            $CurrentFile = $CurrentByPath[$Key]
            try {
                $ExpectedLength = [long]$File.length
            }
            catch {
                throw "真实还原包 v2 的文件长度无法解析：$Relative"
            }
            if ($ExpectedLength -ne [long]$CurrentFile.length) {
                throw "真实还原包已过期：官方底板文件长度已变化：$Relative"
            }

            $ExpectedTime = ConvertTo-Poe2UtcDateTimeOffset -Text $File.last_write_time_utc -Name "$Relative LastWriteTimeUtc"
            $CurrentTime = ConvertTo-Poe2UtcDateTimeOffset -Text $CurrentFile.last_write_time_utc -Name "$Relative current LastWriteTimeUtc"
            if ($ExpectedTime.UtcDateTime.Ticks -ne $CurrentTime.UtcDateTime.Ticks) {
                throw "真实还原包已过期：官方底板文件时间已变化：$Relative"
            }
        }

        $ExpectedInventory = [string]$Expected.inventory_sha256
        if ($ExpectedInventory -notmatch '^[0-9a-fA-F]{64}$') {
            throw "真实还原包 v2 的官方底板组合指纹无效。"
        }
        if (-not $ExpectedInventory.Equals([string]$Current.inventory_sha256, [System.StringComparison]::OrdinalIgnoreCase)) {
            throw "真实还原包已过期：官方底板组合指纹与当前游戏不一致。"
        }
        return $Current
    }

    if ($ManifestVersion -eq 1) {
        $CreatedAt = ConvertTo-Poe2UtcDateTimeOffset -Text $Manifest.created_at -Name "created_at"
        if ($CreatedAt -gt [System.DateTimeOffset]::UtcNow.AddMinutes(5)) {
            throw "旧版真实还原包的 created_at 晚于当前时间，无法安全确认兼容性：$($CreatedAt.ToString('o'))。"
        }
        $LatestAllowed = $CreatedAt.AddSeconds([Math]::Max(0, $LegacyClockToleranceSeconds))
        foreach ($File in @($Current.files)) {
            $CurrentTime = ConvertTo-Poe2UtcDateTimeOffset -Text $File.last_write_time_utc -Name "$($File.path) current LastWriteTimeUtc"
            if ($CurrentTime -gt $LatestAllowed) {
                throw "旧版真实还原包已过期：$($File.path) 的修改时间 $($CurrentTime.ToString('o')) 晚于备份创建时间 $($CreatedAt.ToString('o'))。"
            }
        }
        return $Current
    }

    throw "不支持的真实还原包 manifest version：$ManifestVersion"
}

function Assert-Poe2PhysicalRestoreZip {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$Poe2Dir,
        [Parameter(Mandatory = $true)]$InstallInfo
    )

    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        throw "真实还原包不存在：$Path"
    }

    Add-Type -AssemblyName System.IO.Compression
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $CrcByName = Get-Poe2ZipEntryCrc32Map -Path $Path
    $Archive = [System.IO.Compression.ZipFile]::OpenRead($Path)
    try {
        $ManifestEntry = $Archive.GetEntry("manifest.json")
        if ($null -eq $ManifestEntry) {
            throw "真实还原包缺少 manifest.json。"
        }

        $Reader = New-Object System.IO.StreamReader($ManifestEntry.Open(), [System.Text.Encoding]::UTF8)
        try {
            $ManifestText = $Reader.ReadToEnd()
        }
        finally {
            $Reader.Dispose()
        }
        try {
            $Manifest = $ManifestText | ConvertFrom-Json
        }
        catch {
            throw "真实还原包 manifest.json 无法解析：$($_.Exception.Message)"
        }

        if ([string]$Manifest.install_kind -ne [string]$InstallInfo.InstallKind) {
            throw "真实还原包属于 $($Manifest.install_kind)，当前安装为 $($InstallInfo.InstallKind)。"
        }
        if (-not [string]::IsNullOrWhiteSpace([string]$Manifest.target_path) -and [string]$Manifest.target_path -ne [string]$InstallInfo.TcBaseItemsPath) {
            throw "真实还原包目标为 $($Manifest.target_path)，当前目标为 $($InstallInfo.TcBaseItemsPath)。"
        }
        if (-not [string]::IsNullOrWhiteSpace([string]$Manifest.mode) -and [string]$Manifest.mode -ne "Bundles2") {
            throw "真实还原包模式无效：$($Manifest.mode)"
        }

        Assert-Poe2PhysicalRestoreManifestCurrent -Manifest $Manifest -Poe2Dir $Poe2Dir | Out-Null

        $PhysicalEntries = @($Archive.Entries | Where-Object { -not [string]::IsNullOrEmpty($_.Name) -and $_.FullName -like "Bundles2/*" })
        $IndexEntry = @($PhysicalEntries | Where-Object { $_.FullName -eq "Bundles2/_.index.bin" })
        if ($IndexEntry.Count -ne 1 -or $IndexEntry[0].Length -le 1048576) {
            throw "真实还原包没有有效的 Bundles2/_.index.bin。"
        }

        $SeenEntries = @{}
        foreach ($Entry in $Archive.Entries) {
            if ([string]::IsNullOrEmpty($Entry.Name)) {
                continue
            }
            $Name = [string]$Entry.FullName
            if ($Name -ne "manifest.json" -and $Name -notmatch '^Bundles2/(?:_\.index\.bin|_\.index\.(?:high|low)\.bin|\.index\.dbg|LibGGPK3/.+)$') {
                throw "真实还原包包含不允许写入的条目：$Name"
            }
            $Key = $Name.ToLowerInvariant()
            if ($SeenEntries.ContainsKey($Key)) {
                throw "真实还原包包含重复条目：$Name"
            }
            $SeenEntries[$Key] = $true
            if (-not $CrcByName.ContainsKey($Name)) {
                throw "ZIP 中央目录缺少条目 CRC：$Name"
            }
        }

        try {
            $ManifestVersion = [int]$Manifest.version
        }
        catch {
            throw "真实还原包 manifest version 无法解析。"
        }
        $RestoreFileByPath = @{}
        if ($ManifestVersion -eq 2) {
            foreach ($Descriptor in @($Manifest.restore_files)) {
                $DescriptorPath = [string]$Descriptor.path
                if ([string]::IsNullOrWhiteSpace($DescriptorPath)) {
                    throw "真实还原包 v2 的 restore_files 包含空路径。"
                }
                $DescriptorKey = $DescriptorPath.ToLowerInvariant()
                if ($RestoreFileByPath.ContainsKey($DescriptorKey)) {
                    throw "真实还原包 v2 的 restore_files 包含重复路径：$DescriptorPath"
                }
                $RestoreFileByPath[$DescriptorKey] = $Descriptor
            }
            if ($RestoreFileByPath.Count -ne $PhysicalEntries.Count) {
                throw "真实还原包 v2 的 restore_files 与 ZIP 条目数量不一致。"
            }
        }

        foreach ($Entry in @($ManifestEntry) + $PhysicalEntries) {
            $Integrity = Get-Poe2ZipEntryStreamIntegrity -Entry $Entry
            $ExpectedCrc = [string]$CrcByName[[string]$Entry.FullName]
            if (-not $Integrity.Crc32.Equals($ExpectedCrc, [System.StringComparison]::OrdinalIgnoreCase)) {
                throw "真实还原包 CRC 校验失败：$($Entry.FullName)"
            }
            if ($Integrity.Length -ne [long]$Entry.Length) {
                throw "真实还原包解压长度校验失败：$($Entry.FullName)"
            }

            if ($ManifestVersion -eq 2 -and $Entry.FullName -ne "manifest.json") {
                $DescriptorKey = ([string]$Entry.FullName).ToLowerInvariant()
                if (-not $RestoreFileByPath.ContainsKey($DescriptorKey)) {
                    throw "真实还原包 v2 缺少条目描述：$($Entry.FullName)"
                }
                $Descriptor = $RestoreFileByPath[$DescriptorKey]
                try {
                    $ExpectedLength = [long]$Descriptor.length
                }
                catch {
                    throw "真实还原包 v2 的条目长度无法解析：$($Entry.FullName)"
                }
                if ($ExpectedLength -ne $Integrity.Length) {
                    throw "真实还原包 v2 的条目长度不匹配：$($Entry.FullName)"
                }
                $ExpectedSha = [string]$Descriptor.sha256
                if ($ExpectedSha -notmatch '^[0-9a-fA-F]{64}$' -or -not $Integrity.Sha256.Equals($ExpectedSha, [System.StringComparison]::OrdinalIgnoreCase)) {
                    throw "真实还原包 v2 的条目 SHA256 校验失败：$($Entry.FullName)"
                }
                $DescriptorCrc = [string]$Descriptor.crc32
                if ($DescriptorCrc -notmatch '^[0-9a-fA-F]{8}$' -or -not $Integrity.Crc32.Equals($DescriptorCrc, [System.StringComparison]::OrdinalIgnoreCase)) {
                    throw "真实还原包 v2 的条目 CRC32 校验失败：$($Entry.FullName)"
                }
            }
        }

        return $Manifest
    }
    finally {
        $Archive.Dispose()
    }
}

function Move-Poe2FileAtomically {
    param(
        [Parameter(Mandatory = $true)][string]$Source,
        [Parameter(Mandatory = $true)][string]$Destination
    )

    $SourceFull = [System.IO.Path]::GetFullPath($Source)
    $DestinationFull = [System.IO.Path]::GetFullPath($Destination)
    $DestinationDir = Split-Path -Parent $DestinationFull
    New-Item -ItemType Directory -Force -Path $DestinationDir | Out-Null

    if (-not (Test-Path -LiteralPath $DestinationFull -PathType Leaf)) {
        [System.IO.File]::Move($SourceFull, $DestinationFull)
        return $DestinationFull
    }

    $SafetyBackup = Join-Path $DestinationDir ([string]::Concat(".", (Split-Path -Leaf $DestinationFull), ".replace-backup-", [Guid]::NewGuid().ToString("N")))
    $FailedReplacement = Join-Path $DestinationDir ([string]::Concat(".", (Split-Path -Leaf $DestinationFull), ".failed-replacement-", [Guid]::NewGuid().ToString("N")))
    $ReplaceSucceeded = $false
    $RollbackSucceeded = $false
    try {
        $DestAttrs = [System.IO.File]::GetAttributes($DestinationFull)
        if (($DestAttrs -band [System.IO.FileAttributes]::ReadOnly) -ne 0) {
            [System.IO.File]::SetAttributes(
                $DestinationFull,
                ($DestAttrs -band (-bnot [System.IO.FileAttributes]::ReadOnly))
            )
        }
    }
    catch {
    }

    try {
        [System.IO.File]::Replace($SourceFull, $DestinationFull, $SafetyBackup, $true)
        $ReplaceSucceeded = $true
    }
    catch {
        $OriginalError = $_
        if (Test-Path -LiteralPath $SafetyBackup -PathType Leaf) {
            try {
                if (Test-Path -LiteralPath $DestinationFull -PathType Leaf) {
                    [System.IO.File]::Replace($SafetyBackup, $DestinationFull, $FailedReplacement, $true)
                }
                else {
                    [System.IO.File]::Move($SafetyBackup, $DestinationFull)
                }
                $RollbackSucceeded = $true
            }
            catch {
                throw "原子替换失败，自动恢复旧文件也失败。旧文件备份已保留：$SafetyBackup；目标：$DestinationFull；原始错误：$($OriginalError.Exception.Message)；恢复错误：$($_.Exception.Message)"
            }
        }
        elseif (-not (Test-Path -LiteralPath $DestinationFull -PathType Leaf)) {
            throw "原子替换失败，目标和安全备份均不存在。目标：$DestinationFull；原始错误：$($OriginalError.Exception.Message)"
        }
        throw $OriginalError
    }
    finally {
        if ($ReplaceSucceeded -or $RollbackSucceeded) {
            if (Test-Path -LiteralPath $SafetyBackup -PathType Leaf) {
                Remove-Item -LiteralPath $SafetyBackup -Force -ErrorAction SilentlyContinue
            }
            if (Test-Path -LiteralPath $FailedReplacement -PathType Leaf) {
                Remove-Item -LiteralPath $FailedReplacement -Force -ErrorAction SilentlyContinue
            }
        }
    }

    return $DestinationFull
}

function Copy-Poe2FileAtomically {
    param(
        [Parameter(Mandatory = $true)][string]$Source,
        [Parameter(Mandatory = $true)][string]$Destination
    )

    $SourceFull = (Resolve-Path -LiteralPath $Source).Path
    $DestinationFull = [System.IO.Path]::GetFullPath($Destination)
    if ($SourceFull.Equals($DestinationFull, [System.StringComparison]::OrdinalIgnoreCase)) {
        return $SourceFull
    }
    $DestinationDir = Split-Path -Parent $DestinationFull
    New-Item -ItemType Directory -Force -Path $DestinationDir | Out-Null
    $TempCopy = Join-Path $DestinationDir ([string]::Concat(".", (Split-Path -Leaf $DestinationFull), ".copy-", [Guid]::NewGuid().ToString("N"), ".tmp"))
    try {
        [System.IO.File]::Copy($SourceFull, $TempCopy, $false)
        Move-Poe2FileAtomically -Source $TempCopy -Destination $DestinationFull | Out-Null
    }
    finally {
        if (Test-Path -LiteralPath $TempCopy -PathType Leaf) {
            Remove-Item -LiteralPath $TempCopy -Force -ErrorAction SilentlyContinue
        }
    }
    return (Resolve-Path -LiteralPath $DestinationFull).Path
}

function Invoke-Poe2NativeCommand {
    param(
        [Parameter(Mandatory = $true)][string]$FilePath,
        [string[]]$ArgumentList = @(),
        [string]$LogPath = ""
    )

    $PreviousErrorAction = $ErrorActionPreference
    $OutputLines = @()
    $CommandExitCode = 1
    try {
        $ErrorActionPreference = "Continue"
        $RawOutput = @(& $FilePath @ArgumentList 2>&1)
        $CommandExitCode = $LASTEXITCODE
        $OutputLines = @($RawOutput | ForEach-Object { [string]$_ })
    }
    finally {
        $ErrorActionPreference = $PreviousErrorAction
    }
    if (-not [string]::IsNullOrWhiteSpace($LogPath)) {
        Set-Content -LiteralPath $LogPath -Encoding UTF8 -Value $OutputLines
    }
    return [pscustomobject]@{
        ExitCode = $CommandExitCode
        Lines = $OutputLines
        Text = ($OutputLines -join "`n")
    }
}

function Invoke-Poe2BundleExtractBatch {
    param(
        [Parameter(Mandatory = $true)][string]$IndexPath,
        [Parameter(Mandatory = $true)][object[]]$Entries,
        [Parameter(Mandatory = $true)][string]$LogPath,
        [int]$MaxAttempts = 3,
        [int]$RetryDelaySeconds = 2,
        [switch]$Ggpk,
        [string[]]$OptionalPaths = @()
    )

    $TempDir = Join-Path $env:TEMP ("poe2_extract_batch_" + [Guid]::NewGuid().ToString("N"))
    $RequestListPath = Join-Path $TempDir "request.txt"
    $Paths = @($Entries | ForEach-Object { ([string]$_.Path).Replace("\", "/") })
    $ExtractMode = if ($Ggpk) { "--extract-ggpk-list" } else { "--extract-list" }
    $Attempts = [Math]::Max(1, $MaxAttempts)
    try {
        New-Item -ItemType Directory -Path $TempDir | Out-Null
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $LogPath) | Out-Null
        foreach ($Entry in $Entries) {
            if (Test-Path -LiteralPath $Entry.Destination -PathType Leaf) {
                try {
                    Remove-Item -LiteralPath $Entry.Destination -Force -ErrorAction Stop
                }
                catch {
                    if ($Entry.Required -or $Entry.Path -notin $OptionalPaths) { throw }
                    # Publication below must still replace this exact destination.
                    Write-Warning "旧的可选资源暂时无法清理：$($Entry.Path)"
                }
            }
        }
        [System.IO.File]::WriteAllLines($RequestListPath, [string[]]$Paths, [System.Text.UTF8Encoding]::new($false))
        Set-Content -LiteralPath $LogPath -Encoding UTF8 -Value "BundleExtractor $ExtractMode"
        for ($Attempt = 1; $Attempt -le $Attempts; $Attempt++) {
            # Each try gets a fresh output directory. Never join two index generations.
            $OutputDir = Join-Path $TempDir "attempt-$Attempt"
            New-Item -ItemType Directory -Path $OutputDir | Out-Null
            Add-Content -LiteralPath $LogPath -Encoding UTF8 -Value "--- BundleExtractor attempt $Attempt/$Attempts ---"
            $NativeRun = Invoke-Poe2NativeCommand -FilePath $BundledBundleExtractorExe -ArgumentList @($ExtractMode, $IndexPath, $RequestListPath, $OutputDir)
            $ExtractExitCode = $NativeRun.ExitCode
            $Lines = $NativeRun.Lines
            $Lines | ForEach-Object { Write-Host $_ }
            Add-Content -LiteralPath $LogPath -Encoding UTF8 -Value $Lines
            $Found = @()
            $Missing = @()
            for ($Index = 0; $Index -lt $Entries.Count; $Index++) {
                $Entry = $Entries[$Index]
                $Source = Join-Path $OutputDir ("{0:D6}.bin" -f $Index)
                $Success = "Extracted [$($Index + 1)/$($Entries.Count)]: $($Paths[$Index])"
                # Exit 2 means individual files failed. A partial .bin may exist
                # after a write exception, so require the tool's exact receipt.
                if ($ExtractExitCode -in @(0, 2) -and $Lines -contains $Success -and
                    [System.IO.File]::Exists($Source) -and ([System.IO.FileInfo]$Source).Length -gt 0) {
                    $Found += [pscustomobject]@{ Entry = $Entry; Source = $Source }
                }
                else {
                    $Missing += $Entry
                }
            }
            if ($Missing.Count -eq 0 -and $ExtractExitCode -eq 0) { break }
            # A missing optional tablet template should not force two more
            # full GGPK index loads. All required receipts still have to match.
            if ($ExtractExitCode -eq 2 -and $Missing.Count -and $OptionalPaths.Count -and
                -not @($Missing | Where-Object { $_.Required -or $_.Path -notin $OptionalPaths }).Count) { break }
            if ($Attempt -lt $Attempts) {
                Write-Warning "BundleExtractor 提取未完成（退出码 $ExtractExitCode，缺少 $($Missing.Count) 个文件），$RetryDelaySeconds 秒后重试。"
                Start-Sleep -Seconds ([Math]::Max(0, $RetryDelaySeconds))
            }
        }
        if ($ExtractExitCode -eq 0 -and $Missing.Count) { $ExtractExitCode = 2 }
        $Published = @()
        if (@($Missing | Where-Object { $_.Required }).Count -eq 0) {
            foreach ($File in $Found) {
                try {
                    Copy-Poe2FileAtomically -Source $File.Source -Destination $File.Entry.Destination | Out-Null
                    $Published += $File.Entry
                }
                catch {
                    if ($File.Entry.Required -or $File.Entry.Path -notin $OptionalPaths) { throw }
                    $Missing += $File.Entry
                    $ExtractExitCode = 2
                    $Message = "Error: $($File.Entry.Path): $($_.Exception.Message)"
                    $Lines += $Message
                    Add-Content -LiteralPath $LogPath -Encoding UTF8 -Value $Message
                }
            }
        }
        foreach ($Entry in $Missing) {
            Add-Content -LiteralPath $LogPath -Encoding UTF8 -Value "Missing or incomplete: $($Entry.Path)"
        }
        return [pscustomobject]@{
            ExitCode = $ExtractExitCode
            Entries = $Published
            Missing = $Missing
            Errors = @($Lines | Where-Object { $_ -match '^(Error:|FAIL:|Exception|Unhandled exception)' })
            LogPath = $LogPath
        }
    }
    finally {
        if (Test-Path -LiteralPath $TempDir -PathType Container) {
            Remove-Item -LiteralPath $TempDir -Recurse -Force -ErrorAction SilentlyContinue
        }
    }
}

function Get-Poe2ExtractFailureDetail {
    param([Parameter(Mandatory = $true)]$Result, [Parameter(Mandatory = $true)][string]$GamePath)

    $Cause = $Result.Errors | Where-Object { $_.IndexOf($GamePath, [StringComparison]::OrdinalIgnoreCase) -ge 0 } | Select-Object -First 1
    if (-not $Cause) { $Cause = $Result.Errors | Where-Object { $_ -notmatch "^Error: (Failed to extract|File not found in)" } | Select-Object -First 1 }
    if (-not $Cause) { return "提取工具未返回完整文件。" }
    if ($Cause -match 'Cannot find bundle|Unable to open bundle|EniBundle[/\\]') {
        return "索引指向的资源包缺失或无法打开。原始错误：$Cause"
    }
    return "原始错误：$Cause"
}

function Test-PoePatchProcessExited {
    param([Parameter(Mandatory = $true)]$Process)

    # Windows can retain an exited process in enumeration while another program
    # holds a handle to it. Only a confirmed exit may bypass the process guard;
    # inaccessible status, zero CPU or an empty path do not prove termination.
    try { return ($Process.HasExited -eq $true) }
    catch { return $false }
}

function Test-PoePatchProcessForRoot {
    param(
        [Parameter(Mandatory = $true)]$Process,
        [Parameter(Mandatory = $true)][string]$GameRoot
    )

    if (Test-PoePatchProcessExited -Process $Process) { return $false }
    $MatchesRoot = $true
    try {
        $Image = $Process.Path
        # A relative, missing or inaccessible image cannot establish another install.
        if ($Image -match '^[a-zA-Z]:[\\/]') {
            $FullPath = [IO.Path]::GetFullPath($Image)
            $RootPrefix = [IO.Path]::GetFullPath($GameRoot).TrimEnd('\','/') + '\'
            if (-not $FullPath.StartsWith($RootPrefix, [StringComparison]::OrdinalIgnoreCase)) {
                # Junctions can give a single game directory two different names.
                foreach ($Path in @($RootPrefix, $FullPath)) {
                    for ($Part = $Path; $Part; $Part = [IO.Path]::GetDirectoryName($Part)) {
                        if ([IO.File]::GetAttributes($Part) -band [IO.FileAttributes]::ReparsePoint) {
                            return -not (Test-PoePatchProcessExited -Process $Process)
                        }
                    }
                }
                $MatchesRoot = $false
            }
        }
    }
    catch { $MatchesRoot = $true }
    return $MatchesRoot -and -not (Test-PoePatchProcessExited -Process $Process)
}

function Test-Poe2IsAdministrator {
    try {
        $Identity = [System.Security.Principal.WindowsIdentity]::GetCurrent()
        $Principal = New-Object System.Security.Principal.WindowsPrincipal($Identity)
        return $Principal.IsInRole([System.Security.Principal.WindowsBuiltInRole]::Administrator)
    }
    catch {
        return $false
    }
}

function Clear-Poe2GameTargetReadOnlyAttributes {
    param([Parameter(Mandatory = $true)][string]$IndexPath)

    $Cleared = New-Object System.Collections.Generic.List[string]
    $Failed = New-Object System.Collections.Generic.List[string]
    $Targets = New-Object System.Collections.Generic.List[string]
    [void]$Targets.Add($IndexPath)

    $Leaf = Split-Path -Leaf $IndexPath
    if ($Leaf -ieq "_.index.bin") {
        $Bundles2Dir = Split-Path -Parent $IndexPath
        foreach ($Sibling in @("_.index.high.bin", "_.index.low.bin", ".index.dbg")) {
            $SiblingPath = Join-Path $Bundles2Dir $Sibling
            if (Test-Path -LiteralPath $SiblingPath -PathType Leaf) {
                [void]$Targets.Add($SiblingPath)
            }
        }
        $LibDir = Join-Path $Bundles2Dir "LibGGPK3"
        if (Test-Path -LiteralPath $LibDir -PathType Container) {
            foreach ($File in @(Get-ChildItem -LiteralPath $LibDir -Recurse -File -ErrorAction SilentlyContinue)) {
                [void]$Targets.Add($File.FullName)
            }
        }
    }

    foreach ($Target in $Targets) {
        if (-not (Test-Path -LiteralPath $Target -PathType Leaf)) {
            continue
        }
        try {
            $Attrs = [System.IO.File]::GetAttributes($Target)
            if (($Attrs -band [System.IO.FileAttributes]::ReadOnly) -ne 0) {
                [System.IO.File]::SetAttributes(
                    $Target,
                    ($Attrs -band (-bnot [System.IO.FileAttributes]::ReadOnly))
                )
                [void]$Cleared.Add($Target)
            }
        }
        catch {
            [void]$Failed.Add($Target)
        }
    }

    return [pscustomobject]@{
        Cleared = @($Cleared)
        Failed  = @($Failed)
    }
}

function Assert-Poe2GameFilesAvailable {
    param(
        [Parameter(Mandatory = $true)][string]$Poe2Dir,
        [Parameter(Mandatory = $true)][string]$IndexPath,
        [int]$RetryCount = 5,
        [int]$RetryDelaySeconds = 2
    )

    $Attempts = [Math]::Max(1, $RetryCount)
    $ReadOnlyNoticeShown = $false
    for ($Attempt = 1; $Attempt -le $Attempts; $Attempt++) {
        $RunningGames = @(Get-Process -ErrorAction SilentlyContinue | Where-Object {
                if ($_.ProcessName -like "PathOfExile*") {
                    Test-PoePatchProcessForRoot -Process $_ -GameRoot $Poe2Dir
                }
                elseif ($_.ProcessName -eq "Client") {
                    if (Test-PoePatchProcessExited -Process $_) { $false }
                    else {
                        try {
                            $Image = $_.Path
                            $Image -match '^[a-zA-Z]:[\\/]' -and
                                [IO.Path]::GetFullPath($Image).StartsWith(([IO.Path]::GetFullPath($Poe2Dir).TrimEnd('\', '/') + '\'), [StringComparison]::OrdinalIgnoreCase) -and
                                -not (Test-PoePatchProcessExited -Process $_)
                        }
                        catch { $false }
                    }
                }
                else { $false }
            })
        if ($RunningGames.Count -gt 0) {
            if ($Attempt -ge $Attempts) {
                $Names = [string]::Join(", ", @($RunningGames | ForEach-Object { "$($_.ProcessName) (PID $($_.Id))" }))
                throw "检测到游戏仍在运行或无法确认进程所属目录，请关闭相关游戏后重试。进程：$Names"
            }
            Write-Host "检测到游戏仍在运行，等待关闭后自动重试（$Attempt/$Attempts）..." -ForegroundColor Yellow
            Start-Sleep -Seconds ([Math]::Max(1, $RetryDelaySeconds))
            continue
        }

        $ReadOnlyResult = Clear-Poe2GameTargetReadOnlyAttributes -IndexPath $IndexPath
        if (-not $ReadOnlyNoticeShown -and @($ReadOnlyResult.Cleared).Count -gt 0) {
            $ReadOnlyNoticeShown = $true
            Write-Host "检测到游戏文件带有只读属性，已自动解除（$(@($ReadOnlyResult.Cleared).Count) 个文件）。" -ForegroundColor Yellow
        }

        $Stream = $null
        try {
            $Stream = [System.IO.File]::Open(
                $IndexPath,
                [System.IO.FileMode]::Open,
                [System.IO.FileAccess]::ReadWrite,
                [System.IO.FileShare]::None
            )
            return
        }
        catch {
            $InnerException = if ($null -ne $_.Exception.InnerException) { $_.Exception.InnerException } else { $_.Exception }
            $IsAccessDenied = ($InnerException -is [System.UnauthorizedAccessException])
            $TargetLabel = if ((Split-Path -Leaf $IndexPath) -ieq "Content.ggpk") { "游戏数据文件 Content.ggpk" } else { "Bundles2 索引文件" }
            if ($IsAccessDenied) {
                $IsStillReadOnly = $false
                try {
                    $CurrentAttrs = [System.IO.File]::GetAttributes($IndexPath)
                    $IsStillReadOnly = (($CurrentAttrs -band [System.IO.FileAttributes]::ReadOnly) -ne 0)
                }
                catch { }

                if ($Attempt -eq 1 -and $Attempts -gt 1) {
                    Write-Host "游戏文件访问被拒绝，等待后复核一次权限..." -ForegroundColor Yellow
                    Start-Sleep -Seconds 1
                    continue
                }

                $IsAdmin = Test-Poe2IsAdministrator
                $ReadOnlyHint = if ($IsStillReadOnly) { "（当前文件仍带有只读属性且无权修改）" } else { "" }
                if (-not $IsAdmin) {
                    throw "${TargetLabel}无法写入（系统拒绝访问，权限不足）$ReadOnlyHint。常见于游戏安装在 Program Files 等受保护目录、文件权限受限，或被安全软件拦截。请先完全退出本软件（含右下角托盘图标），右键「物价补丁」选择「以管理员身份运行」后重试；若仍失败，请检查文件是否勾选了「只读」，或将本软件加入安全软件（Windows 安全中心受控文件夹访问、火绒、360）白名单。路径：$IndexPath。$($InnerException.Message)"
                }
                throw "${TargetLabel}无法写入（已以管理员身份运行，但系统仍拒绝访问）$ReadOnlyHint。常见于安全软件（Windows 安全中心「受控文件夹访问」、火绒、360）或游戏平台/防作弊保护拦截，或目录权限被锁定。请完全退出 WeGame/游戏平台并将本软件加入安全软件白名单，检查游戏目录安全权限与只读属性后重试。路径：$IndexPath。$($InnerException.Message)"
            }
            if ($Attempt -ge $Attempts) {
                throw "${TargetLabel}被占用或不可写，请关闭游戏并等待游戏平台更新完成后重试。路径：$IndexPath。$($_.Exception.Message)"
            }
            $WaitLabel = if ((Split-Path -Leaf $IndexPath) -ieq "Content.ggpk") { "Content.ggpk" } else { "Bundles2 索引" }
            Write-Host "$WaitLabel 暂时被占用，等待后自动重试（$Attempt/$Attempts）..." -ForegroundColor Yellow
            Start-Sleep -Seconds ([Math]::Max(1, $RetryDelaySeconds))
        }
        finally {
            if ($null -ne $Stream) {
                $Stream.Dispose()
            }
        }
    }
}

function Test-Poe2ReleaseMode {
    return ($env:POE2_PATCH_RELEASE -eq "1")
}

function Test-DotNet8Runtime {
    param([string]$DotnetPath)

    if ([string]::IsNullOrWhiteSpace($DotnetPath)) {
        return $false
    }
    if (-not (Test-Path -LiteralPath $DotnetPath -PathType Leaf)) {
        return $false
    }

    function Test-DotNet8RuntimeDirectory {
        param([string]$RuntimeDir)

        if ([string]::IsNullOrWhiteSpace($RuntimeDir) -or -not (Test-Path -LiteralPath $RuntimeDir -PathType Container)) {
            return $false
        }
        $RequiredFiles = @(
            "System.Private.CoreLib.dll",
            "System.Runtime.dll",
            "System.Collections.dll",
            "System.Console.dll",
            "System.IO.Compression.dll"
        )
        foreach ($FileName in $RequiredFiles) {
            if (-not (Test-Path -LiteralPath (Join-Path $RuntimeDir $FileName) -PathType Leaf)) {
                return $false
            }
        }
        return $true
    }

    try {
        $RuntimeLines = & $DotnetPath --list-runtimes 2>$null
        if ($LASTEXITCODE -ne 0) {
            return $false
        }

        $DotnetRoot = Split-Path -Parent (Resolve-Path -LiteralPath $DotnetPath).Path
        $LocalRuntimeRoot = Join-Path $DotnetRoot "shared\Microsoft.NETCore.App"
        if (Test-Path -LiteralPath $LocalRuntimeRoot -PathType Container) {
            $LocalRuntime = Get-ChildItem -LiteralPath $LocalRuntimeRoot -Directory |
                Where-Object { $_.Name -match '^8\.[0-9]+\.[0-9]+$' } |
                Sort-Object @{ Expression = { [version]$_.Name }; Descending = $true } |
                Select-Object -First 1
            if ($null -ne $LocalRuntime -and (Test-DotNet8RuntimeDirectory $LocalRuntime.FullName)) {
                return $true
            }
        }

        foreach ($Line in $RuntimeLines) {
            if ($Line -match '^Microsoft\.NETCore\.App\s+(8\.[0-9]+\.[0-9]+)\s+\[(.+)\]$') {
                $RuntimeDir = Join-Path $Matches[2] $Matches[1]
                if (Test-DotNet8RuntimeDirectory $RuntimeDir) {
                    return $true
                }
            }
        }
        return $false
    }
    catch {
        return $false
    }
}

function Get-LocalDotNet8 {
    param([string]$RepoRoot)

    $LocalDotnet = Join-Path $RepoRoot "tools\dotnet-runtime\dotnet.exe"
    if (Test-DotNet8Runtime $LocalDotnet) {
        return $LocalDotnet
    }

    return $null
}

function Get-SystemDotNet8 {
    $Command = Get-Command dotnet -ErrorAction SilentlyContinue
    if ($null -ne $Command -and (Test-DotNet8Runtime $Command.Source)) {
        return $Command.Source
    }

    return $null
}

function Get-UsableDotNet8 {
    param([string]$RepoRoot)

    $LocalDotnet = Get-LocalDotNet8 -RepoRoot $RepoRoot
    if (-not [string]::IsNullOrWhiteSpace($LocalDotnet)) {
        return $LocalDotnet
    }

    if (Test-Poe2ReleaseMode) {
        return $null
    }

    $SystemDotnet = Get-SystemDotNet8
    if (-not [string]::IsNullOrWhiteSpace($SystemDotnet)) {
        return $SystemDotnet
    }

    return $null
}

function Test-ZipHeader {
    param([string]$Path)

    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        return $false
    }

    $File = Get-Item -LiteralPath $Path
    if ($File.Length -lt 1048576) {
        return $false
    }

    $Stream = [System.IO.File]::OpenRead($Path)
    try {
        $Bytes = New-Object byte[] 2
        [void]$Stream.Read($Bytes, 0, 2)
        return ($Bytes[0] -eq 0x50 -and $Bytes[1] -eq 0x4B)
    }
    finally {
        $Stream.Dispose()
    }
}

function Invoke-DownloadWithRetry {
    param(
        [Parameter(Mandatory = $true)][string]$Url,
        [Parameter(Mandatory = $true)][string]$OutFile,
        [string]$ExpectedSha512 = "",
        [string]$ExpectedSha256 = "",
        [int]$Retries = 3,
        [int]$TimeoutSeconds = 120
    )

    if ([string]::IsNullOrWhiteSpace($ExpectedSha512) -and [string]::IsNullOrWhiteSpace($ExpectedSha256)) {
        throw "A pinned SHA512 or SHA256 checksum is required for runtime downloads."
    }

    try {
        [System.Net.ServicePointManager]::SecurityProtocol = [System.Net.SecurityProtocolType]::Tls12
    }
    catch {
    }

    for ($Attempt = 1; $Attempt -le $Retries; $Attempt++) {
        $TempFile = [string]::Concat($OutFile, ".download-", [Guid]::NewGuid().ToString("N"), ".tmp")
        try {
            Invoke-WebRequest -Uri $Url -OutFile $TempFile -UseBasicParsing -TimeoutSec ([Math]::Max(30, $TimeoutSeconds))
            if (-not (Test-ZipHeader $TempFile)) {
                throw "Downloaded file is not a valid runtime zip."
            }
            if (-not [string]::IsNullOrWhiteSpace($ExpectedSha512)) {
                $ActualSha512 = (Get-FileHash -LiteralPath $TempFile -Algorithm SHA512).Hash
                if (-not $ActualSha512.Equals($ExpectedSha512, [System.StringComparison]::OrdinalIgnoreCase)) {
                    throw "Downloaded runtime SHA512 does not match pinned release metadata."
                }
            }
            else {
                $ActualSha256 = (Get-FileHash -LiteralPath $TempFile -Algorithm SHA256).Hash
                if (-not $ActualSha256.Equals($ExpectedSha256, [System.StringComparison]::OrdinalIgnoreCase)) {
                    throw "Downloaded runtime SHA256 does not match pinned release metadata."
                }
            }
            Move-Poe2FileAtomically -Source $TempFile -Destination $OutFile | Out-Null
            return
        }
        catch {
            if ($Attempt -ge $Retries) {
                throw
            }
            Start-Sleep -Seconds ([Math]::Min(10, $Attempt * 2))
        }
        finally {
            if (Test-Path -LiteralPath $TempFile -PathType Leaf) {
                Remove-Item -LiteralPath $TempFile -Force -ErrorAction SilentlyContinue
            }
        }
    }
}

function Install-Poe2DotNetRuntimeArchive {
    param(
        [Parameter(Mandatory = $true)][string]$ArchivePath,
        [Parameter(Mandatory = $true)][string]$RuntimeDir
    )

    $ToolsDir = Split-Path -Parent $RuntimeDir
    New-Item -ItemType Directory -Force -Path $ToolsDir | Out-Null
    $StageDir = Join-Path $ToolsDir ([string]::Concat(".dotnet-new-", [Guid]::NewGuid().ToString("N")))
    $BackupDir = Join-Path $ToolsDir ([string]::Concat(".dotnet-backup-", [Guid]::NewGuid().ToString("N")))
    try {
        New-Item -ItemType Directory -Force -Path $StageDir | Out-Null
        Expand-Archive -LiteralPath $ArchivePath -DestinationPath $StageDir -Force
        $StagedDotnet = Join-Path $StageDir "dotnet.exe"
        if (-not (Test-DotNet8Runtime $StagedDotnet)) {
            throw "Extracted .NET runtime is not usable."
        }

        $OldMoved = $false
        try {
            if (Test-Path -LiteralPath $RuntimeDir -PathType Container) {
                [System.IO.Directory]::Move($RuntimeDir, $BackupDir)
                $OldMoved = $true
            }
            [System.IO.Directory]::Move($StageDir, $RuntimeDir)
        }
        catch {
            if ($OldMoved -and -not (Test-Path -LiteralPath $RuntimeDir) -and (Test-Path -LiteralPath $BackupDir -PathType Container)) {
                [System.IO.Directory]::Move($BackupDir, $RuntimeDir)
            }
            throw
        }
        if (Test-Path -LiteralPath $BackupDir -PathType Container) {
            Remove-Item -LiteralPath $BackupDir -Recurse -Force -ErrorAction SilentlyContinue
        }
        return (Join-Path $RuntimeDir "dotnet.exe")
    }
    finally {
        if (Test-Path -LiteralPath $StageDir -PathType Container) {
            Remove-Item -LiteralPath $StageDir -Recurse -Force -ErrorAction SilentlyContinue
        }
    }
}

function Install-LocalDotNet8Runtime {
    param([string]$RepoRoot)

    $RuntimeVersions = @("8.0.34", "8.0.33")
    $RuntimeSha512 = @{
        "8.0.34" = "d86d165a29dcdb71df23dd150a3fc5db6386fa55da5cb18c0c22889a0dab5071a3a2d852572e6cebfecf12b489870ac76243ae35665a746ed5b1011e7c68979d"
        "8.0.33" = "ceb56fa91c15aa7c465db8cd42ee4e978589c58885cd1f164f8fcde7231ea15c3cfc0bcddb2e6b452238b3687a3e2bcb3683349b8b92a7172e03154ed280be67"
    }
    $DownloadDir = Join-Path $RepoRoot "tools\downloads"
    $RuntimeDir = Join-Path $RepoRoot "tools\dotnet-runtime"

    New-Item -ItemType Directory -Force -Path $DownloadDir | Out-Null

    foreach ($RuntimeVersion in $RuntimeVersions) {
        $RuntimeFile = "dotnet-runtime-$RuntimeVersion-win-x64.zip"
        $ZipPath = Join-Path $DownloadDir $RuntimeFile
        $Sources = @(
            @{
                Name = "Microsoft CDN（国内网络可直连时使用）"
                Url = "https://dotnetcli.blob.core.windows.net/dotnet/Runtime/$RuntimeVersion/$RuntimeFile"
                TimeoutSeconds = 180
            },
            @{
                Name = "Microsoft 官方源"
                Url = "https://builds.dotnet.microsoft.com/dotnet/Runtime/$RuntimeVersion/$RuntimeFile"
                TimeoutSeconds = 180
            }
        )

        if (
            (Test-ZipHeader $ZipPath) -and
            (Get-FileHash -LiteralPath $ZipPath -Algorithm SHA512).Hash.Equals($RuntimeSha512[$RuntimeVersion], [System.StringComparison]::OrdinalIgnoreCase)
        ) {
            try {
                Write-Host "使用随发布包提供的 .NET $RuntimeVersion 离线修复包。" -ForegroundColor Cyan
                $LocalDotnet = Install-Poe2DotNetRuntimeArchive -ArchivePath $ZipPath -RuntimeDir $RuntimeDir
                Write-Host ".NET 8 runtime ready: $LocalDotnet" -ForegroundColor Green
                return $LocalDotnet
            }
            catch {
                Write-Warning "本地 .NET 修复包安装失败，将尝试网络备用源：$($_.Exception.Message)"
            }
        }

        foreach ($Source in $Sources) {
            try {
                Write-Host "Download .NET 8 runtime $RuntimeVersion`: $($Source.Name)"
                Invoke-DownloadWithRetry `
                    -Url $Source.Url `
                    -OutFile $ZipPath `
                    -ExpectedSha512 $RuntimeSha512[$RuntimeVersion] `
                    -Retries 2 `
                    -TimeoutSeconds ([int]$Source.TimeoutSeconds)

                $LocalDotnet = Install-Poe2DotNetRuntimeArchive -ArchivePath $ZipPath -RuntimeDir $RuntimeDir
                Write-Host ".NET 8 runtime ready: $LocalDotnet" -ForegroundColor Green
                return $LocalDotnet
            }
            catch {
                Write-Warning "$RuntimeVersion $($Source.Name) failed: $($_.Exception.Message)"
            }
        }
    }

    throw "Unable to prepare .NET 8 runtime. Please check your network and run again."
}

function Ensure-DotNet8Runtime {
    param([string]$RepoRoot)

    $Dotnet = Get-UsableDotNet8 -RepoRoot $RepoRoot
    if (-not [string]::IsNullOrWhiteSpace($Dotnet)) {
        return $Dotnet
    }

    if (Test-Poe2ReleaseMode) {
        Write-Host ""
        Write-Host "==> 内置 .NET 运行时不可用，正在自动修复" -ForegroundColor Cyan
        return Install-LocalDotNet8Runtime -RepoRoot $RepoRoot
    }

    Write-Host ""
    Write-Host "==> Prepare .NET 8 runtime" -ForegroundColor Cyan
    return Install-LocalDotNet8Runtime -RepoRoot $RepoRoot
}

function Invoke-DotNet8 {
    param(
        [Parameter(Mandatory = $true)][string]$Dotnet,
        [string[]]$ArgumentList = @(),
        [string]$WorkingDirectory = "",
        [AllowNull()][string]$InputText = $null,
        [switch]$Quiet
    )

    if ([string]::IsNullOrWhiteSpace($Dotnet) -or -not (Test-Path -LiteralPath $Dotnet -PathType Leaf)) {
        throw "Missing dotnet executable: $Dotnet"
    }

    $DotnetPath = (Resolve-Path -LiteralPath $Dotnet).Path
    $DotnetRoot = Split-Path -Parent $DotnetPath
    $OldDotnetRoot = $env:DOTNET_ROOT
    $OldDotnetMultilevelLookup = $env:DOTNET_MULTILEVEL_LOOKUP
    $OldErrorActionPreference = $ErrorActionPreference
    $PushedLocation = $false

    try {
        $env:DOTNET_ROOT = $DotnetRoot
        $env:DOTNET_MULTILEVEL_LOOKUP = "0"
        $ErrorActionPreference = "Continue"

        if (-not [string]::IsNullOrWhiteSpace($WorkingDirectory)) {
            Push-Location -LiteralPath (ConvertTo-Poe2LongPath -Path $WorkingDirectory)
            $PushedLocation = $true
        }

        if ($PSBoundParameters.ContainsKey("InputText")) {
            $Output = $InputText | & $DotnetPath @ArgumentList 2>&1
        }
        else {
            $Output = & $DotnetPath @ArgumentList 2>&1
        }
        $ExitCode = $LASTEXITCODE
    }
    finally {
        if ($PushedLocation) {
            Pop-Location
        }
        $env:DOTNET_ROOT = $OldDotnetRoot
        $env:DOTNET_MULTILEVEL_LOOKUP = $OldDotnetMultilevelLookup
        $ErrorActionPreference = $OldErrorActionPreference
    }

    $Lines = @($Output | ForEach-Object { [string]$_ })
    if (-not $Quiet) {
        foreach ($Line in $Lines) {
            Write-Host $Line
        }
    }

    return [pscustomobject]@{
        ExitCode = $ExitCode
        Lines    = $Lines
        Text     = ($Lines -join "`n")
    }
}

function Set-Poe2PythonEnvironment {
    $env:PYTHONIOENCODING = "utf-8"
    $env:PYTHONUTF8 = "1"
}

function Get-Poe2PythonElevationMessage {
    return 'Python 无法以普通权限启动。当前 python.exe 很可能被勾选了以管理员身份运行，或存在兼容性提权垫片。请取消该勾选，不要把整个物价补丁提权。补丁会以普通权限调用捆绑的 poe_python.exe。'
}

function Test-Poe2PythonElevationFailure {
    param(
        [string]$Text = "",
        $ExitCode = $null,
        $Exception = $null
    )

    if ($ExitCode -eq 740) {
        return $true
    }

    $ExceptionParts = @([string]$Exception)
    if ($null -ne $Exception -and $Exception.PSObject.Properties["InnerException"]) {
        $ExceptionParts += [string]$Exception.InnerException
    }
    $ExceptionText = ($ExceptionParts -join "`n")
    $ElevationPattern = "requires elevation|requested operation requires elevation|ERROR_ELEVATION_REQUIRED"
    if ($ExceptionText -match $ElevationPattern) {
        return $true
    }
    if ($ExceptionText -match '(?i)(?:error(?:\s*(?:code)?)?|nativeerrorcode|win32|hresult|exit(?:\s*code)?)\D{0,16}\b740\b') {
        return $true
    }
    return ($Text -match $ElevationPattern)
}

function Get-Poe2BundledPython {
    param([string]$PythonDir)

    if ([string]::IsNullOrWhiteSpace($PythonDir) -or -not (Test-Path -LiteralPath $PythonDir -PathType Container)) {
        return ""
    }
    $Stock = Join-Path $PythonDir "python.exe"
    $Preferred = Join-Path $PythonDir "poe_python.exe"
    if ((Test-Path -LiteralPath $Stock -PathType Leaf) -and -not (Test-Path -LiteralPath $Preferred -PathType Leaf)) {
        try {
            Copy-Item -LiteralPath $Stock -Destination $Preferred -Force
        }
        catch {
            Write-Warning "Unable to create poe_python.exe: $($_.Exception.Message)"
        }
    }
    if (Test-Path -LiteralPath $Preferred -PathType Leaf) {
        return $Preferred
    }
    if (Test-Path -LiteralPath $Stock -PathType Leaf) {
        return $Stock
    }
    return ""
}

# Per operation only. Never change the user's settings or the installed Python.
$script:Poe2CompatibilityMode = $false

function Test-Poe2PythonRuntimeFailure {
    param([long]$ExitCode, [string]$Text)

    if ($ExitCode -eq 0) { return $false }
    if ($ExitCode -in @(-1073741819, 3221225477)) { return $true }
    # A skipped optional worker can also print a traceback. Only recognize
    # specific fatal interpreter errors and terminal exceptions from the build.
    $Detail = $Text.TrimEnd()
    return (
        $Detail -cmatch '(?m)^Fatal Python error: _PyEval_EvalFrameDefault: Executing a cache\.' -or
        $Detail -cmatch "(?m)^TypeError: '(?:DictWriter|str_iterator)' object is not callable\z" -or
        $Detail -cmatch "(?m)^TypeError: 'cell' object is not iterable\z" -or
        $Detail -cmatch "AttributeError: 'str' object has no attribute 'price' and no __dict__ for setting new attributes\z" -or
        $Detail -cmatch '(?m)^subprocess\.CalledProcessError: .* returned non-zero exit status (?:3221225477|-1073741819)\.\z'
    )
}

function Invoke-Poe2Python {
    param(
        [Parameter(Mandatory = $true)][string]$Python,
        [string[]]$ArgumentList = @(),
        [switch]$Quiet,
        [switch]$RetryReadOnly
    )

    Set-Poe2PythonEnvironment
    $OldErrorActionPreference = $ErrorActionPreference
    $OldCompatLayer = $env:__COMPAT_LAYER
    $Lines = New-Object System.Collections.Generic.List[string]
    $ExitCode = 0
    try {
        $env:__COMPAT_LAYER = "RunAsInvoker"
        $ErrorActionPreference = "Continue"
        $InterpreterArgs = @("-X", "faulthandler")
        if ($script:Poe2CompatibilityMode) {
            # -B alone still reads stale .pyc files. Use a new, never-written
            # cache namespace so retries import the verified source files.
            $CachePrefix = Join-Path $env:TEMP ("poe2-pyc-" + [Guid]::NewGuid().ToString("N"))
            $InterpreterArgs += @("-B", "-X", "pycache_prefix=$CachePrefix")
        }
        & $Python @InterpreterArgs @ArgumentList 2>&1 | ForEach-Object {
            $Line = [string]$_
            $Lines.Add($Line)
            if (-not $Quiet) {
                Write-Host $Line
            }
        }
        $ExitCode = $LASTEXITCODE
    }
    catch {
        $Lines.Add([string]$_)
        if (Test-Poe2PythonElevationFailure -Text ($Lines -join "`n") -Exception $_.Exception) {
            throw (Get-Poe2PythonElevationMessage)
        }
        throw
    }
    finally {
        $ErrorActionPreference = $OldErrorActionPreference
        if ($null -eq $OldCompatLayer) {
            Remove-Item Env:__COMPAT_LAYER -ErrorAction SilentlyContinue
        }
        else {
            $env:__COMPAT_LAYER = $OldCompatLayer
        }
    }

    $LineArray = @($Lines.ToArray())
    $Text = ($LineArray -join "`n")
    if (Test-Poe2PythonElevationFailure -Text $Text -ExitCode $ExitCode) {
        throw (Get-Poe2PythonElevationMessage)
    }

    $RuntimeFailure = Test-Poe2PythonRuntimeFailure -ExitCode $ExitCode -Text $Text
    if ($RetryReadOnly -and $RuntimeFailure) {
        $script:Poe2CompatibilityMode = $true
        Write-Warning "只读检测进程异常退出（$ExitCode），正在用新进程重新检测一次。"
        $Retry = Invoke-Poe2Python -Python $Python -ArgumentList $ArgumentList -Quiet:$Quiet
        if ($Retry.RuntimeFailure) {
            $Retry.Text = "只读检测进程再次异常退出，请重启电脑后重试，仍失败请提供诊断包。`n" + $Retry.Text
        }
        return $Retry
    }
    return [pscustomobject]@{
        ExitCode = $ExitCode
        Lines    = $LineArray
        Text     = $Text
        RuntimeFailure = $RuntimeFailure
    }
}

function Invoke-Poe2TabletReferenceCleanup {
    param(
        [Parameter(Mandatory = $true)][string]$Python,
        [Parameter(Mandatory = $true)][string]$ScriptPath,
        [Parameter(Mandatory = $true)][string]$ZipPath,
        [string]$English = ""
    )

    # clean_zip writes in place. Run it on a disposable copy, even on the first
    # attempt, so a crash during interpreter shutdown cannot change the input.
    $Source = (Resolve-Path -LiteralPath $ZipPath -ErrorAction Stop).Path
    for ($Attempt = 1; $Attempt -le 2; $Attempt++) {
        $Copy = Join-Path (Split-Path -Parent $Source) (".refs-" + [Guid]::NewGuid().ToString("N") + ".zip")
        try {
            [IO.File]::Copy($Source, $Copy, $false)
            $CleanArgs = @($ScriptPath, $Copy)
            if ($English) { $CleanArgs += @("--english", $English) }
            $Result = Invoke-Poe2Python -Python $Python -ArgumentList $CleanArgs -Quiet
            if ($Result.ExitCode -eq 0) {
                Add-Type -AssemblyName System.IO.Compression.FileSystem
                $CrcByName = Get-Poe2ZipEntryCrc32Map -Path $Copy
                $Archive = [IO.Compression.ZipFile]::OpenRead($Copy)
                try {
                    if (-not $Archive.Entries.Count) { throw "清理后的还原包为空。" }
                    foreach ($Entry in $Archive.Entries) {
                        $Integrity = Get-Poe2ZipEntryStreamIntegrity -Entry $Entry
                        if ($Integrity.Crc32 -ne $CrcByName[$Entry.FullName] -or $Integrity.Length -ne $Entry.Length) {
                            throw "清理后的还原包校验失败：$($Entry.FullName)"
                        }
                    }
                }
                finally { $Archive.Dispose() }
                Move-Poe2FileAtomically -Source $Copy -Destination $Source | Out-Null
                return
            }
            if ($Result.RuntimeFailure -and $Attempt -eq 1) {
                $script:Poe2CompatibilityMode = $true
                Write-Warning "碑牌引用清理进程异常退出，正在从原始副本重试一次。"
                continue
            }
            throw "清理碑牌还原引用失败（退出码 $($Result.ExitCode)）：$($Result.Text)"
        }
        finally {
            if (Test-Path -LiteralPath $Copy -PathType Leaf) {
                Remove-Item -LiteralPath $Copy -Force -ErrorAction SilentlyContinue
            }
        }
    }
}

# Reset on script load. Avoid launching a second interpreter just to repeat
# the same import check before every inspection in one update.
$script:Poe2VerifiedInterpreters = @{}
function Test-Poe2PythonPackages {
    param([Parameter(Mandatory = $true)][string]$Python)

    $Executable = Get-Item -LiteralPath $Python -ErrorAction SilentlyContinue
    if ($Executable -and $script:Poe2VerifiedInterpreters[$Executable.FullName] -eq $Executable.LastWriteTimeUtc.Ticks) {
        return $true
    }
    $CheckCode = @"
import csv
import decimal
import html
import json
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request
import zipfile
"@

    # A transient crash in this import-only probe should not trigger a runtime reinstall.
    $Result = Invoke-Poe2Python -Python $Python -ArgumentList @("-c", $CheckCode) -Quiet -RetryReadOnly
    if ($Result.ExitCode -eq 0 -and $Executable) {
        $script:Poe2VerifiedInterpreters[$Executable.FullName] = $Executable.LastWriteTimeUtc.Ticks
    }
    return ($Result.ExitCode -eq 0)
}

function Install-LocalPythonRuntime {
    param([string]$RepoRoot)

    $PythonVersion = "3.13.17"
    $PythonZipName = "python-$PythonVersion-embed-amd64.zip"
    $PythonZipSha256 = "9e35319bffedab8b36ad44d8f377cb4f1733bcec257a0b6d04d94f01486ddb38"
    $DownloadDir = Join-Path $RepoRoot "tools\downloads"
    $PythonDir = Join-Path $RepoRoot "tools\python"
    $ZipPath = Join-Path $DownloadDir $PythonZipName

    New-Item -ItemType Directory -Force -Path $DownloadDir | Out-Null

    $Sources = @(
        @{
            Name = "华为云镜像"
            Url = "https://mirrors.huaweicloud.com/python/$PythonVersion/$PythonZipName"
            TimeoutSeconds = 90
        },
        @{
            Name = "阿里云镜像"
            Url = "https://mirrors.aliyun.com/python-release/windows/$PythonZipName"
            TimeoutSeconds = 90
        },
        @{
            Name = "南京大学镜像"
            Url = "https://mirrors.nju.edu.cn/python/$PythonVersion/$PythonZipName"
            TimeoutSeconds = 90
        },
        @{
            Name = "Python 官方备用源"
            Url = "https://www.python.org/ftp/python/$PythonVersion/$PythonZipName"
            TimeoutSeconds = 180
        }
    )

    foreach ($Source in $Sources) {
        $StageDir = ""
        try {
            Write-Host "Download Python runtime: $($Source.Name)"
            Invoke-DownloadWithRetry `
                -Url $Source.Url `
                -OutFile $ZipPath `
                -ExpectedSha256 $PythonZipSha256 `
                -Retries 2 `
                -TimeoutSeconds ([int]$Source.TimeoutSeconds)

            $ToolsDir = Split-Path -Parent $PythonDir
            $StageDir = Join-Path $ToolsDir ([string]::Concat(".python-new-", [Guid]::NewGuid().ToString("N")))
            $BackupDir = Join-Path $ToolsDir ([string]::Concat(".python-backup-", [Guid]::NewGuid().ToString("N")))
            New-Item -ItemType Directory -Force -Path $StageDir | Out-Null
            Expand-Archive -LiteralPath $ZipPath -DestinationPath $StageDir -Force
            Set-Content -LiteralPath (Join-Path $StageDir "python313._pth") -Encoding ASCII -Value @(
                "python313.zip",
                "."
            )

            $StagedPython = Join-Path $StageDir "python.exe"
            if (-not (Test-Poe2PythonPackages $StagedPython)) {
                throw "Extracted Python runtime is not usable."
            }
            $StagedAlias = Join-Path $StageDir "poe_python.exe"
            Copy-Item -LiteralPath $StagedPython -Destination $StagedAlias -Force
            $OldMoved = $false
            try {
                if (Test-Path -LiteralPath $PythonDir -PathType Container) {
                    [System.IO.Directory]::Move($PythonDir, $BackupDir)
                    $OldMoved = $true
                }
                [System.IO.Directory]::Move($StageDir, $PythonDir)
            }
            catch {
                if ($OldMoved -and -not (Test-Path -LiteralPath $PythonDir) -and (Test-Path -LiteralPath $BackupDir -PathType Container)) {
                    [System.IO.Directory]::Move($BackupDir, $PythonDir)
                }
                throw
            }
            finally {
                if (Test-Path -LiteralPath $StageDir -PathType Container) {
                    Remove-Item -LiteralPath $StageDir -Recurse -Force -ErrorAction SilentlyContinue
                }
            }
            if (Test-Path -LiteralPath $BackupDir -PathType Container) {
                Remove-Item -LiteralPath $BackupDir -Recurse -Force -ErrorAction SilentlyContinue
            }
            $LocalPython = Get-Poe2BundledPython -PythonDir $PythonDir
            if ([string]::IsNullOrWhiteSpace($LocalPython)) {
                throw "Extracted Python runtime is missing."
            }
            Write-Host "Python runtime ready: $LocalPython" -ForegroundColor Green
            return $LocalPython
        }
        catch {
            Write-Warning "$($Source.Name) failed: $($_.Exception.Message)"
        }
        finally {
            if (-not [string]::IsNullOrWhiteSpace($StageDir) -and (Test-Path -LiteralPath $StageDir -PathType Container)) {
                Remove-Item -LiteralPath $StageDir -Recurse -Force -ErrorAction SilentlyContinue
            }
        }
    }

    throw "Unable to prepare Python runtime. Please check your network and run again."
}

function Ensure-PythonRequests {
    param([string]$RepoRoot = "")

    Set-Poe2PythonEnvironment

    if (-not [string]::IsNullOrWhiteSpace($RepoRoot)) {
        $LocalPython = Get-Poe2BundledPython -PythonDir (Join-Path $RepoRoot "tools\python")
        if (-not [string]::IsNullOrWhiteSpace($LocalPython)) {
            if (Test-Poe2PythonPackages $LocalPython) {
                return $LocalPython
            }
        }
    }

    if (Test-Poe2ReleaseMode) {
        Write-Host ""
        Write-Host "==> 内置 Python 不可用，正在自动修复" -ForegroundColor Cyan
        return Install-LocalPythonRuntime -RepoRoot $RepoRoot
    }

    $PythonCommand = Get-Command python -ErrorAction SilentlyContinue
    if ($null -ne $PythonCommand) {
        $Python = $PythonCommand.Source
        if (Test-Poe2PythonPackages $Python) {
            return $Python
        }
    }

    Write-Host ""
    Write-Host "==> Prepare local Python runtime" -ForegroundColor Cyan
    return Install-LocalPythonRuntime -RepoRoot $RepoRoot
}
function ConvertTo-PoePatchBoolean {
    param($Value)

    if ($Value -is [bool]) { return [bool]$Value }
    if ($Value -is [string]) {
        return @("true", "1", "yes", "y", "current") -contains $Value.Trim().ToLowerInvariant()
    }
    if ($null -eq $Value) { return $false }
    return [bool]$Value
}

function Get-PoePatchLeagueCacheToken {
    param(
        [string]$ScoutLeague = "",
        [string]$PoeNinjaLeague = "",
        [string]$PoeCurrencySeason = ""
    )

    $Identity = "league-v2`n$ScoutLeague`n$PoeNinjaLeague`n$PoeCurrencySeason"
    $Digest = Get-Poe2TextSha256Hex -Text $Identity
    return $Digest.Substring(0, 24)
}

. (Join-Path $PSScriptRoot "poe_patch_leagues.ps1")

function Ensure-Poe2GgpkInstallerDependencies {
    param(
        [Parameter(Mandatory = $true)][string]$BundledInstallerDir,
        [string[]]$FallbackDirectories = @()
    )

    $RequiredFiles = @(
        "LibBundle3.dll",
        "LibBundledGGPK3.dll",
        "LibGGPK3.dll",
        "SystemExtensions.dll",
        "oo2core.dll",
        "vcruntime140.dll"
    )
    if (-not (Test-Path -LiteralPath $BundledInstallerDir -PathType Container)) {
        throw "GGPK 安装器目录不存在：$BundledInstallerDir"
    }

    $InstallerParent = Split-Path -Parent $BundledInstallerDir
    $Candidates = @($FallbackDirectories) + @(
        (Join-Path $InstallerParent "GGPKExtractor"),
        (Join-Path $InstallerParent "tools\GGPKExtractor")
    ) | Where-Object {
        -not [string]::IsNullOrWhiteSpace([string]$_) -and
        (Test-Path -LiteralPath $_ -PathType Container)
    } | Select-Object -Unique

    $Copied = New-Object System.Collections.Generic.List[string]
    foreach ($FileName in $RequiredFiles) {
        $Target = Join-Path $BundledInstallerDir $FileName
        if (Test-Path -LiteralPath $Target -PathType Leaf) {
            continue
        }
        $Source = $null
        foreach ($Candidate in $Candidates) {
            $CandidateFile = Join-Path $Candidate $FileName
            if (Test-Path -LiteralPath $CandidateFile -PathType Leaf) {
                $Source = $CandidateFile
                break
            }
        }
        if ($null -eq $Source) {
            continue
        }
        try {
            Copy-Item -LiteralPath $Source -Destination $Target -Force -ErrorAction Stop
            $Copied.Add($FileName)
        }
        catch {
            throw "无法修复 GGPK 安装器依赖 $FileName：$($_.Exception.Message)"
        }
    }

    $Missing = @($RequiredFiles | Where-Object {
        -not (Test-Path -LiteralPath (Join-Path $BundledInstallerDir $_) -PathType Leaf)
    })
    if ($Missing.Count -gt 0) {
        throw "GGPK 安装器缺少必要依赖：$($Missing -join ', ')。请重新解压完整发布包。"
    }
    return @($Copied.ToArray())
}

if ($null -eq (Get-Command Get-FileHash -ErrorAction SilentlyContinue)) {
    function Get-FileHash {
        [CmdletBinding()]
        param(
            [Parameter(Mandatory = $true, Position = 0)][string]$LiteralPath,
            [ValidateSet('SHA1','SHA256','SHA384','SHA512','MD5')][string]$Algorithm = 'SHA256'
        )
        $Resolved = [System.IO.Path]::GetFullPath($LiteralPath)
        $HashAlgorithm = [System.Security.Cryptography.HashAlgorithm]::Create($Algorithm)
        if ($null -eq $HashAlgorithm) { throw "不支持哈希算法：$Algorithm" }
        try {
            $Stream = [System.IO.File]::OpenRead($Resolved)
            try { $Hash = $HashAlgorithm.ComputeHash($Stream) } finally { $Stream.Dispose() }
        } finally { $HashAlgorithm.Dispose() }
        return [pscustomobject]@{ Algorithm = $Algorithm; Hash = ([BitConverter]::ToString($Hash) -replace '-', ''); Path = $Resolved }
    }
}
