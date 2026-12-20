<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { http } from '@/api/client'
import { batchApi, generationTypeConfigApi, imageProviderApi, settingsApi, type ImageProvider } from '@/api/modules'
import GlassCard from '@/v2/components/GlassCard.vue'
import V2Button from '@/v2/components/V2Button.vue'
import V2Field from '@/v2/components/V2Field.vue'
import WorkflowParameterFields from '@/v2/features/generate/WorkflowParameterFields.vue'
import { migrateGenerateWorkflowParams, workflowDefaults, workflowPayload, workflowValidation, type SelectSettings } from '@/v2/features/generate/workflowParameters'
import type { RuntimeWorkflow } from '@/v2/features/generation-config/model'
import type { GenerationTypeItem } from '@/v2/features/tasks/model'
import type { ResourceItem } from './model'
import TelaBatchFields from './TelaBatchFields.vue'
import PromptAssistBar from '@/v2/components/PromptAssistBar.vue'
import { buildPromptAssistPayload, inferPromptAssistMode, sharedPromptAssistPrefs } from '@/v2/components/promptAssistState'
import {
  TELA_EXTENSIONS,
  TELA_MAX_BYTES,
  buildTelaMediaBatches,
  buildTelaTaskParamsList,
  compatibleComfyWorkflows,
  defaultTelaOptions,
  findPrimaryMediaParameter,
  supportsTelaForMedia,
  type AssetMediaType,
  type TelaBatchOptions,
} from './assetTaskHelper'

const props = withDefaults(
  defineProps<{
    open: boolean
    generationType: GenerationTypeItem | null
    resourceIds: number[]
    resources?: ResourceItem[]
    mediaType?: AssetMediaType
    initialProvider?: 'auto' | 'comfyui' | 'tela'
  }>(),
  {
    mediaType: 'image',
    initialProvider: 'auto',
    resources: () => [],
  },
)

const emit = defineEmits<{
  close: []
  created: [{ batchId: number; enqueued: number; invalid: number }]
}>()

const loading = ref(false)
const submitting = ref(false)
const error = ref('')
const workflows = ref<RuntimeWorkflow[]>([])
const imageProviders = ref<ImageProvider[]>([])
const telaStations = ref<Array<{ id: number; name: string }>>([])
const settings = ref<SelectSettings>({})
const workflowVersionId = ref<number | null>(null)
const executionTarget = ref('comfyui')
const params = ref<Record<string, any>>({})
const comfyCombineMode = ref<'per_item' | 'combined'>('per_item')
const apiPrompt = ref('')
const apiSize = ref('')
const batchName = ref('')
const telaOptions = ref<TelaBatchOptions>(defaultTelaOptions('i2v'))
const telaReady = ref(false)

const compatibleWorkflows = computed(() => compatibleComfyWorkflows(workflows.value, props.mediaType))
const currentWorkflow = computed(() => compatibleWorkflows.value.find(workflow => workflow.workflow_version_id === workflowVersionId.value) || null)
const mediaParameter = computed(() => findPrimaryMediaParameter(currentWorkflow.value, props.mediaType, true))
const visibleParameters = computed(() => currentWorkflow.value?.parameters.filter(parameter => parameter.key !== mediaParameter.value?.key) || [])
const outputSizeKey = computed(() => (props.generationType?.media_type === 'video' ? 'video_size' : 'image_size'))

const usingApi = computed(() => props.generationType?.code === 'mixed' && props.mediaType === 'image' && executionTarget.value.startsWith('gemini:'))
const usingTela = computed(() => executionTarget.value === 'tela')
const telaCapable = computed(() => !!props.generationType && supportsTelaForMedia(props.generationType, props.mediaType))
const apiProviderId = computed(() => (usingApi.value ? Number(executionTarget.value.split(':')[1]) : null))
const imageSizeSetting = computed(() => settings.value.image_size)

const hasProviderChoices = computed(() => {
  let count = 0
  if (compatibleWorkflows.value.length) count++
  if (telaCapable.value && telaStations.value.length) count++
  if (props.generationType?.code === 'mixed' && props.mediaType === 'image' && imageProviders.value.length) count++
  return count > 1 || telaCapable.value || props.generationType?.code === 'mixed'
})

