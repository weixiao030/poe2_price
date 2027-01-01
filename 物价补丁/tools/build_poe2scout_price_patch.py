#!/usr/bin/env python3
"""
Fetch POE2 market prices and build a PoE2 item-name price patch.

Network fetching uses the Python standard library + ThreadPoolExecutor with
retry/backoff. Playwright is only useful for discovering the endpoints; this
script performs the real data collection.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import html
import json
import math
import os
import re
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import zipfile
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any


if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from poe2_price_labels import PRICE_TEXT_RE, UNIQUE_SUFFIX_PRICE_RE, strip_existing_price, format_unique_price_name
from poe2_name_price_patch import (
    DEFAULT_PALETTE, PriceColorThresholds, append_utf16le_string, compute_price_color_thresholds,
    format_colored_price, parse_price_palette,
    is_display_name, read_utf16le_z, replace_file_with_retry, safe_unlink,
)
from price_sources.league import resolve_current_leagues, resolve_scout_league_value
from price_sources.health import (
    evaluate_source_health,
    failed_source_health,
    skipped_source_health,
)
from price_sources.http_client import (
    DEFAULT_REQUEST_TIME_BUDGET,
    HTTP_READ_CHUNK_SIZE,
    MAX_HTTP_RESPONSE_BYTES,
    HttpResponse,
    RequestDeadlineExceeded,
    RetryingRequests,
    compact_text,
)
from price_sources.market_calibration import (
    InternationalReferences, MarketQuote, calibrate_market, index_references,
)
from price_sources.models import BaseItemPair, PriceObservation, PriceSourceResult
from price_sources.poecurrency_books import (
    Book, BookReview, book_messages, domestic_chaos_rate, domestic_rate, fetch_books, prepare_quote,
)
from price_sources.poecurrency_pricing import (
    QuoteUnitState,
    has_error as cn_has_error,
    positive as cn_positive,
    ratio as cn_ratio,
    select_price as select_cn_price,
)

_PROGRESS_LOCK = threading.Lock()


def progress(message: str) -> None:
    with _PROGRESS_LOCK:
        print(f"[进度] {message}", flush=True)


DEFAULT_SCOUT_API = "https://api.poe2scout.com"
DEFAULT_POECURRENCY_SUMMARY_API = "https://poecurrency.top/api/summary?version=2"
DEFAULT_POE_NINJA_CURRENCY_URL = "https://poe.ninja/poe2/economy/runesofaldur/currency"
DEFAULT_POE_NINJA_UNIQUE_ARMOURS_URL = "https://poe.ninja/poe2/economy/forbiddenrites/unique-armours"
DEFAULT_POE_NINJA_API_URL = "https://poe.ninja/poe2/api/economy/exchange/current/overview"
DEFAULT_POE_NINJA_ITEM_API_URL = "https://poe.ninja/poe2/api/economy/stash/current/item/overview"
DEFAULT_POE_NINJA_LEAGUE = "Runes of Aldur"
DEFAULT_POE2DB_ECONOMY_US_URL = "https://poe2db.tw/Economy"
DEFAULT_POE2DB_ECONOMY_CN_URL = "https://poe2db.tw/cn/Economy"
DEFAULT_LEAGUE = "runes"
PRICE_SOURCES = ("auto", "poe-ninja", "poe2scout", "poecurrency-cn")
FALLBACK_PRICE_SOURCES = ("poe-ninja", "poe2db-economy")
CN_REFERENCE_SOURCES = ("poe2scout", "poe-ninja", "poe2db-economy", "none")
PATCH_SCOPES = ("all", "currency", "uniques", "none")
PATCH_ROOT = SCRIPT_DIR.parent
DEFAULT_EN_BASEITEMS = (
    PATCH_ROOT / "output" / "dat_files_latest" / "data" / "data_balance_baseitemtypes.datc64"
)
DEFAULT_TC_BASEITEMS = (
    PATCH_ROOT
    / "output"
    / "dat_files_latest"
    / "data"
    / "data_balance_simplified chinese_baseitemtypes.datc64"
)
DEFAULT_EN_WORDS = (
    PATCH_ROOT / "output" / "dat_files_latest" / "data" / "data_balance_words.datc64"
)
DEFAULT_TC_WORDS = (
    PATCH_ROOT
    / "output"
    / "dat_files_latest"
    / "data"
    / "data_balance_simplified chinese_words.datc64"
)
DEFAULT_UNIQUE_GOLD_PRICES = (
    PATCH_ROOT
    / "output"
    / "dat_files_latest"
    / "data"
    / "data_balance_uniquegoldprices.datc64"
)
DEFAULT_PATCH_SCRIPT = Path(__file__).with_name("poe2_name_price_patch.py")
DEFAULT_TABLET_API_BASE = "http://125.122.32.215:2083"
DEFAULT_POE_NINJA_PRECURSOR_TABLETS_API = "https://poe.ninja/poe2/api/economy/stash/current/item/overview"
DEFAULT_TABLET_TEMPLATE_IT = "metadata/items/toweraugments/toweraugment.it"
DEFAULT_TABLET_TEMPLATE_CSD = "data/statdescriptions/tablet_stat_descriptions.csd"
TABLET_RESOURCE_ROOT = "Metadata/Items/TowerAugments/Poe2Price"
TABLET_SLUGS = (
    "Breach_Tablet",
    "Expedition_Tablet",
    "Delirium_Tablet",
    "Ritual_Tablet",
    "Irradiated_Tablet",
    "Overseer_Tablet",
    "Abyss_Tablet",
    "Temple_Tablet",
)
TABLET_BASE_ALIASES = {
    "Breach": "Breach",
    "Expedition": "Expedition",
    "Delirium": "Delirium",
    "Ritual": "Ritual",
    "Irradiated": "Generic",
    "Overseer": "MapBoss",
    "Abyss": "Abyss",
    "Temple": "Incursion",
}
UNIQUE_MARKUP_PRICE_RE = rf"\[[^\]\r\n|]*{PRICE_TEXT_RE}[^\]\r\n|]*\|[^\]\r\n]+\]"
DEFAULT_UNIQUE_PRICE_LABEL_MODE = "markup"
UNIQUE_PRICE_LABEL_MODES = (
    DEFAULT_UNIQUE_PRICE_LABEL_MODE,
    "overlay",
    "newline",
    "off",
)
DISPLAY_NAME_FIELD_INDEX = 8
DEFAULT_UNIQUE_CATEGORIES = (
    "accessory",
    "armour",
    "flask",
    "jewel",
    "map",
    "weapon",
    "sanctum",
)
POE_NINJA_EXCHANGE_TYPES = (
    "Currency",
    "Fragments",
    "Abyss",
    "UncutGems",
    "LineageSupportGems",
    "Essences",
    "SoulCores",
    "Idols",
    "Runes",
    "Ritual",
    "Expedition",
    "Delirium",
    "Breach",
    "Verisium",
    "Forgemarks",
)
POE_NINJA_ITEM_TYPES = (
    "UniqueWeapons",
    "UniqueArmours",
    "UniqueAccessories",
    "UniqueFlasks",
    "UniqueCharms",
    "UniqueJewels",
    "UniqueSanctumRelics",
    "UniqueTablets",
)
# Cloudflare may challenge a burst of API calls from one client IP. Keep this
# separate from the local matching worker count so source requests stay gentle.
POE_NINJA_MAX_WORKERS = 8
SCOUT_TO_NINJA_CURRENCY = {
    "currency": "Currency",
    "fragments": "Fragments",
    "runes": "Runes",
    "essences": "Essences",
    "ultimatum": "SoulCores",
    "expedition": "Expedition",
    "ritual": "Ritual",
    "vaultkeys": "VaultKeys",
    "breach": "Breach",
    "abyss": "Abyss",
    "uncutgems": "UncutGems",
    "lineagesupportgems": "LineageSupportGems",
    "delirium": "Delirium",
    "incursion": "Incursion",
    "idol": "Idols",
    "verisium": "Verisium",
    "vaal": "Vaal",
}
WORDS_ROW_SIZE = 64
WORDS_EN_NAME_OFFSET = 4
WORDS_DISPLAY_NAME_OFFSET = 48
UNIQUE_GOLD_PRICES_ROW_SIZE = 20
CN_DIVINE_NAMES = ("神圣石", "神圣宝珠", "Divine Orb")
CN_EXALTED_NAMES = ("崇高石", "崇高宝珠", "Exalted Orb")
CN_CHAOS_NAMES = ("Chaos Orb", "混沌石", "混沌宝珠", "混沌寶珠")
CN_HIGH_VALUE_FALLBACK_THRESHOLD_DIVINE = Decimal("10")
CN_HIGH_VALUE_FALLBACK_MAX_RATIO = Decimal("5")


@dataclass(frozen=True)
class Poe2dbEconomyRow:
    key: str
    name: str
    wiki_slug: str
    left_key: str
    left_qty: Decimal
    right_qty: Decimal
    volume: Decimal


@dataclass(frozen=True)
class DatLayout:
    row_count: int
    row_size: int
    string_base: int


@dataclass(frozen=True)
class WordEntry:
    row_index: int
    en_name: str
    display_name: str
    display_offset: int
    display_pointer_pos: int


@dataclass(frozen=True)
class UniqueName:
    row_index: int
    en_name: str
    display_name: str
    en_display_name: str = ""


def skip_utf16le_zeroes(data: bytes, start: int) -> int:
    pos = start
    while pos + 1 < len(data) and data[pos] == 0 and data[pos + 1] == 0:
        pos += 2
    return pos


def detect_base_item_layout(data: bytes) -> DatLayout:
    if len(data) < 16:
        raise ValueError("BaseItemTypes.datc64 is too small")

    row_count = struct.unpack_from("<I", data, 0)[0]
    first_name_rel = struct.unpack_from("<I", data, 4)[0]
    marker = "Metadata/Items/".encode("utf-16-le")
    first_metadata = data.find(marker)
    if first_metadata < 0:
        raise ValueError("cannot find Metadata/Items marker in BaseItemTypes.datc64")

    string_base = first_metadata - first_name_rel
    row_bytes = string_base - 4
    if row_count <= 0 or string_base <= 4 or row_bytes % row_count != 0:
        raise ValueError("cannot detect BaseItemTypes row layout")

    row_size = row_bytes // row_count
    if row_size < DISPLAY_NAME_FIELD_INDEX * 4 + 4:
        raise ValueError(f"unexpected BaseItemTypes row size: {row_size}")

    return DatLayout(row_count=row_count, row_size=row_size, string_base=string_base)


def read_string_offset(data: bytes, layout: DatLayout, offset: int) -> str:
    absolute = layout.string_base + offset
    if offset < 0 or absolute + 1 >= len(data):
        raise ValueError(f"invalid string offset: 0x{offset:x}")
    text, _end = read_utf16le_z(data, absolute)
    return text


def detect_words_layout(data: bytes) -> DatLayout:
    if len(data) < 4 + WORDS_ROW_SIZE:
        raise ValueError("Words.datc64 is too small")
    row_count = struct.unpack_from("<I", data, 0)[0]
    string_base = 4 + row_count * WORDS_ROW_SIZE
    if row_count <= 0 or string_base >= len(data):
        raise ValueError("cannot detect Words.datc64 row layout")
    return DatLayout(
        row_count=row_count, row_size=WORDS_ROW_SIZE, string_base=string_base
    )


def read_words_row(data: bytes, layout: DatLayout, row_index: int) -> WordEntry | None:
    if row_index < 0 or row_index >= layout.row_count:
        return None
    row_start = 4 + row_index * layout.row_size
    try:
        en_offset = struct.unpack_from("<I", data, row_start + WORDS_EN_NAME_OFFSET)[0]
        display_pointer_pos = row_start + WORDS_DISPLAY_NAME_OFFSET
        display_offset = struct.unpack_from("<I", data, display_pointer_pos)[0]
        en_name = read_string_offset(data, layout, en_offset)
        display_name = read_string_offset(data, layout, display_offset)
    except (struct.error, ValueError):
        return None
    if not en_name or len(en_name) > 160 or (
        len(display_name) > 160 and len(strip_existing_price(display_name)) > 160
    ):
        return None
    return WordEntry(
        row_index=row_index,
        en_name=en_name,
        display_name=display_name,
        display_offset=display_offset,
        display_pointer_pos=display_pointer_pos,
    )


def inspect_words_price_labels(
    path: Path, *, include_identity: bool = False,
) -> dict[str, int | bool | str]:
    data = path.read_bytes()
    layout = detect_words_layout(data)
    readable_rows = 0
    patched_count = 0
    identity = hashlib.sha256() if include_identity else None
    for row_index in range(layout.row_count):
        entry = read_words_row(data, layout, row_index)
        if identity is not None:
            # The display pointer and unreachable strings can change with
            # every price refresh. Everything else in each row must agree.
            start = 4 + row_index * layout.row_size
            pointer = start + WORDS_DISPLAY_NAME_OFFSET
            identity.update(data[start:pointer])
            identity.update(data[pointer + 4:start + layout.row_size])
        if not entry:
            continue
        readable_rows += 1
        clean_name = strip_existing_price(entry.display_name)
        if clean_name != entry.display_name:
            patched_count += 1
        if identity is not None:
            identity.update(struct.pack("<I", row_index))
            identity.update(entry.en_name.encode("utf-8") + b"\0")
            identity.update(clean_name.encode("utf-8") + b"\0")
    minimum_readable = max(1, math.ceil(layout.row_count * 0.95))
    if readable_rows < minimum_readable:
        raise ValueError(
            "Words.datc64 live-row scan is incomplete: "
            f"readable={readable_rows}, minimum={minimum_readable}, rows={layout.row_count}"
        )
    result = {
        "row_count": layout.row_count,
        "readable_rows": readable_rows,
        "patched": patched_count > 0,
        "patched_count": patched_count,
    }
    if identity is not None:
        result["compatibility_sha256"] = identity.hexdigest()
        result["sha256"] = hashlib.sha256(data).hexdigest()
    return result


def words_look_price_patched(path: Path) -> bool:
    return bool(inspect_words_price_labels(path)["patched"])


def load_unique_names(
    unique_gold_prices_path: Path, en_words_path: Path, tc_words_path: Path
) -> dict[str, UniqueName]:
    unique_data = unique_gold_prices_path.read_bytes()
    en_words_data = en_words_path.read_bytes()
    tc_words_data = tc_words_path.read_bytes()
    en_layout = detect_words_layout(en_words_data)
    tc_layout = detect_words_layout(tc_words_data)
    row_count = struct.unpack_from("<I", unique_data, 0)[0]

    by_en_name: dict[str, UniqueName] = {}
    for row_index in range(row_count):
        row_start = 4 + row_index * UNIQUE_GOLD_PRICES_ROW_SIZE
        if row_start + 4 > len(unique_data):
            break
        words_row_index = struct.unpack_from("<I", unique_data, row_start)[0]
        en_entry = read_words_row(en_words_data, en_layout, words_row_index)
        tc_entry = read_words_row(tc_words_data, tc_layout, words_row_index)
        if not en_entry or not tc_entry:
            continue
        by_en_name[normalize_name(en_entry.en_name)] = UniqueName(
            row_index=words_row_index,
            en_name=en_entry.en_name,
            display_name=tc_entry.display_name,
            en_display_name=en_entry.display_name,
        )
    return by_en_name


def _unique_name_lookup(unique_names: dict[str, UniqueName]) -> dict[str, UniqueName]:
    """Resolve both Words internal en_name and current English display_name."""
    lookup = dict(unique_names)
    alias_rows: dict[str, set[int]] = {}
    alias_items: dict[str, UniqueName] = {}
    for unique in unique_names.values():
        en_display = unique.en_display_name.strip()
        if not en_display or en_display.casefold().startswith("[dnt]"):
            continue
        alias_key = normalize_name(en_display)
        if not alias_key or alias_key in lookup:
            continue
        alias_rows.setdefault(alias_key, set()).add(unique.row_index)
        alias_items[alias_key] = unique
    for alias_key, rows in alias_rows.items():
        if len(rows) == 1:
            lookup[alias_key] = alias_items[alias_key]
    return lookup


def _unique_lookup_keys(unique: UniqueName) -> tuple[str, ...]:
    keys: list[str] = []
    en_display = unique.en_display_name.strip()
    if en_display and not en_display.casefold().startswith("[dnt]"):
        alias_key = normalize_name(en_display)
        if alias_key:
            keys.append(alias_key)
    primary_key = normalize_name(unique.en_name)
    if primary_key and primary_key not in keys:
        keys.append(primary_key)
    return tuple(keys)


def set_words_display_name(
    output: bytearray, layout: DatLayout, entry: WordEntry, text: str
) -> None:
    if text == entry.display_name:
        return
    new_offset = append_utf16le_string(output, layout, text)
    struct.pack_into("<I", output, entry.display_pointer_pos, new_offset)


def clean_stale_unique_word_prices(
    data: bytes,
    layout: DatLayout,
    output: bytearray,
    unique_names: dict[str, UniqueName],
    skip_rows: set[int] | None = None,
) -> list[dict[str, str]]:
    skip_rows = skip_rows or set()
    cleaned: list[dict[str, str]] = []
    for unique in sorted(unique_names.values(), key=lambda item: item.row_index):
        if unique.row_index in skip_rows:
            continue
        entry = read_words_row(data, layout, unique.row_index)
        if not entry:
            continue
        base_name = strip_existing_price(entry.display_name)
        if base_name == entry.display_name:
            continue
        set_words_display_name(output, layout, entry, base_name)
        cleaned.append(
            {
                "words_row_index": str(unique.row_index),
                "en_name": unique.en_name,
                "old_name": entry.display_name,
                "new_name": base_name,
                "price": "",
                "api_id": "",
                "price_exalted": "",
                "source_pair": "existing-price-cleanup",
                "status": "cleaned",
                "reason": "removed stale unique price label",
            }
        )
    return cleaned


def clean_unique_word_prices_file(
    tc_words_path: Path,
    unique_names: dict[str, UniqueName],
    patched_words: Path,
) -> list[dict[str, str]]:
    data = tc_words_path.read_bytes()
    layout = detect_words_layout(data)
    output = bytearray(data)
    cleaned = clean_stale_unique_word_prices(data, layout, output, unique_names)
    if cleaned:
        atomic_write_bytes(patched_words, bytes(output))
    return cleaned


def clean_word_price_labels_file(
    tc_words_path: Path,
    patched_words: Path,
    *, source_data: bytes | None = None,
) -> list[dict[str, str]]:
    data = tc_words_path.read_bytes() if source_data is None else source_data
    layout = detect_words_layout(data)
    output = bytearray(data)
    cleaned = clean_all_word_prices(data, layout, output)
    atomic_write_bytes(patched_words, bytes(output))
    return cleaned


def clean_all_word_prices(
    data: bytes, layout: DatLayout, output: bytearray, *, skip_rows: set[int] | None = None,
) -> list[dict[str, str]]:
    cleaned: list[dict[str, str]] = []
    for row_index in range(layout.row_count):
        if skip_rows and row_index in skip_rows:
            continue
        entry = read_words_row(data, layout, row_index)
        if not entry:
            continue
        base_name = strip_existing_price(entry.display_name)
        if base_name == entry.display_name:
            continue
        set_words_display_name(output, layout, entry, base_name)
        cleaned.append(
            {
                "words_row_index": str(entry.row_index),
                "en_name": entry.en_name,
                "old_name": entry.display_name,
                "new_name": base_name,
                "price": "",
                "api_id": "",
                "price_exalted": "",
                "source_pair": "existing-price-cleanup",
                "status": "cleaned",
                "reason": ("removed stale unique price label" if skip_rows is not None
                           else "removed disabled unique price label"),
            }
        )
    return cleaned


def patch_unique_word_prices(
    tc_words_path: Path,
    unique_names: dict[str, UniqueName],
    prices: dict[str, PriceObservation],
    patched_words: Path,
    label_mode: str = DEFAULT_UNIQUE_PRICE_LABEL_MODE,
    excluded_names: set[str] | None = None,
    tablet_prices: dict[str, Any] | None = None,
    *,
    poe1: bool = False,
    color_thresholds: PriceColorThresholds | None = None,
    tablet_colors: PriceColorThresholds | None = None,
    preserve_unmatched: bool = False,
    source_data: bytes | None = None,
) -> tuple[int, list[dict[str, str]], list[dict[str, str]]]:
    if tablet_prices is not None:
        tablet_keys = {normalize_name(name) for name in tablet_prices}
        prices = {key: obs for key, obs in prices.items()
                  if normalize_name(obs.en_name) not in tablet_keys}
        for tablet in tablet_prices.values():
            if not tablet:
                continue
            key = 'unique:' + normalize_name(tablet['name_en'])
            prices[key] = PriceObservation(
                api_id=key, en_name=tablet['name_en'], category='UniqueTablets',
                price_exalted=Decimal(0), value_traded=Decimal(0),
                source_pair=tablet['trade_url'], display_price=tablet['price'],
                native_currency='divine', native_price=Decimal(tablet['amount']),
            )
    data = tc_words_path.read_bytes() if source_data is None else source_data
    layout = detect_words_layout(data)
    output = bytearray(data)
    patched_rows: set[int] = set()
    patched: list[dict[str, str]] = []
    missing: list[dict[str, str]] = []
    unique_lookup = _unique_name_lookup(unique_names)

    # Stable order keeps the append heap byte-identical across API reorderings.
    observations = (prices[key] for key in sorted(prices)) if poe1 else prices.values()
    for obs in observations:
        if not obs.api_id.startswith("unique:"):
            continue
        normalized = normalize_name(obs.en_name)
        if excluded_names and normalized in excluded_names:
            continue
        # POE1 uses Chaos here and explicitly displays positive sub-C quotes
        # as <1C. The POE2 1E visibility guard must not suppress those prices.
        if poe1:
            if not obs.display_price or obs.price_exalted <= 0:
                continue
        elif not has_name_price(obs):
            continue
        unique = unique_lookup.get(normalized)
        if not unique:
            missing.append(
                {
                    "api_id": obs.api_id,
                    "en_name": obs.en_name,
                    "reason": "not found in UniqueGoldPrices/Words",
                }
            )
            continue
        if unique.row_index in patched_rows:
            continue
        entry = read_words_row(data, layout, unique.row_index)
        if not entry:
            missing.append(
                {
                    "api_id": obs.api_id,
                    "en_name": obs.en_name,
                    "reason": "invalid target Words row",
                }
            )
            continue
        base_name = strip_existing_price(entry.display_name)
        colors = tablet_colors if obs.category == "UniqueTablets" and tablet_prices is not None else color_thresholds
        styled_price = format_colored_price(obs.display_price, colors) if colors else ""
        new_name = format_unique_price_name(
            base_name, obs.display_price, label_mode, styled_price=styled_price
        )
        set_words_display_name(output, layout, entry, new_name)
        patched_rows.add(unique.row_index)
        patched.append(
            {
                "words_row_index": str(unique.row_index),
                "en_name": obs.en_name,
                "old_name": entry.display_name,
                "new_name": new_name,
                "price": obs.display_price,
                "api_id": obs.api_id,
                "price_exalted": str(obs.price_exalted),
                "source_pair": obs.source_pair,
                "status": "patched",
                "reason": "",
            }
        )

    if poe1:
        # POE1 imports the entire Words table, including duplicate market
        # keys excluded from the lookup. Clean their old prices on rollover.
        cleaned = [] if preserve_unmatched else clean_all_word_prices(
            data, layout, output, skip_rows=patched_rows
        )
    else:
        cleaned = clean_stale_unique_word_prices(
            data, layout, output, unique_names, skip_rows=patched_rows
        )
    if patched or cleaned:
        atomic_write_bytes(patched_words, bytes(output))
    return len(patched), patched + cleaned, missing


def add_cn_unique_references(target: dict[str, PriceObservation], source: str,
                             prices: dict[str, PriceObservation]) -> None:
    """Use explicitly enabled international feeds only for missing CN names."""
    if source not in {"poe2scout", "poe-ninja"}:
        return
    by_name: dict[str, list[PriceObservation]] = {}
    for obs in prices.values():
        if obs.api_id.startswith("unique:") and has_name_price(obs):
            by_name.setdefault("unique:" + normalize_name(obs.en_name), []).append(obs)
    for name, candidates in by_name.items():
        # A Words entry has no variant slot. Do not arbitrarily pick a roll.
        if len(candidates) != 1:
            continue
        obs = candidates[0]
        target.setdefault(name, replace(obs, source_metadata={**obs.source_metadata,
                                                              "cn_reference_source": source}))


def patch_unique_word_prices_with_cn_fallback(
    tc_words_path: Path,
    unique_names: dict[str, UniqueName],
    primary_prices: dict[str, PriceObservation],
    fallback_prices: dict[str, PriceObservation],
    patched_words: Path,
    label_mode: str = DEFAULT_UNIQUE_PRICE_LABEL_MODE,
    tablet_prices: dict[str, Any] | None = None,
    excluded_names: set[str] | None = None,
    quarantined_names: set[str] | None = None,
    color_thresholds: PriceColorThresholds | None = None,
    tablet_colors: PriceColorThresholds | None = None,
) -> tuple[int, list[dict[str, str]], list[dict[str, str]], int]:
    data = tc_words_path.read_bytes()
    layout = detect_words_layout(data)
    output = bytearray(data)
    patched_rows: set[int] = set()
    patched: list[dict[str, str]] = []
    missing: list[dict[str, str]] = []
    fallback_count = 0

    unique_entries = sorted(
        unique_names.values(), key=lambda item: strip_existing_price(item.display_name)
    )
    for unique in unique_entries:
        lookup_keys = _unique_lookup_keys(unique)
        if any(key in (excluded_names or set()) for key in lookup_keys):
            continue
        if unique.row_index in patched_rows:
            continue
        market_name = strip_existing_price(unique.display_name)
        tablet_key = next(
            (name.casefold() for name in (unique.en_display_name, unique.en_name)
             if name and name.casefold() in (tablet_prices or {})),
            "",
        )
        tablet = (tablet_prices or {}).get(tablet_key) if tablet_key else None
        if tablet_key and not tablet:
            missing.append({'api_id': 'cn-whole-tablets:' + unique.en_name.replace(' ', '_'),
                            'en_name': unique.en_name, 'reason': '国服整件碑牌没有有效挂牌样本'})
            continue
        obs = primary_prices.get(poecurrency_api_id(market_name))
        source = "poecurrency-cn"
        # A domestic quote below the display threshold is still a quote.
        if not tablet and obs is None and poecurrency_api_id(market_name) in (quarantined_names or set()):
            missing.append({"api_id": poecurrency_api_id(market_name), "en_name": unique.en_name,
                            "reason": "domestic OCR quote quarantined"})
            continue
        if not tablet and obs is None:
            for key in lookup_keys:
                obs = fallback_prices.get(f"unique:{key}")
                if obs is not None:
                    break
            source = (obs.source_metadata.get("cn_reference_source", "poe2scout") + "-fallback") if obs else ""
        if not tablet and (not obs or not has_name_price(obs)):
            missing.append(
                {
                    "api_id": f"cn:{normalize_market_name(market_name)}",
                    "en_name": unique.en_name,
                    "reason": ("domestic quote below display threshold" if obs and source == "poecurrency-cn"
                               else "no usable domestic quote or unambiguous quote from enabled international references"),
                }
            )
            continue

        price = tablet['price'] if tablet else obs.display_price
        api_id = 'cn-whole-tablets:' + tablet['id'] if tablet else obs.api_id
        if tablet:
            source = 'cn-whole-tablets'
        source_pair = tablet['trade_url'] if tablet else obs.source_pair
        entry = read_words_row(data, layout, unique.row_index)
        if not entry:
            missing.append(
                {
                    "api_id": api_id,
                    "en_name": unique.en_name,
                    "reason": "invalid target Words row",
                }
            )
            continue
        base_name = strip_existing_price(entry.display_name)
        colors = tablet_colors if tablet else color_thresholds
        new_name = format_unique_price_name(
            base_name, price, label_mode, styled_price=format_colored_price(price, colors) if colors else ""
        )
        set_words_display_name(output, layout, entry, new_name)
        patched_rows.add(unique.row_index)
        if not tablet and source.endswith("-fallback"):
            fallback_count += 1
        patched.append(
            {
                "words_row_index": str(unique.row_index),
                "en_name": unique.en_name,
                "old_name": entry.display_name,
                "new_name": new_name,
                "price": price,
                "api_id": api_id,
                "price_exalted": "" if tablet else str(obs.price_exalted),
                "source_pair": f"{source_pair}; source={source}",
                "status": "patched",
                "reason": "",
            }
        )

    cleaned = clean_stale_unique_word_prices(
        data, layout, output, unique_names, skip_rows=patched_rows
    )
    if patched or cleaned:
        atomic_write_bytes(patched_words, bytes(output))
    return len(patched), patched + cleaned, missing, fallback_count


def list_unique_word_price_candidates(
    unique_names: dict[str, UniqueName],
    prices: dict[str, PriceObservation],
    reason: str,
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    rows: list[dict[str, str]] = []
    missing: list[dict[str, str]] = []
    seen_rows: set[int] = set()
    unique_lookup = _unique_name_lookup(unique_names)

    for obs in prices.values():
        if not obs.api_id.startswith("unique:"):
            continue
        if not has_name_price(obs):
            continue
        unique = unique_lookup.get(normalize_name(obs.en_name))
        if not unique:
            missing.append(
                {
                    "api_id": obs.api_id,
                    "en_name": obs.en_name,
                    "reason": "not found in UniqueGoldPrices/Words",
                }
            )
            continue
        if unique.row_index in seen_rows:
            continue
        seen_rows.add(unique.row_index)
        rows.append(
            {
                "words_row_index": str(unique.row_index),
                "en_name": obs.en_name,
                "old_name": "",
                "new_name": "",
                "price": obs.display_price,
                "api_id": obs.api_id,
                "price_exalted": str(obs.price_exalted),
                "source_pair": obs.source_pair,
                "status": "skipped",
                "reason": reason,
            }
        )

    return rows, missing


def atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(
        prefix=f".{path.name}.new-", suffix=".tmp", dir=path.parent
    )
    os.close(handle)
    temp_path = Path(temp_name)
    try:
        temp_path.write_bytes(data)
        replace_file_with_retry(temp_path, path)
    finally:
        safe_unlink(temp_path)


def upsert_zip_entry(zip_path: Path, entry_name: str, data: bytes) -> None:
    entry_name = entry_name.replace("\\", "/")
    entry_key = entry_name.casefold()
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    existing: list[tuple[zipfile.ZipInfo, bytes]] = []
    if zip_path.exists():
        with zipfile.ZipFile(zip_path, "r") as zf:
            for info in zf.infolist():
                if info.filename.replace("\\", "/").casefold() != entry_key:
                    existing.append((info, zf.read(info.filename)))
    handle, temp_name = tempfile.mkstemp(
        prefix=f".{zip_path.name}.new-", suffix=".zip", dir=zip_path.parent
    )
    os.close(handle)
    temp_path = Path(temp_name)
    try:
        with zipfile.ZipFile(temp_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for info, content in existing:
                zf.writestr(info, content)
            zf.writestr(entry_name, data)
        with zipfile.ZipFile(temp_path, "r") as zf:
            if zf.testzip() is not None:
                raise ValueError(f"generated patch zip failed CRC validation: {temp_path}")
        replace_file_with_retry(temp_path, zip_path)
    finally:
        safe_unlink(temp_path)


def scan_base_items(path: Path) -> dict[str, str]:
    data = path.read_bytes()
    layout = detect_base_item_layout(data)
    items: dict[str, str] = {}

    for row_index in range(layout.row_count):
        row_start = 4 + row_index * layout.row_size
        try:
            metadata_offset = struct.unpack_from("<I", data, row_start)[0]
            name_offset = struct.unpack_from(
                "<I", data, row_start + DISPLAY_NAME_FIELD_INDEX * 4
            )[0]
            metadata_path = read_string_offset(data, layout, metadata_offset)
            name = read_string_offset(data, layout, name_offset)
        except (struct.error, ValueError):
            continue
        if metadata_path.startswith("Metadata/Items/") and is_display_name(name):
            items[metadata_path] = name
    return items


def load_base_item_pairs(en_path: Path, tc_path: Path) -> list[BaseItemPair]:
    en = scan_base_items(en_path)
    tc = en if en_path == tc_path else scan_base_items(tc_path)
    pairs = []
    for metadata_path, en_name in en.items():
        tc_name = tc.get(metadata_path)
        if tc_name:
            pairs.append(BaseItemPair(metadata_path, en_name, tc_name))
    return pairs


def load_localized_base_item_pairs(tc_path: Path) -> list[BaseItemPair]:
    tc = scan_base_items(tc_path)
    return [
        BaseItemPair(metadata_path, "", tc_name)
        for metadata_path, tc_name in tc.items()
        if tc_name
    ]


def normalize_name(value: str) -> str:
    value = html.unescape(value).lower()
    value = value.replace("’", "'")
    value = re.sub(r"[^a-z0-9]+", "", value)
    return value


def slug_candidates(en_name: str) -> list[str]:
    cleaned = html.unescape(en_name).replace("’", "'")
    candidates = []
    forms = [
        cleaned,
        cleaned.replace("'", ""),
        cleaned.replace("'", "_"),
        cleaned.replace("-", "_"),
        cleaned.replace("'", "").replace("-", "_"),
    ]
    for form in forms:
        slug = re.sub(r"\s+", "_", form.strip())
        slug = urllib.parse.quote(slug, safe="_")
        if slug and slug not in candidates:
            candidates.append(slug)
    return candidates


def parse_poe2db_title(text: str) -> str | None:
    match = re.search(r"<title>(.*?)</title>", text, flags=re.I | re.S)
    if not match:
        return None
    title = html.unescape(re.sub(r"\s+", " ", match.group(1))).strip()
    for sep in [" - PoE2DB", " - 流亡2編年史"]:
        if sep in title:
            return title.split(sep, 1)[0].strip()
    return title or None


def fetch_poe2db_translation(
    client: RetryingRequests, en_name: str, max_slug_attempts: int = 6
) -> str | None:
    for slug in slug_candidates(en_name)[:max_slug_attempts]:
        try:
            us = client.get(f"https://poe2db.tw/us/{slug}")
            if us.status_code == 404 or not parse_poe2db_title(us.text):
                continue
            tw = client.get(f"https://poe2db.tw/tw/{slug}")
            if tw.status_code == 404:
                continue
            tw_title = parse_poe2db_title(tw.text)
            if tw_title:
                return tw_title
        except Exception:
            continue
    return None


def strip_html_tags(text: str) -> str:
    text = re.sub(r"<script\b.*?</script>", "", text, flags=re.I | re.S)
    text = re.sub(r"<style\b.*?</style>", "", text, flags=re.I | re.S)
    return html.unescape(re.sub(r"<[^>]+>", " ", text)).strip()


def clean_cell_text(text: str) -> str:
    return re.sub(r"\s+", " ", strip_html_tags(text)).strip()


def economy_href_key(href: str) -> str:
    href = html.unescape(href or "").strip()
    name = href.rsplit("/", 1)[-1].split("?", 1)[0].split("#", 1)[0]
    if name.startswith("Economy_"):
        return name[len("Economy_") :].lower()
    return name.lower()


def poe2db_economy_page_name(href: str) -> str:
    href = html.unescape(href or "").strip()
    parsed = urllib.parse.urlparse(href)
    path = parsed.path or href
    return path.rsplit("/", 1)[-1].split("?", 1)[0].split("#", 1)[0]


def discover_poe2db_economy_category_pages(text: str) -> list[str]:
    search_space = re.split(r"<table\b", text, maxsplit=1, flags=re.I)[0]
    pages: list[str] = []
    for href in re.findall(r'<a\b[^>]*href=["\']([^"\']+)["\']', search_space, flags=re.I):
        page = poe2db_economy_page_name(href)
        if not re.fullmatch(r"Economy_[A-Z][A-Za-z0-9_'-]*", page):
            continue
        if page not in pages:
            pages.append(page)
    return pages


def poe2db_economy_category_url(base_url: str, page: str) -> str:
    return urllib.parse.urljoin(base_url, page)


def poe2db_economy_initial_pages(url: str) -> set[str]:
    page = poe2db_economy_page_name(url) or "Economy"
    pages = {page}
    if page == "Economy":
        pages.add("Economy_Currency")
    return pages


def poe_ninja_api_url_from_page(page_url: str, api_url: str, league: str) -> str:
    if "?" in page_url and "/api/" in page_url:
        return page_url
    query = urllib.parse.urlencode({"league": league, "type": "Currency"})
    return f"{api_url}?{query}"


def poe_ninja_api_url(api_url: str, league: str, item_type: str) -> str:
    query = urllib.parse.urlencode({"league": league, "type": item_type})
    return f"{api_url}?{query}"


def poe_ninja_unique_armours_api_url(
    page_url: str, item_api_url: str, league: str
) -> str:
    """Resolve the configured UniqueArmours page to its JSON endpoint.

    The page URL remains the user-facing configuration, while the request
    always uses the runtime-selected league instead of pinning to its slug.
    """

    if "?" in page_url and "/api/" in page_url:
        return page_url
    return poe_ninja_api_url(item_api_url, league, "UniqueArmours")


def decimal_from_text(text: str) -> Decimal:
    match = re.search(r"\d+(?:\.\d+)?", text.replace(",", ""))
    if not match:
        return Decimal("0")
    try:
        parsed = Decimal(match.group(0))
        return parsed if parsed.is_finite() and -18 <= parsed.adjusted() <= 18 else Decimal("0")
    except InvalidOperation:
        return Decimal("0")


POE2DB_SINGLE_LINK_MARKER = "__POE2DB_REFERENCE_LINK__"
POE2DB_SIGNED_NUMBER_RE = r"(?<![\w.])-?[0-9][0-9,]*(?:\.[0-9]+)?"


def parse_poe2db_single_link_value(
    value_cell: str,
    row_key: str,
    value_links: list[str],
    allowed_references: frozenset[str] = frozenset({"divine", "exalted"}),
) -> tuple[str, Decimal, Decimal] | None:
    """Parse the strict one-link Poe2DB variant without guessing currencies.

    Poe2DB occasionally renders the item side as its plain-text Economy slug
    instead of a second anchor.  The remaining anchor must identify a supported
    reference currency, and the unlinked slug must exactly identify this row.
    Quantities are normalized so the reference currency is always the left side.
    """

    if len(value_links) != 1:
        return None
    reference_key = economy_href_key(value_links[0])
    if reference_key not in allowed_references:
        return None

    anchor_match = re.search(
        r'<a\b[^>]*href="Economy_[^"]+"[^>]*>.*?</a>',
        value_cell,
        flags=re.I | re.S,
    )
    if not anchor_match:
        return None

    marked_cell = (
        value_cell[: anchor_match.start()]
        + f" {POE2DB_SINGLE_LINK_MARKER} "
        + value_cell[anchor_match.end() :]
    )
    visible = clean_cell_text(marked_cell)
    number_matches = list(re.finditer(POE2DB_SIGNED_NUMBER_RE, visible))
    if len(number_matches) != 2:
        return None

    quantities = [Decimal(match.group(0).replace(",", "")) for match in number_matches]
    if any(quantity <= 0 for quantity in quantities):
        return None

    marker_pos = visible.find(POE2DB_SINGLE_LINK_MARKER)
    if marker_pos < 0:
        return None

    residual = visible.replace(POE2DB_SINGLE_LINK_MARKER, " ")
    residual = re.sub(POE2DB_SIGNED_NUMBER_RE, " ", residual)
    residual = re.sub(r"[\s|:;/,=<>↔⇄⇆⇌⟷⟺·•]+", "", residual).lower()
    if residual != row_key.lower():
        return None

    first_number, second_number = number_matches
    if first_number.end() <= marker_pos < second_number.start():
        return reference_key, quantities[0], quantities[1]
    if second_number.end() <= marker_pos:
        return reference_key, quantities[1], quantities[0]
    return None


def parse_poe2db_economy_rows(
    text: str,
    *,
    allowed_references: frozenset[str] = frozenset({"divine", "exalted"}),
) -> dict[str, Poe2dbEconomyRow]:
    rows: dict[str, Poe2dbEconomyRow] = {}
    for tr_match in re.finditer(r"<tr\b[^>]*>(.*?)</tr>", text, flags=re.I | re.S):
        cells = re.findall(r"<td\b[^>]*>(.*?)</td>", tr_match.group(1), flags=re.I | re.S)
        if len(cells) < 4:
            continue

        name_cell = cells[0]
        value_cell = cells[1]
        name_match = re.search(
            r'<a\b[^>]*href="(Economy_[^"]+)"[^>]*>(.*?)</a>',
            name_cell,
            flags=re.I | re.S,
        )
        if not name_match:
            continue

        key = economy_href_key(name_match.group(1))
        name = clean_cell_text(name_match.group(2))
        wiki_match = re.search(
            r'<a\b[^>]*href="([^"]+)"[^>]*class="[^"]*\bborder\b[^"]*"',
            name_cell,
            flags=re.I | re.S,
        )
        wiki_slug = html.unescape(wiki_match.group(1)).strip() if wiki_match else ""
        value_links = re.findall(
            r'<a\b[^>]*href="(Economy_[^"]+)"',
            value_cell,
            flags=re.I | re.S,
        )
        numbers = re.findall(r"(?<![\w.])[0-9][0-9,]*(?:\.[0-9]+)?", clean_cell_text(value_cell))
        if len(value_links) >= 2 and len(numbers) >= 2:
            left_key = economy_href_key(value_links[0])
            left_qty = decimal_from_text(numbers[0])
            right_qty = decimal_from_text(numbers[1])
            if left_qty <= 0 or right_qty <= 0:
                continue
        else:
            single_link_value = parse_poe2db_single_link_value(
                value_cell, key, value_links, allowed_references=allowed_references
            )
            if single_link_value is None:
                continue
            left_key, left_qty, right_qty = single_link_value

        rows[key] = Poe2dbEconomyRow(
            key=key,
            name=name,
            wiki_slug=wiki_slug,
            left_key=left_key,
            left_qty=left_qty,
            right_qty=right_qty,
            volume=decimal_from_text(clean_cell_text(cells[3])),
        )
    return rows


def poe2db_divine_price_exalted(rows: dict[str, Poe2dbEconomyRow]) -> Decimal:
    exalted = rows.get("exalted")
    if exalted and exalted.left_key == "divine" and exalted.left_qty > 0:
        return exalted.right_qty / exalted.left_qty
    divine = rows.get("divine")
    if divine and divine.left_key == "exalted" and divine.right_qty > 0:
        return divine.left_qty / divine.right_qty
    raise ValueError("cannot determine Poe2DB Economy Divine/Exalted ratio")


def poe2db_row_price_exalted(row: Poe2dbEconomyRow, divine_exalted: Decimal) -> Decimal:
    left_price = row.left_qty / row.right_qty
    if row.left_key == "divine":
        return left_price * divine_exalted
    if row.left_key == "exalted":
        return left_price
    return Decimal("0")


def _market_workers(client, requested: int) -> int:
    return min(requested, 2) if getattr(client, "compatibility_mode", False) else requested


def build_poe2db_economy_prices(
    client: RetryingRequests, us_url: str, cn_url: str
) -> tuple[dict[str, Any], dict[str, PriceObservation]]:
    progress("Poe2DB Economy：读取分类入口页")
    us_html = client.get(us_url).text
    cn_html = client.get(cn_url).text
    us_initial_pages = poe2db_economy_initial_pages(us_url)
    cn_initial_pages = poe2db_economy_initial_pages(cn_url)
    category_pages = discover_poe2db_economy_category_pages(us_html)
    for page in discover_poe2db_economy_category_pages(cn_html):
        if page not in category_pages:
            category_pages.append(page)
    if not category_pages:
        category_pages = [poe2db_economy_page_name(us_url) or "Economy"]
    progress(f"Poe2DB Economy：发现 {len(category_pages)} 个分类页，开始抓取")

    us_rows: dict[str, Poe2dbEconomyRow] = {}
    cn_rows: dict[str, Poe2dbEconomyRow] = {}
    page_results: dict[
        str,
        tuple[dict[str, Poe2dbEconomyRow], dict[str, Poe2dbEconomyRow], dict[str, Any]],
    ] = {}

    def fetch_category(
        page: str,
    ) -> tuple[dict[str, Poe2dbEconomyRow], dict[str, Poe2dbEconomyRow], dict[str, Any]]:
        page_us_url = us_url if page in us_initial_pages else poe2db_economy_category_url(us_url, page)
        page_cn_url = cn_url if page in cn_initial_pages else poe2db_economy_category_url(cn_url, page)
        try:
            page_us_html = us_html if page in us_initial_pages else client.get(page_us_url).text
            page_cn_html = cn_html if page in cn_initial_pages else client.get(page_cn_url).text

            page_us_rows = parse_poe2db_economy_rows(page_us_html)
            page_cn_rows = parse_poe2db_economy_rows(page_cn_html)
            if not page_us_rows:
                raise ValueError("Poe2DB US Economy category table is empty")
            if not page_cn_rows:
                raise ValueError("Poe2DB CN Economy category table is empty")
            return (
                page_us_rows,
                page_cn_rows,
                {
                    "page": page,
                    "us_url": page_us_url,
                    "cn_url": page_cn_url,
                    "us_rows": len(page_us_rows),
                    "cn_rows": len(page_cn_rows),
                    "status": "ok",
                },
            )
        except Exception as exc:
            return (
                {},
                {},
                {
                    "page": page,
                    "us_url": page_us_url,
                    "cn_url": page_cn_url,
                    "us_rows": 0,
                    "cn_rows": 0,
                    "status": "failed",
                    "error": f"{type(exc).__name__}: {exc}",
                },
            )

    with ThreadPoolExecutor(max_workers=_market_workers(client, min(6, max(1, len(category_pages))))) as pool:
        futures = {pool.submit(fetch_category, page): page for page in category_pages}
        completed = 0
        for future in as_completed(futures):
            page = futures[future]
            page_results[page] = future.result()
            completed += 1
            _page_us_rows, _page_cn_rows, stat = page_results[page]
            if stat.get("status") == "ok":
                progress(
                    "Poe2DB Economy："
                    f"{completed}/{len(category_pages)} {page} 完成 "
                    f"(国际 {stat.get('us_rows', 0)}，国服 {stat.get('cn_rows', 0)})"
                )
            else:
                progress(f"Poe2DB Economy：{completed}/{len(category_pages)} {page} 失败")

    page_stats: list[dict[str, Any]] = []
    for page in category_pages:
        page_us_rows, page_cn_rows, stat = page_results[page]
        us_rows.update(page_us_rows)
        cn_rows.update(page_cn_rows)
        page_stats.append(stat)

    failed_pages = [stat for stat in page_stats if stat.get("status") != "ok"]
    core_page = (
        "Economy_Currency"
        if "Economy_Currency" in category_pages
        else (poe2db_economy_page_name(us_url) or "Economy")
    )
    core_failures = [stat for stat in failed_pages if stat.get("page") == core_page]
    if core_failures:
        core_error = str(core_failures[0].get("error") or "unknown error")
        raise ValueError(f"Poe2DB Economy core category {core_page} failed: {core_error}")

    if not us_rows:
        raise ValueError("Poe2DB US Economy table is empty")
    if not cn_rows:
        raise ValueError("Poe2DB CN Economy table is empty")

    divine_exalted = poe2db_divine_price_exalted(us_rows)
    best: dict[str, PriceObservation] = {}
    for key, us_row in us_rows.items():
        cn_row = cn_rows.get(key)
        if not cn_row:
            continue
        if key == "divine":
            price_exalted = divine_exalted
        elif key == "exalted":
            price_exalted = Decimal("1")
        else:
            price_exalted = poe2db_row_price_exalted(us_row, divine_exalted)
        if price_exalted <= 0:
            continue
        api_id = key if key in {"divine", "exalted"} else f"poe2db:{key}"
        best[api_id] = PriceObservation(
            api_id=api_id,
            en_name=cn_row.name,
            category="poe2db-economy",
            price_exalted=price_exalted,
            value_traded=us_row.volume,
            source_pair=(
                f"Poe2DB Economy/{us_row.name}; "
                f"wiki={us_row.wiki_slug}; value={us_row.left_qty}/{us_row.right_qty} {us_row.left_key}"
            ),
        )

    failed_names = [str(stat.get("page")) for stat in failed_pages]
    source_status = "partial" if failed_names else "ok"
    warning = (
        "Poe2DB Economy optional categories failed: " + ", ".join(failed_names)
        if failed_names
        else ""
    )
    if warning:
        progress(f"Poe2DB Economy：部分分类失败，保留其余分类 ({', '.join(failed_names)})")

    raw = {
        "source": "poe2db-economy",
        "status": source_status,
        "health_state": source_status,
        "warning": warning,
        "us_url": us_url,
        "cn_url": cn_url,
        "category_pages": category_pages,
        "category_count": len(category_pages),
        "discovered_categories": list(category_pages),
        "healthy_categories": [
            str(stat.get("page")) for stat in page_stats if stat.get("status") == "ok"
        ],
        "enabled_categories": list(category_pages),
        "failed_categories": failed_names,
        "category_page_stats": page_stats,
        "us_rows": len(us_rows),
        "cn_rows": len(cn_rows),
        "matched_rows": len(best),
        "divine_price_exalted": str(divine_exalted),
    }
    return raw, best


def build_poe_ninja_currency_prices(
    client: RetryingRequests,
    page_url: str,
    api_url: str,
    league: str,
    item_api_url: str | None = None,
    unique_armours_page_url: str | None = None,
) -> tuple[dict[str, Any], dict[str, PriceObservation]]:
    item_api_url = item_api_url or DEFAULT_POE_NINJA_ITEM_API_URL
    unique_armours_page_url = (
        unique_armours_page_url or DEFAULT_POE_NINJA_UNIQUE_ARMOURS_URL
    )
    source_specs = [
        ("exchange", item_type, poe_ninja_api_url(api_url, league, item_type))
        for item_type in POE_NINJA_EXCHANGE_TYPES
    ] + [
        (
            "item",
            item_type,
            (
                poe_ninja_unique_armours_api_url(
                    unique_armours_page_url, item_api_url, league
                )
                if item_type == "UniqueArmours"
                else poe_ninja_api_url(item_api_url, league, item_type)
            ),
        )
        for item_type in POE_NINJA_ITEM_TYPES
    ]
    if "?" in page_url and "/api/" in page_url:
        source_specs = [("exchange", "Currency", page_url)]

    progress(f"poe.ninja：开始抓取 {len(source_specs)} 个分类")
    payloads: dict[tuple[str, str], dict[str, Any]] = {}
    category_errors: dict[tuple[str, str], str] = {}
    with ThreadPoolExecutor(
        max_workers=_market_workers(client, min(POE_NINJA_MAX_WORKERS, len(source_specs)))
    ) as pool:
        futures = {
            pool.submit(
                getattr(client, "get_json_once", client.get_json)
                if item_type == "UniqueTablets" else client.get_json,
                source_url,
            ): (source_kind, item_type, source_url)
            for source_kind, item_type, source_url in source_specs
        }
        completed = 0
        for future in as_completed(futures):
            source_kind, item_type, _source_url = futures[future]
            try:
                payload = future.result()
                validate_poe_ninja_category_payload(
                    payload, source_kind, item_type
                )
                payloads[(source_kind, item_type)] = payload
                lines = len(payload.get("lines") or [])
                state = f"完成 ({lines} 条)"
            except Exception as exc:
                category_errors[(source_kind, item_type)] = (
                    f"{type(exc).__name__}: {exc}"
                )
                state = "失败"
            completed += 1
            progress(
                f"poe.ninja：{completed}/{len(source_specs)} {item_type} {state}"
            )

    core_error = category_errors.get(("exchange", "Currency"))
    if core_error:
        raise ValueError(f"poe.ninja core category Currency failed: {core_error}")

    currency_data = payloads.get(("exchange", "Currency")) or {}
    core = currency_data.get("core") or {}
    rates = core.get("rates") or {}
    currency_primary = str(core.get("primary") or "").strip().lower()
    divine_exalted = Decimal("0")
    if currency_primary in {"exalted", "exalts", "e"}:
        divine_line = next(
            (line for line in currency_data.get("lines") or [] if line.get("id") == "divine"),
            None,
        )
        if divine_line:
            divine_exalted = to_decimal(divine_line.get("primaryValue"))
        if divine_exalted <= 0:
            divine_rate = to_decimal(rates.get("divine"))
            if divine_rate > 0:
                divine_exalted = Decimal("1") / divine_rate
    else:
        divine_exalted = to_decimal(rates.get("exalted"))
        if divine_exalted <= 0:
            exalted_line = next(
                (line for line in currency_data.get("lines") or [] if line.get("id") == "exalted"),
                None,
            )
            if exalted_line:
                primary_value = to_decimal(exalted_line.get("primaryValue"))
                if primary_value > 0:
                    divine_exalted = Decimal("1") / primary_value
    if divine_exalted <= 0:
        raise ValueError("cannot determine poe.ninja Divine/Exalted ratio")

    best: dict[str, PriceObservation] = {
        "divine": PriceObservation(
            api_id="divine",
            en_name="Divine Orb",
            category="currency",
            price_exalted=divine_exalted,
            value_traded=Decimal("0"),
            source_pair="poe.ninja/core/rates",
        ),
        "exalted": PriceObservation(
            api_id="exalted",
            en_name="Exalted Orb",
            category="currency",
            price_exalted=Decimal("1"),
            value_traded=Decimal("0"),
            source_pair="poe.ninja/core/rates",
        ),
    }

    category_stats: list[dict[str, Any]] = []
    unique_observations_by_name: dict[str, PriceObservation] = {}
    for source_kind, item_type, source_url in source_specs:
        error = category_errors.get((source_kind, item_type), "")
        if error:
            category_stats.append(
                {
                    "kind": source_kind,
                    "type": item_type,
                    "url": source_url,
                    "lines": 0,
                    "items": 0,
                    "status": "failed",
                    "error": error,
                }
            )
            continue
        data = payloads.get((source_kind, item_type)) or {}
        lines = data.get("lines") or []
        primary_unit = str((data.get("core") or {}).get("primary") or "").strip().lower()
        category_stats.append(
            {
                "kind": source_kind,
                "type": item_type,
                "url": source_url,
                "lines": len(lines),
                "items": len(data.get("items") or []),
                "status": "ok",
                "primary_unit": primary_unit or None,
            }
        )
        if source_kind == "exchange":
            items_by_id = {item.get("id"): item for item in data.get("items") or []}
            for item in (data.get("core") or {}).get("items") or []:
                if item.get("id") not in items_by_id:
                    items_by_id[item.get("id")] = item
            for line in lines:
                api_id = str(line.get("id") or "").strip()
                item = items_by_id.get(api_id) or {}
                name = str(item.get("name") or "").strip()
                if not api_id or not name:
                    continue
                primary_value = to_decimal(line.get("primaryValue"))
                if api_id == "divine":
                    price_exalted = divine_exalted
                elif api_id == "exalted":
                    price_exalted = Decimal("1")
                elif primary_unit in {"exalted", "exalts", "e"}:
                    price_exalted = primary_value
                else:
                    price_exalted = primary_value * divine_exalted
                if price_exalted <= 0:
                    continue
                best[api_id] = PriceObservation(
                    api_id=api_id,
                    en_name=name,
                    category=str(item.get("category") or item_type),
                    price_exalted=price_exalted,
                    value_traded=to_decimal(line.get("volumePrimaryValue")),
                    source_pair=f"poe.ninja/{item_type}/{name}; primary_value={primary_value}",
                )
            continue

        for line in lines:
            details_id = str(line.get("detailsId") or line.get("itemId") or line.get("id") or "").strip()
            name = str(line.get("name") or line.get("baseType") or "").strip()
            if not details_id or not name:
                continue
            if line.get("corrupted") is True or str(
                line.get("corrupted") or ""
            ).strip().lower() in {"true", "1", "yes"}:
                continue
            listing_count = to_decimal(line.get("listingCount"))
            if listing_count <= 0:
                continue
            primary_value = to_decimal(line.get("primaryValue"))
            if primary_value <= 0:
                continue
            if primary_unit in {"exalted", "exalts", "e"}:
                price_exalted = primary_value
            elif primary_unit in {"divine", "divines", "d"}:
                price_exalted = primary_value * divine_exalted
            else:
                # Older fixtures and cached responses omitted core.primary;
                # retain the historical conversion for that legacy shape.
                price_exalted = primary_value * divine_exalted
            if price_exalted <= 0:
                continue
            api_id = f"unique:{normalize_name(details_id)}"
            observation = PriceObservation(
                api_id=api_id,
                en_name=name,
                category=f"unique:{item_type}",
                price_exalted=price_exalted,
                value_traded=listing_count,
                source_pair=(
                    f"poe.ninja/{item_type}/{name}; primary_value={primary_value}"
                    f" {primary_unit or 'legacy-divine'}"
                ),
            )
            # A unique name may have several base-type or variant rows. Keep the
            # most observed row, then the cheaper quote on ties, so the Words
            # lookup receives one deterministic value per name.
            name_key = normalize_name(name)
            previous = unique_observations_by_name.get(name_key)
            if previous is not None:
                previous_rank = (
                    previous.value_traded,
                    -previous.price_exalted,
                )
                current_rank = (
                    observation.value_traded,
                    -observation.price_exalted,
                )
                if current_rank <= previous_rank:
                    continue
                best.pop(previous.api_id, None)
            unique_observations_by_name[name_key] = observation
            best[api_id] = observation

    discovered_categories = [f"{kind}:{item_type}" for kind, item_type, _ in source_specs]
    succeeded_categories = [
        f"{stat['kind']}:{stat['type']}"
        for stat in category_stats
        if stat.get("status") == "ok"
    ]
    failed_categories = [
        f"{stat['kind']}:{stat['type']}"
        for stat in category_stats
        if stat.get("status") == "failed"
    ]
    source_status = "partial" if failed_categories else "ok"
    warning = (
        "poe.ninja optional categories failed: " + ", ".join(failed_categories)
        if failed_categories
        else ""
    )
    raw = {
        "source": "poe-ninja",
        "status": source_status,
        "health_state": source_status,
        "warning": warning,
        "url": poe_ninja_api_url_from_page(page_url, api_url, league),
        "unique_armours_page_url": unique_armours_page_url,
        "category_count": len(source_specs),
        "discovered_categories": discovered_categories,
        "enabled_categories": discovered_categories,
        "healthy_categories": succeeded_categories,
        "failed_categories": failed_categories,
        "category_stats": category_stats,
        "items": sum(stat["items"] for stat in category_stats),
        "lines": sum(stat["lines"] for stat in category_stats),
        "matched_rows": len(best),
        "divine_price_exalted": str(divine_exalted),
    }
    return raw, best


def validate_poe_ninja_category_payload(
    payload: Any,
    source_kind: str,
    item_type: str,
) -> None:
    """Validate one category before it can affect the whole source parser."""

    if not isinstance(payload, dict):
        raise ValueError(f"poe.ninja {item_type} response root is not an object")
    core = payload.get("core")
    lines = payload.get("lines")
    if not isinstance(core, dict):
        raise ValueError(f"poe.ninja {item_type} core is not an object")
    if not isinstance(lines, list):
        raise ValueError(f"poe.ninja {item_type} lines is not an array")
    if not lines:
        raise ValueError(f"poe.ninja {item_type} lines is empty")
    if any(not isinstance(line, dict) for line in lines):
        raise ValueError(f"poe.ninja {item_type} lines contains a non-object row")
    if source_kind == "exchange":
        items = payload.get("items")
        core_items = core.get("items")
        if items is not None and not isinstance(items, list):
            raise ValueError(f"poe.ninja {item_type} items is not an array")
        if core_items is not None and not isinstance(core_items, list):
            raise ValueError(f"poe.ninja {item_type} core.items is not an array")
        if not isinstance(items, list) and not isinstance(core_items, list):
            raise ValueError(f"poe.ninja {item_type} items is not an array")
        if isinstance(items, list) and any(
            not isinstance(item, dict) for item in items
        ):
            raise ValueError(f"poe.ninja {item_type} items contains a non-object row")
        if isinstance(core_items, list) and any(
            not isinstance(item, dict) for item in core_items
        ):
            raise ValueError(
                f"poe.ninja {item_type} core.items contains a non-object row"
            )


class _ScoutSupplement:
    """Bound all supplemental Scout endpoints, including discovery and pagination."""

    def __init__(self, client: RetryingRequests, *, pairs_optional: bool = False) -> None:
        self.client = client
        self.pairs_optional = pairs_optional
        self.compatibility_mode = getattr(client, "compatibility_mode", False)
        self.total_timeout = min(6.0, client.total_timeout)
        self.deadline = time.monotonic() + min(12.0, client.total_timeout)

    def get_json(self, url: str) -> Any:
        deadline = min(self.deadline, time.monotonic() + self.total_timeout)
        return self.client.get_json(url, deadline=deadline)


def fetch_scout_data(
    client: RetryingRequests, api_base: str, league: str, *, include_pairs: bool = True,
    name_only: bool = False,
) -> dict[str, Any]:
    league_value = resolve_scout_league_value(client, api_base, league, name_only=name_only)
    league = urllib.parse.quote(league_value, safe="")
    endpoints = {
        "exchange_snapshot": f"{api_base}/poe2/Leagues/{league}/ExchangeSnapshot",
        "reference_currencies": f"{api_base}/poe2/Leagues/{league}/ReferenceCurrencies",
    }
    if include_pairs:
        endpoints["snapshot_pairs"] = f"{api_base}/poe2/Leagues/{league}/SnapshotPairs"
    labels = {
        "exchange_snapshot": "市场快照",
        "reference_currencies": "参考通货",
        "snapshot_pairs": "全量价格对",
    }
    progress("poe2scout：开始抓取行情接口")
    if include_pairs:
        progress(
            "poe2scout：全量价格对接口数据较大；"
            f"单个接口最多等待 {client.total_timeout:g} 秒（含重试）"
        )
    else:
        progress("poe2scout：只补传奇报价，跳过全量价格对")
    results: dict[str, Any] = {}
    with ThreadPoolExecutor(max_workers=_market_workers(client, 3)) as pool:
        future_to_name = {
            pool.submit(client.get_json, url): name for name, url in endpoints.items()
        }
        completed = 0
        for future in as_completed(future_to_name):
            name = future_to_name[future]
            try:
                results[name] = future.result()
            except Exception as exc:
                # Only optional when the main market is already usable. The
                # snapshot and conversion rates remain required in every mode.
                if name != "snapshot_pairs" or not getattr(client, "pairs_optional", False):
                    raise
                results["snapshot_pairs_error"] = f"{type(exc).__name__}: {exc}"
                progress("poe2scout：全量价格对暂不可用，继续补齐传奇报价")
                continue
            completed += 1
            progress(f"poe2scout：{completed}/{len(endpoints)} {labels.get(name, name)} 完成")
    results["api_league"] = league
    results["league_value"] = league_value
    return results


def build_scout_prices(
    client: RetryingRequests,
    api_base: str,
    league: str,
    include_uniques: bool,
    max_workers: int,
    *,
    include_pairs: bool = True,
    name_only: bool = False,
) -> tuple[
    dict[str, Any],
    dict[str, PriceObservation],
    list[dict[str, Any]],
    list[dict[str, Any]],
]:
    scout = fetch_scout_data(client, api_base, league, include_pairs=include_pairs, name_only=name_only)
    league = str(scout.get("api_league") or league)
    # Scout's unique quotes are in exalted. Still validate the selected league,
    # snapshot age and the provider's own Divine rate before merging them.
    pairs_error = scout.get("snapshot_pairs_error", "")
    have_pairs = include_pairs and not pairs_error
    observations = collect_price_observations(scout["snapshot_pairs"]) if have_pairs else {}
    best = choose_best_prices(observations, scout["reference_currencies"])
    if have_pairs:
        progress(f"poe2scout：已整理 {len(best)} 条基础价格")
    else:
        best = {key: obs for key, obs in best.items() if is_reference_currency(obs)}
        scout["uniques_only"] = True
    unique_categories: list[dict[str, Any]] = []
    unique_items: list[dict[str, Any]] = []
    unique_fetch_error = ""
    currency_categories: list[dict[str, Any]] = []
    category_index_error = ""
    listed_unique: list[dict[str, Any]] = []
    try:
        listed = fetch_item_categories(client, api_base, league)
        currency_categories = [dict(item) for item in listed.get("currency") or []]
        listed_unique = [dict(item) for item in listed.get("unique") or []]
        if not include_uniques:
            unique_categories = listed_unique
    except Exception as exc:
        category_index_error = f"{type(exc).__name__}: {exc}"
        progress("poe2scout：分类清单读取失败")
    if include_uniques:
        try:
            unique_categories, unique_items = fetch_unique_items(
                client,
                api_base,
                league,
                max_workers=max(1, max_workers),
                discovered_categories=listed_unique or None,
            )
        except Exception as exc:
            unique_fetch_error = f"{type(exc).__name__}: {exc}"
            progress("poe2scout：传奇分类入口失败，保留基础价格")
        add_unique_observations(best, unique_items)
        if not have_pairs and not any(key.startswith("unique:") for key in best):
            raise ValueError(unique_fetch_error or "poe2scout 没有可用的传奇报价")
    failed_unique_categories = [
        str(category.get("ApiId") or "")
        for category in unique_categories
        if category.get("_fetch_status") == "failed"
    ]
    if unique_fetch_error:
        failed_unique_categories.append("unique-category-index")
    healthy_unique_categories = [
        str(category.get("ApiId") or "")
        for category in unique_categories
        if category.get("_fetch_status") == "ok"
    ]
    enabled_unique_categories = [
        str(category.get("ApiId") or "")
        for category in unique_categories
        if category.get("ApiId")
    ]
    source_status = "partial" if failed_unique_categories or pairs_error else "ok"
    warning = (
        "poe2scout optional unique categories failed: "
        + ", ".join(failed_unique_categories)
        if failed_unique_categories
        else ""
    )
    if pairs_error:
        warning = "; ".join(filter(None, (warning, f"SnapshotPairs: {pairs_error}")))
    scout["status"] = source_status
    scout["health_state"] = source_status
    scout["warning"] = warning
    scout["unique_fetch_error"] = unique_fetch_error
    scout["discovered_categories"] = sorted(
        {obs.category for obs in best.values() if obs.category}
    )
    scout["enabled_unique_categories"] = enabled_unique_categories
    scout["healthy_unique_categories"] = healthy_unique_categories
    scout["failed_unique_categories"] = failed_unique_categories
    category_health = build_scout_category_health(unique_categories, currency_categories)
    if category_index_error:
        category_health = dict(category_health)
        category_health["index_error"] = category_index_error
        category_health["alerts"] = list(category_health.get("alerts") or []) + [
            "category_index_failed"
        ]
        category_health["has_alerts"] = True
    scout["currency_categories"] = category_health["currency_categories"]
    scout["category_health"] = category_health
    # Keep the entire discovery audit, but do not downgrade a successful
    # unique-only lookup for exchange categories that were never requested.
    alerts = list(category_health.get("alerts") or [])
    if not include_pairs:
        alerts = [alert for alert in alerts if alert != "ninja_untracked_currency"]
    if alerts:
        alert_text = ", ".join(alerts)
        progress(f"poe2scout：分类健康项告警 {alert_text}")
        scout["warning"] = "; ".join(
            value for value in (scout.get("warning"), f"category_health:{alert_text}") if value
        )
        if scout.get("status") == "ok":
            scout["status"] = "partial"
            scout["health_state"] = "partial"
    return scout, best, unique_categories, unique_items


def price_source_label(source: str) -> str:
    if source == "poe2scout":
        return "poe2scout"
    if source == "poe-ninja":
        return "poe.ninja"
    if source == "poe2db-economy":
        return "poe2db-economy"
    if source == "poecurrency-cn":
        return "poecurrency-cn"
    return source


def fallback_raw_filename(source: str, primary: bool = False) -> str:
    prefix = "raw" if primary else "fallback_raw"
    if source == "poe2scout":
        return "poe2scout_raw.json" if primary else "poe2scout_fallback_raw.json"
    if source == "poe-ninja":
        return f"poe_ninja_{prefix}.json"
    if source == "poe2db-economy":
        return f"poe2db_economy_{prefix}.json"
    return f"{source.replace('-', '_')}_{prefix}.json"


def fallback_error_filename(source: str, primary: bool = False) -> str:
    prefix = "error" if primary else "fallback_error"
    if source == "poe2scout":
        return "poe2scout_error.json" if primary else "poe2scout_fallback_error.json"
    if source == "poe-ninja":
        return f"poe_ninja_{prefix}.json"
    if source == "poe2db-economy":
        return f"poe2db_economy_{prefix}.json"
    return f"{source.replace('-', '_')}_{prefix}.json"


def fetch_price_source(
    source: str,
    client: RetryingRequests,
    args: argparse.Namespace,
    include_uniques: bool,
    *,
    include_pairs: bool = True,
) -> PriceSourceResult:
    if source == "poe2scout":
        if not (args.league or args.poe_ninja_league):
            raise ValueError("所选赛季没有可用的 Scout 标识，已跳过该来源")
        raw, prices, unique_categories, unique_items = build_scout_prices(
            client,
            args.api_base.rstrip("/"),
            args.league or args.poe_ninja_league,
            name_only=not args.league,
            include_uniques=include_uniques,
            max_workers=max(1, args.max_workers),
            include_pairs=include_pairs,
        )
        return PriceSourceResult(
            source=source,
            raw=raw,
            prices=prices,
            unique_categories=unique_categories,
            unique_items=unique_items,
            status=str(raw.get("status") or "ok"),
            warning=str(raw.get("warning") or ""),
        )
    if source == "poe-ninja":
        if not args.poe_ninja_league:
            raise ValueError("所选赛季没有可用的 Ninja 标识，已跳过该来源")
        raw, prices = build_poe_ninja_currency_prices(
            client,
            args.poe_ninja_currency_url,
            args.poe_ninja_api_url,
            args.poe_ninja_league,
            args.poe_ninja_item_api_url,
            getattr(
                args,
                "poe_ninja_unique_armours_url",
                DEFAULT_POE_NINJA_UNIQUE_ARMOURS_URL,
            ),
        )
        return PriceSourceResult(
            source=source,
            raw=raw,
            prices=prices,
            status=str(raw.get("status") or "ok"),
            warning=str(raw.get("warning") or ""),
        )
    if source == "poe2db-economy":
        raw, prices = build_poe2db_economy_prices(
            client,
            args.poe2db_economy_us_url,
            args.poe2db_economy_cn_url,
        )
        status = str(raw.get("status") or "ok")
        if status not in {"ok", "partial"}:
            raise ValueError(f"invalid Poe2DB Economy source status: {status}")
        return PriceSourceResult(
            source=source,
            raw=raw,
            prices=prices,
            status=status,
            warning=str(raw.get("warning") or ""),
        )
    raise ValueError(f"unknown price source: {source}")


def price_source_result_is_usable(result: PriceSourceResult) -> bool:
    return (
        result.status in {"ok", "partial"}
        and result.health_state not in {"empty", "incompatible", "failed"}
        and bool(result.prices)
    )


def price_source_health_item_names(
    prices: dict[str, PriceObservation] | None,
) -> list[str]:
    names: list[str] = []
    for api_id, observation in (prices or {}).items():
        if api_id == "divine":
            names.append("Divine Orb")
        elif api_id == "exalted":
            names.append("Exalted Orb")
        else:
            names.append(observation.en_name)
    return names


def attach_price_source_health(result: PriceSourceResult) -> PriceSourceResult:
    """Attach a provider-neutral health contract without changing usable data."""

    raw = result.raw if isinstance(result.raw, dict) else {}
    prices = result.prices or {}
    discovered: list[str] = []
    enabled: list[str] = []
    succeeded: list[str] = []
    failed: list[str] = []
    freshness_timestamp: Any = None
    key_fields: tuple[str, ...] = ()

    if result.source == "poe2scout":
        discovered = [str(value) for value in raw.get("discovered_categories") or []]
        enabled_unique = [
            str(value) for value in raw.get("enabled_unique_categories") or []
        ]
        failed = [str(value) for value in raw.get("failed_unique_categories") or []]
        if raw.get("snapshot_pairs_error"):
            failed.append("SnapshotPairs")
        discovered = sorted(set(discovered).union(enabled_unique).union(failed))
        enabled = list(discovered)
        succeeded = [value for value in discovered if value not in set(failed)]
        snapshot = raw.get("exchange_snapshot") or {}
        if isinstance(snapshot, dict):
            freshness_timestamp = snapshot.get("Epoch", snapshot.get("epoch"))
        key_fields = (
            "CurrencyOne",
            "CurrencyTwo",
            "RelativePrice",
            "ValueTraded",
        )
        if raw.get("uniques_only"):
            key_fields = ("UniqueItemId", "Name", "CurrentPrice", "RelativePrice")
    elif result.source == "poe-ninja":
        discovered = [str(value) for value in raw.get("discovered_categories") or []]
        enabled = [str(value) for value in raw.get("enabled_categories") or discovered]
        succeeded = [str(value) for value in raw.get("healthy_categories") or []]
        failed = [str(value) for value in raw.get("failed_categories") or []]
        key_fields = ("core", "lines", "items", "primaryValue")
    elif result.source == "poe2db-economy":
        discovered = [str(value) for value in raw.get("discovered_categories") or []]
        enabled = [str(value) for value in raw.get("enabled_categories") or discovered]
        succeeded = [str(value) for value in raw.get("healthy_categories") or []]
        failed = [str(value) for value in raw.get("failed_categories") or []]
        key_fields = ("page", "us_rows", "cn_rows", "matched_rows")

    health = evaluate_source_health(
        result.source,
        raw,
        expected_root="object",
        item_count=len(prices),
        match_count=len(prices),
        item_names=price_source_health_item_names(prices),
        # Divine is the only runtime conversion prerequisite. Exalted is the
        # implicit unit (1E) and the stricter live audit still checks both rows.
        required_references=("Divine Orb",),
        discovered_categories=discovered,
        enabled_categories=enabled,
        succeeded_categories=succeeded,
        failed_categories=failed,
        freshness_timestamp=freshness_timestamp,
        max_age_seconds=48 * 60 * 60 if freshness_timestamp is not None else None,
        key_fields=key_fields,
    )
    result.health_state = health.state
    result.health = health.to_dict()
    if result.raw is not None:
        result.raw["source_health"] = result.health

    if health.is_failure:
        issue_text = "; ".join(
            issue.get("message", "") for issue in result.health.get("issues", [])
        )
        result.status = "failed"
        result.warning = "; ".join(
            value for value in (result.warning, issue_text) if value
        )
    elif health.state == "partial" and result.status == "ok":
        result.status = "partial"
    return result


def try_fetch_price_source(
    source: str,
    client: RetryingRequests,
    args: argparse.Namespace,
    include_uniques: bool,
    out_dir: Path,
    primary: bool = False,
    *,
    include_pairs: bool = True,
) -> PriceSourceResult:
    progress(f"价格源 {price_source_label(source)}：开始获取")
    try:
        result = attach_price_source_health(
            fetch_price_source(source, client, args, include_uniques, include_pairs=include_pairs)
        )
        price_count = len(result.prices or {})
        if result.status == "failed":
            progress(
                f"价格源 {price_source_label(source)}：健康校验未通过 "
                f"({price_count} 条价格)"
            )
        elif result.status == "partial":
            progress(f"价格源 {price_source_label(source)}：部分成功 ({price_count} 条价格)")
            if result.warning:
                print(f"warning: {result.warning}", file=sys.stderr)
        else:
            progress(f"价格源 {price_source_label(source)}：获取成功 ({price_count} 条价格)")
        if result.raw is not None:
            (out_dir / fallback_raw_filename(source, primary=primary)).write_text(
                json.dumps(result.raw, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        return result
    except Exception as exc:
        warning = (
            f"price source {source} failed; "
            f"{type(exc).__name__}: {exc}"
        )
        progress(f"价格源 {price_source_label(source)}：获取失败，准备尝试下一个可用数据源")
        print(f"warning: {warning}", file=sys.stderr)
        (out_dir / fallback_error_filename(source, primary=primary)).write_text(
            json.dumps(
                {
                    "source": source,
                    "status": "failed",
                    "error": warning,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        health = failed_source_health(source, exc).to_dict()
        return PriceSourceResult(
            source=source,
            status="failed",
            warning=warning,
            health_state="failed",
            health=health,
        )


class ChinaPriceUnavailable(ValueError):
    """The selected domestic feed failed before any optional layers ran."""


class EmptyChinaSummary(ValueError):
    """A syntactically valid summary may be empty while the market refreshes."""


def fetch_poecurrency_summary(
    client: RetryingRequests, summary_url: str, **request_options: Any,
) -> list[dict[str, Any]]:
    data = client.get_json(summary_url, **request_options)
    normalized = normalize_poecurrency_summary(data)
    item_count = sum(
        len(category.get("items") or [])
        for category in normalized
        if isinstance(category, dict)
    )
    # poecurrency.top returns an empty JSON array for seasons that are listed
    # but have no archived data (for example an old/placeholder season).  Do
    # not treat that response as a successful primary source: callers may then
    # use the configured international source only for an explicit missing-item
    # supplement, rather than silently building a whole patch from the wrong
    # season.
    if not normalized or item_count <= 0:
        raise EmptyChinaSummary(
            f"poecurrency summary contains no usable season data (categories={len(normalized)}, items={item_count})"
        )
    return normalized


def fetch_cn_snapshot(
    client: RetryingRequests, url: str, *, current: bool,
) -> tuple[list[dict[str, Any]], dict[str, PriceObservation], dict[str, Any]]:
    """Retry an empty current snapshot once, inside the original HTTP budget."""
    deadline = time.monotonic() + getattr(client, "total_timeout", 0)
    try:
        summary = fetch_poecurrency_summary(client, url)
        prices, quality = collect_poecurrency_observations_with_quality(summary)
        if prices:
            return summary, prices, quality
        raise EmptyChinaSummary(f"国服行情返回 {quality['item_count']} 个物品，但没有可用报价。")
    except EmptyChinaSummary:
        if not current or not getattr(client, "max_retries", 0):
            raise
        metrics = client.request_metrics()
        if not metrics or metrics[-1].get("attempts", 0) > client.max_retries:
            raise
        delay = client.backoff
        if time.monotonic() + delay >= deadline:
            raise
        progress("国服当前赛季暂时没有可用报价，正在重新读取同一赛季。")
        time.sleep(delay)
    summary = fetch_poecurrency_summary(client, url, deadline=deadline, retry=False)
    prices, quality = collect_poecurrency_observations_with_quality(summary)
    if not prices:
        raise EmptyChinaSummary("国服行情重试后仍没有可用报价，请稍后刷新。")
    quality["empty_snapshot_retried"] = True
    return summary, prices, quality


def fetch_item_categories(
    client: RetryingRequests, api_base: str, league: str
) -> dict[str, list[dict[str, Any]]]:
    data = client.get_json(f"{api_base}/poe2/Leagues/{league}/Items/Categories")
    if not isinstance(data, dict):
        raise ValueError("poe2scout category response root is not an object")
    unique = data.get("UniqueCategories") or []
    currency = data.get("CurrencyCategories") or []
    if not isinstance(unique, list) or any(not isinstance(item, dict) for item in unique):
        raise ValueError("poe2scout UniqueCategories is not an array of objects")
    if not isinstance(currency, list) or any(
        not isinstance(item, dict) for item in currency
    ):
        raise ValueError("poe2scout CurrencyCategories is not an array of objects")
    return {"unique": unique, "currency": currency}


def fetch_unique_categories(
    client: RetryingRequests, api_base: str, league: str
) -> list[dict[str, Any]]:
    return fetch_item_categories(client, api_base, league)["unique"]


def fetch_currency_categories(
    client: RetryingRequests, api_base: str, league: str
) -> list[dict[str, Any]]:
    return fetch_item_categories(client, api_base, league)["currency"]


def category_api_ids(categories: list[dict[str, Any]]) -> list[str]:
    ids: list[str] = []
    seen: set[str] = set()
    for category in categories:
        api_id = str(category.get("ApiId") or "").strip()
        if not api_id or api_id in seen:
            continue
        seen.add(api_id)
        ids.append(api_id)
    return ids


def build_scout_category_health(
    unique_categories: list[dict[str, Any]],
    currency_categories: list[dict[str, Any]],
) -> dict[str, Any]:
    unique_ids = category_api_ids(unique_categories)
    currency_ids = category_api_ids(currency_categories)
    hardcoded_unique = list(DEFAULT_UNIQUE_CATEGORIES)
    hardcoded_set = set(hardcoded_unique)
    unique_set = set(unique_ids)
    ninja_types = set(POE_NINJA_EXCHANGE_TYPES)
    ninja_untracked = []
    for api_id in currency_ids:
        mapped = SCOUT_TO_NINJA_CURRENCY.get(api_id.casefold(), api_id)
        if mapped not in ninja_types:
            ninja_untracked.append({"scout": api_id, "expected_ninja": mapped})
    discovered_unique_only = [item for item in unique_ids if item not in hardcoded_set]
    hardcoded_unique_only = [item for item in hardcoded_unique if item not in unique_set]
    alerts = []
    if discovered_unique_only:
        alerts.append("new_unique_categories")
    if hardcoded_unique_only:
        alerts.append("missing_hardcoded_unique_categories")
    if ninja_untracked:
        alerts.append("ninja_untracked_currency")
    return {
        "unique_categories": unique_ids,
        "currency_categories": currency_ids,
        "hardcoded_unique_categories": hardcoded_unique,
        "discovered_unique_only": discovered_unique_only,
        "hardcoded_unique_only": hardcoded_unique_only,
        "ninja_untracked_currency": ninja_untracked,
        "alerts": alerts,
        "has_alerts": bool(alerts),
    }


def fetch_unique_category_items(
    client: RetryingRequests,
    api_base: str,
    league: str,
    category: str,
    per_page: int = 100,
) -> list[dict[str, Any]]:
    progress(f"poe2scout：开始抓传奇分类 {category}")
    all_items: list[dict[str, Any]] = []
    page = 1
    while True:
        query = urllib.parse.urlencode(
            {
                "Category": category,
                "ReferenceCurrency": "exalted",
                "Page": page,
                "PerPage": per_page,
                "DataPoints": 7,
                "FrequencyHours": 24,
            }
        )
        data = client.get_json(
            f"{api_base}/poe2/Leagues/{league}/Uniques/ByCategory?{query}"
        )
        if not isinstance(data, dict):
            raise ValueError(
                f"poe2scout unique category {category} response root is not an object"
            )
        items = data.get("Items") or []
        if not isinstance(items, list) or any(
            not isinstance(item, dict) for item in items
        ):
            raise ValueError(
                f"poe2scout unique category {category} Items is not an array of objects"
            )
        all_items.extend(items)

        total_pages = int(data.get("Pages") or 1)
        total_items = int(data.get("Total") or 0)
        progress(
            f"poe2scout：传奇分类 {category} 第 {page}/{total_pages} 页完成 "
            f"(累计 {len(all_items)}/{total_items or '?'})"
        )
        if page >= total_pages:
            break
        if total_items and len(all_items) >= total_items:
            break
        if not items:
            break
        page += 1
    return all_items


def fetch_unique_items(
    client: RetryingRequests,
    api_base: str,
    league: str,
    max_workers: int,
    discovered_categories: list[dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    discovered = discovered_categories
    if discovered is None:
        discovered = fetch_unique_categories(client, api_base, league)
    categories = [
        dict(category)
        for category in discovered
        if str(category.get("ApiId") or "").strip()
    ]
    extra_unique = [
        str(category.get("ApiId") or "").strip()
        for category in categories
        if str(category.get("ApiId") or "").strip() not in DEFAULT_UNIQUE_CATEGORIES
    ]
    if extra_unique:
        progress(
            "poe2scout：发现未写入本地点名清单的传奇分类，将继续抓取："
            + ", ".join(extra_unique)
        )
    progress(f"poe2scout：发现 {len(categories)} 个传奇装备分类")
    all_items: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=max(1, max_workers)) as pool:
        future_to_category = {
            pool.submit(
                fetch_unique_category_items,
                client,
                api_base,
                league,
                category["ApiId"],
            ): category
            for category in categories
            if category.get("ApiId")
        }
        completed = 0
        for future in as_completed(future_to_category):
            category = future_to_category[future]
            try:
                items = future.result()
                if not items:
                    raise ValueError("unique category returned no items")
                category["_fetch_status"] = "ok"
                category["_fetch_items"] = len(items)
                all_items.extend(items)
                state = f"完成 ({len(items)} 件)"
            except Exception as exc:
                category["_fetch_status"] = "failed"
                category["_fetch_items"] = 0
                category["_fetch_error"] = f"{type(exc).__name__}: {exc}"
                state = "失败"
            completed += 1
            progress(
                "poe2scout："
                f"{completed}/{len(future_to_category)} 传奇分类 "
                f"{category.get('ApiId')} {state}"
            )
    return categories, all_items


def to_decimal(value: Any, default: Decimal = Decimal("0")) -> Decimal:
    try:
        parsed = Decimal(str(value))
        return parsed if parsed.is_finite() and -18 <= parsed.adjusted() <= 18 else default
    except (InvalidOperation, TypeError, ValueError):
        return default


def normalize_market_name(value: str) -> str:
    value = html.unescape(str(value)).strip().lower()
    value = value.replace("（", "(").replace("）", ")")
    return re.sub(r"[\s\u3000]+", "", value)


CN_DIVINE_NORMALIZED = {normalize_market_name(name) for name in CN_DIVINE_NAMES}
CN_EXALTED_NORMALIZED = {normalize_market_name(name) for name in CN_EXALTED_NAMES}


@dataclass(frozen=True)
class CurrencyRename:
    old_cn: str
    old_en: str
    new_cn: str
    new_en: str
    paths: tuple[str, ...]


# WeGame 1.0.0.137 changed both languages. These IDs are identical in the
# before/after tables, including the two quest aliases of Sanguar Resin.
CN_CURRENCY_RENAMES = (
    CurrencyRename("赤红之铜", "Crimson Copper", "血兽树脂", "Sanguar Resin", (
        "Metadata/Items/Currency/ConquerorsReforgeWeaponModTier",
        "Metadata/Items/QuestItems/Gallows/Conquerors/CrimsonIron",
        "Metadata/Items/Currency/ConquerorsReforgeWeaponLowQuest",
    )),
    CurrencyRename("赤红之革", "Crimson Leather", "血兽丝线", "Sanguar Thread", (
        "Metadata/Items/Currency/ConquerorsReforgeArmourModTier",
    )),
    CurrencyRename("赤红之银", "Crimson Silver", "血兽油脂", "Sanguar Oil", (
        "Metadata/Items/Currency/ConquerorsReforgeJewelleryModTier",
    )),
)
CN_RENAME_BY_NAME = {name: item for item in CN_CURRENCY_RENAMES for name in (item.old_cn, item.new_cn)}
CN_REFERENCE_NAMES = {
    normalize_market_name(item.old_en): normalize_market_name(item.new_en) for item in CN_CURRENCY_RENAMES
}


def cn_reference_key(english_name: str) -> str:
    key = normalize_market_name(english_name)
    return CN_REFERENCE_NAMES.get(key, key)


POECURRENCY_CATEGORY_KEYS = ("category_label", "category", "label", "name")
POECURRENCY_ITEMS_KEYS = ("items", "data", "list", "children")
POECURRENCY_NAME_KEYS = ("item_name", "name", "itemName", "item")
POECURRENCY_LATEST_BUY_KEYS = ("latest_buy1", "latest_buy", "buy1", "buy_price")
POECURRENCY_LATEST_SELL_KEYS = ("latest_sell1", "latest_sell", "sell1", "sell_price")
POECURRENCY_AVG_BUY_KEYS = ("buy_avg", "avg_buy", "buyAverage", "buy")
POECURRENCY_AVG_SELL_KEYS = ("sell_avg", "avg_sell", "sellAverage", "sell")
POECURRENCY_PREV_BUY_KEYS = ("prev_buy1", "previous_buy1", "prev_buy")
POECURRENCY_ENGLISH_NAME_KEYS = (
    "engname",
    "english_name",
    "englishName",
    "en_name",
)
POECURRENCY_LATEST_DATETIME_KEYS = (
    "latest_datetime",
    "latestDateTime",
    "latest_time",
    "datetime",
)
POECURRENCY_PREV_BUY_DATETIME_KEYS = (
    "prev_buy1_datetime",
    "prevBuy1Datetime",
    "previous_buy1_datetime",
    "prev_buy_datetime",
)
POECURRENCY_BUY_AVG_YESTERDAY_KEYS = (
    "buy_avg_yesterday",
    "buyAvgYesterday",
    "yesterday_buy_avg",
)
POECURRENCY_SELL_AVG_YESTERDAY_KEYS = (
    "sell_avg_yesterday",
    "sellAvgYesterday",
    "yesterday_sell_avg",
)
POECURRENCY_BUY_AVG_RATIO_KEYS = (
    "buy_avg_ratio",
    "buyAvgRatio",
)
POECURRENCY_SELL_AVG_RATIO_KEYS = (
    "sell_avg_ratio",
    "sellAvgRatio",
)
POECURRENCY_ANOMALY_COUNT_KEYS = (
    "anomaly_count",
    "anomalyCount",
)
POECURRENCY_ERROR_KEYS = ("error", "has_error", "hasError")
POECURRENCY_ERROR_INFO_KEYS = ("error_info", "errorInfo", "error_message")
POECURRENCY_SOURCE_TIMEZONE = timezone(timedelta(hours=8))
POECURRENCY_QUALITY_STALE_HOURS = Decimal("24")


def poecurrency_api_id(name: str) -> str:
    normalized = normalize_market_name(name)
    if normalized in CN_DIVINE_NORMALIZED:
        return "divine"
    if normalized in CN_EXALTED_NORMALIZED:
        return "exalted"
    return f"cn:{normalized}"


def first_present(mapping: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for key in keys:
        value = mapping.get(key)
        if value is not None:
            return value
    return None


def normalize_poecurrency_summary(data: Any) -> list[dict[str, Any]]:
    if isinstance(data, dict):
        categories = first_present(data, ("value", "data", "items", "list", "result"))
    else:
        categories = data
    if not isinstance(categories, list):
        raise ValueError("poecurrency summary response must contain a category list")

    normalized: list[dict[str, Any]] = []
    for category in categories:
        if not isinstance(category, dict):
            continue
        label = str(first_present(category, POECURRENCY_CATEGORY_KEYS) or "").strip()
        items = first_present(category, POECURRENCY_ITEMS_KEYS) or []
        if not isinstance(items, list):
            continue

        normalized_items: list[dict[str, Any]] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            normalized_item = dict(item)
            name = str(first_present(item, POECURRENCY_NAME_KEYS) or "").strip()
            if name:
                normalized_item["item_name"] = name
            for target, keys in (
                ("latest_buy1", POECURRENCY_LATEST_BUY_KEYS),
                ("latest_sell1", POECURRENCY_LATEST_SELL_KEYS),
                ("buy_avg", POECURRENCY_AVG_BUY_KEYS),
                ("sell_avg", POECURRENCY_AVG_SELL_KEYS),
                ("prev_buy1", POECURRENCY_PREV_BUY_KEYS),
                ("engname", POECURRENCY_ENGLISH_NAME_KEYS),
                ("latest_datetime", POECURRENCY_LATEST_DATETIME_KEYS),
                ("prev_buy1_datetime", POECURRENCY_PREV_BUY_DATETIME_KEYS),
                ("buy_avg_yesterday", POECURRENCY_BUY_AVG_YESTERDAY_KEYS),
                ("sell_avg_yesterday", POECURRENCY_SELL_AVG_YESTERDAY_KEYS),
                ("buy_avg_ratio", POECURRENCY_BUY_AVG_RATIO_KEYS),
                ("sell_avg_ratio", POECURRENCY_SELL_AVG_RATIO_KEYS),
                ("anomaly_count", POECURRENCY_ANOMALY_COUNT_KEYS),
                ("only_buy", ("only_buy", "onlyBuy")),
                ("error", POECURRENCY_ERROR_KEYS),
                ("error_info", POECURRENCY_ERROR_INFO_KEYS),
            ):
                value = first_present(item, keys)
                if value is not None:
                    normalized_item[target] = value
            normalized_items.append(normalized_item)

        normalized.append({"category_label": label, "items": normalized_items})
    return normalized


def poecurrency_raw_unit(item: dict[str, Any]) -> str:
    for key in ("currency_unit", "unit"):
        value = item.get(key)
        if value is None:
            continue
        text = str(value).strip()
        if text:
            return text
    return ""


def poecurrency_item_unit(item: dict[str, Any]) -> str:
    raw_unit = poecurrency_raw_unit(item).lower()
    if raw_unit in {"d", "divine", "divine orb", "divine_orb", "神圣石", "神圣宝珠"}:
        return "d"
    if raw_unit in {"c", "chaos", "chaos orb", "chaos_orb", "混沌石", "混沌宝珠", "混沌寶珠"}:
        return "c"
    if raw_unit in {"e", "exalted", "exalted orb", "exalted_orb", "崇高石", "崇高宝珠"}:
        return "e"
    if raw_unit:
        return ""

    display = str(
        item.get("display")
        or item.get("display_price")
        or item.get("price_display")
        or ""
    ).strip().lower()
    if display.endswith("d"):
        return "d"
    if display.endswith("c"):
        return "c"
    return "e"


def poecurrency_explicit_exalted_price(item: dict[str, Any]) -> tuple[Decimal, str]:
    for field_name in ("e", "price_e", "exalted", "exalted_price"):
        price = to_decimal(item.get(field_name))
        if price > 0:
            return price, field_name
    return Decimal("0"), ""


def poecurrency_item_has_error(item: dict[str, Any]) -> bool:
    return cn_has_error(item)


def decimal_spread_ratio(left: Decimal, right: Decimal) -> Decimal:
    if left <= 0 or right <= 0:
        return Decimal("0")
    return max(left, right) / min(left, right)


def poecurrency_item_price(item: dict[str, Any]) -> tuple[Decimal, str]:
    decision = select_cn_price(item)
    return decision.price, decision.field


def poecurrency_divine_price(item: dict[str, Any]) -> tuple[Decimal, str]:
    decision = select_cn_price(item, divine=True)
    return decision.price, decision.field


def international_ocr_references(
    results: list[PriceSourceResult], *, league: str,
) -> InternationalReferences:
    """Build an unambiguous index from the already selected season's sources."""
    rows = []
    season = normalize_market_name(league)
    if not season:
        return {}
    for result in results:
        source = result.source
        if (source not in {"poe2scout", "poe-ninja"} or not price_source_result_is_usable(result)
                or result.health_state in {"stale", "skipped"}):
            continue
        raw = result.raw or {}
        actual = str(raw.get("league_value") or raw.get("league") or "")
        if source == "poe-ninja" and raw.get("url"):
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(raw["url"]).query)
            actual = query.get("league", [actual])[0]
        if normalize_market_name(actual) != season:
            continue
        prices = result.prices or {}
        divine = prices.get("divine")
        rate = cn_positive(divine.price_exalted) if divine and not divine.quality_flags else Decimal(0)
        chaos_obs = next((obs for obs in prices.values() if is_chaos_orb(obs) and not obs.quality_flags), None)
        chaos_rate = cn_positive(chaos_obs.price_exalted) if chaos_obs else Decimal(0)
        for obs in prices.values():
            if (is_reference_currency(obs) or obs.quality_flags or obs.api_id.startswith("unique:")
                    or obs.category.casefold().startswith("unique")):
                continue
            for key in {cn_reference_key(name) for name in (obs.en_name, obs.english_name) if name}:
                rows.append((key, source, obs.price_exalted, rate, chaos_rate))
    return index_references(rows, "e")


