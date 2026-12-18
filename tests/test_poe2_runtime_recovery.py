"""POE2 must discard incomplete builds and never treat a broken probe as clean."""
import json
from pathlib import Path
import struct
import sys
import zipfile

import pytest

from tests.test_patched_restore_migration import (
    COMMON, RESTORE, ROOT, TOOLS, UPDATE, powershell_function, ps_path, read, run_windows_powershell,
)
from tests.test_tablet_affixes import names, synthetic_baseitems


PYTHON = ROOT / "desktop/.runtime/tools/python/poe_python.exe"
if not PYTHON.exists():
    PYTHON = Path(sys.executable)


@pytest.mark.parametrize("name,expected", [
    ("物品=<rare>{<cold>{<rgb(1,2,3)>{1.25D}}} \n", True),
    ("<rare>{<1C}", True), ("装备22.8e", True), ("名称没有标记", False),
    ("long item without marker 2C", False), ("xyz=99G", False),
    ("😀" * 5 + "22E", False), ("😀" * 5 + "2E", True),
])
def test_marker_probe_matches_legacy_rules(name, expected):
    assert names.has_price_marker(name) is expected


def test_probe_validates_all_rows_before_returning_a_boolean():
    data = bytearray(synthetic_baseitems())
    entry = names.scan_base_item_names(data)[-1]
    struct.pack_into("<I", data, entry.name_pointer_pos, 0xFFFFFFFE)
    with pytest.raises(ValueError, match="cannot read BaseItemTypes"):
        names.base_items_look_patched(bytes(data))


def test_import_check_allows_one_read_only_retry_and_caches_only_success():
    run_windows_powershell(rf"""
$ErrorActionPreference = 'Stop'
. '{ps_path(COMMON)}'
$script:calls = 0
function Invoke-Poe2Python {{
    param($Python, $ArgumentList, [switch]$Quiet, [switch]$RetryReadOnly)
    if (!$RetryReadOnly -or $ArgumentList[0] -ne '-c') {{ throw 'missing read-only import check' }}
    $script:calls++
    return [pscustomobject]@{{ExitCode=[int]($script:calls -eq 1)}}
}}
$exe = '{ps_path(PYTHON)}'
if (Test-Poe2PythonPackages $exe) {{ throw 'accepted failed check' }}
if (!(Test-Poe2PythonPackages $exe)) {{ throw 'cached failed check' }}
if (!(Test-Poe2PythonPackages $exe) -or $script:calls -ne 2) {{ throw 'success not cached' }}
""")


def test_failed_detector_output_is_discarded_but_write_calls_never_retry(tmp_path):
    probe = tmp_path / "poe2_name_price_patch.py"
    probe.write_text("""
from pathlib import Path
import ctypes, sys
attempts = Path(__file__).with_suffix(".txt")
with attempts.open("a", encoding="utf-8") as out:
    out.write(("fresh" if sys.pycache_prefix and sys.dont_write_bytecode else "normal") + "\\n")
if sys.argv[1] == "check-markers" and sys.argv[-1] == "ambiguous":
    print("clean\\npatched")
    sys.exit(0)
if sys.argv[-1] == "recover" and sys.pycache_prefix:
    print("patched")
    sys.exit(0)
print("clean", flush=True)
ctypes.windll.kernel32.ExitProcess(ctypes.c_uint32(0xC0000005))
""", encoding="utf-8")
    script = rf"""
$ErrorActionPreference = 'Stop'
. '{ps_path(COMMON)}'
$CodeToolsRoot = '{ps_path(tmp_path)}'
function Ensure-PythonRequests {{ return '{ps_path(PYTHON)}' }}
{powershell_function(read(UPDATE), "Test-BaseItemsLookPatched")}
$script:Poe2CompatibilityMode = $false
if (-not (Test-BaseItemsLookPatched 'recover')) {{ throw 'crashed clean result accepted' }}
if (-not $script:Poe2CompatibilityMode) {{ throw 'not in compatibility mode' }}
{powershell_function(read(RESTORE), "Test-BaseItemsLookPatched")}
foreach ($case in @('repeat', 'ambiguous')) {{
    try {{ Test-BaseItemsLookPatched $case; throw 'accepted invalid detection' }}
    catch {{
        if ($_.Exception.Message -notlike '*无法判断*') {{ throw }}
        if ($case -eq 'repeat' -and $_.Exception.Message -notlike '*再次异常退出*') {{ throw }}
    }}
}}
$result = Invoke-Poe2Python -Python '{ps_path(PYTHON)}' -ArgumentList @('{ps_path(probe)}','build') -Quiet
if (!$result.RuntimeFailure) {{ throw 'access violation not classified' }}
"""
    run_windows_powershell(script)
    assert probe.with_suffix(".txt").read_text().splitlines() == ["normal"] + ["fresh"] * 5


