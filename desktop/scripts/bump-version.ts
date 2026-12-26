import fs from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import {
  assertReleaseVersionPolicy,
  nextReleaseVersion,
  normalizeReleaseVersion
} from '../src/shared/version-policy'

const desktopRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const repoRoot = path.dirname(desktopRoot)

export const PATCH_VERSION_SCRIPTS = [
  '物价补丁/tools/update_price_patch.ps1',
  '物价补丁/tools/restore_price_patch.ps1',
  '物价补丁/tools/update_poe1_price_patch.ps1',
  '物价补丁/tools/restore_poe1_price_patch.ps1',
  '物价补丁/tools/localize_poe1.ps1'
] as const

async function replaceJsonVersion(filePath: string, updater: (data: Record<string, unknown>) => void) {
  const raw = await fs.readFile(filePath, 'utf8')
  const eol = raw.includes('\r\n') ? '\r\n' : '\n'
  const trailingNewline = raw.endsWith('\n')
  const parsed = JSON.parse(raw) as Record<string, unknown>
  updater(parsed)
  const serialized = JSON.stringify(parsed, null, 2).replaceAll('\n', eol) + (trailingNewline ? eol : '')
  await fs.writeFile(filePath, serialized, 'utf8')
}

async function main() {
  const arg = process.argv[2]?.trim()
  const pkgPath = path.join(desktopRoot, 'package.json')
  const pkg = JSON.parse(await fs.readFile(pkgPath, 'utf8')) as { version: string }
  const previous = pkg.version

  let target: string
  if (!arg || arg === '--patch') {
    target = nextReleaseVersion(previous, 'patch')
  } else if (arg === '--minor') {
    target = nextReleaseVersion(previous, 'minor')
  } else if (arg === '--major') {
    target = nextReleaseVersion(previous, 'major')
  } else {
    target = normalizeReleaseVersion(arg)
  }

  assertReleaseVersionPolicy(target)

  await replaceJsonVersion(pkgPath, (data) => {
    data.version = target
  })
  await replaceJsonVersion(path.join(desktopRoot, 'package-lock.json'), (data) => {
    data.version = target
    const packages = data.packages as Record<string, { version?: string }> | undefined
    if (packages?.['']) packages[''].version = target
  })
  await replaceJsonVersion(path.join(desktopRoot, 'resources/current-release.json'), (data) => {
    data.version = target
  })

  for (const relative of PATCH_VERSION_SCRIPTS) {
    const filePath = path.join(repoRoot, relative)
    const content = await fs.readFile(filePath, 'utf8')
    const pattern = /(\$script:PatchVersion\s*=\s*")v[^"]+(")/
    if (!pattern.test(content)) {
      throw new Error(`未在脚本中找到 $script:PatchVersion：${relative}`)
    }
    const updated = content.replace(pattern, `$1v${target}$2`)
    await fs.writeFile(filePath, updated, 'utf8')
  }

  const rolledNote = arg && !arg.startsWith('--') && arg.replace(/^v/i, '') !== target
    ? ` (按规则自动规范/进位自 ${arg})`
    : ''
  console.log(JSON.stringify({ previous, next: target, note: rolledNote.trim() || undefined }, null, 2))
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  main().catch((error) => {
    console.error((error as Error).message)
    process.exitCode = 1
  })
}
