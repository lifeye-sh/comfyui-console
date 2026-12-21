import type { ParameterConfig, RuntimeWorkflow } from '../generation-config/model'
import type { GenerationTypeItem } from '../tasks/model'

export type AssetMediaType = 'image' | 'video'

export type AssetActionMenuType =
  | 'image_ops'
  | 'gen_video'
  | 'single_image_task'
  | 'single_image_video_task'
  | 'tela_image'
  | 'video_task'
  | 'gen_from_video'
  | 'tela_video'

export interface TelaModeMeta {
  code: string
  label: string
  kind: 'image' | 'video' | 'swap'
  guidance: string
  acceptsImage: boolean
  acceptsVideo: boolean
}

export const TELA_IMAGE_INPUT_MODES = [
  'ref_image',
  'image_inpaint',
  'i2v',
  'last_frame',
  'start_end',
  'multiref',
] as const

export const TELA_VIDEO_INPUT_MODES = [
  'multiref',
  'video_inpaint',
  'person_replace',
  'viggle_edit',
] as const

export const TELA_MODES_META: Record<string, TelaModeMeta> = {
  ref_image: {
    code: 'ref_image',
    label: '参考图生图',
    kind: 'image',
    guidance: '可使用 1 至 9 张参考图，逐张单独生成或合并为多图参考。',
    acceptsImage: true,
    acceptsVideo: false,
  },
  image_inpaint: {
    code: 'image_inpaint',
    label: '图片局部重绘',
    kind: 'image',
    guidance: '选中原图后，选择或绘制黑白遮罩图（白色重绘，黑色保留），可附加参考图。',
    acceptsImage: true,
    acceptsVideo: false,
  },
  i2v: {
    code: 'i2v',
    label: '图生视频',
    kind: 'video',
    guidance: '每张选中图片作为首帧独立生成一个视频任务。',
    acceptsImage: true,
    acceptsVideo: false,
  },
  last_frame: {
    code: 'last_frame',
    label: '尾帧引导视频',
    kind: 'video',
    guidance: '每张选中图片作为结束画面独立生成一个视频任务。',
    acceptsImage: true,
    acceptsVideo: false,
  },
  start_end: {
    code: 'start_end',
    label: '首尾帧视频',
    kind: 'video',
    guidance: '选 1 张图时需补充另一帧；选 2 张图直接首尾衔接；3 张以上可连续配对或固定尾帧。',
    acceptsImage: true,
    acceptsVideo: false,
  },
  multiref: {
    code: 'multiref',
    label: '多参考视频',
    kind: 'video',
    guidance: '支持 0~9 张图、0~16 段视频与 0~1 段音频，可逐项或合并生成，单文件 ≤ 64 MiB。',
    acceptsImage: true,
    acceptsVideo: true,
  },
  video_inpaint: {
    code: 'video_inpaint',
    label: '视频局部重绘',
    kind: 'video',
    guidance: '选中视频作为底板，指定黑白遮罩图或遮罩视频（白色重绘，黑色保留）。',
    acceptsImage: false,
    acceptsVideo: true,
  },
  person_replace: {
    code: 'person_replace',
    label: '视频角色替换',
    kind: 'swap',
    guidance: '选中驱动视频，选择目标角色图（最多附加 6 张参考图）进行角色替换。',
    acceptsImage: false,
    acceptsVideo: true,
  },
  viggle_edit: {
    code: 'viggle_edit',
    label: 'Viggle 视频编辑',
    kind: 'swap',
    guidance: '选中视频与角色参考图，在提示词中描述编辑要求。',
    acceptsImage: false,
    acceptsVideo: true,
  },
}

export const TELA_EXTENSIONS: Record<'image' | 'video' | 'audio', string[]> = {
  image: ['.png', '.jpg', '.jpeg', '.webp'],
  video: ['.mp4', '.mov', '.mkv'],
  audio: ['.wav', '.mp3', '.flac', '.m4a', '.ogg'],
}

export const TELA_MAX_BYTES = 64 * 1024 * 1024

