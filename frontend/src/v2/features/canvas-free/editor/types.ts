import type {
  TimelineAspectRatio,
  TimelineAudioClip,
  TimelineColor,
  TimelineColorPreset,
  TimelineJson,
  TimelineKenBurns,
  TimelineKenBurnsPreset,
  TimelineMosaicMode,
  TimelineOverlayKind,
  TimelineSubtitleStyle,
  TimelineTransition,
  TimelineTransitionType,
  TimelineVideoClip,
} from '@/api/modules'

export const IMAGE_MIN_MS = 500
export const IMAGE_MAX_MS = 60_000
export const IMAGE_DEFAULT_MS = 3_000
export const FREEZE_MIN_MS = 500
export const FREEZE_MAX_MS = 10_000
export const TRANSITION_MIN_MS = 200
export const TRANSITION_MAX_MS = 2_000
export const MIN_CLIP_MS = 100
export const DEFAULT_VIDEO_MS = 5_000

export const TRANSITION_LABELS: Record<TimelineTransitionType, string> = {
  none: '无转场',
  crossfade: '叠化溶解',
  fade_black: '淡入黑场',
  slide_left: '向左推片',
  slide_right: '向右推片',
}

export const KEN_BURNS_LABELS: Record<TimelineKenBurnsPreset, string> = {
  zoom_in: '缓慢推进',
  zoom_out: '缓慢拉远',
  pan_left: '向左平移',
  pan_right: '向右平移',
}

export const COLOR_PRESET_LABELS: Record<TimelineColorPreset, { label: string; brightness: number; contrast: number; saturation: number; tint?: string }> = {
  none: { label: '原色', brightness: 0, contrast: 1, saturation: 1 },
  warm: { label: '暖电影', brightness: 0.02, contrast: 1.06, saturation: 1.22, tint: 'rgba(255, 160, 80, 0.14)' },
  cool: { label: '冷赛博', brightness: 0, contrast: 1.08, saturation: 1.08, tint: 'rgba(60, 160, 255, 0.14)' },
  vintage: { label: '复古胶片', brightness: 0.02, contrast: 0.92, saturation: 0.72, tint: 'rgba(210, 170, 100, 0.14)' },
  bw: { label: '黑白影调', brightness: 0, contrast: 1.15, saturation: 0 },
}

export const OVERLAY_KIND_LABELS: Record<TimelineOverlayKind, string> = {
  sticker: '贴图',
  text: '文字',
  mosaic: '局部马赛克',
}

export const MOSAIC_MODE_LABELS: Record<TimelineMosaicMode, string> = {
  pixelate: '像素马赛克',
  blur: '高斯模糊',
}

export function defaultTransition(): TimelineTransition {
  return { type: 'none', duration_ms: 500 }
}

export function defaultKenBurns(): TimelineKenBurns {
  return { enabled: false, preset: 'zoom_in', intensity: 0.15 }
}

export function defaultColor(): TimelineColor {
  return { preset: 'none', brightness: 0, contrast: 1, saturation: 1 }
}

export function defaultSubtitleStyle(): TimelineSubtitleStyle {
  return {
    font_size: 32,
    color: '#FFFFFF',
    stroke_color: '#000000',
    stroke_width: 2,
    bg_opacity: 0.45,
    y_percent: 86,
  }
}

export interface PlacedVideoClip {
  clip: TimelineVideoClip
  index: number
  startMs: number
  endMs: number
  durationMs: number
  transitionOverlapMs: number
}

export function emptyTimelineJson(): TimelineJson {
  return {
    schema_version: 1,
    canvas: { fit_mode: 'cover', background_color: '#000000' },
    video_clips: [],
    audio_tracks: [],
    subtitle_clips: [],
    overlay_clips: [],
  }
}

export function cloneTimelineJson(t: TimelineJson): TimelineJson {
  return JSON.parse(JSON.stringify(t))
}

export function genClipId(prefix: 'vc' | 'ac' | 'at' | 'sc' | 'ov' = 'vc'): string {
  const rand = Math.random().toString(36).slice(2, 8)
  return `${prefix}_${Date.now().toString(36)}_${rand}`
}

export function clampOverlayRect(rect: { x: number; y: number; w: number; h: number }): {
  x: number
  y: number
  w: number
  h: number
} {
  const w = Math.max(0.04, Math.min(1, Number(rect.w) || 0.25))
  const h = Math.max(0.04, Math.min(1, Number(rect.h) || 0.18))
  const x = Math.max(0, Math.min(1 - w, Number(rect.x) || 0))
  const y = Math.max(0, Math.min(1 - h, Number(rect.y) || 0))
  return {
    x: Math.round(x * 10000) / 10000,
    y: Math.round(y * 10000) / 10000,
    w: Math.round(w * 10000) / 10000,
    h: Math.round(h * 10000) / 10000,
  }
}

