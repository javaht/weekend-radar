import { getWriteToken, type EventItem } from './client'

export type AgentRole = 'user' | 'assistant'

export interface AgentToolTrace {
  step: number
  thought?: string
  tool_name: string
  tool_args: Record<string, any>
  observation_summary: string
  ok: boolean
  pending?: boolean
  policy_action?: 'allow' | 'deny' | 'require_approval'
  policy_reason?: string
  approval_status?: 'approved' | 'edited' | 'rejected' | null
  cache_hit?: boolean
  duration_ms?: number
  error_code?: string
  replayed?: boolean
}

export interface AgentTokenUsage {
  prompt_tokens: number
  completion_tokens: number
  total_tokens: number
  cached_tokens?: number
  max_total_tokens?: number
  remaining_tokens?: number
  cache_hits?: number
  elapsed_ms?: number
}

export interface AgentPlanStep {
  id: number
  title: string
  tool?: string | null
  tools?: string[]
  read_only?: boolean
  status: 'pending' | 'awaiting_approval' | 'running' | 'done' | 'failed' | 'blocked' | 'rejected' | 'skipped' | 'cancelled' | 'partial'
}

export interface AgentPlanApprovalPayload {
  title: string
  summary: string
  revision: number
  assigned_agent: string
  assigned_agent_label: string
  matched_skills: string[]
  constraints: string[]
  estimated_tools: string[]
  has_side_effects: boolean
  steps: AgentPlanStep[]
}

export interface AgentSkillSummary {
  name: string
  title: string
  description: string
  triggers?: string[]
  preferred_agent?: string
  suggested_tools?: string[]
  enabled?: boolean
}

export interface AgentHandoffRecord {
  step: number
  from_agent: string
  to_agent: string
  to_label: string
  reason: string
}

export interface AgentToTSlot {
  slot: string
  scheduled_date?: string
  event_id?: number
  name: string
  district: string
  venue: string
  date: string
  price: string
  category: string
  indoor: boolean
  url: string
}

export interface AgentToTBestBranch {
  id: string
  label: string
  total_score: number
  breakdown: Record<string, number>
  highlights: string[]
  slots: AgentToTSlot[]
  ticket_total_upper_yuan?: number | null
}

export interface AgentToTAlternativeBranch {
  id: string
  label: string
  total_score: number
  status: 'alternative' | 'pruned' | string
  reason: string
  events: string[]
  slots?: AgentToTSlot[]
  ticket_total_upper_yuan?: number | null
}

export interface AgentToTPlan {
  ok: boolean
  city: string
  days: number
  day?: 'auto' | 'sat' | 'sun'
  max_budget?: number | null
  weather_summary?: string
  strategy: string
  best_branch?: AgentToTBestBranch | null
  alternatives: AgentToTAlternativeBranch[]
  tree_stats?: {
    explored_nodes: number
    surviving_branches: number
    pruned_branches: number
    best_score: number
  }
}

export interface AgentAnswerMeta {
  status?: string
  stop_reason?: string
  token_usage?: AgentTokenUsage
  elapsed_ms?: number
  cache_hits?: number
  run_id?: string
  trace_id?: string
  recalled_memories?: number
  reasoning_mode?: 'direct' | 'cot' | 'tot' | string
  execution_plan?: AgentPlanStep[]
  reasoning_text?: string
  tot_plan?: AgentToTPlan | null
  active_agent?: string
  active_agent_label?: string
  matched_skills?: string[]
  handoff_history?: AgentHandoffRecord[]
}

export interface AgentRecommendedEvent {
  event_id?: number | null
  name: string
  date: string
  district: string
  venue: string
  price: string
  reason: string
  url: string
}

export interface AgentStructuredAnswer {
  summary: string
  recommendations: AgentRecommendedEvent[]
  weather_tip?: string | null
  follow_up_questions: string[]
}

export interface AgentUserLocation {
  city?: string
  district?: string
  area?: string
  lat?: number
  lon?: number
  source?: 'geolocation' | 'district_pick' | 'manual' | 'ip'
  label?: string
  supported_city?: boolean
  raw_city?: string
}

export interface AgentClarificationOption {
  label: string
  description?: string
  value?: string
}

export interface AgentClarificationPayload {
  question: string
  reason?: string
  options: AgentClarificationOption[]
  allow_multiple?: boolean
  allow_custom_input?: boolean
  input_placeholder?: string
}

export interface AgentLocationPromptPayload {
  city: string
  reason?: string
  suggested_districts: string[]
}

export interface AgentInterruptPayload {
  run_id: string
  step: number
  kind?: 'tool_approval' | 'clarification' | 'location_request' | 'plan_approval'
  tool_name: string
  tool_args: Record<string, any>
  risk_level: 'low' | 'medium' | 'high'
  reason: string
  editable_fields: string[]
  clarification?: AgentClarificationPayload | null
  location_prompt?: AgentLocationPromptPayload | null
  plan_approval?: AgentPlanApprovalPayload | null
}

