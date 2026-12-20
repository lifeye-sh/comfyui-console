<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import {
  batchApi,
  genTypeApi,
  generationTypeConfigApi,
  globalAssetApi,
  imageProviderApi,
  settingsApi,
  taskApi,
  type GlobalAssetItem,
  type ImageProvider,
} from '@/api/modules'
import AssetPicker from '@/v2/components/AssetPicker.vue'
import PromptAssistBar from '@/v2/components/PromptAssistBar.vue'
import { buildPromptAssistPayload, sharedPromptAssistPrefs } from '@/v2/components/promptAssistState'
import type { ResourceItem } from '@/v2/features/assets/model'
import { workflowDefaults, workflowPayload, promptParameter, type SelectSettings } from '@/v2/features/generate/workflowParameters'
import type { RuntimeWorkflow } from '@/v2/features/generation-config/model'
import { toast } from '@/v2/composables/useFeedback'
import type { GlobalAssetStore } from './useGlobalAssetStore'

const props = defineProps<{
  asset: GlobalAssetItem
  store: GlobalAssetStore
  draftPrompt: string
}>()

const emit = defineEmits<{
  updated: [item: GlobalAssetItem]
}>()

const expanded = ref(false)
const service = ref<'gemini' | 'comfyui'>('gemini')
const mode = ref<'turnaround' | 'concept'>('turnaround')
const adoptAfterGen = ref(true)
const promptText = ref('')
const refIds = ref<number[]>([])
const refPickerOpen = ref(false)

const templates = ref({
  character_turnaround: '',
  character_portrait: '',
  scene_concept: '',
  prop_concept: '',
})
const editingTemplate = ref(false)
const templateDraft = ref('')
const savingTemplate = ref(false)

const imageProviders = ref<ImageProvider[]>([])
const providerId = ref<number | null>(null)
const imageSize = ref('')
const sizeOptions = ref<Array<{ label: string; value: string }>>([])
const genTypes = ref<any[]>([])
const genTypeId = ref<number | null>(null)
const workflows = ref<RuntimeWorkflow[]>([])
const workflowId = ref<number | null>(null)
const wfParams = ref<Record<string, any>>({})
const selectSettingsMap = ref<SelectSettings>({})

const submitting = ref(false)
const error = ref('')
const job = ref<{ taskId: number; status: string; progress: number; error: string; done: boolean } | null>(null)
let pollTimer: number | null = null

const mixedType = computed(() => genTypes.value.find((t) => t.code === 'mixed') || null)
const activeWorkflow = computed(() => workflows.value.find((w) => w.workflow_version_id === workflowId.value) || null)

function currentTemplateKey(): 'character_turnaround' | 'character_portrait' | 'scene_concept' | 'prop_concept' {
  if (props.asset.kind === 'character') return mode.value === 'turnaround' ? 'character_turnaround' : 'character_portrait'
  if (props.asset.kind === 'scene') return 'scene_concept'
  return 'prop_concept'
}

function renderPromptFromTemplate() {
  const tpl = templates.value[currentTemplateKey()] || ''
  const desc = (props.draftPrompt || props.asset.prompt_snippet || props.asset.name).trim()
  if (!tpl.trim()) {
    promptText.value = desc
    return
  }
  promptText.value = tpl
    .split('{{名称}}').join(props.asset.name)
    .split('{{描述}}').join(desc)
}

async function initOptions() {
  try {
    const [types, providers, opts, tpls] = await Promise.all([
      genTypeApi.list({ enabled: true }).catch(() => []),
      imageProviderApi.list().catch(() => [] as ImageProvider[]),
      settingsApi.getSelectOptions().catch(() => ({})),
      globalAssetApi.getTemplates().catch(() => templates.value),
    ])
    templates.value = tpls
    genTypes.value = (types || []).filter((t: any) => t.media_type === 'image')
    if (!genTypeId.value) {
      genTypeId.value = genTypes.value.find((t) => t.code === 't2i')?.id || genTypes.value[0]?.id || null
    }
    imageProviders.value = (providers || []).filter((p) => p.enabled)
    providerId.value = (imageProviders.value.find((p) => p.is_default) || imageProviders.value[0])?.id || null
    if (!providerId.value) service.value = 'comfyui'
    selectSettingsMap.value = (opts || {}) as SelectSettings
    const sz = opts?.image_size
    sizeOptions.value = Array.isArray(sz?.options) ? sz.options.map((o: any) => ({ label: String(o.label), value: String(o.value) })) : []
    const def = String(sz?.default_value || '')
    imageSize.value = sizeOptions.value.some((o) => o.value === def) ? def : (sizeOptions.value[0]?.value || '')
  } catch {
    // non-fatal
  }
}

