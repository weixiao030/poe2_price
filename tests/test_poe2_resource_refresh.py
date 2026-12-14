"""Exercise the shipped POE2 writer and retry loop without touching an installed game."""
import base64
import hashlib
import json
import os
import shutil
import struct

import pytest

from tests.test_bundle_path_table_compatibility import (
    EMPTY_INDEX, NEW_FIRST, NEW_SECOND, TARGET, THIRD_PARTY,
    assert_third_party_preserved, bundle_tools, invoke_writer, make_game,
    split_index, write_patch,
)
from tests.test_ggpk_index_declared_hash import WRITER, ggpk_helper, make_ggpk
from tests.test_patched_restore_migration import (
    COMMON, UPDATE, powershell_function, ps_path, read, run_windows_powershell,
)
from tests.test_poe2_ggpk_generation import cli

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows bundle runtime")


def digest(data):
    return hashlib.sha256(data).hexdigest().upper()


def transaction(index):
    return index.parent / ".poe2-price-patch/resource-transaction"


def test_partial_refresh_keeps_one_bundle_and_foreign_records(tmp_path, bundle_tools):
    game = make_game(tmp_path, bundle_tools, bad_tail=True)
    index = game["index"]
    live = index.parent / "LibGGPK3"
    original = bundle_tools.records(index)
    state = {NEW_FIRST: b"still needed", TARGET: b"revision 1"}
    assert invoke_writer(game, write_patch(tmp_path, state)).returncode == 0
    first = next(live.glob("poe2price-*.bundle.bin"))
    foreign = [live / (prefix + "1" * 32 + ".bundle.bin")
               for prefix in ("poe1price-", "poe2price-", "other-")]
    for file in foreign:
        shutil.copyfile(first, file)
    saved = first.read_bytes()
    for changes in ({NEW_SECOND: b"new tablet"}, {TARGET: b"revision 2"}, {NEW_FIRST: b"changed"}):
        state.update(changes)
        patch = write_patch(tmp_path, changes)
        result = invoke_writer(game, patch)
        assert result.returncode == 0, result.stderr
        assert not first.exists()
        assert all(file.read_bytes() == saved for file in foreign)
        layout = split_index(bundle_tools.unpack(index.read_bytes(), tmp_path))
        assert len(layout["bundles"]) == 2  # original third party + one current
        assert len(list((transaction(index) / "staged").rglob("*.bundle.bin"))) == 1
        assert len(list(live.glob("*.bundle.bin"))) == 2 + len(foreign)
        assert_third_party_preserved(game, bundle_tools, tmp_path, original)
        assert cli("--verify-bundles-zip", index, write_patch(tmp_path, state)).returncode == 0


def test_legacy_stack_migrates_even_for_identical_prices(tmp_path, bundle_tools):
    game = make_game(tmp_path, bundle_tools, bad_tail=False)
    index = game["index"]
    tx = transaction(index)
    original = bundle_tools.records(index)
    # Reproduce two pre-ledger transactions with a new foreign bundle between
    # them. Subsequent file IDs must be remapped without touching their bytes.
    patch = write_patch(tmp_path, {NEW_FIRST: b"first"})
    assert invoke_writer(game, patch).returncode == 0
    (tx / "manifest.json").unlink()
    raw = bundle_tools.unpack(index.read_bytes(), tmp_path)
    end = 4 + sum(len(name.encode()) + 8 for name in split_index(raw)["bundles"])
    foreign = b"LibGGPK3/new-localization"
    offset = len(game["contents"][TARGET])
    data = game["contents"][THIRD_PARTY]
    path = index.parent / (foreign.decode() + ".bundle.bin")
    path.write_bytes(bundle_tools.pack(data, tmp_path))
    saved = path.read_bytes()
    raw = struct.pack("<i", 3) + raw[4:end] + struct.pack("<i", len(foreign)) + foreign + struct.pack("<i", len(data)) + raw[end:]
    key = game["hashes"][THIRD_PARTY]
    raw = raw.replace(struct.pack("<Qiii", key, 0, offset, len(data)), struct.pack("<Qiii", key, 2, 0, len(data)))
    index.write_bytes(bundle_tools.pack(raw, tmp_path))
    patch = write_patch(tmp_path, {NEW_SECOND: b"second"})
    assert invoke_writer(game, patch).returncode == 0
    receipt = json.loads((tx / "manifest.json").read_bytes())
    receipt.pop("owned_bundles")
    (tx / "manifest.json").write_text(json.dumps(receipt))
    assert len(list((tx / "staged").rglob("*.bundle.bin"))) == 2
    result = invoke_writer(game, patch)
    assert result.returncode == 0, result.stderr
    assert len(list((tx / "staged").rglob("*.bundle.bin"))) == 1
    assert len(list(path.parent.glob("poe2price-*.bundle.bin"))) == 1
    assert bundle_tools.read(index, NEW_FIRST, tmp_path) == b"first"
    assert bundle_tools.read(index, NEW_SECOND, tmp_path) == b"second"
    assert bundle_tools.read(index, THIRD_PARTY, tmp_path) == data
    assert path.read_bytes() == saved
    assert bundle_tools.records(index)[str(game["hashes"][TARGET])] == original[str(game["hashes"][TARGET])]
    before = index.read_bytes()
    assert "no write" in invoke_writer(game, patch).stdout
    assert index.read_bytes() == before


