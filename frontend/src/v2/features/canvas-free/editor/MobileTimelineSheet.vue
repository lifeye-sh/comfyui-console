<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import type {
  TimelineAspectRatio,
  TimelineColorPreset,
  TimelineKenBurnsPreset,
  TimelineOverlayClip,
  TimelineResolutionPreset,
  TimelineTransitionType,
} from '@/api/modules'
import AssetPicker from '@/v2/components/AssetPicker.vue'
import type { ResourceItem } from '@/v2/features/assets/model'
import ClipThumb from './ClipThumb.vue'
import SubtitleImportModal from './SubtitleImportModal.vue'
import type { TimelineCompositor } from './TimelineCompositor'
import {
  clampOverlayRect,
  COLOR_PRESET_LABELS,
  defaultColor,
  formatTimecode,
  IMAGE_MAX_MS,
  IMAGE_MIN_MS,
  KEN_BURNS_LABELS,
  MIN_CLIP_MS,
  MOSAIC_MODE_LABELS,
  OVERLAY_KIND_LABELS,
  previewCanvasSize,
  TRANSITION_LABELS,
  TRANSITION_MAX_MS,
  TRANSITION_MIN_MS,
} from './types'
import type { TimelineStore } from './useTimelineStore'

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

type MobileEditorTab = 'clips' | 'audio' | 'subtitles' | 'overlays' | 'settings'
type ClipSubTab = 'edit' | 'color' | 'transition'
type PickerRequest =
  | { mode: 'video' }
  | { mode: 'image' }
  | { mode: 'audio'; role: 'bgm' | 'voice' }
  | { mode: 'sticker' }
  | { mode: 'replaceSticker'; clipId: string }

const canvasEl = ref<HTMLCanvasElement | null>(null)
const overlayStageFrameEl = ref<HTMLElement | null>(null)
const activeTab = ref<MobileEditorTab>('clips')
const clipSubTab = ref<ClipSubTab>('edit')
const compactStage = ref(false)
const batchMode = ref(false)
const versionMenuOpen = ref(false)
const subtitleImportOpen = ref(false)
const assetPickerState = ref<PickerRequest | null>(null)

// Fullscreen mobile playback HUD
const playerFullscreen = ref(false)
const fsHudVisible = ref(true)
let fsHudTimer: ReturnType<typeof setTimeout> | null = null

function clearFsHudTimer() {
  if (fsHudTimer) {
    clearTimeout(fsHudTimer)
    fsHudTimer = null
  }
}

function bumpFsHud() {
  fsHudVisible.value = true
  clearFsHudTimer()
  if (playerFullscreen.value && props.playing) {
    fsHudTimer = setTimeout(() => {
      fsHudVisible.value = false
    }, 2600)
  }
}

function enterPlayerFullscreen() {
  if (!props.store.timeline.value.video_clips.length) return
  playerFullscreen.value = true
  bumpFsHud()
}

function exitPlayerFullscreen() {
  playerFullscreen.value = false
  clearFsHudTimer()
}

watch(
  () => [props.open, canvasEl.value] as const,
  ([isOpen, el]) => {
    if (isOpen && el) {
      props.compositor.mount(el)
    } else if (!isOpen) {
      playerFullscreen.value = false
      clearFsHudTimer()
      versionMenuOpen.value = false
      props.compositor.pause()
      props.compositor.mount(null)
    }
  },
  { immediate: true },
)

onBeforeUnmount(() => {
  clearFsHudTimer()
  props.compositor.pause()
  props.compositor.mount(null)
})

const assetPickerMediaType = computed<'video' | 'image' | 'audio'>(() => {
  const req = assetPickerState.value
  if (!req) return 'video'
  if (req.mode === 'video') return 'video'
  if (req.mode === 'audio') return 'audio'
  return 'image'
})

const stageAspectStyle = computed(() => {
  const { width, height } = previewCanvasSize(props.store.aspectRatio.value)
  return { aspectRatio: `${width} / ${height}` }
})

const selectedPlacedClip = computed(() => {
  const id = props.store.selectedClipId.value
  if (!id) return props.store.layout.value[0] || null
  return props.store.layout.value.find((p) => p.clip.id === id) || props.store.layout.value[0] || null
})

watch(
  () => props.store.layout.value.length,
  (len) => {
    if (len > 0 && !props.store.selectedClipId.value) {
      props.store.selectVideoClip(props.store.layout.value[0].clip.id, 'replace')
    }
  },
)

const allAudioClips = computed(() =>
  props.store.timeline.value.audio_tracks.flatMap((track) =>
    track.clips.map((clip) => ({ track, clip })),
  ),
)

const totalAudioClips = computed(() => allAudioClips.value.length)
const totalSubtitles = computed(() => props.store.timeline.value.subtitle_clips.length)
const totalOverlays = computed(() => props.store.overlayClips.value.length)

const activeStageOverlays = computed(() => {
  const ms = props.currentTimeMs
  return props.store.overlayClips.value.filter((o) => ms >= o.start_ms && ms <= o.end_ms)
})

const selectedOverlay = computed(() => props.store.selectedOverlay.value || props.store.overlayClips.value[0] || null)

// ---- Interactive touch drag/resize for overlays directly on the mobile stage ----
const overlayStagePreview = ref<{ clipId: string; x: number; y: number; w: number; h: number } | null>(null)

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
  if (playerFullscreen.value) return
  e.stopPropagation()
  e.preventDefault()
  if (props.playing) props.compositor.pause()
  props.store.selectOverlayClip(ov.id, 'replace')
  activeTab.value = 'overlays'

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
      const minFrac = 0.06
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
    window.removeEventListener('pointercancel', onUp)
    overlayStagePreview.value = null
    props.compositor.setTransientOverlay(null)
    if (moved) {
      props.store.updateOverlayClip(ov.id, cur, mode === 'move' ? '移动叠加层画面位置' : '调整叠加层尺寸')
    }
  }

  window.addEventListener('pointermove', onMove)
  window.addEventListener('pointerup', onUp)
  window.addEventListener('pointercancel', onUp)
}

function toggleBatchMode() {
  batchMode.value = !batchMode.value
  if (!batchMode.value) {
    const first = props.store.selectedClipId.value || props.store.layout.value[0]?.clip.id
    if (first) props.store.selectVideoClip(first, 'replace')
    else props.store.clearSelection()
  }
}

function onTapClipCard(clipId: string, startMs: number) {
  if (batchMode.value) {
    props.store.selectVideoClip(clipId, 'toggle')
    return
  }
  props.store.selectVideoClip(clipId, 'replace')
  void props.compositor.seek(startMs)
}

function moveClip(index: number, delta: -1 | 1) {
  const target = index + delta
  if (target < 0 || target >= props.store.timeline.value.video_clips.length) return
  props.store.reorderVideoClips(index, target)
}

function setTrimInAtPlayhead() {
  const placed = selectedPlacedClip.value
  if (!placed || placed.clip.media_type !== 'video') return
  const speed = placed.clip.speed || 1
  const localOutMs = Math.max(0, props.currentTimeMs - placed.startMs)
  const srcOffset = Math.round((placed.clip.trim_start_ms ?? 0) + localOutMs * speed)
  const end = placed.clip.trim_end_ms ?? placed.clip.source_duration_ms ?? 5000
  if (srcOffset < end - MIN_CLIP_MS) {
    props.store.trimVideoClip(placed.clip.id, srcOffset, end)
  }
}

function setTrimOutAtPlayhead() {
  const placed = selectedPlacedClip.value
  if (!placed || placed.clip.media_type !== 'video') return
  const speed = placed.clip.speed || 1
  const localOutMs = Math.max(0, props.currentTimeMs - placed.startMs)
  const srcOffset = Math.round((placed.clip.trim_start_ms ?? 0) + localOutMs * speed)
  const start = placed.clip.trim_start_ms ?? 0
  if (srcOffset > start + MIN_CLIP_MS) {
    props.store.trimVideoClip(placed.clip.id, start, srcOffset)
  }
}

function applyTransitionToAll(type: TimelineTransitionType, durationMs: number) {
  const clips = props.store.timeline.value.video_clips
  for (let i = 0; i < clips.length - 1; i++) {
    props.store.setClipTransition(clips[i].id, { type, duration_ms: durationMs })
  }
}

function applyColorPreset(clipId: string, preset: TimelineColorPreset) {
  const meta = COLOR_PRESET_LABELS[preset]
  props.store.setClipColor(clipId, {
    preset,
    brightness: meta.brightness,
    contrast: meta.contrast,
    saturation: meta.saturation,
  })
}

async function onCreateVersion(duplicate: boolean) {
  versionMenuOpen.value = false
  const title = window.prompt(duplicate ? '复制为新版本名称' : '新建空白版本名称', duplicate ? `${props.store.title.value} 副本` : '新剪辑版本')
  if (!title || !title.trim()) return
  await props.store.createVersion({ title: title.trim(), duplicate })
}

