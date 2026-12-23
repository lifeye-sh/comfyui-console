import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import ts from 'typescript'

const source = readFileSync(new URL('../src/v2/components/assetPickerPagination.ts', import.meta.url), 'utf8')
const js = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
}).outputText
const {
  ASSET_PICKER_PAGE_SIZES,
  buildPageNumbers,
  clampPage,
  computePageRange,
  computeTotalPages,
} = await import('data:text/javascript;base64,' + Buffer.from(js).toString('base64'))

test('computeTotalPages and clampPage handle empty, partial, and >200 totals', () => {
  assert.deepEqual([...ASSET_PICKER_PAGE_SIZES], [48, 96, 200])
  assert.equal(computeTotalPages(0, 48), 1)
  assert.equal(computeTotalPages(48, 48), 1)
  assert.equal(computeTotalPages(49, 48), 2)
  assert.equal(computeTotalPages(520, 48), 11)
  assert.equal(computeTotalPages(520, 200), 3)

  assert.equal(clampPage(0, 520, 48), 1)
  assert.equal(clampPage(-5, 520, 48), 1)
  assert.equal(clampPage(99, 520, 48), 11)
  assert.equal(clampPage(3.8, 520, 48), 3)
  assert.equal(clampPage(5, 0, 48), 1)
})

test('computePageRange reports 1-based inclusive bounds', () => {
  assert.deepEqual(computePageRange(1, 48, 0, 0), { start: 0, end: 0 })
  assert.deepEqual(computePageRange(1, 48, 48, 250), { start: 1, end: 48 })
  assert.deepEqual(computePageRange(2, 48, 48, 250), { start: 49, end: 96 })
  assert.deepEqual(computePageRange(6, 48, 10, 250), { start: 241, end: 250 })
})

test('buildPageNumbers generates compact page strips with ellipses', () => {
  assert.deepEqual(buildPageNumbers(1, 1), [1])
  assert.deepEqual(buildPageNumbers(3, 7), [1, 2, 3, 4, 5, 6, 7])
  assert.deepEqual(buildPageNumbers(1, 12), [1, 2, 3, 4, 'ellipsis', 12])
  assert.deepEqual(buildPageNumbers(3, 12), [1, 2, 3, 4, 'ellipsis', 12])
  assert.deepEqual(buildPageNumbers(6, 12), [1, 'ellipsis', 5, 6, 7, 'ellipsis', 12])
  assert.deepEqual(buildPageNumbers(10, 12), [1, 'ellipsis', 9, 10, 11, 12])
  assert.deepEqual(buildPageNumbers(12, 12), [1, 'ellipsis', 9, 10, 11, 12])
})
