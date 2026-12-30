import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
COMMON = ROOT / "物价补丁" / "tools" / "poe2_patch_common.ps1"
PAYLOAD_COMMON = ROOT / "desktop" / ".runtime" / "tools" / "poe2_patch_common.ps1"
UPDATE = ROOT / "物价补丁" / "tools" / "update_price_patch.ps1"
PAYLOAD_UPDATE = ROOT / "desktop" / ".runtime" / "tools" / "update_price_patch.ps1"
RESTORE = ROOT / "物价补丁" / "tools" / "restore_price_patch.ps1"
PAYLOAD_RESTORE = ROOT / "desktop" / ".runtime" / "tools" / "restore_price_patch.ps1"


def test_ggpk_extract_failure_names_an_absolute_dat_path_once():
    update = UPDATE.read_text(encoding="utf-8-sig")
    start = update.index("function Get-DisplayLanguageName")
    end = update.index("function Write-FriendlyFailure", start)
    helpers = update[start:end]
    output = run_powershell(helpers + r'''
$message = Convert-ErrorMessage 'GGPKExtractor did not refresh required file: C:\Users\Player\output\data\data_balance_traditional chinese_baseitemtypes.datc64. Log: C:\Users\Player\output\dat_files_latest_extract.log'
if ($message -match 'datc64\.datc64') { throw 'duplicated datc64 suffix' }
if ($message -notmatch 'BaseItemTypes\.datc64') { throw $message }
Write-Output $message
''')
    assert "从 Content.ggpk 提取后没有刷新必要文件：" in output
    assert output.count("datc64") == 1
    assert "dat_files_latest_extract.log" in output


def test_ggpk_batch_extract_failure_keeps_game_path_and_log():
    update = UPDATE.read_text(encoding="utf-8-sig")
    start = update.index("function Get-DisplayLanguageName")
    end = update.index("function Write-FriendlyFailure", start)
    helpers = update[start:end]
    output = run_powershell(helpers + r'''
$message = Convert-ErrorMessage 'Failed to extract 繁体中文 BaseItemTypes（游戏路径：data/balance/traditional chinese/baseitemtypes.datc64）. Exit code: 2. Log: C:\Users\Player\output\dat_files_latest_extract.log'
if ($message -notmatch '繁体中文 BaseItemTypes\.datc64') { throw $message }
if ($message -notmatch 'data/balance/traditional chinese/baseitemtypes\.datc64') { throw $message }
if ($message -notmatch 'dat_files_latest_extract\.log') { throw $message }
Write-Output $message
''')
    assert "提取 繁体中文 BaseItemTypes.datc64 失败" in output
    assert "游戏内路径：data/balance/traditional chinese/baseitemtypes.datc64" in output
    assert "dat_files_latest_extract.log" in output