export interface AgentGuardrailEvent {
  stage: string
  action: string
  reason: string
  tool_name?: string
}

export interface AgentHealthResponse {
  ok: boolean
  engine: string
  features?: string[]
  subagents?: string[]
  skills_count?: number
  memory_backend?: string
  index_docs?: number
  graph_stats?: {
    nodes: number
    edges: number
    by_node_type?: Record<string, number>
    by_rel_type?: Record<string, number>
  }
  resilience?: {
    rate_limiters?: Record<string, any>
    circuit_breakers?: Record<
      string,
      {
        name: string
        state: 'closed' | 'open' | 'half_open' | string
        failure_count: number
        trip_count?: number
        success_count?: number
        total_failures?: number
      }
    >
  }
  llm: {
    provider: string
    model: string
    base_url: string
    api_key_configured: boolean
    max_steps?: number
    max_tool_calls?: number
    eval_schedule_enabled?: boolean
    eval_schedule_time?: string
  }
  tools: string[]
}

export interface AgentMemoryItem {
  id: string
  user_id: string
  kind: 'preference' | 'fact' | 'constraint' | 'experience' | string
  content: string
  city: string
  confidence: number
  source: string
  created_at: number
  updated_at: number
}

export interface AgentUserProfile {
  user_id: string
  preferred_cities: Record<string, number>
  preferred_districts: Record<string, number>
  preferred_genres: Record<string, number>
  disliked_genres: Record<string, number>
  prefer_free: number
  prefer_indoor: number
  max_budget: number | null
  interaction_count: number
  updated_at: number
  summary: string
}

export interface AgentTraceSummary {
  trace_id: string
  run_id: string
  user_id: string
  city: string
  status: string
  stop_reason: string
  duration_ms: number
  total_tokens: number
  prompt_tokens?: number
  cached_tokens?: number
  created_at: number
  user_input: string
  span_count: number
}

export interface AgentTraceSpan {
  name: string
  span_type?: string
  status?: string
  duration_ms?: number
  metadata?: Record<string, any>
  attributes?: Record<string, any>
}

export interface AgentTraceDetail extends AgentTraceSummary {
  spans?: AgentTraceSpan[]
  token_usage?: AgentTokenUsage
  error?: string
  metadata?: Record<string, any>
}

export interface AgentEvalRunItem {
  run_id: string
  created_at: number
  total: number
  passed: number
  pass_rate: number
  avg_judge_score: number
  alert: boolean
  summary?: {
    failed?: number
    previous_avg_judge_score?: number | null
    ragas?: {
      ragas_version?: string
      total?: number
      averages?: Record<string, number | null>
      ragas_score?: number | null
      errors?: Record<string, string>
    }
  }
}

export interface AgentEvalRunsResponse {
  schedule: {
    enabled: boolean
    time: string
    alert_drop: number
    alert_cooldown_hours: number
  }
  items: AgentEvalRunItem[]
}

export interface AgentMessage {
  id: string
  role: AgentRole
  content: string
  createdAt: number
  status?: 'streaming' | 'paused' | 'done' | 'stopped' | 'error'
  stageLabel?: string
  streamedText?: string
  trace?: AgentToolTrace[]
  structured?: AgentStructuredAnswer
  interrupt?: AgentInterruptPayload
  interruptResolution?: 'approved' | 'edited' | 'rejected'
  guardrails?: AgentGuardrailEvent[]
  stopReason?: string
  tokenUsage?: AgentTokenUsage
  elapsedMs?: number
  cacheHits?: number
  recalledMemories?: number
  reasoningMode?: 'direct' | 'cot' | 'tot' | string
  executionPlan?: AgentPlanStep[]
  reasoningText?: string
  totPlan?: AgentToTPlan | null
  activeAgent?: string
  activeAgentLabel?: string
  matchedSkills?: AgentSkillSummary[]
  handoffHistory?: AgentHandoffRecord[]
}

export interface AgentFeedbackContext {
  city: string
  userId?: string
  eventFeedback?: Record<string, 'want' | 'hidden'>
}

export interface AgentChatContext extends AgentFeedbackContext {
  activeTab?: string
  sessionId?: string
  userLocation?: AgentUserLocation | null
  planMode?: boolean
  activeSkills?: string[]
}

export interface AgentChatRequest {
  message: string
  history: Array<{ role: AgentRole; content: string }>
  context: AgentChatContext
  clientRequestId?: string
  plan_mode?: boolean
}

export interface AgentResumeRequest {
  run_id: string
  context?: AgentFeedbackContext
  decision:
    | 'approve'
    | 'edit'
    | 'reject'
    | 'clarify'
    | 'provide_location'
    | 'approve_plan'
    | 'revise_plan'
    | 'cancel_plan'
  edited_args?: Record<string, any>
  comment?: string
  selected_options?: string[]
  custom_input?: string
  location?: AgentUserLocation
  idempotencyKey?: string
}

