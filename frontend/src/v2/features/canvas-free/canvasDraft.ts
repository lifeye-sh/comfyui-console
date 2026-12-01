import type { FreeCanvasBoard as Board, FreeCanvasNode as Node, FreeCanvasEdge as Edge } from '@/api/modules'

export type CanvasDraft = { base: Board; nodes: Node[]; removedNodes: number[]; restoredNodes?: number[]; edges: Edge[]; removedEdges: number[]; restoredEdges?: number[]; removedClients?: Array<{ id: number; client: string }>; removedLinks?: Edge[]; viewport?: Board['viewport'] }
export type Conflict = { key: string; label: string; local: unknown; remote: unknown }
export type Choices = Record<string, 'local' | 'remote'>

const object = (v: unknown): v is Record<string, any> => !!v && typeof v === 'object' && !Array.isArray(v)
export function same(a: any, b: any): boolean {
  if (a === b) return true
  if (Array.isArray(a) && Array.isArray(b)) return a.length === b.length && a.every((v, i) => same(v, b[i]))
  if (!object(a) || !object(b)) return false
  return Object.keys(a).length === Object.keys(b).length && Object.keys(a).every(k => Object.hasOwn(b, k) && same(a[k], b[k]))
}
export function deltaBetween(base: Board, local: Board): CanvasDraft {
  function changed<T extends { id: number }>(old: T[], next: T[]) {
    const before = new Map(old.map(v => [v.id, v]))
    const after = new Set(next.map(v => v.id))
    return { put: next.filter(v => !same(before.get(v.id), v)), remove: old.filter(v => !after.has(v.id)).map(v => v.id) }
  }
  const nodes = changed(base.nodes, local.nodes)
  const edges = changed(base.edges, local.edges)
  return { base, nodes: nodes.put, removedNodes: nodes.remove, edges: edges.put, removedEdges: edges.remove,
    ...(!same(base.viewport, local.viewport) ? { viewport: local.viewport } : {}) }
}

