import path from 'node:path'
import {
  priceTiers,
  type AppSettings,
  type LeagueOption,
  type LeagueScope,
  type PatchRequest,
  type PricePalette,
  type PriceTier
} from '../shared/types'
export const defaults: AppSettings = {
  gameVersion: 'poe2',
  directories: { poe1: '', poe2: '' },
  languageMode: 'auto',
  patchScope: 'all',
  poe1PriceColors: true,
  poe2PriceColors: true,
  pricePalette: {},
  islandRumourHints: true,
  tabletPrices: true,
  tabletAffixPrices: true,
  tabletAffixColors: true,
  autoStart: false,
  autoUpdate: false,
  closeToTray: true,
  theme: 'light',
  backgroundOpacity: 20
}
export function text(value: unknown, max = 2048): string {
  if (typeof value !== 'string' || value.length > max || /[\x00-\x1f]/.test(value))
    throw new Error('参数包含无效字符或长度超限')
  return value.trim()
}
export function choice<const T extends string>(value: unknown, allowed: readonly T[]): T {
  if (!allowed.includes(value as T)) throw new Error('不支持的参数值')
  return value as T
}
export function boolean(value: unknown): boolean {
  if (typeof value !== 'boolean') throw new Error('参数必须为布尔值')
  return value
}
function leagueOption(value: unknown): LeagueOption {
  if (!value || typeof value !== 'object') throw new Error('无效赛季选择')
  const option = value as LeagueOption
  const id = text(option.Value, 160)
  if (!id) throw new Error('赛季标识不能为空')
  return {
    Value: id,
    Label: text(option.Label, 180),
    ScoutLeague: text(option.ScoutLeague, 160),
    PoeNinjaLeague: text(option.PoeNinjaLeague, 160),
    PoeCurrencySeason: text(option.PoeCurrencySeason ?? '', 160),
    IsCurrent: boolean(option.IsCurrent)
  }
}
function validatePalette(value: unknown): PricePalette {
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('无效价签配色')
  const result: PricePalette = {}
  for (const [key, color] of Object.entries(value)) {
    if (
      !priceTiers.includes(key as PriceTier) ||
      typeof color !== 'string' ||
      !/^#[0-9a-fA-F]{6}$/.test(color)
    )
      throw new Error('价签颜色应为 # 加六位十六进制数字')
    result[key as PriceTier] = color.toUpperCase()
  }
  return result
}

