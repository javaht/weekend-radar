<template>
  <div class="fixed bottom-5 right-5 z-[45] flex flex-col items-end sm:bottom-6 sm:right-6">
    <!-- 展开的问答弹窗 -->
    <Transition name="agent-pop">
      <section
        v-if="open"
        role="dialog"
        aria-label="Weekend Agent 问答助手"
        class="relative mb-3 flex flex-col overflow-hidden rounded-2xl border border-hairline bg-white shadow-2xl transition-[width,height] duration-200"
        :class="expanded
          ? 'h-[min(660px,calc(100vh-5rem))] w-[min(480px,calc(100vw-2rem))]'
          : 'h-[min(560px,calc(100vh-5.5rem))] w-[min(392px,calc(100vw-2rem))]'"
      >
        <!-- 顶部栏 -->
        <header class="flex flex-shrink-0 items-center justify-between gap-2 border-b border-hairline bg-surface-soft px-4 py-3">
          <div class="flex min-w-0 items-center gap-2.5">
            <div class="flex h-8 w-8 flex-shrink-0 items-center justify-center rounded-full bg-ink text-white">
              <Bot :size="15" />
            </div>
            <div class="min-w-0">
              <div class="flex items-center gap-1.5">
                <h3 class="truncate text-[13px] font-semibold tracking-tight text-ink">Weekend Agent</h3>
                <span
                  class="inline-flex items-center gap-1 rounded-full border px-1.5 py-0.5 text-[10px] font-medium leading-none"
                  :class="agentOnline
                    ? 'border-accent-green/30 bg-accent-green/10 text-accent-green'
                    : 'border-accent-amber/30 bg-accent-amber/10 text-accent-amber'"
                >
                  <span
                    class="h-1.5 w-1.5 rounded-full"
                    :class="agentOnline ? 'bg-accent-green' : 'bg-accent-amber'"
                  ></span>
                  <span>{{ agentOnline ? engineLabel : 'Agent 未连接' }}</span>
                </span>
              </div>
              <div class="mt-0.5 flex flex-wrap items-center gap-1.5 text-[11px] text-muted">
                <span>当前城市：{{ city || '北京' }}</span>
                <button
                  type="button"
                  @click="openManualLocationModal"
                  :title="activeCityLocation ? '点击修改或清除当前位置' : '设置所在城区以获取附近顺路推荐'"
                  class="inline-flex items-center gap-1 rounded-full border px-1.5 py-0.5 text-[10px] font-medium leading-none transition-colors"
                  :class="activeCityLocation
                    ? 'border-accent-green/35 bg-accent-green/10 text-accent-green hover:bg-accent-green/15'
                    : 'border-hairline bg-white text-muted hover:border-ink/30 hover:text-ink'"
                >
                  <MapPin :size="10" />
                  <span class="max-w-[96px] truncate">
                    {{ activeCityLocation ? (activeCityLocation.district || activeCityLocation.area || '已定位') : '设置位置' }}
                  </span>
                </button>
                <span v-if="agentHealth?.llm?.model" class="truncate text-muted-soft">
                  · {{ agentHealth.llm.model }}
                </span>
              </div>
            </div>
          </div>

          <div class="flex flex-shrink-0 items-center gap-1">
            <button
              type="button"
              @click="memoryModalOpen = true"
              title="我的偏好与记忆"
              aria-label="我的偏好与记忆"
              class="tactile-button rounded-lg p-1.5 text-muted transition-colors hover:bg-white hover:text-ink"
            >
              <Brain :size="14" />
            </button>
            <button
              type="button"
              @click="expanded = !expanded"
              :title="expanded ? '恢复默认尺寸' : '放大窗口'"
              :aria-label="expanded ? '恢复默认尺寸' : '放大窗口'"
              class="tactile-button rounded-lg p-1.5 text-muted transition-colors hover:bg-white hover:text-ink"
            >
              <Minimize2 v-if="expanded" :size="14" />
              <Maximize2 v-else :size="14" />
            </button>
            <button
              type="button"
              @click="resetConversation"
              :disabled="messages.length === 0 && !generating"
              title="清空对话"
              aria-label="清空对话"
              class="tactile-button rounded-lg p-1.5 text-muted transition-colors hover:bg-white hover:text-ink disabled:cursor-not-allowed disabled:opacity-40"
            >
              <RotateCcw :size="14" />
            </button>
            <button
              type="button"
              @click="closeWidget"
              title="收起弹窗 (Esc)"
              aria-label="关闭 Agent 问答弹窗"
              class="tactile-button rounded-lg p-1.5 text-muted transition-colors hover:bg-white hover:text-ink"
            >
              <X :size="15" />
            </button>
          </div>
        </header>

        <!-- 消息区 -->
        <div
          ref="scrollContainerRef"
          class="flex-1 space-y-3.5 overflow-y-auto bg-white px-4 py-4"
        >
          <!-- 欢迎卡片与快捷提问 -->
          <div v-if="messages.length === 0" class="space-y-3">
            <div class="rounded-2xl border border-hairline bg-surface-soft p-3.5">
              <div class="flex items-center gap-1.5 text-[12px] font-semibold text-ink">
                <Sparkles :size="13" class="text-accent" />
                <span>周末活动问答助手</span>
              </div>
              <p class="mt-1.5 text-[12px] leading-relaxed text-muted">
                基于 LangGraph 状态图与本地真实活动库，可检索 <span class="font-medium text-ink">{{ city || '北京' }}</span> 的展览/市集、查询周末天气、规划顺路行程；涉及采集或推送等写操作会自动暂停等待你确认。
              </p>
              <p v-if="agentHealth === null" class="mt-1.5 text-[11px] text-accent-amber">
                提示：暂未检测到 Python Agent 服务（端口 8001），请确认服务已启动后再提问。
              </p>
              <p v-else-if="missingApiKey" class="mt-1.5 text-[11px] text-accent-amber">
                提示：Python Agent 已连接，但当前未配置有效 LLM API Key（可在「配置渠道」页填写或配置环境变量 RADAR_LLM_KEY）。
              </p>
            </div>

            <div class="space-y-1.5">
              <p class="px-0.5 text-[11px] font-medium text-muted-soft">试试这样问</p>
              <div class="flex flex-wrap gap-1.5">
                <button
                  v-for="prompt in quickPrompts"
                  :key="prompt"
                  type="button"
                  @click="submitQuestion(prompt)"
                  class="tactile-button rounded-xl border border-hairline bg-surface-soft px-3 py-1.5 text-left text-[12px] text-ink transition-colors hover:border-ink/30 hover:bg-white"
                >
                  {{ prompt }}
                </button>
              </div>
            </div>
          </div>

          <!-- 对话流 -->
          <template v-else>
            <div
              v-for="msg in messages"
              :key="msg.id"
              class="flex"
              :class="msg.role === 'user' ? 'justify-end' : 'items-start gap-2'"
            >
              <div
                v-if="msg.role === 'assistant'"
                class="mt-0.5 flex h-6 w-6 flex-shrink-0 items-center justify-center rounded-full border border-hairline bg-surface-soft text-ink"
              >
                <Bot :size="12" />
              </div>

              <!-- 用户消息 -->
              <div
                v-if="msg.role === 'user'"
                class="max-w-[85%] whitespace-pre-wrap break-words rounded-2xl rounded-br-md bg-ink px-3.5 py-2.5 text-[13px] leading-relaxed text-white"
              >{{ msg.content }}</div>

              <!-- Agent 消息 -->
              <div v-else class="min-w-0 max-w-[88%] flex-1">
                <div class="space-y-2.5 rounded-2xl rounded-bl-md border border-hairline bg-surface-soft px-3.5 py-2.5 text-[13px] leading-relaxed text-ink">
                  <!-- 生成中：实时 ReAct 状态与工具调用过程 -->
                  <div v-if="msg.status === 'streaming'" class="space-y-2">
                    <div class="flex items-center gap-2 text-[12px] text-muted">
                      <span class="flex items-center gap-1">
                        <span class="h-1.5 w-1.5 animate-bounce rounded-full bg-muted [animation-delay:-0.24s]"></span>
                        <span class="h-1.5 w-1.5 animate-bounce rounded-full bg-muted [animation-delay:-0.12s]"></span>
                        <span class="h-1.5 w-1.5 animate-bounce rounded-full bg-muted"></span>
                      </span>
                      <span>{{ msg.stageLabel || '正在思考...' }}</span>
                    </div>

                    <div
                      v-if="msg.activeAgentLabel || (msg.matchedSkills && msg.matchedSkills.length > 0)"
                      class="flex flex-wrap items-center gap-1 text-[10px]"
                    >
                      <span
                        v-if="msg.activeAgentLabel"
                        class="inline-flex items-center gap-1 rounded-full border border-hairline bg-white px-2 py-0.5 font-medium text-ink-soft"
                      >
                        <Bot :size="10" class="text-accent-blue" />
                        <span>{{ msg.activeAgentLabel }}</span>
                        <span v-if="msg.handoffHistory && msg.handoffHistory.length > 0" class="text-muted-soft">
                          · 交接 {{ msg.handoffHistory.length }} 次
                        </span>
                      </span>
                      <span
                        v-for="sk in (msg.matchedSkills || [])"
                        :key="`${msg.id}-live-sk-${sk.name}`"
                        class="rounded-full border border-accent-blue/25 bg-accent-blue/5 px-2 py-0.5 font-mono text-accent-blue"
                      >
                        #{{ sk.name }}
                      </span>
                    </div>

                    <div
                      v-if="msg.executionPlan && msg.executionPlan.length > 0"
                      class="rounded-xl border border-hairline bg-white px-2.5 py-2 text-[11px]"
                    >
                      <div class="mb-1 flex items-center justify-between text-[10px] font-medium text-muted">
                        <span>执行计划<template v-if="msg.reasoningMode === 'tot'"> · ToT 多路径规划</template><template v-else-if="msg.reasoningMode === 'cot'"> · CoT 拆解</template></span>
                        <span>{{ planProgress(msg.executionPlan) }}</span>
                      </div>
                      <ul class="space-y-0.5 text-[11px] text-ink-soft">
                        <li
                          v-for="ps in msg.executionPlan"
                          :key="`${msg.id}-live-plan-${ps.id}`"
                          class="flex items-center gap-1.5"
                        >
                          <span class="shrink-0" :class="planStatus[ps.status]?.color">{{ planStepLabel(ps, msg) }}</span>
                          <span>{{ ps.title }}</span>
                        </li>
                      </ul>
                    </div>

                    <div
                      v-if="msg.reasoningText"
                      class="max-h-24 overflow-y-auto whitespace-pre-wrap break-words rounded-xl border border-hairline/80 bg-white/80 px-2.5 py-1.5 text-[11px] leading-relaxed text-muted"
                    >
                      <span class="mr-1 font-medium text-ink-soft">思考：</span>{{ msg.reasoningText }}
                    </div>

                    <div v-if="msg.trace && msg.trace.length > 0" class="space-y-1">
                      <div
                        v-for="(step, idx) in msg.trace"
                        :key="`${msg.id}-live-${idx}`"
                        class="flex items-start gap-1.5 rounded-lg border border-hairline bg-white px-2.5 py-1.5 text-[11px]"
                      >
                        <Wrench :size="11" class="mt-0.5 flex-shrink-0 text-muted" />
                        <div class="min-w-0 flex-1">
                          <div class="flex items-center gap-1.5 font-mono text-[10px] text-ink">
                            <span>#{{ step.step }} {{ step.tool_name }}</span>
                            <span v-if="step.pending" class="text-accent-amber">执行中...</span>
                            <span v-else-if="step.policy_action === 'deny'" class="text-accent-amber">护栏拦截</span>
                            <span v-else-if="step.approval_status === 'rejected'" class="text-accent">人工拒绝</span>
                            <span v-else-if="step.cache_hit" class="text-accent-blue">缓存命中</span>
                            <span v-else-if="step.ok" class="text-accent-green">完成</span>
                            <span v-else class="text-accent">异常</span>
                            <span v-if="!step.pending && step.duration_ms" class="text-muted-soft">{{ step.duration_ms }}ms</span>
                          </div>
                          <p v-if="step.observation_summary" class="mt-0.5 text-[11px] text-muted">
                            {{ step.observation_summary }}
                          </p>
                        </div>
                      </div>
                    </div>

                    <!-- Token 级实时打字机输出 -->
                    <div
                      v-if="msg.streamedText"
                      class="whitespace-pre-wrap break-words pt-0.5 text-[13px] leading-relaxed text-ink"
                    >
                      <span>{{ msg.streamedText }}</span><span class="ml-0.5 inline-block h-3.5 w-[2px] translate-y-[2px] animate-pulse bg-ink"></span>
                    </div>
                  </div>

                  <!-- 暂停等待人机交互卡片 -->
                  <div v-else-if="msg.status === 'paused' && msg.interrupt" class="space-y-2.5">
                    <!-- 分支 1：需求不明确 · 主动追问提示卡 -->
                    <template v-if="msg.interrupt.kind === 'clarification' && msg.interrupt.clarification">
                      <div class="flex items-center justify-between gap-2">
                        <div class="flex items-center gap-1.5 text-[12px] font-semibold text-ink">
                          <Sparkles :size="14" class="text-accent" />
                          <span>需要补充你的偏好</span>
                        </div>
                        <span class="rounded-full border border-hairline bg-white px-2 py-0.5 text-[10px] text-muted">
                          等待选择
                        </span>
                      </div>
                      <p class="text-[12px] leading-snug text-ink-soft">
                        {{ msg.interrupt.clarification.question }}
                      </p>
                      <div class="flex items-center justify-end gap-2">
                        <button
                          type="button"
                          @click="submitClarification(false, msg)"
                          class="tactile-button rounded-full border border-hairline bg-white px-3 py-1.5 text-[11px] font-medium text-muted transition-colors hover:border-ink/30 hover:text-ink"
                        >
                          跳过，直接推荐
                        </button>
                        <button
                          type="button"
                          @click="reopenClarificationModal(msg)"
                          class="tactile-button rounded-full bg-ink px-3.5 py-1.5 text-[11px] font-semibold text-white transition-colors hover:bg-ink-soft"
                        >
                          打开选择弹窗
                        </button>
                      </div>
                    </template>

                    <!-- 分支 2：申请用户位置授权提示卡 -->
                    <template v-else-if="msg.interrupt.kind === 'location_request'">
                      <div class="flex items-center justify-between gap-2">
                        <div class="flex items-center gap-1.5 text-[12px] font-semibold text-ink">
                          <MapPin :size="14" class="text-accent-green" />
                          <span>申请获取你的位置</span>
                        </div>
                        <span class="rounded-full border border-hairline bg-white px-2 py-0.5 text-[10px] text-muted">
                          位置授权
                        </span>
                      </div>
                      <p class="text-[12px] leading-snug text-ink-soft">
                        {{ msg.interrupt.location_prompt?.reason || msg.interrupt.reason }}
                      </p>
                      <div class="flex items-center justify-end gap-2">
                        <button
                          type="button"
                          @click="declineLocationInterrupt(msg)"
                          class="tactile-button rounded-full border border-hairline bg-white px-3 py-1.5 text-[11px] font-medium text-muted transition-colors hover:border-ink/30 hover:text-ink"
                        >
                          暂不提供
                        </button>
                        <button
                          type="button"
                          @click="reopenLocationModal(msg)"
                          class="tactile-button rounded-full bg-ink px-3.5 py-1.5 text-[11px] font-semibold text-white transition-colors hover:bg-ink-soft"
                        >
                          打开定位弹窗
                        </button>
                      </div>
                    </template>

                    <!-- 分支 2.5：交互式 Plan 模式执行计划确认卡 -->
                    <template v-else-if="msg.interrupt.kind === 'plan_approval' && msg.interrupt.plan_approval">
                      <div class="flex items-center justify-between gap-2">
                        <div class="flex items-center gap-1.5 text-[12px] font-semibold text-ink">
                          <Sparkles :size="14" class="text-accent-blue" />
                          <span>{{ msg.interrupt.plan_approval.title || '执行计划确认' }}</span>
                        </div>
                        <span
                          class="rounded-full border px-2 py-0.5 text-[10px] font-medium"
                          :class="msg.interrupt.plan_approval.has_side_effects
                            ? 'border-accent-amber/30 bg-accent-amber/10 text-accent-amber'
                            : 'border-accent-blue/30 bg-accent-blue/10 text-accent-blue'"
                        >
                          {{ msg.interrupt.plan_approval.assigned_agent_label }}
                        </span>
                      </div>
                      <p class="text-[11px] leading-snug text-ink-soft">
                        {{ msg.interrupt.plan_approval.summary }}
                      </p>
                      <div
                        v-if="msg.interrupt.plan_approval.matched_skills?.length"
                        class="flex flex-wrap gap-1"
                      >
                        <span
                          v-for="sname in msg.interrupt.plan_approval.matched_skills"
                          :key="`${msg.id}-plan-sk-${sname}`"
                          class="rounded-full border border-accent-blue/25 bg-accent-blue/5 px-2 py-0.5 font-mono text-[10px] text-accent-blue"
                        >
                          #{{ sname }}
                        </span>
                      </div>
                      <ol class="space-y-1 rounded-xl border border-hairline bg-white p-2.5 text-[11px] text-ink-soft">
                        <li
                          v-for="st in msg.interrupt.plan_approval.steps"
                          :key="`${msg.id}-plan-st-${st.id}`"
                          class="flex items-start justify-between gap-2"
                        >
                          <div class="flex items-start gap-1.5">
                            <span class="mt-0.5 font-mono text-[10px] text-muted">{{ st.id }}.</span>
                            <span>{{ st.title }}</span>
                          </div>
                          <span
                            v-if="st.tool"
                            class="flex-shrink-0 rounded bg-surface-soft px-1.5 py-0.5 font-mono text-[9px] text-muted"
                          >
                            {{ st.tool }}
                          </span>
                        </li>
                      </ol>
                      <div class="space-y-1.5">
                        <input
                          v-model="planRevisionDraft"
                          type="text"
                          placeholder="如需调整计划，请输入修改意见（例：只要免费室内展）"
                          class="w-full rounded-xl border border-hairline bg-white px-2.5 py-1.5 text-[11px] text-ink outline-none focus:border-ink/30"
                        />
                        <div class="flex items-center justify-end gap-2">
                          <button
                            type="button"
                            @click="submitPlanDecision(msg, 'cancel_plan')"
                            class="tactile-button rounded-full border border-hairline bg-white px-3 py-1 text-[11px] font-medium text-muted hover:border-ink/30 hover:text-ink"
                          >
                            取消
                          </button>
                          <button
                            type="button"
                            :disabled="!planRevisionDraft.trim()"
                            @click="submitPlanDecision(msg, 'revise_plan')"
                            class="tactile-button rounded-full border border-ink/20 bg-white px-3 py-1 text-[11px] font-medium text-ink hover:bg-surface-soft disabled:cursor-not-allowed disabled:opacity-40"
                          >
                            修改计划
                          </button>
                          <button
                            type="button"
                            @click="submitPlanDecision(msg, 'approve_plan')"
                            class="tactile-button rounded-full bg-ink px-3.5 py-1 text-[11px] font-semibold text-white hover:bg-ink-soft"
                          >
                            批准并执行
                          </button>
                        </div>
                      </div>
                    </template>

                    <!-- 分支 3：原有受控写操作确认卡 -->
                    <template v-else>
                    <div class="flex items-center justify-between gap-2">
                      <div class="flex items-center gap-1.5 text-[12px] font-semibold text-ink">
                        <ShieldAlert :size="14" class="text-accent-amber" />
                        <span>需要人工确认（Loop 已暂停）</span>
                      </div>
                      <span
                        class="rounded-full border px-2 py-0.5 text-[10px] font-medium"
                        :class="msg.interrupt.risk_level === 'high'
                          ? 'border-accent/30 bg-accent-soft text-accent'
                          : 'border-accent-amber/30 bg-accent-amber/10 text-accent-amber'"
                      >
                        {{ msg.interrupt.risk_level === 'high' ? '高风险' : '受控操作' }}
                      </span>
                    </div>

                    <p class="text-[12px] leading-snug text-ink-soft">
                      {{ msg.interrupt.reason }}
                    </p>

                    <div class="space-y-2 rounded-xl border border-hairline bg-white p-2.5 text-[11px]">
                      <div class="flex items-center justify-between gap-2">
                        <span class="text-muted">待执行工具</span>
                        <span class="font-mono font-semibold text-ink">{{ msg.interrupt.tool_name }}</span>
                      </div>

                      <!-- 可编辑参数表单 -->
                      <template v-if="msg.interrupt.editable_fields.length > 0 && pendingEditArgs[msg.interrupt.run_id]">
                        <div
                          v-if="msg.interrupt.editable_fields.includes('city')"
                          class="flex items-center justify-between gap-2"
                        >
                          <label class="text-muted">目标城市</label>
                          <input
                            v-model="pendingEditArgs[msg.interrupt.run_id].city"
                            type="text"
                            class="w-28 rounded-lg border border-hairline bg-surface-soft px-2 py-1 text-right text-[11px] text-ink outline-none focus:border-ink/30"
                          />
                        </div>

                        <label
                          v-if="msg.interrupt.editable_fields.includes('dry_run')"
                          class="flex cursor-pointer items-center justify-between gap-2 select-none"
                        >
                          <span class="text-muted">仅试跑（dry_run，不对外推送）</span>
                          <input
                            v-model="pendingEditArgs[msg.interrupt.run_id].dry_run"
                            type="checkbox"
                            class="accent-ink"
                          />
                        </label>

                        <label
                          v-if="msg.interrupt.editable_fields.includes('refresh')"
                          class="flex cursor-pointer items-center justify-between gap-2 select-none"
                        >
                          <span class="text-muted">顺带刷新活动库（refresh）</span>
                          <input
                            v-model="pendingEditArgs[msg.interrupt.run_id].refresh"
                            type="checkbox"
                            class="accent-ink"
                          />
                        </label>
                      </template>
                      <div v-else class="break-all font-mono text-[10px] text-muted-soft">
                        参数：{{ formatArgs(msg.interrupt.tool_args) }}
                      </div>
                    </div>

                    <div class="flex items-center justify-end gap-2">
                      <button
                        type="button"
                        @click="handleInterruptDecision(msg, 'reject')"
                        class="tactile-button rounded-full border border-hairline bg-white px-3 py-1.5 text-[11px] font-medium text-muted transition-colors hover:border-ink/30 hover:text-ink"
                      >
                        拒绝执行
                      </button>
                      <button
                        type="button"
                        @click="handleInterruptDecision(msg, 'approve')"
                        class="tactile-button rounded-full bg-ink px-3.5 py-1.5 text-[11px] font-semibold text-white transition-colors hover:bg-ink-soft"
                      >
                        批准并继续
                      </button>
                    </div>
                    </template>
                  </div>

                  <!-- 已完成：可折叠 思考过程 / 执行计划 -->
                  <div
                    v-if="msg.status !== 'streaming' && (msg.reasoningText || (msg.executionPlan && msg.executionPlan.length > 0))"
                    class="border-b border-hairline pb-2"
                  >
                    <button
                      type="button"
                      @click="toggleReasoning(msg.id)"
                      class="inline-flex items-center gap-1.5 text-[11px] font-medium text-muted transition-colors hover:text-ink"
                    >
                      <Sparkles :size="11" />
                      <span>
                        思考过程
                        <template v-if="msg.reasoningMode === 'tot'"> · ToT 规划</template>
                        <template v-else-if="msg.reasoningMode === 'cot'"> · CoT 拆解</template>
                        <template v-if="msg.executionPlan && msg.executionPlan.length > 0">
                          · {{ planProgress(msg.executionPlan) }}
                        </template>
                      </span>
                      <ChevronDown
                        :size="12"
                        class="transition-transform"
                        :class="expandedReasoningIds[msg.id] ? 'rotate-180' : ''"
                      />
                    </button>

                    <div v-if="expandedReasoningIds[msg.id]" class="mt-2 space-y-2">
                      <ul
                        v-if="msg.executionPlan && msg.executionPlan.length > 0"
                        class="space-y-1 rounded-xl border border-hairline bg-white p-2 text-[11px] text-ink-soft"
                      >
                        <li
                          v-for="ps in msg.executionPlan"
                          :key="`${msg.id}-plan-${ps.id}`"
                          class="flex items-center gap-1.5"
                        >
                          <span class="shrink-0" :class="planStatus[ps.status]?.color">{{ planStepLabel(ps, msg) }}</span>
                          <span>{{ ps.title }}</span>
                        </li>
                      </ul>
                      <div
                        v-if="msg.reasoningText"
                        class="max-h-40 overflow-y-auto whitespace-pre-wrap break-words rounded-xl border border-hairline bg-white p-2 text-[11px] leading-relaxed text-muted"
                      >{{ msg.reasoningText }}</div>
                    </div>
                  </div>

                  <!-- 已完成：可折叠 ReAct 轨迹 -->
                  <div v-if="msg.status !== 'streaming' && msg.status !== 'paused' && msg.trace && msg.trace.length > 0" class="border-b border-hairline pb-2">
                    <button
                      type="button"
                      @click="toggleTrace(msg.id)"
                      class="inline-flex items-center gap-1.5 text-[11px] font-medium text-muted transition-colors hover:text-ink"
                    >
                      <Wrench :size="11" />
                      <span>ReAct 过程 · 调用了 {{ msg.trace.length }} 次工具</span>
                      <ChevronDown
                        :size="12"
                        class="transition-transform"
                        :class="expandedTraceIds[msg.id] ? 'rotate-180' : ''"
                      />
                    </button>

                    <div v-if="expandedTraceIds[msg.id]" class="mt-2 space-y-1.5">
                      <div
                        v-for="(step, idx) in msg.trace"
                        :key="`${msg.id}-trace-${idx}`"
                        class="rounded-xl border border-hairline bg-white p-2 text-[11px]"
                      >
                        <div class="flex items-center justify-between gap-2">
                          <span class="font-mono text-[10px] font-semibold text-ink">
                            Step {{ step.step }} · {{ step.tool_name }}
                          </span>
                          <div class="flex items-center gap-1 text-[10px]">
                            <span
                              v-if="step.policy_action === 'deny'"
                              class="rounded bg-accent-amber/10 px-1.5 py-0.5 text-accent-amber"
                            >
                              护栏拦截
                            </span>
                            <span
                              v-else-if="step.approval_status === 'approved' || step.approval_status === 'edited'"
                              class="rounded bg-accent-green/10 px-1.5 py-0.5 text-accent-green"
                            >
                              {{ step.approval_status === 'edited' ? '改参批准' : '人工批准' }}
                            </span>
                            <span
                              v-else-if="step.approval_status === 'rejected'"
                              class="rounded bg-accent-soft px-1.5 py-0.5 text-accent"
                            >
                              人工拒绝
                            </span>
                            <span
                              v-if="step.cache_hit"
                              class="rounded bg-accent-blue/10 px-1.5 py-0.5 text-accent-blue"
                            >
                              缓存命中
                            </span>
                            <span
                              v-if="step.replayed"
                              class="rounded bg-surface-soft px-1.5 py-0.5 text-muted"
                            >
                              幂等回放
                            </span>
                            <span
                              v-if="step.error_code"
                              class="rounded bg-accent-soft px-1.5 py-0.5 font-mono text-accent"
                            >
                              {{ step.error_code }}
                            </span>
                            <span
                              v-if="step.duration_ms"
                              class="font-mono text-muted-soft"
                            >
                              {{ step.duration_ms }}ms
                            </span>
                            <span :class="step.ok ? 'text-accent-green' : 'text-accent'">
                              {{ step.ok ? '成功' : '未执行/异常' }}
                            </span>
                          </div>
                        </div>
                        <p v-if="step.thought" class="mt-1 text-[11px] text-muted">
                          思考：{{ step.thought }}
                        </p>
                        <p class="mt-1 break-all font-mono text-[10px] text-muted-soft">
                          入参：{{ formatArgs(step.tool_args) }}
                        </p>
                        <p v-if="step.observation_summary" class="mt-0.5 text-[11px] text-ink-soft">
                          观察：{{ step.observation_summary }}
                        </p>
                      </div>
                    </div>
                  </div>

                  <!-- 策略护栏提示标签 -->
                  <div
                    v-if="msg.status !== 'streaming' && (msg.activeAgentLabel || (msg.matchedSkills && msg.matchedSkills.length > 0))"
                    class="flex flex-wrap items-center gap-1 text-[10px]"
                  >
                    <span
                      v-if="msg.activeAgentLabel"
                      class="inline-flex items-center gap-1 rounded-full border border-hairline bg-white px-2 py-0.5 font-medium text-ink-soft"
                    >
                      <Bot :size="10" class="text-accent-blue" />
                      <span>{{ msg.activeAgentLabel }}</span>
                      <span v-if="msg.handoffHistory && msg.handoffHistory.length > 0" class="text-muted-soft">
                        · 交接 {{ msg.handoffHistory.length }} 次
                      </span>
                    </span>
                    <span
                      v-for="sk in (msg.matchedSkills || [])"
                      :key="`${msg.id}-done-sk-${sk.name}`"
                      class="rounded-full border border-accent-blue/25 bg-accent-blue/5 px-2 py-0.5 font-mono text-accent-blue"
                    >
                      #{{ sk.name }}
                    </span>
                  </div>

                  <div
                    v-if="msg.status !== 'streaming' && msg.guardrails && msg.guardrails.length > 0"
                    class="flex flex-wrap gap-1"
                  >
                    <span
                      v-for="(g, gi) in msg.guardrails"
                      :key="`${msg.id}-guard-${gi}`"
                      class="inline-flex items-center gap-1 rounded-full border border-accent-amber/30 bg-accent-amber/10 px-2 py-0.5 text-[10px] text-accent-amber"
                    >
                      <ShieldCheck :size="10" />
                      <span>护栏（{{ g.stage }}）：{{ g.reason }}</span>
                    </span>
                  </div>

                  <!-- 结构化正文与卡片 -->
                  <template v-if="msg.structured">
                    <div class="whitespace-pre-wrap break-words text-[13px] text-ink">
                      {{ msg.structured.summary }}
                    </div>

                    <div
                      v-if="msg.structured.weather_tip"
                      class="flex items-start gap-1.5 rounded-xl border border-hairline bg-white px-2.5 py-2 text-[11px] text-ink-soft"
                    >
                      <CloudSun :size="13" class="mt-0.5 flex-shrink-0 text-accent-blue" />
                      <span>{{ msg.structured.weather_tip }}</span>
                    </div>

                    <!-- ToT 多路径路线对比卡片 -->
                    <div
                      v-if="msg.totPlan && msg.totPlan.best_branch"
                      class="space-y-2 rounded-xl border border-hairline bg-white p-2.5 text-[11px]"
                    >
                      <div class="flex flex-wrap items-center justify-between gap-2">
                        <span class="font-semibold text-ink">
                          ToT 最优路线 · {{ msg.totPlan.best_branch.label }}
                        </span>
                        <span class="rounded-full bg-accent-green/10 px-2 py-0.5 font-mono text-[10px] font-semibold text-accent-green">
                          {{ msg.totPlan.best_branch.total_score }} 分
                        </span>
                      </div>
                      <div v-if="msg.totPlan.best_branch.slots?.length" class="space-y-1">
                        <div
                          v-for="(slot, si) in msg.totPlan.best_branch.slots"
                          :key="`${msg.id}-tot-slot-${si}`"
                          class="flex items-center justify-between gap-2 rounded-lg bg-surface-soft px-2 py-1"
                        >
                          <div class="min-w-0 flex-1">
                            <span class="mr-1.5 font-mono text-[10px] text-muted">{{ slot.slot }}</span>
                            <span class="font-medium text-ink">{{ slot.name }}</span>
                          </div>
                          <div class="flex flex-shrink-0 items-center gap-1.5 text-[10px] text-muted">
                            <span>{{ slot.district || slot.price }}</span>
                            <button
                              type="button"
                              @click="locateRecInList({ name: slot.name, district: slot.district, venue: slot.venue })"
                              title="在活动列表中定位"
                              class="rounded p-0.5 text-muted hover:bg-white hover:text-ink"
                            >
                              <Search :size="10" />
                            </button>
                            <a
                              v-if="buildAmapSearchUrl(city || '北京', slot.venue || slot.name)"
                              :href="buildAmapSearchUrl(city || '北京', slot.venue || slot.name)"
                              target="_blank"
                              rel="noopener noreferrer"
                              title="高德地图导航"
                              class="rounded p-0.5 text-accent-blue hover:bg-white"
                            >
                              <Navigation :size="10" />
                            </a>
                          </div>
                        </div>
                      </div>
                      <div
                        v-if="msg.totPlan.alternatives && msg.totPlan.alternatives.length > 0"
                        class="space-y-1 border-t border-hairline/70 pt-1.5"
                      >
                        <div
                          v-for="(alt, ai) in msg.totPlan.alternatives"
                          :key="`${msg.id}-tot-alt-${ai}`"
                          class="flex flex-wrap items-center justify-between gap-1.5 text-[10px]"
                        >
                          <div class="flex items-center gap-1.5 text-muted">
                            <span
                              class="rounded px-1.5 py-0.5 font-medium"
                              :class="alt.status === 'pruned' ? 'bg-accent-soft text-accent' : 'bg-surface-soft text-muted'"
                            >
                              {{ alt.status === 'pruned' ? '已剪枝' : '备选' }}
                            </span>
                            <span class="text-ink-soft">{{ alt.label }}</span>
                            <span class="font-mono text-muted-soft">{{ alt.total_score }}分</span>
                          </div>
                          <span class="truncate text-muted-soft">{{ alt.reason }}</span>
                        </div>
                      </div>
                    </div>

                    <div
                      v-if="msg.structured.recommendations && msg.structured.recommendations.length > 0"
                      class="space-y-2"
                    >
                      <div
                        v-for="(item, idx) in msg.structured.recommendations"
                        :key="`${msg.id}-rec-${idx}`"
                        class="rounded-xl border border-hairline bg-white p-2.5"
                      >
                        <div class="flex items-start justify-between gap-2">
                          <a
                            v-if="item.url"
                            :href="item.url"
                            target="_blank"
                            rel="noopener noreferrer"
                            class="inline-flex items-center gap-1 text-[12px] font-semibold text-ink hover:underline"
                          >
                            <span>{{ item.name }}</span>
                            <ExternalLink :size="11" class="flex-shrink-0 text-muted" />
                          </a>
                          <span v-else class="text-[12px] font-semibold text-ink">{{ item.name }}</span>

                          <span v-if="item.price" class="flex-shrink-0 text-[11px] font-semibold text-accent">
                            {{ item.price }}
                          </span>
                        </div>

                        <div class="mt-1 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[11px] text-muted">
                          <span v-if="item.date" class="font-mono text-[10px]">{{ item.date }}</span>
                          <span v-if="item.district" class="inline-flex items-center gap-0.5">
                            <MapPin :size="10" />
                            <span>{{ item.district }}</span>
                          </span>
                          <span v-if="item.venue" class="truncate">{{ item.venue }}</span>
                        </div>

                        <p v-if="item.reason" class="mt-1.5 text-[11px] leading-snug text-ink-soft">
                          {{ item.reason }}
                        </p>

                        <div class="mt-2 flex flex-wrap items-center gap-1.5 border-t border-hairline/70 pt-2 text-[10px]">
                          <button
                            type="button"
                            @click="locateRecInList(item)"
                            class="inline-flex items-center gap-1 rounded-md border border-hairline bg-surface-soft px-2 py-0.5 text-ink-soft transition-colors hover:border-ink/30 hover:bg-white hover:text-ink"
                          >
                            <Search :size="10" />
                            <span>在列表查看</span>
                          </button>
                          <a
                            v-if="buildAmapSearchUrl(city || '北京', item.venue || item.name)"
                            :href="buildAmapSearchUrl(city || '北京', item.venue || item.name)"
                            target="_blank"
                            rel="noopener noreferrer"
                            class="inline-flex items-center gap-1 rounded-md border border-hairline bg-surface-soft px-2 py-0.5 text-accent-blue transition-colors hover:border-accent-blue/40 hover:bg-accent-blue/5"
                          >
                            <Navigation :size="10" />
                            <span>高德导航</span>
                          </a>
                          <button
                            type="button"
                            @click="toggleRecWant(item)"
                            class="inline-flex items-center gap-1 rounded-md border px-2 py-0.5 transition-colors"
                            :class="isRecWanted(item)
                              ? 'border-accent-amber/40 bg-accent-amber/10 font-medium text-accent-amber'
                              : 'border-hairline bg-surface-soft text-muted hover:border-ink/30 hover:bg-white hover:text-ink'"
                          >
                            <Star :size="10" />
                            <span>{{ isRecWanted(item) ? '已想去' : '想去' }}</span>
                          </button>
                        </div>
                      </div>
                    </div>
                  </template>

                  <!-- 非结构化兜底或异常提示 -->
                  <div
                    v-else-if="msg.status !== 'streaming' && msg.status !== 'paused'"
                    class="whitespace-pre-wrap break-words"
                    :class="msg.status === 'error' ? 'text-accent' : ''"
                  >{{ msg.content }}</div>
                </div>

                <!-- 推荐追问芯片 -->
                <div
                  v-if="msg.status === 'done' && msg.structured?.follow_up_questions?.length && !generating && !hasPausedInterrupt"
                  class="mt-2 flex flex-wrap gap-1.5"
                >
                  <button
                    v-for="q in msg.structured.follow_up_questions"
                    :key="q"
                    type="button"
                    @click="submitQuestion(q)"
                    class="tactile-button rounded-full border border-hairline bg-white px-2.5 py-1 text-[11px] text-muted transition-colors hover:border-ink/30 hover:text-ink"
                  >
                    {{ q }}
                  </button>
                </div>

                <!-- 助手消息底栏 -->
                <div
                  v-if="msg.status !== 'streaming' && msg.status !== 'paused'"
                  class="mt-1 flex flex-wrap items-center gap-2 px-1 text-[10px] text-muted-soft"
                >
                  <span>{{ formatTime(msg.createdAt) }}</span>
                  <span v-if="msg.status === 'stopped'" class="text-accent-amber">已停止</span>
                  <span v-if="formatStopTag(msg.stopReason)" class="text-accent-amber">
                    {{ formatStopTag(msg.stopReason) }}
                  </span>
                  <span v-if="formatMetrics(msg)" class="font-mono">
                    {{ formatMetrics(msg) }}
                  </span>
                  <button
                    v-if="msg.content || msg.structured"
                    type="button"
                    @click="copyMessage(msg)"
                    class="inline-flex items-center gap-1 rounded px-1 py-0.5 text-muted-soft transition-colors hover:bg-surface-soft hover:text-ink"
                  >
                    <Check v-if="copiedId === msg.id" :size="10" class="text-accent-green" />
                    <Copy v-else :size="10" />
                    <span :class="copiedId === msg.id ? 'text-accent-green' : ''">
                      {{ copiedId === msg.id ? '已复制' : '复制' }}
                    </span>
                  </button>
                </div>
              </div>
            </div>
          </template>
        </div>

        <!-- 底部输入区 -->
        <footer class="relative flex-shrink-0 border-t border-hairline bg-white p-3">
          <!-- Slash 指令自动补全浮层 -->
          <div
            v-if="slashMenuOpen"
            role="listbox"
            aria-label="快捷指令"
            class="absolute bottom-full left-3 right-3 z-20 mb-1.5 overflow-hidden rounded-xl border border-hairline bg-white shadow-xl"
          >
            <div class="border-b border-hairline/70 bg-surface-soft px-3 py-1.5 text-[10px] font-medium text-muted">
              快捷指令 · ↑↓ 选择 · Enter/Tab 确认 · Esc 收起
            </div>
            <div class="max-h-52 overflow-y-auto py-1">
              <button
                v-for="(item, sIdx) in filteredSlashCommands"
                :key="item.cmd"
                type="button"
                role="option"
                :aria-selected="sIdx === slashActiveIdx"
                @mouseenter="slashActiveIdx = sIdx"
                @mousedown.prevent="applySlashCommand(item.cmd)"
                class="flex w-full items-center justify-between gap-2 px-3 py-2 text-left transition-colors"
                :class="sIdx === slashActiveIdx ? 'bg-surface-soft text-ink' : 'text-ink-soft hover:bg-surface-soft/60'"
              >
                <div class="min-w-0 flex-1">
                  <div class="flex items-center gap-1.5">
                    <span class="rounded bg-ink/5 px-1.5 py-0.5 font-mono text-[11px] font-semibold text-ink">
                      {{ item.cmd }}
                    </span>
                    <span class="text-[11px] font-medium text-ink-soft">{{ item.title }}</span>
                  </div>
                  <p class="mt-0.5 truncate text-[10px] text-muted">{{ item.description }}</p>
                </div>
                <span
                  v-if="item.kind === 'skill'"
                  class="flex-shrink-0 rounded-full border border-accent-blue/25 bg-accent-blue/5 px-1.5 py-0.5 text-[9px] text-accent-blue"
                >
                  Skill
                </span>
              </button>
            </div>
          </div>

          <!-- 状态条（仅开启常驻 Plan 模式或有操作提示时显示） -->
          <div v-if="planMode || slashToast" class="mb-1.5 flex items-center justify-between gap-2 px-0.5">
            <div v-if="planMode" class="inline-flex items-center gap-1.5 rounded-full border border-accent-blue/35 bg-accent-blue/10 px-2 py-0.5 text-[10px] font-medium text-accent-blue">
              <span class="h-1.5 w-1.5 rounded-full bg-accent-blue"></span>
              <span>Plan 模式已开启（先确认计划再执行）</span>
              <button
                type="button"
                @click="planMode = false"
                title="关闭 Plan 模式"
                aria-label="关闭 Plan 模式"
                class="ml-0.5 rounded-full hover:text-ink"
              >
                <X :size="10" />
              </button>
            </div>
            <span v-else></span>
            <span v-if="slashToast" class="text-[10px] font-medium text-accent-green">
              {{ slashToast }}
            </span>
          </div>

          <div class="flex items-end gap-2 rounded-xl border border-hairline bg-surface-soft px-3 py-2 transition-colors focus-within:border-ink/30 focus-within:bg-white">
            <textarea
              ref="inputRef"
              v-model="draft"
              rows="1"
              :disabled="hasPausedInterrupt"
              :placeholder="hasPausedInterrupt ? '请先完成上方的人工确认操作...' : '输入问题，或输入 / 呼出 /plan、/clear 等指令...'"
              aria-label="输入 Agent 问题"
              @input="autoResizeInput"
              @compositionstart="isComposing = true"
              @compositionend="isComposing = false"
              @keydown="onInputKeydown"
              class="max-h-[100px] min-h-[22px] w-full flex-1 resize-none bg-transparent text-[13px] leading-[22px] text-ink outline-none placeholder:text-muted-soft disabled:cursor-not-allowed disabled:opacity-60"
            ></textarea>

            <button
              v-if="generating"
              type="button"
              @click="stopGeneration"
              title="停止生成"
              aria-label="停止生成"
              class="tactile-button flex h-7 w-7 flex-shrink-0 items-center justify-center rounded-full bg-ink text-white transition-colors hover:bg-ink-soft"
            >
              <Square :size="11" class="fill-current" />
            </button>
            <button
              v-else
              type="button"
              @click="submitQuestion()"
              :disabled="!draft.trim() || hasPausedInterrupt"
              title="发送"
              aria-label="发送问题"
              class="tactile-button flex h-7 w-7 flex-shrink-0 items-center justify-center rounded-full bg-ink text-white transition-colors hover:bg-ink-soft disabled:cursor-not-allowed disabled:opacity-35"
            >
              <ArrowUp :size="14" />
            </button>
          </div>

          <div class="mt-1.5 flex items-center justify-between gap-2 whitespace-nowrap px-0.5 text-[10px] text-muted-soft">
            <span class="flex-shrink-0">输入 / 呼出指令 · Enter 发送</span>
            <span class="truncate">{{ agentOnline ? `${engineLabel} · 护栏与断点恢复` : 'Python 服务未连接' }}</span>
          </div>
        </footer>

        <!-- 弹窗 A：主动追问补充需求弹窗 -->
        <div
          v-if="clarificationModalOpen && activeClarificationMsg?.interrupt?.clarification"
          role="dialog"
          aria-modal="true"
          aria-label="补充你的周末偏好"
          class="absolute inset-0 z-20 flex items-center justify-center bg-ink/35 p-4 backdrop-blur-[1px]"
        >
          <div class="flex max-h-full w-full max-w-[360px] flex-col overflow-hidden rounded-2xl border border-hairline bg-white shadow-2xl">
            <div class="flex items-center justify-between border-b border-hairline bg-surface-soft px-4 py-3">
              <div class="flex items-center gap-1.5 text-[13px] font-semibold text-ink">
                <Sparkles :size="14" class="text-accent" />
                <span>补充你的周末偏好</span>
              </div>
              <button
                type="button"
                @click="clarificationModalOpen = false"
                title="暂时收起"
                aria-label="暂时收起弹窗"
                class="rounded-lg p-1 text-muted transition-colors hover:bg-white hover:text-ink"
              >
                <X :size="14" />
              </button>
            </div>

            <div class="space-y-3 overflow-y-auto p-4">
              <div>
                <p class="text-[13px] font-medium leading-snug text-ink">
                  {{ activeClarificationMsg.interrupt.clarification.question }}
                </p>
                <p
                  v-if="activeClarificationMsg.interrupt.clarification.reason"
                  class="mt-1 text-[11px] leading-relaxed text-muted"
                >
                  {{ activeClarificationMsg.interrupt.clarification.reason }}
                </p>
              </div>

              <div
                v-if="activeClarificationMsg.interrupt.clarification.options?.length"
                class="space-y-1.5"
              >
                <p class="text-[11px] text-muted-soft">
                  {{ activeClarificationMsg.interrupt.clarification.allow_multiple ? '可多选快捷选项' : '请选择一个方向' }}
                </p>
                <button
                  v-for="(opt, oIdx) in activeClarificationMsg.interrupt.clarification.options"
                  :key="`clar-opt-${oIdx}`"
                  type="button"
                  @click="toggleClarOption(opt.value || opt.label, Boolean(activeClarificationMsg.interrupt?.clarification?.allow_multiple))"
                  class="flex w-full items-start gap-2.5 rounded-xl border px-3 py-2 text-left transition-colors"
                  :class="clarSelectedOptions.includes(opt.value || opt.label)
                    ? 'border-ink bg-surface-soft'
                    : 'border-hairline bg-white hover:border-ink/30'"
                >
                  <span
                    class="mt-0.5 flex h-4 w-4 flex-shrink-0 items-center justify-center border text-[10px]"
                    :class="[
                      activeClarificationMsg.interrupt.clarification.allow_multiple ? 'rounded' : 'rounded-full',
                      clarSelectedOptions.includes(opt.value || opt.label)
                        ? 'border-ink bg-ink text-white'
                        : 'border-hairline bg-white text-transparent',
                    ]"
                  >
                    <Check :size="10" />
                  </span>
                  <span class="min-w-0 flex-1">
                    <span class="block text-[12px] font-medium text-ink">{{ opt.label }}</span>
                    <span v-if="opt.description" class="mt-0.5 block text-[11px] text-muted">
                      {{ opt.description }}
                    </span>
                  </span>
                </button>
              </div>

              <div v-if="activeClarificationMsg.interrupt.clarification.allow_custom_input !== false" class="space-y-1">
                <label class="block text-[11px] font-medium text-muted">自由输入补充（可选）</label>
                <textarea
                  v-model="clarCustomInput"
                  rows="2"
                  :placeholder="activeClarificationMsg.interrupt.clarification.input_placeholder || '或直接输入你的具体想法...'"
                  class="w-full resize-none rounded-xl border border-hairline bg-surface-soft px-3 py-2 text-[12px] text-ink outline-none transition-colors focus:border-ink/30 focus:bg-white"
                ></textarea>
              </div>
            </div>

            <div class="flex items-center justify-end gap-2 border-t border-hairline bg-surface-soft px-4 py-3">
              <button
                type="button"
                @click="submitClarification(false)"
                class="tactile-button rounded-full border border-hairline bg-white px-3 py-1.5 text-[11px] font-medium text-muted transition-colors hover:border-ink/30 hover:text-ink"
              >
                跳过，直接推荐
              </button>
              <button
                type="button"
                :disabled="!canSubmitClarification"
                @click="submitClarification(true)"
                class="tactile-button rounded-full bg-ink px-3.5 py-1.5 text-[11px] font-semibold text-white transition-colors hover:bg-ink-soft disabled:cursor-not-allowed disabled:opacity-40"
              >
                确认并继续
              </button>
            </div>
          </div>
        </div>

        <!-- 弹窗 B：申请获取用户位置弹窗 -->
        <div
          v-if="locationModalOpen"
          role="dialog"
          aria-modal="true"
          aria-label="申请获取你的位置"
          class="absolute inset-0 z-20 flex items-center justify-center bg-ink/35 p-4 backdrop-blur-[1px]"
        >
          <div class="flex max-h-full w-full max-w-[360px] flex-col overflow-hidden rounded-2xl border border-hairline bg-white shadow-2xl">
            <div class="flex items-center justify-between border-b border-hairline bg-surface-soft px-4 py-3">
              <div class="flex items-center gap-1.5 text-[13px] font-semibold text-ink">
                <MapPin :size="14" class="text-accent-green" />
                <span>申请获取你的位置</span>
              </div>
              <button
                type="button"
                @click="closeLocationModal"
                title="暂时收起"
                aria-label="关闭位置弹窗"
                class="rounded-lg p-1 text-muted transition-colors hover:bg-white hover:text-ink"
              >
                <X :size="14" />
              </button>
            </div>

            <div class="space-y-3 overflow-y-auto p-4">
              <div class="rounded-xl border border-hairline bg-surface-soft p-2.5 text-[11px] leading-relaxed text-ink-soft">
                {{ activeLocationMsg?.interrupt?.location_prompt?.reason || activeLocationMsg?.interrupt?.reason || '授权所在城区或商圈后，可为你优先匹配离你最近的活动并编排同区顺路行程（仅使用城区级位置，不保存精确门牌号）。' }}
              </div>

              <div>
                <button
                  type="button"
                  :disabled="locating"
                  @click="requestBrowserGeolocation"
                  class="tactile-button flex w-full items-center justify-center gap-2 rounded-xl border border-ink/15 bg-ink px-3 py-2 text-[12px] font-medium text-white transition-colors hover:bg-ink-soft disabled:cursor-wait disabled:opacity-60"
                >
                  <Navigation :size="13" :class="locating ? 'animate-pulse' : ''" />
                  <span>{{ locating ? '正在请求浏览器定位...' : '授权浏览器自动定位' }}</span>
                </button>
                <p v-if="locError" class="mt-1.5 text-[11px] leading-snug text-accent-amber">
                  {{ locError }}
                </p>
              </div>

              <div v-if="locationSuggestedDistricts.length > 0" class="space-y-1.5">
                <p class="text-[11px] font-medium text-muted">
                  或直接选择 {{ locationModalCity }} 所在城区
                </p>
                <div class="flex flex-wrap gap-1.5">
                  <button
                    v-for="dist in locationSuggestedDistricts"
                    :key="`loc-dist-${dist}`"
                    type="button"
                    @click="selectDistrictChip(dist)"
                    class="rounded-full border px-2.5 py-1 text-[11px] transition-colors"
                    :class="locSelectedDistrict === dist
                      ? 'border-ink bg-ink font-medium text-white'
                      : 'border-hairline bg-white text-ink-soft hover:border-ink/30 hover:text-ink'"
                  >
                    {{ dist }}
                  </button>
                </div>
              </div>

              <div class="space-y-1">
                <label class="block text-[11px] font-medium text-muted">
                  或手动输入商圈 / 地标（支持自动识别所属城区）
                </label>
                <input
                  v-model="locCustomArea"
                  type="text"
                  placeholder="例如：望京、中关村、三里屯、五道口..."
                  class="w-full rounded-xl border border-hairline bg-surface-soft px-3 py-2 text-[12px] text-ink outline-none transition-colors focus:border-ink/30 focus:bg-white"
                />
              </div>

              <label class="flex cursor-pointer items-center gap-2 text-[11px] text-muted select-none">
                <input v-model="locRemember" type="checkbox" class="accent-ink" />
                <span>记住我的位置（后续提问自动带入）</span>
              </label>
            </div>

            <div class="flex items-center justify-between gap-2 border-t border-hairline bg-surface-soft px-4 py-3">
              <div>
                <button
                  v-if="!activeLocationMsg && activeCityLocation"
                  type="button"
                  @click="clearManualLocation"
                  class="text-[11px] font-medium text-accent hover:underline"
                >
                  清除已设位置
                </button>
              </div>
              <div class="flex items-center gap-2">
                <button
                  type="button"
                  @click="activeLocationMsg ? declineLocationInterrupt() : closeLocationModal()"
                  class="tactile-button rounded-full border border-hairline bg-white px-3 py-1.5 text-[11px] font-medium text-muted transition-colors hover:border-ink/30 hover:text-ink"
                >
                  {{ activeLocationMsg ? '暂不提供，全城推荐' : '取消' }}
                </button>
                <button
                  type="button"
                  :disabled="!canConfirmManualLocation || locating"
                  @click="confirmLocationSelection"
                  class="tactile-button rounded-full bg-ink px-3.5 py-1.5 text-[11px] font-semibold text-white transition-colors hover:bg-ink-soft disabled:cursor-not-allowed disabled:opacity-40"
                >
                  {{ activeLocationMsg ? '使用该位置继续' : '保存位置' }}
                </button>
              </div>
            </div>
          </div>
        </div>
      </section>
    </Transition>

    <AgentMemoryModal
      :open="memoryModalOpen"
      :user-id="agentUserId"
      :city="city || '北京'"
      @close="memoryModalOpen = false"
    />

    <!-- 右下角触发按钮 -->
    <button
      type="button"
      @click="toggleOpen"
      :aria-expanded="open"
      :aria-label="open ? '收起 Agent 问答弹窗' : '打开 Agent 问答助手'"
      class="tactile-button inline-flex items-center gap-2 rounded-full border border-ink/10 bg-ink px-4 py-2.5 text-[13px] font-medium text-white shadow-lg transition-colors hover:bg-ink-soft"
    >
      <X v-if="open" :size="15" />
      <Sparkles v-else :size="15" />
      <span>{{ open ? '收起助手' : '问 Agent' }}</span>
      <span
        v-if="!open"
        class="h-1.5 w-1.5 rounded-full"
        :class="agentOnline ? 'bg-accent-green' : 'bg-accent-amber'"
        :title="agentOnline ? `${engineLabel} 已就绪` : 'Agent 服务未连接'"
      ></span>
    </button>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, watch, nextTick, onMounted, onUnmounted } from 'vue'
