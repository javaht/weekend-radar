<template>
  <div
    v-if="open"
    class="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4 backdrop-blur-[2px]"
    role="dialog"
    aria-modal="true"
    aria-label="控制台写保护解锁"
    @click.self="$emit('close')"
  >
    <div class="w-full max-w-[440px] overflow-hidden rounded-2xl border border-hairline bg-white shadow-xl">
      <div class="flex items-center justify-between border-b border-hairline bg-surface-soft px-5 py-4">
        <div class="flex items-center gap-2">
          <Lock class="text-ink" :size="15" />
          <h3 class="text-[15px] font-semibold text-ink">控制台写保护解锁</h3>
        </div>
        <button @click="$emit('close')" aria-label="关闭" class="rounded-lg p-1 text-muted hover:bg-white hover:text-ink">
          <X :size="16" />
        </button>
      </div>

      <div class="space-y-4 p-5 text-[12px]">
        <div v-if="reason" class="rounded-xl border border-accent-amber/30 bg-accent-amber/10 px-3 py-2 text-ink">
          {{ reason }}
        </div>

        <template v-if="status && status.public && !status.token_configured">
          <p class="leading-relaxed text-muted">
            当前服务对外监听（<code class="rounded bg-surface-soft px-1 py-0.5 font-mono text-ink">--host 0.0.0.0</code>），但启动时未设置环境变量
            <code class="rounded bg-surface-soft px-1 py-0.5 font-mono text-ink">RADAR_WRITE_TOKEN</code>，因此写接口已被服务端安全禁用。
          </p>
          <pre class="overflow-x-auto rounded-xl border border-hairline bg-surface-soft p-3 font-mono text-[11px] text-ink">RADAR_WRITE_TOKEN=your-strong-token ./weekend-radar --serve --host 0.0.0.0</pre>
        </template>

        <template v-else>
          <p class="leading-relaxed text-muted">
            请输入服务端配置的 <code class="rounded bg-surface-soft px-1 py-0.5 font-mono text-ink">RADAR_WRITE_TOKEN</code>。仅保存在当前浏览器的 localStorage，后续写请求将自动携带 <code class="rounded bg-surface-soft px-1 py-0.5 font-mono text-ink">X-Radar-token</code>。
          </p>
          <div>
            <label class="field-label">写操作 Token</label>
            <input
              v-model="tokenInput"
              type="password"
              placeholder="输入 RADAR_WRITE_TOKEN"
              class="field"
              @keyup.enter="verifyAndSave"
            />
          </div>
          <p v-if="errMsg" class="text-accent">{{ errMsg }}</p>
        </template>
      </div>

      <div class="flex items-center justify-between border-t border-hairline px-5 py-3.5">
        <button
          v-if="hasSavedToken"
          @click="clearSaved"
          class="text-[12px] text-muted hover:text-accent"
        >
          清除本地 Token
        </button>
        <span v-else></span>
        <div class="flex items-center gap-2">
          <button
            @click="$emit('close')"
            class="tactile-button rounded-xl border border-hairline bg-white px-3.5 py-2 text-[12px] text-muted hover:text-ink"
          >
            关闭
          </button>
          <button
            v-if="!(status && status.public && !status.token_configured)"
            @click="verifyAndSave"
            :disabled="checking"
            class="btn-primary tactile-button px-4 py-2 text-[12px]"
          >
            {{ checking ? '验证中…' : '验证并保存' }}
          </button>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, watch } from 'vue'
import { Lock, X } from 'lucide-vue-next'
import { api, getWriteToken, setWriteToken, type AuthStatusResponse } from '../api/client'

const props = defineProps<{
  open: boolean
  reason: string
  status: AuthStatusResponse | null
}>()

const emit = defineEmits<{
  (e: 'close'): void
  (e: 'unlocked'): void
}>()

const tokenInput = ref('')
const errMsg = ref('')
const checking = ref(false)
const hasSavedToken = ref(Boolean(getWriteToken()))

watch(() => props.open, (v) => {
  if (v) {
    tokenInput.value = getWriteToken()
    hasSavedToken.value = Boolean(tokenInput.value)
    errMsg.value = ''
  }
})

async function verifyAndSave() {
  checking.value = true
  errMsg.value = ''
  const prev = getWriteToken()
  setWriteToken(tokenInput.value)
  try {
    const st = await api.getAuthStatus()
    if (!st.origin_ok) {
      errMsg.value = '当前访问域名不在服务端 RADAR_CORS_ORIGINS 允许列表中'
      return
    }
    if (!st.unlocked) {
      setWriteToken(prev)
      errMsg.value = 'Token 校验未通过，请核对服务端 RADAR_WRITE_TOKEN'
      return
    }
    hasSavedToken.value = Boolean(getWriteToken())
    emit('unlocked')
    emit('close')
  } catch (e: any) {
    setWriteToken(prev)
    errMsg.value = e.message || '验证失败'
  } finally {
    checking.value = false
  }
}

function clearSaved() {
  setWriteToken('')
  tokenInput.value = ''
  hasSavedToken.value = false
  emit('unlocked')
  emit('close')
}
</script>
