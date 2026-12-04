<template>
  <div class="mx-auto max-w-[880px] space-y-5 px-4 pb-20 pt-5 sm:px-6">
    <!-- 手动控制与实时诊断 -->
    <section class="panel p-5">
      <div class="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 class="text-[16px] font-semibold tracking-tight text-ink">手动运行与源探测</h2>
          <p class="mt-1 text-[12px] text-muted">
            探测与试跑跟随顶部城市 <strong class="text-ink">{{ city }}</strong>；下方「采集城市」与「推送城市」独立选择，互不影响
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
            :disabled="isBusy || props.taskStatus.running || pushDisabled || selectedPushCities.length === 0"
            class="tactile-button flex h-[38px] items-center gap-1.5 rounded-xl border border-hairline bg-white px-3 text-[12px] font-medium text-ink transition-colors hover:border-ink/30 disabled:cursor-not-allowed disabled:opacity-50"
            title="仅向下方选中的「推送城市」发送本周末精选"
          >
            <span>{{ pushDisabled ? '已选不推送' : `推送本周末精选 · ${pushButtonLabel}` }}</span>
          </button>
          <button
            @click="handleRun"
            :disabled="isBusy || props.taskStatus.running"
            class="btn-primary tactile-button flex h-[38px] items-center disabled:cursor-not-allowed disabled:opacity-50"
          >
            <span v-if="isBusy || props.taskStatus.running" class="mr-2 inline-block h-3 w-3 animate-spin rounded-full border-2 border-white border-t-transparent align-middle"></span>
            立即执行 · 采 {{ runButtonCityLabel }}
          </button>
        </div>
      </div>

      <!-- 采集城市与推送城市独立选择区 -->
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

        <!-- 2. 推送城市（独立选择，绝不因采集多选而全部推送） -->
        <div class="border-t border-hairline/70 pt-3">
          <div class="flex flex-wrap items-center justify-between gap-2 text-[12px]">
            <span class="font-medium text-ink">
              推送城市（{{ pushDisabled ? '本次不推送' : `已选 ${selectedPushCities.length} 城` }}）
            </span>
            <div class="flex items-center gap-2 text-[11px]">
              <button
                type="button"
                @click="pushDisabled = !pushDisabled"
                class="tactile-button rounded-full border px-2.5 py-0.5 text-[11px] transition-colors"
                :class="pushDisabled
                  ? 'border-ink bg-ink font-medium text-white'
                  : 'border-hairline bg-white text-muted hover:border-ink/30 hover:text-ink'"
              >
                {{ pushDisabled ? '✓ 仅入库不推送' : '不推送' }}
              </button>
              <button
                v-if="pushDisabled || selectedPushCities.length !== 1 || selectedPushCities[0] !== props.city"
                type="button"
                @click="selectSinglePushCity(props.city)"
                class="text-muted hover:text-ink hover:underline"
              >
                仅推 {{ props.city }}
              </button>
            </div>
          </div>

          <div class="mt-2 flex flex-wrap gap-1.5" :class="{ 'opacity-45': pushDisabled }">
            <button
              v-for="c in cityOptions"
              :key="'push-' + c"
              type="button"
              @click="togglePushCity(c)"
              class="tactile-button rounded-full border px-2.5 py-1 text-[11px] transition-colors"
              :class="!pushDisabled && selectedPushCities.includes(c)
                ? 'border-accent-blue bg-accent-blue font-medium text-white'
                : 'border-hairline bg-white text-muted hover:border-ink/30 hover:text-ink'"
            >
              {{ c }}
            </button>
            <button
              type="button"
              @click="toggleAllPushCities"
              class="tactile-button rounded-full border px-2.5 py-1 text-[11px] font-medium transition-colors"
              :class="!pushDisabled && isAllPushCitiesSelected
                ? 'border-accent-blue bg-accent-blue text-white'
                : 'border-hairline bg-white text-muted hover:border-ink/30 hover:text-ink'"
            >
              All
            </button>
          </div>

          <p class="mt-2 text-[11px] text-muted-soft">
            <template v-if="pushDisabled">
              本次仅采集并写入 SQLite（{{ selectedRunCities.length }} 城），不发送任何推送通知。
            </template>
            <template v-else>
              立即执行：采集 <strong class="text-ink">{{ selectedRunCities.length }} 城</strong>，仅推送 <strong class="text-accent-blue">{{ effectiveRunPushLabel }}</strong>；精选按钮：仅推送 <strong class="text-accent-blue">{{ pushCitiesSummary }}</strong>
            </template>
          </p>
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
          <span v-if="props.taskStatus.last_result.cities_total > 1" class="ml-1.5 text-muted">
            （成功 {{ props.taskStatus.last_result.cities_ok }}/{{ props.taskStatus.last_result.cities_total }} 城）
          </span>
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
          <label class="field-label">{{ schedule.task_type === 'digest' ? '精选推送城市' : '定时采集城市' }}</label>
          <select v-model="scheduleTargetMode" class="field">
            <option value="single">单城市：{{ scheduleSingleCity }}</option>
            <option value="all">全部 {{ cityOptions.length }} 个预设城市</option>
            <option value="custom">自选多城 ({{ scheduleCustomCities.length }})</option>
          </select>
        </div>
      </div>

      <div v-if="scheduleTargetMode === 'single'" class="mt-3 flex flex-wrap items-center gap-2 text-[12px]">
        <span class="text-muted-soft">选择城市</span>
        <select v-model="scheduleSingleCity" class="field w-auto py-1 pr-7 text-[12px]">
          <option v-for="c in cityOptions" :key="'sc-' + c" :value="c">{{ c }}</option>
        </select>
      </div>

      <div v-if="scheduleTargetMode === 'custom'" class="mt-3 flex flex-wrap gap-1.5">
        <button
          v-for="c in cityOptions"
          :key="'schc-' + c"
          type="button"
          @click="toggleScheduleCustomCity(c)"
          class="tactile-button rounded-full border px-2.5 py-0.5 text-[11px] transition-colors"
          :class="scheduleCustomCities.includes(c)
            ? 'border-ink bg-ink font-medium text-white'
            : 'border-hairline bg-white text-muted hover:text-ink'"
        >
          {{ c }}
        </button>
      </div>

      <div v-if="schedule.task_type === 'run'" class="mt-3 space-y-2 rounded-xl border border-hairline/70 bg-surface-soft/50 p-3">
        <div class="flex flex-wrap items-center gap-2 text-[12px]">
          <span class="font-medium text-ink">定时推送</span>
          <button
            type="button"
            @click="schedulePushMode = 'custom'"
            class="tactile-button rounded-full border px-2.5 py-0.5 text-[11px]"
            :class="schedulePushMode === 'custom' ? 'border-ink bg-ink text-white' : 'border-hairline bg-white text-muted'"
          >
            指定推送城市 ({{ schedulePushCities.length }})
          </button>
          <button
            type="button"
            @click="schedulePushMode = 'none'"
            class="tactile-button rounded-full border px-2.5 py-0.5 text-[11px]"
            :class="schedulePushMode === 'none' ? 'border-ink bg-ink text-white' : 'border-hairline bg-white text-muted'"
          >
            仅入库不推
          </button>
          <button
            type="button"
            @click="schedulePushMode = 'default'"
            class="tactile-button rounded-full border px-2.5 py-0.5 text-[11px]"
            :class="schedulePushMode === 'default' ? 'border-ink bg-ink text-white' : 'border-hairline bg-white text-muted'"
          >
            按全局白名单
          </button>
        </div>
        <div v-if="schedulePushMode === 'custom'" class="flex flex-wrap gap-1.5">
          <button
            v-for="c in cityOptions"
            :key="'schp-' + c"
            type="button"
            @click="toggleSchedulePushCity(c)"
            class="tactile-button rounded-full border px-2.5 py-0.5 text-[11px]"
            :class="schedulePushCities.includes(c)
              ? 'border-accent-blue bg-accent-blue text-white'
              : 'border-hairline bg-white text-muted hover:text-ink'"
          >
            {{ c }}
          </button>
          <button
            type="button"
            @click="toggleAllSchedulePushCities"
            class="tactile-button rounded-full border px-2.5 py-0.5 text-[11px] font-medium"
            :class="schedulePushCities.length >= cityOptions.length
              ? 'border-accent-blue bg-accent-blue text-white'
              : 'border-hairline bg-white text-muted hover:text-ink'"
          >
            All
          </button>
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
import { computed, ref, watch, onMounted, onUnmounted, nextTick } from 'vue'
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
const cityOptions = ref<string[]>([props.city])
const selectedRunCities = ref<string[]>([props.city])
const runCitiesCustomized = ref(false)
const runConcurrency = ref(3)
const pushDisabled = ref(false)
const pushCitiesCustomized = ref(false)
const selectedPushCities = ref<string[]>([props.city])

