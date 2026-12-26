import json
import os
import string
import subprocess
import sys
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = REPO_ROOT / "物价补丁" / "tools"
COMMON_PS1 = TOOLS_DIR / "poe2_patch_common.ps1"
PROFILES_PS1 = TOOLS_DIR / "poe_patch_profiles.ps1"


def _find_free_drive_letter() -> str | None:
    for letter in reversed(string.ascii_uppercase):
        if letter in {"A", "B", "C"}:
            continue
        if not Path(f"{letter}:\\").exists():
            return letter
    return None


@pytest.mark.skipif(sys.platform != "win32", reason="Windows drive-root test")
def test_drive_root_ggpk_selection_and_discovery(tmp_path: Path) -> None:
    drive = _find_free_drive_letter()
    if not drive:
        pytest.skip("No unused Windows drive letter available for subst")

    (tmp_path / "Content.ggpk").write_bytes(b"GGPK")
    (tmp_path / "PathOfExile_x64.exe").write_bytes(b"MZ")

    mount = subprocess.run(
        ["subst", f"{drive}:", str(tmp_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    if mount.returncode != 0:
        pytest.skip(f"subst failed: {mount.stderr.strip()}")

    drive_root = f"{drive}:\\"
    try:
        script = f"""
$ErrorActionPreference = 'Stop'
. '{COMMON_PS1}'
. '{PROFILES_PS1}'
$fromRoot = Resolve-PoePatchManualSelection -RequestedGameVersion poe2 -Path '{drive_root}'
$fromGgpk = Resolve-PoePatchManualSelection -RequestedGameVersion poe2 -Path '{drive_root}Content.ggpk'
$fromExe = Resolve-PoePatchManualSelection -RequestedGameVersion poe2 -Path '{drive_root}PathOfExile_x64.exe'
$insideGgpk = Test-Poe2PathInside -Path '{drive_root}Content.ggpk' -Root '{drive_root}'
$outsideOther = Test-Poe2PathInside -Path 'C:\\Windows' -Root '{drive_root}'
$outputKey = Get-Poe2PatchOutputKey -Poe2Dir '{drive_root}'
$poe2Discovered = @(Get-Poe2GameDirectoryCandidates -IgnoreSavedDirectory | Where-Object {{ $_.Path -ieq '{drive_root}' }})
$poe1Discovered = @(Get-Poe1GameDirectoryCandidates -IgnoreSavedDirectory | Where-Object {{ $_.Path -ieq '{drive_root}' }})
[pscustomobject]@{{
    fromRoot = $fromRoot.Path
    fromGgpk = $fromGgpk.Path
    fromExe = $fromExe.Path
    installKind = $fromRoot.InstallInfo.InstallKind
    insideGgpk = $insideGgpk
    outsideOther = $outsideOther
    outputKeyLen = $outputKey.Length
    poe2DiscoveredCount = $poe2Discovered.Count
    poe1DiscoveredCount = $poe1Discovered.Count
}} | ConvertTo-Json -Compress
"""
        proc = subprocess.run(
            [
                "powershell.exe",
                "-NoLogo",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                script,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        data = json.loads(proc.stdout.strip().splitlines()[-1])
        assert data["fromRoot"].upper() == drive_root.upper()
        assert data["fromGgpk"].upper() == drive_root.upper()
        assert data["fromExe"].upper() == drive_root.upper()
        assert data["installKind"] == "Intl-Standalone-GGPK"
        assert data["insideGgpk"] is True
        assert data["outsideOther"] is False
        assert data["outputKeyLen"] == 16
        assert data["poe2DiscoveredCount"] >= 1
        assert data["poe1DiscoveredCount"] >= 1
    finally:
        subprocess.run(["subst", f"{drive}:", "/D"], capture_output=True, check=False)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows drive-root test")
def test_drive_root_bundles2_selection(tmp_path: Path) -> None:
    drive = _find_free_drive_letter()
    if not drive:
        pytest.skip("No unused Windows drive letter available for subst")

    bundles2 = tmp_path / "Bundles2"
    bundles2.mkdir()
    (bundles2 / "_.index.bin").write_bytes(b"IDX")

    mount = subprocess.run(
        ["subst", f"{drive}:", str(tmp_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    if mount.returncode != 0:
        pytest.skip(f"subst failed: {mount.stderr.strip()}")

    drive_root = f"{drive}:\\"
    try:
        script = f"""
$ErrorActionPreference = 'Stop'
. '{COMMON_PS1}'
. '{PROFILES_PS1}'
$fromRoot = Resolve-PoePatchManualSelection -RequestedGameVersion poe2 -Path '{drive_root}'
$fromIndex = Resolve-PoePatchManualSelection -RequestedGameVersion poe2 -Path '{drive_root}Bundles2\\_.index.bin'
$insideIndex = Test-Poe2PathInside -Path '{drive_root}Bundles2\\_.index.bin' -Root '{drive_root}'
[pscustomobject]@{{
    fromRoot = $fromRoot.Path
    fromIndex = $fromIndex.Path
    mode = $fromRoot.InstallInfo.Mode
    insideIndex = $insideIndex
}} | ConvertTo-Json -Compress
"""
        proc = subprocess.run(
            [
                "powershell.exe",
                "-NoLogo",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                script,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        data = json.loads(proc.stdout.strip().splitlines()[-1])
        assert data["fromRoot"].upper() == drive_root.upper()
        assert data["fromIndex"].upper() == drive_root.upper()
        assert data["mode"] == "Bundles2"
        assert data["insideIndex"] is True
    finally:
        subprocess.run(["subst", f"{drive}:", "/D"], capture_output=True, check=False)
