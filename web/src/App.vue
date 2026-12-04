<template>
  <div class="flex min-h-screen flex-col bg-white font-sans text-ink">
    <!-- 顶部导航 -->
    <HeaderNav
      v-model:activeTab="activeTab"
      v-model:currentCity="currentCity"
      :cities="cityList"
      :cityCounts="cityCounts"
      :authStatus="authStatus"
      :taskStatus="taskStatus"
      @open-auth="openAuthModal('')"
      @logout="handleLogout"
    />

    <ToastBar :visible="toastVisible" :message="toastMsg" :kind="toastKind" />

    <!-- 主体内容 -->
    <main class="flex-1 pb-16">
      <div v-if="isAdminRoute && !authLoaded" class="mx-auto max-w-[460px] px-4 py-16 text-center text-[13px] text-muted">
        正在验证登录状态…
      </div>
      <AdminGateView
        v-else-if="isAdminRoute && !isAdmin"
        :authStatus="authStatus"
        :reason="authReason"
        @authenticated="onAuthAuthenticated"
        @logout="handleLogout"
        @back-home="goHome"
      />
      <KeepAlive v-else :key="isAdmin ? 'admin' : 'guest'">
        <component
          :is="currentViewComponent"
          :city="currentCity"
          :taskStatus="taskStatus"
          :dataVersion="dataVersion"
          :isAdmin="isAdmin"
          @task-finished="fetchStatus"
          @navigate="activeTab = $event"
          @city-changed="onCityChangedFromSettings"
          @toast="showToast"
          @data-mutated="onDataMutated"
        />
      </KeepAlive>
    </main>

    <AccountAuthModal
      :open="authModalOpen"
      :reason="authReason"
      :status="authStatus"
      @close="authModalOpen = false"
      @authenticated="onAuthAuthenticated"
    />

    <!-- 底部版权与架构声明 -->
    <footer class="border-t border-hairline py-6 text-center text-[11px] text-muted">
      <div class="mx-auto flex max-w-[880px] flex-col items-center justify-between gap-2 px-4 sm:flex-row sm:px-6">
        <div class="flex items-center gap-2">
          <span>Weekend Radar 周末活动雷达</span>
          <span>·</span>
          <span>Vue 3 + Rust 全栈架构</span>
        </div>
        <div class="flex items-center gap-3 font-mono text-[11px] text-muted-soft">
          <span>零重型爬虫框架</span>
          <span>·</span>
          <span>13 城预设联动</span>
          <span>·</span>
          <span>SQLite 状态差分</span>
        </div>
      </div>
    </footer>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, watch, onMounted, onUnmounted } from 'vue'
import HeaderNav from './components/HeaderNav.vue'
import AccountAuthModal from './components/AccountAuthModal.vue'
import ToastBar from './components/ToastBar.vue'
import IntelView from './views/IntelView.vue'
import InsightsView from './views/InsightsView.vue'
import ConsoleView from './views/ConsoleView.vue'
import SettingsView from './views/SettingsView.vue'
import AdminGateView from './views/AdminGateView.vue'
import { api, type TaskStatus, type AuthStatusResponse, type AuthSessionResponse } from './api/client'

const ADMIN_TABS = new Set(['insights', 'console', 'settings'])
const VALID_TABS = new Set(['intel', 'insights', 'console', 'settings', 'admin'])

function isAdminPathname(): boolean {
  return window.location.pathname.replace(/\/+$/, '') === '/admin'
}

