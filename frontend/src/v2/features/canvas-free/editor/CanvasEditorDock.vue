<script setup lang="ts">
import { ref } from 'vue'
import type { TimelineStore } from './useTimelineStore'
import { formatTimecode, videoClipDurationMs } from './types'
import ClipThumb from './ClipThumb.vue'

const props = defineProps<{
  store: TimelineStore
  selectedCanvasCount: number
  playing: boolean
  currentTimeMs: number
}>()

const emit = defineEmits<{
  addSelected: []
  togglePlay: []
  expandFullscreen: []
  openExport: []
  closeDock: []
  locateNode: [nodeId: number]
}>()

const dragFromIdx = ref<number | null>(null)
const dragOverIdx = ref<number | null>(null)

function onDragStart(idx: number, e: DragEvent) {
  const clip = props.store.timeline.value.video_clips[idx]
  if (clip && !props.store.isVideoClipSelected(clip.id)) {
    props.store.selectVideoClip(clip.id, 'replace')
  }
  dragFromIdx.value = idx
  if (e.dataTransfer) {
    e.dataTransfer.effectAllowed = 'move'
    e.dataTransfer.setData('text/plain', String(idx))
  }
}

function onDragOver(idx: number) {
  if (dragFromIdx.value == null) return
  dragOverIdx.value = idx
}

function onDrop(idx: number) {
  if (dragFromIdx.value != null && dragFromIdx.value !== idx) {
    props.store.moveVideoClipSelection(dragFromIdx.value, idx)
  }
  dragFromIdx.value = null
  dragOverIdx.value = null
}

function onDragEnd() {
  dragFromIdx.value = null
  dragOverIdx.value = null
}

function selectClip(clipId: string, e?: MouseEvent) {
  if (e && (e.ctrlKey || e.metaKey)) {
    props.store.selectVideoClip(clipId, 'toggle')
  } else if (e && e.shiftKey) {
    props.store.selectVideoClip(clipId, 'range')
  } else {
    props.store.selectVideoClip(clipId, 'replace')
  }
}
</script>

