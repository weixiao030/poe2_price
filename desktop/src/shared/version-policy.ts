export const PATCH_ROLLOVER_BASE = 10
export const ROLLOVER_START_MAJOR = 1
export const ROLLOVER_START_MINOR = 2

export interface VersionTuple {
  major: number
  minor: number
  patch: number
}

export function isRolloverPolicyApplicable(major: number, minor: number): boolean {
  return major > ROLLOVER_START_MAJOR || (major === ROLLOVER_START_MAJOR && minor >= ROLLOVER_START_MINOR)
}

export function parseSemver(value: string): VersionTuple {
  if (
    typeof value !== 'string' ||
    !/^(0|[1-9]\d{0,5})\.(0|[1-9]\d{0,5})\.(0|[1-9]\d{0,5})$/.test(value)
  ) {
    throw new Error(`版本号格式无效（应为 X.Y.Z）：${String(value)}`)
  }
  const [major, minor, patch] = value.split('.').map(Number)
  return { major, minor, patch }
}

/**
 * Normalizes a release version string (accepting "1.2" as "1.2.0") and applies
 * the 10-patch rollover rule for versions >= 1.2.0 (e.g. "1.2.10" -> "1.3.0").
 */
export function normalizeReleaseVersion(value: string): string {
  const trimmed = typeof value === 'string' ? value.trim().replace(/^v/i, '') : ''
  const match = /^(0|[1-9]\d{0,5})\.(0|[1-9]\d{0,5})(?:\.(0|[1-9]\d{0,5}))?$/.exec(trimmed)
  if (!match) {
    throw new Error(`版本号格式无效（应为 X.Y 或 X.Y.Z）：${String(value)}`)
  }
  const major = Number(match[1])
  let minor = Number(match[2])
  let patch = match[3] === undefined ? 0 : Number(match[3])
  if (isRolloverPolicyApplicable(major, minor) && patch >= PATCH_ROLLOVER_BASE) {
    minor += Math.floor(patch / PATCH_ROLLOVER_BASE)
    patch = patch % PATCH_ROLLOVER_BASE
  }
  return `${major}.${minor}.${patch}`
}

/**
 * Computes the next release version. For versions >= 1.2.0, every 10th patch
 * automatically rolls over into the next minor version (1.2.9 -> 1.3.0).
 */
export function nextReleaseVersion(
  current: string,
  level: 'patch' | 'minor' | 'major' = 'patch'
): string {
  const { major, minor, patch } = parseSemver(current)
  if (level === 'major') return `${major + 1}.0.0`
  if (level === 'minor') return `${major}.${minor + 1}.0`
  return normalizeReleaseVersion(`${major}.${minor}.${patch + 1}`)
}

/**
 * Hard constraint enforced across tests, release builders, verifiers and CI:
 * from 1.2.0 onward, patch must be strictly in 0..9 (1.2.10 must be 1.3.0).
 */
export function assertReleaseVersionPolicy(version: string): VersionTuple {
  const parsed = parseSemver(version)
  if (isRolloverPolicyApplicable(parsed.major, parsed.minor) && parsed.patch >= PATCH_ROLLOVER_BASE) {
    const rolled = normalizeReleaseVersion(version)
    throw new Error(
      `版本号 ${version} 违反小版本进位强限制：从 ${ROLLOVER_START_MAJOR}.${ROLLOVER_START_MINOR}.0 起每 ${PATCH_ROLLOVER_BASE} 个小更新自动进位，必须使用 ${rolled}`
    )
  }
  return parsed
}
