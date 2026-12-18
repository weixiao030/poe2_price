import type { OperationResult, PatchRequest } from './types'

export type TabletLayerStatus = 'applied' | 'unavailable' | 'unknown' | 'disabled'
export type Poe1PriceNotice = 'uniques-unavailable' | 'partial' | 'cached'
export type Poe2PriceNotice = 'core' | 'cached' | 'runtime-failed'

// Show only the bounds that made it into this update. Historical records
// and truncated logs that lack a complete line simply omit the detail.
export function poe1PriceBands(result: OperationResult | undefined) {
  if (
    !result || result.gameVersion !== 'poe1' || result.operation !== 'update' ||
    result.exitCode !== 0 || result.cancelled || result.skipped || result.poe1PriceNotice === 'cached'
  ) return []
  const bands = []
  for (const line of (result.stdout || '').split(/\r?\n/)) {
    const match = /^\[进度\] POE1 (通货|传奇)动态分档：高价 C ≥ (\d+(?:\.\d+)?)C，顶价 D ≥ (\d+(?:\.\d+)?)D$/.exec(line)
    if (!match || (match[1] === '传奇' && result.poe1PriceNotice === 'uniques-unavailable')) continue
    bands.push({ name: match[1], highC: match[2], topD: match[3] })
  }
  return bands
}

export function tabletStatusForRequest(
  request: PatchRequest,
  status: TabletLayerStatus | undefined
): TabletLayerStatus | undefined {
  if (
    request.operation !== 'update' ||
    request.gameVersion !== 'poe2' ||
    request.tabletAffixPrices === false
  )
    return undefined
  return status === 'disabled' ? 'unknown' : (status ?? 'unknown')
}

export function operationFailure(result: OperationResult | undefined): string | undefined {
  if (
    result?.gameVersion === 'poe2' && result.operation === 'update' &&
    !result.cancelled && !result.skipped && result.exitCode !== 0 &&
    result.poe2PriceNotice === 'runtime-failed'
  ) return '物价引擎重试后仍异常退出。请重启电脑后再试，若仍失败，请提供诊断包。'
  return undefined
}

export function operationWarning(result: OperationResult | undefined): string | undefined {
  if (!result || result.cancelled || result.skipped || result.exitCode !== 0) return undefined
  if (result.operation === 'update' && result.gameVersion === 'poe1') {
    if (result.poe1PriceNotice === 'uniques-unavailable')
      return '通货已更新，传奇价格未能更新。请查看日志后重试。'
    if (result.poe1PriceNotice === 'partial')
      return '部分行情获取失败，已写入可用报价。请稍后重试。'
    if (result.poe1PriceNotice === 'cached')
      return '实时更新失败，已使用这个客户端的同赛季缓存。请稍后重试。'
  }
  if (result.operation === 'update' && result.gameVersion === 'poe2') {
    if (result.poe2PriceNotice === 'cached')
      return '实时构建失败，已写入同赛季的核心价格缓存。传奇和碑牌未更新。'
    if (result.poe2PriceNotice === 'core')
      return '完整构建失败，已按精简范围写入补丁。传奇和碑牌未更新。'
  }
  if (result.tabletAffixes === 'unavailable')
    return '补丁已写入，但碑牌词缀未生效，请重试；详情见日志。'
  if (result.tabletAffixes === 'unknown')
    return '补丁已写入，但未能确认碑牌词缀结果，请查看日志后重试。'
  if (result.wholeTablets === 'unavailable' || result.wholeTablets === 'unknown')
    return '补丁已写入，但碑牌价格未完整生效，请查看日志后重试。'
  return undefined
}

export function wholeTabletStatusForRequest(
  request: PatchRequest,
  status: TabletLayerStatus | undefined
): TabletLayerStatus | undefined {
  if (
    request.operation !== 'update' ||
    request.gameVersion !== 'poe2' ||
    request.tabletPrices === false
  )
    return undefined
  return status === 'disabled' ? undefined : status
}
