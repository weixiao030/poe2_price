[CmdletBinding()]
param(
    [string]$EngineRoot = (Join-Path $env:APPDATA 'poe-price-patch-desktop\engine'),
    [string]$InstallDirectory,
    [string]$OutputDirectory = ([Environment]::GetFolderPath('Desktop')),
    [switch]$SkipSystemEvents
)

# Read-only collection. Do not start Python, the updater, or any game tools.
$ErrorActionPreference = 'Stop'
$utf8 = New-Object System.Text.UTF8Encoding($false)
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$collection = Join-Path ([IO.Path]::GetTempPath()) ('poe-price-crash-' + [guid]::NewGuid().ToString('N'))
[void][IO.Directory]::CreateDirectory($collection)
$issues = New-Object 'System.Collections.Generic.List[string]'

function Protect-Paths([string]$Text) {
    if ($env:USERPROFILE) {
        $encodedProfile = (ConvertTo-Json -InputObject $env:USERPROFILE -Compress).Trim('"')
        foreach ($profilePath in @($encodedProfile, $env:USERPROFILE)) {
            $Text = [regex]::Replace($Text, [regex]::Escape($profilePath), '%USERPROFILE%', 'IgnoreCase')
        }
    }
    return $Text
}

function Write-Report([string]$Name, $Value) {
    $json = ConvertTo-Json -InputObject $Value -Depth 12
    [IO.File]::WriteAllText((Join-Path $collection $Name), (Protect-Paths $json), $utf8)
}

function Get-Identity([string]$Root, [string]$Relative) {
    $file = Join-Path $Root $Relative
    if (-not (Test-Path -LiteralPath $file -PathType Leaf)) {
        return [ordered]@{ file = $Relative; exists = $false }
    }
    $item = Get-Item -LiteralPath $file
    return [ordered]@{
        file = $Relative
        exists = $true
        bytes = $item.Length
        version = $item.VersionInfo.FileVersion
        sha256 = (Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash.ToLowerInvariant()
    }
}

try {
    $installs = @(
        foreach ($root in @('HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall',
                'HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall',
                'HKLM:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall')) {
            Get-ItemProperty -Path ($root + '\*') -ErrorAction SilentlyContinue |
                Where-Object { [string]$_.DisplayName -match '^POE 物价补丁(?:\s|$)' } |
                Select-Object DisplayName, DisplayVersion, InstallLocation, DisplayIcon
        }
    )
    if (-not $InstallDirectory) {
        $InstallDirectory = $installs | Where-Object { $_.InstallLocation } |
            Select-Object -First 1 -ExpandProperty InstallLocation
    }
    if (-not $InstallDirectory) {
        $icon = $installs | Where-Object { $_.DisplayIcon } | Select-Object -First 1 -ExpandProperty DisplayIcon
        if ($icon) {
            $exePath = [regex]::Match($icon, '^(?:"(?<path>[^"]+)"|(?<path>.*?))(?:,\s*-?\d+)?$').Groups['path'].Value
            $InstallDirectory = Split-Path -Parent $exePath
        }
    }
    $ready = $null
    if (Test-Path -LiteralPath (Join-Path $EngineRoot '.ready')) {
        $ready = [IO.File]::ReadAllText((Join-Path $EngineRoot '.ready')).Trim()
    }
    $release = $null
    $bundledId = $null
    if ($InstallDirectory) {
        $releasePath = Join-Path $InstallDirectory 'resources\current-release.json'
        if (Test-Path -LiteralPath $releasePath) {
            $release = [IO.File]::ReadAllText($releasePath) | ConvertFrom-Json
        }
        $manifestPath = Join-Path $InstallDirectory 'resources\engine\manifest.json'
        if (Test-Path -LiteralPath $manifestPath) {
            $bundledId = ([IO.File]::ReadAllText($manifestPath) | ConvertFrom-Json).id
        }
    }
    $files = @('tools\python\poe_python.exe', 'tools\python\python313.dll',
        'tools\python\_ssl.pyd', 'tools\python\_socket.pyd',
        'tools\python\libcrypto-3.dll', 'tools\python\libssl-3.dll',
        'tools\poe2_tablet_worker.py', 'tools\build_poe2scout_price_patch.py',
        'tools\update_price_patch.ps1', 'tools\poe2_patch_common.ps1')
    Write-Report 'runtime.json' ([ordered]@{
        collected_at = (Get-Date).ToString('o')
        os_version = [Environment]::OSVersion.VersionString
        powershell_version = $PSVersionTable.PSVersion.ToString()
        installed_apps = $installs
        release = $release
        engine_root = $EngineRoot
        engine_ready = $ready
        bundled_manifest_id = $bundledId
        engine_matches_bundle = $(if ($bundledId) { $ready -eq $bundledId } else { $null })
        files = @($files | ForEach-Object { Get-Identity $EngineRoot $_ })
    })
} catch {
    $issues.Add('Runtime identity: ' + $_.Exception.Message)
}

# Only the build logs are collected; settings, credentials and game files are excluded.
foreach ($relative in @('output\poe2_price_patch_latest\price_patch_build.log')) {
    $file = Join-Path $EngineRoot $relative
    if (Test-Path -LiteralPath $file -PathType Leaf) {
        try {
            $tail = Get-Content -LiteralPath $file -Encoding UTF8 -Tail 2000
            [IO.File]::WriteAllText((Join-Path $collection 'poe2-build.log'), (Protect-Paths ($tail -join "`r`n")), $utf8)
        } catch {
            $issues.Add('Build log: ' + $_.Exception.Message)
        }
    }
}

if (-not $SkipSystemEvents) {
    try {
        $events = @(Get-WinEvent -FilterHashtable @{
            LogName = 'Application'; Id = 1000; StartTime = (Get-Date).AddDays(-7)
        } -MaxEvents 1000 -ErrorAction Stop)
        $relevant = @(
            foreach ($event in $events) {
                $xml = [xml]$event.ToXml()
                $fields = [ordered]@{}
                foreach ($entry in $xml.Event.EventData.Data) {
                    $fields[[string]$entry.Name] = [string]$entry.'#text'
                }
                $values = $fields.Values -join "`n"
                if ($values -match 'poe_python\.exe|poe-price-patch-desktop|[\\/]物价补丁\.exe') {
                    [ordered]@{ time = $event.TimeCreated.ToString('o'); record_id = $event.RecordId; fields = $fields }
                }
            }
        )
        Write-Report 'application-errors.json' $relevant
    } catch {
        $issues.Add('Windows Application Error events: ' + $_.Exception.Message)
    }
}

Write-Report 'collection-status.json' ([ordered]@{
    issues = @($issues.ToArray())
    system_events_skipped = [bool]$SkipSystemEvents
    note = 'No matching event does not rule out a crash. No process was started and no game files were read.'
})
[void][IO.Directory]::CreateDirectory($OutputDirectory)
$archive = Join-Path $OutputDirectory ('poe-price-crash-' + $stamp + '-' + [guid]::NewGuid().ToString('N').Substring(0, 6) + '.zip')
Compress-Archive -Path (Join-Path $collection '*') -DestinationPath $archive
Remove-Item -LiteralPath $collection -Recurse -Force
Write-Host ('Diagnostics saved: ' + $archive)
if ($issues.Count) { Write-Host 'Some information was unavailable; see collection-status.json in the ZIP.' }