@pytest.mark.parametrize("sequence,expected,reason", [
    (["native", "ok"], ["full", "compat"], ""),
    (["cell", "ok"], ["full", "compat"], ""),
    (["primary-runtime", "ok"], ["full", "compat"], ""),
    (["primary-runtime", "primary-runtime"], ["full", "compat"], "再次异常退出"),
    (["native", "primary-offline"], ["full", "compat"], "国服所选赛季"),
    (["ordinary", "cell", "ok"], ["full", "core", "core-compat"], ""),
    (["native", "cell", "ok"], ["full", "compat", "core-compat"], ""),
    (["native", "cell", "cell"], ["full", "compat", "core-compat"], "再次异常退出"),
    (["primary-offline"], ["full"], "国服所选赛季"),
])
def test_price_build_restarts_only_once_with_isolated_outputs(tmp_path, sequence, expected, reason):
    fake = tmp_path / "builder.py"
    fake.write_text("""
from pathlib import Path
import ctypes, json, sys
def arg(key):
    return sys.argv[sys.argv.index(key) + 1]
folder = Path(arg("--out-dir"))
assert not list(folder.iterdir()), "previous attempt leaked into recovery"
assert arg("--price-palette") == "a,b,c,d,e" and arg("--poe-ninja-league") == "Test League"
assert arg("--price-source") == "poecurrency-cn"
assert arg("--poecurrency-summary-url") == "https://example.invalid/fixture?season=test"
core = "--preserve-words" in sys.argv
compat = "--compatibility-mode" in sys.argv
assert compat == bool(sys.dont_write_bytecode and sys.pycache_prefix)
assert all((opt in sys.argv) == core for opt in ("--no-uniques", "--no-tablet-prices", "--no-tablet-affixes"))
assert ("--tc-words" in sys.argv) != core
record = Path(__file__).with_suffix(".txt")
attempt = len(record.read_text().splitlines()) if record.exists() else 0
with record.open("a") as stream:
    stream.write((("core-compat" if compat else "core") if core else ("compat" if compat else "full")) + "\\n")
case = json.loads(Path(__file__).with_suffix(".json").read_text())[attempt]
print("case:", case, flush=True)
for key in ["--output-zip", "--patched-dat", "--report"]:
    output = Path(arg(key))
    assert output.parent == folder
    output.write_text(case)
(folder / "summary.json").write_text(case)
if case.startswith("primary-"):
    (folder / "poecurrency_cn_error.json").write_text("{}")
if case == "native":
    ctypes.windll.kernel32.ExitProcess(ctypes.c_uint32(0xC0000005))
if case == "cell":
    raise TypeError("'cell' object is not iterable")
if case == "primary-runtime":
    sys.exit("primary price source poecurrency-cn failed; AttributeError: 'str' object has no attribute 'price' and no __dict__ for setting new attributes")
if case == "primary-offline":
    print("warning: price source poe2scout failed; TypeError: Subscripted generics cannot be used with class and instance checks")
    sys.exit("no domestic feed")
if case != "ok":
    raise ValueError("ordinary optional-layer failure")
""", encoding="utf-8")
    fake.with_suffix(".json").write_text(json.dumps(sequence))
    script = read(UPDATE)
    start = script.index("    New-Item -ItemType Directory -Force -Path $BuildStageDir",
                         script.index("$WholeTabletLayerStatus ="))
    end = script.index("    Assert-File $StagePatchZip", start)
    output = run_windows_powershell(rf"""
$ErrorActionPreference = 'Stop'
. '{ps_path(COMMON)}'
{powershell_function(script, 'Get-CoreOnlyPriceBuildArgs')}
$Python = '{ps_path(PYTHON)}'
$BuildStageDir = '{ps_path(tmp_path / "build")}'
$OutDir = '{ps_path(tmp_path / "out")}'
$PriceBuildLog = Join-Path $OutDir 'price_patch_build.log'
$PricePatchZipName = 'patch.zip'
$UseChinaPriceSource = $true
$BuildPatchScope = 'all'
$CanPatchUniqueWords = $true
$TabletPrices = $true
$BuildArgs = @('{ps_path(fake)}', '--tc-words', 'words.dat', '--patch-scope', 'all',
    '--price-source', 'poecurrency-cn', '--poecurrency-summary-url', 'https://example.invalid/fixture?season=test',
    '--poe-ninja-league', 'Test League', '--price-palette', 'a,b,c,d,e')
try {{
    {script[start:end]}
    if ((Get-Content -LiteralPath $StagePatchZip -Raw) -cne 'ok' -or
        (Get-Content -LiteralPath $StageSummaryJson -Raw) -cne 'ok') {{ throw 'invalid result' }}
    Write-Output 'SUCCESS'
}} catch {{
    Write-Output ('FAILURE: ' + $_.Exception.Message)
}}
""")
    assert fake.with_suffix(".txt").read_text().splitlines() == expected, output
    if reason:
        assert "FAILURE:" in output and reason in output
    else:
        assert "SUCCESS" in output
    log = read(tmp_path / "out/price_patch_build.log")
    assert log.count("case: ") == len(sequence)
    if not reason:
        assert log == read(tmp_path / f"build/run-{len(sequence)}/price_patch_build.log")


