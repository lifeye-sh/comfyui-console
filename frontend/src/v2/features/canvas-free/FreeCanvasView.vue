<script setup lang="ts">
// 自由画布主视图（RFC §13）：画布=第一事实源；节点 content/generator/note；连线即数据流；无门禁无审批。
// 顶栏仅 ‹ 返回 + 画布切换 + 标题 + 保存状态；底部入口浮条（上传图片/素材库/新建生成节点/便签）。
import { computed, inject, markRaw, nextTick, onBeforeUnmount, onMounted, provide, reactive, ref, shallowRef, watch, type Ref } from 'vue'
import { onBeforeRouteLeave, onBeforeRouteUpdate, useRoute, useRouter } from 'vue-router'
import { VueFlow, useVueFlow, type Connection, type Edge as FlowEdge, type Node as FlowNode, type NodeMouseEvent, type GraphNode, type Styles } from '@vue-flow/core'
import '@vue-flow/core/dist/style.css'
import '@vue-flow/minimap/dist/style.css'
import '@vue-flow/controls/dist/style.css'
import '@vue-flow/node-resizer/dist/style.css'
import { Background } from '@vue-flow/background'
import { MiniMap } from '@vue-flow/minimap'
import { Controls } from '@vue-flow/controls'
import { getAccessToken } from '@/api/client'
import { freeCanvasApi, resourceApi, workflowApi, settingsApi, type FreeCanvasBoard, type FreeCanvasBoardSummary, type GlobalAssetItem, type GlobalAssetVariant } from '@/api/modules'
import ContextMenu, { type ContextMenuItem } from '@/v2/components/ContextMenu.vue'
import { buildPromptAssistPayload, inferPromptAssistMode, sharedPromptAssistPrefs } from '@/v2/components/promptAssistState'
import type { ResourceItem } from '@/v2/features/assets/model'
import { useAuthStore } from '@/stores/auth'
import { captureFragment, instantiateFragment, type CanvasFragment } from './nodeClipboard'
import { onWsEvent } from '@/ws/client'
import { CANVAS_API_KEY, type CanvasApi, type CanvasNodeData, type CanvasKind } from './context'
import { deltaBetween, mergeDraft, type CanvasDraft, type Choices, type Conflict } from './canvasDraft'
import { draftKeys, draftsFor, writeDraft, type StoredDraft } from './canvasDraftStorage'
import CanvasDraftPanel from './CanvasDraftPanel.vue'
import CanvasNodeSearch from './CanvasNodeSearch.vue'
import AssetPicker from '@/v2/components/AssetPicker.vue'
import { placeCanvasAssets } from './assetPlacement'
import ContentNode from './ContentNode.vue'
import GeneratorNode from './GeneratorNode.vue'
import NoteNode from './NoteNode.vue'
import LabelPopover from './LabelPopover.vue'
import RunBar from './RunBar.vue'
import VideoCompareDialog from './VideoCompareDialog.vue'
import { layoutActions, planNodeLayout, type LayoutAction } from './nodeLayout'
import { useCanvasHistory, type GeometryChange, type FragmentNode } from './useCanvasHistory'
import WorkflowPickerModal from './WorkflowPickerModal.vue'
import { switchWorkflowInputs } from './workflowSwitch'
import type { ParameterConfig } from '../generation-config/model'
import { resolveMediaSlots, type InputWire } from './mediaSlots'
import {
  planGeneratorMediaSlots,
  type AttachGlobalAssetResult,
  type MentionAttachItem,
} from './global-assets/mentionPrompt'
import { getWorkflowVersionCached } from './canvasResourceCache'
import { createGlobalAssetStore, assetKindLabel } from './global-assets/useGlobalAssetStore'
import CanvasGlobalAssetDrawer from './global-assets/CanvasGlobalAssetDrawer.vue'
import MobileGlobalAssetSheet from './global-assets/MobileGlobalAssetSheet.vue'
import GlobalAssetFormModal from './global-assets/GlobalAssetFormModal.vue'
import CaptureGlobalAssetModal from './global-assets/CaptureGlobalAssetModal.vue'
import LegacyDramaImportModal from './global-assets/LegacyDramaImportModal.vue'
import { useAssistantContextStore } from '@/v2/stores/assistantContext'
import { isAIAssistantEnabled } from '@/v2/app/featureFlags'
import { useDevice } from '@/v2/composables/useDevice'
import { confirmDialog, toast } from '@/v2/composables/useFeedback'
import GlassDrawer from '@/v2/components/GlassDrawer.vue'
import MobileNodeSheet from './MobileNodeSheet.vue'
import { useTimelineStore } from './editor/useTimelineStore'
import { TimelineCompositor } from './editor/TimelineCompositor'
import type { TimelineSourceNodeCandidate } from './editor/types'
import CanvasEditorDock from './editor/CanvasEditorDock.vue'
import CanvasEditorFullscreen from './editor/CanvasEditorFullscreen.vue'
import ExportRenderModal from './editor/ExportRenderModal.vue'
import MobileTimelineSheet from './editor/MobileTimelineSheet.vue'

const route = useRoute()
const router = useRouter()
const assistantCtx = useAssistantContextStore()
const aiAssistantEnabled = computed(() => isAIAssistantEnabled())
const historyPanelOpen = ref(false)
const globalAssetStore = createGlobalAssetStore()
const captureModal = ref<{ open: boolean; resourceId: number | null; initialPrompt: string }>({
  open: false,
  resourceId: null,
  initialPrompt: '',
})

const projectId = computed(() => Number(route.params.projectId) || persistedProjectId.value || 0)
const routeBoardId = computed(() => (route.params.boardId ? Number(route.params.boardId) : null))

/* 承载项目（m05057 迁移）：画布已从短剧项目内迁出为独立功能。旧 drama 路由带 projectId；
   新独立路由 /v2/canvas 不带——首块画布由后端默认项目接口创建，project_id 从响应回填。 */
const persistedProjectId = ref<number | null>(null)

const boards = ref<FreeCanvasBoardSummary[]>([])
const board = ref<FreeCanvasBoard | null>(null)
const labels = ref<{ id: number; name: string; color: string }[]>([])
const loadError = ref('')
const loading = ref(true)
const saveState = ref<'saved' | 'dirty' | 'saving' | 'conflict' | 'error'>('saved')

const flowNodes: Ref<FlowNode<CanvasNodeData>[]> = ref([])
const flowEdges = shallowRef<FlowEdge[]>([])
const canvasRoot = ref<HTMLElement | null>(null)
const boxSelect = ref(false)

const viewport = reactive({ x: 0, y: 0, zoom: 1 })
const FLOW_ID = 'free-canvas-flow'
const {
  onConnect,
  findNode,
  onNodesChange,
  onMoveEnd,
  getSelectedNodes,
  getSelectedEdges,
  addSelectedNodes,
  removeSelectedElements,
  setCenter,
  fitView,
  getViewport,
  vueFlowRef,
} = useVueFlow(FLOW_ID)

/* ── API 注入（子组件 ↔ 主视图契约） ─────────────────────── */

const pickerOpen = ref(false)
const pickerCurrentVersion = ref<number | null>(null)
let pickerTarget = ''
const workflowRequests = new Map<string, symbol>()

const canvasApi: CanvasApi = {
  get readOnly() { return isMobileReadonly.value },
  get isPhoneMode() { return isPhoneMode.value },
  get connectSourceId() { return connectSourceId.value },
  selectionRank(nodeId) {
    if (selectedVideoNodes.value.length < 2) return null
    const idx = selectedVideoNodes.value.findIndex((n) => n.id === nodeId)
    return idx >= 0 ? idx + 1 : null
  },
  timelineRanks(nodeId) {
    const pid = persistedNodeId(nodeId)
    if (!pid || pid <= 0) return []
    return timelineStore.nodeClipRanks.value.get(pid) || []
  },
  locateTimelineClipByNode(nodeId) {
    locateTimelineClipByNodeId(nodeId)
  },
  openMobileInspector(nodeId) {
    mobileInspectorId.value = nodeId
  },
  startTapConnect(nodeId) {
    connectSourceId.value = nodeId
    toast.info('请点击目标节点以建立连线')
  },
  resizeNode(id, size, move) {
    if (isMobileReadonly.value) return
    const node = findNode(id)
    if (!node) return
    const payload = (node.data as CanvasNodeData).canvas.payload
    const before = { ...move?.before, width: Number(payload.width) || null, height: Number(payload.height) || null }
    const after = { ...move?.after, ...size }
    changeGeometry([{ id, before, after }], size.width === null ? '恢复自适应大小' : '调整节点大小')
  },
  replaceInputEdges: (...args) => !guardMobile() && replaceEdges(...args),
  get labels() { return labels.value },
  updatePayload(nodeId, patch, opts) {
    if (isMobileReadonly.value) return
    const n = flowNodes.value.find((x) => x.id === nodeId)
    if (!n) return
    const canvas = (n.data as CanvasNodeData).canvas
    canvas.payload = { ...canvas.payload, ...patch }
    // silent 仅表示不打断输入焦点的轻量保存；非 silent（工作流绑定等）也走同一防抖管道。
    queueNodeForSave(n)
    scheduleSave()
  },
  openWorkflowPicker(nodeId) {
    if (isMobileReadonly.value) return
    const n = flowNodes.value.find((x) => x.id === nodeId)
    if (!n) return
    pickerTarget = nodeId
    pickerCurrentVersion.value = (n.data as CanvasNodeData).canvas.payload?.workflow_version_id ?? null
    pickerOpen.value = true
  },
  /** 素材库重选（m04506-⑥）：记住目标节点，选中后替换其 resource 而非新建。 */
  openAssetPicker(nodeId) {
    if (isMobileReadonly.value) return
    if (!flowNodes.value.find((x) => x.id === nodeId)) return
    assetPicker.value = { mode: 'replace', nodeId }
  },
  async runNode(nodeId) {
    await runFromCanvas([nodeId])
  },
  extractFirstFrame(nodeId) {
    return extractEdgeFrameFromCanvas(nodeId, 'first')
  },
  async appendTakes(nodeIds) {
    if (guardMobile() || !nodeIds.length || !await finishEditing()) return false
    const nodes = nodeIds.map(id => flowNodes.value.find(n => n.id === id))
    if (nodes.some(n => !n || n.type !== 'content' || persistedNodeId(n.id) <= 0)) return false
    if (!await timelineStore.ensureLoaded()) return false
    const fresh = nodes.filter(n => !timelineStore.nodeClipRanks.value.get(persistedNodeId(n!.id))?.length)
    if (!fresh.length) {
      toast.info('所选片段已在时间轴')
      return true
    }
    await addNodesToEditor(fresh as FlowNode<CanvasNodeData>[])
    return true
  },
  async createShots(nodeId, prompts, promptKey, submit) {
    const src = flowNodes.value.find(n => n.id === nodeId && n.type === 'generator')
    if (!src?.data || !prompts.length || prompts.length > 12 || runRunning.value) return false
    const base = src.data.canvas.payload
    const group = newCanvasClientId()
    const links = flowEdges.value.filter(e => e.target === nodeId)
      .sort((a, b) => (Number(a.id) > 0 ? Number(a.id) : Infinity) - (Number(b.id) > 0 ? Number(b.id) : Infinity))
    const connections: Connection[] = []
    const left = Math.max(...flowNodes.value.map(n => n.position.x + (findNode(n.id)?.dimensions?.width || 340))) + 100
    const shots = prompts.map((prompt, i) => {
      const copy = JSON.parse(JSON.stringify(base))
      for (const key of ['run', 'take_locked', 'selected_take', 'canvas_client_id']) delete copy[key]
      copy.prompt = prompt
      if (!['tela','gemini_image'].includes(copy.execution_provider)) copy.params = { ...copy.params, [promptKey]: prompt }
      copy.shot_group = group
      copy.shot_number = i + 1
      copy.title = '分镜 ' + (i + 1)
      const shot = newNode('generator', copy, { x: left + i * 820, y: src.position.y })
      for (const e of links) connections.push({ source: e.source, sourceHandle: e.sourceHandle || 'out',
        target: shot.id, targetHandle: e.targetHandle || 'in' })
      return shot
    })
    if (!addCanvasNodes(shots, connections, '批量创建分镜')) return false
    if (submit) await runFromCanvas(shots.map(n => n.id))
    return true
  },
  async composeShot(nodeId, prompt, maskId, continueShot, tracked) {
    const frame = continueShot ? await extractEdgeFrameFromCanvas(nodeId, 'tail') : undefined
    if (continueShot && !frame) return false
    const src = flowNodes.value.find(n => frame ? persistedNodeId(n.id) === frame.id : n.id === nodeId)
    if (!src) return false
    const video = src.data?.canvas.payload.media_type === 'video'
    const mode = maskId ? (video ? 'video_inpaint' : 'image_inpaint') : video ? 't2v' : 'i2v'
    const { x, y } = src.position
    const generator = newNode('generator', {
      execution_provider: 'tela', tela: { mode }, prompt,
    }, { x: x + Math.max(380, (findNode(src.id)?.dimensions?.width || 0) + 60), y })
    const link = (source: string) => ({ source, target: generator.id, sourceHandle: 'out', targetHandle: 'in' })
    const links = mode === 't2v' ? [] : [link(src.id)]
    const nodes = [generator]
    if (maskId) {
      const mask = newNode('content', {
        resource_id: maskId, media_type: tracked ? 'video' : 'image', source: 'uploads',
        title: tracked ? '跟踪遮罩' : '静态遮罩', mask_source_id: src.data?.canvas.payload.resource_id,
      }, { x, y: y + Math.max(340, (findNode(src.id)?.dimensions?.height || 0) + 50) })
      nodes.unshift(mask)
      links.push(link(mask.id))
    }
    return addCanvasNodes(nodes, links, maskId ? '遮罩重绘' : '创建分镜')
  },
  extractTailFrame(nodeId) {
    return extractEdgeFrameFromCanvas(nodeId, 'tail')
  },
  getGlobalAssetSync(payload) {
    return globalAssetStore.getNodeSyncStatus(payload)
  },
  syncNodeGlobalAsset(nodeId) {
    syncCanvasNodeGlobalAsset(nodeId)
  },
  openGlobalAssetDetail(assetId) {
    if (isPhoneMode.value) {
      globalAssetStore.openEditModal(assetId)
    } else {
      globalAssetStore.openAssetInDrawer(assetId, true)
    }
  },
  openCaptureGlobalAsset(rid, initialPrompt = '') {
    let promptDraft = initialPrompt.trim()
    if (!promptDraft) {
      const targetNode = (flowNodes.value as FlowNode<CanvasNodeData>[]).find(
        (n) => Number(n.data?.canvas?.payload?.resource_id) === rid,
      )
      if (targetNode) {
        const incoming = flowEdges.value.find((e) => e.target === targetNode.id)
        const src = incoming ? findNode(incoming.source) : null
        const srcPrompt = src?.data?.canvas?.kind === 'generator' ? String(src.data.canvas.payload?.prompt || '').trim() : ''
        if (srcPrompt) promptDraft = srcPrompt
      }
    }
    captureModal.value = { open: true, resourceId: rid, initialPrompt: promptDraft }
  },
  get globalAssets() {
    void globalAssetStore.ensureLoaded()
    return globalAssetStore.items.value
  },
  get globalAssetThumbs() {
    return globalAssetStore.thumbs.value
  },
  attachGlobalAssetToGenerator(generatorNodeId, assetId, variantId = null) {
    return attachGlobalAssetNodeToGenerator(generatorNodeId, assetId, variantId)
  },
  attachGlobalAssetsToGenerator(generatorNodeId, items, opts) {
    return attachMultipleGlobalAssetsToGenerator(generatorNodeId, items, opts)
  },
  removeNode(nodeId) {
    removeCanvasNodes([nodeId])
  },
}
provide(CANVAS_API_KEY, canvasApi)

/* ── 加载 ──────────────────────────────────────────────── */

const conflicts = shallowRef<Conflict[]>([])
const otherDrafts = shallowRef<StoredDraft[]>([])
const draftProblem = ref('')
const draftSaved = ref(false)
const showDrafts = ref(false)
let resolution: { draft: CanvasDraft; remote: FreeCanvasBoard } | undefined
let loadGeneration = 0

function canUseOfflineDraft(error: any) {
  const status = error?.response?.status
  return !status || status === 408 || status >= 500
}

async function load() {
  const generation = ++loadGeneration
  editingName.value = false
  nameError.value = ''
  const requestedId = routeBoardId.value
  loading.value = true
  const savedDrafts = requestedId ? await draftsFor(requestedId).catch((): StoredDraft[] => []) : []
  if (generation !== loadGeneration) return
  const own = savedDrafts.find(r => r.key === draftKeys(requestedId!).key)
  otherDrafts.value = savedDrafts.filter(r => r !== own)
  showDrafts.value = false
  conflicts.value = []
  resolution = undefined
  discardPendingSave()
  draftProblem.value = ''
  draftSaved.value = false
  needsRemoteBase = false
  loading.value = true
  loadError.value = ''
  if (board.value && board.value.id !== requestedId) {
    board.value = null
    flowNodes.value = []
    flowEdges.value = []
  }
  removeSelectedElements()
  labelPop.open = false
  pickerOpen.value = false
  pickerTarget = ''
  assetPicker.value = null
  paneMenu.open = false
  nodeMenu.open = false
  try {
    if (!projectId.value) {
      // 独立入口首载（无 projectId）：拿当前用户的默认画布项目（后端自动建"个人画布"项目）
      const proj = await freeCanvasApi.ensureProject()
      if (generation !== loadGeneration) return
      persistedProjectId.value = Number(proj.id)
    }
    const [availableBoards, projectLabels] = await Promise.all([
      boards.value.length ? boards.value : freeCanvasApi.listBoards(projectId.value),
      freeCanvasApi.listLabels(projectId.value),
    ])
    if (generation !== loadGeneration) return
    boards.value = availableBoards
    labels.value = projectLabels
    let target = requestedId ?? boards.value[0]?.id ?? null
    if (!target) {
      if (isMobileReadonly.value) return
      const created = await freeCanvasApi.createBoard(projectId.value, { title: '画布 1' })
      if (generation !== loadGeneration) return
      boards.value = [created as unknown as FreeCanvasBoardSummary, ...boards.value]
      target = created.id
    }
    if (!requestedId || target !== requestedId) {
      await router.replace({ name: 'v2-free-canvas', params: { boardId: String(target) } })
      return // watch routeBoardId 会再触发 load
    }
    const got: FreeCanvasBoard = await freeCanvasApi.getBoard(requestedId)
    if (generation !== loadGeneration) return
    if (own && !isMobileReadonly.value) restoreDraft(own.draft, got)
    else installGraph(got, got)
  } catch (e: any) {
    if (generation !== loadGeneration) return
    if (canUseOfflineDraft(e) && own) {
      persistedProjectId.value = own.draft.base.project_id
      if (isMobileReadonly.value) installGraph(own.draft.base, mergeDraft(own.draft, own.draft.base).board)
      else restoreDraft(own.draft, own.draft.base, true)
      loadError.value = '连接中断，已打开本机草稿。'
    } else {
      if (!canUseOfflineDraft(e)) otherDrafts.value = []
      loadError.value = e?.response?.data?.message || (otherDrafts.value.length ? '连接中断，可打开其他页面保留的本机草稿。' : e?.message) || '画布加载失败'
    }
  } finally {
    if (generation === loadGeneration) loading.value = false
  }
}

function nodeToFlow(n: FreeCanvasBoard['nodes'][number]): FlowNode<CanvasNodeData> {
  // kind 以后端字段为准（节点表列），payload 只是自由 JSON 不携带 kind；
  // 旧 payload.canvas 包装仅作兼容兜底，kind 一律不信 payload。
  const canvas = { kind: (n.kind as CanvasKind) || 'content' as CanvasKind, payload: n.payload || {}, label_ids: n.label_ids || [] }
  // 手动尺寸才同步 wrapper style（m06814-2）：后端列上的 220/180 默认值不代表
  // 节点真实可见尺寸（autoMedia 自适应），无手动尺寸时让 wrapper 按 DOM 实测，
  // 否则 resizer 手柄会锚在过期的列尺寸上悬空。
  const manualW = (canvas.payload as any)?.width
  const manualH = (canvas.payload as any)?.height
  const style: Record<string, string> = {}
  if (manualW) style.width = `${manualW}px`
  if (manualH) style.height = `${manualH}px`
  return {
    id: String(n.id),
    type: canvas.kind,
    position: { x: n.pos_x, y: n.pos_y },
    ...(Object.keys(style).length ? { style } : {}),
    data: { canvas: { kind: canvas.kind, payload: canvas.payload || {}, label_ids: canvas.label_ids || [] } },
  }
}

function edgeToFlow(edge: FreeCanvasBoard['edges'][number], source = String(edge.from_node_id), target = String(edge.to_node_id)): FlowEdge {
  return { id: String(edge.id), source, target, sourceHandle: edge.from_port || 'out', targetHandle: edge.to_port || 'in' }
}

async function finishEditing() {
  if (!board.value) return true
  await flushSave()
  return saveState.value === 'saved'
}

async function saveBeforeNavigation() {
  if (!board.value || await finishEditing()) return true
  await draftWrite
  return draftSaved.value
}
onBeforeRouteUpdate((to, from) => to.params.boardId === from.params.boardId || saveBeforeNavigation())
onBeforeRouteLeave(saveBeforeNavigation)
watch(routeBoardId, () => { void load() })
onMounted(() => { void load() })
onBeforeUnmount(() => { ++loadGeneration })

