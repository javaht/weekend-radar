<template>
  <div class="mx-auto max-w-[880px] space-y-5 px-4 pb-20 pt-5 sm:px-6">
    <!-- 采集与定时任务（共用城市与推送策略） -->
    <section class="panel p-5">
      <div class="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 class="text-[16px] font-semibold tracking-tight text-ink">采集与定时任务</h2>
          <p class="mt-1 text-[12px] text-muted">
            选一次城市与推送范围，可直接立即执行或保存为定时任务（依赖本服务常驻运行）
          </p>
        </div>
        <span class="inline-flex items-center gap-1.5 rounded-full border border-hairline bg-surface-soft px-2.5 py-1">
          <span class="relative flex h-1.5 w-1.5">
            <span v-if="props.taskStatus.running" class="absolute inline-flex h-full w-full animate-ping rounded-full opacity-60" :class="props.taskStatus.stopping ? 'bg-accent-amber' : 'bg-accent-green'"></span>
            <span class="relative inline-flex h-1.5 w-1.5 rounded-full" :class="props.taskStatus.running ? (props.taskStatus.stopping ? 'bg-accent-amber' : 'bg-accent-green') : 'bg-hairline'"></span>
          </span>
          <span class="whitespace-nowrap text-[11px] font-medium" :class="props.taskStatus.running ? (props.taskStatus.stopping ? 'text-accent-amber' : 'text-accent-green') : 'text-muted'">
            {{ props.taskStatus.running ? (props.taskStatus.stopping ? '停止中' : `${(props.taskStatus.task_type || '任务').toUpperCase()} 中`) : '就绪' }}
          </span>
        </span>
      </div>

      <!-- 采集城市与推送范围选择器 -->
      <div class="mt-4 space-y-3 rounded-xl border border-hairline bg-surface-soft/70 p-3.5">
        <!-- 1. 采集城市 -->
        <div>
          <div class="flex flex-wrap items-center justify-between gap-2 text-[12px]">
            <span class="font-medium text-ink">
              采集城市（已选 {{ selectedRunCities.length }} / {{ cityOptions.length }} 城）
            </span>
            <div class="flex flex-wrap items-center gap-2 text-[11px]">
              <select
                v-if="selectedRunCities.length > 1"
                v-model.number="runConcurrency"
                aria-label="并发上限"
                class="rounded-lg border border-hairline bg-white px-2 py-0.5 text-[11px] text-ink outline-none"
                title="同时采集的城市数量（按域名自动限频，防反爬与网关 429）"
              >
                <option :value="1">1 (串行)</option>
                <option :value="2">2 城并发</option>
                <option :value="3">3 城并发 (推荐)</option>
                <option :value="4">4 城并发</option>
                <option :value="6">6 城并发</option>
              </select>
              <button
                type="button"
                @click="selectSingleRunCity(props.city)"
                class="text-muted hover:text-ink hover:underline"
              >
                仅当前城 ({{ props.city }})
              </button>
            </div>
          </div>
          <div class="mt-2 flex flex-wrap gap-1.5">
            <button
              v-for="c in cityOptions"
              :key="c"
              type="button"
              @click="toggleRunCity(c)"
              class="tactile-button rounded-full border px-2.5 py-1 text-[11px] transition-colors"
              :class="selectedRunCities.includes(c)
                ? 'border-ink bg-ink font-medium text-white'
                : 'border-hairline bg-white text-muted hover:border-ink/30 hover:text-ink'"
            >
              {{ c }}
            </button>
            <button
              type="button"
              @click="toggleAllRunCities"
              class="tactile-button rounded-full border px-2.5 py-1 text-[11px] font-medium transition-colors"
              :class="isAllRunCitiesSelected
                ? 'border-ink bg-ink text-white'
                : 'border-hairline bg-white text-muted hover:border-ink/30 hover:text-ink'"
            >
              All
            </button>
          </div>
        </div>

        <!-- 2. 推送范围 -->
        <div class="border-t border-hairline/70 pt-2.5">
          <div class="flex flex-wrap items-center gap-2 text-[12px]">
            <span class="font-medium text-ink">推送范围</span>
            <button
              type="button"
              @click="pushMode = 'none'"
              class="tactile-button rounded-full border px-2.5 py-0.5 text-[11px] transition-colors"
              :class="pushMode === 'none'
                ? 'border-ink bg-ink font-medium text-white'
                : 'border-hairline bg-white text-muted hover:text-ink'"
            >
              仅入库不推送
            </button>
            <button
              type="button"
              @click="pushMode = 'collected'"
              class="tactile-button rounded-full border px-2.5 py-0.5 text-[11px] transition-colors"
              :class="pushMode === 'collected'
                ? 'border-ink bg-ink font-medium text-white'
                : 'border-hairline bg-white text-muted hover:text-ink'"
            >
              推送采集所选城市
            </button>
            <span class="text-[11px] text-muted-soft">
              <template v-if="pushMode === 'none'">所有选中城市只抓活动入库，不发任何推送</template>
              <template v-else>采集完成后向当前选中的采集城市发送推送</template>
            </span>
          </div>
        </div>
      </div>

      <!-- 定时策略参数 -->
      <div class="mt-4">
        <div class="grid grid-cols-1 gap-3 sm:grid-cols-3">
          <div>
            <label class="mb-1 block text-[11px] font-medium text-muted">任务类型</label>
            <select v-model="schedule.task_type" class="field">
              <option value="run">日常采集 + 差分推送</option>
              <option value="digest">本周末精选速览</option>
            </select>
          </div>
          <div>
            <label class="mb-1 block text-[11px] font-medium text-muted">频率</label>
            <select v-model="schedule.mode" class="field">
              <option value="daily">每天</option>
              <option value="weekly">每周指定星期</option>
            </select>
          </div>
          <div>
            <label class="mb-1 block text-[11px] font-medium text-muted">时间</label>
            <input v-model="schedule.time" type="time" class="field" />
          </div>
        </div>

        <div v-if="schedule.mode === 'weekly'" class="mt-2.5 flex flex-wrap gap-1.5">
          <button
            v-for="d in 7"
            :key="d"
            type="button"
            @click="toggleWeekday(d)"
            class="tactile-button rounded-lg border px-2.5 py-1 text-[11px] transition-colors"
            :class="schedule.weekdays.includes(d)
              ? 'border-ink bg-ink text-white'
              : 'border-hairline bg-white text-muted hover:border-ink/30 hover:text-ink'"
          >
            周{{ '一二三四五六日'[d - 1] }}
          </button>
        </div>

        <label
          v-if="schedule.task_type === 'digest'"
          class="mt-2.5 inline-flex cursor-pointer items-center gap-2 text-[12px] text-muted"
        >
          <input v-model="schedule.refresh" type="checkbox" class="h-3.5 w-3.5 accent-ink" />
          <span>推送精选前先刷新抓取一次该城市活动（推荐勾选）</span>
        </label>
      </div>

      <!-- 动作栏：左生效摘要，右保存定时任务 + 立即执行 -->
      <div class="mt-4 flex flex-wrap items-center justify-between gap-2">
        <span class="rounded-full border border-hairline bg-surface-soft px-2.5 py-1 text-[11px] text-muted">
          {{ scheduleScopeSummary }}
        </span>
        <div class="ml-auto flex flex-wrap items-center gap-2">
          <button
            @click="saveSchedule"
            :disabled="scheduleLoading || scheduleSaving"
            class="tactile-button flex h-[38px] items-center justify-center gap-1.5 whitespace-nowrap rounded-xl border border-hairline bg-white px-4 text-[12px] font-medium text-ink transition-colors hover:border-ink/30 disabled:opacity-50"
          >
            <span v-if="scheduleSaving" class="h-3 w-3 animate-spin rounded-full border-2 border-muted border-t-transparent"></span>
            <span>{{ scheduleSaving ? '保存中…' : (scheduleSaved ? '已保存' : '保存定时任务') }}</span>
          </button>
          <button
            @click="handleRun"
            :disabled="isBusy || props.taskStatus.running"
            class="btn-primary tactile-button flex h-[38px] items-center whitespace-nowrap disabled:cursor-not-allowed disabled:opacity-50"
          >
            <span v-if="isBusy || props.taskStatus.running" class="mr-2 inline-block h-3 w-3 animate-spin rounded-full border-2 border-white border-t-transparent align-middle"></span>
            立即执行 · {{ runButtonCityLabel }}
          </button>
        </div>
      </div>

      <!-- 已有定时任务列表 -->
      <div class="mt-4 border-t border-hairline pt-3.5">
        <div class="flex items-center justify-between gap-2">
          <h3 class="text-[12px] font-semibold text-ink">已配置的定时任务</h3>
          <span class="text-[11px] text-muted-soft">{{ schedules.length }} 条</span>
        </div>
        <div v-if="schedules.length" class="mt-2.5 space-y-2">
          <div
            v-for="s in schedules"
            :key="s.id"
            class="flex items-center justify-between gap-3 rounded-xl border border-hairline bg-surface-soft px-3 py-2"
            :class="{ 'opacity-60': s.enabled === false }"
          >
            <div class="min-w-0 overflow-hidden">
              <div class="flex flex-wrap items-center gap-x-2 gap-y-1 text-[12px]">
                <span class="font-semibold text-ink">{{ s.effective_city }}</span>
                <span
                  class="rounded-md px-1.5 py-0.5 text-[10px] font-medium"
                  :class="s.task_type === 'digest' ? 'bg-accent-blue/10 text-accent-blue' : 'bg-white text-muted border border-hairline'"
                >
                  {{ s.task_type === 'digest' ? (s.refresh ? '周末精选·先刷新' : '周末精选') : '日常采集' }}
                </span>
                <span
                  v-if="s.dry_run"
                  class="rounded-md bg-surface-subtle px-1.5 py-0.5 text-[10px] text-muted"
                >
                  仅入库不推
                </span>
                <span
                  v-else-if="s.push_cities && s.push_cities.length"
                  class="rounded-md bg-accent-blue/10 px-1.5 py-0.5 text-[10px] text-accent-blue"
                >
                  仅推 {{ s.push_cities.join('、') }}
                </span>
                <span class="text-muted">{{ freqLabel(s) }} {{ s.time }}</span>
                <span class="text-muted-soft">
                  {{ s.enabled === false ? '已暂停' : `下次 ${nextRunText(s.next_run)}` }}
                </span>
              </div>
            </div>
            <div class="flex flex-shrink-0 items-center gap-1.5">
              <button
                @click="toggleScheduleEnabled(s)"
                :disabled="scheduleSaving"
                class="tactile-button rounded-lg border border-hairline bg-white px-2.5 py-1 text-[11px] text-muted transition-colors hover:border-ink/30 hover:text-ink disabled:opacity-50"
              >
                {{ s.enabled === false ? '恢复' : '暂停' }}
              </button>
              <button
                @click="deleteSchedule(s)"
                :disabled="scheduleSaving"
                class="tactile-button rounded-lg border border-hairline bg-white px-2.5 py-1 text-[11px] text-muted transition-colors hover:border-accent/40 hover:text-accent disabled:opacity-50"
              >
                删除
              </button>
            </div>
          </div>
        </div>
        <p v-else class="mt-2 text-[12px] text-muted-soft">还没有定时任务，保存后立即生效</p>
      </div>
    </section>

    <!-- 实时终端 -->
    <section class="panel overflow-hidden">
      <div class="flex items-center justify-between border-b border-hairline bg-surface-soft px-4 py-2.5">
        <div class="flex items-center gap-2">
          <span
            class="h-2 w-2 rounded-full"
            :class="sseConnected ? 'bg-accent-green' : 'bg-accent-amber'"
            :title="sseConnected ? '日志流已连接' : '日志流重连中…'"
          ></span>
          <span class="font-mono text-[11px] text-muted">运行日志</span>
        </div>
        <div class="flex items-center gap-3">
          <button
            v-if="props.taskStatus.running && (props.taskStatus.task_type === 'run' || props.taskStatus.task_type === 'digest')"
            @click="handleStop"
            :disabled="stopping"
            :title="stopping ? '当前数据源结束后终止，本轮不入库' : '中止本轮任务（当前数据源结束后生效）'"
            class="font-mono text-[11px] text-accent transition-colors hover:underline disabled:opacity-60"
          >
            {{ stopping ? '正在停止…' : '停止任务' }}
          </button>
          <button
            @click="autoScroll = !autoScroll"
            class="font-mono text-[11px] text-muted transition-colors hover:text-ink"
          >
            {{ autoScroll ? '滚屏锁定: 开' : '滚屏锁定: 关' }}
          </button>
          <button
            @click="clearLogs"
            class="font-mono text-[11px] text-muted transition-colors hover:text-ink"
          >
            清屏
          </button>
        </div>
      </div>

      <div
        ref="terminalRef"
        class="h-96 select-text space-y-0.5 overflow-y-auto bg-surface-soft p-4 font-mono text-[12px] leading-relaxed"
      >
        <div v-if="logs.length === 0" class="py-8 text-center italic text-muted-soft">
          暂无日志输出。点击「立即执行 · {{ city }}」开始。
        </div>
        <div
          v-for="(log, idx) in logs"
          :key="idx"
          class="whitespace-pre-wrap break-all"
          :class="getLogLineClass(log)"
        >
          {{ log }}
        </div>
      </div>
    </section>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, watch, onMounted, onUnmounted, nextTick } from 'vue'