export interface AgentStreamCallbacks {
  onStatus?: (payload: { stage: string; step: number; node?: string }) => void
  onToken?: (delta: string) => void
  onReasoning?: (delta: string) => void
  onPlan?: (payload: { mode: string; reason: string; steps: AgentPlanStep[] }) => void
  onTotPlan?: (plan: AgentToTPlan) => void
  onAgentRoute?: (payload: {
    agent: string
    label: string
    from_agent?: string
    reason?: string
    is_handoff?: boolean
  }) => void
  onSkills?: (items: AgentSkillSummary[]) => void
  onToolStart?: (payload: {
    step: number
    tool_name: string
    tool_args: Record<string, any>
    thought?: string
  }) => void
  onToolEnd?: (payload: {
    step: number
    tool_name: string
    tool_args: Record<string, any>
    observation_summary: string
    ok: boolean
    policy_action?: 'allow' | 'deny' | 'require_approval'
    policy_reason?: string
    approval_status?: 'approved' | 'edited' | 'rejected' | null
    cache_hit?: boolean
    duration_ms?: number
    error_code?: string
    replayed?: boolean
  }) => void
  onGuardrail?: (payload: AgentGuardrailEvent) => void
  onInterrupt?: (payload: AgentInterruptPayload, trace: AgentToolTrace[]) => void
  onAnswer: (
    answer: AgentStructuredAnswer,
    trace: AgentToolTrace[],
    meta?: AgentAnswerMeta
  ) => void
  onDone: () => void
  onError?: (err: Error) => void
}

const AGENT_UID_KEY = 'weekend_radar_agent_uid'
const AGENT_LOCATION_KEY = 'weekend_radar_agent_location'
export const AGENT_LOCATION_EVENT = 'radar:location-updated'
export const RADAR_LOCATE_EVENT = 'radar:locate-event'
export const RADAR_USER_STATES_CHANGED = 'radar:user-states-changed'
export function radarUserStateKey(userId = getOrCreateAgentUserId()): string {
  // The original browser profile keeps its existing marks. A new UID on the same device starts clean.
  const base = 'radar_user_states_v1'
  try {
    const ownerKey = `${base}:owner`
    const owner = window.localStorage.getItem(ownerKey)
    if (!owner) window.localStorage.setItem(ownerKey, userId)
    if (!owner || owner === userId) return base
  } catch {
    // The component's normal localStorage fallback handles unavailable storage.
  }
  return `${base}:user:${userId}`
}

// Resolve the existing local marks against the loaded city, before display deduplication.
// A repeated weekend may contain the same ID; different IDs for one key are ambiguous.
const feedbackIds = new Map<string, number>()
const legacyKeys = new Map<number, string[]>()
export function indexFeedbackEvents(city: string, events: EventItem[]) {
  feedbackIds.clear()
  legacyKeys.clear()
  for (const ev of events) {
    const id = ev.id && Number.isSafeInteger(ev.id) && ev.id > 0 ? ev.id : 0
    for (const name of new Set([ev.name_norm, ev.name])) {
      if (!name || !ev.start_date) continue
      const key = `${city}|${name}|${ev.start_date}`
      feedbackIds.set(key, (feedbackIds.get(key) ?? id) === id ? id : 0)
    }
  }
  for (const [key, id] of feedbackIds) {
    if (id) legacyKeys.set(id, [...(legacyKeys.get(id) || []), key])
  }
}

export function eventStateKey(city: string, id: number | null | undefined, name: string, date: string, states: Record<string, string>) {
  const oldKey = `${city}|${name}|${date}`
  const eventId = id ?? feedbackIds.get(oldKey)
  if (!eventId || !Number.isSafeInteger(eventId) || eventId < 1) return oldKey
  const exact = `${city}|#${eventId}`
  if (states[exact]) return exact
  // Keep existing marks editable under their original key; new ones also work without IntelView loaded.
  return legacyKeys.get(eventId)?.find(k => k.startsWith(`${city}|`) && states[k]) || exact
}

export function currentEventFeedback(city: string, states: Record<string, string>) {
  const result: Record<string, 'want' | 'hidden'> = {}
  const keys = Object.keys(states).reverse()
  let size = 0
  for (const mark of ['hidden', 'want'] as const) {
    for (const key of keys) {
      if (states[key] !== mark || !key.startsWith(`${city}|`)) continue
      const exact = /^#([1-9]\d{0,15})$/.exec(key.slice(city.length + 1))
      const id = exact ? Number(exact[1]) : feedbackIds.get(key)
      if (!id || !Number.isSafeInteger(id) || result[id]) continue
      result[id] = mark
      if (++size === 128) return result
    }
  }
  return result
}

