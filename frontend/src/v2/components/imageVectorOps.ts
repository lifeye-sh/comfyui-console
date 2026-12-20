export type DrawTool =
  | 'select'
  | 'pan'
  | 'pen'
  | 'eraser'
  | 'line'
  | 'arrow'
  | 'rect'
  | 'ellipse'
  | 'text'

export interface Point {
  x: number
  y: number
}

export interface DrawOp {
  id: string
  tool: Exclude<DrawTool, 'select' | 'pan'>
  color: string
  size: number
  opacity: number
  fill: boolean
  points?: Point[]
  start?: Point
  end?: Point
  text?: string
}

export interface BBox {
  x: number
  y: number
  w: number
  h: number
}

export type HandleKind = 'move' | 'nw' | 'n' | 'ne' | 'e' | 'se' | 's' | 'sw' | 'w' | 'start' | 'end'

export type TextWidthMeasurer = (text: string, fontPx: number) => number

export function genOpId(): string {
  return `op_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 7)}`
}

export function cloneOps(ops: DrawOp[]): DrawOp[] {
  return JSON.parse(JSON.stringify(ops))
}

export function textFontPx(size: number): number {
  return Math.max(16, Math.round((Number(size) || 8) * 3.2))
}

export function estimateTextBox(op: DrawOp, measureWidth?: TextWidthMeasurer): BBox & { fontPx: number } {
  const fontPx = textFontPx(op.size)
  const text = op.text || ''
  const x = op.start?.x ?? 0
  const y = op.start?.y ?? 0
  let w = 0
  if (measureWidth) {
    w = measureWidth(text, fontPx)
  } else {
    for (const ch of text) {
      w += ch.charCodeAt(0) > 127 ? fontPx : fontPx * 0.6
    }
  }
  return {
    x,
    y,
    w: Math.max(fontPx * 0.8, w + Math.max(6, Math.round(fontPx * 0.16))),
    h: Math.max(fontPx * 1.15, Math.round(fontPx * 1.24)),
    fontPx,
  }
}

export function getOpBBox(op: DrawOp, measureWidth?: TextWidthMeasurer): BBox | null {
  if (op.tool === 'eraser') return null

  if (op.tool === 'text') {
    if (!op.start || !op.text) return null
    const tb = estimateTextBox(op, measureWidth)
    return { x: tb.x, y: tb.y, w: tb.w, h: tb.h }
  }

  if (op.tool === 'pen') {
    const pts = op.points || []
    if (!pts.length) return null
    const pad = Math.max(2, op.size / 2)
    let minX = Infinity
    let minY = Infinity
    let maxX = -Infinity
    let maxY = -Infinity
    for (const p of pts) {
      if (p.x < minX) minX = p.x
      if (p.y < minY) minY = p.y
      if (p.x > maxX) maxX = p.x
      if (p.y > maxY) maxY = p.y
    }
    return {
      x: minX - pad,
      y: minY - pad,
      w: Math.max(4, maxX - minX + pad * 2),
      h: Math.max(4, maxY - minY + pad * 2),
    }
  }

  if (!op.start || !op.end) return null
  const x = Math.min(op.start.x, op.end.x)
  const y = Math.min(op.start.y, op.end.y)
  const w = Math.abs(op.end.x - op.start.x)
  const h = Math.abs(op.end.y - op.start.y)
  return { x, y, w, h }
}

export function pointToSegmentDist(p: Point, a: Point, b: Point): number {
  const dx = b.x - a.x
  const dy = b.y - a.y
  const lenSq = dx * dx + dy * dy
  if (lenSq < 1e-6) return Math.hypot(p.x - a.x, p.y - a.y)
  const t = Math.max(0, Math.min(1, ((p.x - a.x) * dx + (p.y - a.y) * dy) / lenSq))
  return Math.hypot(p.x - (a.x + t * dx), p.y - (a.y + t * dy))
}

export function isPointHittingOp(
  op: DrawOp,
  pt: Point,
  tolerancePx: number,
  measureWidth?: TextWidthMeasurer,
): boolean {
  if (op.tool === 'eraser') return false
  const hitPad = Math.max(tolerancePx, (op.size || 4) / 2 + tolerancePx * 0.5)

  if (op.tool === 'text') {
    const box = getOpBBox(op, measureWidth)
    if (!box) return false
    const pad = Math.max(4, tolerancePx * 0.6)
    return pt.x >= box.x - pad && pt.x <= box.x + box.w + pad && pt.y >= box.y - pad && pt.y <= box.y + box.h + pad
  }

  if (op.tool === 'pen') {
    const pts = op.points || []
    if (pts.length === 1) {
      return Math.hypot(pt.x - pts[0].x, pt.y - pts[0].y) <= hitPad
    }
    for (let i = 0; i < pts.length - 1; i++) {
      if (pointToSegmentDist(pt, pts[i], pts[i + 1]) <= hitPad) return true
    }
    return false
  }

  if (!op.start || !op.end) return false
  if (op.tool === 'line' || op.tool === 'arrow') {
    return pointToSegmentDist(pt, op.start, op.end) <= hitPad
  }

  const box = getOpBBox(op)
  if (!box) return false

  if (op.tool === 'rect') {
    const inOuter =
      pt.x >= box.x - hitPad &&
      pt.x <= box.x + box.w + hitPad &&
      pt.y >= box.y - hitPad &&
      pt.y <= box.y + box.h + hitPad
    if (!inOuter) return false
    if (op.fill) return true
    const onBorder =
      Math.abs(pt.x - box.x) <= hitPad ||
      Math.abs(pt.x - (box.x + box.w)) <= hitPad ||
      Math.abs(pt.y - box.y) <= hitPad ||
      Math.abs(pt.y - (box.y + box.h)) <= hitPad
    // Also allow clicking well inside hollow rects/circles as convenience
    return onBorder || (pt.x >= box.x && pt.x <= box.x + box.w && pt.y >= box.y && pt.y <= box.y + box.h)
  }

  if (op.tool === 'ellipse') {
    const rx = Math.max(1, box.w / 2)
    const ry = Math.max(1, box.h / 2)
    const cx = box.x + rx
    const cy = box.y + ry
    const norm = ((pt.x - cx) / (rx + hitPad)) ** 2 + ((pt.y - cy) / (ry + hitPad)) ** 2
    return norm <= 1.0
  }

  return false
}