def summarize_international_price_comparisons(
    domestic_prices: dict[str, PriceObservation],
    references: InternationalReferences,
    domestic_divine_exalted: Decimal,
    domestic_chaos_exalted: Decimal = Decimal("0"),
) -> dict[str, Any]:
    report: dict[str, Any] = {
        "matched_items": 0, "independent_source_agreements": 0, "reference_conflicts": 0,
        "price_deviation_items": [], "deviation_threshold_ratio": "5",
        "market_adjustments": [],
        "policy": "Estimate regional deviations by currency and category. Protect supported domestic quotes.",
    }
    for obs in domestic_prices.values():
        if is_reference_currency(obs):
            continue
        if adjustment := obs.source_metadata.get("market_adjustment"):
            report["market_adjustments"].append(adjustment)
        unit = obs.source_metadata.get("quote_unit", "e")
        sources = references.get(cn_reference_key(obs.english_name), {}).get(unit, {})
        if not sources:
            continue
        domestic = obs.price_exalted
        if unit == "d":
            domestic = domestic / domestic_divine_exalted if domestic_divine_exalted else obs.native_price
        elif unit == "c":
            domestic = domestic / domestic_chaos_exalted if domestic_chaos_exalted else obs.native_price
        if domestic <= 0:
            continue
        report["matched_items"] += 1
        values = tuple(sources.values())
        if len(values) == 2:
            if cn_ratio(*values) > 3:
                report["reference_conflicts"] += 1
                continue
            report["independent_source_agreements"] += 1
        # Require deviation against every available source in the same direction.
        if min(values) <= domestic <= max(values):
            continue
        deviation = min(cn_ratio(domestic, value) for value in values)
        if deviation > 5:
            report["price_deviation_items"].append({
                "name": obs.en_name, "english_name": obs.english_name, "unit": unit,
                "domestic_price": str(domestic), "domestic_source": obs.source_pair,
                "international_prices": {source: str(value) for source, value in sources.items()},
                "deviation_ratio": str(deviation), "reference_agreement": len(values) == 2,
            })
    report["price_deviation_count"] = len(report["price_deviation_items"])
    report["price_deviation_items"].sort(key=lambda row: Decimal(row["deviation_ratio"]), reverse=True)
    return report


