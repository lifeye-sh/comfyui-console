<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { getAccessToken } from '@/api/client'
import { resourceApi } from '@/api/modules'
import type { ResourceItem } from '@/v2/features/assets/model'

import {
  cloneOps,
  genOpId,
  getOpBBox,
  hitTestOps,
  moveOp,
  resizeOpFromHandle,
  type BBox,
  type DrawOp,
  type DrawTool,
  type HandleKind,
} from './imageVectorOps'

type BoardBg = 'image' | 'white' | 'black'

const props = defineProps<{
  open: boolean
  resource: ResourceItem | null
}>()
const emit = defineEmits<{
  close: []
  saved: [resource: ResourceItem]
}>()

const srcUrl = ref('')
const editing = ref(false)
const saving = ref(false)
const error = ref('')

const rotation = ref(0)        // 0/90/180/270
const flipH = ref(false)
const flipV = ref(false)

const containerRef = ref<HTMLDivElement | null>(null)
const imgRef = ref<HTMLImageElement | null>(null)
const drawCanvasRef = ref<HTMLCanvasElement | null>(null)
const textInputRef = ref<HTMLInputElement | null>(null)
const stageW = ref(0)
const stageH = ref(0)
const imgNatW = ref(0)
const imgNatH = ref(0)

/** 旋转后图片的有效显示尺寸 */
const rotatedSize = computed(() => {
  if (rotation.value === 90 || rotation.value === 270) {
    return { w: imgNatH.value, h: imgNatW.value }
  }
  return { w: imgNatW.value, h: imgNatH.value }
})

/** 裁剪框（像素坐标，相对于原图） */
const crop = ref({ x: 0, y: 0, w: 0, h: 0 })
const dragMode = ref<'' | 'move' | 'nw' | 'ne' | 'sw' | 'se' | 'n' | 's' | 'e' | 'w'>('')
let dragStart = { mx: 0, my: 0, crop: { x: 0, y: 0, w: 0, h: 0 } }
const outputScalePercent = ref(100)
const outputScalePresets = [50, 75, 100, 150, 200]
const currentAspect = ref('自由')
/** 图片缩放与平移（需声明在 immediate watch 调用 load() 之前，避免 TDZ ReferenceError） */
const imgScale = ref(1)
const imgX = ref(0)
const imgY = ref(0)

const outputDims = computed(() => {
  const baseW = Math.max(1, Math.round(crop.value.w))
  const baseH = Math.max(1, Math.round(crop.value.h))
  const swap = rotation.value === 90 || rotation.value === 270
  const rw = swap ? baseH : baseW
  const rh = swap ? baseW : baseH
  const factor = Math.max(1, Math.min(800, Number(outputScalePercent.value) || 100)) / 100
  return {
    w: Math.max(1, Math.round(rw * factor)),
    h: Math.max(1, Math.round(rh * factor)),
  }
})

/** 画板状态 */
const activeTool = ref<DrawTool>('pen')
const boardBg = ref<BoardBg>('image')
const brushColor = ref('#ff4757')
const brushSize = ref(8)
const brushOpacity = ref(1)
const shapeFill = ref(false)
const spacePressed = ref(false)
const drawHistory = ref<DrawOp[]>([])
const undoSnapshots = ref<DrawOp[][]>([])
const redoSnapshots = ref<DrawOp[][]>([])
const activeOp = ref<DrawOp | null>(null)
const selectedOpId = ref<string | null>(null)
const vecDrag = ref<{
  handle: HandleKind
  origOp: DrawOp
  origBox: BBox
  startPt: { x: number; y: number }
  beforeOps: DrawOp[]
  changed: boolean
} | null>(null)

const colorPresets = ['#ff4757', '#ffa502', '#ffd32a', '#2ed573', '#1e90ff', '#a55eea', '#ffffff', '#000000']
const toolDefs: Array<{ id: DrawTool; label: string; icon: string }> = [
  { id: 'select', label: '选择', icon: '↖' },
  { id: 'pan', label: '抓手', icon: '✋' },
  { id: 'pen', label: '画笔', icon: '✎' },
  { id: 'eraser', label: '橡皮', icon: '⌫' },
  { id: 'line', label: '直线', icon: '╱' },
  { id: 'arrow', label: '箭头', icon: '↗' },
  { id: 'rect', label: '矩形', icon: '▭' },
  { id: 'ellipse', label: '圆形', icon: '◯' },
  { id: 'text', label: '文字', icon: 'T' },
]

/** 文本输入浮层（支持新建或双击编辑已有文字元素） */
const pendingText = ref<{ id?: string; x: number; y: number; leftPx: number; topPx: number; value: string } | null>(null)

const selectedOp = computed(() =>
  selectedOpId.value ? drawHistory.value.find((op) => op.id === selectedOpId.value) || null : null,
)

function measureCanvasText(text: string, fontPx: number): number {
  const ctx = drawCanvasRef.value?.getContext('2d')
  if (!ctx) return 0
  ctx.save()
  ctx.font = `700 ${fontPx}px "Microsoft YaHei", "PingFang SC", system-ui, sans-serif`
  const w = ctx.measureText(text).width
  ctx.restore()
  return w
}

const selectedOpBox = computed(() => {
  if (!selectedOp.value || editing.value || !imgNatW.value) return null
  return getOpBBox(selectedOp.value, measureCanvasText)
})

const selectedOpStageStyle = computed(() => {
  const box = selectedOpBox.value
  if (!box || !imgNatW.value || !imgNatH.value) return null
  return {
    left: `${(box.x / imgNatW.value) * 100}%`,
    top: `${(box.y / imgNatH.value) * 100}%`,
    width: `${(box.w / imgNatW.value) * 100}%`,
    height: `${(box.h / imgNatH.value) * 100}%`,
  }
})

const selectedLineEndpointStyles = computed(() => {
  const op = selectedOp.value
  if (!op || (op.tool !== 'line' && op.tool !== 'arrow') || !op.start || !op.end || !imgNatW.value || !imgNatH.value) {
    return null
  }
  return {
    start: {
      left: `${(op.start.x / imgNatW.value) * 100}%`,
      top: `${(op.start.y / imgNatH.value) * 100}%`,
    },
    end: {
      left: `${(op.end.x / imgNatW.value) * 100}%`,
      top: `${(op.end.y / imgNatH.value) * 100}%`,
    },
  }
})

const canUndo = computed(() => undoSnapshots.value.length > 0)
const canRedo = computed(() => redoSnapshots.value.length > 0)

function pushUndoSnapshot(snapshot?: DrawOp[]) {
  const snap = snapshot ? cloneOps(snapshot) : cloneOps(drawHistory.value)
  undoSnapshots.value = [...undoSnapshots.value.slice(-49), snap]
  redoSnapshots.value = []
}

function sizeToBrushSlider(naturalPx: number): number {
  const base = Math.min(imgNatW.value || 800, imgNatH.value || 800)
  const scale = Math.max(0.6, base / 800)
  return Math.max(1, Math.min(36, Math.round(naturalPx / scale)))
}

function syncToolbarFromSelectedOp(op: DrawOp | null) {
  if (!op) return
  brushColor.value = op.color
  brushOpacity.value = op.opacity
  shapeFill.value = op.fill
  brushSize.value = sizeToBrushSlider(op.size)
}

watch(selectedOp, (op) => {
  if (op) syncToolbarFromSelectedOp(op)
})

const effectiveTool = computed<DrawTool>(() => {
  if (editing.value || spacePressed.value) return 'pan'
  return activeTool.value
})

/** 按原图尺寸自适应把画笔大小换算为自然像素 */
const scaledStrokePx = computed(() => {
  const base = Math.min(imgNatW.value || 800, imgNatH.value || 800)
  return Math.max(1, Math.round(brushSize.value * Math.max(0.6, base / 800)))
})

function computeFitScale(): number {
  const el = containerRef.value
  const rw = rotatedSize.value.w
  const rh = rotatedSize.value.h
  if (!el || !rw || !rh) return 1
  const rect = el.getBoundingClientRect()
  const maxW = Math.max(rect.width - 40, 120)
  const maxH = Math.max(rect.height - 40, 120)
  return Math.min(maxW / rw, maxH / rh, 1)
}

