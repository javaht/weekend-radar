<template>
  <div class="mx-auto max-w-[880px] space-y-5 px-4 pb-20 pt-5 sm:px-6">
    <!-- 视角切换 -->
    <div class="flex flex-wrap items-center justify-between gap-3">
      <div class="inline-flex rounded-xl border border-hairline bg-surface-soft p-1 text-[12px]">
        <button
          @click="scope = 'city'"
          class="rounded-lg px-3 py-1 transition-colors"
          :class="scope === 'city' ? 'bg-ink font-medium text-white' : 'text-muted hover:text-ink'"
        >
          当前城市 ({{ city }})
        </button>
        <button
          @click="scope = 'all'"
          class="rounded-lg px-3 py-1 transition-colors"
          :class="scope === 'all' ? 'bg-ink font-medium text-white' : 'text-muted hover:text-ink'"
        >
          全部城市
        </button>
      </div>
      <button
        @click="loadAll"
        :disabled="loading"
        class="tactile-button inline-flex items-center gap-1.5 rounded-xl border border-hairline bg-white px-3 py-1.5 text-[12px] font-medium text-ink hover:border-ink/30 disabled:opacity-50"
      >
        <RefreshCw :class="{ 'animate-spin': loading }" :size="13" />
        <span>刷新洞察</span>
      </button>
    </div>

    <div v-if="loadError" class="panel flex flex-wrap items-center justify-between gap-3 border-accent/30 bg-accent-soft p-4 text-[12px] text-accent">
      <span>加载运行洞察失败：{{ loadError }}</span>
      <button @click="loadAll" class="rounded-lg bg-white px-3 py-1 font-medium text-ink shadow-sm">重试</button>
    </div>

    <!-- 顶部指标卡 -->
    <div class="grid grid-cols-2 gap-3 sm:grid-cols-4">
      <div class="panel p-4">
        <div class="text-[11px] text-muted">活跃活动{{ scope === 'city' ? ` · ${city}` : '' }}</div>
        <div class="mt-1 text-[22px] font-semibold tracking-tight text-ink">{{ stats?.active_events ?? '—' }}</div>
      </div>
      <div class="panel p-4">
        <div class="text-[11px] text-muted">累计运行</div>
        <div class="mt-1 text-[22px] font-semibold tracking-tight text-ink">{{ stats?.total_runs ?? '—' }}</div>
      </div>
      <div class="panel p-4">
        <div class="text-[11px] text-muted">归档 / 取消</div>
        <div class="mt-1 text-[22px] font-semibold tracking-tight text-ink">
          {{ stats ? `${stats.expired_events} / ${stats.gone_events}` : '—' }}
        </div>
      </div>
      <div class="panel p-4">
        <div class="text-[11px] text-muted">最近运行</div>
        <div class="mt-1 truncate text-[15px] font-semibold tracking-tight text-ink">
          {{ stats?.last_run_date || '暂无' }}
        </div>
      </div>
    </div>

    <!-- 数据源健康看板 -->
    <section class="panel p-5">
      <div class="flex flex-wrap items-center justify-between gap-3 border-b border-hairline pb-3">
        <div>
          <h2 class="text-[16px] font-semibold tracking-tight text-ink">数据源健康看板</h2>
          <p class="mt-0.5 text-[12px] text-muted">
            基于最近 {{ health?.runs_analyzed || 0 }} 轮采集统计（{{ scope === 'city' ? city : '全库' }}）；连续 3 轮 0 产出自动标黄预警
          </p>
        </div>
        <button
          @click="$emit('navigate', 'console')"
          class="tactile-button rounded-xl border border-hairline bg-surface-soft px-3 py-1.5 text-[12px] font-medium text-accent-blue hover:border-accent-blue/40"
        >
          去任务中控做 Probe 探测
        </button>
      </div>

      <div v-if="loading && !health" class="py-10 text-center text-[12px] text-muted-soft">
        正在加载健康统计...
      </div>
      <div v-else-if="!health || health.sources.length === 0" class="py-10 text-center text-[12px] text-muted-soft">
        暂无运行记录，执行一次正式任务后将在此生成各源健康指标。
      </div>
      <div v-else class="mt-3 max-h-[380px] overflow-auto pr-1">
        <table class="w-full min-w-[540px] text-left text-[12px]">
          <thead class="sticky top-0 z-10 bg-white">
            <tr class="border-b border-hairline text-[11px] text-muted">
              <th class="py-2 pr-3 font-medium">数据源</th>
              <th class="py-2 px-3 font-medium">最新状态</th>
              <th class="py-2 px-3 font-medium">最近条数</th>
              <th class="py-2 px-3 font-medium">近 {{ health.runs_analyzed }} 轮成功率</th>
              <th class="py-2 pl-3 font-medium">说明 / 预警</th>
            </tr>
          </thead>
          <tbody class="divide-y divide-hairline">
            <tr v-for="s in health.sources" :key="s.name">
              <td class="py-2.5 pr-3 font-mono font-medium text-ink">{{ s.name }}</td>
              <td class="py-2.5 px-3">
                <span
                  class="inline-flex items-center rounded-md px-1.5 py-0.5 text-[10px] font-medium"
                  :class="!s.last_ok
                    ? 'bg-accent-soft text-accent'
                    : s.warn_zero
                      ? 'bg-accent-amber/15 text-accent-amber'
                      : 'bg-accent-green/10 text-accent-green'"
                >
                  {{ !s.last_ok ? '采集失败' : s.warn_zero ? '连续 0 产出' : '正常' }}
                </span>
              </td>
              <td class="py-2.5 px-3 font-mono text-ink">{{ s.last_count }}</td>
              <td class="py-2.5 px-3 font-mono text-muted">
                {{ Math.round(s.success_rate * 100) }}%（{{ s.ok_runs }}/{{ s.total_runs }}）
              </td>
              <td
                class="max-w-[260px] py-2.5 pl-3 text-muted"
                :class="expandedErr === s.name ? 'whitespace-normal break-all' : 'truncate'"
                :title="s.last_err || undefined"
                @click="expandedErr = expandedErr === s.name ? '' : s.name"
              >
                <span v-if="s.last_err" class="cursor-pointer text-accent">{{ s.last_err }}</span>
                <button
                  v-else-if="s.warn_zero"
                  @click.stop="$emit('navigate', 'console')"
                  class="text-left text-accent-amber hover:underline"
                >
                  连续 {{ s.zero_streak }} 轮抓到 0 条，点此去 Probe 排查
                </button>
                <span v-else class="text-muted-soft">{{ s.last_run_date }}</span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <!-- Agent 评测与观测看板 -->
    <section class="panel space-y-4 p-5">
      <div class="flex flex-wrap items-center justify-between gap-3 border-b border-hairline pb-3">
        <div>
          <div class="flex flex-wrap items-center gap-2">
            <h2 class="text-[16px] font-semibold tracking-tight text-ink">Agent 评测与观测看板</h2>
            <span
              class="inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[10px] font-medium leading-none"
              :class="agentOnline
                ? 'border-accent-green/30 bg-accent-green/10 text-accent-green'
                : 'border-accent-amber/30 bg-accent-amber/10 text-accent-amber'"
            >
              <span
                class="h-1.5 w-1.5 rounded-full"
                :class="agentOnline ? 'bg-accent-green' : 'bg-accent-amber'"
              ></span>
              <span>{{ agentOnline ? (agentHealth?.llm?.model || 'LangGraph ReAct') : 'Agent 未连接' }}</span>
            </span>
          </div>
          <p class="mt-0.5 text-[12px] text-muted">
            实时聚合检索索引/图谱规模、Provider Prompt Cache 命中率、链路追踪（Traces）与定时评测历史
          </p>
        </div>
        <button
          @click="loadAgentObservability"
          :disabled="agentLoading"
          class="tactile-button inline-flex items-center gap-1.5 rounded-xl border border-hairline bg-surface-soft px-3 py-1.5 text-[12px] font-medium text-ink hover:border-ink/30 disabled:opacity-50"
        >
          <RefreshCw :class="{ 'animate-spin': agentLoading }" :size="12" />
          <span>刷新 Agent 状态</span>
        </button>
      </div>

      <!-- 4 个核心指标卡 -->
      <div class="grid grid-cols-2 gap-3 sm:grid-cols-4">
        <div class="rounded-xl border border-hairline bg-surface-soft p-3">
          <div class="text-[11px] text-muted">检索与图谱</div>
          <div class="mt-1 text-[16px] font-semibold tracking-tight text-ink">
            {{ agentHealth?.index_docs ?? '—' }} <span class="text-[11px] font-normal text-muted">文档</span>
          </div>
          <div class="mt-0.5 text-[10px] text-muted-soft">
            {{ agentHealth?.graph_stats ? `${agentHealth.graph_stats.nodes} 节点 / ${agentHealth.graph_stats.edges} 边` : '—' }}
            <span v-if="agentHealth?.skills_count"> · {{ agentHealth.skills_count }} Skills</span>
          </div>
        </div>

        <div class="rounded-xl border border-hairline bg-surface-soft p-3">
          <div class="text-[11px] text-muted">Prompt Cache 命中率</div>
          <div class="mt-1 text-[16px] font-semibold tracking-tight text-ink">
            {{ cacheHitSummary.rateText }}
          </div>
          <div class="mt-0.5 text-[10px] text-muted-soft">
            均耗 {{ cacheHitSummary.avgDurationText }} · 近 {{ agentTraces.length }} 条
          </div>
        </div>

        <div class="rounded-xl border border-hairline bg-surface-soft p-3">
          <div class="text-[11px] text-muted">定时评测 & RAGAS</div>
          <template v-if="latestEvalRun">
            <div class="mt-1 text-[16px] font-semibold tracking-tight text-ink">
              {{ Math.round(latestEvalRun.pass_rate * 100) }}%
              <span class="text-[11px] font-normal text-muted">J {{ latestEvalRun.avg_judge_score.toFixed(2) }}</span>
            </div>
            <div class="mt-0.5 text-[10px] text-muted-soft">
              RAGAS：{{ latestEvalRun.summary?.ragas?.ragas_score != null ? latestEvalRun.summary.ragas.ragas_score.toFixed(3) : '—' }}
            </div>
          </template>
          <template v-else>
            <div class="mt-1 text-[14px] font-semibold tracking-tight text-ink">
              {{ agentEvalRuns?.schedule?.enabled ? '已开启' : '未开启' }}
            </div>
            <div class="mt-0.5 text-[10px] text-muted-soft">
              计划时间 {{ agentEvalRuns?.schedule?.time || '03:30' }} · 暂无历史
            </div>
          </template>
        </div>

        <div class="rounded-xl border border-hairline bg-surface-soft p-3">
          <div class="text-[11px] text-muted">熔断器健康</div>
          <div
            class="mt-1 text-[16px] font-semibold tracking-tight"
            :class="breakerSummary.allClosed ? 'text-accent-green' : 'text-accent-amber'"
          >
            {{ breakerSummary.total > 0 ? `${breakerSummary.closed} / ${breakerSummary.total} 正常` : '—' }}
          </div>
          <div class="mt-0.5 truncate text-[10px] text-muted-soft">
            {{ breakerSummary.label }}
          </div>
        </div>
      </div>

      <!-- 链路追踪与评测历史 -->
      <div class="grid grid-cols-1 gap-4 md:grid-cols-2">
        <!-- 近期 Traces -->
        <div class="flex flex-col rounded-xl border border-hairline bg-white p-3.5">
          <div class="flex items-center justify-between border-b border-hairline pb-2">
            <h3 class="text-[13px] font-semibold text-ink">近期 Agent 链路追踪（Traces）</h3>
            <span class="text-[10px] text-muted-soft">{{ agentTraces.length }} 条</span>
          </div>
          <div v-if="agentTraces.length === 0" class="py-8 text-center text-[11px] text-muted-soft">
            {{ agentOnline ? '暂无调用记录' : 'Agent 服务未连接' }}
          </div>
          <ul v-else class="mt-2 max-h-[340px] divide-y divide-hairline overflow-y-auto pr-1 text-[11px]">
            <li v-for="t in agentTraces" :key="t.trace_id" class="py-2">
              <button
                type="button"
                @click="toggleTraceDetail(t.trace_id)"
                class="w-full text-left"
              >
                <div class="flex items-center justify-between gap-2">
                  <span class="truncate font-medium text-ink">{{ t.user_input || t.trace_id }}</span>
                  <span
                    class="flex-shrink-0 rounded px-1.5 py-0.5 text-[10px]"
                    :class="t.status === 'completed'
                      ? 'bg-accent-green/10 text-accent-green'
                      : t.status === 'interrupted'
                        ? 'bg-accent-amber/10 text-accent-amber'
                        : 'bg-accent-soft text-accent'"
                  >
                    {{ t.status }}
                  </span>
                </div>
                <div class="mt-1 flex flex-wrap items-center gap-x-2 gap-y-0.5 font-mono text-[10px] text-muted-soft">
                  <span>{{ formatTraceTime(t.created_at) }}</span>
                  <span>{{ (t.duration_ms / 1000).toFixed(1) }}s</span>
                  <span>{{ t.total_tokens }} tok</span>
                  <span v-if="t.prompt_tokens" class="text-accent-blue">
                    缓存 {{ Math.round(((t.cached_tokens || 0) / t.prompt_tokens) * 100) }}%
                  </span>
                  <span>{{ t.span_count }} spans</span>
                </div>
              </button>

              <!-- 展开 Span 明细 -->
              <div
                v-if="expandedTraceId === t.trace_id"
                class="mt-2 space-y-1 rounded-lg border border-hairline bg-surface-soft p-2"
              >
                <div v-if="loadingTraceDetail" class="text-[10px] text-muted-soft">加载 Span 明细...</div>
                <template v-else-if="expandedTraceDetail?.spans?.length">
                  <div
                    v-for="(sp, si) in expandedTraceDetail.spans"
                    :key="`${t.trace_id}-sp-${si}`"
                    class="flex items-center justify-between gap-2 text-[10px]"
                  >
                    <span class="truncate font-mono text-ink-soft">{{ sp.name }}</span>
                    <span class="flex-shrink-0 font-mono" :class="sp.status === 'ok' ? 'text-accent-green' : 'text-accent'">
                      {{ sp.status }} · {{ sp.duration_ms ?? 0 }}ms
                    </span>
                  </div>
                </template>
                <div v-else class="text-[10px] text-muted-soft">暂无 Span 明细</div>
              </div>
            </li>
          </ul>
        </div>

        <!-- 定时评测与 RAGAS 历史 -->
        <div class="flex flex-col rounded-xl border border-hairline bg-white p-3.5">
          <div class="flex items-center justify-between border-b border-hairline pb-2">
            <h3 class="text-[13px] font-semibold text-ink">定时评测与 RAGAS 历史</h3>
            <span class="text-[10px] text-muted-soft">{{ agentEvalRuns?.items?.length || 0 }} 条</span>
          </div>
          <div
            v-if="!agentEvalRuns || agentEvalRuns.items.length === 0"
            class="flex flex-1 flex-col items-center justify-center py-8 text-center text-[11px] text-muted-soft"
          >
            <p>暂无定时评测记录</p>
            <p class="mt-1 text-[10px]">
              可在 config.ini 的 [llm] 段开启 eval_schedule_enabled = true（默认 {{ agentEvalRuns?.schedule?.time || '03:30' }}）
            </p>
          </div>
          <ul v-else class="mt-2 max-h-[340px] divide-y divide-hairline overflow-y-auto pr-1 text-[11px]">
            <li v-for="run in agentEvalRuns.items" :key="run.run_id" class="py-2.5">
              <div class="flex items-center justify-between gap-2">
                <span class="font-mono font-medium text-ink">{{ run.run_id }}</span>
                <span
                  v-if="run.alert"
                  class="rounded bg-accent-soft px-1.5 py-0.5 text-[10px] font-medium text-accent"
                >
                  分数下降预警
                </span>
                <span
                  v-else
                  class="rounded bg-accent-green/10 px-1.5 py-0.5 text-[10px] font-medium text-accent-green"
                >
                  正常
                </span>
              </div>
              <div class="mt-1 flex flex-wrap items-center gap-x-2.5 gap-y-0.5 font-mono text-[10px] text-muted">
                <span>通过率 {{ Math.round(run.pass_rate * 100) }}%（{{ run.passed }}/{{ run.total }}）</span>
                <span>Judge {{ run.avg_judge_score.toFixed(2) }}</span>
                <span v-if="run.summary?.ragas?.ragas_score != null" class="text-accent-blue">
                  RAGAS {{ run.summary.ragas.ragas_score.toFixed(3) }}
                </span>
              </div>
            </li>
          </ul>
        </div>
      </div>
    </section>

    <!-- 历史运行与往期日报（定高可滚动） -->
    <div class="grid grid-cols-1 gap-5 md:grid-cols-2">
      <!-- 历史运行批次 -->
      <section class="panel flex flex-col p-5">
        <div class="flex items-center justify-between border-b border-hairline pb-3">
          <h2 class="text-[15px] font-semibold tracking-tight text-ink">近期运行批次</h2>
          <span class="text-[11px] text-muted-soft">{{ runs.length }} 条</span>
        </div>
        <div v-if="runs.length === 0" class="py-8 text-center text-[12px] text-muted-soft">暂无批次记录</div>
        <ul v-else class="mt-2 max-h-[340px] divide-y divide-hairline overflow-y-auto pr-1 text-[12px]">
          <li v-for="r in runs" :key="r.id" class="flex items-center justify-between gap-2 py-2.5">
            <div>
              <div class="flex items-center gap-1.5 font-medium text-ink">
                <span>{{ r.run_date }}</span>
                <span v-if="r.city" class="rounded bg-surface-soft px-1.5 py-0.5 text-[10px] text-muted">{{ r.city }}</span>
              </div>
              <div class="mt-0.5 text-[11px] text-muted">
                入库 {{ r.total }} · 新增 {{ r.added }} · 变更 {{ r.changed }} · 取消 {{ r.gone }}
              </div>
            </div>
            <div class="text-right font-mono text-[11px]">
              <span class="text-accent-green">✅{{ r.sources_ok }}</span>
              <span v-if="r.sources_fail > 0" class="ml-1.5 text-accent">❌{{ r.sources_fail }}</span>
            </div>
          </li>
        </ul>
      </section>

      <!-- 往期日报列表（定高滚动 + 选择删除） -->
      <section class="panel flex flex-col p-5">
        <div class="flex flex-wrap items-center justify-between gap-2 border-b border-hairline pb-3">
          <div class="flex items-center gap-2">
            <h2 class="text-[15px] font-semibold tracking-tight text-ink">往期 Markdown 日报</h2>
            <span class="text-[11px] text-muted-soft">{{ reports.length }} 份</span>
          </div>

          <div v-if="reports.length > 0" class="flex items-center gap-2">
            <label class="inline-flex cursor-pointer items-center gap-1 text-[11px] text-muted hover:text-ink">
              <input
                type="checkbox"
                :checked="allSelected"
                @change="toggleSelectAll"
                class="h-3.5 w-3.5 rounded border-hairline accent-ink"
              />
              <span>全选</span>
            </label>
            <button
              v-if="selectedDates.length > 0"
              @click="handleBatchDelete"
              :disabled="deleting"
              class="tactile-button inline-flex items-center gap-1 rounded-lg border border-accent/30 bg-accent-soft px-2 py-1 text-[11px] font-medium text-accent transition-colors hover:bg-accent hover:text-white disabled:opacity-50"
            >
              <Trash2 :size="11" />
              <span>删除已选 ({{ selectedDates.length }})</span>
            </button>
          </div>
        </div>

        <div v-if="reports.length === 0" class="py-8 text-center text-[12px] text-muted-soft">暂无日报文件</div>
        <ul v-else class="mt-2 max-h-[340px] divide-y divide-hairline overflow-y-auto pr-1 text-[12px]">
          <li v-for="rep in reports" :key="rep.filename" class="flex items-center justify-between gap-2 py-2.5">
            <div class="flex min-w-0 items-center gap-2">
              <input
                type="checkbox"
                :value="rep.date"
                v-model="selectedDates"
                class="h-3.5 w-3.5 flex-shrink-0 cursor-pointer rounded border-hairline accent-ink"
              />
              <button
                @click="openReport(rep.date)"
                class="truncate text-left font-mono text-[12px] font-medium transition-colors hover:underline"
                :class="selectedReport?.date === rep.date ? 'text-accent-blue' : 'text-ink'"
              >
                {{ rep.filename }}
              </button>
            </div>
            <div class="flex flex-shrink-0 items-center gap-2.5">
              <span class="font-mono text-[11px] text-muted-soft">
                {{ (rep.size / 1024).toFixed(1) }} KB
              </span>
              <button
                @click="handleDeleteOne(rep.date)"
                :disabled="deleting"
                title="删除这份日报"
                class="rounded p-1 text-muted-soft transition-colors hover:bg-accent-soft hover:text-accent disabled:opacity-40"
              >
                <Trash2 :size="13" />
              </button>
            </div>
          </li>
        </ul>
      </section>
    </div>

    <!-- 日报全文预览（轻量渲染 + 源码切换） -->
    <section v-if="selectedReport" class="panel p-5">
      <div class="flex flex-wrap items-center justify-between gap-2 border-b border-hairline pb-3">
        <h3 class="text-[14px] font-semibold text-ink">日报正文 · {{ selectedReport.date }}.md</h3>
        <div class="flex items-center gap-3 text-[12px]">
          <button @click="reportRawMode = !reportRawMode" class="text-muted hover:text-ink">
            {{ reportRawMode ? '切换阅读视图' : '查看 Markdown 源码' }}
          </button>
          <button @click="copyReport" class="text-accent-blue hover:underline">复制全文</button>
          <button @click="selectedReport = null" class="text-muted hover:text-ink">关闭</button>
        </div>
      </div>
      <pre
        v-if="reportRawMode"
        class="mt-3 max-h-[460px] overflow-y-auto whitespace-pre-wrap rounded-xl border border-hairline bg-surface-soft p-4 font-mono text-[12px] leading-relaxed text-ink"
      >{{ selectedReport.content }}</pre>
      <div
        v-else
        class="mt-3 max-h-[520px] space-y-2 overflow-y-auto rounded-xl border border-hairline bg-surface-soft p-4 text-[13px] leading-relaxed text-ink"
        v-html="renderedReportHtml"
      ></div>
    </section>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, watch, onMounted, onActivated } from 'vue'
