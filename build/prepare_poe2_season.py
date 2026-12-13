"""Prepare an international PoE2 (Traditional Chinese) snapshot, without installing a patch."""
import argparse
import csv
import hashlib
import json
import re
import struct
import subprocess
import sys
import tempfile
from pathlib import Path
from decimal import Decimal

TOOLS = Path(__file__).resolve().parents[1] / "物价补丁" / "tools"
sys.path.insert(0, str(TOOLS))
import build_poe2scout_price_patch as market
import poe2_island_rumour_patch as islands
import poe2_name_price_patch as names
from poe2_tablet_catalog import game_affix_catalog


BAL = "data/balance/"
TC = BAL + "traditional chinese/"
EN_BASE, TC_BASE = BAL + "baseitemtypes.datc64", TC + "baseitemtypes.datc64"
EN_WORDS, TC_WORDS = BAL + "words.datc64", TC + "words.datc64"
GOLD = BAL + "uniquegoldprices.datc64"
PATHS = (EN_BASE, TC_BASE, EN_WORDS, TC_WORDS, GOLD,
         BAL + "endgamemaps.datc64", TC + "endgamemaps.datc64",
         BAL + "mods.datc64", BAL + "stats.datc64", BAL + "tags.datc64",
         market.DEFAULT_TABLET_TEMPLATE_IT, market.DEFAULT_TABLET_TEMPLATE_CSD,
         "data/statdescriptions/map_stat_descriptions.csd", "data/statdescriptions/stat_descriptions.csd")


