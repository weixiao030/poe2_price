"""Regression tests for full-audit CN & International tablet affix fixes."""
from decimal import Decimal
from urllib.parse import quote as urlquote

import pytest

from tests.test_tablet_affixes import Client, LEAGUE, m, page, quote, trade_url
from tests.test_tablet_cn import LEAGUE as CN_LEAGUE, cn_page


def _cn_exalted_page(rows, rarity='rare', *, stale_fx=False, divine=900, chaos=68, extra_rates=None):
    identity = dict(server='cn', category='tablet', rarity=rarity, league=CN_LEAGUE)
    full_rows = []
    for row in rows:
        item = dict(row, **identity)
        item['trade_url'] = trade_url(item['id'], rarity).replace(
            'www.pathofexile.com', 'poe.game.qq.com'
        ).replace('Forbidden%20Rites', urlquote(CN_LEAGUE))
        full_rows.append(item)
    values = {'exalted': 1.0, 'chaos': float(chaos), 'divine': float(divine)}
    if extra_rates:
        values.update(extra_rates)
    payload = page(full_rows, rarity=rarity)
    payload.update(
        **identity,
        scope=identity,
        view='live',
        snapshot=dict(identity, id='snap-1', stale=False, config={'rarity': rarity, 'server': 'cn'}),
        partial_snapshot=None,
        exchange_rates=dict(
            server='cn', league=CN_LEAGUE, id='fx-1', primary='exalted',
            stale=stale_fx, values=values,
        ),
    )
    return payload


def test_partial_conversion_recovers_majority_and_marks_minority_low_sample():
    # Mirrors real 12/26 CN Irradiated_Tablet rows where `alch` lacked FX.
    majority = {
        'id': 'maj', 'tablet': 'Irradiated_Tablet', 'status': 'ok', 'sample_count': 10,
        'name_en': 'Bountiful', 'generation': 'prefix',
        'text_en': '(25-35)% increased Gold found in Map',
        'prices': {
            'exalted': {'count': 9, 'min': 10, 'low_sample_median': 30, 'max': 30},
            'alch': {'count': 1, 'min': 25, 'low_sample_median': 25, 'max': 25},
        },
        'converted': {'currency': 'exalted', 'min': 10.0, 'low_sample_median': 30.0,
                      'count': 9, 'missing_count': 1, 'rate_id': 'fx-1'},
    }
    minority = {
        'id': 'min', 'tablet': 'Irradiated_Tablet', 'status': 'ok', 'sample_count': 10,
        'name_en': "Treasurer's", 'generation': 'prefix',
        'text_en': 'Map contains (2-3) additional Rare Chests',
        'prices': {
            'exalted': {'count': 3, 'min': 30, 'low_sample_median': 30, 'max': 30},
            'alch': {'count': 7, 'min': 25, 'low_sample_median': 25, 'max': 25},
        },
        'converted': {'currency': 'exalted', 'min': 30.0, 'low_sample_median': 30.0,
                      'count': 3, 'missing_count': 7, 'rate_id': 'fx-1'},
    }
    single_convertible = {
        'id': 'one', 'tablet': 'Irradiated_Tablet', 'status': 'ok', 'sample_count': 10,
        'name_en': 'of Spirits', 'generation': 'suffix',
        'text_en': 'Map has (70-100)% increased chance to contain Azmeri Spirits',
        'prices': {
            'exalted': {'count': 1, 'min': 30, 'low_sample_median': 30, 'max': 30},
            'alch': {'count': 9, 'min': 25, 'low_sample_median': 25, 'max': 25},
        },
        'converted': {'currency': 'exalted', 'min': 30.0, 'low_sample_median': 30.0,
                      'count': 1, 'missing_count': 9, 'rate_id': 'fx-1'},
    }
    payload = _cn_exalted_page([majority, minority, single_convertible], divine=726, chaos=41)
    prices, report = m.fetch_tablet_affix_prices(
        Client({0: payload}), 'http://test.invalid', CN_LEAGUE, server='cn', allow_stale=True,
    )
    by_id = {q.identifier: q for q in prices['Irradiated_Tablet']}
    assert set(by_id) == {'maj', 'min'}
    assert by_id['maj'].price == Decimal('30') and not by_id['maj'].low_sample
    assert by_id['maj'].price_statistic == 'partial_converted_median'
    assert by_id['min'].price == Decimal('30') and by_id['min'].low_sample
    assert sorted(report['partial_converted_medians']) == ['maj', 'min']