let loadVersion = 0
let loadController: AbortController | null = null
async function load() {
  const version = ++loadVersion
  loadController?.abort()
  loadController = null
  if (srcUrl.value) URL.revokeObjectURL(srcUrl.value)
  srcUrl.value = ''
  rotation.value = 0; flipH.value = false; flipV.value = false
  crop.value = { x: 0, y: 0, w: 0, h: 0 }
  error.value = ''
  editing.value = false
  activeTool.value = 'pen'
  boardBg.value = 'image'
  drawHistory.value = []
  undoSnapshots.value = []
  redoSnapshots.value = []
  activeOp.value = null
  selectedOpId.value = null
  vecDrag.value = null
  pendingText.value = null
  imgNatW.value = 0; imgNatH.value = 0
  stageW.value = 0; stageH.value = 0
  imgScale.value = 1; imgX.value = 0; imgY.value = 0
  currentAspect.value = '自由'
  outputScalePercent.value = 100
  if (!props.open || !props.resource) return
  const isImageRes = props.resource.media_type === 'image' || !!props.resource.mime?.startsWith('image/')
  if (!isImageRes) {
    error.value = '仅支持编辑图片素材'
    return
  }
  const controller = new AbortController()
  loadController = controller
  try {
    const r = await fetch(resourceApi.fileUrl(props.resource.id), {
      headers: { Authorization: `Bearer ${getAccessToken() || ''}` },
      signal: controller.signal,
    })
    if (version !== loadVersion || controller.signal.aborted) return
    if (!r.ok) throw new Error('HTTP ' + r.status)
    const blob = await r.blob()
    if (version !== loadVersion || controller.signal.aborted) return
    srcUrl.value = URL.createObjectURL(blob)
  } catch (e: any) {
    if (e?.name === 'AbortError') return
    if (version === loadVersion) error.value = e?.message || '图片加载失败'
  }
}

function onImageLoad(e: Event) {
  const img = e.target as HTMLImageElement
  if (!img.naturalWidth) return
  imgNatW.value = img.naturalWidth
  imgNatH.value = img.naturalHeight
  crop.value = { x: 0, y: 0, w: imgNatW.value, h: imgNatH.value }
  updateStageSize()
  imgScale.value = computeFitScale()
  imgX.value = 0
  imgY.value = 0
  void nextTick(redrawBoard)
}

watch(() => [props.open, props.resource?.id], () => { if (props.open) void load() }, { immediate: true })
watch(rotation, () => {
  updateStageSize()
  imgScale.value = computeFitScale()
  imgX.value = 0
  imgY.value = 0
})
watch(() => containerRef.value, updateStageSize)

function updateStageSize() {
  const el = containerRef.value
  if (!el || !rotatedSize.value.w || !rotatedSize.value.h) return
  const rect = el.getBoundingClientRect()
  const padding = 32
  const maxW = Math.max(rect.width - padding, 100)
  const maxH = Math.max(rect.height - padding, 100)
  const ratio = rotatedSize.value.w / rotatedSize.value.h
  if (maxW / maxH >= ratio) {
    stageH.value = maxH
    stageW.value = maxH * ratio
  } else {
    stageW.value = maxW
    stageH.value = maxW / ratio
  }
}

function rotate90() { rotation.value = (rotation.value + 90) % 360 }
function flip(horizontal: boolean) { if (horizontal) flipH.value = !flipH.value; else flipV.value = !flipV.value }
function resetEdit() {
  rotation.value = 0; flipH.value = false; flipV.value = false
  crop.value = { x: 0, y: 0, w: imgNatW.value, h: imgNatH.value }
  imgScale.value = computeFitScale(); imgX.value = 0; imgY.value = 0
  currentAspect.value = '自由'
  outputScalePercent.value = 100
}

function selectTool(tool: DrawTool) {
  if (pendingText.value) commitTextInput()
  activeTool.value = tool
  if (tool !== 'pan' && editing.value) editing.value = false
  if (tool !== 'select') selectedOpId.value = null
}

function toggleCropMode() {
  if (pendingText.value) commitTextInput()
  editing.value = !editing.value
  if (editing.value) selectedOpId.value = null
}

const aspectPresets: Array<{ label: string; ratio: number }> = [
  { label: '自由', ratio: 0 },
  { label: '1:1', ratio: 1 },
  { label: '4:3', ratio: 4 / 3 },
  { label: '3:2', ratio: 3 / 2 },
  { label: '16:9', ratio: 16 / 9 },
  { label: '9:16', ratio: 9 / 16 },
  { label: '2:3', ratio: 2 / 3 },
  { label: '3:4', ratio: 3 / 4 },
]
function applyAspect(preset: { label: string; ratio: number }) {
  if (!imgNatW.value) return
  if (preset.ratio === 0) {
    crop.value = { x: 0, y: 0, w: imgNatW.value, h: imgNatH.value }
    return
  }
  const srcRatio = preset.ratio
  const imgRatio = imgNatW.value / imgNatH.value
  let cw = imgNatW.value, ch = imgNatH.value
  if (srcRatio >= imgRatio) { ch = Math.round(cw / srcRatio) } else { cw = Math.round(ch * srcRatio) }
  cw = Math.min(cw, imgNatW.value); ch = Math.min(ch, imgNatH.value)
  const cx = Math.round((imgNatW.value - cw) / 2)
  const cy = Math.round((imgNatH.value - ch) / 2)
  crop.value = { x: cx, y: cy, w: cw, h: ch }
}

const imgDragging = ref(false)
let imgDragStart = { mx: 0, my: 0, ox: 0, oy: 0 }

function zoomImage(delta: number, cx?: number, cy?: number) {
  const stage = containerRef.value?.querySelector('.img-stage') as HTMLElement | null
  if (!stage) return
  const rect = stage.getBoundingClientRect()
  const ccx = cx ?? rect.width / 2
  const ccy = cy ?? rect.height / 2
  const old = imgScale.value
  const next = Math.max(0.1, Math.min(8, old * (1 + delta)))
  if (next === old) return
  const ratio = next / old
  imgX.value = ccx - (ccx - imgX.value) * ratio
  imgY.value = ccy - (ccy - imgY.value) * ratio
  imgScale.value = next
}

function onStageWheel(event: WheelEvent) {
  const stage = event.currentTarget as HTMLElement | null
  if (!stage) return
  const rect = stage.getBoundingClientRect()
  zoomImage(
    event.deltaY < 0 ? 0.15 : -0.15,
    event.clientX - rect.left,
    event.clientY - rect.top,
  )
}

function startImgDrag(e: PointerEvent) {
  const target = e.target as HTMLElement
  if (target.closest('.crop-overlay, .crop-handle, .vec-selection, .vec-endpoint-handle, .float-text-box, button, a, input, select, textarea')) return

  // 中键或处于抓手/裁剪/空格平移模式时拖动画布视图
  if (e.button === 1 || effectiveTool.value === 'pan') {
    imgDragging.value = true
    imgDragStart = { mx: e.clientX, my: e.clientY, ox: imgX.value, oy: imgY.value }
    ;(e.currentTarget as HTMLElement).setPointerCapture(e.pointerId)
    return
  }

  if (e.button !== 0 || !imgNatW.value) return
  if (effectiveTool.value === 'select') {
    startVectorPickOrMove(e)
    return
  }
  startDrawStroke(e)
}

function moveImgDrag(e: PointerEvent) {
  if (imgDragging.value) {
    imgX.value = imgDragStart.ox + (e.clientX - imgDragStart.mx)
    imgY.value = imgDragStart.oy + (e.clientY - imgDragStart.my)
    return
  }
  if (vecDrag.value) {
    moveVectorDrag(e)
    return
  }
  if (activeOp.value) {
    moveDrawStroke(e)
  }
}

function endImgDrag(e?: PointerEvent) {
  if (imgDragging.value) {
    imgDragging.value = false
  }
  if (vecDrag.value) {
    endVectorDrag(e)
  }
  if (activeOp.value) {
    endDrawStroke(e)
  }
}

function resetZoom() {
  imgScale.value = computeFitScale()
  imgX.value = 0
  imgY.value = 0
}

/**
 * 把鼠标坐标转回原图像素坐标。
 * CSS transform = rotate(R) scale(fx, fy)
 * 逆变换：先反旋转，再反翻转。
 */
function eventToImagePx(e: MouseEvent | PointerEvent): { x: number; y: number } {
  const img = imgRef.value
  if (!img) return { x: 0, y: 0 }
  const rect = img.getBoundingClientRect()
  if (rect.width <= 0 || rect.height <= 0) return { x: 0, y: 0 }
  // 归一化到 [0, 1]（在旋转后的视觉空间）
  let nx = (e.clientX - rect.left) / rect.width
  let ny = (e.clientY - rect.top) / rect.height
  // 反旋转（CSS 先 scale 后 rotate，逆变换先反 rotate）
  const rot = rotation.value
  if (rot === 90) { const t = nx; nx = ny; ny = 1 - t }
  else if (rot === 180) { nx = 1 - nx; ny = 1 - ny }
  else if (rot === 270) { const t = nx; nx = 1 - ny; ny = t }
  // 反翻转（scale 是最先应用的，逆变换最后撤）
  if (flipH.value) nx = 1 - nx
  if (flipV.value) ny = 1 - ny
  return { x: nx * imgNatW.value, y: ny * imgNatH.value }
}

