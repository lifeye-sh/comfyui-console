<script setup lang="ts">
// 自由画布主视图（RFC §13）：画布=第一事实源；节点 content/generator/note；连线即数据流；无门禁无审批。
// 顶栏仅 ‹ 返回 + 画布切换 + 标题 + 保存状态；底部入口浮条（上传图片/素材库/新建生成节点/便签）。
import { computed, inject, nextTick, onBeforeUnmount, onMounted, provide, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { VueFlow, useVueFlow, type Connection, type Edge as FlowEdge, type Node as FlowNode, type NodeMouseEvent, type GraphNode } from '@vue-flow/core'
import '@vue-flow/core/dist/style.css'
import '@vue-flow/minimap/dist/style.css'
import '@vue-flow/controls/dist/style.css'
import '@vue-flow/node-resizer/dist/style.css'
import { Background } from '@vue-flow/background'
import { MiniMap } from '@vue-flow/minimap'
import { Controls } from '@vue-flow/controls'
import { freeCanvasApi, resourceApi, taskApi, workflowApi, type FreeCanvasBoard, type FreeCanvasBoardSummary } from '@/api/modules'
import type { ResourceItem } from '@/v2/features/assets/model'
import { onWsEvent } from '@/ws/client'
import { CANVAS_API_KEY, type CanvasApi, type CanvasNodeData, type CanvasKind } from './context'
import AssetPicker from '@/v2/components/AssetPicker.vue'
import ContentNode from './ContentNode.vue'
import GeneratorNode from './GeneratorNode.vue'
import NoteNode from './NoteNode.vue'
import LabelPopover from './LabelPopover.vue'
import RunBar from './RunBar.vue'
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

const flowNodes = ref<FlowNode<CanvasNodeData>[]>([])
const flowEdges = ref<FlowEdge[]>([])
const selectedIds = ref<Set<string>>(new Set())

const viewport = reactive({ x: 0, y: 0, zoom: 1 })
const FLOW_ID = 'free-canvas-flow'
const {
  onConnect,
  onNodeDragStop,
  onPaneClick,
  onMoveEnd,
  onNodeClick: onFlowNodeClick,
  onNodeContextMenu: onFlowNodeContextMenu,
  onSelectionEnd,
  fitView,
  getSelectedNodes,
  addSelectedNodes,
  removeSelectedNodes,
} = useVueFlow(FLOW_ID)

/* ── API 注入（子组件 ↔ 主视图契约） ─────────────────────── */

const pickerOpen = ref(false)
const pickerCurrentVersion = ref<number | null>(null)
let pickerTarget = ''

const canvasApi: CanvasApi = {
  labels: computed(() => labels.value).value,
  updatePayload(nodeId, patch, opts) {
    const n = flowNodes.value.find((x) => x.id === nodeId)
    if (!n) return
    const canvas = (n.data as CanvasNodeData).canvas
    canvas.payload = { ...canvas.payload, ...patch }
    // silent 仅表示不打断输入焦点的轻量保存；非 silent（工作流绑定等）也走同一防抖管道。
    queueNodeForSave(n)
    scheduleSave()
  },
  setNodeLabels(nodeId, labelIds) {
    const n = flowNodes.value.find((x) => x.id === nodeId)
    if (!n) return
    ;(n.data as CanvasNodeData).canvas.label_ids = [...labelIds]
    queueNodeForSave(n)
    scheduleSave()
  },
  openWorkflowPicker(nodeId) {
    const n = flowNodes.value.find((x) => x.id === nodeId)
    if (!n) return
    pickerTarget = nodeId
    pickerCurrentVersion.value = (n.data as CanvasNodeData).canvas.payload?.workflow_version_id ?? null
    pickerOpen.value = true
  },
  /** 素材库重选（m04506-⑥）：记住目标节点，选中后替换其 resource 而非新建。 */
  openAssetPicker(nodeId) {
    if (!flowNodes.value.find((x) => x.id === nodeId)) return
    relinkTargetId.value = nodeId
    assetPickerOpen.value = true
  },
  async runNode(nodeId) {
    await runFromCanvas([nodeId])
  },
  extractTailFrame(nodeId) {
    return extractTailFrameFromCanvas(nodeId)
  },
  removeNode(nodeId) {
    // 乐观移除：真实 id 立即从画布消失；临时 id 未回填前也只标记 delta（回填后自动生效）
    const list: any[] = (flowNodes.value as any[]).filter((n) => n.id !== nodeId)
    flowNodes.value = list as any
    selectedIds.value.delete(nodeId)
    applyDelta({ remove_node_ids: [nodeId] })
  },
}
provide(CANVAS_API_KEY, canvasApi)

/* ── 加载 ──────────────────────────────────────────────── */

async function load() {
  loading.value = true
  loadError.value = ''
  try {
    if (!projectId.value) {
      // 独立入口首载（无 projectId）：拿当前用户的默认画布项目（后端自动建"个人画布"项目）
      const proj = await freeCanvasApi.ensureProject()
      persistedProjectId.value = Number(proj.id)
    }
    if (!boards.value.length) boards.value = await freeCanvasApi.listBoards(projectId.value)
    labels.value = await freeCanvasApi.listLabels(projectId.value)
    let target = routeBoardId.value ?? boards.value[0]?.id ?? null
    if (!target) {
      const created = await freeCanvasApi.createBoard(projectId.value, { title: '画布 1' })
      boards.value = [created as unknown as FreeCanvasBoardSummary, ...boards.value]
      target = created.id
    }
    if (target !== routeBoardId.value) {
      router.replace({ name: 'v2-free-canvas', params: { boardId: String(target) } })
      return // watch routeBoardId 会再触发 load
    }
    const got = await freeCanvasApi.getBoard(target)
    board.value = got
    lockVersion.value = got.lock_version
    viewport.x = got.viewport?.x ?? 0
    viewport.y = got.viewport?.y ?? 0
    viewport.zoom = got.viewport?.zoom ?? 1
    const remoteNodes = got.nodes || []
    const realKeys = new Set(remoteNodes.map((n: any) => `${(n.payload || {}).run_task_id || ''}:${(n.payload || {}).resource_id || ''}`))
    // 本地占位产物节点（m05771-2 增量合并产物用的临时 id）：与远端真实节点同键则丢弃，避免重复
    const keptPlaceholders = (flowNodes.value as any[]).filter((n) => {
      const pid = String(n.id)
      // 占位产物节点：id 形如 n-<taskId>-<rid> 且 payload 带 run_task_id
      if (!/^n-\d+-\d+$/.test(pid)) return true
      const p = n.data?.canvas?.payload || {}
      if (!p.run_task_id) return true
      const key = `${p.run_task_id || ''}:${p.resource_id || ''}`
      return !realKeys.has(key)
    })
    flowNodes.value = [...keptPlaceholders, ...remoteNodes.map(nodeToFlow)] as any
    flowEdges.value = (got.edges || []).map((e: FreeCanvasBoard['edges'][number]) => ({
      id: String(e.id),
      source: String(e.from_node_id),
      target: String(e.to_node_id),
      sourceHandle: e.from_port || 'out',
      targetHandle: e.to_port || 'in',
    }))
    await nextTick()
    fitView({ padding: 0.2, maxZoom: 1.1 })
  } catch (e: any) {
    loadError.value = e?.response?.data?.message || e?.message || '画布加载失败'
  } finally {
    loading.value = false
  }
}

function nodeToFlow(n: FreeCanvasBoard['nodes'][number], overrideId?: string): FlowNode<CanvasNodeData> {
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
    id: overrideId || String(n.id),
    type: canvas.kind,
    position: { x: n.pos_x, y: n.pos_y },
    ...(Object.keys(style).length ? { style } : {}),
    data: { canvas: { kind: canvas.kind, payload: canvas.payload || {}, label_ids: canvas.label_ids || [] } },
  }
}

