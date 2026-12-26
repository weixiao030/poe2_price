import { test } from 'node:test'
import assert from 'node:assert/strict'
import { fileURLToPath } from 'node:url'
import { argsFor, defaults, settingsPatch, validateRequest } from '../src/main/policy'
import { currentAutoUpdateRequest, restoreConfirmedUpdate } from '../src/main/auto-update'
import { hasPatchContent, hasPriceContent } from '../src/shared/patch-options'
import {
  tabletStatusForRequest,
  wholeTabletStatusForRequest
} from '../src/shared/operation-outcome'
// @ts-expect-error Shared JavaScript clock/worker harness.
import { createHarness, request } from '../scripts/auto-update-harness.mjs'

test('POE1 price colors default on and follow manual and scheduled preferences independently', () => {
  const first = validateRequest({ ...request, gameVersion: 'poe1' })
  assert.equal(argsFor(first).PriceColors, true)
  const confirmed = { request: first, installKind: 'POE1-Intl-Bundles2' }
  for (const poe1PriceColors of [false, true]) {
    const patch = settingsPatch({ poe1PriceColors })
    const current = currentAutoUpdateRequest(confirmed, {
      ...defaults,
      gameVersion: 'poe1',
      directories: { poe1: first.gameDirectory, poe2: '' },
      ...patch
    })!
    assert.equal(argsFor(current).PriceColors, poe1PriceColors)
    assert.equal(argsFor(validateRequest({ ...first, ...patch })).PriceColors, poe1PriceColors)
    assert.equal(argsFor({ ...current, gameVersion: 'poe2' }).PriceColors, true)
    assert.equal('PriceColors' in argsFor({ ...current, operation: 'restore' }), false)
  }
  assert.throws(() => settingsPatch({ poe1PriceColors: 'false' }))
  assert.throws(() => validateRequest({ ...first, poe1PriceColors: 0 }))
})

test('POE2 price colors default on and follow manual and scheduled preferences independently', () => {
  const first = validateRequest({ ...request, gameVersion: 'poe2' })
  assert.equal(argsFor(first).PriceColors, true)
  const confirmed = { request: first, installKind: 'CN-WeGame-Bundles2' }
  for (const poe2PriceColors of [false, true]) {
    const patch = settingsPatch({ poe2PriceColors, pricePalette: { divine: '#abcdef' } })
    const current = currentAutoUpdateRequest(confirmed, {
      ...defaults,
      gameVersion: 'poe2',
      directories: { poe1: '', poe2: first.gameDirectory },
      ...patch
    })!
    for (const update of [validateRequest({ ...first, ...patch }), current]) {
      assert.equal(argsFor(update).PriceColors, poe2PriceColors)
      assert.equal(
        argsFor(update).PricePalette,
        poe2PriceColors ? 'auto,auto,auto,ABCDEF,auto' : undefined
      )
      assert.equal(argsFor({ ...update, gameVersion: 'poe1' }).PriceColors, true)
      assert.equal('PriceColors' in argsFor({ ...update, operation: 'restore' }), false)
    }
  }
  assert.throws(() => settingsPatch({ poe2PriceColors: 'false' }))
  assert.throws(() => validateRequest({ ...first, poe2PriceColors: 0 }))
})

test('old profiles enable both tablet options, and explicit false survives validation and worker arguments', () => {
  const old = restoreConfirmedUpdate({ request, installKind: 'Intl-Bundles2' })!
  assert.equal(old.request.tabletPrices, true)
  assert.equal(old.request.tabletAffixPrices, true)
  for (const tabletPrices of [true, false])
    for (const tabletAffixPrices of [true, false]) {
      const patch = settingsPatch({ tabletPrices, tabletAffixPrices })
      const validated = validateRequest({ ...request, ...patch })
      assert.equal(argsFor(validated).TabletPrices, tabletPrices)
      assert.equal(argsFor(validated).TabletAffixPrices, tabletAffixPrices)
      assert.equal('TabletPrices' in argsFor({ ...validated, gameVersion: 'poe1' }), false)
    }
  assert.throws(() => settingsPatch({ tabletPrices: 'false' }))
  assert.throws(() => validateRequest({ ...request, tabletAffixPrices: 0 }))
  assert.equal(
    tabletStatusForRequest({ ...request, tabletAffixPrices: false }, 'disabled'),
    undefined
  )
  assert.equal(
    wholeTabletStatusForRequest({ ...request, tabletPrices: false }, 'disabled'),
    undefined
  )
})

test('tablet affix colors default on, keep the palette and only affect POE2 updates', () => {
  const legacy = restoreConfirmedUpdate({ request, installKind: 'CN-WeGame-Bundles2' })!
  assert.equal(legacy.request.tabletAffixColors, true)
  assert.equal(defaults.tabletAffixColors, true)
  for (const tabletAffixColors of [false, true]) {
    const patch = settingsPatch({ tabletAffixColors, pricePalette: { divine: '#abcdef' } })
    const manual = validateRequest({ ...request, ...patch })
    const scheduled = currentAutoUpdateRequest(legacy, {
      ...defaults,
      directories: { poe1: '', poe2: manual.gameDirectory },
      ...patch
    })!
    for (const update of [manual, scheduled]) {
      assert.equal(argsFor(update).TabletAffixColors, tabletAffixColors)
      assert.equal(argsFor(update).TabletAffixPrices, true)
      assert.equal(argsFor(update).PricePalette, 'auto,auto,auto,ABCDEF,auto')
      assert.equal('TabletAffixColors' in argsFor({ ...update, gameVersion: 'poe1' }), false)
      assert.equal('TabletAffixColors' in argsFor({ ...update, operation: 'restore' }), false)
    }
  }
  assert.throws(() => settingsPatch({ tabletAffixColors: 'false' }))
  assert.throws(() => validateRequest({ ...request, tabletAffixColors: 0 }))
})

