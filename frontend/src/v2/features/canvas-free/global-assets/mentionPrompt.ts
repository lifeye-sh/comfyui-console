import type { GlobalAssetItem, GlobalAssetKind, GlobalAssetVariant } from '@/api/modules'
import { resolveMediaSlots, type InputWire, type Slot } from '../mediaSlots'

export type MentionCanvasMediaItem = {
  nodeId: string
  resourceId: number
  mediaType: 'image' | 'video'
  title: string
  subtitle: string
  kindHint?: GlobalAssetKind
  connectedToTarget?: boolean
}

export type MentionSelection =
  | {
      source?: 'global_asset'
      asset: GlobalAssetItem
      variant: GlobalAssetVariant | null
    }
  | {
      source: 'canvas_media'
      media: MentionCanvasMediaItem
    }

export type MentionAttachItem =
  | {
      source?: 'global_asset'
      assetId: number
      variantId?: number | null
    }
  | {
      source: 'canvas_media'
      nodeId: string
    }

export type AttachGlobalAssetResult = {
  source: 'global_asset' | 'canvas_media'
  assetId?: number
  variantId?: number | null
  nodeId?: string
  resourceId: number | null
  imageIndex: number | null
  slotKind: 'image' | 'video'
}

export type MentionPromptEntry = MentionSelection & {
  imageIndex: number | null
  slotKind?: 'image' | 'video'
}

/**
 * 构建全球资产（及其可选造型/状态变体）的提示词描述主体：
 * 有设定词时保留名称并附带设定词，避免丢掉主体名或丢失视觉细节。
 */
export function buildMentionTargetText(
  asset: GlobalAssetItem,
  variant: GlobalAssetVariant | null,
): string {
  const baseName = variant ? `${asset.name}（${variant.name}）` : asset.name
  const snippetParts = [asset.prompt_snippet, variant?.prompt_snippet]
    .map((s) => (s || '').trim())
    .filter(Boolean)
  if (!snippetParts.length) return baseName
  const snippet = snippetParts.join('，')
  if (asset.name && snippet.includes(asset.name)) {
    if (variant?.name && !snippet.includes(variant.name)) {
      return `${snippet}（${variant.name}）`
    }
    return snippet
  }
  return `${baseName}（${snippet}）`
}

function formatSceneSuffix(targetText: string): string {
  if (targetText.endsWith('场景图')) return targetText
  if (targetText.endsWith('场景')) return `${targetText}图`
  return `${targetText}的场景图`
}

/**
 * 将 @ 引用的全球资产及本画布图片/视频格式化为提示词：
 * - 开启 imageRefPrompt 且存在有效图号/视频序号时，生成 `图1是XXX，图2是XXX，图3是XXX的场景图`
 * - 否则回退为原始设定词/名称拼接
 */
export function formatMentionPromptText(
  entries: MentionPromptEntry[],
  opts?: { imageRefPrompt?: boolean },
): { text: string; clauseMode: boolean } {
  if (!entries.length) return { text: '', clauseMode: false }
  const useImageRef = opts?.imageRefPrompt !== false
  const hasAnyIndex = useImageRef && entries.some((e) => Number(e.imageIndex || 0) > 0)

  if (!hasAnyIndex) {
    const legacy = entries.map((entry) => {
      if (entry.source === 'canvas_media') return entry.media.title
      const snippetParts = [entry.asset.prompt_snippet, entry.variant?.prompt_snippet]
        .map((s) => (s || '').trim())
        .filter(Boolean)
      if (snippetParts.length) return snippetParts.join(', ')
      return entry.variant ? `${entry.asset.name} (${entry.variant.name})` : entry.asset.name
    })
    return { text: legacy.join(', '), clauseMode: false }
  }

  const clauses = entries.map((entry) => {
    const idx = Number(entry.imageIndex || 0)
    if (entry.source === 'canvas_media') {
      const desc = entry.media.title
      if (idx > 0) {
        if (entry.slotKind === 'video') return `视频${idx}是${desc}`
        const body = entry.media.kindHint === 'scene' ? formatSceneSuffix(desc) : desc
        return `图${idx}是${body}`
      }
      return desc
    }
    if (idx > 0) {
      const desc = buildMentionTargetText(entry.asset, entry.variant)
      const body = entry.asset.kind === 'scene' ? formatSceneSuffix(desc) : desc
      return `图${idx}是${body}`
    }
    return buildMentionTargetText(entry.asset, entry.variant)
  })
  return { text: clauses.join('，'), clauseMode: true }
}

