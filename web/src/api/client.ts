export interface EventItem {
  id?: number
  name: string
  name_norm?: string
  start_date: string
  end_date: string
  venue: string
  district?: string
  cover_url?: string
  map_url?: string
  indoor?: boolean | null
  price_text: string
  is_free: boolean | null
  category: string
  genre?: string
  price_tier?: string
  price_tier_label?: string
  derived_tags?: string[]
  this_weekend?: boolean
  days_left?: number
  url: string
  source: string
  deadline?: string
  has_goods: boolean | null
  note?: string
  extra?: Record<string, any>
}

export interface WeatherDay {
  date: string
  weekday?: string
  code?: number | null
  label: string
  icon: string
  temp_min: number | null
  temp_max: number | null
  precip_prob?: number | null
  is_rainy: boolean
}

export interface WeekendWeather {
  days: WeatherDay[]
  summary: string
  rainy: boolean
  tip: string
}

export interface WeekendGroup {
  label: string
  dates?: string[]
  weather?: WeekendWeather | null
  count: number
  items: EventItem[]
}

export interface DistrictCount {
  name: string
  count: number
}

export interface GroupedEventsResponse {
  city: string
  data_city?: string
  has_data?: boolean
  today: string
  window_days: number
  total_active: number
  districts?: DistrictCount[]
  weather_available?: boolean
  weekends: WeekendGroup[]
  longrun: EventItem[]
  expo: EventItem[]
  urgent: EventItem[]
  unplaced: EventItem[]
}

export interface ModelListResponse {
  ok: boolean
  models: string[]
  count: number
  current: string
  note: string
}

export interface TaskStatus {
  running: boolean
  task_type: string | null
  city: string | null
  started_at: string | null
  stopping?: boolean
  last_result?: Record<string, any>
}

export interface ScheduleItem {
  id: string
  mode: 'daily' | 'weekly'
  time: string
  weekdays: number[]
  city: string
  cities?: string[]
  push_cities?: string[]
  dry_run?: boolean
  effective_city: string
  task_type?: 'run' | 'digest'
  enabled?: boolean
  refresh?: boolean
  next_run?: string | null
}

export interface SourceHealthItem {
  name: string
  last_ok: boolean
  last_count: number
  last_err: string
  last_run_date: string
  total_runs: number
  ok_runs: number
  zero_streak: number
  success_rate: number
  warn_zero: boolean
}

export interface SourceHealthResponse {
  runs_analyzed: number
  sources: SourceHealthItem[]
}

export interface ComboPlanItem {
  id?: number | null
  slot: string
  name: string
  start_date: string
  end_date: string
  venue: string
  district: string
  price: string
  genre: string
  genre_label: string
  indoor: boolean | null
  url: string
  map_url: string
  note: string
}

export interface ComboPlanResponse {
  city: string
  day?: string
  date_label: string
  district: string
  districts: string[]
  cross_district: boolean
  cross_day?: boolean
  district_note: string
  weather_summary: string
  weather_tip: string
  budget_hint: string
  items: ComboPlanItem[]
  share_text: string
}

export interface SourceProbeItem {
  name: string
  enabled: boolean
  ok: boolean
  status: number
  bytes: number
  note: string
  url: string
}

export interface ProbeResponse {
  city: string
  ok_count: number
  fail_count: number
  total: number
  sources: SourceProbeItem[]
  llm_probe: Array<{ protocol: string; ok: boolean; note: string }>
}

export interface PresetsResponse {
  default_city?: string
  cities: Array<{
    name: string
    adcode: string
    damai_city: string
    bendibao_city: string
    douban_city: string
    active_count?: number
  }>
  providers: Array<{ name: string; base_url: string; mode: string; model: string }>
  genres: Array<{ id: string; label: string }>
}

export interface AuthUser {
  id: number
  email: string
  role: string
}

export interface AuthStatusResponse {
  authenticated: boolean
  is_admin: boolean
  has_admin: boolean
  admin_whitelist_enabled?: boolean
  allow_register: boolean
  user: AuthUser | null
  public: boolean
  token_required: boolean
  token_configured: boolean
  unlocked: boolean
  origin_ok: boolean
}

export interface AuthSessionResponse {
  ok: boolean
  authenticated: boolean
  is_admin: boolean
  has_admin: boolean
  allow_register: boolean
  user: AuthUser | null
}

export interface GenrePref {
  id: string
  label: string
  enabled: boolean
}

const TOKEN_STORAGE_KEY = 'radar_write_token'

export function getWriteToken(): string {
  try {
    return window.localStorage.getItem(TOKEN_STORAGE_KEY) || ''
  } catch {
    return ''
  }
}

export function setWriteToken(token: string) {
  try {
    const trimmed = token.trim()
    if (trimmed) {
      window.localStorage.setItem(TOKEN_STORAGE_KEY, trimmed)
    } else {
      window.localStorage.removeItem(TOKEN_STORAGE_KEY)
    }
  } catch {}
}