def test_stale_fx_ok_rows_preserve_divine_price_and_resolve_exact_ties():
    # Mirrors real 12/31 CN live snapshot (ex_stale=True, converted=None, divine=900, chaos=68).
    remnants_rare = {
        'id': 'rem', 'tablet': 'Expedition_Tablet', 'status': 'ok', 'sample_count': 10,
        'name_en': 'of Remnants', 'generation': 'suffix',
        'text_en': 'Expeditions have +(30-40)% Surpassing chance to contain an additional Verisium Remnant',
        'prices': {
            'chaos': {'count': 2, 'min': 8, 'low_sample_median': 10.0, 'max': 12},
            'divine': {'count': 8, 'min': 1, 'low_sample_median': 1.0, 'max': 1},
        },
        'converted': None,
    }
    remnants_magic = dict(
        remnants_rare,
        prices={'chaos': {'count': 10, 'min': 22, 'low_sample_median': 23.0, 'max': 24}},
    )
    wisps_rare = {
        'id': 'wisps', 'tablet': 'Overseer_Tablet', 'status': 'ok', 'sample_count': 10,
        'name_en': 'of Wisps', 'generation': 'suffix',
        'text_en': 'Map contains 1 additional Azmeri Spirits',
        'prices': {
            'exalted': {'count': 5, 'min': 13, 'low_sample_median': 25, 'max': 50},
            'chaos': {'count': 5, 'min': 1, 'low_sample_median': 1, 'max': 1},
        },
        'converted': None,
    }
    wisps_magic = dict(
        wisps_rare,
        prices={'exalted': {'count': 10, 'min': 50, 'low_sample_median': 59, 'max': 65}},
    )
    overlapping_rare = {
        'id': 'ovl', 'tablet': 'Abyss_Tablet', 'status': 'ok', 'sample_count': 10,
        'name_en': 'Bountiful', 'generation': 'prefix',
        'text_en': '(25-35)% increased Gold found in Map',
        'prices': {
            'alch': {'count': 4, 'min': 118, 'low_sample_median': 119.5, 'max': 120},
            'chaos': {'count': 2, 'min': 4, 'low_sample_median': 4.0, 'max': 4},
            'exalted': {'count': 4, 'min': 170, 'low_sample_median': 211.0, 'max': 240},
        },
        'converted': None,
    }
    overlapping_magic = dict(overlapping_rare)

    rare_p = _cn_exalted_page([remnants_rare, wisps_rare, overlapping_rare], 'rare',
                              stale_fx=True, divine=900, chaos=68, extra_rates={'alch': 1.7})
    magic_p = _cn_exalted_page([remnants_magic, wisps_magic, overlapping_magic], 'magic',
                               stale_fx=True, divine=900, chaos=68, extra_rates={'alch': 1.7})

    groups, reports = {}, {}
    for rarity, payload in (('rare', rare_p), ('magic', magic_p)):
        groups[rarity], reports[rarity] = m.fetch_tablet_affix_prices(
            Client({0: payload}), 'http://test.invalid', CN_LEAGUE,
            rarity=rarity, server='cn', allow_stale=True,
        )
        reports[rarity]['status'] = 'ok'
        assert reports[rarity]['minimum_price_ids'] == []

    _, audit = m.pair_tablet_quotes(groups, reports)
    by_id = {row['id']: row for row in audit}
    # Exact 1D (900E / 900E = 1) must NOT be demoted to Chaos by 1/900 Decimal truncation.
    assert by_id['rem']['label'] == '1~1.73D'
    assert Decimal(by_id['rem']['rare_divine']) == Decimal('1')
    # Exact 5-5 disjoint tie resolves to (50 + 68) / 2 = 59E, NOT raw min 13E.
    assert by_id['wisps']['label'] == '59E'
    # Overlapping 4-4-2 tie resolves to bounded median inside [203.6, 207.5] = ~205.55E (3.02C), NOT min 170E.
    assert by_id['ovl']['price_statistics']['rare'] == 'bounded_median'
    assert Decimal('203') < groups['rare']['Abyss_Tablet'][0].price < Decimal('208')


