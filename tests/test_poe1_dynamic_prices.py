"""POE1 market replay, label compatibility and DAT round trips, entirely offline."""
import csv
import json
import re
import struct
from decimal import Decimal as D
from urllib.parse import parse_qs, urlsplit
from unittest.mock import Mock
from zipfile import ZipFile

import pytest

from tests.test_baseitem_structure_signature import make_baseitem_dat, append_display_name
from tests.test_poe1_support import poe1 as p
from tests.test_price_marker_cleanup import clean_efarm_poe1_title_line, clean_overlay_ii_title_line
from tests.test_whole_tablets import words_fixture
from poe2_price_labels import format_unique_price_name, strip_existing_price


n = p.name_patch
base_path = "data/traditional chinese/baseitemtypes.datc64"
word_path = "data/traditional chinese/words.datc64"


def test_thresholds_follow_rate_and_distributions_with_bounded_outliers():
    compute = n.compute_poe1_price_color_thresholds
    early = compute(["4C", "5D"], "60")
    late = compute(["4C", "5D"], "400")
    assert early.source == late.source == "dynamic-rates"
    assert early.high_c_chaos == 3 < late.high_c_chaos == 20
    assert early.t0_divine < late.t0_divine
    assert compute([], None).source == "default"
    sample = ["8C"] * 10 + ["12D"] * 10 + ["<1C", "60E", "other", "0C", "999D"]
    result = compute(sample, 200)
    assert result.source == "dynamic-market+rates"
    assert result.high_c_chaos == 8 and result.t0_divine == 12
    assert compute(reversed(sample), 200) == result
    assert compute(["999C"] * 20, "100").high_c_chaos == D("8.50")
    assert compute(["0.1D"] * 20, "100").t0_divine == D(3)
    assert set(result.to_report_dict()) == {"high_c_chaos", "t0_divine", "divine_chaos", "source"}


def test_sub_chaos_guard_takes_priority_even_when_divines_are_cheap():
    assert p.format_price(D("0.8"), D("6")) == "<1C"
    assert p.format_price(D("1"), D("6")) == "0.17D"


@pytest.mark.parametrize("price,styled", [
    ("<1C", "<1C"), ("1C", "<cold>{1C}"), ("9.99C", "<cold>{9.99C}"),
    ("10C", "<prophecy>{10C}"), ("0.1D", "<prophecy>{0.1D}"),
    ("0.99D", "<prophecy>{0.99D}"), ("1D", "<rare>{1D}"),
    ("8.99D", "<rare>{8.99D}"), ("9D", "<fire>{<gradient:rare>{9D}}"), ("100D", "<fire>{<gradient:rare>{100D}}"),
])
def test_threshold_edges_and_both_poe1_query_cleaners(price, styled):
    thresholds = n.PriceColorThresholds(D(9), D(10), divine_chaos=D(200))
    assert n.format_colored_price(price, thresholds) == styled
    assert n.format_colored_price("3E", thresholds) == "3E"
    name = "冈姆的壮志"
    label = format_unique_price_name(name, price, "suffix", styled_price=styled)
    assert label == (f"{name}[{styled}| ]" if styled != price else f"{name}[<<{price}>>]")
    for value in (label, re.sub(r"<[a-z]+>\{([^}]+)\}", r"\1", label)):
        assert clean_efarm_poe1_title_line(value) == name
        assert clean_overlay_ii_title_line(value) == name
        assert strip_existing_price(value) == name
    assert format_unique_price_name(name, price, "compat", styled_price=styled) == f"{name}[<<{price}>>]"


def test_cleanup_preserves_nonprice_decorations_and_surrounding_whitespace():
    original = "  [甲]装备名=装饰\r\n"
    label = format_unique_price_name(original, "3D", "suffix", styled_price="<rare>{3D}")
    assert strip_existing_price(label) == original
    assert strip_existing_price("[5C|" + label + "][<<3D>>]=<cold>{3C}") == original
    for legacy in ("普90.5E 魔72.5E 稀45E", "稀2C", "普<1E 稀12D"):
        assert strip_existing_price(f"  [{legacy}|[译]祭祀碑牌]\r\n") == "  [译]祭祀碑牌\r\n"
    for raw in ("[3D模型|物品]", "装饰[<rare>{3D}|技能]", "[等级30C|物品]", "标题[词缀]", "名称=非价格"):
        assert strip_existing_price(raw) == raw


