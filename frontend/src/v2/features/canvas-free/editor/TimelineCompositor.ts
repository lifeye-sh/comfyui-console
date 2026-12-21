import {
  resourceApi,
  type TimelineAspectRatio,
  type TimelineFitMode,
  type TimelineJson,
  type TimelineOverlayClip,
  type TimelineSubtitleClip,
  type TimelineVideoClip,
} from '@/api/modules'
import { fetchAuthenticatedBlob, getResourceMetaCached } from '../canvasResourceCache'
import {
  COLOR_PRESET_LABELS,
  computeVideoTrackLayout,
  DEFAULT_VIDEO_MS,
  MIN_CLIP_MS,
  previewCanvasSize,
  totalTimelineDurationMs,
  type PlacedVideoClip,
} from './types'

interface MediaEntry {
  url: string
  kind: 'video' | 'image' | 'audio'
  isBlobUrl: boolean
  imageEl?: HTMLImageElement
  width?: number
  height?: number
}

const MAX_MEDIA_CACHE = 18

/**
 * 实时 Canvas 2D + HTMLMediaElement 合成播放器（Phase 2 全特效版）：
 * - 严格保持最多 2 个解码器（primary + secondary），支持片间转场双层同时渲染；
 * - 支持变速 playbackRate、倒放关键帧指示、尾帧定格、静图 Ken Burns、基础调色滤镜；
 * - 支持多条音轨独立淡入淡出、以及实时字幕叠加预览（坐标与后端 libass 100% 等比对齐）。
 */
export class TimelineCompositor {
  private canvas: HTMLCanvasElement | null = null
  private ctx: CanvasRenderingContext2D | null = null
  private timeline: TimelineJson | null = null
  private aspectRatio: TimelineAspectRatio = '16:9'
  private layout: PlacedVideoClip[] = []
  private durationMs = 0

  private currentTimeMs = 0
  private playing = false
  private rafId: number | null = null
  private lastTickTs = 0

  private mediaCache = new Map<number, MediaEntry>()
  private mediaPending = new Map<number, Promise<MediaEntry | null>>()

  // Strict max-2 active video decoder slots: 'primary' & 'secondary'
  private slots: Record<'primary' | 'secondary', { el: HTMLVideoElement | null; resourceId: number | null; preloadedClipId?: string | null }> = {
    primary: { el: null, resourceId: null, preloadedClipId: null },
    secondary: { el: null, resourceId: null, preloadedClipId: null },
  }

  private audioElements = new Map<string, HTMLAudioElement>()
  private listeners = new Set<(state: { currentTimeMs: number; playing: boolean; durationMs: number; buffering: boolean; canvasWidth: number; canvasHeight: number }) => void>()
  private firstDims: { width?: number | null; height?: number | null } | null = null
  private firstDimsResourceId: number | null = null
  private canvasWidth = 960
  private canvasHeight = 540
  private buffering = false
  private disposed = false
  private hasPaintedOnce = false
  private renderInFlight = false
  private queuedRender: { ms: number; forceSeek: boolean } | null = null
  private renderResolvers: Array<() => void> = []
  private pendingRecoveryVideos = new WeakSet<HTMLVideoElement>()
  private onDurationProbed?: (resourceId: number, durationMs: number) => void
  private overlayWorkCanvas: HTMLCanvasElement | null = null
  private transientOverlay: { clipId: string; x: number; y: number; w: number; h: number } | null = null

  constructor(opts?: { onDurationProbed?: (resourceId: number, durationMs: number) => void }) {
    this.onDurationProbed = opts?.onDurationProbed
  }

  setTransientOverlay(patch: { clipId: string; x: number; y: number; w: number; h: number } | null) {
    this.transientOverlay = patch
    this.scheduleRender(this.currentTimeMs, false)
  }

  mount(canvas: HTMLCanvasElement | null) {
    this.canvas = canvas
    this.ctx = canvas ? canvas.getContext('2d') : null
    this.hasPaintedOnce = false
    if (!canvas) return
    this.syncCanvasResolution()
    this.scheduleRender(this.currentTimeMs, true)
  }

  onUpdate(cb: (state: { currentTimeMs: number; playing: boolean; durationMs: number; buffering: boolean; canvasWidth: number; canvasHeight: number }) => void): () => void {
    this.listeners.add(cb)
    cb(this.getSnapshot())
    return () => this.listeners.delete(cb)
  }

  getSnapshot() {
    return {
      currentTimeMs: this.currentTimeMs,
      playing: this.playing,
      durationMs: this.durationMs,
      buffering: this.buffering,
      canvasWidth: this.canvasWidth,
      canvasHeight: this.canvasHeight,
    }
  }

  private emit() {
    const snap = this.getSnapshot()
    for (const cb of this.listeners) cb(snap)
  }

  setData(timeline: TimelineJson, aspectRatio: TimelineAspectRatio) {
    this.timeline = timeline
    this.aspectRatio = aspectRatio
    this.layout = computeVideoTrackLayout(timeline.video_clips || [])
    this.durationMs = totalTimelineDurationMs(timeline)
    if (this.currentTimeMs > this.durationMs) {
      this.currentTimeMs = Math.max(0, this.durationMs)
    }
    this.syncAudioElementsInventory()
    const firstId = this.layout[0]?.clip.resource_id ?? null
    if (firstId === this.firstDimsResourceId) {
      this.syncCanvasResolution()
      this.scheduleRender(this.currentTimeMs, false)
    } else {
      void this.resolveFirstDims().then(() => {
        if (this.disposed) return
        this.syncCanvasResolution()
        this.scheduleRender(this.currentTimeMs, false)
      })
    }
    this.emit()
  }