def poecurrency_price_to_exalted(
    price: Decimal, unit: str, divine_exalted: Decimal, chaos_exalted: Decimal = Decimal("0")
) -> Decimal:
    if price <= 0:
        return Decimal("0")
    if unit == "d":
        if divine_exalted <= 0:
            return Decimal("0")
        return price * divine_exalted
    if unit == "c":
        if chaos_exalted <= 0:
            return Decimal("0")
        return price * chaos_exalted
    return price


def poecurrency_anomaly_count(item: dict[str, Any]) -> int:
    value = to_decimal(item.get("anomaly_count"))
    if not value.is_finite():
        return 0
    try:
        return max(0, int(value))
    except (OverflowError, ValueError):
        return 0


def parse_poecurrency_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    else:
        text = str(value or "").strip()
        if not text:
            return None
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=POECURRENCY_SOURCE_TIMEZONE)
    return parsed.astimezone(POECURRENCY_SOURCE_TIMEZONE)


def poecurrency_serializable_value(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Decimal):
        return str(value)
    return str(value)


def poecurrency_item_metadata(item: dict[str, Any]) -> dict[str, Any]:
    return {
        key: poecurrency_serializable_value(item.get(key))
        for key in (
            "engname",
            "latest_datetime",
            "prev_buy1_datetime",
            "buy_avg_yesterday",
            "sell_avg_yesterday",
            "buy_avg_12h",
            "sell_avg_12h",
            "buy_avg_24h",
            "sell_avg_24h",
            "buy_avg_ratio",
            "sell_avg_ratio",
            "anomaly_count",
            "only_buy",
            "error",
            "error_info",
        )
        if item.get(key) is not None
    }


