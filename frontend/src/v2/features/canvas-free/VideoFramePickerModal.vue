<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { resourceApi } from '@/api/modules'
import { fetchAuthenticatedBlob } from './canvasResourceCache'

export type VideoFrameMode = 'tail' | 'first' | 'time'
export type VideoFrameOverride = {
  mode: VideoFrameMode
  time_ms?: number
}

const props = defineProps<{
  open: boolean
  resourceId: number | null
  slotLabel: string
  initialMode: VideoFrameMode
  initialTimeMs: number
}>()

const emit = defineEmits<{
  close: []
  confirm: [cfg: VideoFrameOverride]
}>()

const mode = ref<VideoFrameMode>('tail')
const timeMs = ref(0)
const durationMs = ref(0)
const playing = ref(false)
const loadingVideo = ref(false)
const videoError = ref('')
const videoUrl = ref('')
const videoDims = ref<{ w: number; h: number } | null>(null)
const videoEl = ref<HTMLVideoElement | null>(null)
let activeController: AbortController | null = null
let ownedUrl = ''

const isPortrait = computed(() => {
  const dims = videoDims.value
  return Boolean(dims && dims.h > dims.w)
})

function cleanupVideo() {
  activeController?.abort()
  activeController = null
  if (ownedUrl) {
    URL.revokeObjectURL(ownedUrl)
    ownedUrl = ''
  }
  videoUrl.value = ''
  videoDims.value = null
  playing.value = false
  durationMs.value = 0
}

function seekVideoTo(sec: number) {
  const el = videoEl.value
  if (!el || !Number.isFinite(sec)) return
  const clamped = Math.max(0, Math.min(el.duration || sec, sec))
  if (Math.abs(el.currentTime - clamped) > 0.01) {
    el.currentTime = clamped
  }
}

watch(
  () => [props.open, props.resourceId],
  async ([isOpen, rid]) => {
    cleanupVideo()
    videoError.value = ''
    if (!isOpen || !rid) return
    mode.value = props.initialMode || 'tail'
    timeMs.value = Math.max(0, Math.round(props.initialTimeMs || 0))
    loadingVideo.value = true
    const ctrl = new AbortController()
    activeController = ctrl
    try {
      const blob = await fetchAuthenticatedBlob(resourceApi.fileUrl(Number(rid)), ctrl.signal)
      if (ctrl.signal.aborted) return
      ownedUrl = URL.createObjectURL(blob)
      videoUrl.value = ownedUrl
    } catch (e: any) {
      if (!ctrl.signal.aborted) {
        videoError.value = e?.message || '视频预览加载失败'
      }
    } finally {
      if (!ctrl.signal.aborted) loadingVideo.value = false
    }
  },
  { immediate: true },
)

onBeforeUnmount(cleanupVideo)

function onLoadedMetadata() {
  const el = videoEl.value
  if (!el) return
  if (el.videoWidth > 0 && el.videoHeight > 0) {
    videoDims.value = { w: el.videoWidth, h: el.videoHeight }
  }
  durationMs.value = Math.max(0, Math.round((el.duration || 0) * 1000))
  if (mode.value === 'first') {
    timeMs.value = 0
    seekVideoTo(0)
  } else if (mode.value === 'tail') {
    const tailSec = Math.max(0, (el.duration || 0) - 0.08)
    timeMs.value = Math.round(tailSec * 1000)
    seekVideoTo(tailSec)
  } else {
    timeMs.value = Math.min(durationMs.value, Math.max(0, timeMs.value))
    seekVideoTo(timeMs.value / 1000)
  }
}

function switchMode(next: VideoFrameMode) {
  mode.value = next
  const el = videoEl.value
  if (el && !el.paused) {
    el.pause()
    playing.value = false
  }
  if (next === 'first') {
    timeMs.value = 0
    seekVideoTo(0)
  } else if (next === 'tail') {
    const tailSec = el && el.duration ? Math.max(0, el.duration - 0.08) : (durationMs.value / 1000)
    timeMs.value = Math.round(tailSec * 1000)
    seekVideoTo(tailSec)
  } else {
    seekVideoTo(timeMs.value / 1000)
  }
}

