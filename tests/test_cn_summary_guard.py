"""Regression cases for ordinary-summary OCR filtering, without network access."""
from decimal import Decimal
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / '物价补丁' / 'tools'))
from price_sources.poecurrency_pricing import select_price
import build_poe2scout_price_patch as poe2
import build_poe1_price_patch as poe1


@pytest.mark.parametrize('unit', ['e', 'c', 'd'])
@pytest.mark.parametrize('buy,sell', [(1000, 1100), (1000, 0), (0.1, 0.11), (0, 1100)])
def test_one_or_both_wrong_sides_cannot_bypass_history(unit, buy, sell):
    result = select_price(dict(currency_unit=unit, latest_buy1=buy, latest_sell1=sell,
                               buy_avg=10, sell_avg=11))
    assert result.price == Decimal(110).sqrt()
    assert 'history_fallback' in result.flags


def test_d_error_pair_is_checked_before_returning():
    result = select_price(dict(currency_unit='d', latest_buy1=100, latest_sell1=110,
                               buy_avg=1, sell_avg=1.1, error=True))
    assert result.price == Decimal('1.1').sqrt()
    assert {'buy_outlier', 'sell_outlier'} <= set(result.flags)


def test_duplicate_window_aliases_do_not_outvote_clean_previous_and_older_prices():
    result = select_price(dict(latest_buy1=1000, latest_sell1=0, prev_buy1=10,
                               buy_avg=1000, buy_avg_12h=1000,
                               buy_avg_yesterday=10, buy_avg_24h=10))
    assert result.price == 10
    assert 'buy_history_conflict' in result.flags


def test_normal_digit_boundary_is_not_an_ocr_rejection():
    result = select_price(dict(latest_buy1=10, latest_sell1=0, prev_buy1=9,
                               buy_avg=9.5, sell_avg=0.1, error=True,
                               error_info='价格出现剧烈波动, 可能为OCR识别故障'))
    assert result.price == 10
    assert 'history_fallback' not in result.flags


def test_realistic_price_move_uses_latest_quotes():
    result = select_price(dict(latest_buy1=20, latest_sell1=22, prev_buy1=19,
                               buy_avg=10, sell_avg=11, buy_avg_yesterday=10,
                               sell_avg_yesterday=11))
    assert result.price == Decimal(440).sqrt()
    assert 'history_fallback' not in result.flags


def cn_quote(name, english, buy, sell, prev, buy_mean, sell_mean, *, error=False):
    return dict(item_name=name, engname=english, currency_unit='e',
                latest_buy1=buy, latest_sell1=sell, prev_buy1=prev,
                latest_datetime='2026-12-14 18:00:00', prev_buy1_datetime='2026-12-14 17:00:00',
                buy_avg=buy_mean, buy_avg_12h=buy_mean, buy_avg_24h=buy_mean,
                sell_avg=sell_mean, sell_avg_12h=sell_mean, sell_avg_24h=sell_mean,
                error=error)


def reported_quotes():
    return [
        cn_quote('护甲片', "Armourer's Scrap", 193, 1.9, 2, 65.6333, 1.8333, error=True),
        cn_quote('点金石', 'Orb of Alchemy', 1.5, 143, 1.7, 1.6333, 48.6333),
        cn_quote('巧匠石', "Artificer's Orb", 2, 1, .89, 65.296666, 1.09, error=True),
    ]


def foreign_source(source, value, rate=150, league='Current', **kwargs):
    def obs(key, name, price):
        return poe2.PriceObservation(key, name, 'Currency', Decimal(str(price)), Decimal(1), source)
    return poe2.PriceSourceResult(
        source, raw={'league_value': league}, status='ok',
        prices={'scrap': obs('scrap', "Armourer's Scrap", value),
                'divine': obs('divine', 'Divine Orb', rate)}, **kwargs)


