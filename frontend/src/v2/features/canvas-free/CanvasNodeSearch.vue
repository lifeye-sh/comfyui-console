<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useVueFlow } from '@vue-flow/core'
import { searchCanvasNodes } from './nodeSearch'

const props = defineProps<{ flowId: string; labels: { id: number; name: string }[]; disabled: boolean }>()
const { nodes, findNode, getViewport, setCenter, vueFlowRef } = useVueFlow(props.flowId)
const root = ref<HTMLElement>()
const trigger = ref<HTMLButtonElement>()
const input = ref<HTMLInputElement>()
const open = ref(false)
const query = ref('')
const active = ref(0)
const limit = ref(40)
const matches = computed(() => open.value ? searchCanvasNodes(nodes.value, props.labels, query.value) : [])
const activeId = computed(() => matches.value[active.value] && `canvas-match-${matches.value[active.value].id}`)
let flash: Animation | undefined

function close(returnFocus = false) {
  open.value = false
  if (returnFocus) trigger.value?.focus()
}
async function show() {
  if (props.disabled) return
  open.value = true
  await nextTick()
  input.value?.focus()
  input.value?.select()
}
async function locate(id: string) {
  const node = findNode(id)
  if (!node) return
  close(true)
  await setCenter(node.computedPosition.x + node.dimensions.width / 2,
    node.computedPosition.y + node.dimensions.height / 2, { zoom: getViewport().zoom })
  const element = vueFlowRef.value?.querySelector<HTMLElement>(`.vue-flow__node[data-id="${CSS.escape(id)}"]`)
  flash?.cancel()
  flash = element?.animate([
    { outline: '3px solid var(--ws-primary)', outlineOffset: '5px', opacity: 1, offset: 0 },
    { outline: '3px solid var(--ws-primary)', outlineOffset: '5px', opacity: 1, offset: 0.8 },
    { outline: '3px solid transparent', outlineOffset: '5px' },
  ], { duration: 1800 })
}
function onInputKey(e: KeyboardEvent) {
  if (e.isComposing || e.keyCode === 229) return
  if (e.key === 'Enter') {
    e.preventDefault()
    const match = matches.value[active.value]
    if (match) void locate(match.id)
  } else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
    e.preventDefault()
    const count = matches.value.length
    if (!count) return
    active.value = (active.value + (e.key === 'ArrowDown' ? 1 : count - 1)) % count
    limit.value = Math.max(limit.value, active.value + 1)
    void nextTick(() => document.getElementById(activeId.value || '')?.scrollIntoView({ block: 'nearest' }))
  }
}
function shortcut(e: KeyboardEvent) {
  if (e.defaultPrevented || e.isComposing || e.shiftKey || e.altKey || !(e.ctrlKey || e.metaKey)
    || e.key.toLowerCase() !== 'f' || props.disabled) return
  const target = e.target
  if (!(target instanceof Element) || (target !== document.body && !root.value?.closest('.fc')?.contains(target))) return
  if (target !== input.value && target.closest('input, textarea, select, [contenteditable]:not([contenteditable="false"]), [role="textbox"], [role="dialog"]')) return
  if (document.querySelector('[aria-modal="true"], dialog[open]')) return
  e.preventDefault()
  void show()
}
function outside(e: PointerEvent) {
  if (open.value && e.target instanceof Node && !root.value?.contains(e.target)) close()
}
function onFocusOut(e: FocusEvent) {
  if (e.relatedTarget instanceof Node && !root.value?.contains(e.relatedTarget)) close()
}
watch(query, () => { active.value = 0; limit.value = 40 })
watch(matches, list => { active.value = Math.min(active.value, Math.max(0, list.length - 1)) })
watch(() => props.disabled, disabled => { if (disabled) close() })
onMounted(() => {
  window.addEventListener('keydown', shortcut)
  document.addEventListener('pointerdown', outside)
})
onBeforeUnmount(() => {
  window.removeEventListener('keydown', shortcut)
  document.removeEventListener('pointerdown', outside)
  flash?.cancel()
})
</script>

