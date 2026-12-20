import { test } from 'node:test'
import assert from 'node:assert/strict'
import { OperationOutput } from '../src/main/operation-output'
import { operationFailure, operationWarning, poe1PriceBands, tabletStatusForRequest, wholeTabletStatusForRequest } from '../src/shared/operation-outcome'
import type { OperationResult, PatchRequest } from '../src/shared/types'

const request = { operation: 'update', gameVersion: 'poe2', patchScope: 'all' } as PatchRequest
const result = { exitCode: 0, cancelled: false, ...request } as OperationResult

test('POE2 distinguishes cache, core-only and a terminal engine failure across log chunks', () => {
  for (const [kind, description] of [
    ['cached', /同赛季的核心价格缓存/],
    ['core', /完整构建失败/],
    ['runtime-failed', /重试后仍异常退出/]
  ] as const) {
    const marker = '__POE2_PRICES__' + kind + '\r\n'
    for (let i = 0; i <= marker.length; i++) {
      const output = new OperationOutput()
      output.write('正文 __POE2_PRICES__core\n__POE2_PRICES__invalid\n')
      assert.equal(output.poe2PriceNotice, undefined)
      output.write(marker.slice(0, i))
      output.write(marker.slice(i) + '__POE_TABLET_LAYER__unavailable\n' + '日志'.repeat(20_000))
      output.end()
      assert.equal(output.poe2PriceNotice, kind)
      const failed = kind === 'runtime-failed'
      const saved: OperationResult = JSON.parse(JSON.stringify({
        ...result, exitCode: failed ? 1 : 0, poe2PriceNotice: output.poe2PriceNotice,
        tabletAffixes: output.tabletAffixes
      }))
      const report = failed ? operationFailure : operationWarning
      assert.match(report(saved)!, description)
      assert.equal((failed ? operationWarning : operationFailure)(saved), undefined)
      for (const change of [
        { cancelled: true }, { skipped: true }, { gameVersion: 'poe1' },
        { operation: 'restore' }, { exitCode: failed ? 0 : 1 }
      ] as const)
        assert.equal(report({ ...saved, tabletAffixes: undefined, ...change }), undefined)
    }
  }
})

test('POE1 displays the separate thresholds only for successfully written layers', () => {
  const saved = {
    ...result, gameVersion: 'poe1' as const,
    stdout: '前面的日志\r\n[进度] POE1 通货动态分档：高价 C ≥ 14.2C，顶价 D ≥ 8.05D\r\n' +
      '[进度] POE1 传奇动态分档：高价 C ≥ 8C，顶价 D ≥ 11.92D\n'
  }
  const base = { name: '通货', highC: '14.2', topD: '8.05' }
  const unique = { name: '传奇', highC: '8', topD: '11.92' }
  assert.deepEqual(poe1PriceBands(saved), [base, unique])
  assert.deepEqual(poe1PriceBands({ ...saved, poe1PriceNotice: 'uniques-unavailable' }), [base])
  assert.deepEqual(poe1PriceBands({ ...saved, poe1PriceNotice: 'cached' }), [])
  assert.deepEqual(poe1PriceBands({ ...saved, gameVersion: 'poe2' }), [])
  assert.deepEqual(poe1PriceBands({ ...saved, cancelled: true }), [])
  assert.deepEqual(poe1PriceBands({ ...saved, operation: 'restore' }), [])
  assert.deepEqual(poe1PriceBands({ ...saved, exitCode: 1 }), [])
})

test('POE1 degraded or cached prices are visible in history without affecting other tasks', () => {
  for (const [kind, description] of [
    ['uniques-unavailable', /传奇价格未能更新/],
    ['partial', /部分行情/],
    ['cached', /同赛季缓存/]
  ] as const) {
    const marker = '__POE1_PRICES__' + kind + '\r\n'
    for (let i = 0; i <= marker.length; i++) {
      const output = new OperationOutput()
      output.write('操作完成\n' + marker.slice(0, i))
      output.write(marker.slice(i) + '正文 __POE1_PRICES__partial\n__POE1_PRICES__invalid\n')
      output.end()
      assert.equal(output.poe1PriceNotice, kind)
      const saved = { ...result, gameVersion: 'poe1' as const, poe1PriceNotice: output.poe1PriceNotice }
      assert.match(operationWarning(JSON.parse(JSON.stringify(saved)))!, description)
      assert.equal(operationWarning({ ...saved, gameVersion: 'poe2' }), undefined)
      assert.equal(operationWarning({ ...saved, operation: 'restore' }), undefined)
      assert.equal(operationWarning({ ...saved, exitCode: 1 }), undefined)
      assert.equal(operationWarning({ ...saved, cancelled: true }), undefined)
    }
  }
})