<template>
  <section class="editor-dock" role="region" aria-label="画布底部剪辑时间轴" @click.stop @mousedown.stop>
    <header class="dock-head">
      <div class="dock-title">
        <span class="badge-live">✂ {{ store.title.value }}</span>
        <span class="dock-meta">
          {{ store.timeline.value.video_clips.length }} 个镜头 · {{ formatTimecode(store.durationMs.value) }}
          <template v-if="store.saving.value"> · 保存中…</template>
          <template v-else-if="store.saveError.value"> · <em class="err">{{ store.saveError.value }}</em></template>
        </span>
        <span v-if="store.activeRender.value" class="render-pill">
          导出中 {{ store.activeRender.value.progress }}%
        </span>
        <button
          v-if="store.replacementCandidates.value.size > 0"
          type="button"
          class="upgrade-pill"
          title="检测到画布有重跑生成的新镜头，点击一键无损替换"
          @click="store.replaceAllDetectedClips()"
        >
          ✨ {{ store.replacementCandidates.value.size }} 个新镜头可更新
        </button>
      </div>

      <div class="dock-actions">
        <button
          v-if="store.isBatchSelection.value && store.selectedVideoIds.value.length"
          type="button"
          class="btn-soft"
          title="将选中的多个片段整体前移 1 位"
          @click="store.shiftSelectedVideoClipsOrder('prev')"
        >
          ◀ 前移 ({{ store.selectedVideoIds.value.length }})
        </button>
        <button
          v-if="store.isBatchSelection.value && store.selectedVideoIds.value.length"
          type="button"
          class="btn-soft"
          title="将选中的多个片段整体后移 1 位"
          @click="store.shiftSelectedVideoClipsOrder('next')"
        >
          后移 ▶
        </button>
        <button
          v-if="selectedCanvasCount > 0"
          type="button"
          class="btn-accent"
          title="将画布当前选中的视频/图片/音频节点按顺序加入时间轴"
          @click="emit('addSelected')"
        >
          ＋ 加入选中 ({{ selectedCanvasCount }})
        </button>
        <button
          type="button"
          class="btn-soft"
          :disabled="!store.timeline.value.video_clips.length"
          title="展开为完整多轨剪辑台预览（或点击预览区）"
          @click="emit('togglePlay')"
        >
          {{ playing ? '⏸ 暂停' : '▶ 预览' }}
        </button>
        <button
          type="button"
          class="btn-primary"
          @click="emit('expandFullscreen')"
        >
          ⛶ 展开剪辑台
        </button>
        <button
          type="button"
          class="btn-soft"
          :disabled="!store.timeline.value.video_clips.length"
          @click="emit('openExport')"
        >
          导出成片
        </button>
        <button type="button" class="btn-icon" title="收起剪辑条（保留草稿）" @click="emit('closeDock')">✕</button>
      </div>
    </header>

    <div v-if="store.timeline.value.video_clips.length" class="dock-strip">
      <div
        v-for="(clip, idx) in store.timeline.value.video_clips"
        :key="clip.id"
        class="strip-clip"
        :class="{
          selected: store.isVideoClipSelected(clip.id),
          'drop-target': dragOverIdx === idx && dragFromIdx !== idx,
        }"
        draggable="true"
        @click="selectClip(clip.id, $event)"
        @dblclick="emit('expandFullscreen')"
        @dragstart="onDragStart(idx, $event)"
        @dragover.prevent="onDragOver(idx)"
        @drop.prevent="onDrop(idx)"
        @dragend="onDragEnd"
      >
        <div class="thumb-box">
          <ClipThumb :resource-id="clip.resource_id" :media-type="clip.media_type" />
          <span class="clip-idx">#{{ idx + 1 }}</span>
          <span v-if="store.replacementCandidates.value.has(clip.id)" class="clip-new" title="画布检测到新生成版本，可一键替换">新</span>
          <span class="clip-dur">{{ (videoClipDurationMs(clip) / 1000).toFixed(1) }}s</span>
          <button
            v-if="clip.source_node_id"
            type="button"
            class="clip-loc"
            title="定位回画布来源节点"
            @click.stop="emit('locateNode', clip.source_node_id!)"
          >
            ⌖
          </button>
          <button
            type="button"
            class="clip-del"
            title="从时间轴移除"
            @click.stop="store.removeVideoClip(clip.id)"
          >
            ×
          </button>
        </div>
        <div class="clip-name" :title="clip.title || `素材 #${clip.resource_id}`">
          {{ clip.title || `#${clip.resource_id}` }}
        </div>
      </div>
    </div>
    <div v-else class="dock-empty">
      时间轴暂无镜头：在画布中选中视频/图片节点后点击「＋ 加入剪辑」，或展开剪辑台从素材库添加。
    </div>
  </section>
</template>

