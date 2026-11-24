import type { XYPosition, Rect } from '@vue-flow/core'

// Allow room for a content node even if its preview loads at the maximum size.
const cardWidth = 320
const cardHeight = 384
const gap = 24

function axisPositions(start: number, min: number, max: number, cardSize: number) {
  const step = cardSize + gap
  const result = [start]
  for (let p = start + step; p + cardSize <= max; p += step) result.push(p)
  for (let p = start - step; p >= min; p -= step) result.push(p)
  return result
}

export function placeCanvasAssets(count: number, view: Rect, existing: XYPosition[], anchor?: XYPosition): XYPosition[] {
  if (!count) return []
  const columns = Math.min(count, Math.max(1, Math.floor((view.width + gap) / (cardWidth + gap))))
  const rows = Math.ceil(count / columns)
  const start = anchor ?? {
    x: Math.round(view.x + Math.max(0, (view.width - columns * (cardWidth + gap) + gap) / 2)),
    y: Math.round(view.y + Math.max(0, (view.height - rows * (cardHeight + gap) + gap) / 2)),
  }
  const xs = axisPositions(start.x, view.x, view.x + view.width, cardWidth)
  const ys = axisPositions(start.y, view.y, view.y + view.height, cardHeight)
  const visible = ys.flatMap(y => xs.map(x => ({ x, y })))
  // Dock imports prefer an unused visible cell. A context-menu import always
  // keeps the exact clicked point for its first item.
  const occupied = (p: XYPosition) => existing.some(node =>
    Math.abs(node.x - p.x) < cardWidth && Math.abs(node.y - p.y) < cardHeight)
  const first = anchor ? [visible.shift()!] : []
  const free: XYPosition[] = [], used: XYPosition[] = []
  for (const p of visible) (occupied(p) ? used : free).push(p)
  const result = [...first, ...free, ...used]
  for (let y = Math.max(...ys) + cardHeight + gap; result.length < count; y += cardHeight + gap) {
    for (const x of xs) result.push({ x, y })
  }
  return result.slice(0, count)
}