def test_utf16_slots_and_odd_heap_addresses_survive_non_bmp_names():
    text = "𠮷饰品"
    raw = b"!" + (text + "\0").encode("utf-16-le")
    assert n.read_utf16le_z(raw, 1) == (text, len(raw) - 2)
    fitted = n.fit_name_with_price(text, text + "=2C", "2C", "=", 5)
    assert fitted == "𠮷=2C"
    assert len(fitted.encode("utf-16-le")) == 10


def test_long_live_names_and_corrupt_pointers(tmp_path):
    original = "物" * 160
    base = tmp_path / "base"
    base.write_bytes(append_display_name(n, make_baseitem_dat(), 0, original))
    clean = p.inspect_base_items(base)
    base.write_bytes(append_display_name(n, base.read_bytes(), 0, original + "=<prophecy>{0.25D}"))
    priced = p.inspect_base_items(base)
    assert priced["patched_count"] == 1 and priced["names_sha256"] == clean["names_sha256"]
    words = tmp_path / "words"
    words_fixture(words, original + "[<rare>{2D}| ]")
    assert p.shared.inspect_words_price_labels(words)["patched_count"] == 1
    broken = bytearray(base.read_bytes())
    struct.pack_into("<I", broken, 4 + 32, 0xFFFFFFFE)
    base.write_bytes(broken)
    with pytest.raises(ValueError, match="row 0"):
        p.inspect_base_items(base)


def test_word_rows_must_refer_to_same_identity_even_when_counts_match(tmp_path):
    english, local = tmp_path / "en", tmp_path / "tc"
    words_fixture(english)
    local.write_bytes(english.read_bytes().replace("Faith".encode("utf-16-le"), "Fiath".encode("utf-16-le")))
    with pytest.raises(ValueError, match="English key"):
        p.load_all_word_names(english, local)


@pytest.mark.parametrize("price", [None, True, "-NaN", "Infinity", "1E+9999", "1e-999", "bad"])
def test_invalid_quotes_cannot_poison_percentiles(price):
    assert p.to_decimal(price) == 0
    assert p.format_price(p.to_decimal(price), D(200)) == ""


class Market:
    total_timeout = 45

    def __init__(self):
        self.calls = []
        self.failed = set()
        self.unique_value = "400"
        self.closed = False

    def get_json(self, url, **kwargs):
        if "poecurrency" in url:
            self.calls.append("domestic")
            if "domestic" in self.failed:
                raise TimeoutError("no domestic quotes")
            rows = [("Chaos Orb", 1), ("Divine Orb", 400), ("Item A", 30)]
            rows.extend((f"Other {i}", 4) for i in range(8))
            return [{"category": "通货", "items": [
                dict(engname=name, item_name=name, currency_unit="C", latest_buy1=value, latest_sell1=value)
                for name, value in rows
            ]}]
        params = parse_qs(urlsplit(url).query)
        assert params["league"] == ["Fixture League"]
        kind = params["type"][0]
        self.calls.append(kind)
        if kind in self.failed:
            raise TimeoutError("offline fixture")
        if kind == "Currency":
            rows = [("divine", "Divine Orb", 200), ("a", "Item A", 3), ("b", "Item B", 20)]
            rows.extend((f"f{i}", f"Filler {i}", 8) for i in range(20))
            return dict(lines=[dict(id=k, primaryValue=v) for k, _, v in rows],
                        items=[dict(id=k, name=name) for k, name, _ in rows], core={})
        if kind == "UniqueWeapon":
            return {"lines": [{"name": "Freedom of Faith", "chaosValue": self.unique_value}]}
        return {"lines": [], "core": {}, "items": []}

    def request_metrics(self):
        return self.calls

    def close(self):
        self.closed = True


