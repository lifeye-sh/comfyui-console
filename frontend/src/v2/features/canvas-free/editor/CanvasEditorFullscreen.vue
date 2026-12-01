<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type {
  TimelineAspectRatio,
  TimelineAudioClip,
  TimelineSubtitleClip,
  TimelineVideoClip,
} from '@/api/modules'
import type { ResourceItem } from '@/v2/features/assets/model'
import AssetPicker from '@/v2/components/AssetPicker.vue'
import { confirmDialog } from '@/v2/composables/useFeedback'
import type { TimelineCompositor } from './TimelineCompositor'
import type { TimelineStore } from './useTimelineStore'
import { clampVideoTrim, formatTimecode, TRANSITION_LABELS, videoClipDurationMs } from './types'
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
const versionMenuOpen = ref(false)
const assetPicker = ref<{ type: 'video' | 'image' | 'audio'; audioRole?: 'bgm' | 'voice' | 'sfx'; trackId?: string } | null>(null)
const subtitleImportOpen = ref(false)
const pxPerSec = ref(64)
const pxPerMs = computed(() => pxPerSec.value / 1000)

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
  seekFromPointerEvent(e)
  const onMove = (ev: PointerEvent) => seekFromPointerEvent(ev)
  const onUp = () => {
    window.removeEventListener('pointermove', onMove)
    window.removeEventListener('pointerup', onUp)
  }
  window.addEventListener('pointermove', onMove)
  window.addEventListener('pointerup', onUp)
}

// ---- Clip Reorder ----
const dragFromIdx = ref<number | null>(null)
const dragOverIdx = ref<number | null>(null)

function onClipDragStart(idx: number, e: DragEvent) {
  if (trimPreview.value) {
    e.preventDefault()
    return
  }
  dragFromIdx.value = idx
  if (e.dataTransfer) {
    e.dataTransfer.effectAllowed = 'move'
    e.dataTransfer.setData('text/plain', String(idx))
  }
}

