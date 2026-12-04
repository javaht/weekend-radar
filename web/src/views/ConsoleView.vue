<template>
  <div class="mx-auto max-w-[880px] space-y-5 px-4 pb-20 pt-5 sm:px-6">
    <!-- 手动控制与实时诊断 -->
    <section class="panel p-5">
      <div class="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 class="text-[16px] font-semibold tracking-tight text-ink">手动运行与源探测</h2>
          <p class="mt-1 text-[12px] text-muted">
            当前目标城市：<strong class="text-ink">{{ city }}</strong>（跟随顶部城市切换）；探测接口可一键验证 LLM 与数据源连通性
          </p>
        </div>

        <div class="flex flex-wrap items-center gap-2">
          <button
            @click="handleProbe"
            :disabled="probing || isBusy || props.taskStatus.running"
            class="tactile-button flex h-[38px] items-center gap-1.5 rounded-xl border border-hairline bg-surface-soft px-3 text-[12px] font-medium text-ink transition-colors hover:border-ink/30 disabled:opacity-50"
          >
            <span v-if="probing" class="h-3 w-3 animate-spin rounded-full border-2 border-ink border-t-transparent"></span>
            <span>{{ probing ? '探测中…' : '连通性探测 (Probe)' }}</span>
          </button>
          <button
            @click="handlePlan"
            :disabled="isBusy || props.taskStatus.running"
            class="tactile-button flex h-[38px] items-center gap-1.5 rounded-xl border border-hairline bg-white px-3 text-[12px] font-medium text-ink transition-colors hover:border-ink/30 disabled:opacity-50"
            title="只抓不写库、不推送，预览当前配置下的采集结果"
          >
            <span>只读试跑 (Plan)</span>
          </button>
          <button
            @click="handleDigest"
            :disabled="isBusy || props.taskStatus.running"
            class="tactile-button flex h-[38px] items-center gap-1.5 rounded-xl border border-hairline bg-white px-3 text-[12px] font-medium text-ink transition-colors hover:border-ink/30 disabled:cursor-not-allowed disabled:opacity-50"
            title="从现有活动库生成并推送「本周末去哪儿」精选速览"
          >
            <span>推送本周末精选</span>
          </button>
          <button
            @click="handleRun"
            :disabled="isBusy || props.taskStatus.running"
            class="btn-primary tactile-button flex h-[38px] items-center disabled:cursor-not-allowed disabled:opacity-50"
          >
            <span v-if="isBusy || props.taskStatus.running" class="mr-2 inline-block h-3 w-3 animate-spin rounded-full border-2 border-white border-t-transparent align-middle"></span>
            立即执行 · {{ city }}
          </button>
        </div>
      </div>

      <!-- 上次执行结果摘要条 -->
      <div
        v-if="props.taskStatus.last_result"
        class="mt-3 flex flex-wrap items-center justify-between gap-2 rounded-xl border border-hairline bg-surface-soft px-3 py-2 text-[12px]"
      >
        <span>
          最近一次任务结果：
          <strong :class="props.taskStatus.last_result.success ? 'text-accent-green' : (props.taskStatus.last_result.stopped ? 'text-accent-amber' : 'text-accent')">
            {{ props.taskStatus.last_result.success ? '执行成功' : (props.taskStatus.last_result.stopped ? '已手动中止' : `退出码 ${props.taskStatus.last_result.exit_code}`) }}
          </strong>
        </span>
        <button
          v-if="props.taskStatus.last_result.success"
          @click="$emit('navigate', 'intel')"
          class="text-[11px] font-medium text-accent-blue hover:underline"
        >
          查看最新活动情报 →
        </button>
      </div>

      <!-- Probe 结果展示面板 -->
      <div v-if="probeResult" class="mt-4 rounded-xl border border-hairline bg-surface-soft p-3.5 text-[12px]">
        <div class="flex flex-wrap items-center justify-between gap-2 border-b border-hairline pb-2">
          <div class="font-medium text-ink">
            {{ probeResult.city }} 探测完成：✅ {{ probeResult.ok_count }} / ❌ {{ probeResult.fail_count }}
          </div>
          <div class="flex flex-wrap items-center gap-2">
            <span
              v-for="lp in probeResult.llm_probe"
              :key="lp.protocol"
              class="rounded-md px-2 py-0.5 text-[11px]"
              :class="lp.ok ? 'bg-accent-green/10 text-accent-green' : 'bg-accent-soft text-accent'"
            >
              LLM {{ lp.protocol }}: {{ lp.ok ? '通' : lp.note }}
            </span>
            <button @click="probeResult = null" class="text-[11px] text-muted hover:text-ink">收起</button>
          </div>
        </div>
        <div class="mt-2 max-h-48 overflow-y-auto">
          <div
            v-for="s in probeResult.sources"
            :key="s.name"
            class="flex items-center justify-between gap-2 border-b border-hairline/60 py-1.5 text-[11px] last:border-none"
          >
            <div class="flex items-center gap-2">
              <span :class="s.ok ? 'text-accent-green' : 'text-accent'">{{ s.ok ? '✅' : '❌' }}</span>
              <span class="font-mono font-medium text-ink">{{ s.name }}</span>
              <span v-if="!s.enabled" class="rounded bg-white px-1 text-[10px] text-muted-soft">已停用</span>
            </div>
            <span class="truncate text-muted" :title="s.note">{{ s.note }}</span>
          </div>
        </div>
      </div>
    </section>

    <!-- 定时任务 -->
    <section class="panel p-5">
      <div>
        <h2 class="text-[16px] font-semibold tracking-tight text-ink">定时任务</h2>
        <p class="mt-1 text-[12px] text-muted">
          依赖本服务常驻运行，支持多城市串联排队执行（若使用 Web 定时，无需再装系统 crontab）
        </p>
      </div>

      <!-- 已有定时 -->
      <div v-if="schedules.length" class="mt-4 space-y-2">
        <div
          v-for="s in schedules"
          :key="s.id"
          class="flex items-center justify-between gap-3 rounded-xl border border-hairline bg-surface-soft px-3 py-2.5"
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
      <p v-else class="mt-4 text-[12px] text-muted-soft">还没有定时任务，保存后立即生效</p>

      <div class="mt-4 grid grid-cols-1 gap-4 sm:grid-cols-4">
        <div>
          <label class="field-label">任务类型</label>
          <select v-model="schedule.task_type" class="field">
            <option value="run">日常采集 + 差分推送</option>
            <option value="digest">本周末精选速览</option>
          </select>
        </div>
        <div>
          <label class="field-label">频率</label>
          <select v-model="schedule.mode" class="field">
            <option value="daily">每天</option>
            <option value="weekly">每周指定星期</option>
          </select>
        </div>
        <div>
          <label class="field-label">时间</label>
          <input v-model="schedule.time" type="time" class="field" />
        </div>
        <div>
          <label class="field-label">定时目标城市</label>
          <select v-model="scheduleCity" class="field">
            <option v-for="c in cityOptions" :key="c" :value="c">{{ c }}</option>
          </select>
        </div>
      </div>

      <div v-if="schedule.task_type === 'digest'" class="mt-3">
        <label class="inline-flex cursor-pointer items-center gap-2 text-[12px] text-muted">
          <input v-model="schedule.refresh" type="checkbox" class="h-3.5 w-3.5 accent-ink" />
          <span>推送精选前先刷新抓取一次该城市活动（推荐勾选）</span>
        </label>
      </div>

      <div v-if="schedule.mode === 'weekly'" class="mt-3 flex flex-wrap gap-2">
        <button
          v-for="d in 7"
          :key="d"
          type="button"
          @click="toggleWeekday(d)"
          class="tactile-button rounded-lg border px-2.5 py-1 text-[12px] transition-colors"
          :class="schedule.weekdays.includes(d)
            ? 'border-ink bg-ink text-white'
            : 'border-hairline bg-white text-muted hover:border-ink/30 hover:text-ink'"
        >
          周{{ '一二三四五六日'[d - 1] }}
        </button>
      </div>

      <div class="mt-4 flex flex-wrap items-center justify-between gap-4 border-t border-hairline pt-4">
        <div class="flex flex-wrap items-center gap-2">
          <p class="min-w-0 text-[12px] text-muted-soft">
            {{ schedules.length ? '同城同类型定时会覆盖更新（采集与周末精选可并存）' : '保存后按设定时间自动执行' }}
          </p>
          <button
            type="button"
            @click="addThursdayDigestPreset"
            :disabled="scheduleLoading || scheduleSaving"
            class="tactile-button rounded-lg border border-hairline bg-white px-2.5 py-1 text-[11px] text-accent-blue transition-colors hover:border-accent-blue/40 disabled:opacity-50"
          >
            + 一键添加周四 20:00 周末精选
          </button>
        </div>
        <button
          @click="saveSchedule"
          :disabled="scheduleLoading || scheduleSaving"
          class="tactile-button flex h-[38px] items-center gap-1.5 rounded-xl border border-hairline bg-surface-soft px-4 text-[12px] font-medium text-ink transition-colors hover:border-ink/30 disabled:opacity-50"
        >
          <span v-if="scheduleSaving" class="h-3 w-3 animate-spin rounded-full border-2 border-muted border-t-transparent"></span>
          <span>{{ scheduleSaving ? '保存中…' : (scheduleSaved ? '已保存' : '保存定时任务') }}</span>
        </button>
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
            v-if="props.taskStatus.running && props.taskStatus.task_type === 'run'"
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
          暂无日志输出。点击「立即执行 · {{ city }}」或「连通性探测」开始。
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
import { ref, watch, onMounted, onUnmounted, nextTick } from 'vue'
import { api, type ScheduleItem, type ProbeResponse } from '../api/client'