export function videoClipDurationMs(clip: TimelineVideoClip): number {
  if (clip.media_type === 'image') {
    const raw = Number(clip.duration_ms ?? IMAGE_DEFAULT_MS)
    return Math.max(IMAGE_MIN_MS, Math.min(IMAGE_MAX_MS, Math.round(raw || IMAGE_DEFAULT_MS)))
  }
  const start = Math.max(0, Math.round(Number(clip.trim_start_ms ?? 0)))
  const endRaw = clip.trim_end_ms ?? clip.source_duration_ms
  const span = endRaw == null ? DEFAULT_VIDEO_MS : Math.max(MIN_CLIP_MS, Math.round(Number(endRaw)) - start)
  const speed = Math.max(0.25, Math.min(4.0, Number(clip.speed ?? 1.0) || 1.0))
  const playMs = Math.max(MIN_CLIP_MS, Math.round(span / speed))
  const freezeRaw = Number(clip.freeze_frame_ms ?? 0)
  const freezeMs = freezeRaw > 0 ? Math.max(FREEZE_MIN_MS, Math.min(FREEZE_MAX_MS, Math.round(freezeRaw))) : 0
  return playMs + freezeMs
}

export function audioClipDurationMs(clip: TimelineAudioClip): number {
  const start = Math.max(0, Math.round(Number(clip.trim_start_ms ?? 0)))
  const endRaw = clip.trim_end_ms ?? clip.source_duration_ms
  if (endRaw == null) return DEFAULT_VIDEO_MS
  return Math.max(MIN_CLIP_MS, Math.round(Number(endRaw)) - start)
}

export function computeVideoTrackLayout(clips: TimelineVideoClip[]): PlacedVideoClip[] {
  if (!clips.length) return []
  const durations = clips.map((c) => videoClipDurationMs(c))
  const overlaps: number[] = []
  let prevOv = 0
  for (let i = 0; i < clips.length; i++) {
    if (i >= clips.length - 1) {
      overlaps.push(0)
      continue
    }
    const tr = clips[i].transition_out
    if (!tr || tr.type === 'none') {
      overlaps.push(0)
      prevOv = 0
      continue
    }
    const req = Math.max(TRANSITION_MIN_MS, Math.min(TRANSITION_MAX_MS, Math.round(Number(tr.duration_ms || 500))))
    const maxPair = Math.floor(Math.min(durations[i], durations[i + 1]) * 0.42)
    const availCur = Math.max(0, durations[i] - prevOv - MIN_CLIP_MS)
    const availNxt = Math.max(0, durations[i + 1] - MIN_CLIP_MS)
    let ov = Math.min(req, maxPair, availCur, availNxt)
    if (ov < 150) ov = 0
    overlaps.push(ov)
    prevOv = ov
  }

  let cursor = 0
  return clips.map((clip, index) => {
    const durationMs = durations[index]
    const startMs = cursor
    const endMs = startMs + durationMs
    const transitionOverlapMs = overlaps[index]
    cursor = endMs - transitionOverlapMs
    return {
      clip,
      index,
      startMs,
      endMs,
      durationMs,
      transitionOverlapMs,
    }
  })
}

export function totalTimelineDurationMs(timeline: TimelineJson): number {
  const placed = computeVideoTrackLayout(timeline.video_clips || [])
  return placed.length ? placed[placed.length - 1].endMs : 0
}

export function clampVideoTrim(
  clip: TimelineVideoClip,
  nextStartMs: number,
  nextEndMs: number,
): { trim_start_ms: number; trim_end_ms: number } {
  const maxDur = clip.source_duration_ms && clip.source_duration_ms > 0 ? clip.source_duration_ms : null
  let start = Math.max(0, Math.round(nextStartMs))
  let end = Math.max(start + MIN_CLIP_MS, Math.round(nextEndMs))
  if (maxDur != null) {
    start = Math.min(start, Math.max(0, maxDur - MIN_CLIP_MS))
    end = Math.min(maxDur, Math.max(start + MIN_CLIP_MS, end))
  }
  return { trim_start_ms: start, trim_end_ms: end }
}

export function formatTimecode(ms: number): string {
  const clamped = Math.max(0, Math.round(ms))
  const totalSec = Math.floor(clamped / 1000)
  const mins = Math.floor(totalSec / 60)
  const secs = totalSec % 60
  const tenths = Math.floor((clamped % 1000) / 100)
  return `${String(mins).padStart(2, '0')}:${String(secs).padStart(2, '0')}.${tenths}`
}

export function previewCanvasSize(
  aspectRatio: TimelineAspectRatio,
  firstDims?: { width?: number | null; height?: number | null } | null,
): { width: number; height: number } {
  if (aspectRatio === '9:16') return { width: 540, height: 960 }
  if (aspectRatio === '1:1') return { width: 640, height: 640 }
  if (aspectRatio === 'source' && firstDims?.width && firstDims?.height) {
    const ratio = firstDims.width / firstDims.height
    const shortSide = 540
    if (ratio >= 1) return { width: Math.round((shortSide * ratio) / 2) * 2, height: shortSide }
    return { width: shortSide, height: Math.round((shortSide / ratio) / 2) * 2 }
  }
  return { width: 960, height: 540 }
}

export interface TimelineSourceNodeCandidate {
  nodeId: string
  persistedNodeId: number | null
  resourceId: number
  mediaType: 'video' | 'image' | 'audio'
  title: string
}
