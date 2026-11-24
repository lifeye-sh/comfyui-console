import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import ts from 'typescript'

const source = readFileSync(new URL('../src/v2/features/canvas-free/nodeLayout.ts', import.meta.url), 'utf8')
const { outputText } = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } })
const { planNodeLayout } = await import('data:text/javascript;base64,' + Buffer.from(outputText).toString('base64'))
const node = (id, x, y, width, height) => ({ id, position: { x, y }, dimensions: { width, height } })

test('aligns measured edges and centers of differently sized nodes in canvas coordinates', () => {
  const left = node('a', -100, -80, 30, 40)
  const right = node('b', 10, -25, 70, 15)
  const nodes = [right, left]
  assert.deepEqual(planNodeLayout(nodes, 'right').positions, [{ id: 'a', position: { x: 50, y: -80 } }])
  assert.deepEqual(planNodeLayout(nodes, 'bottom').positions, [{ id: 'a', position: { x: -100, y: -50 } }])
  assert.deepEqual(planNodeLayout(nodes, 'centerX').positions.map(p => p.position.x), [-45, -25])
  assert.deepEqual(planNodeLayout(nodes, 'centerY').positions.map(p => p.position.y), [-52.5, -65])
  assert.deepEqual(planNodeLayout(nodes, 'left').positions, [{ id: 'b', position: { x: -100, y: -25 } }])
  assert.deepEqual(planNodeLayout(nodes, 'top').positions, [{ id: 'b', position: { x: 10, y: -80 } }])
})

test('spaces interior nodes by their visible edges without moving the outer nodes', () => {
  const nodes = [node('d', 299, 402, 80, 60), node('b', 40, 20, 78, 42),
    node('a', -101, -98, 90, 20), node('c', 150, 221, 40, 48)]
  const horizontal = planNodeLayout(nodes, 'spaceX').positions
  const gapX = (299 - (-101) - 90 - 78 - 40) / 3
  assert.deepEqual(horizontal, [
    { id: 'b', position: { x: -101 + 90 + gapX, y: 20 } },
    { id: 'c', position: { x: -101 + 90 + gapX + 78 + gapX, y: 221 } },
  ])
  const vertical = planNodeLayout(nodes, 'spaceY').positions
  assert.deepEqual(vertical, [
    { id: 'b', position: { x: 40, y: 52 } },
    { id: 'c', position: { x: 150, y: 224 } },
  ])
  const applied = nodes.map(n => ({ ...n, position: horizontal.find(p => p.id === n.id)?.position ?? n.position }))
  assert.deepEqual(planNodeLayout(applied, 'spaceX'), { positions: [] })
})

test('leaves a cramped axis, unmeasured nodes and a two-node distribution untouched', () => {
  const a = node('a', -50, 0, 80, 60), b = node('b', -10, 120, 70, 60), c = node('c', 40, 300, 50, 70)
  for (const plan of [planNodeLayout([a, b, c], 'spaceX'), planNodeLayout([a, c], 'spaceY'),
    planNodeLayout([a, node('d', 0, 0, 0, 20)], 'right')]) {
    assert.deepEqual(plan.positions, [])
    assert.ok(plan.reason)
  }
  assert.deepEqual(planNodeLayout([a, b, c], 'spaceY').positions, [{ id: 'b', position: { x: -10, y: 150 } }])
})
