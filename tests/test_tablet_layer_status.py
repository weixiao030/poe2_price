import base64
import json
from pathlib import Path
import shutil
import subprocess

import pytest


def test_tablet_options_separate_plain_and_colored_prices_only_for_active_affixes():
    shell = shutil.which('powershell.exe') or shutil.which('pwsh')
    if not shell:
        pytest.skip('PowerShell required')
    source = Path(__file__).resolve().parents[1] / '物价补丁/tools/update_price_patch.ps1'
    script = r'''
$tokens=$null; $errors=$null
$ast=[System.Management.Automation.Language.Parser]::ParseFile('__SOURCE__',[ref]$tokens,[ref]$errors)
if ($errors.Count) { throw $errors[0] }
$node=$ast.Find({param($n) $n -is [System.Management.Automation.Language.AssignmentStatementAst] -and $n.Left.Extent.Text -eq '$PriceCacheKey'},$true)
$InstallInfo=@{InstallKind='CN-Bundles2'; LanguageFileSlug='zh-CN'}
$BuildPatchScope='all'; $PatchBuildMode='append'; $CanPatchUniqueWords=$true
$PatchIslandRumourHintsEnabled=$true; $LeagueCacheToken='same-season'
$results=@()
foreach ($TabletAffixColors in @($true,$false)) {
    foreach ($PatchTabletAffixesEnabled in @($false,$true)) {
        foreach ($TabletPrices in @($false,$true)) {
            Invoke-Expression $node.Extent.Text
            $results+=$PriceCacheKey
        }
    }
}
$results | ConvertTo-Json -Compress
'''.replace('__SOURCE__', str(source).replace("'", "''"))
    result = subprocess.run([shell, '-NoProfile', '-EncodedCommand',
                             base64.b64encode(script.encode('utf-16-le')).decode()],
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    keys = json.loads(result.stdout)
    assert len(set(keys)) == 6
    assert keys[4:6] == keys[:2]
    assert all('_affix-plain' not in key for key in keys[:6])
    assert [key.replace('_affix-plain-v1', '') for key in keys[6:]] == keys[2:4]
    assert all(key.endswith('_league-same-season') for key in keys)
    assert '_tablet-prices-off_' in keys[0] and '_tablet-prices-on_' in keys[1]
    assert keys[2].replace('_tablet-markup-v1', '') == keys[0]
    assert keys[3].replace('_tablet-markup-v1', '') == keys[1]


def test_poe2_plain_price_colors_separates_cache_key_and_ignores_palette():
    shell = shutil.which('powershell.exe') or shutil.which('pwsh')
    if not shell:
        pytest.skip('PowerShell required')
    source = Path(__file__).resolve().parents[1] / '物价补丁/tools/update_price_patch.ps1'
    script = r'''
$tokens=$null; $errors=$null
$ast=[System.Management.Automation.Language.Parser]::ParseFile('__SOURCE__',[ref]$tokens,[ref]$errors)
if ($errors.Count) { throw $errors[0] }
$node=$ast.Find({param($n) $n -is [System.Management.Automation.Language.AssignmentStatementAst] -and $n.Left.Extent.Text -eq '$PriceCacheKey'},$true)
$InstallInfo=@{InstallKind='CN-Bundles2'; LanguageFileSlug='zh-CN'}
$BuildPatchScope='all'; $PatchBuildMode='append'; $CanPatchUniqueWords=$true
$PatchIslandRumourHintsEnabled=$true; $PatchTabletAffixesEnabled=$true; $TabletPrices=$true
$LeagueCacheToken='same-season'
$results=@()
foreach ($case in @(
    @{PriceColors=$true; TabletAffixColors=$true; PricePalette=''},
    @{PriceColors=$true; TabletAffixColors=$true; PricePalette='auto,112233,auto,auto,auto'},
    @{PriceColors=$false; TabletAffixColors=$true; PricePalette=''},
    @{PriceColors=$false; TabletAffixColors=$false; PricePalette='auto,112233,auto,auto,auto'}
)) {
    $PriceColors=$case.PriceColors; $TabletAffixColors=$case.TabletAffixColors; $PricePalette=$case.PricePalette
    Invoke-Expression $node.Extent.Text
    $results+=$PriceCacheKey
}
$results | ConvertTo-Json -Compress
'''.replace('__SOURCE__', str(source).replace("'", "''"))
    result = subprocess.run([shell, '-NoProfile', '-EncodedCommand',
                             base64.b64encode(script.encode('utf-16-le')).decode()],
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    colored, colored_custom, plain_a, plain_b = json.loads(result.stdout)
    assert '_price-plain-v1' not in colored
    assert '_palette-auto,112233,auto,auto,auto' in colored_custom
    assert '_price-plain-v1' in plain_a
    assert plain_a == plain_b
    assert '_palette-' not in plain_b and '_affix-plain-v1' not in plain_b
    assert plain_a.replace('_price-plain-v1', '') == colored


def test_current_summary_distinguishes_missing_layer_from_missing_single_quote():
    shell = shutil.which('powershell.exe') or shutil.which('pwsh')
    if not shell:
        pytest.skip('PowerShell required')
    source = Path(__file__).resolve().parents[1] / '物价补丁/tools/update_price_patch.ps1'
    script = r'''
$tokens=$null; $errors=$null
$ast=[System.Management.Automation.Language.Parser]::ParseFile('__SOURCE__',[ref]$tokens,[ref]$errors)
if ($errors.Count) { throw $errors[0] }
$node=$ast.Find({param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Get-TabletLayerStatus'},$true)
Invoke-Expression $node.Extent.Text
$cases=@(
    [pscustomobject]@{status='skipped';reason='offline'},
    [pscustomobject]@{status='partial';resources=@()},
    [pscustomobject]@{status='partial';resources=@(@{tablet='Ritual_Tablet'});game_coverage=@{missing_quotes=@('one')}},
    [pscustomobject]@{status='ok';resources=@(@{tablet='Ritual_Tablet'})},
    [pscustomobject]@{status='partial'},
    $null
)
$results=@($cases | ForEach-Object { Get-TabletLayerStatus -Enabled $true -Summary @{tablet_affixes=$_} })
$results+=Get-TabletLayerStatus -Enabled $false -Summary $null
$node=$ast.Find({param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Get-WholeTabletLayerStatus'},$true)
Invoke-Expression $node.Extent.Text
$results+=Get-WholeTabletLayerStatus -Enabled $true -Summary @{whole_tablets=@{status='partial';installation_status='applied'}}
$results+=Get-WholeTabletLayerStatus -Enabled $true -Summary @{whole_tablets=@{status='unavailable';installation_status='unavailable'}}
$results+=Get-WholeTabletLayerStatus -Enabled $true -Summary $null
$results+=Get-WholeTabletLayerStatus -Enabled $false -Summary $null
$results | ConvertTo-Json -Compress
'''.replace('__SOURCE__', str(source).replace("'", "''"))
    encoded = base64.b64encode(script.encode('utf-16-le')).decode()
    result = subprocess.run([shell, '-NoProfile', '-EncodedCommand', encoded], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == ['unavailable', 'unavailable', 'applied', 'applied', 'unavailable', 'unknown', 'disabled',
                                        'applied', 'unavailable', 'unknown', 'disabled']
