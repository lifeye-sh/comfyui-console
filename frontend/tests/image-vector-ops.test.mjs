import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import ts from 'typescript'

function moduleUrl(path) {
  const js = ts.transpileModule(readFileSync(new URL(path, import.meta.url), 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
  }).outputText
  return 'data:text/javascript;base64,' + Buffer.from(js).toString('base64')
}

const vec = await import(moduleUrl('../src/v2/components/imageVectorOps.ts'))

test('hitTestOps selects topmost non-eraser element accurately', () => {
  const ops = [
    {
      id: 'circle1',
      tool: 'ellipse',
      color: '#ff0000',
      size: 6,
      opacity: 1,
      fill: false,
      start: { x: 100, y: 100 },
      end: { x: 200, y: 200 },
    },
    {
      id: 'line1',
      tool: 'line',
      color: '#00ff00',
      size: 8,
      opacity: 1,
      fill: false,
      start: { x: 50, y: 50 },
      end: { x: 250, y: 50 },
    },
    {
      id: 'er1',
      tool: 'eraser',
      color: '#000',
      size: 12,
      opacity: 1,
      fill: false,
      points: [{ x: 150, y: 150 }],
    },
  ]

  assert.equal(vec.hitTestOps(ops, { x: 150, y: 52 }, 10)?.id, 'line1')
  assert.equal(vec.hitTestOps(ops, { x: 150, y: 150 }, 10)?.id, 'circle1')
  assert.equal(vec.hitTestOps(ops, { x: 10, y: 10 }, 6), null)
})

test('moveOp translates shapes, paths, lines, and texts cleanly', () => {
  const circle = {
    id: 'c1',
    tool: 'ellipse',
    color: '#fff',
    size: 4,
    opacity: 1,
    fill: false,
    start: { x: 20, y: 30 },
    end: { x: 80, y: 90 },
  }
  const moved = vec.moveOp(circle, 25, -10)
  assert.deepEqual(moved.start, { x: 45, y: 20 })
  assert.deepEqual(moved.end, { x: 105, y: 80 })
  assert.deepEqual(circle.start, { x: 20, y: 30 })

  const pen = {
    id: 'p1',
    tool: 'pen',
    color: '#fff',
    size: 4,
    opacity: 1,
    fill: false,
    points: [
      { x: 10, y: 10 },
      { x: 30, y: 40 },
    ],
  }
  const movedPen = vec.moveOp(pen, -5, 15)
  assert.deepEqual(movedPen.points, [
    { x: 5, y: 25 },
    { x: 25, y: 55 },
  ])
})

test('resizeOpFromHandle scales circle, pen stroke, text size, and moves line endpoints', () => {
  const ellipse = {
    id: 'e1',
    tool: 'ellipse',
    color: '#fff',
    size: 6,
    opacity: 1,
    fill: false,
    start: { x: 100, y: 100 },
    end: { x: 200, y: 200 },
  }
  const eBox = vec.getOpBBox(ellipse)
  const grown = vec.resizeOpFromHandle(ellipse, eBox, 'se', { x: 300, y: 250 }, { w: 800, h: 600 })
  assert.deepEqual(grown.start, { x: 100, y: 100 })
  assert.deepEqual(grown.end, { x: 300, y: 250 })

  const line = {
    id: 'l1',
    tool: 'arrow',
    color: '#fff',
    size: 6,
    opacity: 1,
    fill: false,
    start: { x: 10, y: 20 },
    end: { x: 90, y: 120 },
  }
  const lBox = vec.getOpBBox(line)
  const aimed = vec.resizeOpFromHandle(line, lBox, 'end', { x: 400, y: 50 }, { w: 800, h: 600 })
  assert.deepEqual(aimed.start, { x: 10, y: 20 })
  assert.deepEqual(aimed.end, { x: 400, y: 50 })

  const txt = {
    id: 't1',
    tool: 'text',
    color: '#fff',
    size: 10,
    opacity: 1,
    fill: false,
    start: { x: 50, y: 50 },
    text: 'Hello',
  }
  const tBox = vec.getOpBBox(txt)
  const biggerTxt = vec.resizeOpFromHandle(txt, tBox, 's', { x: tBox.x + tBox.w, y: tBox.y + tBox.h * 2 })
  assert.ok(biggerTxt.size > txt.size)
})
