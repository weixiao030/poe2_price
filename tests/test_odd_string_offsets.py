"""Regression tests for reading valid odd relative string offsets in .datc64 tables.

POE2 tables with an odd row width and odd row count (e.g. 5921 * 365 + 4 = 0x20fa11)
place string_base at an odd file offset. Pre-v1.0.25 builds and third-party patchers
that align len(output) % 2 append strings at odd relative offsets (such as 0xc0d5f).
All DAT readers must accept odd relative offsets while writers keep new appends even.
"""
from __future__ import annotations

import struct
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "物价补丁" / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import build_poe2scout_price_patch as builder
import poe2_island_rumour_patch as rumour
import poe2_name_price_patch as names
import poe2_tablet_refs as tablet_refs


def _make_odd_heap_baseitems(row_size: int = 365) -> bytes:
    """Build a 1-row BaseItemTypes.datc64 with an odd string_base (4 + 365 = 369)."""
    row_count = 1
    row = bytearray(row_size)
    heap = bytearray(b"\xbb" * 8)

    meta_off = len(heap)
    heap.extend("Metadata/Items/Currency/CurrencyWeaponQuality".encode("utf-16-le") + b"\x00\x00")
    name_off = len(heap)
    heap.extend("磨刀石".encode("utf-16-le") + b"\x00\x00")

    struct.pack_into("<I", row, 0, meta_off)
    struct.pack_into("<I", row, names.DISPLAY_NAME_FIELD_INDEX * 4, name_off)
    data = bytearray(struct.pack("<I", row_count) + row + heap)
    assert (4 + row_count * row_size) % 2 == 1
    assert len(data) % 2 == 1
    return bytes(data)


def _legacy_file_aligned_append(data: bytes, row_index: int, new_name: str) -> tuple[bytes, int]:
    """Simulate pre-v1.0.25 / third-party patcher that pads len(output) % 2."""
    layout = names.detect_base_item_layout(data)
    out = bytearray(data)
    if len(out) % 2:
        out.append(0)
    odd_offset = len(out) - layout.string_base
    assert odd_offset % 2 == 1
    out.extend(new_name.encode("utf-16-le") + b"\x00\x00\x00\x00")
    ptr_pos = 4 + row_index * layout.row_size + names.DISPLAY_NAME_FIELD_INDEX * 4
    struct.pack_into("<I", out, ptr_pos, odd_offset)
    return bytes(out), odd_offset