async function onRenameVersion() {
  versionMenuOpen.value = false
  const title = window.prompt('重命名当前版本', props.store.title.value)
  if (!title || !title.trim()) return
  await props.store.renameActiveVersion(title.trim())
}

async function onPickAssets(items: ResourceItem[]) {
  const req = assetPickerState.value
  assetPickerState.value = null
  if (!req || !items.length) return
  if (req.mode === 'audio') {
    await props.store.addAudioToTrack(items, undefined, req.role, Math.round(props.currentTimeMs))
    activeTab.value = 'audio'
  } else if (req.mode === 'sticker') {
    await props.store.addStickerOverlay(items, Math.round(props.currentTimeMs))
    activeTab.value = 'overlays'
  } else if (req.mode === 'replaceSticker') {
    const first = items[0]
    if (first) {
      props.store.updateOverlayClip(req.clipId, { resource_id: first.id, title: first.filename }, '替换贴图素材')
    }
  } else {
    await props.store.addLibraryResources(items, req.mode)
    activeTab.value = 'clips'
  }
}

function onAddTextOverlay() {
  props.store.addTextOverlay(Math.round(props.currentTimeMs))
  activeTab.value = 'overlays'
}

function onAddMosaicOverlay() {
  props.store.addMosaicOverlay(Math.round(props.currentTimeMs))
  activeTab.value = 'overlays'
}

function onAddSubtitle() {
  props.store.addSubtitleClip(Math.round(props.currentTimeMs))
  activeTab.value = 'subtitles'
}

const speedPresets = [0.5, 0.75, 1, 1.25, 1.5, 2, 3]
const textColorSwatches = ['#FFFFFF', '#FDE047', '#38BDF8', '#FB7185', '#4ADE80', '#111827']
</script>

