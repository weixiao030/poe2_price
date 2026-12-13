"""Only the actual GGPK index used for extraction may receive the built patch."""
import json
import os
import struct
import subprocess

import pytest

from tests.test_bundle_path_table_compatibility import EMPTY_INDEX, ROOT_HASH, bundle_tools

from tests.test_ggpk_index_declared_hash import (
    RESOURCE, WRITER, ggpk_helper, make_ggpk, patch_zip,
)


pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows Oodle runtime")


def cli(*args):
    return subprocess.run([str(WRITER), *map(str, args)], capture_output=True,
                          text=True, encoding="utf-8", timeout=90)


def test_checked_write_binds_extraction_to_actual_data_and_returns_receipt(tmp_path, ggpk_helper):
    target = make_ggpk(tmp_path, ggpk_helper)
    first = cli("--ggpk-index-sha256", target)
    assert first.returncode == 0
    digest = first.stdout.strip()
    assert digest == ggpk_helper("inspect", target)["actual"]
    patch = patch_zip(tmp_path, {RESOURCE: b"first revision\n"})
    transaction = tmp_path / "first transaction"
    install = cli("--patch-ggpk", target, patch, transaction, digest.lower())
    assert install.returncode == 0, install.stderr
    state = ggpk_helper("inspect", target)
    actual = state["actual"]
    assert actual != digest
    assert "GGPK-COMMITTED: " + actual in install.stdout
    assert cli("--ggpk-index-sha256", target).stdout.strip() == actual
    saved = target.read_bytes()
    receipt = (transaction / "manifest.json").read_bytes()
    repeated = cli("--patch-ggpk", target, patch, transaction, actual)
    assert repeated.returncode == 0 and "no write" in repeated.stdout
    assert "GGPK-COMMITTED:" not in repeated.stdout
    # Stale and malformed generations cannot touch even the recovery files.
    for expected in [digest, "invalid", "0" * 64]:
        rejected = cli("--patch-ggpk", target, patch, transaction, expected)
        assert rejected.returncode == 3
        assert "GGPK-COMMITTED:" not in rejected.stdout
        assert target.read_bytes() == saved
        assert (transaction / "manifest.json").read_bytes() == receipt
    newer = patch_zip(tmp_path, {RESOURCE: b"second revision\n"})
    stale = cli("--patch-ggpk", target, newer, transaction, digest)
    assert stale.returncode == 3 and target.read_bytes() == saved
    assert (transaction / "manifest.json").read_bytes() == receipt
    assert cli("--patch-ggpk", target, newer, transaction, actual).returncode == 0
    # A previous receipt can't overwrite a later successful commit.
    changed = target.read_bytes()
    assert changed != saved
    assert cli("--patch-ggpk", target, newer, transaction, actual).returncode == 3
    assert target.read_bytes() == changed


def test_exact_restore_checks_baseline_generation_and_resource_content(tmp_path, ggpk_helper, bundle_tools):
    path = "data/balance/traditional chinese/baseitemtypes.datc64"
    key = json.loads(bundle_tools.run("hash", EMPTY_INDEX, path).stdout)[path]
    name = b"Content/data/balance/fixture"
    original = b"clean data"
    raw = struct.pack("<ii", 1, len(name)) + name + struct.pack("<ii", len(original), 1)
    raw += struct.pack("<Qiii", key, 0, 0, len(original))
    raw += struct.pack("<iQiii", 1, ROOT_HASH, 0, 0, 0)
    raw += bundle_tools.unpack(EMPTY_INDEX.read_bytes(), tmp_path)[32:]
    target = make_ggpk(tmp_path, ggpk_helper, index_bytes=bundle_tools.pack(raw, tmp_path),
                       loose_files={name.decode() + ".bundle.bin": bundle_tools.pack(original, tmp_path)})
    initial = ggpk_helper("inspect", target)
    tx = target.parent / ".poe2-price-patch/resource-transaction"
    base = tx / "baseline.index.bin"
    for revision in (b"first", b"second"):
        result = cli("--patch-ggpk", target, patch_zip(tmp_path, {path: revision}))
        assert result.returncode == 0, result.stderr
        manifest = json.loads((tx / "manifest.json").read_text(encoding="utf8"))
        assert manifest["bundle"].startswith("Content/data/balance/poe2price-")
        assert manifest["baseline_sha256"] == initial["actual"]
    before = target.read_bytes()
    mismatch = cli("--restore-ggpk-baseline", target, patch_zip(tmp_path, {path: b"wrong revision"}))
    assert mismatch.returncode == 1
    assert target.read_bytes() == before
    restore = patch_zip(tmp_path, {path: original})
    saved = base.read_bytes()
    base.write_bytes(b"broken")
    assert cli("--restore-ggpk-baseline", target, restore).returncode == 1
    assert target.read_bytes() == before
    base.write_bytes(saved)
    restored = cli("--restore-ggpk-baseline", target, restore)
    assert restored.returncode == 0, restored.stderr
    assert ggpk_helper("inspect", target)["actual"] == initial["actual"]
    assert cli("--verify-ggpk-zip", target, restore).returncode == 0
    after = target.read_bytes()
    assert cli("--restore-ggpk-baseline", target, restore).returncode == 4
    assert target.read_bytes() == after
