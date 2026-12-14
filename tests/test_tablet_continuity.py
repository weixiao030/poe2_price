"""Price continuity across partial updates, slow publication and offline replays."""
from copy import deepcopy
from decimal import Decimal
import json
from urllib.parse import parse_qs, urlsplit

import pytest

from tests.test_tablet_affixes import LEAGUE, m, quote, trade_url
from tests.test_tablet_live_markets import live, native
from tests.test_whole_tablets import Client as WholeClient, fetch as fetch_whole, page as whole, row

BASE = 'http://market.invalid'
EARLY = '2026-12-13T10:00:00+00:00'
LATE = '2026-12-14T10:00:00+00:00'


class Market:
    def __init__(self, active=None, complete=None):
        self.active, self.complete, self.urls = active, complete, []

    def get_json(self, url):
        self.urls.append(url)
        query = parse_qs(urlsplit(url).query)
        response = self.complete if query.get('view') == ['complete'] else self.active
        if response is None:
            raise OSError('offline')
        if isinstance(response, list):
            return deepcopy(response[int(query['offset'][0])])
        return deepcopy(response)


def batch(*values, stamp=EARLY, complete=False, rate=.002):
    payload = live()
    payload['snapshot'] = dict(payload['scope'], id='full', stale=True, published_at=stamp)
    payload['data'] = []
    payload['exchange_rates']['values']['exalted'] = rate
    if complete:
        payload.update(view='complete', partial_snapshot=None)
    for index, value in enumerate(values):
        key = str(index)
        item = dict(quote(key, price=value), **payload['scope'], name_en='Affix ' + key,
                    trade_url=trade_url(key, 'rare'), searched_at=stamp)
        if value is None:
            item.update(status='no_listings', sample_count=0, prices={}, converted=None)
        payload['data'].append(item)
    payload['total'] = len(values)
    return payload


def fetch(tmp_path, market, **options):
    return m.fetch_tablet_affix_prices(market, BASE, LEAGUE, allow_stale=True,
                                      cache_dir=tmp_path, **options)


def values(prices):
    return {q.identifier: q.price for group in prices.values() for q in group}


def test_multi_round_migration_preserves_samples_until_a_new_quote_arrives(tmp_path):
    initial = Market(batch(100, 200, 300))
    fetch(tmp_path, initial)
    path = next(tmp_path.glob('*.json'))
    # The exact schema-1 envelope from v1.1.4, no retained rows.
    old = json.loads(path.read_text(encoding='utf-8'))
    path.write_text(json.dumps({k: old[k] for k in ('schema', 'identity', 'saved_at', 'pages')}), encoding='utf-8')
    first, info = fetch(tmp_path, Market(batch(111, None, 333, stamp=LATE)))
    assert values(first) == {'0': 111, '1': 200, '2': 333}
    assert info['cache_rows'] == 1 and info['current_rows'] == 2 and info['oldest_retained_at'] == EARLY
    for _ in range(4):
        prices, info = fetch(tmp_path, Market(batch(None, None, 444, stamp=LATE)))
        assert values(prices) == {'0': 111, '1': 200, '2': 444}
        assert info['rows'] == 3 and info['cache_rows'] == 2
        assert sum(len(p['data']) for p in json.loads(path.read_text())['retained']) == 2
    before = path.read_bytes()
    prices, info = fetch(tmp_path, Market())
    assert values(prices) == {'0': 111, '1': 200, '2': 444}
    assert info['source'] == 'cache' and info['cache_rows'] == 3 and path.read_bytes() == before
    prices, info = fetch(tmp_path, Market(batch(500, 600, 700, stamp=LATE)))
    assert values(prices) == {'0': 500, '1': 600, '2': 700}
    assert info['cache_rows'] == 0 and not json.loads(path.read_text())['retained']
    assert values(fetch(tmp_path, Market())[0]) == values(prices)


def test_old_prices_use_their_own_fx_not_the_current_revision(tmp_path):
    fetch(tmp_path, Market(batch(500, 500)))
    prices, info = fetch(tmp_path, Market(batch(None, 600, stamp=LATE, rate=.004)))
    _, pairs = m.pair_tablet_quotes({'rare': prices}, {'rare': info})
    assert {q['id']: Decimal(q['rare_divine']) for q in pairs} == {'0': 1, '1': Decimal('2.4')}
    assert info['retained_quotes']['0']['sample_at'] == EARLY
    prices, info = fetch(tmp_path, Market(batch(100, 100, stamp=EARLY)))
    assert values(prices)['1'] == 600
    assert info['retained_quotes']['1']['sample_at'] == LATE