def test_ggpk_retries_never_promote_partial_files_or_mix_generations(tmp_path):
    helpers = UPDATE.read_text(encoding="utf-8-sig")
    helpers = helpers[helpers.index("function Get-DisplayLanguageName"):helpers.index("function Write-FriendlyFailure")]
    output = run_powershell(f". {ps_quote(COMMON)}; $dir = {ps_quote(tmp_path)}; " + helpers + r'''
$ErrorActionPreference = 'Stop'
$BundledBundleExtractorExe = 'Invoke-ExtractFixture'
$script:attempt = 0
function Invoke-ExtractFixture ($mode, $target, $list, $outDir) {
    if ($mode -ne '--extract-ggpk-list') { throw "wrong mode" }
    $script:attempt++
    $paths = [System.IO.File]::ReadAllLines($list)
    if ($paths[0] -ne 'data/balance/traditional chinese/baseitemtypes.datc64') { throw 'path' }
    $global:LASTEXITCODE = 2
    if ($script:attempt -eq 1) {
        [IO.File]::WriteAllText((Join-Path $outDir '000000.bin'), 'first')
        "Extracted [1/2]: $($paths[0])"
    }
    else {
        [IO.File]::WriteAllText((Join-Path $outDir '000000.bin'), 'partial')
        [IO.File]::WriteAllText((Join-Path $outDir '000001.bin'), 'second')
        "Extracted [2/2]: $($paths[1])"
        'Error: Failed to extract ' + $paths[0] + ': Cannot find bundle: "Bundles2/EniBundle/4.bundle.bin" in GGPK'
    }
}
$entries = @(
    [pscustomobject]@{ Path='data/balance/traditional chinese/baseitemtypes.datc64'; Destination=(Join-Path $dir 'base.datc64'); Required=$true }
    [pscustomobject]@{ Path='data/balance/words.datc64'; Destination=(Join-Path $dir 'words.datc64'); Required=$false }
)
[IO.File]::WriteAllText($entries[0].Destination, 'old')
$log = Join-Path $dir 'test.log'
$result = Invoke-Poe2BundleExtractBatch -IndexPath 'test ggpk' -Entries $entries -LogPath $log -MaxAttempts 2 -RetryDelaySeconds 0 -Ggpk
if ($script:attempt -ne 2 -or $result.Entries.Count -or $result.Missing.Count -ne 1) { throw 'batch' }
if ((Test-Path -LiteralPath $entries[0].Destination) -or (Test-Path -LiteralPath $entries[1].Destination)) { throw 'stale cache' }
$cause = Get-Poe2ExtractFailureDetail -Result $result -GamePath $entries[0].Path
$message = Convert-ErrorMessage "Failed to extract 繁体中文 BaseItemTypes（游戏路径：$($entries[0].Path)）. Exit code: 2. Log: $log | $cause"
if ($message -notmatch '用原补丁工具还原' -or $message -notmatch 'EniBundle/4.bundle.bin') { throw $message }
Write-Output 'diagnosed'
''')
    assert 'diagnosed' in output
    assert 'EniBundle/4.bundle.bin' in (tmp_path / 'test.log').read_text(encoding='utf-8-sig')


def test_bundle_batch_keeps_only_complete_files_on_partial_success(tmp_path):
    output = run_powershell(f". {ps_quote(COMMON)}; $dir = {ps_quote(tmp_path)}; " + r'''
$ErrorActionPreference = 'Stop'
$BundledBundleExtractorExe = 'Invoke-ExtractFixture'
function Invoke-ExtractFixture ($mode, $target, $list, $outDir) {
    if ($mode -ne '--extract-list') { throw 'wrong mode' }
    $global:LASTEXITCODE = 2
    [IO.File]::WriteAllText((Join-Path $outDir '000000.bin'), 'good')
    [IO.File]::WriteAllText((Join-Path $outDir '000001.bin'), '')
    [IO.File]::WriteAllText((Join-Path $outDir '000002.bin'), 'wrong')
    'Extracted [1/3]: a'
    'Extracted [2/3]: b'
    'Extracted [3/3]: other'
}
$entries = @('a','b','c') | ForEach-Object {
    [pscustomobject]@{ Path=$_; Destination=(Join-Path $dir $_); Required=($_ -eq 'a') }
}
$result = Invoke-Poe2BundleExtractBatch -IndexPath index -Entries $entries -LogPath (Join-Path $dir 'log') -MaxAttempts 1
if ($result.Entries.Count -ne 1 -or $result.Missing.Count -ne 2) { throw 'incorrect missing count' }
Write-Output 'passed'
''')
    assert 'passed' in output
    assert (tmp_path / 'a').read_text() == 'good'
    assert not (tmp_path / 'b').exists() and not (tmp_path / 'c').exists()