function onScrub(ev: Event) {
  const val = Number((ev.target as HTMLInputElement).value || 0)
  mode.value = 'time'
  timeMs.value = Math.max(0, Math.round(val))
  seekVideoTo(timeMs.value / 1000)
}

function nudge(deltaMs: number) {
  mode.value = 'time'
  const cap = durationMs.value || 600000
  timeMs.value = Math.max(0, Math.min(cap, timeMs.value + deltaMs))
  seekVideoTo(timeMs.value / 1000)
}

function togglePlay() {
  const el = videoEl.value
  if (!el) return
  if (el.paused) {
    mode.value = 'time'
    void el.play()
    playing.value = true
  } else {
    el.pause()
    playing.value = false
    timeMs.value = Math.round(el.currentTime * 1000)
  }
}

function onTimeUpdate() {
  const el = videoEl.value
  if (el && !el.paused) {
    timeMs.value = Math.round(el.currentTime * 1000)
  }
}

const formattedTime = computed(() => `${(timeMs.value / 1000).toFixed(2)}s`)
const formattedDuration = computed(() => `${(durationMs.value / 1000).toFixed(2)}s`)

function confirmPick() {
  if (mode.value === 'time') {
    emit('confirm', { mode: 'time', time_ms: Math.max(0, Math.round(timeMs.value)) })
  } else {
    emit('confirm', { mode: mode.value })
  }
  emit('close')
}
</script>

<template>
  <Teleport to="body">
    <div v-if="open" class="vfp-backdrop v2-theme" @mousedown.stop @click.self="emit('close')">
      <section class="vfp-modal" role="dialog" aria-modal="true" @mousedown.stop @click.stop>
        <header class="vfp-head">
          <div>
            <h3>选择输入帧 · {{ slotLabel }}</h3>
            <small>视频 #{{ resourceId ?? '—' }} · 运行生成节点时自动提取所选帧作为图片输入</small>
          </div>
          <button type="button" class="close-btn" @click="emit('close')">✕</button>
        </header>

        <div class="vfp-modes">
          <button type="button" :class="{ on: mode === 'tail' }" @click="switchMode('tail')">⇥ 尾帧（默认）</button>
          <button type="button" :class="{ on: mode === 'first' }" @click="switchMode('first')">⇤ 首帧</button>
          <button type="button" :class="{ on: mode === 'time' }" @click="switchMode('time')">🎯 指定某一帧</button>
        </div>

        <div class="vfp-stage" :class="{ portrait: isPortrait }">
          <p v-if="loadingVideo" class="hint">加载视频预览中…</p>
          <p v-else-if="videoError" class="err">{{ videoError }}</p>
          <video
            v-else-if="videoUrl"
            ref="videoEl"
            :src="videoUrl"
            playsinline
            preload="metadata"
            @loadedmetadata="onLoadedMetadata"
            @timeupdate="onTimeUpdate"
            @ended="playing = false"
          />
        </div>

        <div class="vfp-scrub">
          <div class="scrub-top">
            <button type="button" class="play-btn" :disabled="!videoUrl" @click="togglePlay">
              {{ playing ? '❚❚ 暂停' : '▶ 播放试看' }}
            </button>
            <div class="nudge-group">
              <button type="button" :disabled="!videoUrl" @click="nudge(-500)">-0.5s</button>
              <button type="button" :disabled="!videoUrl" @click="nudge(-40)">-1帧</button>
              <button type="button" :disabled="!videoUrl" @click="nudge(40)">+1帧</button>
              <button type="button" :disabled="!videoUrl" @click="nudge(500)">+0.5s</button>
            </div>
            <span class="time-readout">{{ formattedTime }} / {{ formattedDuration }}</span>
          </div>
          <input
            type="range"
            min="0"
            :max="durationMs || 1000"
            step="40"
            :value="timeMs"
            :disabled="!durationMs"
            @input="onScrub"
          />
        </div>

        <footer class="vfp-foot">
          <span class="cur-desc">
            当前策略：<b v-if="mode === 'tail'">自动截取视频尾帧（最后一帧）</b>
            <b v-else-if="mode === 'first'">自动截取视频首帧（第一帧）</b>
            <b v-else>指定时间戳帧 · {{ formattedTime }}</b>
          </span>
          <div class="acts">
            <button type="button" class="btn-ghost" @click="emit('close')">取消</button>
            <button type="button" class="btn-primary" @click="confirmPick">确认使用</button>
          </div>
        </footer>
      </section>
    </div>
  </Teleport>
