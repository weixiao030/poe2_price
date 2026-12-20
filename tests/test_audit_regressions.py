"""Regression tests for full-codebase audit findings."""

from __future__ import annotations

import importlib.util
import io
import json
import struct
import sys
import threading
import time
import zipfile
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "物价补丁" / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import audit_price_sources
import build_poe1_price_patch
import build_poe2scout_price_patch
import poe2_island_rumour_patch
import poe2_tablet_display
import poe2_tablet_prices
import poe2_tablet_refs
import poe2_whole_tablets
from price_sources import health as source_health
from price_sources import http_client
from price_sources import league as source_league
from price_sources import poecurrency_pricing


def _load_privacy_scanner():
    script = ROOT / "desktop" / "scripts" / "verify-release-privacy.py"
    spec = importlib.util.spec_from_file_location("verify_release_privacy", script)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_tablet_price_block_emits_half_open_intervals():
    block = (
        'description\n'
        '\t1 map_example_stat\n'
        '\t1\n'
        '\t\t1|# "{0}% increased Example"\n'
        '\tlang "Simplified Chinese"\n'
        '\t1\n'
        '\t\t1|# "示例提高 {0}%"'
    )
    quote = poe2_tablet_prices.Quote(
        stat="map_example_stat",
        text="(1-10)% increased Example",
        price=Decimal("10"),
        low=None,
        high=None,
        label="10E",
        identifier="q1",
    )
    patched, used, changes = poe2_tablet_prices.price_block(
        block, [quote], Decimal("100")
    )
    assert changes >= 1
    assert "q1" in used
    assert '1|# "[10E|示例提高 {0}%]"' in patched
    poe2_tablet_prices.validate_csd(patched)

    neg_block = (
        'description\n'
        '\t1 map_neg_stat\n'
        '\t1\n'
        '\t\t#|-1 "{0}% reduced Example"\n'
        '\tlang "Simplified Chinese"\n'
        '\t1\n'
        '\t\t#|-1 "示例降低 {0}%"\n'
    )
    neg_quote = poe2_tablet_prices.Quote(
        stat="map_neg_stat",
        text="(1-10)% reduced Example",
        price=Decimal("20"),
        low=None,
        high=None,
        label="20E",
        identifier="q2",
    )
    patched_neg, used_neg, changes_neg = poe2_tablet_prices.price_block(
        neg_block, [neg_quote], Decimal("100")
    )
    assert changes_neg >= 1
    assert "q2" in used_neg
    assert '#|-1 "[20E|示例降低 {0}%]"' in patched_neg
    poe2_tablet_prices.validate_csd(patched_neg)


def test_poe2_ninja_exchange_respects_exalted_primary_unit():
    class FakeClient:
        def get_json(self, url):
            if "type=Currency" in url:
                return {
                    "core": {"primary": "exalted", "rates": {"divine": 0.0025}},
                    "lines": [{"id": "divine", "primaryValue": 400}],
                    "items": [{"id": "divine", "name": "Divine Orb", "category": "Currency"}],
                }
            if "type=Runes" in url:
                return {
                    "core": {"primary": "exalted", "rates": {}},
                    "lines": [{"id": "test-rune", "primaryValue": 12}],
                    "items": [{"id": "test-rune", "name": "Test Rune", "category": "Runes"}],
                }
            raise AssertionError(f"unexpected url: {url}")

    with patch.object(
        build_poe2scout_price_patch, "POE_NINJA_EXCHANGE_TYPES", ("Currency", "Runes")
    ), patch.object(build_poe2scout_price_patch, "POE_NINJA_ITEM_TYPES", ()):
        _raw, best = build_poe2scout_price_patch.build_poe_ninja_currency_prices(
            FakeClient(),
            "https://poe.ninja/poe2/economy/test/currency",
            "https://poe.ninja/poe2/api/economy/exchange/current/overview",
            "Test League",
            "https://poe.ninja/poe2/api/economy/stash/current/item/overview",
        )
    assert best["divine"].price_exalted == Decimal("400")
    assert best["test-rune"].price_exalted == Decimal("12")


def test_decimal_parsers_reject_malformed_and_extreme_exponents():
    assert build_poe2scout_price_patch.decimal_from_text("...") == Decimal("0")
    assert build_poe2scout_price_patch.decimal_from_text("N.A.") == Decimal("0")
    assert build_poe2scout_price_patch.decimal_from_text("1,234.5k.") == Decimal("1234.5")
    assert build_poe2scout_price_patch.to_decimal("1e-50000") == Decimal("0")
    assert build_poe2scout_price_patch.to_decimal("1e5000") == Decimal("0")
    assert poe2_tablet_prices.decimal("1e-50000") == Decimal("0")
    assert poe2_whole_tablets.positive("1e-50000") == Decimal("0")
    assert poe2_tablet_display.display_number(Decimal("1e-120")) == "0"


def test_parse_poe2db_single_link_value_accepts_chaos_for_poe1():
    cell = '1.5 <a href="Economy_chaos">Chaos Orb</a> = 1 test_item'
    assert build_poe2scout_price_patch.parse_poe2db_single_link_value(
        cell, "test_item", ["Economy_chaos"]
    ) is None
    parsed = build_poe2scout_price_patch.parse_poe2db_single_link_value(
        cell,
        "test_item",
        ["Economy_chaos"],
        allowed_references=frozenset({"divine", "chaos"}),
    )
    assert parsed == ("chaos", Decimal("1.5"), Decimal("1"))