def test_diagnostics_never_turn_an_optional_warning_or_a_generic_error_into_a_retry():
    script = powershell_function(read(COMMON), "Test-Poe2PythonRuntimeFailure")
    run_windows_powershell(script + r"""
$ErrorActionPreference='Stop'
foreach ($code in @(-1073741819, 3221225477)) {
    if (-not (Test-Poe2PythonRuntimeFailure $code '')) { throw 'native exit ignored' }
}
foreach ($message in @("TypeError: 'DictWriter' object is not callable",
        "TypeError: 'cell' object is not iterable", "TypeError: 'str_iterator' object is not callable",
        "Fatal Python error: _PyEval_EvalFrameDefault: Executing a cache.",
        "subprocess.CalledProcessError: Command 'build' returned non-zero exit status 3221225477.")) {
    if (-not (Test-Poe2PythonRuntimeFailure 1 $message)) { throw "missed $message" }
    if (Test-Poe2PythonRuntimeFailure 0 $message) { throw 'successful build retried' }
}
foreach ($message in @("TypeError: expected list", "ValueError: cannot parse price",
        "Windows fatal exception: access violation", "0xC0000005 in optional layer",
        "TypeError: 'cell' object is not iterable`nValueError: no usable price")) {
    if (Test-Poe2PythonRuntimeFailure 1 $message) { throw "unexpected retry: $message" }
}
""")


