<script setup lang="ts">
// 内容节点：上传图片/视频/音频 / 素材库任意媒体 / 生成产物（run_output）。
// 媒体自适应完整显示（object-fit: contain），视频/音频可播放；点击画布区域打开大图预览。
// 尺寸策略（m04312-1 自适应）：加载后按媒体原始宽高比自适应节点宽度（默认 200px，
// 窄图变窄、横图变宽、竖图加高），高度不再定死 132px 而由比例决定；
// 手动拖拽（NodeResizer）写入 payload.width/height 后以手动尺寸优先，重载不再回弹。
import { computed, inject, onUnmounted, ref, watch } from 'vue'
import { Handle, Position } from '@vue-flow/core'
import { NodeResizer } from '@vue-flow/node-resizer'
import { resourceApi } from '@/api/modules'
import { useCanvasMedia } from './useCanvasMedia'
import ImageEditor from '@/v2/components/ImageEditor.vue'
import MediaViewer from '@/v2/components/MediaViewer.vue'
import type { ResourceItem } from '@/v2/features/assets/model'
import type { TaskOutput } from '@/v2/features/tasks/model'
import ShotTools from './ShotTools.vue'
import AutoSizeButton from './AutoSizeButton.vue'
import { useNodeSize } from './useNodeSize'
import { CANVAS_API_KEY, type CanvasNodeData } from './context'
import { assetKindIcon } from './global-assets/useGlobalAssetStore'
import { useAssistantContextStore } from '@/v2/stores/assistantContext'
import { confirmDialog } from '@/v2/composables/useFeedback'

const props = defineProps<{ id: string; data: CanvasNodeData; selected?: boolean }>()
const api = inject(CANVAS_API_KEY)!
const assistantCtx = useAssistantContextStore()
const { sizeStyle, onResizing, onResizeEnd, restoreAutoSize } = useNodeSize(props, api)

const payload = computed(() => (props.data.canvas?.payload ?? {}) as Record<string, any>)
const resourceId = computed(() => payload.value.resource_id ?? null)
const source = computed(() => String(payload.value.source || 'uploads'))
const isOutput = computed(() => source.value === 'run_output')
const SOURCE_LABEL: Record<string, string> = { uploads: '上传', library: '素材库', run_output: '产物' }

const { mediaType, mediaUrl, thumb, mediaLoading, videoLoading, videoActive, mediaError, broken,
  retryMedia: reloadMedia, ensureFullImage, releaseFullImage, activateVideo, deactivateVideo, onMediaError } = useCanvasMedia(resourceId)
const isImage = computed(() => mediaType.value === 'image')
const isVideo = computed(() => mediaType.value === 'video')
const isAudio = computed(() => mediaType.value === 'audio')

// The card takes its natural height from the actual header, preview and footer.
const natural = ref<{ w: number; h: number } | null>(null)
const contentStyle = computed(() => {
  const dims = natural.value
  if (!dims || isAudio.value) return sizeStyle.value
  const ratio = dims.w / dims.h
  const width = Math.round(Math.min(320, Math.max(140, 170 * ratio + 16)))
  return {
    width: sizeStyle.value.width ?? `${width}px`,
    height: sizeStyle.value.height,
    '--media-ratio': String(ratio),
  }
})

function onMediaLoad(ev: Event) {
  const el = ev.target as (HTMLImageElement | HTMLVideoElement) | null
  if (!el) return
  const w = (el as HTMLImageElement).naturalWidth || (el as HTMLVideoElement).videoWidth
  const h = (el as HTMLImageElement).naturalHeight || (el as HTMLVideoElement).videoHeight
  if (w > 0 && h > 0) natural.value = { w, h }
}

async function retryMedia() {
  natural.value = null
  zoom.value = 1
  pan.value = { x: 0, y: 0 }
  await reloadMedia()
}

watch(resourceId, () => { natural.value = null })
onUnmounted(onPanEnd)

const previewOpen = ref(false)
function openPreview() {
  if (resourceId.value == null || previewOpen.value) return
  if (isVideo.value) void activateVideo()
  else void ensureFullImage()
  previewOpen.value = true
}
watch(previewOpen, (open) => {
  if (!open && isImage.value) releaseFullImage()
})

