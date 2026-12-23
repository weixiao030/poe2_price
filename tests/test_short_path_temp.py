"""Regression tests for Windows PowerShell 5.1 8.3 short-path normalization and temp cleanup."""
import os
from pathlib import Path
import subprocess

from tests.test_patched_restore_migration import (
    COMMON,
    ROOT,
    ps_path,
)


def _run_ps_file(
    tmp_path: Path,
    name: str,
    script: str,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess:
    script_path = tmp_path / name
    script_path.write_text(script, encoding="utf-8-sig")
    run_env = os.environ.copy()
    if env:
        for k, v in env.items():
            for existing in list(run_env):
                if existing.upper() == k.upper():
                    del run_env[existing]
            run_env[k] = v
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
        env=run_env,
        timeout=60,
    )


def _make_longer_short_name_dir(tmp_path: Path) -> tuple[Path, str] | None:
    """Create a directory whose 8.3 short name is strictly longer than its real name (e.g. 'a b' -> 'ABxxxx~1')."""
    target = tmp_path / "a b"
    target.mkdir(parents=True, exist_ok=True)
    probe = _run_ps_file(
        tmp_path,
        "probe_short.ps1",
        rf"""
$ErrorActionPreference = 'Stop'
$fso = New-Object -ComObject Scripting.FileSystemObject
$short = $fso.GetFolder('{ps_path(target)}').ShortPath
$leaf = Split-Path -Leaf $short
Write-Output $leaf
""",
    )
    assert probe.returncode == 0, probe.stdout + probe.stderr
    short_leaf = probe.stdout.strip().splitlines()[-1]
    if short_leaf.lower() == target.name.lower() or len(short_leaf) <= len(target.name):
        return None
    mixed_short = str(tmp_path / short_leaf)
    return target, mixed_short