export function buildAmapSearchUrl(city: string, keyword: string): string {
  const cleanKw = String(keyword || '').trim()
  if (!cleanKw) return ''
  const cleanCity = String(city || '').trim()
  const query = cleanCity && !cleanKw.includes(cleanCity) ? `${cleanCity} ${cleanKw}` : cleanKw
  return `https://uri.amap.com/search?keyword=${encodeURIComponent(query)}`
}

function resolveAgentUrl(path: string): string {
  const envBase = ((import.meta as any).env?.VITE_AGENT_API_BASE || '').trim().replace(/\/+$/, '')
  if (envBase) return `${envBase}${path}`
  if (typeof window !== 'undefined' && window.location.port === '8000') {
    return `${window.location.protocol}//${window.location.hostname}:8001${path}`
  }
  return path
}

export function loadSavedAgentLocation(): AgentUserLocation | null {
  try {
    const raw = window.localStorage.getItem(AGENT_LOCATION_KEY)
    if (!raw) return null
    const parsed = JSON.parse(raw)
    if (!parsed || typeof parsed !== 'object') return null
    if (!parsed.city && !parsed.district && !parsed.area && typeof parsed.lat !== 'number') return null
    return parsed as AgentUserLocation
  } catch {
    return null
  }
}

export function saveAgentLocation(loc: AgentUserLocation): void {
  try {
    window.localStorage.setItem(AGENT_LOCATION_KEY, JSON.stringify(loc))
    window.dispatchEvent(new CustomEvent(AGENT_LOCATION_EVENT, { detail: loc }))
  } catch {}
}

export function clearSavedAgentLocation(): void {
  try {
    window.localStorage.removeItem(AGENT_LOCATION_KEY)
    window.dispatchEvent(new CustomEvent(AGENT_LOCATION_EVENT, { detail: null }))
  } catch {}
}

export async function getCityDistricts(city: string): Promise<string[]> {
  try {
    const res = await fetch(
      resolveAgentUrl(`/api/agent/location/districts?city=${encodeURIComponent(city || '北京')}`),
      { cache: 'no-store' }
    )
    if (!res.ok) return []
    const data = await res.json()
    return Array.isArray(data?.districts) ? data.districts : []
  } catch {
    return []
  }
}

export async function resolveAgentLocation(
  payload: AgentUserLocation
): Promise<AgentUserLocation | null> {
  try {
    const res = await fetch(resolveAgentUrl('/api/agent/location/resolve'), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    })
    if (!res.ok) return null
    const data = await res.json()
    if (!data || typeof data !== 'object') return null
    return {
      city: data.city || payload.city,
      district: data.district || '',
      area: data.area || '',
      lat: typeof data.lat === 'number' ? data.lat : payload.lat,
      lon: typeof data.lon === 'number' ? data.lon : payload.lon,
      source: data.source || payload.source,
      label: data.label || '',
      supported_city: typeof data.supported_city === 'boolean' ? data.supported_city : undefined,
      raw_city: data.raw_city ? String(data.raw_city) : undefined,
    }
  } catch {
    return null
  }
}

async function fetchJsonWithTimeout(url: string, timeoutMs = 3500): Promise<any | null> {
  const controller = new AbortController()
  const timer = window.setTimeout(() => controller.abort(), timeoutMs)
  try {
    const res = await fetch(url, { cache: 'no-store', signal: controller.signal })
    if (!res.ok) return null
    return await res.json()
  } catch {
    return null
  } finally {
    window.clearTimeout(timer)
  }
}

export async function detectLocationByIp(): Promise<AgentUserLocation | null> {
  // 优先浏览器端直连免鉴权 IP 接口（在 Tailscale/内网穿透下可精准反映用户本机公网城市）
  const clientGeo = await fetchJsonWithTimeout('https://get.geojs.io/v1/ip/geo.json', 3500)
  if (clientGeo && (clientGeo.city || clientGeo.region || clientGeo.latitude)) {
    const lat = Number(clientGeo.latitude)
    const lon = Number(clientGeo.longitude)
    const resolved = await resolveAgentLocation({
      city: String(clientGeo.city || clientGeo.region || '').trim() || undefined,
      lat: Number.isFinite(lat) ? lat : undefined,
      lon: Number.isFinite(lon) ? lon : undefined,
      source: 'ip',
    })
    if (resolved && resolved.city) {
      return {
        ...resolved,
        raw_city: resolved.raw_city || String(clientGeo.city || clientGeo.region || ''),
      }
    }
  }

  // 兜底请求服务端 IP 定位接口
  const serverGeo = await fetchJsonWithTimeout(resolveAgentUrl('/api/agent/location/ip'), 4500)
  if (serverGeo && serverGeo.ok && serverGeo.city) {
    return {
      city: serverGeo.city,
      district: serverGeo.district || '',
      area: serverGeo.area || '',
      lat: typeof serverGeo.lat === 'number' ? serverGeo.lat : undefined,
      lon: typeof serverGeo.lon === 'number' ? serverGeo.lon : undefined,
      source: 'ip',
      label: serverGeo.label || serverGeo.city,
      supported_city: typeof serverGeo.supported_city === 'boolean' ? serverGeo.supported_city : undefined,
      raw_city: serverGeo.raw_city ? String(serverGeo.raw_city) : undefined,
    }
  }
  return null
}

