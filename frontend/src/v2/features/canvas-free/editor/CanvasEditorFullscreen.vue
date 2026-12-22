<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type {
  TimelineAspectRatio,
  TimelineAudioClip,
  TimelineOverlayClip,
  TimelineSubtitleClip,
  TimelineVideoClip,
} from '@/api/modules'
import type { ResourceItem } from '@/v2/features/assets/model'
import AssetPicker from '@/v2/components/AssetPicker.vue'
import { confirmDialog } from '@/v2/composables/useFeedback'
import { computeClampedGroupShiftDelta, encodeAudioRefKey, type AudioClipRef } from './batchOps'
import type { TimelineCompositor } from './TimelineCompositor'
import type { TimelineStore } from './useTimelineStore'
import {
  clampOverlayRect,
  clampVideoTrim,
  formatTimecode,
  OVERLAY_KIND_LABELS,
  TRANSITION_LABELS,
  videoClipDurationMs,
} from './types'
import ClipThumb from './ClipThumb.vue'
import ClipInspector from './ClipInspector.vue'
import SubtitleImportModal from './SubtitleImportModal.vue'

const props = defineProps<{
  open: boolean
  store: TimelineStore
  compositor: TimelineCompositor
  currentTimeMs: number
  playing: boolean
  buffering: boolean
  selectedCanvasCount: number
  hasEpisode?: boolean
}>()

const emit = defineEmits<{
  close: []
  openExport: []
  addSelectedFromCanvas: []
  locateNode: [nodeId: number]
}>()

const canvasEl = ref<HTMLCanvasElement | null>(null)
const stageBoxEl = ref<HTMLElement | null>(null)
const monitorPaneEl = ref<HTMLElement | null>(null)
const tlSurfaceEl = ref<HTMLElement | null>(null)
const versionMenuOpen = ref(false)
const assetPicker = ref<{
  type: 'video' | 'image' | 'audio' | 'sticker' | 'replaceSticker'
  audioRole?: 'bgm' | 'voice' | 'sfx'
  trackId?: string
  replaceClipId?: string
} | null>(null)
const subtitleImportOpen = ref(false)
const pxPerSec = ref(64)
const pxPerMs = computed(() => pxPerSec.value / 1000)

// ---- 剪辑台布局模式（横屏视频布局 / 竖屏视频布局） ----
type EditorWorkspaceLayout = 'landscape' | 'portrait'
const EDITOR_LAYOUT_KEY = 'comfy-editor-workspace-layout'

function readSavedLayout(): EditorWorkspaceLayout | null {
  try {
    const val = window.localStorage.getItem(EDITOR_LAYOUT_KEY)
    return val === 'portrait' || val === 'landscape' ? val : null
  } catch {
    return null
  }
}

const savedLayout = readSavedLayout()
const layoutManual = ref(savedLayout !== null)
const workspaceLayout = ref<EditorWorkspaceLayout>(
  savedLayout ?? (props.store.aspectRatio.value === '9:16' ? 'portrait' : 'landscape'),
)

// ---- 视频预览区自适应尺寸 & 缩放 ----
const stageBoxSize = ref({ width: 0, height: 0 })
const canvasSize = ref({
  width: props.compositor.getSnapshot().canvasWidth,
  height: props.compositor.getSnapshot().canvasHeight,
})
const stageDisplayMode = ref<'fit' | 'zoom'>('fit')
const stageZoom = ref(1)

function measureStageBox() {
  const el = stageBoxEl.value
  if (!el) return
  const rect = el.getBoundingClientRect()
  if (rect.width > 0 && rect.height > 0) {
    stageBoxSize.value = { width: rect.width, height: rect.height }
  }
}

function setWorkspaceLayout(next: EditorWorkspaceLayout) {
  workspaceLayout.value = next
  layoutManual.value = true
  try {
    window.localStorage.setItem(EDITOR_LAYOUT_KEY, next)
  } catch {
    // ignore storage failures
  }
  void nextTick(measureStageBox)
}

watch(
  () => [props.store.aspectRatio.value, canvasSize.value.width, canvasSize.value.height] as const,
  ([ratio, cw, ch]) => {
    if (layoutManual.value) return
    if (ratio === '9:16' || (ratio === 'source' && ch > cw)) {
      workspaceLayout.value = 'portrait'
    } else if (ratio === '16:9' || (ratio === 'source' && cw > ch)) {
      workspaceLayout.value = 'landscape'
    }
  },
)

const stageFitSize = computed(() => {
  const cw = Math.max(1, canvasSize.value.width)
  const ch = Math.max(1, canvasSize.value.height)
  const bw = Math.max(120, stageBoxSize.value.width - 8)
  const bh = Math.max(120, stageBoxSize.value.height - 8)
  if (stageBoxSize.value.width <= 0 || stageBoxSize.value.height <= 0) {
    return { width: cw, height: ch, scale: 1 }
  }
  const scale = Math.min(bw / cw, bh / ch)
  return {
    width: Math.max(80, Math.floor(cw * scale)),
    height: Math.max(80, Math.floor(ch * scale)),
    scale,
  }
})

const stageCanvasStyle = computed(() => {
  if (stageDisplayMode.value === 'zoom') {
    const w = Math.max(80, Math.round(canvasSize.value.width * stageZoom.value))
    const h = Math.max(80, Math.round(canvasSize.value.height * stageZoom.value))
    return { width: `${w}px`, height: `${h}px` }
  }
  if (stageBoxSize.value.width <= 0 || stageBoxSize.value.height <= 0) return undefined
  return {
    width: `${stageFitSize.value.width}px`,
    height: `${stageFitSize.value.height}px`,
  }
})

const stageScalePercent = computed(() =>
  Math.round((stageDisplayMode.value === 'zoom' ? stageZoom.value : stageFitSize.value.scale) * 100),
)

function enableAdaptiveFit() {
  stageDisplayMode.value = 'fit'
  stageZoom.value = stageFitSize.value.scale
  void nextTick(measureStageBox)
}

function stepStageZoom(delta: number) {
  const base = stageDisplayMode.value === 'zoom' ? stageZoom.value : stageFitSize.value.scale
  stageZoom.value = Math.max(0.25, Math.min(2.5, Math.round((base + delta) * 20) / 20))
  stageDisplayMode.value = 'zoom'
}

function onStageWheel(e: WheelEvent) {
  if (!props.store.timeline.value.video_clips.length) return
  stepStageZoom(e.deltaY < 0 ? 0.1 : -0.1)
}

function toggleContentFitMode() {
  const cur = props.store.timeline.value.canvas?.fit_mode === 'contain' ? 'contain' : 'cover'
  props.store.setCanvasFitMode(cur === 'contain' ? 'cover' : 'contain')
}

// ---- 全屏播放模式 ----
const playerFullscreen = ref(false)
const fsHudVisible = ref(true)
const fsScrubbing = ref(false)
let enteredNativeFs = false
let fsHudTimer: ReturnType<typeof setTimeout> | null = null
let canvasClickTimer: ReturnType<typeof setTimeout> | null = null

function clearFsHudTimer() {
  if (fsHudTimer) {
    clearTimeout(fsHudTimer)
    fsHudTimer = null
  }
}

function bumpFsHud() {
  fsHudVisible.value = true
  clearFsHudTimer()
  if (playerFullscreen.value && props.playing && !fsScrubbing.value) {
    fsHudTimer = setTimeout(() => {
      if (playerFullscreen.value && props.playing && !fsScrubbing.value) {
        fsHudVisible.value = false
      }
    }, 2600)
  }
}

function enterPlayerFullscreen(autoPlay = false) {
  if (!props.store.timeline.value.video_clips.length) return
  stageDisplayMode.value = 'fit'
  playerFullscreen.value = true
  bumpFsHud()
  if (autoPlay && !props.playing) {
    void props.compositor.play()
  }
  const el = monitorPaneEl.value
  if (el && typeof el.requestFullscreen === 'function' && document.fullscreenElement !== el) {
    void el.requestFullscreen().catch(() => {
      enteredNativeFs = false
    })
  }
  void nextTick(measureStageBox)
}

function exitPlayerFullscreen() {
  playerFullscreen.value = false
  fsScrubbing.value = false
  fsHudVisible.value = true
  clearFsHudTimer()
  const el = monitorPaneEl.value
  if (document.fullscreenElement && (!el || document.fullscreenElement === el)) {
    enteredNativeFs = false
    void document.exitFullscreen?.().catch(() => {})
  } else {
    enteredNativeFs = false
  }
  void nextTick(measureStageBox)
}

function togglePlayerFullscreen(autoPlayWhenEntering = false) {
  if (playerFullscreen.value) exitPlayerFullscreen()
  else enterPlayerFullscreen(autoPlayWhenEntering)
}

function onDocumentFullscreenChange() {
  const el = monitorPaneEl.value
  if (el && document.fullscreenElement === el) {
    enteredNativeFs = true
    void nextTick(measureStageBox)
  } else if (enteredNativeFs && playerFullscreen.value) {
    enteredNativeFs = false
    playerFullscreen.value = false
    fsScrubbing.value = false
    fsHudVisible.value = true
    clearFsHudTimer()
    void nextTick(measureStageBox)
  }
}

function onStageCanvasClick() {
  if (canvasClickTimer) {
    clearTimeout(canvasClickTimer)
    canvasClickTimer = null
  }
  canvasClickTimer = setTimeout(() => {
    canvasClickTimer = null
    props.compositor.togglePlay()
    if (playerFullscreen.value) bumpFsHud()
  }, 190)
}

function onStageCanvasDblClick() {
  if (canvasClickTimer) {
    clearTimeout(canvasClickTimer)
    canvasClickTimer = null
  }
  togglePlayerFullscreen(true)
}

function onFsScrubDown() {
  fsScrubbing.value = true
  if (props.playing) props.compositor.pause()
  bumpFsHud()
}

function onFsScrubInput(e: Event) {
  const ms = Number((e.target as HTMLInputElement).value)
  if (Number.isFinite(ms)) void props.compositor.seek(ms)
  bumpFsHud()
}

function onFsScrubUp() {
  fsScrubbing.value = false
  bumpFsHud()
}

watch(
  () => [props.playing, playerFullscreen.value] as const,
  ([isPlaying, isFs]) => {
    if (!isFs) {
      clearFsHudTimer()
      return
    }
    if (!isPlaying) {
      fsHudVisible.value = true
      clearFsHudTimer()
    } else {
      bumpFsHud()
    }
  },
)

watch(
  () => props.open,
  (isOpen) => {
    if (!isOpen && playerFullscreen.value) exitPlayerFullscreen()
  },
)

let stageRo: ResizeObserver | null = null
watch(
  () => [props.open, stageBoxEl.value] as const,
  ([isOpen, el]) => {
    stageRo?.disconnect()
    stageRo = null
    if (isOpen && el) {
      void nextTick(measureStageBox)
      if (typeof ResizeObserver !== 'undefined') {
        stageRo = new ResizeObserver(() => measureStageBox())
        stageRo.observe(el)
      }
    }
  },
  { immediate: true },
)