def test_complete_view_backfills_first_install_and_previous_is_counted(tmp_path):
    active = batch(150, None, 85, stamp=LATE)
    active['data'][2]['data_source'] = 'previous'
    market = Market(active, batch(100, 50, 88, complete=True))
    prices, info = fetch(tmp_path, market)
    assert values(prices) == {'0': 150, '1': 50, '2': 85}
    assert [info[k] for k in ('current_rows', 'complete_rows', 'previous_rows', 'cache_rows')] == [1, 1, 1, 0]
    assert len(market.urls) == 2 and 'view=complete' in market.urls[-1]
    assert values(fetch(tmp_path, Market())[0]) == values(prices)


def test_failed_mixed_pagination_restarts_with_independent_complete_revision(tmp_path):
    pages = [live(0, 2), live(1, 2)]
    pages[1]['partial_snapshot']['revision'] += 1
    market = Market(pages, batch(101, 102, complete=True))
    prices, info = fetch(tmp_path, market)
    assert values(prices) == {'0': 101, '1': 102}
    assert info['source'] == 'complete' and 'revision' in info['live_error']
    assert len(market.urls) == 3
    assert values(fetch(tmp_path, Market())[0]) == values(prices)


@pytest.mark.parametrize('mutation', ['scope', 'rarity', 'league', 'server', 'view', 'exchange', 'id'])
def test_wrong_complete_market_never_replaces_a_valid_live_row(tmp_path, mutation):
    complete = batch(1, 200, complete=True)
    if mutation == 'scope':
        complete['scope']['server'] = 'cn'
    elif mutation == 'exchange':
        complete['data'][1]['converted']['rate_id'] = 'other'
    elif mutation == 'id':
        complete['data'][1]['id'] = '0'
    else:
        complete[mutation] = 'wrong'
    prices, info = fetch(tmp_path, Market(batch(100, None), complete))
    assert values(prices) == {'0': 100} and info['complete_warning']


@pytest.mark.parametrize('field,value', [
    ('name_en', 'Other'), ('generation', 'suffix'), ('text_en', 'Changed text'),
    ('tablet', 'Breach_Tablet'), ('trade_url', trade_url('other', 'rare')),
])
def test_same_id_with_changed_identity_or_query_is_not_carried(tmp_path, field, value):
    fetch(tmp_path, Market(batch(123, 456)))
    active = batch(None, 789)
    active['data'][0][field] = value
    assert values(fetch(tmp_path, Market(active))[0]) == {'1': 789}


def test_temporarily_absent_rows_are_replaced_by_renamed_ids(tmp_path):
    fetch(tmp_path, Market(batch(123, 456)))
    assert values(fetch(tmp_path, Market(batch(111)))[0]) == {'0': 111, '1': 456}
    active = batch(101, 102)
    active['data'][1]['id'] = 'new'
    assert values(fetch(tmp_path, Market(active))[0]) == {'0': 101, 'new': 102}


def test_corrupt_history_isolated_from_current_quotes(tmp_path):
    fetch(tmp_path, Market(batch(10, 20)))
    fetch(tmp_path, Market(batch(11, None)))
    path = next(tmp_path.glob('*.json'))
    data = json.loads(path.read_text())
    data['retained'][0]['data'][0]['league'] = 'Another'
    path.write_text(json.dumps(data), encoding='utf-8')
    assert values(fetch(tmp_path, Market())[0]) == {'0': 11}
    path.write_text('invalid', encoding='utf-8')
    prices, info = fetch(tmp_path, Market(batch(90, 100)))
    assert values(prices) == {'0': 90, '1': 100} and info['cache_read_error']


@pytest.mark.parametrize('count', [1, 2, 3])
def test_expired_conversion_requires_verified_low_samples(tmp_path, count):
    payload = native(count=count)
    payload['data'][0]['prices']['chaos']['max'] = 5
    payload['exchange_rates'] = dict(server='cn', league=payload['league'], id='rate', primary='divine',
                                     stale=True, values={'exalted': .002, 'chaos': .2})
    prices, _ = m.fetch_tablet_affix_prices(Market(payload), BASE, payload['league'], server='cn',
                                          cache_dir=tmp_path, allow_stale=True)
    assert bool(prices) == (count >= 2)
    if prices:
        assert prices['Ritual_Tablet'][0].price == 400


