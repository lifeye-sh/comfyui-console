<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import type { Choices, Conflict } from './canvasDraft'
import type { StoredDraft } from './canvasDraftStorage'

const props = defineProps<{ conflicts: Conflict[]; drafts: StoredDraft[] }>()
const emit = defineEmits<{ resolve: [Choices]; restore: [StoredDraft]; close: [] }>()
const panel = ref<HTMLDialogElement>()
const choices = ref<Choices>({})
watch(() => props.conflicts, () => { choices.value = {} })
const ready = computed(() => props.conflicts.every(c => choices.value[c.key]))
onMounted(() => panel.value?.showModal())
function display(v: unknown) {
  if (v === undefined) return '已删除'
  if (v === null) return '未设置'
  return typeof v === 'string' ? v || '空文本' : JSON.stringify(v, null, 2)
}
</script>
<template>
  <dialog ref="panel" class="draft-panel" aria-labelledby="draft-title" @cancel.prevent="!conflicts.length && emit('close')">
    <template v-if="conflicts.length">
      <h2 id="draft-title">选择要保留的修改</h2>
      <p>下列内容在两个页面中同时发生了修改。其他字段将自动合并。</p>
      <fieldset v-for="c in conflicts" :key="c.key">
        <legend>{{ c.label }}</legend>
        <label><input v-model="choices[c.key]" type="radio" :name="c.key" value="local" />本机修改<pre>{{ display(c.local) }}</pre></label>
        <label><input v-model="choices[c.key]" type="radio" :name="c.key" value="remote" />服务器修改<pre>{{ display(c.remote) }}</pre></label>
      </fieldset>
      <button :disabled="!ready" type="button" @click="emit('resolve', choices)">应用并保存</button>
    </template>
    <template v-else>
      <h2 id="draft-title">其他页面的未同步草稿</h2>
      <p>选择草稿后，其修改会与当前画布合并。</p>
      <button v-for="r in drafts" :key="r.key" type="button" @click="emit('restore', r)">恢复 {{ new Date(r.time).toLocaleString() }} 的草稿</button>
      <button type="button" @click="emit('close')">关闭</button>
    </template>
  </dialog>
</template>
<style scoped>
.draft-panel { width: min(620px, 90vw); max-height: 80vh; overflow: auto; border: 1px solid var(--ws-border); border-radius: 12px; padding: 20px; color: var(--ws-text); background: var(--ws-surface); }
.draft-panel::backdrop { background: #10141ac4; }
h2 { margin: 0 0 8px; font-size: 18px; }
p { margin: 0 0 16px; color: var(--ws-text-muted); }
fieldset { margin: 0 0 12px; border: 1px solid var(--ws-border); }
label { display: block; padding: 6px; }
pre { white-space: pre-wrap; overflow-wrap: anywhere; max-height: 100px; overflow: auto; margin: 4px 0 0 20px; }
button { padding: 6px 10px; margin: 2px; border-radius: 5px; background: var(--ws-surface-soft); border: 1px solid var(--ws-border); color: inherit; cursor: pointer; }
button:disabled { opacity: .5; cursor: default; }
</style>