/** 先确认当前编辑已保存，再读取画布的持久化快照。 */
const refreshing = ref(false)
async function reloadBoard() {
  if (refreshing.value || loading.value) return
  refreshing.value = true
  try {
    if (conflicts.value.length) { showDrafts.value = true; return }
    if (!await finishEditing()) return
    await load()
  } finally {
    refreshing.value = false
  }
}

/* ── 保存管线（防抖 800ms + 乐观锁 + delta/patch 串行单飞） ── */

const lockVersion = ref(0)
let saveTimer: number | null = null
let saveFlight: Promise<void> = Promise.resolve()
let viewportDirty = false
let nextLocalId = -1
const serverNodeIds = new Map<number, number>()
const serverEdgeIds = new Map<string, number>()
const localNodeClients = new Map<number, string>()
const localEdgeEndpoints = new Map<number, PendingEdge>()

function persistedNodeId(localId: string | number): number {
  return serverNodeIds.get(Number(localId)) ?? Number(localId)
}

type PendingNode = NonNullable<Parameters<typeof freeCanvasApi.delta>[1]['upsert_nodes']>[number]
type PendingEdge = { from_node_id: number; from_port: string; to_node_id: number; to_port: string }

function emptyDelta() {
  return {
    nodes: new Map<number, PendingNode>(),
    edges: new Map<string, PendingEdge>(),
    removedNodes: new Set<number>(),
    removedEdges: new Set<string>(),
    restoredEdges: new Set<string>(),
  }
}

let pending = emptyDelta()
let sending: ReturnType<typeof emptyDelta> | undefined
let sendingViewport: FreeCanvasBoard['viewport'] | undefined
let needsRemoteBase = false
let draftWrite: Promise<void> = Promise.resolve()
let writeNumber = 0
let consecutive409 = 0

function isRemovingNode(serverId: number) {
  return [sending, pending].some(batch => batch && [...batch.removedNodes].some(id => persistedNodeId(id) === serverId))
}
function isRemovingEdge(serverId: number) {
  return [sending, pending].some(batch => batch && [...batch.removedEdges].some(id => edgeNumber(id) === serverId))
}
function edgeNumber(id: string) { return serverEdgeIds.get(id) ?? Number(id.replace(/^edge/, '')) }
function acceptBoardRevision(baseVersion: number, latest: FreeCanvasBoard) {
  if (board.value?.id !== latest.id || lockVersion.value !== baseVersion || board.value.lock_version !== baseVersion) return false
  board.value = latest
  lockVersion.value = latest.lock_version
  if (unsavedGraph.value) checkpoint()
  return true
}

function captureDraft(): CanvasDraft | null {
  if (resolution) return resolution.draft
  if (!board.value) return null
  const nodes = new Map<number, FreeCanvasBoard['nodes'][number]>()
  const edges = new Map<number, FreeCanvasBoard['edges'][number]>()
  const removedNodes = new Set<number>()
  const restoredNodes = new Set<number>()
  const restoredEdges = new Set<number>()
  const removedEdges = new Set<number>()
  for (const batch of [sending, pending]) {
    if (!batch) continue
    for (const [id, n] of batch.nodes) {
      const real = persistedNodeId(id)
      removedNodes.delete(real)
      if (n.restore) restoredNodes.add(real)
      nodes.set(real, { id: real, kind: n.kind, pos_x: n.pos_x, pos_y: n.pos_y, width: n.width ?? null,
        height: n.height ?? null, payload: n.payload ?? {}, label_ids: n.label_ids ?? [] })
    }
    for (const [id, e] of batch.edges) {
      const real = edgeNumber(id)
      removedEdges.delete(real)
      if (batch.restoredEdges.has(id)) restoredEdges.add(real)
      edges.set(real, { ...e, id: real, from_node_id: persistedNodeId(e.from_node_id), to_node_id: persistedNodeId(e.to_node_id) })
    }
    for (const id of batch.removedNodes) { const real = persistedNodeId(id); nodes.delete(real); restoredNodes.delete(real); removedNodes.add(real) }
    for (const id of batch.removedEdges) { const real = edgeNumber(id); edges.delete(real); restoredEdges.delete(real); removedEdges.add(real) }
  }
  if (!nodes.size && !edges.size && !removedNodes.size && !removedEdges.size && !viewportDirty && !sendingViewport) return null
  const removedClients = [...removedNodes].flatMap(id => {
    const client = localNodeClients.get(id)
    return client ? [{ id, client }] : []
  })
  const removedLinks = [...removedEdges].flatMap(id => {
    const e = localEdgeEndpoints.get(id)
    return e ? [{ ...e, id, from_node_id: persistedNodeId(e.from_node_id), to_node_id: persistedNodeId(e.to_node_id) }] : []
  })
  return { base: board.value, nodes: [...nodes.values()], edges: [...edges.values()], removedNodes: [...removedNodes], restoredNodes: [...restoredNodes], removedClients, removedLinks,
    removedEdges: [...removedEdges], restoredEdges: [...restoredEdges], ...(viewportDirty || sendingViewport ? { viewport: { ...viewport } } : {}) }
}

let checkpointTimer: number | null = null
function checkpoint() {
  if (checkpointTimer !== null) {
    window.clearTimeout(checkpointTimer)
    checkpointTimer = null
  }
  if (!board.value || isMobileReadonly.value) return
  const seq = ++writeNumber
  const draft = captureDraft()
  draftSaved.value = false
  draftWrite = writeDraft(board.value.id, draft).then(() => {
    if (seq === writeNumber) { draftSaved.value = !!draft; draftProblem.value = '' }
  }).catch(() => {
    if (seq === writeNumber && draft) draftProblem.value = '本机草稿保存失败，请保持页面打开并重试保存。'
  })
}
function scheduleCheckpoint() {
  if (!board.value || isMobileReadonly.value) return
  if (checkpointTimer !== null) window.clearTimeout(checkpointTimer)
  checkpointTimer = window.setTimeout(() => {
    checkpointTimer = null
    checkpoint()
  }, 500)
}

function installGraph(remote: FreeCanvasBoard, graph: FreeCanvasBoard) {
  serverNodeIds.clear()
  serverEdgeIds.clear()
  localNodeClients.clear()
  localEdgeEndpoints.clear()
  board.value = remote
  lockVersion.value = remote.lock_version
  const view = graph.viewport ?? { x: 0, y: 0, zoom: 1 }
  Object.assign(viewport, view)
  // UI mutations (including live run status) must not modify the three-way merge baseline.
  flowNodes.value = graph.nodes.map(n => nodeToFlow(JSON.parse(JSON.stringify(n)))) as any
  flowEdges.value = graph.edges.map(e => edgeToFlow(e))
  nextLocalId = Math.min(nextLocalId, ...graph.nodes.map(n => n.id - 1), ...graph.edges.map(e => e.id - 1))
  removeSelectedElements()
  saveState.value = 'saved'
  const gaIds = [...new Set(graph.nodes.map((n) => Number(n.payload?.global_asset_id || 0)).filter((id) => id > 0))]
  if (gaIds.length) void globalAssetStore.syncSummaryBatch(gaIds)
}

function restoreDraft(draft: CanvasDraft, remote: FreeCanvasBoard, offline = false, choices: Choices = {}) {
  const result = mergeDraft(draft, remote, choices)
  for (const n of result.board.nodes) {
    if (n.id < 0 && !n.payload.canvas_client_id) n.payload = { ...n.payload, canvas_client_id: newCanvasClientId() }
  }
  installGraph(remote, result.board)
  if (result.conflicts.length) clearHistory()
  // If the revision has not moved, an earlier tab request can still commit after
  // this GET. Replay the original intent at that revision even when the current
  // rows already look right (e.g. undo while DELETE was still travelling).
  const delta = offline || (remote.lock_version === draft.base.lock_version && !result.conflicts.length)
    ? draft : deltaBetween(remote, result.board)
  needsRemoteBase = offline
  for (const n of delta.removedClients ?? []) localNodeClients.set(n.id, n.client)
  for (const e of delta.removedLinks ?? []) localEdgeEndpoints.set(e.id, e)
  pending = emptyDelta()
  for (const n of delta.nodes) {
    pending.nodes.set(n.id, draft.restoredNodes?.includes(n.id) ? { ...n, restore: true } : n)
    if (n.id < 0 && n.payload.canvas_client_id) localNodeClients.set(n.id, n.payload.canvas_client_id)
  }
  for (const { id, ...endpoints } of delta.edges) {
    pending.edges.set(String(id), endpoints)
    if (draft.restoredEdges?.includes(id)) pending.restoredEdges.add(String(id))
  }
  delta.removedNodes.forEach(id => pending.removedNodes.add(id))
  delta.removedEdges.forEach(id => pending.removedEdges.add(String(id)))
  viewportDirty = delta.viewport !== undefined
  conflicts.value = result.conflicts.filter(c => !choices[c.key])
  resolution = conflicts.value.length ? { draft, remote } : undefined
  unsavedGraph.value = hasGraphChanges(pending) || !!resolution
  if (resolution) {
    saveState.value = 'conflict'
    showDrafts.value = true
    checkpoint()
  } else if (unsavedGraph.value || viewportDirty) {
    if (offline) { saveState.value = 'error'; checkpoint() }
    else scheduleSave()
  } else checkpoint()
}

function chooseConflicts(choices: Choices) {
  if (!resolution) return
  restoreDraft(resolution.draft, resolution.remote, false, choices)
  if (!resolution) { showDrafts.value = false; void flushSave() }
}
async function openOtherDraft(r: StoredDraft) {
  const target = r.draft.base.id
  if (routeBoardId.value !== target || !await finishEditing()) return
  let latest: FreeCanvasBoard
  let offline = false
  try { latest = await freeCanvasApi.getBoard(target) }
  catch (e: any) {
    if (routeBoardId.value !== target) return
    if (!canUseOfflineDraft(e)) { loadError.value = '无法访问这张画布'; return }
    persistedProjectId.value = r.draft.base.project_id
    latest = r.draft.base
    offline = true
  }
  if (routeBoardId.value !== target) return
  showDrafts.value = false
  restoreDraft(r.draft, latest, offline)
  clearHistory()
}

const unsavedGraph = ref(false)

function hasGraphChanges(delta: ReturnType<typeof emptyDelta>) {
  return !!(delta.nodes.size || delta.edges.size || delta.removedNodes.size || delta.removedEdges.size)
}

function warnBeforeUnload(event: BeforeUnloadEvent) {
  event.preventDefault()
  event.returnValue = ''
}

watch(unsavedGraph, (dirty) => {
  if (dirty) window.addEventListener('beforeunload', warnBeforeUnload)
  else window.removeEventListener('beforeunload', warnBeforeUnload)
}, { flush: 'sync' })

function discardPendingSave() {
  if (saveTimer !== null) window.clearTimeout(saveTimer)
  saveTimer = null
  if (checkpointTimer !== null) {
    window.clearTimeout(checkpointTimer)
    checkpointTimer = null
  }
  pending = emptyDelta()
  unsavedGraph.value = false
  viewportDirty = false
  consecutive409 = 0
  saveState.value = 'saved'
}

function scheduleSave() {
  for (const [id, e] of pending.edges) localEdgeEndpoints.set(edgeNumber(id), e)
  if (hasGraphChanges(pending)) unsavedGraph.value = true
  scheduleCheckpoint()
  if (saveState.value === 'conflict') return
  saveState.value = 'dirty'
  if (saveTimer !== null) window.clearTimeout(saveTimer)
  saveTimer = window.setTimeout(() => void flushSave(), 800)
}

function queueNodeForSave(n: FlowNode, restore = false) {
  const id = Number(n.id)
  if (!Number.isSafeInteger(id) || id === 0) return
  const canvas = (n.data as CanvasNodeData).canvas
  if (id < 0 && canvas.payload.canvas_client_id) localNodeClients.set(id, canvas.payload.canvas_client_id)
  pending.nodes.set(id, {
    id, ...(restore || pending.nodes.get(id)?.restore ? { restore: true } : {}), kind: canvas.kind, pos_x: n.position.x, pos_y: n.position.y,
    width: Number(canvas.payload.width) || null,
    height: Number(canvas.payload.height) || null,
    payload: canvas.payload, label_ids: canvas.label_ids,
  })
}

/** All entry points (timer, reload, navigation and Run) share this queue. */
function flushSave(): Promise<void> {
  if (saveTimer !== null) window.clearTimeout(saveTimer)
  saveTimer = null
  saveFlight = saveFlight.then(savePending)
  return saveFlight
}

async function savePending() {
  if (!board.value || isMobileReadonly.value || saveState.value === 'conflict') return
  const boardId = board.value.id
  if (needsRemoteBase) {
    try {
      const latest: FreeCanvasBoard = await freeCanvasApi.getBoard(boardId)
      if (board.value?.id !== boardId) return
      const draft = captureDraft()
      if (draft) restoreDraft(draft, latest)
      else { installGraph(latest, latest); needsRemoteBase = false }
      if (resolution) return
    } catch {
      saveState.value = 'error'
      return
    }
  }
  const batch = pending
  pending = emptyDelta()
  sending = batch
  const view = viewportDirty ? { ...viewport } : null
  sendingViewport = view
  viewportDirty = false
  let needsDelta = hasGraphChanges(batch)
  if (!needsDelta && !view) {
    sending = undefined
    saveState.value = unsavedGraph.value ? 'dirty' : 'saved'
    return
  }
  saveState.value = 'saving'
  try {
    if (needsDelta) {
      const res: FreeCanvasBoard = await freeCanvasApi.delta(boardId, {
        lock_version: lockVersion.value,
        upsert_nodes: Array.from(batch.nodes, ([id, n]) => ({ ...n, id: persistedNodeId(id) })),
        upsert_edges: Array.from(batch.edges, ([id, e]) => ({
          ...(edgeNumber(id) > 0 ? { id: edgeNumber(id) } : {}),
          ...e, from_node_id: persistedNodeId(e.from_node_id), to_node_id: persistedNodeId(e.to_node_id),
        })),
        remove_node_ids: Array.from(batch.removedNodes, persistedNodeId).filter(id => id > 0),
        remove_edge_ids: Array.from(batch.removedEdges, id => serverEdgeIds.get(id) ?? Number(id)).filter(id => id > 0),
      })
      if (board.value?.id !== boardId) return
      lockVersion.value = res.lock_version
      // Keep the Vue key stable throughout the gesture. The server ID is used only on the wire.
      const byClientId = new Map(res.nodes.map(n => [n.payload.canvas_client_id, n.id]))
      for (const [id, n] of batch.nodes) {
        if (id >= 0) continue
        const real = byClientId.get(n.payload?.canvas_client_id)
        if (real) serverNodeIds.set(id, real)
      }
      for (const [id, edge] of batch.edges) {
        const saved = res.edges.find(e => e.from_node_id === persistedNodeId(edge.from_node_id)
          && e.to_node_id === persistedNodeId(edge.to_node_id) && e.from_port === edge.from_port && e.to_port === edge.to_port)
        if (saved) serverEdgeIds.set(id, saved.id)
      }
      needsDelta = false
      sending = undefined
      board.value = res
      if ([...batch.nodes.values()].some(n => n.restore)) {
        // A task may have completed while its generator was archived.
        mergeOutputRows(res.nodes, res.edges)
        for (const [id, n] of batch.nodes) {
          if (!n.restore) continue
          const live = flowNodes.value.find(v => Number(v.id) === id)
          const saved = res.nodes.find(v => v.id === persistedNodeId(id))
          if (live?.data && saved) {
            const payload = live.data.canvas.payload
            if (saved.payload.run) payload.run = saved.payload.run
            else delete payload.run
            const droppedLabels = n.label_ids?.filter(label => !saved.label_ids.includes(label)) ?? []
            if (droppedLabels.length) {
              live.data.canvas.label_ids = live.data.canvas.label_ids.filter(label => !droppedLabels.includes(label))
              const next = pending.nodes.get(id)
              if (next) next.label_ids = [...live.data.canvas.label_ids]
            }
          }
        }
      }
      unsavedGraph.value = hasGraphChanges(pending)
    }
    if (view) {
      // 仅更新视口单列，避免重传整张画布并避免与并发编辑/生成抢 lock_version 触发 409
      await freeCanvasApi.patchViewport(boardId, view)
      if (board.value?.id !== boardId) return
      board.value.viewport = view
    }
    consecutive409 = 0
    loadError.value = ''
    saveState.value = hasGraphChanges(pending) || viewportDirty ? 'dirty' : 'saved'
  } catch (e: any) {
    if (board.value?.id !== boardId) return
    if (needsDelta) {
      pending.nodes = new Map([...batch.nodes, ...pending.nodes])
      pending.edges = new Map([...batch.edges, ...pending.edges])
      for (const id of batch.restoredEdges) if (!pending.removedEdges.has(id)) pending.restoredEdges.add(id)
      for (const id of batch.removedNodes) if (!pending.nodes.has(id)) pending.removedNodes.add(id)
      for (const id of batch.removedEdges) if (!pending.edges.has(id)) pending.removedEdges.add(id)
      for (const id of pending.removedNodes) pending.nodes.delete(id)
      for (const id of pending.removedEdges) pending.edges.delete(id)
      for (const [id, e] of pending.edges) {
        if (pending.removedNodes.has(e.from_node_id) || pending.removedNodes.has(e.to_node_id)) pending.edges.delete(id)
      }
    }
    if (view) viewportDirty = true
    sending = undefined
    sendingViewport = undefined
    saveState.value = 'error'
    if (e?.response?.status === 409) {
      consecutive409 += 1
      const serverMsg = e?.response?.data?.message || e?.response?.data?.detail || ''
      try {
        const latest: FreeCanvasBoard = await freeCanvasApi.getBoard(boardId)
        if (board.value?.id !== boardId) return
        if (consecutive409 >= 2) {
          // 防止“节点已删除”等不可自动合并的 409 陷入每 800ms 无限重试死循环
          installGraph(latest, latest)
          discardPendingSave()
          clearHistory()
          consecutive409 = 0
          const msg = serverMsg ? `${serverMsg}（已自动同步为服务器最新画布）` : '画布已同步为服务器最新状态，请确认后继续操作'
          loadError.value = msg
          toast.warn(msg)
          return
        }
        const draft = captureDraft()
        if (draft) restoreDraft(draft, latest)
        return
      } catch { /* keep the pending batch until the network returns */ }
    }
    loadError.value = e?.response?.data?.message || '暂未同步到服务器，可重试保存。'
  } finally {
    sending = undefined
    sendingViewport = undefined
    if (board.value?.id === boardId) checkpoint()
  }
}

function retryPending() { if (board.value && !resolution) void flushSave() }
onMounted(() => window.addEventListener('online', retryPending))
onBeforeUnmount(() => {
  window.removeEventListener('online', retryPending)
  window.removeEventListener('beforeunload', warnBeforeUnload)
  if (saveTimer) window.clearTimeout(saveTimer)
  void flushSave()
})

/* ── 画布交互：连线 / 拖动 / 视口 / 选择 ─────────────────── */

const {
  undo, redo, undoList, redoList, replay, replaySteps,
  replaceEdges, changeGeometry, addFragment, removeFragment, recordPayload, clearHistory,
} = useCanvasHistory(
  () => board.value?.id, () => flowNodes.value as FlowNode<CanvasNodeData>[], () => flowEdges.value,
  (removeIds, add, restoring) => {
    const removed = new Set(removeIds)
    const next = flowEdges.value.filter(edge => !removed.has(edge.id))
    for (const e of flowEdges.value) {
      if (!removed.has(e.id)) continue
      localEdgeEndpoints.set(edgeNumber(e.id), { from_node_id: Number(e.source), to_node_id: Number(e.target),
        from_port: e.sourceHandle || 'out', to_port: e.targetHandle || 'in' })
      pending.edges.delete(e.id)
      pending.restoredEdges.delete(e.id)
      pending.removedEdges.add(e.id)
    }
    for (const connection of add) {
      const sourceHandle = connection.sourceHandle || 'out'
      const targetHandle = connection.targetHandle || 'in'
      // Replaying a deletion before its acknowledgement must coalesce on the same edge ID.
      const previous = [...pending.removedEdges, ...(sending?.removedEdges ?? [])].find(id => {
        const e = localEdgeEndpoints.get(edgeNumber(id))
        return e && e.from_node_id === Number(connection.source) && e.to_node_id === Number(connection.target)
          && e.from_port === sourceHandle && e.to_port === targetHandle
      })
      const id = previous ?? 'edge' + nextLocalId--
      pending.removedEdges.delete(id)
      if (restoring) pending.restoredEdges.add(id)
      next.push({ ...connection, id, sourceHandle, targetHandle })
      pending.edges.set(id, {
        from_node_id: Number(connection.source), from_port: sourceHandle,
        to_node_id: Number(connection.target), to_port: targetHandle,
      })
    }
    flowEdges.value = next
    scheduleSave()
  },
  (updates) => {
    let resized = false
    for (const { id, value } of updates) {
      const n = findNode(id)
      if (!n) continue
      if (value.x !== undefined || value.y !== undefined) {
        n.position = { x: value.x ?? n.position.x, y: value.y ?? n.position.y }
      }
      if (value.width !== undefined || value.height !== undefined) {
        resized = true
        const canvas = (n.data as CanvasNodeData).canvas
        const payload = { ...canvas.payload }
        // NodeResizer also sets inline wrapper dimensions. Restore both layers in one edit.
        const style: Styles = { ...(typeof n.style === 'function' ? n.style(n) : n.style) }
        for (const dimension of ['width', 'height'] as const) {
          const length = value[dimension]
          if (length === undefined) continue
          payload[dimension] = length
          n[dimension] = length ?? undefined
          if (length === null) delete style[dimension]
          else style[dimension] = length + 'px'
        }
        canvas.payload = payload
        n.style = style
      }
      queueNodeForSave(n)
    }
    scheduleSave()
    if (resized) void flushSave()
  },
  (removeIds, add, restoring) => {
    const deleting = new Set(removeIds)
    for (const id of removeIds.map(Number)) {
      pending.nodes.delete(id)
      pending.removedNodes.add(id)
    }
    const added = add.map(n => {
      const canvas = n.data.canvas
      const node = nodeToFlow({ id: Number(n.id), kind: canvas.kind, pos_x: n.position.x, pos_y: n.position.y,
        width: canvas.payload.width ?? null, height: canvas.payload.height ?? null, payload: canvas.payload, label_ids: canvas.label_ids })
      pending.removedNodes.delete(Number(n.id))
      queueNodeForSave(node, restoring)
      return node
    })
    flowNodes.value = [...(flowNodes.value as FlowNode<CanvasNodeData>[]).filter(n => !deleting.has(n.id)), ...added]
    scheduleSave()
  },
  n => {
    const client = n.data.canvas.payload.canvas_client_id
    if (client) {
      for (const [id, key] of localNodeClients) if (key === client) return String(id)
    }
    return Number(n.id) > 0 ? n.id : String(nextLocalId--)
  },
  (id, patch) => canvasApi.updatePayload(id, patch),
)

