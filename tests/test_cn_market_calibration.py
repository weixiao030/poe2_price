"""Same-snapshot CN price calibration, including both builders and the CSV output."""
from copy import deepcopy
import csv
from decimal import Decimal as D
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "物价补丁" / "tools"))
import build_poe1_price_patch as poe1
import build_poe2scout_price_patch as poe2
from price_sources.poecurrency_pricing import select_price


def quote(name, buy, sell=0, unit="e", **extra):
    return dict(item_name=name, engname=name, currency_unit=unit, latest_buy1=buy,
                latest_sell1=sell, **extra)


def providers(*values):
    return dict(zip(("poe-ninja", "poe2scout"), (D(str(v)) for v in values)))


def market(*targets, factor=1, unit="e", count=12):
    """Each target is an item plus its international prices in its own unit."""
    items, refs = [], {}
    for i in range(count):
        price = (i + 2) * 10
        items.append(quote(f"Peer{i}", price * factor, price * factor, unit))
        refs[f"peer{i}"] = {unit: providers(price, price)}
    for item, values in targets:
        items.append(item)
        refs[poe2.cn_reference_key(item["engname"])] = {item["currency_unit"]: providers(*values)}
    return [dict(category_label="组合", items=items)], refs


def collect(payload, refs):
    return poe2.collect_poecurrency_observations_with_quality(payload, references=refs)


@pytest.mark.parametrize("buy,sell,expected", [
    (1, 100, 100), (100, 1, 1), ("0.1", 100, 100), (100, "0.1", D("0.1")),
])
def test_wide_book_prefers_the_domestic_side_corroborated_by_both_sources(buy, sell, expected):
    item = quote("Target", buy, sell, buy_avg=buy, sell_avg=sell, prev_buy1=buy)
    payload, refs = market((item, [sell, sell]))
    before = deepcopy((payload, refs))
    best, quality = collect(payload, refs)
    assert (payload, refs) == before
    row = best["cn:target"]
    assert row.price_exalted == expected
    assert row.source_metadata["market_adjustment"]["reason"] == "confirmed_sell"
    direction = "up" if D(buy) < D(sell) else "down"
    assert f"market_adjusted_{direction}" in row.quality_flags
    assert quality["pricing_reasons"][f"market_adjusted_{direction}"] == 1
    assert quality["market_calibration"]["anchor_items"] == 12
    assert quality["price_flagged_items"] == 1
    json.dumps(quality)


@pytest.mark.parametrize("buy,sell", [(310, 40), (32, 250)])
def test_competing_histories_protect_a_regional_premium_or_discount_near_the_boundary(buy, sell):
    # Make the contested bid just outside the band, and the ask near its far edge.
    target = quote("Target", buy, sell, buy_avg_12h=buy, buy_avg_24h=buy + 1,
                   prev_buy1=buy - 1, sell_avg_12h=sell)
    payload, refs = market((target, [100, 100]))
    for i, peer in enumerate(payload[0]["items"][:-1]):
        price = peer["latest_buy1"] * (1.35 if i % 2 else 1 / 1.35)
        peer.update(latest_buy1=price, latest_sell1=price)
    row = collect(payload, refs)[0]["cn:target"]
    detail = row.source_metadata["market_adjustment"]
    assert detail["reason"] == "towards_sell"
    edge = D(detail["expected_high" if buy > sell else "expected_low"])
    assert min(edge, sell) < row.price_exalted < max(edge, sell)
    assert abs(row.price_exalted - edge) < abs(row.price_exalted - sell)
    assert min(buy, sell) < row.price_exalted < max(buy, sell)


