import { test } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import {
  assertReleaseVersionPolicy,
  nextReleaseVersion,
  normalizeReleaseVersion
} from '../src/shared/version-policy'
import { PATCH_VERSION_SCRIPTS } from '../scripts/bump-version'

const root = fileURLToPath(new URL('../', import.meta.url))
const repoRoot = path.dirname(root)
test('release metadata agrees and only the price engine is packaged', () => {
  const pkg = JSON.parse(fs.readFileSync(path.join(root, 'package.json'), 'utf8'))
  const lock = JSON.parse(fs.readFileSync(path.join(root, 'package-lock.json'), 'utf8'))
  assertReleaseVersionPolicy(pkg.version)
  assert.equal(
    JSON.parse(fs.readFileSync(path.join(root, 'resources/current-release.json'), 'utf8')).version,
    pkg.version
  )
  assert.equal(lock.version, pkg.version)
  assert.equal(lock.packages[''].version, pkg.version)
  for (const relative of PATCH_VERSION_SCRIPTS) {
    const content = fs.readFileSync(path.join(repoRoot, relative), 'utf8')
    const match = /\$script:PatchVersion\s*=\s*"v([^"]+)"/.exec(content)
    assert.equal(match?.[1], pkg.version, `${relative} version mismatch`)
  }
  assert.deepEqual(
    pkg.build.extraResources.map((entry: { to: string }) => entry.to),
    ['engine', 'icon.png', 'update-config.json', 'current-release.json']
  )
  assert.equal(pkg.scripts.build, 'npm run typecheck && electron-vite build')
  assert.deepEqual(pkg.build.win.target, [{ target: 'nsis', arch: ['x64'] }])
  assert.equal(pkg.build.win.executableName, '物价补丁')
  assert.equal(pkg.build.artifactName, 'POE-Price-Patch-${version}-${arch}-Setup.${ext}')
  assert.equal(pkg.build.portable, undefined)
  assert.equal(pkg.build.nsis.include, 'resources/installer.nsh')
  const nshBytes = fs.readFileSync(path.join(root, 'resources/installer.nsh'))
  assert.deepEqual([...nshBytes.subarray(0, 3)], [0xef, 0xbb, 0xbf], 'installer.nsh must have UTF-8 BOM for NSIS Unicode')
  const nshText = nshBytes.toString('utf8')
  for (const hook of [
    'customCheckAppRunning',
    'customInstall',
    'customUnInstallCheck',
    'customUnInstallCheckCurrentUser',
    'customRemoveFiles'
  ]) {
    assert.ok(nshText.includes(`!macro ${hook}`), `installer.nsh missing ${hook}`)
  }
  const updateConfig = JSON.parse(
    fs.readFileSync(path.join(root, 'resources/update-config.json'), 'utf8')
  )
  assert.deepEqual(updateConfig.manifestUrls, [])
  assert.equal(updateConfig.github?.repository, 'weixiao030/poe2_price')
  assert.ok(!String(pkg.build.publish?.url ?? '').includes('zos.ctyun.cn'))
})

test('version policy enforces 10-patch rollover from 1.2.0 onward', () => {
  assert.equal(normalizeReleaseVersion('1.2'), '1.2.0')
  assert.equal(normalizeReleaseVersion('v1.2.0'), '1.2.0')
  assert.equal(normalizeReleaseVersion('1.2.9'), '1.2.9')
  assert.equal(normalizeReleaseVersion('1.2.10'), '1.3.0')
  assert.equal(normalizeReleaseVersion('1.2.11'), '1.3.1')
  assert.equal(normalizeReleaseVersion('1.9.10'), '1.10.0')
  assert.equal(normalizeReleaseVersion('2.0.10'), '2.1.0')
  assert.equal(nextReleaseVersion('1.2.0'), '1.2.1')
  assert.equal(nextReleaseVersion('1.2.8'), '1.2.9')
  assert.equal(nextReleaseVersion('1.2.9'), '1.3.0')
  assert.equal(nextReleaseVersion('1.3.9'), '1.4.0')
  assert.equal(nextReleaseVersion('1.2.4', 'minor'), '1.3.0')
  assert.equal(nextReleaseVersion('1.2.4', 'major'), '2.0.0')
  for (const valid of ['1.0.25', '1.1.25', '1.2.0', '1.2.9', '1.3.0', '2.0.9']) {
    assert.doesNotThrow(() => assertReleaseVersionPolicy(valid))
  }
  for (const invalid of ['1.2.10', '1.2.15', '1.3.10', '2.0.10', '1.2', '1.2.0-beta.1']) {
    assert.throws(() => assertReleaseVersionPolicy(invalid))
  }
})