import {
  ArrowUp,
  Bot,
  Brain,
  Check,
  ChevronDown,
  CloudSun,
  Copy,
  ExternalLink,
  MapPin,
  Maximize2,
  Minimize2,
  Navigation,
  RotateCcw,
  Search,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  Square,
  Star,
  Wrench,
  X,
} from 'lucide-vue-next'
import AgentMemoryModal from './AgentMemoryModal.vue'
import { copyTextSafe } from '../api/client'
import {
  AGENT_LOCATION_EVENT,
  RADAR_LOCATE_EVENT,
  currentEventFeedback,
  eventStateKey,
  radarUserStateKey,
  RADAR_USER_STATES_CHANGED,
  buildAmapSearchUrl,
  clearSavedAgentLocation,
  fetchAgentSkills,
  formatStructuredAnswerForCopy,
  getAgentHealth,
  getAgentRunState,
  getCityDistricts,
  getOrCreateAgentUserId,
  loadSavedAgentLocation,
  resolveAgentLocation,
  resumeAgentReply,
  saveAgentLocation,
  streamAgentReply,
  type AgentHealthResponse,
  type AgentMessage,
  type AgentPlanStep,
  type AgentSkillSummary,
  type AgentStreamCallbacks,
  type AgentUserLocation,
} from '../api/agent'