def poecurrency_quality_rank(
    quality_flags: tuple[str, ...] | list[str],
    source_timestamp: str,
    price: Decimal,
) -> tuple[int, int, int, int, int, float, Decimal]:
    """Prefer trustworthy/fresh observations before using price as a tiebreaker."""
    flags = set(quality_flags)
    parsed = parse_poecurrency_datetime(source_timestamp)
    timestamp_rank = parsed.timestamp() if parsed is not None else float("-inf")
    return (
        int("error" not in flags),
        int("stale" not in flags),
        int("anomaly" not in flags),
        int("unit_defaulted" not in flags),
        int("yesterday_fallback" not in flags),
        timestamp_rank,
        price,
    )


def collect_poecurrency_observations_with_quality(
    summary: Any,
    *,
    now: datetime | None = None,
    stale_after_hours: Decimal = POECURRENCY_QUALITY_STALE_HOURS,
    references: InternationalReferences | None = None,
    books: dict[str, Book] | None = None,
) -> tuple[dict[str, PriceObservation], dict[str, Any]]:
    categories = normalize_poecurrency_summary(summary)
    transition_rate = domestic_rate(categories, "e")
    transition_chaos_rate = domestic_chaos_rate(categories)
    review = BookReview()
    current_time = now or datetime.now(POECURRENCY_SOURCE_TIMEZONE)
    if current_time.tzinfo is None:
        current_time = current_time.replace(tzinfo=POECURRENCY_SOURCE_TIMEZONE)
    else:
        current_time = current_time.astimezone(POECURRENCY_SOURCE_TIMEZONE)
    stale_after = timedelta(seconds=float(stale_after_hours * Decimal("3600")))

    candidates: list[dict[str, Any]] = []
    divine_exalted = Decimal("0")
    chaos_exalted = Decimal("0")
    schema_fields: set[str] = set()
    latest_times: list[datetime] = []
    previous_times: list[datetime] = []
    source_times: list[datetime] = []
    quality: dict[str, Any] = {
        "category_count": len(categories),
        "categories": [],
        "category_stats": [],
        "empty_categories": [],
        "field_set": [],
        "item_count": 0,
        "named_item_count": 0,
        "candidate_count": 0,
        "observation_count": 0,
        "valid_price_items": 0,
        "error_items": 0,
        "anomaly_items": 0,
        "anomaly_total": 0,
        "unknown_unit_items": 0,
        "unknown_units": [],
        "missing_unit_items": 0,
        "stale_items": 0,
        "invalid_timestamp_items": 0,
        "latest_datetime_items": 0,
        "prev_buy1_datetime_items": 0,
        "english_alias_items": 0,
        "english_alias_matches": 0,
        "localized_name_matches": 0,
        "yesterday_fallback_items": 0,
        "skipped_no_name": 0,
        "skipped_no_price": 0,
        "skipped_unknown_unit": 0,
        "skipped_missing_divine_ratio": 0,
        "price_flagged_items": 0,
        "listing_jump_quarantined_items": 0,
        "history_window_quarantined_items": 0,
        "quarantined_unpriced": [],
        "wide_spread_items": 0,
        "explicit_price_rejected_items": 0,
        "pricing_reasons": {},
        "latest_datetime_min": "",
        "latest_datetime_max": "",
        "prev_buy1_datetime_min": "",
        "prev_buy1_datetime_max": "",
        "source_timestamp_min": "",
        "source_timestamp_max": "",
        "stale_after_hours": float(stale_after_hours),
    }
    category_labels: list[str] = []
    empty_category_labels: list[str] = []
    category_stats: list[dict[str, Any]] = []
    unknown_units: set[str] = set()

    for category in categories:
        category_label = str(category.get("category_label") or "").strip()
        if category_label and category_label not in category_labels:
            category_labels.append(category_label)
        items = category.get("items") or []
        item_count = len(items) if isinstance(items, list) else 0
        category_state = "ok" if item_count > 0 else "empty"
        category_stats.append(
            {
                "category": category_label,
                "items": item_count,
                "status": category_state,
            }
        )
        if category_label and category_state == "empty":
            empty_category_labels.append(category_label)
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            quality["item_count"] += 1
            schema_fields.update(str(key) for key in item)
            name = str(item.get("item_name") or "").strip()
            if not name:
                quality["skipped_no_name"] += 1
                continue
            quality["named_item_count"] += 1

            english_name = str(item.get("engname") or "").strip()
            if english_name:
                quality["english_alias_items"] += 1

            item_has_error = poecurrency_item_has_error(item)
            anomaly_count = poecurrency_anomaly_count(item)
            if item_has_error:
                quality["error_items"] += 1
            if anomaly_count:
                quality["anomaly_items"] += 1
                quality["anomaly_total"] += anomaly_count

            latest_datetime_raw = str(item.get("latest_datetime") or "").strip()
            previous_datetime_raw = str(item.get("prev_buy1_datetime") or "").strip()
            latest_datetime = parse_poecurrency_datetime(latest_datetime_raw)
            previous_datetime = parse_poecurrency_datetime(previous_datetime_raw)
            timestamp_invalid = False
            if latest_datetime_raw:
                quality["latest_datetime_items"] += 1
                if latest_datetime is None:
                    timestamp_invalid = True
                else:
                    latest_times.append(latest_datetime)
                    source_times.append(latest_datetime)
            if previous_datetime_raw:
                quality["prev_buy1_datetime_items"] += 1
                if previous_datetime is None:
                    timestamp_invalid = True
                else:
                    previous_times.append(previous_datetime)
                    source_times.append(previous_datetime)
            if timestamp_invalid:
                quality["invalid_timestamp_items"] += 1

            source_datetime = latest_datetime or previous_datetime
            error_info = str(item.get("error_info") or "").strip().lower()
            stale_from_error = any(
                marker in error_info for marker in ("过时", "stale", "outdated")
            )
            is_stale = stale_from_error or bool(
                source_datetime is not None
                and current_time - source_datetime > stale_after
            )
            if is_stale:
                quality["stale_items"] += 1

            raw_unit = poecurrency_raw_unit(item)
            if not raw_unit:
                quality["missing_unit_items"] += 1

            api_id = poecurrency_api_id(name)
            unit = poecurrency_item_unit(item)
            if not unit:
                quality["unknown_unit_items"] += 1
                quality["skipped_unknown_unit"] += 1
                unknown_units.add(raw_unit)
                continue
            explicit_exalted, explicit_field = poecurrency_explicit_exalted_price(item)
            explicit_exalted = cn_positive(explicit_exalted)
            reference_currency = (api_id in {"divine", "exalted"} or name in CN_CHAOS_NAMES
                                  or english_name == "Chaos Orb")
            reference_key = "" if reference_currency else cn_reference_key(english_name)
            comparable = (references or {}).get(reference_key, {}).get(unit, {})
            fresh = not is_stale and not timestamp_invalid and (not source_datetime or source_datetime <= current_time)
            book = (books or {}).get(name)
            unit_state: QuoteUnitState = "unchanged"
            if not reference_currency and raw_unit:
                item, unit_state = prepare_quote(
                    item, book, unit=unit, base="e", rate=transition_rate,
                    references=tuple(comparable.values()) if fresh else (),
                    chaos_rate=transition_chaos_rate,
                )
            if not reference_currency:
                review.record(item, book, unit_state)
            decision = select_cn_price(
                item, divine=api_id == "divine", unit_state=unit_state,
                references=None if reference_currency else tuple(comparable.values()),
            )
            price, price_field = decision.price, decision.field
            explicit_rejected = False
            if not price and explicit_exalted and not item_has_error and not decision.flags:
                price = explicit_exalted
                price_field = f"{explicit_field}_api_exalted"
                unit = "e"
            elif api_id == "divine" and explicit_exalted and unit == "e":
                # A derived e field must never bypass the exchange-rate guard.
                if price and decimal_spread_ratio(price, explicit_exalted) <= Decimal("1.25"):
                    price = explicit_exalted
                    price_field = f"{explicit_field}_api_exalted"
                else:
                    explicit_rejected = True
            if decision.flags:
                quality["price_flagged_items"] += 1
            for reason in decision.flags:
                quality["pricing_reasons"][reason] = quality["pricing_reasons"].get(reason, 0) + 1
                if reason in {"listing_jump_quarantined", "history_window_quarantined", "wide_spread"}:
                    quality[reason + "_items"] += 1
            if price <= 0:
                quality["skipped_no_price"] += 1
                if decision.quarantined:
                    quality["quarantined_unpriced"].append({
                        "api_id": api_id, "name": name, "english_name": english_name,
                    })
                continue

            quality_flags = list(decision.flags)
            if explicit_rejected:
                quality_flags.append("explicit_price_rejected")
                quality["explicit_price_rejected_items"] += 1
            if item_has_error:
                quality_flags.append("error")
            if anomaly_count:
                quality_flags.append("anomaly")
            if is_stale:
                quality_flags.append("stale")
            if not raw_unit:
                quality_flags.append("unit_defaulted")
            if "yesterday" in price_field:
                quality["yesterday_fallback_items"] += 1
                quality_flags.append("yesterday_fallback")

            candidates.append(
                {
                    "api_id": api_id,
                    "item": item,
                    "reference_key": reference_key,
                    "bids": book.bids if book and book.only_buy else (),
                    "decision": decision,
                    "market_eligible": bool(raw_unit and fresh),
                    "name": name,
                    "category_label": category_label,
                    "price": price,
                    "price_field": price_field,
                    "explicit_exalted": explicit_exalted,
                    "explicit_field": explicit_field,
                    "unit": unit,
                    "english_name": english_name,
                    "source_timestamp": latest_datetime_raw or previous_datetime_raw,
                    "quality_flags": tuple(quality_flags),
                    "source_metadata": {**poecurrency_item_metadata(item), "quote_unit": unit},
                }
            )
            quality["valid_price_items"] += 1

    quality.update(review.summary())
    quality["categories"] = category_labels
    quality["category_stats"] = category_stats
    quality["empty_categories"] = empty_category_labels
    quality["field_set"] = sorted(schema_fields)
    quality["unknown_units"] = sorted(unit for unit in unknown_units if unit)
    for prefix, values in (
        ("latest_datetime", latest_times),
        ("prev_buy1_datetime", previous_times),
        ("source_timestamp", source_times),
    ):
        if values:
            quality[f"{prefix}_min"] = min(values).isoformat(timespec="seconds")
            quality[f"{prefix}_max"] = max(values).isoformat(timespec="seconds")

    divine_candidates = [
        candidate
        for candidate in candidates
        if candidate["api_id"] == "divine" and candidate["unit"] == "e"
    ]
    if divine_candidates:
        selected_divine = max(
            divine_candidates,
            key=lambda candidate: poecurrency_quality_rank(
                candidate["quality_flags"],
                candidate["source_timestamp"],
                candidate["price"],
            ),
        )
        divine_exalted = selected_divine["price"]

    chaos_candidates = [
        candidate
        for candidate in candidates
        if (candidate["name"] in CN_CHAOS_NAMES or candidate["english_name"] == "Chaos Orb")
        and candidate["unit"] == "e"
    ]
    if chaos_candidates:
        selected_chaos = max(
            chaos_candidates,
            key=lambda candidate: poecurrency_quality_rank(
                candidate["quality_flags"],
                candidate["source_timestamp"],
                candidate["price"],
            ),
        )
        chaos_exalted = selected_chaos["price"]
    elif divine_exalted > 0:
        chaos_divine_candidates = [
            candidate
            for candidate in candidates
            if (candidate["name"] in CN_CHAOS_NAMES or candidate["english_name"] == "Chaos Orb")
            and candidate["unit"] == "d"
        ]
        if chaos_divine_candidates:
            selected_chaos = max(
                chaos_divine_candidates,
                key=lambda candidate: poecurrency_quality_rank(
                    candidate["quality_flags"],
                    candidate["source_timestamp"],
                    candidate["price"],
                ),
            )
            chaos_exalted = selected_chaos["price"] * divine_exalted

    market_quotes = []
    if references:
        for c in candidates:
            # Hidden quotes can only recover on a corroborated local side.
            visible = ((c["unit"] == "d" and not divine_exalted)
                       or (c["unit"] == "c" and not chaos_exalted)
                       or poecurrency_price_to_exalted(c["price"], c["unit"], divine_exalted, chaos_exalted) >= 1)
            market_quotes.append(MarketQuote(
                c["api_id"], c["reference_key"], c["category_label"], c["unit"],
                c["item"], c["decision"], c["market_eligible"], hidden=not visible, bids=c["bids"],
            ))
    adjustments, quality["market_calibration"] = calibrate_market(market_quotes, references or {})
    best: dict[str, PriceObservation] = {}
    for candidate in candidates:
        price = candidate["price"]
        unit = candidate["unit"]
        api_id = candidate["api_id"]
        adjustment = adjustments.get(api_id)
        if adjustment:
            price = adjustment.price
            candidate["price_field"] += f"/before={candidate['price']}{unit}"
            candidate["source_metadata"]["market_adjustment"] = adjustment.detail
            if not candidate["quality_flags"]:
                quality["price_flagged_items"] += 1
            candidate["quality_flags"] += (adjustment.flag,)
            reasons = quality["pricing_reasons"]
            reasons[adjustment.flag] = reasons.get(adjustment.flag, 0) + 1
        price_exalted = poecurrency_price_to_exalted(price, unit, divine_exalted, chaos_exalted)
        if api_id == "divine" and unit == "d" and divine_exalted > 0:
            price_exalted = divine_exalted
        is_chaos_item = candidate["name"] in CN_CHAOS_NAMES or candidate["english_name"] == "Chaos Orb"
        native_divine_only = unit == "d" and divine_exalted <= 0 and api_id != "divine"
        native_chaos_only = unit == "c" and chaos_exalted <= 0 and not is_chaos_item
        native_only = native_divine_only or native_chaos_only
        if price_exalted <= 0 and not native_only:
            quality["skipped_missing_divine_ratio"] += 1
            continue

        explicit_exalted = candidate["explicit_exalted"]
        if explicit_exalted and api_id != "divine":
            if (not adjustment and price_exalted > 0
                    and not {"only_buy", "quote_unit_changed"}.intersection(candidate["quality_flags"])
                    and decimal_spread_ratio(price_exalted, explicit_exalted) <= Decimal("1.25")):
                price_exalted = explicit_exalted
                candidate["price_field"] = f"{candidate['explicit_field']}_api_exalted"
                unit = "e"
            else:
                candidate["quality_flags"] += ("explicit_price_rejected",)
                quality["explicit_price_rejected_items"] += 1

        unit_note = unit
        native_currency = ""
        if native_divine_only:
            quality["native_currency_items"] = quality.get("native_currency_items", 0) + 1
            candidate["quality_flags"] += ("missing_divine_ratio",)
            unit_note = "d_native_no_exchange_rate"
            native_currency = "divine"
        elif native_chaos_only:
            quality["native_currency_items"] = quality.get("native_currency_items", 0) + 1
            candidate["quality_flags"] += ("missing_chaos_ratio",)
            unit_note = "c_native_no_exchange_rate"
            native_currency = "chaos"
        elif unit == "d":
            unit_note = f"d_to_e@{divine_exalted}"
        elif unit == "c":
            unit_note = f"c_to_e@{chaos_exalted}"
        obs = PriceObservation(
            api_id=api_id,
            en_name=candidate["name"],
            category=f"cn:{candidate['category_label']}",
            price_exalted=price_exalted,
            value_traded=Decimal("0"),
            source_pair=(
                f"poecurrency.top/{candidate['category_label']}/"
                f"{candidate['price_field']}/{unit_note}"
                + (f"; quality={','.join(candidate['quality_flags'])}"
                   if candidate["quality_flags"] else "")
            ),
            english_name=candidate["english_name"],
            source_timestamp=candidate["source_timestamp"],
            quality_flags=candidate["quality_flags"],
            source_metadata=candidate["source_metadata"],
            native_price=price if native_only else Decimal("0"),
            native_currency=native_currency,
        )
        old = best.get(api_id)
        if old is None or poecurrency_quality_rank(
            obs.quality_flags, obs.source_timestamp, obs.price_exalted
        ) > poecurrency_quality_rank(
            old.quality_flags, old.source_timestamp, old.price_exalted
        ):
            best[api_id] = obs

    if "divine" not in best and divine_exalted > 0:
        best["divine"] = PriceObservation(
            api_id="divine",
            en_name="Divine Orb",
            category="cn:currency",
            price_exalted=divine_exalted,
            value_traded=Decimal("0"),
            source_pair="poecurrency.top/divine/e",
        )
    quality["candidate_count"] = len(candidates)
    quality["observation_count"] = len(best)
    quality["divine_rate_available"] = divine_exalted > 0
    quality["chaos_rate_available"] = chaos_exalted > 0
    return best, quality


