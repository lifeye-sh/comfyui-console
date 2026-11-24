<script setup lang="ts">
// 自由标签弹层：给当前选中节点打标 / 批量打标；标签随建随删、仅组织用途（不校验领域）。
import { computed, nextTick, ref, watch } from 'vue'

const props = defineProps<{
  open: boolean
  x: number
  y: number
  labels: { id: number; name: string; color: string }[]
  targetCount: number
  labelCounts: Map<number, number>
}>()
const emit = defineEmits<{
  close: []
  toggle: [labelId: number]
  create: [name: string]
  deleteLabel: [labelId: number]
}>()

const newName = ref('')
const dialog = ref<HTMLElement | null>(null)
let opener: HTMLElement | null = null
watch(() => props.open, async open => {
  newName.value = ''
  if (open) {
    opener = document.activeElement instanceof HTMLElement ? document.activeElement : null
    await nextTick()
    dialog.value?.focus()
  } else if (opener?.isConnected) opener.focus({ preventScroll: true })
})

const layerStyle = computed(() => ({
  left: `${Math.max(8, props.x)}px`,
  top: `${Math.max(8, props.y)}px`,
}))

function submitCreate() {
  const clean = newName.value.trim()
  if (!clean) return
  emit('create', clean)
  newName.value = ''
}

function hex(color: string | undefined) {
  return /^#[0-9a-fA-F]{3,8}$/.test(color || '') ? color : '#a7d8d1'
}
</script>

<template>
  <Teleport to="body">
    <div v-if="open" class="label-scrim" @click="emit('close')" />
    <div v-if="open" ref="dialog" class="label-pop v2-theme" tabindex="-1" role="dialog" aria-label="设置节点标签" :style="layerStyle" @click.stop @keydown.esc.stop="emit('close')">
      <div class="cap">
        <b>设置标签</b>
        <span v-if="targetCount > 1">应用到 {{ targetCount }} 个节点</span>
      </div>
      <div v-if="labels.length" class="list">
        <div v-for="lb in labels" :key="lb.id" class="row">
          <label>
            <input
              type="checkbox"
              :checked="targetCount > 0 && labelCounts.get(lb.id) === targetCount"
              :indeterminate="labelCounts.has(lb.id) && (labelCounts.get(lb.id) ?? 0) < targetCount"
              @change="emit('toggle', lb.id)"
            />
            <span class="dot" :style="{ background: hex(lb.color) }" />
            <span class="name">{{ lb.name }}</span>
          </label>
          <button class="del" type="button" :aria-label="'删除项目标签 ' + lb.name" title="删除项目标签" @click="emit('deleteLabel', lb.id)">✕</button>
        </div>
      </div>
      <p v-else class="empty">还没有标签，新建一个开始组织画布。</p>
      <form class="new" @submit.prevent="submitCreate">
        <input v-model="newName" placeholder="新标签名…" maxlength="64" />
        <button type="submit" :disabled="!newName.trim()">新建</button>
      </form>
    </div>
  </Teleport>
</template>

<style scoped>
.label-scrim {
  position: fixed;
  z-index: 1290;
  inset: 0;
}
.label-pop {
  position: fixed;
  z-index: 1291;
  width: 264px;
  max-height: 380px;
  display: grid;
  grid-template-rows: auto minmax(0, 1fr) auto;
  overflow: hidden;
  color: var(--ws-text);
  background: var(--ws-surface-strong);
  border: 1px solid var(--ws-border-strong);
  border-radius: 12px;
  box-shadow: 0 24px 64px rgba(0, 0, 0, 0.55);
  font-size: 12px;
}
.cap {
  padding: 10px 12px 8px;
  display: grid;
  gap: 2px;
}
.cap b {
  font-size: 12px;
}
.cap span {
  color: var(--ws-text-subtle);
  font-size: 10px;
}
.list {
  overflow: auto;
  padding: 2px 6px 6px;
}
.row {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 6px;
  cursor: pointer;
  border-radius: 8px;
}
.row:hover {
  background: var(--ws-surface-soft);
}
.row label {
  display: flex;
  flex: 1;
  align-items: center;
  gap: 8px;
  min-width: 0;
  cursor: pointer;
}
.row input {
  accent-color: var(--ws-primary);
}
.dot {
  width: 8px;
  height: 8px;
  border-radius: 999px;
  flex: none;
}
.name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.del {
  display: grid;
  place-items: center;
  width: 20px;
  height: 20px;
  color: var(--ws-text-subtle);
  font-size: 10px;
  cursor: pointer;
  background: transparent;
  border: 0;
  border-radius: 6px;
  opacity: 0;
}
.row:hover .del, .row:focus-within .del {
  opacity: 1;
}
.empty {
  padding: 4px 12px 10px;
  color: var(--ws-text-subtle);
  font-size: 11px;
}
.new {
  display: flex;
  gap: 6px;
  padding: 8px 10px 10px;
  border-top: 1px solid var(--ws-border);
}
.new input {
  flex: 1;
  min-width: 0;
  padding: 6px 9px;
  color: var(--ws-text);
  font: inherit;
  background: var(--ws-bg-elevated);
  border: 1px solid var(--ws-border);
  border-radius: 8px;
}
.new input:focus {
  outline: none;
  border-color: var(--ws-border-strong);
}
.new button {
  padding: 6px 12px;
  color: var(--ws-on-primary);
  font-weight: 700;
  font-size: 11px;
  cursor: pointer;
  background: var(--ws-primary);
  border: 0;
  border-radius: 8px;
}
.new button:disabled {
  opacity: 0.45;
}
</style>
