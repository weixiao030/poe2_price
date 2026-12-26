<script setup lang="ts">
import { computed, defineAsyncComponent, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { Icon } from '@iconify/vue'
import {
  NAlert,
  NButton,
  NCheckbox,
  NEmpty,
  NInput,
  NModal,
  NSelect,
  NSpin,
  NSwitch,
  NTag,
  useDialog,
  useMessage
} from 'naive-ui'
import { useAppStore } from './stores/app'
import PricePaletteEditor from './components/PricePaletteEditor.vue'
import UpdateNotice from './components/UpdateNotice.vue'
import { operationFailure, operationWarning, poe1PriceBands } from '../shared/operation-outcome'
import { hasPatchContent, hasPriceContent } from '../shared/patch-options'
import type {
  AppSettings,
  GameVersion,
  Operation,
  OperationResult,
  PatchRequest
} from '../shared/types'
const HistoryPage = defineAsyncComponent(() => import('./components/HistoryPage.vue'))
const SettingsPage = defineAsyncComponent(() => import('./components/SettingsPage.vue'))
const UpdatesPage = defineAsyncComponent(() => import('./components/UpdatesPage.vue'))
const desktop = window.desktop
const app = useAppStore(),
  message = useMessage(),
  dialog = useDialog()
const page = ref<'workspace' | 'history' | 'settings' | 'updates'>('workspace')
const pathsOpen = ref(false),
  manualPath = ref(''),
  searching = ref(false),
  cancelling = ref(false)
const historyDetail = ref<OperationResult | null>(null),
  followLog = ref(true),
  logElement = ref<HTMLElement>()
const title = computed(
  () =>
    ({
      workspace: '物价补丁',
      history: '运行记录',
      settings: '引用设置',
      updates: '检查更新'
    })[page.value]
)
const names = { update: '更新物价', restore: '还原补丁', localize: 'POE1 汉化' }
const canUpdate = computed(
  () =>
    !!app.client &&
    !app.running &&
    !app.querying &&
    !app.leagueSaving &&
    !app.saving &&
    hasPatchContent(app.settings) &&
    (!hasPriceContent(app.settings) || app.selectedLeague === '__auto__' || !!app.league)
)
const sourceLabel = computed(() => {
  if (app.settings.gameVersion === 'poe1') {
    if (app.settings.patchScope === 'uniques') return 'poe.ninja 传奇参考价'
    if (app.client?.isChina && app.settings.patchScope === 'all')
      return 'poecurrency.top · 传奇参考 poe.ninja'
  }
  return app.client?.isChina ? 'poecurrency.top' : 'poe.ninja + poe2scout 补缺'
})
const latest = computed(() => {
  const directory = app.directory.toLowerCase()
  if (!directory) return undefined
  return app.state.history.find(
    (entry) =>
      entry.gameVersion === app.settings.gameVersion &&
      entry.gameDirectory.toLowerCase() === directory
  )
})
const poe2PriceColors = computed(() => app.settings.poe2PriceColors ?? true)
const affixPrices = computed(() => app.settings.tabletAffixPrices ?? true)
const affixColors = computed(() => app.settings.tabletAffixColors ?? true)
const affixColorsDisabled = computed(
  () => app.running || app.saving || !affixPrices.value || !poe2PriceColors.value
)
const priceBands = computed(() => (app.running ? [] : poe1PriceBands(latest.value)))
const saveStatus = computed(() =>
  app.saving ? '正在保存…' : app.saveError ? '保存失败，请重试' : '配置已自动保存'
)
const latestWarning = computed(() => operationWarning(latest.value))
const phase = computed(() => {
  if (!app.running)
    return latest.value
      ? latest.value.cancelled
        ? '任务已取消'
        : latest.value.skipped
          ? '本轮已跳过'
          : latest.value.exitCode === 0
            ? latestWarning.value
              ? '部分完成'
              : '操作已完成'
            : '上次任务未完成'
      : '准备下一次冒险'
  return (
    app.logText
      .split(/\r?\n/)
      .filter((line) => line.trim() && /==>|进度|正在|提取|生成|校验|下载|安装/.test(line))
      .at(-1)
      ?.replace(/^==>\s*/, '')
      .slice(0, 90) || '正在执行，请稍候…'
  )
})
const localeDate = (date: string) => new Date(date).toLocaleString('zh-CN', { hour12: false })
function formatError(error: unknown): string {
  const raw = String((error as Error)?.message || error)
  return raw.replace(/^Error invoking remote method '[^']+':\s*(?:Error:\s*)?/i, '')
}
async function attempt(action: () => Promise<unknown>) {
  try {
    await action()
  } catch (e) {
    message.error(formatError(e), { duration: 6000 })
  }
}
async function save(patch: Partial<AppSettings>) {
  await attempt(() => app.save(patch))
}
async function selectScope(event: Event, patch: Partial<AppSettings>) {
  const input = event.target as HTMLInputElement | null
  try {
    await app.save(patch)
  } catch (e) {
    if (input) input.checked = app.settings.patchScope === patch.patchScope
    message.error(String((e as Error).message || e), { duration: 6000 })
  }
}
async function setVersion(version: GameVersion) {
  await attempt(async () => {
    await app.save({
      gameVersion: version,
      patchScope:
        app.settings.patchScope === 'none' && version === 'poe1' ? 'all' : app.settings.patchScope
    })
    app.clients = []
    await app.inspect()
  })
}
async function browse() {
  await attempt(async () => {
    const path = await desktop.pickGameDirectory()
    if (path) {
      await app.selectDirectory(path)
      pathsOpen.value = false
    }
  })
}
async function browseFile() {
  await attempt(async () => {
    const path = await desktop.pickGameFile()
    if (path) {
      await app.selectDirectory(path)
      pathsOpen.value = false
    }
  })
}
async function discover() {
  searching.value = true
  await attempt(async () => {
    await app.discover()
    pathsOpen.value = true
    if (!app.clients.length) message.info('未发现客户端，可以手动选择游戏目录')
  })
  searching.value = false
}
async function execute(request: PatchRequest) {
  page.value = 'workspace'
  await attempt(async () => {
    const result = await app.run(request)
    if (result.cancelled) message.warning('任务已停止，请确认游戏文件完整性')
    else if (operationWarning(result))
      message.warning(operationWarning(result)!, { duration: 8000 })
    else if (result.exitCode === 0) message.success(`${names[request.operation]}完成`)
    else message.error(operationFailure(result) || '操作未完成，请查看运行日志', { duration: 8000 })
  })
}
function confirmOperation(operation: Operation) {
  let request: PatchRequest
  try {
    request = app.prepareRequest(operation)
  } catch (error) {
    message.warning(error instanceof Error ? error.message : String(error))
    return
  }
  dialog.warning({
    title:
      operation === 'update'
        ? '确认更新物价'
        : operation === 'restore'
          ? '确认还原补丁'
          : '确认汉化 POE1',
    content: `${app.client?.displayName || ''}\n${request.gameDirectory}\n\n${operation === 'restore' ? `将用此客户端的专属基线还原补丁。${app.settings.autoUpdate ? '每小时自动更新仍保持开启，下一轮会按当前保存的配置重新应用补丁。' : ''}` : operation === 'localize' ? '将下载并校验 POE1 国际服汉化工具。完成后在游戏内选择法文国旗。' : '将按当前配置获取所选赛季价格，清理已关闭项目的旧标注，并写入当前游戏客户端。'}请确认游戏已关闭。`,
    positiveText: '确认执行',
    negativeText: '返回',
    onPositiveClick: () => {
      void execute(request)
    }
  })
}
function stop() {
  const runId = app.state.active?.runId
  if (!runId) return
  dialog.warning({
    title: '停止当前任务？',
    content:
      '如果正在写入游戏文件，强制停止可能留下未完成的补丁。停止后请先尝试还原；无法还原时使用游戏平台校验文件。',
    positiveText: '停止任务',
    negativeText: '继续等待',
    onPositiveClick: () =>
      attempt(async () => {
        if (app.state.active?.runId !== runId) return
        cancelling.value = true
        try {
          if (!(await desktop.cancelOperation(runId)))
            throw new Error('无法停止进程，请等待任务结束')
        } finally {
          cancelling.value = false
        }
      })
  })
}
function scrollLogToLatest() {
  if (followLog.value && logElement.value)
    logElement.value.scrollTop = logElement.value.scrollHeight
}
// The workspace is recreated after navigation; unchanged text must still scroll.
watch([() => app.logText, followLog, logElement], scrollLogToLatest, { flush: 'post' })
watch([() => app.settings.gameVersion, () => app.directory], () => {
  if (!app.running) app.clearLog()
  if (!app.directory && app.client) void app.inspect()
})
const logResizeObserver = new ResizeObserver(scrollLogToLatest)
watch(
  logElement,
  (element) => {
    logResizeObserver.disconnect()
    if (element) logResizeObserver.observe(element)
  },
  { flush: 'post' }
)
onMounted(async () => {
  await app.init()
  await nextTick()
  if (app.state.version && desktop) {
    try {
      await desktop.softwareUiReady()
    } catch {
      /* Startup receipt notification never blocks the workspace. */
    }
  }
})
onUnmounted(() => {
  logResizeObserver.disconnect()
  app.dispose()
})
</script>

<template>
  <div class="shell">
    <UpdateNotice @open="page = 'updates'" />
    <aside class="sidebar">
      <div class="brand">
        <img src="./icon.png" alt="" />
        <div><strong>物价补丁</strong><span>PATH OF EXILE 1 / 2</span></div>
      </div>
      <div class="nav-caption">工作空间</div>
      <nav aria-label="主导航">
        <button :class="['nav-item', { active: page === 'workspace' }]" @click="page = 'workspace'">
          <Icon icon="ph:squares-four" />物价补丁
        </button>
        <button :class="['nav-item', { active: page === 'history' }]" @click="page = 'history'">
          <Icon icon="ph:clock-counter-clockwise" />运行记录<span
            v-if="app.state.history.length"
            class="count"
            >{{ app.state.history.length }}</span
          >
        </button>
        <button :class="['nav-item', { active: page === 'settings' }]" @click="page = 'settings'">
          <Icon icon="ph:sliders-horizontal" />引用设置
        </button>
        <button :class="['nav-item', { active: page === 'updates' }]" @click="page = 'updates'">
          <Icon icon="ph:download-simple" />检查更新
        </button>
      </nav>
      <div class="sidebar-bottom">
        <button
          class="sidebar-feedback"
          title="复制群号"
          @click="
            attempt(async () => {
              await desktop.copyFeedbackGroup()
              message.success('已复制群号 168887742')
            })
          "
        >
          <Icon icon="ph:chat-circle-dots" /><span>聊天/bug反馈群:<strong>168887742</strong></span>
        </button>
        <div class="version-line">
          <span>桌面版 v{{ app.state.version }}</span
          ><span>Windows</span>
        </div>
      </div>
    </aside>
    <main class="main">
      <header class="topbar">
        <div class="breadcrumb">
          工作空间<Icon icon="ph:caret-right" /><b>{{ title }}</b>
        </div>
        <span :class="['live-status', { running: app.running }]">{{
          app.running ? '任务执行中' : '本地工作台'
        }}</span>
      </header>
      <div v-if="app.loading" class="loading-state">
        <n-spin size="large" />
        <p>正在加载工作台…</p>
      </div>
      <div v-else class="page-body" :class="{ 'updates-body': page === 'updates' }">
        <div class="page-heading">
          <div>
            <h1>{{ title }}</h1>
            <p>
              {{
                page === 'workspace'
                  ? '让价值一目了然，把时间留给探索。'
                  : page === 'history'
                    ? '每次更新与还原，都有迹可循。'
                    : page === 'updates'
                      ? '查看版本变化，一键获取新的改进。'
                      : '按你的习惯，安排这间工作台。'
              }}
            </p>
          </div>
          <n-tag v-if="app.running" type="warning" :bordered="false"
            >正在执行
            {{ app.state.active ? names[app.state.active.request.operation] : '任务' }}</n-tag
          >
        </div>
        <n-alert v-if="app.error" class="mb-4" type="error" closable @close="app.error = ''">{{
          app.error
        }}</n-alert>
        <template v-if="page === 'workspace'">
          <section class="client-panel">
            <div class="client-title">
              <div class="client-icon"><Icon icon="ph:game-controller" /></div>
              <div>
                <span class="small-label">当前客户端</span>
                <h2>
                  {{ app.settings.gameVersion === 'poe2' ? 'Path of Exile 2' : 'Path of Exile' }}
                </h2>
              </div>
              <div class="game-switch" aria-label="游戏版本">
                <button
                  :class="{ selected: app.settings.gameVersion === 'poe2' }"
                  :disabled="app.running || app.querying || app.saving || app.leagueSaving"
                  @click="setVersion('poe2')"
                >
                  POE 2</button
                ><button
                  :class="{ selected: app.settings.gameVersion === 'poe1' }"
                  :disabled="app.running || app.querying || app.saving || app.leagueSaving"
                  @click="setVersion('poe1')"
                >
                  POE 1
                </button>
              </div>
            </div>
            <div class="client-path">
              <Icon icon="ph:folder-open" /><span :title="app.directory">{{
                app.directory || '选择游戏目录，开始配置你的物价补丁'
              }}</span
              ><n-button
                size="small"
                :disabled="app.running || app.querying || app.saving || app.leagueSaving"
                @click="browse"
                >{{ app.directory ? '更换目录' : '选择目录' }}</n-button
              ><n-button
                size="small"
                secondary
                :loading="searching"
                :disabled="app.running || app.querying || app.saving || app.leagueSaving"
                @click="discover"
                >自动识别</n-button
              >
            </div>
            <div class="client-market">
              <div v-if="app.client" class="client-meta">
                <n-tag size="small" type="success" :bordered="false">目录已识别</n-tag
                ><span>{{ app.client.displayName }}</span
                ><span>{{ app.client.language }}</span>
              </div>
              <div v-else class="client-meta">
                <n-spin v-if="app.querying" size="small" /><span>{{
                  app.querying
                    ? '正在识别客户端，请稍候…'
                    : '支持官服 GGPK、Steam / Epic 与国服 WeGame'
                }}</span>
              </div>
              <div class="form-field">
                <label for="league">价格赛季</label>
                <div class="field-inline">
                  <n-select
                    id="league"
                    :value="app.selectedLeague"
                    @update:value="app.selectLeague"
                    :options="app.leagueOptions"
                    :loading="app.leagueLoading"
                    :disabled="app.running || !app.client || app.leagueLoading || app.leagueSaving"
                    :placeholder="app.client ? '选择价格赛季' : '先选择客户端'"
                  /><n-button
                    quaternary
                    circle
                    :loading="app.leagueLoading"
                    :disabled="app.running || !app.client || app.leagueLoading || app.leagueSaving"
                    title="刷新赛季"
                    aria-label="刷新赛季"
                    @click="app.refreshLeagues()"
                    ><Icon icon="ph:arrows-clockwise"
                  /></n-button>
                </div>
                <p class="field-help">
                  {{
                    app.client ? `价格来源：${sourceLabel}` : '识别客户端后，自动加载对应服区赛季。'
                  }}
                </p>
              </div>
              <n-alert v-if="app.leagueNotice" type="info" class="mb-4">{{
                app.leagueNotice
              }}</n-alert>
            </div>
          </section>
          <div class="workspace-grid">
            <section class="panel configuration">
              <div class="panel-heading">
                <h2>补丁内容</h2>
                <span role="status" aria-live="polite">{{ saveStatus }}</span>
              </div>
              <fieldset class="scope-field" :disabled="app.running || app.saving">
                <legend>更新范围</legend>
                <div
                  class="scope-list"
                  :class="{ 'poe1-scopes': app.settings.gameVersion === 'poe1' }"
                >
                  <label
                    v-for="item in [
                      ['all', '通货与传奇', '通货与传奇装备参考价格'],
                      ['currency', '通货', '通货与可交易物品'],
                      ['uniques', '传奇', '传奇装备参考价格']
                    ] as const"
                    :key="item[0]"
                    :class="['scope-option', { selected: app.settings.patchScope === item[0] }]"
                    ><input
                      type="radio"
                      name="scope"
                      :checked="app.settings.patchScope === item[0]"
                      @change="selectScope($event, { patchScope: item[0] })" />
                    <div>
                      <b>{{ item[1] }}</b
                      ><span>{{ item[2] }}</span>
                    </div>
                    <Icon
                      v-if="app.settings.patchScope === item[0]"
                      icon="ph:check-circle" /></label
                  ><label
                    v-if="app.settings.gameVersion === 'poe2'"
                    :class="[
                      'scope-option',
                      { selected: app.settings.patchScope === 'none' }
                    ]"
                    ><input
                      type="radio"
                      name="scope"
                      :checked="app.settings.patchScope === 'none'"
                      @change="selectScope($event, { patchScope: 'none', islandRumourHints: true })"
                    />
                    <div><b>岛屿传言提示</b><span>不标注通货与传奇价格</span></div></label
                  >
                </div>
              </fieldset>
              <fieldset
                v-if="app.settings.gameVersion === 'poe2'"
                class="config-section tablet-options"
                aria-labelledby="tablet-section-title"
                :disabled="app.running || app.saving"
              >
                <div class="section-header">
                  <h3 id="tablet-section-title">碑牌显示</h3>
                  <span class="section-note">最新赛季独立报价</span>
                </div>
                <div class="option-row">
                  <div>
                    <b id="tablet-prices-label">碑牌价格</b>
                    <p id="tablet-prices-help">底材与暗金整件参考价</p>
                  </div>
                  <n-switch
                    size="small"
                    :value="app.settings.tabletPrices ?? true"
                    :disabled="app.running || app.saving"
                    aria-label="碑牌价格"
                    aria-describedby="tablet-prices-help"
                    @update:value="save({ tabletPrices: $event })"
                  />
                </div>
                <div class="option-row option-group-parent">
                  <div>
                    <b id="tablet-affixes-label">碑牌词缀价格</b>
                    <p id="tablet-affixes-help">魔法与稀有碑牌词缀参考价</p>
                  </div>
                  <n-switch
                    size="small"
                    :value="affixPrices"
                    :disabled="app.running || app.saving"
                    aria-label="碑牌词缀价格"
                    aria-describedby="tablet-affixes-help"
                    @update:value="save({ tabletAffixPrices: $event })"
                  />
                </div>
                <div
                  class="option-row affix-colors"
                  :class="{ inactive: !affixPrices || !poe2PriceColors }"
                >
                  <div>
                    <div class="option-title-inline">
                      <b>词缀价签配色</b>
                      <span
                        v-if="affixPrices"
                        class="affix-sample"
                        :style="{
                          color:
                            affixColors && poe2PriceColors
                              ? app.settings.pricePalette?.divine || '#F1BF57'
                              : undefined
                        }"
                        aria-hidden="true"
                        >1~2D*</span
                      >
                    </div>
                    <p id="affix-colors-help">
                      {{
                        !affixPrices
                          ? '开启碑牌词缀价格后可调整'
                          : !poe2PriceColors
                            ? '关闭动态价签配色后全部价签为纯文字'
                            : '关闭后仅词缀用纯文字，其他价签不变'
                      }}
                    </p>
                  </div>
                  <n-switch
                    size="small"
                    :value="affixColors"
                    :disabled="affixColorsDisabled"
                    :aria-disabled="affixColorsDisabled"
                    aria-label="词缀价签配色"
                    aria-describedby="affix-colors-help"
                    @update:value="save({ tabletAffixColors: $event })"
                  />
                </div>
              </fieldset>
              <div v-if="app.settings.gameVersion === 'poe2'" class="config-section standalone-row">
                <div class="option-row">
                  <div>
                    <b>岛屿传言地图提示</b>
                    <p>在传言名称中追加对应地图</p>
                  </div>
                  <n-switch
                    size="small"
                    :value="app.settings.islandRumourHints"
                    :disabled="app.running || app.saving || app.settings.patchScope === 'none'"
                    aria-label="岛屿传言地图提示"
                    @update:value="save({ islandRumourHints: $event })"
                  />
                </div>
              </div>
              <price-palette-editor />
              <div class="config-footer">
                <div v-if="app.settings.gameVersion === 'poe2'" class="configuration-help">
                  <p>下次手动或自动更新时生效</p>
                  <n-button
                    text
                    type="primary"
                    size="tiny"
                    :disabled="app.running || app.saving"
                    @click="
                      save({
                        patchScope: 'all',
                        tabletPrices: true,
                        tabletAffixPrices: true,
                        tabletAffixColors: true,
                        poe2PriceColors: true,
                        islandRumourHints: true
                      })
                    "
                    >全部开启</n-button
                  >
                </div>
                <div v-if="app.settings.gameVersion === 'poe1'" class="form-field poe1-language">
                  <label for="poe1-language">POE1 显示语言</label>
                  <n-select
                    id="poe1-language"
                    :value="app.client?.isChina ? 'zh-CN' : app.settings.languageMode"
                    :disabled="app.running || app.querying || app.saving || !!app.client?.isChina"
                    :options="[
                      { label: '自动识别', value: 'auto' },
                      { label: '汉化补丁', value: 'localization' },
                      {
                        label: app.client?.isChina
                          ? '简体中文（国服固定）'
                          : '简体中文（缺失时汉化）',
                        value: 'zh-CN'
                      },
                      { label: '繁体中文', value: 'zh-TW' },
                      { label: '跟随游戏配置', value: 'config' }
                    ]"
                    @update:value="
                      attempt(async () => {
                        await app.save({ languageMode: $event })
                        await app.inspect()
                      })
                    "
                  />
                </div>
                <div class="action-note">
                  <Icon icon="ph:info" /><span>请先关闭游戏。修改游戏文件存在封号风险。</span>
                </div>
              </div>
            </section>
            <section class="panel activity-panel">
              <div class="panel-heading">
                <h2>执行动态</h2>
                <n-tag
                  size="small"
                  :type="
                    app.running
                      ? 'info'
                      : latestWarning
                        ? 'warning'
                        : latest?.exitCode === 0
                          ? 'success'
                          : 'default'
                  "
                  :bordered="false"
                  >{{ app.running ? '运行中' : latestWarning ? '部分完成' : '就绪' }}</n-tag
                >
              </div>
              <div :class="['activity-status', { working: app.running }]">
                <div class="activity-symbol">
                  <n-spin v-if="app.running" size="small" /><Icon
                    v-else
                    :icon="
                      latest
                        ? latest.exitCode === 0 && !latest.cancelled && !latestWarning
                          ? 'ph:check-circle'
                          : 'ph:warning-circle'
                        : 'ph:terminal-window'
                    "
                  />
                </div>
                <div>
                  <h3>{{ phase }}</h3>
                  <p>
                    {{
                      app.running
                        ? '后台执行中，可以切换页面查看其他信息。'
                        : latest
                          ? operationFailure(latest) || latestWarning ||
                            `${names[latest.operation]} · ${localeDate(latest.startedAt)}`
                          : '任务开始后，进度和结果会在这里实时显示。'
                    }}
                  </p>
                </div>
              </div>
              <div v-if="priceBands.length" class="poe1-bands" aria-label="本次更新的价格分档">
                <div v-for="band in priceBands" :key="band.name">
                  <b>{{ band.name }}</b>
                  <span
                    :style="{
                      '--tier': app.settings.pricePalette?.highChaos || '#995BC7',
                      '--tier-swatch': app.settings.pricePalette?.highChaos || '#995BC7'
                    }"
                    >高价 C ≥ {{ band.highC }}C</span
                  >
                  <span
                    :style="{
                      '--tier': app.settings.pricePalette?.topDivine || '#E64B33',
                      '--tier-swatch':
                        app.settings.pricePalette?.topDivine ||
                        'linear-gradient(135deg, #E64B33 20%, #FFCD4D 90%)'
                    }"
                    >顶价 D ≥ {{ band.topD }}D</span
                  >
                </div>
              </div>
              <div class="log-toolbar">
                <span><Icon icon="ph:terminal-window" />运行日志</span>
                <div>
                  <n-checkbox v-model:checked="followLog" size="small">跟随输出</n-checkbox
                  ><n-button
                    text
                    size="small"
                    :disabled="!app.logText"
                    @click="attempt(() => desktop.exportLog(app.logText))"
                    >导出</n-button
                  >
                </div>
              </div>
              <div ref="logElement" class="log-view" role="log" aria-label="运行日志" tabindex="0">
                <pre v-if="app.logText">{{ app.logText }}</pre>
                <div v-else class="log-placeholder">
                  <Icon icon="ph:terminal-window" /><b>等待任务开始</b>
                  <p>选择客户端与补丁内容，然后点击开始更新。</p>
                  <span>完整日志保存在本机，窗口显示最近输出。</span>
                </div>
              </div>
              <div class="activity-footer">
                <span>{{
                  app.running ? '请勿启动游戏或移动客户端目录' : '价格仅供参考，以实际交易为准'
                }}</span
                ><n-button
                  v-if="app.running"
                  size="small"
                  type="warning"
                  secondary
                  :loading="cancelling"
                  @click="stop"
                  >停止任务</n-button
                ><n-button
                  v-else
                  size="small"
                  text
                  @click="attempt(() => desktop.openFolder('logs'))"
                  >打开日志 <Icon icon="ph:arrow-square-out"
                /></n-button>
              </div>
            </section>
          </div>
        </template>
        <HistoryPage v-else-if="page === 'history'" @select="historyDetail = $event" />
        <UpdatesPage
          v-else-if="page === 'updates'"
          :busy="app.running || app.querying || app.leagueLoading || app.saving"
        />
        <template v-else>
          <SettingsPage />
        </template>
        <footer v-if="page !== 'updates'" class="page-footer">
          <span>POE {{ app.settings.gameVersion === 'poe2' ? '2' : '1' }} 物价补丁</span
          ><span>价格标注 · 客户端独立备份 · 随时还原</span>
        </footer>
      </div>
      <div
        v-if="page === 'workspace' && !app.loading"
        class="persistent-actions"
        aria-label="补丁操作"
      >
        <div class="persistent-status">
          <Icon icon="ph:shield-check" /><span>{{
            app.client ? app.client.displayName : '先选择游戏客户端'
          }}</span>
        </div>
        <div class="flex gap-2">
          <n-button
            v-if="app.settings.gameVersion === 'poe1'"
            :disabled="app.running || app.querying || !app.client || app.client.isChina"
            :loading="app.state.active?.request.operation === 'localize'"
            @click="confirmOperation('localize')"
            >一键汉化 POE1</n-button
          >
          <n-button
            secondary
            :disabled="app.running || app.querying || !app.client"
            @click="confirmOperation('restore')"
            ><template #icon><Icon icon="ph:arrow-counter-clockwise" /></template>还原补丁</n-button
          >
          <n-button
            type="primary"
            :disabled="!canUpdate"
            :loading="app.running"
            @click="confirmOperation('update')"
            ><template #icon><Icon icon="ph:play-fill" /></template
            >{{ app.running ? '任务执行中' : '开始更新物价' }}</n-button
          >
        </div>
      </div>
    </main>
  </div>
  <n-modal v-model:show="pathsOpen" preset="card" title="选择游戏目录" class="app-modal"
    ><p class="modal-hint">
      检测到多个客户端时，请选择本次要操作的目录。文件夹选择框只显示目录（不显示 .exe 或
      Content.ggpk）；若游戏直接装在盘符下（如 D:\），直接选中该盘符，或点“选择游戏文件”定位
      Content.ggpk / 游戏程序。
    </p>
    <div v-for="client in app.clients" :key="client.path" class="candidate">
      <div>
        <b>{{ client.displayName }}</b>
        <p>{{ client.path }}</p>
      </div>
      <n-button
        :disabled="app.running || app.querying || app.saving || app.leagueSaving"
        @click="
          attempt(async () => {
            await app.selectDirectory(client.path)
            pathsOpen = false
          })
        "
        >选择</n-button
      >
    </div>
    <label class="form-label">手动输入游戏根目录（或 Content.ggpk / 游戏程序路径）</label
    ><n-input v-model:value="manualPath" placeholder="例如 D:\Games\Path of Exile 2 或 D:\" />
    <div class="modal-actions">
      <n-button
        :disabled="app.running || app.querying || app.saving || app.leagueSaving"
        @click="browse"
        >浏览文件夹</n-button
      ><n-button
        :disabled="app.running || app.querying || app.saving || app.leagueSaving"
        @click="browseFile"
        >选择游戏文件</n-button
      ><n-button
        type="primary"
        :disabled="!manualPath.trim() || app.running || app.querying || app.saving || app.leagueSaving"
        @click="
          attempt(async () => {
            await app.selectDirectory(manualPath)
            pathsOpen = false
          })
        "
        >使用此目录</n-button
      >
    </div></n-modal
  >
  <n-modal
    :show="!!historyDetail"
    preset="card"
    title="运行详情"
    class="app-modal"
    @update:show="historyDetail = null"
    ><template v-if="historyDetail"
      ><p>
        {{ names[historyDetail.operation] }} · {{ localeDate(historyDetail.startedAt) }} · 退出码
        {{ historyDetail.exitCode }}
      </p>
      <p class="detail-path">{{ historyDetail.gameDirectory }}</p>
      <pre class="detail-log">{{
        [historyDetail.stdout, historyDetail.stderr].filter(Boolean).join('\n') || '无输出'
      }}</pre>
      <n-button @click="attempt(() => desktop.exportLog(JSON.stringify(historyDetail, null, 2)))"
        >导出本次记录</n-button
      ></template
    ></n-modal
  >
</template>
