import { computed, shallowRef, watch } from 'vue'
import type { Connection } from '@vue-flow/core'
import type { CanvasNodeData } from './context'

type VisibleEdge = { id: string; source: string; target: string; sourceHandle?: string | null; targetHandle?: string | null }
type VisibleNode = { id: string; position: { x: number; y: number }; data?: { canvas: { payload: Record<string, unknown> } } }
type Link = { source: string; target: string; sourceHandle: string; targetHandle: string }
export type Geometry = { x?: number; y?: number; width?: number | null; height?: number | null }
export type GeometryChange = { id: string; before: Geometry; after: Geometry }
type GeometryUpdate = { id: string; value: Geometry }
export type FragmentNode = { id: string; position: { x: number; y: number }; data: CanvasNodeData }
type Fragment = { label: string; operation: 'add' | 'remove'; fragment: FragmentNode[]; links: Link[] }
type PayloadChange = { id: string; before: Record<string, any>; after: Record<string, any> }
type Edit = { label: string; removed: Link[]; added: Link[]; payload?: PayloadChange } | { label: string; nodes: GeometryChange[] } | Fragment
type History = { undo: Edit[]; redo: Edit[] }
const fields = ['x', 'y', 'width', 'height'] as const

function currentGeometry(n: VisibleNode): Geometry {
  const payload = n.data?.canvas.payload
  return { ...n.position, width: Number(payload?.width) || null, height: Number(payload?.height) || null }
}

function nodeKey(n: VisibleNode) {
  const key = n.data?.canvas.payload.canvas_client_id
  return key ? 'client:' + key : 'node:' + n.id
}

function stableLink(e: Connection | VisibleEdge, nodes: Map<string, string>): Link | undefined {
  const source = nodes.get(e.source)
  const target = nodes.get(e.target)
  if (source && target) return { source, target, sourceHandle: e.sourceHandle || 'out', targetHandle: e.targetHandle || 'in' }
}

function key(link: Link) {
  return JSON.stringify([link.source, link.sourceHandle, link.target, link.targetHandle])
}

// Persist only document fields, never Vue Flow's DOM, selection or drag state.
function snapshot(n: VisibleNode): FragmentNode {
  return JSON.parse(JSON.stringify({ id: n.id, position: n.position, data: n.data }))
}

function validEdit(edit: Edit): boolean {
  if (!edit || typeof edit.label !== 'string') return false
  const validLink = (v: Link) => v && [v.source, v.target, v.sourceHandle, v.targetHandle].every(s => typeof s === 'string')
  if ('fragment' in edit) {
    return ['add', 'remove'].includes(edit.operation) && Array.isArray(edit.fragment) && edit.fragment.length > 0
      && edit.fragment.every(n => n && Number.isSafeInteger(Number(n.id)) && Number.isFinite(n.position?.x)
        && Number.isFinite(n.position?.y) && ['content', 'generator', 'note'].includes(n.data?.canvas?.kind)
        && n.data.canvas.payload && Array.isArray(n.data.canvas.label_ids))
      && Array.isArray(edit.links) && edit.links.every(validLink)
  }
  if ('nodes' in edit) {
    return Array.isArray(edit.nodes) && edit.nodes.length > 0 && edit.nodes.every(n => {
      if (!n || typeof n.id !== 'string' || !n.before || !n.after) return false
      const keys = Object.keys(n.before)
      return keys.length > 0 && keys.length === Object.keys(n.after).length && keys.every(k => {
        const field = fields.find(f => f === k)
        if (!field) return false
        return [n.before[field], n.after[field]].every(v =>
          field === 'x' || field === 'y' ? Number.isFinite(v) : v === null || (typeof v === 'number' && Number.isFinite(v) && v > 0))
      })
    })
  }
  if (edit.payload && (!edit.payload.id || !edit.payload.before || !edit.payload.after)) return false
  return Array.isArray(edit.removed) && edit.removed.every(validLink)
    && Array.isArray(edit.added) && edit.added.every(validLink)
}

