<template>
  <div
    v-if="open"
    class="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4 backdrop-blur-[2px]"
    role="dialog"
    aria-modal="true"
    aria-label="一键导入活动"
    @click.self="$emit('close')"
  >
    <div class="w-full max-w-[520px] overflow-hidden rounded-2xl border border-hairline bg-white shadow-xl">
      <div class="flex items-center justify-between border-b border-hairline bg-surface-soft px-5 py-4">
        <div>
          <h3 class="text-[15px] font-semibold text-ink">粘贴链接或文案一键导入 · {{ city }}</h3>
          <p class="mt-0.5 text-[11px] text-muted">把小红书/公众号/朋友圈看到的活动文本或链接贴进来，自动结构化入库</p>
        </div>
        <button @click="$emit('close')" aria-label="关闭" class="rounded-lg p-1 text-muted hover:bg-white hover:text-ink">
          <X :size="16" />
        </button>
      </div>

      <div class="space-y-4 p-5 text-[12px]">
        <div>
          <label class="field-label">活动网页链接（可选）</label>
          <input
            v-model="urlInput"
            type="url"
            placeholder="https://... （反爬站点可留空，直接粘贴下方活动文案）"
            class="field"
          />
        </div>

        <div>
          <label class="field-label">活动正文 / 笔记文案（推荐粘贴完整时间、地点与票价）</label>
          <textarea
            v-model="textInput"
            rows="6"
            placeholder="例如：本周六 12/06 14:00 南山区华侨城创意园北区市集，免费免预约..."
            class="field min-h-[120px] resize-y py-2"
          ></textarea>
        </div>

        <div v-if="errMsg" class="rounded-xl border border-accent/30 bg-accent-soft px-3 py-2 text-accent">
          {{ errMsg }}
        </div>
        <div v-if="okMsg" class="rounded-xl border border-accent-green/30 bg-accent-green/10 px-3 py-2 text-accent-green">
          {{ okMsg }}
        </div>
      </div>

      <div class="flex items-center justify-end gap-2 border-t border-hairline px-5 py-3.5">
        <button
          @click="$emit('close')"
          class="tactile-button rounded-xl border border-hairline bg-white px-3.5 py-2 text-[12px] text-muted hover:text-ink"
        >
          取消
        </button>
        <button
          @click="submitImport"
          :disabled="submitting"
          class="btn-primary tactile-button inline-flex items-center gap-1.5 px-4 py-2 text-[12px]"
        >
          <span v-if="submitting" class="h-3 w-3 animate-spin rounded-full border-2 border-white border-t-transparent"></span>
          <span>{{ submitting ? 'LLM 提取入库中…' : '智能提取并入库' }}</span>
        </button>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, watch } from 'vue'
import { X } from 'lucide-vue-next'
import { api } from '../api/client'

const props = defineProps<{
  open: boolean
  city: string
}>()

const emit = defineEmits<{
  (e: 'close'): void
  (e: 'imported', count: number): void
}>()

const urlInput = ref('')
const textInput = ref('')
const submitting = ref(false)
const errMsg = ref('')
const okMsg = ref('')

watch(() => props.open, (v) => {
  if (v) {
    errMsg.value = ''
    okMsg.value = ''
  }
})

async function submitImport() {
  if (!urlInput.value.trim() && !textInput.value.trim()) {
    errMsg.value = '请至少填写活动链接或正文文案'
    return
  }
  submitting.value = true
  errMsg.value = ''
  okMsg.value = ''
  try {
    const res = await api.importEvents({
      url: urlInput.value.trim() || undefined,
      text: textInput.value.trim() || undefined,
      city: props.city,
    })
    okMsg.value = `成功导入 ${res.count} 条活动到「${res.city}」`
    urlInput.value = ''
    textInput.value = ''
    emit('imported', res.count)
    window.setTimeout(() => emit('close'), 900)
  } catch (e: any) {
    errMsg.value = e.message || '导入失败'
  } finally {
    submitting.value = false
  }
}
</script>
