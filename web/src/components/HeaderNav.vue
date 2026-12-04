<template>
  <header class="sticky top-0 z-50 w-full border-b border-hairline bg-white/95 backdrop-blur-sm">
    <div class="mx-auto flex h-16 max-w-[880px] items-center justify-between gap-2 px-4 sm:gap-4 sm:px-6">
      <!-- 品牌标识：圆形 logo + 文字标 -->
      <div class="flex flex-shrink-0 items-center gap-2.5">
        <div class="flex h-9 w-9 items-center justify-center rounded-full bg-ink">
          <Radar class="text-white" :size="18" />
        </div>
        <span class="hidden text-[15px] font-semibold tracking-tight text-ink sm:inline">Weekend Radar</span>
      </div>

      <!-- 标签栏：非管理员仅显示「活动情报」，管理员解锁后展示全部后台入口 -->
      <nav class="-mx-1 flex min-w-0 flex-1 items-center gap-1.5 overflow-x-auto px-1 sm:flex-none sm:gap-2">
        <button
          v-for="tab in visibleTabs"
          :key="tab.id"
          @click="$emit('update:activeTab', tab.id)"
          class="tactile-button relative inline-flex flex-shrink-0 items-center gap-1.5 whitespace-nowrap rounded-xl px-2.5 py-2 text-[12px] font-medium transition-colors sm:px-3.5 sm:text-[13px]"
          :class="activeTab === tab.id
            ? 'bg-ink text-white'
            : 'border border-hairline bg-white text-muted hover:border-ink/25 hover:text-ink'"
        >
          <component :is="tab.icon" :size="14" class="hidden sm:block" />
          <span>{{ tab.label }}</span>
          <span
            v-if="tab.id === 'console' && taskStatus.running"
            class="inline-flex h-1.5 w-1.5 rounded-full sm:hidden"
            :class="taskStatus.stopping ? 'bg-accent-amber' : 'bg-accent-green'"
          ></span>
        </button>
      </nav>

      <!-- 右侧：城市选择胶囊 + 管理员状态点 + 账号入口 -->
      <div class="flex flex-shrink-0 items-center gap-1.5 sm:gap-2">
        <div class="relative">
          <MapPin class="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-muted" :size="13" />
          <select
            :value="currentCity"
            @change="$emit('update:currentCity', ($event.target as HTMLSelectElement).value)"
            aria-label="选择城市"
            class="tactile-button cursor-pointer appearance-none rounded-xl border border-hairline bg-white py-1.5 pl-7 pr-6 text-[12px] font-medium text-ink outline-none transition-colors hover:border-ink/25 focus:border-ink/30 sm:pr-7"
          >
            <optgroup v-if="collectedCities.length" label="已有活动数据">
              <option v-for="c in collectedCities" :key="c.name" :value="c.name">
                {{ c.name }} ({{ c.count }})
              </option>
            </optgroup>
            <optgroup v-if="uncollectedCities.length" :label="collectedCities.length ? '其他预设城市（待采集）' : '预设城市'">
              <option v-for="c in uncollectedCities" :key="c.name" :value="c.name">
                {{ c.name }}
              </option>
            </optgroup>
          </select>
          <ChevronDown class="pointer-events-none absolute right-2 top-1/2 hidden -translate-y-1/2 text-muted sm:block" :size="12" />
        </div>

        <button
          v-if="isAdmin"
          @click="$emit('update:activeTab', 'console')"
          :title="taskStatus.running ? '点击查看运行日志' : '前往任务中控'"
          class="hidden items-center gap-1.5 rounded-xl border border-hairline bg-white px-2.5 py-1.5 transition-colors hover:border-ink/25 sm:flex"
        >
          <span class="relative flex h-1.5 w-1.5">
            <span v-if="taskStatus.running" class="absolute inline-flex h-full w-full animate-ping rounded-full opacity-60" :class="taskStatus.stopping ? 'bg-accent-amber' : 'bg-accent-green'"></span>
            <span class="relative inline-flex h-1.5 w-1.5 rounded-full" :class="taskStatus.running ? (taskStatus.stopping ? 'bg-accent-amber' : 'bg-accent-green') : 'bg-hairline'"></span>
          </span>
          <span class="whitespace-nowrap text-[11px] font-medium" :class="taskStatus.running ? (taskStatus.stopping ? 'text-accent-amber' : 'text-accent-green') : 'text-muted'">
            {{ taskStatus.running ? (taskStatus.stopping ? '停止中' : `${(taskStatus.task_type || '任务').toUpperCase()} 中`) : '就绪' }}
          </span>
        </button>

        <div v-if="authStatus?.authenticated && authStatus.user" class="flex items-center gap-1">
          <span
            class="hidden max-w-[130px] items-center gap-1 truncate rounded-xl border border-hairline bg-surface-soft px-2.5 py-1.5 text-[11px] text-ink sm:inline-flex"
            :title="authStatus.user.email"
          >
            <span class="truncate">{{ emailPrefix }}</span>
            <span v-if="isAdmin" class="rounded bg-ink px-1 py-0.2 text-[9px] font-medium text-white">管理</span>
          </span>
          <button
            @click="$emit('logout')"
            title="退出登录"
            class="tactile-button inline-flex items-center gap-1 rounded-xl border border-hairline bg-white px-2.5 py-1.5 text-[11px] font-medium text-muted transition-colors hover:border-ink/25 hover:text-ink"
          >
            <LogOut :size="12" />
            <span>退出</span>
          </button>
        </div>

        <button
          v-else
          @click="$emit('open-auth')"
          class="tactile-button inline-flex items-center gap-1 rounded-xl border border-hairline bg-white px-2.5 py-1.5 text-[11px] font-medium text-ink transition-colors hover:border-ink/25"
        >
          <User :size="12" />
          <span>登录</span>
        </button>
      </div>
    </div>
  </header>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { Radar, Terminal, SlidersHorizontal, Activity, MapPin, ChevronDown, User, LogOut } from 'lucide-vue-next'
import type { AuthStatusResponse } from '../api/client'

const props = defineProps<{
  activeTab: string
  currentCity: string
  cities: string[]
  cityCounts: Record<string, number>
  authStatus?: AuthStatusResponse | null
  taskStatus: {
    running: boolean
    task_type: string | null
    city: string | null
    started_at: string | null
    stopping?: boolean
  }
}>()

defineEmits<{
  (e: 'update:activeTab', tab: string): void
  (e: 'update:currentCity', city: string): void
  (e: 'open-auth'): void
  (e: 'logout'): void
}>()

const isAdmin = computed(() => Boolean(props.authStatus?.is_admin))
const emailPrefix = computed(() => {
  const e = props.authStatus?.user?.email || ''
  return e.split('@')[0] || e
})

const collectedCities = computed(() =>
  props.cities
    .map(name => ({ name, count: props.cityCounts[name] || 0 }))
    .filter(x => x.count > 0)
)

const uncollectedCities = computed(() =>
  props.cities
    .map(name => ({ name, count: props.cityCounts[name] || 0 }))
    .filter(x => x.count <= 0)
)

const allTabs = [
  { id: 'intel', label: '活动情报', icon: Radar },
  { id: 'insights', label: '运行洞察', icon: Activity },
  { id: 'console', label: '任务中控', icon: Terminal },
  { id: 'settings', label: '配置渠道', icon: SlidersHorizontal },
]

const visibleTabs = computed(() => (isAdmin.value ? allTabs : allTabs.slice(0, 1)))
</script>
