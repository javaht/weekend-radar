<template>
  <div
    v-if="open"
    class="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4 backdrop-blur-[2px]"
    role="dialog"
    aria-modal="true"
    aria-label="周末约伴行程卡"
    @click.self="$emit('close')"
  >
    <div class="w-full max-w-[560px] overflow-hidden rounded-2xl border border-hairline bg-white shadow-xl">
      <!-- 顶部栏 -->
      <div class="flex items-center justify-between gap-3 border-b border-hairline bg-surface-soft px-5 py-4">
        <div>
          <div class="flex items-center gap-2">
            <Sparkles class="text-accent" :size="16" />
            <h3 class="text-[15px] font-semibold tracking-tight text-ink">周末约伴行程卡</h3>
          </div>
          <p v-if="plan" class="mt-0.5 text-[12px] text-muted">
            {{ plan.city }} · {{ plan.date_label }}
          </p>
        </div>

        <div class="flex items-center gap-2">
          <!-- 单日切换（自动行程模式） -->
          <div v-if="canShuffle" class="inline-flex rounded-xl border border-hairline bg-white p-0.5 text-[11px]">
            <button
              v-for="opt in dayOptions"
              :key="opt.id"
              @click="$emit('change-day', opt.id)"
              class="rounded-lg px-2 py-1 transition-colors"
              :class="day === opt.id ? 'bg-ink font-medium text-white' : 'text-muted hover:text-ink'"
            >
              {{ opt.label }}
            </button>
          </div>
          <button @click="$emit('close')" aria-label="关闭弹窗" class="rounded-lg p-1.5 text-muted transition-colors hover:bg-white hover:text-ink">
            <X :size="16" />
          </button>
        </div>
      </div>

      <!-- 主体 -->
      <div class="max-h-[70vh] space-y-4 overflow-y-auto p-5">
        <div v-if="loading" class="py-12 text-center">
          <div class="inline-block h-5 w-5 animate-spin rounded-full border-2 border-ink border-t-transparent"></div>
          <p class="mt-2.5 text-[12px] text-muted">正在生成同区顺路行程...</p>
        </div>

        <div v-else-if="errorMsg" class="rounded-xl border border-accent/30 bg-accent-soft p-4 text-[12px] text-accent">
          {{ errorMsg }}
        </div>

        <template v-else-if="plan">
          <!-- 分享图预览模式 -->
          <div v-if="shareMode" class="space-y-3">
            <div class="flex flex-wrap items-center justify-between gap-2">
              <button
                type="button"
                @click="shareMode = false"
                class="inline-flex items-center gap-1 rounded-lg px-2 py-1 text-[12px] font-medium text-muted transition-colors hover:bg-surface-soft hover:text-ink"
              >
                <ArrowLeft :size="13" />
                <span>返回行程详情</span>
              </button>
              <label class="inline-flex cursor-pointer select-none items-center gap-1.5 text-[12px] text-muted hover:text-ink">
                <input v-model="hidePrice" type="checkbox" class="accent-ink" />
                <span>隐藏票价</span>
              </label>
            </div>

            <div class="flex items-center gap-2 rounded-xl border border-hairline bg-surface-soft px-3 py-2">
              <span class="shrink-0 text-[11px] font-medium text-muted">约伴语</span>
              <input
                v-model="slogan"
                type="text"
                maxlength="34"
                placeholder="输入发群约伴文案..."
                class="w-full min-w-0 bg-transparent text-[12px] text-ink focus:outline-none"
              />
            </div>

            <div class="relative flex min-h-[260px] items-center justify-center rounded-2xl bg-[#141210] p-3">
              <img
                v-if="cardDataUrl"
                :src="cardDataUrl"
                alt="周末约伴液态毛玻璃分享图"
                class="max-h-[46vh] w-auto rounded-2xl shadow-2xl"
              />
              <div
                v-if="cardRendering"
                class="absolute inset-0 flex items-center justify-center rounded-2xl bg-black/45 text-[12px] text-white backdrop-blur-[2px]"
              >
                正在绘制高清分享图...
              </div>
            </div>
            <p v-if="shareMsg" class="text-center text-[11px] font-medium text-accent-green">{{ shareMsg }}</p>
          </div>

          <!-- 行程详情模式 -->
          <template v-else>
          <!-- 跨天提醒 -->
          <div
            v-if="plan.cross_day"
            class="rounded-xl border border-accent-amber/40 bg-accent-amber/10 px-3 py-2 text-[12px] text-ink"
          >
            ⚠️ 所选活动分布在互不重合的日期，请核对每场的具体时间后再约伴出发。
          </div>

          <!-- 区域与天气摘要 -->
          <div class="flex flex-wrap gap-2">
            <span
              v-if="plan.district_note"
              class="inline-flex items-center gap-1 rounded-full border px-2.5 py-1 text-[11px]"
              :class="plan.cross_district ? 'border-accent-amber/40 bg-accent-amber/10 text-accent-amber' : 'border-accent-green/30 bg-accent-green/10 text-accent-green'"
            >
              <MapPin :size="11" />
              <span>{{ plan.district_note }}</span>
            </span>
            <span v-if="plan.weather_summary" class="inline-flex items-center gap-1 rounded-full border border-hairline bg-surface-soft px-2.5 py-1 text-[11px] text-muted">
              <span>{{ plan.weather_summary }}</span>
            </span>
            <span class="inline-flex items-center gap-1 rounded-full border border-hairline bg-surface-soft px-2.5 py-1 text-[11px] font-medium text-ink">
              <span>{{ plan.budget_hint }}</span>
            </span>
          </div>

          <!-- 行程节点 -->
          <div v-if="plan.items.length === 0" class="py-8 text-center text-[12px] text-muted">
            当前筛选条件在选定日期暂无足够活动可用于拼团排期。
          </div>

          <div v-else class="space-y-3">
            <div
              v-for="(item, idx) in plan.items"
              :key="`${item.id || idx}-${item.name}`"
              class="rounded-xl border border-hairline bg-surface-soft p-3.5"
            >
              <div class="flex items-center justify-between gap-2">
                <div class="flex items-center gap-1.5">
                  <span class="rounded-md bg-ink px-2 py-0.5 text-[10px] font-medium text-white">{{ item.slot }}</span>
                  <span class="rounded bg-white px-1.5 py-0.5 font-mono text-[10px] text-muted">
                    {{ fmtItemDate(item.start_date, item.end_date) }}
                  </span>
                </div>
                <div class="flex items-center gap-1.5 text-[11px] text-muted">
                  <span v-if="item.district" class="rounded bg-white px-1.5 py-0.5 text-[10px] text-ink">{{ item.district }}</span>
                  <span>{{ item.genre_label }}</span>
                  <span class="font-medium text-accent">{{ item.price }}</span>
                  <button
                    v-if="!canShuffle && item.id"
                    @click="$emit('remove-item', item.id)"
                    title="从行程中移除"
                    class="ml-1 rounded p-0.5 text-muted-soft hover:bg-white hover:text-accent"
                  >
                    <X :size="12" />
                  </button>
                </div>
              </div>
              <div class="mt-2 flex items-start justify-between gap-2">
                <a
                  v-if="item.url"
                  :href="item.url"
                  target="_blank"
                  rel="noopener noreferrer"
                  class="text-[14px] font-semibold text-ink hover:underline"
                >{{ item.name }}</a>
                <span v-else class="text-[14px] font-semibold text-ink">{{ item.name }}</span>
              </div>
              <div class="mt-1 flex items-center justify-between gap-2 text-[12px] text-muted">
                <span class="truncate">{{ item.venue }}</span>
                <a
                  v-if="item.map_url"
                  :href="item.map_url"
                  target="_blank"
                  rel="noopener noreferrer"
                  class="flex-shrink-0 text-[11px] text-accent-blue hover:underline"
                >高德地图</a>
              </div>
            </div>
          </div>

          <!-- 可复制约伴文本 -->
          <div v-if="plan.items.length > 0">
            <div class="mb-1.5 flex items-center justify-between">
              <span class="text-[11px] font-medium text-muted">约伴分享文案（发微信 / 飞书）</span>
              <span v-if="copyMsg" class="text-[11px] font-medium" :class="copied ? 'text-accent-green' : 'text-accent'">{{ copyMsg }}</span>
            </div>
            <pre class="max-h-40 overflow-y-auto whitespace-pre-wrap rounded-xl border border-hairline bg-surface-soft p-3 font-sans text-[12px] leading-relaxed text-ink">{{ plan.share_text }}</pre>
          </div>
          </template>
        </template>
      </div>

      <!-- 底部操作 -->
      <div class="flex flex-wrap items-center justify-between gap-2 border-t border-hairline bg-white px-5 py-3.5">
        <template v-if="shareMode && plan && plan.items.length > 0">
          <button
            type="button"
            @click="shareMode = false"
            class="tactile-button inline-flex items-center gap-1.5 rounded-xl border border-hairline bg-surface-soft px-3 py-1.5 text-[12px] font-medium text-ink transition-colors hover:border-ink/30"
          >
            <ArrowLeft :size="12" />
            <span>返回</span>
          </button>
          <div class="flex items-center gap-2">
            <button
              type="button"
              @click="copyShareImage"
              :disabled="cardRendering || !cardBlob"
              class="tactile-button inline-flex items-center gap-1.5 rounded-xl border border-hairline bg-surface-soft px-3 py-1.5 text-[12px] font-medium text-ink transition-colors hover:border-ink/30 disabled:opacity-50"
            >
              <Copy :size="12" />
              <span>复制图片</span>
            </button>
            <button
              type="button"
              @click="downloadShareImage"
              :disabled="cardRendering || !cardDataUrl"
              class="btn-primary tactile-button inline-flex items-center gap-1.5 px-4 py-2 text-[12px] disabled:opacity-50"
            >
              <Download :size="13" />
              <span>下载高清 PNG</span>
            </button>
          </div>
        </template>
        <template v-else>
          <div class="flex items-center gap-2">
            <button
              v-if="canShuffle && plan"
              @click="$emit('shuffle')"
              :disabled="loading"
              class="tactile-button inline-flex items-center gap-1.5 rounded-xl border border-hairline bg-surface-soft px-3 py-1.5 text-[12px] font-medium text-ink transition-colors hover:border-ink/30 disabled:opacity-50"
            >
              <RefreshCw :size="12" />
              <span>换一组</span>
            </button>
            <a
              v-if="icsUrl"
              :href="icsUrl"
              download="weekend-combo.ics"
              class="tactile-button inline-flex items-center gap-1.5 rounded-xl border border-hairline bg-surface-soft px-3 py-1.5 text-[12px] font-medium text-ink transition-colors hover:border-ink/30"
            >
              <CalendarPlus :size="12" />
              <span>导出 .ics</span>
            </a>
          </div>
          <div v-if="plan && plan.items.length > 0" class="flex items-center gap-2">
            <button
              v-if="plan.share_text"
              @click="copyShare"
              class="tactile-button inline-flex items-center gap-1.5 rounded-xl border border-hairline bg-surface-soft px-3 py-1.5 text-[12px] font-medium text-ink transition-colors hover:border-ink/30"
            >
              <Copy :size="12" />
              <span>{{ copied ? '已复制' : '复制文案' }}</span>
            </button>
            <button
              type="button"
              @click="openShareCard"
              class="btn-primary tactile-button inline-flex items-center gap-1.5 px-4 py-2 text-[12px]"
            >
              <ImageIcon :size="13" />
              <span>生成分享图</span>
            </button>
          </div>
        </template>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, watch, onUnmounted } from 'vue'