export async function detectUserLocationAuto(): Promise<AgentUserLocation | null> {
  if (typeof window !== 'undefined' && window.isSecureContext && 'geolocation' in navigator) {
    try {
      const pos = await new Promise<GeolocationPosition>((resolve, reject) => {
        navigator.geolocation.getCurrentPosition(resolve, reject, {
          enableHighAccuracy: false,
          timeout: 6000,
          maximumAge: 300000,
        })
      })
      const resolved = await resolveAgentLocation({
        lat: pos.coords.latitude,
        lon: pos.coords.longitude,
        source: 'geolocation',
      })
      if (resolved && resolved.city) {
        return resolved
      }
    } catch {
      // 用户拒绝或超时时自动降级到 IP 定位
    }
  }
  return detectLocationByIp()
}

export function getOrCreateAgentUserId(): string {
  try {
    const existing = window.localStorage.getItem(AGENT_UID_KEY)
    if (existing && existing.trim()) return existing.trim()
    const fresh = `u-${Math.random().toString(36).slice(2, 10)}${Date.now().toString(36)}`
    window.localStorage.setItem(AGENT_UID_KEY, fresh)
    return fresh
  } catch {
    return 'default'
  }
}

export async function getAgentRunState(runId: string): Promise<{
  run_id: string
  status: string
  city?: string
  user_input?: string
  interrupt?: AgentInterruptPayload | null
  trace?: AgentToolTrace[]
  reasoning_mode?: string
  execution_plan?: AgentPlanStep[]
} | null> {
  if (!runId) return null
  try {
    const res = await fetch(resolveAgentUrl(`/api/agent/runs/${encodeURIComponent(runId)}`), {
      cache: 'no-store',
    })
    if (!res.ok) return null
    return await res.json()
  } catch {
    return null
  }
}

export async function getAgentMemories(userId: string): Promise<any[]> {
  try {
    const res = await fetch(
      resolveAgentUrl(`/api/agent/memory?user_id=${encodeURIComponent(userId || 'default')}`),
      { cache: 'no-store' }
    )
    if (!res.ok) return []
    const data = await res.json()
    return Array.isArray(data?.items) ? data.items : []
  } catch {
    return []
  }
}

export async function deleteAgentMemory(userId: string, memoryId: string): Promise<boolean> {
  try {
    const res = await fetch(
      resolveAgentUrl(
        `/api/agent/memory/${encodeURIComponent(memoryId)}?user_id=${encodeURIComponent(userId || 'default')}`
      ),
      { method: 'DELETE', headers: buildAgentHeaders(userId) }
    )
    return res.ok
  } catch {
    return false
  }
}

export async function getAgentHealth(): Promise<AgentHealthResponse | null> {
  try {
    const res = await fetch(resolveAgentUrl('/api/agent/health'), { cache: 'no-store' })
    if (!res.ok) return null
    const data = await res.json()
    return data && data.ok ? (data as AgentHealthResponse) : null
  } catch {
    return null
  }
}

export interface AgentEmbeddingConfig {
  ok: boolean
  base_url: string
  model: string
  rerank_model: string
  key: string
  key_configured: boolean
  provider_name: string
  reranker_name: string
  active_dimension: number
  index_docs: number
  sync_stats?: { indexed: number; skipped: number; removed: number; total: number } | null
}

export interface AgentEmbeddingModelsResponse {
  ok: boolean
  models: string[]
  rerank_models?: string[]
  count: number
  embedding_count?: number
  rerank_count?: number
  current?: string
  current_rerank?: string
  note: string
}

export async function getEmbeddingConfig(): Promise<AgentEmbeddingConfig | null> {
  try {
    const res = await fetch(resolveAgentUrl('/api/agent/embedding/config'), { cache: 'no-store' })
    if (!res.ok) return null
    return (await res.json()) as AgentEmbeddingConfig
  } catch {
    return null
  }
}

export async function revealEmbeddingKey(): Promise<{ value: string; configured: boolean }> {
  // 后端要求显式 admin 身份，不接受默认 admin 兜底。
  // 未配 AGENT_RBAC_TOKENS 时靠 X-Agent-Role；配了之后端只认 X-Radar-Token。
  const headers: Record<string, string> = { 'X-Agent-Role': 'admin' }
  const writeToken = getWriteToken()
  if (writeToken) headers['X-Radar-Token'] = writeToken
  const res = await fetch(resolveAgentUrl('/api/agent/embedding/secret'), {
    cache: 'no-store',
    headers,
  })
  if (!res.ok) {
    throw new Error(`读取向量模型密钥失败 (HTTP ${res.status})`)
  }
  return await res.json()
}

