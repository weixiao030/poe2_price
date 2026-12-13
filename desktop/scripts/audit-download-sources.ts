/** Read-only live audit. No downloaded executable is ever run. */
import assert from 'node:assert/strict'
import crypto from 'node:crypto'
import fs from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { gunzipSync } from 'node:zlib'
import {
  manifestSources,
  installerSources,
  GITHUB_MIRROR_PREFIXES
} from '../src/main/software-update-sources'
import { verifyRelease, newerVersion } from '../src/main/software-update-protocol'

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const outputIndex = process.argv.indexOf('--output')
const output =
  outputIndex < 0
    ? path.join(root, 'test-results/download-source-audit.json')
    : path.resolve(process.argv[outputIndex + 1])
const full = process.argv.includes('--full')
const previousIndex = process.argv.indexOf('--previous')
const previous = previousIndex < 0 ? undefined : process.argv[previousIndex + 1]
if (previousIndex >= 0 && !previous) throw new Error('--previous 需要旧版版本号')
const config = JSON.parse(
  await fs.readFile(path.join(root, 'resources/update-config.json'), 'utf8')
)
const report: any = {
  checkedAt: new Date().toISOString(),
  readOnly: true,
  full,
  retry: process.argv.includes('--retry'),
  previous,
  fullInstallers: [],
  manifests: [],
  installers: [],
  localization: [],
  runtimes: []
}

async function request(url: string, limit: number, range?: string, timeout = 20000) {
  const response = await fetch(url, {
    signal: AbortSignal.timeout(timeout),
    headers: {
      'User-Agent': 'poe-price-patch-source-audit',
      'Accept-Encoding': 'identity',
      'Cache-Control': 'no-cache',
      ...(range ? { Range: range } : {})
    }
  })
  const reader = response.body!.getReader()
  const chunks: Uint8Array[] = []
  let size = 0
  try {
    if (!response.ok) throw new Error(`HTTP ${response.status}`)
    for (;;) {
      const { value, done } = await reader.read()
      if (done) break
      size += value.length
      if (size > limit) throw new Error(`响应超过 ${limit} 字节（Range 可能未生效）`)
      chunks.push(value)
    }
  } finally {
    await reader.cancel().catch(() => {})
  }
  return { response, bytes: Buffer.concat(chunks) }
}

async function check(rows: any[], name: string, url: string, fn: () => Promise<object>) {
  const started = Date.now()
  const row: any = { name, url }
  try {
    const data = await fn().catch(async (error) => {
      if (
        !report.retry ||
        !(error?.name === 'TimeoutError' || (error instanceof TypeError && error.cause))
      )
        throw error
      row.firstFailure = String(error.cause || error)
      await new Promise((resolve) => setTimeout(resolve, 1500))
      return fn()
    })
    Object.assign(row, data, { ok: true })
  } catch (error) {
    Object.assign(row, {
      ok: false,
      error: String(error),
      cause: String((error as Error)?.cause || '')
    })
  }
  row.durationMs = Date.now() - started
  rows.push(row)
  console.log(JSON.stringify(row))
  await fs.mkdir(path.dirname(output), { recursive: true })
  return row
}

async function parallel<T>(items: T[], fn: (item: T) => Promise<unknown>) {
  let next = 0
  await Promise.all(
    Array.from({ length: Math.min(3, items.length) }, async () => {
      while (next < items.length) await fn(items[next++])
    })
  )
}

async function blockmap(url: string, expectedSize?: number) {
  const { bytes } = await request(url, 4 * 1024 * 1024)
  const decoded = JSON.parse(gunzipSync(bytes, { maxOutputLength: 16 * 1024 * 1024 }).toString())
  assert.ok(Array.isArray(decoded.files) && decoded.files.length)
  let size = 0
  for (const file of decoded.files) {
    assert.ok(Array.isArray(file.sizes) && file.sizes.length)
    assert.equal(file.sizes.length, file.checksums?.length)
    for (const n of file.sizes) {
      assert.ok(Number.isSafeInteger(n) && n > 0)
      size += n
    }
  }
  if (expectedSize !== undefined) assert.equal(size, expectedSize)
  return crypto.createHash('sha256').update(bytes).digest('hex')
}

