import { computed, ref, shallowRef } from 'vue'
import { defineStore } from 'pinia'
import type {
  AppSettings,
  AppSnapshot,
  GameClient,
  LeagueOption,
  LeagueScope,
  OperationResult,
  PatchRequest,
  ProgressEvent
} from '../../shared/types'

export const useAppStore = defineStore('app', () => {
  const state = ref<AppSnapshot>({
    settings: {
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
    },
    history: [],
    active: null,
    version: '',
    nextUpdate: null,
    autoUpdateStatus: '',
    autoStartStatus: ''
  })
  const loading = ref(true),
    busy = ref(false),
    error = ref(''),
    querying = ref(false),
    leagueLoading = ref(false)
  const client = ref<GameClient | null>(null),
    clients = ref<GameClient[]>([]),
    leagues = ref<LeagueOption[]>([]),
    selectedLeague = ref<string>('__auto__')
  const leagueFetchNotice = ref('')
  const leagueSaving = ref(false)
  const pendingSaves = ref(0)
  const saving = computed(() => pendingSaves.value > 0)
  const saveError = ref(false)
  let saveQueue: Promise<unknown> = Promise.resolve()
  const events = shallowRef<ProgressEvent[]>([])
  const background = ref<string | null>(null)
  const running = computed(() => busy.value || !!state.value.active)
  const settings = computed(() => state.value.settings)
  const directory = computed(() => settings.value.directories[settings.value.gameVersion])
  const leagueScope = computed<LeagueScope>(
    () => `${settings.value.gameVersion}-${client.value?.isChina ? 'china' : 'international'}`
  )
  const league = computed(() =>
    selectedLeague.value === '__auto__'
      ? leagues.value.find((x) => x.IsCurrent)
      : leagues.value.find((x) => x.Value === selectedLeague.value)
  )
  const poe1ReferenceOnly = computed(
    () => settings.value.gameVersion === 'poe1' && settings.value.patchScope === 'uniques'
  )
  const leagueNotice = computed(() => {
    if (leagueFetchNotice.value) return leagueFetchNotice.value
    if (
      poe1ReferenceOnly.value &&
      (league.value?.PriceDataStatus === 'empty' || league.value?.PriceDataStatus === 'pending')
    )
      return '本服暂无通货报价，传奇仍可使用对应赛季的 poe.ninja 参考价。'
    if (league.value?.PriceDataStatus === 'pending' && settings.value.gameVersion === 'poe1')
      return '国服本赛季暂未提供有效的通货报价，请稍后刷新。'
    if (league.value?.PriceDataStatus === 'pending')
      return '国服普通物价暂未提供有效报价。可选“岛屿传言提示”并开启碑牌选项单独更新，这会清除旧通货与传奇标价。'
    if (league.value?.PriceDataStatus === 'empty')
      return '所选赛季已确认暂无行情数据，请选择其他赛季或稍后刷新。'
    return ''
  })
  const leagueOptions = computed(() => [
    {
      label:
        league.value && selectedLeague.value === '__auto__'
          ? `自动跟随最新赛季（${league.value.Label.replace(/（最新）$/, '')}）`
          : '自动跟随最新赛季',
      value: '__auto__'
    },
    ...leagues.value
      .filter((x) => x.PriceDataStatus !== 'empty' || poe1ReferenceOnly.value)
      .map((x) => ({ label: x.Label, value: x.Value }))
  ])
  const logText = computed(() => events.value.map((e) => e.message).join(''))
  let generation = 0,
    leagueGeneration = 0,
    initGeneration = 0,
    disposed = false,
    initializing = false,
    flush: ReturnType<typeof setTimeout> | undefined
  let pending: ProgressEvent[] = [],
    bufferedProgress: ProgressEvent[] = [],
    detach: (() => void)[] = []
  function push(event: ProgressEvent) {
    if (initializing) {
      bufferedProgress.push(event)
      return
    }
    // Automatic updates start outside run(). Do not carry an earlier run's
    // warnings over into this run's visible log or its exported text.
    const last = pending.at(-1) ?? events.value.at(-1)
    if (last && last.runId !== event.runId) clearLog()
    pending.push(event)
    // Coalesce output bursts so the renderer updates at most ten times a second.
    if (!flush)
      flush = setTimeout(() => {
        const merged = [...events.value, ...pending]
        const kept: ProgressEvent[] = []
        let size = 0
        for (let i = merged.length - 1; i >= 0 && kept.length < 600; i--) {
          const item = merged[i]
          const remaining = 160_000 - size
          if (remaining <= 0) break
          if (item.message.length <= remaining) {
            kept.push(item)
            size += item.message.length
          } else {
            kept.push({ ...item, message: item.message.slice(-remaining) })
            size = 160_000
            break
          }
        }
        events.value = kept.reverse()
        pending = []
        flush = undefined
      }, 100)
  }
  function clearLog() {
    clearTimeout(flush)
    flush = undefined
    pending = []
    events.value = []
  }
  async function init() {
    const token = ++initGeneration
    disposed = false
    initializing = true
    bufferedProgress = []
    try {
      if (!window.desktop) throw new Error('请通过桌面应用启动，此页面需要本地运行环境。')
      detach.forEach((fn) => fn())
      detach = [
        window.desktop.onSnapshot((value) => {
          state.value = value
        }),
        window.desktop.onProgress(push)
      ]
      const initial = await window.desktop.getSnapshot()
      if (disposed || token !== initGeneration) return
      state.value = initial
      initializing = false
      void window.desktop
        .getBackground()
        .then((value) => {
          if (!disposed && token === initGeneration) background.value = value
        })
        .catch((e) => {
          if (!disposed && token === initGeneration) error.value = String(e.message || e)
        })
      if (state.value.active?.logTail)
        push({
          runId: state.value.active.runId,
          stream: 'system',
          message: state.value.active.logTail,
          at: new Date().toISOString()
        })
      const buffered = bufferedProgress
      bufferedProgress = []
      for (const item of buffered) push(item)
      if (directory.value)
        void inspect().catch((e) => {
          if (!disposed && token === initGeneration) error.value = String(e.message || e)
        })
    } catch (e) {
      if (!disposed && token === initGeneration) error.value = String((e as Error).message || e)
    } finally {
      initializing = false
      if (!disposed && token === initGeneration) loading.value = false
    }
  }
  function dispose() {
    disposed = true
    initializing = false
    ++initGeneration
    detach.forEach((fn) => fn())
    detach = []
    clearTimeout(flush)
    flush = undefined
    pending = []
    bufferedProgress = []
  }
  async function save(
    patch: Partial<AppSettings> | ((current: AppSettings) => Partial<AppSettings>)
  ) {
    pendingSaves.value++
    const task = saveQueue.then(async () => {
      const resolved = typeof patch === 'function' ? patch(state.value.settings) : patch
      // Settings are JSON data; remove nested Vue proxies before crossing Electron IPC.
      const input = JSON.parse(JSON.stringify(resolved))
      state.value.settings = await window.desktop.saveSettings(input)
      saveError.value = false
    })
    saveQueue = task.catch(() => {})
    try {
      await task
    } catch (error) {
      saveError.value = true
      throw error
    } finally {
      pendingSaves.value--
    }
  }
  function restoreLeagueSelection() {
    const preference = settings.value.leagueSelections?.[leagueScope.value]
    selectedLeague.value =
      preference?.mode === 'fixed' && preference.option ? preference.option.Value : '__auto__'
    leagues.value = preference?.mode === 'fixed' && preference.option ? [preference.option] : []
    leagueFetchNotice.value = ''
  }
  async function selectLeague(value: string) {
    const scope = leagueScope.value
    const option = leagues.value.find((item) => item.Value === value)
    if (value !== '__auto__' && !option) return
    leagueSaving.value = true
    try {
      await save((current) => ({
        leagueSelections: {
          ...current.leagueSelections,
          [scope]: value === '__auto__' ? { mode: 'auto' } : { mode: 'fixed', option }
        }
      }))
      if (scope === leagueScope.value) selectedLeague.value = value
    } catch (e) {
      error.value = String((e as Error).message || e)
    } finally {
      leagueSaving.value = false
    }
  }
  async function inspect() {
    const token = ++generation
    ++leagueGeneration
    leagueLoading.value = false
    client.value = null
    leagues.value = []
    selectedLeague.value = '__auto__'
    leagueFetchNotice.value = ''
    error.value = ''
    if (!directory.value) {
      querying.value = false
      return
    }
    querying.value = true
    try {
      const result = await window.desktop.inspectGame(
        settings.value.gameVersion,
        directory.value,
        settings.value.languageMode
      )
      if (token !== generation) return
      client.value = result
      restoreLeagueSelection()
      void refreshLeagues(false)
    } finally {
      if (token === generation) querying.value = false
    }
  }
  async function discover() {
    if (running.value) throw new Error('已有任务正在执行')
    if (querying.value || saving.value) throw new Error('正在处理当前配置，请稍候')
    const token = ++generation
    const version = settings.value.gameVersion
    querying.value = true
    error.value = ''
    try {
      const found = await window.desktop.discoverGames(version)
      if (token !== generation || settings.value.gameVersion !== version) return
      clients.value = found
    } finally {
      if (token === generation) querying.value = false
    }
  }
  async function selectDirectory(value: string) {
    if (running.value) throw new Error('已有任务正在执行')
    if (querying.value) throw new Error('正在查询游戏目录，请稍候')
    if (saving.value) throw new Error('正在保存配置，请稍候')
    const token = ++generation
    const version = settings.value.gameVersion
    const languageMode = settings.value.languageMode
    querying.value = true
    try {
      const result = await window.desktop.inspectGame(version, value, languageMode)
      if (token !== generation || settings.value.gameVersion !== version) return
      await save((current) => ({
        directories: { ...current.directories, [version]: result.path }
      }))
      if (token !== generation || settings.value.gameVersion !== version) return
      ++leagueGeneration
      client.value = result
      leagues.value = []
      restoreLeagueSelection()
      error.value = ''
      void refreshLeagues(false)
    } finally {
      if (token === generation) querying.value = false
    }
  }
  async function refreshLeagues(forceRefresh = true) {
    if (!client.value) return
    const token = ++leagueGeneration
    const version = settings.value.gameVersion,
      china = client.value.isChina
    leagueLoading.value = true
    leagueFetchNotice.value = ''
    try {
      // A POE1 client change can reuse the short-lived picker catalogue.
      // Explicit refreshes and the update itself always recheck the season.
      const result = await window.desktop.getLeagues(version, china, forceRefresh || version !== 'poe1')
      if (token !== leagueGeneration) return
      const previous = league.value
      leagues.value = result
      if (
        selectedLeague.value !== '__auto__' &&
        previous &&
        !result.some((x) => x.Value === selectedLeague.value)
      )
        leagues.value = [...result, previous]
      if (result.some((x) => x.DiscoveryFallback))
        leagueFetchNotice.value = '赛季列表刷新失败，已保留上次获取的赛季。'
    } catch (e) {
      if (token === leagueGeneration) {
        leagueFetchNotice.value = leagues.value.length
          ? '赛季列表刷新失败，已保留当前选择。'
          : '赛季列表暂不可用，执行更新时将自动重试。'
      }
    } finally {
      if (token === leagueGeneration) leagueLoading.value = false
    }
  }
  function prepareRequest(operation: PatchRequest['operation']): PatchRequest {
    if (running.value) throw new Error('已有任务正在执行')
    if (querying.value) throw new Error('正在查询游戏目录，请稍候')
    if (!client.value) throw new Error('请先选择有效的游戏目录')
    if (leagueSaving.value) throw new Error('正在保存赛季选择，请稍候')
    if (saving.value) throw new Error('正在保存配置，请稍候')
    return {
      operation,
      gameVersion: settings.value.gameVersion,
      gameDirectory: client.value.path,
      languageMode: settings.value.languageMode,
      patchScope: settings.value.patchScope,
      poe1PriceColors: settings.value.poe1PriceColors ?? true,
      poe2PriceColors: settings.value.poe2PriceColors ?? true,
      pricePalette: { ...settings.value.pricePalette },
      tabletPrices: settings.value.tabletPrices ?? true,
      tabletAffixPrices: settings.value.tabletAffixPrices ?? true,
      tabletAffixColors: settings.value.tabletAffixColors ?? true,
      islandRumourHints: settings.value.gameVersion === 'poe2' && settings.value.islandRumourHints,
      league:
        settings.value.gameVersion === 'poe1'
          ? league.value?.PoeNinjaLeague || ''
          : league.value?.ScoutLeague || '',
      poeNinjaLeague: league.value?.PoeNinjaLeague || '',
      poeCurrencySeason: league.value?.PoeCurrencySeason || '',
      leagueIsCurrent: league.value?.IsCurrent ?? true,
      leagueMode: selectedLeague.value === '__auto__' ? 'auto' : 'fixed'
    }
  }
  async function run(confirmedRequest: PatchRequest): Promise<OperationResult> {
    if (running.value) throw new Error('已有任务正在执行')
    const request = { ...confirmedRequest }
    clearLog()
    busy.value = true
    error.value = ''
    try {
      const result = await window.desktop.runOperation(request)
      if (
        result.exitCode === 0 &&
        (request.operation === 'localize' || request.languageMode !== settings.value.languageMode)
      )
        void inspect().catch((e) => {
          error.value = String(e.message || e)
        })
      return result
    } finally {
      busy.value = false
    }
  }
  return {
    prepareRequest,
    state,
    settings,
    loading,
    error,
    querying,
    leagueLoading,
    leagueSaving,
    saving,
    saveError,
    leagueNotice,
    leagueOptions,
    client,
    clients,
    leagues,
    selectedLeague,
    league,
    events,
    running,
    directory,
    logText,
    init,
    dispose,
    save,
    inspect,
    discover,
    selectDirectory,
    refreshLeagues,
    selectLeague,
    run,
    clearLog,
    background
  }
})
