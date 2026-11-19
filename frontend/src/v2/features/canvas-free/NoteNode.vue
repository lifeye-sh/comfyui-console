<script setup lang="ts">
// 便签节点：纯文字，自由备注。
import { computed, inject, ref } from 'vue'
import { Handle, Position } from '@vue-flow/core'
import { CANVAS_API_KEY, type CanvasNodeData } from './context'

const props = defineProps<{ id: string; data: CanvasNodeData }>()
const api = inject(CANVAS_API_KEY)!

const text = computed(() => String(props.data.canvas.payload?.text || ''))
const rows = computed(() => Math.min(8, Math.max(2, Math.ceil(text.value.length / 18))))

function onInput(ev: Event) {
  api.updatePayload(props.id, { text: (ev.target as HTMLTextAreaElement).value }, { silent: true })
}
</script>

<template>
  <div class="note-node">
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
    <Handle type="source" :position="Position.Right" />
  </div>
</template>

<style scoped>
.note-node {
  width: 170px;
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
.txt {
  width: calc(100% - 14px);
  margin: 6px 7px 7px;
  padding: 6px 7px;
  color: var(--ws-text);
  font: inherit;
  line-height: 1.55;
  resize: vertical;
  background: transparent;
  border: 0;
}
.txt:focus {
  outline: none;
}
</style>