@pytest.mark.parametrize("old_cn,old_en,new_cn,new_en,ids", [
    ("赤红之铜", "Crimson Copper", "血兽树脂", "Sanguar Resin", [
        "Currency/ConquerorsReforgeWeaponModTier", "Currency/ConquerorsReforgeWeaponLowQuest",
        "QuestItems/Gallows/Conquerors/CrimsonIron"]),
    ("赤红之革", "Crimson Leather", "血兽丝线", "Sanguar Thread", ["Currency/ConquerorsReforgeArmourModTier"]),
    ("赤红之银", "Crimson Silver", "血兽油脂", "Sanguar Oil", ["Currency/ConquerorsReforgeJewelleryModTier"]),
])
def test_renamed_cn_currency_keeps_domestic_quotes_on_verified_ids(old_cn, old_en, new_cn, new_en, ids):
    source = foreign_source("poe-ninja", 60)
    source.prices["scrap"].en_name = new_en
    refs = poe2.international_ocr_references([source], league="Current")
    prices, quality = poe2.collect_poecurrency_observations_with_quality(
        [dict(category_label="征服者通货", items=[cn_quote(old_cn, old_en, 3, 3, 3, 3, 3)])], references=refs)
    poe2.apply_display_prices(prices, Decimal(150))
    assert poe2.summarize_international_price_comparisons(prices, refs, Decimal(150))["matched_items"] == 1
    paths = {"Metadata/Items/" + item for item in ids}
    pairs = [poe2.BaseItemPair(path, new_en, f"◆{new_cn}[通货]=9E") for path in paths]
    pairs.append(poe2.BaseItemPair("Metadata/Items/Unrelated", new_en, new_cn))
    rows, missing = poe2.match_cn_prices_to_base_items(prices, pairs, quality)
    assert not missing and quality["currency_rename_matches"] == len(paths)
    assert {row["metadata_path"] for row in rows} == paths
    assert all(row["price"] == "3E" and row["name"] == f"◆{new_cn}[通货]=9E" for row in rows)
    assert all("matched_by=currency_rename" in row["source_pair"] for row in rows)
    # A previous client or a locale-only extraction must also keep its own spelling.
    for english in (old_en, ""):
        old_pairs = [poe2.BaseItemPair(path, english, old_cn) for path in paths]
        old_rows, missing = poe2.match_cn_prices_to_base_items(prices, old_pairs)
        assert not missing and len(old_rows) == len(paths)
        assert all(row["name"] == old_cn for row in old_rows)


@pytest.mark.parametrize("current_price", ["2", "0.5", None])
def test_renamed_cn_currency_current_quote_precedes_legacy_and_foreign_prices(current_price):
    path = "Metadata/Items/Currency/ConquerorsReforgeArmourModTier"
    pairs = [poe2.BaseItemPair(path, "Sanguar Thread", "血兽丝线")]
    prices = {"old": poe2.PriceObservation("old", "赤红之革", "cn:test", Decimal(90), Decimal(0), "old", "90E")}
    quality = {}
    if current_price:
        prices["new"] = poe2.PriceObservation("new", "血兽丝线", "cn:test", Decimal(current_price),
                                              Decimal(0), "new", current_price + "E", "Sanguar Thread")
    else:
        quality["quarantined_unpriced"] = [dict(api_id="new", name="血兽丝线", english_name="Sanguar Thread")]
    for order in (prices, dict(reversed(list(prices.items())))):
        hidden = set()
        rows, missing = poe2.match_cn_prices_to_base_items(order, pairs, quality, hidden_paths=hidden)
        assert not missing
        assert [row["price"] for row in rows] == (["2E"] if current_price == "2" else [])
        assert hidden == (set() if current_price == "2" else {path})
        _, added = poe2.merge_primary_with_fallback_rows(rows, [{"metadata_path": path}], "poe-ninja", hidden)
        assert added == 0