def test_extreme_single_sides_move_inside_the_dynamic_band_but_do_not_cross_the_center():
    targets = [(quote("Low", 1, e=1), [100, 105]), (quote("High", 10000), [100, 105])]
    results = []
    for factor in (1, 4):
        payload, refs = market(*targets, factor=factor)
        best, quality = collect(payload, refs)
        low, high = best["cn:low"], best["cn:high"]
        assert 1 < low.price_exalted < 100 * factor < high.price_exalted < 10000
        assert "explicit_price_rejected" in low.quality_flags
        lower = D(low.source_metadata["market_adjustment"]["expected_low"])
        upper = D(high.source_metadata["market_adjustment"]["expected_high"])
        assert lower <= low.price_exalted and high.price_exalted <= upper
        assert quality["market_calibration"] == dict(
            anchor_items=12, reviewed_items=2, raised_items=1, lowered_items=1,
        )
        results.append((low.price_exalted, high.price_exalted, lower, upper))
    # All prices are far outside both ranges. A change in the CN premium
    # scales the inferred bands and both tail estimates.
    for original, moved in zip(*results):
        assert float(moved / original) == pytest.approx(4)


def test_distinct_local_history_makes_adjustments_more_conservative_without_counting_aliases():
    target = quote("Target", 10, buy_avg_12h=10)
    payload, refs = market((target, [100, 100]))
    first = collect(payload, refs)[0]["cn:target"].price_exalted
    target.update(buy_avg=10, prev_buy1=10, buy_avg_24h=10, buy_avg_yesterday=10)
    assert collect(payload, refs)[0]["cn:target"].price_exalted == first
    target.update(prev_buy1=9, buy_avg_24h=11)
    assert 10 < collect(payload, refs)[0]["cn:target"].price_exalted < first


def test_single_listing_response_is_symmetric_and_limited_even_for_extreme_quotes():
    payload, refs = market(
        (quote("Low", 1), [100, 100]), (quote("High", 10000), [100, 100]),
        (quote("Sell", 0, 10000), [100, 100]), (quote("Higher", 1000000), [100, 100]),
    )
    best, _ = collect(payload, refs)
    low, high = best["cn:low"], best["cn:high"]
    assert float(low.price_exalted * high.price_exalted) == pytest.approx(100**2)
    assert best["cn:sell"].price_exalted == best["cn:higher"].price_exalted == high.price_exalted
    # At the threshold a tiny change in the listing must not cause a big repricing.
    upper = D(high.source_metadata["market_adjustment"]["expected_high"])
    payload[0]["items"][-1]["latest_buy1"] = upper * D("1.001")
    near = collect(payload, refs)[0]["cn:higher"].price_exalted
    assert upper * D("0.999") <= near <= upper


def test_wider_regional_dispersion_expands_the_accepted_interval():
    payload, refs = market((quote("Target", 10), [100, 100]))
    assert collect(payload, refs)[0]["cn:target"].price_exalted > 10
    for i, item in enumerate(payload[0]["items"][:-1]):
        price = item["latest_buy1"] * (4 if i % 2 else 0.25)
        item.update(latest_buy1=price, latest_sell1=price)
    assert collect(payload, refs)[0]["cn:target"].price_exalted == 10


def test_stale_or_repeated_records_cannot_create_a_market_sample():
    payload, refs = market((quote("Target", 10), [100, 100]))
    for item in payload[0]["items"][:6]:
        item["latest_datetime"] = "2000-01-01 00:00:00"
    payload[0]["items"].extend(deepcopy(payload[0]["items"][6:10]))
    best, quality = collect(payload, refs)
    assert quality["market_calibration"]["anchor_items"] == 2
    assert best["cn:target"].price_exalted == 10


def test_robust_fit_shrinks_sparse_categories_and_ignores_an_extreme_peer():
    items_a, refs = market((quote("First", 1), [100, 100]), count=24)
    items_b, b_refs = market((quote("Second", 1), [100, 100]), factor=4)
    items_b[0]["category_label"] = "另一分类"
    for i, item in enumerate(items_b[0]["items"][:-1]):
        item["item_name"] = item["engname"] = f"Other{i}"
        refs[f"other{i}"] = b_refs[f"peer{i}"]
    refs["second"] = b_refs["second"]
    payload = items_a + items_b
    best, _ = collect(payload, refs)
    first, second = best["cn:first"].price_exalted, best["cn:second"].price_exalted
    assert first < second < first * 4
    items_a[0]["items"][0].update(latest_buy1=10**9, latest_sell1=10**9)
    for group in payload:
        group["items"].reverse()
    other, _ = collect(payload[::-1], refs)
    assert [other[k].price_exalted for k in ("cn:first", "cn:second")] == [first, second]


