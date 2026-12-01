<script setup lang="ts">
import { computed, ref } from 'vue'
import type {
  TimelineColorPreset,
  TimelineFitMode,
  TimelineKenBurnsPreset,
  TimelineTransitionType,
} from '@/api/modules'
import { toast } from '@/v2/composables/useFeedback'
import type { TimelineStore } from './useTimelineStore'
import {
  COLOR_PRESET_LABELS,
  defaultColor,
  defaultKenBurns,
  defaultSubtitleStyle,
  defaultTransition,
  FREEZE_MAX_MS,
  FREEZE_MIN_MS,
  IMAGE_MAX_MS,
  IMAGE_MIN_MS,
  KEN_BURNS_LABELS,
  MIN_CLIP_MS,
  TRANSITION_LABELS,
  TRANSITION_MAX_MS,
  TRANSITION_MIN_MS,
  videoClipDurationMs,
} from './types'

const props = defineProps<{
  store: TimelineStore
  currentTimeMs: number
}>()

const emit = defineEmits<{
  locateNode: [nodeId: number]
  openSubtitleImport: []
  addAudioForRole: [role: 'bgm' | 'voice' | 'sfx']
}>()

const clipTab = ref<'basic' | 'visual' | 'transition'>('basic')

const selection = computed(() => props.store.selection.value)
const selectedClip = computed(() => props.store.selectedClip.value)
const selectedPlaced = computed(() =>
  props.store.layout.value.find((p) => p.clip.id === props.store.selectedClipId.value) || null,
)
const replacementCandidate = computed(() =>
  selectedClip.value ? props.store.replacementCandidates.value.get(selectedClip.value.id) || null : null,
)
const hasNextClip = computed(() =>
  selectedPlaced.value ? selectedPlaced.value.index < props.store.layout.value.length - 1 : false,
)

const selectedAudio = computed(() => props.store.selectedAudio.value)
const selectedSub = computed(() => props.store.selectedSubtitle.value)

function setTrimInAtPlayhead() {
  const p = selectedPlaced.value
  if (!p || p.clip.media_type !== 'video') return
  const offset = props.currentTimeMs - p.startMs
  const speed = Number(p.clip.speed ?? 1) || 1
  const origStart = p.clip.trim_start_ms ?? 0
  const origEnd = p.clip.trim_end_ms ?? p.clip.source_duration_ms ?? origStart + Math.round(p.durationMs * speed)
  const targetSrc = origStart + Math.round(offset * speed)
  if (offset <= 40 || targetSrc >= origEnd - MIN_CLIP_MS) {
    toast.warn('请把播放头放在当前片段有效画面内')
    return
  }
  props.store.trimVideoClip(p.clip.id, targetSrc, origEnd)
}

function setTrimOutAtPlayhead() {
  const p = selectedPlaced.value
  if (!p || p.clip.media_type !== 'video') return
  const offset = props.currentTimeMs - p.startMs
  const speed = Number(p.clip.speed ?? 1) || 1
  const origStart = p.clip.trim_start_ms ?? 0
  const targetSrc = origStart + Math.round(offset * speed)
  if (targetSrc < origStart + MIN_CLIP_MS || offset >= p.durationMs - 40) {
    toast.warn('请把播放头放在当前片段有效画面内')
    return
  }
  props.store.trimVideoClip(p.clip.id, origStart, targetSrc)
}

function resetVideoTrim() {
  const c = selectedClip.value
  if (!c || c.media_type !== 'video') return
  props.store.trimVideoClip(c.id, 0, c.source_duration_ms ?? 5000)
}

function applyTransitionToAll() {
  const c = selectedClip.value
  if (!c) return
  const tr = { ...defaultTransition(), ...(c.transition_out || {}) }
  const clips = props.store.timeline.value.video_clips
  for (let i = 0; i < clips.length - 1; i++) {
    props.store.setClipTransition(clips[i].id, tr)
  }
  toast.success('已将该转场应用到所有片间衔接')
}

function resetColor() {
  if (!selectedClip.value) return
  props.store.setClipColor(selectedClip.value.id, defaultColor())
}
</script>

