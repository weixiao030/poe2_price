"""Regression tests for third-party GGPK bundle lookup (e.g. EniBundle) and A大 patch variants."""

from __future__ import annotations

import os
import struct
import subprocess
import sys
import zipfile
from decimal import Decimal
from pathlib import Path
from xml.sax.saxutils import escape

import pytest

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "物价补丁" / "tools"
EXTRACTOR = TOOLS / "BundleExtractor" / "BundleExtractor.exe"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import build_poe2scout_price_patch as builder
import poe2_island_rumour_patch as rumour_patch
from price_sources.models import PriceObservation


TARGET_PATH = "data/balance/traditional chinese/baseitemtypes.datc64"
TARGET_PAYLOAD = b"synthetic-traditional-chinese-baseitemtypes-payload-for-enibundle-test"


GGPK_MUTATOR_CS = r'''
using System.Text;
using LibBundle3;
using LibBundledGGPK3;
using LibGGPK3;
using LibGGPK3.Records;

static class Program
{
    sealed class FreshBundle(Stream stream) : Bundle(stream, (LibBundle3.Records.BundleRecord?)null);

    static byte[] Pack(byte[] raw)
    {
        using var ms = new MemoryStream();
        using var b = new FreshBundle(ms);
        b.Save(raw, Oodle.Compressor.Invalid);
        return ms.ToArray();
    }

    static byte[] BuildIndex(string emptyIndexPath, string bundleStem, int bundleUncompressedSize, string resourcePath, int resourceOffset, int resourceSize)
    {
        byte[] emptyBytes = File.ReadAllBytes(emptyIndexPath);
        ulong resourceHash;
        using (var idx = new LibBundle3.Index(new MemoryStream(emptyBytes), false, false, new DriveBundleFactory(Path.GetDirectoryName(Path.GetFullPath(emptyIndexPath))!)))
        {
            resourceHash = idx.NameHash(resourcePath);
        }
        using var raw = new MemoryStream();
        using var w = new BinaryWriter(raw, Encoding.UTF8, true);
        w.Write(1); // bundle count
        byte[] nameBytes = Encoding.UTF8.GetBytes(bundleStem);
        w.Write(nameBytes.Length);
        w.Write(nameBytes);
        w.Write(bundleUncompressedSize);
        w.Write(1); // file count
        w.Write(resourceHash);
        w.Write(0); // bundle index 0
        w.Write(resourceOffset);
        w.Write(resourceSize);
        w.Write(1); // dir count (root hash needed by LibBundle3 NameHash detection)
        w.Write(17594038612473627390UL);
        w.Write(0); w.Write(0); w.Write(0);
        w.Write(Pack(Array.Empty<byte>())); // empty path bundle
        return Pack(raw.ToArray());
    }

    static void CreateEmptyGgpk(string path)
    {
        using var output = File.Create(path);
        using var w = new BinaryWriter(output, Encoding.Unicode);
        w.Write(28); w.Write(Encoding.ASCII.GetBytes("GGPK")); w.Write(3);
        w.Write((long)28); w.Write((long)0);
        w.Write(50); w.Write(Encoding.ASCII.GetBytes("PDIR"));
        w.Write(1); w.Write(0); w.Write(new byte[32]); w.Write((ushort)0);
    }

    static void MutateBundles2Entry(string ggpkPath, string childName, string mode)
    {
        // Locate Bundles2 PDIR record offset and directly mutate Entry table on disk
        // to reproduce third-party GGPK writers that write a wrong NameHash or leave Entries unsorted.
        long pdirOffset;
        uint pdirLength;
        int entryCount;
        int targetIndex = -1;
        using (var stream = File.OpenRead(ggpkPath))
        using (var ggpk = new GGPK(stream, true))
        {
            var bundles2 = (DirectoryRecord)ggpk.Root["Bundles2"]!;
            pdirOffset = bundles2.Offset;
            pdirLength = bundles2.Length;
            entryCount = bundles2.Count;
            for (int i = 0; i < entryCount; i++)
            {
                if (bundles2[i].Name.Equals(childName, StringComparison.OrdinalIgnoreCase))
                {
                    targetIndex = i;
                    break;
                }
            }
        }
        if (targetIndex < 0) throw new Exception("Child not found: " + childName);
        long entriesStart = pdirOffset + pdirLength - entryCount * 12L;
        byte[] entriesBytes = new byte[entryCount * 12];
        using var fs = File.Open(ggpkPath, FileMode.Open, FileAccess.ReadWrite, FileShare.None);
        fs.Position = entriesStart;
        fs.ReadExactly(entriesBytes);
        if (mode == "wrong-hash")
        {
            // Flip NameHash bits so LibGGPK3 BinarySearch(GetNameHash("EniBundle")) misses.
            uint oldHash = BitConverter.ToUInt32(entriesBytes, targetIndex * 12);
            uint wrongHash = oldHash ^ 0x5A5A5A5Au;
            BitConverter.GetBytes(wrongHash).CopyTo(entriesBytes, targetIndex * 12);
        }
        else if (mode == "unsorted")
        {
            // Move EniBundle entry to the end of Entries (after _.index.bin or other entries)
            // without sorting by NameHash.
            if (entryCount < 2) throw new Exception("Need >= 2 entries to unsort");
            byte[] moved = entriesBytes[(targetIndex * 12)..((targetIndex + 1) * 12)];
            int destIndex = targetIndex == entryCount - 1 ? 0 : entryCount - 1;
            byte[] swapped = entriesBytes[(destIndex * 12)..((destIndex + 1) * 12)];
            Buffer.BlockCopy(swapped, 0, entriesBytes, targetIndex * 12, 12);
            Buffer.BlockCopy(moved, 0, entriesBytes, destIndex * 12, 12);
        }
        fs.Position = entriesStart;
        fs.Write(entriesBytes);
        fs.Flush(true);
    }

    static int Main(string[] args)
    {
        string mode = args[0];
        string ggpkPath = args[1];
        string emptyIndexPath = args[2];
        string payloadPath = args[3];
        byte[] payload = File.ReadAllBytes(payloadPath);
        byte[] packedBundle = Pack(payload);
        byte[] indexBytes = BuildIndex(emptyIndexPath, "EniBundle/1", payload.Length,
            "data/balance/traditional chinese/baseitemtypes.datc64", 0, payload.Length);

        CreateEmptyGgpk(ggpkPath);
        using (var ggpk = new GGPK(ggpkPath))
        {
            ggpk.Root.FindOrAddFile("Bundles2/_.index.bin", out var idxFile);
            idxFile.Write(indexBytes);
            // Add dummy sibling directories so Bundles2 has multiple entries for unsorted testing.
            ggpk.Root.FindOrAddFile("Bundles2/Art/dummy.bundle.bin", out var artFile);
            artFile.Write(new byte[] { 1, 2, 3, 4 });
            ggpk.Root.FindOrAddFile("Bundles2/Zzz/dummy.bundle.bin", out var zzzFile);
            zzzFile.Write(new byte[] { 5, 6, 7, 8 });
            if (mode != "loose-disk" && mode != "missing")
            {
                ggpk.Root.FindOrAddFile("Bundles2/EniBundle/1.bundle.bin", out var eniFile);
                eniFile.Write(packedBundle);
            }
            ggpk.Flush();
        }
        if (mode is "wrong-hash" or "unsorted")
        {
            MutateBundles2Entry(ggpkPath, "EniBundle", mode);
            // Confirm stock LibBundledGGPK3 fails on this mutated fixture (either on index or on EniBundle).
            bool stockFailed = false;
            try
            {
                using var checkStream = File.OpenRead(ggpkPath);
                using var stock = new BundledGGPK(checkStream, false, false);
                stock.Index.TryGetFile("data/balance/traditional chinese/baseitemtypes.datc64", out var rec);
                if (!rec!.BundleRecord.TryGetBundle(out var b))
                {
                    stockFailed = true;
                }
                else
                {
                    b.Dispose();
                }
            }
            catch (FileNotFoundException)
            {
                stockFailed = true;
            }
            if (!stockFailed)
                throw new Exception("Expected stock LibBundledGGPK3 to fail on mode=" + mode);
        }
        else if (mode == "loose-disk")
        {
            string loose = Path.Combine(Path.GetDirectoryName(Path.GetFullPath(ggpkPath))!, "Bundles2", "EniBundle", "1.bundle.bin");
            Directory.CreateDirectory(Path.GetDirectoryName(loose)!);
            File.WriteAllBytes(loose, packedBundle);
        }
        return 0;
    }
}
'''