/** Use stable node keys to replay edits after a save has replaced temporary IDs. */
export function useCanvasHistory(
  boardId: () => number | undefined, getNodes: () => readonly VisibleNode[], getEdges: () => readonly VisibleEdge[],
  apply: (removeIds: string[], add: Connection[], restoring?: boolean) => void,
  applyGeometry: (updates: GeometryUpdate[]) => void,
  applyNodes: (removeIds: string[], add: FragmentNode[], restoring: boolean) => void,
  restoreId: (node: FragmentNode) => string,
  applyPayload?: (id: string, patch: Record<string, any>) => void,
) {
  const history = shallowRef<History>({ undo: [], redo: [] })
  const storageKey = computed(() => boardId() ? 'free-canvas:edge-history:v1:' + boardId() : '')
  const nodes = computed(() => new Map(getNodes().map(n => [n.id, nodeKey(n)])))
  const byId = computed(() => new Map(getNodes().map(n => [n.id, n])))
  const localIds = computed(() => new Map(Array.from(nodes.value, ([id, stable]) => [stable, id])))
  const edges = computed(() => {
    const result = new Map<string, string>()
    for (const e of getEdges()) {
      const stable = stableLink(e, nodes.value)
      if (stable) result.set(key(stable), e.id)
    }
    return result
  })

  function store(next: History) {
    history.value = next
    try { if (storageKey.value) sessionStorage.setItem(storageKey.value, JSON.stringify(next)) } catch { /* in-memory history remains usable */ }
  }
  watch(storageKey, (name) => {
    history.value = { undo: [], redo: [] }
    if (!name) return
    try {
      const raw = sessionStorage.getItem(name)
      if (!raw) return
      const saved = JSON.parse(raw) as History
      if ([saved.undo, saved.redo].every(list => Array.isArray(list) && list.length <= 64 && list.every(validEdit))) history.value = saved
    } catch { /* ignore unavailable storage or an obsolete entry */ }
  }, { immediate: true, flush: 'sync' })

  function record(edit: Edit) {
    store({ undo: [...history.value.undo.slice(-63), edit], redo: [] })
  }

  function changeGeometry(changes: GeometryChange[], label: string) {
    if (!boardId()) return false
    const entries: GeometryChange[] = []
    const updates: GeometryUpdate[] = []
    for (const { id, before, after } of changes) {
      const stable = nodes.value.get(id)
      if (!stable) return false
      const changed = fields.filter(k => before[k] !== after[k])
      if (!changed.length) continue
      const subset = (g: Geometry): Geometry => Object.fromEntries(changed.map(k => [k, g[k]]))
      const value = subset(after)
      entries.push({ id: stable, before: subset(before), after: value })
      updates.push({ id, value })
    }
    if (!entries.length) return false
    applyGeometry(updates)
    record({ label, nodes: entries })
    return true
  }

  function replaceEdges(removeIds: string[], add: Connection[], label: string, payload?: PayloadChange) {
    if (!boardId()) return false
    if (payload && (!applyPayload || !nodes.value.has(payload.id))) return false
    const deleting = new Set(removeIds)
    const removedEdges = getEdges().filter(e => deleting.has(e.id))
    if (removedEdges.length !== deleting.size) return false
    const removed = removedEdges.map(e => stableLink(e, nodes.value))
    const added = add.map(e => stableLink(e, nodes.value))
    if (!removed.every(v => v !== undefined) || !added.every(v => v !== undefined)) return false
    const addedKeys = new Set(added.map(key))
    if (addedKeys.size !== add.length) return false
    for (const k of addedKeys) {
      const existing = edges.value.get(k)
      if (existing && !deleting.has(existing)) return false
    }
    const removedKeys = new Set(removed.map(key))
    const changedRemoved = removed.filter(e => !addedKeys.has(key(e)))
    const changedAdded = added.filter(e => !removedKeys.has(key(e)))
    if (!changedRemoved.length && !changedAdded.length && !payload) return false
    if (payload) applyPayload!(payload.id, payload.after)
    apply(removedEdges.filter((_, i) => !addedKeys.has(key(removed[i]))).map(e => e.id),
      add.filter((_, i) => !removedKeys.has(key(added[i]))))
    record({ label, removed: changedRemoved, added: changedAdded,
      ...(payload ? { payload: { ...JSON.parse(JSON.stringify(payload)), id: nodes.value.get(payload.id)! } } : {}) })
    return true
  }

  function removeFragment(ids: string[], extraEdges: string[], label: string) {
    const removing = new Set(ids)
    const deletingEdges = new Set(extraEdges)
    const selected = getNodes().filter(n => removing.has(n.id))
    if (!boardId() || !selected.length || selected.length !== removing.size) return false
    const attached = getEdges().filter(e => removing.has(e.source) || removing.has(e.target) || deletingEdges.has(e.id))
    const links = attached.map(e => stableLink(e, nodes.value))
    if (!links.every(v => v !== undefined)) return false
    const edit: Fragment = { label, operation: 'remove', fragment: selected.map(snapshot), links }
    apply(attached.map(e => e.id), [])
    applyNodes(ids, [], false)
    record(edit)
    return true
  }

  function addFragment(adding: FragmentNode[], connections: Connection[], label: string) {
    if (!boardId() || !adding.length) return false
    const keys = new Map(nodes.value)
    for (const n of adding) {
      if (keys.has(n.id) || localIds.value.has(nodeKey(n))) return false
      keys.set(n.id, nodeKey(n))
    }
    const links = connections.map(e => stableLink(e, keys))
    if (!links.every(v => v !== undefined) || new Set(links.map(key)).size !== links.length) return false
    const edit: Fragment = { label, operation: 'add', fragment: adding.map(snapshot), links }
    applyNodes([], adding, false)
    apply([], connections)
    record(edit)
    return true
  }

  function fragmentPlan(edit: Fragment, direction: 'undo' | 'redo') {
    const inserting = direction === 'undo' ? edit.operation === 'remove' : edit.operation === 'add'
    const ids = edit.fragment.map(n => localIds.value.get(nodeKey(n)))
    if (!inserting) {
      if (!ids.every(id => id !== undefined)) return null
      const removeIds = new Set(ids)
      const links = edit.links.map(l => edges.value.get(key(l)))
      if (!links.every(id => id !== undefined)) return null
      const known = new Set(links)
      if (getEdges().some(e => (removeIds.has(e.source) || removeIds.has(e.target)) && !known.has(e.id))) return null
      return () => {
        // Keep edits made to these nodes since the last insertion (text, labels, workflow state).
        const current = ids.map(id => snapshot(byId.value.get(id)!))
        apply(links, [])
        applyNodes(ids, [], false)
        return { ...edit, fragment: current }
      }
    }
    if (ids.some(id => id !== undefined)) return null
    const available = new Set([...localIds.value.keys(), ...edit.fragment.map(nodeKey)])
    if (edit.links.some(l => !available.has(l.source) || !available.has(l.target) || edges.value.has(key(l)))) return null
    return () => {
      const resolved = new Map(localIds.value)
      const adding = edit.fragment.map(n => {
        const copy = snapshot(n)
        copy.id = restoreId(n)
        resolved.set(nodeKey(n), copy.id)
        return copy
      })
      applyNodes([], adding, true)
      apply([], edit.links.map(l => ({ ...l, source: resolved.get(l.source)!, target: resolved.get(l.target)! })), true)
      return edit
    }
  }

  function plan(direction: 'undo' | 'redo') {
    const edit = history.value[direction].at(-1)
    if (!edit) return null
    if ('fragment' in edit) {
      const apply = fragmentPlan(edit, direction)
      return apply ? { edit, apply } : null
    }
    if ('nodes' in edit) {
      const updates: GeometryUpdate[] = []
      for (const change of edit.nodes) {
        const id = localIds.value.get(change.id)
        const node = id && byId.value.get(id)
        if (!node) return null
        const current = currentGeometry(node)
        const expected = direction === 'undo' ? change.after : change.before
        if (fields.some(k => k in expected && current[k] !== expected[k])) return null
        updates.push({ id: node.id, value: direction === 'undo' ? change.before : change.after })
      }
      return { edit, apply: () => applyGeometry(updates) }
    }
    const payloadId = edit.payload && localIds.value.get(edit.payload.id)
    if (edit.payload) {
      if (!payloadId || !applyPayload) return null
      const expected = direction === 'undo' ? edit.payload.after : edit.payload.before
      const current = byId.value.get(payloadId)?.data?.canvas.payload
      if (!current || Object.keys(expected).some(k => JSON.stringify(current[k]) !== JSON.stringify(expected[k]))) return null
    }
    const removeIds: string[] = []
    const add: Connection[] = []
    for (const e of direction === 'undo' ? edit.added : edit.removed) {
      const id = edges.value.get(key(e))
      if (!id) return null
      removeIds.push(id)
    }
    for (const e of direction === 'undo' ? edit.removed : edit.added) {
      const source = localIds.value.get(e.source)
      const target = localIds.value.get(e.target)
      if (!source || !target || edges.value.has(key(e))) return null
      add.push({ ...e, source, target })
    }
    return { edit, apply: () => {
      if (edit.payload) applyPayload!(payloadId!, direction === 'undo' ? edit.payload.before : edit.payload.after)
      apply(removeIds, add)
    } }
  }

  function recordPayload(id: string, before: Record<string, any>, after: Record<string, any>, label: string) {
    if (!boardId() || !applyPayload) return false
    const stable = nodes.value.get(id)
    if (!stable) return false
    applyPayload(id, after)
    record({ label, removed: [], added: [], payload: { id: stable, before, after } })
    return true
  }

  const undo = computed(() => plan('undo'))
  const redo = computed(() => plan('redo'))
  const undoList = computed(() => history.value.undo.map((e, i) => ({ index: i, label: e.label })))
  const redoList = computed(() => history.value.redo.map((e, i) => ({ index: i, label: e.label })))
  function replay(direction: 'undo' | 'redo') {
    const action = direction === 'undo' ? undo.value : redo.value
    if (!action) return false
    const replayed = action.apply() || action.edit
    const other = direction === 'undo' ? 'redo' : 'undo'
    store({ ...history.value, [direction]: history.value[direction].slice(0, -1), [other]: [...history.value[other], replayed] })
    return true
  }
  function replaySteps(direction: 'undo' | 'redo', count: number) {
    let applied = 0
    for (let i = 0; i < count; i++) {
      if (!replay(direction)) break
      applied++
    }
    return applied
  }
  return {
    replaceEdges, changeGeometry, addFragment, removeFragment, recordPayload,
    replay, replaySteps, undo, redo, undoList, redoList,
    clearHistory: () => store({ undo: [], redo: [] }),
  }
}
