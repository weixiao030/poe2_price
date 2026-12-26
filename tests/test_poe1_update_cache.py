"""Run the actual POE1 updater against isolated fixtures. No installed game required."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from zipfile import ZipFile

from tests.test_patched_restore_migration import ps_path, run_windows_powershell
from tests.test_poe1_dynamic_prices import base_path, word_path, make_baseitem_dat, words_fixture
from tests.test_poe1_support import TOOLS, powershell_function


def test_cache_identity_covers_directory_market_display_and_scope():
    code = (TOOLS / "update_poe1_price_patch.ps1").read_text("utf-8-sig")
    script = powershell_function(code, "Get-Poe1PriceCacheKey") + rf"""
$ErrorActionPreference = 'Stop'
. '{ps_path(TOOLS / 'poe1_patch_common.ps1')}'
$keys = @(
    Get-Poe1PriceCacheKey game1 steam TW all ninja league1 $true $true
    Get-Poe1PriceCacheKey game2 steam TW all ninja league1 $true $true
    Get-Poe1PriceCacheKey game1 ggpk TW all ninja league1 $true $true
    Get-Poe1PriceCacheKey game1 steam CN all ninja league1 $true $true
    Get-Poe1PriceCacheKey game1 steam TW uniques ninja league1 $true $true
    Get-Poe1PriceCacheKey game1 steam TW all cn league1 $true $true
    Get-Poe1PriceCacheKey game1 steam TW all ninja league2 $true $true
    Get-Poe1PriceCacheKey game1 steam TW all ninja league1 $false $true
    Get-Poe1PriceCacheKey game1 steam TW all ninja league1 $true $false
    Get-Poe1PriceCacheKey game1 steam TW all ninja league1 $true $true 'auto,123456,auto,auto,auto'
)
if (@($keys | Select-Object -Unique).Count -ne 10) {{ throw 'cache collision' }}
if ($keys[0] -notmatch '^[0-9a-f]{{32}}$') {{ throw 'unexpected path' }}
foreach ($scope in 'all', 'currency', 'uniques') {{
    $old = (Get-Poe2TextSha256Hex -Text "poe1-color-v2||game1|steam|CN|$scope|poecurrency-cn|league1|True|True").Substring(0, 32)
    $new = Get-Poe1PriceCacheKey game1 steam CN $scope poecurrency-cn league1 $true $true
    if (($old -eq $new) -ne ($scope -eq 'uniques')) {{ throw "Incorrect CN market isolation: $scope" }}
}}
'POE1_CACHE_OK'
"""
    assert "POE1_CACHE_OK" in run_windows_powershell(script)


def test_identical_live_update_rechecks_both_tables_without_io_rollback(tmp_path):
    code = (TOOLS / "update_poe1_price_patch.ps1").read_text("utf-8-sig")
    same = code[code.index("    if (-not $SkipExtract -and"):code.index('    Write-Poe1Step "写入并读回校验 POE1 补丁"')]
    base, words = tmp_path / "base", tmp_path / "words"
    base.write_bytes(b"same-base")
    words.write_bytes(b"same-words")
    script = rf"""
