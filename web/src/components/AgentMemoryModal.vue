<template>
  <Teleport to="body">
    <div
      v-if="open"
      class="fixed inset-0 z-[70] flex items-center justify-center bg-black/30 p-4 backdrop-blur-[1px]"
      @click.self="$emit('close')"
    >
      <div
        role="dialog"
        aria-label="我的偏好与记忆"
        class="flex max-h-[85vh] w-full max-w-[460px] flex-col overflow-hidden rounded-2xl border border-hairline bg-white shadow-2xl"
      >
        <!-- 头部 -->
        <header class="flex flex-shrink-0 items-center justify-between border-b border-hairline bg-surface-soft px-4 py-3">
          <div class="flex items-center gap-2">
            <div class="flex h-7 w-7 items-center justify-center rounded-full bg-ink text-white">
              <Brain :size="14" />
            </div>
            <div>
              <h3 class="text-[13px] font-semibold text-ink">我的偏好与记忆</h3>
              <p class="text-[10px] text-muted">
                Agent 会自动结合以下偏好做个性化检索与行程推荐（存储：{{ backendName }}）
              </p>
            </div>
          </div>
          <button
            type="button"
            @click="$emit('close')"
            aria-label="关闭记忆管理弹窗"
            class="rounded-lg p-1 text-muted transition-colors hover:bg-white hover:text-ink"
          >
            <X :size="15" />
          </button>
        </header>

        <!-- 主体 -->
        <div class="flex-1 space-y-4 overflow-y-auto px-4 py-4">
          <div
            v-if="errorMsg"
            class="rounded-xl border border-accent/30 bg-accent-soft px-3 py-2 text-[11px] text-accent"
          >
            {{ errorMsg }}
          </div>

          <!-- 1. 自动学习的用户画像 -->
          <section class="rounded-xl border border-hairline bg-surface-soft p-3">
            <div class="flex items-center justify-between gap-2">
              <div class="flex items-center gap-1.5 text-[12px] font-semibold text-ink">
                <Sparkles :size="12" class="text-accent-blue" />
                <span>自动学习的用户画像</span>
              </div>
              <button
                v-if="hasProfileData"
                type="button"
                @click="handleResetProfile"
                :disabled="saving"
                class="text-[10px] font-medium text-accent hover:underline disabled:opacity-40"
              >
                重置画像
              </button>
            </div>

            <div v-if="loading && !profile" class="mt-2 text-[11px] text-muted-soft">
              正在加载画像...
            </div>
            <div v-else-if="!hasProfileData" class="mt-2 text-[11px] text-muted">
              暂未积累偏好画像。可在下方手动添加，或在对话中直接告诉助手你的常去城区和兴趣。
            </div>
            <div v-else class="mt-2 space-y-2">
              <div class="flex flex-wrap gap-1.5 text-[11px]">
                <span
                  v-for="d in sortedEntries(profile?.preferred_districts)"
                  :key="`dist-${d}`"
                  class="rounded-full border border-accent-blue/25 bg-accent-blue/10 px-2 py-0.5 text-accent-blue"
                >
                  常去 {{ d }}
                </span>
                <span
                  v-for="g in sortedEntries(profile?.preferred_genres)"
                  :key="`pg-${g}`"
                  class="rounded-full border border-accent-green/25 bg-accent-green/10 px-2 py-0.5 text-accent-green"
                >
                  偏好 {{ g }}
                </span>
                <span
                  v-for="g in sortedEntries(profile?.disliked_genres)"
                  :key="`dg-${g}`"
                  class="rounded-full border border-accent-amber/30 bg-accent-amber/10 px-2 py-0.5 text-accent-amber"
                >
                  避开 {{ g }}
                </span>
                <span
                  v-if="(profile?.prefer_free || 0) >= 0.4"
                  class="rounded-full border border-hairline bg-white px-2 py-0.5 text-ink-soft"
                >
                  偏爱免费活动
                </span>
                <span
                  v-if="(profile?.prefer_indoor || 0) >= 0.4"
                  class="rounded-full border border-hairline bg-white px-2 py-0.5 text-ink-soft"
                >
                  偏好室内场馆
                </span>
                <span
                  v-if="profile?.max_budget !== null && profile?.max_budget !== undefined"
                  class="rounded-full border border-hairline bg-white px-2 py-0.5 text-ink-soft"
                >
                  预算 ≤ {{ profile.max_budget }} 元
                </span>
              </div>
              <p v-if="profile?.interaction_count" class="text-[10px] text-muted-soft">
                已基于 {{ profile.interaction_count }} 次互动持续校准
              </p>
            </div>
          </section>

          <!-- 2. 添加偏好 / 记忆 -->
          <section class="space-y-2">
            <div class="text-[12px] font-semibold text-ink">添加偏好 / 记忆</div>
            <div class="flex gap-1.5">
              <select
                v-model="newKind"
                aria-label="记忆类型"
                class="flex-shrink-0 rounded-xl border border-hairline bg-surface-soft px-2 py-1.5 text-[11px] text-ink outline-none focus:border-ink/30 focus:bg-white"
              >
                <option value="preference">偏好</option>
                <option value="constraint">约束</option>
                <option value="fact">事实</option>
              </select>
              <input
                v-model="newContent"
                type="text"
                maxlength="200"
                placeholder="例如：周末喜欢免费室内展览，避开演唱会"
                @keydown.enter.prevent="handleAddMemory"
                class="min-w-0 flex-1 rounded-xl border border-hairline bg-surface-soft px-3 py-1.5 text-[12px] text-ink outline-none transition-colors focus:border-ink/30 focus:bg-white"
              />
              <button
                type="button"
                @click="handleAddMemory"
                :disabled="!newContent.trim() || saving"
                class="tactile-button inline-flex flex-shrink-0 items-center gap-1 rounded-xl bg-ink px-3 py-1.5 text-[11px] font-medium text-white hover:bg-ink-soft disabled:cursor-not-allowed disabled:opacity-40"
              >
                <Plus :size="12" />
                <span>添加</span>
              </button>
            </div>
            <div class="flex flex-wrap gap-1.5">
              <button
                v-for="preset in quickPresets"
                :key="preset"
                type="button"
                @click="quickAdd(preset)"
                :disabled="saving"
                class="rounded-full border border-hairline bg-white px-2.5 py-0.5 text-[10px] text-muted transition-colors hover:border-ink/30 hover:text-ink disabled:opacity-40"
              >
                + {{ preset }}
              </button>
            </div>
          </section>

          <!-- 3. 已保存的长期记忆 -->
          <section class="space-y-2">
            <div class="flex items-center justify-between">
              <span class="text-[12px] font-semibold text-ink">已保存的长期记忆</span>
              <span class="text-[10px] text-muted-soft">{{ memories.length }} 条</span>
            </div>

            <div v-if="loading && memories.length === 0" class="py-6 text-center text-[11px] text-muted-soft">
              正在加载记忆...
            </div>
            <div
              v-else-if="memories.length === 0"
              class="rounded-xl border border-dashed border-hairline py-6 text-center text-[11px] text-muted-soft"
            >
              还没有长期记忆条目
            </div>
            <ul v-else class="space-y-1.5">
              <li
                v-for="m in memories"
                :key="m.id"
                class="flex items-start justify-between gap-2 rounded-xl border border-hairline bg-white px-3 py-2"
              >
                <div class="min-w-0 flex-1 space-y-1">
                  <p class="break-words text-[12px] text-ink">{{ m.content }}</p>
                  <div class="flex flex-wrap items-center gap-1.5 text-[10px] text-muted-soft">
                    <span class="rounded bg-surface-soft px-1.5 py-0.5 text-ink-soft">
                      {{ kindLabel(m.kind) }}
                    </span>
                    <span v-if="m.city" class="rounded bg-surface-soft px-1.5 py-0.5">
                      {{ m.city }}
                    </span>
                    <span>{{ m.source === 'manual' ? '手动添加' : '对话提取' }}</span>
                  </div>
                </div>
                <button
                  type="button"
                  @click="handleDeleteMemory(m.id)"
                  :disabled="saving"
                  title="删除这条记忆"
                  aria-label="删除记忆"
                  class="flex-shrink-0 rounded-lg p-1 text-muted-soft transition-colors hover:bg-accent-soft hover:text-accent disabled:opacity-40"
                >
                  <Trash2 :size="12" />
                </button>
              </li>
            </ul>
          </section>
        </div>

        <!-- 底栏 -->
        <footer class="flex flex-shrink-0 items-center justify-end border-t border-hairline bg-surface-soft px-4 py-2.5">
          <button
            type="button"
            @click="$emit('close')"
            class="tactile-button rounded-full bg-ink px-4 py-1.5 text-[11px] font-medium text-white hover:bg-ink-soft"
          >
            完成
          </button>
        </footer>
      </div>
    </div>
  </Teleport>