export async function updateEmbeddingConfig(patch: {
  base_url?: string
  model?: string
  rerank_model?: string
  key?: string
  clear_key?: boolean
  resync?: boolean
}): Promise<AgentEmbeddingConfig> {
  const res = await fetch(resolveAgentUrl('/api/agent/embedding/config'), {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(patch),
  })
  if (!res.ok) {
    let msg = `保存向量模型配置失败 (HTTP ${res.status})`
    try {
      const err = await res.json()
      if (err?.detail) msg = String(err.detail)
    } catch {}
    throw new Error(msg)
  }
  return await res.json()
}

export async function fetchEmbeddingModels(payload: {
  base_url?: string
  key?: string
}): Promise<AgentEmbeddingModelsResponse> {
  const res = await fetch(resolveAgentUrl('/api/agent/embedding/models'), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  })
  if (!res.ok) {
    throw new Error(`获取模型列表失败 (HTTP ${res.status})`)
  }
  return await res.json()
}

export async function syncAgentRetrievalIndex(): Promise<{
  ok: boolean
  indexed: number
  skipped: number
  removed: number
  total: number
}> {
  const res = await fetch(resolveAgentUrl('/api/agent/retrieval/sync'), { method: 'POST' })
  if (!res.ok) {
    throw new Error(`重建向量索引失败 (HTTP ${res.status})`)
  }
  return await res.json()
}

export function formatStructuredAnswerForCopy(
  structured?: AgentStructuredAnswer,
  fallbackText = ''
): string {
  if (!structured) return fallbackText
  const parts: string[] = [structured.summary]
  if (structured.weather_tip) {
    parts.push(`天气建议：${structured.weather_tip}`)
  }
  if (structured.recommendations?.length) {
    parts.push(
      '推荐活动：\n' +
        structured.recommendations
          .map((item, idx) => {
            const meta = [item.date, item.district, item.venue, item.price]
              .filter(Boolean)
              .join(' · ')
            return `${idx + 1}. ${item.name}${meta ? `（${meta}）` : ''}\n   ${item.reason}`
          })
          .join('\n')
    )
  }
  return parts.filter(Boolean).join('\n\n')
}