const scheduleTargetMode = ref<'single' | 'all' | 'custom'>('single')
const scheduleSingleCity = ref(props.city)
const scheduleCustomCities = ref<string[]>([props.city])
const schedulePushMode = ref<'default' | 'none' | 'custom'>('custom')
const schedulePushCities = ref<string[]>([props.city])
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

const runButtonCityLabel = computed(() => {
  if (props.taskStatus.running && props.taskStatus.city) {
    return props.taskStatus.city
  }
  const n = selectedRunCities.value.length
  const total = cityOptions.value.length
  if (n >= total && total > 1) return `全部 ${n} 城`
  if (n <= 1) return selectedRunCities.value[0] || props.city
  if (n === 2) return selectedRunCities.value.join('、')
  return `${n} 城`
})

function formatCityListLabel(list: string[]): string {
  if (!list.length) return '无'
  if (list.length >= cityOptions.value.length && cityOptions.value.length > 1) {
    return `全部 ${list.length} 城`
  }
  if (list.length === 1) return list[0]
  if (list.length <= 2) return list.join('、')
  return `${list.slice(0, 2).join('、')} 等 ${list.length} 城`
}

const pushButtonLabel = computed(() => {
  if (selectedPushCities.value.length >= cityOptions.value.length && cityOptions.value.length > 1) {
    return `全部 ${selectedPushCities.value.length} 城`
  }
  if (selectedPushCities.value.length === 1) return selectedPushCities.value[0]
  return `${selectedPushCities.value.length} 城`
})

