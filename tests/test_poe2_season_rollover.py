"""POE2 rollover: real PowerShell dispatch, deterministic in-memory feeds."""
import json
import sys
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from tests.test_game_directory_selection import ps_quote, run_powershell
from tests.test_league_selection import run_case

TOOLS = Path(__file__).resolve().parents[1] / "物价补丁" / "tools"
sys.path.insert(0, str(TOOLS))
import build_poe2scout_price_patch as builder
from price_sources.league import resolve_current_leagues


def test_cn_warm_cache_cannot_pin_the_live_endpoint_to_old_season(tmp_path):
    assert run_case(tmp_path, """
        $script:new = $false
        $script:probes = 0
        function Invoke-RestMethod {
            param($Uri)
            if ($Uri -like '*season_list*') {
                if ($script:new) { return ,@('new_season', 'Old') }
                return ,@('Old')
            }
            if ($Uri -like '*summary*') { $script:probes++; return ,@() }
            if ($script:new) { return ,@(
                [pscustomobject]@{Value='New Season';ShortName='new';IsCurrent=$true},
                [pscustomobject]@{Value='Old';ShortName='old';IsCurrent=$false}) }
            return ,@([pscustomobject]@{Value='Old';ShortName='old';IsCurrent=$true})
        }
        $null = Get-PoePatchLeagueOptions -GameVersion poe2 -China
        $null = Get-PoePatchLeagueOptions -GameVersion poe2
        $script:new = $true
        $auto = Resolve-PoePatchLeagueSelection -GameVersion poe2 -China -LeagueMode auto
        $fixed = Resolve-PoePatchLeagueSelection -GameVersion poe2 -China -LeagueMode fixed -PoeCurrencySeason Old
        if ($auto.Value -ne 'new_season' -or -not $auto.UseCurrentEndpoint -or $auto.ScoutLeague -ne 'new') { throw 'stale auto' }
        if ($fixed.UseCurrentEndpoint -or $fixed.ScoutLeague -ne 'old') { throw 'stale pin' }
        if ($script:probes -ne 1) { throw 'probed summaries outside picker' }
        function Invoke-RestMethod { throw 'offline' }
        $offline = Resolve-PoePatchLeagueSelection -GameVersion poe2 -China -LeagueMode auto
        if ($offline.PoeCurrencySeason -or $offline.ScoutLeague -or -not $offline.UseCurrentEndpoint) { throw 'stale cache' }
        'OK'
    """) == "OK"


def test_bad_first_cn_row_cannot_promote_history(tmp_path):
    assert run_case(tmp_path, """
        function Invoke-RestMethod { return ,@('  ', 'Old') }
        $auto = Resolve-PoePatchLeagueSelection -GameVersion poe2 -China -LeagueMode auto
        if ($auto.PoeCurrencySeason -or -not $auto.UseCurrentEndpoint) { throw 'promoted history' }
        'OK'
    """) == "OK"


def test_cn_zero_book_is_pending_not_empty_and_recovers(tmp_path):
    assert run_case(tmp_path, """
        $script:history = 0
        function Invoke-RestMethod {
            param($Uri)
            if ($Uri -like '*season_list*') { return ,@('New') }
            return ,@([pscustomobject]@{category_label='Currency';items=@(
                [pscustomobject]@{item_name='Orb';latest_buy1=0;latest_sell1=0;latest_datetime='';buy_avg=0},
                [pscustomobject]@{item_name='Divine';latest_buy1=0;latest_sell1=0;buy_avg_12h=$script:history}
            )})
        }
        $a = Get-PoePatchLeagueOptions -GameVersion poe2 -China
        $b = Get-PoePatchLeagueOptions -GameVersion poe2 -China
        if ($a.PriceDataStatus -ne 'pending' -or $b.PriceDataStatus -ne 'pending' -or -not $a.IsCurrent) { throw 'wrong state' }
        $script:history = 5
        $c = Get-PoePatchLeagueOptions -GameVersion poe2 -China -ForceRefresh
        if ($c.PriceDataStatus -ne 'available') { throw 'missed valid history' }
        'OK'
    """) == "OK"


def test_permanent_and_private_realms_are_not_a_new_trade_league(tmp_path):
    class Client:
        def get_json(self, url):
            if url.endswith("/Leagues"):
                return [dict(Value="Standard", ShortName="standard", IsCurrent=True)]
            return {"economyLeagues": [dict(name="Early Access"), dict(name="Private", isPrivate=True)]}

    with pytest.raises(ValueError, match="尚未公布"):
        resolve_current_leagues(Client(), "https://example.invalid")
    assert run_case(tmp_path, """
        function Invoke-RestMethod {
            param($Uri)
            if ($Uri -like '*Leagues') { throw 'Scout unavailable' }
            return [pscustomobject]@{economyLeagues=@(
                [pscustomobject]@{name='Early Access';hardcore=$false},
                [pscustomobject]@{name='Private';hardcore=$false;isPrivate=$true})}
        }
        $options = @(Get-PoePatchLeagueOptions -GameVersion poe2)
        if (@($options | Where-Object IsCurrent).Count) { throw 'promoted non-season' }
        'OK'
    """) == "OK"