export function selectionToAttachItem(sel: MentionSelection): MentionAttachItem {
  if (sel.source === 'canvas_media') {
    return { source: 'canvas_media', nodeId: sel.media.nodeId }
  }
  return { source: 'global_asset', assetId: sel.asset.id, variantId: sel.variant?.id ?? null }
}

/**
 * 统一执行 @ 引用连线规划与「图1是… / 视频1是…」提示词生成，供桌面端与移动端共用。
 */
export async function resolveAndFormatMentions(
  attachFn: (
    generatorNodeId: string,
    items: MentionAttachItem[],
    opts?: { wire?: boolean },
  ) => Promise<AttachGlobalAssetResult[]>,
  generatorNodeId: string,
  selections: MentionSelection[],
  opts: { wire: boolean; imageRefPrompt: boolean },
): Promise<{ text: string; clauseMode: boolean }> {
  let attached: AttachGlobalAssetResult[] = []
  if (opts.wire || opts.imageRefPrompt) {
    try {
      attached = await attachFn(generatorNodeId, selections.map(selectionToAttachItem), {
        wire: opts.wire,
      })
    } catch {
      attached = []
    }
  }
  const entries: MentionPromptEntry[] = selections.map((sel, idx) => ({
    ...sel,
    imageIndex: attached[idx]?.imageIndex ?? null,
    slotKind: attached[idx]?.slotKind ?? 'image',
  }))
  return formatMentionPromptText(entries, { imageRefPrompt: opts.imageRefPrompt })
}

/**
 * 将生成的引用描述插入到提示词光标/选区位置，自动补全前后分隔符。
 */
export function insertMentionIntoPrompt(
  currentPrompt: string,
  inserted: string,
  range?: { start: number; end: number } | null,
  clauseMode = true,
): { text: string; cursor: number } {
  const safeRange = range ?? { start: currentPrompt.length, end: currentPrompt.length }
  const prefix = currentPrompt.slice(0, safeRange.start)
  const suffix = currentPrompt.slice(safeRange.end)
  const sep = clauseMode ? '，' : ', '
  const needsLeading = prefix.length > 0 && !/[\s,，、;；:：\n]$/.test(prefix)
  const joiner = needsLeading ? sep : ''
  const needsTrailing = suffix.length > 0 && !/^[\s,，。、;；!！?？\n]/.test(suffix)
  const tailer = needsTrailing ? sep : ''
  const nextText = `${prefix}${joiner}${inserted}${tailer}${suffix}`
  return {
    text: nextText,
    cursor: (prefix + joiner + inserted).length,
  }
}

/**
 * 从当前画布节点列表中提取可被引用的图片与视频内容节点。
 */
