import { migrateWorkflowParams } from '../generate/workflowParameters'
import type { ParameterConfig } from '../generation-config/model'
import type { InputWire } from './mediaSlots'

type Spec = ParameterConfig & { media_order?: number }
const media = ['image', 'video', 'audio']
const family = (type: string) => ['int', 'float', 'slider'].includes(type) ? 'number'
  : ['text', 'textarea'].includes(type) ? 'text' : type
const label = (spec: Spec) => String(spec.label || '').trim().toLowerCase()
const copy = <T>(value: T): T => JSON.parse(JSON.stringify(value))

// Match the main prompt selected by free_canvas_run._prompt_text_key.
export function canvasPromptParameter(schema: ParameterConfig[]) {
  const candidates = schema.filter(spec => spec.key && ['text', 'textarea'].includes(spec.type))
  const rank = (spec: ParameterConfig) => {
    const name = (spec.key + ' ' + (spec.label || '')).toLowerCase()
    if (/negative|负/.test(name)) return 3
    if (/prompt|text|提示/.test(name)) return spec.required ? 0 : 1
    return spec.required ? 2 : 4
  }
  return candidates.sort((a, b) => rank(a) - rank(b))[0]
}

export function switchWorkflowInputs(
  previous: Spec[], next: Spec[], oldVersion: number, newVersion: number,
  params: Record<string, any>, prompt: string, wires: InputWire[],
  cached: Record<string, any> = {},
) {
  const matches = new Map<number, number>()
  const used = new Set<number>()
  function match(predicate: (old: Spec, spec: Spec) => boolean) {
    next.forEach((spec, index) => {
      if (matches.has(index)) return
      const oldIndex = previous.findIndex((old, i) => !used.has(i) && family(old.type) === family(spec.type) && predicate(old, spec))
      if (oldIndex >= 0) { matches.set(index, oldIndex); used.add(oldIndex) }
    })
  }
  match((old, spec) => old.key === spec.key)
  match((old, spec) => Boolean(label(spec)) && label(old) === label(spec))
  const oldPrompt = canvasPromptParameter(previous)
  const newPrompt = canvasPromptParameter(next)
  match((old, spec) => old === oldPrompt && spec === newPrompt)
  const mediaOrder = (schema: Spec[]) => schema.map((spec, index) => ({ spec, index }))
    .filter(({ spec }) => media.includes(spec.type))
    .sort((a, b) => Number(a.spec.media_order || 0) - Number(b.spec.media_order || 0)
      || (a.spec.key < b.spec.key ? -1 : a.spec.key > b.spec.key ? 1 : 0))
  const nextMedia = mediaOrder(next)
  for (const { spec, index } of nextMedia) {
    if (matches.has(index)) continue
    const old = mediaOrder(previous).find(old => !used.has(old.index) && old.spec.type === spec.type)
    if (old) { matches.set(index, old.index); used.add(old.index) }
  }

  const values: Record<string, any> = {}
  const projected: Spec[] = []
  for (const [index, oldIndex] of matches) {
    const spec = next[index], old = previous[oldIndex]
    let value = params[old.key]
    if (value === undefined) continue
    if (media.includes(spec.type) && value != null && value !== '') {
      const ids = (Array.isArray(value) ? value : [value]).map(Number).filter(id => id > 0)
      const limit = spec.multiple ? Number(spec.max_items || 0) : 1
      if (limit && ids.length > limit) continue
      if (!ids.length) continue
      value = spec.multiple ? ids : ids[0]
    }
    if (family(spec.type) === 'number' && value !== null && value !== '') {
      value = Number(value)
      if (!Number.isFinite(value) || (spec.type === 'int' && !Number.isInteger(value))) continue
      if ((spec.min != null && value < spec.min) || (spec.max != null && value > spec.max)) continue
    }
    if (spec.options?.length && value != null && value !== ''
      && !spec.options.some(option => (typeof option === 'object' ? option.value : option) === value)) continue
    projected.push({ ...spec })
    values[spec.key] = copy(value)
    if (spec.type === 'image' && params[old.key + '__mask']) values[spec.key + '__mask'] = params[old.key + '__mask']
  }
  const result: Record<string, any> = {}
  for (const spec of next) {
    if (spec.default != null && !media.includes(spec.type) && spec.type !== 'seed') result[spec.key] = copy(spec.default)
    if (cached[spec.key] !== undefined) result[spec.key] = copy(cached[spec.key])
    if (spec.type === 'image' && cached[spec.key + '__mask']) result[spec.key + '__mask'] = cached[spec.key + '__mask']
  }
  Object.assign(result, migrateWorkflowParams(projected, next, values))
  const oldText = oldPrompt && params[oldPrompt.key]
  const text = String(oldText != null && oldText !== '' ? oldText : prompt || '')
  if (newPrompt) result[newPrompt.key] = text

  const ports = new Map<number, number>()
  for (const [index, oldIndex] of matches) if (media.includes(next[index].type)) ports.set(oldIndex, index)
  const counts = new Map<number, number>()
  const assignments = new Map<string, number>()
  const usedConnections = new Set<string>()
  function available(wire: InputWire, index: number) {
    const spec = next[index]
    const limit = spec.multiple ? Number(spec.max_items || 0) : 1
    const key = JSON.stringify([wire.source, wire.sourceHandle || 'out', index])
    return spec.type === wire.mediaType && !usedConnections.has(key)
      && (!limit || (counts.get(index) || 0) < limit)
  }
  function assign(wire: InputWire, index: number) {
    assignments.set(wire.id, index)
    usedConnections.add(JSON.stringify([wire.source, wire.sourceHandle || 'out', index]))
    counts.set(index, (counts.get(index) || 0) + 1)
  }
  // Reserve named inputs before filling the remaining slots in display order.
  for (const wire of wires) {
    const oldIndex = previous.findIndex((_, index) => wire.port === 'wf:' + oldVersion + ':' + index)
    const returning = next.findIndex((_, index) => wire.port === 'wf:' + newVersion + ':' + index)
    const index = returning >= 0 ? returning : ports.get(oldIndex)
    if (index !== undefined && available(wire, index)) assign(wire, index)
  }
  for (const wire of wires) {
    if (assignments.has(wire.id)) continue
    const slot = nextMedia.find(({ spec, index }) => available(wire, index) && !result[spec.key])
    if (slot) assign(wire, slot.index)
  }
  const rewired: Array<{ id: string; port: string }> = []
  for (const wire of wires) {
    const index = assignments.get(wire.id)
    if (index === undefined) {
      if (!wire.port.startsWith('wf:')) rewired.push({ id: wire.id, port: 'wf:unmatched:' + wire.id })
      continue
    }
    const key = next[index].key
    if (Number(result[key]) !== wire.resourceId) delete result[key + '__mask']
    delete result[key]
    rewired.push({ id: wire.id, port: 'wf:' + newVersion + ':' + index })
  }
  return { params: result, prompt: text, rewired }
}