/** 矢量元素命中、移动、放大缩小、编辑、删除 */
function startVectorPickOrMove(e: PointerEvent) {
  if (pendingText.value) commitTextInput()
  const pt = eventToImagePx(e)
  const hit = hitTestOps(drawHistory.value, pt, 12 / Math.max(0.25, imgScale.value), measureCanvasText)
  if (!hit) {
    selectedOpId.value = null
    return
  }
  selectedOpId.value = hit.id
  beginVectorHandleDrag(e, 'move', hit)
}

function beginVectorHandleDrag(e: PointerEvent, handle: HandleKind, explicitOp?: DrawOp) {
  const op = explicitOp || selectedOp.value
  if (!op) return
  const box = getOpBBox(op, measureCanvasText)
  if (!box) return
  e.stopPropagation()
  e.preventDefault()
  const pt = eventToImagePx(e)
  vecDrag.value = {
    handle,
    origOp: cloneOps([op])[0],
    origBox: box,
    startPt: pt,
    beforeOps: cloneOps(drawHistory.value),
    changed: false,
  }
  try {
    ;(e.currentTarget as HTMLElement).setPointerCapture(e.pointerId)
  } catch {
    // ignore
  }
}

function moveVectorDrag(e: PointerEvent) {
  const d = vecDrag.value
  if (!d) return
  const pt = eventToImagePx(e)
  const idx = drawHistory.value.findIndex((x) => x.id === d.origOp.id)
  if (idx < 0) return

  let updated: DrawOp
  if (d.handle === 'move') {
    const dx = pt.x - d.startPt.x
    const dy = pt.y - d.startPt.y
    if (Math.hypot(dx, dy) >= 1) d.changed = true
    updated = moveOp(d.origOp, dx, dy)
  } else {
    d.changed = true
    updated = resizeOpFromHandle(d.origOp, d.origBox, d.handle, pt, { w: imgNatW.value, h: imgNatH.value })
  }

  const next = [...drawHistory.value]
  next[idx] = updated
  drawHistory.value = next
  redrawBoard()
}

function endVectorDrag(e?: PointerEvent) {
  const d = vecDrag.value
  vecDrag.value = null
  if (e) {
    try {
      ;(e.currentTarget as HTMLElement).releasePointerCapture(e.pointerId)
    } catch {
      // ignore
    }
  }
  if (d?.changed) {
    pushUndoSnapshot(d.beforeOps)
  }
}

function editSelectedTextOp() {
  const op = selectedOp.value
  if (!op || op.tool !== 'text' || !op.start) return
  const stageRect = containerRef.value?.getBoundingClientRect()
  const img = imgRef.value
  let leftPx = 40
  let topPx = 40
  if (stageRect && img) {
    const r = img.getBoundingClientRect()
    leftPx = clamp(r.left - stageRect.left + (op.start.x / Math.max(1, imgNatW.value)) * r.width, 12, Math.max(12, stageRect.width - 210))
    topPx = clamp(r.top - stageRect.top + (op.start.y / Math.max(1, imgNatH.value)) * r.height, 12, Math.max(12, stageRect.height - 48))
  }
  pendingText.value = { id: op.id, x: op.start.x, y: op.start.y, leftPx, topPx, value: op.text || '' }
  void nextTick(() => textInputRef.value?.focus())
}

function deleteSelectedOp() {
  const id = selectedOpId.value
  if (!id) return
  if (!drawHistory.value.some((x) => x.id === id)) return
  pushUndoSnapshot()
  drawHistory.value = drawHistory.value.filter((x) => x.id !== id)
  selectedOpId.value = null
  redrawBoard()
}

function duplicateSelectedOp() {
  const op = selectedOp.value
  if (!op) return
  pushUndoSnapshot()
  const off = Math.max(14, Math.round(Math.min(imgNatW.value || 800, imgNatH.value || 800) * 0.03))
  const copy = moveOp({ ...op, id: genOpId() }, off, off)
  drawHistory.value = [...drawHistory.value, copy]
  selectedOpId.value = copy.id
  redrawBoard()
}

function shiftSelectedOpOrder(delta: -1 | 1) {
  const id = selectedOpId.value
  if (!id) return
  const idx = drawHistory.value.findIndex((x) => x.id === id)
  const target = idx + delta
  if (idx < 0 || target < 0 || target >= drawHistory.value.length) return
  pushUndoSnapshot()
  const next = [...drawHistory.value]
  const [mv] = next.splice(idx, 1)
  next.splice(target, 0, mv)
  drawHistory.value = next
  redrawBoard()
}

function updateSelectedOpStyle(patch: Partial<Pick<DrawOp, 'color' | 'size' | 'opacity' | 'fill'>>) {
  const id = selectedOpId.value
  if (!id) return
  const idx = drawHistory.value.findIndex((x) => x.id === id)
  if (idx < 0) return
  pushUndoSnapshot()
  const next = [...drawHistory.value]
  next[idx] = { ...next[idx], ...patch }
  drawHistory.value = next
  redrawBoard()
}

/** 画板绘制与操作历史 */
function drawArrowHead(ctx: CanvasRenderingContext2D, from: { x: number; y: number }, to: { x: number; y: number }, size: number) {
  const dx = to.x - from.x
  const dy = to.y - from.y
  const len = Math.hypot(dx, dy)
  if (len < 2) return
  const headLen = Math.min(len * 0.45, Math.max(size * 3.2, 16))
  const angle = Math.atan2(dy, dx)
  const spread = Math.PI / 6
  ctx.beginPath()
  ctx.moveTo(to.x, to.y)
  ctx.lineTo(to.x - headLen * Math.cos(angle - spread), to.y - headLen * Math.sin(angle - spread))
  ctx.moveTo(to.x, to.y)
  ctx.lineTo(to.x - headLen * Math.cos(angle + spread), to.y - headLen * Math.sin(angle + spread))
  ctx.stroke()
}

function renderOp(ctx: CanvasRenderingContext2D, op: DrawOp) {
  ctx.save()
  ctx.lineCap = 'round'
  ctx.lineJoin = 'round'
  ctx.lineWidth = op.size

  if (op.tool === 'eraser') {
    ctx.globalCompositeOperation = 'destination-out'
    ctx.globalAlpha = 1
    ctx.strokeStyle = 'rgba(0,0,0,1)'
    ctx.fillStyle = 'rgba(0,0,0,1)'
  } else {
    ctx.globalCompositeOperation = 'source-over'
    ctx.globalAlpha = op.opacity
    ctx.strokeStyle = op.color
    ctx.fillStyle = op.color
  }

  if (op.tool === 'pen' || op.tool === 'eraser') {
    const pts = op.points || []
    if (pts.length === 1) {
      ctx.beginPath()
      ctx.arc(pts[0].x, pts[0].y, op.size / 2, 0, Math.PI * 2)
      ctx.fill()
    } else if (pts.length > 1) {
      ctx.beginPath()
      ctx.moveTo(pts[0].x, pts[0].y)
      for (let i = 1; i < pts.length - 1; i++) {
        const mx = (pts[i].x + pts[i + 1].x) / 2
        const my = (pts[i].y + pts[i + 1].y) / 2
        ctx.quadraticCurveTo(pts[i].x, pts[i].y, mx, my)
      }
      const last = pts[pts.length - 1]
      ctx.lineTo(last.x, last.y)
      ctx.stroke()
    }
  } else if ((op.tool === 'line' || op.tool === 'arrow') && op.start && op.end) {
    ctx.beginPath()
    ctx.moveTo(op.start.x, op.start.y)
    ctx.lineTo(op.end.x, op.end.y)
    ctx.stroke()
    if (op.tool === 'arrow') {
      drawArrowHead(ctx, op.start, op.end, op.size)
    }
  } else if (op.tool === 'rect' && op.start && op.end) {
    const x = Math.min(op.start.x, op.end.x)
    const y = Math.min(op.start.y, op.end.y)
    const w = Math.abs(op.end.x - op.start.x)
    const h = Math.abs(op.end.y - op.start.y)
    if (op.fill) {
      ctx.fillRect(x, y, w, h)
    } else {
      ctx.strokeRect(x, y, w, h)
    }
  } else if (op.tool === 'ellipse' && op.start && op.end) {
    const cx = (op.start.x + op.end.x) / 2
    const cy = (op.start.y + op.end.y) / 2
    const rx = Math.abs(op.end.x - op.start.x) / 2
    const ry = Math.abs(op.end.y - op.start.y) / 2
    if (rx > 0 && ry > 0) {
      ctx.beginPath()
      ctx.ellipse(cx, cy, rx, ry, 0, 0, Math.PI * 2)
      if (op.fill) ctx.fill()
      else ctx.stroke()
    }
  } else if (op.tool === 'text' && op.start && op.text) {
    const fontPx = Math.max(16, Math.round(op.size * 3.2))
    ctx.font = `700 ${fontPx}px "Microsoft YaHei", "PingFang SC", system-ui, sans-serif`
    ctx.textBaseline = 'top'
    ctx.lineWidth = Math.max(2, Math.round(fontPx * 0.14))
    ctx.strokeStyle = op.color === '#000000' ? '#ffffff' : 'rgba(0,0,0,0.65)'
    ctx.strokeText(op.text, op.start.x, op.start.y)
    ctx.fillText(op.text, op.start.x, op.start.y)
  }

  ctx.restore()
}

