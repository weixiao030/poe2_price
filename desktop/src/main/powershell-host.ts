import fsSync, { realpathSync } from 'node:fs'
import path from 'node:path'
import os from 'node:os'
import crypto from 'node:crypto'
import { StringDecoder } from 'node:string_decoder'

const CLR_OVERRIDE_ENV_KEYS = new Set([
  'COMPLUS_VERSION',
  'COMPLUS_DEFAULTVERSION',
  'COMPLUS_INSTALLROOT',
  'COMPLUS_ONLYUSELATESTCLR'
])

export function looksLikeUtf16Le(buffer: Buffer): boolean {
  if (buffer.length >= 2 && buffer[0] === 0xff && buffer[1] === 0xfe) return true
  if (buffer.length < 4) return false
  const sampleLen = Math.min(buffer.length, 512)
  let oddNuls = 0
  let evenNuls = 0
  for (let i = 0; i < sampleLen; i++) {
    if (buffer[i] === 0) {
      if ((i & 1) === 1) oddNuls++
      else evenNuls++
    }
  }
  return oddNuls >= 3 && oddNuls > evenNuls * 2
}

export function decodeProcessText(buffer: Buffer): string {
  if (!buffer.length) return ''
  if (looksLikeUtf16Le(buffer)) {
    const start = buffer.length >= 2 && buffer[0] === 0xff && buffer[1] === 0xfe ? 2 : 0
    const evenLength = buffer.length - ((buffer.length - start) % 2)
    return buffer.subarray(start, evenLength).toString('utf16le').replace(/\u0000/g, '')
  }
  return buffer.toString('utf8').replace(/^\ufeff/, '')
}

export interface StreamTextDecoder {
  write(chunk: Buffer): string
  end(): string
}

export function createStreamTextDecoder(): StreamTextDecoder {
  let encoding: 'utf8' | 'utf16le' | null = null
  let decoder: StringDecoder | null = null
  let pending: Buffer[] = []
  let pendingBytes = 0

  const flushPending = (force: boolean): string => {
    if (!pendingBytes) return ''
    const combined = pending.length === 1 ? pending[0] : Buffer.concat(pending, pendingBytes)
    if (!force && !looksLikeUtf16Le(combined) && combined.length < 32 && !combined.includes(0x0a)) {
      return ''
    }
    pending = []
    pendingBytes = 0
    if (looksLikeUtf16Le(combined)) {
      encoding = 'utf16le'
      decoder = new StringDecoder('utf16le')
      const start = combined.length >= 2 && combined[0] === 0xff && combined[1] === 0xfe ? 2 : 0
      return decoder.write(combined.subarray(start)).replace(/\u0000/g, '')
    }
    encoding = 'utf8'
    decoder = new StringDecoder('utf8')
    return decoder.write(combined).replace(/^\ufeff/, '')
  }

  return {
    write(chunk: Buffer): string {
      if (!chunk.length) return ''
      if (!encoding) {
        pending.push(chunk)
        pendingBytes += chunk.length
        return flushPending(false)
      }
      const text = decoder!.write(chunk)
      return encoding === 'utf16le' ? text.replace(/\u0000/g, '') : text
    },
    end(): string {
      if (!encoding) {
        const text = flushPending(true)
        if (!decoder) return text
        const tail = decoder.end()
        return text + (encoding === 'utf16le' ? tail.replace(/\u0000/g, '') : tail)
      }
      const tail = decoder!.end()
      return encoding === 'utf16le' ? tail.replace(/\u0000/g, '') : tail
    }
  }
}

export function normalizeWinLongPath(dir: string): string {
  if (process.platform === 'win32' && dir.includes('~')) {
    try {
      return realpathSync.native(dir)
    } catch {
      return dir
    }
  }
  return dir
}

export function isSystemRootPath(
  dir: string,
  env: NodeJS.ProcessEnv = process.env,
  platform: NodeJS.Platform = process.platform
): boolean {
  if (platform !== 'win32' || !dir) return false
  const sysRoot = (env.SystemRoot || env.windir || 'C:\\Windows')
    .trim()
    .replace(/[\\/]+$/, '')
    .toLowerCase()
  const normalized = path.win32.resolve(dir).replace(/[\\/]+$/, '').toLowerCase()
  return normalized === sysRoot || normalized.startsWith(`${sysRoot}\\`)
}

export function isUsableTempDir(
  dir: string,
  options: { rejectSystemRoot?: boolean; env?: NodeJS.ProcessEnv; platform?: NodeJS.Platform } = {}
): boolean {
  if (!dir) return false
  if (options.rejectSystemRoot && isSystemRootPath(dir, options.env, options.platform)) {
    return false
  }
  try {
    fsSync.mkdirSync(dir, { recursive: true })
    const probe = path.join(dir, `.poe-tmp-probe-${process.pid}-${crypto.randomUUID()}.tmp`)
    try {
      fsSync.writeFileSync(probe, 'ok', 'utf8')
      return fsSync.readFileSync(probe, 'utf8') === 'ok'
    } finally {
      try {
        fsSync.unlinkSync(probe)
      } catch {
        // Ignore probe cleanup errors.
      }
    }
  } catch {
    return false
  }
}

