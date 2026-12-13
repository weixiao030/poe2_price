"""Read-only contract audit of both tablet markets using production adapters."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / '物价补丁/tools'))
from build_poe2scout_price_patch import DEFAULT_TABLET_API_BASE
from price_sources.http_client import RetryingRequests
from poe2_tablet_prices import (
    fetch_tablet_affix_prices, fetch_tablet_display_rates,
    resolve_latest_tablet_league, fetch_poe_ninja_precursor_tablets,
    fetch_poe_ninja_unique_tablets, TabletSnapshotPending,
)
from poe2_whole_tablets import fetch_cn_whole_tablets


def layer_failure(exc):
    if isinstance(exc, TabletSnapshotPending):
        return {'status': 'pending', 'rows': 0, 'collection': exc.progress, 'error': str(exc)}
    return {'status': 'unavailable', 'error': f'{type(exc).__name__}: {exc}'}


def audit_market(server, api_base):
    client = RetryingRequests(max_retries=1, timeout=30, total_timeout=90)
    layers = {}
    report = {'server': server, 'layers': layers}
    try:
        league = resolve_latest_tablet_league(client, api_base, server)
        report['league'] = league
    except Exception as exc:
        report.update(status='unavailable', error=f'{type(exc).__name__}: {exc}', http=client.request_metrics())
        return report

    # Each price source has its own market identity and currency information.
    # A missing shared display rate must not hide the source's real status.
    rates = {}
    try:
        rates, rate_report = fetch_tablet_display_rates(client, api_base, league, server)
        report['exchange_rates'] = {**rate_report, 'status': 'stale' if rate_report['stale'] else 'ok'}
        if rate_report['stale']:
            rates = {}
    except Exception as exc:
        report['exchange_rates'] = layer_failure(exc)

    for rarity in ('magic', 'rare'):
        try:
            groups, metadata = fetch_tablet_affix_prices(
                client, api_base, league, rarity=rarity, server=server,
                allow_stale=False, allow_stale_snapshot=False,
            )
            layers[rarity] = {
                'status': 'ok' if metadata['rows'] else 'empty', 'groups': len(groups),
                **{key: metadata.get(key) for key in ('rows', 'total', 'pages', 'partial_snapshot', 'view', 'native_only', 'low_samples')},
            }
        except Exception as exc:
            layers[rarity] = layer_failure(exc)

    if server == 'cn':
        try:
            result = fetch_cn_whole_tablets(client, api_base, league, allow_stale=False, exchange_rates=rates)
            layers['whole-tablets'] = {
                'status': result['status'], 'rows': result['rows'], 'unique': len(result['unique_prices']),
                'pages': result['pages'], 'skipped': len(result['skipped']),
            }
        except Exception as exc:
            layers['whole-tablets'] = layer_failure(exc)
    else:
        try:
            result = fetch_poe_ninja_precursor_tablets(client, league, display_rates=rates)
            layers['precursor-tablets'] = {'status': 'ok', 'rows': result['usable_lines']}
        except Exception as exc:
            layers['precursor-tablets'] = layer_failure(exc)
        try:
            result = fetch_poe_ninja_unique_tablets(client, league, display_rates=rates)
            layers['unique-tablets'] = {'status': 'ok', 'rows': len(result['unique_prices'])}
        except Exception as exc:
            layers['unique-tablets'] = layer_failure(exc)

    ready = report['exchange_rates']['status'] == 'ok' and all(
        row['status'] in {'ok', 'partial'} and row['rows'] > 0 for row in layers.values()
    )
    report['status'] = 'ok' if ready else 'unavailable'
    report['http'] = client.request_metrics()
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=ROOT / 'desktop/test-results/tablet-source-audit.json')
    parser.add_argument('--api-base', default=DEFAULT_TABLET_API_BASE)
    args = parser.parse_args()
    with ThreadPoolExecutor(max_workers=2) as pool:
        markets = list(pool.map(lambda server: audit_market(server, args.api_base), ('international', 'cn')))
    report = {
        'checked_at': datetime.now(timezone.utc).isoformat(), 'read_only': True,
        'freshness_policy': 'fresh-only audit; production may retain same-season stale snapshots with timestamps',
        'markets': markets,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    for market in markets:
        print(json.dumps({key: value for key, value in market.items() if key != 'http'}, ensure_ascii=False))
    return int(any(market['status'] != 'ok' for market in markets))


if __name__ == '__main__':
    raise SystemExit(main())
