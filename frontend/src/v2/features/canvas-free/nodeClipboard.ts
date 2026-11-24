import type { Connection, Rect, XYPosition } from '@vue-flow/core'
import type { FreeCanvasNode } from '@/api/modules'
import type { CanvasNodeData } from './context'

type SourceNode = {
  id: string
  position: XYPosition
  dimensions: { width: number; height: number }
  data?: CanvasNodeData
}
type SourceEdge = Pick<Connection, 'source' | 'target'> & {
  sourceHandle?: string | null
  targetHandle?: string | null
}
export type CanvasFragment = {
  nodes: FreeCanvasNode[]
  edges: Connection[]
  bounds: Rect
}

function copyPayload(canvas: CanvasNodeData['canvas']) {
  // The graph is reactive; cloning its JSON data also detaches nested workflow parameters.
  const payload = JSON.parse(JSON.stringify(canvas.payload)) as FreeCanvasNode['payload']
  delete payload.canvas_client_id
  delete payload.run
  delete payload.run_task_id
  delete payload.tail_of
  delete payload.label_ids
  if (payload.source === 'run_output') payload.source = 'library'
  if (canvas.kind === 'generator') {
    delete payload.source_refs
    if (payload.params && typeof payload.params === 'object') {
      delete payload.params.__canvas_ref
      delete payload.params.source_refs
    }
  }
  return payload
}

export function captureFragment(selected: readonly SourceNode[], edges: readonly SourceEdge[]): CanvasFragment | undefined {
  const nodes: FreeCanvasNode[] = []
  const ids = new Set<string>()
  let x = Infinity, y = Infinity, right = -Infinity, bottom = -Infinity
  for (const node of selected) {
    const canvas = node.data?.canvas
    if (!canvas) continue
    const { position, dimensions } = node
    x = Math.min(x, position.x)
    y = Math.min(y, position.y)
    right = Math.max(right, position.x + dimensions.width)
    bottom = Math.max(bottom, position.y + dimensions.height)
    ids.add(node.id)
    const payload = copyPayload(canvas)
    nodes.push({ id: Number(node.id), kind: canvas.kind, pos_x: position.x, pos_y: position.y,
      width: payload.width ?? null, height: payload.height ?? null, payload, label_ids: [...canvas.label_ids] })
  }
  if (!nodes.length) return
  return { nodes, bounds: { x, y, width: right - x, height: bottom - y },
    edges: edges.filter(edge => ids.has(edge.source) && ids.has(edge.target)).map(edge => ({
      source: edge.source, target: edge.target, sourceHandle: edge.sourceHandle || 'out', targetHandle: edge.targetHandle || 'in',
    })) }
}

export function instantiateFragment(fragment: CanvasFragment, at: XYPosition, allowedLabels: Set<number>,
  nextIdentity: () => { id: number; clientId: string }) {
  const ids = new Map<string, string>()
  const nodes = fragment.nodes.map(node => {
    const { id, clientId } = nextIdentity()
    ids.set(String(node.id), String(id))
    const payload = JSON.parse(JSON.stringify(node.payload))
    payload.canvas_client_id = clientId
    return { ...node, id, payload, pos_x: at.x + (node.pos_x - fragment.bounds.x), pos_y: at.y + (node.pos_y - fragment.bounds.y),
      label_ids: node.label_ids.filter(label => allowedLabels.has(label)) }
  })
  const edges = fragment.edges.map(edge => ({ ...edge, source: ids.get(edge.source)!, target: ids.get(edge.target)! }))
  return { nodes, edges }
}
