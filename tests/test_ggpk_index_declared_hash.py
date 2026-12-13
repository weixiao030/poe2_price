"""Game-free integration tests for POE2 GGPK index declaration preservation."""
import hashlib
import json
import os
import shutil
import struct
import subprocess
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

import pytest

from tests.test_bundle_path_table_compatibility import (
    EMPTY_INDEX, LIBRARIES, ROOT, ROOT_HASH, bundle_tools,
)

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows Oodle runtime")
RESOURCE = "metadata/items/toweraugments/poe2price/ritual.it"
WRITER = ROOT / "物价补丁/tools/BundleExtractor/BundleExtractor.exe"

HELPER = r'''
using System.Reflection;
using System.Runtime.InteropServices;
using System.Runtime.Intrinsics;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using LibGGPK3;
using F = LibGGPK3.Records.FileRecord;

sealed class FailOnceStream(byte[] bytes, byte[] expected) : MemoryStream
{
    public bool Triggered;
    public FailOnceStream Init() { Write(bytes); Position = 0; return this; }
    public override void Flush()
    {
        if (!Triggered && ToArray().AsSpan().IndexOf(expected) >= 0)
        {
            Triggered = true;
            throw new IOException("injected-flush-after-index-write");
        }
        base.Flush();
    }
}

static class Program
{
    // Read by actual path after every open/relocation, not an absolute offset.
    static F Get(GGPK pack)
    {
        if (!pack.Root.TryFindNode("Bundles2/_.index.bin", out var node) || node is not F f)
            throw new Exception("Missing fixture index");
        return f;
    }
    static Vector256<byte> Vector(string text) => MemoryMarshal.Read<Vector256<byte>>(Convert.FromHexString(text));
    static string Hex(Vector256<byte> hash)
    {
        Span<byte> bytes = stackalloc byte[32]; hash.CopyTo(bytes); return Convert.ToHexString(bytes);
    }
    static void Empty(string path)
    {
        using var output = File.Create(path);
        using var w = new BinaryWriter(output, Encoding.Unicode);
        w.Write(28); w.Write(Encoding.ASCII.GetBytes("GGPK")); w.Write(3);
        w.Write((long)28); w.Write((long)0);
        w.Write(50); w.Write(Encoding.ASCII.GetBytes("PDIR"));
        w.Write(1); w.Write(0); w.Write(new byte[32]); w.Write((ushort)0);
    }
    static int Main(string[] args)
    {
        try
        {
            if (args[0] == "create")
            {
                Empty(args[1]);
                using var pack = new GGPK(args[1]);
                foreach (var source in Directory.GetFiles(args[2], "*", SearchOption.AllDirectories))
                {
                    var relative = Path.GetRelativePath(args[2], source).Replace('\\', '/');
                    pack.Root.FindOrAddFile(relative, out var file);
                    file.Write(File.ReadAllBytes(source));
                }
                pack.Flush();
            }
            else if (args[0] == "inspect")
            {
                using var stream = File.OpenRead(args[1]);
                using var pack = new GGPK(stream, true);
                var index = Get(pack);
                Console.WriteLine(JsonSerializer.Serialize(new { offset = index.Offset,
                    declared = Hex(index.Hash), actual = Convert.ToHexString(SHA256.HashData(index.Read())),
                    payload = Convert.ToBase64String(index.Read()), root = Hex(pack.Root.Hash), root_offset = pack.Root.Offset,
                    bundles = LibGGPK3.Records.TreeNode.RecurseFiles(pack.Root).Select(x => x.Item2).ToArray() }));
            }
            else if (args[0] == "set-hash")
            {
                using var pack = new GGPK(args[1]);
                var index = Get(pack); index.Write(index.Read(), Vector(args[2])); pack.Flush();
            }
            else if (args[0] == "commit-probe")
            {
                byte[] original = File.ReadAllBytes(args[1]);
                byte[] after = Enumerable.Repeat((byte)0x71, 4096).ToArray();
                using MemoryStream backing = args[2].StartsWith("success-") ? new MemoryStream() :
                    new FailOnceStream(original, after).Init();
                if (args[2].StartsWith("success-")) { backing.Write(original); backing.Position = 0; }
                byte[] before; Vector256<byte> expected;
                using (var pack = new GGPK(backing, true))
                { var index = Get(pack); before = index.Read(); expected = index.Hash; }
                if (args[2] == "stale-metadata") expected = Vector(new string('A', 64));
                if (args[2] == "stale-content") before = new byte[] { 42 };
                string? failure = null;
                try
                {
                    typeof(ResourcePatch).GetMethod("CommitGgpk", BindingFlags.Static | BindingFlags.NonPublic)!
                        .Invoke(null, new object[] { backing, before, after, new byte[] { 1, 2, 3 },
                            "LibGGPK3/fault.bundle.bin", expected, args[2] != "success-recompute" });
                }
                catch (TargetInvocationException e) { failure = e.InnerException!.Message; }
                File.WriteAllBytes(args[3], backing.ToArray());
                Console.WriteLine(JsonSerializer.Serialize(new { failure,
                    triggered = backing is FailOnceStream fault && fault.Triggered }));
                if (failure == null && !args[2].StartsWith("success-"))
                    throw new Exception("Failure injection did not fail");
            }
            else throw new Exception("Unknown fixture command");
            return 0;
        }
        catch (Exception e) { Console.Error.WriteLine(e); return 1; }
    }
}
'''