@pytest.mark.parametrize("outcome", ["success", "crash", "invalid-crc", "invalid-data"])
def test_reference_cleanup_never_reuses_or_publishes_failed_copies(tmp_path, outcome):
    original = tmp_path / "还原.zip"
    cleaned = tmp_path / "cleaned.zip"
    for target, content in ((original, b"original"), (cleaned, b"cleaned")):
        with zipfile.ZipFile(target, "w", zipfile.ZIP_STORED) as archive:
            archive.writestr("data/balance/baseitemtypes.datc64", content)
    before = original.read_bytes()
    if outcome == "invalid-crc":
        cleaned.write_bytes(cleaned.read_bytes().replace(b"cleaned", b"changed"))
    script = rf"""
$ErrorActionPreference = 'Stop'
. '{ps_path(COMMON)}'
$SourceZip = '{ps_path(original)}'
$Expected = (Get-FileHash -LiteralPath $SourceZip).Hash
$script:attempts = 0
function Invoke-Poe2Python {{
    param($Python, $ArgumentList, [switch]$Quiet)
    $script:attempts++
    $work = $ArgumentList[1]
    if ($work -eq $SourceZip -or (Get-FileHash -LiteralPath $work).Hash -ne $Expected) {{
        throw 'dirty attempt reused'
    }}
    if ($ArgumentList[2] -ne '--english' -or $ArgumentList[3] -ne 'english.dat') {{ throw 'missing English' }}
    if ('{outcome}' -eq 'invalid-data') {{
        return [pscustomobject]@{{ExitCode=1; RuntimeFailure=$false; Text='fixture invalid data'}}
    }}
    if ($script:attempts -eq 1 -or '{outcome}' -eq 'crash') {{
        [IO.File]::WriteAllText($work,'corruption')
        return [pscustomobject]@{{ExitCode=-1073741819; RuntimeFailure=$true; Text='fixture access violation'}}
    }}
    Copy-Item -LiteralPath '{ps_path(cleaned)}' -Destination $work -Force
    return [pscustomobject]@{{ExitCode=0; RuntimeFailure=$false}}
}}
try {{
    Invoke-Poe2TabletReferenceCleanup -Python 'python' -ScriptPath 'refs.py' -ZipPath $SourceZip -English 'english.dat'
    Write-Output 'CLEANED'
}} catch {{
    if ($_.Exception.Message -notmatch '清理碑牌还原引用失败|清理后的还原包校验失败') {{ throw }}
    Write-Output 'REJECTED'
}}
if ($script:attempts -ne {1 if outcome == 'invalid-data' else 2}) {{ throw 'unexpected number of attempts' }}
"""
    result = run_windows_powershell(script)
    if outcome == "success":
        assert "CLEANED" in result and original.read_bytes() == cleaned.read_bytes()
    else:
        assert "REJECTED" in result and original.read_bytes() == before
    assert not list(tmp_path.glob(".refs-*.zip"))


def test_island_build_and_cleanup_only_modify_the_successful_attempt(tmp_path):
    from tests.test_island_rumour_patch import SC_RUMOURS, load_module, make_endgame_maps_dat
    island = load_module()
    source = tmp_path / "maps.datc64"
    source.write_bytes(make_endgame_maps_dat(island, SC_RUMOURS))
    target = "data/balance/simplified chinese/endgamemaps.datc64"
    update = read(UPDATE)
    summary = update.index("    # Only use this invocation's staging summary")
    begin = update.index("    if ($PatchIslandRumourHintsEnabled)", summary)
    end = update.index("    # A cleanup-only ZIP", begin)
    run = tmp_path / "run-2"
    run.mkdir()
    archive = run / "patch.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("prior-content", b"retained")
    for enabled in (True, False):
        output = run / ("added.dat" if enabled else "cleaned.dat")
        run_windows_powershell(rf"""
$ErrorActionPreference = 'Stop'
. '{ps_path(COMMON)}'
Set-Location -LiteralPath '{ps_path(tmp_path)}'
function Write-Step {{}}
$CodeToolsRoot = '{ps_path(TOOLS)}'
$Python = '{ps_path(PYTHON)}'
$script:Poe2CompatibilityMode = $true
$StagePatchZip = '{ps_path(archive)}'
$StagePatchedEndgameMaps = '{ps_path(output)}'
$StageIslandReportJson = '{ps_path(run / "maps.json")}'
$InstallInfo = @{{TcEndgameMapsPath='{target}'}}
$TcEndgameMaps = '{ps_path(source)}'
$SourceEndgameMapsLooksPatched = $true
$PatchIslandRumourHintsEnabled = [bool]{int(enabled)}
{update[begin:end]}
if ($IslandRumourResult.ExitCode -ne 0) {{ throw $IslandRumourResult.Text }}
""")
        with zipfile.ZipFile(archive) as z:
            assert z.testzip() is None
            assert z.read("prior-content") == b"retained"
            assert z.read(target) == output.read_bytes()
        assert bool(island.get_patch_status(output, target)["patched_count"]) is enabled
        assert not (tmp_path / "物价补丁.zip").exists()
        source = output


