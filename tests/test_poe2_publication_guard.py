"""A valid cleanup ZIP is not proof that any requested content was built."""
import json
from urllib.parse import urlsplit
from zipfile import ZipFile

import pytest

from tests.test_patched_restore_migration import (
    UPDATE, powershell_function, ps_path, read, run_windows_powershell,
)
from tests.test_tablet_affixes import synthetic_baseitems
from tests.test_tablet_latest_season import directory
from tests.test_whole_tablets import page, row
import build_poe2scout_price_patch as builder
import poe2_name_price_patch as names


def publication_gate(root, *, scope='none', whole=True, affixes=False, hints=None):
    """Execute the updater from staged summary through the publication boundary."""
    source = read(UPDATE)
    start = source.index("    # Only use this invocation's staging summary")
    end = source.index('    Write-Step "发布已验证补丁包"', start)
    helpers = '\n'.join(powershell_function(source, name)
                        for name in ('Get-TabletLayerStatus', 'Get-WholeTabletLayerStatus'))
    result = run_windows_powershell(rf"""
$ErrorActionPreference='Stop'
{helpers}
$StageSummary=@{{matched_items=99}}
$BuildStageDir='{ps_path(root)}'
$StageSummaryJson=Join-Path $BuildStageDir 'summary.json'
$BuildPatchScope='{scope}'
$PatchOrdinaryPriceFetchEnabled=$BuildPatchScope -ne 'none'
$TabletPrices=$WholeTabletEnabled=${str(whole).lower()}
$PatchTabletAffixesEnabled=${str(affixes).lower()}
$PatchPriceFetchEnabled=$PatchOrdinaryPriceFetchEnabled -or $TabletPrices -or $PatchTabletAffixesEnabled
$PatchIslandRumourHintsEnabled=${str(hints is not None).lower()}
$StagePatchedEndgameMaps=Join-Path $BuildStageDir 'maps.dat'
$StageIslandReportJson=Join-Path $BuildStageDir 'island.json'
$TcEndgameMaps=Join-Path $BuildStageDir 'source.dat'
$CodeToolsRoot=$BuildStageDir
function Write-Step {{}}
function Invoke-Poe2Python {{
    if (${str(bool(hints)).lower()}) {{
        'map' | Set-Content -LiteralPath $StagePatchedEndgameMaps
        return [pscustomobject]@{{ExitCode=0}}
    }}
    return [pscustomobject]@{{ExitCode=1}}
}}
function Test-EndgameMapsLookPatched {{ return ${str(bool(hints)).lower()} }}
try {{
    {source[start:end]}
    'PUBLISH'
}} catch {{
    if ($_.Exception.Message -notlike '*未生成任何所选补丁内容*') {{ throw }}
    'KEEP'
}}
""")
    return result.strip().splitlines()[-1]


def test_tablet_only_cleanup_zip_is_not_published_and_recovers_without_cache(tmp_path, monkeypatch):
    target = 'data/balance/simplified chinese/baseitemtypes.datc64'
    english, local = tmp_path / 'english.dat', tmp_path / 'local.dat'
    english.write_bytes(synthetic_baseitems(True))
    local.write_bytes(synthetic_baseitems(False))
    archive = tmp_path / 'patch.zip'

    class Client:
        ready = False

        def __init__(self, **kwargs): pass
        def request_metrics(self): return []
        def get_json(self, url):
            path = urlsplit(url).path
            if path.endswith('/leagues'):
                return directory('cn')
            if path.endswith('/currencies'):
                raise RuntimeError('missing FX')
            if path.endswith('/whole-tablets/prices'):
                if self.ready:
                    return page([row()])
                return page([row(status='pending', prices={}, sample_count=0)], stale=True,
                            updated_at=None, snapshot=None, collection={'state': 'collecting'})
            raise AssertionError(url)

    monkeypatch.setattr(builder, 'RetryingRequests', Client)
    args = [
        '--patch-scope', 'none', '--price-source', 'poecurrency-cn', '--no-uniques',
        '--no-tablet-affixes', '--en-baseitems', str(english), '--tc-baseitems', str(local),
        '--out-dir', str(tmp_path), '--output-zip', str(archive), '--game-path', target,
        '--patched-dat', str(tmp_path / 'local.patched.dat'),
    ]
    for ready in (False, True, False):
        Client.ready = ready
        assert builder.main(args) == 0
        with ZipFile(archive) as z:
            assert z.testzip() is None
            entries = names.scan_base_item_names(z.read(target))
        assert any('100E' in entry.name for entry in entries) is ready
        assert publication_gate(tmp_path) == ('PUBLISH' if ready else 'KEEP')