def test_mixed_extraction_keeps_core_and_discards_incomplete_tablets(tmp_path):
    update = UPDATE.read_text(encoding="utf-8-sig")
    start = update.index("    $ExtractEntries = New-Object", update.index('$MissingTabletFiles = @()'))
    batch = update[start:update.index("    $EnglishBaseItemsUnavailable =", start)]
    cleanup = update[update.index("function Remove-FileIfInside"):update.index("function Stop-LegacyInstallerProcesses")]
    assert batch.count("Invoke-Poe2BundleExtractBatch") == 1
    inputs = ("EnBaseItems TcBaseItems TcEndgameMaps EnWords TcWords UniqueGoldPrices TabletTemplateIt "
              "TabletTemplateCsd TabletMapCsd TabletGlobalCsd TabletMods TabletStats TabletTags").split()
    paths = "\n".join(f"${name} = {ps_quote(tmp_path / name)}" for name in inputs)
    output = run_powershell(f". {ps_quote(COMMON)}; $LatestDir = {ps_quote(tmp_path)}; " + cleanup + paths + r'''
$ErrorActionPreference = 'Stop'
$ExtractLog = Join-Path $LatestDir 'batch.log'
$GameMode = 'GGPK'
$ContentGgpk = 'fixture'
$PatchIslandRumourHintsEnabled = $SupportsUniqueWords = $PatchWordsEnabled = $PatchTabletAffixesEnabled = $true
$InstallInfo = @{ EnBaseItemsPath='base'; TcBaseItemsPath='zh-base'; TcEndgameMapsPath='maps' }
$TcWordsPath = 'zh-words'
$BundledBundleExtractorExe = 'Invoke-ExtractFixture'
$script:attempt = 0
function Invoke-ExtractFixture ($mode, $target, $list, $outDir) {
    $script:attempt++
    $paths = [System.IO.File]::ReadAllLines($list)
    if ($mode -ne '--extract-ggpk-list' -or $paths.Count -ne 13) { throw 'expected one batch of 13' }
    for ($i=0; $i -lt 12; $i++) {
        [IO.File]::WriteAllText((Join-Path $outDir ('{0:D6}.bin' -f $i)), 'fresh')
        "Extracted [$($i + 1)/13]: $($paths[$i])"
    }
    'Error: File not found in bundle: ' + $paths[12]
    $global:LASTEXITCODE = 2
}
[IO.File]::WriteAllText($TabletTags, 'stale')
''' + batch + r'''
if ($script:attempt -ne 1 -or $FoundByPath.Count -ne 6) { throw 'unnecessary retry or mixed files' }
if ($MissingTabletFiles.Count -ne 1 -or $MissingTabletFiles[0].Required) { throw 'tablet optional flag' }
Write-Output 'done'
''')
    assert "普通物价继续处理" in output and "done" in output
    for name in inputs[:6]:
        assert (tmp_path / name).read_text() == "fresh"
    for name in inputs[6:]:
        assert not (tmp_path / name).exists()
    assert "data/balance/tags.datc64" in (tmp_path / "batch.log").read_text(encoding="utf-8-sig")


def ps_quote(path: Path) -> str:
    return "'" + str(path).replace("'", "''") + "'"


def run_powershell(script: str) -> str:
    result = subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-Command",
            "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new(); " + script,
        ],
        cwd=ROOT,
        text=True,
        encoding="utf-8",
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout.strip()


def test_manual_selection_accepts_game_root_and_bundles2_child(tmp_path: Path):
    game = tmp_path / "manual game"
    bundles = game / "Bundles2"
    bundles.mkdir(parents=True)
    (bundles / "_.index.bin").write_bytes(b"index")

    output = run_powershell(
        f". {ps_quote(COMMON)}; "
        f"$root = Resolve-Poe2GameDirectorySelection -Mode manual -ManualPath {ps_quote(game)}; "
        f"$child = Resolve-Poe2GameDirectorySelection -Mode manual -ManualPath {ps_quote(bundles)}; "
        'Write-Output "$root`n$child"'
    )

    expected = str(game.resolve())
    assert output.splitlines() == [expected, expected]


def test_auto_selection_prefers_patch_parent(tmp_path: Path):
    preferred = tmp_path / "preferred"
    fallback = tmp_path / "fallback"
    (preferred / "Bundles2").mkdir(parents=True)
    fallback.mkdir()
    (preferred / "Bundles2" / "_.index.bin").write_bytes(b"index")
    (fallback / "Content.ggpk").write_bytes(b"ggpk")

    output = run_powershell(
        f". {ps_quote(COMMON)}; "
        "$selected = Resolve-Poe2GameDirectorySelection "
        f"-Mode auto -PreferredRoot {ps_quote(preferred)} "
        f"-AdditionalPaths @({ps_quote(fallback)}); "
        "Write-Output $selected"
    )

    assert output == str(preferred.resolve())