import { RefreshCw, Trash2 } from 'lucide-vue-next'
import { api, copyTextSafe, type SourceHealthResponse } from '../api/client'
import {
  fetchAgentEvalRuns,
  fetchAgentTraceDetail,
  fetchAgentTraces,
  getAgentHealth,
  type AgentEvalRunsResponse,
  type AgentHealthResponse,
  type AgentTraceDetail,
  type AgentTraceSummary,
} from '../api/agent'

const props = defineProps<{
  city: string
  taskStatus?: any
  dataVersion?: number
}>()

const emit = defineEmits<{
  (e: 'navigate', tab: string): void
  (e: 'toast', msg: string, kind?: 'info' | 'ok' | 'error'): void
}>()

const scope = ref<'city' | 'all'>('city')
const loading = ref(false)
const loadError = ref('')
const deleting = ref(false)
const stats = ref<any>(null)
const health = ref<SourceHealthResponse | null>(null)
const runs = ref<any[]>([])
const reports = ref<any[]>([])
const selectedDates = ref<string[]>([])
const selectedReport = ref<{ date: string; content: string } | null>(null)
const reportRawMode = ref(false)
const expandedErr = ref('')

// Agent 评测与观测状态
const agentHealth = ref<AgentHealthResponse | null>(null)
const agentTraces = ref<AgentTraceSummary[]>([])
const agentEvalRuns = ref<AgentEvalRunsResponse | null>(null)
const agentLoading = ref(false)
const agentOnline = computed(() => Boolean(agentHealth.value?.ok))
const expandedTraceId = ref('')
const expandedTraceDetail = ref<AgentTraceDetail | null>(null)
const loadingTraceDetail = ref(false)