  private async resolveFirstDims() {
    const first = this.layout[0]?.clip
    if (!first) {
      this.firstDims = null
      this.firstDimsResourceId = null
      return
    }
    try {
      const meta = await getResourceMetaCached(first.resource_id)
      this.firstDims = { width: meta?.width ?? null, height: meta?.height ?? null }
      this.firstDimsResourceId = first.resource_id
    } catch {
      this.firstDims = null
      this.firstDimsResourceId = first.resource_id
    }
  }

  private syncCanvasResolution() {
    const { width, height } = previewCanvasSize(this.aspectRatio, this.firstDims)
    const sizeChanged = this.canvasWidth !== width || this.canvasHeight !== height
    this.canvasWidth = width
    this.canvasHeight = height
    if (this.canvas && (this.canvas.width !== width || this.canvas.height !== height)) {
      this.canvas.width = width
      this.canvas.height = height
      this.hasPaintedOnce = false
    }
    if (sizeChanged) {
      this.emit()
    }
  }

  async play() {
    if (this.disposed || !this.layout.length) return
    if (this.currentTimeMs >= this.durationMs) {
      this.currentTimeMs = 0
    }
    this.playing = true
    this.lastTickTs = performance.now()
    this.emit()
    await this.scheduleRenderAndWait(this.currentTimeMs, false)
    if (this.playing && !this.disposed) {
      this.lastTickTs = performance.now()
      this.startLoop()
    }
  }

  pause() {
    this.playing = false
    if (this.rafId != null) {
      cancelAnimationFrame(this.rafId)
      this.rafId = null
    }
    for (const s of Object.values(this.slots)) {
      if (s.el && !s.el.paused) s.el.pause()
    }
    for (const audio of this.audioElements.values()) {
      if (!audio.paused) audio.pause()
    }
    this.emit()
  }

  togglePlay() {
    if (this.playing) this.pause()
    else void this.play()
  }

  async seek(ms: number) {
    if (this.playing) {
      this.pause()
    }
    const clamped = Math.max(0, Math.min(this.durationMs, Math.round(ms)))
    this.currentTimeMs = clamped
    this.lastTickTs = performance.now()
    this.emit()
    await this.scheduleRenderAndWait(clamped, true)
  }

  private scheduleRender(ms: number, forceSeek = false) {
    if (this.disposed) return
    this.queuedRender = {
      ms,
      forceSeek: forceSeek || Boolean(this.queuedRender?.forceSeek),
    }
    if (this.renderInFlight) return
    void this.drainRenderQueue()
  }

  private scheduleRenderAndWait(ms: number, forceSeek = false): Promise<void> {
    if (this.disposed) return Promise.resolve()
    return new Promise<void>((resolve) => {
      this.renderResolvers.push(resolve)
      this.scheduleRender(ms, forceSeek)
    })
  }

  private async drainRenderQueue() {
    if (this.renderInFlight) return
    this.renderInFlight = true
    try {
      while (this.queuedRender && !this.disposed) {
        const req = this.queuedRender
        this.queuedRender = null
        await this.renderFrameAt(req.ms, req.forceSeek)
      }
    } finally {
      this.renderInFlight = false
      if (this.queuedRender && !this.disposed) {
        void this.drainRenderQueue()
      } else {
        const resolvers = this.renderResolvers.splice(0, this.renderResolvers.length)
        for (const r of resolvers) r()
      }
    }
  }

  private startLoop() {
    if (this.rafId != null) cancelAnimationFrame(this.rafId)
    const tick = (now: number) => {
      if (!this.playing || this.disposed) return
      const dt = Math.min(100, Math.max(0, now - this.lastTickTs))
      this.lastTickTs = now
      const nextMs = this.currentTimeMs + dt
      if (nextMs >= this.durationMs) {
        this.currentTimeMs = this.durationMs
        this.pause()
        this.scheduleRender(this.currentTimeMs, true)
        return
      }
      this.currentTimeMs = nextMs
      this.scheduleRender(nextMs, false)
      this.emit()
      this.rafId = requestAnimationFrame(tick)
    }
    this.rafId = requestAnimationFrame(tick)
  }

  /** 返回当前时刻主轨上激活的镜头（常规 1 个；转场重叠窗口返回 [outgoing, incoming, progress]） */
  private resolveActiveStage(ms: number): {
    outgoing: PlacedVideoClip | null
    incoming: PlacedVideoClip | null
    transitionProgress: number
    lookahead: PlacedVideoClip | null
  } {
    if (!this.layout.length) return { outgoing: null, incoming: null, transitionProgress: 0, lookahead: null }
    const target = ms >= this.durationMs ? Math.max(0, this.durationMs - 1) : Math.max(0, ms)

    // 先检查是否处于某对片段的转场重叠窗内
    for (let i = 0; i < this.layout.length - 1; i++) {
      const prev = this.layout[i]
      const next = this.layout[i + 1]
      if (prev.transitionOverlapMs > 0 && target >= next.startMs && target < prev.endMs) {
        const progress = Math.max(0, Math.min(1, (target - next.startMs) / prev.transitionOverlapMs))
        return {
          outgoing: prev,
          incoming: next,
          transitionProgress: progress,
          lookahead: this.layout[i + 2] ?? null,
        }
      }
    }

    for (let i = 0; i < this.layout.length; i++) {
      const item = this.layout[i]
      if (target >= item.startMs && target < item.endMs) {
        return { outgoing: item, incoming: null, transitionProgress: 0, lookahead: this.layout[i + 1] ?? null }
      }
    }
    return { outgoing: this.layout[this.layout.length - 1], incoming: null, transitionProgress: 0, lookahead: null }
  }