def test_wegame_library_discovers_china_release_name(tmp_path: Path):
    library = tmp_path / "WeGameApps" / "rail_apps"
    game = library / "流放之路：降临"
    (game / "Bundles2").mkdir(parents=True)
    (game / "Bundles2" / "_.index.bin").write_bytes(b"index")
    (game / "wegame.ini").write_text("wegame", encoding="utf-8")
    (game / "rail_api64.dll").write_bytes(b"rail")

    output = run_powershell(
        f". {ps_quote(COMMON)}; "
        "$selected = Resolve-Poe2GameDirectorySelection "
        f"-Mode auto -AdditionalWeGameRoots @({ps_quote(library)}) "
        "-IgnoreSavedDirectory -SkipSystemGameDiscovery; "
        "$info = Get-Poe2InstallInfo -Poe2Dir $selected; "
        'Write-Output "$selected`n$($info.InstallKind)`n$($info.DisplayName)"'
    )

    assert output.splitlines() == [
        str(game.resolve()),
        "CN-WeGame-Bundles2",
        "国服 WeGame Bundles2",
    ]


def test_auto_selection_rejects_ambiguous_discovered_clients(tmp_path: Path):
    library = tmp_path / "WeGameApps" / "rail_apps"
    for name in ("流放之路：降临", "Path of Exile 2"):
        game = library / name
        (game / "Bundles2").mkdir(parents=True)
        (game / "Bundles2" / "_.index.bin").write_bytes(b"index")

    output = run_powershell(
        f". {ps_quote(COMMON)}; "
        "try { Resolve-Poe2GameDirectorySelection "
        f"-Mode auto -AdditionalWeGameRoots @({ps_quote(library)}) "
        "-IgnoreSavedDirectory -SkipSystemGameDiscovery; "
        "throw 'expected ambiguity' } "
        "catch { if ($_.Exception.Message -eq 'expected ambiguity') { throw }; "
        'Write-Output $_.Exception.Message }'
    )

    assert "自动识别到多个 POE2 客户端" in output
    assert "手动选择" in output


def test_saved_directory_round_trip_and_stale_path_is_ignored(tmp_path: Path):
    game = tmp_path / "saved game"
    settings = tmp_path / "state" / "settings.json"
    (game / "Bundles2").mkdir(parents=True)
    (game / "Bundles2" / "_.index.bin").write_bytes(b"index")

    output = run_powershell(
        f". {ps_quote(COMMON)}; "
        f"Save-Poe2GameDirectory -Poe2Dir {ps_quote(game)} -SettingsPath {ps_quote(settings)} | Out-Null; "
        f"$saved = Get-Poe2SavedGameDirectory -SettingsPath {ps_quote(settings)}; "
        f"Remove-Item -LiteralPath {ps_quote(game / 'Bundles2' / '_.index.bin')} -Force; "
        f"$stale = Get-Poe2SavedGameDirectory -SettingsPath {ps_quote(settings)}; "
        'Write-Output "$saved`n$([string]::IsNullOrWhiteSpace($stale))"'
    )

    assert output.splitlines() == [str(game.resolve()), "True"]


def test_environment_directory_overrides_saved_auto_choice(tmp_path: Path):
    saved_game = tmp_path / "saved game"
    env_game = tmp_path / "environment game"
    settings = tmp_path / "state" / "settings.json"
    for game in (saved_game, env_game):
        (game / "Bundles2").mkdir(parents=True)
        (game / "Bundles2" / "_.index.bin").write_bytes(b"index")

    output = run_powershell(
        f". {ps_quote(COMMON)}; "
        f"Save-Poe2GameDirectory -Poe2Dir {ps_quote(saved_game)} -SettingsPath {ps_quote(settings)} | Out-Null; "
        "$previous = $env:POE2_GAME_DIR; "
        f"try {{ $env:POE2_GAME_DIR = {ps_quote(env_game)}; "
        "$selected = Resolve-Poe2GameDirectorySelection -Mode auto "
        f"-SettingsPath {ps_quote(settings)} -SkipSystemGameDiscovery; Write-Output $selected }} "
        "finally { if ([string]::IsNullOrWhiteSpace($previous)) { Remove-Item Env:POE2_GAME_DIR -ErrorAction SilentlyContinue } "
        "else { $env:POE2_GAME_DIR = $previous } }"
    )

    assert output == str(env_game.resolve())