test('final tablet marker survives chunk splits, UTF-8 text and log truncation', () => {
  const marker = '__POE_TABLET_LAYER__unavailable\r\n'
  for (let split = 0; split <= marker.length; split++) {
    const output = new OperationOutput()
    output.write('中文构建日志\r\n' + marker.slice(0, split))
    output.write(marker.slice(split) + '后续日志'.repeat(100_000))
    output.end()
    assert.equal(output.tabletAffixes, 'unavailable')
  }
  const output = new OperationOutput()
  output.write('quoted __POE_TABLET_LAYER__applied\n__POE_TABLET_LAYER__invalid\n')
  assert.equal(output.tabletAffixes, undefined)
  output.write('__POE_TABLET_LAYER__applied')
  output.end()
  assert.equal(output.tabletAffixes, 'applied')
})

test('only requested POE2 tablet layers are interpreted', () => {
  for (const patchScope of ['all', 'currency', 'uniques', 'none'] as const) {
    assert.equal(tabletStatusForRequest({ ...request, patchScope }, undefined), 'unknown')
    assert.equal(tabletStatusForRequest({ ...request, patchScope }, 'disabled'), 'unknown')
    assert.equal(tabletStatusForRequest({ ...request, patchScope }, 'applied'), 'applied')
  }
  for (const change of [
    { tabletAffixPrices: false },
    { gameVersion: 'poe1' },
    { operation: 'restore' },
    { operation: 'localize' }
  ])
    assert.equal(
      tabletStatusForRequest({ ...request, ...change } as PatchRequest, 'unavailable'),
      undefined
    )
})

test('partial results remain visible after saving history, without overriding failure or cancellation', () => {
  const partial = { ...result, tabletAffixes: 'unavailable' as const }
  assert.match(operationWarning(JSON.parse(JSON.stringify(partial)))!, /^补丁已写入，但碑牌词缀未生效/)
  assert.match(operationWarning({ ...result, tabletAffixes: 'unknown' })!, /未能确认/)
  assert.equal(operationWarning({ ...result, tabletAffixes: 'applied' }), undefined)
  assert.equal(operationWarning(result), undefined) // Existing history has no layer field.
  for (const change of [{ cancelled: true }, { skipped: true }, { exitCode: 1 }])
    assert.equal(operationWarning({ ...partial, ...change }), undefined)
})

test('whole tablet result is independent of affix success and works for uniques-only', () => {
  for (let split = 0; split < 40; split++) {
    const marker = '__POE_WHOLE_TABLETS__unavailable\r\n'
    const output = new OperationOutput()
    output.write('__POE_TABLET_LAYER__applied\n' + marker.slice(0, split))
    output.write(marker.slice(split) + '日志'.repeat(10000))
    output.end()
    assert.equal(output.wholeTablets, 'unavailable')
    assert.equal(output.tabletAffixes, 'applied')
    assert.match(operationWarning({ ...result, ...output })!, /^补丁已写入，但碑牌价格未完整生效/)
  }
  for (const patchScope of ['all', 'currency', 'uniques', 'none'] as const)
    assert.equal(wholeTabletStatusForRequest({ ...request, patchScope }, 'unavailable'), 'unavailable')
  assert.equal(wholeTabletStatusForRequest(request, 'disabled'), undefined)
  assert.equal(wholeTabletStatusForRequest(request, undefined), undefined)
  assert.equal(wholeTabletStatusForRequest({ ...request, tabletPrices: false }, 'unavailable'), undefined)
  assert.equal(wholeTabletStatusForRequest({ ...request, gameVersion: 'poe1' }, 'unavailable'), undefined)
  assert.equal(operationWarning({ ...result, wholeTablets: 'applied' }), undefined)
  assert.equal(operationWarning({ ...result, wholeTablets: 'unavailable', cancelled: true }), undefined)
})

test('language mode localization marker survives chunk splits and log truncation', () => {
  const marker = '__POE_LANGUAGE_MODE__localization\r\n'
  for (let split = 0; split <= marker.length; split++) {
    const output = new OperationOutput()
    output.write('中文检查\r\n' + marker.slice(0, split))
    output.write(marker.slice(split) + '后续日志'.repeat(50_000))
    output.end()
    assert.equal(output.languageMode, 'localization')
  }
})