  private async ensureMediaLoaded(resourceId: number, kind: 'video' | 'image' | 'audio'): Promise<MediaEntry | null> {
    if (this.disposed) return null
    const cached = this.mediaCache.get(resourceId)
    if (cached) {
      this.mediaCache.delete(resourceId)
      this.mediaCache.set(resourceId, cached)
      return cached
    }
    const inflight = this.mediaPending.get(resourceId)
    if (inflight) return inflight

    const req = (async () => {
      try {
        let entry: MediaEntry
        if (kind === 'video' || kind === 'audio') {
          // 视频与音频直接走同源带 token 的 HTTP Range (206) 流式地址，不再整段拉进浏览器内存 Blob
          entry = { url: resourceApi.streamUrl(resourceId), kind, isBlobUrl: false }
        } else {
          const blob = await fetchAuthenticatedBlob(resourceApi.fileUrl(resourceId))
          if (this.disposed) return null
          const url = URL.createObjectURL(blob)
          const img = new Image()
          await new Promise<void>((resolve, reject) => {
            img.onload = () => resolve()
            img.onerror = () => reject(new Error('Image decode error'))
            img.src = url
          })
          entry = { url, kind, isBlobUrl: true, imageEl: img, width: img.naturalWidth, height: img.naturalHeight }
        }
        this.mediaCache.set(resourceId, entry)
        if (this.mediaCache.size > MAX_MEDIA_CACHE) {
          const oldestKey = this.mediaCache.keys().next().value
          if (oldestKey !== undefined && oldestKey !== resourceId) {
            const old = this.mediaCache.get(oldestKey)
            this.mediaCache.delete(oldestKey)
            if (old?.isBlobUrl) URL.revokeObjectURL(old.url)
          }
        }
        return entry
      } catch {
        return null
      } finally {
        this.mediaPending.delete(resourceId)
      }
    })()
    this.mediaPending.set(resourceId, req)
    return req
  }

  private acquireVideoSlot(
    slotName: 'primary' | 'secondary',
    resourceId: number,
    srcUrl: string,
    allowAdoptOther: boolean,
  ): HTMLVideoElement {
    const slot = this.slots[slotName]
    const otherName = slotName === 'primary' ? 'secondary' : 'primary'
    const other = this.slots[otherName]

    if (slot.el && slot.resourceId === resourceId) {
      if (slotName === 'secondary' && allowAdoptOther === false) {
        // Keep secondary preloaded metadata unless invalidated by caller
      }
      return slot.el
    }
    // Only primary may promote/adopt an already-warm decoder from secondary;
    // secondary (transitions/lookahead) must NEVER steal primary's active decoder.
    if (allowAdoptOther && other.el && other.resourceId === resourceId) {
      this.slots[otherName] = { ...slot, preloadedClipId: null }
      this.slots[slotName] = { el: other.el, resourceId, preloadedClipId: null }
      return other.el
    }
    if (slot.el) {
      slot.el.pause()
      slot.el.removeAttribute('src')
      slot.el.load()
    }
    const v = document.createElement('video')
    v.playsInline = true
    v.preload = 'auto'
    v.addEventListener('loadedmetadata', () => {
      if (Number.isFinite(v.duration) && v.duration > 0.1) {
        this.onDurationProbed?.(resourceId, Math.round(v.duration * 1000))
      }
    })
    v.src = srcUrl
    this.slots[slotName] = { el: v, resourceId, preloadedClipId: null }
    return v
  }

  private waitForVideoEvents(video: HTMLVideoElement, events: string[], timeoutMs: number, checkReady: () => boolean): Promise<void> {
    if (checkReady() || this.disposed) return Promise.resolve()
    return new Promise<void>((resolve) => {
      let settled = false
      const done = () => {
        if (settled) return
        settled = true
        clearTimeout(timer)
        for (const ev of events) video.removeEventListener(ev, onEvent)
        resolve()
      }
      const onEvent = () => {
        if (checkReady() || this.disposed) done()
      }
      for (const ev of events) video.addEventListener(ev, onEvent)
      const timer = setTimeout(done, timeoutMs)
    })
  }

  private attachDecodeRecovery(video: HTMLVideoElement) {
    if (this.pendingRecoveryVideos.has(video) || this.disposed) return
    this.pendingRecoveryVideos.add(video)
    const recover = () => {
      this.pendingRecoveryVideos.delete(video)
      video.removeEventListener('seeked', recover)
      video.removeEventListener('loadeddata', recover)
      video.removeEventListener('canplay', recover)
      if (!this.disposed && this.canvas) {
        this.scheduleRender(this.currentTimeMs, false)
      }
    }
    video.addEventListener('seeked', recover, { once: true })
    video.addEventListener('loadeddata', recover, { once: true })
    video.addEventListener('canplay', recover, { once: true })
  }