def test_recovery_keeps_ordinary_quotes_and_tablet_resources_in_a_separate_phase(tmp_path, monkeypatch):
    from decimal import Decimal

    import build_poe2scout_price_patch as builder
    from tests.test_cn_historical_prices import snapshot
    from tests.test_tablet_affixes import csd, game_tables, refs
    from tests.test_tablet_worker import LEAGUE, TARGET, tablet_server

    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    en, tc = tmp_path / "en.dat", tmp_path / "tc.dat"
    for path, english in ((en, True), (tc, False)):
        raw = synthetic_baseitems(english=english)
        entries = names.scan_base_item_names(raw)
        edits, warnings = names.build_replacements(entries, [dict(
            metadata_path=entries[-1].metadata_path, new_name="E Item" if english else "E 物品",
        )], "=", False, "append", False)
        assert not warnings
        path.write_bytes(names.apply_replacements_append(raw, edits))
    template, descriptions = tmp_path / "template.it", tmp_path / "template.csd"
    template.write_text('Mods\n{\nstat_description_list = "Data/StatDescriptions/tablet_stat_descriptions.csd"\n}\n')
    descriptions.write_bytes(csd().encode("utf-8"))
    payload = snapshot(stale=False)
    events = []
    original_match = builder.match_cn_prices_to_base_items
    original_worker = builder.build_tablet_affix_resources_isolated

    def get_json(self, url, **kwargs):
        assert "poecurrency.top" in url
        events.append(("ordinary", builder._market_workers(self, 12)))
        return payload

    def match(*args, **kwargs):
        result = original_match(*args, **kwargs)
        events.append("matched")
        return result

    def resolve(*args, **kwargs):
        events.append("tablet")
        return LEAGUE

    def affix(**kwargs):
        events.append("parallel" if kwargs.get("before_apply") else "separate")
        return original_worker(**kwargs)

    monkeypatch.setattr(builder.RetryingRequests, "get_json", get_json)
    monkeypatch.setattr(builder, "match_cn_prices_to_base_items", match)
    monkeypatch.setattr(builder, "resolve_latest_tablet_league", resolve)
    monkeypatch.setattr(builder, "fetch_tablet_display_rates", lambda *args: (
        {"exalted": Decimal(1), "divine": Decimal(500)}, {"stale": False}))
    monkeypatch.setattr(builder, "build_tablet_affix_resources_isolated", affix)
    results = []
    for mode in ("normal", "recovery"):
        events.clear()
        out = tmp_path / mode
        archive = out / "patch.zip"
        with tablet_server() as (api, requests, _):
            args = ["--patch-scope", "currency", "--no-tablet-prices", "--resolved-leagues",
                    "--cn-reference-source", "none", "--fallback-price-sources", "none",
                    "--price-source", "poecurrency-cn", "--en-baseitems", str(en), "--tc-baseitems", str(tc),
                    "--out-dir", str(out), "--output-zip", str(archive), "--game-path", TARGET,
                    "--patched-dat", str(out / "patched.dat"), "--tablet-api-base", api,
                    "--tablet-template-it", str(template), "--tablet-template-csd", str(descriptions)]
            for key, path in game_tables(tmp_path).items():
                args.extend(["--" + key.replace("_", "-"), str(path)])
            if mode == "recovery":
                args.append("--compatibility-mode")
            assert builder.main(args) == 0
        if mode == "recovery":
            assert events == [("ordinary", 2), "matched", "tablet", "separate"]
        else:
            assert events[0] == ("ordinary", 12) and "parallel" in events
        assert len(requests) == 2 and {q["rarity"][0] for q in requests} == {"magic", "rare"}
        report = json.loads((out / "summary.json").read_text(encoding="utf-8"))
        assert report["matched_items"] == 1 and report["tablet_affixes"]["resources"]
        with zipfile.ZipFile(archive) as z:
            entries = {k: z.read(k) for k in z.namelist()}
        refs.validate_resources(entries)
        assert names.scan_base_item_names(entries[TARGET])[-1].name == "E 物品=<cold>{2.5C}"
        results.append((entries, (out / "matched_prices_detail.csv").read_bytes()))
    assert results[0] == results[1]
