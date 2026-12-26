import { test } from 'node:test'
import type { TestContext } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import path from 'node:path'
import os from 'node:os'
import crypto from 'node:crypto'
import http from 'node:http'
import { dump } from 'js-yaml'
import { buildRelease } from '../scripts/build-software-update'
import { verifyChannel } from '../scripts/verify-update-release'
import {
  hashFile,
  installerName,
  newerVersion,
  signManifest,
  updateUrl,
  verifyRelease
} from '../src/main/software-update-protocol'
import { SoftwareUpdater } from '../src/main/software-update'
import type { UpdateDriver } from '../src/main/software-update'
import {
  GITHUB_MIRROR_PREFIXES,
  DifferentialUnavailableError,
  installerAttempts,
  installerSources,
  manifestSources
} from '../src/main/software-update-sources'
import type { SoftwareUpdateState } from '../src/shared/software-update'

const keys = crypto.generateKeyPairSync('ed25519')
const privateKey = keys.privateKey.export({ type: 'pkcs8', format: 'pem' }).toString()
const publicKey = keys.publicKey.export({ type: 'spki', format: 'pem' }).toString()
const payload = Buffer.from('complete installer payload shared by every old version')
function metadata(version = '2.4.0', extra: Record<string, unknown> = {}) {
  return Buffer.from(
    dump({
      version,
      releaseDate: '2026-09-22T00:00:00.000Z',
      releaseNotes: '保留现有功能\n跨版本直升',
      files: [
        {
          url: installerName(version),
          size: payload.length,
          sha512: crypto.createHash('sha512').update(payload).digest('base64')
        }
      ],
      ...extra
    })
  )
}
function verified(version = '2.4.0') {
  const bytes = metadata(version)
  return verifyRelease(bytes, signManifest(bytes, privateKey), publicKey)
}

test('publication rejects downgrades, changed same-version metadata and invalid channel signatures', () => {
  const bytes = metadata(),
    signature = signManifest(bytes, privateKey)
  const hash = crypto.createHash('sha256').update(bytes).digest('hex')
  assert.equal(verifyChannel(bytes, signature, publicKey, '3.0.0', 'next-hash'), '2.4.0')
  assert.equal(verifyChannel(bytes, signature, publicKey, '2.4.0', hash), '2.4.0')
  assert.throws(() => verifyChannel(bytes, signature, publicKey, '2.4.10', 'next-hash'), /强限制/)
  assert.throws(() => verifyChannel(bytes, signature, publicKey, '2.3.9', hash), /旧版本/)
  assert.throws(() => verifyChannel(bytes, signature, publicKey, '2.4.0', 'changed'), /元数据/)
  assert.throws(
    () =>
      verifyChannel(Buffer.concat([bytes, Buffer.from('x')]), signature, publicKey, '3.0.0', hash),
    /签名/
  )
})

test('standard signed YAML rejects tampering, foreign keys, paths, web packages and wrong platform assets', () => {
  const bytes = metadata(),
    signature = signManifest(bytes, privateKey)
  assert.equal(verifyRelease(bytes, signature, publicKey).version, '2.4.0')
  assert.throws(
    () => verifyRelease(Buffer.concat([bytes, Buffer.from('x')]), signature, publicKey),
    /签名/
  )
  const foreign = crypto
    .generateKeyPairSync('ed25519')
    .publicKey.export({ type: 'spki', format: 'pem' })
    .toString()
  assert.throws(() => verifyRelease(bytes, signature, foreign), /签名/)
  for (const extra of [
    { files: [{ url: '../bad.exe', size: 10, sha512: 'a'.repeat(86) + '==' }] },
    { files: [{ url: 'https://other.test/install.exe', size: 10, sha512: 'a'.repeat(86) + '==' }] },
    { packages: { x64: { path: 'payload.7z' } } },
    { files: [] },
    { version: '3.0.0-beta.1' },
    { stagingPercentage: 10 }
  ]) {
    const bad = metadata('2.4.0', extra)
    assert.throws(() => verifyRelease(bad, signManifest(bad, privateKey), publicKey))
  }
  assert.throws(() => updateUrl('http://example.test/latest.yml'))
  assert.throws(() => updateUrl('https://user:password@example.test/latest.yml'))
  assert.throws(() => updateUrl('https://example.test/latest.yml#fragment'))
  assert.equal(newerVersion('2.0.0', '1.99.99'), true)
})

