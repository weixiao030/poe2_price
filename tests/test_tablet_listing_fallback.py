from copy import deepcopy
import json
from urllib.parse import parse_qs, urlsplit
import pytest

from tests.test_tablet_affixes import LEAGUE, m, trade_url
from tests.test_tablet_continuity import BASE, EARLY, LATE, Market, batch, fetch, sample
from tests.test_tablet_live_markets import native


def listing(amount=18, unit='chaos', stamp=LATE, **fields):
    page = batch(None, stamp=stamp)
    row = page['data'][0]
    row.update(status='insufficient_sample', sample_count=1, sample_target=10,
               prices=sample(unit, 1, amount, amount, amount))
    row.update(fields)
    return page


def as_magic(page):
    page = deepcopy(page)
    for source in (page, page['scope'], page['snapshot'], page['partial_snapshot'], *page['data']):
        source['rarity'] = 'magic'
    for row in page['data']:
        row['trade_url'] = trade_url(row['id'], 'magic')
    return page


def read_pair(rare, magic):
    groups, reports = {}, {}
    for rarity, payload in [('rare', rare), ('magic', as_magic(magic))]:
        groups[rarity], reports[rarity] = fetch(None, Market(payload), rarity=rarity)
    return m.pair_tablet_quotes(groups, reports)[1]


@pytest.mark.parametrize('unit,price,label', [
    ('chaos', 18, '18C*'), ('exalted', 305, '305E*'), ('divine', 2, '2D*'),
])
def test_real_single_uses_original_currency_even_without_fx(tmp_path, unit, price, label):
    for payload in (listing(price, unit), native(unit=unit, count=1)):
        payload['data'][0].update(prices=sample(unit, 1, price, price, price))
        result, info = m.fetch_tablet_affix_prices(Market(payload), BASE, payload['league'],
                                                  allow_stale=True, server=payload['server'], cache_dir=tmp_path)
        row = m.pair_tablet_quotes({'rare': result}, {'rare': info})[1][0]
        assert row['label'] == label and row['price_statistics'] == {'rare': 'single_listing'}
        assert row['policy']['native_only'] and row['low_sample']
        assert row['rare_divine'] is None


@pytest.mark.parametrize('mutation', [
    dict(sample_count=True), dict(sample_target=1), dict(sample_target=None), dict(status='no_listings'),
    dict(prices={}), dict(prices=sample('divine', 1, 1, 2, 3)),
    dict(prices=sample('divine', 1, 1, 2, 1)), dict(prices=sample('chaos', 2, 1, 1, 1)),
    dict(prices=sample('chaos', True, 1, 1, 1)), dict(prices=sample('unknown', 1, 1, 1, 1)),
    dict(prices=sample('chaos', 1, 0, 0, 0)), dict(prices=sample('chaos', 1, -1, -1, -1)),
    dict(prices=sample('chaos', 1, 'NaN', 'NaN', 'NaN')),
    dict(prices={**sample('exalted', 1, 1, 1, 1), **sample('chaos', 1, 2, 2, 2)}),
    dict(converted=dict(currency='exalted', count=2, min=900)),
    dict(converted=dict(currency='exalted', count=1, min=900, missing_count=1)),
    dict(converted=dict(currency='exalted', count=1, min=901)),
    dict(converted=dict(currency='exalted', count=1, min=900, original_min=dict(currency='chaos', amount=17))),
    dict(converted=dict(currency='divine', count=1, min=900)),
])
def test_invalid_single_never_becomes_a_price(tmp_path, mutation):
    prices, _ = fetch(tmp_path, Market(listing(**mutation)))
    assert not prices and not list(tmp_path.iterdir())


def test_single_accepts_a_consistent_conversion_but_keeps_raw_price():
    page = listing(converted=dict(currency='exalted', count=1, min=900, max=900, low_sample_median=900))
    assert read_pair(page, batch(None))[0]['label'] == '18C*'


