"""Regression tests for Win32 extended-length path cleanup in Compact-LatestBaseItems."""
from pathlib import Path
import subprocess

from tests.test_patched_restore_migration import (
    COMMON,
    UPDATE,
    powershell_function,
    ps_path,
    read,
)


def _compact_prelude(repo_root: Path) -> str:
    update_source = read(UPDATE)
    compact_fn = powershell_function(update_source, "Compact-LatestBaseItems")
    return rf"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new()
. '{ps_path(COMMON)}'
$RepoRoot = '{ps_path(repo_root)}'
{compact_fn}
"""


def _run_ps_file(tmp_path: Path, name: str, script: str) -> subprocess.CompletedProcess:
    script_path = tmp_path / name
    script_path.write_text(script, encoding="utf-8-sig")
    return subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(script_path),
        ],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )


def test_compact_latest_base_items_removes_over_max_path_leftovers_and_keeps_required(tmp_path):
    # Mirror a long user profile directory so legacy GGPKExtractor npc/*.dds.header exceeds MAX_PATH (260).
    pad = "u" * max(1, 95 - len(str(tmp_path)))
    repo_root = tmp_path / f"Administrator.{pad}" / "engine"
    latest_dir = repo_root / "output" / "dat_files_latest"
    data_dir = latest_dir / "data"
    npc_dir = latest_dir / "npc"
    deep_dir = latest_dir / "legacy" / ("nested_" + "d" * 80) / ("sub_" + "e" * 80)
    data_dir.mkdir(parents=True)
    npc_dir.mkdir(parents=True)

    keep_file = data_dir / "data_balance_baseitemtypes.datc64"
    keep_file.write_bytes(b"keep-me")
    stale_data_file = data_dir / "stale_extra.datc64"
    stale_data_file.write_bytes(b"remove-me")

    long_dds_name = (
        "art_textures_interface_2d_2dart_uiimages_ingame_consolenew_"
        "currencyexchange_4k_ggg_concept_currencyexchange_itemslot_"
        "selected_alternative.dds.header"
    )
    long_dds_path = npc_dir / long_dds_name
    assert len(str(long_dds_path)) >= 262

    script = _compact_prelude(repo_root) + rf"""