watch(
  () => [props.open, canvasEl.value] as const,
  ([isOpen, el]) => {
    if (isOpen && el) {
      props.compositor.mount(el)
    } else if (!isOpen) {
      props.compositor.mount(null)
    }
  },
  { immediate: true },
)

const totalTrackWidth = computed(() =>
  Math.max(760, Math.ceil(props.store.durationMs.value * pxPerMs.value + 180)),
)

const rulerTicks = computed(() => {
  const stepSec = pxPerSec.value >= 100 ? 1 : pxPerSec.value >= 50 ? 2 : 5
  const maxSec = Math.max(10, Math.ceil((props.store.durationMs.value + 3000) / 1000))
  const ticks: Array<{ sec: number; left: number; label: string }> = []
  for (let s = 0; s <= maxSec; s += stepSec) {
    const mins = Math.floor(s / 60)
    const rem = s % 60
    ticks.push({
      sec: s,
      left: s * 1000 * pxPerMs.value,
      label: `${String(mins).padStart(2, '0')}:${String(rem).padStart(2, '0')}`,
    })
  }
  return ticks
})

const playheadEl = ref<HTMLElement | null>(null)
const playheadLeft = computed(() => props.currentTimeMs * pxPerMs.value)

// ---- Ruler scrubbing ----
const timelineScrollEl = ref<HTMLElement | null>(null)

function seekFromPointerEvent(e: PointerEvent) {
  const el = timelineScrollEl.value
  if (!el) return
  const rect = el.getBoundingClientRect()
  const x = e.clientX - rect.left + el.scrollLeft - 96 // 96px = track header column width
  const ms = Math.max(0, Math.min(props.store.durationMs.value, x / pxPerMs.value))
  void props.compositor.seek(ms)
}

function onRulerPointerDown(e: PointerEvent) {
  if (e.button !== 0) return
  if (props.playing) props.compositor.pause()
  seekFromPointerEvent(e)
  const onMove = (ev: PointerEvent) => seekFromPointerEvent(ev)
  const onUp = () => {
    window.removeEventListener('pointermove', onMove)
    window.removeEventListener('pointerup', onUp)
  }
  window.addEventListener('pointermove', onMove)
  window.addEventListener('pointerup', onUp)
}

// ---- Clip Multi-Select & Reorder ----
const dragFromIdx = ref<number | null>(null)
const dragOverIdx = ref<number | null>(null)
const marqueeBox = ref<{ left: number; top: number; width: number; height: number } | null>(null)
let suppressNextLaneClick = false

function onVideoClipClick(clipId: string, startMs: number, e: MouseEvent) {
  if (e.ctrlKey || e.metaKey) {
    props.store.selectVideoClip(clipId, 'toggle')
  } else if (e.shiftKey) {
    props.store.selectVideoClip(clipId, 'range')
  } else {
    props.store.selectVideoClip(clipId, 'replace')
    void props.compositor.seek(startMs)
  }
}

function onTrackLaneClick() {
  if (suppressNextLaneClick) {
    suppressNextLaneClick = false
    return
  }
  props.store.clearSelection()
}

function rectsIntersect(
  a: { left: number; right: number; top: number; bottom: number },
  b: { left: number; right: number; top: number; bottom: number },
): boolean {
  return a.left <= b.right && a.right >= b.left && a.top <= b.bottom && a.bottom >= b.top
}

function onTimelineMarqueeStart(e: PointerEvent) {
  if (e.button !== 0) return
  const targetEl = e.target as HTMLElement | null
  if (
    !targetEl ||
    targetEl.closest('.tl-clip, .audio-clip, .sub-clip, .tr-junction, .trim-handle, .track-label, .ruler-row')
  ) {
    return
  }
  const surface = tlSurfaceEl.value
  const scroll = timelineScrollEl.value
  if (!surface || !scroll) return

  const additive = e.ctrlKey || e.metaKey || e.shiftKey
  const baseVideoIds = additive ? [...props.store.selectedVideoIds.value] : []
  const baseAudioRefs = additive ? [...props.store.selectedAudioRefs.value] : []
  const baseSubtitleIds = additive ? [...props.store.selectedSubtitleIds.value] : []

  const startX = e.clientX
  const startY = e.clientY
  let active = false
  let rafId = 0
  let latestEvent: PointerEvent | null = null

  // 框选开始时一次性快照所有元素矩形，避免 pointermove 期间每像素 DOM 查询与强制回流
  const baseOverlayIds = additive ? [...props.store.selectedOverlayIds.value] : []
  let cachedSurfaceRect: DOMRect | null = null
  let cachedVideoRects: Array<{ id: string; rect: DOMRect }> = []
  let cachedAudioRects: Array<{ trackId: string; clipId: string; rect: DOMRect }> = []
  let cachedSubtitleRects: Array<{ id: string; rect: DOMRect }> = []
  let cachedOverlayRects: Array<{ id: string; rect: DOMRect }> = []

  const captureRects = () => {
    cachedSurfaceRect = surface.getBoundingClientRect()
    cachedVideoRects = []
    scroll.querySelectorAll<HTMLElement>('.tl-clip[data-clip-id]').forEach((el) => {
      const cid = el.dataset.clipId
      if (cid) cachedVideoRects.push({ id: cid, rect: el.getBoundingClientRect() })
    })
    cachedAudioRects = []
    scroll.querySelectorAll<HTMLElement>('.audio-clip[data-clip-id][data-track-id]').forEach((el) => {
      const cid = el.dataset.clipId
      const tid = el.dataset.trackId
      if (cid && tid) cachedAudioRects.push({ trackId: tid, clipId: cid, rect: el.getBoundingClientRect() })
    })
    cachedSubtitleRects = []
    scroll.querySelectorAll<HTMLElement>('.sub-clip[data-sub-id]').forEach((el) => {
      const sid = el.dataset.subId
      if (sid) cachedSubtitleRects.push({ id: sid, rect: el.getBoundingClientRect() })
    })
    cachedOverlayRects = []
    scroll.querySelectorAll<HTMLElement>('.ov-clip[data-ov-id]').forEach((el) => {
      const oid = el.dataset.ovId
      if (oid) cachedOverlayRects.push({ id: oid, rect: el.getBoundingClientRect() })
    })
  }

  const updateFromEvent = (ev: PointerEvent) => {
    const sRect = cachedSurfaceRect || surface.getBoundingClientRect()
    const x1 = Math.min(startX, ev.clientX)
    const x2 = Math.max(startX, ev.clientX)
    const y1 = Math.min(startY, ev.clientY)
    const y2 = Math.max(startY, ev.clientY)
    marqueeBox.value = {
      left: Math.max(96, x1 - sRect.left),
      top: Math.max(26, y1 - sRect.top),
      width: Math.max(1, x2 - x1),
      height: Math.max(1, y2 - y1),
    }

    const box = { left: x1, right: x2, top: y1, bottom: y2 }
    const videoIds = new Set<string>(baseVideoIds)
    const audioMap = new Map<string, AudioClipRef>(
      baseAudioRefs.map((r) => [encodeAudioRefKey(r.trackId, r.clipId), r]),
    )
    const subtitleIds = new Set<string>(baseSubtitleIds)
    const overlayIds = new Set<string>(baseOverlayIds)

    for (const item of cachedVideoRects) {
      if (rectsIntersect(box, item.rect)) videoIds.add(item.id)
    }
    for (const item of cachedAudioRects) {
      if (rectsIntersect(box, item.rect)) {
        audioMap.set(encodeAudioRefKey(item.trackId, item.clipId), { trackId: item.trackId, clipId: item.clipId })
      }
    }
    for (const item of cachedSubtitleRects) {
      if (rectsIntersect(box, item.rect)) subtitleIds.add(item.id)
    }
    for (const item of cachedOverlayRects) {
      if (rectsIntersect(box, item.rect)) overlayIds.add(item.id)
    }

    props.store.setMarqueeSelection({
      videoIds: [...videoIds],
      audioRefs: [...audioMap.values()],
      subtitleIds: [...subtitleIds],
      overlayIds: [...overlayIds],
    })
  }

  const onMove = (ev: PointerEvent) => {
    if (!active) {
      if (Math.hypot(ev.clientX - startX, ev.clientY - startY) < 5) return
      active = true
      suppressNextLaneClick = true
      if (props.playing) props.compositor.pause()
      captureRects()
    }
    latestEvent = ev
    if (!rafId) {
      rafId = requestAnimationFrame(() => {
        rafId = 0
        if (latestEvent) updateFromEvent(latestEvent)
      })
    }
  }

  const onUp = () => {
    if (rafId) {
      cancelAnimationFrame(rafId)
      rafId = 0
    }
    window.removeEventListener('pointermove', onMove)
    window.removeEventListener('pointerup', onUp)
    marqueeBox.value = null
    if (active) {
      setTimeout(() => {
        suppressNextLaneClick = false
      }, 40)
    }
  }

  window.addEventListener('pointermove', onMove)
  window.addEventListener('pointerup', onUp)
}

function onClipDragStart(idx: number, e: DragEvent) {
  if (trimPreview.value) {
    e.preventDefault()
    return
  }
  const clip = props.store.timeline.value.video_clips[idx]
  if (clip && !props.store.isVideoClipSelected(clip.id)) {
    props.store.selectVideoClip(clip.id, 'replace')
  }
  if (props.playing) props.compositor.pause()
  dragFromIdx.value = idx
  if (e.dataTransfer) {
    e.dataTransfer.effectAllowed = 'move'
    e.dataTransfer.setData('text/plain', String(idx))
  }
}

function onClipDrop(idx: number) {
  if (dragFromIdx.value != null && dragFromIdx.value !== idx) {
    props.store.moveVideoClipSelection(dragFromIdx.value, idx)
  }
  dragFromIdx.value = null
  dragOverIdx.value = null
}

// ---- Left / Right Edge Trim Dragging ----
const trimPreview = ref<{ clipId: string; startMs: number; endMs: number; durMs: number } | null>(null)

function startEdgeTrim(clip: TimelineVideoClip, edge: 'left' | 'right', e: PointerEvent) {
  if (clip.media_type !== 'video') return
  e.stopPropagation()
  e.preventDefault()
  if (props.playing) props.compositor.pause()
  props.store.selection.value = { kind: 'video', clipId: clip.id }
  const startX = e.clientX
  const origStart = clip.trim_start_ms ?? 0
  const origEnd = clip.trim_end_ms ?? clip.source_duration_ms ?? 5000
  const speed = Number(clip.speed ?? 1) || 1
  const freeze = Number(clip.freeze_frame_ms ?? 0) || 0

  trimPreview.value = {
    clipId: clip.id,
    startMs: origStart,
    endMs: origEnd,
    durMs: Math.round((origEnd - origStart) / speed) + freeze,
  }

  const onMove = (ev: PointerEvent) => {
    const deltaMs = ((ev.clientX - startX) / pxPerMs.value) * speed
    const clamped =
      edge === 'left'
        ? clampVideoTrim(clip, origStart + deltaMs, origEnd)
        : clampVideoTrim(clip, origStart, origEnd + deltaMs)
    trimPreview.value = {
      clipId: clip.id,
      startMs: clamped.trim_start_ms,
      endMs: clamped.trim_end_ms,
      durMs: Math.round((clamped.trim_end_ms - clamped.trim_start_ms) / speed) + freeze,
    }
  }
  const onUp = () => {
    window.removeEventListener('pointermove', onMove)
    window.removeEventListener('pointerup', onUp)
    const final = trimPreview.value
    trimPreview.value = null
    if (final && (final.startMs !== origStart || final.endMs !== origEnd)) {
      props.store.trimVideoClip(clip.id, final.startMs, final.endMs)
    }
  }
  window.addEventListener('pointermove', onMove)
  window.addEventListener('pointerup', onUp)
}