$ErrorActionPreference = 'Stop'
. '{ps_path(TOOLS / 'poe1_patch_common.ps1')}'
$PatchedDat = '{ps_path(base)}'
$PatchedWords = '{ps_path(words)}'
$CurrentDat = @{{
    baseitems = @{{ sha256 = '{hashlib.sha256(base.read_bytes()).hexdigest()}' }}
    words = @{{ sha256 = '{hashlib.sha256(words.read_bytes()).hexdigest()}' }}
}}
$InstallInfo = @{{ Mode = 'Bundles2' }}
$CurrentBasePatched = $true
$ReusedFingerprint = @{{inventory_sha256='tested'}}
$script:Checks = 0
$script:Saves = 0
function Assert-Poe1PatchApplied {{
    $script:Checks++
    if ($script:FailRead) {{ throw 'readback failed' }}
}}
function Write-Poe1Bundles2InstalledState {{ $script:Saves++ }}
function Invoke-UpdateCheck {{
{same}
    return 'requires-install'
}}
if ((Invoke-UpdateCheck) -or $script:Checks -ne 1 -or $script:Saves) {{ throw 'no-op verification missing' }}
$ReusedFingerprint = $null
if ((Invoke-UpdateCheck) -or $script:Saves -ne 1) {{ throw 'migration binding missing' }}
$script:FailRead = $true
$Rejected = $false
try {{ Invoke-UpdateCheck }} catch {{ $Rejected = $_.Exception.Message -eq 'readback failed' }}
if (!$Rejected -or $script:Saves -ne 1) {{ throw 'stale readback incorrectly accepted' }}
$SkipExtract = $true
if ((Invoke-UpdateCheck) -ne 'requires-install') {{ throw 'skipped write on cached inputs' }}
$SkipExtract = $false
[IO.File]::WriteAllText($PatchedWords, 'changed-words')
if ((Invoke-UpdateCheck) -ne 'requires-install') {{ throw 'skipped write after a unique price change' }}
'NOOP_OK'
"""
    assert "NOOP_OK" in run_windows_powershell(script)


def test_resolve_live_china_season_never_probes_history_or_reuses_stale_picker(tmp_path):
    script = rf"""
$ErrorActionPreference = 'Stop'
. '{ps_path(TOOLS / 'poe2_patch_common.ps1')}'
$script:current = 'First'
$script:probes = 0
function Get-PoePatchChinaPriceDataStatus {{ $script:probes++; return 'available' }}
function Invoke-PoePatchLeagueRequest {{
    param($Url,$TimeoutSeconds)
    if ($Url -like '*season_list*') {{ return ,@($script:current,'Previous') }}
    return [pscustomobject]@{{ economyLeagues = @([pscustomobject]@{{name=$script:current}}) }}
}}
$a = @{{ GameVersion='poe1'; CacheDirectory='{ps_path(tmp_path)}' }}
$picker = @(Get-PoePatchLeagueOptions @a -China)
if ($script:probes -ne 2 -or $picker[0].Value -ne 'First') {{ throw 'picker not initialized' }}
$script:current = 'Second'
$new = Resolve-PoePatchLeagueSelection @a -China -LeagueMode auto
if (-not $new.UseCurrentEndpoint -or $new.PoeCurrencySeason -ne 'Second' -or
    $new.PoeNinjaLeague -ne 'Second') {{ throw 'old season reused' }}
$old = Resolve-PoePatchLeagueSelection @a -China -LeagueMode fixed -PoeCurrencySeason First -LeagueIsCurrent $true
if ($old.UseCurrentEndpoint -or $old.PoeNinjaLeague -or $old.PoeCurrencySeason -ne 'First') {{
    throw 'pinned season switched'
}}
if ($script:probes -ne 2) {{ throw 'update probed historical prices' }}
'SEASON_OK'
"""
    assert "SEASON_OK" in run_windows_powershell(script)


def test_poe1_scout_previous_current_cannot_replace_live_ninja_or_china_league(tmp_path):
    script = rf"""