def test_baseitems_odd_relative_offset_check_scan_signature_and_rebuild(tmp_path):
    clean = _make_odd_heap_baseitems()
    patched_odd, odd_offset = _legacy_file_aligned_append(clean, 0, "磨刀石=1.4E")
    assert odd_offset % 2 == 1

    # check-markers (strict=True) must succeed and recognize the price marker.
    assert names.base_items_look_patched(patched_odd) is True
    entries = names.scan_base_item_names(patched_odd, strict=True)
    assert len(entries) == 1
    assert entries[0].name == "磨刀石=1.4E"
    assert entries[0].name_offset == odd_offset

    # Structure signature and baseline comparison must also work.
    assert (
        names.build_structure_signature(patched_odd)["compatibility_sha256"]
        == names.build_structure_signature(clean)["compatibility_sha256"]
    )

    # build_poe2scout_price_patch.scan_base_items must read odd-offset rows too.
    src_path = tmp_path / "baseitemtypes.datc64"
    src_path.write_bytes(patched_odd)
    scanned = builder.scan_base_items(src_path)
    assert scanned["Metadata/Items/Currency/CurrencyWeaponQuality"] == "磨刀石=1.4E"

    # Rebuilding a new price patch strips the old odd-offset tag and writes an even relative offset.
    prices_csv = tmp_path / "prices.csv"
    prices_csv.write_text(
        "metadata_path,new_name,price\n"
        "Metadata/Items/Currency/CurrencyWeaponQuality,磨刀石=2E,2E\n",
        encoding="utf-8-sig",
    )
    out_zip = tmp_path / "patch.zip"
    out_dat = tmp_path / "patched.datc64"
    names.build_patch(
        source=src_path,
        prices=prices_csv,
        output_zip=out_zip,
        patched_dat=out_dat,
        game_path="data/balance/traditional chinese/baseitemtypes.datc64",
        separator="=",
        keep_existing_price=False,
        mode="append",
        patch_same_name_duplicates=True,
        report=None,
    )
    rebuilt = out_dat.read_bytes()
    rebuilt_entries = names.scan_base_item_names(rebuilt, strict=True)
    assert rebuilt_entries[0].name == "磨刀石=2E"
    assert rebuilt_entries[0].name_offset % 2 == 0
    with zipfile.ZipFile(out_zip) as zf:
        assert zf.read("data/balance/traditional chinese/baseitemtypes.datc64") == rebuilt

    # An unpriced clean third-party localization at an odd offset must report clean,
    # and keeping the unchanged name in apply_replacements_append must pass readback.
    clean_odd, _ = _legacy_file_aligned_append(clean, 0, "磨刀石[自订]")
    assert names.base_items_look_patched(clean_odd) is False
    assert tablet_refs.same_restore_baseline(clean_odd, clean_odd) is True
    kept_entries = names.scan_base_item_names(clean_odd, strict=True)
    unchanged = [
        names.NameReplacement(
            row_index=kept_entries[0].row_index,
            name_start=kept_entries[0].name_start,
            name_end=kept_entries[0].name_end,
            name_offset=kept_entries[0].name_offset,
            name_pointer_pos=kept_entries[0].name_pointer_pos,
            old_name=kept_entries[0].name,
            requested_name=kept_entries[0].name,
            fitted_name=kept_entries[0].name,
            metadata_path=kept_entries[0].metadata_path,
            price="",
        )
    ]
    assert names.apply_replacements_append(clean_odd, unchanged) == clean_odd


def test_words_dat_reads_odd_relative_string_offset(tmp_path):
    row_count = 1
    row = bytearray(builder.WORDS_ROW_SIZE)
    heap = bytearray(b"\xbb" * 8)

    en_off = len(heap)
    heap.extend("Headhunter".encode("utf-16-le") + b"\x00\x00")
    # Insert 1 padding byte so the display string sits at an odd relative offset.
    heap.append(0)
    disp_off = len(heap)
    assert disp_off % 2 == 1
    heap.extend("[50D|獵首]".encode("utf-16-le") + b"\x00\x00")

    struct.pack_into("<I", row, builder.WORDS_EN_NAME_OFFSET, en_off)
    struct.pack_into("<I", row, builder.WORDS_DISPLAY_NAME_OFFSET, disp_off)

    words_path = tmp_path / "words.datc64"
    words_path.write_bytes(struct.pack("<I", row_count) + row + heap)

    info = builder.inspect_words_price_labels(words_path, include_identity=True)
    assert info["readable_rows"] == 1
    assert info["patched"] is True
    assert info["patched_count"] == 1


def test_endgame_maps_reads_odd_relative_rumour_offset():
    row_count = max(rumour.RUMOUR_ROWS) + 2
    row_size = 249
    rows = bytearray(row_count * row_size)
    heap = bytearray(b"\xbb" * 8)
    for idx, row_index in enumerate(rumour.RUMOUR_ROWS):
        if idx == 0:
            heap.append(0)  # Force odd relative offset for the first rumour string.
        offset = len(heap)
        if idx == 0:
            assert offset % 2 == 1
        text = f"閃光的未必是金_{idx}"
        heap.extend(text.encode("utf-16-le") + b"\x00\x00")
        struct.pack_into("<I", rows, row_index * row_size + rumour.RUMOUR_TEXT_OFFSET, offset)
    data = struct.pack("<I", row_count) + bytes(rows) + bytes(heap)

    layout = rumour.detect_endgame_maps_layout(data)
    assert layout.row_size == row_size
    entry0 = rumour.read_rumour_entry(data, layout, 0)
    assert entry0 is not None
    assert entry0.text == "閃光的未必是金_0"
    assert entry0.text_offset % 2 == 1