  private async prepareVideoFrame(
    placed: PlacedVideoClip,
    slotName: 'primary' | 'secondary',
    ms: number,
    forceSeek: boolean,
    audioWeight = 1.0,
    allowAdoptOther = true,
  ): Promise<HTMLVideoElement | null> {
    const clip = placed.clip
    const entry = await this.ensureMediaLoaded(clip.resource_id, 'video')
    if (!entry || this.disposed) return null

    const video = this.acquireVideoSlot(slotName, clip.resource_id, entry.url, allowAdoptOther)
    if (slotName === 'secondary') {
      this.slots.secondary.preloadedClipId = null
    }

    const speed = Math.max(0.25, Math.min(4.0, Number(clip.speed ?? 1.0) || 1.0))
    const trimStart = clip.trim_start_ms ?? 0
    const trimEnd = clip.trim_end_ms ?? clip.source_duration_ms ?? DEFAULT_VIDEO_MS
    const spanMs = Math.max(MIN_CLIP_MS, trimEnd - trimStart)
    const playMs = spanMs / speed
    const localMs = Math.max(0, ms - placed.startMs)
    const inFreeze = localMs > playMs

    let targetSec: number
    if (clip.reverse) {
      const revOffset = Math.min(spanMs, localMs * speed)
      targetSec = Math.max(0, (trimEnd - revOffset) / 1000)
    } else if (inFreeze) {
      targetSec = Math.max(0, (trimEnd - 50) / 1000)
    } else {
      targetSec = Math.max(0, (trimStart + localMs * speed) / 1000)
    }

    video.muted = Boolean(clip.muted) || inFreeze || Boolean(clip.reverse) || audioWeight <= 0.01
    video.volume = Math.max(0, Math.min(1, Number(clip.volume ?? 1) * audioWeight))
    try {
      video.playbackRate = speed
    } catch {
      // ignore unsupported rates in some browsers
    }

    // 必须等到 readyState >= 2（首个视频帧已解码），仅 readyState >= 1 会导致 0ms 首帧黑屏
    if (video.readyState < 2 && !video.seeking) {
      this.setBuffering(true)
      await this.waitForVideoEvents(
        video,
        ['loadedmetadata', 'loadeddata', 'canplay'],
        this.playing ? 600 : 2500,
        () => video.readyState >= 2,
      )
    }

    const durLimit =
      Number.isFinite(video.duration) && video.duration > 0.12
        ? Math.max(0, video.duration - Math.min(0.06, video.duration * 0.08))
        : targetSec + 1
    const safeTargetSec = Math.max(0, Math.min(targetSec, durLimit))

    const canNativePlay = this.playing && !inFreeze && !clip.reverse
    const tolerance = canNativePlay ? 0.25 * speed : 0.035

    if (forceSeek || Math.abs(video.currentTime - safeTargetSec) > tolerance) {
      if (!canNativePlay && !video.paused) {
        video.pause()
      }
      if (!video.seeking || !this.playing || forceSeek) {
        try {
          video.currentTime = safeTargetSec
        } catch {
          // ignore
        }
      }
      if (!canNativePlay) {
        await this.waitForVideoEvents(
          video,
          ['seeked', 'loadeddata', 'canplay'],
          this.playing ? 320 : 1800,
          () => !video.seeking && video.readyState >= 2,
        )
        if (video.readyState < 2 && !this.disposed) {
          this.attachDecodeRecovery(video)
        }
      }
    }

    if (canNativePlay) {
      if (video.paused) {
        void video.play().catch(() => {
          video.muted = true
          void video.play().catch(() => {})
        })
      }
    } else if (!video.paused) {
      video.pause()
    }
    return video
  }

  private isDrawableSource(src: HTMLImageElement | HTMLVideoElement | null): boolean {
    if (!src) return false
    if (src instanceof HTMLVideoElement) {
      return src.readyState >= 2 && src.videoWidth > 0 && src.videoHeight > 0
    }
    return src.complete && src.naturalWidth > 0 && src.naturalHeight > 0
  }

