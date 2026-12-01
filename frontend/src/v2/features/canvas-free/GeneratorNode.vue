<script setup lang="ts">
// 生成节点：绑定系统工作流库的本地工作流版本 + 提示词 + 参数面板 → Run 提交平台队列。
// 参数面板（RFC §13 / m02562 反馈）：选定工作流后拉取 param_schema，
// 渲染可编辑参数（size/int/float/bool/select/text）；媒体参数由画布连线自动填充（只读显示）。
import { computed, inject, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { Handle, Position, useVueFlow } from '@vue-flow/core'
import { NodeResizer } from '@vue-flow/node-resizer'
import { taskApi } from '@/api/modules'
import { getSelectOptionsCached, getWorkflowVersionCached } from './canvasResourceCache'
import { activeStatuses, statusMeta } from '../tasks/model'
import MediaInputSlots from './MediaInputSlots.vue'
import { canvasPromptParameter } from './workflowSwitch'
import type { ParameterConfig } from '../generation-config/model'
import AutoSizeButton from './AutoSizeButton.vue'
import { useNodeSize } from './useNodeSize'
import { CANVAS_API_KEY, type CanvasNodeData } from './context'
import GlobalAssetMentionPicker from './global-assets/GlobalAssetMentionPicker.vue'
import {
  collectCanvasMediaItems,
  insertMentionIntoPrompt,
  resolveAndFormatMentions,
  type MentionSelection,
} from './global-assets/mentionPrompt'

const props = defineProps<{ id: string; data: CanvasNodeData; selected?: boolean }>()
const api = inject(CANVAS_API_KEY)!
const { sizeStyle, onResizing, onResizeEnd, restoreAutoSize } = useNodeSize(props, api)

// Handles inside a manually sized, scrollable card move even when its wrapper size stays fixed.
const { updateNodeInternals, nodes, edges } = useVueFlow()
let scrollFrame = 0
function syncPortPositions() {
  if (!scrollFrame) scrollFrame = requestAnimationFrame(() => {
    scrollFrame = 0
    updateNodeInternals([props.id])
  })
}
onBeforeUnmount(() => cancelAnimationFrame(scrollFrame))

/* ── 取消（m05309-2）：排队中任务直接停 ── */
const cancelling = ref(false)

async function cancelRun() {
  const taskId = Number((payload.value.run as Record<string, any> | undefined)?.task_id)
  if (api.readOnly || !taskId || cancelling.value) return
  cancelling.value = true
  try {
    await taskApi.cancel(taskId)
    api.updatePayload(props.id, { run: { ...(payload.value.run as Record<string, any> || {}), status: 'CANCELLED', error: null } }, { silent: true })
  } catch (e: any) {
    api.updatePayload(props.id, { run: { ...(payload.value.run as Record<string, any> || {}), error: e?.response?.data?.message || e?.message || '取消失败' } }, { silent: true })
  } finally {
    cancelling.value = false
  }
}

const payload = computed(() => (props.data.canvas?.payload ?? {}) as Record<string, any>)
const wfVersionId = computed(() => payload.value.workflow_version_id ?? null)
const wfId = computed(() => payload.value.workflow_id ?? null)
const wfName = computed(() => payload.value.workflow_name || '')
const wfVersionNo = computed(() => payload.value.workflow_version_no)
const prompt = computed(() => String(payload.value.prompt || ''))
const run = computed(() => (payload.value.run || null) as { status?: string; error?: string } | null)
const params = computed(() => (payload.value.params || {}) as Record<string, any>)

const STATUS_META: Record<string, { label: string; className: string }> = {
  PENDING: { label: '排队中', className: 'pending' },
  QUEUED: { label: statusMeta.QUEUED.label, className: 'pending' },
  DISPATCHING: { label: '调度中', className: 'pending' },
  RUNNING: { label: '生成中', className: 'running' },
  FINALIZING: { label: '生成中', className: 'running' },
  SUCCESS: { label: '已完成', className: 'success' },
  FAILED: { label: '失败', className: 'failed' },
  CANCELLED: { label: '已取消', className: 'failed' },
  DRAFT: { label: '未入队', className: 'failed' },
}
const runMeta = computed(() => (run.value?.status ? STATUS_META[run.value.status] || null : null))

/** 可取消状态（m05309-2）：排队/调度/运行中的任务显示取消按钮；
 *  取消走任务管理同源端点 taskApi.cancel，无 bus 事件 → 主视图同步本地置 CANCELLED。 */
const cancellable = computed(() =>
  ['PENDING', 'QUEUED', 'DISPATCHING', 'RUNNING', 'FINALIZING'].includes(String(run.value?.status || '')),
)

// Board payloads can lag behind the task table after reload or a missed WS event.
watch(
  [() => Number(payload.value.run?.task_id || 0), () => activeStatuses.includes(String(run.value?.status || ''))],
  ([taskId, active], _, onCleanup) => {
    if (!taskId || !active) return
    let current = true
    let timer: ReturnType<typeof setTimeout> | undefined
    onCleanup(() => { current = false; clearTimeout(timer) })
    async function refreshStatus() {
      const observed = payload.value.run
      const status = observed?.status
      try {
        const task = await taskApi.get(taskId as number)
        const latest = payload.value.run
        if (current && latest === observed && latest?.status === status && task.id === taskId) {
          Object.assign(latest, { status: task.status, error: task.error || null })
        }
      } catch { /* Keep the last known state and retry while this task is active. */ }
      if (current) timer = setTimeout(refreshStatus, 5000)
    }
    void refreshStatus()
  },
  { immediate: true },
)

/* ── 参数 schema 拉取（选定工作流后） ─────────────────── */
type ParamSpec = Record<string, any>
const paramSpecs = ref<ParamSpec[]>([])
const schemaLoading = ref(false)
const schemaUnavailable = ref(false)
const schemaAttempt = ref(0)

/** select options_from 键 → 系统设置选项（与生成页 SelectSettings 同源，settingsApi.getSelectOptions） */
const selectSettings = ref<Record<string, { options?: Array<{ label: string; value: any }>; default_value?: any }>>({})

function resolveSelectOptions(spec: ParamSpec): Array<{ label: string; value: any }> {
  if ((spec.options || []).length) return spec.options
  const from = selectSettings.value[String(spec.options_from || '')]
  return from?.options || []
}

/** size 参数选项：与生成页同源（param_schema.options → settings[sizeSpec.options_from]），
 *  不再使用硬编码列表（硬编码值可能不在该工作流的合法选项内，Run 时被校验拒绝）。 */
function sizeOptions(spec: ParamSpec): Array<{ label: string; value: any }> {
  const opts = resolveSelectOptions(spec)
  if (opts.length) return opts
  // settings 未就绪时的兜底：仅当前默认值（保证至少能选/显示已选值）
  return spec.default ? [{ label: String(spec.default), value: spec.default }] : []
}

watch(
  [wfId, wfVersionId, schemaAttempt],
  async (_, __, onCleanup) => {
    let current = true
    onCleanup(() => { current = false })
    paramSpecs.value = []
    schemaUnavailable.value = false
    schemaLoading.value = false
    if (!wfId.value || !wfVersionId.value) return
    schemaLoading.value = true
    try {
      const detail = await getWorkflowVersionCached(wfId.value, wfVersionId.value, schemaAttempt.value > 0)
      if (current) paramSpecs.value = (detail?.param_schema || []) as ParamSpec[]
    } catch {
      if (current) schemaUnavailable.value = true
    } finally {
      if (current) schemaLoading.value = false
    }
  },
  { immediate: true },
)

// 系统设置选项字典（options_from 解析）：全画布共享缓存一次拉取
void getSelectOptionsCached().then((r) => { selectSettings.value = r || {} })

const primaryPrompt = computed(() => canvasPromptParameter(paramSpecs.value as ParameterConfig[]))
const editableSpecs = computed(() =>
  paramSpecs.value.filter(
    (s) => s && s.key && s.key !== (primaryPrompt.value?.key || 'prompt') && !['image', 'video', 'audio'].includes(String(s.type)),
  ),
)
function specValue(spec: ParamSpec): string {
  const v = params.value[spec.key]
  if (v === undefined || v === null || v === '') return '—'
  if (Array.isArray(v)) return v.length ? `素材 #${v.join(', #')}` : '—'
  return String(v)
}

function onParamInput(spec: ParamSpec, raw: string | boolean) {
  const patch: Record<string, any> = {}
  const kind = String(spec.type)
  if (raw === '') {
    patch[spec.key] = spec.default ?? null
  } else if (kind === 'int' || kind === 'seed') {
    const n = Number(raw)
    patch[spec.key] = Number.isFinite(n) ? Math.trunc(n) : null
  } else if (kind === 'float' || kind === 'slider') {
    const n = Number(raw)
    patch[spec.key] = Number.isFinite(n) ? n : null
  } else if (kind === 'bool') {
    patch[spec.key] = Boolean(raw)
  } else {
    patch[spec.key] = String(raw)
  }
  api.updatePayload(props.id, { params: { ...params.value, ...patch } })
}

const rows = computed(() => Math.min(6, Math.max(3, Math.ceil(prompt.value.length / 28))))

/* ── @引用全局角色 / 场景 / 道具 ───────────────────────── */
const promptEl = ref<HTMLTextAreaElement | null>(null)
const mentionOpen = ref(false)
const mentionQuery = ref('')
const mentionRange = ref<{ start: number; end: number } | null>(null)
const autoWireMentionRef = ref(true)
const imageRefPrompt = ref(true)
const mentionCanvasMedia = computed(() =>
  mentionOpen.value ? collectCanvasMediaItems(nodes.value, edges.value, props.id) : [],
)

function updatePromptValue(nextText: string) {
  const key = primaryPrompt.value?.key
  api.updatePayload(props.id, { prompt: nextText, ...(key ? { params: { ...params.value, [key]: nextText } } : {}) }, { silent: true })
}

function onInput(ev: Event) {
  const target = ev.target as HTMLTextAreaElement
  const value = target.value
  updatePromptValue(value)

  const cursor = target.selectionStart ?? value.length
  const before = value.slice(0, cursor)
  const hit = before.match(/@([^\s@,，。；;：:\n]{0,24})$/)
  if (hit) {
    mentionQuery.value = hit[1] || ''
    mentionRange.value = { start: cursor - hit[0].length, end: cursor }
    mentionOpen.value = true
  } else {
    mentionOpen.value = false
    mentionRange.value = null
  }
}

function toggleMentionButton() {
  if (api.readOnly) return
  if (mentionOpen.value) {
    mentionOpen.value = false
    return
  }
  const el = promptEl.value
  const pos = el?.selectionStart ?? prompt.value.length
  mentionQuery.value = ''
  mentionRange.value = { start: pos, end: pos }
  mentionOpen.value = true
}

async function applyMentionSelections(selections: MentionSelection[]) {
  if (!selections.length) return
  const basePrompt = prompt.value
  const range = mentionRange.value
  const useWire = autoWireMentionRef.value
  const useImageRef = imageRefPrompt.value
  mentionOpen.value = false
  mentionRange.value = null
  mentionQuery.value = ''

  const formatted = await resolveAndFormatMentions(
    api.attachGlobalAssetsToGenerator,
    props.id,
    selections,
    { wire: useWire, imageRefPrompt: useImageRef },
  )
  const latestPrompt = prompt.value
  const effectiveRange = latestPrompt === basePrompt ? range : null
  const { text: nextText, cursor } = insertMentionIntoPrompt(
    latestPrompt,
    formatted.text,
    effectiveRange,
    formatted.clauseMode,
  )
  updatePromptValue(nextText)

  void nextTick(() => {
    const el = promptEl.value
    if (el) {
      el.focus()
      el.setSelectionRange(cursor, cursor)
    }
  })
}
</script>

<template>
  <div class="gen-node" :style="sizeStyle" :data-status="run?.status || ''">
    <NodeResizer v-if="!api.readOnly" :node-id="id" :min-width="180" :min-height="120" :is-visible="selected" :auto-scale="false" handle-class-name="fc-resize-handle" line-class-name="fc-resize-line" @resize="onResizing" @resize-end="onResizeEnd" />
    <div class="gen-fields nowheel" @scroll.passive="syncPortPositions">
      <div class="head">
        <span class="chip">生成</span>
        <AutoSizeButton v-if="!api.readOnly && selected && (sizeStyle.width || sizeStyle.height)" @reset="restoreAutoSize" />
        <span v-if="runMeta" class="status" :class="runMeta.className">{{ runMeta.label }}</span>
        <button v-if="!api.readOnly" class="del" title="删除节点" @click.stop="api.removeNode(id)">✕</button>
      </div>
      <button class="wf" type="button" :disabled="api.readOnly" @click.stop="api.openWorkflowPicker(id)">
        <span v-if="wfVersionId" class="wf-on">
          <em>🟢</em>
          <b :title="wfName">{{ wfName || '本地工作流' }}<template v-if="wfVersionNo"> · v{{ wfVersionNo }}</template></b>
          <i>本机</i>
        </span>
        <span v-else class="wf-off">{{ api.readOnly ? '未选工作流' : '未选工作流 · 点击从系统工作流库选择' }}</span>
        <span v-if="!api.readOnly" class="sw">切换</span>
      </button>
      <div v-if="!api.readOnly" class="mention-bar" @mousedown.stop>
        <button type="button" class="mention-btn" title="引用本画布图片/视频或全局角色场景道具（支持混选，输入 @ 也可快速唤起）" @click.stop="toggleMentionButton">
          @ 引用图片/角色/场景
        </button>
        <label class="mention-wire" title="插入设定词的同时，自动创建并连入所有所选造型的参考图">
          <input v-model="autoWireMentionRef" type="checkbox" />
          <span>带图连线</span>
        </label>
      </div>
      <GlobalAssetMentionPicker
        :open="mentionOpen && !api.readOnly"
        :assets="api.globalAssets"
        :canvas-media="mentionCanvasMedia"
        :thumbs="api.globalAssetThumbs"
        :initial-query="mentionQuery"
        :auto-wire="autoWireMentionRef"
        :image-ref-prompt="imageRefPrompt"
        @update:auto-wire="autoWireMentionRef = $event"
        @update:image-ref-prompt="imageRefPrompt = $event"
        @close="mentionOpen = false"
        @confirm="applyMentionSelections"
      />
      <textarea
        ref="promptEl"
        class="prompt"
        :readonly="api.readOnly"
        :rows="rows"
        :value="prompt"
        placeholder="提示词…（输入 @ 可引用全局角色/场景/道具）"
        spellcheck="false"
        @input="onInput"
        @mousedown.stop
        @keydown.stop
      />
      <button v-if="schemaUnavailable" class="schema-retry nodrag" type="button" @click.stop="schemaAttempt++">无法读取工作流输入 · 重试</button>
      <MediaInputSlots :unavailable="schemaUnavailable" :node-id="id" :schema="paramSpecs" :version="wfVersionId" :params="params" :frame-overrides="payload.video_frame_overrides" :loading="schemaLoading" />
      <fieldset v-if="editableSpecs.length" class="params" :disabled="api.readOnly">
        <label v-for="spec in editableSpecs" :key="spec.key" class="param-row"
          :title="spec.help || `${spec.label || spec.key}（${spec.type}）`">
          <span class="k">{{ spec.label || spec.key }}</span>
          <!-- select：自带 options 或 options_from（系统设置 select-options）都给下拉 -->
          <select
            v-if="String(spec.type) === 'size' || (String(spec.type) === 'select' && resolveSelectOptions(spec).length)"
            class="v" :value="specValue(spec)" @change.stop="onParamInput(spec, ($event.target as HTMLSelectElement).value)"
            @mousedown.stop @keydown.stop>
            <option value="">未设置</option>
            <option v-for="opt in String(spec.type) === 'size'
              ? sizeOptions(spec)
              : resolveSelectOptions(spec)" :key="opt.value ?? opt" :value="opt.value ?? opt">{{ (opt.label ?? opt) }}</option>
          </select>
          <input v-else-if="['int', 'seed', 'float', 'slider'].includes(String(spec.type))" class="v num" type="number"
            :min="spec.min ?? undefined" :max="spec.max ?? undefined" :step="String(spec.type) === 'int' ? '1' : '0.1'"
            :value="params[spec.key] ?? spec.default ?? ''" placeholder="未设置"
            @change.stop="onParamInput(spec, ($event.target as HTMLInputElement).value)" @mousedown.stop @keydown.stop />
          <button v-else-if="String(spec.type) === 'bool'" class="v bool" type="button"
            :class="{ on: !!params[spec.key] }"
            @click.stop="onParamInput(spec, !params[spec.key])">{{ params[spec.key] ? '开' : '关' }}</button>
          <input v-else class="v" type="text" :value="params[spec.key] ?? spec.default ?? ''" placeholder="未设置"
            @change.stop="onParamInput(spec, ($event.target as HTMLInputElement).value)" @mousedown.stop @keydown.stop />
        </label>
      </fieldset>
      <div class="foot">
        <button
          v-if="wfVersionId && !api.readOnly"
          type="button"
          class="run nodrag"
          :disabled="run?.status === 'RUNNING' || run?.status === 'PENDING' || run?.status === 'QUEUED' || run?.status === 'DISPATCHING' || run?.status === 'FINALIZING'"
          @mousedown.stop
          @click.stop="api.runNode(id)"
        >
          ▶ Run
        </button>
        <span v-else-if="!api.readOnly" class="hint">选择工作流后可 Run</span>
        <button
          v-if="!api.readOnly && cancellable"
          type="button"
          class="cancel nodrag"
          :disabled="cancelling"
          title="取消排队中的任务（任务管理同一取消通道）"
          @mousedown.stop
          @click.stop="cancelRun"
        >
          {{ cancelling ? '取消中…' : '取消' }}
        </button>
        <span v-if="run?.error" class="err" :title="run.error">{{ String(run.error).slice(0, 60) }}</span>
      </div>
    </div>
    <Handle id="in" type="target" title="自动匹配输入" aria-label="自动匹配输入" :position="Position.Left" />
    <Handle id="out" type="source" :position="Position.Right" />
  </div>
</template>

<style scoped>
.gen-node {
  box-sizing: border-box;
  contain: layout style;
  width: 236px;
  min-width: 180px;
  min-height: 120px;
  background: var(--ws-surface);
  border: 1px solid color-mix(in srgb, var(--ws-primary) 30%, var(--ws-border));
  border-radius: 12px;
  font-size: 12px;
  transition: border-color 0.12s ease;
}
.gen-fields {
  height: 100%;
  overflow: auto;
  border-radius: inherit;
}
.gen-node:hover {
  border-color: color-mix(in srgb, var(--ws-primary) 55%, var(--ws-border));
}
.cancel {
  min-height: 30px;
  padding: 0 10px;
  color: var(--ws-danger);
  font-size: 11px;
  cursor: pointer;
  background: color-mix(in srgb, var(--ws-danger) 10%, transparent);
  border: 1px solid color-mix(in srgb, var(--ws-danger) 36%, transparent);
  border-radius: 8px;
}
.cancel:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}
.cancel:hover:not(:disabled) {
  background: color-mix(in srgb, var(--ws-danger) 20%, transparent);
}
/* NodeResizer 视觉（m04312-2）：薄荷绿手柄与边线 */
.gen-node :deep(.vue-flow__resize-control.handle) {
  width: 9px;
  height: 9px;
  background: var(--ws-primary);
  border: 1.5px solid var(--ws-surface);
  border-radius: 2px;
}
.gen-node :deep(.vue-flow__resize-control.line) {
  border-color: color-mix(in srgb, var(--ws-primary) 55%, transparent);
}
.head {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 7px 9px 0;
}
.head .auto-size {
  margin-left: 0;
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

.wf {
  display: flex;
  align-items: center;
  gap: 8px;
  width: calc(100% - 18px);
  min-height: 30px;
  padding: 4px 10px;
  color: var(--ws-text);
  background: var(--ws-surface-soft);
  border: 1px solid var(--ws-border);
  border-radius: 8px;
  cursor: pointer;
  margin: 7px 9px 0;
  text-align: left;
}
.wf b { overflow: hidden; white-space: nowrap; text-overflow: ellipsis; font-size: 12px; }
.wf i { color: var(--ws-success); font-size: 10px; font-style: normal; padding-left: 6px; white-space: nowrap; }
.wf-on { display: flex; align-items: center; gap: 5px; overflow: hidden; }
.wf-off { color: var(--ws-text-subtle); font-size: 11px; flex: 1; }
.sw { margin-left: auto; color: var(--ws-text-subtle); font-size: 10px; white-space: nowrap; }

.prompt {
  display: block;
  width: calc(100% - 18px);
  margin: 4px auto 0;
  box-sizing: border-box;
  padding: 8px 10px;
  color: var(--ws-text);
  background: var(--ws-surface-soft);
  border: 1px solid var(--ws-border);
  border-radius: 8px;
  font-size: 11px;
  line-height: 1.6;
  resize: none;
}
.mention-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  margin: 7px 9px 0;
}
.mention-btn {
  padding: 2px 7px;
  border-radius: 6px;
  border: 1px solid color-mix(in srgb, #a78bfa 45%, var(--ws-border));
  background: color-mix(in srgb, #a78bfa 12%, transparent);
  color: #dcd0ff;
  font-size: 10px;
  font-weight: 600;
  cursor: pointer;
}
.mention-wire {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 10px;
  color: var(--ws-text-muted);
  cursor: pointer;
}
.mention-pop {
  margin: 4px 9px 0;
  padding: 6px;
  border-radius: 9px;
  background: var(--ws-surface-strong);
  border: 1px solid var(--ws-border-strong);
  box-shadow: 0 12px 28px rgba(0, 0, 0, 0.48);
  display: grid;
  gap: 6px;
}
.mention-head {
  display: flex;
  gap: 4px;
}
.mention-head input {
  flex: 1;
  min-width: 0;
  padding: 4px 7px;
  border-radius: 6px;
  border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft);
  color: var(--ws-text);
  font-size: 11px;
}
.mention-head button {
  padding: 0 6px;
  border-radius: 6px;
  border: 1px solid var(--ws-border);
  background: transparent;
  color: var(--ws-text-muted);
  cursor: pointer;
}
.mention-empty {
  padding: 10px;
  text-align: center;
  font-size: 11px;
  color: var(--ws-text-muted);
}
.mention-list {
  max-height: 180px;
  overflow: auto;
  display: grid;
  gap: 4px;
}
.mention-item {
  border: 1px solid var(--ws-border);
  border-radius: 7px;
  background: var(--ws-surface-soft);
  overflow: hidden;
}
.mention-main {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 7px;
  padding: 5px 7px;
  border: 0;
  background: transparent;
  color: var(--ws-text);
  text-align: left;
  cursor: pointer;
}
.mention-main:hover {
  background: var(--ws-selected);
}
.mention-main img, .m-ico {
  width: 28px;
  height: 28px;
  border-radius: 5px;
  object-fit: cover;
  flex-shrink: 0;
  background: rgba(0, 0, 0, 0.25);
  display: grid;
  place-items: center;
}
.m-copy {
  min-width: 0;
  display: grid;
  gap: 1px;
}
.m-copy b {
  font-size: 11px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.m-copy small {
  font-size: 10px;
  color: var(--ws-text-muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.mention-vars {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  padding: 0 7px 6px;
}
.mention-vars button {
  padding: 2px 6px;
  border-radius: 999px;
  border: 1px solid var(--ws-border);
  background: var(--ws-surface);
  color: var(--ws-text-muted);
  font-size: 10px;
  cursor: pointer;
}
.mention-vars button:hover {
  color: var(--ws-text);
  border-color: var(--ws-primary);
}

@supports (field-sizing: content) {
  .prompt {
    field-sizing: content;
    min-height: calc(3lh + 18px);
    max-height: calc(6lh + 18px);
  }
}

.schema-retry { margin: 6px 9px 0; padding: 3px 6px; font-size: 10px; color: var(--ws-text); background: var(--ws-surface-soft); border: 1px solid var(--ws-border); border-radius: 4px; cursor: pointer; }
.params { min-width: 0; padding: 0; border: 0; display: grid; gap: 5px; margin: 8px 9px 0; }
.param-row {
  display: grid;
  grid-template-columns: auto 1fr;
  align-items: center;
  gap: 6px;
  font-size: 10px;
}
.param-row .k { color: var(--ws-text-muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; max-width: 84px; }
.param-row .v {
  min-height: 24px;
  padding: 2px 7px;
  color: var(--ws-text);
  background: var(--ws-bg-elevated);
  border: 1px solid var(--ws-border);
  border-radius: 6px;
  font-size: 11px;
  box-sizing: border-box;
  width: 100%;
}
.param-row .v.num { min-width: 0; }
.param-row .v.bool { cursor: pointer; text-align: center; color: var(--ws-text-muted); }
.param-row .v.bool.on { color: var(--ws-primary); border-color: color-mix(in srgb, var(--ws-primary) 50%, var(--ws-border)); }

.foot {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 10px 9px 9px;
}
.run {
  min-height: 30px;
  padding: 0 14px;
  color: var(--ws-on-primary);
  background: var(--ws-primary);
  border: 0;
  border-radius: 8px;
  font-weight: 700;
  cursor: pointer;
}
.run:disabled { opacity: 0.45; cursor: not-allowed; }
.hint { color: var(--ws-text-subtle); font-size: 10px; }
.err { margin-left: auto; color: var(--ws-danger); font-size: 10px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; max-width: 110px; }
</style>
