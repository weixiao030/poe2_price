import { spawn, type ChildProcessWithoutNullStreams } from 'node:child_process'
import fs from 'node:fs/promises'
import path from 'node:path'
import crypto from 'node:crypto'
import { appendTail } from './policy'
import { prepareRuntime } from './runtime'
import { OperationOutput } from './operation-output'
import {
  createStreamTextDecoder,
  discoverPowerShellHosts,
  formatPowerShellHostError,
  isPowerShellHostStartupError,
  resolveWritableTempDir,
  sanitizeWorkerEnv
} from './powershell-host'
import type { Poe1PriceNotice, Poe2PriceNotice, TabletLayerStatus } from '../shared/operation-outcome'

export interface WorkerResult {
  stdout: string
  stderr: string
  exitCode: number
  poe1PriceNotice?: Poe1PriceNotice
  poe2PriceNotice?: Poe2PriceNotice
  tabletAffixes?: TabletLayerStatus
  wholeTablets?: TabletLayerStatus
  languageMode?: 'localization'
}
export const workers = new Set<ChildProcessWithoutNullStreams>()
let preferredPowerShellHost: string | null = null

export async function stopTree(child: ChildProcessWithoutNullStreams): Promise<boolean> {
  if (!child.pid || child.exitCode !== null) return false
  const killed = await new Promise<boolean>((resolve) => {
    const killer = spawn(
      path.join(process.env.SystemRoot || 'C:\\Windows', 'System32/taskkill.exe'),
      ['/PID', String(child.pid), '/T', '/F'],
      { windowsHide: true }
    )
    killer.once('error', () => resolve(false))
    killer.once('close', (code) => resolve(code === 0))
  })
  if (!killed && child.exitCode === null) {
    try {
      return child.kill()
    } catch {
      return false
    }
  }
  return killed
}

function runWorkerHost(
  hostPath: string,
  root: string,
  requestPath: string,
  env: NodeJS.ProcessEnv,
  onData: (stream: 'stdout' | 'stderr', message: string) => void,
  onSpawn: (child: ChildProcessWithoutNullStreams) => void,
  timeout: number
): Promise<{ result: WorkerResult; startupError: boolean; spawnError?: unknown }> {
  return new Promise((resolve) => {
    const child = spawn(
      hostPath,
      [
        '-NoLogo',
        '-NoProfile',
        '-NonInteractive',
        '-ExecutionPolicy',
        'Bypass',
        '-File',
        path.join(root, 'worker.ps1'),
        '-RequestPath',
        requestPath
      ],
      {
        cwd: root,
        windowsHide: true,
        env
      }
    )
    workers.add(child)
    onSpawn(child)
    let stdout = '',
      stderr = '',
      bufferedStderr = '',
      timedOut = false,
      settled = false
    let graceTimer: ReturnType<typeof setTimeout> | undefined
    const decoders = {
      stdout: createStreamTextDecoder(),
      stderr: createStreamTextDecoder()
    }
    const operationOutput = new OperationOutput()
    const send = (stream: 'stdout' | 'stderr', data: string) => {
      if (!data) return
      if (stream === 'stdout') {
        if (bufferedStderr) {
          onData('stderr', bufferedStderr)
          bufferedStderr = ''
        }
        operationOutput.write(data)
        stdout = appendTail(stdout, data)
        onData('stdout', data)
        return
      }
      stderr = appendTail(stderr, data)
      if (!stdout) {
        bufferedStderr = appendTail(bufferedStderr, data)
      } else {
        onData('stderr', data)
      }
    }
    const finish = (code: number | null, spawnError?: unknown) => {
      if (settled) return
      settled = true
      clearTimeout(timer)
      clearTimeout(graceTimer)
      workers.delete(child)
      send('stdout', decoders.stdout.end())
      send('stderr', decoders.stderr.end())
      if (timedOut) {
        const msg = '\n后台任务超时，已请求终止子进程树。'
        stderr = appendTail(stderr, msg)
        if (stdout) onData('stderr', msg)
        else bufferedStderr = appendTail(bufferedStderr, msg)
      }
      if (spawnError && !stderr) {
        stderr = spawnError instanceof Error ? spawnError.message : String(spawnError)
      }
      operationOutput.end()
      const exitCode = timedOut ? 124 : (code ?? 1)
      const startupError =
        !timedOut && isPowerShellHostStartupError(exitCode, stdout, stderr, spawnError)
      if (bufferedStderr && !startupError) {
        onData('stderr', bufferedStderr)
        bufferedStderr = ''
      }
      resolve({
        startupError,
        spawnError,
        result: {
          stdout,
          stderr,
          exitCode,
          poe1PriceNotice: operationOutput.poe1PriceNotice,
          poe2PriceNotice: operationOutput.poe2PriceNotice,
          tabletAffixes: operationOutput.tabletAffixes,
          wholeTablets: operationOutput.wholeTablets,
          languageMode: operationOutput.languageMode
        }
      })
    }
    const armGrace = (code: number | null) => {
      if (settled || graceTimer) return
      graceTimer = setTimeout(() => {
        child.stdout.destroy()
        child.stderr.destroy()
        finish(code)
      }, 5000)
    }
    child.stdout.on('data', (chunk: Buffer) => send('stdout', decoders.stdout.write(chunk)))
    child.stderr.on('data', (chunk: Buffer) => send('stderr', decoders.stderr.write(chunk)))
    const timer = setTimeout(() => {
      timedOut = true
      void stopTree(child).finally(() => armGrace(124))
    }, timeout)
    child.once('error', (error) => finish(1, error))
    child.once('exit', (code) => armGrace(code))
    child.once('close', (code) => finish(code))
  })
}