<template>
  <Teleport to="body">
    <div
      v-if="open"
      class="m-editor-studio v2-theme"
      role="dialog"
      aria-modal="true"
      aria-label="移动端视频剪辑台"
      @click="versionMenuOpen = false"
    >
      <!-- 1. Pinned Top Header -->
      <header class="m-top-bar">
        <button type="button" class="m-back-btn" @click="emit('close')">‹ 画布</button>

        <div class="m-ver-wrap" @click.stop>
          <button type="button" class="m-ver-btn" @click="versionMenuOpen = !versionMenuOpen">
            <span>🎬 {{ store.title.value }}</span>
            <small>▾</small>
          </button>
          <div v-if="versionMenuOpen" class="m-ver-menu">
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
            <button type="button" @click="onCreateVersion(false)">＋ 新建空白版本</button>
            <button type="button" @click="onCreateVersion(true)">⧉ 复制当前版本</button>
            <button type="button" @click="onRenameVersion">✎ 重命名版本</button>
          </div>
        </div>

        <div class="m-top-right">
          <span
            class="m-save-pill"
            :class="{ saving: store.saving.value, err: !!store.saveError.value }"
            :title="store.saveError.value || (store.saving.value ? '保存中' : '已自动保存')"
          />
          <button type="button" class="m-ico-btn" :disabled="!store.canUndo.value" aria-label="撤销" @click="store.undo()">↶</button>
          <button type="button" class="m-ico-btn" :disabled="!store.canRedo.value" aria-label="重做" @click="store.redo()">↷</button>
          <button
            type="button"
            class="m-export-btn"
            :disabled="!store.timeline.value.video_clips.length"
            @click="emit('openExport')"
          >
            {{ store.activeRender.value ? `${store.activeRender.value.progress}%` : '导出' }}
          </button>
        </div>
      </header>

      <!-- 2. Pinned Preview Stage + Transport -->
      <section
        class="m-stage-wrap"
        :class="{
          compact: compactStage,
          'is-player-fs': playerFullscreen,
          'hud-hidden': playerFullscreen && !fsHudVisible && playing,
        }"
        @pointerdown="playerFullscreen && bumpFsHud()"
      >
        <div class="m-stage-box" @click="playerFullscreen ? bumpFsHud() : compositor.togglePlay()">
          <div class="m-stage-frame" :style="stageAspectStyle">
            <canvas ref="canvasEl" class="m-canvas" />
            <!-- Interactive Touch Overlay Boxes -->
            <div v-if="!playerFullscreen && store.timeline.value.video_clips.length" class="m-ov-layer">
              <div
                v-for="ov in activeStageOverlays"
                :key="ov.id"
                class="m-ov-box"
                :class="[`kind-${ov.kind}`, { selected: store.isOverlayClipSelected(ov.id) }]"
                :style="overlayBoxStyle(ov)"
                @pointerdown="startStageOverlayDrag(ov, 'move', $event)"
                @click.stop
              >
                <template v-if="store.isOverlayClipSelected(ov.id)">
                  <span class="m-ov-tag">{{ OVERLAY_KIND_LABELS[ov.kind] }}</span>
                  <button type="button" class="m-ov-del" @pointerdown.stop @click.stop="store.removeOverlayClip(ov.id)">×</button>
                  <i class="m-ov-h nw" @pointerdown="startStageOverlayDrag(ov, 'nw', $event)" />
                  <i class="m-ov-h ne" @pointerdown="startStageOverlayDrag(ov, 'ne', $event)" />
                  <i class="m-ov-h sw" @pointerdown="startStageOverlayDrag(ov, 'sw', $event)" />
                  <i class="m-ov-h se" @pointerdown="startStageOverlayDrag(ov, 'se', $event)" />
                </template>
              </div>
            </div>
            <div ref="overlayStageFrameEl" class="m-frame-probe" />
          </div>

          <div v-if="!store.timeline.value.video_clips.length" class="m-empty-stage">
            暂无镜头，点击下方「＋ 视频 / 图片」添加
          </div>
          <span v-else-if="buffering" class="m-buf">缓冲中…</span>

          <!-- Quick Stage Controls (Normal Mode) -->
          <div v-if="!playerFullscreen" class="m-stage-floats" @click.stop>
            <button
              type="button"
              :title="store.timeline.value.canvas.fit_mode === 'contain' ? '完整留白' : '铺满裁剪'"
              @click="store.setCanvasFitMode(store.timeline.value.canvas.fit_mode === 'contain' ? 'cover' : 'contain')"
            >
              {{ store.timeline.value.canvas.fit_mode === 'contain' ? '⬒' : '⬓' }}
            </button>
            <button type="button" :title="compactStage ? '展开大预览' : '收起预览留更多操作区'" @click="compactStage = !compactStage">
              {{ compactStage ? '⤢' : '⤡' }}
            </button>
            <button
              type="button"
              :disabled="!store.timeline.value.video_clips.length"
              title="全屏播放"
              @click="enterPlayerFullscreen"
            >
              ⛶
            </button>
          </div>

          <!-- Fullscreen Playback HUD -->
          <template v-if="playerFullscreen">
            <div class="m-fs-top" @click.stop>
              <span>🎬 {{ store.title.value }} · {{ store.aspectRatio.value === 'source' ? '原比例' : store.aspectRatio.value }}</span>
              <button type="button" @click="exitPlayerFullscreen">✕ 退出全屏</button>
            </div>
            <div class="m-fs-bottom" @click.stop>
              <input
                type="range"
                class="m-scrub"
                min="0"
                :max="Math.max(100, store.durationMs.value)"
                step="50"
                :value="currentTimeMs"
                @pointerdown="playing && compositor.pause()"
                @input="compositor.seek(Number(($event.target as HTMLInputElement).value))"
              />
              <div class="m-fs-row">
                <button type="button" @click="compositor.seek(Math.max(0, currentTimeMs - 5000))">-5s</button>
                <button type="button" class="play" @click="compositor.togglePlay(); bumpFsHud()">{{ playing ? '⏸ 暂停' : '▶ 播放' }}</button>
                <button type="button" @click="compositor.seek(Math.min(store.durationMs.value, currentTimeMs + 5000))">+5s</button>
                <span class="m-tc">{{ formatTimecode(currentTimeMs) }} / {{ formatTimecode(store.durationMs.value) }}</span>
              </div>
            </div>
          </template>
        </div>

        <!-- Transport & Scrubber Bar -->
        <div v-if="!playerFullscreen" class="m-transport">
          <button
            type="button"
            class="m-play-btn"
            :disabled="!store.timeline.value.video_clips.length"
            @click="compositor.togglePlay()"
          >
            {{ playing ? '⏸' : '▶' }}
          </button>
          <button
            type="button"
            class="m-step-btn"
            :disabled="!store.timeline.value.video_clips.length"
            @click="compositor.seek(Math.max(0, currentTimeMs - 1000))"
          >
            -1s
          </button>
          <input
            type="range"
            class="m-scrub"
            min="0"
            :max="Math.max(100, store.durationMs.value)"
            step="50"
            :value="currentTimeMs"
            :disabled="!store.timeline.value.video_clips.length"
            @pointerdown="playing && compositor.pause()"
            @input="compositor.seek(Number(($event.target as HTMLInputElement).value))"
          />
          <button
            type="button"
            class="m-step-btn"
            :disabled="!store.timeline.value.video_clips.length"
            @click="compositor.seek(Math.min(store.durationMs.value, currentTimeMs + 1000))"
          >
            +1s
          </button>
          <button
            type="button"
            class="m-split-btn"
            :disabled="!store.timeline.value.video_clips.length"
            title="在播放头位置分割片段"
            @click="store.splitAtPlayhead(currentTimeMs)"
          >
            ✂ 分割
          </button>
          <span class="m-tc">{{ formatTimecode(currentTimeMs) }}</span>
        </div>
      </section>

      <!-- 3. Pinned Horizontal Filmstrip & Quick Add Row -->
      <section class="m-strip-section">
        <div class="m-strip-head">
          <span class="m-strip-title">镜头轨 ({{ store.layout.value.length }}) · {{ formatTimecode(store.durationMs.value) }}</span>
          <div class="m-strip-tools">
            <button v-if="selectedCanvasCount > 0" type="button" class="accent" @click="emit('addSelectedFromCanvas')">
              ＋ 画布({{ selectedCanvasCount }})
            </button>
            <button type="button" @click="assetPickerState = { mode: 'video' }">＋ 视频</button>
            <button type="button" @click="assetPickerState = { mode: 'image' }">＋ 图片</button>
            <button
              v-if="store.layout.value.length > 1"
              type="button"
              :class="{ on: batchMode || store.isBatchSelection.value }"
              @click="toggleBatchMode"
            >
              {{ batchMode ? '完成多选' : '☑ 多选' }}
            </button>
          </div>
        </div>

        <button
          v-if="store.replacementCandidates.value.size > 0"
          type="button"
          class="m-upgrade-banner"
          @click="store.replaceAllDetectedClips()"
        >
          ✨ 画布有 {{ store.replacementCandidates.value.size }} 个新生成镜头，点击一键替换
        </button>

        <div v-if="store.layout.value.length" class="m-filmstrip">
          <button
            v-for="placed in store.layout.value"
            :key="placed.clip.id"
            type="button"
            class="m-strip-item"
            :class="{
              selected: store.isVideoClipSelected(placed.clip.id),
              playing: currentTimeMs >= placed.startMs && currentTimeMs < placed.endMs,
            }"
            @click="onTapClipCard(placed.clip.id, placed.startMs)"
          >
            <div class="m-strip-thumb">
              <ClipThumb :resource-id="placed.clip.resource_id" :media-type="placed.clip.media_type" />
              <span class="m-strip-idx">#{{ placed.index + 1 }}</span>
              <span v-if="batchMode" class="m-strip-check" :class="{ on: store.isVideoClipSelected(placed.clip.id) }">
                {{ store.isVideoClipSelected(placed.clip.id) ? '✓' : '' }}
              </span>
              <span v-if="placed.clip.speed && placed.clip.speed !== 1" class="m-strip-speed">{{ placed.clip.speed }}x</span>
              <span class="m-strip-dur">{{ (placed.durationMs / 1000).toFixed(1) }}s</span>
            </div>
            <span class="m-strip-name">{{ placed.clip.title || `#${placed.clip.resource_id}` }}</span>
          </button>
        </div>

        <div v-if="batchMode || (store.isBatchSelection.value && store.selectedVideoIds.value.length > 1)" class="m-batch-strip">
          <span>已选 <b>{{ store.selectedVideoIds.value.length }}</b> 段</span>
          <button type="button" @click="store.selectAllVideoClips()">全选</button>
          <button type="button" :disabled="!store.selectedVideoIds.value.length" @click="store.shiftSelectedVideoClipsOrder('prev')">◀ 前移</button>
          <button type="button" :disabled="!store.selectedVideoIds.value.length" @click="store.shiftSelectedVideoClipsOrder('next')">后移 ▶</button>
          <button type="button" class="danger" :disabled="!store.selectedVideoIds.value.length" @click="store.removeSelectedItems()">删除</button>
        </div>
      </section>

      <!-- 4. Scrollable Workspace Panel -->
      <main class="m-workspace">
        <!-- TAB: CLIPS -->
        <template v-if="activeTab === 'clips'">
          <div v-if="batchMode && store.selectedVideoIds.value.length >= 2" class="m-panel-card">
            <h4>批量调整已选 {{ store.selectedVideoIds.value.length }} 个镜头</h4>
            <div class="m-field-row">
              <span>批量倍速</span>
              <div class="m-pill-row">
                <button
                  v-for="sp in [0.5, 1, 1.25, 1.5, 2]"
                  :key="sp"
                  type="button"
                  @click="store.batchUpdateSelectedVideoClips({ speed: sp }, `批量 ${sp}x 倍速`)"
                >
                  {{ sp }}x
                </button>
              </div>
            </div>
            <div class="m-toggles">
              <button type="button" @click="store.batchUpdateSelectedVideoClips({ muted: true }, '批量静音')">🔇 全部静音</button>
              <button type="button" @click="store.batchUpdateSelectedVideoClips({ muted: false }, '批量恢复原声')">🔊 恢复原声</button>
              <button type="button" @click="store.duplicateSelectedVideoClips()">⧉ 批量复制</button>
            </div>
          </div>

          <div v-else-if="selectedPlacedClip" class="m-panel-card">
            <div class="m-clip-head">
              <div class="m-clip-title">
                <b>#{{ selectedPlacedClip.index + 1 }} {{ selectedPlacedClip.clip.title || `#${selectedPlacedClip.clip.resource_id}` }}</b>
                <small>{{ (selectedPlacedClip.durationMs / 1000).toFixed(1) }}s · {{ selectedPlacedClip.clip.media_type === 'video' ? '视频' : '图片' }}</small>
              </div>
              <div class="m-clip-ops">
                <button type="button" :disabled="selectedPlacedClip.index === 0" title="左移" @click="moveClip(selectedPlacedClip.index, -1)">←</button>
                <button type="button" :disabled="selectedPlacedClip.index >= store.layout.value.length - 1" title="右移" @click="moveClip(selectedPlacedClip.index, 1)">→</button>
                <button type="button" title="复制片段" @click="store.duplicateVideoClip(selectedPlacedClip.clip.id)">⧉</button>
                <button
                  v-if="selectedPlacedClip.clip.source_node_id"
                  type="button"
                  title="回到画布节点"
                  @click="emit('close'); emit('locateNode', selectedPlacedClip.clip.source_node_id!)"
                >
                  ⌖
                </button>
                <button type="button" class="danger" title="移除" @click="store.removeVideoClip(selectedPlacedClip.clip.id)">×</button>
              </div>
            </div>

            <button
              v-if="store.replacementCandidates.value.get(selectedPlacedClip.clip.id)"
              type="button"
              class="m-card-replace"
              @click="
                (() => {
                  const c = store.replacementCandidates.value.get(selectedPlacedClip!.clip.id)!
                  void store.replaceClipMedia(selectedPlacedClip!.clip.id, {
                    resourceId: c.newResourceId,
                    sourceNodeId: c.newSourceNodeId,
                    title: c.title,
                    mediaType: c.mediaType,
                  })
                })()
              "
            >
              ✨ 替换为画布新版：{{ store.replacementCandidates.value.get(selectedPlacedClip.clip.id)!.title }}
            </button>

            <div class="m-subtabs">
              <button type="button" :class="{ on: clipSubTab === 'edit' }" @click="clipSubTab = 'edit'">剪辑与变速</button>
              <button type="button" :class="{ on: clipSubTab === 'color' }" @click="clipSubTab = 'color'">调色滤镜</button>
              <button type="button" :class="{ on: clipSubTab === 'transition' }" @click="clipSubTab = 'transition'">片间转场</button>
            </div>

            <!-- Clip Sub-tab: Edit & Speed -->
            <template v-if="clipSubTab === 'edit'">
              <template v-if="selectedPlacedClip.clip.media_type === 'video'">
                <div class="m-trim-quick">
                  <button type="button" @click="setTrimInAtPlayhead">⌈ 设当前为入点</button>
                  <button type="button" @click="setTrimOutAtPlayhead">设当前为出点 ⌉</button>
                  <button
                    type="button"
                    @click="store.trimVideoClip(selectedPlacedClip.clip.id, 0, selectedPlacedClip.clip.source_duration_ms || 5000)"
                  >
                    重置裁剪
                  </button>
                </div>

                <label class="m-slider-row">
                  <span>入点 <b>{{ ((selectedPlacedClip.clip.trim_start_ms ?? 0) / 1000).toFixed(1) }}s</b></span>
                  <input
                    type="range"
                    min="0"
                    :max="Math.max(MIN_CLIP_MS, (selectedPlacedClip.clip.trim_end_ms ?? selectedPlacedClip.clip.source_duration_ms ?? 5000) - MIN_CLIP_MS)"
                    step="100"
                    :value="selectedPlacedClip.clip.trim_start_ms ?? 0"
                    @input="
                      store.trimVideoClip(
                        selectedPlacedClip.clip.id,
                        Number(($event.target as HTMLInputElement).value),
                        selectedPlacedClip.clip.trim_end_ms ?? selectedPlacedClip.clip.source_duration_ms ?? 5000,
                      )
                    "
                  />
                </label>
                <label class="m-slider-row">
                  <span>出点 <b>{{ ((selectedPlacedClip.clip.trim_end_ms ?? selectedPlacedClip.clip.source_duration_ms ?? 5000) / 1000).toFixed(1) }}s</b></span>
                  <input
                    type="range"
                    :min="(selectedPlacedClip.clip.trim_start_ms ?? 0) + MIN_CLIP_MS"
                    :max="selectedPlacedClip.clip.source_duration_ms || 30000"
                    step="100"
                    :value="selectedPlacedClip.clip.trim_end_ms ?? selectedPlacedClip.clip.source_duration_ms ?? 5000"
                    @input="
                      store.trimVideoClip(
                        selectedPlacedClip.clip.id,
                        selectedPlacedClip.clip.trim_start_ms ?? 0,
                        Number(($event.target as HTMLInputElement).value),
                      )
                    "
                  />
                </label>

                <div class="m-field-row">
                  <span>播放倍速 ({{ (selectedPlacedClip.clip.speed || 1).toFixed(2).replace(/\.00$/, '') }}x)</span>
                  <div class="m-pill-row">
                    <button
                      v-for="sp in speedPresets"
                      :key="sp"
                      type="button"
                      :class="{ on: Math.abs((selectedPlacedClip.clip.speed || 1) - sp) < 0.01 }"
                      @click="store.setClipSpeed(selectedPlacedClip.clip.id, sp)"
                    >
                      {{ sp }}x
                    </button>
                  </div>
                </div>

                <label class="m-slider-row">
                  <span>原声音量 <b>{{ Math.round((selectedPlacedClip.clip.volume ?? 1) * 100) }}%</b></span>
                  <input
                    type="range"
                    min="0"
                    max="2"
                    step="0.05"
                    :value="selectedPlacedClip.clip.volume ?? 1"
                    @input="store.updateVideoClip(selectedPlacedClip.clip.id, { volume: Number(($event.target as HTMLInputElement).value), muted: false }, '调整片段音量')"
                  />
                </label>

                <div class="m-toggles">
                  <button
                    type="button"
                    :class="{ on: !!selectedPlacedClip.clip.muted }"
                    @click="store.updateVideoClip(selectedPlacedClip.clip.id, { muted: !selectedPlacedClip.clip.muted }, '切换静音')"
                  >
                    {{ selectedPlacedClip.clip.muted ? '🔇 已静音' : '🔊 原声' }}
                  </button>
                  <button
                    type="button"
                    :class="{ on: !!selectedPlacedClip.clip.reverse }"
                    @click="store.updateVideoClip(selectedPlacedClip.clip.id, { reverse: !selectedPlacedClip.clip.reverse }, '切换倒放')"
                  >
                    {{ selectedPlacedClip.clip.reverse ? '⏪ 倒放中' : '▶ 正放' }}
                  </button>
                  <button
                    type="button"
                    :class="{ on: !!selectedPlacedClip.clip.freeze_frame_ms }"
                    @click="store.setClipFreezeFrame(selectedPlacedClip.clip.id, selectedPlacedClip.clip.freeze_frame_ms ? null : 2000)"
                  >
                    {{ selectedPlacedClip.clip.freeze_frame_ms ? `❄ 定格 ${(selectedPlacedClip.clip.freeze_frame_ms / 1000).toFixed(1)}s` : '❄ 尾帧定格' }}
                  </button>
                </div>
              </template>

              <template v-else>
                <label class="m-slider-row">
                  <span>图片停留时长 <b>{{ ((selectedPlacedClip.clip.duration_ms ?? 3000) / 1000).toFixed(1) }}s</b></span>
                  <input
                    type="range"
                    :min="IMAGE_MIN_MS"
                    :max="Math.min(15000, IMAGE_MAX_MS)"
                    step="250"
                    :value="selectedPlacedClip.clip.duration_ms ?? 3000"
                    @input="store.setImageDuration(selectedPlacedClip.clip.id, Number(($event.target as HTMLInputElement).value))"
                  />
                </label>
                <div class="m-field-row">
                  <span>动态运镜 (Ken Burns)</span>
                  <div class="m-pill-row">
                    <button
                      type="button"
                      :class="{ on: !selectedPlacedClip.clip.ken_burns?.enabled }"
                      @click="store.setClipKenBurns(selectedPlacedClip.clip.id, { enabled: false })"
                    >
                      关闭
                    </button>
                    <button
                      v-for="(label, key) in KEN_BURNS_LABELS"
                      :key="key"
                      type="button"
                      :class="{ on: selectedPlacedClip.clip.ken_burns?.enabled && selectedPlacedClip.clip.ken_burns?.preset === key }"
                      @click="store.setClipKenBurns(selectedPlacedClip.clip.id, { enabled: true, preset: key as TimelineKenBurnsPreset })"
                    >
                      {{ label }}
                    </button>
                  </div>
                </div>
              </template>
            </template>

            <!-- Clip Sub-tab: Color -->
            <template v-else-if="clipSubTab === 'color'">
              <div class="m-pill-row">
                <button
                  v-for="(meta, key) in COLOR_PRESET_LABELS"
                  :key="key"
                  type="button"
                  :class="{ on: (selectedPlacedClip.clip.color?.preset || 'none') === key }"
                  @click="applyColorPreset(selectedPlacedClip.clip.id, key as TimelineColorPreset)"
                >
                  {{ meta.label }}
                </button>
              </div>
              <label class="m-slider-row">
                <span>亮度 <b>{{ ((selectedPlacedClip.clip.color?.brightness ?? 0) * 100).toFixed(0) }}</b></span>
                <input
                  type="range"
                  min="-0.5"
                  max="0.5"
                  step="0.02"
                  :value="selectedPlacedClip.clip.color?.brightness ?? 0"
                  @input="store.setClipColor(selectedPlacedClip.clip.id, { brightness: Number(($event.target as HTMLInputElement).value) })"
                />
              </label>
              <label class="m-slider-row">
                <span>对比度 <b>{{ (selectedPlacedClip.clip.color?.contrast ?? 1).toFixed(2) }}</b></span>
                <input
                  type="range"
                  min="0.5"
                  max="1.8"
                  step="0.02"
                  :value="selectedPlacedClip.clip.color?.contrast ?? 1"
                  @input="store.setClipColor(selectedPlacedClip.clip.id, { contrast: Number(($event.target as HTMLInputElement).value) })"
                />
              </label>
              <label class="m-slider-row">
                <span>饱和度 <b>{{ (selectedPlacedClip.clip.color?.saturation ?? 1).toFixed(2) }}</b></span>
                <input
                  type="range"
                  min="0"
                  max="2"
                  step="0.05"
                  :value="selectedPlacedClip.clip.color?.saturation ?? 1"
                  @input="store.setClipColor(selectedPlacedClip.clip.id, { saturation: Number(($event.target as HTMLInputElement).value) })"
                />
              </label>
              <button type="button" class="m-soft-btn" @click="store.setClipColor(selectedPlacedClip.clip.id, defaultColor())">
                重置调色
              </button>
            </template>

            <!-- Clip Sub-tab: Transition -->
            <template v-else>
              <template v-if="selectedPlacedClip.index < store.layout.value.length - 1">
                <div class="m-pill-row">
                  <button
                    v-for="(label, key) in TRANSITION_LABELS"
                    :key="key"
                    type="button"
                    :class="{ on: (selectedPlacedClip.clip.transition_out?.type || 'none') === key }"
                    @click="store.setClipTransition(selectedPlacedClip.clip.id, { type: key as TimelineTransitionType, duration_ms: selectedPlacedClip.clip.transition_out?.duration_ms || 500 })"
                  >
                    {{ label }}
                  </button>
                </div>
                <label v-if="(selectedPlacedClip.clip.transition_out?.type || 'none') !== 'none'" class="m-slider-row">
                  <span>转场时长 <b>{{ ((selectedPlacedClip.clip.transition_out?.duration_ms ?? 500) / 1000).toFixed(2) }}s</b></span>
                  <input
                    type="range"
                    :min="TRANSITION_MIN_MS"
                    :max="TRANSITION_MAX_MS"
                    step="50"
                    :value="selectedPlacedClip.clip.transition_out?.duration_ms ?? 500"
                    @input="store.setClipTransition(selectedPlacedClip.clip.id, { duration_ms: Number(($event.target as HTMLInputElement).value) })"
                  />
                </label>
                <button
                  type="button"
                  class="m-soft-btn"
                  @click="applyTransitionToAll(selectedPlacedClip.clip.transition_out?.type || 'crossfade', selectedPlacedClip.clip.transition_out?.duration_ms || 500)"
                >
                  应用当前转场到全部片间
                </button>
              </template>
              <p v-else class="m-empty-hint">这是最后一个镜头，片间转场请选中前面的镜头设置。</p>
            </template>
          </div>

          <div v-else class="m-empty-hint">
            点击上方「＋ 视频 / ＋ 图片」添加素材，或返回画布选中节点点击「✂ 加入剪辑」。
          </div>
        </template>

        <!-- TAB: AUDIO -->
        <template v-else-if="activeTab === 'audio'">
          <div class="m-tab-actions">
            <button type="button" class="primary" @click="assetPickerState = { mode: 'audio', role: 'bgm' }">＋ 添加 BGM</button>
            <button type="button" @click="assetPickerState = { mode: 'audio', role: 'voice' }">＋ 添加配音/音效</button>
          </div>
          <div v-if="allAudioClips.length" class="m-item-list">
            <div v-for="entry in allAudioClips" :key="entry.clip.id" class="m-panel-card">
              <div class="m-clip-head">
                <div class="m-clip-title">
                  <b>♪ {{ entry.clip.title || `音频 #${entry.clip.resource_id}` }}</b>
                  <small>{{ entry.track.name }} · 起点 {{ (entry.clip.start_ms / 1000).toFixed(1) }}s</small>
                </div>
                <div class="m-clip-ops">
                  <button
                    type="button"
                    title="对齐到播放头"
                    @click="store.updateAudioClip(entry.track.id, entry.clip.id, { start_ms: Math.round(currentTimeMs) }, '音频对齐播放头')"
                  >
                    ⌖
                  </button>
                  <button
                    type="button"
                    :class="{ on: !!entry.clip.muted }"
                    @click="store.updateAudioClip(entry.track.id, entry.clip.id, { muted: !entry.clip.muted }, '切换音频静音')"
                  >
                    {{ entry.clip.muted ? '🔇' : '🔊' }}
                  </button>
                  <button type="button" class="danger" @click="store.removeAudioClip(entry.track.id, entry.clip.id)">×</button>
                </div>
              </div>
              <label class="m-slider-row">
                <span>起始位置 <b>{{ (entry.clip.start_ms / 1000).toFixed(1) }}s</b></span>
                <input
                  type="range"
                  min="0"
                  :max="Math.max(10000, store.durationMs.value)"
                  step="100"
                  :value="entry.clip.start_ms"
                  @input="store.updateAudioClip(entry.track.id, entry.clip.id, { start_ms: Number(($event.target as HTMLInputElement).value) }, '移动音频位置')"
                />
              </label>
              <label class="m-slider-row">
                <span>音量 <b>{{ Math.round((entry.clip.volume ?? 1) * 100) }}%</b></span>
                <input
                  type="range"
                  min="0"
                  max="2"
                  step="0.05"
                  :value="entry.clip.volume ?? 1"
                  @input="store.updateAudioClip(entry.track.id, entry.clip.id, { volume: Number(($event.target as HTMLInputElement).value), muted: false }, '调整音频音量')"
                />
              </label>
            </div>
          </div>
          <p v-else class="m-empty-hint">暂无音频片段，点击上方添加 BGM 或配音。</p>
        </template>

        <!-- TAB: SUBTITLES -->
        <template v-else-if="activeTab === 'subtitles'">
          <div class="m-tab-actions">
            <button type="button" class="primary" @click="onAddSubtitle">＋ 在当前时间加字幕</button>
            <button type="button" @click="subtitleImportOpen = true">💬 批量导入台词</button>
          </div>
          <div v-if="store.timeline.value.subtitle_clips.length" class="m-item-list">
            <div
              v-for="sub in store.timeline.value.subtitle_clips"
              :key="sub.id"
              class="m-panel-card"
              :class="{ selected: store.isSubtitleClipSelected(sub.id) }"
              @click="store.selectSubtitleClip(sub.id, 'replace'); compositor.seek(sub.start_ms)"
            >
              <div class="m-clip-head">
                <span class="m-sub-tc">{{ formatTimecode(sub.start_ms) }} → {{ formatTimecode(sub.end_ms) }}</span>
                <div class="m-clip-ops" @click.stop>
                  <button
                    type="button"
                    title="起点对齐播放头"
                    @click="store.updateSubtitleClip(sub.id, { start_ms: Math.round(currentTimeMs), end_ms: Math.max(Math.round(currentTimeMs) + 500, Math.round(currentTimeMs) + (sub.end_ms - sub.start_ms)) })"
                  >
                    ⌖
                  </button>
                  <button type="button" class="danger" @click="store.removeSubtitleClip(sub.id)">×</button>
                </div>
              </div>
              <textarea
                class="m-text-input"
                rows="2"
                :value="sub.text"
                placeholder="输入字幕内容…"
                @click.stop
                @input="store.updateSubtitleClip(sub.id, { text: ($event.target as HTMLTextAreaElement).value })"
              />
              <div class="m-dual-slider" @click.stop>
                <label class="m-slider-row">
                  <span>开始 <b>{{ (sub.start_ms / 1000).toFixed(1) }}s</b></span>
                  <input
                    type="range"
                    min="0"
                    :max="Math.max(500, sub.end_ms - 200)"
                    step="100"
                    :value="sub.start_ms"
                    @input="store.updateSubtitleClip(sub.id, { start_ms: Number(($event.target as HTMLInputElement).value) })"
                  />
                </label>
                <label class="m-slider-row">
                  <span>结束 <b>{{ (sub.end_ms / 1000).toFixed(1) }}s</b></span>
                  <input
                    type="range"
                    :min="sub.start_ms + 200"
                    :max="Math.max(sub.end_ms + 5000, store.durationMs.value || 10000)"
                    step="100"
                    :value="sub.end_ms"
                    @input="store.updateSubtitleClip(sub.id, { end_ms: Number(($event.target as HTMLInputElement).value) })"
                  />
                </label>
              </div>
            </div>
          </div>
          <p v-else class="m-empty-hint">暂无字幕条，可按当前播放头添加或批量导入台词。</p>
        </template>

        <!-- TAB: OVERLAYS (Stickers / Text / Local Mosaic) -->
        <template v-else-if="activeTab === 'overlays'">
          <div class="m-tab-actions">
            <button type="button" @click="assetPickerState = { mode: 'sticker' }">🖼 ＋ 贴图</button>
            <button type="button" @click="onAddTextOverlay">🔤 ＋ 文字</button>
            <button type="button" @click="onAddMosaicOverlay">▦ ＋ 马赛克</button>
          </div>
          <p v-if="store.overlayClips.value.length" class="m-tip">
            提示：选中叠加层后，可直接在上方视频预览画面中手指拖动位置、拖拽四角缩放。
          </p>

          <div v-if="store.overlayClips.value.length" class="m-ov-chips">
            <button
              v-for="ov in store.overlayClips.value"
              :key="ov.id"
              type="button"
              :class="{ on: selectedOverlay?.id === ov.id }"
              @click="store.selectOverlayClip(ov.id, 'replace'); compositor.seek(ov.start_ms)"
            >
              {{ ov.kind === 'sticker' ? '🖼' : ov.kind === 'text' ? '🔤' : '▦' }}
              {{ ov.title || ov.text || OVERLAY_KIND_LABELS[ov.kind] }}
            </button>
          </div>

          <div v-if="selectedOverlay" class="m-panel-card">
            <div class="m-clip-head">
              <div class="m-clip-title">
                <b>{{ OVERLAY_KIND_LABELS[selectedOverlay.kind] }}</b>
                <small>{{ formatTimecode(selectedOverlay.start_ms) }} → {{ formatTimecode(selectedOverlay.end_ms) }}</small>
              </div>
              <div class="m-clip-ops">
                <button
                  type="button"
                  title="起点对齐播放头"
                  @click="store.updateOverlayClip(selectedOverlay.id, { start_ms: Math.round(currentTimeMs), end_ms: Math.max(Math.round(currentTimeMs) + 500, Math.round(currentTimeMs) + (selectedOverlay.end_ms - selectedOverlay.start_ms)) })"
                >
                  ⌖
                </button>
                <button type="button" title="复制" @click="store.duplicateOverlayClip(selectedOverlay.id)">⧉</button>
                <button type="button" class="danger" @click="store.removeOverlayClip(selectedOverlay.id)">×</button>
              </div>
            </div>

            <template v-if="selectedOverlay.kind === 'text'">
              <textarea
                class="m-text-input"
                rows="2"
                :value="selectedOverlay.text || ''"
                placeholder="输入花字/标题文字…"
                @input="store.updateOverlayClip(selectedOverlay.id, { text: ($event.target as HTMLTextAreaElement).value })"
              />
              <div class="m-field-row">
                <span>文字颜色</span>
                <div class="m-swatches">
                  <button
                    v-for="c in textColorSwatches"
                    :key="c"
                    type="button"
                    class="swatch"
                    :class="{ on: (selectedOverlay.color || '#FFFFFF').toUpperCase() === c }"
                    :style="{ background: c }"
                    @click="store.updateOverlayClip(selectedOverlay.id, { color: c })"
                  />
                </div>
              </div>
              <label class="m-slider-row">
                <span>字号 <b>{{ selectedOverlay.font_size || 42 }}px</b></span>
                <input
                  type="range"
                  min="18"
                  max="120"
                  step="2"
                  :value="selectedOverlay.font_size || 42"
                  @input="store.updateOverlayClip(selectedOverlay.id, { font_size: Number(($event.target as HTMLInputElement).value) })"
                />
              </label>
            </template>

            <template v-else-if="selectedOverlay.kind === 'mosaic'">
              <div class="m-pill-row">
                <button
                  v-for="(label, key) in MOSAIC_MODE_LABELS"
                  :key="key"
                  type="button"
                  :class="{ on: (selectedOverlay.mosaic_mode || 'pixelate') === key }"
                  @click="store.updateOverlayClip(selectedOverlay.id, { mosaic_mode: key as any })"
                >
                  {{ label }}
                </button>
              </div>
              <label class="m-slider-row">
                <span>遮罩强度 <b>{{ selectedOverlay.intensity ?? 18 }}</b></span>
                <input
                  type="range"
                  min="6"
                  max="48"
                  step="2"
                  :value="selectedOverlay.intensity ?? 18"
                  @input="store.updateOverlayClip(selectedOverlay.id, { intensity: Number(($event.target as HTMLInputElement).value) })"
                />
              </label>
            </template>

            <template v-else-if="selectedOverlay.kind === 'sticker'">
              <button
                type="button"
                class="m-soft-btn"
                @click="assetPickerState = { mode: 'replaceSticker', clipId: selectedOverlay.id }"
              >
                🖼 更换贴图素材
              </button>
            </template>

            <div class="m-dual-slider">
              <label class="m-slider-row">
                <span>出现 <b>{{ (selectedOverlay.start_ms / 1000).toFixed(1) }}s</b></span>
                <input
                  type="range"
                  min="0"
                  :max="Math.max(500, selectedOverlay.end_ms - 200)"
                  step="100"
                  :value="selectedOverlay.start_ms"
                  @input="store.updateOverlayClip(selectedOverlay.id, { start_ms: Number(($event.target as HTMLInputElement).value) })"
                />
              </label>
              <label class="m-slider-row">
                <span>消失 <b>{{ (selectedOverlay.end_ms / 1000).toFixed(1) }}s</b></span>
                <input
                  type="range"
                  :min="selectedOverlay.start_ms + 200"
                  :max="Math.max(selectedOverlay.end_ms + 5000, store.durationMs.value || 10000)"
                  step="100"
                  :value="selectedOverlay.end_ms"
                  @input="store.updateOverlayClip(selectedOverlay.id, { end_ms: Number(($event.target as HTMLInputElement).value) })"
                />
              </label>
            </div>

            <label v-if="selectedOverlay.kind !== 'mosaic'" class="m-slider-row">
              <span>不透明度 <b>{{ Math.round((selectedOverlay.opacity ?? 1) * 100) }}%</b></span>
              <input
                type="range"
                min="0.1"
                max="1"
                step="0.05"
                :value="selectedOverlay.opacity ?? 1"
                @input="store.updateOverlayClip(selectedOverlay.id, { opacity: Number(($event.target as HTMLInputElement).value) })"
              />
            </label>
          </div>
          <p v-else class="m-empty-hint">暂无贴图、文字或马赛克叠加层。</p>
        </template>

        <!-- TAB: SETTINGS -->
        <template v-else>
          <div class="m-panel-card">
            <div class="m-field-row">
              <span>成片画幅比例</span>
              <div class="m-pill-row">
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
            <div class="m-field-row">
              <span>画面适配方式</span>
              <div class="m-pill-row">
                <button
                  type="button"
                  :class="{ on: store.timeline.value.canvas.fit_mode !== 'contain' }"
                  @click="store.setCanvasFitMode('cover')"
                >
                  ⬓ 铺满裁剪
                </button>
                <button
                  type="button"
                  :class="{ on: store.timeline.value.canvas.fit_mode === 'contain' }"
                  @click="store.setCanvasFitMode('contain')"
                >
                  ⬒ 完整留白
                </button>
              </div>
            </div>
            <div class="m-field-row">
              <span>导出分辨率</span>
              <div class="m-pill-row">
                <button
                  v-for="res in (['720p', '1080p'] as TimelineResolutionPreset[])"
                  :key="res"
                  type="button"
                  :class="{ on: store.resolutionPreset.value === res }"
                  @click="store.setResolutionPreset(res)"
                >
                  {{ res }}
                </button>
              </div>
            </div>
            <div class="m-field-row">
              <span>输出帧率</span>
              <div class="m-pill-row">
                <button
                  v-for="fps in ([24, 30] as const)"
                  :key="fps"
                  type="button"
                  :class="{ on: store.fps.value === fps }"
                  @click="store.setFps(fps)"
                >
                  {{ fps }} FPS
                </button>
              </div>
            </div>
            <button
              type="button"
              class="m-full-export"
              :disabled="!store.timeline.value.video_clips.length"
              @click="emit('openExport')"
            >
              {{ store.activeRender.value ? `正在导出 ${store.activeRender.value.progress}%…` : '导出成片 MP4' }}
            </button>
          </div>
        </template>
      </main>

      <!-- 5. Pinned Bottom Workspace Tabs -->
      <nav class="m-bottom-tabs" aria-label="剪辑台功能切换">
        <button type="button" :class="{ on: activeTab === 'clips' }" @click="activeTab = 'clips'">
          <span>🎬</span>
          <b>画面</b>
        </button>
        <button type="button" :class="{ on: activeTab === 'audio' }" @click="activeTab = 'audio'">
          <span>♪</span>
          <b>音频<em v-if="totalAudioClips">{{ totalAudioClips }}</em></b>
        </button>
        <button type="button" :class="{ on: activeTab === 'subtitles' }" @click="activeTab = 'subtitles'">
          <span>💬</span>
          <b>字幕<em v-if="totalSubtitles">{{ totalSubtitles }}</em></b>
        </button>
        <button type="button" :class="{ on: activeTab === 'overlays' }" @click="activeTab = 'overlays'">
          <span>✨</span>
          <b>叠加<em v-if="totalOverlays">{{ totalOverlays }}</em></b>
        </button>
        <button type="button" :class="{ on: activeTab === 'settings' }" @click="activeTab = 'settings'">
          <span>⚙</span>
          <b>画幅</b>
        </button>
      </nav>

      <AssetPicker
        :open="!!assetPickerState"
        :media-type="assetPickerMediaType"
        :multiple="assetPickerState?.mode !== 'replaceSticker'"
        @select="onPickAssets"
        @close="assetPickerState = null"
      />
      <SubtitleImportModal
        :open="subtitleImportOpen"
        :store="store"
        :has-episode="hasEpisode"
        :current-time-ms="currentTimeMs"
        @close="subtitleImportOpen = false"
      />
    </div>
  </Teleport>
