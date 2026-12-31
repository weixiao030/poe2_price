"""Optional POE China order-book evidence. Never replace a summary snapshot."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import time
from typing import Any, Callable
from urllib.parse import urlencode

from .http_client import RetryingRequests
from .market_calibration import InternationalReferences
from .poecurrency_pricing import (
    ITEM_RATIO, JUMP_RATIO, ZERO, QuoteUnitState, history_candidates, only_buy_status, positive, ratio, select_price,
)

# One bounded, optional batch. The summary remains sufficient on its own.
MAX_BOOKS = 50
BOOK_SECONDS = 3.0
CN_TZ = timezone(timedelta(hours=8))


@dataclass(frozen=True)
class Book:
    only_buy: bool
    bids: tuple[Decimal, ...]
    mixed_units: bool
    previous_unit: str


@dataclass
class BookReview:
    only_buy: list[dict[str, str]] = field(default_factory=list)
    missing_sell: int = 0
    unit_changes: list[str] = field(default_factory=list)
    uncertain_units: list[str] = field(default_factory=list)

    def record(self, item: dict[str, Any], book: Book | None, state: QuoteUnitState) -> None:
        name = str(item.get("item_name") or item.get("engname") or "")
        if state == "changed":
            self.unit_changes.append(name)
        elif state == "uncertain":
            self.uncertain_units.append(name)
        if only_buy_status(item):
            self.only_buy.append({"name": name, "source": "book" if book else "summary",
                                  "unit": str(item.get("currency_unit") or item.get("unit") or ""),
                                  "buy": str(positive(item.get("latest_buy1")))})
        elif (only_buy_status(item) is None and positive(item.get("latest_buy1"))
              and _level(item.get("latest_sell1")) == ZERO):
            self.missing_sell += 1

    def summary(self) -> dict[str, Any]:
        return {"only_buy_items": len(self.only_buy), "only_buy_quotes": self.only_buy,
                "missing_sell1_items": self.missing_sell, "quote_unit_changes": self.unit_changes,
                "quote_unit_uncertain": self.uncertain_units}


def book_messages(quality: dict[str, Any]) -> list[str]:
    messages = []
    if quality.get("book_status") == "unavailable":
        messages.append("五档行情暂不可用，继续使用国服汇总报价")
    if quotes := quality.get("only_buy_quotes"):
        names = [" ".join(q["name"].split())[:100] for q in quotes[:MAX_BOOKS]]
        messages.append(f"国服共 {len(quotes)} 件只有买盘、没有卖盘，可能存在控盘风险，"
                        f"估价仅供参考。仅买盘物品：{'、'.join(names[:10])}")
        for start in range(10, len(names), 10):
            messages.append("仅买盘物品：" + "、".join(names[start:start + 10]))
        if len(quotes) > len(names):
            messages.append("完整仅买盘名单见 summary.json 的 poecurrency_quality.only_buy_quotes")
    if changes := quality.get("quote_unit_changes"):
        messages.append(f"国服计价单位变化：{len(changes)} 件已隔离跨币种历史均价")
    if uncertain := quality.get("quote_unit_uncertain"):
        names = "、".join(" ".join(name.split())[:100] for name in uncertain[:10])
        messages.append(f"国服历史报价单位待核实，暂不标价 {len(uncertain)} 件：{names}")
    return messages


def _time(value: Any) -> datetime | None:
    try:
        stamp = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
        return stamp if stamp.tzinfo else stamp.replace(tzinfo=CN_TZ)
    except (ValueError, OverflowError):
        return None


def _level(value: Any) -> Decimal | None:
    # An invalid field or a missing level is not affirmative evidence of zero.
    if isinstance(value, bool):
        return None
    if str(value).strip() in {"0", "0.0"}:
        return ZERO
    return positive(value) or None


def _allowed_units(base: str) -> set[str]:
    return {"e", "c", "d"} if base == "e" else {base, "d"}


def _match_book(
    card: dict[str, Any], item: dict[str, Any], category: str, base: str,
) -> Book | None:
    if (card.get("category_label") != category or card.get("eng_name") != item.get("engname")
            or card.get("name") != item.get("item_name")):
        return None
    stamp = _time(item.get("latest_datetime"))
    if stamp is None:
        return None
    unit = item["currency_unit"]
    rows = card.get("history_rows") or []
    if not isinstance(rows, list):
        return None
    history = [
        (t, row) for row in rows
        if isinstance(row, dict) and row.get("item_name") == item["item_name"]
        and row.get("category_label") == category
        and (t := _time(row.get("datetime"))) and stamp - timedelta(hours=24) <= t <= stamp
    ]
    # A newer item card must not leak a later price into this snapshot.
    same = [row for t, row in history if t == stamp]
    if _time(card.get("latest_datetime")) == stamp:
        same.append({**card, **{k.removeprefix("latest_"): v for k, v in card.items()
                                if k.startswith("latest_")}})
    if not same or any(row.get("currency_unit") != unit for row in same):
        return None
    keys = [f"{side}{n}" for side in ("buy", "sell") for n in range(1, 6)]
    levels = {tuple(_level(row.get(key)) for key in keys) for row in same}
    if len(levels) != 1:
        return None
    prices = levels.pop()
    if (None in prices or prices[0] != _level(item.get("latest_buy1"))
            or prices[5] != _level(item.get("latest_sell1"))):
        return None
    prev = _time(item.get("prev_buy1_datetime"))
    previous_units = {row.get("currency_unit") for t, row in history if t == prev and t < stamp
                      and positive(row.get("buy1")) == positive(item.get("prev_buy1"))}
    previous_unit = previous_units.pop() if len(previous_units) == 1 else ""
    mixed = any(row.get("currency_unit") in _allowed_units(base) - {unit}
                and (positive(row.get("buy1")) or positive(row.get("sell1")))
                for t, row in history if t < stamp)
    return Book(bool(any(prices[:5]) and not any(prices[5:])), prices[:5], mixed, previous_unit)


def domestic_rate(categories: list[dict[str, Any]], base: str) -> Decimal:
    """Only used to recognize unit changes and rank candidates for checking."""
    rates = [
        select_price(item, divine=True).price
        for category in categories for item in category.get("items", [])
        if item.get("currency_unit") == base and (
            item.get("engname") == "Divine Orb" or item.get("item_name") in {"神圣石", "神圣宝珠", "Divine Orb"}
        )
    ]
    return rates[0] if len(rates) == 1 else ZERO


def domestic_chaos_rate(categories: list[dict[str, Any]]) -> Decimal:
    """POE2 domestic Chaos-to-Exalted rate for cross-unit checks and ranking."""
    rates = [
        select_price(item).price
        for category in categories for item in category.get("items", [])
        if item.get("currency_unit") == "e" and (
            item.get("engname") == "Chaos Orb" or item.get("item_name") in {"混沌石", "混沌宝珠", "混沌寶珠", "Chaos Orb"}
        )
    ]
    return rates[0] if len(rates) == 1 else ZERO


def _old_scale(item: dict[str, Any], unit: str, rate: Decimal) -> list[Decimal]:
    """Find rolling averages still on the opposite side of the local D rate."""
    buy = positive(item.get("latest_buy1"))
    if not (buy and rate > JUMP_RATIO):
        return []
    converted = buy * rate if unit == "d" else buy / rate
    history = history_candidates(item, "buy")
    previous = next((v for v, key in history if key == "prev_buy1"), ZERO)
    if not previous or min(ratio(previous, buy), ratio(previous, converted)) > ITEM_RATIO:
        return []
    means = [v for v, key in history if key != "prev_buy1"] or [previous]
    if any(ratio(v, buy) <= JUMP_RATIO for v in means):
        return []
    return [v for v in means if ratio(v, converted) <= ITEM_RATIO]


def fetch_books(
    client: RetryingRequests, categories: list[dict[str, Any]], *, version: int,
    summary_url: str, current: bool,
    references: InternationalReferences | None = None, key_for: Callable[[str], str] | None = None,
) -> tuple[dict[str, Book], str]:
    """Confirm high-value missing asks against the same public CN snapshot."""
    if not current or summary_url != f"https://poecurrency.top/api/summary?version={version}":
        return {}, "skipped"
    base = "e" if version == 2 else "c"
    allowed = _allowed_units(base)
    rate = domestic_rate(categories, base)
    chaos_rate = domestic_chaos_rate(categories) if base == "e" else ZERO
    now = datetime.now(CN_TZ)
    entries = [(str(i.get("item_name") or ""), c.get("category_label"), i)
               for c in categories for i in c.get("items", [])]
    counts = Counter(name for name, _, _ in entries)
    candidates = []
    for name, category, item in entries:
        stamp = _time(item.get("latest_datetime"))
        unit = item.get("currency_unit")
        buy = positive(item.get("latest_buy1"))
        if (not name or not category or not item.get("engname") or counts[name] != 1
                or "," in name or len(name) > 100 or unit not in allowed or not buy
                or not stamp or not timedelta(0) <= now - stamp <= timedelta(hours=24)
                or item["engname"] in ("Divine Orb", "Exalted Orb", "Chaos Orb")):
            continue
        change = bool(_old_scale(item, unit, rate)) if unit in (base, "d") else False
        if not change and (only_buy_status(item) is not None or _level(item.get("latest_sell1")) != ZERO):
            continue
        # An unusually low bid can hide a valuable item. Include it in the
        # bounded verification batch when both providers see a higher scale.
        priority = buy
        if references and key_for:
            key = key_for(str(item["engname"]))
            values = tuple(references.get(key, {}).get(unit, {}).values())
            if (len(values) == 2 and all(positive(v) for v in values)
                    and ratio(*values) <= ITEM_RATIO and min(values) > buy * ITEM_RATIO):
                priority = min(values)
        scale = rate if unit == "d" else (chaos_rate if unit == "c" and base == "e" and chaos_rate > 0 else 1)
        candidates.append((change, priority * scale, name, category, item))
    if not candidates:
        return {}, "skipped"
    selected = {}
    for _, _, name, category, item in sorted(candidates, reverse=True)[:MAX_BOOKS]:
        query = urlencode(dict(version=version, page=1, limit=len(selected) + 1,
                               item_names=",".join([*selected, name])))
        if len(query) > 6000:
            break
        selected[name] = (category, item)
    url = "https://poecurrency.top/api/db/items?" + urlencode(
        dict(version=version, page=1, limit=len(selected), item_names=",".join(selected))
    )
    try:
        payload = client.get_json(url, retry=False, deadline=time.monotonic() + BOOK_SECONDS)
        cards = payload.get("items") if isinstance(payload, dict) else None
        if not isinstance(cards, list):
            return {}, "unavailable"
        names = Counter(c.get("name") for c in cards if isinstance(c, dict))
        books = {}
        for card in cards:
            name = card.get("name") if isinstance(card, dict) else None
            if name not in selected or names[name] != 1:
                continue
            category, item = selected[name]
            if book := _match_book(card, item, category, base):
                books[name] = book
        return books, "ok" if len(books) == len(selected) else "partial"
    except Exception:
        # This optional public batch must never block a valid domestic build.
        return {}, "unavailable"


def prepare_quote(
    item: dict[str, Any], book: Book | None, *, unit: str, base: str, rate: Decimal,
    references: tuple[Decimal, ...] = (), chaos_rate: Decimal = ZERO,
) -> tuple[dict[str, Any], QuoteUnitState]:
    """Never interpret an old 900 E bid as 900 D on the first D tick."""
    if book and only_buy_status(item) is None:
        item = dict(item, only_buy=book.only_buy)
    allowed = _allowed_units(base)
    declared = str(item.get("prev_buy1_currency_unit") or item.get("prev_currency_unit") or "").strip().lower()
    prior = (book.previous_unit if book else "") or declared
    if prior not in allowed:
        prior = ""
    changed = bool(prior and prior != unit) or bool(book and book.mixed_units)
    if not changed and unit in {base, "d"} and (means := _old_scale(item, unit, rate)):
        # In the absence of unit history, a bid-only flag does not confirm a
        # new scale. Require a second local quote or two independent sources.
        sell = ZERO if only_buy_status(item) else positive(item.get("latest_sell1"))
        buy = positive(item.get("latest_buy1"))
        previous = positive(item.get("prev_buy1"))
        dual = len(references) == 2 and all(positive(v) for v in references) and ratio(*references) <= ITEM_RATIO
        supports_old = dual and any(all(ratio(v, ref) <= ITEM_RATIO for ref in references) for v in means)
        supports_new = dual and all(ratio(buy, ref) <= ITEM_RATIO for ref in references)
        adjacent = ratio(buy, previous) <= ITEM_RATIO
        if supports_old or (prior == unit and not adjacent):
            return item, "unchanged"
        if not (supports_new or adjacent or (sell and ratio(buy, sell) <= ITEM_RATIO)):
            # Neither scale is defensible. In particular, never display a
            # multi-hundred D fallback solely because an old E mean exists.
            return item, "uncertain"
        changed = True
        if adjacent:
            prior = unit
    if not changed:
        return item, "unchanged"
    # A cross-unit average cannot be converted as a whole. Keep a previous
    # quote only with a known unit, and only after domestic conversion.
    clean = {k: v for k, v in item.items() if not k.startswith(("buy_avg", "sell_avg"))}
    previous = positive(item.get("prev_buy1"))
    if prior != unit:
        unit_to_base = {base: Decimal(1), "d": rate}
        if base == "e":
            unit_to_base["c"] = chaos_rate
        prior_scale = unit_to_base.get(prior, ZERO)
        unit_scale = unit_to_base.get(unit, ZERO)
        if prior in allowed and prior_scale > 0 and unit_scale > 0 and previous:
            clean["prev_buy1"] = previous * prior_scale / unit_scale
        else:
            clean.pop("prev_buy1", None)
    return clean, "changed"
