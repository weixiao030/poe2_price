import subprocess
from pathlib import Path

from tests.test_patched_restore_migration import powershell_function, ps_path, read, run_windows_powershell

ROOT = Path(__file__).resolve().parents[1]


def test_official_bundle_change_rejects_physical_restore_even_with_unchanged_dat(tmp_path):
    game = tmp_path / 'game'
    bundles = game / 'Bundles2'
    bundles.mkdir(parents=True)
    (game / 'PathOfExile.exe').write_bytes(b'fixture')
    (bundles / 'a.bundle.bin').write_bytes(b'official-before')
    (bundles / '_.index.bin').write_bytes(b'index')
    literal = lambda value: "'" + str(value).replace("'", "''") + "'"
    script = tmp_path / 'verify.ps1'
    script.write_text(f'''
$ErrorActionPreference='Stop'
. {literal(ROOT / '物价补丁/tools/poe1_patch_common.ps1')}
function Get-Poe1BaseItemsSignature {{ return @{{compatibility_sha256=('a'*64)}} }}
$Info=@{{InstallKind='Intl-Steam-Bundles2';TcBaseItemsPath='Data/BaseItemTypes.datc64'}}
$Zip=New-Poe1PhysicalRestoreZip -Poe1Dir {literal(game)} -InstallInfo $Info -CurrentBaseItems 'unchanged' -OutputZip {literal(tmp_path / 'restore.zip')} -RepoRoot {literal(tmp_path)}
$Manifest=Assert-Poe1PhysicalRestoreZip -ZipPath $Zip -InstallInfo $Info -CurrentBaseItems 'unchanged' -RepoRoot {literal(tmp_path)} -Poe1Dir {literal(game)}
if($Manifest.version -ne 2){{throw 'expected bound manifest'}}
[IO.File]::WriteAllText({literal(bundles / 'a.bundle.bin')},'official-after-different-size')
$Rejected=$false
try {{ Assert-Poe1PhysicalRestoreZip -ZipPath $Zip -InstallInfo $Info -CurrentBaseItems 'unchanged' -RepoRoot {literal(tmp_path)} -Poe1Dir {literal(game)} | Out-Null }}
catch {{ if($_.Exception.Message -notlike '*已过期*'){{throw}}; $Rejected=$true }}
if(!$Rejected){{throw 'stale physical archive accepted'}}
if([IO.File]::ReadAllText({literal(bundles / '_.index.bin')}) -ne 'index'){{throw 'index changed'}}
'STALE_BASE_REJECTED'
''', encoding='utf-8-sig')
    result = subprocess.run(['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(script)], capture_output=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert b'STALE_BASE_REJECTED' in result.stdout


def test_restore_selects_only_the_matching_installed_state_and_rechecks_before_swap(tmp_path):
    """Exercise real ZIP checks and the restore selection using a synthetic bundle index."""
    tools = ROOT / "物价补丁/tools"
    restore = read(tools / "restore_poe1_price_patch.ps1")
    selection = restore[restore.index("    $ExplicitPhysical ="):restore.index("    if (-not [string]::IsNullOrWhiteSpace($SelectedPhysical))")]
    save = powershell_function(read(tools / "update_poe1_price_patch.ps1"), "Write-Poe1Bundles2InstalledState")
    game = tmp_path / "game"
    bundles = game / "Bundles2"
    (bundles / "LibGGPK3").mkdir(parents=True)
    (game / "PathOfExile.exe").write_bytes(b"fixture")
    (bundles / "a.bundle.bin").write_bytes(b"official-files")
    (bundles / "_.index.bin").write_bytes(b"clean-index")
    script = rf"""
$ErrorActionPreference='Stop'
. '{ps_path(tools / 'poe1_patch_common.ps1')}'
{save}
function Get-Poe1BaseItemsSignature {{ return @{{compatibility_sha256=('a'*64)}} }}
function Get-Poe1DatInspection {{ return @{{baseitems=@{{patched=$script:Patched}};words=@{{patched=$false}}}} }}
function Assert-Poe2GameFilesAvailable {{}}
$script:Patched = $true
$Poe1Dir='{ps_path(game)}'
$PersistentDir=Join-Path $Poe1Dir '.poe1-price-patch'
$RestoreDir=Join-Path $Poe1Dir 'no-backup'
$RepoRoot=$Poe1Dir
$Current=@{{LocalizedBaseItems='base';LocalizedWords='words'}}
$InstallInfo=@{{InstallKind='POE1-Intl-Bundles2';Mode='Bundles2';EffectiveLanguageCode='zh-TW';TcBaseItemsPath='data/traditional chinese/baseitemtypes.datc64'}}
$PhysicalRestoreNames=@(Get-Poe1PhysicalRestoreZipCandidateNames $InstallInfo)
$Poe1Bundles2InstalledStatePath=Get-Poe1Bundles2InstalledStatePath $PersistentDir $InstallInfo
$Zip=New-Poe1PhysicalRestoreZip -Poe1Dir $Poe1Dir -InstallInfo $InstallInfo -CurrentBaseItems 'base' -OutputZip (Join-Path $PersistentDir $PhysicalRestoreNames[0]) -RepoRoot $RepoRoot
$Index=Join-Path $Poe1Dir 'Bundles2\_.index.bin'
[IO.File]::WriteAllText($Index,'priced-index')
function Choose-Backup([string]$PhysicalRestoreZip='', [string]$RestoreZip='') {{
{selection}
    if ($SelectedPhysical) {{ return 'physical' }}
    return 'logical'
}}
if ((Choose-Backup) -ne 'logical') {{ throw 'unbound backup implicitly selected' }}
$Fingerprint=Write-Poe1Bundles2InstalledState -RestoreZip $Zip
if ((Choose-Backup) -ne 'physical') {{ throw 'verified backup not selected' }}
if ((Choose-Backup -RestoreZip 'manual.zip') -ne 'logical') {{ throw 'explicit logical path ignored' }}
$script:Patched=$false
if ($null -ne (Choose-Backup)) {{ throw 'clean client would be rewritten' }}
$script:Patched=$true
$Later=Join-Path $Poe1Dir 'Bundles2\LibGGPK3\later.bin'
[IO.File]::WriteAllText($Later,'other patch')
if ((Choose-Backup) -ne 'logical') {{ throw 'stale snapshot selected after later patch' }}
$Rejected=$false
try {{ Choose-Backup -PhysicalRestoreZip $Zip }} catch {{ $Rejected=$_.Exception.Message -like '*与上次安装记录不一致*' }}
if (!$Rejected) {{ throw 'explicit stale backup accepted' }}
$Rejected=$false
try {{ Restore-Poe1PhysicalBundles2 $Poe1Dir $Zip $InstallInfo 'base' $RepoRoot -ExpectedFingerprint $Fingerprint }}
catch {{ $Rejected=$_.Exception.Message -like '*状态已并发变化*' }}
if (!$Rejected) {{ throw 'late state change was not caught' }}
if ([IO.File]::ReadAllText($Index) -ne 'priced-index' -or [IO.File]::ReadAllText($Later) -ne 'other patch') {{
    throw 'another patch was overwritten'
}}
if (Get-ChildItem -LiteralPath (Split-Path $Index) -Filter '.poe1-restore-*') {{ throw 'stage not cleaned' }}
[IO.File]::WriteAllText($Poe1Bundles2InstalledStatePath,'invalid-state')
if ((Choose-Backup) -ne 'logical') {{ throw 'invalid state was trusted' }}
'RESTORE_BINDING_OK'
"""
    assert "RESTORE_BINDING_OK" in run_windows_powershell(script)