export function safeExternalUrl(raw?: string): string {
  const s = (raw || '').trim()
  if (!s || /[\r\n\0]/.test(s)) return ''
  return /^https?:\/\//i.test(s) ? s : ''
}

export async function copyTextSafe(text: string): Promise<boolean> {
  if (!text) return false
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text)
      return true
    }
  } catch {}
  try {
    const ta = document.createElement('textarea')
    ta.value = text
    ta.setAttribute('readonly', '')
    ta.style.position = 'fixed'
    ta.style.top = '-9999px'
    ta.style.left = '-9999px'
    document.body.appendChild(ta)
    ta.select()
    const ok = document.execCommand('copy')
    document.body.removeChild(ta)
    return ok
  } catch {
    return false
  }
}

export class ApiError extends Error {
  status: number
  detail: string
  constructor(status: number, detail: string) {
    super(detail)
    this.status = status
    this.detail = detail
  }
}

async function request<T>(url: string, options?: RequestInit): Promise<T> {
  const tok = getWriteToken()
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
    ...(options?.headers as Record<string, string> | undefined),
  }
  if (tok) {
    headers['X-Radar-token'] = tok
  }
  const res = await fetch(url, {
    ...options,
    credentials: 'same-origin',
    headers,
  })
  if (!res.ok) {
    let errMessage = `HTTP ${res.status}`
    try {
      const data = await res.json()
      if (data.detail) errMessage = data.detail
    } catch {}
    const isAuthSubmit = url.startsWith('/api/auth/login') || url.startsWith('/api/auth/register')
    if (res.status === 401 && !isAuthSubmit) {
      window.dispatchEvent(new CustomEvent('radar:auth-required', { detail: { status: 401, message: errMessage } }))
    } else if (res.status === 403 && (errMessage.includes('token') || errMessage.includes('写操作') || errMessage.includes('来源'))) {
      window.dispatchEvent(new CustomEvent('radar:auth-required', { detail: { status: 403, message: errMessage } }))
    }
    throw new ApiError(res.status, errMessage)
  }
  return res.json()
}

