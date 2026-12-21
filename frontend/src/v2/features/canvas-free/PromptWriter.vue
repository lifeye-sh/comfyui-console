<script setup lang="ts">
import { computed } from 'vue'
import { useVueFlow } from '@vue-flow/core'
import PromptAssistBar, { type PromptAssistImageRef } from '@/v2/components/PromptAssistBar.vue'

const props = defineProps<{ nodeId: string; payload: Record<string, any>; disabled: boolean }>()
const emit = defineEmits<{ apply: [text: string] }>()
const { edges, findNode } = useVueFlow()

const executionProvider = computed(() => String(props.payload.execution_provider || 'comfyui'))
const mode = computed(() =>
  executionProvider.value === 'tela'
    ? props.payload.tela?.mode || 'i2v'
    : executionProvider.value === 'gemini_image'
      ? 'gemini_image'
      : String(props.payload.generation_type_code || 'workflow'),
)
const options = computed(() => (executionProvider.value === 'tela' ? props.payload.tela || {} : {}))

const refs = computed(() => {
  const list = edges.value
    .filter((e) => e.target === props.nodeId)
    .sort((a, b) => (Number(a.id) > 0 ? Number(a.id) : Infinity) - (Number(b.id) > 0 ? Number(b.id) : Infinity))
    .map((e) => findNode(e.source)?.data?.canvas)
    .filter((c) => c?.kind === 'content' && c.payload?.resource_id)
    .map((c) => c.payload)
  if (options.value.reverse && ['start_end', 'image_inpaint', 'video_inpaint'].includes(mode.value) && list.length >= 2) {
    list.unshift(...list.splice(0, 2).reverse())
  }
  return list
})

const pictures = computed<PromptAssistImageRef[]>(() => {
  if (['t2v', 't2i', 'video_inpaint'].includes(mode.value)) return []
  const list = refs.value.filter(
    (p, i) => p.media_type === 'image' && !p.mask_source_id && !(mode.value === 'image_inpaint' && i === 1),
  )
  const limit = ['i2v', 'last_frame'].includes(mode.value) ? 1 : mode.value === 'start_end' ? 2 : 9
  return list.slice(0, limit).map((p, i) => ({
    id: Number(p.resource_id),
    role:
      mode.value === 'start_end'
        ? ['首帧', '尾帧'][i]
        : mode.value === 'last_frame'
          ? '尾帧'
          : mode.value === 'i2v'
            ? '首帧'
            : `图 ${i + 1}`,
  }))
})

const videosCount = computed(() => (mode.value === 'multiref' ? refs.value.filter((p) => p.media_type === 'video').length : 0))
const audiosCount = computed(() => (mode.value === 'multiref' ? refs.value.filter((p) => p.media_type === 'audio').length : 0))
const isTelaImage = computed(() => executionProvider.value === 'tela' && ['t2i', 'ref_image', 'image_inpaint'].includes(mode.value))
const seconds = computed(() => Number(options.value.seconds ?? (executionProvider.value === 'tela' ? 15 : props.payload.params?.duration ?? 5)))
const aspect = computed(() => String(options.value.aspect || (executionProvider.value === 'tela' ? (isTelaImage.value ? '16:9' : '9:16') : '')))
</script>

<template>
  <PromptAssistBar
    compact
    :model-value="String(payload.prompt || '')"
    :execution-provider="executionProvider"
    :mode="mode"
    :images="pictures"
    :videos-count="videosCount"
    :audios-count="audiosCount"
    :seconds="seconds"
    :aspect="aspect"
    :facefix="!!options.facefix"
    :disabled="disabled"
    @apply="emit('apply', $event)"
  />
</template>