def test_cn_exact_rational_rates_prevent_199e_and_949c_truncation():
    rows = [
        {
            'id': 'two_e', 'tablet': 'Expedition_Tablet', 'status': 'ok', 'sample_count': 10,
            'name_en': 'of Twins', 'generation': 'suffix',
            'text_en': 'Expeditions have +(30-40)% Surpassing chance to Duplicate Runic Monsters in Map',
            'prices': {'exalted': {'count': 10, 'min': 2, 'low_sample_median': 2.0, 'max': 3}},
            'converted': {'currency': 'exalted', 'min': 2.0, 'low_sample_median': 2.0,
                          'count': 10, 'missing_count': 0, 'rate_id': 'fx-1'},
        },
        {
            'id': 'nine_half_c', 'tablet': 'Expedition_Tablet', 'status': 'ok', 'sample_count': 10,
            'name_en': 'of Remnants', 'generation': 'suffix',
            'text_en': 'Expeditions have +(30-40)% Surpassing chance to contain an additional Verisium Remnant',
            'prices': {'chaos': {'count': 10, 'min': 7, 'low_sample_median': 9.5, 'max': 10}},
            'converted': {'currency': 'exalted', 'min': 287.0, 'low_sample_median': 389.5,
                          'count': 10, 'missing_count': 0, 'rate_id': 'fx-1'},
        },
    ]
    payload = _cn_exalted_page(rows, 'rare', divine=726, chaos=41)
    groups, report = m.fetch_tablet_affix_prices(
        Client({0: payload}), 'http://test.invalid', CN_LEAGUE,
        rarity='rare', server='cn', allow_stale=True,
    )
    report['status'] = 'ok'
    _, audit = m.pair_tablet_quotes({'rare': groups}, {'rare': report})
    by_id = {row['id']: row for row in audit}
    assert by_id['two_e']['label'] == '2E'
    assert by_id['nine_half_c']['label'] == '9.5C'


def test_international_float64_roundtrip_does_not_demote_1c_or_truncate_2c():
    # Exact rates and float64 converted medians from 12/31 International live API.
    ex_rate = 0.0031162355874104083
    ch_rate = 0.0625782227784731
    rows = [
        dict(
            quote('one_c', price=20.081351689612017),
            tablet='Breach_Tablet',
            prices={'chaos': {'count': 10, 'min': 1, 'low_sample_median': 1.0, 'max': 1}},
        ),
        dict(
            quote('two_c', price=40.162703379224034),
            tablet='Abyss_Tablet',
            prices={'chaos': {'count': 10, 'min': 2, 'low_sample_median': 2.0, 'max': 2}},
        ),
        dict(
            quote('real_199c', price=40.0),
            tablet='Delirium_Tablet',
            prices={'exalted': {'count': 10, 'min': 40, 'low_sample_median': 40.0, 'max': 40}},
        ),
    ]
    payload = page(rows, rarity='rare')
    payload['exchange_rates']['values'] = {'divine': 1.0, 'chaos': ch_rate, 'exalted': ex_rate}
    groups, report = m.fetch_tablet_affix_prices(
        Client({0: payload}), 'http://test.invalid', LEAGUE, rarity='rare', server='international',
    )
    report['status'] = 'ok'
    _, audit = m.pair_tablet_quotes({'rare': groups}, {'rare': report})
    by_id = {row['id']: row for row in audit}
    assert by_id['one_c']['label'] == '1C'
    assert by_id['two_c']['label'] == '2C'
    # Genuine 40E (~1.9919C) stays truncated at 1.99C rather than rounding up.
    assert by_id['real_199c']['label'] == '1.99C'