def test_latest_ask_when_two_single_listings_use_different_currencies():
    rare, magic = listing(1, 'divine', EARLY), listing(16, 'chaos', LATE)
    assert read_pair(rare, magic)[0]['label'] == '16C*'
    assert read_pair(magic, rare)[0]['label'] == '16C*'
    assert read_pair(rare, listing(4, 'divine', LATE))[0]['label'] == '1~4D*'


def test_single_cannot_change_existing_pair_or_anchors():
    normal = batch(100, 120, 205, 250)
    blank = batch(105, 107, 220, None)
    previous = read_pair(normal, blank)
    other = listing(99999, 'divine')['data'][0]
    blank['data'][3].update({k: other[k] for k in ('status', 'sample_count', 'sample_target', 'prices')})
    blank['data'][3]['name_en'] = 'Different name'
    assert read_pair(normal, blank) == previous
    # Adding an extreme single in a new gap must leave *all* other labels untouched.
    other.update(id='4', name_en='Affix 4', trade_url=trade_url('4', 'rare'))
    normal['data'].append(other)
    normal['total'] += 1
    pairs = read_pair(normal, blank)
    assert [x for x in pairs if x['id'] != '4'] == previous
    assert next(x['label'] for x in pairs if x['id'] == '4') == '99999D*'


def test_cache_and_complete_medians_take_priority_over_any_single(tmp_path):
    full = batch(250, stamp=EARLY, complete=True)
    for client in (Market(listing(), full), Market(listing(99)), Market()):
        prices, info = fetch(tmp_path, client)
        assert prices['Ritual_Tablet'][0].price == 250
        assert not prices['Ritual_Tablet'][0].native_unit
        assert info['complete_rows'] + info['cache_rows'] == 1
    latest, _ = fetch(tmp_path, Market(batch(350, stamp=LATE)))
    assert latest['Ritual_Tablet'][0].price == 350


def test_single_survives_empty_and_offline_then_yields_to_new_price(tmp_path):
    for client, expected in [(Market(listing(1, 'divine', EARLY)), '1D*'),
                             (Market(batch(None, stamp=LATE)), '1D*'), (Market(), '1D*'),
                             (Market(listing(18)), '18C*'), (Market(batch(500, stamp=LATE)), '1D')]:
        prices, info = fetch(tmp_path, client)
        assert m.pair_tablet_quotes({'rare':prices}, {'rare':info})[1][0]['label'] == expected


def test_live_finished_snapshot_does_not_download_duplicate_publication(tmp_path):
    active = listing()
    active['partial_snapshot'].update(complete=True, state='complete', snapshot_id='full', validated=1, expected=1)
    market = Market(active)
    assert fetch(tmp_path, market)[0] and len(market.urls) == 1


KEY = '0123456789abcdefabcd'


def point(value=18, stamp=EARLY):
    return dict(status='insufficient_sample', captured_at=stamp, snapshot_id='first',
                prices=dict(count=1, min=value, low_sample_median=value, max=value))


class Archive:
    def __init__(self, data=None, **overrides):
        self.data = [point()] if data is None else data
        self.overrides = overrides
        self.urls = []

    def get_json(self, url):
        self.urls.append(url)
        query = {k:v[0] for k,v in parse_qs(urlsplit(url).query).items()}
        query.pop('limit')
        answer = dict(query, id=KEY, data=self.data if query['currency'] == 'chaos' and query['rarity'] == 'rare' else [])
        answer.update(self.overrides)
        return answer


def recover(path, archive, revision='full', outage=False, existing=None, change=None):
    groups, reports, gaps = {}, {}, {}
    for rarity in ('rare', 'magic'):
        page = batch(None, 100)
        page['snapshot']['id'] = revision
        page['data'][0].update(id=KEY, trade_url=trade_url(KEY, 'rare'))
        if existing and rarity == 'rare':
            page['data'][0].update(status='ok', sample_count=10, converted=dict(currency='exalted', median=existing))
        if rarity == 'magic':
            page = as_magic(page)
            if change:
                page['data'][0].update(change)
        market = Market() if outage else Market(page)
        groups[rarity], reports[rarity] = fetch(path, market, rarity=rarity, listing_gaps=gaps)
    found = m._fill_listing_gaps(archive, BASE, 'international', LEAGUE, path, gaps, groups, reports)
    quotes = m.pair_tablet_quotes(groups, reports)[1]
    return found, {q['id']:q['label'] for q in quotes}