test('all configured GitHub mirrors precede ZOS and package URLs pin the verified release', () => {
  const config = {
    github: { repository: 'weixiao030/poe2_price' },
    manifestUrls: ['https://example.zos.ctyun.cn/installer/latest.yml'],
    publicKey
  }
  const manifests = manifestSources(config),
    sources = installerSources(config, verified())
  const mirrorCount = GITHUB_MIRROR_PREFIXES.length
  assert.ok(new Set(GITHUB_MIRROR_PREFIXES.map((url) => new URL(url).hostname)).size >= 6)
  assert.equal(manifests.length, mirrorCount + 1)
  for (let i = 0; i < mirrorCount; i++) {
    assert.ok(manifests[i].url.startsWith(GITHUB_MIRROR_PREFIXES[i] + 'https://github.com/'))
    assert.ok(
      sources[i].url.includes('/releases/download/v2.4.0/POE-Price-Patch-2.4.0-x64-Setup.exe')
    )
    assert.ok(
      sources[i]
        .oldBlockmapUrl('1.0.0')
        .includes('/releases/download/v1.0.0/POE-Price-Patch-1.0.0-x64-Setup.exe.blockmap')
    )
  }
  assert.equal(
    sources[mirrorCount].url,
    'https://example.zos.ctyun.cn/installer/POE-Price-Patch-2.4.0-x64-Setup.exe'
  )
  assert.equal(sources[mirrorCount].useMultipleRangeRequest, false)
  assert.deepEqual(
    sources.slice(0, mirrorCount).map((source) => new URL(source.url).hostname),
    [
      'gh.shiina-rimo.cafe',
      'hk.gh-proxy.org',
      'gh-proxy.com',
      'gh.qninq.cn',
      'ghproxy.mirror.skybyte.me',
      'ghproxy.net'
    ]
  )
  assert.ok(sources.every((source) => !source.useMultipleRangeRequest))
  assert.ok(!manifests.some((source) => source.url.startsWith('https://github.com/')))
  assert.throws(() => manifestSources({ ...config, github: { repository: '../other' } }))
})

async function fixture(t: TestContext, current = '1.0.0') {
  const dir = await fs.mkdtemp(path.join(os.tmpdir(), 'poe-installer-test-'))
  t.after(() => fs.rm(dir, { recursive: true, force: true }))
  const requests: string[] = [],
    modes: Record<string, string> = {}
  const bytes = metadata(),
    signature = signManifest(bytes, privateKey)
  const server = http.createServer((req, res) => {
    const source = req.url!.split('/')[1]
    const kind = req.url!.endsWith('.sig')
      ? 'signature'
      : req.url!.endsWith('.yml')
        ? 'manifest'
        : 'installer'
    requests.push(`${source}:${kind}`)
    const mode = modes[source + ':' + kind] || modes[source]
    if (mode === 'offline') {
      res.writeHead(503)
      res.end()
      return
    }
    if (mode === 'hang') return
    const sourceManifest =
      mode === 'current' ? metadata(current) : mode === 'stale' ? metadata('1.1.0') : bytes
    const sourceSignature =
      sourceManifest === bytes ? signature : signManifest(sourceManifest, privateKey)
    const content =
      mode === 'corrupt'
        ? Buffer.from('tampered')
        : kind === 'signature'
          ? Buffer.from(sourceSignature)
          : kind === 'manifest'
            ? sourceManifest
            : payload
    res.writeHead(200, { 'Content-Length': content.length })
    res.end(content)
  })
  await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve))
  t.after(() => {
    server.closeAllConnections()
    server.close()
  })
  const base = `http://127.0.0.1:${(server.address() as { port: number }).port}`
  let installs = 0,
    busy = false,
    installationError: Error | undefined
  const downloaded = path.join(dir, 'pending.exe')
  const driver: UpdateDriver = {
    async download(_release, source, signal, progress) {
      const response = await fetch(source.url, { signal })
      if (!response.ok) throw new Error('download ' + response.status)
      const content = Buffer.from(await response.arrayBuffer())
      await fs.writeFile(downloaded, content)
      progress(content.length, content.length)
      return downloaded
    },
    install(onError) {
      installs++
      if (installationError) onError(installationError)
    }
  }
  const changes: SoftwareUpdateState[] = []
  const options = {
    version: current,
    notes: [],
    config: {
      publicKey,
      github: { repository: 'owner/repo', mirrorPrefixes: [base + '/primary/', base + '/backup/'] },
      manifestUrls: [base + '/zos/latest.yml']
    },
    stateRoot: path.join(dir, 'state'),
    packaged: true,
    driver,
    canInstall: () => !busy,
    changed: (s: SoftwareUpdateState) => changes.push(s),
    allowLocalhost: true,
    sourceIdleTimeoutMs: 150,
    manifestTimeoutMs: 500
  }
  const updater = new SoftwareUpdater(options)
  return {
    dir,
    requests,
    modes,
    updater,
    options,
    driver,
    changes,
    downloaded,
    installs: () => installs,
    busy: (value: boolean) => {
      busy = value
    },
    installationError: (error: Error) => {
      installationError = error
    }
  }
}