const canConfigure = computed(() => {
  if (usingTela.value) return telaCapable.value && telaStations.value.length > 0
  if (usingApi.value) return Boolean(apiProviderId.value)
  return Boolean(currentWorkflow.value && mediaParameter.value)
})

const telaResourceWarning = computed(() => {
  if (!usingTela.value || !props.resources.length) return ''
  const allowed = TELA_EXTENSIONS[props.mediaType] || []
  const bad: string[] = []
  for (const item of props.resources) {
    if (item.size > TELA_MAX_BYTES) {
      bad.push(`#${item.id}（${item.filename}）超过 64 MiB`)
      continue
    }
    const dot = item.filename.lastIndexOf('.')
    const ext = dot >= 0 ? item.filename.slice(dot).toLowerCase() : ''
    if (allowed.length && !allowed.includes(ext)) {
      bad.push(`#${item.id}（${item.filename}）格式 ${ext || '未知'} 不受 Tela 支持`)
    }
  }
  return bad.length ? `Tela 限制提示：${bad.slice(0, 3).join('；')}${bad.length > 3 ? '…' : ''}` : ''
})

const mediaUnitLabel = computed(() => (props.mediaType === 'video' ? '视频' : '图片'))
const mediaNoun = computed(() => (props.mediaType === 'video' ? '个视频' : '张图片'))

const plannedTaskCount = computed(() => {
  if (!props.resourceIds.length) return 0
  if (usingTela.value && props.generationType) {
    const plan = buildTelaMediaBatches(props.generationType.code, props.resourceIds, props.mediaType, telaOptions.value)
    const count = plan.mediaSets.length || 0
    return count * Math.max(1, Math.trunc(Number(telaOptions.value.candidates || 1)))
  }
  if (!usingApi.value && mediaParameter.value?.multiple && comfyCombineMode.value === 'combined' && props.resourceIds.length > 1) {
    return 1
  }
  return props.resourceIds.length
})

const modalTitle = computed(() => {
  const single = props.resourceIds.length <= 1
  if (usingTela.value) {
    return single ? 'Tela 单项处理' : 'Tela 批量处理'
  }
  if (props.mediaType === 'video') {
    return single ? '单视频处理任务' : '批量视频处理任务'
  }
  return single ? '单图处理任务' : '批量单图任务'
})

function errorText(event: any) {
  return event?.response?.data?.detail || event?.response?.data?.message || event?.message || '操作失败'
}

function selectWorkflow(value?: number | null) {
  const nextId = Number(value || workflowVersionId.value) || null
  const previousVisible = visibleParameters.value
  const previousParams = JSON.parse(JSON.stringify(params.value || {}))
  const workflow = compatibleWorkflows.value.find(item => item.workflow_version_id === nextId)
  workflowVersionId.value = workflow?.workflow_version_id || null
  if (!workflow) {
    params.value = {}
    return
  }
  const defaults = workflowDefaults(workflow, settings.value, outputSizeKey.value)
  const nextMedia = findPrimaryMediaParameter(workflow, props.mediaType, true)
  const nextVisible = workflow.parameters.filter(parameter => parameter.key !== nextMedia?.key)
  params.value = previousVisible.length
    ? migrateGenerateWorkflowParams(previousVisible, nextVisible, previousParams, defaults)
    : defaults
  comfyCombineMode.value = 'per_item'
}

function switchExecutionTarget() {
  error.value = ''
  if (!usingApi.value && !usingTela.value && !currentWorkflow.value) {
    const first = compatibleWorkflows.value.find(item => item.is_default) || compatibleWorkflows.value[0]
    if (first) selectWorkflow(first.workflow_version_id)
  }
}