function redrawBoard() {
  const canvas = drawCanvasRef.value
  if (!canvas || !imgNatW.value || !imgNatH.value) return
  if (canvas.width !== imgNatW.value) canvas.width = imgNatW.value
  if (canvas.height !== imgNatH.value) canvas.height = imgNatH.value
  const ctx = canvas.getContext('2d')
  if (!ctx) return
  ctx.clearRect(0, 0, canvas.width, canvas.height)
  for (const op of drawHistory.value) renderOp(ctx, op)
  if (activeOp.value) renderOp(ctx, activeOp.value)
}

function startDrawStroke(e: PointerEvent) {
  const tool = effectiveTool.value
  if (tool === 'pan' || tool === 'select') return

  const pt = eventToImagePx(e)
  if (pt.x < 0 || pt.y < 0 || pt.x > imgNatW.value || pt.y > imgNatH.value) return

  if (tool === 'text') {
    if (pendingText.value) commitTextInput()
    const stageRect = containerRef.value?.getBoundingClientRect()
    const leftPx = stageRect ? clamp(e.clientX - stageRect.left, 12, Math.max(12, stageRect.width - 200)) : 40
    const topPx = stageRect ? clamp(e.clientY - stageRect.top, 12, Math.max(12, stageRect.height - 46)) : 40
    pendingText.value = { x: pt.x, y: pt.y, leftPx, topPx, value: '' }
    void nextTick(() => textInputRef.value?.focus())
    return
  }

  if (pendingText.value) commitTextInput()
  selectedOpId.value = null
  ;(e.currentTarget as HTMLElement).setPointerCapture(e.pointerId)

  if (tool === 'pen' || tool === 'eraser') {
    activeOp.value = {
      id: genOpId(),
      tool,
      color: brushColor.value,
      size: tool === 'eraser' ? Math.round(scaledStrokePx.value * 1.6) : scaledStrokePx.value,
      opacity: brushOpacity.value,
      fill: false,
      points: [pt],
    }
  } else {
    activeOp.value = {
      id: genOpId(),
      tool,
      color: brushColor.value,
      size: scaledStrokePx.value,
      opacity: brushOpacity.value,
      fill: shapeFill.value,
      start: pt,
      end: pt,
    }
  }
  redrawBoard()
}

function moveDrawStroke(e: PointerEvent) {
  const op = activeOp.value
  if (!op) return
  const pt = eventToImagePx(e)
  if (op.tool === 'pen' || op.tool === 'eraser') {
    const pts = op.points!
    const last = pts[pts.length - 1]
    if (!last || Math.hypot(pt.x - last.x, pt.y - last.y) >= 1.2) {
      pts.push(pt)
      redrawBoard()
    }
  } else {
    op.end = pt
    redrawBoard()
  }
}

function endDrawStroke(e?: PointerEvent) {
  const op = activeOp.value
  if (!op) return
  if (e) {
    try {
      ;(e.currentTarget as HTMLElement).releasePointerCapture(e.pointerId)
    } catch {
      // ignore if not captured
    }
  }
  activeOp.value = null
  const valid =
    op.tool === 'pen' || op.tool === 'eraser'
      ? (op.points?.length ?? 0) >= 1
      : Boolean(op.start && op.end && Math.hypot(op.end.x - op.start.x, op.end.y - op.start.y) >= 2)
  if (valid) {
    pushUndoSnapshot()
    drawHistory.value = [...drawHistory.value, op]
    if (op.tool !== 'eraser') {
      selectedOpId.value = op.id
    }
  }
  redrawBoard()
}

function commitTextInput() {
  const pending = pendingText.value
  pendingText.value = null
  if (!pending) return
  const text = pending.value.trim()
  if (!text) return
  pushUndoSnapshot()
  if (pending.id) {
    drawHistory.value = drawHistory.value.map((op) =>
      op.id === pending.id ? { ...op, text } : op,
    )
    selectedOpId.value = pending.id
  } else {
    const newOp: DrawOp = {
      id: genOpId(),
      tool: 'text',
      color: brushColor.value,
      size: scaledStrokePx.value,
      opacity: brushOpacity.value,
      fill: false,
      start: { x: pending.x, y: pending.y },
      text,
    }
    drawHistory.value = [...drawHistory.value, newOp]
    selectedOpId.value = newOp.id
  }
  redrawBoard()
}

function cancelTextInput() {
  pendingText.value = null
}

function undoDraw() {
  const prev = undoSnapshots.value.pop()
  if (!prev) return
  redoSnapshots.value = [...redoSnapshots.value, cloneOps(drawHistory.value)]
  drawHistory.value = prev
  if (selectedOpId.value && !drawHistory.value.some((x) => x.id === selectedOpId.value)) {
    selectedOpId.value = null
  }
  redrawBoard()
}

function redoDraw() {
  const next = redoSnapshots.value.pop()
  if (!next) return
  undoSnapshots.value = [...undoSnapshots.value, cloneOps(drawHistory.value)]
  drawHistory.value = next
  if (selectedOpId.value && !drawHistory.value.some((x) => x.id === selectedOpId.value)) {
    selectedOpId.value = null
  }
  redrawBoard()
}

function clearBoard() {
  if (!drawHistory.value.length && !activeOp.value) return
  pushUndoSnapshot()
  drawHistory.value = []
  activeOp.value = null
  selectedOpId.value = null
  pendingText.value = null
  redrawBoard()
}

function onEditorKeyDown(e: KeyboardEvent) {
  if (!props.open) return
  if (e.code === 'Space') {
    const t = e.target as HTMLElement | null
    if (!t || (t.tagName !== 'INPUT' && t.tagName !== 'TEXTAREA')) {
      spacePressed.value = true
    }
    return
  }
  const t = e.target as HTMLElement | null
  if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT')) return
  const mod = e.ctrlKey || e.metaKey
  if (mod && e.key.toLowerCase() === 'z' && !e.shiftKey) {
    if (canUndo.value) {
      e.preventDefault()
      undoDraw()
    }
  } else if (mod && (e.key.toLowerCase() === 'y' || (e.key.toLowerCase() === 'z' && e.shiftKey))) {
    if (canRedo.value) {
      e.preventDefault()
      redoDraw()
    }
  } else if (!mod && e.key.toLowerCase() === 'v') {
    e.preventDefault()
    selectTool('select')
  } else if (e.key === 'Delete' || e.key === 'Backspace') {
    if (selectedOpId.value && !editing.value) {
      e.preventDefault()
      deleteSelectedOp()
    }
  } else if (e.key === 'Escape') {
    if (pendingText.value) cancelTextInput()
    else if (selectedOpId.value) selectedOpId.value = null
  }
}

function onEditorKeyUp(e: KeyboardEvent) {
  if (e.code === 'Space') spacePressed.value = false
}

onMounted(() => {
  window.addEventListener('keydown', onEditorKeyDown)
  window.addEventListener('keyup', onEditorKeyUp)
})

/** 裁剪框 CSS 位置（基于原图坐标系百分比，img-wrap 内坐标） */
const cropStageStyle = computed(() => {
  if (!imgNatW.value) return { left: '0%', top: '0%', width: '0%', height: '0%' }
  return {
    left: `${(crop.value.x / imgNatW.value) * 100}%`,
    top: `${(crop.value.y / imgNatH.value) * 100}%`,
    width: `${(crop.value.w / imgNatW.value) * 100}%`,
    height: `${(crop.value.h / imgNatH.value) * 100}%`,
  }
})

