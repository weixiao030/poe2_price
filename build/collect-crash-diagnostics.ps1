[CmdletBinding()]
param(
    [string]$EngineRoot = (Join-Path $env:APPDATA 'poe-price-patch-desktop\engine'),
    [string]$InstallDirectory,
    [string]$OutputDirectory = ([Environment]::GetFolderPath('Desktop')),
    [switch]$SkipSystemEvents,
    [switch]$SkipHardware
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
        $slashProfile = $env:USERPROFILE.Replace('\', '/')
        foreach ($profilePath in @($encodedProfile, $env:USERPROFILE, $slashProfile)) {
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
    $expected = $null
    if ($bundledManifest.files) {
        $property = $bundledManifest.files.PSObject.Properties[$Relative.Replace('\','/')]
        if ($property) { $expected = [string]$property.Value }
    }
    if (-not (Test-Path -LiteralPath $file -PathType Leaf)) {
        return [ordered]@{ file = $Relative; exists = $false; matches_bundle = $(if ($expected) { $false }) }
    }
    $item = Get-Item -LiteralPath $file
    $algorithm = [Security.Cryptography.SHA256]::Create()
    try {
        $stream = [IO.File]::OpenRead($item.FullName)
        try { $hash = [BitConverter]::ToString($algorithm.ComputeHash($stream)).Replace('-','').ToLowerInvariant() }
        finally { $stream.Dispose() }
    }
    finally { $algorithm.Dispose() }
    return [ordered]@{
        file = $Relative
        exists = $true
        bytes = $item.Length
        version = $item.VersionInfo.FileVersion
        sha256 = $hash
        matches_bundle = $(if ($expected) { $hash -eq $expected })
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
    $bundledManifest = $null
    if ($InstallDirectory) {
        $releasePath = Join-Path $InstallDirectory 'resources\current-release.json'
        if (Test-Path -LiteralPath $releasePath) {
            $release = [IO.File]::ReadAllText($releasePath) | ConvertFrom-Json
        }
        $manifestPath = Join-Path $InstallDirectory 'resources\engine\manifest.json'
        if (Test-Path -LiteralPath $manifestPath) {
            $bundledManifest = [IO.File]::ReadAllText($manifestPath) | ConvertFrom-Json
            $bundledId = $bundledManifest.id
        }
    }
    $files = @('tools\python\poe_python.exe', 'tools\python\python313.dll', 'tools\python\python313.zip',
        'tools\python\python313._pth', 'tools\python\vcruntime140.dll', 'tools\python\vcruntime140_1.dll',
        'tools\python\_ssl.pyd', 'tools\python\_socket.pyd',
        'tools\python\libcrypto-3.dll', 'tools\python\libssl-3.dll',
        'tools\poe2_name_price_patch.py', 'tools\poe2_tablet_refs.py', 'tools\poe2_tablet_prices.py',
        'tools\price_sources\health.py', 'tools\price_sources\league.py', 'tools\price_sources\poecurrency_pricing.py',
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

# A probe can fail before a new build log exists. Only count known signals
# from the desktop log, without copying any of its lines or user settings.
try {
    $mainLog = Join-Path (Split-Path -Parent $EngineRoot) 'logs\main.log'
    if (Test-Path -LiteralPath $mainLog -PathType Leaf) {
        $lines = @(Get-Content -LiteralPath $mainLog -Encoding UTF8 -Tail 4000)
        $signals = [ordered]@{
            access_violation = 'Windows fatal exception: access violation'
            renderer_crash = 'Renderer stopped.*-1073741819'
            interpreter_cache_error = '_PyEval_EvalFrameDefault: Executing a cache'
            invalid_runtime_object = "TypeError: '(?:cell|DictWriter|str_iterator)' object is not|AttributeError: 'str' object has no attribute 'price'"
            probe_failure = '检测工具退出码'
            compatibility_retry = '正在用兼容模式重新生成'
            repeated_failure = '进程再次异常退出'
            core_fallback = '自动降级为 BaseItemTypes'
            cache_fallback = '自动使用当前范围和模式的兼容核心缓存'
        }
        $counts = [ordered]@{ scanned_lines = $lines.Count }
        foreach ($key in $signals.Keys) { $counts[$key] = @($lines -match $signals[$key]).Count }
        Write-Report 'desktop-signals.json' $counts
    }
} catch {
    $issues.Add('Desktop log counts: ' + $_.Exception.Message)
}

# Only the price build log is copied. Do not include launch arguments or settings.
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

if (-not $SkipHardware) {
    try {
        $cpus = @(Get-CimInstance -ClassName Win32_Processor -Property Name -OperationTimeoutSec 8 |
            Select-Object -ExpandProperty Name)
        $memory = @(Get-CimInstance -ClassName Win32_PhysicalMemory -Property Capacity, ConfiguredClockSpeed, Speed -OperationTimeoutSec 8 |
            Select-Object Capacity, ConfiguredClockSpeed, Speed)
        Write-Report 'hardware.json' ([ordered]@{ cpu_models = $cpus; memory = $memory })
    } catch {
        $issues.Add('CPU and memory configuration: ' + $_.Exception.Message)
    }
}

function Get-RecentEvents([hashtable]$Filter, [int]$Limit) {
    try {
        Get-WinEvent -FilterHashtable $Filter -MaxEvents $Limit -ErrorAction Stop
    } catch {
        if ($_.FullyQualifiedErrorId -notlike 'NoMatchingEventsFound*') { throw }
    }
}

if (-not $SkipSystemEvents) {
    try {
        $events = @(Get-RecentEvents -Filter @{
            LogName = 'Application'; Id = 1000; StartTime = (Get-Date).AddDays(-7)
        } -Limit 1000)
        $relevant = @(
            foreach ($event in $events) {
                $xml = [xml]$event.ToXml()
                $fields = [ordered]@{}
                foreach ($entry in $xml.Event.EventData.Data) {
                    $fields[[string]$entry.Name] = [string]$entry.'#text'
                }
                $values = $fields.Values -join "`n"
                if ($values -match 'poe_python\.exe|poe-price-patch-desktop|(?:^|[\\/])物价补丁\.exe') {
                    $details = [ordered]@{}
                    foreach ($key in @('AppName','AppVersion','ModuleName','ModuleVersion','ExceptionCode','FaultingOffset')) {
                        if ($fields.Contains($key)) { $details[$key] = $fields[$key] }
                    }
                    [ordered]@{ time = $event.TimeCreated.ToString('o'); fields = $details }
                }
            }
        )
        Write-Report 'application-errors.json' $relevant
    } catch {
        $issues.Add('Windows Application Error events: ' + $_.Exception.Message)
    }
    try {
        $events = @(Get-RecentEvents -Filter @{
            LogName = 'System'; ProviderName = 'Microsoft-Windows-WHEA-Logger'; StartTime = (Get-Date).AddDays(-7)
        } -Limit 200)
        $summary = @(
            foreach ($group in @($events | Group-Object -Property Id)) {
                [ordered]@{ event_id = [int]$group.Name; count = $group.Count; latest = $group.Group[0].TimeCreated.ToString('o') }
            }
        )
        Write-Report 'whea-summary.json' $summary
    } catch {
        $issues.Add('WHEA summary: ' + $_.Exception.Message)
    }
}

Write-Report 'collection-status.json' ([ordered]@{
    issues = @($issues.ToArray())
    system_events_skipped = [bool]$SkipSystemEvents
    hardware_skipped = [bool]$SkipHardware
    note = 'Event counts alone cannot establish a cause. No game or price engine was started and no game files were read.'
})
[void][IO.Directory]::CreateDirectory($OutputDirectory)
$archive = Join-Path $OutputDirectory ('poe-price-crash-' + $stamp + '-' + [guid]::NewGuid().ToString('N').Substring(0, 6) + '.zip')
try {
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [IO.Compression.ZipFile]::CreateFromDirectory($collection, $archive, [IO.Compression.CompressionLevel]::Optimal, $false)
}
finally {
    if (Test-Path -LiteralPath $collection -PathType Container) {
        Remove-Item -LiteralPath $collection -Recurse -Force -ErrorAction SilentlyContinue
    }
}
Write-Host ('Diagnostics saved: ' + $archive)
if ($issues.Count) { Write-Host 'Some information was unavailable; see collection-status.json in the ZIP.' }