export async function worker(
  payload: Record<string, unknown>,
  onData: (stream: 'stdout' | 'stderr', message: string) => void = () => {},
  onSpawn: (child: ChildProcessWithoutNullStreams) => void = () => {},
  timeout = 120_000
): Promise<WorkerResult> {
  const root = await prepareRuntime()
  const tempDir = resolveWritableTempDir(root)
  const requestPath = path.join(tempDir, `poe-${crypto.randomUUID()}.json`)
  await fs.writeFile(requestPath, JSON.stringify(payload), { mode: 0o600 })
  try {
    const hosts = discoverPowerShellHosts({ preferredHost: preferredPowerShellHost })
    const env = sanitizeWorkerEnv(tempDir)
    let lastAttempt: { result: WorkerResult; startupError: boolean; spawnError?: unknown } | undefined
    let diagnosticAttempt:
      | { result: WorkerResult; startupError: boolean; spawnError?: unknown }
      | undefined
    for (const host of hosts) {
      const attempt = await runWorkerHost(host, root, requestPath, env, onData, onSpawn, timeout)
      lastAttempt = attempt
      if (!attempt.startupError) {
        preferredPowerShellHost = host
        return attempt.result
      }
      if (attempt.result.stderr.trim()) diagnosticAttempt = attempt
      if (preferredPowerShellHost === host) preferredPowerShellHost = null
    }
    const finalResult = (diagnosticAttempt ?? lastAttempt)!.result
    const friendly = formatPowerShellHostError(finalResult.stderr)
    onData('stderr', friendly + '\n')
    return { ...finalResult, stderr: friendly }
  } finally {
    await fs.unlink(requestPath).catch(() => {})
  }
}
export async function query<T>(payload: Record<string, unknown>): Promise<T> {
  const result = await worker(payload)
  if (result.exitCode !== 0)
    throw new Error(result.stderr || result.stdout || `后台退出码 ${result.exitCode}`)
  const line = result.stdout.split(/\r?\n/).find((line) => line.startsWith('__POE_RESULT__'))
  if (!line) throw new Error('后台没有返回有效数据')
  return JSON.parse(line.slice('__POE_RESULT__'.length)) as T
}
