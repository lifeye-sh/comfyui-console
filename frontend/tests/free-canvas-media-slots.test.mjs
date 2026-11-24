import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import ts from 'typescript'

const source = readFileSync(new URL('../src/v2/features/canvas-free/mediaSlots.ts', import.meta.url), 'utf8')
const { outputText } = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } })
const { resolveMediaSlots } = await import('data:text/javascript;base64,' + Buffer.from(outputText).toString('base64'))
const schema = [
  { key: 'last', label: '尾帧', type: 'image', media_order: 3 },
  { key: 'text', type: 'textarea' },
  { key: 'first', label: '首帧', type: 'image', media_order: 1 },
  { key: 'references', type: 'image', media_order: 4, multiple: true, max_items: 2 },
]
const wire = (id, resourceId, port = 'in') => ({ id: String(id), resourceId, source: String(id), port, mediaType: 'image' })

test('legacy edges fill slots in display order; explicit bindings reserve their resource first', () => {
  const legacy = [wire(101, 19), wire(102, 23)]
  assert.deepEqual(resolveMediaSlots(schema, 7, legacy, {}).slots.map(s => s.values), [[19], [23], []])
  const partial = [...legacy, wire(103, 19, 'wf:7:0'), wire(104, 41), wire(105, 42), wire(106, 43)]
  const preview = resolveMediaSlots(schema, 7, partial, {})
  assert.equal(preview.error, '')
  assert.deepEqual(preview.slots.map(s => s.values), [[23], [19], [41, 42]])
})

test('named bindings support one image in two explicit slots; stored params are kept for unbound slots', () => {
  const saved = resolveMediaSlots(schema, 7, [wire(1, 17, 'wf:7:0')], { last: 23, first: 15 })
  assert.deepEqual(saved.slots.map(s => s.values), [[15], [17], []])
  const repeated = resolveMediaSlots(schema, 7, [wire(1, 17, 'wf:7:0'), wire(2, 17, 'wf:7:2')], {})
  assert.deepEqual(repeated.slots.map(s => s.values), [[17], [17], []])
})

test('stale and incompatible named connections are identified on the generator', () => {
  const stale = resolveMediaSlots(schema, 7, [wire(1, 17, 'wf:3:0')], {})
  assert.match(stale.error, /旧工作流/)
  assert.deepEqual(stale.orphanPorts, ['wf:3:0'])
  const mismatch = resolveMediaSlots(schema, 7, [{ ...wire(1, 17, 'wf:7:2'), mediaType: 'audio' }], {})
  assert.match(mismatch.error, /首帧/)
  const full = resolveMediaSlots(schema, 7, [wire(1, 17, 'wf:7:0'), wire(2, 22, 'wf:7:0')], {})
  assert.match(full.error, /最多接入 1 个/)
})