if ($PSVersionTable.PSVersion.Major -ne 5) {{ throw 'Windows PowerShell 5.1 required' }}
$longFile = '{ps_path(long_dds_path)}'
$deepDir = '{ps_path(deep_dir)}'
$deepFile = $deepDir + '\' + ('x' * 90) + '.dds.header'
if ($longFile.Length -lt 262) {{ throw "Expected >=262 char path, got $($longFile.Length)" }}
if ($deepFile.Length -lt 320) {{ throw "Expected >=320 char path, got $($deepFile.Length)" }}

Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class TestLongPathMaker {{
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    public static extern bool CreateDirectoryW(string path, IntPtr sec);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    public static extern IntPtr CreateFileW(string path, uint access, uint share, IntPtr sec, uint disp, uint flags, IntPtr tmpl);
    [DllImport("kernel32.dll", SetLastError = true)]
    public static extern bool CloseHandle(IntPtr h);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    public static extern bool SetFileAttributesW(string path, uint attrs);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    public static extern uint GetFileAttributesW(string path);
    public static void EnsureDir(string standardPath) {{
        string[] parts = standardPath.Split(new[] {{ '\\' }}, StringSplitOptions.RemoveEmptyEntries);
        string cur = parts[0];
        for (int i = 1; i < parts.Length; i++) {{
            cur += "\\" + parts[i];
            CreateDirectoryW(@"\\?\" + cur, IntPtr.Zero);
        }}
    }}
    public static void Touch(string standardPath, bool readOnly) {{
        IntPtr h = CreateFileW(@"\\?\" + standardPath, 0x40000000u, 0, IntPtr.Zero, 2, 0x80, IntPtr.Zero);
        if (h == new IntPtr(-1)) throw new Exception("CreateFileW failed: " + Marshal.GetLastWin32Error());
        CloseHandle(h);
        if (readOnly) SetFileAttributesW(@"\\?\" + standardPath, 0x1u);
    }}
    public static bool Exists(string standardPath) {{
        return GetFileAttributesW(@"\\?\" + standardPath) != 0xFFFFFFFFu;
    }}
}}
'@

[TestLongPathMaker]::EnsureDir($deepDir)
[TestLongPathMaker]::Touch($longFile, $false)
[TestLongPathMaker]::Touch($deepFile, $true)
if (-not [TestLongPathMaker]::Exists($longFile)) {{ throw 'Setup failed for longFile' }}
if (-not [TestLongPathMaker]::Exists($deepFile)) {{ throw 'Setup failed for deepFile' }}

Compact-LatestBaseItems -Root '{ps_path(latest_dir)}' -KeepFiles @('{ps_path(keep_file)}')

if ([TestLongPathMaker]::Exists($longFile)) {{ throw 'Long npc .dds.header file was not removed' }}
if ([TestLongPathMaker]::Exists('{ps_path(npc_dir)}')) {{ throw 'Empty npc directory was not removed' }}
if ([TestLongPathMaker]::Exists($deepFile)) {{ throw 'Deep read-only file was not removed' }}
if ([TestLongPathMaker]::Exists('{ps_path(latest_dir / "legacy")}')) {{ throw 'Empty legacy directory tree was not removed' }}
if ([TestLongPathMaker]::Exists('{ps_path(stale_data_file)}')) {{ throw 'Stale file in data directory was not removed' }}
if (-not [TestLongPathMaker]::Exists('{ps_path(keep_file)}')) {{ throw 'Required keep file was removed' }}
'LONG_PATH_CLEANUP_OK'
"""
    result = _run_ps_file(tmp_path, "test_long_path.ps1", script)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "LONG_PATH_CLEANUP_OK" in result.stdout
    assert keep_file.read_bytes() == b"keep-me"


def test_compact_latest_base_items_does_not_follow_directory_junctions(tmp_path):
    repo_root = tmp_path / "engine"
    latest_dir = repo_root / "output" / "dat_files_latest"
    latest_dir.mkdir(parents=True)

    outside_dir = tmp_path / "outside_target"
    outside_dir.mkdir(parents=True)
    sentinel = outside_dir / "must_survive.txt"
    sentinel.write_text("safe", encoding="utf-8")

    junction = latest_dir / "linked_dir"
    mklink = subprocess.run(
        ["cmd.exe", "/c", "mklink", "/J", str(junction), str(outside_dir)],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    assert mklink.returncode == 0, mklink.stdout + mklink.stderr

    script = _compact_prelude(repo_root) + rf"""
Compact-LatestBaseItems -Root '{ps_path(latest_dir)}' -KeepFiles @()
'JUNCTION_SAFE_OK'
"""
    try:
        result = _run_ps_file(tmp_path, "test_junction.ps1", script)
        assert result.returncode == 0, result.stdout + result.stderr
        assert "JUNCTION_SAFE_OK" in result.stdout
        assert sentinel.exists() and sentinel.read_text(encoding="utf-8") == "safe"
    finally:
        if junction.exists():
            subprocess.run(["cmd.exe", "/c", "rmdir", str(junction)], check=False)


def test_compact_latest_base_items_warns_and_continues_on_locked_leftover_file(tmp_path):
    repo_root = tmp_path / "engine"
    latest_dir = repo_root / "output" / "dat_files_latest"
    data_dir = latest_dir / "data"
    data_dir.mkdir(parents=True)
    keep_file = data_dir / "keep.datc64"
    keep_file.write_text("keep", encoding="utf-8")
    locked_file = latest_dir / "locked.tmp"
    locked_file.write_text("locked", encoding="utf-8")
    unlocked_file = latest_dir / "unlocked.tmp"
    unlocked_file.write_text("unlocked", encoding="utf-8")

    script = _compact_prelude(repo_root) + rf"""
$stream = [System.IO.File]::Open('{ps_path(locked_file)}', [System.IO.FileMode]::Open, [System.IO.FileAccess]::ReadWrite, [System.IO.FileShare]::None)
try {{
    Compact-LatestBaseItems -Root '{ps_path(latest_dir)}' -KeepFiles @('{ps_path(keep_file)}') 3>&1 | ForEach-Object {{ Write-Output $_ }}
}}
finally {{
    $stream.Dispose()
}}
if (-not (Test-Path -LiteralPath '{ps_path(keep_file)}')) {{ throw 'Keep file missing' }}
if (Test-Path -LiteralPath '{ps_path(unlocked_file)}') {{ throw 'Unlocked stale file still present' }}
'LOCKED_NONFATAL_OK'
"""
    result = _run_ps_file(tmp_path, "test_locked.ps1", script)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "LOCKED_NONFATAL_OK" in result.stdout
    assert "未能删除" in result.stdout


def test_compact_latest_base_items_refuses_directory_outside_repo_root(tmp_path):
    repo_root = tmp_path / "engine"
    repo_root.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir(parents=True)
    sentinel = outside / "do_not_delete.txt"
    sentinel.write_text("safe", encoding="utf-8")

    script = _compact_prelude(repo_root) + rf"""
try {{
    Compact-LatestBaseItems -Root '{ps_path(outside)}' -KeepFiles @()
    throw 'Expected refusal for directory outside repo root'
}}
catch {{
    if ($_.Exception.Message -notmatch 'Refusing to clean extracted files outside patch folder') {{
        throw
    }}
    'OUTSIDE_REFUSED_OK'
}}
"""
    result = _run_ps_file(tmp_path, "test_outside.ps1", script)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "OUTSIDE_REFUSED_OK" in result.stdout
    assert sentinel.exists()


def test_compact_latest_base_items_works_without_add_type(tmp_path):
    """When Add-Type/csc.exe is unavailable, Compact-LatestBaseItems must still clean stale files and skip junctions."""
    repo_root = tmp_path / "engine"
    latest_dir = repo_root / "output" / "dat_files_latest"
    data_dir = latest_dir / "data"
    stale_dir = latest_dir / "stale_sub"
    data_dir.mkdir(parents=True)
    stale_dir.mkdir(parents=True)

    keep_file = data_dir / "keep.datc64"
    keep_file.write_bytes(b"keep")
    stale_ro = stale_dir / "readonly.tmp"
    stale_ro.write_bytes(b"drop")

    outside_dir = tmp_path / "outside_no_addtype"
    outside_dir.mkdir(parents=True)
    sentinel = outside_dir / "safe.txt"
    sentinel.write_text("safe", encoding="utf-8")
    junction = latest_dir / "linked_dir"
    mklink = subprocess.run(
        ["cmd.exe", "/c", "mklink", "/J", str(junction), str(outside_dir)],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    assert mklink.returncode == 0, mklink.stdout + mklink.stderr

    script = _compact_prelude(repo_root) + rf"""
$env:POE2_DISABLE_ADD_TYPE = '1'
[System.IO.File]::SetAttributes('{ps_path(stale_ro)}', [System.IO.FileAttributes]::ReadOnly)
Compact-LatestBaseItems -Root '{ps_path(latest_dir)}' -KeepFiles @('{ps_path(keep_file)}')
if (-not (Test-Path -LiteralPath '{ps_path(keep_file)}')) {{ throw 'Keep file missing' }}
if (Test-Path -LiteralPath '{ps_path(stale_ro)}') {{ throw 'Stale readonly file not removed' }}
if (Test-Path -LiteralPath '{ps_path(stale_dir)}') {{ throw 'Stale dir not removed' }}
'NO_ADDTYPE_CLEANUP_OK'
"""
    try:
        result = _run_ps_file(tmp_path, "test_no_addtype_cleanup.ps1", script)
        assert result.returncode == 0, result.stdout + result.stderr
        assert "NO_ADDTYPE_CLEANUP_OK" in result.stdout
        assert sentinel.exists() and sentinel.read_text(encoding="utf-8") == "safe"
    finally:
        if junction.exists():
            subprocess.run(["cmd.exe", "/c", "rmdir", str(junction)], check=False)
