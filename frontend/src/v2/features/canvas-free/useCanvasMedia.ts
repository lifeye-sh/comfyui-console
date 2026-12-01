import { computed, onScopeDispose, ref, watch, type Ref } from 'vue'
import { resourceApi } from '@/api/modules'
import {
  fetchAuthenticatedBlob,
  getResourceMetaCached,
  getThumbObjectUrlCached,
  invalidateResourceCache,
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

  function clearUrls() {
    clearOwnedMedia()
    clearOwnedImage()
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
    clearUrls()
    error.value = ''
    mediaType.value = ''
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
          const posterUrl = await getThumbObjectUrlCached(id)
          if (current !== generation || request.signal.aborted) return
          thumb.value = posterUrl
        } catch {
          // 视频若无可用封面，仍允许用户点击播放按需加载视频流
        }
      } else {
        const blob = await fetchAuthenticatedBlob(resourceApi.fileUrl(id), request.signal)
        if (current !== generation || request.signal.aborted) return
        ownedMediaUrl = URL.createObjectURL(blob)
        mediaUrl.value = ownedMediaUrl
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
    if (mediaUrl.value || videoLoading.value) return

    const currentGen = generation
    videoController?.abort()
    const request = new AbortController()
    videoController = request
    videoLoading.value = true
    error.value = ''
    try {
      const blob = await fetchAuthenticatedBlob(resourceApi.fileUrl(id), request.signal)
      if (currentGen !== generation || request.signal.aborted || !videoActive.value) return
      clearOwnedMedia()
      ownedMediaUrl = URL.createObjectURL(blob)
      mediaUrl.value = ownedMediaUrl
    } catch (cause: any) {
      if (currentGen !== generation || request.signal.aborted) return
      const status = cause?.response?.status ?? cause?.status
      error.value =
        status === 404
          ? '素材或文件不存在，请重选素材'
          : status === 401 || status === 403
            ? '素材访问授权失效，请重新登录'
            : '视频加载失败，请重试'
      if (videoActive.value) activeVideoToken.value = null
    } finally {
      if (videoController === request) {
        videoController = null
        videoLoading.value = false
      }
    }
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
    activateVideo,
    deactivateVideo,
    onMediaError,
  }
}
