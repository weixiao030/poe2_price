import crypto from 'node:crypto'
import fs from 'node:fs/promises'
import path from 'node:path'
import type { SoftwareRelease, SoftwareUpdateState, UpdateConfig } from '../shared/software-update'
import {
  MANIFEST_LIMIT,
  newerVersion,
  updateUrl,
  verifyInstaller,
  verifyRelease
} from './software-update-protocol'
import {
  DifferentialUnavailableError,
  installerAttempts,
  installerSources,
  manifestSources
} from './software-update-sources'
import type { DownloadMode, InstallerSource } from './software-update-sources'

export interface UpdateDriver {
  probeSources?(
    release: SoftwareRelease,
    sources: InstallerSource[],
    signal: AbortSignal
  ): Promise<InstallerSource[]>
  download(
    release: SoftwareRelease,
    source: InstallerSource,
    signal: AbortSignal,
    progress: (transferred: number, total: number, delta?: number) => void,
    mode?: DownloadMode
  ): Promise<string>
  install(onError: (error: Error) => void): void
}
export interface UpdateOptions {
  version: string
  notes: string[]
  config: UpdateConfig
  stateRoot: string
  packaged: boolean
  driver: UpdateDriver
  canInstall: () => boolean
  changed: (state: SoftwareUpdateState) => void
  allowLocalhost?: boolean
  manifestTimeoutMs?: number
  sourceIdleTimeoutMs?: number
  sourceTimeoutMs?: number
  slowWindowMs?: number
  minimumBytesPerSecond?: number
  log?: (message: string) => void
}

