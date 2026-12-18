"""The standalone collector returns scoped evidence, without launching the engine."""
import hashlib
import json
import zipfile

from tests.test_patched_restore_migration import ROOT, ps_path, run_windows_powershell


def test_collector_compares_runtime_bytes_and_limits_shared_data(tmp_path):
    engine = tmp_path / "profile/engine"
    files = engine / "tools"
    files.mkdir(parents=True)
    logs = engine.parent / "logs"
    logs.mkdir()
    reports = tmp_path / "reports"
    install = tmp_path / "installed/resources"
    (install / "engine").mkdir(parents=True)
    (engine / ".ready").write_text("same-id")
    (files / "poe2_name_price_patch.py").write_bytes(b"raise SystemExit('must not be executed')")
    (files / "poe2_tablet_worker.py").write_bytes(b"valid")
    good = hashlib.sha256(b"valid").hexdigest()
    (install / "engine/manifest.json").write_text(json.dumps({
        "id": "same-id", "files": {"tools/poe2_name_price_patch.py": good,
                                    "tools/poe2_tablet_worker.py": good,
                                    "tools/python/python313.dll": good}
    }))
    (logs / "main.log").write_text(
        "discarded-private-text\nWindows fatal exception: access violation\n"
        "TypeError: 'cell' object is not iterable\nRenderer stopped { exitCode: -1073741819 }\n",
        encoding="utf-8")
    logdir = engine / "output/poe2_price_patch_latest"
    logdir.mkdir(parents=True)
    collector = ROOT / "build/collect-crash-diagnostics.ps1"
    run_windows_powershell(rf"""
$ErrorActionPreference='Stop'
Set-Content -LiteralPath '{ps_path(logdir / "price_patch_build.log")}' -Encoding UTF8 -Value "$env:USERPROFILE\fixture.log"
function Get-CimInstance {{
    param($ClassName, $Property, $OperationTimeoutSec)
    if ($ClassName -eq 'Win32_Processor') {{ return [pscustomobject]@{{ Name='Fixture CPU' }} }}
    return [pscustomobject]@{{ Capacity=1024; Speed=6000; ConfiguredClockSpeed=4800; SerialNumber='discarded-serial' }}
}}
function Get-WinEvent {{
    param($FilterHashtable, $MaxEvents, $ErrorAction)
    if ($FilterHashtable.LogName -eq 'System') {{
        return @([pscustomobject]@{{Id=19;TimeCreated=Get-Date;Message='discarded-system-event'}})
    }}
    $item = [pscustomobject]@{{TimeCreated=Get-Date}}
    $item | Add-Member ScriptMethod ToXml {{
        '<Event><EventData><Data Name="AppName">poe_python.exe</Data><Data Name="ExceptionCode">c0000005</Data><Data Name="ModuleName">python313.dll</Data><Data Name="AppPath">discarded-path</Data></EventData></Event>'
    }}
    return $item
}}
& '{ps_path(collector)}' -EngineRoot '{ps_path(engine)}' -InstallDirectory '{ps_path(install.parent)}' -OutputDirectory '{ps_path(reports)}'
""")
    archive, = reports.glob("poe-price-crash-*.zip")
    with zipfile.ZipFile(archive) as z:
        assert z.testzip() is None
        result = {p: z.read(p).decode("utf-8-sig") for p in z.namelist()}
    assert "discarded-" not in "".join(result.values())
    assert "%USERPROFILE%" in result["poe2-build.log"]
    assert not json.loads(result["collection-status.json"])["issues"]
    runtime = json.loads(result["runtime.json"])
    files = {entry["file"]: entry for entry in runtime["files"]}
    assert runtime["engine_matches_bundle"]
    assert files[r"tools\poe2_name_price_patch.py"]["matches_bundle"] is False
    assert files[r"tools\poe2_tablet_worker.py"]["matches_bundle"] is True
    assert files[r"tools\python\python313.dll"]["matches_bundle"] is False
    assert json.loads(result["hardware.json"])["cpu_models"] == ["Fixture CPU"]
    assert json.loads(result["whea-summary.json"])[0]["event_id"] == 19
    assert json.loads(result["application-errors.json"])[0]["fields"]["ModuleName"] == "python313.dll"
    signals = json.loads(result["desktop-signals.json"])
    assert signals["invalid_runtime_object"] == signals["renderer_crash"] == signals["access_violation"] == 1