</template>

<style scoped>
.m-editor-studio {
  position: fixed;
  inset: 0;
  z-index: 950;
  height: 100dvh;
  display: grid;
  grid-template-rows: auto auto auto minmax(0, 1fr) auto;
  background: var(--ws-bg);
  color: var(--ws-text);
  overflow: hidden;
}

/* 1. Top Bar */
.m-top-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  padding: calc(6px + var(--safe-top, 0px)) 8px 6px;
  background: var(--ws-sidebar);
  border-bottom: 1px solid var(--ws-border);
}
.m-back-btn,
.m-ico-btn,
.m-ver-btn {
  height: 32px;
  padding: 0 9px;
  border-radius: 8px;
  border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft);
  color: var(--ws-text);
  font-size: 12px;
  cursor: pointer;
}
.m-back-btn { flex-shrink: 0; }
.m-ver-wrap { position: relative; min-width: 0; flex: 1; }
.m-ver-btn {
  width: 100%;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 4px;
}
.m-ver-btn span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-weight: 600; }
.m-ver-menu {
  position: absolute;
  top: calc(100% + 6px);
  left: 0;
  z-index: 50;
  width: min(250px, 78vw);
  display: grid;
  gap: 2px;
  padding: 6px;
  background: var(--ws-surface-strong);
  border: 1px solid var(--ws-border-strong);
  border-radius: 10px;
  box-shadow: 0 14px 36px rgba(0, 0, 0, .55);
}
.m-ver-menu button {
  padding: 8px 10px;
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 6px;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--ws-text);
  font-size: 12px;
  text-align: left;
  cursor: pointer;
}
.m-ver-menu button.on { background: var(--ws-selected); color: var(--ws-primary); font-weight: 600; }
.m-ver-menu button small { color: var(--ws-text-subtle); font-size: 10px; }
.m-ver-menu hr { border: 0; border-top: 1px solid var(--ws-border); margin: 4px 0; }

