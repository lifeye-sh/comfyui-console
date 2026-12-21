import { computed, onScopeDispose, ref, watch, type Ref } from 'vue'
import { resourceApi } from '@/api/modules'
import {
  fetchAuthenticatedBlob,
  getResourceMetaCached,
  getThumbObjectUrlCached,
  invalidateResourceCache,
  releaseThumbUrl,
  retainThumbUrl,
} from './canvasResourceCache'

const activeVideoToken = ref<symbol | null>(null)

export function useCanvasMedia(resourceId: Ref<number | null>) {
  const instanceToken = Symbol('canvas-video')
  const mediaType = ref('')
  const mediaUrl = ref('')
  const thumb = ref('')
  const loading = ref(false)
  const videoLoading = ref(false)
  const error = ref('')
  let controller: AbortController | null = null
  let videoController: AbortController | null = null
  let generation = 0
  let fullLoaded = false
  let ownedFullImageUrl = ''
  let ownedMediaUrl = ''
  let retainedThumbId: number | null = null
  let cachedThumbUrl = ''

  const videoActive = computed(() => activeVideoToken.value === instanceToken)

  function clearOwnedMedia() {
    videoController?.abort()
    videoController = null
    videoLoading.value = false
    if (ownedMediaUrl) {
      URL.revokeObjectURL(ownedMediaUrl)
      ownedMediaUrl = ''
    }
    mediaUrl.value = ''
  }

  function clearOwnedImage() {
    if (ownedFullImageUrl) {
      URL.revokeObjectURL(ownedFullImageUrl)
      ownedFullImageUrl = ''
    }
    fullLoaded = false
  }

  function releaseRetainedThumb() {
    if (retainedThumbId != null) {
      releaseThumbUrl(retainedThumbId)
      retainedThumbId = null
    }
    cachedThumbUrl = ''
  }

  function clearUrls() {
    clearOwnedMedia()
    clearOwnedImage()
    releaseRetainedThumb()
    thumb.value = ''
  }

  watch(videoActive, (active) => {
    if (!active && mediaType.value === 'video') {
      clearOwnedMedia()
    }
  })

  async function load(full = false) {
    const id = resourceId.value
    const current = ++generation
    controller?.abort()
    const request = new AbortController()
    controller = request
    if (videoActive.value) activeVideoToken.value = null
    if (full) {
      clearOwnedMedia()
      clearOwnedImage()
    } else {
      clearUrls()
    }
    error.value = ''
    if (!full) mediaType.value = ''
    loading.value = id != null
    if (id == null) return

    try {
      const detail = await getResourceMetaCached(id)
      if (current !== generation || request.signal.aborted) return
      mediaType.value = String(detail.media_type || '')
      if (!['image', 'video', 'audio'].includes(mediaType.value)) return

      if (mediaType.value === 'image') {
        if (!full) {
          const cachedThumb = await getThumbObjectUrlCached(id)
          if (current !== generation || request.signal.aborted) return
          retainThumbUrl(id)
          retainedThumbId = id
          cachedThumbUrl = cachedThumb
          thumb.value = cachedThumb
        } else {
          const blob = await fetchAuthenticatedBlob(resourceApi.fileUrl(id), request.signal)
          if (current !== generation || request.signal.aborted) return
          fullLoaded = true
          ownedFullImageUrl = URL.createObjectURL(blob)
          thumb.value = ownedFullImageUrl
        }
      } else if (mediaType.value === 'video') {
        try {
          // 视频封面绝不回退下载整段视频原文件
          const posterUrl = await getThumbObjectUrlCached(id, { fallbackToFile: false })
          if (current !== generation || request.signal.aborted) return
          retainThumbUrl(id)
          retainedThumbId = id
          cachedThumbUrl = posterUrl
          thumb.value = posterUrl
        } catch {
          // 视频若无可用封面，仍允许用户点击播放按需加载视频流
        }
      } else {
        mediaUrl.value = resourceApi.streamUrl(id)
      }
    } catch (cause: any) {
      if (current !== generation || request.signal.aborted) return
      const status = cause?.response?.status ?? cause?.status
      error.value =
        status === 404
          ? '素材或文件不存在，请重选素材'
          : status === 401 || status === 403
            ? '素材访问授权失效，请重新登录'
            : '媒体加载失败，请重试'
    } finally {
      if (current === generation) loading.value = false
    }
  }

  async function activateVideo() {
    const id = resourceId.value
    if (id == null || mediaType.value !== 'video') return
    activeVideoToken.value = instanceToken
    if (mediaUrl.value) return
    // 直接走原生 HTTP Range (206) 流式播放，避免把整段视频下载成内存 Blob
    error.value = ''
    mediaUrl.value = resourceApi.streamUrl(id)
  }

  function deactivateVideo() {
    if (activeVideoToken.value === instanceToken) activeVideoToken.value = null
    clearOwnedMedia()
  }

  function retryMedia() {
    const id = resourceId.value
    if (id != null) invalidateResourceCache(id)
    return load(false)
  }

  function ensureFullImage() {
    if (mediaType.value === 'image' && !fullLoaded && !loading.value) return load(true)
  }

  function releaseFullImage() {
    if (!ownedFullImageUrl) return
    clearOwnedImage()
    if (cachedThumbUrl) {
      thumb.value = cachedThumbUrl
    } else if (resourceId.value != null && mediaType.value === 'image') {
      void load(false)
    }
  }

  function onMediaError() {
    if (mediaType.value === 'image' && !fullLoaded) {
      void load(true)
    } else {
      error.value = '浏览器无法解码该媒体，可重试或下载原文件查看'
    }
  }

  watch(resourceId, () => { void load() }, { immediate: true })
  onScopeDispose(() => {
    generation++
    controller?.abort()
    if (activeVideoToken.value === instanceToken) activeVideoToken.value = null
    clearUrls()
  })

  return {
    mediaType,
    mediaUrl,
    thumb,
    mediaLoading: loading,
    videoLoading,
    videoActive,
    mediaError: error,
    broken: computed(() => Boolean(error.value)),
    retryMedia,
    ensureFullImage,
    releaseFullImage,
    activateVideo,
    deactivateVideo,
    onMediaError,
  }
}
