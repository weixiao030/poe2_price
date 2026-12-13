import type { SoftwareRelease, UpdateConfig } from '../shared/software-update'
import { installerName, MANIFEST_NAME, updateUrl } from './software-update-protocol'

export const GITHUB_MIRROR_PREFIXES = [
  'https://ghfast.top/',
  'https://ghproxy.mirror.skybyte.me/',
  'https://gh.shiina-rimo.cafe/',
  'https://gh.monlor.com/',
  'https://gh-proxy.com/',
  'https://cdn.gh-proxy.org/'
]

export interface UpdateSource {
  name: string
  url: string
}
export interface InstallerSource extends UpdateSource {
  kind: 'mirror' | 'direct'
  oldBlockmapUrl(version: string): string
  useMultipleRangeRequest: boolean
}

function githubSources(
  config: UpdateConfig,
  suffix: string,
  allowLocalhost: boolean
): UpdateSource[] {
  if (!config.github) return []
  const { repository, mirrorPrefixes = GITHUB_MIRROR_PREFIXES } = config.github
  if (!/^[A-Za-z0-9_-][A-Za-z0-9_.-]*\/[A-Za-z0-9_-][A-Za-z0-9_.-]*$/.test(repository))
    throw new Error('GitHub 更新仓库配置无效')
  if (!Array.isArray(mirrorPrefixes) || !mirrorPrefixes.length || mirrorPrefixes.length > 12)
    throw new Error('GitHub 国内源配置无效')
  return mirrorPrefixes.map((prefix, index) => {
    const url = new URL(updateUrl(prefix, allowLocalhost))
    if (url.search || !url.pathname.endsWith('/')) throw new Error('GitHub 国内源前缀无效')
    return {
      name: `${index ? '国内备用源' : '国内主源'} ${url.hostname}`,
      url: url.href + `https://github.com/${repository}/releases/${suffix}`
    }
  })
}

export function manifestSources(config: UpdateConfig, allowLocalhost = false): UpdateSource[] {
  return [
    ...githubSources(config, `latest/download/${MANIFEST_NAME}`, allowLocalhost),
    ...config.manifestUrls.map((url) => ({
      name: 'ZOS 备用源',
      url: updateUrl(url, allowLocalhost)
    }))
  ]
}

export function installerSources(
  config: UpdateConfig,
  release: SoftwareRelease,
  allowLocalhost = false
): InstallerSource[] {
  const suffix = `download/v${release.version}/${release.installer.name}`
  const mirrors = githubSources(config, suffix, allowLocalhost)
  const installerMirrors = mirrors.map((source, index) => ({
    ...source,
    kind: 'mirror' as const,
    oldBlockmapUrl: (version: string) =>
      githubSources(
        config,
        `download/v${version}/${installerName(version)}.blockmap`,
        allowLocalhost
      )[index].url,
    // Relays may answer a multi-range request with 501 or the entire file.
    // All verified relays support individual byte ranges.
    useMultipleRangeRequest: false
  }))
  return [
    ...installerMirrors,
    ...config.manifestUrls.map((manifest) => {
      const base = new URL('.', updateUrl(manifest, allowLocalhost))
      return {
        name: 'ZOS 备用源',
        kind: 'direct' as const,
        url: new URL(release.installer.name, base).href,
        oldBlockmapUrl: (version: string) =>
          new URL(installerName(version) + '.blockmap', base).href,
        useMultipleRangeRequest: false
      }
    })
  ]
}

export type DownloadMode = 'differential' | 'full'
export class DifferentialUnavailableError extends Error {}

/** Try efficient differential relays before a full download from the direct store. */
export function installerAttempts(sources: InstallerSource[]) {
  const differential = sources.filter((s) => s.kind === 'mirror')
  const full = [...sources].sort(
    (a, b) => Number(b.kind === 'direct') - Number(a.kind === 'direct')
  )
  return [
    ...differential.map((source) => ({ source, mode: 'differential' as DownloadMode })),
    ...full.map((source) => ({ source, mode: 'full' as DownloadMode }))
  ]
}
