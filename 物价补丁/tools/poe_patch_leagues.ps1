function New-PoePatchLeagueOption {
    param([string]$Value, [string]$Scout = "", [string]$Ninja = "", [string]$Season = "", [bool]$Current = $false)
    return [pscustomobject]@{
        Label = $Value; Value = $Value; ScoutLeague = $Scout; PoeNinjaLeague = $Ninja
        PoeCurrencySeason = $Season; IsCurrent = $Current; UseCurrentEndpoint = $false
        DiscoveryFallback = $false; DiscoveryMessage = ""; Order = 0; PriceDataStatus = "unknown"
    }
}

function Invoke-PoePatchLeagueRequest {
    param([string]$Url, [int]$TimeoutSeconds)
    try {
        [System.Net.ServicePointManager]::SecurityProtocol = [System.Net.ServicePointManager]::SecurityProtocol -bor [System.Net.SecurityProtocolType]::Tls12
    }
    catch {
    }
    for ($Attempt = 0; $Attempt -lt 2; $Attempt++) {
        try {
            # Preserve JSON [] as an array, distinct from null or an invalid response.
            return ,(Invoke-RestMethod -Uri $Url -Headers @{ "User-Agent" = "poe-price-patch" } `
                -TimeoutSec ([Math]::Max(2, [Math]::Min(10, $TimeoutSeconds))) -ErrorAction Stop)
        }
        catch { if ($Attempt -eq 1) { throw } }
    }
}

function Get-PoePatchChinaPriceDataStatus {
    param([string]$GameVersion, [object]$Option, [int]$TimeoutSeconds = 4)
    try {
        $Url = Get-PoePatchChinaSummaryUrl -GameVersion $GameVersion -Season $Option.PoeCurrencySeason -UseCurrentEndpoint $Option.IsCurrent
        $Response = Invoke-PoePatchLeagueRequest -Url $Url -TimeoutSeconds $TimeoutSeconds
        if ($Response -isnot [array]) { return "unknown" }
        $HasItems = $false
        # A newly published catalog can contain hundreds of named rows before
        # its first quotes. This is a picker hint, never a gate on live pricing.
        $Pending = $Option.IsCurrent
        foreach ($Category in $Response) {
            if ($null -eq $Category -or $Category.category_label -isnot [string] -or $Category.items -isnot [array]) { return "unknown" }
            if ($Category.items.Count -gt 0) { $HasItems = $true }
            if ($Pending) {
                foreach ($Item in $Category.items) {
                    if (-not $Item.item_name -or $Item.latest_datetime -or
                        $null -eq $Item.latest_buy1 -or $null -eq $Item.latest_sell1 -or
                        $Item.latest_buy1 -ne 0 -or $Item.latest_sell1 -ne 0 -or
                        $Item.buy_avg -or $Item.sell_avg -or $Item.prev_buy1 -or
                        $Item.buy_avg_yesterday -or $Item.sell_avg_yesterday -or
                        $Item.buy_avg_12h -or $Item.sell_avg_12h -or $Item.buy_avg_24h -or $Item.sell_avg_24h -or
                        $Item.e -or $Item.price_e -or $Item.exalted -or $Item.exalted_price) {
                        $Pending = $false
                        break
                    }
                }
            }
        }
        if ($HasItems -and $Pending) { return "pending" }
        if ($HasItems) { return "available" }
        return "empty"
    }
    catch { return "unknown" }
}

function Find-PoePatchReferenceLeague {
    param([string]$GameVersion, [string]$Season, [object[]]$International)
    $Key = ($Season -replace '[^a-zA-Z0-9]', '').ToLowerInvariant()
    if (-not $Key) { return }
    # Only known provider aliases can bridge different spellings. Regional
    # rollovers can be days apart, so "current" alone is not a match.
    if ($GameVersion -eq "poe1" -and $Key -eq "covensofumbra") { $Key = "covens" }
    if ($GameVersion -eq "poe2" -and $Season -eq "0.5.5") { $Key = "forbiddenrites" }
    $References = @($International | Where-Object {
        (($_.PoeNinjaLeague -replace '[^a-zA-Z0-9]', '') -eq $Key) -or
        (($_.ScoutLeague -replace '[^a-zA-Z0-9]', '') -eq $Key)
    })
    if ($References.Count -eq 1) { return $References[0] }
}

function Get-PoePatchOnlineLeagueOptions {
    param(
        [ValidateSet("poe1", "poe2")][string]$GameVersion, [switch]$China,
        [int]$TimeoutSeconds = 10, [switch]$SkipPriceProbe, [object[]]$International
    )
    if ($China) {
        # Updates already fetch the reference directory once before resolving
        # the local ID. The picker needs only Ninja names, never Scout prices.
        if (-not $PSBoundParameters.ContainsKey('International')) {
            try {
                $International = @(Get-PoePatchInternationalLeagueOptions -GameVersion $GameVersion -NinjaOnly -TimeoutSeconds ([Math]::Min(3, $TimeoutSeconds)))
            }
            catch { Write-Verbose "忍者网赛季目录暂不可用，显示国服赛季标识。" }
        }
        $Response = Invoke-PoePatchLeagueRequest -Url "https://poecurrency.top/api/season_list?version=$GameVersion" -TimeoutSeconds $TimeoutSeconds
        $Values = @($Response)
        if ($Values.Count -eq 0 -or $Values[0] -isnot [string] -or [string]::IsNullOrWhiteSpace($Values[0])) {
            throw "无法确认国服赛季目录首项。"
        }
        $Seen = @{}
        $Index = 0
        $ProbeClock = [Diagnostics.Stopwatch]::StartNew()
        foreach ($Value in $Values) {
            if ($Value -isnot [string] -or [string]::IsNullOrWhiteSpace($Value)) { continue }
            $Value = $Value.Trim()
            if ($Seen.ContainsKey($Value)) { continue }
            $Seen[$Value] = $true
            $Option = New-PoePatchLeagueOption -Value $Value -Season $Value -Current ($Index -eq 0)
            $Reference = Find-PoePatchReferenceLeague -GameVersion $GameVersion -Season $Value -International $International
            if ($Reference) { $Option.Label = $Reference.PoeNinjaLeague }
            $Option.Order = $Index++
            # Bound the extra work even when a provider adds many seasons or goes offline.
            # Keep all identities internally: an empty current season must not promote history.
            if (-not $SkipPriceProbe -and $ProbeClock.Elapsed.TotalSeconds -lt 20) {
                $Option.PriceDataStatus = Get-PoePatchChinaPriceDataStatus -GameVersion $GameVersion -Option $Option -TimeoutSeconds ([Math]::Min(4, $TimeoutSeconds))
            }
            $Option
        }
        return
    }

    Get-PoePatchInternationalLeagueOptions -GameVersion $GameVersion -TimeoutSeconds $TimeoutSeconds
}

function Get-PoePatchInternationalLeagueOptions {
    param([string]$GameVersion, [int]$TimeoutSeconds, [switch]$NinjaOnly)
    $Providers = if ($NinjaOnly) { @("ninja") } else { @("ninja", "scout") }
    $HistoricalOptions = @()
    foreach ($Provider in $Providers) {
        try {
            $Options = New-Object System.Collections.Generic.List[object]
            if ($Provider -eq "scout") {
                $Realm = if ($GameVersion -eq "poe1") { "pc" } else { "poe2" }
                $Response = Invoke-PoePatchLeagueRequest -Url "https://api.poe2scout.com/$Realm/Leagues" -TimeoutSeconds $TimeoutSeconds
                $Rows = @($Response)
                foreach ($Wrapper in @("data", "leagues", "items")) {
                    if ($null -ne $Response.PSObject.Properties[$Wrapper]) { $Rows = @($Response.$Wrapper); break }
                }
            }
            else {
                $Response = Invoke-PoePatchLeagueRequest -Url "https://poe.ninja/$GameVersion/api/data/index-state" -TimeoutSeconds $TimeoutSeconds
                if ($null -eq $Response.economyLeagues) { throw "Ninja 赛季目录格式无效。" }
                $Rows = @($Response.economyLeagues) + @($Response.oldEconomyLeagues)
            }
            $Seen = @{}
            $Index = 0
            $LatestFound = $false
            foreach ($Row in $Rows) {
                if ($null -eq $Row) { continue }
                $Value = if ($Provider -eq "scout") { [string]$Row.Value } else { [string]$Row.name }
                if (-not $Value) { $Value = [string]$Row.Name }
                $Value = $Value.Trim()
                $Scout = if ($Provider -eq "scout") { [string]$Row.ShortName } else { "" }
                if (-not $Scout -and $Provider -eq "scout") { $Scout = [string]$Row.Slug }
                if (-not $Value -or ($Provider -eq "scout" -and -not $Scout)) { continue }
                $Hardcore = $Row.PSObject.Properties["IsHardcore"]
                if ($null -eq $Hardcore) { $Hardcore = $Row.PSObject.Properties["hardcore"] }
                $IsHardcore = if ($null -ne $Hardcore) { ConvertTo-PoePatchBoolean $Hardcore.Value } else { $Value -match '^(HC |Hardcore)' -or $Scout -match '(hc|hardcore)$' }
                if ($IsHardcore -or $Value -match '(?i)\b(SSF|Ruthless)\b' -or $Seen.ContainsKey($Value)) { continue }
                $Seen[$Value] = $true
                $Eligible = -not $LatestFound -and $Value -ne "Standard" -and
                    -not (ConvertTo-PoePatchBoolean $Row.isPrivate) -and
                    ($GameVersion -ne "poe2" -or $Value -ne "Early Access")
                $Current = if ($Provider -eq "scout") {
                    # POE1's PC catalogue can keep the previous season marked
                    # current for weeks. Its explicit IDs remain selectable.
                    $GameVersion -ne "poe1" -and $Eligible -and (ConvertTo-PoePatchBoolean $Row.IsCurrent)
                } else {
                    $Eligible -and @($Response.economyLeagues | Where-Object { $_.name -eq $Value }).Count -gt 0
                }
                if ($Current) { $LatestFound = $true }
                $Option = New-PoePatchLeagueOption -Value $Value -Scout $Scout -Ninja $Value -Current $Current
                $Option.Order = $Index++
                $Options.Add($Option)
            }
            if ($Options.Count -eq 0) { throw "服务没有返回可用赛季。" }
            if (-not $LatestFound) {
                if ($HistoricalOptions.Count -eq 0) { $HistoricalOptions = @($Options.ToArray()) }
                continue
            }
            return @($Options | Sort-Object @{ Expression = { if ($_.IsCurrent) { 0 } else { 1 } } }, Order)
        }
        catch { $Failure = $_.Exception.Message }
    }
    if ($HistoricalOptions.Count -gt 0) { return $HistoricalOptions }
    throw "赛季目录暂不可用：$Failure"
}

function Get-PoePatchLeagueOptions {
    param(
        [Parameter(Mandatory = $true)][ValidateSet("poe1", "poe2")][string]$GameVersion,
        [switch]$China, [int]$TimeoutSeconds = 10, [switch]$ForceRefresh, [string]$CacheDirectory = ""
    )
    if (-not $CacheDirectory) {
        $Root = if ($env:POE2_PATCH_ROOT) { $env:POE2_PATCH_ROOT } else { Split-Path -Parent $PSScriptRoot }
        $CacheDirectory = Join-Path $Root "output\league_catalog"
    }
    $Scope = "$GameVersion-$(if ($China) { 'china' } else { 'international' })"
    $CachePath = Join-Path $CacheDirectory "$Scope.json"
    $Cached = @()
    $Age = [double]::PositiveInfinity
    try {
        $Saved = Get-Content -LiteralPath $CachePath -Raw -Encoding UTF8 -ErrorAction Stop | ConvertFrom-Json
        if ($Saved.Version -eq 1 -and $Saved.Scope -eq $Scope) {
            $Age = ([DateTime]::UtcNow - [DateTime]::Parse($Saved.SavedAt).ToUniversalTime()).TotalSeconds
            if ($Age -ge 0 -and $Age -le 7 * 86400) {
                $Cached = @($Saved.Options | ForEach-Object {
                    if ($_.Value -isnot [string] -or -not $_.Value -or $_.IsCurrent -isnot [bool]) { return }
                    if ($_.ScoutLeague -isnot [string] -or $_.PoeNinjaLeague -isnot [string] -or $_.PoeCurrencySeason -isnot [string]) { return }
                    if ($(if ($China) { $_.PoeCurrencySeason -ne $_.Value } else { $_.PoeNinjaLeague -ne $_.Value })) { return }
                    $Option = New-PoePatchLeagueOption -Value $_.Value -Scout $_.ScoutLeague -Ninja $_.PoeNinjaLeague -Season $_.PoeCurrencySeason -Current $_.IsCurrent
                    if ($_.Label -is [string] -and $_.Label) { $Option.Label = $_.Label }
                    if ($_.PriceDataStatus -in @("available", "pending", "empty", "unknown")) { $Option.PriceDataStatus = $_.PriceDataStatus }
                    $Option
                })
                # A partially damaged list cannot identify the first/current season safely.
                if ($Cached.Count -ne @($Saved.Options).Count) { $Cached = @() }
            }
        }
    }
    catch { $Cached = @() }
    if (-not $ForceRefresh -and $Cached.Count -gt 0 -and $Age -lt 300) { return $Cached }
    try {
        $Options = @(Get-PoePatchOnlineLeagueOptions -GameVersion $GameVersion -China:$China -TimeoutSeconds $TimeoutSeconds)
        if ($Options.Count -eq 0) { throw "服务返回空赛季目录。" }
        $LatestLabeled = $false
        foreach ($Option in $Options) {
            if ($Option.IsCurrent -and -not $LatestLabeled) {
                $Option.Label = "$($Option.Label)（最新）"
                $LatestLabeled = $true
            }
            # Only reuse a provider ID for an exact same-league match.
            if (-not $China -and -not $Option.ScoutLeague) {
                $Previous = @($Cached | Where-Object { $_.Value -eq $Option.Value })
                if ($Previous.Count -eq 1) { $Option.ScoutLeague = [string]$Previous[0].ScoutLeague }
            }
        }
        try {
            New-Item -ItemType Directory -Path $CacheDirectory -Force -ErrorAction Stop | Out-Null
            $Temporary = "$CachePath.$([Guid]::NewGuid().ToString('N')).tmp"
            $Content = @{ Version = 1; Scope = $Scope; SavedAt = [DateTime]::UtcNow.ToString('o'); Options = $Options } | ConvertTo-Json -Depth 8
            [IO.File]::WriteAllText($Temporary, $Content, (New-Object Text.UTF8Encoding($false)))
            Move-Poe2FileAtomically -Source $Temporary -Destination $CachePath | Out-Null
        }
        catch { Write-Verbose "无法缓存赛季目录：$($_.Exception.Message)" }
        return $Options
    }
    catch {
        if ($Cached.Count -eq 0) { throw }
        foreach ($Option in $Cached) {
            $Option.DiscoveryFallback = $true
            $Option.PriceDataStatus = "unknown"
            $Option.DiscoveryMessage = "赛季列表刷新失败，已使用上次获取的赛季。"
        }
        return $Cached
    }
}

function Get-PoePatchChinaSummaryUrl {
    param([ValidateSet("poe1", "poe2")][string]$GameVersion, [string]$Season, [bool]$UseCurrentEndpoint)
    $Version = if ($GameVersion -eq "poe1") { "1" } else { "2" }
    $Url = "https://poecurrency.top/api/summary?version=$Version"
    if (-not $UseCurrentEndpoint) {
        if (-not $Season) { throw "历史赛季标识不能为空。" }
        $Url += "&season=$([Uri]::EscapeDataString($Season))"
    }
    return $Url
}

function Resolve-PoePatchLeagueSelection {
    param(
        [Parameter(Mandatory = $true)][ValidateSet("poe1", "poe2")][string]$GameVersion,
        [string]$League = "", [string]$PoeNinjaLeague = "", [string]$PoeCurrencySeason = "",
        [ValidateSet("", "auto", "fixed")][string]$LeagueMode = "", [bool]$LeagueIsCurrent = $false,
        [switch]$China, [int]$TimeoutSeconds = 10, [string]$CacheDirectory = ""
    )
    if (-not $LeagueMode) { $LeagueMode = if ($League -or $PoeNinjaLeague -or $PoeCurrencySeason) { "fixed" } else { "auto" } }
    if (-not $China -and $LeagueMode -eq "fixed") {
        if ($GameVersion -eq "poe1") {
            if (-not $PoeNinjaLeague) { $PoeNinjaLeague = $League }
            $League = ""
        }
        if (-not $League -and -not $PoeNinjaLeague) { throw "请选择价格赛季。" }
        $Value = if ($PoeNinjaLeague) { $PoeNinjaLeague } else { $League }
        return New-PoePatchLeagueOption -Value $Value -Scout $League -Ninja $PoeNinjaLeague -Current $LeagueIsCurrent
    }
    $Arguments = @{ GameVersion = $GameVersion; TimeoutSeconds = $TimeoutSeconds; CacheDirectory = $CacheDirectory }
    # The cached list is useful in the picker, but cannot confirm a rollover.
    # A pinned CN season also needs a fresh identity before omitting &season.
    $Arguments.ForceRefresh = $true
    try { $International = @(Get-PoePatchLeagueOptions @Arguments) }
    catch {
        if (-not $China) { throw }
        Write-Verbose "国际服参考赛季暂不可用：$($_.Exception.Message)"
        $International = @()
    }
    if (-not $China) {
        $Current = @($International | Where-Object { $_.IsCurrent -and -not $_.DiscoveryFallback })
        if ($Current.Count -eq 0) {
            if ($GameVersion -eq "poe1") { throw "无法确认 POE1 当前赛季，请稍后重试或手动选择赛季。现有补丁保持不变。" }
            throw "当前赛季尚未公布，请稍后重试；现有补丁保持不变。"
        }
        return $Current[0]
    }

    # Do not probe historical summaries or overwrite the picker's price statuses.
    try {
        $Options = @(Get-PoePatchOnlineLeagueOptions -GameVersion $GameVersion -China -SkipPriceProbe -TimeoutSeconds $TimeoutSeconds -International $International)
    }
    catch { $Options = @() }
    if ($LeagueMode -eq "auto") {
        # An unidentified live CN season must never be cached under an old season's name.
        $Selected = if ($Options.Count -gt 0 -and $Options[0].IsCurrent -and -not $Options[0].DiscoveryFallback) { $Options[0] } else {
            New-PoePatchLeagueOption -Value "" -Current $true
        }
        $Selected.UseCurrentEndpoint = $true
    }
    else {
        $Season = if ($PoeCurrencySeason) { $PoeCurrencySeason } else { $League }
        if (-not $Season) { throw "请选择国服价格赛季。" }
        $Matches = @($Options | Where-Object { $_.PoeCurrencySeason -eq $Season })
        $Selected = if ($Matches.Count -eq 1) { $Matches[0] } else { New-PoePatchLeagueOption -Value $Season -Season $Season }
        $Selected.UseCurrentEndpoint = $Selected.IsCurrent -and -not $Selected.DiscoveryFallback
    }
    $Selected.ScoutLeague = ""
    $Selected.PoeNinjaLeague = ""
    if ($Selected.PoeCurrencySeason) {
        if ($Selected.UseCurrentEndpoint) {
            $International = @($International | Where-Object { -not $_.DiscoveryFallback })
        }
        $Reference = Find-PoePatchReferenceLeague -GameVersion $GameVersion -Season $Selected.PoeCurrencySeason -International $International
        if ($Reference) {
            $Selected.ScoutLeague = [string]$Reference.ScoutLeague
            $Selected.PoeNinjaLeague = [string]$Reference.PoeNinjaLeague
        }
    }
    return $Selected
}
