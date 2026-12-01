<script setup lang="ts">
// 便签节点：纯文字，自由备注。
import { computed, inject } from 'vue'
import { Handle, Position } from '@vue-flow/core'
import { NodeResizer } from '@vue-flow/node-resizer'
import AutoSizeButton from './AutoSizeButton.vue'
import { useNodeSize } from './useNodeSize'
import { CANVAS_API_KEY, type CanvasNodeData } from './context'

const props = defineProps<{ id: string; data: CanvasNodeData; selected?: boolean }>()
const api = inject(CANVAS_API_KEY)!
const { sizeStyle, onResizing, onResizeEnd, restoreAutoSize } = useNodeSize(props, api)

const text = computed(() => String(props.data.canvas.payload?.text || ''))
const rows = computed(() => Math.min(8, Math.max(2, Math.ceil(text.value.length / 18))))

function onInput(ev: Event) {
  api.updatePayload(props.id, { text: (ev.target as HTMLTextAreaElement).value }, { silent: true })
}
</script>

<template>
  <div class="note-node" :style="sizeStyle" :class="{ 'fixed-height': sizeStyle.height }">
    <NodeResizer v-if="!api.readOnly" :node-id="id" :min-width="140" :min-height="80" :is-visible="selected" :auto-scale="false" handle-class-name="fc-resize-handle" line-class-name="fc-resize-line" @resize="onResizing" @resize-end="onResizeEnd" />
    <div class="cap">
      <span>便签</span>
      <AutoSizeButton v-if="!api.readOnly && selected && (sizeStyle.width || sizeStyle.height)" @reset="restoreAutoSize" />
      <button v-if="!api.readOnly" class="del" title="删除节点" @click.stop="api.removeNode(id)">✕</button>
    </div>
    <textarea
      class="txt"
      :readonly="api.readOnly"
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
  box-sizing: border-box;
  contain: layout style;
  display: flex;
  flex-direction: column;
  width: 170px;
  min-width: 140px;
  min-height: 80px;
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
  box-sizing: border-box;
  width: calc(100% - 14px);
  margin: 6px 7px 7px;
  padding: 6px 7px;
  color: var(--ws-text);
  font: inherit;
  line-height: 1.55;
  resize: none; /* 尺寸调整统一走 NodeResizer 手柄（m04312-2） */
  background: transparent;
  border: 0;
}
.fixed-height .txt {
  flex: 1 1 0;
  min-height: 0;
}
@supports (field-sizing: content) {
  .note-node:not(.fixed-height) .txt {
    field-sizing: content;
    min-height: calc(2lh + 12px);
    max-height: calc(8lh + 12px);
  }
}
.txt:focus {
  outline: none;
}
</style>
