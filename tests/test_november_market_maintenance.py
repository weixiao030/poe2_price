import csv
import sys
from decimal import Decimal
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1] / "物价补丁" / "tools"
sys.path.insert(0, str(TOOLS))
import build_poe1_price_patch as poe1
import build_poe2scout_price_patch as poe2
from price_sources.models import BaseItemPair


def test_threads_below_one_chaos_are_not_discarded():
    assert "Thread" in poe1.POE_NINJA_EXCHANGE_TYPES
    source = poe1.Poe1Price("ritual-thread", "Ritual Thread", "", "Fragments", Decimal("0.32"),
                            Decimal("100"), "poe.ninja/Thread/Ritual Thread")
    prices = {source.api_id: source}
    poe1.apply_display_prices(prices, Decimal("130"))
    rows, missing = poe1.match_base_items(prices, [BaseItemPair("Metadata/Test", "Ritual Thread", "祭祀丝线")], False)
    assert not missing and rows[0]["price"] == "<1C"


def test_viscera_same_name_variants_never_enter_ordinary_price_matcher():
    assert "Viscera" not in (*poe1.POE_NINJA_BASE_ITEM_TYPES, *poe1.POE_NINJA_UNIQUE_TYPES)
    assert "Viscera" in poe1.POE_NINJA_VARIANT_TYPES
    rows = poe1.variant_quote_rows({"lines": [
        {"detailsId": "item-a", "name": "Item", "variant": "modifier A", "chaosValue": 123},
        {"detailsId": "item-b", "name": "Item", "variant": "modifier B", "chaosValue": 5},
        {"detailsId": "item-c", "name": "Item", "variant": "modifier C", "chaosValue": 0},
    ]}, "Viscera", "Covens")
    assert [(r["item_id"], r["price_chaos"], r["status"]) for r in rows] == [
        ("item-a", "123", "quoted"), ("item-b", "5", "quoted"), ("item-c", "", "unpriced")]
    assert {r["league"] for r in rows} == {"Covens"}


def test_reverse_coverage_tracks_each_local_id_and_disabled_scope(tmp_path):
    pairs = [BaseItemPair("A", "One", "同名"), BaseItemPair("B", "Two", "同名")]
    quotes = [{"metadata_path": "A", "price": "4C", "source_pair": "source"}]
    summary = poe2.write_local_price_coverage(tmp_path, pairs, quotes, True)
    assert (summary["local_base_ids"], summary["quoted"], summary["no_safe_base_quote"]) == (2, 1, 1)
    def read():
        with (tmp_path / summary["report"]).open(encoding="utf-8-sig", newline="") as fh:
            return list(csv.DictReader(fh))
    a, b = read()
    assert (a["metadata_path"], a["price"], b["price"], b["status"]) == ("A", "4C", "", "no_safe_base_quote")
    assert poe2.write_local_price_coverage(tmp_path, pairs, [], False)["no_safe_base_quote"] == 0
    assert all(r["status"] == "disabled" for r in read())


def test_unquoted_scout_reference_does_not_invent_one_to_one_rate():
    refs = [{"ApiId": "divine", "Text": "Divine Orb"},
            {"ApiId": "chaos", "Text": "Chaos Orb", "RelativePrice": "0"},
            {"ApiId": "exalted", "Text": "Exalted Orb", "RelativePrice": "1"}]
    parsed = poe2.choose_best_prices({}, refs)
    assert set(parsed) == {"exalted"}
    assert parsed["exalted"].price_exalted == 1


def test_cn_unique_ninja_reference_survives_scout_outage_and_keeps_its_market(tmp_path):
    from tests.test_whole_tablets import words_fixture
    source, patched = tmp_path / "words", tmp_path / "patched"
    words_fixture(source, "测试")
    ninja = poe2.PriceObservation("unique:real-id", "Test", "unique:UniqueWeapons",
                                 Decimal(9), Decimal(11), "poe.ninja/UniqueWeapons/Test", "9E")
    refs = {}
    poe2.add_cn_unique_references(refs, "poe-ninja", {ninja.api_id: ninja})
    names = {"test": poe2.UniqueName(0, "Test", "测试")}
    count, rows, missing, nref = poe2.patch_unique_word_prices_with_cn_fallback(
        source, names, {}, refs, patched)
    assert (count, nref, missing) == (1, 1, [])
    assert rows[0]["source_pair"] == "poe.ninja/UniqueWeapons/Test; source=poe-ninja-fallback"
    assert rows[0]["price"] == "9E"


def test_cn_reference_skips_ambiguous_name_and_respects_reference_priority():
    from dataclasses import replace
    first = poe2.PriceObservation("unique:a", "Same", "unique", Decimal(2), Decimal(3), "first", "2E")
    other = replace(first, api_id="unique:b", display_price="9E")
    refs = {}
    poe2.add_cn_unique_references(refs, "poe-ninja", {"a": first, "b": other})
    assert not refs
    poe2.add_cn_unique_references(refs, "poe2scout", {"a": first})
    poe2.add_cn_unique_references(refs, "poe-ninja", {"b": other})
    assert refs["unique:same"].display_price == "2E"
    assert refs["unique:same"].source_metadata["cn_reference_source"] == "poe2scout"
