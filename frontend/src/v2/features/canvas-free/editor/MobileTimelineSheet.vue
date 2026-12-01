<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type { TimelineAspectRatio } from '@/api/modules'
import AssetPicker from '@/v2/components/AssetPicker.vue'
import GlassDrawer from '@/v2/components/GlassDrawer.vue'
import type { ResourceItem } from '@/v2/features/assets/model'
import ClipThumb from './ClipThumb.vue'
import type { TimelineCompositor } from './TimelineCompositor'
import {
  formatTimecode,
  IMAGE_MAX_MS,
  IMAGE_MIN_MS,
  MIN_CLIP_MS,
  videoClipDurationMs,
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
}>()

const emit = defineEmits<{
  close: []
  openExport: []
  addSelectedFromCanvas: []
  locateNode: [nodeId: number]
}>()

const canvasEl = ref<HTMLCanvasElement | null>(null)
const assetPickerType = ref<'video' | 'image' | 'audio' | null>(null)

watch(
  () => [props.open, canvasEl.value] as const,
  ([isOpen, el]) => {
    if (isOpen && el) {
      props.compositor.mount(el)
    } else if (!isOpen) {
      props.compositor.pause()
      props.compositor.mount(null)
    }
  },
  { immediate: true },
)

const totalAudioClips = computed(() =>
  props.store.timeline.value.audio_tracks.reduce((acc, t) => acc + t.clips.length, 0),
)

function moveClip(index: number, delta: -1 | 1) {
  const target = index + delta
  if (target < 0 || target >= props.store.timeline.value.video_clips.length) return
  props.store.reorderVideoClips(index, target)
}

function selectAndSeek(clipId: string, startMs: number) {
  props.store.selectedClipId.value = clipId
  void props.compositor.seek(startMs)
}

async function onPickAssets(items: ResourceItem[]) {
  const t = assetPickerType.value
  assetPickerType.value = null
  if (!t || !items.length) return
  if (t === 'audio') {
    await props.store.addAudioToTrack(items, undefined, 'bgm', 0)
  } else {
    await props.store.addLibraryResources(items, t)
  }
}
</script>