export class SoftwareUpdater {
  private state: SoftwareUpdateState
  private abort?: AbortController
  private downloaded?: string
  private checkPromise?: Promise<SoftwareUpdateState>
  private startupCheckStarted = false
  private readonly receiptPath: string
  constructor(private options: UpdateOptions) {
    const configured =
      (options.config.manifestUrls.length > 0 || !!options.config.github) &&
      !!options.config.publicKey
    this.receiptPath = path.join(options.stateRoot, 'installer-result.json')
    this.state = {
      status: configured ? 'idle' : 'unconfigured',
      currentVersion: options.version,
      currentNotes: options.notes,
      downloadedBytes: 0,
      totalBytes: 0,
      message: configured ? '检查是否有新的软件版本' : '更新服务准备中，当前版本可正常使用。'
    }
  }
  get snapshot() {
    return structuredClone(this.state)
  }
  get installing() {
    return this.state.status === 'installing'
  }
  private set(patch: Partial<SoftwareUpdateState>) {
    Object.assign(this.state, patch)
    this.options.changed(this.snapshot)
  }
  private fail(error: unknown) {
    this.set({ status: 'error', message: error instanceof Error ? error.message : String(error) })
  }
  async checkAtStartup() {
    if (this.startupCheckStarted || this.state.status !== 'idle') return
    this.startupCheckStarted = true
    let ignoredVersion: unknown
    try {
      ignoredVersion = JSON.parse(
        await fs.readFile(path.join(this.options.stateRoot, 'notice.json'), 'utf8')
      ).ignoredVersion
    } catch {
      /* Missing or damaged preferences must not prevent checking. */
    }
    if (this.state.status !== 'idle') return
    const result = await this.check()
    if (result.status === 'available' && result.release?.version !== ignoredVersion)
      this.set({ startupNotificationVersion: result.release!.version })
  }
  async dismissNotice(version: string, ignore: boolean) {
    if (version !== this.state.startupNotificationVersion) return
    if (ignore) {
      await fs.mkdir(this.options.stateRoot, { recursive: true })
      const destination = path.join(this.options.stateRoot, 'notice.json')
      const temp = `${destination}.${crypto.randomUUID()}.new`
      try {
        await fs.writeFile(temp, JSON.stringify({ ignoredVersion: version }), 'utf8')
        await fs.rename(temp, destination)
      } finally {
        await fs.rm(temp, { force: true }).catch(() => {})
      }
    }
    this.set({ startupNotificationVersion: undefined })
  }
  private async fetchBytes(url: string, limit: number, signal: AbortSignal): Promise<Buffer> {
    for (let redirect = 0; redirect <= 4; redirect++) {
      const response = await fetch(updateUrl(url, this.options.allowLocalhost), {
        redirect: 'manual',
        signal,
        headers: {
          'Cache-Control': 'no-cache',
          'User-Agent': 'POE-Price-Patch/' + this.options.version
        }
      })
      if (response.status >= 300 && response.status < 400) {
        await response.body?.cancel()
        const next = response.headers.get('location')
        if (!next) throw new Error('更新服务器重定向无效')
        url = new URL(next, url).href
        continue
      }
      if (!response.ok || !response.body) {
        await response.body?.cancel()
        throw new Error(`更新服务器返回 ${response.status}`)
      }
      const chunks: Uint8Array[] = []
      let size = 0
      for await (const chunk of response.body as unknown as AsyncIterable<Uint8Array>) {
        size += chunk.length
        if (size > limit) throw new Error('更新说明超过大小限制')
        chunks.push(chunk)
      }
      return Buffer.concat(chunks)
    }
    throw new Error('更新服务器重定向过多')
  }
  async check(): Promise<SoftwareUpdateState> {
    if (this.checkPromise) return this.checkPromise
    if (
      ['unconfigured', 'checking', 'downloading', 'ready', 'installing'].includes(this.state.status)
    )
      return this.snapshot
    this.checkPromise = this.performCheck().finally(() => {
      this.checkPromise = undefined
    })
    return this.checkPromise
  }
  private async performCheck(): Promise<SoftwareUpdateState> {
    this.downloaded = undefined
    this.set({
      status: 'checking',
      release: undefined,
      downloadedBytes: 0,
      totalBytes: 0,
      message: '正在检查新版本…'
    })
    try {
      // A cached release can be newer than the installed app but still not
      // the newest published release. Compare verified pairs, never mix hosts.
      const sources = manifestSources(this.options.config, this.options.allowLocalhost)
      const results = await Promise.allSettled(
        sources.map(async (source) => {
          const controller = new AbortController()
          const timeout = setTimeout(
            () => controller.abort(new Error('检查更新超时')),
            this.options.manifestTimeoutMs ?? 20_000
          )
          try {
            const [manifest, signature] = await Promise.all([
              this.fetchBytes(source.url, MANIFEST_LIMIT, controller.signal),
              this.fetchBytes(source.url + '.sig', 1024, controller.signal)
            ])
            return verifyRelease(
              manifest,
              signature.toString('utf8'),
              this.options.config.publicKey
            )
          } finally {
            clearTimeout(timeout)
            controller.abort()
          }
        })
      )
      let lastError = new Error('更新源不可用')
      let release: SoftwareRelease | undefined
      for (const [index, result] of results.entries()) {
        if (result.status === 'rejected') {
          const error = result.reason
          lastError = new Error(
            `${sources[index].name}：${error instanceof Error ? error.message : String(error)}`
          )
          this.options.log?.(lastError.message)
        } else if (!release || newerVersion(result.value.version, release.version)) {
          release = result.value
        }
      }
      if (!release) throw lastError
      if (newerVersion(release.version, this.options.version))
        this.set({
          status: 'available',
          release,
          checkedAt: new Date().toISOString(),
          totalBytes: release.installer.size,
          message: `发现新版本 v${release.version}`
        })
      else if (release.version === this.options.version)
        this.set({
          status: 'current',
          release,
          checkedAt: new Date().toISOString(),
          totalBytes: 0,
          message: '当前已是最新版本'
        })
      else
        this.set({
          status: 'current',
          checkedAt: new Date().toISOString(),
          message: '当前版本高于更新源中的版本，无需降级。'
        })
    } catch (error) {
      this.fail(error)
    }
    return this.snapshot
  }
  cancel() {
    if (this.state.status === 'downloading') this.abort?.abort(new Error('用户取消下载'))
  }
  async download(): Promise<SoftwareUpdateState> {
    if (this.state.status !== 'available' || !this.state.release)
      throw new Error('请先检查可用的软件更新')
    const release = structuredClone(this.state.release)
    const controller = new AbortController()
    this.abort = controller
    this.set({
      status: 'downloading',
      downloadedBytes: 0,
      totalBytes: 0,
      message: '正在准备下载更新…'
    })
    try {
      let lastError = new Error('所有更新下载源均不可用')
      let noDifferentialBase = false
      let sources = installerSources(this.options.config, release, this.options.allowLocalhost)
      if (sources.length > 1 && this.options.driver.probeSources) {
        this.set({ message: '正在测速选择最快更新源…' })
        try {
          const ranked = await this.options.driver.probeSources(release, sources, controller.signal)
          if (ranked.length === sources.length) sources = ranked
        } catch (error) {
          controller.signal.throwIfAborted()
          this.options.log?.(
            `软件更新测速跳过：${error instanceof Error ? error.message : String(error)}`
          )
        }
        controller.signal.throwIfAborted()
      }
      const attempts = installerAttempts(sources)
      for (let attemptIndex = 0; attemptIndex < attempts.length; attemptIndex++) {
        const { source, mode } = attempts[attemptIndex]
        if (mode === 'differential' && noDifferentialBase) continue
        controller.signal.throwIfAborted()
        const sourceMessage = `正在通过${source.name}${mode === 'differential' ? '下载增量更新' : '下载完整更新'}…`
        this.options.log?.(`软件更新 ${release.version}: ${source.name}, ${mode}`)
        this.set({
          downloadedBytes: 0,
          totalBytes: mode === 'differential' ? 0 : release.installer.size,
          message: sourceMessage
        })
        const attempt = new AbortController()
        const signal = AbortSignal.any([controller.signal, attempt.signal])
        const deadline = setTimeout(
          () => attempt.abort(new Error('当前下载源超时')),
          this.options.sourceTimeoutMs ?? (mode === 'differential' ? 5 * 60_000 : 15 * 60_000)
        )
        let idle: ReturnType<typeof setTimeout>
        const touch = () => {
          clearTimeout(idle)
          idle = setTimeout(
            () => attempt.abort(new Error('当前下载源长时间无响应')),
            this.options.sourceIdleTimeoutMs ?? 20_000
          )
        }
        touch()
        const hasNextSameMode = attempts.slice(attemptIndex + 1).some((next) => next.mode === mode)
        const windowMs = this.options.slowWindowMs ?? 12_000
        const minimumRate =
          this.options.minimumBytesPerSecond ?? (hasNextSameMode ? 256 * 1024 : 64 * 1024)
        let windowStart = performance.now(),
          windowBytes = 0,
          previousBytes = 0
        let transferring = false
        const speedTimer = setInterval(
          () => {
            if (!transferring) return
            const elapsed = performance.now() - windowStart
            if (elapsed < windowMs) return
            if ((windowBytes * 1000) / elapsed < minimumRate)
              attempt.abort(new Error('当前下载源持续低速，切换备用源'))
            windowStart = performance.now()
            windowBytes = 0
          },
          Math.min(1000, windowMs)
        )
        try {
          const file = await this.options.driver.download(
            release,
            source,
            signal,
            (transferred, total, delta) => {
              if (signal.aborted) return
              const received = delta ?? Math.max(0, transferred - previousBytes)
              previousBytes = transferred
              if (received > 0) {
                touch()
                if (!transferring) {
                  transferring = true
                  windowStart = performance.now()
                }
                windowBytes += received
              }
              this.set({ downloadedBytes: transferred, totalBytes: total })
            },
            mode
          )
          // Stop network/idle/speed timers once transfer finishes so local AV/SHA-512
          // verification cannot be aborted as a stalled download.
          clearTimeout(deadline)
          clearTimeout(idle!)
          clearInterval(speedTimer)
          signal.throwIfAborted()
          try {
            await verifyInstaller(file, release)
          } catch (error) {
            await fs.unlink(file).catch(() => {})
            throw error
          }
          controller.signal.throwIfAborted()
          this.downloaded = file
          this.set({
            status: 'ready',
            downloadedBytes: release.installer.size,
            totalBytes: release.installer.size,
            message: '安装包已就绪，重启后完成软件更新。'
          })
          return this.snapshot
        } catch (error) {
          controller.signal.throwIfAborted()
          if (error instanceof DifferentialUnavailableError) noDifferentialBase = true
          lastError = new Error(
            `${source.name}：${attempt.signal.reason?.message || (error instanceof Error ? error.message : String(error))}`
          )
          this.options.log?.(`软件更新切源: ${mode}, ${lastError.message}`)
          this.set({ message: `${lastError.message}，正在尝试备用源…` })
        } finally {
          clearTimeout(deadline)
          clearTimeout(idle!)
          clearInterval(speedTimer)
          attempt.abort()
        }
      }
      throw lastError
    } catch (error) {
      if (controller.signal.aborted)
        this.set({
          status: 'available',
          downloadedBytes: 0,
          totalBytes: release.installer.size,
          message: '下载已取消，可以重新开始。'
        })
      else this.fail(error)
    } finally {
      this.abort = undefined
    }
    return this.snapshot
  }
  private async receipt(value: Record<string, unknown>) {
    await fs.mkdir(this.options.stateRoot, { recursive: true })
    const temp = `${this.receiptPath}.${crypto.randomUUID()}.new`
    try {
      await fs.writeFile(temp, JSON.stringify(value), 'utf8')
      await fs.rename(temp, this.receiptPath)
    } finally {
      await fs.rm(temp, { force: true }).catch(() => {})
    }
  }
  async install(): Promise<SoftwareUpdateState> {
    if (this.state.status !== 'ready' || !this.downloaded || !this.state.release)
      throw new Error('安装包尚未准备完成')
    if (!this.options.packaged) throw new Error('开发模式不安装软件更新，请使用安装版验证')
    if (!this.options.canInstall()) throw new Error('请等待物价补丁和后台查询完成后再安装')
    // Acquire the application-wide task guard before any await.
    this.set({ status: 'installing', message: '正在准备重启并安装…' })
    try {
      await verifyInstaller(this.downloaded, this.state.release)
      if (!this.options.canInstall()) throw new Error('请等待后台任务结束后安装')
      await this.receipt({
        status: 'installing',
        from: this.options.version,
        version: this.state.release.version,
        at: new Date().toISOString()
      })
      this.options.driver.install((error) => {
        if (this.installing) {
          this.downloaded = undefined
          this.fail(error)
        }
      })
    } catch (error) {
      // electron-updater reuses a same-process cache by existence; remove a
      // failed cache so a retry downloads and verifies the installer again.
      if (this.downloaded) await fs.unlink(this.downloaded).catch(() => {})
      this.downloaded = undefined
      this.fail(error)
    }
    return this.snapshot
  }
  async previousResult() {
    try {
      const result = JSON.parse(await fs.readFile(this.receiptPath, 'utf8'))
      if (result.status === 'installing' && result.version !== this.options.version)
        this.set({
          message: '上次安装未完成，可重新检查更新或使用完整安装包修复。',
          status: 'error'
        })
    } catch {
      /* No previous installation receipt. */
    }
  }
  async uiReady() {
    try {
      const result = JSON.parse(await fs.readFile(this.receiptPath, 'utf8'))
      if (result.status === 'installing' && result.version === this.options.version)
        await this.receipt({
          ...result,
          status: 'completed',
          completedAt: new Date().toISOString()
        })
    } catch {
      /* A receipt is diagnostic, never a prerequisite for normal startup. */
    }
  }
}