def test_price_block_handles_split_chinese_highlight_branches_without_skipping():
    block = (
        'description\r\n'
        '\t1 map_expedition_remnants_surpassing_chance_%\r\n'
        '\t2\r\n'
        '\t\t1|# "[ContainsExpedition|Expeditions] have +{0}% [Surpassing] chance to contain an additional [ContainsExpedition2|Verisium Remnant]"\r\n'
        '\t\t#|-1 "[ContainsExpedition|Expeditions] have -{0}% [Surpassing] chance to contain an additional [ContainsExpedition2|Verisium Remnant]" negate 1\r\n'
        '\tlang "Simplified Chinese"\r\n'
        '\t3\r\n'
        '\t\t1|34 "[ContainsExpedition|先祖秘藏]有 +{0}% 的[Surpassing|溢出]几率包含一个额外的[ContainsExpedition2|维金残片]"\r\n'
        '\t\t35|# "[ContainsExpedition|先祖秘藏]有 +<orange>{{{0}}}% 的[Surpassing|溢出]几率包含一个额外的[ContainsExpedition2|维金残片]"\r\n'
        '\t\t#|-1 "[ContainsExpedition|先祖秘藏]有 -{0}% 的[Surpassing|溢出]几率包含一个额外的[ContainsExpedition2|维金残片]" negate 1\r\n'
        '\tlang "Traditional Chinese"\r\n'
        '\t2\r\n'
        '\t\t1|# "[ContainsExpedition|探險]擁有+{0}%[Surpassing|滿溢]機率含有額外一個[ContainsExpedition2|維里西姆遺物]"\r\n'
        '\t\t#|-1 "[ContainsExpedition|探險]擁有-{0}%[Surpassing|滿溢]機率含有額外一個[ContainsExpedition2|維里西姆遺物]" negate 1\r\n'
    )
    q = m.Quote(
        text='Expeditions have +(30-40)% Surpassing chance to contain an additional Verisium Remnant',
        price=Decimal('900'),
        low=30,
        high=40,
        identifier='rem',
        stat='map_expedition_remnants_surpassing_chance_%',
        label='1~1.73D',
        game_range=(30, 40),
    )
    patched, used, changes = m.price_block(block, [q], Decimal('900'))
    assert used == {'rem'}
    assert changes == 3  # 30|34 + 35|40 in SC, 30|40 in TC
    m.validate_csd(patched)

    sc_section = patched.split('lang "Simplified Chinese"')[1].split('lang "Traditional Chinese"')[0]
    sc_records = [m.LINE.match(line) for line in sc_section.splitlines(keepends=True) if m.LINE.match(line)]

    def match_for(val):
        return next(
            r for r in sc_records
            if (m.condition_bounds(r[2])[0] is None or val >= m.condition_bounds(r[2])[0])
            and (m.condition_bounds(r[2])[1] is None or val <= m.condition_bounds(r[2])[1])
        )

    assert match_for(32)[3] == '[1~1.73D|先祖秘藏有 +{0}% 的溢出几率包含一个额外的维金残片]'
    assert match_for(37)[3] == '[1~1.73D|先祖秘藏有 +<orange>{{{0}}}% 的溢出几率包含一个额外的维金残片]'
    assert not match_for(29)[3].startswith('[1~1.73D|')
    assert not match_for(41)[3].startswith('[1~1.73D|')
    assert not match_for(-35)[3].startswith('[1~1.73D|')


def test_tablet_display_text_strips_parameterized_poe_markup_tags():
    q = m.Quote('(8-12)% increased Rarity of Items found in Map', Decimal('500'), 8, 12)
    for styled in (
        '<size:26>{{{0}% increased [Rarity] of Items found in Map}}',
        '<rgb(255,215,0)>{{<size:28>{{{0}% increased [Rarity] of Items found in Map}}}}',
        '<#ffaa00>{{{0}% increased [Rarity] of Items found in Map}}',
    ):
        assert m.quote_for_record(q, styled) is not None
        assert m.quote_for_record(q, styled[:-1]) is None


