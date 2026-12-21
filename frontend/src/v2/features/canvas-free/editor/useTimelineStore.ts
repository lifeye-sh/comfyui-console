import { computed, markRaw, onScopeDispose, ref, shallowRef } from 'vue'
import {
  freeCanvasTimelineApi,
  type FreeCanvasTimeline,
  type FreeCanvasTimelineRender,
  type TimelineAspectRatio,
  type TimelineAudioClip,
  type TimelineColor,
  type TimelineFitMode,
  type TimelineJson,
  type TimelineKenBurns,
  type TimelineOverlayClip,
  type TimelineResolutionPreset,
  type TimelineSubtitleClip,
  type TimelineSubtitleStyle,
  type TimelineTransition,
  type TimelineVideoClip,
} from '@/api/modules'
import type { ResourceItem } from '@/v2/features/assets/model'
import { toast } from '@/v2/composables/useFeedback'
import { getResourceMetaCached } from '../canvasResourceCache'
import {
  clampOverlayRect,
  clampVideoTrim,
  cloneTimelineJson,
  computeVideoTrackLayout,
  defaultColor,
  defaultKenBurns,
  defaultSubtitleStyle,
  defaultTransition,
  DEFAULT_VIDEO_MS,
  emptyTimelineJson,
  FREEZE_MAX_MS,
  FREEZE_MIN_MS,
  genClipId,
  IMAGE_DEFAULT_MS,
  IMAGE_MAX_MS,
  IMAGE_MIN_MS,
  MIN_CLIP_MS,
  totalTimelineDurationMs,
  type TimelineSourceNodeCandidate,
} from './types'

import {
  applyBatchAudioPatch,
  applyBatchSubtitleStyle,
  applyBatchVideoPatch,
  decodeAudioRefKey,
  duplicateSelectedVideoClipsInPlace,
  encodeAudioRefKey,
  moveVideoClipsGroup,
  resolveOrderedSelection,
  shiftSelectedAudioClips,
  shiftSelectedOverlayClips,
  shiftSelectedSubtitleClips,
  shiftSelectedVideoClips,
  type AudioClipRef,
  type BatchVideoClipPatch,
  type SelectionMode,
} from './batchOps'

export type { AudioClipRef, BatchVideoClipPatch, SelectionMode }

export type EditorSelection =
  | { kind: 'video'; clipId: string }
  | { kind: 'transition'; clipId: string }
  | { kind: 'audio'; trackId: string; clipId: string }
  | { kind: 'subtitle'; clipId: string }
  | { kind: 'overlay'; clipId: string }
  | null

export interface ClipReplacementCandidate {
  clipId: string
  newResourceId: number
  newSourceNodeId: number
  mediaType: 'video' | 'image'
  title: string
  reason: 'node_updated' | 'sibling_regenerated'
}

export interface CanvasNodeEdgeInput {
  nodes: Array<{ id: string; kind: string; payload: Record<string, any> }>
  edges: Array<{ source: string; target: string }>
}

interface SnapshotState {
  label: string
  aspectRatio: TimelineAspectRatio
  fps: 24 | 30
  resolutionPreset: TimelineResolutionPreset
  timeline: TimelineJson
}

const MAX_UNDO = 50

