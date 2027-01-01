import errno
import os
import stat
import sys
import zipfile
from pathlib import Path

import pytest

TOOLS_DIR = Path(__file__).resolve().parents[1] / "物价补丁" / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import build_poe2scout_price_patch as builder
import poe2_island_rumour_patch as rumour
import poe2_name_price_patch as name_patch
import poe2_tablet_prices as tablet_prices
import poe2_tablet_refs as tablet_refs


def _winerror_permission(winerror: int, msg: str = "拒绝访问。") -> PermissionError:
    exc = PermissionError(errno.EACCES, msg)
    exc.winerror = winerror
    return exc


def test_replace_file_with_retry_recovers_from_transient_winerrors(tmp_path, monkeypatch):
    src = tmp_path / "src.tmp"
    dst = tmp_path / "dst.zip"
    src.write_bytes(b"new-content")
    dst.write_bytes(b"old-content")

    real_replace = os.replace
    attempts = 0
    errors = [
        _winerror_permission(5, "拒绝访问。"),
        _winerror_permission(32, "另一个程序正在使用此文件。"),
        _winerror_permission(33, "另一个程序已锁定文件的一部分。"),
    ]
    sleeps: list[float] = []

    def flaky_replace(a, b):
        nonlocal attempts
        attempts += 1
        if attempts <= len(errors):
            raise errors[attempts - 1]
        return real_replace(a, b)

    monkeypatch.setattr(os, "replace", flaky_replace)

    name_patch.replace_file_with_retry(
        src, dst, delays=(0.01, 0.02, 0.03, 0.04), sleep_fn=sleeps.append
    )

    assert dst.read_bytes() == b"new-content"
    assert not src.exists()
    assert attempts == 4
    assert sleeps == [0.01, 0.02, 0.03]


def test_replace_file_with_retry_clears_readonly_target(tmp_path):
    src = tmp_path / "src.tmp"
    dst = tmp_path / "dst.dat"
    src.write_bytes(b"updated")
    dst.write_bytes(b"readonly")
    os.chmod(dst, stat.S_IREAD)

    sleeps: list[float] = []
    name_patch.replace_file_with_retry(
        src, dst, delays=(0.01, 0.02), sleep_fn=sleeps.append
    )

    assert dst.read_bytes() == b"updated"
    assert not src.exists()


def test_replace_file_with_retry_does_not_retry_directory_or_missing_src(tmp_path):
    src = tmp_path / "src.tmp"
    src.write_bytes(b"data")
    target_dir = tmp_path / "folder"
    target_dir.mkdir()

    sleeps: list[float] = []
    with pytest.raises(OSError):
        name_patch.replace_file_with_retry(
            src, target_dir, delays=(0.01, 0.02), sleep_fn=sleeps.append
        )
    assert sleeps == []

    missing_src = tmp_path / "does-not-exist.tmp"
    with pytest.raises(FileNotFoundError):
        name_patch.replace_file_with_retry(
            missing_src, tmp_path / "out.dat", delays=(0.01, 0.02), sleep_fn=sleeps.append
        )
    assert sleeps == []


def test_replace_file_with_retry_raises_after_exhaustion(tmp_path, monkeypatch):
    src = tmp_path / "src.tmp"
    dst = tmp_path / "dst.zip"
    src.write_bytes(b"new")
    dst.write_bytes(b"old")

    sleeps: list[float] = []

    def always_denied(a, b):
        raise _winerror_permission(5, "拒绝访问。")

    monkeypatch.setattr(os, "replace", always_denied)

    with pytest.raises(PermissionError):
        name_patch.replace_file_with_retry(
            src, dst, delays=(0.01, 0.02), sleep_fn=sleeps.append
        )

    assert sleeps == [0.01, 0.02]
    assert dst.read_bytes() == b"old"