test('startup checks once, never downloads, and persists only the ignored release across restarts', async (t) => {
  const f = await fixture(t)
  await f.updater.checkAtStartup()
  assert.equal(f.updater.snapshot.startupNotificationVersion, '2.4.0')
  const requests = f.requests.length
  await f.updater.checkAtStartup()
  assert.equal(f.requests.length, requests)
  assert.ok(f.requests.every((r) => !r.endsWith(':installer')))
  assert.equal(f.installs(), 0)
  await f.updater.dismissNotice('2.4.0', true)
  assert.equal(f.updater.snapshot.startupNotificationVersion, undefined)
  const restarted = new SoftwareUpdater(f.options)
  await restarted.checkAtStartup()
  assert.equal(restarted.snapshot.status, 'available')
  assert.equal(restarted.snapshot.startupNotificationVersion, undefined)
  assert.equal((await restarted.check()).release?.version, '2.4.0')
  await fs.writeFile(
    path.join(f.options.stateRoot, 'notice.json'),
    JSON.stringify({ ignoredVersion: '2.3.9' })
  )
  const next = new SoftwareUpdater(f.options)
  await next.checkAtStartup()
  assert.equal(next.snapshot.startupNotificationVersion, '2.4.0')
  await next.dismissNotice('2.4.0', false)
  const nextRestart = new SoftwareUpdater(f.options)
  await nextRestart.checkAtStartup()
  assert.equal(nextRestart.snapshot.startupNotificationVersion, '2.4.0')
})

test('startup check failure and current releases do not create a notice', async (t) => {
  const f = await fixture(t, '2.4.0')
  await f.updater.checkAtStartup()
  assert.equal(f.updater.snapshot.startupNotificationVersion, undefined)
  for (const source of ['primary', 'backup', 'zos']) f.modes[source] = 'offline'
  const offline = new SoftwareUpdater(f.options)
  await offline.checkAtStartup()
  assert.equal(offline.snapshot.status, 'error')
  assert.equal(offline.snapshot.startupNotificationVersion, undefined)
})

for (const current of ['1.0.0', '1.0.7', '1.9.0', '2.0.0']) {
  test(`${current} downloads the same complete 2.4.0 without intermediate releases or inventories`, async (t) => {
    const f = await fixture(t, current)
    assert.equal((await f.updater.check()).status, 'available')
    assert.equal((await f.updater.download()).status, 'ready')
    assert.deepEqual(await fs.readFile(f.downloaded), payload)
    assert.deepEqual(
      f.requests.filter((x) => x.endsWith(':installer')),
      ['primary:installer']
    )
  })
}

test('invalid primary signature uses the backup; corrupt installer retries backup with the same signed target', async (t) => {
  const f = await fixture(t)
  f.modes['primary:signature'] = 'corrupt'
  assert.equal((await f.updater.check()).status, 'available')
  f.modes['primary:installer'] = 'corrupt'
  assert.equal((await f.updater.download()).status, 'ready')
  assert.deepEqual(
    f.requests.filter((x) => x.endsWith(':installer')),
    ['primary:installer', 'backup:installer']
  )
  assert.ok(!f.requests.includes('zos:installer'))
})

