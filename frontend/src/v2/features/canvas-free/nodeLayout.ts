import type { Dimensions, XYPosition } from '@vue-flow/core'

export const layoutActions = {
  left: { axis: 'x', mode: 'start', label: '左对齐' },
  top: { axis: 'y', mode: 'start', label: '顶对齐' },
  centerX: { axis: 'x', mode: 'center', label: '水平居中' },
  centerY: { axis: 'y', mode: 'center', label: '垂直居中' },
  right: { axis: 'x', mode: 'end', label: '右对齐' },
  bottom: { axis: 'y', mode: 'end', label: '底对齐' },
  spaceX: { axis: 'x', mode: 'space', label: '水平等距' },
  spaceY: { axis: 'y', mode: 'space', label: '垂直等距' },
} as const

export type LayoutAction = keyof typeof layoutActions
type LayoutNode = { id: string; position: XYPosition; dimensions: Dimensions }
type LayoutPlan = { positions: { id: string; position: XYPosition }[]; reason?: string }

export function planNodeLayout(nodes: readonly LayoutNode[], action: LayoutAction): LayoutPlan {
  const { axis, mode } = layoutActions[action]
  if (nodes.length < 2) return { positions: [], reason: '至少选择两个节点' }
  if (mode === 'space' && nodes.length < 3) return { positions: [], reason: '等距分布需要至少三个节点' }

  const dimension = axis === 'x' ? 'width' : 'height'
  if (nodes.some(n => !Number.isFinite(n.position[axis]) || !(n.dimensions[dimension] > 0 && Number.isFinite(n.dimensions[dimension])))) {
    return { positions: [], reason: '正在测量节点尺寸' }
  }
  const positions: LayoutPlan['positions'] = []
  function move(n: LayoutNode, value: number) {
    if (Math.abs(n.position[axis] - value) > 1e-6) positions.push({ id: n.id, position: { ...n.position, [axis]: value } })
  }

  if (mode === 'space') {
    const sorted = [...nodes].sort((a, b) => a.position[axis] - b.position[axis] || a.id.localeCompare(b.id))
    const first = sorted[0]
    const last = sorted[sorted.length - 1]
    const interior = sorted.slice(1, -1)
    const firstEnd = first.position[axis] + first.dimensions[dimension]
    const freeSpace = last.position[axis] - firstEnd - interior.reduce((sum, n) => sum + n.dimensions[dimension], 0)
    if (freeSpace < 0) return { positions, reason: axis === 'x' ? '首尾之间的宽度不足' : '首尾之间的高度不足' }
    const gap = freeSpace / (sorted.length - 1)
    let cursor = firstEnd + gap
    for (const n of interior) {
      move(n, cursor)
      cursor += n.dimensions[dimension] + gap
    }
  } else {
    const start = Math.min(...nodes.map(n => n.position[axis]))
    const end = Math.max(...nodes.map(n => n.position[axis] + n.dimensions[dimension]))
    for (const n of nodes) {
      let value = start
      if (mode === 'end') value = end - n.dimensions[dimension]
      if (mode === 'center') value = (start + end - n.dimensions[dimension]) / 2
      move(n, value)
    }
  }
  return { positions }
}