@pytest.fixture
def replay(tmp_path, monkeypatch):
    en, tc, words = [tmp_path / k for k in ("en", "tc", "words")]
    en.write_bytes(make_baseitem_dat())
    tc.write_bytes(append_display_name(n, en.read_bytes(), 0, "  名称甲\r\n"))
    words_fixture(words, "  传奇名\r\n")
    market = Market()
    monkeypatch.setattr(p, "RetryingRequests", lambda **kwargs: market)
    out = tmp_path / "output"

    def run(*extra):
        market.calls.clear()
        market.closed = False
        args = ["--league", "Fixture League", "--fallback-price-sources", "none",
                "--en-baseitems", str(en), "--tc-baseitems", str(tc),
                "--en-words", str(words), "--tc-words", str(words),
                "--out-dir", str(out), "--game-path", base_path,
                "--patched-dat", str(out / "patched.datc64"), *extra]
        assert p.main(args) == 0
        assert market.closed
        with ZipFile(out / "POE1物价补丁.zip") as archive:
            assert sorted(archive.namelist()) == sorted([base_path, word_path])
            assert archive.read(base_path) == (out / "patched.datc64").read_bytes()
            assert archive.read(word_path) == (out / "words.patched.datc64").read_bytes()
            tc.write_bytes(archive.read(base_path))
            words.write_bytes(archive.read(word_path))
        base_names = [item.name for item in n.scan_base_item_names(tc.read_bytes())]
        data = words.read_bytes()
        title = p.shared.read_words_row(data, p.shared.detect_words_layout(data), 0).display_name
        summary = json.loads((out / "summary.json").read_text(encoding="utf8"))
        return base_names, title, summary

    return run, market


def test_repeated_update_color_switch_and_complete_cleanup(tmp_path, replay):
    run, market = replay
    base, title, summary = run()
    assert base == ["  名称甲=<cold>{3C}\r\n", "Item B=<prophecy>{0.1D}"]
    assert title == "  传奇名[<rare>{2D}| ]\r\n"
    assert summary["colorize_price"] and summary["poe2scout_status"] == "disabled"
    assert summary["poedb_status"] == "disabled" and not summary["feature_degradations"]
    out = tmp_path / "output"
    with (out / "prices.csv").open(encoding="utf-8-sig", newline="") as stream:
        assert {row["price"] for row in csv.DictReader(stream)} == {"3C", "0.1D"}
    report = json.loads((out / "price_patch.report.json").read_text(encoding="utf8"))
    assert summary["color_thresholds"] == report["color_thresholds"]
    before = [(tmp_path / k).read_bytes() for k in ("tc", "words")]
    run()
    assert before == [(tmp_path / k).read_bytes() for k in ("tc", "words")]
    base, title, summary = run("--no-colorize-price")
    assert base[0] == "  名称甲=3C\r\n" and title == "  传奇名[<<2D>>]\r\n"
    assert not summary["colorize_price"] and not summary["unique_color_thresholds"]
    run()
    base, title, summary = run("--patch-scope", "none")
    assert base == ["  名称甲\r\n", "Item B"] and title == "  传奇名\r\n"
    assert not market.calls and not summary["colorize_price"]
    assert all(row["status"] == "disabled" for row in summary["source_statuses"].values())


def test_price_fluctuations_reuse_clean_heap_without_reverting_other_edits(tmp_path, replay):
    run, market = replay
    backup = tmp_path / "clean.zip"
    base, words = tmp_path / "tc", tmp_path / "words"
    pristine = base.read_bytes(), words.read_bytes()
    with ZipFile(backup, "w") as archive:
        archive.writestr(base_path, pristine[0])
        archive.writestr(word_path, pristine[1])
    opts = ["--baseline-zip", str(backup)]
    run(*opts)
    first = base.read_bytes(), words.read_bytes()
    for _ in range(3):
        market.unique_value = "500"
        run(*opts, "--no-colorize-price")
        assert len(words.read_bytes()) < len(first[1])
        market.unique_value = "400"
        run(*opts)
        assert (base.read_bytes(), words.read_bytes()) == first
    edited = bytearray(first[1])
    edited[4] ^= 1
    assert not p.is_price_append_only(bytes(edited), pristine[1], words=True)
    edited = first[0].replace("Item A".encode("utf-16-le"), "Other!".encode("utf-16-le"))
    assert edited != first[0] and not p.is_price_append_only(edited, pristine[0], words=False)
    run(*opts, "--patch-scope", "none")
    assert (base.read_bytes(), words.read_bytes()) == pristine