@pytest.mark.parametrize("case", ["few", "single", "conflict", "bad", "stale", "timestamp",
                                  "missing_unit", "duplicate", "alias", "opposite", "anomaly"])
def test_ambiguous_or_insufficient_evidence_keeps_the_domestic_price(case):
    item = quote("Target", 2)
    values = {"single": [500], "conflict": [500, 5], "bad": [500, "NaN"]}.get(case, [500, 510])
    payload, refs = market((item, values), count=3 if case == "few" else 12)
    if case == "stale":
        item["latest_datetime"] = "2000-01-01 00:00:00"
    if case == "timestamp":
        item["latest_datetime"] = "invalid"
    if case == "missing_unit":
        item.pop("currency_unit")
    if case == "duplicate":
        payload[0]["items"].append(dict(item, item_name="重复翻译"))
    if case == "alias":
        payload[0]["items"].append(dict(item, engname="Alias", latest_buy1="0.1"))
    if case == "opposite":
        item["sell_avg_12h"] = "2.1"
    if case == "anomaly":
        item["anomaly_count"] = 3
    best, quality = collect(payload, refs)
    assert best["cn:target"].price_exalted == 2
    assert not quality["market_calibration"]["raised_items"]


def test_strong_domestic_pairs_low_prices_and_exchange_rates_remain_protected():
    payload, refs = market(
        (quote("LocalHigh", 800, 800), [1, 1]), (quote("LocalLow", 1, 1), [800, 800]),
        (quote("Hidden", "0.1"), [800, 800]), (quote("Divine Orb", 300), [1, 1]),
        (quote("Chaos Orb", 20), [1000, 1000]), (quote("Exalted Orb", 1), [1000, 1000]),
        (quote("Bad", 700, 710, buy_avg=2, sell_avg=2), [700, 710]),
    )
    best, quality = collect(payload, refs)
    assert [best[k].price_exalted for k in ("cn:localhigh", "cn:locallow", "cn:hidden", "divine",
                                           "cn:chaosorb", "exalted", "cn:bad")] == [
        800, 1, D("0.1"), 300, 20, 1, 2,
    ]
    assert quality["market_calibration"]["reviewed_items"] == 0


def test_one_provider_only_moves_an_uncertain_price_inside_local_bounds():
    payload, refs = market((quote("Wide", 900, 30), [1]), (quote("Lone", 900), [1]))
    best, _ = collect(payload, refs)
    assert best["cn:wide"].price_exalted == 30
    assert best["cn:lone"].price_exalted == 900
    refs["wide"]["e"]["poe2scout"] = D(900)
    assert collect(payload, refs)[0]["cn:wide"].price_exalted == 900


def test_native_d_market_uses_each_source_rate_and_requires_same_unit_samples():
    item = quote("Target", 1, unit="d")
    payload, refs = market((item, [100, 100]))
    assert collect(payload, refs)[0]["cn:target"].native_price == 1
    payload, refs = market((item, [100, 100]), unit="d")
    refs["target"] = poe2.index_references([
        ("target", "poe-ninja", D(20000), D(200)),
        ("target", "poe2scout", D(80000), D(800)),
    ], "e")["target"]
    native = collect(payload, refs)[0]["cn:target"]
    assert 1 < native.native_price < 100 and native.price_exalted == 0
    payload[0]["items"].append(quote("神圣石", 321))
    converted = collect(payload, refs)[0]["cn:target"]
    assert converted.price_exalted == native.native_price * 321