function removeCanvasNodes(ids: string[], extraEdgeIds: string[] = []) {
  if (loading.value || guardMobile()) return false
  return removeFragment(ids, extraEdgeIds, ids.length > 1 ? '删除所选节点' : '删除节点')
}

function addCanvasNodes(nodes: FlowNode<CanvasNodeData>[], connections: Connection[], label: string) {
  if (loading.value || guardMobile() || !nodes.every(n => !!n.data?.canvas)) return false
  return addFragment(nodes as FragmentNode[], connections, label)
}

onConnect((connection: Connection) => {
  if (!guardMobile()) replaceEdges([], [connection], '连接')
})

const selectedEdges = computed(() => getSelectedNodes.value.length ? [] : getSelectedEdges.value)
const edgeDetails = computed(() => {
  const selected = selectedEdges.value
  if (selected.length !== 1) return ''
  const edge = selected[0]
  const title = (node: GraphNode) => {
    const p = node.data?.canvas?.payload || {}
    return String(p.title || p.filename || p.workflow_name || p.text || (p.resource_id ? '素材 #' + p.resource_id : '节点 ' + node.id))
  }
  const handle = canvasRoot.value?.querySelector<HTMLElement>(
    '.vue-flow__handle[data-nodeid="' + CSS.escape(edge.target) + '"][data-handleid="' + CSS.escape(edge.targetHandle || 'in') + '"]',
  )
  return title(edge.sourceNode) + ' → ' + title(edge.targetNode) + ' · ' + (handle?.title || '输入')
})

watch(selectedEdges, (selected, _, onCleanup) => {
  const endpoints = new Set(selected.flatMap(e => [e.source, e.target]))
  const elements = Array.from(canvasRoot.value?.querySelectorAll<HTMLElement>('.vue-flow__node') || [])
    .filter(el => endpoints.has(el.dataset.id || ''))
  for (const el of elements) el.classList.add('fc-edge-endpoint')
  onCleanup(() => { for (const el of elements) el.classList.remove('fc-edge-endpoint') })
}, { flush: 'post' })

function disconnectSelection() {
  if (!selectedEdges.value.length || guardMobile()) return false
  return replaceEdges(selectedEdges.value.map(e => e.id), [], '断开连线')
}

function deleteSelection() {
  const nodes = getSelectedNodes.value.map(n => n.id)
  if (!nodes.length) return disconnectSelection()
  return removeCanvasNodes(nodes, getSelectedEdges.value.map(e => e.id))
}

function selectAllCanvasNodes() {
  const nodes = flowNodes.value.flatMap(n => findNode(n.id) ?? [])
  if (!nodes.length || guardMobile()) return false
  addSelectedNodes(nodes)
  return true
}

const auth = useAuthStore()
const clipboard = shallowRef<CanvasFragment>()
const copyNotice = ref('')
let copyNoticeTimer: number | undefined
onBeforeUnmount(() => window.clearTimeout(copyNoticeTimer))
const canPaste = computed(() => !!clipboard.value && !!board.value && !loading.value && !isMobileReadonly.value)
// A board switch keeps the clipboard. A login change discards the previous user's selections.
watch(() => auth.token, () => { clipboard.value = undefined }, { flush: 'sync' })
let copiedBoardId: number | undefined
let pasteOffset: { boardId: number; at: Position } | undefined

function copySelection() {
  if (isMobileReadonly.value || loading.value || !board.value) return false
  const fragment = captureFragment(getSelectedNodes.value, flowEdges.value)
  if (!fragment) return false
  clipboard.value = fragment
  copyNotice.value = `已复制 ${fragment.nodes.length} 个节点`
  window.clearTimeout(copyNoticeTimer)
  copyNoticeTimer = window.setTimeout(() => { copyNotice.value = '' }, 1800)
  copiedBoardId = board.value.id
  pasteOffset = undefined
  return true
}

function insertFragment(fragment: CanvasFragment, at: Position, label: string) {
  const allowed = new Set(labels.value.map(l => l.id))
  // Offline boards can be restored without the project label list. Existing node tags
  // also belong to this board's project and may safely be carried into a duplicate.
  for (const node of flowNodes.value) {
    for (const id of node.data?.canvas.label_ids || []) allowed.add(id)
  }
  const { nodes, edges } = instantiateFragment(fragment, at, allowed,
    () => ({ id: nextLocalId--, clientId: newCanvasClientId() }))
  if (!addCanvasNodes(nodes.map(nodeToFlow), edges, label)) return false
  const generation = loadGeneration
  void nextTick(() => {
    if (generation !== loadGeneration) return
    const inserted = nodes.map(n => findNode(String(n.id))).filter((n): n is GraphNode => !!n)
    if (inserted.length) {
      removeSelectedElements()
      addSelectedNodes(inserted)
    }
  })
  return true
}

function duplicateSelection() {
  if (isMobileReadonly.value || loading.value || !board.value) return false
  const fragment = captureFragment(getSelectedNodes.value, flowEdges.value)
  if (!fragment) return false
  const step = Math.round(28 / liveView.value.zoom)
  return insertFragment(fragment, { x: fragment.bounds.x + step, y: fragment.bounds.y + step }, '创建副本')
}

function pasteSelection(at?: Position) {
  const fragment = clipboard.value
  if (!canPaste.value || !board.value || !fragment) return false
  const rect = visibleCanvasRect()
  const step = Math.round(28 / liveView.value.zoom)
  const previous = pasteOffset?.boardId === board.value.id ? pasteOffset.at
    : copiedBoardId === board.value.id ? fragment.bounds : undefined
  const visibleOrigin = previous && previous.x >= rect.x && previous.y >= rect.y
    && previous.x + step < rect.x + rect.width && previous.y + step < rect.y + rect.height
  const point = at ?? (visibleOrigin ? { x: previous.x + step, y: previous.y + step } : {
    x: Math.round(rect.x + Math.max(0, (rect.width - fragment.bounds.width) / 2)),
    y: Math.round(rect.y + Math.max(0, (rect.height - fragment.bounds.height) / 2)),
  })
  if (!insertFragment(fragment, point, '粘贴节点')) return false
  pasteOffset = { boardId: board.value.id, at: point }
  return true
}

function onCanvasKey(event: KeyboardEvent) {
  if (isMobileReadonly.value || loading.value || !board.value || event.defaultPrevented || event.isComposing || event.altKey) return
  const target = event.target
  if (!(target instanceof Element) || (target !== document.body && !canvasRoot.value?.contains(target))) return
  if (target.closest('input, textarea, select, [contenteditable]:not([contenteditable="false"]), [role="textbox"], [role="dialog"]')
      || document.querySelector('[aria-modal="true"], dialog[open]')) return
  const key = event.key.toLowerCase()
  const modifier = event.ctrlKey || event.metaKey
  let handled = false
  if (modifier && (key === 'z' || key === 'y')) {
    handled = replay(key === 'y' || event.shiftKey ? 'redo' : 'undo')
  } else if (modifier && !event.shiftKey && key === 'c' && !window.getSelection()?.toString()) {
    handled = copySelection()
  } else if (modifier && !event.shiftKey && key === 'v') {
    handled = pasteSelection()
  } else if (modifier && !event.shiftKey && key === 'd') {
    handled = duplicateSelection()
  } else if (modifier && !event.shiftKey && key === 'a') {
    handled = selectAllCanvasNodes()
  } else if (!modifier && (key === 'delete' || key === 'backspace')) {
    handled = !event.repeat && deleteSelection()
  }
  if (handled) event.preventDefault()
}
onMounted(() => window.addEventListener('keydown', onCanvasKey))
onBeforeUnmount(() => window.removeEventListener('keydown', onCanvasKey))

type Position = { x: number; y: number }
function moveCanvasNodes(positions: { id: string; position: Position }[], label: string) {
  const changes: GeometryChange[] = []
  for (const { id, position } of positions) {
    const node = findNode(id)
    if (!node) return false
    changes.push({ id, before: { ...node.position }, after: position })
  }
  return changeGeometry(changes, label)
}

onNodesChange(events => {
  if (isMobileReadonly.value) return
  // A drag end carries its origin. Keyboard nudges also include the final position.
  const changes: GeometryChange[] = []
  for (const event of events) {
    if (event.type !== 'position' || event.dragging !== false || !event.from) continue
    const after = event.position ?? findNode(event.id)?.position
    if (after) changes.push({ id: event.id, before: { ...event.from }, after: { ...after } })
  }
  if (changes.length) changeGeometry(changes, changes.length > 1 ? '移动所选节点' : '移动节点')
})

onMoveEnd((ev) => {
  const t = (ev as any)?.flowTransform
  if (t) { viewport.x = t.x; viewport.y = t.y; viewport.zoom = t.zoom }
  if (isMobileReadonly.value) return
  viewportDirty = true
  scheduleSave()
})

const nodeMenu = reactive<{ open: boolean; x: number; y: number; title: string; items: ContextMenuItem[] }>({
  open: false,
  x: 0,
  y: 0,
  title: '',
  items: [],
})

async function downloadCanvasResource(resourceId: number, filename?: string) {
  try {
    const r = await fetch(resourceApi.fileUrl(resourceId), {
      headers: { Authorization: `Bearer ${getAccessToken() || ''}` },
    })
    if (!r.ok) return
    const blob = await r.blob()
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = filename || `resource-${resourceId}`
    document.body.appendChild(link)
    link.click()
    link.remove()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
  } catch {
    toast.error('下载失败')
  }
}

function disconnectNodeEdges(nodeId: string) {
  const ids = flowEdges.value
    .filter((e) => e.source === nodeId || e.target === nodeId)
    .map((e) => e.id)
  if (ids.length) replaceEdges(ids, [], '断开节点连线')
}

/** 右键节点 → 节点快捷上下文菜单（支持单选与多选批量操作）。 */
function onNodeContextMenu(ev: NodeMouseEvent) {
  if (guardMobile()) return
  ev.event.preventDefault()
  paneMenu.open = false
  labelPop.open = false

  const mouseEv = ev.event as MouseEvent
  const curSelected = getSelectedNodes.value.map((n) => n.id)
  const isBatch = curSelected.length > 1 && curSelected.includes(ev.node.id)
  if (!isBatch) {
    removeSelectedElements()
    const gn = findNode(ev.node.id)
    if (gn) addSelectedNodes([gn])
  }

  const targetIds = isBatch ? curSelected : [ev.node.id]
  const targets = targetIds
    .map((id) => flowNodes.value.find((n) => n.id === id))
    .filter((n): n is FlowNode<CanvasNodeData> => Boolean(n))
  if (!targets.length) return

  const items: ContextMenuItem[] = []

  if (targets.length > 1) {
    const genIds = targets.filter((n) => n.data?.canvas?.kind === 'generator').map((n) => n.id)
    const editorNodes = targets.filter((n) => {
      const c = n.data?.canvas
      const p = (c?.payload || {}) as Record<string, any>
      return c?.kind === 'content' && Number(p.resource_id) > 0 && ['video', 'image', 'audio'].includes(String(p.media_type || 'image'))
    })
    const mediaNodes = targets.filter((n) => {
      const c = n.data?.canvas
      const p = (c?.payload || {}) as Record<string, any>
      return c?.kind === 'content' && Number(p.resource_id) > 0 && (p.media_type === 'image' || p.media_type === 'video' || !p.media_type)
    })
    const videoNodes = targets.filter((n) => {
      const c = n.data?.canvas
      const p = (c?.payload || {}) as Record<string, any>
      return c?.kind === 'content' && Number(p.resource_id) > 0 && p.media_type === 'video'
    })

    if (genIds.length) {
      items.push({ key: 'b-run', icon: '▶', label: `运行生成节点 (${genIds.length})`, accent: true, disabled: runRunning.value, action: () => void runFromCanvas(genIds) })
    }
    if (editorNodes.length) {
      items.push({
        key: 'b-editor',
        icon: '✂',
        label: `加入剪辑台 (${editorNodes.length})`,
        accent: true,
        action: () => {
          void addNodesToEditor(editorNodes)
          timelineStore.editorDockOpen.value = true
        },
      })
    }
    if (mediaNodes.length) {
      items.push({ key: 'b-ai', icon: '✦', label: `加到小映 (${mediaNodes.length})`, action: () => attachSelectionToAssistant() })
    }
    if (videoNodes.length === 2) {
      items.push({ key: 'b-cmp', icon: '⇄', label: '同步对比视频', action: () => compareVideos() })
    }
    if (videoNodes.length >= 2) {
      items.push({ key: 'b-merge', icon: '🎞', label: `快速合并视频 (${videoNodes.length})`, disabled: mergingVideos.value, action: () => void mergeSelectedVideos() })
    }
    if (items.length) items.push({ key: 'b-div1', divider: true })

    items.push(
      { key: 'b-label', icon: '🏷', label: '批量设置标签…', action: () => openLabels(mouseEv, targetIds) },
      { key: 'b-align-x', icon: '⊞', label: '水平分布整理', action: () => alignSelection('spaceX') },
      { key: 'b-align-l', icon: '⊟', label: '左对齐', action: () => alignSelection('left') },
      { key: 'b-dup', icon: '⧉', label: '创建副本', shortcut: 'Ctrl+D', action: () => duplicateSelection() },
      { key: 'b-copy', icon: '📋', label: '复制节点', shortcut: 'Ctrl+C', action: () => copySelection() },
      { key: 'b-div2', divider: true },
      { key: 'b-del', icon: '🗑', label: `删除所选节点 (${targets.length})`, shortcut: 'Del', danger: true, action: () => deleteSelection() },
    )

    nodeMenu.title = `已选 ${targets.length} 个节点`
    nodeMenu.items = items
    nodeMenu.x = mouseEv.clientX
    nodeMenu.y = mouseEv.clientY
    nodeMenu.open = true
    return
  }

  const node = targets[0]
  const c = node.data?.canvas
  const kind = c?.kind || 'content'
  const p = (c?.payload || {}) as Record<string, any>
  const hasEdges = flowEdges.value.some((e) => e.source === node.id || e.target === node.id)

  if (kind === 'generator') {
    const provider = String(p.execution_provider || 'comfyui')
    items.push({
      key: 'g-run',
      icon: '▶',
      label: '运行生成节点',
      accent: true,
      disabled: runRunning.value,
      action: () => void runFromCanvas([node.id]),
    })
    if (provider === 'comfyui') {
      items.push({
        key: 'g-wf',
        icon: '⚙',
        label: p.workflow_version_id ? '切换工作流…' : '选择工作流…',
        action: () => canvasApi.openWorkflowPicker(node.id),
      })
    }
    items.push({ key: 'g-conn', icon: '🔗', label: '连线输出到…', action: () => canvasApi.startTapConnect(node.id) })
  } else if (kind === 'content') {
    const rid = Number(p.resource_id) || 0
    const mType = String(p.media_type || 'image')
    if (rid > 0 && ['video', 'image', 'audio'].includes(mType)) {
      items.push({
        key: 'c-editor',
        icon: '✂',
        label: '加入剪辑台',
        accent: true,
        action: () => {
          void addNodesToEditor([node])
          timelineStore.editorDockOpen.value = true
        },
      })
    }
    if (rid > 0 && (mType === 'image' || mType === 'video')) {
      items.push({ key: 'c-ai', icon: '✦', label: '加到小映', action: () => attachSingleNodeToAssistant(node) })
    }
    if (rid > 0 && mType === 'video') {
      items.push(
        { key: 'c-first', icon: '🎞', label: '截取首帧', action: () => void extractEdgeFrameFromCanvas(node.id, 'first') },
        { key: 'c-tail', icon: '🎞', label: '截取尾帧', action: () => void extractEdgeFrameFromCanvas(node.id, 'tail') },
      )
    }
    if (rid > 0 && mType === 'image') {
      items.push({
        key: 'c-global',
        icon: '🏛',
        label: '存入角色/场景库',
        action: () => canvasApi.openCaptureGlobalAsset(rid, String(p.prompt || p.title || '')),
      })
    }
    items.push({ key: 'c-repick', icon: '🗀', label: '从素材库重选…', action: () => canvasApi.openAssetPicker(node.id) })
    if (rid > 0) {
      items.push({ key: 'c-dl', icon: '⬇', label: '下载原文件', action: () => void downloadCanvasResource(rid, String(p.filename || p.title || '')) })
    }
    items.push({ key: 'c-conn', icon: '🔗', label: '连线输出到…', action: () => canvasApi.startTapConnect(node.id) })
  } else {
    items.push({ key: 'n-conn', icon: '🔗', label: '连线输出到…', action: () => canvasApi.startTapConnect(node.id) })
  }

  items.push(
    { key: 'div-common', divider: true },
    { key: 'n-label', icon: '🏷', label: '设置标签…', action: () => openLabels(mouseEv, [node.id]) },
    { key: 'n-dup', icon: '⧉', label: '创建副本', shortcut: 'Ctrl+D', action: () => duplicateSelection() },
    { key: 'n-copy', icon: '📋', label: '复制节点', shortcut: 'Ctrl+C', action: () => copySelection() },
    ...(hasEdges ? [{ key: 'n-unwire', icon: '⛓', label: '断开全部连线', action: () => disconnectNodeEdges(node.id) }] : []),
    { key: 'div-del', divider: true },
    { key: 'n-del', icon: '🗑', label: '删除节点', shortcut: 'Del', danger: true, action: () => removeCanvasNodes([node.id]) },
  )

  const label = kind === 'generator'
    ? String(p.workflow_name || (p.execution_provider === 'tela' ? `Tela · ${p.tela?.mode || '生成'}` : '生成节点'))
    : kind === 'note'
      ? '便签节点'
      : String(p.title || p.filename || '内容节点')

  nodeMenu.title = label
  nodeMenu.items = items
  nodeMenu.x = mouseEv.clientX
  nodeMenu.y = mouseEv.clientY
  nodeMenu.open = true
}

/* ── 空画布入口：上传图片 / 素材库 / 生成节点 / 便签 ────── */

type Point = { x: number; y: number }
const assetPicker = ref<{ mode: 'insert'; at?: Point } | { mode: 'replace'; nodeId: string } | null>(null)
const uploadInput = ref<HTMLInputElement | null>(null)

// 上传入口已并入「素材库」选择器（AssetPicker 内置上传），画布 dock 不再单独暴露文件按钮；
// triggerUpload/onUploadPick 保留备用（不引用不报错：tsconfig 未开 noUnusedLocals）。
let spawnStep = 0

const { dimensions: flowDimensions, viewport: liveView, screenToFlowCoordinate } = useVueFlow(FLOW_ID)
function visibleCanvasRect() {
  const { x, y, zoom } = liveView.value
  return {
    x: -x / zoom, y: -y / zoom,
    width: flowDimensions.value.width / zoom, height: flowDimensions.value.height / zoom,
  }
}

/** 视口中心（m04506-④）：新建节点落当前可见画布中心（随缩放/漫游跟随）。 */
function viewportCenter() {
  const rect = visibleCanvasRect()
  const cx = rect.x + rect.width / 2
  const cy = rect.y + rect.height / 2
  // 步进偏移避免连开重叠
  const off = (spawnStep % 5) * 24
  spawnStep += 1
  return { x: Math.round(cx - 100 + off), y: Math.round(cy - 90 + off) }
}

function newCanvasClientId(): string {
  return Array.from(crypto.getRandomValues(new Uint32Array(4)), n => n.toString(16).padStart(8, '0')).join('')
}

function newNode(kind: CanvasKind, payload: Record<string, any>, position: Position): FlowNode<CanvasNodeData> {
  return {
    id: String(nextLocalId--),
    type: kind,
    position,
    data: { canvas: { kind, payload: { ...payload, canvas_client_id: newCanvasClientId() }, label_ids: [] } },
  }
}

function createNode(kind: CanvasKind, payload: Record<string, any>, at = viewportCenter()) {
  return addCanvasNodes([newNode(kind, payload, at)], [], '新增节点')
}

function triggerUpload() { if (guardMobile()) return; uploadInput.value?.click() }

