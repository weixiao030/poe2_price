"""The fast path must keep league identity, source precedence and truthful diagnostics."""
import csv
from decimal import Decimal
import json
from pathlib import Path
import sys
import threading

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "物价补丁/tools"))
import build_poe2scout_price_patch as builder


def quote(key, name, value, source):
    return builder.PriceObservation(key, name, "Currency", Decimal(value), Decimal(3), source)


def prices(provider):
    return {
        "divine": quote("divine", "Divine Orb", 200, provider),
        "exalted": quote("exalted", "Exalted Orb", 1, provider),
        "chaos": quote("chaos", "Chaos Orb", 10, provider),
        "mirror": quote("mirror", "Mirror of Kalandra", 60 if provider == "ninja" else 50, provider),
    }


@pytest.mark.parametrize("state", ["complete", "missing", "partial", "failed", "ninja-only", "scout-only"])
def test_default_ninja_first_only_supplements_gaps(tmp_path, monkeypatch, state):
    calls = []
    pairs = [
        builder.BaseItemPair("Metadata/Items/Currency/Mirror", "Mirror of Kalandra", "镜子"),
        builder.BaseItemPair("Metadata/Items/Currency/Test", "Test Rune",
                             "符文=<crafted>{1.5C}" if state == "missing" else "符文"),
        builder.BaseItemPair("Metadata/Items/TowerAugment/Test", "Old Tablet", "碑牌=1C"),
    ]

    def ninja(*args):
        calls.append("poe-ninja")
        assert args[3] == "New League"
        if state == "failed":
            raise ValueError("no exchange")
        return {"status": "partial" if state == "partial" else "ok"}, prices("ninja")

    def scout(client, api, league, **kwargs):
        calls.append("poe2scout")
        assert league == "new"
        if state != "scout-only":
            assert client.total_timeout <= 6
        return {}, {**prices("scout"), "rune": quote("rune", "Test Rune", 20, "scout")}, [], []

    monkeypatch.setattr(builder, "load_base_item_pairs", lambda *args: pairs)
    monkeypatch.setattr(builder, "build_poe_ninja_currency_prices", ninja)
    monkeypatch.setattr(builder, "build_scout_prices", scout)
    args = ["--resolved-leagues", "--no-build-patch", "--no-tablet-prices", "--no-tablet-affixes",
            "--no-uniques", "--patch-scope", "currency", "--out-dir", str(tmp_path),
            "--fallback-price-sources", "poe-ninja" if state != "scout-only" else "none"]
    if state != "ninja-only":
        args += ["--league", "new"]
    if state != "scout-only":
        args += ["--poe-ninja-league", "New League"]
    assert builder.main(args) == 0
    report = json.loads((tmp_path / "summary.json").read_text(encoding="utf8"))
    with (tmp_path / "matched_prices_detail.csv").open(encoding="utf-8-sig") as file:
        rows = {row["api_id"]: row for row in csv.DictReader(file)}

    supplement = state in {"failed", "partial", "missing"}
    expected = ["poe2scout"] if state == "scout-only" else ["poe-ninja"]
    assert calls == expected + (["poe2scout"] if supplement else [])
    assert report["price_source"] == expected[0]
    assert report["poe2scout_fallback"] is supplement
    if state != "scout-only":
        assert report["fallback_status"]["poe-ninja"] == (
            state if state in {"failed", "partial"} else "ok")
    if state == "complete":
        assert report["source_health"]["poe2scout"]["state"] == "skipped"
    if state == "failed":
        assert report["primary_source_status"] == "failed"
    assert rows["mirror"]["source_pair"] == ("scout" if state in {"failed", "scout-only"} else "ninja")
    assert ("rune" in rows) == (supplement or state == "scout-only")