def test_renamed_cn_currency_rejects_conflicting_market_or_client_identity():
    path = "Metadata/Items/Currency/ConquerorsReforgeWeaponModTier"
    for market, local in [("Crimson Silver", "Sanguar Resin"), ("Crimson Copper", "Sanguar Oil")]:
        quote = poe2.PriceObservation("old", "赤红之铜", "cn:test", Decimal(3), Decimal(0), "cn", "3E", market)
        rows, missing = poe2.match_cn_prices_to_base_items(
            {"old": quote}, [poe2.BaseItemPair(path, local, "血兽树脂")])
        assert not rows and len(missing) == 1


@pytest.mark.parametrize('with_international', [False, True])
def test_screenshot_batch_with_and_without_international_sources(with_international):
    from copy import deepcopy

    payload = [dict(category_label='通货仓库', items=reported_quotes())]
    original = deepcopy(payload)
    results = [foreign_source('poe2scout', '2.15474299'), foreign_source('poe-ninja', '2.018536')]
    refs = poe2.international_ocr_references(results, league='Current') if with_international else {}
    prices, quality = poe2.collect_poecurrency_observations_with_quality(payload, references=refs)
    poe2.apply_display_prices(prices, Decimal(116))
    assert payload == original
    assert prices['cn:护甲片'].display_price == '1.9E'
    assert prices['cn:点金石'].display_price == '1.5E'
    assert prices['cn:巧匠石'].display_price == '1.41E'
    assert quality['listing_jump_quarantined_items'] == 2
    assert quality['history_window_quarantined_items'] == 1
    assert ('international_quote_confirmed' in prices['cn:护甲片'].quality_flags) == with_international
    assert not any(key.startswith('_international') for key in quality['field_set'])


def test_repeated_ocr_error_requires_both_sources_and_an_unstable_buy_window():
    item = cn_quote('护甲片', "Armourer's Scrap", 210, 1.88, 193, 101.725, 1.845, error=True)
    refs = (Decimal('2.03'), Decimal('2.15'))
    result = select_price(item, references=refs)
    assert result.price == Decimal('1.88')
    assert 'repeated_decimal_jump' in result.flags
    for weak in ((), refs[:1], (Decimal('2.1'), Decimal(200))):
        assert 'repeated_decimal_jump' not in select_price(item, references=weak).flags
    steady = dict(item, buy_avg_12h=205, buy_avg_24h=204)
    assert select_price(steady, references=refs).price == 210
    recovered = dict(item, latest_buy1=2, prev_buy1=210)
    assert select_price(recovered, references=refs).price == Decimal('3.76').sqrt()


def test_international_deviation_cannot_veto_a_valid_local_side():
    result = select_price(reported_quotes()[0], references=(Decimal(190), Decimal(210)))
    assert result.price == Decimal('1.9')
    assert 'international_quote_confirmed' not in result.flags


def test_persistent_wide_spread_is_not_a_new_listing_jump():
    quote = cn_quote('魔镜', 'Mirror', 750, 100, 888, 811, 87, error=True)
    decision = select_price(quote)
    assert decision.price == 750
    assert decision.flags == ('wide_spread',)


def test_credible_history_still_rejects_a_two_sided_hundredfold_jump():
    quote = cn_quote('物品', 'Item', 200, 201, 2, 2, 2)
    decision = select_price(quote, references=(Decimal(200), Decimal(201)))
    assert decision.price == 2
    assert 'history_fallback' in decision.flags


def test_only_agreeing_foreign_pair_can_confirm_a_flagged_jump_without_local_means():
    quote = cn_quote('物品', 'Item', 20, 19, 2, None, None, error=True)
    for refs in ((), (Decimal(20),), (Decimal(20), Decimal(1))):
        assert select_price(quote, references=refs).price == 2
    result = select_price(quote, references=(Decimal(21), Decimal(22)))
    assert result.price == Decimal(380).sqrt()
    assert result.flags == ('international_move_confirmed',)


def test_quarantined_item_does_not_reappear_via_explicit_price_or_gap_filling():
    item = dict(reported_quotes()[0], latest_sell1=None, e=193,
                _international_reference_prices_by_unit={'e': [192, 193]})
    prices, quality = poe2.collect_poecurrency_observations_with_quality(
        [dict(category_label='通货仓库', items=[item])])
    assert not prices and quality['listing_jump_quarantined_items'] == 1
    hidden = set()
    poe2.match_cn_prices_to_base_items(
        prices, [poe2.BaseItemPair('Metadata/Scrap', "Armourer's Scrap", '护甲片')],
        quality, hidden_paths=hidden)
    assert hidden == {'Metadata/Scrap'}