<template>
  <aside class="inspector-pane">
    <!-- 1. 选中的片间转场 -->
    <template v-if="selection?.kind === 'transition' && selectedClip && selectedPlaced">
      <div class="ins-head">
        <div>
          <span class="ins-badge">片间转场 · 镜头 #{{ selectedPlaced.index + 1 }} → #{{ selectedPlaced.index + 2 }}</span>
          <h3>过渡效果设置</h3>
        </div>
        <button type="button" class="link-btn" @click="store.selection.value = { kind: 'video', clipId: selectedClip.id }">
          ← 返回片段
        </button>
      </div>

      <div class="ins-group">
        <div class="preset-grid">
          <button
            v-for="(label, tKey) in TRANSITION_LABELS"
            :key="tKey"
            type="button"
            :class="{ on: (selectedClip.transition_out?.type || 'none') === tKey }"
            @click="store.setClipTransition(selectedClip.id, { type: tKey as TimelineTransitionType })"
          >
            {{ label }}
          </button>
        </div>

        <div v-if="(selectedClip.transition_out?.type || 'none') !== 'none'" class="trim-block">
          <div class="trim-head">
            <span>转场时长</span>
            <b>{{ ((selectedClip.transition_out?.duration_ms ?? 500) / 1000).toFixed(2) }} 秒</b>
          </div>
          <input
            type="range"
            :min="TRANSITION_MIN_MS"
            :max="TRANSITION_MAX_MS"
            step="50"
            :value="selectedClip.transition_out?.duration_ms ?? 500"
            @input="store.setClipTransition(selectedClip.id, { duration_ms: Number(($event.target as HTMLInputElement).value) })"
          />
          <small class="hint-txt">实际重叠时长会自动限制在相邻片段时长的 42% 内，确保衔接流畅。</small>
        </div>

        <button type="button" class="btn-line" @click="applyTransitionToAll">一键应用到所有镜头衔接</button>
      </div>
    </template>

    <!-- 2. 选中的音频片段 -->
    <template v-else-if="selection?.kind === 'audio' && selectedAudio">
      <div class="ins-head">
        <div>
          <span class="ins-badge">♪ {{ selectedAudio.track.name }}</span>
          <h3>{{ selectedAudio.clip.title || `音频 #${selectedAudio.clip.resource_id}` }}</h3>
        </div>
      </div>

      <div class="ins-group">
        <div class="trim-block">
          <div class="trim-head">
            <span>入轨起点 {{ (selectedAudio.clip.start_ms / 1000).toFixed(2) }}s</span>
            <button
              type="button"
              @click="store.updateAudioClip(selectedAudio.track.id, selectedAudio.clip.id, { start_ms: Math.round(currentTimeMs) }, '对齐音频起点')"
            >
              移至播放头
            </button>
          </div>
          <input
            type="range"
            min="0"
            :max="Math.max(10000, store.durationMs.value)"
            step="100"
            :value="selectedAudio.clip.start_ms"
            @input="store.updateAudioClip(selectedAudio.track.id, selectedAudio.clip.id, { start_ms: Number(($event.target as HTMLInputElement).value) }, '移动音频位置')"
          />
        </div>

        <div class="trim-block">
          <div class="trim-head">
            <span>裁剪起点 {{ ((selectedAudio.clip.trim_start_ms ?? 0) / 1000).toFixed(1) }}s</span>
            <span>出点 {{ ((selectedAudio.clip.trim_end_ms ?? selectedAudio.clip.source_duration_ms ?? 5000) / 1000).toFixed(1) }}s</span>
          </div>
          <input
            type="range"
            min="0"
            :max="Math.max(100, (selectedAudio.clip.trim_end_ms ?? selectedAudio.clip.source_duration_ms ?? 5000) - 200)"
            step="100"
            :value="selectedAudio.clip.trim_start_ms ?? 0"
            @input="store.updateAudioClip(selectedAudio.track.id, selectedAudio.clip.id, { trim_start_ms: Number(($event.target as HTMLInputElement).value) }, '裁剪音频起点')"
          />
          <input
            type="range"
            :min="(selectedAudio.clip.trim_start_ms ?? 0) + 200"
            :max="selectedAudio.clip.source_duration_ms || 30000"
            step="100"
            :value="selectedAudio.clip.trim_end_ms ?? selectedAudio.clip.source_duration_ms ?? 5000"
            @input="store.updateAudioClip(selectedAudio.track.id, selectedAudio.clip.id, { trim_end_ms: Number(($event.target as HTMLInputElement).value) }, '裁剪音频出点')"
          />
        </div>

        <div class="trim-block">
          <div class="trim-head">
            <span>片段音量</span>
            <b>{{ Math.round((selectedAudio.clip.volume ?? 1) * 100) }}%</b>
          </div>
          <input
            type="range"
            min="0"
            max="2"
            step="0.05"
            :value="selectedAudio.clip.volume ?? 1"
            @input="store.updateAudioClip(selectedAudio.track.id, selectedAudio.clip.id, { volume: Number(($event.target as HTMLInputElement).value) }, '调节音频音量')"
          />
        </div>

        <div class="trim-block">
          <div class="trim-head">
            <span>淡入时长</span>
            <b>{{ ((selectedAudio.clip.fade_in_ms ?? 0) / 1000).toFixed(2) }}s</b>
          </div>
          <input
            type="range"
            min="0"
            max="5000"
            step="100"
            :value="selectedAudio.clip.fade_in_ms ?? 0"
            @input="store.updateAudioClip(selectedAudio.track.id, selectedAudio.clip.id, { fade_in_ms: Number(($event.target as HTMLInputElement).value) }, '调节音频淡入')"
          />
        </div>

        <div class="trim-block">
          <div class="trim-head">
            <span>淡出时长</span>
            <b>{{ ((selectedAudio.clip.fade_out_ms ?? 0) / 1000).toFixed(2) }}s</b>
          </div>
          <input
            type="range"
            min="0"
            max="5000"
            step="100"
            :value="selectedAudio.clip.fade_out_ms ?? 0"
            @input="store.updateAudioClip(selectedAudio.track.id, selectedAudio.clip.id, { fade_out_ms: Number(($event.target as HTMLInputElement).value) }, '调节音频淡出')"
          />
        </div>
      </div>

      <div class="ins-footer single">
        <button type="button" class="danger" @click="store.removeAudioClip(selectedAudio.track.id, selectedAudio.clip.id)">
          🗑 删除此音频片段
        </button>
      </div>
    </template>

    <!-- 3. 选中的字幕条 -->
    <template v-else-if="selection?.kind === 'subtitle' && selectedSub">
      <div class="ins-head">
        <div>
          <span class="ins-badge">字幕编辑</span>
          <h3>台词与样式</h3>
        </div>
      </div>

      <div class="ins-group">
        <textarea
          rows="3"
          class="sub-edit-area"
          :value="selectedSub.text"
          @change="store.updateSubtitleClip(selectedSub.id, { text: ($event.target as HTMLTextAreaElement).value }, '修改字幕文案')"
        />

        <div class="trim-block">
          <div class="trim-head">
            <span>出现 {{ (selectedSub.start_ms / 1000).toFixed(2) }}s</span>
            <button
              type="button"
              @click="store.updateSubtitleClip(selectedSub.id, { start_ms: Math.min(selectedSub.end_ms - 150, Math.round(currentTimeMs)) }, '对齐字幕起点')"
            >
              起点对齐播放头
            </button>
          </div>
          <input
            type="range"
            min="0"
            :max="Math.max(100, selectedSub.end_ms - 150)"
            step="50"
            :value="selectedSub.start_ms"
            @input="store.updateSubtitleClip(selectedSub.id, { start_ms: Number(($event.target as HTMLInputElement).value) }, '调整字幕起点')"
          />
        </div>

        <div class="trim-block">
          <div class="trim-head">
            <span>结束 {{ (selectedSub.end_ms / 1000).toFixed(2) }}s</span>
            <button
              type="button"
              @click="store.updateSubtitleClip(selectedSub.id, { end_ms: Math.max(selectedSub.start_ms + 150, Math.round(currentTimeMs)) }, '对齐字幕终点')"
            >
              终点对齐播放头
            </button>
          </div>
          <input
            type="range"
            :min="selectedSub.start_ms + 150"
            :max="Math.max(selectedSub.end_ms + 2000, store.durationMs.value || 10000)"
            step="50"
            :value="selectedSub.end_ms"
            @input="store.updateSubtitleClip(selectedSub.id, { end_ms: Number(($event.target as HTMLInputElement).value) }, '调整字幕终点')"
          />
        </div>

        <div class="trim-block">
          <div class="trim-head">
            <span>字号大小</span>
            <b>{{ selectedSub.style?.font_size ?? 32 }} px</b>
          </div>
          <input
            type="range"
            min="16"
            max="72"
            step="2"
            :value="selectedSub.style?.font_size ?? 32"
            @input="store.updateSubtitleStyle(selectedSub.id, { font_size: Number(($event.target as HTMLInputElement).value) })"
          />
        </div>

        <div class="trim-block">
          <div class="trim-head">
            <span>垂直位置</span>
            <b>{{ Math.round(selectedSub.style?.y_percent ?? 86) }}%</b>
          </div>
          <input
            type="range"
            min="10"
            max="94"
            step="1"
            :value="selectedSub.style?.y_percent ?? 86"
            @input="store.updateSubtitleStyle(selectedSub.id, { y_percent: Number(($event.target as HTMLInputElement).value) })"
          />
        </div>

        <div class="trim-block">
          <div class="trim-head">
            <span>底框背景不透明度</span>
            <b>{{ Math.round((selectedSub.style?.bg_opacity ?? 0.45) * 100) }}%</b>
          </div>
          <input
            type="range"
            min="0"
            max="1"
            step="0.05"
            :value="selectedSub.style?.bg_opacity ?? 0.45"
            @input="store.updateSubtitleStyle(selectedSub.id, { bg_opacity: Number(($event.target as HTMLInputElement).value) })"
          />
        </div>

        <div class="color-pick-row">
          <label>
            <span>文字颜色</span>
            <input
              type="color"
              :value="selectedSub.style?.color || '#FFFFFF'"
              @input="store.updateSubtitleStyle(selectedSub.id, { color: ($event.target as HTMLInputElement).value })"
            />
          </label>
          <label>
            <span>描边颜色</span>
            <input
              type="color"
              :value="selectedSub.style?.stroke_color || '#000000'"
              @input="store.updateSubtitleStyle(selectedSub.id, { stroke_color: ($event.target as HTMLInputElement).value })"
            />
          </label>
        </div>

        <button
          type="button"
          class="btn-line"
          @click="store.updateSubtitleStyle(selectedSub.id, selectedSub.style || defaultSubtitleStyle(), true); toast.success('已同步样式到全部字幕')"
        >
          将该样式应用到全部字幕
        </button>
      </div>

      <div class="ins-footer single">
        <button type="button" class="danger" @click="store.removeSubtitleClip(selectedSub.id)">🗑 删除字幕</button>
      </div>
    </template>

    <!-- 4. 选中的主画面片段（视频/图片） -->
    <template v-else-if="selectedClip && selectedPlaced">
      <div class="ins-head">
        <div>
          <span class="ins-badge">#{{ selectedPlaced.index + 1 }} · {{ selectedClip.media_type === 'image' ? '图片' : '视频' }}</span>
          <h3>{{ selectedClip.title || `素材 #${selectedClip.resource_id}` }}</h3>
        </div>
        <div class="ins-quick">
          <button
            v-if="selectedClip.source_node_id"
            type="button"
            title="返回画布并定位到来源节点"
            @click="emit('locateNode', selectedClip.source_node_id!)"
          >
            ⌖ 定位画布
          </button>
        </div>
      </div>

      <div class="ins-tabs">
        <button type="button" :class="{ on: clipTab === 'basic' }" @click="clipTab = 'basic'">基础/变速</button>
        <button type="button" :class="{ on: clipTab === 'visual' }" @click="clipTab = 'visual'">运镜/调色</button>
        <button type="button" :class="{ on: clipTab === 'transition' }" :disabled="!hasNextClip" @click="clipTab = 'transition'">
          转场
        </button>
      </div>

      <div v-if="replacementCandidate" class="replace-banner">
        <div class="rb-info">
          <b>✨ 画布有新版本镜头</b>
          <span>{{ replacementCandidate.title }}</span>
        </div>
        <button
          type="button"
          class="rb-btn"
          @click="
            store.replaceClipMedia(selectedClip.id, {
              resourceId: replacementCandidate.newResourceId,
              sourceNodeId: replacementCandidate.newSourceNodeId,
              title: replacementCandidate.title,
              mediaType: replacementCandidate.mediaType,
            })
          "
        >
          一键无损替换
        </button>
      </div>

      <div v-if="clipTab === 'basic'" class="ins-group">
        <div class="ins-row">
          <span>片段输出时长</span>
          <b>{{ (videoClipDurationMs(selectedClip) / 1000).toFixed(2) }} 秒</b>
        </div>

        <template v-if="selectedClip.media_type === 'video'">
          <div class="trim-block">
            <div class="trim-head">
              <span>入点 {{ ((selectedClip.trim_start_ms ?? 0) / 1000).toFixed(2) }}s</span>
              <button type="button" @click="setTrimInAtPlayhead">设为播放头</button>
            </div>
            <input
              type="range"
              min="0"
              :max="Math.max(MIN_CLIP_MS, (selectedClip.trim_end_ms ?? selectedClip.source_duration_ms ?? 5000) - MIN_CLIP_MS)"
              step="50"
              :value="selectedClip.trim_start_ms ?? 0"
              @input="store.trimVideoClip(selectedClip.id, Number(($event.target as HTMLInputElement).value), selectedClip.trim_end_ms ?? selectedClip.source_duration_ms ?? 5000)"
            />
          </div>

          <div class="trim-block">
            <div class="trim-head">
              <span>出点 {{ ((selectedClip.trim_end_ms ?? selectedClip.source_duration_ms ?? 5000) / 1000).toFixed(2) }}s</span>
              <button type="button" @click="setTrimOutAtPlayhead">设为播放头</button>
            </div>
            <input
              type="range"
              :min="(selectedClip.trim_start_ms ?? 0) + MIN_CLIP_MS"
              :max="selectedClip.source_duration_ms || 30000"
              step="50"
              :value="selectedClip.trim_end_ms ?? selectedClip.source_duration_ms ?? 5000"
              @input="store.trimVideoClip(selectedClip.id, selectedClip.trim_start_ms ?? 0, Number(($event.target as HTMLInputElement).value))"
            />
          </div>
          <button type="button" class="btn-line" @click="resetVideoTrim">恢复原始全长</button>

          <!-- 变速 -->
          <div class="trim-block">
            <div class="trim-head">
              <span>播放倍速</span>
              <b>{{ (selectedClip.speed ?? 1).toFixed(2) }}x</b>
            </div>
            <div class="speed-pills">
              <button
                v-for="sp in ([0.5, 1.0, 1.5, 2.0] as const)"
                :key="sp"
                type="button"
                :class="{ on: Math.abs((selectedClip.speed ?? 1) - sp) < 0.02 }"
                @click="store.setClipSpeed(selectedClip.id, sp)"
              >
                {{ sp }}x
              </button>
            </div>
            <input
              type="range"
              min="0.25"
              max="4"
              step="0.05"
              :value="selectedClip.speed ?? 1"
              @input="store.setClipSpeed(selectedClip.id, Number(($event.target as HTMLInputElement).value))"
            />
          </div>

          <!-- 倒放 & 定格 -->
          <label class="chk">
            <input
              type="checkbox"
              :checked="!!selectedClip.reverse"
              @change="store.updateVideoClip(selectedClip.id, { reverse: ($event.target as HTMLInputElement).checked }, '切换视频倒放')"
            />
            <span>视频倒放（导出时音画同步倒放）</span>
          </label>

          <div class="trim-block">
            <div class="trim-head">
              <label class="chk">
                <input
                  type="checkbox"
                  :checked="!!selectedClip.freeze_frame_ms"
                  @change="store.setClipFreezeFrame(selectedClip.id, ($event.target as HTMLInputElement).checked ? 1500 : null)"
                />
                <span>尾帧定格延长</span>
              </label>
              <b v-if="selectedClip.freeze_frame_ms">+{{ (selectedClip.freeze_frame_ms / 1000).toFixed(1) }}s</b>
            </div>
            <input
              v-if="selectedClip.freeze_frame_ms"
              type="range"
              :min="FREEZE_MIN_MS"
              :max="FREEZE_MAX_MS"
              step="250"
              :value="selectedClip.freeze_frame_ms"
              @input="store.setClipFreezeFrame(selectedClip.id, Number(($event.target as HTMLInputElement).value))"
            />
          </div>

          <!-- 原声 -->
          <label class="chk">
            <input
              type="checkbox"
              :checked="!!selectedClip.muted"
              @change="store.updateVideoClip(selectedClip.id, { muted: ($event.target as HTMLInputElement).checked }, '切换原声静音')"
            />
            <span>静音该视频原声</span>
          </label>
          <div v-if="!selectedClip.muted" class="trim-block">
            <div class="trim-head">
              <span>原声音量 {{ Math.round((selectedClip.volume ?? 1) * 100) }}%</span>
            </div>
            <input
              type="range"
              min="0"
              max="2"
              step="0.05"
              :value="selectedClip.volume ?? 1"
              @input="store.updateVideoClip(selectedClip.id, { volume: Number(($event.target as HTMLInputElement).value) }, '调节原声音量')"
            />
          </div>
        </template>

        <template v-else>
          <div class="trim-block">
            <div class="trim-head">
              <span>图片停留时长</span>
              <b>{{ ((selectedClip.duration_ms ?? 3000) / 1000).toFixed(1) }} 秒</b>
            </div>
            <input
              type="range"
              :min="IMAGE_MIN_MS"
              :max="IMAGE_MAX_MS"
              step="250"
              :value="selectedClip.duration_ms ?? 3000"
              @input="store.setImageDuration(selectedClip.id, Number(($event.target as HTMLInputElement).value))"
            />
          </div>
        </template>

        <div class="trim-block">
          <span class="sub-label">画面适配模式</span>
          <div class="fit-pills">
            <button
              v-for="fm in (['inherit', 'cover', 'contain'] as const)"
              :key="fm"
              type="button"
              :class="{ on: (selectedClip.fit_mode || 'inherit') === fm }"
              @click="store.updateVideoClip(selectedClip.id, { fit_mode: fm }, '修改画面适配')"
            >
              {{ fm === 'inherit' ? '跟随画布' : fm === 'cover' ? '铺满裁剪' : '完整留白' }}
            </button>
          </div>
        </div>
      </div>

      <!-- 视觉与调色 Tab -->
      <div v-else-if="clipTab === 'visual'" class="ins-group">
        <div v-if="selectedClip.media_type === 'image'" class="trim-block kb-box">
          <label class="chk">
            <input
              type="checkbox"
              :checked="!!selectedClip.ken_burns?.enabled"
              @change="store.setClipKenBurns(selectedClip.id, { enabled: ($event.target as HTMLInputElement).checked })"
            />
            <span>启用静图 Ken Burns 动态运镜</span>
          </label>
          <template v-if="selectedClip.ken_burns?.enabled">
            <div class="preset-grid">
              <button
                v-for="(label, kKey) in KEN_BURNS_LABELS"
                :key="kKey"
                type="button"
                :class="{ on: (selectedClip.ken_burns?.preset || 'zoom_in') === kKey }"
                @click="store.setClipKenBurns(selectedClip.id, { preset: kKey as TimelineKenBurnsPreset })"
              >
                {{ label }}
              </button>
            </div>
            <div class="trim-head">
              <span>运镜幅度</span>
              <b>{{ Math.round((selectedClip.ken_burns?.intensity ?? 0.15) * 100) }}%</b>
            </div>
            <input
              type="range"
              min="0.05"
              max="0.4"
              step="0.02"
              :value="selectedClip.ken_burns?.intensity ?? 0.15"
              @input="store.setClipKenBurns(selectedClip.id, { intensity: Number(($event.target as HTMLInputElement).value) })"
            />
          </template>
        </div>

        <div class="trim-block">
          <div class="trim-head">
            <span>调色滤镜预设</span>
            <button type="button" @click="resetColor">还原</button>
          </div>
          <div class="preset-grid">
            <button
              v-for="(meta, cKey) in COLOR_PRESET_LABELS"
              :key="cKey"
              type="button"
              :class="{ on: (selectedClip.color?.preset || 'none') === cKey }"
              @click="store.setClipColor(selectedClip.id, { preset: cKey as TimelineColorPreset })"
            >
              {{ meta.label }}
            </button>
          </div>
        </div>

        <div class="trim-block">
          <div class="trim-head">
            <span>亮度</span>
            <b>{{ Math.round((selectedClip.color?.brightness ?? 0) * 100) }}%</b>
          </div>
          <input
            type="range"
            min="-0.4"
            max="0.4"
            step="0.02"
            :value="selectedClip.color?.brightness ?? 0"
            @input="store.setClipColor(selectedClip.id, { brightness: Number(($event.target as HTMLInputElement).value) })"
          />
        </div>

        <div class="trim-block">
          <div class="trim-head">
            <span>对比度</span>
            <b>{{ Math.round((selectedClip.color?.contrast ?? 1) * 100) }}%</b>
          </div>
          <input
            type="range"
            min="0.5"
            max="1.8"
            step="0.05"
            :value="selectedClip.color?.contrast ?? 1"
            @input="store.setClipColor(selectedClip.id, { contrast: Number(($event.target as HTMLInputElement).value) })"
          />
        </div>

        <div class="trim-block">
          <div class="trim-head">
            <span>饱和度</span>
            <b>{{ Math.round((selectedClip.color?.saturation ?? 1) * 100) }}%</b>
          </div>
          <input
            type="range"
            min="0"
            max="2"
            step="0.05"
            :disabled="selectedClip.color?.preset === 'bw'"
            :value="selectedClip.color?.saturation ?? 1"
            @input="store.setClipColor(selectedClip.id, { saturation: Number(($event.target as HTMLInputElement).value) })"
          />
        </div>
      </div>

      <!-- 转场 Tab -->
      <div v-else class="ins-group">
        <span class="sub-label">与下一镜头（#{{ selectedPlaced.index + 2 }}）衔接转场</span>
        <div class="preset-grid">
          <button
            v-for="(label, tKey) in TRANSITION_LABELS"
            :key="tKey"
            type="button"
            :class="{ on: (selectedClip.transition_out?.type || 'none') === tKey }"
            @click="store.setClipTransition(selectedClip.id, { type: tKey as TimelineTransitionType })"
          >
            {{ label }}
          </button>
        </div>
        <div v-if="(selectedClip.transition_out?.type || 'none') !== 'none'" class="trim-block">
          <div class="trim-head">
            <span>转场时长</span>
            <b>{{ ((selectedClip.transition_out?.duration_ms ?? 500) / 1000).toFixed(2) }} 秒</b>
          </div>
          <input
            type="range"
            :min="TRANSITION_MIN_MS"
            :max="TRANSITION_MAX_MS"
            step="50"
            :value="selectedClip.transition_out?.duration_ms ?? 500"
            @input="store.setClipTransition(selectedClip.id, { duration_ms: Number(($event.target as HTMLInputElement).value) })"
          />
        </div>
        <button type="button" class="btn-line" @click="applyTransitionToAll">一键应用到所有镜头衔接</button>
      </div>

      <div class="ins-footer">
        <button type="button" @click="store.duplicateVideoClip(selectedClip.id)">⧉ 复制</button>
        <button type="button" class="danger" @click="store.removeVideoClip(selectedClip.id)">🗑 移除 (Del)</button>
      </div>
    </template>

    <!-- 5. 未选中状态：工程画布与快捷工具 -->
    <template v-else>
      <div class="ins-head">
        <h3>工程画布设置</h3>
      </div>
      <div class="ins-group">
        <div class="trim-block">
          <span class="sub-label">默认画面填充方式</span>
          <div class="fit-pills">
            <button
              v-for="fm in (['cover', 'contain'] as TimelineFitMode[])"
              :key="fm"
              type="button"
              :class="{ on: store.timeline.value.canvas.fit_mode === fm }"
              @click="store.setCanvasFitMode(fm)"
            >
              {{ fm === 'cover' ? '铺满裁剪' : '完整留白' }}
            </button>
          </div>
        </div>

        <div class="trim-block">
          <span class="sub-label">音轨与字幕快捷入口</span>
          <div class="quick-stack">
            <button type="button" @click="emit('addAudioForRole', 'bgm')">♪ 添加 BGM 配乐轨</button>
            <button type="button" @click="emit('addAudioForRole', 'voice')">🎙 添加配音轨</button>
            <button type="button" @click="emit('addAudioForRole', 'sfx')">🔊 添加音效轨</button>
            <button type="button" @click="emit('openSubtitleImport')">💬 批量导入/切分台词字幕</button>
          </div>
        </div>

        <p class="ins-tip">点击时间轴片段可精细调节入出点、倍速、倒放、定格、运镜与调色；点击视频缝隙处的「⇄」按钮可添加转场。</p>
      </div>
    </template>
  </aside>