const props = defineProps<{
  city: string
  activeTab?: string
}>()

const open = ref(false)
const expanded = ref(false)
const draft = ref('')
const isComposing = ref(false)
const generating = ref(false)
const messages = ref<AgentMessage[]>(loadPersistedMessages())
const copiedId = ref('')
const expandedTraceIds = ref<Record<string, boolean>>({})
const expandedReasoningIds = ref<Record<string, boolean>>({})
const pendingEditArgs = ref<Record<string, Record<string, any>>>({})
const agentHealth = ref<AgentHealthResponse | null>(null)
const agentUserId = getOrCreateAgentUserId()
const RADAR_USER_STATE_KEY = radarUserStateKey(agentUserId)
const memoryModalOpen = ref(false)
const userStatesSnapshot = ref<Record<string, string>>(readUserStatesSnapshot())

function readUserStatesSnapshot(): Record<string, string> {
  try {
    const raw = window.localStorage.getItem(RADAR_USER_STATE_KEY)
    const parsed = raw ? JSON.parse(raw) : null
    return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? parsed : {}
  } catch {
    return {}
  }
}

function syncUserStatesSnapshot() {
  userStatesSnapshot.value = readUserStatesSnapshot()
}

function feedbackContext() {
  const city = props.city || '北京'
  const userId = getOrCreateAgentUserId()
  if (userId !== agentUserId) return { city, userId }
  return { city, userId, eventFeedback: currentEventFeedback(city, readUserStatesSnapshot()) }
}

