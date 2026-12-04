<template>
  <div class="mx-auto max-w-[460px] px-4 py-12 sm:px-6">
    <div class="overflow-hidden rounded-2xl border border-hairline bg-white shadow-sm">
      <div class="border-b border-hairline bg-surface-soft px-6 py-4">
        <div class="flex items-center gap-2">
          <ShieldCheck class="text-ink" :size="17" />
          <h1 class="text-[16px] font-semibold text-ink">管理后台验证</h1>
        </div>
        <p class="mt-1 text-[12px] text-muted">
          「运行洞察」「任务中控」「配置渠道」仅限管理员访问。
        </p>
      </div>

      <div class="p-6">
        <div v-if="authStatus?.authenticated && !authStatus?.is_admin" class="space-y-4 text-[13px]">
          <div class="rounded-xl border border-hairline bg-surface-soft p-4">
            <div class="text-[12px] text-muted">当前登录账号</div>
            <div class="mt-1 font-mono text-[13px] font-medium text-ink">
              {{ authStatus.user?.email }}
            </div>
            <p class="mt-2 text-[12px] text-muted">
              当前账号为普通用户，无后台管理权限。如需进入管理后台，请退出后使用管理员邮箱登录。
            </p>
          </div>
          <div class="flex flex-wrap items-center justify-end gap-2">
            <button
              type="button"
              @click="$emit('back-home')"
              class="tactile-button rounded-xl border border-hairline bg-white px-3.5 py-2 text-[12px] text-muted hover:text-ink"
            >
              返回活动情报
            </button>
            <button
              type="button"
              @click="$emit('logout')"
              class="btn-primary tactile-button px-4 py-2 text-[12px]"
            >
              退出并切换账号
            </button>
          </div>
        </div>

        <AccountAuthForm
          v-else
          :status="authStatus"
          :reason="reason"
          @authenticated="$emit('authenticated', $event)"
        >
          <template #actions-prefix>
            <button
              type="button"
              @click="$emit('back-home')"
              class="tactile-button rounded-xl border border-hairline bg-white px-3.5 py-2 text-[12px] text-muted hover:text-ink"
            >
              返回活动情报
            </button>
          </template>
        </AccountAuthForm>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ShieldCheck } from 'lucide-vue-next'
import AccountAuthForm from '../components/AccountAuthForm.vue'
import type { AuthSessionResponse, AuthStatusResponse } from '../api/client'

defineProps<{
  authStatus: AuthStatusResponse | null
  reason?: string
}>()

defineEmits<{
  (e: 'authenticated', payload: AuthSessionResponse): void
  (e: 'logout'): void
  (e: 'back-home'): void
}>()
</script>