export function collectCanvasMediaItems(
  nodes: Array<{ id: string; data?: { canvas?: { kind?: string; payload?: Record<string, any> } } }>,
  edges: Array<{ source: string; target: string }>,
  targetGeneratorId?: string | null,
): MentionCanvasMediaItem[] {
  const nodeById = new Map(nodes.map((n) => [n.id, n]))
  const connectedIds = new Set(
    targetGeneratorId
      ? edges.filter((e) => e.target === targetGeneratorId).map((e) => e.source)
      : [],
  )
  const sourceLabelMap: Record<string, string> = {
    uploads: '上传',
    library: '素材库',
    run_output: '生成产物',
  }

  const out: MentionCanvasMediaItem[] = []
  for (const n of nodes) {
    const canvas = n.data?.canvas
    if (canvas?.kind !== 'content') continue
    const p = (canvas.payload || {}) as Record<string, any>
    const rid = Number(p.resource_id || 0)
    if (!rid) continue
    const rawType = String(p.media_type || 'image')
    if (rawType === 'audio') continue
    const mediaType: 'image' | 'video' = rawType === 'video' ? 'video' : 'image'

    let title = ''
    if (p.global_asset_name) {
      title = p.global_asset_variant_name
        ? `${p.global_asset_name}（${p.global_asset_variant_name}）`
        : String(p.global_asset_name)
    } else if (p.title && String(p.title).trim() && String(p.title).trim() !== '生成产物') {
      title = String(p.title).trim()
    } else if (p.filename) {
      const cleaned = String(p.filename).replace(/\.[^/.]+$/, '').trim()
      title = cleaned || String(p.filename)
    } else {
      title = `${mediaType === 'video' ? '画布视频' : '画布图片'} #${rid}`
    }

    const subtitleParts: string[] = []
    if (connectedIds.has(n.id)) subtitleParts.push('已连入当前节点')
    const srcText = sourceLabelMap[String(p.source || 'uploads')] || '画布素材'
    subtitleParts.push(srcText)
    subtitleParts.push(`节点 #${n.id}`)
    subtitleParts.push(`素材 #${rid}`)

    if (p.source === 'run_output') {
      const upstream = edges.find((e) => e.target === n.id)
      const upNode = upstream ? nodeById.get(upstream.source) : undefined
      const upPrompt = upNode?.data?.canvas?.kind === 'generator'
        ? String(upNode.data.canvas.payload?.prompt || '').trim()
        : ''
      if (upPrompt) {
        subtitleParts.push(`提示词：${upPrompt.slice(0, 28)}`)
      }
    }

    const kindHint =
      p.global_asset_kind === 'character' || p.global_asset_kind === 'scene' || p.global_asset_kind === 'prop'
        ? (p.global_asset_kind as GlobalAssetKind)
        : undefined

    out.push({
      nodeId: n.id,
      resourceId: rid,
      mediaType,
      title,
      subtitle: subtitleParts.join(' · '),
      kindHint,
      connectedToTarget: connectedIds.has(n.id),
    })
  }

  out.sort((a, b) => {
    if (Boolean(a.connectedToTarget) !== Boolean(b.connectedToTarget)) {
      return a.connectedToTarget ? -1 : 1
    }
    return (Number(b.nodeId) || 0) - (Number(a.nodeId) || 0)
  })
  return out
}

export type GeneratorSlotPlanItem =
  | { kind: 'existing'; wire: InputWire }
  | { kind: 'planned'; key: string }

export type PlannedSlotAllocation = {
  port: string
  imageIndex: number
  slotKind: 'image' | 'video'
}

type PlannedSlotGroup = {
  port: string
  multiple: boolean
  maxItems: number
  paramOnlyCount: number
  items: GeneratorSlotPlanItem[]
}

function toPlannedGroups(list: Slot[]): PlannedSlotGroup[] {
  return list.map((s) => ({
    port: s.port,
    multiple: Boolean(s.spec.multiple),
    maxItems: Number(s.spec.max_items || 0),
    paramOnlyCount: !s.wires.length && s.values.length ? s.values.length : 0,
    items: s.wires.map((wire) => ({ kind: 'existing', wire })),
  }))
}

