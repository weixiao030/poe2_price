from __future__ import annotations

import struct
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "物价补丁" / "tools"))

import build_poe1_price_patch as poe1_builder  # noqa: E402
import build_poe2scout_price_patch as builder  # noqa: E402


def _make_words_datc64(rows: list[tuple[int, str, str]]) -> bytes:
    row_size = builder.WORDS_ROW_SIZE
    buf = bytearray()
    buf.extend(struct.pack("<I", len(rows)))
    row_table_start = len(buf)
    buf.extend(b"\x00" * (len(rows) * row_size))
    string_base = len(buf)
    buf.extend(b"\xbb" * 8)

    def add_str(text: str) -> int:
        offset = len(buf) - string_base
        buf.extend(text.encode("utf-16-le") + b"\x00\x00")
        return offset

    for idx, (wordlist_id, en_name, display_name) in enumerate(rows):
        en_off = add_str(en_name)
        disp_off = add_str(display_name)
        pos = row_table_start + idx * row_size
        struct.pack_into("<I", buf, pos, wordlist_id)
        struct.pack_into("<I", buf, pos + builder.WORDS_EN_NAME_OFFSET, en_off)
        struct.pack_into("<I", buf, pos + builder.WORDS_DISPLAY_NAME_OFFSET, disp_off)
    return bytes(buf)


def _make_unique_gold_prices_datc64(word_row_indices: list[int]) -> bytes:
    row_size = builder.UNIQUE_GOLD_PRICES_ROW_SIZE
    buf = bytearray()
    buf.extend(struct.pack("<I", len(word_row_indices)))
    for row_index in word_row_indices:
        row = bytearray(row_size)
        struct.pack_into("<I", row, 0, row_index)
        buf.extend(row)
    buf.extend(b"\xbb" * 8)
    return bytes(buf)


class UniqueDisplayNameMatchingTests(unittest.TestCase):
    def test_renamed_unique_matches_by_english_display_name_in_intl_and_cn(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            en_words = root / "en_words.datc64"
            tc_words = root / "tc_words.datc64"
            ugp = root / "uniquegoldprices.datc64"

            en_words.write_bytes(
                _make_words_datc64(
                    [
                        (6, "Husk of Dreams", "Reverie"),
                        (6, "Brynabas", "Byrnabas"),
                        (6, "Sekhema's Resolve Fire", "Safrin's Resolve"),
                        (6, "Nightmare Shell", "[DNT] Nightmare Shell"),
                    ]
                )
            )
            tc_words.write_bytes(
                _make_words_datc64(
                    [
                        (6, "Husk of Dreams", "綺夢"),
                        (6, "Brynabas", "布萊納巴斯"),
                        (6, "Sekhema's Resolve Fire", "薩弗林的決心"),
                        (6, "Nightmare Shell", "[DNT] Nightmare Shell"),
                    ]
                )
            )
            ugp.write_bytes(_make_unique_gold_prices_datc64([0, 1, 2, 3]))

            unique_names = builder.load_unique_names(ugp, en_words, tc_words)
            self.assertEqual(len(unique_names), 4)
            self.assertEqual(unique_names["huskofdreams"].en_display_name, "Reverie")

            prices = {
                "unique:reverie": builder.PriceObservation(
                    api_id="unique:reverie",
                    en_name="Reverie",
                    category="UniqueArmours",
                    price_exalted=Decimal("500"),
                    value_traded=Decimal("10"),
                    source_pair="poe.ninja/UniqueArmours/Reverie",
                    display_price="2D",
                ),
                "unique:byrnabas": builder.PriceObservation(
                    api_id="unique:byrnabas",
                    en_name="Byrnabas",
                    category="UniqueAccessories",
                    price_exalted=Decimal("120"),
                    value_traded=Decimal("10"),
                    source_pair="poe.ninja/UniqueAccessories/Byrnabas",
                    display_price="10C",
                ),
                "unique:safrinsresolve": builder.PriceObservation(
                    api_id="unique:safrinsresolve",
                    en_name="Safrin's Resolve",
                    category="UniqueAccessories",
                    price_exalted=Decimal("60"),
                    value_traded=Decimal("10"),
                    source_pair="poe.ninja/UniqueAccessories/Safrin's Resolve",
                    display_price="5C",
                ),
            }

            patched_intl = root / "words_intl.patched.datc64"
            count, rows, missing = builder.patch_unique_word_prices(
                tc_words, unique_names, prices, patched_intl
            )
            self.assertEqual(count, 3)
            self.assertEqual(missing, [])
            patched_names = {r["old_name"]: r["new_name"] for r in rows if r["status"] == "patched"}
            self.assertEqual(patched_names["綺夢"], "[2D|綺夢]")
            self.assertEqual(patched_names["布萊納巴斯"], "[10C|布萊納巴斯]")
            self.assertEqual(patched_names["薩弗林的決心"], "[5C|薩弗林的決心]")

            # CN international fallback should also resolve via en_display_name.
            fallback: dict[str, builder.PriceObservation] = {}
            builder.add_cn_unique_references(fallback, "poe-ninja", prices)
            patched_cn = root / "words_cn.patched.datc64"
            cn_count, cn_rows, cn_missing, fb_count = (
                builder.patch_unique_word_prices_with_cn_fallback(
                    tc_words,
                    unique_names,
                    primary_prices={},
                    fallback_prices=fallback,
                    patched_words=patched_cn,
                )
            )
            self.assertEqual(cn_count, 3)
            self.assertEqual(fb_count, 3)
            self.assertEqual([m["en_name"] for m in cn_missing], ["Nightmare Shell"])

            # list_unique_word_price_candidates should also match via en_display_name.
            cand_rows, cand_missing = builder.list_unique_word_price_candidates(
                unique_names, prices, "disabled"
            )
            self.assertEqual(len(cand_rows), 3)
            self.assertEqual(cand_missing, [])

    def test_poe1_poecurrency_keeps_chaos_base_unit_when_zero_quoted(self) -> None:
        payload = [
            {
                "category_label": "通货仓库",
                "items": [
                    {
                        "item_name": "混沌石",
                        "engname": "Chaos Orb",
                        "currency_unit": "c",
                        "latest_buy1": 0,
                        "latest_sell1": 0,
                    },
                    {
                        "item_name": "神圣石",
                        "engname": "Divine Orb",
                        "currency_unit": "c",
                        "latest_buy1": 350,
                        "latest_sell1": 340,
                    },
                    *[
                        {
                            "item_name": f"测试通货{i}",
                            "engname": f"Test Currency {i}",
                            "currency_unit": "c",
                            "latest_buy1": 10 + i,
                            "latest_sell1": 9 + i,
                        }
                        for i in range(10)
                    ],
                ],
            }
        ]
        prices, divine_chaos, _quality = poe1_builder.collect_poecurrency_prices(
            payload, Decimal("0")
        )
        self.assertIn("chaos", prices)
        self.assertEqual(prices["chaos"].price_chaos, Decimal("1"))
        self.assertIn("divine", prices)
        self.assertGreater(divine_chaos, Decimal("0"))


if __name__ == "__main__":
    unittest.main()