@pytest.mark.parametrize('server', ['cn', 'international'])
def test_directory_timeout_requires_matching_independent_active_season(tmp_path, server):
    selected = 'cn-current' if server == 'cn' else LEAGUE
    directory = dict(server=server, stale=False, default=LEAGUE,
                     data=[dict(name=LEAGUE, hardcore=False, current=True, source_season=selected)])
    def resolve(market, season):
        return m.resolve_latest_tablet_league(market, BASE, server, cache_dir=tmp_path, current_season=season)
    assert resolve(Market(directory), selected) == LEAGUE
    assert resolve(Market(), selected) == LEAGUE
    with pytest.raises(ValueError):
        resolve(Market(), 'New Season')
    with pytest.raises(OSError):
        resolve(Market(), '')
    with pytest.raises(ValueError):
        resolve(Market(dict(directory, stale=True)), selected)


def test_cn_whole_rechecks_currency_and_keeps_each_rarity_independently(tmp_path):
    fetch_whole(WholeClient(whole([row(), row('magic'), row('unique')])), cache_dir=tmp_path)
    pending = row('magic', status='no_listings', sample_count=0, prices={})
    for _ in range(3):
        result = fetch_whole(WholeClient(whole([row(), pending])), cache_dir=tmp_path)
        assert result['cache_rows'] == 2 and result['rows'] == 3
        assert set(result['base_prices']['Ritual_Tablet']['variants']) == {'normal', 'magic'}
        assert result['unique_prices']['freedom of faith']['price'] == '100E'
    assert fetch_whole(Market(), cache_dir=tmp_path)['rows'] == 3
    bad = dict(pending, trade_url=row('rare')['trade_url'])
    assert fetch_whole(WholeClient(whole([row(), bad])), cache_dir=tmp_path)['rows'] == 2


@pytest.mark.parametrize('unique', [True, False])
def test_ninja_cache_per_item_and_current_display_rates(tmp_path, unique):
    fetcher = m.fetch_poe_ninja_unique_tablets if unique else m.fetch_poe_ninja_precursor_tablets
    def payload(keep):
        rows = [dict(name='Example ' + str(i) if unique else 'Ritual Tablet', listingCount=2,
                     variant=variant, corrupted=False, primaryValue=.5) for i, variant in enumerate(['Normal', 'Magic'])]
        return dict(core=dict(primary='divine', rates=dict(exalted=100)), lines=rows[:keep])
    fetcher(Market(payload(2)), LEAGUE, cache_dir=tmp_path)
    report = fetcher(Market(payload(1)), LEAGUE, cache_dir=tmp_path)
    assert report['cache_rows'] == 1
    old = fetcher(Market(), LEAGUE, cache_dir=tmp_path, display_rates={'divine': 300, 'exalted': 1})
    assert old['source'] == 'cache' and old['cache_rows'] == 2
    assert (old['unique_prices']['example 1']['price'] if unique else old['prices']['Ritual_Tablet']['Magic']) == '150E'
    with pytest.raises(OSError):
        fetcher(Market(), 'New Season', cache_dir=tmp_path)


def test_same_publication_is_not_refetched_and_next_revision_can_fill_the_gap(tmp_path):
    fresh = batch(101, None, stamp=LATE)
    full = batch(90, 200, complete=True)
    fetch(tmp_path, Market(fresh, full))
    again = Market(fresh, full)
    prices, info = fetch(tmp_path, again)
    assert len(again.urls) == 1 and info['cache_rows'] == 1 and values(prices)['1'] == 200
    fresh['snapshot']['id'] = 'published-2'
    newer = batch(99, 350, complete=True, stamp=LATE)
    newer['snapshot']['id'] = 'published-2'
    next_market = Market(fresh, newer)
    prices, info = fetch(tmp_path, next_market)
    assert len(next_market.urls) == 2 and values(prices) == {'0': 101, '1': 350}


def test_offline_does_not_retimestamp_retained_rows_or_overwrite_with_empty(tmp_path):
    fetch(tmp_path, Market(batch(120, 320)))
    path = next(tmp_path.glob('*.json'))
    before = path.read_bytes()
    prices, info = fetch(tmp_path, Market(batch(None, None), batch(None, None, complete=True)))
    assert info['source'] == 'cache' and values(prices) == {'0': 120, '1': 320}
    assert path.read_bytes() == before


def test_old_cache_under_stale_fx_rejects_a_different_season_and_rarity(tmp_path):
    fetch(tmp_path, Market(batch(10, 200)))
    for league, rarity, server in [('Next', 'rare', 'international'), (LEAGUE, 'magic', 'international'),
                                   (LEAGUE, 'rare', 'cn')]:
        with pytest.raises(OSError):
            m.fetch_tablet_affix_prices(Market(), BASE, league, rarity=rarity, server=server,
                                        allow_stale=True, cache_dir=tmp_path)


