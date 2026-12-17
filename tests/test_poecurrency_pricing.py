import importlib.util
import json
import sys
import threading
import time
import unittest
import zipfile
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch


SCRIPT_PATH = (
    Path(__file__).resolve().parents[1]
    / "\u7269\u4ef7\u8865\u4e01"
    / "tools"
    / "build_poe2scout_price_patch.py"
)
FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"


def load_price_module():
    spec = importlib.util.spec_from_file_location("price_patch", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class PoecurrencyPricingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.price_patch = load_price_module()

    def setUp(self):
        # Main-flow tests are offline. Dynamic league discovery has dedicated
        # deterministic coverage in test_league_discovery.py.
        league_patcher = patch.object(
            self.price_patch,
            "resolve_current_leagues",
            return_value=SimpleNamespace(
                scout="runes",
                poe_ninja="Runes of Aldur",
                source="test",
                warnings=(),
                discovery_url="https://api.poe2scout.com/poe2/Leagues",
            ),
        )
        league_patcher.start()
        self.addCleanup(league_patcher.stop)
        whole_tablet_patcher = patch.object(
            self.price_patch, 'resolve_latest_tablet_league', side_effect=OSError('offline test')
        )
        whole_tablet_patcher.start()
        self.addCleanup(whole_tablet_patcher.stop)

    def minimal_price_map(self):
        return {
            "divine": self.price_patch.PriceObservation(
                api_id="divine",
                en_name="Divine Orb",
                category="currency",
                price_exalted=Decimal("100"),
                value_traded=Decimal("0"),
                source_pair="test",
            )
        }

    def test_empty_poecurrency_season_is_rejected_before_matching(self):
        class EmptyClient:
            def get_json(self, _url):
                return []

        with self.assertRaisesRegex(ValueError, "no usable season data"):
            self.price_patch.fetch_poecurrency_summary(
                EmptyClient(),
                "https://poecurrency.top/api/summary?version=2&season=standard",
            )

    def test_resolved_ninja_only_selection_does_not_fetch_a_default_scout_season(self):
        args = self.price_patch.parse_args(["--resolved-leagues", "--poe-ninja-league", "New League"])
        class Client:
            urls = []

            def get_json(self, url):
                self.urls.append(url)
                return [{"Value": "Old", "ShortName": "New League", "IsCurrent": True}]

        client = Client()
        with self.assertRaisesRegex(ValueError, "Scout"):
            self.price_patch.fetch_price_source("poe2scout", client, args, False)
        self.assertEqual(client.urls, [args.api_base.rstrip("/") + "/poe2/Leagues"])

    def test_international_matching_keeps_all_same_name_metadata_aliases(self):
        pairs = [
            self.price_patch.BaseItemPair(
                "Metadata/Items/Currency/PinnacleKey",
                "Faded Crisis Fragment",
                "褪色危機碎片",
            ),
            self.price_patch.BaseItemPair(
                "Metadata/Items/Quest/PinnacleKeyQuest",
                "Faded Crisis Fragment",
                "褪色危機碎片",
            ),
        ]
        prices = {
            "faded": self.price_patch.PriceObservation(
                api_id="faded",
                en_name="Faded Crisis Fragment",
                category="currency",
                price_exalted=Decimal("100"),
                value_traded=Decimal("1"),
                source_pair="test/scout",
                display_price="1.00D",
            )
        }

        rows, missing = self.price_patch.match_prices_to_base_items(
            prices,
            pairs,
            client=object(),
            use_poe2db=False,
            max_workers=1,
        )

        self.assertEqual(missing, [])
        self.assertEqual(
            {row["metadata_path"] for row in rows},
            {
                "Metadata/Items/Currency/PinnacleKey",
                "Metadata/Items/Quest/PinnacleKeyQuest",
            },
        )

    def test_http_attempt_has_hard_deadline_without_spawning_retry_workers(self):
        client = self.price_patch.RetryingRequests(
            max_retries=20,
            backoff=0,
            timeout=0.05,
            total_timeout=2.0,
        )
        release_worker = threading.Event()
        worker_started = threading.Event()
        attempts = []

        def blocked_get_once(_url, _timeout, _cancel_event):
            attempts.append(_url)
            worker_started.set()
            release_worker.wait(timeout=2.0)
            return self.price_patch.HttpResponse(
                url="https://example.invalid/slow",
                status_code=200,
                reason="OK",
                content=b"{}",
            )

        started = time.monotonic()
        try:
            with patch.object(client, "_get_once", side_effect=blocked_get_once):
                with self.assertRaisesRegex(TimeoutError, "wall-clock deadline"):
                    client.get("https://example.invalid/slow")
        finally:
            release_worker.set()

        self.assertTrue(worker_started.is_set())
        self.assertEqual(attempts, ["https://example.invalid/slow"])
        self.assertLess(time.monotonic() - started, 0.5)
        metrics = client.request_metrics()
        self.assertEqual(len(metrics), 1)
        self.assertEqual(metrics[0]["attempts"], 1)
        self.assertIn("RequestDeadlineExceeded", metrics[0]["error"])

    def test_http_metrics_capture_content_type_size_and_final_url(self):
        client = self.price_patch.RetryingRequests(
            max_retries=0,
            backoff=0,
            timeout=1,
            total_timeout=1,
        )
        response = self.price_patch.HttpResponse(
            url="https://cdn.example.invalid/final",
            status_code=200,
            reason="OK",
            content=b'{"ok":true}',
            content_type="application/json; charset=utf-8",
        )
        with patch.object(client, "_get_once", return_value=response):
            self.assertIs(client.get("https://example.invalid/start"), response)

        metrics = client.request_metrics()
        self.assertEqual(metrics[0]["final_url"], response.url)
        self.assertEqual(metrics[0]["status_code"], 200)
        self.assertEqual(metrics[0]["content_type"], "application/json; charset=utf-8")
        self.assertEqual(metrics[0]["content_bytes"], len(response.content))

    def test_http_client_rejects_non_http_urls(self):
        client = self.price_patch.RetryingRequests(
            max_retries=0,
            timeout=0.1,
            total_timeout=0.1,
        )
        for url in (
            "file:///C:/Windows/win.ini",
            "ftp://example.invalid/data",
            "//example.invalid/no-scheme",
            "relative/path",
        ):
            with self.subTest(url=url):
                with self.assertRaisesRegex(ValueError, "unsupported HTTP URL scheme"):
                    client.get(url)

    def test_poe_ninja_403_is_retried_but_other_forbidden_responses_are_not(self):
        url = (
            "https://poe.ninja/poe2/api/economy/exchange/current/overview"
            "?league=Runes+of+Aldur&type=Currency"
        )
        client = self.price_patch.RetryingRequests(
            max_retries=1,
            backoff=0,
            timeout=1,
            total_timeout=2,
        )
        responses = [
            self.price_patch.HttpResponse(
                url=url,
                status_code=403,
                reason="Forbidden",
                content=b"",
            ),
            self.price_patch.HttpResponse(
                url=url,
                status_code=200,
                reason="OK",
                content=b"{}",
            ),
        ]
        with patch.object(client, "_get_once_with_deadline", side_effect=responses) as request:
            response = client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(request.call_count, 2)
        self.assertEqual(client.request_metrics()[0]["attempts"], 2)

        other = self.price_patch.RetryingRequests(
            max_retries=1,
            backoff=0,
            timeout=1,
            total_timeout=2,
        )
        forbidden = self.price_patch.HttpResponse(
            url="https://example.invalid/forbidden",
            status_code=403,
            reason="Forbidden",
            content=b"",
        )
        with patch.object(other, "_get_once_with_deadline", return_value=forbidden) as request:
            response = other.get(forbidden.url)

        self.assertEqual(response.status_code, 403)
        self.assertEqual(request.call_count, 1)

    def test_retry_after_header_controls_retry_delay(self):
        http_client = importlib.import_module("price_sources.http_client")
        url = "https://poe.ninja/poe2/api/data/index-state"
        client = self.price_patch.RetryingRequests(
            max_retries=1,
            backoff=0,
            timeout=1,
            total_timeout=5,
        )
        responses = [
            self.price_patch.HttpResponse(
                url=url,
                status_code=403,
                reason="Forbidden",
                content=b"",
                retry_after_seconds=2,
            ),
            self.price_patch.HttpResponse(
                url=url,
                status_code=200,
                reason="OK",
                content=b"{}",
            ),
        ]
        with patch.object(client, "_get_once_with_deadline", side_effect=responses):
            with patch.object(http_client.time, "sleep") as sleep:
                client.get(url)

        sleep.assert_called_once_with(2)

    def test_extreme_single_quote_falls_back_to_history(self):
        price, field = self.price_patch.poecurrency_item_price(
            {
                "item_name": "Kalandra's Mirror",
                "buy_avg": 1721.62962962963,
                "sell_avg": 0,
                "latest_buy1": 15000,
                "latest_sell1": 0,
            }
        )

        self.assertEqual(price, Decimal("1721.62962962963"))
        self.assertIn("history_fallback", field)

    def test_avg_price_is_fallback_when_latest_price_is_missing(self):
        price, field = self.price_patch.poecurrency_item_price(
            {
                "buy_avg": 1721.62962962963,
                "sell_avg": 0,
                "latest_buy1": 0,
                "latest_sell1": 0,
            }
        )

        self.assertEqual(price, Decimal("1721.62962962963"))
        self.assertEqual(field, "buy_avg_only_history_fallback")

    def test_latest_spread_keeps_conservative_side(self):
        price, field = self.price_patch.poecurrency_item_price(
            {
                "buy_avg": 76.6,
                "sell_avg": 65.9,
                "latest_buy1": 73,
                "latest_sell1": 9,
            }
        )

        self.assertEqual(price, Decimal("73"))
        self.assertEqual(field, "latest_buy1_only")

    def test_latest_spread_uses_average_reference_when_available(self):
        price, field = self.price_patch.poecurrency_item_price(
            {
                "buy_avg": 56.808571428571426,
                "sell_avg": 30.705238095238094,
                "latest_buy1": 2.6,
                "latest_sell1": 242,
                "currency_unit": "d",
            }
        )

        self.assertEqual(price.quantize(Decimal("0.0001")), Decimal("2.5084"))
        self.assertEqual(field, "geo_latest_buy1_latest_sell1")

    def test_latest_spread_falls_back_to_average_when_both_sides_are_far(self):
        price, field = self.price_patch.poecurrency_item_price(
            {
                "buy_avg": 56.808571428571426,
                "sell_avg": 30.705238095238094,
                "latest_buy1": 2.6,
                "latest_sell1": 2400,
                "currency_unit": "d",
            }
        )

        self.assertEqual(price.quantize(Decimal("0.0001")), Decimal("41.7651"))
        self.assertEqual(field, "geo_buy_avg_sell_avg_history_fallback")

    def test_poecurrency_summary_accepts_wrapped_response_and_field_aliases(self):
        class FakeClient:
            def get_json(self, _url):
                return {
                    "value": [
                        {
                            "name": "通货仓库",
                            "data": [
                                {
                                    "name": "神圣石",
                                    "latest_buy": 300,
                                    "latest_sell": 295,
                                    "unit": "e",
                                }
                            ],
                        }
                    ],
                    "Count": 1,
                }

        summary = self.price_patch.fetch_poecurrency_summary(
            FakeClient(), "https://example.invalid/summary"
        )

        self.assertEqual(summary[0]["category_label"], "通货仓库")
        self.assertEqual(summary[0]["items"][0]["item_name"], "神圣石")
        self.assertEqual(summary[0]["items"][0]["latest_buy1"], 300)
        self.assertEqual(summary[0]["items"][0]["latest_sell1"], 295)

    def test_collect_observations_accepts_wrapped_response(self):
        best = self.price_patch.collect_poecurrency_observations(
            {
                "value": [
                    {
                        "name": "通货仓库",
                        "data": [
                            {
                                "name": "神圣石",
                                "latest_buy": 300,
                                "unit": "e",
                            },
                            {
                                "name": "测试物品",
                                "latest_buy": 2,
                                "unit": "d",
                            },
                        ],
                    }
                ],
                "Count": 1,
            }
        )

        row = best[self.price_patch.poecurrency_api_id("测试物品")]
        self.assertEqual(row.price_exalted, Decimal("600"))
        self.assertIn("d_to_e@300", row.source_pair)

    def test_error_flag_uses_average_before_realtime_quotes(self):
        price, field = self.price_patch.poecurrency_item_price(
            {
                "buy_avg": 54,
                "sell_avg": 13,
                "latest_buy1": 2,
                "latest_sell1": 1,
                "prev_buy1": 247,
                "error": True,
                "error_info": "价格出现剧烈波动, 可能为OCR识别故障",
            }
        )

        self.assertEqual(price.quantize(Decimal("0.0001")), Decimal("26.4953"))
        self.assertEqual(field, "geo_buy_avg_sell_avg_history_fallback")

    def test_error_flag_falls_back_to_average(self):
        price, field = self.price_patch.poecurrency_item_price(
            {
                "buy_avg": 80,
                "sell_avg": 60,
                "latest_buy1": 1,
                "latest_sell1": 1,
                "error": True,
            }
        )

        self.assertEqual(price.quantize(Decimal("0.0001")), Decimal("69.2820"))
        self.assertEqual(field, "geo_buy_avg_sell_avg_history_fallback")

    def test_error_flag_falls_back_to_previous_buy_only_without_average(self):
        price, field = self.price_patch.poecurrency_item_price(
            {
                "buy_avg": 0,
                "sell_avg": 0,
                "latest_buy1": 2.3,
                "latest_sell1": 225,
                "prev_buy1": 240,
                "error": True,
            }
        )

        self.assertEqual(price, Decimal("240"))
        self.assertEqual(field, "prev_buy1_only_history_fallback")

    def test_nightmare_simulacrum_ocr_error_does_not_use_prev_buy(self):
        best = self.price_patch.collect_poecurrency_observations(
            [
                {
                    "category_label": "通货仓库",
                    "items": [
                        {
                            "item_name": "神圣石",
                            "latest_buy1": 316,
                            "latest_sell1": 314,
                            "currency_unit": "e",
                        }
                    ],
                },
                {
                    "category_label": "梦魇拟像",
                    "items": [
                        {
                            "item_name": "梦魇拟像",
                            "buy_avg": 38.84230769230769,
                            "sell_avg": 34.817692307692305,
                            "latest_buy1": 2.3,
                            "latest_sell1": 225,
                            "prev_buy1": 240,
                            "error": True,
                            "error_info": "价格出现剧烈波动, 可能为OCR识别故障",
                            "currency_unit": "d",
                        }
                    ],
                },
            ]
        )

        divine = self.price_patch.divine_price_exalted(best)
        self.price_patch.apply_display_prices(best, divine)
        row = best[self.price_patch.poecurrency_api_id("梦魇拟像")]

        self.assertEqual(divine, Decimal("316"))
        self.assertEqual(row.display_price, "2.27D")
        self.assertIn("sell_decimal_shift", row.quality_flags)
        self.assertNotIn("prev_buy1", row.source_pair)

    def test_divine_ratio_uses_latest_buy1(self):
        price, field = self.price_patch.poecurrency_divine_price(
            {
                "item_name": "神圣石",
                "buy_avg": 320,
                "sell_avg": 275,
                "latest_buy1": 279,
                "latest_sell1": 275,
            }
        )

        self.assertEqual(price, Decimal("279"))
        self.assertEqual(field, "latest_buy1_divine_ratio")

    def test_divine_ratio_falls_back_when_latest_buy_is_ocr_outlier(self):
        price, field = self.price_patch.poecurrency_divine_price(
            {
                "item_name": "神圣石",
                "buy_avg": 316,
                "sell_avg": 314,
                "latest_buy1": 31.6,
                "latest_sell1": 314,
                "prev_buy1": 322,
                "currency_unit": "e",
            }
        )

        self.assertEqual(price, Decimal("314"))
        self.assertEqual(field, "latest_sell1_only")

    def test_divine_ratio_uses_average_when_latest_buy_outlier_has_no_sell(self):
        price, field = self.price_patch.poecurrency_divine_price(
            {
                "item_name": "神圣石",
                "buy_avg": 316,
                "sell_avg": 314,
                "latest_buy1": 31.6,
                "latest_sell1": 0,
                "currency_unit": "e",
            }
        )

        self.assertEqual(price, Decimal("316"))
        self.assertEqual(field, "buy_avg_divine_ratio_history_fallback")

    def test_stale_error_can_still_extract_average_price(self):
        price, field = self.price_patch.poecurrency_item_price(
            {
                "buy_avg": 12,
                "sell_avg": 10,
                "latest_buy1": 0,
                "latest_sell1": 0,
                "error": True,
                "error_info": "数据已过时超过24h",
                "currency_unit": "e",
            }
        )

        self.assertEqual(price.quantize(Decimal("0.0001")), Decimal("10.9545"))
        self.assertEqual(field, "geo_buy_avg_sell_avg_history_fallback")

    def test_ocr_error_without_average_can_still_extract_previous_buy(self):
        price, field = self.price_patch.poecurrency_item_price(
            {
                "buy_avg": 0,
                "sell_avg": 0,
                "latest_buy1": 0,
                "latest_sell1": 0,
                "prev_buy1": 8,
                "error": True,
                "error_info": "价格出现剧烈波动, 可能为OCR识别故障",
                "currency_unit": "e",
            }
        )

        self.assertEqual(price, Decimal("8"))
        self.assertEqual(field, "prev_buy1_only_history_fallback")

    def test_ocr_error_without_any_price_is_skipped(self):
        best = self.price_patch.collect_poecurrency_observations(
            [
                {
                    "category_label": "通货仓库",
                    "items": [
                        {
                            "item_name": "神圣石",
                            "latest_buy1": 316,
                            "currency_unit": "e",
                        },
                        {
                            "item_name": "空价格测试",
                            "buy_avg": 0,
                            "sell_avg": 0,
                            "latest_buy1": 0,
                            "latest_sell1": 0,
                            "prev_buy1": 0,
                            "error": True,
                            "currency_unit": "e",
                        },
                    ],
                }
            ]
        )

        self.assertNotIn(self.price_patch.poecurrency_api_id("空价格测试"), best)

    def test_currency_unit_d_is_converted_to_exalted(self):
        best = self.price_patch.collect_poecurrency_observations(
            [
                {
                    "category_label": "通货仓库",
                    "items": [
                        {
                            "item_name": "神圣石",
                            "latest_buy1": 291,
                            "latest_sell1": 290,
                            "currency_unit": "e",
                        },
                        {
                            "item_name": "完美崇高石",
                            "latest_buy1": 4.5,
                            "latest_sell1": 0,
                            "currency_unit": "d",
                        },
                    ],
                }
            ]
        )

        row = best[self.price_patch.poecurrency_api_id("完美崇高石")]
        self.assertEqual(row.price_exalted, Decimal("1309.5"))
        self.assertIn("d_to_e@291", row.source_pair)

    def test_explicit_e_field_wins_over_display_unit(self):
        best = self.price_patch.collect_poecurrency_observations(
            [
                {
                    "category_label": "通货仓库",
                    "items": [
                        {
                            "item_name": "神圣石",
                            "latest_buy1": 291,
                            "currency_unit": "e",
                        },
                        {
                            "item_name": "测试物品",
                            "latest_buy1": 4.5,
                            "currency_unit": "d",
                            "display": "4.5D",
                            "e": 1234,
                        },
                    ],
                }
            ]
        )

        row = best[self.price_patch.poecurrency_api_id("测试物品")]
        self.assertEqual(row.price_exalted, Decimal("1234"))
        self.assertIn("e_api_exalted/e", row.source_pair)

    def test_international_difference_does_not_replace_domestic_price(self):
        primary = [
            {
                "metadata_path": "Metadata/Items/Currency/CurrencyMirror",
                "name": "卡兰德的魔镜",
                "price": "54.15D",
                "new_name": "",
                "en_name": "",
                "api_id": "cn:卡兰德的魔镜",
                "price_exalted": "15000",
                "source_pair": "poecurrency.top/通货仓库/latest_buy1_only",
            }
        ]
        fallback = [
            {
                "metadata_path": "Metadata/Items/Currency/CurrencyMirror",
                "name": "卡兰德的魔镜",
                "price": "4264.31D",
                "new_name": "",
                "en_name": "Mirror of Kalandra",
                "api_id": "mirror",
                "price_exalted": "1485969.32261415",
                "source_pair": "Mirror of Kalandra / Divine Orb",
            }
        ]

        rows, count = self.price_patch.annotate_high_value_reference_rows(
            primary=primary,
            fallback=fallback,
            primary_divine_exalted=Decimal("277"),
            fallback_divine_exalted=Decimal("348.46629697"),
            min_divine=Decimal("10"),
            max_ratio=Decimal("5"),
        )

        self.assertEqual(count, 1)
        self.assertEqual(rows[0]["price"], "54.15D")
        self.assertEqual(rows[0]["price_exalted"], "15000")
        self.assertIn("international_price_deviation=", rows[0]["source_pair"])

    def test_high_value_reference_keeps_close_cn_price(self):
        primary = [
            {
                "metadata_path": "Metadata/Items/Foo",
                "name": "普通高价物",
                "price": "20.00D",
                "new_name": "",
                "en_name": "",
                "api_id": "cn:普通高价物",
                "price_exalted": "5580",
                "source_pair": "poecurrency.top/foo",
            }
        ]
        fallback = [
            {
                "metadata_path": "Metadata/Items/Foo",
                "name": "普通高价物",
                "price": "24.00D",
                "new_name": "",
                "en_name": "Foo",
                "api_id": "foo",
                "price_exalted": "8363.19112728",
                "source_pair": "Foo / Divine Orb",
            }
        ]

        rows, count = self.price_patch.annotate_high_value_reference_rows(
            primary=primary,
            fallback=fallback,
            primary_divine_exalted=Decimal("279"),
            fallback_divine_exalted=Decimal("348.46629697"),
            min_divine=Decimal("10"),
            max_ratio=Decimal("5"),
        )

        self.assertEqual(count, 0)
        self.assertEqual(rows[0]["price"], "20.00D")

    def test_high_value_reference_requires_high_poe2scout_price(self):
        primary = [
            {
                "metadata_path": "Metadata/Items/LocalExpensive",
                "name": "国服偏贵物",
                "price": "14.00D",
                "new_name": "",
                "en_name": "",
                "api_id": "cn:国服偏贵物",
                "price_exalted": "3906",
                "source_pair": "poecurrency.top/foo",
            }
        ]
        fallback = [
            {
                "metadata_path": "Metadata/Items/LocalExpensive",
                "name": "国服偏贵物",
                "price": "2.00D",
                "new_name": "",
                "en_name": "Local Expensive",
                "api_id": "local-expensive",
                "price_exalted": "696.93259394",
                "source_pair": "Local Expensive / Divine Orb",
            }
        ]

        rows, count = self.price_patch.annotate_high_value_reference_rows(
            primary=primary,
            fallback=fallback,
            primary_divine_exalted=Decimal("279"),
            fallback_divine_exalted=Decimal("348.46629697"),
            min_divine=Decimal("10"),
            max_ratio=Decimal("5"),
        )

        self.assertEqual(count, 0)
        self.assertEqual(rows[0]["price"], "14.00D")

    def test_parse_poe2db_economy_prices_pair_us_and_cn_rows(self):
        us_html = """
        <table><tbody>
        <tr><td><a href="Economy_divine">Divine Orb</a><a href="Divine_Orb" class="border p-1">Wiki</a></td>
        <td>9.93 <a href="Economy_chaos"></a> 1 <a href="Economy_divine"></a></td><td></td><td>4,913,645</td></tr>
        <tr><td><a href="Economy_exalted">Exalted Orb</a><a href="Exalted_Orb" class="border p-1">Wiki</a></td>
        <td>1 <a href="Economy_divine"></a> 393 <a href="Economy_exalted"></a></td><td></td><td>542,073,655</td></tr>
        <tr><td><a href="Economy_mirror">Mirror of Kalandra</a><a href="Mirror_of_Kalandra" class="border p-1">Wiki</a></td>
        <td>4656 <a href="Economy_divine"></a> 1 <a href="Economy_mirror"></a></td><td></td><td>995</td></tr>
        </tbody></table>
        """
        cn_html = us_html.replace("Divine Orb", "神圣石").replace(
            "Exalted Orb", "崇高石"
        ).replace("Mirror of Kalandra", "卡兰德的魔镜")

        class FakeClient:
            def __init__(self):
                self.calls = 0

            def get(self, _url):
                self.calls += 1
                text = us_html if self.calls == 1 else cn_html
                return type("Response", (), {"text": text})()

        raw, best = self.price_patch.build_poe2db_economy_prices(
            FakeClient(),
            "https://poe2db.tw/us/Economy",
            "https://poe2db.tw/cn/Economy",
        )

        self.assertEqual(raw["matched_rows"], 3)
        self.assertEqual(best["divine"].price_exalted, Decimal("393"))
        self.assertEqual(best["exalted"].price_exalted, Decimal("1"))
        self.assertEqual(best["poe2db:mirror"].en_name, "卡兰德的魔镜")
        self.assertEqual(best["poe2db:mirror"].price_exalted, Decimal("1829808"))

    def test_parse_poe2db_current_cn_single_link_rows(self):
        fixture = (FIXTURES_DIR / "poe2db_cn_single_link_rows.html").read_text(
            encoding="utf-8"
        )

        rows = self.price_patch.parse_poe2db_economy_rows(fixture)

        self.assertEqual(
            set(rows),
            {
                "liquid-verisium",
                "kopecs-orb-of-sacrifice",
                "yuguls-orb-of-sacrifice",
                "kamasas-orb-of-sacrifice",
                "yaomacs-orb-of-sacrifice",
            },
        )
        self.assertEqual(rows["liquid-verisium"].left_key, "divine")
        self.assertEqual(rows["liquid-verisium"].left_qty, Decimal("1"))
        self.assertEqual(rows["liquid-verisium"].right_qty, Decimal("12.9"))
        self.assertEqual(rows["kopecs-orb-of-sacrifice"].left_key, "divine")
        self.assertEqual(rows["yuguls-orb-of-sacrifice"].left_key, "exalted")
        self.assertEqual(rows["yuguls-orb-of-sacrifice"].left_qty, Decimal("16.6"))
        self.assertEqual(rows["kamasas-orb-of-sacrifice"].left_qty, Decimal("62.5"))
        self.assertEqual(rows["yaomacs-orb-of-sacrifice"].left_qty, Decimal("35.4"))

    def test_poe2db_single_link_rows_reject_ambiguous_values(self):
        invalid_value_cells = {
            "non_reference_link": '1 <a href="Economy_chaos"></a> 2 sample-item',
            "zero_quantity": '0 <a href="Economy_divine"></a> 2 sample-item',
            "negative_quantity": '-1 <a href="Economy_divine"></a> 2 sample-item',
            "extra_quantity": '1 <a href="Economy_divine"></a> 2 sample-item 3',
            "mismatched_slug": '1 <a href="Economy_divine"></a> 2 another-item',
        }
        for label, value_cell in invalid_value_cells.items():
            with self.subTest(label=label):
                fixture = f"""
                <table><tbody><tr>
                <td><a href="Economy_sample-item">Sample Item</a></td>
                <td>{value_cell}</td><td></td><td>10</td>
                </tr></tbody></table>
                """
                self.assertEqual(
                    self.price_patch.parse_poe2db_economy_rows(fixture),
                    {},
                )

    def test_poe2db_economy_prices_fetch_all_category_pages(self):
        nav = """
        <nav>
        <a href="Economy_Currency">Currency</a>
        <a href="Economy_Fragments">Fragments</a>
        <a href="Economy_mirror">Mirror of Kalandra</a>
        </nav>
        """
        us_currency_html = nav + """
        <table><tbody>
        <tr><td><a href="Economy_divine">Divine Orb</a><a href="Divine_Orb" class="border p-1">Wiki</a></td>
        <td>9.93 <a href="Economy_chaos"></a> 1 <a href="Economy_divine"></a></td><td></td><td>4,913,645</td></tr>
        <tr><td><a href="Economy_exalted">Exalted Orb</a><a href="Exalted_Orb" class="border p-1">Wiki</a></td>
        <td>1 <a href="Economy_divine"></a> 393 <a href="Economy_exalted"></a></td><td></td><td>542,073,655</td></tr>
        </tbody></table>
        """
        us_fragments_html = """
        <table><tbody>
        <tr><td><a href="Economy_ritual-audience">An Audience with the King</a><a href="Ritual_Audience" class="border p-1">Wiki</a></td>
        <td>5 <a href="Economy_divine"></a> 1 <a href="Economy_ritual-audience"></a></td><td></td><td>10</td></tr>
        </tbody></table>
        """
        cn_currency_html = us_currency_html.replace("Divine Orb", "CN Divine").replace(
            "Exalted Orb", "CN Exalted"
        )
        cn_fragments_html = us_fragments_html.replace(
            "An Audience with the King", "CN Audience"
        )

        class FakeClient:
            def __init__(self):
                self.responses = {
                    "https://poe2db.tw/Economy": us_currency_html,
                    "https://poe2db.tw/cn/Economy": cn_currency_html,
                    "https://poe2db.tw/Economy_Fragments": us_fragments_html,
                    "https://poe2db.tw/cn/Economy_Fragments": cn_fragments_html,
                }
                self.urls: list[str] = []

            def get(self, url):
                self.urls.append(url)
                return type("Response", (), {"text": self.responses[url]})()

        client = FakeClient()
        raw, best = self.price_patch.build_poe2db_economy_prices(
            client,
            "https://poe2db.tw/Economy",
            "https://poe2db.tw/cn/Economy",
        )

        self.assertEqual(raw["category_pages"], ["Economy_Currency", "Economy_Fragments"])
        self.assertEqual(raw["us_rows"], 3)
        self.assertEqual(raw["matched_rows"], 3)
        self.assertIn("https://poe2db.tw/Economy_Fragments", client.urls)
        self.assertIn("https://poe2db.tw/cn/Economy_Fragments", client.urls)
        self.assertIn("poe2db:ritual-audience", best)
        self.assertEqual(best["poe2db:ritual-audience"].en_name, "CN Audience")
        self.assertEqual(best["poe2db:ritual-audience"].price_exalted, Decimal("1965"))

    def test_poe2db_economy_prices_keep_healthy_rows_when_optional_category_fails(self):
        nav = """
        <nav>
        <a href="Economy_Currency">Currency</a>
        <a href="Economy_Fragments">Fragments</a>
        </nav>
        """
        currency_html = nav + """
        <table><tbody>
        <tr><td><a href="Economy_divine">Divine Orb</a><a href="Divine_Orb" class="border p-1">Wiki</a></td>
        <td>9.93 <a href="Economy_chaos"></a> 1 <a href="Economy_divine"></a></td><td></td><td>4,913,645</td></tr>
        <tr><td><a href="Economy_exalted">Exalted Orb</a><a href="Exalted_Orb" class="border p-1">Wiki</a></td>
        <td>1 <a href="Economy_divine"></a> 393 <a href="Economy_exalted"></a></td><td></td><td>542,073,655</td></tr>
        </tbody></table>
        """

        class FakeClient:
            def get(self, url):
                if url in {"https://poe2db.tw/Economy", "https://poe2db.tw/cn/Economy"}:
                    return type("Response", (), {"text": currency_html})()
                raise RuntimeError("blocked")

        args = type(
            "Args",
            (),
            {
                "poe2db_economy_us_url": "https://poe2db.tw/Economy",
                "poe2db_economy_cn_url": "https://poe2db.tw/cn/Economy",
            },
        )()
        result = self.price_patch.fetch_price_source(
            "poe2db-economy", FakeClient(), args, include_uniques=False
        )

        self.assertEqual(result.status, "partial")
        self.assertIn("Economy_Fragments", result.warning)
        self.assertIn("divine", result.prices)
        self.assertIn("exalted", result.prices)
        self.assertEqual(result.raw["health_state"], "partial")
        self.assertEqual(
            result.raw["discovered_categories"],
            ["Economy_Currency", "Economy_Fragments"],
        )
        self.assertEqual(
            result.raw["enabled_categories"],
            ["Economy_Currency", "Economy_Fragments"],
        )
        self.assertEqual(result.raw["failed_categories"], ["Economy_Fragments"])

    def test_poe2db_economy_prices_fail_when_currency_category_is_empty(self):
        nav_only = """
        <nav>
        <a href="Economy_Currency">Currency</a>
        <a href="Economy_Fragments">Fragments</a>
        </nav>
        <table><tbody></tbody></table>
        """
        fragments_html = """
        <table><tbody>
        <tr><td><a href="Economy_ritual-audience">An Audience with the King</a></td>
        <td>5 <a href="Economy_divine"></a> 1 <a href="Economy_ritual-audience"></a></td><td></td><td>10</td></tr>
        </tbody></table>
        """

        class FakeClient:
            def get(self, url):
                text = nav_only if url.endswith("/Economy") else fragments_html
                return type("Response", (), {"text": text})()

        with self.assertRaisesRegex(ValueError, "core category Economy_Currency"):
            self.price_patch.build_poe2db_economy_prices(
                FakeClient(),
                "https://poe2db.tw/Economy",
                "https://poe2db.tw/cn/Economy",
            )

    def test_parse_poe_ninja_currency_prices(self):
        class FakeClient:
            def get_json(self, url):
                self.urls.append(url)
                if "type=Currency" in url:
                    return {
                        "core": {
                            "items": [
                                {"id": "divine", "name": "Divine Orb", "category": "Currency"},
                                {"id": "exalted", "name": "Exalted Orb", "category": "Currency"},
                            ],
                            "rates": {"exalted": 400},
                        },
                        "lines": [
                            {"id": "divine", "primaryValue": 1, "volumePrimaryValue": 100},
                            {"id": "exalted", "primaryValue": 0.0025, "volumePrimaryValue": 100},
                            {"id": "mirror", "primaryValue": 4500, "volumePrimaryValue": 2},
                        ],
                        "items": [
                            {"id": "mirror", "name": "Mirror of Kalandra", "category": "Currency"}
                        ],
                    }
                if "type=Runes" in url:
                    return {
                        "core": {"items": [], "rates": {"exalted": 400}},
                        "lines": [{"id": "adept-rune", "primaryValue": 0.01}],
                        "items": [{"id": "adept-rune", "name": "Adept Rune", "category": "Runes"}],
                    }
                if "type=UniqueWeapons" in url:
                    return {
                        "core": {"rates": {"exalted": 400}},
                        "lines": [
                            {
                                "detailsId": "bluetongue-shortsword",
                                "name": "Bluetongue",
                                "primaryValue": 2,
                                "listingCount": 10,
                            }
                        ],
                    }
                raise AssertionError(f"unexpected URL: {url}")

            def __init__(self):
                self.urls: list[str] = []

        client = FakeClient()
        with patch.object(self.price_patch, "POE_NINJA_EXCHANGE_TYPES", ("Currency", "Runes")), patch.object(
            self.price_patch, "POE_NINJA_ITEM_TYPES", ("UniqueWeapons",)
        ):
            raw, best = self.price_patch.build_poe_ninja_currency_prices(
                client,
                "https://poe.ninja/poe2/economy/runesofaldur/currency",
                "https://poe.ninja/poe2/api/economy/exchange/current/overview",
                "Runes of Aldur",
                "https://poe.ninja/poe2/api/economy/stash/current/item/overview",
            )

        self.assertEqual(raw["source"], "poe-ninja")
        self.assertEqual(raw["category_count"], 3)
        self.assertEqual(raw["lines"], 5)
        self.assertEqual(best["divine"].price_exalted, Decimal("400"))
        self.assertEqual(best["exalted"].price_exalted, Decimal("1"))
        self.assertEqual(best["mirror"].en_name, "Mirror of Kalandra")
        self.assertEqual(best["mirror"].price_exalted, Decimal("1800000"))
        self.assertEqual(best["adept-rune"].price_exalted, Decimal("4.00"))
        self.assertEqual(best["unique:bluetongueshortsword"].price_exalted, Decimal("800"))
        self.assertTrue(any("type=Runes" in url for url in client.urls))
        self.assertTrue(any("type=UniqueWeapons" in url for url in client.urls))

    def test_poe_ninja_unique_armours_use_declared_exalted_unit_and_runtime_league(self):
        class FakeClient:
            def __init__(self):
                self.urls = []

            def get_json(self, url):
                self.urls.append(url)
                if "type=Currency" in url:
                    return {
                        "core": {"rates": {"exalted": 400}},
                        "lines": [{"id": "divine", "primaryValue": 1}],
                        "items": [{"id": "divine", "name": "Divine Orb", "category": "Currency"}],
                    }
                if "type=UniqueArmours" in url:
                    return {
                        "core": {"primary": "exalted", "secondary": "divine", "rates": {}},
                        "lines": [
                            {
                                "detailsId": "test-armour-low-volume",
                                "name": "Test Armour",
                                "baseType": "Iron Mantle",
                                "primaryValue": 29.3,
                                "listingCount": 1,
                                "corrupted": False,
                            },
                            {
                                "detailsId": "test-armour-high-volume",
                                "name": "Test Armour",
                                "baseType": "Steel Mantle",
                                "primaryValue": 31,
                                "listingCount": 4,
                                "corrupted": False,
                            },
                            {
                                "detailsId": "corrupted-armour",
                                "name": "Corrupted Armour",
                                "primaryValue": 2,
                                "listingCount": 20,
                                "corrupted": True,
                            },
                            {
                                "detailsId": "empty-armour",
                                "name": "Empty Armour",
                                "primaryValue": 0,
                                "listingCount": 0,
                                "corrupted": False,
                            },
                            {
                                "detailsId": "missing-count-armour",
                                "name": "Missing Count Armour",
                                "primaryValue": 4,
                                "corrupted": False,
                            },
                        ],
                    }
                raise AssertionError(f"unexpected URL: {url}")

        client = FakeClient()
        with patch.object(self.price_patch, "POE_NINJA_EXCHANGE_TYPES", ("Currency",)), patch.object(
            self.price_patch, "POE_NINJA_ITEM_TYPES", ("UniqueArmours",)
        ):
            raw, best = self.price_patch.build_poe_ninja_currency_prices(
                client,
                "https://poe.ninja/poe2/economy/runesofaldur/currency",
                "https://poe.ninja/poe2/api/economy/exchange/current/overview",
                "Forbidden Rites",
                "https://poe.ninja/poe2/api/economy/stash/current/item/overview",
                "https://poe.ninja/poe2/economy/forbiddenrites/unique-armours",
            )

        unique_url = next(url for url in client.urls if "type=UniqueArmours" in url)
        self.assertIn("league=Forbidden+Rites", unique_url)
        self.assertEqual(best["unique:testarmourhighvolume"].price_exalted, Decimal("31"))
        self.assertNotIn("unique:corruptedarmour", best)
        self.assertNotIn("unique:emptyarmour", best)
        self.assertNotIn("unique:missingcountarmour", best)
        self.assertEqual(raw["unique_armours_page_url"], "https://poe.ninja/poe2/economy/forbiddenrites/unique-armours")
        unique_stat = next(stat for stat in raw["category_stats"] if stat["type"] == "UniqueArmours")
        self.assertEqual(unique_stat["primary_unit"], "exalted")

    def test_poe_ninja_unique_armours_override_scout_same_name_during_merge(self):
        scout = self.price_patch.PriceSourceResult(
            source="poe2scout",
            prices={
                "unique:scout": self.price_patch.PriceObservation(
                    api_id="unique:scout",
                    en_name="Test Armour",
                    category="unique:armour",
                    price_exalted=Decimal("5"),
                    value_traded=Decimal("10"),
                    source_pair="poe2scout",
                )
            },
        )
        ninja = self.price_patch.PriceSourceResult(
            source="poe-ninja",
            prices={
                "unique:ninja": self.price_patch.PriceObservation(
                    api_id="unique:ninja",
                    en_name="Test Armour",
                    category="unique:UniqueArmours",
                    price_exalted=Decimal("31"),
                    value_traded=Decimal("4"),
                    source_pair="poe.ninja/UniqueArmours",
                )
            },
        )

        merged = self.price_patch.merge_price_source_results([scout, ninja])

        self.assertEqual(merged["unique:ninja"].price_exalted, Decimal("31"))
        self.assertNotIn("unique:scout", merged)

    def test_poe_ninja_keeps_core_prices_when_optional_category_fails(self):
        class FakeClient:
            def get_json(self, url):
                if "type=Currency" in url:
                    return {
                        "core": {
                            "items": [
                                {"id": "divine", "name": "Divine Orb"},
                                {"id": "exalted", "name": "Exalted Orb"},
                            ],
                            "rates": {"exalted": 400},
                        },
                        "lines": [{"id": "divine", "primaryValue": 1}],
                    }
                raise RuntimeError("optional endpoint blocked")

        with patch.object(
            self.price_patch, "POE_NINJA_EXCHANGE_TYPES", ("Currency", "Runes")
        ), patch.object(self.price_patch, "POE_NINJA_ITEM_TYPES", ()):
            raw, best = self.price_patch.build_poe_ninja_currency_prices(
                FakeClient(),
                "https://poe.ninja/poe2/economy/runesofaldur/currency",
                "https://poe.ninja/poe2/api/economy/exchange/current/overview",
                "Runes of Aldur",
            )

        self.assertEqual(raw["status"], "partial")
        self.assertEqual(raw["failed_categories"], ["exchange:Runes"])
        self.assertEqual(raw["healthy_categories"], ["exchange:Currency"])
        self.assertEqual(best["divine"].price_exalted, Decimal("400"))

    def test_poe_ninja_core_category_failure_is_fatal(self):
        class FakeClient:
            def get_json(self, _url):
                raise RuntimeError("core endpoint blocked")

        with patch.object(
            self.price_patch, "POE_NINJA_EXCHANGE_TYPES", ("Currency",)
        ), patch.object(self.price_patch, "POE_NINJA_ITEM_TYPES", ()):
            with self.assertRaisesRegex(ValueError, "core category Currency"):
                self.price_patch.build_poe_ninja_currency_prices(
                    FakeClient(),
                    "https://poe.ninja/poe2/economy/runesofaldur/currency",
                    "https://poe.ninja/poe2/api/economy/exchange/current/overview",
                    "Runes of Aldur",
                )

    def test_poe_ninja_malformed_optional_rows_are_partial(self):
        class FakeClient:
            def get_json(self, url):
                if "type=Currency" in url:
                    return {
                        "core": {
                            "items": [
                                {"id": "divine", "name": "Divine Orb"},
                                {"id": "exalted", "name": "Exalted Orb"},
                            ],
                            "rates": {"exalted": 400},
                        },
                        "lines": [{"id": "divine", "primaryValue": 1}],
                    }
                return {"core": {}, "lines": ["bad-row"], "items": []}

        with patch.object(
            self.price_patch, "POE_NINJA_EXCHANGE_TYPES", ("Currency", "Runes")
        ), patch.object(self.price_patch, "POE_NINJA_ITEM_TYPES", ()):
            raw, best = self.price_patch.build_poe_ninja_currency_prices(
                FakeClient(),
                "https://poe.ninja/poe2/economy/runesofaldur/currency",
                "https://poe.ninja/poe2/api/economy/exchange/current/overview",
                "Runes of Aldur",
            )

        self.assertEqual(raw["status"], "partial")
        self.assertEqual(raw["failed_categories"], ["exchange:Runes"])
        self.assertIn("divine", best)

    def test_fetch_unique_category_items_reads_all_pages(self):
        class FakeClient:
            def __init__(self):
                self.urls: list[str] = []

            def get_json(self, url):
                self.urls.append(url)
                if "&Page=1&" in url:
                    return {"Items": [{"Name": "one"}], "Pages": 2, "Total": 2}
                if "&Page=2&" in url:
                    return {"Items": [{"Name": "two"}], "Pages": 2, "Total": 2}
                raise AssertionError(f"unexpected URL: {url}")

        client = FakeClient()
        items = self.price_patch.fetch_unique_category_items(
            client,
            "https://api.poe2scout.com",
            "runes",
            "armour",
            per_page=1,
        )

        self.assertEqual([item["Name"] for item in items], ["one", "two"])
        self.assertTrue(any("Page=1" in url for url in client.urls))
        self.assertTrue(any("Page=2" in url for url in client.urls))

    def test_scout_unique_category_failure_keeps_other_categories(self):
        categories = [
            {"ApiId": "armour", "Label": "Armour", "_fetch_status": "ok"},
            {
                "ApiId": "weapon",
                "Label": "Weapon",
                "_fetch_status": "failed",
                "_fetch_error": "RuntimeError: blocked",
            },
        ]
        scout_payload = {
            "exchange_snapshot": {"Epoch": 1783656000},
            "reference_currencies": [
                {"ApiId": "divine", "Text": "Divine Orb", "RelativePrice": 400},
                {"ApiId": "exalted", "Text": "Exalted Orb", "RelativePrice": 1},
            ],
            "snapshot_pairs": [],
        }
        with patch.object(
            self.price_patch, "fetch_scout_data", return_value=scout_payload
        ), patch.object(
            self.price_patch,
            "fetch_unique_items",
            return_value=(categories, []),
        ):
            raw, best, returned_categories, _items = self.price_patch.build_scout_prices(
                object(),
                "https://api.poe2scout.com",
                "runes",
                include_uniques=True,
                max_workers=2,
            )

        self.assertEqual(raw["status"], "partial")
        self.assertEqual(raw["failed_unique_categories"], ["weapon"])
        self.assertEqual(raw["healthy_unique_categories"], ["armour"])
        self.assertEqual(returned_categories, categories)
        self.assertIn("divine", best)

    def test_scout_unique_category_rejects_non_object_items(self):
        class FakeClient:
            def get_json(self, _url):
                return {"Items": {"unexpected": "object"}, "Pages": 1}

        with self.assertRaisesRegex(ValueError, "array of objects"):
            self.price_patch.fetch_unique_category_items(
                FakeClient(),
                "https://api.poe2scout.com",
                "runes",
                "armour",
            )

    def test_poecurrency_cn_can_use_localized_baseitems_without_english_pairs(self):
        pairs = [
            self.price_patch.BaseItemPair(
                "Metadata/Items/Currency/CurrencyMirror",
                "",
                "卡兰德的魔镜",
            )
        ]
        prices = {
            "poe2db:mirror": self.price_patch.PriceObservation(
                api_id="poe2db:mirror",
                en_name="卡兰德的魔镜",
                category="poe2db-economy",
                price_exalted=Decimal("1830408"),
                value_traded=Decimal("995"),
                source_pair="Poe2DB Economy/Mirror of Kalandra",
                display_price="4656.00D",
            )
        }

        rows, missing = self.price_patch.match_cn_prices_to_base_items(prices, pairs)

        self.assertEqual(missing, [])
        self.assertEqual(rows[0]["metadata_path"], "Metadata/Items/Currency/CurrencyMirror")
        self.assertEqual(rows[0]["price"], "4656.00D")

    def test_patch_scope_currency_keeps_clean_words_entry(self):
        with TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            (out_dir / "tc_words.datc64").write_bytes(b"clean words")
            calls = {"base": 0, "words": 0}

            def fake_run_patch_builder(**kwargs):
                calls["base"] += 1
                with zipfile.ZipFile(kwargs["output_zip"], "w") as zf:
                    zf.writestr("data/balance/baseitemtypes.datc64", b"base")

            def fake_patch_unique_word_prices(**kwargs):
                calls["words"] += 1
                return 1, [], []

            with patch.object(self.price_patch, "load_base_item_pairs", return_value=[]), patch.object(
                self.price_patch,
                "build_scout_prices",
                return_value=({"exchange_snapshot": {}}, self.minimal_price_map(), [], []),
            ), patch.object(self.price_patch, "divine_price_exalted", return_value=Decimal("100")), patch.object(
                self.price_patch, "apply_display_prices", return_value=None
            ), patch.object(
                self.price_patch, "match_prices_to_base_items", return_value=([], [])
            ), patch.object(
                self.price_patch, "load_unique_names", return_value={"x": object()}
            ), patch.object(
                self.price_patch, "run_patch_builder", side_effect=fake_run_patch_builder
            ), patch.object(
                self.price_patch, "patch_unique_word_prices", side_effect=fake_patch_unique_word_prices
            ):
                rc = self.price_patch.main(
                    [
                        "--patch-scope",
                        "currency",
                        "--fallback-price-sources",
                        "none",
                        "--out-dir",
                        str(out_dir),
                        "--output-zip",
                        str(out_dir / "patch.zip"),
                        "--en-baseitems",
                        str(out_dir / "en.datc64"),
                        "--tc-baseitems",
                        str(out_dir / "tc.datc64"),
                        "--en-words",
                        str(out_dir / "en_words.datc64"),
                        "--tc-words",
                        str(out_dir / "tc_words.datc64"),
                        "--unique-gold-prices",
                        str(out_dir / "unique.datc64"),
                        "--game-path",
                        "data/balance/baseitemtypes.datc64",
                        "--words-game-path",
                        "data/balance/words.datc64",
                    ]
                )

            self.assertEqual(rc, 0)
            self.assertEqual(calls, {"base": 1, "words": 0})
            with zipfile.ZipFile(out_dir / "patch.zip", "r") as zf:
                self.assertEqual(zf.read("data/balance/words.datc64"), b"clean words")

    def test_patch_scope_uniques_cleans_base_item_price_entry(self):
        with TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            for name in ("en_words.datc64", "tc_words.datc64", "unique.datc64"):
                (out_dir / name).write_bytes(b"data")
            (out_dir / "tc.datc64").write_bytes(b"clean baseitems")
            calls = {"base": 0, "words": 0}

            def fake_run_patch_builder(**kwargs):
                calls["base"] += 1
                with zipfile.ZipFile(kwargs["output_zip"], "w") as zf:
                    zf.writestr("data/balance/baseitemtypes.datc64", b"cleaned baseitems")

            def fake_patch_unique_word_prices(**kwargs):
                calls["words"] += 1
                kwargs["patched_words"].write_bytes(b"words")
                return 1, [{"status": "patched"}], []

            with patch.object(self.price_patch, "load_base_item_pairs", return_value=[]), patch.object(
                self.price_patch,
                "build_scout_prices",
                return_value=({"exchange_snapshot": {}}, self.minimal_price_map(), [], []),
            ), patch.object(self.price_patch, "divine_price_exalted", return_value=Decimal("100")), patch.object(
                self.price_patch, "apply_display_prices", return_value=None
            ), patch.object(
                self.price_patch, "match_prices_to_base_items", return_value=([{"api_id": "a", "en_name": "A"}], [])
            ), patch.object(
                self.price_patch, "load_unique_names", return_value={"x": object()}
            ), patch.object(
                self.price_patch, "run_patch_builder", side_effect=fake_run_patch_builder
            ), patch.object(
                self.price_patch, "patch_unique_word_prices", side_effect=fake_patch_unique_word_prices
            ):
                rc = self.price_patch.main(
                    [
                        "--patch-scope",
                        "uniques",
                        "--fallback-price-sources",
                        "none",
                        "--out-dir",
                        str(out_dir),
                        "--output-zip",
                        str(out_dir / "patch.zip"),
                        "--en-baseitems",
                        str(out_dir / "en.datc64"),
                        "--tc-baseitems",
                        str(out_dir / "tc.datc64"),
                        "--en-words",
                        str(out_dir / "en_words.datc64"),
                        "--tc-words",
                        str(out_dir / "tc_words.datc64"),
                        "--unique-gold-prices",
                        str(out_dir / "unique.datc64"),
                        "--game-path",
                        "data/balance/baseitemtypes.datc64",
                        "--words-game-path",
                        "data/balance/words.datc64",
                    ]
                )

            self.assertEqual(rc, 0)
            self.assertEqual(calls, {"base": 1, "words": 1})
            with zipfile.ZipFile(out_dir / "patch.zip", "r") as zf:
                self.assertEqual(
                    zf.read("data/balance/baseitemtypes.datc64"), b"cleaned baseitems"
                )
                self.assertEqual(zf.read("data/balance/words.datc64"), b"words")

    def test_patch_scope_none_cleans_without_fetching_prices(self):
        with TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            (out_dir / "tc.datc64").write_bytes(b"current baseitems")
            (out_dir / "tc_words.datc64").write_bytes(b"current words")
            calls = {"base": 0, "fetch": 0}

            def fake_run_patch_builder(**kwargs):
                calls["base"] += 1
                with zipfile.ZipFile(kwargs["output_zip"], "w") as zf:
                    zf.writestr("data/balance/baseitemtypes.datc64", b"cleaned baseitems")

            def fake_fetch(*_args, **_kwargs):
                calls["fetch"] += 1
                return {}, {}, [], []

            with patch.object(self.price_patch, "build_scout_prices", side_effect=fake_fetch), patch.object(
                self.price_patch, "fetch_poecurrency_summary", side_effect=AssertionError("should not fetch")
            ), patch.object(
                self.price_patch, "run_patch_builder", side_effect=fake_run_patch_builder
            ), patch.object(
                self.price_patch, "clean_word_price_labels_file", return_value=[]
            ):
                rc = self.price_patch.main(
                    [
                        "--patch-scope",
                        "none",
                        "--no-tablet-prices",
                        "--no-tablet-affixes",
                        "--fallback-price-sources",
                        "none",
                        "--out-dir",
                        str(out_dir),
                        "--output-zip",
                        str(out_dir / "patch.zip"),
                        "--en-baseitems",
                        str(out_dir / "en.datc64"),
                        "--tc-baseitems",
                        str(out_dir / "tc.datc64"),
                        "--tc-words",
                        str(out_dir / "tc_words.datc64"),
                        "--game-path",
                        "data/balance/baseitemtypes.datc64",
                        "--words-game-path",
                        "data/balance/words.datc64",
                    ]
                )

            self.assertEqual(rc, 0)
            self.assertEqual(calls, {"base": 1, "fetch": 0})
            with zipfile.ZipFile(out_dir / "patch.zip", "r") as zf:
                self.assertEqual(
                    zf.read("data/balance/baseitemtypes.datc64"), b"cleaned baseitems"
                )
                self.assertEqual(zf.read("data/balance/words.datc64"), b"current words")

    def test_cn_reference_source_failure_continues_with_primary_prices(self):
        summary = [
            {
                "category_label": "通货仓库",
                "items": [
                    {
                        "item_name": "神圣石",
                        "latest_buy1": 300,
                        "latest_sell1": 300,
                        "currency_unit": "e",
                    },
                    {
                        "item_name": "测试物品",
                        "latest_buy1": 2,
                        "latest_sell1": 2,
                        "currency_unit": "d",
                    },
                ],
            }
        ]

        for source, function_name, error_file in (
            ("poe2scout", "build_scout_prices", "poe2scout_fallback_error.json"),
            ("none", "build_scout_prices", ""),
            (
                "poe2db-economy",
                "build_poe2db_economy_prices",
                "poe2db_economy_fallback_error.json",
            ),
        ):
            with self.subTest(source=source), TemporaryDirectory() as tmp:
                out_dir = Path(tmp)
                tc_baseitems = out_dir / "tc.datc64"
                tc_baseitems.write_bytes(b"baseitems")

                with patch.object(
                    self.price_patch, "load_localized_base_item_pairs", return_value=[]
                ), patch.object(
                    self.price_patch, "fetch_poecurrency_summary", return_value=summary
                ), patch.object(
                    self.price_patch, function_name, side_effect=RuntimeError("blocked")
                ), patch.object(
                    self.price_patch, "resolve_current_leagues", side_effect=AssertionError("Unexpected rediscovery")
                ):
                    rc = self.price_patch.main(
                        [
                            "--price-source",
                            "poecurrency-cn",
                            "--cn-reference-source",
                            source,
                            "--resolved-leagues",
                            "--league",
                            "pinned-id" if source == "poe2scout" else "",
                            "--patch-scope",
                            "currency",
                            "--fallback-price-sources",
                            "none",
                            "--no-build-patch",
                            "--no-uniques",
                            "--out-dir",
                            str(out_dir),
                            "--en-baseitems",
                            str(out_dir / "missing_en.datc64"),
                            "--tc-baseitems",
                            str(tc_baseitems),
                        ]
                    )

                self.assertEqual(rc, 0)
                summary_json = json.loads((out_dir / "summary.json").read_text(encoding="utf-8"))
                self.assertEqual(summary_json["league_selection_source"], "resolved")
                if source == "none":
                    self.assertEqual(summary_json["cn_reference_status"], "disabled")
                    self.assertEqual(summary_json["cn_reference_warnings"], [])
                    continue
                self.assertEqual(summary_json["cn_reference_status"], "failed")
                self.assertEqual(len(summary_json["cn_reference_warnings"]), 1)
                self.assertIn(source, summary_json["cn_reference_warnings"][0])
                self.assertTrue((out_dir / error_file).exists())

    def test_explicit_scout_international_primary_failure_uses_poe_ninja_fallback(self):
        pairs = [
            self.price_patch.BaseItemPair(
                "Metadata/Items/Currency/CurrencyMirror",
                "Mirror of Kalandra",
                "卡兰德的魔镜",
            )
        ]
        fallback_prices = {
            "divine": self.price_patch.PriceObservation(
                api_id="divine",
                en_name="Divine Orb",
                category="currency",
                price_exalted=Decimal("400"),
                value_traded=Decimal("0"),
                source_pair="poe.ninja/core/rates",
            ),
            "exalted": self.price_patch.PriceObservation(
                api_id="exalted",
                en_name="Exalted Orb",
                category="currency",
                price_exalted=Decimal("1"),
                value_traded=Decimal("0"),
                source_pair="poe.ninja/core/rates",
            ),
            "mirror": self.price_patch.PriceObservation(
                api_id="mirror",
                en_name="Mirror of Kalandra",
                category="currency",
                price_exalted=Decimal("1800000"),
                value_traded=Decimal("2"),
                source_pair="poe.ninja/Mirror of Kalandra",
            ),
        }

        with TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            with patch.object(self.price_patch, "load_base_item_pairs", return_value=pairs), patch.object(
                self.price_patch, "build_scout_prices", side_effect=RuntimeError("blocked")
            ), patch.object(
                self.price_patch,
                "build_poe_ninja_currency_prices",
                return_value=({"source": "poe-ninja"}, fallback_prices),
            ):
                rc = self.price_patch.main(
                    [
                        "--price-source",
                        "poe2scout",
                        "--patch-scope",
                        "currency",
                        "--fallback-price-sources",
                        "poe-ninja",
                        "--no-build-patch",
                        "--no-uniques",
                        "--out-dir",
                        str(out_dir),
                        "--en-baseitems",
                        str(out_dir / "en.datc64"),
                        "--tc-baseitems",
                        str(out_dir / "tc.datc64"),
                    ]
                )

            self.assertEqual(rc, 0)
            summary_json = json.loads((out_dir / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary_json["primary_source_status"], "failed")
            self.assertEqual(summary_json["base_currency"], "poe.ninja")
            self.assertEqual(summary_json["fallback_status"]["poe-ninja"], "ok")
            self.assertEqual(summary_json["matched_items"], 1)
            self.assertEqual(summary_json["fallback_matched_items"], 0)
            rows = list((out_dir / "matched_prices_detail.csv").read_text(encoding="utf-8-sig").splitlines())
            self.assertTrue(any("卡兰德的魔镜" in row and "poe.ninja" in row for row in rows))

    def test_explicit_scout_international_primary_and_poe_ninja_prices_are_merged_before_matching(self):
        pairs = [
            self.price_patch.BaseItemPair(
                "Metadata/Items/Currency/CurrencyMirror",
                "Mirror of Kalandra",
                "Mirror CN",
            ),
            self.price_patch.BaseItemPair(
                "Metadata/Items/Currency/AdeptRune",
                "Adept Rune",
                "Adept Rune CN",
            ),
        ]
        scout_prices = {
            "divine": self.price_patch.PriceObservation(
                api_id="divine",
                en_name="Divine Orb",
                category="currency",
                price_exalted=Decimal("400"),
                value_traded=Decimal("0"),
                source_pair="poe2scout/divine",
            ),
            "exalted": self.price_patch.PriceObservation(
                api_id="exalted",
                en_name="Exalted Orb",
                category="currency",
                price_exalted=Decimal("1"),
                value_traded=Decimal("0"),
                source_pair="poe2scout/exalted",
            ),
            "mirror": self.price_patch.PriceObservation(
                api_id="mirror",
                en_name="Mirror of Kalandra",
                category="currency",
                price_exalted=Decimal("1600000"),
                value_traded=Decimal("100"),
                source_pair="poe2scout/Mirror of Kalandra",
            ),
        }
        poe_ninja_prices = {
            "divine": self.price_patch.PriceObservation(
                api_id="divine",
                en_name="Divine Orb",
                category="currency",
                price_exalted=Decimal("400"),
                value_traded=Decimal("0"),
                source_pair="poe.ninja/core/rates",
            ),
            "exalted": self.price_patch.PriceObservation(
                api_id="exalted",
                en_name="Exalted Orb",
                category="currency",
                price_exalted=Decimal("1"),
                value_traded=Decimal("0"),
                source_pair="poe.ninja/core/rates",
            ),
            "mirror-poe-ninja": self.price_patch.PriceObservation(
                api_id="mirror-poe-ninja",
                en_name="Mirror of Kalandra",
                category="currency",
                price_exalted=Decimal("1800000"),
                value_traded=Decimal("2"),
                source_pair="poe.ninja/Mirror of Kalandra",
            ),
            "adept-rune": self.price_patch.PriceObservation(
                api_id="adept-rune",
                en_name="Adept Rune",
                category="Runes",
                price_exalted=Decimal("4"),
                value_traded=Decimal("1"),
                source_pair="poe.ninja/Runes/Adept Rune",
            ),
        }

        with TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            with patch.object(self.price_patch, "load_base_item_pairs", return_value=pairs), patch.object(
                self.price_patch,
                "build_scout_prices",
                return_value=(
                    {"exchange_snapshot": {"Epoch": 123, "BaseCurrencyText": "Exalted Orb"}},
                    scout_prices,
                    [],
                    [],
                ),
            ), patch.object(
                self.price_patch,
                "build_poe_ninja_currency_prices",
                return_value=({"source": "poe-ninja"}, poe_ninja_prices),
            ), patch.object(
                self.price_patch,
                "build_poe2db_economy_prices",
                side_effect=AssertionError("poe2db should not be fetched"),
            ):
                rc = self.price_patch.main(
                    [
                        "--price-source",
                        "poe2scout",
                        "--patch-scope",
                        "currency",
                        "--fallback-price-sources",
                        "poe-ninja,poe2db-economy",
                        "--no-build-patch",
                        "--no-uniques",
                        "--out-dir",
                        str(out_dir),
                        "--en-baseitems",
                        str(out_dir / "en.datc64"),
                        "--tc-baseitems",
                        str(out_dir / "tc.datc64"),
                    ]
                )

            self.assertEqual(rc, 0)
            summary_json = json.loads((out_dir / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary_json["base_currency"], "poe2scout+poe.ninja")
            self.assertEqual(summary_json["price_items"], 4)
            self.assertEqual(summary_json["fallback_matched_items"], 0)
            rows = (out_dir / "matched_prices_detail.csv").read_text(encoding="utf-8-sig")
            self.assertIn("Adept Rune CN", rows)
            self.assertIn("poe.ninja/Runes/Adept Rune", rows)
            self.assertIn("poe2scout/Mirror of Kalandra", rows)
            self.assertNotIn("poe.ninja/Mirror of Kalandra", rows)

    def test_cn_reference_failure_uses_next_fallback_source(self):
        summary = [
            {
                "category_label": "通货仓库",
                "items": [
                    {"item_name": "神圣石", "latest_buy1": 300, "currency_unit": "e"},
                    {"item_name": "卡兰德的魔镜", "latest_buy1": 1, "currency_unit": "e"},
                ],
            }
        ]
        pairs = [
            self.price_patch.BaseItemPair(
                "Metadata/Items/Currency/CurrencyMirror",
                "Mirror of Kalandra",
                "卡兰德的魔镜",
            )
        ]
        poe_ninja_prices = {
            "divine": self.price_patch.PriceObservation(
                api_id="divine",
                en_name="Divine Orb",
                category="currency",
                price_exalted=Decimal("400"),
                value_traded=Decimal("0"),
                source_pair="poe.ninja/core/rates",
            ),
            "exalted": self.price_patch.PriceObservation(
                api_id="exalted",
                en_name="Exalted Orb",
                category="currency",
                price_exalted=Decimal("1"),
                value_traded=Decimal("0"),
                source_pair="poe.ninja/core/rates",
            ),
            "mirror": self.price_patch.PriceObservation(
                api_id="mirror",
                en_name="Mirror of Kalandra",
                category="currency",
                price_exalted=Decimal("1800000"),
                value_traded=Decimal("2"),
                source_pair="poe.ninja/Mirror of Kalandra",
            ),
        }

        with TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            tc_baseitems = out_dir / "tc.datc64"
            en_baseitems = out_dir / "en.datc64"
            en_baseitems.write_bytes(b"baseitems")
            tc_baseitems.write_bytes(b"baseitems")
            with patch.object(self.price_patch, "load_base_item_pairs", return_value=pairs), patch.object(
                self.price_patch, "fetch_poecurrency_summary", return_value=summary
            ), patch.object(
                self.price_patch, "build_scout_prices", side_effect=RuntimeError("blocked")
            ), patch.object(
                self.price_patch,
                "build_poe_ninja_currency_prices",
                return_value=({"source": "poe-ninja"}, poe_ninja_prices),
            ):
                rc = self.price_patch.main(
                    [
                        "--price-source",
                        "poecurrency-cn",
                        "--cn-reference-source",
                        "poe2scout",
                        "--fallback-price-sources",
                        "poe-ninja",
                        "--patch-scope",
                        "currency",
                        "--no-build-patch",
                        "--no-uniques",
                        "--out-dir",
                        str(out_dir),
                        "--en-baseitems",
                        str(en_baseitems),
                        "--tc-baseitems",
                        str(tc_baseitems),
                    ]
                )

            self.assertEqual(rc, 0)
            summary_json = json.loads((out_dir / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary_json["cn_reference_status"], "degraded")
            self.assertEqual(summary_json["fallback_status"]["poe2scout"], "failed")
            self.assertEqual(summary_json["fallback_status"]["poe-ninja"], "ok")
            self.assertEqual(summary_json["high_value_reference_items"], 0)
            self.assertEqual(summary_json["high_value_reference_warnings"], 1)

    def test_scout_category_health_reports_ninja_gaps(self):
        unique = [
            {"ApiId": "armour", "Label": "Armour"},
            {"ApiId": "relic", "Label": "Relics"},
        ]
        currency = [
            {"ApiId": "currency", "Label": "Currency"},
            {"ApiId": "vaultkeys", "Label": "Reliquary Keys"},
            {"ApiId": "vaal", "Label": "Vaal"},
        ]
        health = self.price_patch.build_scout_category_health(unique, currency)
        self.assertIn("relic", health["discovered_unique_only"])
        self.assertIn("weapon", health["hardcoded_unique_only"])
        tracked = {item["scout"] for item in health["ninja_untracked_currency"]}
        self.assertEqual(tracked, {"vaultkeys", "vaal"})
        self.assertTrue(health["has_alerts"])

    def test_fetch_unique_items_keeps_unknown_categories(self):
        class FakeClient:
            def __init__(self):
                self.urls = []

            def get_json(self, url):
                self.urls.append(url)
                if "Uniques/ByCategory" in url:
                    category = "relic" if "Category=relic" in url else "armour"
                    return {"Items": [{"Name": category, "CurrentPrice": 1}], "Pages": 1, "Total": 1}
                raise AssertionError(url)

        categories, items = self.price_patch.fetch_unique_items(
            FakeClient(),
            "https://api.poe2scout.com",
            "runes",
            max_workers=2,
            discovered_categories=[
                {"ApiId": "armour", "Label": "Armour"},
                {"ApiId": "relic", "Label": "Relics"},
            ],
        )
        self.assertEqual([item["ApiId"] for item in categories], ["armour", "relic"])
        self.assertEqual({item["Name"] for item in items}, {"armour", "relic"})



if __name__ == "__main__":
    unittest.main()
