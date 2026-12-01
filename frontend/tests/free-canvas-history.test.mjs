import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { effectScope, ref, shallowRef } from 'vue'
import ts from 'typescript'

const src = readFileSync(new URL('../src/v2/features/canvas-free/useCanvasHistory.ts', import.meta.url), 'utf8')
const js = ts.transpileModule(src, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } }).outputText
const absolute = js.replace("'vue'", JSON.stringify(import.meta.resolve('vue')))
const { useCanvasHistory } = await import('data:text/javascript;base64,' + Buffer.from(absolute).toString('base64'))

const node = (id, clientId) => ({ id, data: { canvas: { payload: { canvas_client_id: clientId } } } })
const link = (source, targetHandle) => ({ source, target: '90', sourceHandle: 'out', targetHandle })

test('fragment removal and insertion replay all ports and nodes after board reload', () => {
  const values = new Map()
  globalThis.sessionStorage = { getItem: k => values.get(k), setItem: (k, v) => values.set(k, v) }
  const make = (id, client = '') => ({ id, position: { x: 30, y: 60 },
    data: { canvas: { kind: 'note', payload: { text: id, ...(client ? { canvas_client_id: client } : {}) }, label_ids: [2] } } })
  const nodes = ref([make('72'), make('90'), make('100')])
  const edges = ref([{ ...link('72', 'wf:7:1'), id: 'original' }])
  let seq = 300
  const scope = effectScope()
  const setup = () => useCanvasHistory(() => 4, () => nodes.value, () => edges.value,
    (removed, added) => { edges.value = [...edges.value.filter(e => !removed.includes(e.id)), ...added.map(e => ({ ...e, id: String(++seq) }))] },
    () => {}, (removed, added) => { nodes.value = [...nodes.value.filter(n => !removed.includes(n.id)), ...added] },
    n => Number(n.id) > 0 ? n.id : String(++seq))
  try {
    let history = scope.run(setup)
    assert.ok(history.removeFragment(['72', '100'], [], '删除'))
    assert.equal(nodes.value.length, 1)
    assert.equal(edges.value.length, 0)
    history = scope.run(setup)
    assert.ok(history.replay('undo'))
    assert.equal(edges.value[0].targetHandle, 'wf:7:1')
    assert.deepEqual(nodes.value.map(n => n.id).sort(), ['100','72','90'])
    assert.ok(history.replay('redo'))
    assert.equal(nodes.value.length, 1)
    assert.ok(history.addFragment([make('-4','A'),make('-5','B')],
      [{ source:'-4', target:'-5', sourceHandle:'out', targetHandle:'wf:7:0' }], '粘贴'))
    nodes.value[1].id = '80'
    nodes.value[2].id = '81'
    nodes.value[1].data.canvas.payload.text = 'edited after paste'
    edges.value[0].source = '80'
    edges.value[0].target = '81'
    history = scope.run(setup)
    assert.ok(history.replay('undo'))
    assert.ok(history.replay('redo'))
    assert.deepEqual(nodes.value.map(n => n.id), ['90','80','81'])
    assert.equal(nodes.value[1].data.canvas.payload.text, 'edited after paste')
    assert.equal(edges.value[0].targetHandle, 'wf:7:0')
    edges.value.push({id:'other', ...link('81','in')})
    assert.equal(history.replay('undo'), false)
  } finally { scope.stop(); delete globalThis.sessionStorage }
})

test('undo and redo a two-input swap after server IDs replace temporary IDs', () => {
  const values = new Map()
  globalThis.sessionStorage = { getItem: key => values.get(key), setItem: (key, value) => values.set(key, value) }
  const board = ref(1)
  const nodes = shallowRef([node('-1', 'client-A'), node('81'), node('90')])
  const a = link('-1', 'wf:1:0'), b = link('81', 'wf:1:1')
  const edges = shallowRef([{ id: 'e1', ...a }, { id: 'e2', ...b }])
  let next = 100
  const scope = effectScope()
  const setup = () => useCanvasHistory(() => board.value, () => nodes.value, () => edges.value, (remove, add) => {
    edges.value = [...edges.value.filter(e => !remove.includes(e.id)), ...add.map(e => ({ ...e, id: String(next++) }))]
  })
  try {
    const history = scope.run(setup)
    assert.ok(history.replaceEdges(['e1', 'e2'], [{ ...a, targetHandle: b.targetHandle }, { ...b, targetHandle: a.targetHandle }], '交换输入'))
    nodes.value = [node('1001', 'client-A'), node('81'), node('90')]
    edges.value = edges.value.map(e => ({ ...e, source: e.source === '-1' ? '1001' : e.source }))
    const reloaded = scope.run(setup)
    assert.ok(reloaded.replay('undo'))
    assert.deepEqual(edges.value.map(e => [e.source, e.targetHandle]), [['1001', 'wf:1:0'], ['81', 'wf:1:1']])
    assert.ok(reloaded.replay('redo'))
    assert.deepEqual(edges.value.map(e => [e.source, e.targetHandle]), [['1001', 'wf:1:1'], ['81', 'wf:1:0']])
    assert.equal(reloaded.replaceEdges([], [link('81', 'wf:1:0')], '重复连接'), false)
    board.value = 2
    assert.equal(reloaded.undo.value, null)
    board.value = 1
    assert.ok(reloaded.replay('undo'))
    edges.value = []
    assert.equal(reloaded.replay('redo'), false)
  } finally {
    scope.stop()
    delete globalThis.sessionStorage
  }
})