type RecMarkItem = { name: string; date?: string; event_id?: number | null }

function recStateKey(item: RecMarkItem, states: Record<string, string>) {
  const date = (item.date || '').split('~')[0].trim()
  return eventStateKey(props.city || '北京', item.event_id, item.name, date, states)
}

function isRecWanted(item: RecMarkItem): boolean {
  const states = userStatesSnapshot.value
  return states[recStateKey(item, states)] === 'want'
}

function locateRecInList(item: { name: string; district?: string; venue?: string }) {
  const name = String(item.name || '').trim()
  if (!name) return
  window.dispatchEvent(
    new CustomEvent(RADAR_LOCATE_EVENT, {
      detail: { name, city: props.city || '北京' },
    })
  )
}

function toggleRecWant(item: RecMarkItem) {
  const next = readUserStatesSnapshot()
  const key = recStateKey(item, next)
  if (next[key] === 'want') delete next[key]
  else next[key] = 'want'
  try {
    window.localStorage.setItem(RADAR_USER_STATE_KEY, JSON.stringify(next))
  } catch {
    return
  }
  window.dispatchEvent(new CustomEvent(RADAR_USER_STATES_CHANGED))
}

const planMode = ref(false)
const planRevisionDraft = ref('')
const availableSkills = ref<AgentSkillSummary[]>([])
const slashActiveIdx = ref(0)
const slashDismissed = ref(false)
const slashToast = ref('')
let slashToastTimer: number | null = null

