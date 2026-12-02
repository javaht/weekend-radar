<template>
  <div class="mx-auto max-w-[880px] space-y-5 px-4 pb-20 pt-5 sm:px-6">
    <!-- 顶部指标卡 -->
    <div class="grid grid-cols-2 gap-3 sm:grid-cols-4">
      <div class="panel p-4">
        <div class="text-[11px] text-muted">活跃活动</div>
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
            基于最近 {{ health?.runs_analyzed || 0 }} 轮采集统计；连续 3 轮 0 产出自动标黄预警
          </p>
        </div>
        <button
          @click="loadAll"
          :disabled="loading"
          class="tactile-button inline-flex items-center gap-1.5 rounded-xl border border-hairline bg-surface-soft px-3 py-1.5 text-[12px] font-medium text-ink hover:border-ink/30 disabled:opacity-50"
        >
          <RefreshCw :class="{ 'animate-spin': loading }" :size="13" />
          <span>刷新</span>
        </button>
      </div>

      <div v-if="loading && !health" class="py-10 text-center text-[12px] text-muted-soft">
        正在加载健康统计...
      </div>
      <div v-else-if="!health || health.sources.length === 0" class="py-10 text-center text-[12px] text-muted-soft">
        暂无运行记录，执行一次正式任务后将在此生成各源健康指标。
      </div>
      <div v-else class="mt-3 max-h-[380px] overflow-auto pr-1">
        <table class="w-full text-left text-[12px]">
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
              <td class="max-w-[260px] truncate py-2.5 pl-3 text-muted">
                <span v-if="s.last_err" class="text-accent">{{ s.last_err }}</span>
                <span v-else-if="s.warn_zero" class="text-accent-amber">已连续 {{ s.zero_streak }} 轮抓到 0 条，建议用 --probe 检查</span>
                <span v-else class="text-muted-soft">{{ s.last_run_date }}</span>
              </td>
            </tr>
          </tbody>
        </table>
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
              <div class="font-medium text-ink">{{ r.run_date }}</div>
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

    <!-- 日报全文预览 -->
    <section v-if="selectedReport" class="panel p-5">
      <div class="flex items-center justify-between border-b border-hairline pb-3">
        <h3 class="text-[14px] font-semibold text-ink">日报正文 · {{ selectedReport.date }}.md</h3>
        <button @click="selectedReport = null" class="text-[12px] text-muted hover:text-ink">关闭</button>
      </div>
      <pre class="mt-3 max-h-[420px] overflow-y-auto whitespace-pre-wrap rounded-xl border border-hairline bg-surface-soft p-4 font-mono text-[12px] leading-relaxed text-ink">{{ selectedReport.content }}</pre>
    </section>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted, onActivated } from 'vue'
import { RefreshCw, Trash2 } from 'lucide-vue-next'
import { api, type SourceHealthResponse } from '../api/client'

const loading = ref(false)
const deleting = ref(false)
const stats = ref<any>(null)
const health = ref<SourceHealthResponse | null>(null)
const runs = ref<any[]>([])
const reports = ref<any[]>([])
const selectedDates = ref<string[]>([])
const selectedReport = ref<{ date: string; content: string } | null>(null)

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

async function loadAll() {
  loading.value = true
  try {
    const [st, hl, rn, rp] = await Promise.all([
      api.getStats(),
      api.getSourceHealth(10),
      api.getRuns(20, 0),
      api.getReports(),
    ])
    stats.value = st
    health.value = hl
    runs.value = rn.items || []
    reports.value = rp.reports || []
    const valid = new Set(reports.value.map(r => r.date))
    selectedDates.value = selectedDates.value.filter(d => valid.has(d))
  } catch (e) {
    console.error('加载运行洞察失败', e)
  } finally {
    loading.value = false
  }
}

async function openReport(date: string) {
  try {
    selectedReport.value = await api.getReportContent(date)
  } catch (e: any) {
    alert(e.message || '读取日报失败')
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
    await loadAll()
  } catch (e: any) {
    alert(e.message || '删除日报失败')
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
    await loadAll()
  } catch (e: any) {
    alert(e.message || '批量删除失败')
  } finally {
    deleting.value = false
  }
}

onMounted(loadAll)
onActivated(loadAll)
</script>