import { ArrowLeft, CalendarPlus, Copy, Download, Image as ImageIcon, MapPin, RefreshCw, Sparkles, X } from 'lucide-vue-next'
import { api, copyTextSafe, type ComboPlanResponse } from '../api/client'
import { defaultInviteSlogan, renderLiquidGlassShareCard } from '../utils/shareCard'

const props = defineProps<{
  open: boolean
  loading: boolean
  errorMsg: string
  plan: ComboPlanResponse | null
  canShuffle: boolean
  day: string
}>()

const emit = defineEmits<{
  (e: 'close'): void
  (e: 'shuffle'): void
  (e: 'change-day', day: string): void
  (e: 'remove-item', id: number): void
}>()

const dayOptions = [
  { id: 'auto', label: '自动' },
  { id: 'sat', label: '周六' },
  { id: 'sun', label: '周日' },
]

const copied = ref(false)
const copyMsg = ref('')

const shareMode = ref(false)
const slogan = ref('')
const hidePrice = ref(false)
const cardDataUrl = ref('')
const cardBlob = ref<Blob | null>(null)
const cardRendering = ref(false)
const shareMsg = ref('')
let renderSeq = 0
let sloganTimer: number | undefined

const icsUrl = computed(() => {
  if (!props.plan) return ''
  const ids = props.plan.items.map(i => i.id).filter((x): x is number => typeof x === 'number' && x > 0)
  if (!ids.length) return ''
  return api.buildCalendarUrl({ city: props.plan.city, event_ids: ids })
})