interface SlashCommandItem {
  cmd: string
  title: string
  description: string
  kind: 'builtin' | 'skill'
}

const slashCommands = computed<SlashCommandItem[]>(() => {
  const builtins: SlashCommandItem[] = [
    {
      cmd: '/plan',
      title: '计划模式',
      description: '输入 /plan 你的需求（单次）或单独 /plan 回车切换常驻模式',
      kind: 'builtin',
    },
    {
      cmd: '/clear',
      title: '清空上下文',
      description: '清空当前对话历史与本地会话上下文，开启全新话题',
      kind: 'builtin',
    },
  ]
  const skillItems: SlashCommandItem[] = availableSkills.value
    .filter((s) => s.enabled !== false && s.name)
    .map((s) => ({
      cmd: `/${s.name}`,
      title: s.title || s.name,
      description: s.description || '动态加载技能 SOP',
      kind: 'skill',
    }))
  return [...builtins, ...skillItems]
})

const slashQuery = computed<string | null>(() => {
  if (hasPausedInterrupt.value || generating.value || slashDismissed.value) return null
  const m = draft.value.match(/^\/([a-zA-Z0-9_-]*)$/)
  return m ? m[1].toLowerCase() : null
})

const filteredSlashCommands = computed<SlashCommandItem[]>(() => {
  const q = slashQuery.value
  if (q === null) return []
  if (!q) return slashCommands.value
  return slashCommands.value.filter(
    (item) =>
      item.cmd.toLowerCase().includes(`/${q}`) ||
      item.title.toLowerCase().includes(q)
  )
})

const slashMenuOpen = computed(
  () => slashQuery.value !== null && filteredSlashCommands.value.length > 0
)