import { api, type ScheduleItem } from '../api/client'

const props = defineProps<{
  city: string
  taskStatus: { running: boolean; task_type: string | null; city?: string | null; stopping?: boolean; last_result?: Record<string, any> }
  dataVersion?: number
}>()

const emit = defineEmits<{
  (e: 'task-finished'): void
  (e: 'navigate', tab: string): void
  (e: 'toast', msg: string, kind?: 'info' | 'ok' | 'error'): void
}>()

const isBusy = ref(false)
const stopping = ref(false)
let statusTimer: number | null = null
const logs = ref<string[]>([])
const autoScroll = ref(true)
const sseConnected = ref(false)
const terminalRef = ref<HTMLDivElement | null>(null)

const schedules = ref<ScheduleItem[]>([])
const cityOptions = ref<string[]>([props.city])
const selectedRunCities = ref<string[]>([props.city])
const runCitiesCustomized = ref(false)
const runConcurrency = ref(3)
const pushMode = ref<'none' | 'collected'>('none')

const schedule = ref({
  mode: 'daily' as 'daily' | 'weekly',
  time: '09:00',
  weekdays: [1, 2, 3, 4, 5, 6, 7] as number[],
  task_type: 'run' as 'run' | 'digest',
  refresh: true,
})
const scheduleLoading = ref(false)
const scheduleSaving = ref(false)
const scheduleSaved = ref(false)
let scheduleSavedTimer: number | null = null