function fmtItemDate(sd: string, ed: string) {
  const f = (s: string) => (s && s.length >= 10 ? s.slice(5) : s || '')
  const a = f(sd)
  const b = f(ed)
  if (!a) return '待定'
  return b && b !== a ? `${a}~${b}` : a
}

async function copyShare() {
  if (!props.plan?.share_text) return
  const ok = await copyTextSafe(props.plan.share_text)
  copied.value = ok
  copyMsg.value = ok ? '已复制到剪贴板' : '复制失败，请长按上方文案手动复制'
  window.setTimeout(() => {
    copied.value = false
    copyMsg.value = ''
  }, 2200)
}

async function renderCard() {
  if (!props.plan || !props.plan.items.length) return
  const seq = ++renderSeq
  cardRendering.value = true
  try {
    const out = await renderLiquidGlassShareCard(props.plan, {
      slogan: slogan.value,
      hidePrice: hidePrice.value,
    })
    if (seq !== renderSeq) return
    cardDataUrl.value = out.dataUrl
    cardBlob.value = out.blob
  } finally {
    if (seq === renderSeq) {
      cardRendering.value = false
    }
  }
}

function openShareCard() {
  if (!props.plan) return
  if (!slogan.value.trim()) {
    slogan.value = defaultInviteSlogan(props.plan)
  }
  shareMode.value = true
  shareMsg.value = ''
  renderCard()
}