def test_unreliable_overseas_quote_or_exchange_rate_does_not_supply_a_vote():
    source = "poe-ninja"
    rows = {key: poe2.PriceObservation(key, key, "Currency", D(50), D(1), source)
            for key in ("target", "invalid", "divine")}
    for key in ("divine", "invalid"):
        rows[key].quality_flags = ("stale",)
    result = poe2.PriceSourceResult(source, raw={"league": "Test"}, prices=rows, status="ok")
    refs = poe2.international_ocr_references([result], league="Test")
    assert refs == {"target": {"e": {source: D(50)}, "d": {}}}


def test_derived_exalted_value_cannot_resurrect_a_conflicting_domestic_divine_rate():
    payload, refs = market((quote("Divine Orb", 9999, 300, e=9999), [300, 300]),
                           (quote("Native", 2, unit="d"), [80, 80]))
    best, quality = collect(payload, refs)
    assert not quality["divine_rate_available"] and "divine" not in best
    assert best["cn:native"].native_price == 2
    assert not best["cn:native"].price_exalted


def test_recovered_tight_book_beats_legacy_wide_bid_only_with_confirmation():
    item = quote("Item", 54, 52, buy_avg_12h=338, buy_avg_24h=297, prev_buy1=345,
                 sell_avg_12h=54, sell_avg_24h=60, error=True)
    for refs in [(), (D(53),), (D(53), D(400))]:
        assert select_price(item, references=refs).price == 338
    current = select_price(item, references=(D(53), D(40)))
    assert current.price == D(54 * 52).sqrt()
    assert "book_convergence_confirmed" in current.flags


@pytest.mark.parametrize("buy,sell,previous,old_bid", [(300, 210, 600, 1585), (150, 180, 140, 4)])
def test_local_convergence_requires_an_adjacent_bid_and_an_independently_supported_ask(
        buy, sell, previous, old_bid):
    item = quote("Item", buy, sell, unit="c", prev_buy1=previous,
                 latest_datetime="2026-08-02 12:00:00", prev_buy1_datetime="2026-08-02 11:00:00",
                 buy_avg_12h=old_bid, buy_avg_24h=old_bid, sell_avg_12h=sell, sell_avg_24h=sell)
    result = select_price(item)
    assert result.price == D(buy * sell).sqrt()
    assert "local_convergence_confirmed" in result.flags
    for changes in [dict(error=True), dict(prev_buy1_datetime="2026-08-01 06:00:00"),
                    dict(prev_buy1_datetime=item["latest_datetime"]), dict(prev_buy1=old_bid)]:
        assert select_price(dict(item, **changes)).price == old_bid


@pytest.mark.parametrize("buy,sell", [("2.4", 240), (240, "2.4")])
def test_decimal_shift_does_not_destroy_a_confirmed_high_quote(buy, sell):
    item = quote("Item", buy, sell, unit="d", buy_avg_12h=buy, buy_avg_24h=buy,
                 sell_avg_12h=sell, sell_avg_24h=sell)
    result = select_price(item, references=(D(235), D(245)))
    assert result.price == 240 and "high_scale_confirmed" in result.flags
    assert select_price(item, references=(D("2.3"), D("2.5"))).price == D("2.4")