<template>
  <GlassDrawer :open="open" :title="`✂ ${store.title.value}`" @close="emit('close')">
    <div class="m-tl-sheet">
      <!-- Compact Mobile Player -->
      <div class="m-player">
        <div class="m-stage" @click="compositor.togglePlay()">
          <canvas ref="canvasEl" class="m-canvas" />
          <div v-if="!store.timeline.value.video_clips.length" class="m-empty-stage">
            暂无镜头，请从画布或下方添加视频/图片
          </div>
          <span v-else-if="buffering" class="m-buf">缓冲中…</span>
        </div>

        <div class="m-transport">
          <button
            type="button"
            class="m-play-btn"
            :disabled="!store.timeline.value.video_clips.length"
            @click="compositor.togglePlay()"
          >
            {{ playing ? '⏸' : '▶' }}
          </button>
          <input
            type="range"
            class="m-scrub"
            min="0"
            :max="Math.max(100, store.durationMs.value)"
            step="50"
            :value="currentTimeMs"
            :disabled="!store.timeline.value.video_clips.length"
            @input="compositor.seek(Number(($event.target as HTMLInputElement).value))"
          />
          <span class="m-tc">{{ formatTimecode(currentTimeMs) }}</span>
        </div>
      </div>

      <!-- Actions Bar -->
      <div class="m-actions-bar">
        <div class="m-ratios">
          <button
            v-for="r in (['16:9', '9:16', '1:1'] as TimelineAspectRatio[])"
            :key="r"
            type="button"
            :class="{ on: store.aspectRatio.value === r }"
            @click="store.setAspectRatio(r)"
          >
            {{ r }}
          </button>
        </div>
        <div class="m-action-btns">
          <button type="button" :disabled="!store.canUndo.value" @click="store.undo()">↶ 撤销</button>
          <button
            type="button"
            class="primary"
            :disabled="!store.timeline.value.video_clips.length"
            @click="emit('openExport')"
          >
            导出 MP4
          </button>
        </div>
      </div>

      <div class="m-add-row">
        <button v-if="selectedCanvasCount > 0" type="button" class="accent" @click="emit('addSelectedFromCanvas')">
          ＋ 导入画布选中 ({{ selectedCanvasCount }})
        </button>
        <button type="button" @click="assetPickerType = 'video'">＋ 视频</button>
        <button type="button" @click="assetPickerType = 'image'">＋ 图片</button>
        <button type="button" @click="assetPickerType = 'audio'">＋ 音频/BGM</button>
      </div>

      <button
        v-if="store.replacementCandidates.value.size > 0"
        type="button"
        class="m-upgrade-banner"
        @click="store.replaceAllDetectedClips()"
      >
        ✨ 画布有 {{ store.replacementCandidates.value.size }} 个新生成镜头，点击一键无损替换
      </button>

      <!-- Vertical Clip Cards -->
      <div v-if="store.layout.value.length" class="m-card-list">
        <div
          v-for="placed in store.layout.value"
          :key="placed.clip.id"
          class="m-clip-card"
          :class="{ selected: store.selectedClipId.value === placed.clip.id }"
        >
          <div class="m-card-head" @click="selectAndSeek(placed.clip.id, placed.startMs)">
            <div class="m-card-thumb">
              <ClipThumb :resource-id="placed.clip.resource_id" :media-type="placed.clip.media_type" />
              <span class="m-card-idx">#{{ placed.index + 1 }}</span>
            </div>
            <div class="m-card-meta">
              <strong>{{ placed.clip.title || `#${placed.clip.resource_id}` }}</strong>
              <small>
                {{ (placed.durationMs / 1000).toFixed(1) }}s
                <template v-if="placed.clip.muted"> · 静音</template>
                <template v-if="placed.clip.reverse"> · 倒放</template>
                <template v-if="(placed.clip.transition_out?.type || 'none') !== 'none'"> · 转场</template>
              </small>
            </div>
            <div class="m-card-ops" @click.stop>
              <button type="button" :disabled="placed.index === 0" title="上移" @click="moveClip(placed.index, -1)">↑</button>
              <button
                type="button"
                :disabled="placed.index >= store.layout.value.length - 1"
                title="下移"
                @click="moveClip(placed.index, 1)"
              >
                ↓
              </button>
              <button type="button" class="danger" title="移除" @click="store.removeVideoClip(placed.clip.id)">×</button>
            </div>
          </div>

          <!-- Expanded Inline Quick Editor for Selected Card -->
          <div v-if="store.selectedClipId.value === placed.clip.id" class="m-card-body">
            <template v-if="store.replacementCandidates.value.get(placed.clip.id) as any">
              <button
                type="button"
                class="m-card-replace"
                @click="
                  (() => {
                    const c = store.replacementCandidates.value.get(placed.clip.id)!
                    void store.replaceClipMedia(placed.clip.id, {
                      resourceId: c.newResourceId,
                      sourceNodeId: c.newSourceNodeId,
                      title: c.title,
                      mediaType: c.mediaType,
                    })
                  })()
                "
              >
                ✨ 替换为新版：{{ store.replacementCandidates.value.get(placed.clip.id)!.title }}
              </button>
            </template>

            <template v-if="placed.clip.media_type === 'video'">
              <label class="m-slider-row">
                <span>入点 {{ ((placed.clip.trim_start_ms ?? 0) / 1000).toFixed(1) }}s</span>
                <input
                  type="range"
                  min="0"
                  :max="Math.max(MIN_CLIP_MS, (placed.clip.trim_end_ms ?? placed.clip.source_duration_ms ?? 5000) - MIN_CLIP_MS)"
                  step="100"
                  :value="placed.clip.trim_start_ms ?? 0"
                  @input="
                    store.trimVideoClip(
                      placed.clip.id,
                      Number(($event.target as HTMLInputElement).value),
                      placed.clip.trim_end_ms ?? placed.clip.source_duration_ms ?? 5000,
                    )
                  "
                />
              </label>
              <label class="m-slider-row">
                <span>出点 {{ ((placed.clip.trim_end_ms ?? placed.clip.source_duration_ms ?? 5000) / 1000).toFixed(1) }}s</span>
                <input
                  type="range"
                  :min="(placed.clip.trim_start_ms ?? 0) + MIN_CLIP_MS"
                  :max="placed.clip.source_duration_ms || 30000"
                  step="100"
                  :value="placed.clip.trim_end_ms ?? placed.clip.source_duration_ms ?? 5000"
                  @input="
                    store.trimVideoClip(
                      placed.clip.id,
                      placed.clip.trim_start_ms ?? 0,
                      Number(($event.target as HTMLInputElement).value),
                    )
                  "
                />
              </label>

              <div class="m-toggles">
                <button
                  type="button"
                  :class="{ on: !!placed.clip.muted }"
                  @click="store.updateVideoClip(placed.clip.id, { muted: !placed.clip.muted }, '切换静音')"
                >
                  {{ placed.clip.muted ? '🔇 已静音' : '🔊 原声' }}
                </button>
                <button
                  type="button"
                  :class="{ on: !!placed.clip.reverse }"
                  @click="store.updateVideoClip(placed.clip.id, { reverse: !placed.clip.reverse }, '切换倒放')"
                >
                  {{ placed.clip.reverse ? '⏪ 倒放中' : '▶ 正放' }}
                </button>
                <button
                  v-if="placed.index < store.layout.value.length - 1"
                  type="button"
                  :class="{ on: (placed.clip.transition_out?.type || 'none') !== 'none' }"
                  @click="
                    store.setClipTransition(placed.clip.id, {
                      type: (placed.clip.transition_out?.type || 'none') === 'none' ? 'crossfade' : 'none',
                      duration_ms: 500,
                    })
                  "
                >
                  {{ (placed.clip.transition_out?.type || 'none') === 'none' ? '+ 0.5s叠化' : '⇄ 已加叠化' }}
                </button>
                <button
                  v-if="placed.clip.source_node_id"
                  type="button"
                  @click="emit('close'); emit('locateNode', placed.clip.source_node_id!)"
                >
                  ⌖ 回画布
                </button>
              </div>
            </template>

            <template v-else>
              <label class="m-slider-row">
                <span>停留时长 {{ ((placed.clip.duration_ms ?? 3000) / 1000).toFixed(1) }}s</span>
                <input
                  type="range"
                  :min="IMAGE_MIN_MS"
                  :max="Math.min(15000, IMAGE_MAX_MS)"
                  step="250"
                  :value="placed.clip.duration_ms ?? 3000"
                  @input="store.setImageDuration(placed.clip.id, Number(($event.target as HTMLInputElement).value))"
                />
              </label>
              <div class="m-toggles">
                <button
                  type="button"
                  :class="{ on: !!placed.clip.ken_burns?.enabled }"
                  @click="store.setClipKenBurns(placed.clip.id, { enabled: !placed.clip.ken_burns?.enabled, preset: 'zoom_in' })"
                >
                  {{ placed.clip.ken_burns?.enabled ? '🎥 运镜中' : '+ 推进运镜' }}
                </button>
                <button
                  v-if="placed.index < store.layout.value.length - 1"
                  type="button"
                  :class="{ on: (placed.clip.transition_out?.type || 'none') !== 'none' }"
                  @click="
                    store.setClipTransition(placed.clip.id, {
                      type: (placed.clip.transition_out?.type || 'none') === 'none' ? 'crossfade' : 'none',
                      duration_ms: 500,
                    })
                  "
                >
                  {{ (placed.clip.transition_out?.type || 'none') === 'none' ? '+ 0.5s叠化' : '⇄ 已加叠化' }}
                </button>
              </div>
            </template>
          </div>
        </div>
      </div>

      <div v-else class="m-empty-list">
        点击上方「＋ 视频 / 图片」添加素材，或在画布选中节点后点击「＋ 加入剪辑」。
      </div>

      <div v-if="totalAudioClips > 0 || store.timeline.value.subtitle_clips.length > 0" class="m-extra-summary">
        <span>♪ 音轨片段：{{ totalAudioClips }} 段</span>
        <span>💬 字幕条：{{ store.timeline.value.subtitle_clips.length }} 条</span>
      </div>
    </div>

    <AssetPicker
      :open="!!assetPickerType"
      :multiple="true"
      @select="onPickAssets"
      @close="assetPickerType = null"
    />
  </GlassDrawer>