function clipWidthPx(clip: TimelineVideoClip): number {
  if (trimPreview.value && trimPreview.value.clipId === clip.id) {
    return Math.max(28, trimPreview.value.durMs * pxPerMs.value)
  }
  return Math.max(28, videoClipDurationMs(clip) * pxPerMs.value)
}

// ---- Horizontal Drag Move (single + multi) for Audio & Subtitle Clips ----
const audioGroupDeltaMs = ref<number | null>(null)
function startAudioDrag(trackId: string, ac: TimelineAudioClip, e: PointerEvent) {
  if (e.button !== 0) return
  e.stopPropagation()
  if (e.ctrlKey || e.metaKey) {
    props.store.selectAudioClip(trackId, ac.id, 'toggle')
    return
  }
  if (e.shiftKey) {
    props.store.selectAudioClip(trackId, ac.id, 'range')
    return
  }
  if (props.playing) props.compositor.pause()

  const alreadyInMulti =
    props.store.isAudioClipSelected(trackId, ac.id) && props.store.selectedAudioRefs.value.length > 1
  if (!alreadyInMulti) {
    props.store.selectAudioClip(trackId, ac.id, 'replace')
  }

  const starts = alreadyInMulti
    ? props.store.selectedAudioItems.value.map((x) => x.clip.start_ms)
    : [ac.start_ms]
  const startX = e.clientX
  let hasMoved = false
  let curDelta = 0

  const onMove = (ev: PointerEvent) => {
    if (!hasMoved && Math.abs(ev.clientX - startX) < 4) return
    hasMoved = true
    curDelta = computeClampedGroupShiftDelta(starts, (ev.clientX - startX) / pxPerMs.value)
    audioGroupDeltaMs.value = curDelta
  }
  const onUp = () => {
    window.removeEventListener('pointermove', onMove)
    window.removeEventListener('pointerup', onUp)
    audioGroupDeltaMs.value = null
    if (!hasMoved) {
      if (alreadyInMulti) props.store.selectAudioClip(trackId, ac.id, 'replace')
      return
    }
    if (curDelta !== 0) {
      if (alreadyInMulti) {
        props.store.shiftSelectedAudioClipsBy(curDelta, '批量移动音频位置')
      } else {
        props.store.updateAudioClip(trackId, ac.id, { start_ms: Math.max(0, ac.start_ms + curDelta) }, '移动音频时间位置')
      }
    }
  }
  window.addEventListener('pointermove', onMove)
  window.addEventListener('pointerup', onUp)
}

const subGroupDeltaMs = ref<number | null>(null)
function startSubtitleDrag(sc: TimelineSubtitleClip, e: PointerEvent) {
  if (e.button !== 0) return
  e.stopPropagation()
  if (e.ctrlKey || e.metaKey) {
    props.store.selectSubtitleClip(sc.id, 'toggle')
    return
  }
  if (e.shiftKey) {
    props.store.selectSubtitleClip(sc.id, 'range')
    return
  }
  if (props.playing) props.compositor.pause()

  const alreadyInMulti =
    props.store.isSubtitleClipSelected(sc.id) && props.store.selectedSubtitleIds.value.length > 1
  if (!alreadyInMulti) {
    props.store.selectSubtitleClip(sc.id, 'replace')
    void props.compositor.seek(sc.start_ms + 50)
  }

  const starts = alreadyInMulti
    ? props.store.selectedSubtitles.value.map((s) => s.start_ms)
    : [sc.start_ms]
  const startX = e.clientX
  const span = sc.end_ms - sc.start_ms
  let hasMoved = false
  let curDelta = 0

  const onMove = (ev: PointerEvent) => {
    if (!hasMoved && Math.abs(ev.clientX - startX) < 4) return
    hasMoved = true
    curDelta = computeClampedGroupShiftDelta(starts, (ev.clientX - startX) / pxPerMs.value)
    subGroupDeltaMs.value = curDelta
  }
  const onUp = () => {
    window.removeEventListener('pointermove', onMove)
    window.removeEventListener('pointerup', onUp)
    subGroupDeltaMs.value = null
    if (!hasMoved) {
      if (alreadyInMulti) {
        props.store.selectSubtitleClip(sc.id, 'replace')
        void props.compositor.seek(sc.start_ms + 50)
      }
      return
    }
    if (curDelta !== 0) {
      if (alreadyInMulti) {
        props.store.shiftSelectedSubtitleClipsBy(curDelta, '批量移动字幕时间位置')
      } else {
        const nextStart = Math.max(0, sc.start_ms + curDelta)
        props.store.updateSubtitleClip(sc.id, { start_ms: nextStart, end_ms: nextStart + span }, '移动字幕时间位置')
      }
    }
  }
  window.addEventListener('pointermove', onMove)
  window.addEventListener('pointerup', onUp)
}

// ---- Interactive Overlay Stage Move/Resize + Timeline Drag/Trim ----
const overlayStageFrameEl = ref<HTMLElement | null>(null)
const overlayStagePreview = ref<{ clipId: string; x: number; y: number; w: number; h: number } | null>(null)

const activeStageOverlays = computed(() => {
  const ms = props.currentTimeMs
  return props.store.overlayClips.value.filter((o) => ms >= o.start_ms && ms <= o.end_ms)
})

function overlayBoxStyle(ov: TimelineOverlayClip) {
  const rect = overlayStagePreview.value?.clipId === ov.id ? overlayStagePreview.value : ov
  return {
    left: `${rect.x * 100}%`,
    top: `${rect.y * 100}%`,
    width: `${rect.w * 100}%`,
    height: `${rect.h * 100}%`,
  }
}

function startStageOverlayDrag(
  ov: TimelineOverlayClip,
  mode: 'move' | 'nw' | 'ne' | 'sw' | 'se',
  e: PointerEvent,
) {
  if (e.button !== 0 || playerFullscreen.value) return
  e.stopPropagation()
  e.preventDefault()
  if (props.playing) props.compositor.pause()
  props.store.selectOverlayClip(ov.id, 'replace')

  const frame = overlayStageFrameEl.value
  if (!frame) return
  const fRect = frame.getBoundingClientRect()
  if (fRect.width <= 0 || fRect.height <= 0) return

  const startX = e.clientX
  const startY = e.clientY
  const orig = { x: ov.x, y: ov.y, w: ov.w, h: ov.h }
  let moved = false
  let cur = { ...orig }

  const onMove = (ev: PointerEvent) => {
    const dx = (ev.clientX - startX) / fRect.width
    const dy = (ev.clientY - startY) / fRect.height
    if (!moved && Math.hypot(ev.clientX - startX, ev.clientY - startY) < 3) return
    moved = true

    if (mode === 'move') {
      cur = clampOverlayRect({
        x: Math.max(0, Math.min(1 - orig.w, orig.x + dx)),
        y: Math.max(0, Math.min(1 - orig.h, orig.y + dy)),
        w: orig.w,
        h: orig.h,
      })
    } else {
      let left = orig.x
      let top = orig.y
      let right = orig.x + orig.w
      let bottom = orig.y + orig.h
      const minFrac = 0.05
      if (mode.includes('w')) left = Math.max(0, Math.min(right - minFrac, orig.x + dx))
      if (mode.includes('e')) right = Math.min(1, Math.max(left + minFrac, orig.x + orig.w + dx))
      if (mode.includes('n')) top = Math.max(0, Math.min(bottom - minFrac, orig.y + dy))
      if (mode.includes('s')) bottom = Math.min(1, Math.max(top + minFrac, orig.y + orig.h + dy))
      cur = clampOverlayRect({ x: left, y: top, w: right - left, h: bottom - top })
    }
    overlayStagePreview.value = { clipId: ov.id, ...cur }
    props.compositor.setTransientOverlay(overlayStagePreview.value)
  }

  const onUp = () => {
    window.removeEventListener('pointermove', onMove)
    window.removeEventListener('pointerup', onUp)
    overlayStagePreview.value = null
    props.compositor.setTransientOverlay(null)
    if (moved) {
      props.store.updateOverlayClip(ov.id, cur, mode === 'move' ? '移动叠加层画面位置' : '调整叠加层尺寸')
    }
  }

  window.addEventListener('pointermove', onMove)
  window.addEventListener('pointerup', onUp)
}

const ovGroupDeltaMs = ref<number | null>(null)
const ovTrimPreview = ref<{ clipId: string; startMs: number; endMs: number } | null>(null)

function startOverlayDrag(ov: TimelineOverlayClip, e: PointerEvent) {
  if (e.button !== 0 || ovTrimPreview.value) return
  e.stopPropagation()
  if (e.ctrlKey || e.metaKey) {
    props.store.selectOverlayClip(ov.id, 'toggle')
    return
  }
  if (e.shiftKey) {
    props.store.selectOverlayClip(ov.id, 'range')
    return
  }
  if (props.playing) props.compositor.pause()

  const alreadyInMulti =
    props.store.isOverlayClipSelected(ov.id) && props.store.selectedOverlayIds.value.length > 1
  if (!alreadyInMulti) {
    props.store.selectOverlayClip(ov.id, 'replace')
    void props.compositor.seek(ov.start_ms + 50)
  }

  const starts = alreadyInMulti
    ? props.store.selectedOverlays.value.map((o) => o.start_ms)
    : [ov.start_ms]
  const startX = e.clientX
  const span = ov.end_ms - ov.start_ms
  let hasMoved = false
  let curDelta = 0

  const onMove = (ev: PointerEvent) => {
    if (!hasMoved && Math.abs(ev.clientX - startX) < 4) return
    hasMoved = true
    curDelta = computeClampedGroupShiftDelta(starts, (ev.clientX - startX) / pxPerMs.value)
    ovGroupDeltaMs.value = curDelta
  }
  const onUp = () => {
    window.removeEventListener('pointermove', onMove)
    window.removeEventListener('pointerup', onUp)
    ovGroupDeltaMs.value = null
    if (!hasMoved) {
      if (alreadyInMulti) {
        props.store.selectOverlayClip(ov.id, 'replace')
        void props.compositor.seek(ov.start_ms + 50)
      }
      return
    }
    if (curDelta !== 0) {
      if (alreadyInMulti) {
        props.store.shiftSelectedOverlayClipsBy(curDelta, '批量移动叠加层时间')
      } else {
        const nextStart = Math.max(0, ov.start_ms + curDelta)
        props.store.updateOverlayClip(ov.id, { start_ms: nextStart, end_ms: nextStart + span }, '移动叠加层时间位置')
      }
    }
  }
  window.addEventListener('pointermove', onMove)
  window.addEventListener('pointerup', onUp)
}