def test_poe1_matches_the_selected_league_only_and_excludes_ambiguous_and_unique_names():
    payload, _ = market((quote("Target", 900, 1, unit="c"), [1]), unit="c")
    prices = {
        i["engname"]: poe1.Poe1Price(i["engname"], i["engname"], "", "Currency",
                                     D(1 if i["engname"] == "Target" else i["latest_buy1"]),
                                     D(100), "test")
        for i in payload[0]["items"]
    }
    payload[0]["items"].append(quote("Divine Orb", 321, unit="c"))
    sources = {"poe-ninja": (dict(league="Current", status="ok"), prices, D(200))}
    assert not poe1.international_ocr_references(sources, "Old")
    for state in ("stale", "failed", "incompatible", "empty", "skipped"):
        sources["poe-ninja"][0]["health_state"] = state
        assert not poe1.international_ocr_references(sources, "Current")
    sources["poe-ninja"][0]["health_state"] = "healthy"
    refs = poe1.international_ocr_references(sources, "Current")
    best, rate, quality = poe1.collect_poecurrency_prices(payload, D(999), references=refs)
    assert rate == 321 and 1 <= best["cn:target"].price_chaos < 900
    assert quality["market_calibration"]["lowered_items"] == 1
    assert "market_adjusted_down" in best["cn:target"].source_pair
    prices["dup"] = prices["Target"]
    assert not poe1.international_ocr_references(sources, "Current")["target"]["c"]
    prices["Target"].is_unique = True
    assert "target" not in poe1.international_ocr_references(sources, "Current")


def test_poe1_keeps_high_d_scale_confirmed_by_two_sources_in_domestic_chaos():
    item = quote("Target", "2.4", 240, unit="d", buy_avg_12h=2.4, buy_avg_24h=2.4,
                 sell_avg_12h=240, sell_avg_24h=240)
    payload, refs = market((item, [235, 245]), unit="c")
    payload[0]["items"].append(quote("Divine Orb", 321, unit="c"))
    best, rate, quality = poe1.collect_poecurrency_prices(payload, D(999), references=refs)
    assert best["cn:target"].price_chaos == 240 * rate == 240 * 321
    assert quality["pricing_reasons"]["high_scale_confirmed"] == 1


def test_poe2_builder_exports_the_adjusted_price_and_keeps_the_audit_trail(tmp_path, monkeypatch):
    payload, refs = market((quote("High", 1, 95, buy_avg=1, sell_avg=95), [100, 100]),
                           (quote("Low", 500, "0.2", buy_avg=500, sell_avg="0.2"), ["0.2", "0.2"]))
    items = payload[0]["items"]
    items.append(quote("Divine Orb", 300))

    def fetch(source, *args, **kwargs):
        prices = {k: poe2.PriceObservation(k, k, "Currency", v["e"][source], D(1), source)
                  for k, v in refs.items()}
        prices["divine"] = poe2.PriceObservation("divine", "Divine Orb", "currency", D(500), D(1), source)
        return poe2.PriceSourceResult(source, raw={"league": "Current"}, status="ok", prices=prices)

    monkeypatch.setattr(poe2, "try_fetch_price_source", fetch)
    monkeypatch.setattr(poe2, "fetch_poecurrency_summary", lambda *_: payload)
    monkeypatch.setattr(poe2, "load_base_item_pairs", lambda *_: [
        poe2.BaseItemPair(f"Metadata/Items/{i}", row["engname"], row["item_name"])
        for i, row in enumerate(items)
    ])
    en = tmp_path / "en.dat"
    en.touch()
    assert poe2.main([
        "--price-source", "poecurrency-cn", "--resolved-leagues", "--poe-ninja-league", "Current",
        "--cn-reference-source", "poe2scout", "--fallback-price-sources", "poe-ninja",
        "--patch-scope", "currency", "--no-uniques", "--no-tablet-prices", "--no-tablet-affixes",
        "--no-build-patch", "--compact-log", "--en-baseitems", str(en), "--out-dir", str(tmp_path),
    ]) == 0
    report = json.loads((tmp_path / "cn_international_price_comparisons.json").read_text("utf8"))
    assert {a["name"] for a in report["market_adjustments"]} == {"High", "Low"}
    with (tmp_path / "matched_prices_detail.csv").open(encoding="utf-8-sig", newline="") as output:
        rows = {row["name"]: row for row in csv.DictReader(output)}
    assert D(rows["High"]["price_exalted"]) == 95
    assert "market_adjusted_up" in rows["High"]["source_pair"]
    assert "Low" not in rows
