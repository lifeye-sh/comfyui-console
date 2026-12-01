export type SlotSpec = { key: string; type: 'image' | 'video' | 'audio'; label?: string; media_order?: number; multiple?: boolean; max_items?: number }
export type InputWire = { id: string; port: string; source: string; sourceHandle?: string | null; resourceId: number; mediaType?: string }
export type Slot = { spec: SlotSpec; port: string; wires: InputWire[]; values: number[]; explicit: boolean; tailSourceIds: Set<number> }

export function resolveMediaSlots(schema: Record<string, any>[], version: number, wires: InputWire[], params: Record<string, any>) {
  const slots: Slot[] = []
  for (const [index, spec] of schema.entries()) {
    if (spec?.key && ['image', 'video', 'audio'].includes(spec.type)) {
      slots.push({ spec: spec as SlotSpec, port: 'wf:' + version + ':' + index, wires: [], values: [], explicit: false, tailSourceIds: new Set() })
    }
  }
  slots.sort((a, b) => Number(a.spec.media_order || 0) - Number(b.spec.media_order || 0)
    || (a.spec.key < b.spec.key ? -1 : a.spec.key > b.spec.key ? 1 : 0))
  const byPort = new Map(slots.map(s => [s.port, s]))
  const generic: InputWire[] = []
  const orphanPorts = new Set<string>()
  let error = ''
  const used = new Set<number>()
  for (const wire of wires) {
    if (!wire.port.startsWith('wf:')) { generic.push(wire); continue }
    const slot = byPort.get(wire.port)
    if (!slot) { orphanPorts.add(wire.port); continue }
    slot.explicit = true
    slot.wires.push(wire)
    slot.values.push(wire.resourceId)
    used.add(wire.resourceId)
    const videoToImage = slot.spec.type === 'image' && wire.mediaType === 'video'
    if (videoToImage) slot.tailSourceIds.add(wire.resourceId)
    const limit = slot.spec.multiple ? Number(slot.spec.max_items || 0) : 1
    if (wire.mediaType && wire.mediaType !== slot.spec.type && !videoToImage) error = '输入“' + (slot.spec.label || slot.spec.key) + '”的素材类型不符'
    if (limit && slot.wires.length > limit) error = '输入“' + (slot.spec.label || slot.spec.key) + '”最多接入 ' + limit + ' 个素材'
  }
  for (const slot of slots) {
    if (slot.explicit) continue
    const existing = params[slot.spec.key]
    if (existing != null && existing !== '' && !(Array.isArray(existing) && !existing.length)) {
      slot.values = (Array.isArray(existing) ? existing : [existing]).map(Number).filter(id => id > 0)
      continue
    }
    const exact = generic.filter(w => w.mediaType === slot.spec.type && !used.has(w.resourceId))
    const fallback = slot.spec.type === 'image'
      ? generic.filter(w => w.mediaType === 'video' && !used.has(w.resourceId))
      : []
    const matched = [...exact, ...fallback]
    const limit = slot.spec.multiple ? Number(slot.spec.max_items || 0) : 1
    slot.wires = limit ? matched.slice(0, limit) : matched
    slot.values = slot.wires.map(w => w.resourceId)
    for (const w of slot.wires) {
      used.add(w.resourceId)
      if (slot.spec.type === 'image' && w.mediaType === 'video') slot.tailSourceIds.add(w.resourceId)
    }
  }
  if (orphanPorts.size) error = '连线指向旧工作流输入，请重新连接素材'
  return { slots, orphanPorts: [...orphanPorts], error }
}
