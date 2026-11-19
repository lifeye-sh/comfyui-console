<script setup lang="ts">
// 内容节点：上传图片 / 素材库图片 / 生成产物（run_output）。
import { computed, inject, ref } from 'vue'
import { Handle, Position } from '@vue-flow/core'
import { resourceApi } from '@/api/modules'
import { CANVAS_API_KEY, type CanvasNodeData } from './context'

const props = defineProps<{ id: string; data: CanvasNodeData }>()
const api = inject(CANVAS_API_KEY)!

const payload = computed(() => (props.data.canvas?.payload ?? {}) as Record<string, any>)
const resourceId = computed(() => payload.value.resource_id ?? null)
const source = String(payload.value.source || 'uploads')
const isOutput = source === 'run_output'
const SOURCE_LABEL: Record<string, string> = { uploads: '上传', library: '素材库', run_output: '产物' }

const broken = ref(false)
const thumb = computed(() => (resourceId.value ? resourceApi.thumbUrl(resourceId.value) : ''))
const isImage = computed(
  () => !!(payload.value.media_type === 'image' || (!payload.value.media_type && thumb.value && !broken.value)),
)
</script>

<template>
  <div class="content-node" :class="{ generated: isOutput }">
    <div class="head">
      <span class="chip" :class="source">{{ SOURCE_LABEL[source] || source }}</span>
      <button class="del" title="删除节点" @click.stop="api.removeNode(id)">✕</button>
    </div>
    <div class="media" :style="{ height: payload.media_type === 'image' || source === 'uploads' || source === 'library' ? '132px' : '96px' }">
      <img
        v-if="thumb && !broken"
        :src="thumb"
        alt=""
        loading="lazy"
        draggable="false"
        @error="broken = true"
      />
      <span v-else-if="payload.media_type === 'video'" class="ph">▶ 视频</span>
      <span v-else-if="payload.media_type === 'audio'" class="ph">♪ 音频</span>
      <span v-else class="ph">素材 #{{ resourceId ?? id }}</span>
    </div>
    <div class="foot">
      <span class="rid">res #{{ resourceId ?? '—' }}</span>
      <span class="title" :title="payload.title">{{ payload.title || '' }}</span>
    </div>
    <Handle type="target" :position="Position.Left" />
    <Handle type="source" :position="Position.Right" />
  </div>
</template>

<style scoped>
.content-node {
  width: 200px;
  overflow: hidden;
  background: var(--ws-surface);
  border: 1px solid var(--ws-border);
  border-radius: 12px;
  font-size: 12px;
  transition: border-color 0.12s ease, box-shadow 0.12s ease;
}
.content-node:hover {
  border-color: var(--ws-border-strong);
}
.content-node.generated {
  border-color: color-mix(in srgb, var(--ws-primary) 42%, var(--ws-border));
}
.head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 7px 9px 0;
}
.chip {
  padding: 2px 8px;
  color: var(--ws-text-muted);
  font-size: 10px;
  font-weight: 700;
  letter-spacing: 0.06em;
  background: var(--ws-surface-soft);
  border: 1px solid var(--ws-border);
  border-radius: 999px;
}
.chip.run_output {
  color: var(--ws-on-primary);
  background: color-mix(in srgb, var(--ws-primary) 26%, transparent);
  border-color: transparent;
}
.del {
  display: grid;
  place-items: center;
  width: 20px;
  height: 20px;
  color: var(--ws-text-subtle);
  font-size: 11px;
  cursor: pointer;
  background: transparent;
  border: 0;
  border-radius: 6px;
  opacity: 0;
  transition: opacity 0.12s ease;
}
.content-node:hover .del {
  opacity: 1;
}
.del:hover {
  color: var(--ws-text);
  background: var(--ws-surface-soft);
}
.media {
  display: grid;
  place-items: center;
  margin: 7px;
  overflow: hidden;
  background: var(--ws-bg-elevated);
  border-radius: 8px;
}
.media img {
  width: 100%;
  height: 100%;
  object-fit: cover;
}
.ph {
  color: var(--ws-text-subtle);
  font-size: 11px;
}
.foot {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 0 9px 7px;
}
.rid {
  color: var(--ws-text-subtle);
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 10px;
}
.title {
  min-width: 0;
  flex: 1;
  overflow: hidden;
  color: var(--ws-text-muted);
  font-size: 10px;
  text-overflow: ellipsis;
  white-space: nowrap;
}
</style>