async function onUploadPick(ev: Event) {
  const input = ev.target as HTMLInputElement
  const files = Array.from(input.files || [])
  input.value = ''
  if (!files.length) return
  for (const f of files) {
    try {
      const guessed = f.type.startsWith('video/') ? 'video' : f.type.startsWith('audio/') ? 'audio' : 'image'
      const res = await resourceApi.upload(f, guessed, 'input')
      await createNode('content', { resource_id: res.id, source: 'uploads', media_type: guessed })
    } catch (e: any) {
      loadError.value = e?.response?.data?.message || e?.message || '上传失败'
    }
  }
}

function onLibraryPick(items: ResourceItem[]) {
  const picker = assetPicker.value
  assetPicker.value = null
  if (!picker || loading.value || !board.value) return
  if (picker.mode === 'replace') {
    const it = items[0]
    if (it) canvasApi.updatePayload(picker.nodeId, { resource_id: it.id, media_type: it.media_type, source: 'library' })
    return
  }
  const positions = placeCanvasAssets(items.length, visibleCanvasRect(), flowNodes.value.map(n => n.position), picker.at)
  const nodes = items.map((it, i) => newNode('content',
    { resource_id: it.id, source: 'library', media_type: it.media_type }, positions[i]))
  addCanvasNodes(nodes, [], '添加素材')
}

async function resolveNextImagePortForGenerator(genNode: FlowNode<CanvasNodeData>): Promise<string> {
  const payload = genNode.data?.canvas?.payload || {}
  const wfId = Number(payload.workflow_id || 0)
  const verId = Number(payload.workflow_version_id || 0)
  if (!wfId || !verId) return 'in'
  try {
    const detail = await getWorkflowVersionCached(wfId, verId)
    const schema = (detail?.param_schema || []) as Record<string, any>[]
    const existingWires: InputWire[] = []
    for (const e of flowEdges.value) {
      if (e.target !== genNode.id) continue
      const src = findNode(e.source)?.data?.canvas
      if (src?.kind !== 'content') continue
      existingWires.push({
        id: e.id,
        source: e.source,
        sourceHandle: e.sourceHandle,
        port: e.targetHandle || 'in',
        resourceId: Number(src.payload?.resource_id || 0),
        mediaType: src.payload?.media_type || 'image',
      })
    }
    const { slots } = resolveMediaSlots(schema, verId, existingWires, payload.params || {})
    const imageSlots = slots.filter((s) => s.spec.type === 'image')
    if (!imageSlots.length) return 'in'
    const freeSlot = imageSlots.find((s) => !s.values.length) || imageSlots.find((s) => s.spec.multiple) || imageSlots[0]
    return freeSlot.port
  } catch {
    return 'in'
  }
}

async function placeGlobalAssetOnCanvas(
  asset: GlobalAssetItem,
  variant: GlobalAssetVariant | null,
  explicitAt?: Point,
) {
  if (loading.value || guardMobile() || !board.value) return
  const eff = globalAssetStore.effectiveResourceAndPrompt(asset, variant)
  if (!eff.resourceId) {
    globalAssetStore.openEditModal(asset.id)
    return
  }

  const targetGen =
    selectedGenerators.value.length === 1
      ? (selectedGenerators.value[0] as unknown as FlowNode<CanvasNodeData>)
      : null

  const at =
    explicitAt ??
    (targetGen
      ? { x: Math.round(targetGen.position.x - 270), y: Math.round(targetGen.position.y) }
      : viewportCenter())

  const node = newNode(
    'content',
    {
      resource_id: eff.resourceId,
      source: 'library',
      media_type: 'image',
      title: eff.variantName ? `${asset.name} · ${eff.variantName}` : asset.name,
      global_asset_id: asset.id,
      global_asset_variant_id: eff.variantId,
      global_asset_name: asset.name,
      global_asset_variant_name: eff.variantName,
      global_asset_kind: asset.kind,
      global_asset_version: eff.version,
    },
    at,
  )

  const connections: Connection[] = []
  if (targetGen) {
    const port = await resolveNextImagePortForGenerator(targetGen)
    connections.push({
      source: node.id,
      sourceHandle: 'out',
      target: targetGen.id,
      targetHandle: port,
    })
  }

  const ok = addCanvasNodes(
    [node],
    connections,
    `投放${assetKindLabel(asset.kind)}「${asset.name}」`,
  )
  if (ok) {
    toast.success(
      targetGen
        ? `已将「${asset.name}」放到画布并连入生成节点`
        : `已将「${asset.name}」放到画布`,
    )
  }
}

async function attachGlobalAssetNodeToGenerator(
  generatorNodeId: string,
  assetId: number,
  variantId: number | null = null,
) {
  return attachMultipleGlobalAssetsToGenerator(generatorNodeId, [{ assetId, variantId }])
}

async function attachMultipleGlobalAssetsToGenerator(
  generatorNodeId: string,
  items: MentionAttachItem[],
  opts?: { wire?: boolean },
): Promise<AttachGlobalAssetResult[]> {
  if (!items.length) return []
  const genNode = findNode(generatorNodeId) as unknown as FlowNode<CanvasNodeData> | undefined
  if (!genNode || loading.value || guardMobile() || !board.value) {
    return items.map((it) =>
      it.source === 'canvas_media'
        ? { source: 'canvas_media', nodeId: it.nodeId, resourceId: null, imageIndex: null, slotKind: 'image' }
        : {
            source: 'global_asset',
            assetId: it.assetId,
            variantId: it.variantId ?? null,
            resourceId: null,
            imageIndex: null,
            slotKind: 'image',
          },
    )
  }

  const wireEnabled = opts?.wire !== false
  const payload = genNode.data?.canvas?.payload || {}
  const wfId = Number(payload.workflow_id || 0)
  const verId = Number(payload.workflow_version_id || 0)
  let schema: Record<string, any>[] = []
  if (wfId && verId) {
    try {
      const detail = await getWorkflowVersionCached(wfId, verId)
      schema = (detail?.param_schema || []) as Record<string, any>[]
    } catch {
      schema = []
    }
  }

  const existingWires: InputWire[] = []
  for (const e of flowEdges.value) {
    if (e.target !== generatorNodeId) continue
    const src = findNode(e.source)?.data?.canvas
    if (src?.kind !== 'content') continue
    existingWires.push({
      id: e.id,
      source: e.source,
      sourceHandle: e.sourceHandle,
      port: e.targetHandle || 'in',
      resourceId: Number(src.payload?.resource_id || 0),
      mediaType: src.payload?.media_type || 'image',
    })
  }
  existingWires.sort((a, b) => (Number(a.id) || Infinity) - (Number(b.id) || Infinity))

  type ResolvedPick = {
    idx: number
    source: 'global_asset' | 'canvas_media'
    assetId?: number
    variantId?: number | null
    nodeId?: string
    resourceId: number | null
    mediaType: 'image' | 'video'
    displayName: string
    asset?: GlobalAssetItem
    eff?: ReturnType<typeof globalAssetStore.effectiveResourceAndPrompt>
    existingContent?: FlowNode<CanvasNodeData>
    alreadyConnected?: boolean
    planKey?: string
  }

  const picks: ResolvedPick[] = []
  const newEntriesToPlan: Array<{ key: string; mediaType: 'image' | 'video' }> = []
  const seenPlanKeyByIdentity = new Map<string, string>()
  let skippedNoImg = 0

  items.forEach((item, idx) => {
    if (item.source === 'canvas_media') {
      const canvasNode = findNode(item.nodeId) as unknown as FlowNode<CanvasNodeData> | undefined
      const p = canvasNode?.data?.canvas?.payload || {}
      const rid = canvasNode?.data?.canvas?.kind === 'content' ? Number(p.resource_id || 0) : 0
      if (!canvasNode || !rid) {
        picks.push({
          idx,
          source: 'canvas_media',
          nodeId: item.nodeId,
          resourceId: null,
          mediaType: 'image',
          displayName: `节点 #${item.nodeId}`,
        })
        return
      }
      const mType: 'image' | 'video' = p.media_type === 'video' ? 'video' : 'image'
      const displayName = String(
        p.global_asset_name ||
          (p.title && p.title !== '生成产物' ? p.title : '') ||
          p.filename ||
          `#${canvasNode.id}`,
      )
      const alreadyConnected = flowEdges.value.some(
        (e) => e.source === canvasNode.id && e.target === generatorNodeId,
      )
      if (alreadyConnected) {
        picks.push({
          idx,
          source: 'canvas_media',
          nodeId: canvasNode.id,
          resourceId: rid,
          mediaType: mType,
          displayName,
          existingContent: canvasNode,
          alreadyConnected: true,
        })
        return
      }
      const identity = `node:${canvasNode.id}`
      let planKey = seenPlanKeyByIdentity.get(identity)
      if (!planKey) {
        planKey = `pick:${idx}`
        seenPlanKeyByIdentity.set(identity, planKey)
        newEntriesToPlan.push({ key: planKey, mediaType: mType })
      }
      picks.push({
        idx,
        source: 'canvas_media',
        nodeId: canvasNode.id,
        resourceId: rid,
        mediaType: mType,
        displayName,
        existingContent: canvasNode,
        alreadyConnected: false,
        planKey,
      })
      return
    }

    const asset = globalAssetStore.items.value.find((i) => i.id === item.assetId)
    if (!asset) {
      picks.push({
        idx,
        source: 'global_asset',
        assetId: item.assetId,
        variantId: item.variantId ?? null,
        resourceId: null,
        mediaType: 'image',
        displayName: '',
      })
      return
    }
    const variant = item.variantId
      ? (asset.variants || []).find((v) => v.id === item.variantId) || null
      : null
    const eff = globalAssetStore.effectiveResourceAndPrompt(asset, variant)
    const displayName = eff.variantName ? `${asset.name}·${eff.variantName}` : asset.name
    if (!eff.resourceId) {
      skippedNoImg += 1
      picks.push({
        idx,
        source: 'global_asset',
        assetId: asset.id,
        variantId: eff.variantId,
        resourceId: null,
        mediaType: 'image',
        displayName,
        asset,
        eff,
      })
      return
    }

    const identity = `asset:${asset.id}:${eff.variantId ?? 0}:${eff.resourceId}`
    const existingContent = (flowNodes.value as FlowNode<CanvasNodeData>[]).find((n) => {
      const p = n.data?.canvas?.payload || {}
      return (
        n.data?.canvas?.kind === 'content' &&
        Number(p.global_asset_id || 0) === asset.id &&
        (p.global_asset_variant_id ?? null) === (eff.variantId ?? null) &&
        Number(p.resource_id || 0) === eff.resourceId
      )
    })
    const alreadyConnected = existingContent
      ? flowEdges.value.some((e) => e.source === existingContent.id && e.target === generatorNodeId)
      : false

    if (alreadyConnected && existingContent) {
      picks.push({
        idx,
        source: 'global_asset',
        assetId: asset.id,
        variantId: eff.variantId,
        resourceId: eff.resourceId,
        mediaType: 'image',
        displayName,
        asset,
        eff,
        existingContent,
        alreadyConnected: true,
      })
      return
    }

    let planKey = seenPlanKeyByIdentity.get(identity)
    if (!planKey) {
      planKey = `pick:${idx}`
      seenPlanKeyByIdentity.set(identity, planKey)
      newEntriesToPlan.push({ key: planKey, mediaType: 'image' })
    }
    picks.push({
      idx,
      source: 'global_asset',
      assetId: asset.id,
      variantId: eff.variantId,
      resourceId: eff.resourceId,
      mediaType: 'image',
      displayName,
      asset,
      eff,
      existingContent,
      alreadyConnected: false,
      planKey,
    })
  })

  const { existingBySourceId, plannedByKey } = planGeneratorMediaSlots(
    schema,
    verId,
    existingWires,
    payload.params || {},
    newEntriesToPlan,
  )

  if (wireEnabled) {
    if (!newEntriesToPlan.length && !picks.some((p) => p.alreadyConnected) && skippedNoImg > 0) {
      toast.info('所选条目暂未设置主参考图，已仅插入设定词')
    } else {
      const createdNodes: FlowNode<CanvasNodeData>[] = []
      const newConnections: Connection[] = []
      const names: string[] = []
      const handledKeys = new Set<string>()
      const existingInputsCount = existingWires.length

      for (const pick of picks) {
        if (!pick.planKey || handledKeys.has(pick.planKey) || !pick.resourceId) continue
        handledKeys.add(pick.planKey)
        const targetPort = plannedByKey.get(pick.planKey)?.port || 'in'

        if (pick.existingContent) {
          newConnections.push({
            source: pick.existingContent.id,
            sourceHandle: 'out',
            target: generatorNodeId,
            targetHandle: targetPort,
          })
          names.push(pick.displayName)
          continue
        }

        if (!pick.asset || !pick.eff) continue
        const slotOffset = existingInputsCount + createdNodes.length
        const created = newNode(
          'content',
          {
            resource_id: pick.resourceId,
            source: 'library',
            media_type: 'image',
            title: pick.eff.variantName ? `${pick.asset.name} · ${pick.eff.variantName}` : pick.asset.name,
            global_asset_id: pick.asset.id,
            global_asset_variant_id: pick.eff.variantId,
            global_asset_name: pick.asset.name,
            global_asset_variant_name: pick.eff.variantName,
            global_asset_kind: pick.asset.kind,
            global_asset_version: pick.eff.version,
          },
          {
            x: Math.round(genNode.position.x - 270),
            y: Math.round(genNode.position.y + slotOffset * 120),
          },
        )
        createdNodes.push(created)
        newConnections.push({
          source: created.id,
          sourceHandle: 'out',
          target: generatorNodeId,
          targetHandle: targetPort,
        })
        names.push(pick.displayName)
      }

      if (createdNodes.length) {
        addCanvasNodes(createdNodes, newConnections, `@引用并接入 ${names.join('、')}`)
        toast.success(`已添加并连入 ${names.join('、')}`)
      } else if (newConnections.length) {
        replaceEdges([], newConnections, `连入 ${names.join('、')}`)
        toast.success(`已复用画布节点并连入 ${names.join('、')}`)
      }
    }
  }

  return picks.map((pick) => {
    const slotInfo =
      pick.alreadyConnected && pick.existingContent
        ? existingBySourceId.get(pick.existingContent.id)
        : pick.planKey
          ? plannedByKey.get(pick.planKey)
          : undefined
    return {
      source: pick.source,
      assetId: pick.assetId,
      variantId: pick.variantId,
      nodeId: pick.nodeId,
      resourceId: pick.resourceId,
      imageIndex: slotInfo?.imageIndex ?? null,
      slotKind: slotInfo?.slotKind ?? 'image',
    }
  })
}

function onCanvasDrop(ev: DragEvent) {
  if (guardMobile() || !board.value) return
  const raw = ev.dataTransfer?.getData('application/x-global-asset')
  if (!raw) return
  try {
    const parsed = JSON.parse(raw) as { assetId?: number; variantId?: number | null }
    const asset = globalAssetStore.items.value.find((i) => i.id === Number(parsed.assetId))
    if (!asset) return
    const variant = parsed.variantId
      ? (asset.variants || []).find((v) => v.id === Number(parsed.variantId)) || null
      : null
    const flow = screenToFlowCoordinate({ x: ev.clientX, y: ev.clientY })
    void placeGlobalAssetOnCanvas(asset, variant, { x: Math.round(flow.x - 100), y: Math.round(flow.y - 90) })
  } catch {
    // ignore malformed drag payload
  }
}

function syncCanvasNodeGlobalAsset(nodeId: string) {
  if (isMobileReadonly.value) return
  const n = (flowNodes.value as FlowNode<CanvasNodeData>[]).find((x) => x.id === nodeId)
  if (!n) return
  const payload = n.data?.canvas?.payload || {}
  const sync = globalAssetStore.getNodeSyncStatus(payload)
  if (!sync || sync.isDeleted || !sync.latestResourceId) {
    toast.warn('当前全局资产暂无可同步的新主图')
    return
  }
  const beforeSnap = {
    resource_id: payload.resource_id,
    title: payload.title,
    global_asset_name: payload.global_asset_name,
    global_asset_variant_name: payload.global_asset_variant_name,
    global_asset_version: payload.global_asset_version,
  }
  const newTitle = sync.variantName ? `${sync.name} · ${sync.variantName}` : sync.name
  const afterPatch = {
    resource_id: sync.latestResourceId,
    title: newTitle,
    global_asset_name: sync.name,
    global_asset_variant_name: sync.variantName,
    global_asset_version: sync.latestVersion,
  }
  canvasApi.updatePayload(nodeId, afterPatch)
  recordPayload(nodeId, beforeSnap, afterPatch, `同步「${sync.name}」新版主图`)
  toast.success(`已同步「${sync.name}」新版主图 (v${sync.latestVersion})`)
}

/* ── 空白区右键菜单（m04506-⑤）：素材库 / 新建生成节点 / 便签，按鼠标位置落节点 ── */

const paneMenu = reactive({ open: false, x: 0, y: 0, flow: { x: 0, y: 0 } })

function onPaneContextMenu(ev: MouseEvent) {
  if (guardMobile()) return
  ev.preventDefault()
  nodeMenu.open = false
  const flow = screenToFlowCoordinate({ x: ev.clientX, y: ev.clientY })
  paneMenu.x = Math.min(ev.clientX, window.innerWidth - 190)
  paneMenu.y = Math.max(4, Math.min(ev.clientY, window.innerHeight - 210))
  paneMenu.flow = { x: Math.round(flow.x), y: Math.round(flow.y) }
  paneMenu.open = true
}

function closePaneMenu() {
  paneMenu.open = false
}

function paneMenuPick(kind: 'library' | 'generator' | 'note' | 'paste' | 'select-all') {
  const at = { ...paneMenu.flow }
  closePaneMenu()
  if (kind === 'paste') {
    pasteSelection(at)
  } else if (kind === 'select-all') {
    selectAllCanvasNodes()
  } else if (kind === 'library') {
    assetPicker.value = { mode: 'insert', at }
  } else if (kind === 'generator') {
    void createNode('generator', {}, at)
  } else {
    void createNode('note', { text: '' }, at)
  }
}

const runRunning = ref(false)

/** 首帧/尾帧图：后端截帧 → 新图片资源 + 新 content 节点，乐观插入（id 由后端回填）。 */
const frameExtracting = ref<{ nodeId: string; kind: 'first' | 'tail' } | null>(null)

async function extractEdgeFrameFromCanvas(nodeId: string, kind: 'first' | 'tail') {
  if (guardMobile() || !board.value || frameExtracting.value) return
  const label = kind === 'first' ? '首帧' : '尾帧'
  const n = (flowNodes.value as any[]).find((x) => x.id === nodeId)
  if (!n?.data || n.data.canvas.kind !== 'content') return
  const payload = n.data.canvas.payload || {}
  if (String(payload.media_type || '') !== 'video' || !payload.resource_id) {
    toast.warn(`只有视频内容节点可以截取${label}`)
    return
  }
  const generation = loadGeneration
  const boardId = board.value.id
  frameExtracting.value = { nodeId, kind }
  try {
    if (!await finishEditing() || generation !== loadGeneration) return
    const persistedId = persistedNodeId(nodeId)
    if (persistedId <= 0) return
    const res = kind === 'first'
      ? await freeCanvasApi.extractFirstFrame(boardId, persistedId)
      : await freeCanvasApi.extractTailFrame(boardId, persistedId)
    if (generation !== loadGeneration) return
    if (!flowNodes.value.some((x) => persistedNodeId(x.id) === res.node.id)) {
      flowNodes.value = [...(flowNodes.value as FlowNode<CanvasNodeData>[]), nodeToFlow(res.node)]
    }
    if (res.created && board.value && res.base_version != null && res.lock_version != null) {
      const nodes = board.value.nodes.filter(n => n.id !== res.node.id)
      acceptBoardRevision(res.base_version, { ...board.value, lock_version: res.lock_version, nodes: [...nodes, res.node] })
    }
    toast.success(res.created ? `${label}已截取并添加到画布` : `已定位到该视频的${label}节点`)
    return res.node
  } catch (e: any) {
    if (generation === loadGeneration) {
      const msg = e?.response?.data?.detail || e?.response?.data?.message || e?.message || `${label}截取失败`
      loadError.value = msg
      toast.error(msg)
    }
  } finally {
    if (frameExtracting.value?.nodeId === nodeId && frameExtracting.value?.kind === kind) frameExtracting.value = null
  }
}

const selectedGenerators = computed(() => getSelectedNodes.value.filter(n => n.type === 'generator'))

function layoutReason(action: LayoutAction) {
  return planNodeLayout(getSelectedNodes.value, action).reason
}

function alignSelection(action: LayoutAction) {
  if (guardMobile()) return
  const { positions } = planNodeLayout(getSelectedNodes.value, action)
  if (positions.length) moveCanvasNodes(positions, layoutActions[action].label)
}