def test_poe2_official_registry_install_location_is_discovered(tmp_path: Path):
    game = tmp_path / "Path of Exile 2"
    game.mkdir()
    (game / "Content.ggpk").write_bytes(b"ggpk")
    normalized_game = str(game.resolve()).rstrip("\\")

    output = run_powershell(
        f". {ps_quote(COMMON)}; "
        "function global:Get-ItemProperty { "
        "param([string]$LiteralPath, [string]$Path, [object]$ErrorAction); "
        "$key = if (-not [string]::IsNullOrWhiteSpace($LiteralPath)) { $LiteralPath } else { $Path }; "
        "if ($key -eq 'HKCU:\\Software\\GrindingGearGames\\Path of Exile 2') { "
        f"return [pscustomobject]@{{ InstallLocation = {ps_quote(game)} }} "
        "} }; "
        f"$candidate = @(Get-Poe2GameDirectoryCandidates -IgnoreSavedDirectory | Where-Object {{ $_.Path.TrimEnd('\\') -eq {ps_quote(normalized_game)} }}); "
        "if ($candidate.Count -ne 1) { throw 'official registry candidate missing' }; "
        'Write-Output "$($candidate[0].Source)`n$($candidate[0].Mode)`n$($candidate[0].Priority)"'
    )

    assert output.splitlines() == ["GGG 官服注册表", "GGPK", "15"]


def test_saved_and_registry_paths_with_trailing_separator_are_deduplicated(
    tmp_path: Path,
):
    game = tmp_path / "Path of Exile 2"
    settings = tmp_path / "state" / "settings.json"
    game.mkdir()
    (game / "Content.ggpk").write_bytes(b"ggpk")
    normalized_game = str(game.resolve()).rstrip("\\")
    registry_game = normalized_game + "\\"

    output = run_powershell(
        f". {ps_quote(COMMON)}; "
        f"Save-Poe2GameDirectory -Poe2Dir {ps_quote(game)} -SettingsPath {ps_quote(settings)} | Out-Null; "
        "function global:Get-ItemProperty { "
        "param([string]$LiteralPath, [string]$Path, [object]$ErrorAction); "
        "$key = if (-not [string]::IsNullOrWhiteSpace($LiteralPath)) { $LiteralPath } else { $Path }; "
        "if ($key -eq 'HKCU:\\Software\\GrindingGearGames\\Path of Exile 2') { "
        f"return [pscustomobject]@{{ InstallLocation = {ps_quote(registry_game)} }} "
        "} }; "
        f"$candidate = @(Get-Poe2GameDirectoryCandidates -SettingsPath {ps_quote(settings)} | Where-Object {{ $_.Path.TrimEnd('\\') -eq {ps_quote(normalized_game)} }}); "
        "if ($candidate.Count -ne 1) { throw 'duplicate official registry candidate' }; "
        'Write-Output "$($candidate[0].Source)`n$($candidate[0].Priority)"'
    )

    assert output.splitlines() == ["最近使用的游戏目录", "8"]


def test_gui_exposes_auto_and_manual_directory_modes():
    update = UPDATE.read_text(encoding="utf-8-sig")
    for expected in (
        "System.Windows.Forms.FolderBrowserDialog",
        "自动识别游戏文件夹",
        "手动选择游戏文件夹",
        'Resolve-Poe2GameDirectorySelection -Mode "auto"',
        'Resolve-Poe2GameDirectorySelection -Mode "manual"',
    ):
        assert expected in update


def test_restore_uses_the_shared_directory_selector_and_game_mutex():
    restore = RESTORE.read_text(encoding="utf-8-sig")
    assert "Show-Poe2GameDirectorySelectionDialog" in restore
    assert "Save-Poe2GameDirectory -Poe2Dir $Poe2Dir" in restore
    assert "Enter-Poe2GameDirectoryMutex -Poe2Dir $Poe2Dir" in restore
    assert "[switch]$SkipGameDirectoryMutex" in restore
    assert "$Poe2Dir = (Split-Path -Parent $RepoRoot)" not in restore


def test_launcher_and_scripts_use_game_scoped_concurrency_guards():
    common = COMMON.read_text(encoding="utf-8-sig")
    update = UPDATE.read_text(encoding="utf-8-sig")
    launcher = (ROOT / "desktop/src/main/index.ts").read_text(encoding="utf-8")

    assert '"Local\\Poe2PricePatch-Game-"' in common
    assert "requestSingleInstanceLock" in launcher
    assert "-SkipGameDirectoryMutex" in update