def test_scoped_updates_limit_requests_clean_other_layer_and_allow_low_uniques(replay):
    run, market = replay
    run()
    market.unique_value = "0.4"
    base, title, summary = run("--patch-scope", "uniques")
    assert set(market.calls) == {"Currency", *p.POE_NINJA_UNIQUE_TYPES}
    assert len(market.calls) == 9 and summary["unique_words_patched"] == 1
    assert title == "  传奇名[<<<1C>>]\r\n" and base[1] == "Item B"
    base, title, _ = run("--patch-scope", "currency")
    assert title == "  传奇名\r\n" and base[1].endswith("=<prophecy>{0.1D}")
    assert not set(p.POE_NINJA_UNIQUE_TYPES).intersection(market.calls)


def test_fixed_slots_and_compat_mode_do_not_nest_colors_in_plain_labels(replay):
    run, _ = replay
    base, title, summary = run("--mode", "fixed")
    assert not summary["colorize_price"] and all("{" not in name for name in base)
    assert title == "  传奇名[<<2D>>]\r\n"


def test_domestic_reference_rates_do_not_leak_between_layers(replay):
    run, _ = replay
    base, title, summary = run("--price-source", "poecurrency-cn")
    assert summary["color_thresholds"]["divine_chaos"] == "400"
    assert summary["unique_color_thresholds"]["divine_chaos"] == "200"
    assert base[0] == "  名称甲=<prophecy>{30C}\r\n"
    assert base[1] == "Item B=<prophecy>{0.1D}" and "2D" in title
    assert summary["fallback_matched_items_by_source"] == {"poe-ninja": 1}


def test_domestic_uniques_only_skip_unrelated_currency_feed_without_weakening_main_source(replay):
    run, market = replay
    market.failed.add("domestic")
    source = ("--price-source", "poecurrency-cn")
    base, title, report = run(*source, "--patch-scope", "uniques")
    assert len(market.calls) == 9 and "domestic" not in market.calls
    assert report["primary_source_used"] == "poe-ninja" and report["primary_source_status"] == "ok"
    assert report["source_statuses"]["poecurrency-cn"]["status"] == "disabled"
    assert report["color_thresholds"] is None and report["unique_color_thresholds"]["divine_chaos"] == "200"
    assert "2D" in title and all("=" not in item for item in base)
    with pytest.raises(ValueError, match="主数据源没有返回"):
        run(*source)
    assert "domestic" in market.calls


@pytest.mark.parametrize("failed", ["Currency", "Scarab"])
def test_domestic_currency_supplement_outage_is_partial_and_does_not_erase_verified_prices(replay, failed):
    run, market = replay
    args = ["--price-source", "poecurrency-cn", "--patch-scope", "currency"]
    original, _, full = run(*args)
    assert not full["partial_prices"] and original[1].endswith("=<prophecy>{0.1D}")
    market.failed.add(failed)
    current, _, report = run(*args, "--preserve-unmatched")
    assert report["partial_prices"] and report["primary_source_status"] == "ok"
    assert current == original
    if failed == "Currency":
        current, _, report = run(*args, "--league-is-current", "false", "--preserve-unmatched")
        assert report["partial_prices"] and current[1] == "Item B"


