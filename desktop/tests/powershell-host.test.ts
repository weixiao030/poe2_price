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
  isConstrainedLanguageError,
  isPowerShellHostStartupError,
  isSystemRootPath,
  looksLikeUtf16Le,
  resolveWritableTempDir,
  sanitizeWorkerEnv
} from '../src/main/powershell-host'

const NETFX_ZH_ERROR =
  '未安装 .NET Framework 版本 v4.0.30319。Windows PowerShell 版本 3 需要此版本的 .NET Framework。'

const CONSTRAINED_ZH_ERROR =
  'New-Object : 无法创建类型。在此语言模式下仅支持核心类型。\r\n' +
  '所在位置 C:\\Users\\Dante\\AppData\\Roaming\\poe-price-patch-desktop\\engine\\worker.ps1:3 字符: 29\r\n' +
  '+ [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)\r\n' +
  '    + CategoryInfo          : PermissionDenied: (:) [New-Object], PSNotSupportedException\r\n' +
  '    + FullyQualifiedErrorId : CannotCreateTypeConstrainedLanguage,Microsoft.PowerShell.Commands.NewObjectCommand'

const CONSTRAINED_ZH_ERROR_GBK = Buffer.from(
  '4E65772D4F626A656374203A20CEDEB7A8B4B4BDA8C0E0D0CDA1A3D4DAB4CBD3EFD1D4C4A3CABDCFC2BDF6D6A7B3D6BACBD0C4C0E0D0CDA1A30D0A' +
    'CBF9D4DACEBBD6C320433A5C55736572735C44616E74655C417070446174615C526F616D696E675C706F652D70726963652D70617463682D6465736B746F705C656E67696E655C776F726B65722E7073313A3320D7D6B7FB3A2032390D0A' +
    '2B205B436F6E736F6C655D3A3A4F7574707574456E636F64696E67203D204E65772D4F626A6563742053797374656D2E546578742E55544638456E636F64696E67282466616C7365290D0A' +
    '202020202B2043617465676F7279496E666F202020202020202020203A205065726D697373696F6E44656E6965643A20283A29205B4E65772D4F626A6563745D2C2050534E6F74537570706F72746564457863657074696F6E0D0A' +
    '202020202B2046756C6C795175616C69666965644572726F724964203A2043616E6E6F7443726561746554797065436F6E73747261696E65644C616E67756167652C4D6963726F736F66742E506F7765725368656C6C2E436F6D6D616E64732E4E65774F626A656374436F6D6D616E64',
  'hex'
)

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

test('decodes GBK/CP936 pre-UTF8 PowerShell errors without garbled Chinese (single, split, and ASCII-prefixed)', () => {
  assert.equal(looksLikeUtf16Le(CONSTRAINED_ZH_ERROR_GBK), false)
  assert.equal(decodeProcessText(CONSTRAINED_ZH_ERROR_GBK), CONSTRAINED_ZH_ERROR)

  for (const step of [1, 5, 7, 19]) {
    const streamDecoder = createStreamTextDecoder()
    let combined = ''
    for (let i = 0; i < CONSTRAINED_ZH_ERROR_GBK.length; i += step) {
      combined += streamDecoder.write(CONSTRAINED_ZH_ERROR_GBK.subarray(i, i + step))
    }
    combined += streamDecoder.end()
    assert.equal(combined, CONSTRAINED_ZH_ERROR, `failed at chunk size ${step}`)
  }

  // Pure ASCII line followed by GBK Chinese line must still detect GB18030 on the first non-ASCII line.
  const asciiPrefix = Buffer.from('PowerShell startup diagnostic:\r\n', 'ascii')
  const streamDecoder = createStreamTextDecoder()
  let combined = streamDecoder.write(asciiPrefix)
  combined += streamDecoder.write(CONSTRAINED_ZH_ERROR_GBK)
  combined += streamDecoder.end()
  assert.equal(combined, 'PowerShell startup diagnostic:\r\n' + CONSTRAINED_ZH_ERROR)
})

test('detects PowerShell ConstrainedLanguage errors and formats actionable Chinese guidance', () => {
  assert.equal(isConstrainedLanguageError(CONSTRAINED_ZH_ERROR), true)
  assert.equal(
    isConstrainedLanguageError(
      'Cannot invoke method. Method invocation is supported only on core types in this language mode.'
    ),
    true
  )
  assert.equal(isConstrainedLanguageError('请选择直接包含 Content.ggpk 的游戏根目录。'), false)

  assert.equal(isPowerShellHostStartupError(1, '', CONSTRAINED_ZH_ERROR), true)
  assert.equal(isPowerShellHostStartupError(1, 'already started\n', CONSTRAINED_ZH_ERROR), false)
  assert.equal(isPowerShellHostStartupError(0, '', CONSTRAINED_ZH_ERROR), false)

  const formatted = formatPowerShellHostError(CONSTRAINED_ZH_ERROR)
  assert.match(formatted, /受限语言模式/)
  assert.match(formatted, /ConstrainedLanguage/)
  assert.match(formatted, /智能应用控制/)
  assert.match(formatted, /__PSLockdownPolicy/)
  assert.match(formatted, /AppLocker/)
  assert.ok(formatted.includes('无法创建类型。在此语言模式下仅支持核心类型。'))
  assert.ok(!formatted.includes('\ufffd'))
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