function startEdgeOverlayTrim(ov: TimelineOverlayClip, edge: 'left' | 'right', e: PointerEvent) {
  e.stopPropagation()
  e.preventDefault()
  if (props.playing) props.compositor.pause()
  props.store.selectOverlayClip(ov.id, 'replace')
  const startX = e.clientX
  const origStart = ov.start_ms
  const origEnd = ov.end_ms
  ovTrimPreview.value = { clipId: ov.id, startMs: origStart, endMs: origEnd }

  const onMove = (ev: PointerEvent) => {
    const deltaMs = (ev.clientX - startX) / pxPerMs.value
    const minSpan = 150
    const nextStart = edge === 'left' ? Math.max(0, Math.min(origEnd - minSpan, Math.round(origStart + deltaMs))) : origStart
    const nextEnd = edge === 'right' ? Math.max(origStart + minSpan, Math.round(origEnd + deltaMs)) : origEnd
    ovTrimPreview.value = { clipId: ov.id, startMs: nextStart, endMs: nextEnd }
  }
  const onUp = () => {
    window.removeEventListener('pointermove', onMove)
    window.removeEventListener('pointerup', onUp)
    const fin = ovTrimPreview.value
    ovTrimPreview.value = null
    if (fin && (fin.startMs !== origStart || fin.endMs !== origEnd)) {
      props.store.updateOverlayClip(ov.id, { start_ms: fin.startMs, end_ms: fin.endMs }, '调整叠加层时长')
    }
  }
  window.addEventListener('pointermove', onMove)
  window.addEventListener('pointerup', onUp)
}

// ---- Version actions ----
async function onCreateVersion(duplicate: boolean) {
  versionMenuOpen.value = false
  await props.store.createVersion({ duplicate })
}

async function onRenameVersion() {
  versionMenuOpen.value = false
  const next = window.prompt('输入剪辑版本名称', props.store.title.value)
  if (next && next.trim()) await props.store.renameActiveVersion(next)
}

async function onDeleteVersion(id: number) {
  versionMenuOpen.value = false
  const ok = await confirmDialog({
    title: '删除剪辑版本',
    message: '确认删除该剪辑版本吗？不会影响画布上的原素材。',
    confirmText: '删除',
    tone: 'danger',
  })
  if (ok) await props.store.deleteVersion(id)
}

async function onLibraryPick(items: ResourceItem[]) {
  const picker = assetPicker.value
  assetPicker.value = null
  if (!picker || !items.length) return
  if (picker.type === 'audio') {
    await props.store.addAudioToTrack(items, picker.trackId, picker.audioRole || 'bgm', Math.round(props.currentTimeMs))
  } else if (picker.type === 'sticker') {
    await props.store.addStickerOverlay(items, Math.round(props.currentTimeMs))
  } else if (picker.type === 'replaceSticker') {
    if (picker.replaceClipId) {
      props.store.updateOverlayClip(
        picker.replaceClipId,
        { resource_id: items[0].id, title: items[0].filename },
        '替换贴图素材',
      )
    }
  } else {
    await props.store.addLibraryResources(items, picker.type)
  }
}

// ---- Keyboard shortcuts inside Fullscreen Editor ----
function onEditorKey(e: KeyboardEvent) {
  if (!props.open || assetPicker.value || subtitleImportOpen.value) return
  if (document.querySelector('[aria-modal="true"] .export-modal')) return
  const t = e.target as HTMLElement | null
  if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT' || t.isContentEditable)) {
    return
  }
  const mod = e.ctrlKey || e.metaKey
  if (mod && e.key.toLowerCase() === 'a') {
    if (!playerFullscreen.value) {
      e.preventDefault()
      e.stopImmediatePropagation()
      props.store.selectAllVideoClips()
    }
  } else if (mod && e.key.toLowerCase() === 'z' && !e.shiftKey) {
    e.preventDefault()
    e.stopImmediatePropagation()
    props.store.undo()
  } else if (mod && (e.key.toLowerCase() === 'y' || (e.key.toLowerCase() === 'z' && e.shiftKey))) {
    e.preventDefault()
    e.stopImmediatePropagation()
    props.store.redo()
  } else if (e.code === 'Space') {
    e.preventDefault()
    e.stopImmediatePropagation()
    props.compositor.togglePlay()
    if (playerFullscreen.value) bumpFsHud()
  } else if (!mod && e.key.toLowerCase() === 'f') {
    e.preventDefault()
    e.stopImmediatePropagation()
    togglePlayerFullscreen(false)
  } else if (!mod && e.key.toLowerCase() === 's' && !playerFullscreen.value) {
    e.preventDefault()
    e.stopImmediatePropagation()
    props.store.splitAtPlayhead(props.currentTimeMs)
  } else if ((e.key === 'Delete' || e.key === 'Backspace') && !playerFullscreen.value) {
    if (props.store.totalSelectedCount.value <= 0) return
    e.preventDefault()
    e.stopImmediatePropagation()
    props.store.removeSelectedItems()
  } else if (e.key === 'Escape') {
    e.preventDefault()
    e.stopImmediatePropagation()
    if (playerFullscreen.value) exitPlayerFullscreen()
    else emit('close')
  }
}

let unsubCompositor: (() => void) | null = null

onMounted(() => {
  window.addEventListener('keydown', onEditorKey, true)
  document.addEventListener('fullscreenchange', onDocumentFullscreenChange)
  unsubCompositor = props.compositor.onUpdate((st) => {
    if (canvasSize.value.width !== st.canvasWidth || canvasSize.value.height !== st.canvasHeight) {
      canvasSize.value = { width: st.canvasWidth, height: st.canvasHeight }
    }
    // 60fps 播放游标走合成层 transform 直写，不触发 Vue 全树重渲染
    if (playheadEl.value) {
      playheadEl.value.style.transform = `translate3d(${st.currentTimeMs * pxPerMs.value + 96}px, 0, 0)`
    }
  })
})
onBeforeUnmount(() => {
  window.removeEventListener('keydown', onEditorKey, true)
  document.removeEventListener('fullscreenchange', onDocumentFullscreenChange)
  clearFsHudTimer()
  if (canvasClickTimer) {
    clearTimeout(canvasClickTimer)
    canvasClickTimer = null
  }
  stageRo?.disconnect()
  stageRo = null
  unsubCompositor?.()
  unsubCompositor = null
  props.compositor.mount(null)
})
</script>

