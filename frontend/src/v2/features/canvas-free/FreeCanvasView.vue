<script setup lang="ts">
// 自由画布主视图（RFC §13）：画布=第一事实源；节点 content/generator/note；连线即数据流；无门禁无审批。
// 顶栏仅 ‹ 返回 + 画布切换 + 标题 + 保存状态；底部入口浮条（上传图片/素材库/新建生成节点/便签）。
import { computed, inject, nextTick, onBeforeUnmount, onMounted, provide, reactive, ref, shallowRef, watch, type Ref } from 'vue'
import { onBeforeRouteLeave, onBeforeRouteUpdate, useRoute, useRouter } from 'vue-router'
import { VueFlow, useVueFlow, type Connection, type Edge as FlowEdge, type Node as FlowNode, type NodeMouseEvent, type GraphNode, type Styles } from '@vue-flow/core'
import '@vue-flow/core/dist/style.css'
import '@vue-flow/minimap/dist/style.css'
import '@vue-flow/controls/dist/style.css'
import '@vue-flow/node-resizer/dist/style.css'
import { Background } from '@vue-flow/background'
import { MiniMap } from '@vue-flow/minimap'
import { Controls } from '@vue-flow/controls'
import { freeCanvasApi, resourceApi, workflowApi, type FreeCanvasBoard, type FreeCanvasBoardSummary } from '@/api/modules'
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
import { layoutActions, planNodeLayout, type LayoutAction } from './nodeLayout'
import { useCanvasHistory, type GeometryChange, type FragmentNode } from './useCanvasHistory'
import WorkflowPickerModal from './WorkflowPickerModal.vue'

const route = useRoute()
const router = useRouter()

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
} = useVueFlow(FLOW_ID)

/* ── API 注入（子组件 ↔ 主视图契约） ─────────────────────── */

const pickerOpen = ref(false)
const pickerCurrentVersion = ref<number | null>(null)
let pickerTarget = ''

