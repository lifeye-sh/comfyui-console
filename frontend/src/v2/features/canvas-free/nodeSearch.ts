import type { CanvasNodeData } from './context'

export type NodeSearchResult = { id: string; kind: string; title: string; detail: string }

const kindNames = { content: '素材', generator: '生成节点', note: '便签' }
const mediaNames: Record<string, string> = { image: '图片', video: '视频', audio: '音频' }
const normalize = (text: string) => text.normalize('NFKC').toLowerCase()
const clean = (value: unknown) => typeof value === 'string' ? value.trim().replace(/\s+/g, ' ') : ''

export function searchCanvasNodes(
  nodes: ReadonlyArray<{ id: string; data?: CanvasNodeData }>,
  labels: ReadonlyArray<{ id: number; name: string }>,
  query: string,
): NodeSearchResult[] {
  const words = normalize(query).trim().split(/\s+/).filter(Boolean)
  if (!words.length) return []
  const labelNames = new Map(labels.map(label => [label.id, label.name]))
  const results: NodeSearchResult[] = []
  for (const node of nodes) {
    const canvas = node.data?.canvas
    if (!canvas) continue
    const { kind, payload, label_ids } = canvas
    const kindName = kindNames[kind]
    const resource = payload.resource_id != null ? `素材 #${payload.resource_id}` : ''
    const title = clean(payload.title) || (kind === 'note' ? clean(payload.text)
      : kind === 'generator' ? clean(payload.workflow_name) : resource) || kindName
    const tags = label_ids.map(id => labelNames.get(id)).filter(Boolean).join(' · ')
    const info = [clean(payload.text), clean(payload.prompt), clean(payload.workflow_name), resource,
      mediaNames[payload.media_type], tags].filter(text => text && text !== title)
    const fields = normalize([title, kindName, `#${node.id}`, ...info].join(' '))
    if (!words.every(word => fields.includes(word))) continue
    const detail = info.find(text => words.some(word => normalize(text).includes(word))) || info[0] || ''
    results.push({ id: node.id, kind: kindName, title, detail })
  }
  return results
}
