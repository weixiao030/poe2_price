#!/usr/bin/env python3
"""Fetch POE1 prices and build an isolated BaseItemTypes/Words patch."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import struct
import subprocess
import sys
import time
import urllib.parse
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Iterable


if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import build_poe2scout_price_patch as shared
import poe2_name_price_patch as name_patch
from poe2_price_labels import STYLED_PRICE_TEXT_RE
from price_sources.http_client import DEFAULT_REQUEST_TIME_BUDGET, RetryingRequests
from price_sources.market_calibration import (
    InternationalReferences, MarketQuote, calibrate_market, index_references,
)
from price_sources.models import BaseItemPair, PriceObservation
from price_sources.poecurrency_books import Book, BookReview, book_messages, fetch_books, prepare_quote
from price_sources.poecurrency_pricing import Decision, QuoteUnitState


DEFAULT_POECURRENCY_SUMMARY_API = "https://poecurrency.top/api/summary?version=1"
DEFAULT_POE_NINJA_INDEX_URL = "https://poe.ninja/poe1/api/data/index-state"
DEFAULT_POE_NINJA_EXCHANGE_API = (
    "https://poe.ninja/poe1/api/economy/exchange/current/overview"
)
DEFAULT_POE_NINJA_ITEM_API = (
    "https://poe.ninja/poe1/api/economy/stash/current/item/overview"
)
DEFAULT_POE2SCOUT_API = "https://api.poe2scout.com"
DEFAULT_POE2SCOUT_REALM = "pc"
DEFAULT_POEDB_US_ECONOMY_URL = "https://poedb.tw/us/Economy"
DEFAULT_POEDB_CN_ECONOMY_URL = "https://poedb.tw/cn/Economy"
DEFAULT_POE_NINJA_LEAGUE = "Standard"
PATCH_SCOPES = ("all", "currency", "uniques", "none")
PRICE_SOURCES = ("poe-ninja", "poecurrency-cn")
FALLBACK_PRICE_SOURCES = ("poe2scout", "poedb-economy")
DEFAULT_UNIQUE_PRICE_LABEL_MODE = "suffix"
UNIQUE_PRICE_LABEL_MODES = (
    DEFAULT_UNIQUE_PRICE_LABEL_MODE,
    "compat",
    *shared.UNIQUE_PRICE_LABEL_MODES,
)

POE_NINJA_EXCHANGE_TYPES = (
    "Currency",
    "Fragment",
    "DivinationCard",
    "Essence",
    "Scarab",
    "Fossil",
    "Resonator",
    "Oil",
    "DeliriumOrb",
    "Artifact",
    "AllflameEmber",
    "Omen",
    "Tattoo",
    "Runegraft",
    "DjinnCoin",
    "Ducat",
    "EnshroudingCrystal",
    "Astrolabe",
    "Thread",
)
# These stash views have one stable market name per game item. Categories such
# as gems, cluster jewels, base types, Wombgifts, and Valdo maps are excluded:
# their price depends on variants that cannot be represented by one DAT name.
POE_NINJA_BASE_ITEM_TYPES = (
    "Incubator",
    "Invitation",
    "Memory",
    "Vial",
)
# Stash offers an individual price per modifier, not per DAT name.
POE_NINJA_VARIANT_TYPES = ("Viscera",)
POE_NINJA_UNIQUE_TYPES = (
    "UniqueWeapon",
    "UniqueArmour",
    "UniqueAccessory",
    "UniqueFlask",
    "UniqueJewel",
    "UniqueTincture",
    "UniqueRelic",
    "UniqueMap",
)
# Cloudflare may challenge a burst of API calls from one client IP. Keep this
# separate from the local matching worker count so source requests stay gentle.
POE_NINJA_MAX_WORKERS = 6
REFERENCE_PATHS = {
    "Metadata/Items/Currency/CurrencyRerollRare",
    "Metadata/Items/Currency/CurrencyModValues",
}

PATCH_ROOT = SCRIPT_DIR.parent
DEFAULT_EN_BASEITEMS = (
    PATCH_ROOT / "output" / "poe1_dat_files_latest" / "data" / "data_baseitemtypes.datc64"
)
DEFAULT_TC_BASEITEMS = (
    PATCH_ROOT
    / "output"
    / "poe1_dat_files_latest"
    / "data"
    / "data_simplified chinese_baseitemtypes.datc64"
)
DEFAULT_EN_WORDS = (
    PATCH_ROOT / "output" / "poe1_dat_files_latest" / "data" / "data_words.datc64"
)
DEFAULT_TC_WORDS = (
    PATCH_ROOT
    / "output"
    / "poe1_dat_files_latest"
    / "data"
    / "data_simplified chinese_words.datc64"
)
DEFAULT_PATCH_SCRIPT = SCRIPT_DIR / "poe2_name_price_patch.py"

REFERENCE_NAMES = {
    "chaosorb": "chaos",
    "divineorb": "divine",
}
CN_CHAOS_NAMES = {"混沌石", "混沌宝珠", "Chaos Orb"}
CN_DIVINE_NAMES = {"神圣石", "神圣宝珠", "Divine Orb"}


def progress(message: str) -> None:
    print(f"[进度] {message}", flush=True)


@dataclass
class Poe1Price:
    api_id: str
    en_name: str
    localized_name: str
    category: str
    price_chaos: Decimal
    volume: Decimal
    source_pair: str
    is_unique: bool = False
    display_price: str = ""
    metadata_path: str = ""


def to_decimal(value: Any, default: Decimal = Decimal("0")) -> Decimal:
    if value is None or isinstance(value, bool):
        return default
    try:
        result = Decimal(str(value).strip())
    except (InvalidOperation, ValueError, TypeError):
        return default
    if not result.is_finite() or not -18 <= result.adjusted() <= 18:
        return default
    return result


def decimal_text(value: Decimal) -> str:
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def normalize_english(value: str) -> str:
    return shared.normalize_name(shared.strip_existing_price(str(value or "")))


def normalize_localized(value: str) -> str:
    return shared.normalize_market_name(
        shared.strip_existing_price(str(value or ""))
    )


def format_price(price_chaos: Decimal, divine_chaos: Decimal) -> str:
    if not price_chaos.is_finite() or price_chaos <= 0 or price_chaos.adjusted() > 18:
        return ""
    if price_chaos < Decimal("1"):
        return "<1C"
    if divine_chaos.is_finite() and divine_chaos > 0:
        if not -6 <= divine_chaos.adjusted() <= 18:
            return ""
        divine = price_chaos / divine_chaos
        if divine >= Decimal("0.1"):
            return f"{decimal_text(divine.quantize(Decimal('0.01')))}D"
    quantum = Decimal("0.1") if price_chaos >= Decimal("10") else Decimal("0.01")
    return f"{decimal_text(price_chaos.quantize(quantum))}C"


def price_colors(
    prices: dict[str, Poe1Price], divine_chaos: Decimal, *, uniques: bool,
) -> name_patch.PriceColorThresholds:
    # Use the actual market once per identity. Metadata aliases, extra
    # languages and prices imported to fill gaps must not skew the quantiles.
    return name_patch.compute_poe1_price_color_thresholds(
        (p.display_price for p in prices.values()
         if p.is_unique == uniques and p.api_id not in {"chaos", "divine"}),
        divine_chaos,
    )


def apply_display_prices(prices: dict[str, Poe1Price], divine_chaos: Decimal) -> None:
    for price in prices.values():
        if price.api_id in {"chaos", "divine"}:
            price.display_price = ""
        else:
            price.display_price = format_price(price.price_chaos, divine_chaos)


def api_url(base: str, league: str, item_type: str) -> str:
    separator = "&" if "?" in base else "?"
    query = urllib.parse.urlencode({"league": league, "type": item_type})
    return f"{base}{separator}{query}"


def discover_poe_ninja_league(
    client: RetryingRequests,
    index_url: str,
    explicit: str | None,
) -> tuple[str, str, list[str]]:
    if explicit and explicit.strip():
        return explicit.strip(), "explicit", []

    warnings: list[str] = []
    try:
        payload = client.get_json(index_url)
        if not isinstance(payload, dict):
            raise ValueError("league index root is not an object")
        leagues = payload.get("economyLeagues")
        if not isinstance(leagues, list):
            raise ValueError("economyLeagues is not an array")
        for row in leagues:
            if not isinstance(row, dict):
                continue
            name = str(row.get("name") or row.get("displayName") or "").strip()
            if not name:
                continue
            if (
                _bool_value(row.get("hardcore"))
                or _bool_value(row.get("isPrivate"))
                or re.search(r"\b(?:hardcore|hc|ruthless|ssf|standard)\b", name, re.IGNORECASE)
            ):
                continue
            return name, "poe.ninja-index", warnings
        raise ValueError("no current softcore economy league was listed")
    except Exception as exc:
        raise ValueError(f"poe.ninja league discovery failed: {exc}") from exc


def _validate_exchange_payload(
    payload: Any, item_type: str, *, allow_empty: bool = False
) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError(f"poe.ninja {item_type} root is not an object")
    lines = payload.get("lines")
    items = payload.get("items")
    core = payload.get("core")
    if not isinstance(lines, list) or (not lines and not allow_empty):
        raise ValueError(f"poe.ninja {item_type} lines is empty or invalid")
    if not isinstance(items, list):
        raise ValueError(f"poe.ninja {item_type} items is not an array")
    if not isinstance(core, dict):
        raise ValueError(f"poe.ninja {item_type} core is not an object")
    return payload


def _validate_unique_payload(
    payload: Any, item_type: str, *, allow_empty: bool = False
) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError(f"poe.ninja {item_type} root is not an object")
    lines = payload.get("lines")
    if not isinstance(lines, list) or (not lines and not allow_empty):
        raise ValueError(f"poe.ninja {item_type} lines is empty or invalid")
    return payload


def _divine_chaos_from_currency(payload: dict[str, Any]) -> Decimal:
    divine_line = next(
        (
            line
            for line in payload.get("lines") or []
            if isinstance(line, dict) and str(line.get("id") or "") == "divine"
        ),
        None,
    )
    if divine_line:
        value = to_decimal(divine_line.get("primaryValue"))
        if value > 0:
            return value
    rate = to_decimal(((payload.get("core") or {}).get("rates") or {}).get("divine"))
    if rate > 0:
        return Decimal("1") / rate
    raise ValueError("cannot determine poe.ninja Divine/Chaos ratio")


def _parse_exchange_prices(
    payloads: dict[str, dict[str, Any]], divine_chaos: Decimal
) -> dict[str, Poe1Price]:
    prices: dict[str, Poe1Price] = {
        "chaos": Poe1Price(
            api_id="chaos",
            en_name="Chaos Orb",
            localized_name="",
            category="currency",
            price_chaos=Decimal("1"),
            volume=Decimal("0"),
            source_pair="poe.ninja/reference/chaos",
        ),
        "divine": Poe1Price(
            api_id="divine",
            en_name="Divine Orb",
            localized_name="",
            category="currency",
            price_chaos=divine_chaos,
            volume=Decimal("0"),
            source_pair="poe.ninja/reference/divine",
        ),
    }
    for item_type, payload in payloads.items():
        items_by_id: dict[str, dict[str, Any]] = {}
        for item in payload.get("items") or []:
            if isinstance(item, dict):
                items_by_id[str(item.get("id") or "")] = item
        for item in (payload.get("core") or {}).get("items") or []:
            if isinstance(item, dict):
                items_by_id.setdefault(str(item.get("id") or ""), item)
        for line in payload.get("lines") or []:
            if not isinstance(line, dict):
                continue
            item_id = str(line.get("id") or "").strip()
            item = items_by_id.get(item_id) or {}
            name = str(item.get("name") or "").strip()
            value = to_decimal(line.get("primaryValue"))
            if not item_id or not name or value <= 0:
                continue
            reference_id = REFERENCE_NAMES.get(normalize_english(name))
            api_id_value = reference_id or f"ninja:{item_type.lower()}:{item_id}"
            prices[api_id_value] = Poe1Price(
                api_id=api_id_value,
                en_name=name,
                localized_name="",
                category=str(item.get("category") or item_type),
                price_chaos=value,
                volume=to_decimal(line.get("volumePrimaryValue")),
                source_pair=f"poe.ninja/{item_type}/{name}",
            )
    return prices


def _parse_unique_prices(
    payloads: dict[str, dict[str, Any]], divine_chaos: Decimal
) -> dict[str, Poe1Price]:
    by_name: dict[str, tuple[Poe1Price, Decimal]] = {}
    for item_type, payload in payloads.items():
        for line in payload.get("lines") or []:
            if not isinstance(line, dict):
                continue
            if _bool_value(line.get("corrupted")) or (
                "listingCount" in line and to_decimal(line["listingCount"]) <= 0
            ):
                continue
            name = str(line.get("name") or "").strip()
            normalized = normalize_english(name)
            if not normalized:
                continue
            value = to_decimal(line.get("chaosValue"))
            if value <= 0:
                value = to_decimal(line.get("divineValue")) * divine_chaos
            if value <= 0:
                continue
            volume = to_decimal(line.get("listingCount") or line.get("count"))
            observation = Poe1Price(
                api_id=f"unique:{normalized}",
                en_name=name,
                localized_name="",
                category=f"unique:{item_type}",
                price_chaos=value,
                volume=volume,
                source_pair=(
                    f"poe.ninja/{item_type}/{name}; "
                    f"detailsId={line.get('detailsId') or ''}"
                ),
                is_unique=True,
            )
            previous = by_name.get(normalized)
            if previous is None or (volume, -value) > (previous[1], -previous[0].price_chaos):
                by_name[normalized] = (observation, volume)
    return {item.api_id: item for item, _volume in by_name.values()}


def _parse_stash_base_prices(
    payloads: dict[str, dict[str, Any]], divine_chaos: Decimal
) -> dict[str, Poe1Price]:
    by_name: dict[str, tuple[Poe1Price, Decimal]] = {}
    for item_type, payload in payloads.items():
        for line in payload.get("lines") or []:
            if not isinstance(line, dict):
                continue
            name = str(line.get("name") or "").strip()
            normalized = normalize_english(name)
            if not normalized:
                continue
            value = to_decimal(line.get("chaosValue"))
            if value <= 0:
                value = to_decimal(line.get("divineValue")) * divine_chaos
            if value <= 0:
                continue
            volume = to_decimal(line.get("listingCount") or line.get("count"))
            details_id = str(line.get("detailsId") or line.get("id") or normalized)
            observation = Poe1Price(
                api_id=f"ninja:{item_type.lower()}:{details_id}",
                en_name=name,
                localized_name="",
                category=item_type,
                price_chaos=value,
                volume=volume,
                source_pair=(
                    f"poe.ninja/{item_type}/{name}; "
                    f"detailsId={line.get('detailsId') or ''}"
                ),
            )
            previous = by_name.get(normalized)
            if previous is None or (volume, -value) > (previous[1], -previous[0].price_chaos):
                by_name[normalized] = (observation, volume)
    return {item.api_id: item for item, _volume in by_name.values()}


def variant_quote_rows(payload: dict[str, Any], category: str, league: str) -> list[dict[str, str]]:
    rows = []
    for line in payload.get("lines") or []:
        if not isinstance(line, dict):
            continue
        name, variant, key = (str(line.get(field) or "").strip() for field in ("name", "variant", "detailsId"))
        if not (key and name and variant):
            continue
        value = to_decimal(line.get("chaosValue"))
        rows.append({"category": category, "league": league, "item_id": key, "name": name,
                     "variant": variant, "price_chaos": decimal_text(value) if value > 0 else "",
                     "status": "quoted" if value > 0 else "unpriced"})
    return rows


def fetch_poe_ninja_prices(
    client: RetryingRequests,
    exchange_api: str,
    item_api: str,
    league: str,
    include_uniques: bool,
    exchange_types: Iterable[str] = POE_NINJA_EXCHANGE_TYPES,
    base_item_types: Iterable[str] = POE_NINJA_BASE_ITEM_TYPES,
    unique_types: Iterable[str] = POE_NINJA_UNIQUE_TYPES,
    variant_types: Iterable[str] = POE_NINJA_VARIANT_TYPES,
    *,
    max_workers: int = POE_NINJA_MAX_WORKERS,
    deadline: float | None = None,
) -> tuple[dict[str, Any], dict[str, Poe1Price], Decimal]:
    specs = [("exchange", item_type, api_url(exchange_api, league, item_type)) for item_type in exchange_types]
    specs.extend(
        ("base-item", item_type, api_url(item_api, league, item_type))
        for item_type in base_item_types
    )
    specs.extend(("variant", kind, api_url(item_api, league, kind)) for kind in variant_types)
    if include_uniques:
        specs.extend(
            ("unique", item_type, api_url(item_api, league, item_type))
            for item_type in unique_types
        )
    progress(f"poe.ninja：开始抓取 {len(specs)} 个 POE1 分类")

    exchange_payloads: dict[str, dict[str, Any]] = {}
    base_item_payloads: dict[str, dict[str, Any]] = {}
    unique_payloads: dict[str, dict[str, Any]] = {}
    variant_rows: list[dict[str, str]] = []
    errors: dict[str, str] = {}
    stats: list[dict[str, Any]] = []
    with ThreadPoolExecutor(
        max_workers=max(1, min(max_workers, POE_NINJA_MAX_WORKERS, len(specs)))
    ) as pool:
        request_options = {"deadline": deadline} if deadline is not None else {}
        futures = {
            pool.submit(client.get_json, url, **request_options): (kind, item_type, url)
            for kind, item_type, url in specs
        }
        completed = 0
        for future in as_completed(futures):
            kind, item_type, url = futures[future]
            key = f"{kind}:{item_type}"
            try:
                payload = future.result()
                if kind == "exchange":
                    exchange_payloads[item_type] = _validate_exchange_payload(
                        payload,
                        item_type,
                        allow_empty=item_type != "Currency",
                    )
                elif kind == "variant":
                    _validate_unique_payload(payload, item_type, allow_empty=True)
                    variant_rows.extend(variant_quote_rows(payload, item_type, league))
                elif kind == "base-item":
                    base_item_payloads[item_type] = _validate_unique_payload(
                        payload, item_type, allow_empty=True
                    )
                else:
                    unique_payloads[item_type] = _validate_unique_payload(
                        payload, item_type, allow_empty=True
                    )
                line_count = len(payload.get("lines") or [])
                stats.append(
                    {
                        "kind": kind,
                        "type": item_type,
                        "url": url,
                        "status": "ok" if line_count else "empty",
                        "lines": line_count,
                    }
                )
                state = f"完成 ({line_count} 条)"
            except Exception as exc:
                errors[key] = f"{type(exc).__name__}: {exc}"
                stats.append(
                    {
                        "kind": kind,
                        "type": item_type,
                        "url": url,
                        "status": "failed",
                        "lines": 0,
                        "error": errors[key],
                    }
                )
                state = "失败"
            completed += 1
            progress(f"poe.ninja：{completed}/{len(specs)} {item_type} {state}")

    currency = exchange_payloads.get("Currency")
    if currency is None:
        raise ValueError(
            "poe.ninja required Currency category failed: "
            + errors.get("exchange:Currency", "missing response")
        )
    divine_chaos = _divine_chaos_from_currency(currency)
    # Completion order varies with the network. Keep tie-breaking and the DAT
    # string table stable when two categories contain the same market name.
    exchange_payloads = dict(sorted(exchange_payloads.items()))
    base_item_payloads = dict(sorted(base_item_payloads.items()))
    unique_payloads = dict(sorted(unique_payloads.items()))
    prices = _parse_exchange_prices(exchange_payloads, divine_chaos)
    prices.update(_parse_stash_base_prices(base_item_payloads, divine_chaos))
    prices.update(_parse_unique_prices(unique_payloads, divine_chaos))
    if len(prices) < 20:
        raise ValueError(f"poe.ninja returned too few usable POE1 prices: {len(prices)}")

    failed = sorted(errors)
    raw = {
        "source": "poe-ninja-poe1",
        "status": "partial" if failed else "ok",
        "league": league,
        "divine_price_chaos": str(divine_chaos),
        "price_count": len(prices),
        "failed_categories": failed,
        "category_stats": sorted(stats, key=lambda row: (row["kind"], row["type"])),
        "exchange_payloads": exchange_payloads,
        "base_item_payloads": base_item_payloads,
        "variant_rows": variant_rows,
        "unique_payloads": unique_payloads,
    }
    return raw, prices, divine_chaos


def _object_list(value: Any, label: str, *, allow_empty: bool = False) -> list[dict[str, Any]]:
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        raise ValueError(f"{label} is not an array of objects")
    if not value and not allow_empty:
        raise ValueError(f"{label} is empty")
    return value


def discover_poe2scout_poe1_league(
    client: RetryingRequests,
    api_base: str,
    preferred_league: str,
    realm: str = DEFAULT_POE2SCOUT_REALM,
) -> tuple[str, list[dict[str, Any]], list[str]]:
    leagues = _object_list(
        client.get_json(f"{api_base.rstrip('/')}/{realm}/Leagues"),
        "poe2scout POE1 leagues",
    )
    warnings: list[str] = []
    preferred = str(preferred_league or "").strip().casefold()
    if preferred:
        for row in leagues:
            values = {
                str(row.get("Value") or "").strip().casefold(),
                str(row.get("ShortName") or "").strip().casefold(),
            }
            if preferred in values:
                return str(row.get("Value") or preferred_league), leagues, warnings
        raise ValueError(f"poe2scout does not list the selected POE1 league: {preferred_league}")

    current_softcore = [
        row
        for row in leagues
        if _bool_value(row.get("IsCurrent"))
        and not _bool_value(row.get("IsHardcore"))
        and "hardcore" not in str(row.get("Value") or "").casefold()
        and str(row.get("Value") or "").strip().casefold() != "standard"
    ]
    if current_softcore:
        selected = str(current_softcore[0].get("Value") or "").strip()
        return selected, leagues, warnings
    raise ValueError("poe2scout returned no usable POE1 league")


def fetch_poe2scout_poe1_prices(
    client: RetryingRequests,
    api_base: str,
    preferred_league: str,
    realm: str = DEFAULT_POE2SCOUT_REALM,
) -> tuple[dict[str, Any], dict[str, Poe1Price], Decimal]:
    league, leagues, warnings = discover_poe2scout_poe1_league(
        client, api_base, preferred_league, realm
    )
    league_path = urllib.parse.quote(league, safe="")
    root = f"{api_base.rstrip('/')}/{realm}/Leagues/{league_path}"
    progress(f"poe2scout：开始抓取 POE1 PC {league} 价格")
    with ThreadPoolExecutor(max_workers=2) as pool:
        reference_future = pool.submit(client.get_json, f"{root}/ReferenceCurrencies")
        pairs_future = pool.submit(client.get_json, f"{root}/SnapshotPairs")
        reference_currencies = _object_list(
            reference_future.result(), "poe2scout POE1 reference currencies"
        )
        snapshot_pairs = _object_list(
            pairs_future.result(), "poe2scout POE1 snapshot pairs"
        )

    observations = shared.collect_price_observations(snapshot_pairs)
    best = shared.choose_best_prices(observations, reference_currencies)
    metadata_by_api_id: dict[str, str] = {}
    for pair in snapshot_pairs:
        for key in ("CurrencyOne", "CurrencyTwo"):
            currency = pair.get(key)
            if not isinstance(currency, dict):
                continue
            api_id = str(currency.get("ApiId") or "").strip()
            metadata_path = str(currency.get("BaseItemTypeId") or "").strip()
            if api_id and metadata_path:
                metadata_by_api_id.setdefault(api_id, metadata_path)

    prices: dict[str, Poe1Price] = {}
    for api_id, observation in best.items():
        price_chaos = to_decimal(observation.price_exalted)
        if not api_id or not observation.en_name or price_chaos <= 0:
            continue
        prices[api_id] = Poe1Price(
            api_id=api_id,
            en_name=observation.en_name,
            localized_name="",
            category=observation.category,
            price_chaos=price_chaos,
            volume=to_decimal(observation.value_traded),
            source_pair=f"poe2scout/{observation.source_pair}",
            metadata_path=metadata_by_api_id.get(api_id, ""),
        )
    divine = prices.get("divine")
    divine_chaos = divine.price_chaos if divine else Decimal("0")
    if divine_chaos <= 0:
        raise ValueError("cannot determine poe2scout POE1 Divine/Chaos ratio")
    if len(prices) < 20:
        raise ValueError(f"poe2scout returned too few POE1 prices: {len(prices)}")

    raw = {
        "source": "poe2scout-poe1-pc",
        "status": "ok",
        "realm": realm,
        "league": league,
        "league_warnings": warnings,
        "league_count": len(leagues),
        "reference_currencies": reference_currencies,
        "snapshot_pair_count": len(snapshot_pairs),
        "price_count": len(prices),
        "metadata_path_count": sum(bool(item.metadata_path) for item in prices.values()),
    }
    progress(f"poe2scout：POE1 已整理 {len(prices)} 条价格")
    return raw, prices, divine_chaos


def poe1_poedb_divine_price_chaos(rows: dict[str, shared.Poe2dbEconomyRow]) -> Decimal:
    divine = rows.get("divine")
    if divine and divine.left_key == "chaos" and divine.right_qty > 0:
        return divine.left_qty / divine.right_qty
    chaos = rows.get("chaos")
    if chaos and chaos.left_key == "divine" and chaos.left_qty > 0:
        return chaos.right_qty / chaos.left_qty
    raise ValueError("cannot determine PoEDB POE1 Divine/Chaos ratio")


def poe1_poedb_row_price_chaos(
    row: shared.Poe2dbEconomyRow, divine_chaos: Decimal
) -> Decimal:
    if row.right_qty <= 0:
        return Decimal("0")
    left_price = row.left_qty / row.right_qty
    if row.left_key == "chaos":
        return left_price
    if row.left_key == "divine":
        return left_price * divine_chaos
    return Decimal("0")


def fetch_poedb_poe1_prices(
    client: RetryingRequests,
    us_url: str,
    cn_url: str,
) -> tuple[dict[str, Any], dict[str, Poe1Price], Decimal]:
    progress("PoEDB：读取 POE1 经济分类入口")
    with ThreadPoolExecutor(max_workers=2) as pool:
        us_future = pool.submit(client.get, us_url)
        cn_future = pool.submit(client.get, cn_url)
        us_html = us_future.result().text
        try:
            cn_html = cn_future.result().text
        except Exception:
            cn_html = ""
    us_initial = shared.poe2db_economy_initial_pages(us_url)
    cn_initial = shared.poe2db_economy_initial_pages(cn_url)
    pages = shared.discover_poe2db_economy_category_pages(us_html)
    for page in shared.discover_poe2db_economy_category_pages(cn_html):
        if page not in pages:
            pages.append(page)
    if not pages:
        raise ValueError("PoEDB POE1 Economy exposed no category pages")

    def fetch_page(
        page: str,
    ) -> tuple[dict[str, shared.Poe2dbEconomyRow], dict[str, shared.Poe2dbEconomyRow], dict[str, Any]]:
        us_page_url = us_url if page in us_initial else shared.poe2db_economy_category_url(us_url, page)
        cn_page_url = cn_url if page in cn_initial else shared.poe2db_economy_category_url(cn_url, page)
        try:
            page_us_html = us_html if page in us_initial else client.get(us_page_url).text
            us_rows = shared.parse_poe2db_economy_rows(
                page_us_html, allowed_references=frozenset({"divine", "chaos"})
            )
            if not us_rows:
                raise ValueError("US table is empty")
        except Exception as exc:
            return {}, {}, {
                "page": page,
                "status": "failed",
                "us_url": us_page_url,
                "cn_url": cn_page_url,
                "us_rows": 0,
                "cn_rows": 0,
                "error": f"{type(exc).__name__}: {exc}",
            }
        cn_error = ""
        try:
            page_cn_html = cn_html if page in cn_initial else client.get(cn_page_url).text
            cn_rows = shared.parse_poe2db_economy_rows(
                page_cn_html, allowed_references=frozenset({"divine", "chaos"})
            )
        except Exception as exc:
            cn_rows = {}
            cn_error = f"{type(exc).__name__}: {exc}"
        return us_rows, cn_rows, {
            "page": page,
            "status": "ok" if cn_rows else "partial",
            "us_url": us_page_url,
            "cn_url": cn_page_url,
            "us_rows": len(us_rows),
            "cn_rows": len(cn_rows),
            "error": cn_error,
        }

    fetched: dict[
        str,
        tuple[
            dict[str, shared.Poe2dbEconomyRow],
            dict[str, shared.Poe2dbEconomyRow],
            dict[str, Any],
        ],
    ] = {}
    with ThreadPoolExecutor(max_workers=min(6, len(pages))) as pool:
        futures = {pool.submit(fetch_page, page): page for page in pages}
        for future in as_completed(futures):
            page = futures[future]
            fetched[page] = future.result()

    us_rows: dict[str, shared.Poe2dbEconomyRow] = {}
    cn_rows: dict[str, shared.Poe2dbEconomyRow] = {}
    row_pages: dict[str, str] = {}
    page_stats: list[dict[str, Any]] = []
    for page in pages:
        page_us_rows, page_cn_rows, stat = fetched[page]
        for key, row in page_us_rows.items():
            us_rows[key] = row
            row_pages[key] = page
        cn_rows.update(page_cn_rows)
        page_stats.append(stat)

    core_page = "Economy_Currency"
    core_stat = next((item for item in page_stats if item.get("page") == core_page), None)
    if core_stat and core_stat.get("status") == "failed":
        raise ValueError(f"PoEDB POE1 core category failed: {core_stat.get('error')}")
    if not us_rows:
        raise ValueError("PoEDB POE1 US Economy rows are empty")
    divine_chaos = poe1_poedb_divine_price_chaos(us_rows)

    prices: dict[str, Poe1Price] = {}
    for key, us_row in us_rows.items():
        if key == "chaos":
            price_chaos = Decimal("1")
            api_id = "chaos"
        elif key == "divine":
            price_chaos = divine_chaos
            api_id = "divine"
        else:
            price_chaos = poe1_poedb_row_price_chaos(us_row, divine_chaos)
            api_id = f"poedb:{key}"
        if price_chaos <= 0 or not us_row.name:
            continue
        localized = cn_rows.get(key)
        prices[api_id] = Poe1Price(
            api_id=api_id,
            en_name=us_row.name,
            localized_name=localized.name if localized else "",
            category=row_pages.get(key, "poedb-economy"),
            price_chaos=price_chaos,
            volume=us_row.volume,
            source_pair=(
                f"PoEDB POE1/{row_pages.get(key, 'Economy')}/{us_row.name}; "
                f"value={us_row.left_qty}/{us_row.right_qty} {us_row.left_key}"
            ),
        )

    failed_pages = [
        str(item.get("page")) for item in page_stats if item.get("status") == "failed"
    ]
    partial_pages = [
        str(item.get("page")) for item in page_stats if item.get("status") == "partial"
    ]
    raw = {
        "source": "poedb-poe1-economy",
        "status": "partial" if failed_pages or partial_pages else "ok",
        "us_url": us_url,
        "cn_url": cn_url,
        "category_pages": pages,
        "category_count": len(pages),
        "failed_categories": failed_pages,
        "localized_partial_categories": partial_pages,
        "category_page_stats": page_stats,
        "us_rows": len(us_rows),
        "cn_rows": len(cn_rows),
        "price_count": len(prices),
        "divine_price_chaos": str(divine_chaos),
    }
    progress(f"PoEDB：POE1 已整理 {len(prices)} 条价格")
    return raw, prices, divine_chaos


def _bool_value(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def _poecurrency_raw_price(item: dict[str, Any]) -> tuple[Decimal, str]:
    decision = _poecurrency_decision(item)
    return decision.price, decision.field


def _poecurrency_decision(
    item: dict[str, Any], references: tuple[Decimal, ...] | None = None,
    *, unit_state: QuoteUnitState = "unchanged",
) -> Decision:
    is_divine = (
        normalize_english(str(item.get("engname") or "")) == "divineorb"
        or str(item.get("item_name") or "").strip() in CN_DIVINE_NAMES
    )
    return shared.select_cn_price(item, divine=is_divine, references=references, unit_state=unit_state)


def _poecurrency_unit(item: dict[str, Any]) -> str:
    unit = str(item.get("currency_unit") or item.get("unit") or "").strip().lower()
    if unit in {"c", "chaos", "chaos orb", "混沌石", "混沌宝珠"}:
        return "c"
    if unit in {"d", "divine", "divine orb", "神圣石", "神圣宝珠"}:
        return "d"
    return ""


def international_ocr_references(results: dict[str, Any], league: str) -> InternationalReferences:
    """Use only regular, season-specific prices already fetched for this run."""
    season = shared.normalize_market_name(league)
    if not season:
        return {}
    rows = []
    for source in ("poe-ninja", "poe2scout"):
        if source not in results:
            continue
        raw, prices, rate = results[source]
        if (raw.get("status") not in {"ok", "partial"}
                or raw.get("health_state") in {"stale", "empty", "failed", "incompatible", "skipped"}
                or shared.normalize_market_name(raw.get("league", "")) != season):
            continue
        for obs in prices.values():
            key = normalize_english(obs.en_name)
            if not obs.is_unique and key not in REFERENCE_NAMES and obs.api_id not in {"chaos", "divine"}:
                rows.append((key, source, obs.price_chaos, rate))
    return index_references(rows, "c")


def collect_poecurrency_prices(
    payload: Any,
    fallback_divine_chaos: Decimal,
    *,
    references: InternationalReferences | None = None,
    books: dict[str, Book] | None = None,
) -> tuple[dict[str, Poe1Price], Decimal, dict[str, Any]]:
    # Keep the historical argument for callers; international exchange rates
    # must not be used to convert domestic D quotes.
    categories = shared.normalize_poecurrency_summary(payload)
    flattened: list[tuple[str, dict[str, Any]]] = []
    for category in categories:
        label = str(category.get("category_label") or "")
        for item in category.get("items") or []:
            if isinstance(item, dict):
                flattened.append((label, item))
    if len(flattened) < 10:
        raise ValueError(f"poecurrency version=1 returned too few rows: {len(flattened)}")

    divine_chaos = Decimal("0")
    for _category, item in flattened:
        en_name = str(item.get("engname") or "").strip()
        localized = str(item.get("item_name") or "").strip()
        if normalize_english(en_name) != "divineorb" and localized not in CN_DIVINE_NAMES:
            continue
        raw_value, _field = _poecurrency_raw_price(item)
        if _poecurrency_unit(item) == "c" and raw_value > 0:
            divine_chaos = raw_value
            break
    if divine_chaos <= 0:
        raise ValueError("cannot determine domestic poecurrency Divine/Chaos ratio")

    prices: dict[str, Poe1Price] = {}
    skipped_errors = 0
    missing_units = 0
    pricing_reasons: dict[str, int] = {}
    adjusted_items = 0
    market_quotes: list[MarketQuote] = []
    review = BookReview()
    quarantined: list[dict[str, str]] = []
    now = datetime.now(shared.POECURRENCY_SOURCE_TIMEZONE)
    fresh_since = now - timedelta(hours=float(shared.POECURRENCY_QUALITY_STALE_HOURS))
    for category, item in flattened:
        en_name = str(item.get("engname") or "").strip()
        localized = str(item.get("item_name") or "").strip()
        if not en_name and not localized:
            continue
        unit = _poecurrency_unit(item)
        normalized_en = normalize_english(en_name)
        reference_id = REFERENCE_NAMES.get(normalized_en)
        if not reference_id and localized in CN_CHAOS_NAMES:
            reference_id = "chaos"
        if not reference_id and localized in CN_DIVINE_NAMES:
            reference_id = "divine"
        if reference_id == "chaos":
            prices["chaos"] = Poe1Price(
                api_id="chaos",
                en_name=en_name or "Chaos Orb",
                localized_name=localized,
                category=category,
                price_chaos=Decimal("1"),
                volume=Decimal("0"),
                source_pair=f"poecurrency.top/{category}/base_unit",
            )
            continue
        if not unit:
            missing_units += 1
            continue
        stamp = item.get("latest_datetime") or item.get("prev_buy1_datetime")
        parsed = shared.parse_poecurrency_datetime(stamp)
        fresh = not stamp or (parsed is not None and fresh_since <= parsed <= now)
        sources = (references or {}).get(normalized_en, {}).get(unit, {})
        corroboration = tuple(sources.values()) if fresh and not reference_id and len(sources) == 2 else None
        book = (books or {}).get(localized)
        unit_state: QuoteUnitState = "unchanged"
        if not reference_id:
            item, unit_state = prepare_quote(
                item, book, unit=unit, base="c", rate=divine_chaos, references=corroboration or (),
            )
            review.record(item, book, unit_state)
        decision = _poecurrency_decision(item, corroboration, unit_state=unit_state)
        raw_value, field = decision.price, decision.field
        if decision.flags:
            adjusted_items += 1
        for reason in decision.flags:
            pricing_reasons[reason] = pricing_reasons.get(reason, 0) + 1
        if raw_value <= 0:
            if _bool_value(item.get("error")):
                skipped_errors += 1
            if decision.quarantined:
                quarantined.append({"name": localized, "english_name": en_name})
            continue
        price_chaos = raw_value * divine_chaos if unit == "d" else raw_value
        api_id_value = reference_id or f"cn:{normalized_en or normalize_localized(localized)}"
        if api_id_value == "divine":
            price_chaos = divine_chaos
        elif references:
            market_quotes.append(MarketQuote(
                api_id_value, normalized_en, category, unit, item, decision, fresh,
                bids=book.bids if book and book.only_buy else (),
            ))
        prices[api_id_value] = Poe1Price(
            api_id=api_id_value,
            en_name=en_name,
            localized_name=localized,
            category=category,
            price_chaos=price_chaos,
            volume=Decimal("0"),
            source_pair=(f"poecurrency.top/{category}/{field}; unit={unit}"
                         + (f"; quality={','.join(decision.flags)}" if decision.flags else "")),
        )
    if len(prices) < 10:
        raise ValueError(f"poecurrency version=1 produced too few prices: {len(prices)}")
    adjustments, calibration = calibrate_market(market_quotes, references or {})
    for quote in market_quotes:
        adjustment = adjustments.get(quote.api_id)
        if adjustment:
            obs = prices[quote.api_id]
            obs.price_chaos = adjustment.price * divine_chaos if quote.unit == "d" else adjustment.price
            obs.source_pair += f"; {adjustment.flag}; before={quote.decision.price}{quote.unit}"
            if not quote.decision.flags:
                adjusted_items += 1
            pricing_reasons[adjustment.flag] = pricing_reasons.get(adjustment.flag, 0) + 1
    quality = {
        "category_count": len(categories),
        "source_items": len(flattened),
        "price_count": len(prices),
        "missing_unit_items": missing_units,
        "skipped_error_items": skipped_errors,
        "price_flagged_items": adjusted_items,
        "pricing_reasons": pricing_reasons,
        "quarantined_unpriced": quarantined,
        "market_calibration": calibration,
        "market_adjustments": [a.detail for a in adjustments.values()],
        **review.summary(),
        "divine_price_chaos": str(divine_chaos),
    }
    return prices, divine_chaos, quality


class BaseItemIndex:
    """One set of lookup tables for the primary and all supplement sources."""

    def __init__(self, pairs: list[BaseItemPair], *, localized: bool) -> None:
        self.by_path: dict[str, BaseItemPair] = {}
        self.by_en: dict[str, list[BaseItemPair]] = {}
        self.by_localized: dict[str, list[BaseItemPair]] = {}
        for pair in pairs:
            if pair.metadata_path in REFERENCE_PATHS:
                continue
            if pair.metadata_path:
                self.by_path[pair.metadata_path] = pair
            if pair.en_name:
                self.by_en.setdefault(normalize_english(pair.en_name), []).append(pair)
            if localized and pair.tc_name:
                self.by_localized.setdefault(normalize_localized(pair.tc_name), []).append(pair)


def quarantined_base_paths(index: BaseItemIndex, rows: list[dict[str, str]]) -> set[str]:
    """International fallback must not restore a rejected domestic listing."""
    blocked = set()
    for row in rows:
        key = normalize_english(row["english_name"])
        pairs = index.by_en.get(key) or index.by_localized.get(normalize_localized(row["name"]), [])
        if len({normalize_english(p.en_name) for p in pairs}) == 1:
            blocked.update(p.metadata_path for p in pairs)
    return blocked


def match_base_items(
    prices: dict[str, Poe1Price],
    base_pairs: list[BaseItemPair] | BaseItemIndex,
    prefer_localized: bool,
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    index = (base_pairs if isinstance(base_pairs, BaseItemIndex)
             else BaseItemIndex(base_pairs, localized=prefer_localized))

    matched: dict[str, dict[str, str]] = {}
    missing: list[dict[str, str]] = []
    for price in prices.values():
        if price.is_unique or price.api_id in {"chaos", "divine"}:
            continue
        if price.price_chaos <= 0 or not price.display_price:
            continue
        candidates: list[BaseItemPair] = []
        if price.metadata_path and price.metadata_path in index.by_path:
            candidates = [index.by_path[price.metadata_path]]
        if prefer_localized and price.localized_name:
            candidates = candidates or index.by_localized.get(
                normalize_localized(price.localized_name), []
            )
            # A translated name can identify unrelated English items. Keep
            # metadata aliases only after resolving that ambiguity.
            if len({normalize_english(pair.en_name) for pair in candidates}) > 1:
                candidates = [
                    pair for pair in candidates
                    if price.en_name and normalize_english(pair.en_name) == normalize_english(price.en_name)
                ]
        if not candidates and price.en_name:
            candidates = index.by_en.get(normalize_english(price.en_name), [])
        if not candidates:
            missing.append(
                {
                    "api_id": price.api_id,
                    "en_name": price.en_name,
                    "localized_name": price.localized_name,
                    "reason": (
                        f"metadata path {price.metadata_path} and names not found in local POE1 BaseItemTypes"
                        if price.metadata_path
                        else "not found in local POE1 BaseItemTypes"
                    ),
                }
            )
            continue
        for pair in candidates:
            row = {
                "metadata_path": pair.metadata_path,
                "name": pair.tc_name,
                "price": price.display_price,
                "new_name": "",
                "en_name": price.en_name,
                "localized_name": price.localized_name,
                "api_id": price.api_id,
                "price_chaos": str(price.price_chaos),
                "source_pair": price.source_pair,
            }
            previous = matched.get(pair.metadata_path)
            if previous is None or price.price_chaos > to_decimal(previous["price_chaos"]):
                matched[pair.metadata_path] = row
    return sorted(matched.values(), key=lambda row: (row["name"], row["metadata_path"])), missing


def merge_fallback_rows(
    primary: list[dict[str, str]], fallback: list[dict[str, str]]
) -> tuple[list[dict[str, str]], int]:
    by_path = {row["metadata_path"]: row for row in primary}
    added = 0
    for row in fallback:
        if row["metadata_path"] in by_path:
            continue
        by_path[row["metadata_path"]] = row
        added += 1
    return sorted(by_path.values(), key=lambda row: (row["name"], row["metadata_path"])), added


def load_all_word_names(en_words: Path, localized_words: Path) -> dict[str, shared.UniqueName]:
    en_data = en_words.read_bytes()
    localized_data = en_data if en_words == localized_words else localized_words.read_bytes()
    en_layout = shared.detect_words_layout(en_data)
    localized_layout = shared.detect_words_layout(localized_data)
    row_count = min(en_layout.row_count, localized_layout.row_count)
    if en_layout.row_count != localized_layout.row_count:
        raise ValueError(
            "POE1 English/localized Words row counts are incompatible: "
            f"english={en_layout.row_count}, localized={localized_layout.row_count}"
        )
    names: dict[str, shared.UniqueName] = {}
    ambiguous: set[str] = set()
    readable = 0
    for row_index in range(row_count):
        en_entry = shared.read_words_row(en_data, en_layout, row_index)
        localized_entry = (en_entry if localized_data is en_data
                           else shared.read_words_row(localized_data, localized_layout, row_index))
        if not en_entry or not localized_entry:
            continue
        if en_entry.en_name != localized_entry.en_name:
            raise ValueError(f"POE1 Words English key mismatch at row {row_index}")
        readable += 1
        normalized = normalize_english(en_entry.en_name)
        if not normalized or normalized in ambiguous:
            continue
        if normalized in names:
            # A single price cannot identify which row of two different
            # words with the same market key belongs to the unique item.
            ambiguous.add(normalized)
            del names[normalized]
            continue
        names[normalized] = shared.UniqueName(
            row_index=row_index,
            en_name=en_entry.en_name,
            display_name=localized_entry.display_name,
        )
    if readable < max(1, math.ceil(row_count * 0.95)):
        raise ValueError(
            f"POE1 Words scan is incomplete: readable={readable}, rows={row_count}"
        )
    return names


def to_shared_unique_observations(prices: dict[str, Poe1Price]) -> dict[str, PriceObservation]:
    result: dict[str, PriceObservation] = {}
    for price in prices.values():
        if not price.is_unique:
            continue
        result[price.api_id] = PriceObservation(
            api_id=price.api_id,
            en_name=price.en_name,
            category=price.category,
            price_exalted=price.price_chaos,
            value_traded=price.volume,
            source_pair=price.source_pair,
            display_price=price.display_price,
        )
    return result


def convert_unique_report_rows(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    converted: list[dict[str, str]] = []
    for original in rows:
        row = dict(original)
        row["price_chaos"] = row.pop("price_exalted", "")
        if row.get("reason") == "not found in UniqueGoldPrices/Words":
            row["reason"] = "not found in POE1 Words"
        converted.append(row)
    return converted


def is_price_append_only(live: bytes, original: bytes, *, words: bool) -> bool:
    """Check that trimming the old price heap cannot discard a localization edit."""
    if len(live) <= len(original):
        return False
    layout = (shared.detect_words_layout(original) if words
              else name_patch.detect_base_item_layout(original))
    field = shared.WORDS_DISPLAY_NAME_OFFSET if words else name_patch.DISPLAY_NAME_FIELD_INDEX * 4
    prefix = bytearray(live[:layout.string_base])
    if live[layout.string_base:len(original)] != original[layout.string_base:]:
        return False
    changed = False
    for row in range(layout.row_count):
        pos = 4 + row * layout.row_size + field
        before = struct.unpack_from("<I", original, pos)[0]
        after = struct.unpack_from("<I", live, pos)[0]
        if before == after:
            continue
        if layout.string_base + after < len(original):
            return False
        try:
            label = shared.read_string_offset(live, layout, after)
            clean = shared.strip_existing_price(label) if words else name_patch.strip_existing_price_suffix(label, "=")
            if clean != shared.read_string_offset(original, layout, before):
                return False
        except (ValueError, struct.error):
            return False
        struct.pack_into("<I", prefix, pos, before)
        changed = True
    return changed and prefix == original[:layout.string_base]


def compact_price_inputs(args: argparse.Namespace, words_path: str) -> dict[str, bytes]:
    """Rebuild from the proven prefix instead of accumulating unreachable titles."""
    inputs: dict[str, bytes] = {}
    if not args.baseline_zip or args.mode != "append":
        return inputs
    with zipfile.ZipFile(args.baseline_zip) as archive:
        entries_by_lower = {
            info.filename.replace("\\", "/").casefold(): info
            for info in archive.infolist()
            if not info.is_dir()
        }
        for key, path, target in (("baseitems", args.tc_baseitems, args.game_path),
                                  ("words", args.tc_words, words_path)):
            if not target or not path.is_file():
                continue
            entry = entries_by_lower.get(target.replace("\\", "/").casefold())
            if entry is None:
                continue
            live = path.read_bytes()
            if entry.file_size >= len(live):
                continue
            try:
                original = archive.read(entry)
                if is_price_append_only(live, original, words=key == "words"):
                    inputs[key] = original
            except (KeyError, ValueError, OSError, zipfile.BadZipFile, struct.error):
                continue
    return inputs


def run_base_patch_builder(
    patch_script: Path,
    source: Path,
    prices_csv: Path,
    output_zip: Path,
    report: Path,
    mode: str,
    patched_dat: Path | None,
    game_path: str,
    preserve_unmatched: bool,
    color_thresholds: name_patch.PriceColorThresholds | None = None,
    source_data: bytes | None = None,
    published_zip: Path | None = None,
) -> None:
    if patch_script.resolve() == DEFAULT_PATCH_SCRIPT.resolve():
        # The bundled writer is already imported. Avoid a full interpreter
        # launch per build, but retain the explicit external script interface.
        name_patch.build_patch(
            source=source, prices=prices_csv, output_zip=output_zip, report=report,
            mode=mode, patched_dat=patched_dat, game_path=game_path,
            separator="=", keep_existing_price=True, patch_same_name_duplicates=True,
            preserve_unmatched_existing_price=preserve_unmatched, clear_price_paths=REFERENCE_PATHS,
            colorize_price=color_thresholds is not None, color_thresholds=color_thresholds,
            source_data=source_data, published_zip=published_zip,
        )
        return
    command = [
        sys.executable,
        str(patch_script),
        "build",
        "--source",
        str(source),
        "--prices",
        str(prices_csv),
        "--output-zip",
        str(output_zip),
        "--report",
        str(report),
        "--mode",
        mode,
        "--game-path",
        game_path,
        "--keep-existing-price",
    ]
    if preserve_unmatched:
        command.append("--preserve-unmatched-existing-price")
    if patched_dat:
        command.extend(("--patched-dat", str(patched_dat)))
    subprocess.run(command, check=True)


def derive_words_game_path(base_items_game_path: str) -> str:
    normalized = str(base_items_game_path or "").replace("\\", "/")
    if normalized.rsplit("/", 1)[-1].lower() != "baseitemtypes.datc64":
        return ""
    return re.sub(
        r"baseitemtypes\.datc64$",
        "words.datc64",
        normalized,
        flags=re.IGNORECASE,
    )


def parse_fallback_sources(value: str) -> list[str]:
    sources: list[str] = []
    for raw in str(value or "").split(","):
        source = raw.strip().lower()
        if not source or source == "none":
            continue
        if source not in FALLBACK_PRICE_SOURCES:
            allowed = ", ".join(FALLBACK_PRICE_SOURCES)
            raise argparse.ArgumentTypeError(
                f"unsupported POE1 fallback source {source!r}; expected {allowed} or none"
            )
        if source not in sources:
            sources.append(source)
    return sources


class _SupplementClient:
    """All pages of a supplemental feed share a bounded waiting time."""

    def __init__(self, client: RetryingRequests) -> None:
        self.client = client
        self.deadline = time.monotonic() + min(12.0, client.total_timeout)

    def _deadline(self) -> float:
        now = time.monotonic()
        if now >= self.deadline:
            raise TimeoutError("POE1 补价等待时间已用完")
        return min(self.deadline, now + 6.0)

    def get_json(self, url: str) -> Any:
        return self.client.get_json(url, deadline=self._deadline())

    def get(self, url: str):
        return self.client.get(url, deadline=self._deadline())


def load_market_inputs(
    args: argparse.Namespace, client: RetryingRequests, league: str,
    patch_base_items: bool, patch_unique_words: bool, use_international: bool,
) -> tuple[dict[str, Any], dict[str, str], list[BaseItemPair], BaseItemIndex | None]:
    results: dict[str, Any] = {}
    errors: dict[str, str] = {}
    pairs: list[BaseItemPair] = []
    index = None
    domestic = args.price_source == "poecurrency-cn"
    if not patch_base_items and not patch_unique_words:
        return results, errors, pairs, index

    # Start the network requests first. Reading DAT files and building the
    # lookup index can then overlap the initial DNS, TLS and download latency.
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {}
        if domestic and patch_base_items:
            futures[pool.submit(client.get_json, args.poecurrency_summary_url)] = "poecurrency-cn"
        if use_international:
            futures[pool.submit(
                fetch_poe_ninja_prices, client, args.poe_ninja_exchange_api,
                args.poe_ninja_item_api, league, patch_unique_words,
                POE_NINJA_EXCHANGE_TYPES if patch_base_items else ("Currency",),
                POE_NINJA_BASE_ITEM_TYPES if patch_base_items else (),
                POE_NINJA_UNIQUE_TYPES,
                POE_NINJA_VARIANT_TYPES if patch_base_items else (),
                max_workers=args.max_workers,
                deadline=time.monotonic() + client.total_timeout,
            )] = "poe-ninja"
        if use_international and patch_base_items:
            if "poe2scout" in args.fallback_price_sources:
                futures[pool.submit(
                    fetch_poe2scout_poe1_prices, _SupplementClient(client),
                    args.poe2scout_api_base, league, args.poe2scout_realm,
                )] = "poe2scout"
            # PoEDB's Economy pages have no league parameter. Never import
            # their current prices into a historical season.
            if "poedb-economy" in args.fallback_price_sources and args.league_is_current == "true":
                futures[pool.submit(
                    fetch_poedb_poe1_prices, _SupplementClient(client),
                    args.poedb_us_economy_url, args.poedb_cn_economy_url,
                )] = "poedb-economy"
        if patch_base_items:
            if args.en_baseitems.exists():
                pairs = shared.load_base_item_pairs(args.en_baseitems, args.tc_baseitems)
            else:
                pairs = shared.load_localized_base_item_pairs(args.tc_baseitems)
            index = BaseItemIndex(pairs, localized=domestic)
        for future in as_completed(futures):
            source = futures[future]
            try:
                results[source] = future.result()
            except Exception as exc:
                errors[source] = f"{type(exc).__name__}: {exc}"
    return results, errors, pairs, index


def inspect_base_items(path: Path) -> dict[str, Any]:
    """Validate structure and fingerprint live, unpriced names in one process."""
    data = path.read_bytes()
    signature = name_patch.build_structure_signature(data)
    names = hashlib.sha256()
    patched_count = 0
    for entry in name_patch.scan_base_item_names(data, strict=True):
        clean = name_patch.strip_existing_price_suffix(entry.name, "=")
        if clean != entry.name or re.fullmatch(STYLED_PRICE_TEXT_RE, clean):
            patched_count += 1
        names.update(f"{entry.row_index}\0{clean}\0".encode("utf-8"))
    return {
        "signature": signature,
        "sha256": hashlib.sha256(data).hexdigest(),
        "names_sha256": names.hexdigest(),
        "patched": patched_count > 0,
        "patched_count": patched_count,
    }


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Fetch POE1 prices and generate a C/D item-name patch."
    )
    parser.add_argument("--price-source", choices=PRICE_SOURCES, default="poe-ninja")
    parser.add_argument("--poecurrency-summary-url", default=DEFAULT_POECURRENCY_SUMMARY_API)
    parser.add_argument("--poe-ninja-index-url", default=DEFAULT_POE_NINJA_INDEX_URL)
    parser.add_argument("--poe-ninja-exchange-api", default=DEFAULT_POE_NINJA_EXCHANGE_API)
    parser.add_argument("--poe-ninja-item-api", default=DEFAULT_POE_NINJA_ITEM_API)
    parser.add_argument("--poe2scout-api-base", default=DEFAULT_POE2SCOUT_API)
    parser.add_argument("--poe2scout-realm", default=DEFAULT_POE2SCOUT_REALM)
    parser.add_argument("--poedb-us-economy-url", default=DEFAULT_POEDB_US_ECONOMY_URL)
    parser.add_argument("--poedb-cn-economy-url", default=DEFAULT_POEDB_CN_ECONOMY_URL)
    parser.add_argument(
        "--fallback-price-sources",
        type=parse_fallback_sources,
        default=list(FALLBACK_PRICE_SOURCES),
        help="Comma-separated POE1 base-item fallback chain or none.",
    )
    parser.add_argument("--league")
    parser.add_argument("--no-international-reference", action="store_true",
                        help="Keep CN prices usable when no international reference league is known.")
    parser.add_argument(
        "--league-is-current",
        choices=("true", "false"),
        default="true",
        help="Whether the selected league is current; historical leagues must not preserve old price labels.",
    )
    parser.add_argument("--en-baseitems", type=Path, default=DEFAULT_EN_BASEITEMS)
    parser.add_argument("--tc-baseitems", type=Path, default=DEFAULT_TC_BASEITEMS)
    parser.add_argument("--en-words", type=Path, default=DEFAULT_EN_WORDS)
    parser.add_argument("--tc-words", type=Path, default=DEFAULT_TC_WORDS)
    parser.add_argument("--out-dir", type=Path, default=Path("output/poe1_price_patch_latest"))
    parser.add_argument("--patch-scope", choices=PATCH_SCOPES, default="all")
    parser.add_argument("--no-uniques", action="store_true")
    parser.add_argument("--price-palette", type=name_patch.parse_price_palette, default=name_patch.DEFAULT_PALETTE)
    parser.add_argument("--no-colorize-price", action="store_true",
                        help="Use plain POE1 prices instead of dynamic colors.")
    parser.add_argument("--preserve-unmatched", action="store_true",
                        help="Allow same-season prices on a partial refresh of a verified input.")
    parser.add_argument("--previous-base-source", action="append", choices=FALLBACK_PRICE_SOURCES,
                        default=[], help="Supplement that contributed items to the last complete snapshot.")
    parser.add_argument("--published-zip", type=Path,
                        help="Final ZIP path for the report when the updater publishes a staged build.")
    parser.add_argument("--baseline-zip", type=Path,
                        help="Verified clean backup used to compact previous append-only labels.")
    parser.add_argument("--no-build-patch", action="store_true")
    parser.add_argument("--strict-feature-cleanup", action="store_true")
    parser.add_argument(
        "--unique-price-label-mode",
        choices=UNIQUE_PRICE_LABEL_MODES,
        default=DEFAULT_UNIQUE_PRICE_LABEL_MODE,
        help=(
            "How to label unique item prices in Words.datc64. "
            "POE1 uses a colored bracket suffix by default. Use compat for "
            "plain name[<<price>>] or --no-colorize-price for both layers."
        ),
    )
    parser.add_argument("--patch-script", type=Path, default=DEFAULT_PATCH_SCRIPT)
    parser.add_argument("--output-zip", type=Path)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--patched-dat", type=Path)
    parser.add_argument("--patched-words", type=Path)
    parser.add_argument("--game-path", default="")
    parser.add_argument("--words-game-path", default="")
    parser.add_argument("--mode", choices=("append", "fixed"), default="append")
    parser.add_argument("--max-workers", type=int, default=POE_NINJA_MAX_WORKERS,
                        help=f"Concurrent poe.ninja requests (1 to {POE_NINJA_MAX_WORKERS}).")
    parser.add_argument("--retries", type=int, default=4)
    parser.add_argument("--backoff", type=float, default=0.8)
    parser.add_argument("--timeout", type=float, default=12.0)
    parser.add_argument("--request-time-budget", type=float, default=DEFAULT_REQUEST_TIME_BUDGET)
    parser.add_argument("--check-words", type=Path)
    parser.add_argument("--inspect-baseitems", type=Path)
    parser.add_argument("--inspect-words", type=Path)
    parser.add_argument("--clean-words", type=Path)
    parser.add_argument("--clean-words-output", type=Path)
    return parser.parse_args(argv)


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    if args.inspect_baseitems or args.inspect_words:
        inspection = {}
        if args.inspect_baseitems:
            inspection["baseitems"] = inspect_base_items(args.inspect_baseitems)
        if args.inspect_words:
            inspection["words"] = shared.inspect_words_price_labels(args.inspect_words, include_identity=True)
        print(json.dumps(inspection))
        return 0
    if args.check_words and args.clean_words:
        raise SystemExit("--check-words and --clean-words cannot be combined")
    if args.check_words:
        print(
            json.dumps(
                {"path": str(args.check_words), **shared.inspect_words_price_labels(args.check_words)},
                ensure_ascii=False,
            )
        )
        return 0
    if args.clean_words:
        if not args.clean_words_output:
            raise SystemExit("--clean-words-output is required with --clean-words")
        cleaned = shared.clean_word_price_labels_file(args.clean_words, args.clean_words_output)
        print(
            json.dumps(
                {
                    "source": str(args.clean_words),
                    "output": str(args.clean_words_output),
                    "cleaned_count": len(cleaned),
                    **shared.inspect_words_price_labels(args.clean_words_output),
                },
                ensure_ascii=False,
            )
        )
        return 0

    patch_base_items = args.patch_scope in {"all", "currency"}
    patch_unique_words = (args.patch_scope in {"all", "uniques"} and not args.no_uniques
                          and args.unique_price_label_mode != "off")
    fetch_prices = patch_base_items or patch_unique_words
    if not args.tc_baseitems.exists():
        raise SystemExit(f"localized BaseItemTypes not found: {args.tc_baseitems}")
    if args.price_source == "poe-ninja" and patch_base_items and not args.en_baseitems.exists():
        raise SystemExit(f"English BaseItemTypes not found: {args.en_baseitems}")
    if not args.no_build_patch and args.game_path:
        words_path = args.words_game_path or derive_words_game_path(args.game_path)
        if args.tc_words.exists() and (not words_path or
                words_path.replace("\\", "/").casefold() == args.game_path.replace("\\", "/").casefold()):
            raise ValueError("POE1 BaseItemTypes 和 Words 必须使用不同且有效的资源路径。")

    args.out_dir.mkdir(parents=True, exist_ok=True)
    client = RetryingRequests(
        max_retries=max(0, args.retries),
        backoff=max(0.0, args.backoff),
        timeout=max(1.0, args.timeout),
        total_timeout=max(1.0, args.request_time_budget),
    )
    try:
        return build_price_patch(args, client, patch_base_items, patch_unique_words, fetch_prices)
    finally:
        client.close()


def build_price_patch(
    args: argparse.Namespace, client: RetryingRequests, patch_base_items: bool,
    patch_unique_words: bool, fetch_prices: bool,
) -> int:
    use_international = not (args.price_source == "poecurrency-cn" and args.no_international_reference)
    if fetch_prices and use_international:
        league, league_source, league_warnings = discover_poe_ninja_league(
            client, args.poe_ninja_index_url, args.league
        )
    else:
        league = args.league or "not-required"
        league_source = "not-required"
        league_warnings = []
    progress(f"当前 POE1 软核赛季：{league} ({league_source})")
    for warning in league_warnings:
        print(f"[警告] {warning}", file=sys.stderr)

    results, errors, base_pairs, base_index = load_market_inputs(
        args, client, league, patch_base_items, patch_unique_words, use_international
    )
    domestic = args.price_source == "poecurrency-cn"
    poecurrency_quality: dict[str, Any] = {}
    empty = ({}, {}, Decimal("0"))
    ninja_raw, ninja_prices, ninja_divine_chaos = results.get("poe-ninja", empty)
    scout_raw, scout_prices, scout_divine_chaos = results.get("poe2scout", empty)
    poedb_raw, poedb_prices, poedb_divine_chaos = results.get("poedb-economy", empty)
    poecurrency_prices: dict[str, Poe1Price] = {}
    poecurrency_divine_chaos = Decimal("0")
    if "poecurrency-cn" in results:
        try:
            references = international_ocr_references(results, league) if use_international else {}
            books, book_status = fetch_books(
                client, shared.normalize_poecurrency_summary(results["poecurrency-cn"]),
                version=1, summary_url=args.poecurrency_summary_url,
                current=args.league_is_current == "true" and patch_base_items,
                references=references, key_for=normalize_english,
            )
            poecurrency_prices, poecurrency_divine_chaos, poecurrency_quality = collect_poecurrency_prices(
                results["poecurrency-cn"], Decimal("0"), references=references, books=books,
            )
            poecurrency_quality.update(book_status=book_status, matched_books=len(books))
            for message in book_messages(poecurrency_quality):
                progress(message)
            calibration = poecurrency_quality["market_calibration"]
            if calibration["anchor_items"]:
                progress(f"POE1 国服动态校价：参考 {calibration['anchor_items']} 件双边报价，"
                         f"上调 {calibration['raised_items']} 件，下调 {calibration['lowered_items']} 件")
        except Exception as exc:
            errors["poecurrency-cn"] = f"{type(exc).__name__}: {exc}"

    for source, filename in (
        ("poe-ninja", "poe_ninja"), ("poe2scout", "poe2scout"),
        ("poedb-economy", "poedb_economy"), ("poecurrency-cn", "poecurrency_cn"),
    ):
        if source in results:
            raw = results[source] if source == "poecurrency-cn" else results[source][0]
            (args.out_dir / f"{filename}_raw.json").write_text(
                json.dumps(raw, ensure_ascii=False, separators=(",", ":")), encoding="utf-8"
            )
        if source in errors:
            (args.out_dir / f"{filename}_error.json").write_text(
                json.dumps({"status": "failed", "error": errors[source]}, ensure_ascii=False),
                encoding="utf-8",
            )
            print(f"[警告] POE1 {source} 不可用：{errors[source]}", file=sys.stderr)

    if patch_base_items and domestic and not poecurrency_prices:
        raise ValueError(
            "poecurrency-cn 主数据源没有返回当前所选国服赛季的可用价格；"
            "为避免把国际服价格误当国服主价，已拒绝使用国际源替代整个价格集。"
            + errors.get("poecurrency-cn", "")
        )

    source_price_sets = {
        "poecurrency-cn": (poecurrency_prices, poecurrency_divine_chaos),
        "poe-ninja": (ninja_prices, ninja_divine_chaos),
        "poe2scout": (scout_prices, scout_divine_chaos),
        "poedb-economy": (poedb_prices, poedb_divine_chaos),
    }
    # The CN endpoint supplies ordinary item prices only. A uniques-only run
    # must still have an explicitly mapped reference league, but should never
    # depend on the availability or exchange rate of the unrelated CN feed.
    unique_only = patch_unique_words and not patch_base_items
    required_source = "poe-ninja" if unique_only else args.price_source
    if unique_only and not use_international:
        raise ValueError("POE1 传奇行情不可用：未匹配到同赛季的国际服参考行情")
    source_order = (["poecurrency-cn"] if domestic and patch_base_items else []) + ["poe-ninja", *args.fallback_price_sources]
    primary_source_used = next((source for source in source_order if source_price_sets[source][0]), "")
    primary_prices, divine_chaos = source_price_sets.get(primary_source_used, ({}, Decimal("0")))
    primary_warning = errors.get(required_source, "")
    if fetch_prices and not primary_prices:
        raise ValueError(f"all enabled POE1 price sources failed: {primary_warning}")
    primary_status = "disabled"
    if primary_source_used:
        if primary_source_used != required_source:
            primary_status = "fallback"
        else:
            primary_status = "ok" if required_source == "poecurrency-cn" else ninja_raw.get("status", "ok")

    for prices, source_divine in source_price_sets.values():
        if prices:
            apply_display_prices(prices, source_divine)
    has_unique_prices = any(p.is_unique and p.display_price for p in ninja_prices.values())
    unique_error = errors.get("poe-ninja") or (
        "未匹配到同赛季的国际服参考行情" if not use_international else "poe.ninja 未返回有效的传奇报价"
    )
    if patch_unique_words and not has_unique_prices and not patch_base_items:
        raise ValueError(f"POE1 传奇行情不可用：{unique_error}")

    colorize = not args.no_colorize_price and args.mode == "append"
    bundled_writer = args.patch_script.resolve() == DEFAULT_PATCH_SCRIPT.resolve()
    base_colors = (price_colors(primary_prices, divine_chaos, uniques=False)
                   if colorize and patch_base_items and bundled_writer else None)
    # Ninja is the sole source for POE1 unique prices, including CN references.
    unique_colors = (price_colors(ninja_prices, ninja_divine_chaos, uniques=True)
                     if colorize and patch_unique_words and has_unique_prices
                     and args.unique_price_label_mode == "suffix" else None)
    if base_colors:
        base_colors = replace(base_colors, palette=args.price_palette)
    if unique_colors:
        unique_colors = replace(unique_colors, palette=args.price_palette)
    for layer, colors in (("通货", base_colors), ("传奇", unique_colors)):
        if colors:
            progress(f"POE1 {layer}动态分档：高价 C ≥ {decimal_text(colors.high_c_chaos)}C，"
                     f"顶价 D ≥ {decimal_text(colors.t0_divine)}D")

    rows: list[dict[str, str]] = []
    missing: list[dict[str, str]] = []
    fallback_rows_added = 0
    source_matched_items: dict[str, int] = {}
    source_rows_added: dict[str, int] = {}
    fallback_rows_added_by_source: dict[str, int] = {}
    if patch_base_items:
        assert base_index is not None
        blocked_paths = quarantined_base_paths(base_index, poecurrency_quality.get("quarantined_unpriced", []))
        for source in source_order:
            prices, _source_divine = source_price_sets.get(
                source, ({}, Decimal("0"))
            )
            if not prices:
                continue
            source_rows, source_missing = match_base_items(
                prices,
                base_index,
                prefer_localized=(
                    args.price_source == "poecurrency-cn"
                    and source in {"poecurrency-cn", "poedb-economy"}
                ),
            )
            if source == "poecurrency-cn" and not source_rows:
                raise ValueError("国服行情未匹配任何本地物品，已停止生成以免把国际服补价当作本服主价。")
            if source != "poecurrency-cn" and blocked_paths:
                source_rows = [row for row in source_rows if row["metadata_path"] not in blocked_paths]
            source_matched_items[source] = len(source_rows)
            missing.extend(source_missing)
            if not rows:
                rows = source_rows
                source_rows_added[source] = len(source_rows)
                continue
            rows, added = merge_fallback_rows(rows, source_rows)
            source_rows_added[source] = added
            fallback_rows_added_by_source[source] = added
            fallback_rows_added += added

        deduped_missing: dict[tuple[str, str, str], dict[str, str]] = {}
        for item in missing:
            key = (
                item.get("api_id", ""),
                item.get("en_name", ""),
                item.get("reason", ""),
            )
            deduped_missing[key] = item
        missing = list(deduped_missing.values())
        if len(base_pairs) >= 100 and len(rows) < 10:
            raise ValueError(
                f"POE1 local match gate failed: matched={len(rows)}, base_items={len(base_pairs)}"
            )
        if not rows:
            raise ValueError("POE1 price source did not match any local BaseItemTypes rows")

    prices_csv = args.out_dir / "prices.csv"
    matched_csv = args.out_dir / "matched_prices_detail.csv"
    missing_csv = args.out_dir / "missing_prices.csv"
    shared.write_csv(prices_csv, rows, ["metadata_path", "name", "price", "new_name"])
    shared.write_csv(
        matched_csv,
        rows,
        [
            "metadata_path",
            "name",
            "price",
            "new_name",
            "en_name",
            "localized_name",
            "api_id",
            "price_chaos",
            "source_pair",
        ],
    )
    shared.write_csv(
        missing_csv,
        missing,
        ["api_id", "en_name", "localized_name", "reason"],
    )

    output_zip = args.output_zip or (args.out_dir / "POE1物价补丁.zip")
    report = args.report or (args.out_dir / "price_patch.report.json")
    unique_rows: list[dict[str, str]] = []
    unique_missing: list[dict[str, str]] = []
    unique_words_available = 0
    unique_words_patched = 0
    feature_degradations: list[dict[str, str]] = []
    same_season = args.league_is_current == "true" and args.preserve_unmatched
    # Ninja is also a regular supplement for CN currency. Losing that feed
    # must not clear previously verified prices or replace the last full cache.
    # Optional feeds may not cover a league at all. Only count their failure
    # when they actually provided items on a previous successful build.
    lost_sources = [
        source for source in args.previous_base_source
        if patch_base_items and source in args.fallback_price_sources and (
            source in errors or (source in results and results[source][0].get("status") == "partial")
        )
    ]
    partial = bool(
        primary_status in {"partial", "fallback"} or lost_sources or
        (use_international and ("poe-ninja" in errors or ninja_raw.get("status") == "partial"))
    )
    if not args.no_build_patch:
        if not args.game_path:
            raise SystemExit("--game-path is required when building a POE1 patch")
        words_game_path = args.words_game_path or derive_words_game_path(args.game_path)
        # A partial refresh can need the previous prices. Never compact away
        # those rows until a full new market snapshot is available.
        inputs = {} if partial and same_season else compact_price_inputs(args, words_game_path)
        progress("生成 POE1 BaseItemTypes C/D 补丁")
        run_base_patch_builder(
            patch_script=args.patch_script,
            source=args.tc_baseitems,
            prices_csv=prices_csv,
            output_zip=output_zip,
            report=report,
            mode=args.mode,
            patched_dat=args.patched_dat,
            game_path=args.game_path,
            preserve_unmatched=patch_base_items and same_season and partial,
            color_thresholds=base_colors,
            source_data=inputs.get("baseitems"),
            published_zip=args.published_zip,
        )

        if words_game_path and args.tc_words.exists():
            patched_words = args.patched_words or (args.out_dir / "words.patched.datc64")
            try:
                if patch_unique_words:
                    if not has_unique_prices:
                        raise ValueError(unique_error)
                    if not args.en_words.is_file():
                        raise ValueError("缺少本轮提取的英文 Words.datc64")
                    unique_names = load_all_word_names(args.en_words, args.tc_words)
                    unique_words_available = len(unique_names)
                    unique_observations = to_shared_unique_observations(ninja_prices)
                    unique_words_patched, raw_rows, raw_missing = shared.patch_unique_word_prices(
                        tc_words_path=args.tc_words,
                        unique_names=unique_names,
                        prices=unique_observations,
                        patched_words=patched_words,
                        label_mode=args.unique_price_label_mode,
                        poe1=True,
                        color_thresholds=unique_colors,
                        preserve_unmatched=same_season and ninja_raw.get("status") == "partial",
                        source_data=inputs.get("words"),
                    )
                    unique_missing = convert_unique_report_rows(raw_missing)
                    if not unique_words_patched:
                        raise ValueError("本轮传奇行情未匹配任何本地 Words 名称")
                    unique_rows = convert_unique_report_rows(raw_rows)
                else:
                    cleaned = shared.clean_word_price_labels_file(
                        args.tc_words, patched_words, source_data=inputs.get("words")
                    )
                    unique_rows = convert_unique_report_rows(cleaned)
            except Exception as exc:
                if args.strict_feature_cleanup or not patch_base_items or not patch_unique_words:
                    raise
                if same_season:
                    shared.atomic_write_bytes(patched_words, args.tc_words.read_bytes())
                else:
                    cleaned = shared.clean_word_price_labels_file(args.tc_words, patched_words)
                    unique_rows = convert_unique_report_rows(cleaned)
                feature_degradations.append({
                    "feature": "unique-words",
                    "status": "preserved" if same_season else "unavailable",
                    "reason": f"{type(exc).__name__}: {exc}",
                })
            shared.upsert_zip_entry(output_zip, words_game_path, patched_words.read_bytes())
        elif patch_unique_words:
            if not patch_base_items:
                raise ValueError("缺少本地化 POE1 Words.datc64，无法单独更新传奇。")
            feature_degradations.append({
                "feature": "unique-words", "status": "unavailable",
                "reason": "缺少本地化 POE1 Words.datc64",
            })
    for issue in feature_degradations:
        progress(f"传奇价格未更新：{issue['reason']}")
    if feature_degradations:
        unique_colors = None

    shared.write_csv(
        args.out_dir / "unique_word_prices_detail.csv",
        unique_rows,
        [
            "words_row_index",
            "en_name",
            "old_name",
            "new_name",
            "price",
            "api_id",
            "price_chaos",
            "source_pair",
            "status",
            "reason",
        ],
    )
    shared.write_csv(
        args.out_dir / "missing_unique_word_prices.csv",
        unique_missing,
        ["api_id", "en_name", "reason"],
    )

    variant_rows = ninja_raw.get("variant_rows", [])
    shared.write_csv(args.out_dir / "poe_ninja_variant_quotes.csv", variant_rows,
                     ["league", "category", "item_id", "name", "variant", "price_chaos", "status"])
    statuses = {}
    for source, (prices, _) in source_price_sets.items():
        status = "disabled"
        if source in errors:
            status = "failed"
        elif source in results:
            status = "ok" if source == "poecurrency-cn" else results[source][0]["status"]
        statuses[source] = {"status": status, "prices": len(prices), "error": errors.get(source, "")}
    metrics = client.request_metrics()
    summary = {
        "game_version": "poe1",
        "colorize_price": bool(base_colors or unique_colors),
        "price_palette": args.price_palette if base_colors or unique_colors else None,
        "color_thresholds": base_colors.to_report_dict() if base_colors else None,
        "unique_color_thresholds": unique_colors.to_report_dict() if unique_colors else None,
        "local_base_price_coverage": shared.write_local_price_coverage(args.out_dir, base_pairs, rows, patch_base_items),
        "international_variant_quotes": sum(r["status"] == "quoted" for r in variant_rows),
        "price_source": args.price_source,
        "primary_source_used": primary_source_used,
        "primary_source_status": primary_status,
        "partial_prices": partial,
        "lost_supplement_sources": lost_sources,
        "primary_source_warning": primary_warning,
        "fallback_price_sources": args.fallback_price_sources,
        "patch_scope": args.patch_scope,
        "league": league,
        "league_is_current": args.league_is_current == "true",
        "league_selection_source": league_source,
        "league_warnings": league_warnings,
        "base_currency": "Chaos Orb",
        "divine_price_chaos": str(divine_chaos),
        "display_units": ["C", "D"],
        "source_prices": len(primary_prices),
        "ninja_prices": len(ninja_prices),
        "poe2scout_prices": len(scout_prices),
        "poedb_prices": len(poedb_prices),
        "poecurrency_prices": len(poecurrency_prices),
        "matched_items": len(rows),
        "missing_items": len(missing),
        "fallback_matched_items": fallback_rows_added,
        "fallback_matched_items_by_source": fallback_rows_added_by_source,
        "source_matched_items": source_matched_items,
        "source_rows_added": source_rows_added,
        "unique_words_available": unique_words_available,
        "unique_words_patched": unique_words_patched,
        "missing_unique_word_prices": len(unique_missing),
        "unique_price_label_mode": args.unique_price_label_mode,
        "poecurrency_quality": poecurrency_quality,
        "poe_ninja_status": statuses["poe-ninja"]["status"],
        "poe_ninja_error": errors.get("poe-ninja", ""),
        "poe2scout_status": statuses["poe2scout"]["status"],
        "poe2scout_error": errors.get("poe2scout", ""),
        "poedb_status": statuses["poedb-economy"]["status"],
        "poedb_error": errors.get("poedb-economy", ""),
        "poecurrency_error": errors.get("poecurrency-cn", ""),
        "source_statuses": statuses,
        "feature_degradations": feature_degradations,
        "http_request_count": len(metrics),
        "http_requests": metrics,
    }
    (args.out_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    progress(f"POE1 已匹配通货与底材 {len(rows)} 项，传奇 {unique_words_patched} 项，"
             f"共 {len(metrics)} 次行情请求。")
    if not args.published_zip:
        print(f"summary: {args.out_dir / 'summary.json'}")
        print(f"prices: {prices_csv}")
        if not args.no_build_patch:
            print(f"patch: {output_zip}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