</template>

<script setup lang="ts">
import { ref, computed, watch } from 'vue'
import { Brain, Plus, Sparkles, Trash2, X } from 'lucide-vue-next'
import {
  createAgentMemory,
  deleteAgentMemory,
  deleteAgentProfile,
  fetchAgentMemories,
  fetchAgentProfile,
  type AgentMemoryItem,
  type AgentUserProfile,
} from '../api/agent'

const props = defineProps<{
  open: boolean
  userId: string
  city: string
}>()

const emit = defineEmits<{
  (e: 'close'): void
  (e: 'changed'): void
}>()

const loading = ref(false)
const saving = ref(false)
const errorMsg = ref('')
const backendName = ref('sqlite')
const profile = ref<AgentUserProfile | null>(null)
const memories = ref<AgentMemoryItem[]>([])
const newContent = ref('')
const newKind = ref<'preference' | 'constraint' | 'fact'>('preference')

const quickPresets = ['偏好免费活动', '偏好室内展览', '避开演唱会', '常去朝阳区', '预算100元以内']

const hasProfileData = computed(() => {
  const p = profile.value
  if (!p) return false
  return Boolean(
    Object.keys(p.preferred_districts || {}).length ||
      Object.keys(p.preferred_genres || {}).length ||
      Object.keys(p.disliked_genres || {}).length ||
      (p.prefer_free || 0) >= 0.4 ||
      (p.prefer_indoor || 0) >= 0.4 ||
      p.max_budget !== null
  )
})