@pytest.fixture(scope="module")
def ggpk_mutator(tmp_path_factory: pytest.TempPathFactory) -> Path:
    if os.name != "nt":
        pytest.skip("Windows GGPK/Oodle runtime required")
    libs = ROOT / "物价补丁" / "一键安装特殊补丁工具"
    proj_dir = tmp_path_factory.mktemp("ggpk_mutator")
    refs = "\n".join(
        f'<Reference Include="{name}"><HintPath>{escape(str(libs / (name + ".dll")))}</HintPath></Reference>'
        for name in ("LibBundle3", "LibBundledGGPK3", "LibGGPK3", "SystemExtensions")
    )
    (proj_dir / "Mutator.csproj").write_text(
        '<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup>'
        "<OutputType>Exe</OutputType><TargetFramework>net8.0</TargetFramework>"
        "<ImplicitUsings>enable</ImplicitUsings><Nullable>enable</Nullable>"
        f"</PropertyGroup><ItemGroup>{refs}"
        f'<None Include="{escape(str(libs / "oo2core.dll"))}" CopyToOutputDirectory="PreserveNewest" />'
        "</ItemGroup></Project>",
        encoding="utf-8",
    )
    (proj_dir / "Program.cs").write_text(GGPK_MUTATOR_CS, encoding="utf-8")
    out_dir = proj_dir / "out"
    res = subprocess.run(
        ["dotnet", "build", str(proj_dir / "Mutator.csproj"), "-c", "Release", "-o", str(out_dir)],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stdout + "\n" + res.stderr
    return out_dir / "Mutator.exe"


@pytest.mark.skipif(os.name != "nt", reason="Windows GGPK/Oodle runtime required")
@pytest.mark.parametrize("mode", ["wrong-hash", "unsorted", "loose-disk"])
def test_bundle_extractor_recovers_enibundle_in_ggpk(
    tmp_path: Path, ggpk_mutator: Path, mode: str
) -> None:
    game_dir = tmp_path / mode
    game_dir.mkdir()
    ggpk_path = game_dir / "Content.ggpk"
    payload_path = tmp_path / f"{mode}.payload"
    payload_path.write_bytes(TARGET_PAYLOAD)
    empty_index = ROOT / "tests" / "fixtures" / "empty-bundles.index.bin"

    setup = subprocess.run(
        [str(ggpk_mutator), mode, str(ggpk_path), str(empty_index), str(payload_path)],
        capture_output=True,
        text=True,
    )
    assert setup.returncode == 0, setup.stdout + "\n" + setup.stderr

    req = tmp_path / f"{mode}.req.txt"
    req.write_text(TARGET_PATH + "\n", encoding="utf-8")
    out_dir = tmp_path / f"{mode}_out"
    extract = subprocess.run(
        [str(EXTRACTOR), "--extract-ggpk-list", str(ggpk_path), str(req), str(out_dir)],
        capture_output=True,
        text=True,
    )
    assert extract.returncode == 0, extract.stdout + "\n" + extract.stderr
    assert (out_dir / "000000.bin").read_bytes() == TARGET_PAYLOAD

    verify_zip = tmp_path / f"{mode}.verify.zip"
    with zipfile.ZipFile(verify_zip, "w") as zf:
        zf.writestr(TARGET_PATH, TARGET_PAYLOAD)
    verify = subprocess.run(
        [str(EXTRACTOR), "--verify-ggpk-zip", str(ggpk_path), str(verify_zip)],
        capture_output=True,
        text=True,
    )
    assert verify.returncode == 0, verify.stdout + "\n" + verify.stderr
    assert "VERIFIED: 1 resources" in verify.stdout


@pytest.mark.skipif(os.name != "nt", reason="Windows GGPK/Oodle runtime required")
def test_bundle_extractor_reports_inner_cause_when_enibundle_truly_missing(
    tmp_path: Path, ggpk_mutator: Path
) -> None:
    game_dir = tmp_path / "missing"
    game_dir.mkdir()
    ggpk_path = game_dir / "Content.ggpk"
    payload_path = tmp_path / "missing.payload"
    payload_path.write_bytes(TARGET_PAYLOAD)
    empty_index = ROOT / "tests" / "fixtures" / "empty-bundles.index.bin"

    setup = subprocess.run(
        [str(ggpk_mutator), "missing", str(ggpk_path), str(empty_index), str(payload_path)],
        capture_output=True,
        text=True,
    )
    assert setup.returncode == 0, setup.stdout + "\n" + setup.stderr

    req = tmp_path / "missing.req.txt"
    req.write_text(TARGET_PATH + "\n", encoding="utf-8")
    extract = subprocess.run(
        [str(EXTRACTOR), "--extract-ggpk-list", str(ggpk_path), str(req), str(tmp_path / "missing_out")],
        capture_output=True,
        text=True,
    )
    assert extract.returncode == 2
    assert "Unable to open bundle: EniBundle/1.bundle.bin" in extract.stdout
    assert "inGGPK=False, onDisk=False" in extract.stdout


def test_island_rumour_language_adapts_for_intl_simplified_and_cn_english_patches() -> None:
    def make_entries(texts: list[str]) -> list[rumour_patch.RumourEntry]:
        return [
            rumour_patch.RumourEntry(
                map_index=i, row_index=i, text=t, text_offset=0, pointer_pos=0
            )
            for i, t in enumerate(texts)
        ]

    # International + A大 双切简体: game_path is traditional chinese, text is Simplified Chinese.
    intl_sc = make_entries(
        ["[<DA1>{颠沛领域}]所有闪闪发光之物……", "[<unique>{纯净乐园}]近乎天堂。", "[<unique>{无名先知}]好人一个……"]
    )
    assert (
        rumour_patch.resolve_rumour_language_key(
            "data/balance/traditional chinese/endgamemaps.datc64", intl_sc
        )
        == "zh-cn"
    )

    # International + [SHSS]双切繁转简 / 雙切繁體: text uses Traditional codepoints, must remain zh-tw.
    intl_tc = make_entries(
        ["[<DA1>{漂流者之所}]閃光的未必是金……", "[<unique>{純淨樂園}]近乎天堂。", "[<unique>{無名先知}]好人一個……"]
    )
    assert (
        rumour_patch.resolve_rumour_language_key(
            "data/balance/traditional chinese/endgamemaps.datc64", intl_tc
        )
        == "zh-tw"
    )

    # CN + A大 Chinese_To_English_Patch: game_path is simplified chinese, text is English.
    cn_en = make_entries(["All that glitters...", "Near paradise.", "A good man..."])
    assert (
        rumour_patch.resolve_rumour_language_key(
            "data/balance/simplified chinese/endgamemaps.datc64", cn_en
        )
        == "en"
    )


def test_third_party_decorated_names_match_without_altering_display_text() -> None:
    assert builder.strip_third_party_name_annotations("◆混沌石") == "混沌石"
    assert builder.strip_third_party_name_annotations("✿崇高石") == "崇高石"
    assert builder.strip_third_party_name_annotations("★★神圣石") == "神圣石"
    assert builder.strip_third_party_name_annotations("次级身躯精华[L1]") == "次级身躯精华"
    assert builder.strip_third_party_name_annotations("女神贡品[丰富宝箱]") == "女神贡品"
    # Official vanilla parentheses must remain untouched.
    assert builder.strip_third_party_name_annotations("裂隙碎片(索伏)") == "裂隙碎片(索伏)"

    pairs = [
        builder.BaseItemPair(
            metadata_path="Metadata/Items/Currency/CurrencyLesserEssenceLife",
            en_name="Lesser Essence of the Body",
            tc_name="次级身躯精华[L1]",
        ),
        builder.BaseItemPair(
            metadata_path="Metadata/Items/Currency/CurrencyOfferingToTheGoddessTribute",
            en_name="Tribute to the Goddess",
            tc_name="女神贡品[丰富宝箱]",
        ),
    ]
    prices = {
        "cn:次级身躯精华": PriceObservation(
            api_id="cn:次级身躯精华",
            en_name="次级身躯精华",
            category="essence",
            price_exalted=Decimal("5"),
            value_traded=Decimal("0"),
            source_pair="poecurrency-cn",
            display_price="5E",
        ),
        "cn:女神贡品": PriceObservation(
            api_id="cn:女神贡品",
            en_name="女神贡品",
            category="currency",
            price_exalted=Decimal("12"),
            value_traded=Decimal("0"),
            source_pair="poecurrency-cn",
            display_price="12E",
        ),
    }
    matched, missing = builder.match_cn_prices_to_base_items(prices, pairs)
    assert not missing
    by_meta = {row["metadata_path"]: row for row in matched}
    assert by_meta["Metadata/Items/Currency/CurrencyLesserEssenceLife"]["name"] == "次级身躯精华[L1]"
    assert by_meta["Metadata/Items/Currency/CurrencyLesserEssenceLife"]["price"] == "5E"
    assert by_meta["Metadata/Items/Currency/CurrencyOfferingToTheGoddessTribute"]["name"] == "女神贡品[丰富宝箱]"
    assert by_meta["Metadata/Items/Currency/CurrencyOfferingToTheGoddessTribute"]["price"] == "12E"