.m-top-right { display: flex; align-items: center; gap: 5px; flex-shrink: 0; }
.m-save-pill { width: 7px; height: 7px; border-radius: 50%; background: var(--ws-success); }
.m-save-pill.saving { background: var(--ws-warning); }
.m-save-pill.err { background: var(--ws-danger); }
.m-ico-btn { width: 30px; padding: 0; display: grid; place-items: center; }
.m-ico-btn:disabled { opacity: .38; }
.m-export-btn {
  height: 32px;
  padding: 0 11px;
  border: 0;
  border-radius: 8px;
  background: var(--ws-primary);
  color: var(--ws-on-primary);
  font-size: 12px;
  font-weight: 700;
  cursor: pointer;
}
.m-export-btn:disabled { opacity: .45; }

/* 2. Pinned Stage & Transport */
.m-stage-wrap {
  display: grid;
  gap: 6px;
  padding: 6px 8px;
  background: #0b0d10;
  border-bottom: 1px solid var(--ws-border);
}
.m-stage-wrap.is-player-fs {
  position: fixed;
  inset: 0;
  z-index: 1200;
  padding: 0;
  background: #000;
  grid-template-rows: minmax(0, 1fr);
}
.m-stage-box {
  position: relative;
  height: clamp(168px, 26dvh, 236px);
  border-radius: 10px;
  overflow: hidden;
  background: #000;
  display: grid;
  place-items: center;
  border: 1px solid var(--ws-border);
}
.m-stage-wrap.compact .m-stage-box { height: clamp(118px, 18dvh, 154px); }
.m-stage-wrap.is-player-fs .m-stage-box { height: 100dvh; border-radius: 0; border: 0; }
.m-stage-frame {
  position: relative;
  max-width: 100%;
  max-height: 100%;
  height: 100%;
  display: grid;
  place-items: center;
}
.m-canvas { width: 100%; height: 100%; display: block; object-fit: contain; }
.m-frame-probe { position: absolute; inset: 0; pointer-events: none; }
.m-ov-layer { position: absolute; inset: 0; z-index: 6; pointer-events: none; }
.m-ov-box {
  position: absolute;
  pointer-events: auto;
  touch-action: none;
  border: 1.5px dashed rgba(255, 255, 255, .6);
  border-radius: 4px;
}
.m-ov-box.selected { border: 2px solid var(--ws-primary); background: rgba(167, 216, 209, .08); }
.m-ov-tag {
  position: absolute;
  top: -18px;
  left: 0;
  padding: 1px 5px;
  border-radius: 4px;
  font-size: 9.5px;
  font-weight: 700;
  background: var(--ws-primary);
  color: var(--ws-on-primary);
  white-space: nowrap;
}
.m-ov-del {
  position: absolute;
  top: -12px;
  right: -10px;
  width: 22px;
  height: 22px;
  border: 0;
  border-radius: 50%;
  background: var(--ws-danger);
  color: #fff;
  font-size: 13px;
  display: grid;
  place-items: center;
}
.m-ov-h {
  position: absolute;
  width: 16px;
  height: 16px;
  border-radius: 50%;
  background: var(--ws-primary);
  border: 2px solid #000;
  touch-action: none;
}
.m-ov-h.nw { top: -8px; left: -8px; }
.m-ov-h.ne { top: -8px; right: -8px; }
.m-ov-h.sw { bottom: -8px; left: -8px; }
.m-ov-h.se { bottom: -8px; right: -8px; }