$ErrorActionPreference = 'Stop'
. '{ps_path(TOOLS / 'poe2_patch_common.ps1')}'
$script:ninjaOffline = $false
$script:cnLeague = 'Covens_of_Umbra'
function Invoke-PoePatchLeagueRequest {{
    param($Url,$TimeoutSeconds)
    if ($Url -like '*season_list*') {{ return ,@($script:cnLeague,'Allflame') }}
    if ($Url -like '*poe2scout*') {{
        return ,@([pscustomobject]@{{Value='Allflame';ShortName='allflame';IsCurrent=$true}})
    }}
    if ($script:ninjaOffline) {{ throw 'Ninja offline' }}
    return [pscustomobject]@{{
        economyLeagues = @([pscustomobject]@{{name='Covens'}})
        oldEconomyLeagues = @([pscustomobject]@{{name='Allflame'}})
    }}
}}
$a = @{{ GameVersion='poe1'; CacheDirectory='{ps_path(tmp_path)}' }}
$cn = Resolve-PoePatchLeagueSelection @a -China -LeagueMode auto
if ($cn.PoeNinjaLeague -ne 'Covens') {{ throw 'verified CN spelling not recognized' }}
$script:cnLeague = 'New_unrelated_season'
$unknown = Resolve-PoePatchLeagueSelection @a -China -LeagueMode auto
if ($unknown.PoeNinjaLeague -or $unknown.ScoutLeague) {{ throw 'different current seasons mixed' }}
$historical = Resolve-PoePatchLeagueSelection @a -China -LeagueMode fixed -PoeCurrencySeason 'Covens_of_Umbra'
if ($historical.PoeNinjaLeague -ne 'Covens' -or $historical.UseCurrentEndpoint) {{ throw 'historical ID lost' }}
$script:ninjaOffline = $true
$script:cnLeague = 'Covens_of_Umbra'
$offline = Resolve-PoePatchLeagueSelection @a -China -LeagueMode auto
if ($offline.PoeNinjaLeague -or $offline.ScoutLeague) {{ throw 'CN season mapped to previous Scout league' }}
$rejected = $false
try {{ $null = Resolve-PoePatchLeagueSelection @a -LeagueMode auto }}
catch {{ $rejected = $_.Exception.Message -like '*当前赛季*' }}
if (-not $rejected) {{ throw 'previous Scout league selected by automatic update' }}
$fixed = Resolve-PoePatchLeagueSelection @a -LeagueMode fixed -League 'Allflame'
if ($fixed.PoeNinjaLeague -ne 'Allflame') {{ throw 'explicit season unavailable' }}
'POE1_ROLLOVER_OK'
"""
    assert "POE1_ROLLOVER_OK" in run_windows_powershell(script)


def test_real_powershell_update_cache_tampering_and_same_layout_translation_change(tmp_path):
    # Keep generated paths short enough for Windows PowerShell 5.1's MAX_PATH.
    root = tmp_path / "qa"
    tools = root / "tools"
    tools.mkdir(parents=True)
    game = root / "Path of Exile"
    (game / "Bundles2").mkdir(parents=True)
    (game / "Bundles2" / "_.index.bin").write_bytes(b"offline")
    for name in ("poe1_patch_common.ps1", "poe2_patch_common.ps1", "poe_patch_leagues.ps1", "poe_patch_profiles.ps1",
                 "update_poe1_price_patch.ps1"):
        shutil.copyfile(TOOLS / name, tools / name)
    # Use this test process's interpreter and the real builder with only the
    # transport replaced. Never let a test install or fetch dependencies.
    with (tools / "poe1_patch_common.ps1").open("a", encoding="utf-8") as stream:
        stream.write(f"\nfunction Ensure-PythonRequests {{ param($RepoRoot) return '{ps_path(Path(sys.executable))}' }}\n")
    shutil.copyfile(TOOLS / "poe2_name_price_patch.py", tools / "poe2_name_price_patch.py")
    (tools / "build_poe1_price_patch.py").write_text(f"""
import os, sys
sys.path.insert(0, {str(TOOLS.parent.parent)!r})
from tests.test_poe1_dynamic_prices import Market, p
p.DEFAULT_PATCH_SCRIPT = p.Path(__file__).with_name('poe2_name_price_patch.py')
class Offline(Market):
    def __init__(self, **kwargs):
        super().__init__()
        if os.environ['FIXTURE'] == 'offline': self.failed.add('Currency')
        if os.environ['FIXTURE'] == 'partial': self.failed.add('UniqueWeapon')
        if os.environ['FIXTURE'] == 'partial-base': self.failed.add('Scarab')
    def get_json(self, url, **kwargs):
        if 'poe2scout' in url: raise TimeoutError("no scout")
        return super().get_json(url, **kwargs)
