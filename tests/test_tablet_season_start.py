"""Season startup: distinguish no published snapshot from the wrong market."""
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from tests.test_tablet_affixes import Client, m, page as affix_page, quote
from tests.test_tablet_cn import cn_page, LEAGUE
from tests.test_tablet_latest_season import directory
from tests.test_whole_tablets import Client as WholeClient, fetch, page, row

BASE = 'http://market.invalid'
SCRIPT = Path(__file__).resolve().parents[1] / 'desktop/scripts/audit-tablet-sources.py'


def pending(rarity='rare'):
    data = cn_page(rarity)
    progress = dict(data['scope'], state='collecting', processed=0, expected=254)
    data.update(data=[], total=0, exchange_rates=None,
                partial_snapshot=progress if rarity == 'rare' else None)
    return data


def whole_pending(state='collecting'):
    return page([row(status='pending', prices={}, sample_count=0)], updated_at=None,
                snapshot=None, stale=True, collection=dict(state=state, processed=0, expected=33))


@pytest.mark.parametrize('rarity', ['magic', 'rare'])
def test_empty_cn_live_page_does_not_retry_or_create_cache(tmp_path, rarity):
    client = Client({0: pending(rarity)})
    with pytest.raises(m.TabletSnapshotPending, match='尚未发布') as error:
        m.fetch_tablet_affix_prices(client, BASE, LEAGUE, rarity=rarity, server='cn',
                                    snapshot_retries=2, cache_dir=tmp_path)
    assert len(client.urls) == 1 and not list(tmp_path.iterdir())
    assert error.value.progress['state'] == ('collecting' if rarity == 'rare' else 'pending')


@pytest.mark.parametrize('mutation', ['market', 'scope', 'partial', 'nonempty', 'rates', 'later_page'])
def test_pending_diagnostic_does_not_mask_invalid_affixes(mutation):
    data = pending()
    pages = {0: data}
    if mutation == 'market':
        data['server'] = 'international'
    elif mutation == 'scope':
        data['scope'].pop('league')
    elif mutation == 'partial':
        data['partial_snapshot']['league'] = '永久'
    elif mutation == 'nonempty':
        data.update(data=cn_page()['data'], total=1)
    elif mutation == 'rates':
        data['exchange_rates'] = dict(server='international', league=LEAGUE)
    else:
        pages = {0: cn_page(total=2), 1: data}
    with pytest.raises(ValueError) as error:
        m.fetch_tablet_affix_prices(Client(pages), BASE, LEAGUE, server='cn')
    assert not isinstance(error.value, m.TabletSnapshotPending)
    if mutation == 'nonempty':
        assert '缺少本赛季汇率' in str(error.value)


@pytest.mark.parametrize('state', ['auth_required', 'collecting'])
def test_unpublished_whole_tablets_keep_freshness_and_market_checks(state):
    data = whole_pending(state)
    client = WholeClient(data)
    with pytest.raises(m.TabletSnapshotPending, match='0/33') as error:
        fetch(client, allow_stale=False)
    assert len(client.urls) == 1 and error.value.progress['state'] == state
    data['league'] = '永久'
    with pytest.raises(ValueError, match='market does not match'):
        fetch(WholeClient(data))
    # A new collection does not invalidate a usable published snapshot.
    assert fetch(WholeClient(page(collection=data['collection'])))['rows'] == 1


def test_pending_tables_reuse_only_previous_success_and_never_replace_it(tmp_path):
    def affixes(data):
        return m.fetch_tablet_affix_prices(Client({0: data}), BASE, LEAGUE, server='cn', cache_dir=tmp_path)
    affixes(cn_page())
    fetch(WholeClient(page()), cache_dir=tmp_path)
    saved = {p: p.read_bytes() for p in tmp_path.iterdir()}
    rows, report = affixes(pending())
    whole = fetch(WholeClient(whole_pending()), cache_dir=tmp_path)
    assert rows and whole['rows'] == 1
    for result in (report, whole):
        assert result['source'] == 'cache' and '尚未发布' in result['live_error']
    assert len(saved) == 2 and saved == {p: p.read_bytes() for p in tmp_path.iterdir()}


