"""Optional tablet market layers. Generate validated resources before committing ZIP."""
from __future__ import annotations

from dataclasses import dataclass, replace
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import base64
import gzip
import hashlib
import io
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import html
import json
import math
import os
from pathlib import Path
import re
import struct
import tempfile
import threading
import time
import urllib.parse
import zipfile

from poe2_name_price_patch import (
    DEFAULT_PALETTE, PriceColorThresholds, _log_percentile, _parse_decimal_rate,
    atomic_write_bytes, compute_price_color_thresholds, format_colored_price, parse_price_palette, style_price,
    replace_file_with_retry, reuse_or_append_tablet_string, safe_unlink, apply_replacements_append,
    build_replacements, detect_base_item_layout, read_string_offset, scan_base_item_names,
)
from poe2_price_labels import format_unique_price_name, strip_existing_price
from poe2_tablet_refs import (
    ENGLISH_BASEITEMS, ORIGINAL, TYPES, canonical_reference, clean_references,
    clean_tablet_layer, validate_resources,
)
from poe2_tablet_display import format_pair, market_anchors, format_value, display_number, UNITS
from fractions import Fraction

TABLET_SLUGS = tuple(kind + "_Tablet" for kind in TYPES.values())
NINJA_URL = "https://poe.ninja/poe2/api/economy/stash/current/item/overview"
CHINESE = {"Traditional Chinese", "Simplified Chinese"}
LINE = re.compile(r'^(\s*)([#\d|+\-. ]+?)\s+"([^"\r\n]*)"([^\r\n]*)(\r?\n|$)$')
LANG = re.compile(r'^\s*lang\s+"([^"]+)"')
BLOCKS = re.compile(r'(?m)(?=^description[ \t]*\r?$)')
NUMBERS = re.compile(r'\{\d+(?::[^}]+)?\}|\(\d+-\d+\)|\b\d+\b')


def decimal(value) -> Decimal:
    try:
        number = Decimal(str(value))
        return number if number.is_finite() and -18 <= number.adjusted() <= 18 else Decimal(0)
    except (ValueError, InvalidOperation):
        return Decimal(0)


def format_price(value: Decimal, ratio: Decimal) -> str:
    if value <= 0 or ratio <= 0:
        return ""
    return format_value(value, {'exalted': Decimal(1), 'divine': ratio})


def _tablet_display_text(value) -> str:
    """Ignore balanced display styles for matching, never change emitted text.

    SHSS and other localization patches wrap coloured tiers in <AT1>{{...}}.
    Count braces so a trailing {0} placeholder or nested style is preserved.
    Malformed wrappers remain literal and cannot accidentally match a quote.
    """
    text = html.unescape(str(value or ""))
    marker = re.compile(r'<[A-Za-z#][A-Za-z0-9_:,()+\-\s]*>\{\{')
    output = []; position = 0
    while match := marker.search(text, position):
        output.append(text[position:match.start()])
        end = match.end(); depth = 2
        while end < len(text) and depth:
            if text[end] == '{': depth += 1
            elif text[end] == '}': depth -= 1
            end += 1
        if depth:
            output.append(text[match.start():]); position = len(text)
            break
        output.append(_tablet_display_text(text[match.end():end-2]))
        position = end
    output.append(text[position:])
    return re.sub(r'\[([^\]|]+)(?:\|([^\]]+))?\]', lambda m: m[2] or m[1], ''.join(output))


def _tablet_text_key(value) -> str:
    text = _tablet_display_text(value)
    text = re.sub(r'\{\d+(?::[^}]+)?\}', '__NUMBER__', text)
    text = re.sub(r'\(\d+(?:\.\d+)?-\d+(?:\.\d+)?\)|\b\d+(?:\.\d+)?\b', '__NUMBER__', text)
    # Singular game branches use "an additional" for the numeric value one.
    text = re.sub(r'\b(?:an|one) additional\b', '__NUMBER__ additional', text, flags=re.I)
    text = re.sub(r'\bthe first (?!__NUMBER__)', 'the first __NUMBER__ ', text, flags=re.I)
    text = re.sub(r'\bwill be a\b', 'will be', text, flags=re.I)
    text = re.sub(r'\bAbysses\b', 'Abyss', text, flags=re.I)
    text = re.sub(r'\bSentries\b', 'Sentry', text, flags=re.I)
    text = re.sub(r'\b(Strongbox|Boss)es\b', r'\1', text, flags=re.I)
    text = re.sub(r'\b(Monster|Modifier|Spirit|Essence|Shrine|Circle|Remnant|Hand|Chest|Exile|second|time|pack|Relic)s\b', r'\1', text, flags=re.I)
    return re.sub(r'\s+', ' ', text.replace('\\n', ' ')).strip().casefold()


@dataclass(frozen=True)
class Quote:
    text: str
    price: Decimal
    low: int | None = None
    high: int | None = None
    identifier: str = ""
    name: str = ""
    generation: str = ""
    stat: str = ""
    label: str = ""
    query_scope: str = ""
    sample_currencies: tuple = ()
    query_exact: bool | None = None
    query_context: str = ""
    query_reference: bool = False
    price_statistic: str = "median"
    game_range: tuple[int, int] | None = None
    native_unit: str = ""
    low_sample: bool = False
    historical: bool = False
    divine_per_exalted: Decimal = Decimal(0)
    listed_at: datetime | None = None
    divine_value_exact: Fraction | None = None
    divine_per_exalted_exact: Fraction | None = None


def _rate_fraction(rates, key) -> Fraction:
    value = (rates or {}).get(key)
    if value is None:
        return Fraction(0)
    if isinstance(value, Fraction):
        return value
    if isinstance(value, str) and '/' in value:
        try:
            num, den = value.split('/', 1)
            return Fraction(int(num), int(den))
        except (ValueError, ZeroDivisionError):
            return Fraction(0)
    parsed = decimal(value)
    return Fraction(parsed) if parsed > 0 else Fraction(0)


def _fraction_to_decimal(value: Fraction) -> Decimal:
    return Decimal(value.numerator) / Decimal(value.denominator)


def _snap_converted_divine_exact(row, exalted_value: Decimal, rates) -> Fraction | None:
    """Recover exact divine value when backend float64 conversion lost 1e-16 precision."""
    exalted_rate = _rate_fraction(rates, 'exalted')
    if exalted_value <= 0 or exalted_rate <= 0:
        return None
    converted_divine = Fraction(exalted_value) * exalted_rate
    samples = row.get('prices')
    if not isinstance(samples, dict):
        return None
    tol = Fraction(1, 10**12)
    for unit in ('divine', 'chaos', 'exalted'):
        sample = samples.get(unit)
        unit_rate = _rate_fraction(rates, unit)
        if not isinstance(sample, dict) or unit_rate <= 0:
            continue
        for field in ('median', 'low_sample_median', 'min', 'max'):
            raw = decimal(sample.get(field))
            if raw <= 0:
                continue
            candidate = Fraction(raw) * unit_rate
            if abs(converted_divine - candidate) <= tol * candidate:
                return candidate
    return None


def trade_query_scope(url, rarity, server="international", league=None):
    """Compare the actual search, removing only the requested item rarity."""
    try:
        parsed = urllib.parse.urlparse(str(url))
        host = {'international': 'www.pathofexile.com', 'cn': 'poe.game.qq.com'}.get(server)
        if parsed.hostname != host or not parsed.path.startswith('/trade2/search/poe2/'):
            return ''
        if league and urllib.parse.unquote(parsed.path.split('/')[-2]) != league:
            return ''
        token = parsed.path.rsplit('/', 1)[-1]
        if len(token) > 65536:
            return ''
        compressed = base64.urlsafe_b64decode(token + '=' * (-len(token) % 4))
        with gzip.GzipFile(fileobj=io.BytesIO(compressed)) as stream:
            raw = stream.read(65537)
        if len(raw) > 65536:
            return ''
        query = json.loads(raw)
        if query['filters']['type_filters']['filters']['rarity'].pop('option') != rarity:
            return ''
        # League and game context remain part of the comparison.
        context = parsed.path.rsplit('/', 1)[0]
        if server == 'cn':
            context = parsed.hostname + context
        return json.dumps([context, query], sort_keys=True, separators=(',', ':'))
    except (ValueError, KeyError, TypeError, OSError, EOFError):
        return ''


def pair_tablet_quotes(quotes_by_rarity, api_reports, display_rates=None):
    available = [rarity for rarity in ('magic', 'rare') if rarity in quotes_by_rarity
                 and api_reports[rarity].get('status', 'ok') == 'ok']
    if len(available) == 1:
        rarity = available[0]
        missing = 'rare' if rarity == 'magic' else 'magic'
        # Reuse the same single-value formatting policy without consuming the
        # failed snapshot. The report records only the source actually read.
        result, audit = pair_tablet_quotes(
            {side: quotes_by_rarity[rarity] for side in ('magic', 'rare')},
            {side: api_reports[rarity] for side in ('magic', 'rare')}, display_rates)
        for row in audit:
            if row['status'] == 'priced':
                row[missing + '_divine'] = None
                row['price_rarities'] = [rarity]
                row['price_statistics'] = {rarity: row['price_statistics'][rarity]}
                row['single_source_reason'] = missing + ' snapshot unavailable'
        return result, audit
    result = {}; audit = []; eligible = []
    rare_rate = decimal(api_reports['rare']['rates'].get('exalted'))
    magic_rate = decimal(api_reports['magic']['rates'].get('exalted'))
    rare_rate_exact = _rate_fraction(api_reports['rare'].get('rates_exact'), 'exalted') or (Fraction(rare_rate) if rare_rate > 0 else Fraction(0))
    magic_rate_exact = _rate_fraction(api_reports['magic'].get('rates_exact'), 'exalted') or (Fraction(magic_rate) if magic_rate > 0 else Fraction(0))
    for rarity, rate in (('rare', rare_rate), ('magic', magic_rate)):
        if rate <= 0 and not api_reports[rarity].get('native_only'):
            raise ValueError('tablet exchange rates are missing')
    # Convert each snapshot with its own rates, then display all prices using
    # one common revision. This also supports a cached side during an outage.
    rate_side = 'rare'
    if (rare_rate <= 0 or magic_rate > 0 and api_reports['rare'].get('source') == 'cache'
            and api_reports['magic'].get('source') != 'cache'):
        rate_side = 'magic'
    raw_side_rates = api_reports[rate_side].get('rates_exact') or api_reports[rate_side]['rates']
    rates = {k: _rate_fraction(raw_side_rates, k) for k in raw_side_rates if _rate_fraction(raw_side_rates, k) > 0}
    rates['divine'] = Fraction(1)
    if display_rates and display_rates.get('divine', 0) > 0:
        rates = {key: Fraction(value) / Fraction(display_rates['divine'])
                 for key, value in display_rates.items() if value > 0}
    for slug in TABLET_SLUGS:
        rare = {q.identifier:q for q in quotes_by_rarity['rare'].get(slug, [])}
        magic = {q.identifier:q for q in quotes_by_rarity['magic'].get(slug, [])}
        for identifier in sorted(rare.keys() | magic.keys()):
            rare_q, magic_q = rare.get(identifier), magic.get(identifier)
            # A lone listing only fills a blank. Ignore it before comparing
            # scopes so it cannot change or disqualify the existing label.
            if rare_q and magic_q and rare_q.price_statistic != magic_q.price_statistic:
                if rare_q.price_statistic == 'single_listing':
                    rare_q = None
                elif magic_q.price_statistic == 'single_listing':
                    magic_q = None
            q, other = rare_q or magic_q, magic_q or rare_q
            if not identifier or (q.text, q.name, q.generation, q.low, q.high) != (other.text, other.name, other.generation, other.low, other.high):
                audit.append({'tablet':slug, 'id':identifier, 'text':q.text, 'status':'excluded',
                              'reason':'magic/rare modifier identity differs'})
                continue
            rare_exact = rare_q is not None and not rare_q.native_unit and (
                rare_q.divine_value_exact is not None
                or rare_q.divine_per_exalted_exact is not None
                or bool(api_reports['rare'].get('rates_exact'))
            )
            magic_exact = magic_q is not None and not magic_q.native_unit and (
                magic_q.divine_value_exact is not None
                or magic_q.divine_per_exalted_exact is not None
                or bool(api_reports['magic'].get('rates_exact'))
            )
            rare_d = (rare_q.divine_value_exact if rare_q.divine_value_exact is not None
                      else Fraction(rare_q.price) * (rare_q.divine_per_exalted_exact or (Fraction(rare_q.divine_per_exalted) if rare_q.divine_per_exalted > 0 else rare_rate_exact))) if rare_q and not rare_q.native_unit else None
            magic_d = (magic_q.divine_value_exact if magic_q.divine_value_exact is not None
                       else Fraction(magic_q.price) * (magic_q.divine_per_exalted_exact or (Fraction(magic_q.divine_per_exalted) if magic_q.divine_per_exalted > 0 else magic_rate_exact))) if magic_q and not magic_q.native_unit else None
            rare_d_str = (str(_fraction_to_decimal(rare_d)) if rare_exact
                          else str(rare_q.price * (rare_q.divine_per_exalted or rare_rate))) if rare_d is not None else None
            magic_d_str = (str(_fraction_to_decimal(magic_d)) if magic_exact
                           else str(magic_q.price * (magic_q.divine_per_exalted or magic_rate))) if magic_d is not None else None
            exact = (q.query_exact, other.query_exact)
            single = 'magic' if rare_q is None else 'rare' if magic_q is None else None
            single_reason = 'other rarity has no usable quote' if single else ''
            reference = (q.query_reference and other.query_reference
                         and q.query_scope == other.query_scope)
            if (exact in ((True, False), (False, True)) and q.query_context
                    and q.query_context == other.query_context):
                single = 'rare' if q.query_exact else 'magic'
                single_reason = 'other query also matches a different available game modifier'
            elif (not q.query_scope or q.query_scope != other.query_scope
                    or False in exact and not reference):
                audit.append({'tablet':slug, 'id':identifier, 'text':q.text, 'status':'excluded',
                              'reason':('trade query includes a different available game modifier'
                                        if False in exact else 'trade query scope is missing or differs between rarities')})
                continue
            # A small sample never changes a full quote. If FX appeared between
            # requests, prefer the converted quote rather than mixing units.
            if not single and q.low_sample != other.low_sample:
                single = 'magic' if q.low_sample else 'rare'
                single_reason = 'other rarity has insufficient samples'
            if (not single and q.native_unit != other.native_unit
                    and q.price_statistic == other.price_statistic == 'single_listing'):
                # Keep a real ask in its original currency. No synthetic
                # spread or conversion between two isolated listings.
                newer_magic = other.listed_at and (not q.listed_at or other.listed_at > q.listed_at)
                single = 'magic' if newer_magic else 'rare'
                single_reason = 'latest single listing in its original currency'
            if not single and q.native_unit != other.native_unit:
                if q.native_unit and other.native_unit:
                    audit.append({'tablet':slug, 'id':identifier, 'text':q.text, 'status':'excluded',
                                  'reason':'different native currencies without exchange rates'})
                    continue
                single = 'magic' if q.native_unit else 'rare'
                single_reason = 'other rarity lacks exchange rates'
            chosen = other if single == 'magic' else q
            if chosen.native_unit:
                amounts = sorted({chosen.price} if single else {q.price, other.price})
                label = '~'.join(display_number(x) for x in amounts) + UNITS[chosen.native_unit]
                if chosen.low_sample:
                    label += '*'
                result.setdefault(slug, []).append(replace(chosen, label=label))
                audit.append({'tablet':slug, 'id':identifier, 'text':q.text, 'name':q.name,
                              'generation':q.generation, 'rare_divine':None, 'magic_divine':None,
                              'label':label, 'status':'priced', 'low_sample':chosen.low_sample,
                              'price_rarities':[single] if single else ['magic','rare'],
                              'price_statistics':{r: v.price_statistic for r,v in [('rare',q),('magic',other)]
                                                  if not single or r == single},
                              'single_source_reason':single_reason,
                              'display_mode':'range' if len(amounts)>1 else 'single',
                              'policy':{'currency':chosen.native_unit, 'native_only':True}})
                continue
            eligible.append((slug, q, other, rare_d, magic_d, rare_d_str, magic_d_str, single, reference, single_reason))
    if not eligible and result:
        return result, audit
    if not eligible:
        raise ValueError('no tablet pairs have matching trade query scopes or identities')
    values = lambda r, m, single: (r, r) if single == 'rare' else (m, m) if single == 'magic' else (r, m)
    anchors = market_anchors([tuple(_fraction_to_decimal(x) for x in values(row[3], row[4], row[7])) for row in eligible])
    for slug, q, other, rare_d, magic_d, rare_d_str, magic_d_str, single, reference, single_reason in eligible:
        counts = Counter()
        if single != 'magic': counts.update(dict(q.sample_currencies))
        if single != 'rare': counts.update(dict(other.sample_currencies))
        label, policy = format_pair(*values(rare_d, magic_d, single), rates, anchors, counts)
        chosen = other if single == 'magic' else q
        if chosen.low_sample:
            label += '*'
        result.setdefault(slug, []).append(replace(chosen, label=label))
        audit.append({'tablet':slug, 'id':q.identifier, 'text':q.text, 'name':q.name,
                      'generation':q.generation, 'rare_divine':rare_d_str,
                      'magic_divine':magic_d_str, 'label':label, 'status':'priced',
                      'low_sample':chosen.low_sample, 'price_rarities':[single] if single else ['magic', 'rare'],
                      'price_statistics':{r: quote.price_statistic for r, quote in [('rare',q),('magic',other)]
                                          if not single or r == single},
                      'single_source_reason':single_reason,
                      'query_scope_warning':('website reference price; query can also match a different game modifier'
                                             if reference else ''),
                      'display_mode':'range' if '~' in label else 'single', 'policy':policy})
    return result, audit