function onClipDrop(idx: number) {
  if (dragFromIdx.value != null && dragFromIdx.value !== idx) {
    props.store.reorderVideoClips(dragFromIdx.value, idx)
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

// ---- Horizontal Drag Move for Audio & Subtitle Clips ----
const audioDragPreview = ref<{ clipId: string; startMs: number } | null>(null)
function startAudioDrag(trackId: string, ac: TimelineAudioClip, e: PointerEvent) {
  if (e.button !== 0) return
  e.stopPropagation()
  props.store.selection.value = { kind: 'audio', trackId, clipId: ac.id }
  const startX = e.clientX
  const origStart = ac.start_ms
  audioDragPreview.value = { clipId: ac.id, startMs: origStart }
  const onMove = (ev: PointerEvent) => {
    const next = Math.max(0, Math.round(origStart + (ev.clientX - startX) / pxPerMs.value))
    audioDragPreview.value = { clipId: ac.id, startMs: next }
  }
  const onUp = () => {
    window.removeEventListener('pointermove', onMove)
    window.removeEventListener('pointerup', onUp)
    const final = audioDragPreview.value
    audioDragPreview.value = null
    if (final && final.startMs !== origStart) {
      props.store.updateAudioClip(trackId, ac.id, { start_ms: final.startMs }, '移动音频时间位置')
    }
  }
  window.addEventListener('pointermove', onMove)
  window.addEventListener('pointerup', onUp)
}

const subDragPreview = ref<{ clipId: string; startMs: number; endMs: number } | null>(null)
function startSubtitleDrag(sc: TimelineSubtitleClip, e: PointerEvent) {
  if (e.button !== 0) return
  e.stopPropagation()
  props.store.selection.value = { kind: 'subtitle', clipId: sc.id }
  void props.compositor.seek(sc.start_ms + 50)
  const startX = e.clientX
  const origStart = sc.start_ms
  const span = sc.end_ms - sc.start_ms
  subDragPreview.value = { clipId: sc.id, startMs: origStart, endMs: sc.end_ms }
  const onMove = (ev: PointerEvent) => {
    const nextStart = Math.max(0, Math.round(origStart + (ev.clientX - startX) / pxPerMs.value))
    subDragPreview.value = { clipId: sc.id, startMs: nextStart, endMs: nextStart + span }
  }
  const onUp = () => {
    window.removeEventListener('pointermove', onMove)
    window.removeEventListener('pointerup', onUp)
    const final = subDragPreview.value
    subDragPreview.value = null
    if (final && final.startMs !== origStart) {
      props.store.updateSubtitleClip(sc.id, { start_ms: final.startMs, end_ms: final.endMs }, '移动字幕时间位置')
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
  if (mod && e.key.toLowerCase() === 'z' && !e.shiftKey) {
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
  } else if (!mod && e.key.toLowerCase() === 's') {
    e.preventDefault()
    e.stopImmediatePropagation()
    props.store.splitAtPlayhead(props.currentTimeMs)
  } else if (e.key === 'Delete' || e.key === 'Backspace') {
    const sel = props.store.selection.value
    if (!sel) return
    e.preventDefault()
    e.stopImmediatePropagation()
    if (sel.kind === 'video') props.store.removeVideoClip(sel.clipId)
    else if (sel.kind === 'audio') props.store.removeAudioClip(sel.trackId, sel.clipId)
    else if (sel.kind === 'subtitle') props.store.removeSubtitleClip(sel.clipId)
  } else if (e.key === 'Escape') {
    e.preventDefault()
    e.stopImmediatePropagation()
    emit('close')
  }
}

onMounted(() => window.addEventListener('keydown', onEditorKey, true))
onBeforeUnmount(() => window.removeEventListener('keydown', onEditorKey, true))
</script>

<template>
  <Teleport to="body">
    <div v-if="open" class="editor-fs v2-theme" role="dialog" aria-label="全屏视频剪辑台" @click="versionMenuOpen = false">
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
        <main class="monitor-pane">
          <div class="stage-box">
            <canvas ref="canvasEl" class="stage-canvas" @click="compositor.togglePlay()" />
            <div v-if="!store.timeline.value.video_clips.length" class="stage-empty">
              <p>主画面轨为空</p>
              <small>点击下方「+ 视频 / + 图片」从素材库加入，或返回画布选中节点点击「+ 加入剪辑」</small>
            </div>
            <span v-else-if="buffering" class="stage-buf">媒体缓冲中…</span>
          </div>
          <div class="transport">
            <button type="button" title="回到开头" @click="compositor.seek(0)">|&lt;&lt;</button>
            <button type="button" class="play-btn" :disabled="!store.timeline.value.video_clips.length" @click="compositor.togglePlay()">
              {{ playing ? '⏸ 暂停' : '▶ 播放' }}
            </button>
            <span class="tc">{{ formatTimecode(currentTimeMs) }} / {{ formatTimecode(store.durationMs.value) }}</span>
            <button type="button" :disabled="!store.timeline.value.video_clips.length" title="在播放头分割片段 (S)" @click="store.splitAtPlayhead(currentTimeMs)">
              ✂ 分割 (S)
            </button>
          </div>
        </main>

        <ClipInspector
          :store="store"
          :current-time-ms="currentTimeMs"
          @locate-node="emit('locateNode', $event)"
          @open-subtitle-import="subtitleImportOpen = true"
          @add-audio-for-role="assetPicker = { type: 'audio', audioRole: $event }"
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
            <button type="button" class="accent" @click="subtitleImportOpen = true">💬 导入台词</button>
            <button v-if="selectedCanvasCount > 0" type="button" class="accent" @click="emit('addSelectedFromCanvas')">
              ＋ 导入画布选中 ({{ selectedCanvasCount }})
            </button>
            <button type="button" :disabled="!store.timeline.value.video_clips.length" @click="store.splitAtPlayhead(currentTimeMs)">
              ✂ 分割
            </button>
          </div>
          <div class="tl-tools-right">
            <span class="hint-keys">Space 播放 · S 分割 · Del 删除 · Ctrl+Z 撤销</span>
            <label class="zoom-ctl">
              <span>缩放</span>
              <input v-model.number="pxPerSec" type="range" min="24" max="160" step="4" />
            </label>
          </div>
        </div>

        <div ref="timelineScrollEl" class="tl-scroll">
          <div class="tl-surface" :style="{ width: `${totalTrackWidth + 96}px` }">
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
            <div class="playhead" :style="{ left: `${playheadLeft + 96}px` }">
              <div class="ph-cap" />
            </div>

            <!-- Subtitle Track -->
            <div class="track-row sub-row">
              <div class="track-label">
                <span>字幕轨</span>
                <button type="button" class="mini-plus" title="在播放头新建字幕" @click="store.addSubtitleClip(currentTimeMs)">＋</button>
              </div>
              <div class="track-lanes sub-lane" @click="store.selection.value = null">
                <div
                  v-for="sc in store.timeline.value.subtitle_clips"
                  :key="sc.id"
                  class="sub-clip"
                  :class="{ selected: store.selection.value?.kind === 'subtitle' && store.selection.value.clipId === sc.id }"
                  :style="{
                    left: `${(subDragPreview?.clipId === sc.id ? subDragPreview.startMs : sc.start_ms) * pxPerMs}px`,
                    width: `${Math.max(30, ((subDragPreview?.clipId === sc.id ? subDragPreview.endMs - subDragPreview.startMs : sc.end_ms - sc.start_ms)) * pxPerMs)}px`,
                  }"
                  :title="`${sc.text} (${(sc.start_ms / 1000).toFixed(1)}s - ${(sc.end_ms / 1000).toFixed(1)}s)`"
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
              <div class="track-lanes main-lane" @click="store.selection.value = null">
                <div v-if="!store.layout.value.length" class="track-empty-msg">
                  暂无镜头，从左上按钮或画布添加视频/图片
                </div>
                <div
                  v-for="placed in store.layout.value"
                  :key="placed.clip.id"
                  class="tl-clip"
                  :class="{
                    selected: store.selection.value?.kind === 'video' && store.selection.value.clipId === placed.clip.id,
                    'drop-target': dragOverIdx === placed.index && dragFromIdx !== placed.index,
                    'is-image': placed.clip.media_type === 'image',
                  }"
                  :style="{
                    left: `${placed.startMs * pxPerMs}px`,
                    width: `${clipWidthPx(placed.clip)}px`,
                  }"
                  draggable="true"
                  @click.stop="store.selection.value = { kind: 'video', clipId: placed.clip.id }; compositor.seek(placed.startMs)"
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
              <div class="track-lanes audio-lane" @click="store.selection.value = null">
                <div
                  v-for="ac in track.clips"
                  :key="ac.id"
                  class="audio-clip"
                  :class="{ selected: store.selection.value?.kind === 'audio' && store.selection.value.clipId === ac.id }"
                  :style="{
                    left: `${(audioDragPreview?.clipId === ac.id ? audioDragPreview.startMs : ac.start_ms) * pxPerMs}px`,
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
    :media-type="assetPicker?.type || 'video'"
    multiple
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
.ratio-pills {
  display: flex;
  gap: 4px;
  padding: 2px;
  border-radius: 8px;
  background: var(--ws-surface);
  border: 1px solid var(--ws-border);
}
.ratio-pills button {
  padding: 4px 9px;
  font-size: 11px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--ws-text-muted);
  cursor: pointer;
}
.ratio-pills button.on {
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
.monitor-pane {
  min-height: 0;
  display: grid;
  grid-template-rows: minmax(0, 1fr) 44px;
  padding: 12px 16px 8px;
  background: #0d0f11;
}
.stage-box {
  position: relative;
  min-height: 0;
  display: grid;
  place-items: center;
  overflow: hidden;
}
.stage-canvas {
  max-width: 100%;
  max-height: 100%;
  background: #000;
  border-radius: 8px;
  box-shadow: 0 12px 36px rgba(0, 0, 0, 0.55);
  cursor: pointer;
}
.stage-empty {
  position: absolute;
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
  align-items: center;
  justify-content: center;
  gap: 10px;
  padding-top: 6px;
}
.transport button {
  height: 30px;
  padding: 0 11px;
  font-size: 12px;
  border-radius: 7px;
  border: 1px solid var(--ws-border);
  background: var(--ws-surface);
  color: var(--ws-text);
  cursor: pointer;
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
  padding: 0 12px;
  border-bottom: 1px solid var(--ws-border);
}
.tl-tools-left,
.tl-tools-right {
  display: flex;
  align-items: center;
  gap: 7px;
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
}
.tl-tools-left button.accent {
  border-color: color-mix(in srgb, var(--ws-primary) 50%, var(--ws-border));
  color: var(--ws-primary);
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
  top: 0;
  bottom: 0;
  width: 2px;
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
.track-row.sub-row {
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
.sub-lane {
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
@media (max-width: 960px) {
  .fs-upper {
    grid-template-columns: minmax(0, 1fr);
    grid-template-rows: minmax(0, 1fr) auto;
  }
  .hint-keys {
    display: none;
  }
}
</style>
