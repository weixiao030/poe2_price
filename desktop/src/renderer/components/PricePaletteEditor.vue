<script setup lang="ts">
import { computed, ref } from 'vue'
import { NButton, NModal, NSwitch, useMessage } from 'naive-ui'
import { priceTiers, type PricePalette, type PriceTier } from '../../shared/types'
import { useAppStore } from '../stores/app'

const app = useAppStore()
const message = useMessage()
const poe1 = computed(() => app.settings.gameVersion === 'poe1')
const enabled = computed(() =>
  poe1.value ? app.settings.poe1PriceColors !== false : app.settings.poe2PriceColors !== false
)
const disabled = computed(() => app.running || app.saving)
const open = ref(false)
const draft = ref<PricePalette>({})
const saved = computed(() => app.settings.pricePalette ?? {})
// These are swatches for the editor. Automatic entries keep native game tags.
const preview = {
  low: '#8A969C',
  chaos: '#357DC4',
  highChaos: '#995BC7',
  divine: '#D6A02C',
  topDivine: '#D5533F'
}
const names = {
  low: '原色',
  chaos: '冷蓝',
  highChaos: '紫色',
  divine: '金色',
  topDivine: '红金渐变'
}
const labels = computed(() => ({
  low: poe1.value ? '<1C' : 'E 档',
  chaos: '常规 C',
  highChaos: poe1.value ? '高价 C 至不足 1D' : '高价 C',
  divine: poe1.value ? '1D 起' : '常规 D',
  topDivine: '顶价 D'
}))
const samples = computed(() => ({
  low: poe1.value ? '<1C' : '5E',
  chaos: '1C',
  highChaos: poe1.value ? '0.5D' : '18C',
  divine: '1D',
  topDivine: '80D'
}))
const valid = (value?: string) => !!value && /^#[0-9a-fA-F]{6}$/.test(value)
const invalid = computed(() =>
  priceTiers.some((key) => draft.value[key] !== undefined && !valid(draft.value[key]))
)
function swatch(key: PriceTier, palette: PricePalette) {
  if (valid(palette[key])) return palette[key]
  return key === 'topDivine' ? 'linear-gradient(#E64B33 20%, #FFCD4D 90%)' : preview[key]
}
function edit() {
  draft.value = { ...saved.value }
  open.value = true
}
function setColor(key: PriceTier, event: Event) {
  const input = event.target as HTMLInputElement
  const raw = input.value.trim().toUpperCase()
  const normalized = raw && !raw.startsWith('#') ? '#' + raw : raw
  draft.value[key] = normalized
  if (input.type === 'text' && input.value !== normalized) input.value = normalized
}
async function save(patch: {
  poe1PriceColors?: boolean
  poe2PriceColors?: boolean
  pricePalette?: PricePalette
}) {
  try {
    await app.save(patch)
    open.value = false
  } catch (error) {
    message.error((error as Error).message)
  }
}
function toggleColors(value: boolean) {
  void save(poe1.value ? { poe1PriceColors: value } : { poe2PriceColors: value })
}
</script>

<template>
  <div class="palette">
    <div class="palette-heading">
      <div class="palette-title">
        <b>动态价签配色</b>
        <p v-if="enabled">
          {{ poe1 ? '按实时行情分五档着色，保留 C / D 换算' : '按实时行情分五档着色' }}
        </p>
        <p v-else>
          {{
            poe1
              ? '已关闭，使用纯文字价签（保留 C / D 换算）'
              : '已关闭，所有价签及碑牌词缀均以纯文字显示'
          }}
        </p>
      </div>
      <div class="palette-controls">
        <n-button text type="primary" size="small" :disabled="disabled" @click="edit">
          自定义颜色
        </n-button>
        <n-switch
          size="small"
          aria-label="动态价签配色"
          :value="enabled"
          :disabled="disabled"
          @update:value="toggleColors"
        />
      </div>
    </div>
    <ol
      v-if="enabled"
      class="price-scale"
      :class="{ 'poe1-scale': poe1 }"
      aria-label="价签由低到高"
    >
      <li v-for="tier in priceTiers" :key="tier" :title="saved[tier] || names[tier]">
        <i :style="{ background: swatch(tier, saved) }"></i>
        <b>{{ labels[tier] }}</b>
        <span>{{ saved[tier] ? '自定义' : names[tier] }}</span>
      </li>
    </ol>
  </div>
  <n-modal
    v-model:show="open"
    preset="card"
    title="自定义价签颜色"
    class="palette-dialog"
    style="width: min(520px, 94vw)"
    :mask-closable="false"
  >
    <p class="intro">
      POE 1 和 POE 2 共用配色，各自的价格分档保持不变。<br />点击色块选色，或输入六位色值。下次更新物价时生效。
    </p>
    <div class="palette-rows">
      <div v-for="tier in priceTiers" :key="tier" class="palette-row">
        <div class="tier-name">
          <strong>{{ labels[tier] }}</strong>
          <span>{{ draft[tier] === undefined ? names[tier] : '自定义' }}</span>
        </div>
        <div
          class="example"
          :style="{ '--sample': swatch(tier, draft) }"
          :aria-label="labels[tier] + ' 预览'"
        >
          <b>{{ samples[tier] }}</b
          ><b>{{ samples[tier] }}</b>
        </div>
        <label class="picker" :style="{ background: swatch(tier, draft) }">
          <input
            type="color"
            :aria-label="labels[tier] + ' 取色'"
            :value="valid(draft[tier]) ? draft[tier] : preview[tier]"
            @input="setColor(tier, $event)"
          />
        </label>
        <input
          class="hex"
          type="text"
          :aria-label="labels[tier] + ' 色值'"
          spellcheck="false"
          :aria-invalid="draft[tier] !== undefined && !valid(draft[tier])"
          :value="draft[tier] ?? preview[tier]"
          @focus="($event.target as HTMLInputElement).select()"
          @input="setColor(tier, $event)"
        />
        <n-button
          text
          size="small"
          :aria-label="'恢复' + labels[tier] + '默认颜色'"
          :disabled="draft[tier] === undefined"
          @click="delete draft[tier]"
          >还原</n-button
        >
      </div>
    </div>
    <p v-if="invalid" class="warning" role="alert">请输入六位十六进制颜色，如 #357DC4。</p>
    <p v-else class="intro">深浅背景仅供预览，默认颜色由游戏渲染。顶价 D 自定义后显示纯色。</p>
    <div class="palette-actions">
      <n-button text :disabled="!Object.keys(draft).length" @click="draft = {}"
        >恢复流放 2 默认配色</n-button
      >
      <n-button @click="open = false">取消</n-button>
      <n-button
        type="primary"
        :disabled="disabled || invalid"
        @click="save({ pricePalette: draft })"
        >保存配色</n-button
      >
    </div>
  </n-modal>