</template>

<style scoped>
.vfp-backdrop {
  position: fixed;
  inset: 0;
  z-index: 1260;
  display: grid;
  place-items: center;
  background: rgba(8, 12, 18, 0.72);
  backdrop-filter: blur(8px);
  padding: 14px;
}
.vfp-modal {
  width: min(620px, 95vw);
  max-height: 92vh;
  display: grid;
  grid-template-rows: auto auto minmax(0, 1fr) auto auto;
  gap: 12px;
  padding: 14px 16px;
  background: var(--ws-surface);
  border: 1px solid var(--ws-border-strong);
  border-radius: 14px;
  color: var(--ws-text);
  box-shadow: 0 24px 66px rgba(0, 0, 0, 0.55);
  overflow: hidden;
}
.vfp-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}
.vfp-head h3 { margin: 0; font-size: 15px; }
.vfp-head small { font-size: 11px; color: var(--ws-text-muted); }
.close-btn {
  width: 28px; height: 28px; border-radius: 7px; border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft); color: var(--ws-text); cursor: pointer;
}
.vfp-modes {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 6px;
}
.vfp-modes button {
  padding: 7px 6px;
  border-radius: 8px;
  border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft);
  color: var(--ws-text-muted);
  font-size: 12px;
  cursor: pointer;
}
.vfp-modes button.on {
  color: var(--ws-text);
  border-color: var(--v2-primary, var(--ws-primary));
  background: color-mix(in srgb, var(--v2-primary, var(--ws-primary)) 18%, transparent);
  font-weight: 600;
}
.vfp-stage {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 100%;
  height: clamp(210px, 42vh, 360px);
  min-height: 0;
  border-radius: 10px;
  border: 1px solid var(--ws-border);
  background: #080b10;
  overflow: hidden;
}
.vfp-stage.portrait {
  height: clamp(260px, 56vh, 520px);
}
.vfp-stage video {
  display: block;
  width: 100%;
  height: 100%;
  max-width: 100%;
  max-height: 100%;
  object-fit: contain;
}
.hint { color: var(--ws-text-muted); font-size: 12px; }
.err { color: var(--ws-danger); font-size: 12px; }
.vfp-scrub { display: grid; gap: 6px; }
.scrub-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
}
.play-btn, .nudge-group button {
  padding: 4px 8px;
  border-radius: 6px;
  border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft);
  color: var(--ws-text);
  font-size: 11px;
  cursor: pointer;
}
.nudge-group { display: flex; gap: 4px; }
.time-readout { font-size: 11px; color: var(--ws-text-muted); font-variant-numeric: tabular-nums; }
.vfp-scrub input[type="range"] { width: 100%; accent-color: var(--v2-primary, var(--ws-primary)); }
.vfp-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  padding-top: 6px;
  border-top: 1px solid var(--ws-border);
}
.cur-desc { font-size: 12px; color: var(--ws-text-muted); }
.cur-desc b { color: var(--ws-text); }
.acts { display: flex; gap: 8px; }
.btn-ghost {
  padding: 7px 12px; border-radius: 8px; border: 1px solid var(--ws-border);
  background: transparent; color: var(--ws-text); font-size: 12px; cursor: pointer;
}
.btn-primary {
  padding: 7px 14px; border-radius: 8px; border: 0;
  background: var(--v2-primary, var(--ws-primary)); color: #fff; font-size: 12px; font-weight: 600; cursor: pointer;
}
</style>