@pytest.fixture
def audit(monkeypatch):
    import sys
    monkeypatch.setattr(sys, 'path', sys.path.copy())
    spec = spec_from_file_location('audit_tablet_sources', SCRIPT)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize('rates', ['unavailable', 'stale', 'fresh'])
def test_audit_checks_native_quotes_and_counts_rows_not_groups(audit, rates):
    urls = []

    class Market:
        def __init__(self, **kwargs): pass
        def request_metrics(self): return urls
        def get_json(self, url):
            urls.append(url)
            query = parse_qs(urlsplit(url).query)
            path = urlsplit(url).path
            if path.endswith('/leagues'):
                return directory('cn')
            if path.endswith('/currencies'):
                if rates == 'unavailable':
                    raise RuntimeError('503')
                return dict(cn_page()['exchange_rates'], stale=rates == 'stale')
            if path.endswith('/whole-tablets/prices'):
                return page([row(), row('unique')])
            data = cn_page(query['rarity'][0])
            data['data'].append(dict(data['data'][0], id='second'))
            data['total'] = 2
            return data

    audit.RetryingRequests = Market
    report = audit.audit_market('cn', BASE)
    assert report['status'] == ('ok' if rates == 'fresh' else 'unavailable')
    assert report['exchange_rates']['status'] == ('ok' if rates == 'fresh' else rates)
    assert len(urls) == 5 and all(url.startswith(BASE) and 'server=cn' in url for url in urls)
    assert all(layer['rows'] == 2 for layer in report['layers'].values())
    assert report['layers']['magic']['groups'] == 1
    assert report['layers']['whole-tablets']['unique'] == 1


def test_audit_reports_pending_without_treating_catalog_as_prices(audit):
    class Market:
        def __init__(self, **kwargs): pass
        def request_metrics(self): return []
        def get_json(self, url):
            path = urlsplit(url).path
            if path.endswith('/leagues'):
                return directory('cn')
            if path.endswith('/currencies'):
                raise RuntimeError('503')
            if path.endswith('/whole-tablets/prices'):
                return whole_pending('auth_required')
            return pending(parse_qs(urlsplit(url).query)['rarity'][0])

    audit.RetryingRequests = Market
    report = audit.audit_market('cn', BASE)
    assert report['status'] == 'unavailable'
    assert report['layers']['whole-tablets']['collection']['state'] == 'auth_required'
    assert report['layers']['rare']['collection']['expected'] == 254
    assert all(layer['status'] == 'pending' and layer['rows'] == 0 for layer in report['layers'].values())


def test_international_sources_are_independent_of_shared_rates_and_each_other(audit):
    class Market:
        def __init__(self, **kwargs): pass
        def request_metrics(self): return []
        def get_json(self, url):
            path = urlsplit(url).path
            query = parse_qs(urlsplit(url).query)
            if path.endswith('/leagues'):
                return directory('international')
            if path.endswith('/currencies'):
                raise RuntimeError('503')
            if path.endswith('/prices'):
                assert query['server'] == ['international']
                return affix_page([quote()], rarity=query['rarity'][0])
            if query['type'] == ['PrecursorTablets']:
                raise RuntimeError('503')
            assert query['type'] == ['UniqueTablets']
            return dict(core=dict(primary='divine', rates=dict(exalted=500)),
                        lines=[dict(name='Freedom of Faith', primaryValue=2, listingCount=10)])

    audit.RetryingRequests = Market
    report = audit.audit_market('international', BASE)
    assert report['status'] == 'unavailable'
    assert report['layers']['magic']['rows'] == report['layers']['rare']['rows'] == 1
    assert report['layers']['precursor-tablets']['status'] == 'unavailable'
    assert report['layers']['unique-tablets'] == {'status': 'ok', 'rows': 1}
    assert 'whole-tablets' not in report['layers']