function startDrag(e: PointerEvent, mode: typeof dragMode.value) {
  const { x: ix, y: iy } = eventToImagePx(e)
  dragMode.value = mode
  dragStart = { mx: ix, my: iy, crop: { ...crop.value } }
  ;(e.target as HTMLElement).setPointerCapture(e.pointerId)
  e.preventDefault()
}

function onDrag(e: PointerEvent) {
  if (!dragMode.value) return
  const { x: ix, y: iy } = eventToImagePx(e)
  const dx = ix - dragStart.mx, dy = iy - dragStart.my
  const ox = dragStart.crop.x, oy = dragStart.crop.y, ow = dragStart.crop.w, oh = dragStart.crop.h
  let x = ox, y = oy, w = ow, h = oh
  switch (dragMode.value) {
    case 'move': x = clamp(ox + dx, 0, imgNatW.value - ow); y = clamp(oy + dy, 0, imgNatH.value - oh); break
    case 'nw': x = clamp(ix, 0, ox + ow - 10); y = clamp(iy, 0, oy + oh - 10); w = ox + ow - x; h = oy + oh - y; break
    case 'ne': y = clamp(iy, 0, oy + oh - 10); w = clamp(ix - ox, 10, imgNatW.value - ox); h = oy + oh - y; break
    case 'sw': x = clamp(ix, 0, ox + ow - 10); w = ox + ow - x; h = clamp(iy - oy, 10, imgNatH.value - oy); break
    case 'se': w = clamp(ix - ox, 10, imgNatW.value - ox); h = clamp(iy - oy, 10, imgNatH.value - oy); break
    case 'n': y = clamp(iy, 0, oy + oh - 10); h = oy + oh - y; break
    case 's': h = clamp(iy - oy, 10, imgNatH.value - oy); break
    case 'e': w = clamp(ix - ox, 10, imgNatW.value - ox); break
    case 'w': x = clamp(ix, 0, ox + ow - 10); w = ox + ow - x; break
  }
  crop.value = { x, y, w, h }
}

function endDrag() { dragMode.value = '' }
function clamp(v: number, lo: number, hi: number) { return Math.max(lo, Math.min(hi, v)) }

/** 导出：合并底图与画板笔迹 → 裁剪 crop 区域 → 旋转/翻转 */
async function exportEditedPng(): Promise<Blob> {
  const cx = Math.round(crop.value.x)
  const cy = Math.round(crop.value.y)
  const cw = Math.max(1, Math.round(crop.value.w))
  const ch = Math.max(1, Math.round(crop.value.h))

  const croppedCanvas = document.createElement('canvas')
  croppedCanvas.width = cw
  croppedCanvas.height = ch
  const croppedCtx = croppedCanvas.getContext('2d')!

  if (boardBg.value === 'white' || boardBg.value === 'black') {
    croppedCtx.fillStyle = boardBg.value === 'white' ? '#ffffff' : '#000000'
    croppedCtx.fillRect(0, 0, cw, ch)
  } else if (imgRef.value) {
    croppedCtx.drawImage(imgRef.value, cx, cy, cw, ch, 0, 0, cw, ch)
  }

  if (drawCanvasRef.value && drawHistory.value.length > 0) {
    croppedCtx.drawImage(drawCanvasRef.value, cx, cy, cw, ch, 0, 0, cw, ch)
  }

  // 创建输出画布，应用旋转和翻转（与 CSS transform 顺序一致：先 scale 后 rotate）
  const outW = croppedCanvas.width
  const outH = croppedCanvas.height
  const swap = rotation.value === 90 || rotation.value === 270
  const outCanvas = document.createElement('canvas')
  outCanvas.width = swap ? outH : outW
  outCanvas.height = swap ? outW : outH
  const outCtx = outCanvas.getContext('2d')!
  outCtx.translate(outCanvas.width / 2, outCanvas.height / 2)
  outCtx.rotate((rotation.value * Math.PI) / 180)
  outCtx.scale(flipH.value ? -1 : 1, flipV.value ? -1 : 1)
  outCtx.drawImage(croppedCanvas, -outW / 2, -outH / 2)

  let finalCanvas = outCanvas
  const factor = Math.max(1, Math.min(800, Number(outputScalePercent.value) || 100)) / 100
  if (Math.abs(factor - 1) > 0.001) {
    const scaledCanvas = document.createElement('canvas')
    scaledCanvas.width = Math.max(1, Math.round(outCanvas.width * factor))
    scaledCanvas.height = Math.max(1, Math.round(outCanvas.height * factor))
    const scaledCtx = scaledCanvas.getContext('2d')!
    scaledCtx.imageSmoothingEnabled = true
    scaledCtx.imageSmoothingQuality = 'high'
    scaledCtx.drawImage(outCanvas, 0, 0, scaledCanvas.width, scaledCanvas.height)
    finalCanvas = scaledCanvas
  }

  return new Promise((resolve, reject) => {
    finalCanvas.toBlob((b) => b ? resolve(b) : reject(new Error('PNG 编码失败')), 'image/png')
  })
}

async function save() {
  if (!props.resource) return
  if (pendingText.value) commitTextInput()
  saving.value = true
  try {
    const blob = await exportEditedPng()
    const file = new File([blob], `${props.resource.filename.replace(/\.[^.]+$/, '')}_edited_${Date.now()}.png`, { type: 'image/png' })
    const saved = await resourceApi.upload(file, 'image', 'output') as ResourceItem
    emit('saved', saved)
    emit('close')
  } catch (e: any) {
    error.value = `保存失败：${typeof e === 'string' ? e : (e?.message || '')}`
  } finally {
    saving.value = false
  }
}

onBeforeUnmount(() => {
  loadVersion++
  loadController?.abort()
  loadController = null
  window.removeEventListener('keydown', onEditorKeyDown)
  window.removeEventListener('keyup', onEditorKeyUp)
  if (srcUrl.value) URL.revokeObjectURL(srcUrl.value)
})
</script>