test('a mirror cached at the installed version does not hide a newer signed fallback', async (t) => {
  const f = await fixture(t)
  f.modes.primary = 'current'
  const result = await f.updater.check()
  assert.equal(result.status, 'available')
  assert.equal(result.release?.version, '2.4.0')
  assert.deepEqual(f.requests.filter((item) => item.endsWith(':manifest')).sort(), [
    'backup:manifest',
    'primary:manifest',
    'zos:manifest'
  ])
})

test('a verified current release is retained when every fallback fails or has an invalid signature', async (t) => {
  const f = await fixture(t)
  f.modes.primary = 'current'
  f.modes['backup:signature'] = 'corrupt'
  f.modes.zos = 'offline'
  const result = await f.updater.check()
  assert.equal(result.status, 'current')
  assert.equal(result.release?.version, '1.0.0')
  assert.equal(result.totalBytes, 0)
  assert.deepEqual(f.requests.filter((item) => item.endsWith(':manifest')).sort(), [
    'backup:manifest',
    'primary:manifest',
    'zos:manifest'
  ])
})

test('a stale but newer signed mirror does not hide the latest release on direct storage', async (t) => {
  const f = await fixture(t)
  f.modes.primary = f.modes.backup = 'stale'
  assert.equal((await f.updater.check()).release?.version, '2.4.0')
  f.modes['zos:signature'] = 'corrupt'
  assert.equal((await f.updater.check()).release?.version, '1.1.0')
})

test('a stalled manifest does not discard a valid pair from a different mirror', async (t) => {
  const f = await fixture(t)
  f.modes.primary = 'hang'
  f.modes.zos = 'offline'
  assert.equal((await f.updater.check()).release?.version, '2.4.0')
  assert.ok(!f.requests.some((item) => item.endsWith(':installer')))
})

test('ZOS can serve both manifest and installer when all mirrors fail', async (t) => {
  const f = await fixture(t)
  f.modes.primary = f.modes.backup = 'offline'
  assert.equal((await f.updater.check()).status, 'available')
  assert.equal((await f.updater.download()).status, 'ready')
  assert.deepEqual(
    f.requests.filter((x) => x.endsWith(':installer')),
    ['primary:installer', 'backup:installer', 'zos:installer']
  )
  assert.deepEqual(f.requests.filter((x) => x.endsWith(':manifest')).sort(), [
    'backup:manifest',
    'primary:manifest',
    'zos:manifest'
  ])
})

test('the last backup can check and supply the full package with all other sources down', async (t) => {
  const f = await fixture(t)
  const root = new URL(f.options.config.manifestUrls[0]).origin
  const relays = GITHUB_MIRROR_PREFIXES.map((_, i) => 'relay' + i)
  f.options.config.github.mirrorPrefixes = relays.map((key) => root + '/' + key + '/')
  for (const key of [...relays.slice(0, -1), 'zos']) f.modes[key] = 'offline'
  const original = f.driver.download.bind(f.driver)
  f.driver.download = async (release, source, signal, progress, mode) => {
    if (mode === 'differential') throw new DifferentialUnavailableError('no baseline')
    return original(release, source, signal, progress, mode)
  }
  assert.equal((await f.updater.check()).status, 'available')
  assert.equal((await f.updater.download()).status, 'ready')
  assert.deepEqual(
    f.requests.filter((r) => r.endsWith(':installer')),
    ['zos', ...relays].map((key) => key + ':installer')
  )
  assert.deepEqual(await fs.readFile(f.downloaded), payload)
})

test('stalled download advances to the next mirror', async (t) => {
  const f = await fixture(t)
  await f.updater.check()
  f.modes['primary:installer'] = 'hang'
  assert.equal((await f.updater.download()).status, 'ready')
  assert.deepEqual(
    f.requests.filter((x) => x.endsWith(':installer')),
    ['primary:installer', 'backup:installer']
  )
})

