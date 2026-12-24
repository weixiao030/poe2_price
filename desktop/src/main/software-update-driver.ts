import { net, session } from 'electron'
import electronUpdater from 'electron-updater'
import { CancellationToken } from 'builder-util-runtime'
import type { CustomPublishOptions, ProgressInfo, UpdateInfo } from 'builder-util-runtime'
import type { AppAdapter } from 'electron-updater/out/AppAdapter'
import type { ProviderRuntimeOptions } from 'electron-updater/out/providers/Provider'
import type { SoftwareRelease } from '../shared/software-update'
import type { InstallerSource } from './software-update-sources'
import type { UpdateDriver } from './software-update'
import fs from 'node:fs/promises'
import path from 'node:path'
import { gunzipSync } from 'node:zlib'
import type { DownloadUpdateOptions } from 'electron-updater/out/AppUpdater'
import type { ResolvedUpdateFileInfo } from 'electron-updater/out/types'
import { DifferentialUnavailableError } from './software-update-sources'
import type { DownloadMode } from './software-update-sources'
import type { Provider as UpdateProvider } from 'electron-updater/out/providers/Provider'

const { NsisUpdater, Provider } = electronUpdater

function blockmapTotalSize(bytes: Buffer): number | null {
  try {
    const decoded = JSON.parse(gunzipSync(bytes, { maxOutputLength: 16 * 1024 * 1024 }).toString())
    if (!Array.isArray(decoded?.files) || !decoded.files.length) return null
    let total = 0
    for (const file of decoded.files) {
      if (!Array.isArray(file?.sizes) || !file.sizes.length) return null
      for (const size of file.sizes) {
        if (!Number.isSafeInteger(size) || size <= 0) return null
        total += size
      }
    }
    return total
  } catch {
    return null
  }
}

class SwitchingNsisUpdater extends NsisUpdater {
  constructor(options?: ConstructorParameters<typeof NsisUpdater>[0], app?: AppAdapter) {
    super(options, app)
    this.installDownloadCancellationGuard()
  }
  private installDownloadCancellationGuard() {
    const executor = (
      this as unknown as {
        httpExecutor?: {
          doDownload?: (
            requestOptions: Record<string, unknown>,
            options: Record<string, unknown>,
            redirectCount: number
          ) => void
          createRequest: (
            requestOptions: Record<string, unknown>,
            callback: (response: {
              destroy?: () => void
              once?: (event: string, fn: () => void) => void
            }) => void
          ) => { abort?: () => void; once?: (event: string, fn: () => void) => void }
        }
      }
    ).httpExecutor
    const originalDoDownload = executor?.doDownload?.bind(executor)
    if (!executor || !originalDoDownload) return
    executor.doDownload = (requestOptions, options, redirectCount) => {
      const token = (options.options as { cancellationToken?: CancellationToken } | undefined)
        ?.cancellationToken
      if (!token) {
        originalDoDownload(requestOptions, options, redirectCount)
        return
      }
      if (token.cancelled) return
      const originalCreateRequest = executor.createRequest.bind(executor)
      let activeRequest: { abort?: () => void; once?: (event: string, fn: () => void) => void } | null = null
      let activeResponse: { destroy?: () => void; once?: (event: string, fn: () => void) => void } | null = null
      const cleanup = () => {
        token.removeListener('cancel', onCancel)
      }
      const onCancel = () => {
        cleanup()
        try {
          activeResponse?.destroy?.()
        } catch {}
        try {
          activeRequest?.abort?.()
        } catch {}
      }
      token.once('cancel', onCancel)
      executor.createRequest = (reqOptions, cb) => {
        executor.createRequest = originalCreateRequest
        const req = originalCreateRequest(reqOptions, (response) => {
          if (token.cancelled) {
            cleanup()
            try {
              response.destroy?.()
            } catch {}
            return
          }
          activeResponse = response
          response.once?.('end', cleanup)
          response.once?.('close', cleanup)
          response.once?.('aborted', cleanup)
          response.once?.('error', cleanup)
          cb(response)
        })
        activeRequest = req
        req.once?.('error', cleanup)
        req.once?.('abort', cleanup)
        if (token.cancelled) onCancel()
        return req
      }
      try {
        originalDoDownload(requestOptions, options, redirectCount)
      } finally {
        executor.createRequest = originalCreateRequest
      }
    }
  }
  protected override async differentialDownloadInstaller(
    fileInfo: ResolvedUpdateFileInfo,
    options: DownloadUpdateOptions,
    destination: string,
    provider: UpdateProvider<UpdateInfo>,
    oldName: string
  ) {
    const base = this.downloadedUpdateHelper?.cacheDir
    const oldStat = base ? await fs.stat(path.join(base, oldName)).catch(() => null) : null
    if (!base || !oldStat?.isFile())
      throw new DifferentialUnavailableError('没有可复用的旧安装包，直接下载完整更新')
    // A manual installer upgrade replaces installer.exe without refreshing current.blockmap.
    // Remove any stale or corrupt cached blockmap so electron-updater fetches the matching one.
    const cachedBlockmap = path.join(base, 'current.blockmap')
    const cachedBytes = await fs.readFile(cachedBlockmap).catch(() => null)
    if (cachedBytes && blockmapTotalSize(cachedBytes) !== oldStat.size)
      await fs.unlink(cachedBlockmap).catch(() => {})
    try {
      if (
        await super.differentialDownloadInstaller(fileInfo, options, destination, provider, oldName)
      )
        throw new Error('当前源差分下载失败，切换下载源')
    } catch (error) {
      if ((error as { code?: string })?.code === 'ERR_DIFFERENTIAL_BASELINE_MISMATCH')
        throw new DifferentialUnavailableError('本地旧安装包与当前版本不匹配，直接下载完整更新')
      throw error
    }
    return false
  }
}
interface VerifiedOptions extends CustomPublishOptions {
  release: SoftwareRelease
  source: InstallerSource
}