<template>
  <Teleport to="body">
    <div v-if="open" class="ie-overlay" @click.self="emit('close')">
      <div class="ie-panel">
        <header>
          <div>
            <b>{{ resource?.filename || '图片编辑 & 画板' }}</b>
            <small v-if="imgNatW">
              原始 {{ imgNatW }} × {{ imgNatH }}px · 输出 {{ outputDims.w }} × {{ outputDims.h }}px
              <template v-if="drawHistory.length"> · 已绘制 {{ drawHistory.length }} 笔</template>
            </small>
          </div>
          <button class="close-btn" @click="emit('close')" aria-label="关闭"><StudioIcon name="close"/></button>
        </header>

        <div v-if="error" class="ie-error">{{ error }}</div>

        <div class="ie-body">
          <!-- 工具栏 -->
          <aside class="ie-tools">
            <div class="tool-section">
              <div class="section-head">
                <label>画板工具</label>
                <span class="mini-tip">空格+拖动画布</span>
              </div>
              <div class="draw-tools-grid">
                <button
                  v-for="t in toolDefs"
                  :key="t.id"
                  type="button"
                  :class="{ active: !editing && activeTool === t.id }"
                  @click="selectTool(t.id)"
                >
                  <span>{{ t.icon }}</span>
                  <small>{{ t.label }}</small>
                </button>
              </div>

              <div class="draw-history-row">
                <button type="button" :disabled="!canUndo" title="撤销上一步 (Ctrl+Z)" @click="undoDraw">↶ 撤销</button>
                <button type="button" :disabled="!canRedo" title="重做 (Ctrl+Y)" @click="redoDraw">↷ 重做</button>
                <button type="button" class="danger" :disabled="!drawHistory.length" title="清空画板笔迹" @click="clearBoard">清空</button>
              </div>

              <div v-if="selectedOp && !editing" class="selected-vec-panel">
                <div class="svp-head">
                  <span>已选中：{{ toolDefs.find((d) => d.id === selectedOp?.tool)?.label || '矢量元素' }}</span>
                  <button type="button" @click="selectedOpId = null">取消选择</button>
                </div>
                <div class="svp-acts">
                  <button type="button" title="上移一层" @click="shiftSelectedOpOrder(1)">⬆ 上移</button>
                  <button type="button" title="下移一层" @click="shiftSelectedOpOrder(-1)">⬇ 下移</button>
                  <button type="button" title="复制元素" @click="duplicateSelectedOp">⧉ 复制</button>
                  <button v-if="selectedOp.tool === 'text'" type="button" @click="editSelectedTextOp">✎ 改字</button>
                  <button type="button" class="danger" title="删除 (Del)" @click="deleteSelectedOp">🗑 删除</button>
                </div>
              </div>

              <div class="color-swatches">
                <button
                  v-for="c in colorPresets"
                  :key="c"
                  type="button"
                  class="swatch"
                  :class="{ active: brushColor.toLowerCase() === c }"
                  :style="{ background: c }"
                  :title="c"
                  @click="brushColor = c; selectedOp && updateSelectedOpStyle({ color: c })"
                />
                <label class="color-custom" title="自定义颜色">
                  <input
                    v-model="brushColor"
                    type="color"
                    @change="selectedOp && updateSelectedOpStyle({ color: brushColor })"
                  />
                  <span>🎨</span>
                </label>
              </div>

              <div class="slider-row">
                <span>粗细 <b>{{ brushSize }}</b></span>
                <input
                  v-model.number="brushSize"
                  type="range"
                  min="1"
                  max="36"
                  step="1"
                  @change="selectedOp && updateSelectedOpStyle({ size: scaledStrokePx })"
                />
              </div>
              <div class="slider-row">
                <span>透明 <b>{{ Math.round(brushOpacity * 100) }}%</b></span>
                <input
                  v-model.number="brushOpacity"
                  type="range"
                  min="0.1"
                  max="1"
                  step="0.05"
                  @change="selectedOp && updateSelectedOpStyle({ opacity: brushOpacity })"
                />
              </div>

              <div class="board-opts">
                <label v-if="activeTool === 'rect' || activeTool === 'ellipse' || selectedOp?.tool === 'rect' || selectedOp?.tool === 'ellipse'" class="fill-chk">
                  <input
                    v-model="shapeFill"
                    type="checkbox"
                    @change="selectedOp && (selectedOp.tool === 'rect' || selectedOp.tool === 'ellipse') && updateSelectedOpStyle({ fill: shapeFill })"
                  />
                  <span>实心填充</span>
                </label>
                <div class="bg-pills" title="画板底图">
                  <button type="button" :class="{ active: boardBg === 'image' }" @click="boardBg = 'image'">原图</button>
                  <button type="button" :class="{ active: boardBg === 'white' }" @click="boardBg = 'white'">白底</button>
                  <button type="button" :class="{ active: boardBg === 'black' }" @click="boardBg = 'black'">黑底</button>
                </div>
              </div>
            </div>

            <div class="tool-section">
              <label>旋转与翻转</label>
              <div class="tool-buttons">
                <button @click="rotate90" title="旋转 90°">↺ 旋转 90°</button>
                <button @click="flip(true)" :class="{ active: flipH }">⇋ 水平翻转</button>
                <button @click="flip(false)" :class="{ active: flipV }">⇅ 垂直翻转</button>
              </div>
            </div>

            <div class="tool-section">
              <label>裁剪比例</label>
              <div class="aspect-grid">
                <button v-for="preset in aspectPresets" :key="preset.label"
                  :class="{ active: currentAspect === preset.label }"
                  @click="currentAspect = preset.label; applyAspect(preset)">{{ preset.label }}</button>
              </div>
              <button class="tool-btn-wide" :class="{ active: editing }" @click="toggleCropMode">
                {{ editing ? '✓ 完成裁剪' : '✂ 自由裁剪框' }}
              </button>
            </div>

            <div class="tool-section">
              <label>输出缩放</label>
              <div class="scale-pills">
                <button
                  v-for="pct in outputScalePresets"
                  :key="pct"
                  type="button"
                  :class="{ active: outputScalePercent === pct }"
                  @click="outputScalePercent = pct"
                >
                  {{ pct }}%
                </button>
              </div>
              <div class="slider-row">
                <span>比例 <b>{{ outputScalePercent }}%</b></span>
                <input v-model.number="outputScalePercent" type="range" min="10" max="400" step="5" />
              </div>
            </div>

            <div class="tool-section">
              <label>视图缩放</label>
              <div class="tool-buttons tool-buttons-row">
                <button @click="zoomImage(-0.2)">－</button>
                <span class="zoom-label">{{ Math.round(imgScale * 100) }}%</span>
                <button @click="zoomImage(0.2)" aria-label="放大"><StudioIcon name="plus"/></button>
              </div>
              <div class="tool-buttons-split">
                <button class="reset-btn" @click="resetZoom">自适应视图</button>
                <button class="reset-btn" @click="resetEdit">重置变换</button>
              </div>
            </div>

            <div class="tool-section save-section">
              <button class="primary-btn" :disabled="saving" @click="save">{{ saving ? '保存中…' : '保存为新素材' }}</button>
              <small class="hint">编辑与涂鸦结果将合并另存为新 PNG 素材，不覆盖原图</small>
            </div>
          </aside>

          <!-- 编辑画布 -->
          <div ref="containerRef" class="ie-stage">
            <div
              class="img-stage"
              :class="[`tool-${effectiveTool}`]"
              :style="{ width: stageW + 'px', height: stageH + 'px' }"
              @wheel.prevent="onStageWheel"
              @pointerdown="startImgDrag"
              @pointermove="moveImgDrag"
              @pointerup="endImgDrag"
              @pointercancel="endImgDrag"
            >
              <!-- img-wrap 应用旋转+翻转+视图缩放/平移 -->
              <div class="img-wrap" :style="{ width: rotatedSize.w * imgScale + 'px', height: rotatedSize.h * imgScale + 'px', transform: `translate(${imgX}px, ${imgY}px) rotate(${rotation}deg) scale(${flipH ? -1 : 1}, ${flipV ? -1 : 1})` }">
                <div
                  class="img-content"
                  :class="`bg-${boardBg}`"
                  :style="{ width: imgNatW * imgScale + 'px', height: imgNatH * imgScale + 'px' }"
                >
                  <img
                    v-if="srcUrl"
                    ref="imgRef"
                    :src="srcUrl"
                    :alt="resource?.filename"
                    :width="imgNatW"
                    :height="imgNatH"
                    :style="{ width: '100%', height: '100%', opacity: boardBg === 'image' ? 1 : 0 }"
                    draggable="false"
                    @load="onImageLoad"
                  />
                  <canvas
                    v-if="imgNatW"
                    ref="drawCanvasRef"
                    class="draw-canvas"
                    :width="imgNatW"
                    :height="imgNatH"
                  />
                  <!-- 矢量选中框（支持移动、8方向放大缩小、直线/箭头端点拖动、删除） -->
                  <div
                    v-if="imgNatW && selectedOp && selectedOpStageStyle && !editing"
                    class="vec-selection"
                    :style="selectedOpStageStyle"
                    @pointerdown.stop="beginVectorHandleDrag($event, 'move')"
                    @dblclick.stop="selectedOp.tool === 'text' && editSelectedTextOp()"
                  >
                    <div class="vec-mini-bar" @pointerdown.stop>
                      <button type="button" title="上移图层" @click="shiftSelectedOpOrder(1)">⬆</button>
                      <button type="button" title="下移图层" @click="shiftSelectedOpOrder(-1)">⬇</button>
                      <button type="button" title="复制" @click="duplicateSelectedOp">⧉</button>
                      <button v-if="selectedOp.tool === 'text'" type="button" title="编辑文字" @click="editSelectedTextOp">✎</button>
                      <button type="button" class="danger" title="删除 (Del)" @click="deleteSelectedOp">🗑</button>
                    </div>
                    <i class="v-handle nw" @pointerdown.stop="beginVectorHandleDrag($event, 'nw')"></i>
                    <i class="v-handle ne" @pointerdown.stop="beginVectorHandleDrag($event, 'ne')"></i>
                    <i class="v-handle sw" @pointerdown.stop="beginVectorHandleDrag($event, 'sw')"></i>
                    <i class="v-handle se" @pointerdown.stop="beginVectorHandleDrag($event, 'se')"></i>
                    <i class="v-handle n" @pointerdown.stop="beginVectorHandleDrag($event, 'n')"></i>
                    <i class="v-handle s" @pointerdown.stop="beginVectorHandleDrag($event, 's')"></i>
                    <i class="v-handle e" @pointerdown.stop="beginVectorHandleDrag($event, 'e')"></i>
                    <i class="v-handle w" @pointerdown.stop="beginVectorHandleDrag($event, 'w')"></i>
                  </div>
                  <template v-if="imgNatW && selectedLineEndpointStyles && !editing">
                    <i
                      class="vec-endpoint-handle"
                      :style="selectedLineEndpointStyles.start"
                      title="拖动起点"
                      @pointerdown.stop="beginVectorHandleDrag($event, 'start')"
                    />
                    <i
                      class="vec-endpoint-handle"
                      :style="selectedLineEndpointStyles.end"
                      title="拖动终点"
                      @pointerdown.stop="beginVectorHandleDrag($event, 'end')"
                    />
                  </template>
                  <div v-if="imgNatW && editing" class="crop-overlay" :style="cropStageStyle"
                    @pointerdown="startDrag($event, 'move')" @pointermove="onDrag" @pointerup="endDrag" @pointercancel="endDrag">
                    <i class="handle nw" @pointerdown.stop="startDrag($event, 'nw')" @pointermove.stop="onDrag" @pointerup.stop="endDrag" @pointercancel="endDrag"></i>
                    <i class="handle ne" @pointerdown.stop="startDrag($event, 'ne')" @pointermove.stop="onDrag" @pointerup.stop="endDrag" @pointercancel="endDrag"></i>
                    <i class="handle sw" @pointerdown.stop="startDrag($event, 'sw')" @pointermove.stop="onDrag" @pointerup.stop="endDrag" @pointercancel="endDrag"></i>
                    <i class="handle se" @pointerdown.stop="startDrag($event, 'se')" @pointermove.stop="onDrag" @pointerup.stop="endDrag" @pointercancel="endDrag"></i>
                    <i class="handle n" @pointerdown.stop="startDrag($event, 'n')" @pointermove.stop="onDrag" @pointerup.stop="endDrag" @pointercancel="endDrag"></i>
                    <i class="handle s" @pointerdown.stop="startDrag($event, 's')" @pointermove.stop="onDrag" @pointerup.stop="endDrag" @pointercancel="endDrag"></i>
                    <i class="handle e" @pointerdown.stop="startDrag($event, 'e')" @pointermove.stop="onDrag" @pointerup.stop="endDrag" @pointercancel="endDrag"></i>
                    <i class="handle w" @pointerdown.stop="startDrag($event, 'w')" @pointermove.stop="onDrag" @pointerup.stop="endDrag" @pointercancel="endDrag"></i>
                  </div>
                </div>
              </div>
            </div>

            <!-- 文本标注浮层输入框 -->
            <div
              v-if="pendingText"
              class="float-text-box"
              :style="{ left: pendingText.leftPx + 'px', top: pendingText.topPx + 'px' }"
              @pointerdown.stop
            >
              <input
                ref="textInputRef"
                v-model="pendingText.value"
                type="text"
                placeholder="输入标注文字 (Enter确认)"
                @keydown.enter.prevent="commitTextInput"
                @keydown.esc.prevent="cancelTextInput"
              />
              <button type="button" @click="commitTextInput">✓</button>
              <button type="button" @click="cancelTextInput">✕</button>
            </div>

            <div v-if="!srcUrl && !error" class="ie-loading">加载图片中…</div>
          </div>
        </div>
      </div>
    </div>
  </Teleport>
