using System.Diagnostics;
using System.IO.Compression;
using System.Security.Cryptography;
using System.Runtime.Intrinsics;
using System.Text;
using System.Text.Json;
using LibBundle3;
using LibBundledGGPK3;
using LibGGPK3;
using BIndex = LibBundle3.Index;
using GFile = LibGGPK3.Records.FileRecord;

// New paths require file records AND directory paths. Index.Replace only replaces
// existing records. Stage a separate bundle and index; only retire verified
// project bundles after the replacement index and all its resources read back.
static class ResourcePatch
{
    sealed class FreshBundle(Stream stream) : Bundle(stream, (LibBundle3.Records.BundleRecord?)null);
    sealed record Payload(string Path, byte[] Bytes, bool Exists, int Offset);
    const string IndexPath = "Bundles2/_.index.bin";
    const string BalancePrefix = "Content/data/balance/poe2price-";
    const string LoosePrefix = "LibGGPK3/poe2price-";
    const string BundleSuffix = ".bundle.bin";
    static readonly string[] TabletTypes = ["breach", "expedition", "delirium", "ritual", "irradiated", "overseer", "abyss", "temple"];
    static string Hash(byte[] bytes) => Convert.ToHexString(SHA256.HashData(bytes));
    static string DeclaredHash(Vector256<byte> hash)
    {
        Span<byte> bytes = stackalloc byte[32];
        hash.CopyTo(bytes);
        return Convert.ToHexString(bytes);
    }
    static void Check(bool condition, string message) { if (!condition) throw new InvalidDataException(message); }
    internal static bool TryFindNodeResilient(LibGGPK3.Records.DirectoryRecord root, string path, out LibGGPK3.Records.TreeNode? node)
    {
        node = null;
        string normalized = path.Replace('\\', '/').Trim('/');
        if (string.IsNullOrEmpty(normalized))
        {
            node = root;
            return true;
        }
        if (root.TryFindNode(normalized, out node) && node != null)
            return true;

        // Third-party GGPK patchers may append directory entries without sorting by
        // NameHash or hash directory/file names differently (e.g. mixed-case or UTF-32).
        // Fall back to a case-insensitive linear child scan only after binary search misses.
        var current = root;
        string[] segments = normalized.Split('/', StringSplitOptions.RemoveEmptyEntries);
        for (int s = 0; s < segments.Length; s++)
        {
            string segment = segments[s];
            LibGGPK3.Records.TreeNode? next = current[segment];
            if (next == null)
            {
                for (int i = 0; i < current.Count; i++)
                {
                    var candidate = current[i];
                    if (candidate.Name.Equals(segment, StringComparison.OrdinalIgnoreCase))
                    {
                        next = candidate;
                        break;
                    }
                }
            }
            if (next == null)
            {
                node = null;
                return false;
            }
            if (s == segments.Length - 1)
            {
                node = next;
                return true;
            }
            if (next is not LibGGPK3.Records.DirectoryRecord nextDir)
            {
                node = null;
                return false;
            }
            current = nextDir;
        }
        node = null;
        return false;
    }