export const api = {
  getAuthStatus: () => request<AuthStatusResponse>('/api/auth/status'),
  register: (payload: { email: string; password: string }) =>
    request<AuthSessionResponse>('/api/auth/register', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  login: (payload: { email: string; password: string }) =>
    request<AuthSessionResponse>('/api/auth/login', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  logout: () =>
    request<{ ok: boolean }>('/api/auth/logout', {
      method: 'POST',
    }),
  getPresets: () => request<PresetsResponse>('/api/presets'),
  getGenres: () => request<{ genres: GenrePref[] }>('/api/genres'),
  getPriceTiers: () => request<{ tiers: Array<{ id: string; label: string }> }>('/api/price-tiers'),
  updateGenres: (disabled: string[]) =>
    request<{ message: string; genres: GenrePref[] }>('/api/genres', {
      method: 'PUT',
      body: JSON.stringify({ disabled }),
    }),
  getGroupedEvents: (city?: string) => request<GroupedEventsResponse>(`/api/events/grouped${city ? `?city=${encodeURIComponent(city)}` : ''}`),
  importEvents: (payload: { url?: string; text?: string; city?: string }) =>
    request<{ ok: boolean; city: string; count: number; items: EventItem[] }>('/api/events/import', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  getStats: (city?: string) => request<any>(`/api/events/stats${city ? `?city=${encodeURIComponent(city)}` : ''}`),
  getSourceHealth: (limitRuns = 10, city?: string) => {
    const sp = new URLSearchParams({ limit_runs: String(limitRuns) })
    if (city) sp.set('city', city)
    return request<SourceHealthResponse>(`/api/sources/health?${sp.toString()}`)
  },
  getRuns: (limit = 20, offset = 0, city?: string) => {
    const sp = new URLSearchParams({ limit: String(limit), offset: String(offset) })
    if (city) sp.set('city', city)
    return request<{ total: number; items: any[] }>(`/api/runs?${sp.toString()}`)
  },
  getReports: () => request<{ reports: any[] }>('/api/reports'),
  getReportContent: (date: string) => request<{ date: string; content: string }>(`/api/reports/${encodeURIComponent(date)}`),
  deleteReport: (date: string) =>
    request<{ ok: boolean; deleted: string }>(`/api/reports/${encodeURIComponent(date)}`, {
      method: 'DELETE',
    }),
  batchDeleteReports: (dates: string[]) =>
    request<{ ok: boolean; deleted: string[]; not_found: string[] }>('/api/reports/batch-delete', {
      method: 'POST',
      body: JSON.stringify({ dates }),
    }),
  planCombo: (payload: { city?: string; event_ids?: number[]; district?: string; offset?: number; day?: string; genre?: string }) =>
    request<ComboPlanResponse>('/api/plan/combo', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  buildCalendarUrl: (params: {
    city?: string
    genre?: string
    district?: string
    weekend_only?: boolean
    price_tier?: string
    free_only?: boolean
    indoor?: boolean
    exclude_longrun?: boolean
    event_ids?: number[]
  }) => {
    const sp = new URLSearchParams()
    if (params.city) sp.set('city', params.city)
    if (params.genre && params.genre !== 'ALL') sp.set('genre', params.genre)
    if (params.district) sp.set('district', params.district)
    if (params.weekend_only) sp.set('weekend_only', 'true')
    if (params.price_tier) sp.set('price_tier', params.price_tier)
    if (params.free_only) sp.set('free_only', 'true')
    if (typeof params.indoor === 'boolean') sp.set('indoor', String(params.indoor))
    if (typeof params.exclude_longrun === 'boolean') sp.set('exclude_longrun', String(params.exclude_longrun))
    if (params.event_ids && params.event_ids.length) sp.set('event_ids', params.event_ids.join(','))
    const q = sp.toString()
    return `/api/calendar.ics${q ? `?${q}` : ''}`
  },
  buildRssUrl: (params: {
    city?: string
    genre?: string
    district?: string
    weekend_only?: boolean
    price_tier?: string
    free_only?: boolean
    indoor?: boolean
  }) => {
    const sp = new URLSearchParams()
    if (params.city) sp.set('city', params.city)
    if (params.genre && params.genre !== 'ALL') sp.set('genre', params.genre)
    if (params.district) sp.set('district', params.district)
    if (params.weekend_only) sp.set('weekend_only', 'true')
    if (params.price_tier) sp.set('price_tier', params.price_tier)
    if (params.free_only) sp.set('free_only', 'true')
    if (typeof params.indoor === 'boolean') sp.set('indoor', String(params.indoor))
    const q = sp.toString()
    return `/api/feed.xml${q ? `?${q}` : ''}`
  },
  eventCalendarUrl: (id: number) => `/api/events/${id}/calendar.ics`,
  getConfig: () => request<{ sections: Record<string, any>; sources: Record<string, string> }>('/api/config'),
  revealSecret: (section = 'llm', key = 'key') =>
    request<{ value: string; configured: boolean }>(`/api/config/secret?section=${section}&key=${key}`),
  fetchModels: (payload: { base_url?: string; key?: string; mode?: string; provider?: string }) =>
    request<ModelListResponse>('/api/llm/models', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  updateConfig: (sections: Record<string, any>, sources?: Record<string, string>, clearSecrets?: string[]) =>
    request<any>('/api/config', {
      method: 'PUT',
      body: JSON.stringify({ sections, sources, clear_secrets: clearSecrets || [] }),
    }),
  getStatus: () => request<TaskStatus>('/api/radar/status'),
  triggerRun: (payload: { city?: string; cities?: string[]; push_cities?: string[]; concurrency?: number; dry_run?: boolean; force_push?: boolean; channel?: string }) =>
    request<any>('/api/radar/run', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  triggerDigest: (payload: { city?: string; cities?: string[]; concurrency?: number; dry_run?: boolean; refresh?: boolean }) =>
    request<any>('/api/radar/digest', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  stopRun: () =>
    request<{ message: string }>('/api/radar/stop', {
      method: 'POST',
    }),
  getSchedules: () => request<{ items: ScheduleItem[] }>('/api/radar/schedules'),
  saveSchedule: (payload: {
    id?: string
    mode: string
    time: string
    weekdays: number[]
    city?: string
    cities?: string[]
    push_cities?: string[]
    dry_run?: boolean
    task_type?: string
    enabled?: boolean
    refresh?: boolean
  }) =>
    request<{ items: ScheduleItem[] }>('/api/radar/schedules', {
      method: 'PUT',
      body: JSON.stringify(payload),
    }),
  deleteSchedule: (id: string) =>
    request<{ items: ScheduleItem[] }>(`/api/radar/schedules/${encodeURIComponent(id)}`, {
      method: 'DELETE',
    }),
  triggerPlan: (payload: { city?: string }) =>
    request<any>('/api/radar/plan', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  triggerProbe: (payload: { city?: string }) =>
    request<ProbeResponse>('/api/radar/probe', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  triggerSelfTest: () =>
    request<{ exit_code: number; success: boolean }>('/api/radar/self-test', {
      method: 'POST',
    }),
  clearLogs: () =>
    request<{ ok: boolean }>('/api/radar/logs/clear', {
      method: 'POST',
    }),
  testPush: (payload: { channel: string; title?: string; body?: string; webhook?: string; secret?: string; pushkey?: string; fields?: Record<string, string> }) =>
    request<any>('/api/push/test', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  getPushChannels: () => request<{ channels: string[] }>('/api/push/channels'),
}