/** Work on plain persisted entities. A recovered create may already have been acknowledged on the server. */
export function mergeDraft(d: CanvasDraft, remote: Board, choices: Choices = {}) {
  const conflicts: Conflict[] = []
  const names: Record<string, string> = { text: '便签', prompt: '提示词', params: '工作流参数', width: '宽度', height: '高度', pos_x: '横坐标', pos_y: '纵坐标', label_ids: '标签' }
  function merge(base: any, local: any, other: any, path: (string | number)[], label: string): any {
    if (same(local, base)) return other
    if (same(other, base) || same(local, other)) return local
    if (object(local) && object(other) && (object(base) || base === undefined)) {
      const result: Record<string, any> = Object.create(null)
      const keys = new Set([...Object.keys(base ?? {}), ...Object.keys(local), ...Object.keys(other)])
      for (const k of keys) {
        if (path.length === 2 && path[0] === 'node' && (k === 'width' || k === 'height')
          && Object.hasOwn(local.payload ?? {}, k) && Object.hasOwn(other.payload ?? {}, k)) continue
        const value = merge(base?.[k], local[k], other[k], [...path, k], k === 'payload' ? label : label + ' · ' + (names[k] ?? k))
        if (value !== undefined) result[k] = value
      }
      if (path.length === 2 && path[0] === 'node') {
        for (const key of ['width', 'height']) if (Object.hasOwn(result.payload ?? {}, key)) result[key] = result.payload[key]
      }
      return result
    }
    const key = JSON.stringify(path)
    conflicts.push({ key, label, local, remote: other })
    return choices[key] === 'remote' ? other : local
  }
  const existingByClient = new Map(remote.nodes.filter(n => n.payload.canvas_client_id).map(n => [n.payload.canvas_client_id, n.id]))
  const idMap = new Map<number, number>()
  for (const n of d.removedClients ?? []) {
    const known = existingByClient.get(n.client)
    if (known) idMap.set(n.id, known)
  }
  const nodes = new Map(remote.nodes.map(n => [n.id, n]))
  const oldNodes = new Map(d.base.nodes.map(n => [n.id, n]))
  let nextId = Math.min(0, ...d.nodes.map(n => n.id), ...d.edges.map(e => e.id)) - 1
  const localNodes = new Map(d.nodes.map(n => [n.id, n]))
  for (const id of new Set([...localNodes.keys(), ...d.removedNodes])) {
    const desired = localNodes.get(id)
    let remoteId = id < 0 ? existingByClient.get(desired?.payload.canvas_client_id) ?? idMap.get(id) ?? id : id
    const other = nodes.get(remoteId)
    const local = desired && { ...desired, id: remoteId }
    const old = oldNodes.get(id)
    const undoCreate = !desired && id < 0 && idMap.has(id)
    // A deletion already acknowledged by the server can still be undone locally.
    const restoring = d.restoredNodes?.includes(id) && local && !other
    const merged: Node | undefined = restoring ? local : undoCreate ? undefined : merge(old, local, other, ['node', id], '节点 ' + id)
    if (merged) {
      if (remoteId > 0 && !other && !restoring) {
        // Keeping an edit to a deleted node recreates it under a fresh database ID.
        remoteId = nextId--
        const { canvas_client_id: _drop, ...cleanPayload } = merged.payload || {}
        nodes.set(remoteId, { ...merged, id: remoteId, payload: cleanPayload })
      } else {
        nodes.set(remoteId, { ...merged, id: remoteId })
      }
    } else nodes.delete(remoteId)
    idMap.set(id, remoteId)
  }
  // A newly connected endpoint may have been deleted on another page. Offer to
  // restore the endpoint and its connection, or keep the remote deletion.
  for (const edge of d.edges) {
    for (const id of [edge.from_node_id, edge.to_node_id]) {
      if (nodes.has(idMap.get(id) ?? id) || idMap.has(id) || localNodes.has(id) || d.removedNodes.includes(id)) continue
      const old = oldNodes.get(id)
      if (!old) continue
      const key = JSON.stringify(['endpoint', id])
      if (conflicts.some(c => c.key === key)) continue
      conflicts.push({ key, label: '连线端点 · 节点 ' + id, local: old, remote: undefined })
      if (choices[key] !== 'remote') {
        const recoveredId = nextId--
        idMap.set(id, recoveredId)
        nodes.set(recoveredId, { ...old, id: recoveredId })
      }
    }
  }

  const edges = new Map(remote.edges.map(e => [e.id, e]))
  const oldEdges = new Map(d.base.edges.map(e => [e.id, e]))
  const localEdges = new Map(d.edges.map(e => [e.id, e]))
  for (const id of new Set([...localEdges.keys(), ...d.removedEdges])) {
    const e = localEdges.get(id)
    const desired = e && { ...e, from_node_id: idMap.get(e.from_node_id) ?? e.from_node_id, to_node_id: idMap.get(e.to_node_id) ?? e.to_node_id }
    let realId = id
    const removedLink = d.removedLinks?.find(link => link.id === id)
    const identity = desired ?? (removedLink && { ...removedLink, from_node_id: idMap.get(removedLink.from_node_id) ?? removedLink.from_node_id,
      to_node_id: idMap.get(removedLink.to_node_id) ?? removedLink.to_node_id })
    if (id < 0 && identity) {
      const existing = remote.edges.find(v => v.from_node_id === identity.from_node_id && v.to_node_id === identity.to_node_id
        && v.from_port === identity.from_port && v.to_port === identity.to_port)
      if (existing) realId = existing.id
    }
    const restoring = d.restoredEdges?.includes(id) && desired && !edges.has(realId)
    const edge = restoring ? desired : id < 0 && removedLink && !desired ? undefined : merge(oldEdges.get(id), desired && { ...desired, id: realId }, edges.get(realId), ['edge', id], '连线 ' + id)
    if (edge) {
      if (realId > 0 && !edges.has(realId) && !restoring) realId = nextId--
      edges.set(realId, { ...edge, id: realId })
    } else edges.delete(realId)
  }
  // An explicit choice to recover a deleted node also restores its previous
  // connections to nodes still present on the canvas.
  for (const e of d.base.edges) {
    if (localEdges.has(e.id) || d.removedEdges.includes(e.id)) continue
    const from = idMap.get(e.from_node_id) ?? e.from_node_id
    const to = idMap.get(e.to_node_id) ?? e.to_node_id
    if ((from === e.from_node_id && to === e.to_node_id) || !nodes.has(from) || !nodes.has(to)) continue
    const id = nextId--
    edges.set(id, { ...e, id, from_node_id: from, to_node_id: to })
  }
  const board: Board = { ...remote, viewport: d.viewport ?? remote.viewport, nodes: [...nodes.values()],
    edges: [...edges.values()].filter(e => nodes.has(e.from_node_id) && nodes.has(e.to_node_id)) }
  return { board, conflicts }
}