def test_foreign_references_require_same_league_health_and_unambiguous_nonunique_prices():
    scout = foreign_source('poe2scout', 2)
    scout.prices['dup'] = scout.prices['scrap']
    unique = foreign_source('poe-ninja', 3)
    unique.prices['scrap'].category = 'UniqueJewels'
    results = [scout, unique, foreign_source('poe-ninja', 4, league='Old'),
               foreign_source('poe-ninja', 5, health_state='failed'),
               foreign_source('poe-ninja', 6, health_state='stale'),
               foreign_source('poe-ninja', 'NaN'), foreign_source('poe2db-economy', 7)]
    refs = poe2.international_ocr_references(results, league='Current')
    assert not any(unit for entry in refs.values() for unit in entry.values())


@pytest.mark.parametrize('second,agreements,conflicts,deviations', [(240, 1, 0, 0), (6000, 0, 1, 0)])
def test_international_comparison_uses_each_providers_own_d_rate(second, agreements, conflicts, deviations):
    results = [foreign_source('poe2scout', 300, 150), foreign_source('poe-ninja', second, 120)]
    refs = poe2.international_ocr_references(results, league='Current')
    item = dict(item_name='护甲片', engname="Armourer's Scrap", currency_unit='神圣石', latest_buy1=2)
    prices, _ = poe2.collect_poecurrency_observations_with_quality(
        [dict(category_label='通货仓库', items=[item])], references=refs)
    report = poe2.summarize_international_price_comparisons(prices, refs, Decimal(0))
    assert report['independent_source_agreements'] == agreements
    assert report['reference_conflicts'] == conflicts
    assert report['price_deviation_count'] == deviations
    assert prices['cn:护甲片'].native_price == Decimal(2)


def test_end_to_end_cn_comparison_preserves_health_low_prices_and_quarantines(tmp_path, monkeypatch, capsys):
    import csv
    import json

    items = reported_quotes() + [
        dict(item_name='神圣石', engname='Divine Orb', currency_unit='e', latest_buy1=116),
        dict(item_name='低价', engname='Low', currency_unit='e', latest_buy1=0.2),
        dict(item_name='价差', engname='Difference', currency_unit='e', latest_buy1=20),
        dict(reported_quotes()[0], item_name='疑价', engname='Unknown', latest_sell1=None, e=193),
    ]
    payload = [dict(category_label='通货仓库', items=items)]
    def fetch(source, *args, **kwargs):
        result = foreign_source(source, '2.1')
        for name, price in [('Low', 10), ('Difference', 2), ('Unknown', 9)]:
            result.prices[name] = poe2.PriceObservation(
                name, name, 'Currency', Decimal(price), Decimal(1), source)
        return result
    monkeypatch.setattr(poe2, 'try_fetch_price_source', fetch)
    monkeypatch.setattr(poe2, 'fetch_poecurrency_summary', lambda *args: payload)
    monkeypatch.setattr(poe2, 'load_base_item_pairs', lambda *args: [
        poe2.BaseItemPair(f'Metadata/Items/{i}', row['engname'], row['item_name'])
        for i, row in enumerate(items)])
    en = tmp_path / 'en.dat'
    en.touch()
    assert poe2.main([
        '--price-source', 'poecurrency-cn', '--compact-log', '--resolved-leagues', '--league', 'Current',
        '--poe-ninja-league', 'Current', '--cn-reference-source', 'poe2scout',
        '--fallback-price-sources', 'poe-ninja', '--patch-scope', 'currency', '--no-uniques',
        '--no-tablet-prices', '--no-tablet-affixes', '--no-build-patch',
        '--en-baseitems', str(en), '--tc-baseitems', str(tmp_path / 'tc.dat'), '--out-dir', str(tmp_path),
    ]) == 0
    report = json.loads((tmp_path / 'summary.json').read_text(encoding='utf-8'))
    detail = json.loads((tmp_path / 'cn_international_price_comparisons.json').read_text(encoding='utf-8'))
    console = capsys.readouterr().out
    assert '国服与国际服比价' in console and '"source_health"' not in console
    assert report['cn_international_price_comparisons']['matched_items'] == 3
    assert detail['price_deviation_count'] == 2
    assert report['poecurrency_quality']['health'] == report['source_health']['poecurrency-cn']
    assert report['poecurrency_quality']['observation_count'] == 6
    assert report['fallback_matched_items'] == 0
    with (tmp_path / 'matched_prices_detail.csv').open(encoding='utf-8-sig', newline='') as f:
        rows = {row['name']: row['price'] for row in csv.DictReader(f)}
    assert rows['护甲片'] == '1.9E'
    assert rows['价差'] == '20E'
    assert '低价' not in rows and '疑价' not in rows