const pushCitiesSummary = computed(() => formatCityListLabel(selectedPushCities.value))

const effectiveRunPushLabel = computed(() => {
  const active = selectedPushCities.value.filter(c => selectedRunCities.value.includes(c))
  if (!active.length) return '无（推送城市未在本次采集内）'
  return formatCityListLabel(active)
})

const isAllPushCitiesSelected = computed(() =>
  cityOptions.value.length > 0
  && selectedPushCities.value.length >= cityOptions.value.length
  && cityOptions.value.every(c => selectedPushCities.value.includes(c))
)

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

function selectSinglePushCity(c: string) {
  pushDisabled.value = false
  pushCitiesCustomized.value = false
  selectedPushCities.value = [c]
}

function toggleAllPushCities() {
  pushDisabled.value = false
  pushCitiesCustomized.value = true
  if (isAllPushCitiesSelected.value) {
    selectedPushCities.value = [props.city]
  } else {
    selectedPushCities.value = [...cityOptions.value]
  }
}

function togglePushCity(c: string) {
  pushDisabled.value = false
  pushCitiesCustomized.value = true
  const cur = selectedPushCities.value
  if (cur.includes(c)) {
    if (cur.length <= 1) return
    selectedPushCities.value = cur.filter(x => x !== c)
  } else {
    selectedPushCities.value = [...cur, c]
  }
}

function toggleAllSchedulePushCities() {
  if (schedulePushCities.value.length >= cityOptions.value.length) {
    schedulePushCities.value = [props.city]
  } else {
    schedulePushCities.value = [...cityOptions.value]
  }
}