def quote_for_record(quote, text):
    """Resolve the variable against the game's placeholder; keep constants exact."""
    if _tablet_text_key(quote.text) != _tablet_text_key(text):
        return None
    quoted = NUMBERS.findall(_tablet_display_text(quote.text))
    if len(quoted) <= 1:
        return quote  # Includes the game's singular, written-out number branches.
    plain = _tablet_display_text(text)
    template = NUMBERS.findall(plain)
    if len(template) != len(quoted) or template.count('{0}') != 1:
        return None
    bounds = None
    for token, value in zip(template, quoted):
        if token == '{0}':
            parts = value.strip('()').split('-')
            if not all(part.isdigit() for part in parts):
                return None
            bounds = (int(parts[0]), int(parts[-1]))
        elif token != value:
            return None
    return replace(quote, low=bounds[0], high=bounds[1]) if bounds else None


def _tablet_price_from_row(row, rates=None) -> Decimal:
    return _tablet_price_details(row, rates)[0]


def _single_listing(row, rates):
    """Read a verifiable ask in E/C/D without a round trip through FX."""
    samples = row.get('prices')
    if not isinstance(samples, dict) or len(samples) != 1:
        return None
    unit, sample = next(iter(samples.items()))
    if (unit not in UNITS or not isinstance(sample, dict)
            or type(sample.get('count')) is not int or sample['count'] != 1):
        return None
    amount = decimal(sample.get('min'))
    if (amount <= 0 or not -12 <= amount.adjusted() <= 12 or amount != decimal(sample.get('max'))
            or any(decimal(sample[k]) != amount for k in ('median', 'low_sample_median') if k in sample)):
        return None
    converted = row.get('converted')
    if converted is not None:
        if (not isinstance(converted, dict) or converted.get('currency') != 'exalted'
                or type(converted.get('count')) is not int or converted['count'] != 1
                or converted.get('missing_count', 0) != 0 or rates.get(unit, 0) <= 0):
            return None
        original = converted.get('original_min')
        if original is not None and (not isinstance(original, dict) or original.get('currency') != unit
                                     or decimal(original.get('amount')) != amount):
            return None
        expected = amount * rates[unit] / rates['exalted']
        amounts = [decimal(converted[k]) for k in ('min', 'median', 'low_sample_median', 'max')
                   if k in converted]
        if not amounts or any(abs(x - expected) > Decimal('1e-8') * expected for x in amounts):
            return None
    return unit, amount, 'single_listing'


def _native_tablet_sample(row):
    """No FX: only an exact median of one supported currency, never a mixed book."""
    samples = row.get('prices')
    if not isinstance(samples, dict) or len(samples) != 1 or row.get('converted') is not None:
        return None
    unit, sample = next(iter(samples.items()))
    if (unit not in UNITS or not isinstance(sample, dict) or type(sample.get('count')) is not int
            or sample['count'] != row['sample_count'] or sample['count'] < 2):
        return None
    statistic = 'median' if 'median' in sample else 'low_sample_median'
    amount = decimal(sample.get(statistic))
    if 0 < decimal(sample.get('min')) <= amount <= decimal(sample.get('max')):
        return unit, amount, statistic
    return None


