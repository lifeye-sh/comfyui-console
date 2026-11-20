<script setup lang="ts">
// 内容节点：上传图片/视频/音频 / 素材库任意媒体 / 生成产物（run_output）。
// 媒体自适应完整显示（object-fit: contain），视频/音频可播放；点击画布区域打开大图预览。
import { computed, inject, onUnmounted, ref, watch } from 'vue'
import { Handle, Position } from '@vue-flow/core'
import { resourceApi } from '@/api/modules'
import { getAccessToken } from '@/api/client'
import { CANVAS_API_KEY, type CanvasNodeData } from './context'

const props = defineProps<{ id: string; data: CanvasNodeData }>()
const api = inject(CANVAS_API_KEY)!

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

/* ── 视频/音频：认证 blob URL（file 端点需 Authorization） ── */
const mediaUrl = ref('')
const mediaLoading = ref(false)
let mediaAbort: AbortController | null = null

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

/* ── 预览（图片放大 / 视频全屏） ── */
const previewOpen = ref(false)
function openPreview() {
  if (resourceId.value == null || previewOpen.value) return
  if (isVideo.value || isAudio.value) void loadMediaUrl()
  if (isImage.value && !fullImageUrl.value && !mediaUrl.value) void loadFullImage()
  previewOpen.value = true
}
</script>

<template>
  <div class="content-node" :class="{ generated: isOutput }">
    <div class="head">
      <span class="chip" :class="source">{{ SOURCE_LABEL[source] || source }}<i v-if="mediaType !== 'video' && mediaType !== 'image'">·{{ mediaType }}</i></span>
      <button class="del" title="删除节点" @click.stop="api.removeNode(id)">✕</button>
    </div>
    <div class="media" :class="mediaType" @dblclick.stop="openPreview" :title="resourceId != null ? '双击预览（大图/全屏播放）' : ''">
      <!-- 图片：单击放大预览 -->
      <img
        v-if="isImage && resourceId != null && !broken"
        :src="fullImageUrl || thumb"
        alt=""
        loading="lazy"
        draggable="false"
        @click.stop="openPreview"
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
          @click.stop
          @dblclick.stop
        />
        <img v-else :src="thumb" alt="" loading="lazy" draggable="false" @error="onThumbError" @dblclick.stop="openPreview" class="video-poster" />
      </template>
      <!-- 音频：可播放 -->
      <template v-else-if="isAudio && resourceId != null && !broken">
        <audio v-if="mediaUrl" :src="mediaUrl" controls class="inline-audio" @click.stop @dblclick.stop />
        <span v-else class="ph">♪ 音频</span>
      </template>
      <span v-else class="ph">{{ broken ? '媒体加载失败' : '素材 #' + (resourceId ?? id) }}</span>
      <span v-if="previewOpen" class="lightbox" @click.stop="previewOpen = false">
        <img v-if="isImage && (mediaUrl || fullImageUrl || thumb)" :src="mediaUrl || fullImageUrl || thumb" alt="" />
        <video v-else-if="isVideo && mediaUrl" :src="mediaUrl" controls autoplay playsinline />
        <span v-else class="ph">暂不支持预览该类型</span>
      </span>
    </div>
    <div class="foot">
      <span class="rid">res #{{ resourceId ?? '—' }}</span>
      <span class="title" :title="payload.title">{{ payload.title || '' }}</span>
    </div>
    <Handle type="target" :position="Position.Left" />
    <Handle type="source" :position="Position.Right" />
  </div>
</template>

<style scoped>
.content-node {
  width: 200px;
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
.media.audio {
  height: 72px;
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