async function loadWorkflows() {
  if (service.value !== 'comfyui' || !genTypeId.value) return
  try {
    const active = await generationTypeConfigApi.active(genTypeId.value)
    workflows.value = active.workflows || []
    const defWf = workflows.value.find((w) => w.is_default) || workflows.value[0]
    if (defWf) {
      workflowId.value = defWf.workflow_version_id
      wfParams.value = workflowDefaults(defWf, selectSettingsMap.value)
    } else {
      workflowId.value = null
      wfParams.value = {}
    }
  } catch {
    workflows.value = []
  }
}

watch(expanded, (open) => {
  if (!open) return
  mode.value = props.asset.kind === 'character' ? 'turnaround' : 'concept'
  adoptAfterGen.value = props.asset.kind !== 'character' || !props.asset.primary_resource_id
  refIds.value = props.asset.primary_resource_id ? [props.asset.primary_resource_id] : []
  void initOptions().then(() => {
    renderPromptFromTemplate()
    void loadWorkflows()
  })
})

watch([mode, () => props.asset.id], () => {
  if (expanded.value) renderPromptFromTemplate()
})

watch([service, genTypeId], () => {
  if (expanded.value && service.value === 'comfyui') void loadWorkflows()
})

function openTemplateEditor() {
  templateDraft.value = templates.value[currentTemplateKey()] || ''
  editingTemplate.value = true
}

async function saveTemplate() {
  if (savingTemplate.value) return
  savingTemplate.value = true
  try {
    const key = currentTemplateKey()
    const saved = await globalAssetApi.saveTemplates({ [key]: templateDraft.value })
    templates.value = { ...templates.value, ...saved }
    editingTemplate.value = false
    renderPromptFromTemplate()
    toast.success('已保存提示词模板')
  } catch (e: any) {
    error.value = e?.response?.data?.detail || '模板保存失败'
  } finally {
    savingTemplate.value = false
  }
}

function onPickRefs(items: ResourceItem[]) {
  refPickerOpen.value = false
  if (!items.length) return
  const next = new Set(refIds.value)
  for (const it of items) next.add(it.id)
  refIds.value = [...next]
  void props.store.ensureThumbs(refIds.value)
}

function removeRef(rid: number) {
  refIds.value = refIds.value.filter((id) => id !== rid)
}

function stopPoll() {
  if (pollTimer !== null) {
    window.clearInterval(pollTimer)
    pollTimer = null
  }
}

async function pollJob() {
  if (!job.value || job.value.done) return
  try {
    const [task, events] = await Promise.all([taskApi.get(job.value.taskId), taskApi.events(job.value.taskId)])
    job.value.status = task.status
    job.value.error = task.error || ''
    const prog = Math.max(job.value.progress, ...(events || []).map((ev: any) => Number(ev.progress || 0)))
    job.value.progress = prog
    if (task.status === 'SUCCESS') {
      job.value.done = true
      stopPoll()
      const outputs = await taskApi.outputs(job.value.taskId)
      const img = (outputs || []).find((o: any) => o.media_type === 'image')
      if (!img) {
        job.value.error = '任务完成但未产出图片'
        job.value.status = 'FAILED'
        return
      }
      const purpose = props.asset.kind === 'character' && mode.value === 'turnaround' ? 'turnaround' : 'concept'
      const updated = await globalAssetApi.addVersion(props.asset.id, {
        resource_id: img.id,
        source_task_id: job.value.taskId,
        purpose,
        prompt: promptText.value.trim(),
        generation_snapshot: {
          service: service.value,
          size: imageSize.value,
          workflow_version_id: workflowId.value,
          references: refIds.value,
        },
        adopt: adoptAfterGen.value,
      })
      if (!adoptAfterGen.value && purpose === 'turnaround') {
        const nextRefs = [...new Set([...(updated.reference_resource_ids || []), img.id])]
        const refUpdated = await globalAssetApi.update(props.asset.id, { reference_resource_ids: nextRefs })
        emit('updated', refUpdated)
      } else {
        emit('updated', updated)
      }
      toast.success(adoptAfterGen.value ? '设定图已生成并设为主图' : '设定图已生成并记入版本/参考图')
    } else if (task.status === 'FAILED' || task.status === 'CANCELLED') {
      job.value.done = true
      stopPoll()
    }
  } catch (e: any) {
    job.value.error = e?.message || '轮询任务状态失败'
  }
}

