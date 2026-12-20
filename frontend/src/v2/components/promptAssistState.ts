import { reactive, ref } from 'vue'

export type VideoPromptStyle = 'h3' | 'seedance' | 'wan' | 'general'
export type PromptAssistLanguage = '中文' | 'English'

export interface PromptAssistModel {
  id: number
  name: string
  model: string
  is_default?: boolean
}

export interface PromptAssistPrefs {
  autoEnabled: boolean
  providerId: number
  language: PromptAssistLanguage
  videoStyle: VideoPromptStyle
  useImages: boolean
}

export interface PromptAssistTaskConfig {
  enabled: true
  provider_id: number
  language: PromptAssistLanguage
  video_style: VideoPromptStyle
  use_images: boolean
  mode: string
  seconds?: number
  aspect?: string
  windows?: number
  prompt_key?: string
}

export const VIDEO_STYLE_OPTIONS: Array<{
  value: VideoPromptStyle
  label: string
  short: string
  desc: string
}> = [
  {
    value: 'h3',
    label: 'MiniMax H3（默认）',
    short: 'H3',
    desc: 'H3 多模态结构化小节、镜头时间轴、环境音与对白标签，支持分窗',
  },
  {
    value: 'seedance',
    label: 'Seedance 2.0 / 2.5',
    short: 'Seedance',
    desc: '导演式连续动态镜头叙事，强调动作轨迹、物理细节与运镜节奏',
  },
  {
    value: 'wan',
    label: 'WAN 2.1 / 2.2',
    short: 'WAN',
    desc: '高密度紧凑纯视觉运动描述，前置主体与开场构图，聚焦明确运镜动词',
  },
  {
    value: 'general',
    label: '通用电影视频',
    short: '通用',
    desc: '自然流畅的通用电影镜头提示词，无模型专用结构标记',
  },
]

export const PROMPT_ASSIST_MODE_OPTIONS: Array<{ value: string; label: string; isVideo: boolean }> = [
  { value: 't2i', label: '文生图', isVideo: false },
  { value: 'ref_image', label: '参考图 / 图生图', isVideo: false },
  { value: 'image_inpaint', label: '图片局部重绘', isVideo: false },
  { value: 't2v', label: '文生视频', isVideo: true },
  { value: 'i2v', label: '图生视频', isVideo: true },
  { value: 'start_end', label: '首尾帧生视频', isVideo: true },
  { value: 'last_frame', label: '尾帧引导视频', isVideo: true },
  { value: 'multiref', label: '多参考生视频', isVideo: true },
  { value: 'video_inpaint', label: '视频局部重绘', isVideo: true },
  { value: 'person_replace', label: '人物替换 / 视频编辑', isVideo: false },
]

const VIDEO_MODES = new Set([
  't2v',
  'i2v',
  'start_end',
  'last_frame',
  'multiref',
  'video_inpaint',
  'video_workflow',
  'video_edit',
  'motion_transfer',
])

const H3_WINDOW_MODES = new Set(['t2v', 'i2v', 'start_end', 'last_frame', 'multiref'])

const STORAGE_KEY = 'v2-prompt-assist-prefs'

export function inferPromptAssistMode(opts: {
  executionProvider?: string
  mode?: string
  generationTypeCode?: string
  mediaType?: string
}): string {
  const provider = String(opts.executionProvider || '').trim().toLowerCase()
  const explicit = String(opts.mode || '').trim().toLowerCase()
  const code = String(opts.generationTypeCode || '').trim().toLowerCase()
  const media = String(opts.mediaType || '').trim().toLowerCase()

  if (provider === 'gemini_image') return 'gemini_image'
  if (explicit && explicit !== 'workflow') return explicit
  if (code) {
    if (
      [
        't2i', 'i2i', 'ref_image', 'image_inpaint', 'gemini_image', 'mixed',
        't2v', 'i2v', 'start_end', 'last_frame', 'multiref', 'video_inpaint',
        'person_replace', 'viggle_edit', 'motion_transfer',
      ].includes(code)
    ) {
      return code
    }
    if (code.includes('inpaint')) return media === 'video' || code.includes('video') ? 'video_inpaint' : 'image_inpaint'
    if (code.includes('start_end') || code.includes('first_last')) return 'start_end'
    if (code.includes('last_frame')) return 'last_frame'
    if (code.includes('multiref')) return 'multiref'
    if (code.includes('replace') || code.includes('swap')) return 'person_replace'
    if (code.includes('i2v') || code.includes('img2vid')) return 'i2v'
    if (code.includes('t2v') || code.includes('txt2vid')) return 't2v'
    if (code.includes('t2i') || code.includes('txt2img')) return 't2i'
    if (code.includes('i2i') || code.includes('img2img')) return 'i2i'
  }
  if (media === 'video') return 'video_workflow'
  if (media === 'image') return 'image_workflow'
  if (media === 'audio') return 'audio'
  return explicit || 'workflow'
}

export function isVideoPromptMode(mode: string, mediaType?: string): boolean {
  const m = String(mode || '').trim().toLowerCase()
  if (VIDEO_MODES.has(m)) return true
  if (m === 'workflow' && mediaType === 'video') return true
  return false
}

export function supportsH3Windowing(mode: string, videoStyle: VideoPromptStyle, videoCount = 0): boolean {
  return videoStyle === 'h3' && H3_WINDOW_MODES.has(mode) && videoCount < 2
}