function downloadShareImage() {
  if (!cardDataUrl.value || !props.plan) return
  const a = document.createElement('a')
  a.download = `weekend-radar-${props.plan.city || 'plan'}.png`
  a.href = cardDataUrl.value
  a.click()
  shareMsg.value = '已保存高清 PNG'
  window.setTimeout(() => { shareMsg.value = '' }, 2200)
}

async function copyShareImage() {
  if (!cardBlob.value) return
  try {
    const Ctor = (window as any).ClipboardItem
    if (navigator.clipboard?.write && Ctor) {
      await navigator.clipboard.write([new Ctor({ 'image/png': cardBlob.value })])
      shareMsg.value = '图片已复制到剪贴板，可直接粘贴发群'
    } else {
      shareMsg.value = '当前浏览器不支持直接复制图片，请点击「下载高清 PNG」'
    }
  } catch {
    shareMsg.value = '复制失败（需 HTTPS 或本机环境），请点击「下载高清 PNG」'
  }
  window.setTimeout(() => { shareMsg.value = '' }, 2600)
}

function onKeyDown(e: KeyboardEvent) {
  if (e.key === 'Escape' && props.open) {
    emit('close')
  }
}

watch(() => props.open, (isOpen) => {
  document.body.style.overflow = isOpen ? 'hidden' : ''
  if (isOpen) {
    shareMode.value = false
    shareMsg.value = ''
    window.addEventListener('keydown', onKeyDown)
  } else {
    window.removeEventListener('keydown', onKeyDown)
  }
})

watch(() => props.plan, (p) => {
  if (!p) return
  slogan.value = defaultInviteSlogan(p)
  if (shareMode.value) {
    renderCard()
  }
})

watch(hidePrice, () => {
  if (shareMode.value) {
    renderCard()
  }
})

watch(slogan, () => {
  if (!shareMode.value) return
  if (sloganTimer) window.clearTimeout(sloganTimer)
  sloganTimer = window.setTimeout(() => {
    renderCard()
  }, 180)
})

onUnmounted(() => {
  if (sloganTimer) window.clearTimeout(sloganTimer)
  document.body.style.overflow = ''
  window.removeEventListener('keydown', onKeyDown)
})
</script>