</template>

<style scoped>
.palette {
  margin: 0;
  padding-top: 14px;
  border-top: 1px solid var(--line);
}
.palette-heading,
.palette-controls,
.palette-actions {
  display: flex;
  align-items: center;
  gap: 10px;
}
.palette-heading {
  justify-content: space-between;
  gap: 12px;
}
.palette-title {
  min-width: 0;
}
.palette-title b {
  display: block;
  font-size: 12px;
  font-weight: 600;
  color: var(--text);
}
.palette-title p {
  font-size: 11px;
  color: var(--muted);
  margin: 3px 0 0;
  line-height: 1.45;
}
.palette-controls {
  flex-shrink: 0;
  gap: 12px;
}
.palette-controls .n-button {
  font-size: 11px;
}
.price-scale {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  list-style: none;
  gap: 6px;
  margin: 10px 0 0;
  padding: 10px 8px 8px;
  border-radius: 8px;
  background: var(--surface-alt);
}
.poe1-scale {
  grid-template-columns: 0.9fr 1fr 2.45fr 0.95fr 1.1fr;
  gap: 4px;
}
.price-scale li {
  min-width: 0;
  font-size: 10px;
  color: var(--muted);
  line-height: 1.5;
  text-align: center;
}
.price-scale i {
  display: block;
  height: 5px;
  border-radius: 999px;
  margin-bottom: 6px;
  box-shadow: inset 0 0 0 1px #80808026;
}
.price-scale b {
  display: block;
  font-size: 11px;
  color: var(--text);
  font-weight: 600;
  white-space: nowrap;
}
.price-scale span {
  display: block;
  margin-top: 1px;
}
.intro,
.warning {
  font-size: 12px;
  line-height: 1.8;
}
.intro {
  opacity: 0.8;
}
.warning {
  color: #dc5045;
}
.palette-rows {
  margin: 16px 0 10px;
}
.palette-row {
  display: grid;
  grid-template-columns: minmax(100px, 1fr) 114px 28px 88px 36px;
  align-items: center;
  gap: 10px;
  min-height: 58px;
  border-top: 1px solid #85968f38;
}
.tier-name strong,
.tier-name span {
  display: block;
}
.tier-name strong {
  font-size: 13px;
  font-weight: 600;
}
.tier-name span {
  font-size: 11px;
  opacity: 0.72;
}
.example {
  display: flex;
  border-radius: 4px;
  background: linear-gradient(90deg, #242629 50%, #e8dac1 50%);
}
.example b {
  width: 50%;
  text-align: center;
  line-height: 34px;
  font-size: 15px;
  background: var(--sample);
  background-clip: text;
  color: transparent;
}
.picker {
  border-radius: 5px;
  box-shadow: inset 0 0 0 1px #80808055;
  height: 28px;
  overflow: hidden;
}
.picker:focus-within,
.hex:focus {
  outline: 2px solid #339375;
  outline-offset: 2px;
}
.picker input {
  opacity: 0;
  width: 100%;
  height: 100%;
  cursor: pointer;
}
.hex {
  min-width: 0;
  font:
    13px Consolas,
    monospace;
  color: inherit;
  background: transparent;
  border-radius: 5px;
  border: 1px solid #85968f88;
  padding: 6px 8px;
}
.hex[aria-invalid='true'] {
  border-color: #dc5045;
}
.palette-actions {
  margin-top: 20px;
}
.palette-actions .n-button:first-child {
  margin-right: auto;
}
</style>