def test_restore_directory_dialog_constructs_without_opening_window(tmp_path: Path):
    game = tmp_path / "restore gui game"
    (game / "Bundles2").mkdir(parents=True)
    (game / "Bundles2" / "_.index.bin").write_bytes(b"index")

    output = run_powershell(
        f". {ps_quote(COMMON)}; "
        "$tokens = $null; $errors = $null; "
        f"$ast = [System.Management.Automation.Language.Parser]::ParseFile({ps_quote(COMMON)}, [ref]$tokens, [ref]$errors); "
        "$definition = $ast.FindAll({ param($node) "
        "$node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and "
        "$node.Name -eq 'Show-Poe2GameDirectorySelectionDialog' }, $true) | Select-Object -First 1; "
        "$text = $definition.Extent.Text.Replace('$Result = $Form.ShowDialog()', "
        "'$Result = [System.Windows.Forms.DialogResult]::Cancel'); "
        ". ([scriptblock]::Create($text)); "
        f"try {{ Show-Poe2GameDirectorySelectionDialog -PreferredRoot {ps_quote(game)}; throw 'dialog did not cancel' }} "
        "catch { if ($_.Exception.Message -ne '已取消游戏目录选择。') { throw } }; "
        'Write-Output "RESTORE_GUI_OK"'
    )

    assert output == "RESTORE_GUI_OK"


def test_release_payload_copies_stay_in_sync():
    assert COMMON.read_bytes() == PAYLOAD_COMMON.read_bytes()
    assert UPDATE.read_bytes() == PAYLOAD_UPDATE.read_bytes()
    assert RESTORE.read_bytes() == PAYLOAD_RESTORE.read_bytes()


def test_gui_and_update_scripts_forward_explicit_league_without_cross_season_fallback():
    gui = (ROOT / "desktop/src/renderer/stores/app.ts").read_text(encoding="utf-8")
    update = UPDATE.read_text(encoding="utf-8-sig")
    common = COMMON.read_text(encoding="utf-8-sig")

    for expected in (
        "getLeagues",
        "selectedLeague",
        "ScoutLeague",
        "PoeNinjaLeague",
        "leagueIsCurrent",
    ):
        assert expected in gui
    assert '"--fallback-price-sources"' in update
    assert '"--resolved-leagues"' in update
    assert '"--league-is-current"' in update
    assert "PoeCurrencySeason" in update
    assert "Get-PoePatchChinaSummaryUrl" in update
    assert "$UseChinaPriceSource = $IsChinaClient" in update
    assert "Resolve-PoePatchLeagueSelection" in update
    assert "$CanUseSeasonCache" in update
    assert "ConvertTo-PoePatchBoolean" in common
    assert "Get-PoePatchLeagueCacheToken" in common




def test_powershell_league_parser_handles_string_booleans_without_mixing_seasons(tmp_path):
    output = run_powershell(
        f". {ps_quote(COMMON)}; "
        f"$env:POE2_PATCH_ROOT={ps_quote(tmp_path)}; "
        "function global:Invoke-RestMethod { "
        "param([string]$Uri,[hashtable]$Headers,[int]$TimeoutSec); "
        "return @("
        "[pscustomobject]@{Value='Old';ShortName='old';IsCurrent='false';IsHardcore='false'},"
        "[pscustomobject]@{Value='Current';ShortName='current';IsCurrent='true';IsHardcore='false'},"
        "[pscustomobject]@{Value='HC Current';ShortName='currenthc';IsCurrent='true';IsHardcore='true'}) "
        "}; "
        "$items=@(Get-PoePatchLeagueOptions -GameVersion poe2); "
        "if($items.Count -ne 2 -or $items[0].PoeNinjaLeague -ne 'Current' -or $items[1].IsCurrent){throw 'season parser mismatch'}; "
        "Write-Output 'STRING_BOOLEAN_SEASON_PARSE_OK'"
    )
    assert output == "STRING_BOOLEAN_SEASON_PARSE_OK"