.m-empty-stage { position: absolute; padding: 0 16px; text-align: center; font-size: 12px; color: var(--ws-text-subtle); }
.m-buf {
  position: absolute;
  top: 8px;
  left: 8px;
  padding: 2px 8px;
  font-size: 10.5px;
  border-radius: 999px;
  background: rgba(0, 0, 0, .72);
  color: var(--ws-primary);
}
.m-stage-floats {
  position: absolute;
  top: 7px;
  right: 7px;
  z-index: 10;
  display: flex;
  gap: 4px;
}
.m-stage-floats button {
  width: 28px;
  height: 28px;
  border-radius: 7px;
  border: 1px solid rgba(255, 255, 255, .18);
  background: rgba(12, 16, 22, .75);
  color: #fff;
  font-size: 13px;
  display: grid;
  place-items: center;
  backdrop-filter: blur(6px);
}
.m-stage-floats button:disabled { opacity: .4; }

.m-fs-top, .m-fs-bottom {
  position: absolute;
  left: 0;
  right: 0;
  z-index: 20;
  padding: 12px 14px;
  transition: opacity .2s ease;
}
.m-stage-wrap.hud-hidden .m-fs-top,
.m-stage-wrap.hud-hidden .m-fs-bottom { opacity: 0; pointer-events: none; }
.m-fs-top {
  top: 0;
  padding-top: calc(12px + var(--safe-top, 0px));
  display: flex;
  align-items: center;
  justify-content: space-between;
  background: linear-gradient(to bottom, rgba(0, 0, 0, .75), transparent);
  font-size: 12px;
}
.m-fs-top button {
  padding: 6px 10px;
  border-radius: 8px;
  border: 1px solid rgba(255, 255, 255, .22);
  background: rgba(0, 0, 0, .55);
  color: #fff;
  font-size: 12px;
}
.m-fs-bottom {
  bottom: 0;
  padding-bottom: calc(14px + var(--safe-bottom, 0px));
  display: grid;
  gap: 8px;
  background: linear-gradient(to top, rgba(0, 0, 0, .82), transparent);
}
.m-fs-row { display: flex; align-items: center; gap: 8px; }
.m-fs-row button {
  height: 34px;
  padding: 0 11px;
  border-radius: 8px;
  border: 1px solid rgba(255, 255, 255, .2);
  background: rgba(255, 255, 255, .1);
  color: #fff;
  font-size: 12px;
}
.m-fs-row button.play { background: var(--ws-primary); color: var(--ws-on-primary); border-color: transparent; font-weight: 700; }