async function verifyFullInstaller(url: string, size: number, sha512: string) {
  const response = await fetch(url, {
    signal: AbortSignal.timeout(15 * 60_000),
    headers: { 'User-Agent': 'poe-price-patch-source-audit', 'Accept-Encoding': 'identity' }
  })
  if (response.status !== 200 || !response.body) {
    await response.body?.cancel()
    throw new Error(`HTTP ${response.status}`)
  }
  const hash = crypto.createHash('sha512')
  let received = 0
  for await (const chunk of response.body as unknown as AsyncIterable<Uint8Array>) {
    received += chunk.length
    assert.ok(received <= size, '安装包超过已签名的大小')
    hash.update(chunk)
  }
  assert.equal(received, size)
  assert.equal(hash.digest('base64'), sha512)
  return { size, sha512Verified: true }
}

let selected: ReturnType<typeof verifyRelease> | undefined
await parallel(manifestSources(config), async (source) => {
  await check(report.manifests, source.name, source.url, async () => {
    const [{ bytes }, signature] = await Promise.all([
      request(source.url, 128 * 1024),
      request(source.url + '.sig', 1024)
    ])
    const release = verifyRelease(bytes, signature.bytes.toString('utf8'), config.publicKey)
    if (!selected || newerVersion(release.version, selected.version)) selected = release
    return {
      version: release.version,
      manifestSha256: crypto.createHash('sha256').update(bytes).digest('hex')
    }
  })
})

if (selected) {
  const release = selected
  report.release = release
  await parallel(installerSources(config, release), async (source) => {
    await check(report.installers, source.name, source.url, async () => {
      const head = await request(source.url, 4096, 'bytes=0-1023')
      assert.equal(head.response.status, 206)
      assert.equal(
        head.response.headers.get('content-range'),
        `bytes 0-1023/${release.installer.size}`
      )
      assert.equal(head.bytes.length, 1024)
      assert.equal(head.bytes.subarray(0, 2).toString(), 'MZ')
      const tailStart = release.installer.size - 1024
      const tail = await request(source.url, 4096, `bytes=${tailStart}-${tailStart + 1023}`)
      assert.equal(tail.response.status, 206)
      assert.equal(tail.bytes.length, 1024)
      assert.equal(
        tail.response.headers.get('content-range'),
        `bytes ${tailStart}-${tailStart + 1023}/${release.installer.size}`
      )
      return {
        size: release.installer.size,
        blockmapSha256: await blockmap(source.url + '.blockmap', release.installer.size),
        previousSha256: previous ? await blockmap(source.oldBlockmapUrl(previous)) : undefined
      }
    })
  })
  if (full) {
    await parallel(installerSources(config, release), async (source) => {
      await check(report.fullInstallers, source.name, source.url, () =>
        verifyFullInstaller(source.url, release.installer.size, release.installer.sha512)
      )
    })
  }
}

