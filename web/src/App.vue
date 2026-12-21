<template>
  <div class="flex min-h-screen flex-col bg-white font-sans text-ink">
    <!-- 顶部导航 -->
    <HeaderNav
      v-model:activeTab="activeTab"
      :currentCity="currentCity"
      :cities="cityList"
      :cityCounts="cityCounts"
      :authStatus="authStatus"
      :locating="locating"
      :locatedLabel="locatedLabel"
      :taskStatus="taskStatus"
      @update:currentCity="onManualCityChange"
      @locate="runAutoLocate({ silent: false })"
      @open-auth="openAuthModal('')"
    />

    <ToastBar :visible="toastVisible" :message="toastMsg" :kind="toastKind" />

    <!-- 主体内容 -->
    <main class="flex-1 pb-16">
      <KeepAlive>
        <component
          :is="currentViewComponent"
          :city="currentCity"
          :taskStatus="taskStatus"
          :dataVersion="dataVersion"
          @task-finished="fetchStatus"
          @navigate="activeTab = $event"
          @city-changed="onCityChangedFromSettings"
          @toast="showToast"
          @data-mutated="onDataMutated"
        />
      </KeepAlive>
    </main>

    <AuthUnlockModal
      :open="authModalOpen"
      :reason="authReason"
      :status="authStatus"
      @close="authModalOpen = false"
      @unlocked="onAuthUnlocked"
    />

    <AgentChatWidget :city="currentCity" :active-tab="activeTab" />

    <!-- 底部版权声明 -->
    <footer class="border-t border-hairline py-6 text-center text-[11px] text-muted">
      <div class="mx-auto flex max-w-[880px] items-center justify-center px-4 sm:px-6">
        <span>Weekend Radar 周末活动雷达</span>
      </div>
    </footer>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, watch, nextTick, onMounted, onUnmounted } from 'vue'
import HeaderNav from './components/HeaderNav.vue'
import AuthUnlockModal from './components/AuthUnlockModal.vue'
import AgentChatWidget from './components/AgentChatWidget.vue'
import ToastBar from './components/ToastBar.vue'
import IntelView from './views/IntelView.vue'
import InsightsView from './views/InsightsView.vue'
import ConsoleView from './views/ConsoleView.vue'
import SettingsView from './views/SettingsView.vue'
import { api, type TaskStatus, type AuthStatusResponse } from './api/client'
import {
  AGENT_LOCATION_EVENT,
  RADAR_LOCATE_EVENT,
  detectUserLocationAuto,
  loadSavedAgentLocation,
  saveAgentLocation,
  type AgentUserLocation,
} from './api/agent'

const MANUAL_CITY_KEY = 'weekend_radar_manual_city'
const AUTO_LOCATE_DONE_KEY = 'weekend_radar_auto_locate_done'

const VALID_TABS = new Set(['intel', 'insights', 'console', 'settings'])

function parseHash(): { tab?: string; city?: string } {
  const raw = (window.location.hash || '').replace(/^#/, '')
  if (!raw) return {}
  const [pathPart, queryPart] = raw.split('?')
  const tab = VALID_TABS.has(pathPart) ? pathPart : undefined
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
const authModalOpen = ref(false)
const authReason = ref('')
const locating = ref(false)
const detectedLocation = ref<AgentUserLocation | null>(loadSavedAgentLocation())
const locatedLabel = computed(() => {
  const loc = detectedLocation.value
  if (!loc) return ''
  return loc.label || loc.district || loc.city || ''
})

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
  if (activeTab.value === 'insights') return InsightsView
  if (activeTab.value === 'console') return ConsoleView
  if (activeTab.value === 'settings') return SettingsView
  return IntelView
})

function syncHash() {
  const target = `#${activeTab.value}?city=${encodeURIComponent(currentCity.value)}`
  if (window.location.hash !== target) {
    window.history.replaceState(null, '', target)
  }
}

watch([activeTab, currentCity], syncHash)

function onHashChange() {
  const parsed = parseHash()
  if (parsed.tab) activeTab.value = parsed.tab
  if (parsed.city) currentCity.value = parsed.city
}

async function fetchAuth() {
  try {
    authStatus.value = await api.getAuthStatus()
  } catch {}
}

function openAuthModal(reason: string) {
  authReason.value = reason
  fetchAuth()
  authModalOpen.value = true
}

function onAuthRequired(e: Event) {
  const detail = (e as CustomEvent).detail || {}
  openAuthModal(detail.message || '此操作需要提供写操作 Token')
}

function onAuthUnlocked() {
  fetchAuth()
  showToast('写操作认证状态已更新', 'ok')
}

function onManualCityChange(newCity: string) {
  const c = (newCity || '').trim()
  if (!c) return
  currentCity.value = c
  try {
    window.localStorage.setItem(MANUAL_CITY_KEY, c)
  } catch {}
}

