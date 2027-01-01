param(
    [string]$Poe2Dir = "",
    [switch]$SkipExtract,
    [switch]$NoOpenTool,
    [switch]$NoInstall,
    [switch]$SkipGameDirectoryMutex,
    [switch]$NoPoe2dbFallback,
    [switch]$IslandRumourHints,
    [bool]$TabletPrices = $true,
    [bool]$TabletAffixPrices = $true,
    [ValidateSet("", "all", "currency", "uniques", "none")]
    [string]$PatchScope = "",
    [ValidatePattern('\A(?:|(?:auto|[0-9a-fA-F]{6})(?:,(?:auto|[0-9a-fA-F]{6})){4})\z')]
    [string]$PricePalette = "",
    [string]$League = "",
    [string]$PoeNinjaLeague = "",
    [string]$PoeCurrencySeason = "",
    [ValidateSet("", "auto", "fixed")][string]$LeagueMode = "",
    [string]$PoeNinjaUniqueArmoursUrl = "https://poe.ninja/poe2/economy/forbiddenrites/unique-armours",
    [bool]$LeagueIsCurrent = $true,
    [bool]$PriceColors = $true,
    [bool]$TabletAffixColors = $true
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8

. (Join-Path $PSScriptRoot "poe2_patch_common.ps1")

$CodeToolsRoot = ConvertTo-Poe2LongPath -Path $PSScriptRoot
if ([string]::IsNullOrWhiteSpace($env:POE2_PATCH_ROOT)) {
    $RepoRoot = ConvertTo-Poe2LongPath -Path (Resolve-Path -LiteralPath (Join-Path $CodeToolsRoot "..")).Path
}
else {
    $RepoRoot = ConvertTo-Poe2LongPath -Path (Resolve-Path -LiteralPath $env:POE2_PATCH_ROOT).Path
}
$PublicToolsRoot = Join-Path $RepoRoot "tools"
Set-Location -LiteralPath $RepoRoot
$script:PatchScopeDialogSelection = $null
$script:PatchVersion = "v1.2.7"
$script:PatchWindowTitle = "POE2 Price Patch $script:PatchVersion"
$Poe2DirWasExplicit = -not [string]::IsNullOrWhiteSpace($Poe2Dir)
$PreferredPoe2Dir = Split-Path -Parent $RepoRoot

function Write-Step {
    param([string]$Text)
    Write-Host ""
    Write-Host "==> $Text" -ForegroundColor Cyan
}

function New-Utf16Text {
    param([Parameter(Mandatory = $true)][int[]]$CodePoints)
    return [string]::Concat(($CodePoints | ForEach-Object { [char]$_ }))
}

function Get-PatchScopeDisplayName {
    param([string]$Scope)

    switch ($Scope) {
        "currency" { return (New-Utf16Text @(0x53EA, 0x6253, 0x901A, 0x8D27, 0x8865, 0x4E01)) }
        "uniques" { return (New-Utf16Text @(0x53EA, 0x6253, 0x4F20, 0x5947, 0x88C5, 0x5907, 0x8865, 0x4E01)) }
        "none" { return (New-Utf16Text @(0x4EC5, 0x5C9B, 0x5C7F, 0x4F20, 0x8A00, 0x8865, 0x4E01)) }
        default { return (New-Utf16Text @(0x901A, 0x8D27, 0x0020, 0x002B, 0x0020, 0x4F20, 0x5947, 0x88C5, 0x5907)) }
    }
}

function Show-PatchScopeDialog {
    param(
        [string]$InitialPoe2Dir = "",
        [string]$PreferredPoe2Dir = ""
    )

    Add-Type -AssemblyName System.Windows.Forms
    Add-Type -AssemblyName System.Drawing

    $Form = New-Object System.Windows.Forms.Form
    $Form.Text = $script:PatchWindowTitle
    $Form.StartPosition = "CenterScreen"
    $Form.FormBorderStyle = "FixedDialog"
    $Form.MaximizeBox = $false
    $Form.MinimizeBox = $false
    $Form.TopMost = $true
    $Form.Font = New-Object System.Drawing.Font("Microsoft YaHei UI", 9)
    $Form.AutoScaleMode = [System.Windows.Forms.AutoScaleMode]::None
    $Form.ClientSize = New-Object System.Drawing.Size(610, 480)

    $Title = New-Object System.Windows.Forms.Label
    $Title.Text = (New-Utf16Text @(0x9009, 0x62E9, 0x672C, 0x6B21, 0x8981, 0x5199, 0x5165, 0x7684, 0x8865, 0x4E01, 0x5185, 0x5BB9))
    $Title.AutoSize = $true
    $Title.Location = New-Object System.Drawing.Point(24, 22)
    $Title.Font = New-Object System.Drawing.Font($Form.Font.FontFamily, 11, [System.Drawing.FontStyle]::Bold)
    $Form.Controls.Add($Title)

    $PathGroup = New-Object System.Windows.Forms.GroupBox
    $PathGroup.Text = "游戏文件夹"
    $PathGroup.Location = New-Object System.Drawing.Point(24, 50)
    $PathGroup.Size = New-Object System.Drawing.Size(572, 142)
    $Form.Controls.Add($PathGroup)

    $AutoPathRadio = New-Object System.Windows.Forms.RadioButton
    $AutoPathRadio.Text = "自动识别游戏文件夹（推荐）"
    $AutoPathRadio.Location = New-Object System.Drawing.Point(18, 24)
    $AutoPathRadio.AutoSize = $true
    $PathGroup.Controls.Add($AutoPathRadio)

    $ManualPathRadio = New-Object System.Windows.Forms.RadioButton
    $ManualPathRadio.Text = "手动选择游戏文件夹"
    $ManualPathRadio.Location = New-Object System.Drawing.Point(18, 50)
    $ManualPathRadio.AutoSize = $true
    $PathGroup.Controls.Add($ManualPathRadio)

    $PathTextBox = New-Object System.Windows.Forms.TextBox
    $PathTextBox.Location = New-Object System.Drawing.Point(18, 78)
    $PathTextBox.Size = New-Object System.Drawing.Size(426, 24)
    $PathTextBox.Text = $InitialPoe2Dir
    $PathGroup.Controls.Add($PathTextBox)

    $BrowseButton = New-Object System.Windows.Forms.Button
    $BrowseButton.Text = "浏览..."
    $BrowseButton.Location = New-Object System.Drawing.Point(456, 76)
    $BrowseButton.Size = New-Object System.Drawing.Size(96, 28)
    $PathGroup.Controls.Add($BrowseButton)

    $PathStatus = New-Object System.Windows.Forms.Label
    $PathStatus.Location = New-Object System.Drawing.Point(18, 112)
    $PathStatus.Size = New-Object System.Drawing.Size(534, 20)
    $PathStatus.AutoEllipsis = $true
    $PathGroup.Controls.Add($PathStatus)

    $SetPathStatus = {
        param([string]$Text, [bool]$IsError)
        $PathStatus.Text = $Text
        $PathStatus.ForeColor = if ($IsError) { [System.Drawing.Color]::Firebrick } else { [System.Drawing.Color]::DarkGreen }
    }

    $RefreshAutoPath = {
        try {
            $DetectedPath = Resolve-Poe2GameDirectorySelection -Mode "auto" -PreferredRoot $PreferredPoe2Dir
            $AutoPathRadio.Tag = $DetectedPath
            $PathTextBox.Text = $DetectedPath
            $DetectedInstall = Get-Poe2InstallInfo -Poe2Dir $DetectedPath
            & $SetPathStatus "已自动识别：$($DetectedInstall.DisplayName)" $false
        }
        catch {
            $AutoPathRadio.Tag = $null
            $PathTextBox.Text = ""
            & $SetPathStatus $_.Exception.Message $true
        }
    }

    $RefreshManualPath = {
        $ResolvedPath = ConvertTo-Poe2GameDirectoryPath -Path $PathTextBox.Text
        if ([string]::IsNullOrWhiteSpace($ResolvedPath)) {
            & $SetPathStatus "请选择包含 Content.ggpk 或 Bundles2\_.index.bin 的游戏根目录。" $true
        }
        else {
            $DetectedInstall = Get-Poe2InstallInfo -Poe2Dir $ResolvedPath
            & $SetPathStatus "有效游戏目录：$($DetectedInstall.DisplayName)" $false
        }
    }

    $RefreshPathMode = {
        $IsManual = [bool]$ManualPathRadio.Checked
        $PathTextBox.Enabled = $IsManual
        $BrowseButton.Enabled = $IsManual
        if ($IsManual) {
            & $RefreshManualPath
        }
        else {
            & $RefreshAutoPath
        }
    }

    $AutoPathRadio.Add_CheckedChanged({
            if ($AutoPathRadio.Checked) {
                & $RefreshPathMode
            }
        })
    $ManualPathRadio.Add_CheckedChanged({
            if ($ManualPathRadio.Checked) {
                & $RefreshPathMode
            }
        })
    $PathTextBox.Add_TextChanged({
            if ($ManualPathRadio.Checked) {
                & $RefreshManualPath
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
            elseif (Test-Path -LiteralPath $PreferredPoe2Dir -PathType Container) {
                $FolderDialog.SelectedPath = $PreferredPoe2Dir
            }
            try {
                if ($FolderDialog.ShowDialog($Form) -eq [System.Windows.Forms.DialogResult]::OK) {
                    $ManualPathRadio.Checked = $true
                    $PathTextBox.Text = $FolderDialog.SelectedPath
                }
            }
            finally {
                $FolderDialog.Dispose()
            }
        })

    if ($Poe2DirWasExplicit) {
        $ManualPathRadio.Checked = $true
    }
    else {
        $AutoPathRadio.Checked = $true
    }

    $Group = New-Object System.Windows.Forms.GroupBox
    $Group.Text = (New-Utf16Text @(0x8865, 0x4E01, 0x5185, 0x5BB9))
    $Group.Location = New-Object System.Drawing.Point(24, 204)
    $Group.Size = New-Object System.Drawing.Size(572, 132)
    $Form.Controls.Add($Group)

    $CurrencyCheck = New-Object System.Windows.Forms.CheckBox
    $CurrencyCheck.Text = (New-Utf16Text @(0x901A, 0x8D27, 0x4EF7, 0x683C, 0x8865, 0x4E01))
    $CurrencyCheck.Tag = "currency-price"
    $CurrencyCheck.Checked = $true
    $CurrencyCheck.Location = New-Object System.Drawing.Point(22, 30)
    $CurrencyCheck.AutoSize = $true
    $Group.Controls.Add($CurrencyCheck)

    $UniqueCheck = New-Object System.Windows.Forms.CheckBox
    $UniqueCheck.Text = (New-Utf16Text @(0x4F20, 0x5947, 0x88C5, 0x5907, 0x4EF7, 0x683C, 0x8865, 0x4E01))
    $UniqueCheck.Tag = "unique-price"
    $UniqueCheck.Checked = $true
    $UniqueCheck.Location = New-Object System.Drawing.Point(22, 62)
    $UniqueCheck.AutoSize = $true
    $Group.Controls.Add($UniqueCheck)

    $IslandRumourCheck = New-Object System.Windows.Forms.CheckBox
    $IslandRumourCheck.Text = (New-Utf16Text @(0x5C9B, 0x5C7F, 0x4F20, 0x8A00, 0x8865, 0x4E01))
    $IslandRumourCheck.Tag = "island-rumour-hints"
    $IslandRumourCheck.Checked = $true
    $IslandRumourCheck.Location = New-Object System.Drawing.Point(22, 94)
    $IslandRumourCheck.AutoSize = $true
    $Group.Controls.Add($IslandRumourCheck)

    $OpenLink = {
        param($Sender, $EventArgs)

        $Url = [string]$Sender.Tag
        try {
            Start-Process -FilePath $Url
        }
        catch {
            [System.Windows.Forms.Clipboard]::SetText($Url)
            [System.Windows.Forms.MessageBox]::Show(
                "无法打开链接，已复制到剪贴板：`n$Url",
                "更新地址"
            ) | Out-Null
        }
    }

    $LinksGroup = New-Object System.Windows.Forms.GroupBox
    $LinksGroup.Text = "更新地址"
    $LinksGroup.Location = New-Object System.Drawing.Point(24, 348)
    $LinksGroup.Size = New-Object System.Drawing.Size(572, 72)
    $Form.Controls.Add($LinksGroup)

    $GitHubCaption = New-Object System.Windows.Forms.Label
    $GitHubCaption.Text = "GitHub:"
    $GitHubCaption.Location = New-Object System.Drawing.Point(18, 29)
    $GitHubCaption.AutoSize = $true
    $LinksGroup.Controls.Add($GitHubCaption)

    $GitHubLink = New-Object System.Windows.Forms.LinkLabel
    $GitHubLink.Text = "weixiao030/poe2_price"
    $GitHubLink.Tag = "https://github.com/weixiao030/poe2_price"
    $GitHubLink.Location = New-Object System.Drawing.Point(86, 26)
    $GitHubLink.AutoSize = $true
    $GitHubLink.Add_LinkClicked($OpenLink)
    $LinksGroup.Controls.Add($GitHubLink)

    $CaimoguCaption = New-Object System.Windows.Forms.Label
    $CaimoguCaption.Text = (New-Utf16Text @(0x8E29, 0x8611, 0x83C7, 0x003A))
    $CaimoguCaption.Location = New-Object System.Drawing.Point(18, 53)
    $CaimoguCaption.AutoSize = $true
    $LinksGroup.Controls.Add($CaimoguCaption)

    $CaimoguLink = New-Object System.Windows.Forms.LinkLabel
    $CaimoguLink.Text = "caimogu.cc/post/2403703.html"
    $CaimoguLink.Tag = "https://www.caimogu.cc/post/2403703.html"
    $CaimoguLink.Location = New-Object System.Drawing.Point(86, 50)
    $CaimoguLink.AutoSize = $true
    $CaimoguLink.Add_LinkClicked($OpenLink)
    $LinksGroup.Controls.Add($CaimoguLink)

    $OkButton = New-Object System.Windows.Forms.Button
    $OkButton.Text = (New-Utf16Text @(0x5F00, 0x59CB, 0x66F4, 0x65B0))
    $OkButton.Location = New-Object System.Drawing.Point(390, 432)
    $OkButton.Size = New-Object System.Drawing.Size(96, 32)
    $Form.AcceptButton = $OkButton
    $Form.Controls.Add($OkButton)

    $CancelButton = New-Object System.Windows.Forms.Button
    $CancelButton.Text = (New-Utf16Text @(0x53D6, 0x6D88))
    $CancelButton.Location = New-Object System.Drawing.Point(500, 432)
    $CancelButton.Size = New-Object System.Drawing.Size(96, 32)
    $CancelButton.DialogResult = [System.Windows.Forms.DialogResult]::Cancel
    $Form.CancelButton = $CancelButton
    $Form.Controls.Add($CancelButton)

    $OkButton.Add_Click({
            $PathMode = if ($ManualPathRadio.Checked) { "manual" } else { "auto" }
            try {
                $SelectedPoe2Dir = Resolve-Poe2GameDirectorySelection `
                    -Mode $PathMode `
                    -ManualPath $PathTextBox.Text `
                    -PreferredRoot $PreferredPoe2Dir
            }
            catch {
                [System.Windows.Forms.MessageBox]::Show(
                    $_.Exception.Message,
                    $script:PatchWindowTitle,
                    [System.Windows.Forms.MessageBoxButtons]::OK,
                    [System.Windows.Forms.MessageBoxIcon]::Warning
                ) | Out-Null
                return
            }
            if (-not ($CurrencyCheck.Checked -or $UniqueCheck.Checked -or $IslandRumourCheck.Checked)) {
                [System.Windows.Forms.MessageBox]::Show(
                    (New-Utf16Text @(0x8BF7, 0x81F3, 0x5C11, 0x9009, 0x62E9, 0x4E00, 0x4E2A, 0x8865, 0x4E01, 0x5185, 0x5BB9)),
                    $script:PatchWindowTitle
                ) | Out-Null
                return
            }
            $Form.Tag = [pscustomobject]@{
                Poe2Dir = $SelectedPoe2Dir
                PathMode = $PathMode
            }
            $Form.DialogResult = [System.Windows.Forms.DialogResult]::OK
            $Form.Close()
        })

    $Result = $Form.ShowDialog()
    if ($Result -ne [System.Windows.Forms.DialogResult]::OK) {
        throw "Patch scope selection was cancelled."
    }
    if ($null -eq $Form.Tag -or [string]::IsNullOrWhiteSpace([string]$Form.Tag.Poe2Dir)) {
        throw "No POE2 game directory was selected."
    }

    if ($CurrencyCheck.Checked -and $UniqueCheck.Checked) {
        $Scope = "all"
    }
    elseif ($CurrencyCheck.Checked) {
        $Scope = "currency"
    }
    elseif ($UniqueCheck.Checked) {
        $Scope = "uniques"
    }
    else {
        $Scope = "none"
    }
    return [pscustomobject]@{
        Scope              = $Scope
        CurrencyPrices     = [bool]$CurrencyCheck.Checked
        UniquePrices       = [bool]$UniqueCheck.Checked
        IslandRumourHints  = [bool]$IslandRumourCheck.Checked
        Poe2Dir            = [string]$Form.Tag.Poe2Dir
        PathMode           = [string]$Form.Tag.PathMode
    }
}

function Resolve-PatchScope {
    param(
        [string]$Requested,
        [string]$InitialPoe2Dir = "",
        [string]$PreferredPoe2Dir = ""
    )

    $Allowed = @("all", "currency", "uniques", "none")
    $Scope = $Requested
    if ([string]::IsNullOrWhiteSpace($Scope) -and -not [string]::IsNullOrWhiteSpace($env:POE2_PATCH_SCOPE)) {
        $Scope = $env:POE2_PATCH_SCOPE.Trim().ToLowerInvariant()
    }
    if (-not [string]::IsNullOrWhiteSpace($Scope)) {
        $Scope = $Scope.Trim().ToLowerInvariant()
        if ($Scope -notin $Allowed) {
            throw "Invalid POE2_PATCH_SCOPE '$Scope'. Use all, currency or uniques."
        }
        return $Scope
    }
    if (Test-Poe2ReleaseMode) {
        try {
            $Selection = Show-PatchScopeDialog `
                -InitialPoe2Dir $InitialPoe2Dir `
                -PreferredPoe2Dir $PreferredPoe2Dir
            $script:PatchScopeDialogSelection = $Selection
            return [string]$Selection.Scope
        }
        catch {
            if ($_.Exception.Message -eq "Patch scope selection was cancelled.") {
                throw
            }
            Write-Warning "Patch scope dialog failed; falling back to all: $($_.Exception.Message)"
        }
    }
    return "all"
}

function Resolve-IslandRumourHints {
    param([switch]$Requested)

    if ($Requested.IsPresent) {
        return $true
    }
    if (-not [string]::IsNullOrWhiteSpace($env:POE2_PATCH_ISLAND_RUMOUR_HINTS)) {
        $Value = $env:POE2_PATCH_ISLAND_RUMOUR_HINTS.Trim().ToLowerInvariant()
        if ($Value -in @("1", "true", "yes", "on")) {
            return $true
        }
        if ($Value -in @("0", "false", "no", "off")) {
            return $false
        }
        throw "Invalid POE2_PATCH_ISLAND_RUMOUR_HINTS '$($env:POE2_PATCH_ISLAND_RUMOUR_HINTS)'. Use 1 or 0."
    }
    if ($null -ne $script:PatchScopeDialogSelection) {
        return [bool]$script:PatchScopeDialogSelection.IslandRumourHints
    }
    return $false
}

function Get-DisplayLanguageName {
    param([string]$Name)

    switch ($Name) {
        "English" { return "英文" }
        "Traditional Chinese" { return "繁体中文" }
        "Simplified Chinese" { return "简体中文" }
        "Japanese" { return "日文" }
        "Korean" { return "韩文" }
        "Russian" { return "俄文" }
        "French" { return "法文" }
        "German" { return "德文" }
        "Spanish" { return "西班牙文" }
        "Portuguese" { return "葡萄牙文" }
        "Thai" { return "泰文" }
        default {
            if ([string]::IsNullOrWhiteSpace($Name)) {
                return "未知语言"
            }
            return $Name
        }
    }
}

function Get-FriendlyFileName {
    param([string]$Name)

    switch -Regex ($Name) {
        "^English BaseItemTypes$" { return "英文 BaseItemTypes.datc64" }
        "^(.+) BaseItemTypes$" { return "$(Get-DisplayLanguageName $Matches[1]) BaseItemTypes.datc64" }
        "^English Words$" { return "英文 Words.datc64" }
        "^(.+) Words$" { return "$(Get-DisplayLanguageName $Matches[1]) Words.datc64" }
        "^(.+) EndgameMaps$" { return "$(Get-DisplayLanguageName $Matches[1]) EndgameMaps.datc64" }
        "^EndgameMaps$" { return "EndgameMaps.datc64" }
        "^UniqueGoldPrices$" { return "UniqueGoldPrices.datc64" }
        "^data_balance_(.+)_baseitemtypes\.datc64$" { return "$(Get-DisplayLanguageName $Matches[1]) BaseItemTypes.datc64" }
        "BaseItemTypes" {
            if ($Name -match '\.datc64$') { return $Name }
            return "$Name.datc64"
        }
        "^Content\.ggpk$" { return "游戏数据文件 Content.ggpk" }
        "^GGPKExtractor$" { return "GGPK 提取工具" }
        "^vcruntime140\.dll$" { return "VC++ 运行库 vcruntime140.dll" }
        "^vcruntime140_1\.dll$" { return "VC++ 运行库 vcruntime140_1.dll" }
        "^PatchBundledGGPK3\.dll$" { return "GGPK 安装工具 PatchBundledGGPK3.dll" }
        "^PatchBundledGGPK3\.runtimeconfig\.json$" { return "GGPK 安装工具运行配置" }
        "^Bundles2 _\.index\.bin$" { return "Bundles2 索引文件 _.index.bin" }
        "^BundleExtractor\.exe$" { return "BundleExtractor 提取工具" }
        "^oo2core\.dll$" { return "oo2core.dll 解压库" }
        "^PatchBundle3\.dll or PatchBundle3\.exe$" { return "Bundles2 安装工具 PatchBundle3" }
        "^price fetch script$" { return "价格获取脚本" }
        "^patch build script$" { return "补丁生成脚本" }
        default { return $Name }
    }
}

function New-FailureMessage {
    param(
        [Parameter(Mandatory = $true)][string]$Reason,
        [string[]]$Suggestions = @(),
        [string[]]$Details = @()
    )

    $Lines = @($Reason)
    if ($Suggestions.Count -gt 0) {
        $Lines += ""
        $Lines += "建议处理："
        foreach ($Suggestion in $Suggestions) {
            $Lines += "  - $Suggestion"
        }
    }
    if ($Details.Count -gt 0) {
        $Lines += ""
        $Lines += "技术信息："
        foreach ($Detail in $Details) {
            $Lines += "  - $Detail"
        }
    }
    return ($Lines -join "`n")
}

function Get-BaseItemsFailureSuggestions {
    return @(
        "请完全关闭 POE2 客户端，以及官方启动器、Steam、Epic 或 WeGame 后再运行一键更新。",
        "如果游戏刚更新过，请等官方更新完成；必要时先让平台验证或修复一次游戏文件。",
        "如果仍然失败，把下方日志路径里的内容一起发给作者排查。"
    )
}

function Convert-ErrorMessage {
    param([string]$Message)

    if ([string]::IsNullOrWhiteSpace($Message)) {
        return "没有收到具体错误信息。请重新运行一次，并确认游戏客户端已经关闭。"
    }

    if ($Message -match '^Missing (.+?): (.+)$') {
        $Name = Get-FriendlyFileName $Matches[1]
        $Path = $Matches[2]
        $Suggestions = @("请确认补丁文件夹完整，且游戏目录选择正确。")
        if ($Matches[1] -match 'BaseItemTypes') {
            $Suggestions = Get-BaseItemsFailureSuggestions
        }
        return New-FailureMessage -Reason "缺少必要文件：$Name" -Suggestions $Suggestions -Details @("路径：$Path")
    }

    if ($Message -match '^No usable BaseItemTypes files\. Log: (.+)$') {
        return New-FailureMessage `
            -Reason "没有提取到可用的 BaseItemTypes.datc64，无法继续生成物价补丁。" `
            -Suggestions (Get-BaseItemsFailureSuggestions) `
            -Details @("提取日志：$($Matches[1])")
    }

    if ($Message -match '^GGPKExtractor failed\. Exit code: (.+?)\. Log: (.+)$') {
        return New-FailureMessage `
            -Reason "从 Content.ggpk 提取游戏数据失败。" `
            -Suggestions (Get-BaseItemsFailureSuggestions) `
            -Details @(
                "GGPK 提取工具退出码：$($Matches[1])",
                "提取日志：$($Matches[2])"
            )
    }

    if ($Message -match '^GGPKExtractor did not create required file: (.+?)\. Log: (.+)$') {
        $Name = Get-FriendlyFileName (Split-Path -Leaf $Matches[1])
        return New-FailureMessage `
            -Reason "GGPK 提取日志已结束，但没有生成必要文件：$Name。请检查日志中的逐文件提取结果和索引路径。" `
            -Suggestions (Get-BaseItemsFailureSuggestions) `
            -Details @("期望文件：$($Matches[1])", "提取日志：$($Matches[2])")
    }

    if ($Message -match '^GGPKExtractor did not refresh required file: (.+?) \(modified (.+?); expected after (.+?)\)\. Log: (.+)$') {
        $Name = Get-FriendlyFileName (Split-Path -Leaf $Matches[1])
        return New-FailureMessage `
            -Reason "GGPK 提取没有刷新必要文件：$Name。请对照下方文件时间检查输出目录和提取日志。" `
            -Suggestions (Get-BaseItemsFailureSuggestions) `
            -Details @(
                "期望文件：$($Matches[1])",
                "当前修改时间：$($Matches[2])",
                "提取开始时间：$($Matches[3])",
                "提取日志：$($Matches[4])"
            )
    }

    if ($Message -match '^GGPKExtractor did not refresh required file: (.+?)\. Log: (.+)$') {
        $Name = Get-FriendlyFileName (Split-Path -Leaf $Matches[1])
        return New-FailureMessage `
            -Reason "从 Content.ggpk 提取后没有刷新必要文件：$Name。请检查提取日志确认是文件缺失还是文件未更新。" `
            -Suggestions (Get-BaseItemsFailureSuggestions) `
            -Details @("提取日志：$($Matches[2])")
    }

    if ($Message -match '^GGPKExtractor exit code: (.+)$') {
        return New-FailureMessage `
            -Reason "从 Content.ggpk 提取游戏数据失败。" `
            -Suggestions (Get-BaseItemsFailureSuggestions) `
            -Details @("GGPK 提取工具退出码：$($Matches[1])")
    }

    if ($Message -match '^GGPKExtractor missing VC runtime dependency\. Exit code: (.+?)\. Log: (.+)$') {
        return New-FailureMessage `
            -Reason "GGPK 提取工具启动失败，缺少 VC++ 运行库依赖。" `
            -Suggestions (Get-GgpkExtractorFailureSuggestions) `
            -Details @(
                "GGPK 提取工具退出码：$($Matches[1])",
                "提取日志：$($Matches[2])"
            )
    }

    if ($Message -match '^Failed to extract (.+?)（游戏路径：(.+?)）\. Exit code: (.+?)\. Log: (.+?)(?: \| (.+))?$') {
        $Name = Get-FriendlyFileName $Matches[1]
        $GamePath, $Code, $Log, $Cause = $Matches[2], $Matches[3], $Matches[4], $Matches[5]
        $Details = @("游戏内路径：$GamePath", "提取工具退出码：$Code", "提取日志：$Log")
        if ($Cause) { $Details += $Cause }
        $Suggestions = Get-BaseItemsFailureSuggestions
        if ($Cause -match '索引指向的资源包') {
            $Suggestions = @("关闭游戏和启动器，用原补丁工具还原第三方资源后，通过游戏平台校验或修复。", "只安装与当前客户端版本和语言匹配的功能补丁，再运行物价更新。")
        }
        return New-FailureMessage `
            -Reason "提取 $Name 失败。" `
            -Suggestions $Suggestions `
            -Details $Details
    }

    if ($Message -match '^Failed to extract (.+?)\. Exit code: (.+)$') {
        $Name = Get-FriendlyFileName $Matches[1]
        return New-FailureMessage `
            -Reason "提取 $Name 失败。" `
            -Suggestions (Get-BaseItemsFailureSuggestions) `
            -Details @("提取工具退出码：$($Matches[2])")
    }

    if ($Message -match '^Price fetch or patch build failed\. Exit code: (.+?)\. Log: (.+)$') {
        return New-FailureMessage `
            -Reason "获取价格或生成补丁失败。" `
            -Suggestions @(
                "请检查网络是否能访问当前价格源。",
                "如果是临时网络问题，稍后重新运行一键更新即可。",
                "如果仍然失败，把下方构建日志一起发给作者排查。"
            ) `
            -Details @(
                "脚本退出码：$($Matches[1])",
                "构建日志：$($Matches[2])"
            )
    }

    if ($Message -match '^Price fetch or patch build failed\. Exit code: (.+)$') {
        return New-FailureMessage `
            -Reason "获取价格或生成补丁失败。" `
            -Suggestions @(
                "请检查网络是否能访问当前价格源。",
                "如果是临时网络问题，稍后重新运行一键更新即可。"
            ) `
            -Details @("脚本退出码：$($Matches[1])")
    }

    if ($Message -match '^Patch installer failed\. Exit code: (.+)$') {
        return New-FailureMessage `
            -Reason "写入 Content.ggpk 失败。" `
            -Suggestions @(
                "请完全关闭 POE2 客户端和官方启动器后重试。",
                "如果杀毒软件拦截了写入，请把物价补丁文件夹加入信任列表。"
            ) `
            -Details @("安装工具退出码：$($Matches[1])")
    }

    if ($Message -match '^PatchBundle3 failed\. Exit code: (.+)$') {
        return New-FailureMessage `
            -Reason "写入 Bundles2 失败。" `
            -Suggestions @(
                "请完全关闭 POE2 客户端和 Steam、Epic 或 WeGame 后重试。",
                "如果游戏正在更新，请等更新完成后再运行。"
            ) `
            -Details @("安装工具退出码：$($Matches[1])")
    }

    if ($Message -match '^Invalid POE2_PATCH_BUILD_MODE') {
        return "环境变量 POE2_PATCH_BUILD_MODE 设置不正确，只能填写 append 或 fixed。"
    }

    return $Message
}

function Write-FriendlyFailure {
    param([Parameter(Mandatory = $true)]$ErrorRecord)

    $FriendlyMessage = Convert-ErrorMessage -Message ([string]$ErrorRecord.Exception.Message)
    if ($FriendlyMessage -match "(?:只读检测|价格构建)进程再次异常退出") {
        Write-Output "__POE2_PRICES__runtime-failed"
    }
    Write-Host ""
    Write-Host "更新失败：" -ForegroundColor Red
    Write-Host $FriendlyMessage
}

function Test-ToolOutputFailure {
    param(
        [string]$Text,
        [string[]]$ExtraNeedles = @()
    )

    if ([string]::IsNullOrEmpty($Text)) {
        return $false
    }

    # Fix #11: avoid regex parsing of localized output under Windows PowerShell encoding fallback.
    $Needles = @(
        "Exception",
        "Unhandled",
        "Error:"
    ) + @(
        [string]::Concat([char]0x932F, [char]0x8AA4),
        [string]::Concat([char]0x9519, [char]0x8BEF),
        [string]::Concat([char]0x5931, [char]0x6557),
        [string]::Concat([char]0x5931, [char]0x8D25)
    ) + $ExtraNeedles

    foreach ($Needle in $Needles) {
        if ($Text.IndexOf($Needle, [System.StringComparison]::OrdinalIgnoreCase) -ge 0) {
            return $true
        }
    }

    return $false
}

function Assert-File {
    param([string]$Path, [string]$Name)
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        throw "Missing $Name`: $Path"
    }
}

function Remove-FileIfInside {
    param([string]$Path, [string]$Root)

    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        return
    }

    $ResolvedPath = (Resolve-Path -LiteralPath $Path).Path
    Assert-Poe2PathInside -Path $ResolvedPath -Root $Root -Message "Refusing to remove file outside expected folder" | Out-Null
    Remove-Item -LiteralPath $ResolvedPath -Force
}

function Stop-LegacyInstallerProcesses {
    $AllowedRoots = @($RepoRoot, $Poe2Dir) | ForEach-Object {
        [System.IO.Path]::GetFullPath($_).TrimEnd(
            [System.IO.Path]::DirectorySeparatorChar,
            [System.IO.Path]::AltDirectorySeparatorChar
        ) + [System.IO.Path]::DirectorySeparatorChar
    }
    # Resolving .Path for unrelated processes can take seconds on Windows.
    # Limit the lookup by name first and still require the exact executable
    # filename and an allowed directory before stopping a legacy installer.
    $InstallerFile = Get-Poe2PatchName "InstallerExe"
    $InstallerName = [System.IO.Path]::GetFileNameWithoutExtension($InstallerFile)
    Get-Process -Name $InstallerName -ErrorAction SilentlyContinue |
        Where-Object {
            try {
                if (-not $_.Path -or [System.IO.Path]::GetFileName($_.Path) -ne $InstallerFile) {
                    return $false
                }
                $ProcessPath = [System.IO.Path]::GetFullPath($_.Path)
                return [bool]($AllowedRoots | Where-Object {
                        $ProcessPath.StartsWith($_, [System.StringComparison]::OrdinalIgnoreCase)
                    } | Select-Object -First 1)
            }
            catch {
                $false
            }
        } |
        Stop-Process -Force -ErrorAction SilentlyContinue
}

function Remove-LegacyFiles {
    # Generic ZIP names in the game root are not proof of project ownership.
    $LegacyPatchZipNames = @(
        (Get-Poe2PatchName "LegacyPatchZip"),
        "price_patch.zip"
    )

    foreach ($Name in $LegacyPatchZipNames) {
        if ($RepoRoot -ne $Poe2Dir) { Remove-FileIfInside (Join-Path $RepoRoot $Name) $RepoRoot }
        Remove-FileIfInside (Join-Path $BundledInstallerDir $Name) $RepoRoot
        Remove-FileIfInside (Join-Path $OutDir $Name) $RepoRoot
    }

    Remove-FileIfInside (Join-Path $BundledInstallerDir (Get-Poe2PatchName "InstallerExe")) $RepoRoot

    $CleanupBatPattern = [string]::Concat(
        "*", [char]0x6E05, [char]0x7406, [char]0x8865, [char]0x4E01,
        [char]0x5DE5, [char]0x5177, "*"
    )
    Get-ChildItem -LiteralPath $BundledInstallerDir -File -Filter "*.bat" -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -like $CleanupBatPattern } |
        ForEach-Object { Remove-FileIfInside $_.FullName $RepoRoot }
}

function Compact-LatestBaseItems {
    param([string]$Root, [string[]]$KeepFiles)

    if (-not (Test-Path -LiteralPath $Root -PathType Container)) {
        return
    }

    $RootPath = (Resolve-Path -LiteralPath $Root).ProviderPath
    $RepoPath = (Resolve-Path -LiteralPath $RepoRoot).ProviderPath
    Assert-Poe2PathInside -Path $RootPath -Root $RepoPath -Message "Refusing to clean extracted files outside patch folder" | Out-Null

    $KeepPaths = New-Object System.Collections.Generic.List[string]
    foreach ($KeepFile in $KeepFiles) {
        if (-not [string]::IsNullOrWhiteSpace($KeepFile) -and (Test-Path -LiteralPath $KeepFile -PathType Leaf -ErrorAction SilentlyContinue)) {
            $KeepPaths.Add((Resolve-Path -LiteralPath $KeepFile).ProviderPath)
        }
    }

    # Older GGPK extractors could leave >260-char files (such as npc/*.dds.header)
    # under dat_files_latest. PowerShell 5.1 Remove-Item fails on those when Windows
    # LongPathsEnabled is 0, so enumerate and remove via Win32 \\?\ APIs and treat
    # any locked leftover as non-fatal. Fall back cleanly when Add-Type / csc.exe is unavailable.
    $HasLongPathCleanup = $false
    if ($env:POE2_DISABLE_ADD_TYPE -ne "1") {
        if ($null -ne ("Poe2LongPathCleanup" -as [type])) {
            $HasLongPathCleanup = $true
        }
        elseif (-not $script:Poe2LongPathCleanupAddTypeFailed) {
            try {
                Add-Type -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;

public static class Poe2LongPathCleanup
{
    private static readonly IntPtr InvalidHandleValue = new IntPtr(-1);
    private const uint FileAttributeReadOnly = 0x1;
    private const uint FileAttributeHidden = 0x2;
    private const uint FileAttributeSystem = 0x4;
    private const uint FileAttributeDirectory = 0x10;
    private const uint FileAttributeNormal = 0x80;
    private const uint FileAttributeReparsePoint = 0x400;
    private const uint InvalidFileAttributes = 0xFFFFFFFFu;
    private const int ErrorFileNotFound = 2;
    private const int ErrorPathNotFound = 3;
    private const int ErrorNoMoreFiles = 18;
    private const int MaxDepth = 64;

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    private struct WIN32_FIND_DATAW
    {
        public uint dwFileAttributes;
        public uint ftCreationTimeLow;
        public uint ftCreationTimeHigh;
        public uint ftLastAccessTimeLow;
        public uint ftLastAccessTimeHigh;
        public uint ftLastWriteTimeLow;
        public uint ftLastWriteTimeHigh;
        public uint nFileSizeHigh;
        public uint nFileSizeLow;
        public uint dwReserved0;
        public uint dwReserved1;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 260)]
        public string cFileName;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 14)]
        public string cAlternateFileName;
    }

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern IntPtr FindFirstFileW(string lpFileName, out WIN32_FIND_DATAW lpFindFileData);

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern bool FindNextFileW(IntPtr hFindFile, out WIN32_FIND_DATAW lpFindFileData);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool FindClose(IntPtr hFindFile);

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern bool DeleteFileW(string lpFileName);

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern bool RemoveDirectoryW(string lpPathName);

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern bool SetFileAttributesW(string lpFileName, uint dwFileAttributes);

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern uint GetFileAttributesW(string lpFileName);

    private static string NormalizeStandardPath(string path)
    {
        if (string.IsNullOrEmpty(path)) return "";
        string normalized = path.Replace('/', '\\');
        if (normalized.StartsWith(@"\\?\UNC\", StringComparison.OrdinalIgnoreCase))
            normalized = @"\\" + normalized.Substring(8);
        else if (normalized.StartsWith(@"\\?\", StringComparison.Ordinal))
            normalized = normalized.Substring(4);
        if (normalized.Length > 3)
            normalized = normalized.TrimEnd('\\');
        return normalized;
    }

    private static string ToExtendedPath(string standardPath)
    {
        if (standardPath.StartsWith(@"\\?\", StringComparison.Ordinal))
            return standardPath;
        if (standardPath.StartsWith(@"\\", StringComparison.Ordinal))
            return @"\\?\UNC\" + standardPath.Substring(2);
        return @"\\?\" + standardPath;
    }

    public static string[] CompactDirectory(string rootPath, string[] keepPaths)
    {
        List<string> failures = new List<string>();
        string rootStandard = NormalizeStandardPath(rootPath);
        if (string.IsNullOrEmpty(rootStandard)) return failures.ToArray();

        string rootExt = ToExtendedPath(rootStandard);
        uint rootAttrs = GetFileAttributesW(rootExt);
        if (rootAttrs == InvalidFileAttributes ||
            (rootAttrs & FileAttributeDirectory) == 0 ||
            (rootAttrs & FileAttributeReparsePoint) != 0)
        {
            return failures.ToArray();
        }

        HashSet<string> keepSet = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        if (keepPaths != null)
        {
            foreach (string keep in keepPaths)
            {
                string norm = NormalizeStandardPath(keep);
                if (!string.IsNullOrEmpty(norm)) keepSet.Add(norm);
            }
        }

        CleanDirectory(rootStandard, keepSet, failures, 0);
        return failures.ToArray();
    }

    private static bool CleanDirectory(string dirStandard, HashSet<string> keepSet, List<string> failures, int depth)
    {
        if (depth > MaxDepth)
        {
            failures.Add(dirStandard + " (exceeded max depth)");
            return false;
        }

        string dirExt = ToExtendedPath(dirStandard);
        string searchPattern = dirExt.EndsWith("\\", StringComparison.Ordinal) ? dirExt + "*" : dirExt + @"\*";
        WIN32_FIND_DATAW data;
        IntPtr handle = FindFirstFileW(searchPattern, out data);
        if (handle == InvalidHandleValue)
        {
            int err = Marshal.GetLastWin32Error();
            if (err == ErrorFileNotFound || err == ErrorPathNotFound || err == ErrorNoMoreFiles) return true;
            failures.Add(dirStandard + " (Win32 error " + err + ")");
            return false;
        }

        bool hasRemaining = false;
        try
        {
            do
            {
                string name = data.cFileName;
                if (name == "." || name == "..") continue;

                string childStandard = dirStandard.EndsWith("\\", StringComparison.Ordinal)
                    ? dirStandard + name
                    : dirStandard + "\\" + name;
                string childExt = ToExtendedPath(childStandard);
                bool isDir = (data.dwFileAttributes & FileAttributeDirectory) != 0;
                bool isReparse = (data.dwFileAttributes & FileAttributeReparsePoint) != 0;

                if (isDir)
                {
                    if (isReparse)
                    {
                        hasRemaining = true;
                        continue;
                    }
                    bool childEmpty = CleanDirectory(childStandard, keepSet, failures, depth + 1);
                    if (childEmpty)
                    {
                        if ((data.dwFileAttributes & FileAttributeReadOnly) != 0)
                            SetFileAttributesW(childExt, FileAttributeNormal);
                        if (!RemoveDirectoryW(childExt))
                        {
                            int err = Marshal.GetLastWin32Error();
                            if (err != ErrorFileNotFound && err != ErrorPathNotFound)
                            {
                                failures.Add(childStandard + " (Win32 error " + err + ")");
                                hasRemaining = true;
                            }
                        }
                    }
                    else
                    {
                        hasRemaining = true;
                    }
                }
                else
                {
                    if (keepSet.Contains(childStandard))
                    {
                        hasRemaining = true;
                        continue;
                    }
                    if (!isReparse && (data.dwFileAttributes & (FileAttributeReadOnly | FileAttributeHidden | FileAttributeSystem)) != 0)
                        SetFileAttributesW(childExt, FileAttributeNormal);
                    if (!DeleteFileW(childExt))
                    {
                        int err = Marshal.GetLastWin32Error();
                        if (err != ErrorFileNotFound && err != ErrorPathNotFound)
                        {
                            failures.Add(childStandard + " (Win32 error " + err + ")");
                            hasRemaining = true;
                        }
                    }
                }
            } while (FindNextFileW(handle, out data));

            int loopErr = Marshal.GetLastWin32Error();
            if (loopErr != 0 && loopErr != ErrorNoMoreFiles)
            {
                failures.Add(dirStandard + " (Win32 error " + loopErr + ")");
                hasRemaining = true;
            }
        }
        finally
        {
            FindClose(handle);
        }

        return !hasRemaining;
    }
}
'@
                $HasLongPathCleanup = ($null -ne ("Poe2LongPathCleanup" -as [type]))
            }
            catch {
                $script:Poe2LongPathCleanupAddTypeFailed = $true
            }
        }
    }

    if ($HasLongPathCleanup) {
        $Failures = @([Poe2LongPathCleanup]::CompactDirectory($RootPath, [string[]]$KeepPaths.ToArray()))
    }
    else {
        $FallbackFailures = New-Object System.Collections.Generic.List[string]
        $BundledPython = Join-Path $RepoRoot "tools\python\poe_python.exe"
        $UsedPythonFallback = $false
        if (Test-Path -LiteralPath $BundledPython -PathType Leaf) {
            try {
                $PyCleanup = @'
import json, os, stat, sys

def norm(p):
    p = p.replace("/", "\\")
    if p.lower().startswith("\\\\?\\unc\\"):
        p = "\\\\" + p[8:]
    elif p.startswith("\\\\?\\"):
        p = p[4:]
    if len(p) > 3:
        p = p.rstrip("\\")
    return p

def ext(p):
    if p.startswith("\\\\?\\"):
        return p
    if p.startswith("\\\\"):
        return "\\\\?\\UNC\\" + p[2:]
    return "\\\\?\\" + p

def is_reparse(entry):
    try:
        st = entry.stat(follow_symlinks=False)
        return bool(getattr(st, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT) or entry.is_symlink()
    except OSError:
        return True

root_std = norm(sys.argv[1])
keep = {norm(k).lower() for k in sys.argv[2:] if k}
failures = []

def clean(dir_std, depth):
    if depth > 64:
        failures.append(f"{dir_std} (exceeded max depth)")
        return False
    has_remaining = False
    try:
        with os.scandir(ext(dir_std)) as it:
            entries = list(it)
    except FileNotFoundError:
        return True
    except OSError as exc:
        failures.append(f"{dir_std} ({exc})")
        return False
    for entry in entries:
        child_std = (dir_std + entry.name) if dir_std.endswith("\\") else (dir_std + "\\" + entry.name)
        child_ext = ext(child_std)
        reparse = is_reparse(entry)
        try:
            is_dir = entry.is_dir(follow_symlinks=False)
        except OSError:
            is_dir = False
        if is_dir:
            if reparse:
                has_remaining = True
                continue
            if clean(child_std, depth + 1):
                try:
                    os.chmod(child_ext, stat.S_IWRITE)
                except OSError:
                    pass
                try:
                    os.rmdir(child_ext)
                except FileNotFoundError:
                    pass
                except OSError as exc:
                    failures.append(f"{child_std} ({exc})")
                    has_remaining = True
            else:
                has_remaining = True
        else:
            if child_std.lower() in keep:
                has_remaining = True
                continue
            if not reparse:
                try:
                    os.chmod(child_ext, stat.S_IWRITE)
                except OSError:
                    pass
            try:
                os.unlink(child_ext)
            except FileNotFoundError:
                pass
            except OSError as exc:
                failures.append(f"{child_std} ({exc})")
                has_remaining = True
    return not has_remaining

clean(root_std, 0)
print(json.dumps(failures, ensure_ascii=False))
'@
                $PyArgs = @("-c", $PyCleanup, $RootPath) + @($KeepPaths.ToArray())
                $PyOut = (& $BundledPython @PyArgs 2>$null | Out-String).Trim()
                if ($LASTEXITCODE -eq 0 -and -not [string]::IsNullOrWhiteSpace($PyOut)) {
                    $Parsed = $PyOut | ConvertFrom-Json
                    foreach ($Item in @($Parsed)) {
                        if (-not [string]::IsNullOrWhiteSpace([string]$Item)) {
                            $FallbackFailures.Add([string]$Item)
                        }
                    }
                    $UsedPythonFallback = $true
                }
            }
            catch {
            }
        }
        if (-not $UsedPythonFallback) {
            $KeepSet = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)
            foreach ($KeepItem in $KeepPaths) {
                if (-not [string]::IsNullOrWhiteSpace($KeepItem)) {
                    $null = $KeepSet.Add($KeepItem.Replace('/', '\').TrimEnd('\'))
                }
            }
            $CleanRecursive = {
                param([string]$CurrentDir, [int]$Depth)
                if ($Depth -gt 64) {
                    $FallbackFailures.Add("$CurrentDir (exceeded max depth)")
                    return $false
                }
                $HasRemaining = $false
                try {
                    $DirInfo = New-Object System.IO.DirectoryInfo($CurrentDir)
                    if (-not $DirInfo.Exists -or (($DirInfo.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0)) {
                        return $false
                    }
                    foreach ($Entry in $DirInfo.GetFileSystemInfos()) {
                        $IsReparse = (($Entry.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0)
                        if ($Entry -is [System.IO.DirectoryInfo]) {
                            if ($IsReparse) {
                                $HasRemaining = $true
                                continue
                            }
                            if (& $CleanRecursive $Entry.FullName ($Depth + 1)) {
                                try {
                                    if (($Entry.Attributes -band [System.IO.FileAttributes]::ReadOnly) -ne 0) {
                                        $Entry.Attributes = [System.IO.FileAttributes]::Normal
                                    }
                                    $Entry.Delete($false)
                                }
                                catch {
                                    $FallbackFailures.Add("$($Entry.FullName) ($($_.Exception.Message))")
                                    $HasRemaining = $true
                                }
                            }
                            else {
                                $HasRemaining = $true
                            }
                        }
                        else {
                            $NormEntry = $Entry.FullName.Replace('/', '\').TrimEnd('\')
                            if ($KeepSet.Contains($NormEntry)) {
                                $HasRemaining = $true
                                continue
                            }
                            try {
                                if (-not $IsReparse -and (($Entry.Attributes -band [System.IO.FileAttributes]::ReadOnly) -ne 0)) {
                                    $Entry.Attributes = [System.IO.FileAttributes]::Normal
                                }
                                $Entry.Delete()
                            }
                            catch {
                                $FallbackFailures.Add("$($Entry.FullName) ($($_.Exception.Message))")
                                $HasRemaining = $true
                            }
                        }
                    }
                }
                catch {
                    $FallbackFailures.Add("$CurrentDir ($($_.Exception.Message))")
                    $HasRemaining = $true
                }
                return (-not $HasRemaining)
            }
            $null = & $CleanRecursive $RootPath 0
        }
        $Failures = @($FallbackFailures.ToArray())
    }
    if ($Failures.Count -gt 0) {
        $Preview = ($Failures | Select-Object -First 3) -join "; "
        Write-Warning "清理旧提取缓存时有 $($Failures.Count) 项未能删除，已跳过并继续更新：$Preview"
    }
}

function Test-BaseItemsLookPatched {
    param([string]$SourceDat)

    $Python = Ensure-PythonRequests -RepoRoot $RepoRoot
    $Probe = Invoke-Poe2Python -Python $Python -ArgumentList @(
        (Join-Path $CodeToolsRoot "poe2_name_price_patch.py"),
        "check-markers", "--source", $SourceDat
    ) -Quiet -RetryReadOnly
    $State = ([string]$Probe.Text).Trim()
    if ($Probe.ExitCode -ne 0 -or $State -cnotin @("patched", "clean")) {
        throw "无法判断 BaseItemTypes.datc64 是否包含物价补丁标记：检测工具退出码 $($Probe.ExitCode)。$State"
    }
    return $State -ceq "patched"
}

function Test-WordsLookPatched {
    param([string]$SourceWords)

    if (-not (Test-Path -LiteralPath $SourceWords -PathType Leaf)) {
        return $false
    }

    $Python = Ensure-PythonRequests -RepoRoot $RepoRoot
    $CheckScript = Join-Path $CodeToolsRoot "build_poe2scout_price_patch.py"
    $Result = Invoke-Poe2Python -Python $Python -ArgumentList @(
        $CheckScript,
        "--check-words", $SourceWords
    ) -Quiet -RetryReadOnly
    if ($Result.ExitCode -ne 0) {
        $Detail = ([string]$Result.Text).Trim()
        throw "无法判断 Words.datc64 是否包含物价补丁标记：检测工具退出码 $($Result.ExitCode)。$Detail"
    }
    try {
        $Info = $Result.Text | ConvertFrom-Json -ErrorAction Stop
        if ($Info.patched_count -isnot [int] -and $Info.patched_count -isnot [long]) { throw "缺少有效的标记数量。" }
        if ($Info.patched_count -lt 0) { throw "标记数量不能为负数。" }
        return ([int]$Info.patched_count -gt 0)
    }
    catch {
        throw "无法判断 Words.datc64 是否包含物价补丁标记：检测结果无法解析。$($_.Exception.Message)"
    }
}

function Test-EndgameMapsLookPatched {
    param([string]$SourceEndgameMaps)

    if (-not (Test-Path -LiteralPath $SourceEndgameMaps -PathType Leaf)) {
        return $false
    }

    try {
        $Python = Ensure-PythonRequests -RepoRoot $RepoRoot
        $ScriptPath = Join-Path $CodeToolsRoot "poe2_island_rumour_patch.py"
        $Result = Invoke-Poe2Python -Python $Python -ArgumentList @(
            $ScriptPath,
            "check",
            "--source", $SourceEndgameMaps,
            "--game-path", $InstallInfo.TcEndgameMapsPath
        ) -Quiet -RetryReadOnly
        if ($Result.ExitCode -ne 0) {
            $Detail = ([string]$Result.Text).Trim()
            throw "无法判断 EndgameMaps.datc64 是否包含岛屿传言提示：检测工具退出码 $($Result.ExitCode)。$Detail"
        }
        $Info = $Result.Text | ConvertFrom-Json -ErrorAction Stop
        if ($Info.patched_count -isnot [int] -and $Info.patched_count -isnot [long]) { throw "缺少有效的标记数量。" }
        if ($Info.patched_count -lt 0) { throw "标记数量不能为负数。" }
        return ([int]$Info.patched_count -gt 0)
    }
    catch {
        throw "无法判断 EndgameMaps.datc64 是否包含岛屿传言提示：$($_.Exception.Message)"
    }
}

function Get-BaseItemsMetadataSignature {
    param([string]$SourceDat)

    Assert-File $SourceDat "BaseItemTypes.datc64"
    $Python = Ensure-PythonRequests -RepoRoot $RepoRoot
    $SignatureScript = Join-Path $CodeToolsRoot "poe2_name_price_patch.py"
    $SignatureResult = Invoke-Poe2Python -Python $Python -ArgumentList @(
        $SignatureScript,
        "signature",
        "--source", $SourceDat
    ) -Quiet -RetryReadOnly
    if ($SignatureResult.ExitCode -ne 0) {
        throw "生成 BaseItemTypes 结构签名失败。退出码：$($SignatureResult.ExitCode)`n$($SignatureResult.Text)"
    }

    try {
        $Signature = $SignatureResult.Text | ConvertFrom-Json -ErrorAction Stop
    }
    catch {
        throw "解析 BaseItemTypes 结构签名失败：$($_.Exception.Message)"
    }

    $RequiredFields = @(
        "signature_version",
        "row_count",
        "row_size",
        "metadata_paths_sha256",
        "fixed_rows_sha256",
        "compatibility_sha256"
    )
    foreach ($Field in $RequiredFields) {
        $Property = $Signature.PSObject.Properties[$Field]
        if ($null -eq $Property -or [string]::IsNullOrWhiteSpace([string]$Property.Value)) {
            throw "BaseItemTypes 结构签名缺少字段或字段为空：$Field"
        }
    }

    return $Signature
}

function Test-BaseItemsCompatible {
    param(
        [string]$LeftDat,
        [string]$RightDat
    )

    try {
        $Left = Get-BaseItemsMetadataSignature $LeftDat
        $Right = Get-BaseItemsMetadataSignature $RightDat
        return (
            [string]$Left.signature_version -ceq [string]$Right.signature_version -and
            [string]$Left.row_count -ceq [string]$Right.row_count -and
            [string]$Left.row_size -ceq [string]$Right.row_size -and
            [string]$Left.metadata_paths_sha256 -ceq [string]$Right.metadata_paths_sha256 -and
            [string]$Left.fixed_rows_sha256 -ceq [string]$Right.fixed_rows_sha256 -and
            [string]$Left.compatibility_sha256 -ceq [string]$Right.compatibility_sha256
        )
    }
    catch {
        Write-Warning "BaseItemTypes 兼容性检查失败：$($_.Exception.Message)"
        return $false
    }
}

function Test-RestoreZipUsable {
    param(
        [string]$Path,
        [string]$ReferenceDat = ""
    )

    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        return $false
    }

    try {
        Assert-Poe2LogicalRestoreManifest -ZipPath $Path -InstallInfo $InstallInfo `
            -AllowLegacyWithoutManifest:(Test-Poe2LegacyRestorePatchZipName -Path $Path) | Out-Null
    }
    catch {
        return $false
    }

    Add-Type -AssemblyName System.IO.Compression
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    try {
        $Archive = [System.IO.Compression.ZipFile]::OpenRead($Path)
    }
    catch {
        return $false
    }
    try {
        $Entry = $Archive.GetEntry($InstallInfo.TcBaseItemsPath)
        if ($null -eq $Entry -or $Entry.Length -le 1048576) {
            return $false
        }
        $TempDat = Join-Path $env:TEMP ([string]::Concat("poe2_restore_validate_", [Guid]::NewGuid().ToString("N"), ".datc64"))
        try {
            [System.IO.Compression.ZipFileExtensions]::ExtractToFile($Entry, $TempDat, $true)
            if (Test-BaseItemsLookPatched $TempDat) {
                return $false
            }
            if (-not [string]::IsNullOrWhiteSpace($ReferenceDat) -and -not (Test-BaseItemsCompatible $TempDat $ReferenceDat)) {
                return $false
            }
            return $true
        }
        catch {
            return $false
        }
        finally {
            Remove-Poe2TempPath -Path $TempDat
        }
    }
    finally {
        $Archive.Dispose()
    }
}

function Test-RestoreZipWordsUsable {
    param([string]$Path)

    if (-not $SupportsUniqueWords) {
        return $true
    }
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        return $false
    }

    Add-Type -AssemblyName System.IO.Compression
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    try {
        $Archive = [System.IO.Compression.ZipFile]::OpenRead($Path)
    }
    catch {
        return $false
    }
    try {
        $Entry = $Archive.GetEntry($TcWordsPath)
        if ($null -eq $Entry -or $Entry.Length -le 1024) {
            return $false
        }

        $TempWords = Join-Path $env:TEMP ([string]::Concat("poe2_restore_words_validate_", [Guid]::NewGuid().ToString("N"), ".datc64"))
        try {
            [System.IO.Compression.ZipFileExtensions]::ExtractToFile($Entry, $TempWords, $true)
            return -not (Test-WordsLookPatched $TempWords)
        }
        catch {
            return $false
        }
        finally {
            Remove-Poe2TempPath -Path $TempWords
        }
    }
    finally {
        $Archive.Dispose()
    }
}

function Test-PhysicalRestoreZipUsable {
    param([string]$Path)

    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        return $false
    }
    try {
        Assert-Poe2PhysicalRestoreZip -Path $Path -Poe2Dir $Poe2Dir -InstallInfo $InstallInfo | Out-Null
        $script:LastPhysicalRestoreZipError = ""
        return $true
    }
    catch {
        $script:LastPhysicalRestoreZipError = $_.Exception.Message
        return $false
    }
}

function Get-Bundles2InstalledState {
    if ([string]::IsNullOrWhiteSpace($Bundles2InstalledStatePath) -or -not (Test-Path -LiteralPath $Bundles2InstalledStatePath -PathType Leaf)) {
        return $null
    }

    try {
        $State = Get-Content -LiteralPath $Bundles2InstalledStatePath -Raw -Encoding UTF8 | ConvertFrom-Json
        if ([string]$State.kind -ne "poe2-price-patch-bundles2-installed-state" -or [int]$State.version -ne 1) {
            throw "状态文件类型或版本无效。"
        }
        if ([string]$State.install_kind -ne [string]$InstallInfo.InstallKind) {
            throw "状态文件属于其它客户端。"
        }
        if ([string]$State.target_path -ne [string]$InstallInfo.TcBaseItemsPath) {
            throw "状态文件属于其它语言目标。"
        }
        if ([string]$State.restore_zip_sha256 -notmatch '^[0-9a-fA-F]{64}$') {
            throw "状态文件缺少有效的还原包 SHA256。"
        }
        if (
            $null -eq $State.bundles2_fingerprint -or
            [int]$State.bundles2_fingerprint.version -ne 1 -or
            [string]$State.bundles2_fingerprint.algorithm -ne "path-length-sha256-v1"
        ) {
            throw "状态文件缺少有效的 Bundles2 指纹。"
        }
        return $State
    }
    catch {
        Write-Warning "忽略无效的上次安装状态：$($_.Exception.Message)"
        return $null
    }
}

function Test-Bundles2InstalledStateCurrent {
    param(
        [Parameter(Mandatory = $true)]$State,
        [Parameter(Mandatory = $true)][string]$RestoreZip
    )

    try {    $HashFile = {
        param([string]$Path)
        $Algorithm = [System.Security.Cryptography.SHA256]::Create()
        try { $Stream = [System.IO.File]::OpenRead($Path); try { $Bytes = $Algorithm.ComputeHash($Stream) } finally { $Stream.Dispose() } }
        finally { $Algorithm.Dispose() }
        return [pscustomobject]@{ Hash = ([BitConverter]::ToString($Bytes) -replace '-', '') }
    }

        $RestoreHash = (& $HashFile $RestoreZip).Hash
        if (-not $RestoreHash.Equals([string]$State.restore_zip_sha256, [System.StringComparison]::OrdinalIgnoreCase)) {
            throw "上次安装状态绑定的真实还原包与当前候选不同。"
        }
        Assert-Poe2Bundles2MutationFingerprintCurrent `
            -Expected $State.bundles2_fingerprint `
            -Bundles2Dir $Bundles2Paths.Bundles2Dir | Out-Null
        $script:LastBundles2InstalledStateError = ""
        return $true
    }
    catch {
        $script:LastBundles2InstalledStateError = $_.Exception.Message
        return $false
    }
}

function Write-Bundles2InstalledState {
    param([Parameter(Mandatory = $true)][string]$RestoreZip)

    $Fingerprint = Get-Poe2Bundles2MutationFingerprint -Bundles2Dir $Bundles2Paths.Bundles2Dir
    $RestoreHash = (Get-FileHash -LiteralPath $RestoreZip -Algorithm SHA256 -ErrorAction Stop).Hash.ToLowerInvariant()
    Write-JsonAtomically -Path $Bundles2InstalledStatePath -Value ([ordered]@{
            kind = "poe2-price-patch-bundles2-installed-state"
            version = 1
            updated_at = (Get-Date).ToUniversalTime().ToString("o", [System.Globalization.CultureInfo]::InvariantCulture)
            install_kind = $InstallInfo.InstallKind
            target_path = $InstallInfo.TcBaseItemsPath
            restore_zip_sha256 = $RestoreHash
            bundles2_fingerprint = $Fingerprint
        })
    return $Fingerprint
}

function Get-RestoreZipCandidates {
    $Paths = New-Object System.Collections.Generic.List[string]
    foreach ($Name in (Get-Poe2RestorePatchZipCandidateNames -InstallInfo $InstallInfo)) {
        $Paths.Add((Join-Path $PersistentRestoreDir $Name))
        $Paths.Add((Join-Path $RestoreOutDir $Name))
        $Paths.Add((Join-Path $RepoRoot $Name))
    }

    $Seen = @{}
    foreach ($Path in $Paths) {
        $FullPath = [System.IO.Path]::GetFullPath($Path)
        $Key = $FullPath.ToLowerInvariant()
        if (-not $Seen.ContainsKey($Key)) {
            $Seen[$Key] = $true
            $FullPath
        }
    }
}

function Get-PhysicalRestoreZipCandidates {
    $Names = @(Get-Poe2PhysicalRestorePatchZipCandidateNames -InstallInfo $InstallInfo)

    $SearchRoots = New-Object System.Collections.Generic.List[string]
    foreach ($Root in @(
        (Join-Path $Poe2Dir ".poe2-price-patch"),
        $RestoreOutDir,
        $RepoRoot,
        $Poe2Dir,
        (Join-Path $Poe2Dir (Split-Path -Leaf $RepoRoot)),
        (Join-Path (Join-Path $Poe2Dir (Split-Path -Leaf $RepoRoot)) "output\restore")
    )) {
        if (-not [string]::IsNullOrWhiteSpace($Root)) {
            $SearchRoots.Add($Root)
        }
    }

    # A downloaded update is often extracted to a newly named sibling folder.
    # Search one level of sibling patch folders so their last verified backup is
    # not lost merely because the release directory name changed.
    if (Test-Path -LiteralPath $Poe2Dir -PathType Container) {
        foreach ($Directory in @(Get-ChildItem -LiteralPath $Poe2Dir -Directory -ErrorAction SilentlyContinue)) {
            $SearchRoots.Add($Directory.FullName)
            $SearchRoots.Add((Join-Path $Directory.FullName "output\restore"))
        }
    }

    $SeenPaths = @{}
    foreach ($Name in $Names) {
        foreach ($Root in $SearchRoots) {
            if ([string]::IsNullOrWhiteSpace($Root)) {
                continue
            }
            $Path = [System.IO.Path]::GetFullPath((Join-Path $Root $Name))
            $Key = $Path.ToLowerInvariant()
            if (-not $SeenPaths.ContainsKey($Key)) {
                $SeenPaths[$Key] = $true
                $Path
            }
        }
    }
}

function Extract-RestoreBaseItems {
    param(
        [Parameter(Mandatory = $true)][string]$RestoreZip,
        [Parameter(Mandatory = $true)][string]$OutputDat
    )

    Add-Type -AssemblyName System.IO.Compression
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $Archive = [System.IO.Compression.ZipFile]::OpenRead($RestoreZip)
    try {
        $Entry = $Archive.GetEntry($InstallInfo.TcBaseItemsPath)
        if ($null -eq $Entry) {
            throw "还原包缺少目标文件 $($InstallInfo.TcBaseItemsPath)：$RestoreZip"
        }

        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $OutputDat) | Out-Null
        [System.IO.Compression.ZipFileExtensions]::ExtractToFile($Entry, $OutputDat, $true)
    }
    finally {
        $Archive.Dispose()
    }

    if (Test-BaseItemsLookPatched $OutputDat) {
        throw "还原包里的 BaseItemTypes.datc64 已经带有物价补丁标记，拒绝继续使用：$RestoreZip"
    }
}

function Extract-RestoreWords {
    param(
        [Parameter(Mandatory = $true)][string]$RestoreZip,
        [Parameter(Mandatory = $true)][string]$OutputWords
    )

    Add-Type -AssemblyName System.IO.Compression
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $Archive = [System.IO.Compression.ZipFile]::OpenRead($RestoreZip)
    try {
        $Entry = $Archive.GetEntry($TcWordsPath)
        if ($null -eq $Entry) {
            throw "还原包缺少目标文件 $($TcWordsPath)：$RestoreZip"
        }

        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $OutputWords) | Out-Null
        [System.IO.Compression.ZipFileExtensions]::ExtractToFile($Entry, $OutputWords, $true)
    }
    finally {
        $Archive.Dispose()
    }

    if (Test-WordsLookPatched $OutputWords) {
        throw "还原包里的 Words.datc64 已经带有物价补丁标记，拒绝继续使用：$RestoreZip"
    }
}

function Extract-RestoreEndgameMaps {
    param(
        [Parameter(Mandatory = $true)][string]$RestoreZip,
        [Parameter(Mandatory = $true)][string]$OutputEndgameMaps
    )

    Add-Type -AssemblyName System.IO.Compression
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $Archive = [System.IO.Compression.ZipFile]::OpenRead($RestoreZip)
    try {
        $Entry = $Archive.GetEntry($InstallInfo.TcEndgameMapsPath)
        if ($null -eq $Entry) {
            throw "还原包缺少目标文件 $($InstallInfo.TcEndgameMapsPath)：$RestoreZip"
        }

        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $OutputEndgameMaps) | Out-Null
        [System.IO.Compression.ZipFileExtensions]::ExtractToFile($Entry, $OutputEndgameMaps, $true)
    }
    finally {
        $Archive.Dispose()
    }

    if (Test-EndgameMapsLookPatched $OutputEndgameMaps) {
        throw "还原包里的 EndgameMaps.datc64 已经带有岛屿传言提示，拒绝继续使用：$RestoreZip"
    }
}

function Add-Poe2LogicalRestoreManifest {
    param(
        [Parameter(Mandatory = $true)][string]$ZipPath,
        [string]$BaselineKind = "clean-game-files"
    )

    $TempDat = Join-Path $env:TEMP ([string]::Concat("poe2_manifest_base_", [Guid]::NewGuid().ToString("N"), ".datc64"))
    try {
        $English = ""
        if ($EnBaseItems -ne $TcBaseItems -and (Test-Path -LiteralPath $EnBaseItems -PathType Leaf)) {
            $English = $EnBaseItems
        }
        Invoke-Poe2TabletReferenceCleanup -Python (Ensure-PythonRequests -RepoRoot $RepoRoot) `
            -ScriptPath (Join-Path $CodeToolsRoot "poe2_tablet_refs.py") -ZipPath $ZipPath -English $English
        Extract-RestoreBaseItems -RestoreZip $ZipPath -OutputDat $TempDat
        $Signature = Get-BaseItemsMetadataSignature $TempDat
        Set-Poe2LogicalRestoreManifest -ZipPath $ZipPath -InstallInfo $InstallInfo `
            -BaseItemsSignature $Signature -BaselineKind $BaselineKind | Out-Null
        Assert-Poe2LogicalRestoreManifest -ZipPath $ZipPath -InstallInfo $InstallInfo | Out-Null
    }
    finally {
        if (Test-Path -LiteralPath $TempDat -PathType Leaf) {
            Remove-Item -LiteralPath $TempDat -Force -ErrorAction SilentlyContinue
        }
    }
    return $ZipPath
}

function Publish-Poe2LogicalRestoreZip {
    param([Parameter(Mandatory = $true)][string]$Source)

    $Published = Copy-Poe2FileAtomically -Source $Source -Destination $RestoreOutZip
    if (-not $NoInstall) {
        New-Item -ItemType Directory -Force -Path $PersistentRestoreDir | Out-Null
        $Published = Copy-Poe2FileAtomically -Source $RestoreOutZip -Destination $PersistentLogicalRestoreZip
    }
    Assert-Poe2LogicalRestoreManifest -ZipPath $Published -InstallInfo $InstallInfo | Out-Null
    return $Published
}

function New-Poe2ScopedLogicalRestoreZip {
    param(
        [Parameter(Mandatory = $true)][string]$SourceZip,
        [Parameter(Mandatory = $true)][string]$OutputZip,
        [string]$BaselineKind = "validated-migration"
    )

    $TempDir = Join-Path $env:TEMP ([string]::Concat("poe2_scope_restore_", [Guid]::NewGuid().ToString("N")))
    try {
        New-Item -ItemType Directory -Force -Path $TempDir | Out-Null
        $BaseItems = Join-Path $TempDir "baseitemtypes.datc64"
        $Words = Join-Path $TempDir "words.datc64"
        $EndgameMaps = Join-Path $TempDir "endgamemaps.datc64"
        Extract-RestoreBaseItems -RestoreZip $SourceZip -OutputDat $BaseItems
        if (Test-ZipEntryExists -ZipPath $SourceZip -EntryName $TcWordsPath) {
            Extract-RestoreWords -RestoreZip $SourceZip -OutputWords $Words
        }
        if (Test-ZipEntryExists -ZipPath $SourceZip -EntryName $InstallInfo.TcEndgameMapsPath) {
            Extract-RestoreEndgameMaps -RestoreZip $SourceZip -OutputEndgameMaps $EndgameMaps
        }
        New-BaseItemZip -SourceDat $BaseItems -SourceWords $Words -SourceEndgameMaps $EndgameMaps -OutputZip $OutputZip
        Add-Poe2LogicalRestoreManifest -ZipPath $OutputZip -BaselineKind $BaselineKind | Out-Null
        return (Resolve-Path -LiteralPath $OutputZip).Path
    }
    finally {
        if (Test-Path -LiteralPath $TempDir -PathType Container) {
            Remove-Item -LiteralPath $TempDir -Recurse -Force -ErrorAction SilentlyContinue
        }
    }
}

function Restore-CleanPatchSources {
    param([Parameter(Mandatory = $true)][string]$RestoreZip)

    Write-Step "还原干净补丁底板"
    Extract-RestoreBaseItems -RestoreZip $RestoreZip -OutputDat $TcBaseItems

    if ($SupportsUniqueWords) {
        if (Test-ZipEntryExists -ZipPath $RestoreZip -EntryName $TcWordsPath) {
            Extract-RestoreWords -RestoreZip $RestoreZip -OutputWords $TcWords
        }
        elseif ((Test-Path -LiteralPath $TcWords -PathType Leaf) -and -not (Test-WordsLookPatched $TcWords)) {
            Write-Host "还原包缺少 Words，当前提取的 Words 已确认干净，将作为底板。" -ForegroundColor Yellow
        }
        else {
            throw "缺少可用的干净 Words.datc64，无法保证按补丁范围清理旧传奇价格。请先运行一键还原或修复游戏文件后再更新。"
        }
    }

    if ($PatchIslandRumourHintsEnabled) {
        if (Test-ZipEntryExists -ZipPath $RestoreZip -EntryName $InstallInfo.TcEndgameMapsPath) {
            Extract-RestoreEndgameMaps -RestoreZip $RestoreZip -OutputEndgameMaps $TcEndgameMaps
        }
        elseif ((Test-Path -LiteralPath $TcEndgameMaps -PathType Leaf) -and -not (Test-EndgameMapsLookPatched $TcEndgameMaps)) {
            Write-Host "还原包缺少 EndgameMaps，当前提取的 EndgameMaps 已确认干净，将作为底板。" -ForegroundColor Yellow
        }
        else {
            throw "缺少可用的干净 EndgameMaps.datc64，无法生成岛屿传言提示。请先运行一键还原或修复游戏文件后再更新。"
        }
    }
}

function New-BaseItemZip {
    param(
        [string]$SourceDat,
        [string]$SourceWords = "",
        [string]$SourceEndgameMaps = "",
        [string]$OutputZip
    )

    Assert-File $SourceDat $InstallInfo.TcBaseItemsPath
    if (-not [string]::IsNullOrWhiteSpace($SourceWords) -and (Test-Path -LiteralPath $SourceWords -PathType Leaf) -and (Test-WordsLookPatched $SourceWords)) {
        throw "检测到 Words.datc64 已包含物价补丁标记，拒绝用它创建还原包。"
    }
    if (-not [string]::IsNullOrWhiteSpace($SourceEndgameMaps) -and (Test-Path -LiteralPath $SourceEndgameMaps -PathType Leaf) -and (Test-EndgameMapsLookPatched $SourceEndgameMaps)) {
        throw "检测到 EndgameMaps.datc64 已包含岛屿传言提示，拒绝用它创建还原包。"
    }

    $OutputZip = [System.IO.Path]::GetFullPath($OutputZip)
    $OutputDir = Split-Path -Parent $OutputZip
    New-Item -ItemType Directory -Force -Path $OutputDir | Out-Null
    $TempZip = Join-Path $OutputDir ([string]::Concat(".", (Split-Path -Leaf $OutputZip), ".new-", [Guid]::NewGuid().ToString("N"), ".tmp"))

    Add-Type -AssemblyName System.IO.Compression
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    try {
        $Archive = [System.IO.Compression.ZipFile]::Open($TempZip, [System.IO.Compression.ZipArchiveMode]::Create)
        try {
            [System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile(
                $Archive,
                $SourceDat,
                $InstallInfo.TcBaseItemsPath,
                [System.IO.Compression.CompressionLevel]::Optimal
            ) | Out-Null
            if (-not [string]::IsNullOrWhiteSpace($SourceWords) -and (Test-Path -LiteralPath $SourceWords -PathType Leaf)) {
                [System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile(
                    $Archive,
                    $SourceWords,
                    $TcWordsPath,
                    [System.IO.Compression.CompressionLevel]::Optimal
                ) | Out-Null
            }
            if (-not [string]::IsNullOrWhiteSpace($SourceEndgameMaps) -and (Test-Path -LiteralPath $SourceEndgameMaps -PathType Leaf)) {
                [System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile(
                    $Archive,
                    $SourceEndgameMaps,
                    $InstallInfo.TcEndgameMapsPath,
                    [System.IO.Compression.CompressionLevel]::Optimal
                ) | Out-Null
            }
        }
        finally {
            $Archive.Dispose()
        }
        Get-Poe2ZipEntryCrc32Map -Path $TempZip | Out-Null
        Move-Poe2FileAtomically -Source $TempZip -Destination $OutputZip | Out-Null
    }
    finally {
        if (Test-Path -LiteralPath $TempZip -PathType Leaf) {
            Remove-Item -LiteralPath $TempZip -Force -ErrorAction SilentlyContinue
        }
    }
}

function Test-ZipEntryExists {
    param(
        [string]$ZipPath,
        [string]$EntryName
    )

    if (-not (Test-Path -LiteralPath $ZipPath -PathType Leaf)) {
        return $false
    }

    Add-Type -AssemblyName System.IO.Compression
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $Archive = [System.IO.Compression.ZipFile]::OpenRead($ZipPath)
    try {
        return ($null -ne $Archive.GetEntry($EntryName.Replace("\", "/")))
    }
    finally {
        $Archive.Dispose()
    }
}

function Update-ZipEntryFromFile {
    param(
        [string]$ZipPath,
        [string]$SourceDat,
        [string]$EntryName
    )

    Assert-File $SourceDat $EntryName
    $EntryName = $EntryName.Replace("\", "/")
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $ZipPath) | Out-Null

    Add-Type -AssemblyName System.IO.Compression
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $ZipPath = [System.IO.Path]::GetFullPath($ZipPath)
    $ZipDir = Split-Path -Parent $ZipPath
    $TempZip = Join-Path $ZipDir ([string]::Concat(".", (Split-Path -Leaf $ZipPath), ".update-", [Guid]::NewGuid().ToString("N"), ".tmp"))
    try {
        $Mode = if (Test-Path -LiteralPath $ZipPath -PathType Leaf) {
            [System.IO.File]::Copy($ZipPath, $TempZip, $false)
            [System.IO.Compression.ZipArchiveMode]::Update
        }
        else {
            [System.IO.Compression.ZipArchiveMode]::Create
        }
        $Archive = [System.IO.Compression.ZipFile]::Open($TempZip, $Mode)
        try {
            $OldEntry = if ($Mode -eq [System.IO.Compression.ZipArchiveMode]::Update) {
                $Archive.GetEntry($EntryName)
            }
            else {
                $null
            }
            if ($null -ne $OldEntry) {
                $OldEntry.Delete()
            }
            [System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile(
                $Archive,
                $SourceDat,
                $EntryName,
                [System.IO.Compression.CompressionLevel]::Optimal
            ) | Out-Null
        }
        finally {
            $Archive.Dispose()
        }
        Get-Poe2ZipEntryCrc32Map -Path $TempZip | Out-Null
        Move-Poe2FileAtomically -Source $TempZip -Destination $ZipPath | Out-Null
    }
    finally {
        if (Test-Path -LiteralPath $TempZip -PathType Leaf) {
            Remove-Item -LiteralPath $TempZip -Force -ErrorAction SilentlyContinue
        }
    }
}

function Merge-ExistingBundlePatchEntries {
    param(
        [Parameter(Mandatory = $true)][string]$ZipPath,
        [Parameter(Mandatory = $true)][string[]]$ExcludeEntries
    )

    if ($GameMode -ne "Bundles2") {
        return
    }

    $LibDir = Join-Path $Bundles2Paths.Bundles2Dir "LibGGPK3"
    if (-not (Test-Path -LiteralPath $LibDir -PathType Container)) {
        return
    }

    Resolve-BundleExtractor
    $TempDir = Join-Path $env:TEMP ([string]::Concat("poe2_preserve_bundle_patch_", [Guid]::NewGuid().ToString("N")))
    $ListPath = Join-Path $TempDir "libggpk3-files.tsv"
    $RequestListPath = Join-Path $TempDir "preserve-files.txt"
    $ExtractDir = Join-Path $TempDir "extracted"
    $ListLog = Join-Path $TempDir "list.log"
    $ExtractLog = Join-Path $TempDir "extract.log"
    $Exclude = @{}
    foreach ($Entry in $ExcludeEntries) {
        if (-not [string]::IsNullOrWhiteSpace($Entry)) {
            $Exclude[$Entry.Replace("\", "/").ToLowerInvariant()] = $true
        }
    }

    try {
        New-Item -ItemType Directory -Force -Path $TempDir | Out-Null
        Write-Host "正在扫描已有 Bundles2 增量补丁（大型索引通常需要 15-30 秒）..." -ForegroundColor Yellow
        $ListRun = Invoke-Poe2NativeCommand -FilePath $BundledBundleExtractorExe -ArgumentList @("--list", $Bundles2Paths.IndexBin, $ListPath, "LibGGPK3/") -LogPath $ListLog
        if ($ListRun.ExitCode -ne 0 -or -not (Test-Path -LiteralPath $ListPath -PathType Leaf)) {
            throw "列出现有 Bundles2 增量补丁失败。为避免覆盖并丢失其它补丁，本次已中止。日志：$ListLog"
        }

        Add-Type -AssemblyName System.IO.Compression
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        $ExistingZipEntries = @{}
        if (Test-Path -LiteralPath $ZipPath -PathType Leaf) {
            $ReadArchive = [System.IO.Compression.ZipFile]::OpenRead($ZipPath)
            try {
                foreach ($ZipEntry in $ReadArchive.Entries) {
                    $ExistingZipEntries[$ZipEntry.FullName.Replace("\", "/").ToLowerInvariant()] = $true
                }
            }
            finally {
                $ReadArchive.Dispose()
            }
        }

        $Rows = @(Import-Csv -LiteralPath $ListPath -Delimiter "`t" -Encoding UTF8)
        $EntriesToPreserve = New-Object System.Collections.Generic.List[string]
        foreach ($Row in $Rows) {
            $EntryName = ([string]$Row.path).Replace("\", "/")
            if ([string]::IsNullOrWhiteSpace($EntryName)) {
                continue
            }
            if ($Exclude.ContainsKey($EntryName.ToLowerInvariant())) {
                continue
            }
            if ($ExistingZipEntries.ContainsKey($EntryName.ToLowerInvariant())) {
                continue
            }

            $EntriesToPreserve.Add($EntryName)
        }

        if ($EntriesToPreserve.Count -eq 0) {
            Write-Host "没有需要合并的其它 Bundles2 增量补丁。" -ForegroundColor DarkGray
            return
        }

        New-Item -ItemType Directory -Force -Path $ExtractDir | Out-Null
        [System.IO.File]::WriteAllLines(
            $RequestListPath,
            $EntriesToPreserve.ToArray(),
            (New-Object System.Text.UTF8Encoding($false))
        )
        Write-Host "发现 $($EntriesToPreserve.Count) 个其它增量文件，正在批量读取（索引只加载一次）..." -ForegroundColor Yellow
        $BatchRun = Invoke-Poe2NativeCommand -FilePath $BundledBundleExtractorExe -ArgumentList @("--extract-list", $Bundles2Paths.IndexBin, $RequestListPath, $ExtractDir) -LogPath $ExtractLog
        $BatchExitCode = $BatchRun.ExitCode
        if ($BatchExitCode -ne 0) {
            throw "批量读取已有 Bundles2 增量文件失败。为避免覆盖并丢失其它补丁，本次已中止。退出码：$BatchExitCode；日志：$ExtractLog"
        }
        $MissingExtractedEntries = New-Object System.Collections.Generic.List[string]
        for ($Index = 0; $Index -lt $EntriesToPreserve.Count; $Index++) {
            $OutFile = Join-Path $ExtractDir ([string]::Format("{0:D6}.bin", $Index))
            if (-not (Test-Path -LiteralPath $OutFile -PathType Leaf)) {
                $MissingExtractedEntries.Add($EntriesToPreserve[$Index])
            }
        }
        if ($MissingExtractedEntries.Count -gt 0) {
            throw "批量读取已有 Bundles2 增量文件不完整，缺少 $($MissingExtractedEntries.Count) 个文件。为避免覆盖并丢失其它补丁，本次已中止。日志：$ExtractLog"
        }

        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $ZipPath) | Out-Null
        $ZipMode = if (Test-Path -LiteralPath $ZipPath -PathType Leaf) {
            [System.IO.Compression.ZipArchiveMode]::Update
        }
        else {
            [System.IO.Compression.ZipArchiveMode]::Create
        }
        $PatchArchive = [System.IO.Compression.ZipFile]::Open($ZipPath, $ZipMode)
        $Merged = 0
        try {
            for ($Index = 0; $Index -lt $EntriesToPreserve.Count; $Index++) {
                $EntryName = $EntriesToPreserve[$Index]
                $OutFile = Join-Path $ExtractDir ([string]::Format("{0:D6}.bin", $Index))
                [System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile(
                    $PatchArchive,
                    $OutFile,
                    $EntryName,
                    [System.IO.Compression.CompressionLevel]::Optimal
                ) | Out-Null
                $Merged += 1
                if (($Merged % 25) -eq 0 -or $Index -eq ($EntriesToPreserve.Count - 1)) {
                    Write-Host "合并已有增量补丁：$Merged/$($EntriesToPreserve.Count)" -ForegroundColor DarkGray
                }
            }
        }
        finally {
            $PatchArchive.Dispose()
        }

        if ($Merged -gt 0) {
            Write-Host "已合并保留现有 Bundles2 增量补丁文件 $Merged 个。" -ForegroundColor Green
        }
    }
    finally {
        Remove-Poe2TempPath -Path $TempDir
    }
}

function Assert-Bundles2PatchApplied {
    param(
        [Parameter(Mandatory = $true)][string]$ZipPath,
        [Parameter(Mandatory = $true)][string[]]$EntryNames,
        [string]$IndexPath = "",
        [switch]$RequireCleanPriceLayer
    )

    if ([string]::IsNullOrWhiteSpace($IndexPath)) {
        $IndexPath = $Bundles2Paths.IndexBin
    }

    Resolve-BundleExtractor
    Add-Type -AssemblyName System.IO.Compression
    Add-Type -AssemblyName System.IO.Compression.FileSystem

    $EntriesToVerify = New-Object System.Collections.Generic.List[string]
    $Seen = @{}
    $Archive = [System.IO.Compression.ZipFile]::OpenRead($ZipPath)
    try {
        foreach ($Name in $EntryNames) {
            if ([string]::IsNullOrWhiteSpace($Name)) {
                continue
            }
            $Normalized = $Name.Replace("\", "/")
            $Key = $Normalized.ToLowerInvariant()
            if ($Seen.ContainsKey($Key)) {
                continue
            }
            if ($null -ne $Archive.GetEntry($Normalized)) {
                $Seen[$Key] = $true
                $EntriesToVerify.Add($Normalized)
            }
        }
    }
    finally {
        $Archive.Dispose()
    }

    if ($EntriesToVerify.Count -eq 0) {
        throw "Bundles2 patch verification failed. No target entries were found in patch zip: $ZipPath"
    }

    $TempDir = Join-Path $env:TEMP ([string]::Concat("poe2_verify_bundle_patch_", [Guid]::NewGuid().ToString("N")))
    $RequestListPath = Join-Path $TempDir "verify-files.txt"
    $ExtractDir = Join-Path $TempDir "extracted"
    $VerifyLog = Join-Path $TempDir "verify.log"
    try {
        New-Item -ItemType Directory -Force -Path $ExtractDir | Out-Null
        [System.IO.File]::WriteAllLines(
            $RequestListPath,
            $EntriesToVerify.ToArray(),
            (New-Object System.Text.UTF8Encoding($false))
        )
        $VerifyRun = Invoke-Poe2NativeCommand -FilePath $BundledBundleExtractorExe -ArgumentList @("--extract-list", $IndexPath, $RequestListPath, $ExtractDir) -LogPath $VerifyLog
        $VerifyExitCode = $VerifyRun.ExitCode
        if ($VerifyExitCode -ne 0) {
            throw "Bundles2 patch verification failed. Extractor exit code: $VerifyExitCode. Log: $VerifyLog"
        }

        $Archive = [System.IO.Compression.ZipFile]::OpenRead($ZipPath)
        try {
            for ($Index = 0; $Index -lt $EntriesToVerify.Count; $Index++) {
                $EntryName = $EntriesToVerify[$Index]
                $ActualPath = Join-Path $ExtractDir ([string]::Format("{0:D6}.bin", $Index))
                if (-not (Test-Path -LiteralPath $ActualPath -PathType Leaf)) {
                    throw "Bundles2 patch verification failed. Extracted target is missing: $EntryName. Log: $VerifyLog"
                }

                $ZipEntry = $Archive.GetEntry($EntryName)
                if ($null -eq $ZipEntry) {
                    throw "Bundles2 patch verification failed. Patch entry disappeared: $EntryName"
                }
                $ActualInfo = Get-Item -LiteralPath $ActualPath
                if ($ActualInfo.Length -ne $ZipEntry.Length) {
                    throw "Bundles2 patch verification failed. Size mismatch: $EntryName"
                }

                $Sha = [System.Security.Cryptography.SHA256]::Create()
                $EntryStream = $ZipEntry.Open()
                try {
                    $ExpectedHash = [System.BitConverter]::ToString($Sha.ComputeHash($EntryStream)).Replace("-", "")
                }
                finally {
                    $EntryStream.Dispose()
                    $Sha.Dispose()
                }
                $ActualHash = (Get-FileHash -LiteralPath $ActualPath -Algorithm SHA256).Hash
                if ($ActualHash -ne $ExpectedHash) {
                    throw "Bundles2 patch verification failed. Content mismatch: $EntryName"
                }

                if ($RequireCleanPriceLayer) {
                    if ($EntryName -eq $InstallInfo.TcBaseItemsPath -and (Test-BaseItemsLookPatched $ActualPath)) {
                        throw "清理迁移校验失败：BaseItemTypes.datc64 仍包含物价补丁标记。"
                    }
                    if ($EntryName -eq $TcWordsPath -and (Test-WordsLookPatched $ActualPath)) {
                        throw "清理迁移校验失败：Words.datc64 的当前有效行仍包含物价补丁标记。"
                    }
                    if ($EntryName -eq $InstallInfo.TcEndgameMapsPath -and (Test-EndgameMapsLookPatched $ActualPath)) {
                        throw "清理迁移校验失败：EndgameMaps.datc64 仍包含岛屿传言提示。"
                    }
                }
            }
        }
        finally {
            $Archive.Dispose()
        }

        Write-Host "已校验 Bundles2 中的 $($EntriesToVerify.Count) 个补丁文件。" -ForegroundColor Green
    }
    finally {
        Remove-Poe2TempPath -Path $TempDir
    }
}

function Update-RestoreZipEntry {
    param(
        [string]$ZipPath,
        [string]$SourceDat,
        [string]$EntryName
    )

    Assert-File $SourceDat "clean BaseItemTypes.datc64"
    if (Test-BaseItemsLookPatched $SourceDat) {
        throw "检测到 BaseItemTypes.datc64 已包含物价补丁标记，拒绝用它刷新还原包。"
    }

    Update-ZipEntryFromFile -ZipPath $ZipPath -SourceDat $SourceDat -EntryName $EntryName
}

function Get-ExtractedBaseItemsPathForEntry {
    param([string]$EntryName)

    return (Join-Path $LatestDir ("data\" + ($EntryName -replace '/', '_')))
}

function Update-IntlRestoreZipFromExtractedBaseItems {
    param([string]$ZipPath)

    if ([bool]$InstallInfo.IsChina -or [string]$InstallInfo.InstallKind -like "CN-*") {
        return $ZipPath
    }

    $EntryNames = Get-Poe2KnownBaseItemsPaths

    $Updated = 0
    foreach ($EntryName in $EntryNames) {
        $ExtractedDat = Get-ExtractedBaseItemsPathForEntry $EntryName
        if (-not (Test-Path -LiteralPath $ExtractedDat -PathType Leaf)) {
            continue
        }
        if (Test-BaseItemsLookPatched $ExtractedDat) {
            Write-Warning "跳过还原包条目刷新：该文件已包含补丁标记。条目：$EntryName"
            continue
        }
        Update-RestoreZipEntry -ZipPath $ZipPath -SourceDat $ExtractedDat -EntryName $EntryName
        $Updated += 1

        $WordsEntryName = Get-Poe2WordsPathFromBaseItemsPath -BaseItemsPath $EntryName
        $ExtractedWords = Get-ExtractedBaseItemsPathForEntry $WordsEntryName
        if (Test-Path -LiteralPath $ExtractedWords -PathType Leaf) {
            if (Test-WordsLookPatched $ExtractedWords) {
                Write-Warning "跳过 Words 还原条目刷新：该文件已包含补丁标记。条目：$WordsEntryName"
            }
            else {
                Update-ZipEntryFromFile -ZipPath $ZipPath -SourceDat $ExtractedWords -EntryName $WordsEntryName
                $Updated += 1
            }
        }

        $EndgameMapsEntryName = Get-Poe2EndgameMapsPathFromBaseItemsPath -BaseItemsPath $EntryName
        $ExtractedEndgameMaps = Get-ExtractedBaseItemsPathForEntry $EndgameMapsEntryName
        if (Test-Path -LiteralPath $ExtractedEndgameMaps -PathType Leaf) {
            if (Test-EndgameMapsLookPatched $ExtractedEndgameMaps) {
                Write-Warning "跳过 EndgameMaps 还原条目刷新：该文件已包含岛屿传言提示。条目：$EndgameMapsEntryName"
                continue
            }
            Update-ZipEntryFromFile -ZipPath $ZipPath -SourceDat $ExtractedEndgameMaps -EntryName $EndgameMapsEntryName
            $Updated += 1
        }
    }

    if ($Updated -gt 0) {
        Write-Host "已用当前干净游戏数据刷新 $Updated 个还原包条目。" -ForegroundColor Green
    }
    return (Resolve-Path -LiteralPath $ZipPath).Path
}

function New-BaseItemZipFromPhysicalRestore {
    param([string]$OutputZip)

    if ($GameMode -ne "Bundles2") {
        return $null
    }

    foreach ($Candidate in (Get-PhysicalRestoreZipCandidates)) {
        if (-not (Test-PhysicalRestoreZipUsable $Candidate)) {
            continue
        }

        $TempDir = Join-Path $env:TEMP ([string]::Concat("poe2_physical_restore_", [Guid]::NewGuid().ToString("N")))
        try {
            Add-Type -AssemblyName System.IO.Compression
            Add-Type -AssemblyName System.IO.Compression.FileSystem
            [System.IO.Compression.ZipFile]::ExtractToDirectory($Candidate, $TempDir)

            $TempIndex = Join-Path $TempDir "Bundles2\_.index.bin"
            $TempDat = Join-Path $TempDir "BaseItemTypes.datc64"
            $TempWords = Join-Path $TempDir "Words.datc64"
            $TempEndgameMaps = Join-Path $TempDir "EndgameMaps.datc64"
            $ExtractLog = Join-Path $TempDir "extract.log"
            Assert-File $TempIndex "physical restore Bundles2 _.index.bin"
            Resolve-BundleExtractor

            $ExtractRun = Invoke-Poe2NativeCommand -FilePath $BundledBundleExtractorExe -ArgumentList @($TempIndex, $InstallInfo.TcBaseItemsPath, $TempDat) -LogPath $ExtractLog
            if ($ExtractRun.ExitCode -ne 0) {
                Write-Warning "忽略真实还原包：提取 BaseItemTypes 失败。文件：$Candidate；日志：$ExtractLog"
                continue
            }

            if (Test-BaseItemsLookPatched $TempDat) {
                Write-Warning "忽略真实还原包：提取出的 BaseItemTypes 已包含补丁标记。文件：$Candidate"
                continue
            }

            if ($SupportsUniqueWords) {
                $ExtractRun = Invoke-Poe2NativeCommand -FilePath $BundledBundleExtractorExe -ArgumentList @($TempIndex, $TcWordsPath, $TempWords) -LogPath $ExtractLog
                if ($ExtractRun.ExitCode -ne 0) {
                    Write-Warning "忽略真实还原包：提取 Words 失败。文件：$Candidate；日志：$ExtractLog"
                    continue
                }
                if (Test-WordsLookPatched $TempWords) {
                    Write-Warning "忽略真实还原包：提取出的 Words 已包含补丁标记。文件：$Candidate"
                    continue
                }
            }

            if ($PatchIslandRumourHintsEnabled) {
                $ExtractRun = Invoke-Poe2NativeCommand -FilePath $BundledBundleExtractorExe -ArgumentList @($TempIndex, $InstallInfo.TcEndgameMapsPath, $TempEndgameMaps) -LogPath $ExtractLog
                if ($ExtractRun.ExitCode -ne 0) {
                    Write-Warning "忽略真实还原包：提取 EndgameMaps 失败。文件：$Candidate；日志：$ExtractLog"
                    continue
                }
                if (Test-EndgameMapsLookPatched $TempEndgameMaps) {
                    Write-Warning "忽略真实还原包：提取出的 EndgameMaps 已包含岛屿传言提示。文件：$Candidate"
                    continue
                }
            }

            New-BaseItemZip -SourceDat $TempDat -SourceWords $TempWords -SourceEndgameMaps $TempEndgameMaps -OutputZip $OutputZip
            return (Resolve-Path -LiteralPath $OutputZip).Path
        }
        finally {
            Remove-Poe2TempPath -Path $TempDir
        }
    }

    return $null
}

function New-PhysicalRestoreZip {
    param(
        [string]$OutputZip,
        [string]$SourceBundles2Dir = "",
        [ValidateSet("byte-exact-prepatch", "semantic-clean-migration")]
        [string]$BaselineKind = "byte-exact-prepatch",
        $WritePrecondition = $null
    )

    if ($GameMode -ne "Bundles2") {
        return $null
    }

    # Extraction/building can take minutes; close the race with the earlier preflight.
    Assert-Poe2GameFilesAvailable -Poe2Dir $Poe2Dir -IndexPath $Bundles2Paths.IndexBin
    if ($null -eq $WritePrecondition) {
        $WritePrecondition = Get-Poe2Bundles2MutationFingerprint -Bundles2Dir $Bundles2Paths.Bundles2Dir
    }
    else {
        Assert-Poe2Bundles2MutationFingerprintCurrent `
            -Expected $WritePrecondition `
            -Bundles2Dir $Bundles2Paths.Bundles2Dir | Out-Null
    }

    $BackupBundles2Dir = $Bundles2Paths.Bundles2Dir
    if (-not [string]::IsNullOrWhiteSpace($SourceBundles2Dir)) {
        $BackupBundles2Dir = (Resolve-Path -LiteralPath $SourceBundles2Dir).Path
    }

    $OutputZip = [System.IO.Path]::GetFullPath($OutputZip)
    $OutputDir = Split-Path -Parent $OutputZip
    New-Item -ItemType Directory -Force -Path $OutputDir | Out-Null
    $TempZip = Join-Path $OutputDir ([string]::Concat(".", (Split-Path -Leaf $OutputZip), ".new-", [Guid]::NewGuid().ToString("N"), ".tmp"))

    $BackupSources = New-Object System.Collections.Generic.List[object]
    foreach ($Relative in @(
        "_.index.bin",
        "_.index.high.bin",
        "_.index.low.bin",
        ".index.dbg"
    )) {
        $Source = Join-Path $BackupBundles2Dir $Relative
        if (Test-Path -LiteralPath $Source -PathType Leaf) {
            $BackupSources.Add([pscustomobject]@{
                    Source = $Source
                    Entry = "Bundles2/" + ($Relative -replace '\\', '/')
                })
        }
    }
    if (-not ($BackupSources | Where-Object { $_.Entry -eq "Bundles2/_.index.bin" } | Select-Object -First 1)) {
        throw "无法创建真实还原包：Bundles2/_.index.bin 不存在。"
    }

    $LibDir = Join-Path $BackupBundles2Dir "LibGGPK3"
    if (Test-Path -LiteralPath $LibDir -PathType Container) {
        $Bundles2Prefix = [System.IO.Path]::GetFullPath($BackupBundles2Dir).TrimEnd(
            [System.IO.Path]::DirectorySeparatorChar,
            [System.IO.Path]::AltDirectorySeparatorChar
        ) + [System.IO.Path]::DirectorySeparatorChar
        foreach ($File in @(Get-ChildItem -LiteralPath $LibDir -Recurse -File -ErrorAction Stop | Sort-Object FullName)) {
            $Relative = $File.FullName.Substring($Bundles2Prefix.Length).Replace("\", "/")
            $BackupSources.Add([pscustomobject]@{
                    Source = $File.FullName
                    Entry = "Bundles2/" + $Relative
                })
        }
    }

    $BaseFingerprint = Get-Poe2PhysicalBaseFingerprint -Poe2Dir $Poe2Dir
    $RestoreFiles = New-Object System.Collections.Generic.List[object]
    Add-Type -AssemblyName System.IO.Compression
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    try {
        $Archive = [System.IO.Compression.ZipFile]::Open($TempZip, [System.IO.Compression.ZipArchiveMode]::Create)
        try {
            foreach ($Item in $BackupSources) {
                $SourceInfo = Get-Item -LiteralPath $Item.Source -ErrorAction Stop
                $Sha256 = Get-Poe2Sha256Hex -Path $SourceInfo.FullName
                $Crc32 = Get-Poe2FileCrc32Hex -Path $SourceInfo.FullName
                [System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile(
                    $Archive,
                    $SourceInfo.FullName,
                    [string]$Item.Entry,
                    [System.IO.Compression.CompressionLevel]::Optimal
                ) | Out-Null
                $RestoreFiles.Add([pscustomobject][ordered]@{
                        path = [string]$Item.Entry
                        length = [long]$SourceInfo.Length
                        sha256 = $Sha256
                        crc32 = $Crc32
                    })
            }

            $Manifest = [ordered]@{
                kind = "poe2-price-patch-physical-restore"
                version = 2
                created_at = (Get-Date).ToUniversalTime().ToString("o", [System.Globalization.CultureInfo]::InvariantCulture)
                install_kind = $InstallInfo.InstallKind
                target_path = $InstallInfo.TcBaseItemsPath
                mode = $GameMode
                baseline_kind = $BaselineKind
                base_fingerprint = $BaseFingerprint
                write_precondition = $WritePrecondition
                restore_files = $RestoreFiles.ToArray()
                note = if ($BaselineKind -eq "semantic-clean-migration") {
                    "A clean price-layer baseline synthesized offline from the current Bundles2 state. Other compatible patches are preserved."
                }
                else {
                    "Restore these byte-exact pre-patch Bundles2 files only while the official base fingerprint still matches."
                }
            }
            $ManifestJson = $Manifest | ConvertTo-Json -Depth 8
            $ManifestEntry = $Archive.CreateEntry("manifest.json", [System.IO.Compression.CompressionLevel]::Optimal)
            $Writer = New-Object System.IO.StreamWriter($ManifestEntry.Open(), [System.Text.UTF8Encoding]::new($false))
            try {
                $Writer.Write($ManifestJson)
            }
            finally {
                $Writer.Dispose()
            }
        }
        finally {
            $Archive.Dispose()
        }

        Assert-Poe2PhysicalRestoreZip -Path $TempZip -Poe2Dir $Poe2Dir -InstallInfo $InstallInfo | Out-Null
        Assert-Poe2Bundles2MutationFingerprintCurrent `
            -Expected $WritePrecondition `
            -Bundles2Dir $Bundles2Paths.Bundles2Dir | Out-Null
        if ($env:POE2_PATCH_TEST_FAIL_PHYSICAL_ZIP -eq "before-replace") {
            throw "Injected physical restore ZIP generation failure before atomic replace."
        }
        Move-Poe2FileAtomically -Source $TempZip -Destination $OutputZip | Out-Null
    }
    finally {
        if (Test-Path -LiteralPath $TempZip -PathType Leaf) {
            Remove-Item -LiteralPath $TempZip -Force -ErrorAction SilentlyContinue
        }
    }

    return (Resolve-Path -LiteralPath $OutputZip).Path
}

function New-CleanPhysicalRestoreZipFromPatchedSources {
    param([Parameter(Mandatory = $true)][string]$OutputZip)

    if ($GameMode -ne "Bundles2") {
        return $null
    }

    # Legacy releases could write a price layer without leaving a durable
    # physical backup.  Rebuild a semantically clean baseline entirely in a
    # sandbox: clean only markers owned by this tool, apply that clean layer to
    # a copied index/LibGGPK3 state, verify live rows, and package the sandbox.
    # The real game is not written anywhere in this function.
    $TempRoot = Join-Path $env:TEMP ([string]::Concat("poe2_clean_restore_migration_", [Guid]::NewGuid().ToString("N")))
    $CleanupOutDir = Join-Path $TempRoot "clean-layer"
    $CleanPatchZip = Join-Path $TempRoot "clean-price-layer.zip"
    $CleanBaseItems = Join-Path $CleanupOutDir "baseitemtypes.clean.datc64"
    $CleanWords = Join-Path $CleanupOutDir "words.clean.datc64"
    $CleanEndgameMaps = Join-Path $CleanupOutDir "endgamemaps.clean.datc64"
    $CleanupReport = Join-Path $CleanupOutDir "cleanup.report.json"
    $CleanupLog = Join-Path $CleanupOutDir "cleanup.log"
    $SandboxBundles2 = Join-Path $TempRoot "sandbox\Bundles2"

    try {
        New-Item -ItemType Directory -Force -Path $CleanupOutDir | Out-Null
        Write-Host "未找到旧版真实还原包，正在离线清理旧物价层并构建安全迁移基线..." -ForegroundColor Yellow

        $Python = Ensure-PythonRequests -RepoRoot $RepoRoot
        $CleanupArgs = @(
            (Join-Path $CodeToolsRoot "build_poe2scout_price_patch.py"),
            "--patch-scope", "none",
            "--fallback-price-sources", "none",
            "--en-baseitems", $EnBaseItems,
            "--tc-baseitems", $TcBaseItems,
            "--out-dir", $CleanupOutDir,
            "--output-zip", $CleanPatchZip,
            "--patch-script", (Join-Path $CodeToolsRoot "poe2_name_price_patch.py"),
            "--mode", "append",
            "--patched-dat", $CleanBaseItems,
            "--report", $CleanupReport,
            "--game-path", $InstallInfo.TcBaseItemsPath,
            "--no-uniques",
            # Tablet layers are independent of patch-scope; a restore baseline must disable both.
            "--no-tablet-prices",
            "--no-tablet-affixes",
            "--strict-feature-cleanup"
        )
        if ($SupportsUniqueWords -and (Test-Path -LiteralPath $TcWords -PathType Leaf)) {
            $CleanupArgs += @(
                "--tc-words", $TcWords,
                "--patched-words", $CleanWords,
                "--words-game-path", $TcWordsPath
            )
        }

        $CleanupResult = Invoke-Poe2Python -Python $Python -ArgumentList $CleanupArgs
        $CleanupResult.Text | Out-File -LiteralPath $CleanupLog -Encoding UTF8
        if ($CleanupResult.ExitCode -ne 0) {
            throw "清理旧 BaseItemTypes/Words 物价标记失败。退出码：$($CleanupResult.ExitCode)；日志：$CleanupLog"
        }

        $EndgameWasPatched = $false
        if (Test-Path -LiteralPath $TcEndgameMaps -PathType Leaf) {
            $EndgameWasPatched = Test-EndgameMapsLookPatched $TcEndgameMaps
        }
        if ($EndgameWasPatched) {
            $EndgameCleanup = Invoke-Poe2Python -Python $Python -ArgumentList @(
                (Join-Path $CodeToolsRoot "poe2_island_rumour_patch.py"),
                "clean",
                "--source", $TcEndgameMaps,
                "--output-zip", $CleanPatchZip,
                "--patched-dat", $CleanEndgameMaps,
                "--game-path", $InstallInfo.TcEndgameMapsPath,
                "--report", (Join-Path $CleanupOutDir "endgamemaps-cleanup.report.json")
            )
            $EndgameCleanup.Text | Out-File -LiteralPath $CleanupLog -Encoding UTF8 -Append
            if ($EndgameCleanup.ExitCode -ne 0) {
                throw "清理旧 EndgameMaps 岛屿提示失败。退出码：$($EndgameCleanup.ExitCode)；日志：$CleanupLog"
            }
        }
        Assert-File $CleanPatchZip "clean price-layer migration zip"

        Write-Host "正在创建 Bundles2 离线沙盒，不会修改真实游戏文件..." -ForegroundColor Yellow
        $MigrationWritePrecondition = Get-Poe2Bundles2MutationFingerprint -Bundles2Dir $Bundles2Paths.Bundles2Dir
        New-Item -ItemType Directory -Force -Path $SandboxBundles2 | Out-Null
        foreach ($Relative in @("_.index.bin", "_.index.high.bin", "_.index.low.bin", ".index.dbg")) {
            $Source = Join-Path $Bundles2Paths.Bundles2Dir $Relative
            if (Test-Path -LiteralPath $Source -PathType Leaf) {
                Copy-Item -LiteralPath $Source -Destination (Join-Path $SandboxBundles2 $Relative) -Force
            }
        }
        Assert-File (Join-Path $SandboxBundles2 "_.index.bin") "sandbox Bundles2 _.index.bin"
        $SourceLibDir = Join-Path $Bundles2Paths.Bundles2Dir "LibGGPK3"
        if (Test-Path -LiteralPath $SourceLibDir -PathType Container) {
            Copy-Item -LiteralPath $SourceLibDir -Destination $SandboxBundles2 -Recurse -Force
        }

        $SandboxIndex = Join-Path $SandboxBundles2 "_.index.bin"
        $UsePatchBundleDll = Test-Path -LiteralPath $BundledBundlePatchDll -PathType Leaf
        $PatchBundleExe = $BundledBundlePatchExe
        if (-not $UsePatchBundleDll -and -not (Test-Path -LiteralPath $PatchBundleExe -PathType Leaf)) {
            $PatchBundleExe = Join-Path $CodeToolsRoot "PatchBundle3.exe"
        }
        if (-not $UsePatchBundleDll -and -not (Test-Path -LiteralPath $PatchBundleExe -PathType Leaf)) {
            throw "Missing PatchBundle3.dll or PatchBundle3.exe: $BundledBundlePatchDll"
        }

        Push-Location -LiteralPath $BundledInstallerDir
        try {
            if ($UsePatchBundleDll) {
                $PatchResult = Invoke-DotNet8 -Dotnet $Dotnet -ArgumentList @($BundledBundlePatchDll, $SandboxIndex, $CleanPatchZip) -InputText "" -Quiet
                $PatchOutput = $PatchResult.Lines
                $PatchExitCode = $PatchResult.ExitCode
            }
            else {
                $PatchRun = Invoke-Poe2NativeCommand -FilePath $PatchBundleExe -ArgumentList @($SandboxIndex, $CleanPatchZip)
                $PatchOutput = $PatchRun.Lines
                $PatchExitCode = $PatchRun.ExitCode
            }
        }
        finally {
            Pop-Location
        }
        $PatchOutput | ForEach-Object { Write-Host $_ }
        if ($PatchExitCode -ne 0 -or (Test-ToolOutputFailure -Text ($PatchOutput | Out-String) -ExtraNeedles @("FileNotFound", "Could not load"))) {
            throw "PatchBundle3 离线清理迁移失败。退出码：$PatchExitCode"
        }

        Assert-Bundles2PatchApplied -ZipPath $CleanPatchZip -EntryNames @(
            $InstallInfo.TcBaseItemsPath,
            $TcWordsPath,
            $InstallInfo.TcEndgameMapsPath
        ) -IndexPath $SandboxIndex -RequireCleanPriceLayer

        $Created = New-PhysicalRestoreZip `
            -OutputZip $OutputZip `
            -SourceBundles2Dir $SandboxBundles2 `
            -BaselineKind "semantic-clean-migration" `
            -WritePrecondition $MigrationWritePrecondition
        Assert-Poe2PhysicalRestoreZip -Path $Created -Poe2Dir $Poe2Dir -InstallInfo $InstallInfo | Out-Null
        Write-Host "已从旧补丁状态构建并验证干净迁移基线。" -ForegroundColor Green
        return $Created
    }
    finally {
        Remove-Poe2TempPath -Path $TempRoot
    }
}

function Copy-PhysicalRestoreZipAtomically {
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
        Assert-Poe2PhysicalRestoreZip -Path $TempCopy -Poe2Dir $Poe2Dir -InstallInfo $InstallInfo | Out-Null
        Move-Poe2FileAtomically -Source $TempCopy -Destination $DestinationFull | Out-Null
    }
    finally {
        if (Test-Path -LiteralPath $TempCopy -PathType Leaf) {
            Remove-Item -LiteralPath $TempCopy -Force -ErrorAction SilentlyContinue
        }
    }
    return (Resolve-Path -LiteralPath $DestinationFull).Path
}

function Publish-PhysicalRestoreZip {
    param([Parameter(Mandatory = $true)][string]$Source)

    $OutputCopy = Copy-PhysicalRestoreZipAtomically `
        -Source $Source `
        -Destination $PhysicalRestoreOutZip
    if (-not [string]::IsNullOrWhiteSpace($PersistentPhysicalRestoreZip)) {
        return Copy-PhysicalRestoreZipAtomically `
            -Source $OutputCopy `
            -Destination $PersistentPhysicalRestoreZip
    }
    return $OutputCopy
}

function Ensure-PhysicalRestoreZip {
    param([bool]$SourceLooksPatched)
    $HashFile = {
        param([string]$Path)
        $Algorithm = [System.Security.Cryptography.SHA256]::Create()
        try { $Stream = [System.IO.File]::OpenRead($Path); try { $Bytes = $Algorithm.ComputeHash($Stream) } finally { $Stream.Dispose() } }
        finally { $Algorithm.Dispose() }
        return [pscustomobject]@{ Hash = ([BitConverter]::ToString($Bytes) -replace '-', '') }
    }

    if ($GameMode -ne "Bundles2") {
        return ""
    }

    if (-not $SourceLooksPatched) {
        Write-Host "正在用当前 Bundles2 状态刷新真实还原包..." -ForegroundColor Yellow
        $Created = New-PhysicalRestoreZip -OutputZip $PhysicalRestoreOutZip
        if ([string]::IsNullOrWhiteSpace($Created) -or -not (Test-PhysicalRestoreZipUsable $Created)) {
            throw "创建真实还原包失败：$PhysicalRestoreOutZip"
        }

        return Publish-PhysicalRestoreZip -Source $Created
    }

    $UsableCandidates = New-Object System.Collections.Generic.List[string]
    foreach ($Candidate in (Get-PhysicalRestoreZipCandidates)) {
        if (Test-PhysicalRestoreZipUsable $Candidate) {
            $UsableCandidates.Add((Resolve-Path -LiteralPath $Candidate).Path)
        }
    }

    if ($UsableCandidates.Count -gt 0) {
        # A restore ZIP describes the clean rollback baseline.  Its original
        # write_precondition describes the state before the first install and
        # therefore cannot match after PatchBundle3 has successfully written a
        # price layer.  Bind the immutable ZIP to the post-install state in a
        # separate durable record so repeat updates can distinguish our own
        # previous write from an unrelated concurrent/third-party mutation.
        $InstalledState = Get-Bundles2InstalledState
        if ($null -ne $InstalledState) {
            $StateCandidates = @($UsableCandidates | Where-Object {
                    $CandidateHash = (& $HashFile $_).Hash
                    $CandidateHash.Equals([string]$InstalledState.restore_zip_sha256, [System.StringComparison]::OrdinalIgnoreCase)
                })
            if ($StateCandidates.Count -gt 0) {
                $Selected = @($StateCandidates | Sort-Object { (Get-Item -LiteralPath $_).LastWriteTimeUtc } -Descending)[0]
                if (Test-Bundles2InstalledStateCurrent -State $InstalledState -RestoreZip $Selected) {
                    return Publish-PhysicalRestoreZip -Source $Selected
                }
                Write-Warning "上次安装后 Bundles2 又发生了变化，将基于当前状态刷新安全还原基线：$script:LastBundles2InstalledStateError"
            }
            else {
                Write-Warning "上次安装状态绑定的真实还原包已不存在，将基于当前状态刷新安全还原基线。"
            }
        }

        # Compatibility for a freshly-created v2 backup before its first
        # install.  Old releases did not write the durable post-install state;
        # their stale precondition must be migrated instead of being treated as
        # a fatal concurrent file-count change.
        $CurrentCandidates = New-Object System.Collections.Generic.List[string]
        foreach ($Candidate in $UsableCandidates) {
            try {
                $Manifest = Assert-Poe2PhysicalRestoreZip -Path $Candidate -Poe2Dir $Poe2Dir -InstallInfo $InstallInfo
                if ($null -ne $Manifest.write_precondition) {
                    Assert-Poe2Bundles2MutationFingerprintCurrent `
                        -Expected $Manifest.write_precondition `
                        -Bundles2Dir $Bundles2Paths.Bundles2Dir | Out-Null
                    $CurrentCandidates.Add($Candidate)
                }
            }
            catch {
                # The ZIP itself was already validated above.  A stale write
                # precondition is handled by the offline clean migration below.
            }
        }
        if ($CurrentCandidates.Count -gt 0) {
            $CandidatesByHash = @($CurrentCandidates | Group-Object { (& $HashFile $_).Hash })
            if ($CandidatesByHash.Count -gt 1) {
                $CandidateList = [string]::Join("；", $CurrentCandidates.ToArray())
                throw "找到多个内容不同、但都匹配当前写入前状态的真实还原包，无法安全判断应使用哪一个：$CandidateList"
            }
            $Selected = @($CurrentCandidates | Sort-Object { (Get-Item -LiteralPath $_).LastWriteTimeUtc } -Descending)[0]
            return Publish-PhysicalRestoreZip -Source $Selected
        }

        Write-Warning "检测到旧版真实还原包的写入前指纹已过期，正在离线重建当前安全还原基线。"
    }

    $Reason = if ([string]::IsNullOrWhiteSpace($script:LastPhysicalRestoreZipError)) { "未找到可用文件" } else { $script:LastPhysicalRestoreZipError }
    try {
        $Migrated = New-CleanPhysicalRestoreZipFromPatchedSources -OutputZip $PhysicalRestoreOutZip
        if ([string]::IsNullOrWhiteSpace($Migrated) -or -not (Test-PhysicalRestoreZipUsable $Migrated)) {
            throw "迁移函数没有生成可验证的真实还原包。"
        }
        return Publish-PhysicalRestoreZip -Source $Migrated
    }
    catch {
        throw "缺少与当前游戏底板匹配的安全真实还原包（$Reason），自动清理迁移也失败：$($_.Exception.Message)。真实游戏文件尚未被修改。请让 Steam/Epic/WeGame 验证或修复游戏文件后再运行一键更新。"
    }
}

function New-CleanLogicalRestoreZipFromPatchedSources {
    param([Parameter(Mandatory = $true)][string]$OutputZip)

    $TempRoot = Join-Path $env:TEMP ([string]::Concat("poe2_logical_restore_migration_", [Guid]::NewGuid().ToString("N")))
    $CleanZip = Join-Path $TempRoot "clean-logical.zip"
    $CleanBaseItems = Join-Path $TempRoot "baseitemtypes.clean.datc64"
    $CleanWords = Join-Path $TempRoot "words.clean.datc64"
    $CleanEndgameMaps = Join-Path $TempRoot "endgamemaps.clean.datc64"
    try {
        New-Item -ItemType Directory -Force -Path $TempRoot | Out-Null
        Write-Host "正在只清理本工具写入的价格/岛屿标记，生成当前客户端专属还原基线..." -ForegroundColor Yellow
        $Python = Ensure-PythonRequests -RepoRoot $RepoRoot
        $Args = @(
            (Join-Path $CodeToolsRoot "build_poe2scout_price_patch.py"),
            "--patch-scope", "none",
            "--fallback-price-sources", "none",
            "--en-baseitems", $SourceDatForLogicalMigration,
            "--tc-baseitems", $SourceDatForLogicalMigration,
            "--out-dir", $TempRoot,
            "--output-zip", $CleanZip,
            "--patch-script", (Join-Path $CodeToolsRoot "poe2_name_price_patch.py"),
            "--mode", "append",
            "--patched-dat", $CleanBaseItems,
            "--report", (Join-Path $TempRoot "cleanup.report.json"),
            "--game-path", $InstallInfo.TcBaseItemsPath,
            "--no-uniques",
            "--no-tablet-prices",
            "--no-tablet-affixes",
            "--strict-feature-cleanup"
        )
        if ($SupportsUniqueWords -and (Test-Path -LiteralPath $TcWords -PathType Leaf)) {
            $Args += @(
                "--tc-words", $TcWords,
                "--patched-words", $CleanWords,
                "--words-game-path", $TcWordsPath
            )
        }
        $Result = Invoke-Poe2Python -Python $Python -ArgumentList $Args
        if ($Result.ExitCode -ne 0) {
            throw "清理当前 BaseItemTypes/Words 失败，退出码：$($Result.ExitCode)。$($Result.Text)"
        }
        Assert-File $CleanBaseItems "clean migrated BaseItemTypes"
        if (Test-BaseItemsLookPatched $CleanBaseItems) {
            throw "清理后的 BaseItemTypes 仍包含价格标记。"
        }
        if (-not (Test-BaseItemsCompatible $CleanBaseItems $SourceDatForLogicalMigration)) {
            throw "清理后的 BaseItemTypes 结构与当前游戏不兼容。"
        }
        if ($SupportsUniqueWords -and (Test-Path -LiteralPath $CleanWords -PathType Leaf) -and (Test-WordsLookPatched $CleanWords)) {
            throw "清理后的 Words 仍包含价格标记。"
        }

        if (Test-Path -LiteralPath $TcEndgameMaps -PathType Leaf) {
            if (Test-EndgameMapsLookPatched $TcEndgameMaps) {
                $EndgameResult = Invoke-Poe2Python -Python $Python -ArgumentList @(
                    (Join-Path $CodeToolsRoot "poe2_island_rumour_patch.py"),
                    "clean",
                    "--source", $TcEndgameMaps,
                    "--output-zip", $CleanZip,
                    "--patched-dat", $CleanEndgameMaps,
                    "--game-path", $InstallInfo.TcEndgameMapsPath,
                    "--report", (Join-Path $TempRoot "endgamemaps-cleanup.report.json")
                )
                if ($EndgameResult.ExitCode -ne 0) {
                    throw "清理当前 EndgameMaps 失败，退出码：$($EndgameResult.ExitCode)。"
                }
            }
            else {
                Update-ZipEntryFromFile -ZipPath $CleanZip -SourceDat $TcEndgameMaps -EntryName $InstallInfo.TcEndgameMapsPath
            }
        }
        if ((Test-ZipEntryExists -ZipPath $CleanZip -EntryName $InstallInfo.TcEndgameMapsPath)) {
            Extract-RestoreEndgameMaps -RestoreZip $CleanZip -OutputEndgameMaps $CleanEndgameMaps
        }

        Add-Poe2LogicalRestoreManifest -ZipPath $CleanZip -BaselineKind "semantic-clean-migration" | Out-Null
        Copy-Poe2FileAtomically -Source $CleanZip -Destination $OutputZip | Out-Null
        Assert-Poe2LogicalRestoreManifest -ZipPath $OutputZip -InstallInfo $InstallInfo | Out-Null
        return (Resolve-Path -LiteralPath $OutputZip).Path
    }
    finally {
        if (Test-Path -LiteralPath $TempRoot -PathType Container) {
            Remove-Item -LiteralPath $TempRoot -Recurse -Force -ErrorAction SilentlyContinue
        }
    }
}

function Ensure-RestoreZip {
    param([string]$SourceDat, [hashtable]$InspectedLayers)

    $script:SourceDatForLogicalMigration = $SourceDat

    New-Item -ItemType Directory -Force -Path $RestoreOutDir | Out-Null
    $SourceWordsAvailable = $SupportsUniqueWords -and (Test-Path -LiteralPath $TcWords -PathType Leaf)
    $SourceEndgameMapsAvailable = Test-Path -LiteralPath $TcEndgameMaps -PathType Leaf
    if ($null -eq $InspectedLayers) {
        $SourceBaseItemsLooksPatched = Test-BaseItemsLookPatched $SourceDat
        $SourceWordsLooksPatched = $SourceWordsAvailable -and (Test-WordsLookPatched $TcWords)
        $SourceEndgameMapsLooksPatched = $SourceEndgameMapsAvailable -and (Test-EndgameMapsLookPatched $TcEndgameMaps)
    }
    else {
        $SourceBaseItemsLooksPatched = $InspectedLayers.Base
        $SourceWordsLooksPatched = $InspectedLayers.Words
        $SourceEndgameMapsLooksPatched = $InspectedLayers.Maps
    }
    $SourceLooksPatched = $SourceBaseItemsLooksPatched -or $SourceWordsLooksPatched -or $SourceEndgameMapsLooksPatched

    # A freshly applied localization patch can keep the same DAT structure as
    # an older backup while changing names and hints. Clean current resources
    # are the new baseline; reuse a backup only while our own layer is present.
    $RestoreCandidates = @()
    if ($SourceLooksPatched -and -not $RebuildLogicalBaseline) {
        $RestoreCandidates = @(Get-RestoreZipCandidates)
    }
    foreach ($Candidate in $RestoreCandidates) {
        if (Test-Path -LiteralPath $Candidate -PathType Leaf) {
            if (-not (Test-RestoreZipUsable -Path $Candidate -ReferenceDat $SourceDat)) {
                Write-Warning "忽略不可用或已过期的还原包：$Candidate"
                continue
            }
            $ResolvedCandidate = (Resolve-Path -LiteralPath $Candidate).Path
            $StrictScopedCandidate = $true
            try {
                Assert-Poe2LogicalRestoreManifest -ZipPath $ResolvedCandidate -InstallInfo $InstallInfo | Out-Null
            }
            catch {
                $StrictScopedCandidate = $false
            }
            $HasRequiredWords = (-not $SupportsUniqueWords) -or (Test-RestoreZipWordsUsable $ResolvedCandidate)
            $HasRequiredEndgameMaps = (-not $SourceEndgameMapsAvailable) -or `
                (Test-ZipEntryExists -ZipPath $ResolvedCandidate -EntryName $InstallInfo.TcEndgameMapsPath)
            if ($StrictScopedCandidate -and $HasRequiredWords -and $HasRequiredEndgameMaps) {
                $TabletRestoreWork = Join-Path $RestoreOutDir (".tablet-restore-" + [Guid]::NewGuid().ToString("N") + ".zip")
                try {
                    Copy-Poe2FileAtomically -Source $ResolvedCandidate -Destination $TabletRestoreWork | Out-Null
                    Add-Poe2LogicalRestoreManifest -ZipPath $TabletRestoreWork -BaselineKind "validated-tablet-cleanup" | Out-Null
                    return Publish-Poe2LogicalRestoreZip -Source $TabletRestoreWork
                }
                finally { Remove-Item -LiteralPath $TabletRestoreWork -Force -ErrorAction SilentlyContinue }
            }
            $CandidateWork = Join-Path $RestoreOutDir ([string]::Concat(".", $RestoreZipName, ".candidate-", [Guid]::NewGuid().ToString("N"), ".tmp"))
            $ScopedWork = Join-Path $RestoreOutDir ([string]::Concat(".", $RestoreZipName, ".scoped-", [Guid]::NewGuid().ToString("N"), ".tmp"))
            try {
                [System.IO.File]::Copy($ResolvedCandidate, $CandidateWork, $false)
                if ($SupportsUniqueWords -and -not (Test-RestoreZipWordsUsable $CandidateWork)) {
                    if ($SourceWordsAvailable -and -not $SourceWordsLooksPatched) {
                        Update-ZipEntryFromFile -ZipPath $CandidateWork -SourceDat $TcWords -EntryName $TcWordsPath
                    }
                    elseif ($SourceWordsLooksPatched) {
                        Write-Warning "忽略缺少干净 Words 的还原包：$Candidate"
                        continue
                    }
                    else {
                        Write-Warning "还原包缺少 Words，且当前没有可用的 Words 文件：$Candidate"
                    }
                }
                if ($SourceEndgameMapsAvailable -and -not (Test-ZipEntryExists -ZipPath $CandidateWork -EntryName $InstallInfo.TcEndgameMapsPath)) {
                    if (-not $SourceEndgameMapsLooksPatched) {
                        Update-ZipEntryFromFile -ZipPath $CandidateWork -SourceDat $TcEndgameMaps -EntryName $InstallInfo.TcEndgameMapsPath
                    }
                    else {
                        Write-Warning "忽略缺少干净 EndgameMaps 的还原包：$Candidate"
                        continue
                    }
                }
                New-Poe2ScopedLogicalRestoreZip -SourceZip $CandidateWork -OutputZip $ScopedWork `
                    -BaselineKind $(if (Test-Poe2LegacyRestorePatchZipName -Path $Candidate) { "legacy-validated-migration" } else { "validated-copy" }) | Out-Null
                if (-not (Test-RestoreZipUsable -Path $ScopedWork -ReferenceDat $SourceDat)) {
                    Write-Warning "忽略补全后仍不可用的还原包：$Candidate"
                    continue
                }
                if ($SupportsUniqueWords -and -not (Test-RestoreZipWordsUsable $ScopedWork)) {
                    Write-Warning "忽略补全后仍缺少干净 Words 的还原包：$Candidate"
                    continue
                }
                return Publish-Poe2LogicalRestoreZip -Source $ScopedWork
            }
            finally {
                foreach ($TempZip in @($CandidateWork, $ScopedWork)) {
                    if (Test-Path -LiteralPath $TempZip -PathType Leaf) {
                        Remove-Item -LiteralPath $TempZip -Force -ErrorAction SilentlyContinue
                    }
                }
            }
        }
    }

    if (-not $SourceLooksPatched) {
        Write-Host "正在用当前干净 BaseItemTypes/Words 刷新固定还原包..." -ForegroundColor Yellow
        $CleanTcWords = ""
        if ($SourceWordsAvailable -and -not $SourceWordsLooksPatched) {
            $CleanTcWords = $TcWords
        }
        $CleanTcEndgameMaps = ""
        if ($SourceEndgameMapsAvailable -and -not $SourceEndgameMapsLooksPatched) {
            $CleanTcEndgameMaps = $TcEndgameMaps
        }
        $RestoreBuildTemp = Join-Path $RestoreOutDir ([string]::Concat(".", $RestoreZipName, ".build-", [Guid]::NewGuid().ToString("N"), ".tmp"))
        try {
            New-BaseItemZip -SourceDat $SourceDat -SourceWords $CleanTcWords -SourceEndgameMaps $CleanTcEndgameMaps -OutputZip $RestoreBuildTemp
            Add-Poe2LogicalRestoreManifest -ZipPath $RestoreBuildTemp -BaselineKind "clean-game-files" | Out-Null
            if (-not (Test-RestoreZipUsable -Path $RestoreBuildTemp -ReferenceDat $SourceDat)) {
                throw "新建还原包的 BaseItemTypes 校验失败。"
            }
            if (-not [string]::IsNullOrWhiteSpace($CleanTcWords) -and -not (Test-RestoreZipWordsUsable $RestoreBuildTemp)) {
                throw "新建还原包的 Words 校验失败。"
            }
            $PublishedRestore = Publish-Poe2LogicalRestoreZip -Source $RestoreBuildTemp
        }
        finally {
            if (Test-Path -LiteralPath $RestoreBuildTemp -PathType Leaf) {
                Remove-Item -LiteralPath $RestoreBuildTemp -Force -ErrorAction SilentlyContinue
            }
        }
        return $PublishedRestore
    }

    $PhysicalBaseItemZip = New-BaseItemZipFromPhysicalRestore -OutputZip $RestoreOutZip
    if (-not [string]::IsNullOrWhiteSpace($PhysicalBaseItemZip)) {
        Add-Poe2LogicalRestoreManifest -ZipPath $PhysicalBaseItemZip -BaselineKind "physical-restore-extraction" | Out-Null
        return Publish-Poe2LogicalRestoreZip -Source $PhysicalBaseItemZip
    }

    try {
        $Migrated = New-CleanLogicalRestoreZipFromPatchedSources -OutputZip $RestoreOutZip
        return Publish-Poe2LogicalRestoreZip -Source $Migrated
    }
    catch {
        throw "当前文件已包含补丁且专属基线缺失；自动清理迁移也无法通过严格校验：$($_.Exception.Message)。为避免损坏游戏，已拒绝写入。请通过游戏平台校验/修复后重试。"
    }
}

function Resolve-BundleExtractor {
    if (-not (Test-Path -LiteralPath $BundledBundleExtractorExe -PathType Leaf)) {
        $script:BundledBundleExtractorExe = Join-Path $BundledInstallerDir "BundleExtractor\BundleExtractor.exe"
    }
    if (-not (Test-Path -LiteralPath $BundledBundleExtractorExe -PathType Leaf)) {
        $script:BundledBundleExtractorExe = Join-Path $CodeToolsRoot "BundleExtractor\BundleExtractor.exe"
    }
    if (-not (Test-Path -LiteralPath $BundledBundleExtractorExe -PathType Leaf)) {
        throw "Missing BundleExtractor.exe: $BundledBundleExtractorExe"
    }

    if (-not (Test-Path -LiteralPath $BundledOodleDll -PathType Leaf)) {
        $script:BundledOodleDll = Join-Path $BundledInstallerDir "BundleExtractor\oo2core.dll"
    }
    if (-not (Test-Path -LiteralPath $BundledOodleDll -PathType Leaf)) {
        $script:BundledOodleDll = Join-Path $CodeToolsRoot "BundleExtractor\oo2core.dll"
    }
    if (-not (Test-Path -LiteralPath $BundledOodleDll -PathType Leaf)) {
        throw "Missing oo2core.dll: $BundledOodleDll"
    }

    $ExtractorDir = Split-Path -Parent $BundledBundleExtractorExe
    $ExtractorOodle = Join-Path $ExtractorDir "oo2core.dll"
    if (-not (Test-Path -LiteralPath $ExtractorOodle -PathType Leaf) -and (Test-Path -LiteralPath $BundledOodleDll -PathType Leaf)) {
        Copy-Item -LiteralPath $BundledOodleDll -Destination $ExtractorOodle -Force
    }
}

function Test-PricePatchZipCompatible {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$ReferenceDat,
        [switch]$ThrowOnFailure
    )

    $TempDat = Join-Path $env:TEMP ([string]::Concat("poe2_cached_patch_", [Guid]::NewGuid().ToString("N"), ".datc64"))
    Add-Type -AssemblyName System.IO.Compression
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    try {
        Assert-File $Path "待校验物价补丁"
        Get-Poe2ZipEntryCrc32Map -Path $Path | Out-Null
        $TabletValidation = Invoke-Poe2Python -Python (Ensure-PythonRequests -RepoRoot $RepoRoot) -ArgumentList @(
            (Join-Path $CodeToolsRoot "poe2_tablet_refs.py"), $Path, "--validate"
        ) -Quiet -RetryReadOnly
        if ($TabletValidation.ExitCode -ne 0) {
            throw "碑牌资源校验失败（退出码 $($TabletValidation.ExitCode)）：$($TabletValidation.Text)"
        }
        $Archive = [System.IO.Compression.ZipFile]::OpenRead($Path)
        try {
            $Entry = $Archive.GetEntry($InstallInfo.TcBaseItemsPath)
            if ($null -eq $Entry -or $Entry.Length -le 1048576) {
                throw "补丁缺少有效的 BaseItemTypes 条目：$($InstallInfo.TcBaseItemsPath)"
            }
            [System.IO.Compression.ZipFileExtensions]::ExtractToFile($Entry, $TempDat, $true)
        }
        finally {
            $Archive.Dispose()
        }
        if (-not (Test-BaseItemsCompatible -LeftDat $TempDat -RightDat $ReferenceDat)) {
            throw "补丁与当前 BaseItemTypes 结构不兼容。"
        }
        return $true
    }
    catch {
        if ($ThrowOnFailure) { throw }
        Write-Warning "补丁兼容性检查失败：$($_.Exception.Message)"
        return $false
    }
    finally {
        if (Test-Path -LiteralPath $TempDat -PathType Leaf) {
            Remove-Item -LiteralPath $TempDat -Force -ErrorAction SilentlyContinue
        }
    }
}

function New-CorePricePatchFromCache {
    param(
        [Parameter(Mandatory = $true)][string]$CacheZip,
        [Parameter(Mandatory = $true)][string]$OutputZip
    )

    $TempDat = Join-Path $env:TEMP ([string]::Concat("poe2_cached_core_", [Guid]::NewGuid().ToString("N"), ".datc64"))
    Add-Type -AssemblyName System.IO.Compression
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    try {
        $Archive = [System.IO.Compression.ZipFile]::OpenRead($CacheZip)
        try {
            $Entry = $Archive.GetEntry(([string]$InstallInfo.TcBaseItemsPath).Replace("\", "/"))
            if ($null -eq $Entry) {
                throw "缓存补丁缺少当前 BaseItemTypes 条目。"
            }
            [System.IO.Compression.ZipFileExtensions]::ExtractToFile($Entry, $TempDat, $true)
        }
        finally {
            $Archive.Dispose()
        }
        # Matching row layouts alone cannot prove that localized strings still
        # belong to this client. Never replace newer text with an older cached DAT.
        if ($TcBaseItems -and -not $NoInstall -and -not $NoOpenTool) {
            $CurrentBaseHash = Get-Poe2Sha256Hex -Path $TcBaseItems
            if ($CurrentBaseHash -ne (Get-Poe2Sha256Hex -Path $TempDat)) {
                $ProofPath = [IO.Path]::ChangeExtension($CacheZip, ".summary.json")
                $Proof = Get-Content -LiteralPath $ProofPath -Raw -Encoding UTF8 | ConvertFrom-Json
                if ($Proof.source_base_sha256 -ne $CurrentBaseHash -or
                    $Proof.cached_zip_sha256 -ne (Get-Poe2Sha256Hex -Path $CacheZip)) {
                    throw "缓存的基础数据与本次提取不同，保留当前游戏资源。"
                }
            }
        }
        # A cached Words or EndgameMaps table may come from an older game build.
        # Repackage only the structurally checked BaseItemTypes layer so a
        # degraded update never overwrites the user's current optional tables.
        New-BaseItemZip -SourceDat $TempDat -OutputZip $OutputZip
        $English = ""
        if ($EnBaseItems -ne $TcBaseItems -and (Test-Path -LiteralPath $EnBaseItems -PathType Leaf)) {
            $English = $EnBaseItems
        }
        Invoke-Poe2TabletReferenceCleanup -Python (Ensure-PythonRequests -RepoRoot $RepoRoot) `
            -ScriptPath (Join-Path $CodeToolsRoot "poe2_tablet_refs.py") -ZipPath $OutputZip -English $English
        return (Resolve-Path -LiteralPath $OutputZip).Path
    }
    finally {
        if (Test-Path -LiteralPath $TempDat -PathType Leaf) {
            Remove-Item -LiteralPath $TempDat -Force -ErrorAction SilentlyContinue
        }
    }
}

function Write-JsonAtomically {
    param(
        [Parameter(Mandatory = $true)]$Value,
        [Parameter(Mandatory = $true)][string]$Path
    )

    $FullPath = [System.IO.Path]::GetFullPath($Path)
    $Directory = Split-Path -Parent $FullPath
    New-Item -ItemType Directory -Force -Path $Directory | Out-Null
    $TempPath = Join-Path $Directory ([string]::Concat(".", (Split-Path -Leaf $FullPath), ".json-", [Guid]::NewGuid().ToString("N"), ".tmp"))
    try {
        $Json = $Value | ConvertTo-Json -Depth 20
        $Utf8NoBom = New-Object System.Text.UTF8Encoding($false)
        [System.IO.File]::WriteAllText($TempPath, $Json, $Utf8NoBom)
        Move-Poe2FileAtomically -Source $TempPath -Destination $FullPath | Out-Null
    }
    finally {
        if (Test-Path -LiteralPath $TempPath -PathType Leaf) {
            Remove-Item -LiteralPath $TempPath -Force -ErrorAction SilentlyContinue
        }
    }
}

function Get-CoreOnlyPriceBuildArgs {
    param([Parameter(Mandatory = $true)][object[]]$ArgumentList)

    $OptionsWithValues = @(
        "--en-words",
        "--tc-words",
        "--unique-gold-prices",
        "--patched-words",
        "--words-game-path",
        "--poe-ninja-unique-armours-url"
    )
    $Result = New-Object System.Collections.Generic.List[object]
    for ($Index = 0; $Index -lt $ArgumentList.Count; $Index++) {
        $Value = [string]$ArgumentList[$Index]
        if ($Value -in $OptionsWithValues) {
            $Index += 1
            continue
        }
        if ($Value -in @("--no-uniques", "--preserve-words", "--no-tablet-prices", "--no-tablet-affixes", "--no-tablet-affix-colors")) {
            continue
        }
        if ($Value -eq "--patch-scope" -and ($Index + 1) -lt $ArgumentList.Count) {
            $Result.Add($Value)
            $Scope = [string]$ArgumentList[$Index + 1]
            $Result.Add($(if ($Scope -eq "uniques") { "none" } else { $Scope }))
            $Index += 1
            continue
        }
        $Result.Add($ArgumentList[$Index])
    }
    $Result.Add("--no-uniques")
    # Omitting Words arguments alone falls back to the builder's default cache.
    # A core retry must leave every Words resource untouched, including defaults.
    $Result.Add("--preserve-words")
    # Optional tablet requests must not repeat a native failure in the core retry.
    $Result.Add("--no-tablet-prices")
    $Result.Add("--no-tablet-affixes")
    return $Result.ToArray()
}

function Get-TabletLayerStatus {
    param([bool]$Enabled, $Summary)
    if (-not $Enabled) { return "disabled" }
    if ($null -eq $Summary) { return "unknown" }
    $Layer = $Summary.tablet_affixes
    if ($null -eq $Layer) { return "unknown" }
    if ($Layer.status -eq "skipped") { return "unavailable" }
    if ($Layer.status -in @("ok", "partial")) {
        if ($null -ne $Layer.resources -and @($Layer.resources).Count -gt 0) { return "applied" }
        return "unavailable"
    }
    return "unknown"
}

function Get-WholeTabletLayerStatus {
    param([bool]$Enabled, $Summary)
    if (-not $Enabled) { return "disabled" }
    if ($null -eq $Summary -or $null -eq $Summary.whole_tablets) { return "unknown" }
    if ($Summary.whole_tablets.installation_status -eq "applied") { return "applied" }
    return "unavailable"
}

function Publish-PriceBuildStage {
    param(
        [Parameter(Mandatory = $true)][string]$StageDir,
        [Parameter(Mandatory = $true)][string]$DestinationDir
    )

    $StageRoot = (Resolve-Path -LiteralPath $StageDir).Path
    New-Item -ItemType Directory -Force -Path $DestinationDir | Out-Null
    foreach ($File in @(Get-ChildItem -LiteralPath $StageRoot -Recurse -File -ErrorAction Stop)) {
        $Relative = $File.FullName.Substring($StageRoot.Length).TrimStart(
            [System.IO.Path]::DirectorySeparatorChar,
            [System.IO.Path]::AltDirectorySeparatorChar
        )
        $Destination = Join-Path $DestinationDir $Relative
        Copy-Poe2FileAtomically -Source $File.FullName -Destination $Destination | Out-Null
    }
}

function Get-GgpkIndexSnapshot {
    param([Parameter(Mandatory = $true)][string]$Target)
    Resolve-BundleExtractor
    $Digest = @(& $BundledBundleExtractorExe --ggpk-index-sha256 $Target)
    if ($LASTEXITCODE -ne 0 -or $Digest.Count -ne 1 -or $Digest[0] -notmatch '^[0-9A-Fa-f]{64}$') {
        throw "无法读取本次 GGPK 索引指纹，请关闭游戏、等待官方更新结束并检查写入器版本。"
    }
    return [string]$Digest[0]
}

function Stop-Poe2StaleBuild {
    $StaleError = [System.InvalidOperationException]::new("提取后游戏索引发生变化，已取消旧数据写入。")
    $StaleError.Data["Poe2IndexChanged"] = $true
    throw $StaleError
}

function Assert-Poe2BuildIndex {
    if ($NoInstall -or $NoOpenTool) { return }
    if ($GameMode -eq "GGPK") {
        if ((Get-GgpkIndexSnapshot -Target $ContentGgpk) -ne $GgpkBuildSha256) { Stop-Poe2StaleBuild }
    }
    elseif ((Get-Poe2Sha256Hex -Path $Bundles2Paths.IndexBin) -ne $Bundles2BuildSha256) {
        Stop-Poe2StaleBuild
    }
}

function Invoke-Poe2WithFreshIndex {
    param([scriptblock]$BuildAndInstall)

    # A new game version is fine. A ZIP built from a different generation is not.
    # Run each attempt in a new scope under the same game-directory mutex.
    for ($Attempt = 0; $Attempt -lt 2; $Attempt++) {
        try {
            & $BuildAndInstall ($Attempt -gt 0)
            return
        }
        catch {
            if (-not $_.Exception.Data["Poe2IndexChanged"]) { throw }
            if ($Attempt -gt 0) {
                throw "重新提取后游戏索引仍在变化，本次未写入补丁。请等待客户端更新结束并关闭启动器后重试。"
            }
            Write-Warning "游戏索引已更新，正在重新提取当前版本资源并重新生成补丁，不使用旧补丁包。"
        }
    }
}

function Invoke-TabletResourceTool {
    param([string]$Mode, [string]$Target, [string]$ZipPath, [string]$ExpectedIndexSha256)
    Resolve-BundleExtractor
    $ToolArgs = @($Mode, $Target, $ZipPath)
    if ($Mode -eq "--patch-ggpk") {
        $script:GgpkCommittedSha256 = $null
        if ($ExpectedIndexSha256 -notmatch '^[0-9A-Fa-f]{64}$') { throw "缺少 GGPK 索引指纹，拒绝写入。" }
        $ToolArgs += @((Join-Path $PersistentRestoreDir "resource-transaction"), $ExpectedIndexSha256)
    }
    elseif ($Mode -eq "--patch-bundles") {
        $script:Bundles2CommittedSha256 = $null
        if ($ExpectedIndexSha256 -notmatch '^[0-9A-Fa-f]{64}$') { throw "缺少 Bundles2 索引指纹，拒绝写入。" }
        $Transaction = Join-Path (Split-Path -Parent $Target) ".poe2-price-patch\resource-transaction"
        $ToolArgs += @($Transaction, $ExpectedIndexSha256)
    }
    # Windows PowerShell can turn redirected native stderr into a terminating
    # error. Read stdout first so a post-commit verification failure keeps its receipt.
    $ToolOutput = @(& $BundledBundleExtractorExe @ToolArgs)
    $ToolExitCode = $LASTEXITCODE
    foreach ($Line in $ToolOutput) {
        Write-Host $Line
        if ($Mode -eq "--patch-ggpk" -and $Line -cmatch '^GGPK-COMMITTED: ([0-9A-F]{64})$') {
            $script:GgpkCommittedSha256 = $Matches[1]
        }
        if ($Mode -eq "--patch-bundles" -and $Line -cmatch '^BUNDLES-COMMITTED: ([0-9A-F]{64})$') {
            $script:Bundles2CommittedSha256 = $Matches[1]
        }
    }
    if ($ToolExitCode -eq 3 -and $Mode -in @("--patch-ggpk", "--patch-bundles")) {
        Stop-Poe2StaleBuild
    }
    if ($ToolExitCode -ne 0) { throw "资源安装或读回校验失败，退出码：$ToolExitCode" }
}

function Assert-GgpkPatchApplied {
    param([Parameter(Mandatory = $true)][string]$ZipPath)
    Invoke-TabletResourceTool -Mode "--verify-ggpk-zip" -Target $ContentGgpk -ZipPath $ZipPath
}
try {
$PatchScope = Resolve-PatchScope `
    -Requested $PatchScope `
    -InitialPoe2Dir $Poe2Dir `
    -PreferredPoe2Dir $PreferredPoe2Dir
if ($null -ne $script:PatchScopeDialogSelection -and
    -not [string]::IsNullOrWhiteSpace([string]$script:PatchScopeDialogSelection.Poe2Dir)) {
    $Poe2Dir = [string]$script:PatchScopeDialogSelection.Poe2Dir
    $GameDirectorySelectionMode = [string]$script:PatchScopeDialogSelection.PathMode
}
elseif ($Poe2DirWasExplicit) {
    $Poe2Dir = Resolve-Poe2GameDirectorySelection -Mode "manual" -ManualPath $Poe2Dir
    $GameDirectorySelectionMode = "manual"
}
else {
    $Poe2Dir = Resolve-Poe2GameDirectorySelection -Mode "auto" -PreferredRoot $PreferredPoe2Dir
    $GameDirectorySelectionMode = "auto"
}
$script:GameDirectoryMutex = $null
if (-not $SkipGameDirectoryMutex) {
    $script:GameDirectoryMutex = Enter-Poe2GameDirectoryMutex -Poe2Dir $Poe2Dir
}
try {
    Save-Poe2GameDirectory -Poe2Dir $Poe2Dir | Out-Null
}
catch {
    Write-Warning "无法保存最近使用的游戏目录，本次更新仍会继续：$($_.Exception.Message)"
}
$PatchUniqueWordsEnabled = ($PatchScope -in @("all", "uniques"))
$PatchWordsEnabled = $PatchUniqueWordsEnabled -or $TabletPrices
$PatchOrdinaryPriceFetchEnabled = ($PatchScope -in @("all", "currency", "uniques"))
$PatchPriceFetchEnabled = $PatchOrdinaryPriceFetchEnabled -or $TabletPrices -or $TabletAffixPrices
$PatchTabletAffixesEnabled = $TabletAffixPrices
$PatchIslandRumourHintsEnabled = Resolve-IslandRumourHints -Requested:$IslandRumourHints
$InstallInfo = Get-Poe2InstallInfo -Poe2Dir $Poe2Dir
$GameMode = $InstallInfo.Mode
$DisplayLanguageName = Get-DisplayLanguageName $InstallInfo.LanguageName
$ContentGgpk = Join-Path $Poe2Dir "Content.ggpk"
$Bundles2Paths = Get-Bundles2Paths -Poe2Dir $Poe2Dir
$BundledInstallerDir = Join-Path $RepoRoot (Get-Poe2PatchName "InstallerDir")
$BundledPatchDll = Join-Path $BundledInstallerDir "PatchBundledGGPK3.dll"
$BundledPatchRuntimeConfig = Join-Path $BundledInstallerDir "PatchBundledGGPK3.runtimeconfig.json"
$BundledBundlePatchExe = Join-Path $BundledInstallerDir "PatchBundle3.exe"
$BundledBundlePatchDll = Join-Path $BundledInstallerDir "PatchBundle3.dll"
$BundledBundleExtractorExe = Join-Path $PublicToolsRoot "BundleExtractor\BundleExtractor.exe"
$BundledOodleDll = Join-Path $PublicToolsRoot "BundleExtractor\oo2core.dll"
$LatestDir = Join-Path $RepoRoot "output\dat_files_latest"
$ExtractLog = Join-Path $RepoRoot "output\dat_files_latest_extract.log"
$EnBaseItems = Join-Path $LatestDir "data\data_balance_baseitemtypes.datc64"
$TcBaseItems = Join-Path $LatestDir ("data\" + $InstallInfo.LanguageFileSlug)
$EnWords = Join-Path $LatestDir "data\data_balance_words.datc64"
$TcWordsPath = $InstallInfo.TcWordsPath
$TcWords = Join-Path $LatestDir ("data\" + $InstallInfo.WordsFileSlug)
$TcEndgameMaps = Join-Path $LatestDir ("data\" + $InstallInfo.EndgameMapsFileSlug)
$TabletTemplateIt = Join-Path $LatestDir "metadata\items\toweraugments\toweraugment.it"
$TabletTemplateCsd = Join-Path $LatestDir "data\statdescriptions\tablet_stat_descriptions.csd"
$TabletMapCsd = Join-Path $LatestDir "data\statdescriptions\map_stat_descriptions.csd"
$TabletGlobalCsd = Join-Path $LatestDir "data\statdescriptions\stat_descriptions.csd"
$TabletMods = Join-Path $LatestDir "data\data_balance_mods.datc64"
$TabletStats = Join-Path $LatestDir "data\data_balance_stats.datc64"
$TabletTags = Join-Path $LatestDir "data\data_balance_tags.datc64"
$UniqueGoldPrices = Join-Path $LatestDir "data\data_balance_uniquegoldprices.datc64"
$SupportsUniqueWords = Test-Poe2UniqueWordsSupported -WordsPath $TcWordsPath
$OutDir = Join-Path $RepoRoot "output\poe2_price_patch_latest"
$RestoreOutputKey = Get-Poe2PatchOutputKey -Poe2Dir $Poe2Dir
$RestoreOutDir = Join-Path $RepoRoot ("output\restore\" + $RestoreOutputKey)
$RestoreZipName = Get-Poe2FixedRestorePatchZipName -InstallInfo $InstallInfo
$PhysicalRestoreZipName = Get-Poe2FixedPhysicalRestorePatchZipName -InstallInfo $InstallInfo
$RestoreOutZip = Join-Path $RestoreOutDir $RestoreZipName
$PhysicalRestoreOutZip = Join-Path $RestoreOutDir $PhysicalRestoreZipName
$RestorePatchFolderZip = Join-Path $RepoRoot $RestoreZipName
$PhysicalRestorePatchFolderZip = Join-Path $RepoRoot $PhysicalRestoreZipName
$PersistentRestoreDir = Join-Path $Poe2Dir ".poe2-price-patch"
$PersistentLogicalRestoreZip = Join-Path $PersistentRestoreDir $RestoreZipName
$PersistentPhysicalRestoreZip = Join-Path $PersistentRestoreDir $PhysicalRestoreZipName
$RestoreStateKind = ([string]$InstallInfo.InstallKind -replace '[^A-Za-z0-9_-]+', '_')
$RestoreStateLanguage = ([string]$InstallInfo.ConfigLanguage -replace '[^A-Za-z0-9_-]+', '_')
$Bundles2InstalledStatePath = Join-Path $PersistentRestoreDir "bundles2-installed-state_${RestoreStateKind}_${RestoreStateLanguage}.json"
$PricePatchZipName = Get-Poe2PatchName "PricePatchZip"
$PatchZip = Join-Path $OutDir $PricePatchZipName
$PatchedDat = Join-Path $OutDir "baseitemtypes.patched.datc64"
$PatchedWords = Join-Path $OutDir "words.patched.datc64"
$PatchedEndgameMaps = Join-Path $OutDir "endgamemaps.patched.datc64"
$ReportJson = Join-Path $OutDir "price_patch.report.json"
$IslandRumourReportJson = Join-Path $OutDir "island_rumour_patch.report.json"
$SummaryJson = Join-Path $OutDir "summary.json"
$PriceBuildLog = Join-Path $OutDir "price_patch_build.log"
$PriceCacheDir = Join-Path $RepoRoot "output\price_patch_cache"
$EnglishBaseItemsUnavailable = $false
$EnglishWordsUnavailable = $false

Write-Host "POE2 物价补丁更新器 $script:PatchVersion" -ForegroundColor Green
Write-Host "游戏目录：$Poe2Dir"
Write-Host "目录选择：$(if ($GameDirectorySelectionMode -eq 'manual') { '手动选择' } else { '自动识别' })" -ForegroundColor Cyan
Write-Host "补丁目录：$RepoRoot"
Write-Host "检测结果：$($InstallInfo.DisplayName)" -ForegroundColor Cyan
Write-Host "安装模式：$GameMode" -ForegroundColor Cyan
Write-Host "游戏语言：$DisplayLanguageName ($($InstallInfo.ConfigLanguage))" -ForegroundColor Cyan
Write-Host "写入目标：$($InstallInfo.TcBaseItemsPath)" -ForegroundColor Cyan
Write-Host "通货价格补丁：$(if ($PatchScope -in @('all', 'currency')) { '开启' } else { '关闭' })" -ForegroundColor Cyan
Write-Host "传奇装备价格补丁：$(if ($PatchUniqueWordsEnabled) { '开启' } else { '关闭' })" -ForegroundColor Cyan
Write-Host "岛屿传言补丁：$(if ($PatchIslandRumourHintsEnabled) { '开启' } else { '关闭' })" -ForegroundColor Cyan
Write-Host "碑牌价格：$(if ($TabletPrices) { '开启' } else { '关闭' })" -ForegroundColor Cyan
Write-Host "碑牌词缀价格：$(if ($PatchTabletAffixesEnabled) { '开启' } else { '关闭' })" -ForegroundColor Cyan
if ($InstallInfo.LanguageDefaulted) {
    Write-Warning $InstallInfo.LanguageDefaultReason
}
$IsChinaClient = [bool]$InstallInfo.IsChina -or [string]$InstallInfo.InstallKind -like "CN-*"
# Tablets resolve their own current market in the builder. Ordinary season
# discovery must not block an update that only enables independent tablet layers.
if ($PatchOrdinaryPriceFetchEnabled) {
    $SelectedLeague = Resolve-PoePatchLeagueSelection -GameVersion "poe2" `
        -League $League -PoeNinjaLeague $PoeNinjaLeague -PoeCurrencySeason $PoeCurrencySeason `
        -LeagueMode $LeagueMode -LeagueIsCurrent $LeagueIsCurrent -China:$IsChinaClient -TimeoutSeconds 10
    $League = [string]$SelectedLeague.ScoutLeague
    $PoeNinjaLeague = [string]$SelectedLeague.PoeNinjaLeague
    $PoeCurrencySeason = [string]$SelectedLeague.PoeCurrencySeason
    $LeagueIsCurrent = if ($IsChinaClient) { [bool]$SelectedLeague.UseCurrentEndpoint } else { [bool]$SelectedLeague.IsCurrent }
    Write-Host "价格赛季：$(if ($SelectedLeague.Value) { $SelectedLeague.Value } else { '国服当前赛季' })" -ForegroundColor Cyan
    if ($SelectedLeague.DiscoveryFallback) { Write-Warning $SelectedLeague.DiscoveryMessage }
    if ($IsChinaClient -and $PoeNinjaLeague) { Write-Host "国际服补缺参考：$PoeNinjaLeague" -ForegroundColor Cyan }
}
$CanUseSeasonCache = -not $IsChinaClient -or -not [string]::IsNullOrWhiteSpace($PoeCurrencySeason)
$UseChinaPriceSource = $IsChinaClient
$PriceSourceName = if ($UseChinaPriceSource) { "国服 poecurrency.top" }
    elseif ($PoeNinjaLeague) { "poe.ninja" }
    else { "poe2scout" }

Invoke-Poe2WithFreshIndex {
param([bool]$RefreshingIndex)
if ($RefreshingIndex) {
    $CurrentInstall = Get-Poe2InstallInfo -Poe2Dir $Poe2Dir
    if ($CurrentInstall.InstallKind -ne $InstallInfo.InstallKind -or $CurrentInstall.TcBaseItemsPath -ne $InstallInfo.TcBaseItemsPath) {
        throw "客户端类型或语言已经改变，请重新选择客户端后更新。"
    }
}
if ($GameMode -eq "GGPK") {
    Assert-File $ContentGgpk "Content.ggpk"
    if (-not $NoInstall -and -not $NoOpenTool) {
        if ($SkipExtract) { throw "GGPK 写入必须使用本次提取的资源；如需使用旧缓存，请仅生成补丁包。" }
        Assert-Poe2GameFilesAvailable -Poe2Dir $Poe2Dir -IndexPath $ContentGgpk
        $GgpkBuildSha256 = Get-GgpkIndexSnapshot -Target $ContentGgpk
        $RebuildLogicalBaseline = $RefreshingIndex
        $ReceiptPath = Join-Path $PersistentRestoreDir "resource-transaction\manifest.json"
        if (Test-Path -LiteralPath $ReceiptPath -PathType Leaf) {
            try {
                $Receipt = Get-Content -LiteralPath $ReceiptPath -Raw -Encoding UTF8 | ConvertFrom-Json
                $RebuildLogicalBaseline = $Receipt.target -ne $ContentGgpk -or $Receipt.after_sha256 -ne $GgpkBuildSha256
            }
            catch { $RebuildLogicalBaseline = $true }
        }
    }
    Ensure-Poe2GgpkInstallerDependencies `
        -BundledInstallerDir $BundledInstallerDir `
        -FallbackDirectories @((Join-Path $PublicToolsRoot "GGPKExtractor")) | Out-Null
    Assert-File $BundledPatchDll "PatchBundledGGPK3.dll"
    Assert-File $BundledPatchRuntimeConfig "PatchBundledGGPK3.runtimeconfig.json"
}
else {
    Assert-File $Bundles2Paths.IndexBin "Bundles2 _.index.bin"
}
Resolve-BundleExtractor
Assert-File (Join-Path $CodeToolsRoot "build_poe2scout_price_patch.py") "price fetch script"
Assert-File (Join-Path $CodeToolsRoot "poe2_name_price_patch.py") "patch build script"
if ($PatchIslandRumourHintsEnabled) {
    Assert-File (Join-Path $CodeToolsRoot "poe2_island_rumour_patch.py") "island rumour patch script"
}
if ($GameMode -eq "Bundles2" -and -not $NoInstall -and -not $NoOpenTool) {
    # The snapshot must precede extraction and backup, not just the final write.
    if ($SkipExtract) { throw "Bundles2 写入必须使用本次提取的资源；如需使用旧缓存，请仅生成补丁包。" }
    Assert-Poe2GameFilesAvailable -Poe2Dir $Poe2Dir -IndexPath $Bundles2Paths.IndexBin
    $Bundles2WritePrecondition = Get-Poe2Bundles2MutationFingerprint -Bundles2Dir $Bundles2Paths.Bundles2Dir
    $Bundles2BuildSha256 = ($Bundles2WritePrecondition.files | Where-Object { $_.path -eq "_.index.bin" }).sha256
}
$Dotnet = Ensure-DotNet8Runtime -RepoRoot $RepoRoot
if (-not $NoInstall -and -not $NoOpenTool) {
    Stop-LegacyInstallerProcesses
    Remove-LegacyFiles
}
else {
    Write-Host "本次不会写入游戏，已跳过旧安装器终止和游戏目录清理。" -ForegroundColor Yellow
}

$MissingTabletFiles = @()
if (-not $SkipExtract) {
    New-Item -ItemType Directory -Force -Path $LatestDir | Out-Null

    if ($GameMode -eq "GGPK") {
        Write-Step "从 Content.ggpk 按游戏路径批量提取最新资源"
    }
    else {
        Write-Step "使用 BundleExtractor 从 Bundles2 提取最新 BaseItemTypes"
    }

    # GGPK and Bundles2 both use the same exact-path batch extractor. This
    # avoids flattening localized paths such as "traditional chinese" into
    # filenames that an older GGPK extractor may not refresh consistently.
    $DestDir = Join-Path $LatestDir "data"
    New-Item -ItemType Directory -Force -Path $DestDir | Out-Null
    foreach ($Dat in @($EnBaseItems, $TcBaseItems, $EnWords, $TcWords, $TcEndgameMaps, $UniqueGoldPrices)) {
        if (Test-Path -LiteralPath $Dat -PathType Leaf) { Remove-FileIfInside $Dat $LatestDir }
    }

    $ExtractEntries = New-Object System.Collections.Generic.List[object]
    $ExtractEntries.Add([pscustomobject]@{
            Path = $InstallInfo.EnBaseItemsPath
            Destination = $EnBaseItems
            Label = "英文 BaseItemTypes"
            Required = (-not $IsChinaClient)
        })
    $ExtractEntries.Add([pscustomobject]@{
            Path = $InstallInfo.TcBaseItemsPath
            Destination = $TcBaseItems
            Label = "$DisplayLanguageName BaseItemTypes"
            Required = $true
        })
    $ExtractEntries.Add([pscustomobject]@{
            Path = $InstallInfo.TcEndgameMapsPath
            Destination = $TcEndgameMaps
            Label = "$DisplayLanguageName EndgameMaps"
            Required = $PatchIslandRumourHintsEnabled
        })

    if ($SupportsUniqueWords) {
        $ExtractEntries.Add([pscustomobject]@{
                Path = "data/balance/words.datc64"
                Destination = $EnWords
                Label = "英文 Words"
                Required = (-not $IsChinaClient)
            })
        $ExtractEntries.Add([pscustomobject]@{
                Path = $TcWordsPath
                Destination = $TcWords
                Label = "$DisplayLanguageName Words"
                Required = $true
            })
        if ($PatchWordsEnabled) {
            $ExtractEntries.Add([pscustomobject]@{
                    Path = "data/balance/uniquegoldprices.datc64"
                    Destination = $UniqueGoldPrices
                    Label = "UniqueGoldPrices"
                    Required = $true
                })
        }
    }

    # Append optional templates to the same index generation as the core DATs.
    $TabletEntries = @()
    if ($PatchTabletAffixesEnabled) {
        $TabletEntries = @(
            [pscustomobject]@{ Path = "metadata/items/toweraugments/toweraugment.it"; Destination = $TabletTemplateIt; Label = "碑牌模板"; Required = $false },
            [pscustomobject]@{ Path = "data/statdescriptions/tablet_stat_descriptions.csd"; Destination = $TabletTemplateCsd; Label = "碑牌描述"; Required = $false },
            [pscustomobject]@{ Path = "data/statdescriptions/map_stat_descriptions.csd"; Destination = $TabletMapCsd; Label = "地图描述"; Required = $false },
            [pscustomobject]@{ Path = "data/statdescriptions/stat_descriptions.csd"; Destination = $TabletGlobalCsd; Label = "基础描述"; Required = $false },
            [pscustomobject]@{ Path = "data/balance/mods.datc64"; Destination = $TabletMods; Label = "碑牌词缀映射"; Required = $false },
            [pscustomobject]@{ Path = "data/balance/stats.datc64"; Destination = $TabletStats; Label = "词缀属性映射"; Required = $false },
            [pscustomobject]@{ Path = "data/balance/tags.datc64"; Destination = $TabletTags; Label = "碑牌底材标签"; Required = $false }
        )
        foreach ($Entry in $TabletEntries) { $ExtractEntries.Add($Entry) }
    }

    Write-Host "正在批量提取 $($ExtractEntries.Count) 个游戏数据文件（索引只加载一次，按精确路径读取，失败自动重试）..."
    $ExtractArguments = @{
        IndexPath = if ($GameMode -eq "GGPK") { $ContentGgpk } else { $Bundles2Paths.IndexBin }
        Entries = $ExtractEntries.ToArray()
        OptionalPaths = @($TabletEntries | ForEach-Object { $_.Path })
        LogPath = $ExtractLog
        MaxAttempts = 3
        RetryDelaySeconds = 2
        Ggpk = ($GameMode -eq "GGPK")
    }
    $ExtractResult = Invoke-Poe2BundleExtractBatch @ExtractArguments
    $MissingTabletFiles = @($ExtractResult.Missing | Where-Object { $_.Path -in $ExtractArguments.OptionalPaths })
    if ($MissingTabletFiles.Count) {
        # Incomplete or stale templates cannot be mixed with the new game tables.
        foreach ($Entry in $TabletEntries) {
            try { Remove-FileIfInside $Entry.Destination $LatestDir }
            catch { Write-Warning "无法清理旧碑牌资源，本次不会使用：$($Entry.Path)" }
        }
        $Cause = Get-Poe2ExtractFailureDetail -Result $ExtractResult -GamePath $MissingTabletFiles[0].Path
        Write-Warning "碑牌资源未完整提取：$($MissingTabletFiles.Path -join '、')。$Cause 已跳过词缀标价，普通物价继续处理。详情：$ExtractLog"
    }
    foreach ($Entry in $ExtractResult.Missing) {
        if ($Entry.Path -in $ExtractArguments.OptionalPaths) { continue }
        $Cause = Get-Poe2ExtractFailureDetail -Result $ExtractResult -GamePath $Entry.Path
        if ([bool]$Entry.Required) {
            Assert-Poe2BuildIndex
            throw "Failed to extract $($Entry.Label)（游戏路径：$($Entry.Path)）. Exit code: $($ExtractResult.ExitCode). Log: $ExtractLog | $Cause"
        }
        Write-Warning "$($Entry.Label) 未提取到，将按可选资源缺失处理。$Cause 日志：$ExtractLog"
    }
    $FoundByPath = @{}
    foreach ($FoundEntry in $ExtractResult.Entries) {
        if ($MissingTabletFiles.Count -and $FoundEntry.Path -in $ExtractArguments.OptionalPaths) { continue }
        $FoundByPath[[string]$FoundEntry.Path] = $FoundEntry
        Write-Host "已提取到：$($FoundEntry.Label) -> $($FoundEntry.Destination)"
    }
    $EnglishBaseItemsUnavailable = -not $FoundByPath.ContainsKey([string]$InstallInfo.EnBaseItemsPath)
    $EnglishWordsUnavailable = $SupportsUniqueWords -and -not $FoundByPath.ContainsKey("data/balance/words.datc64")
    if ($EnglishBaseItemsUnavailable -and $IsChinaClient) {
        Write-Warning "国服客户端未包含英文 BaseItemTypes，将使用本地中文表匹配国服价格。"
    }
    if ($EnglishWordsUnavailable -and $IsChinaClient) {
        Write-Warning "国服客户端未包含英文 Words，将跳过依赖英文 Words 的传奇英文兜底。"
    }
    if (-not $SupportsUniqueWords) {
        Write-Host "当前语言不支持传奇物品 Words 提取，已跳过。语言：$DisplayLanguageName" -ForegroundColor Yellow
    }
    elseif (-not $PatchWordsEnabled) {
        Write-Host "本次未启用传奇或暗金碑牌价格，已跳过 UniqueGoldPrices 提取。" -ForegroundColor Yellow
    }
}
else {
    Write-Step "跳过提取，使用已有 BaseItemTypes"
}

Assert-Poe2BuildIndex
if ($IsChinaClient -and -not (Test-Path -LiteralPath $EnBaseItems -PathType Leaf)) {
    $EnglishBaseItemsUnavailable = $true
}
if (-not ($IsChinaClient -and $EnglishBaseItemsUnavailable)) {
    Assert-File $EnBaseItems "English BaseItemTypes"
}
elseif (Test-Path -LiteralPath $EnBaseItems -PathType Leaf) {
    Write-Host "已找到英文 BaseItemTypes 缓存，将继续使用本地英文表。" -ForegroundColor Yellow
    $EnglishBaseItemsUnavailable = $false
}
else {
    Write-Host "英文 BaseItemTypes 不可用：将使用本地中文表，并按所选赛季启用国际服补缺。" -ForegroundColor Yellow
}
Assert-File $TcBaseItems "$($InstallInfo.LanguageName) BaseItemTypes"
if ($PatchIslandRumourHintsEnabled) {
    Assert-File $TcEndgameMaps "$($InstallInfo.LanguageName) EndgameMaps"
}
$CanPatchUniqueWords = (
    $PatchWordsEnabled -and
    $SupportsUniqueWords -and
    (Test-Path -LiteralPath $EnWords -PathType Leaf) -and
    (Test-Path -LiteralPath $TcWords -PathType Leaf) -and
    (Test-Path -LiteralPath $UniqueGoldPrices -PathType Leaf)
)
if ($PatchWordsEnabled -and $SupportsUniqueWords -and -not $CanPatchUniqueWords) {
    Write-Warning "传奇物品价格标记已禁用：Words 或 UniqueGoldPrices datc64 文件没有成功提取。"
}
elseif ($PatchWordsEnabled -and -not $SupportsUniqueWords) {
    Write-Warning "传奇物品价格标记已禁用：当前语言没有受支持的 Words.datc64 路径。"
}
$SourceBaseItemsLooksPatched = Test-BaseItemsLookPatched $TcBaseItems
$SourceWordsLooksPatched = $false
if ($SupportsUniqueWords -and (Test-Path -LiteralPath $TcWords -PathType Leaf)) {
    $SourceWordsLooksPatched = Test-WordsLookPatched $TcWords
}
if ($SourceBaseItemsLooksPatched -and $GameMode -eq "Bundles2") {
    Write-Host "当前 BaseItemTypes 已包含物价标记，将保留当前 Bundles2 底板并只替换物价层。" -ForegroundColor Yellow
}
if ($SupportsUniqueWords -and $SourceWordsLooksPatched -and $GameMode -eq "Bundles2") {
    Write-Host "当前 Words.datc64 已包含传奇价格标记，将在生成补丁时清理并重打。" -ForegroundColor Yellow
}
$SourceEndgameMapsLooksPatched = $false
if (Test-Path -LiteralPath $TcEndgameMaps -PathType Leaf) {
    $SourceEndgameMapsLooksPatched = Test-EndgameMapsLookPatched $TcEndgameMaps
}
if ($PatchIslandRumourHintsEnabled -and $SourceEndgameMapsLooksPatched -and $GameMode -eq "Bundles2") {
    Write-Host "当前 EndgameMaps.datc64 已包含岛屿传言提示，将在生成补丁时清理并重打。" -ForegroundColor Yellow
}
$CanPatchUniqueWords = (
    $PatchWordsEnabled -and
    $SupportsUniqueWords -and
    (Test-Path -LiteralPath $EnWords -PathType Leaf) -and
    (Test-Path -LiteralPath $TcWords -PathType Leaf) -and
    (Test-Path -LiteralPath $UniqueGoldPrices -PathType Leaf)
)
$BuildPatchScope = $PatchScope
if ($PatchScope -eq "uniques" -and -not $CanPatchUniqueWords) {
    throw "传奇装备价格补丁不可用：未能提取 Words 或 UniqueGoldPrices。现有补丁保持不变，请检查客户端文件。"
}
$PatchBuildMode = "append"
if (-not [string]::IsNullOrWhiteSpace($env:POE2_PATCH_BUILD_MODE)) {
    $PatchBuildMode = $env:POE2_PATCH_BUILD_MODE.Trim().ToLowerInvariant()
    if ($PatchBuildMode -notin @("append", "fixed")) {
        throw "Invalid POE2_PATCH_BUILD_MODE '$($env:POE2_PATCH_BUILD_MODE)'. Use append or fixed."
    }
}
$LeagueCacheToken = Get-PoePatchLeagueCacheToken -ScoutLeague $League -PoeNinjaLeague $PoeNinjaLeague -PoeCurrencySeason $PoeCurrencySeason
$PriceCacheKey = [string]::Concat(
    ($InstallInfo.InstallKind -replace '[^A-Za-z0-9._-]', '_'),
    "_",
    ($InstallInfo.LanguageFileSlug -replace '[^A-Za-z0-9._-]', '_'),
    "_",
    ($BuildPatchScope -replace '[^A-Za-z0-9._-]', '_'),
    "_mode-",
    ($PatchBuildMode -replace '[^A-Za-z0-9._-]', '_'),
    "_unique-",
    $(if ($CanPatchUniqueWords) { "on" } else { "off" }),
    "_island-",
    $(if ($PatchIslandRumourHintsEnabled) { "on" } else { "off" }),
    $(if ($PatchTabletAffixesEnabled) { "_tablet-markup-v1" } else { "" }),
    $(if ($PatchTabletAffixesEnabled -and $PriceColors -ne $false -and -not $TabletAffixColors -and $PatchBuildMode -eq "append") { "_affix-plain-v1" } else { "" }),
    "_tablet-prices-",
    $(if ($TabletPrices) { "on" } else { "off" }),
    "_tablet-independent-v1_tablet-latest-v1_price-color-v14",
    $(if ($PriceColors -eq $false -and $PatchBuildMode -eq "append") { "_price-plain-v1" } else { "" }),
    $(if ($PriceColors -ne $false -and $PricePalette) { "_palette-" + $PricePalette } else { "" }),
    $(if ($UseChinaPriceSource) { "_cn-ocr-v2" } else { "" }),
    $(if ($UseChinaPriceSource -and $BuildPatchScope -in @("all", "currency")) { "_cn-market-v1" } else { "" }),
    "_league-",
    $LeagueCacheToken
)
# Hash the complete identity to leave room for atomic-copy/replace suffixes on
# Windows PowerShell 5.1. Keep the old identity for diagnostics and legacy reads.
$PriceCacheFileKey = "v2-" + (Get-Poe2TextSha256Hex -Text $PriceCacheKey)
$CachedPatchZip = Join-Path $PriceCacheDir ($PriceCacheFileKey + ".zip")
$CachedSummaryJson = Join-Path $PriceCacheDir ($PriceCacheFileKey + ".summary.json")
$LegacyCachedPatchZip = Join-Path $PriceCacheDir ($PriceCacheKey + ".zip")
Compact-LatestBaseItems $LatestDir @($EnBaseItems, $TcBaseItems, $EnWords, $TcWords, $TcEndgameMaps, $UniqueGoldPrices, $TabletTemplateIt, $TabletTemplateCsd, $TabletMapCsd, $TabletGlobalCsd, $TabletMods, $TabletStats, $TabletTags)
$LogicalRestoreReady = $false
$InstallSuppressedReason = ""
try {
    # Only reuse the checks from this extraction. Backup candidates and the
    # generated ZIP are still validated against the current files separately.
    $RestoreZip = Ensure-RestoreZip $TcBaseItems -InspectedLayers @{
        Base = $SourceBaseItemsLooksPatched
        Words = $SourceWordsLooksPatched
        Maps = $SourceEndgameMapsLooksPatched
    }
    $LogicalRestoreReady = $true
}
catch {
    Assert-Poe2BuildIndex
    $RestoreFailure = $_.Exception.Message
    if ($GameMode -eq "GGPK" -and -not $NoInstall -and -not $NoOpenTool) {
        $InstallSuppressedReason = "无法构建或验证兼容的 GGPK 还原包：$RestoreFailure"
        $NoInstall = $true
        Write-Warning "$InstallSuppressedReason。将继续生成补丁，但保持 Content.ggpk 原状。"
    }
    else {
        Write-Warning "刷新逻辑还原包失败，将继续生成补丁并保留现有游戏状态。原因：$RestoreFailure"
    }
}
if ($GameMode -eq "Bundles2" -and -not $NoInstall -and -not $NoOpenTool) {
    # A physical write without a verified rollback package is never safe.
    try {
        $PhysicalRestoreZip = Ensure-PhysicalRestoreZip -SourceLooksPatched ($SourceBaseItemsLooksPatched -or $SourceWordsLooksPatched -or $SourceEndgameMapsLooksPatched)
    }
    finally {
        # Keep the original extraction precondition across backup selection.
        Assert-Poe2BuildIndex
    }
    Write-Host "真实还原包：" -ForegroundColor Green
    Write-Host "  $PhysicalRestoreZip"
}
elseif ($GameMode -eq "Bundles2") {
    Write-Host "本次不会写入游戏，已跳过真实还原包的创建与替换。" -ForegroundColor Yellow
}

if ($PatchPriceFetchEnabled) {
    Write-Step "获取 $PriceSourceName 价格并生成补丁包"
}
else {
    Write-Step "清理未勾选价格标记并生成补丁包"
}
$Python = Ensure-PythonRequests -RepoRoot $RepoRoot
Write-Host "补丁模式：$PatchBuildMode" -ForegroundColor Cyan
Write-Host "动态价签配色：$(if ($PriceColors -and $PatchBuildMode -eq 'append') { '开启' } else { '关闭（纯文字）' })" -ForegroundColor Cyan
if ($PatchTabletAffixesEnabled) {
    Write-Host "词缀价签配色：$(if ($PriceColors -and $TabletAffixColors -and $PatchBuildMode -eq 'append') { '开启' } else { '关闭（纯文字）' })" -ForegroundColor Cyan
}
$BuildStageDir = Join-Path $RepoRoot ([string]::Concat("output\.price-build-", [Guid]::NewGuid().ToString("N")))
$BuildArgs = @(
    (Join-Path $CodeToolsRoot "build_poe2scout_price_patch.py"),
    "--compact-log",
    "--en-baseitems", $EnBaseItems,
    "--tc-baseitems", $TcBaseItems,
    "--tablet-cache-dir", (Join-Path $RepoRoot "output\tablet_market_cache"),
    "--patch-script", (Join-Path $CodeToolsRoot "poe2_name_price_patch.py"),
    "--mode", $PatchBuildMode,
    "--patch-scope", $BuildPatchScope,
    "--game-path", $InstallInfo.TcBaseItemsPath
)
if ($CanPatchUniqueWords) {
    $BuildArgs += @(
        "--en-words", $EnWords,
        "--tc-words", $TcWords,
        "--unique-gold-prices", $UniqueGoldPrices,
        "--words-game-path", $TcWordsPath
    )
}
else {
    if ($SupportsUniqueWords -and (Test-Path -LiteralPath $TcWords -PathType Leaf)) {
        $BuildArgs += @(
            "--tc-words", $TcWords,
            "--words-game-path", $TcWordsPath
        )
    }
    $BuildArgs += "--no-uniques"
}
if ($PatchOrdinaryPriceFetchEnabled) {
    $BuildArgs += @(
        "--resolved-leagues",
        "--league-is-current", $(if ($LeagueIsCurrent) { "true" } else { "false" }),
        "--fallback-price-sources", $(if ($PoeNinjaLeague) { "poe-ninja" } else { "none" })
    )
}
if ($PatchTabletAffixesEnabled -and -not $MissingTabletFiles.Count) {
    if (-not $TabletAffixColors) { $BuildArgs += "--no-tablet-affix-colors" }
    $BuildArgs += @(
        "--tablet-api-base", "http://125.122.32.215:2083",
        "--tablet-template-it", $TabletTemplateIt,
        "--tablet-template-csd", $TabletTemplateCsd,
        "--tablet-map-csd", $TabletMapCsd,
        "--tablet-global-csd", $TabletGlobalCsd,
        "--tablet-mods", $TabletMods,
        "--tablet-stats", $TabletStats,
        "--tablet-tags", $TabletTags
    )
}
else {
    $BuildArgs += "--no-tablet-affixes"
}
if (-not [string]::IsNullOrWhiteSpace($League)) {
    $BuildArgs += @("--league", $League)
}
if (-not [string]::IsNullOrWhiteSpace($PoeNinjaLeague)) {
    $BuildArgs += @(
        "--poe-ninja-league", $PoeNinjaLeague,
        "--poe-ninja-unique-armours-url", $PoeNinjaUniqueArmoursUrl
    )
}
if ($UseChinaPriceSource) {
    if ($PoeCurrencySeason -and $LeagueIsCurrent) {
        $BuildArgs += @("--tablet-cn-season", $PoeCurrencySeason)
    }
    # Keep both same-season references for CN even on a fresh Ninja directory.
    # The builder verifies the full name on Scout before requesting any quotes.
    $CnReferenceSource = if ($League -or $PoeNinjaLeague) { "poe2scout" } else { "none" }
    if ($EnglishBaseItemsUnavailable -and $LeagueIsCurrent -and $PoeCurrencySeason -and $PoeNinjaLeague) {
        $CnReferenceSource = "poe2db-economy"
    }
    $BuildArgs += @(
        "--price-source", "poecurrency-cn",
        "--poecurrency-summary-url", (Get-PoePatchChinaSummaryUrl -GameVersion poe2 -Season $PoeCurrencySeason -UseCurrentEndpoint $LeagueIsCurrent),
        "--cn-reference-source", $CnReferenceSource
    )
    Write-Host "国服国际服参考源：$CnReferenceSource" -ForegroundColor Cyan
}

$UsingCachedPatch = $false
$CheckingStructure = $false
if (-not $PriceColors) { $BuildArgs += "--no-colorize-price" }
elseif ($PricePalette) { $BuildArgs += @("--price-palette", $PricePalette) }
if (-not $TabletPrices) { $BuildArgs += "--no-tablet-prices" }
$TabletLayerStatus = if ($PatchTabletAffixesEnabled) { "unknown" } else { "disabled" }
$WholeTabletEnabled = $TabletPrices -and ($UseChinaPriceSource -or $InstallInfo.TcBaseItemsPath -ne "data/balance/baseitemtypes.datc64")
$WholeTabletLayerStatus = if ($WholeTabletEnabled) { "unknown" } else { "disabled" }
$PatchFolderZip = Join-Path $RepoRoot $PricePatchZipName
try {
    New-Item -ItemType Directory -Force -Path $BuildStageDir | Out-Null
    # First installs have no published output yet; the durable log is written before publication.
    New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
    $CoreBuildFailure = ""
    $RuntimeRetried = $false
    $Attempt = 0
    while ($true) {
        # A child of a crashed interpreter may still be shutting down. Never
        # reuse its ZIP, DAT, summary or source-error marker in another attempt.
        $Attempt++
        $AttemptDir = Join-Path $BuildStageDir "run-$Attempt"
        New-Item -ItemType Directory -Path $AttemptDir -ErrorAction Stop | Out-Null
        $StagePatchZip = Join-Path $AttemptDir $PricePatchZipName
        $StageSummaryJson = Join-Path $AttemptDir "summary.json"
        $AttemptArgs = @($BuildArgs) + @(
            "--out-dir", $AttemptDir,
            "--output-zip", $StagePatchZip,
            "--patched-dat", (Join-Path $AttemptDir "baseitemtypes.patched.datc64"),
            "--report", (Join-Path $AttemptDir "price_patch.report.json")
        )
        # Words and tablet reports default to this attempt's --out-dir.
        if ($CoreBuildFailure) {
            $AttemptArgs = @(Get-CoreOnlyPriceBuildArgs -ArgumentList $AttemptArgs)
        }
        if ($script:Poe2CompatibilityMode) { $AttemptArgs += "--compatibility-mode" }
        $BuildResult = Invoke-Poe2Python -Python $Python -ArgumentList $AttemptArgs
        $Layer = if ($CoreBuildFailure) { "BaseItemTypes 核心价格层" } else { "完整补丁" }
        $Mode = if ($script:Poe2CompatibilityMode) { "兼容模式" } else { "常规模式" }
        $Header = "== 第 $Attempt 次构建，$Layer，$Mode（退出码：$($BuildResult.ExitCode)） =="
        # The durable log survives stage cleanup even on failure.
        @($Header, $BuildResult.Text) | Out-File -LiteralPath $PriceBuildLog -Encoding UTF8 -Append:($Attempt -gt 1)
        if ($BuildResult.ExitCode -eq 0) { break }

        # One process restart across the whole operation, including a failure
        # that first occurs during the core-only fallback.
        if ($BuildResult.RuntimeFailure -and -not $RuntimeRetried) {
            $RuntimeRetried = $true
            $script:Poe2CompatibilityMode = $true
            Write-Warning "价格构建进程异常退出（$($BuildResult.ExitCode)），正在用兼容模式重新生成$Layer。"
            continue
        }
        # Dropping optional layers cannot repair a missing domestic price feed.
        $PrimaryFailed = $UseChinaPriceSource -and
            (Test-Path -LiteralPath (Join-Path $AttemptDir "poecurrency_cn_error.json") -PathType Leaf)
        if ($PrimaryFailed -and -not $BuildResult.RuntimeFailure) {
            throw "国服所选赛季暂无可用主源报价或行情服务暂不可用，请稍后刷新。日志：$PriceBuildLog"
        }
        if (-not $PrimaryFailed -and -not $CoreBuildFailure -and $BuildPatchScope -ne "uniques" -and
            ($BuildPatchScope -ne "none" -or $PatchIslandRumourHintsEnabled) -and
            ($CanPatchUniqueWords -or $TabletPrices -or $PatchTabletAffixesEnabled)) {
            $CoreBuildFailure = "完整补丁构建失败，退出码：$($BuildResult.ExitCode)"
            Write-Warning "$CoreBuildFailure；正在自动降级为 BaseItemTypes 核心价格层，跳过碑牌并保留游戏中的 Words。"
            continue
        }
        if ($BuildResult.RuntimeFailure) {
            throw "价格构建进程再次异常退出（$($BuildResult.ExitCode)），请重启电脑后重试，仍失败请提供诊断包。日志：$PriceBuildLog"
        }
        throw "Price fetch or patch build failed. Exit code: $($BuildResult.ExitCode). Log: $PriceBuildLog"
    }

    $StagePatchedEndgameMaps = Join-Path $AttemptDir "endgamemaps.patched.datc64"
    $StageIslandReportJson = Join-Path $AttemptDir "island_rumour_patch.report.json"
    Copy-Item -LiteralPath $PriceBuildLog -Destination (Join-Path $AttemptDir "price_patch_build.log") -Force
    Assert-File $StagePatchZip $PricePatchZipName
    $CheckingStructure = $true
    Test-PricePatchZipCompatible -Path $StagePatchZip -ReferenceDat $TcBaseItems -ThrowOnFailure | Out-Null
    $CheckingStructure = $false
    # Only use this invocation's staging summary, never a previous output report.
    $StageSummary = $null
    try {
        $StageSummary = Get-Content -LiteralPath $StageSummaryJson -Raw -Encoding UTF8 -ErrorAction Stop | ConvertFrom-Json -ErrorAction Stop
        if ($CoreBuildFailure) {
            $StageSummary | Add-Member -NotePropertyName core_fallback -NotePropertyValue $true -Force
            $StageSummary | Add-Member -NotePropertyName build_failure -NotePropertyValue $CoreBuildFailure -Force
            if ($PatchTabletAffixesEnabled) {
                $StageSummary.tablet_affixes = [pscustomobject]@{status="skipped"; reason=$CoreBuildFailure}
            }
            if ($WholeTabletEnabled) {
                $StageSummary.whole_tablets = [pscustomobject]@{status="skipped"; installation_status="unavailable"; reason=$CoreBuildFailure}
            }
            Write-JsonAtomically -Path $StageSummaryJson -Value $StageSummary
        }
        elseif ($MissingTabletFiles.Count) {
            $StageSummary.tablet_affix_prices_enabled = $true
            $StageSummary.tablet_affixes = [pscustomobject]@{
                status = "skipped"
                reason = "碑牌模板不完整：$($MissingTabletFiles.Path -join '、')"
            }
            Write-JsonAtomically -Path $StageSummaryJson -Value $StageSummary
        }
        $TabletLayerStatus = Get-TabletLayerStatus -Enabled $PatchTabletAffixesEnabled -Summary $StageSummary
        $WholeTabletLayerStatus = Get-WholeTabletLayerStatus -Enabled $WholeTabletEnabled -Summary $StageSummary
    }
    catch {
        Write-Warning "无法读取本次碑牌词缀生成结果：$($_.Exception.Message)"
    }

    if ($PatchIslandRumourHintsEnabled) {
        Write-Step "生成岛屿传言提示补丁"
        $IslandRumourResult = Invoke-Poe2Python -Python $Python -ArgumentList @(
            (Join-Path $CodeToolsRoot "poe2_island_rumour_patch.py"),
            "build",
            "--source", $TcEndgameMaps,
            "--output-zip", $StagePatchZip,
            "--patched-dat", $StagePatchedEndgameMaps,
            "--game-path", $InstallInfo.TcEndgameMapsPath,
            "--report", $StageIslandReportJson
        )
        if ($IslandRumourResult.ExitCode -ne 0) {
            Write-Warning "岛屿传言提示生成失败，已跳过该功能并继续安装物价补丁。退出码：$($IslandRumourResult.ExitCode)"
        }
    }
    elseif ((Test-Path -LiteralPath $TcEndgameMaps -PathType Leaf) -and $SourceEndgameMapsLooksPatched) {
        Write-Step "清理旧岛屿传言提示"
        $IslandRumourResult = Invoke-Poe2Python -Python $Python -ArgumentList @(
            (Join-Path $CodeToolsRoot "poe2_island_rumour_patch.py"),
            "clean",
            "--source", $TcEndgameMaps,
            "--output-zip", $StagePatchZip,
            "--patched-dat", $StagePatchedEndgameMaps,
            "--game-path", $InstallInfo.TcEndgameMapsPath,
            "--report", $StageIslandReportJson
        )
        if ($IslandRumourResult.ExitCode -ne 0) {
            Write-Warning "清理旧岛屿传言提示失败，将保留游戏中的当前 EndgameMaps 并继续安装其它补丁。退出码：$($IslandRumourResult.ExitCode)"
        }
    }

    # A cleanup-only ZIP is structurally valid even if every requested layer
    # failed. Require evidence from this run before replacing any published ZIP.
    $HasBasePrices = $BuildPatchScope -in @("all", "currency") -and $StageSummary.matched_items -gt 0
    $HasUniquePrices = $BuildPatchScope -in @("all", "uniques") -and $StageSummary.unique_words_patched -gt 0
    # Partial whole-tablet results may contain valid names even if the complete
    # layer could not be confirmed. Keep the partial warning in that case.
    $HasTabletNames = $TabletPrices -and ($StageSummary.whole_tablets.base_names -or $StageSummary.whole_tablets.unique_names)
    $HasContent = $HasBasePrices -or $HasUniquePrices -or $HasTabletNames -or ($TabletLayerStatus -eq "applied")
    if (-not $HasContent -and $PatchIslandRumourHintsEnabled -and $IslandRumourResult.ExitCode -eq 0) {
        $HasContent = Test-EndgameMapsLookPatched $StagePatchedEndgameMaps
    }
    # An explicit all-off cleanup is distinct from an unsuccessful update.
    if (-not $HasContent -and ($PatchPriceFetchEnabled -or $PatchIslandRumourHintsEnabled)) {
        throw "未生成任何所选补丁内容，已停止发布。请检查所选功能的行情及客户端资源。日志：$PriceBuildLog"
    }

    Write-Step "发布已验证补丁包"
    Assert-Poe2BuildIndex
    Publish-PriceBuildStage -StageDir $AttemptDir -DestinationDir $OutDir
    Assert-File $PatchZip $PricePatchZipName
    Copy-Poe2FileAtomically -Source $PatchZip -Destination $PatchFolderZip | Out-Null
    try {
        if ($CanUseSeasonCache) {
            New-Item -ItemType Directory -Force -Path $PriceCacheDir | Out-Null
            Copy-Poe2FileAtomically -Source $PatchZip -Destination $CachedPatchZip | Out-Null
            if ($null -ne $StageSummary) {
                $StageSummary | Add-Member -NotePropertyName source_base_sha256 -NotePropertyValue (Get-Poe2Sha256Hex -Path $TcBaseItems) -Force
                $StageSummary | Add-Member -NotePropertyName cached_zip_sha256 -NotePropertyValue (Get-Poe2Sha256Hex -Path $CachedPatchZip) -Force
                Write-JsonAtomically -Path $CachedSummaryJson -Value $StageSummary
            }
        }
    }
    catch {
        Write-Warning "保存上次成功补丁缓存失败，但不影响本次安装：$($_.Exception.Message)"
    }
}
catch {
    if ($_.Exception.Data["Poe2IndexChanged"] -or $CheckingStructure) { throw }
    Assert-Poe2BuildIndex
    $BuildFailure = $_.Exception.Message
    $CompatibleFallbackPatch = ""
    $FallbackCacheZip = ""
    try {
        if ($CanUseSeasonCache -and $TabletPrices -and $BuildPatchScope -eq "all" -and -not $RefreshingIndex) {
            # Older versions used the full identity as the filename. Read it only
            # for this exact identity; retain the same base-DAT compatibility check.
            foreach ($CacheCandidate in @($CachedPatchZip, $LegacyCachedPatchZip)) {
                if (
                    (Test-Path -LiteralPath $CacheCandidate -PathType Leaf -ErrorAction SilentlyContinue) -and
                    (Test-PricePatchZipCompatible -Path $CacheCandidate -ReferenceDat $TcBaseItems)
                ) {
                    $SafeFallbackZip = Join-Path $BuildStageDir "safe-core-cache.zip"
                    $CompatibleFallbackPatch = New-CorePricePatchFromCache `
                        -CacheZip $CacheCandidate `
                        -OutputZip $SafeFallbackZip
                    $FallbackCacheZip = $CacheCandidate
                    break
                }
            }
        }
    }
    catch {
        Write-Warning "兼容缓存准备失败，将保持游戏当前状态：$($_.Exception.Message)"
        $CompatibleFallbackPatch = ""
    }
    if (-not [string]::IsNullOrWhiteSpace($CompatibleFallbackPatch)) {
        $UsingCachedPatch = $true
        # The safe core cache removes tablet redirects and does not install affix resources.
        $TabletLayerStatus = if ($PatchTabletAffixesEnabled) { "unavailable" } else { "disabled" }
        $WholeTabletLayerStatus = if ($WholeTabletEnabled) { "unavailable" } else { "disabled" }
        $CacheTime = (Get-Item -LiteralPath $FallbackCacheZip).LastWriteTime
        Write-Warning "实时构建失败，已自动使用当前范围和模式的兼容核心缓存（$CacheTime）；Words 与 EndgameMaps 保持游戏当前内容。原因：$BuildFailure"
        try {
            Copy-Poe2FileAtomically -Source $CompatibleFallbackPatch -Destination $PatchZip | Out-Null
            Copy-Poe2FileAtomically -Source $CompatibleFallbackPatch -Destination $PatchFolderZip | Out-Null
        }
        catch {
            throw "兼容缓存无法安全发布，本次未修改游戏文件：$($_.Exception.Message)"
        }
        try {
            Write-JsonAtomically -Path $SummaryJson -Value ([ordered]@{
                    patch_scope = $BuildPatchScope
                    patch_build_mode = $PatchBuildMode
                    cache_fallback = $true
                    cache_key = $PriceCacheKey
                    cache_time_utc = $CacheTime.ToUniversalTime().ToString("o", [System.Globalization.CultureInfo]::InvariantCulture)
                    applied_layers = @("BaseItemTypes")
                    preserved_layers = @("Words", "EndgameMaps")
                    build_failure = $BuildFailure
                })
        }
        catch {
            Write-Warning "写入缓存降级摘要失败，但不影响本次核心补丁：$($_.Exception.Message)"
        }
    }
    else {
        $NoInstall = $true
        Write-Warning "实时构建和兼容缓存均不可用，本次保持游戏与现有补丁原状。原因：$BuildFailure"
        throw "本次物价补丁更新失败，现有补丁保持不变。原因：$BuildFailure"
    }
}
finally {
    if (Test-Path -LiteralPath $BuildStageDir -PathType Container) {
        Remove-Item -LiteralPath $BuildStageDir -Recurse -Force -ErrorAction SilentlyContinue
    }
}

Write-Host "已生成：" -ForegroundColor Green
Write-Host "  $PatchZip"
Write-Host "已复制：" -ForegroundColor Green
Write-Host "  $PatchFolderZip"

# Desktop history keeps only the last 16,000 characters. Preserve the full
# JSON on disk and show the selected batch's findings close to the result.
if ($UsingCachedPatch) {
    Write-Host "本次使用兼容的核心价格缓存，未生成实时比价结果。" -ForegroundColor Yellow
}
elseif ($null -ne $StageSummary) {
    Write-Step "生成摘要"
    Write-Host "底材匹配 $($StageSummary.matched_items) 件，传奇标价 $($StageSummary.unique_words_patched) 件。"
    if ($UseChinaPriceSource -and $PatchOrdinaryPriceFetchEnabled) {
        $Comparison = $StageSummary.cn_international_price_comparisons
        if ($Comparison.matched_items -gt 0) {
            Write-Host "国服与国际服比价覆盖 $($Comparison.matched_items) 件，双源一致 $($Comparison.independent_source_agreements) 件，双源分歧 $($Comparison.reference_conflicts) 件，偏差超过 5 倍 $($Comparison.price_deviation_count) 件。"
            Write-Host "比价明细保存在 $(Join-Path $OutDir 'cn_international_price_comparisons.json')"
        }
        else {
            Write-Host "本次没有可比较的同赛季国际服报价，保留国服本地校验结果。"
        }
        Write-Host "国服复核隔离异常挂价 $($StageSummary.cn_listing_jump_quarantined_items) 件，排除异常均价 $($StageSummary.cn_history_window_quarantined_items) 件，国际服补缺 $($StageSummary.fallback_matched_items) 件。"
    }
    $Coverage = $StageSummary.tablet_affixes.game_coverage
    if ($Coverage) {
        Write-Host "碑牌行情覆盖 $($Coverage.quoted_combinations)/$($Coverage.game_combinations) 组词缀，未找到有效新旧报价 $($Coverage.game_combinations - $Coverage.quoted_combinations) 组。"
        foreach ($Side in @("magic", "rare")) {
            $Market = $StageSummary.tablet_affixes.api.rarities.$Side
            if ($Market.status -ne "ok") { continue }
            $Kind = if ($Side -eq "magic") { "魔法" } else { "稀有" }
            $Kept = $Market.previous_rows + $Market.complete_rows + $Market.cache_rows
            if ($Kept -gt 0) {
                Write-Host "碑牌$Kind 本轮 $($Market.current_rows) 条，沿用 $Kept 条（上轮 $($Market.previous_rows)，完整快照 $($Market.complete_rows)，本地 $($Market.cache_rows)），最早采样 $($Market.oldest_retained_at)。"
            }
        }
    }
    Write-Host "详细报告保存在 $SummaryJson"
}

if ($NoOpenTool) {
    $NoInstall = $true
}

if (-not $NoInstall) {
    if ($GameMode -eq "GGPK") {
        Write-Step "写入补丁到 Content.ggpk"
        Write-Host "安装工具：$BundledBundleExtractorExe"
        Write-Host "GGPK 文件：$ContentGgpk"
        Write-Host "补丁包  ：$PatchFolderZip"

        $script:GgpkCommittedSha256 = $null
        try {
            Push-Location -LiteralPath $BundledInstallerDir
            try {
                Invoke-TabletResourceTool -Mode "--patch-ggpk" -Target $ContentGgpk -ZipPath $PatchFolderZip -ExpectedIndexSha256 $GgpkBuildSha256
            }
            finally {
                Pop-Location
            }
            Write-Host "正在读回校验 Content.ggpk..." -ForegroundColor Yellow
            Assert-GgpkPatchApplied -ZipPath $PatchFolderZip
        }
        catch {
            if ($_.Exception.Data["Poe2IndexChanged"]) { throw }
            $InstallError = $_.Exception.Message
            if ([string]::IsNullOrWhiteSpace($script:GgpkCommittedSha256)) {
                throw "未确认本轮 GGPK 提交，不额外写入还原包。原因：$InstallError"
            }
            if (-not $LogicalRestoreReady -or [string]::IsNullOrWhiteSpace($RestoreZip) -or -not (Test-Path -LiteralPath $RestoreZip -PathType Leaf)) {
                throw "GGPK 写入或校验失败，且没有可用还原包：$InstallError"
            }
            Write-Warning "GGPK 写入或校验失败，正在自动写回已验证还原包。原因：$InstallError"
            Push-Location -LiteralPath $BundledInstallerDir
            try {
                try {
                    Invoke-TabletResourceTool -Mode "--patch-ggpk" -Target $ContentGgpk -ZipPath $RestoreZip -ExpectedIndexSha256 $script:GgpkCommittedSha256
                }
                catch { throw "本轮已提交，但未能安全还原 GGPK：$($_.Exception.Message)" }
            }
            finally {
                Pop-Location
            }
            Assert-GgpkPatchApplied -ZipPath $RestoreZip
            Write-Warning "本次补丁未安装，但 Content.ggpk 已自动恢复并通过读回校验。"
            throw "GGPK 写入失败，已自动恢复。原始错误：$InstallError"
        }
        Write-Host "补丁已写入 Content.ggpk。" -ForegroundColor Green
    }
    else {
        Write-Step "使用 PatchBundle3 写入补丁到 Bundles2"
        Assert-Poe2GameFilesAvailable -Poe2Dir $Poe2Dir -IndexPath $Bundles2Paths.IndexBin

        $UsePatchBundleDll = Test-Path -LiteralPath $BundledBundlePatchDll -PathType Leaf
        if (-not $UsePatchBundleDll -and -not (Test-Path -LiteralPath $BundledBundlePatchExe -PathType Leaf)) {
            $BundledBundlePatchExe = Join-Path $CodeToolsRoot "PatchBundle3.exe"
        }
        if (-not $UsePatchBundleDll -and -not (Test-Path -LiteralPath $BundledBundlePatchExe -PathType Leaf)) {
            throw "Missing PatchBundle3.dll or PatchBundle3.exe: $BundledBundlePatchDll"
        }

        $TempPatchZip = $PatchZip
        # The writer carries forward only proven price records. Other LibGGPK3
        # patches remain untouched. Repacking every entry here duplicated their bytes
        # on every update and made the write appear to hang on large installations.

        if ([string]::IsNullOrWhiteSpace($PhysicalRestoreZip) -or -not (Test-Path -LiteralPath $PhysicalRestoreZip -PathType Leaf)) {
            throw "写入 Bundles2 前找不到已验证的真实还原包，已安全中止。"
        }
        Write-Host "写入前正在复验真实还原包与当前官方底板..." -ForegroundColor Yellow
        try {
            Assert-Poe2PhysicalRestoreZip -Path $PhysicalRestoreZip -Poe2Dir $Poe2Dir -InstallInfo $InstallInfo | Out-Null
            Assert-Poe2Bundles2MutationFingerprintCurrent `
                -Expected $Bundles2WritePrecondition `
                -Bundles2Dir $Bundles2Paths.Bundles2Dir | Out-Null
        }
        catch {
            # Retry only a changed index, not arbitrary third-party file changes.
            Assert-Poe2BuildIndex
            throw
        }
        # Full backup verification can take time. Check exclusive access again.
        Assert-Poe2GameFilesAvailable -Poe2Dir $Poe2Dir -IndexPath $Bundles2Paths.IndexBin

        if ($UsePatchBundleDll) {
            Write-Host "Bundle3 工具：$($BundledBundlePatchDll)"
        }
        else {
            Write-Host "Bundle3 工具：$($BundledBundlePatchExe)"
        }
        Write-Host "索引文件：$($Bundles2Paths.IndexBin)"
        Write-Host "补丁包  ：$TempPatchZip"

        $script:Bundles2CommittedSha256 = $null
        try {
            Push-Location -LiteralPath $BundledInstallerDir
            try {
                Invoke-TabletResourceTool -Mode "--patch-bundles" -Target $Bundles2Paths.IndexBin -ZipPath $TempPatchZip -ExpectedIndexSha256 $Bundles2BuildSha256
                $BundlePatchOutput = @("已验证独立资源包与所有写入条目。")
                $BundlePatchExitCode = 0
            }
            finally {
                Pop-Location
            }

            $BundlePatchOutput | ForEach-Object { Write-Host $_ }
            $BundlePatchText = ($BundlePatchOutput | Out-String)
            if ($BundlePatchExitCode -ne 0 -or (Test-ToolOutputFailure -Text $BundlePatchText -ExtraNeedles @("FileNotFound", "Could not load"))) {
                throw "PatchBundle3 failed. Exit code: $BundlePatchExitCode"
            }

            Write-Host "正在校验 Bundles2 写入结果..." -ForegroundColor Yellow
            Assert-Bundles2PatchApplied -ZipPath $TempPatchZip -EntryNames @(
                $InstallInfo.TcBaseItemsPath,
                $TcWordsPath,
                $InstallInfo.TcEndgameMapsPath
            )
            Invoke-TabletResourceTool -Mode "--verify-bundles-zip" -Target $Bundles2Paths.IndexBin -ZipPath $TempPatchZip
            Write-Bundles2InstalledState -RestoreZip $PhysicalRestoreZip | Out-Null
            Write-Host "补丁已写入 Bundles2。" -ForegroundColor Green
        }
        catch {
            if ($_.Exception.Data["Poe2IndexChanged"]) { throw }
            $PatchError = $_.Exception.Message
            if (-not $script:Bundles2CommittedSha256 -or (Get-Poe2Sha256Hex -Path $Bundles2Paths.IndexBin) -ne $script:Bundles2CommittedSha256) {
                throw "未确认本轮 Bundles2 提交或索引已再次变化，不额外写入还原包。原因：$PatchError"
            }
            Write-Warning "Bundles2 写入或读回校验失败，正在自动恢复更新前状态。原因：$PatchError"
            $RestoreScriptPath = Join-Path $CodeToolsRoot "restore_price_patch.ps1"
            Assert-File $RestoreScriptPath "restore_price_patch.ps1"
            $PrevEap = $ErrorActionPreference
            try {
                $ErrorActionPreference = "Continue"
                $CurrentPsHost = $null
                try {
                    $CurrentPsHost = [System.Diagnostics.Process]::GetCurrentProcess().MainModule.FileName
                }
                catch {
                }
                if ([string]::IsNullOrWhiteSpace($CurrentPsHost) -or -not (Test-Path -LiteralPath $CurrentPsHost -PathType Leaf)) {
                    $CurrentPsHost = "powershell.exe"
                }
                $RollbackOutput = @(& $CurrentPsHost -NoProfile -ExecutionPolicy Bypass -File $RestoreScriptPath `
                    -Poe2Dir $Poe2Dir `
                    -PhysicalRestoreZip $PhysicalRestoreZip `
                    -SkipGameDirectoryMutex 2>&1)
                $RollbackExitCode = $LASTEXITCODE
            }
            finally {
                $ErrorActionPreference = $PrevEap
            }
            $RollbackOutput | ForEach-Object { Write-Host ([string]$_) }
            if ($RollbackExitCode -ne 0) {
                throw "Bundles2 写入失败，自动恢复也失败。原始错误：$PatchError；还原退出码：$RollbackExitCode"
            }
            Write-Warning "本次补丁未安装，但 Bundles2 已自动恢复到更新前状态。"
            throw "Bundles2 写入失败，已自动恢复。原始错误：$PatchError"
        }
    }
}
else {
    if (-not [string]::IsNullOrWhiteSpace($InstallSuppressedReason)) {
        Write-Host "已跳过写入游戏文件：$InstallSuppressedReason" -ForegroundColor Yellow
    }
    else {
        Write-Host "已跳过写入游戏文件，仅生成补丁包。" -ForegroundColor Yellow
    }
}

Write-Host ""
if (-not $NoInstall) {
    # Emit only after physical installation and readback have both succeeded.
    if ($UsingCachedPatch) { Write-Output "__POE2_PRICES__cached" }
    elseif ($CoreBuildFailure) { Write-Output "__POE2_PRICES__core" }
    Write-Output ("__POE_TABLET_LAYER__" + $TabletLayerStatus)
    Write-Output ("__POE_WHOLE_TABLETS__" + $WholeTabletLayerStatus)
    if ($WholeTabletLayerStatus -in @("unavailable", "unknown")) {
        Write-Host "整件/暗金碑牌价格未完整生效，请查看日志后重试。" -ForegroundColor Yellow
    }
    if ($TabletLayerStatus -eq "unavailable") {
        Write-Warning "补丁已写入，但碑牌词缀未生效，请重试；详情见日志。"
    }
    elseif ($TabletLayerStatus -eq "unknown") {
        Write-Warning "补丁已写入，但未能确认碑牌词缀结果，请查看日志后重试。"
    }
}
Write-Host "完成。" -ForegroundColor Green
$global:LASTEXITCODE = 0
} # Invoke-Poe2WithFreshIndex
}
catch {
    Write-FriendlyFailure -ErrorRecord $_
    exit 1
}
finally {
    if ($null -ne $script:GameDirectoryMutex) {
        try { $script:GameDirectoryMutex.ReleaseMutex() } catch { }
        $script:GameDirectoryMutex.Dispose()
        $script:GameDirectoryMutex = $null
    }
}