async function runFromCanvas(nodeIdStrings: string[]) {
  if (isMobileReadonly.value) return
  if (!board.value || !nodeIdStrings.length) return
  if (runRunning.value) {
    toast.info('正在提交任务，请稍候…')
    return
  }
  const runBoardId = board.value.id
  const generation = loadGeneration
  runRunning.value = true
  try {
    // Sync current global AI Prompt Assist toggle & video style onto the nodes being run before persisting.
    for (const nid of nodeIdStrings) {
      const targetNode = flowNodes.value.find((x) => x.id === nid)
      if (!targetNode?.data?.canvas || targetNode.data.canvas.kind !== 'generator') continue
      const np = (targetNode.data.canvas.payload || {}) as Record<string, any>
      const ep = String(np.execution_provider || 'comfyui')
      const mode = inferPromptAssistMode({
        executionProvider: ep,
        mode: ep === 'tela' ? np.tela?.mode || 'i2v' : np.generation_type_code,
      })
      const telaIsImage = ep === 'tela' && ['t2i', 'ref_image', 'image_inpaint'].includes(String(np.tela?.mode || 'i2v'))
      const nextAssist = buildPromptAssistPayload(sharedPromptAssistPrefs, {
        mode,
        seconds: ep === 'tela' ? Number(np.tela?.seconds ?? 15) : Number(np.params?.duration ?? 5),
        aspect: ep === 'tela' ? String(np.tela?.aspect || (telaIsImage ? '16:9' : '9:16')) : undefined,
      }) || null
      if (JSON.stringify(np.prompt_assist || null) !== JSON.stringify(nextAssist)) {
        targetNode.data.canvas.payload = { ...np, prompt_assist: nextAssist }
        queueNodeForSave(targetNode)
      }
    }
    const synced = await finishEditing()
    if (generation !== loadGeneration) return
    if (!synced) {
      if (saveState.value === 'conflict') {
        showDrafts.value = true
        toast.warn('画布与服务器存在未解决冲突，请先处理冲突后再 Run')
      } else {
        const msg = loadError.value || '画布修改尚未保存同步到服务器，请重试或点击「重载画布」'
        loadError.value = msg
        toast.error(msg)
      }
      return
    }
    const ids = nodeIdStrings.map(persistedNodeId).filter(id => id > 0)
    if (!ids.length) {
      toast.error('该节点尚未持久化到服务器，请稍候或重载画布后重试')
      return
    }
    const res = await freeCanvasApi.run(runBoardId, ids, lockVersion.value)
    if (generation !== loadGeneration || !board.value) return
    const confirmed = new Map<number, Record<string, any>>()
    const warnings: string[] = []
    for (const result of res.results || []) {
      const node = flowNodes.value.find(n => persistedNodeId(n.id) === result.node_id)
      if (!node?.data) continue
      const run = result.run || { status: 'DRAFT', error: result.error || '未入队' }
      // A very fast task can deliver its terminal receipt before the POST returns.
      const current = node.data.canvas.payload.run
      if (current?.task_id === run.task_id && current?.status === 'SUCCESS' && run.status !== 'SUCCESS') continue
      node.data.canvas.payload.run = run
      if (result.run) confirmed.set(result.node_id, run)
      if (!result.ok || run.status === 'DRAFT' || run.error) {
        warnings.push(String(run.error || result.error || '未入队'))
      }
    }
    const base = board.value
    acceptBoardRevision(res.base_version, {
      ...base, lock_version: res.lock_version,
      nodes: base.nodes.map(n => confirmed.has(n.id) ? { ...n, payload: { ...n.payload, run: confirmed.get(n.id) } } : n),
    })
    if (warnings.length) {
      toast.warn(warnings[0])
    } else if (res.submitted > 0) {
      toast.success(res.submitted > 1 ? `已提交 ${res.submitted} 个生成任务` : '已提交生成任务')
    }
  } catch (e: any) {
    if (generation === loadGeneration && e?.response?.status === 409) {
      await reloadBoard()
      if (board.value?.id === runBoardId && saveState.value === 'saved') {
        const msg = '画布已同步，请确认输入后再次点击 Run。'
        loadError.value = msg
        toast.warn(msg)
      }
    } else if (generation === loadGeneration) {
      const msg = e?.response?.data?.detail || e?.response?.data?.message || e?.message || 'Run 提交失败'
      loadError.value = msg
      toast.error(msg)
    }
  } finally {
    runRunning.value = false
    if (generation === loadGeneration) removeSelectedElements()
  }
}

async function runSelection() {
  if (guardMobile()) return
  const ids = selectedGenerators.value.map((n) => n.id)
  await runFromCanvas(ids)
}

/* ── 标签弹层 ───────────────────────────────────────────── */

const labelPop = reactive({ open: false, x: 0, y: 0 })
const labelTargetIds = ref<string[]>([])
const labelTargets = computed(() => {
  const targets = new Set(labelTargetIds.value)
  return flowNodes.value.filter(n => targets.has(n.id))
})
const labelCounts = computed(() => {
  const counts = new Map<number, number>()
  for (const n of labelTargets.value) {
    for (const id of n.data?.canvas.label_ids ?? []) counts.set(id, (counts.get(id) || 0) + 1)
  }
  return counts
})

function openLabels(ev: MouseEvent, ids = getSelectedNodes.value.map(n => n.id)) {
  if (guardMobile() || !ids.length) return
  labelTargetIds.value = ids
  const anchor = (ev.currentTarget as HTMLElement | null)?.getBoundingClientRect?.()
  labelPop.x = Math.min(window.innerWidth - 272, ev.clientX || anchor?.left || 8)
  labelPop.y = Math.min(window.innerHeight - 388, ev.clientY || anchor?.top || 8)
  labelPop.open = true
}

function setLabelForNodes(ids: string[], labelId: number, add: boolean) {
  const targets = new Set(ids)
  let changed = false
  for (const n of flowNodes.value) {
    if (!targets.has(n.id) || !n.data) continue
    const canvas = n.data.canvas
    if (canvas.label_ids.includes(labelId) === add) continue
    canvas.label_ids = add ? [...canvas.label_ids, labelId] : canvas.label_ids.filter(id => id !== labelId)
    queueNodeForSave(n)
    changed = true
  }
  if (changed) scheduleSave()
}

function onLabelToggle(labelId: number) {
  setLabelForNodes(labelTargetIds.value, labelId, labelCounts.value.get(labelId) !== labelTargets.value.length)
}

async function onLabelCreate(name: string) {
  if (guardMobile()) return
  const generation = loadGeneration
  const ids = [...labelTargetIds.value]
  try {
    const lb = await freeCanvasApi.createLabel(projectId.value, { name })
    if (generation !== loadGeneration) return
    labels.value = [...labels.value, lb]
    setLabelForNodes(ids, lb.id, true)
  } catch (e: any) {
    if (generation === loadGeneration) loadError.value = e?.response?.data?.message || e?.message || '标签创建失败'
  }
}

async function onLabelDelete(labelId: number) {
  if (guardMobile()) return
  const generation = loadGeneration
  try {
    await freeCanvasApi.deleteLabel(projectId.value, labelId)
    if (generation !== loadGeneration) return
    labels.value = labels.value.filter((l) => l.id !== labelId)
    if (labelFilterId.value === labelId) clearLabelFilter()
    setLabelForNodes(flowNodes.value.map(n => n.id), labelId, false)
  } catch (e: any) {
    if (generation === loadGeneration) loadError.value = e?.response?.data?.message || e?.message || '标签删除失败'
  }
}

/* 工作流模态选完回填 */
async function onWorkflowPick(versionId: number, meta: { workflowId: number; name: string; versionNo: number }) {
  if (!pickerTarget || guardMobile()) return
  const targetId = pickerTarget
  pickerTarget = ''
  const generation = loadGeneration
  const request = Symbol()
  workflowRequests.set(targetId, request)
  const initial = findNode(targetId)?.data?.canvas.payload
  if (!initial || initial.workflow_version_id === versionId) return
  const oldVersion = Number(initial.workflow_version_id || 0)
  const oldWorkflow = Number(initial.workflow_id || 0)
  const isCurrent = () => generation === loadGeneration && workflowRequests.get(targetId) === request
  try {
    const [oldDetail, nextDetail] = await Promise.all([
      oldWorkflow && oldVersion ? workflowApi.getVersionDetail(oldWorkflow, oldVersion) : Promise.resolve({ param_schema: [] }),
      workflowApi.getVersionDetail(meta.workflowId, versionId),
    ])
    if (!isCurrent()) return
    const schema = nextDetail.param_schema || []
    const selectSettings = schema.some(spec => spec.options_from && !spec.options?.length)
      ? await settingsApi.getSelectOptions() : {}
    if (!isCurrent()) return
    const nextSchema = schema.map(spec => ({
      ...spec,
      options: spec.options?.length ? spec.options : selectSettings[spec.options_from]?.options || [],
      default: spec.default ?? selectSettings[spec.options_from]?.default_value,
    })) as ParameterConfig[]
    const inputEdges = () => flowEdges.value.filter(e => e.target === targetId)
    const resourceIds = new Set(inputEdges().map(e => Number(findNode(e.source)?.data?.canvas.payload.resource_id)).filter(id => id > 0))
    const types = new Map(await Promise.all([...resourceIds].map(async id => {
      try { return [id, String((await resourceApi.get(id)).media_type)] as const }
      catch { return [id, 'unavailable'] as const }
    })))
    if (!isCurrent()) return
    const node = findNode(targetId)
    const payload = node?.data?.canvas.payload
    if (!payload || Number(payload.workflow_version_id || 0) !== oldVersion) return
    const wires: InputWire[] = inputEdges().map(e => {
      const source = findNode(e.source)?.data?.canvas.payload
      const resourceId = Number(source?.resource_id)
      return { id: e.id, source: e.source, sourceHandle: e.sourceHandle, port: e.targetHandle || 'in',
        resourceId, mediaType: types.get(resourceId) }
    }).sort((a, b) => (Number(a.id) || Infinity) - (Number(b.id) || Infinity))
    const cache = { ...(payload.workflow_param_cache || {}) }
    if (oldVersion) cache[oldVersion] = JSON.parse(JSON.stringify(payload.params || {}))
    const migrated = switchWorkflowInputs((oldDetail.param_schema || []) as ParameterConfig[], nextSchema,
      oldVersion, versionId, payload.params || {}, payload.prompt || '', wires, cache[versionId] || {})
    const after = { workflow_version_id: versionId, workflow_name: meta.name,
      workflow_version_no: meta.versionNo || nextDetail.version || null, workflow_id: meta.workflowId,
      params: migrated.params, prompt: migrated.prompt, workflow_param_cache: cache }
    const before = Object.fromEntries(Object.keys(after).map(key => [key, payload[key] ?? null]))
    const changing = migrated.rewired.filter(w => wires.find(old => old.id === w.id)?.port !== w.port)
    const add = changing.map(w => {
      const old = wires.find(old => old.id === w.id)!
      return { source: old.source, sourceHandle: old.sourceHandle || 'out', target: targetId, targetHandle: w.port }
    })
    replaceEdges(changing.map(w => w.id), add, '切换工作流', { id: targetId, before, after })
  } catch (error: any) {
    if (isCurrent()) loadError.value = '工作流输入读取失败，请重新选择工作流。' + (error?.response?.data?.message || '')
  } finally {
    if (workflowRequests.get(targetId) === request) workflowRequests.delete(targetId)
  }
}

/* ── WS 回写：更新运行状态，按持久 ID 合并当前画布的产物 ── */

type OutputReceipt = Pick<FreeCanvasBoard, 'nodes' | 'edges' | 'lock_version'> & {
  base_version: number; board_id: number; node_id: number; task_id: number; run: Record<string, any>
}
const waitingReceipts = new Map<number, OutputReceipt>()

function applyOutputReceipt(receipt: OutputReceipt) {
  if (receipt.board_id !== routeBoardId.value) return
  if (loading.value || (runRunning.value && receipt.base_version > lockVersion.value)) {
    waitingReceipts.set(receipt.task_id, receipt)
    return
  }
  const base = board.value
  if (!base || receipt.board_id !== base.id || receipt.lock_version < lockVersion.value) return
  const generator = flowNodes.value.find(n => persistedNodeId(n.id) === receipt.node_id && n.type === 'generator')
  if (!generator?.data) return
  mergeOutputRows(receipt.nodes, receipt.edges)
  const run = receipt.run
  if (run && Number(run.task_id) >= Number(generator.data.canvas.payload.run?.task_id || 0)) {
    generator.data.canvas.payload.run = { ...run }
  }
  const nodes = new Map(base.nodes.map(n => [n.id, n]))
  const edges = new Map(base.edges.map(e => [e.id, e]))
  const source = nodes.get(receipt.node_id)
  if (source && run) nodes.set(source.id, { ...source, payload: { ...source.payload, run } })
  for (const node of receipt.nodes) nodes.set(node.id, node)
  for (const edge of receipt.edges) edges.set(edge.id, edge)
  acceptBoardRevision(receipt.base_version, {
    ...base, lock_version: receipt.lock_version, nodes: [...nodes.values()], edges: [...edges.values()],
  })
}

watch([loading, runRunning], ([busyLoading, busyRunning]) => {
  if (busyLoading || busyRunning) return
  for (const receipt of waitingReceipts.values()) applyOutputReceipt(receipt)
  waitingReceipts.clear()
})

function mergeOutputRows(nodes: FreeCanvasBoard['nodes'], edges: FreeCanvasBoard['edges']) {
  const localIds = new Map(flowNodes.value.map(n => [persistedNodeId(n.id), n.id]))
  const missing = nodes.filter(n => !localIds.has(n.id) && !isRemovingNode(n.id))
  if (missing.length) {
    flowNodes.value = [...(flowNodes.value as FlowNode<CanvasNodeData>[]), ...missing.map(nodeToFlow)]
    for (const n of missing) localIds.set(n.id, String(n.id))
  }
  const knownEdges = new Set(flowEdges.value.map(e => serverEdgeIds.get(e.id) ?? Number(e.id)))
  const added: FlowEdge[] = []
  for (const edge of edges) {
    const source = localIds.get(edge.from_node_id)
    const target = localIds.get(edge.to_node_id)
    if (source && target && !knownEdges.has(edge.id) && !isRemovingEdge(edge.id)) {
      added.push(edgeToFlow(edge, source, target))
    }
  }
  if (added.length) flowEdges.value = [...flowEdges.value, ...added]
}

async function refreshTaskOutputs() {
  const boardId = board.value?.id
  const generation = loadGeneration
  if (!boardId || loading.value) return
  // A reconnect may follow a completion that this tab never received.
  const active = new Set(flowNodes.value.filter(n => n.type === 'generator' && n.data?.canvas.payload.run?.task_id)
    .map(n => persistedNodeId(n.id)))
  if (!active.size) return
  try {
    const snapshot: FreeCanvasBoard = await freeCanvasApi.getBoard(boardId)
    if (generation !== loadGeneration || snapshot.lock_version < lockVersion.value) return
    const outputs = snapshot.nodes.filter(n => n.kind === 'content' && n.payload.source === 'run_output' && n.payload.run_task_id)
    const outputIds = new Set(outputs.map(n => n.id))
    mergeOutputRows(outputs, snapshot.edges.filter(e => active.has(e.from_node_id) && outputIds.has(e.to_node_id)))
    for (const n of snapshot.nodes) {
      if (!active.has(n.id) || !n.payload.run) continue
      const local = flowNodes.value.find(f => persistedNodeId(f.id) === n.id)
      if (local?.data) local.data.canvas.payload.run = { ...n.payload.run }
    }
  } catch { /* A later reconnect or explicit reload can recover the graph. */ }
}

onMounted(() => {
  if (import.meta.env.PROD && 'serviceWorker' in navigator) {
    void navigator.serviceWorker.register('/canvas-offline.js', { scope: '/v2/canvas' })
      .catch(() => { /* Drafts can still be restored once the application is reachable. */ })
  }
})

let offWs: (() => void) | undefined
onMounted(() => {
  offWs = onWsEvent(event => {
    if (event.type === 'connection.restored') { void refreshTaskOutputs(); return }
    if (event.type === 'canvas.timeline_render') {
      timelineStore.handleRenderWsEvent(event.payload)
      return
    }
    if (event.type === 'task.canvas_outputs') {
      if (event.payload?.task_id === event.task_id) applyOutputReceipt(event.payload)
      return
    }
    if (!event.task_id) return
    const generator = flowNodes.value.find(n => n.type === 'generator' && n.data?.canvas.payload.run?.task_id === event.task_id)
    if (!generator?.data) return
    const run = generator.data.canvas.payload.run
    if (['SUCCESS', 'FAILED', 'CANCELLED'].includes(run.status)) return
    if (event.type === 'task.progress') Object.assign(run, { status: 'RUNNING', progress: event.progress })
    else if (event.type === 'task.status' && event.payload?.status) run.status = event.payload.status
    else if (event.type === 'task.failed') {
      run.error = event.payload?.error || event.payload?.message || '任务失败'
      run.status = String(run.error).includes('取消') ? 'CANCELLED' : 'FAILED'
    }
  })
})
onBeforeUnmount(() => { offWs?.() })

/* ── 画布切换下拉 ──────────────────────────────────────── */

const boardMenuOpen = ref(false)
const boardSwitchBtn = ref<HTMLButtonElement | null>(null)
const boardMenuPos = ref({ left: 12, top: 52 })
function toggleBoardMenu() {
  if (!boardMenuOpen.value && boardSwitchBtn.value) {
    const rect = boardSwitchBtn.value.getBoundingClientRect()
    boardMenuPos.value = {
      left: Math.max(8, Math.min(Math.round(rect.left), window.innerWidth - 220)),
      top: Math.round(rect.bottom + 6),
    }
  }
  boardMenuOpen.value = !boardMenuOpen.value
}
const editingName = ref(false)
const nameDraft = ref('')
const nameError = ref('')
const nameSaving = ref(false)
const nameInput = ref<HTMLInputElement | null>(null)

async function editBoardName() {
  if (!board.value || loading.value || guardMobile()) return
  boardMenuOpen.value = false
  nameDraft.value = board.value.title
  nameError.value = ''
  editingName.value = true
  await nextTick()
  nameInput.value?.focus()
  nameInput.value?.select()
}

function cancelBoardName() {
  if (nameSaving.value) return
  editingName.value = false
  nameError.value = ''
}

async function saveBoardName() {
  if (!board.value || nameSaving.value || guardMobile()) return
  const title = nameDraft.value.trim()
  if (!title || title.length > 128) {
    nameError.value = '画布名称请输入 1–128 个字符'
    return
  }
  const id = board.value.id
  const generation = loadGeneration
  nameSaving.value = true
  nameError.value = ''
  // Share the document save queue so renaming and autosaves use consecutive revisions.
  saveFlight = flushSave().then(async () => {
    if (generation !== loadGeneration || board.value?.id !== id) return
    if (saveState.value !== 'saved') {
      nameError.value = '请先处理画布保存问题，再保存名称'
      return
    }
    if (title === board.value.title) { editingName.value = false; return }
    try {
      const baseVersion = lockVersion.value
      const saved = await freeCanvasApi.patchBoard(id, { title, lock_version: baseVersion })
      if (generation !== loadGeneration || board.value?.id !== id) return
      if (!acceptBoardRevision(baseVersion, saved)) board.value = { ...board.value, title: saved.title }
      boards.value = boards.value.map(item => item.id === id ? { ...item, title: saved.title } : item)
      editingName.value = false
    } catch (error: any) {
      if (generation !== loadGeneration) return
      if (error?.response?.status === 409) {
        needsRemoteBase = true
        nameError.value = '画布已更新，请重试保存名称'
      } else {
        nameError.value = error?.response?.data?.message || '名称保存失败，请重试'
      }
    }
  })
  try { await saveFlight } finally { nameSaving.value = false }
}


async function onBoardMenuPick(id: number) {
  boardMenuOpen.value = false
  if (board.value?.id === id) return
  await router.push({ name: 'v2-free-canvas', params: { boardId: String(id) } })
}

async function onBoardCreate() {
  if (guardMobile() || !await finishEditing()) return
  boardMenuOpen.value = false
  try {
    const created = await freeCanvasApi.createBoard(projectId.value, { title: `画布 ${boards.value.length + 1}` })
    boards.value = [created as unknown as FreeCanvasBoardSummary, ...boards.value]
    await router.push({ name: 'v2-free-canvas', params: { boardId: String(created.id) } })
  } catch (e: any) {
    loadError.value = e?.response?.data?.message || e?.message || '画布创建失败'
  }
}

const saveLabel = computed(
  () =>
    ({
      saved: '已保存',
      dirty: '未保存',
      saving: '保存中…',
      conflict: '保存冲突·本页修改已保留',
      error: '保存失败',
    })[saveState.value],
)

/* ── VC-F3a 标签筛选（画布 dim 非命中节点） ───────────── */

const labelFilterId = ref<number | null>(null)
const dimHidden = computed(() => {
  if (labelFilterId.value == null) return null
  const set = new Set<string>()
  for (const n of flowNodes.value) {
    if (!n.data?.canvas.label_ids.includes(labelFilterId.value)) set.add(n.id)
  }
  return set
})

watch([dimHidden, loading], ([hidden, busy]) => {
  if (busy) return
  for (const el of canvasRoot.value?.querySelectorAll<HTMLElement>('.vue-flow__node') ?? []) {
    el.classList.toggle('fc-dim', !!hidden?.has(el.dataset.id || ''))
  }
}, { flush: 'post' })

function toggleLabelFilter(labelId: number | null) {
  labelFilterId.value = labelFilterId.value === labelId ? null : labelId
}

function clearLabelFilter() {
  labelFilterId.value = null
}

/* ── 移动端适配（平板开放完整编辑，手机端支持触控轻编辑） ──── */
const { isMobile: isPhoneMode } = useDevice()
const isMobileReadonly = ref(false)
const mobileHint = ref('')

function guardMobile(): boolean {
  return false
}


const DEFAULT_SELECTION_KEYS: string[] = ['Shift', 'Control', 'Meta']
const nodeTypes = markRaw({
  content: markRaw(ContentNode),
  generator: markRaw(GeneratorNode),
  note: markRaw(NoteNode),
})