const latestEvalRun = computed(() => agentEvalRuns.value?.items?.[0] || null)

const cacheHitSummary = computed(() => {
  const traces = agentTraces.value
  let promptSum = 0
  let cachedSum = 0
  let durSum = 0
  for (const t of traces) {
    promptSum += Number(t.prompt_tokens || 0)
    cachedSum += Number(t.cached_tokens || 0)
    durSum += Number(t.duration_ms || 0)
  }
  const rateText = promptSum > 0 ? `${((cachedSum / promptSum) * 100).toFixed(1)}%` : '—'
  const avgDurationText = traces.length > 0 ? `${(durSum / traces.length / 1000).toFixed(1)}s` : '—'
  return { rateText, avgDurationText }
})

const breakerSummary = computed(() => {
  const breakers = Object.values(agentHealth.value?.resilience?.circuit_breakers || {})
  if (!breakers.length) return { total: 0, closed: 0, allClosed: true, label: '暂无数据' }
  const closed = breakers.filter((b) => b.state === 'closed').length
  const openNames = breakers.filter((b) => b.state !== 'closed').map((b) => b.name)
  return {
    total: breakers.length,
    closed,
    allClosed: closed === breakers.length,
    label: openNames.length ? `异常：${openNames.join(', ')}` : '全部链路闭合健康',
  }
})