watch(draft, () => {
  slashDismissed.value = false
  slashActiveIdx.value = 0
})

function showSlashToast(msg: string) {
  slashToast.value = msg
  if (slashToastTimer !== null) window.clearTimeout(slashToastTimer)
  slashToastTimer = window.setTimeout(() => {
    slashToast.value = ''
  }, 2400)
}

async function loadAvailableSkills() {
  try {
    availableSkills.value = await fetchAgentSkills()
  } catch {
    availableSkills.value = []
  }
}

async function applySlashCommand(cmd: string) {
  const low = cmd.toLowerCase()
  if (low === '/clear') {
    draft.value = ''
    resetConversation()
    showSlashToast('已清空当前上下文')
    await nextTick()
    autoResizeInput()
    inputRef.value?.focus()
    return
  }
  draft.value = `${cmd} `
  slashDismissed.value = true
  await nextTick()
  autoResizeInput()
  inputRef.value?.focus()
}

// 用户位置授权与保存状态
const savedLocation = ref<AgentUserLocation | null>(loadSavedAgentLocation())
const locationModalOpen = ref(false)
const activeLocationMsgId = ref<string>('')
const cityDistrictsCache = ref<Record<string, string[]>>({})
const locSelectedDistrict = ref('')
const locCustomArea = ref('')
const locRemember = ref(true)
const locating = ref(false)
const locError = ref('')

// 主动追问弹窗状态
const clarificationModalOpen = ref(false)
const activeClarificationMsgId = ref<string>('')
const clarSelectedOptions = ref<string[]>([])
const clarCustomInput = ref('')

const scrollContainerRef = ref<HTMLElement | null>(null)
const inputRef = ref<HTMLTextAreaElement | null>(null)

let activeAbortController: AbortController | null = null
let copyTimer: number | null = null
let msgSeq = 0

const agentOnline = computed(() => Boolean(agentHealth.value?.ok))
const engineLabel = computed(() =>
  agentHealth.value?.engine === 'langchain-react' ? 'LangChain ReAct' : 'LangGraph ReAct'
)
const missingApiKey = computed(() =>
  Boolean(
    agentHealth.value?.ok &&
      agentHealth.value.llm.provider !== 'ollama' &&
      !agentHealth.value.llm.api_key_configured
  )
)
const hasPausedInterrupt = computed(() => messages.value.some((m) => m.status === 'paused'))

const activeCityLocation = computed<AgentUserLocation | null>(() => {
  const loc = savedLocation.value
  if (!loc) return null
  if (!loc.district && !loc.area) return null
  const currentCity = (props.city || '北京').trim()
  if (loc.city && loc.city !== currentCity) return null
  return loc
})

const activeClarificationMsg = computed<AgentMessage | null>(() => {
  const target = messages.value.find(
    (m) =>
      m.id === activeClarificationMsgId.value &&
      m.status === 'paused' &&
      m.interrupt?.kind === 'clarification'
  )
  if (target) return target
  return (
    messages.value.find(
      (m) => m.status === 'paused' && m.interrupt?.kind === 'clarification'
    ) || null
  )
})

const activeLocationMsg = computed<AgentMessage | null>(() => {
  const target = messages.value.find(
    (m) =>
      m.id === activeLocationMsgId.value &&
      m.status === 'paused' &&
      m.interrupt?.kind === 'location_request'
  )
  if (target) return target
  return (
    messages.value.find(
      (m) => m.status === 'paused' && m.interrupt?.kind === 'location_request'
    ) || null
  )
})

const locationModalCity = computed(
  () => activeLocationMsg.value?.interrupt?.location_prompt?.city || props.city || '北京'
)

const locationSuggestedDistricts = computed<string[]>(() => {
  const promptDistricts = activeLocationMsg.value?.interrupt?.location_prompt?.suggested_districts
  if (Array.isArray(promptDistricts) && promptDistricts.length > 0) {
    return promptDistricts
  }
  const cached = cityDistrictsCache.value[locationModalCity.value]
  if (Array.isArray(cached) && cached.length > 0) {
    return cached
  }
  if (locationModalCity.value === '北京') {
    return ['朝阳区', '海淀区', '东城区', '西城区', '丰台区', '石景山区', '通州区', '昌平区']
  }
  return []
})

const canSubmitClarification = computed(
  () => clarSelectedOptions.value.length > 0 || clarCustomInput.value.trim().length > 0
)

const canConfirmManualLocation = computed(
  () => Boolean(locSelectedDistrict.value.trim() || locCustomArea.value.trim())
)

const quickPrompts = computed(() => {
  const c = props.city || '北京'
  return [
    `这周末${c}去哪玩？帮我推荐一下`,
    `这周末${c}有什么免费活动？`,
    '帮我规划一个周六半日顺路行程',
    `帮我触发一次${c}的周末精选试跑`,
  ]
})

function nextId() {
  msgSeq += 1
  return `agent-msg-${Date.now()}-${msgSeq}`
}

function formatTime(ts: number) {
  const d = new Date(ts)
  const hh = String(d.getHours()).padStart(2, '0')
  const mm = String(d.getMinutes()).padStart(2, '0')
  return `${hh}:${mm}`
}

function formatArgs(args: Record<string, any>) {
  try {
    return JSON.stringify(args || {})
  } catch {
    return '{}'
  }
}

const planStatus: Record<AgentPlanStep['status'], { label: string; color: string }> = {
  pending: { label: '待执行', color: 'text-muted' },
  awaiting_approval: { label: '待审批', color: 'text-accent-amber' },
  running: { label: '执行中', color: 'text-accent-blue' },
  done: { label: '已完成', color: 'text-accent-green' },
  failed: { label: '执行失败', color: 'text-accent' },
  blocked: { label: '策略拦截', color: 'text-accent-amber' },
  rejected: { label: '已拒绝', color: 'text-accent' },
  skipped: { label: '已跳过', color: 'text-muted' },
  cancelled: { label: '已取消', color: 'text-muted' },
  partial: { label: '部分完成', color: 'text-accent-amber' },
}

function planProgress(steps: AgentPlanStep[]) {
  return `已完成 ${steps.filter((s) => s.status === 'done').length}/${steps.length} 步`
}

function planStepLabel(step: AgentPlanStep, msg: AgentMessage) {
  if (msg.status === 'stopped' || msg.status === 'error') {
    if (step.status === 'pending') return '未开始'
    if (step.status === 'running' || step.status === 'awaiting_approval') return '结果未知'
  }
  return planStatus[step.status]?.label || '状态未知'
}

function formatMetrics(msg: AgentMessage): string {
  const parts: string[] = []
  if (typeof msg.elapsedMs === 'number' && msg.elapsedMs > 0) {
    parts.push(`${(msg.elapsedMs / 1000).toFixed(1)}s`)
  }
  const tok = msg.tokenUsage?.total_tokens || 0
  if (tok > 0) {
    parts.push(tok >= 1000 ? `${(tok / 1000).toFixed(1)}k tok` : `${tok} tok`)
  }
  if ((msg.cacheHits || 0) > 0) {
    parts.push(`${msg.cacheHits} 缓存`)
  }
  if ((msg.recalledMemories || 0) > 0) {
    parts.push(`${msg.recalledMemories} 记忆`)
  }
  return parts.join(' · ')
}

function formatStopTag(reason?: string): string {
  if (!reason || reason === 'completed' || reason === 'input_guardrail_blocked') return ''
  if (reason === 'converged_early') return '提前收敛'
  if (reason === 'token_budget_exceeded') return '预算降级'
  if (reason === 'wall_time_exceeded') return '超时降级'
  return ''
}

function toggleTrace(msgId: string) {
  expandedTraceIds.value[msgId] = !expandedTraceIds.value[msgId]
}

function toggleReasoning(msgId: string) {
  expandedReasoningIds.value[msgId] = !expandedReasoningIds.value[msgId]
}

async function refreshHealth() {
  agentHealth.value = await getAgentHealth()
}

function autoResizeInput() {
  const el = inputRef.value
  if (!el) return
  el.style.height = 'auto'
  el.style.height = `${Math.min(el.scrollHeight, 100)}px`
}

async function scrollToBottom(smooth = false) {
  await nextTick()
  const el = scrollContainerRef.value
  if (!el) return
  el.scrollTo({
    top: el.scrollHeight,
    behavior: smooth ? 'smooth' : 'auto',
  })
}

function toggleOpen() {
  open.value = !open.value
}

function closeWidget() {
  open.value = false
}

function stopGeneration() {
  if (activeAbortController) {
    activeAbortController.abort()
    activeAbortController = null
  }
  const last = messages.value[messages.value.length - 1]
  if (last && last.role === 'assistant' && last.status === 'streaming') {
    if (!last.content && !last.structured) {
      last.content = last.streamedText ? last.streamedText : '已停止生成。'
    }
    last.streamedText = ''
    last.status = 'stopped'
    savePersistedMessages()
  }
  generating.value = false
}

const PENDING_RUN_STORAGE_KEY = 'weekend_radar_agent_pending_run'
const MESSAGES_STORAGE_KEY = 'weekend_radar_agent_messages_v1'
const MAX_PERSISTED_MESSAGES = 30

function loadPersistedMessages(): AgentMessage[] {
  try {
    const raw = window.localStorage.getItem(MESSAGES_STORAGE_KEY)
    if (!raw) return []
    const parsed = JSON.parse(raw)
    if (!Array.isArray(parsed)) return []
    const valid: AgentMessage[] = []
    for (const item of parsed) {
      if (!item || typeof item !== 'object') continue
      if (item.role !== 'user' && item.role !== 'assistant') continue
      const st = item.status
      if (st !== 'done' && st !== 'stopped' && st !== 'error') continue
      if (!item.content && !item.structured) continue
      valid.push({
        ...item,
        id: String(item.id || nextId()),
        createdAt: Number(item.createdAt || Date.now()),
        streamedText: undefined,
        stageLabel: undefined,
      })
    }
    return valid.slice(-MAX_PERSISTED_MESSAGES)
  } catch {
    return []
  }
}

function savePersistedMessages() {
  try {
    const list = messages.value
    const last = list[list.length - 1]
    // 若最后一轮正在流式生成或等待确认，仅持久化之前已完结的轮次
    const limitIdx =
      last && (last.status === 'streaming' || last.status === 'paused')
        ? Math.max(0, list.length - 2)
        : list.length
    const settled = list
      .slice(0, limitIdx)
      .filter(
        (m) =>
          (m.status === 'done' || m.status === 'stopped' || m.status === 'error') &&
          Boolean(m.content || m.structured)
      )
      .slice(-MAX_PERSISTED_MESSAGES)
      .map((m) => ({
        ...m,
        streamedText: undefined,
        stageLabel: undefined,
      }))
    window.localStorage.setItem(MESSAGES_STORAGE_KEY, JSON.stringify(settled))
  } catch {}
}

function clearPersistedMessages() {
  try {
    window.localStorage.removeItem(MESSAGES_STORAGE_KEY)
  } catch {}
}

function savePendingRun(runId: string, userInput: string) {
  try {
    window.localStorage.setItem(
      PENDING_RUN_STORAGE_KEY,
      JSON.stringify({ run_id: runId, user_input: userInput, saved_at: Date.now() })
    )
  } catch {}
}

function clearPendingRun() {
  try {
    window.localStorage.removeItem(PENDING_RUN_STORAGE_KEY)
  } catch {}
}