def test_common_normalizes_8dot3_temp_env_and_avoids_ps51_item_does_not_exist(tmp_path):
    created = _make_longer_short_name_dir(tmp_path)
    if created is None:
        # Volume has 8.3 short-name generation disabled; still verify common loads and normalizes TEMP.
        temp_dir = tmp_path / "a b" / "AppData" / "Local" / "Temp"
        temp_dir.mkdir(parents=True, exist_ok=True)
        res = _run_ps_file(
            tmp_path,
            "test_basic_temp.ps1",
            rf"""
$ErrorActionPreference = 'Stop'
. '{ps_path(COMMON)}'
if ($env:TEMP -ne '{ps_path(temp_dir)}') {{ throw "Unexpected TEMP: $env:TEMP" }}
'BASIC_OK'
""",
            env={"TEMP": str(temp_dir), "TMP": str(temp_dir)},
        )
        assert res.returncode == 0, res.stdout + res.stderr
        assert "BASIC_OK" in res.stdout
        return

    real_profile, short_profile = created
    real_temp = real_profile / "AppData" / "Local" / "Temp"
    real_temp.mkdir(parents=True, exist_ok=True)
    short_temp = str(Path(short_profile) / "AppData" / "Local" / "Temp")

    # 1. Confirm raw PowerShell 5.1 Remove-Item -Recurse fails on a non-empty dir under the 8.3 short path
    #    when CWD is on the same drive (just like desktop worker.ps1 running under C:\Users\...\AppData).
    repro_sub = str(Path(short_temp) / "raw_repro_dir")
    repro = _run_ps_file(
        tmp_path,
        "repro_bug.ps1",
        rf"""
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath '{ps_path(tmp_path)}'
New-Item -ItemType Directory -Force -Path '{ps_path(Path(repro_sub))}' | Out-Null
[System.IO.File]::WriteAllText('{ps_path(Path(repro_sub))}\child.txt', 'x')
try {{
    Remove-Item -LiteralPath '{ps_path(Path(repro_sub))}' -Recurse -Force
    'UNEXPECTED_SUCCESS'
}} catch {{
    Write-Output ("REPRO_ERR:" + $_.Exception.Message)
}}
""",
    )
    assert repro.returncode == 0, repro.stdout + repro.stderr
    assert "REPRO_ERR:" in repro.stdout

    # 2. Confirm dot-sourcing poe2_patch_common.ps1 auto-normalizes TEMP/TMP to real long paths
    #    so Set-Location, Push-Location, Remove-Item -Recurse, and Remove-Poe2TempPath all succeed.
    verify = _run_ps_file(
        tmp_path,
        "verify_fix.ps1",
        rf"""
$ErrorActionPreference = 'Stop'
. '{ps_path(COMMON)}'
$expectedTemp = '{ps_path(real_temp)}'
if ($env:TEMP.ToLowerInvariant() -ne $expectedTemp.ToLowerInvariant()) {{
    throw "TEMP was not normalized: got '$env:TEMP', expected '$expectedTemp'"
}}
if ($env:TMP.ToLowerInvariant() -ne $expectedTemp.ToLowerInvariant()) {{
    throw "TMP was not normalized: got '$env:TMP', expected '$expectedTemp'"
}}

# Non-existent leaf path under an 8.3 short directory must still expand its existing ancestor.
$futureShort = '{ps_path(Path(short_profile))}\not_yet_created\nested\item.tmp'
$futureLong = ConvertTo-Poe2LongPath -Path $futureShort
$expectedFuture = '{ps_path(real_profile)}\not_yet_created\nested\item.tmp'
if ($futureLong.ToLowerInvariant() -ne $expectedFuture.ToLowerInvariant()) {{
    throw "Future path not normalized: got '$futureLong', expected '$expectedFuture'"
}}

# Standard PowerShell directory operations now succeed under normalized $env:TEMP (even with CWD on the same drive).
Set-Location -LiteralPath '{ps_path(tmp_path)}'
$work = Join-Path $env:TEMP 'work_dir'
New-Item -ItemType Directory -Force -Path (Join-Path $work 'sub') | Out-Null
[System.IO.File]::WriteAllText((Join-Path $work 'sub\a.txt'), 'ok')
Push-Location -LiteralPath $work
Pop-Location
Remove-Item -LiteralPath $work -Recurse -Force
if ([System.IO.Directory]::Exists($work)) {{ throw 'work_dir still exists' }}

# Remove-Poe2TempPath must also safely remove raw 8.3 short paths including read-only files.
$rawDir = '{ps_path(Path(short_temp))}\raw_cleanup_dir'
New-Item -ItemType Directory -Force -Path (Join-Path $rawDir 'nested') | Out-Null
$roFile = Join-Path $rawDir 'nested\readonly.dat'
[System.IO.File]::WriteAllText($roFile, 'data')
[System.IO.File]::SetAttributes($roFile, [System.IO.FileAttributes]::ReadOnly)
Remove-Poe2TempPath -Path $rawDir
if ([System.IO.Directory]::Exists((ConvertTo-Poe2LongPath -Path $rawDir))) {{
    throw 'raw_cleanup_dir still exists'
}}

# Remove-Poe2TempPath must also clean up the leftover repro dir without throwing.
Remove-Poe2TempPath -Path '{ps_path(Path(repro_sub))}'
if ([System.IO.Directory]::Exists((ConvertTo-Poe2LongPath -Path '{ps_path(Path(repro_sub))}'))) {{
    throw 'raw_repro_dir still exists'
}}

'SHORT_PATH_FIX_OK'
""",
        env={"TEMP": short_temp, "TMP": short_temp},
    )
    assert verify.returncode == 0, verify.stdout + verify.stderr
    assert "SHORT_PATH_FIX_OK" in verify.stdout


def test_initialize_long_temp_falls_back_when_temp_points_to_missing_directory(tmp_path):
    missing = tmp_path / "does_not_exist_temp_dir"
    valid_tmp = tmp_path / "valid_tmp_dir"
    valid_tmp.mkdir()
    res = _run_ps_file(
        tmp_path,
        "test_missing_temp.ps1",
        rf"""
$ErrorActionPreference = 'Stop'
. '{ps_path(COMMON)}'
if (-not [System.IO.Directory]::Exists($env:TEMP)) {{
    throw "TEMP does not exist after fallback: $env:TEMP"
}}
if ($env:TEMP.ToLowerInvariant() -ne '{ps_path(valid_tmp)}'.ToLowerInvariant()) {{
    throw "Expected fallback to valid TMP, got: $env:TEMP"
}}
'FALLBACK_OK'
""",
        env={"TEMP": str(missing), "TMP": str(valid_tmp)},
    )
    assert res.returncode == 0, res.stdout + res.stderr
    assert "FALLBACK_OK" in res.stdout


def test_entry_scripts_normalize_repo_root_before_set_location():
    scripts = [
        ROOT / "物价补丁/tools/update_price_patch.ps1",
        ROOT / "物价补丁/tools/restore_price_patch.ps1",
        ROOT / "物价补丁/tools/update_poe1_price_patch.ps1",
        ROOT / "物价补丁/tools/restore_poe1_price_patch.ps1",
        ROOT / "物价补丁/tools/localize_poe1.ps1",
        ROOT / "desktop/resources/worker.ps1",
    ]
    for path in scripts:
        text = path.read_text(encoding="utf-8-sig")
        assert "ConvertTo-Poe2LongPath" in text, f"{path} missing ConvertTo-Poe2LongPath"