def test_missing_optional_scout_feed_only_degrades_previously_covered_leagues(replay, monkeypatch):
    run, _ = replay
    monkeypatch.setattr(p, "fetch_poe2scout_poe1_prices", Mock(side_effect=TimeoutError("offline")))
    options = ["--fallback-price-sources", "poe2scout", "--patch-scope", "currency"]
    _, _, report = run(*options)
    assert not report["partial_prices"] and report["poe2scout_status"] == "failed"
    _, _, report = run(*options, "--previous-base-source", "poe2scout")
    assert report["partial_prices"] and report["lost_supplement_sources"] == ["poe2scout"]


def test_missing_international_prices_do_not_disable_domestic_base_items(replay):
    run, market = replay
    base, title, summary = run("--price-source", "poecurrency-cn", "--no-international-reference")
    assert market.calls == ["domestic"] and summary["poe_ninja_status"] == "disabled"
    assert summary["feature_degradations"][0]["status"] == "unavailable"
    assert "30C" in base[0] and title == "  传奇名\r\n"
    with pytest.raises(ValueError, match="传奇行情不可用"):
        run("--price-source", "poecurrency-cn", "--no-international-reference", "--patch-scope", "uniques")
    assert market.closed


def test_missing_unique_feed_only_reuses_verified_same_season_titles(replay):
    run, market = replay
    _, original, _ = run()
    market.failed.add("UniqueWeapon")
    _, title, summary = run("--preserve-unmatched")
    assert title == original and summary["feature_degradations"][0]["status"] == "preserved"
    _, title, summary = run("--league-is-current", "false", "--preserve-unmatched")
    assert title == "  传奇名\r\n" and summary["feature_degradations"][0]["status"] == "unavailable"
    assert summary["poe_ninja_status"] == "partial"
    with pytest.raises(ValueError, match="传奇行情不可用"):
        run("--patch-scope", "uniques")


def test_history_skips_unscoped_poedb_and_failure_closes_client(replay, monkeypatch):
    run, market = replay
    fallback = Mock(side_effect=TimeoutError)
    monkeypatch.setattr(p, "fetch_poedb_poe1_prices", fallback)
    options = ("--fallback-price-sources", "poedb-economy")
    assert run(*options, "--league-is-current", "false")[2]["poedb_status"] == "disabled"
    fallback.assert_not_called()
    assert run(*options)[2]["poedb_status"] == "failed"
    assert fallback.call_count == 1
    market.failed.add("Currency")
    with pytest.raises(ValueError, match="required Currency"):
        run()
    assert market.closed


def test_supplemental_requests_share_one_budget(monkeypatch):
    now = 100.0
    monkeypatch.setattr(p.time, "monotonic", lambda: now)
    client = Mock(total_timeout=45)
    supplemental = p._SupplementClient(client)
    supplemental.get("first")
    client.get.assert_called_once_with("first", deadline=106)
    now = 110.0
    supplemental.get_json("last")
    client.get_json.assert_called_once_with("last", deadline=112)
    now = 112.0
    with pytest.raises(TimeoutError):
        supplemental.get_json("over budget")
    assert client.get_json.call_count == 1


def test_custom_palette_keeps_original_thresholds_and_cleans_up_on_reset(replay):
    run, _ = replay
    original, unique, baseline = run()
    base, title, custom = run("--price-palette", "auto,112233,a020ff,ffdd00,223344")
    assert base == ["  名称甲=<rgb(17,34,51)>{3C}\r\n", "Item B=<rgb(160,32,255)>{0.1D}"]
    assert title == "  传奇名[<rgb(255,221,0)>{2D}| ]\r\n"
    assert custom["color_thresholds"] == baseline["color_thresholds"]
    assert custom["unique_color_thresholds"] == baseline["unique_color_thresholds"]
    assert run()[:2] == (original, unique)


@pytest.mark.parametrize("invalid", ["red", "auto,red,auto,auto,auto", "auto,,auto,auto,auto",
                                     "auto,000000,auto,auto,auto,auto", "auto,<rare>,auto,auto,auto"])
def test_invalid_palette_rejected(invalid):
    with pytest.raises(ValueError):
        n.parse_price_palette(invalid)