def _stale_sample_median(row, rates):
    """Recover low-sample quotes when a stale FX marker suppresses converted.

    For groups of up to three, min / median / max determine every observation.
    With larger groups use only a majority currency's actual median and report
    that choice. A median of medians is not the median of the pooled listings.
    """
    samples = row.get('prices')
    size = row.get('sample_count')
    exalted_rate = _rate_fraction(rates, 'exalted')
    if (not isinstance(samples, dict) or not samples or row.get('converted') is not None
            or type(size) is not int or not 2 <= size <= 100 or exalted_rate <= 0):
        return None
    total = 0
    majority = None
    observations = []
    for unit, sample in samples.items():
        unit_rate = _rate_fraction(rates, unit)
        if not isinstance(sample, dict) or unit_rate <= 0:
            return None
        count = sample.get('count')
        if type(count) is not int or not 0 < count <= size:
            return None
        total += count
        lo = decimal(sample.get('min'))
        mid = decimal(sample.get('median', sample.get('low_sample_median')))
        hi = decimal(sample.get('max'))
        if (not 0 < lo <= mid <= hi or count == 1 and lo != hi
                or count == 2 and abs(lo + hi - 2 * mid) > Decimal('1e-8') * hi):
            return None
        factor = unit_rate / exalted_rate
        if 2 * count > size:
            majority = _fraction_to_decimal(Fraction(mid) * factor), 'majority_currency_median'
        if count <= 3:
            amounts = {1: (mid,), 2: (lo, hi), 3: (lo, mid, hi)}[count]
            observations.extend(Fraction(value) * factor for value in amounts)
        elif lo == hi:
            observations.extend([Fraction(mid) * factor] * count)
    if total != size:
        return None
    if len(samples) == 1:
        return majority[0], 'low_sample_median'
    if len(observations) != size:
        return majority
    observations.sort()
    return _fraction_to_decimal((observations[(size - 1) // 2] + observations[size // 2]) / 2), 'reconstructed_median'


def _order_stat_bounds(groups, rank):
    """Return exact [lower, upper] bounds for the 0-indexed rank across currency groups."""
    candidates = sorted({v for _, lo, mid, hi in groups for v in (lo, mid, hi)})

    def min_le(count, lo, mid, hi, value):
        if value >= hi:
            return count
        if value >= mid:
            return (count + 1) // 2
        if value >= lo:
            return 1
        return 0

    def max_le(count, lo, mid, hi, value):
        if value >= hi:
            return count
        if value >= mid:
            return count - 1
        if value >= lo:
            return count // 2
        return 0

    lo_bound = next(v for v in candidates if sum(max_le(*g, v) for g in groups) >= rank + 1)
    hi_bound = next(v for v in candidates if sum(min_le(*g, v) for g in groups) >= rank + 1)
    return lo_bound, hi_bound


def _bounded_sample_median(row, rates):
    """Derive exact or tightly bounded pooled medians for ok rows without converted."""
    samples = row.get('prices')
    size = row.get('sample_count')
    exalted_rate = _rate_fraction(rates, 'exalted')
    if (not isinstance(samples, dict) or not samples or row.get('converted') is not None
            or type(size) is not int or not 2 <= size <= 100 or exalted_rate <= 0):
        return None
    total = 0
    groups = []
    for unit, sample in samples.items():
        unit_rate = _rate_fraction(rates, unit)
        if not isinstance(sample, dict) or unit_rate <= 0:
            return None
        count = sample.get('count')
        if type(count) is not int or not 0 < count <= size:
            return None
        total += count
        lo = decimal(sample.get('min'))
        mid = decimal(sample.get('median', sample.get('low_sample_median')))
        hi = decimal(sample.get('max'))
        if (not 0 < lo <= mid <= hi or count == 1 and lo != hi
                or count == 2 and abs(lo + hi - 2 * mid) > Decimal('1e-8') * hi):
            return None
        factor = unit_rate / exalted_rate
        groups.append((count, Fraction(lo) * factor, Fraction(mid) * factor, Fraction(hi) * factor))
    if total != size:
        return None
    l1, h1 = _order_stat_bounds(groups, (size - 1) // 2)
    l2, h2 = _order_stat_bounds(groups, size // 2)
    med_lo, med_hi = (l1 + l2) / 2, (h1 + h2) / 2
    if med_lo <= 0 or med_hi < med_lo:
        return None
    if med_lo == med_hi:
        return _fraction_to_decimal(med_lo), 'reconstructed_median'
    return _fraction_to_decimal((med_lo + med_hi) / 2), 'bounded_median'


def _partial_converted_quote(row, rates):
    """Recover verified convertible-subset quotes when a minor currency lacks FX."""
    samples = row.get('prices')
    size = row.get('sample_count')
    if (not isinstance(samples, dict) or not samples
            or type(size) is not int or not 2 <= size <= 100):
        return None
    rates = rates or {}
    exalted_rate = _rate_fraction(rates, 'exalted')
    conv_samples = {}
    conv_count = 0
    unconv_count = 0
    for unit, sample in samples.items():
        if not isinstance(sample, dict):
            return None
        count = sample.get('count')
        if type(count) is not int or not 0 < count <= size:
            return None
        lo = decimal(sample.get('min'))
        mid = decimal(sample.get('median', sample.get('low_sample_median')))
        hi = decimal(sample.get('max'))
        if (not 0 < lo <= mid <= hi or count == 1 and lo != hi
                or count == 2 and abs(lo + hi - 2 * mid) > Decimal('1e-8') * hi):
            return None
        convertible = unit == 'exalted' or (exalted_rate > 0 and _rate_fraction(rates, unit) > 0)
        if convertible:
            conv_count += count
            conv_samples[unit] = sample
        else:
            unconv_count += count
    if conv_count + unconv_count != size or conv_count < 2 or unconv_count <= 0:
        return None
    converted = row.get('converted')
    if converted is not None:
        if (not isinstance(converted, dict)
                or str(converted.get('currency', '')).lower() not in {'exalted', 'exalted orb'}
                or type(converted.get('count')) is not int
                or type(converted.get('missing_count')) is not int
                or converted['count'] != conv_count
                or converted['missing_count'] != unconv_count):
            return None
        for key in ('median', 'low_sample_median'):
            value = decimal(converted.get(key))
            if value > 0:
                return value, 'partial_converted_median', conv_count <= unconv_count
        return None
    if exalted_rate <= 0:
        return None
    sub_row = {'prices': conv_samples, 'sample_count': conv_count, 'converted': None}
    recovered = _stale_sample_median(sub_row, rates) or _bounded_sample_median(sub_row, rates)
    if not recovered or recovered[0] <= 0:
        return None
    return recovered[0], 'partial_converted_median', conv_count <= unconv_count


def _tablet_price_details(row, rates=None):
    converted = row.get("converted") or {}
    fallback = (Decimal(0), '')
    if str(converted.get("currency", "")).lower() in {"exalted", "exalted orb"}:
        # An incomplete conversion must not silently turn a subset into the total.
        if converted.get("missing_count", 0):
            return Decimal(0), ''
        for key in ("median", "low_sample_median"):
            if decimal(converted.get(key)) > 0:
                return decimal(converted[key]), key
        if decimal(converted.get('min')) > 0:
            fallback = (decimal(converted['min']), 'min')
    rates = rates or {}
    groups = row.get("prices") or {}
    values = []; medians = []
    for unit, sample in groups.items():
        if not isinstance(sample, dict):
            return fallback
        factor = Fraction(1)
        if unit != "exalted":
            exalted_rate = _rate_fraction(rates, "exalted")
            unit_rate = _rate_fraction(rates, unit)
            if exalted_rate <= 0 or unit_rate <= 0:
                return fallback
            factor = unit_rate / exalted_rate
        for key in ('median', 'low_sample_median'):
            if decimal(sample.get(key)) > 0:
                medians.append((_fraction_to_decimal(Fraction(decimal(sample[key])) * factor), key))
                break
        values.append(_fraction_to_decimal(Fraction(decimal(sample.get('min'))) * factor))
    # Currency-group medians cannot reconstruct a combined median. Their
    # minima can reconstruct the minimum when every group is convertible.
    if len(groups) == 1 and medians:
        return medians[0]
    if fallback[0] > 0:
        return fallback
    if values and all(v > 0 for v in values):
        return min(values), 'min'
    return Decimal(0), ''


class TabletSnapshotError(ValueError):
    """A successful response contains an unavailable or inconsistent snapshot."""


class TabletSnapshotPending(ValueError):
    """A confirmed market without a published snapshot. Do not restart pagination."""

    def __init__(self, layer, collection, server='cn'):
        state = collection.get('state', 'pending')
        self.progress = {'state': state}
        detail = {'auth_required': '上游采集服务等待授权', 'collecting': '上游采集中'}.get(state, '等待采集')
        done, total = collection.get('processed'), collection.get('expected')
        if type(done) is int and type(total) is int and 0 <= done <= total and total > 0:
            self.progress.update(processed=done, expected=total)
            detail += f' {done}/{total}'
        market = '国服' if server == 'cn' else '国际服'
        super().__init__(f'{market}{layer}本赛季报价尚未发布（{detail}）')


def resolve_latest_tablet_league(client, api_base, server, *, cache_dir=None, current_season='', report=None):
    """Tablets always follow this server's current softcore season."""
    if server not in {'cn', 'international'}:
        raise ValueError('unsupported tablet server')
    query = urllib.parse.urlencode(dict(server=server, category='tablet', rarity='rare', league='auto'))
    url = api_base.rstrip('/') + '/api/v1/leagues?' + query
    path = Path(cache_dir) / ('directory-' + hashlib.sha256(url.encode()).hexdigest() + '.json') if cache_dir else None
    cached = False
    try:
        deadline = time.monotonic() + 10 if path and path.exists() and current_season else None
        payload = _market_json(client, url, deadline)
    except Exception:
        # An independent current-season selection must corroborate the cached
        # directory. Never infer the latest season from saved prices alone.
        if not path or not path.exists() or not current_season:
            raise
        saved = json.loads(path.read_text(encoding='utf-8'))
        if saved.get('url') != url:
            raise ValueError('碑牌赛季目录来源不匹配')
        payload = saved['payload']
        cached = True
    if (not isinstance(payload, dict) or payload.get('server') != server
            or payload.get('stale') is True or not payload.get('default')):
        raise ValueError('碑牌最新赛季目录不可用')
    matches = [row for row in payload.get('data', [])
               if row.get('name') == payload['default'] and row.get('hardcore') is False
               and not row.get('archived') and not row.get('permanent')
               and row.get('current') is not False]
    if len(matches) != 1:
        raise ValueError('碑牌目录没有唯一的当前普通赛季')
    if cached:
        expected = matches[0].get('source_season') if server == 'cn' else matches[0]['name']
        if not expected or current_season != expected:
            raise ValueError('碑牌缓存目录与当前赛季不一致')
        if report is not None:
            report.update(directory_source='cache', directory_saved_at=saved['saved_at'])
    elif path:
        _write_market_cache(path, {'url':url, 'saved_at':datetime.now(timezone.utc).isoformat(),
                                   'payload':payload}, report if report is not None else {})
    return matches[0]['name']


def fetch_tablet_display_rates(client, api_base, league, server):
    """Load E/C/D units from the tablet season, independently of ordinary prices."""
    query = urllib.parse.urlencode(dict(server=server, category='tablet', rarity='rare', league=league))
    payload = client.get_json(api_base.rstrip('/') + '/api/v1/currencies?' + query)
    if (payload.get('server') != server or payload.get('league') != league
            or payload.get('primary') not in {'divine', 'exalted'}
            or type(payload.get('stale')) is not bool):
        raise ValueError('碑牌汇率与服务器或最新赛季不一致')
    # Whole tablets can be listed in other currencies (e.g. annul/chance).
    # Keep this server/season's rates so those samples can also use E/C/D.
    values = {key: decimal(value) for key, value in payload.get('values', {}).items()}
    if values.get('exalted', 0) <= 0 or values.get('divine', 0) <= 0:
        raise ValueError('碑牌最新赛季缺少有效汇率')
    rates = {key: value / values['exalted'] for key, value in values.items() if value > 0}
    return rates, {key: payload.get(key) for key in
                   ('id', 'server', 'league', 'stale', 'source', 'fetched_at', 'source_updated_at')}


def resolve_cn_tablet_league(client, api_base, season="", current=True):
    """Resolve the CN trade name; never substitute an international season."""
    query = urllib.parse.urlencode(dict(server='cn', category='tablet', rarity='rare'))
    payload = client.get_json(api_base.rstrip('/') + '/api/v1/leagues?' + query)
    if payload.get('server') != 'cn' or payload.get('stale') is not False:
        raise ValueError('国服碑牌赛季目录不可用')
    # Historical provider IDs have stable published trade-name equivalents.
    aliases = {'RunesofAldur': '奥杜尔秘符', 'standard': '永久'}
    rows = [r for r in payload.get('data', []) if r.get('hardcore') is False]
    matches = [r for r in rows if season and season in (r.get('source_season'), r.get('name'), r.get('slug'))]
    if not matches and season in aliases:
        matches = [r for r in rows if r.get('name') == aliases[season]]
    if not matches and current and (not season or season == payload.get('source_season')):
        matches = [r for r in rows if r.get('name') == payload.get('default') and r.get('current') is True]
    if len(matches) != 1 or not matches[0].get('name'):
        raise ValueError(f'国服碑牌目录没有唯一匹配的赛季：{season or "当前赛季"}')
    return matches[0]['name']


def _sample_time(row):
    for key in ('searched_at', 'fetched_at'):
        try:
            stamp = datetime.fromisoformat(str(row.get(key)).replace('Z', '+00:00'))
            if stamp.tzinfo:
                return stamp.astimezone(timezone.utc)
        except (ValueError, OverflowError):
            pass
    return None


def _write_market_cache(path, payload, report):
    temporary = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix='.tablet-', suffix='.json', dir=path.parent)
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(payload, stream, ensure_ascii=False)
        replace_file_with_retry(temporary, path)
    except OSError as exc:
        report['cache_write_error'] = str(exc)
    finally:
        if temporary:
            safe_unlink(temporary)


class _MarketPages:
    def __init__(self, pages):
        self.pages = pages

    def get_json(self, url):
        return self.pages[url]


def _market_json(client, url, deadline=None, retry=True):
    if deadline is not None:
        from price_sources.http_client import RetryingRequests
        if isinstance(client, RetryingRequests):
            return client.get_json(url, deadline=deadline, retry=retry)
    return client.get_json(url)


def _page_rows(pages):
    # Older cache writers sometimes kept surplus pages after a pagination
    # restart. Only use the contiguous pages consumed by the validator.
    rows = {}
    offset = 0
    for page in sorted(pages.values(), key=lambda item: item['offset']):
        if page['offset'] != offset:
            raise ValueError('invalid cached market page offset')
        for row in page['data']:
            rows[row['id']] = page, row
        offset += len(page['data'])
        if offset == page['total']:
            break
    return rows


def _retain_rows(selected):
    """Keep one original row per carried ID, sharing its original market/FX metadata."""
    groups = {}
    for page, row in selected:
        if id(page) not in groups:
            groups[id(page)] = dict(page, data=[], offset=0, total=0)
        group = groups[id(page)]
        group['data'].append(row)
        group['total'] += 1
    return list(groups.values())


def _affix_identity(row, rarity, server, league):
    return (row.get('tablet'), row.get('generation'), row.get('name_en'), row.get('text_en'),
            trade_query_scope(row.get('trade_url'), rarity, server, league))


def _merge_affix_history(prices, report, pages, history):
    # Never concatenate different pagination revisions. Each candidate here
    # came through the same full snapshot and row validators independently.
    rows = _page_rows(pages)
    choices = {}
    current_mods = {(row.get('tablet'), row.get('generation'), row.get('name_en'))
                    for _, row in rows.values()}
    for source, groups, meta, raw in [(report['source'], prices, report, rows), *history]:
        for slug, quotes in groups.items():
            for quote in quotes:
                key = quote.identifier
                page, row = raw[key]
                stamp = _sample_time(row)
                if raw is not rows:
                    if key in choices:
                        previous_time, _, previous = choices[key][:3]
                        # Keep all pre-existing multi-sample choices intact.
                        old_single = previous.price_statistic == 'single_listing'
                        new_single = quote.price_statistic == 'single_listing'
                        if new_single and not old_single:
                            continue
                        if old_single == new_single and (not stamp or not previous_time or stamp < previous_time):
                            continue
                        # For the very same listings retain a real pooled median
                        # if the market has just stopped publishing conversions.
                        if old_single == new_single and stamp == previous_time and not (
                                previous.price_statistic in ('min', 'majority_currency_median', 'bounded_median', 'partial_converted_median')
                                and quote.price_statistic in ('median', 'low_sample_median', 'reconstructed_median')):
                            continue
                    if (not quote.query_scope or key not in rows and
                            (slug, quote.generation, quote.name) in current_mods):
                        continue
                    if key in rows and _affix_identity(rows[key][1], report['rarity'], report['server'],
                                                        report['league']) != (slug, quote.generation,
                                                        quote.name, quote.text, quote.query_scope):
                        continue
                    if key in choices and key not in rows:
                        prior = choices[key]
                        if (slug, quote.name, quote.generation, quote.text, quote.query_scope) != (
                                prior[1], prior[2].name, prior[2].generation, prior[2].text, prior[2].query_scope):
                            continue
                    quote = replace(quote, historical=True,
                                    divine_per_exalted=decimal(meta['rates'].get('exalted')),
                                    divine_per_exalted_exact=_rate_fraction(meta.get('rates_exact'), 'exalted') or None)
                origin = 'previous' if source == 'live' and row.get('data_source') == 'previous' else source
                if origin != 'live' and not quote.historical:
                    quote = replace(quote, historical=True)
                choices[key] = stamp, slug, quote, origin, page, row
    result = {}
    retained = []
    sources = Counter()
    stamps = []
    audit = {}
    for key, (stamp, slug, quote, origin, page, row) in choices.items():
        result.setdefault(slug, []).append(quote)
        sources[origin] += 1
        if key not in rows or page is not rows[key][0]:
            retained.append((page, row))
        if origin != 'live':
            if stamp:
                stamps.append(stamp)
            audit[key] = {'source': origin, 'sample_at': stamp.isoformat() if stamp else None,
                          'snapshot': (page.get('snapshot') or {}).get('id'),
                          'exchange_revision': (page.get('exchange_rates') or {}).get('id')}
    report.update(rows=len(choices), current_rows=sources['live'], previous_rows=sources['previous'],
                  cache_rows=sources['cache'], complete_rows=sources['complete'], retained_quotes=audit,
                  oldest_retained_at=min(stamps).isoformat() if stamps else None,
                  low_samples=sum(item[2].low_sample for item in choices.values()),
                  recovered_medians=[key for key, item in choices.items()
                                     if item[2].price_statistic == 'reconstructed_median'],
                  majority_currency_medians=[key for key, item in choices.items()
                                             if item[2].price_statistic == 'majority_currency_median'],
                  bounded_medians=[key for key, item in choices.items()
                                   if item[2].price_statistic == 'bounded_median'],
                  partial_converted_medians=[key for key, item in choices.items()
                                             if item[2].price_statistic == 'partial_converted_median'],
                  minimum_price_ids=[key for key, item in choices.items() if item[2].price_statistic == 'min'])
    return result, _retain_rows(retained)


def fetch_tablet_affix_prices(client, api_base, league, rarity="rare", allow_stale=False,
                             allow_stale_snapshot=False, snapshot_retries=0, on_retry=None,
                             cache_dir=None, server="international", listing_gaps=None):
    if server not in {'international', 'cn'}:
        raise ValueError('unsupported tablet server')
    identity = {'api_base':api_base.rstrip('/'), 'league':league, 'rarity':rarity}
    identity.update(server=server, view='live')
    cache_key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    cache_path = Path(cache_dir) / (cache_key + '.json') if cache_dir else None
    args = (api_base, league, rarity, allow_stale, allow_stale_snapshot)
    pages = {}
    history = []
    cached = None
    cache_error = None
    if cache_path and cache_path.exists():
        try:
            saved = json.loads(cache_path.read_text(encoding='utf-8'))
            if saved.get('schema') != 1 or saved.get('identity') != identity or not saved.get('saved_at'):
                raise ValueError('cached tablet market does not match selection')
            prior = _fetch_tablet_affix_snapshot(_MarketPages(saved['pages']), *args, server,
                                                 view=saved.get('request_view', 'live'))
            history.append(('cache', *prior, _page_rows(saved['pages'])))
            cached = saved
            if allow_stale:
                for group in saved.get('retained') or []:
                    try:
                        prior_group = _fetch_tablet_affix_snapshot(
                            _RetainedPage(group), *args, server, view=group.get('view') or 'live')
                        history.append(('cache', *prior_group, _page_rows({0: group})))
                    except (ValueError, KeyError, TypeError, AttributeError, ArithmeticError):
                        continue
        except Exception as exc:
            cache_error = exc

    # The entire live read (including restarts) shares a short deadline once
    # this market has a usable local snapshot.
    live_deadline = time.monotonic() + 15 if cached and allow_stale else None
    class RecordingClient:
        def get_json(self, url):
            if 'offset=0&' in url:
                pages.clear()
            result = _market_json(client, url, live_deadline)
            pages[url] = result
            return result

    failure = None
    try:
        prices, report = _fetch_tablet_with_retry(RecordingClient(), *args, snapshot_retries, on_retry, server)
        if not prices and (cached or cache_error):
            raise TabletSnapshotError('tablet snapshot contains no usable prices')
        report['source'] = 'live'
    except Exception as exc:
        failure = exc
    # A live collection can change revision between pages or contain blank
    # current rows. Ask for the previous publication once, with a short budget.
    request_view = 'live'
    checked = None
    missing = not failure and report['view'] == 'live' and (
        report['rows'] < report['total'] or any(q.price_statistic == 'single_listing'
                                                 for group in prices.values() for q in group))
    if missing:
        first = next(iter(pages.values()))
        state, fx = first.get('snapshot') or {}, first.get('exchange_rates') or {}
        # Repeat a complete read only when its publication, FX or market
        # identity changes. The best rows from that revision are retained.
        revision = [state.get('id'), fx.get('id'), fx.get('stale')]
        partial = report.get('partial_snapshot') or {}
        identical = (state and partial.get('complete') is True and partial.get('state') == 'complete'
                     and partial.get('snapshot_id') == state.get('id')
                     and partial.get('validated') == partial.get('expected') == report['total'])
        if identical or (state and cached and cached.get('complete_checked') == revision and not cache_error):
            checked = revision
        missing = bool(state and not checked and (report['partial_snapshot'] or not prices))
    unavailable = isinstance(failure, TabletSnapshotError) or isinstance(failure, OSError) and not cached
    if allow_stale and (missing or unavailable):
        complete = {}
        try:
            deadline = time.monotonic() + 15
            class CompleteClient:
                def get_json(self, url):
                    result = _market_json(client, url, deadline, retry=False)
                    complete[url] = result
                    return result
            full, info = _fetch_tablet_affix_snapshot(CompleteClient(), *args, server, view='complete')
            if full and (failure or not prices):
                prices, report, pages, request_view = full, info, complete, 'complete'
                report.update(source='complete', live_error=str(failure or 'no live prices'),
                              snapshot_attempts=getattr(failure, 'snapshot_attempts', 1),
                              snapshot_retry_reasons=getattr(failure, 'snapshot_retry_reasons', []))
                failure = None
            elif full:
                if info['snapshot'] == revision[0]:
                    checked = revision
                history.insert(0, ('complete', full, info, _page_rows(complete)))
        except Exception as exc:
            if not failure:
                report['complete_warning'] = str(exc)
    if failure:
        if not cached:
            if cache_error:
                raise ValueError(f'{failure}; cached snapshot rejected: {cache_error}') from failure
            raise failure
        _, prices, report, _ = history.pop(0)
        pages = cached['pages']
        report.update(source='cache', cache_saved_at=cached['saved_at'],
            live_error=f'{type(failure).__name__}: {failure}',
            snapshot_attempts=getattr(failure, 'snapshot_attempts', 1),
            snapshot_retry_reasons=getattr(failure, 'snapshot_retry_reasons', []),
            freshness='last_successful_snapshot')
        if on_retry:
            name = '魔法' if rarity == 'magic' else '稀有'
            on_retry(f"碑牌{name}在线行情不可用，使用同赛季本地缓存（保存于 {cached['saved_at']}）：{failure}")
    prices, retained = _merge_affix_history(prices, report, pages, history if allow_stale else [])
    if report['native_only'] and any(not q.native_unit for group in prices.values() for q in group):
        fallback_meta = next((meta for _, _, meta, _ in history if meta['rates']), {})
        report.update(rates=fallback_meta.get('rates', {}),
                      rates_exact=fallback_meta.get('rates_exact', {}),
                      native_only=False, exchange_rates_stale=True)
    if not prices and failure:
        raise ValueError(f'{failure}; cached tablet snapshot contains no usable prices') from failure
    if cache_error:
        report['cache_read_error'] = str(cache_error)
    if listing_gaps is not None and allow_stale:
        expected = dict(server=server, category='tablet', league=league, rarity=rarity)
        for key, (page, row) in _page_rows(pages).items():
            # Only actual, scoped "no listings" results can request older
            # data. Never reinterpret an invalid quote as a missing one.
            if (row.get('status') == 'no_listings' and type(row.get('sample_count')) is int and row['sample_count'] == 0
                    and not row.get('prices') and row.get('converted') is None
                    and row.get('tablet') in TABLET_SLUGS and row.get('generation') in ('prefix', 'suffix')
                    and all(isinstance(row.get(k), str) and row[k] for k in ('text_en', 'name_en'))
                    and isinstance(key, str) and re.fullmatch('[a-f0-9]{20}', key)
                    and all(row.get(k) == v for k, v in expected.items())
                    and (page.get('snapshot') or {}).get('id')):
                listing_gaps.setdefault(key, {})[rarity] = row
    if cache_path and prices and not failure:
        _write_market_cache(cache_path, {'schema':1, 'identity':identity,
            'saved_at':datetime.now(timezone.utc).isoformat(), 'pages':pages,
            'request_view':request_view, 'retained':retained, 'complete_checked':checked}, report)
    return prices, report


class _RetainedPage:
    def __init__(self, group):
        self.group = group

    def get_json(self, url):
        if self.group.get('offset') != 0 or self.group.get('total') != len(self.group['data']):
            raise ValueError('invalid retained market rows')
        return self.group


def _fetch_tablet_with_retry(client, api_base, league, rarity, allow_stale,
                            allow_stale_snapshot, snapshot_retries, on_retry, server="international"):
    # HTTP failures already have a deadline and retries in the transport client.
    # Restart pagination only for transient snapshot failures, never mix pages.
    reasons = []
    for attempt in range(max(0, min(2, snapshot_retries)) + 1):
        try:
            prices, report = _fetch_tablet_affix_snapshot(
                client, api_base, league, rarity, allow_stale, allow_stale_snapshot, server)
            if not prices and snapshot_retries and report.get('native_only') and not allow_stale:
                raise ValueError('国服碑牌尚无同币种有效样本，等待更多挂牌或本季汇率')
            if not prices and snapshot_retries:
                raise TabletSnapshotError('tablet snapshot contains no usable prices')
            report.update(snapshot_attempts=attempt + 1, snapshot_retry_reasons=reasons)
            return prices, report
        except TabletSnapshotError as exc:
            reasons.append(str(exc))
            exc.snapshot_attempts = attempt + 1
            exc.snapshot_retry_reasons = list(reasons)
            if attempt >= max(0, min(2, snapshot_retries)):
                raise
            if on_retry:
                name = '魔法' if rarity == 'magic' else '稀有'
                on_retry(f'碑牌{name}快照暂不可用，{attempt + 1} 秒后从第一页重试（第 {attempt + 2} 次）：{exc}')
            time.sleep(attempt + 1)


def _market_quote(row, value, statistic, unit, low_sample, scope):
    text = str(row['text_en'])
    numbers = re.findall(r'\((\d+)-(\d+)\)|(\b\d+\b)', text)
    bounds = [(int(a or c), int(b or c)) for a, b, c in numbers]
    # More numbers can be literal caps, not additional stats. The game
    # template resolves them before pricing; never discard the quote.
    ranges = [(int(a), int(b)) for a, b, c in numbers if a]
    low, high = ranges[0] if len(ranges) == 1 else bounds[0] if len(bounds) == 1 else (None, None)
    return Quote(text, value, low, high, identifier=row['id'], name=str(row.get('name_en') or ''),
                 generation=str(row.get('generation') or ''), query_scope=scope,
                 price_statistic=statistic, native_unit=unit, low_sample=low_sample,
                 listed_at=_sample_time(row) if statistic == 'single_listing' else None,
                 sample_currencies=tuple((currency, sample['count'])
                    for currency, sample in (row.get('prices') or {}).items()
                    if isinstance(sample, dict) and type(sample.get('count')) is int and sample['count'] > 0))


def _history_listing(point):
    """A complete round's original currency sample, never today's conversion."""
    if not isinstance(point, dict) or point.get('status') not in ('ok', 'insufficient_sample'):
        return None
    sample = point.get('prices')
    stamp = _sample_time({'searched_at': point.get('captured_at')})
    if (not stamp or stamp > datetime.now(timezone.utc) or not isinstance(sample, dict)
            or not isinstance(point.get('snapshot_id'), str) or not point['snapshot_id']):
        return None
    count = sample.get('count')
    if type(count) is not int or not 1 <= count <= 100:
        return None
    lo, hi = decimal(sample.get('min')), decimal(sample.get('max'))
    mid = decimal(sample.get('median', sample.get('low_sample_median', lo if count == 1 else 0)))
    if (not 0 < lo <= mid <= hi or count == 1 and lo != hi
            or lo.adjusted() < -12 or hi.adjusted() > 12
            or count == 2 and abs(lo + hi - 2 * mid) > Decimal('1e-8') * hi
            or any(decimal(sample[k]) != mid for k in ('median', 'low_sample_median') if k in sample)):
        return None
    return stamp, count, mid


def _fill_listing_gaps(client, api_base, server, league, cache_dir, gaps, groups, reports):
    """Look up only genuinely blank modifiers, after both rarity caches."""
    present = {(slug, q.generation, q.name) for book in groups.values()
               for slug, quotes in book.items() for q in quotes}
    priced = {q.identifier for book in groups.values() for quotes in book.values() for q in quotes}
    requests = []
    audit = {}
    scope = dict(server=server, category='tablet', league=league)
    for key, sides in gaps.items():
        if key in priced or set(sides) != set(groups):
            continue
        identities = {_affix_identity(row, rarity, server, league) for rarity, row in sides.items()}
        if len(identities) != 1:
            continue
        identity = identities.pop()
        if not identity[-1] or identity[:3] in present:
            continue
        for rarity, row in sides.items():
            meta = reports[rarity]
            for unit in ('chaos', 'divine', 'exalted'):
                params = dict(scope, rarity=rarity, currency=unit)
                url = (api_base.rstrip('/') + '/api/v1/prices/' + key + '/history?'
                       + urllib.parse.urlencode(dict(params, limit=120)))
                requests.append((url, dict(params, id=key), row, identity, meta))
    if not requests:
        return audit

    # Cache positive and empty reads per publication. Avoid querying every
    # missing row of an empty season or retrying when the market is offline.
    deadline = time.monotonic() + 10
    budget_remaining = 24
    budget_lock = threading.Lock()

    def take_budget():
        nonlocal budget_remaining
        with budget_lock:
            if budget_remaining <= 0:
                return False
            budget_remaining -= 1
            return True

    def read(task):
        url, expected, row, identity, meta = task
        fingerprint = hashlib.sha256(json.dumps([url, identity]).encode()).hexdigest()
        path = Path(cache_dir) / ('history-' + fingerprint + '.json') if cache_dir else None
        point = checked = None
        if path and path.exists():
            try:
                saved = json.loads(path.read_text(encoding='utf-8'))
                if saved.get('url') == url and saved.get('identity') == list(identity) and saved.get('scope') == expected:
                    if saved.get('point') is None or _history_listing(saved['point']):
                        point, checked = saved['point'], saved['checked']
            except (OSError, ValueError, KeyError, TypeError, AttributeError, ArithmeticError):
                pass
        if (meta['source'] != 'cache' and checked != meta['snapshot']
                and time.monotonic() < deadline and take_budget()):
            try:
                payload = _market_json(client, url, deadline, retry=False)
                if (all(payload.get(k) == v for k, v in expected.items())
                        and isinstance(payload.get('data'), list) and len(payload['data']) <= 120):
                    candidates = [p for p in [point, *payload['data']] if _history_listing(p)]
                    point = max(candidates, key=_history_listing, default=None)
                    if path:
                        _write_market_cache(path, dict(url=url, scope=expected, identity=identity,
                                            checked=meta['snapshot'], point=point), meta)
            except (OSError, ValueError, RuntimeError, KeyError, TypeError, AttributeError, ArithmeticError):
                pass  # A failed history read cannot invalidate a live book.
        if point:
            return _history_listing(point), expected, row, identity, point
        return None

    with ThreadPoolExecutor(max_workers=3) as pool:
        best = {}
        for candidate in pool.map(read, requests):
            if candidate:
                key = candidate[1]['id']
                # Do not rank amounts denominated in different currencies.
                if key not in best or candidate[0][:2] > best[key][0][:2]:
                    best[key] = candidate
    for key, ((stamp, count, amount), expected, row, identity, point) in best.items():
        rarity, unit = expected['rarity'], expected['currency']
        quote = _market_quote(row, amount, 'history_listing' if count == 1 else 'history_median',
                              unit, True, identity[-1])
        groups[rarity].setdefault(row['tablet'], []).append(
            replace(quote, historical=True, listed_at=stamp, sample_currencies=((unit, count),)))
        audit[key] = dict(rarity=rarity, currency=unit, amount=str(amount), count=count,
                          sample_at=stamp.isoformat(), snapshot=point['snapshot_id'])
    return audit


def _fetch_tablet_affix_snapshot(client, api_base, league, rarity, allow_stale,
                               allow_stale_snapshot, server="international", view="live"):
    if not league:
        raise ValueError("tablet league is required")
    if rarity not in {"magic", "rare"}:
        raise ValueError("tablet rarity must be magic or rare")
    result = {}; offset = 0; snapshot = None; total = None; seen = set(); pages = 0; rates = {}; exact_rates = {}
    revision = first_view = None
    while True:
        params = dict(
            server=server, category="tablet", rarity=rarity,
            league=league, display_currency="exalted", sort="name",
            limit=200, offset=offset,
        )
        if view not in ('live', 'complete'):
            raise ValueError('invalid tablet view')
        params['view'] = view
        query = urllib.parse.urlencode(params)
        payload = client.get_json(api_base.rstrip('/') + '/api/v1/prices?' + query)
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            raise TabletSnapshotError("invalid tablet prices response")
        state = payload.get("snapshot") or {}
        exchange = payload.get("exchange_rates") or {}
        partial = payload.get('partial_snapshot') or {}
        # Older international complete snapshots do not carry live metadata.
        live = payload.get('view') == 'live'
        native = False
        if pages and payload.get('view') != first_view:
            raise TabletSnapshotError('tablet view changed during pagination')
        first_view = payload.get('view')
        scoped = live or server == 'cn' or partial or view == 'complete' or first_view is not None
        if scoped:
            if first_view != view or view == 'complete' and (not state or partial):
                raise ValueError('tablet response view does not match selection')
            expected = dict(server=server, category='tablet', rarity=rarity, league=league)
            for section in (payload, payload.get('scope') or {}, state, partial, state.get('config') or {}):
                if section and any(k in section and section[k] != v for k, v in expected.items()):
                    raise ValueError('tablet API market does not match selection')
            # At season start a market may only have a collection in progress. Recognize
            # only the explicit empty first page, never a missing later page.
            if (offset == 0 and payload.get('view') == 'live' and payload.get('offset') == 0
                    and payload.get('total') == 0 and not payload['data']
                    and all(key in payload for key in ('snapshot', 'partial_snapshot', 'exchange_rates'))
                    and payload['snapshot'] is None and (payload['exchange_rates'] is None or
                         exchange.get('server') == server and exchange.get('league') == league)
                    and all(section.get(k) == v for section in (payload, payload.get('scope') or {})
                            for k, v in expected.items())
                    and (payload['partial_snapshot'] is None or
                         (partial.get('state') in ('collecting', 'auth_required')
                          and all(partial.get(k) == v for k, v in expected.items())))):
                layer = '魔法碑牌词缀' if rarity == 'magic' else '稀有碑牌词缀'
                raise TabletSnapshotPending(layer, partial, server)
            if any(section.get(k) != v for section in (payload, payload.get('scope') or {})
                               for k, v in expected.items()):
                raise ValueError('tablet live market does not match selection')
            if state and state.get('server', (state.get('config') or {}).get('server')) != server:
                raise ValueError('tablet snapshot market does not match selection')
            # During the first collection CN may publish samples before FX exists.
            # Only explicitly identified, validated live rows can use native units.
            native = server == 'cn' and 'exchange_rates' in payload and payload['exchange_rates'] is None
            if native:
                if not state and not (partial.get('state') == 'collecting' and
                                      type(partial.get('validated')) is int and
                                      partial['validated'] == payload.get('total')):
                    raise ValueError('国服碑牌词缀缺少本赛季汇率，暂不标价')
            elif exchange.get('server') != server or not exchange.get('id'):
                raise ValueError('tablet exchange market or revision is missing')
            if partial and (not partial.get('id') or type(partial.get('revision')) is not int
                            or any(partial.get(k) != v for k, v in expected.items())):
                raise ValueError('invalid tablet live revision or market')
            live_revision = (state.get('id'), partial.get('id'), partial.get('revision'), exchange.get('id'), native)
            if revision is not None and revision != live_revision:
                raise TabletSnapshotError('tablet live revision changed during pagination')
            revision = live_revision
            if not state and partial:
                # The API exposes only validated rows in the live view. A full
                # collection can be incomplete because unrelated modifiers failed.
                raw_stamp = str(partial.get('last_batch_at') or partial.get('updated_at') or '').strip()
                if raw_stamp.endswith(('Z', 'z')):
                    raw_stamp = raw_stamp[:-1] + '+00:00'
                stamp = datetime.fromisoformat(raw_stamp)
                if stamp.tzinfo is None:
                    stamp = stamp.replace(tzinfo=timezone.utc)
                age = (datetime.now(timezone.utc) - stamp).total_seconds()
                state = {**partial, 'stale': not 0 <= age <= 14400,
                         'config': {'rarity': rarity, 'server': server},
                         'published_at': partial.get('updated_at')}
        if (state.get("league") != league or not native and exchange.get("league") != league):
            raise ValueError("tablet API league does not match selection")
        config = state.get("config") or {}
        if payload.get("rarity") is None and config.get("rarity") is None:
            raise ValueError("tablet API response does not identify its rarity")
        if (payload.get("server") is not None and payload.get("server") != server
                or payload.get("category") is not None and payload.get("category") != "tablet"
                or payload.get("rarity") is not None and payload.get("rarity") != rarity
                or config.get("rarity") is not None and config.get("rarity") != rarity):
            raise ValueError("tablet API snapshot rarity does not match selection")
        snapshot_usable = (state.get("stale") is False
                           or (allow_stale_snapshot or allow_stale) and state.get("stale") is True)
        exchange_usable = (exchange.get("stale") is False
                           or allow_stale and exchange.get("stale") is True)
        if not snapshot_usable or not native and not exchange_usable:
            raise TabletSnapshotError("tablet API snapshot or exchange rates are stale")
        if not state.get("id") or snapshot and state["id"] != snapshot:
            raise TabletSnapshotError("tablet snapshot changed during pagination")
        if total is not None and payload.get("total") != total:
            raise TabletSnapshotError("tablet pagination total changed")
        snapshot = state["id"]; total = int(payload.get("total", 0)); pages += 1
        if total <= 0 or total > 12000 or int(payload.get("offset", -1)) != offset:
            raise TabletSnapshotError("invalid tablet pagination")
        raw_rates = {k: decimal(v) for k, v in exchange.get("values", {}).items()}
        current_rates = dict(raw_rates)
        current_exact = {k: Fraction(v) for k, v in raw_rates.items() if v > 0}
        if exchange.get('primary', 'divine') != 'divine':
            divine = raw_rates.get('divine', Decimal(0))
            if divine <= 0:
                raise ValueError('tablet Divine exchange rate is missing')
            divine_frac = Fraction(divine)
            current_rates = {k: v / divine for k, v in raw_rates.items()}
            current_exact = {k: Fraction(v) / divine_frac for k, v in raw_rates.items() if v > 0}
        if not native:
            current_rates["divine"] = Decimal(1)
            current_exact["divine"] = Fraction(1)
            if current_rates.get("exalted", 0) <= 0:
                raise ValueError("tablet Exalted exchange rate is missing")
        if rates and rates != current_rates:
            raise TabletSnapshotError("tablet exchange rates changed during pagination")
        rates = current_rates
        exact_rates = current_exact
        for row in payload["data"]:
            if any(row.get(k) is not None and row[k] != v for k, v in
                   (('server',server), ('category','tablet'), ('rarity',rarity), ('league',league))):
                raise ValueError('tablet row market does not match the requested rarity')
            if scoped and any(row.get(k) != v for k, v in expected.items()):
                raise ValueError('tablet row does not identify the live market')
            if (row.get('converted') or {}).get('rate_id') not in (None, exchange.get('id')):
                raise TabletSnapshotError('tablet row uses a different exchange rate revision')
            identifier = row.get("id")
            if not identifier or identifier in seen:
                raise TabletSnapshotError("tablet pagination contains missing or duplicate IDs")
            seen.add(identifier)
            slug = row.get("tablet")
            if slug not in TABLET_SLUGS or type(row.get('sample_count')) is not int or row['sample_count'] <= 0:
                continue
            insufficient = scoped and row.get('status') == 'insufficient_sample'
            if not insufficient and row.get("status") != "ok":
                continue
            low_sample = insufficient
            text = str(row.get("text_en") or "")
            unit = ''
            stale_no_converted = (not native and allow_stale and exchange.get('stale') is True
                                  and row.get('converted') is None)
            single_listing = insufficient and row['sample_count'] == 1
            used_partial = False
            if native or single_listing:
                native_price = _single_listing(row, rates) if single_listing else _native_tablet_sample(row)
                if not native_price:
                    continue
                unit, value, statistic = native_price
            elif stale_no_converted:
                recovered = _stale_sample_median(row, exact_rates)
                if recovered:
                    value, statistic = recovered
                elif insufficient:
                    partial_quote = _partial_converted_quote(row, exact_rates)
                    if not partial_quote:
                        continue
                    value, statistic, _ = partial_quote
                    used_partial = True
                else:
                    bounded = _bounded_sample_median(row, exact_rates)
                    if bounded:
                        value, statistic = bounded
                    else:
                        partial_quote = _partial_converted_quote(row, exact_rates)
                        if partial_quote:
                            value, statistic, partial_low = partial_quote
                            low_sample = low_sample or partial_low
                            used_partial = True
                        else:
                            value, statistic = _tablet_price_details(row, exact_rates)
            else:
                value, statistic = _tablet_price_details(row, exact_rates)
                if value <= 0:
                    partial_quote = _partial_converted_quote(row, exact_rates)
                    if partial_quote:
                        value, statistic, partial_low = partial_quote
                        low_sample = low_sample or partial_low
                        used_partial = True
            if insufficient:
                converted = row.get('converted') or {}
                if (statistic == 'min'
                        or type(row.get('sample_target')) is not int
                        or row['sample_count'] >= row['sample_target']):
                    continue
                if not unit and not stale_no_converted and not used_partial and (
                        converted.get('count') != row['sample_count']
                        or converted.get('currency') != 'exalted'
                        or decimal(converted.get(statistic)) != value):
                    continue
            if not text or value <= 0:
                continue
            scope = trade_query_scope(row.get('trade_url'), rarity, server, league)
            quote = _market_quote(row, value, statistic, unit, low_sample, scope)
            if not unit and exact_rates:
                snapped = _snap_converted_divine_exact(row, value, exact_rates)
                if snapped is not None:
                    quote = replace(quote, divine_value_exact=snapped)
            result.setdefault(slug, []).append(quote)
        size = len(payload["data"]); offset += size
        if offset == total:
            break
        if not size or offset > total or pages >= 60:
            raise TabletSnapshotError("incomplete tablet snapshot")
    return result, {"server": server, "view": 'live' if live else 'complete',
                    "native_only": native, "low_samples": sum(q.low_sample for group in result.values() for q in group),
                    "partial_snapshot": partial, "league": league, "rarity": rarity, "snapshot": snapshot, "pages": pages, "total": total,
                    "rows": sum(map(len, result.values())), "rates": {k: str(v) for k, v in rates.items()},
                    "rates_exact": {k: f"{v.numerator}/{v.denominator}" for k, v in exact_rates.items()},
                    "query_config": state.get("config", {}),
                    "published_at": state.get("published_at"),
                    "oldest_sample_at": state.get("oldest_sample_at"),
                    "snapshot_stale": state.get("stale"),
                    "exchange_rates_stale": exchange.get("stale"),
                    "exchange_rates_updated_at": exchange.get("source_updated_at") or exchange.get("fetched_at"),
                    "allow_stale_snapshot": bool(allow_stale_snapshot),
                    "allow_stale": bool(allow_stale), "price_statistic":"median_then_minimum",
                    "minimum_price_fallback":True,
                    "minimum_price_ids":[q.identifier for quotes in result.values() for q in quotes if q.price_statistic == 'min']}


def _ninja_tablet_market(client, league, api_url, kind, parse, display_rates, cache_dir):
    if not league:
        raise ValueError('poe.ninja tablet league is required')
    url = api_url + '?' + urllib.parse.urlencode(dict(league=league, type=kind))
    path = Path(cache_dir) / ('ninja-' + hashlib.sha256(url.encode()).hexdigest() + '.json') if cache_dir else None
    saved = None
    if path and path.exists():
        try:
            previous = json.loads(path.read_text(encoding='utf-8'))
            if previous.get('url') == url and previous.get('saved_at'):
                parse(previous['payload'], league, url, display_rates)
                saved = previous
        except (ValueError, TypeError, KeyError, AttributeError, ArithmeticError, OSError):
            pass
    try:
        deadline = time.monotonic() + 12 if saved else None
        if kind == 'UniqueTablets' and hasattr(client, 'get_json_once'):
            payload = client.get_json_once(url, deadline=deadline)
        else:
            payload = _market_json(client, url, deadline)
        report = parse(payload, league, url, display_rates)
    except Exception as exc:
        if saved is None:
            raise
        report = parse(saved['payload'], league, url, display_rates)
        report.update(source='cache', cache_saved_at=saved['saved_at'], live_error=str(exc),
                      cache_rows=report.get('usable_lines', len(report.get('unique_prices', {}))))
        return report
    if path is None:
        return report
    # Keep only usable original Divine observations. Reformat all variants
    # under the current market rates before choosing a base reference.
    def valid_lines(data):
        result = {}
        for row in data['lines']:
            if decimal(row.get('listingCount')) <= 0 or decimal(row.get('primaryValue')) <= 0:
                continue
            if kind == 'UniqueTablets':
                name = row.get('name')
                if not isinstance(name, str) or not name.strip():
                    continue
                key = name.casefold()
            else:
                slug = str(row.get('baseType') or row.get('name') or '').replace(' ', '_')
                if (slug not in TABLET_SLUGS or row.get('variant') not in {'Normal','Magic','Rare'}
                        or row.get('corrupted') is not False):
                    continue
                key = slug + ':' + row['variant']
            if key not in result or decimal(row['primaryValue']) < decimal(result[key]['primaryValue']):
                result[key] = row
        return result
    rows = valid_lines(payload)
    now = datetime.now(timezone.utc).isoformat()
    sampled = {key: now for key in rows}
    carried = {}
    if saved:
        for key, row in valid_lines(saved['payload']).items():
            if key not in rows:
                carried[key] = (saved.get('sampled') or {}).get(key, saved['saved_at'])
                rows[key] = row
    merged = dict(core=payload['core'], lines=list(rows.values()))
    if carried:
        report = parse(merged, league, url, display_rates)
    report.update(source='live', cache_rows=len(carried), retained_at=carried)
    _write_market_cache(path, dict(url=url, saved_at=now, payload=merged, sampled={**sampled, **carried}), report)
    return report


def fetch_poe_ninja_precursor_tablets(client, league, api_url=NINJA_URL, display_rates=None, cache_dir=None):
    return _ninja_tablet_market(client, league, api_url, 'PrecursorTablets', _parse_precursors, display_rates, cache_dir)


def _parse_precursors(payload, league, url, display_rates):
    if not isinstance(payload, dict) or not isinstance(payload.get("lines"), list):
        raise ValueError("invalid poe.ninja PrecursorTablets response")
    core = payload.get("core") or {}; ratio = decimal((core.get("rates") or {}).get("exalted"))
    if core.get("primary") != "divine" or ratio <= 0:
        raise ValueError("invalid poe.ninja tablet currency unit")
    # Source primaryValue is Divine. Share the operation's display rates while
    # retaining the source's original value for selection and audit.
    rates = {key: Fraction(value) / Fraction(display_rates['divine'])
             for key, value in display_rates.items() if value > 0} if display_rates else {
        'divine': Fraction(1), 'exalted': 1 / Fraction(ratio)}
    if not display_rates and decimal((core.get('rates') or {}).get('chaos')) > 0:
        rates['chaos'] = 1 / Fraction(decimal(core['rates']['chaos']))
    prices = {}; values = {}
    for row in payload["lines"]:
        slug = str(row.get("baseType") or row.get("name") or "").replace(' ', '_')
        variant = row.get("variant")
        if slug not in TABLET_SLUGS or variant not in {"Normal", "Magic", "Rare"} or row.get("corrupted") is not False:
            continue
        if decimal(row.get("listingCount")) <= 0 or decimal(row.get("primaryValue")) <= 0:
            continue
        price = format_value(decimal(row['primaryValue']), rates)
        if variant in prices.setdefault(slug, {}) and prices[slug][variant] != price:
            raise ValueError("ambiguous poe.ninja tablet variant")
        prices[slug][variant] = price
        values.setdefault(slug, {})[variant] = decimal(row['primaryValue'])
    if not prices:
        raise ValueError("no usable poe.ninja tablet prices")
    base_prices = {}
    for slug, variants in values.items():
        variant = 'Normal' if 'Normal' in variants else min(variants, key=lambda v:(variants[v], v))
        base_prices[slug] = {'price':prices[slug][variant], 'variant':variant,
                             'selection':'normal' if variant == 'Normal' else 'lowest_available'}
    return {"status": "ok", "server": "international", "league": league, "url": url, "lines": len(payload["lines"]),
            "usable_lines": sum(map(len, prices.values())), "divine_exalted": str(ratio), "prices": prices,
            "values_divine": {slug: {variant: str(value) for variant, value in variants.items()}
                              for slug, variants in values.items()},
            "base_prices":base_prices}


def fetch_poe_ninja_unique_tablets(client, league, api_url=NINJA_URL, display_rates=None, cache_dir=None):
    return _ninja_tablet_market(client, league, api_url, 'UniqueTablets', _parse_uniques, display_rates, cache_dir)


def _parse_uniques(payload, league, url, display_rates):
    core = payload.get('core') or {}
    ratio = decimal((core.get('rates') or {}).get('exalted'))
    if core.get('primary') != 'divine' or ratio <= 0 or not isinstance(payload.get('lines'), list):
        raise ValueError('invalid poe.ninja UniqueTablets response')
    rates = {key: Fraction(value) / Fraction(display_rates['divine'])
             for key, value in display_rates.items() if value > 0} if display_rates else {
        'divine': Fraction(1), 'exalted': 1 / Fraction(ratio)}
    if not display_rates and decimal((core.get('rates') or {}).get('chaos')) > 0:
        rates['chaos'] = 1 / Fraction(decimal(core['rates']['chaos']))
    catalog = {}; prices = {}
    for row in payload['lines']:
        name = row.get('name')
        if not isinstance(name, str) or not name.strip():
            continue
        key = name.casefold()
        catalog[key] = name.replace(' ', '_')
        value = decimal(row.get('primaryValue'))
        if value <= 0 or decimal(row.get('listingCount')) <= 0:
            continue
        # Several variants share one Words row: retain the lowest valid reference.
        if key in prices and decimal(prices[key]['amount']) <= value:
            continue
        prices[key] = {'id': catalog[key], 'name_en': name, 'amount': str(value),
                       'currency': 'divine', 'price': format_value(value, rates),
                       'trade_url': url, 'league': league}
    if not prices:
        raise ValueError('no usable poe.ninja unique tablet prices')
    return {'status': 'ok', 'server': 'international', 'league': league, 'url': url,
            'unique_catalog': catalog, 'unique_prices': prices}


def decode_resource(raw: bytes):
    if raw.startswith(b'\xff\xfe'):
        return raw[2:].decode('utf-16-le'), 'utf-16-le', b'\xff\xfe'
    if raw.startswith(b'\xef\xbb\xbf'):
        return raw[3:].decode('utf-8'), 'utf-8', b'\xef\xbb\xbf'
    return raw.decode('utf-8'), 'utf-8', b''


def condition_bounds(condition):
    parts = condition.strip().split('|')
    if len(parts) == 1:
        return (None, None) if parts[0] == '#' else (int(parts[0]), int(parts[0]))
    if len(parts) == 2:
        return tuple(None if value == '#' else int(value) for value in parts)
    raise ValueError("unsupported CSD condition")


def clean_chinese_markup(text):
    """Drop unpaired closing link brackets, retaining every balanced game link."""
    output = []
    language = ''
    for line in text.splitlines(keepends=True):
        if line.startswith('description'):
            language = ''
        lang = LANG.match(line)
        if lang:
            language = lang[1]
        record = LINE.match(line)
        if language in CHINESE and record:
            content = []
            depth = 0
            for char in record[3]:
                if char == '[':
                    depth += 1
                elif char == ']':
                    if depth == 0:
                        continue
                    depth -= 1
                content.append(char)
            line = f'{record[1]}{record[2]} "{"".join(content)}"{record[4]}{record[5]}'
        output.append(line)
    return ''.join(output)


def price_tablet_names(data, base_prices, color_thresholds=None):
    """Reuse unique markup for each base's explicitly selected market quote."""
    rows = []
    priced = []
    entries = scan_base_item_names(data)
    for entry in entries:
        for base, kind in TYPES.items():
            if entry.metadata_path != f'Metadata/Items/TowerAugment/{base}Augment':
                continue
            selected = base_prices.get(kind + '_Tablet', {})
            price = selected.get('price', '')
            name = strip_existing_price(entry.name)
            if price and color_thresholds:
                price = format_colored_price(price, color_thresholds)
            rows.append({'metadata_path':entry.metadata_path,
                         'new_name':format_unique_price_name(name, price, 'markup') if price else name})
            if price:
                priced.append({'tablet':kind + '_Tablet', **selected})
    replacements, warnings = build_replacements(entries, rows, '=', False, 'append', False)
    if warnings:
        raise ValueError('tablet base name mapping failed: ' + '; '.join(warnings))
    return apply_replacements_append(data, replacements), priced


TABLET_AFFIX_PRICE_RE = re.compile(
    r'^\s*(<1|[0-9]+(?:\.[0-9]+)?)(?:~([0-9]+(?:\.[0-9]+)?))?([CDE])\s*$'
)


def _parse_tablet_affix_price(price: str) -> tuple[Decimal, str] | None:
    match = TABLET_AFFIX_PRICE_RE.fullmatch(price.strip())
    if not match:
        return None
    lo_text, hi_text, unit = match.groups()
    try:
        lo = Decimal('0.5') if lo_text == '<1' else Decimal(lo_text)
        hi = Decimal(hi_text) if hi_text else lo
    except (InvalidOperation, ValueError):
        return None
    if lo <= 0 or hi <= 0:
        return None
    value = (
        Decimal(f'{math.sqrt(float(lo) * float(hi)):.6f}').normalize()
        if hi != lo else lo
    )
    return value, unit


def compute_tablet_affix_color_thresholds(
    quotes_by_slug, display_rates=None, ratio=Decimal(0)
) -> PriceColorThresholds:
    """Compute dynamic tablet affix color tiers from all tablet quotes and live rates."""
    rates = display_rates or {}
    de = _parse_decimal_rate(rates.get('divine')) or _parse_decimal_rate(ratio)
    ce = _parse_decimal_rate(rates.get('chaos'))
    dc = (de / ce) if (de > 0 and ce > 0 and de > ce) else Decimal('0')

    d_values: list[float] = []
    c_values: list[float] = []
    for modifiers in (quotes_by_slug or {}).values():
        for quote in modifiers:
            label = quote.label or (format_price(quote.price, ratio) if ratio > 0 else '')
            parsed = _parse_tablet_affix_price(label)
            if parsed is None:
                continue
            val, unit = parsed
            if unit == 'D':
                d_values.append(float(val))
            elif unit == 'C':
                c_values.append(float(val))

    used_market = False
    used_rates = False

    if len(d_values) >= 8:
        t0_divine = max(_log_percentile(d_values, 0.85), Decimal('3'))
        used_market = True
    elif len(d_values) >= 2:
        median_d = _log_percentile(d_values, 0.50)
        t0_divine = max(Decimal('3'), (median_d * Decimal('1.5')).quantize(Decimal('0.01')).normalize())
        used_market = True
    elif de > 0:
        rate_t0 = min(25.0, max(3.0, math.sqrt(float(de)) * 0.8))
        t0_divine = Decimal(f'{rate_t0:.2f}').normalize()
        used_rates = True
    else:
        t0_divine = Decimal('3')

    if dc > Decimal('1'):
        dc_float = float(dc)
        geo_c = Decimal(f'{math.sqrt(dc_float):.4f}').normalize()
        cap_c = Decimal(f'{dc_float * 0.85:.4f}').normalize()
        rate_c = max(geo_c, Decimal(f'{dc_float * 0.25:.4f}').normalize())
        if len(c_values) >= 8:
            high_c_chaos = min(cap_c, max(_log_percentile(c_values, 0.80), geo_c))
            used_market = True
            used_rates = True
        else:
            high_c_chaos = min(cap_c, rate_c)
            used_rates = True
    else:
        if len(c_values) >= 8:
            high_c_chaos = max(_log_percentile(c_values, 0.80), Decimal('2'))
            used_market = True
        else:
            high_c_chaos = Decimal('10')

    if used_market and used_rates:
        source = 'dynamic-tablet-market+rates'
    elif used_market:
        source = 'dynamic-tablet-market'
    elif used_rates:
        source = 'dynamic-tablet-rates'
    else:
        source = 'default'

    return PriceColorThresholds(
        t0_divine=t0_divine,
        high_c_chaos=high_c_chaos,
        divine_exalted=de,
        chaos_exalted=ce,
        source=source,
    )


def format_colored_tablet_affix_price(
    price: str, thresholds: PriceColorThresholds | None = None
) -> str:
    """Keep the original range and low-sample marker, escaping CSD braces."""
    clean = price.strip()
    parsed = _parse_tablet_affix_price(clean.removesuffix('*'))
    if parsed is None:
        return clean
    value, unit = parsed
    active = thresholds or PriceColorThresholds(t0_divine=Decimal('3'), high_c_chaos=Decimal('10'))
    return style_price(clean, unit, value, active, csd=True)


def format_tablet_affix_price(text, price, stat, color_thresholds=None):
    """Wrap only tablet affixes in a price link, preserving localization styles."""
    # Flatten existing game links before wrapping: nested links are not valid
    # and price checkers must recover the original visible modifier in one pass.
    text = re.sub(r'\[([^\[\]|]+)(?:\|([^\[\]|]+))?\]',
                  lambda match: match[2] or match[1], text)
    # The official unstable-breach translation has a stray closing bracket.
    text = text.replace(']', '')
    if stat == 'map_unstable_breach_enrage_x_additional_rare_monsters':
        text = text.replace('地圖內的不穩定裂痕會在穩定後生成', '不穩定裂痕在穩定後會生成')
    if any(char in text for char in '[|') or any(char in price for char in '[]|"\r\n'):
        raise ValueError(f'unsupported tablet price link for {stat}')
    rendered_price = (
        format_colored_tablet_affix_price(price, color_thresholds)
        if color_thresholds is not None else price
    )
    return f'[{rendered_price}|{text}]'


def price_block(block, quotes, ratio, color_thresholds=None):
    lines = block.splitlines(keepends=True)
    if len(lines) < 3 or not re.match(r'^\s*1\s+\S+\s*$', lines[1]):
        return block, set(), 0
    stat = lines[1].split()[1]
    quotes = [q for q in quotes if not q.stat or q.stat == stat]
    if not quotes:
        return block, set(), 0
    # Keep the name from the match that opened each section.
    sections = [[]]
    section_names = ['']
    for line in lines:
        match = LANG.match(line)
        if match:
            section_names.append(match[1])
            sections.append([])
        sections[-1].append(line)
    # Some current game blocks ship only one Chinese translation. Use that
    # official text for the missing Chinese locale instead of losing the price.
    languages = dict(zip(section_names[1:], sections[1:]))
    for language in sorted(CHINESE - languages.keys()):
        fallback = next((languages[name][1:] for name in sorted(CHINESE) if name in languages), None)
        if fallback is not None:
            newline = '\r\n' if '\r\n' in block else '\n'
            if sections and sections[-1] and not sections[-1][-1].endswith(('\n', '\r')):
                sections[-1][-1] += newline
            section_names.append(language)
            sections.append([f'\tlang "{language}"{newline}', *fallback])
    english = [record for line in sections[0] if (record := LINE.match(line))]
    has_chinese_lang = any(name in CHINESE for name in section_names[1:])
    # CN V7.9 replaces the default section with Chinese and removes every lang
    # section. There is no English text to compare. Only quotes bound through
    # the current Mods/Stats/Tags tables may use raw stat ranges in this format.
    chinese_default = not has_chinese_lang and bool(english) and all(
        re.search(r'[\u3400-\u9fff]', _tablet_display_text(record[3])) for record in english)
    matches = {}
    matched_quote_keys = set()
    for i, record in enumerate(english):
        compatible = ([quote for quote in quotes if quote.stat == stat and quote.game_range is not None]
                      if chinese_default else
                      [matched for quote in quotes if (matched := quote_for_record(quote, record[3])) is not None])
        # Some game translations use identical increased text for both signs.
        # Prefer the non-negated branch when the same text exists on both.
        if not chinese_default and 'negate' in record[4] and any('negate' not in r[4] and _tablet_text_key(r[3]) == _tablet_text_key(record[3]) for r in english):
            compatible = []
        if compatible:
            matches[i] = compatible
            for q in compatible:
                matched_quote_keys.add(q.identifier or q.text)
    # Third-party highlight patches may add symbols, single-brace/custom tags,
    # or localized text to the English default section of notable affixes.
    # For quotes strictly bound via current Mods/Stats/Tags (with raw game_range),
    # fall back to deterministic top-to-bottom CSD range matching.
    range_fallback_quotes = (
        [] if chinese_default else
        [q for q in quotes
         if q.stat == stat and q.game_range is not None
         and (q.identifier or q.text) not in matched_quote_keys]
    )
    if not matches and not range_fallback_quotes:
        return block, set(), 0
    # If a third-party patch omitted Chinese lang sections on an English-default
    # block, POE2 falls back to the default section for Chinese locales.
    # Synthesize Chinese lang sections from the default section so English stays
    # untouched while Chinese locales still receive tablet affix prices.
    if not has_chinese_lang and not chinese_default and english and len(sections[0]) > 2:
        default_body = sections[0][2:]
        newline = '\r\n' if '\r\n' in block else '\n'
        for language in sorted(CHINESE):
            if sections and sections[-1] and not sections[-1][-1].endswith(('\n', '\r')):
                sections[-1][-1] += newline
            section_names.append(language)
            sections.append([f'\tlang "{language}"{newline}', *default_body])
    def _record_transform(tail):
        factor = 100 if 'divide_by_one_hundred 1' in tail else 1
        other = re.sub(r'\s*divide_by_one_hundred\s+1', '', tail).strip()
        other = re.sub(r'\bcanonical_line\b', '', other).strip()
        if 'negate 1' in other:
            factor *= -1
            other = other.replace('negate 1', '').strip()
        return factor, not other

    def _bounds_overlap(first, second):
        lo1, hi1 = first
        lo2, hi2 = second
        if hi1 is not None and lo2 is not None and hi1 < lo2:
            return False
        if hi2 is not None and lo1 is not None and hi2 < lo1:
            return False
        return True

    def _intersect_and_subtract(intervals, lower, upper):
        hit = []
        remaining = []
        for lo, hi in intervals:
            m_lo = lo if lower is None else max(lo, lower)
            m_hi = hi if upper is None else min(hi, upper)
            if m_lo > m_hi:
                remaining.append((lo, hi))
                continue
            hit.append((m_lo, m_hi))
            if lo < m_lo:
                remaining.append((lo, m_lo - 1))
            if m_hi < hi:
                remaining.append((m_hi + 1, hi))
        return hit, remaining

    english_meta = []
    for record in english:
        try:
            en_bounds = condition_bounds(record[2])
        except ValueError:
            en_bounds = None
        english_meta.append((en_bounds, *_record_transform(record[4])))

    used = set(); changes = 0
    for section_index, section in enumerate(sections):
        language = section_names[section_index]
        if not (chinese_default and section_index == 0) and language not in CHINESE:
            continue
        record_positions = [i for i, line in enumerate(section) if LINE.match(line)]
        aligned = len(record_positions) == len(english)
        fallback_by_branch = {}
        if range_fallback_quotes:
            remaining_by_quote = [
                (q, [tuple(sorted(q.game_range))]) for q in range_fallback_quotes
            ]
            for branch_idx, pos in enumerate(record_positions):
                rec = LINE.match(section[pos])
                try:
                    b_lo, b_hi = condition_bounds(rec[2])
                except ValueError:
                    continue
                _, b_ok = _record_transform(rec[4])
                next_remaining = []
                for q, intervals in remaining_by_quote:
                    if not intervals:
                        next_remaining.append((q, intervals))
                        continue
                    hit, rem = _intersect_and_subtract(intervals, b_lo, b_hi)
                    if hit and b_ok:
                        fallback_by_branch.setdefault(branch_idx, []).extend(
                            (lo, hi, q) for lo, hi in hit
                        )
                    next_remaining.append((q, rem))
                remaining_by_quote = next_remaining
        for branch in reversed(range(len(record_positions))):
            position = record_positions[branch]; record = LINE.match(section[position])
            try:
                lower, upper = condition_bounds(record[2])
            except ValueError:
                continue
            factor, transform_ok = _record_transform(record[4])
            if not transform_ok:
                continue  # unknown numeric transformation must not be guessed
            branch_quotes = []
            if matches:
                if aligned:
                    if branch in matches:
                        branch_quotes = matches[branch]
                else:
                    # Third-party highlight patches may split one English range into
                    # multiple styled Chinese sub-ranges. Pair deterministically by
                    # matching transform and overlapping condition bounds.
                    seen_quotes = set()
                    for en_index, en_quotes in matches.items():
                        en_bounds, en_factor, en_ok = english_meta[en_index]
                        if not en_ok or en_bounds is None or en_factor != factor:
                            continue
                        if not _bounds_overlap((lower, upper), en_bounds):
                            continue
                        for quote in en_quotes:
                            qkey = (quote.identifier, quote.text, quote.low, quote.high, quote.label, quote.price)
                            if qkey not in seen_quotes:
                                seen_quotes.add(qkey)
                                branch_quotes.append(quote)
            fallback_candidates = fallback_by_branch.get(branch, [])
            if not branch_quotes and not fallback_candidates:
                continue
            candidates = list(fallback_candidates)
            for quote in branch_quotes:
                if chinese_default:
                    low, high = sorted(quote.game_range)
                else:
                    low = quote.low * factor if quote.low is not None else lower
                    high = quote.high * factor if quote.high is not None else upper
                    if factor < 0 and low is not None and high is not None: low, high = high, low
                if lower is not None: low = max(low, lower) if low is not None else lower
                if upper is not None: high = min(high, upper) if high is not None else upper
                if low is not None and high is not None and low > high:
                    continue
                candidates.append((low, high, quote))
            # Conflicting quotes for the same Stat/value cannot be combined by
            # choosing a minimum: that would silently replace its median.
            def unique_quote(applicable):
                if len({q.label or str(q.price) for q in applicable}) != 1:
                    raise ValueError(f'ambiguous tablet prices for {stat}')
                return applicable[0]
            cuts = sorted({n for low, high, _ in candidates for n in (low, high + 1 if high is not None else None) if n is not None})
            ranges = []
            if candidates and all(low is None and high is None for low, high, _ in candidates):
                ranges = [(None, None, unique_quote([q for _, _, q in candidates]))]
            elif cuts:
                below = [q for lo, hi, q in candidates if lo is None and (hi is None or cuts[0] - 1 <= hi)]
                if below:
                    ranges.append((None, cuts[0] - 1, unique_quote(below)))
                for low, end in zip(cuts, cuts[1:]):
                    applicable = [q for lo, hi, q in candidates if (lo is None or lo <= low) and (hi is None or end - 1 <= hi)]
                    if applicable: ranges.append((low, end - 1, unique_quote(applicable)))
                above = [q for lo, hi, q in candidates if (lo is None or lo <= cuts[-1]) and hi is None]
                if above:
                    ranges.append((cuts[-1], None, unique_quote(above)))
            additions = []
            default_ending = '\r\n' if '\r\n' in block else '\n'
            line_ending = record[5] or default_ending
            for low, high, quote in ranges:
                condition = '#' if low is None and high is None else str(low) if low == high else f"{low if low is not None else '#'}|{high if high is not None else '#'}"
                price = quote.label or format_price(quote.price, ratio)
                if not price: continue
                content = format_tablet_affix_price(
                    record[3], price, stat, color_thresholds=color_thresholds
                )
                additions.append(f'{record[1]}{condition} "{content}"{record[4]}{line_ending}')
                # Coverage is recorded only after the matching price is emitted.
                used.update(q.identifier or q.text for lo, hi, q in candidates
                            if (hi is None or low is None or hi >= low)
                            and (lo is None or high is None or lo <= high))
                changes += 1
            # Keep the untouched fallback for values not covered by market data.
            section[position:position] = additions
        count_start = 2 if section_index == 0 else 1
        count_position = next((i for i, line in enumerate(section[count_start:], count_start) if re.fullmatch(r'\s*\d+\s*', line)), None)
        if count_position is not None:
            newline = '\r\n' if section[count_position].endswith('\r\n') else '\n'
            section[count_position] = f'\t{sum(bool(LINE.match(line)) for line in section)}{newline}'
        sections[section_index] = section
    return ''.join(''.join(section) for section in sections), used, changes


def validate_csd(text):
    if any(ord(char) < 32 and char not in '\r\n\t' for char in text):
        raise ValueError("CSD contains control characters")
    for block in BLOCKS.split(text):
        if not block.startswith('description'):
            continue
        lines = block.splitlines(keepends=True)
        boundaries = [0] + [i for i, line in enumerate(lines) if LANG.match(line)] + [len(lines)]
        for i in range(len(boundaries)-1):
            section = lines[boundaries[i]:boundaries[i+1]]
            start = 2 if i == 0 else 1
            count = next((int(line.strip()) for line in section[start:] if line.strip().isdigit()), None)
            records = sum(bool(LINE.match(line)) for line in section)
            if count is None or count != records:
                raise ValueError(f"CSD language record count mismatch: {lines[1].strip()}, section {i}, {count} != {records}")


def _append_tablet_price_to_csd(source, priced_mods, divine_exalted):
    text, encoding, bom = decode_resource(Path(source).read_bytes())
    if isinstance(priced_mods, dict):
        priced_mods = [Quote(key, value) for key, value in priced_mods.items()]
    changed = 0; matched = 0; output = []
    for block in BLOCKS.split(text):
        modified, used, count = price_block(block, priced_mods, divine_exalted)
        output.append(modified); changed += count; matched += bool(used)
    text = clean_chinese_markup(''.join(output)); validate_csd(text)
    return bom + text.encode(encoding), matched, changed


def _redirect_tablet_base_items(data, tablet_types):
    layout = detect_base_item_layout(data); output = bytearray(data); count = 0
    for row in range(layout.row_count):
        at = 4 + row * layout.row_size
        metadata = read_string_offset(data, layout, struct.unpack_from('<I', data, at)[0])[0]
        for base, kind in TYPES.items():
            if kind not in tablet_types or metadata != f'Metadata/Items/TowerAugment/{base}Augment': continue
            current = read_string_offset(data, layout, struct.unpack_from('<Q', data, at + 40)[0])[0]
            if canonical_reference(metadata, current) != ORIGINAL:
                raise ValueError('tablet inheritance already modified by another patch')
            pointer = reuse_or_append_tablet_string(output, layout, f'Metadata/Items/TowerAugments/Poe2Price/{kind}')
            struct.pack_into('<Q', output, at + 40, pointer); count += 1
    return bytes(output), count


def build_tablet_affix_resources(*, client, api_base, league, template_it, template_csd,
                                source_baseitems, patched_baseitems, output_zip, game_path, resource_report,
                                english_baseitems=None, template_map_csd=None, template_global_csd=None,
                                allow_stale=True, tablet_mods=None, tablet_stats=None, tablet_tags=None,
                                on_retry=None, cache_dir=None, server="international",
                                cn_season="", league_is_current=True, display_rates=None,
                                include_base_prices=True, league_resolved=False, before_apply=None,
                                colorize_price=True, price_palette="", colorize_affixes=True):
    palette = parse_price_palette(price_palette) if price_palette else DEFAULT_PALETTE
    reports = {}; quotes_by_rarity = {}; ninja = {}
    if server == 'cn' and not league_resolved:
        league = resolve_cn_tablet_league(client, api_base, cn_season, league_is_current)
    api_reports = {}
    listing_gaps = {}
    # Fetch independently, then fold in a stable order. Never let a partial
    # or failed side mutate the other side's history lookup candidates.
    gaps = {"magic": {}, "rare": {}}
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="tablet-snapshot") as pool:
        jobs = {
            rarity: pool.submit(
                fetch_tablet_affix_prices, client, api_base, league, rarity=rarity, allow_stale=allow_stale,
                allow_stale_snapshot=rarity == "magic", snapshot_retries=2, on_retry=on_retry,
                cache_dir=cache_dir, server=server, listing_gaps=side_gaps,
            )
            for rarity, side_gaps in gaps.items()
        }
        for rarity, job in jobs.items():
            try:
                quotes_by_rarity[rarity], api_reports[rarity] = job.result()
                api_reports[rarity]['status'] = 'ok'
                for key, sides in gaps[rarity].items():
                    listing_gaps.setdefault(key, {}).update(sides)
            except Exception as exc:
                api_reports[rarity] = {'status':'unavailable', 'rarity':rarity,
                                       'reason':f'{type(exc).__name__}: {exc}',
                                       'snapshot_attempts':getattr(exc, 'snapshot_attempts', 1),
                                       'snapshot_retry_reasons':getattr(exc, 'snapshot_retry_reasons', [])}
    if allow_stale and listing_gaps and template_it and template_csd:
        recovered = _fill_listing_gaps(client, api_base, server, league, cache_dir, listing_gaps,
                                       quotes_by_rarity, api_reports)
        if recovered:
            reports['listing_history'] = {'status':'ok', 'quotes':recovered}
    # Keep the two snapshots independent, including their failure states.
    has_quotes = any(quotes_by_rarity.values())
    api_ok = [api_reports[r].get('status') == 'ok' for r in ("magic", "rare")]
    reports['api'] = {
        'rarities': api_reports,
        # Retain the existing top-level conversion fields for callers that
        # only need a common Divine ratio.
        **next((r for r in api_reports.values() if r.get('status') == 'ok'), {}),
        'status': 'ok' if all(api_ok) else ('partial' if any(api_ok) else 'unavailable'),
    }
    if server == 'international' and include_base_prices:
        try:
            ninja = fetch_poe_ninja_precursor_tablets(client, league, display_rates=display_rates, cache_dir=cache_dir)
            reports['poe_ninja_precursor_tablets'] = ninja
        except Exception as exc:
            reports['poe_ninja_precursor_tablets'] = {'status':'unavailable', 'reason':f'{type(exc).__name__}: {exc}'}
    rates = reports['api'].get('rates', {})
    ratio = 1 / decimal(rates['exalted']) if decimal(rates.get('exalted')) > 0 else decimal(ninja.get('divine_exalted'))
    if not has_quotes and (ratio <= 0 or not ninja.get('prices')):
        raise ValueError('tablet price sources unavailable; ' + json.dumps(reports, ensure_ascii=False))
    templates_ready = bool(template_it and template_it.exists() and template_csd and template_csd.exists())
    quotes = {}; pair_audit = []; mapping = []
    if has_quotes and templates_ready:
        if not all(path and Path(path).exists() for path in (tablet_mods, tablet_stats, tablet_tags)):
            raise ValueError('current game Mods/Stats/Tags are required to bind tablet prices')
        from poe2_tablet_catalog import bind_game_stats, game_affix_catalog, report_game_coverage
        catalog = game_affix_catalog(mods_path=tablet_mods, stats_path=tablet_stats,
            tags_path=tablet_tags, baseitems_path=english_baseitems or source_baseitems,
            schema_report=reports.setdefault('game_schema', {}))
        for rarity in quotes_by_rarity:
            quotes_by_rarity[rarity], _ = bind_game_stats(quotes_by_rarity[rarity], game_catalog=catalog)
        quotes, pair_audit = pair_tablet_quotes(quotes_by_rarity, api_reports, display_rates)
        excluded = [row for row in pair_audit if row['status'] == 'excluded']
        low_samples = [row['id'] for row in pair_audit if row.get('low_sample')]
        reports['quote_validation'] = {'status':'partial' if excluded or low_samples else 'ok', 'excluded':excluded,
            'low_samples':low_samples,
            'single_listings': [row['id'] for row in pair_audit if 'single_listing' in row.get('price_statistics', {}).values()],
            'history_listings': [row['id'] for row in pair_audit if any(stat.startswith('history_')
                                  for stat in row.get('price_statistics', {}).values())],
            'minimum_price': [row['id'] for row in pair_audit if 'min' in row.get('price_statistics', {}).values()],
            'single_source': [row['id'] for row in pair_audit if row.get('single_source_reason')],
            'reference_quotes': [row['id'] for row in pair_audit if row.get('query_scope_warning')]}
        quotes, mapping = bind_game_stats(quotes, game_catalog=catalog)
        reports['game_coverage'] = report_game_coverage(catalog, mapping)
    elif has_quotes:
        reports['affix_templates'] = {'status':'unavailable', 'reason':'tablet templates are missing'}
    template, it_encoding, it_bom = decode_resource(template_it.read_bytes()) if templates_ready else ('', 'utf-8', b'')
    original_csd, encoding, bom = decode_resource(template_csd.read_bytes()) if templates_ready else ('', 'utf-8', b'')
    originals = BLOCKS.split(original_csd)
    existing_stats = {b.splitlines()[1].strip() for b in originals if b.startswith('description')}
    # The global CSD contains thousands of unrelated descriptions. Preserve
    # template order and precedence, but only retain candidates for bound stats.
    wanted = {q.stat for group in quotes.values() for q in group}
    unbound = any(not stat for stat in wanted)
    supplements = []
    for path in (template_map_csd, template_global_csd):
        if quotes and path and path.exists():
            for block in BLOCKS.split(decode_resource(path.read_bytes())[0]):
                if not block.startswith('description'):
                    continue
                key = block.splitlines()[1].strip()
                fields = key.split()
                if (len(fields) == 2 and fields[0] == '1' and (unbound or fields[1] in wanted)
                        and key not in existing_stats):
                    existing_stats.add(key)
                    supplements.append((fields[1], block))
    affix_color_thresholds = (
        replace(compute_tablet_affix_color_thresholds(quotes, display_rates=display_rates, ratio=ratio),
                palette=palette)
        if quotes and colorize_price and colorize_affixes else None
    )
    entries = {}; resource_rows = []; supported = set()
    for slug, modifiers in quotes.items():
        short = slug.removesuffix('_Tablet'); used = set(); edits = 0; blocks = []
        for block in originals:
            modified, found, changed = price_block(
                block, modifiers, ratio, color_thresholds=affix_color_thresholds
            )
            blocks.append(modified); used.update(found); edits += changed
        stats = {q.stat for q in modifiers}
        for stat, block in supplements:
            if not unbound and stat not in stats:
                continue
            modified, found, changed = price_block(
                block, modifiers, ratio, color_thresholds=affix_color_thresholds
            )
            if changed:
                blocks.append(modified); used.update(found); edits += changed
        unmatched = [q.identifier for q in modifiers if q.identifier not in used]
        if unmatched or not edits:
            raise ValueError(f'{slug}: game descriptions do not cover all selected prices: {unmatched}')
        text = clean_chinese_markup(''.join(blocks)); validate_csd(text)
        csd_name = f'data/statdescriptions/poe2price/{short.lower()}_tablet_stat_descriptions.csd'
        it_name = f'metadata/items/toweraugments/poe2price/{short.lower()}.it'
        it_text, replacements = re.subn(r'(?i)data/statdescriptions/tablet_stat_descriptions\.csd', csd_name, template)
        if replacements != 1:
            raise ValueError('tablet template reference must occur once')
        entries[csd_name] = bom + text.encode(encoding)
        entries[it_name] = it_bom + it_text.encode(it_encoding)
        supported.add(short)
        resource_rows.append({'tablet':slug,'modifiers':len(modifiers),'matched':len(used),
                              'changed':edits,'unmatched':unmatched})
    # Neither staged file exists until the independent ordinary price build
    # succeeds. Never open them if the parent closed its pipe or cancelled.
    if before_apply is not None and not before_apply():
        raise RuntimeError('core price build cancelled before tablet apply')
    # Item filters resolve BaseType against the English table, including exact
    # matches. Price markup belongs only in the localized display-name table.
    if game_path.replace('\\', '/').lower() == ENGLISH_BASEITEMS:
        named, named_rows = clean_tablet_layer(patched_baseitems.read_bytes()), []
    else:
        base_prices = ninja.get('base_prices', {})
        name_colors = None
        if base_prices and colorize_price:
            name_colors = replace(compute_price_color_thresholds(
                list(base_prices.values()), (display_rates or {}).get('divine', ratio),
                (display_rates or {}).get('chaos'),
            ), palette=palette)
        named, named_rows = price_tablet_names(
            clean_references(patched_baseitems.read_bytes()), base_prices, name_colors
        )
    if not supported and not named_rows: raise ValueError('no tablet descriptions matched and no base prices; layer skipped')
    redirected, count = _redirect_tablet_base_items(named, supported)
    if count != len(supported): raise ValueError('tablet base rows incomplete')
    normalized_game_path = game_path.replace('\\', '/')
    entries[normalized_game_path] = redirected
    if english_baseitems and english_baseitems.exists() and english_baseitems.resolve() != source_baseitems.resolve():
        # Clean labels left by older versions before reapplying affix redirects.
        english, en_count = _redirect_tablet_base_items(clean_tablet_layer(english_baseitems.read_bytes()), supported)
        if en_count != count: raise ValueError('English tablet base rows incomplete')
        entries[ENGLISH_BASEITEMS] = english
    normalized_entries = {path.replace('\\', '/'): content for path, content in entries.items()}
    new_keys_lower = {path.lower() for path in normalized_entries}
    with zipfile.ZipFile(output_zip) as archive:
        previous = {
            info.filename.replace('\\', '/'): archive.read(info)
            for info in archive.infolist()
            if not info.is_dir()
            and '/poe2price/' not in info.filename.replace('\\', '/').lower()
            and info.filename.replace('\\', '/').lower() not in new_keys_lower
        }
    previous.update(normalized_entries)
    validate_resources(previous)
    fd, temporary = tempfile.mkstemp(prefix='.tablet-', suffix='.zip', dir=output_zip.parent); os.close(fd)
    try:
        with zipfile.ZipFile(temporary, 'w', zipfile.ZIP_DEFLATED) as archive:
            for path, content in previous.items(): archive.writestr(path, content)
        replace_file_with_retry(temporary, output_zip)
    finally: safe_unlink(temporary)
    atomic_write_bytes(patched_baseitems, redirected)
    status = 'ok' if all(source.get('status') == 'ok' for source in reports.values()) else 'partial'
    report = {'status':status, 'server':server, 'league':league, **reports, 'resources':resource_rows, 'redirected_items':count, 'base_names':named_rows,
              'display_rates_exalted': {key: str(value) for key, value in (display_rates or {}).items()},
              'affix_color_thresholds': (
                  affix_color_thresholds.to_report_dict() if affix_color_thresholds is not None else None
              ),
              'price_display':'ascending_magic_rare_prices', 'price_pairs':pair_audit, 'game_mapping':mapping,
              'merge_rule':{'relative_gap_max':'20% to 10%, log interpolation',
                            'anchors':'P75 and max(P95, 2*P75), from query-consistent pairs',
                            'currencies':'dynamic E/C/D with one common rate revision',
                            'single_price':'mean_of_two_selected_prices', 'equal_formatted_values':'collapse'},
              'rarity_queries': {r: {'status': api_reports.get(r, {}).get('status'),
                                    'snapshot': api_reports.get(r, {}).get('snapshot'),
                                    'rows': api_reports.get(r, {}).get('rows', 0),
                                    'query_config': api_reports.get(r, {}).get('query_config', {})}
                                for r in ('magic', 'rare')},
              'reference_note':'词缀为市场参考价，非整件估价；数据源样本使用次数条件见 api.query_config'}
    resource_report.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    return report