export interface TelaBatchOptions {
  station: number | null
  prompt: string
  aspect: '16:9' | '9:16' | '1:1'
  megapixels: string
  seconds: number
  seed: number
  candidates: number
  checkpoint: string
  lora: string
  lora_strength: number
  color_match: 'off' | 'reinhard'
  denoise: number
  mask_grow: number
  mask_feather: number
  mask_invert: boolean
  facefix: boolean
  swap_engine: 'ref2va' | 'viggle_swap' | 'viggle_edit'
  duration_mode: 'preview_5s' | 'full'
  start_sec: number
  target_desc: string
  role_desc: string
  reverse: boolean
  combineMode: 'per_item' | 'combined' | 'pair_consecutive'
  maskResourceId: number | null
  partnerImageId: number | null
  extraImageIds: number[]
  extraVideoIds: number[]
  audioResourceId: number | null
}

export function defaultTelaOptions(mode: string): TelaBatchOptions {
  const meta = TELA_MODES_META[mode]
  const isImage = meta?.kind === 'image'
  return {
    station: null,
    prompt: '',
    aspect: isImage ? '16:9' : '9:16',
    megapixels: isImage ? '4mp' : '0.98',
    seconds: 15,
    seed: -1,
    candidates: 1,
    checkpoint: 'auto',
    lora: 'auto',
    lora_strength: 1,
    color_match: 'off',
    denoise: 0.75,
    mask_grow: 0,
    mask_feather: 0,
    mask_invert: false,
    facefix: false,
    swap_engine: mode === 'viggle_edit' ? 'viggle_edit' : 'ref2va',
    duration_mode: 'preview_5s',
    start_sec: 0,
    target_desc: '',
    role_desc: '',
    reverse: false,
    combineMode: 'per_item',
    maskResourceId: null,
    partnerImageId: null,
    extraImageIds: [],
    extraVideoIds: [],
    audioResourceId: null,
  }
}

export function hasComfyImageInput(item: GenerationTypeItem, singleOnly = false): boolean {
  if (typeof item.has_image_workflow === 'boolean') {
    return singleOnly ? Boolean(item.has_single_image_workflow) : item.has_image_workflow
  }
  const schema = item.param_schema || []
  return schema.some(p => p.type === 'image' && (!singleOnly || !p.multiple))
}

export function hasComfyVideoInput(item: GenerationTypeItem, singleOnly = false): boolean {
  if (typeof item.has_video_workflow === 'boolean') {
    return singleOnly ? Boolean(item.has_single_video_workflow) : item.has_video_workflow
  }
  const schema = item.param_schema || []
  return schema.some(p => p.type === 'video' && (!singleOnly || !p.multiple))
}

export function isTelaModeForMedia(code: string, mediaType: AssetMediaType): boolean {
  const list: readonly string[] = mediaType === 'image' ? TELA_IMAGE_INPUT_MODES : TELA_VIDEO_INPUT_MODES
  return list.includes(code)
}

export function supportsTelaForMedia(item: GenerationTypeItem, mediaType: AssetMediaType): boolean {
  if (mediaType === 'image') {
    return item.tela_supports_image ?? isTelaModeForMedia(item.code, 'image')
  }
  return item.tela_supports_video ?? isTelaModeForMedia(item.code, 'video')
}