@pytest.fixture(scope="module")
def ggpk_helper(tmp_path_factory):
    dotnet = shutil.which("dotnet")
    if dotnet is None:
        pytest.skip(".NET SDK required")
    folder = tmp_path_factory.mktemp("ggpk-declared-hash-helper")
    references = "".join(
        f'<Reference Include="{name}"><HintPath>{escape(str(LIBRARIES / (name + ".dll")))}</HintPath>'
        '<Private>true</Private></Reference>'
        for name in ("LibBundle3", "LibBundledGGPK3", "LibGGPK3", "SystemExtensions")
    )
    # Link the production transaction, so rollback/fault tests execute its code.
    production = escape(str(ROOT / "build/BundleExtractor/ResourcePatch.cs"), {'"': '&quot;'})
    project = folder / "GgpkFixture.csproj"
    project.write_text(
        '<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><OutputType>Exe</OutputType>'
        '<TargetFramework>net8.0</TargetFramework><ImplicitUsings>enable</ImplicitUsings>'
        '<Nullable>enable</Nullable></PropertyGroup><ItemGroup>' + references
        + f'<Compile Include="{production}" Link="ResourcePatch.cs" /></ItemGroup></Project>',
        encoding="utf-8",
    )
    (folder / "Program.cs").write_text(HELPER, encoding="utf-8")
    output = folder / "compiled"
    built = subprocess.run([dotnet, "build", str(project), "-c", "Release", "-o", str(output), "-v", "quiet"],
                           capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert built.returncode == 0, built.stdout + built.stderr
    for name in ("oo2core.dll", "vcruntime140.dll"):
        shutil.copyfile(LIBRARIES / name, output / name)

    def run(*args):
        result = subprocess.run([dotnet, str(output / "GgpkFixture.dll"), *map(str, args)],
                                capture_output=True, text=True, encoding="utf-8", timeout=60)
        assert result.returncode == 0, result.stdout + result.stderr
        return json.loads(result.stdout) if result.stdout.strip() else None
    return run


def make_ggpk(folder, helper, *, index_bytes=None, loose_files=None):
    sources = folder / "sources/Bundles2"
    sources.mkdir(parents=True)
    (sources / "_.index.bin").write_bytes(index_bytes or EMPTY_INDEX.read_bytes())
    for relative, data in (loose_files or {}).items():
        path = sources / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    target = folder / "客户端/Content.ggpk"
    target.parent.mkdir()
    helper("create", target, sources.parent)
    return target


def patch_zip(folder, resources):
    patch = folder / "patch.zip"
    with zipfile.ZipFile(patch, "w") as archive:
        for path, payload in resources.items():
            archive.writestr(path, payload)
    return patch


def apply(target, patch, mode="--patch-ggpk", writer=None):
    return subprocess.run([str(writer or WRITER), mode, str(target), str(patch)],
                          capture_output=True, text=True, encoding="utf-8", timeout=90)


def test_initial_patch_relocation_repeat_and_restore_keep_declaration(ggpk_helper, tmp_path):
    target = make_ggpk(tmp_path, ggpk_helper)
    root_offset = ggpk_helper("inspect", target)["root_offset"]
    # A nonzero parent declaration must be invalidated, not blindly retained.
    with target.open("r+b") as stream:
        stream.seek(root_offset + 16)
        stream.write(bytes.fromhex("56" * 32))
    before = ggpk_helper("inspect", target)
    assert before["actual"] == before["declared"]
    assert before["root"] == "56" * 32
    payload = b"synthetic ritual item\n" * 30
    patch = patch_zip(tmp_path, {RESOURCE: payload})
    result = apply(target, patch)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "actual patched content verified" in result.stdout
    after = ggpk_helper("inspect", target)  # Reopen to validate on-disk metadata.
    assert after["declared"] == before["declared"]
    assert after["actual"] != before["actual"]
    assert after["offset"] != before["offset"]  # FILE relocation must be handled.
    assert after["root"] == "00" * 32  # Do not restore a stale whole-tree hash.
    transaction = target.parent / ".poe2-price-patch/resource-transaction"
    manifest = json.loads((transaction / "manifest.json").read_text(encoding="utf-8"))
    state = manifest["ggpk_index_hash"]
    assert state["policy"] == "preserve-existing-declaration"
    assert state["before_declared_sha256"] == state["after_declared_sha256"] == before["declared"]
    assert state["patched_content_sha256"] == after["actual"]
    # Model the observed updater's comparison, NOT a real network/startup test.
    assert bytes.fromhex(after["declared"]) == bytes.fromhex(before["actual"])
    assert bytes.fromhex(after["declared"]) != hashlib.sha256(b"new official index").digest()
    extracted = tmp_path / "readback.it"
    readback = subprocess.run([str(WRITER), "--extract-ggpk", str(target), RESOURCE, str(extracted)],
                              capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert readback.returncode == 0, readback.stdout + readback.stderr
    assert extracted.read_bytes() == payload
    exact_before_repeat = target.read_bytes()
    repeated = apply(target, patch)
    assert repeated.returncode == 0, repeated.stdout + repeated.stderr
    assert "resources already current; no write" in repeated.stdout
    assert target.read_bytes() == exact_before_repeat
    # Updating the same resource AND a logical clean restore retain the baseline.
    patch = patch_zip(tmp_path, {RESOURCE: b"second revision\n"})
    assert apply(target, patch).returncode == 0
    assert ggpk_helper("inspect", target)["declared"] == before["declared"]
    patch = patch_zip(tmp_path, {RESOURCE: payload})
    assert apply(target, patch).returncode == 0
    restored = ggpk_helper("inspect", target)
    assert restored["declared"] == before["declared"]
    assert restored["actual"] != restored["declared"]  # Logical, not exact physical restore.


def test_existing_non_content_declaration_is_retained_not_rehashed(ggpk_helper, tmp_path):
    target = make_ggpk(tmp_path, ggpk_helper)
    retained = "12" * 32
    ggpk_helper("set-hash", target, retained)
    result = apply(target, patch_zip(tmp_path, {RESOURCE: b"next update"}))
    assert result.returncode == 0, result.stdout + result.stderr
    after = ggpk_helper("inspect", target)
    assert after["declared"].lower() == retained
    assert after["declared"] != after["actual"]


@pytest.mark.parametrize("policy", ["preserve", "recompute"])
def test_commit_core_preserve_or_recompute_on_memory_copy(ggpk_helper, tmp_path, policy):
    target = make_ggpk(tmp_path, ggpk_helper)
    root_offset = ggpk_helper("inspect", target)["root_offset"]
    with target.open("r+b") as stream:
        stream.seek(root_offset + 16)
        stream.write(bytes.fromhex("78" * 32))
    original = target.read_bytes()
    before = ggpk_helper("inspect", target)
    output = tmp_path / "committed.ggpk"
    probe = ggpk_helper("commit-probe", target, "success-" + policy, output)
    assert probe["failure"] is None and not probe["triggered"]
    after = ggpk_helper("inspect", output)
    assert after["offset"] != before["offset"]
    assert after["actual"] == hashlib.sha256(b"q" * 4096).hexdigest().upper()
    expected = before["declared"] if policy == "preserve" else after["actual"]
    assert after["declared"] == expected
    assert after["root"] == "00" * 32
    assert target.read_bytes() == original


@pytest.mark.parametrize("condition", ["flush-failure", "stale-metadata", "stale-content"])
def test_transaction_failure_restores_content_and_original_declaration(ggpk_helper, tmp_path, condition):
    target = make_ggpk(tmp_path, ggpk_helper)
    ggpk_helper("set-hash", target, "34" * 32)
    before_bytes = target.read_bytes()
    before = ggpk_helper("inspect", target)
    output = tmp_path / "failed.ggpk"
    probe = ggpk_helper("commit-probe", target, condition, output)
    if condition == "flush-failure":
        assert probe["triggered"] and "injected-flush" in probe["failure"]
    else:
        assert not probe["triggered"]
        assert "changed after staging" in probe["failure"]
        assert output.read_bytes() == before_bytes
    recovered = ggpk_helper("inspect", output)
    assert recovered["actual"] == before["actual"]
    assert recovered["declared"] == before["declared"] != recovered["actual"]
    assert target.read_bytes() == before_bytes  # Fault injection used a memory copy only.


def test_poe1_ggpk_still_recomputes_index_hash(bundle_tools, ggpk_helper, tmp_path):
    paths = ("data/baseitemtypes.datc64", "data/words.datc64")
    hashes = json.loads(bundle_tools.run("hash", EMPTY_INDEX, *paths).stdout)
    content = b"first-table" + b"second-table"
    name = b"LibGGPK3/fixture"
    raw = struct.pack("<ii", 1, len(name)) + name + struct.pack("<ii", len(content), 2)
    raw += struct.pack("<Qiii", hashes[paths[0]], 0, 0, len(b"first-table"))
    raw += struct.pack("<Qiii", hashes[paths[1]], 0, len(b"first-table"), len(b"second-table"))
    # Hash-mode marker and empty path pool; only exact hash lookups are needed.
    raw += struct.pack("<iQiii", 1, ROOT_HASH, 0, 0, 0)
    empty_raw = bundle_tools.unpack(EMPTY_INDEX.read_bytes(), tmp_path)
    raw += empty_raw[32:]
    index_bytes = bundle_tools.pack(raw, tmp_path)
    packed = bundle_tools.pack(content, tmp_path)
    target = make_ggpk(tmp_path, ggpk_helper, index_bytes=index_bytes,
                       loose_files={"LibGGPK3/fixture.bundle.bin": packed})
    before = ggpk_helper("inspect", target)
    patch = patch_zip(tmp_path, {paths[0]: b"changed-first", paths[1]: b"changed-second"})
    result = apply(target, patch, mode="--patch-poe1-ggpk")
    assert result.returncode == 0, result.stdout + result.stderr
    after = ggpk_helper("inspect", target)
    assert after["declared"] == after["actual"] != before["declared"]
    assert "INDEX HASH: retained" not in result.stdout


def test_rejected_resource_has_no_side_effects(ggpk_helper, tmp_path):
    target = make_ggpk(tmp_path, ggpk_helper)
    before = target.read_bytes()
    result = apply(target, patch_zip(tmp_path, {"../unexpected.datc64": b"never write"}))
    assert result.returncode != 0
    assert target.read_bytes() == before


def test_production_write_rejects_live_dedicated_game_without_touching_fixture(ggpk_helper, tmp_path):
    if not WRITER.is_file():
        pytest.skip("Published tools required")
    check = subprocess.run(
        ["powershell.exe", "-NoProfile", "-Command",
         "@(Get-Process -Name PathOfExile,PathOfExile_x64,PathOfExileSteam,PathOfExile_x64Steam "
         "-ErrorAction SilentlyContinue | Where-Object { -not $_.HasExited }).Count"],
        capture_output=True, text=True, timeout=20,
    )
    if check.returncode != 0 or check.stdout.strip() == "0":
        pytest.skip("No live dedicated game process; covered by process-guard fixture suite")
    target = make_ggpk(tmp_path, ggpk_helper)
    original = target.read_bytes()
    result = apply(target, patch_zip(tmp_path, {RESOURCE: b"must remain uninstalled"}))
    assert result.returncode == 1
    assert "Close game and launcher before writing: PathOfExile" in result.stderr
    assert target.read_bytes() == original