/* ── AI 助手上下文同步与前端画布命令桥接（Phase 4） ─────────── */
function syncCanvasContextToAssistant() {
  if (!board.value) {
    assistantCtx.setCanvasSnapshot(null)
    return
  }
  const toBrief = (n: FlowNode<CanvasNodeData>) => {
    const c = n.data?.canvas
    const p = (c?.payload || {}) as Record<string, any>
    return {
      id: Number(n.id),
      kind: c?.kind || 'content',
      label: String(p.title || p.filename || p.workflow_name || '').slice(0, 60) || undefined,
      workflow_name: p.workflow_name ? String(p.workflow_name) : undefined,
      prompt: String(p.prompt || p.text || p.params?.prompt || '').slice(0, 200) || undefined,
      resource_id: p.resource_id ? Number(p.resource_id) : null,
      status: p.status ? String(p.status) : undefined,
      error: p.error ? String(p.error).slice(0, 160) : undefined,
    }
  }
  const selected = getSelectedNodes.value as unknown as FlowNode<CanvasNodeData>[]
  const failed = (flowNodes.value as FlowNode<CanvasNodeData>[]).filter((n) => {
    const p = (n.data?.canvas?.payload || {}) as Record<string, any>
    return p.status === 'failed' || Boolean(p.error)
  })
  assistantCtx.setCanvasSnapshot({
    board_id: board.value.id,
    board_name: board.value.title || '自由画布',
    total_nodes: flowNodes.value.length,
    total_edges: flowEdges.value.length,
    selected_node_ids: selected.map((n) => Number(n.id)).filter((id) => Number.isFinite(id)),
    selected_nodes: selected.slice(0, 8).map(toBrief),
    failed_nodes: failed.slice(0, 5).map(toBrief),
  })
}

let syncAssistantTimer: number | null = null
function scheduleSyncCanvasContextToAssistant() {
  if (syncAssistantTimer !== null) window.clearTimeout(syncAssistantTimer)
  syncAssistantTimer = window.setTimeout(() => {
    syncAssistantTimer = null
    syncCanvasContextToAssistant()
  }, 300)
}
watch([board, flowNodes, flowEdges, getSelectedNodes], scheduleSyncCanvasContextToAssistant, { deep: false })

function handleAssistantCanvasOp(op: Record<string, unknown>) {
  if (loading.value || guardMobile() || !board.value) return
  const kind = String(op.op || '')
  const label = String(op.label || 'Iris 画布编排')
  const base = viewportCenter()

  if (kind === 'add_assets') {
    const assets = Array.isArray(op.assets) ? (op.assets as Array<Record<string, any>>) : []
    if (!assets.length) return
    const created = assets.map((a, idx) =>
      newNode(
        'content',
        { resource_id: Number(a.resource_id), filename: a.filename || '', media_type: a.media_type || 'image', source: 'library' },
        { x: base.x + idx * 260, y: base.y },
      ),
    )
    addCanvasNodes(created, [], label)
    return
  }

  if (kind === 'place_global_assets') {
    const rawItems = Array.isArray(op.items) ? (op.items as Array<Record<string, any>>) : []
    if (!rawItems.length) return
    void globalAssetStore.loadAll()
    const targetGenId = op.target_generator_node_id != null ? String(op.target_generator_node_id) : ''
    const targetGen = targetGenId ? (findNode(targetGenId) as unknown as FlowNode<CanvasNodeData> | undefined) : undefined
    const injectPrompt = op.inject_prompt !== false

    if (targetGen && targetGen.data?.canvas?.kind === 'generator') {
      const targetGenData = targetGen.data
      void (async () => {
        if (rawItems.some((i) => !globalAssetStore.items.value.some((a) => a.id === Number(i.asset_id)))) {
          await globalAssetStore.loadAll()
        }
        if (injectPrompt) {
          const snippets = rawItems.map((i) => String(i.prompt_snippet || '').trim()).filter(Boolean)
          if (snippets.length) {
            const prev = (targetGenData.canvas.payload || {}) as Record<string, any>
            const curPrompt = String(prev.prompt || '').trim()
            const joined = snippets.join(', ')
            const nextPrompt = curPrompt ? `${curPrompt}, ${joined}` : joined
            const prevPatch: Record<string, any> = { prompt: prev.prompt ?? '' }
            const nextPatch: Record<string, any> = { prompt: nextPrompt }
            if (prev.params && typeof prev.params === 'object') {
              prevPatch.params = { ...prev.params }
              nextPatch.params = { ...prev.params, prompt: nextPrompt }
            }
            recordPayload(targetGen.id, prevPatch, nextPatch, label)
          }
        }
        for (const item of rawItems) {
          if (item.resource_id) {
            await attachGlobalAssetNodeToGenerator(
              targetGen.id,
              Number(item.asset_id),
              item.variant_id != null ? Number(item.variant_id) : null,
            )
          }
        }
      })()
      return
    }

    const withImg = rawItems.filter((i) => Number(i.resource_id) > 0)
    if (!withImg.length) return
    const created = withImg.map((it, idx) =>
      newNode(
        'content',
        {
          resource_id: Number(it.resource_id),
          source: 'library',
          media_type: 'image',
          title: it.variant_name ? `${it.name} · ${it.variant_name}` : String(it.name || ''),
          global_asset_id: Number(it.asset_id),
          global_asset_variant_id: it.variant_id != null ? Number(it.variant_id) : null,
          global_asset_name: String(it.name || ''),
          global_asset_variant_name: String(it.variant_name || ''),
          global_asset_kind: String(it.kind || 'character'),
          global_asset_version: Number(it.version || 1),
        },
        { x: base.x + idx * 250, y: base.y },
      ),
    )
    addCanvasNodes(created, [], label)
    return
  }

  if (kind === 'upsert_nodes' || kind === 'build_pipeline') {
    const rawNodes = Array.isArray(op.nodes) ? (op.nodes as Array<Record<string, any>>) : []
    const rawEdges = Array.isArray(op.edges) ? (op.edges as Array<Record<string, any>>) : []
    const keyToId = new Map<string, string>()
    const createdNodes: FlowNode<CanvasNodeData>[] = []

    rawNodes.forEach((item, idx) => {
      const existingId = item.id !== undefined && item.id !== null ? String(item.id) : ''
      const existing = existingId ? findNode(existingId) : undefined
      if (existing && existing.data?.canvas) {
        const prev = (existing.data.canvas.payload || {}) as Record<string, any>
        const nextPatch: Record<string, any> = {}
        const prevPatch: Record<string, any> = {}
        if (typeof item.prompt === 'string') {
          prevPatch.prompt = prev.prompt ?? ''
          nextPatch.prompt = item.prompt
          if (prev.params && typeof prev.params === 'object') {
            prevPatch.params = { ...prev.params }
            nextPatch.params = { ...prev.params, prompt: item.prompt }
          }
        }
        if (typeof item.text === 'string') {
          prevPatch.text = prev.text ?? ''
          nextPatch.text = item.text
        }
        if (typeof item.title === 'string') {
          prevPatch.title = prev.title ?? ''
          nextPatch.title = item.title
        }
        if (item.params && typeof item.params === 'object') {
          prevPatch.params = { ...(prev.params || {}) }
          nextPatch.params = { ...(prev.params || {}), ...item.params }
        }
        if (Object.keys(nextPatch).length) {
          recordPayload(existing.id, prevPatch, nextPatch, label)
        }
        if (item.client_key) keyToId.set(String(item.client_key), existing.id)
        return
      }
      const nKind = (['content', 'generator', 'note'].includes(String(item.kind)) ? String(item.kind) : 'generator') as CanvasKind
      const payload: Record<string, any> = {}
      if (item.title) payload.title = String(item.title)
      if (item.text) payload.text = String(item.text)
      if (item.prompt) payload.prompt = String(item.prompt)
      if (item.generation_type_code) payload.generation_type_code = String(item.generation_type_code)
      if (item.params && typeof item.params === 'object') payload.params = { ...item.params }
      if (item.prompt && nKind === 'generator') {
        payload.params = { ...(payload.params || {}), prompt: String(item.prompt) }
      }
      const pos = {
        x: typeof item.x === 'number' ? item.x : base.x + idx * 320,
        y: typeof item.y === 'number' ? item.y : base.y,
      }
      const node = newNode(nKind, payload, pos)
      createdNodes.push(node)
      if (item.client_key) keyToId.set(String(item.client_key), node.id)
    })

    const connections: Connection[] = []
    for (const e of rawEdges) {
      const s = keyToId.get(String(e.source)) || String(e.source)
      const t = keyToId.get(String(e.target)) || String(e.target)
      if (s && t) {
        connections.push({
          source: s,
          target: t,
          sourceHandle: String(e.source_handle || 'out'),
          targetHandle: String(e.target_handle || 'in'),
        })
      }
    }
    if (createdNodes.length) {
      addCanvasNodes(createdNodes, connections, label)
    } else if (connections.length) {
      replaceEdges([], connections, label)
    }
    return
  }

  if (kind === 'connect_nodes') {
    const rawEdges = Array.isArray(op.edges) ? (op.edges as Array<Record<string, any>>) : []
    const connections: Connection[] = rawEdges
      .filter((e) => e.source != null && e.target != null)
      .map((e) => ({
        source: String(e.source),
        target: String(e.target),
        sourceHandle: String(e.source_handle || 'out'),
        targetHandle: String(e.target_handle || 'in'),
      }))
    if (connections.length) replaceEdges([], connections, label)
    return
  }

  if (kind === 'layout_nodes') {
    const modeMap: Record<string, LayoutAction> = {
      align_left: 'left',
      align_top: 'top',
      distribute_h: 'spaceX',
      distribute_v: 'spaceY',
      auto_grid: 'spaceX',
    }
    const action = modeMap[String(op.mode || 'distribute_h')] || 'spaceX'
    alignSelection(action)
  }
}

const selectedNodeOrder = ref<string[]>([])
watch(
  getSelectedNodes,
  (selected) => {
    const byId = new Map(selected.map((n) => [n.id, n]))
    const kept = selectedNodeOrder.value.filter((id) => byId.has(id))
    const keptSet = new Set(kept)
    const added = selected.filter((n) => !keptSet.has(n.id))
    if (added.length > 1) {
      added.sort((a, b) => ((a.position?.x ?? 0) - (b.position?.x ?? 0)) || ((a.position?.y ?? 0) - (b.position?.y ?? 0)))
    }
    selectedNodeOrder.value = [...kept, ...added.map((n) => n.id)]
  },
  { immediate: true },
)

const selectedMediaNodes = computed(() =>
  (getSelectedNodes.value as unknown as FlowNode<CanvasNodeData>[]).filter((n) => {
    const c = n.data?.canvas
    const p = (c?.payload || {}) as Record<string, any>
    return c?.kind === 'content' && Number(p.resource_id) > 0 && (p.media_type === 'image' || p.media_type === 'video' || !p.media_type)
  }),
)

const compareIds = ref<number[]>([])
function compareVideos() {
  const videos = selectedVideoNodes.value
  if (videos.length === 2) {
    compareIds.value = videos.map(n => Number((n.data?.canvas.payload as Record<string, unknown> | undefined)?.resource_id))
  }
}

const selectedVideoNodes = computed(() => {
  const byId = new Map(
    (getSelectedNodes.value as unknown as FlowNode<CanvasNodeData>[]).map((n) => [n.id, n]),
  )
  return selectedNodeOrder.value
    .map((id) => byId.get(id))
    .filter((n): n is FlowNode<CanvasNodeData> => {
      if (!n) return false
      const c = n.data?.canvas
      const p = (c?.payload || {}) as Record<string, any>
      return c?.kind === 'content' && Number(p.resource_id) > 0 && p.media_type === 'video'
    })
})

const connectSourceId = ref<string | null>(null)
const mobileInspectorId = ref<string | null>(null)
const mobileAddOpen = ref(false)
const phoneMultiSelect = ref(false)
const showMiniMap = ref(!isPhoneMode.value)

const mobileInspectorNode = computed(() =>
  mobileInspectorId.value
    ? ((flowNodes.value.find((n) => n.id === mobileInspectorId.value) as unknown as FlowNode<CanvasNodeData>) || null)
    : null,
)

function onCanvasNodeClick(ev: NodeMouseEvent) {
  const clicked = ev.node
  if (!clicked) return
  if (connectSourceId.value) {
    const src = connectSourceId.value
    connectSourceId.value = null
    if (src === clicked.id) return
    replaceEdges([], [{ source: src, sourceHandle: 'out', target: clicked.id, targetHandle: 'in' }], '连接')
    toast.success('已建立节点连线')
    return
  }
  if (isPhoneMode.value && phoneMultiSelect.value) {
    const currentlySelected = new Set(getSelectedNodes.value.map((n) => n.id))
    if (currentlySelected.has(clicked.id)) {
      currentlySelected.delete(clicked.id)
    } else {
      currentlySelected.add(clicked.id)
    }
    const nextNodes = flowNodes.value.flatMap((n) => (currentlySelected.has(n.id) ? findNode(n.id) ?? [] : []))
    removeSelectedElements()
    if (nextNodes.length) addSelectedNodes(nextNodes)
  }
}

function openSingleSelectedInspector() {
  const sel = getSelectedNodes.value
  if (sel.length === 1) mobileInspectorId.value = sel[0].id
}

function attachSingleNodeToAssistant(node: FlowNode<CanvasNodeData>) {
  const p = (node.data?.canvas?.payload || {}) as Record<string, any>
  const rid = Number(p.resource_id)
  if (!rid) return
  const mtype = p.media_type === 'video' ? 'video' : 'image'
  assistantCtx.addAttachment({
    id: rid,
    filename: String(p.title || p.filename || `${mtype === 'video' ? '视频' : '图片'} #${rid}`),
    mediaType: mtype,
  })
  toast.success('已添加到小映附件')
}

const mergingVideos = ref(false)
async function mergeSelectedVideos() {
  if (mergingVideos.value || selectedVideoNodes.value.length < 2 || loading.value || guardMobile()) return
  const nodes = selectedVideoNodes.value
  const resourceIds = nodes.map((n) => Number((n.data?.canvas?.payload || {}).resource_id))
  const labels = nodes.map((n, idx) => {
    const p = (n.data?.canvas?.payload || {}) as Record<string, any>
    return `${idx + 1}. ${String(p.title || p.filename || `视频 #${p.resource_id}`)}`
  })
  const previewOrder = labels.length <= 5 ? labels.join('\n') : `${labels.slice(0, 5).join('\n')}\n…等共 ${labels.length} 个`
  const confirmed = await confirmDialog({
    title: '合并视频',
    message: `确认按选中顺序合并以下 ${resourceIds.length} 个视频？\n${previewOrder}`,
    confirmText: '开始合并',
  })
  if (!confirmed) return

  mergingVideos.value = true
  try {
    const merged = await resourceApi.mergeVideos(resourceIds)
    const maxX = Math.max(...nodes.map((n) => n.position.x))
    const avgY = nodes.reduce((sum, n) => sum + n.position.y, 0) / nodes.length
    const [pos] = placeCanvasAssets(
      1,
      visibleCanvasRect(),
      flowNodes.value.map((n) => n.position),
      { x: maxX + 260, y: avgY },
    )
    addCanvasNodes(
      [
        newNode(
          'content',
          {
            resource_id: merged.id,
            source: 'library',
            media_type: merged.media_type || 'video',
            title: merged.filename,
          },
          pos,
        ),
      ],
      [],
      '合并视频',
    )
    toast.success(`合并完成：${merged.filename}`)
  } catch (e: any) {
    toast.error(e?.response?.data?.detail || e?.message || '合并视频失败')
  } finally {
    mergingVideos.value = false
  }
}

/* ── 画布内置视频剪辑台（Phase 1） ──────────────────────── */

const timelineStore = useTimelineStore()
const timelineCompositor = new TimelineCompositor({
  onDurationProbed: (rid, ms) => timelineStore.syncExactVideoDuration(rid, ms),
})
const compositorState = reactive({
  currentTimeMs: 0,
  playing: false,
  durationMs: 0,
  buffering: false,
})
let lastCompositorTimeSyncAt = 0
const offCompositor = timelineCompositor.onUpdate((st) => {
  const statusChanged =
    compositorState.playing !== st.playing ||
    compositorState.buffering !== st.buffering ||
    compositorState.durationMs !== st.durationMs
  if (statusChanged) {
    compositorState.playing = st.playing
    compositorState.durationMs = st.durationMs
    compositorState.buffering = st.buffering
  }
  // 剪辑台全关闭时无需驱动根组件时间刷新；播放中节流至 ~8fps（全屏游标由内部 60fps DOM transform 驱动）
  const editorVisible = timelineStore.editorDockOpen.value || timelineStore.editorFullscreen.value
  if (!editorVisible && !statusChanged) return
  const now = performance.now()
  if (!st.playing || statusChanged || now - lastCompositorTimeSyncAt >= 120) {
    lastCompositorTimeSyncAt = now
    compositorState.currentTimeMs = st.currentTimeMs
  }
})

watch(
  () => board.value?.id ?? null,
  (id) => {
    void timelineStore.loadForBoard(id)
  },
  { immediate: true },
)

watch(
  [() => timelineStore.timeline.value, () => timelineStore.aspectRatio.value],
  ([tl, ar]) => {
    timelineCompositor.setData(tl, ar)
  },
  { immediate: true },
)

watch(
  [flowNodes, flowEdges, () => timelineStore.timeline.value],
  () => {
    timelineStore.syncCanvasReplacementCandidates({
      nodes: (flowNodes.value as FlowNode<CanvasNodeData>[]).map((n) => ({
        id: n.id,
        kind: n.data?.canvas?.kind || 'content',
        payload: (n.data?.canvas?.payload || {}) as Record<string, any>,
      })),
      edges: flowEdges.value.map((e) => ({ source: e.source, target: e.target })),
    })
  },
  { immediate: true, deep: false },
)

const offRenderDone = timelineStore.onRenderCompleted((job) => {
  if (job.export_options?.write_back_canvas && job.output_resource_id) {
    insertRenderedVideoToCanvas(job.output_resource_id, job.id, job.export_options?.title)
    toast.success('成片渲染完成，已自动入库并添加到自由画布')
  } else if (job.output_resource_id) {
    toast.success('成片渲染完成，可在导出窗口查看并下载 MP4')
  }
})

const selectedEditorNodes = computed(() => {
  const byId = new Map(
    (getSelectedNodes.value as unknown as FlowNode<CanvasNodeData>[]).map((n) => [n.id, n]),
  )
  return selectedNodeOrder.value
    .map((id) => byId.get(id))
    .filter((n): n is FlowNode<CanvasNodeData> => {
      if (!n) return false
      const c = n.data?.canvas
      const p = (c?.payload || {}) as Record<string, any>
      return (
        c?.kind === 'content' &&
        Number(p.resource_id) > 0 &&
        ['video', 'image', 'audio'].includes(String(p.media_type || 'image'))
      )
    })
})

async function addSelectedNodesToEditor() {
  if (!selectedEditorNodes.value.length || loading.value || guardMobile()) return
  await addNodesToEditor(selectedEditorNodes.value)
}

async function addNodesToEditor(nodes: FlowNode<CanvasNodeData>[]) {
  const candidates: TimelineSourceNodeCandidate[] = nodes.map((n) => {
    const p = (n.data?.canvas?.payload || {}) as Record<string, any>
    const rid = Number(p.resource_id)
    const rawType = String(p.media_type || 'image')
    const mediaType: 'video' | 'image' | 'audio' =
      rawType === 'video' ? 'video' : rawType === 'audio' ? 'audio' : 'image'
    const pid = persistedNodeId(n.id)
    return {
      nodeId: n.id,
      persistedNodeId: pid > 0 ? pid : null,
      resourceId: rid,
      mediaType,
      title: String(p.title || p.filename || `${mediaType === 'video' ? '视频' : mediaType === 'audio' ? '音频' : '图片'} #${rid}`),
    }
  })
  await timelineStore.addNodesToTimeline(candidates)
}

function locateTimelineClipByNodeId(nodeIdStr: string) {
  const pid = persistedNodeId(nodeIdStr)
  if (pid <= 0) return
  const clip = timelineStore.timeline.value.video_clips.find((c) => c.source_node_id === pid)
  if (clip) {
    timelineStore.selectedClipId.value = clip.id
    const placed = timelineStore.layout.value.find((p) => p.clip.id === clip.id)
    if (placed) void timelineCompositor.seek(placed.startMs)
  }
  timelineStore.editorDockOpen.value = true
}

function locateCanvasNodeByPersistedId(targetId: number) {
  timelineStore.editorFullscreen.value = false
  const node = flowNodes.value.find((n) => persistedNodeId(n.id) === targetId)
  if (!node) {
    toast.warn('原画布节点已被删除（时间轴片段仍保留）')
    return
  }
  const gn = findNode(node.id)
  if (!gn) return
  void setCenter(
    gn.computedPosition.x + (gn.dimensions.width || 220) / 2,
    gn.computedPosition.y + (gn.dimensions.height || 180) / 2,
    { zoom: getViewport().zoom },
  )
  const el = vueFlowRef.value?.querySelector<HTMLElement>(`.vue-flow__node[data-id="${CSS.escape(node.id)}"]`)
  el?.animate(
    [
      { outline: '3px solid var(--ws-primary)', outlineOffset: '5px', offset: 0 },
      { outline: '3px solid var(--ws-primary)', outlineOffset: '5px', offset: 0.75 },
      { outline: '3px solid transparent', outlineOffset: '5px', offset: 1 },
    ],
    { duration: 1800 },
  )
}