function parseHash(): { tab?: string; city?: string } {
  const raw = (window.location.hash || '').replace(/^#/, '')
  if (!raw) {
    return isAdminPathname() ? { tab: 'admin' } : {}
  }
  const [pathPart, queryPart] = raw.split('?')
  const cleanTab = pathPart.replace(/^\/+/, '')
  const tab = VALID_TABS.has(cleanTab) ? cleanTab : isAdminPathname() ? 'admin' : undefined
  const sp = new URLSearchParams(queryPart || '')
  const city = sp.get('city') || undefined
  return { tab, city }
}

const initParsed = parseHash()
const activeTab = ref(initParsed.tab || 'intel')
const currentCity = ref(initParsed.city || '北京')
const cityList = ref<string[]>([
  '北京', '上海', '广州', '深圳', '杭州', '成都', '武汉', '南京', '西安', '重庆', '苏州', '天津', '长沙'
])
const cityCounts = ref<Record<string, number>>({})
const dataVersion = ref(0)

const authStatus = ref<AuthStatusResponse | null>(null)
const authLoaded = ref(false)
const authModalOpen = ref(false)
const authReason = ref('')
const pendingAdminTab = ref<string | null>(
  initParsed.tab && ADMIN_TABS.has(initParsed.tab) ? initParsed.tab : null
)

const isAdmin = computed(() => Boolean(authStatus.value?.is_admin))
const isAdminRoute = computed(() => activeTab.value === 'admin' || ADMIN_TABS.has(activeTab.value))

const toastVisible = ref(false)
const toastMsg = ref('')
const toastKind = ref<'info' | 'ok' | 'error'>('info')
let toastTimer: number | null = null

function showToast(msg: string, kind: 'info' | 'ok' | 'error' = 'info') {
  toastMsg.value = msg
  toastKind.value = kind
  toastVisible.value = true
  if (toastTimer) clearTimeout(toastTimer)
  toastTimer = window.setTimeout(() => { toastVisible.value = false }, 2600)
}

const taskStatus = ref<TaskStatus>({
  running: false,
  task_type: null,
  city: null,
  started_at: null,
  stopping: false,
})

const currentViewComponent = computed(() => {
  if (isAdmin.value) {
    if (activeTab.value === 'insights') return InsightsView
    if (activeTab.value === 'console' || activeTab.value === 'admin') return ConsoleView
    if (activeTab.value === 'settings') return SettingsView
  }
  return IntelView
})

function syncHash() {
  const target = `#${activeTab.value}?city=${encodeURIComponent(currentCity.value)}`
  if (window.location.hash !== target) {
    window.history.replaceState(null, '', target)
  }
}

watch([activeTab, currentCity], () => {
  if (ADMIN_TABS.has(activeTab.value) && !isAdmin.value) {
    pendingAdminTab.value = activeTab.value
  }
  syncHash()
})

function onHashChange() {
  const parsed = parseHash()
  if (parsed.tab) {
    if (ADMIN_TABS.has(parsed.tab) && !isAdmin.value) {
      pendingAdminTab.value = parsed.tab
    }
    activeTab.value = parsed.tab
  }
  if (parsed.city) currentCity.value = parsed.city
}

function defaultTaskStatus(): TaskStatus {
  return {
    running: false,
    task_type: null,
    city: null,
    started_at: null,
    stopping: false,
  }
}

let timer: number | null = null

function startStatusPolling() {
  if (timer) return
  fetchStatus()
  timer = window.setInterval(fetchStatus, 10000)
}

function stopStatusPolling() {
  if (timer) {
    clearInterval(timer)
    timer = null
  }
  wasRunning = false
  taskStatus.value = defaultTaskStatus()
}

async function fetchAuth() {
  try {
    authStatus.value = await api.getAuthStatus()
    if (authStatus.value.is_admin) {
      if (activeTab.value === 'admin') {
        activeTab.value = pendingAdminTab.value || 'console'
        pendingAdminTab.value = null
      }
      if (isAdminPathname()) {
        window.history.replaceState(null, '', `/#${activeTab.value}?city=${encodeURIComponent(currentCity.value)}`)
      }
      startStatusPolling()
    } else {
      stopStatusPolling()
    }
  } catch {} finally {
    authLoaded.value = true
  }
}

function openAuthModal(reason: string) {
  authReason.value = reason
  fetchAuth()
  authModalOpen.value = true
}

function onAuthRequired(e: Event) {
  const detail = (e as CustomEvent).detail || {}
  authReason.value = detail.message || '请登录管理员账号后继续'
  if (isAdminRoute.value) {
    fetchAuth()
  } else {
    openAuthModal(authReason.value)
  }
}

async function onAuthAuthenticated(payload?: AuthSessionResponse) {
  authReason.value = ''
  await fetchAuth()
  if (payload?.is_admin || authStatus.value?.is_admin) {
    if (activeTab.value === 'admin' || pendingAdminTab.value) {
      activeTab.value = pendingAdminTab.value || 'console'
      pendingAdminTab.value = null
    }
    if (isAdminPathname()) {
      window.history.replaceState(null, '', `/#${activeTab.value}?city=${encodeURIComponent(currentCity.value)}`)
    }
    showToast('管理员登录成功，后台已解锁', 'ok')
  } else {
    showToast('已登录', 'ok')
  }
}

async function handleLogout() {
  try {
    await api.logout()
  } catch {}
  pendingAdminTab.value = null
  authReason.value = ''
  stopStatusPolling()
  await fetchAuth()
  if (isAdminRoute.value) {
    activeTab.value = 'intel'
  }
  if (isAdminPathname()) {
    window.history.replaceState(null, '', `/#intel?city=${encodeURIComponent(currentCity.value)}`)
  }
  showToast('已退出登录', 'info')
}

function goHome() {
  pendingAdminTab.value = null
  authReason.value = ''
  activeTab.value = 'intel'
  if (isAdminPathname()) {
    window.history.replaceState(null, '', `/#intel?city=${encodeURIComponent(currentCity.value)}`)
  }
}

function onCityChangedFromSettings(newCity: string) {
  const c = (newCity || '').trim()
  if (c && cityList.value.includes(c) && currentCity.value !== c) {
    currentCity.value = c
  }
}

function onDataMutated() {
  dataVersion.value += 1
  refreshCityCounts()
}

async function refreshCityCounts(): Promise<string | undefined> {
  try {
    const res = await api.getPresets()
    if (res.cities && res.cities.length > 0) {
      cityList.value = res.cities.map(c => c.name)
      const map: Record<string, number> = {}
      for (const c of res.cities) {
        map[c.name] = c.active_count || 0
      }
      cityCounts.value = map
    }
    return res.default_city
  } catch {
    return undefined
  }
}

let wasRunning = false

async function fetchStatus() {
  if (document.hidden || !isAdmin.value) return
  try {
    const s = await api.getStatus()
    if (wasRunning && !s.running) {
      dataVersion.value += 1
      refreshCityCounts()
      const ok = s.last_result?.success
      showToast(ok ? '后台任务已完成，活动列表已自动更新' : '后台任务已结束，请查看中控日志', ok ? 'ok' : 'info')
    }
    wasRunning = s.running
    taskStatus.value = s
  } catch {}
}

async function initPresets() {
  try {
    const defCity = await refreshCityCounts()
    if (!initParsed.city && defCity && cityList.value.includes(defCity)) {
      currentCity.value = defCity
    }
    syncHash()
  } catch (e) {
    console.error('初始化配置预设失败', e)
  }
}

onMounted(() => {
  initPresets()
  fetchAuth()
  window.addEventListener('hashchange', onHashChange)
  window.addEventListener('radar:auth-required', onAuthRequired)
})

onUnmounted(() => {
  stopStatusPolling()
  if (toastTimer) clearTimeout(toastTimer)
  window.removeEventListener('hashchange', onHashChange)
  window.removeEventListener('radar:auth-required', onAuthRequired)
})
</script>