export function filterGenerationTypesForAction(
  genMenu: GenerationTypeItem[],
  actionType: AssetActionMenuType,
  hasTelaStation = true,
): GenerationTypeItem[] {
  if (!genMenu.length) return []
  switch (actionType) {
    case 'tela_image':
      return genMenu.filter(item => supportsTelaForMedia(item, 'image'))
    case 'tela_video':
      return genMenu.filter(item => supportsTelaForMedia(item, 'video'))
    case 'image_ops':
      return genMenu.filter(
        item =>
          item.media_type === 'image' &&
          item.code !== 't2i' &&
          (hasComfyImageInput(item) || item.code === 'mixed' || (hasTelaStation && supportsTelaForMedia(item, 'image'))),
      )
    case 'gen_video':
    case 'single_image_video_task':
      return genMenu.filter(
        item =>
          item.media_type === 'video' &&
          item.code !== 't2v' &&
          (hasComfyImageInput(item) || (hasTelaStation && supportsTelaForMedia(item, 'image'))),
      )
    case 'single_image_task':
      return genMenu.filter(
        item =>
          ['image', 'video'].includes(item.media_type) &&
          !['t2i', 't2v'].includes(item.code) &&
          (hasComfyImageInput(item) || item.code === 'mixed' || (hasTelaStation && supportsTelaForMedia(item, 'image'))),
      )
    case 'video_task':
      return genMenu.filter(
        item => hasComfyVideoInput(item) || (hasTelaStation && supportsTelaForMedia(item, 'video')),
      )
    case 'gen_from_video':
      return genMenu.filter(item => hasComfyVideoInput(item))
    default:
      return []
  }
}

export function providerTagsForItem(
  item: GenerationTypeItem,
  mediaType: AssetMediaType,
  hasTelaStation: boolean,
): string[] {
  const tags: string[] = []
  const hasComfy = mediaType === 'image' ? hasComfyImageInput(item) : hasComfyVideoInput(item)
  if (hasComfy) tags.push('ComfyUI')
  if (item.code === 'mixed' && mediaType === 'image') tags.push('API')
  if (supportsTelaForMedia(item, mediaType)) {
    tags.push(hasTelaStation ? 'Tela' : 'Tela(需启用工作站)')
  }
  return tags
}

export function compatibleComfyWorkflows(
  workflows: RuntimeWorkflow[],
  mediaType: AssetMediaType,
): RuntimeWorkflow[] {
  return workflows.filter(wf => (wf.parameters || []).some(p => p.type === mediaType))
}

export function findPrimaryMediaParameter(
  workflow: RuntimeWorkflow | null,
  mediaType: AssetMediaType,
  preferSingle = false,
): ParameterConfig | null {
  if (!workflow) return null
  const candidates = (workflow.parameters || [])
    .map((param, index) => ({ param, index }))
    .filter(({ param }) => param.type === mediaType)
    .sort((a, b) => {
      const oa = a.param.media_order && a.param.media_order > 0 ? a.param.media_order : Number.MAX_SAFE_INTEGER
      const ob = b.param.media_order && b.param.media_order > 0 ? b.param.media_order : Number.MAX_SAFE_INTEGER
      return oa - ob || a.index - b.index
    })
    .map(({ param }) => param)
  if (!candidates.length) return null
  if (preferSingle) {
    return candidates.find(p => !p.multiple) || candidates[0]
  }
  return candidates[0]
}

export interface TelaMediaBatchPlan {
  mediaSets: number[][]
  error: string
}

function dedupeIds(ids: number[]): number[] {
  const out: number[] = []
  for (const raw of ids) {
    const id = Number(raw)
    if (id > 0 && !out.includes(id)) out.push(id)
  }
  return out
}