p.RetryingRequests = Offline
raise SystemExit(p.main(sys.argv[1:]))
""", encoding="utf8")
    key = hashlib.sha256(str(game.resolve()).upper().encode()).hexdigest()[:16]
    directory = root / "output" / "poe1" / key
    dat = directory / "dat_files_latest"
    out = directory / "price_patch_latest"
    dat.mkdir(parents=True)
    base = dat / base_path.replace("/", "_")
    words = dat / word_path.replace("/", "_")
    base.write_bytes(make_baseitem_dat())
    (dat / "data_baseitemtypes.datc64").write_bytes(base.read_bytes())
    words_fixture(words)

    def run(fixture, options="", expected=0):
        script = f"""[Console]::OutputEncoding = [Text.UTF8Encoding]::new()
& '{ps_path(tools / "update_poe1_price_patch.ps1")}' -Poe1Dir '{ps_path(game)}' -Poe1LanguageMode zh-TW -League 'Fixture League' -SkipExtract -NoInstall {options}
if (-not $?) {{ exit 1 }}"""
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
            cwd=root, env={**os.environ, "POE2_PATCH_ROOT": str(root), "POE_DESKTOP_DATA": str(root / "profile"),
                           "FIXTURE": fixture},
            capture_output=True, encoding="utf8", errors="replace", timeout=45,
        )
        assert result.returncode == expected, result.stdout + result.stderr
        saved_profile = json.loads((root / "profile" / "PoePricePatch" / "settings.json").read_text("utf8"))
        assert saved_profile["poe1_game_directory"] == str(game)
        assert saved_profile["poe1_language_mode"] == "zh-TW"
        assert not (game / ".poe1-price-patch").exists()
        assert not list(directory.glob(".build-*"))
        return result.stdout

    online = run("online")
    assert "__POE1_PRICES__" not in online
    assert ".build-" not in online and str(out / "summary.json") in online
    assert json.loads((out / "price_patch.report.json").read_text("utf8"))["output_zip"] == str(out / "POE1物价补丁.zip")
    snapshot = next((root / "output" / "poe1_price_patch_cache").glob("*/POE1物价补丁.zip"))
    saved = snapshot.read_bytes()
    assert json.loads((out / "summary.json").read_text("utf8"))["colorize_price"]
    assert "__POE1_PRICES__uniques-unavailable" in run("partial")
    assert snapshot.read_bytes() == saved
    assert "__POE1_PRICES__partial" in run("partial-base")
    assert snapshot.read_bytes() == saved
    assert json.loads((out / "summary.json").read_text("utf8"))["partial_prices"]
    assert "__POE1_PRICES__cached" in run("offline")
    assert (out / "POE1物价补丁.zip").read_bytes() == saved
    assert not (out / "prices.csv").exists()
    assert json.loads((out / "summary.json").read_text("utf-8-sig"))["primary_source_status"] == "cached"
    with ZipFile(snapshot) as archive:
        assert archive.read(base_path) == (out / "baseitemtypes.patched.datc64").read_bytes()
        assert archive.read(word_path) == (out / "words.patched.datc64").read_bytes()
    assert "兼容缓存均不可用" in run("offline", "-PriceColors $false", 1)
    custom = "-PricePalette 'auto,112233,auto,auto,auto'"
    assert "兼容缓存均不可用" in run("offline", custom, 1)
    run("online", custom)
    assert json.loads((out / "summary.json").read_text("utf8"))["price_palette"][1] == "112233"
    assert "__POE1_PRICES__cached" in run("offline", custom)
    assert snapshot.read_bytes() == saved
    words_fixture(words, "新版汉化名称")
    assert "兼容缓存均不可用" in run("offline", expected=1)
    words_fixture(words)
    snapshot.write_bytes(saved + b"tampered")
    assert "兼容缓存均不可用" in run("offline", expected=1)