export function hitTestOps(
  ops: DrawOp[],
  pt: Point,
  tolerancePx: number,
  measureWidth?: TextWidthMeasurer,
): DrawOp | null {
  for (let i = ops.length - 1; i >= 0; i--) {
    const op = ops[i]
    if (isPointHittingOp(op, pt, tolerancePx, measureWidth)) return op
  }
  return null
}

export function moveOp(op: DrawOp, dx: number, dy: number): DrawOp {
  const next: DrawOp = cloneOps([op])[0]
  if (next.points) {
    next.points = next.points.map((p) => ({ x: p.x + dx, y: p.y + dy }))
  }
  if (next.start) {
    next.start = { x: next.start.x + dx, y: next.start.y + dy }
  }
  if (next.end) {
    next.end = { x: next.end.x + dx, y: next.end.y + dy }
  }
  return next
}

function clampVal(v: number, lo: number, hi: number): number {
  return Math.max(lo, Math.min(hi, v))
}

export function computeResizedBox(
  origBox: BBox,
  handle: Exclude<HandleKind, 'move' | 'start' | 'end'>,
  pt: Point,
  minSize = 10,
): BBox {
  let left = origBox.x
  let top = origBox.y
  let right = origBox.x + origBox.w
  let bottom = origBox.y + origBox.h

  if (handle.includes('w')) left = Math.min(pt.x, right - minSize)
  if (handle.includes('e')) right = Math.max(pt.x, left + minSize)
  if (handle.includes('n')) top = Math.min(pt.y, bottom - minSize)
  if (handle.includes('s')) bottom = Math.max(pt.y, top + minSize)

  return {
    x: left,
    y: top,
    w: Math.max(minSize, right - left),
    h: Math.max(minSize, bottom - top),
  }
}

export function resizeOpFromHandle(
  origOp: DrawOp,
  origBox: BBox,
  handle: HandleKind,
  nextPt: Point,
  bounds?: { w: number; h: number },
): DrawOp {
  const next: DrawOp = cloneOps([origOp])[0]
  const px = bounds ? clampVal(nextPt.x, 0, bounds.w) : nextPt.x
  const py = bounds ? clampVal(nextPt.y, 0, bounds.h) : nextPt.y

  if (handle === 'start' && (next.tool === 'line' || next.tool === 'arrow') && next.start) {
    next.start = { x: px, y: py }
    return next
  }
  if (handle === 'end' && (next.tool === 'line' || next.tool === 'arrow') && next.end) {
    next.end = { x: px, y: py }
    return next
  }
  if (handle === 'move' || handle === 'start' || handle === 'end') {
    return next
  }

  const targetBox = computeResizedBox(origBox, handle, { x: px, y: py }, 12)

  if (next.tool === 'text') {
    const scaleRatio =
      handle === 'n' || handle === 's'
        ? targetBox.h / Math.max(1, origBox.h)
        : handle === 'e' || handle === 'w'
          ? targetBox.w / Math.max(1, origBox.w)
          : Math.max(targetBox.w / Math.max(1, origBox.w), targetBox.h / Math.max(1, origBox.h))
    const nextSize = Math.max(4, Math.min(180, Math.round(origOp.size * scaleRatio * 10) / 10))
    next.size = nextSize
    next.start = { x: targetBox.x, y: targetBox.y }
    return next
  }

  if (next.tool === 'rect' || next.tool === 'ellipse') {
    next.start = { x: targetBox.x, y: targetBox.y }
    next.end = { x: targetBox.x + targetBox.w, y: targetBox.y + targetBox.h }
    return next
  }

  const mapPt = (p: Point): Point => ({
    x:
      origBox.w > 1e-3
        ? targetBox.x + ((p.x - origBox.x) / origBox.w) * targetBox.w
        : targetBox.x + targetBox.w / 2,
    y:
      origBox.h > 1e-3
        ? targetBox.y + ((p.y - origBox.y) / origBox.h) * targetBox.h
        : targetBox.y + targetBox.h / 2,
  })

  if (next.tool === 'line' || next.tool === 'arrow') {
    if (next.start) next.start = mapPt(origOp.start!)
    if (next.end) next.end = mapPt(origOp.end!)
    return next
  }

  if (next.tool === 'pen' && next.points && origOp.points) {
    const pad = Math.max(2, origOp.size / 2)
    const innerOrigW = Math.max(1, origBox.w - pad * 2)
    const innerOrigH = Math.max(1, origBox.h - pad * 2)
    const innerTargetW = Math.max(4, targetBox.w - pad * 2)
    const innerTargetH = Math.max(4, targetBox.h - pad * 2)
    next.points = origOp.points.map((p) => ({
      x: targetBox.x + pad + ((p.x - (origBox.x + pad)) / innerOrigW) * innerTargetW,
      y: targetBox.y + pad + ((p.y - (origBox.y + pad)) / innerOrigH) * innerTargetH,
    }))
  }

  return next
}