/* ── 媒体内缩放/平移（m04506-①）：滚轮缩放 + 左键拖移；双击仍开预览灯箱 ── */
const zoom = ref(1)
const pan = ref({ x: 0, y: 0 })
const panDrag = ref(false)
let panStart = { mx: 0, my: 0, x: 0, y: 0 }

function onMediaWheel(ev: WheelEvent) {
  if (isAudio.value || broken.value) return
  ev.preventDefault()
  const delta = ev.deltaY > 0 ? 0.9 : 1.1
  zoom.value = Math.min(6, Math.max(1, zoom.value * delta))
  if (zoom.value <= 1.001) pan.value = { x: 0, y: 0 }
}

function onPanStart(ev: MouseEvent) {
  if (!isImage.value || zoom.value <= 1.001) return
  panDrag.value = true
  panStart = { mx: ev.clientX, my: ev.clientY, x: pan.value.x, y: pan.value.y }
  window.addEventListener('mousemove', onPanMove)
  window.addEventListener('mouseup', onPanEnd)
  window.addEventListener('mouseleave', onPanEnd)
}

function onPanMove(ev: MouseEvent) {
  if (!panDrag.value) return
  pan.value = { x: panStart.x + (ev.clientX - panStart.mx), y: panStart.y + (ev.clientY - panStart.my) }
}

function onPanEnd() {
  panDrag.value = false
  window.removeEventListener('mousemove', onPanMove)
  window.removeEventListener('mouseup', onPanEnd)
  window.removeEventListener('mouseleave', onPanEnd)
}

watch([resourceId, natural], () => { zoom.value = 1; pan.value = { x: 0, y: 0 } })

function resetZoomPan() {
  zoom.value = 1
  pan.value = { x: 0, y: 0 }
}

/* ── 编辑按钮（m04506-①②）：图片→ImageEditor；视频→MediaViewer（trim/截帧） ── */
const showImageEditor = ref(false)
const editorResource = ref<ResourceItem | null>(null)
const showMediaViewer = ref(false)
const viewerOutput = ref<TaskOutput | null>(null)

async function openImageEditor() {
  if (resourceId.value == null) return
  try {
    const detail = await resourceApi.get(resourceId.value)
    editorResource.value = detail as unknown as ResourceItem
  } catch {
    editorResource.value = {
      id: resourceId.value,
      owner_id: null,
      folder_id: null,
      media_type: 'image',
      direction: '',
      filename: `resource_${resourceId.value}`,
      mime: 'image/*',
      size: 0,
      width: natural.value?.w ?? null,
      height: natural.value?.h ?? null,
      duration: null,
      created_at: '',
    } as unknown as ResourceItem
  }
  showImageEditor.value = true
}

function onEditedSaved(saved: ResourceItem) {
  showImageEditor.value = false
  // 编辑产出为新资源：更新指向编辑后的文件，natural 重算（watch resourceId 会重置视口）
  api.updatePayload(props.id, { resource_id: saved.id, media_type: saved.media_type || 'image' }, { silent: false })
}

/** 首帧/尾帧图：点击 → api.extractFirstFrame / api.extractTailFrame（主视图实现 POST + 乐观插入）。 */
const firstRunning = ref(false)
const tailRunning = ref(false)

function onEdgeFrame(kind: 'first' | 'tail') {
  const flag = kind === 'first' ? firstRunning : tailRunning
  if (flag.value) return
  flag.value = true
  try {
    const r = (kind === 'first' ? api.extractFirstFrame(props.id) : api.extractTailFrame(props.id)) as unknown as Promise<unknown> | void
    if (r && typeof (r as Promise<unknown>).finally === 'function') (r as Promise<unknown>).finally(() => { flag.value = false })
    else flag.value = false
  } catch {
    flag.value = false
  }
}