.m-transport { display: flex; align-items: center; gap: 5px; }
.m-play-btn {
  width: 34px;
  height: 30px;
  flex-shrink: 0;
  border-radius: 8px;
  border: 0;
  background: var(--ws-primary);
  color: var(--ws-on-primary);
  font-weight: 700;
}
.m-step-btn, .m-split-btn {
  height: 30px;
  padding: 0 7px;
  flex-shrink: 0;
  border-radius: 7px;
  border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft);
  color: var(--ws-text);
  font-size: 11px;
}
.m-split-btn { color: var(--ws-primary); border-color: color-mix(in srgb, var(--ws-primary) 40%, var(--ws-border)); }
.m-transport button:disabled { opacity: .4; }
.m-scrub { flex: 1; min-width: 60px; accent-color: var(--ws-primary); }
.m-tc { font-size: 10.5px; color: var(--ws-text-muted); font-variant-numeric: tabular-nums; white-space: nowrap; }

/* 3. Horizontal Filmstrip */
.m-strip-section {
  display: grid;
  gap: 6px;
  padding: 7px 8px;
  background: var(--ws-sidebar);
  border-bottom: 1px solid var(--ws-border);
}
.m-strip-head { display: flex; align-items: center; justify-content: space-between; gap: 6px; }
.m-strip-title { font-size: 11px; color: var(--ws-text-muted); white-space: nowrap; font-variant-numeric: tabular-nums; }
.m-strip-tools { display: flex; gap: 4px; overflow-x: auto; scrollbar-width: none; }
.m-strip-tools::-webkit-scrollbar { display: none; }
.m-strip-tools button {
  height: 26px;
  padding: 0 8px;
  border-radius: 7px;
  border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft);
  color: var(--ws-text);
  font-size: 11px;
  white-space: nowrap;
  flex-shrink: 0;
}
.m-strip-tools button.accent, .m-strip-tools button.on {
  background: var(--ws-selected);
  color: var(--ws-primary);
  border-color: color-mix(in srgb, var(--ws-primary) 48%, var(--ws-border));
  font-weight: 600;
}
.m-upgrade-banner {
  padding: 6px 9px;
  font-size: 11.5px;
  font-weight: 600;
  border-radius: 8px;
  border: 1px solid color-mix(in srgb, #22c55e 45%, var(--ws-border));
  background: color-mix(in srgb, #22c55e 14%, var(--ws-surface));
  color: #4ade80;
  text-align: left;
}
.m-filmstrip {
  display: flex;
  gap: 6px;
  overflow-x: auto;
  padding-bottom: 2px;
  scrollbar-width: none;
  -webkit-overflow-scrolling: touch;
}
.m-filmstrip::-webkit-scrollbar { display: none; }
.m-strip-item {
  flex: 0 0 86px;
  padding: 3px;
  display: grid;
  gap: 3px;
  border-radius: 8px;
  border: 1.5px solid var(--ws-border);
  background: var(--ws-surface);
  color: var(--ws-text);
  text-align: left;
}
.m-strip-item.playing { border-color: color-mix(in srgb, var(--ws-primary) 50%, var(--ws-border)); }
.m-strip-item.selected { border-color: var(--ws-primary); background: var(--ws-selected); }
.m-strip-thumb { position: relative; height: 46px; border-radius: 5px; overflow: hidden; background: #0d0f11; }
.m-strip-idx, .m-strip-dur, .m-strip-speed {
  position: absolute;
  padding: 1px 4px;
  font-size: 9.5px;
  font-weight: 700;
  border-radius: 4px;
  background: rgba(0, 0, 0, .74);
  color: #fff;
}
.m-strip-idx { left: 2px; bottom: 2px; color: var(--ws-primary); }
.m-strip-dur { right: 2px; bottom: 2px; font-variant-numeric: tabular-nums; }
.m-strip-speed { left: 2px; top: 2px; color: #fbbf24; }
.m-strip-check {
  position: absolute;
  top: 2px;
  right: 2px;
  width: 17px;
  height: 17px;
  border-radius: 5px;
  border: 1px solid rgba(255, 255, 255, .45);
  background: rgba(0, 0, 0, .65);
  color: var(--ws-on-primary);
  font-size: 11px;
  font-weight: 800;
  display: grid;
  place-items: center;
}
.m-strip-check.on { background: var(--ws-primary); border-color: transparent; }
.m-strip-name { font-size: 10px; color: var(--ws-text-muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

.m-batch-strip {
  display: flex;
  align-items: center;
  gap: 5px;
  padding: 5px 8px;
  border-radius: 8px;
  background: color-mix(in srgb, var(--ws-primary) 12%, var(--ws-surface));
  border: 1px solid color-mix(in srgb, var(--ws-primary) 35%, var(--ws-border));
  font-size: 11px;
}
.m-batch-strip b { color: var(--ws-primary); }
.m-batch-strip button {
  height: 25px;
  padding: 0 7px;
  border-radius: 6px;
  border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft);
  color: var(--ws-text);
  font-size: 11px;
}
.m-batch-strip button.danger { color: var(--ws-danger); margin-left: auto; }

/* 4. Scrollable Workspace */
.m-workspace {
  overflow-y: auto;
  padding: 10px;
  display: grid;
  align-content: start;
  gap: 10px;
  -webkit-overflow-scrolling: touch;
}
.m-panel-card {
  display: grid;
  gap: 10px;
  padding: 11px;
  border-radius: 12px;
  border: 1px solid var(--ws-border);
  background: var(--ws-surface);
}
.m-panel-card.selected { border-color: var(--ws-primary); }
.m-panel-card h4 { margin: 0; font-size: 13px; }
.m-clip-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.m-clip-title { min-width: 0; display: grid; gap: 2px; }
.m-clip-title b { font-size: 12.5px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.m-clip-title small, .m-sub-tc { font-size: 11px; color: var(--ws-text-subtle); font-variant-numeric: tabular-nums; }
.m-clip-ops { display: flex; gap: 4px; flex-shrink: 0; }
.m-clip-ops button {
  width: 28px;
  height: 28px;
  border-radius: 7px;
  border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft);
  color: var(--ws-text);
  font-size: 12px;
}
.m-clip-ops button.on { background: var(--ws-selected); color: var(--ws-primary); border-color: var(--ws-primary); }
.m-clip-ops button.danger { color: var(--ws-danger); }
.m-clip-ops button:disabled { opacity: .35; }

.m-card-replace {
  padding: 7px 10px;
  border-radius: 8px;
  border: 0;
  font-size: 11.5px;
  font-weight: 700;
  background: #16a34a;
  color: #fff;
  text-align: left;
}
.m-subtabs {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 4px;
  padding: 3px;
  border-radius: 9px;
  background: var(--ws-bg-elevated);
  border: 1px solid var(--ws-border);
}
.m-subtabs button {
  height: 29px;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--ws-text-muted);
  font-size: 12px;
}
.m-subtabs button.on { background: var(--ws-selected); color: var(--ws-primary); font-weight: 700; }

.m-trim-quick, .m-tab-actions, .m-toggles, .m-pill-row, .m-ov-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.m-trim-quick button,
.m-tab-actions button,
.m-toggles button,
.m-pill-row button,
.m-ov-chips button,
.m-soft-btn {
  height: 31px;
  padding: 0 10px;
  border-radius: 8px;
  border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft);
  color: var(--ws-text);
  font-size: 12px;
}
.m-tab-actions button { flex: 1 1 auto; }
.m-tab-actions button.primary { background: var(--ws-primary); color: var(--ws-on-primary); border-color: transparent; font-weight: 700; }
.m-toggles button.on, .m-pill-row button.on, .m-ov-chips button.on {
  background: var(--ws-selected);
  color: var(--ws-primary);
  border-color: color-mix(in srgb, var(--ws-primary) 50%, var(--ws-border));
  font-weight: 600;
}
.m-field-row { display: grid; gap: 6px; font-size: 11.5px; color: var(--ws-text-muted); }
.m-slider-row { display: grid; gap: 4px; font-size: 11.5px; color: var(--ws-text-muted); }
.m-slider-row span { display: flex; justify-content: space-between; }
.m-slider-row b { color: var(--ws-text); font-variant-numeric: tabular-nums; }
.m-slider-row input[type="range"] { width: 100%; accent-color: var(--ws-primary); }
.m-dual-slider { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
.m-item-list { display: grid; gap: 8px; }
.m-text-input {
  width: 100%;
  padding: 8px 10px;
  border-radius: 8px;
  border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft);
  color: var(--ws-text);
  font-size: 13px;
  line-height: 1.45;
  resize: vertical;
}
.m-swatches { display: flex; gap: 8px; }
.swatch { width: 28px; height: 28px; border-radius: 50%; border: 2px solid var(--ws-border); }
.swatch.on { border-color: var(--ws-primary); transform: scale(1.1); }
.m-tip { margin: 0; font-size: 11.5px; color: var(--ws-text-muted); }
.m-empty-hint { margin: 0; padding: 24px 12px; text-align: center; font-size: 12.5px; color: var(--ws-text-subtle); }
.m-full-export {
  height: 42px;
  border: 0;
  border-radius: 10px;
  background: var(--ws-primary);
  color: var(--ws-on-primary);
  font-size: 13.5px;
  font-weight: 700;
}
.m-full-export:disabled { opacity: .45; }

/* 5. Bottom Tabs */
.m-bottom-tabs {
  display: grid;
  grid-template-columns: repeat(5, 1fr);
  gap: 2px;
  padding: 5px 6px calc(6px + var(--safe-bottom, 0px));
  background: var(--ws-sidebar);
  border-top: 1px solid var(--ws-border);
}
.m-bottom-tabs button {
  min-height: 44px;
  border: 0;
  border-radius: 10px;
  background: transparent;
  color: var(--ws-text-muted);
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 1px;
  font-size: 10.5px;
}
.m-bottom-tabs button span { font-size: 15px; line-height: 1.1; }
.m-bottom-tabs button b { font-weight: 500; display: inline-flex; align-items: center; gap: 2px; }
.m-bottom-tabs button em {
  font-style: normal;
  font-size: 9.5px;
  padding: 0 4px;
  border-radius: 999px;
  background: color-mix(in srgb, var(--ws-primary) 20%, transparent);
  color: var(--ws-primary);
}
.m-bottom-tabs button.on { background: var(--ws-selected); color: var(--ws-primary); }
.m-bottom-tabs button.on b { font-weight: 700; }
</style>