<template>
  <div ref="root" class="node-search" @keydown.esc.stop.prevent="close(true)" @focusout="onFocusOut">
    <button ref="trigger" type="button" class="trigger" aria-label="查找节点" title="查找节点（Ctrl / ⌘ + F）"
      :aria-expanded="open" :disabled="disabled" @click="open ? close(true) : show()">
      <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true"><circle cx="8.5" cy="8.5" r="5.5" /><path d="m13 13 4.5 4.5" /></svg>
      <span>查找节点</span>
    </button>
    <section v-if="open" class="finder" aria-label="在当前画布查找">
      <div class="input-row">
        <input ref="input" v-model="query" role="combobox" aria-label="搜索当前画布节点" aria-autocomplete="list"
          aria-controls="canvas-matches" :aria-activedescendant="activeId" aria-expanded="true"
          placeholder="搜索标题、正文、标签或编号" @keydown="onInputKey" />
        <button type="button" aria-label="关闭查找" @click="close(true)">×</button>
      </div>
      <p role="status">{{ !query.trim() ? '输入关键词查找本画布中的节点' : matches.length ? matches.length + ' 个匹配节点' : '没有匹配的节点' }}</p>
      <div id="canvas-matches" role="listbox" aria-label="匹配节点" class="results">
        <button v-for="(match, index) in matches.slice(0, limit)" :id="'canvas-match-' + match.id" :key="match.id"
          type="button" role="option" tabindex="-1" :aria-selected="index === active" :class="{ active: index === active }"
          @pointerdown.prevent @click="locate(match.id)">
          <span class="caption">{{ match.kind }} · #{{ match.id }}</span>
          <strong>{{ match.title }}</strong><span v-if="match.detail" class="detail">{{ match.detail }}</span>
        </button>
      </div>
      <button v-if="matches.length > limit" type="button" class="more" @click="limit += 40">显示更多</button>
    </section>
  </div>
</template>

<style scoped>
.node-search { position: relative; flex: none; }
.node-search button { color: var(--ws-text); font: inherit; cursor: pointer; }
.trigger { display: flex; align-items: center; gap: 5px; padding: 5px 8px; background: var(--ws-surface); border: 1px solid var(--ws-border); border-radius: 6px; font-size: 12px !important; }
.trigger svg { width: 14px; height: 14px; }
.trigger:hover, .trigger[aria-expanded="true"] { border-color: var(--ws-primary); }
.finder { position: absolute; top: calc(100% + 9px); left: 0; z-index: 65; display: grid; width: min(330px, calc(100vw - 24px)); padding: 10px; background: var(--ws-surface-strong); border: 1px solid var(--ws-border-strong); border-radius: 9px; box-shadow: 0 10px 32px #0005; }
.input-row { display: flex; gap: 6px; }
.input-row input { min-width: 0; flex: 1; padding: 7px; color: var(--ws-text); background: var(--ws-surface-soft); border: 1px solid var(--ws-border); border-radius: 5px; font-size: 13px; }
.input-row button, .more { border: 0; border-radius: 4px; background: transparent; }
.finder p, .caption, .detail { color: var(--ws-text-muted); font-size: 11px; }
.finder p { margin: 8px 2px 4px; }
.results { max-height: min(45vh, 380px); overflow-y: auto; }
.results button { display: grid; width: 100%; gap: 3px; padding: 6px 8px; text-align: left; background: transparent; border: 0; border-radius: 4px; }
.results button:hover, .results button.active { background: var(--ws-selected); }
.results strong, .detail { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.results strong { font-size: 13px; }
.more { padding: 6px; }
@media (max-width: 650px) {
  .trigger span { display: none; }
  .finder { position: fixed; top: 46px; left: 12px; }
}
</style>