  private async renderFrameAt(ms: number, forceSeek = false) {
    const ctx = this.ctx
    const canvas = this.canvas
    if (!ctx || !canvas || !this.timeline) return

    const bg = this.timeline.canvas?.background_color || '#000000'
    const { outgoing, incoming, transitionProgress, lookahead } = this.resolveActiveStage(ms)
    if (!outgoing) {
      for (const s of Object.values(this.slots)) {
        if (s.el && !s.el.paused) s.el.pause()
      }
      ctx.save()
      ctx.filter = 'none'
      ctx.fillStyle = bg
      ctx.fillRect(0, 0, canvas.width, canvas.height)
      ctx.restore()
      this.hasPaintedOnce = true
      this.syncAudioTracksAt(ms, false)
      this.drawSubtitles(ctx, canvas.width, canvas.height, ms)
      return
    }

    // Idle lookahead preload: never touch secondary if next clip shares primary's resource_id on a hard cut
    if (
      !incoming &&
      lookahead &&
      lookahead.clip.media_type === 'video' &&
      !(lookahead.clip.resource_id === outgoing.clip.resource_id && (outgoing.clip.transition_out?.type || 'none') === 'none') &&
      this.slots.secondary.preloadedClipId !== lookahead.clip.id
    ) {
      const targetClipId = lookahead.clip.id
      const targetRid = lookahead.clip.resource_id
      const rawPreloadMs = lookahead.clip.reverse
        ? (lookahead.clip.trim_end_ms ?? lookahead.clip.source_duration_ms ?? DEFAULT_VIDEO_MS)
        : (lookahead.clip.trim_start_ms ?? 0)
      const targetStartSec = Math.max(0, rawPreloadMs / 1000)
      void this.ensureMediaLoaded(targetRid, 'video').then((nextEntry) => {
        if (!nextEntry || this.disposed) return
        const curStage = this.resolveActiveStage(this.currentTimeMs)
        if (curStage.incoming || curStage.lookahead?.clip.id !== targetClipId) return
        const nv = this.acquireVideoSlot('secondary', targetRid, nextEntry.url, false)
        this.slots.secondary.preloadedClipId = targetClipId
        if (nv.readyState >= 1 && !nv.seeking && Math.abs(nv.currentTime - targetStartSec) > 0.25) {
          try {
            nv.currentTime = targetStartSec
          } catch {
            // ignore
          }
        }
      })
    }

    const outNeedsLoad = !this.mediaCache.has(outgoing.clip.resource_id)
    if (outNeedsLoad) this.setBuffering(true)

    const allowPrimaryAdopt = !(incoming && incoming.clip.media_type === 'video' && incoming.clip.resource_id === outgoing.clip.resource_id)
    const outSource =
      outgoing.clip.media_type === 'image'
        ? (await this.ensureMediaLoaded(outgoing.clip.resource_id, 'image'))?.imageEl ?? null
        : await this.prepareVideoFrame(outgoing, 'primary', ms, forceSeek, incoming ? 1 - transitionProgress : 1, allowPrimaryAdopt)

    const inSource = incoming
      ? incoming.clip.media_type === 'image'
        ? (await this.ensureMediaLoaded(incoming.clip.resource_id, 'image'))?.imageEl ?? null
        : await this.prepareVideoFrame(incoming, 'secondary', ms, forceSeek, transitionProgress, false)
      : null

    if (this.disposed || this.canvas !== canvas) return
    this.setBuffering(false)

    const outReady = this.isDrawableSource(outSource)
    const inReady = this.isDrawableSource(inSource)

    // 保留上一帧直到新帧可绘制，杜绝 await/seek 期间画布闪烁黑屏
    if (!outReady && !inReady) {
      if (outSource instanceof HTMLVideoElement) this.attachDecodeRecovery(outSource)
      if (inSource instanceof HTMLVideoElement) this.attachDecodeRecovery(inSource)
      if (!this.hasPaintedOnce) {
        ctx.save()
        ctx.filter = 'none'
        ctx.fillStyle = bg
        ctx.fillRect(0, 0, canvas.width, canvas.height)
        ctx.restore()
      }
      this.syncAudioTracksAt(ms, this.playing)
      return
    }

    ctx.save()
    ctx.filter = 'none'
    ctx.fillStyle = bg
    ctx.fillRect(0, 0, canvas.width, canvas.height)
    ctx.restore()
    this.hasPaintedOnce = true

    if (!incoming || !inSource || !inReady) {
      if (outSource && outReady) {
        this.drawClipSource(ctx, outgoing, outSource, canvas.width, canvas.height, ms, 0, 1)
      }
    } else {
      const ttype = outgoing.clip.transition_out?.type || 'crossfade'
      const p = transitionProgress
      if (ttype === 'fade_black') {
        if (p < 0.5) {
          if (outSource && outReady) this.drawClipSource(ctx, outgoing, outSource, canvas.width, canvas.height, ms, 0, 1 - p * 2)
        } else {
          this.drawClipSource(ctx, incoming, inSource, canvas.width, canvas.height, ms, 0, (p - 0.5) * 2)
        }
      } else if (ttype === 'slide_left') {
        if (outSource && outReady) this.drawClipSource(ctx, outgoing, outSource, canvas.width, canvas.height, ms, -p * canvas.width, 1)
        this.drawClipSource(ctx, incoming, inSource, canvas.width, canvas.height, ms, (1 - p) * canvas.width, 1)
      } else if (ttype === 'slide_right') {
        if (outSource && outReady) this.drawClipSource(ctx, outgoing, outSource, canvas.width, canvas.height, ms, p * canvas.width, 1)
        this.drawClipSource(ctx, incoming, inSource, canvas.width, canvas.height, ms, -(1 - p) * canvas.width, 1)
      } else {
        // crossfade
        if (outSource && outReady) this.drawClipSource(ctx, outgoing, outSource, canvas.width, canvas.height, ms, 0, 1)
        this.drawClipSource(ctx, incoming, inSource, canvas.width, canvas.height, ms, 0, p)
      }
    }

    // 暂停不再使用的主 slot
    if (outgoing.clip.media_type === 'image' && incoming?.clip.media_type !== 'video') {
      if (this.slots.primary.el && !this.slots.primary.el.paused) this.slots.primary.el.pause()
    }

    this.drawOverlays(ctx, canvas, ms)
    this.drawSubtitles(ctx, canvas.width, canvas.height, ms)
    this.syncAudioTracksAt(ms, this.playing)
  }