/** Only transport routing is custom. NSIS owns download, cache, diff and install. */
export class VerifiedReleaseProvider extends Provider<UpdateInfo> {
  private options: VerifiedOptions
  constructor(options: CustomPublishOptions, _updater: unknown, runtime: ProviderRuntimeOptions) {
    super({
      ...runtime,
      isUseMultipleRangeRequest:
        (options as VerifiedOptions).source?.useMultipleRangeRequest ?? false
    })
    this.options = options as VerifiedOptions
    if (!this.options.release || !this.options.source) throw new Error('缺少已验证的更新来源')
  }
  async getLatestVersion() {
    return structuredClone(this.options.release.info)
  }
  resolveFiles() {
    return [{ url: new URL(this.options.source.url), info: this.options.release.info.files[0] }]
  }
  getBlockMapFiles(_url: URL, oldVersion: string) {
    return [
      new URL(this.options.source.oldBlockmapUrl(oldVersion)),
      new URL(this.options.source.url + '.blockmap')
    ]
  }
}

const PROBE_BYTES = 512 * 1024
const PROBE_TIMEOUT_MS = 3_500
const PROBE_EARLY_GRACE_MS = 700
const PROBE_FAST_BPS = 1024 * 1024

interface SourceProbeScore {
  source: InstallerSource
  index: number
  tier: 0 | 1 | 2
  bytesPerSecond: number
}

