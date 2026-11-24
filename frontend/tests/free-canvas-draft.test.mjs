import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import ts from 'typescript'

const code = readFileSync(new URL('../src/v2/features/canvas-free/canvasDraft.ts', import.meta.url), 'utf8')
const js = ts.transpileModule(code, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext } }).outputText
const { mergeDraft, deltaBetween } = await import('data:text/javascript;base64,' + Buffer.from(js).toString('base64'))
const note = (id, text) => ({ id, kind: 'note', pos_x: 10, pos_y: 20, width: null, height: null, label_ids: [], payload: { text } })
const graph = (...nodes) => ({ id: 8, project_id: 1, title: 'draft', episode_id: null, lock_version: 1, viewport: null, nodes, edges: [] })
const link = (id, from, to) => ({ id, from_node_id: from, from_port: 'out', to_node_id: to, to_port: 'in' })

test('hard refresh after reversing an in-flight deletion restores the archived identities and ports', () => {
  const a = note(41, '保留此节点'), b = note(45, '端点')
  const base = { ...graph(a,b), edges: [link(83,41,45)] }
  const remote = graph(b)
  const draft = { base, nodes: [a], edges: base.edges, removedNodes: [], removedEdges: [], restoredNodes: [41], restoredEdges: [83] }
  const result = mergeDraft(draft, remote)
  assert.deepEqual(result.conflicts, [])
  assert.deepEqual(result.board.nodes.map(n=>n.id).sort(), [41,45])
  assert.deepEqual(result.board.edges, base.edges)
})

test('offline edits to separate fields merge and equal edits require no choice', () => {
  const base = graph(note(41, 'old'))
  const local = structuredClone(base), remote = structuredClone(base)
  local.nodes[0].payload.text = 'local'
  local.nodes[0].pos_y = remote.nodes[0].pos_y = 70
  remote.nodes[0].pos_x = 300
  const merged = mergeDraft(deltaBetween(base, local), remote)
  assert.deepEqual(merged.conflicts, [])
  assert.equal(merged.board.nodes[0].pos_x, 300)
  assert.equal(merged.board.nodes[0].pos_y, 70)
  assert.equal(merged.board.nodes[0].payload.text, 'local')
})

test('overlapping edits keep both values and respect per-field choices', () => {
  const base = graph(note(41, 'old')), local = graph(note(41,'one')), remote = graph(note(41,'two'))
  local.nodes[0].payload.params = { steps: 20, strength: 0.8 }
  remote.nodes[0].payload.params = { steps: 24, seed: 1 }
  const d = deltaBetween(base,local), merged = mergeDraft(d, remote)
  assert.equal(merged.conflicts.length, 2)
  const choice = Object.fromEntries(merged.conflicts.map(c => [c.key, c.local === 'one' ? 'local' : 'remote']))
  const result = mergeDraft(d, remote, choice).board.nodes[0].payload
  assert.equal(result.text, 'one')
  assert.deepEqual({ ...result.params }, { steps: 24, strength: 0.8, seed: 1 })
})

test('response lost after creation maps a client node and edge to their persisted IDs', () => {
  const base = graph(note(8,'existing')), desired = structuredClone(base)
  const created = note(-2,'new'); created.payload.canvas_client_id = 'test-uuid'
  desired.nodes.push(created); desired.edges.push(link(-3,8,-2))
  const remote = structuredClone(desired); remote.nodes[1].id = 22; remote.edges = [link(24,8,22)]
  const merged = mergeDraft(deltaBetween(base,desired), remote)
  assert.deepEqual(merged.conflicts, [])
  assert.deepEqual(merged.board, remote)
  assert.deepEqual(deltaBetween(remote,merged.board).nodes, [])
})

test('a remote deletion can be accepted or the edited note recovered as a new node', () => {
  const base = graph(note(9,'old')), local = graph(note(9,'offline')), remote = graph()
  const d = deltaBetween(base,local), unresolved = mergeDraft(d,remote)
  assert.equal(unresolved.conflicts.length, 1)
  const key = unresolved.conflicts[0].key
  assert.equal(mergeDraft(d,remote,{ [key]: 'remote' }).board.nodes.length,0)
  const restored = mergeDraft(d,remote,{ [key]: 'local' }).board.nodes[0]
  assert.ok(restored.id < 0)
  assert.equal(restored.payload.text, 'offline')
})


test('deletions made while creation acknowledgement was in flight survive hard reload', () => {
  const base = graph(note(1,'old')), remote = structuredClone(base)
  const n = note(2,'new'); n.payload.canvas_client_id = 'new-key'
  remote.nodes.push(n)
  remote.edges.push(link(7,1,2))
  const d = deltaBetween(base,base)
  d.removedNodes = [-1]; d.removedClients = [{ id: -1, client: 'new-key' }]
  d.removedEdges = [-2]; d.removedLinks = [link(-2,1,-1)]
  const result = mergeDraft(d,remote)
  assert.deepEqual(result.conflicts,[])
  assert.deepEqual(result.board.nodes,base.nodes)
  assert.deepEqual(result.board.edges,[])
})

test('new wire to a remotely deleted endpoint can recover the endpoint or accept the deletion', () => {
  const base = graph(note(1,'a'),note(2,'b')), local = structuredClone(base), remote = graph(note(1,'a'))
  local.edges.push(link(-1,1,2))
  const d = deltaBetween(base, local), conflict = mergeDraft(d,remote)
  assert.equal(conflict.conflicts.length,1)
  const key = conflict.conflicts[0].key
  assert.equal(mergeDraft(d,remote,{ [key]:'remote' }).board.edges.length,0)
  const recovered = mergeDraft(d,remote,{ [key]:'local' }).board
  assert.equal(recovered.nodes.length,2)
  assert.equal(recovered.edges[0].to_node_id,recovered.nodes.find(n=>n.payload.text==='b').id)
})

test('a node size stored twice produces one consistent choice per dimension', () => {
  const base=graph(note(1,'x')), local=structuredClone(base), remote=structuredClone(base)
  local.nodes[0].width=local.nodes[0].payload.width=270
  remote.nodes[0].width=remote.nodes[0].payload.width=330
  const d=deltaBetween(base,local), result=mergeDraft(d,remote)
  assert.equal(result.conflicts.length,1)
  const chosen=mergeDraft(d,remote,{ [result.conflicts[0].key]:'remote' }).board.nodes[0]
  assert.equal(chosen.width,330)
  assert.equal(chosen.payload.width,330)
})