function openVideoViewer() {
  if (resourceId.value == null) return
  viewerOutput.value = {
    id: resourceId.value,
    filename: payload.value.title || `resource_${resourceId.value}`,
    media_type: mediaType.value as 'image' | 'video' | 'audio' | 'text',
    mime: isVideo.value ? 'video/*' : isAudio.value ? 'audio/*' : 'image/*',
    width: natural.value?.w ?? null,
  } as unknown as TaskOutput
  showMediaViewer.value = true
}

const selectionRank = computed(() => api.selectionRank(props.id))
const timelineRanks = computed(() => api.timelineRanks(props.id))
const globalAssetSync = computed(() => api.getGlobalAssetSync(payload.value))
const timelineBadgeLabel = computed(() => {
  const ranks = timelineRanks.value
  if (!ranks.length) return ''
  const videoRanks = ranks.filter((r) => r > 0)
  return videoRanks.length ? `#${videoRanks.join(',')}` : '音轨'
})
const isConnectSource = computed(() => api.connectSourceId === props.id)
const isConnectTarget = computed(() => !!api.connectSourceId && api.connectSourceId !== props.id)

function attachToAssistant() {
  if (resourceId.value == null || (!isImage.value && !isVideo.value)) return
  const label = String(payload.value.title || payload.value.filename || (isVideo.value ? `视频 #${resourceId.value}` : `图片 #${resourceId.value}`))
  assistantCtx.addAttachment({
    id: Number(resourceId.value),
    filename: label,
    mediaType: isVideo.value ? 'video' : 'image',
  })
}

async function handleRemove() {
  if (isOutput.value) {
    const ok = await confirmDialog({
      title: '删除产物节点',
      message: '是否要删除该产物节点？',
      confirmText: '删除',
      tone: 'danger',
    })
    if (!ok) return
  }
  api.removeNode(props.id)
}
</script>