test('next scheduled update and restart read saved preferences without another manual update', async () => {
  let harness = createHarness(fileURLToPath(new URL('../', import.meta.url)))
  await harness.runOperation(request)
  harness.store.set('settings', {
    ...harness.state.settings,
    patchScope: 'currency',
    tabletPrices: false,
    tabletAffixPrices: true,
    tabletAffixColors: false,
    islandRumourHints: false
  })
  const originalDeadline = harness.deadline()
  harness.schedule()
  assert.equal(harness.deadline(), originalDeadline)
  harness = harness.restart()
  harness.schedule()
  await harness.advance(3_600_000)
  const sent = harness.workerRequests.at(-1)
  assert.equal(sent.automatic, true)
  assert.equal(sent.request.patchScope, 'currency')
  assert.equal(sent.arguments.TabletPrices, false)
  assert.equal(sent.arguments.TabletAffixPrices, true)
  assert.equal(sent.arguments.TabletAffixColors, false)
  assert.equal(sent.arguments.IslandRumourHints, false)
  assert.equal(sent.request.gameDirectory, request.gameDirectory)
})

test('an unconfirmed client pauses automatic writes until selected back or manually confirmed', async () => {
  const harness = createHarness(fileURLToPath(new URL('../', import.meta.url)))
  await harness.runOperation(request)
  harness.store.set('settings', {
    ...harness.state.settings,
    directories: { poe2: 'D:\\AnotherClient' }
  })
  harness.schedule()
  await harness.advance(3_600_000)
  assert.equal(harness.calls, 1)
  assert.equal(harness.deadline(), null)
  assert.match(harness.autoUpdateStatus(), /客户端已切换/)
})

test('saved CN season and language are used; legacy league choices remain until changed', () => {
  const confirmed = { request: validateRequest(request), installKind: 'CN-WeGame-Bundles2' }
  const settings = { ...defaults, directories: { poe1: '', poe2: request.gameDirectory } }
  assert.equal(currentAutoUpdateRequest(confirmed, settings)!.league, request.league)
  const updated = currentAutoUpdateRequest(confirmed, {
    ...settings,
    leagueSelections: {
      'poe2-china': {
        mode: 'fixed',
        option: {
          Value: 'old',
          Label: '旧赛季',
          ScoutLeague: 'old-scout',
          PoeNinjaLeague: 'Old Ninja',
          PoeCurrencySeason: '0.4',
          IsCurrent: false
        }
      }
    }
  })!
  assert.equal(updated.league, 'old-scout')
  assert.equal(updated.poeCurrencySeason, '0.4')
  assert.equal(updated.leagueIsCurrent, false)
  assert.equal(
    currentAutoUpdateRequest(confirmed, {
      ...settings,
      leagueSelections: {
        'poe2-china': { mode: 'auto' }
      }
    })!.leagueMode,
    'auto'
  )
})

test('tablets remain valid price content without ordinary currency or uniques', async () => {
  for (const tabletPrices of [false, true])
    for (const tabletAffixPrices of [false, true]) {
      const options = {
        ...defaults,
        patchScope: 'none' as const,
        islandRumourHints: false,
        tabletPrices,
        tabletAffixPrices
      }
      assert.equal(hasPriceContent(options), tabletPrices || tabletAffixPrices)
      assert.equal(hasPatchContent(options), tabletPrices || tabletAffixPrices)
      assert.equal(hasPatchContent({ ...options, islandRumourHints: true }), true)
      const harness = createHarness(fileURLToPath(new URL('../', import.meta.url)))
      const result = await harness.runOperation({ ...request, ...options })
      assert.equal(result.exitCode === 0, tabletPrices || tabletAffixPrices)
    }
  assert.equal(hasPriceContent({ ...defaults, gameVersion: 'poe1', patchScope: 'none' }), false)
})

test('shared palette follows both games and resets on the next scheduled update', () => {
  const patch = settingsPatch({ pricePalette: { low: '#0011ff', divine: '#0c00a9' } })
  for (const gameVersion of ['poe1', 'poe2'] as const) {
    const manual = validateRequest({ ...request, gameVersion, ...patch })
    assert.equal(argsFor(manual).PricePalette, '0011FF,auto,auto,0C00A9,auto')
    assert.equal(argsFor({ ...manual, operation: 'restore' }).PricePalette, undefined)
    const confirmed = { request: manual, installKind: 'Intl-Bundles2' }
    const settings = {
      ...defaults,
      gameVersion,
      directories: { poe1: manual.gameDirectory, poe2: manual.gameDirectory }
    }
    assert.equal(argsFor(currentAutoUpdateRequest(confirmed, settings)!).PricePalette, undefined)
    const changed = currentAutoUpdateRequest(confirmed, {
      ...settings,
      pricePalette: { topDivine: '#888888' }
    })
    assert.equal(argsFor(changed!).PricePalette, 'auto,auto,auto,auto,888888')
    if (gameVersion === 'poe1')
      assert.equal(argsFor({ ...manual, poe1PriceColors: false }).PricePalette, undefined)
    else assert.equal(argsFor({ ...manual, poe2PriceColors: false }).PricePalette, undefined)
  }
  for (const pricePalette of [
    null,
    [],
    { chaos: '' },
    { low: 3 },
    { fire: '#111111' },
    { divine: '<rare>' }
  ]) {
    assert.throws(() => settingsPatch({ pricePalette }))
    assert.throws(() => validateRequest({ ...request, pricePalette }))
  }
})
