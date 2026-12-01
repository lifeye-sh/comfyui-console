<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { layoutActions, type LayoutAction } from './nodeLayout'

const props = defineProps<{
  selectedCount: number
  generatorCount: number
  mediaCount?: number
  videoCount?: number
  editorClipCount?: number
  dockOpen?: boolean
  mergingVideos?: boolean
  isPhone?: boolean
  running: boolean
  copyNotice: string
  layoutReason: (action: LayoutAction) => string | undefined
}>()
const emit = defineEmits<{ run: []; clear: []; copy: []; duplicate: []; remove: []; attachAssistant: []; mergeVideos: []; addToEditor: []; editNode: []; labels: [event: MouseEvent]; align: [action: LayoutAction] }>()
const layoutRoot = ref<HTMLElement>()
const trigger = ref<HTMLButtonElement>()
const layoutOpen = ref(false)
const options = computed(() => (Object.keys(layoutActions) as LayoutAction[]).map(action => ({
  action, label: layoutActions[action].label, reason: props.layoutReason(action),
})))
const hints = computed(() => [...new Set(options.value.flatMap(option => option.reason ? [option.reason] : []))])

function closeLayout(returnFocus = false) {
  layoutOpen.value = false
  if (returnFocus) trigger.value?.focus()
}
function choose(action: LayoutAction) {
  emit('align', action)
  closeLayout(true)
}
function onPointerDown(event: PointerEvent) {
  if (layoutOpen.value && event.target instanceof Node && !layoutRoot.value?.contains(event.target)) closeLayout()
}
function onFocusOut(event: FocusEvent) {
  if (event.relatedTarget instanceof Node && !layoutRoot.value?.contains(event.relatedTarget)) closeLayout()
}
watch(() => props.selectedCount, count => { if (count < 2) closeLayout() })
onMounted(() => document.addEventListener('pointerdown', onPointerDown))
onBeforeUnmount(() => document.removeEventListener('pointerdown', onPointerDown))
</script>

<template>
  <div v-if="selectedCount > 0" class="run-bar" :class="{ 'above-editor-dock': dockOpen }" role="group" aria-label="已选节点操作">
    <span role="status"><template v-if="copyNotice">{{ copyNotice }}</template><template v-else>已选 <b>{{ selectedCount }}</b> 个节点</template></span>
    <div v-if="selectedCount > 1" ref="layoutRoot" class="layout-root" @focusout="onFocusOut" @keydown.esc.stop.prevent="closeLayout(true)">
      <button ref="trigger" class="tag" type="button" :aria-expanded="layoutOpen" @click="layoutOpen = !layoutOpen">整理</button>
      <div v-if="layoutOpen" class="layout-panel" role="group" aria-label="对齐与分布">
        <button v-for="option in options" :key="option.action" type="button"
          :disabled="!!option.reason" :title="option.reason" @click="choose(option.action)">{{ option.label }}</button>
        <small v-for="hint in hints" :key="hint">{{ hint }}</small>
      </div>
    </div>
    <button v-if="isPhone && selectedCount === 1" class="tag" type="button" @click="emit('editNode')">编辑节点</button>
    <button class="tag" type="button" @click="emit('labels', $event)">设置标签</button>
    <button class="tag" type="button" title="复制节点，可在本标签页的其他画布粘贴（Ctrl / ⌘ + C）" @click="emit('copy')">复制</button>
    <button class="tag" type="button" title="创建副本（Ctrl / ⌘ + D）" @click="emit('duplicate')">创建副本</button>
    <button class="tag remove" type="button" title="删除所选节点（Delete）" @click="emit('remove')">删除</button>
    <button v-if="mediaCount" class="tag" type="button" title="将选中的图片/视频节点添加到小映附件" @click="emit('attachAssistant')">
      ✦ 加到小映 ({{ mediaCount }})
    </button>
    <button
      v-if="(editorClipCount ?? 0) >= 1"
      class="go"
      type="button"
      title="按选中顺序加入画布底部剪辑时间轴"
      @click="emit('addToEditor')"
    >
      ＋ 加入剪辑 ({{ editorClipCount }})
    </button>
    <button
      v-if="(videoCount ?? 0) >= 2"
      class="tag"
      type="button"
      :disabled="mergingVideos"
      title="按选中顺序一键合并生成新视频（跳过时间轴）"
      @click="emit('mergeVideos')"
    >
      {{ mergingVideos ? '合并中…' : `快速合并 (${videoCount})` }}
    </button>
    <button v-if="generatorCount" class="go" type="button" :disabled="running" @click="emit('run')">
      {{ running ? '提交中…' : `运行生成节点 (${generatorCount})` }}
    </button>
    <button class="clear" type="button" title="取消选择" aria-label="取消选择" @click="emit('clear')">✕</button>
  </div>
</template>

<style scoped>
.run-bar {
  position: absolute;
  z-index: 41;
  left: 50%;
  bottom: 78px;
  transform: translateX(-50%);
  max-width: calc(100% - 20px);
  width: max-content;
  flex-wrap: wrap;
  justify-content: center;
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px 10px;
  color: var(--ws-text);
  background: var(--ws-surface-strong);
  border: 1px solid color-mix(in srgb, var(--ws-primary) 45%, var(--ws-border-strong));
  border-radius: 12px;
  box-shadow: 0 18px 48px rgba(0, 0, 0, 0.5);
  font-size: 12px;
}
.run-bar.above-editor-dock {
  bottom: 150px;
}
.run-bar b {
  color: var(--ws-primary);
}
.tag {
  padding: 5px 9px;
  color: var(--ws-text);
  background: var(--ws-surface-soft);
  border: 1px solid var(--ws-border);
  border-radius: 7px;
  cursor: pointer;
}
.tag.remove { color: var(--ws-danger); }
.layout-root { position: relative; }
.layout-panel {
  position: absolute;
  bottom: calc(100% + 10px);
  left: 0;
  display: grid;
  grid-template-columns: repeat(2, max-content);
  gap: 2px;
  padding: 6px;
  background: var(--ws-surface-strong);
  border: 1px solid var(--ws-border);
  border-radius: 9px;
  box-shadow: 0 6px 22px #0005;
}
.layout-panel button {
  padding: 6px 10px;
  color: var(--ws-text);
  font: inherit;
  border: 0;
  border-radius: 4px;
  background: transparent;
  cursor: pointer;
}
.layout-panel button:enabled:hover { background: var(--ws-selected); }
.layout-panel button:disabled { color: var(--ws-text-subtle); cursor: default; }
.layout-panel small { grid-column: 1 / -1; color: var(--ws-text-muted); text-align: center; }
.go {
  padding: 6px 16px;
  color: var(--ws-on-primary);
  font-size: 12px;
  font-weight: 700;
  cursor: pointer;
  background: var(--ws-primary);
  border: 0;
  border-radius: 9px;
}
.go:hover:not(:disabled) {
  background: var(--ws-primary-strong);
}
.go:disabled {
  opacity: 0.55;
  cursor: default;
}
.clear {
  display: grid;
  place-items: center;
  width: 24px;
  height: 24px;
  color: var(--ws-text-subtle);
  font-size: 11px;
  cursor: pointer;
  background: transparent;
  border: 0;
  border-radius: 7px;
}
.clear:hover {
  color: var(--ws-text);
  background: var(--ws-surface-soft);
}
@media (max-width: 767px) {
  .run-bar {
    bottom: calc(68px + var(--safe-bottom, 0px));
    max-width: calc(100vw - 16px);
    gap: 6px;
    padding: 7px 9px;
  }
  .tag, .go {
    min-height: 34px;
  }
}
</style>