function insertRenderedVideoToCanvas(resourceId: number, renderId: number, customTitle?: string) {
  if (!board.value) return
  if (flowNodes.value.some((n) => n.data?.canvas?.payload?.timeline_render_id === renderId)) return
  const [pos] = placeCanvasAssets(
    1,
    visibleCanvasRect(),
    flowNodes.value.map((n) => n.position),
  )
  addCanvasNodes(
    [
      newNode(
        'content',
        {
          resource_id: resourceId,
          source: 'run_output',
          media_type: 'video',
          title: `${customTitle || timelineStore.title.value} · 成片 #${renderId}`,
          timeline_render_id: renderId,
        },
        pos,
      ),
    ],
    [],
    '插入剪辑成片',
  )
}

function togglePreviewFromDock() {
  timelineStore.editorFullscreen.value = true
  void timelineCompositor.play()
}

function attachSelectionToAssistant() {
  const items = selectedMediaNodes.value.map((n) => {
    const p = (n.data?.canvas?.payload || {}) as Record<string, any>
    const rid = Number(p.resource_id)
    const mtype = p.media_type === 'video' ? 'video' : 'image'
    return {
      id: rid,
      filename: String(p.title || p.filename || `${mtype === 'video' ? '视频' : '图片'} #${rid}`),
      mediaType: mtype,
    }
  })
  if (items.length) assistantCtx.addAttachments(items, true)
}

watch(
  [() => globalAssetStore.drawerOpen.value, () => globalAssetStore.mobileSheetOpen.value],
  ([drawer, sheet]) => {
    if (drawer || sheet) void globalAssetStore.ensureLoaded()
  },
)

onMounted(() => {
  assistantCtx.registerCanvasBridge(handleAssistantCanvasOp)
  assistantCtx.registerTimelineBridge(timelineStore.applyAssistantTimelineOp)
})

onBeforeUnmount(() => {
  if (syncAssistantTimer !== null) window.clearTimeout(syncAssistantTimer)
  if (checkpointTimer !== null) window.clearTimeout(checkpointTimer)
  assistantCtx.registerCanvasBridge(null)
  assistantCtx.registerTimelineBridge(null)
  assistantCtx.setCanvasSnapshot(null)
  offCompositor()
  offRenderDone()
  timelineCompositor.dispose()
  void timelineStore.saveNow()
})
</script>

<template>
  <div ref="canvasRoot" class="fc v2-theme" :class="{ 'dock-shifted': assistantCtx.canvasDockOpen, 'has-label-filter': labelFilterId != null }">
    <header class="bar">
      <button class="back" type="button" title="返回系统概览" @click="router.push({ name: 'v2-home' })">‹ 返回</button>
      <div class="switch" @click.stop>
        <form v-if="editingName" class="rename-form" aria-label="修改画布名称" @submit.prevent="saveBoardName" @keydown.stop @keydown.esc.prevent="cancelBoardName">
          <input ref="nameInput" v-model="nameDraft" aria-label="画布名称" maxlength="128" :disabled="nameSaving" autocomplete="off" />
          <button type="submit" :disabled="nameSaving || !nameDraft.trim()">{{ nameSaving ? '保存中…' : '保存名称' }}</button>
          <button type="button" :disabled="nameSaving" @click="cancelBoardName">取消</button>
        </form>
        <template v-else>
          <button ref="boardSwitchBtn" class="cur" type="button" :title="board?.title" :disabled="isMobileReadonly && !boards.length" @click="toggleBoardMenu">
            {{ board?.title || '自由画布' }} ▾
          </button>
          <button v-if="board && !isMobileReadonly" type="button" class="rename" :disabled="loading" aria-label="修改画布名称" @click="editBoardName">改名</button>
        </template>
        <Teleport to="body">
          <template v-if="boardMenuOpen">
            <div class="board-menu-scrim" @click="boardMenuOpen = false" />
            <div
              class="menu board-menu-pop v2-theme"
              :style="{ left: boardMenuPos.left + 'px', top: boardMenuPos.top + 'px' }"
              @mousedown.stop
              @click.stop
            >
              <button
                v-for="b in boards"
                :key="b.id"
                type="button"
                :class="{ on: board?.id === b.id }"
                @click="onBoardMenuPick(b.id)"
              >
                <span>{{ b.title }}</span>
                <small v-if="board?.id === b.id">当前</small>
              </button>
              <button v-if="board && isPhoneMode && !isMobileReadonly" type="button" class="rename-mob" @click="editBoardName">✎ 重命名当前画布</button>
              <button v-if="!isMobileReadonly" type="button" class="new" @click="onBoardCreate">＋ 新建画布</button>
            </div>
          </template>
        </Teleport>
      </div>
      <div v-if="!isMobileReadonly" class="edge-history" role="group" aria-label="变更历史" @click.stop>
        <button type="button" aria-label="上一步（撤销）" :title="undo ? '上一步（撤销）：' + undo.edit.label : '上一步（撤销）'" :disabled="!undo || loading" @click="replay('undo')">↶<span class="btn-txt"> 上一步</span></button>
        <button type="button" aria-label="下一步（重做）" :title="redo ? '下一步（重做）：' + redo.edit.label : '下一步（重做）'" :disabled="!redo || loading" @click="replay('redo')">↷<span class="btn-txt"> 下一步</span></button>
        <button type="button" class="history-toggle" :class="{ on: historyPanelOpen }" :disabled="loading || (!undoList.length && !redoList.length)" @click="historyPanelOpen = !historyPanelOpen">
          历史 ({{ undoList.length }}/{{ undoList.length + redoList.length }})
        </button>
        <div v-if="historyPanelOpen" class="history-popover" @mousedown.stop>
          <div class="history-head">
            <strong>画布变更历史</strong>
            <button type="button" @click="historyPanelOpen = false">×</button>
          </div>
          <div v-if="!undoList.length && !redoList.length" class="history-empty">暂无操作记录</div>
          <ul v-else class="history-list">
            <li v-for="(item, idx) in redoList" :key="'r-' + idx" class="history-item is-redo" @click="replaySteps('redo', redoList.length - idx)">
              <span class="h-tag redo">下一步</span>
              <span class="h-label">{{ item.label }}</span>
            </li>
            <li class="history-current">● 当前画布状态</li>
            <li v-for="(item, idx) in [...undoList].reverse()" :key="'u-' + idx" class="history-item is-undo" @click="replaySteps('undo', idx + 1)">
              <span class="h-tag" :class="{ ai: item.label.startsWith('Iris') }">{{ item.label.startsWith('Iris') ? 'AI' : '上一步' }}</span>
              <span class="h-label">{{ item.label }}</span>
            </li>
          </ul>
        </div>
      </div>
      <CanvasNodeSearch v-if="board && !loading" :key="board.id" :flow-id="FLOW_ID" :labels="labels"
        :disabled="pickerOpen || !!assetPicker || showDrafts || labelPop.open || boardMenuOpen || editingName || paneMenu.open || nodeMenu.open" />
      <div v-if="!isMobileReadonly" class="meta" role="status">
        {{ saveLabel }}<span v-if="draftSaved && saveState !== 'saved'"> · 草稿已保存在本机</span>
        <button v-if="saveState === 'error'" type="button" @click="retryPending">重试保存</button>
        <button v-if="conflicts.length || otherDrafts.length" type="button" @click="showDrafts = true">{{ conflicts.length ? '处理冲突' : '其他页面草稿' }}</button>
      </div>
      <button
        v-if="isPhoneMode && !isMobileReadonly"
        type="button"
        class="m-save-dot"
        :class="`is-${saveState}`"
        :title="saveLabel"
        @click="saveState === 'error' ? retryPending() : reloadBoard()"
      >
        <i />
      </button>
      <button class="reload" type="button" :disabled="loading || refreshing" title="重新加载整块画布" @click="reloadBoard">
        {{ refreshing ? '⟳' : '⟳' }}<span class="btn-txt">{{ refreshing ? ' 加载中…' : ' 重载画布' }}</span>
      </button>
      <button
        v-if="aiAssistantEnabled"
        class="iris-bar-btn"
        type="button"
        :class="{ active: assistantCtx.panelOpen, busy: assistantCtx.orbState === 'thinking' || assistantCtx.orbState === 'acting' }"
        :aria-pressed="assistantCtx.panelOpen"
        title="打开 / 收起 Iris 画布编排助手"
        @click="assistantCtx.toggleAssistant()"
      >
        <span class="iris-mini-orb" aria-hidden="true" />
        <span class="btn-txt">Iris 助手</span>
      </button>
    </header>

    <p v-if="nameError" class="err-strip" role="alert">{{ nameError }}</p>
    <p v-if="draftProblem || loadError" class="err-strip">{{ draftProblem || loadError }}</p>
    <CanvasDraftPanel v-if="!isMobileReadonly && showDrafts" :conflicts="conflicts" :drafts="otherDrafts" @resolve="chooseConflicts" @restore="openOtherDraft" @close="showDrafts = false" />
    <div class="body">
      <p v-if="loading" class="loading">画布加载中…</p>
      <p v-else-if="isMobileReadonly && !board && !loadError" class="loading">暂无画布，可在桌面端创建。</p>
      <VueFlow
        v-else-if="board"
        :id="FLOW_ID"
        v-model:nodes="flowNodes"
        v-model:edges="flowEdges"
        :node-types="(nodeTypes as any)"
        :default-viewport="viewport"
        :fit-view-on-init="!board.viewport && board.nodes.length > 0"
        :min-zoom="0.2"
        :max-zoom="2"
        :connect-on-click="false"
        :only-render-visible-elements="true"
        :nodes-draggable="!isMobileReadonly"
        :nodes-connectable="!isMobileReadonly"
        :disable-keyboard-a11y="isMobileReadonly"
        :delete-key-code="null"
        :selection-key-code="boxSelect ? true : DEFAULT_SELECTION_KEYS"
        :pan-on-drag="boxSelect ? [1] : true"
        @node-click="onCanvasNodeClick"
        @node-context-menu="onNodeContextMenu"
        @pane-context-menu="onPaneContextMenu"
        @dragover.prevent
        @drop.prevent="onCanvasDrop"
      >
        <Background :gap="24" color="#4a5257" />
        <MiniMap v-if="showMiniMap" pannable zoomable position="bottom-left" />
        <Controls position="bottom-right" :show-interactive="!isMobileReadonly" />
      </VueFlow>
      <button
        v-if="!loading && board && !isPhoneMode"
        type="button"
        class="minimap-toggle"
        :class="{ 'is-open': showMiniMap }"
        :title="showMiniMap ? '隐藏缩略小地图（大画布可提升流畅度）' : '显示缩略小地图'"
        @click="showMiniMap = !showMiniMap"
      >
        {{ showMiniMap ? '隐藏小地图' : '小地图' }}
      </button>

      <div v-if="!loading && selectedEdges.length && !isMobileReadonly" class="edge-selection">
        <span :title="edgeDetails">{{ selectedEdges.length === 1 ? edgeDetails : '已选 ' + selectedEdges.length + ' 条连线' }}</span>
        <button type="button" title="断开所选连线（Delete）" @click="disconnectSelection">断开连线</button>
      </div>
      <div v-if="connectSourceId" class="connect-banner">
        <span>正在建立连线：请点击画布中的目标节点</span>
        <button type="button" @click="connectSourceId = null">取消</button>
      </div>
      <div v-if="mobileHint" class="hint-strip">{{ mobileHint }}</div>

      <div v-if="!loading && board && !timelineStore.editorDockOpen.value" class="dock">
        <template v-if="isPhoneMode">
          <button type="button" @click="mobileAddOpen = true">＋ 添加</button>
          <button type="button" @click="globalAssetStore.mobileSheetOpen.value = true">🎭 角色</button>
          <button type="button" :aria-pressed="phoneMultiSelect" @click="phoneMultiSelect = !phoneMultiSelect">
            {{ phoneMultiSelect ? '✓ 多选' : '多选' }}
          </button>
          <button type="button" title="适配全部节点到屏幕" @click="fitView({ padding: 0.18, duration: 240 })">⊡ 适配</button>
          <button
            type="button"
            class="dock-editor-btn"
            @click="timelineStore.editorDockOpen.value = true"
          >
            ✂ 剪辑<template v-if="timelineStore.timeline.value.video_clips.length"> ({{ timelineStore.timeline.value.video_clips.length }})</template>
          </button>
        </template>
        <template v-else>
          <button type="button" :aria-pressed="boxSelect" title="切换框选；也可按住 Ctrl 或 Shift 拖动空白处" @click="boxSelect = !boxSelect">框选</button>
          <button type="button" @click="assetPicker = { mode: 'insert' }">🗀 素材库</button>
          <button
            type="button"
            :aria-pressed="globalAssetStore.drawerOpen.value"
            title="打开全站角色库与场景道具库"
            @click="globalAssetStore.drawerOpen.value = !globalAssetStore.drawerOpen.value"
          >🎭 角色/场景</button>
          <button type="button" @click="createNode('generator', {}, viewportCenter())">✦ 新建生成节点</button>
          <button type="button" @click="createNode('note', { text: '' }, viewportCenter())">✎ 便签</button>
          <button
            type="button"
            class="dock-editor-btn"
            title="展开画布内视频剪辑时间轴"
            @click="timelineStore.editorDockOpen.value = true"
          >
            ✂ 剪辑台<template v-if="timelineStore.timeline.value.video_clips.length"> ({{ timelineStore.timeline.value.video_clips.length }})</template>
          </button>
        </template>
      </div>

      <CanvasEditorDock
        v-if="!loading && board && !isPhoneMode && timelineStore.editorDockOpen.value && !timelineStore.editorFullscreen.value"
        :store="timelineStore"
        :selected-canvas-count="selectedEditorNodes.length"
        :playing="compositorState.playing"
        :current-time-ms="compositorState.currentTimeMs"
        @add-selected="addSelectedNodesToEditor"
        @toggle-play="togglePreviewFromDock"
        @expand-fullscreen="timelineStore.editorFullscreen.value = true"
        @open-export="timelineStore.exportModalOpen.value = true"
        @close-dock="timelineStore.editorDockOpen.value = false"
        @locate-node="locateCanvasNodeByPersistedId"
      />

      <!-- 空白区右键菜单（m04506-⑤）：按鼠标位置落节点 -->
      <template v-if="paneMenu.open">
        <div class="pane-menu-scrim" @click="closePaneMenu" @contextmenu.prevent="closePaneMenu" />
        <div class="pane-menu" :style="{ left: paneMenu.x + 'px', top: paneMenu.y + 'px' }">
          <button type="button" @click="paneMenuPick('library')">🗀 素材库…</button>
          <button type="button" @click="paneMenuPick('generator')">✦ 新建生成节点</button>
          <button type="button" @click="paneMenuPick('note')">✎ 便签</button>
          <button type="button" :disabled="!canPaste" @click="paneMenuPick('paste')">在此粘贴节点</button>
          <button type="button" :disabled="!flowNodes.length" @click="paneMenuPick('select-all')">选择全部节点</button>
        </div>
      </template>

      <div v-if="!isMobileReadonly && labels.length" class="filter-bar">
        <span class="fb-cap">按标签筛选</span>
        <button
          v-for="lb in labels"
          :key="lb.id"
          type="button"
          class="fb-dot"
          :class="{ on: labelFilterId === lb.id }"
          :style="{ background: lb.color }"
          :title="lb.name"
          @click="toggleLabelFilter(lb.id)"
        >{{ lb.name }}</button>
        <button v-if="labelFilterId != null" type="button" class="fb-clear" @click="clearLabelFilter">✕ 还原</button>
        <span v-if="dimHidden?.size" class="fb-count">淡出 {{ dimHidden.size }} 个节点</span>
      </div>

      <VideoCompareDialog v-if="compareIds.length" :ids="compareIds" @close="compareIds = []" />
      <RunBar
        v-if="!isMobileReadonly && !loading && board"
        :selected-count="getSelectedNodes.length"
        :layout-reason="layoutReason"
        :generator-count="selectedGenerators.length"
        :media-count="selectedMediaNodes.length"
        :video-count="selectedVideoNodes.length"
        :editor-clip-count="selectedEditorNodes.length"
        :dock-open="timelineStore.editorDockOpen.value && !timelineStore.editorFullscreen.value"
        :merging-videos="mergingVideos"
        :is-phone="isPhoneMode"
        :running="runRunning"
        :copy-notice="copyNotice"
        @run="runSelection"
        @attach-assistant="attachSelectionToAssistant"
        @add-to-editor="addSelectedNodesToEditor"
        @merge-videos="mergeSelectedVideos"
        @compare-videos="compareVideos"
        @edit-node="openSingleSelectedInspector"
        @labels="openLabels"
        @align="alignSelection"
        @duplicate="duplicateSelection()"
        @copy="copySelection"
        @remove="deleteSelection"
        @clear="removeSelectedElements()"
      />
      <ContextMenu
        :open="nodeMenu.open"
        :x="nodeMenu.x"
        :y="nodeMenu.y"
        :title="nodeMenu.title"
        :items="nodeMenu.items"
        @close="nodeMenu.open = false"
      />
      <LabelPopover
        :open="labelPop.open"
        :x="labelPop.x"
        :y="labelPop.y"
        :labels="labels"
        :target-count="labelTargets.length"
        :label-counts="labelCounts"
        @close="labelPop.open = false"
        @toggle="onLabelToggle"
        @create="onLabelCreate"
        @delete-label="onLabelDelete"
      />
      <WorkflowPickerModal
        v-if="pickerOpen"
        :open="pickerOpen"
        :current-version-id="pickerCurrentVersion"
        @close="pickerOpen = false"
        @pick="onWorkflowPick"
      />
      <AssetPicker
        v-if="!!assetPicker"
        :open="!!assetPicker"
        media-type="all"
        :multiple="assetPicker?.mode === 'insert'"
        @select="onLibraryPick"
        @close="assetPicker = null"
      />
      <MobileNodeSheet
        v-if="!!mobileInspectorNode"
        :open="!!mobileInspectorNode"
        :node="mobileInspectorNode"
        :edges="flowEdges"
        :all-nodes="(flowNodes as any)"
        @close="mobileInspectorId = null"
        @attach-assistant="attachSingleNodeToAssistant"
        @add-to-editor="(n) => { void addNodesToEditor([n]); timelineStore.editorDockOpen.value = true }"
        @duplicate="duplicateSelection()"
      />
      <GlassDrawer v-if="mobileAddOpen" :open="mobileAddOpen" title="添加画布节点" @close="mobileAddOpen = false">
        <div class="mobile-add-list">
          <button type="button" @click="mobileAddOpen = false; uploadInput?.click()">↑ 上传本地图片/视频</button>
          <button type="button" @click="mobileAddOpen = false; assetPicker = { mode: 'insert' }">🗀 从素材库添加</button>
          <button type="button" @click="mobileAddOpen = false; globalAssetStore.mobileSheetOpen.value = true">🎭 从角色/场景库添加</button>
          <button type="button" @click="mobileAddOpen = false; createNode('generator', {}, viewportCenter())">✦ 新建生成节点</button>
          <button type="button" @click="mobileAddOpen = false; createNode('note', { text: '' }, viewportCenter())">✎ 新建便签</button>
        </div>
      </GlassDrawer>

      <CanvasEditorFullscreen
        v-if="!isPhoneMode && timelineStore.editorFullscreen.value"
        :open="!isPhoneMode && timelineStore.editorFullscreen.value"
        :store="timelineStore"
        :compositor="timelineCompositor"
        :current-time-ms="compositorState.currentTimeMs"
        :playing="compositorState.playing"
        :buffering="compositorState.buffering"
        :selected-canvas-count="selectedEditorNodes.length"
        :has-episode="!!board?.episode_id"
        @close="timelineCompositor.pause(); timelineStore.editorFullscreen.value = false"
        @open-export="timelineStore.exportModalOpen.value = true"
        @add-selected-from-canvas="addSelectedNodesToEditor"
        @locate-node="locateCanvasNodeByPersistedId"
      />

      <ExportRenderModal
        v-if="timelineStore.exportModalOpen.value"
        :open="timelineStore.exportModalOpen.value"
        :store="timelineStore"
        @close="timelineStore.exportModalOpen.value = false"
        @insert-resource-to-canvas="(rid, renderId) => { insertRenderedVideoToCanvas(rid, renderId); timelineStore.exportModalOpen.value = false }"
      />

      <CanvasGlobalAssetDrawer
        v-if="!loading && board && !isPhoneMode && !timelineStore.editorFullscreen.value"
        :store="globalAssetStore"
        :selected-generator-count="selectedGenerators.length"
        @place-asset="(asset, variant) => void placeGlobalAssetOnCanvas(asset, variant)"
      />

      <MobileGlobalAssetSheet
        v-if="isPhoneMode && globalAssetStore.mobileSheetOpen.value"
        :open="isPhoneMode && globalAssetStore.mobileSheetOpen.value"
        :store="globalAssetStore"
        :selected-generator-count="selectedGenerators.length"
        @close="globalAssetStore.mobileSheetOpen.value = false"
        @place-asset="(asset, variant) => void placeGlobalAssetOnCanvas(asset, variant)"
      />

      <GlobalAssetFormModal
        v-if="globalAssetStore.detailModalOpen.value"
        :open="globalAssetStore.detailModalOpen.value"
        :store="globalAssetStore"
        :asset-id="globalAssetStore.detailAssetId.value"
        :create-kind="globalAssetStore.detailCreateKind.value"
        @close="globalAssetStore.detailModalOpen.value = false"
        @place-on-canvas="(asset, variant) => void placeGlobalAssetOnCanvas(asset, variant || null)"
      />

      <CaptureGlobalAssetModal
        v-if="captureModal.open"
        :open="captureModal.open"
        :store="globalAssetStore"
        :resource-id="captureModal.resourceId"
        :initial-prompt="captureModal.initialPrompt"
        @close="captureModal.open = false"
        @captured="() => {}"
      />

      <LegacyDramaImportModal
        v-if="globalAssetStore.legacyImportModalOpen.value"
        :open="globalAssetStore.legacyImportModalOpen.value"
        :store="globalAssetStore"
        @close="globalAssetStore.legacyImportModalOpen.value = false"
      />

      <MobileTimelineSheet
        v-if="isPhoneMode && timelineStore.editorDockOpen.value"
        :open="isPhoneMode && timelineStore.editorDockOpen.value"
        :store="timelineStore"
        :compositor="timelineCompositor"
        :current-time-ms="compositorState.currentTimeMs"
        :playing="compositorState.playing"
        :buffering="compositorState.buffering"
        :selected-canvas-count="selectedEditorNodes.length"
        :has-episode="!!board?.episode_id"
        @close="timelineStore.editorDockOpen.value = false"
        @open-export="timelineStore.exportModalOpen.value = true"
        @add-selected-from-canvas="addSelectedNodesToEditor"
        @locate-node="locateCanvasNodeByPersistedId"
      />
    </div>

    <input ref="uploadInput" type="file" accept="image/*,video/*,audio/*" multiple class="upload-hidden" @change="onUploadPick" />
  </div>