const canvasApi: CanvasApi = {
  get readOnly() { return isMobileReadonly.value },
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
  extractTailFrame(nodeId) {
    return extractTailFrameFromCanvas(nodeId)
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

function checkpoint() {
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
  pending = emptyDelta()
  unsavedGraph.value = false
  viewportDirty = false
  saveState.value = 'saved'
}

function scheduleSave() {
  for (const [id, e] of pending.edges) localEdgeEndpoints.set(edgeNumber(id), e)
  if (hasGraphChanges(pending)) unsavedGraph.value = true
  checkpoint()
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
  if (!needsDelta && !view) { sending = undefined; return }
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
      const patched = await freeCanvasApi.patchBoard(boardId, { viewport: view, lock_version: lockVersion.value })
      if (board.value?.id !== boardId) return
      lockVersion.value = patched.lock_version
      board.value = patched
    }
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
      try {
        const latest: FreeCanvasBoard = await freeCanvasApi.getBoard(boardId)
        if (board.value?.id !== boardId) return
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

const { undo, redo, replay, replaceEdges, changeGeometry, addFragment, removeFragment, clearHistory } = useCanvasHistory(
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

/** 右键节点 → 自由标签弹层（目标节点未必处于选中态）。 */
function onNodeContextMenu(ev: NodeMouseEvent) {
  if (guardMobile()) return
  ev.event.preventDefault()
  const selected = getSelectedNodes.value.map(n => n.id)
  openLabels(ev.event as MouseEvent, selected.includes(ev.node.id) ? selected : [ev.node.id])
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

/* ── 空白区右键菜单（m04506-⑤）：素材库 / 新建生成节点 / 便签，按鼠标位置落节点 ── */

const paneMenu = reactive({ open: false, x: 0, y: 0, flow: { x: 0, y: 0 } })

function onPaneContextMenu(ev: MouseEvent) {
  if (guardMobile()) return
  ev.preventDefault()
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

/** 尾帧图（m05771-1）：后端截帧 → 新图片资源 + 新 content 节点，乐观插入（id 由后端回填）。 */
const tailRunning = ref<string | null>(null)

async function extractTailFrameFromCanvas(nodeId: string) {
  if (guardMobile() || !board.value || tailRunning.value) return
  const n = (flowNodes.value as any[]).find((x) => x.id === nodeId)
  if (!n?.data || n.data.canvas.kind !== 'content') return
  const payload = n.data.canvas.payload || {}
  if (String(payload.media_type || '') !== 'video' || !payload.resource_id) {
    loadError.value = '只有视频内容节点可以截取尾帧'
    return
  }
  const generation = loadGeneration
  const boardId = board.value.id
  tailRunning.value = nodeId
  try {
    if (!await finishEditing() || generation !== loadGeneration) return
    const persistedId = persistedNodeId(nodeId)
    if (persistedId <= 0) return
    const res = await freeCanvasApi.extractTailFrame(boardId, persistedId)
    if (generation !== loadGeneration) return
    if (!flowNodes.value.some((x) => persistedNodeId(x.id) === res.node.id)) {
      flowNodes.value = [...(flowNodes.value as FlowNode<CanvasNodeData>[]), nodeToFlow(res.node)]
    }
    if (res.created && board.value && res.base_version != null && res.lock_version != null) {
      const nodes = board.value.nodes.filter(n => n.id !== res.node.id)
      acceptBoardRevision(res.base_version, { ...board.value, lock_version: res.lock_version, nodes: [...nodes, res.node] })
    }
  } catch (e: any) {
    if (generation === loadGeneration) loadError.value = e?.response?.data?.message || e?.message || '尾帧截取失败'
  } finally {
    if (tailRunning.value === nodeId) tailRunning.value = null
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
  if (!board.value || !nodeIdStrings.length || runRunning.value) return
  const runBoardId = board.value.id
  const generation = loadGeneration
  runRunning.value = true
  try {
    if (!await finishEditing() || generation !== loadGeneration) return
    const ids = nodeIdStrings.map(persistedNodeId).filter(id => id > 0)
    const res = await freeCanvasApi.run(runBoardId, ids, lockVersion.value)
    if (generation !== loadGeneration || !board.value) return
    const confirmed = new Map<number, Record<string, any>>()
    for (const result of res.results || []) {
      const node = flowNodes.value.find(n => persistedNodeId(n.id) === result.node_id)
      if (!node?.data) continue
      const run = result.run || { status: 'DRAFT', error: result.error || '未入队' }
      // A very fast task can deliver its terminal receipt before the POST returns.
      const current = node.data.canvas.payload.run
      if (current?.task_id === run.task_id && current?.status === 'SUCCESS' && run.status !== 'SUCCESS') continue
      node.data.canvas.payload.run = run
      if (result.run) confirmed.set(result.node_id, run)
    }
    const base = board.value
    acceptBoardRevision(res.base_version, {
      ...base, lock_version: res.lock_version,
      nodes: base.nodes.map(n => confirmed.has(n.id) ? { ...n, payload: { ...n.payload, run: confirmed.get(n.id) } } : n),
    })
  } catch (e: any) {
    if (generation === loadGeneration && e?.response?.status === 409) {
      await reloadBoard()
      if (board.value?.id === runBoardId && saveState.value === 'saved') loadError.value = '画布已同步，请确认输入后再次运行。'
    } else if (generation === loadGeneration) {
      loadError.value = e?.response?.data?.message || e?.message || 'Run 提交失败'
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
  if (!pickerTarget) return
  const targetId = pickerTarget
  pickerTarget = ''
  canvasApi.updatePayload(targetId, { workflow_version_id: versionId, workflow_name: meta.name, workflow_version_no: meta.versionNo || null, workflow_id: meta.workflowId, params: {} })
  // 默认值预填（与生成页 workflowDefaults 同口径：seed 随机、spec.default 直接写入、媒体键跳过）。
  // 后端 run_nodes 也会按 schema 补默认；这里预填是为了让节点参数面板 Run 前就能看到将要提交的值。
  try {
    const detail = await workflowApi.getVersionDetail(meta.workflowId, versionId)
    const schema = (detail?.param_schema || []) as Array<Record<string, any>>
    const defaults: Record<string, any> = {}
    for (const spec of schema) {
      const key = String(spec.key || '')
      const kind = String(spec.type || '')
      if (!key || ['image', 'video', 'audio', 'seed'].includes(kind) || key === 'prompt') continue
      if (spec.default === null || spec.default === undefined || spec.default === '') continue
      if (['text', 'textarea'].includes(kind) && !String(spec.default).trim()) continue
      defaults[key] = spec.default
    }
    if (Object.keys(defaults).length) {
      const n = (flowNodes.value as any[]).find((x) => x.id === targetId)
      const existing = (n?.data?.canvas?.payload?.params as Record<string, any>) || {}
      canvasApi.updatePayload(targetId, { params: { ...defaults, ...existing } }, { silent: true })
    }
  } catch {
    /* 默认值拉取失败不阻断绑定；run_nodes 后端兜底 */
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

/* ── VC-F3b 移动端只读 ─────────────────────────────────── */

const isMobileReadonly = ref(
  /Android|iPhone|iPad|iPod|Mobile/i.test(navigator.userAgent) ||
    (navigator.maxTouchPoints > 1 && Math.min(window.screen.width, window.screen.height) < 768),
)
const mobileHint = ref('')

function guardMobile(): boolean {
  if (isMobileReadonly.value) {
    mobileHint.value = '移动端仅支持查看：画布浏览/缩放/漫游，编辑请在桌面端进行'
    return true
  }
  return false
}


const nodeTypes = { content: ContentNode, generator: GeneratorNode, note: NoteNode }
</script>

<template>
  <div ref="canvasRoot" class="fc v2-theme">
    <header class="bar">
      <button class="back" type="button" :title="route.params.projectId ? '返回短剧项目' : '返回系统概览'" @click="route.params.projectId ? router.push({ name: 'v2-drama-projects' }) : router.push({ name: 'v2-home' })">‹ 返回</button>
      <div class="switch" @click.stop>
        <button class="cur" type="button" :disabled="isMobileReadonly && !boards.length" @click="boardMenuOpen = !boardMenuOpen">
          {{ board?.title || '自由画布' }} ▾
        </button>
        <div v-if="boardMenuOpen" class="menu" @mousedown.stop>
          <button
            v-for="b in boards"
            :key="b.id"
            type="button"
            :class="{ on: board?.id === b.id }"
            @click="onBoardMenuPick(b.id)"
          >
            {{ b.title }}
          </button>
          <button v-if="!isMobileReadonly" type="button" class="new" @click="onBoardCreate">＋ 新建画布</button>
        </div>
      </div>
      <div v-if="!isMobileReadonly" class="edge-history" role="group" aria-label="连线历史">
        <button type="button" aria-label="撤销画布操作" :title="undo ? '撤销：' + undo.edit.label : '撤销画布操作'" :disabled="!undo || loading" @click="replay('undo')">↶ 撤销</button>
        <button type="button" aria-label="重做画布操作" :title="redo ? '重做：' + redo.edit.label : '重做画布操作'" :disabled="!redo || loading" @click="replay('redo')">↷ 重做</button>
      </div>
      <CanvasNodeSearch v-if="board && !loading" :key="board.id" :flow-id="FLOW_ID" :labels="labels"
        :disabled="pickerOpen || !!assetPicker || showDrafts || labelPop.open || boardMenuOpen || paneMenu.open" />
      <div v-if="!isMobileReadonly" class="meta" role="status">
        {{ saveLabel }}<span v-if="draftSaved && saveState !== 'saved'"> · 草稿已保存在本机</span>
        <button v-if="saveState === 'error'" type="button" @click="retryPending">重试保存</button>
        <button v-if="conflicts.length || otherDrafts.length" type="button" @click="showDrafts = true">{{ conflicts.length ? '处理冲突' : '其他页面草稿' }}</button>
      </div>
      <button class="reload" type="button" :disabled="loading || refreshing" title="重新加载整块画布" @click="reloadBoard">
        {{ refreshing ? '⟳ 加载中…' : '⟳ 重载画布' }}
      </button>
    </header>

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
        :default-viewport="{ x: viewport.x, y: viewport.y, zoom: viewport.zoom }"
        :fit-view-on-init="!board.viewport && board.nodes.length > 0"
        :min-zoom="0.2"
        :max-zoom="2"
        :connect-on-click="false"
        :nodes-draggable="!isMobileReadonly"
        :nodes-connectable="!isMobileReadonly"
        :disable-keyboard-a11y="isMobileReadonly"
        :delete-key-code="null"
        :selection-key-code="boxSelect ? true : 'Shift'"
        :pan-on-drag="boxSelect ? [1] : true"
        @node-context-menu="onNodeContextMenu"
        @pane-context-menu="onPaneContextMenu"
        @dragover.prevent
        @drop.prevent
      >
        <Background :gap="24" color="#4a5257" />
        <MiniMap pannable zoomable position="bottom-left" />
        <Controls position="bottom-right" :show-interactive="!isMobileReadonly" />
      </VueFlow>

      <div v-if="!loading && selectedEdges.length && !isMobileReadonly" class="edge-selection">
        <span :title="edgeDetails">{{ selectedEdges.length === 1 ? edgeDetails : '已选 ' + selectedEdges.length + ' 条连线' }}</span>
        <button type="button" title="断开所选连线（Delete）" @click="disconnectSelection">断开连线</button>
      </div>
      <div v-if="mobileHint" class="hint-strip">{{ mobileHint }}</div>

      <div v-if="!loading && board" class="dock" :class="{ ro: isMobileReadonly }">
        <template v-if="!isMobileReadonly">
          <button type="button" :aria-pressed="boxSelect" title="切换框选；也可按住 Shift 拖动空白处" @click="boxSelect = !boxSelect">框选</button>
          <button type="button" @click="assetPicker = { mode: 'insert' }">🗀 素材库</button>
          <button type="button" @click="createNode('generator', {}, viewportCenter())">✦ 新建生成节点</button>
          <button type="button" @click="createNode('note', { text: '' }, viewportCenter())">✎ 便签</button>
        </template>
        <span v-else class="ro-badge">移动端只读</span>
      </div>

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

      <RunBar
        v-if="!isMobileReadonly && !loading && board"
        :selected-count="getSelectedNodes.length"
        :layout-reason="layoutReason"
        :generator-count="selectedGenerators.length"
        :running="runRunning"
        :copy-notice="copyNotice"
        @run="runSelection"
        @labels="openLabels"
        @align="alignSelection"
        @duplicate="duplicateSelection()"
        @copy="copySelection"
        @remove="deleteSelection"
        @clear="removeSelectedElements()"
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
        :open="pickerOpen"
        :current-version-id="pickerCurrentVersion"
        @close="pickerOpen = false"
        @pick="onWorkflowPick"
      />
      <AssetPicker
        :open="!!assetPicker"
        :multiple="assetPicker?.mode === 'insert'"
        @select="onLibraryPick"
        @close="assetPicker = null"
      />
    </div>

    <input ref="uploadInput" type="file" accept="image/*,video/*,audio/*" multiple class="upload-hidden" @change="onUploadPick" />
  </div>
</template>

<style scoped>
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
  position: absolute;
  z-index: 60;
  top: calc(100% + 6px);
  left: 0;
  min-width: 200px;
  display: grid;
  padding: 6px;
  background: var(--ws-surface-strong);
  border: 1px solid var(--ws-border-strong);
  border-radius: 10px;
  box-shadow: 0 16px 44px rgba(0, 0, 0, 0.5);
}
.menu button {
  padding: 7px 10px;
  text-align: left;
  color: var(--ws-text);
  font-size: 12px;
  cursor: pointer;
  background: transparent;
  border: 0;
  border-radius: 7px;
}
.menu button:hover {
  background: var(--ws-selected);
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
.upload-hidden {
  display: none;
}

/* ── vue-flow dark 主题适配（三包 css 默认白底，需覆盖） ── */
.fc :deep(.vue-flow__node.fc-dim) {
  opacity: 0.16;
  filter: grayscale(0.8);
  transition: opacity 0.25s ease;
}
.fc :deep(.vue-flow__node) {
  transition: opacity 0.25s ease;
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
</style>
