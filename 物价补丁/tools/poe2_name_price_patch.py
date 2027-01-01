#!/usr/bin/env python3
"""
Build a PoE2 patch zip that appends price text to item display names.

This does not modify game files directly. It rewrites a local copy of the
target-language BaseItemTypes.datc64 and stores it in a zip with the virtual
path layout used by the GGPK and Bundles2 patch tools.
"""

from __future__ import annotations

import argparse
import csv
import errno
import hashlib
import json
import math
import os
import re
import stat
import struct
import sys
import tempfile
import time
import zipfile
from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Iterable
sys.path.insert(0, str(Path(__file__).resolve().parent))
from poe2_price_labels import PRICE_TEXT_RE, STYLED_PRICE_TEXT_RE
from poe2_tablet_refs import canonical_reference, clean_references, clean_tablet_layer, TYPES as TABLET_TYPES


if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

SCRIPT_DIR = Path(__file__).resolve().parent
PATCH_ROOT = SCRIPT_DIR.parent
DEFAULT_SOURCE = (
    PATCH_ROOT
    / "output"
    / "dat_files_latest"
    / "data"
    / "data_balance_simplified chinese_baseitemtypes.datc64"
)
DEFAULT_GAME_PATH = "data/balance/simplified chinese/baseitemtypes.datc64"
DISPLAY_NAME_FIELD_INDEX = 8
TABLET_METADATA = frozenset(f"Metadata/Items/TowerAugment/{base}Augment" for base in TABLET_TYPES)
STRUCTURE_SIGNATURE_VERSION = 2


_TRANSIENT_REPLACE_WINERRORS = frozenset({5, 32, 33})
_TRANSIENT_REPLACE_ERRNOS = frozenset({errno.EACCES, errno.EBUSY})
_REPLACE_RETRY_DELAYS = (0.05, 0.1, 0.15, 0.2, 0.25, 0.35, 0.5, 0.5, 0.5, 0.5, 0.5)


def _is_transient_replace_error(exc: OSError, dst: Path) -> bool:
    if dst.is_dir():
        return False
    winerror = getattr(exc, "winerror", None)
    if winerror is not None:
        return winerror in _TRANSIENT_REPLACE_WINERRORS
    return isinstance(exc, PermissionError) or exc.errno in _TRANSIENT_REPLACE_ERRNOS


def _clear_readonly(path: Path) -> None:
    try:
        if path.exists() and not path.is_dir():
            os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
    except OSError:
        pass


def safe_unlink(path: Path | str) -> None:
    try:
        Path(path).unlink(missing_ok=True)
    except OSError:
        pass


def replace_file_with_retry(
    src: Path | str,
    dst: Path | str,
    *,
    delays: Iterable[float] = _REPLACE_RETRY_DELAYS,
    sleep_fn=time.sleep,
) -> None:
    src_path = Path(src)
    dst_path = Path(dst)
    retry_delays = tuple(delays)
    for attempt in range(len(retry_delays) + 1):
        try:
            os.replace(src_path, dst_path)
            return
        except OSError as exc:
            if attempt >= len(retry_delays) or not _is_transient_replace_error(exc, dst_path):
                raise
            _clear_readonly(dst_path)
            sleep_fn(retry_delays[attempt])


def atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(
        prefix=f".{path.name}.new-", suffix=".tmp", dir=path.parent
    )
    os.close(handle)
    temp_path = Path(temp_name)
    try:
        temp_path.write_bytes(data)
        replace_file_with_retry(temp_path, path)
    finally:
        safe_unlink(temp_path)