</template>

<style scoped>
.ie-overlay { position: fixed; inset: 0; z-index: 9999; background: rgba(0,0,0,.85); display: flex; align-items: center; justify-content: center; padding: 12px; }
.ie-panel { width: min(1260px, 100%); height: 92vh; background: #0d1424; border: 1px solid rgba(130,149,255,.25); border-radius: 16px; display: flex; flex-direction: column; overflow: hidden; }
.ie-panel > header { padding: 12px 18px; display: flex; align-items: center; justify-content: space-between; border-bottom: 1px solid var(--v2-border); flex-shrink: 0; }
.ie-panel > header b { display: block; color: #e8edff; font-size: 14px; }
.ie-panel > header small { color: #7a85a8; font-size: 11px; }
.close-btn { width: 34px; height: 34px; font-size: 16px; color: #c8d0ee; background: rgba(255,255,255,.06); border: 1px solid rgba(255,255,255,.12); border-radius: 8px; cursor: pointer; }
.ie-error { padding: 10px 16px; color: #ffdce1; background: rgba(255,127,145,.1); font-size: 13px; }
.ie-body { flex: 1; display: flex; min-height: 0; min-width: 0; }
.ie-tools { width: 256px; flex-shrink: 0; padding: 14px; display: flex; flex-direction: column; gap: 14px; border-right: 1px solid var(--v2-border); background: rgba(3,12,25,.4); overflow-y: auto; }
.tool-section { display: flex; flex-direction: column; gap: 8px; }
.tool-section label, .section-head label { font-size: 12px; color: #a0abc8; font-weight: 600; }
.section-head { display: flex; align-items: center; justify-content: space-between; }
.mini-tip { font-size: 10px; color: #6e7999; }

.draw-tools-grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 5px; }
.draw-tools-grid button {
  display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 2px;
  padding: 6px 4px; color: #c8d0ee; background: rgba(130,149,255,.08);
  border: 1px solid rgba(130,149,255,.18); border-radius: 8px; cursor: pointer;
}
.draw-tools-grid button span { font-size: 14px; line-height: 1.1; }
.draw-tools-grid button small { font-size: 10px; color: #95a0bf; }
.draw-tools-grid button:hover { background: rgba(130,149,255,.16); }
.draw-tools-grid button.active { color: #fff; background: rgba(130,149,255,.35); border-color: rgba(130,149,255,.72); }
.draw-tools-grid button.active small { color: #fff; }

.draw-history-row { display: grid; grid-template-columns: 1fr 1fr auto; gap: 5px; }
.draw-history-row button {
  padding: 5px 8px; font-size: 11px; color: #c8d0ee; background: rgba(255,255,255,.05);
  border: 1px solid rgba(130,149,255,.16); border-radius: 7px; cursor: pointer;
}
.draw-history-row button:hover:not(:disabled) { background: rgba(130,149,255,.16); }
.draw-history-row button:disabled { opacity: 0.35; cursor: not-allowed; }
.draw-history-row button.danger { color: #ff8a9b; }
.selected-vec-panel {
  display: grid; gap: 6px; padding: 7px 8px; border-radius: 8px;
  background: rgba(130,149,255,.12); border: 1px solid rgba(130,149,255,.35);
}
.svp-head { display: flex; align-items: center; justify-content: space-between; font-size: 11px; color: #dbe3ff; font-weight: 600; }
.svp-head button { padding: 2px 6px; font-size: 10px; border-radius: 5px; border: 1px solid rgba(130,149,255,.3); background: rgba(255,255,255,.06); color: #c8d0ee; cursor: pointer; }
.svp-acts { display: flex; flex-wrap: wrap; gap: 4px; }
.svp-acts button { flex: 1 1 auto; padding: 4px 5px; font-size: 10px; border-radius: 6px; border: 1px solid rgba(130,149,255,.22); background: rgba(13,20,36,.65); color: #dbe3ff; cursor: pointer; white-space: nowrap; }
.svp-acts button:hover { background: rgba(130,149,255,.25); }
.svp-acts button.danger { color: #ff8a9b; border-color: rgba(255,138,155,.35); }

.color-swatches { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; }
.swatch {
  width: 20px; height: 20px; padding: 0; border-radius: 50%;
  border: 2px solid rgba(255,255,255,.22); cursor: pointer; transition: transform .1s;
}
.swatch.active { transform: scale(1.16); border-color: #fff; box-shadow: 0 0 0 2px #8295ff; }
.color-custom { position: relative; width: 22px; height: 22px; display: grid; place-items: center; cursor: pointer; font-size: 13px; }
.color-custom input { position: absolute; inset: 0; opacity: 0; width: 100%; height: 100%; cursor: pointer; }

.slider-row { display: grid; grid-template-columns: 74px minmax(0, 1fr); align-items: center; gap: 8px; font-size: 11px; color: #95a0bf; }
.slider-row b { color: #e8edff; font-weight: 600; }
.slider-row input[type="range"] { width: 100%; accent-color: #8295ff; }

.board-opts { display: flex; flex-direction: column; gap: 6px; }
.fill-chk { display: flex; align-items: center; gap: 6px; font-size: 11px; color: #c8d0ee; cursor: pointer; }
.bg-pills { display: grid; grid-template-columns: repeat(3, 1fr); gap: 4px; }
.bg-pills button {
  padding: 5px 4px; font-size: 11px; color: #95a0bf; background: rgba(255,255,255,.04);
  border: 1px solid rgba(130,149,255,.16); border-radius: 6px; cursor: pointer;
}
.bg-pills button.active { color: #fff; background: rgba(130,149,255,.32); border-color: rgba(130,149,255,.6); font-weight: 600; }

.tool-buttons { display: flex; flex-direction: column; gap: 6px; }
.tool-buttons-row { flex-direction: row; align-items: center; }
.tool-buttons-row .zoom-label { flex: 1; text-align: center; font-size: 12px; color: #c8d0ee; }
.tool-buttons button { padding: 7px 10px; font-size: 12px; color: #c8d0ee; background: rgba(130,149,255,.08); border: 1px solid rgba(130,149,255,.18); border-radius: 8px; cursor: pointer; text-align: left; }
.tool-buttons button:hover { background: rgba(130,149,255,.16); }
.tool-buttons button.active { color: #fff; background: rgba(130,149,255,.35); }
.tool-buttons-split { display: grid; grid-template-columns: 1fr 1fr; gap: 6px; }

.aspect-grid { display: grid; grid-template-columns: repeat(4, 1fr); gap: 5px; }
.aspect-grid button { padding: 6px 4px; font-size: 11px; color: #c8d0ee; background: rgba(130,149,255,.08); border: 1px solid rgba(130,149,255,.18); border-radius: 7px; cursor: pointer; }
.aspect-grid button:hover { background: rgba(130,149,255,.16); }
.aspect-grid button.active { color: #fff; background: rgba(130,149,255,.35); border-color: rgba(130,149,255,.6); }
.scale-pills { display: grid; grid-template-columns: repeat(5, 1fr); gap: 4px; }
.scale-pills button { padding: 5px 2px; font-size: 11px; color: #c8d0ee; background: rgba(130,149,255,.08); border: 1px solid rgba(130,149,255,.18); border-radius: 6px; cursor: pointer; }
.scale-pills button:hover { background: rgba(130,149,255,.16); }
.scale-pills button.active { color: #fff; background: rgba(130,149,255,.35); border-color: rgba(130,149,255,.6); }
.reset-btn { padding: 6px 8px; font-size: 11px; color: #95a0bf; background: transparent; border: 1px solid rgba(130,149,255,.18); border-radius: 7px; cursor: pointer; }
.reset-btn:hover { color: #e8edff; background: rgba(130,149,255,.1); }
.tool-btn-wide { padding: 8px 12px; font-size: 12px; color: #c8d0ee; background: rgba(130,149,255,.1); border: 1px solid rgba(130,149,255,.2); border-radius: 8px; cursor: pointer; text-align: center; }
.tool-btn-wide:hover { background: rgba(130,149,255,.2); }
.tool-btn-wide.active { color: #fff; background: rgba(130,149,255,.36); border-color: rgba(130,149,255,.68); }
.save-section { margin-top: auto; padding-top: 4px; }
.primary-btn { padding: 10px; font-size: 13px; font-weight: 600; color: #fff; background: #456d68; border: 0; border-radius: 10px; cursor: pointer; }
.primary-btn:hover:not(:disabled) { filter: brightness(1.1); }
.primary-btn:disabled { opacity: 0.5; cursor: not-allowed; }
.hint { display: block; font-size: 11px; color: #7a85a8; line-height: 1.45; }

.ie-stage { flex: 1; display: flex; align-items: center; justify-content: center; overflow: hidden; padding: 16px; position: relative; background: repeating-conic-gradient(rgba(255,255,255,.02) 0% 25%, transparent 0% 50%) 50% / 24px 24px; min-height: 0; }
.img-stage { position: relative; display: flex; align-items: center; justify-content: center; touch-action: none; }
.img-stage.tool-select { cursor: default; }
.img-stage.tool-pan { cursor: grab; }
.img-stage.tool-pan:active { cursor: grabbing; }
.img-stage.tool-pen,
.img-stage.tool-eraser,
.img-stage.tool-line,
.img-stage.tool-arrow,
.img-stage.tool-rect,
.img-stage.tool-ellipse { cursor: crosshair; }
.img-stage.tool-text { cursor: text; }

.img-wrap { position: relative; transform-origin: center; flex-shrink: 0; display: flex; align-items: center; justify-content: center; }
.img-content { position: relative; flex-shrink: 0; }
.img-content.bg-white { background: #ffffff; }
.img-content.bg-black { background: #000000; }
.img-content img { display: block; user-select: none; }
.draw-canvas { position: absolute; inset: 0; width: 100%; height: 100%; pointer-events: none; }

.vec-selection {
  position: absolute; z-index: 14; border: 1.5px dashed #8295ff;
  box-shadow: 0 0 0 1px rgba(0, 0, 0, 0.45);
  cursor: move; touch-action: none;
}
.vec-mini-bar {
  position: absolute; left: 0; top: -30px; z-index: 16; display: flex; align-items: center; gap: 3px;
  padding: 2px 4px; border-radius: 7px; background: rgba(13, 20, 36, 0.94);
  border: 1px solid rgba(130, 149, 255, 0.45); box-shadow: 0 4px 12px rgba(0, 0, 0, 0.45);
}
.vec-mini-bar button {
  padding: 2px 5px; font-size: 11px; line-height: 1.2; border: 0; border-radius: 5px;
  background: transparent; color: #dbe3ff; cursor: pointer;
}
.vec-mini-bar button:hover { background: rgba(130, 149, 255, 0.25); }
.vec-mini-bar button.danger { color: #ff8a9b; }
.v-handle {
  position: absolute; width: 11px; height: 11px; border-radius: 2px;
  background: #fff; border: 2px solid #5e76ff; box-shadow: 0 1px 4px rgba(0,0,0,.5);
}
.v-handle.nw { top: -6px; left: -6px; cursor: nwse-resize; }
.v-handle.ne { top: -6px; right: -6px; cursor: nesw-resize; }
.v-handle.sw { bottom: -6px; left: -6px; cursor: nesw-resize; }
.v-handle.se { bottom: -6px; right: -6px; cursor: nwse-resize; }
.v-handle.n { top: -6px; left: 50%; margin-left: -6px; cursor: ns-resize; }
.v-handle.s { bottom: -6px; left: 50%; margin-left: -6px; cursor: ns-resize; }
.v-handle.e { right: -6px; top: 50%; margin-top: -6px; cursor: ew-resize; }
.v-handle.w { left: -6px; top: 50%; margin-top: -6px; cursor: ew-resize; }
.vec-endpoint-handle {
  position: absolute; z-index: 16; width: 13px; height: 13px; margin: -7px 0 0 -7px;
  border-radius: 50%; background: #ffcf5c; border: 2px solid #0d1424;
  box-shadow: 0 1px 6px rgba(0,0,0,.6); cursor: grab; touch-action: none;
}

.float-text-box {
  position: absolute; z-index: 20; display: flex; align-items: center; gap: 4px; padding: 4px 6px;
  background: rgba(13,20,36,.95); border: 1px solid #8295ff; border-radius: 8px;
  box-shadow: 0 8px 24px rgba(0,0,0,.5);
}
.float-text-box input {
  width: 170px; padding: 4px 8px; font-size: 12px; color: #fff; background: rgba(255,255,255,.08);
  border: 1px solid rgba(130,149,255,.3); border-radius: 6px; outline: none;
}
.float-text-box button {
  padding: 4px 8px; font-size: 12px; color: #e8edff; background: rgba(130,149,255,.25);
  border: 0; border-radius: 6px; cursor: pointer;
}

.crop-overlay { position: absolute; border: 2px solid #8295ff; box-shadow: 0 0 0 9999px rgba(0,0,0,.45); cursor: move; touch-action: none; }
.crop-overlay .handle { position: absolute; width: 16px; height: 16px; background: #8295ff; border: 2px solid #fff; border-radius: 50%; }
.crop-overlay .handle.nw { top: -8px; left: -8px; cursor: nwse-resize; }
.crop-overlay .handle.ne { top: -8px; right: -8px; cursor: nesw-resize; }
.crop-overlay .handle.sw { bottom: -8px; left: -8px; cursor: nesw-resize; }
.crop-overlay .handle.se { bottom: -8px; right: -8px; cursor: nwse-resize; }
.crop-overlay .handle.n { top: -8px; left: 50%; margin-left: -8px; cursor: ns-resize; }
.crop-overlay .handle.s { bottom: -8px; left: 50%; margin-left: -8px; cursor: ns-resize; }
.crop-overlay .handle.e { right: -8px; top: 50%; margin-top: -8px; cursor: ew-resize; }
.crop-overlay .handle.w { left: -8px; top: 50%; margin-top: -8px; cursor: ew-resize; }
.ie-loading { color: #7a85a8; font-size: 14px; }

@media (max-width: 760px) {
  .ie-body { flex-direction: column; }
  .ie-tools { width: 100%; max-height: 240px; flex-direction: row; overflow-x: auto; }
  .tool-section { min-width: 210px; }
}
</style>