@pytest.mark.parametrize('options,summary,outcome', [
    ({'whole': False, 'affixes': True}, {'tablet_affixes': {'status': 'skipped'}}, 'KEEP'),
    ({'whole': False, 'affixes': True}, {'tablet_affixes': {'status': 'partial', 'resources': ['r']}}, 'PUBLISH'),
    ({}, {'whole_tablets': {'installation_status': 'unavailable', 'base_names': ['r']}}, 'PUBLISH'),
    ({}, {'whole_tablets': {'installation_status': 'unavailable', 'unique_names': ['r']}}, 'PUBLISH'),
    ({'whole': False, 'hints': False}, {}, 'KEEP'),
    ({'hints': True}, {'whole_tablets': {'status': 'unavailable'}}, 'PUBLISH'),
    ({'scope': 'currency'}, {'matched_items': 0, 'price_items': 50}, 'KEEP'),
    ({'scope': 'currency'}, {'matched_items': 1}, 'PUBLISH'),
    ({'scope': 'uniques'}, {'unique_words_patched': 1}, 'PUBLISH'),
    ({'scope': 'uniques'}, {'unique_words_patched': 0}, 'KEEP'),
    ({'whole': False}, {}, 'PUBLISH'),  # Explicit offline cleanup is not an update.
])
def test_only_confirmed_output_counts_towards_selected_features(tmp_path, options, summary, outcome):
    (tmp_path / 'summary.json').write_text(json.dumps(summary), encoding='utf8')
    assert publication_gate(tmp_path, **options) == outcome


def test_invalid_stage_summary_cannot_reuse_previous_prices(tmp_path):
    (tmp_path / 'summary.json').write_text('{', encoding='utf8')
    assert publication_gate(tmp_path, scope='currency') == 'KEEP'


def test_tablet_only_builder_failure_never_retries_as_cleanup(tmp_path):
    source = read(UPDATE)
    start = source.index('    New-Item -ItemType Directory -Force -Path $BuildStageDir',
                         source.index('$WholeTabletLayerStatus ='))
    end = source.index('    Assert-File $StagePatchZip', start)
    result = run_windows_powershell(rf"""
$ErrorActionPreference='Stop'
$BuildStageDir=Join-Path '{ps_path(tmp_path)}' 'stage'
$OutDir=Join-Path '{ps_path(tmp_path)}' 'out'
$StagePriceBuildLog=Join-Path $BuildStageDir 'build.log'
$PriceBuildLog=Join-Path $OutDir 'build.log'
$BuildPatchScope='none'
$TabletPrices=$true
$PatchIslandRumourHintsEnabled=$false
$script:Attempts=0
function Invoke-Poe2Python {{
    $script:Attempts++
    [pscustomobject]@{{ExitCode=1; Text='fixture failure'}}
}}
function Get-CoreOnlyPriceBuildArgs {{ throw 'unexpected cleanup retry' }}
try {{
    {source[start:end]}
    throw 'failure ignored'
}} catch {{
    if ($_.Exception.Message -notlike 'Price fetch or patch build failed.*') {{ throw }}
}}
$script:Attempts
""")
    assert result.strip() == '1'