</template>

<style scoped>
.m-tl-sheet {
  display: grid;
  gap: 10px;
  padding-bottom: calc(8px + var(--safe-bottom, 0px));
}
.m-player {
  display: grid;
  gap: 6px;
}
.m-stage {
  position: relative;
  height: 196px;
  border-radius: 10px;
  overflow: hidden;
  background: #000;
  display: grid;
  place-items: center;
  border: 1px solid var(--ws-border);
}
.m-canvas {
  max-width: 100%;
  max-height: 100%;
  display: block;
}
.m-empty-stage {
  position: absolute;
  padding: 0 14px;
  text-align: center;
  font-size: 12px;
  color: var(--ws-text-subtle);
}
.m-buf {
  position: absolute;
  top: 8px;
  right: 8px;
  padding: 2px 8px;
  font-size: 11px;
  border-radius: 999px;
  background: rgba(0, 0, 0, 0.72);
  color: var(--ws-primary);
}
.m-transport {
  display: flex;
  align-items: center;
  gap: 8px;
}
.m-play-btn {
  width: 34px;
  height: 30px;
  border-radius: 8px;
  border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft);
  color: var(--ws-text);
  font-weight: 700;
}
.m-scrub {
  flex: 1;
}
.m-tc {
  font-size: 11px;
  color: var(--ws-text-muted);
  font-variant-numeric: tabular-nums;
}
.m-actions-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.m-ratios {
  display: flex;
  gap: 4px;
}
.m-ratios button,
.m-action-btns button,
.m-add-row button {
  height: 28px;
  padding: 0 9px;
  font-size: 11px;
  border-radius: 7px;
  border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft);
  color: var(--ws-text);
}
.m-ratios button.on {
  background: var(--ws-primary);
  color: var(--ws-on-primary);
  border-color: transparent;
  font-weight: 700;
}
.m-action-btns {
  display: flex;
  gap: 6px;
}
.m-action-btns button.primary {
  background: var(--ws-primary);
  color: var(--ws-on-primary);
  border-color: transparent;
  font-weight: 700;
}
.m-action-btns button:disabled {
  opacity: 0.45;
}
.m-add-row {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.m-add-row button.accent {
  background: color-mix(in srgb, var(--ws-primary) 18%, var(--ws-surface-soft));
  color: var(--ws-primary);
  border-color: color-mix(in srgb, var(--ws-primary) 50%, var(--ws-border));
}
.m-upgrade-banner {
  padding: 8px 10px;
  font-size: 12px;
  font-weight: 700;
  border-radius: 8px;
  border: 1px solid color-mix(in srgb, #22c55e 45%, var(--ws-border));
  background: color-mix(in srgb, #22c55e 14%, var(--ws-surface));
  color: #4ade80;
  text-align: left;
}
.m-card-list {
  display: grid;
  gap: 8px;
}
.m-clip-card {
  border-radius: 10px;
  border: 1px solid var(--ws-border);
  background: var(--ws-surface);
  overflow: hidden;
}
.m-clip-card.selected {
  border-color: var(--ws-primary);
}
.m-card-head {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px;
}
.m-card-thumb {
  position: relative;
  width: 64px;
  height: 44px;
  border-radius: 6px;
  overflow: hidden;
  flex-shrink: 0;
  background: #0d0f11;
}
.m-card-idx {
  position: absolute;
  left: 3px;
  bottom: 3px;
  padding: 1px 4px;
  font-size: 10px;
  font-weight: 700;
  border-radius: 4px;
  background: rgba(0, 0, 0, 0.72);
  color: var(--ws-primary);
}
.m-card-meta {
  flex: 1;
  min-width: 0;
  display: grid;
  gap: 2px;
}
.m-card-meta strong {
  font-size: 12px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.m-card-meta small {
  font-size: 11px;
  color: var(--ws-text-subtle);
}
.m-card-ops {
  display: flex;
  gap: 4px;
}
.m-card-ops button {
  width: 28px;
  height: 28px;
  border-radius: 7px;
  border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft);
  color: var(--ws-text);
}
.m-card-ops button.danger {
  color: var(--ws-danger);
}
.m-card-ops button:disabled {
  opacity: 0.35;
}
.m-card-body {
  display: grid;
  gap: 8px;
  padding: 8px 10px 10px;
  border-top: 1px solid var(--ws-border);
  background: var(--ws-bg-elevated);
}
.m-card-replace {
  padding: 6px 8px;
  border-radius: 7px;
  border: 0;
  font-size: 11px;
  font-weight: 700;
  background: #16a34a;
  color: #fff;
  text-align: left;
}
.m-slider-row {
  display: grid;
  gap: 4px;
  font-size: 11px;
  color: var(--ws-text-muted);
}
.m-toggles {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.m-toggles button {
  height: 28px;
  padding: 0 9px;
  font-size: 11px;
  border-radius: 7px;
  border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft);
  color: var(--ws-text);
}
.m-toggles button.on {
  background: var(--ws-selected);
  color: var(--ws-primary);
  border-color: color-mix(in srgb, var(--ws-primary) 50%, var(--ws-border));
}
.m-empty-list {
  padding: 18px 8px;
  text-align: center;
  font-size: 12px;
  color: var(--ws-text-subtle);
}
.m-extra-summary {
  display: flex;
  justify-content: space-between;
  padding: 6px 8px;
  font-size: 11px;
  color: var(--ws-text-muted);
  border-radius: 7px;
  background: var(--ws-surface);
  border: 1px solid var(--ws-border);
}
</style>