async function _consumeAgentSse(
  url: string,
  body: unknown,
  callbacks: AgentStreamCallbacks,
  signal?: AbortSignal
): Promise<void> {
  let receivedDone = false

  try {
    const headers: Record<string, string> = {
      'Content-Type': 'application/json',
      Accept: 'text/event-stream',
    }
    const writeToken = getWriteToken()
    if (writeToken) {
      headers['X-Radar-token'] = writeToken
    }

    const res = await fetch(url, {
      method: 'POST',
      headers,
      body: JSON.stringify(body),
      signal,
    })

    if (!res.ok) {
      let msg = `Agent 服务请求失败 (HTTP ${res.status})`
      try {
        const errData = await res.json()
        if (errData?.detail) msg = String(errData.detail)
      } catch {}
      throw new Error(msg)
    }

    if (!res.body) {
      throw new Error('Agent 服务未返回流式响应体')
    }

    const reader = res.body.getReader()
    const decoder = new TextDecoder('utf-8')
    let buffer = ''

    const handleFrame = (rawFrame: string) => {
      const lines = rawFrame.split(/\r?\n/)
      let eventName = 'message'
      const dataLines: string[] = []
      for (const line of lines) {
        if (!line || line.startsWith(':')) continue
        if (line.startsWith('event:')) {
          eventName = line.slice(6).trim()
        } else if (line.startsWith('data:')) {
          dataLines.push(line.slice(5).trimStart())
        }
      }
      if (!dataLines.length) return

      let payload: any = null
      try {
        payload = JSON.parse(dataLines.join('\n'))
      } catch {
        return
      }

      const evType = eventName !== 'message' ? eventName : payload?.type
      if (evType === 'status') {
        callbacks.onStatus?.({
          stage: String(payload?.stage || 'thinking'),
          step: Number(payload?.step || 1),
          node: payload?.node ? String(payload.node) : undefined,
        })
      } else if (evType === 'token') {
        if (typeof payload?.delta === 'string' && payload.delta.length > 0) {
          callbacks.onToken?.(payload.delta)
        }
      } else if (evType === 'reasoning') {
        if (typeof payload?.delta === 'string' && payload.delta.length > 0) {
          callbacks.onReasoning?.(payload.delta)
        }
      } else if (evType === 'plan') {
        callbacks.onPlan?.({
          mode: String(payload?.mode || 'cot'),
          reason: String(payload?.reason || ''),
          steps: Array.isArray(payload?.steps) ? (payload.steps as AgentPlanStep[]) : [],
        })
      } else if (evType === 'tot_plan') {
        if (payload?.data && typeof payload.data === 'object') {
          callbacks.onTotPlan?.(payload.data as AgentToTPlan)
        }
      } else if (evType === 'agent_route') {
        callbacks.onAgentRoute?.({
          agent: String(payload?.agent || ''),
          label: String(payload?.label || ''),
          from_agent: payload?.from_agent ? String(payload.from_agent) : undefined,
          reason: payload?.reason ? String(payload.reason) : undefined,
          is_handoff: Boolean(payload?.is_handoff),
        })
      } else if (evType === 'skills') {
        if (Array.isArray(payload?.items)) {
          callbacks.onSkills?.(payload.items as AgentSkillSummary[])
        }
      } else if (evType === 'tool_start') {
        callbacks.onToolStart?.({
          step: Number(payload?.step || 1),
          tool_name: String(payload?.tool_name || ''),
          tool_args: payload?.tool_args || {},
          thought: payload?.thought ? String(payload.thought) : '',
        })
      } else if (evType === 'tool_end') {
        callbacks.onToolEnd?.({
          step: Number(payload?.step || 1),
          tool_name: String(payload?.tool_name || ''),
          tool_args: payload?.tool_args || {},
          observation_summary: String(payload?.observation_summary || ''),
          ok: payload?.ok !== false,
          policy_action: payload?.policy_action,
          policy_reason: payload?.policy_reason,
          approval_status: payload?.approval_status,
          cache_hit: Boolean(payload?.cache_hit),
          duration_ms: typeof payload?.duration_ms === 'number' ? payload.duration_ms : 0,
          error_code: payload?.error_code ? String(payload.error_code) : undefined,
          replayed: Boolean(payload?.replayed),
        })
      } else if (evType === 'guardrail') {
        callbacks.onGuardrail?.({
          stage: String(payload?.stage || ''),
          action: String(payload?.action || ''),
          reason: String(payload?.reason || ''),
          tool_name: payload?.tool_name ? String(payload.tool_name) : undefined,
        })
      } else if (evType === 'interrupt') {
        callbacks.onInterrupt?.(
          payload.data as AgentInterruptPayload,
          (payload.trace || []) as AgentToolTrace[]
        )
      } else if (evType === 'answer') {
        callbacks.onAnswer(
          payload.data as AgentStructuredAnswer,
          (payload.trace || []) as AgentToolTrace[],
          {
            status: payload?.status ? String(payload.status) : undefined,
            stop_reason: payload?.stop_reason ? String(payload.stop_reason) : undefined,
            token_usage: payload?.token_usage,
            elapsed_ms: typeof payload?.elapsed_ms === 'number' ? payload.elapsed_ms : undefined,
            cache_hits: typeof payload?.cache_hits === 'number' ? payload.cache_hits : undefined,
            run_id: payload?.run_id ? String(payload.run_id) : undefined,
            trace_id: payload?.trace_id ? String(payload.trace_id) : undefined,
            recalled_memories:
              typeof payload?.recalled_memories === 'number' ? payload.recalled_memories : undefined,
            reasoning_mode: payload?.reasoning_mode ? String(payload.reasoning_mode) : undefined,
            execution_plan: Array.isArray(payload?.execution_plan)
              ? (payload.execution_plan as AgentPlanStep[])
              : undefined,
            reasoning_text:
              typeof payload?.reasoning_text === 'string' ? payload.reasoning_text : undefined,
            tot_plan:
              payload?.tot_plan && typeof payload.tot_plan === 'object'
                ? (payload.tot_plan as AgentToTPlan)
                : undefined,
            active_agent: payload?.active_agent ? String(payload.active_agent) : undefined,
            active_agent_label: payload?.active_agent_label
              ? String(payload.active_agent_label)
              : undefined,
            matched_skills: Array.isArray(payload?.matched_skills)
              ? (payload.matched_skills as string[])
              : undefined,
            handoff_history: Array.isArray(payload?.handoff_history)
              ? (payload.handoff_history as AgentHandoffRecord[])
              : undefined,
          }
        )
      } else if (evType === 'error') {
        callbacks.onError?.(new Error(String(payload?.message || 'Agent 执行出错')))
      } else if (evType === 'done') {
        receivedDone = true
        callbacks.onDone()
      }
    }

    while (true) {
      const { value, done } = await reader.read()
      if (done) break
      buffer += decoder.decode(value, { stream: true })
      const frames = buffer.split(/\r?\n\r?\n/)
      buffer = frames.pop() ?? ''
      for (const frame of frames) {
        if (frame.trim()) handleFrame(frame)
      }
    }

    if (buffer.trim()) {
      handleFrame(buffer)
    }

    if (!receivedDone && !signal?.aborted) {
      callbacks.onDone()
    }
  } catch (err: any) {
    if (signal?.aborted || err?.name === 'AbortError') {
      return
    }
    callbacks.onError?.(err instanceof Error ? err : new Error(String(err)))
  }
}

