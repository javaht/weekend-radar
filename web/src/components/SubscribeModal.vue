<template>
  <div
    v-if="open"
    class="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4 backdrop-blur-[2px]"
    role="dialog"
    aria-modal="true"
    aria-label="日历与 RSS 订阅"
    @click.self="$emit('close')"
  >
    <div class="w-full max-w-[500px] overflow-hidden rounded-2xl border border-hairline bg-white shadow-xl">
      <div class="flex items-center justify-between border-b border-hairline bg-surface-soft px-5 py-4">
        <div class="flex items-center gap-2">
          <Rss class="text-ink" :size="15" />
          <h3 class="text-[15px] font-semibold text-ink">订阅当前筛选活动</h3>
        </div>
        <button @click="$emit('close')" aria-label="关闭" class="rounded-lg p-1 text-muted hover:bg-white hover:text-ink">
          <X :size="16" />
        </button>
      </div>

      <div class="space-y-4 p-5 text-[12px]">
        <div class="rounded-xl border border-hairline bg-surface-soft px-3 py-2 text-muted">
          当前口径：<span class="font-medium text-ink">{{ filterSummary }}</span>
        </div>

        <div
          v-if="isLoopback"
          class="rounded-xl border border-accent-amber/30 bg-accent-amber/10 px-3 py-2 leading-relaxed text-ink"
        >
          当前为本机地址（<code class="font-mono">{{ originHost }}</code>），手机或飞书/Google 日历无法直接拉取本机订阅；本地电脑可点「在系统日历中打开」或下载 <code class="font-mono">.ics</code> 导入。
        </div>

        <div class="space-y-2 rounded-xl border border-hairline p-3.5">
          <div class="flex items-center justify-between">
            <span class="font-semibold text-ink">iCalendar 日历订阅 (.ics)</span>
            <label class="inline-flex cursor-pointer items-center gap-1.5 text-[11px] text-muted">
              <input v-model="excludeLongrun" type="checkbox" class="h-3.5 w-3.5 accent-ink" />
              <span>排除超过 14 天常设展（防刷屏）</span>
            </label>
          </div>
          <code class="block break-all rounded-lg bg-surface-soft p-2 font-mono text-[11px] text-muted">{{ fullIcsUrl }}</code>
          <div class="flex flex-wrap gap-2 pt-1">
            <a
              :href="webcalUrl"
              class="tactile-button inline-flex items-center gap-1 rounded-xl bg-ink px-3 py-1.5 text-[11px] font-medium text-white hover:opacity-90"
            >
              <CalendarPlus :size="12" />
              <span>在系统日历中打开</span>
            </a>
            <button
              @click="copyLink(fullIcsUrl, 'ics')"
              class="tactile-button inline-flex items-center gap-1 rounded-xl border border-hairline bg-white px-3 py-1.5 text-[11px] text-ink hover:border-ink/30"
            >
              <Copy :size="12" />
              <span>{{ copiedKind === 'ics' ? '已复制 .ics 地址' : '复制订阅地址' }}</span>
            </button>
            <a
              :href="icsUrl"
              download="weekend-radar.ics"
              class="tactile-button inline-flex items-center gap-1 rounded-xl border border-hairline bg-white px-3 py-1.5 text-[11px] text-muted hover:text-ink"
            >
              <span>下载 .ics 文件</span>
            </a>
          </div>
        </div>

        <div class="space-y-2 rounded-xl border border-hairline p-3.5">
          <div class="font-semibold text-ink">RSS 2.0 订阅源（按最新入库排序）</div>
          <code class="block break-all rounded-lg bg-surface-soft p-2 font-mono text-[11px] text-muted">{{ fullRssUrl }}</code>
          <div class="flex flex-wrap gap-2 pt-1">
            <button
              @click="copyLink(fullRssUrl, 'rss')"
              class="tactile-button inline-flex items-center gap-1 rounded-xl border border-hairline bg-white px-3 py-1.5 text-[11px] text-ink hover:border-ink/30"
            >
              <Copy :size="12" />
              <span>{{ copiedKind === 'rss' ? '已复制 RSS 地址' : '复制 RSS 地址' }}</span>
            </button>
            <a
              :href="rssUrl"
              target="_blank"
              rel="noopener noreferrer"
              class="tactile-button inline-flex items-center gap-1 rounded-xl border border-hairline bg-white px-3 py-1.5 text-[11px] text-muted hover:text-ink"
            >
              <span>浏览器预览 XML</span>
            </a>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, computed } from 'vue'
import { CalendarPlus, Copy, Rss, X } from 'lucide-vue-next'
import { api, copyTextSafe } from '../api/client'

const props = defineProps<{
  open: boolean
  city: string
  genre: string
  genreLabel: string
  district: string | null
  priceTier: string | null
  weekendOnly: boolean
  indoorOnly?: boolean
}>()

defineEmits<{
  (e: 'close'): void
}>()

const excludeLongrun = ref(true)
const copiedKind = ref<'' | 'ics' | 'rss'>('')

const originHost = computed(() => window.location.hostname)
const isLoopback = computed(() => ['127.0.0.1', 'localhost', '::1'].includes(window.location.hostname))

const filterSummary = computed(() => {
  const parts = [props.city]
  if (props.genre && props.genre !== 'ALL') parts.push(props.genreLabel)
  if (props.district) parts.push(props.district)
  if (props.priceTier) parts.push(props.priceTier === 'free' ? '免费' : props.priceTier)
  if (props.weekendOnly) parts.push('仅周末')
  return parts.join(' · ')
})

const icsUrl = computed(() =>
  api.buildCalendarUrl({
    city: props.city,
    genre: props.genre,
    district: props.district || undefined,
    price_tier: props.priceTier || undefined,
    weekend_only: props.weekendOnly || undefined,
    indoor: props.indoorOnly || undefined,
    exclude_longrun: excludeLongrun.value,
  })
)

const rssUrl = computed(() =>
  api.buildRssUrl({
    city: props.city,
    genre: props.genre,
    district: props.district || undefined,
    price_tier: props.priceTier || undefined,
    weekend_only: props.weekendOnly || undefined,
    indoor: props.indoorOnly || undefined,
  })
)

const fullIcsUrl = computed(() => `${window.location.origin}${icsUrl.value}`)
const fullRssUrl = computed(() => `${window.location.origin}${rssUrl.value}`)
const webcalUrl = computed(() => fullIcsUrl.value.replace(/^https?:\/\//, 'webcal://'))

async function copyLink(url: string, kind: 'ics' | 'rss') {
  if (await copyTextSafe(url)) {
    copiedKind.value = kind
    window.setTimeout(() => { copiedKind.value = '' }, 2000)
  }
}
</script>