test('group moves, connections and resizing share a timeline across save, reload and board switches', () => {
  const values = new Map()
  globalThis.sessionStorage = { getItem: key => values.get(key), setItem: (key, value) => values.set(key, value) }
  const board = ref(1)
  const make = (id, client, x) => ({ ...node(id, client), position: { x, y: 0 } })
  const nodes = ref([make('-1', 'client-moving', 10), make('90', '', 100)])
  const edges = ref([])
  const scope = effectScope()
  const setup = () => useCanvasHistory(() => board.value, () => nodes.value, () => edges.value, (remove, add) => {
    edges.value = [...edges.value.filter(e => !remove.includes(e.id)), ...add.map(e => ({ ...e, id: 'edge' }))]
  }, updates => {
    for (const { id, value } of updates) {
      const n = nodes.value.find(n => n.id === id)
      for (const [key, val] of Object.entries(value)) {
        if (key === 'x' || key === 'y') n.position[key] = val
        else n.data.canvas.payload[key] = val
      }
    }
  })
  try {
    let history = scope.run(setup)
    assert.ok(history.changeGeometry([
      { id: '-1', before: { x: 10 }, after: { x: 30 } },
      { id: '90', before: { x: 100 }, after: { x: 120 } },
    ], '移动所选节点'))
    assert.ok(history.replaceEdges([], [link('-1', 'in')], '连接'))
    assert.ok(history.changeGeometry([{ id: '-1',
      before: { x: 30, width: null, height: null }, after: { x: 20, width: 250, height: 180 },
    }], '调整节点大小'))
    nodes.value[0].id = '88'
    edges.value[0].source = '88'
    history = scope.run(setup)
    assert.equal(history.undo.value.edit.label, '调整节点大小')
    board.value = 2
    assert.equal(history.replay('undo'), false)
    board.value = 1
    assert.ok(history.replay('undo'))
    assert.equal(nodes.value[0].data.canvas.payload.width, null)
    assert.equal(nodes.value[0].position.x, 30)
    assert.ok(history.replay('undo'))
    assert.equal(edges.value.length, 0)
    nodes.value[0].position.y = 15 // an unrelated edit must survive both directions
    assert.ok(history.replay('undo'))
    assert.deepEqual(nodes.value.map(n => n.position), [{ x:10, y:15 }, { x:100, y:0 }])
    nodes.value[1].position.x = 99
    assert.equal(history.replay('redo'), false)
    assert.equal(nodes.value[0].position.x, 10)
    nodes.value[1].position.x = 100
    assert.ok(history.replay('redo'))
    assert.ok(history.replay('redo'))
    assert.ok(history.replay('redo'))
    assert.deepEqual(nodes.value[0].position, { x:20, y:15 })
    assert.equal(nodes.value[0].data.canvas.payload.width, 250)
    assert.ok(history.changeGeometry([{ id: '88', before: { width: 250, height: 180 }, after: { width: null, height: null } }], '恢复自适应大小'))
    assert.ok(history.replay('undo'))
    assert.equal(nodes.value[0].data.canvas.payload.height, 180)
    assert.equal(history.changeGeometry([{ id: '88', before: { x: 20 }, after: { x: 20 } }], '移动节点'), false)
    assert.ok(history.replay('redo'))
    assert.equal(nodes.value[0].data.canvas.payload.height, null)
  } finally {
    scope.stop()
    delete globalThis.sessionStorage
  }
})


test('workflow change replays parameters and ports together across saved history', () => {
  const saved = new Map()
  globalThis.sessionStorage = { getItem: k => saved.get(k), setItem: (k,v) => saved.set(k,v) }
  const nodes=ref([node('1','source'),node('2','generator')])
  const before={workflow_version_id:10,params:{steps:28}}
  const after={workflow_version_id:20,params:{steps:28,guidance:4}}
  nodes.value[1].data.canvas.payload={...nodes.value[1].data.canvas.payload,...before}
  const edges=ref([{id:'old',source:'1',target:'2',sourceHandle:'out',targetHandle:'wf:10:0'}])
  const scope=effectScope()
  let count=1
  const setup=()=>useCanvasHistory(()=>1,()=>nodes.value,()=>edges.value,
    (remove,add)=>{edges.value=[...edges.value.filter(e=>!remove.includes(e.id)),...add.map(e=>({...e,id:String(++count)}))]},
    ()=>{},()=>{},n=>n.id,
    (id,patch)=>Object.assign(nodes.value.find(n=>n.id===id).data.canvas.payload,patch))
  try {
    let history=scope.run(setup)
    assert.equal(history.replaceEdges(['old'],[{source:'1',target:'2',sourceHandle:'out',targetHandle:'wf:20:2'}],
      '切换工作流',{id:'2',before,after}),true)
    assert.equal(nodes.value[1].data.canvas.payload.workflow_version_id,20)
    history=scope.run(setup)
    assert.equal(history.replay('undo'),true)
    assert.equal(edges.value[0].targetHandle,'wf:10:0')
    assert.deepEqual(nodes.value[1].data.canvas.payload.params,{steps:28})
    assert.equal(history.replay('redo'),true)
    assert.equal(edges.value[0].targetHandle,'wf:20:2')
    assert.equal(nodes.value[1].data.canvas.payload.workflow_version_id,20)
  } finally {scope.stop();delete globalThis.sessionStorage}
})
