import type {
  TimelineAudioTrack,
  TimelineColor,
  TimelineFitMode,
  TimelineKenBurns,
  TimelineOverlayClip,
  TimelineSubtitleClip,
  TimelineSubtitleStyle,
  TimelineTransition,
  TimelineVideoClip,
} from '@/api/modules'
import {
  defaultColor,
  defaultKenBurns,
  defaultSubtitleStyle,
  defaultTransition,
  genClipId,
  IMAGE_MAX_MS,
  IMAGE_MIN_MS,
} from './types'

export type SelectionMode = 'replace' | 'toggle' | 'range'

export interface AudioClipRef {
  trackId: string
  clipId: string
}

export interface BatchVideoClipPatch {
  speed?: number
  image_duration_ms?: number
  muted?: boolean
  volume?: number
  reverse?: boolean
  fit_mode?: 'inherit' | TimelineFitMode
  color?: Partial<TimelineColor>
  ken_burns?: Partial<TimelineKenBurns>
  transition_out?: Partial<TimelineTransition>
}

export function encodeAudioRefKey(trackId: string, clipId: string): string {
  return `${trackId}::${clipId}`
}

export function decodeAudioRefKey(key: string): AudioClipRef {
  const sep = key.indexOf('::')
  if (sep < 0) return { trackId: '', clipId: key }
  return { trackId: key.slice(0, sep), clipId: key.slice(sep + 2) }
}

/**
 * 解析带 Shift/Ctrl 语义的有序多选列表，返回保持轨道顺序的结果与最新锚点。
 */
export function resolveOrderedSelection(
  orderedIds: string[],
  currentSelected: string[],
  anchorId: string | null,
  clickedId: string,
  mode: SelectionMode,
): { selected: string[]; anchorId: string | null } {
  const validSet = new Set(orderedIds)
  if (!validSet.has(clickedId)) {
    const kept = orderedIds.filter((id) => currentSelected.includes(id))
    return { selected: kept, anchorId: anchorId && validSet.has(anchorId) ? anchorId : kept[0] ?? null }
  }

  if (mode === 'replace') {
    return { selected: [clickedId], anchorId: clickedId }
  }

  if (mode === 'toggle') {
    const nextSet = new Set(currentSelected.filter((id) => validSet.has(id)))
    if (nextSet.has(clickedId)) {
      nextSet.delete(clickedId)
      const ordered = orderedIds.filter((id) => nextSet.has(id))
      return {
        selected: ordered,
        anchorId: anchorId === clickedId ? ordered[ordered.length - 1] ?? null : anchorId ?? ordered[0] ?? null,
      }
    }
    nextSet.add(clickedId)
    return {
      selected: orderedIds.filter((id) => nextSet.has(id)),
      anchorId: clickedId,
    }
  }

  // mode === 'range'
  const effectiveAnchor = anchorId && validSet.has(anchorId) ? anchorId : clickedId
  const aIdx = orderedIds.indexOf(effectiveAnchor)
  const bIdx = orderedIds.indexOf(clickedId)
  const lo = Math.min(aIdx, bIdx)
  const hi = Math.max(aIdx, bIdx)
  return {
    selected: orderedIds.slice(lo, hi + 1),
    anchorId: effectiveAnchor,
  }
}

/**
 * 将选中的主画面片段整体拖拽移动到目标位置，保持被选片段之间的相对顺序。
 */
export function moveVideoClipsGroup(
  clips: TimelineVideoClip[],
  selectedIds: string[],
  dragFromIndex: number,
  targetIndex: number,
): TimelineVideoClip[] {
  const len = clips.length
  if (
    dragFromIndex < 0 ||
    dragFromIndex >= len ||
    targetIndex < 0 ||
    targetIndex >= len ||
    dragFromIndex === targetIndex
  ) {
    return clips
  }
  const selectedSet = new Set(selectedIds)
  const dragged = clips[dragFromIndex]
  if (!selectedSet.has(dragged.id) || selectedSet.size <= 1) {
    const next = [...clips]
    const [moved] = next.splice(dragFromIndex, 1)
    next.splice(targetIndex, 0, moved)
    return next
  }

  const moving = clips.filter((c) => selectedSet.has(c.id))
  const remaining = clips.filter((c) => !selectedSet.has(c.id))
  if (!remaining.length) return clips

  const targetClip = clips[targetIndex]
  let insertAt: number
  if (!selectedSet.has(targetClip.id)) {
    const remIdx = remaining.indexOf(targetClip)
    insertAt = targetIndex > dragFromIndex ? remIdx + 1 : remIdx
  } else {
    let nonSelectedCount = 0
    for (let i = 0; i < len; i++) {
      const within = targetIndex > dragFromIndex ? i <= targetIndex : i < targetIndex
      if (within && !selectedSet.has(clips[i].id)) nonSelectedCount++
    }
    insertAt = nonSelectedCount
  }

  const clampedIdx = Math.max(0, Math.min(remaining.length, insertAt))
  return [...remaining.slice(0, clampedIdx), ...moving, ...remaining.slice(clampedIdx)]
}