  private buildColorFilter(clip: TimelineVideoClip): { filterCss: string; tint?: string } {
    const col = clip.color
    const presetKey = col?.preset || 'none'
    const base = COLOR_PRESET_LABELS[presetKey] || COLOR_PRESET_LABELS.none
    const b = Math.max(-0.5, Math.min(0.5, base.brightness + Number(col?.brightness ?? 0)))
    const con = Math.max(0.5, Math.min(2.0, base.contrast * Number(col?.contrast ?? 1)))
    const sat = presetKey === 'bw' ? 0 : Math.max(0, Math.min(2.5, base.saturation * Number(col?.saturation ?? 1)))
    const isNeutral = Math.abs(b) < 0.002 && Math.abs(con - 1) < 0.002 && Math.abs(sat - 1) < 0.002
    const css = isNeutral ? 'none' : `brightness(${(1 + b).toFixed(3)}) contrast(${con.toFixed(3)}) saturate(${sat.toFixed(3)})`
    return { filterCss: css, tint: base.tint }
  }

  private drawClipSource(
    ctx: CanvasRenderingContext2D,
    placed: PlacedVideoClip,
    src: HTMLImageElement | HTMLVideoElement,
    cw: number,
    ch: number,
    ms: number,
    offsetX: number,
    alpha: number,
  ) {
    if (alpha <= 0.005) return
    const sw = src instanceof HTMLVideoElement ? src.videoWidth : src.naturalWidth
    const sh = src instanceof HTMLVideoElement ? src.videoHeight : src.naturalHeight
    if (!sw || !sh) return
    if (src instanceof HTMLVideoElement && src.readyState < 2) return

    const fit = this.resolveClipFit(placed.clip)
    const { filterCss, tint } = this.buildColorFilter(placed.clip)

    ctx.save()
    ctx.globalAlpha = Math.max(0, Math.min(1, alpha))
    ctx.translate(offsetX, 0)
    ctx.beginPath()
    ctx.rect(0, 0, cw, ch)
    ctx.clip()
    ctx.filter = filterCss

    // Ken Burns 仅针对启用运镜的静图
    const kb = placed.clip.media_type === 'image' ? placed.clip.ken_burns : undefined
    let scaleMult = 1
    let panFracX = 0
    if (kb?.enabled) {
      const progress = Math.max(0, Math.min(1, (ms - placed.startMs) / Math.max(1, placed.durationMs)))
      const intensity = Math.max(0.05, Math.min(0.4, Number(kb.intensity ?? 0.15)))
      if (kb.preset === 'zoom_in') scaleMult = 1 + intensity * progress
      else if (kb.preset === 'zoom_out') scaleMult = 1 + intensity * (1 - progress)
      else if (kb.preset === 'pan_left') {
        scaleMult = 1 + intensity
        panFracX = (0.5 - progress) * intensity
      } else if (kb.preset === 'pan_right') {
        scaleMult = 1 + intensity
        panFracX = (progress - 0.5) * intensity
      }
    }

    this.drawMediaFit(ctx, src, sw, sh, cw, ch, fit, scaleMult, panFracX)

    if (tint) {
      ctx.filter = 'none'
      ctx.fillStyle = tint
      ctx.fillRect(0, 0, cw, ch)
    }
    ctx.restore()
  }

  private drawMediaFit(
    ctx: CanvasRenderingContext2D,
    src: CanvasImageSource,
    sw: number,
    sh: number,
    dw: number,
    dh: number,
    fit: TimelineFitMode,
    scaleMult = 1,
    panFracX = 0,
  ) {
    const sRatio = sw / sh
    const dRatio = dw / dh
    let rw = dw
    let rh = dh
    if (fit === 'contain') {
      if (sRatio > dRatio) rh = dw / sRatio
      else rw = dh * sRatio
    } else {
      if (sRatio > dRatio) rw = dh * sRatio
      else rh = dw / sRatio
    }
    rw *= scaleMult
    rh *= scaleMult
    const rx = (dw - rw) / 2 - panFracX * dw
    const ry = (dh - rh) / 2
    ctx.drawImage(src, rx, ry, rw, rh)
  }

