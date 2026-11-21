<script setup lang="ts">
// 便签节点：纯文字，自由备注。
import { computed, inject, onUpdated, ref, watch } from 'vue'
import { Handle, Position, useVueFlow } from '@vue-flow/core'
import { NodeResizer } from '@vue-flow/node-resizer'
import { CANVAS_API_KEY, type CanvasNodeData } from './context'

const props = defineProps<{ id: string; data: CanvasNodeData }>()
const api = inject(CANVAS_API_KEY)!
const { findNode } = useVueFlow()

const text = computed(() => String(props.data.canvas.payload?.text || ''))
const rows = computed(() => Math.min(8, Math.max(2, Math.ceil(text.value.length / 18))))

function onInput(ev: Event) {
  api.updatePayload(props.id, { text: (ev.target as HTMLTextAreaElement).value }, { silent: true })
}

/* ── 手动调整大小（m04312-2）：NodeResizer 拖拽 → payload.width/height 持久化 ── */
function onResizeEnd(ev: { params?: { width?: number; height?: number } }) {
  const w = Math.round(Number(ev?.params?.width) || 0)
  const h = Math.round(Number(ev?.params?.height) || 0)
  if (w >= 140 || h >= 80) {
    const n: any = findNode(props.id)
    if (n) {
      n.width = w || n.width
      n.height = h || n.height
    }
    api.updatePayload(props.id, { width: w || undefined, height: h || undefined }, { silent: false })
  }
}

/* 手柄错位根治（m06814-2）：便签高度随 rows 变化，实测尺寸同步 wrapper。 */
const el = ref<HTMLElement | null>(null)
function syncWrapperSize() {
  if (!el.value) return
  const rect = el.value.getBoundingClientRect()
  const w = Math.round(rect.width)
  const h = Math.round(rect.height)
  if (w < 40 || h < 40) return
  const n: any = findNode(props.id)
  if (!n || ((n.dimensions?.width || 0) === w && (n.dimensions?.height || 0) === h)) return
  n.dimensions = { ...(n.dimensions || {}), width: w, height: h }
  n.style = { ...(n.style || {}), width: `${w}px`, height: `${h}px` }
}
watch([text], () => { requestAnimationFrame(syncWrapperSize) }, { flush: 'post' })
onUpdated(() => { requestAnimationFrame(syncWrapperSize) })
</script>

<template>
  <div ref="el" class="note-node">
    <NodeResizer :node-id="id" :min-width="140" :min-height="80" :is-visible="true" handle-class-name="fc-resize-handle" line-class-name="fc-resize-line" @resize-end="onResizeEnd" />
    <div class="cap">
      <span>便签</span>
      <button class="del" title="删除节点" @click.stop="api.removeNode(id)">✕</button>
    </div>
    <textarea
      class="txt"
      :rows="rows"
      :value="text"
      placeholder="写点什么…"
      spellcheck="false"
      @input="onInput"
      @mousedown.stop
      @keydown.stop
    />
    <Handle id="out" type="source" :position="Position.Right" />
  </div>
</template>

<style scoped>
.note-node {
  width: 170px;
  min-width: 140px;
  min-height: 80px;
  overflow: hidden;
  background: color-mix(in srgb, var(--ws-warning) 7%, var(--ws-surface));
  border: 1px dashed color-mix(in srgb, var(--ws-warning) 45%, var(--ws-border));
  border-radius: 10px;
  font-size: 12px;
}
.cap {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 6px 8px 0;
  color: var(--ws-warning);
  font-size: 10px;
  font-weight: 700;
  letter-spacing: 0.08em;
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
}
.del:hover {
  color: var(--ws-text);
  background: var(--ws-surface-soft);
}
/* NodeResizer 视觉（m04312-2）：薄荷绿手柄与边线 */
.note-node :deep(.vue-flow__resize-control.handle) {
  width: 9px;
  height: 9px;
  background: var(--ws-primary);
  border: 1.5px solid var(--ws-surface);
  border-radius: 2px;
}
.note-node :deep(.vue-flow__resize-control.line) {
  border-color: color-mix(in srgb, var(--ws-primary) 55%, transparent);
}
.txt {
  width: calc(100% - 14px);
  margin: 6px 7px 7px;
  padding: 6px 7px;
  color: var(--ws-text);
  font: inherit;
  line-height: 1.55;
  resize: none; /* 尺寸调整统一走 NodeResizer 手柄（m04312-2） */
  height: calc(100% - 62px); /* 纵向跟节点高度伸缩 */
  background: transparent;
  border: 0;
}
.txt:focus {
  outline: none;
}
</style>