export function useTimelineStore() {
  const boardId = ref<number | null>(null)
  const timelines = ref<FreeCanvasTimeline[]>([])
  const activeTimelineId = ref<number | null>(null)
  const loading = ref(false)
  const loaded = ref(false)
  const saving = ref(false)
  const saveError = ref('')

  // Editable draft state
  const title = ref('主时间轴')
  const aspectRatio = ref<TimelineAspectRatio>('16:9')
  const fps = ref<24 | 30>(30)
  const resolutionPreset = ref<TimelineResolutionPreset>('1080p')
  const lockVersion = ref(0)
  const timeline = ref<TimelineJson>(emptyTimelineJson())

  // UI selection / playback sync (supports single + multi-selection)
  const _selection = ref<EditorSelection>(null)
  const selectedVideoIds = ref<string[]>([])
  const selectedAudioRefs = ref<AudioClipRef[]>([])
  const selectedSubtitleIds = ref<string[]>([])
  const selectedOverlayIds = ref<string[]>([])
  const selectionAnchorVideoId = ref<string | null>(null)
  const selectionAnchorAudioKey = ref<string | null>(null)
  const selectionAnchorSubtitleId = ref<string | null>(null)
  const selectionAnchorOverlayId = ref<string | null>(null)

  const selectedVideoIdSet = computed(() => new Set(selectedVideoIds.value))
  const selectedAudioKeySet = computed(() => new Set(selectedAudioRefs.value.map((r) => encodeAudioRefKey(r.trackId, r.clipId))))
  const selectedSubtitleIdSet = computed(() => new Set(selectedSubtitleIds.value))
  const selectedOverlayIdSet = computed(() => new Set(selectedOverlayIds.value))
  const totalSelectedCount = computed(
    () =>
      selectedVideoIds.value.length +
      selectedAudioRefs.value.length +
      selectedSubtitleIds.value.length +
      selectedOverlayIds.value.length,
  )
  const isBatchSelection = computed(() => totalSelectedCount.value > 1)

  const selection = computed<EditorSelection>({
    get: (): EditorSelection => {
      if (totalSelectedCount.value > 1) return null
      if (totalSelectedCount.value === 1) {
        if (selectedVideoIds.value.length === 1) return { kind: 'video', clipId: selectedVideoIds.value[0] }
        if (selectedAudioRefs.value.length === 1) {
          return {
            kind: 'audio',
            trackId: selectedAudioRefs.value[0].trackId,
            clipId: selectedAudioRefs.value[0].clipId,
          }
        }
        if (selectedSubtitleIds.value.length === 1) return { kind: 'subtitle', clipId: selectedSubtitleIds.value[0] }
        if (selectedOverlayIds.value.length === 1) return { kind: 'overlay', clipId: selectedOverlayIds.value[0] }
      }
      return _selection.value
    },
    set: (val: EditorSelection) => {
      _selection.value = val
      if (!val) {
        selectedVideoIds.value = []
        selectedAudioRefs.value = []
        selectedSubtitleIds.value = []
        selectedOverlayIds.value = []
        selectionAnchorVideoId.value = null
        selectionAnchorAudioKey.value = null
        selectionAnchorSubtitleId.value = null
        selectionAnchorOverlayId.value = null
        return
      }
      if (val.kind === 'video') {
        selectedVideoIds.value = [val.clipId]
        selectedAudioRefs.value = []
        selectedSubtitleIds.value = []
        selectedOverlayIds.value = []
        selectionAnchorVideoId.value = val.clipId
        selectionAnchorAudioKey.value = null
        selectionAnchorSubtitleId.value = null
        selectionAnchorOverlayId.value = null
      } else if (val.kind === 'transition') {
        selectedVideoIds.value = []
        selectedAudioRefs.value = []
        selectedSubtitleIds.value = []
        selectedOverlayIds.value = []
        selectionAnchorVideoId.value = null
        selectionAnchorAudioKey.value = null
        selectionAnchorSubtitleId.value = null
        selectionAnchorOverlayId.value = null
      } else if (val.kind === 'audio') {
        selectedVideoIds.value = []
        selectedAudioRefs.value = [{ trackId: val.trackId, clipId: val.clipId }]
        selectedSubtitleIds.value = []
        selectedOverlayIds.value = []
        selectionAnchorVideoId.value = null
        selectionAnchorAudioKey.value = encodeAudioRefKey(val.trackId, val.clipId)
        selectionAnchorSubtitleId.value = null
        selectionAnchorOverlayId.value = null
      } else if (val.kind === 'subtitle') {
        selectedVideoIds.value = []
        selectedAudioRefs.value = []
        selectedSubtitleIds.value = [val.clipId]
        selectedOverlayIds.value = []
        selectionAnchorVideoId.value = null
        selectionAnchorAudioKey.value = null
        selectionAnchorSubtitleId.value = val.clipId
        selectionAnchorOverlayId.value = null
      } else if (val.kind === 'overlay') {
        selectedVideoIds.value = []
        selectedAudioRefs.value = []
        selectedSubtitleIds.value = []
        selectedOverlayIds.value = [val.clipId]
        selectionAnchorVideoId.value = null
        selectionAnchorAudioKey.value = null
        selectionAnchorSubtitleId.value = null
        selectionAnchorOverlayId.value = val.clipId
      }
    },
  })

  const selectedClipId = computed<string | null>({
    get: () =>
      selection.value?.kind === 'video' || selection.value?.kind === 'transition' ? selection.value.clipId : null,
    set: (clipId) => {
      selection.value = clipId ? { kind: 'video', clipId } : null
    },
  })
  const editorDockOpen = ref(false)
  const editorFullscreen = ref(false)
  const exportModalOpen = ref(false)

  // Undo / Redo（shallowRef + markRaw 避免 Vue 递归深度代理 50 份完整时间线历史快照）
  const undoStack = shallowRef<SnapshotState[]>([])
  const redoStack = shallowRef<SnapshotState[]>([])
  let lastMutateLabel = ''
  let lastMutateAt = 0
  const MUTATE_COALESCE_MS = 450

  // Canvas <-> Timeline smart replacement candidates
  const replacementCandidates = ref<Map<string, ClipReplacementCandidate>>(new Map())

  // Render jobs
  const renders = ref<FreeCanvasTimelineRender[]>([])
  const activeRender = computed(() =>
    renders.value.find((r) => r.status === 'queued' || r.status === 'running') || null,
  )

  const layout = computed(() => computeVideoTrackLayout(timeline.value.video_clips))
  const durationMs = computed(() => totalTimelineDurationMs(timeline.value))
  const selectedClip = computed(
    () => timeline.value.video_clips.find((c) => c.id === selectedClipId.value) || null,
  )
  const selectedVideoClips = computed(() =>
    timeline.value.video_clips.filter((c) => selectedVideoIdSet.value.has(c.id)),
  )
  const selectedAudio = computed(() => {
    const sel = selection.value
    if (sel?.kind !== 'audio') return null
    const track = timeline.value.audio_tracks.find((t) => t.id === sel.trackId)
    const clip = track?.clips.find((c) => c.id === sel.clipId)
    return track && clip ? { track, clip } : null
  })
  const selectedAudioItems = computed(() => {
    const keys = selectedAudioKeySet.value
    const out: Array<{ track: TimelineJson['audio_tracks'][number]; clip: TimelineAudioClip }> = []
    for (const track of timeline.value.audio_tracks) {
      for (const clip of track.clips) {
        if (keys.has(encodeAudioRefKey(track.id, clip.id))) out.push({ track, clip })
      }
    }
    return out
  })
  const selectedSubtitle = computed(() => {
    const sel = selection.value
    if (sel?.kind !== 'subtitle') return null
    return timeline.value.subtitle_clips.find((s) => s.id === sel.clipId) || null
  })
  const selectedSubtitles = computed(() =>
    timeline.value.subtitle_clips.filter((s) => selectedSubtitleIdSet.value.has(s.id)),
  )
  const overlayClips = computed(() => timeline.value.overlay_clips || [])
  const selectedOverlay = computed(() => {
    const sel = selection.value
    if (sel?.kind !== 'overlay') return null
    return overlayClips.value.find((o) => o.id === sel.clipId) || null
  })
  const selectedOverlays = computed(() =>
    overlayClips.value.filter((o) => selectedOverlayIdSet.value.has(o.id)),
  )

  /**
   * 映射画布持久化节点 ID -> 在当前时间轴主画面轨出现的 1-based 序号列表，
   * 供画布 ContentNode 渲染「🎬 #1」角标。
   */
  const nodeClipRanks = computed(() => {
    const map = new Map<number, number[]>()
    timeline.value.video_clips.forEach((clip, idx) => {
      if (clip.source_node_id && clip.source_node_id > 0) {
        const list = map.get(clip.source_node_id) || []
        list.push(idx + 1)
        map.set(clip.source_node_id, list)
      }
    })
    for (const track of timeline.value.audio_tracks) {
      for (const clip of track.clips) {
        if (clip.source_node_id && clip.source_node_id > 0 && !map.has(clip.source_node_id)) {
          map.set(clip.source_node_id, [0]) // 0 表示已入音频轨
        }
      }
    }
    return map
  })

  let saveTimer: ReturnType<typeof setTimeout> | null = null
  let dirty = false
  let pollTimer: ReturnType<typeof setTimeout> | null = null
  let loadSeq = 0
  let flushPromise: Promise<boolean> = Promise.resolve(true)
  const onRenderCompletedCallbacks = new Set<(render: FreeCanvasTimelineRender) => void>()

  function onRenderCompleted(cb: (render: FreeCanvasTimelineRender) => void) {
    onRenderCompletedCallbacks.add(cb)
    return () => onRenderCompletedCallbacks.delete(cb)
  }

  function pruneSelectionToTimeline() {
    const vSet = new Set(timeline.value.video_clips.map((c) => c.id))
    selectedVideoIds.value = selectedVideoIds.value.filter((id) => vSet.has(id))
    if (selectionAnchorVideoId.value && !vSet.has(selectionAnchorVideoId.value)) {
      selectionAnchorVideoId.value = selectedVideoIds.value[0] ?? null
    }
    const aKeys = new Set<string>()
    for (const tr of timeline.value.audio_tracks) {
      for (const c of tr.clips) aKeys.add(encodeAudioRefKey(tr.id, c.id))
    }
    selectedAudioRefs.value = selectedAudioRefs.value.filter((r) => aKeys.has(encodeAudioRefKey(r.trackId, r.clipId)))
    if (selectionAnchorAudioKey.value && !aKeys.has(selectionAnchorAudioKey.value)) {
      selectionAnchorAudioKey.value = selectedAudioRefs.value[0]
        ? encodeAudioRefKey(selectedAudioRefs.value[0].trackId, selectedAudioRefs.value[0].clipId)
        : null
    }
    const sSet = new Set(timeline.value.subtitle_clips.map((s) => s.id))
    selectedSubtitleIds.value = selectedSubtitleIds.value.filter((id) => sSet.has(id))
    if (selectionAnchorSubtitleId.value && !sSet.has(selectionAnchorSubtitleId.value)) {
      selectionAnchorSubtitleId.value = selectedSubtitleIds.value[0] ?? null
    }
    const oSet = new Set((timeline.value.overlay_clips || []).map((o) => o.id))
    selectedOverlayIds.value = selectedOverlayIds.value.filter((id) => oSet.has(id))
    if (selectionAnchorOverlayId.value && !oSet.has(selectionAnchorOverlayId.value)) {
      selectionAnchorOverlayId.value = selectedOverlayIds.value[0] ?? null
    }
    if (_selection.value?.kind === 'transition' && !vSet.has(_selection.value.clipId)) {
      _selection.value = null
    }
  }

  function applyLoadedTimeline(t: FreeCanvasTimeline) {
    activeTimelineId.value = t.id
    title.value = t.title
    aspectRatio.value = t.aspect_ratio
    fps.value = t.fps
    resolutionPreset.value = t.resolution_preset
    lockVersion.value = t.lock_version
    const raw = t.timeline || emptyTimelineJson()
    timeline.value = {
      ...emptyTimelineJson(),
      ...raw,
      canvas: { ...emptyTimelineJson().canvas, ...(raw.canvas || {}) },
      video_clips: Array.isArray(raw.video_clips) ? raw.video_clips : [],
      audio_tracks: Array.isArray(raw.audio_tracks) ? raw.audio_tracks : [],
      subtitle_clips: Array.isArray(raw.subtitle_clips) ? raw.subtitle_clips : [],
      overlay_clips: Array.isArray(raw.overlay_clips) ? raw.overlay_clips : [],
    }
    undoStack.value = []
    redoStack.value = []
    dirty = false
    saveError.value = ''
    pruneSelectionToTimeline()
    if (totalSelectedCount.value === 0 && _selection.value?.kind !== 'transition' && timeline.value.video_clips[0]) {
      selection.value = { kind: 'video', clipId: timeline.value.video_clips[0].id }
    }
  }

  async function loadForBoard(nextBoardId: number | null) {
    if (saveTimer) {
      clearTimeout(saveTimer)
      saveTimer = null
    }
    if (pollTimer) {
      clearTimeout(pollTimer)
      pollTimer = null
    }
    boardId.value = nextBoardId
    renders.value = []
    if (!nextBoardId) {
      timelines.value = []
      activeTimelineId.value = null
      timeline.value = emptyTimelineJson()
      loaded.value = false
      return
    }
    const seq = ++loadSeq
    loading.value = true
    try {
      const list = await freeCanvasTimelineApi.list(nextBoardId)
      if (seq !== loadSeq) return
      timelines.value = list
      const chosen = list.find((item) => item.is_default) || list[0]
      if (chosen) {
        applyLoadedTimeline(chosen)
        await refreshRenders()
      }
      loaded.value = true
    } catch (e: any) {
      if (seq === loadSeq) {
        saveError.value = e?.response?.data?.message || e?.message || '时间轴加载失败'
      }
    } finally {
      if (seq === loadSeq) loading.value = false
    }
  }

  async function ensureLoaded(): Promise<boolean> {
    if (loaded.value && activeTimelineId.value) return true
    if (!boardId.value) return false
    await loadForBoard(boardId.value)
    return !!activeTimelineId.value
  }

  function captureSnapshot(label: string): SnapshotState {
    return markRaw({
      label,
      aspectRatio: aspectRatio.value,
      fps: fps.value,
      resolutionPreset: resolutionPreset.value,
      timeline: cloneTimelineJson(timeline.value),
    })
  }

  function restoreSnapshot(snap: SnapshotState) {
    aspectRatio.value = snap.aspectRatio
    fps.value = snap.fps
    resolutionPreset.value = snap.resolutionPreset
    timeline.value = cloneTimelineJson(snap.timeline)
    pruneSelectionToTimeline()
    if (totalSelectedCount.value === 0 && _selection.value?.kind !== 'transition' && timeline.value.video_clips[0]) {
      selection.value = { kind: 'video', clipId: timeline.value.video_clips[0].id }
    }
    markDirty()
  }

  function mutate(label: string, fn: (draft: TimelineJson) => void) {
    const now = performance.now()
    // 450ms 内相同标签的高频连续变更（如滑块拖动）合并为同一步撤销，跳过重复整时间线深拷贝
    if (label !== lastMutateLabel || now - lastMutateAt > MUTATE_COALESCE_MS || undoStack.value.length === 0) {
      undoStack.value = [...undoStack.value.slice(-(MAX_UNDO - 1)), captureSnapshot(label)]
      redoStack.value = []
    }
    lastMutateLabel = label
    lastMutateAt = now
    const next = cloneTimelineJson(timeline.value)
    fn(next)
    timeline.value = next
    markDirty()
  }

  function undo(): boolean {
    if (!undoStack.value.length) return false
    const prev = undoStack.value[undoStack.value.length - 1]
    undoStack.value = undoStack.value.slice(0, -1)
    lastMutateLabel = ''
    lastMutateAt = 0
    redoStack.value = [...redoStack.value, captureSnapshot(prev.label)]
    restoreSnapshot(prev)
    return true
  }

  function redo(): boolean {
    if (!redoStack.value.length) return false
    const next = redoStack.value[redoStack.value.length - 1]
    redoStack.value = redoStack.value.slice(0, -1)
    lastMutateLabel = ''
    lastMutateAt = 0
    undoStack.value = [...undoStack.value, captureSnapshot(next.label)]
    restoreSnapshot(next)
    return true
  }

  function markDirty() {
    dirty = true
    saveError.value = ''
    scheduleSave()
  }

  function scheduleSave() {
    if (saveTimer) clearTimeout(saveTimer)
    saveTimer = setTimeout(() => {
      saveTimer = null
      void saveNow()
    }, 650)
  }

  async function saveNow(): Promise<boolean> {
    if (saveTimer) {
      clearTimeout(saveTimer)
      saveTimer = null
    }
    if (!dirty || !boardId.value || !activeTimelineId.value) return true
    const run = async (): Promise<boolean> => {
      if (!dirty || !boardId.value || !activeTimelineId.value) return true
      saving.value = true
      saveError.value = ''
      const bId = boardId.value
      const tId = activeTimelineId.value
      const sendingVersion = lockVersion.value
      const payload = {
        lock_version: sendingVersion,
        title: title.value,
        aspect_ratio: aspectRatio.value,
        fps: fps.value,
        resolution_preset: resolutionPreset.value,
        timeline: timeline.value,
      }
      dirty = false
      try {
        const saved = await freeCanvasTimelineApi.patch(bId, tId, payload)
        if (boardId.value === bId && activeTimelineId.value === tId) {
          lockVersion.value = saved.lock_version
          timelines.value = timelines.value.map((x) => (x.id === saved.id ? saved : x))
        }
        if (dirty) return await saveNow()
        return true
      } catch (e: any) {
        if (e?.response?.status === 409) {
          // Reload remote lock_version, reapply local timeline safely
          try {
            const fresh = await freeCanvasTimelineApi.get(bId, tId)
            const retried = await freeCanvasTimelineApi.patch(bId, tId, {
              ...payload,
              lock_version: fresh.lock_version,
            })
            if (boardId.value === bId && activeTimelineId.value === tId) {
              lockVersion.value = retried.lock_version
              timelines.value = timelines.value.map((x) => (x.id === retried.id ? retried : x))
            }
            return true
          } catch (retryErr: any) {
            dirty = true
            saveError.value = retryErr?.response?.data?.message || '保存冲突，请重试'
            return false
          }
        }
        dirty = true
        saveError.value = e?.response?.data?.message || e?.message || '时间轴保存失败'
        return false
      } finally {
        saving.value = false
      }
    }
    flushPromise = flushPromise.then(run, run)
    return flushPromise
  }

  async function switchVersion(targetId: number) {
    if (!boardId.value || targetId === activeTimelineId.value) return
    await saveNow()
    const got = await freeCanvasTimelineApi.get(boardId.value, targetId)
    await freeCanvasTimelineApi.patch(boardId.value, targetId, { is_default: true, lock_version: got.lock_version })
    timelines.value = await freeCanvasTimelineApi.list(boardId.value)
    const fresh = timelines.value.find((x) => x.id === targetId) || got
    applyLoadedTimeline(fresh)
    await refreshRenders()
  }

  async function createVersion(opts?: { title?: string; duplicate?: boolean; aspect_ratio?: TimelineAspectRatio }) {
    if (!boardId.value) return
    await saveNow()
    const created = await freeCanvasTimelineApi.create(boardId.value, {
      title: opts?.title,
      duplicate_from_id: opts?.duplicate ? activeTimelineId.value : null,
      aspect_ratio: opts?.aspect_ratio || aspectRatio.value,
    })
    const updated = await freeCanvasTimelineApi.patch(boardId.value, created.id, {
      is_default: true,
      lock_version: created.lock_version,
    })
    timelines.value = await freeCanvasTimelineApi.list(boardId.value)
    applyLoadedTimeline(updated)
    await refreshRenders()
    toast.success(`已新建并切换到「${updated.title}」`)
  }

  async function renameActiveVersion(nextTitle: string) {
    const trimmed = nextTitle.trim()
    if (!trimmed || !boardId.value || !activeTimelineId.value) return
    title.value = trimmed
    dirty = true
    await saveNow()
  }

  async function deleteVersion(targetId: number) {
    if (!boardId.value || timelines.value.length <= 1) {
      toast.warn('至少保留一个剪辑版本')
      return
    }
    await freeCanvasTimelineApi.remove(boardId.value, targetId)
    timelines.value = await freeCanvasTimelineApi.list(boardId.value)
    const fallback = timelines.value.find((x) => x.is_default) || timelines.value[0]
    if (fallback) applyLoadedTimeline(fallback)
    await refreshRenders()
    toast.success('已删除剪辑版本')
  }

  async function addNodesToTimeline(items: TimelineSourceNodeCandidate[]) {
    if (!items.length || !(await ensureLoaded())) return
    const metas = await Promise.all(
      items.map((item) => getResourceMetaCached(item.resourceId).catch(() => null)),
    )
    let addedVideo = 0
    let addedImage = 0
    let addedAudio = 0
    let firstAddedId: string | null = null

    mutate(`加入 ${items.length} 个片段`, (draft) => {
      for (let i = 0; i < items.length; i++) {
        const item = items[i]
        const meta = metas[i]
        const durMs = meta?.duration && Number(meta.duration) > 0 ? Math.round(Number(meta.duration) * 1000) : null
        if (item.mediaType === 'audio') {
          let bgmTrack = draft.audio_tracks[0]
          if (!bgmTrack) {
            bgmTrack = { id: genClipId('at'), name: 'BGM / 音频', role: 'bgm', muted: false, volume: 0.85, clips: [] }
            draft.audio_tracks.push(bgmTrack)
          }
          const lastEnd = bgmTrack.clips.reduce((acc, c) => {
            const span = Math.max(MIN_CLIP_MS, (c.trim_end_ms ?? c.source_duration_ms ?? DEFAULT_VIDEO_MS) - (c.trim_start_ms ?? 0))
            return Math.max(acc, c.start_ms + span)
          }, 0)
          bgmTrack.clips.push({
            id: genClipId('ac'),
            resource_id: item.resourceId,
            source_node_id: item.persistedNodeId,
            title: item.title,
            start_ms: lastEnd,
            trim_start_ms: 0,
            trim_end_ms: durMs ?? null,
            source_duration_ms: durMs,
            volume: 1.0,
          })
          addedAudio++
        } else if (item.mediaType === 'image') {
          const cid = genClipId('vc')
          if (!firstAddedId) firstAddedId = cid
          draft.video_clips.push({
            id: cid,
            media_type: 'image',
            resource_id: item.resourceId,
            source_node_id: item.persistedNodeId,
            title: item.title,
            duration_ms: IMAGE_DEFAULT_MS,
            volume: 1.0,
            muted: false,
            fit_mode: 'inherit',
          })
          addedImage++
        } else {
          const cid = genClipId('vc')
          if (!firstAddedId) firstAddedId = cid
          const safeDur = durMs ?? DEFAULT_VIDEO_MS
          draft.video_clips.push({
            id: cid,
            media_type: 'video',
            resource_id: item.resourceId,
            source_node_id: item.persistedNodeId,
            title: item.title,
            source_duration_ms: safeDur,
            trim_start_ms: 0,
            trim_end_ms: safeDur,
            volume: 1.0,
            muted: false,
            fit_mode: 'inherit',
          })
          addedVideo++
        }
      }
    })

    if (firstAddedId) selectedClipId.value = firstAddedId
    editorDockOpen.value = true
    const parts: string[] = []
    if (addedVideo) parts.push(`${addedVideo} 段视频`)
    if (addedImage) parts.push(`${addedImage} 张图片`)
    if (addedAudio) parts.push(`${addedAudio} 段音频`)
    if (parts.length) toast.success(`已加入剪辑：${parts.join('、')}`)
  }

  async function addLibraryResources(items: ResourceItem[], mediaType: 'video' | 'image' | 'audio') {
    await addNodesToTimeline(
      items.map((r) => ({
        nodeId: '',
        persistedNodeId: null,
        resourceId: r.id,
        mediaType,
        title: r.filename,
      })),
    )
  }

  function isVideoClipSelected(clipId: string): boolean {
    return selectedVideoIdSet.value.has(clipId)
  }

  function isAudioClipSelected(trackId: string, clipId: string): boolean {
    return selectedAudioKeySet.value.has(encodeAudioRefKey(trackId, clipId))
  }

  function isSubtitleClipSelected(clipId: string): boolean {
    return selectedSubtitleIdSet.value.has(clipId)
  }

  function isOverlayClipSelected(clipId: string): boolean {
    return selectedOverlayIdSet.value.has(clipId)
  }

  function clearSelection() {
    selection.value = null
  }

  function selectVideoClip(clipId: string, mode: SelectionMode = 'replace') {
    const orderedIds = timeline.value.video_clips.map((c) => c.id)
    if (mode === 'replace') {
      selection.value = { kind: 'video', clipId }
      return
    }
    const res = resolveOrderedSelection(
      orderedIds,
      selectedVideoIds.value,
      selectionAnchorVideoId.value,
      clipId,
      mode,
    )
    selectedAudioRefs.value = []
    selectedSubtitleIds.value = []
    selectedOverlayIds.value = []
    selectionAnchorAudioKey.value = null
    selectionAnchorSubtitleId.value = null
    selectionAnchorOverlayId.value = null
    selectedVideoIds.value = res.selected
    selectionAnchorVideoId.value = res.anchorId
    _selection.value = res.selected.length === 1 ? { kind: 'video', clipId: res.selected[0] } : null
  }

  function selectAudioClip(trackId: string, clipId: string, mode: SelectionMode = 'replace') {
    if (mode === 'replace') {
      selection.value = { kind: 'audio', trackId, clipId }
      return
    }
    const orderedKeys: string[] = []
    for (const tr of timeline.value.audio_tracks) {
      for (const c of tr.clips) orderedKeys.push(encodeAudioRefKey(tr.id, c.id))
    }
    const clickedKey = encodeAudioRefKey(trackId, clipId)
    const curKeys = selectedAudioRefs.value.map((r) => encodeAudioRefKey(r.trackId, r.clipId))
    const res = resolveOrderedSelection(orderedKeys, curKeys, selectionAnchorAudioKey.value, clickedKey, mode)
    selectedVideoIds.value = []
    selectedSubtitleIds.value = []
    selectedOverlayIds.value = []
    selectionAnchorVideoId.value = null
    selectionAnchorSubtitleId.value = null
    selectionAnchorOverlayId.value = null
    selectedAudioRefs.value = res.selected.map(decodeAudioRefKey)
    selectionAnchorAudioKey.value = res.anchorId
    _selection.value =
      selectedAudioRefs.value.length === 1
        ? { kind: 'audio', trackId: selectedAudioRefs.value[0].trackId, clipId: selectedAudioRefs.value[0].clipId }
        : null
  }

  function selectSubtitleClip(clipId: string, mode: SelectionMode = 'replace') {
    if (mode === 'replace') {
      selection.value = { kind: 'subtitle', clipId }
      return
    }
    const orderedIds = [...timeline.value.subtitle_clips]
      .sort((a, b) => a.start_ms - b.start_ms)
      .map((s) => s.id)
    const res = resolveOrderedSelection(
      orderedIds,
      selectedSubtitleIds.value,
      selectionAnchorSubtitleId.value,
      clipId,
      mode,
    )
    selectedVideoIds.value = []
    selectedAudioRefs.value = []
    selectedOverlayIds.value = []
    selectionAnchorVideoId.value = null
    selectionAnchorAudioKey.value = null
    selectionAnchorOverlayId.value = null
    selectedSubtitleIds.value = res.selected
    selectionAnchorSubtitleId.value = res.anchorId
    _selection.value = res.selected.length === 1 ? { kind: 'subtitle', clipId: res.selected[0] } : null
  }

  function selectOverlayClip(clipId: string, mode: SelectionMode = 'replace') {
    if (mode === 'replace') {
      selection.value = { kind: 'overlay', clipId }
      return
    }
    const orderedIds = [...overlayClips.value]
      .sort((a, b) => a.start_ms - b.start_ms)
      .map((o) => o.id)
    const res = resolveOrderedSelection(
      orderedIds,
      selectedOverlayIds.value,
      selectionAnchorOverlayId.value,
      clipId,
      mode,
    )
    selectedVideoIds.value = []
    selectedAudioRefs.value = []
    selectedSubtitleIds.value = []
    selectionAnchorVideoId.value = null
    selectionAnchorAudioKey.value = null
    selectionAnchorSubtitleId.value = null
    selectedOverlayIds.value = res.selected
    selectionAnchorOverlayId.value = res.anchorId
    _selection.value = res.selected.length === 1 ? { kind: 'overlay', clipId: res.selected[0] } : null
  }

  function selectAllVideoClips() {
    const ids = timeline.value.video_clips.map((c) => c.id)
    if (!ids.length) {
      clearSelection()
      return
    }
    selectedVideoIds.value = ids
    selectedAudioRefs.value = []
    selectedSubtitleIds.value = []
    selectedOverlayIds.value = []
    selectionAnchorVideoId.value = ids[0]
    selectionAnchorAudioKey.value = null
    selectionAnchorSubtitleId.value = null
    selectionAnchorOverlayId.value = null
    _selection.value = ids.length === 1 ? { kind: 'video', clipId: ids[0] } : null
  }

  function setMarqueeSelection(payload: {
    videoIds?: string[]
    audioRefs?: AudioClipRef[]
    subtitleIds?: string[]
    overlayIds?: string[]
  }) {
    const vSet = new Set(payload.videoIds || [])
    const orderedV = timeline.value.video_clips.filter((c) => vSet.has(c.id)).map((c) => c.id)
    const aMap = new Map<string, AudioClipRef>()
    for (const r of payload.audioRefs || []) aMap.set(encodeAudioRefKey(r.trackId, r.clipId), r)
    const orderedA: AudioClipRef[] = []
    for (const tr of timeline.value.audio_tracks) {
      for (const c of tr.clips) {
        const hit = aMap.get(encodeAudioRefKey(tr.id, c.id))
        if (hit) orderedA.push(hit)
      }
    }
    const sSet = new Set(payload.subtitleIds || [])
    const orderedS = timeline.value.subtitle_clips.filter((s) => sSet.has(s.id)).map((s) => s.id)
    const oSet = new Set(payload.overlayIds || [])
    const orderedO = overlayClips.value.filter((o) => oSet.has(o.id)).map((o) => o.id)

    selectedVideoIds.value = orderedV
    selectedAudioRefs.value = orderedA
    selectedSubtitleIds.value = orderedS
    selectedOverlayIds.value = orderedO
    selectionAnchorVideoId.value = orderedV[0] ?? null
    selectionAnchorAudioKey.value = orderedA[0] ? encodeAudioRefKey(orderedA[0].trackId, orderedA[0].clipId) : null
    selectionAnchorSubtitleId.value = orderedS[0] ?? null
    selectionAnchorOverlayId.value = orderedO[0] ?? null

    const total = orderedV.length + orderedA.length + orderedS.length + orderedO.length
    if (total === 1) {
      if (orderedV.length === 1) _selection.value = { kind: 'video', clipId: orderedV[0] }
      else if (orderedA.length === 1) _selection.value = { kind: 'audio', trackId: orderedA[0].trackId, clipId: orderedA[0].clipId }
      else if (orderedS.length === 1) _selection.value = { kind: 'subtitle', clipId: orderedS[0] }
      else if (orderedO.length === 1) _selection.value = { kind: 'overlay', clipId: orderedO[0] }
    } else {
      _selection.value = null
    }
  }

  function reorderVideoClips(fromIndex: number, toIndex: number) {
    const len = timeline.value.video_clips.length
    if (fromIndex === toIndex || fromIndex < 0 || toIndex < 0 || fromIndex >= len || toIndex >= len) return
    mutate('调整片段顺序', (draft) => {
      const [moved] = draft.video_clips.splice(fromIndex, 1)
      draft.video_clips.splice(toIndex, 0, moved)
    })
  }

  function moveVideoClipSelection(dragFromIndex: number, toIndex: number) {
    const sel = selectedVideoIds.value
    const clips = timeline.value.video_clips
    if (dragFromIndex < 0 || toIndex < 0 || dragFromIndex >= clips.length || toIndex >= clips.length) return
    const dragged = clips[dragFromIndex]
    if (!dragged || !selectedVideoIdSet.value.has(dragged.id) || sel.length <= 1) {
      reorderVideoClips(dragFromIndex, toIndex)
      return
    }
    const reordered = moveVideoClipsGroup(clips, sel, dragFromIndex, toIndex)
    const unchanged = reordered.every((c, idx) => c.id === clips[idx].id)
    if (unchanged) return
    mutate(`移动 ${sel.length} 个片段位置`, (draft) => {
      draft.video_clips = moveVideoClipsGroup(draft.video_clips, sel, dragFromIndex, toIndex)
    })
  }

  function shiftSelectedVideoClipsOrder(direction: 'prev' | 'next' | 'start' | 'end') {
    const sel = selectedVideoIds.value
    if (!sel.length) return
    const cur = timeline.value.video_clips
    const nextOrder = shiftSelectedVideoClips(cur, sel, direction)
    if (nextOrder.every((c, idx) => c.id === cur[idx].id)) return
    const dirLabel =
      direction === 'prev' ? '前移' : direction === 'next' ? '后移' : direction === 'start' ? '移至最前' : '移至最后'
    mutate(`批量${dirLabel} ${sel.length} 个片段`, (draft) => {
      draft.video_clips = shiftSelectedVideoClips(draft.video_clips, sel, direction)
    })
  }

  function batchUpdateSelectedVideoClips(patch: BatchVideoClipPatch, label = '批量调整片段属性') {
    const sel = selectedVideoIds.value
    if (!sel.length) return
    mutate(label, (draft) => {
      applyBatchVideoPatch(draft.video_clips, sel, patch)
    })
  }

  function duplicateSelectedVideoClips() {
    const sel = selectedVideoIds.value
    if (!sel.length) return
    let duplicatedIds: string[] = []
    mutate(`复制 ${sel.length} 个片段`, (draft) => {
      const res = duplicateSelectedVideoClipsInPlace(draft.video_clips, sel, () => genClipId('vc'))
      draft.video_clips = res.nextClips
      duplicatedIds = res.duplicatedIds
    })
    if (duplicatedIds.length) {
      selectedVideoIds.value = duplicatedIds
      selectionAnchorVideoId.value = duplicatedIds[0]
      _selection.value = duplicatedIds.length === 1 ? { kind: 'video', clipId: duplicatedIds[0] } : null
      toast.success(`已复制 ${duplicatedIds.length} 个片段`)
    }
  }

  function shiftSelectedAudioClipsBy(deltaMs: number, label = '批量移动音频位置') {
    const refs = selectedAudioRefs.value
    if (!refs.length) return
    mutate(label, (draft) => {
      shiftSelectedAudioClips(draft.audio_tracks, refs, deltaMs)
    })
  }

  function batchUpdateSelectedAudioClips(
    patch: { volume?: number; fade_in_ms?: number; fade_out_ms?: number },
    label = '批量调节音频属性',
  ) {
    const refs = selectedAudioRefs.value
    if (!refs.length) return
    mutate(label, (draft) => {
      applyBatchAudioPatch(draft.audio_tracks, refs, patch)
    })
  }

  function shiftSelectedSubtitleClipsBy(deltaMs: number, label = '批量移动字幕位置') {
    const sel = selectedSubtitleIds.value
    if (!sel.length) return
    mutate(label, (draft) => {
      shiftSelectedSubtitleClips(draft.subtitle_clips, sel, deltaMs)
    })
  }

  function batchUpdateSelectedSubtitleStyle(stylePatch: Partial<TimelineSubtitleStyle>, label = '批量调整字幕样式') {
    const sel = selectedSubtitleIds.value
    if (!sel.length) return
    mutate(label, (draft) => {
      applyBatchSubtitleStyle(draft.subtitle_clips, sel, stylePatch)
    })
  }

  function shiftSelectedOverlayClipsBy(deltaMs: number, label = '批量移动叠加层时间') {
    const sel = selectedOverlayIds.value
    if (!sel.length) return
    mutate(label, (draft) => {
      draft.overlay_clips = draft.overlay_clips || []
      shiftSelectedOverlayClips(draft.overlay_clips, sel, deltaMs)
    })
  }

  function removeSelectedItems() {
    const vSel = selectedVideoIds.value
    const aSel = selectedAudioRefs.value
    const sSel = selectedSubtitleIds.value
    const oSel = selectedOverlayIds.value
    const total = vSel.length + aSel.length + sSel.length + oSel.length
    if (!total) return
    if (total === 1) {
      if (vSel.length === 1) removeVideoClip(vSel[0])
      else if (aSel.length === 1) removeAudioClip(aSel[0].trackId, aSel[0].clipId)
      else if (sSel.length === 1) removeSubtitleClip(sSel[0])
      else if (oSel.length === 1) removeOverlayClip(oSel[0])
      return
    }
    const vSet = new Set(vSel)
    const aSet = new Set(aSel.map((r) => encodeAudioRefKey(r.trackId, r.clipId)))
    const sSet = new Set(sSel)
    const oSet = new Set(oSel)
    mutate(`批量移除 ${total} 个选中片段`, (draft) => {
      if (vSet.size) draft.video_clips = draft.video_clips.filter((c) => !vSet.has(c.id))
      if (aSet.size) {
        for (const tr of draft.audio_tracks) {
          tr.clips = tr.clips.filter((c) => !aSet.has(encodeAudioRefKey(tr.id, c.id)))
        }
      }
      if (sSet.size) draft.subtitle_clips = draft.subtitle_clips.filter((s) => !sSet.has(s.id))
      if (oSet.size && draft.overlay_clips) {
        draft.overlay_clips = draft.overlay_clips.filter((o) => !oSet.has(o.id))
      }
    })
    clearSelection()
    toast.success(`已移除 ${total} 个片段`)
  }

  function trimVideoClip(clipId: string, trimStartMs: number, trimEndMs: number) {
    const target = timeline.value.video_clips.find((c) => c.id === clipId)
    if (!target || target.media_type !== 'video') return
    const clamped = clampVideoTrim(target, trimStartMs, trimEndMs)
    mutate('裁剪片段时长', (draft) => {
      const c = draft.video_clips.find((x) => x.id === clipId)
      if (!c) return
      c.trim_start_ms = clamped.trim_start_ms
      c.trim_end_ms = clamped.trim_end_ms
    })
  }

  function setImageDuration(clipId: string, nextMs: number) {
    const safe = Math.max(IMAGE_MIN_MS, Math.min(IMAGE_MAX_MS, Math.round(nextMs)))
    mutate('修改图片停留时长', (draft) => {
      const c = draft.video_clips.find((x) => x.id === clipId)
      if (c && c.media_type === 'image') c.duration_ms = safe
    })
  }

  function splitVideoClipAt(clipId: string, timelineMs: number): boolean {
    const placed = layout.value.find((p) => p.clip.id === clipId)
    if (!placed) return false
    const offset = Math.round(timelineMs - placed.startMs)
    if (offset < MIN_CLIP_MS || placed.durationMs - offset < MIN_CLIP_MS) {
      toast.warn('播放头太靠近片段边缘，无法分割')
      return false
    }
    const rightId = genClipId('vc')
    mutate('分割片段', (draft) => {
      const idx = draft.video_clips.findIndex((c) => c.id === clipId)
      if (idx < 0) return
      const orig = draft.video_clips[idx]
      if (orig.media_type === 'image') {
        const rightClip: TimelineVideoClip = { ...orig, id: rightId, duration_ms: Math.max(IMAGE_MIN_MS, placed.durationMs - offset) }
        orig.duration_ms = Math.max(IMAGE_MIN_MS, offset)
        orig.transition_out = defaultTransition()
        draft.video_clips.splice(idx + 1, 0, rightClip)
      } else {
        const speed = Number(orig.speed ?? 1.0) || 1.0
        const origStart = orig.trim_start_ms ?? 0
        const origEnd = orig.trim_end_ms ?? orig.source_duration_ms ?? origStart + Math.round(placed.durationMs * speed)
        const rawSplit = orig.reverse ? Math.round(origEnd - offset * speed) : Math.round(origStart + offset * speed)
        const splitSrcMs = Math.max(origStart + MIN_CLIP_MS, Math.min(origEnd - MIN_CLIP_MS, rawSplit))
        const rightClip: TimelineVideoClip = {
          ...JSON.parse(JSON.stringify(orig)),
          id: rightId,
          trim_start_ms: orig.reverse ? origStart : splitSrcMs,
          trim_end_ms: orig.reverse ? splitSrcMs : origEnd,
        }
        if (orig.reverse) {
          orig.trim_start_ms = splitSrcMs
          orig.trim_end_ms = origEnd
        } else {
          orig.trim_end_ms = splitSrcMs
        }
        orig.freeze_frame_ms = null
        orig.transition_out = defaultTransition()
        draft.video_clips.splice(idx + 1, 0, rightClip)
      }
    })
    selectedClipId.value = rightId
    return true
  }

  function splitAtPlayhead(timelineMs: number): boolean {
    const target = layout.value.find((p) => timelineMs > p.startMs && timelineMs < p.endMs)
    if (!target) {
      toast.warn('请先将播放头移动到某个片段中间再分割')
      return false
    }
    return splitVideoClipAt(target.clip.id, timelineMs)
  }

  function duplicateVideoClip(clipId: string) {
    const nextId = genClipId('vc')
    mutate('复制片段', (draft) => {
      const idx = draft.video_clips.findIndex((c) => c.id === clipId)
      if (idx < 0) return
      const copy: TimelineVideoClip = { ...JSON.parse(JSON.stringify(draft.video_clips[idx])), id: nextId }
      draft.video_clips.splice(idx + 1, 0, copy)
    })
    selectedClipId.value = nextId
  }

  function removeVideoClip(clipId: string) {
    const idx = timeline.value.video_clips.findIndex((c) => c.id === clipId)
    if (idx < 0) return
    mutate('移除片段', (draft) => {
      draft.video_clips.splice(idx, 1)
    })
    if (selectedClipId.value === clipId) {
      selectedClipId.value = timeline.value.video_clips[Math.min(idx, timeline.value.video_clips.length - 1)]?.id ?? null
    }
  }

  function updateVideoClip(clipId: string, patch: Partial<TimelineVideoClip>, label = '更新片段属性') {
    mutate(label, (draft) => {
      const c = draft.video_clips.find((x) => x.id === clipId)
      if (c) Object.assign(c, patch)
    })
  }

  function addAudioTrack(role: 'bgm' | 'voice' | 'sfx', name?: string): string {
    const id = genClipId('at')
    const defaultNames = { bgm: 'BGM 配乐', voice: '配音台词', sfx: '音效轨' }
    mutate('新建音轨', (draft) => {
      draft.audio_tracks.push({
        id,
        name: (name || defaultNames[role]).slice(0, 32),
        role,
        muted: false,
        volume: role === 'bgm' ? 0.65 : 1.0,
        clips: [],
      })
    })
    return id
  }

  function removeAudioTrack(trackId: string) {
    mutate('移除音轨', (draft) => {
      draft.audio_tracks = draft.audio_tracks.filter((t) => t.id !== trackId)
    })
    if (selection.value?.kind === 'audio' && selection.value.trackId === trackId) selection.value = null
  }

  async function addAudioToTrack(items: ResourceItem[], trackId?: string, role: 'bgm' | 'voice' | 'sfx' = 'bgm', startAtMs?: number) {
    if (!items.length || !(await ensureLoaded())) return
    const metas = await Promise.all(items.map((r) => getResourceMetaCached(r.id).catch(() => null)))
    let pickedClip: { trackId: string; clipId: string } | null = null
    mutate('添加音频片段', (draft) => {
      let tr = trackId ? draft.audio_tracks.find((t) => t.id === trackId) : draft.audio_tracks.find((t) => t.role === role)
      if (!tr) {
        const defaultNames = { bgm: 'BGM 配乐', voice: '配音台词', sfx: '音效轨' }
        tr = { id: genClipId('at'), name: defaultNames[role], role, muted: false, volume: role === 'bgm' ? 0.65 : 1.0, clips: [] }
        draft.audio_tracks.push(tr)
      }
      let cursor =
        startAtMs ??
        tr.clips.reduce((acc, c) => {
          const span = Math.max(MIN_CLIP_MS, (c.trim_end_ms ?? c.source_duration_ms ?? DEFAULT_VIDEO_MS) - (c.trim_start_ms ?? 0))
          return Math.max(acc, c.start_ms + span)
        }, 0)
      items.forEach((r, idx) => {
        const durMs = metas[idx]?.duration && Number(metas[idx].duration) > 0 ? Math.round(Number(metas[idx].duration) * 1000) : DEFAULT_VIDEO_MS
        const cid = genClipId('ac')
        if (!pickedClip) pickedClip = { trackId: tr!.id, clipId: cid }
        tr!.clips.push({
          id: cid,
          resource_id: r.id,
          source_node_id: null,
          title: r.filename,
          start_ms: Math.max(0, Math.round(cursor)),
          trim_start_ms: 0,
          trim_end_ms: durMs,
          source_duration_ms: durMs,
          volume: 1.0,
          fade_in_ms: role === 'bgm' ? 400 : 0,
          fade_out_ms: role === 'bgm' ? 600 : 0,
        })
        cursor += durMs
      })
    })
    if (pickedClip) selection.value = { kind: 'audio', ...(pickedClip as { trackId: string; clipId: string }) }
    toast.success(`已添加 ${items.length} 段音频`)
  }

  function updateAudioClip(trackId: string, clipId: string, patch: Partial<TimelineAudioClip>, label = '更新音频片段') {
    mutate(label, (draft) => {
      const tr = draft.audio_tracks.find((t) => t.id === trackId)
      const clip = tr?.clips.find((c) => c.id === clipId)
      if (clip) Object.assign(clip, patch)
    })
  }

  function removeAudioClip(trackId: string, clipId: string) {
    mutate('移除音频片段', (draft) => {
      const tr = draft.audio_tracks.find((t) => t.id === trackId)
      if (!tr) return
      tr.clips = tr.clips.filter((c) => c.id !== clipId)
    })
    if (selection.value?.kind === 'audio' && selection.value.clipId === clipId) selection.value = null
  }

  function updateAudioTrack(trackId: string, patch: { muted?: boolean; volume?: number; name?: string }) {
    mutate('调节音轨参数', (draft) => {
      const tr = draft.audio_tracks.find((t) => t.id === trackId)
      if (tr) Object.assign(tr, patch)
    })
  }

  function setClipTransition(clipId: string, transition: Partial<TimelineTransition>) {
    mutate('设置片段转场', (draft) => {
      const c = draft.video_clips.find((x) => x.id === clipId)
      if (c) c.transition_out = { ...defaultTransition(), ...(c.transition_out || {}), ...transition }
    })
  }

  function setClipColor(clipId: string, color: Partial<TimelineColor>) {
    mutate('调节片段调色', (draft) => {
      const c = draft.video_clips.find((x) => x.id === clipId)
      if (c) c.color = { ...defaultColor(), ...(c.color || {}), ...color }
    })
  }

  function setClipKenBurns(clipId: string, kb: Partial<TimelineKenBurns>) {
    mutate('设置静图运镜', (draft) => {
      const c = draft.video_clips.find((x) => x.id === clipId && x.media_type === 'image')
      if (c) c.ken_burns = { ...defaultKenBurns(), ...(c.ken_burns || {}), ...kb }
    })
  }

  function setClipSpeed(clipId: string, speed: number) {
    const safe = Math.max(0.25, Math.min(4.0, Number(speed) || 1.0))
    mutate('调整播放变速', (draft) => {
      const c = draft.video_clips.find((x) => x.id === clipId && x.media_type === 'video')
      if (c) c.speed = Math.round(safe * 100) / 100
    })
  }

  function setClipFreezeFrame(clipId: string, freezeMs: number | null) {
    const val = freezeMs && freezeMs > 0 ? Math.max(FREEZE_MIN_MS, Math.min(FREEZE_MAX_MS, Math.round(freezeMs))) : null
    mutate(val ? '设置尾帧定格' : '取消尾帧定格', (draft) => {
      const c = draft.video_clips.find((x) => x.id === clipId && x.media_type === 'video')
      if (c) c.freeze_frame_ms = val
    })
  }

  function addSubtitleClip(startMs: number, text = '新建字幕内容', spanMs = 2400): string {
    const sid = genClipId('sc')
    const start = Math.max(0, Math.round(startMs))
    const maxEnd = Math.max(start + 800, durationMs.value || start + spanMs)
    const end = Math.min(maxEnd, start + Math.max(600, spanMs))
    mutate('添加字幕', (draft) => {
      draft.subtitle_clips.push({
        id: sid,
        text,
        start_ms: start,
        end_ms: Math.max(start + MIN_CLIP_MS, end),
        style: defaultSubtitleStyle(),
      })
    })
    selection.value = { kind: 'subtitle', clipId: sid }
    return sid
  }

  function updateSubtitleClip(clipId: string, patch: Partial<TimelineSubtitleClip>, label = '编辑字幕') {
    mutate(label, (draft) => {
      const sc = draft.subtitle_clips.find((s) => s.id === clipId)
      if (sc) Object.assign(sc, patch)
    })
  }

  function updateSubtitleStyle(clipId: string, stylePatch: Partial<TimelineSubtitleStyle>, applyAll = false) {
    mutate(applyAll ? '批量应用字幕样式' : '调整字幕样式', (draft) => {
      if (applyAll) {
        for (const sc of draft.subtitle_clips) {
          sc.style = { ...defaultSubtitleStyle(), ...(sc.style || {}), ...stylePatch }
        }
      } else {
        const sc = draft.subtitle_clips.find((s) => s.id === clipId)
        if (sc) sc.style = { ...defaultSubtitleStyle(), ...(sc.style || {}), ...stylePatch }
      }
    })
  }

  function removeSubtitleClip(clipId: string) {
    mutate('删除字幕', (draft) => {
      draft.subtitle_clips = draft.subtitle_clips.filter((s) => s.id !== clipId)
    })
    if (selection.value?.kind === 'subtitle' && selection.value.clipId === clipId) selection.value = null
  }

  async function addStickerOverlay(items: ResourceItem[], startMs: number, spanMs = 3000) {
    if (!items.length || !(await ensureLoaded())) return
    const metas = await Promise.all(items.map((r) => getResourceMetaCached(r.id).catch(() => null)))
    const start = Math.max(0, Math.round(startMs))
    const maxEnd = Math.max(start + 1200, durationMs.value || start + spanMs)
    const end = Math.min(maxEnd, start + Math.max(600, spanMs))
    const frameDims = (() => {
      if (aspectRatio.value === '9:16') return { w: 540, h: 960 }
      if (aspectRatio.value === '1:1') return { w: 640, h: 640 }
      return { w: 960, h: 540 }
    })()

    let lastId: string | null = null
    mutate(`添加 ${items.length} 张贴图`, (draft) => {
      draft.overlay_clips = draft.overlay_clips || []
      items.forEach((r, idx) => {
        const oid = genClipId('ov')
        lastId = oid
        const meta = metas[idx]
        const mw = Number(meta?.width) > 0 ? Number(meta!.width) : 1
        const mh = Number(meta?.height) > 0 ? Number(meta!.height) : 1
        const nw = 0.28
        const rawH = (nw * frameDims.w * mh) / (mw * frameDims.h)
        const nh = Math.max(0.08, Math.min(0.65, Math.round(rawH * 1000) / 1000))
        const off = (idx % 4) * 0.03
        const rect = clampOverlayRect({
          x: Math.max(0, 0.36 + off - nw * 0.1),
          y: Math.max(0, 0.28 + off),
          w: nw,
          h: nh,
        })
        draft.overlay_clips!.push({
          id: oid,
          kind: 'sticker',
          title: r.filename,
          resource_id: r.id,
          start_ms: start,
          end_ms: Math.max(start + MIN_CLIP_MS, end),
          ...rect,
          opacity: 1.0,
        })
      })
    })
    if (lastId) selection.value = { kind: 'overlay', clipId: lastId }
    toast.success(`已添加 ${items.length} 张贴图到画面`)
  }

  function addTextOverlay(startMs: number, text = '双击或右侧改字', spanMs = 3000): string {
    const oid = genClipId('ov')
    const start = Math.max(0, Math.round(startMs))
    const maxEnd = Math.max(start + 1200, durationMs.value || start + spanMs)
    const end = Math.min(maxEnd, start + Math.max(600, spanMs))
    mutate('添加画中文字', (draft) => {
      draft.overlay_clips = draft.overlay_clips || []
      draft.overlay_clips.push({
        id: oid,
        kind: 'text',
        title: text.slice(0, 32),
        start_ms: start,
        end_ms: Math.max(start + MIN_CLIP_MS, end),
        x: 0.22,
        y: 0.14,
        w: 0.56,
        h: 0.16,
        opacity: 1.0,
        text,
        font_size: 40,
        color: '#FFFFFF',
        stroke_color: '#000000',
        stroke_width: 2.5,
        bg_color: '#000000',
        bg_opacity: 0.0,
      })
    })
    selection.value = { kind: 'overlay', clipId: oid }
    return oid
  }

  function addMosaicOverlay(startMs: number, spanMs = 3000): string {
    const oid = genClipId('ov')
    const start = Math.max(0, Math.round(startMs))
    const maxEnd = Math.max(start + 1200, durationMs.value || start + spanMs)
    const end = Math.min(maxEnd, start + Math.max(600, spanMs))
    mutate('添加局部马赛克', (draft) => {
      draft.overlay_clips = draft.overlay_clips || []
      draft.overlay_clips.push({
        id: oid,
        kind: 'mosaic',
        title: '局部马赛克',
        start_ms: start,
        end_ms: Math.max(start + MIN_CLIP_MS, end),
        x: 0.35,
        y: 0.35,
        w: 0.28,
        h: 0.22,
        opacity: 1.0,
        mosaic_mode: 'pixelate',
        intensity: 18,
      })
    })
    selection.value = { kind: 'overlay', clipId: oid }
    return oid
  }

  function updateOverlayClip(clipId: string, patch: Partial<TimelineOverlayClip>, label = '调整叠加层') {
    mutate(label, (draft) => {
      const ov = draft.overlay_clips?.find((o) => o.id === clipId)
      if (!ov) return
      Object.assign(ov, patch)
      if (patch.x !== undefined || patch.y !== undefined || patch.w !== undefined || patch.h !== undefined) {
        const clamped = clampOverlayRect({ x: ov.x, y: ov.y, w: ov.w, h: ov.h })
        ov.x = clamped.x
        ov.y = clamped.y
        ov.w = clamped.w
        ov.h = clamped.h
      }
      if (ov.kind === 'text' && patch.text !== undefined) {
        ov.title = patch.text.trim().slice(0, 32) || '画中文字'
      }
    })
  }

  function duplicateOverlayClip(clipId: string) {
    const nextId = genClipId('ov')
    mutate('复制叠加层', (draft) => {
      const list = draft.overlay_clips || []
      const orig = list.find((o) => o.id === clipId)
      if (!orig) return
      const rect = clampOverlayRect({ x: orig.x + 0.04, y: orig.y + 0.04, w: orig.w, h: orig.h })
      list.push({ ...JSON.parse(JSON.stringify(orig)), id: nextId, ...rect })
    })
    selection.value = { kind: 'overlay', clipId: nextId }
  }

  function removeOverlayClip(clipId: string) {
    mutate('删除叠加层', (draft) => {
      draft.overlay_clips = (draft.overlay_clips || []).filter((o) => o.id !== clipId)
    })
    if (selection.value?.kind === 'overlay' && selection.value.clipId === clipId) selection.value = null
  }

  async function importSubtitles(opts: {
    source: 'text' | 'episode'
    text?: string
    start_ms?: number
    end_ms?: number | null
    replace_existing?: boolean
    style?: Partial<TimelineSubtitleStyle>
  }): Promise<boolean> {
    if (!boardId.value || !activeTimelineId.value) return false
    dirty = true
    if (!(await saveNow())) return false
    const res = await freeCanvasTimelineApi.importSubtitles(boardId.value, activeTimelineId.value, opts)
    undoStack.value = [...undoStack.value.slice(-(MAX_UNDO - 1)), captureSnapshot('导入切分字幕')]
    redoStack.value = []
    lockVersion.value = res.timeline.lock_version
    timeline.value = res.timeline.timeline
    if (res.created[0]) selection.value = { kind: 'subtitle', clipId: res.created[0].id }
    toast.success(`已生成 ${res.created.length} 条字幕`)
    return true
  }

  function setAspectRatio(next: TimelineAspectRatio) {
    if (aspectRatio.value === next) return
    undoStack.value = [...undoStack.value.slice(-(MAX_UNDO - 1)), captureSnapshot('修改画幅比例')]
    redoStack.value = []
    aspectRatio.value = next
    markDirty()
  }

  function setCanvasFitMode(fitMode: TimelineFitMode) {
    if (timeline.value.canvas.fit_mode === fitMode) return
    mutate('切换默认铺满模式', (draft) => {
      draft.canvas.fit_mode = fitMode
    })
  }

  function setResolutionPreset(next: TimelineResolutionPreset) {
    resolutionPreset.value = next
    markDirty()
  }

  function setFps(next: 24 | 30) {
    fps.value = next
    markDirty()
  }

  /** 按实际资源精准时长校正尚未被手动裁剪的视频片段（不产生撤销记录） */
  function syncExactVideoDuration(resourceId: number, actualMs: number) {
    if (!Number.isFinite(actualMs) || actualMs < MIN_CLIP_MS) return
    const rounded = Math.round(actualMs)
    let changed = false
    const next = cloneTimelineJson(timeline.value)
    for (const c of next.video_clips) {
      if (c.media_type === 'video' && c.resource_id === resourceId) {
        const oldSrc = c.source_duration_ms
        if (oldSrc == null || Math.abs(oldSrc - rounded) > 350) {
          const wasUntrimmed = c.trim_end_ms == null || c.trim_end_ms === oldSrc
          c.source_duration_ms = rounded
          if (wasUntrimmed) {
            c.trim_end_ms = rounded
          } else if (c.trim_end_ms != null && c.trim_end_ms > rounded) {
            c.trim_end_ms = rounded
          }
          changed = true
        }
      }
    }
    if (changed) {
      timeline.value = next
      markDirty()
    }
  }

  /**
   * 检测画布上是否有已重跑的新版本镜头（原节点被替换素材，或同上游生成节点产出更新的兄弟节点）。
   */
  function syncCanvasReplacementCandidates(graph: CanvasNodeEdgeInput) {
    const parsePid = (idStr: string) => {
      const n = Number(idStr)
      return Number.isInteger(n) && n > 0 ? n : 0
    }
    const contentByPid = new Map<
      number,
      { pid: number; resourceId: number; mediaType: 'video' | 'image'; title: string; runTaskId: number }
    >()
    const kindByPid = new Map<number, string>()
    for (const node of graph.nodes) {
      const pid = parsePid(node.id)
      if (pid <= 0) continue
      kindByPid.set(pid, node.kind)
      if (node.kind !== 'content') continue
      const p = node.payload || {}
      const rid = Number(p.resource_id)
      const mt = p.media_type === 'video' ? 'video' : p.media_type === 'image' ? 'image' : null
      if (!mt || !Number.isFinite(rid) || rid <= 0) continue
      contentByPid.set(pid, {
        pid,
        resourceId: rid,
        mediaType: mt,
        title: String(p.title || p.filename || `${mt === 'video' ? '视频' : '图片'} #${rid}`),
        runTaskId: Number(p.run_task_id) || 0,
      })
    }

    const incomingGensByTarget = new Map<number, number[]>()
    const siblingsByGen = new Map<number, number[]>()
    for (const edge of graph.edges) {
      const src = parsePid(edge.source)
      const tgt = parsePid(edge.target)
      if (src <= 0 || tgt <= 0) continue
      if (kindByPid.get(src) !== 'generator' || !contentByPid.has(tgt)) continue
      const gens = incomingGensByTarget.get(tgt) || []
      gens.push(src)
      incomingGensByTarget.set(tgt, gens)
      const sibs = siblingsByGen.get(src) || []
      sibs.push(tgt)
      siblingsByGen.set(src, sibs)
    }

    const nextMap = new Map<string, ClipReplacementCandidate>()
    for (const clip of timeline.value.video_clips) {
      if (!clip.source_node_id || clip.source_node_id <= 0) continue
      const srcPid = clip.source_node_id
      const direct = contentByPid.get(srcPid)
      if (direct && direct.mediaType === clip.media_type && direct.resourceId !== clip.resource_id) {
        nextMap.set(clip.id, {
          clipId: clip.id,
          newResourceId: direct.resourceId,
          newSourceNodeId: direct.pid,
          mediaType: direct.mediaType,
          title: direct.title,
          reason: 'node_updated',
        })
        continue
      }
      const origTaskId = direct?.runTaskId ?? 0
      const gens = incomingGensByTarget.get(srcPid) || []
      let best: { pid: number; resourceId: number; mediaType: 'video' | 'image'; title: string; runTaskId: number } | null = null
      for (const genPid of gens) {
        for (const sibPid of siblingsByGen.get(genPid) || []) {
          const sib = contentByPid.get(sibPid)
          if (!sib || sib.mediaType !== clip.media_type || sib.resourceId === clip.resource_id) continue
          const isNewer = sib.runTaskId > origTaskId || (sib.runTaskId === origTaskId && sib.pid > srcPid)
          if (!isNewer) continue
          if (!best || sib.runTaskId > best.runTaskId || (sib.runTaskId === best.runTaskId && sib.pid > best.pid)) {
            best = sib
          }
        }
      }
      if (best) {
        nextMap.set(clip.id, {
          clipId: clip.id,
          newResourceId: best.resourceId,
          newSourceNodeId: best.pid,
          mediaType: best.mediaType,
          title: best.title,
          reason: 'sibling_regenerated',
        })
      }
    }

    const cur = replacementCandidates.value
    let same = cur.size === nextMap.size
    if (same) {
      for (const [k, v] of nextMap.entries()) {
        const prev = cur.get(k)
        if (!prev || prev.newResourceId !== v.newResourceId || prev.newSourceNodeId !== v.newSourceNodeId) {
          same = false
          break
        }
      }
    }
    if (!same) replacementCandidates.value = nextMap
  }

  /**
   * 一键无损替换镜头素材（保留时间轴顺序、裁剪点位、转场、调色、变速、运镜、音频与字幕）。
   */
  async function replaceClipMedia(
    clipId: string,
    opts: { resourceId: number; sourceNodeId?: number | null; title?: string; mediaType?: 'video' | 'image' },
  ): Promise<boolean> {
    const existing = timeline.value.video_clips.find((c) => c.id === clipId)
    if (!existing) return false
    const meta = await getResourceMetaCached(opts.resourceId).catch(() => null)
    const newDurMs =
      meta?.duration && Number(meta.duration) > 0
        ? Math.round(Number(meta.duration) * 1000)
        : existing.source_duration_ms ?? DEFAULT_VIDEO_MS

    mutate('一键无损替换新镜头', (draft) => {
      const c = draft.video_clips.find((x) => x.id === clipId)
      if (!c) return
      const prevSrc = c.source_duration_ms
      const prevEnd = c.trim_end_ms
      const wasUntrimmed = c.media_type === 'video' && (prevEnd == null || (prevSrc != null && prevEnd >= prevSrc - 120))
      c.resource_id = opts.resourceId
      if (opts.sourceNodeId !== undefined) c.source_node_id = opts.sourceNodeId
      if (opts.title) c.title = opts.title
      if (opts.mediaType) c.media_type = opts.mediaType
      if (c.media_type === 'video') {
        c.source_duration_ms = newDurMs
        const curStart = Math.max(0, Math.min(c.trim_start_ms ?? 0, Math.max(0, newDurMs - MIN_CLIP_MS)))
        c.trim_start_ms = curStart
        c.trim_end_ms = wasUntrimmed
          ? newDurMs
          : Math.max(curStart + MIN_CLIP_MS, Math.min(prevEnd ?? newDurMs, newDurMs))
      }
    })
    const next = new Map(replacementCandidates.value)
    next.delete(clipId)
    replacementCandidates.value = next
    toast.success(`已无损替换为新镜头：${opts.title || `#${opts.resourceId}`}`)
    return true
  }

  async function replaceAllDetectedClips(): Promise<number> {
    const list = [...replacementCandidates.value.values()]
    if (!list.length) return 0
    const metas = await Promise.all(list.map((cand) => getResourceMetaCached(cand.newResourceId).catch(() => null)))
    mutate(`批量无损更新 ${list.length} 个新镜头`, (draft) => {
      list.forEach((cand, idx) => {
        const c = draft.video_clips.find((x) => x.id === cand.clipId)
        if (!c) return
        const meta = metas[idx]
        const newDurMs =
          meta?.duration && Number(meta.duration) > 0
            ? Math.round(Number(meta.duration) * 1000)
            : c.source_duration_ms ?? DEFAULT_VIDEO_MS
        const prevSrc = c.source_duration_ms
        const prevEnd = c.trim_end_ms
        const wasUntrimmed = c.media_type === 'video' && (prevEnd == null || (prevSrc != null && prevEnd >= prevSrc - 120))
        c.resource_id = cand.newResourceId
        c.source_node_id = cand.newSourceNodeId
        c.title = cand.title
        if (c.media_type === 'video') {
          c.source_duration_ms = newDurMs
          const curStart = Math.max(0, Math.min(c.trim_start_ms ?? 0, Math.max(0, newDurMs - MIN_CLIP_MS)))
          c.trim_start_ms = curStart
          c.trim_end_ms = wasUntrimmed
            ? newDurMs
            : Math.max(curStart + MIN_CLIP_MS, Math.min(prevEnd ?? newDurMs, newDurMs))
        }
      })
    })
    replacementCandidates.value = new Map()
    toast.success(`已无损更新 ${list.length} 个新生成镜头`)
    return list.length
  }

  async function refreshRenders() {
    if (!boardId.value || !activeTimelineId.value) return
    try {
      renders.value = await freeCanvasTimelineApi.listRenders(boardId.value, activeTimelineId.value)
      ensurePollingIfActive()
    } catch {
      // ignore transient errors
    }
  }

  function ensurePollingIfActive() {
    if (pollTimer) {
      clearTimeout(pollTimer)
      pollTimer = null
    }
    const active = activeRender.value
    if (!active) return
    pollTimer = setTimeout(async () => {
      pollTimer = null
      try {
        const fresh = await freeCanvasTimelineApi.getRender(active.id)
        upsertRender(fresh)
      } catch {
        // ignore
      }
      ensurePollingIfActive()
    }, 1200)
  }

  function upsertRender(job: FreeCanvasTimelineRender) {
    const prev = renders.value.find((r) => r.id === job.id)
    const idx = renders.value.findIndex((r) => r.id === job.id)
    if (idx >= 0) {
      const next = [...renders.value]
      next[idx] = job
      renders.value = next
    } else {
      renders.value = [job, ...renders.value]
    }
    ensurePollingIfActive()
    if (job.status === 'completed' && prev?.status !== 'completed') {
      for (const cb of onRenderCompletedCallbacks) cb(job)
    } else if (job.status === 'failed' && prev?.status !== 'failed') {
      toast.error(job.error_message || '视频导出渲染失败')
    }
  }

  function handleRenderWsEvent(payload: any) {
    if (!payload || payload.board_id !== boardId.value || payload.timeline_id !== activeTimelineId.value) return
    upsertRender(payload as FreeCanvasTimelineRender)
  }

  async function startRender(opts: {
    resolution_preset: TimelineResolutionPreset
    fps: 24 | 30
    write_back_canvas: boolean
  }): Promise<FreeCanvasTimelineRender | null> {
    if (!boardId.value || !activeTimelineId.value) return null
    resolutionPreset.value = opts.resolution_preset
    fps.value = opts.fps
    dirty = true
    const saved = await saveNow()
    if (!saved) {
      throw new Error(saveError.value || '保存时间轴草稿失败，无法提交导出')
    }
    const job = await freeCanvasTimelineApi.startRender(boardId.value, activeTimelineId.value, {
      lock_version: lockVersion.value,
      resolution_preset: opts.resolution_preset,
      fps: opts.fps,
      write_back_canvas: opts.write_back_canvas,
    })
    upsertRender(job)
    toast.info('已提交后台导出渲染，可关闭弹窗继续操作画布')
    return job
  }

  async function cancelRender(renderId: number) {
    const updated = await freeCanvasTimelineApi.cancelRender(renderId)
    upsertRender(updated)
    toast.info('已取消导出任务')
  }

  /**
   * 响应 Iris AI 助手下发的 timeline_op SSE 指令（全部接入 50 步撤销栈）。
   */
  async function applyAssistantTimelineOp(op: Record<string, unknown>) {
    const targetBoardId = op.board_id ? Number(op.board_id) : null
    if (targetBoardId && boardId.value && targetBoardId !== boardId.value) return
    const kind = String(op.op || '')
    const label = String(op.label || 'Iris 智能剪辑')

    if (kind === 'reload') {
      if (boardId.value) await loadForBoard(boardId.value)
      toast.info('时间轴已刷新')
      return
    }
    if (kind === 'render_started') {
      await refreshRenders()
      exportModalOpen.value = true
      toast.info('已启动后台渲染导出')
      return
    }

    if (!(await ensureLoaded())) return

    if (kind === 'add_clips') {
      const items = Array.isArray(op.items) ? (op.items as Array<Record<string, any>>) : []
      if (!items.length) return
      const audioRole = (['bgm', 'voice', 'sfx'].includes(String(op.audio_role)) ? String(op.audio_role) : 'bgm') as 'bgm' | 'voice' | 'sfx'
      const insertIdx = op.insert_index != null ? Number(op.insert_index) : null
      const startAtMs = op.start_ms != null ? Number(op.start_ms) : null

      // 补齐缺失的媒体时长
      const metas = await Promise.all(
        items.map((it) => (it.duration_ms ? Promise.resolve(null) : getResourceMetaCached(Number(it.resource_id)).catch(() => null))),
      )
      let firstAdded: string | null = null
      mutate(label, (draft) => {
        let curInsert = insertIdx != null && Number.isFinite(insertIdx) ? Math.max(0, Math.min(draft.video_clips.length, insertIdx)) : draft.video_clips.length
        items.forEach((it, idx) => {
          const rid = Number(it.resource_id)
          if (!rid) return
          const mt = it.media_type === 'audio' ? 'audio' : it.media_type === 'image' ? 'image' : 'video'
          const durMs = it.duration_ms
            ? Number(it.duration_ms)
            : metas[idx]?.duration && Number(metas[idx].duration) > 0
              ? Math.round(Number(metas[idx].duration) * 1000)
              : DEFAULT_VIDEO_MS
          const srcNodeId = it.source_node_id ? Number(it.source_node_id) : null
          const itemTitle = String(it.title || `#${rid}`)

          if (mt === 'audio') {
            let tr = draft.audio_tracks.find((t) => t.role === audioRole) || draft.audio_tracks[0]
            if (!tr) {
              const roleNames = { bgm: 'BGM 配乐', voice: '配音台词', sfx: '音效轨' }
              tr = { id: genClipId('at'), name: roleNames[audioRole], role: audioRole, muted: false, volume: audioRole === 'bgm' ? 0.65 : 1.0, clips: [] }
              draft.audio_tracks.push(tr)
            }
            const lastEnd = tr.clips.reduce((acc, c) => {
              const sp = Math.max(MIN_CLIP_MS, (c.trim_end_ms ?? c.source_duration_ms ?? DEFAULT_VIDEO_MS) - (c.trim_start_ms ?? 0))
              return Math.max(acc, c.start_ms + sp)
            }, 0)
            tr.clips.push({
              id: genClipId('ac'),
              resource_id: rid,
              source_node_id: srcNodeId,
              title: itemTitle,
              start_ms: Math.max(0, Math.round(startAtMs ?? lastEnd)),
              trim_start_ms: 0,
              trim_end_ms: durMs,
              source_duration_ms: durMs,
              volume: 1.0,
              fade_in_ms: audioRole === 'bgm' ? 400 : 0,
              fade_out_ms: audioRole === 'bgm' ? 600 : 0,
            })
          } else if (mt === 'image') {
            const cid = genClipId('vc')
            if (!firstAdded) firstAdded = cid
            draft.video_clips.splice(curInsert++, 0, {
              id: cid,
              media_type: 'image',
              resource_id: rid,
              source_node_id: srcNodeId,
              title: itemTitle,
              duration_ms: IMAGE_DEFAULT_MS,
              volume: 1.0,
              muted: false,
              fit_mode: 'inherit',
            })
          } else {
            const cid = genClipId('vc')
            if (!firstAdded) firstAdded = cid
            draft.video_clips.splice(curInsert++, 0, {
              id: cid,
              media_type: 'video',
              resource_id: rid,
              source_node_id: srcNodeId,
              title: itemTitle,
              source_duration_ms: durMs,
              trim_start_ms: 0,
              trim_end_ms: durMs,
              volume: 1.0,
              muted: false,
              fit_mode: 'inherit',
            })
          }
        })
      })
      if (firstAdded) selectedClipId.value = firstAdded
      editorDockOpen.value = true
      toast.success(label)
      return
    }

    if (kind === 'edit_clips') {
      const operations = Array.isArray(op.operations) ? (op.operations as Array<Record<string, any>>) : []
      if (!operations.length) return
      mutate(label, (draft) => {
        for (const cmd of operations) {
          const act = String(cmd.action || '')
          if (act === 'reorder') {
            if (Array.isArray(cmd.clip_ids) && cmd.clip_ids.length) {
              const order = cmd.clip_ids.map(String)
              const byId = new Map(draft.video_clips.map((c) => [c.id, c]))
              const reordered: TimelineVideoClip[] = []
              for (const cid of order) {
                const hit = byId.get(cid)
                if (hit) {
                  reordered.push(hit)
                  byId.delete(cid)
                }
              }
              for (const rem of byId.values()) reordered.push(rem)
              draft.video_clips = reordered
            } else if (cmd.from_index != null && cmd.to_index != null) {
              const from = Number(cmd.from_index)
              const to = Number(cmd.to_index)
              if (from >= 0 && to >= 0 && from < draft.video_clips.length && to < draft.video_clips.length && from !== to) {
                const [mv] = draft.video_clips.splice(from, 1)
                draft.video_clips.splice(to, 0, mv)
              }
            }
          } else if (act === 'remove') {
            const ids = new Set((Array.isArray(cmd.clip_ids) ? cmd.clip_ids : [cmd.clip_id]).filter(Boolean).map(String))
            if (ids.size) {
              draft.video_clips = draft.video_clips.filter((c) => !ids.has(c.id))
            }
          } else if (act === 'trim') {
            const target = draft.video_clips.find((c) => c.id === String(cmd.clip_id))
            if (!target) continue
            if (target.media_type === 'image' && cmd.duration_ms != null) {
              target.duration_ms = Math.max(IMAGE_MIN_MS, Math.min(IMAGE_MAX_MS, Math.round(Number(cmd.duration_ms))))
            } else if (target.media_type === 'video') {
              const nextS = cmd.trim_start_ms != null ? Number(cmd.trim_start_ms) : (target.trim_start_ms ?? 0)
              const nextE = cmd.trim_end_ms != null ? Number(cmd.trim_end_ms) : (target.trim_end_ms ?? target.source_duration_ms ?? DEFAULT_VIDEO_MS)
              const clamped = clampVideoTrim(target, nextS, nextE)
              target.trim_start_ms = clamped.trim_start_ms
              target.trim_end_ms = clamped.trim_end_ms
            }
          } else if (act === 'split') {
            const tMs = Math.round(Number(cmd.timeline_ms ?? 0))
            const placedList = computeVideoTrackLayout(draft.video_clips)
            const placed = cmd.clip_id
              ? placedList.find((p) => p.clip.id === String(cmd.clip_id))
              : placedList.find((p) => tMs > p.startMs && tMs < p.endMs)
            if (!placed) continue
            const offset = Math.round(tMs - placed.startMs)
            if (offset < MIN_CLIP_MS || placed.durationMs - offset < MIN_CLIP_MS) continue
            const orig = draft.video_clips[placed.index]
            const rightId = genClipId('vc')
            if (orig.media_type === 'image') {
              const rightClip: TimelineVideoClip = { ...orig, id: rightId, duration_ms: Math.max(IMAGE_MIN_MS, placed.durationMs - offset) }
              orig.duration_ms = Math.max(IMAGE_MIN_MS, offset)
              orig.transition_out = defaultTransition()
              draft.video_clips.splice(placed.index + 1, 0, rightClip)
            } else {
              const speed = Number(orig.speed ?? 1.0) || 1.0
              const origStart = orig.trim_start_ms ?? 0
              const origEnd = orig.trim_end_ms ?? orig.source_duration_ms ?? origStart + Math.round(placed.durationMs * speed)
              const rawSplit = orig.reverse ? Math.round(origEnd - offset * speed) : Math.round(origStart + offset * speed)
              const splitSrcMs = Math.max(origStart + MIN_CLIP_MS, Math.min(origEnd - MIN_CLIP_MS, rawSplit))
              const rightClip: TimelineVideoClip = {
                ...JSON.parse(JSON.stringify(orig)),
                id: rightId,
                trim_start_ms: orig.reverse ? origStart : splitSrcMs,
                trim_end_ms: orig.reverse ? splitSrcMs : origEnd,
              }
              if (orig.reverse) {
                orig.trim_start_ms = splitSrcMs
                orig.trim_end_ms = origEnd
              } else {
                orig.trim_end_ms = splitSrcMs
              }
              orig.freeze_frame_ms = null
              orig.transition_out = defaultTransition()
              draft.video_clips.splice(placed.index + 1, 0, rightClip)
            }
          } else if (act === 'update') {
            const isAll = cmd.clip_id === '*' || cmd.clip_id === 'all'
            const targets = isAll ? draft.video_clips : draft.video_clips.filter((c) => c.id === String(cmd.clip_id))
            targets.forEach((c, idx) => {
              if (cmd.speed != null && c.media_type === 'video') c.speed = Math.max(0.25, Math.min(4.0, Number(cmd.speed) || 1))
              if (typeof cmd.reverse === 'boolean' && c.media_type === 'video') c.reverse = cmd.reverse
              if (typeof cmd.muted === 'boolean') c.muted = cmd.muted
              if (cmd.volume != null) c.volume = Math.max(0, Math.min(2, Number(cmd.volume)))
              if (cmd.freeze_frame_ms !== undefined && c.media_type === 'video') {
                c.freeze_frame_ms = cmd.freeze_frame_ms ? Math.max(FREEZE_MIN_MS, Math.min(FREEZE_MAX_MS, Math.round(Number(cmd.freeze_frame_ms)))) : null
              }
              if (cmd.fit_mode && ['inherit', 'cover', 'contain'].includes(String(cmd.fit_mode))) {
                c.fit_mode = cmd.fit_mode
              }
              if (cmd.transition_out && typeof cmd.transition_out === 'object') {
                // 当批量 '*' 设置转场时，末段不设置末尾转场
                if (!isAll || idx < targets.length - 1) {
                  c.transition_out = { ...defaultTransition(), ...(c.transition_out || {}), ...cmd.transition_out }
                }
              }
              if (cmd.color && typeof cmd.color === 'object') {
                c.color = { ...defaultColor(), ...(c.color || {}), ...cmd.color }
              }
              if (cmd.ken_burns && typeof cmd.ken_burns === 'object' && c.media_type === 'image') {
                c.ken_burns = { ...defaultKenBurns(), ...(c.ken_burns || {}), ...cmd.ken_burns }
              }
            })
          } else if (act === 'set_settings') {
            if (cmd.aspect_ratio && ['16:9', '9:16', '1:1', 'source'].includes(String(cmd.aspect_ratio))) {
              aspectRatio.value = cmd.aspect_ratio as TimelineAspectRatio
            }
            if (cmd.fps === 24 || cmd.fps === 30) fps.value = cmd.fps
            if (cmd.resolution_preset && ['720p', '1080p', 'source'].includes(String(cmd.resolution_preset))) {
              resolutionPreset.value = cmd.resolution_preset as TimelineResolutionPreset
            }
            if (cmd.fit_mode && ['cover', 'contain'].includes(String(cmd.fit_mode))) {
              draft.canvas.fit_mode = cmd.fit_mode
            }
          }
        }
      })
      editorDockOpen.value = true
      toast.success(label)
      return
    }

    if (kind === 'upsert_subtitles') {
      const mode = String(op.mode || 'upsert')
      const incoming = Array.isArray(op.subtitles) ? (op.subtitles as Array<Record<string, any>>) : []
      if (!incoming.length) return
      let firstSid: string | null = null
      mutate(label, (draft) => {
        if (mode === 'replace') draft.subtitle_clips = []
        for (const item of incoming) {
          const text = String(item.text || '').trim()
          if (!text) continue
          const sMs = Math.max(0, Math.round(Number(item.start_ms ?? 0)))
          const eMs = Math.max(sMs + 200, Math.round(Number(item.end_ms ?? sMs + 2200)))
          const st = { ...defaultSubtitleStyle(), ...(item.style || {}) }
          if (item.id && mode === 'upsert') {
            const existing = draft.subtitle_clips.find((x) => x.id === String(item.id))
            if (existing) {
              existing.text = text
              existing.start_ms = sMs
              existing.end_ms = eMs
              existing.style = st
              if (!firstSid) firstSid = existing.id
              continue
            }
          }
          const sid = item.id ? String(item.id) : genClipId('sc')
          if (!firstSid) firstSid = sid
          draft.subtitle_clips.push({ id: sid, text, start_ms: sMs, end_ms: eMs, style: st })
        }
      })
      if (firstSid) selection.value = { kind: 'subtitle', clipId: firstSid }
      editorDockOpen.value = true
      toast.success(label)
    }
  }

  onScopeDispose(() => {
    if (saveTimer) clearTimeout(saveTimer)
    if (pollTimer) clearTimeout(pollTimer)
    onRenderCompletedCallbacks.clear()
  })

  return {
    boardId,
    timelines,
    activeTimelineId,
    loading,
    loaded,
    saving,
    saveError,
    title,
    aspectRatio,
    fps,
    resolutionPreset,
    lockVersion,
    timeline,
    layout,
    durationMs,
    selectedClipId,
    selection,
    selectedVideoIds,
    selectedAudioRefs,
    selectedSubtitleIds,
    selectedOverlayIds,
    selectedVideoClips,
    selectedAudioItems,
    selectedSubtitles,
    overlayClips,
    selectedOverlay,
    selectedOverlays,
    totalSelectedCount,
    isBatchSelection,
    selectedClip,
    selectedAudio,
    selectedSubtitle,
    isVideoClipSelected,
    isAudioClipSelected,
    isSubtitleClipSelected,
    isOverlayClipSelected,
    clearSelection,
    selectVideoClip,
    selectAudioClip,
    selectSubtitleClip,
    selectOverlayClip,
    selectAllVideoClips,
    setMarqueeSelection,
    moveVideoClipSelection,
    shiftSelectedVideoClipsOrder,
    batchUpdateSelectedVideoClips,
    duplicateSelectedVideoClips,
    shiftSelectedAudioClipsBy,
    batchUpdateSelectedAudioClips,
    shiftSelectedSubtitleClipsBy,
    batchUpdateSelectedSubtitleStyle,
    removeSelectedItems,
    nodeClipRanks,
    editorDockOpen,
    editorFullscreen,
    exportModalOpen,
    canUndo: computed(() => undoStack.value.length > 0),
    canRedo: computed(() => redoStack.value.length > 0),
    replacementCandidates,
    renders,
    activeRender,
    loadForBoard,
    ensureLoaded,
    saveNow,
    undo,
    redo,
    switchVersion,
    createVersion,
    renameActiveVersion,
    deleteVersion,
    addNodesToTimeline,
    addLibraryResources,
    reorderVideoClips,
    trimVideoClip,
    setImageDuration,
    splitVideoClipAt,
    splitAtPlayhead,
    duplicateVideoClip,
    removeVideoClip,
    updateVideoClip,
    addAudioTrack,
    removeAudioTrack,
    addAudioToTrack,
    updateAudioClip,
    removeAudioClip,
    updateAudioTrack,
    setClipTransition,
    setClipColor,
    setClipKenBurns,
    setClipSpeed,
    setClipFreezeFrame,
    addSubtitleClip,
    updateSubtitleClip,
    updateSubtitleStyle,
    removeSubtitleClip,
    addStickerOverlay,
    addTextOverlay,
    addMosaicOverlay,
    updateOverlayClip,
    duplicateOverlayClip,
    removeOverlayClip,
    shiftSelectedOverlayClipsBy,
    importSubtitles,
    setAspectRatio,
    setCanvasFitMode,
    setResolutionPreset,
    setFps,
    syncExactVideoDuration,
    syncCanvasReplacementCandidates,
    replaceClipMedia,
    replaceAllDetectedClips,
    refreshRenders,
    handleRenderWsEvent,
    startRender,
    cancelRender,
    applyAssistantTimelineOp,
    onRenderCompleted,
  }
}

export type TimelineStore = ReturnType<typeof useTimelineStore>