function formatTraceTime(ts: number): string {
  if (!ts) return '—'
  const d = new Date(ts * 1000)
  const mm = String(d.getMonth() + 1).padStart(2, '0')
  const dd = String(d.getDate()).padStart(2, '0')
  const hh = String(d.getHours()).padStart(2, '0')
  const mi = String(d.getMinutes()).padStart(2, '0')
  return `${mm}-${dd} ${hh}:${mi}`
}

async function loadAgentObservability() {
  agentLoading.value = true
  try {
    const [hRes, tRes, eRes] = await Promise.allSettled([
      getAgentHealth(),
      fetchAgentTraces(15),
      fetchAgentEvalRuns(15),
    ])
    agentHealth.value = hRes.status === 'fulfilled' ? hRes.value : null
    agentTraces.value = tRes.status === 'fulfilled' ? tRes.value : []
    agentEvalRuns.value = eRes.status === 'fulfilled' ? eRes.value : null
  } finally {
    agentLoading.value = false
  }
}

async function toggleTraceDetail(traceId: string) {
  if (expandedTraceId.value === traceId) {
    expandedTraceId.value = ''
    expandedTraceDetail.value = null
    return
  }
  expandedTraceId.value = traceId
  expandedTraceDetail.value = null
  loadingTraceDetail.value = true
  try {
    expandedTraceDetail.value = await fetchAgentTraceDetail(traceId)
  } finally {
    loadingTraceDetail.value = false
  }
}