async function load() {
  if (!props.open || !props.generationType) return
  loading.value = true
  error.value = ''
  workflows.value = []
  imageProviders.value = []
  telaStations.value = []
  workflowVersionId.value = null
  executionTarget.value = 'comfyui'
  params.value = {}
  comfyCombineMode.value = 'per_item'
  apiPrompt.value = ''
  apiSize.value = ''
  telaReady.value = false
  telaOptions.value = defaultTelaOptions(props.generationType.code)
  if (props.generationType.code === 'start_end' && props.resourceIds.length >= 3) {
    telaOptions.value.combineMode = 'pair_consecutive'
  }
  const modeTag = props.resourceIds.length === 1 ? `单${mediaUnitLabel.value}` : `批量${mediaUnitLabel.value}`
  batchName.value = `${props.generationType.name}-${modeTag}-${new Date().toLocaleString()}`
  try {
    const mixed = props.generationType.code === 'mixed' && props.mediaType === 'image'
    const [active, selectOptions, providers, stationsRes] = await Promise.all([
      generationTypeConfigApi.active(props.generationType.id).catch(event => {
        if (mixed || telaCapable.value) return { workflows: [] }
        throw event
      }),
      settingsApi.getSelectOptions(),
      mixed ? imageProviderApi.list() : Promise.resolve([] as ImageProvider[]),
      telaCapable.value
        ? http.get<Array<{ id: number; name: string }>>('/tela/stations', { baseURL: '/api/v2' }).then(r => r.data || []).catch(() => [])
        : Promise.resolve([] as Array<{ id: number; name: string }>),
    ])
    settings.value = selectOptions || {}
    workflows.value = (active.workflows || []) as RuntimeWorkflow[]
    imageProviders.value = providers.filter(provider => provider.enabled)
    telaStations.value = stationsRes
    if (stationsRes.length) {
      telaOptions.value.station = stationsRes[0].id
    }

    const sizeSetting = settings.value.image_size
    apiSize.value = String(sizeSetting?.default_value || sizeSetting?.options?.[0]?.value || '')
    const firstComfy = compatibleWorkflows.value.find(item => item.is_default) || compatibleWorkflows.value[0]
    if (firstComfy) selectWorkflow(firstComfy.workflow_version_id)

    if (props.initialProvider === 'tela' && telaCapable.value) {
      executionTarget.value = 'tela'
      if (!stationsRes.length) {
        error.value = '请先在设置 → Tela MCP 中添加并启用至少一个 Tela 工作站'
      }
    } else if (mixed && imageProviders.value.length) {
      const provider = imageProviders.value.find(item => item.is_default) || imageProviders.value[0]
      executionTarget.value = `gemini:${provider.id}`
    } else if (firstComfy && props.initialProvider !== 'tela') {
      executionTarget.value = 'comfyui'
    } else if (telaCapable.value && stationsRes.length) {
      executionTarget.value = 'tela'
    } else if (!firstComfy) {
      if (telaCapable.value && !stationsRes.length) {
        error.value = '该类型当前没有可用的 ComfyUI 工作流，且尚未启用 Tela 工作站'
      } else if (mixed) {
        error.value = '混合生图没有可用的 API 图片提供方或单图输入工作流'
      } else {
        error.value = `该任务类型没有包含${mediaUnitLabel.value}输入的可用工作流`
      }
    }
  } catch (event: any) {
    error.value = errorText(event)
  } finally {
    loading.value = false
  }
}