async function restorePendingRunIfNeeded() {
  try {
    const raw = window.localStorage.getItem(PENDING_RUN_STORAGE_KEY)
    if (!raw) return
    const parsed = JSON.parse(raw)
    const runId = String(parsed?.run_id || '').trim()
    if (!runId) {
      clearPendingRun()
      return
    }
    if (messages.value.some((m) => m.status === 'paused' && m.interrupt?.run_id === runId)) {
      return
    }
    const state = await getAgentRunState(runId)
    if (!state || state.status !== 'paused' || !state.interrupt) {
      clearPendingRun()
      return
    }
    const userPrompt = String(state.user_input || parsed?.user_input || '待确认操作')
    const restoredMsg: AgentMessage = {
      id: nextId(),
      role: 'assistant',
      content: '',
      createdAt: Date.now(),
      status: 'paused',
      trace: state.trace || [],
      interrupt: state.interrupt,
      reasoningMode: state.reasoning_mode,
      executionPlan: state.interrupt.kind === 'plan_approval' ? undefined : state.execution_plan,
    }
    const last = messages.value[messages.value.length - 1]
    const shouldAppendUser = !(last && last.role === 'user' && last.content === userPrompt)
    if (shouldAppendUser) {
      messages.value.push({
        id: nextId(),
        role: 'user',
        content: userPrompt,
        createdAt: Number(parsed?.saved_at || Date.now()),
        status: 'done',
      })
    }
    messages.value.push(restoredMsg)
    if (state.interrupt.kind === 'clarification') {
      reopenClarificationModal(restoredMsg)
    } else if (state.interrupt.kind === 'location_request') {
      await reopenLocationModal(restoredMsg)
    } else {
      pendingEditArgs.value[state.interrupt.run_id] = { ...(state.interrupt.tool_args || {}) }
    }
  } catch {
    clearPendingRun()
  }
}

function resetConversation() {
  stopGeneration()
  clearPendingRun()
  clearPersistedMessages()
  messages.value = []
  expandedTraceIds.value = {}
  expandedReasoningIds.value = {}
  pendingEditArgs.value = {}
  copiedId.value = ''
  clarificationModalOpen.value = false
  locationModalOpen.value = false
  activeClarificationMsgId.value = ''
  activeLocationMsgId.value = ''
  locError.value = ''
  planMode.value = false
  planRevisionDraft.value = ''
  slashDismissed.value = false
}

async function copyMessage(msg: AgentMessage) {
  const text = formatStructuredAnswerForCopy(msg.structured, msg.content)
  if (!text) return
  const ok = await copyTextSafe(text)
  if (!ok) return
  copiedId.value = msg.id
  if (copyTimer !== null) window.clearTimeout(copyTimer)
  copyTimer = window.setTimeout(() => {
    copiedId.value = ''
  }, 2000)
}

function onInputKeydown(e: KeyboardEvent) {
  if (slashMenuOpen.value) {
    const items = filteredSlashCommands.value
    if (e.key === 'ArrowDown') {
      e.preventDefault()
      slashActiveIdx.value = (slashActiveIdx.value + 1) % items.length
      return
    }
    if (e.key === 'ArrowUp') {
      e.preventDefault()
      slashActiveIdx.value = (slashActiveIdx.value - 1 + items.length) % items.length
      return
    }
    if (e.key === 'Escape') {
      e.preventDefault()
      e.stopPropagation()
      slashDismissed.value = true
      return
    }
    if (e.key === 'Tab') {
      e.preventDefault()
      applySlashCommand(items[slashActiveIdx.value]?.cmd || items[0].cmd)
      return
    }
    if (e.key === 'Enter' && !e.shiftKey) {
      if (isComposing.value || e.isComposing) return
      e.preventDefault()
      const exactLow = draft.value.trim().toLowerCase()
      if (exactLow === '/clear' || exactLow === '/plan') {
        submitQuestion()
        return
      }
      applySlashCommand(items[slashActiveIdx.value]?.cmd || items[0].cmd)
      return
    }
  }
  if (e.key === 'Enter' && !e.shiftKey) {
    if (isComposing.value || e.isComposing) return
    e.preventDefault()
    submitQuestion()
  }
}

function buildStreamCallbacks(
  targetMsg: AgentMessage,
  controller: AbortController
): AgentStreamCallbacks {
  return {
    onStatus: ({ stage, step }) => {
      if (stage === 'structuring') {
        targetMsg.stageLabel = '正在整理结构化回答...'
      } else {
        targetMsg.stageLabel = `正在思考（第 ${step} 步）...`
      }
      scrollToBottom(false)
    },
    onToken: (delta) => {
      targetMsg.streamedText = (targetMsg.streamedText || '') + delta
      scrollToBottom(false)
    },
    onReasoning: (delta) => {
      targetMsg.reasoningText = ((targetMsg.reasoningText || '') + delta).slice(0, 2000)
      scrollToBottom(false)
    },
    onPlan: ({ mode, steps }) => {
      targetMsg.reasoningMode = mode
      targetMsg.executionPlan = steps
      scrollToBottom(false)
    },
    onTotPlan: (plan) => {
      targetMsg.totPlan = plan
      scrollToBottom(false)
    },
    onAgentRoute: ({ agent, label, from_agent, reason, is_handoff }) => {
      if (agent) targetMsg.activeAgent = agent
      if (label) targetMsg.activeAgentLabel = label
      if (is_handoff && from_agent) {
        targetMsg.handoffHistory = targetMsg.handoffHistory || []
        targetMsg.handoffHistory.push({
          step: (targetMsg.trace?.length || 0) + 1,
          from_agent,
          to_agent: agent,
          to_label: label,
          reason: reason || '',
        })
        targetMsg.stageLabel = `已交接至${label}...`
      }
      scrollToBottom(false)
    },
    onSkills: (items) => {
      targetMsg.matchedSkills = items
      scrollToBottom(false)
    },
    onToolStart: ({ step, tool_name, tool_args, thought }) => {
      targetMsg.streamedText = ''
      targetMsg.stageLabel = `正在调用工具 ${tool_name}...`
      targetMsg.trace = targetMsg.trace || []
      targetMsg.trace.push({
        step,
        thought,
        tool_name,
        tool_args,
        observation_summary: '',
        ok: true,
        pending: true,
      })
      scrollToBottom(false)
    },
    onToolEnd: ({
      step,
      tool_name,
      tool_args,
      observation_summary,
      ok,
      policy_action,
      policy_reason,
      approval_status,
      cache_hit,
      duration_ms,
      error_code,
      replayed,
    }) => {
      const list = targetMsg.trace || []
      const pendingItem = [...list]
        .reverse()
        .find((t) => t.pending && t.tool_name === tool_name && t.step === step)
      if (pendingItem) {
        pendingItem.pending = false
        pendingItem.observation_summary = observation_summary
        pendingItem.ok = ok
        pendingItem.policy_action = policy_action
        pendingItem.policy_reason = policy_reason
        pendingItem.approval_status = approval_status
        pendingItem.cache_hit = cache_hit
        pendingItem.duration_ms = duration_ms
        pendingItem.error_code = error_code
        pendingItem.replayed = replayed
      } else {
        list.push({
          step,
          tool_name,
          tool_args,
          observation_summary,
          ok,
          pending: false,
          policy_action,
          policy_reason,
          approval_status,
          cache_hit,
          duration_ms,
          error_code,
          replayed,
        })
      }
      scrollToBottom(false)
    },
    onGuardrail: (ev) => {
      targetMsg.guardrails = targetMsg.guardrails || []
      targetMsg.guardrails.push(ev)
      scrollToBottom(false)
    },
    onInterrupt: (payload, trace) => {
      targetMsg.streamedText = ''
      targetMsg.status = 'paused'
      targetMsg.interrupt = payload
      if (Array.isArray(trace)) {
        targetMsg.trace = trace
      }
      savePendingRun(payload.run_id, payload.tool_name ? `待确认：${payload.tool_name}` : '待确认操作')
      if (payload.kind === 'clarification') {
        reopenClarificationModal(targetMsg)
      } else if (payload.kind === 'location_request') {
        reopenLocationModal(targetMsg)
      } else if (payload.kind === 'plan_approval') {
        planRevisionDraft.value = ''
      } else {
        pendingEditArgs.value[payload.run_id] = { ...(payload.tool_args || {}) }
      }
      generating.value = false
      if (activeAbortController === controller) {
        activeAbortController = null
      }
      scrollToBottom(true)
    },
    onAnswer: (structured, trace, meta) => {
      clearPendingRun()
      targetMsg.streamedText = ''
      targetMsg.structured = structured
      targetMsg.content = structured.summary
      if (Array.isArray(trace) && trace.length > 0) {
        targetMsg.trace = trace
      }
      if (meta) {
        targetMsg.stopReason = meta.stop_reason
        targetMsg.tokenUsage = meta.token_usage
        targetMsg.elapsedMs = meta.elapsed_ms
        targetMsg.cacheHits = meta.cache_hits
        targetMsg.recalledMemories = meta.recalled_memories
        if (meta.reasoning_mode) targetMsg.reasoningMode = meta.reasoning_mode
        if (Array.isArray(meta.execution_plan) && meta.execution_plan.length > 0) {
          targetMsg.executionPlan = meta.execution_plan
        }
        if (meta.reasoning_text) targetMsg.reasoningText = meta.reasoning_text
        if (meta.tot_plan) targetMsg.totPlan = meta.tot_plan
        if (meta.active_agent) targetMsg.activeAgent = meta.active_agent
        if (meta.active_agent_label) targetMsg.activeAgentLabel = meta.active_agent_label
        if (Array.isArray(meta.matched_skills) && meta.matched_skills.length > 0) {
          const existingNames = new Set((targetMsg.matchedSkills || []).map((s) => s.name))
          const extras = meta.matched_skills
            .filter((n) => !existingNames.has(n))
            .map((name) => ({ name, title: name, description: '' }))
          if (extras.length > 0) {
            targetMsg.matchedSkills = [...(targetMsg.matchedSkills || []), ...extras]
          }
        }
        if (Array.isArray(meta.handoff_history) && meta.handoff_history.length > 0) {
          targetMsg.handoffHistory = meta.handoff_history
        }
      }
      targetMsg.status = 'done'
      savePersistedMessages()
      agentHealth.value = agentHealth.value || {
        ok: true,
        engine: 'langgraph-react',
        llm: { provider: '', model: '', base_url: '', api_key_configured: true },
        tools: [],
      }
      scrollToBottom(true)
    },
    onDone: () => {
      if (targetMsg.status === 'streaming') {
        targetMsg.status = 'done'
        savePersistedMessages()
      }
      generating.value = false
      if (activeAbortController === controller) {
        activeAbortController = null
      }
      scrollToBottom(false)
    },
    onError: (err) => {
      targetMsg.status = 'error'
      targetMsg.content = err.message || '抱歉，当前回复生成失败，请稍后重试。'
      savePersistedMessages()
      generating.value = false
      if (activeAbortController === controller) {
        activeAbortController = null
      }
      scrollToBottom(false)
    },
  }
}

async function submitQuestion(presetText?: string) {
  const rawText = (presetText ?? draft.value).trim()
  if (!rawText || generating.value || hasPausedInterrupt.value) return

  const lowRaw = rawText.toLowerCase()
  if (lowRaw === '/clear') {
    draft.value = ''
    resetConversation()
    showSlashToast('已清空当前上下文')
    await nextTick()
    autoResizeInput()
    return
  }
  if (lowRaw === '/plan') {
    draft.value = ''
    planMode.value = !planMode.value
    showSlashToast(
      planMode.value
        ? '已开启 Plan 模式（输入需求后将先出计划确认）'
        : '已关闭 Plan 模式'
    )
    await nextTick()
    autoResizeInput()
    return
  }

  let text = rawText
  let turnPlanMode = planMode.value
  const planMatch = rawText.match(/^\/plan\s+([\s\S]+)$/i)
  if (planMatch) {
    text = planMatch[1].trim()
    turnPlanMode = true
  }

  if (!presetText) {
    draft.value = ''
    await nextTick()
    autoResizeInput()
  }

  const history = messages.value
    .filter((m) => m.status === 'done')
    .map((m) => ({
      role: m.role,
      content: (m.structured?.summary || m.content || '').trim(),
    }))
    .filter((m) => m.content.length > 0)

  const userMsg: AgentMessage = {
    id: nextId(),
    role: 'user',
    content: rawText,
    createdAt: Date.now(),
    status: 'done',
  }

  const assistantMsg: AgentMessage = {
    id: nextId(),
    role: 'assistant',
    content: '',
    createdAt: Date.now(),
    status: 'streaming',
    stageLabel: turnPlanMode ? '正在生成执行计划...' : '正在思考...',
    trace: [],
    guardrails: [],
  }

  messages.value.push(userMsg, assistantMsg)
  const targetMsg = messages.value[messages.value.length - 1]
  generating.value = true
  await scrollToBottom(true)

  const controller = new AbortController()
  activeAbortController = controller

  try {
    await streamAgentReply(
      {
        message: text,
        history,
        context: {
          ...feedbackContext(),
          activeTab: props.activeTab,
          userLocation: activeCityLocation.value || undefined,
          planMode: turnPlanMode,
        },
        plan_mode: turnPlanMode,
      },
      buildStreamCallbacks(targetMsg, controller),
      controller.signal
    )
  } finally {
    if (activeAbortController === controller) {
      activeAbortController = null
    }
    generating.value = false
  }
}