def test_bad_or_missing_historical_modifier_does_not_disable_current_game_layer():
    from poe2_tablet_catalog import bind_game_stats
    current = m.Quote('test', Decimal(5), name='Current', generation='prefix', identifier='now')
    old = m.replace(current, name='Removed', historical=True, identifier='old')
    catalog = [dict(tablet='Ritual_Tablet', generation='prefix', name='Current',
                    stat='test_stat', mod_id='test', range=[1, 2])]
    _, audit = bind_game_stats({'Ritual_Tablet': [current, old]}, game_catalog=catalog)
    assert [x['id'] for x in audit] == ['now']
    with pytest.raises(ValueError):
        bind_game_stats({'Ritual_Tablet': [m.replace(old, historical=False)]}, game_catalog=catalog)


def test_current_no_fx_retains_original_converted_amount(tmp_path):
    from tests.test_tablet_cn import cn_page
    old = cn_page()
    league = old['league']
    def load(payload):
        return m.fetch_tablet_affix_prices(Market(payload), BASE, league, server='cn',
                                           allow_stale=True, cache_dir=tmp_path)
    load(old)
    newer = native()
    newer['data'][0].update(status='no_listings', sample_count=0, prices={})
    # Leave the first row unpriced while a new native row comes in.
    extra = native()['data'][0]
    extra.update(id='native', name_en='Native')
    newer['data'].append(extra)
    newer.update(total=2)
    newer['partial_snapshot']['validated'] = 2
    for payload in (newer, None):
        prices, info = load(payload)
        _, audit = m.pair_tablet_quotes({'rare': prices}, {'rare': info})
        assert len(audit) == 2
        assert Decimal(next(x['rare_divine'] for x in audit if x['id'] == '0')) == 1
        assert next(x['label'] for x in audit if x['id'] == 'native') == '4C*'


def sample(unit, count, lo, median, hi):
    return {unit: dict(count=count, min=lo, low_sample_median=median, max=hi)}


def test_stale_fx_reconstructs_an_exact_pooled_median_when_determined():
    rates = {'chaos': Decimal('0.1'), 'divine': Decimal(1), 'exalted': Decimal('.002')}
    samples = {**sample('divine', 1, 1, 1, 1), **sample('chaos', 2, 2, 4, 6),
               **sample('exalted', 3, 2, 60, 400)}
    # Sorted E values are 2, 60, 100, 300, 400, 500.
    assert m._stale_sample_median(dict(prices=samples, sample_count=6), rates) == (200, 'reconstructed_median')
    samples = {**sample('divine', 5, 1, 2, 4), **sample('chaos', 4, 10, 12.5, 50)}
    assert m._stale_sample_median(dict(prices=samples, sample_count=9), rates) == (1000, 'majority_currency_median')


@pytest.mark.parametrize('failure', ['unsupported', 'count', 'single', 'conversion', 'bounds', 'median', 'tie'])
def test_stale_samples_cannot_fabricate_a_mixed_quote(failure):
    rates = {'chaos': Decimal('.1'), 'exalted': Decimal('.002')}
    samples = {**sample('chaos', 2, 1, 2, 3), **sample('exalted', 1, 1, 1, 1)}
    item = dict(prices=samples, sample_count=3)
    if failure == 'unsupported': rates.pop('chaos')
    if failure == 'count': item['sample_count'] = 4
    if failure == 'single': samples['exalted']['max'] = 2
    if failure == 'conversion': item['converted'] = {'missing_count': 2}
    if failure == 'bounds': samples['chaos']['min'] = 4
    if failure == 'median': samples['chaos']['low_sample_median'] = 1.5
    if failure == 'tie':
        item.update(sample_count=8, prices={**sample('chaos',4,1,2,3), **sample('exalted',4,10,20,40)})
    assert m._stale_sample_median(item, rates) is None


def test_expired_fx_preserves_same_sample_official_median_then_refreshes(tmp_path):
    old = batch(10)
    old['data'][0].update(status='insufficient_sample', sample_count=6, sample_target=10)
    old['data'][0]['converted']['count'] = 6
    fetch(tmp_path, Market(old))
    expired = deepcopy(old)
    expired['exchange_rates']['stale'] = True
    expired['data'][0].update(converted=None, prices={**sample('chaos', 4, 1, 2, 3),
                                                    **sample('exalted', 2, 4, 5, 6)})
    prices, info = fetch(tmp_path, Market(expired))
    assert values(prices) == {'0': 10} and info['cache_rows'] == 1
    expired['data'][0]['searched_at'] = LATE
    prices, info = fetch(tmp_path, Market(expired))
    assert values(prices) == {'0': 100} and info['majority_currency_medians'] == ['0']
    assert prices['Ritual_Tablet'][0].low_sample
    assert m.pair_tablet_quotes({'rare':prices}, {'rare':info})[1][0]['label'].endswith('*')