def test_low_liquidity_wide_book_does_not_force_lowball_quote():
    result = select_price(dict(latest_buy1=16, latest_sell1=0.2, prev_buy1=17,
                               buy_avg=19.1, sell_avg=0.29))
    assert result.price == 16
    assert 'wide_spread' in result.flags


def test_rejecting_a_buy_outlier_does_not_collapse_a_persistently_wide_book():
    result = select_price(dict(latest_buy1=3000, latest_sell1=0.2, prev_buy1=30,
                               buy_avg=30, sell_avg=0.2))
    assert result.price == 30
    assert 'history_fallback' in result.flags


def test_conflicting_divine_quotes_without_history_do_not_set_global_rate():
    result = select_price(dict(latest_buy1=3000, latest_sell1=300), divine=True)
    assert result.price == 0
    assert 'divine_rate_conflict' in result.flags


def test_decimal_repair_uses_the_supported_scale():
    result = select_price(dict(currency_unit='d', latest_buy1=2.33, latest_sell1=210,
                               prev_buy1=2.3, buy_avg=2.302, sell_avg=211.6))
    assert result.price == Decimal('4.893').sqrt()
    assert 'sell_decimal_shift' in result.flags


def test_decimal_repair_must_not_divide_legitimate_high_scale_by_100():
    result = select_price(dict(currency_unit='d', latest_buy1=2.6, latest_sell1=260,
                               prev_buy1=255, buy_avg=260, sell_avg=250))
    assert result.price == 260
    assert not any('decimal_shift' in flag for flag in result.flags)


def test_pair_alone_cannot_establish_a_decimal_repair():
    result = select_price(dict(currency_unit='d', latest_buy1=2.6, latest_sell1=260))
    assert not any('decimal_shift' in flag for flag in result.flags)
    assert 'wide_spread' in result.flags


@pytest.mark.parametrize('buy,sell', [(0, 3000), (3000, 3000), (30, 30)])
def test_divine_guard_covers_sell_only_and_both_sides(buy, sell):
    result = select_price(dict(latest_buy1=buy, latest_sell1=sell,
                               buy_avg=300, sell_avg=300), divine=True)
    assert result.price == 300


@pytest.mark.parametrize('bad', ['NaN', 'Infinity', '-Infinity', '1e1000000', '1e-1000000', True, -100, None])
def test_malformed_numbers_cannot_reach_arithmetic_or_prices(bad):
    result = select_price(dict(latest_buy1=bad, latest_sell1=bad, buy_avg=10, sell_avg=10))
    assert result.price == 10


def test_previous_quote_outside_latest_window_is_not_reused():
    result = select_price(dict(prev_buy1=1000, latest_datetime='2026-09-18 18:00:00',
                               prev_buy1_datetime='2026-09-15 18:00:00'))
    assert result.price == 0