def test_upsert_zip_entry_builders_survive_transient_access_denied(tmp_path, monkeypatch):
    patch_zip = tmp_path / "物价补丁.zip"
    with zipfile.ZipFile(patch_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("data/balance/simplified chinese/baseitemtypes.datc64", b"base")

    real_replace = os.replace
    fail_budget = {"remaining": 2}

    def flaky_replace(a, b):
        if fail_budget["remaining"] > 0:
            fail_budget["remaining"] -= 1
            raise _winerror_permission(5, "拒绝访问。")
        return real_replace(a, b)

    monkeypatch.setattr(os, "replace", flaky_replace)
    monkeypatch.setattr(name_patch.time, "sleep", lambda _s: None)

    builder.upsert_zip_entry(
        patch_zip,
        "data/balance/simplified chinese/words.datc64",
        b"patched-words",
    )

    fail_budget["remaining"] = 2
    rumour.upsert_zip_entry(
        patch_zip,
        "data/balance/simplified chinese/endgamemaps.datc64",
        b"patched-rumours",
    )

    with zipfile.ZipFile(patch_zip, "r") as zf:
        assert zf.testzip() is None
        assert zf.read("data/balance/simplified chinese/baseitemtypes.datc64") == b"base"
        assert zf.read("data/balance/simplified chinese/words.datc64") == b"patched-words"
        assert zf.read("data/balance/simplified chinese/endgamemaps.datc64") == b"patched-rumours"

    leftovers = [p for p in tmp_path.iterdir() if p.name != "物价补丁.zip"]
    assert leftovers == []


def test_other_atomic_writers_survive_transient_access_denied(tmp_path, monkeypatch):
    real_replace = os.replace
    fail_budget = {"remaining": 1}

    def flaky_replace(a, b):
        if fail_budget["remaining"] > 0:
            fail_budget["remaining"] -= 1
            raise _winerror_permission(5, "拒绝访问。")
        return real_replace(a, b)

    monkeypatch.setattr(os, "replace", flaky_replace)
    monkeypatch.setattr(name_patch.time, "sleep", lambda _s: None)

    single_zip = tmp_path / "single.zip"
    name_patch.write_single_entry_zip_atomic(
        single_zip, "data/balance/baseitemtypes.datc64", b"single"
    )
    with zipfile.ZipFile(single_zip, "r") as zf:
        assert zf.read("data/balance/baseitemtypes.datc64") == b"single"

    fail_budget["remaining"] = 1
    cache_path = tmp_path / "tablet-cache.json"
    report: dict = {}
    tablet_prices._write_market_cache(cache_path, {"ok": True}, report)
    assert "cache_write_error" not in report
    assert '"ok": true' in cache_path.read_text(encoding="utf-8")

    fail_budget["remaining"] = 1
    restore_zip = tmp_path / "restore.zip"
    with zipfile.ZipFile(restore_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("data/balance/simplified chinese/words.datc64", b"orig")
        zf.writestr("metadata/items/toweraugments/poe2price/breach.it", b"temp")
    tablet_refs.clean_zip(restore_zip)
    with zipfile.ZipFile(restore_zip, "r") as zf:
        assert zf.namelist() == ["data/balance/simplified chinese/words.datc64"]
        assert zf.read("data/balance/simplified chinese/words.datc64") == b"orig"


def test_safe_unlink_does_not_mask_original_replace_error(tmp_path, monkeypatch):
    dst = tmp_path / "target.dat"
    dst.write_bytes(b"old")

    def denied_replace(a, b):
        raise _winerror_permission(5, "replace denied")

    def denied_unlink(self, missing_ok=False):
        raise _winerror_permission(32, "unlink denied")

    monkeypatch.setattr(os, "replace", denied_replace)
    monkeypatch.setattr(name_patch.time, "sleep", lambda _s: None)
    monkeypatch.setattr(Path, "unlink", denied_unlink)

    with pytest.raises(PermissionError, match="replace denied"):
        builder.atomic_write_bytes(dst, b"new")