async function submitGen() {
  const autoCanEmpty = sharedPromptAssistPrefs.autoEnabled && sharedPromptAssistPrefs.useImages && refIds.value.length > 0
  if (submitting.value || (!promptText.value.trim() && !autoCanEmpty)) return
  error.value = ''
  const targetType = service.value === 'gemini' ? mixedType.value : genTypes.value.find((t) => t.id === genTypeId.value)
  if (!targetType) {
    error.value = service.value === 'gemini' ? '未找到启用的混合生图（mixed）类型，请切换 ComfyUI' : '请选择有效的 ComfyUI 生图类型'
    return
  }
  if (service.value === 'gemini' && !providerId.value) {
    error.value = '没有可用的 Gemini / 图片模型配置，请先在设置中配置或切换 ComfyUI'
    return
  }
  if (service.value === 'comfyui' && !activeWorkflow.value) {
    error.value = '所选生图类型暂无可用工作流'
    return
  }

  let params: Record<string, any>
  let wfVerId: number | null = null
  if (service.value === 'gemini') {
    params = {
      prompt: promptText.value.trim(),
      reference_resource_ids: [...refIds.value],
      size: imageSize.value || '1024x1024',
      __execution_provider: 'gemini_image',
      __provider_config_id: providerId.value,
    }
  } else {
    wfVerId = activeWorkflow.value!.workflow_version_id
    const seed = { ...wfParams.value }
    const pSpec = promptParameter(activeWorkflow.value!.parameters)
    if (pSpec) seed[pSpec.key] = promptText.value.trim()
    // 若工作流有图片输入且用户选了参考图，自动填充
    const imgSpecs = activeWorkflow.value!.parameters.filter((p) => p.type === 'image')
    if (refIds.value.length && imgSpecs.length) {
      if (imgSpecs[0].multiple) seed[imgSpecs[0].key] = [...refIds.value]
      else seed[imgSpecs[0].key] = refIds.value[0]
    }
    params = workflowPayload(activeWorkflow.value!.parameters, seed)
  }

  const pa = buildPromptAssistPayload(sharedPromptAssistPrefs, {
    mode: service.value === 'gemini' ? 'gemini_image' : (refIds.value.length ? 'ref_image' : 't2i'),
    promptKey: service.value === 'gemini' ? 'prompt' : (promptParameter(activeWorkflow.value?.parameters || [])?.key || 'prompt'),
  })
  if (pa) params.__prompt_assist = pa

  submitting.value = true
  try {
    const batch = await batchApi.create({
      name: `global-asset-${props.asset.id}-${Date.now()}`,
      generation_type_id: targetType.id,
      rows: [{ row_no: 0, generation_type_id: targetType.id, workflow_version_id: wfVerId, params }],
    })
    const submitted = await batchApi.submit(batch.id)
    const rows = await batchApi.rows(batch.id)
    if (!submitted.enqueued || !rows?.[0]) throw new Error(rows?.[0]?.error || '任务未能进入调度队列')
    job.value = { taskId: rows[0].id, status: rows[0].status, progress: 8, error: '', done: false }
    stopPoll()
    pollTimer = window.setInterval(() => void pollJob(), 1200)
    void pollJob()
  } catch (e: any) {
    error.value = e?.response?.data?.detail || e?.message || '提交生成任务失败'
  } finally {
    submitting.value = false
  }
}

onUnmounted(stopPoll)
</script>

