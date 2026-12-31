import { test } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'
import {
  createStreamTextDecoder,
  decodeProcessText,
  discoverPowerShellHosts,
  formatPowerShellHostError,
  isPowerShellHostStartupError,
  isSystemRootPath,
  looksLikeUtf16Le,
  resolveWritableTempDir,
  sanitizeWorkerEnv
} from '../src/main/powershell-host'

const NETFX_ZH_ERROR =
  '未安装 .NET Framework 版本 v4.0.30319。Windows PowerShell 版本 3 需要此版本的 .NET Framework。'

test('decodes raw UTF-16LE PowerShell .NET Framework error without BOM (single and split chunks)', () => {
  const raw = Buffer.from(NETFX_ZH_ERROR, 'utf16le')
  assert.equal(looksLikeUtf16Le(raw), true)
  assert.equal(decodeProcessText(raw), NETFX_ZH_ERROR)

  const withBom = Buffer.concat([Buffer.from([0xff, 0xfe]), raw])
  assert.equal(looksLikeUtf16Le(withBom), true)
  assert.equal(decodeProcessText(withBom), NETFX_ZH_ERROR)

  const streamDecoder = createStreamTextDecoder()
  let combined = ''
  for (let i = 0; i < raw.length; i += 7) {
    combined += streamDecoder.write(raw.subarray(i, i + 7))
  }
  combined += streamDecoder.end()
  assert.equal(combined, NETFX_ZH_ERROR)
})

test('preserves normal UTF-8 Chinese streaming without misdetecting UTF-16LE', () => {
  const text = '正在校验客户端和运行环境…\n__POE_RESULT__{"ok":true}\n'
  const raw = Buffer.from(text, 'utf8')
  assert.equal(looksLikeUtf16Le(raw), false)
  assert.equal(decodeProcessText(raw), text)

  const streamDecoder = createStreamTextDecoder()
  let combined = ''
  for (let i = 0; i < raw.length; i += 5) {
    combined += streamDecoder.write(raw.subarray(i, i + 5))
  }
  combined += streamDecoder.end()
  assert.equal(combined, text)
})

test('detects PowerShell CLR host startup failures and formats actionable Chinese guidance', () => {
  assert.equal(isPowerShellHostStartupError(1, '', NETFX_ZH_ERROR), true)
  assert.equal(
    isPowerShellHostStartupError(
      -2146232576,
      '',
      'The .NET Framework version v4.0.30319 is not installed. Windows PowerShell version 3 requires this version of the .NET Framework.'
    ),
    true
  )
  assert.equal(isPowerShellHostStartupError(1, '', '', new Error('ENOENT')), true)
  // Normal script failure or non-empty stdout must not trigger host fallback.
  assert.equal(isPowerShellHostStartupError(1, '', '请选择直接包含 Content.ggpk 的游戏根目录。'), false)
  assert.equal(isPowerShellHostStartupError(1, 'already started\n', NETFX_ZH_ERROR), false)
  assert.equal(isPowerShellHostStartupError(0, '', NETFX_ZH_ERROR), false)

  const formatted = formatPowerShellHostError(NETFX_ZH_ERROR)
  assert.match(formatted, /\.NET Framework 4\.8/)
  assert.match(formatted, /PowerShell 7/)
  assert.ok(formatted.includes(NETFX_ZH_ERROR))
  assert.ok(!formatted.includes('\u0000'))
})

test('resolveWritableTempDir avoids C:\\Windows\\Temp and falls back to writable user directory', async () => {
  const scratch = await fs.mkdtemp(path.join(os.tmpdir(), 'poe-pshost-'))
  try {
    const fallbackRoot = path.join(scratch, 'engine')
    const winEnv = { SystemRoot: 'C:\\Windows', windir: 'C:\\Windows' }
    assert.equal(isSystemRootPath('C:\\WINDOWS\\TEMP', winEnv, 'win32'), true)
    assert.equal(isSystemRootPath('C:\\Windows\\Temp\\nested', winEnv, 'win32'), true)
    assert.equal(isSystemRootPath(fallbackRoot, winEnv, 'win32'), false)

    const resolved = resolveWritableTempDir(fallbackRoot, {
      candidates: ['C:\\WINDOWS\\TEMP', path.join(scratch, 'missing-dir')],
      env: winEnv,
      platform: 'win32'
    })
    assert.equal(resolved, path.join(scratch, 'missing-dir'))
    const stat = await fs.stat(resolved)
    assert.equal(stat.isDirectory(), true)

    const onlySysRoot = resolveWritableTempDir(fallbackRoot, {
      candidates: ['C:\\WINDOWS\\TEMP'],
      env: winEnv,
      platform: 'win32'
    })
    assert.equal(onlySysRoot, path.join(fallbackRoot, 'tmp'))
  } finally {
    await fs.rm(scratch, { recursive: true, force: true })
  }
})

test('sanitizeWorkerEnv strips COMPLUS CLR overrides and normalizes TEMP/TMP', () => {
  const env = sanitizeWorkerEnv('D:\\UserTemp', {
    TEMP: 'C:\\WINDOWS\\TEMP',
    tmp: 'C:\\WINDOWS\\TEMP',
    COMPLUS_Version: 'v2.0.50727',
    complus_installroot: 'C:\\broken',
    COMPLUS_OnlyUseLatestCLR: '0',
    PATH: 'C:\\Windows\\System32'
  })
  assert.equal(env.TEMP, 'D:\\UserTemp')
  assert.equal(env.TMP, 'D:\\UserTemp')
  assert.equal(env.tmp, undefined)
  assert.equal(env.COMPLUS_Version, undefined)
  assert.equal(env.complus_installroot, undefined)
  assert.equal(env.COMPLUS_OnlyUseLatestCLR, undefined)
  assert.equal(env.PATH, 'C:\\Windows\\System32')
  assert.equal(env.PYTHONUTF8, '1')
  assert.equal(env.PYTHONUNBUFFERED, '1')
})

test('discoverPowerShellHosts orders primary, pwsh 7, and SysWOW64 fallback with deduplication', () => {
  const existing = new Set([
    'c:\\program files\\powershell\\7\\pwsh.exe',
    'c:\\windows\\syswow64\\windowspowershell\\v1.0\\powershell.exe'
  ])
  const hosts = discoverPowerShellHosts({
    env: {
      SystemRoot: 'C:\\Windows',
      ProgramFiles: 'C:\\Program Files',
      PATH: 'C:\\Program Files\\PowerShell\\7;C:\\Windows\\System32'
    },
    exists: (p) => existing.has(p.toLowerCase())
  })
  assert.deepEqual(hosts, [
    'C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe',
    'C:\\Program Files\\PowerShell\\7\\pwsh.exe',
    'C:\\Windows\\SysWOW64\\WindowsPowerShell\\v1.0\\powershell.exe'
  ])

  const withPreferred = discoverPowerShellHosts({
    env: { SystemRoot: 'C:\\Windows', ProgramFiles: 'C:\\Program Files' },
    exists: (p) => existing.has(p.toLowerCase()),
    preferredHost: 'C:\\Program Files\\PowerShell\\7\\pwsh.exe'
  })
  assert.equal(withPreferred[0], 'C:\\Program Files\\PowerShell\\7\\pwsh.exe')
  assert.equal(withPreferred.length, 3)
})
