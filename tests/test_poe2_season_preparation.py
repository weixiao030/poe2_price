import json
import struct
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "build"))
import prepare_poe2_season as season
from tests.test_tablet_affixes import game_tables, synthetic_baseitems
from poe2_tablet_catalog import game_affix_catalog


def resize_bases(width):
    old = synthetic_baseitems()
    count, = struct.unpack_from("<I", old)
    rows = [old[4 + i * 360:4 + (i + 1) * 360] + bytes(width - 360) for i in range(count)]
    return old[:4] + b"".join(rows) + old[4 + count * 360:]


@pytest.mark.parametrize("width,tail", [(360, b""), (365, b""), (365, b"\0")])
def test_append_and_read_every_name_from_its_row(width, tail):
    names = season.names
    data = resize_bases(width) + tail
    entries = names.scan_base_item_names(data)
    replacements, warnings = names.build_replacements(entries, [dict(metadata_path=e.metadata_path, price="12E")
                                                        for e in entries], "=", False, "append", False)
    assert not warnings
    patched = names.apply_replacements_append(data, replacements)
    restored = names.scan_base_item_names(patched)
    assert [r.name for r in restored] == [e.name + "=12E" for e in entries]
    assert names.build_structure_signature(data) == names.build_structure_signature(patched)


@pytest.mark.parametrize("width,domain,ok", [(360, 34, True), (365, 36, True),
                                             (365, 34, False), (360, 36, False), (366, 36, False)])
def test_tablet_layout_and_mod_domain_are_one_profile(tmp_path, width, domain, ok):
    paths = game_tables(tmp_path)
    mods = paths["tablet_mods"]
    data = bytearray(mods.read_bytes())
    struct.pack_into("<i", data, 4 + 94, domain)
    mods.write_bytes(data)
    base = tmp_path / "base.dat"
    base.write_bytes(resize_bases(width))
    args = dict(mods_path=mods, stats_path=paths["tablet_stats"], tags_path=paths["tablet_tags"],
                baseitems_path=base)
    if ok:
        catalog = game_affix_catalog(**args)
        assert {r["tablet"] for r in catalog} == {"Ritual_Tablet", "Breach_Tablet"}
    else:
        with pytest.raises(ValueError):
            game_affix_catalog(**args)


def test_tablet_boundary_ignores_in_row_marker_and_rejects_ambiguous_or_missing_boundary(tmp_path):
    from poe2_tablet_catalog import Table, TABLET_SCHEMAS
    path = tmp_path / "base.dat"
    raw = bytearray(resize_bases(365))
    raw[81:89] = b"\xbb" * 8
    path.write_bytes(raw)
    assert Table(path, TABLET_SCHEMAS).width == 365
    count, = struct.unpack_from("<I", raw)
    for width in [360, 365]:
        corrupted = raw.copy()
        pos = 4 + width * count
        corrupted[pos:pos + 8] = (b"\xbb" if width == 360 else b"\0") * 8
        path.write_bytes(corrupted)
        with pytest.raises(ValueError, match="unsupported tablet table layout"):
            Table(path, TABLET_SCHEMAS)


def stub_snapshot(root):
    resources = {}
    for path in season.PATHS:
        file = root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(path.encode())
        resources[path] = season.integrity(file)
    (root / "manifest.json").write_text(json.dumps(dict(schema=1, profile="poe2-international-zh-tw",
                                                        resources=resources)), encoding="utf-8")


