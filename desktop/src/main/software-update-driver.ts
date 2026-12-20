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