function assignSlotGroup(
  groups: PlannedSlotGroup[],
  slotKind: 'image' | 'video',
  existingBySource: Map<string, PlannedSlotAllocation>,
  plannedByKey: Map<string, PlannedSlotAllocation>,
) {
  let cursor = 0
  for (const ps of groups) {
    if (!ps.multiple) {
      if (ps.items.length) {
        for (const item of ps.items) {
          cursor += 1
          if (item.kind === 'existing') {
            existingBySource.set(item.wire.source, { port: ps.port, imageIndex: cursor, slotKind })
          } else {
            plannedByKey.set(item.key, { port: ps.port, imageIndex: cursor, slotKind })
          }
        }
      } else {
        // 未连线的单媒体槽位保留固定占位序号（如参考图1空置、参考图2已连 -> 图2）
        cursor += Math.max(1, ps.paramOnlyCount)
      }
    } else {
      if (!ps.items.length && ps.paramOnlyCount) {
        cursor += ps.paramOnlyCount
        continue
      }
      for (const item of ps.items) {
        cursor += 1
        if (item.kind === 'existing') {
          existingBySource.set(item.wire.source, { port: ps.port, imageIndex: cursor, slotKind })
        } else {
          plannedByKey.set(item.key, { port: ps.port, imageIndex: cursor, slotKind })
        }
      }
    }
  }
}

/**
 * 规划生成节点每个“需要接入的媒体条目（图片/视频）”的端口与最终序号：
 * - 图片始终接入 image 槽位
 * - 视频优先接入空闲 video 槽位；若工作流无空闲 video 槽位，则接入 image 槽位（后端默认取尾帧）
 */
export function planGeneratorMediaSlots(
  schema: Record<string, any>[],
  version: number,
  existingWires: InputWire[],
  params: Record<string, any>,
  newEntries: Array<{ key: string; mediaType: 'image' | 'video' }>,
): {
  existingBySourceId: Map<string, PlannedSlotAllocation>
  plannedByKey: Map<string, PlannedSlotAllocation>
} {
  const existingBySourceId = new Map<string, PlannedSlotAllocation>()
  const plannedByKey = new Map<string, PlannedSlotAllocation>()

  if (schema.length && version > 0) {
    const { slots } = resolveMediaSlots(schema, version, existingWires, params)
    const imageGroups = toPlannedGroups(slots.filter((s) => s.spec.type === 'image'))
    const videoGroups = toPlannedGroups(slots.filter((s) => s.spec.type === 'video'))

    if (imageGroups.length || videoGroups.length) {
      for (const entry of newEntries) {
        if (entry.mediaType === 'video' && videoGroups.length) {
          const freeVideo = videoGroups.find(
            (ps) => !ps.multiple && ps.items.length + ps.paramOnlyCount === 0,
          )
          const multiVideo = videoGroups.find(
            (ps) => ps.multiple && (!ps.maxItems || ps.items.length < ps.maxItems),
          )
          const videoTarget = freeVideo || multiVideo || (!imageGroups.length ? videoGroups[0] : undefined)
          if (videoTarget) {
            videoTarget.items.push({ kind: 'planned', key: entry.key })
            continue
          }
        }

        if (imageGroups.length) {
          const freeSingle = imageGroups.find(
            (ps) => !ps.multiple && ps.items.length + ps.paramOnlyCount === 0,
          )
          const multiCandidate = imageGroups.find(
            (ps) => ps.multiple && (!ps.maxItems || ps.items.length < ps.maxItems),
          )
          const target = freeSingle || multiCandidate || imageGroups[0]
          target.items.push({ kind: 'planned', key: entry.key })
        }
      }

      assignSlotGroup(imageGroups, 'image', existingBySourceId, plannedByKey)
      assignSlotGroup(videoGroups, 'video', existingBySourceId, plannedByKey)
      return { existingBySourceId, plannedByKey }
    }
  }

  // 未选工作流或工作流未定义 typed 媒体槽位时，统一按序接入 'in'
  const mediaWires = existingWires.filter(
    (w) => !w.mediaType || w.mediaType === 'image' || w.mediaType === 'video',
  )
  let cursor = 0
  for (const wire of mediaWires) {
    cursor += 1
    existingBySourceId.set(wire.source, { port: wire.port || 'in', imageIndex: cursor, slotKind: 'image' })
  }
  for (const entry of newEntries) {
    cursor += 1
    plannedByKey.set(entry.key, { port: 'in', imageIndex: cursor, slotKind: 'image' })
  }
  return { existingBySourceId, plannedByKey }
}