test('differential failure tries another differential relay before a direct full download', async (t) => {
  const f = await fixture(t)
  const calls: string[] = []
  const download = f.driver.download.bind(f.driver)
  f.driver.download = async (release, source, signal, progress, mode) => {
    calls.push(`${source.kind}:${mode}:${source.name}`)
    if (mode === 'differential') throw new Error('broken multipart response')
    return download(release, source, signal, progress, mode)
  }
  await f.updater.check()
  assert.equal((await f.updater.download()).status, 'ready')
  assert.equal(calls.length, 3)
  assert.ok(calls.slice(0, 2).every((call) => call.startsWith('mirror:differential:')))
  assert.equal(calls[2], 'direct:full:ZOS 备用源')
})

test('differential attempts do not flash full installer size before reporting delta progress', async (t) => {
  const f = await fixture(t)
  const download = f.driver.download.bind(f.driver)
  f.driver.download = async (release, source, signal, progress, mode) => {
    if (mode === 'differential') {
      progress(10, 20, 10)
      throw new Error('mirror failed')
    }
    return download(release, source, signal, progress, mode)
  }
  await f.updater.check()
  f.changes.length = 0
  assert.equal((await f.updater.download()).status, 'ready')
  const diffStates = f.changes.filter(
    (s) => s.status === 'downloading' && s.message.includes('增量更新')
  )
  assert.ok(diffStates.length >= 2)
  assert.ok(diffStates.every((s) => s.totalBytes !== payload.length))
  assert.ok(diffStates.some((s) => s.totalBytes === 0))
  assert.ok(diffStates.some((s) => s.totalBytes === 20))
})

test('missing baseline skips remaining differential attempts and directly fetches the complete installer', async (t) => {
  const f = await fixture(t)
  const calls: string[] = []
  const download = f.driver.download.bind(f.driver)
  f.driver.download = async (release, source, signal, progress, mode) => {
    calls.push(`${source.kind}:${mode}`)
    if (mode === 'differential') throw new DifferentialUnavailableError('no old installer')
    return download(release, source, signal, progress, mode)
  }
  await f.updater.check()
  assert.equal((await f.updater.download()).status, 'ready')
  assert.deepEqual(calls, ['mirror:differential', 'direct:full'])
})

test('production tries each single-range mirror before direct storage then full mirror fallback', () => {
  const attempts = installerAttempts(
    installerSources(
      {
        github: { repository: 'owner/repo' },
        publicKey,
        manifestUrls: ['https://example.zos.ctyun.cn/installer/latest.yml']
      },
      verified()
    )
  )
  const count = GITHUB_MIRROR_PREFIXES.length
  assert.equal(attempts.length, count * 2 + 1)
  assert.ok(
    attempts
      .slice(0, count)
      .every(
        (a) =>
          a.mode === 'differential' &&
          a.source.kind === 'mirror' &&
          !a.source.useMultipleRangeRequest
      )
  )
  assert.equal(attempts[count].source.kind, 'direct')
  assert.ok(attempts.slice(count).every((a) => a.mode === 'full'))
  assert.deepEqual(
    attempts.slice(count + 1).map((a) => a.source.url),
    attempts.slice(0, count).map((a) => a.source.url)
  )
})

test('a trickling full download switches source even though its progress never stalls', async (t) => {
  const f = await fixture(t)
  const calls: string[] = [],
    logs: string[] = []
  const download = f.driver.download.bind(f.driver)
  f.driver.download = async (release, source, signal, progress, mode) => {
    calls.push(`${source.kind}:${mode}`)
    if (mode === 'differential') throw new DifferentialUnavailableError('no old installer')
    if (source.kind !== 'direct') return download(release, source, signal, progress, mode)
    return new Promise<string>((_resolve, reject) => {
      let bytes = 0
      const timer = setInterval(() => progress(++bytes, 5_000_000), 5)
      signal.addEventListener(
        'abort',
        () => {
          clearInterval(timer)
          reject(signal.reason)
        },
        { once: true }
      )
    })
  }
  const updater = new SoftwareUpdater({
    ...f.options,
    slowWindowMs: 80,
    minimumBytesPerSecond: 10_000,
    sourceIdleTimeoutMs: 1000,
    log: (message) => logs.push(message)
  })
  await updater.check()
  assert.equal((await updater.download()).status, 'ready')
  assert.deepEqual(calls, ['mirror:differential', 'direct:full', 'mirror:full'])
  assert.ok(logs.some((line) => line.includes('持续低速')))
})

