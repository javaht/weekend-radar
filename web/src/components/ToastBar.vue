<template>
  <Transition name="save-flash">
    <div
      v-if="visible && message"
      class="fixed left-1/2 top-20 z-50 flex max-w-[92vw] -translate-x-1/2 items-center gap-2 rounded-full border px-4 py-2 text-[12px] font-medium shadow-md"
      :class="toneClass"
      role="status"
    >
      <span>{{ message }}</span>
    </div>
  </Transition>
</template>

<script setup lang="ts">
import { computed } from 'vue'

const props = defineProps<{
  visible: boolean
  message: string
  kind: 'info' | 'ok' | 'error'
}>()

const toneClass = computed(() => {
  if (props.kind === 'error') {
    return 'border-accent/30 bg-white text-accent'
  }
  if (props.kind === 'ok') {
    return 'border-accent-green/30 bg-white text-accent-green'
  }
  return 'border-hairline bg-ink text-white'
})
</script>