<template>
  <Teleport to="body">
    <div
      v-if="open"
      class="editor-fs v2-theme"
      :class="`layout-${workspaceLayout}`"
      role="dialog"
      aria-label="全屏视频剪辑台"
      @click="versionMenuOpen = false"
    >
      <!-- Top Studio Header -->
      <header class="fs-bar">
        <div class="fs-left">
          <button type="button" class="btn-back" @click="emit('close')">‹ 返回画布</button>

          <div class="ver-wrap" @click.stop>
            <button type="button" class="ver-btn" @click="versionMenuOpen = !versionMenuOpen">
              🎬 {{ store.title.value }} ▾
            </button>
            <div v-if="versionMenuOpen" class="ver-menu">
              <button
                v-for="v in store.timelines.value"
                :key="v.id"
                type="button"
                :class="{ on: v.id === store.activeTimelineId.value }"
                @click="versionMenuOpen = false; store.switchVersion(v.id)"
              >
                <span>{{ v.title }}</span>
                <small>{{ v.aspect_ratio }} · {{ formatTimecode(v.duration_ms) }}</small>
              </button>
              <hr />
              <button type="button" class="act" @click="onCreateVersion(false)">＋ 新建空白版本</button>
              <button type="button" class="act" @click="onCreateVersion(true)">⧉ 复制当前版本</button>
              <button type="button" class="act" @click="onRenameVersion">✎ 重命名当前版本</button>
              <button
                v-if="store.timelines.value.length > 1 && store.activeTimelineId.value"
                type="button"
                class="act danger"
                @click="onDeleteVersion(store.activeTimelineId.value!)"
              >
                🗑 删除当前版本
              </button>
            </div>
          </div>

          <div class="ratio-pills" title="统一成片画幅比例">
            <button
              v-for="r in (['16:9', '9:16', '1:1', 'source'] as TimelineAspectRatio[])"
              :key="r"
              type="button"
              :class="{ on: store.aspectRatio.value === r }"
              @click="store.setAspectRatio(r)"
            >
              {{ r === 'source' ? '原比例' : r }}
            </button>
          </div>

          <div class="layout-pills" title="切换剪辑台界面布局（横屏视频布局 / 竖屏视频布局）">
            <button
              type="button"
              :class="{ on: workspaceLayout === 'landscape' }"
              @click="setWorkspaceLayout('landscape')"
            >
              ▭ 横屏布局
            </button>
            <button
              type="button"
              :class="{ on: workspaceLayout === 'portrait' }"
              @click="setWorkspaceLayout('portrait')"
            >
              ▯ 竖屏布局
            </button>
          </div>
        </div>

        <div class="fs-right">
          <span class="save-badge" :class="{ err: !!store.saveError.value }">
            {{ store.saveError.value ? store.saveError.value : store.saving.value ? '保存中…' : '已自动保存' }}
          </span>
          <button type="button" class="btn-soft" :disabled="!store.canUndo.value" title="撤销 (Ctrl+Z)" @click="store.undo()">↶</button>
          <button type="button" class="btn-soft" :disabled="!store.canRedo.value" title="重做 (Ctrl+Y)" @click="store.redo()">↷</button>
          <button
            type="button"
            class="btn-export"
            :disabled="!store.timeline.value.video_clips.length"
            @click="emit('openExport')"
          >
            {{ store.activeRender.value ? `导出中 ${store.activeRender.value.progress}%` : '导出成片 MP4' }}
          </button>
        </div>
      </header>

      <!-- Upper Monitor + Inspector -->
      <div class="fs-upper">
        <main
          ref="monitorPaneEl"
          class="monitor-pane"
          :class="{
            'is-player-fs': playerFullscreen,
            'hud-hidden': playerFullscreen && !fsHudVisible && playing && !fsScrubbing,
          }"
          @pointermove="playerFullscreen && bumpFsHud()"
          @pointerdown="playerFullscreen && bumpFsHud()"
        >
          <div
            ref="stageBoxEl"
            class="stage-box"
            :class="{ zoomed: !playerFullscreen && stageDisplayMode === 'zoom' }"
            @wheel.prevent="!playerFullscreen && onStageWheel($event)"
          >
            <div class="stage-canvas-frame" :style="stageCanvasStyle">
              <canvas
                ref="canvasEl"
                class="stage-canvas"
                @click="onStageCanvasClick"
                @dblclick.prevent="onStageCanvasDblClick"
              />
              <!-- Live Interactive Overlay Drag/Resize Layer -->
              <div v-if="!playerFullscreen && store.timeline.value.video_clips.length" class="stage-overlay-layer">
                <div
                  v-for="ov in activeStageOverlays"
                  :key="ov.id"
                  class="stage-ov-box"
                  :class="{
                    selected: store.isOverlayClipSelected(ov.id),
                    'kind-mosaic': ov.kind === 'mosaic',
                    'kind-text': ov.kind === 'text',
                    'kind-sticker': ov.kind === 'sticker',
                  }"
                  :style="overlayBoxStyle(ov)"
                  :title="`${OVERLAY_KIND_LABELS[ov.kind]}：拖动移动，拖拽四角调整大小`"
                  @pointerdown="startStageOverlayDrag(ov, 'move', $event)"
                  @click.stop
                >
                  <template v-if="store.isOverlayClipSelected(ov.id)">
                    <span class="ov-tag">{{ OVERLAY_KIND_LABELS[ov.kind] }}</span>
                    <button
                      type="button"
                      class="ov-del-btn"
                      title="删除叠加层"
                      @pointerdown.stop
                      @click.stop="store.removeOverlayClip(ov.id)"
                    >
                      ×
                    </button>
                    <i class="ov-h nw" @pointerdown="startStageOverlayDrag(ov, 'nw', $event)" />
                    <i class="ov-h ne" @pointerdown="startStageOverlayDrag(ov, 'ne', $event)" />
                    <i class="ov-h sw" @pointerdown="startStageOverlayDrag(ov, 'sw', $event)" />
                    <i class="ov-h se" @pointerdown="startStageOverlayDrag(ov, 'se', $event)" />
                  </template>
                </div>
              </div>
              <div ref="overlayStageFrameEl" class="stage-frame-probe" />
            </div>
            <button
              v-if="!playerFullscreen && store.timeline.value.video_clips.length"
              type="button"
              class="stage-fs-hover-btn"
              title="全屏播放 (F / 双击画面)"
              @click.stop="enterPlayerFullscreen(true)"
            >
              ⛶ 全屏播放
            </button>
            <div v-if="!store.timeline.value.video_clips.length" class="stage-empty">
              <p>主画面轨为空</p>
              <small>点击下方「+ 视频 / + 图片」从素材库加入，或返回画布选中节点点击「+ 加入剪辑」</small>
            </div>
            <span v-else-if="buffering" class="stage-buf">媒体缓冲中…</span>

            <!-- Fullscreen Top Title & Exit HUD -->
            <div v-if="playerFullscreen" class="fs-hud-top" @click.stop>
              <div class="fs-hud-title">
                <span>🎬 {{ store.title.value }}</span>
                <small>{{ store.aspectRatio.value === 'source' ? '原比例' : store.aspectRatio.value }}</small>
              </div>
              <button type="button" class="fs-hud-exit" @click="exitPlayerFullscreen">✕ 退出全屏 (Esc)</button>
            </div>

            <!-- Fullscreen Bottom Scrubber & Playback HUD -->
            <div v-if="playerFullscreen" class="fs-hud-bottom" @click.stop>
              <input
                type="range"
                class="fs-scrubber"
                min="0"
                :max="Math.max(1, store.durationMs.value)"
                step="50"
                :value="currentTimeMs"
                @pointerdown="onFsScrubDown"
                @input="onFsScrubInput"
                @pointerup="onFsScrubUp"
              />
              <div class="fs-hud-row">
                <div class="fs-hud-left">
                  <button type="button" title="回到开头" @click="compositor.seek(0)">|&lt;&lt;</button>
                  <button type="button" title="后退 5 秒" @click="compositor.seek(Math.max(0, currentTimeMs - 5000))">-5s</button>
                  <button type="button" class="play-btn" @click="compositor.togglePlay()">
                    {{ playing ? '⏸ 暂停' : '▶ 播放' }}
                  </button>
                  <button type="button" title="前进 5 秒" @click="compositor.seek(Math.min(store.durationMs.value, currentTimeMs + 5000))">+5s</button>
                  <span class="tc">{{ formatTimecode(currentTimeMs) }} / {{ formatTimecode(store.durationMs.value) }}</span>
                </div>
                <div class="fs-hud-right">
                  <button
                    type="button"
                    class="fill-btn"
                    :class="{ on: store.timeline.value.canvas.fit_mode === 'contain' }"
                    @click="toggleContentFitMode"
                  >
                    {{ store.timeline.value.canvas.fit_mode === 'contain' ? '⬒ 完整画面' : '⬓ 铺满裁剪' }}
                  </button>
                  <button type="button" @click="exitPlayerFullscreen">✕ 退出全屏</button>
                </div>
              </div>
            </div>
          </div>
          <div v-if="!playerFullscreen" class="transport">
            <div class="tr-main">
              <button type="button" title="回到开头" @click="compositor.seek(0)">|&lt;&lt;</button>
              <button type="button" class="play-btn" :disabled="!store.timeline.value.video_clips.length" @click="compositor.togglePlay()">
                {{ playing ? '⏸ 暂停' : '▶ 播放' }}
              </button>
              <span class="tc">{{ formatTimecode(currentTimeMs) }} / {{ formatTimecode(store.durationMs.value) }}</span>
              <button type="button" :disabled="!store.timeline.value.video_clips.length" title="在播放头分割片段 (S)" @click="store.splitAtPlayhead(currentTimeMs)">
                ✂ 分割 (S)
              </button>
            </div>
            <div class="tr-display">
              <button type="button" class="mini-ctl" title="缩小预览画面" @click="stepStageZoom(-0.1)">－</button>
              <span class="zoom-pct" title="当前预览缩放比例">{{ stageScalePercent }}%</span>
              <button type="button" class="mini-ctl" title="放大预览画面" @click="stepStageZoom(0.1)">＋</button>
              <button
                type="button"
                class="fit-btn"
                :class="{ on: stageDisplayMode === 'fit' }"
                title="视频自适应显示（自动按窗口可用空间等比完整展示）"
                @click="enableAdaptiveFit"
              >
                ⛶ 自适应
              </button>
              <button
                type="button"
                class="fill-btn"
                :class="{ on: store.timeline.value.canvas.fit_mode === 'contain' }"
                :title="store.timeline.value.canvas.fit_mode === 'contain' ? '当前：完整留白（不裁剪画面，点击切回铺满裁剪）' : '当前：铺满裁剪（点击切换完整留白）'"
                @click="toggleContentFitMode"
              >
                {{ store.timeline.value.canvas.fit_mode === 'contain' ? '⬒ 完整画面' : '⬓ 铺满裁剪' }}
              </button>
              <button
                type="button"
                class="fs-play-btn"
                :disabled="!store.timeline.value.video_clips.length"
                title="全屏播放成品预览 (F / 双击画面)"
                @click="enterPlayerFullscreen(true)"
              >
                ⛶ 全屏播放
              </button>
            </div>
          </div>
        </main>

        <ClipInspector
          :store="store"
          :current-time-ms="currentTimeMs"
          :wide="workspaceLayout === 'portrait'"
          @locate-node="emit('locateNode', $event)"
          @open-subtitle-import="subtitleImportOpen = true"
          @add-audio-for-role="assetPicker = { type: 'audio', audioRole: $event }"
          @add-sticker-overlay="assetPicker = { type: 'sticker' }"
          @replace-sticker-overlay="assetPicker = { type: 'replaceSticker', replaceClipId: $event }"
        />
      </div>

      <!-- Bottom Multi-Track Timeline -->
      <section class="timeline-pane">
        <div class="tl-toolbar">
          <div class="tl-tools-left">
            <button type="button" @click="assetPicker = { type: 'video' }">＋ 视频</button>
            <button type="button" @click="assetPicker = { type: 'image' }">＋ 图片</button>
            <button type="button" @click="assetPicker = { type: 'audio', audioRole: 'bgm' }">＋ BGM/音频</button>
            <button type="button" @click="store.addSubtitleClip(currentTimeMs)">＋ 字幕</button>
            <button type="button" @click="assetPicker = { type: 'sticker' }">🖼 ＋ 贴图</button>
            <button type="button" @click="store.addTextOverlay(currentTimeMs)">🔤 ＋ 文字</button>
            <button type="button" @click="store.addMosaicOverlay(currentTimeMs)">▦ ＋ 马赛克</button>
            <button type="button" class="accent" @click="subtitleImportOpen = true">💬 导入台词</button>
            <button v-if="selectedCanvasCount > 0" type="button" class="accent" @click="emit('addSelectedFromCanvas')">
              ＋ 导入画布选中 ({{ selectedCanvasCount }})
            </button>
            <button type="button" :disabled="!store.timeline.value.video_clips.length" @click="store.splitAtPlayhead(currentTimeMs)">
              ✂ 分割
            </button>
            <button
              type="button"
              :disabled="!store.timeline.value.video_clips.length"
              title="选中主画面轨全部片段 (Ctrl+A)"
              @click="store.selectAllVideoClips()"
            >
              ☑ 全选
            </button>
            <div v-if="store.isBatchSelection.value" class="tl-batch-pill">
              <span>已选 {{ store.totalSelectedCount.value }} 项</span>
              <button
                v-if="store.selectedVideoIds.value.length"
                type="button"
                title="选中片段前移 1 位"
                @click="store.shiftSelectedVideoClipsOrder('prev')"
              >
                ◀
              </button>
              <button
                v-if="store.selectedVideoIds.value.length"
                type="button"
                title="选中片段后移 1 位"
                @click="store.shiftSelectedVideoClipsOrder('next')"
              >
                ▶
              </button>
              <button type="button" class="del" title="移除全部选中片段 (Del)" @click="store.removeSelectedItems()">🗑</button>
              <button type="button" title="取消多选" @click="store.clearSelection()">✕</button>
            </div>
          </div>
          <div class="tl-tools-right">
            <span class="hint-keys">Ctrl/Shift 多选 · 空白框选 · Space 播放 · F 全屏</span>
            <label class="zoom-ctl">
              <span>缩放</span>
              <input v-model.number="pxPerSec" type="range" min="24" max="160" step="4" />
            </label>
          </div>
        </div>

        <div ref="timelineScrollEl" class="tl-scroll" @pointerdown="onTimelineMarqueeStart">
          <div ref="tlSurfaceEl" class="tl-surface" :style="{ width: `${totalTrackWidth + 96}px` }">
            <div
              v-if="marqueeBox"
              class="marquee-box"
              :style="{
                left: `${marqueeBox.left}px`,
                top: `${marqueeBox.top}px`,
                width: `${marqueeBox.width}px`,
                height: `${marqueeBox.height}px`,
              }"
            />
            <!-- Time Ruler -->
            <div class="ruler-row" @pointerdown="onRulerPointerDown">
              <div class="track-label corner">时间标尺</div>
              <div class="ruler-track">
                <div v-for="t in rulerTicks" :key="t.sec" class="tick" :style="{ left: `${t.left}px` }">
                  <span>{{ t.label }}</span>
                </div>
              </div>
            </div>

            <!-- Playhead Line -->
            <div ref="playheadEl" class="playhead" :style="{ transform: `translate3d(${playheadLeft + 96}px, 0, 0)` }">
              <div class="ph-cap" />
            </div>

            <!-- Overlay Track (Stickers / Floating Text / Local Mosaic) -->
            <div class="track-row ov-row">
              <div class="track-label">
                <span>贴图/遮罩</span>
                <button type="button" class="mini-plus" title="在播放头添加局部马赛克" @click="store.addMosaicOverlay(currentTimeMs)">▦</button>
              </div>
              <div class="track-lanes ov-lane" @click="onTrackLaneClick">
                <div
                  v-for="ov in store.overlayClips.value"
                  :key="ov.id"
                  :data-ov-id="ov.id"
                  class="ov-clip"
                  :class="[
                    `kind-${ov.kind}`,
                    { selected: store.isOverlayClipSelected(ov.id) },
                  ]"
                  :style="{
                    left: `${Math.max(0, (ovTrimPreview?.clipId === ov.id ? ovTrimPreview.startMs : ov.start_ms) + (ovGroupDeltaMs != null && store.isOverlayClipSelected(ov.id) ? ovGroupDeltaMs : 0)) * pxPerMs}px`,
                    width: `${Math.max(34, ((ovTrimPreview?.clipId === ov.id ? ovTrimPreview.endMs - ovTrimPreview.startMs : ov.end_ms - ov.start_ms)) * pxPerMs)}px`,
                  }"
                  :title="`${OVERLAY_KIND_LABELS[ov.kind]}：${ov.title || ov.text || ''}`"
                  @pointerdown="startOverlayDrag(ov, $event)"
                  @click.stop
                >
                  <div class="trim-handle left" title="拖拽调整出现时间" @pointerdown="startEdgeOverlayTrim(ov, 'left', $event)" />
                  <span class="ov-label">
                    {{ ov.kind === 'sticker' ? '🖼' : ov.kind === 'text' ? '🔤' : '▦' }}
                    {{ ov.title || ov.text || OVERLAY_KIND_LABELS[ov.kind] }}
                  </span>
                  <div class="trim-handle right" title="拖拽调整消失时间" @pointerdown="startEdgeOverlayTrim(ov, 'right', $event)" />
                </div>
              </div>
            </div>

            <!-- Subtitle Track -->
            <div class="track-row sub-row">
              <div class="track-label">
                <span>字幕轨</span>
                <button type="button" class="mini-plus" title="在播放头新建字幕" @click="store.addSubtitleClip(currentTimeMs)">＋</button>
              </div>
              <div class="track-lanes sub-lane" @click="onTrackLaneClick">
                <div
                  v-for="sc in store.timeline.value.subtitle_clips"
                  :key="sc.id"
                  :data-sub-id="sc.id"
                  class="sub-clip"
                  :class="{ selected: store.isSubtitleClipSelected(sc.id) }"
                  :style="{
                    left: `${Math.max(0, sc.start_ms + (subGroupDeltaMs != null && store.isSubtitleClipSelected(sc.id) ? subGroupDeltaMs : 0)) * pxPerMs}px`,
                    width: `${Math.max(30, (sc.end_ms - sc.start_ms) * pxPerMs)}px`,
                  }"
                  :title="`${sc.text} (${(sc.start_ms / 1000).toFixed(1)}s - ${(sc.end_ms / 1000).toFixed(1)}s) · Ctrl/Shift 多选`"
                  @pointerdown="startSubtitleDrag(sc, $event)"
                  @click.stop
                >
                  <span>💬 {{ sc.text }}</span>
                </div>
              </div>
            </div>

            <!-- Main Video/Image Track (absolutely aligned to exact ms!) -->
            <div class="track-row main-row">
              <div class="track-label">主画面轨</div>
              <div class="track-lanes main-lane" @click="onTrackLaneClick">
                <div v-if="!store.layout.value.length" class="track-empty-msg">
                  暂无镜头，从左上按钮或画布添加视频/图片
                </div>
                <div
                  v-for="placed in store.layout.value"
                  :key="placed.clip.id"
                  :data-clip-id="placed.clip.id"
                  class="tl-clip"
                  :class="{
                    selected: store.isVideoClipSelected(placed.clip.id),
                    'drop-target': dragOverIdx === placed.index && dragFromIdx !== placed.index,
                    'is-image': placed.clip.media_type === 'image',
                  }"
                  :style="{
                    left: `${placed.startMs * pxPerMs}px`,
                    width: `${clipWidthPx(placed.clip)}px`,
                  }"
                  draggable="true"
                  @click.stop="onVideoClipClick(placed.clip.id, placed.startMs, $event)"
                  @dragstart="onClipDragStart(placed.index, $event)"
                  @dragover.prevent="dragOverIdx = placed.index"
                  @drop.prevent="onClipDrop(placed.index)"
                  @dragend="dragFromIdx = null; dragOverIdx = null"
                >
                  <div
                    v-if="placed.clip.media_type === 'video'"
                    class="trim-handle left"
                    title="拖拽调整片段入点"
                    @pointerdown="startEdgeTrim(placed.clip, 'left', $event)"
                  />
                  <div class="clip-bg">
                    <ClipThumb :resource-id="placed.clip.resource_id" :media-type="placed.clip.media_type" />
                  </div>
                  <div class="clip-overlay">
                    <div class="c-top">
                      <span class="c-idx">#{{ placed.index + 1 }}</span>
                      <span v-if="store.replacementCandidates.value.has(placed.clip.id)" class="fx-pill fx-new">可更新</span>
                      <span v-if="placed.clip.speed && Math.abs(placed.clip.speed - 1) > 0.02" class="fx-pill">{{ placed.clip.speed }}x</span>
                      <span v-if="placed.clip.reverse" class="fx-pill">倒放</span>
                      <span v-if="placed.clip.freeze_frame_ms" class="fx-pill">定格</span>
                      <span v-if="placed.clip.ken_burns?.enabled" class="fx-pill">运镜</span>
                      <span v-if="placed.clip.color?.preset && placed.clip.color.preset !== 'none'" class="fx-pill">调色</span>
                    </div>
                    <span class="c-name">{{ placed.clip.title || `#${placed.clip.resource_id}` }}</span>
                    <span class="c-dur">
                      {{ ((trimPreview?.clipId === placed.clip.id ? trimPreview.durMs : placed.durationMs) / 1000).toFixed(1) }}s
                    </span>
                  </div>
                  <div
                    v-if="placed.clip.media_type === 'video'"
                    class="trim-handle right"
                    title="拖拽调整片段出点"
                    @pointerdown="startEdgeTrim(placed.clip, 'right', $event)"
                  />
                </div>

                <!-- Junction Transition Buttons -->
                <button
                  v-for="placed in store.layout.value.slice(0, -1)"
                  :key="'tr-' + placed.clip.id"
                  type="button"
                  class="tr-junction"
                  :class="{
                    active: (placed.clip.transition_out?.type || 'none') !== 'none',
                    selected: store.selection.value?.kind === 'transition' && store.selection.value.clipId === placed.clip.id,
                  }"
                  :style="{
                    left: `${(placed.endMs - placed.transitionOverlapMs / 2) * pxPerMs}px`,
                  }"
                  :title="TRANSITION_LABELS[placed.clip.transition_out?.type || 'none']"
                  @click.stop="store.selection.value = { kind: 'transition', clipId: placed.clip.id }; compositor.seek(Math.max(0, placed.endMs - Math.max(200, placed.transitionOverlapMs) / 2))"
                >
                  {{ (placed.clip.transition_out?.type || 'none') !== 'none' ? '⇄' : '+' }}
                </button>
              </div>
            </div>

            <!-- Audio Tracks -->
            <div v-for="track in store.timeline.value.audio_tracks" :key="track.id" class="track-row audio">
              <div class="track-label audio-hdr">
                <span :title="track.name">{{ track.name }}</span>
                <div class="audio-hdr-btns">
                  <button type="button" title="在此音轨追加音频" @click="assetPicker = { type: 'audio', trackId: track.id, audioRole: track.role }">＋</button>
                  <button type="button" :title="track.muted ? '取消静音' : '静音'" @click="store.updateAudioTrack(track.id, { muted: !track.muted })">
                    {{ track.muted ? '🔇' : '🔊' }}
                  </button>
                </div>
              </div>
              <div class="track-lanes audio-lane" @click="onTrackLaneClick">
                <div
                  v-for="ac in track.clips"
                  :key="ac.id"
                  :data-track-id="track.id"
                  :data-clip-id="ac.id"
                  class="audio-clip"
                  :class="{ selected: store.isAudioClipSelected(track.id, ac.id) }"
                  :style="{
                    left: `${Math.max(0, ac.start_ms + (audioGroupDeltaMs != null && store.isAudioClipSelected(track.id, ac.id) ? audioGroupDeltaMs : 0)) * pxPerMs}px`,
                    width: `${Math.max(40, ((ac.trim_end_ms ?? ac.source_duration_ms ?? 5000) - (ac.trim_start_ms ?? 0)) * pxPerMs)}px`,
                  }"
                  @pointerdown="startAudioDrag(track.id, ac, $event)"
                  @click.stop
                >
                  <span>♪ {{ ac.title || `音频 #${ac.resource_id}` }}</span>
                  <button type="button" title="移除" @click.stop="store.removeAudioClip(track.id, ac.id)">×</button>
                </div>
              </div>
            </div>
          </div>
        </div>
      </section>
    </div>
  </Teleport>

  <AssetPicker
    :open="!!assetPicker"
    :media-type="assetPicker?.type === 'sticker' || assetPicker?.type === 'replaceSticker' ? 'image' : assetPicker?.type || 'video'"
    :multiple="assetPicker?.type !== 'replaceSticker'"
    @select="onLibraryPick"
    @close="assetPicker = null"
  />

  <SubtitleImportModal
    :open="subtitleImportOpen"
    :store="store"
    :has-episode="hasEpisode"
    :current-time-ms="currentTimeMs"
    @close="subtitleImportOpen = false"
  />