async function submit() {
  if (!props.generationType || !props.resourceIds.length) return
  let rows: Array<{ row_no: number; generation_type_id: number; workflow_version_id: number | null; params: Record<string, any> }> = []
  let batchWorkflowVersionId: number | null = null

  if (usingTela.value) {
    const pa = buildPromptAssistPayload(sharedPromptAssistPrefs, {
      mode: props.generationType.code,
      seconds: telaOptions.value.seconds,
      aspect: telaOptions.value.aspect,
      promptKey: 'prompt',
    })
    const allowEmpty = Boolean(pa && pa.use_images && !['t2i', 't2v', 'video_inpaint'].includes(props.generationType.code))
    const built = buildTelaTaskParamsList(props.generationType.code, props.resourceIds, props.mediaType, telaOptions.value, { allowEmptyPrompt: allowEmpty })
    if (built.error) {
      error.value = built.error
      return
    }
    rows = built.rows.map((rowParams, index) => ({
      row_no: index,
      generation_type_id: props.generationType!.id,
      workflow_version_id: null,
      params: pa ? { ...rowParams, __prompt_assist: pa } : rowParams,
    }))
  } else if (usingApi.value) {
    if (!apiProviderId.value) { error.value = '请选择 API 图片提供方'; return }
    const pa = buildPromptAssistPayload(sharedPromptAssistPrefs, { mode: 'gemini_image', promptKey: 'prompt' })
    const allowEmpty = Boolean(pa && pa.use_images && props.resourceIds.length > 0)
    if (!apiPrompt.value.trim() && !allowEmpty) { error.value = '请填写图片编辑提示词'; return }
    if (!imageSizeSetting.value?.options?.some(option => String(option.value) === apiSize.value)) { error.value = '请选择维护项中的图片尺寸'; return }
    rows = props.resourceIds.map((resourceId, index) => ({
      row_no: index,
      generation_type_id: props.generationType!.id,
      workflow_version_id: null,
      params: {
        prompt: apiPrompt.value.trim(),
        reference_resource_ids: [resourceId],
        size: apiSize.value,
        __execution_provider: 'gemini_image',
        __provider_config_id: apiProviderId.value,
        ...(pa ? { __prompt_assist: pa } : {}),
      },
    }))
  } else {
    const workflow = currentWorkflow.value
    const input = mediaParameter.value
    if (!workflow || !input) return
    const pa = buildPromptAssistPayload(sharedPromptAssistPrefs, {
      mode: inferPromptAssistMode({
        executionProvider: 'comfyui',
        generationTypeCode: props.generationType.code,
        mediaType: props.generationType.media_type,
      }),
      seconds: Number(params.value.seconds ?? params.value.duration ?? 5),
    })
    const combined = Boolean(input.multiple) && comfyCombineMode.value === 'combined' && props.resourceIds.length > 1
    const sampleValue = input.multiple ? (combined ? props.resourceIds : [props.resourceIds[0]]) : props.resourceIds[0]
    const validationSeed: Record<string, any> = { ...params.value, [input.key]: sampleValue }
    if (pa && pa.use_images && props.mediaType === 'image') {
      const pSpec = workflow.parameters.find(p => ['text', 'textarea'].includes(p.type) && p.key.toLowerCase().includes('prompt') && !p.key.toLowerCase().includes('negative'))
      if (pSpec && !String(validationSeed[pSpec.key] || '').trim()) {
        validationSeed[pSpec.key] = '__auto_prompt__'
      }
    }
    const validationError = workflowValidation(workflow.parameters, validationSeed)
    if (validationError) { error.value = validationError; return }
    batchWorkflowVersionId = workflow.workflow_version_id
    if (combined) {
      const builtParams = workflowPayload(workflow.parameters, { ...params.value, [input.key]: props.resourceIds })
      rows = [{
        row_no: 0,
        generation_type_id: props.generationType.id,
        workflow_version_id: workflow.workflow_version_id,
        params: pa ? { ...builtParams, __prompt_assist: pa } : builtParams,
      }]
    } else {
      rows = props.resourceIds.map((resourceId, index) => {
        const builtParams = workflowPayload(workflow.parameters, {
          ...params.value,
          [input.key]: input.multiple ? [resourceId] : resourceId,
        })
        return {
          row_no: index,
          generation_type_id: props.generationType!.id,
          workflow_version_id: workflow.workflow_version_id,
          params: pa ? { ...builtParams, __prompt_assist: pa } : builtParams,
        }
      })
    }
  }

  submitting.value = true
  error.value = ''
  try {
    const batch = await batchApi.create({
      name: batchName.value.trim() || `${props.generationType.name}-${props.resourceIds.length === 1 ? '单项' : '批量'}`,
      generation_type_id: props.generationType.id,
      workflow_version_id: batchWorkflowVersionId,
      rows,
    })
    const result = await batchApi.submit(batch.id)
    emit('created', { batchId: batch.id, enqueued: result.enqueued || 0, invalid: result.invalid || 0 })
  } catch (event: any) {
    error.value = errorText(event)
  } finally {
    submitting.value = false
  }
}

watch(
  () => [props.open, props.generationType?.id, props.mediaType, props.initialProvider, props.resourceIds.join(',')],
  () => void load(),
)
</script>

