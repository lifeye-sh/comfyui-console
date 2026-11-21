<script setup lang="ts">
// 内容节点：上传图片/视频/音频 / 素材库任意媒体 / 生成产物（run_output）。
// 媒体自适应完整显示（object-fit: contain），视频/音频可播放；点击画布区域打开大图预览。
// 尺寸策略（m04312-1 自适应）：加载后按媒体原始宽高比自适应节点宽度（默认 200px，
// 窄图变窄、横图变宽、竖图加高），高度不再定死 132px 而由比例决定；
// 手动拖拽（NodeResizer）写入 payload.width/height 后以手动尺寸优先，重载不再回弹。
import { computed, inject, onUnmounted, ref, watch } from 'vue'
import { Handle, Position, useVueFlow } from '@vue-flow/core'
import { NodeResizer } from '@vue-flow/node-resizer'
import { resourceApi } from '@/api/modules'
import { getAccessToken } from '@/api/client'
import ImageEditor from '@/v2/components/ImageEditor.vue'
import MediaViewer from '@/v2/components/MediaViewer.vue'
import type { ResourceItem } from '@/v2/features/assets/model'
import type { TaskOutput } from '@/v2/features/tasks/model'
import { CANVAS_API_KEY, type CanvasNodeData } from './context'

const props = defineProps<{ id: string; data: CanvasNodeData; selected?: boolean }>()
const api = inject(CANVAS_API_KEY)!
const { findNode } = useVueFlow()

const payload = computed(() => (props.data.canvas?.payload ?? {}) as Record<string, any>)
const resourceId = computed(() => payload.value.resource_id ?? null)
const source = String(payload.value.source || 'uploads')
const isOutput = source === 'run_output'
const SOURCE_LABEL: Record<string, string> = { uploads: '上传', library: '素材库', run_output: '产物' }

const broken = ref(false)
const thumb = computed(() => (resourceId.value ? resourceApi.thumbUrl(resourceId.value) : ''))
/** media_type 优先 payload，缺省按产物/缩略图可加载推断为图片 */
const mediaType = computed<string>(() => String(payload.value.media_type || (isOutput ? 'video' : 'image')))
const isImage = computed(() => mediaType.value === 'image')
const isVideo = computed(() => mediaType.value === 'video')
const isAudio = computed(() => mediaType.value === 'audio')

/* ── 自适应尺寸（m04312-1）：按媒体固有宽高比推导节点宽度/媒体区高度 ──
   手动尺寸 payload.width/height 存在时以手动优先（拖拽调过就不再自动改）。
   推导：mediaW = clamp(高度基准 150 × 媒体宽高比, 140..320)；竖图 mediaH 更高（≤300）。 */
const natural = ref<{ w: number; h: number } | null>(null)
const manualSize = computed(() => {
  const w = Number(payload.value.width) || 0
  const h = Number(payload.value.height) || 0
  return w > 0 || h > 0 ? { w, h } : null
})
const autoMedia = computed(() => {
  const n = natural.value
  if (!n || isAudio.value) return null
  const ratio = n.w > 0 && n.h > 0 ? n.w / n.h : 1
  // 高度目标：横幅媒体高 ~170；竖图在保持比例下放大但不超过 300
  let h = 170
  if (ratio < 1) h = Math.min(300, Math.max(170, 170 / Math.min(ratio, 1)))
  const w = Math.round(Math.min(320, Math.max(140, h * ratio)))
  return { w, h: Math.round(h) }
})
const mediaStyle = computed(() => {
  if (manualSize.value) {
    const mw = manualSize.value.w - 18 // 内容区 = 节点宽 - 左右边距
    const mh = manualSize.value.h > 90 ? manualSize.value.h - 90 : undefined // 高度 - 头/底行
    return { width: `${mw}px`, ...(mh ? { height: `${mh}px` } : {}) } as Record<string, string>
  }
  const a = autoMedia.value
  if (!a) return null
  return { width: `${a.w - 18}px`, height: `${a.h}px` }
})

/** 节点根宽度跟随媒体（m04936-2）：autoMedia/手动尺寸直接驱动 .content-node 宽，
 *  竖图媒体区和节点框同步变窄/变高，不再出现节点框比媒体区宽的黑边。 */
const nodeWidth = computed(() => {
  if (isAudio.value) return null
  const w = manualSize.value?.w || autoMedia.value?.w || 0
  return w >= MIN_W ? `${Math.round(w)}px` : null
})

