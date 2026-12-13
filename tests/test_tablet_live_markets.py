"""Season-start live prices, native denominations and sparse samples."""
from datetime import datetime, timezone

import pytest

from tests.test_tablet_affixes import Client, LEAGUE, m, page, quote
from tests.test_tablet_cn import LEAGUE as CN, cn_page

BASE = 'http://market.invalid'


def live(offset=0, total=1, rarity='rare'):
    identity = dict(server='international', league=LEAGUE, rarity=rarity, category='tablet')
    d = page([dict(quote(str(offset)), **identity)], offset, total, rarity)
    d.update(**identity, scope=identity, view='live', snapshot=None,
             partial_snapshot=dict(**identity, id='batch', revision=12, state='collecting',
                                   last_batch_at=datetime.now(timezone.utc).isoformat()))
    d['exchange_rates'].update(id='rate', server='international')
    return d


def native(rarity='rare', unit='chaos', count=3):
    d = cn_page(rarity)
    d.update(exchange_rates=None)
    d['partial_snapshot'].update(state='collecting', validated=1)
    d['data'][0].update(converted=None, status='insufficient_sample',
                        sample_target=10, sample_count=count,
                        prices={unit: dict(count=count, low_sample_median=4, min=3, max=6)})
    return d


def fetch(d):
    return m.fetch_tablet_affix_prices(Client({0:d}), BASE, d['league'], d['rarity'], server=d['server'])


def pair(a, b):
    prices, reports = {}, {}
    for d in (a,b):
        prices[d['rarity']], reports[d['rarity']] = fetch(d)
    return m.pair_tablet_quotes(prices, reports)


def test_international_initial_collection_is_usable_without_complete_snapshot():
    client = Client({0:live(0,2), 1:live(1,2)})
    groups, report = m.fetch_tablet_affix_prices(client, BASE, LEAGUE)
    assert report['rows'] == 2 and report['view'] == 'live' and report['pages'] == 2
    assert len(groups['Ritual_Tablet']) == 2
    assert all('view=live' in url and 'server=international' in url for url in client.urls)


@pytest.mark.parametrize('part,field,value', [
    ('partial_snapshot','revision',13), ('partial_snapshot','server','cn'),
    ('partial_snapshot','league','Standard'), ('exchange_rates','id','later'),
    ('exchange_rates','server','cn'), ('scope','rarity','magic'),
])
def test_live_pages_cannot_mix_or_poison_cache(tmp_path, part, field, value):
    second = live(1, 2)
    second[part][field] = value
    with pytest.raises(ValueError):
        m.fetch_tablet_affix_prices(Client({0:live(0,2),1:second}), BASE, LEAGUE, cache_dir=tmp_path)
    assert not list(tmp_path.iterdir())


def test_native_single_side_uses_no_synthetic_fx():
    prices, report = fetch(native())
    assert report['rates'] == {} and report['native_only'] and report['low_samples'] == 1
    groups, audit = m.pair_tablet_quotes({'rare':prices}, {'rare':report})
    assert groups['Ritual_Tablet'][0].label == '4C*'
    assert audit[0]['rare_divine'] is None and audit[0]['magic_divine'] is None
    assert audit[0]['price_rarities'] == ['rare']


def test_native_same_unit_range_and_incompatible_units():
    a, b = native(), native('magic')
    b['data'][0]['prices']['chaos']['low_sample_median'] = 5
    assert pair(a,b)[1][0]['label'] == '4~5C*'
    with pytest.raises(ValueError):
        pair(a,native('magic', 'divine'))


@pytest.mark.parametrize('bad', ['no_listings','one','count','mixed','unsupported','range','unexpected_conversion'])
def test_unusable_native_quotes_are_not_cached_as_prices(bad):
    d = native()
    row = d['data'][0]
    sample = row['prices']['chaos']
    if bad == 'no_listings': row.update(status='no_listings')
    if bad == 'one': row.update(sample_count=1); sample.update(count=1)
    if bad == 'count': sample.update(count=2)
    if bad == 'mixed': row['prices']['divine'] = sample.copy()
    if bad == 'unsupported': row['prices'] = {'chance':sample}
    if bad == 'range': sample.update(low_sample_median=99)
    if bad == 'unexpected_conversion': row['converted'] = dict(currency='exalted', median=1000)
    assert not fetch(d)[0]


def test_full_quote_takes_priority_over_sparse_and_missing_rates():
    a, b = live(), live(rarity='magic')
    b['data'][0].update(status='insufficient_sample', sample_target=10, sample_count=3)
    b['data'][0]['converted'].update(count=3, low_sample_median=200)
    assert fetch(b)[1]['low_samples'] == 1
    priced = pair(a,b)[1][0]
    assert priced['price_rarities'] == ['rare'] and '*' not in priced['label']
    assert pair(cn_page(),native('magic'))[1][0]['price_rarities'] == ['rare']
    b['data'][0]['converted'].update(count=2)
    assert not fetch(b)[0]


def test_native_complete_before_rates_and_rates_between_sides():
    d = native()
    d.update(snapshot=dict(d['scope'], id='full', stale=False), partial_snapshot=None)
    assert fetch(d)[1]['native_only']
    # The rare side was read without FX. The normal magic prices must still use E/C/D.
    magic = cn_page('magic')
    magic['data'][0]['converted']['low_sample_median'] = 20
    _, report = pair(d, magic)
    assert report[0]['label'] == '20E' and report[0]['price_rarities'] == ['magic']