<template>
  <div v-if="open" class="batch-task-layer" role="dialog" aria-modal="true" :aria-label="modalTitle" @click.self="emit('close')">
    <GlassCard class="batch-task-modal" padding="sm">
      <header>
        <div>
          <small>ASSET {{ mediaType === 'video' ? 'VIDEO' : 'IMAGE' }} TASK · {{ usingTela ? 'TELA STUDIO' : usingApi ? 'API' : 'WORKFLOW' }}</small>
          <h2>{{ modalTitle }}</h2>
          <p>{{ generationType?.name }} · 已选 {{ resourceIds.length }} {{ mediaNoun }}，预计提交 {{ plannedTaskCount }} 个任务</p>
        </div>
        <button class="close" :disabled="submitting" @click="emit('close')" aria-label="关闭"><StudioIcon name="close"/></button>
      </header>
      <p v-if="error" class="error" role="alert">{{ error }}</p>
      <p v-if="telaResourceWarning" class="warning" role="alert">{{ telaResourceWarning }}</p>
      <div v-if="loading" class="loading">正在读取工作流与执行器配置…</div>
      <div v-else-if="canConfigure" class="form">
        <V2Field label="批次名称"><input v-model="batchName" /></V2Field>
        <V2Field v-if="hasProviderChoices" label="执行提供方" required>
          <select v-model="executionTarget" @change="switchExecutionTarget">
            <option v-if="compatibleWorkflows.length" value="comfyui">ComfyUI · {{ mediaUnitLabel }}工作流</option>
            <option v-if="telaCapable" value="tela" :disabled="!telaStations.length">
              Tela Studio{{ telaStations.length ? `（${telaStations.length} 个工作站）` : '（未启用工作站）' }}
            </option>
            <option v-for="provider in imageProviders" :key="provider.id" :value="`gemini:${provider.id}`">API · {{ provider.name }} · {{ provider.model }}</option>
          </select>
        </V2Field>
        <V2Field v-if="!usingApi && !usingTela" label="工作流" required>
          <select :value="workflowVersionId" @change="selectWorkflow(Number(($event.target as HTMLSelectElement).value))">
            <option v-for="workflow in compatibleWorkflows" :key="workflow.workflow_version_id" :value="workflow.workflow_version_id">{{ workflow.name }} · v{{ workflow.version }}</option>
          </select>
        </V2Field>

        <div class="input-summary">
          <span>自动输入</span>
          <b>{{ usingTela ? `Tela · ${generationType?.name}` : usingApi ? 'API 参考图片' : (mediaParameter?.label || mediaParameter?.key) }}</b>
          <em>{{ plannedTaskCount <= 1 ? `创建 ${plannedTaskCount} 个任务` : `批量创建 ${plannedTaskCount} 个任务` }}</em>
        </div>

        <V2Field v-if="!usingApi && !usingTela && mediaParameter?.multiple && resourceIds.length > 1" label="多选输入方式" class="wide-field">
          <div class="mode-pills">
            <button type="button" :class="{ active: comfyCombineMode === 'per_item' }" @click="comfyCombineMode = 'per_item'">
              逐个分别执行（{{ resourceIds.length }} 个任务）
            </button>
            <button type="button" :class="{ active: comfyCombineMode === 'combined' }" @click="comfyCombineMode = 'combined'">
              全部合并填入（1 个任务）
            </button>
          </div>
        </V2Field>

        <TelaBatchFields
          v-if="usingTela && generationType"
          v-model="telaOptions"
          :mode="generationType.code"
          :media-type="mediaType"
          :resource-ids="resourceIds"
          :disabled="submitting"
          @ready="telaReady = $event"
        />

        <div v-else-if="usingApi" class="parameter-grid">
          <V2Field label="图片尺寸" required>
            <select v-model="apiSize">
              <option v-if="!imageSizeSetting?.options?.length" value="">未维护图片尺寸</option>
              <option v-for="option in imageSizeSetting?.options||[]" :key="String(option.value)" :value="String(option.value)">{{ option.label }}</option>
            </select>
          </V2Field>
          <V2Field label="图片编辑提示词" required class="wide-field">
            <div class="api-prompt-wrap">
              <textarea v-model="apiPrompt" rows="5" placeholder="描述每张原图需要进行的修改；同一提示词将分别应用到所有图片"/>
              <PromptAssistBar
                :model-value="apiPrompt"
                execution-provider="gemini_image"
                media-type="image"
                :image-ids="resourceIds.slice(0, 9)"
                prompt-key="prompt"
                :disabled="submitting"
                @apply="apiPrompt = $event"
              />
            </div>
          </V2Field>
        </div>

        <div v-else class="parameter-grid">
          <WorkflowParameterFields
            v-model="params"
            :parameters="visibleParameters"
            :settings="settings"
            :size-key="outputSizeKey"
            :media-type="generationType?.media_type === 'video' ? 'video' : 'image'"
            :generation-type-code="generationType?.code"
            :extra-image-ids="mediaType === 'image' ? resourceIds : []"
            prompt-library
            :disabled="submitting"
          />
        </div>
      </div>
      <footer>
        <V2Button variant="ghost" :disabled="submitting" @click="emit('close')">取消</V2Button>
        <V2Button
          variant="primary"
          :disabled="loading || submitting || !canConfigure || !plannedTaskCount || (usingTela && !telaReady && !telaStations.length)"
          @click="submit"
        >
          {{ submitting ? '创建中…' : `创建并提交 ${plannedTaskCount} 个任务` }}
        </V2Button>
      </footer>
    </GlassCard>
  </div>