/* 手柄错位根治（m06814-2）：.vue-flow__node wrapper 的 inline 尺寸只有通过
 * style 属性 / dimensions change 才会更新（applyChanges 只处理 select/position/
 * dimensions/remove 四类 change，对组件内部 autoMedia 的宽度变化永远无感）。
 * 组件根在这里自算宽度后，把结果直接写回 wrapper（node.style + dimensions），
 * 让 resizer 手柄的 absolute 基准与内容框始终一致；manualSize 优先、autoMedia 兜底。 */
const autoNodeSize = computed(() => {
  if (isAudio.value) return null
  const w = manualSize.value?.w || autoMedia.value?.w || 0
  if (w < MIN_W) return null
  const h = manualSize.value?.h || (autoMedia.value ? autoMedia.value.h + 90 : 0) // +90 = head/foot 行
  return { w: Math.round(w), h: Math.round(h) }
})
watch(autoNodeSize, (size) => {
  const n: any = findNode(props.id)
  if (!n || !size) return
  if ((n.dimensions?.width || 0) === size.w && (n.dimensions?.height || 0) === size.h) return
  n.dimensions = { ...(n.dimensions || {}), width: size.w, height: size.h }
  n.style = { ...(n.style || {}), width: `${size.w}px`, height: `${size.h}px` }
}, { flush: 'post' })

function onMediaLoad(ev: Event) {
  const el = ev.target as (HTMLImageElement | HTMLVideoElement) | null
  if (!el) return
  const w = (el as HTMLImageElement).naturalWidth || (el as HTMLVideoElement).videoWidth
  const h = (el as HTMLImageElement).naturalHeight || (el as HTMLVideoElement).videoHeight
  if (w > 0 && h > 0) natural.value = { w, h }
}

/* ── 视频/音频：认证 blob URL（file 端点需 Authorization） ── */
const mediaUrl = ref('')
const mediaLoading = ref(false)
let mediaAbort: AbortController | null = null

/* ── 手动调整大小（m04312-2）：NodeResizer 拖拽 → payload.width/height 持久化 ── */
const MIN_W = 140
const MIN_H = 90

/** 选中态（m05309-3）：手柄只挂选中节点（is-visible="selected"），消除"每个节点都浮着手柄"的错位观感。 */
const selected = computed(() => props.selected !== false)

/** 拖拽过程实时跟随（m05309-3 错位主修）：resizer 发出的 dimensions 变化带 updateStyle，
 *  vue-flow 会把它写进 node.style → wrapper inline width/height 与手柄基准同步，手柄不再悬空。 */
function onResizing(ev: { params?: { node?: { id?: string }; width?: number; height?: number } }) {
  const w = Math.round(Number(ev?.params?.width) || 0)
  const h = Math.round(Number(ev?.params?.height) || 0)
  const n: any = findNode(props.id)
  if (!n || !w || !h) return
  n.dimensions = { ...(n.dimensions || {}), width: w, height: h }
  n.style = { ...(n.style || {}), width: `${w}px`, height: `${h}px` }
}

function onResizeEnd(ev: { params?: { width?: number; height?: number } }) {
  const w = Math.round(Number(ev?.params?.width) || 0)
  const h = Math.round(Number(ev?.params?.height) || 0)
  if (w >= MIN_W || h >= MIN_H) {
    const n: any = findNode(props.id)
    if (n) { // 拖拽期间仅改了 style；结束时把真实尺寸写进 payload 才会持久化
      n.width = w || n.width
      n.height = h || n.height
    }
    api.updatePayload(props.id, { width: w || undefined, height: h || undefined }, { silent: false })
  }
}

async function loadMediaUrl() {
  if (!isVideo.value && !isAudio.value) { mediaUrl.value = ''; return }
  if (!resourceId.value || broken.value) { mediaUrl.value = ''; return }
  if (mediaUrl.value) return // 已加载
  mediaLoading.value = true
  mediaAbort?.abort()
  mediaAbort = new AbortController()
  try {
    const res = await fetch(resourceApi.fileUrl(resourceId.value), {
      headers: { Authorization: `Bearer ${getAccessToken() || ''}` },
      signal: mediaAbort.signal,
    })
    if (!res.ok) throw new Error(String(res.status))
    mediaUrl.value = URL.createObjectURL(await res.blob())
  } catch (e: any) {
    if (e?.name !== 'AbortError') { broken.value = true; mediaUrl.value = '' }
  } finally {
    mediaLoading.value = false
  }
}

