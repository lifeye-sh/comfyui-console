import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import ts from 'typescript'

const source = readFileSync(new URL('../src/v2/features/canvas-free/assetPlacement.ts', import.meta.url), 'utf8')
const { outputText } = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } })
const { placeCanvasAssets } = await import('data:text/javascript;base64,' + Buffer.from(outputText).toString('base64'))

test('context insertion near the bottom-right keeps the first anchor and uses adjacent visible cells', () => {
  const view = { x: 1200, y: -600, width: 1200, height: 900 }
  const at = { x: 2070, y: -100 }
  const positions = placeCanvasAssets(5, view, [], at)
  assert.deepEqual(positions[0], at)
  for (const [i, pos] of positions.entries()) {
    assert.ok(pos.x >= view.x && pos.y >= view.y)
    assert.ok(pos.x + 320 <= view.x + view.width && pos.y + 384 <= view.y + view.height)
    for (const previous of positions.slice(0, i))
      assert.ok(Math.abs(previous.x - pos.x) >= 320 || Math.abs(previous.y - pos.y) >= 384)
  }
})

test('dock placement follows a panned viewport and prefers a free visible cell on consecutive imports', () => {
  const view = { x: -4000, y: 1300, width: 1200, height: 900 }
  const [first] = placeCanvasAssets(1, view, [])
  assert.deepEqual(first, { x: -3560, y: 1558 })
  const [next] = placeCanvasAssets(1, view, [first])
  assert.notDeepEqual(next, first)
  assert.ok(next.x >= view.x && next.x + 320 <= view.x + view.width)
})

test('a batch larger than a zoomed viewport continues into distinct rows', () => {
  const view = { x: -700, y: 900, width: 430, height: 280 }
  const positions = placeCanvasAssets(15, view, [])
  assert.equal(positions.length, 15)
  assert.ok(positions[0].x >= view.x && positions[0].y === view.y)
  for (const [i, pos] of positions.slice(1).entries()) assert.ok(pos.y - positions[i].y >= 384)
})
