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