</template>

<style scoped>
.batch-task-layer{position:fixed;inset:0;z-index:10020;display:grid;place-items:center;padding:20px;background:rgba(0,0,0,.68);backdrop-filter:blur(5px)}
.batch-task-modal{width:min(880px,96vw);max-height:90vh;overflow:auto}
header{display:flex;align-items:flex-start;justify-content:space-between;gap:18px;padding-bottom:14px;border-bottom:1px solid var(--v2-border)}
header small{color:var(--v2-primary);font-size:10px;letter-spacing:.12em}h2{margin:5px 0 4px}header p{margin:0;color:var(--v2-text-muted);font-size:12px}.close{padding:6px;color:var(--v2-text-muted);background:transparent;border:0;cursor:pointer}.error{padding:10px 12px;color:var(--ws-danger);background:color-mix(in srgb, var(--ws-danger) 10%, transparent);border:1px solid color-mix(in srgb, var(--ws-danger) 25%, transparent);border-radius:9px}.warning{padding:10px 12px;color:#fbbf24;background:rgba(245,158,11,.12);border:1px solid rgba(245,158,11,.32);border-radius:9px;font-size:12px}.loading{padding:60px;text-align:center;color:var(--v2-text-muted)}
.form{display:grid;grid-template-columns:1fr 1fr;gap:14px;padding:18px 0}.input-summary{grid-column:1/-1;display:grid;grid-template-columns:auto auto 1fr;align-items:center;gap:9px;padding:11px 13px;color:var(--v2-text-muted);background:var(--v2-surface-soft);border:1px solid var(--v2-border);border-radius:10px;font-size:12px}.input-summary span{color:var(--v2-primary)}.input-summary b{color:var(--v2-text)}.input-summary em{justify-self:end;font-style:normal}.parameter-grid{grid-column:1/-1;display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}.parameter-grid :deep(.wide-field){grid-column:1/-1}.parameter-grid textarea{box-sizing:border-box;width:100%;resize:vertical}.wide-field{grid-column:1/-1}.mode-pills{display:flex;flex-wrap:wrap;gap:8px}.mode-pills button{padding:7px 12px;font-size:12px;color:var(--v2-text);background:color-mix(in srgb,var(--ws-surface-soft) 8%,transparent);border:1px solid var(--v2-border);border-radius:8px;cursor:pointer}.mode-pills button.active{background:color-mix(in srgb,var(--ws-selected) 22%,transparent);border-color:color-mix(in srgb,var(--ws-border) 55%,transparent);font-weight:600}footer{display:flex;justify-content:flex-end;gap:9px;padding-top:14px;border-top:1px solid var(--v2-border)}
.api-prompt-wrap{display:grid;gap:6px}
@media(max-width:700px){.batch-task-layer{padding:8px}.batch-task-modal{width:100%;max-height:94vh}.form,.parameter-grid{grid-template-columns:1fr}.input-summary{grid-template-columns:1fr}.input-summary em{justify-self:start}footer{position:sticky;bottom:0;padding:12px 0;background:var(--v2-surface)}}
</style>