const selectedCitiesLabel = computed(() => {
  const n = selectedRunCities.value.length
  const total = cityOptions.value.length
  if (n >= total && total > 1) return `全部 ${n} 城`
  if (n <= 1) return selectedRunCities.value[0] || props.city
  if (n === 2) return selectedRunCities.value.join('、')
  return `${n} 城`
})

const runButtonCityLabel = computed(() => {
  if (props.taskStatus.running && props.taskStatus.city) {
    return props.taskStatus.city
  }
  return selectedCitiesLabel.value
})

const scheduleScopeSummary = computed(() => {
  if (schedule.value.task_type === 'digest') {
    return `精选推送：${selectedCitiesLabel.value}`
  }
  return pushMode.value === 'none'
    ? `${selectedCitiesLabel.value} · 仅入库不推`
    : `${selectedCitiesLabel.value} · 推送所选`
})

const isAllRunCitiesSelected = computed(() =>
  cityOptions.value.length > 0
  && selectedRunCities.value.length >= cityOptions.value.length
  && cityOptions.value.every(c => selectedRunCities.value.includes(c))
)

function toggleAllRunCities() {
  if (isAllRunCitiesSelected.value) {
    selectSingleRunCity(props.city)
  } else {
    runCitiesCustomized.value = true
    selectedRunCities.value = [...cityOptions.value]
  }
}