try {
  const api = 'https://api.github.com/repos/aianlinb/LibGGPK3/releases/latest'
  const { bytes } = await request(api, 4 * 1024 * 1024)
  const metadata = JSON.parse(bytes.toString('utf8'))
  const asset = metadata.assets.find((item: any) => item.name === 'PoeChinese3_win-x64.exe')
  assert.ok(asset && /^sha256:[a-f0-9]{64}$/.test(asset.digest))
  report.localizationRelease = {
    tag: metadata.tag_name,
    url: asset.browser_download_url,
    size: asset.size,
    digest: asset.digest
  }
  const script = await fs.readFile(
    path.resolve(root, '../物价补丁/tools/localize_poe1.ps1'),
    'utf8'
  )
  const sources = script.match(/\$script:LocalizationSourcePrefixes = @\(([\s\S]*?)\n\)/)?.[1]
  assert.ok(sources, '无法识别汉化下载源')
  const prefixes = [...sources.matchAll(/Prefix\s*=\s*"([^"]*)"/g)].map((m) => m[1])
  assert.deepEqual(prefixes, GITHUB_MIRROR_PREFIXES, '汉化下载源与软件镜像列表不一致')
  await parallel(prefixes, async (prefix) => {
    const url = prefix + asset.browser_download_url
    await check(report.localization, prefix, url, async () => {
      const { bytes, response } = await request(
        url,
        full ? asset.size : 4096,
        full ? undefined : 'bytes=0-1023',
        full ? 60000 : 20000
      )
      assert.equal(bytes.subarray(0, 2).toString(), 'MZ')
      if (full) {
        assert.equal(bytes.length, asset.size)
        assert.equal(
          'sha256:' + crypto.createHash('sha256').update(bytes).digest('hex'),
          asset.digest
        )
      } else {
        assert.equal(response.status, 206)
        assert.equal(response.headers.get('content-range'), `bytes 0-1023/${asset.size}`)
      }
      return { size: asset.size, sha256Verified: full }
    })
  })
} catch (error) {
  report.localizationError = String(error)
}

// Discover the build-time runtime URLs and hashes from their actual source.
const runtimeScript = await fs.readFile(path.resolve(root, '../build/prepare_runtime.ps1'), 'utf8')
const archives = [
  ...runtimeScript.matchAll(
    /\$(Python|Dotnet)Name = '([^']+)'\s+Install-Archive \$\1Name '([a-f0-9]{64})' @\(([\s\S]*?)\)/g
  )
]
assert.equal(archives.length, 2, '无法识别固定的 Python/.NET 下载配置')
await parallel(
  archives.flatMap((match) =>
    [...match[4].matchAll(/"(https:[^"]+)"/g)].map((url) => ({
      url: url[1].replace(`$${match[1]}Name`, match[2]),
      name: match[2],
      sha256: match[3]
    }))
  ),
  async (archive) => {
    await check(report.runtimes, archive.name, archive.url, async () => {
      const { bytes, response } = await request(
        archive.url,
        full ? 128 * 1024 * 1024 : 4096,
        full ? undefined : 'bytes=0-1023',
        full ? 120000 : 20000
      )
      assert.equal(bytes.subarray(0, 2).toString(), 'PK')
      if (full)
        assert.equal(crypto.createHash('sha256').update(bytes).digest('hex'), archive.sha256)
      else assert.equal(response.status, 206)
      return { size: full ? bytes.length : null, sha256Verified: full }
    })
  }
)

function allOk(rows: any[]) {
  return rows.length > 0 && rows.every((row) => row.ok)
}
function agree(rows: any[], field: string) {
  return allOk(rows) && new Set(rows.map((row) => row[field])).size === 1
}
report.manifestAgreement = agree(report.manifests, 'manifestSha256')
report.blockmapAgreement =
  agree(report.installers, 'blockmapSha256') &&
  (!previous || agree(report.installers, 'previousSha256'))
report.ok = Boolean(
  selected &&
  new Set(report.installers.map((row: any) => new URL(row.url).hostname)).size >= 6 &&
  new Set(report.localization.map((row: any) => new URL(row.url).hostname)).size >= 6 &&
  report.manifestAgreement &&
  report.blockmapAgreement &&
  allOk(report.localization) &&
  !report.localizationError &&
  allOk(report.runtimes) &&
  archives.every((match) => report.runtimes.some((row: any) => row.name === match[2])) &&
  (!full ||
    (allOk(report.fullInstallers) && report.fullInstallers.length === report.installers.length))
)
await fs.mkdir(path.dirname(output), { recursive: true })
await fs.writeFile(output, JSON.stringify(report, null, 2) + '\n')
console.log(`报告：${output}，全部通过：${report.ok}`)
if (!report.ok) process.exitCode = 1