  private drawOverlays(ctx: CanvasRenderingContext2D, mainCanvas: HTMLCanvasElement, ms: number) {
    const rawList = (this.timeline?.overlay_clips || []) as TimelineOverlayClip[]
    if (!rawList.length) return
    const active = rawList.filter((o) => ms >= o.start_ms && ms <= o.end_ms)
    if (!active.length) return

    const cw = mainCanvas.width
    const ch = mainCanvas.height
    const scale = Math.min(cw, ch) / 540.0

    const resolveRect = (ov: TimelineOverlayClip) => {
      const tr = this.transientOverlay?.clipId === ov.id ? this.transientOverlay : null
      const ox = tr ? tr.x : ov.x
      const oy = tr ? tr.y : ov.y
      const ow = tr ? tr.w : ov.w
      const oh = tr ? tr.h : ov.h
      const rw = Math.max(4, Math.round(ow * cw))
      const rh = Math.max(4, Math.round(oh * ch))
      const rx = Math.max(0, Math.min(cw - rw, Math.round(ox * cw)))
      const ry = Math.max(0, Math.min(ch - rh, Math.round(oy * ch)))
      return { rx, ry, rw, rh }
    }

    // 1. 局部马赛克（pixelate / blur）先渲染，确保后续贴图与文字可以盖在马赛克上
    for (const ov of active) {
      if (ov.kind !== 'mosaic') continue
      const { rx, ry, rw, rh } = resolveRect(ov)
      if (!this.overlayWorkCanvas) {
        this.overlayWorkCanvas = document.createElement('canvas')
      }
      const work = this.overlayWorkCanvas
      const wCtx = work.getContext('2d')
      if (!wCtx) continue

      const blockPx = Math.max(4, Math.round((Number(ov.intensity ?? 18) || 18) * scale))
      if (ov.mosaic_mode === 'blur') {
        if (work.width !== rw || work.height !== rh) {
          work.width = rw
          work.height = rh
        }
        wCtx.save()
        wCtx.clearRect(0, 0, rw, rh)
        wCtx.filter = `blur(${Math.max(2, Math.round(blockPx * 0.65))}px)`
        wCtx.drawImage(mainCanvas, rx, ry, rw, rh, 0, 0, rw, rh)
        wCtx.restore()
        ctx.save()
        ctx.filter = 'none'
        ctx.beginPath()
        ctx.rect(rx, ry, rw, rh)
        ctx.clip()
        ctx.drawImage(work, rx, ry, rw, rh)
        ctx.restore()
      } else {
        const dw = Math.max(2, Math.round(rw / blockPx))
        const dh = Math.max(2, Math.round(rh / blockPx))
        if (work.width !== dw || work.height !== dh) {
          work.width = dw
          work.height = dh
        }
        wCtx.save()
        wCtx.imageSmoothingEnabled = true
        wCtx.clearRect(0, 0, dw, dh)
        wCtx.drawImage(mainCanvas, rx, ry, rw, rh, 0, 0, dw, dh)
        wCtx.restore()

        ctx.save()
        ctx.filter = 'none'
        ctx.imageSmoothingEnabled = false
        ctx.drawImage(work, 0, 0, dw, dh, rx, ry, rw, rh)
        ctx.restore()
      }
    }

    // 2. 图片贴图
    for (const ov of active) {
      if (ov.kind !== 'sticker' || !ov.resource_id) continue
      const cached = this.mediaCache.get(ov.resource_id)
      if (!cached) {
        void this.ensureMediaLoaded(ov.resource_id, 'image').then((entry) => {
          if (entry && !this.disposed) this.scheduleRender(this.currentTimeMs, false)
        })
        continue
      }
      if (!cached.imageEl || !cached.imageEl.complete || cached.imageEl.naturalWidth <= 0) continue
      const { rx, ry, rw, rh } = resolveRect(ov)
      ctx.save()
      ctx.filter = 'none'
      ctx.globalAlpha = Math.max(0.05, Math.min(1, Number(ov.opacity ?? 1)))
      ctx.drawImage(cached.imageEl, rx, ry, rw, rh)
      ctx.restore()
    }

    // 3. 自由位置文字贴纸
    for (const ov of active) {
      if (ov.kind !== 'text' || !ov.text?.trim()) continue
      const { rx, ry, rw, rh } = resolveRect(ov)
      const cx = rx + rw / 2
      const cy = ry + rh / 2
      const fontSize = Math.max(12, Math.round((Number(ov.font_size ?? 40) || 40) * scale))
      const lines = ov.text.split('\n').slice(0, 4)
      const lineHeight = fontSize * 1.24
      const op = Math.max(0.05, Math.min(1, Number(ov.opacity ?? 1)))
      const bgOp = Math.max(0, Math.min(1, Number(ov.bg_opacity ?? 0)))

      ctx.save()
      ctx.filter = 'none'
      ctx.globalAlpha = op
      ctx.font = `700 ${fontSize}px "PingFang SC", "Microsoft YaHei", "Noto Sans CJK SC", sans-serif`
      ctx.textAlign = 'center'
      ctx.textBaseline = 'middle'

      if (bgOp > 0.05) {
        const maxW = Math.max(...lines.map((l) => ctx.measureText(l).width))
        const padX = 14 * scale
        const padY = 8 * scale
        const boxH = lines.length * lineHeight + padY * 2
        const boxW = maxW + padX * 2
        ctx.save()
        ctx.globalAlpha = op * bgOp
        ctx.fillStyle = ov.bg_color || '#000000'
        ctx.beginPath()
        ctx.roundRect(cx - boxW / 2, cy - boxH / 2, boxW, boxH, 8 * scale)
        ctx.fill()
        ctx.restore()
      }

      const startY = cy - ((lines.length - 1) * lineHeight) / 2
      lines.forEach((line, idx) => {
        const ly = startY + idx * lineHeight
        const sw = Number(ov.stroke_width ?? 2)
        if (sw > 0 && bgOp <= 0.05) {
          ctx.lineWidth = Math.max(1, sw * scale * 2)
          ctx.lineJoin = 'round'
          ctx.strokeStyle = ov.stroke_color || '#000000'
          ctx.strokeText(line, cx, ly)
        }
        ctx.fillStyle = ov.color || '#FFFFFF'
        ctx.fillText(line, cx, ly)
      })
      ctx.restore()
    }
  }

