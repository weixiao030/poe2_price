"""Estimate normal CN/overseas price differences from one matched market snapshot."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from decimal import Decimal
from math import exp, log, sqrt
from statistics import median
from typing import Any, Iterable

from .poecurrency_pricing import Decision, ITEM_RATIO, has_error, history_candidates, positive, ratio

# Normalized item name -> native quote currency -> independent provider -> price.
InternationalReferences = dict[str, dict[str, dict[str, Decimal]]]

# A minimum sample size and a robust outlier criterion, independent of prices,
# item identities, exchange rates and league. MAD * 1.4826 estimates log sigma.
MIN_PAIRS = 8
MAD_TO_SIGMA = 1.4826


def index_references(
    rows: Iterable[tuple[Any, ...]], base_unit: str,
) -> InternationalReferences:
    """Each provider gets at most one unambiguous vote in each currency."""
    indexed: InternationalReferences = {}
    ambiguous: set[tuple[str, str]] = set()
    for row in rows:
        key, source, price, rate = row[:4]
        chaos_rate = row[4] if len(row) > 4 else Decimal(0)
        value = positive(price)
        if not key or not value or (key, source) in ambiguous:
            continue
        units = indexed.setdefault(key, {base_unit: {}, "d": {}})
        if source in units[base_unit]:
            ambiguous.add((key, source))
            for bucket in units.values():
                bucket.pop(source, None)
            continue
        units[base_unit][source] = value
        if (divine := positive(rate)) and (converted := positive(value / divine)):
            units["d"][source] = converted
        if base_unit == "e" and (chaos := positive(chaos_rate)) and (converted := positive(value / chaos)):
            units.setdefault("c", {})[source] = converted
    return indexed


@dataclass(frozen=True)
class MarketQuote:
    api_id: str
    key: str
    category: str
    unit: str
    item: dict[str, Any]
    decision: Decision
    eligible: bool
    hidden: bool = False
    bids: tuple[Decimal, ...] = ()


@dataclass(frozen=True)
class Adjustment:
    price: Decimal
    flag: str
    detail: dict[str, Any]


def _location_scale(values: list[float]) -> tuple[float, float]:
    center = median(values)
    return center, MAD_TO_SIGMA * median(abs(v - center) for v in values)


def _fit_market(pairs: list[tuple[str, float]]) -> dict[str, tuple[float, float, int]]:
    """Shrink small categories towards the more stable currency-wide estimate."""
    center, sigma = _location_scale([v for _, v in pairs])
    fits = {"": (center, sigma, 0)}
    categories: dict[str, list[float]] = defaultdict(list)
    for category, value in pairs:
        if category:
            categories[category].append(value)
    for category, values in categories.items():
        if len(values) < MIN_PAIRS // 2:
            continue
        local, spread = _location_scale(values)
        weight = len(values) / (len(values) + MIN_PAIRS)
        fits[category] = (
            center + weight * (local - center),
            sigma + weight * (spread - sigma),
            len(values),
        )
    return fits


def _history_support(item: dict[str, Any], side: str, price: Decimal, *, exclude_echo: bool = False) -> int:
    # Overlapping windows often echo exactly the same observation.
    return len({v for v, _ in history_candidates(item, side)
                if ratio(v, price) <= ITEM_RATIO and not (exclude_echo and v == price)})


def _supported_bid_cap(
    bids: tuple[Decimal, ...], lower: Decimal, upper: Decimal, center_high: Decimal,
) -> Decimal | None:
    """A lone, outlying first bid needs two distinct, consistent lower levels."""
    nearby = sorted({price for price in bids[1:] if price and lower <= price <= upper})
    # A single lowball order, even if repeated at several levels, has no vote.
    for low, high in reversed(list(zip(nearby, nearby[1:]))):
        if ratio(low, high) <= ITEM_RATIO:
            return max(high, center_high)
    return None


def _towards_confirmed_side(
    quote: MarketQuote, edge: Decimal, side: str, target: Decimal, radius: float, sigma: float,
) -> Decimal:
    """Do not flip a historically supported book on a small move across the band."""
    buy, sell = quote.decision.book
    other, value = ("sell", sell) if side == "buy" else ("buy", buy)
    support = _history_support(quote.item, other, value)
    if not support:
        return target
    # Moving past the nearer provider's regional estimate requires stronger
    # evidence when several different domestic windows support the other side.
    excess = log(ratio(quote.decision.price, edge))
    beyond_center = max(0.0, log(ratio(edge, target)) - radius)
    required = sigma + support * beyond_center
    if excess >= required:
        return target
    weight = (excess / required) ** 2
    return edge * Decimal(str(exp(weight * log(target / edge))))


def calibrate_market(
    quotes: list[MarketQuote], references: InternationalReferences,
) -> tuple[dict[str, Adjustment], dict[str, int]]:
    """Reprice only weak local books outside the estimated CN price range.

    Fit on validated, two-sided observations only. An item under review can
    never train its own range, and no estimate feeds back into the same batch.
    E, C and D are separate markets. Each reference source supplies its own D
    conversion. The learned offsets are never used as currency exchange rates.
    """
    identities = Counter(q.key for q in quotes)
    ids = Counter(q.api_id for q in quotes)
    anchors: dict[str, list[tuple[str, float]]] = defaultdict(list)
    review = []
    for quote in quotes:
        if (not quote.eligible or not quote.key or identities[quote.key] != 1
                or ids[quote.api_id] != 1 or not quote.decision.price or not quote.unit):
            continue
        sources = references.get(quote.key, {}).get(quote.unit, {})
        values = [positive(value) for value in sources.values()]
        if not values or not all(values) or len(values) > 2 or ratio(max(values), min(values)) > ITEM_RATIO:
            continue
        item = quote.item
        buy, sell = quote.decision.book
        flags = quote.decision.flags
        if (not (buy or sell) or has_error(item) or positive(item.get("anomaly_count"))
                or any(flag.endswith("_decimal_shift") for flag in flags)):
            continue
        if buy and sell and ratio(buy, sell) <= ITEM_RATIO:
            if not flags:
                reference = (min(values) * max(values)).sqrt()
                anchors[quote.unit].append((quote.category, log(quote.decision.price / reference)))
            continue
        if not (buy and sell):
            # A missing current side with a matching opposite-side average is
            # better supported than an isolated, repeatedly sampled listing.
            other = "sell" if buy else "buy"
            if (quote.hidden or set(flags) - {"only_buy"} or len(values) != 2
                    or _history_support(item, other, quote.decision.price)):
                continue
        review.append((quote, buy, sell, sources, values))

    fits = {unit: _fit_market(pairs) for unit, pairs in anchors.items() if len(pairs) >= MIN_PAIRS}
    adjustments: dict[str, Adjustment] = {}
    reviewed = 0
    for quote, buy, sell, sources, values in review:
        market = fits.get(quote.unit)
        if not market:
            continue
        center, sigma, category_count = market.get(quote.category, market[""])
        # A perfectly flat sample should not turn rounding noise into a signal.
        # Give uncertain or single-provider estimates a wider acceptance range.
        sigma = max(log(ITEM_RATIO) / 5, sigma)
        radius = 2.5 * sigma
        bids = quote.bids if "only_buy" in quote.decision.flags else ()
        # OCR can scramble depth (e.g. a bid above the alleged best bid).
        # Such a book still identifies a missing ask, but cannot price bids.
        if bids and (bids[0] != buy or any(b > a for a, b in zip(bids, bids[1:]))):
            bids = ()
        if len(values) == 1:
            radius *= sqrt(2)
        elif not (buy and sell):
            side = "buy" if buy else "sell"
            local_support = _history_support(quote.item, side, quote.decision.price,
                                             exclude_echo="only_buy" in quote.decision.flags)
            # Reward a tight cluster, not repeated copies of a single order.
            # Use the observed regional dispersion, bounded to the same scale.
            nearby = {v for v in bids[1:] if v and v < buy and log(buy / v) <= min(sigma, log(ITEM_RATIO))}
            if len(nearby) >= 2:
                local_support += len(nearby)
            radius *= sqrt(1 + local_support / len(values))
        # Require a deviation against *both* providers in the same direction.
        lower = min(values) * Decimal(str(exp(center - radius)))
        upper = max(values) * Decimal(str(exp(center + radius)))
        original = quote.decision.price
        price = min(upper, max(lower, original))
        reason = "one_sided"
        if buy and sell:
            reason = "wide_spread"
            price = min(max(buy, sell), max(min(buy, sell), price))
            # Prefer a real CN quote to an interpolated value when just one
            # side is supported by both local history and two providers.
            supported = [
                (side, value) for side, value in (("buy", buy), ("sell", sell))
                if lower <= value <= upper and _history_support(quote.item, side, value)
            ]
            if len(values) == 2 and len(supported) == 1 and price != original:
                side, target = supported[0]
                price = _towards_confirmed_side(quote, price, side, target, radius, sigma)
                if quote.hidden and positive(quote.item.get(f"latest_{side}1")) != target:
                    continue
                reason = f"confirmed_{side}" if price == target else f"towards_{side}"
            elif quote.hidden:
                continue
        elif price != original:
            # The inward shift is quadratic near the edge, then grows at
            # most one-for-one with the log excess. Even an extreme outlier
            # retains a full robust sigma of regional leeway.
            excess = log(ratio(price, original))
            inward = min(radius - sigma, excess * excess / (sigma + excess))
            shift = Decimal(str(exp(inward)))
            price = price * shift if price > original else price / shift
            if original > upper and bids:
                cap = _supported_bid_cap(bids, lower, upper, max(values) * Decimal(str(exp(center))))
                if cap and cap < price:
                    price = cap
                    reason = "only_buy_depth"
        reviewed += 1
        if price == original or not positive(price):
            continue
        flag = "market_adjusted_up" if price > original else "market_adjusted_down"
        adjustments[quote.api_id] = Adjustment(price, flag, {
            "name": quote.item.get("item_name"), "english_name": quote.item.get("engname"),
            "unit": quote.unit, "reason": reason,
            "before": str(original), "after": str(price),
            "validated_buy": str(buy), "validated_sell": str(sell),
            "expected_low": str(lower), "expected_high": str(upper),
            "unit_samples": len(anchors[quote.unit]), "category_samples": category_count,
            "international_prices": {key: str(value) for key, value in sources.items()},
            **({"verified_bids": [str(v) for v in bids if v]} if bids else {}),
        })
    raised = sum(a.flag == "market_adjusted_up" for a in adjustments.values())
    return adjustments, {
        "anchor_items": sum(map(len, anchors.values())), "reviewed_items": reviewed,
        "raised_items": raised, "lowered_items": len(adjustments) - raised,
    }
