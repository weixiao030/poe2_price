import { spawn, type ChildProcessWithoutNullStreams } from 'node:child_process'
import { StringDecoder } from 'node:string_decoder'
import { realpathSync } from 'node:fs'
import fs from 'node:fs/promises'
import path from 'node:path'
import os from 'node:os'
import crypto from 'node:crypto'
import { appendTail } from './policy'
import { prepareRuntime } from './runtime'
import { OperationOutput } from './operation-output'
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
function resolveTempDir(): string {
  const dir = os.tmpdir()
  if (process.platform === 'win32' && dir.includes('~')) {
    try {
      return realpathSync.native(dir)
    } catch {
      return dir
    }
  }
  return dir
}
function workerEnv(tempDir: string): NodeJS.ProcessEnv {
  const env: NodeJS.ProcessEnv = {}
  for (const [key, value] of Object.entries(process.env)) {
    if (key.toUpperCase() === 'TEMP' || key.toUpperCase() === 'TMP') continue
    env[key] = value
  }
  env.TEMP = tempDir
  env.TMP = tempDir
  env.PYTHONUTF8 = '1'
  env.PYTHONUNBUFFERED = '1'
  return env
}
export async function worker(
  payload: Record<string, unknown>,
  onData: (stream: 'stdout' | 'stderr', message: string) => void = () => {},
  onSpawn: (child: ChildProcessWithoutNullStreams) => void = () => {},
  timeout = 120_000
): Promise<WorkerResult> {
  const root = await prepareRuntime()
  const tempDir = resolveTempDir()
  const requestPath = path.join(tempDir, `poe-${crypto.randomUUID()}.json`)
  await fs.writeFile(requestPath, JSON.stringify(payload), { mode: 0o600 })
  try {
    return await new Promise((resolve, reject) => {
      const child = spawn(
        path.join(
          process.env.SystemRoot || 'C:\\Windows',
          'System32/WindowsPowerShell/v1.0/powershell.exe'
        ),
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
          env: workerEnv(tempDir)
        }
      )
      workers.add(child)
      onSpawn(child)
      let stdout = '',
        stderr = '',
        timedOut = false,
        settled = false
      let graceTimer: ReturnType<typeof setTimeout> | undefined
      const decoders = { stdout: new StringDecoder('utf8'), stderr: new StringDecoder('utf8') }
      const operationOutput = new OperationOutput()
      const send = (stream: 'stdout' | 'stderr', data: string) => {
        if (stream === 'stdout') operationOutput.write(data)
        if (stream === 'stdout') stdout = appendTail(stdout, data)
        else stderr = appendTail(stderr, data)
        onData(stream, data)
      }
      const finish = (code: number | null) => {
        if (settled) return
        settled = true
        clearTimeout(timer)
        clearTimeout(graceTimer)
        workers.delete(child)
        send('stdout', decoders.stdout.end())
        send('stderr', decoders.stderr.end())
        if (timedOut) stderr = appendTail(stderr, '\n后台任务超时，已请求终止子进程树。')
        operationOutput.end()
        resolve({
          stdout,
          stderr,
          exitCode: timedOut ? 124 : (code ?? 1),
          poe1PriceNotice: operationOutput.poe1PriceNotice,
          poe2PriceNotice: operationOutput.poe2PriceNotice,
          tabletAffixes: operationOutput.tabletAffixes,
          wholeTablets: operationOutput.wholeTablets,
          languageMode: operationOutput.languageMode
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
      child.stdout.on('data', (chunk) => send('stdout', decoders.stdout.write(chunk)))
      child.stderr.on('data', (chunk) => send('stderr', decoders.stderr.write(chunk)))
      const timer = setTimeout(() => {
        timedOut = true
        void stopTree(child).finally(() => armGrace(124))
      }, timeout)
      child.once('error', (error) => {
        if (settled) return
        settled = true
        workers.delete(child)
        clearTimeout(timer)
        clearTimeout(graceTimer)
        reject(error)
      })
      child.once('exit', (code) => armGrace(code))
      child.once('close', (code) => finish(code))
    })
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