function toggleScheduleCustomCity(c: string) {
  const cur = scheduleCustomCities.value
  if (cur.includes(c)) {
    if (cur.length <= 1) return
    scheduleCustomCities.value = cur.filter(x => x !== c)
  } else {
    scheduleCustomCities.value = [...cur, c]
  }
}

function toggleSchedulePushCity(c: string) {
  const cur = schedulePushCities.value
  if (cur.includes(c)) {
    if (cur.length <= 1) return
    schedulePushCities.value = cur.filter(x => x !== c)
  } else {
    schedulePushCities.value = [...cur, c]
  }
}

function resolvedScheduleCities(): string[] {
  if (scheduleTargetMode.value === 'all') return [...cityOptions.value]
  if (scheduleTargetMode.value === 'custom' && scheduleCustomCities.value.length) {
    return [...scheduleCustomCities.value]
  }
  return [scheduleSingleCity.value || props.city]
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
  if (!scheduleSingleCity.value || scheduleSingleCity.value === lastTopCity) {
    scheduleSingleCity.value = v
  }
  if (!runCitiesCustomized.value) {
    selectedRunCities.value = [v]
  }
  if (!pushCitiesCustomized.value) {
    selectedPushCities.value = [v]
  }
  if (schedulePushMode.value === 'custom' && schedulePushCities.value.length === 1 && schedulePushCities.value[0] === lastTopCity) {
    schedulePushCities.value = [v]
  }
  lastTopCity = v
  if (v && !cityOptions.value.includes(v)) {
    cityOptions.value = [...cityOptions.value, v]
  }
})

watch(scheduleTargetMode, (mode) => {
  if (mode !== 'single' && schedulePushMode.value === 'default') {
    schedulePushMode.value = 'custom'
    if (!schedulePushCities.value.length) {
      schedulePushCities.value = [props.city]
    }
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
      if (!names.includes(scheduleSingleCity.value)) scheduleSingleCity.value = names[0]
    }
    const rawConc = Number(cfgRes?.sections?.radar?.city_concurrency)
    if (Number.isFinite(rawConc) && rawConc >= 1 && rawConc <= 6) {
      runConcurrency.value = rawConc
    }
    const rawWhitelist = String(cfgRes?.sections?.push?.push_cities || '')
      .split(/[,，、;；]/)
      .map(s => s.trim())
      .filter(Boolean)
    if (rawWhitelist.length && !pushCitiesCustomized.value) {
      selectedPushCities.value = rawWhitelist
      pushCitiesCustomized.value = true
      schedulePushCities.value = rawWhitelist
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
    const cities = resolvedScheduleCities()
    const isRun = schedule.value.task_type === 'run'
    const res = await api.saveSchedule({
      mode: schedule.value.mode,
      time: schedule.value.time,
      weekdays: schedule.value.weekdays,
      cities,
      push_cities: isRun && schedulePushMode.value === 'custom' ? schedulePushCities.value : [],
      dry_run: isRun && schedulePushMode.value === 'none',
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

async function addThursdayDigestPreset() {
  scheduleSaving.value = true
  scheduleSaved.value = false
  try {
    const cities = resolvedScheduleCities()
    const res = await api.saveSchedule({
      mode: 'weekly',
      time: '20:00',
      weekdays: [4],
      cities,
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
  if (pushDisabled.value || selectedPushCities.value.length === 0) {
    notifyErr('请先选择至少一个推送城市')
    return
  }
  isBusy.value = true
  try {
    await api.triggerDigest({
      cities: selectedPushCities.value,
      concurrency: runConcurrency.value,
      dry_run: false,
    })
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
    const noPush = pushDisabled.value || selectedPushCities.value.length === 0
    await api.triggerRun({
      cities: selectedRunCities.value,
      concurrency: runConcurrency.value,
      dry_run: noPush,
      push_cities: noPush ? [] : selectedPushCities.value,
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
