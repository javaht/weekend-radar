<template>
  <div class="space-y-4 text-[12px]">
    <div v-if="reason" class="rounded-xl border border-accent-amber/30 bg-accent-amber/10 px-3 py-2 text-ink">
      {{ reason }}
    </div>

    <div
      v-if="status && !status.has_admin && !status.admin_whitelist_enabled"
      class="rounded-xl border border-accent-blue/25 bg-accent-blue/5 px-3 py-2 text-[12px] leading-relaxed text-ink"
    >
      <span class="font-semibold">首次初始化：</span>首个注册的邮箱账号将自动成为后台管理员。
    </div>
    <div
      v-else-if="status && !status.has_admin && status.admin_whitelist_enabled"
      class="rounded-xl border border-accent-blue/25 bg-accent-blue/5 px-3 py-2 text-[12px] leading-relaxed text-ink"
    >
      <span class="font-semibold">管理员白名单已启用：</span>请使用白名单邮箱注册以解锁后台。
    </div>

    <!-- 模式切换：邮箱登录 / 邮箱注册 -->
    <div v-if="canRegister" class="grid grid-cols-2 rounded-xl border border-hairline bg-surface-soft p-1">
      <button
        type="button"
        @click="switchMode('login')"
        class="rounded-lg py-1.5 text-[12px] font-medium transition-colors"
        :class="mode === 'login' ? 'bg-white text-ink shadow-sm' : 'text-muted hover:text-ink'"
      >
        邮箱登录
      </button>
      <button
        type="button"
        @click="switchMode('register')"
        class="rounded-lg py-1.5 text-[12px] font-medium transition-colors"
        :class="mode === 'register' ? 'bg-white text-ink shadow-sm' : 'text-muted hover:text-ink'"
      >
        邮箱注册
      </button>
    </div>

    <form @submit.prevent="submit" class="space-y-3">
      <div>
        <label class="field-label">邮箱地址</label>
        <input
          v-model.trim="email"
          type="email"
          autocomplete="email"
          placeholder="you@example.com"
          class="field"
        />
      </div>

      <div>
        <label class="field-label">密码</label>
        <div class="relative">
          <input
            v-model="password"
            :type="showPassword ? 'text' : 'password'"
            :autocomplete="mode === 'register' ? 'new-password' : 'current-password'"
            placeholder="至少 8 位密码"
            class="field pr-9"
          />
          <button
            type="button"
            @click="showPassword = !showPassword"
            :aria-label="showPassword ? '隐藏密码' : '显示密码'"
            class="absolute right-2.5 top-1/2 -translate-y-1/2 text-muted hover:text-ink"
          >
            <EyeOff v-if="showPassword" :size="14" />
            <Eye v-else :size="14" />
          </button>
        </div>
      </div>

      <div v-if="mode === 'register' && canRegister">
        <label class="field-label">确认密码</label>
        <input
          v-model="confirmPassword"
          :type="showPassword ? 'text' : 'password'"
          autocomplete="new-password"
          placeholder="再次输入密码"
          class="field"
        />
      </div>

      <p v-if="errMsg" class="text-[12px] text-accent">{{ errMsg }}</p>

      <div class="flex items-center justify-end gap-2 pt-1">
        <slot name="actions-prefix" />
        <button
          type="submit"
          :disabled="submitting"
          class="btn-primary tactile-button px-4 py-2 text-[12px]"
        >
          {{ submitting ? '提交中…' : mode === 'register' ? '注册并登录' : '登录' }}
        </button>
      </div>
    </form>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, watch } from 'vue'
import { Eye, EyeOff } from 'lucide-vue-next'
import { api, type AuthSessionResponse, type AuthStatusResponse } from '../api/client'

const props = defineProps<{
  status: AuthStatusResponse | null
  reason?: string
  resetTrigger?: number | boolean
}>()

const emit = defineEmits<{
  (e: 'authenticated', payload: AuthSessionResponse): void
}>()

const canRegister = computed(() => !props.status || props.status.allow_register !== false || !props.status.has_admin)
const mode = ref<'login' | 'register'>('login')
const email = ref('')
const password = ref('')
const confirmPassword = ref('')
const showPassword = ref(false)
const errMsg = ref('')
const submitting = ref(false)

function syncDefaultMode() {
  if (props.status && !props.status.has_admin) {
    mode.value = 'register'
  } else if (!canRegister.value) {
    mode.value = 'login'
  }
}

watch(
  () => [props.status?.has_admin, props.status?.allow_register, props.resetTrigger],
  () => {
    errMsg.value = ''
    syncDefaultMode()
  },
  { immediate: true }
)

function switchMode(next: 'login' | 'register') {
  mode.value = next
  errMsg.value = ''
}

async function submit() {
  errMsg.value = ''
  const normEmail = email.value.trim()
  if (!normEmail || !/^[^\s@]+@[^\s@]+\.[^\s@]{2,}$/.test(normEmail)) {
    errMsg.value = '请输入有效的邮箱地址'
    return
  }
  if (password.value.length < 8) {
    errMsg.value = '密码长度不能少于 8 位'
    return
  }
  if (mode.value === 'register' && password.value !== confirmPassword.value) {
    errMsg.value = '两次输入的密码不一致'
    return
  }
  submitting.value = true
  try {
    const res =
      mode.value === 'register'
        ? await api.register({ email: normEmail, password: password.value })
        : await api.login({ email: normEmail, password: password.value })
    password.value = ''
    confirmPassword.value = ''
    emit('authenticated', res)
  } catch (e: any) {
    errMsg.value = e.message || (mode.value === 'register' ? '注册失败' : '登录失败')
  } finally {
    submitting.value = false
  }
}
</script>