<template>
  <div class="content-node" :class="{ generated: isOutput, selected, 'connect-src': isConnectSource, 'connect-dst': isConnectTarget, 'fixed-height': sizeStyle.height }" :style="contentStyle">
    <span v-if="selectionRank != null" class="order-badge" :title="`合并顺序 #${selectionRank}`">{{ selectionRank }}</span>
    <NodeResizer v-if="!api.readOnly" :node-id="id" :min-width="140" :min-height="90" :is-visible="selected" :auto-scale="false" handle-class-name="fc-resize-handle" line-class-name="fc-resize-line" @resize="onResizing" @resize-end="onResizeEnd" />
    <div class="head">
      <div class="head-chips">
        <span class="chip" :class="source">{{ SOURCE_LABEL[source] || source }}<i v-if="mediaType !== 'video' && mediaType !== 'image'">·{{ mediaType }}</i></span>
        <button
          v-if="globalAssetSync"
          type="button"
          class="ga-badge"
          :class="{ deleted: globalAssetSync.isDeleted }"
          :title="globalAssetSync.isDeleted ? '全站资产已归档删除（当前画面保留不受影响）' : '全站共享资产，点击打开详情'"
          @click.stop="api.openGlobalAssetDetail(globalAssetSync.assetId)"
        >
          {{ assetKindIcon(globalAssetSync.kind) }} {{ globalAssetSync.name }}<template v-if="globalAssetSync.variantName">·{{ globalAssetSync.variantName }}</template>
        </button>
        <button
          v-if="globalAssetSync?.hasUpdate && !api.readOnly"
          type="button"
          class="ga-sync-badge"
          title="全站资产主图已更新，点击无损同步为新版主图"
          @click.stop="api.syncNodeGlobalAsset(id)"
        >
          ✨ 有新版主图
        </button>
        <button
          v-if="timelineBadgeLabel"
          type="button"
          class="tl-badge"
          title="已加入剪辑时间轴，点击跳转定位"
          @click.stop="api.locateTimelineClipByNode(id)"
        >
          🎬 {{ timelineBadgeLabel }}
        </button>
      </div>
      <AutoSizeButton v-if="!api.readOnly && selected && (sizeStyle.width || sizeStyle.height)" @reset="restoreAutoSize" />
      <button v-if="!api.readOnly" class="del" title="删除节点" @click.stop="handleRemove">✕</button>
    </div>
    <div
      class="media"
      :class="mediaType"
      @dblclick.stop="!api.readOnly && openPreview()"
      @wheel="onMediaWheel"
      :title="resourceId != null ? '双击预览 · 滚轮缩放 · 缩放后可拖移' : ''"
    >
      <!-- 图片：滚轮缩放 + 拖移（m04506-①），双击放大预览 -->
      <img
        v-if="isImage && thumb && !broken"
        :src="thumb"
        alt=""
        loading="lazy"
        draggable="false"
        :style="{ transform: `translate(${pan.x}px, ${pan.y}px) scale(${zoom})`, cursor: zoom > 1 ? (panDrag ? 'grabbing' : 'grab') : 'zoom-in' }"
        @mousedown.prevent.stop="onPanStart"
        @click.stop="zoom <= 1.001 && openPreview()"
        @load="onMediaLoad"
        @error="onMediaError"
      />
      <!-- 视频：默认封面缩略图，点击按需加载并单实例内联播放 -->
      <template v-else-if="isVideo && resourceId != null && !broken">
        <template v-if="videoActive && mediaUrl">
          <video
            :src="mediaUrl"
            controls
            autoplay
            playsinline
            class="inline-video"
            @loadeddata="onMediaLoad"
            @error="onMediaError"
            @click.stop
            @dblclick.stop
          />
          <button type="button" class="video-stop" title="收起播放器释放内存" @click.stop="deactivateVideo">✕ 收起</button>
        </template>
        <div v-else class="video-poster-wrap" @click.stop="activateVideo()">
          <img
            v-if="thumb"
            :src="thumb"
            alt=""
            loading="lazy"
            draggable="false"
            class="video-poster"
            @load="onMediaLoad"
          />
          <span v-else class="ph">🎬 视频</span>
          <button
            type="button"
            class="play-overlay"
            :disabled="videoLoading"
            title="点击加载并播放视频"
            @click.stop="activateVideo()"
          >
            {{ videoLoading ? '⏳ 加载中…' : '▶' }}
          </button>
        </div>
      </template>
      <!-- 音频：可播放 -->
      <template v-else-if="isAudio && resourceId != null && !broken">
        <audio v-if="mediaUrl" :src="mediaUrl" controls class="inline-audio" @error="onMediaError" @click.stop @dblclick.stop />
        <span v-else class="ph">♪ 音频</span>
      </template>
      <span v-else class="ph">{{ mediaError || (mediaLoading ? '媒体加载中…' : resourceId == null ? '请选择素材' : '暂不支持预览该类型') }}</span>
      <button v-if="broken" type="button" class="retry" title="重新加载媒体" @click.stop="retryMedia">⟳ 重试</button>
      <span v-if="zoom > 1.001" class="zoom-badge">{{ Math.round(zoom * 100) }}% <button type="button" @mousedown.stop @click.stop="resetZoomPan">还原</button></span>
      <span v-if="previewOpen" class="lightbox" @click.stop="previewOpen = false"
        @touchend.self.stop.prevent="previewOpen = false">
        <span v-if="mediaLoading" class="ph">媒体加载中…</span>
        <span v-else-if="broken" class="ph">{{ mediaError }}</span>
        <img v-else-if="isImage && thumb" :src="thumb" alt="" @error="onMediaError"
          @touchend.stop.prevent="previewOpen = false" />
        <video v-else-if="isVideo && mediaUrl" :src="mediaUrl" controls autoplay playsinline @error="onMediaError" />
        <audio v-else-if="isAudio && mediaUrl" :src="mediaUrl" controls autoplay @error="onMediaError" />
        <span v-else class="ph">暂不支持预览该类型</span>
      </span>
    </div>
    <ShotTools v-if="!api.readOnly && resourceId && (isImage || isVideo)" :key="resourceId"
      :node-id="id" :resource-id="Number(resourceId)" :video="isVideo" />
    <div class="foot">
      <span class="rid">res #{{ resourceId ?? '—' }}</span>
      <span class="title" :title="payload.title">{{ payload.title || '' }}</span>
      <button
        v-if="!api.readOnly && resourceId != null && (isImage || isVideo)"
        class="edit"
        :title="isImage ? '编辑图片（画板/旋转/裁剪/缩放）' : '编辑视频（裁剪/截帧）'"
        @click.stop="isImage ? openImageEditor() : openVideoViewer()"
      >✎ 编辑</button>
      <button v-if="!api.readOnly && resourceId != null" class="edit relink" title="重选素材" @click.stop="api.openAssetPicker(id)">重选</button>
      <button v-if="!api.readOnly && isVideo && resourceId != null" class="edit tail" :disabled="firstRunning" title="截取视频第一帧为新图片节点" @click.stop="onEdgeFrame('first')">
        {{ firstRunning ? '⏳ 首帧' : '⇤ 首帧' }}
      </button>
      <button v-if="!api.readOnly && isVideo && resourceId != null" class="edit tail" :disabled="tailRunning" title="截取视频最后一帧为新图片节点" @click.stop="onEdgeFrame('tail')">
        {{ tailRunning ? '⏳ 尾帧' : '⇥ 尾帧' }}
      </button>
      <button v-if="resourceId != null" class="edit" title="刷新产物：重新拉取该素材（产物显示过期时用）" @click.stop="retryMedia">⟳ 刷新</button>
      <button
        v-if="!api.readOnly && isImage && resourceId != null"
        class="edit ga-save"
        title="存入全站角色库或场景道具库"
        @click.stop="api.openCaptureGlobalAsset(Number(resourceId), String(payload.prompt || payload.title || ''))"
      >🏛 存入库</button>
      <button
        v-if="resourceId != null && (isImage || isVideo)"
        class="edit iris-add"
        title="将此图片/视频添加到小映 AI 助手附件"
        @click.stop="attachToAssistant"
      >✦ 小映</button>
    </div>
    <Handle id="in" type="target" :position="Position.Left" />
    <Handle id="out" type="source" :position="Position.Right" />
  </div>
  <ImageEditor v-if="showImageEditor" :open="showImageEditor" :resource="editorResource" @close="showImageEditor = false" @saved="onEditedSaved" />
  <MediaViewer v-if="showMediaViewer" :open="showMediaViewer" :output="viewerOutput" :outputs="[]" @close="showMediaViewer = false" />