def test_bad_snapshot_never_fetches_prices(tmp_path, monkeypatch):
    root = tmp_path / "snapshot"
    stub_snapshot(root)
    (root / season.TC_BASE).write_bytes(b"modified")
    monkeypatch.setattr(season.market, "resolve_current_leagues", lambda *_: pytest.fail("unexpected network"))
    with pytest.raises(ValueError, match="校验失败"):
        season.prices(root, tmp_path / "out", None)
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("found,expected", [("Standard", None), ("Historical", "New")])
def test_wrong_league_does_not_run_builder(tmp_path, monkeypatch, found, expected):
    root = tmp_path / "snapshot"
    stub_snapshot(root)
    monkeypatch.setattr(season.market, "resolve_current_leagues", lambda *_: SimpleNamespace(poe_ninja=found))
    with pytest.raises(ValueError, match="赛季"):
        season.prices(root, tmp_path / "out", expected)
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("count", [0, 1])
def test_publish_only_current_snapshot_output_with_labels(tmp_path, monkeypatch, count):
    root, dest = tmp_path / "snapshot", tmp_path / "out"
    stub_snapshot(root)
    monkeypatch.setattr(season.market, "resolve_current_leagues",
                        lambda *_: SimpleNamespace(poe_ninja="New League", scout="newleague"))

    def run(args, *, check, cwd):
        assert args[args.index("--tc-baseitems") + 1] == root / season.TC_BASE
        assert args[args.index("--poe-ninja-league") + 1] == "New League"
        assert args[args.index("--fallback-price-sources") + 1] == "poe-ninja"
        (cwd / "summary.json").write_text('{"unique_words_patched":0}')
        (cwd / "price_patch.report.json").write_text(json.dumps({"patched_names": count}))
        (cwd / "物价补丁.zip").touch()
    monkeypatch.setattr(season.subprocess, "run", run)
    if not count:
        with pytest.raises(ValueError, match="尚无"):
            season.prices(root, dest, "New League")
        assert not dest.exists()
    else:
        season.prices(root, dest, "New League")
        assert (dest / "物价补丁.zip").is_file()


def test_preparation_does_not_overwrite_source_or_publish_partial_extraction(tmp_path, monkeypatch):
    game = tmp_path / "game"
    game.mkdir()
    (game / "Content.ggpk").touch()
    with pytest.raises(ValueError, match="输出目录"):
        season.prepare(game, game / "not-allowed")
    out = tmp_path / "snapshot"
    def fail(args, *, check):
        (args[-1] / "000000.bin").touch()
        raise season.subprocess.CalledProcessError(2, args)
    monkeypatch.setattr(season.subprocess, "run", fail)
    with pytest.raises(season.subprocess.CalledProcessError):
        season.prepare(game, out)
    assert not out.exists()


@pytest.mark.parametrize("rows", [[], [("Old", "1D")], [("New", "0D")], [("New", "nan")],
                                  [("New", "2D"), ("New", "3E")]])
def test_import_rejects_empty_wrong_league_invalid_and_duplicate_quotes(tmp_path, rows):
    source = tmp_path / "prices.csv"
    season.dump_csv(source, ("league", "price", "metadata_path"),
                    (dict(league=l, price=p, metadata_path="Metadata/Items/Ring") for l, p in rows))
    with pytest.raises(ValueError):
        season.read_quotes(source, "New")


@pytest.mark.parametrize("exists", [True, False])
def test_offline_csv_round_trip_on_odd_heap(tmp_path, exists):
    import zipfile
    root = tmp_path / "snapshot"
    stub_snapshot(root)
    (root / season.TC_BASE).write_bytes(resize_bases(365))
    manifest = json.loads((root / "manifest.json").read_text())
    manifest["resources"][season.TC_BASE] = season.integrity(root / season.TC_BASE)
    (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    source, out = tmp_path / "prices.csv", tmp_path / "out"
    key = "Metadata/Items/Currency/CurrencyAddModToRare" if exists else "Metadata/Items/Missing"
    season.dump_csv(source, ("metadata_path", "league", "price"), [dict(metadata_path=key, league="New", price="2D")])
    if not exists:
        with pytest.raises(ValueError, match="精确匹配"):
            season.import_csv(root, out, source, "New")
        assert not out.exists()
        return
    season.import_csv(root, out, source, "New")
    with zipfile.ZipFile(out / "物价补丁.zip") as archive:
        entries = season.names.scan_base_item_names(archive.read(season.TC_BASE))
    assert [(e.metadata_path, e.name) for e in entries if e.name.endswith("=2D")] == [(key, "崇高石=2D")]