def collect_poecurrency_observations(
    summary: Any,
) -> dict[str, PriceObservation]:
    observations, _quality = collect_poecurrency_observations_with_quality(summary)
    return observations


def collect_price_observations(snapshot_pairs: list[dict[str, Any]]) -> dict[str, list[PriceObservation]]:
    by_api_id: dict[str, list[PriceObservation]] = {}
    for pair in snapshot_pairs:
        c1 = pair["CurrencyOne"]
        c2 = pair["CurrencyTwo"]
        pair_name = f"{c1['Text']} / {c2['Text']}"
        for currency_key, data_key in [
            ("CurrencyOne", "CurrencyOneData"),
            ("CurrencyTwo", "CurrencyTwoData"),
        ]:
            currency = pair[currency_key]
            side_data = pair[data_key]
            price = to_decimal(side_data.get("RelativePrice"))
            if price <= 0:
                continue
            value_traded = to_decimal(side_data.get("ValueTraded"))
            api_id = currency["ApiId"]
            by_api_id.setdefault(api_id, []).append(
                PriceObservation(
                    api_id=api_id,
                    en_name=currency["Text"],
                    category=currency.get("CategoryApiId") or "",
                    price_exalted=price,
                    value_traded=value_traded,
                    source_pair=pair_name,
                    source_metadata={"base_item_type_id": currency.get("BaseItemTypeId")},
                )
            )
    return by_api_id


def choose_best_prices(
    observations: dict[str, list[PriceObservation]],
    reference_currencies: list[dict[str, Any]],
) -> dict[str, PriceObservation]:
    best: dict[str, PriceObservation] = {}
    for api_id, items in observations.items():
        # Highest traded value tends to match the visible high-confidence market rows.
        best[api_id] = max(items, key=lambda item: (item.value_traded, item.price_exalted))

    for ref in reference_currencies:
        api_id = ref["ApiId"]
        rate = to_decimal(ref.get("RelativePrice"))
        # Being listed as a reference is not evidence of a 1:1 exchange rate.
        if rate <= 0:
            continue
        if api_id not in best:
            best[api_id] = PriceObservation(
                api_id=api_id,
                en_name=ref["Text"],
                category="currency",
                price_exalted=rate,
                value_traded=Decimal("0"),
                source_pair="ReferenceCurrencies",
            )
        elif rate == Decimal("1"):
            best[api_id] = PriceObservation(
                api_id=api_id,
                en_name=ref["Text"],
                category="currency",
                price_exalted=Decimal("1"),
                value_traded=Decimal("0"),
                source_pair="ReferenceCurrencies",
            )
    return best


def add_unique_observations(
    best: dict[str, PriceObservation], unique_items: list[dict[str, Any]]
) -> None:
    for item in unique_items:
        price = to_decimal(item.get("CurrentPrice"))
        if price <= 0:
            continue
        unique_id = item.get("UniqueItemId") or item.get("ItemId")
        name = (item.get("Name") or item.get("Text") or "").strip()
        if not unique_id or not name:
            continue
        api_id = f"unique:{unique_id}"
        best[api_id] = PriceObservation(
            api_id=api_id,
            en_name=name,
            category=f"unique:{item.get('CategoryApiId') or ''}",
            price_exalted=price,
            value_traded=to_decimal(item.get("CurrentQuantity")),
            source_pair=f"Unique/{item.get('CategoryApiId') or ''}",
        )


def price_observation_merge_key(obs: PriceObservation) -> str:
    if obs.api_id in {"divine", "exalted"}:
        return obs.api_id
    prefix = "unique" if obs.api_id.startswith("unique:") else "item"
    normalized = normalize_name(obs.en_name)
    return f"{prefix}:{normalized or obs.api_id}"


def merge_price_source_results(
    results: list[PriceSourceResult],
) -> dict[str, PriceObservation]:
    # UniqueArmours is the authoritative POE2 unique-armour feed.  Process
    # those observations first so the generic poe2scout/fallback rows cannot
    # silently replace a valid poe.ninja quote for the same display name.
    ordered_entries: list[tuple[int, int, PriceObservation]] = []
    for result_index, result in enumerate(results):
        reference = (result.prices or {}).get('divine')
        for observation in (result.prices or {}).values():
            if reference and reference.price_exalted > 0:
                observation = replace(observation, source_metadata={
                    **observation.source_metadata,
                    'display_source_divine_exalted': str(reference.price_exalted),
                })
            is_primary_unique_armour = (
                result.source == "poe-ninja"
                and observation.category.lower() == "unique:uniquearmours"
            )
            ordered_entries.append(
                (0 if is_primary_unique_armour else 1, result_index, observation)
            )
    ordered_entries.sort(key=lambda entry: (entry[0], entry[1]))
    merged_by_key: dict[str, PriceObservation] = {}
    for _priority, _result_index, obs in ordered_entries:
        key = price_observation_merge_key(obs)
        if key not in merged_by_key:
            merged_by_key[key] = obs

    merged: dict[str, PriceObservation] = {}
    for obs in merged_by_key.values():
        if obs.api_id not in merged:
            merged[obs.api_id] = obs
    return merged


def divine_price_exalted(best: dict[str, PriceObservation]) -> Decimal:
    obs = best.get("divine")
    if obs and obs.price_exalted > 0:
        return obs.price_exalted
    raise ValueError("cannot determine real-time Divine/Exalted ratio from price source")


def divine_exalted_ratio_summary(divine_exalted: Decimal) -> dict[str, str]:
    if divine_exalted <= 0:
        return {"divine_orb": "1", "exalted_orb": "", "text": "国服神圣/崇高汇率不可用，保留原币种报价"}
    return {
        "divine_orb": "1",
        "exalted_orb": str(divine_exalted),
        "text": f"1 Divine Orb = {divine_exalted} Exalted Orb",
    }


def format_price(price_exalted: Decimal, divine_exalted: Decimal, chaos_exalted: Decimal = Decimal(0)) -> str:
    if price_exalted <= 0:
        return ""
    return format_value(price_exalted, {'exalted': Decimal(1),
                        'chaos': chaos_exalted, 'divine': divine_exalted})


from poe2_tablet_prices import (
    _tablet_text_key, _tablet_price_from_row, fetch_tablet_affix_prices,
    fetch_poe_ninja_precursor_tablets, _append_tablet_price_to_csd,
    _redirect_tablet_base_items,
    resolve_latest_tablet_league, fetch_tablet_display_rates,
    fetch_poe_ninja_unique_tablets, price_tablet_names,
)
from poe2_tablet_worker import TabletWorkerAccessViolation, build_tablet_affix_resources_isolated, child_python_command
from poe2_tablet_refs import clean_tablet_layer, ENGLISH_BASEITEMS
from poe2_whole_tablets import fetch_cn_whole_tablets, apply_whole_tablet_display, UNIQUE_TABLET_NAMES
from poe2_tablet_display import format_value
from fractions import Fraction


def apply_cn_whole_tablet_names(patched_dat, output_zip, game_path, report, color_thresholds=None):
    """Apply only display names, retaining any successful affix inheritance."""
    if game_path.replace('\\', '/').lower() == ENGLISH_BASEITEMS:
        return []  # English BaseType remains unchanged for item filters.
    original = patched_dat.read_bytes()
    updated, rows = price_tablet_names(original, report.get('base_prices', {}), color_thresholds)
    if not rows:
        return []
    zip_backup = output_zip.read_bytes()
    try:
        upsert_zip_entry(output_zip, game_path, updated)
        atomic_write_bytes(patched_dat, updated)
    except Exception:
        atomic_write_bytes(output_zip, zip_backup)
        atomic_write_bytes(patched_dat, original)
        raise
    return rows


def is_chaos_orb(obs: PriceObservation) -> bool:
    return (obs.api_id in {"chaos", "poe2db:chaos"}
            or obs.en_name in CN_CHAOS_NAMES
            or obs.english_name == "Chaos Orb")


def is_reference_currency(obs: PriceObservation) -> bool:
    return obs.api_id in {"divine", "exalted"} or is_chaos_orb(obs)


def has_name_price(obs: PriceObservation) -> bool:
    return bool(obs.display_price) and (
        obs.price_exalted >= 1 or (obs.native_currency in {"divine", "chaos"} and obs.native_price > 0)
    )


def apply_display_prices(
    prices: dict[str, PriceObservation], divine_exalted: Decimal, display_rates=None
) -> None:
    rates = display_rates or price_display_rates(prices, divine_exalted)
    for obs in prices.values():
        if obs.native_currency in {"divine", "chaos"} and obs.native_price > 0:
            obs.display_price = ("" if is_reference_currency(obs)
                                 else format_value(obs.native_price, {obs.native_currency: Decimal(1)}))
            continue
        source_divine = obs.source_metadata.get('display_source_divine_exalted', str(divine_exalted))
        scale = (Fraction(1) if Fraction(source_divine) == Fraction(rates['divine'])
                 else Fraction(rates['divine']) / Fraction(source_divine))
        obs.source_metadata['display_source_divine_exalted'] = str(source_divine)
        obs.display_price = ("" if is_reference_currency(obs) or obs.price_exalted <= 0
                             else format_value(Fraction(obs.price_exalted) * scale, rates))


def price_display_rates(prices, divine_exalted):
    """Rates come only from this market's validated observation set."""
    rates = {'exalted': Decimal(1), 'divine': divine_exalted}
    for obs in prices.values():
        if is_chaos_orb(obs) and obs.price_exalted > 0:
            source_divine = Decimal(obs.source_metadata.get('display_source_divine_exalted', str(divine_exalted)))
            rates['chaos'] = (obs.price_exalted if source_divine == divine_exalted else
                              Fraction(obs.price_exalted) * Fraction(divine_exalted) / Fraction(source_divine))
            break
    return rates


def price_display_audit(prices, rates, source):
    return {'source': source, 'rates_exalted': {key: str(value) for key, value in rates.items()},
            'observations': [dict(api_id=obs.api_id, name=obs.en_name, category=obs.category,
                price_exalted=str(obs.price_exalted), display_price=obs.display_price,
                source_divine_exalted=obs.source_metadata.get('display_source_divine_exalted', str(rates['divine'])),
                native_price=str(obs.native_price), native_currency=obs.native_currency,
                reference_hidden=is_reference_currency(obs),
                below_name_threshold=obs.price_exalted < 1 and not obs.native_currency,
                source_pair=obs.source_pair) for obs in prices.values()]}


_THIRD_PARTY_PREFIX_RE = re.compile(r"^[◆✿★☆❖●▲■♦♠♣♥]+")
_THIRD_PARTY_TRAILING_BRACKET_RE = re.compile(r"(?:\s*\[[^\]\r\n|]+\])+$")


def strip_third_party_name_annotations(name: str) -> str:
    """Strip common third-party visual markers/tags for lookup aliasing only."""
    cleaned = strip_existing_price(name).strip()
    cleaned = _THIRD_PARTY_PREFIX_RE.sub("", cleaned).strip()
    cleaned = _THIRD_PARTY_TRAILING_BRACKET_RE.sub("", cleaned).strip()
    return cleaned


