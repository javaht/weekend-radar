<template>
  <div
    v-if="open"
    class="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4 backdrop-blur-[2px]"
    role="dialog"
    aria-modal="true"
    aria-label="邮箱登录或注册"
    @click.self="$emit('close')"
  >
    <div class="w-full max-w-[420px] overflow-hidden rounded-2xl border border-hairline bg-white shadow-xl">
      <div class="flex items-center justify-between border-b border-hairline bg-surface-soft px-5 py-4">
        <div class="flex items-center gap-2">
          <Mail class="text-ink" :size="15" />
          <h3 class="text-[15px] font-semibold text-ink">账号登录 / 注册</h3>
        </div>
        <button @click="$emit('close')" aria-label="关闭" class="rounded-lg p-1 text-muted hover:bg-white hover:text-ink">
          <X :size="16" />
        </button>
      </div>

      <div class="p-5">
        <AccountAuthForm
          :status="status"
          :reason="reason"
          :resetTrigger="open"
          @authenticated="onDone"
        >
          <template #actions-prefix>
            <button
              type="button"
              @click="$emit('close')"
              class="tactile-button rounded-xl border border-hairline bg-white px-3.5 py-2 text-[12px] text-muted hover:text-ink"
            >
              取消
            </button>
          </template>
        </AccountAuthForm>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { Mail, X } from 'lucide-vue-next'
import AccountAuthForm from './AccountAuthForm.vue'
import type { AuthSessionResponse, AuthStatusResponse } from '../api/client'

defineProps<{
  open: boolean
  reason: string
  status: AuthStatusResponse | null
}>()

const emit = defineEmits<{
  (e: 'close'): void
  (e: 'authenticated', payload: AuthSessionResponse): void
}>()

function onDone(payload: AuthSessionResponse) {
  emit('authenticated', payload)
  emit('close')
}
</script>