async function ensureDistrictsLoaded(cityName: string) {
  const c = (cityName || '北京').trim() || '北京'
  if (cityDistrictsCache.value[c]?.length) return
  const list = await getCityDistricts(c)
  if (list.length > 0) {
    cityDistrictsCache.value = { ...cityDistrictsCache.value, [c]: list }
  }
}

function toggleClarOption(val: string, allowMultiple: boolean) {
  if (allowMultiple) {
    if (clarSelectedOptions.value.includes(val)) {
      clarSelectedOptions.value = clarSelectedOptions.value.filter((x) => x !== val)
    } else {
      clarSelectedOptions.value = [...clarSelectedOptions.value, val]
    }
    return
  }
  clarSelectedOptions.value = clarSelectedOptions.value.includes(val) ? [] : [val]
}

function reopenClarificationModal(msg: AgentMessage) {
  activeClarificationMsgId.value = msg.id
  clarSelectedOptions.value = []
  clarCustomInput.value = ''
  clarificationModalOpen.value = true
}

async function reopenLocationModal(msg: AgentMessage) {
  activeLocationMsgId.value = msg.id
  locError.value = ''
  locSelectedDistrict.value = activeCityLocation.value?.district || ''
  locCustomArea.value = activeCityLocation.value?.area || ''
  const targetCity = msg.interrupt?.location_prompt?.city || props.city || '北京'
  await ensureDistrictsLoaded(targetCity)
  locationModalOpen.value = true
}

async function openManualLocationModal() {
  activeLocationMsgId.value = ''
  locError.value = ''
  locSelectedDistrict.value = activeCityLocation.value?.district || ''
  locCustomArea.value = activeCityLocation.value?.area || ''
  await ensureDistrictsLoaded(props.city || '北京')
  locationModalOpen.value = true
}

function closeLocationModal() {
  locationModalOpen.value = false
  locError.value = ''
}

function selectDistrictChip(dist: string) {
  locSelectedDistrict.value = locSelectedDistrict.value === dist ? '' : dist
  locError.value = ''
}

function clearManualLocation() {
  clearSavedAgentLocation()
  savedLocation.value = null
  locSelectedDistrict.value = ''
  locCustomArea.value = ''
  locationModalOpen.value = false
}

async function _resumeWithStream(
  msg: AgentMessage,
  req: Parameters<typeof resumeAgentReply>[0],
  stageLabel: string,
  resolution: 'approved' | 'edited' | 'rejected'
) {
  msg.interruptResolution = resolution
  msg.status = 'streaming'
  msg.stageLabel = stageLabel
  generating.value = true
  await scrollToBottom(true)

  const controller = new AbortController()
  activeAbortController = controller
  try {
    await resumeAgentReply({ ...req, context: feedbackContext() }, buildStreamCallbacks(msg, controller), controller.signal)
  } finally {
    if (activeAbortController === controller) {
      activeAbortController = null
    }
    generating.value = false
  }
}

async function submitPlanDecision(
  msg: AgentMessage,
  decision: 'approve_plan' | 'revise_plan' | 'cancel_plan'
) {
  if (!msg?.interrupt || generating.value) return
  const feedback = planRevisionDraft.value.trim()
  if (decision === 'revise_plan' && !feedback) return
  const runId = msg.interrupt.run_id
  planRevisionDraft.value = ''
  const label =
    decision === 'approve_plan'
      ? '已批准计划，正在执行...'
      : decision === 'revise_plan'
      ? '正在按修改意见修订计划...'
      : '正在取消执行计划...'
  const res =
    decision === 'approve_plan'
      ? 'approved'
      : decision === 'revise_plan'
      ? 'edited'
      : 'rejected'
  await _resumeWithStream(
    msg,
    {
      run_id: runId,
      decision,
      comment: decision === 'revise_plan' ? feedback : undefined,
      idempotencyKey: `${runId}:${decision}:${Date.now()}`,
    },
    label,
    res
  )
}

async function submitClarification(confirmed: boolean, target?: AgentMessage) {
  const msg = target || activeClarificationMsg.value
  if (!msg?.interrupt || generating.value) return
  if (confirmed && !canSubmitClarification.value) return

  const payload = msg.interrupt
  const selected = confirmed ? [...clarSelectedOptions.value] : []
  const custom = confirmed ? clarCustomInput.value.trim() : ''
  clarificationModalOpen.value = false

  await _resumeWithStream(
    msg,
    {
      run_id: payload.run_id,
      decision: confirmed ? 'clarify' : 'reject',
      selected_options: selected,
      custom_input: custom || undefined,
      idempotencyKey: `resume-${payload.run_id}-${payload.step}-${confirmed ? 'clarify' : 'reject'}`,
    },
    confirmed ? '已补充偏好，正在为你精准检索...' : '正在为你做综合推荐...',
    confirmed ? 'approved' : 'rejected'
  )
}

async function submitLocationInterrupt(loc: AgentUserLocation, msgOverride?: AgentMessage) {
  const msg = msgOverride || activeLocationMsg.value
  if (!msg?.interrupt || generating.value) return
  const payload = msg.interrupt
  locationModalOpen.value = false

  await _resumeWithStream(
    msg,
    {
      run_id: payload.run_id,
      decision: 'provide_location',
      location: loc,
      idempotencyKey: `resume-${payload.run_id}-${payload.step}-loc`,
    },
    `已定位至${loc.district || loc.area || loc.city || '目标区域'}，正在规划推荐...`,
    'approved'
  )
}

async function declineLocationInterrupt(msgOverride?: AgentMessage) {
  const msg = msgOverride || activeLocationMsg.value
  if (!msg?.interrupt || generating.value) return
  const payload = msg.interrupt
  locationModalOpen.value = false

  await _resumeWithStream(
    msg,
    {
      run_id: payload.run_id,
      decision: 'reject',
      idempotencyKey: `resume-${payload.run_id}-${payload.step}-loc-reject`,
    },
    '按全城综合规划中...',
    'rejected'
  )
}

async function confirmLocationSelection() {
  const district = locSelectedDistrict.value.trim()
  const area = locCustomArea.value.trim()
  if (!district && !area) return

  const targetCity = locationModalCity.value
  const draftLoc: AgentUserLocation = {
    city: targetCity,
    district: district || undefined,
    area: area || undefined,
    source: district && !area ? 'district_pick' : 'manual',
  }
  const resolved = (await resolveAgentLocation(draftLoc)) || draftLoc
  if (locRemember.value) {
    saveAgentLocation(resolved)
    savedLocation.value = resolved
  }

  if (activeLocationMsg.value) {
    await submitLocationInterrupt(resolved, activeLocationMsg.value)
  } else {
    locationModalOpen.value = false
  }
}

async function requestBrowserGeolocation() {
  locError.value = ''
  if (typeof window === 'undefined' || !('geolocation' in navigator)) {
    locError.value = '当前浏览器不支持地理定位，请直接点选下方城区或输入商圈。'
    return
  }
  if (!window.isSecureContext) {
    locError.value = '当前为 HTTP 非安全页面，浏览器限制自动 GPS 定位；请直接点选下方城区或输入商圈/地标。'
    return
  }

  locating.value = true
  try {
    const pos = await new Promise<GeolocationPosition>((resolve, reject) => {
      navigator.geolocation.getCurrentPosition(resolve, reject, {
        enableHighAccuracy: false,
        timeout: 8000,
        maximumAge: 300000,
      })
    })
    const resolved = await resolveAgentLocation({
      city: locationModalCity.value,
      lat: pos.coords.latitude,
      lon: pos.coords.longitude,
      source: 'geolocation',
    })
    if (!resolved || (!resolved.district && !resolved.area)) {
      locError.value = '已获取坐标但未能匹配到具体城区，请手动点选城区或输入商圈。'
      return
    }
    locSelectedDistrict.value = resolved.district || ''
    locCustomArea.value = resolved.area || ''
    if (locRemember.value) {
      saveAgentLocation(resolved)
      savedLocation.value = resolved
    }
    if (activeLocationMsg.value) {
      await submitLocationInterrupt(resolved, activeLocationMsg.value)
    } else {
      locationModalOpen.value = false
    }
  } catch (err: any) {
    const code = err?.code
    if (code === 1) {
      locError.value = '你拒绝了浏览器定位权限，请在下方直接选择城区或输入商圈。'
    } else if (code === 3) {
      locError.value = '浏览器定位超时，请在下方直接选择城区或输入商圈。'
    } else {
      locError.value = '未能获取浏览器位置，请在下方直接选择城区或输入商圈。'
    }
  } finally {
    locating.value = false
  }
}

async function handleInterruptDecision(msg: AgentMessage, action: 'approve' | 'reject') {
  if (!msg.interrupt || generating.value) return
  const payload = msg.interrupt
  const edited = pendingEditArgs.value[payload.run_id] || {}

  let decision: 'approve' | 'edit' | 'reject' = action
  let editedArgs: Record<string, any> | undefined
  if (action === 'approve' && payload.editable_fields.length > 0) {
    const changed = payload.editable_fields.some(
      (f) => edited[f] !== payload.tool_args?.[f]
    )
    if (changed) {
      decision = 'edit'
      editedArgs = { ...edited }
    }
  }

  msg.interruptResolution =
    decision === 'reject' ? 'rejected' : decision === 'edit' ? 'edited' : 'approved'
  msg.status = 'streaming'
  msg.stageLabel =
    decision === 'reject' ? '已拒绝执行，正在整理替代建议...' : '已批准，正在恢复执行...'
  generating.value = true
  await scrollToBottom(true)

  const controller = new AbortController()
  activeAbortController = controller

  try {
    await resumeAgentReply(
      {
        run_id: payload.run_id,
        context: feedbackContext(),
        decision,
        edited_args: editedArgs,
        idempotencyKey: `resume-${payload.run_id}-${payload.step}-${decision}`,
      },
      buildStreamCallbacks(msg, controller),
      controller.signal
    )
  } finally {
    if (activeAbortController === controller) {
      activeAbortController = null
    }
    generating.value = false
  }
}

function onWindowKeydown(e: KeyboardEvent) {
  if (e.key === 'Escape' && open.value) {
    closeWidget()
  }
}

watch(open, async (isOpen) => {
  if (isOpen) {
    refreshHealth()
    loadAvailableSkills()
    await restorePendingRunIfNeeded()
    window.addEventListener('keydown', onWindowKeydown)
    await nextTick()
    inputRef.value?.focus()
    autoResizeInput()
    scrollToBottom(false)
  } else {
    window.removeEventListener('keydown', onWindowKeydown)
  }
})

function syncSavedLocationFromEvent() {
  savedLocation.value = loadSavedAgentLocation()
}

onMounted(() => {
  refreshHealth()
  loadAvailableSkills()
  restorePendingRunIfNeeded()
  syncUserStatesSnapshot()
  window.addEventListener(AGENT_LOCATION_EVENT, syncSavedLocationFromEvent)
  window.addEventListener(RADAR_USER_STATES_CHANGED, syncUserStatesSnapshot)
  window.addEventListener('storage', syncUserStatesSnapshot)
})

onUnmounted(() => {
  stopGeneration()
  if (copyTimer !== null) window.clearTimeout(copyTimer)
  if (slashToastTimer !== null) window.clearTimeout(slashToastTimer)
  window.removeEventListener('keydown', onWindowKeydown)
  window.removeEventListener(AGENT_LOCATION_EVENT, syncSavedLocationFromEvent)
  window.removeEventListener(RADAR_USER_STATES_CHANGED, syncUserStatesSnapshot)
  window.removeEventListener('storage', syncUserStatesSnapshot)
})
</script>

<style scoped>
.agent-pop-enter-active,
.agent-pop-leave-active {
  transition: opacity 0.18s ease, transform 0.22s cubic-bezier(0.22, 1, 0.36, 1);
  transform-origin: bottom right;
}
.agent-pop-enter-from,
.agent-pop-leave-to {
  opacity: 0;
  transform: translateY(10px) scale(0.96);
}
</style>