function onCityChangedFromSettings(newCity: string) {
  const c = (newCity || '').trim()
  if (c && cityList.value.includes(c) && currentCity.value !== c) {
    onManualCityChange(c)
  }
}

function onExternalLocationUpdate() {
  detectedLocation.value = loadSavedAgentLocation()
}

function onLocateEventRequest(e: Event) {
  const detail = (e as CustomEvent)?.detail || {}
  if (detail.__replayed) return
  const name = String(detail.name || '').trim()
  const targetCity = String(detail.city || '').trim()
  const needTabSwitch = activeTab.value !== 'intel'
  if (needTabSwitch) activeTab.value = 'intel'
  if (targetCity && cityList.value.includes(targetCity) && currentCity.value !== targetCity) {
    onManualCityChange(targetCity)
  }
  if (name) {
    showToast(`已定位到活动：${name}`, 'info')
  }
  if (needTabSwitch) {
    nextTick(() => {
      window.dispatchEvent(
        new CustomEvent(RADAR_LOCATE_EVENT, {
          detail: { ...detail, __replayed: true },
        })
      )
    })
  }
}

async function runAutoLocate(opts: { silent?: boolean } = {}) {
  const silent = Boolean(opts.silent)
  if (locating.value) return
  locating.value = true
  try {
    const loc = await detectUserLocationAuto()
    if (!loc || !loc.city) {
      if (!silent) {
        showToast('未能自动获取当前位置，请在顶部下拉框手动选择城市', 'info')
      }
      return
    }

    const inPresets = cityList.value.includes(loc.city)
    if (inPresets) {
      saveAgentLocation(loc)
      detectedLocation.value = loc
      const count = cityCounts.value[loc.city] || 0
      const desc = loc.label || loc.city
      if (count > 0) {
        currentCity.value = loc.city
        if (!silent) {
          try {
            window.localStorage.setItem(MANUAL_CITY_KEY, loc.city)
          } catch {}
        }
        showToast(`已${silent ? '自动' : ''}定位到 ${desc}`, 'ok')
      } else if (!silent) {
        currentCity.value = loc.city
        try {
          window.localStorage.setItem(MANUAL_CITY_KEY, loc.city)
        } catch {}
        showToast(`已定位到 ${desc}（该城暂无活动数据，可在任务中控采集）`, 'info')
      } else {
        showToast(`检测到你在 ${loc.city}（暂未采集活动），可在顶部手动切换并采集`, 'info')
      }
    } else if (!silent) {
      showToast(`当前定位（${loc.raw_city || loc.city}）暂不在 13 个预设城市内，请手动选择`, 'info')
    }
  } finally {
    locating.value = false
  }
}

function onDataMutated() {
  dataVersion.value += 1
  refreshCityCounts()
}

async function refreshCityCounts() {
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
  } catch {}
}

let wasRunning = false

async function fetchStatus() {
  if (document.hidden) return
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
    await refreshCityCounts()
    let hasPreferredCity = Boolean(initParsed.city)
    if (!initParsed.city) {
      let savedManual = ''
      try {
        savedManual = (window.localStorage.getItem(MANUAL_CITY_KEY) || '').trim()
      } catch {}
      if (savedManual && cityList.value.includes(savedManual)) {
        currentCity.value = savedManual
        hasPreferredCity = true
      } else {
        const cfg = await api.getConfig()
        if (cfg.sections?.radar?.city) {
          currentCity.value = cfg.sections.radar.city
        }
      }
    }
    syncHash()

    if (!hasPreferredCity) {
      let alreadyTried = false
      try {
        alreadyTried = window.localStorage.getItem(AUTO_LOCATE_DONE_KEY) === '1'
        if (!alreadyTried) {
          window.localStorage.setItem(AUTO_LOCATE_DONE_KEY, '1')
        }
      } catch {}
      if (!alreadyTried) {
        runAutoLocate({ silent: true })
      }
    }
  } catch (e) {
    console.error('初始化配置预设失败', e)
  }
}

let timer: number | null = null

onMounted(() => {
  initPresets()
  fetchAuth()
  fetchStatus()
  window.addEventListener('hashchange', onHashChange)
  window.addEventListener('radar:auth-required', onAuthRequired)
  window.addEventListener(AGENT_LOCATION_EVENT, onExternalLocationUpdate)
  window.addEventListener(RADAR_LOCATE_EVENT, onLocateEventRequest)
  timer = window.setInterval(fetchStatus, 10000)
})

onUnmounted(() => {
  if (timer) clearInterval(timer)
  if (toastTimer) clearTimeout(toastTimer)
  window.removeEventListener('hashchange', onHashChange)
  window.removeEventListener('radar:auth-required', onAuthRequired)
  window.removeEventListener(AGENT_LOCATION_EVENT, onExternalLocationUpdate)
  window.removeEventListener(RADAR_LOCATE_EVENT, onLocateEventRequest)
})
</script>