</template>

<style scoped>
.editor-fs {
  position: fixed;
  inset: 0;
  z-index: 950;
  display: grid;
  grid-template-rows: 52px minmax(0, 1fr) 282px;
  color: var(--ws-text);
  background: var(--ws-bg);
}
.fs-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 0 14px;
  background: var(--ws-sidebar);
  border-bottom: 1px solid var(--ws-border);
}
.fs-left,
.fs-right {
  display: flex;
  align-items: center;
  gap: 10px;
}
.btn-back,
.btn-soft,
.ver-btn {
  height: 32px;
  padding: 0 11px;
  font-size: 12px;
  border-radius: 8px;
  border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft);
  color: var(--ws-text);
  cursor: pointer;
}
.btn-soft:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}
.ver-wrap {
  position: relative;
}
.ver-menu {
  position: absolute;
  top: calc(100% + 6px);
  left: 0;
  z-index: 20;
  min-width: 230px;
  display: grid;
  gap: 3px;
  padding: 6px;
  background: var(--ws-surface-strong);
  border: 1px solid var(--ws-border-strong);
  border-radius: 10px;
  box-shadow: 0 16px 40px rgba(0, 0, 0, 0.55);
}
.ver-menu button {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  padding: 7px 9px;
  font-size: 12px;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--ws-text);
  cursor: pointer;
  text-align: left;
}
.ver-menu button:hover {
  background: var(--ws-surface-soft);
}
.ver-menu button.on {
  background: var(--ws-selected);
  color: var(--ws-primary);
}
.ver-menu button small {
  color: var(--ws-text-subtle);
  font-size: 11px;
}
.ver-menu hr {
  border: 0;
  border-top: 1px solid var(--ws-border);
  margin: 4px 0;
}
.ver-menu button.danger {
  color: var(--ws-danger);
}
.ratio-pills,
.layout-pills {
  display: flex;
  gap: 4px;
  padding: 2px;
  border-radius: 8px;
  background: var(--ws-surface);
  border: 1px solid var(--ws-border);
}
.ratio-pills button,
.layout-pills button {
  padding: 4px 9px;
  font-size: 11px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--ws-text-muted);
  cursor: pointer;
  white-space: nowrap;
}
.ratio-pills button.on,
.layout-pills button.on {
  background: var(--ws-primary);
  color: var(--ws-on-primary);
  font-weight: 700;
}
.save-badge {
  font-size: 11px;
  color: var(--ws-text-subtle);
}
.save-badge.err {
  color: var(--ws-danger);
}
.btn-export {
  height: 32px;
  padding: 0 14px;
  font-size: 12px;
  font-weight: 700;
  border-radius: 8px;
  border: 0;
  background: var(--ws-primary);
  color: var(--ws-on-primary);
  cursor: pointer;
}
.btn-export:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
.fs-upper {
  min-height: 0;
  display: grid;
  grid-template-columns: minmax(0, 1fr) 316px;
}
.editor-fs.layout-portrait {
  grid-template-columns: clamp(320px, 34vw, 520px) minmax(0, 1fr);
  grid-template-rows: 52px minmax(0, 1fr) clamp(252px, 37vh, 330px);
}
.editor-fs.layout-portrait .fs-bar {
  grid-column: 1 / -1;
  grid-row: 1;
}
.editor-fs.layout-portrait .fs-upper {
  display: contents;
}
.editor-fs.layout-portrait .monitor-pane {
  grid-column: 1;
  grid-row: 2 / 4;
  border-right: 1px solid var(--ws-border);
}
.editor-fs.layout-portrait :deep(.inspector-pane) {
  grid-column: 2;
  grid-row: 2;
  border-left: 0;
}
.editor-fs.layout-portrait .timeline-pane {
  grid-column: 2;
  grid-row: 3;
}
.monitor-pane {
  min-height: 0;
  display: grid;
  grid-template-rows: minmax(0, 1fr) auto;
  padding: 12px 16px 10px;
  background: #0d0f11;
}
.monitor-pane.is-player-fs {
  position: fixed;
  inset: 0;
  z-index: 1200;
  padding: 0;
  grid-template-rows: minmax(0, 1fr);
  background: #000;
}
.monitor-pane.is-player-fs.hud-hidden {
  cursor: none;
}
.monitor-pane.is-player-fs .stage-canvas {
  border-radius: 0;
  box-shadow: none;
}
.stage-fs-hover-btn {
  position: absolute;
  top: 10px;
  right: 10px;
  z-index: 12;
  padding: 5px 10px;
  font-size: 11px;
  font-weight: 600;
  border-radius: 7px;
  border: 1px solid rgba(255, 255, 255, 0.18);
  background: rgba(15, 18, 22, 0.72);
  color: #f3f6f8;
  cursor: pointer;
  opacity: 0;
  transition: opacity 0.16s ease, background 0.16s ease;
  backdrop-filter: blur(8px);
}
.stage-box:hover .stage-fs-hover-btn,
.stage-fs-hover-btn:focus-visible {
  opacity: 1;
}
.stage-fs-hover-btn:hover {
  background: rgba(20, 24, 30, 0.92);
  border-color: var(--ws-primary);
  color: var(--ws-primary);
}
.fs-hud-top,
.fs-hud-bottom {
  position: absolute;
  left: 0;
  right: 0;
  z-index: 25;
  padding: 14px 22px;
  transition: opacity 0.22s ease, transform 0.22s ease;
}
.fs-hud-top {
  top: 0;
  display: flex;
  align-items: center;
  justify-content: space-between;
  background: linear-gradient(180deg, rgba(0, 0, 0, 0.75), transparent);
}
.fs-hud-title {
  display: flex;
  align-items: center;
  gap: 10px;
  font-size: 14px;
  font-weight: 700;
  color: #fff;
}
.fs-hud-title small {
  padding: 2px 7px;
  border-radius: 5px;
  font-size: 11px;
  font-weight: 500;
  background: rgba(255, 255, 255, 0.14);
  color: rgba(255, 255, 255, 0.85);
}
.fs-hud-exit {
  height: 32px;
  padding: 0 12px;
  border-radius: 8px;
  border: 1px solid rgba(255, 255, 255, 0.24);
  background: rgba(0, 0, 0, 0.52);
  color: #fff;
  font-size: 12px;
  cursor: pointer;
}
.fs-hud-exit:hover {
  border-color: var(--ws-primary);
  color: var(--ws-primary);
}
.fs-hud-bottom {
  bottom: 0;
  display: grid;
  gap: 10px;
  background: linear-gradient(0deg, rgba(0, 0, 0, 0.86) 25%, transparent);
}
.monitor-pane.is-player-fs.hud-hidden .fs-hud-top {
  opacity: 0;
  transform: translateY(-8px);
  pointer-events: none;
}
.monitor-pane.is-player-fs.hud-hidden .fs-hud-bottom {
  opacity: 0;
  transform: translateY(8px);
  pointer-events: none;
}
.fs-scrubber {
  width: 100%;
  accent-color: var(--ws-primary);
  cursor: pointer;
}
.fs-hud-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}
.fs-hud-left,
.fs-hud-right {
  display: flex;
  align-items: center;
  gap: 8px;
}
.fs-hud-row button {
  height: 32px;
  padding: 0 12px;
  font-size: 12px;
  border-radius: 7px;
  border: 1px solid rgba(255, 255, 255, 0.22);
  background: rgba(20, 24, 28, 0.72);
  color: #fff;
  cursor: pointer;
}
.fs-hud-row button.play-btn {
  background: var(--ws-primary);
  color: var(--ws-on-primary);
  border-color: transparent;
  font-weight: 700;
}
.fs-hud-row button.fill-btn.on {
  border-color: var(--ws-primary);
  color: var(--ws-primary);
}
.fs-hud-row .tc {
  color: rgba(255, 255, 255, 0.86);
}
.stage-box {
  position: relative;
  min-height: 0;
  display: flex;
  overflow: hidden;
}
.stage-box.zoomed {
  overflow: auto;
}
.stage-canvas-frame {
  position: relative;
  display: flex;
  flex-shrink: 0;
  margin: auto;
  max-width: 100%;
  max-height: 100%;
}
.stage-canvas {
  display: block;
  width: 100%;
  height: 100%;
  background: #000;
  border-radius: 8px;
  box-shadow: 0 12px 36px rgba(0, 0, 0, 0.55);
  cursor: pointer;
}
.stage-box.zoomed .stage-canvas-frame {
  max-width: none;
  max-height: none;
}
.stage-frame-probe {
  position: absolute;
  inset: 0;
  pointer-events: none;
}
.stage-overlay-layer {
  position: absolute;
  inset: 0;
  pointer-events: none;
  z-index: 8;
}
.stage-ov-box {
  position: absolute;
  pointer-events: auto;
  border: 1px dashed rgba(255, 255, 255, 0.35);
  cursor: move;
  user-select: none;
}
.stage-ov-box:hover {
  border-color: rgba(130, 149, 255, 0.8);
  background: rgba(130, 149, 255, 0.08);
}
.stage-ov-box.selected {
  border: 1.5px solid var(--ws-primary);
  box-shadow: 0 0 0 1px rgba(0, 0, 0, 0.55);
}
.ov-tag {
  position: absolute;
  top: -20px;
  left: 0;
  padding: 1px 6px;
  font-size: 10px;
  font-weight: 700;
  border-radius: 4px;
  background: var(--ws-primary);
  color: var(--ws-on-primary);
  white-space: nowrap;
}
.ov-del-btn {
  position: absolute;
  top: -20px;
  right: 0;
  width: 18px;
  height: 18px;
  padding: 0;
  border: 0;
  border-radius: 4px;
  background: rgba(220, 50, 60, 0.9);
  color: #fff;
  font-size: 12px;
  line-height: 18px;
  cursor: pointer;
}
.ov-h {
  position: absolute;
  width: 10px;
  height: 10px;
  border-radius: 2px;
  background: #fff;
  border: 2px solid var(--ws-primary);
}
.ov-h.nw { top: -5px; left: -5px; cursor: nwse-resize; }
.ov-h.ne { top: -5px; right: -5px; cursor: nesw-resize; }
.ov-h.sw { bottom: -5px; left: -5px; cursor: nesw-resize; }
.ov-h.se { bottom: -5px; right: -5px; cursor: nwse-resize; }
.stage-empty {
  position: absolute;
  inset: 0;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  text-align: center;
  color: var(--ws-text-muted);
  pointer-events: none;
}
.stage-empty p {
  margin: 0 0 4px;
  font-weight: 600;
}
.stage-empty small {
  color: var(--ws-text-subtle);
}
.stage-buf {
  position: absolute;
  top: 10px;
  left: 50%;
  transform: translateX(-50%);
  padding: 3px 10px;
  font-size: 11px;
  border-radius: 999px;
  background: rgba(0, 0, 0, 0.72);
  color: var(--ws-primary);
}
.transport {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: center;
  gap: 8px 12px;
  padding-top: 8px;
}
.tr-main,
.tr-display {
  display: flex;
  align-items: center;
  gap: 6px;
}
.transport button {
  height: 30px;
  padding: 0 10px;
  font-size: 12px;
  border-radius: 7px;
  border: 1px solid var(--ws-border);
  background: var(--ws-surface);
  color: var(--ws-text);
  cursor: pointer;
  white-space: nowrap;
}
.transport .mini-ctl {
  width: 28px;
  padding: 0;
}
.transport .fit-btn.on,
.transport .fill-btn.on {
  background: var(--ws-selected);
  border-color: var(--ws-primary);
  color: var(--ws-primary);
  font-weight: 700;
}
.transport .fs-play-btn:hover:not(:disabled) {
  border-color: var(--ws-primary);
  color: var(--ws-primary);
}
.zoom-pct {
  min-width: 38px;
  text-align: center;
  font-size: 11px;
  font-variant-numeric: tabular-nums;
  color: var(--ws-text-muted);
}
.transport .play-btn {
  background: var(--ws-primary);
  color: var(--ws-on-primary);
  border-color: transparent;
  font-weight: 700;
}
.transport button:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}
.tc {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 12px;
  color: var(--ws-text-muted);
  min-width: 110px;
  text-align: center;
}
.timeline-pane {
  display: grid;
  grid-template-rows: 38px minmax(0, 1fr);
  background: var(--ws-sidebar);
  border-top: 1px solid var(--ws-border);
}
.tl-toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  padding: 0 12px;
  border-bottom: 1px solid var(--ws-border);
  overflow: hidden;
}
.tl-tools-left {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  overflow-x: auto;
  scrollbar-width: none;
  flex: 1;
}
.tl-tools-left::-webkit-scrollbar {
  display: none;
}
.tl-tools-right {
  display: flex;
  align-items: center;
  gap: 7px;
  flex-shrink: 0;
}
.tl-tools-left button {
  height: 26px;
  padding: 0 9px;
  font-size: 11px;
  border-radius: 6px;
  border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft);
  color: var(--ws-text);
  cursor: pointer;
  white-space: nowrap;
  flex-shrink: 0;
}
.tl-tools-left button.accent {
  border-color: color-mix(in srgb, var(--ws-primary) 50%, var(--ws-border));
  color: var(--ws-primary);
}
.tl-batch-pill {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 26px;
  padding: 0 6px 0 9px;
  border-radius: 999px;
  background: var(--ws-selected);
  border: 1px solid var(--ws-primary);
  color: var(--ws-primary);
  font-size: 11px;
  font-weight: 700;
}
.tl-batch-pill button {
  height: 20px;
  min-width: 20px;
  padding: 0 5px;
  border-radius: 5px;
  font-size: 10px;
  border: 0;
  background: rgba(255, 255, 255, 0.08);
  color: var(--ws-text);
  cursor: pointer;
}
.tl-batch-pill button:hover {
  background: rgba(255, 255, 255, 0.16);
}
.tl-batch-pill button.del {
  color: var(--ws-danger);
}
.marquee-box {
  position: absolute;
  z-index: 22;
  border: 1.5px solid var(--ws-primary);
  background: color-mix(in srgb, var(--ws-primary) 16%, transparent);
  border-radius: 4px;
  pointer-events: none;
}
.hint-keys {
  font-size: 11px;
  color: var(--ws-text-subtle);
}
.zoom-ctl {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 11px;
  color: var(--ws-text-muted);
}
.tl-scroll {
  overflow: auto;
  position: relative;
}
.tl-surface {
  position: relative;
  min-height: 100%;
  padding-bottom: 12px;
}
.ruler-row {
  display: flex;
  height: 26px;
  border-bottom: 1px solid var(--ws-border);
  background: var(--ws-bg-elevated);
  cursor: ew-resize;
  user-select: none;
}
.track-label {
  position: sticky;
  left: 0;
  z-index: 8;
  flex: 0 0 96px;
  width: 96px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 4px;
  padding: 0 8px;
  font-size: 11px;
  color: var(--ws-text-muted);
  background: var(--ws-surface);
  border-right: 1px solid var(--ws-border);
}
.track-label span {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.track-label.corner {
  color: var(--ws-text-subtle);
  background: var(--ws-bg-elevated);
}
.mini-plus,
.audio-hdr-btns button {
  border: 0;
  background: transparent;
  color: var(--ws-text-muted);
  cursor: pointer;
  padding: 1px 4px;
  font-size: 12px;
}
.mini-plus:hover,
.audio-hdr-btns button:hover {
  color: var(--ws-primary);
}
.audio-hdr-btns {
  display: flex;
  align-items: center;
  gap: 2px;
}
.ruler-track {
  position: relative;
  flex: 1;
}
.tick {
  position: absolute;
  top: 0;
  bottom: 0;
  border-left: 1px solid var(--ws-border-strong);
  padding-left: 4px;
  font-size: 10px;
  line-height: 26px;
  color: var(--ws-text-subtle);
}
.playhead {
  position: absolute;
  left: 0;
  top: 0;
  bottom: 0;
  width: 2px;
  will-change: transform;
  z-index: 16;
  background: var(--ws-primary);
  pointer-events: none;
}
.ph-cap {
  position: sticky;
  top: 0;
  width: 10px;
  height: 10px;
  margin-left: -4px;
  background: var(--ws-primary);
  clip-path: polygon(0 0, 100% 0, 50% 100%);
}
.track-row {
  display: flex;
  min-height: 76px;
  border-bottom: 1px solid var(--ws-border);
}
.track-row.sub-row,
.track-row.ov-row {
  min-height: 36px;
}
.track-row.audio {
  min-height: 42px;
}
.track-lanes {
  position: relative;
  flex: 1;
}
.main-lane {
  height: 76px;
}
.sub-lane,
.ov-lane {
  height: 36px;
}
.audio-lane {
  height: 42px;
}
.track-empty-msg {
  padding: 28px 16px;
  font-size: 12px;
  color: var(--ws-text-subtle);
}
.tl-clip {
  position: absolute;
  top: 6px;
  height: 64px;
  border-radius: 7px;
  overflow: hidden;
  border: 1.5px solid var(--ws-border-strong);
  background: #101316;
  cursor: pointer;
  user-select: none;
}
.tl-clip.selected {
  z-index: 4;
  border-color: var(--ws-primary);
  box-shadow: 0 0 0 1px var(--ws-primary);
}
.tl-clip.drop-target {
  outline: 2px dashed var(--ws-primary);
}
.tl-clip.is-image {
  border-style: dashed;
}
.clip-bg {
  position: absolute;
  inset: 0;
  opacity: 0.55;
  pointer-events: none;
}
.clip-overlay {
  position: relative;
  z-index: 2;
  height: 100%;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  padding: 4px 8px;
  pointer-events: none;
  background: linear-gradient(180deg, rgba(0, 0, 0, 0.55), transparent 45%, rgba(0, 0, 0, 0.72));
}
.c-top {
  display: flex;
  align-items: center;
  gap: 4px;
  flex-wrap: nowrap;
  overflow: hidden;
}
.c-idx {
  font-size: 10px;
  font-weight: 800;
  color: var(--ws-primary);
}
.fx-pill.fx-new {
  background: #16a34a;
  color: #fff;
}
.fx-pill {
  padding: 0 4px;
  font-size: 9px;
  font-weight: 700;
  border-radius: 4px;
  background: rgba(167, 216, 209, 0.22);
  color: var(--ws-primary);
}
.c-name {
  font-size: 11px;
  color: #fff;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.c-dur {
  font-size: 10px;
  color: var(--ws-text-muted);
  font-variant-numeric: tabular-nums;
}
.trim-handle {
  position: absolute;
  top: 0;
  bottom: 0;
  width: 8px;
  z-index: 5;
  cursor: col-resize;
  background: transparent;
}
.trim-handle.left {
  left: 0;
}
.trim-handle.right {
  right: 0;
}
.tl-clip:hover .trim-handle,
.tl-clip.selected .trim-handle {
  background: color-mix(in srgb, var(--ws-primary) 42%, transparent);
}
.tr-junction {
  position: absolute;
  top: 50%;
  transform: translate(-50%, -50%);
  z-index: 10;
  width: 22px;
  height: 22px;
  display: grid;
  place-items: center;
  font-size: 12px;
  font-weight: 800;
  border-radius: 999px;
  border: 1px solid var(--ws-border-strong);
  background: var(--ws-surface-strong);
  color: var(--ws-text-muted);
  cursor: pointer;
  opacity: 0.72;
  transition: opacity 0.12s, transform 0.12s;
}
.tr-junction:hover,
.tr-junction.active,
.tr-junction.selected {
  opacity: 1;
}
.tr-junction.active {
  color: var(--ws-primary);
  border-color: var(--ws-primary);
  background: var(--ws-selected);
}
.tr-junction.selected {
  background: var(--ws-primary);
  color: var(--ws-on-primary);
  transform: translate(-50%, -50%) scale(1.12);
}
.ov-clip {
  position: absolute;
  top: 5px;
  bottom: 5px;
  display: flex;
  align-items: center;
  padding: 0 9px;
  font-size: 11px;
  border-radius: 5px;
  background: color-mix(in srgb, #a855f7 20%, var(--ws-surface));
  border: 1px solid color-mix(in srgb, #a855f7 50%, var(--ws-border));
  color: var(--ws-text);
  overflow: hidden;
  cursor: grab;
  user-select: none;
}
.ov-clip.kind-sticker {
  background: color-mix(in srgb, #14b8a6 20%, var(--ws-surface));
  border-color: color-mix(in srgb, #14b8a6 52%, var(--ws-border));
}
.ov-clip.kind-text {
  background: color-mix(in srgb, #f59e0b 20%, var(--ws-surface));
  border-color: color-mix(in srgb, #f59e0b 52%, var(--ws-border));
}
.ov-clip.selected {
  border-color: var(--ws-primary);
  box-shadow: 0 0 0 1px var(--ws-primary);
}
.ov-clip .ov-label {
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  pointer-events: none;
}
.ov-clip:hover .trim-handle,
.ov-clip.selected .trim-handle {
  background: color-mix(in srgb, var(--ws-primary) 42%, transparent);
}
.sub-clip {
  position: absolute;
  top: 5px;
  bottom: 5px;
  display: flex;
  align-items: center;
  padding: 0 7px;
  font-size: 11px;
  border-radius: 5px;
  background: color-mix(in srgb, var(--ws-warning) 20%, var(--ws-surface));
  border: 1px solid color-mix(in srgb, var(--ws-warning) 48%, var(--ws-border));
  color: var(--ws-text);
  overflow: hidden;
  cursor: grab;
  user-select: none;
}
.sub-clip.selected {
  border-color: var(--ws-warning);
  box-shadow: 0 0 0 1px var(--ws-warning);
}
.sub-clip span {
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.audio-clip {
  position: absolute;
  top: 5px;
  bottom: 5px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  padding: 0 8px;
  font-size: 11px;
  border-radius: 6px;
  background: color-mix(in srgb, var(--ws-info) 22%, var(--ws-surface));
  border: 1px solid color-mix(in srgb, var(--ws-info) 45%, var(--ws-border));
  color: var(--ws-text);
  overflow: hidden;
  cursor: grab;
  user-select: none;
}
.audio-clip.selected {
  border-color: var(--ws-info);
  box-shadow: 0 0 0 1px var(--ws-info);
}
.audio-clip span {
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.audio-clip button {
  border: 0;
  background: transparent;
  color: var(--ws-danger);
  cursor: pointer;
}
@media (pointer: coarse) {
  .trim-handle::after {
    content: '';
    position: absolute;
    inset: -4px -8px;
  }
}
@media (max-width: 960px) {
  .fs-bar {
    gap: 8px;
    padding: 0 10px;
    overflow-x: auto;
    scrollbar-width: none;
  }
  .fs-bar::-webkit-scrollbar {
    display: none;
  }
  .fs-left,
  .fs-right {
    gap: 6px;
    flex-shrink: 0;
  }
  .editor-fs.layout-portrait {
    grid-template-columns: minmax(0, 1fr);
    grid-template-rows: 52px minmax(0, 1fr) 260px;
  }
  .editor-fs.layout-portrait .fs-upper {
    display: grid;
  }
  .editor-fs.layout-portrait .monitor-pane,
  .editor-fs.layout-portrait :deep(.inspector-pane),
  .editor-fs.layout-portrait .timeline-pane {
    grid-column: auto;
    grid-row: auto;
    border-right: 0;
  }
  .fs-upper {
    grid-template-columns: minmax(0, 1fr);
    grid-template-rows: minmax(0, 1fr) auto;
  }
  .layout-pills {
    display: none;
  }
  .hint-keys {
    display: none;
  }
}
</style>
