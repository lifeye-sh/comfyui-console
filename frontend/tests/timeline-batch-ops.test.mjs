import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import ts from 'typescript'

function moduleUrl(path, replace = {}) {
  let js = ts.transpileModule(readFileSync(new URL(path, import.meta.url), 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
  }).outputText
  for (const [from, to] of Object.entries(replace)) js = js.replace(from, JSON.stringify(to))
  return 'data:text/javascript;base64,' + Buffer.from(js).toString('base64')
}

const typesUrl = moduleUrl('../src/v2/features/canvas-free/editor/types.ts')
const batchOps = await import(
  moduleUrl('../src/v2/features/canvas-free/editor/batchOps.ts', {
    "'./types'": typesUrl,
  })
)

const vid = (id, extra = {}) => ({
  id,
  media_type: 'video',
  resource_id: Number(id.replace(/\D+/g, '')) || 1,
  speed: 1,
  volume: 1,
  muted: false,
  ...extra,
})

const img = (id, extra = {}) => ({
  id,
  media_type: 'image',
  resource_id: Number(id.replace(/\D+/g, '')) || 1,
  duration_ms: 3000,
  volume: 1,
  muted: false,
  ...extra,
})

test('resolveOrderedSelection handles replace, toggle, and forward/backward shift-range', () => {
  const ordered = ['c1', 'c2', 'c3', 'c4', 'c5']
  const r1 = batchOps.resolveOrderedSelection(ordered, [], null, 'c2', 'replace')
  assert.deepEqual(r1.selected, ['c2'])
  assert.equal(r1.anchorId, 'c2')

  const r2 = batchOps.resolveOrderedSelection(ordered, r1.selected, r1.anchorId, 'c4', 'range')
  assert.deepEqual(r2.selected, ['c2', 'c3', 'c4'])
  assert.equal(r2.anchorId, 'c2')

  const r3 = batchOps.resolveOrderedSelection(ordered, r2.selected, r2.anchorId, 'c3', 'toggle')
  assert.deepEqual(r3.selected, ['c2', 'c4'])

  const r4 = batchOps.resolveOrderedSelection(ordered, r3.selected, 'c4', 'c1', 'range')
  assert.deepEqual(r4.selected, ['c1', 'c2', 'c3', 'c4'])
})

test('moveVideoClipsGroup moves contiguous and non-contiguous selections accurately', () => {
  const clips = [vid('a'), vid('b'), vid('c'), vid('d'), vid('e')]

  const fwd = batchOps.moveVideoClipsGroup(clips, ['b', 'c'], 1, 4)
  assert.deepEqual(fwd.map((c) => c.id), ['a', 'd', 'e', 'b', 'c'])

  const bwd = batchOps.moveVideoClipsGroup(clips, ['c', 'd'], 3, 0)
  assert.deepEqual(bwd.map((c) => c.id), ['c', 'd', 'a', 'b', 'e'])

  const nonContig = batchOps.moveVideoClipsGroup(clips, ['b', 'd'], 1, 4)
  assert.deepEqual(nonContig.map((c) => c.id), ['a', 'c', 'e', 'b', 'd'])

  const gatherSelected = batchOps.moveVideoClipsGroup(clips, ['b', 'd'], 1, 3)
  assert.deepEqual(gatherSelected.map((c) => c.id), ['a', 'c', 'b', 'd', 'e'])
})

test('shiftSelectedVideoClips moves clips left/right/start/end with boundary guards', () => {
  const clips = [vid('a'), vid('b'), vid('c'), vid('d')]

  const prev = batchOps.shiftSelectedVideoClips(clips, ['b', 'c'], 'prev')
  assert.deepEqual(prev.map((c) => c.id), ['b', 'c', 'a', 'd'])

  const prevLocked = batchOps.shiftSelectedVideoClips(prev, ['b', 'c'], 'prev')
  assert.deepEqual(prevLocked.map((c) => c.id), ['b', 'c', 'a', 'd'])

  const next = batchOps.shiftSelectedVideoClips(clips, ['b', 'c'], 'next')
  assert.deepEqual(next.map((c) => c.id), ['a', 'd', 'b', 'c'])

  const toEnd = batchOps.shiftSelectedVideoClips(clips, ['a', 'c'], 'end')
  assert.deepEqual(toEnd.map((c) => c.id), ['b', 'd', 'a', 'c'])

  const toStart = batchOps.shiftSelectedVideoClips(clips, ['b', 'd'], 'start')
  assert.deepEqual(toStart.map((c) => c.id), ['b', 'd', 'a', 'c'])
})

test('duplicateSelectedVideoClipsInPlace inserts cloned clips right after the last selected item', () => {
  const clips = [vid('a'), img('b'), vid('c')]
  let seq = 0
  const { nextClips, duplicatedIds } = batchOps.duplicateSelectedVideoClipsInPlace(
    clips,
    ['a', 'c'],
    () => `copy_${++seq}`,
  )
  assert.deepEqual(nextClips.map((c) => c.id), ['a', 'b', 'c', 'copy_1', 'copy_2'])
  assert.deepEqual(duplicatedIds, ['copy_1', 'copy_2'])
})

test('applyBatchVideoPatch updates video/image properties selectively and skips trailing transition', () => {
  const clips = [vid('v1'), img('i1'), vid('v2')]
  const touched = batchOps.applyBatchVideoPatch(clips, ['v1', 'i1', 'v2'], {
    speed: 9.9,
    image_duration_ms: 4500,
    muted: true,
    fit_mode: 'contain',
    color: { preset: 'warm' },
    ken_burns: { enabled: true, preset: 'zoom_out' },
    transition_out: { type: 'crossfade', duration_ms: 600 },
  })
  assert.equal(touched, 3)
  assert.equal(clips[0].speed, 4.0)
  assert.equal(clips[0].muted, true)
  assert.equal(clips[0].transition_out.type, 'crossfade')
  assert.equal(clips[1].speed, undefined)
  assert.equal(clips[1].duration_ms, 4500)
  assert.equal(clips[1].ken_burns.enabled, true)
  assert.equal(clips[1].transition_out.type, 'crossfade')
  assert.equal(clips[2].speed, 4.0)
  assert.equal(clips[2].fit_mode, 'contain')
  assert.equal(clips[2].transition_out, undefined)
})

test('shiftSelectedAudioClips and shiftSelectedSubtitleClips preserve relative offsets at 0ms boundary', () => {
  const tracks = [
    {
      id: 't1',
      name: 'BGM',
      role: 'bgm',
      muted: false,
      volume: 1,
      clips: [
        { id: 'a1', resource_id: 1, start_ms: 500, volume: 1 },
        { id: 'a2', resource_id: 2, start_ms: 2500, volume: 1 },
      ],
    },
  ]
  const applied = batchOps.shiftSelectedAudioClips(
    tracks,
    [
      { trackId: 't1', clipId: 'a1' },
      { trackId: 't1', clipId: 'a2' },
    ],
    -1200,
  )
  assert.equal(applied, -500)
  assert.equal(tracks[0].clips[0].start_ms, 0)
  assert.equal(tracks[0].clips[1].start_ms, 2000)

  const subs = [
    { id: 's1', text: 'One', start_ms: 1000, end_ms: 2000 },
    { id: 's2', text: 'Two', start_ms: 3000, end_ms: 4200 },
  ]
  batchOps.shiftSelectedSubtitleClips(subs, ['s1', 's2'], 500)
  assert.equal(subs[0].start_ms, 1500)
  assert.equal(subs[0].end_ms, 2500)
  assert.equal(subs[1].start_ms, 3500)
  assert.equal(subs[1].end_ms, 4700)
})