</template>

<style scoped>
.inspector-pane {
  min-height: 0;
  overflow: auto;
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 14px;
  background: var(--ws-surface);
  border-left: 1px solid var(--ws-border);
}
.ins-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 8px;
}
.ins-head h3 {
  margin: 4px 0 0;
  font-size: 14px;
  word-break: break-word;
}
.ins-badge {
  font-size: 11px;
  color: var(--ws-primary);
  font-weight: 700;
}
.link-btn,
.ins-quick button {
  padding: 4px 8px;
  font-size: 11px;
  border-radius: 6px;
  border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft);
  color: var(--ws-primary);
  cursor: pointer;
  white-space: nowrap;
}
.ins-tabs {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 4px;
  padding: 3px;
  border-radius: 8px;
  background: var(--ws-bg-elevated);
  border: 1px solid var(--ws-border);
}
.ins-tabs button {
  padding: 5px 4px;
  font-size: 11px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--ws-text-muted);
  cursor: pointer;
}
.ins-tabs button.on {
  background: var(--ws-selected);
  color: var(--ws-primary);
  font-weight: 700;
}
.ins-tabs button:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}
.ins-group {
  display: grid;
  gap: 11px;
}
.replace-banner {
  display: grid;
  gap: 6px;
  padding: 9px 10px;
  border-radius: 9px;
  background: color-mix(in srgb, #22c55e 12%, var(--ws-bg-elevated));
  border: 1px solid color-mix(in srgb, #22c55e 45%, var(--ws-border));
}
.rb-info {
  display: grid;
  gap: 2px;
  font-size: 11px;
}
.rb-info b {
  color: #4ade80;
}
.rb-info span {
  color: var(--ws-text-muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.rb-btn {
  height: 28px;
  border: 0;
  border-radius: 7px;
  font-size: 11px;
  font-weight: 700;
  cursor: pointer;
  background: #16a34a;
  color: #fff;
}
.ins-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-size: 12px;
  color: var(--ws-text-muted);
}
.trim-block {
  display: grid;
  gap: 5px;
}
.kb-box {
  padding: 9px;
  border-radius: 9px;
  background: var(--ws-bg-elevated);
  border: 1px solid var(--ws-border);
}
.trim-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-size: 12px;
  color: var(--ws-text-muted);
}
.trim-head button {
  padding: 2px 7px;
  font-size: 11px;
  border-radius: 5px;
  border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft);
  color: var(--ws-primary);
  cursor: pointer;
}
.speed-pills {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: 4px;
}
.preset-grid {
  display: grid;
  grid-template-columns: repeat(2, 1fr);
  gap: 5px;
}
.speed-pills button,
.preset-grid button,
.fit-pills button,
.quick-stack button {
  padding: 6px 8px;
  font-size: 11px;
  border-radius: 7px;
  border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft);
  color: var(--ws-text-muted);
  cursor: pointer;
}
.speed-pills button.on,
.preset-grid button.on,
.fit-pills button.on {
  background: var(--ws-selected);
  border-color: var(--ws-primary);
  color: var(--ws-primary);
  font-weight: 700;
}
.quick-stack {
  display: grid;
  gap: 6px;
}
.quick-stack button {
  text-align: left;
  color: var(--ws-text);
}
.quick-stack button:hover {
  border-color: var(--ws-primary);
  color: var(--ws-primary);
}
.btn-line {
  padding: 6px 10px;
  font-size: 11px;
  border-radius: 7px;
  border: 1px solid var(--ws-border);
  background: var(--ws-bg-elevated);
  color: var(--ws-text-muted);
  cursor: pointer;
}
.chk {
  display: flex;
  align-items: center;
  gap: 7px;
  font-size: 12px;
  color: var(--ws-text-muted);
  cursor: pointer;
}
.sub-label {
  font-size: 12px;
  color: var(--ws-text-muted);
}
.fit-pills {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(72px, 1fr));
  gap: 5px;
}
.sub-edit-area {
  width: 100%;
  box-sizing: border-box;
  padding: 8px 10px;
  font: inherit;
  font-size: 12px;
  color: var(--ws-text);
  background: var(--ws-bg-elevated);
  border: 1px solid var(--ws-border);
  border-radius: 8px;
  resize: vertical;
}
.color-pick-row {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 8px;
}
.color-pick-row label {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 11px;
  color: var(--ws-text-muted);
  padding: 4px 8px;
  border-radius: 7px;
  background: var(--ws-bg-elevated);
  border: 1px solid var(--ws-border);
}
.color-pick-row input[type='color'] {
  width: 24px;
  height: 20px;
  border: 0;
  padding: 0;
  background: transparent;
  cursor: pointer;
}
.hint-txt,
.ins-tip {
  margin: 0;
  font-size: 11px;
  line-height: 1.5;
  color: var(--ws-text-subtle);
}
.ins-footer {
  margin-top: auto;
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 8px;
  padding-top: 6px;
}
.ins-footer.single {
  grid-template-columns: 1fr;
}
.ins-footer button {
  height: 32px;
  font-size: 12px;
  border-radius: 8px;
  border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft);
  color: var(--ws-text);
  cursor: pointer;
}
.ins-footer button.danger {
  color: var(--ws-danger);
}
@media (max-width: 960px) {
  .inspector-pane {
    max-height: 230px;
    border-left: 0;
    border-top: 1px solid var(--ws-border);
  }
}
</style>
