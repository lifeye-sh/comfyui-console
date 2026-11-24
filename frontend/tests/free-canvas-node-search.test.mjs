import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import ts from 'typescript'

const source = readFileSync(new URL('../src/v2/features/canvas-free/nodeSearch.ts', import.meta.url), 'utf8')
const { outputText } = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } })
const { searchCanvasNodes } = await import('data:text/javascript;base64,' + Buffer.from(outputText).toString('base64'))
const node = (id, kind, payload, label_ids = []) => ({ id: String(id), data: { canvas: { kind, payload, label_ids } } })
const nodes = [
  node(1, 'content', { title: '场景 A', resource_id: 382, media_type: 'image' }),
  node(2, 'generator', { workflow_name: '工作流 B', prompt: '镜头切向远山', run: { task_id: 982 } }, [7]),
  node(-3, 'note', { text: '检查远山剪影' }),
]
const labels = [{ id: 7, name: '待修改' }]
const find = query => searchCanvasNodes(nodes, labels, query)

test('searches visible fields, labels and identifiers across terms', () => {
  assert.deepEqual(find('　ｂ　远山  待修改').map(row => row.id), ['2'])
  assert.deepEqual(find('场景 Ａ #３８２ 图片').map(row => row.id), ['1'])
  assert.equal(find('#-3')[0].title, '检查远山剪影')
  assert.deepEqual(find('远山').map(row => row.id), ['2', '-3'])
})

test('blank queries and internal task data generate no matches', () => {
  assert.deepEqual(find('  '), [])
  assert.deepEqual(find('982'), [])
  assert.deepEqual(searchCanvasNodes([], labels, '远山'), [])
})
