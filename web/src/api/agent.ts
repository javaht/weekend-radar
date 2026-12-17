import { getWriteToken } from './client'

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
}

export interface AgentTokenUsage {
  prompt_tokens: number
  completion_tokens: number
  total_tokens: number
  max_total_tokens?: number
  remaining_tokens?: number
  cache_hits?: number
  elapsed_ms?: number
}

export interface AgentAnswerMeta {
  status?: string
  stop_reason?: string
  token_usage?: AgentTokenUsage
  elapsed_ms?: number
  cache_hits?: number
}

export interface AgentRecommendedEvent {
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

export interface AgentInterruptPayload {
  run_id: string
  step: number
  tool_name: string
  tool_args: Record<string, any>
  risk_level: 'low' | 'medium' | 'high'
  reason: string
  editable_fields: string[]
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
  llm: {
    provider: string
    model: string
    base_url: string
    api_key_configured: boolean
    max_steps?: number
  }
  tools: string[]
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
}

export interface AgentChatContext {
  city: string
  activeTab?: string
}

export interface AgentChatRequest {
  message: string
  history: Array<{ role: AgentRole; content: string }>
  context: AgentChatContext
}

export interface AgentResumeRequest {
  run_id: string
  decision: 'approve' | 'edit' | 'reject'
  edited_args?: Record<string, any>
  comment?: string
}

export interface AgentStreamCallbacks {
  onStatus?: (payload: { stage: string; step: number; node?: string }) => void
  onToken?: (delta: string) => void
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

export async function getAgentHealth(): Promise<AgentHealthResponse | null> {
  try {
    const res = await fetch('/api/agent/health', { cache: 'no-store' })
    if (!res.ok) return null
    const data = await res.json()
    return data && data.ok ? (data as AgentHealthResponse) : null
  } catch {
    return null
  }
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
  return _consumeAgentSse('/api/agent/chat', req, callbacks, signal)
}

export async function resumeAgentReply(
  req: AgentResumeRequest,
  callbacks: AgentStreamCallbacks,
  signal?: AbortSignal
): Promise<void> {
  return _consumeAgentSse('/api/agent/resume', req, callbacks, signal)
}