export function settingsPatch(input: unknown): Partial<AppSettings> {
  if (!input || typeof input !== 'object' || Array.isArray(input)) throw new Error('无效设置')
  const out: Partial<AppSettings> = {}
  for (const [key, value] of Object.entries(input)) {
    switch (key) {
      case 'gameVersion':
        out.gameVersion = choice(value, ['poe1', 'poe2'])
        break
      case 'languageMode':
        out.languageMode = choice(value, ['auto', 'localization', 'zh-CN', 'zh-TW', 'config'])
        break
      case 'patchScope':
        out.patchScope = choice(value, ['all', 'currency', 'uniques', 'none'])
        break
      case 'theme':
        out.theme = choice(value, ['light', 'dark', 'system'])
        break
      case 'backgroundOpacity':
        if (typeof value !== 'number' || !Number.isInteger(value) || value < 0 || value > 60)
          throw new Error('背景浓度应在 0 到 60 之间')
        out.backgroundOpacity = value
        break
      case 'pricePalette':
        out.pricePalette = validatePalette(value)
        break
      case 'autoStart':
      case 'autoUpdate':
      case 'poe1PriceColors':
      case 'poe2PriceColors':
      case 'closeToTray':
      case 'islandRumourHints':
      case 'tabletPrices':
      case 'tabletAffixPrices':
      case 'tabletAffixColors':
        out[key] = boolean(value)
        break
      case 'directories': {
        const dirs = value as Record<string, unknown>
        if (
          !dirs ||
          typeof dirs !== 'object' ||
          Object.keys(dirs).some((k) => !['poe1', 'poe2'].includes(k))
        )
          throw new Error('无效目录配置')
        out.directories = { poe1: text(dirs.poe1), poe2: text(dirs.poe2) }
        break
      }
      case 'leagueSelections': {
        if (!value || typeof value !== 'object' || Array.isArray(value))
          throw new Error('无效赛季配置')
        out.leagueSelections = {}
        for (const [scope, preference] of Object.entries(value)) {
          const key: LeagueScope = choice(scope, [
            'poe1-china',
            'poe1-international',
            'poe2-china',
            'poe2-international'
          ])
          if (!preference || typeof preference !== 'object') throw new Error('无效赛季配置')
          const saved = preference as Record<string, unknown>
          const mode = choice(saved.mode, ['auto', 'fixed'])
          out.leagueSelections[key] =
            mode === 'auto' ? { mode } : { mode, option: leagueOption(saved.option) }
        }
        break
      }
      default:
        throw new Error(`未知设置：${key}`)
    }
  }
  return out
}
export function migrateSettings(input: unknown): AppSettings {
  const result: AppSettings = {
    ...defaults,
    directories: { ...defaults.directories },
    pricePalette: { ...defaults.pricePalette }
  }
  if (!input || typeof input !== 'object' || Array.isArray(input)) return result
  for (const [key, value] of Object.entries(input)) {
    try {
      Object.assign(result, settingsPatch({ [key]: value }))
    } catch {
      /* Ignore unknown or outdated keys/values during profile migration. */
    }
  }
  return result
}
export function isLocalDrivePath(value: string): boolean {
  return (
    /^[A-Za-z]:[\\/]/.test(value) &&
    path.win32.isAbsolute(value) &&
    !value.startsWith('\\\\')
  )
}
export function validateRequest(input: unknown): PatchRequest {
  if (!input || typeof input !== 'object') throw new Error('无效任务')
  const r = input as PatchRequest
  const gameVersion = choice(r.gameVersion, ['poe1', 'poe2'])
  const operation = choice(r.operation, ['update', 'restore', 'localize'])
  const gameDirectory = text(r.gameDirectory)
  if (!isLocalDrivePath(gameDirectory)) throw new Error('请选择本机游戏根目录')
  if (operation === 'localize' && gameVersion !== 'poe1') throw new Error('汉化仅支持 POE1 国际服')
  return {
    operation,
    gameVersion,
    gameDirectory,
    patchScope: choice(r.patchScope, ['all', 'currency', 'uniques', 'none']),
    pricePalette: r.pricePalette === undefined ? {} : validatePalette(r.pricePalette),
    poe1PriceColors: r.poe1PriceColors === undefined ? true : boolean(r.poe1PriceColors),
    poe2PriceColors: r.poe2PriceColors === undefined ? true : boolean(r.poe2PriceColors),
    languageMode: choice(r.languageMode, ['auto', 'localization', 'zh-CN', 'zh-TW', 'config']),
    league: text(r.league, 160),
    poeNinjaLeague: text(r.poeNinjaLeague, 160),
    poeCurrencySeason: text(r.poeCurrencySeason, 160),
    leagueIsCurrent: boolean(r.leagueIsCurrent),
    leagueMode: r.leagueMode === undefined ? 'fixed' : choice(r.leagueMode, ['auto', 'fixed']),
    islandRumourHints: gameVersion === 'poe2' && boolean(r.islandRumourHints),
    tabletPrices: r.tabletPrices === undefined ? true : boolean(r.tabletPrices),
    tabletAffixPrices: r.tabletAffixPrices === undefined ? true : boolean(r.tabletAffixPrices),
    tabletAffixColors: r.tabletAffixColors === undefined ? true : boolean(r.tabletAffixColors)
  }
}
export function scriptFor(r: PatchRequest): string {
  if (r.operation === 'localize') return 'localize_poe1.ps1'
  return `${r.operation === 'restore' ? 'restore' : 'update'}${r.gameVersion === 'poe1' ? '_poe1' : ''}_price_patch.ps1`
}
export function argsFor(r: PatchRequest): Record<string, string | boolean> {
  const args: Record<string, string | boolean> = {
    [r.gameVersion === 'poe1' ? 'Poe1Dir' : 'Poe2Dir']: r.gameDirectory
  }
  if (r.operation === 'localize') return args
  if (r.gameVersion === 'poe1') args.Poe1LanguageMode = r.languageMode
  if (r.operation === 'update') {
    args.PatchScope = r.patchScope
    args.League = r.league
    args.PoeCurrencySeason = r.poeCurrencySeason
    args.LeagueIsCurrent = r.leagueIsCurrent
    args.PriceColors =
      r.gameVersion === 'poe1' ? (r.poe1PriceColors ?? true) : (r.poe2PriceColors ?? true)
    if (r.pricePalette && Object.keys(r.pricePalette).length && args.PriceColors !== false) {
      const palette = validatePalette(r.pricePalette)
      args.PricePalette = priceTiers.map((tier) => palette[tier]?.slice(1) ?? 'auto').join(',')
    }
    if (r.leagueMode) args.LeagueMode = r.leagueMode
    if (r.gameVersion === 'poe2') {
      args.PoeNinjaLeague = r.poeNinjaLeague
      args.IslandRumourHints = r.islandRumourHints
      args.TabletPrices = r.tabletPrices ?? true
      args.TabletAffixPrices = r.tabletAffixPrices ?? true
      args.TabletAffixColors = r.tabletAffixColors ?? true
    }
  }
  return args
}
export function appendTail(previous: string, next: string, limit = 160_000): string {
  return (previous + next).slice(-limit)
}
