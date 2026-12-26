"""CN bid-only risk, provider compatibility and changes of native quote currency."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D
import json
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import pytest

from tests.test_cn_market_calibration import market, quote, providers, poe1, poe2
from price_sources.poecurrency_books import Book, book_messages, fetch_books
from price_sources.poecurrency_pricing import select_price


def recent(name="Target", buy=3000, sell=0, unit="e", **extra):
    stamp = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(minutes=10)
    return quote(name, buy, sell, unit, latest_datetime=stamp.isoformat(),
                 prev_buy1_datetime=(stamp - timedelta(hours=1)).isoformat(), **extra)


def card(item, bids=None, asks=None):
    bids = bids or [item["latest_buy1"], 1871, 300, 171, 171]
    asks = asks or [item["latest_sell1"], 0, 0, 0, 0]
    row = dict(item_name=item["item_name"], category_label="组合", currency_unit=item["currency_unit"],
               datetime=item["latest_datetime"])
    for side, values in (("buy", bids), ("sell", asks)):
        row.update({f"{side}{i}": v for i, v in enumerate(values, start=1)})
    return dict(name=item["item_name"], eng_name=item["engname"], category_label="组合",
                currency_unit=item["currency_unit"], history_rows=[row],
                **{f"latest_{k}": v for k, v in row.items() if k.startswith(("buy", "sell", "datetime"))})


def evidence(item, cards, version=2):
    client = Mock()
    client.get_json.return_value = {"items": cards}
    data = [dict(category_label="组合", items=[item])]
    result = fetch_books(client, data, version=version,
                         summary_url=f"https://poecurrency.top/api/summary?version={version}", current=True)
    assert client.get_json.call_count == 1
    call = client.get_json.call_args
    assert call.kwargs["retry"] is False and call.kwargs["deadline"] > 0
    query = parse_qs(urlsplit(call.args[0]).query)
    assert query == dict(version=[str(version)], limit=["1"], page=["1"], item_names=[item["item_name"]])
    return result


@pytest.mark.parametrize("flag", [True, "true", "True", "yes", 1, "1"])
def test_declared_bid_only_excludes_residual_ask_even_when_it_has_history(flag):
    item = quote("Target", 25, 100, only_buy=flag, buy_avg_12h=24, sell_avg_12h=100)
    decision = select_price(item)
    assert decision.price == 25 and decision.book == (25, 0)
    assert "only_buy" in decision.flags
    payload, refs = market((item, [25, 25]))
    prices, quality = poe2.collect_poecurrency_observations_with_quality(payload, references=refs)
    row = prices["cn:target"]
    assert row.price_exalted == 25 and "only_buy" in row.source_pair
    assert quality["only_buy_items"] == 1 and quality["missing_sell1_items"] == 0
    assert quality["only_buy_quotes"][0]["source"] == "summary"
    assert quality["market_calibration"]["anchor_items"] == 12
    assert "只有买盘" in book_messages(quality)[0]
    assert "Target" in book_messages(quality)[0]
    json.dumps(quality)


@pytest.mark.parametrize("flag", [False, "false", "0", "no", 0, None, "unknown", [], {}])
def test_no_accidental_truthiness_or_repricing(flag):
    item = quote("Target", 10, 40, only_buy=flag)
    assert select_price(item).price == 20
    assert "only_buy" not in select_price(item).flags


def test_missing_ask_is_not_verified_without_five_levels_and_false_suppresses_inference():
    payload, refs = market((quote("A", 90), [90]), (quote("B", 90, only_buy=False), [90]),
                           (quote("C", 90, onlyBuy=True), [90]))
    prices, quality = poe2.collect_poecurrency_observations_with_quality(payload, references=refs)
    assert quality["only_buy_items"] == quality["missing_sell1_items"] == 1
    assert prices["cn:c"].source_metadata["only_buy"] is True
    assert "only_buy" not in prices["cn:a"].quality_flags
    assert "only_buy" not in prices["cn:b"].quality_flags


def test_bid_only_messages_list_the_batch_and_keep_a_pointer_for_larger_feeds():
    warnings = book_messages({"only_buy_quotes": [{"name": f"Item{i}"} for i in range(55)]})
    assert len(warnings) == 6 and "55 件" in warnings[0] and "可能存在控盘风险" in warnings[0]
    assert "Item49" in warnings[-2] and "only_buy_quotes" in warnings[-1]


def test_bid_only_signal_does_not_resurrect_a_nonexistent_quote_or_bypass_rate_guard():
    payload, refs = market((quote("Invalid", 0, 2000, e=2000, only_buy=True), [100, 100]),
                           (quote("Divine Orb", 3000, 300, only_buy=True), [3000, 3000]))
    prices, quality = poe2.collect_poecurrency_observations_with_quality(payload, references=refs)
    assert "cn:invalid" not in prices and "divine" not in prices
    assert quality["quarantined_unpriced"][0]["name"] == "Invalid"


def test_matching_five_levels_refine_an_outlier_with_two_distinct_corroborating_bids_only():
    item = recent(buy_avg=3000, prev_buy1=3000)
    source = card(item, [3000, 1871, 125, 115, 115])
    books, status = evidence(item, [source])
    assert status == "ok" and books["Target"].only_buy
    payload, refs = market((item, [100, 105]))
    original = deepcopy((payload, books))
    prices, quality = poe2.collect_poecurrency_observations_with_quality(payload, references=refs, books=books)
    assert original == (payload, books)
    assert quality["only_buy_quotes"][0]["source"] == "book"
    adjusted = prices["cn:target"]
    assert adjusted.price_exalted == 125
    assert adjusted.source_metadata["market_adjustment"]["reason"] == "only_buy_depth"
    assert "only_buy" in adjusted.quality_flags and "market_adjusted_down" in adjusted.quality_flags
    repeated = card(item, [3000, 1871, 115, 115, 0])
    bids, _ = evidence(item, [repeated])
    row = poe2.collect_poecurrency_observations_with_quality(payload, references=refs, books=bids)[0]["cn:target"]
    assert 125 < row.price_exalted < 3000
    assert row.source_metadata["market_adjustment"]["reason"] == "one_sided"
    for sources in (providers(100), providers(100, 3000), {}):
        refs["target"]["e"] = sources
        prices, _ = poe2.collect_poecurrency_observations_with_quality(payload, references=refs, books=books)
        assert prices["cn:target"].price_exalted == 3000


def test_tight_buy_cluster_protects_local_price_without_counting_copies_or_inverted_bids():
    item = recent(buy=50)
    payload, refs = market((item, [100, 100]))

    def price(bids):
        books, _ = evidence(item, [card(item, bids)])
        return poe2.collect_poecurrency_observations_with_quality(
            payload, references=refs, books=books,
        )[0]["cn:target"].price_exalted

    single = price([50, 0, 0, 0, 0])
    assert single > 50
    assert price([50, 49, 48, 47, 47]) == 50
    assert price([50, 49, 49, 49, 49]) == single
    assert price([50, 49, 99, 48, 47]) == single


def test_bounded_batch_also_checks_potentially_undervalued_items_when_both_sources_agree():
    client = Mock()
    client.get_json.return_value = {"items": []}
    items = [recent(name=f"Item{i}", buy=i + 1) for i in range(100)]
    refs = {"item0": {"e": providers(300, 310)}, "item1": {"e": providers(1, 500)},
            "item2": {"e": providers(300)}}
    fetch_books(client, [dict(category_label="组合", items=items)], version=2, current=True,
                summary_url=poe2.DEFAULT_POECURRENCY_SUMMARY_API,
                references=refs, key_for=poe2.cn_reference_key)
    selected = parse_qs(urlsplit(client.get_json.call_args.args[0]).query)["item_names"][0].split(",")
    assert len(selected) == 50 and selected[0] == "Item0"
    assert "Item1" not in selected and "Item2" not in selected


@pytest.mark.parametrize("case", ["name", "category", "english", "price", "level", "invalid", "timestamp",
                                  "unit", "duplicate", "different_history", "incomplete"])
def test_mismatched_or_ambiguous_cards_cannot_supply_risk_or_price_evidence(case):
    item = recent()
    source = card(item)
    if case == "name":
        source["name"] = "Other"
    if case == "category":
        source["category_label"] = "Other"
    if case == "english":
        source["eng_name"] = "Other"
    if case == "price":
        source["latest_buy1"] = source["history_rows"][0]["buy1"] = 1000
    if case == "level":
        source.pop("latest_sell5")
    if case == "invalid":
        source["latest_sell5"] = source["history_rows"][0]["sell5"] = "NaN"
    if case == "timestamp":
        source["latest_datetime"] = source["history_rows"][0]["datetime"] = item["prev_buy1_datetime"]
    if case == "unit":
        source["currency_unit"] = "d"
    if case == "different_history":
        source["history_rows"][0]["buy1"] = 1
    if case == "incomplete":
        source["history_rows"] = "unavailable"
    books, status = evidence(item, [source] * (2 if case == "duplicate" else 1))
    assert not books and status == "partial"


def test_fifth_sell_is_real_and_later_records_are_ignored():
    item = recent()
    source = card(item, asks=[0, 0, 0, 0, 500])
    source["latest_datetime"] = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    source["latest_buy1"] = 2000
    books, _ = evidence(item, [source])
    assert not books["Target"].only_buy and books["Target"].bids[0] == 3000


def test_partial_upstream_failure_is_bounded_and_history_or_custom_sources_do_not_trigger_it():
    client = Mock()
    client.get_json.side_effect = TimeoutError()
    url = poe2.DEFAULT_POECURRENCY_SUMMARY_API
    items = [recent(name=f"Item{i}", buy=i + 1) for i in range(110)]
    payload = [dict(category_label="组合", items=items)]
    for endpoint, current in [(url, False), (url + "&season=old", True),
                              ("https://example.invalid", True), (url.replace("summary?", "summary_validate?"), True)]:
        assert fetch_books(client, payload, version=2, current=current, summary_url=endpoint) == ({}, "skipped")
    client.get_json.assert_not_called()
    assert fetch_books(client, payload, version=2, current=True, summary_url=url) == ({}, "unavailable")
    assert client.get_json.call_count == 1
    selected = parse_qs(urlsplit(client.get_json.call_args.args[0]).query)["item_names"][0].split(",")
    assert len(selected) == 50 and selected[0] == "Item109" and "Item0" not in selected


@pytest.mark.parametrize("base,rate", [("e", 660), ("c", 340)])
def test_verified_unit_transition_never_prices_an_old_base_quote_as_divines(base, rate):
    item = recent(buy=1, unit="d", prev_buy1=rate, buy_avg_12h=rate, buy_avg_24h=rate * 1.1)
    source = card(item, [1, 0, 0, 0, 0])
    source["history_rows"].insert(0, dict(item_name="Target", category_label="组合", buy1=rate,
                                          currency_unit=base, datetime=item["prev_buy1_datetime"]))
    books, status = evidence(item, [source], version=2 if base == "e" else 1)
    assert status == "ok" and books["Target"].mixed_units
    payload, refs = market((item, [1, 1]), unit=base)
    payload[0]["items"].append(quote("Divine Orb", rate, rate, unit=base))
    original = deepcopy(payload)
    if base == "e":
        prices, quality = poe2.collect_poecurrency_observations_with_quality(payload, references=refs, books=books)
        assert prices["cn:target"].price_exalted == rate
    else:
        prices, actual_rate, quality = poe1.collect_poecurrency_prices(payload, D(999), references=refs, books=books)
        assert prices["cn:target"].price_chaos == actual_rate == rate
    assert "quote_unit_changed" in prices["cn:target"].source_pair
    assert quality["quote_unit_changes"] == ["Target"] and quality["only_buy_items"] == 1
    assert original == payload


def test_same_d_history_overrules_a_spurious_change_of_scale_and_clean_e_is_not_forced_to_d():
    item = recent(buy=1, unit="d", prev_buy1=660, buy_avg_12h=650, buy_avg_24h=680)
    payload, refs = market((item, [1, 1]), (quote("Other", 660, only_buy=True), [660, 660]))
    payload[0]["items"].append(quote("Divine Orb", 660))
    book = Book(True, (D(1), D(0), D(0), D(0), D(0)), False, "d")
    prices, quality = poe2.collect_poecurrency_observations_with_quality(payload, references=refs, books={"Target": book})
    assert prices["cn:target"].price_exalted == 660 * 660
    assert prices["cn:other"].price_exalted == 660
    assert not quality["quote_unit_changes"]


def test_same_native_value_survives_a_unit_switch_without_an_exchange_rate():
    item = quote("Target", 2, unit="d", only_buy=True, prev_buy1=1200, prev_currency_unit="e",
                 buy_avg_12h=1190, buy_avg_24h=1230)
    payload, refs = market((item, [2, 2]))
    prices, _ = poe2.collect_poecurrency_observations_with_quality(payload, references=refs)
    row = prices["cn:target"]
    assert row.price_exalted == 0 and row.native_price == 2
    assert "quote_unit_changed" in row.quality_flags


@pytest.mark.parametrize("previous,refs,changed", [
    (660, [1, 1], True), (660, [650, 680], False),
    (1, [], True), (1, [650, 680], False),
])
def test_only_a_corroborated_new_scale_can_discard_old_means(previous, refs, changed):
    item = recent(buy=1, unit="d", prev_buy1=previous, buy_avg_12h=650, buy_avg_24h=680,
                  only_buy=True)
    payload, sources = market((item, refs))
    payload[0]["items"].append(quote("Divine Orb", 660))
    prices, quality = poe2.collect_poecurrency_observations_with_quality(payload, references=sources)
    assert bool(quality["quote_unit_changes"]) == changed
    if changed:
        assert prices["cn:target"].price_exalted == 660
    else:
        assert prices["cn:target"].price_exalted >= 650 * 660


@pytest.mark.parametrize("sources", [[], [1], [660], [1, 660]])
@pytest.mark.parametrize("means", [{}, {"buy_avg": 650, "buy_avg_24h": 680}])
def test_unresolved_first_tick_does_not_copy_a_hundredfold_fallback_or_derived_price(sources, means):
    item = recent(buy=1, unit="d", prev_buy1=660, e=660, **means)
    payload, refs = market((item, sources))
    payload[0]["items"].append(quote("Divine Orb", 660))
    prices, quality = poe2.collect_poecurrency_observations_with_quality(payload, references=refs)
    assert "cn:target" not in prices and quality["quote_unit_uncertain"] == ["Target"]
    assert quality["quarantined_unpriced"][0]["name"] == "Target"
    assert "暂不标价" in book_messages(quality)[0]
    item.update(prev_buy1=1, prev_currency_unit="d")
    prices, quality = poe2.collect_poecurrency_observations_with_quality(payload, references=refs)
    assert prices["cn:target"].price_exalted == 660 and not quality["quote_unit_uncertain"]


def test_unconfirmed_poe1_switch_is_quarantined_until_both_sides_support_the_new_unit():
    item = recent(buy=2, unit="d", prev_buy1=700, buy_avg=720, only_buy=True)
    payload, refs = market((item, []), unit="c")
    payload[0]["items"].append(quote("Divine Orb", 350, 350, "c"))
    prices, _, quality = poe1.collect_poecurrency_prices(payload, D(999), references=refs)
    assert "cn:target" not in prices and quality["quote_unit_uncertain"] == ["Target"]
    assert quality["pricing_reasons"]["quote_unit_uncertain"] == 1
    item.update(only_buy=False, latest_sell1=2)
    prices, _, quality = poe1.collect_poecurrency_prices(payload, D(999), references=refs)
    assert prices["cn:target"].price_chaos == 700 and quality["quote_unit_changes"] == ["Target"]


def test_summary_without_bid_only_field_can_use_confirmed_current_prices_after_switch():
    item = recent(buy=1, unit="d", prev_buy1=660, buy_avg_12h=650, buy_avg_24h=680, e=800)
    payload, refs = market((item, [1, 1]))
    payload[0]["items"].append(quote("Divine Orb", 660))
    prices, quality = poe2.collect_poecurrency_observations_with_quality(payload, references=refs)
    assert prices["cn:target"].price_exalted == 660
    assert quality["quote_unit_changes"] == ["Target"]
    assert quality["only_buy_items"] == 0
    assert "explicit_price_rejected" in prices["cn:target"].quality_flags


@pytest.mark.parametrize("base,rate", [("e", 660), ("c", 340)])
def test_reverse_transition_restores_the_base_price_and_ignores_cross_unit_averages(base, rate):
    item = recent(buy=rate, unit=base, prev_buy1=1, prev_currency_unit="d",
                  buy_avg_12h=1, buy_avg_24h=1, only_buy=True, e=rate * 1.1)
    payload, refs = market((item, [rate, rate]), unit=base)
    payload[0]["items"].append(quote("Divine Orb", rate, rate, base))
    if base == "e":
        prices, quality = poe2.collect_poecurrency_observations_with_quality(payload, references=refs)
        assert prices["cn:target"].price_exalted == rate
    else:
        prices, _, quality = poe1.collect_poecurrency_prices(payload, D(999), references=refs)
        assert prices["cn:target"].price_chaos == rate
    assert quality["quote_unit_changes"] == ["Target"]


def test_no_bid_means_no_price_from_old_asks_or_international_fallback():
    for base in ["e", "c"]:
        item = quote("Target", 0, 800, base, only_buy=True, sell_avg=800, sell_avg_24h=790, e=800)
        payload, refs = market((item, [800, 800]), unit=base)
        payload[0]["items"].append(quote("Divine Orb", 200, 200, base))
        if base == "e":
            prices, quality = poe2.collect_poecurrency_observations_with_quality(payload, references=refs)
        else:
            prices, _, quality = poe1.collect_poecurrency_prices(payload, D(0), references=refs)
            index = poe1.BaseItemIndex([poe1.BaseItemPair("a", "Target", "名称"),
                                        poe1.BaseItemPair("b", "Other", "名称")], localized=True)
            assert poe1.quarantined_base_paths(index, quality["quarantined_unpriced"]) == {"a"}
        assert "cn:target" not in prices and quality["quarantined_unpriced"][0]["name"] == "Target"
