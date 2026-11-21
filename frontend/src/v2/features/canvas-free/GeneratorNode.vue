<script setup lang="ts">
// 生成节点：绑定系统工作流库的本地工作流版本 + 提示词 + 参数面板 → Run 提交平台队列。
// 参数面板（RFC §13 / m02562 反馈）：选定工作流后拉取 param_schema，
// 渲染可编辑参数（size/int/float/bool/select/text）；媒体参数由画布连线自动填充（只读显示）。
import { computed, inject, onUpdated, ref, watch } from 'vue'
import { Handle, Position, useVueFlow } from '@vue-flow/core'
import { NodeResizer } from '@vue-flow/node-resizer'
import { taskApi, workflowApi } from '@/api/modules'
import { CANVAS_API_KEY, type CanvasNodeData } from './context'

const props = defineProps<{ id: string; data: CanvasNodeData; selected?: boolean }>()
const api = inject(CANVAS_API_KEY)!
const { findNode } = useVueFlow()

/* ── 取消（m05309-2）：排队中任务直接停 ── */
const cancelling = ref(false)

async function cancelRun() {
  const taskId = Number((payload.value.run as Record<string, any> | undefined)?.task_id)
  if (!taskId || cancelling.value) return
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
  QUEUED: { label: '排队中', className: 'pending' },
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

/* ── 参数 schema 拉取（选定工作流后） ─────────────────── */
type ParamSpec = Record<string, any>
const paramSpecs = ref<ParamSpec[]>([])
const schemaLoading = ref(false)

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
  [wfId, wfVersionId],
  async () => {
    paramSpecs.value = []
    if (!wfId.value || !wfVersionId.value) return
    schemaLoading.value = true
    try {
      const detail = await workflowApi.getVersionDetail(wfId.value, wfVersionId.value)
      paramSpecs.value = (detail?.param_schema || []) as ParamSpec[]
    } catch {
      paramSpecs.value = []
    } finally {
      schemaLoading.value = false
    }
  },
  { immediate: true },
)

// 系统设置选项字典（options_from 解析）：与 select-options 端点一次性拉取
void import('@/api/modules').then(({ settingsApi }) =>
  settingsApi.getSelectOptions().then((r: any) => { selectSettings.value = r || {} }).catch(() => {}),
)

const editableSpecs = computed(() =>
  paramSpecs.value.filter(
    (s) => s && s.key && s.key !== 'prompt' && !['image', 'video', 'audio'].includes(String(s.type)),
  ),
)
const mediaSpecs = computed(() =>
  paramSpecs.value.filter((s) => s && ['image', 'video', 'audio'].includes(String(s.type))),
)

const MEDIA_ICON: Record<string, string> = { image: '🖼', video: '🎬', audio: '♪' }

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

function onInput(ev: Event) {
  api.updatePayload(props.id, { prompt: (ev.target as HTMLTextAreaElement).value }, { silent: true })
}

/* ── 手动调整大小（m04312-2）：NodeResizer 拖拽 → payload.width/height 持久化 ── */

function onResizing(ev: { params?: { width?: number; height?: number } }) {
  const w = Math.round(Number(ev?.params?.width) || 0)
  const h = Math.round(Number(ev?.params?.height) || 0)
  const n: any = findNode(props.id)
  if (!n || !w || !h) return
  n.dimensions = { ...(n.dimensions || {}), width: w, height: h }
  n.style = { ...(n.style || {}), width: `${w}px`, height: `${h}px` }
}

function onResizeEnd(ev: { params?: { width?: number; height?: number } }) {
  const w = Math.round(Number(ev?.params?.width) || 0)
  const h = Math.round(Number(ev?.params?.height) || 0)
  if (w >= 180 || h >= 120) {
    const n: any = findNode(props.id)
    if (n) {
      n.width = w || n.width
      n.height = h || n.height
    }
    api.updatePayload(props.id, { width: w || undefined, height: h || undefined }, { silent: false })
  }
}

/* 手柄错位根治（m06814-2）：生成节点内容高度随 prompt 行数/参数行数变化，
 * 把实测 DOM 尺寸同步回 vue-flow wrapper（style+dimensions），手柄基准不再漂移。 */
const manualSize = computed(() => {
  const w = Number(payload.value.width) || 0
  const h = Number(payload.value.height) || 0
  return w > 0 || h > 0 ? true : false
})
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
watch([params, prompt, paramSpecs, manualSize], () => { requestAnimationFrame(syncWrapperSize) }, { flush: 'post' })
onUpdated(() => { requestAnimationFrame(syncWrapperSize) })
</script>

<template>
  <div ref="el" class="gen-node" :data-status="run?.status || ''">
    <NodeResizer :node-id="id" :min-width="180" :min-height="120" :is-visible="selected" :auto-scale="false" handle-class-name="fc-resize-handle" line-class-name="fc-resize-line" @resize="onResizing" @resize-end="onResizeEnd" />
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
    <div v-if="mediaSpecs.length" class="media-rows">
      <div v-for="spec in mediaSpecs" :key="spec.key" class="media-row">
        <span>{{ MEDIA_ICON[String(spec.type)] || '🖼' }} {{ spec.label || spec.key }}</span>
        <b :class="{ filled: specValue(spec) !== '—' }">{{ specValue(spec) }}</b>
      </div>
      <small class="media-hint">媒体参数由连线自动填充（左侧接入图片/视频/音频）</small>
    </div>
    <div v-if="editableSpecs.length" class="params">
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
    </div>
    <div class="foot">
      <button v-if="wfVersionId" class="run" :disabled="run?.status === 'RUNNING' || run?.status === 'PENDING' || run?.status === 'QUEUED' || run?.status === 'DISPATCHING' || run?.status === 'FINALIZING'" @click.stop="api.runNode(id)">
        ▶ Run
      </button>
      <span v-else class="hint">选择工作流后可 Run</span>
      <button v-if="cancellable" type="button" class="cancel" :disabled="cancelling" title="取消排队中的任务（任务管理同一取消通道）" @click.stop="cancelRun">
        {{ cancelling ? '取消中…' : '取消' }}
      </button>
      <span v-if="run?.error" class="err" :title="run.error">{{ String(run.error).slice(0, 60) }}</span>
    </div>
    <Handle id="in" type="target" :position="Position.Left" />
    <Handle id="out" type="source" :position="Position.Right" />
  </div>
</template>

<style scoped>
.gen-node {
  width: 236px;
  min-width: 180px;
  min-height: 120px;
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
  margin: 8px auto 0;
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

.params { display: grid; gap: 5px; margin: 8px 9px 0; }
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

.media-rows { display: grid; gap: 4px; margin: 8px 9px 0; padding: 6px 8px; background: var(--ws-bg-elevated); border: 1px dashed var(--ws-border); border-radius: 7px; }
.media-row { display: flex; align-items: center; justify-content: space-between; gap: 8px; font-size: 10px; color: var(--ws-text-muted); }
.media-row b { font-weight: 500; white-space: nowrap; max-width: 130px; overflow: hidden; text-overflow: ellipsis; }
.media-row b.filled { color: var(--ws-success); }
.media-hint { color: var(--ws-text-subtle); font-size: 9px; line-height: 1.4; }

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