def test_bound_game_range_fallback_handles_decorated_english_and_split_tiers():
    # Mirrors third-party highlight patches adding symbols/tags to English lines
    # and splitting Chinese tiers on popular Breach tablet affixes.
    block = (
        'description\r\n'
        '\t1 map_item_drop_rarity_+%\r\n'
        '\t2\r\n'
        '\t\t1|# "★ <size:26>{[{0}% increased [Rarity] of Items found in Map]}"\r\n'
        '\t\t#|-1 "{0}% reduced [Rarity] of Items found in Map" negate 1\r\n'
        '\tlang "Traditional Chinese"\r\n'
        '\t4\r\n'
        '\t\t1|9 "增加{0}%地圖內找到的物品[Rarity|稀有度]"\r\n'
        '\t\t10|11 "<DF2>{{增加{0}%地圖內找到的物品[Rarity|稀有度]}}"\r\n'
        '\t\t12|# "<DF1>{{★ 增加{0}%地圖內找到的物品[Rarity|稀有度]}}"\r\n'
        '\t\t#|-1 "減少{0}%地圖內找到的物品[Rarity|稀有度]" negate 1\r\n'
    )
    bound_q = m.Quote(
        text='(8-12)% increased Rarity of Items found in Map',
        price=Decimal('500'),
        low=8,
        high=12,
        identifier='collector',
        stat='map_item_drop_rarity_+%',
        label='2D',
        game_range=(8, 12),
    )
    patched, used, changes = m.price_block(block, [bound_q], Decimal('500'))
    assert used == {'collector'}
    assert changes == 6  # 3 tiers in TC + 3 tiers in synthesized SC
    m.validate_csd(patched)

    tc_section = patched.split('lang "Traditional Chinese"')[1].split('lang "')[0]
    tc_records = [m.LINE.match(line) for line in tc_section.splitlines(keepends=True) if m.LINE.match(line)]

    def match_for(val):
        return next(
            r for r in tc_records
            if (m.condition_bounds(r[2])[0] is None or val >= m.condition_bounds(r[2])[0])
            and (m.condition_bounds(r[2])[1] is None or val <= m.condition_bounds(r[2])[1])
        )

    assert match_for(8)[3] == '[2D|增加{0}%地圖內找到的物品稀有度]'
    assert match_for(11)[3] == '[2D|<DF2>{{增加{0}%地圖內找到的物品稀有度}}]'
    assert match_for(12)[3] == '[2D|<DF1>{{★ 增加{0}%地圖內找到的物品稀有度}}]'
    assert not match_for(7)[3].startswith('[2D|')
    assert not match_for(13)[3].startswith('[2D|')
    assert not match_for(-10)[3].startswith('[2D|')

    # Unbound quote (no game_range) or unknown transform must still be rejected.
    unbound_q = m.Quote(
        text='(8-12)% increased Rarity of Items found in Map',
        price=Decimal('500'),
        low=8,
        high=12,
        identifier='unbound',
        stat='map_item_drop_rarity_+%',
        label='2D',
    )
    assert m.price_block(block, [unbound_q], Decimal('500'))[1] == set()
    unknown_block = block.replace('1|9 "', '1|9 "').replace('12|# "<DF1>{{★ 增加{0}%地圖內找到的物品[Rarity|稀有度]}}"',
                                                             '12|# "<DF1>{{★ 增加{0}%地圖內找到的物品[Rarity|稀有度]}}" unknown_transform 1')
    patched_unk, _, _ = m.price_block(unknown_block, [bound_q], Decimal('500'))
    assert '12 "[2D|' not in patched_unk


def test_bound_game_range_fallback_does_not_leak_into_catchall_reduced_branch():
    # map_pack_size_+% uses 1|# for increased and catch-all # for reduced.
    block = (
        'description\r\n'
        '\t1 map_pack_size_+%\r\n'
        '\t2\r\n'
        '\t\t1|# "★ {0}% increased Pack Size in Map"\r\n'
        '\t\t# "{0}% reduced Pack Size in Map"\r\n'
        '\tlang "Traditional Chinese"\r\n'
        '\t2\r\n'
        '\t\t1|# "★ 地圖怪物群大小增加{0}%"\r\n'
        '\t\t# "地圖怪物群大小減少{0}%"\r\n'
    )
    q = m.Quote(
        text='(5-7)% increased Pack Size in Map',
        price=Decimal('500'),
        low=5,
        high=7,
        identifier='pack',
        stat='map_pack_size_+%',
        label='1D',
        game_range=(5, 7),
    )
    patched, used, _ = m.price_block(block, [q], Decimal('500'))
    assert used == {'pack'}
    assert '[1D|★ 地圖怪物群大小增加{0}%]' in patched
    assert '[1D|地圖怪物群大小減少{0}%]' not in patched
    m.validate_csd(patched)


def test_english_only_block_synthesizes_chinese_lang_without_mutating_english():
    block = (
        'description\r\n'
        '\t1 map_breach_hiveblood_quantity_+%\r\n'
        '\t2\r\n'
        '\t\t1|# "★ {0}% increased Quantity of Hiveblood found in Map"\r\n'
        '\t\t#|-1 "{0}% reduced Quantity of Hiveblood found in Map" negate 1\r\n'
    )
    q = m.Quote(
        text='(30-60)% increased Quantity of Hiveblood found in Map',
        price=Decimal('500'),
        low=30,
        high=60,
        identifier='hive',
        stat='map_breach_hiveblood_quantity_+%',
        label='3D',
        game_range=(30, 60),
    )
    patched, used, _ = m.price_block(block, [q], Decimal('500'))
    assert used == {'hive'}
    assert patched.split('lang "')[0].strip() == block.strip()
    assert 'lang "Traditional Chinese"' in patched
    assert 'lang "Simplified Chinese"' in patched
    assert '30|60 "[3D|★ {0}% increased Quantity of Hiveblood found in Map]"' in patched
    m.validate_csd(patched)
