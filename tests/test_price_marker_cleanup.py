import importlib.util
import re
import struct
import sys
import unittest
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "物价补丁" / "tools"


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def strip_efarm_price_annotation_suffix(text: str) -> str:
    """Mirror the shared plain ``[3D]`` suffix cleanup in 易刷."""
    text = re.sub(
        r"(?:\s*[\[［](?:(?:\d+(?:\.\d+)?|\.\d+)(?:c|d|e))+[\]］])+$",
        "",
        text,
        flags=re.IGNORECASE,
    )
    return text


def clean_efarm_poe1_title_line(text: str) -> str:
    """Mirror the active POE1 易刷 title cleanup stages."""
    text = strip_efarm_price_annotation_suffix(text)
    text = re.sub(r"\[[①-⑳]*\]", "", text)
    text = re.sub(r"\[[^\]]*\]$", "", text)
    return re.sub(r"^\[[^\]]*\]", "", text).strip()


def clean_efarm_poe2_title_line(text: str) -> str:
    """Mirror the active POE2 易刷 title cleanup stages."""
    text = strip_efarm_price_annotation_suffix(text)
    text = re.sub(r"\[[^|\]]*\||[\][]", "", text)
    text = re.sub(r"\[[^\]]*\]$", "", text)
    text = re.sub(r"^\[[^\]]*\]", "", text)
    return re.sub(r"<[^<>]+>", "", text).strip()


def clean_overlay_ii_title_line(text: str) -> str:
    """Mirror PoE Overlay II's shared raw and item-name cleanup stages."""
    unwrapped = re.sub(r"\[(?:[^|\]]*\|)?([^|\]]+)\]", r"\1", text)
    return re.sub(r"<<[^>]*>>", "", unwrapped).strip()


class PriceMarkerCleanupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.name_patch = load_module(
            "name_patch_cleanup", TOOLS / "poe2_name_price_patch.py"
        )
        cls.price_patch = load_module(
            "price_patch_cleanup", TOOLS / "build_poe2scout_price_patch.py"
        )
        cls.poe1_price_patch = load_module(
            "poe1_price_patch_cleanup", TOOLS / "build_poe1_price_patch.py"
        )

    def test_base_item_cleanup_only_removes_price_suffix(self):
        strip = self.name_patch.strip_existing_price_suffix
        self.assertEqual(strip("卡兰德的魔镜=12D", "="), "卡兰德的魔镜")
        self.assertEqual(strip("低价物品=<1E", "="), "低价物品")
        self.assertEqual(strip("A=大功能名", "="), "A=大功能名")

    def test_third_party_spacing_survives_add_refresh_and_cleanup(self):
        original = "  深淵冥約\r\n"
        row = self.name_patch.BaseItemName(0, "Metadata/Items/A", original, 0, 100, 0, 20)
        build = self.name_patch.build_replacements
        self.assertEqual(build([row], [], "=", True, "append", False), ([], []))
        edits, warnings = build([row], [{"metadata_path": row.metadata_path, "price": "2E"}],
                                "=", True, "append", False)
        self.assertFalse(warnings)
        priced = edits[0].fitted_name
        self.assertEqual(priced, "  深淵冥約=2E\r\n")
        self.assertEqual(self.name_patch.strip_existing_price_suffix(priced, "="), original)

    def test_build_replacements_refreshes_and_cleans_stale_prices(self):
        BaseItemName = self.name_patch.BaseItemName
        entries = [
            BaseItemName(0, "Metadata/Items/A", "卡兰德的魔镜=12D", 0, 100, 0, 20),
            BaseItemName(1, "Metadata/Items/B", "过期物品=3E", 20, 104, 20, 40),
            BaseItemName(2, "Metadata/Items/C", "A=大功能名", 40, 108, 40, 60),
        ]
        rows = [{"metadata_path": "Metadata/Items/A", "price": "15D"}]

        replacements, warnings = self.name_patch.build_replacements(
            entries=entries,
            price_rows=rows,
            separator="=",
            keep_existing_price=True,
            mode="append",
            patch_same_name_duplicates=True,
        )

        by_row = {item.row_index: item.fitted_name for item in replacements}
        self.assertEqual(warnings, [])
        self.assertEqual(by_row[0], "卡兰德的魔镜=15D")
        self.assertEqual(by_row[1], "过期物品")
        self.assertNotIn(2, by_row)

    def test_partial_refresh_removes_quarantined_prices_but_preserves_unrelated_labels(self):
        entries = [
            self.name_patch.BaseItemName(0, "Metadata/A", "护甲片=1.66D", 0, 100, 0, 20),
            self.name_patch.BaseItemName(1, "Metadata/B", "其他=2E", 20, 104, 20, 40),
        ]
        changes, warnings = self.name_patch.build_replacements(
            entries, [], "=", True, "append", False, preserve_unmatched_existing_price=True,
            clear_price_paths={"Metadata/A"},
        )
        self.assertEqual(warnings, [])
        self.assertEqual([(c.row_index, c.fitted_name) for c in changes], [(0, "护甲片")])

    def test_degraded_partial_match_preserves_unmatched_existing_prices(self):
        BaseItemName = self.name_patch.BaseItemName
        entries = [
            BaseItemName(0, "Metadata/Items/A", "已命中=12D", 0, 100, 0, 20),
            BaseItemName(1, "Metadata/Items/B", "未命中=3E", 20, 104, 20, 40),
            BaseItemName(2, "Metadata/Items/Currency/CurrencyRerollRare", "混沌石=1C", 40, 108, 40, 60),
            BaseItemName(3, "Metadata/Items/Currency/CurrencyRerollRare2", "高级混沌石=1C", 60, 112, 60, 80),
        ]
        replacements, warnings = self.name_patch.build_replacements(
            entries=entries,
            price_rows=[{"metadata_path": "Metadata/Items/A", "price": "15D"}],
            separator="=",
            keep_existing_price=True,
            mode="append",
            patch_same_name_duplicates=True,
            preserve_unmatched_existing_price=True,
        )

        self.assertEqual(warnings, [])
        self.assertEqual(
            {item.row_index: item.fitted_name for item in replacements},
            {0: "已命中=15D", 2: "混沌石"},
        )

    def test_metadata_paths_do_not_collapse_distinct_same_name_items(self):
        BaseItemName = self.name_patch.BaseItemName
        entries = [
            BaseItemName(0, "Metadata/Items/A", "同名物品", 0, 100, 0, 20),
            BaseItemName(1, "Metadata/Items/B", "同名物品", 20, 104, 20, 40),
        ]
        rows = [
            {"metadata_path": "Metadata/Items/A", "price": "1D"},
            {"metadata_path": "Metadata/Items/B", "price": "2D"},
        ]

        replacements, warnings = self.name_patch.build_replacements(
            entries=entries,
            price_rows=rows,
            separator="=",
            keep_existing_price=True,
            mode="append",
            patch_same_name_duplicates=True,
        )

        self.assertEqual(warnings, [])
        self.assertEqual(
            {item.metadata_path: item.fitted_name for item in replacements},
            {
                "Metadata/Items/A": "同名物品=1D",
                "Metadata/Items/B": "同名物品=2D",
            },
        )

    def test_zero_replacements_replace_stale_zip_with_clean_current_data(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "baseitemtypes.datc64"
            prices = root / "prices.csv"
            output_zip = root / "物价补丁.zip"
            patched_dat = root / "baseitemtypes.patched.datc64"
            report = root / "report.json"
            source.write_bytes(b"current clean dat")
            prices.write_text("metadata_path,name,price\n", encoding="utf-8")
            with zipfile.ZipFile(output_zip, "w") as archive:
                archive.writestr(
                    "data/balance/baseitemtypes.datc64",
                    b"stale priced dat from the previous run",
                )

            with patch.object(self.name_patch, "scan_base_item_names", return_value=[]):
                self.name_patch.build_patch(
                    source=source,
                    prices=prices,
                    output_zip=output_zip,
                    patched_dat=patched_dat,
                    game_path="data/balance/baseitemtypes.datc64",
                    separator="=",
                    keep_existing_price=True,
                    mode="append",
                    patch_same_name_duplicates=True,
                    report=report,
                )

            self.assertTrue(output_zip.exists())
            with zipfile.ZipFile(output_zip) as archive:
                self.assertEqual(
                    archive.read("data/balance/baseitemtypes.datc64"),
                    source.read_bytes(),
                )
            self.assertEqual(patched_dat.read_bytes(), source.read_bytes())

    def test_unique_price_cleanup_accepts_all_generated_forms(self):
        strip = self.price_patch.strip_existing_price
        self.assertEqual(strip("[12D|卡兰德的魔镜]"), "卡兰德的魔镜")
        self.assertEqual(strip("[<1E|低价传奇]"), "低价传奇")
        self.assertEqual(strip("冈姆的壮志[<<0.25D>>]"), "冈姆的壮志")
        self.assertEqual(strip("低价传奇[<<<1D>>]"), "低价传奇")
        self.assertEqual(strip("传奇名\n[12.5D]"), "传奇名")
        self.assertEqual(strip("传奇名<<[<1D]>>"), "传奇名")
        self.assertEqual(strip("普通名=不是价格"), "普通名=不是价格")
        self.assertEqual(strip(" 前导空格"), " 前导空格")

    def test_poe1_and_poe2_use_separate_query_tool_defaults(self):
        self.assertEqual(
            self.price_patch.DEFAULT_UNIQUE_PRICE_LABEL_MODE,
            "markup",
        )
        self.assertEqual(
            self.price_patch.UNIQUE_PRICE_LABEL_MODES,
            ("markup", "overlay", "newline", "off"),
        )
        self.assertEqual(
            self.price_patch.parse_args([]).unique_price_label_mode,
            "markup",
        )
        self.assertEqual(
            self.price_patch.parse_args(["--league-is-current", "false"]).league_is_current,
            "false",
        )
        self.assertEqual(
            self.poe1_price_patch.parse_args(["--league-is-current", "false"]).league_is_current,
            "false",
        )
        self.assertEqual(
            self.poe1_price_patch.parse_args([]).unique_price_label_mode,
            "suffix",
        )
        self.assertEqual(
            self.poe1_price_patch.UNIQUE_PRICE_LABEL_MODES,
            ("suffix", "compat", "markup", "overlay", "newline", "off"),
        )
        self.assertEqual(
            self.price_patch.format_unique_price_name("冈姆的壮志", "0.25D", "compat"),
            "冈姆的壮志[<<0.25D>>]",
        )

    def test_poe2_markup_unique_price_labels_survive_supported_query_cleaners(self):
        cases = (
            ("冈姆的壮志", "0.25D"),
            ("三龙战纪", "1.00E"),
            ("低价传奇", "<1D"),
        )
        for base_name, price in cases:
            with self.subTest(base_name=base_name, price=price):
                label = self.price_patch.format_unique_price_name(
                    base_name,
                    price,
                    "markup",
                )
                self.assertEqual(label, f"[{price}|{base_name}]")
                self.assertEqual(clean_efarm_poe2_title_line(label), base_name)
                self.assertEqual(clean_overlay_ii_title_line(label), base_name)

    def test_poe1_suffix_unique_price_labels_survive_supported_query_cleaners(self):
        cases = (
            ("冈姆的壮志", "0.25D"),
            ("三龙战纪", "1.00E"),
            ("低价传奇", "<1D"),
        )
        for base_name, price in cases:
            with self.subTest(base_name=base_name, price=price):
                label = self.price_patch.format_unique_price_name(
                    base_name,
                    price,
                    "suffix",
                )
                self.assertEqual(label, f"{base_name}[<<{price}>>]")
                self.assertEqual(clean_efarm_poe1_title_line(label), base_name)
                self.assertEqual(clean_overlay_ii_title_line(label), base_name)

    def test_cross_generation_labels_reproduce_both_efarm_regressions(self):
        # POE1 drops a whole-line markup title. The remaining base type can make
        # 易刷 pick another unique such as 背信弃义 instead of 冈姆的壮志.
        self.assertEqual(
            clean_efarm_poe1_title_line("[0.25D|冈姆的壮志]"),
            "",
        )

        # POE2 unwraps square brackets before removing the inner angle-bracket
        # price, leaving <> attached to the unique name.
        self.assertEqual(
            clean_efarm_poe2_title_line("神圣殿堂[<<3.00E>>]"),
            "神圣殿堂<>",
        )

    def test_full_word_cleanup_does_not_need_unique_gold_prices(self):
        WordEntry = self.price_patch.WordEntry
        layout = self.price_patch.DatLayout(row_count=4, row_size=64, string_base=260)
        entries = {
            0: WordEntry(0, "Unique A", "[12D|传奇甲]", 0, 48),
            1: WordEntry(1, "Unique B", "传奇乙<<[<1D]>>", 20, 112),
            2: WordEntry(2, "Unique C", "传奇丙[<<2.5D>>]", 40, 176),
            3: WordEntry(3, "普通名", "普通名", 60, 240),
        }
        captured: list[tuple[int, str]] = []

        with patch.object(self.price_patch, "detect_words_layout", return_value=layout), patch.object(
            self.price_patch, "read_words_row", side_effect=lambda _data, _layout, row: entries.get(row)
        ), patch.object(
            self.price_patch, "set_words_display_name", side_effect=lambda _output, _layout, entry, text: captured.append((entry.row_index, text))
        ):
            with TemporaryDirectory() as tmp:
                source = Path(tmp) / "words.datc64"
                patched = Path(tmp) / "patched.datc64"
                source.write_bytes(b"placeholder")

                rows = self.price_patch.clean_word_price_labels_file(source, patched)

        self.assertEqual(
            captured,
            [(0, "传奇甲"), (1, "传奇乙"), (2, "传奇丙")],
        )
        self.assertEqual(
            [row["status"] for row in rows],
            ["cleaned", "cleaned", "cleaned"],
        )

    def test_clean_word_noop_still_writes_a_complete_output(self):
        module = self.price_patch
        layout_base = 4 + module.WORDS_ROW_SIZE
        data = bytearray(layout_base)
        struct.pack_into("<I", data, 0, 1)

        def append_string(text: str) -> int:
            offset = len(data) - layout_base
            data.extend(text.encode("utf-16-le"))
            data.extend(b"\x00\x00\x00\x00")
            return offset

        en_offset = append_string("Unique A")
        display_offset = append_string("传奇甲")
        struct.pack_into("<I", data, 4 + module.WORDS_EN_NAME_OFFSET, en_offset)
        struct.pack_into(
            "<I", data, 4 + module.WORDS_DISPLAY_NAME_OFFSET, display_offset
        )
        with TemporaryDirectory() as tmp:
            source = Path(tmp) / "words.datc64"
            output = Path(tmp) / "words.clean.datc64"
            source.write_bytes(data)

            rows = module.clean_word_price_labels_file(source, output)

            self.assertEqual(rows, [])
            self.assertTrue(output.exists())
            self.assertEqual(output.read_bytes(), source.read_bytes())

    def test_words_game_path_derivation_is_case_insensitive(self):
        self.assertEqual(
            self.price_patch.derive_words_game_path(
                "Data/Balance/Traditional Chinese/BaseItemTypes.datc64"
            ),
            "Data/Balance/Traditional Chinese/words.datc64",
        )
        self.assertEqual(
            self.price_patch.derive_words_game_path("data/balance/not-base-items.datc64"),
            "",
        )

    def test_zero_local_matches_are_rejected_but_small_partial_sets_degrade(self):
        pair = self.price_patch.BaseItemPair("Metadata/Items/A", "A", "甲")
        with self.assertRaisesRegex(ValueError, "zero matches"):
            self.price_patch.evaluate_local_match_gate([], [pair], enabled=True)
        result = self.price_patch.evaluate_local_match_gate(
            [{"metadata_path": "Metadata/Items/A"}], [pair], enabled=True
        )
        self.assertEqual(result["state"], "degraded")
        self.assertGreater(result["ratio"], 0)

    def test_words_probe_ignores_orphaned_marker_bytes_after_cleanup(self):
        module = self.price_patch
        layout_base = 4 + module.WORDS_ROW_SIZE
        data = bytearray(layout_base)
        struct.pack_into("<I", data, 0, 1)

        def append_string(text: str) -> int:
            offset = len(data) - layout_base
            data.extend(text.encode("utf-16-le"))
            data.extend(b"\x00\x00\x00\x00")
            return offset

        en_offset = append_string("Unique A")
        display_offset = append_string("[12D|传奇甲]")
        struct.pack_into("<I", data, 4 + module.WORDS_EN_NAME_OFFSET, en_offset)
        struct.pack_into(
            "<I", data, 4 + module.WORDS_DISPLAY_NAME_OFFSET, display_offset
        )
        with TemporaryDirectory() as tmp:
            source = Path(tmp) / "words.datc64"
            cleaned = Path(tmp) / "words.clean.datc64"
            source.write_bytes(data)

            rows = module.clean_word_price_labels_file(source, cleaned)

            self.assertEqual(len(rows), 1)
            self.assertFalse(module.words_look_price_patched(cleaned))
            self.assertIn(
                "[12D|传奇甲]",
                cleaned.read_bytes().decode("utf-16-le", errors="ignore"),
            )

    def test_words_probe_detects_legacy_equals_price_label(self):
        module = self.price_patch
        layout_base = 4 + module.WORDS_ROW_SIZE
        data = bytearray(layout_base)
        struct.pack_into("<I", data, 0, 1)

        def append_string(text: str) -> int:
            offset = len(data) - layout_base
            data.extend(text.encode("utf-16-le"))
            data.extend(b"\x00\x00\x00\x00")
            return offset

        en_offset = append_string("Unique A")
        display_offset = append_string("传奇甲=12D")
        struct.pack_into("<I", data, 4 + module.WORDS_EN_NAME_OFFSET, en_offset)
        struct.pack_into(
            "<I", data, 4 + module.WORDS_DISPLAY_NAME_OFFSET, display_offset
        )

        with TemporaryDirectory() as tmp:
            source = Path(tmp) / "legacy-words.datc64"
            source.write_bytes(data)
            self.assertTrue(module.words_look_price_patched(source))

    def test_words_probe_rejects_layout_with_no_readable_rows(self):
        with TemporaryDirectory() as tmp:
            broken = Path(tmp) / "broken-words.datc64"
            data = bytearray(2048)
            struct.pack_into("<I", data, 0, 1)
            broken.write_bytes(data)

            with self.assertRaisesRegex(ValueError, "live-row scan is incomplete"):
                self.price_patch.words_look_price_patched(broken)

    def test_words_probe_rejects_partially_readable_layout(self):
        module = self.price_patch
        layout_base = 4 + 2 * module.WORDS_ROW_SIZE
        data = bytearray(layout_base)
        struct.pack_into("<I", data, 0, 2)

        def append_string(text: str) -> int:
            offset = len(data) - layout_base
            data.extend(text.encode("utf-16-le"))
            data.extend(b"\x00\x00\x00\x00")
            return offset

        en_offset = append_string("Unique A")
        display_offset = append_string("传奇甲")
        struct.pack_into("<I", data, 4 + module.WORDS_EN_NAME_OFFSET, en_offset)
        struct.pack_into(
            "<I", data, 4 + module.WORDS_DISPLAY_NAME_OFFSET, display_offset
        )
        struct.pack_into(
            "<I",
            data,
            4 + module.WORDS_ROW_SIZE + module.WORDS_EN_NAME_OFFSET,
            0xFFFFFFF0,
        )

        with TemporaryDirectory() as tmp:
            broken = Path(tmp) / "partially-readable-words.datc64"
            broken.write_bytes(data)
            with self.assertRaisesRegex(ValueError, "readable=1, minimum=2"):
                module.words_look_price_patched(broken)


    def test_colored_price_tiers_format_refresh_and_strip_cleanly(self):
        fmt = self.name_patch.format_colored_price
        strip = self.name_patch.strip_existing_price_suffix
        self.assertEqual(fmt("15D"), "<fire>{<gradient:rare>{15D}}")
        self.assertEqual(fmt("10D"), "<fire>{<gradient:rare>{10D}}")
        self.assertEqual(fmt("9.99D"), "<rare>{9.99D}")
        self.assertEqual(fmt("2.4D"), "<rare>{2.4D}")
        self.assertEqual(fmt("<1D"), "<rare>{<1D}")
        self.assertEqual(fmt("22.8C"), "<prophecy>{22.8C}")
        self.assertEqual(fmt("10C"), "<prophecy>{10C}")
        self.assertEqual(fmt("5.7C"), "<cold>{5.7C}")
        self.assertEqual(fmt("<1C"), "<cold>{<1C}")
        self.assertEqual(strip("回收之结界符文=<crafted>{1.8C}=<cold>{1.9C}", "="), "回收之结界符文")
        self.assertEqual(self.price_patch.strip_existing_price("回收之结界符文=<cold>{<1C}"), "回收之结界符文")
        self.assertLessEqual(len(fmt("1.8C")), len("<crafted>{1.8C}"))
        self.assertEqual(fmt("6E"), "6E")
        self.assertEqual(fmt("4.18E"), "4.18E")
        self.assertEqual(fmt("<1E"), "<1E")

        # Cleanup removes 1-, 2-, 3-layer AND stacked price suffixes without touching other markup.
        self.assertEqual(
            strip("卡蘭德的魔鏡=<bg:argb(235,36,10,12)>{<b>{<rgb(255,76,76)>{630.7D}}}=661.62D", "="),
            "卡蘭德的魔鏡",
        )
        self.assertEqual(strip("卡兰德的魔镜=<yellow>{<gradient:redwaystone>{<glow:fire>{15D}}}", "="), "卡兰德的魔镜")
        self.assertEqual(strip("卡兰德的魔镜=<yellow>{<gradient:aqua>{<glow:fuchsia>{15D}}}", "="), "卡兰德的魔镜")
        self.assertEqual(strip("卡兰德的魔镜=<outline:black>{<redwaystone>{15D}}", "="), "卡兰德的魔镜")
        self.assertEqual(strip("卡兰德的魔镜=<bg:maroon>{<white>{15D}}", "="), "卡兰德的魔镜")
        self.assertEqual(strip("完美工匠石=<rare>{<outline:black>{22.8C}}", "="), "完美工匠石")
        self.assertEqual(strip("棱镜合金=<rgb(66,152,114)>{6E}", "="), "棱镜合金")
        self.assertEqual(
            strip("  深淵冥約=<prophecy>{<outline:black>{2.4D}}\r\n", "="),
            "  深淵冥約\r\n",
        )
        self.assertEqual(strip("物品=<rgb(224,112,14)>{不是价格}", "="), "物品=<rgb(224,112,14)>{不是价格}")
        self.assertEqual(
            self.price_patch.strip_existing_price("完美工匠石=<rare>{<outline:black>{22.8C}}=25C"),
            "完美工匠石",
        )
        self.assertEqual(
            self.price_patch.strip_existing_price("卡兰德的魔镜=<yellow>{<gradient:redwaystone>{<glow:fire>{15D}}}"),
            "卡兰德的魔镜",
        )

        BaseItemName = self.name_patch.BaseItemName
        entries = [
            BaseItemName(0, "Metadata/Items/A", "卡兰德的魔镜=<bg:maroon>{<white>{12D}}=13D", 0, 100, 0, 90),
            BaseItemName(1, "Metadata/Items/B", "完美工匠石=20C", 90, 104, 90, 120),
            BaseItemName(2, "Metadata/Items/C", "大师符文=<crafted>{2.5C}", 120, 108, 120, 140),
            BaseItemName(3, "Metadata/Items/D", "棱镜合金=<rgb(66,152,114)>{6E}", 140, 112, 140, 180),
            BaseItemName(4, "Metadata/Items/E", "过期高价=<outline:black>{<prophecy>{2D}}", 180, 116, 180, 230),
            BaseItemName(5, "Metadata/Items/F", "  深淵冥約\r\n", 230, 120, 230, 250),
        ]
        rows = [
            {"metadata_path": "Metadata/Items/A", "price": "15D"},
            {"metadata_path": "Metadata/Items/B", "price": "22.8C"},
            {"metadata_path": "Metadata/Items/C", "price": "5.7C"},
            {"metadata_path": "Metadata/Items/D", "price": "6E"},
            {"metadata_path": "Metadata/Items/F", "price": "2.4D"},
        ]
        replacements, warnings = self.name_patch.build_replacements(
            entries=entries,
            price_rows=rows,
            separator="=",
            keep_existing_price=True,
            mode="append",
            patch_same_name_duplicates=False,
            colorize_price=True,
        )
        self.assertEqual(warnings, [])
        by_row = {item.row_index: item.fitted_name for item in replacements}
        self.assertEqual(by_row[0], "卡兰德的魔镜=<fire>{<gradient:rare>{15D}}")
        self.assertEqual(by_row[1], "完美工匠石=<prophecy>{22.8C}")
        self.assertEqual(by_row[2], "大师符文=<cold>{5.7C}")
        self.assertEqual(by_row[3], "棱镜合金=6E")
        self.assertEqual(by_row[4], "过期高价")
        self.assertEqual(by_row[5], "  深淵冥約=<rare>{2.4D}\r\n")

        # Fixed mode never injects color markup that would overflow the slot.
        fixed_entries = [BaseItemName(0, "Metadata/Items/B", "完美工匠石12345", 0, 100, 0, 20)]
        fixed_edits, _ = self.name_patch.build_replacements(
            entries=fixed_entries,
            price_rows=[{"metadata_path": "Metadata/Items/B", "price": "22.8C"}],
            separator="=",
            keep_existing_price=True,
            mode="fixed",
            patch_same_name_duplicates=False,
            colorize_price=True,
        )
        self.assertNotIn("<rare>", fixed_edits[0].fitted_name)
        self.assertNotIn("<prophecy>", fixed_edits[0].fitted_name)

    def test_dynamic_color_thresholds_adapt_to_rates_and_market_distribution(self):
        compute = self.name_patch.compute_price_color_thresholds
        fmt = self.name_patch.format_colored_price

        # Early league: 1D = 30E, 1C = 5E => 1D = 6C. A 4.8C item is 80% of 1D and should be High-C,
        # never stuck behind a hardcoded 10C wall.
        early_rows = [{"price": f"{1 + i * 0.4:.2f}C"} for i in range(12)] + [
            {"price": f"{1 + i * 0.5:.2f}D"} for i in range(10)
        ]
        early = compute(early_rows, divine_exalted="30", chaos_exalted="5")
        self.assertEqual(early.source, "dynamic-market+rates")
        self.assertLess(early.high_c_chaos, 5)
        self.assertGreater(early.high_c_chaos, 2)
        self.assertEqual(fmt("4.8C", early), "<prophecy>{4.8C}")
        self.assertEqual(fmt("1.5C", early), "<cold>{1.5C}")
        self.assertLess(early.t0_divine, 6)
        self.assertEqual(fmt("6D", early), "<fire>{<gradient:rare>{6D}}")

        # Late-league inflation: 1D = 800E, 1C = 10E => 1D = 80C. 10C is cheap and 12D is mid-D.
        late_rows = [{"price": f"{2 + i * 3:.0f}C"} for i in range(20)] + [
            {"price": f"{2 + i * 2:.0f}D"} for i in range(15)
        ]
        late = compute(late_rows, divine_exalted="800", chaos_exalted="10")
        self.assertEqual(late.source, "dynamic-market+rates")
        self.assertGreater(late.high_c_chaos, 20)
        self.assertGreater(late.t0_divine, 20)
        self.assertEqual(fmt("10C", late), "<cold>{10C}")
        self.assertEqual(fmt("55C", late), "<prophecy>{55C}")
        self.assertEqual(fmt("12D", late), "<rare>{12D}")
        self.assertEqual(fmt("35D", late), "<fire>{<gradient:rare>{35D}}")
        self.assertEqual(fmt("9E", late), "9E")

        # Sparse/partial fallback with live rates still adapts cleanly without crashing.
        sparse = compute([{"price": "2D"}, {"price": "3C"}], divine_exalted="160", chaos_exalted="6")
        self.assertEqual(sparse.source, "dynamic-rates")
        self.assertGreater(sparse.high_c_chaos, 5)
        self.assertLess(sparse.high_c_chaos, 10)

    def test_poe2_builder_enables_colored_prices_by_default_in_append_mode(self):
        from fractions import Fraction

        self.assertFalse(self.price_patch.parse_args([]).no_colorize_price)
        self.assertTrue(self.price_patch.parse_args(["--no-colorize-price"]).no_colorize_price)

        recorded = []
        with patch.object(self.price_patch.subprocess, "run", side_effect=lambda cmd, **kw: recorded.append(cmd)):
            self.price_patch.run_patch_builder(
                patch_script=Path("patch.py"),
                tc_baseitems=Path("tc.datc64"),
                prices_csv=Path("prices.csv"),
                output_zip=Path("out.zip"),
                report=Path("report.json"),
                mode="append",
                patched_dat=None,
                game_path="data/balance/simplified chinese/baseitemtypes.datc64",
                divine_exalted="160.4",
                chaos_exalted=Fraction(617, 100),
            )
            self.price_patch.run_patch_builder(
                patch_script=Path("patch.py"),
                tc_baseitems=Path("tc.datc64"),
                prices_csv=Path("prices.csv"),
                output_zip=Path("out.zip"),
                report=Path("report.json"),
                mode="append",
                patched_dat=None,
                game_path="data/balance/simplified chinese/baseitemtypes.datc64",
                colorize_price=False,
            )
            self.price_patch.run_patch_builder(
                patch_script=Path("patch.py"),
                tc_baseitems=Path("tc.datc64"),
                prices_csv=Path("prices.csv"),
                output_zip=Path("out.zip"),
                report=Path("report.json"),
                mode="fixed",
                patched_dat=None,
                game_path="data/balance/simplified chinese/baseitemtypes.datc64",
                colorize_price=True,
                divine_exalted="160.4",
            )

        self.assertIn("--colorize-price", recorded[0])
        self.assertIn("--divine-exalted", recorded[0])
        self.assertIn("160.4", recorded[0])
        self.assertIn("--chaos-exalted", recorded[0])
        self.assertIn("6.17", recorded[0])
        self.assertNotIn("--colorize-price", recorded[1])
        self.assertNotIn("--colorize-price", recorded[2])


if __name__ == "__main__":
    unittest.main()