/** 缩略图 404（视频首帧缩略缺失败）时也直接走 file 加载视频帧 */
function onThumbError() {
  if (isVideo.value || isAudio.value) { broken.value = true; void loadMediaUrl(); return }
  if (isImage.value) { // 图片缩略失败直接用原图
    // 保持未 broken：loadMediaUrl 对非视频/音频会清 URL，这里手动 fetch 原图
    loadFullImage()
    return
  }
  broken.value = true
}

async function loadFullImage() {
  if (!resourceId.value) { broken.value = true; return }
  try {
    const res = await fetch(resourceApi.fileUrl(resourceId.value), { headers: { Authorization: `Bearer ${getAccessToken() || ''}` } })
    if (!res.ok) throw new Error(String(res.status))
    fullImageUrl.value = URL.createObjectURL(await res.blob())
  } catch { broken.value = true }
}
const fullImageUrl = ref('')

function unloadUrl() {
  if (mediaUrl.value) { URL.revokeObjectURL(mediaUrl.value); mediaUrl.value = '' }
  if (fullImageUrl.value) { URL.revokeObjectURL(fullImageUrl.value); fullImageUrl.value = '' }
}
watch([isVideo, isAudio, isImage, resourceId], () => { unloadUrl(); broken.value = false; void loadMediaUrl() }, { immediate: true })
onUnmounted(unloadUrl)

/** 手动刷新（m05309-4）：产物显示过期/破图时重新拉取媒体（缩略/原图/视频 URL 全部重建）。 */
async function retryMedia() {
  broken.value = false
  natural.value = null
  zoom.value = 1
  pan.value = { x: 0, y: 0 }
  unloadUrl()
  fullImageUrl.value = ''
  if (isImage.value) { void loadFullImage(); return }
  await loadMediaUrl()
}

/* ── 预览（图片放大 / 视频全屏） ── */
const previewOpen = ref(false)
function openPreview() {
  if (resourceId.value == null || previewOpen.value) return
  if (isVideo.value || isAudio.value) void loadMediaUrl()
  if (isImage.value && !fullImageUrl.value && !mediaUrl.value) void loadFullImage()
  previewOpen.value = true
}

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

/** 尾帧图（m05771-1）：点击 → api.extractTailFrame（主视图实现 POST + 乐观插入）。
 *  主视图同时置 runRunning 侧 flag 不可行（跨组件），这里本地 loading 由注入回调的返回 Promise 控制。 */
const tailRunning = ref(false)

function onTailFrame() {
  if (tailRunning.value) return
  tailRunning.value = true
  try {
    const r = api.extractTailFrame(props.id) as unknown as Promise<unknown> | void
    if (r && typeof (r as Promise<unknown>).finally === 'function') (r as Promise<unknown>).finally(() => { tailRunning.value = false })
    else tailRunning.value = false
  } catch {
    tailRunning.value = false
  }
}

function openVideoViewer() {
  if (resourceId.value == null) return
  void loadMediaUrl()
  viewerOutput.value = {
    id: resourceId.value,
    filename: payload.value.title || `resource_${resourceId.value}`,
    media_type: mediaType.value as 'image' | 'video' | 'audio' | 'text',
    mime: isVideo.value ? 'video/*' : isAudio.value ? 'audio/*' : 'image/*',
    width: natural.value?.w ?? null,
  } as unknown as TaskOutput
  showMediaViewer.value = true
}
</script>

