import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import ts from 'typescript'

const source = readFileSync(new URL('../src/v2/features/canvas-free/nodeClipboard.ts', import.meta.url), 'utf8')
const { outputText } = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } })
const { captureFragment, instantiateFragment } = await import('data:text/javascript;base64,' + Buffer.from(outputText).toString('base64'))
const node = (id, kind, x, y, payload, label_ids = []) => ({
  id: String(id), position: { x, y }, dimensions: { width: 200, height: 90 }, data: { canvas: { kind, payload, label_ids } },
})

test('copying preserves internal workflow slots, manual dimensions and reusable media without claiming a running task', () => {
  const original = [
    node(3, 'content', 60, 120, { resource_id: 9, source: 'run_output', run_task_id: 92, tail_of: 1 }),
    node(-4, 'generator', 300, 95, { width: 240, height: 180, workflow_version_id: 7, run: { task_id: 92 },
      canvas_client_id: 'original', params: { image: 81, __canvas_ref: { node_id: 3 }, source_refs: [3] } }, [4, 6]),
  ]
  const edges = [{ source: '3', target: '-4', targetHandle: 'wf:7:1' }, { source: '8', target: '-4' }]
  const fragment = captureFragment(original, edges)
  original[1].data.canvas.payload.params.image = 555
  let id = -9
  const create = () => instantiateFragment(fragment, { x: 1200, y: -30 }, new Set([6]), () => ({ id: id--, clientId: 'fresh' + id }))
  const first = create(), second = create()
  assert.deepEqual(first.edges, [{ source: '-9', target: '-10', targetHandle: 'wf:7:1', sourceHandle: 'out' }])
  assert.deepEqual(first.nodes.map(n => [n.pos_x, n.pos_y]), [[1200, -5], [1440, -30]])
  assert.deepEqual(first.nodes[0].payload, { resource_id: 9, source: 'library', canvas_client_id: 'fresh-10' })
  assert.deepEqual(first.nodes[1].payload, { width: 240, height: 180, workflow_version_id: 7, canvas_client_id: 'fresh-11', params: { image: 81 } })
  assert.deepEqual(first.nodes[1].label_ids, [6])
  assert.equal(original[1].data.canvas.payload.run.task_id, 92)
  first.nodes[1].payload.params.image = 0
  assert.equal(second.nodes[1].payload.params.image, 81)
  assert.notEqual(first.nodes[1].payload.canvas_client_id, second.nodes[1].payload.canvas_client_id)
})

test('an empty selection produces no new clipboard, notes remain independently editable', () => {
  assert.equal(captureFragment([], []), undefined)
  const note = node(7, 'note', -300, -200, { text: '已有正文', width: null, height: null }, [2])
  const captured = captureFragment([note], [])
  const { nodes } = instantiateFragment(captured, {x: 0, y: 0}, new Set([2]), () => ({id: -1, clientId: 'n'}))
  nodes[0].payload.text = '新便签'
  assert.equal(note.data.canvas.payload.text, '已有正文')
  assert.deepEqual(nodes[0].label_ids, [2])
  assert.equal(nodes[0].width, null)
})