test('repeated zero-byte progress cannot keep a dead source alive', async (t) => {
  const f = await fixture(t)
  const download = f.driver.download.bind(f.driver)
  let attempts = 0
  f.driver.download = async (release, source, signal, progress, mode) => {
    if (++attempts > 1) return download(release, source, signal, progress, mode)
    return new Promise<string>((_resolve, reject) => {
      const timer = setInterval(() => progress(0, 5_000_000, 0), 5)
      signal.addEventListener(
        'abort',
        () => {
          clearInterval(timer)
          reject(signal.reason)
        },
        { once: true }
      )
    })
  }
  await f.updater.check()
  assert.equal((await f.updater.download()).status, 'ready')
  assert.equal(attempts, 2)
})

test('cancel stops all fallback attempts and permits retry; concurrent requests do not launch another download', async (t) => {
  const f = await fixture(t)
  await f.updater.check()
  f.modes['primary:installer'] = 'hang'
  const downloading = f.updater.download()
  await assert.rejects(f.updater.download(), /先检查/)
  while (!f.requests.includes('primary:installer'))
    await new Promise((resolve) => setTimeout(resolve, 5))
  f.updater.cancel()
  assert.equal((await downloading).status, 'available')
  assert.ok(!f.requests.includes('backup:installer'))
  delete f.modes['primary:installer']
  assert.equal((await f.updater.download()).status, 'ready')
})

test('installation is blocked while busy, takes the guard immediately and never installs a changed cache', async (t) => {
  const f = await fixture(t)
  await f.updater.check()
  await f.updater.download()
  f.busy(true)
  await assert.rejects(f.updater.install(), /等待/)
  assert.equal(f.installs(), 0)
  f.busy(false)
  await fs.writeFile(f.downloaded, 'modified after download')
  const installing = f.updater.install()
  assert.equal(f.updater.installing, true)
  assert.equal((await installing).status, 'error')
  assert.equal(f.installs(), 0)
  await assert.rejects(fs.access(f.downloaded))
  await f.updater.check()
  await f.updater.download()
  assert.equal((await f.updater.install()).status, 'installing')
  assert.equal(f.installs(), 1)
  await assert.rejects(f.updater.install(), /尚未准备/)
})

test('installer errors are reported, receipts survive restart and only the target UI marks completion', async (t) => {
  const f = await fixture(t)
  await f.updater.check()
  await f.updater.download()
  f.installationError(new Error('安装器无法启动'))
  assert.equal((await f.updater.install()).status, 'error')
  assert.match(f.updater.snapshot.message, /无法启动/)
  const old = new SoftwareUpdater(f.options)
  await old.previousResult()
  assert.equal(old.snapshot.status, 'error')
  await old.checkAtStartup()
  assert.equal(old.snapshot.status, 'error')
  assert.match(old.snapshot.message, /上次安装未完成/)
  const target = new SoftwareUpdater({ ...f.options, version: '2.4.0' })
  await target.uiReady()
  assert.equal(
    JSON.parse(await fs.readFile(path.join(f.options.stateRoot, 'installer-result.json'), 'utf8'))
      .status,
    'completed'
  )
})

test('publisher signs a standard release without a baseline and refuses altered or overwritten installers', async (t) => {
  const f = await fixture(t)
  const directory = path.join(f.dir, 'build'),
    output = path.join(f.dir, 'publish')
  await fs.mkdir(directory)
  await fs.writeFile(path.join(directory, installerName('2.4.0')), payload)
  await fs.writeFile(path.join(directory, installerName('2.4.0') + '.blockmap'), 'blockmap')
  await fs.writeFile(path.join(directory, 'latest.yml'), metadata())
  const options = {
    directory,
    output,
    privateKey,
    publicKey,
    notes: { version: '2.4.0', notes: ['跨版本更新'] }
  }
  const result = await buildRelease(options)
  assert.equal(result.files.filter((name) => name.endsWith('.exe')).length, 1)
  assert.ok(!result.files.some((name) => name.endsWith('.zip')))
  assert.equal(
    await hashFile(path.join(output, installerName('2.4.0'))),
    await hashFile(path.join(directory, installerName('2.4.0')))
  )
  const release = verifyRelease(
    await fs.readFile(path.join(output, 'latest.yml')),
    await fs.readFile(path.join(output, 'latest.yml.sig'), 'utf8'),
    publicKey
  )
  assert.equal(release.version, '2.4.0')
  await buildRelease(options)
  await assert.rejects(
    buildRelease({ ...options, notes: { version: '2.4.0', notes: ['changed'] } }),
    /覆盖/
  )
  await fs.writeFile(path.join(directory, installerName('2.4.0')), 'changed binary')
  await assert.rejects(buildRelease(options), /不一致/)
})