/**
 * 将选中的主画面片段整体前移、后移、置顶或置底。
 */
export function shiftSelectedVideoClips(
  clips: TimelineVideoClip[],
  selectedIds: string[],
  direction: 'prev' | 'next' | 'start' | 'end',
): TimelineVideoClip[] {
  if (!clips.length) return clips
  const selectedSet = new Set(selectedIds)
  const hasAny = clips.some((c) => selectedSet.has(c.id))
  if (!hasAny) return clips

  if (direction === 'start') {
    const moving = clips.filter((c) => selectedSet.has(c.id))
    const rest = clips.filter((c) => !selectedSet.has(c.id))
    return [...moving, ...rest]
  }
  if (direction === 'end') {
    const moving = clips.filter((c) => selectedSet.has(c.id))
    const rest = clips.filter((c) => !selectedSet.has(c.id))
    return [...rest, ...moving]
  }

  const arr = [...clips]
  if (direction === 'prev') {
    for (let i = 1; i < arr.length; i++) {
      if (selectedSet.has(arr[i].id) && !selectedSet.has(arr[i - 1].id)) {
        const tmp = arr[i - 1]
        arr[i - 1] = arr[i]
        arr[i] = tmp
      }
    }
    return arr
  }

  for (let i = arr.length - 2; i >= 0; i--) {
    if (selectedSet.has(arr[i].id) && !selectedSet.has(arr[i + 1].id)) {
      const tmp = arr[i + 1]
      arr[i + 1] = arr[i]
      arr[i] = tmp
    }
  }
  return arr
}

export function duplicateSelectedVideoClipsInPlace(
  clips: TimelineVideoClip[],
  selectedIds: string[],
  makeId: () => string = () => genClipId('vc'),
): { nextClips: TimelineVideoClip[]; duplicatedIds: string[] } {
  const selectedSet = new Set(selectedIds)
  let lastIdx = -1
  const clones: TimelineVideoClip[] = []
  clips.forEach((c, idx) => {
    if (selectedSet.has(c.id)) {
      lastIdx = idx
      clones.push({ ...JSON.parse(JSON.stringify(c)), id: makeId() })
    }
  })
  if (!clones.length || lastIdx < 0) return { nextClips: clips, duplicatedIds: [] }
  const nextClips = [...clips.slice(0, lastIdx + 1), ...clones, ...clips.slice(lastIdx + 1)]
  return { nextClips, duplicatedIds: clones.map((c) => c.id) }
}

/**
 * 在草稿上批量应用属性修改（变速、静音、倒放、适配模式、调色、图片运镜与转场）。
 */
export function applyBatchVideoPatch(
  clips: TimelineVideoClip[],
  selectedIds: string[],
  patch: BatchVideoClipPatch,
): number {
  const selectedSet = new Set(selectedIds)
  let touched = 0
  clips.forEach((c, idx) => {
    if (!selectedSet.has(c.id)) return
    let changed = false
    if (patch.speed != null && c.media_type === 'video') {
      const safe = Math.max(0.25, Math.min(4.0, Number(patch.speed) || 1.0))
      c.speed = Math.round(safe * 100) / 100
      changed = true
    }
    if (patch.image_duration_ms != null && c.media_type === 'image') {
      c.duration_ms = Math.max(IMAGE_MIN_MS, Math.min(IMAGE_MAX_MS, Math.round(patch.image_duration_ms)))
      changed = true
    }
    if (typeof patch.muted === 'boolean' && c.media_type === 'video') {
      c.muted = patch.muted
      changed = true
    }
    if (patch.volume != null && c.media_type === 'video') {
      c.volume = Math.max(0, Math.min(2, Math.round(Number(patch.volume) * 100) / 100))
      changed = true
    }
    if (typeof patch.reverse === 'boolean' && c.media_type === 'video') {
      c.reverse = patch.reverse
      changed = true
    }
    if (patch.fit_mode) {
      c.fit_mode = patch.fit_mode
      changed = true
    }
    if (patch.color) {
      c.color = { ...defaultColor(), ...(c.color || {}), ...patch.color }
      changed = true
    }
    if (patch.ken_burns && c.media_type === 'image') {
      c.ken_burns = { ...defaultKenBurns(), ...(c.ken_burns || {}), ...patch.ken_burns }
      changed = true
    }
    if (patch.transition_out && idx < clips.length - 1) {
      c.transition_out = { ...defaultTransition(), ...(c.transition_out || {}), ...patch.transition_out }
      changed = true
    }
    if (changed) touched++
  })
  return touched
}