def test_forgemarks_follow_selected_league_and_local_price_threshold():
    class Client:
        def get_json(self, url):
            query = parse_qs(urlsplit(url).query)
            assert query["league"] == ["Conquerors of Wraeclast"]
            data = dict(core={"primary": "divine", "rates": {"exalted": 70}},
                        lines=[dict(id="divine", primaryValue=1)], items=[dict(id="divine", name="Divine Orb")])
            if query["type"] == ["Forgemarks"]:
                assert "/exchange/" in url
                data["lines"] = [dict(id="blood", primaryValue=0.2), dict(id="hide", primaryValue=0.01)]
                data["items"] = [dict(id="blood", name="Bloodvial of Eldra"), dict(id="hide", name="Scarlet Hide")]
            return data

    raw, prices = builder.build_poe_ninja_currency_prices(
        Client(), "", builder.DEFAULT_POE_NINJA_API_URL, "Conquerors of Wraeclast"
    )
    assert "exchange:Forgemarks" in raw["healthy_categories"]
    baseline = json.loads((TOOLS / "data_source_contract_baseline.json").read_text(encoding="utf-8"))
    assert "exchange:Forgemarks" in baseline["sources"]["poe.ninja"]["categories"]
    assert prices["blood"].price_exalted == 14
    builder.apply_display_prices(prices, Decimal(70))
    for translation in ("艾德拉血瓶", "艾爾德拉的血瓶"):
        pairs = [builder.BaseItemPair("A", "Bloodvial of Eldra", translation),
                 builder.BaseItemPair("B", "Scarlet Hide", "皮革")]
        rows, _ = builder.match_prices_to_base_items(prices, pairs, Client(), False, 1)
        assert [(row["metadata_path"], row["name"]) for row in rows] == [("A", translation)]


def test_renamed_scout_item_requires_exact_local_id():
    key = "Metadata/Items/SoulCores/RuneOfTheAncients16"
    sample = {
        "CurrencyOne": {"Text": "Exalted Orb", "ApiId": "exalted"},
        "CurrencyTwo": {"Text": "Rune of Acrobatics", "ApiId": "rune-of-acrobatics",
                        "BaseItemTypeId": key},
        "CurrencyOneData": {"RelativePrice": 1},
        "CurrencyTwoData": {"RelativePrice": 4},
    }
    pairs = [builder.BaseItemPair(key, "Rune of Liberation", "崇敬解放符文"),
             builder.BaseItemPair(key + "Quest", "Rune of Liberation", "同名任务物品")]
    for item_id in (key, key + "X", None):
        sample["CurrencyTwo"]["BaseItemTypeId"] = item_id
        prices = builder.choose_best_prices(builder.collect_price_observations([sample]), [])
        prices["rune-of-acrobatics"].display_price = "4E"
        rows, missing = builder.match_prices_to_base_items(prices, pairs, None, False, 1)
        if item_id == key:
            assert [r["metadata_path"] for r in rows] == [key]
            assert "matched_by=BaseItemTypeId" in rows[0]["source_pair"]
            assert rows[0]["en_name"] == "Rune of Liberation"
        else:
            assert not rows and len(missing) == 1


@pytest.mark.parametrize("scope,cn_failure", [("all", True), ("uniques", True), ("uniques", False)])
def test_failed_price_request_cannot_become_cleanup_success(tmp_path, scope, cn_failure):
    update = (TOOLS / "update_price_patch.ps1").read_text(encoding="utf-8-sig")
    start = update.index("    New-Item -ItemType Directory -Force -Path $BuildStageDir", update.index("$WholeTabletLayerStatus ="))
    end = update.index("    Assert-File $StagePatchZip", start)
    result = run_powershell(f"""
        $ErrorActionPreference='Stop'
        $UseChinaPriceSource=${str(cn_failure).lower()}
        $BuildPatchScope='{scope}'
        $CanPatchUniqueWords=$true
        $BuildStageDir=Join-Path {ps_quote(tmp_path)} 'stage'
        $OutDir=Join-Path {ps_quote(tmp_path)} 'out'
        $PriceBuildLog=Join-Path $OutDir 'run.log'
        $StagePriceBuildLog=Join-Path $BuildStageDir 'run.log'
        $script:attempts=0
        function Invoke-Poe2Python {{
            $script:attempts++
            if ($UseChinaPriceSource) {{ '{{}}' | Set-Content (Join-Path $BuildStageDir 'poecurrency_cn_error.json') }}
            [pscustomobject]@{{ExitCode=1; Text='no quotes'}}
        }}
        try {{
            {update[start:end]}
        }} catch {{ Write-Output $_.Exception.Message }}
        if ($script:attempts -ne 1) {{ throw 'retried without prices' }}
    """)
    assert ("国服所选赛季" if cn_failure else "Price fetch or patch build failed") in result