test('concurrent check calls share the in-flight promise and resolve to the final state', async (t) => {
  const f = await fixture(t)
  const [first, second] = await Promise.all([f.updater.check(), f.updater.check()])
  assert.equal(first.status, 'available')
  assert.equal(second.status, 'available')
  assert.equal(first.release?.version, '2.4.0')
  assert.equal(second.release?.version, '2.4.0')
})

test('probeSources reorders mirrors so the fastest source is attempted first', async (t) => {
  const f = await fixture(t)
  const attempted: string[] = []
  const originalDownload = f.driver.download.bind(f.driver)
  f.driver.probeSources = async (_release, sources) => {
    const mirrors = sources.filter((s) => s.kind === 'mirror').reverse()
    const rest = sources.filter((s) => s.kind !== 'mirror')
    return [...mirrors, ...rest]
  }
  f.driver.download = async (release, source, signal, progress, mode) => {
    attempted.push(`${source.name}:${mode}`)
    return originalDownload(release, source, signal, progress, mode)
  }
  await f.updater.check()
  assert.equal((await f.updater.download()).status, 'ready')
  assert.equal(attempted.length, 1)
  assert.ok(attempted[0].includes('国内备用源'))
  assert.ok(f.changes.some((s) => s.message.includes('测速')))
})

test('cancelling during source speed probe stops immediately without starting download', async (t) => {
  const f = await fixture(t)
  let downloadCalled = false
  let probeStarted!: () => void
  const started = new Promise<void>((resolve) => {
    probeStarted = resolve
  })
  f.driver.probeSources = (_release, _sources, signal) =>
    new Promise((_resolve, reject) => {
      probeStarted()
      signal.addEventListener('abort', () => reject(signal.reason), { once: true })
    })
  f.driver.download = async () => {
    downloadCalled = true
    return f.downloaded
  }
  await f.updater.check()
  const downloading = f.updater.download()
  await started
  f.updater.cancel()
  assert.equal((await downloading).status, 'available')
  assert.equal(downloadCalled, false)
})

test('adaptive slow threshold switches away from ~120 KB/s when another mirror remains, but allows the final mirror', async (t) => {
  const f = await fixture(t)
  const attempted: string[] = []
  const logs: string[] = []
  f.driver.download = async (_release, source, signal, progress, mode) => {
    attempted.push(`${source.name}:${mode}`)
    if (mode === 'differential') throw new DifferentialUnavailableError('no baseline')
    return new Promise<string>((resolve, reject) => {
      let bytes = 0
      const step = 12 * 1024
      const timer = setInterval(() => {
        bytes += step
        progress(bytes, 5_000_000, step)
        if (source.name.includes('国内备用源') && bytes >= step * 3) {
          clearInterval(timer)
          fs.writeFile(f.downloaded, payload).then(() => resolve(f.downloaded), reject)
        }
      }, 100)
      signal.addEventListener(
        'abort',
        () => {
          clearInterval(timer)
          reject(signal.reason)
        },
        { once: true }
      )
    })
  }
  const updater = new SoftwareUpdater({
    ...f.options,
    config: {
      publicKey,
      github: f.options.config.github,
      manifestUrls: []
    },
    slowWindowMs: 220,
    sourceIdleTimeoutMs: 1000,
    log: (message) => logs.push(message)
  })
  await updater.check()
  assert.equal((await updater.download()).status, 'ready')
  assert.equal(attempted.length, 3)
  assert.ok(attempted[1].includes('国内主源') && attempted[1].endsWith(':full'))
  assert.ok(attempted[2].includes('国内备用源') && attempted[2].endsWith(':full'))
  assert.ok(logs.some((line) => line.includes('持续低速')))
})