function selectSingleRunCity(c: string) {
  runCitiesCustomized.value = false
  selectedRunCities.value = [c]
}

function toggleRunCity(c: string) {
  runCitiesCustomized.value = true
  const cur = selectedRunCities.value
  if (cur.includes(c)) {
    if (cur.length <= 1) return
    selectedRunCities.value = cur.filter(x => x !== c)
  } else {
    selectedRunCities.value = [...cur, c]
  }
}

function notifyErr(msg: string) {
  emit('toast', msg, 'error')
}

function toggleWeekday(d: number) {
  const list = schedule.value.weekdays
  schedule.value.weekdays = list.includes(d)
    ? list.filter(x => x !== d)
    : [...list, d].sort((a, b) => a - b)
}

watch(() => props.city, (v) => {
  if (!runCitiesCustomized.value) {
    selectedRunCities.value = [v]
  }
  if (v && !cityOptions.value.includes(v)) {
    cityOptions.value = [...cityOptions.value, v]
  }
})

async function loadCities() {
  try {
    const [res, cfgRes] = await Promise.all([
      api.getPresets(),
      api.getConfig().catch(() => null),
    ])
    const names = (res.cities || []).map(c => c.name).filter(Boolean)
    if (names.length) {
      cityOptions.value = names
    }
    const rawConc = Number(cfgRes?.sections?.radar?.city_concurrency)
    if (Number.isFinite(rawConc) && rawConc >= 1 && rawConc <= 6) {
      runConcurrency.value = rawConc
    }
  } catch {}
}