def test_powershell_league_parser_keeps_newest_current_first_during_transition(tmp_path):
    output = run_powershell(
        f". {ps_quote(COMMON)}; "
        f"$env:POE2_PATCH_ROOT={ps_quote(tmp_path)}; "
        "function global:Invoke-RestMethod { "
        "param([string]$Uri,[hashtable]$Headers,[int]$TimeoutSec); "
        "return @("
        "[pscustomobject]@{Value='Forbidden Rites';ShortName='forbiddenrites';IsCurrent=$true;IsHardcore=$false},"
        "[pscustomobject]@{Value='HC Forbidden Rites';ShortName='forbiddenriteshc';IsCurrent=$true;IsHardcore=$true},"
        "[pscustomobject]@{Value='Runes of Aldur';ShortName='runes';IsCurrent=$true;IsHardcore=$false}) "
        "}; "
        "$items=@(Get-PoePatchLeagueOptions -GameVersion poe2); "
        "if($items.Count -ne 2 -or $items[0].PoeNinjaLeague -ne 'Forbidden Rites' -or $items[1].PoeNinjaLeague -ne 'Runes of Aldur' -or $items[0].Label -ne 'Forbidden Rites（最新）' -or $items[1].Label -ne 'Runes of Aldur'){throw 'newest season or label was not kept first'}; "
        "Write-Output 'NEWEST_CURRENT_SEASON_FIRST_OK'"
    )
    assert output == "NEWEST_CURRENT_SEASON_FIRST_OK"


def test_powershell_league_parser_does_not_invent_a_season_when_discovery_fails(tmp_path):
    output = run_powershell(
        f". {ps_quote(COMMON)}; "
        f"$env:POE2_PATCH_ROOT={ps_quote(tmp_path)}; "
        "function global:Invoke-RestMethod { throw 'simulated timeout' }; "
        "$failed=$false; try { $null=@(Get-PoePatchLeagueOptions -GameVersion poe2) } catch { $failed=$true }; "
        "if(-not $failed) { throw 'fabricated league' }; "
        "Write-Output 'NO_FABRICATED_SEASON_OK'"
    )
    assert output == "NO_FABRICATED_SEASON_OK"


def test_powershell_ggpk_installer_dependencies_are_repaired_from_extractor(tmp_path: Path):
    installer = tmp_path / "一键安装特殊补丁工具"
    fallback = tmp_path / "tools" / "GGPKExtractor"
    installer.mkdir(parents=True)
    fallback.mkdir(parents=True)
    required = (
        "LibBundle3.dll",
        "LibBundledGGPK3.dll",
        "LibGGPK3.dll",
        "SystemExtensions.dll",
        "oo2core.dll",
        "vcruntime140.dll",
    )
    for name in required:
        (fallback / name).write_bytes(name.encode("ascii"))
    (installer / "LibGGPK3.dll").unlink(missing_ok=True)

    output = run_powershell(
        f". {ps_quote(COMMON)}; "
        f"$copied=@(Ensure-Poe2GgpkInstallerDependencies -BundledInstallerDir {ps_quote(installer)} -FallbackDirectories @({ps_quote(fallback)})); "
        f"$required=@({','.join(repr(name) for name in required)}); "
        "if($copied -notcontains 'LibGGPK3.dll' -or @($required | Where-Object { -not (Test-Path (Join-Path "
        f"{ps_quote(installer)} $_) -PathType Leaf) }}).Count -ne 0) {{ throw 'GGPK dependency repair mismatch' }}; "
        "Write-Output 'GGPK_DEPENDENCY_REPAIR_OK'"
    )
    assert output == "GGPK_DEPENDENCY_REPAIR_OK"




def test_explicit_poe1_league_uses_seasoned_fallback_chain():
    update = (ROOT / "物价补丁" / "tools" / "update_poe1_price_patch.ps1").read_text(
        encoding="utf-8-sig"
    )
    gui = (ROOT / "desktop/src/renderer/stores/app.ts").read_text(encoding="utf-8")
    assert "PoeNinjaLeague" in gui
    assert '"--fallback-price-sources", "poe2scout"' in update
    assert '"--league-is-current"' in update
    assert "league_is_current" in update
    assert "Resolve-PoePatchLeagueSelection" in update