def write_single_entry_zip_atomic(
    output_zip: Path, game_path: str, payload: bytes
) -> None:
    output_zip.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(
        prefix=f".{output_zip.name}.new-", suffix=".zip", dir=output_zip.parent
    )
    os.close(handle)
    temp_path = Path(temp_name)
    try:
        with zipfile.ZipFile(temp_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(game_path.replace("\\", "/"), payload)
        with zipfile.ZipFile(temp_path, "r") as zf:
            if zf.testzip() is not None:
                raise ValueError(f"generated patch zip failed CRC validation: {temp_path}")
        replace_file_with_retry(temp_path, output_zip)
    finally:
        safe_unlink(temp_path)


@dataclass
class BaseItemName:
    row_index: int
    metadata_path: str
    name: str
    name_offset: int
    name_pointer_pos: int
    name_start: int
    name_end: int


@dataclass
class DatLayout:
    row_count: int
    row_size: int
    string_base: int


@dataclass
class NameReplacement:
    row_index: int
    name_start: int
    name_end: int
    name_offset: int
    name_pointer_pos: int
    old_name: str
    requested_name: str
    fitted_name: str
    metadata_path: str
    price: str

    @property
    def slot_chars(self) -> int:
        return (self.name_end - self.name_start) // 2

    @property
    def compacted(self) -> bool:
        return self.requested_name != self.fitted_name


def read_utf16le_z(data: bytes, start: int) -> tuple[str, int]:
    """Find a terminator aligned to the string, including in odd-address heaps."""
    end = data.find(b"\0\0", start)
    while end >= 0 and (end - start) % 2:
        end = data.find(b"\0\0", end + 1)
    if end < 0:
        raise ValueError(f"unterminated UTF-16LE string at 0x{start:x}")
    return data[start:end].decode("utf-16-le"), end


def skip_utf16le_zeroes(data: bytes, start: int) -> int:
    pos = start
    while pos + 1 < len(data) and data[pos] == 0 and data[pos + 1] == 0:
        pos += 2
    return pos


def looks_like_metadata_path(text: str) -> bool:
    return text.startswith("Metadata/Items/")


def has_cjk(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


def detect_base_item_layout(data: bytes) -> DatLayout:
    if len(data) < 16:
        raise ValueError("BaseItemTypes.datc64 is too small")

    row_count = struct.unpack_from("<I", data, 0)[0]
    first_name_rel = struct.unpack_from("<I", data, 4)[0]
    marker = "Metadata/Items/".encode("utf-16-le")
    first_metadata = data.find(marker)
    if first_metadata < 0:
        raise ValueError("cannot find Metadata/Items marker in BaseItemTypes.datc64")

    string_base = first_metadata - first_name_rel
    if string_base <= 4 or string_base >= len(data):
        raise ValueError("cannot detect BaseItemTypes string table")

    row_bytes = string_base - 4
    if row_count <= 0 or row_bytes % row_count != 0:
        raise ValueError("cannot detect fixed row size in BaseItemTypes.datc64")

    row_size = row_bytes // row_count
    if row_size < DISPLAY_NAME_FIELD_INDEX * 4 + 4:
        raise ValueError(f"unexpected BaseItemTypes row size: {row_size}")

    return DatLayout(row_count=row_count, row_size=row_size, string_base=string_base)


def is_valid_string_offset(data: bytes, layout: DatLayout, offset: int) -> bool:
    # DAT pointers are byte offsets relative to string_base. On tables with an
    # odd string_base (e.g. 5921 * 365 + 4 = 0x20fa11), earlier or third-party
    # patchers that padded len(file) % 2 produce valid odd relative offsets.
    absolute = layout.string_base + offset
    return offset >= 0 and absolute + 1 < len(data)


def read_string_offset(data: bytes, layout: DatLayout, offset: int) -> tuple[str, int, int]:
    if not is_valid_string_offset(data, layout, offset):
        raise ValueError(f"invalid string offset: 0x{offset:x}")
    start = layout.string_base + offset
    text, end = read_utf16le_z(data, start)
    return text, start, end


def scan_base_item_names(data: bytes, *, strict: bool = False) -> list[BaseItemName]:
    """Read BaseItemTypes rows and resolve their display-name string pointer."""
    layout = detect_base_item_layout(data)
    entries: list[BaseItemName] = []

    for row_index in range(layout.row_count):
        row_start = 4 + row_index * layout.row_size
        try:
            metadata_offset = struct.unpack_from("<I", data, row_start)[0]
            name_pointer_pos = row_start + DISPLAY_NAME_FIELD_INDEX * 4
            name_offset = struct.unpack_from("<I", data, name_pointer_pos)[0]
            metadata_path, _metadata_start, _metadata_end = read_string_offset(
                data, layout, metadata_offset
            )
            name, name_start, name_end = read_string_offset(data, layout, name_offset)
        except (struct.error, ValueError) as exc:
            if strict:
                raise ValueError(f"cannot read BaseItemTypes name in row {row_index}") from exc
            continue

        if not looks_like_metadata_path(metadata_path):
            continue

        if strict or is_display_name(name):
            entries.append(
                BaseItemName(
                    row_index=row_index,
                    metadata_path=metadata_path,
                    name=name,
                    name_offset=name_offset,
                    name_pointer_pos=name_pointer_pos,
                    name_start=name_start,
                    name_end=name_end,
                )
            )

    return entries


def is_display_name(name: str) -> bool:
    # A long name that was valid before appending a label must still be
    # discoverable for refresh, restore and detection of a dirty baseline.
    return bool(name and not name.startswith("Metadata/") and
                (len(name) <= 160 or len(strip_existing_price_suffix(name, "=")) <= 160))


def build_structure_signature(data: bytes) -> dict[str, int | str]:
    """Return a compatibility signature for a BaseItemTypes.datc64 table.

    Display-name pointers are deliberately excluded from the fixed-row digest,
    and the variable-length string table is not hashed as a whole.  Price
    patches may therefore repoint display names to strings appended to the end
    of the file without making the underlying table look incompatible.
    """
    layout = detect_base_item_layout(data)
    metadata_hasher = hashlib.sha256()
    fixed_rows_hasher = hashlib.sha256()
    display_name_offset = DISPLAY_NAME_FIELD_INDEX * 4

    for row_index in range(layout.row_count):
        row_start = 4 + row_index * layout.row_size
        row_end = row_start + layout.row_size
        name_pointer_pos = row_start + display_name_offset
        metadata_offset = struct.unpack_from("<I", data, row_start)[0]
        metadata_path, _metadata_start, _metadata_end = read_string_offset(
            data, layout, metadata_offset
        )
        if not metadata_path.lower().startswith("metadata/items/"):
            raise ValueError(
                f"unexpected BaseItemTypes metadata path in row {row_index}: "
                f"{metadata_path!r}"
            )

        encoded_path = metadata_path.encode("utf-8")
        metadata_hasher.update(struct.pack("<I", len(encoded_path)))
        metadata_hasher.update(encoded_path)
        fixed_rows_hasher.update(data[row_start:name_pointer_pos])
        if metadata_path in TABLET_METADATA and layout.row_size >= 48:
            reference = read_string_offset(data, layout, struct.unpack_from("<Q", data, row_start + 40)[0])[0]
            canonical = canonical_reference(metadata_path, reference)
            fixed_rows_hasher.update(data[name_pointer_pos + 4:row_start + 40])
            fixed_rows_hasher.update(canonical.encode("utf-8") + b"\0")
            fixed_rows_hasher.update(data[row_start + 48:row_end])
        else:
            fixed_rows_hasher.update(data[name_pointer_pos + 4 : row_end])

    metadata_paths_sha256 = metadata_hasher.hexdigest()
    fixed_rows_sha256 = fixed_rows_hasher.hexdigest()
    compatibility_source = "\n".join(
        (
            str(STRUCTURE_SIGNATURE_VERSION),
            str(layout.row_count),
            str(layout.row_size),
            metadata_paths_sha256,
            fixed_rows_sha256,
        )
    ).encode("ascii")

    return {
        "signature_version": STRUCTURE_SIGNATURE_VERSION,
        "row_count": layout.row_count,
        "row_size": layout.row_size,
        "metadata_paths_sha256": metadata_paths_sha256,
        "fixed_rows_sha256": fixed_rows_sha256,
        "compatibility_sha256": hashlib.sha256(compatibility_source).hexdigest(),
    }


def print_structure_signature(source: Path) -> None:
    signature = build_structure_signature(source.read_bytes())
    print(json.dumps(signature, ensure_ascii=False, sort_keys=True))


def load_price_rows(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        if not reader.fieldnames:
            raise ValueError("prices csv has no header")
        rows = []
        for row in reader:
            clean = {k.strip(): (v or "").strip() for k, v in row.items() if k}
            if any(clean.values()):
                rows.append(clean)
        return rows


_PRICE_RE = re.compile(r"^\s*([0-9]+(?:\.[0-9]+)?)([A-Za-z]+)\s*$")
_EQUALS_PRICE_SUFFIX = re.compile(rf"={STYLED_PRICE_TEXT_RE}(?=\s*\Z)")
_COLOR_PRICE_RE = re.compile(r"^\s*(<1|[0-9]+(?:\.[0-9]+)?)([CDE])\s*$")
_DEFAULT_T0_DIVINE = Decimal("10")
_DEFAULT_HIGH_C_CHAOS = Decimal("10")
_MIN_DYNAMIC_SAMPLE_SIZE = 8

# Wire order: low (E / POE1 <1C), C, high C, D, top D. Keep automatic
# entries as native game styles, including the two-layer top price.
DEFAULT_PALETTE = ("auto",) * 5
_NATIVE_STYLES = ((), ("cold",), ("prophecy",), ("rare",), ("fire", "gradient:rare"))


def parse_price_palette(value: str) -> tuple[str, ...]:
    fields = value.split(",")
    if len(fields) != 5 or any(not re.fullmatch(r"auto|[0-9a-fA-F]{6}", item) for item in fields):
        raise ValueError("配色需提供五档，以逗号分隔，每档使用 auto 或六位十六进制颜色")
    return tuple(item if item == "auto" else item.upper() for item in fields)


@dataclass(frozen=True)
class PriceColorThresholds:
    t0_divine: Decimal = _DEFAULT_T0_DIVINE
    high_c_chaos: Decimal = _DEFAULT_HIGH_C_CHAOS
    divine_exalted: Decimal = Decimal("0")
    chaos_exalted: Decimal = Decimal("0")
    source: str = "default"
    # POE1 changes units at 0.1D. Its rate has no Exalted component.
    divine_chaos: Decimal | None = None
    palette: tuple[str, ...] = DEFAULT_PALETTE

    def to_report_dict(self) -> dict[str, str]:
        report = {
            "t0_divine": str(self.t0_divine),
            "high_c_chaos": str(self.high_c_chaos),
            "source": self.source,
        }
        if self.divine_chaos is not None:
            report["divine_chaos"] = str(self.divine_chaos)
        else:
            report.update(divine_exalted=str(self.divine_exalted), chaos_exalted=str(self.chaos_exalted))
        return report


def _parse_decimal_rate(value: Decimal | int | float | str | None) -> Decimal:
    if value is None or value == "":
        return Decimal("0")
    if isinstance(value, Decimal):
        return value if value.is_finite() and value > 0 and -18 <= value.adjusted() <= 18 else Decimal("0")
    try:
        parsed = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        return Decimal("0")
    return parsed if parsed.is_finite() and parsed > 0 and -18 <= parsed.adjusted() <= 18 else Decimal("0")


def _log_percentile(values: list[float], quantile: float) -> Decimal:
    ordered = sorted(v for v in values if v > 0 and math.isfinite(v))
    if not ordered:
        raise ValueError("positive values required for log percentile")
    pos = (len(ordered) - 1) * quantile
    lo = int(math.floor(pos))
    hi = min(len(ordered) - 1, lo + 1)
    frac = pos - lo
    interpolated = math.exp(math.log(ordered[lo]) * (1.0 - frac) + math.log(ordered[hi]) * frac)
    return Decimal(f"{interpolated:.4f}").normalize()


def compute_poe1_price_color_thresholds(
    prices: Iterable[str], divine_chaos: Decimal | str | None,
) -> PriceColorThresholds:
    """Use one observation per market item, before expansion to DAT aliases."""
    rate = _parse_decimal_rate(divine_chaos)
    c_values, d_values = [], []
    for price in prices:
        match = _COLOR_PRICE_RE.fullmatch(price)
        if not match or match[1] == "<1" or match[2] == "E":
            continue
        value = float(match[1])
        if math.isfinite(value) and value > 0:
            (d_values if match[2] == "D" else c_values).append(value)

    # The C band ends at 0.1D, not 1D. A skewed sample or an expensive
    # outlier should never move the high-C band beyond the switch to D.
    c_ceiling = rate / 10
    market_c = len(c_values) >= _MIN_DYNAMIC_SAMPLE_SIZE
    market_d = len(d_values) >= _MIN_DYNAMIC_SAMPLE_SIZE
    high_c = _log_percentile(c_values, 0.80) if market_c else _DEFAULT_HIGH_C_CHAOS
    t0 = _log_percentile(d_values, 0.85) if market_d else _DEFAULT_T0_DIVINE
    if rate > 0:
        if not market_c:
            high_c = c_ceiling / 2
        high_c = min(c_ceiling * Decimal("0.85"), max(c_ceiling.sqrt(), high_c))
        if not market_d:
            t0 = min(Decimal("25"), rate.sqrt() * Decimal("0.6"))

    def boundary(value: Decimal, floor: str) -> Decimal:
        return max(Decimal(floor), value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    market = market_c or market_d
    return PriceColorThresholds(
        t0_divine=boundary(t0, "3"),
        high_c_chaos=boundary(high_c, "1.01"),
        divine_chaos=rate,
        source=("dynamic-market+rates" if market else "dynamic-rates") if rate
               else ("dynamic-market" if market else "default"),
    )


def compute_price_color_thresholds(
    price_rows: list[dict[str, str]],
    divine_exalted: Decimal | int | float | str | None = None,
    chaos_exalted: Decimal | int | float | str | None = None,
) -> PriceColorThresholds:
    """Compute dynamic D/C color boundaries from full-market prices and live D/C/E rates."""
    de = _parse_decimal_rate(divine_exalted)
    ce = _parse_decimal_rate(chaos_exalted)
    dc = (de / ce) if (de > 0 and ce > 0 and de > ce) else Decimal("0")

    d_values: list[float] = []
    c_values: list[float] = []
    for row in price_rows:
        price = (row.get("price") or "").strip()
        match = _COLOR_PRICE_RE.fullmatch(price)
        if not match:
            continue
        number_text, unit = match.groups()
        if number_text == "<1":
            continue
        try:
            numeric = float(Decimal(number_text))
        except (InvalidOperation, ValueError):
            continue
        if numeric <= 0 or not math.isfinite(numeric):
            continue
        if unit == "D":
            d_values.append(numeric)
        elif unit == "C":
            c_values.append(numeric)

    used_market = False
    used_rates = False

    if len(d_values) >= _MIN_DYNAMIC_SAMPLE_SIZE:
        t0_divine = max(_log_percentile(d_values, 0.85), Decimal("3"))
        used_market = True
    elif de > 0:
        rate_t0 = min(25.0, max(3.0, math.sqrt(float(de)) * 0.8))
        t0_divine = Decimal(f"{rate_t0:.2f}").normalize()
        used_rates = True
    else:
        t0_divine = _DEFAULT_T0_DIVINE

    if dc > Decimal("1"):
        dc_float = float(dc)
        geo_c = Decimal(f"{math.sqrt(dc_float):.4f}").normalize()
        cap_c = Decimal(f"{dc_float * 0.85:.4f}").normalize()
        rate_c = max(geo_c, Decimal(f"{dc_float * 0.25:.4f}").normalize())
        if len(c_values) >= _MIN_DYNAMIC_SAMPLE_SIZE:
            high_c_chaos = min(cap_c, max(_log_percentile(c_values, 0.80), geo_c))
            used_market = True
            used_rates = True
        else:
            high_c_chaos = min(cap_c, rate_c)
            used_rates = True
    else:
        if len(c_values) >= _MIN_DYNAMIC_SAMPLE_SIZE:
            high_c_chaos = max(_log_percentile(c_values, 0.80), Decimal("2"))
            used_market = True
        else:
            high_c_chaos = _DEFAULT_HIGH_C_CHAOS

    if used_market and used_rates:
        source = "dynamic-market+rates"
    elif used_market:
        source = "dynamic-market"
    elif used_rates:
        source = "dynamic-rates"
    else:
        source = "default"

    return PriceColorThresholds(
        t0_divine=t0_divine,
        high_c_chaos=high_c_chaos,
        divine_exalted=de,
        chaos_exalted=ce,
        source=source,
    )


def style_price(clean: str, unit: str, value: Decimal, active: PriceColorThresholds,
                *, csd: bool = False) -> str:
    """Select the tier before applying overrides. Only CSD doubles braces."""
    if unit == "E" or (active.divine_chaos is not None and value <= 0):
        tier = 0
    elif unit == "C":
        tier = 2 if value >= active.high_c_chaos else 1
    elif unit == "D":
        if value >= active.t0_divine:
            tier = 4
        elif active.divine_chaos is not None and value < 1:
            tier = 2
        else:
            tier = 3
    else:
        return clean
    color = active.palette[tier]
    tags = _NATIVE_STYLES[tier]
    if color != "auto":
        r, g, b = bytes.fromhex(color)
        tags = (f"rgb({r},{g},{b})",)
    if csd and unit == "D":
        tags = ("b", *tags)
    opening, closing = ("{{", "}}") if csd else ("{", "}")
    for tag in reversed(tags):
        clean = f"<{tag}>" + opening + clean + closing
    return clean


def format_colored_price(
    price: str, thresholds: PriceColorThresholds | None = None
) -> str:
    """Color only the price, leaving item names and separators untouched."""
    clean = price.strip()
    match = _COLOR_PRICE_RE.fullmatch(clean)
    if not match:
        return clean
    number_text, unit = match.groups()
    value = Decimal("0") if number_text == "<1" else Decimal(number_text)
    return style_price(clean, unit, value, thresholds or PriceColorThresholds())


def unique_texts(values: list[str]) -> list[str]:
    seen: set[str] = set()
    output: list[str] = []
    for value in values:
        if value and value not in seen:
            seen.add(value)
            output.append(value)
    return output


def compact_price_variants(price: str) -> list[str]:
    """Return price strings from most precise to shortest readable form."""
    clean = price.strip()
    variants = [clean]
    match = _PRICE_RE.match(clean)
    if not match:
        return unique_texts(variants)

    number_text, unit = match.groups()
    stripped = number_text.rstrip("0").rstrip(".") if "." in number_text else number_text
    variants.append(f"{stripped}{unit}")
    if stripped.startswith("0."):
        variants.append(f"{stripped[1:]}{unit}")

    try:
        number = Decimal(number_text)
    except (InvalidOperation, ValueError):
        number = Decimal("0")

    if number >= Decimal("10"):
        rounded = number.quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        variants.append(f"{rounded}{unit}")
    elif Decimal("0") < number < Decimal("1"):
        variants.append(f"<1{unit}")

    return unique_texts(variants)


def strip_existing_price_suffix(name: str, separator: str) -> str:
    # Third-party fonts and translations may use intentional trailing line
    # breaks. Repeatedly remove trailing price suffixes (including stacked
    # labels left by older patchers) while preserving those trailing breaks.
    if separator not in name:
        return name
    pattern = (_EQUALS_PRICE_SUFFIX if separator == "=" else
               re.compile(rf"{re.escape(separator)}{STYLED_PRICE_TEXT_RE}(?=\s*\Z)"))
    current = name
    while True:
        updated = pattern.sub("", current)
        if updated == current:
            return current
        current = updated


def append_price_suffix(
    name: str,
    separator: str,
    price: str,
    colorize: bool = False,
    color_thresholds: PriceColorThresholds | None = None,
) -> str:
    end = len(name.rstrip())
    rendered_price = (
        format_colored_price(price, color_thresholds) if colorize else price
    )
    return f"{name[:end]}{separator}{rendered_price}{name[end:]}"


def fit_name_with_price(
    base_name: str,
    requested_name: str,
    price: str,
    separator: str,
    max_chars: int,
) -> str | None:
    """Fit display text into the original UTF-16 string slot without growing datc64."""
    candidates: list[str] = []

    def prefix(units: int) -> str:
        # A supplementary character consumes two UTF-16 code units. If a
        # prefix ends between the surrogate pair, omit that character.
        return base_name.encode("utf-16-le")[:2 * units].decode("utf-16-le", errors="ignore")

    def add(value: str) -> None:
        if value and len(value.encode("utf-16-le")) <= 2 * max_chars:
            candidates.append(value)

    add(requested_name)

    if price:
        for price_text in compact_price_variants(price):
            add(f"{base_name}{separator}{price_text}")
            add(f"{base_name}{price_text}")

        for price_text in compact_price_variants(price):
            room = max_chars - len((separator + price_text).encode("utf-16-le")) // 2
            if room > 0:
                add(f"{prefix(room)}{separator}{price_text}")

            room = max_chars - len(price_text)
            if room > 0:
                add(f"{prefix(room)}{price_text}")

        for price_text in compact_price_variants(price):
            add(price_text)

    add(prefix(max_chars))
    fitted = unique_texts(candidates)
    return fitted[0] if fitted else None


def build_replacements(
    entries: list[BaseItemName],
    price_rows: list[dict[str, str]],
    separator: str,
    keep_existing_price: bool,
    mode: str,
    patch_same_name_duplicates: bool,
    preserve_unmatched_existing_price: bool = False,
    clear_price_paths: set[str] | None = None,
    colorize_price: bool = False,
    divine_exalted: Decimal | int | float | str | None = None,
    chaos_exalted: Decimal | int | float | str | None = None,
    color_thresholds: PriceColorThresholds | None = None,
) -> tuple[list[NameReplacement], list[str]]:
    active_thresholds = (
        color_thresholds
        if color_thresholds is not None
        else compute_price_color_thresholds(
            price_rows,
            divine_exalted=divine_exalted,
            chaos_exalted=chaos_exalted,
        )
        if colorize_price and mode == "append"
        else None
    )
    by_path = {entry.metadata_path.lower(): entry for entry in entries}
    by_name: dict[str, list[BaseItemName]] = {}
    if any(not row.get("metadata_path") and row.get("name") for row in price_rows):
        for entry in entries:
            lookup_names = [entry.name]
            if keep_existing_price:
                lookup_names.append(strip_existing_price_suffix(entry.name, separator))
            for lookup_name in unique_texts(lookup_names):
                by_name.setdefault(lookup_name, []).append(entry)

    replacements: list[NameReplacement] = []
    warnings: list[str] = []
    seen_rows: set[int] = set()

    for idx, row in enumerate(price_rows, start=2):
        metadata_path = row.get("metadata_path", "")
        name = row.get("name", "")
        price = row.get("price", "")
        new_name = row.get("new_name", "")
        if not price and not new_name:
            warnings.append(f"line {idx}: skipped, price/new_name is empty")
            continue

        entry: BaseItemName | None = None
        target_entries: list[BaseItemName] = []
        if metadata_path:
            entry = by_path.get(metadata_path.lower())
            if entry is None:
                warnings.append(f"line {idx}: metadata_path not found: {metadata_path}")
                continue
            target_entries = [entry]
        elif name:
            matches = by_name.get(name, [])
            if len(matches) == 1:
                entry = matches[0]
            elif len(matches) > 1:
                if patch_same_name_duplicates:
                    entry = matches[0]
                    target_entries = matches
                else:
                    warnings.append(
                        f"line {idx}: name is ambiguous, use metadata_path: {name}"
                    )
                    continue
            else:
                warnings.append(f"line {idx}: name not found: {name}")
                continue
        else:
            warnings.append(f"line {idx}: need metadata_path or name")
            continue

        if patch_same_name_duplicates and not metadata_path:
            duplicate_name = (
                strip_existing_price_suffix(entry.name, separator)
                if keep_existing_price
                else entry.name
            )
            target_entries = by_name.get(duplicate_name, [entry])
        elif not target_entries:
            target_entries = [entry]

        for target_entry in target_entries:
            if target_entry.row_index in seen_rows:
                continue
            if (
                keep_existing_price
                and mode == "fixed"
                and re.fullmatch(PRICE_TEXT_RE, target_entry.name.strip())
            ):
                seen_rows.add(target_entry.row_index)
                warnings.append(
                    f"line {idx}: skipped fixed-slot price-only row because the original "
                    f"localized name is not recoverable: {target_entry.metadata_path}"
                )
                continue
            seen_rows.add(target_entry.row_index)

            target_old_name = target_entry.name
            if keep_existing_price:
                target_old_name = strip_existing_price_suffix(
                    target_old_name, separator
                )
            target_requested_name = new_name or append_price_suffix(
                target_old_name,
                separator,
                price,
                colorize=colorize_price and mode == "append",
                color_thresholds=active_thresholds,
            )
            slot_chars = (target_entry.name_end - target_entry.name_start) // 2
            if mode == "append":
                fitted_name = target_requested_name
            else:
                fitted_name = fit_name_with_price(
                    base_name=target_old_name,
                    requested_name=target_requested_name,
                    price=price,
                    separator=separator,
                    max_chars=slot_chars,
                )
            if not fitted_name:
                warnings.append(
                    f"line {idx}: skipped, cannot fit text into {slot_chars} chars: {target_entry.name}"
                )
                continue

            if mode != "append" and fitted_name != target_requested_name:
                warnings.append(
                    f"line {idx}: compacted to fixed slot ({slot_chars} chars): "
                    f"{target_requested_name} -> {fitted_name}"
                )
            replacements.append(
                NameReplacement(
                    row_index=target_entry.row_index,
                    name_start=target_entry.name_start,
                    name_end=target_entry.name_end,
                    name_offset=target_entry.name_offset,
                    name_pointer_pos=target_entry.name_pointer_pos,
                    old_name=target_entry.name,
                    requested_name=target_requested_name,
                    fitted_name=fitted_name,
                    metadata_path=target_entry.metadata_path,
                    price=price,
                )
            )

    if keep_existing_price:
        for entry in entries:
            if entry.row_index in seen_rows:
                continue
            stripped_name = strip_existing_price_suffix(entry.name, separator)
            if stripped_name == entry.name:
                continue
            retained = ""
            # Preserve an absent quote on a partial refresh, but do not keep
            # the previous palette after the user changes or resets colors.
            if (preserve_unmatched_existing_price
                    and (not clear_price_paths or entry.metadata_path not in clear_price_paths)
                    and entry.metadata_path != "Metadata/Items/Currency/CurrencyRerollRare"):
                if separator != "=":
                    continue
                suffix = _EQUALS_PRICE_SUFFIX.search(entry.name)
                quote = re.search(PRICE_TEXT_RE, suffix.group()) if suffix else None
                if not quote:
                    continue
                retained = quote.group()
                stripped_name = append_price_suffix(
                    stripped_name,
                    separator,
                    retained,
                    bool(active_thresholds),
                    active_thresholds,
                )
                if stripped_name == entry.name:
                    continue
            seen_rows.add(entry.row_index)
            replacements.append(
                NameReplacement(
                    row_index=entry.row_index,
                    name_start=entry.name_start,
                    name_end=entry.name_end,
                    name_offset=entry.name_offset,
                    name_pointer_pos=entry.name_pointer_pos,
                    old_name=entry.name,
                    requested_name=stripped_name,
                    fitted_name=stripped_name,
                    metadata_path=entry.metadata_path,
                    price=retained,
                )
            )

    return replacements, warnings


def append_utf16le_string(output: bytearray, layout: DatLayout, text: str) -> int:
    # DAT pointers are relative to the heap. A 365-byte row and an odd row
    # count put the heap at an odd file address, even for valid UTF-16 data.
    if (len(output) - layout.string_base) % 2:
        output.append(0)
    offset = len(output) - layout.string_base
    if offset < 0 or offset > 0xFFFFFFFF:
        raise ValueError("appended string offset is out of uint32 range")
    output.extend(text.encode("utf-16-le"))
    output.extend(b"\x00\x00\x00\x00")
    return offset


def reuse_or_append_tablet_string(output: bytearray, layout: DatLayout, text: str) -> int:
    """Reuse complete tablet labels and paths after clearing the previous layer."""
    # Limit the heap search to the eight supported tablets. A global search for
    # every currency name would scale poorly. Never rewrite a shared string.
    encoded = text.encode("utf-16-le") + b"\x00\x00"
    pos = output.find(encoded, layout.string_base)
    while pos >= 0:
        offset = pos - layout.string_base
        if (is_valid_string_offset(output, layout, offset) and offset % 2 == 0 and offset <= 0xFFFFFFFF
                and (offset == 0 or output[pos - 2:pos] == b"\x00\x00")):
            return offset
        pos = output.find(encoded, pos + 1)
    return append_utf16le_string(output, layout, text)


def apply_replacements_append(data: bytes, replacements: list[NameReplacement]) -> bytes:
    layout = detect_base_item_layout(data)
    output = bytearray(data)
    appended_offsets: dict[str, int] = {}

    for replacement in sorted(replacements, key=lambda item: item.row_index):
        current_offset = struct.unpack_from("<I", output, replacement.name_pointer_pos)[0]
        if current_offset != replacement.name_offset:
            raise ValueError(
                f"display-name pointer changed for row {replacement.row_index}: "
                f"0x{current_offset:x} != 0x{replacement.name_offset:x}"
            )

        if replacement.fitted_name == replacement.old_name:
            new_offset = replacement.name_offset
        else:
            new_offset = appended_offsets.get(replacement.fitted_name)
            if new_offset is None:
                if replacement.metadata_path in TABLET_METADATA:
                    new_offset = reuse_or_append_tablet_string(output, layout, replacement.fitted_name)
                else:
                    new_offset = append_utf16le_string(output, layout, replacement.fitted_name)
                appended_offsets[replacement.fitted_name] = new_offset
        struct.pack_into("<I", output, replacement.name_pointer_pos, new_offset)

    # A ZIP CRC only verifies transport. Check what the game would resolve
    # through every changed pointer before returning a publishable table.
    for replacement in replacements:
        pointer = struct.unpack_from("<I", output, replacement.name_pointer_pos)[0]
        if not is_valid_string_offset(output, layout, pointer) or not output.startswith(
            replacement.fitted_name.encode("utf-16-le") + b"\x00\x00", layout.string_base + pointer
        ):
            raise ValueError(f"display-name readback failed for {replacement.metadata_path}")
    return bytes(output)


def apply_replacements_fixed(data: bytes, replacements: list[NameReplacement]) -> bytes:
    output = bytearray(data)
    unique_replacements: dict[tuple[int, int], NameReplacement] = {}
    for replacement in replacements:
        key = (replacement.name_start, replacement.name_end)
        existing = unique_replacements.get(key)
        if existing is None:
            unique_replacements[key] = replacement
            continue
        if existing.fitted_name != replacement.fitted_name:
            raise ValueError(
                f"conflicting fixed-slot replacements at 0x{replacement.name_start:x}: "
                f"{existing.fitted_name!r} != {replacement.fitted_name!r}"
            )

    for replacement in sorted(
        unique_replacements.values(), key=lambda item: item.name_start, reverse=True
    ):
        start = replacement.name_start
        end = replacement.name_end
        old_name = replacement.old_name
        new_name = replacement.fitted_name
        old_bytes = old_name.encode("utf-16-le")
        current = bytes(output[start:end])
        if current != old_bytes:
            raise ValueError(
                f"name bytes changed at 0x{start:x}; expected {old_name!r}"
            )
        new_bytes = new_name.encode("utf-16-le")
        if len(new_bytes) > len(old_bytes):
            raise ValueError(
                f"fixed-slot replacement overflow at 0x{start:x}: "
                f"{new_name!r} > {old_name!r}"
            )
        output[start:end] = new_bytes + (b"\x00" * (len(old_bytes) - len(new_bytes)))
    return bytes(output)


# Keep the legacy PowerShell probe's case-insensitive suffix, standalone price
# and compact fixed-width rules. The latter counts UTF-16 code units.
_PRICE_MARKER = re.compile(rf"(?:^|=){STYLED_PRICE_TEXT_RE}\Z", re.IGNORECASE)
_COMPACT_PRICE_MARKER = re.compile(rf"{PRICE_TEXT_RE}\Z", re.IGNORECASE)


def has_price_marker(name: str) -> bool:
    name = name.rstrip()
    return bool(_PRICE_MARKER.search(name) or (
        len(name) <= 12 and _COMPACT_PRICE_MARKER.search(name)
        and len(name.encode("utf-16-le")) <= 24
    ))


def base_items_look_patched(data: bytes) -> bool:
    """Inspect the same names and tablet pointers as the CSV export, in memory."""
    entries = scan_base_item_names(data, strict=True)
    if not entries:
        raise ValueError("no BaseItemTypes metadata rows to inspect")
    cleaned = clean_tablet_layer(data)
    for entry in entries:
        if not is_display_name(entry.name):
            continue
        start = entry.name_pointer_pos
        if data[start:start + 16] != cleaned[start:start + 16] or has_price_marker(entry.name):
            return True
    return False


def export_names(source: Path, output: Path) -> None:
    data = source.read_bytes()
    cleaned = clean_tablet_layer(data)
    entries = scan_base_item_names(data)
    with output.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=["metadata_path", "name", "tablet_reference_patched"])
        writer.writeheader()
        for entry in entries:
            writer.writerow(
                {"metadata_path": entry.metadata_path, "name": entry.name,
                 "tablet_reference_patched": data[entry.name_pointer_pos:entry.name_pointer_pos + 16]
                 != cleaned[entry.name_pointer_pos:entry.name_pointer_pos + 16]}
            )
    print(f"exported {output} ({len(entries)} names)")


def build_patch(
    source: Path,
    prices: Path,
    output_zip: Path,
    patched_dat: Path | None,
    game_path: str,
    separator: str,
    keep_existing_price: bool,
    mode: str,
    patch_same_name_duplicates: bool,
    report: Path | None,
    preserve_unmatched_existing_price: bool = False,
    clear_price_paths: set[str] | None = None,
    colorize_price: bool = False,
    divine_exalted: Decimal | int | float | str | None = None,
    chaos_exalted: Decimal | int | float | str | None = None,
    color_thresholds: PriceColorThresholds | None = None,
    source_data: bytes | None = None,
    published_zip: Path | None = None,
    price_palette: tuple[str, ...] = DEFAULT_PALETTE,
) -> None:
    # Every invocation builds a complete patch for the current selection.  The
    # caller may publish this staging result atomically after all optional layers
    # are done, so never reuse stale entries from a previous invocation.
    data = clean_tablet_layer(source.read_bytes() if source_data is None else source_data)
    entries = scan_base_item_names(data)
    rows = load_price_rows(prices)
    effective_colorize = bool(colorize_price and mode == "append")
    if not effective_colorize:
        color_thresholds = None
    elif color_thresholds is None:
        color_thresholds = compute_price_color_thresholds(
            rows,
            divine_exalted=divine_exalted,
            chaos_exalted=chaos_exalted,
        )
    if color_thresholds and price_palette != DEFAULT_PALETTE:
        color_thresholds = replace(color_thresholds, palette=price_palette)
    replacements, warnings = build_replacements(
        entries,
        rows,
        separator,
        keep_existing_price,
        mode,
        patch_same_name_duplicates,
        preserve_unmatched_existing_price,
        clear_price_paths,
        colorize_price=effective_colorize,
        color_thresholds=color_thresholds,
    )
    if not replacements:
        write_single_entry_zip_atomic(output_zip, game_path, data)
        info = {
            "source": str(source),
            "output_zip": str(published_zip or output_zip),
            "game_path": game_path.replace("\\", "/"),
            "mode": mode,
            "fixed_length": mode == "fixed",
            "append_string_table": mode == "append",
            "colorize_price": effective_colorize,
            "color_thresholds": color_thresholds.to_report_dict() if color_thresholds else None,
            "source_size": len(data),
            "patched_size": len(data),
            "size_delta": 0,
            "patched_names": 0,
            "patch_same_name_duplicates": patch_same_name_duplicates,
            "full_text_names": 0,
            "compacted_names": 0,
            "replacements": [],
            "warnings": warnings + ["no replacements were generated"],
            "zip_written": True,
        }
        if report:
            report.parent.mkdir(parents=True, exist_ok=True)
            report.write_text(
                json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        if patched_dat:
            atomic_write_bytes(patched_dat, data)
        print("patched names: 0")
        print("zip written: yes (unchanged BaseItemTypes)")
        print("warnings:")
        for warning in info["warnings"]:
            print(f"  - {warning}")
        return

    if mode == "append":
        patched = apply_replacements_append(data, replacements)
    else:
        patched = apply_replacements_fixed(data, replacements)
        if len(patched) != len(data):
            raise ValueError(
                f"patched datc64 size changed: {len(data)} -> {len(patched)}"
            )
    write_single_entry_zip_atomic(output_zip, game_path, patched)

    if patched_dat:
        atomic_write_bytes(patched_dat, patched)

    info = {
        "source": str(source),
        "output_zip": str(published_zip or output_zip),
        "game_path": game_path.replace("\\", "/"),
        "mode": mode,
        "fixed_length": mode == "fixed",
        "append_string_table": mode == "append",
        "colorize_price": effective_colorize,
        "color_thresholds": (
            color_thresholds.to_report_dict() if color_thresholds is not None else None
        ),
        "source_size": len(data),
        "patched_size": len(patched),
        "size_delta": len(patched) - len(data),
        "patched_names": len(replacements),
        "patch_same_name_duplicates": patch_same_name_duplicates,
        "full_text_names": sum(1 for item in replacements if not item.compacted),
        "compacted_names": sum(1 for item in replacements if item.compacted),
        "replacements": [
            {
                "metadata_path": replacement.metadata_path,
                "row_index": replacement.row_index,
                "old_name": replacement.old_name,
                "requested_name": replacement.requested_name,
                "new_name": replacement.fitted_name,
                "price": replacement.price,
                "slot_chars": replacement.slot_chars,
                "compacted": replacement.compacted,
                "offset": f"0x{replacement.name_start:x}",
                "old_string_offset": f"0x{replacement.name_offset:x}",
                "pointer_offset": f"0x{replacement.name_pointer_pos:x}",
            }
            for replacement in replacements
        ],
        "warnings": warnings,
        "zip_written": True,
    }
    if report:
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"patched names: {len(replacements)}")
    print(f"full text: {info['full_text_names']}")
    print(f"compacted: {info['compacted_names']}")
    print(f"dat size: {len(data)} -> {len(patched)}")
    print(f"mode: {mode}")
    if published_zip is None:
        print(f"written: {output_zip}")
    if warnings:
        print("warnings:")
        for warning in warnings:
            print(f"  - {warning}")


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Generate a PoE2 item-name price patch zip."
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    export = sub.add_parser("export", help="export current item names to csv")
    export.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    export.add_argument("--output", type=Path, default=Path("baseitem_names_tc.csv"))

    check = sub.add_parser("check-markers", help="inspect price labels and tablet redirects without exporting names")
    check.add_argument("--source", type=Path, required=True)

    signature = sub.add_parser(
        "signature", help="print BaseItemTypes structure compatibility JSON"
    )
    signature.add_argument("--source", type=Path, default=DEFAULT_SOURCE)

    build = sub.add_parser("build", help="build patch zip from prices csv")
    build.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    build.add_argument("--prices", type=Path, default=Path("prices.csv"))
    build.add_argument("--output-zip", type=Path, default=Path("物价补丁.zip"))
    build.add_argument("--patched-dat", type=Path)
    build.add_argument("--game-path", default=DEFAULT_GAME_PATH)
    build.add_argument("--separator", default="=")
    build.add_argument("--keep-existing-price", action="store_true")
    build.add_argument("--clear-price-paths", type=Path,
                       help="JSON array of paths with confirmed hidden or quarantined quotes")
    build.add_argument(
        "--preserve-unmatched-existing-price",
        action="store_true",
        help="keep old price labels for rows absent from a degraded partial price result",
    )
    build.add_argument(
        "--no-patch-same-name-duplicates",
        action="store_true",
        help="only patch the exact metadata_path row, not other rows with the same display name",
    )
    build.add_argument(
        "--mode",
        choices=["append", "fixed"],
        default="append",
        help=(
            "append writes new names at the end of the datc64 string table and "
            "updates row pointers; fixed overwrites the original string slot only"
        ),
    )
    build.add_argument("--price-palette", type=parse_price_palette, default=DEFAULT_PALETTE)
    build.add_argument(
        "--colorize-price",
        action="store_true",
        help="wrap appended D/C price suffixes in POE2 inline color markup (append mode only)",
    )
    build.add_argument(
        "--divine-exalted",
        default="",
        help="optional live 1D -> E exchange rate used for dynamic color thresholds",
    )
    build.add_argument(
        "--chaos-exalted",
        default="",
        help="optional live 1C -> E exchange rate used for dynamic color thresholds",
    )
    build.add_argument("--report", type=Path, default=Path("price_patch.report.json"))

    return parser.parse_args(argv)


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    if args.cmd == "export":
        export_names(args.source, args.output)
    elif args.cmd == "check-markers":
        print("patched" if base_items_look_patched(args.source.read_bytes()) else "clean")
    elif args.cmd == "signature":
        print_structure_signature(args.source)
    elif args.cmd == "build":
        build_patch(
            source=args.source,
            prices=args.prices,
            output_zip=args.output_zip,
            patched_dat=args.patched_dat,
            game_path=args.game_path,
            separator=args.separator,
            keep_existing_price=args.keep_existing_price,
            mode=args.mode,
            patch_same_name_duplicates=not args.no_patch_same_name_duplicates,
            report=args.report,
            preserve_unmatched_existing_price=args.preserve_unmatched_existing_price,
            clear_price_paths=(set(json.loads(args.clear_price_paths.read_text(encoding="utf-8")))
                               if args.clear_price_paths else None),
            colorize_price=args.colorize_price,
            price_palette=args.price_palette,
            divine_exalted=args.divine_exalted,
            chaos_exalted=args.chaos_exalted,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