function sortedEntries(map?: Record<string, number>): string[] {
  if (!map) return []
  return Object.entries(map)
    .sort((a, b) => b[1] - a[1])
    .slice(0, 6)
    .map(([k]) => k)
}

function kindLabel(kind: string): string {
  if (kind === 'preference') return '偏好'
  if (kind === 'constraint') return '约束'
  if (kind === 'fact') return '事实'
  if (kind === 'experience') return '经历'
  return kind
}

async function loadData() {
  loading.value = true
  errorMsg.value = ''
  try {
    const [profRes, memRes] = await Promise.all([
      fetchAgentProfile(props.userId),
      fetchAgentMemories(props.userId),
    ])
    profile.value = profRes
    backendName.value = memRes.backend
    memories.value = memRes.items
  } catch (e: any) {
    errorMsg.value = e?.message || '读取偏好与记忆失败，请确认 Agent 服务已启动'
  } finally {
    loading.value = false
  }
}

watch(
  () => props.open,
  (isOpen) => {
    if (isOpen) loadData()
  }
)

async function addText(text: string) {
  const clean = text.trim()
  if (!clean) return
  saving.value = true
  errorMsg.value = ''
  try {
    const res = await createAgentMemory({
      user_id: props.userId,
      content: clean,
      kind: newKind.value,
      city: props.city || '',
    })
    memories.value = [res.item, ...memories.value.filter((m) => m.id !== res.item.id)]
    if (res.profile) profile.value = res.profile
    newContent.value = ''
    emit('changed')
  } catch (e: any) {
    errorMsg.value = e?.message || '添加失败'
  } finally {
    saving.value = false
  }
}

function handleAddMemory() {
  addText(newContent.value)
}

function quickAdd(preset: string) {
  addText(preset)
}

async function handleDeleteMemory(memoryId: string) {
  saving.value = true
  errorMsg.value = ''
  try {
    const ok = await deleteAgentMemory(props.userId, memoryId)
    if (ok) {
      memories.value = memories.value.filter((m) => m.id !== memoryId)
      emit('changed')
    } else {
      errorMsg.value = '删除记忆失败'
    }
  } catch (e: any) {
    errorMsg.value = e?.message || '删除记忆失败'
  } finally {
    saving.value = false
  }
}

async function handleResetProfile() {
  if (!window.confirm('确认重置自动学习的用户画像？已保存的记忆条目仍会保留。')) return
  saving.value = true
  errorMsg.value = ''
  try {
    await deleteAgentProfile(props.userId)
    profile.value = await fetchAgentProfile(props.userId)
    emit('changed')
  } catch (e: any) {
    errorMsg.value = e?.message || '重置画像失败'
  } finally {
    saving.value = false
  }
}
</script>
