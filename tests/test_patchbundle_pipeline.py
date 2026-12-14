import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "物价补丁" / "tools"
UPDATE = TOOLS / "update_price_patch.ps1"
RESTORE = TOOLS / "restore_price_patch.ps1"
COMMON = TOOLS / "poe2_patch_common.ps1"
BUNDLE_EXTRACTOR_SOURCE = ROOT / "build" / "BundleExtractor" / "Program.cs"
BUNDLE_EXTRACTOR_EXE = TOOLS / "BundleExtractor" / "BundleExtractor.exe"


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig")


def powershell_function(script: str, name: str, next_name: str) -> str:
    start = script.index(f"function {name}")
    end = script.index(f"function {next_name}", start)
    return script[start:end]


def test_bundle_extractor_has_single_load_batch_mode():
    source = read(BUNDLE_EXTRACTOR_SOURCE)
    assert 'args[0].Equals("--extract-list"' in source
    batch = source[source.index("static int ExtractFiles"):]
    assert "LoadIndex(indexPath, parsePaths: false)" in batch
    assert "TryGetFile(requestedPath" in batch
    assert "TryResolveFile(loaded.Index, filePath" in batch
    assert "Found unique similar file" in source


def test_published_bundle_extractor_exposes_batch_mode():
    result = subprocess.run(
        [str(BUNDLE_EXTRACTOR_EXE)],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
        timeout=15,
    )
    assert result.returncode == 1
    assert "--extract-list" in result.stdout


def test_update_batches_bundle_extraction_and_retries_transient_index_failures():
    script = read(UPDATE)
    batch = powershell_function(read(COMMON), "Invoke-Poe2BundleExtractBatch", "Get-Poe2ExtractFailureDetail")
    assert "--extract-ggpk-list" in batch
    restore = powershell_function(read(RESTORE), "Extract-CurrentGgpkBaseItemsForRestoreCheck", "Assert-GgpkRestoreApplied")
    assert "Invoke-Poe2BundleExtractBatch -Ggpk" in restore
    assert "GGPKExtractor" not in restore
    assert "--extract-list" in batch
    assert "MaxAttempts = 3" in batch
    assert "RetryDelaySeconds = 2" in batch
    assert "Start-Sleep" in batch
    extraction = script[script.index('Write-Step "使用 BundleExtractor 从 Bundles2 提取最新 BaseItemTypes"') :]
    assert "Invoke-Poe2BundleExtractBatch" in extraction
    assert "索引只加载一次" in extraction
    assert "Failed to extract $($Entry.Label)" in extraction


def test_update_does_not_repack_untouched_libggpk3_entries():
    script = read(UPDATE)
    install = script[script.index('Write-Step "使用 PatchBundle3 写入补丁到 Bundles2"') :]
    assert "Merge-ExistingBundlePatchEntries" not in install
    assert "untouched" in install.lower()
    assert "duplicated their bytes" in install


def test_patchbundle_calls_close_stdin_and_update_verifies_hashes():
    update = read(UPDATE)
    restore = read(RESTORE)
    expected_input = '-InputText "" -Quiet'
    assert expected_input in update
    assert expected_input in restore
    assert "Assert-Bundles2PatchApplied -ZipPath $TempPatchZip" in update
    verify = powershell_function(
        update,
        "Assert-Bundles2PatchApplied",
        "Update-RestoreZipEntry",
    )
    assert "--extract-list" in verify
    assert "SHA256" in verify
    assert "Content mismatch" in verify


def test_bundles2_write_preflight_checks_game_and_exclusive_index_access():
    common = read(COMMON)
    update = read(UPDATE)
    preflight = powershell_function(
        common,
        "Assert-Poe2GameFilesAvailable",
        "Test-Poe2ReleaseMode",
    )
    assert 'ProcessName -like "PathOfExile*"' in preflight
    assert "[System.IO.FileAccess]::ReadWrite" in preflight
    assert "[System.IO.FileShare]::None" in preflight
    assert "LauncherNames" not in preflight
    assert '"wegame", "rail"' not in preflight
    assert "检测到游戏平台" not in preflight
    assert update.count("Assert-Poe2GameFilesAvailable -Poe2Dir $Poe2Dir") >= 4
    assert '$GameMode -eq "Bundles2" -and -not $NoInstall -and -not $NoOpenTool' in update