</template>

<style scoped>
.content-node {
  display: flex;
  flex-direction: column;
  contain: layout style;
  box-sizing: border-box;
  width: 200px;
  min-width: 140px;
  min-height: 90px;
  background: var(--ws-surface);
  border: 1px solid var(--ws-border);
  border-radius: 12px;
  font-size: 12px;
  transition: border-color 0.12s ease, box-shadow 0.12s ease;
}
.content-node:hover {
  border-color: var(--ws-border-strong);
}
.content-node.generated {
  border-color: color-mix(in srgb, var(--ws-primary) 42%, var(--ws-border));
}
.head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 7px 9px 0;
  gap: 4px;
}
.head-chips {
  display: flex;
  align-items: center;
  gap: 4px;
  min-width: 0;
  flex-wrap: wrap;
}
.tl-badge {
  padding: 1px 6px;
  font-size: 10px;
  font-weight: 700;
  border-radius: 999px;
  border: 1px solid color-mix(in srgb, var(--ws-primary) 48%, transparent);
  background: color-mix(in srgb, var(--ws-primary) 18%, transparent);
  color: var(--ws-primary);
  cursor: pointer;
}
.tl-badge:hover {
  background: var(--ws-primary);
  color: var(--ws-on-primary);
}
.ga-badge {
  max-width: 120px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  padding: 1px 6px;
  font-size: 10px;
  font-weight: 600;
  border-radius: 999px;
  border: 1px solid color-mix(in srgb, #a78bfa 45%, transparent);
  background: color-mix(in srgb, #a78bfa 16%, transparent);
  color: #dcd0ff;
  cursor: pointer;
}
.ga-badge.deleted {
  opacity: 0.7;
  border-style: dashed;
}
.ga-sync-badge {
  padding: 1px 6px;
  font-size: 10px;
  font-weight: 700;
  border-radius: 999px;
  border: 1px solid color-mix(in srgb, #fbbf24 55%, transparent);
  background: color-mix(in srgb, #fbbf24 22%, transparent);
  color: #fde68a;
  cursor: pointer;
}
.ga-sync-badge:hover {
  background: #f59e0b;
  color: #111827;
}
.chip {
  padding: 2px 8px;
  color: var(--ws-text-muted);
  font-size: 10px;
  font-weight: 700;
  letter-spacing: 0.06em;
  background: var(--ws-surface-soft);
  border: 1px solid var(--ws-border);
  border-radius: 999px;
}
.chip i {
  margin-left: 5px;
  font-style: normal;
  color: var(--ws-text-subtle);
}
.chip.run_output {
  color: var(--ws-on-primary);
  background: color-mix(in srgb, var(--ws-primary) 26%, transparent);
  border-color: transparent;
}
.del {
  display: grid;
  place-items: center;
  width: 20px;
  height: 20px;
  color: var(--ws-text-subtle);
  font-size: 11px;
  cursor: pointer;
  background: transparent;
  border: 0;
  border-radius: 6px;
  opacity: 0;
  transition: opacity 0.12s ease;
}
.content-node:hover .del,
.content-node.selected .del {
  opacity: 1;
}
@media (hover: none) and (pointer: coarse) {
  .del {
    opacity: 1;
    width: 28px;
    height: 28px;
  }
}
.order-badge {
  position: absolute;
  top: -8px;
  left: -8px;
  z-index: 5;
  min-width: 22px;
  height: 22px;
  padding: 0 6px;
  display: grid;
  place-items: center;
  border-radius: 999px;
  background: var(--ws-primary);
  color: var(--ws-on-primary);
  font-size: 11px;
  font-weight: 800;
  box-shadow: 0 2px 8px rgba(0, 0, 0, 0.4);
}
.content-node.connect-src {
  outline: 2px solid var(--ws-primary);
  outline-offset: 2px;
}
.content-node.connect-dst {
  outline: 1.5px dashed color-mix(in srgb, var(--ws-primary) 70%, transparent);
  outline-offset: 2px;
}
.del:hover {
  color: var(--ws-text);
  background: var(--ws-surface-soft);
}
/* 自动模式采用素材比例，固定高度时媒体区占满标题和工具栏之间的空间。 */
.media {
  position: relative;
  display: grid;
  grid-template: minmax(0, 1fr) / minmax(0, 1fr);
  place-items: center;
  min-height: 0;
  margin: 7px;
  overflow: hidden;
  background: var(--ws-bg-elevated);
  border-radius: 8px;
  height: auto;
  aspect-ratio: var(--media-ratio, 184 / 132);
  max-height: 300px;
}
.content-node.fixed-height .media {
  flex: 1 1 0;
  height: auto;
  max-height: none;
  aspect-ratio: auto;
}
.zoom-badge {
  position: absolute;
  right: 6px;
  bottom: 6px;
  z-index: 8;
  display: flex;
  align-items: center;
  gap: 5px;
  padding: 2px 7px;
  color: var(--ws-text-muted);
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 10px;
  pointer-events: auto;
  background: rgba(19, 22, 24, 0.82);
  border: 1px solid var(--ws-border);
  border-radius: 999px;
}
.zoom-badge button {
  padding: 0 5px;
  color: var(--ws-primary);
  font-size: 10px;
  cursor: pointer;
  background: transparent;
  border: 0;
}
.zoom-badge button:hover {
  text-decoration: underline;
}
.media.audio {
  aspect-ratio: auto;
  height: 72px;
}
/* NodeResizer 视觉（m04312-2）：选中态显示四角手柄与边框线，薄荷绿主题。
   m05309-3 错位修复：手柄/边线 absolute 定位以 .vue-flow__node wrapper 为基准，
   组件根节点自身不得设 position:relative（否则基准分裂、手柄悬空）。 */
.content-node :deep(.vue-flow__resize-control.handle) {
  width: 9px;
  height: 9px;
  background: var(--ws-primary);
  border: 1.5px solid var(--ws-surface);
  border-radius: 2px;
}
.content-node :deep(.vue-flow__resize-control.line) {
  border-color: color-mix(in srgb, var(--ws-primary) 55%, transparent);
}
/* 媒体自适应完整显示（不裁切）：object-fit contain + 居中 */
.media img {
  width: 100%;
  height: 100%;
  object-fit: contain;
  cursor: zoom-in;
}
.media .video-poster {
  cursor: pointer;
}
.video-poster-wrap {
  position: relative;
  width: 100%;
  height: 100%;
  display: grid;
  place-items: center;
  cursor: pointer;
}
.play-overlay {
  position: absolute;
  z-index: 3;
  min-width: 42px;
  height: 42px;
  padding: 0 12px;
  display: grid;
  place-items: center;
  border-radius: 999px;
  border: 1px solid rgba(255, 255, 255, 0.28);
  background: rgba(15, 18, 22, 0.78);
  color: #fff;
  font-size: 14px;
  cursor: pointer;
  transition: transform 0.12s ease, background 0.12s ease;
}
.video-poster-wrap:hover .play-overlay {
  transform: scale(1.08);
  background: var(--ws-primary);
  color: var(--ws-on-primary);
  border-color: transparent;
}
.video-stop {
  position: absolute;
  top: 6px;
  right: 6px;
  z-index: 6;
  padding: 2px 7px;
  font-size: 10px;
  color: #fff;
  background: rgba(15, 18, 22, 0.78);
  border: 1px solid rgba(255, 255, 255, 0.22);
  border-radius: 6px;
  cursor: pointer;
}
.media .inline-video {
  width: 100%;
  height: 100%;
  object-fit: contain;
  background: #000;
}
.media .inline-audio {
  width: calc(100% - 12px);
}
.ph {
  color: var(--ws-text-subtle);
  font-size: 11px;
}
.retry {
  position: absolute;
  left: 50%;
  top: 50%;
  z-index: 6;
  transform: translate(-50%, -50%);
  padding: 3px 10px;
  color: var(--ws-primary);
  font-size: 11px;
  cursor: pointer;
  background: var(--ws-surface-strong);
  border: 1px solid var(--ws-border-strong);
  border-radius: 999px;
}
.retry:hover {
  border-color: color-mix(in srgb, var(--ws-primary) 55%, var(--ws-border-strong));
}
/* 双击预览灯箱（画布内轻量预览，Escape/点击关闭） */
.lightbox {
  position: absolute;
  inset: -120px;
  z-index: 60;
  display: grid;
  place-items: center;
  cursor: zoom-out;
  background: rgba(0, 0, 0, 0.72);
  border-radius: 14px;
}
.lightbox img,
.lightbox video {
  max-width: 900px;
  max-height: 640px;
  width: 72vw;
  height: auto;
  object-fit: contain;
  background: #000;
  border-radius: 10px;
}
.foot {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  padding: 0 9px 7px;
}
.edit {
  flex-shrink: 0;
  padding: 2px 7px;
  color: var(--ws-text-muted);
  font-size: 10px;
  cursor: pointer;
  background: var(--ws-surface-soft);
  border: 1px solid var(--ws-border);
  border-radius: 6px;
  opacity: 0;
  transition: opacity 0.12s ease;
}
.edit:hover {
  color: var(--ws-primary);
  border-color: color-mix(in srgb, var(--ws-primary) 40%, var(--ws-border));
}
.edit.relink {
  color: var(--ws-primary);
}
.edit.tail {
  color: var(--ws-primary);
}
.edit.tail:disabled {
  cursor: default;
  opacity: 0.55;
}
.content-node:hover .edit {
  opacity: 1;
}
.rid {
  color: var(--ws-text-subtle);
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 10px;
}
.title {
  min-width: 0;
  flex: 1;
  overflow: hidden;
  color: var(--ws-text-muted);
  font-size: 10px;
  text-overflow: ellipsis;
  white-space: nowrap;
}
</style>