<template>
  <div class="content-node" :class="{ generated: isOutput }" :style="nodeWidth ? { width: nodeWidth } : undefined">
    <NodeResizer :node-id="id" :min-width="140" :min-height="90" :is-visible="selected" :auto-scale="false" handle-class-name="fc-resize-handle" line-class-name="fc-resize-line" @resize="onResizing" @resize-end="onResizeEnd" />
    <div class="head">
      <span class="chip" :class="source">{{ SOURCE_LABEL[source] || source }}<i v-if="mediaType !== 'video' && mediaType !== 'image'">·{{ mediaType }}</i></span>
      <button class="del" title="删除节点" @click.stop="api.removeNode(id)">✕</button>
    </div>
    <div
      class="media"
      :class="mediaType"
      :style="mediaStyle || undefined"
      @dblclick.stop="openPreview"
      @wheel="onMediaWheel"
      :title="resourceId != null ? '双击预览 · 滚轮缩放 · 缩放后可拖移' : ''"
    >
      <!-- 图片：滚轮缩放 + 拖移（m04506-①），双击放大预览 -->
      <img
        v-if="isImage && resourceId != null && !broken"
        :src="fullImageUrl || thumb"
        alt=""
        loading="lazy"
        draggable="false"
        :style="{ transform: `translate(${pan.x}px, ${pan.y}px) scale(${zoom})`, cursor: zoom > 1 ? (panDrag ? 'grabbing' : 'grab') : 'zoom-in' }"
        @mousedown.prevent.stop="onPanStart"
        @click.stop="zoom <= 1.001 && openPreview()"
        @load="onMediaLoad"
        @error="onThumbError"
      />
      <!-- 视频：可播放 + 海报帧 -->
      <template v-else-if="isVideo && resourceId != null && !broken">
        <video
          v-if="mediaUrl"
          :src="mediaUrl"
          controls
          preload="metadata"
          playsinline
          class="inline-video"
          @loadeddata="onMediaLoad"
          @click.stop
          @dblclick.stop
        />
        <img v-else :src="thumb" alt="" loading="lazy" draggable="false" @load="onMediaLoad" @error="onThumbError" @dblclick.stop="openPreview" class="video-poster" />
      </template>
      <!-- 音频：可播放 -->
      <template v-else-if="isAudio && resourceId != null && !broken">
        <audio v-if="mediaUrl" :src="mediaUrl" controls class="inline-audio" @click.stop @dblclick.stop />
        <span v-else class="ph">♪ 音频</span>
      </template>
      <span v-else class="ph">{{ broken ? '媒体加载失败' : '素材 #' + (resourceId ?? id) }}</span>
      <button v-if="broken" type="button" class="retry" title="重新加载媒体" @click.stop="retryMedia">⟳ 重试</button>
      <span v-if="zoom > 1.001" class="zoom-badge">{{ Math.round(zoom * 100) }}% <button type="button" @mousedown.stop @click.stop="resetZoomPan">还原</button></span>
      <span v-if="previewOpen" class="lightbox" @click.stop="previewOpen = false">
        <img v-if="isImage && (mediaUrl || fullImageUrl || thumb)" :src="mediaUrl || fullImageUrl || thumb" alt="" />
        <video v-else-if="isVideo && mediaUrl" :src="mediaUrl" controls autoplay playsinline />
        <span v-else class="ph">暂不支持预览该类型</span>
      </span>
    </div>
    <div class="foot">
      <span class="rid">res #{{ resourceId ?? '—' }}</span>
      <span class="title" :title="payload.title">{{ payload.title || '' }}</span>
      <button
        v-if="resourceId != null && (isImage || isVideo)"
        class="edit"
        :title="isImage ? '编辑图片（旋转/裁剪/缩放）' : '编辑视频（裁剪/截帧）'"
        @click.stop="isImage ? openImageEditor() : openVideoViewer()"
      >✎ 编辑</button>
      <button v-if="resourceId != null" class="edit relink" title="重选素材" @click.stop="api.openAssetPicker(id)">重选</button>
      <button v-if="isVideo && resourceId != null" class="edit tail" :disabled="tailRunning" title="截取视频最后一帧为新图片节点" @click.stop="onTailFrame">
        {{ tailRunning ? '⏳ 尾帧' : '⇥ 尾帧' }}
      </button>
      <button v-if="resourceId != null" class="edit" title="刷新产物：重新拉取该素材（产物显示过期时用）" @click.stop="retryMedia">⟳ 刷新</button>
    </div>
    <Handle id="in" type="target" :position="Position.Left" />
    <Handle id="out" type="source" :position="Position.Right" />
  </div>
  <ImageEditor :open="showImageEditor" :resource="editorResource" @close="showImageEditor = false" @saved="onEditedSaved" />
  <MediaViewer :open="showMediaViewer" :output="viewerOutput" :outputs="[]" @close="showMediaViewer = false" />
</template>

<style scoped>
.content-node {
  /* 自适应尺寸（m04312-1）：初始 200px；NodeResizer 拖动后用 inline style（vue-flow 写样式），
     媒体加载后 autoMedia 以 media 区宽度驱动，节点总宽 = 媒体宽 + 18px。 */
  width: 200px;
  min-width: 140px;
  min-height: 90px;
  overflow: hidden;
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
.content-node:hover .del {
  opacity: 1;
}
.del:hover {
  color: var(--ws-text);
  background: var(--ws-surface-soft);
}
/* 媒体区：默认高度 132px；自适应/手动尺寸驱动时以 inline :style 优先 */
.media {
  position: relative;
  display: grid;
  place-items: center;
  margin: 7px;
  overflow: hidden;
  background: var(--ws-bg-elevated);
  border-radius: 8px;
  height: 132px;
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