export class NsisUpdateDriver implements UpdateDriver {
  readonly updater: InstanceType<typeof NsisUpdater>
  private installingError?: (error: Error) => void
  constructor(
    logger: NonNullable<InstanceType<typeof NsisUpdater>['logger']>,
    adapter?: AppAdapter
  ) {
    this.updater = new SwitchingNsisUpdater(undefined, adapter)
    this.updater.logger = logger
    this.updater.autoDownload = false
    this.updater.autoInstallOnAppQuit = false
    this.updater.allowDowngrade = false
    this.updater.allowPrerelease = false
    this.updater.disableWebInstaller = true
    this.updater.on('error', (error) => {
      logger.error(error)
      const handler = this.installingError
      this.installingError = undefined
      handler?.(error)
    })
  }
  async probeSources(
    release: SoftwareRelease,
    sources: InstallerSource[],
    signal: AbortSignal
  ): Promise<InstallerSource[]> {
    if (sources.length <= 1) return sources
    signal.throwIfAborted()
    const expectedBytes = Math.min(PROBE_BYTES, release.installer.size)
    if (expectedBytes <= 0) return sources
    const netSession = session.fromPartition('electron-updater', { cache: false })
    const probeController = new AbortController()
    const combined = AbortSignal.any([signal, probeController.signal])
    const scores: SourceProbeScore[] = sources.map((source, index) => ({
      source,
      index,
      tier: 2,
      bytesPerSecond: 0
    }))
    let completedValid = 0
    let graceTimer: ReturnType<typeof setTimeout> | undefined
    const hardTimer = setTimeout(() => probeController.abort(), PROBE_TIMEOUT_MS)
    const scheduleEarlyFinish = () => {
      if (graceTimer || probeController.signal.aborted) return
      graceTimer = setTimeout(() => probeController.abort(), PROBE_EARLY_GRACE_MS)
    }
    try {
      await Promise.all(
        sources.map(
          (source, index) =>
            new Promise<void>((resolve) => {
              if (combined.aborted) {
                resolve()
                return
              }
              const started = performance.now()
              let settled = false
              let received = 0
              let statusValid = false
              let headerChecked = expectedBytes < 2
              let headerBuf = Buffer.alloc(0)
              let activeRes: (Electron.IncomingMessage & { destroy?: () => void }) | null = null
              let req: Electron.ClientRequest | null = null
              const finish = (completed: boolean) => {
                if (settled) return
                settled = true
                combined.removeEventListener('abort', onAbort)
                try {
                  activeRes?.destroy?.()
                } catch {}
                try {
                  req?.abort()
                } catch {}
                const elapsed = Math.max(1, performance.now() - started)
                if (statusValid && headerChecked && received > 0) {
                  const bps = Math.round((received * 1000) / elapsed)
                  if (completed && received === expectedBytes) {
                    scores[index] = { source, index, tier: 0, bytesPerSecond: bps }
                    completedValid++
                    if (completedValid >= 2 || bps >= PROBE_FAST_BPS) scheduleEarlyFinish()
                  } else if (received >= 32 * 1024) {
                    scores[index] = { source, index, tier: 1, bytesPerSecond: bps }
                  }
                }
                resolve()
              }
              const onAbort = () => finish(false)
              combined.addEventListener('abort', onAbort, { once: true })
              try {
                req = net.request({ url: source.url, session: netSession, redirect: 'follow' })
                req.setHeader('range', `bytes=0-${expectedBytes - 1}`)
                req.setHeader('accept', '*/*')
                req.setHeader('cache-control', 'no-cache')
                req.on('response', (res) => {
                  if (settled || combined.aborted) {
                    try {
                      ;(res as Electron.IncomingMessage & { destroy?: () => void }).destroy?.()
                    } catch {}
                    finish(false)
                    return
                  }
                  activeRes = res as Electron.IncomingMessage & { destroy?: () => void }
                  const isPartial = res.statusCode === 206
                  const isSmallFull =
                    res.statusCode === 200 && expectedBytes === release.installer.size
                  if (!isPartial && !isSmallFull) {
                    finish(false)
                    return
                  }
                  statusValid = true
                  res.on('data', (chunk: Buffer) => {
                    if (settled) return
                    received += chunk.length
                    if (!headerChecked) {
                      headerBuf = Buffer.concat([headerBuf, chunk])
                      if (headerBuf.length >= 2) {
                        if (headerBuf[0] !== 0x4d || headerBuf[1] !== 0x5a) {
                          statusValid = false
                          finish(false)
                          return
                        }
                        headerChecked = true
                        headerBuf = Buffer.alloc(0)
                      }
                    }
                    if (received > expectedBytes) {
                      statusValid = false
                      finish(false)
                    }
                  })
                  res.on('end', () => finish(true))
                  res.on('error', () => finish(false))
                })
                req.on('error', () => finish(false))
                req.end()
              } catch {
                finish(false)
              }
            })
        )
      )
    } finally {
      clearTimeout(hardTimer)
      if (graceTimer) clearTimeout(graceTimer)
    }
    signal.throwIfAborted()
    scores.sort((a, b) => a.tier - b.tier || b.bytesPerSecond - a.bytesPerSecond || a.index - b.index)
    const summary = scores
      .map((item) =>
        item.tier < 2
          ? `${item.source.name}=${Math.round(item.bytesPerSecond / 1024)}KB/s`
          : `${item.source.name}=timeout`
      )
      .join(', ')
    this.updater.logger?.info?.(`软件更新源测速排序: ${summary}`)
    return scores.map((item) => item.source)
  }
  async download(
    release: SoftwareRelease,
    source: InstallerSource,
    signal: AbortSignal,
    progress: (transferred: number, total: number, delta?: number) => void,
    mode: DownloadMode = 'full'
  ): Promise<string> {
    this.installingError = undefined
    signal.throwIfAborted()
    const options: VerifiedOptions = {
      provider: 'custom',
      updateProvider: VerifiedReleaseProvider,
      release,
      source
    }
    this.updater.setFeedURL(options)
    this.updater.disableDifferentialDownload = mode === 'full'
    const result = await this.updater.checkForUpdates()
    if (!result?.isUpdateAvailable || result.updateInfo.version !== release.version)
      throw new Error('更新器未确认目标版本')
    const token = new CancellationToken()
    const cancel = () => token.cancel()
    const onProgress = (event: ProgressInfo) =>
      progress(event.transferred, event.total, event.delta)
    signal.addEventListener('abort', cancel, { once: true })
    this.updater.on('download-progress', onProgress)
    try {
      signal.throwIfAborted()
      const files = await this.updater.downloadUpdate(token)
      signal.throwIfAborted()
      if (files.length !== 1) throw new Error('更新器未返回完整安装包')
      return files[0]
    } finally {
      signal.removeEventListener('abort', cancel)
      this.updater.removeListener('download-progress', onProgress)
    }
  }
  install(onError: (error: Error) => void) {
    this.installingError = onError
    this.updater.quitAndInstall(true, true)
  }
}