const allSelected = computed(() =>
  reports.value.length > 0 && selectedDates.value.length === reports.value.length
)

function toggleSelectAll() {
  if (allSelected.value) {
    selectedDates.value = []
  } else {
    selectedDates.value = reports.value.map(r => r.date)
  }
}

function escHtml(s: string) {
  return s
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
}

function inlineMd(raw: string) {
  let s = escHtml(raw)
  s = s.replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer" class="text-accent-blue underline-offset-2 hover:underline">$1</a>')
  s = s.replace(/\*\*([^*]+)\*\*/g, '<strong class="font-semibold text-ink">$1</strong>')
  return s
}

const renderedReportHtml = computed(() => {
  const md = selectedReport.value?.content || ''
  const lines = md.split(/\r?\n/)
  const html: string[] = []
  let inTable = false
  let inList = false

  const closeTable = () => {
    if (inTable) {
      html.push('</tbody></table></div>')
      inTable = false
    }
  }
  const closeList = () => {
    if (inList) {
      html.push('</ul>')
      inList = false
    }
  }

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i].trim()
    if (!line) {
      closeTable()
      closeList()
      continue
    }
    if (line.startsWith('|') && line.endsWith('|')) {
      closeList()
      const cells = line.slice(1, -1).split('|').map(c => c.trim())
      if (cells.every(c => /^:?-{2,}:?$/.test(c))) continue
      if (!inTable) {
        inTable = true
        html.push('<div class="overflow-x-auto rounded-lg border border-hairline bg-white my-2"><table class="w-full text-left text-[12px]"><thead><tr class="border-b border-hairline bg-surface-soft">')
        cells.forEach(c => html.push(`<th class="px-2.5 py-1.5 font-medium text-muted">${inlineMd(c)}</th>`))
        html.push('</tr></thead><tbody class="divide-y divide-hairline">')
      } else {
        html.push('<tr>')
        cells.forEach(c => html.push(`<td class="px-2.5 py-1.5 text-ink">${inlineMd(c)}</td>`))
        html.push('</tr>')
      }
      continue
    }
    closeTable()

    if (line.startsWith('### ')) {
      closeList()
      html.push(`<h4 class="mt-3 text-[13px] font-semibold text-ink">${inlineMd(line.slice(4))}</h4>`)
    } else if (line.startsWith('## ')) {
      closeList()
      html.push(`<h3 class="mt-4 border-b border-hairline pb-1 text-[14px] font-semibold text-ink">${inlineMd(line.slice(3))}</h3>`)
    } else if (line.startsWith('# ')) {
      closeList()
      html.push(`<h2 class="text-[16px] font-bold text-ink">${inlineMd(line.slice(2))}</h2>`)
    } else if (line.startsWith('> ')) {
      closeList()
      html.push(`<blockquote class="border-l-2 border-hairline pl-3 text-[12px] text-muted">${inlineMd(line.slice(2))}</blockquote>`)
    } else if (line.startsWith('- ')) {
      if (!inList) {
        inList = true
        html.push('<ul class="list-disc space-y-1 pl-5 text-[12px]">')
      }
      html.push(`<li>${inlineMd(line.slice(2))}</li>`)
    } else {
      closeList()
      html.push(`<p class="text-[12px] text-muted">${inlineMd(line)}</p>`)
    }
  }
  closeTable()
  closeList()
  return html.join('\n')
})