def test_island_rumour_surrogate_pairs_and_long_patched_text():
    sample = "测试🌟传言"
    raw = sample.encode("utf-16-le") + b"\x00\x00"
    decoded, end = poe2_island_rumour_patch.read_utf16le_z(raw, 0)
    assert decoded == sample
    assert end == len(raw) - 2
    assert poe2_island_rumour_patch.is_sane_text(decoded)

    long_base = "A" * 55
    patched = f"{long_base} (Der zerbrochene See/einzigartige Basistypen)"
    assert len(patched) > 80
    assert poe2_island_rumour_patch.is_sane_text(patched)


def test_health_freshness_handles_microseconds_and_windows_oserror():
    obs = source_health._freshness_observation(
        1_700_000_000_000_000,
        max_age_seconds=3600,
        now=1_700_000_000,
        default_timezone=source_health.timezone.utc,
    )
    assert obs is not None
    assert not obs.parse_error
    assert obs.age_seconds == 0.0

    bad = source_health._freshness_observation(
        1e20,
        max_age_seconds=3600,
        now=1_700_000_000,
        default_timezone=source_health.timezone.utc,
    )
    assert bad is not None
    assert bad.parse_error


def test_league_hardcore_detection_handles_suffixes_and_url():
    assert source_league._is_hardcore({"name": "Fate of the Vaal HC"}) is True
    assert source_league._is_hardcore({"name": "Fate of the Vaal Hardcore"}) is True
    assert source_league._is_hardcore({"name": "Fate of the Vaal", "url": "fateofthevaalhc"}) is True
    assert source_league._is_hardcore({"name": "Fate of the Vaal", "url": "fateofthevaal"}) is False


def test_poecurrency_iso_parsing_handles_z_and_mixed_tz():
    item = {
        "latest_datetime": "2026-12-20T10:00:00Z",
        "prev_buy1_datetime": "2026-12-20T17:30:00",
    }
    assert poecurrency_pricing._recent_previous(item) is True


def test_compact_price_inputs_ignores_missing_words_and_different_case(tmp_path):
    base = tmp_path / "base.datc64"
    words = tmp_path / "words.datc64"
    base.write_bytes(b"live-base-bytes")
    words.write_bytes(b"live-words-bytes")
    baseline = tmp_path / "baseline.zip"
    with zipfile.ZipFile(baseline, "w") as zf:
        zf.writestr("Data/Balance/BaseItemTypes.datc64", b"short")
    args = type(
        "Args",
        (),
        {
            "baseline_zip": baseline,
            "mode": "append",
            "tc_baseitems": base,
            "tc_words": words,
            "game_path": "data/balance/baseitemtypes.datc64",
        },
    )()
    assert build_poe1_price_patch.compact_price_inputs(args, "data/words.datc64") == {}


def test_upsert_zip_entry_deduplicates_case_and_slashes(tmp_path):
    zpath = tmp_path / "patch.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("Data\\Balance\\BaseItemTypes.datc64", b"old")
    build_poe2scout_price_patch.upsert_zip_entry(
        zpath, "data/balance/baseitemtypes.datc64", b"new"
    )
    with zipfile.ZipFile(zpath, "r") as zf:
        names = [info.filename for info in zf.infolist()]
        assert names == ["data/balance/baseitemtypes.datc64"]
        assert zf.read(names[0]) == b"new"


def test_http_get_json_once_short_deadline_does_not_poison_shared_future():
    client = http_client.RetryingRequests(timeout=5, max_retries=0)
    calls = 0
    release = threading.Event()

    def slow_get(url, **kwargs):
        nonlocal calls
        calls += 1
        release.wait(2.0)
        return type("Resp", (), {"json": lambda self: {"ok": True}})()

    client.get = slow_get  # type: ignore[method-assign]
    with pytest.raises(http_client.RequestDeadlineExceeded):
        client.get_json_once("https://example.test/shared", deadline=time.monotonic() + 0.05)

    release.set()
    assert client.get_json_once("https://example.test/shared") == {"ok": True}
    assert calls == 1


def test_privacy_scanner_catches_json_pem_case_variant_and_asar_pdb():
    mod = _load_privacy_scanner()
    scan = mod.Scanner({})

    json_pem = (
        b'{"key": "-----BEGIN '
        + b'PRIVATE KEY-----\\nMIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC"}'
    )
    scan.inspect(io.BytesIO(json_pem), "config.json")
    assert any(hit["rule"] == "private-key-material" for hit in scan.hits)

    scan2 = mod.Scanner({})
    scan2.inspect(io.BytesIO(b"PORT=1234"), "Sub/.ENV")
    assert any(hit["rule"] == "private-file-name" for hit in scan2.hits)

    header = json.dumps({"files": {"out": {"files": {"debug.pdb": {"size": 0, "offset": "0"}}}}}).encode("utf-8")
    asar_bytes = struct.pack("<4I", 4, len(header) + 8, len(header) + 4, len(header)) + header
    scan3 = mod.Scanner({})
    scan3.inspect(io.BytesIO(asar_bytes), "resources/app.asar", artifact=True)
    assert any(hit["rule"] == "private-file-name" and hit["file"].endswith("debug.pdb") for hit in scan3.hits)


def test_powershell_drive_discovery_uses_valid_driveinfo_property():
    for rel in ("物价补丁/tools/poe2_patch_common.ps1", "物价补丁/tools/poe_patch_profiles.ps1"):
        content = (ROOT / rel).read_text(encoding="utf-8-sig")
        assert "$Drive.Root " not in content
        assert "Join-Path $Drive.Root " not in content
        assert "$Drive.RootDirectory.FullName" in content


def test_poe1_auditors_require_chaos_orb_not_exalted_orb():
    source = (TOOLS / "audit_price_sources.py").read_text(encoding="utf-8-sig")
    assert source.count('required_references=("Divine Orb", "Chaos Orb")') == 4