def match_prices_to_base_items(
    prices: dict[str, PriceObservation],
    base_pairs: list[BaseItemPair],
    client: RetryingRequests,
    use_poe2db: bool,
    max_workers: int,
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    # Several game metadata rows intentionally share one visible item name
    # (for example currency and quest aliases for pinnacle fragments). Keep
    # every alias so a price is not tied to whichever row happened to be last
    # in BaseItemTypes.
    by_en: dict[str, list[BaseItemPair]] = {}
    by_en_norm: dict[str, list[BaseItemPair]] = {}
    by_tc: dict[str, list[BaseItemPair]] = {}
    by_id = {pair.metadata_path: pair for pair in base_pairs if pair.metadata_path.startswith("Metadata/Items/")}
    for pair in base_pairs:
        if pair.en_name:
            by_en.setdefault(pair.en_name, []).append(pair)
            normalized_en = normalize_name(pair.en_name)
            if normalized_en:
                by_en_norm.setdefault(normalized_en, []).append(pair)
        if pair.tc_name:
            by_tc.setdefault(pair.tc_name, []).append(pair)
            alias = strip_third_party_name_annotations(pair.tc_name)
            if alias and alias != pair.tc_name:
                by_tc.setdefault(alias, []).append(pair)

    matched: list[dict[str, str]] = []
    missing: list[dict[str, str]] = []
    pending_poe2db: list[PriceObservation] = []

    for obs in prices.values():
        if obs.api_id.startswith("unique:"):
            continue
        if not has_name_price(obs):
            continue
        pairs = by_en.get(obs.en_name) or by_en_norm.get(normalize_name(obs.en_name), [])
        # Scout may retain a pre-rename label. Use only its exact in-game ID
        # when neither name matches, without extending it to same-name aliases.
        source = obs.source_pair
        item_id = obs.source_metadata.get("base_item_type_id")
        if not pairs and isinstance(item_id, str) and item_id in by_id:
            pairs = [by_id[item_id]]
            source += "; matched_by=BaseItemTypeId"
        price = obs.display_price
        if pairs and price:
            for pair in pairs:
                matched.append(
                    {
                        "metadata_path": pair.metadata_path,
                        "name": pair.tc_name,
                        "price": price,
                        "new_name": "",
                        "en_name": pair.en_name or obs.en_name,
                        "api_id": obs.api_id,
                        "price_exalted": str(obs.price_exalted),
                        "source_pair": source,
                    }
                )
        elif use_poe2db and price:
            pending_poe2db.append(obs)
        else:
            missing.append(
                {
                    "api_id": obs.api_id,
                    "en_name": obs.en_name,
                    "reason": "not found in local BaseItemTypes",
                }
            )

    if pending_poe2db:
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            future_to_obs = {
                pool.submit(fetch_poe2db_translation, client, obs.en_name): obs
                for obs in pending_poe2db
            }
            for future in as_completed(future_to_obs):
                obs = future_to_obs[future]
                price = obs.display_price
                try:
                    tc_name = future.result()
                except Exception:
                    tc_name = None
                pairs = by_tc.get(tc_name or "", [])
                if pairs and price:
                    for pair in pairs:
                        matched.append(
                            {
                                "metadata_path": pair.metadata_path,
                                "name": pair.tc_name,
                                "price": price,
                                "new_name": "",
                                "en_name": obs.en_name,
                                "api_id": obs.api_id,
                                "price_exalted": str(obs.price_exalted),
                                "source_pair": f"{obs.source_pair}; poe2db={tc_name}",
                            }
                        )
                else:
                    missing.append(
                        {
                            "api_id": obs.api_id,
                            "en_name": obs.en_name,
                            "poe2db_tw": tc_name or "",
                            "reason": "not found by poe2db/local TC name",
                        }
                    )

    # Same metadata can appear through several API ids; keep the highest price.
    dedup: dict[str, dict[str, str]] = {}
    for row in matched:
        old = dedup.get(row["metadata_path"])
        if old is None or Decimal(row["price_exalted"]) > Decimal(old["price_exalted"]):
            dedup[row["metadata_path"]] = row
    return sorted(dedup.values(), key=lambda r: r["name"]), missing


def match_cn_prices_to_base_items(
    prices: dict[str, PriceObservation],
    base_pairs: list[BaseItemPair],
    quality: dict[str, Any] | None = None,
    *,
    hidden_paths: set[str] | None = None,
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    by_tc: dict[str, list[BaseItemPair]] = {}
    by_en: dict[str, list[BaseItemPair]] = {}

    def add_aliases(
        index: dict[str, list[BaseItemPair]],
        names: set[str],
        pair: BaseItemPair,
    ) -> None:
        for name in names:
            normalized = normalize_market_name(name)
            if normalized:
                index.setdefault(normalized, []).append(pair)

    for pair in base_pairs:
        add_aliases(
            by_tc,
            {
                pair.tc_name,
                strip_existing_price(pair.tc_name),
                strip_third_party_name_annotations(pair.tc_name),
            },
            pair,
        )
        add_aliases(
            by_en,
            {
                pair.en_name,
                strip_existing_price(pair.en_name),
                strip_third_party_name_annotations(pair.en_name),
            },
            pair,
        )

    def select_localized_aliases(
        candidates: list[BaseItemPair], english_name: str
    ) -> list[BaseItemPair]:
        if len(candidates) <= 1:
            return candidates
        normalized_english = normalize_market_name(english_name)
        if normalized_english:
            english_matches = [
                pair
                for pair in candidates
                if normalize_market_name(pair.en_name) == normalized_english
            ]
            if english_matches:
                return english_matches

        candidate_english_names = {
            normalize_market_name(pair.en_name)
            for pair in candidates
            if pair.en_name
        }
        if len(candidate_english_names) > 1:
            # A localized translation collision is not enough evidence to
            # apply one market price to unrelated English items.
            return []
        return candidates

    by_id = {pair.metadata_path: pair for pair in base_pairs}
    quarantined = (quality or {}).get("quarantined_unpriced", [])
    quoted_names = {obs.en_name for obs in prices.values()} | {r["name"] for r in quarantined}

    def resolve(name: str, english: str) -> tuple[list[BaseItemPair], str]:
        rename = CN_RENAME_BY_NAME.get(name)
        if rename:
            # A current quote wins even if hidden or quarantined. Never take
            # the higher of two quotes merely because the feed still lists both.
            if name == rename.old_cn and rename.new_cn in quoted_names:
                return [], "superseded"
            key = cn_reference_key(rename.new_en)
            if english and cn_reference_key(english) != key:
                return [], "conflicting_name"
            pairs = []
            for path in rename.paths:
                pair = by_id.get(path)
                if not pair:
                    continue
                if pair.en_name:
                    if cn_reference_key(strip_third_party_name_annotations(pair.en_name)) != key:
                        continue
                elif strip_third_party_name_annotations(pair.tc_name) not in (rename.old_cn, rename.new_cn):
                    continue
                pairs.append(pair)
            return pairs, "currency_rename"
        pairs = select_localized_aliases(by_tc.get(normalize_market_name(name), []), english)
        if not pairs and english:
            return by_en.get(normalize_market_name(english), []), "english_alias"
        return pairs, "localized_name"

    if hidden_paths is not None:
        for record in quarantined:
            if record["api_id"] in prices:
                continue
            pairs, _ = resolve(record["name"], record["english_name"])
            hidden_paths.update(pair.metadata_path for pair in pairs)

    matched: list[tuple[dict[str, str], str]] = []
    missing: list[dict[str, str]] = []
    for obs in prices.values():
        visible = has_name_price(obs)
        if not visible and (hidden_paths is None or obs.price_exalted <= 0):
            continue
        pairs, match_method = resolve(obs.en_name, obs.english_name)
        if match_method == "superseded":
            continue
        if not visible:
            # Resolve aliases exactly as for visible quotes, but keep these
            # paths out of both the price list and international gap filling.
            hidden_paths.update(pair.metadata_path for pair in pairs)
            continue
        if pairs:
            for pair in pairs:
                matched.append(
                    (
                        {
                            "metadata_path": pair.metadata_path,
                            "name": pair.tc_name,
                            "price": obs.display_price,
                            "new_name": "",
                            "en_name": obs.english_name or obs.en_name,
                            "api_id": obs.api_id,
                            "price_exalted": str(obs.price_exalted),
                            "source_pair": (obs.source_pair + "; matched_by=currency_rename"
                                            if match_method == "currency_rename" else obs.source_pair),
                        },
                        match_method,
                    )
                )
        else:
            missing.append(
                {
                    "api_id": obs.api_id,
                    "en_name": obs.en_name,
                    "reason": (
                        "not found by localized name or poecurrency engname in local BaseItemTypes"
                        if obs.english_name
                        else "not found in local Simplified Chinese BaseItemTypes"
                    ),
                }
            )

    dedup: dict[str, dict[str, str]] = {}
    match_methods: dict[str, str] = {}
    for row, match_method in matched:
        old = dedup.get(row["metadata_path"])
        if old is None or Decimal(row["price_exalted"]) > Decimal(old["price_exalted"]):
            dedup[row["metadata_path"]] = row
            match_methods[row["metadata_path"]] = match_method
    if quality is not None:
        quality["localized_name_matches"] = sum(
            method == "localized_name" for method in match_methods.values()
        )
        quality["english_alias_matches"] = sum(
            method == "english_alias" for method in match_methods.values()
        )
        quality["currency_rename_matches"] = sum(
            method == "currency_rename" for method in match_methods.values()
        )
        quality["unmatched_observations"] = len(missing)
    return sorted(dedup.values(), key=lambda r: r["name"]), missing


def merge_primary_with_fallback_rows(
    primary: list[dict[str, str]],
    fallback: list[dict[str, str]],
    source: str,
    hidden_paths: set[str],
) -> tuple[list[dict[str, str]], int]:
    merged: dict[str, dict[str, str]] = {
        row["metadata_path"]: row for row in primary if row.get("metadata_path")
    }
    added = 0
    for row in fallback:
        metadata_path = row.get("metadata_path", "")
        if not metadata_path or metadata_path in merged or metadata_path in hidden_paths:
            continue
        row = dict(row)
        row["source_pair"] = f"{row.get('source_pair', '')}; fallback={source}"
        merged[metadata_path] = row
        added += 1
    return sorted(merged.values(), key=lambda r: r["name"]), added


def decimal_ratio(a: Decimal, b: Decimal) -> Decimal:
    if a <= 0 or b <= 0:
        return Decimal("0")
    high = max(a, b)
    low = min(a, b)
    return high / low


def cn_price_divine_value(row: dict[str, str], divine_exalted: Decimal) -> Decimal:
    price_exalted = to_decimal(row.get("price_exalted"))
    if price_exalted <= 0 or divine_exalted <= 0:
        return Decimal("0")
    return price_exalted / divine_exalted


def annotate_high_value_reference_rows(
    primary: list[dict[str, str]],
    fallback: list[dict[str, str]],
    primary_divine_exalted: Decimal,
    fallback_divine_exalted: Decimal,
    min_divine: Decimal,
    max_ratio: Decimal,
) -> tuple[list[dict[str, str]], int]:
    if min_divine <= 0 or max_ratio <= 0:
        return primary, 0

    fallback_by_metadata = {
        row["metadata_path"]: row for row in fallback if row.get("metadata_path")
    }
    divergent = 0
    checked: list[dict[str, str]] = []
    for row in primary:
        metadata_path = row.get("metadata_path", "")
        fallback_row = fallback_by_metadata.get(metadata_path)
        if not fallback_row:
            checked.append(row)
            continue

        primary_divine = cn_price_divine_value(row, primary_divine_exalted)
        fallback_divine = cn_price_divine_value(fallback_row, fallback_divine_exalted)
        if (
            fallback_divine < min_divine
            or decimal_ratio(primary_divine, fallback_divine) <= max_ratio
        ):
            checked.append(row)
            continue

        annotated = dict(row)
        annotated["source_pair"] = (
            f"{row.get('source_pair', '')}; "
            f"international_price_deviation={fallback_divine}D; "
            f"reference_source={fallback_row.get('source_pair', '')}"
        )
        checked.append(annotated)
        divergent += 1

    return sorted(checked, key=lambda r: r["name"]), divergent


def fallback_rows_from_prices(
    source: str,
    prices: dict[str, PriceObservation],
    base_pairs: list[BaseItemPair],
    client: RetryingRequests,
    use_poe2db: bool,
    max_workers: int,
) -> tuple[list[dict[str, str]], list[dict[str, str]], Decimal]:
    divine_exalted = divine_price_exalted(prices)
    apply_display_prices(prices, divine_exalted)
    if source == "poe2db-economy":
        rows, missing = match_cn_prices_to_base_items(prices, base_pairs)
    else:
        rows, missing = match_prices_to_base_items(
            prices,
            base_pairs,
            client=client,
            use_poe2db=use_poe2db,
            max_workers=max(1, max_workers),
        )
    return rows, missing, divine_exalted


def apply_fallback_rows(
    primary_rows: list[dict[str, str]],
    fallback_rows_by_source: list[tuple[str, list[dict[str, str]]]],
    hidden_paths: set[str],
) -> tuple[list[dict[str, str]], dict[str, int]]:
    rows = primary_rows
    counts: dict[str, int] = {}
    for source, fallback_rows in fallback_rows_by_source:
        rows, added = merge_primary_with_fallback_rows(rows, fallback_rows, source, hidden_paths)
        counts[source] = added
    return rows, counts


def evaluate_local_match_gate(
    rows: list[dict[str, str]],
    base_pairs: list[BaseItemPair],
    *,
    enabled: bool,
    low_match_warning_count: int = 25,
) -> dict[str, Any]:
    if not enabled:
        return {"state": "not-applicable", "ratio": 0.0, "warning": ""}
    if not base_pairs:
        return {
            "state": "unavailable",
            "ratio": 0.0,
            "warning": (
                "local BaseItemTypes yielded no matchable rows; "
                "existing labels will be preserved"
            ),
        }
    if not rows:
        raise ValueError(
            "all enabled price sources produced zero matches for the current BaseItemTypes"
        )
    ratio = len(rows) / len(base_pairs) if base_pairs else 0.0
    if len(rows) < low_match_warning_count:
        return {
            "state": "degraded",
            "ratio": ratio,
            "warning": (
                f"local BaseItemTypes match count is unusually low ({len(rows)}); "
                "unmatched existing labels will be preserved"
            ),
        }
    return {"state": "ok", "ratio": ratio, "warning": ""}


def write_csv(path: Path, rows: list[dict[str, str]], fieldnames: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow({field: row.get(field, "") for field in fieldnames})


def write_local_price_coverage(out_dir: Path, base_pairs: list[BaseItemPair],
                               rows: list[dict[str, str]], enabled: bool) -> dict[str, Any]:
    """Reverse direction of missing_prices.csv: every local base ID, not every web quote.

    This is ordinary BaseItemTypes coverage, not a census of tradable items;
    unique Words, tablet layers and variant listings are separate markets.
    """
    prices = {r["metadata_path"]: r for r in rows if r.get("price")}
    inventory = []
    for pair in base_pairs:
        quote = prices.get(pair.metadata_path) if enabled else None
        inventory.append({"metadata_path": pair.metadata_path, "en_name": pair.en_name, "name": pair.tc_name,
                          "price": quote["price"] if quote else "",
                          "source_pair": quote.get("source_pair", "") if quote else "",
                          "status": "quoted" if quote else "no_safe_base_quote" if enabled else "disabled"})
    write_csv(out_dir / "local_base_price_coverage.csv", inventory,
              ["metadata_path", "en_name", "name", "price", "source_pair", "status"])
    quoted = sum(r["status"] == "quoted" for r in inventory)
    return {"enabled": enabled, "local_base_ids": len(inventory), "quoted": quoted,
            "no_safe_base_quote": len(inventory) - quoted if enabled else 0,
            "report": "local_base_price_coverage.csv"}


def run_patch_builder(
    patch_script: Path,
    tc_baseitems: Path,
    prices_csv: Path,
    output_zip: Path,
    report: Path,
    mode: str,
    patched_dat: Path | None,
    game_path: str | None,
    preserve_unmatched_existing_price: bool = False,
    clear_price_paths: set[str] | None = None,
    colorize_price: bool = True,
    price_palette: tuple[str, ...] = DEFAULT_PALETTE,
    divine_exalted: Decimal | Fraction | float | str | None = None,
    chaos_exalted: Decimal | Fraction | float | str | None = None,
) -> None:
    def _format_rate(value: Decimal | Fraction | float | str | None) -> str:
        if value is None or value == "":
            return ""
        if isinstance(value, Fraction):
            if value <= 0:
                return ""
            return f"{float(value):.6f}".rstrip("0").rstrip(".")
        try:
            parsed = Decimal(str(value))
        except (InvalidOperation, ValueError):
            return ""
        if not parsed.is_finite() or parsed <= 0:
            return ""
        return str(parsed)

    progress("生成 BaseItemTypes 价格补丁包")
    cmd = [
        *child_python_command(),
        str(patch_script),
        "build",
        "--source",
        str(tc_baseitems),
        "--prices",
        str(prices_csv),
        "--output-zip",
        str(output_zip),
        "--report",
        str(report),
        "--mode",
        mode,
        "--keep-existing-price",
    ]
    if colorize_price and mode == "append":
        cmd.append("--colorize-price")
        if price_palette != DEFAULT_PALETTE:
            cmd.extend(["--price-palette", ",".join(price_palette)])
        de_text = _format_rate(divine_exalted)
        ce_text = _format_rate(chaos_exalted)
        if de_text:
            cmd.extend(["--divine-exalted", de_text])
        if ce_text:
            cmd.extend(["--chaos-exalted", ce_text])
    if preserve_unmatched_existing_price:
        cmd.append("--preserve-unmatched-existing-price")
        # An explicit low or rejected quote must also clear a stale label
        # when other, genuinely absent rows are kept after a partial update.
        if clear_price_paths:
            hidden_file = prices_csv.with_name("cn_hidden_paths.json")
            hidden_file.write_text(json.dumps(sorted(clear_price_paths)), encoding="utf-8")
            cmd.extend(["--clear-price-paths", str(hidden_file)])
    if game_path:
        cmd.extend(["--game-path", game_path])
    if patched_dat:
        cmd.extend(["--patched-dat", str(patched_dat)])
    subprocess.run(cmd, check=True)
    progress("BaseItemTypes 价格补丁包生成完成")


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Fetch market prices and generate a PoE2 name-price patch."
    )
    parser.add_argument("--price-source", choices=PRICE_SOURCES, default="auto",
                        help="Auto prefers poe.ninja for international leagues when enabled.")
    parser.add_argument("--api-base", default=DEFAULT_SCOUT_API)
    parser.add_argument("--resolved-leagues", action="store_true",
                        help="Use the worker's resolved provider IDs without another discovery request.")
    parser.add_argument("--compact-log", action="store_true",
                        help="Keep the detailed JSON report on disk, outside the desktop log.")
    parser.add_argument("--poecurrency-summary-url", default=DEFAULT_POECURRENCY_SUMMARY_API)
    parser.add_argument("--poe-ninja-currency-url", default=DEFAULT_POE_NINJA_CURRENCY_URL)
    parser.add_argument(
        "--poe-ninja-unique-armours-url",
        default=DEFAULT_POE_NINJA_UNIQUE_ARMOURS_URL,
        help=(
            "POE2 UniqueArmours page/API used as the authoritative unique-armour "
            "source; the runtime-selected poe.ninja league is applied to page URLs."
        ),
    )
    parser.add_argument("--poe-ninja-api-url", default=DEFAULT_POE_NINJA_API_URL)
    parser.add_argument("--poe-ninja-item-api-url", default=DEFAULT_POE_NINJA_ITEM_API_URL)
    parser.add_argument(
        "--poe-ninja-league",
        default=None,
        help=(
            "poe.ninja league name. By default the current softcore league is "
            "discovered from poe.ninja first, then poe2scout if needed."
        ),
    )
    parser.add_argument("--poe2db-economy-us-url", default=DEFAULT_POE2DB_ECONOMY_US_URL)
    parser.add_argument("--poe2db-economy-cn-url", default=DEFAULT_POE2DB_ECONOMY_CN_URL)
    parser.add_argument(
        "--fallback-price-sources",
        default=",".join(FALLBACK_PRICE_SOURCES),
        help=(
            "Comma-separated fallback price sources used after the primary "
            "source fails or to fill missing international rows. Use none to disable."
        ),
    )
    parser.add_argument(
        "--cn-reference-source",
        choices=CN_REFERENCE_SOURCES,
        default="poe2scout",
        help=(
            "First international reference source used with poecurrency-cn. "
            "The configured fallback-price-sources are tried after it."
        ),
    )
    parser.add_argument(
        "--league",
        default=None,
        help=(
            "poe2scout league short name. By default the current softcore league "
            "is discovered automatically, with a known-good fallback."
        ),
    )
    parser.add_argument(
        "--league-is-current",
        choices=("true", "false"),
        default="true",
        help="Whether the selected league is the current softcore league; historical leagues never preserve old price labels.",
    )
    parser.add_argument("--en-baseitems", type=Path, default=DEFAULT_EN_BASEITEMS)
    parser.add_argument("--tc-baseitems", type=Path, default=DEFAULT_TC_BASEITEMS)
    parser.add_argument("--en-words", type=Path, default=DEFAULT_EN_WORDS)
    parser.add_argument("--tc-words", type=Path, default=DEFAULT_TC_WORDS)
    parser.add_argument("--unique-gold-prices", type=Path, default=DEFAULT_UNIQUE_GOLD_PRICES)
    parser.add_argument("--out-dir", type=Path, default=Path("output/poe2_price_patch_latest"))
    parser.add_argument("--max-workers", type=int, default=12)
    parser.add_argument("--compatibility-mode", action="store_true",
                        help="Limit market concurrency and defer tablet work until ordinary prices are ready.")
    parser.add_argument("--retries", type=int, default=4)
    parser.add_argument("--backoff", type=float, default=0.8)
    parser.add_argument(
        "--timeout",
        type=float,
        default=12.0,
        help="Wall-clock timeout in seconds for each HTTP attempt.",
    )
    parser.add_argument(
        "--request-time-budget",
        type=float,
        default=DEFAULT_REQUEST_TIME_BUDGET,
        help="Maximum wall-clock seconds per URL, including retries and backoff.",
    )
    parser.add_argument("--poe2db-fallback", action="store_true")
    parser.add_argument("--no-uniques", action="store_true")
    parser.add_argument(
        "--preserve-words",
        action="store_true",
        help="Leave Words resources untouched, including cached defaults; used for core-only recovery.",
    )
    parser.add_argument("--no-build-patch", action="store_true")
    parser.add_argument(
        "--strict-feature-cleanup",
        action="store_true",
        help=(
            "Fail instead of degrading when an optional Words cleanup cannot be "
            "completed. Used for restore-baseline migration."
        ),
    )
    parser.add_argument(
        "--patch-scope",
        choices=PATCH_SCOPES,
        default="all",
        help="Patch all prices, currency/base items only, unique item names only, or cleanup prices only.",
    )
    parser.add_argument(
        "--cn-high-value-fallback-threshold-divine",
        type=Decimal,
        default=CN_HIGH_VALUE_FALLBACK_THRESHOLD_DIVINE,
        help=(
            "For poecurrency-cn, annotate differences for international references "
            "at or above this Divine value. Does not replace domestic prices."
        ),
    )
    parser.add_argument(
        "--cn-high-value-fallback-max-ratio",
        type=Decimal,
        default=CN_HIGH_VALUE_FALLBACK_MAX_RATIO,
        help=(
            "Annotate CN/international Divine price differences above this ratio. "
            "This reporting option does not change automatic market calibration."
        ),
    )
    parser.add_argument(
        "--unique-price-label-mode",
        choices=UNIQUE_PRICE_LABEL_MODES,
        default=DEFAULT_UNIQUE_PRICE_LABEL_MODE,
        help=(
            "How to label unique item prices in Words.datc64. "
            "Default markup writes [price|name], which PoE Overlay II and "
            "Exile Next TX both clean back to the exact unique name in copied item text. "
            "overlay and newline are retained as legacy migration modes."
        ),
    )
    parser.add_argument("--patch-script", type=Path, default=DEFAULT_PATCH_SCRIPT)
    parser.add_argument("--output-zip", type=Path)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--patched-dat", type=Path)
    parser.add_argument("--patched-words", type=Path)
    parser.add_argument(
        "--tablet-api-base",
        default=DEFAULT_TABLET_API_BASE,
        help="Optional tablet-affix API base. Failures skip only the tablet layer.",
    )
    parser.add_argument("--tablet-template-it", type=Path)
    parser.add_argument("--tablet-template-csd", type=Path)
    parser.add_argument("--tablet-mods", type=Path)
    parser.add_argument("--tablet-stats", type=Path)
    parser.add_argument("--tablet-tags", type=Path)
    parser.add_argument("--tablet-map-csd", type=Path)
    parser.add_argument("--tablet-global-csd", type=Path)
    parser.add_argument("--tablet-report", type=Path)
    parser.add_argument("--tablet-cache-dir", type=Path,
                        help="Persistent same-league observations for missing or unavailable tablet quotes")
    parser.add_argument("--tablet-cn-season", default="",
                        help="Current CN season ID to corroborate the tablet directory during an outage")
    parser.add_argument(
        "--no-tablet-affixes",
        action="store_true",
        help="Skip tablet affix labels while keeping the regular price patch.",
    )
    parser.add_argument(
        "--no-tablet-affix-colors", action="store_true",
        help="Keep tablet affix prices as plain text without changing any name colors.",
    )
    parser.add_argument(
        "--no-tablet-prices", action="store_true",
        help="Remove tablet base and unique name prices, independently of affix labels.",
    )
    parser.add_argument(
        "--check-words",
        type=Path,
        help="Only inspect live Words rows for price labels and print JSON.",
    )
    parser.add_argument(
        "--clean-words",
        type=Path,
        help="Only remove active price labels from a Words file and print JSON.",
    )
    parser.add_argument("--clean-words-output", type=Path)
    parser.add_argument("--game-path")
    parser.add_argument("--words-game-path")
    parser.add_argument(
        "--mode",
        choices=["append", "fixed"],
        default="append",
        help="patch build mode passed to poe2_name_price_patch.py",
    )
    parser.add_argument("--price-palette", type=parse_price_palette, default=DEFAULT_PALETTE)
    parser.add_argument(
        "--no-colorize-price",
        action="store_true",
        help="disable inline colors for item, unique and tablet prices",
    )
    return parser.parse_args(argv)


def parse_fallback_sources(value: str) -> list[str]:
    if not value:
        return []
    if value.strip().lower() in {"none", "off", "false", "0"}:
        return []
    sources: list[str] = []
    for raw in value.split(","):
        source = raw.strip()
        if not source:
            continue
        if source not in (*FALLBACK_PRICE_SOURCES, "poe2scout"):
            allowed = ", ".join((*FALLBACK_PRICE_SOURCES, "poe2scout"))
            raise SystemExit(f"invalid fallback price source '{source}'. Use {allowed} or none.")
        if source not in sources:
            sources.append(source)
    return sources


def build_cn_reference_chain(first_source: str, fallback_sources: list[str]) -> list[str]:
    if first_source == "none":
        return []
    sources = [first_source]
    for source in fallback_sources:
        if source not in sources:
            sources.append(source)
    return sources


def derive_words_game_path(game_path: str) -> str:
    normalized = str(game_path or "").replace("\\", "/")
    if not re.search(r"baseitemtypes\.datc64$", normalized, flags=re.IGNORECASE):
        return ""
    return re.sub(
        r"baseitemtypes\.datc64$",
        "words.datc64",
        normalized,
        flags=re.IGNORECASE,
    )


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    if args.check_words is not None and args.clean_words is not None:
        raise SystemExit("--check-words and --clean-words cannot be used together")
    if args.check_words is not None:
        inspection = inspect_words_price_labels(args.check_words)
        print(
            json.dumps(
                {
                    "path": str(args.check_words),
                    **inspection,
                },
                ensure_ascii=False,
            )
        )
        return 0
    if args.clean_words is not None:
        if args.clean_words_output is None:
            raise SystemExit("--clean-words-output is required with --clean-words")
        cleaned_rows = clean_word_price_labels_file(
            args.clean_words, args.clean_words_output
        )
        inspection = inspect_words_price_labels(args.clean_words_output)
        print(
            json.dumps(
                {
                    "source": str(args.clean_words),
                    "output": str(args.clean_words_output),
                    "cleaned_count": len(cleaned_rows),
                    **inspection,
                },
                ensure_ascii=False,
            )
        )
        return 0

    client = RetryingRequests(
        max_retries=args.retries,
        backoff=args.backoff,
        timeout=max(1.0, args.timeout),
        total_timeout=max(1.0, args.request_time_budget),
    )
    if args.compatibility_mode:
        progress("兼容模式：降低行情请求并发，普通物价与碑牌分步生成")
        client.compatibility_mode = True
        args.max_workers = _market_workers(client, args.max_workers)
    try:
        # One coordinator, one unique-tablet request and one isolated affix
        # worker. Always unblock the worker before joining on early failure.
        with ThreadPoolExecutor(max_workers=3, thread_name_prefix="market") as pool:
            core_ready: Future[bool] = Future()
            try:
                return _build_price_patch(args, client, pool, core_ready)
            finally:
                if not core_ready.done():
                    core_ready.set_result(False)
    finally:
        if hasattr(client, "close"):
            client.close()


def _needs_scout_pairs(ninja: PriceSourceResult, pairs: list[BaseItemPair]) -> bool:
    """An incomplete feed or a previously priced base disappearing warrants a lookup."""
    if not price_source_result_is_usable(ninja):
        return True
    failed = (ninja.raw or {}).get("failed_categories") or []
    if ninja.status != "ok" and (not failed or any(not name.startswith("item:") for name in failed)):
        return True
    prices = ninja.prices or {}
    if not any(is_chaos_orb(obs) and obs.price_exalted > 0 for obs in prices.values()):
        return True
    quoted = {
        normalize_name(obs.en_name) for obs in prices.values()
        if not obs.api_id.startswith("unique:") and not is_reference_currency(obs)
    }
    if not quoted:
        return True
    matched = False
    for pair in pairs:
        if not pair.en_name or pair.metadata_path.startswith("Metadata/Items/TowerAugment/"):
            continue
        if normalize_name(pair.en_name) in quoted:
            matched = True
        elif "=" in pair.tc_name and strip_existing_price(pair.tc_name) != pair.tc_name:
            return True
    return bool(pairs) and not matched


def _needs_scout_uniques(ninja: PriceSourceResult, names: dict[str, UniqueName]) -> bool:
    """Compare local Words identities, including on the very first installation."""
    if not price_source_result_is_usable(ninja):
        return True
    quoted = {
        normalize_name(obs.en_name) for obs in (ninja.prices or {}).values()
        if obs.api_id.startswith("unique:") and obs.price_exalted > 0
    }
    if names:
        tablets = {normalize_name(name) for name in UNIQUE_TABLET_NAMES}
        return bool(names.keys() - quoted - tablets)
    failed = (ninja.raw or {}).get("failed_categories") or []
    return not quoted or any(name.startswith("item:") and name != "item:UniqueTablets"
                             for name in failed)


def _tablet_affix_colors_enabled(args):
    return (not args.no_tablet_affixes and not args.no_tablet_affix_colors
            and not args.no_colorize_price and args.mode == "append")


def _affix_options(args, client, tablet_league, tablet_display_rates):
    return dict(
        display_rates=tablet_display_rates,
        client=client,
        api_base=args.tablet_api_base,
        league=tablet_league,
        template_it=args.tablet_template_it,
        template_csd=args.tablet_template_csd,
        source_baseitems=args.tc_baseitems,
        patched_baseitems=args.patched_dat,
        output_zip=args.output_zip or (args.out_dir / "物价补丁.zip"),
        game_path=args.game_path,
        resource_report=args.tablet_report or (args.out_dir / "tablet_affix.report.json"),
        english_baseitems=args.en_baseitems,
        template_map_csd=args.tablet_map_csd,
        template_global_csd=args.tablet_global_csd,
        tablet_mods=args.tablet_mods,
        tablet_stats=args.tablet_stats,
        tablet_tags=args.tablet_tags,
        cache_dir=args.tablet_cache_dir,
        server="cn" if args.price_source == "poecurrency-cn" else "international",
        league_resolved=True,
        include_base_prices=False,
        colorize_affixes=_tablet_affix_colors_enabled(args),
        price_palette=",".join(args.price_palette),
    )


def _load_tablet_markets(args, client, pool, core_ready):
    """Resolve the latest league once before starting independent tablet layers."""
    tablet_server = 'cn' if args.price_source == 'poecurrency-cn' else 'international'
    tablet_market = {'status': 'disabled', 'server': tablet_server, 'policy': 'latest'}
    tablet_league = ''
    tablet_display_rates = {}
    if not args.no_tablet_prices or not args.no_tablet_affixes:
        try:
            active_season = args.tablet_cn_season if tablet_server == 'cn' else args.poe_ninja_league
            tablet_league = resolve_latest_tablet_league(
                client, args.tablet_api_base, tablet_server, cache_dir=args.tablet_cache_dir,
                current_season=active_season if args.league_is_current == "true" and args.resolved_leagues else '',
                report=tablet_market)
            if tablet_market.get('directory_source') == 'cache':
                progress("碑牌目录暂不可用，已与本服当前赛季核对，沿用上次目录")
            tablet_market.update(status='ok', league=tablet_league)
            progress(f"碑牌统一使用本服最新赛季：{tablet_league}（底材、暗金、词缀）")
        except Exception as exc:
            tablet_market.update(status='unavailable', reason=f'{type(exc).__name__}: {exc}')
            progress(f"碑牌最新赛季暂不可用：{exc}")
        if tablet_league:
            try:
                tablet_display_rates, rate_report = fetch_tablet_display_rates(
                    client, args.tablet_api_base, tablet_league, tablet_server)
                tablet_market['exchange_rates'] = rate_report
                if rate_report['stale']:
                    progress(f"碑牌汇率已过期，沿用最新赛季有效汇率（{rate_report.get('source_updated_at')}）")
            except Exception as exc:
                tablet_market['exchange_rate_warning'] = str(exc)
                progress(f"碑牌统一汇率不可用，使用各碑牌来源同赛季汇率或原币种：{exc}")
    tablet_market['display_rates_exalted'] = {key: str(value) for key, value in tablet_display_rates.items()}
    affix_job = None
    if (not args.compatibility_mode and tablet_league and not args.no_build_patch and not args.no_tablet_affixes
            and args.game_path and args.patched_dat and args.tablet_template_it and args.tablet_template_csd):
        affix_job = pool.submit(
            build_tablet_affix_resources_isolated, before_apply=core_ready.result,
            **_affix_options(args, client, tablet_league, tablet_display_rates),
        )
    whole_tablets: dict[str, Any] = {"status": "disabled"}
    if args.price_source == "poecurrency-cn" and not args.no_tablet_prices:
        try:
            progress("国服整件碑牌与暗金碑牌：获取独立国服行情")
            if not tablet_league:
                raise ValueError(tablet_market['reason'])
            whole_tablets = fetch_cn_whole_tablets(
                client, args.tablet_api_base, tablet_league,
                cache_dir=args.tablet_cache_dir, on_retry=progress,
                exchange_rates=tablet_display_rates,
            )
            apply_whole_tablet_display(whole_tablets, tablet_display_rates)
            policy = "按本服汇率显示 E/C/D，截断小数" if tablet_display_rates else "汇率暂不可用，保留原币种报价"
            progress(f"国服整件碑牌：{len(whole_tablets['base_prices'])} 类底材、"
                     f"{len(whole_tablets['unique_prices'])} 种暗金；{policy}")
            if whole_tablets.get('stale'):
                progress(f"整件碑牌行情已过期，继续使用同赛季报价（{whole_tablets['updated_at']}）")
        except Exception as exc:
            whole_tablets = {"status": "unavailable", "reason": f"{type(exc).__name__}: {exc}"}
            progress(f"国服整件碑牌行情暂不可用：{exc}")
        (args.out_dir / "whole_tablets.report.json").write_text(
            json.dumps(whole_tablets, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    if args.price_source != "poecurrency-cn" and not args.no_tablet_prices:
        unique_job = None
        if tablet_league:
            unique_job = pool.submit(
                fetch_poe_ninja_unique_tablets, client, tablet_league,
                display_rates=tablet_display_rates, cache_dir=args.tablet_cache_dir,
            )
        try:
            progress("碑牌价格：获取国际服底材行情")
            if not tablet_league:
                raise ValueError(tablet_market['reason'])
            whole_tablets = fetch_poe_ninja_precursor_tablets(
                client, tablet_league, display_rates=tablet_display_rates, cache_dir=args.tablet_cache_dir,
            )
        except Exception as exc:
            whole_tablets = {"status": "unavailable", "reason": f"{type(exc).__name__}: {exc}"}
            progress(f"碑牌价格暂不可用：{exc}")
        try:
            if unique_job is None:
                raise ValueError(tablet_market['reason'])
            unique_tablets = unique_job.result()
            whole_tablets.update(unique_prices=unique_tablets['unique_prices'],
                                 unique_catalog=unique_tablets['unique_catalog'],
                                 unique_source=unique_tablets['url'], league=tablet_league,
                                 unique_cache_rows=unique_tablets.get('cache_rows', 0),
                                 unique_retained_at=unique_tablets.get('retained_at', {}),
                                 unique_cache_saved_at=unique_tablets.get('cache_saved_at'))
            if whole_tablets['status'] == 'unavailable':
                whole_tablets['status'] = 'partial'
        except Exception as exc:
            whole_tablets.update(status='partial' if whole_tablets.get('base_prices') else 'unavailable',
                                 unique_error=f'{type(exc).__name__}: {exc}')
            progress(f"暗金碑牌最新赛季行情暂不可用：{exc}")

    carried_items = whole_tablets.get('cache_rows', 0) + whole_tablets.get('unique_cache_rows', 0)
    if carried_items:
        progress(f"整件碑牌沿用同服同赛季旧报价 {carried_items} 条，获取到有效新价后更新")

    return tablet_market, tablet_display_rates, whole_tablets, affix_job


def _build_price_patch(args, client, pool, core_ready) -> int:
    fallback_price_sources = parse_fallback_sources(args.fallback_price_sources)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    patch_base_items = args.patch_scope in {"all", "currency"}
    patch_unique_words = args.patch_scope in {"all", "uniques"} and not args.preserve_words
    effective_patch_unique_words = (
        ((patch_unique_words and not args.no_uniques) or not args.no_tablet_prices)
        and not args.preserve_words
    )
    if args.patch_scope == "uniques" and args.no_uniques:
        raise SystemExit("--patch-scope=uniques cannot be combined with --no-uniques")
    if args.patch_scope == "none" and args.no_uniques and args.no_tablet_prices:
        effective_patch_unique_words = False

    # Tablet prices have their own latest-season source and exchange rates.
    # Ordinary feed outages must not block an operation that only enables tablets.
    fetch_prices = patch_base_items or (patch_unique_words and not args.no_uniques)
    league_selection_source = "not-required"
    league_discovery_url = ""
    league_warnings: list[str] = []
    league_sources = {args.price_source, *fallback_price_sources}
    if args.price_source == "auto":
        league_sources.add("poe2scout")
    if args.price_source == "poecurrency-cn":
        league_sources.add(args.cn_reference_source)
    needs_market_league = fetch_prices and bool(
        league_sources.intersection({"poe2scout", "poe-ninja"})
    )
    if args.resolved_leagues:
        args.league = args.league or ""
        args.poe_ninja_league = args.poe_ninja_league or ""
        league_selection_source = "resolved"
    elif needs_market_league:
        selection = resolve_current_leagues(
            client,
            args.api_base,
            explicit_scout=args.league,
            explicit_ninja=args.poe_ninja_league,
        )
        args.league = selection.scout
        args.poe_ninja_league = selection.poe_ninja
        league_selection_source = selection.source
        league_discovery_url = selection.discovery_url
        league_warnings = list(selection.warnings)
        progress(
            "当前软核赛季："
            f"poe2scout={args.league}, poe.ninja={args.poe_ninja_league} "
            f"({league_selection_source})"
        )
        for warning in league_warnings:
            print(f"[警告] {warning}", file=sys.stderr, flush=True)
    else:
        args.league = args.league or ""
        args.poe_ninja_league = args.poe_ninja_league or ""
    # The desktop historically enables Ninja via --fallback-price-sources.
    # Keep that CLI (including "none"), but report the actual primary source.
    auto_ninja = (args.price_source == "auto" and "poe-ninja" in fallback_price_sources
                  and bool(args.poe_ninja_league))
    if args.price_source == "auto":
        args.price_source = "poe-ninja" if auto_ninja else "poe2scout"
    if args.price_source != "poecurrency-cn":
        if auto_ninja:
            fallback_price_sources = ["poe2scout", *fallback_price_sources]
        fallback_price_sources = list(dict.fromkeys(
            source for source in fallback_price_sources
            if source != args.price_source and (source != "poe-ninja" or args.poe_ninja_league)
        ))
    fallback_labels = ", ".join(
        price_source_label(source) for source in fallback_price_sources
    ) or "none"
    progress(
        "启动价格构建："
        f"scope={args.patch_scope}, 主源={price_source_label(args.price_source)}, "
        f"备用源={fallback_labels}"
    )
    # The CN snapshot retries inspect the most recent request metric. Start
    # independent tablet reads only once that snapshot has been validated.
    tablet_markets = None
    if not args.compatibility_mode and (not fetch_prices or args.price_source != "poecurrency-cn"):
        tablet_markets = pool.submit(_load_tablet_markets, args, client, pool, core_ready)
    if not fetch_prices:
        base_pairs = []
    elif args.price_source == "poecurrency-cn" and not args.en_baseitems.exists():
        progress("加载本地国服 BaseItemTypes")
        base_pairs = load_localized_base_item_pairs(args.tc_baseitems)
    else:
        progress("加载本地中英文 BaseItemTypes")
        base_pairs = load_base_item_pairs(args.en_baseitems, args.tc_baseitems)
    if fetch_prices:
        progress(f"本地可匹配条目：{len(base_pairs)} 条")
    can_patch_unique_words = (
        effective_patch_unique_words
        and args.en_words.exists()
        and args.tc_words.exists()
        and args.unique_gold_prices.exists()
    )
    unique_names = (
        load_unique_names(args.unique_gold_prices, args.en_words, args.tc_words)
        if can_patch_unique_words else {}
    )
    unique_categories: list[dict[str, Any]] = []
    unique_items: list[dict[str, Any]] = []
    source_snapshot_epoch: Any = None
    source_base_currency = "Exalted Orb"
    source_item_count = 0
    fallback_unique_by_name: dict[str, PriceObservation] = {}
    fallback_rows_added = 0
    fallback_rows_added_by_source: dict[str, int] = {}
    high_value_reference_rows = 0
    fallback_unique_words_patched = 0
    cn_reference_status = "disabled"
    cn_reference_warnings: list[str] = []
    fallback_status: dict[str, str] = {}
    fallback_warnings: list[str] = []
    fallback_results: list[PriceSourceResult] = []
    fallback_rows_by_source: list[tuple[str, list[dict[str, str]]]] = []
    fallback_missing_by_source: dict[str, int] = {}
    fallback_divine_by_source: dict[str, Decimal] = {}
    primary_source_status = "ok"
    primary_source_warning = ""
    poecurrency_quality: dict[str, Any] = {}
    cn_international_price_comparisons: dict[str, Any] = {}
    source_health_reports: dict[str, dict[str, Any]] = {}
    if not fetch_prices:
        source_health_reports = {
            source: skipped_source_health(
                source, f"price fetching disabled by patch-scope={args.patch_scope}"
            ).to_dict()
            for source in (
                "poe2scout",
                "poe-ninja",
                "poe2db-economy",
                "poecurrency-cn",
            )
        }
    merged_price_sources: set[str] = set()
    hidden_cn_paths: set[str] = set()
    best: dict[str, PriceObservation] = {}
    rows: list[dict[str, str]] = []
    missing: list[dict[str, str]] = []
    divine_exalted = Decimal("0")

    if not fetch_prices:
        source_base_currency = "disabled"
    elif args.price_source == "poecurrency-cn":
        try:
            progress("国服主数据源 poecurrency.top：开始获取")
            summary_data, best, poecurrency_quality = fetch_cn_snapshot(
                client, args.poecurrency_summary_url, current=args.league_is_current == "true"
            )
            (args.out_dir / "poecurrency_cn_raw.json").write_text(
                json.dumps(summary_data, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            source_item_count = sum(
                len(category.get("items") or [])
                for category in summary_data
                if isinstance(category, dict)
            )
            quality_items = max(1, int(poecurrency_quality.get("item_count") or 0))
            timestamp_items = int(
                poecurrency_quality.get("latest_datetime_items") or 0
            )
            missing_unit_ratio = (
                int(poecurrency_quality.get("missing_unit_items") or 0)
                / quality_items
            )
            stale_ratio = (
                int(poecurrency_quality.get("stale_items") or 0)
                / max(1, timestamp_items)
            )
            poecurrency_quality["missing_unit_ratio"] = missing_unit_ratio
            poecurrency_quality["stale_ratio"] = stale_ratio
            if quality_items >= 10 and missing_unit_ratio >= 0.5:
                raise ValueError(
                    "poecurrency-cn unit metadata is missing for at least half of rows"
                )
            source_warnings = []
            if poecurrency_quality.get("stale_items"):
                source_warnings.append(
                    f"所选国服赛季含 {poecurrency_quality['stale_items']} 条较旧报价，继续使用可用价格；"
                    f"最新采样时间：{poecurrency_quality.get('latest_datetime_max') or '未知'}"
                )
            if not poecurrency_quality.get("divine_rate_available"):
                source_warnings.append("国服神圣/崇高汇率缺失或报价冲突，D 报价保留原币种，E/C 报价使用可用国服汇率")
            poecurrency_health = evaluate_source_health(
                "poecurrency-cn",
                summary_data,
                expected_root="array",
                item_count=source_item_count,
                match_count=len(best),
                item_names=price_source_health_item_names(best),
                # A missing conversion rate does not invalidate direct E/D quotes.
                required_references=(),
                discovered_categories=poecurrency_quality.get("categories") or [],
                enabled_categories=poecurrency_quality.get("categories") or [],
                succeeded_categories=[
                    category
                    for category in poecurrency_quality.get("categories") or []
                    if category
                    not in set(poecurrency_quality.get("empty_categories") or [])
                ],
                failed_categories=poecurrency_quality.get("empty_categories") or [],
                freshness_timestamp=(
                    poecurrency_quality.get("latest_datetime_max") or None
                ),
                max_age_seconds=48 * 60 * 60,
                key_fields=(
                    "item_name",
                    "engname",
                    "currency_unit",
                    "latest_datetime",
                    "latest_buy1",
                    "latest_sell1",
                    "buy_avg",
                    "sell_avg",
                    "anomaly_count",
                ),
            )
            source_health_reports["poecurrency-cn"] = poecurrency_health.to_dict()
            poecurrency_quality["health_state"] = poecurrency_health.state
            poecurrency_quality["health"] = poecurrency_health.to_dict()
            if poecurrency_health.is_failure:
                raise ValueError(
                    "poecurrency-cn health validation failed: "
                    + "; ".join(issue.message for issue in poecurrency_health.issues)
                )
            if poecurrency_health.state in {"partial", "stale"} or source_warnings:
                primary_source_status = "partial"
                primary_source_warning = "；".join(source_warnings) or (
                    "poecurrency-cn data is usable but health is " + poecurrency_health.state)
                progress(f"提示：{primary_source_warning}")
            progress(f"国服主数据源 poecurrency.top：获取成功 ({len(best)} 条价格)")
            source_base_currency = "崇高石"
        except Exception as exc:
            best = {}
            primary_source_status = "failed"
            primary_source_warning = (
                "primary price source poecurrency-cn failed; "
                f"{type(exc).__name__}: {exc}"
            )
            progress("国服主数据源 poecurrency.top：获取失败，保留现有补丁")
            print(f"warning: {primary_source_warning}", file=sys.stderr)
            (args.out_dir / "poecurrency_cn_error.json").write_text(
                json.dumps(
                    {
                        "source": "poecurrency-cn",
                        "status": "failed",
                        "error": primary_source_warning,
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            source_health_reports.setdefault(
                "poecurrency-cn",
                failed_source_health("poecurrency-cn", exc).to_dict(),
            )

        if not best:
            raise ChinaPriceUnavailable(
                "poecurrency-cn 主数据源没有返回当前所选国服赛季的可用价格；"
                "为避免把国际服价格误当国服主价，已拒绝使用国际源替代整个价格集。"
                f" 原因：{primary_source_warning}"
            )

        if not args.compatibility_mode:
            tablet_markets = pool.submit(_load_tablet_markets, args, client, pool, core_ready)
        reference_chain = build_cn_reference_chain(
            args.cn_reference_source, fallback_price_sources
        )
        cn_reference_status = "disabled" if not reference_chain else "failed"
        for source in reference_chain:
            result = try_fetch_price_source(
                source,
                client,
                args,
                include_uniques=effective_patch_unique_words and source == "poe2scout",
                out_dir=args.out_dir,
            )
            source_health_reports[source] = result.health
            fallback_status[source] = result.status
            if result.warning:
                cn_reference_warnings.append(result.warning)
                fallback_warnings.append(result.warning)
            if price_source_result_is_usable(result):
                fallback_results.append(result)
                unique_categories = result.unique_categories or unique_categories
                unique_items = result.unique_items or unique_items
                if result.status == "partial":
                    cn_reference_status = "degraded"
                elif cn_reference_status == "failed":
                    cn_reference_status = "ok"
        if cn_reference_status == "ok" and cn_reference_warnings:
            cn_reference_status = "degraded"

        references = international_ocr_references(
            fallback_results, league=args.poe_ninja_league or args.league
        ) if reference_chain else {}
        books, book_status = fetch_books(
            client, summary_data, version=2, summary_url=args.poecurrency_summary_url,
            current=args.league_is_current == "true" and patch_base_items,
            references=references, key_for=cn_reference_key,
        )
        if references or books:
            best, revised_quality = collect_poecurrency_observations_with_quality(
                summary_data, references=references, books=books,
            )
            poecurrency_quality.update(revised_quality)
            health = source_health_reports["poecurrency-cn"]
            health["counts"]["matches"] = len(best)
            poecurrency_quality["health"] = health
        poecurrency_quality.update(book_status=book_status, matched_books=len(books))
        for message in book_messages(poecurrency_quality):
            progress(message)
        if reference_chain:
            domestic_divine = best["divine"].price_exalted if "divine" in best else Decimal(0)
            domestic_chaos = next(
                (obs.price_exalted for obs in best.values() if is_chaos_orb(obs) and obs.price_exalted > 0),
                Decimal(0),
            )
            report = summarize_international_price_comparisons(
                best, references, domestic_divine, domestic_chaos,
            )
            calibration = poecurrency_quality["market_calibration"]
            report["market_calibration"] = calibration
            (args.out_dir / "cn_international_price_comparisons.json").write_text(
                json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            cn_international_price_comparisons = {
                key: value for key, value in report.items()
                if key not in {"price_deviation_items", "market_adjustments"}
            }
            progress(
                f"国服与国际服比价：同名 {report['matched_items']} 件，"
                f"双源一致 {report['independent_source_agreements']} 件，"
                f"双源分歧 {report['reference_conflicts']} 件，"
                f"偏差超过 5 倍 {report['price_deviation_count']} 件"
            )
            progress(f"国服动态校价：参考 {calibration['anchor_items']} 件双边报价，"
                     f"上调 {calibration['raised_items']} 件，下调 {calibration['lowered_items']} 件")
        progress(
            f"国服报价复核：隔离异常挂价 {poecurrency_quality['listing_jump_quarantined_items']} 件，"
            f"排除异常均价 {poecurrency_quality['history_window_quarantined_items']} 件，"
            f"暂不标价 {len(poecurrency_quality['quarantined_unpriced'])} 件"
        )
    else:
        primary_result = try_fetch_price_source(
            args.price_source, client, args,
            include_uniques=effective_patch_unique_words,
            out_dir=args.out_dir, primary=True,
        )
        source_health_reports[primary_result.source] = primary_result.health
        primary_source_status = primary_result.status
        primary_source_warning = primary_result.warning
        if auto_ninja:
            # Older report readers look up Ninja's status by this key.
            fallback_status["poe-ninja"] = primary_result.status
        preferred_results: list[PriceSourceResult] = []
        if price_source_result_is_usable(primary_result):
            preferred_results.append(primary_result)
        elif primary_result.warning:
            fallback_warnings.append(primary_result.warning)

        for source in fallback_price_sources:
            if source == "poe2db-economy" and preferred_results:
                source_health_reports[source] = skipped_source_health(
                    source, "earlier configured international sources were usable"
                ).to_dict()
                continue
            source_client = client
            include_pairs = True
            include_uniques = False
            if source == "poe2scout":
                include_pairs = patch_base_items and _needs_scout_pairs(primary_result, base_pairs)
                include_uniques = (
                    patch_unique_words and not args.no_uniques and args.unique_price_label_mode != "off"
                    and _needs_scout_uniques(primary_result, unique_names)
                )
                if not include_pairs and not include_uniques:
                    source_health_reports[source] = skipped_source_health(
                        source, "poe.ninja covered the requested prices"
                    ).to_dict()
                    fallback_status[source] = "skipped"
                    progress("poe.ninja 行情完整，跳过 poe2scout 补价")
                    continue
                source_client = _ScoutSupplement(
                    client, pairs_optional=include_uniques and price_source_result_is_usable(primary_result)
                )
            result = try_fetch_price_source(
                source, source_client, args,
                include_uniques=include_uniques, include_pairs=include_pairs,
                out_dir=args.out_dir,
            )
            source_health_reports[source] = result.health
            fallback_status[source] = result.status
            if result.warning:
                fallback_warnings.append(result.warning)
            if price_source_result_is_usable(result):
                fallback_results.append(result)
                if result.source in {"poe-ninja", "poe2scout"}:
                    preferred_results.append(result)

        for result in preferred_results:
            if result.source == "poe2scout":
                unique_categories = result.unique_categories or []
                unique_items = result.unique_items or []
                source_snapshot_epoch = ((result.raw or {}).get("exchange_snapshot") or {}).get("Epoch")

        if preferred_results:
            progress(
                "国际服价格源：开始合并 "
                + ", ".join(price_source_label(result.source) for result in preferred_results)
            )
            best = merge_price_source_results(preferred_results)
            source_base_currency = "+".join(
                price_source_label(result.source) for result in preferred_results
            )
            source_item_count = len(best)
            merged_price_sources = {result.source for result in preferred_results}
            progress(f"国际服价格源：合并后 {len(best)} 条价格")

    if fetch_prices:
        if best:
            progress("整理展示价格并匹配本地物品")
            if args.price_source == "poecurrency-cn" and "divine" not in best:
                divine_exalted = Decimal(0)
            else:
                divine_exalted = divine_price_exalted(best)
            apply_display_prices(best, divine_exalted)
            if args.price_source == "poecurrency-cn":
                rows, missing = match_cn_prices_to_base_items(
                    best,
                    base_pairs,
                    quality=poecurrency_quality,
                    hidden_paths=hidden_cn_paths,
                )
            else:
                rows, missing = match_prices_to_base_items(
                    best,
                    base_pairs,
                    client=client,
                    use_poe2db=args.poe2db_fallback,
                    max_workers=max(1, args.max_workers),
                )
            progress(f"本地物品匹配完成：命中 {len(rows)}，缺失 {len(missing)}")

        for result in fallback_results:
            if result.source in merged_price_sources:
                continue
            if not result.prices:
                continue
            try:
                progress(f"备用结果 {price_source_label(result.source)}：开始匹配补缺")
                fallback_divine = divine_price_exalted(result.prices)
                apply_display_prices(result.prices, fallback_divine,
                    price_display_rates(best, divine_exalted)
                    if best and args.price_source != 'poecurrency-cn' else None)
                fallback_divine_by_source[result.source] = fallback_divine
                if args.price_source == "poecurrency-cn" and effective_patch_unique_words:
                    add_cn_unique_references(fallback_unique_by_name, result.source, result.prices)
                fallback_rows: list[dict[str, str]] = []
                fallback_missing: list[dict[str, str]] = []
                if patch_base_items:
                    if result.source == "poe2db-economy":
                        fallback_rows, fallback_missing = match_cn_prices_to_base_items(
                            result.prices,
                            base_pairs,
                        )
                    else:
                        fallback_rows, fallback_missing = match_prices_to_base_items(
                            result.prices,
                            base_pairs,
                            client=client,
                            use_poe2db=args.poe2db_fallback,
                            max_workers=max(1, args.max_workers),
                        )
                fallback_missing_by_source[result.source] = len(fallback_missing)
                fallback_rows_by_source.append((result.source, fallback_rows))
                progress(
                    f"备用结果 {price_source_label(result.source)}："
                    f"命中 {len(fallback_rows)}，缺失 {len(fallback_missing)}"
                )
                if not best:
                    best = result.prices
                    divine_exalted = fallback_divine
                    source_base_currency = price_source_label(result.source)
                    source_item_count = len(best)
            except Exception as exc:
                fallback_status[result.source] = "failed"
                warning = (
                    f"fallback price source {result.source} could not be matched; "
                    f"{type(exc).__name__}: {exc}"
                )
                fallback_warnings.append(warning)
                print(f"warning: {warning}", file=sys.stderr)

        if not best:
            raise ValueError("all enabled price sources failed")

        if args.price_source == "poecurrency-cn" and rows:
            for source, fallback_rows in fallback_rows_by_source:
                fallback_divine = fallback_divine_by_source.get(source, Decimal("0"))
                if fallback_divine <= 0:
                    continue
                rows, divergent = annotate_high_value_reference_rows(
                    primary=rows,
                    fallback=fallback_rows,
                    primary_divine_exalted=divine_exalted,
                    fallback_divine_exalted=fallback_divine,
                    min_divine=args.cn_high_value_fallback_threshold_divine,
                    max_ratio=args.cn_high_value_fallback_max_ratio,
                )
                high_value_reference_rows += divergent

        if patch_base_items and fallback_rows_by_source:
            rows, fallback_rows_added_by_source = apply_fallback_rows(
                rows,
                fallback_rows_by_source,
                hidden_cn_paths,
            )
            fallback_rows_added = sum(fallback_rows_added_by_source.values())
        local_match_gate = evaluate_local_match_gate(
            rows, base_pairs, enabled=patch_base_items
        )
        if local_match_gate["warning"]:
            warning = str(local_match_gate["warning"])
            fallback_warnings.append(warning)
            if primary_source_status == "ok":
                primary_source_status = "partial"
            print(f"warning: {warning}", file=sys.stderr)
    else:
        local_match_gate = evaluate_local_match_gate(
            rows, base_pairs, enabled=False
        )
    if not patch_base_items:
        missing.extend(
            {
                "api_id": row.get("api_id", ""),
                "en_name": row.get("en_name", ""),
                "poe2db_tw": "",
                "reason": f"base item price labels disabled by patch-scope={args.patch_scope}",
            }
            for row in rows
        )
        rows = []
        fallback_rows_added = 0
        high_value_reference_rows = 0

    display_rates = price_display_rates(best, divine_exalted) if fetch_prices else {}
    if fetch_prices:
        audit = [price_display_audit(best, display_rates, args.price_source)]
        for result in fallback_results:
            if result.prices and result.source not in merged_price_sources and result.source in fallback_divine_by_source:
                source_divine = fallback_divine_by_source[result.source]
                rates = (display_rates if args.price_source != 'poecurrency-cn'
                         else price_display_rates(result.prices, source_divine))
                audit.append(price_display_audit(result.prices, rates, result.source))
        (args.out_dir / 'price_display.audit.json').write_text(
            json.dumps(audit, ensure_ascii=False, indent=2), encoding='utf-8')
    # Do not queue a worker waiting for core_ready during a recovery run. It
    # will run once, synchronously, after ZIP and DAT backups have been taken.
    tablet_market, tablet_display_rates, whole_tablets, affix_job = (
        tablet_markets.result() if tablet_markets is not None
        else _load_tablet_markets(args, client, pool, core_ready)
    )
    tablet_league = tablet_market.get("league", "")

    # Keep ordinary feeds from reintroducing tablet labels after cleanup, or
    # bypassing the dedicated tablet market and the user's price switch.
    rows = [row for row in rows if not row.get('metadata_path', '').startswith('Metadata/Items/TowerAugment/')]
    tablet_name_keys = {normalize_name(name) for name in UNIQUE_TABLET_NAMES}
    tablet_name_keys.update(normalize_name(name) for name in whole_tablets.get('unique_catalog', {}))
    for market in [best, fallback_unique_by_name, *(result.prices or {} for result in fallback_results)]:
        for obs in market.values():
            if 'tablet' in obs.category.lower() or '碑牌' in obs.category:
                tablet_name_keys.update(normalize_name(name) for name in (obs.en_name, obs.english_name) if name)
    excluded_unique_names = set(tablet_name_keys) if args.no_tablet_prices else set()
    # Always block selected-season tablet prices, including when latest data is absent.
    # A frozenset's iteration order changes across interpreter restarts.
    # Keep the international Words append offsets and report rows reproducible.
    tablet_price_overrides = {name.casefold(): whole_tablets.get('unique_prices', {}).get(name.casefold())
                              for name in sorted(UNIQUE_TABLET_NAMES)}
    tablet_price_overrides.update({name: whole_tablets.get('unique_prices', {}).get(name)
                                   for name in whole_tablets.get('unique_catalog', {})})
    for market in [best, fallback_unique_by_name, *(result.prices or {} for result in fallback_results)]:
        for obs in market.values():
            matched_tablet = (
                (obs.en_name and normalize_name(obs.en_name) in tablet_name_keys)
                or (obs.english_name and normalize_name(obs.english_name) in tablet_name_keys)
            )
            if matched_tablet:
                if obs.en_name:
                    tablet_price_overrides.setdefault(obs.en_name.casefold(), None)
                if obs.english_name:
                    tablet_price_overrides.setdefault(obs.english_name.casefold(), None)

    unique_word_rows: list[dict[str, str]] = []
    unique_word_missing: list[dict[str, str]] = []
    unique_words_patched = 0
    if can_patch_unique_words and not patch_unique_words:
        excluded_unique_names.update(set(unique_names) - tablet_name_keys)

    prices_csv = args.out_dir / "prices.csv"
    matched_csv = args.out_dir / "matched_prices_detail.csv"
    missing_csv = args.out_dir / "missing_prices.csv"
    unique_words_csv = args.out_dir / "unique_word_prices_detail.csv"
    unique_words_missing_csv = args.out_dir / "missing_unique_word_prices.csv"
    progress("写出价格明细 CSV")
    write_csv(prices_csv, rows, ["metadata_path", "name", "price", "new_name"])
    write_csv(
        matched_csv,
        rows,
        [
            "metadata_path",
            "name",
            "price",
            "new_name",
            "en_name",
            "api_id",
            "price_exalted",
            "source_pair",
        ],
    )
    write_csv(
        missing_csv,
        missing,
        ["api_id", "en_name", "poe2db_tw", "reason"],
    )

    output_zip = args.output_zip or (args.out_dir / "物价补丁.zip")
    summary = {
        "price_source": args.price_source,
        "patch_scope": args.patch_scope,
        "tablet_prices_enabled": not args.no_tablet_prices,
        "tablet_affix_prices_enabled": not args.no_tablet_affixes,
        "tablet_affix_colors_enabled": _tablet_affix_colors_enabled(args),
        "tablet_market": tablet_market,
        "local_base_price_coverage": write_local_price_coverage(args.out_dir, base_pairs, rows, patch_base_items),
        "price_strategy": (
            "poecurrency-cn ordinary summary: validate both sides against grouped local history, "
            "check repeated OCR jumps and supported decimal repairs, preserve domestic exchange rates. "
            "Calibrate weak books against same-league reference ranges learned from "
            "reliable domestic pairs by quote currency and category."
            if args.price_source == "poecurrency-cn"
            else f"{price_source_label(args.price_source)} first; fill missing prices in provider order"
        ),
        "league": args.league,
        "poe_ninja_league": args.poe_ninja_league,
        "poe_ninja_unique_armours_url": args.poe_ninja_unique_armours_url,
        "league_is_current": args.league_is_current == "true",
        "league_selection_source": league_selection_source,
        "league_discovery_url": league_discovery_url,
        "league_warnings": league_warnings,
        "snapshot_epoch": source_snapshot_epoch,
        "base_currency": source_base_currency,
        "price_items": len(best),
        "source_items": source_item_count,
        "unique_categories": len(unique_categories),
        "unique_items": len(unique_items),
        "unique_words_available": len(unique_names),
        "unique_words_patched": unique_words_patched,
        "unique_words_preserved": args.preserve_words,
        "unique_price_label_mode": args.unique_price_label_mode,
        "unique_words_clean_passthrough": False,
        "matched_items": len(rows),
        "local_match_ratio": local_match_gate["ratio"],
        "local_match_gate": local_match_gate["state"],
        "fallback_matched_items": fallback_rows_added,
        "fallback_matched_items_by_source": fallback_rows_added_by_source,
        # Keep the established fallback metric semantics. These counters
        # describe OCR price anomalies and live under explicit CN names.
        "high_value_reference_items": 0,
        "cn_listing_jump_quarantined_items": int(
            poecurrency_quality.get("listing_jump_quarantined_items", 0)
        ),
        "cn_history_window_quarantined_items": int(
            poecurrency_quality.get("history_window_quarantined_items", 0)
        ),
        "high_value_reference_warnings": high_value_reference_rows,
        "cn_high_value_fallback_threshold_divine": str(
            args.cn_high_value_fallback_threshold_divine
        ),
        "cn_high_value_fallback_max_ratio": str(
            args.cn_high_value_fallback_max_ratio
        ),
        "missing_items": len(missing),
        "divine_price_exalted": str(divine_exalted),
        "display_rates_exalted": {key: str(value) for key, value in display_rates.items()},
        "price_display_policy": "E/C/D ladder, range lower endpoint, truncate without rounding",
        "divine_exalted_ratio": divine_exalted_ratio_summary(divine_exalted),
        "primary_source_status": primary_source_status,
        "primary_source_warning": primary_source_warning,
        "fallback_price_sources": fallback_price_sources,
        "fallback_status": fallback_status,
        "fallback_warnings": fallback_warnings,
        "fallback_missing_items_by_source": fallback_missing_by_source,
        "fallback_divine_price_exalted_by_source": {
            source: str(value) for source, value in fallback_divine_by_source.items()
        },
        "poe2scout_fallback": bool(
            (args.price_source == "poe-ninja" and "poe2scout" in merged_price_sources)
            or "poe2scout" in fallback_divine_by_source
            or "poe2scout" in fallback_rows_added_by_source
        ),
        "cn_reference_source": args.cn_reference_source,
        "cn_reference_status": cn_reference_status,
        "cn_reference_warnings": cn_reference_warnings,
        "poe2db_fallback": bool(args.poe2db_fallback),
        "poecurrency_quality": poecurrency_quality,
        "cn_international_price_comparisons": cn_international_price_comparisons,
        "source_health": source_health_reports,
        "http_request_count": len(client.request_metrics()),
        "http_requests": client.request_metrics(),
        "feature_degradations": [],
        "whole_tablets": whole_tablets,
    }

    # The ordinary market and latest tablet season can differ. Never feed
    # optional prices into the samples used by the existing price tiers.
    colorize = not args.no_colorize_price and args.mode == "append"
    unique_colors = tablet_colors = None
    if colorize:
        unique_colors = replace(compute_price_color_thresholds(
            rows, display_rates.get("divine", divine_exalted), display_rates.get("chaos"),
        ), palette=args.price_palette)
        if not args.no_tablet_prices:
            tablet_rows = [row for key in ("base_prices", "unique_prices")
                           for row in whole_tablets.get(key, {}).values() if row]
            tablet_colors = replace(compute_price_color_thresholds(
                tablet_rows, tablet_display_rates.get("divine"), tablet_display_rates.get("chaos"),
            ), palette=args.price_palette)
    summary["price_palette"] = args.price_palette if colorize else None
    summary["unique_color_thresholds"] = unique_colors.to_report_dict() if unique_colors else None
    summary["tablet_name_color_thresholds"] = tablet_colors.to_report_dict() if tablet_colors else None

    # The tablet layer is applied after the regular BaseItemTypes zip exists.
    summary["tablet_affixes"] = {"status": "disabled"}

    if not args.no_build_patch:
        words_game_path = args.words_game_path or derive_words_game_path(
            args.game_path or ""
        )
        if patch_base_items:
            run_patch_builder(
                patch_script=args.patch_script,
                tc_baseitems=args.tc_baseitems,
                prices_csv=prices_csv,
                output_zip=output_zip,
                report=args.report or (args.out_dir / "price_patch.report.json"),
                mode=args.mode,
                patched_dat=args.patched_dat,
                game_path=args.game_path,
                clear_price_paths=hidden_cn_paths,
                preserve_unmatched_existing_price=(
                    local_match_gate["state"] in {"degraded", "unavailable"}
                    and args.league_is_current == "true"
                ),
                colorize_price=colorize,
                price_palette=args.price_palette,
                divine_exalted=display_rates.get("divine", divine_exalted),
                chaos_exalted=display_rates.get("chaos"),
            )
        else:
            if not args.game_path:
                raise SystemExit("--game-path is required when base item price labels are disabled")
            cleanup_report = args.report or (args.out_dir / "price_patch.report.json")
            run_patch_builder(
                patch_script=args.patch_script,
                tc_baseitems=args.tc_baseitems,
                prices_csv=prices_csv,
                output_zip=output_zip,
                report=cleanup_report,
                colorize_price=False,
                mode=args.mode,
                patched_dat=args.patched_dat,
                game_path=args.game_path,
            )
        # Clear tablet name labels and our English redirects before optional work.
        # A skipped/disabled layer must not leave old tablet prices active.
        if args.en_baseitems and args.en_baseitems.exists() and args.en_baseitems.resolve() != args.tc_baseitems.resolve():
            original_english = args.en_baseitems.read_bytes()
            clean_english = clean_tablet_layer(original_english)
            if clean_english != original_english:
                upsert_zip_entry(output_zip, "data/balance/baseitemtypes.datc64", clean_english)
        if not args.no_tablet_affixes:
            tablet_report_path = args.tablet_report or (args.out_dir / "tablet_affix.report.json")
            prerequisites = {
                "game_path": bool(args.game_path),
                "patched_dat": bool(args.patched_dat and args.patched_dat.exists()),
            }
            if not all(prerequisites.values()):
                missing = ", ".join(name for name, available in prerequisites.items() if not available)
                summary["tablet_affixes"] = {
                    "status": "skipped",
                    "reason": f"tablet prerequisites unavailable: {missing}",
                }
                print(
                    "warning: tablet affix layer skipped; other price layers remain active: "
                    f"missing {missing}", file=sys.stderr
                )
            else:
                output_backup = output_zip.read_bytes() if output_zip.exists() else None
                patched_backup = args.patched_dat.read_bytes()

                def restore_core_files():
                    if output_backup is None:
                        output_zip.unlink(missing_ok=True)
                    else:
                        output_zip.write_bytes(output_backup)
                    args.patched_dat.write_bytes(patched_backup)
                    tablet_report_path.unlink(missing_ok=True)

                try:
                    if not tablet_league:
                        raise ValueError(tablet_market['reason'])
                    progress("获取碑牌词缀价格（失败将跳过碑牌层）")
                    if affix_job is not None:
                        core_ready.set_result(True)
                        try:
                            summary["tablet_affixes"] = affix_job.result()
                        except TabletWorkerAccessViolation:
                            # The parallel child has exited. Discard all its
                            # staged output before a single non-overlapping run.
                            restore_core_files()
                            progress("碑牌词缀进程异常退出（0xC0000005），已恢复临时文件，正在单独重试一次")
                            affix_job = None
                    if affix_job is None:
                        summary["tablet_affixes"] = build_tablet_affix_resources_isolated(
                            **_affix_options(args, client, tablet_league, tablet_display_rates)
                        )
                    tablet_result = summary["tablet_affixes"]
                    schema = tablet_result.get("game_schema")
                    coverage = tablet_result.get("game_coverage")
                    if schema and coverage:
                        progress(
                            f"碑牌表校验：BaseItemTypes 每行 {schema['base_item_width']} 字节，"
                            f"Mods.Domain={schema['mods_domain']}，行情覆盖 "
                            f"{coverage['quoted_combinations']}/{coverage['game_combinations']} 组词缀"
                        )
                    for rarity, rarity_name in (("magic", "魔法"), ("rare", "稀有")):
                        source = tablet_result.get("api", {}).get("rarities", {}).get(rarity, {})
                        if source.get("status") != "ok":
                            continue
                        collection = source.get("partial_snapshot") or {}
                        if collection.get("expected") and not collection.get("complete"):
                            progress(f"碑牌{rarity_name}采集中 {collection.get('processed', 0)}/{collection['expected']}，可用 {source['rows']} 条")
                        if source.get("retained_quotes"):
                            progress(f"碑牌{rarity_name}本轮 {source['current_rows']} 条，沿用上轮 {source['previous_rows']} 条、"
                                     f"完整快照 {source['complete_rows']} 条、本地历史 {source['cache_rows']} 条，"
                                     f"最早沿用采样 {source.get('oldest_retained_at') or '未提供'}")
                        if source.get("recovered_medians") or source.get("majority_currency_medians"):
                            progress(f"碑牌{rarity_name}低样本换算暂停，按同季汇率还原中位价 {len(source['recovered_medians'])} 条，"
                                     f"采用过半币种中位价 {len(source['majority_currency_medians'])} 条，均加 * 供参考")
                        if source.get("native_only"):
                            progress(f"国服{rarity_name}词缀暂缺汇率，只采用同一币种的原价，不换算")
                        if source.get("snapshot_stale"):
                            sampled_at = source.get("oldest_sample_at") or source.get("published_at") or "未提供"
                            progress(f"{rarity_name}行情快照已过期，继续使用同赛季旧报价（最早采样：{sampled_at}）")
                        if source.get("exchange_rates_stale"):
                            updated_at = source.get("exchange_rates_updated_at") or "未提供"
                            progress(f"{rarity_name}行情汇率已过期，继续使用同赛季有效汇率（更新时间：{updated_at}）")
                    validation = tablet_result.get("quote_validation", {})
                    singles = len(validation.get("single_listings", []))
                    history = len(validation.get("history_listings", []))
                    if singles or history:
                        progress(f"碑牌词缀补价使用本服同赛季单笔挂牌 {singles} 组、历史接口报价 {history} 组，保留原币种")
                    if tablet_result["status"] == "partial":
                        unavailable = [name for name in ("api", "poe_ninja_precursor_tablets", "affix_templates")
                                       if name in tablet_result and tablet_result[name].get("status") != "ok"]
                        details = []
                        if unavailable:
                            details.append("已跳过不可用来源：" + ", ".join(unavailable))
                        excluded = tablet_result.get("quote_validation", {}).get("excluded", [])
                        missing = tablet_result.get("game_coverage", {}).get("missing_quotes", [])
                        low_samples = tablet_result.get("quote_validation", {}).get("low_samples", [])
                        if low_samples:
                            details.append(f"{len(low_samples)} 组挂牌样本不足，价格后加 *，仅供参考")
                        if excluded:
                            details.append(f"{len(excluded)} 组交易条件或币种无法准确匹配，保留无价")
                        if missing:
                            details.append(f"{len(missing)} 组词缀暂未取得可用挂牌，保留原文，下次更新时重查")
                        if not tablet_result.get("resources"):
                            details.append("碑牌词缀没有可用在线行情或同赛季缓存，本轮未写入词缀价格")
                        if not details:
                            details.append("部分行情沿用同赛季可用报价，详见碑牌报告")
                        progress("碑牌标价部分完成；" + "；".join(details))
                    else:
                        progress("碑牌词缀标价完成")
                    single = tablet_result.get("quote_validation", {}).get("single_source", [])
                    if single:
                        progress(f"{len(single)} 组词缀采用可用的单侧报价")
                    minimum = tablet_result.get("quote_validation", {}).get("minimum_price", [])
                    if minimum:
                        progress(f"{len(minimum)} 组词缀缺少中位价，使用可校验的最低价兜底，来源已记入报告")
                    references = tablet_result.get("quote_validation", {}).get("reference_quotes", [])
                    if references:
                        progress(f"{len(references)} 组词缀显示网站参考报价，查询范围说明已记入报告")
                except Exception as exc:
                    restore_core_files()
                    summary["tablet_affixes"] = {"status": "skipped", "reason": f"{type(exc).__name__}: {exc}"}
                    temporary_files = []
                    if args.tablet_template_it:
                        temporary_files.extend(args.tablet_template_it.parent.glob(".poe2price-*"))
                    if args.tablet_template_csd:
                        temporary_files.extend(args.tablet_template_csd.parent.glob(".poe2price-*"))
                    for temporary in temporary_files:
                        temporary.unlink(missing_ok=True)
                    print(
                        "warning: tablet affix layer skipped; other price layers remain active: "
                        f"{type(exc).__name__}: {exc}", file=sys.stderr
                    )
        # Independent whole-item prices still apply if the modifier layer failed.
        if (not args.no_tablet_prices and whole_tablets.get('base_prices')
                and args.patched_dat and args.patched_dat.exists()):
            try:
                whole_tablets['base_names'] = apply_cn_whole_tablet_names(
                    args.patched_dat,
                    output_zip,
                    args.game_path or "data/balance/traditional chinese/baseitemtypes.datc64",
                    whole_tablets,
                    tablet_colors,
                )
                progress(f"写入碑牌名称参考价（{len(whole_tablets['base_names'])} 类）")
            except Exception as exc:
                whole_tablets.update(status='partial', base_name_error=str(exc))
                progress(f"国服整件碑牌名称标价失败：{exc}")
        if can_patch_unique_words:
            if words_game_path:
                progress("处理传奇装备 Words 价格标记")
                patched_words = args.patched_words or (args.out_dir / "words.patched.datc64")
                if args.unique_price_label_mode != "off":
                    if args.price_source == "poecurrency-cn":
                        (
                            unique_words_patched,
                            unique_word_rows,
                            unique_word_missing,
                            fallback_unique_words_patched,
                        ) = patch_unique_word_prices_with_cn_fallback(
                            tc_words_path=args.tc_words,
                            unique_names=unique_names,
                            primary_prices=best,
                            fallback_prices=fallback_unique_by_name,
                            quarantined_names={row["api_id"] for row in poecurrency_quality.get("quarantined_unpriced", [])},
                            patched_words=patched_words,
                            label_mode=args.unique_price_label_mode,
                            tablet_prices=tablet_price_overrides,
                            color_thresholds=unique_colors, tablet_colors=tablet_colors,
                            excluded_names=excluded_unique_names,
                        )
                    else:
                        unique_words_patched, unique_word_rows, unique_word_missing = patch_unique_word_prices(
                            tc_words_path=args.tc_words,
                            unique_names=unique_names,
                            prices=best,
                            patched_words=patched_words,
                            label_mode=args.unique_price_label_mode,
                            excluded_names=excluded_unique_names,
                            tablet_prices=tablet_price_overrides,
                            color_thresholds=unique_colors, tablet_colors=tablet_colors,
                        )
                    unique_words_dat_changed = unique_words_patched > 0 or any(
                        row.get("status") == "cleaned" for row in unique_word_rows
                    )
                    if unique_words_dat_changed:
                        progress(f"写入传奇装备 Words 补丁 ({unique_words_patched} 条)")
                        upsert_zip_entry(
                            output_zip,
                            words_game_path,
                            patched_words.read_bytes(),
                        )
                    else:
                        progress("传奇装备 Words 无需改动，写入原始文件保持补丁完整")
                        upsert_zip_entry(
                            output_zip,
                            words_game_path,
                            args.tc_words.read_bytes(),
                        )
                        summary["unique_words_clean_passthrough"] = True
                else:
                    unique_word_rows, unique_word_missing = list_unique_word_price_candidates(
                        unique_names=unique_names,
                        prices=best,
                        reason="unique Words price labels disabled by unique-price-label-mode=off",
                    )
                    patched_words = args.patched_words or (
                        args.out_dir / "words.patched.datc64"
                    )
                    cleaned_rows = clean_unique_word_prices_file(
                        args.tc_words, unique_names, patched_words
                    )
                    unique_word_rows.extend(cleaned_rows)
                    if cleaned_rows:
                        progress(f"清理旧传奇装备价格标记 ({len(cleaned_rows)} 条)")
                        upsert_zip_entry(
                            output_zip,
                            words_game_path,
                            patched_words.read_bytes(),
                        )
                    else:
                        progress("传奇装备 Words 无需清理，写入原始文件保持补丁完整")
                        upsert_zip_entry(
                            output_zip,
                            words_game_path,
                            args.tc_words.read_bytes(),
                        )
                        summary["unique_words_clean_passthrough"] = True
            else:
                raise SystemExit(
                    "--words-game-path is required when patching unique Words prices"
                )
        elif not args.preserve_words and args.tc_words.exists() and words_game_path:
            progress("清理未启用的传奇装备价格标记")
            patched_words = args.patched_words or (args.out_dir / "words.patched.datc64")
            words_cleanup_failed = False
            try:
                cleaned_rows = clean_word_price_labels_file(args.tc_words, patched_words)
            except Exception as exc:
                if args.strict_feature_cleanup:
                    raise
                print(
                    "warning: failed to clean existing unique price labels; "
                    f"the current Words file will be copied unchanged: {exc}",
                    file=sys.stderr,
                )
                cleaned_rows = []
                words_cleanup_failed = True
                summary["feature_degradations"].append(
                    {
                        "feature": "unique-words",
                        "status": "preserved",
                        "reason": f"cleanup failed: {type(exc).__name__}: {exc}",
                    }
                )
            unique_word_rows.extend(cleaned_rows)
            if cleaned_rows:
                progress(f"写入清理后的 Words 文件 ({len(cleaned_rows)} 条)")
                upsert_zip_entry(
                    output_zip,
                    words_game_path,
                    patched_words.read_bytes(),
                )
            else:
                if words_cleanup_failed:
                    progress("Words 清理不可用，复制当前文件以保持补丁完整")
                else:
                    progress("Words 文件无需清理，写入原始文件保持补丁完整")
                upsert_zip_entry(
                    output_zip,
                    words_game_path,
                    args.tc_words.read_bytes(),
                )
                summary["unique_words_clean_passthrough"] = True
            if patch_unique_words and not args.no_uniques:
                unique_word_missing.append(
                    {
                        "api_id": "",
                        "en_name": "",
                        "reason": "missing Words or UniqueGoldPrices datc64 files",
                    }
                )
        elif patch_unique_words and not args.no_uniques:
            unique_word_missing.append(
                {
                    "api_id": "",
                    "en_name": "",
                    "reason": "missing Words or UniqueGoldPrices datc64 files",
                }
            )

    write_csv(
        unique_words_csv,
        unique_word_rows,
        [
            "words_row_index",
            "en_name",
            "old_name",
            "new_name",
            "price",
            "api_id",
            "price_exalted",
            "source_pair",
            "status",
            "reason",
        ],
    )
    write_csv(
        unique_words_missing_csv,
        unique_word_missing,
        ["api_id", "en_name", "reason"],
    )
    summary["unique_words_available"] = len(unique_names)
    summary["unique_words_patched"] = unique_words_patched
    whole_tablets['unique_names'] = [row for row in unique_word_rows
                                   if normalize_name(row.get('en_name', '')) in tablet_name_keys
                                   and row.get('status') == 'patched']
    if whole_tablets['unique_names']:
        progress(f"写入暗金碑牌最新赛季名称价格（{len(whole_tablets['unique_names'])} 种）")
    if whole_tablets.get('status') != 'disabled':
        expected_bases = len(whole_tablets.get('base_prices', {})) if not args.no_tablet_prices else 0
        expected_uniques = len(whole_tablets.get('unique_prices', {})) if effective_patch_unique_words and args.unique_price_label_mode != 'off' else 0
        applied_bases = len(whole_tablets.get('base_names', []))
        applied_uniques = len(whole_tablets['unique_names'])
        whole_tablets['installation_status'] = 'applied' if (
            not args.no_build_patch and applied_bases + applied_uniques > 0
            and applied_bases == expected_bases and applied_uniques == expected_uniques
            and not whole_tablets.get('unique_error') and not whole_tablets.get('reason')
        ) else 'unavailable'
        (args.out_dir / "whole_tablets.report.json").write_text(
            json.dumps(whole_tablets, ensure_ascii=False, indent=2), encoding='utf-8'
        )
    summary["fallback_unique_words_patched"] = fallback_unique_words_patched
    summary["unique_price_label_mode"] = args.unique_price_label_mode
    summary["missing_unique_word_prices"] = len(unique_word_missing)
    summary.setdefault("tablet_affixes", {"status": "disabled"})
    progress("写出构建报告")
    (args.out_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    if not args.compact_log:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"prices: {prices_csv}")
    if not args.no_build_patch:
        print(f"patch: {output_zip}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except ChinaPriceUnavailable as exc:
        raise SystemExit(str(exc)) from None