<style scoped>
.editor-dock {
  position: absolute;
  left: 14px;
  right: 14px;
  bottom: 12px;
  z-index: 44;
  display: grid;
  gap: 8px;
  padding: 10px 12px;
  color: var(--ws-text);
  background: color-mix(in srgb, var(--ws-surface-strong) 94%, #000);
  border: 1px solid color-mix(in srgb, var(--ws-primary) 42%, var(--ws-border-strong));
  border-radius: 14px;
  box-shadow: 0 20px 56px rgba(0, 0, 0, 0.58);
  backdrop-filter: blur(16px);
}
.dock-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}
.dock-title {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
  flex-wrap: wrap;
}
.badge-live {
  padding: 3px 9px;
  font-size: 12px;
  font-weight: 700;
  border-radius: 999px;
  background: color-mix(in srgb, var(--ws-primary) 18%, transparent);
  color: var(--ws-primary);
  border: 1px solid color-mix(in srgb, var(--ws-primary) 35%, transparent);
}
.dock-meta {
  font-size: 12px;
  color: var(--ws-text-muted);
  font-variant-numeric: tabular-nums;
}
.dock-meta .err {
  color: var(--ws-danger);
  font-style: normal;
}
.render-pill {
  padding: 2px 8px;
  font-size: 11px;
  font-weight: 700;
  border-radius: 999px;
  background: color-mix(in srgb, var(--ws-info) 18%, transparent);
  color: var(--ws-info);
  border: 1px solid color-mix(in srgb, var(--ws-info) 40%, transparent);
}
.upgrade-pill {
  padding: 3px 9px;
  font-size: 11px;
  font-weight: 700;
  border-radius: 999px;
  cursor: pointer;
  background: color-mix(in srgb, #22c55e 18%, transparent);
  color: #4ade80;
  border: 1px solid color-mix(in srgb, #22c55e 45%, transparent);
}
.clip-new {
  position: absolute;
  top: 3px;
  left: 50%;
  transform: translateX(-50%);
  padding: 1px 5px;
  font-size: 10px;
  font-weight: 700;
  border-radius: 999px;
  background: #16a34a;
  color: #fff;
}
.dock-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}
.dock-actions button {
  height: 30px;
  padding: 0 10px;
  font-size: 12px;
  border-radius: 8px;
  cursor: pointer;
  border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft);
  color: var(--ws-text);
}
.dock-actions button:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
.dock-actions .btn-primary {
  background: var(--ws-primary);
  color: var(--ws-on-primary);
  border-color: transparent;
  font-weight: 700;
}
.dock-actions .btn-accent {
  background: color-mix(in srgb, var(--ws-primary) 18%, var(--ws-surface-soft));
  color: var(--ws-primary);
  border-color: color-mix(in srgb, var(--ws-primary) 50%, var(--ws-border));
  font-weight: 600;
}
.dock-actions .btn-icon {
  width: 30px;
  padding: 0;
}
.dock-strip {
  display: flex;
  align-items: stretch;
  gap: 8px;
  overflow-x: auto;
  padding-bottom: 2px;
}
.strip-clip {
  flex: 0 0 108px;
  display: grid;
  gap: 4px;
  padding: 4px;
  border-radius: 9px;
  border: 1px solid var(--ws-border);
  background: var(--ws-surface);
  cursor: grab;
  user-select: none;
}
.strip-clip.selected {
  border-color: var(--ws-primary);
  background: var(--ws-selected);
}
.strip-clip.drop-target {
  outline: 2px dashed var(--ws-primary);
}
.thumb-box {
  position: relative;
  height: 58px;
  border-radius: 6px;
  overflow: hidden;
  background: #0d0f11;
}
.clip-idx,
.clip-dur {
  position: absolute;
  bottom: 3px;
  padding: 1px 5px;
  font-size: 10px;
  font-weight: 700;
  border-radius: 4px;
  background: rgba(0, 0, 0, 0.72);
  color: #fff;
}
.clip-idx {
  left: 3px;
  color: var(--ws-primary);
}
.clip-dur {
  right: 3px;
  font-variant-numeric: tabular-nums;
}
.clip-loc,
.clip-del {
  position: absolute;
  top: 3px;
  width: 18px;
  height: 18px;
  display: grid;
  place-items: center;
  border: 0;
  border-radius: 5px;
  font-size: 11px;
  cursor: pointer;
  background: rgba(0, 0, 0, 0.72);
  color: var(--ws-text);
  opacity: 0;
  transition: opacity 0.12s;
}
.clip-loc {
  left: 3px;
  color: var(--ws-primary);
}
.clip-del {
  right: 3px;
  color: var(--ws-danger);
}
.strip-clip:hover .clip-loc,
.strip-clip:hover .clip-del {
  opacity: 1;
}
.clip-name {
  font-size: 11px;
  color: var(--ws-text-muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.dock-empty {
  padding: 10px 4px;
  font-size: 12px;
  color: var(--ws-text-subtle);
}
@media (max-width: 767px) {
  .editor-dock {
    left: 8px;
    right: 8px;
    bottom: calc(8px + var(--safe-bottom, 0px));
  }
}
</style>