def test_online_history_survives_outage_and_only_fills_a_blank(tmp_path):
    archive = Archive()
    audit, labels = recover(tmp_path, archive)
    assert audit[KEY]['currency'] == 'chaos' and audit[KEY]['amount'] == '18' and labels[KEY] == '18C*'
    assert len(archive.urls) == 6 and all('/'+KEY+'/history?' in url for url in archive.urls)
    assert all('server=international' in url and 'Forbidden+Rites' in url for url in archive.urls)
    for outage in (True, False):
        assert recover(tmp_path, archive, outage=outage) == (audit, labels)
        assert len(archive.urls) == 6
    archive.data = [point(12, LATE), point(18, EARLY)]
    assert recover(tmp_path, archive, revision='later')[1][KEY] == '12C*'
    assert len(archive.urls) == 12
    assert recover(tmp_path, archive, revision='more', existing=500)[1][KEY] == '1D'
    assert len(archive.urls) == 12


@pytest.mark.parametrize('bad', ['server','league','category','rarity','id','currency'])
def test_wrong_history_scope_cannot_cross_markets(tmp_path, bad):
    assert KEY not in recover(tmp_path, Archive(**{bad:'other'}))[1]


@pytest.mark.parametrize('bad', [
    dict(tablet='Abyss_Tablet'), dict(generation='suffix'), dict(name_en='Another'), dict(text_en='Another'),
    dict(trade_url=trade_url('other','magic')), dict(trade_url=''), dict(status='invalid'), dict(prices={'chaos':{}}),
])
def test_ambiguous_or_invalid_blank_skips_history(tmp_path, bad):
    client = Archive()
    assert KEY not in recover(tmp_path, client, change=bad)[1] and not client.urls


def test_true_empty_history_and_bad_samples_are_not_zero_prices(tmp_path):
    data = [dict(point(), status='no_listings'), dict(point(), prices=None), dict(point(), captured_at='invalid'),
            dict(point(), snapshot_id=''), point(0), point(-1), point('NaN'),
            dict(point(), prices=dict(count=2, min=15, low_sample_median=18, max=20))]
    client = Archive(data)
    assert KEY not in recover(tmp_path, client)[1]
    assert KEY not in recover(tmp_path, client)[1] and len(client.urls) == 6
    data.append(dict(point(), prices=dict(count=2, min=15, low_sample_median=17.5, max=20)))
    assert recover(tmp_path, client, revision='later')[1][KEY] == '17.5C*'


def test_corrupt_history_cache_never_disables_current_quotes(tmp_path):
    audit, labels = recover(tmp_path, Archive())
    for path in tmp_path.glob('history-*.json'):
        saved = json.loads(path.read_text(encoding='utf-8'))
        saved['scope']['server'] = 'cn'
        path.write_text(json.dumps(saved), encoding='utf-8')
    found, current = recover(tmp_path, Archive(), outage=True)
    assert not found and current == {'1':labels['1']}


def test_timed_out_history_preserves_previous_ask_and_retries_the_next_time(tmp_path):
    class Timeout:
        def get_json(self, url):
            raise TimeoutError('market read timed out')

    baseline = recover(tmp_path, Archive())
    assert recover(tmp_path, Timeout(), revision='next') == baseline
    assert recover(tmp_path, Archive([point(30, LATE)]), revision='next')[1][KEY] == '30C*'


def test_expired_complete_cannot_displace_a_normal_quote():
    class SlowPublication(Market):
        def get_json(self, url):
            if 'view=complete' in url:
                raise TimeoutError('outage')
            return super().get_json(url)

    groups, report = fetch(None, SlowPublication(batch(500, None)))
    assert report['complete_warning'] == 'outage' and report['rows'] == 1
    assert m.pair_tablet_quotes({'rare':groups}, {'rare':report})[1][0]['label'] == '1D'