<template>
  <section class="ai-gen-box">
    <div class="ag-head">
      <div>
        <strong>✨ AI 直接生成{{ asset.kind === 'character' ? '角色三视图 / 设定图' : asset.kind === 'scene' ? '场景概念图' : '道具设定图' }}</strong>
        <small>直接调用系统已配生图模型，生成后可对比采用为主图</small>
      </div>
      <button type="button" class="toggle-btn" @click="expanded = !expanded">
        {{ expanded ? '收起' : '打开 AI 生图' }}
      </button>
    </div>

    <div v-if="expanded" class="ag-body">
      <div class="ag-row">
        <div class="pill-group">
          <button type="button" :class="{ on: service === 'gemini' }" @click="service = 'gemini'">图片模型 (Gemini)</button>
          <button type="button" :class="{ on: service === 'comfyui' }" @click="service = 'comfyui'">ComfyUI 工作流</button>
        </div>
        <div v-if="asset.kind === 'character'" class="pill-group">
          <button type="button" :class="{ on: mode === 'turnaround' }" @click="mode = 'turnaround'">角色三视图</button>
          <button type="button" :class="{ on: mode === 'concept' }" @click="mode = 'concept'">正面定妆图</button>
        </div>
        <button type="button" class="mini-btn" @click="openTemplateEditor">✎ 编辑模板</button>
      </div>

      <div v-if="editingTemplate" class="tpl-editor">
        <label>
          <span v-pre>模板占位符支持 {{名称}} 与 {{描述}}</span>
          <textarea v-model="templateDraft" rows="3" />
        </label>
        <div class="tpl-acts">
          <button type="button" class="mini-btn" @click="editingTemplate = false">取消</button>
          <button type="button" class="btn-primary-xs" :disabled="savingTemplate" @click="saveTemplate">保存模板</button>
        </div>
      </div>

      <div v-if="service === 'gemini'" class="ag-row">
        <label class="f-col">
          <span>生图模型提供方</span>
          <select v-model.number="providerId">
            <option :value="null" disabled>请选择提供方</option>
            <option v-for="p in imageProviders" :key="p.id" :value="p.id">{{ p.name }} ({{ p.model }})</option>
          </select>
        </label>
        <label class="f-col">
          <span>输出尺寸</span>
          <select v-model="imageSize">
            <option v-for="o in sizeOptions" :key="o.value" :value="o.value">{{ o.label }}</option>
          </select>
        </label>
      </div>

      <div v-else class="ag-row">
        <label class="f-col">
          <span>生成类型</span>
          <select v-model.number="genTypeId">
            <option v-for="t in genTypes" :key="t.id" :value="t.id">{{ t.name }}</option>
          </select>
        </label>
        <label class="f-col">
          <span>工作流版本</span>
          <select v-model.number="workflowId">
            <option :value="null" disabled>无可用工作流</option>
            <option v-for="w in workflows" :key="w.workflow_version_id" :value="w.workflow_version_id">{{ w.name }} · v{{ w.version }}</option>
          </select>
        </label>
      </div>

      <label class="f-col">
        <span>生成提示词</span>
        <textarea v-model="promptText" rows="3" />
        <PromptAssistBar
          :model-value="promptText"
          :execution-provider="service === 'gemini' ? 'gemini_image' : 'comfyui'"
          :mode="service === 'gemini' ? 'gemini_image' : (refIds.length ? 'ref_image' : 't2i')"
          media-type="image"
          :image-ids="refIds"
          :disabled="submitting"
          @apply="promptText = $event"
        />
      </label>

      <div class="ag-refs">
        <div class="refs-top">
          <span>参考垫图 ({{ refIds.length }})</span>
          <button type="button" class="mini-btn" @click="refPickerOpen = true">＋ 添加参考图</button>
        </div>
        <div v-if="refIds.length" class="ref-thumbs">
          <div v-for="rid in refIds" :key="rid" class="rt">
            <img v-if="store.thumbs.value[rid]" :src="store.thumbs.value[rid]" alt="" />
            <span v-else>#{{ rid }}</span>
            <button type="button" @click="removeRef(rid)">✕</button>
          </div>
        </div>
      </div>

      <p v-if="error" class="err-txt">{{ error }}</p>

      <div class="ag-foot">
        <label class="chk">
          <input v-model="adoptAfterGen" type="checkbox" />
          <span>生成完成后自动设为主图</span>
        </label>
        <div class="spacer" />
        <span v-if="job" class="job-pill" :class="{ fail: job.status === 'FAILED', ok: job.status === 'SUCCESS' }">
          任务 #{{ job.taskId }} · {{ job.status }} ({{ Math.round(job.progress) }}%)
        </span>
        <button type="button" class="btn-gen" :disabled="submitting || (!promptText.trim() && !(sharedPromptAssistPrefs.autoEnabled && sharedPromptAssistPrefs.useImages && refIds.length))" @click="submitGen">
          {{ submitting ? '提交中…' : '✨ 提交 AI 生成' }}
        </button>
      </div>
    </div>
  </section>

  <AssetPicker
    :open="refPickerOpen"
    media-type="image"
    multiple
    @select="onPickRefs"
    @close="refPickerOpen = false"
  />