def test_scout_deadline_is_shared_across_discovery_and_late_pages(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(builder.time, "monotonic", lambda: now[0])

    class Client:
        total_timeout = 45

        def get_json(self, url, deadline):
            return deadline

    client = builder._ScoutSupplement(Client())
    assert client.get_json("directory") == 6
    now[0] = 9
    assert client.get_json("last_page") == 12


@pytest.mark.parametrize("gap", ["none", "first-install", "item-category", "exchange", "both", "timeout"])
def test_scout_fetches_only_the_missing_layer(tmp_path, monkeypatch, gap):
    urls = []
    unique_gap = gap in {"first-install", "item-category", "both", "timeout"}
    exchange_gap = gap in {"exchange", "both", "timeout"}
    primary = prices("ninja")
    primary["unique:existing"] = quote("unique:existing", "Existing", 32, "ninja")
    names = {"existing": builder.UniqueName(0, "Existing", "已有"),
             "clearskies": builder.UniqueName(1, "Clear Skies", "苍空")}
    if unique_gap:
        names["other"] = builder.UniqueName(2, "Other", "其他")
    raw = {"status": "ok"}
    if gap == "item-category":
        raw.update(status="partial", failed_categories=["item:UniqueJewels"])
    if exchange_gap:
        raw.update(status="partial", failed_categories=["exchange:Runes"])

    def get_json(self, url, *, deadline):
        urls.append(url)
        if url.endswith("/Leagues"):
            return [{"ShortName": "new", "Value": "New League", "IsCurrent": True}]
        assert "/New%20League/" in url
        if url.endswith("/ExchangeSnapshot"):
            return {"Epoch": int(builder.time.time())}
        if url.endswith("/ReferenceCurrencies"):
            return [{"ApiId": "divine", "Text": "Divine Orb", "RelativePrice": 100}]
        if url.endswith("/SnapshotPairs"):
            if gap == "timeout":
                raise TimeoutError("pairs unavailable")
            return []
        if url.endswith("/Items/Categories"):
            return {"UniqueCategories": [{"ApiId": "jewel"}],
                    "CurrencyCategories": [{"ApiId": "vaultkeys"}]}
        assert "/Uniques/ByCategory?" in url
        return {"Items": [
            {"UniqueItemId": 10, "Name": "Existing", "CurrentPrice": 7},
            {"UniqueItemId": 11, "Name": "Other", "CurrentPrice": 100},
        ]}

    monkeypatch.setattr(builder.RetryingRequests, "get_json", get_json)
    monkeypatch.setattr(builder, "DEFAULT_UNIQUE_CATEGORIES", ("jewel",))
    monkeypatch.setattr(builder, "build_poe_ninja_currency_prices", lambda *args: (raw, primary))
    monkeypatch.setattr(builder, "load_unique_names", lambda *args: names)
    monkeypatch.setattr(builder, "load_base_item_pairs", lambda *args: [
        builder.BaseItemPair("Metadata/Items/Currency/Mirror", "Mirror of Kalandra", "镜子")
    ])
    words = tmp_path / "words.dat"
    words.touch()
    assert builder.main([
        "--resolved-leagues", "--league", "new", "--poe-ninja-league", "New League",
        "--no-build-patch", "--no-tablet-prices", "--no-tablet-affixes", "--patch-scope", "all",
        "--fallback-price-sources", "poe-ninja", "--out-dir", str(tmp_path),
        "--en-words", str(words), "--tc-words", str(words), "--unique-gold-prices", str(words),
    ]) == 0
    assert bool(urls) == (gap != "none")
    assert sum(url.endswith("/SnapshotPairs") for url in urls) == int(exchange_gap)
    assert sum("/Uniques/ByCategory?" in url for url in urls) == int(unique_gap)
    if unique_gap:
        scout = json.loads((tmp_path / "poe2scout_fallback_raw.json").read_text(encoding="utf8"))
        assert scout["category_health"]["ninja_untracked_currency"]
        if not exchange_gap:
            assert scout["status"] == "ok"
        if gap == "timeout":
            assert scout["status"] == "partial"
            assert "SnapshotPairs: TimeoutError" in scout["warning"]
            assert scout["source_health"]["state"] == "partial"
    audit = json.loads((tmp_path / "price_display.audit.json").read_text(encoding="utf8"))
    rows = {row["name"]: row for row in audit[0]["observations"]}
    assert rows["Existing"]["source_pair"] == "ninja"
    assert ("Other" in rows) == unique_gap
    if unique_gap:
        assert rows["Other"]["source_divine_exalted"] == "100"
        assert rows["Other"]["display_price"] == "1D"


def test_failed_ordinary_fetch_releases_waiting_tablet_job(tmp_path, monkeypatch):
    waiting = threading.Event()
    signals = []

    def fetch(*args, **kwargs):
        assert waiting.wait(3), "tablet work should overlap the primary fetch"
        raise ValueError("ordinary failed")

    def affix(*, before_apply, **options):
        waiting.set()
        signals.append(before_apply())

    monkeypatch.setattr(builder, "load_base_item_pairs", lambda *args: [])
    monkeypatch.setattr(builder, "resolve_latest_tablet_league", lambda *args, **kwargs: "New League")
    monkeypatch.setattr(builder, "fetch_tablet_display_rates", lambda *args: ({}, {"stale": False}))
    monkeypatch.setattr(builder, "build_tablet_affix_resources_isolated", affix)
    monkeypatch.setattr(builder, "try_fetch_price_source", fetch)
    with pytest.raises(ValueError, match="ordinary failed"):
        builder.main(["--resolved-leagues", "--no-tablet-prices", "--no-uniques", "--out-dir", str(tmp_path),
                      "--patch-scope", "currency", "--poe-ninja-league", "New League",
                      "--tablet-template-it", "test.it", "--tablet-template-csd", "test.csd",
                      "--patched-dat", str(tmp_path / "base.dat"), "--game-path", "data/test.dat"])
    assert signals == [False]
    assert not list(tmp_path.glob("*.zip"))