export function computeClampedGroupShiftDelta(startsMs: number[], rawDeltaMs: number): number {
  if (!startsMs.length) return 0
  const minStart = Math.min(...startsMs.map((v) => Math.max(0, Math.round(v))))
  return Math.max(-minStart, Math.round(rawDeltaMs))
}

export function shiftSelectedAudioClips(
  tracks: TimelineAudioTrack[],
  refs: AudioClipRef[],
  rawDeltaMs: number,
): number {
  const keySet = new Set(refs.map((r) => encodeAudioRefKey(r.trackId, r.clipId)))
  const starts: number[] = []
  for (const tr of tracks) {
    for (const c of tr.clips) {
      if (keySet.has(encodeAudioRefKey(tr.id, c.id))) starts.push(c.start_ms)
    }
  }
  const delta = computeClampedGroupShiftDelta(starts, rawDeltaMs)
  if (!starts.length || delta === 0) return 0
  for (const tr of tracks) {
    for (const c of tr.clips) {
      if (keySet.has(encodeAudioRefKey(tr.id, c.id))) {
        c.start_ms = Math.max(0, Math.round(c.start_ms + delta))
      }
    }
  }
  return delta
}

export function shiftSelectedSubtitleClips(
  subtitles: TimelineSubtitleClip[],
  selectedIds: string[],
  rawDeltaMs: number,
): number {
  const set = new Set(selectedIds)
  const starts = subtitles.filter((s) => set.has(s.id)).map((s) => s.start_ms)
  const delta = computeClampedGroupShiftDelta(starts, rawDeltaMs)
  if (!starts.length || delta === 0) return 0
  for (const sc of subtitles) {
    if (!set.has(sc.id)) continue
    const span = Math.max(100, sc.end_ms - sc.start_ms)
    const nextStart = Math.max(0, Math.round(sc.start_ms + delta))
    sc.start_ms = nextStart
    sc.end_ms = nextStart + span
  }
  return delta
}

export function applyBatchAudioPatch(
  tracks: TimelineAudioTrack[],
  refs: AudioClipRef[],
  patch: { volume?: number; fade_in_ms?: number; fade_out_ms?: number },
): number {
  const keySet = new Set(refs.map((r) => encodeAudioRefKey(r.trackId, r.clipId)))
  let touched = 0
  for (const tr of tracks) {
    for (const c of tr.clips) {
      if (!keySet.has(encodeAudioRefKey(tr.id, c.id))) continue
      if (patch.volume != null) c.volume = Math.max(0, Math.min(2, Math.round(Number(patch.volume) * 100) / 100))
      if (patch.fade_in_ms != null) c.fade_in_ms = Math.max(0, Math.min(5000, Math.round(patch.fade_in_ms)))
      if (patch.fade_out_ms != null) c.fade_out_ms = Math.max(0, Math.min(5000, Math.round(patch.fade_out_ms)))
      touched++
    }
  }
  return touched
}

export function applyBatchSubtitleStyle(
  subtitles: TimelineSubtitleClip[],
  selectedIds: string[],
  stylePatch: Partial<TimelineSubtitleStyle>,
): number {
  const set = new Set(selectedIds)
  let touched = 0
  for (const sc of subtitles) {
    if (!set.has(sc.id)) continue
    sc.style = { ...defaultSubtitleStyle(), ...(sc.style || {}), ...stylePatch }
    touched++
  }
  return touched
}

export function shiftSelectedOverlayClips(
  overlays: TimelineOverlayClip[],
  selectedIds: string[],
  rawDeltaMs: number,
): number {
  const set = new Set(selectedIds)
  const starts = overlays.filter((o) => set.has(o.id)).map((o) => o.start_ms)
  const delta = computeClampedGroupShiftDelta(starts, rawDeltaMs)
  if (!starts.length || delta === 0) return 0
  for (const ov of overlays) {
    if (!set.has(ov.id)) continue
    const span = Math.max(100, ov.end_ms - ov.start_ms)
    const nextStart = Math.max(0, Math.round(ov.start_ms + delta))
    ov.start_ms = nextStart
    ov.end_ms = nextStart + span
  }
  return delta
}