    static bool TryResolveSafeDiskBundle(string? gameDirectory, string normalizedBundlePath, out string fullPath)
    {
        fullPath = "";
        if (string.IsNullOrWhiteSpace(gameDirectory))
            return false;
        string rel = normalizedBundlePath.Replace('\\', '/').TrimStart('/');
        if (rel.StartsWith("Bundles2/", StringComparison.OrdinalIgnoreCase))
            rel = rel["Bundles2/".Length..];
        string[] parts = rel.Split('/', StringSplitOptions.RemoveEmptyEntries);
        if (parts.Length == 0 || parts.Any(p => p is "." or ".."))
            return false;
        string bundles2Root = Path.GetFullPath(Path.Combine(gameDirectory, "Bundles2"));
        string prefix = bundles2Root.TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar) + Path.DirectorySeparatorChar;
        string candidate = Path.GetFullPath(Path.Combine(new[] { bundles2Root }.Concat(parts).ToArray()));
        if (!candidate.StartsWith(prefix, StringComparison.OrdinalIgnoreCase))
            return false;
        if (!PlainPath(candidate) || !File.Exists(candidate))
            return false;
        fullPath = candidate;
        return true;
    }

    internal sealed class ResilientGgpkBundleFactory(GGPK ggpk, LibGGPK3.Records.DirectoryRecord bundles2, string? gameDirectory)
        : GGPKBundleFactory(ggpk, bundles2)
    {
        readonly string? gameDirectory = gameDirectory;

        public override Bundle GetBundle(LibBundle3.Records.BundleRecord record)
        {
            string normalized = record.Path.Replace('\\', '/').Trim('/');
            if (TryFindNodeResilient(Bundles2, normalized, out var node) && node is GFile file)
                return new Bundle(new GGFileStream(file), false, record);

            if (normalized.StartsWith("Bundles2/", StringComparison.OrdinalIgnoreCase))
            {
                string stripped = normalized["Bundles2/".Length..];
                if (TryFindNodeResilient(Bundles2, stripped, out var strippedNode) && strippedNode is GFile strippedFile)
                    return new Bundle(new GGFileStream(strippedFile), false, record);
            }
            else if (TryFindNodeResilient(Ggpk.Root, normalized, out var rootNode) && rootNode is GFile rootFile)
            {
                return new Bundle(new GGFileStream(rootFile), false, record);
            }

            if (TryResolveSafeDiskBundle(gameDirectory, normalized, out string diskPath))
            {
                var input = File.OpenRead(diskPath);
                try
                {
                    return new Bundle(input, false, record);
                }
                catch
                {
                    input.Dispose();
                    throw;
                }
            }

            string topSegment = normalized.Split('/', StringSplitOptions.RemoveEmptyEntries).FirstOrDefault() ?? normalized;
            bool hasTopInGgpk = TryFindNodeResilient(Bundles2, topSegment, out _);
            bool hasTopOnDisk = !string.IsNullOrWhiteSpace(gameDirectory) &&
                (Directory.Exists(Path.Combine(gameDirectory, "Bundles2", topSegment)) ||
                 File.Exists(Path.Combine(gameDirectory, "Bundles2", topSegment)));
            throw new FileNotFoundException(
                $"Cannot find bundle: \"Bundles2/{normalized}\" in GGPK or disk (dir '{topSegment}' inGGPK={hasTopInGgpk}, onDisk={hasTopOnDisk})");
        }
    }

    internal sealed class ResilientGgpkSession(GGPK ggpk, BIndex index) : IDisposable
    {
        public GGPK Ggpk { get; } = ggpk;
        public BIndex Index { get; } = index;
        public void Dispose()
        {
            Index.Dispose();
            Ggpk.Dispose();
        }
    }

    internal static ResilientGgpkSession OpenGgpkIndex(Stream stream, string? gameDirectory, bool leaveOpen)
    {
        var ggpk = new GGPK(stream, leaveOpen);
        try
        {
            if (!TryFindNodeResilient(ggpk.Root, "Bundles2", out var bundlesNode) || bundlesNode is not LibGGPK3.Records.DirectoryRecord bundles2)
                throw new DirectoryNotFoundException("Cannot find directory \"Bundles2\" in the ggpk");
            if (!TryFindNodeResilient(bundles2, "_.index.bin", out var indexNode) || indexNode is not GFile indexFile)
                throw new FileNotFoundException("Cannot find file \"Bundles2/_.index.bin\" in the ggpk");
            var factory = new ResilientGgpkBundleFactory(ggpk, bundles2, gameDirectory);
            var index = new BIndex(new GGFileStream(indexFile), false, false, factory);
            return new ResilientGgpkSession(ggpk, index);
        }
        catch
        {
            ggpk.Dispose();
            throw;
        }
    }

    static GFile FileIn(GGPK ggpk, string path)
    {
        Check(TryFindNodeResilient(ggpk.Root, path, out var node) && node is GFile, "Missing GGPK file: " + path);
        return (GFile)node!;
    }
    static byte[] Pack(byte[] raw, Oodle.Compressor compressor = Oodle.Compressor.Invalid)
    {
        using var stream = new MemoryStream();
        using var bundle = new FreshBundle(stream);
        bundle.Save(raw, compressor);
        byte[] result = stream.ToArray();
        Check(Unpack(result).AsSpan().SequenceEqual(raw), "Bundle compression check failed");
        return result;
    }
    static byte[] Unpack(byte[] bytes) { using var b = new Bundle(new MemoryStream(bytes)); return b.ReadWithoutCache(); }
    // Some third-party indexes deliberately leave most path chunks unreadable.
    // File lookup uses hashes and does not need those chunks. Preserve them and
    // read only our own directories when adding another tablet resource.
    sealed class PackedPaths
    {
        readonly byte[] bytes;
        readonly int dataStart;
        readonly int dataEnd;
        readonly int[] sizes;
        public int Length { get; }
        public int ChunkSize { get; }
        public int AlignedLength => checked(sizes.Length * ChunkSize);
        public PackedPaths(byte[] bytes)
        {
            this.bytes = bytes;
            Check(bytes.Length >= 60, "Truncated path bundle header");
            Length = BitConverter.ToInt32(bytes, 0);
            int compressed = BitConverter.ToInt32(bytes, 4);
            int count = BitConverter.ToInt32(bytes, 36);
            ChunkSize = BitConverter.ToInt32(bytes, 40);
            Check(Length >= 0 && compressed >= 0 && count >= 0 && ChunkSize > 0, "Invalid path bundle header");
            Check(BitConverter.ToInt64(bytes, 20) == Length && BitConverter.ToInt64(bytes, 28) == compressed,
                "Inconsistent path bundle sizes");
            dataStart = checked(60 + count * 4);
            Check(BitConverter.ToInt32(bytes, 8) == dataStart - 12 && dataStart <= bytes.Length,
                "Unsupported path bundle header");
            Check(count == (Length + (long)ChunkSize - 1) / ChunkSize, "Invalid path chunk count");
            sizes = new int[count];
            long total = 0;
            for (int i = 0; i < count; i++)
            {
                sizes[i] = BitConverter.ToInt32(bytes, 60 + i * 4);
                Check(sizes[i] > 0, "Invalid compressed path chunk size");
                total += sizes[i];
            }
            Check(total == compressed && dataStart + total <= bytes.Length, "Truncated path bundle");
            dataEnd = checked(dataStart + compressed);
        }
        public byte[] Read(int offset, int length)
        {
            Check(offset >= 0 && length >= 0 && offset + (long)length <= Length, "Path directory out of bounds");
            if (length == 0) return [];
            using var bundle = new Bundle(new MemoryStream(bytes));
            return bundle.ReadWithoutCache(offset, length).ToArray();
        }
        public byte[] Append(byte[] addition)
        {
            Check(addition.Length > 0, "Empty path addition");
            var compressor = (Oodle.Compressor)BitConverter.ToInt32(bytes, 12);
            var appended = new PackedPaths(Pack(addition, compressor));
            Check(appended.ChunkSize == ChunkSize, "Unsupported path chunk size for append");
            Check(bytes.AsSpan(12, 8).SequenceEqual(appended.bytes.AsSpan(12, 8)), "Unsupported path bundle compressor for append");
            byte[]? paddedTail = null;
            if (sizes.Length > 0 && Length % ChunkSize != 0)
            {
                byte[]? tail;
                try { tail = Read((sizes.Length - 1) * ChunkSize, Length % ChunkSize); }
                catch (Exception ex) when (ex.Message.StartsWith("Failed to decompress chunk with index:", StringComparison.Ordinal) ||
                    ex.Message.StartsWith("Failed to decompress last chunk with index:", StringComparison.Ordinal))
                {
                    // The original last chunk was already unreadable. Its bytes
                    // and every original directory range remain unchanged. Only
                    // the unused logical tail is extended to the next boundary.
                    tail = null;
                }
                if (tail != null)
                {
                    Array.Resize(ref tail, ChunkSize);
                    var padded = new PackedPaths(Pack(tail, compressor));
                    Check(padded.ChunkSize == ChunkSize && padded.sizes.Length == 1, "Unexpected padded path chunk");
                    paddedTail = padded.bytes[padded.dataStart..padded.dataEnd];
                }
            }
            int keptLength = dataEnd - dataStart - (paddedTail == null ? 0 : sizes[^1]);
            int compressedLength = checked(keptLength + (paddedTail?.Length ?? 0) + appended.dataEnd - appended.dataStart);
            int count = checked(sizes.Length + appended.sizes.Length);
            int length = checked(AlignedLength + addition.Length);
            using var result = new MemoryStream();
            using var writer = new BinaryWriter(result, Encoding.UTF8, true);
            byte[] header = bytes[..60];
            BitConverter.GetBytes(length).CopyTo(header, 0);
            BitConverter.GetBytes(compressedLength).CopyTo(header, 4);
            BitConverter.GetBytes(checked(48 + count * 4)).CopyTo(header, 8);
            BitConverter.GetBytes((long)length).CopyTo(header, 20);
            BitConverter.GetBytes((long)compressedLength).CopyTo(header, 28);
            BitConverter.GetBytes(count).CopyTo(header, 36);
            writer.Write(header);
            for (int i = 0; i < sizes.Length; i++) writer.Write(i == sizes.Length - 1 && paddedTail != null ? paddedTail.Length : sizes[i]);
            foreach (int size in appended.sizes) writer.Write(size);
            writer.Write(bytes.AsSpan(dataStart, keptLength));
            if (paddedTail != null) writer.Write(paddedTail);
            writer.Write(appended.bytes.AsSpan(appended.dataStart, appended.dataEnd - appended.dataStart));
            writer.Write(bytes.AsSpan(dataEnd)); // Preserve third-party trailing data too.
            byte[] output = result.ToArray();
            Check(new PackedPaths(output).Read(AlignedLength, addition.Length).AsSpan().SequenceEqual(addition),
                "Appended paths failed read-back");
            return output;
        }
    }
    static void VerifyOwnDirectory(byte[] bytes, string directory, BIndex index)
    {
        using var stream = new MemoryStream(bytes);
        using var reader = new BinaryReader(stream, Encoding.UTF8);
        var seen = new HashSet<ulong>();
        while (stream.Position < stream.Length)
        {
            Check(stream.Length - stream.Position >= 5 && reader.ReadInt32() == 1, "Unsupported tablet directory encoding");
            int start = checked((int)stream.Position);
            int end = Array.IndexOf(bytes, (byte)0, start);
            Check(end >= start, "Unterminated tablet path");
            string path = new UTF8Encoding(false, true).GetString(bytes, start, end - start);
            Check(path.StartsWith(directory + "/", StringComparison.Ordinal) && NewPathAllowed(path), "Unexpected existing tablet path");
            Check(seen.Add(index.NameHash(path)) && index.TryGetFile(path, out _), "Invalid existing tablet directory entry");
            stream.Position = end + 1;
        }
    }
    static void Write(string path, byte[] bytes, bool overwrite = true)
    {
        Check(PlainPath(path), "Unexpected link in resource transaction");
        Directory.CreateDirectory(Path.GetDirectoryName(path)!);
        string temp = path + "." + Guid.NewGuid().ToString("N") + ".tmp";
        try
        {
            using (var stream = new FileStream(temp, FileMode.CreateNew, FileAccess.Write, FileShare.None))
            {
                stream.Write(bytes);
                stream.Flush(true);
            }
            File.Move(temp, path, overwrite);
        }
        finally { if (File.Exists(temp)) File.Delete(temp); }
    }
    static bool NewPathAllowed(string path)
    {
        return TabletTypes.Any(t => path == $"metadata/items/toweraugments/poe2price/{t}.it" ||
            path == $"data/statdescriptions/poe2price/{t}_tablet_stat_descriptions.csd");
    }

    // Do not enumerate/parse opaque third-party path tables. Only these known
    // resources can be carried forward from an older price bundle.
    static IEnumerable<string> ManagedPaths()
    {
        foreach (var lang in new[] { "", "traditional chinese/", "simplified chinese/", "japanese/", "korean/",
            "russian/", "french/", "german/", "spanish/", "portuguese/", "thai/" })
            foreach (var table in new[] { "baseitemtypes", "words", "endgamemaps" })
                yield return $"data/balance/{lang}{table}.datc64";
        foreach (var type in TabletTypes)
        {
            yield return $"metadata/items/toweraugments/poe2price/{type}.it";
            yield return $"data/statdescriptions/poe2price/{type}_tablet_stat_descriptions.csd";
        }
    }
    static bool IsPoe1Table(string path)
    {
        string[] parts = path.Split('/');
        return parts[0] == "data" && parts[^1] is ("baseitemtypes.datc64" or "words.datc64") &&
            (parts.Length == 2 || parts.Length == 3 && parts[1] is ("traditional chinese" or "simplified chinese" or
                "japanese" or "korean" or "russian" or "french" or "german" or "spanish" or "portuguese" or "thai"));
    }
    static Dictionary<string, byte[]> ReadZip(string path, bool poe1)
    {
        var files = new Dictionary<string, byte[]>(StringComparer.Ordinal);
        using var zip = ZipFile.OpenRead(path);
        foreach (var entry in zip.Entries)
        {
            var name = entry.FullName.Replace('\\', '/').ToLowerInvariant();
            if (entry.FullName.EndsWith('/')) continue;
            if (!poe1 && name is ("poe2-restore-manifest.json" or "manifest.json")) continue;
            Check(!name.StartsWith('/') && !name.Split('/').Any(s => s is ".." or "." or ""), "Invalid resource path");
            if (poe1)
                Check(IsPoe1Table(name), "Unexpected POE1 table: " + name);
            else
                Check(name.StartsWith("data/balance/") && name.EndsWith(".datc64") || NewPathAllowed(name), "Unexpected patch resource: " + name);
            Check(entry.Length > 0 && entry.Length < 64 * 1024 * 1024, "Invalid resource size: " + name);
            using var source = entry.Open(); using var data = new MemoryStream(); source.CopyTo(data);
            Check(files.TryAdd(name, data.ToArray()), "Duplicate patch entry: " + name);
        }
        if (poe1)
            Check(files.Count == 2 && files.Keys.Select(name => name[..name.LastIndexOf('/')]).Distinct().Count() == 1,
                "Expected BaseItemTypes and Words in the same POE1 language");
        Check(files.Count > 0, "No patch resources");
        return files;
    }
    static void Verify(BIndex index, Dictionary<string, byte[]> files)
    {
        foreach (var (path, bytes) in files)
        {
            Check(index.TryGetFile(path, out var record), "Missing indexed resource: " + path);
            Check(record!.Read().Span.SequenceEqual(bytes), "Read-back mismatch: " + path);
        }
    }
    static byte[] MakeIndex(byte[] original, BIndex index, List<Payload> files, string stem, int length,
        HashSet<int> retired)
    {
        byte[] raw = Unpack(original);
        using var source = new MemoryStream(raw); using var reader = new BinaryReader(source);
        int bundleCount = reader.ReadInt32();
        Check(bundleCount == index.Bundles.Length, "Unexpected bundle count");
        var remap = new int[bundleCount];
        int newBundle = 0;
        using var output = new MemoryStream(); using var w = new BinaryWriter(output, Encoding.UTF8, true);
        w.Write(checked(bundleCount - retired.Count + 1));
        for (int i = 0; i < bundleCount; i++)
        {
            int start = checked((int)source.Position);
            int len = reader.ReadInt32();
            Check(len >= 0 && source.Position + len + 4 <= source.Length, "Invalid bundle entry");
            source.Position += len + 4L;
            remap[i] = retired.Contains(i) ? -1 : newBundle++;
            if (remap[i] >= 0) w.Write(raw.AsSpan(start, len + 8));
        }
        byte[] bundleName = Encoding.UTF8.GetBytes(stem); w.Write(bundleName.Length); w.Write(bundleName); w.Write(length);
        int fileCount = reader.ReadInt32(); int fileStart = checked((int)source.Position);
        source.Position += checked(fileCount * 20L);
        int dirCount = reader.ReadInt32(); int dirStart = checked((int)source.Position);
        source.Position += checked(dirCount * 20L); int dirsEnd = checked((int)source.Position);
        byte[] originalPaths = raw[dirsEnd..];
        PackedPaths? originalPathBundle = files.Any(f => !f.Exists) ? new PackedPaths(originalPaths) : null;
        using var paths = new MemoryStream();
        using var pw = new BinaryWriter(paths, Encoding.UTF8, true);
        var directories = new List<(ulong Hash, int Offset, int Size)>();
        var replacedDirectories = new Dictionary<int, (int Offset, int Size)>();
        foreach (var group in files.Where(f => !f.Exists).GroupBy(f => f.Path[..f.Path.LastIndexOf('/')]))
        {
            int begin = checked(originalPathBundle!.AlignedLength + (int)paths.Position);
            ulong directoryHash = index.NameHash(group.Key);
            int existing = -1;
            for (int i = 0; i < dirCount; i++)
            {
                int at = dirStart + i * 20;
                if (BitConverter.ToUInt64(raw, at) != directoryHash) continue;
                Check(existing == -1, "Ambiguous existing tablet directory");
                existing = i;
                int offset = BitConverter.ToInt32(raw, at + 8);
                int size = BitConverter.ToInt32(raw, at + 12);
                Check(size == BitConverter.ToInt32(raw, at + 16), "Tablet directory has unexpected nested paths");
                byte[] previous = originalPathBundle.Read(offset, size);
                VerifyOwnDirectory(previous, group.Key, index);
                paths.Write(previous);
            }
            foreach (var file in group) { pw.Write(1); pw.Write(Encoding.UTF8.GetBytes(file.Path)); pw.Write((byte)0); }
            int combinedSize = checked(originalPathBundle.AlignedLength + (int)paths.Position - begin);
            if (existing >= 0) replacedDirectories.Add(existing, (begin, combinedSize));
            else directories.Add((directoryHash, begin, combinedSize));
        }
        var byHash = files.ToDictionary(f => index.NameHash(f.Path));
        w.Write(fileCount + files.Count(f => !f.Exists));
        for (int i = 0; i < fileCount; i++)
        {
            int at = fileStart + i * 20; ulong hash = BitConverter.ToUInt64(raw, at);
            if (byHash.TryGetValue(hash, out var file))
            {
                Check(file.Exists, "New path hash collision");
                w.Write(hash); w.Write(newBundle); w.Write(file.Offset); w.Write(file.Bytes.Length);
            }
            else
            {
                int mapped = remap[BitConverter.ToInt32(raw, at + 8)];
                Check(mapped >= 0, "Refusing to retire a referenced bundle");
                w.Write(hash); w.Write(mapped); w.Write(raw.AsSpan(at + 12, 8));
            }
        }
        foreach (var file in files.Where(f => !f.Exists))
        { w.Write(index.NameHash(file.Path)); w.Write(newBundle); w.Write(file.Offset); w.Write(file.Bytes.Length); }
        w.Write(dirCount + directories.Count);
        for (int i = 0; i < dirCount; i++)
        {
            int at = dirStart + i * 20;
            if (replacedDirectories.TryGetValue(i, out var replacement))
            {
                w.Write(BitConverter.ToUInt64(raw, at));
                w.Write(replacement.Offset); w.Write(replacement.Size); w.Write(replacement.Size);
            }
            else w.Write(raw.AsSpan(at, 20));
        }
        foreach (var d in directories) { w.Write(d.Hash); w.Write(d.Offset); w.Write(d.Size); w.Write(d.Size); }
        byte[] pathBundle = originalPathBundle == null ? originalPaths : originalPathBundle.Append(paths.ToArray());
        if (originalPathBundle != null)
        {
            var updatedPaths = new PackedPaths(pathBundle);
            foreach (var d in directories)
                Check(updatedPaths.Read(d.Offset, d.Size).AsSpan().SequenceEqual(paths.GetBuffer().AsSpan(d.Offset - originalPathBundle.AlignedLength, d.Size)), "New directory changed");
            foreach (var d in replacedDirectories.Values)
                Check(updatedPaths.Read(d.Offset, d.Size).AsSpan().SequenceEqual(paths.GetBuffer().AsSpan(d.Offset - originalPathBundle.AlignedLength, d.Size)), "Updated directory changed");
        }
        w.Write(pathBundle);
        return Pack(output.ToArray());
    }
    // Project ownership never follows from a filename alone. Legacy versions
    // left each packed copy in the target-specific transaction directory.
    static bool ProjectName(string name, bool ggpk)
    {
        string prefix = ggpk && name.StartsWith(BalancePrefix, StringComparison.Ordinal) ? BalancePrefix : LoosePrefix;
        return name.StartsWith(prefix, StringComparison.Ordinal) && name.EndsWith(BundleSuffix, StringComparison.Ordinal)
            && name.Length == prefix.Length + 32 + BundleSuffix.Length
            && Guid.TryParseExact(name.AsSpan(prefix.Length, 32), "N", out _);
    }

    static bool PlainPath(string path)
    {
        for (string? p = path; p != null; p = Path.GetDirectoryName(p))
        {
            try { if ((File.GetAttributes(p) & FileAttributes.ReparsePoint) != 0) return false; }
            catch (FileNotFoundException) { }
            catch (DirectoryNotFoundException) { }
        }
        return true;
    }
    static string DiskHash(string path)
    {
        using var stream = File.OpenRead(path);
        return Convert.ToHexString(SHA256.HashData(stream));
    }
    static GFile? ProjectFile(GGPK archive, string name)
    {
        var path = "Bundles2/" + name;
        if (!TryFindNodeResilient(archive.Root, path, out var node)) return null;
        Check(node is GFile && node.GetPath().Replace('\\', '/').TrimStart('/').Equals(path, StringComparison.OrdinalIgnoreCase), "Unexpected GGPK bundle path");
        return (GFile)node!;
    }
    static Dictionary<string, string> OwnedBundles(string transaction, string target, GGPK? archive,
        BIndex? current = null, string? currentHash = null)
    {
        var owned = new Dictionary<string, string>(StringComparer.Ordinal);
        var manifest = Path.Combine(transaction, "manifest.json");
        var stage = Path.Combine(transaction, "staged");
        try
        {
            if (!File.Exists(manifest) || !PlainPath(manifest)) return owned;
            using var document = JsonDocument.Parse(File.ReadAllBytes(manifest));
            var root = document.RootElement;
            if (!root.TryGetProperty("target", out var path) ||
                !target.Equals(path.GetString(), StringComparison.OrdinalIgnoreCase) ||
                !root.TryGetProperty("bundle", out var last) || !ProjectName(last.GetString() ?? "", archive != null))
                return owned;

            var candidates = new Dictionary<string, string?>();
            if (root.TryGetProperty("owned_bundles", out var ledger))
            {
                foreach (var item in ledger.EnumerateObject())
                    if (ProjectName(item.Name, archive != null) && item.Value.GetString() is string digest)
                        candidates[item.Name] = digest;
            }
            else
            {
                // One-time migration. Never scan the live game directory by prefix.
                string previous = Path.Combine(transaction, "after.index.bin");
                if (!root.TryGetProperty("after_sha256", out var after) || !PlainPath(previous) ||
                    !File.Exists(previous) || DiskHash(previous) != after.GetString()) return owned;
                var names = ReadBundleNames(File.ReadAllBytes(previous)).Where(n => ProjectName(n, archive != null)).ToHashSet();
                if (!names.Contains(last.GetString()!)) return owned;
                foreach (var name in names) candidates[name] = null;
            }
            // Another patch may have borrowed a record in a price bundle, even
            // under a familiar DAT path. Only carry our recorded payloads in that case.
            if (current != null && candidates.Count != 0 &&
                (!root.TryGetProperty("after_sha256", out var saved) || saved.GetString() != currentHash))
            {
                var resources = new Dictionary<ulong, string>();
                if (root.TryGetProperty("files", out var entries))
                    foreach (var entry in entries.EnumerateArray())
                        if (entry.TryGetProperty("path", out var key) && key.GetString() is string resource &&
                            entry.TryGetProperty("sha256", out var sha) && sha.GetString() is string digest)
                            resources[current.NameHash(resource)] = digest;

                foreach (var bundle in current.Bundles.Span)
                {
                    if (!candidates.ContainsKey(bundle.Path) || bundle.Files.Count == 0) continue;
                    if (bundle.Path != last.GetString() || bundle.Files.Any(record =>
                        !resources.TryGetValue(record.PathHash, out var hash) || Hash(record.Read().ToArray()) != hash))
                        candidates.Remove(bundle.Path);
                }
            }
            foreach (var (name, digest) in candidates)
            {
                string copy = Path.Combine(stage, name);
                if (!File.Exists(copy) || !PlainPath(copy)) continue;
                var hash = DiskHash(copy);
                if (digest != null && digest != hash) continue;
                if (archive != null)
                {
                    var file = ProjectFile(archive, name);
                    if (file != null && Hash(file.Read()) != hash) continue;
                }
                else
                {
                    var live = Path.Combine(Path.GetDirectoryName(target)!, name);
                    if (!PlainPath(live) || (File.Exists(live) && DiskHash(live) != hash)) continue;
                }
                owned[name] = hash;
            }
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or JsonException or InvalidOperationException or InvalidDataException)
        {
            Console.WriteLine("未能核对旧资源包归属，跳过无法确认的文件：" + ex.Message);
        }
        return owned;
    }

    // A price refresh can be partial. Gather the surviving records of our
    // previous bundles, not all LibGGPK3 records and not an old patch ZIP.
    static HashSet<int> PlanConsolidation(BIndex index, Dictionary<string, string> owned,
        Dictionary<string, byte[]> files, bool changed)
    {
        var retired = new HashSet<int>();
        if (owned.Count == 0) return retired;
        var known = ManagedPaths().ToDictionary(path => index.NameHash(path));
        var carry = new List<string>();
        foreach (var bundle in index.Bundles.Span)
        {
            if (!owned.ContainsKey(bundle.Path)) continue;
            if (bundle.Files.Any(record => !known.ContainsKey(record.PathHash))) continue;
            retired.Add(bundle.BundleIndex);
            foreach (var record in bundle.Files) carry.Add(known[record.PathHash]);
        }
        if (!changed && retired.Count <= 1) return [];
        foreach (var path in carry)
        {
            if (files.ContainsKey(path)) continue;
            Check(index.TryGetFile(path, out var record) && retired.Contains(record.BundleRecord.BundleIndex),
                "Unexpected project bundle reference");
            files.Add(path, record!.Read().ToArray());
        }
        return retired;
    }

    // The caller holds the exclusive index/archive handle and has already
    // verified the replacement. Recheck both references and bytes at deletion.
    static void Prune(string transaction, string target, GGPK? archive, BIndex current, Dictionary<string, string> owned)
    {
        if (owned.Count == 0) return;
        var used = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        foreach (var bundle in current.Bundles.Span)
        {
            var relative = bundle.Path.Replace('\\', '/');
            if (!relative.Contains("poe2price-", StringComparison.OrdinalIgnoreCase)) continue;
            if (relative.Split('/').Any(part => part is "." or ".." or "")) return; // Ambiguous aliases: skip cleanup.
            used.Add(relative);
        }
        int removed = 0;
        foreach (var (name, hash) in owned)
        {
            if (used.Contains(name)) continue;
            try
            {
                string copy = Path.Combine(transaction, "staged", name);
                if (!PlainPath(copy) || DiskHash(copy) != hash) continue;
                if (archive != null)
                {
                    var file = ProjectFile(archive, name);
                    if (file != null)
                    {
                        if (Hash(file.Read()) != hash) continue;
                        file.Remove(); // Return space to GGPK's free list, never compact unrelated files.
                    }
                }
                else
                {
                    var live = Path.Combine(Path.GetDirectoryName(target)!, name);
                    if (!PlainPath(live)) continue;
                    if (File.Exists(live))
                    {
                        if (DiskHash(live) != hash) continue;
                        File.Delete(live);
                    }
                }
                removed++;
                File.Delete(copy);
            }
            catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or InvalidDataException)
            {
                Console.WriteLine("未能清理旧资源包 " + name + "：" + ex.Message);
            }
        }
        archive?.Flush();
        if (removed > 0) Console.WriteLine($"已清理本项目旧资源包：{removed} 个。");
    }

    sealed class IndexChangedException(string message) : IOException(message);

    static bool IsProcessRunning(Process process)
    {
        // Windows can retain an exited process in an enumeration while another
        // application still holds its handle. Only a confirmed exit is ignored.
        try { return !process.HasExited; }
        catch (System.ComponentModel.Win32Exception) { return true; }
        catch (InvalidOperationException) { return true; }
    }
    static bool BlocksGameWrite(Process process, string gameRoot, bool dedicated)
    {
        if (!IsProcessRunning(process)) return false;
        // Client.exe is generic. An unreadable PathOfExile image, on the
        // other hand, must block the write unless it has definitely exited.
        bool matches = dedicated;
        try
        {
            var executable = process.MainModule?.FileName;
            if (!string.IsNullOrWhiteSpace(executable) && Path.IsPathFullyQualified(executable))
            {
                var path = Path.GetFullPath(executable);
                matches = path.StartsWith(gameRoot, StringComparison.OrdinalIgnoreCase) ||
                    (dedicated && (!PlainPath(gameRoot) || !PlainPath(path)));
            }
        }
        catch (Exception ex) when (ex is System.ComponentModel.Win32Exception or InvalidOperationException
            or IOException or UnauthorizedAccessException or ArgumentException or NotSupportedException) { }
        return matches && IsProcessRunning(process); // It may exit while its path is read.
    }
    static void EnsureStopped(string gameRoot)
    {
        var processes = Process.GetProcesses();
        try
        {
            foreach (var process in processes)
            {
                string name;
                try { name = process.ProcessName; }
                catch { continue; }
                bool isDedicated = name.StartsWith("PathOfExile", StringComparison.OrdinalIgnoreCase);
                bool isClient = name.Equals("Client", StringComparison.OrdinalIgnoreCase);
                if (!isDedicated && !isClient) continue;
                Check(!BlocksGameWrite(process, gameRoot, isDedicated), "Close game and launcher before writing: " + name);
            }
        }
        finally
        {
            foreach (var process in processes) process.Dispose();
        }
    }
    static void CommitGgpk(Stream stream, byte[] before, byte[] after, byte[] packed,
        string bundleRelative, Vector256<byte> beforeDeclaredHash, bool preserveIndexHash)
    {
        using var ggpk = new GGPK(stream, true);
        var indexFile = FileIn(ggpk, IndexPath);
        if (Hash(indexFile.Read()) != Hash(before)) throw new IndexChangedException("Game changed after staging; refusing stale index");
        if (!indexFile.Hash.Equals(beforeDeclaredHash))
            throw new IndexChangedException("Index declaration changed after staging; refusing stale metadata");
        Check(!TryFindNodeResilient(ggpk.Root, "Bundles2/" + bundleRelative, out _), "Bundle already exists");
        LibGGPK3.Records.DirectoryRecord? existingBalanceDir = null;
        if (bundleRelative.StartsWith(BalancePrefix, StringComparison.Ordinal) &&
            TryFindNodeResilient(ggpk.Root, "Bundles2/Content/data/balance", out var balance) &&
            balance is LibGGPK3.Records.DirectoryRecord balanceDir)
        {
            existingBalanceDir = balanceDir;
        }
        bool existingBalanceDirectory = preserveIndexHash && existingBalanceDir != null;
        try
        {
            GFile file;
            if (existingBalanceDir != null)
            {
                string leafName = bundleRelative["Content/data/balance/".Length..];
                Check(existingBalanceDir.AddFile(leafName, out file), "Bundle already exists");
            }
            else
            {
                ggpk.Root.FindOrAddFile("Bundles2/" + bundleRelative, out file);
            }
            file.Write(packed); Check(Hash(file.Read()) == Hash(packed), "Bundle write failed");
            // The library accepts an explicit declaration and handles record
            // relocation. Never write a cached absolute offset or bypass
            // actual-content checks.
            indexFile.Write(after, preserveIndexHash ? beforeDeclaredHash : null);
            indexFile = FileIn(ggpk, IndexPath);
            Check(Hash(indexFile.Read()) == Hash(after), "Index write failed");
            Check(DeclaredHash(indexFile.Hash) == (preserveIndexHash
                ? DeclaredHash(beforeDeclaredHash) : Hash(after)), "Index declaration write failed");
            // This is a leaf update in the existing POE2 balance directory.
            // Let the library manage the directory tree; forcing a global
            // rebuild here triggers unrelated downloads even on a clean restore.
            // No root or parent digests are copied from a backup.
            // New directory hierarchies and other formats still require invalidation.
            if (!existingBalanceDirectory) ggpk.EraseRootHash();
            ggpk.Flush(); stream.Flush();
            if (stream is FileStream durable) durable.Flush(true);
        }
        catch
        {
            // Rollback restores BOTH bytes and the incoming declaration,
            // including an already-patched index with a retained digest.
            indexFile = FileIn(ggpk, IndexPath);
            indexFile.Write(before, beforeDeclaredHash);
            Check(Hash(indexFile.Read()) == Hash(before) && indexFile.Hash.Equals(beforeDeclaredHash),
                "Index rollback failed; transaction backup retained");
            ggpk.EraseRootHash();
            ggpk.Flush(); stream.Flush();
            if (stream is FileStream durable) durable.Flush(true);
            throw;
        }
    }
    // The clean index may span several price refreshes. Only propagate it
    // through an uninterrupted chain of commits for this same archive.
    static bool HasBaseline(string transaction, string target, string actual, string declared)
    {
        string manifest = Path.Combine(transaction, "manifest.json");
        if (!File.Exists(manifest) || !File.Exists(Path.Combine(transaction, "baseline.index.bin"))) return false;
        try
        {
            using var document = JsonDocument.Parse(File.ReadAllBytes(manifest));
            var root = document.RootElement;
            return root.TryGetProperty("target", out var path) &&
                string.Equals(path.GetString(), target, StringComparison.OrdinalIgnoreCase) &&
                root.TryGetProperty("after_sha256", out var after) && after.GetString() == actual &&
                root.TryGetProperty("baseline_sha256", out var baseline) && baseline.GetString() == declared;
        }
        catch (JsonException) { return false; }
        catch (InvalidOperationException) { return false; }
    }

    static IEnumerable<string> ReadBundleNames(byte[] clean)
    {
        // Only the bundle table is needed; do not instantiate a second full game index.
        using var reader = new BinaryReader(new MemoryStream(Unpack(clean)));
        int count = reader.ReadInt32();
        Check(count >= 0, "Invalid baseline bundle count");
        for (int i = 0; i < count; i++)
        {
            int length = reader.ReadInt32();
            Check(length >= 0 && length <= reader.BaseStream.Length - reader.BaseStream.Position - 4,
                "Invalid baseline bundle name");
            yield return Encoding.UTF8.GetString(reader.ReadBytes(length)).Replace('\\', '/') + BundleSuffix;
            reader.ReadInt32();
        }
    }

    sealed class StagedBundleFactory(string name, byte[] packed) : IBundleFactory
    {
        public Bundle GetBundle(LibBundle3.Records.BundleRecord record)
        {
            Check(record.Path == name, "Unexpected staged bundle");
            return new Bundle(new MemoryStream(packed), false, record);
        }
        public Stream CreateBundle(string path) => throw new NotSupportedException();
        public bool DeleteBundle(string path) => throw new NotSupportedException();
    }

    static void VerifyStaged(BIndex index, byte[] after, string name, byte[] packed, List<Payload> payloads)
    {
        using var staged = new BIndex(new MemoryStream(after), false, false, new StagedBundleFactory(name, packed));
        Check(staged.Files.Count == index.Files.Count + payloads.Count(f => !f.Exists), "Unexpected file count");
        var changes = payloads.Select(f => index.NameHash(f.Path)).ToHashSet();
        foreach (var (hash, old) in index.Files)
        {
            Check(staged.Files.TryGetValue(hash, out var current), "Original record lost");
            if (!changes.Contains(hash))
                Check(current!.BundleRecord.Path == old.BundleRecord.Path && current.Offset == old.Offset &&
                    current.Size == old.Size, "Unrelated record changed");
        }
        Verify(staged, payloads.ToDictionary(f => f.Path, f => f.Bytes));
    }

    // The caller has validated the logical restore package. Independently
    // resolve every byte via the candidate index before touching the live one.
    // Exit 4 means no applicable exact baseline; use the ordinary logical path.
    static int RestoreBaseline(string target, string transaction, Dictionary<string, byte[]> files)
    {
        using var stream = File.Open(target, FileMode.Open, FileAccess.ReadWrite, FileShare.None);
        using var archive = new GGPK(stream, true);
        var record = FileIn(archive, IndexPath);
        var current = record.Read();
        var declared = record.Hash;
        string expected = DeclaredHash(declared);
        if (!HasBaseline(transaction, target, Hash(current), expected)) return 4;
        byte[] clean = File.ReadAllBytes(Path.Combine(transaction, "baseline.index.bin"));
        Check(Hash(clean) == expected, "GGPK baseline checksum mismatch; refusing stale restore");
        Check(TryFindNodeResilient(archive.Root, "Bundles2", out var bundles) && bundles is LibGGPK3.Records.DirectoryRecord,
            "No Bundles2 directory");
        var factory = new ResilientGgpkBundleFactory(archive, (LibGGPK3.Records.DirectoryRecord)bundles!, Path.GetDirectoryName(Path.GetFullPath(target)));
        using var proposed = new BIndex(new MemoryStream(clean), false, false, factory);
        Verify(proposed, files);
        var owned = OwnedBundles(transaction, target, archive);
        try
        {
            record.Write(clean);
            archive.Flush(); stream.Flush(true);
            record = FileIn(archive, IndexPath);
            Check(record.Hash.Equals(declared) && Hash(record.Read()) == expected, "Index restore read-back failed");
        }
        catch
        {
            var rollback = FileIn(archive, IndexPath);
            rollback.Write(current, declared);
            archive.Flush(); stream.Flush(true);
            rollback = FileIn(archive, IndexPath);
            Check(rollback.Hash.Equals(declared) && Hash(rollback.Read()) == Hash(current),
                "Index restore rollback failed; transaction retained");
            throw;
        }
        Prune(transaction, target, archive, proposed, owned);
        stream.Flush(true);
        Console.WriteLine("RESTORED: verified original GGPK index and " + files.Count + " resources");
        return 0;
    }
    static void VerifyAndPrune(FileStream stream, bool ggpkMode, byte[] expected,
        Dictionary<string, byte[]> files, string transaction, string target, Dictionary<string, string> owned)
    {
        stream.Position = 0;
        using var archive = ggpkMode ? new GGPK(stream, true) : null;
        byte[] actual;
        IBundleFactory factory;
        if (archive != null)
        {
            actual = FileIn(archive, IndexPath).Read();
            Check(TryFindNodeResilient(archive.Root, "Bundles2", out var bundles) && bundles is LibGGPK3.Records.DirectoryRecord,
                "Missing GGPK bundle directory");
            factory = new ResilientGgpkBundleFactory(archive, (LibGGPK3.Records.DirectoryRecord)bundles!, Path.GetDirectoryName(Path.GetFullPath(target)));
        }
        else
        {
            using var data = new MemoryStream();
            stream.CopyTo(data);
            actual = data.ToArray();
            factory = new DriveBundleFactory(Path.GetDirectoryName(target)!);
        }
        Check(actual.AsSpan().SequenceEqual(expected), "Unexpected installed index");
        using var index = new BIndex(new MemoryStream(actual), false, false, factory);
        Verify(index, files);
        Prune(transaction, target, archive, index, owned);
        stream.Flush(true);
    }

    public static int Run(string[] args)
    {
        Console.OutputEncoding = Encoding.UTF8;
        try
        {
            if (args[0] == "--ggpk-index-sha256")
            {
                Check(args.Length == 2, "Usage: --ggpk-index-sha256 <Content.ggpk>");
                // Hash only the actual index payload. Never trust a cached declaration,
                // the container timestamp or its length as a build-generation token.
                using var input = File.Open(args[1], FileMode.Open, FileAccess.Read, FileShare.Read);
                using var archive = new GGPK(input, true);
                Console.WriteLine(Hash(FileIn(archive, IndexPath).Read()));
                return 0;
            }
            Check(args.Length is 3 or 4 || (args.Length == 5 && args[0] is "--patch-ggpk" or "--patch-bundles"),
                "Usage: --patch-ggpk/--patch-bundles <game> <zip> [transaction-directory [expected-index-sha256]]; --verify-ggpk-zip/--verify-bundles-zip <game> <zip>");
            bool ggpkMode = args[0].Contains("ggpk");
            bool verifyOnly = args[0].StartsWith("--verify");
            var target = Path.GetFullPath(args[1]);
            // GGPK lives in the game root; the loose index lives in Bundles2.
            var gameDirectory = Path.GetDirectoryName(target)!;
            if (!ggpkMode) gameDirectory = Path.GetDirectoryName(gameDirectory) ?? gameDirectory;
            var gameRoot = gameDirectory.TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar) + Path.DirectorySeparatorChar;
            bool poe1 = args[0] is "--patch-poe1-ggpk" or "--verify-poe1-ggpk-zip";
            // Preserve only the existing POE2 GGPK index declaration, not a
            // hardcoded/server-guessed digest. Real content is still verified.
            bool preserveIndexHash = ggpkMode && !poe1;
            var files = ReadZip(args[2], poe1);
            if (!verifyOnly) EnsureStopped(gameRoot);
            var transaction = args.Length >= 4 ? Path.GetFullPath(args[3]) : Path.Combine(Path.GetDirectoryName(target)!, poe1 ? ".poe1-price-patch" : ".poe2-price-patch", "resource-transaction");
            byte[] before, after, packed, manifest;
            Dictionary<string, string> owned;
            bool noChange = false, saveBaseline = false;
            Vector256<byte>? beforeDeclaredHash = null;
            if (args[0] == "--restore-ggpk-baseline")
            {
                Check(args.Length == 3, "Use the game-specific restore directory");
                return RestoreBaseline(target, transaction, files);
            }
            // A separate top-level LibGGPK3 directory can disappear during
            // normal client maintenance, leaving the index pointing at nothing.
            var stem = (poe1 ? "LibGGPK3/poe1price-" : ggpkMode ? BalancePrefix : LoosePrefix)
                + Guid.NewGuid().ToString("N");
            string bundleRelative = stem + BundleSuffix;
            using (var input = File.Open(target, FileMode.Open, FileAccess.Read, FileShare.Read))
            using (var ggpkSession = ggpkMode ? OpenGgpkIndex(input, gameDirectory, true) : null)
            using (var plain = ggpkMode ? null : new BIndex(input, true, false, new DriveBundleFactory(Path.GetDirectoryName(target)!)))
            {
                var ggpk = ggpkSession?.Ggpk;
                var index = ggpkSession?.Index ?? plain!;
                if (verifyOnly) { Verify(index, files); Console.WriteLine($"VERIFIED: {files.Count} resources"); return 0; }
                if (ggpkMode)
                {
                    var originalIndex = FileIn(ggpk!, IndexPath);
                    beforeDeclaredHash = originalIndex.Hash;
                    before = originalIndex.Read();
                }
                else before = File.ReadAllBytes(target);
                // Validate the generation even on a no-op, before touching the transaction.
                string beforeHash = Hash(before);
                if (args.Length == 5 && !beforeHash.Equals(args[4], StringComparison.OrdinalIgnoreCase))
                    throw new IndexChangedException("Game index changed since extraction; no write performed");

                owned = poe1 ? new() : OwnedBundles(transaction, target, ggpk, index, beforeHash);
                string? baseline = null;
                if (preserveIndexHash)
                {
                    string declared = DeclaredHash(beforeDeclaredHash!.Value);
                    if (declared == beforeHash)
                    {
                        // A new clean baseline must retain every bundle it references.
                        foreach (var bundle in index.Bundles.Span) owned.Remove(bundle.Path.Replace('\\', '/'));
                        saveBaseline = true;
                        baseline = declared;
                    }
                    else if (HasBaseline(transaction, target, beforeHash, declared))
                    {
                        byte[] clean = File.ReadAllBytes(Path.Combine(transaction, "baseline.index.bin"));
                        Check(Hash(clean) == declared, "Previous GGPK baseline is damaged");
                        if (owned.Count > 0)
                        {
                            var protectedNames = ReadBundleNames(clean).ToHashSet(StringComparer.OrdinalIgnoreCase);
                            foreach (var name in owned.Keys.Where(protectedNames.Contains).ToArray()) owned.Remove(name);
                        }
                        baseline = declared;
                    }
                }
                var changed = new HashSet<string>();
                foreach (var (path, bytes) in files)
                {
                    bool exists = index.TryGetFile(path, out var record);
                    Check(exists || NewPathAllowed(path), "Cannot add arbitrary resource: " + path);
                    if (!exists || !record!.Read().Span.SequenceEqual(bytes)) changed.Add(path);
                }
                var retired = PlanConsolidation(index, owned, files, changed.Count > 0);
                var payloads = new List<Payload>(); using var payload = new MemoryStream();
                foreach (var (path, bytes) in files)
                {
                    bool exists = index.TryGetFile(path, out var record);
                    if (!changed.Contains(path) && (!exists || !retired.Contains(record!.BundleRecord.BundleIndex))) continue;
                    payloads.Add(new(path, bytes, exists, checked((int)payload.Length))); payload.Write(bytes);
                }
                if (payloads.Count == 0)
                {
                    Verify(index, files);
                    foreach (var bundle in index.Bundles.Span) owned.Remove(bundle.Path);
                    Console.WriteLine("VERIFIED: resources already current; no write");
                    if (owned.Count == 0) return 0;
                    noChange = true;
                    after = before; packed = manifest = [];
                }
                else
                {
                    packed = Pack(payload.ToArray());
                    after = MakeIndex(before, index, payloads, stem, checked((int)payload.Length), retired);
                    VerifyStaged(index, after, bundleRelative, packed, payloads);
                    var ledger = new Dictionary<string, string>(owned) { [bundleRelative] = Hash(packed) };
                    manifest = JsonSerializer.SerializeToUtf8Bytes(new {
                        target, before_sha256 = beforeHash, after_sha256 = Hash(after), bundle = bundleRelative,
                        baseline_sha256 = baseline, owned_bundles = poe1 ? null : ledger,
                        ggpk_index_hash = beforeDeclaredHash.HasValue ? new {
                            policy = preserveIndexHash ? "preserve-existing-declaration" : "recompute-content-hash",
                            baseline_source = "observed-pre-write-FILE-record; not authenticated against server",
                            before_declared_sha256 = DeclaredHash(beforeDeclaredHash.Value),
                            after_declared_sha256 = preserveIndexHash ? DeclaredHash(beforeDeclaredHash.Value) : Hash(after),
                            before_content_sha256 = Hash(before), patched_content_sha256 = Hash(after)
                        } : null,
                        original_records = index.Files.Count, unchanged_records = index.Files.Count - payloads.Count(f => f.Exists),
                        new_records = payloads.Count(f => !f.Exists), path_validation = "preserved-original-chunks-and-verified-additions",
                        files = payloads.Select(f => new { path = f.Path, sha256 = Hash(f.Bytes) })
                    }, new JsonSerializerOptions { WriteIndented = true });
                    Console.WriteLine($"STAGED: {payloads.Count} resources; {index.Files.Count} original records checked; {payloads.Count(f => !f.Exists)} new paths");
                }
            }
            EnsureStopped(gameRoot);
            FileStream? stream = File.Open(target, FileMode.Open, FileAccess.ReadWrite, FileShare.None);
            try
            {
                if (noChange)
                {
                    VerifyAndPrune(stream, ggpkMode, before, files, transaction, target, owned);
                    return 0;
                }
                // Publish recovery data only after rechecking the generation under
                // exclusive access. A stale attempt never displaces the last receipt.
                if (ggpkMode)
                {
                    using var archive = new GGPK(stream, true);
                    var record = FileIn(archive, IndexPath);
                    if (!record.Read().AsSpan().SequenceEqual(before) || !record.Hash.Equals(beforeDeclaredHash!.Value))
                        throw new IndexChangedException("Game changed after staging");
                }
                else
                {
                    using var old = new MemoryStream(); stream.CopyTo(old);
                    if (!old.ToArray().AsSpan().SequenceEqual(before)) throw new IndexChangedException("Index changed after staging");
                }
                if (saveBaseline)
                {
                    var path = Path.Combine(transaction, "baseline.index.bin");
                    Write(path, before);
                    Check(DiskHash(path) == Hash(before), "Baseline copy failed");
                }
                Write(Path.Combine(transaction, "before.index.bin"), before);
                Write(Path.Combine(transaction, "after.index.bin"), after);
                Write(Path.Combine(transaction, "staged", bundleRelative), packed, false);
                if (ggpkMode)
                {
                    stream.Position = 0;
                    CommitGgpk(stream, before, after, packed, bundleRelative, beforeDeclaredHash!.Value, preserveIndexHash);
                    if (args.Length == 5)
                        Console.WriteLine("GGPK-COMMITTED: " + Hash(after));
                    if (preserveIndexHash)
                        Console.WriteLine("INDEX HASH: retained existing GGPK declaration; actual patched content verified");
                }
                else
                {
                    string bundlePath = Path.Combine(Path.GetDirectoryName(target)!, bundleRelative);
                    string stagedIndex = target + "." + Guid.NewGuid().ToString("N") + ".tmp";
                    bool swapped = false;
                    try
                    {
                        Write(bundlePath, packed, false);
                        Check(Hash(File.ReadAllBytes(bundlePath)) == Hash(packed), "Bundle write failed");
                        using (var staged = File.Open(stagedIndex, FileMode.CreateNew, FileAccess.Write, FileShare.None))
                        {
                            staged.Write(after);
                            staged.Flush(true);
                        }
                        Check(DiskHash(stagedIndex) == Hash(after), "Staged index write failed");
                        stream.Dispose();
                        stream = null;
                        File.Move(stagedIndex, target, overwrite: true);
                        swapped = true;
                        stream = File.Open(target, FileMode.Open, FileAccess.ReadWrite, FileShare.None);
                    }
                    catch
                    {
                        try { if (File.Exists(stagedIndex)) File.Delete(stagedIndex); } catch { }
                        if (!swapped)
                        {
                            try { if (File.Exists(bundlePath)) File.Delete(bundlePath); } catch { }
                        }
                        throw;
                    }
                    if (args.Length == 5) Console.WriteLine("BUNDLES-COMMITTED: " + Hash(after));
                }
                Write(Path.Combine(transaction, "manifest.json"), manifest);
                VerifyAndPrune(stream, ggpkMode, after, files, transaction, target, owned);
                Console.WriteLine($"INSTALLED: {files.Count} resources verified");
                return 0;
            }
            finally
            {
                stream?.Dispose();
            }
        }
        catch (IndexChangedException ex) { Console.Error.WriteLine(ex.Message); return 3; }
        catch (Exception ex) { Console.Error.WriteLine(ex); return 1; }
    }
}