@pytest.mark.parametrize("damage", ["target", "staged", "ledger", "missing", "live", "foreign-reference", "borrowed-table"])
def test_unproven_or_shared_bundles_are_never_deleted(tmp_path, bundle_tools, damage):
    game = make_game(tmp_path, bundle_tools, bad_tail=False)
    index = game["index"]
    tx = transaction(index)
    assert invoke_writer(game, write_patch(tmp_path, {NEW_FIRST: b"first"})).returncode == 0
    receipt = tx / "manifest.json"
    manifest = json.loads(receipt.read_bytes())
    old = index.parent / manifest["bundle"]
    copy = tx / "staged" / manifest["bundle"]
    if damage == "target":
        manifest["target"] += ".other"
        receipt.write_text(json.dumps(manifest))
    elif damage == "staged":
        copy.write_bytes(b"untrusted")
    elif damage == "ledger":
        manifest["owned_bundles"][manifest["bundle"]] = "0" * 64
        receipt.write_text(json.dumps(manifest))
    elif damage == "missing":
        receipt.unlink()
    elif damage == "live":
        old.write_bytes(bundle_tools.pack(b"other", tmp_path))
    else:
        # A third-party record now shares the bundle. Do not claim or move it.
        raw = bundle_tools.unpack(index.read_bytes(), tmp_path)
        borrowed = game["hashes"][TARGET] if damage == "borrowed-table" else 123456789
        raw = raw.replace(struct.pack("<Qiii", game["hashes"][TARGET], 0, 0, len(game["contents"][TARGET])),
                          struct.pack("<Qiii", borrowed, 1, 0, 5))
        index.write_bytes(bundle_tools.pack(raw, tmp_path))
    saved = old.read_bytes(), copy.read_bytes()
    result = invoke_writer(game, write_patch(tmp_path, {NEW_FIRST: b"revision 2"}))
    assert result.returncode == 0, result.stderr
    assert (old.read_bytes(), copy.read_bytes()) == saved
    if damage in {"foreign-reference", "borrowed-table"}:
        assert bundle_tools.records(index)[str(borrowed)]["bundle"] == manifest["bundle"]


def test_new_index_rejects_stale_zip_then_reclaims_verified_orphan(tmp_path, bundle_tools):
    game = make_game(tmp_path, bundle_tools, bad_tail=True)
    index = game["index"]
    clean = index.read_bytes()
    assert invoke_writer(game, write_patch(tmp_path, {TARGET: b"first"})).returncode == 0
    tx = transaction(index)
    receipt = (tx / "manifest.json").read_bytes()
    old = index.parent / json.loads(receipt)["bundle"]
    previous = digest(index.read_bytes())
    index.write_bytes(clean)  # e.g. official update with no reference to our old package
    patch = write_patch(tmp_path, {TARGET: b"new version"})
    assert cli("--patch-bundles", index, patch, tx, previous).returncode == 3
    assert index.read_bytes() == clean and old.exists()
    assert (tx / "manifest.json").read_bytes() == receipt
    result = cli("--patch-bundles", index, patch, tx, digest(clean))
    assert result.returncode == 0, result.stderr
    assert "BUNDLES-COMMITTED: " + digest(index.read_bytes()) in result.stdout
    assert not old.exists() and bundle_tools.read(index, TARGET, tmp_path) == b"new version"


def test_ggpk_partial_refresh_exact_restore_and_unrelated_names(tmp_path, ggpk_helper, bundle_tools):
    game = make_game(tmp_path, bundle_tools, bad_tail=False)
    foreign = "Content/data/balance/poe2price-" + "a" * 32 + ".bundle.bin"
    target = make_ggpk(tmp_path, ggpk_helper, index_bytes=game["index"].read_bytes(),
                       loose_files={"LibGGPK3/third-party.bundle.bin": game["bundle"].read_bytes(),
                                    foreign: b"another project"})
    initial = ggpk_helper("inspect", target)
    state = {}
    for changes in ({TARGET: b"first", NEW_FIRST: b"tablet"}, {TARGET: b"second"}, {NEW_SECOND: b"new"}):
        state.update(changes)
        result = cli("--patch-ggpk", target, write_patch(tmp_path, changes))
        assert result.returncode == 0, result.stderr
        snapshot = ggpk_helper("inspect", target)
        assert snapshot["declared"] == initial["actual"]
        assert set(initial["bundles"]) < set(snapshot["bundles"])
        assert len(snapshot["bundles"]) == len(initial["bundles"]) + 1
        layout = split_index(bundle_tools.unpack(base64.b64decode(snapshot["payload"]), tmp_path))
        assert len(layout["bundles"]) == 2
        assert cli("--verify-ggpk-zip", target, write_patch(tmp_path, state)).returncode == 0
    restore = write_patch(tmp_path, game["contents"])
    assert cli("--restore-ggpk-baseline", target, restore).returncode == 0
    assert set(ggpk_helper("inspect", target)["bundles"]) == set(initial["bundles"])
    assert not list((transaction(target) / "staged").rglob("*.bundle.bin"))