function freqLabel(s: ScheduleItem) {
  if (s.mode !== 'weekly') return '每天'
  return '每周' + s.weekdays.map(d => '周' + '一二三四五六日'[d - 1]).join('、')
}

function nextRunText(iso?: string | null) {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} 周${'日一二三四五六'[d.getDay()]} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}

async function loadSchedules() {
  scheduleLoading.value = true
  try {
    const res = await api.getSchedules()
    schedules.value = res.items || []
  } catch {} finally {
    scheduleLoading.value = false
  }
}

async function saveSchedule() {
  scheduleSaving.value = true
  scheduleSaved.value = false
  try {
    const cities = [...selectedRunCities.value]
    const isRun = schedule.value.task_type === 'run'
    const noPush = pushMode.value === 'none'
    const res = await api.saveSchedule({
      mode: schedule.value.mode,
      time: schedule.value.time,
      weekdays: schedule.value.weekdays,
      cities,
      push_cities: isRun && !noPush ? cities : [],
      dry_run: isRun && noPush,
      task_type: schedule.value.task_type,
      enabled: true,
      refresh: schedule.value.task_type === 'digest' ? schedule.value.refresh : false,
    })
    schedules.value = res.items || []
    scheduleSaved.value = true
    emit('toast', '定时任务已保存', 'ok')
    if (scheduleSavedTimer) clearTimeout(scheduleSavedTimer)
    scheduleSavedTimer = window.setTimeout(() => { scheduleSaved.value = false }, 2000)
  } catch (e: any) {
    notifyErr(e.message || '保存定时任务失败')
  } finally {
    scheduleSaving.value = false
  }
}

async function toggleScheduleEnabled(item: ScheduleItem) {
  scheduleSaving.value = true
  try {
    const res = await api.saveSchedule({
      id: item.id,
      mode: item.mode,
      time: item.time,
      weekdays: item.weekdays,
      city: item.city || item.effective_city,
      cities: item.cities,
      push_cities: item.push_cities || [],
      dry_run: Boolean(item.dry_run),
      task_type: item.task_type,
      enabled: item.enabled === false,
      refresh: Boolean(item.refresh),
    })
    schedules.value = res.items || []
    emit('toast', item.enabled === false ? '定时任务已恢复' : '定时任务已暂停', 'ok')
  } catch (e: any) {
    notifyErr(e.message || '切换定时状态失败')
  } finally {
    scheduleSaving.value = false
  }
}