const props = defineProps<{
  city: string
  taskStatus: { running: boolean; task_type: string | null; last_result?: Record<string, any> }
  dataVersion?: number
}>()

const emit = defineEmits<{
  (e: 'task-finished'): void
  (e: 'navigate', tab: string): void
  (e: 'toast', msg: string, kind?: 'info' | 'ok' | 'error'): void
}>()

const isBusy = ref(false)
const probing = ref(false)
const probeResult = ref<ProbeResponse | null>(null)
const stopping = ref(false)
let statusTimer: number | null = null
const logs = ref<string[]>([])
const autoScroll = ref(true)
const sseConnected = ref(false)
const terminalRef = ref<HTMLDivElement | null>(null)

const schedules = ref<ScheduleItem[]>([])
const scheduleCity = ref(props.city)
const cityOptions = ref<string[]>([props.city])
let lastTopCity = props.city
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
  if (!scheduleCity.value || scheduleCity.value === lastTopCity) {
    scheduleCity.value = v
  }
  lastTopCity = v
  if (v && !cityOptions.value.includes(v)) {
    cityOptions.value = [...cityOptions.value, v]
  }
})

async function loadCities() {
  try {
    const res = await api.getPresets()
    const names = (res.cities || []).map(c => c.name).filter(Boolean)
    if (names.length) {
      cityOptions.value = names
      if (!names.includes(scheduleCity.value)) scheduleCity.value = names[0]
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
    const res = await api.saveSchedule({
      mode: schedule.value.mode,
      time: schedule.value.time,
      weekdays: schedule.value.weekdays,
      city: scheduleCity.value,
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

async function addThursdayDigestPreset() {
  scheduleSaving.value = true
  scheduleSaved.value = false
  try {
    const res = await api.saveSchedule({
      mode: 'weekly',
      time: '20:00',
      weekdays: [4],
      city: scheduleCity.value,
      task_type: 'digest',
      enabled: true,
      refresh: true,
    })
    schedules.value = res.items || []
    scheduleSaved.value = true
    emit('toast', '已添加周四晚 20:00 周末精选推送', 'ok')
    if (scheduleSavedTimer) clearTimeout(scheduleSavedTimer)
    scheduleSavedTimer = window.setTimeout(() => { scheduleSaved.value = false }, 2000)
  } catch (e: any) {
    notifyErr(e.message || '添加失败')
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

async function handleProbe() {
  probing.value = true
  try {
    probeResult.value = await api.triggerProbe({ city: props.city })
    emit('toast', `探测完成：${probeResult.value.ok_count} 源正常，${probeResult.value.fail_count} 源异常`, 'info')
  } catch (e: any) {
    notifyErr(e.message || '探测失败')
  } finally {
    probing.value = false
  }
}

async function handlePlan() {
  isBusy.value = true
  try {
    await api.triggerPlan({ city: props.city })
    startFastStatusPoll()
  } catch (e: any) {
    isBusy.value = false
    notifyErr(e.message || '试跑启动失败')
    emit('task-finished')
  }
}

async function handleDigest() {
  isBusy.value = true
  try {
    await api.triggerDigest({ city: props.city })
    startFastStatusPoll()
  } catch (e: any) {
    isBusy.value = false
    notifyErr(e.message || '触发周末精选失败')
    emit('task-finished')
  }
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
    await api.triggerRun({ city: props.city })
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