def test_wegame_client_with_stray_content_ggpk_stays_china_bundles2(tmp_path: Path):
    game = tmp_path / "WeGameApps" / "rail_apps" / "流放之路：降临(2002052)"
    (game / "Bundles2").mkdir(parents=True)
    (game / "Bundles2" / "_.index.bin").write_bytes(b"index")
    (game / "wegame.ini").write_text("wegame", encoding="utf-8")
    (game / "rail_api64.dll").write_bytes(b"rail")
    # Even a file with a valid GGPK header must not hijack a WeGame Bundles2 install.
    (game / "Content.ggpk").write_bytes(b"\x10\x00\x00\x00GGPK\x02\x00\x00\x00rest")

    output = run_powershell(
        f". {ps_quote(COMMON)}; "
        "function global:Get-Poe2ConfigLanguage { param([string]$Poe2Dir = '') return 'zh-TW' }; "
        f"$info = Get-Poe2InstallInfo -Poe2Dir {ps_quote(game)}; "
        'Write-Output "$($info.Mode)`n$($info.InstallKind)`n$($info.DisplayName)`n$($info.LanguageName)"'
    )

    assert output.splitlines() == [
        "Bundles2",
        "CN-WeGame-Bundles2",
        "国服 WeGame Bundles2",
        "Simplified Chinese",
    ]


def test_wegame_path_recognizes_china_bundles2_even_with_stray_ggpk_and_no_dlls(tmp_path: Path):
    game = tmp_path / "WeGameApps" / "rail_apps" / "流放之路：降临(2002052)"
    (game / "Bundles2").mkdir(parents=True)
    (game / "Bundles2" / "_.index.bin").write_bytes(b"index")
    (game / "Content.ggpk").write_bytes(b"")

    output = run_powershell(
        f". {ps_quote(COMMON)}; "
        f"$info = Get-Poe2InstallInfo -Poe2Dir {ps_quote(game)}; "
        'Write-Output "$($info.Mode)`n$($info.InstallKind)`n$($info.LanguageName)"'
    )

    assert output.splitlines() == [
        "Bundles2",
        "CN-WeGame-Bundles2",
        "Simplified Chinese",
    ]


def test_steam_and_invalid_ggpk_bundles2_clients_stay_bundles2_while_valid_standalone_stays_ggpk(tmp_path: Path):
    steam = tmp_path / "Path of Exile 2 Steam"
    (steam / "Bundles2").mkdir(parents=True)
    (steam / "Bundles2" / "_.index.bin").write_bytes(b"index")
    (steam / "steam_api64.dll").write_bytes(b"steam")
    (steam / "Content.ggpk").write_bytes(b"\x10\x00\x00\x00GGPK\x02\x00\x00\x00rest")

    stub_bundles = tmp_path / "Path of Exile 2 Stub"
    (stub_bundles / "Bundles2").mkdir(parents=True)
    (stub_bundles / "Bundles2" / "_.index.bin").write_bytes(b"index")
    (stub_bundles / "Content.ggpk").write_bytes(b"not-a-ggpk")

    standalone = tmp_path / "Path of Exile 2 Standalone"
    (standalone / "Bundles2").mkdir(parents=True)
    (standalone / "Bundles2" / "_.index.bin").write_bytes(b"stray-index")
    (standalone / "Content.ggpk").write_bytes(b"\x10\x00\x00\x00GGPK\x02\x00\x00\x00rest")

    output = run_powershell(
        f". {ps_quote(COMMON)}; "
        f"$a = Get-Poe2InstallInfo -Poe2Dir {ps_quote(steam)}; "
        f"$b = Get-Poe2InstallInfo -Poe2Dir {ps_quote(stub_bundles)}; "
        f"$c = Get-Poe2InstallInfo -Poe2Dir {ps_quote(standalone)}; "
        'Write-Output "$($a.Mode)|$($a.InstallKind)`n$($b.Mode)|$($b.InstallKind)`n$($c.Mode)|$($c.InstallKind)"'
    )

    assert output.splitlines() == [
        "Bundles2|Intl-Bundles2",
        "Bundles2|Intl-Bundles2",
        "GGPK|Intl-Standalone-GGPK",
    ]


def test_wegame_dir_without_index_and_with_invalid_ggpk_reports_repair_hint(tmp_path: Path):
    game = tmp_path / "WeGameApps" / "rail_apps" / "流放之路：降临(2002052)"
    game.mkdir(parents=True)
    (game / "Content.ggpk").write_bytes(b"")

    output = run_powershell(
        f". {ps_quote(COMMON)}; "
        f"try {{ Get-Poe2InstallInfo -Poe2Dir {ps_quote(game)}; throw 'expected failure' }} "
        "catch { if ($_.Exception.Message -eq 'expected failure') { throw }; Write-Output $_.Exception.Message }"
    )

    assert "国服 WeGame 目录缺少 Bundles2\\_.index.bin" in output