function startFastStatusPoll() {
  emit('task-finished')
  if (statusTimer) clearInterval(statusTimer)
  let tries = 0
  statusTimer = window.setInterval(async () => {
    tries += 1
    try {
      const s = await api.getStatus()
      if (s.running || tries > 20) {
        if (statusTimer) { clearInterval(statusTimer); statusTimer = null }
        isBusy.value = false
        emit('task-finished')
      }
    } catch {}
  }, 500)
}

async function deleteSchedule(item: ScheduleItem) {
  if (!window.confirm(`删除「${item.effective_city}」${freqLabel(item)} ${item.time} 的定时任务？`)) return
  scheduleSaving.value = true
  try {
    const res = await api.deleteSchedule(item.id)
    schedules.value = res.items || []
    emit('toast', '定时任务已删除', 'ok')
  } catch (e: any) {
    notifyErr(e.message || '删除失败')
  } finally {
    scheduleSaving.value = false
  }
}

let eventSource: EventSource | null = null

function setupSSE() {
  if (eventSource) {
    eventSource.close()
  }
  eventSource = new EventSource('/api/radar/logs/stream')
  eventSource.onopen = () => {
    sseConnected.value = true
  }
  eventSource.onerror = () => {
    sseConnected.value = false
  }
  eventSource.onmessage = (event) => {
    sseConnected.value = true
    if (event.data) {
      logs.value.push(event.data)
      if (logs.value.length > 800) {
        logs.value.shift()
      }
      if (autoScroll.value) {
        nextTick(() => {
          if (terminalRef.value) {
            terminalRef.value.scrollTop = terminalRef.value.scrollHeight
          }
        })
      }
    }
  }
}

async function handleRun() {
  isBusy.value = true
  try {
    const noPush = pushMode.value === 'none'
    await api.triggerRun({
      cities: selectedRunCities.value,
      concurrency: runConcurrency.value,
      dry_run: noPush,
      push_cities: noPush ? [] : selectedRunCities.value,
    })
    startFastStatusPoll()
  } catch (e: any) {
    isBusy.value = false
    notifyErr(e.message || '启动任务失败')
    emit('task-finished')
  }
}

async function handleStop() {
  stopping.value = true
  try {
    await api.stopRun()
    emit('task-finished')
    if (statusTimer) clearInterval(statusTimer)
    statusTimer = window.setInterval(async () => {
      try {
        const s = await api.getStatus()
        if (!s.running) {
          if (statusTimer) { clearInterval(statusTimer); statusTimer = null }
          stopping.value = false
          emit('task-finished')
        }
      } catch {}
    }, 1500)
  } catch (e: any) {
    stopping.value = false
    notifyErr(e.message || '停止请求失败')
  }
}

watch(() => props.taskStatus.running, (running) => {
  if (!running) {
    stopping.value = false
    if (statusTimer) { clearInterval(statusTimer); statusTimer = null }
  }
})

async function clearLogs() {
  try {
    await api.clearLogs()
    logs.value = []
  } catch (e: any) {
    notifyErr(e.message || '清屏失败')
  }
}

function getLogLineClass(line: string) {
  if (line.includes('[PASS]') || line.includes('成功') || line.includes('✅')) {
    return 'text-accent-green'
  }
  if (line.includes('[失败]') || line.includes('[FAIL]') || line.includes('❌') || line.includes('异常')) {
    return 'font-semibold text-accent'
  }
  if (line.includes('[警告]') || line.includes('[!]')) {
    return 'text-accent-amber'
  }
  if (line.includes('模式:')) {
    return 'font-semibold text-accent-blue'
  }
  return 'text-muted'
}

onMounted(() => {
  setupSSE()
  loadSchedules()
  loadCities()
})

onUnmounted(() => {
  if (eventSource) {
    eventSource.close()
  }
  if (statusTimer) clearInterval(statusTimer)
  if (scheduleSavedTimer) clearTimeout(scheduleSavedTimer)
})
</script>