export function videoStyleShortLabel(style: VideoPromptStyle): string {
  return VIDEO_STYLE_OPTIONS.find((item) => item.value === style)?.short || 'H3'
}

export interface PopoverRect {
  left: number
  right: number
  top: number
  bottom: number
}

export interface PopoverPlacement {
  mobile: boolean
  left: number
  top: number
  placement: 'sheet' | 'bottom' | 'top'
}

export const MOBILE_BREAKPOINT_PX = 767

export function computePopoverPosition(
  anchor: PopoverRect,
  pop: { width: number; height: number },
  viewport: { width: number; height: number },
  opts: { pad?: number; gap?: number } = {},
): PopoverPlacement {
  if (viewport.width <= MOBILE_BREAKPOINT_PX) {
    return { mobile: true, left: 0, top: 0, placement: 'sheet' }
  }
  const pad = opts.pad ?? 8
  const gap = opts.gap ?? 6
  const maxLeft = Math.max(pad, viewport.width - pop.width - pad)
  const preferredLeft = anchor.right - pop.width
  const left = Math.max(pad, Math.min(preferredLeft, maxLeft))

  const spaceBelow = viewport.height - anchor.bottom - pad
  const spaceAbove = anchor.top - pad
  const flipUp = spaceBelow < pop.height + gap && spaceAbove > spaceBelow
  const rawTop = flipUp ? anchor.top - pop.height - gap : anchor.bottom + gap
  const maxTop = Math.max(pad, viewport.height - pop.height - pad)
  const top = Math.max(pad, Math.min(rawTop, maxTop))

  return { mobile: false, left, top, placement: flipUp ? 'top' : 'bottom' }
}

export function buildPromptAssistPayload(
  prefs: Pick<PromptAssistPrefs, 'autoEnabled' | 'providerId' | 'language' | 'videoStyle' | 'useImages'>,
  opts: {
    mode: string
    seconds?: number
    aspect?: string
    windows?: number
    promptKey?: string
    enabledOverride?: boolean
  },
): PromptAssistTaskConfig | undefined {
  const enabled = opts.enabledOverride ?? prefs.autoEnabled
  if (!enabled) return undefined
  return {
    enabled: true,
    provider_id: Number(prefs.providerId) || 0,
    language: prefs.language === 'English' ? 'English' : '中文',
    video_style: VIDEO_STYLE_OPTIONS.some((v) => v.value === prefs.videoStyle) ? prefs.videoStyle : 'h3',
    use_images: prefs.useImages !== false,
    mode: opts.mode || 'workflow',
    ...(opts.seconds ? { seconds: opts.seconds } : {}),
    ...(opts.aspect ? { aspect: opts.aspect } : {}),
    ...(opts.windows ? { windows: opts.windows } : {}),
    ...(opts.promptKey ? { prompt_key: opts.promptKey } : {}),
  }
}

function loadStoredPrefs(): PromptAssistPrefs {
  const fallback: PromptAssistPrefs = {
    autoEnabled: false,
    providerId: 0,
    language: '中文',
    videoStyle: 'h3',
    useImages: true,
  }
  if (typeof localStorage === 'undefined') return fallback
  try {
    const raw = localStorage.getItem(STORAGE_KEY)
    if (!raw) return fallback
    const parsed = JSON.parse(raw)
    if (!parsed || typeof parsed !== 'object') return fallback
    return {
      autoEnabled: Boolean(parsed.autoEnabled),
      providerId: Number(parsed.providerId) > 0 ? Number(parsed.providerId) : 0,
      language: parsed.language === 'English' ? 'English' : '中文',
      videoStyle: VIDEO_STYLE_OPTIONS.some((v) => v.value === parsed.videoStyle) ? parsed.videoStyle : 'h3',
      useImages: parsed.useImages !== false,
    }
  } catch {
    return fallback
  }
}

export const sharedPromptAssistPrefs = reactive<PromptAssistPrefs>(loadStoredPrefs())
export const sharedPromptAssistModels = ref<PromptAssistModel[]>([])
let modelsLoaded = false
let modelsPromise: Promise<PromptAssistModel[]> | null = null

export function persistPromptAssistPrefs() {
  if (typeof localStorage === 'undefined') return
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify({ ...sharedPromptAssistPrefs }))
  } catch {
    // ignore storage quota errors
  }
}

export function updatePromptAssistPrefs(patch: Partial<PromptAssistPrefs>) {
  Object.assign(sharedPromptAssistPrefs, patch)
  persistPromptAssistPrefs()
}

export async function ensurePromptAssistModels(
  fetcher: () => Promise<PromptAssistModel[]>,
  force = false,
): Promise<PromptAssistModel[]> {
  if (modelsLoaded && !force && sharedPromptAssistModels.value.length) {
    return sharedPromptAssistModels.value
  }
  if (modelsPromise && !force) return modelsPromise
  modelsPromise = fetcher()
    .then((list) => {
      sharedPromptAssistModels.value = list
      modelsLoaded = true
      if (!list.some((m) => m.id === sharedPromptAssistPrefs.providerId)) {
        const chosen = list.find((m) => m.is_default) || list[0]
        if (chosen) {
          sharedPromptAssistPrefs.providerId = chosen.id
          persistPromptAssistPrefs()
        }
      }
      return list
    })
    .finally(() => {
      modelsPromise = null
    })
  return modelsPromise
}