  private drawSubtitles(ctx: CanvasRenderingContext2D, cw: number, ch: number, ms: number) {
    const subs = (this.timeline?.subtitle_clips || []) as TimelineSubtitleClip[]
    if (!subs.length) return
    const active = subs.filter((s) => ms >= s.start_ms && ms <= s.end_ms && s.text.trim())
    if (!active.length) return

    const scale = Math.min(cw, ch) / 540.0
    ctx.save()
    ctx.filter = 'none'
    ctx.textAlign = 'center'
    ctx.textBaseline = 'bottom'

    for (const sub of active) {
      const st = sub.style || { font_size: 32, color: '#FFFFFF', stroke_color: '#000000', stroke_width: 2, bg_opacity: 0.45, y_percent: 86 }
      const fontSize = Math.max(12, Math.round(st.font_size * scale))
      ctx.font = `700 ${fontSize}px "PingFang SC", "Microsoft YaHei", "Noto Sans CJK SC", sans-serif`
      const lines = sub.text.split('\n').slice(0, 3)
      const lineHeight = fontSize * 1.28
      const baseY = ch * (st.y_percent / 100)

      if (st.bg_opacity > 0.05) {
        const maxW = Math.max(...lines.map((l) => ctx.measureText(l).width))
        const padX = 12 * scale
        const padY = 6 * scale
        const boxH = lines.length * lineHeight + padY * 2
        const boxW = maxW + padX * 2
        const boxX = cw / 2 - boxW / 2
        const boxY = baseY - boxH + padY * 0.5
        ctx.fillStyle = `rgba(0, 0, 0, ${st.bg_opacity})`
        ctx.beginPath()
        ctx.roundRect(boxX, boxY, boxW, boxH, 6 * scale)
        ctx.fill()
      }

      lines.forEach((line, idx) => {
        const ly = baseY - (lines.length - 1 - idx) * lineHeight
        if (st.stroke_width > 0 && st.bg_opacity <= 0.05) {
          ctx.lineWidth = Math.max(1, st.stroke_width * scale * 2)
          ctx.lineJoin = 'round'
          ctx.strokeStyle = st.stroke_color || '#000000'
          ctx.strokeText(line, cw / 2, ly)
        }
        ctx.fillStyle = st.color || '#FFFFFF'
        ctx.fillText(line, cw / 2, ly)
      })
    }
    ctx.restore()
  }

  private setBuffering(val: boolean) {
    if (this.buffering !== val) {
      this.buffering = val
      this.emit()
    }
  }

  private resolveClipFit(clip: TimelineVideoClip): TimelineFitMode {
    if (clip.fit_mode === 'cover' || clip.fit_mode === 'contain') return clip.fit_mode
    return this.timeline?.canvas?.fit_mode === 'contain' ? 'contain' : 'cover'
  }

  private syncAudioElementsInventory() {
    const validIds = new Set<string>()
    for (const track of this.timeline?.audio_tracks || []) {
      for (const clip of track.clips) validIds.add(clip.id)
    }
    for (const [cid, el] of this.audioElements.entries()) {
      if (!validIds.has(cid)) {
        el.pause()
        el.removeAttribute('src')
        this.audioElements.delete(cid)
      }
    }
  }

  private syncAudioTracksAt(ms: number, shouldPlay: boolean) {
    for (const track of this.timeline?.audio_tracks || []) {
      const trackMuted = Boolean(track.muted) || track.volume <= 0
      for (const clip of track.clips) {
        const el = this.audioElements.get(clip.id)
        const trimStart = clip.trim_start_ms ?? 0
        const trimEnd = clip.trim_end_ms ?? clip.source_duration_ms ?? 60_000
        const span = Math.max(100, trimEnd - trimStart)
        const inRange = ms >= clip.start_ms && ms < clip.start_ms + span && !trackMuted && (clip.volume ?? 1) > 0

        if (!inRange || !shouldPlay) {
          if (el && !el.paused) el.pause()
          continue
        }

        if (!el) {
          void this.ensureMediaLoaded(clip.resource_id, 'audio').then((entry) => {
            if (!entry || this.disposed) return
            if (!this.audioElements.has(clip.id)) {
              const a = new Audio(entry.url)
              a.preload = 'auto'
              this.audioElements.set(clip.id, a)
            }
          })
          continue
        }

        const elapsed = ms - clip.start_ms
        const remaining = clip.start_ms + span - ms
        let fadeEnv = 1
        const fi = Math.min(Number(clip.fade_in_ms ?? 0), span * 0.48)
        const fo = Math.min(Number(clip.fade_out_ms ?? 0), span * 0.48)
        if (fi > 10 && elapsed < fi) fadeEnv *= Math.max(0, elapsed / fi)
        if (fo > 10 && remaining < fo) fadeEnv *= Math.max(0, remaining / fo)

        el.volume = Math.max(0, Math.min(1, (track.volume ?? 1) * (clip.volume ?? 1) * fadeEnv))
        const targetSec = (trimStart + elapsed) / 1000
        if (Math.abs(el.currentTime - targetSec) > 0.28) {
          try {
            el.currentTime = targetSec
          } catch {
            // ignore
          }
        }
        if (el.paused) {
          void el.play().catch(() => {})
        }
      }
    }
  }

  dispose() {
    this.disposed = true
    this.queuedRender = null
    const resolvers = this.renderResolvers.splice(0, this.renderResolvers.length)
    for (const r of resolvers) r()
    this.pause()
    this.listeners.clear()
    for (const s of Object.values(this.slots)) {
      if (s.el) {
        s.el.pause()
        s.el.removeAttribute('src')
        s.el.load()
      }
    }
    this.slots = { primary: { el: null, resourceId: null }, secondary: { el: null, resourceId: null } }
    for (const el of this.audioElements.values()) {
      el.pause()
      el.removeAttribute('src')
    }
    this.audioElements.clear()
    for (const entry of this.mediaCache.values()) {
      if (entry.isBlobUrl) URL.revokeObjectURL(entry.url)
    }
    this.mediaCache.clear()
  }
}
