"""Robust pricing from the ordinary poecurrency summary and optional corroboration.

The windows are correlated summaries, not independent trades. Group aliases,
compare each book side to its own history, and never vote across item names.
No token, history endpoint, external exchange rate, or network calls are used.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

ZERO = Decimal(0)
PAIR_RATIO = Decimal(5)
ITEM_RATIO = Decimal(3)
DIVINE_RATIO = Decimal(2)
JUMP_RATIO = Decimal(5)
QuoteUnitState = Literal["unchanged", "changed", "uncertain"]


def positive(value: Any) -> Decimal:
    """Bound arithmetic, not market value; reject malformed/overflowing OCR."""
    if value is None or isinstance(value, bool):
        return ZERO
    try:
        price = Decimal(str(value))
        return price if price.is_finite() and Decimal('1e-12') <= price <= Decimal('1e12') else ZERO
    except (InvalidOperation, TypeError, ValueError):
        return ZERO


def ratio(left: Decimal, right: Decimal) -> Decimal:
    return max(left, right) / min(left, right) if left > 0 and right > 0 else ZERO


def has_error(item: dict[str, Any]) -> bool:
    return str(item.get('error', '')).strip().lower() in {'true', '1', 'yes'} or bool(item.get('error_info'))


def only_buy_status(item: dict[str, Any]) -> bool | None:
    """An empty first ask alone does not prove that all five asks are absent."""
    value = str(item.get("only_buy", item.get("onlyBuy", ""))).strip().casefold()
    if value in {"true", "1", "yes"}:
        return True
    if value in {"false", "0", "no"}:
        return False
    return None


@dataclass(frozen=True)
class Decision:
    price: Decimal
    field: str
    flags: tuple[str, ...] = ()
    # Bounds available for subsequent market calibration. A rejected OCR print
    # must not re-enter the calculation as one end of a wide book.
    book: tuple[Decimal, Decimal] = (ZERO, ZERO)

    @property
    def quarantined(self) -> bool:
        """Do not let an international fallback undo a local rejection."""
        return not self.price and any(flag in self.flags for flag in (
            "listing_jump_quarantined", "only_buy", "quote_unit_changed", "quote_unit_uncertain",
        ))


@dataclass(frozen=True)
class Reference:
    price: Decimal = ZERO
    field: str = ''
    support: int = 0
    conflict: bool = False


def _first(item: dict[str, Any], fields: tuple[str, ...]) -> tuple[Decimal, str]:
    for field in fields:
        price = positive(item.get(field))
        if price:
            return price, field
    return ZERO, ''


_CN_TZ = timezone(timedelta(hours=8))


def _parse_iso_datetime(raw: Any) -> datetime:
    text = str(raw or '').strip()
    if not text:
        raise ValueError('empty datetime')
    if text.endswith(('Z', 'z')):
        text = text[:-1] + '+00:00'
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=_CN_TZ)
    return parsed


def _previous_gap(item: dict[str, Any]) -> float | None:
    try:
        latest = _parse_iso_datetime(item.get('latest_datetime'))
        previous = _parse_iso_datetime(item.get('prev_buy1_datetime'))
        return (latest - previous).total_seconds()
    except (TypeError, ValueError):
        return None


def _recent_previous(item: dict[str, Any]) -> bool:
    if not item.get('latest_datetime') or not item.get('prev_buy1_datetime'):
        return True
    gap = _previous_gap(item)
    return gap is not None and 0 <= gap <= 86400


def _adjacent_previous(item: dict[str, Any]) -> bool:
    gap = _previous_gap(item)
    return gap is not None and 0 < gap <= 7200


def history_candidates(item: dict[str, Any], side: str) -> list[tuple[Decimal, str]]:
    # One vote per window. A 12h alias must not count again as today's average,
    # nor a 24h alias as yesterday's average (the live API duplicates them).
    candidates = [
        _first(item, (f'{side}_avg_12h', f'{side}_avg')),
        _first(item, (f'{side}_avg_24h', f'{side}_avg_yesterday')),
    ]
    if side == 'buy' and _recent_previous(item):
        candidates.append(_first(item, ('prev_buy1',)))
    return [(v, f) for v, f in candidates if v > 0]


def _history(item: dict[str, Any], side: str, limit: Decimal) -> Reference:
    candidates = history_candidates(item, side)
    if not candidates:
        return Reference()
    # Select the largest mutually consistent cluster. Prefer the recent mean
    # on ties; an isolated previous OCR quote cannot outweigh two windows.
    ordered = sorted(candidates)
    clusters = [
        [entry for entry in ordered if low <= entry[0] <= low * limit]
        for low, _field in ordered
    ]
    cluster = max(clusters, key=lambda c: (len(c), *(int(entry in c) for entry in candidates)))
    values = [v for v, _f in cluster]
    mid = len(values) // 2
    median = values[mid] if len(values) % 2 else (values[mid - 1] * values[mid]).sqrt()
    field = cluster[0][1] if len(cluster) == 1 else f'{side}_history_median'
    return Reference(median, field, len(cluster), len(cluster) < len(candidates))


def _combine(buy: Decimal, sell: Decimal, buy_field: str, sell_field: str, divine: bool) -> Decision:
    if buy and sell:
        if divine and ratio(buy, sell) > DIVINE_RATIO:
            return Decision(ZERO, '', ('divine_rate_conflict',))
        if ratio(buy, sell) > PAIR_RATIO:
            # A persistent wide book is not proof the cheaper side is correct.
            return Decision(buy, f'{buy_field}_wide_spread', ('wide_spread',))
        if divine:
            return Decision(buy, f'{buy_field}_divine_ratio')
        return Decision((buy * sell).sqrt(), f'geo_{buy_field}_{sell_field}')
    if buy:
        return Decision(buy, f'{buy_field}_only')
    if sell:
        return Decision(sell, f'{sell_field}_only')
    return Decision(ZERO, '')


def _confirmed(value: Decimal, references: tuple[Decimal, ...], tolerance: Decimal) -> bool:
    return (len(references) == 2 and all(positive(ref) for ref in references)
            and ratio(*references) <= ITEM_RATIO
            and all(ratio(value, ref) <= tolerance for ref in references))


def _check_echoed_quotes(
    item: dict[str, Any],
    raw: dict[str, Decimal],
    references: tuple[Decimal, ...],
) -> Decision | None:
    """Check for a bad OCR sample included in both rolling averages.

    prev_buy1 is a prior bid, not a historical ask. A persistent bid/ask
    spread must never be classified as a jump solely by comparing the two.
    International prices may corroborate a domestic quote, never supply one.
    """
    previous = positive(item.get('prev_buy1'))
    if not previous or not any(raw.values()) or not _adjacent_previous(item):
        return None

    def echoed_mean(side: str) -> Decimal:
        short = positive(item.get(f'{side}_avg_12h'))
        long = positive(item.get(f'{side}_avg_24h'))
        if short and long and ratio(short, long) <= Decimal('1.05'):
            return short
        return ZERO

    def confirmed(value: Decimal, tolerance: Decimal = ITEM_RATIO) -> bool:
        return _confirmed(value, references, tolerance)

    means = {side: echoed_mean(side) for side in raw}
    jump = JUMP_RATIO
    buy, sell = raw['buy'], raw['sell']
    # Consecutive integer OCR prints (e.g. 193, 210 instead of 1.93, 2.10)
    # can corrupt prev_buy1 as well. A lasting wide book will have a buy
    # average near the bids. Require a mixed mean, two plausible decimal
    # shifts, a stable ask AND two independent confirmations of that ask.
    if (buy and sell and buy > sell * 50 and previous > sell * 50
            and all(v == v.to_integral_value() and ratio(v / 100, sell) <= Decimal('1.5')
                    for v in (buy, previous))
            and sell * jump < means['buy'] < min(previous, buy) * Decimal('0.75')
            and means['sell'] and ratio(means['sell'], sell) <= Decimal('1.25')
            and confirmed(sell, Decimal('1.5'))):
        return Decision(sell, 'latest_sell1_confirmed_after_repeated_jump',
                        ('listing_jump_quarantined', 'repeated_decimal_jump', 'international_quote_confirmed'))

    if buy and sell and ratio(buy, sell) <= PAIR_RATIO:
        # A previous bad sample can remain in both windows even after the
        # book recovers. Require a sound opposite side and the adjacent bid.
        local_support = all(ratio(v, previous) <= ITEM_RATIO for v in raw.values())
        recovered_book = (ratio(buy, sell) <= Decimal('1.5')
                          and all(confirmed(v, Decimal('1.5')) for v in raw.values()))
        if (has_error(item) and (local_support or recovered_book)
                and any(means[s] > max(raw[s], previous if local_support else raw[t]) * jump
                        and means[t] and ratio(raw[t], means[t]) <= ITEM_RATIO
                        for s, t in (('buy', 'sell'), ('sell', 'buy')))):
            current = _combine(buy, sell, 'latest_buy1', 'latest_sell1', False)
            return Decision(current.price, current.field, ('history_window_quarantined',))
        if all(confirmed(v) for v in raw.values()):
            # Independent confirmation may resolve missing history, but it
            # cannot override the ordinary guard against stable local history.
            if (has_error(item) and all(v > previous * jump for v in raw.values())
                    and all(not positive(item.get(f'{s}_{field}')) for s in raw
                            for field in ('avg', 'avg_12h', 'avg_24h', 'avg_yesterday'))):
                current = _combine(buy, sell, 'latest_buy1', 'latest_sell1', False)
                return Decision(current.price, current.field, ('international_move_confirmed',))
            return None

    # The suspect side must have pulled its OWN means well above the old
    # level, but those means must still be well below the suspect print.
    # A stable 750/100 book, for example, fails this test on both sides.
    suspect = {s for s, value in raw.items()
               if previous * jump < means[s] <= value / 2}
    if not suspect:
        return None
    for side, value in raw.items():
        if side in suspect or not value or ratio(value, previous) > ITEM_RATIO:
            continue
        if (means[side] and ratio(value, means[side]) <= ITEM_RATIO) or confirmed(value):
            flags = ('listing_jump_quarantined',)
            if confirmed(value):
                flags += ('international_quote_confirmed',)
            return Decision(value, f'latest_{side}1_confirmed_after_quarantining_jump', flags)

    if all(not value or side in suspect for side, value in raw.items()):
        if confirmed(previous):
            return Decision(previous, 'prev_buy1_confirmed_by_international_references',
                            ('listing_jump_quarantined', 'international_quote_confirmed'))
        if has_error(item) and not all(confirmed(raw[s]) for s in suspect):
            return Decision(ZERO, '', ('listing_jump_quarantined',))
    return None


def select_price(
    item: dict[str, Any], *, divine: bool = False,
    references: tuple[Decimal, ...] | None = (),
    unit_state: QuoteUnitState = "unchanged",
) -> Decision:
    flags = []
    if not divine and only_buy_status(item):
        # The provider's five-level signal supersedes a residual first ask.
        # Do not let an old ask become the entire estimate if the bid is bad.
        item = dict(item, latest_sell1=ZERO)
        flags.append("only_buy")
    if unit_state == "uncertain" and not divine:
        return Decision(ZERO, "", (*flags, "quote_unit_uncertain"))
    if unit_state == "changed" and not divine:
        flags.append("quote_unit_changed")
    decision = _select_local_price(item, divine, references)
    if flags:
        return replace(decision, flags=(*flags, *decision.flags))
    return decision


def _select_local_price(
    item: dict[str, Any], divine: bool, references: tuple[Decimal, ...] | None,
) -> Decision:
    limit = DIVINE_RATIO if divine else ITEM_RATIO
    refs = {side: _history(item, side, limit) for side in ('buy', 'sell')}
    if not divine and only_buy_status(item):
        refs['sell'] = Reference()
    raw = {side: positive(item.get(f'latest_{side}1')) for side in refs}
    values = dict(raw)
    flags: list[str] = []
    error = has_error(item)
    # '9 -> 10' is an error on the source. Treat its flag as supporting evidence,
    # not as an order to replace a plausible current quote with stale averages.
    for side, ref in refs.items():
        if ref.conflict:
            flags.append(f'{side}_history_conflict')
        if values[side] and ref.price and ratio(values[side], ref.price) > limit:
            values[side] = ZERO
            flags.append(f'{side}_outlier')
        elif values[side] and error and not ref.price:
            values[side] = ZERO
            flags.append(f'{side}_unconfirmed_error')

    unit = str(item.get('currency_unit') or item.get('unit') or '').strip().lower()
    if not divine and unit in {'d', 'divine', 'divine orb', 'divine_orb', '神圣石', '神圣宝珠'}:
        for low_side, high_side in (('buy', 'sell'), ('sell', 'buy')):
            low, high = raw[low_side], raw[high_side]
            ref = refs[low_side]
            if not (low and low != low.to_integral_value()
                    and high > low and high == high.to_integral_value()):
                continue
            supported_low = bool(values[low_side] and ref.support >= 2)
            # Repeated missing decimals also contaminate arithmetic averages:
            # a mix of ~2D and ~200D becomes ~30D. Keep the established 100x
            # repair only when BOTH weak means sit strictly between the scales;
            # a historical cluster supporting the high scale vetoes it.
            mixed_means = all(
                r.support == 1 and low * ITEM_RATIO < r.price < high / ITEM_RATIO
                for r in refs.values()
            )
            if not (supported_low or mixed_means):
                continue
            repairs = [high / scale for scale in (Decimal(10), Decimal(100))
                       if ratio(high / scale, low) <= Decimal('1.5')
                       and (supported_low and ratio(high / scale, ref.price) <= Decimal('1.5')
                            or mixed_means and scale == 100)]
            if len(repairs) == 1:
                # The fractional side can also be wrong. Do not divide a real
                # high quote that survived its own history and both providers.
                if (values[high_side] and refs[high_side].support >= 2 and references
                        and _confirmed(high, references, ITEM_RATIO)
                        and all(ratio(low, v) > ITEM_RATIO for v in references)):
                    return Decision(high, f'latest_{high_side}1_confirmed_high_scale',
                                    (*flags, 'high_scale_confirmed'))
                values[low_side] = low
                values[high_side] = repairs[0]
                flags.append(f'{high_side}_decimal_shift')
                if not supported_low:
                    flags.append('mixed_scale_history')

    if not divine and references is not None and not any(f.endswith('_decimal_shift') for f in flags):
        checked = _check_echoed_quotes(item, raw, references)
        if checked is not None:
            return checked

    # If only one side has history, its valid current quote can identify a
    # contradictory unanchored quote. This is evidence, not a min(price) rule.
    if values['buy'] and values['sell'] and ratio(values['buy'], values['sell']) > PAIR_RATIO:
        for side, other in (('buy', 'sell'), ('sell', 'buy')):
            if not refs[side].price and refs[other].price:
                values[side] = ZERO
                flags.append(f'{side}_unconfirmed_spread')
                break

    # On a persistently illiquid book, rejecting a bad buy quote must not make
    # the valuation collapse to a historical lowball sell order. Use the
    # supported buy history until its current quote becomes plausible again.
    if (not divine and raw['buy'] and not values['buy'] and values['sell']
            and refs['buy'].support >= 2
            and ratio(refs['buy'].price, refs['sell'].price) > PAIR_RATIO):
        # A formerly wide book can close. The ask still passes its own history.
        # Accept a clean, corroborating previous bid or two independent sources.
        # A simultaneous two-sided jump cannot pass here.
        previous = positive(item.get('prev_buy1'))
        cluster = (previous, raw['buy'], raw['sell'])
        local = (not error and previous and _adjacent_previous(item)
                 and max(cluster) <= min(cluster) * ITEM_RATIO)
        overseas = (references and ratio(raw['buy'], raw['sell']) <= Decimal('1.5')
                    and all(_confirmed(v, references, Decimal('1.5')) for v in raw.values()))
        if local or overseas:
            return Decision((raw['buy'] * raw['sell']).sqrt(), 'geo_confirmed_convergence',
                            (*flags, 'local_convergence_confirmed' if local else 'book_convergence_confirmed'))
        flags.extend(('history_fallback', 'wide_spread'))
        return Decision(refs['buy'].price, f'{refs["buy"].field}_history_fallback',
                        tuple(dict.fromkeys(flags)), (refs['buy'].price, values['sell']))

    decision = _combine(values['buy'], values['sell'], 'latest_buy1', 'latest_sell1', divine)
    if not decision.price:
        flags.extend(decision.flags)
        # Use a historical estimate only when no validated current side remains.
        decision = _combine(refs['buy'].price, refs['sell'].price,
                            refs['buy'].field, refs['sell'].field, divine)
        if decision.price:
            decision = Decision(decision.price, f'{decision.field}_history_fallback', decision.flags)
            flags.append('history_fallback')
    if any('yesterday' in r.field or '24h' in r.field for r in refs.values()) and 'history_fallback' in flags:
        flags.append('older_history_used')
    book = (values['buy'], values['sell'])
    if (values['buy'] and raw['sell'] and not values['sell'] and refs['sell'].support >= 2
            and ratio(values['buy'], refs['sell'].price) > PAIR_RATIO):
        book = (values['buy'], refs['sell'].price)
    return Decision(decision.price, decision.field, tuple(dict.fromkeys((*flags, *decision.flags))), book)