watch(routeBoardId, (id) => { if (id) void load() })
onMounted(() => { void load() })

/** 整画布重载（m05309-4）：产物/状态显示异常时的兜底——后端按任务真实状态重建节点 payload。 */
const refreshing = ref(false)
async function reloadBoard() {
  if (refreshing.value) return
  refreshing.value = true
  try {
    await flushSave()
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
const pendingDelta = reactive({
  upsert_nodes: [] as any[],
  remove_node_ids: [] as (number | string)[],
  upsert_edges: [] as any[],
  remove_edge_ids: [] as (number | string)[],
})

function scheduleSave() {
  saveState.value = 'dirty'
  if (saveTimer) window.clearTimeout(saveTimer)
  saveTimer = window.setTimeout(() => {
    saveTimer = null
    saveFlight = saveFlight.then(() => flushSave())
  }, 800)
}

/** delta 与 patchBoard 共用串行队列：锁版以最后完成的请求为准，避免并发互踩。 */
async function withSaveLock(fn: () => Promise<void>) {
  saveFlight = saveFlight.then(fn).catch(() => {})
  await saveFlight
}

function nodeToUpsert(n: FlowNode, id: number | null = Number(n.id)): Record<string, any> {
  const canvas = (n.data as CanvasNodeData).canvas
  // 手动尺寸（m04312-2）优先 payload.width/height（onResizeEnd 期间 NodeResizer 只改节点 style，
  // n.width 可能尚未同步）；节点字段回退。
  const mw = Number(canvas.payload?.width) || Number(n.width) || 0
  const mh = Number(canvas.payload?.height) || Number(n.height) || 0
  return {
    id,
    kind: canvas.kind,
    pos_x: n.position?.x ?? 0,
    pos_y: n.position?.y ?? 0,
    ...(mw ? { width: mw } : {}),
    ...(mh ? { height: mh } : {}),
    payload: canvas.payload,
    label_ids: canvas.label_ids,
  }
}

function applyDelta(patch: Partial<typeof pendingDelta>) {
  if (patch.upsert_nodes?.length) pendingDelta.upsert_nodes.push(...patch.upsert_nodes)
  if (patch.remove_node_ids?.length) pendingDelta.remove_node_ids.push(...patch.remove_node_ids)
  if (patch.upsert_edges?.length) pendingDelta.upsert_edges.push(...patch.upsert_edges)
  if (patch.remove_edge_ids?.length) pendingDelta.remove_edge_ids.push(...patch.remove_edge_ids)
  scheduleSave()
}

/** 把节点并入（替换）pendingDelta.upsert_nodes：delta 同节点后提交者为准。 */
function queueNodeForSave(n: FlowNode) {
  if (String(n.id).startsWith('n-')) return // 占位产物节点（m05771-2 增量合并）：无真实 id，不入保存管线
  const list = pendingDelta.upsert_nodes
  const idx: number = list.findIndex((item: any) => item.id !== null && Number(item.id) === Number(n.id))
  const upsert = nodeToUpsert(n)
  if (idx >= 0) list[idx] = upsert
  else list.push(upsert)
}

async function flushSave() {
  if (saveTimer) { window.clearTimeout(saveTimer); saveTimer = null }
  if (!board.value) return
  const hasChanges =
    pendingDelta.upsert_nodes.length || pendingDelta.remove_node_ids.length || pendingDelta.upsert_edges.length || pendingDelta.remove_edge_ids.length
  const wantsViewport = viewportDirty
  if (!hasChanges && !wantsViewport) return

  // 先快照并清空：保存期间新到的改动会另起下一次 flush（saveFlight 串行），不会丢
  const snapshot = {
    upsert_nodes: [...pendingDelta.upsert_nodes],
    remove_node_ids: [...new Set(pendingDelta.remove_node_ids.map(Number).filter((x) => Number.isFinite(x)))],
    upsert_edges: [...pendingDelta.upsert_edges],
    remove_edge_ids: [...new Set(pendingDelta.remove_edge_ids.map(Number).filter((x) => Number.isFinite(x)))],
  }
  pendingDelta.upsert_nodes = []
  pendingDelta.remove_node_ids = []
  pendingDelta.upsert_edges = []
  pendingDelta.remove_edge_ids = []
  viewportDirty = false
  saveState.value = 'saving'
  try {
    if (hasChanges) {
      // 全部条目被过滤（如边端点未回填）时也要发一次空 delta 取 lock_version 对齐
      const res = await freeCanvasApi.delta(board.value.id, {
        lock_version: lockVersion.value,
        upsert_nodes: snapshot.upsert_nodes.map((n: any) => ({
          ...n,
          id: typeof n.id === 'number' && Number.isFinite(n.id) && n.id > 0 ? n.id : null,
        })),
        remove_node_ids: snapshot.remove_node_ids,
        upsert_edges: (snapshot.upsert_edges as any[])
          // 端点还是临时 id（未回填/未保存）→ 丢弃该连线，下次 flush 再报（避免整批 422 死循环）
          .map((e) => ({ ...e, from_node_id: Number(e.from_node_id), to_node_id: Number(e.to_node_id) }))
          .filter((e) => Number.isFinite(e.from_node_id) && e.from_node_id > 0 && Number.isFinite(e.to_node_id) && e.to_node_id > 0)
          .map((e) => ({
            id: typeof e.id === 'number' ? e.id : null,
            from_node_id: e.from_node_id,
            from_port: e.from_port || 'out',
            to_node_id: e.to_node_id,
            to_port: e.to_port || 'in',
          })),
        remove_edge_ids: snapshot.remove_edge_ids,
      })
      lockVersion.value = res.lock_version
      // 临时 id → 后端真实 id 回填：新建节点按 pos 唯一匹配（spawn 坐标步进不重复）
      const knownIds = new Set<number>(flowNodes.value.map((n: any) => Number(n.id)))
      const remoteByPos = new Map<string, FreeCanvasBoard['nodes'][number]>((res.nodes || []).map((rn: any) => [`${rn.pos_x}:${rn.pos_y}`, rn]))
      for (const item of snapshot.upsert_nodes as any[]) {
        if (item.id !== null || !item.__tempId) continue
        const remote = remoteByPos.get(`${item.pos_x}:${item.pos_y}`)
        if (!remote || knownIds.has(remote.id) || !remote.id) continue
        remapNodeId(item.__tempId, String(remote.id))
      }
    }
    if (wantsViewport) {
      const patched = await freeCanvasApi.patchBoard(board.value.id, { viewport: { ...viewport } })
      lockVersion.value = patched.lock_version
    }
    saveState.value = saveTimer ? 'dirty' : 'saved'
  } catch (e: any) {
    if (e?.response?.status === 409) {
      saveState.value = 'conflict'
      window.setTimeout(() => void load(), 900)
    } else {
      saveState.value = 'error'
      loadError.value = e?.response?.data?.message || e?.message || '保存失败'
      // 失败改动放回队列等待下次 flush 重试
      if (hasChanges) applyDelta(snapshot)
      if (wantsViewport) viewportDirty = true
    }
  }
}

/** 把临时节点 id 替换为后端真实 id（新对象替换，含 edges/selection/modal 引用）。 */
function remapNodeId(tempId: string, realId: string) {
  if (!tempId || tempId === realId) return
  // 逐节点浅拷贝重建（直接对 vue-flow 泛型 ref 赋值触发 TS2589，先落 any 局部再断言赋值）
  const nextNodes: any[] = (flowNodes.value as any[]).map((n) => (n.id === tempId ? { ...n, id: realId } : { ...n }))
  flowNodes.value = nextNodes as any
  // 逐边浅拷贝重建（vue-flow 泛型迭代触发 TS2589，整体 any 后再回赋）
  const nextEdges: any[] = (flowEdges.value as any[])
    .filter((e: any) => e.source !== tempId || e.target !== tempId)
    .map((e: any) => ({
      ...e,
      source: e.source === tempId ? realId : e.source,
      target: e.target === tempId ? realId : e.target,
    }))
  flowEdges.value = nextEdges as any
  if (selectedIds.value.has(tempId)) {
    const next = new Set(selectedIds.value)
    next.delete(tempId)
    next.add(realId)
    selectedIds.value = next
  }
  if (pickerTarget === tempId) pickerTarget = realId
  if (labelTargetId.value === tempId) labelTargetId.value = realId
}

onBeforeUnmount(() => {
  if (saveTimer) window.clearTimeout(saveTimer)
  void flushSave()
})

/* ── 画布交互：连线 / 拖动 / 视口 / 选择 ─────────────────── */

onConnect((c: Connection) => {
  flowEdges.value = [
    ...flowEdges.value.filter((e) => !(e.source === c.source && e.target === c.target)),
    { id: `e${c.source}-${c.target}`, source: String(c.source), target: String(c.target), sourceHandle: c.sourceHandle || 'out', targetHandle: c.targetHandle || 'in' },
  ]
  applyDelta({
    upsert_edges: [
      { id: null, from_node_id: Number(c.source), from_port: c.sourceHandle || 'out', to_node_id: Number(c.target), to_port: c.targetHandle || 'in' },
    ],
  })
})

/** 单击连线删除（m04506-③）：真实 id → delta remove；本地临时 id → 仅本地移除。 */
function onEdgeClick(ev: { edge: { id: string | number; source: string; target: string } }) {
  if (guardMobile()) return
  const edge = ev?.edge
  if (!edge) return
  const numericId = Number(edge.id)
  flowEdges.value = (flowEdges.value as any[]).filter((e: any) => !(e.source === edge.source && e.target === edge.target)) as any
  if (Number.isFinite(numericId) && numericId > 0) {
    applyDelta({ remove_edge_ids: [numericId] })
  } else {
    // 本地临时边（`e{src}-{tgt}`）：可能已随 onConnect 入队 upsert —— 下一次 flush 之前无法撤回；
    // 直接等 flush 完成后 load() 对齐（后端 upsert 幂等，边已存在）。此处仅本地移除即可。
    scheduleSave()
  }
}

onNodeDragStop((ev) => {
  const nodes: GraphNode[] = ev?.nodes || []
  if (nodes.length) applyDelta({ upsert_nodes: nodes.map((n) => nodeToUpsert(n as unknown as FlowNode)) })
})

onMoveEnd((ev) => {
  const t = (ev as any)?.flowTransform
  if (t) { viewport.x = t.x; viewport.y = t.y; viewport.zoom = t.zoom }
  viewportDirty = true
  scheduleSave()
})

/** 单击节点=单选（Ctrl/Meta 切换多选），并同步 vue-flow 内建 selection（框选语义一致）。 */
function onNodeClick(ev: NodeMouseEvent) {
  const id = String(ev.node.id)
  const native = ev.event as MouseEvent
  const next = new Set<string>()
  if (native && (native.ctrlKey || native.metaKey) && selectedIds.value.has(id)) {
    for (const x of selectedIds.value) if (x !== id) next.add(x)
    removeSelectedNodes([ev.node])
  } else if (native && (native.ctrlKey || native.metaKey)) {
    for (const x of selectedIds.value) next.add(x)
    next.add(id)
    addSelectedNodes([ev.node])
  } else {
    next.add(id)
    addSelectedNodes([ev.node])
  }
  selectedIds.value = next
  positionRunBarAt(ev.node)
}

/** Shift 框选松开 → 同步 selectedIds（vue-flow 已应用内建 selection）。 */
onSelectionEnd(() => {
  const sel = (getSelectedNodes.value || []) as GraphNode[]
  selectedIds.value = new Set(sel.map((n) => String(n.id)))
  if (sel.length) positionRunBarAt(sel[0])
})

/** 右键节点 → 自由标签弹层（目标节点未必处于选中态）。 */
function onNodeContextMenu(ev: NodeMouseEvent) {
  if (guardMobile()) return
  ev.event.preventDefault()
  openLabels(ev.event as MouseEvent, ev.node as unknown as FlowNode<CanvasNodeData>)
}

function positionRunBarAt(node: GraphNode) {
  runBar.x = Math.min(window.innerWidth - 380, Math.max(12, (node.computedPosition?.x ?? node.position.x) * viewport.zoom + viewport.x + 320))
  runBar.y = Math.min(window.innerHeight - 70, Math.max(12, (node.computedPosition?.y ?? node.position.y) * viewport.zoom + viewport.y + 8))
}

onPaneClick(() => {
  selectedIds.value = new Set()
})

/* ── 空画布入口：上传图片 / 素材库 / 生成节点 / 便签 ────── */

const assetPickerOpen = ref(false)
/** 重选素材目标节点（openAssetPicker 设置；onLibraryPick 消费后清空）。 */
const relinkTargetId = ref('')
const uploadInput = ref<HTMLInputElement | null>(null)

// 上传入口已并入「素材库」选择器（AssetPicker 内置上传），画布 dock 不再单独暴露文件按钮；
// triggerUpload/onUploadPick 保留备用（不引用不报错：tsconfig 未开 noUnusedLocals）。
const spawnPos = reactive({ x: 120, y: 120 })
let spawnStep = 0

function nextSpawn() {
  const n = { x: 120 + (spawnStep % 4) * 250, y: 120 + Math.floor(spawnStep / 4) * 220 }
  spawnStep += 1
  return n
}

/** 视口中心（m04506-④）：新建节点落当前可见画布中心（随缩放/漫游跟随）。 */
function viewportCenter() {
  const w = Math.max(480, window.innerWidth - 0)
  const h = Math.max(360, window.innerHeight - 48)
  const cx = (w / 2 - viewport.x) / viewport.zoom
  const cy = (h / 2 - viewport.y) / viewport.zoom
  // 步进偏移避免连开重叠
  const off = (spawnStep % 5) * 24
  spawnStep += 1
  return { x: Math.round(cx - 100 + off), y: Math.round(cy - 90 + off) }
}

async function createNode(kind: CanvasKind, payload: Record<string, any>, at?: { x: number; y: number }) {
  if (guardMobile()) return
  const pos = at || nextSpawn()
  const tempId = `n-${Date.now()}-${spawnStep}`
  const node: FlowNode<CanvasNodeData> = {
    id: tempId,
    type: kind,
    position: pos,
    data: { canvas: { kind, payload, label_ids: [] } },
  }
  const nextList: any[] = [...(flowNodes.value as any[]), node as any]
  flowNodes.value = nextList as any
  applyDelta({ upsert_nodes: [{ __tempId: tempId, id: null, kind, pos_x: pos.x, pos_y: pos.y, payload, label_ids: [] }] })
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
  assetPickerOpen.value = false
  if (relinkTargetId.value) {
    // 重选素材（m04506-⑥）：替换目标节点 resource，不新建；首个选中生效后清目标
    const targetId = relinkTargetId.value
    relinkTargetId.value = ''
    const it = items[0]
    if (it) {
      const n = (flowNodes.value as any[]).find((x) => x.id === targetId)
      if (n?.data) {
        n.data.canvas.payload = { ...n.data.canvas.payload, resource_id: it.id, media_type: it.media_type, source: 'library' }
        queueNodeForSave(n)
        scheduleSave()
      } else {
        canvasApi.updatePayload(targetId, { resource_id: it.id, media_type: it.media_type, source: 'library' })
      }
      flowNodes.value = [...(flowNodes.value as any[])] as any
    }
    return
  }
  const at = pendingSpawnAt.value
  pendingSpawnAt.value = null
  for (const it of items) {
    void createNode('content', { resource_id: it.id, source: 'library', media_type: it.media_type }, at || undefined)
  }
}

/* ── 空白区右键菜单（m04506-⑤）：素材库 / 新建生成节点 / 便签，按鼠标位置落节点 ── */

const paneMenu = reactive({ open: false, x: 0, y: 0, flow: { x: 0, y: 0 } })
const { screenToFlowCoordinate } = useVueFlow(FLOW_ID)

function onPaneContextMenu(ev: MouseEvent) {
  if (guardMobile()) return
  ev.preventDefault()
  const flow = screenToFlowCoordinate({ x: ev.clientX, y: ev.clientY })
  paneMenu.x = Math.min(ev.clientX, window.innerWidth - 190)
  paneMenu.y = Math.min(ev.clientY, window.innerHeight - 140)
  paneMenu.flow = { x: Math.round(flow.x), y: Math.round(flow.y) }
  paneMenu.open = true
}

function closePaneMenu() {
  paneMenu.open = false
}

function paneMenuPick(kind: 'library' | 'generator' | 'note') {
  const at = { ...paneMenu.flow }
  closePaneMenu()
  if (kind === 'library') {
    pendingSpawnAt.value = at
    assetPickerOpen.value = true
  } else if (kind === 'generator') {
    void createNode('generator', {}, at)
  } else {
    void createNode('note', { text: '' }, at)
  }
}

/** 素材库从右键进入时：选中后在该位置落节点（onLibraryPick 消费）。 */
const pendingSpawnAt = ref<{ x: number; y: number } | null>(null)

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
  tailRunning.value = nodeId
  try {
    const res = await freeCanvasApi.extractTailFrame(board.value.id, nodeId)
    if (typeof res?.created !== 'boolean' || res.created) {
      // 新建：插入真实 id 的节点（同后端 node_out 全字段）
      const rn = res.node
      flowNodes.value = [...(flowNodes.value as any[]), nodeToFlow(rn) as any] as any
      lockVersion.value = await ensureLockAlignment()
    } else {
      // 幂等复用：后端返回已存在的尾帧节点（可能此前已生成过）——若画布里没有则也插入
      const exists = (flowNodes.value as any[]).some((x) => Number(x.id) === Number(res.node.id))
      if (!exists) flowNodes.value = [...(flowNodes.value as any[]), nodeToFlow(res.node) as any] as any
    }
  } catch (e: any) {
    loadError.value = e?.response?.data?.message || e?.message || '尾帧截取失败'
  } finally {
    tailRunning.value = null
  }
}

/** 尾帧接口自身会 +1 lock_version：与本地对齐（直接取后端 board 概要以免整画布重拉）。 */
async function ensureLockAlignment(): Promise<number> {
  try {
    const boards = await freeCanvasApi.listBoards(projectId.value)
    const hit = boards.find((b: any) => Number(b.id) === Number(board.value?.id))
    return Number(hit?.lock_version) || lockVersion.value
  } catch {
    return lockVersion.value
  }
}

const selectedGenerators = computed<FlowNode<CanvasNodeData>[]>(() => {
  const nodes = flowNodes.value as any[]
  return [...selectedIds.value]
    .map((id) => nodes.find((n) => n.id === id))
    .filter((n: any): n is FlowNode<CanvasNodeData> => !!n && n.data?.canvas.kind === 'generator')
})

const runBar = reactive({ x: 0, y: 0 })

async function runFromCanvas(nodeIdStrings: string[]) {
  if (!board.value || !nodeIdStrings.length) return
  runRunning.value = true
  try {
    // 连线即输入：上游 content 节点 resource_id 合入生成节点 params.source_refs，先落库再提交
    const nodesAny = flowNodes.value as any[]
    const kindById = new Map<string, CanvasKind>(nodesAny.map((n) => [n.id, n.data?.canvas.kind ?? 'content']))
    const resIdByNode = new Map<string, number | null>(
      nodesAny
        .filter((n) => n.data?.canvas.kind === 'content')
        .map((n) => [n.id, Number(n.data?.canvas.payload?.resource_id) || null]),
    )
    const upstreamByGen = new Map<string, number[]>()
    for (const e of flowEdges.value) {
      if (kindById.get(e.source) === 'content' && kindById.get(e.target) === 'generator') {
        const rid = resIdByNode.get(e.source)
        if (rid) upstreamByGen.set(e.target, [...(upstreamByGen.get(e.target) || []), rid])
      }
    }
    let touched = false
    for (const n of nodesAny) {
      if (n.data?.canvas.kind !== 'generator') continue
      const ids = upstreamByGen.get(n.id) || []
      if (!ids.length) continue
      const canvas = n.data.canvas
      const params = { ...((canvas.payload.params as Record<string, any>) || {}) }
      params.source_refs = ids
      canvas.payload = { ...canvas.payload, params }
      queueNodeForSave(n)
      touched = true
    }
    if (touched) flowNodes.value = [...(flowNodes.value as any[])] as any
    await withSaveLock(() => flushSave())
    // 乐观状态：仅标记"已提交"等待响应确认（不写 PENDING 假状态——任务管理里
    // 校验未入队的任务是 DRAFT，画布必须与之一致，避免"画布排队中/任务未入队"错位）。
    for (const id of nodeIdStrings) {
      const n = nodesAny.find((x) => x.id === id && x.data?.canvas.kind === 'generator')
      if (n?.data) n.data.canvas.payload.run = { ...((n.data.canvas.payload.run as Record<string, any>) || {}), status: 'PENDING' }
    }
    flowNodes.value = [...(flowNodes.value as any[])] as any
    const nodeIds = nodeIdStrings.map(Number).filter((x) => Number.isFinite(x))
    const res = await freeCanvasApi.run(board.value.id, nodeIds)
    if (typeof res?.lock_version === 'number') lockVersion.value = res.lock_version
    // 以任务真实状态覆盖乐观值（任务管理同源：submitted=PENDING / invalid=DRAFT+error）
    const results: Array<Record<string, any>> = res?.results || []
    const okIds = new Set(results.filter((r) => r.ok).map((r) => Number(r.node_id)))
    const submitted = Number(res?.submitted || 0)
    for (const id of nodeIds) {
      const n = nodesAny.find((x) => Number(x.id) === id && x.data?.canvas.kind === 'generator')
      if (!n?.data) continue
      const run = { ...((n.data.canvas.payload.run as Record<string, any>) || {}) }
      if (okIds.has(id) && submitted > 0) {
        run.status = 'PENDING' // 任务管理中的真实入队状态
        run.error = null
      } else if (!okIds.has(id)) {
        const reason = results.find((r) => Number(r.node_id) === id)?.error || '未入队'
        run.status = 'DRAFT'
        run.error = reason
      }
      // results 现在带 task_id/status（后端 run_nodes 回写 payload 后同步带出）：
      // 立即回填，WS 事件才能按 task_id 匹配到该节点（m05309-1 状态不同步根因）。
      const entry = results.find((r) => Number(r.node_id) === id)
      if (entry && entry.task_id) {
        run.task_id = Number(entry.task_id)
        run.batch_id = Number(entry.batch_id) || run.batch_id
        if (entry.status) run.status = String(entry.status)
      }
      n.data.canvas.payload.run = run
      queueNodeForSave(n)
    }
    flowNodes.value = [...(flowNodes.value as any[])] as any
    void flushSave()
  } catch (e: any) {
    loadError.value = e?.response?.data?.message || e?.message || 'Run 提交失败'
  } finally {
    runRunning.value = false
    selectedIds.value = new Set()
  }
}

async function runSelection() {
  if (guardMobile()) return
  const ids = selectedGenerators.value.map((n) => n.id)
  await runFromCanvas(ids)
}

/* ── 标签弹层 ───────────────────────────────────────────── */

const labelPop = reactive({ open: false, x: 0, y: 0 })
const labelTargetId = ref<string | null>(null)
const labelActive = ref<number[]>([])

function openLabels(ev: MouseEvent, node?: FlowNode<CanvasNodeData>) {
  if (guardMobile()) return
  const target = node || ((getSelectedNodes.value || [])[0] as unknown as FlowNode<CanvasNodeData> | undefined)
  if (!target) return
  labelTargetId.value = String(target.id)
  labelActive.value = [...((target.data as CanvasNodeData).canvas.label_ids || [])]
  labelPop.x = ev.clientX
  labelPop.y = Math.min(window.innerHeight - 380, ev.clientY)
  labelPop.open = true
}

function onLabelToggle(labelId: number) {
  const next = labelActive.value.includes(labelId) ? labelActive.value.filter((x) => x !== labelId) : [...labelActive.value, labelId]
  labelActive.value = next
  if (labelTargetId.value) canvasApi.setNodeLabels(labelTargetId.value, next)
}

async function onLabelCreate(name: string) {
  if (guardMobile()) return
  try {
    const lb = await freeCanvasApi.createLabel(projectId.value, { name })
    labels.value = [...labels.value, lb]
    onLabelToggle(lb.id)
  } catch (e: any) {
    loadError.value = e?.response?.data?.message || e?.message || '标签创建失败'
  }
}

async function onLabelDelete(labelId: number) {
  if (guardMobile()) return
  try {
    await freeCanvasApi.deleteLabel(projectId.value, labelId)
    labels.value = labels.value.filter((l) => l.id !== labelId)
    for (const n of flowNodes.value) {
      const ids: number[] = n.data?.canvas.label_ids || []
      if (ids.includes(labelId)) canvasApi.setNodeLabels(n.id, ids.filter((x) => x !== labelId))
    }
  } catch (e: any) {
    loadError.value = e?.response?.data?.message || e?.message || '标签删除失败'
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

/* ── WS 回写：状态章/进度 live 更新；completed → 整画布重拉 ── */

let offWs: (() => void) | null = null

function attachWs() {
  offWs = onWsEvent((data: any) => {
    if (!data || !data.task_id) return
    const type = data.type as string
    if (type === 'task.progress') {
      progressByTask[String(data.task_id)] = { progress: data.progress, status: 'RUNNING' }
      syncRunFromWs(String(data.task_id))
    } else if (type === 'task.status') {
      const status = String(data.payload?.status || '')
      if (status) progressByTask[String(data.task_id)] = { status }
      syncRunFromWs(String(data.task_id))
    } else if (type === 'task.completed') {
      // 产物已由后端落节点（_write_outputs，幂等 by run_task_id）。
      // 增量刷新（m05771-2）：不再整画布 load()（多产物连发时反复 unmount+fitView 视口跳动）——
      // 改为对该任务只补产物节点 + 生成节点 run.status 本地对齐；节点已存在则跳过。
      void mergeCompletedOutputs(String(data.task_id))
    } else if (type === 'task.failed') {
      const errTxt = data.payload?.error || data.payload?.message
      // CANCELLED 无独立事件；dispatcher 把取消兜底/恢复丢失都按 "failed" 发，按错误文案区分
      const status = String(errTxt || '').includes('取消') ? 'CANCELLED' : 'FAILED'
      runByTask[String(data.task_id)] = { status, error: errTxt || (status === 'CANCELLED' ? null : '任务失败') }
      syncRunFromWs(String(data.task_id))
    }
  })
}

/** task.completed 增量合并（m05771-2）：按 task_id 拉 outputs，把缺失的产物节点补进画布。
 *  幂等：与后端 _write_outputs 同键（payload.run_task_id）；已存在的产物/生成状态不重复插入。 */
const mergingTasks = new Set<string>()

async function mergeCompletedOutputs(taskId: string) {
  if (mergingTasks.has(taskId)) return
  mergingTasks.add(taskId)
  try {
    const outputs: Array<Record<string, any>> = await taskApi.outputs(Number(taskId))
    let changed = false
    for (const out of outputs) {
      const rid = Number(out.id)
      if (!Number.isFinite(rid)) continue
      const exists = (flowNodes.value as any[]).some(
        (n) => n.data?.canvas.kind === 'content' && Number((n.data.canvas.payload || {}).resource_id) === rid,
      )
      if (exists) continue
      // 找到画布里 run.task_id 匹配的生成节点（产物挂在它右侧；找不到就放画布可视区右上）
      const gen = (flowNodes.value as any[]).find((n) => Number((n.data?.canvas.payload?.run as any)?.task_id) === Number(taskId))
      const sx = Number(gen?.position?.x) || 0
      const sy = Number(gen?.position?.y) || 0
      const sameCol = (flowNodes.value as any[]).filter(
        (n) => Math.abs(Number(n.position?.x) - (sx + 280)) < 1 && n.data?.canvas.kind === 'content',
      )
      const pos = { x: sx + 280, y: sy + sameCol.length * 180 }
      const rn: Record<string, any> = {
        id: 0,
        kind: 'content',
        pos_x: pos.x,
        pos_y: pos.y,
        width: 220,
        height: 180,
        payload: {
          source: 'run_output',
          resource_id: rid,
          media_type: String(out.media_type || 'image'),
          label_ids: [],
          title: '生成产物',
          run_task_id: Number(taskId),
        },
        label_ids: [],
      }
      const placeholderId = `n-${taskId}-${rid}`
      flowNodes.value = [...(flowNodes.value as any[]), nodeToFlow(rn as any, placeholderId) as any] as any
      // 后端已持久化；本地补一条连线（gen→产物）。占位节点不进 delta（无真实 id），
      // 下次整画布 load() 会以真实 id 重建并按 (run_task_id,resource_id) 去重占位节点。
      if (gen) {
        flowEdges.value = [...(flowEdges.value as any[]), { id: `tmp-${taskId}-${rid}`, source: String(gen.id), target: placeholderId, sourceHandle: 'out', targetHandle: 'in' } as any] as any
      }
      changed = true
    }
    // 生成节点 run.status → SUCCESS（runByTask 的 completed 无显式处理，这里对齐）
    runByTask[taskId] = { status: 'SUCCESS' }
    syncRunFromWs(taskId)
    if (changed) flowNodes.value = [...(flowNodes.value as any[])] as any
  } catch {
    // outputs 拉取失败：静默——下一次 load() / 重载画布兜底对齐
  } finally {
    mergingTasks.delete(taskId)
  }
}

const progressByTask: Record<string, { progress?: number; status: string }> = {}
const runByTask: Record<string, { status: string; error?: string }> = {}

function syncRunFromWs(taskId: string) {
  let touched = false
  for (const n of flowNodes.value) {
    if (n.data?.canvas.kind !== 'generator') continue
    const run = n.data.canvas.payload.run as { task_id?: number; status?: string; error?: string } | undefined
    if (run && Number(run.task_id) === Number(taskId)) {
      const upd = runByTask[taskId] || progressByTask[taskId]
      if (upd) {
        n.data.canvas.payload.run = { ...run, ...upd } as Record<string, any>
        touched = true
      }
    }
  }
  if (touched) flowNodes.value = [...(flowNodes.value as any[])] as any
}

onMounted(attachWs)
onBeforeUnmount(() => { offWs?.() })

/* ── 画布切换下拉 ──────────────────────────────────────── */

const boardMenuOpen = ref(false)

async function onBoardMenuPick(id: number) {
  boardMenuOpen.value = false
  if (board.value?.id === id) return
  await flushSave()
  router.push({ name: 'v2-free-canvas', params: { boardId: String(id) } })
}

async function onBoardCreate() {
  if (guardMobile()) return
  boardMenuOpen.value = false
  try {
    const created = await freeCanvasApi.createBoard(projectId.value, { title: `画布 ${boards.value.length + 1}` })
    boards.value = [created as unknown as FreeCanvasBoardSummary, ...boards.value]
    await flushSave()
    router.push({ name: 'v2-free-canvas', params: { boardId: String(created.id) } })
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
      conflict: '冲突·刷新中',
      error: '保存失败',
    })[saveState.value],
)

/* ── VC-F3a 标签筛选（画布 dim 非命中节点） ───────────── */

const labelFilterId = ref<number | null>(null)
const filteredNodeCount = ref(0)

const dimHidden = computed(() => {
  if (labelFilterId.value == null) return null
  const set = new Set<string>()
  for (const n of flowNodes.value as any[]) {
    const ids: number[] = n?.data?.canvas?.label_ids || []
    if (!ids.includes(labelFilterId.value)) set.add(String(n.id))
    else set.delete(String(n.id))
  }
  return set
})

function applyLabelDim() {
  const root = document.querySelector('.vue-flow') as HTMLElement | null
  if (!root) return
  const hidden = dimHidden.value
  let count = 0
  for (const el of Array.from(root.querySelectorAll<HTMLElement>('.vue-flow__node'))) {
    const id = el.getAttribute('data-id')
    if (!id) continue
    if (hidden && hidden.has(id)) {
      el.classList.add('fc-dim')
      count++
    } else el.classList.remove('fc-dim')
  }
  filteredNodeCount.value = count
}

function toggleLabelFilter(labelId: number | null) {
  labelFilterId.value = labelFilterId.value === labelId ? null : labelId
  void nextTick(applyLabelDim)
}

function clearLabelFilter() {
  labelFilterId.value = null
  void nextTick(applyLabelDim)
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

watch([flowNodes, labelFilterId], () => void nextTick(applyLabelDim), { deep: true })

const nodeTypes = { content: ContentNode, generator: GeneratorNode, note: NoteNode }
</script>

<template>
  <div class="fc v2-theme">
    <header class="bar">
      <button class="back" type="button" :title="route.params.projectId ? '返回短剧项目' : '返回系统概览'" @click="route.params.projectId ? router.push({ name: 'v2-drama-projects' }) : router.push({ name: 'v2-home' })">‹ 返回</button>
      <div class="switch" @click.stop>
        <button class="cur" type="button" @click="boardMenuOpen = !boardMenuOpen">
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
          <button type="button" class="new" @click="onBoardCreate">＋ 新建画布</button>
        </div>
      </div>
      <span class="meta">{{ saveLabel }}</span>
      <button class="reload" type="button" title="重新加载整块画布（状态/产物不同步时的兜底，m05309-4）" @click="reloadBoard">
        {{ refreshing ? '⟳ 加载中…' : '⟳ 重载画布' }}
      </button>
    </header>

    <p v-if="loadError" class="err-strip">{{ loadError }}</p>
    <div class="body">
      <p v-if="loading" class="loading">画布加载中…</p>
      <VueFlow
        v-else
        :id="FLOW_ID"
        v-model:nodes="flowNodes"
        v-model:edges="flowEdges"
        :node-types="(nodeTypes as any)"
        :default-viewport="{ x: viewport.x, y: viewport.y, zoom: viewport.zoom }"
        :min-zoom="0.2"
        :max-zoom="2"
        :connect-on-click="false"
        :delete-key-code="null"
        @node-click="onNodeClick"
        @node-context-menu="onNodeContextMenu"
        @edge-click="onEdgeClick"
        @pane-context-menu="onPaneContextMenu"
        @dragover.prevent
        @drop.prevent
      >
        <Background :gap="24" color="#4a5257" />
        <MiniMap pannable zoomable position="bottom-left" />
        <Controls position="bottom-right" />
      </VueFlow>

      <div v-if="mobileHint" class="hint-strip">{{ mobileHint }}</div>

      <div class="dock" :class="{ ro: isMobileReadonly }">
        <template v-if="!isMobileReadonly">
          <button type="button" @click="assetPickerOpen = true">🗀 素材库</button>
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
        </div>
      </template>

      <div v-if="!isMobileReadonly" class="filter-bar">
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
        <span v-if="labelFilterId != null && filteredNodeCount" class="fb-count">淡出 {{ filteredNodeCount }} 个节点</span>
      </div>

      <RunBar
        :x="runBar.x"
        :y="runBar.y"
        :generator-count="selectedGenerators.length"
        :running="runRunning"
        @run="runSelection"
        @clear="selectedIds = new Set()"
      />
      <LabelPopover
        :open="labelPop.open"
        :x="labelPop.x"
        :y="labelPop.y"
        :labels="labels"
        :active-label-ids="labelActive"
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
        :open="assetPickerOpen"
        multiple
        @select="onLibraryPick"
        @close="assetPickerOpen = false"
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
.pane-menu button:hover {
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
/* 连线可删（m04506-③）：hover 加粗提示，单击即删 */
.fc :deep(.vue-flow__edge .vue-flow__edge-path) {
  transition: stroke-width 0.12s ease;
}
.fc :deep(.vue-flow__edge:hover .vue-flow__edge-path) {
  stroke-width: 3;
}
</style>