export function buildTelaMediaBatches(
  mode: string,
  selectedIds: number[],
  mediaType: AssetMediaType,
  options: Pick<
    TelaBatchOptions,
    'combineMode' | 'reverse' | 'maskResourceId' | 'partnerImageId' | 'extraImageIds' | 'extraVideoIds' | 'audioResourceId'
  >,
): TelaMediaBatchPlan {
  const ids = dedupeIds(selectedIds)
  if (!ids.length) {
    return { mediaSets: [], error: '请先选择至少一个素材' }
  }

  if (mode === 'i2v' || mode === 'last_frame') {
    if (mediaType !== 'image') return { mediaSets: [], error: '该模式需要选择图片素材' }
    return { mediaSets: ids.map(id => [id]), error: '' }
  }

  if (mode === 'ref_image') {
    if (mediaType !== 'image') return { mediaSets: [], error: '参考图生图仅支持图片素材' }
    if (ids.length > 1 && options.combineMode === 'combined') {
      if (ids.length > 9) {
        return { mediaSets: [], error: '合并多图参考每次最多支持 9 张图片，请改为“逐张分别生成”或减少选择数量' }
      }
      return { mediaSets: [ids], error: '' }
    }
    return { mediaSets: ids.map(id => [id]), error: '' }
  }

  if (mode === 'image_inpaint') {
    if (mediaType !== 'image') return { mediaSets: [], error: '图片局部重绘需要选择图片素材' }
    const maskId = Number(options.maskResourceId || 0)
    if (!maskId) return { mediaSets: [], error: '请选择或绘制黑白遮罩图' }
    const extraRefs = dedupeIds(options.extraImageIds).slice(0, 9)
    return {
      mediaSets: ids.map(id => [id, maskId, ...extraRefs]),
      error: '',
    }
  }

  if (mode === 'start_end') {
    if (mediaType !== 'image') return { mediaSets: [], error: '首尾帧模式需要选择图片素材' }
    const partnerId = Number(options.partnerImageId || 0)
    if (ids.length === 1) {
      if (!partnerId) return { mediaSets: [], error: '请选择另一帧（尾帧/首帧）图片' }
      const pair = options.reverse ? [partnerId, ids[0]] : [ids[0], partnerId]
      return { mediaSets: [pair], error: '' }
    }
    if (ids.length === 2 && options.combineMode !== 'per_item') {
      const pair = options.reverse ? [ids[1], ids[0]] : [ids[0], ids[1]]
      return { mediaSets: [pair], error: '' }
    }
    if (ids.length >= 3 && options.combineMode === 'pair_consecutive') {
      const pairs: number[][] = []
      for (let i = 0; i < ids.length - 1; i++) {
        pairs.push(options.reverse ? [ids[i + 1], ids[i]] : [ids[i], ids[i + 1]])
      }
      return { mediaSets: pairs, error: '' }
    }
    if (!partnerId) return { mediaSets: [], error: '请选择搭配的固定尾帧（或首帧）图片' }
    return {
      mediaSets: ids.map(id => (options.reverse ? [partnerId, id] : [id, partnerId])),
      error: '',
    }
  }

  if (mode === 'multiref') {
    const baseExtraImgs = dedupeIds(options.extraImageIds)
    const baseExtraVids = dedupeIds(options.extraVideoIds)
    const audio = Number(options.audioResourceId || 0) ? [Number(options.audioResourceId)] : []

    if (ids.length > 1 && options.combineMode === 'combined') {
      const imgs = mediaType === 'image' ? dedupeIds([...ids, ...baseExtraImgs]) : baseExtraImgs
      const vids = mediaType === 'video' ? dedupeIds([...ids, ...baseExtraVids]) : baseExtraVids
      if (imgs.length > 9) return { mediaSets: [], error: '多参考合并最多支持 9 张图片' }
      if (vids.length > 16) return { mediaSets: [], error: '多参考合并最多支持 16 段视频' }
      return { mediaSets: [[...imgs, ...vids, ...audio]], error: '' }
    }

    const mediaSets: number[][] = []
    for (const id of ids) {
      const imgs = mediaType === 'image' ? dedupeIds([id, ...baseExtraImgs]) : baseExtraImgs
      const vids = mediaType === 'video' ? dedupeIds([id, ...baseExtraVids]) : baseExtraVids
      if (imgs.length > 9) return { mediaSets: [], error: '单任务参考图片不能超过 9 张' }
      if (vids.length > 16) return { mediaSets: [], error: '单任务参考视频不能超过 16 段' }
      mediaSets.push([...imgs, ...vids, ...audio])
    }
    return { mediaSets, error: '' }
  }

  if (mode === 'video_inpaint') {
    if (mediaType !== 'video') return { mediaSets: [], error: '视频局部重绘需要选择视频素材' }
    const maskId = Number(options.maskResourceId || 0)
    if (!maskId) return { mediaSets: [], error: '请选择黑白遮罩（图片或遮罩视频）' }
    return { mediaSets: ids.map(vid => [vid, maskId]), error: '' }
  }

  if (mode === 'person_replace' || mode === 'viggle_edit') {
    if (mediaType !== 'video') return { mediaSets: [], error: '该模式需要选择视频素材' }
    const roleId = Number(options.partnerImageId || 0)
    if (!roleId) return { mediaSets: [], error: '请选择目标角色图片' }
    const extraRefs = dedupeIds(options.extraImageIds.filter(id => id !== roleId)).slice(0, 6)
    return { mediaSets: ids.map(vid => [vid, roleId, ...extraRefs]), error: '' }
  }

  return { mediaSets: [], error: `不支持的 Tela 模式：${mode}` }
}