export function resolveWritableTempDir(
  fallbackRoot?: string,
  options: {
    candidates?: string[]
    env?: NodeJS.ProcessEnv
    platform?: NodeJS.Platform
  } = {}
): string {
  const env = options.env ?? process.env
  const platform = options.platform ?? process.platform
  const candidates: string[] = []
  if (options.candidates) {
    candidates.push(...options.candidates)
  } else {
    candidates.push(os.tmpdir())
    const localAppData =
      env.LOCALAPPDATA || (platform === 'win32' ? path.join(os.homedir(), 'AppData', 'Local') : '')
    if (localAppData) candidates.push(path.join(localAppData, 'Temp'))
  }
  if (fallbackRoot) candidates.push(path.join(fallbackRoot, 'tmp'))

  const seen = new Set<string>()
  const normalizedCandidates: string[] = []
  for (const raw of candidates) {
    if (!raw) continue
    const normalized = normalizeWinLongPath(raw)
    const key = platform === 'win32' ? normalized.toLowerCase() : normalized
    if (seen.has(key)) continue
    seen.add(key)
    normalizedCandidates.push(normalized)
  }

  for (const dir of normalizedCandidates) {
    if (isUsableTempDir(dir, { rejectSystemRoot: true, env, platform })) return dir
  }
  for (const dir of normalizedCandidates) {
    if (isUsableTempDir(dir, { rejectSystemRoot: false, env, platform })) return dir
  }
  return normalizedCandidates[0] || os.tmpdir()
}

export function sanitizeWorkerEnv(
  tempDir: string,
  baseEnv: NodeJS.ProcessEnv = process.env
): NodeJS.ProcessEnv {
  const env: NodeJS.ProcessEnv = {}
  for (const [key, value] of Object.entries(baseEnv)) {
    const upper = key.toUpperCase()
    if (upper === 'TEMP' || upper === 'TMP') continue
    if (CLR_OVERRIDE_ENV_KEYS.has(upper)) continue
    env[key] = value
  }
  env.TEMP = tempDir
  env.TMP = tempDir
  env.PYTHONUTF8 = '1'
  env.PYTHONUNBUFFERED = '1'
  return env
}

export function discoverPowerShellHosts(options: {
  env?: NodeJS.ProcessEnv
  exists?: (candidate: string) => boolean
  preferredHost?: string | null
} = {}): string[] {
  const env = options.env ?? process.env
  const exists = options.exists ?? ((candidate: string) => fsSync.existsSync(candidate))
  const sysRoot = env.SystemRoot || env.windir || 'C:\\Windows'
  const rawCandidates: string[] = []

  if (options.preferredHost) rawCandidates.push(options.preferredHost)

  const primary = path.win32.join(sysRoot, 'System32', 'WindowsPowerShell', 'v1.0', 'powershell.exe')
  rawCandidates.push(primary)

  const pwshCandidates = [
    env.ProgramFiles ? path.win32.join(env.ProgramFiles, 'PowerShell', '7', 'pwsh.exe') : '',
    env['ProgramFiles(x86)']
      ? path.win32.join(env['ProgramFiles(x86)'], 'PowerShell', '7', 'pwsh.exe')
      : '',
    env.LOCALAPPDATA
      ? path.win32.join(env.LOCALAPPDATA, 'Microsoft', 'WindowsApps', 'pwsh.exe')
      : ''
  ]
  const pathEnv = env.PATH || env.Path || ''
  for (const entry of pathEnv.split(';')) {
    const trimmed = entry.trim().replace(/^"|"$/g, '')
    if (trimmed) pwshCandidates.push(path.win32.join(trimmed, 'pwsh.exe'))
  }
  for (const candidate of pwshCandidates) {
    if (candidate && exists(candidate)) rawCandidates.push(candidate)
  }

  const wow64 = path.win32.join(sysRoot, 'SysWOW64', 'WindowsPowerShell', 'v1.0', 'powershell.exe')
  if (exists(wow64)) rawCandidates.push(wow64)

  const seen = new Set<string>()
  const unique: string[] = []
  for (const candidate of rawCandidates) {
    if (!candidate) continue
    const key = candidate.toLowerCase()
    if (seen.has(key)) continue
    seen.add(key)
    unique.push(candidate)
  }
  return unique
}

export function isPowerShellHostStartupError(
  exitCode: number,
  stdout: string,
  stderr: string,
  spawnError?: unknown
): boolean {
  if (spawnError) return true
  if (exitCode === 0) return false
  if (stdout.trim().length > 0) return false
  const text = stderr.trim()
  if (!text) return false
  if (
    /\.NET\s*Framework/i.test(text) &&
    /(?:v4\.0\.30319|PowerShell|未安装|not\s+installed|requires|需要)/i.test(text)
  ) {
    return true
  }
  if (
    /(?:mscoree|0x80131|CLR\s+error|Failed\s+to\s+initialize.*CLR|未能加载.*CLR|Internal\s+Windows\s+PowerShell\s+error|Loading\s+managed\s+Windows\s+PowerShell\s+failed)/i.test(
      text
    )
  ) {
    return true
  }
  return false
}

export function formatPowerShellHostError(stderr: string): string {
  const detail = stderr.replace(/\u0000/g, '').trim()
  if (/\.NET\s*Framework/i.test(detail) || /v4\.0\.30319/i.test(detail)) {
    return (
      '系统组件 Windows PowerShell 无法启动：当前电脑缺少或损坏了 .NET Framework 4.x 运行库（v4.0.30319）。' +
      '请先安装或修复 Microsoft .NET Framework 4.8（微软官方安装包），或安装 PowerShell 7 后重启本软件。' +
      (detail ? `\n原始报错：${detail}` : '')
    )
  }
  return (
    '系统组件 Windows PowerShell 启动失败，无法运行本地补丁引擎。' +
    '请检查系统 PowerShell / .NET Framework 4.8 组件是否完整，或安装 PowerShell 7 后重试。' +
    (detail ? `\n原始报错：${detail}` : '')
  )
}