</template>

<style scoped>
.ai-gen-box {
  padding-top: 12px;
  border-top: 1px solid var(--ws-border);
  display: grid;
  gap: 10px;
}
.ag-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}
.ag-head strong { display: block; font-size: 13px; }
.ag-head small { color: var(--ws-text-muted); font-size: 11px; }
.toggle-btn, .mini-btn {
  padding: 5px 10px;
  border-radius: 7px;
  border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft);
  color: var(--ws-text);
  font-size: 11px;
  cursor: pointer;
}
.ag-body {
  padding: 12px;
  border-radius: 10px;
  border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft);
  display: grid;
  gap: 10px;
}
.ag-row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
}
.pill-group {
  display: inline-flex;
  border: 1px solid var(--ws-border);
  border-radius: 8px;
  overflow: hidden;
}
.pill-group button {
  padding: 5px 10px;
  border: 0;
  background: transparent;
  color: var(--ws-text-muted);
  font-size: 11px;
  cursor: pointer;
}
.pill-group button.on {
  background: color-mix(in srgb, var(--v2-primary, var(--ws-primary)) 22%, transparent);
  color: var(--ws-text);
  font-weight: 600;
}
.f-col {
  flex: 1 1 200px;
  display: grid;
  gap: 4px;
  font-size: 11px;
}
.f-col span { color: var(--ws-text-muted); }
.f-col select, .f-col textarea, .tpl-editor textarea {
  width: 100%;
  box-sizing: border-box;
  padding: 7px 9px;
  border-radius: 7px;
  border: 1px solid var(--ws-border);
  background: var(--ws-surface);
  color: var(--ws-text);
  font-size: 12px;
  font-family: inherit;
}
.tpl-editor {
  padding: 8px;
  border-radius: 8px;
  border: 1px dashed var(--ws-border-strong);
  display: grid;
  gap: 6px;
}
.tpl-editor span { font-size: 11px; color: var(--ws-text-muted); }
.tpl-acts { display: flex; justify-content: flex-end; gap: 6px; }
.btn-primary-xs {
  padding: 4px 10px;
  border-radius: 6px;
  border: 0;
  background: var(--v2-primary, var(--ws-primary));
  color: #fff;
  font-size: 11px;
  cursor: pointer;
}
.ag-refs { display: grid; gap: 6px; }
.refs-top { display: flex; justify-content: space-between; align-items: center; font-size: 11px; color: var(--ws-text-muted); }
.ref-thumbs { display: flex; flex-wrap: wrap; gap: 6px; }
.rt {
  position: relative;
  width: 48px;
  height: 48px;
  border-radius: 6px;
  overflow: hidden;
  border: 1px solid var(--ws-border);
}
.rt img { width: 100%; height: 100%; object-fit: cover; }
.rt button {
  position: absolute;
  top: 2px;
  right: 2px;
  width: 15px;
  height: 15px;
  border-radius: 999px;
  border: 0;
  background: rgba(0,0,0,0.7);
  color: #fff;
  font-size: 9px;
  cursor: pointer;
}
.err-txt { margin: 0; color: var(--ws-danger); font-size: 12px; }
.ag-foot { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.chk { display: inline-flex; align-items: center; gap: 5px; font-size: 12px; cursor: pointer; }
.spacer { flex: 1; }
.job-pill {
  padding: 4px 8px;
  border-radius: 999px;
  background: rgba(130, 177, 255, 0.16);
  font-size: 11px;
}
.job-pill.ok { color: var(--ws-success); }
.job-pill.fail { color: var(--ws-danger); }
.btn-gen {
  padding: 7px 14px;
  border-radius: 8px;
  border: 0;
  background: var(--v2-primary, var(--ws-primary));
  color: #fff;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
}
.btn-gen:disabled { opacity: 0.5; cursor: not-allowed; }
</style>