export async function streamAgentReply(
  req: AgentChatRequest,
  callbacks: AgentStreamCallbacks,
  signal?: AbortSignal
): Promise<void> {
  return _consumeAgentSse(resolveAgentUrl('/api/agent/chat'), req, callbacks, signal)
}

export async function fetchAgentSkills(): Promise<AgentSkillSummary[]> {
  const res = await fetch(resolveAgentUrl('/api/agent/skills'))
  if (!res.ok) return []
  const data = await res.json()
  return Array.isArray(data?.items) ? (data.items as AgentSkillSummary[]) : []
}

export async function resumeAgentReply(
  req: AgentResumeRequest,
  callbacks: AgentStreamCallbacks,
  signal?: AbortSignal
): Promise<void> {
  return _consumeAgentSse(resolveAgentUrl('/api/agent/resume'), req, callbacks, signal)
}

function buildAgentHeaders(userId?: string, json = false): Record<string, string> {
  const headers: Record<string, string> = {}
  if (json) headers['Content-Type'] = 'application/json'
  if (userId) headers['X-Agent-User'] = userId
  const token = getWriteToken()
  if (token) headers['X-Write-Token'] = token
  return headers
}

export async function fetchAgentMemories(
  userId: string,
  limit = 50
): Promise<{ backend: string; items: AgentMemoryItem[] }> {
  const res = await fetch(
    resolveAgentUrl(
      `/api/agent/memory?user_id=${encodeURIComponent(userId || 'default')}&limit=${limit}`
    ),
    { cache: 'no-store', headers: buildAgentHeaders(userId) }
  )
  if (!res.ok) throw new Error(`读取记忆失败 (HTTP ${res.status})`)
  const data = await res.json()
  return {
    backend: String(data?.backend || 'sqlite'),
    items: Array.isArray(data?.items) ? (data.items as AgentMemoryItem[]) : [],
  }
}

export async function createAgentMemory(payload: {
  user_id: string
  content: string
  kind?: string
  city?: string
}): Promise<{ ok: boolean; item: AgentMemoryItem; profile?: AgentUserProfile }> {
  const res = await fetch(resolveAgentUrl('/api/agent/memory'), {
    method: 'POST',
    headers: buildAgentHeaders(payload.user_id, true),
    body: JSON.stringify(payload),
  })
  if (!res.ok) {
    let msg = `保存记忆失败 (HTTP ${res.status})`
    try {
      const err = await res.json()
      if (err?.detail) msg = String(err.detail)
    } catch {}
    throw new Error(msg)
  }
  return await res.json()
}

export async function fetchAgentProfile(userId: string): Promise<AgentUserProfile | null> {
  const res = await fetch(
    resolveAgentUrl(`/api/agent/profile?user_id=${encodeURIComponent(userId || 'default')}`),
    { cache: 'no-store', headers: buildAgentHeaders(userId) }
  )
  if (!res.ok) return null
  return (await res.json()) as AgentUserProfile
}

export async function deleteAgentProfile(userId: string): Promise<boolean> {
  const res = await fetch(
    resolveAgentUrl(`/api/agent/profile?user_id=${encodeURIComponent(userId || 'default')}`),
    { method: 'DELETE', headers: buildAgentHeaders(userId) }
  )
  if (!res.ok) return false
  const data = await res.json()
  return Boolean(data?.ok)
}

export async function fetchAgentTraces(
  limit = 20,
  userId?: string
): Promise<AgentTraceSummary[]> {
  const qs = new URLSearchParams({ limit: String(limit) })
  if (userId) qs.set('user_id', userId)
  const res = await fetch(resolveAgentUrl(`/api/agent/traces?${qs.toString()}`), {
    cache: 'no-store',
  })
  if (!res.ok) return []
  const data = await res.json()
  return Array.isArray(data?.items) ? (data.items as AgentTraceSummary[]) : []
}

export async function fetchAgentTraceDetail(
  traceId: string
): Promise<AgentTraceDetail | null> {
  if (!traceId) return null
  const res = await fetch(
    resolveAgentUrl(`/api/agent/traces/${encodeURIComponent(traceId)}`),
    { cache: 'no-store' }
  )
  if (!res.ok) return null
  return (await res.json()) as AgentTraceDetail
}

export async function fetchAgentEvalRuns(limit = 20): Promise<AgentEvalRunsResponse | null> {
  const res = await fetch(resolveAgentUrl(`/api/agent/eval/runs?limit=${limit}`), {
    cache: 'no-store',
  })
  if (!res.ok) return null
  return (await res.json()) as AgentEvalRunsResponse
}
