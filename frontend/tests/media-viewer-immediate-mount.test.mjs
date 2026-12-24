import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'

function readVue(relPath) {
  return readFileSync(new URL(relPath, import.meta.url), 'utf8')
}

test('MediaViewer loads immediately when mounted via v-if with open=true', () => {
  const src = readVue('../src/v2/components/MediaViewer.vue')
  assert.match(
    src,
    /watch\(\(\)\s*=>\s*\[props\.open,\s*activeOutput\.value\?\.id\][\s\S]*?void load\(\)[\s\S]*?\{\s*immediate:\s*true\s*\}/,
    'MediaViewer load watcher must specify { immediate: true } so v-if mounts trigger load()',
  )
  assert.match(
    src,
    /if\s*\(isText\.value\)\s*\{[\s\S]*?loadTextContent\(/,
    'MediaViewer text loading must run from load() so v-if mounts load text content immediately',
  )
})

test('ImageEditor loads immediately when mounted via v-if with open=true without TDZ', () => {
  const src = readVue('../src/v2/components/ImageEditor.vue')
  const watchMatch = src.match(
    /watch\(\(\)\s*=>\s*\[props\.open,\s*props\.resource\?\.id\][\s\S]*?load\(\)[\s\S]*?\{\s*immediate:\s*true\s*\}/,
  )
  assert.ok(
    watchMatch && watchMatch.index !== undefined,
    'ImageEditor load watcher must specify { immediate: true } so v-if mounts trigger load()',
  )
  for (const name of ['imgScale', 'imgX', 'imgY', 'currentAspect', 'outputScalePercent', 'srcUrl', 'error']) {
    const declIdx = src.search(new RegExp(`\\b(?:const|let)\\s+${name}\\b`))
    assert.ok(declIdx >= 0, `ImageEditor must declare ${name}`)
    assert.ok(
      declIdx < watchMatch.index,
      `ImageEditor ${name} must be declared before immediate load watcher to avoid TDZ ReferenceError`,
    )
  }
})