export function buildTelaTaskParamsList(
  mode: string,
  selectedIds: number[],
  mediaType: AssetMediaType,
  options: TelaBatchOptions,
  extra?: { allowEmptyPrompt?: boolean },
): { rows: Array<Record<string, any>>; error: string } {
  const stationId = Number(options.station || 0)
  if (!stationId) {
    return { rows: [], error: '请选择 Tela 工作站' }
  }
  const prompt = String(options.prompt || '').trim()
  if (!prompt && !extra?.allowEmptyPrompt) {
    return { rows: [], error: '请填写生成提示词' }
  }
  const plan = buildTelaMediaBatches(mode, selectedIds, mediaType, options)
  if (plan.error) {
    return { rows: [], error: plan.error }
  }

  const meta = TELA_MODES_META[mode]
  const isImage = meta?.kind === 'image'
  const isSwap = meta?.kind === 'swap'
  const isInpaint = mode === 'image_inpaint' || mode === 'video_inpaint'
  const candidates = Math.min(8, Math.max(1, Math.trunc(Number(options.candidates || 1))))
  const rawSeed = Number.isFinite(Number(options.seed)) ? Math.trunc(Number(options.seed)) : -1
  const normalizedSeed = rawSeed < -1 ? -1 : Math.min(2147483647, rawSeed)

  const baseParams: Record<string, any> = {
    __execution_provider: 'tela',
    __provider_config_id: stationId,
    mode,
    prompt,
    aspect: options.aspect || (isImage ? '16:9' : '9:16'),
    megapixels: options.megapixels || (isImage ? '4mp' : '0.98'),
    seed: normalizedSeed,
  }

  if (!isImage && !isSwap) {
    baseParams.seconds = Math.min(30, Math.max(1, Math.trunc(Number(options.seconds || 15))))
  }
  if (isSwap) {
    baseParams.swap_engine = mode === 'viggle_edit' ? 'viggle_edit' : options.swap_engine || 'ref2va'
    baseParams.duration_mode = options.duration_mode || 'preview_5s'
    baseParams.start_sec = Math.max(0, Number(options.start_sec || 0))
    baseParams.target_desc = String(options.target_desc || '')
    baseParams.role_desc = String(options.role_desc || '')
  } else {
    baseParams.checkpoint = options.checkpoint || 'auto'
    baseParams.lora = options.lora || 'auto'
    if (baseParams.lora !== 'auto') {
      baseParams.lora_strength = Number(options.lora_strength ?? 1)
    }
  }
  if (isImage) {
    baseParams.color_match = options.color_match || 'off'
  }
  if (isInpaint) {
    baseParams.mask_invert = Boolean(options.mask_invert)
    baseParams.mask_grow = Math.min(128, Math.max(0, Math.trunc(Number(options.mask_grow || 0))))
    baseParams.mask_feather = Math.min(128, Math.max(0, Math.trunc(Number(options.mask_feather || 0))))
    baseParams.denoise = Math.min(1, Math.max(0.05, Number(options.denoise ?? 0.75)))
    baseParams.facefix = Boolean(options.facefix)
  }

  const rows: Array<Record<string, any>> = []
  for (const mediaIds of plan.mediaSets) {
    for (let idx = 0; idx < candidates; idx++) {
      const row: Record<string, any> = { ...baseParams, media_ids: [...mediaIds] }
      if (candidates > 1) {
        row.__candidate_index = idx
        if (normalizedSeed !== -1) {
          row.seed = (normalizedSeed + idx) % 2147483647
        }
      }
      rows.push(row)
    }
  }

  return { rows, error: '' }
}