@pytest.mark.parametrize("mode", ["GGPK", "Bundles2"])
@pytest.mark.parametrize("case", ["stable", "changed", "twice", "bad-structure", "writer-rejected"])
def test_updater_rebuilds_once_only_before_commit(tmp_path, mode, case):
    source = read(UPDATE)
    functions = "\n".join(powershell_function(source, name) for name in (
        "Stop-Poe2StaleBuild", "Assert-Poe2BuildIndex", "Invoke-Poe2WithFreshIndex",
        "Get-GgpkIndexSnapshot", "Invoke-TabletResourceTool",
    ))
    index = tmp_path / "_.index.bin"
    index.write_bytes(EMPTY_INDEX.read_bytes())
    patch = write_patch(tmp_path, {NEW_FIRST: b"fresh"})
    result = run_windows_powershell(rf"""
$ErrorActionPreference='Stop'
. '{ps_path(COMMON)}'
{functions}
function Resolve-BundleExtractor {{}}
$BundledBundleExtractorExe='{ps_path(WRITER)}'
$GameMode='{mode}'
$Bundles2Paths=@{{IndexBin='{ps_path(index)}'}}
$ContentGgpk=$Bundles2Paths.IndexBin
function Get-GgpkIndexSnapshot {{param($Target) Get-Poe2Sha256Hex -Path $Target}}
$script:builds=0; $script:installed=0
try {{
    Invoke-Poe2WithFreshIndex {{
        param([bool]$RefreshingIndex)
        $script:builds++
        if ($RefreshingIndex -ne ($script:builds -eq 2)) {{throw 'wrong retry flag'}}
        $GgpkBuildSha256=$Bundles2BuildSha256=Get-Poe2Sha256Hex -Path $ContentGgpk
        if ('{case}' -eq 'bad-structure') {{throw 'incompatible'}}
        if ('{case}' -eq 'twice' -or ('{case}' -eq 'changed' -and !$RefreshingIndex)) {{
            [IO.File]::AppendAllText($ContentGgpk, 'new data')
        }}
        Assert-Poe2BuildIndex
        if ('{case}' -eq 'writer-rejected' -and !$RefreshingIndex) {{
            Invoke-TabletResourceTool -Mode '--patch-bundles' -Target $ContentGgpk -ZipPath '{ps_path(patch)}' -ExpectedIndexSha256 ('0' * 64)
        }}
        $script:installed++
    }}
}} catch {{
    if ($_.Exception.Message -notmatch 'incompatible|仍在变化') {{ throw }}
}}
Write-Output "$script:builds/$script:installed"
""")
    assert result.strip().splitlines()[-1] == {
        "stable": "1/1", "changed": "2/1", "twice": "2/0", "bad-structure": "1/0", "writer-rejected": "2/1",
    }[case]


def test_structurally_identical_cache_cannot_replace_new_localization(tmp_path):
    from tests.test_tablet_affixes import names, synthetic_baseitems

    original = synthetic_baseitems()
    fresh = original.replace("崇高石".encode("utf-16-le"), "新名称".encode("utf-16-le"))
    assert fresh != original
    assert names.build_structure_signature(original) == names.build_structure_signature(fresh)
    source = tmp_path / "current.dat"
    source.write_bytes(fresh)
    archive = write_patch(tmp_path, {TARGET: original})
    proof = archive.with_suffix(".summary.json")
    proof.write_text(json.dumps({"source_base_sha256": digest(original), "cached_zip_sha256": digest(archive.read_bytes())}))
    output = tmp_path / "safe.zip"
    result = run_windows_powershell(rf"""
$ErrorActionPreference='Stop'
. '{ps_path(COMMON)}'
{powershell_function(read(UPDATE), "New-CorePricePatchFromCache")}
$TcBaseItems='{ps_path(source)}'
$InstallInfo=@{{TcBaseItemsPath='{TARGET}'}}
function New-BaseItemZip {{ throw 'stale data was repackaged' }}
try {{
    New-CorePricePatchFromCache -CacheZip '{ps_path(archive)}' -OutputZip '{ps_path(output)}'
}} catch {{
    if ($_.Exception.Message -notlike '*缓存的基础数据与本次提取不同*') {{ throw }}
    'KEPT_NEW_LOCALIZATION'
}}
""")
    assert "KEPT_NEW_LOCALIZATION" in result and not output.exists()