async function copyReport() {
  if (!selectedReport.value?.content) return
  if (await copyTextSafe(selectedReport.value.content)) {
    emit('toast', '日报正文已复制', 'ok')
  }
}

async function loadAll() {
  loading.value = true
  loadError.value = ''
  loadAgentObservability()
  const c = scope.value === 'city' ? props.city : undefined
  try {
    const [st, hl, rn, rp] = await Promise.all([
      api.getStats(c),
      api.getSourceHealth(10, c),
      api.getRuns(20, 0, c),
      api.getReports(),
    ])
    stats.value = st
    health.value = hl
    runs.value = rn.items || []
    reports.value = rp.reports || []
    const valid = new Set(reports.value.map(r => r.date))
    selectedDates.value = selectedDates.value.filter(d => valid.has(d))
  } catch (e: any) {
    loadError.value = e.message || '加载失败'
  } finally {
    loading.value = false
  }
}

watch([scope, () => props.city, () => props.dataVersion], () => {
  loadAll()
})

async function openReport(date: string) {
  try {
    selectedReport.value = await api.getReportContent(date)
  } catch (e: any) {
    emit('toast', e.message || '读取日报失败', 'error')
  }
}

async function handleDeleteOne(date: string) {
  if (!window.confirm(`确认删除往期日报「${date}.md」？删除后不可恢复。`)) return
  deleting.value = true
  try {
    await api.deleteReport(date)
    if (selectedReport.value?.date === date) {
      selectedReport.value = null
    }
    selectedDates.value = selectedDates.value.filter(d => d !== date)
    emit('toast', '日报已删除', 'ok')
    await loadAll()
  } catch (e: any) {
    emit('toast', e.message || '删除日报失败', 'error')
  } finally {
    deleting.value = false
  }
}

async function handleBatchDelete() {
  const targets = [...selectedDates.value]
  if (!targets.length) return
  if (!window.confirm(`确认批量删除选中的 ${targets.length} 份往期日报？删除后不可恢复。`)) return
  deleting.value = true
  try {
    await api.batchDeleteReports(targets)
    if (selectedReport.value && targets.includes(selectedReport.value.date)) {
      selectedReport.value = null
    }
    selectedDates.value = []
    emit('toast', `已批量删除 ${targets.length} 份日报`, 'ok')
    await loadAll()
  } catch (e: any) {
    emit('toast', e.message || '批量删除失败', 'error')
  } finally {
    deleting.value = false
  }
}

onMounted(loadAll)
onActivated(loadAll)
</script>