def test_derived_e_value_cannot_bypass_domestic_price_or_divine_guard():
    prices, quality = poe2.collect_poecurrency_observations_with_quality([
        {'category_label':'currency', 'items':[
            dict(item_name='神圣石', currency_unit='e', latest_buy1=300,
                 buy_avg=300, e=30000),
            dict(item_name='sample', currency_unit='d', latest_buy1=2,
                 buy_avg=2, e=999999, error=True),
        ]}
    ])
    assert prices['divine'].price_exalted == 300
    assert prices['cn:sample'].price_exalted == 600
    assert 'explicit_price_rejected' in prices['cn:sample'].quality_flags
    assert quality['explicit_price_rejected_items'] >= 1


def test_poe1_uses_same_ocr_guard():
    value, _ = poe1._poecurrency_raw_price(dict(currency_unit='c', latest_buy1=1000,
                                             latest_sell1=1100, buy_avg=10, sell_avg=11))
    assert value == Decimal(110).sqrt()


def test_poe1_does_not_convert_with_an_international_divine_rate():
    items = [dict(item_name=f'item {i}', currency_unit='d', latest_buy1=2) for i in range(10)]
    with pytest.raises(ValueError, match='domestic'):
        poe1.collect_poecurrency_prices([{'category_label':'currency', 'items':items}], Decimal(300))


@pytest.mark.parametrize('first', [[], [{'category_label': '通货', 'items': [
    {'item_name': '护甲片', 'currency_unit': 'e', 'latest_buy1': 0}]}]])
def test_empty_cn_feed_retries_only_the_selected_url_once(monkeypatch, first):
    import json
    from price_sources.http_client import HttpResponse, RetryingRequests
    url = 'https://market.invalid/summary?version=2'
    client = RetryingRequests(max_retries=2, backoff=0)
    calls = []
    def get_once(request, timeout):
        calls.append(request)
        payload = first if len(calls) == 1 else [dict(category_label='通货', items=reported_quotes())]
        return HttpResponse(request, 200, 'OK', json.dumps(payload).encode())
    monkeypatch.setattr(client, '_get_once_with_deadline', get_once)
    _, best, quality = poe2.fetch_cn_snapshot(client, url, current=True)
    assert calls == [url, url] and quality['empty_snapshot_retried']
    assert best['cn:护甲片'].price_exalted == Decimal('1.9')


@pytest.mark.parametrize('current,retries,budget,backoff,count', [
    (False, 4, 5, 0, 1), (True, 0, 5, 0, 1), (True, 4, .1, .2, 1), (True, 4, 5, 0, 2),
])
def test_empty_cn_feed_never_changes_season_or_exceeds_retry_budget(
        monkeypatch, current, retries, budget, backoff, count):
    from price_sources.http_client import HttpResponse, RetryingRequests
    url = 'https://market.invalid/summary?version=2' + ('' if current else '&season=chosen')
    client = RetryingRequests(max_retries=retries, backoff=backoff, total_timeout=budget)
    calls = []
    def get_once(request, timeout):
        calls.append(request)
        return HttpResponse(request, 200, 'OK', b'[]')
    monkeypatch.setattr(client, '_get_once_with_deadline', get_once)
    with pytest.raises(poe2.EmptyChinaSummary):
        poe2.fetch_cn_snapshot(client, url, current=current)
    assert calls == [url] * count


def test_quarantined_cn_unique_cannot_be_filled_from_international_prices(tmp_path):
    from tests.test_whole_tablets import words_fixture
    source = tmp_path / 'words.dat'
    words_fixture(source, '传奇')
    names = {'example': poe2.UniqueName(0, 'Example', '传奇')}
    refs = {'unique:example': poe2.PriceObservation(
        'unique:example', 'Example', 'UniqueArmours', Decimal(8), Decimal(1), 'foreign', '8E')}
    count, _, missing, fallback = poe2.patch_unique_word_prices_with_cn_fallback(
        source, names, {}, refs, tmp_path / 'patched.dat', quarantined_names={'cn:传奇'})
    assert count == fallback == 0
    assert missing[0]['reason'] == 'domestic OCR quote quarantined'
