<script setup lang="ts">
import { ref, watch } from 'vue'
import { getGridThumbObjectUrlCached } from '../canvasResourceCache'

const props = defineProps<{ resourceId: number; mediaType: 'video' | 'image' | 'audio' }>()
const src = ref('')

watch(
  () => [props.resourceId, props.mediaType] as const,
  async ([rid, mt]) => {
    src.value = ''
    if (!rid || mt === 'audio') return
    try {
      src.value = await getGridThumbObjectUrlCached(rid)
    } catch {
      src.value = ''
    }
  },
  { immediate: true },
)
</script>

<template>
  <img v-if="src" :src="src" alt="" loading="lazy" draggable="false" class="clip-thumb-img" />
  <span v-else class="clip-thumb-ph">{{ mediaType === 'image' ? '🖼' : mediaType === 'audio' ? '♪' : '🎬' }}</span>
</template>

<style scoped>
.clip-thumb-img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
}
.clip-thumb-ph {
  display: grid;
  place-items: center;
  width: 100%;
  height: 100%;
  font-size: 13px;
  color: var(--ws-text-subtle);
  background: var(--ws-bg-elevated);
}
</style>
