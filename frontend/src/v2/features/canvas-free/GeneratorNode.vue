<script setup lang="ts">
// 生成节点：绑定系统工作流库的本地工作流版本 + 提示词 → Run 提交平台队列。
import { computed, inject } from 'vue'
import { Handle, Position } from '@vue-flow/core'
import { CANVAS_API_KEY, type CanvasNodeData } from './context'

const props = defineProps<{ id: string; data: CanvasNodeData }>()
const api = inject(CANVAS_API_KEY)!

const payload = computed(() => (props.data.canvas?.payload ?? {}) as Record<string, any>)
const wfVersionId = computed(() => payload.value.workflow_version_id ?? null)
const wfName = computed(() => payload.value.workflow_name || '')
const wfVersionNo = computed(() => payload.value.workflow_version_no)
const prompt = computed(() => String(payload.value.prompt || ''))
const run = computed(() => (payload.value.run || null) as { status?: string; error?: string } | null)

const STATUS_META: Record<string, { label: string; className: string }> = {
  PENDING: { label: '排队中', className: 'pending' },
  QUEUED: { label: '排队中', className: 'pending' },
  DISPATCHING: { label: '调度中', className: 'pending' },
  RUNNING: { label: '生成中', className: 'running' },
  SUCCESS: { label: '已完成', className: 'success' },
  FAILED: { label: '失败', className: 'failed' },
  DRAFT: { label: '未入队', className: 'failed' },
}
const runMeta = computed(() => (run.value?.status ? STATUS_META[run.value.status] || null : null))

const rows = computed(() => Math.min(6, Math.max(3, Math.ceil(prompt.value.length / 28))))

function onInput(ev: Event) {
  api.updatePayload(props.id, { prompt: (ev.target as HTMLTextAreaElement).value }, { silent: true })
}
</script>

<template>
  <div class="gen-node" :data-status="run?.status || ''">
    <div class="head">
      <span class="chip">生成</span>
      <span v-if="runMeta" class="status" :class="runMeta.className">{{ runMeta.label }}</span>
      <button class="del" title="删除节点" @click.stop="api.removeNode(id)">✕</button>
    </div>
    <button class="wf" type="button" @click.stop="api.openWorkflowPicker(id)">
      <span v-if="wfVersionId" class="wf-on">
        <em>🟢</em>
        <b :title="wfName">{{ wfName || '本地工作流' }}<template v-if="wfVersionNo"> · v{{ wfVersionNo }}</template></b>
        <i>本机</i>
      </span>
      <span v-else class="wf-off">未选工作流 · 点击从系统工作流库选择</span>
      <span class="sw">切换</span>
    </button>
    <textarea
      class="prompt"
      :rows="rows"
      :value="prompt"
      placeholder="提示词…"
      spellcheck="false"
      @input="onInput"
      @mousedown.stop
      @keydown.stop
    />
    <div class="foot">
      <button v-if="wfVersionId" class="run" :disabled="run?.status === 'RUNNING'" @click.stop="api.runNode(id)">
        ▶ Run
      </button>
      <span v-else class="hint">选择工作流后可 Run</span>
      <span v-if="run?.error" class="err" :title="run.error">{{ String(run.error).slice(0, 60) }}</span>
    </div>
    <Handle type="target" :position="Position.Left" />
    <Handle type="source" :position="Position.Right" />
  </div>
</template>

<style scoped>
.gen-node {
  width: 224px;
  overflow: hidden;
  background: var(--ws-surface);
  border: 1px solid color-mix(in srgb, var(--ws-primary) 30%, var(--ws-border));
  border-radius: 12px;
  font-size: 12px;
  transition: border-color 0.12s ease;
}
.gen-node:hover {
  border-color: color-mix(in srgb, var(--ws-primary) 55%, var(--ws-border));
}
.head {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 7px 9px 0;
}
.chip {
  padding: 2px 8px;
  color: var(--ws-on-primary);
  font-size: 10px;
  font-weight: 700;
  letter-spacing: 0.06em;
  background: color-mix(in srgb, var(--ws-primary) 26%, transparent);
  border-radius: 999px;
}
.status {
  margin-left: auto;
  padding: 2px 8px;
  font-size: 10px;
  font-weight: 700;
  border-radius: 999px;
}
.status.pending {
  color: var(--ws-warning);
  background: color-mix(in srgb, var(--ws-warning) 14%, transparent);
}
.status.running {
  color: var(--ws-info);
  background: color-mix(in srgb, var(--ws-info) 14%, transparent);
}
.status.success {
  color: var(--ws-success);
  background: color-mix(in srgb, var(--ws-success) 14%, transparent);
}
.status.failed {
  color: var(--ws-danger);
  background: color-mix(in srgb, var(--ws-danger) 14%, transparent);
}
.status + .del {
  margin-left: 0;
}
.del {
  margin-left: auto;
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
.gen-node:hover .del {
  opacity: 1;
}
.del:hover {
  color: var(--ws-text);
  background: var(--ws-surface-soft);
}
.wf {
  display: flex;
  align-items: center;
  gap: 8px;
  width: calc(100% - 16px);
  margin: 7px 8px 0;
  padding: 8px 9px;
  text-align: left;
  cursor: pointer;
  background: var(--ws-surface-soft);
  border: 1px solid var(--ws-border);
  border-radius: 9px;
  color: var(--ws-text);
  font-size: 11px;
}
.wf:hover {
  border-color: var(--ws-border-strong);
}
.wf-on {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  flex: 1;
}
.wf-on b {
  min-width: 0;
  overflow: hidden;
  font-weight: 600;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.wf-on i {
  flex: none;
  padding: 1px 6px;
  color: var(--ws-on-primary);
  font-size: 9px;
  font-style: normal;
  font-weight: 700;
  background: var(--ws-primary);
  border-radius: 999px;
}
.wf-off {
  flex: 1;
  color: var(--ws-text-subtle);
}
.sw {
  flex: none;
  color: var(--ws-primary);
  font-size: 10px;
}
.prompt {
  width: calc(100% - 16px);
  margin: 7px 8px 0;
  padding: 7px 9px;
  color: var(--ws-text);
  font: inherit;
  font-size: 11.5px;
  line-height: 1.5;
  resize: vertical;
  background: var(--ws-bg-elevated);
  border: 1px solid var(--ws-border);
  border-radius: 9px;
}
.prompt:focus {
  outline: none;
  border-color: var(--ws-border-strong);
}
.foot {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 7px 9px 9px;
}
.run {
  padding: 5px 16px;
  color: var(--ws-on-primary);
  font-size: 11px;
  font-weight: 700;
  cursor: pointer;
  background: var(--ws-primary);
  border: 0;
  border-radius: 8px;
}
.run:hover:not(:disabled) {
  background: var(--ws-primary-strong);
}
.run:disabled {
  opacity: 0.55;
  cursor: default;
}
.hint {
  color: var(--ws-text-subtle);
  font-size: 10px;
}
.err {
  min-width: 0;
  flex: 1;
  overflow: hidden;
  color: var(--ws-danger);
  font-size: 10px;
  text-overflow: ellipsis;
  white-space: nowrap;
}
</style>