def dump_csv(path, fields, rows):
    with path.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def integrity(file):
    data = file.read_bytes()
    return {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def check_snapshot(snapshot):
    manifest = json.loads((snapshot / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("schema") != 1 or manifest.get("profile") != "poe2-international-zh-tw":
        raise ValueError("未知快照版本或游戏/语言不符")
    if set(manifest["resources"]) != set(PATHS):
        raise ValueError("快照资源清单不完整，请重新解包")
    for path in PATHS:  # Never take filesystem paths from the manifest.
        if integrity(snapshot / path) != manifest["resources"][path]:
            raise ValueError(f"快照资源校验失败：{path}")


def catalog(root):
    base = [names.build_structure_signature((root / p).read_bytes()) for p in (EN_BASE, TC_BASE)]
    if base[0]["metadata_paths_sha256"] != base[1]["metadata_paths_sha256"] or base[0]["row_size"] != base[1]["row_size"]:
        raise ValueError("中英文 BaseItemTypes 不是同一套行结构")
    pairs = market.load_base_item_pairs(root / EN_BASE, root / TC_BASE)
    if not any(item.en_name == "Exalted Orb" and item.metadata_path == "Metadata/Items/Currency/CurrencyAddModToRare"
               for item in pairs):
        raise ValueError("无法验证基础名称字段；请核对新版 DAT 结构")
    if any(market.strip_existing_price(n) != n for item in pairs for n in (item.en_name, item.tc_name)):
        raise ValueError("基础表含旧价签，请用未安装物价的客户端建立快照")
    dump_csv(root / "items.csv", ("metadata_path", "en_name", "name", "league", "price"),
             (dict(metadata_path=p.metadata_path, en_name=p.en_name, name=p.tc_name, league="", price="") for p in pairs))
    words = [market.inspect_words_price_labels(root / p) for p in (EN_WORDS, TC_WORDS)]
    if words[0]["row_count"] != words[1]["row_count"] or any(w["patched"] for w in words):
        raise ValueError("中英文 Words 行数不同或含已有价签")
    gold = (root / GOLD).read_bytes()
    gold_rows, = struct.unpack_from("<I", gold)
    if not gold.startswith(b"\xbb" * 8, 4 + gold_rows * market.UNIQUE_GOLD_PRICES_ROW_SIZE):
        raise ValueError("UniqueGoldPrices 行宽与解析器不符")
    uniques = market.load_unique_names(root / GOLD, root / EN_WORDS, root / TC_WORDS)
    if not gold_rows or len(uniques) != gold_rows:
        raise ValueError("传奇索引无法完整、唯一地关联 Words")
    dump_csv(root / "uniques.csv", ("row_index", "en_name", "display_name"),
             (vars(item) for item in uniques.values()))
    affixes = game_affix_catalog(mods_path=root / (BAL + "mods.datc64"), stats_path=root / (BAL + "stats.datc64"),
                                 tags_path=root / (BAL + "tags.datc64"), baseitems_path=root / EN_BASE)
    dump_csv(root / "tablet-affixes.csv", ("tablet", "generation", "name", "mod_id", "stat", "range", "spawn_weight"), affixes)
    maps = {}
    for path in (BAL + "endgamemaps.datc64", TC + "endgamemaps.datc64"):
        layout, entries = islands.scan_rumours((root / path).read_bytes())
        maps[path] = {"row_count": layout.row_count, "row_size": layout.row_size, "readable_rumours": len(entries)}
    return {"base_signatures": base, "base_pairs": len(pairs), "words": words, "unique_names": len(uniques),
            "tablet_combinations": len(affixes), "island_tables": maps}


def new_destination(dest, protected):
    dest, protected = dest.resolve(), protected.resolve()
    if dest.exists() or dest.is_relative_to(protected):
        raise ValueError("请指定游戏/输入目录以外的新输出目录，不覆盖已有结果")
    dest.parent.mkdir(parents=True, exist_ok=True)
    return dest


def prepare(game, dest):
    game = game.resolve()
    sources = [(mode, game / path) for mode, path in (("--extract-ggpk-list", "Content.ggpk"),
               ("--extract-list", "Bundles2/_.index.bin")) if (game / path).is_file()]
    if len(sources) != 1:
        raise ValueError("需指定含唯一 Content.ggpk 或 Bundles2/_.index.bin 的 POE2 国际服根目录")
    mode, archive = sources[0]
    dest = new_destination(dest, game)
    initial = archive.stat()
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        stage = Path(tmp) / "snapshot"
        stage.mkdir()
        listing = Path(tmp) / "paths.txt"
        listing.write_text("\n".join(PATHS) + "\n", encoding="utf-8")
        # A non-zero exit, missing table or a concurrent launcher update must
        # never publish a mixture of files from different builds.
        subprocess.run([TOOLS / "BundleExtractor/BundleExtractor.exe", mode, archive, listing, stage], check=True)
        final = archive.stat()
        if (initial.st_size, initial.st_mtime_ns) != (final.st_size, final.st_mtime_ns):
            raise ValueError("解包过程中资源档案有变化，请等启动器更新结束后重试")
        for i, path in enumerate(PATHS):
            target = stage / path
            target.parent.mkdir(parents=True, exist_ok=True)
            (stage / f"{i:06}.bin").rename(target)
        report = {"schema": 1, "profile": "poe2-international-zh-tw", "archive": archive.name,
                  "archive_size": final.st_size, "archive_mtime_ns": final.st_mtime_ns,
                  "resources": {p: integrity(stage / p) for p in PATHS}, "catalog": catalog(stage)}
        (stage / "manifest.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        stage.rename(dest)
    print(f"快照已就绪：{dest}；{report['catalog']['base_pairs']} 个基础名称，未联网取价或写入游戏。")


def prices(snapshot, dest, expected):
    snapshot = snapshot.resolve()
    check_snapshot(snapshot)
    # Match the production per-attempt limit; a deadline aborts retries for this URL.
    client = market.RetryingRequests(max_retries=1, timeout=12, total_timeout=25, backoff=0.5)
    league = market.resolve_current_leagues(client, market.DEFAULT_SCOUT_API)
    if (not league.poe_ninja or league.poe_ninja.casefold() == "standard"
            or expected and league.poe_ninja.casefold() != expected.strip().casefold()):
        raise ValueError(f"当前交易赛季与请求不符：{league.poe_ninja!r}；未生成补丁")
    dest = new_destination(dest, snapshot)
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        stage = Path(tmp) / "prices"
        stage.mkdir()
        args = ["--en-baseitems", snapshot / EN_BASE, "--tc-baseitems", snapshot / TC_BASE,
                "--en-words", snapshot / EN_WORDS, "--tc-words", snapshot / TC_WORDS,
                "--unique-gold-prices", snapshot / GOLD, "--game-path", TC_BASE, "--words-game-path", TC_WORDS,
                "--out-dir", ".", "--resolved-leagues", "--league", league.scout, "--poe-ninja-league", league.poe_ninja,
                "--fallback-price-sources", "poe-ninja", "--no-tablet-prices", "--no-tablet-affixes"]
        subprocess.run([sys.executable, TOOLS / "build_poe2scout_price_patch.py", *args], check=True, cwd=stage)
        summary = json.loads((stage / "summary.json").read_text(encoding="utf-8"))
        labels = json.loads((stage / "price_patch.report.json").read_text(encoding="utf-8"))
        if not ((labels["patched_names"] or summary["unique_words_patched"]) and (stage / "物价补丁.zip").is_file()):
            raise ValueError("本赛季尚无可匹配的普通报价，未发布补丁")
        stage.rename(dest)
    print(f"{league.poe_ninja} 的普通物价补丁已生成：{dest}；未安装。")


def read_quotes(source, league):
    """Accept only explicit, same-season metadata IDs. Never match on visible names."""
    quotes = {}
    with source.open(encoding="utf-8-sig", newline="") as handle:
        rows = csv.DictReader(handle)
        if not {"metadata_path", "price", "league"} <= set(rows.fieldnames or []):
            raise ValueError("行情 CSV 需要 metadata_path、league、price 列")
        for row in rows:
            price = (row["price"] or "").strip()
            if not price:
                continue
            key = (row["metadata_path"] or "").strip()
            if not league.strip() or (row["league"] or "").strip().casefold() != league.strip().casefold():
                raise ValueError(f"CSV 第 {rows.line_num} 行赛季不符")
            if not key.startswith("Metadata/Items/") or key.casefold() in quotes:
                raise ValueError(f"CSV 第 {rows.line_num} 行物品 ID 缺失或重复：{key}")
            if (len(price) > 16 or not re.fullmatch(market.PRICE_TEXT_RE, price)
                    or not price.startswith("<") and Decimal(price[:-1]) <= 0):
                raise ValueError(f"CSV 第 {rows.line_num} 行价签无效：{price}")
            quotes[key.casefold()] = {"metadata_path": key, "price": price}
    if not quotes:
        raise ValueError("CSV 没有报价，未生成补丁")
    return list(quotes.values())


def import_csv(snapshot, dest, source, league):
    snapshot = snapshot.resolve()
    check_snapshot(snapshot)
    quotes = read_quotes(source, league)
    dest = new_destination(dest, snapshot)
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        stage = Path(tmp) / "import"
        stage.mkdir()
        dump_csv(stage / "quotes.csv", ("metadata_path", "price"), quotes)
        subprocess.run([sys.executable, TOOLS / "poe2_name_price_patch.py", "build", "--source", snapshot / TC_BASE,
                        "--prices", "quotes.csv", "--output-zip", "物价补丁.zip", "--game-path", TC_BASE,
                        "--report", "readback.json", "--no-patch-same-name-duplicates"], cwd=stage, check=True)
        report = json.loads((stage / "readback.json").read_text(encoding="utf-8"))
        if report["warnings"] or report["patched_names"] != len(quotes):
            raise ValueError("部分物品 ID 无法在此快照精确匹配，未发布补丁：" + "; ".join(report["warnings"][:3]))
        (stage / "source.json").write_text(json.dumps({"league": league, "source": "user-csv",
             "quotes": len(quotes), "base_sha256": integrity(snapshot / TC_BASE)["sha256"]},
             ensure_ascii=False, indent=2), encoding="utf-8")
        stage.rename(dest)
    print(f"已按 CSV 生成 {len(quotes)} 个基础物品价签：{dest}；未安装。")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    extract = actions.add_parser("prepare", help="离线解包、校验和建立目录")
    extract.add_argument("--game-dir", type=Path, required=True)
    build = actions.add_parser("prices", help="使用现有快照抓当前国际赛季的普通报价，不安装")
    build.add_argument("--snapshot", type=Path, required=True)
    build.add_argument("--expect-league", help="可选：只接受这个当前赛季的英文全名")
    manual = actions.add_parser("import-csv", help="只使用指定赛季的本地基础物品报价，不联网或安装")
    manual.add_argument("--snapshot", type=Path, required=True)
    manual.add_argument("--csv", type=Path, required=True)
    manual.add_argument("--league", required=True)
    for action in (extract, build, manual):
        action.add_argument("--out", type=Path, required=True, help="不存在的新目录")
    args = parser.parse_args()
    try:
        if args.action == "prepare":
            prepare(args.game_dir, args.out)
        elif args.action == "import-csv":
            import_csv(args.snapshot, args.out, args.csv, args.league)
        else:
            prices(args.snapshot, args.out, args.expect_league)
    except (OSError, ValueError, KeyError, struct.error, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