</template>

<style scoped>
.rename-form { display: flex; align-items: center; gap: 6px; }
.rename-form input { width: min(260px, 35vw); padding: 6px 8px; color: var(--ws-text); background: var(--ws-surface); border: 1px solid var(--ws-primary); border-radius: 6px; }
.rename, .rename-form button { padding: 5px 8px; color: var(--ws-text); background: var(--ws-surface); border: 1px solid var(--ws-border); border-radius: 6px; cursor: pointer; }
.rename { margin-left: 6px; }
.rename-form button:disabled { opacity: 0.5; cursor: default; }

.fc {
  position: fixed;
  inset: 0;
  display: grid;
  grid-template-rows: 48px minmax(0, 1fr);
  color: var(--ws-text);
  background: var(--ws-bg);
}
.bar {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 0 14px;
  background: var(--ws-sidebar);
  border-bottom: 1px solid var(--ws-border);
}
.back {
  padding: 6px 12px;
  color: var(--ws-text-muted);
  font-size: 12px;
  cursor: pointer;
  background: transparent;
  border: 1px solid var(--ws-border);
  border-radius: 8px;
}
.back:hover {
  color: var(--ws-text);
  border-color: var(--ws-border-strong);
}
.switch {
  position: relative;
}
.cur {
  padding: 6px 14px;
  color: var(--ws-text);
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  background: var(--ws-surface-soft);
  border: 1px solid var(--ws-border);
  border-radius: 8px;
}
.menu {
  position: fixed;
  z-index: 1080;
  min-width: 210px;
  max-width: min(320px, calc(100vw - 16px));
  max-height: min(65vh, 420px);
  overflow-y: auto;
  display: grid;
  gap: 2px;
  padding: 6px;
  background: var(--ws-surface-strong);
  border: 1px solid var(--ws-border-strong);
  border-radius: 10px;
  box-shadow: 0 16px 44px rgba(0, 0, 0, 0.5);
}
.board-menu-scrim {
  position: fixed;
  inset: 0;
  z-index: 1079;
}
.menu button {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 9px 10px;
  text-align: left;
  color: var(--ws-text);
  font-size: 13px;
  cursor: pointer;
  background: transparent;
  border: 0;
  border-radius: 7px;
}
.menu button.on {
  background: color-mix(in srgb, var(--ws-primary) 16%, transparent);
  color: var(--ws-primary);
  font-weight: 600;
}
.menu button small {
  font-size: 10px;
  opacity: 0.85;
}
.menu button:hover {
  background: var(--ws-selected);
}
.menu .rename-mob {
  border-top: 1px solid var(--ws-border);
  border-radius: 0;
  color: var(--ws-text-muted);
}
.menu .new {
  color: var(--ws-primary);
  border-top: 1px solid var(--ws-border);
  border-radius: 0;
}
.meta {
  margin-left: auto;
  color: var(--ws-text-subtle);
  font-size: 11px;
}
.reload {
  flex-shrink: 0;
  padding: 4px 10px;
  color: var(--ws-text-muted);
  font-size: 11px;
  cursor: pointer;
  background: var(--ws-surface-soft);
  border: 1px solid var(--ws-border);
  border-radius: 8px;
}
.reload:hover {
  color: var(--ws-primary);
  border-color: color-mix(in srgb, var(--ws-primary) 40%, var(--ws-border));
}
.iris-bar-btn {
  flex-shrink: 0;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 10px;
  color: var(--ws-text);
  font-size: 11.5px;
  font-weight: 600;
  cursor: pointer;
  background: color-mix(in srgb, #5fa6c9 14%, var(--ws-surface-soft));
  border: 1px solid color-mix(in srgb, #a7d8d1 42%, var(--ws-border));
  border-radius: 8px;
  white-space: nowrap;
  transition: border-color 0.18s ease, background 0.18s ease;
}
.iris-bar-btn:hover {
  border-color: #a7d8d1;
  background: color-mix(in srgb, #5fa6c9 24%, var(--ws-surface-soft));
}
.iris-bar-btn.active {
  border-color: #a7d8d1;
  background: color-mix(in srgb, #a7d8d1 24%, var(--ws-surface-soft));
  color: #eafffb;
}
.iris-mini-orb {
  width: 13px;
  height: 13px;
  border-radius: 50%;
  flex-shrink: 0;
  background: radial-gradient(circle at 32% 28%, #eafffb 0%, #a7d8d1 42%, #5fa6c9 72%, #1d2b32 100%);
  box-shadow: 0 0 8px color-mix(in srgb, #a7d8d1 65%, transparent);
}
.iris-bar-btn.busy .iris-mini-orb {
  animation: iris-bar-pulse 1.2s ease-in-out infinite;
}
@keyframes iris-bar-pulse {
  0%, 100% { transform: scale(1); box-shadow: 0 0 8px color-mix(in srgb, #a7d8d1 65%, transparent); }
  50% { transform: scale(1.16); box-shadow: 0 0 14px #a7d8d1; }
}
.err-strip {
  position: absolute;
  z-index: 50;
  top: 54px;
  left: 50%;
  transform: translateX(-50%);
  max-width: min(640px, calc(100vw - 32px));
  padding: 6px 16px;
  overflow: hidden;
  color: var(--ws-danger);
  font-size: 12px;
  text-overflow: ellipsis;
  white-space: nowrap;
  background: color-mix(in srgb, var(--ws-danger) 10%, var(--ws-surface));
  border: 1px solid color-mix(in srgb, var(--ws-danger) 40%, var(--ws-border));
  border-radius: 999px;
}
.hint-strip {
  position: absolute;
  z-index: 49;
  bottom: 84px;
  left: 50%;
  transform: translateX(-50%);
  padding: 6px 16px;
  color: var(--ws-text-muted);
  font-size: 12px;
  background: color-mix(in srgb, var(--ws-info) 10%, var(--ws-surface));
  border: 1px solid color-mix(in srgb, var(--ws-info) 40%, var(--ws-border));
  border-radius: 999px;
}
/* 空白区右键菜单（m04506-⑤） */
.pane-menu-scrim {
  position: fixed;
  inset: 0;
  z-index: 1270;
}
.pane-menu {
  position: fixed;
  z-index: 1271;
  display: grid;
  min-width: 168px;
  overflow: hidden;
  background: var(--ws-surface-strong);
  border: 1px solid var(--ws-border-strong);
  border-radius: 10px;
  box-shadow: 0 12px 34px rgba(0, 0, 0, 0.46);
}
.pane-menu button {
  padding: 9px 14px;
  color: var(--ws-text);
  font-size: 12px;
  text-align: left;
  cursor: pointer;
  background: transparent;
  border: 0;
}
.pane-menu button:disabled {
  opacity: .45;
  cursor: default;
}
.pane-menu button:hover:not(:disabled) {
  color: var(--ws-primary);
  background: var(--ws-selected);
}
.filter-bar {
  position: absolute;
  z-index: 48;
  top: 10px;
  left: 50%;
  transform: translateX(-50%);
  display: flex;
  gap: 6px;
  align-items: center;
  max-width: calc(100vw - 220px);
  padding: 5px 10px;
  overflow-x: auto;
  background: color-mix(in srgb, var(--ws-bg-elevated) 88%, transparent);
  border: 1px solid var(--ws-border);
  border-radius: 999px;
  backdrop-filter: blur(4px);
}
.fb-cap {
  color: var(--ws-text-subtle);
  font-size: 10px;
  letter-spacing: 0.08em;
  font-family: ui-monospace, monospace;
  white-space: nowrap;
}
.fb-dot {
  display: inline-flex;
  gap: 5px;
  align-items: center;
  flex: 0 0 auto;
  padding: 3px 9px;
  color: var(--ws-text-muted);
  font-size: 11px;
  cursor: pointer;
  white-space: nowrap;
  background: transparent;
  border: 1px solid var(--ws-border);
  border-radius: 999px;
}
.fb-dot::before {
  width: 7px;
  height: 7px;
  margin-right: 0;
  content: '';
  background: inherit;
  border-radius: 50%;
}
.fb-dot:hover {
  color: var(--ws-text);
  border-color: var(--ws-border-strong);
}
.fb-dot.on {
  color: var(--ws-on-primary);
  background: var(--ws-primary);
  border-color: var(--ws-primary);
}
.fb-dot.on::before {
  opacity: 0.55;
}
.fb-clear {
  flex: 0 0 auto;
  padding: 3px 9px;
  color: var(--ws-text-muted);
  font-size: 11px;
  cursor: pointer;
  background: transparent;
  border: 1px solid var(--ws-border);
  border-radius: 999px;
}
.fb-clear:hover {
  color: var(--ws-text);
  border-color: var(--ws-border-strong);
}
.fb-count {
  color: var(--ws-text-subtle);
  font-size: 10px;
  white-space: nowrap;
}
.ro-badge {
  color: var(--ws-text-subtle);
  font-size: 11px;
  letter-spacing: 0.06em;
  font-family: ui-monospace, monospace;
}
.dock.ro button {
  opacity: 0.35;
}
.body {
  position: relative;
  min-height: 0;
}
.loading {
  display: grid;
  place-items: center;
  height: 100%;
  color: var(--ws-text-subtle);
  font-size: 13px;
}
.dock {
  position: absolute;
  z-index: 40;
  bottom: 18px;
  left: 50%;
  transform: translateX(-50%);
  display: flex;
  gap: 8px;
  padding: 8px;
  background: color-mix(in srgb, var(--ws-surface-strong) 88%, transparent);
  backdrop-filter: blur(8px);
  border: 1px solid var(--ws-border);
  border-radius: 12px;
}
.dock button {
  padding: 8px 14px;
  color: var(--ws-text);
  font-size: 12px;
  white-space: nowrap;
  cursor: pointer;
  background: var(--ws-surface-soft);
  border: 1px solid var(--ws-border);
  border-radius: 9px;
}
.dock button:hover {
  border-color: var(--ws-primary);
  color: var(--ws-primary);
}
.dock button[aria-pressed="true"] {
  color: var(--ws-primary);
  border-color: var(--ws-primary);
  background: var(--ws-selected);
}
.dock button.dock-editor-btn {
  color: var(--ws-primary);
  border-color: color-mix(in srgb, var(--ws-primary) 45%, var(--ws-border));
}
.upload-hidden {
  display: none;
}

/* ── vue-flow dark 主题适配（三包 css 默认白底，需覆盖） ── */
.fc.has-label-filter :deep(.vue-flow__node.fc-dim) {
  opacity: 0.16;
  filter: grayscale(0.8);
  transition: opacity 0.2s ease;
}
.fc.has-label-filter :deep(.vue-flow__node) {
  transition: opacity 0.2s ease;
}
.minimap-toggle {
  position: absolute;
  left: 16px;
  bottom: 14px;
  z-index: 35;
  padding: 4px 10px;
  font-size: 11px;
  color: var(--ws-text-muted);
  background: color-mix(in srgb, var(--ws-surface-strong) 90%, transparent);
  border: 1px solid var(--ws-border);
  border-radius: 8px;
  cursor: pointer;
}
.minimap-toggle.is-open {
  bottom: 174px;
}
.minimap-toggle:hover {
  color: var(--ws-text);
  border-color: var(--ws-border-strong);
}
.fc :deep(.vue-flow__selection),
.fc :deep(.vue-flow__nodesselection-rect) {
  background: color-mix(in srgb, var(--ws-primary) 8%, transparent);
  border: 1px dashed color-mix(in srgb, var(--ws-primary) 55%, transparent);
}
.fc :deep(.vue-flow__minimap) {
  background: var(--ws-surface);
  border: 1px solid var(--ws-border);
  border-radius: 10px;
  overflow: hidden;
}
.fc :deep(.vue-flow__minimap-mask) {
  fill: color-mix(in srgb, var(--ws-bg) 78%, transparent);
  stroke: none;
}
.fc :deep(.vue-flow__minimap-node) {
  fill: var(--ws-surface-strong);
  stroke: var(--ws-border-strong);
}
.fc :deep(.vue-flow__minimap-node.selected) {
  fill: color-mix(in srgb, var(--ws-primary) 45%, var(--ws-surface-strong));
  stroke: var(--ws-primary);
}
.fc :deep(.vue-flow__controls) {
  display: grid;
  gap: 1px;
  padding: 1px;
  background: var(--ws-surface);
  border: 1px solid var(--ws-border);
  border-radius: 10px;
  box-shadow: 0 10px 28px rgba(0, 0, 0, 0.4);
}
.fc :deep(.vue-flow__controls-button) {
  width: 28px;
  height: 28px;
  display: grid;
  place-items: center;
  color: var(--ws-text-muted);
  background: var(--ws-surface);
  border: 0;
  border-bottom: 1px solid var(--ws-border);
  border-radius: 0;
}
.fc :deep(.vue-flow__controls-button:last-child) {
  border-bottom: 0;
}
.fc :deep(.vue-flow__controls-button:hover) {
  color: var(--ws-primary);
  background: var(--ws-surface-strong);
}
.fc :deep(.vue-flow__controls-button svg) {
  fill: currentColor;
}
/* 自定义节点 Handle：core 无 theme-default 时默认透明圆点 → 自绘可见连接端点 */
.fc :deep(.vue-flow__handle) {
  width: 9px;
  height: 9px;
  background: var(--ws-border-strong);
  border: 1.5px solid var(--ws-surface);
}
@media (pointer: coarse) {
  .fc :deep(.vue-flow__handle)::after {
    content: '';
    position: absolute;
    inset: -14px;
  }
}
.connect-banner {
  position: absolute;
  top: 12px;
  left: 50%;
  transform: translateX(-50%);
  z-index: 45;
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px 14px;
  background: var(--ws-surface-strong);
  border: 1px solid var(--ws-primary);
  border-radius: 999px;
  font-size: 12px;
  box-shadow: 0 8px 24px rgba(0, 0, 0, 0.4);
}
.connect-banner button {
  padding: 3px 10px;
  border-radius: 999px;
  border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft);
  color: var(--ws-text);
  cursor: pointer;
}
.mobile-add-list {
  display: grid;
  gap: 10px;
}
.mobile-add-list button {
  min-height: 48px;
  padding: 0 16px;
  text-align: left;
  font-size: 14px;
  color: var(--ws-text);
  background: var(--ws-surface-soft);
  border: 1px solid var(--ws-border);
  border-radius: 12px;
  cursor: pointer;
}
.m-save-dot {
  margin-left: auto;
  width: 28px;
  height: 28px;
  display: grid;
  place-items: center;
  flex-shrink: 0;
  border-radius: 8px;
  border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft);
  cursor: pointer;
}
.m-save-dot i {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--ws-success);
}
.m-save-dot.is-dirty i,
.m-save-dot.is-saving i {
  background: var(--ws-warning);
}
.m-save-dot.is-error i,
.m-save-dot.is-conflict i {
  background: var(--ws-danger);
}
@media (max-width: 767px) {
  .fc {
    height: 100dvh;
    grid-template-rows: calc(46px + var(--safe-top, 0px)) minmax(0, 1fr);
  }
  .bar {
    gap: 5px;
    padding: var(--safe-top, 0px) 8px 0;
    overflow: hidden;
  }
  .bar .back {
    padding: 5px 8px;
    flex-shrink: 0;
  }
  .bar .switch {
    min-width: 0;
    flex: 1 1 auto;
  }
  .bar .cur {
    width: 100%;
    max-width: 38vw;
    padding: 5px 9px;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .bar .btn-txt,
  .bar .rename,
  .bar .meta,
  .bar .history-toggle {
    display: none;
  }
  .bar .edge-history button {
    width: 30px;
    height: 30px;
    padding: 0;
    display: grid;
    place-items: center;
  }
  .bar .reload {
    width: 30px;
    height: 30px;
    padding: 0;
    display: grid;
    place-items: center;
  }
  .bar .iris-bar-btn {
    width: 30px;
    height: 30px;
    padding: 0;
    justify-content: center;
  }
  .dock {
    left: 8px;
    right: 8px;
    transform: none;
    bottom: calc(10px + var(--safe-bottom, 0px));
    padding: 6px;
    gap: 5px;
    justify-content: space-between;
    overflow-x: auto;
    scrollbar-width: none;
  }
  .dock::-webkit-scrollbar {
    display: none;
  }
  .dock button {
    flex: 1 0 auto;
    min-height: 40px;
    padding: 6px 8px;
    font-size: 12px;
    text-align: center;
  }
  .fc :deep(.vue-flow__controls) {
    top: 10px !important;
    right: 8px !important;
    bottom: auto !important;
    margin: 0 !important;
  }
  .fc :deep(.vue-flow__controls-button) {
    width: 32px;
    height: 32px;
  }
  .filter-bar {
    display: none;
  }
}
.fc :deep(.vue-flow__handle:hover),
.fc :deep(.vue-flow__handle-connecting) {
  background: var(--ws-primary);
}
.fc :deep(.vue-flow__edge.selected .vue-flow__edge-path),
.fc :deep(.vue-flow__edge:hover .vue-flow__edge-path) {
  stroke: var(--ws-primary);
}
.fc :deep(.vue-flow__node.fc-edge-endpoint) {
  outline: 2px solid var(--ws-primary);
  outline-offset: 3px;
}
.edge-history, .edge-selection {
  display: flex;
  align-items: center;
  gap: 4px;
}
.edge-history button, .edge-selection button {
  padding: 4px 8px;
  color: var(--ws-text);
  border: 1px solid var(--ws-border);
  border-radius: 6px;
  background: var(--ws-surface);
  cursor: pointer;
}
.edge-history button:disabled {
  color: var(--ws-text-subtle);
  opacity: .55;
  cursor: default;
}
.edge-selection {
  position: absolute;
  z-index: 10;
  bottom: 72px;
  left: 50%;
  transform: translateX(-50%);
  max-width: min(620px, 88%);
  padding: 6px 8px 6px 12px;
  gap: 12px;
  background: var(--ws-surface-strong);
  border: 1px solid var(--ws-border);
  border-radius: 8px;
  font-size: 12px;
  white-space: nowrap;
}
.edge-selection span {
  overflow: hidden;
  text-overflow: ellipsis;
}
.edge-selection button {
  color: var(--ws-danger);
  flex-shrink: 0;
}
.fc :deep(.vue-flow__edge .vue-flow__edge-path) {
  transition: stroke-width 0.12s ease;
}
.fc :deep(.vue-flow__edge:hover .vue-flow__edge-path) {
  stroke-width: 3;
}
.fc.dock-shifted {
  padding-right: 376px;
  transition: padding-right 0.18s ease;
}
.edge-history {
  position: relative;
}
.history-toggle.on {
  border-color: rgba(130, 177, 255, 0.55);
  color: #a8cbff;
}
.history-popover {
  position: absolute;
  top: calc(100% + 8px);
  left: 0;
  width: 280px;
  max-height: 360px;
  overflow-y: auto;
  padding: 10px;
  border-radius: 12px;
  background: rgba(24, 26, 32, 0.96);
  border: 1px solid rgba(255, 255, 255, 0.12);
  box-shadow: 0 12px 32px rgba(0, 0, 0, 0.45);
  z-index: 40;
}
.history-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 8px;
  font-size: 12px;
}
.history-head button {
  background: none;
  border: none;
  color: inherit;
  cursor: pointer;
}
.history-empty {
  padding: 16px 0;
  text-align: center;
  font-size: 12px;
  opacity: 0.65;
}
.history-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.history-current {
  padding: 4px 8px;
  font-size: 11px;
  color: #82b1ff;
  border-left: 2px solid #82b1ff;
  background: rgba(130, 177, 255, 0.1);
  border-radius: 4px;
}
.history-item {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 6px 8px;
  border-radius: 6px;
  font-size: 12px;
  cursor: pointer;
}
.history-item:hover {
  background: rgba(255, 255, 255, 0.08);
}
.history-item.is-redo {
  opacity: 0.68;
}
.h-tag {
  flex: 0 0 auto;
  padding: 1px 5px;
  border-radius: 4px;
  font-size: 10px;
  background: rgba(255, 255, 255, 0.1);
}
.h-tag.redo {
  background: rgba(130, 177, 255, 0.18);
  color: #a8cbff;
}
.h-tag.ai {
  background: rgba(167, 139, 250, 0.22);
  color: #d8c8ff;
}
.h-label {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
</style>
