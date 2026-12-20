<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { http } from '@/api/client'
import {
  buildPromptAssistPayload,
  computePopoverPosition,
  ensurePromptAssistModels,
  inferPromptAssistMode,
  isVideoPromptMode,
  PROMPT_ASSIST_MODE_OPTIONS,
  sharedPromptAssistModels,
  sharedPromptAssistPrefs,
  supportsH3Windowing,
  updatePromptAssistPrefs,
  VIDEO_STYLE_OPTIONS,
  videoStyleShortLabel,
  type PromptAssistLanguage,
  type PromptAssistTaskConfig,
  type VideoPromptStyle,
} from './promptAssistState'

export interface PromptAssistImageRef {
  id: number
  role?: string
}

const props = withDefaults(
  defineProps<{
    modelValue?: string
    mode?: string
    generationTypeCode?: string
    mediaType?: string
    executionProvider?: string
    images?: PromptAssistImageRef[]
    imageIds?: number[]
    videosCount?: number
    audiosCount?: number
    seconds?: number
    aspect?: string
    facefix?: boolean
    disabled?: boolean
    manualOnly?: boolean
    allowModePick?: boolean
    compact?: boolean
    promptKey?: string
    autoEnabled?: boolean
  }>(),
  {
    modelValue: '',
    mode: '',
    generationTypeCode: '',
    mediaType: '',
    executionProvider: '',
    images: () => [],
    imageIds: () => [],
    videosCount: 0,
    audiosCount: 0,
    seconds: 5,
    aspect: '',
    facefix: false,
    disabled: false,
    manualOnly: false,
    allowModePick: false,
    compact: false,
    promptKey: '',
    autoEnabled: undefined,
  },
)

const emit = defineEmits<{
  apply: [text: string]
  'update:autoEnabled': [enabled: boolean]
  configChange: [config: PromptAssistTaskConfig | undefined]
}>()

const rootEl = ref<HTMLElement | null>(null)
const gearBtnEl = ref<HTMLButtonElement | null>(null)
const popEl = ref<HTMLElement | null>(null)
const dialogEl = ref<HTMLDialogElement | null>(null)
const editorEl = ref<HTMLTextAreaElement | null>(null)
const settingsOpen = ref(false)
const popMobile = ref(false)
const popPos = ref({ left: 0, top: 0 })
const customMode = ref('t2i')

const effectiveAuto = computed({
  get: () => (props.autoEnabled !== undefined ? props.autoEnabled : sharedPromptAssistPrefs.autoEnabled),
  set: (val: boolean) => {
    if (props.autoEnabled !== undefined) {
      emit('update:autoEnabled', val)
    } else {
      updatePromptAssistPrefs({ autoEnabled: val })
    }
  },
})

const resolvedMode = computed(() => {
  if (props.allowModePick) return customMode.value
  return inferPromptAssistMode({
    executionProvider: props.executionProvider,
    mode: props.mode,
    generationTypeCode: props.generationTypeCode,
    mediaType: props.mediaType,
  })
})

const isVideo = computed(() => isVideoPromptMode(resolvedMode.value, props.mediaType))

const normalizedImages = computed<PromptAssistImageRef[]>(() => {
  if (props.images && props.images.length) {
    return props.images.filter((p) => Number(p.id) > 0).slice(0, 9)
  }
  const seen = new Set<number>()
  const out: PromptAssistImageRef[] = []
  for (const raw of props.imageIds || []) {
    const id = Number(raw)
    if (id > 0 && !seen.has(id)) {
      seen.add(id)
      out.push({ id, role: `图 ${out.length + 1}` })
      if (out.length >= 9) break
    }
  }
  return out
})

const effectiveSeconds = computed(() => Math.max(1, Math.min(30, Math.round(Number(props.seconds) || 5))))
const windowMode = computed(() =>
  supportsH3Windowing(resolvedMode.value, sharedPromptAssistPrefs.videoStyle, props.videosCount || 0),
)

const activeConfig = computed(() =>
  props.manualOnly
    ? undefined
    : buildPromptAssistPayload(sharedPromptAssistPrefs, {
        mode: resolvedMode.value,
        seconds: isVideo.value ? effectiveSeconds.value : undefined,
        aspect: ['16:9', '9:16', '1:1'].includes(props.aspect || '') ? props.aspect : undefined,
        promptKey: props.promptKey || undefined,
        enabledOverride: effectiveAuto.value,
      }),
)

watch(activeConfig, (cfg) => emit('configChange', cfg), { immediate: true, deep: true })

const models = sharedPromptAssistModels
const loading = ref(false)
const busy = ref(false)
const error = ref('')
const warning = ref('')
const draft = ref('')
const result = ref('')
const generated = ref('')
const original = ref('')
const undo = ref<{ before: string; after: string }>()
const windows = ref(0)
const counts = ref<number[]>([])
const recommended = ref(1)
const expected = ref(1)

const segments = computed(() => result.value.split('||'))
const invalidSegments = computed(
  () =>
    windowMode.value &&
    (segments.value.length !== expected.value || segments.value.some((part) => !part.trim())),
)
const withImages = computed(() => sharedPromptAssistPrefs.useImages && normalizedImages.value.length > 0)

const summaryBadge = computed(() => {
  const parts: string[] = []
  if (isVideo.value) parts.push(videoStyleShortLabel(sharedPromptAssistPrefs.videoStyle))
  parts.push(sharedPromptAssistPrefs.language === 'English' ? 'EN' : '中')
  if (withImages.value) parts.push(`${normalizedImages.value.length}图`)
  return parts.join('·')
})

const controller = new AbortController()
const reqConfig = { baseURL: '/api/v2', signal: controller.signal, timeout: 150000 }

async function loadModels(force = false) {
  try {
    await ensurePromptAssistModels(async () => {
      const { data } = await http.get('/prompt-assist/models', reqConfig)
      return Array.isArray(data?.models) ? data.models : Array.isArray(data) ? data : []
    }, force)
  } catch {
    // ignore background load error until dialog opens
  }
}

async function loadWindows() {
  if (!windowMode.value) {
    counts.value = []
    recommended.value = 1
    windows.value = 0
    return
  }
  try {
    const { data } = await http.get('/prompt-assist/windows', {
      ...reqConfig,
      params: { seconds: effectiveSeconds.value },
    })
    counts.value = data?.counts || []
    recommended.value = data?.recommended || 1
  } catch {
    counts.value = []
    recommended.value = 1
  }
}

watch(
  () => [windowMode.value, effectiveSeconds.value],
  () => {
    if (dialogEl.value?.open) void loadWindows()
  },
)

function updatePopPosition() {
  if (!settingsOpen.value) return
  const vw = window.innerWidth
  const vh = window.innerHeight
  const rect = gearBtnEl.value?.getBoundingClientRect()
  const anchor = rect
    ? { left: rect.left, right: rect.right, top: rect.top, bottom: rect.bottom }
    : { left: vw / 2, right: vw / 2, top: vh / 2, bottom: vh / 2 }
  const width = popEl.value?.offsetWidth || Math.min(288, vw - 16)
  const height = popEl.value?.offsetHeight || 260
  const placed = computePopoverPosition(anchor, { width, height }, { width: vw, height: vh })
  popMobile.value = placed.mobile
  popPos.value = { left: placed.left, top: placed.top }
}

function onPopKeydown(e: KeyboardEvent) {
  if (e.key === 'Escape' && settingsOpen.value) {
    e.preventDefault()
    e.stopPropagation()
    settingsOpen.value = false
  }
}

function onPopScroll(e: Event) {
  if (!settingsOpen.value || popMobile.value) return
  if (e.target instanceof Node && popEl.value?.contains(e.target)) return
  updatePopPosition()
}

watch(settingsOpen, async (open) => {
  if (open) {
    popMobile.value = window.innerWidth <= 767
    window.addEventListener('resize', updatePopPosition)
    window.addEventListener('keydown', onPopKeydown, true)
    window.addEventListener('scroll', onPopScroll, true)
    await nextTick()
    updatePopPosition()
    requestAnimationFrame(() => updatePopPosition())
  } else {
    window.removeEventListener('resize', updatePopPosition)
    window.removeEventListener('keydown', onPopKeydown, true)
    window.removeEventListener('scroll', onPopScroll, true)
  }
})

onMounted(() => {
  if (effectiveAuto.value && !models.value.length) void loadModels()
})

onBeforeUnmount(() => {
  window.removeEventListener('resize', updatePopPosition)
  window.removeEventListener('keydown', onPopKeydown, true)
  window.removeEventListener('scroll', onPopScroll, true)
  controller.abort()
})

function toggleSettings() {
  settingsOpen.value = !settingsOpen.value
  if (settingsOpen.value) void loadModels()
}

function onDialogClick(e: MouseEvent) {
  if (!busy.value && e.target === dialogEl.value) {
    dialogEl.value?.close()
  }
}

function setProvider(val: number) {
  updatePromptAssistPrefs({ providerId: val })
}
function setLanguage(val: PromptAssistLanguage) {
  updatePromptAssistPrefs({ language: val })
}
function setVideoStyle(val: VideoPromptStyle) {
  updatePromptAssistPrefs({ videoStyle: val })
}
function setUseImages(val: boolean) {
  updatePromptAssistPrefs({ useImages: val })
}

async function openDialog() {
  settingsOpen.value = false
  if (props.allowModePick) {
    customMode.value = props.mediaType === 'video' ? 'i2v' : 't2i'
  }
  original.value = draft.value = String(props.modelValue || '')
  error.value = warning.value = result.value = generated.value = ''
  windows.value = 0
  expected.value = recommended.value = 1
  counts.value = []
  dialogEl.value?.showModal()
  loading.value = true
  try {
    await Promise.all([loadModels(true), loadWindows()])
    if (!models.value.length) error.value = '请先在「系统配置 → AI 模型配置」中启用大模型。'
  } catch {
    error.value = '无法加载写词模型，请检查 AI 服务商配置。'
  } finally {
    loading.value = false
  }
}

async function write() {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    const { data } = await http.post(
      '/prompt-assist/write',
      {
        provider_id: sharedPromptAssistPrefs.providerId || 0,
        mode: resolvedMode.value,
        video_style: sharedPromptAssistPrefs.videoStyle,
        draft: draft.value,
        language: sharedPromptAssistPrefs.language,
        image_ids: withImages.value ? normalizedImages.value.map((p) => p.id) : [],
        videos: props.videosCount || 0,
        audios: props.audiosCount || 0,
        seconds: effectiveSeconds.value,
        aspect: ['16:9', '9:16', '1:1'].includes(props.aspect || '') ? props.aspect : '',
        facefix: Boolean(props.facefix),
        windows: windowMode.value ? windows.value : 0,
      },
      reqConfig,
    )
    generated.value = result.value = data.prompt
    expected.value = data.windows || 1
    warning.value = data.warning || ''
  } catch (e: any) {
    const message = e?.response?.data?.message || e?.response?.data?.detail
    error.value = typeof message === 'string' ? message : '写词失败，请检查模型配置与网络。'
  } finally {
    busy.value = false
  }
}

function selectSegment(index: number) {
  const start = segments.value.slice(0, index).reduce((n, part) => n + part.length + 2, 0)
  editorEl.value?.focus()
  editorEl.value?.setSelectionRange(start, start + segments.value[index].length)
}

function applyResult() {
  if (invalidSegments.value || props.disabled || !result.value.trim()) return
  undo.value = { before: String(props.modelValue || ''), after: result.value.trim() }
  emit('apply', undo.value.after)
  dialogEl.value?.close()
}

function restoreUndo() {
  if (undo.value && String(props.modelValue || '') === undo.value.after) {
    emit('apply', undo.value.before)
  }
  undo.value = undefined
}
</script>

<template>
  <div ref="rootEl" class="pa-bar nodrag" :class="{ compact }" @mousedown.stop @click.stop>
    <label v-if="!manualOnly" class="pa-check" :class="{ on: effectiveAuto }" title="勾选后，提交/运行时所有提示词将自动经 AI 写词后再送入生成引擎">
      <input v-model="effectiveAuto" type="checkbox" :disabled="disabled" />
      <span>自动 AI 写词</span>
      <em v-if="effectiveAuto" class="pa-tag">{{ summaryBadge }}</em>
    </label>

    <div v-if="!manualOnly" class="pa-gear-wrap">
      <button
        ref="gearBtnEl"
        type="button"
        class="pa-gear-btn"
        :class="{ on: settingsOpen }"
        :disabled="disabled"
        title="配置 AI 写词模型、语言与视频风格"
        aria-label="AI 写词设置"
        :aria-expanded="settingsOpen"
        @click="toggleSettings"
      >
        ⚙
      </button>
    </div>

    <Teleport to="body">
      <div
        v-if="settingsOpen"
        class="pa-pop-layer v2-theme"
        :class="{ mobile: popMobile }"
        @mousedown.stop
        @pointerdown.stop
        @click.stop
      >
        <div class="pa-pop-scrim" @click="settingsOpen = false" />
        <div
          ref="popEl"
          class="pa-pop"
          role="dialog"
          aria-modal="true"
          aria-label="AI 写词设置"
          :style="popMobile ? undefined : { left: `${popPos.left}px`, top: `${popPos.top}px` }"
        >
          <div v-if="popMobile" class="pa-sheet-handle" />
          <div class="pa-pop-head">
            <strong>AI 写词设置</strong>
            <button type="button" class="pa-pop-close" aria-label="关闭设置" @click="settingsOpen = false">×</button>
          </div>

          <label class="pa-pop-field">
            <span>写词模型</span>
            <select
              :value="sharedPromptAssistPrefs.providerId"
              @change="setProvider(Number(($event.target as HTMLSelectElement).value))"
            >
              <option :value="0">默认启用模型</option>
              <option v-for="m in models" :key="m.id" :value="m.id">{{ m.name }} · {{ m.model }}</option>
            </select>
          </label>

          <div class="pa-pop-field">
            <span>输出语言</span>
            <div class="pa-pills pa-pills-lang">
              <button
                v-for="lang in (['中文', 'English'] as PromptAssistLanguage[])"
                :key="lang"
                type="button"
                :class="{ on: sharedPromptAssistPrefs.language === lang }"
                @click="setLanguage(lang)"
              >
                {{ lang }}
              </button>
            </div>
          </div>

          <div v-if="isVideo" class="pa-pop-field">
            <span>视频提示词风格</span>
            <div class="pa-pills pa-pills-style">
              <button
                v-for="opt in VIDEO_STYLE_OPTIONS"
                :key="opt.value"
                type="button"
                :class="{ on: sharedPromptAssistPrefs.videoStyle === opt.value }"
                :title="opt.desc"
                @click="setVideoStyle(opt.value)"
              >
                {{ opt.short }}
              </button>
            </div>
          </div>

          <label class="pa-pop-check">
            <input
              type="checkbox"
              :checked="sharedPromptAssistPrefs.useImages"
              @change="setUseImages(($event.target as HTMLInputElement).checked)"
            />
            <span>有参考图时自动看图写词</span>
          </label>

          <button v-if="popMobile" type="button" class="pa-pop-done" @click="settingsOpen = false">
            完成
          </button>
        </div>
      </div>
    </Teleport>

    <button
      v-if="undo && String(modelValue || '') === undo.after"
      type="button"
      class="pa-btn"
      :disabled="disabled"
      @click="restoreUndo"
    >
      还原
    </button>

    <button
      type="button"
      class="pa-btn launch"
      :disabled="disabled || loading"
      @click="openDialog"
    >
      ✦ AI 写词
    </button>

    <Teleport to="body">
      <dialog
        ref="dialogEl"
        class="pa-dialog v2-theme"
        aria-label="AI 写词 / 扩写"
        @keydown.stop
        @pointerdown.stop
        @click.stop="onDialogClick"
        @cancel="busy && $event.preventDefault()"
      >
        <div class="pa-dialog-handle" />
        <header class="pa-dialog-head">
          <strong>✦ AI 提示词写词 / 扩写</strong>
          <button type="button" class="pa-dialog-close" :disabled="busy" @click="dialogEl?.close()">关闭</button>
        </header>

        <div class="pa-dialog-body">
          <fieldset :disabled="busy || loading">
          <div class="row">
            <select
              :value="sharedPromptAssistPrefs.providerId"
              aria-label="写词模型"
              @change="setProvider(Number(($event.target as HTMLSelectElement).value))"
            >
              <option :value="0" disabled>{{ loading ? '加载中…' : '选择写词模型' }}</option>
              <option v-for="m in models" :key="m.id" :value="m.id">{{ m.name }} · {{ m.model }}</option>
            </select>
            <select
              :value="sharedPromptAssistPrefs.language"
              aria-label="输出语言"
              @change="setLanguage(($event.target as HTMLSelectElement).value as PromptAssistLanguage)"
            >
              <option value="中文">中文</option>
              <option value="English">English</option>
            </select>
          </div>

          <div v-if="allowModePick" class="row">
            <label class="inline-lbl">
              <span>处理类型</span>
              <select v-model="customMode">
                <option v-for="opt in PROMPT_ASSIST_MODE_OPTIONS" :key="opt.value" :value="opt.value">
                  {{ opt.label }}
                </option>
              </select>
            </label>
          </div>

          <div v-if="isVideo" class="style-box">
            <div class="style-head">
              <span>视频提示词格式风格</span>
              <small>{{ VIDEO_STYLE_OPTIONS.find((s) => s.value === sharedPromptAssistPrefs.videoStyle)?.desc }}</small>
            </div>
            <div class="style-pills">
              <button
                v-for="opt in VIDEO_STYLE_OPTIONS"
                :key="opt.value"
                type="button"
                :class="{ on: sharedPromptAssistPrefs.videoStyle === opt.value }"
                @click="setVideoStyle(opt.value)"
              >
                {{ opt.label }}
              </button>
            </div>
          </div>

          <div v-if="windowMode && counts.length" class="plan">
            <label class="row">
              <span>H3 视频分窗 · {{ effectiveSeconds }} 秒</span>
              <select v-model.number="windows" aria-label="分窗段数">
                <option :value="0">自动 · 按草稿或时长</option>
                <option v-for="n in counts" :key="n" :value="n">
                  {{ n }} 段 · 每段约 {{ +(effectiveSeconds / n).toFixed(2) }} 秒
                </option>
              </select>
            </label>
            <small v-if="!windows">优先识别草稿中的 || 或窗口标记，未指定时建议 {{ recommended }} 段。</small>
            <small v-else>各段用 || 衔接，同一次视频生成。实际分窗取决于工作站模型与配方。</small>
          </div>

          <label v-if="normalizedImages.length" class="img-check">
            <input
              type="checkbox"
              :checked="sharedPromptAssistPrefs.useImages"
              @change="setUseImages(($event.target as HTMLInputElement).checked)"
            />
            <span>看图写词 · 使用参考图</span>
            <span v-for="(p, i) in normalizedImages" :key="p.id" class="img-chip">
              {{ p.role || `图 ${i + 1}` }} #{{ p.id }}
            </span>
          </label>

          <small class="hint">
            点击{{ withImages ? '看图写词' : '扩写' }}将把草稿{{ withImages ? '与上述参考图缩略图' : '' }}发送至所选 AI 模型（视频和音频不上传）。
          </small>

          <label class="field-blk">
            <span>创作要点 / 原提示词</span>
            <textarea
              v-model="draft"
              maxlength="10000"
              rows="4"
              :placeholder="withImages ? '可留空直接按参考图写词；也可补充动作、氛围、镜头或台词要求。' : '输入几句创作要点，例如：雨夜霓虹街头，镜头推进跟随女孩走进咖啡店。'"
            />
          </label>

          <button
            type="button"
            class="primary"
            :disabled="!models.length || (!withImages && !draft.trim())"
            @click="write"
          >
            {{ busy ? '撰写中…' : (result ? '重新' : '') + (withImages ? '看图写词' : '扩写提示词') }}
          </button>

          <div v-if="generated && windowMode && (expected > 1 || segments.length > 1)" class="row seg-row">
            <small>实际 {{ segments.length }} / 目标 {{ expected }} 段</small>
            <button
              v-for="(part, index) in segments.slice(0, 40)"
              :key="index"
              type="button"
              @click="selectSegment(index)"
            >
              第 {{ index + 1 }} 段 · {{ part.trim().length }} 字
            </button>
          </div>

          <label v-if="generated" class="field-blk">
            <span>写词结果 · 可直接编辑</span>
            <textarea ref="editorEl" v-model="result" rows="8" maxlength="10000" />
          </label>

          <small v-if="generated && invalidSegments" role="alert">
            请用 || 分成 {{ expected }} 个非空段，或调整段数后重新写词。
          </small>
          <small v-else-if="warning && generated === result" role="alert">{{ warning }}</small>

          <button
            v-if="result"
            type="button"
            class="primary"
            :disabled="disabled || invalidSegments || !result.trim()"
            @click="applyResult"
          >
            采用到提示词
          </button>
          </fieldset>

          <p v-if="error" class="err-msg" role="alert">{{ error }}</p>
        </div>
      </dialog>
    </Teleport>
  </div>
</template>

<style scoped>
.pa-bar {
  position: relative;
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 5px;
}
.pa-check {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 3px 8px;
  border-radius: 7px;
  border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft);
  color: var(--ws-text-muted);
  font-size: 11.5px;
  cursor: pointer;
  user-select: none;
}
.pa-check.on {
  color: var(--ws-primary);
  border-color: color-mix(in srgb, var(--ws-primary) 50%, var(--ws-border));
  background: color-mix(in srgb, var(--ws-primary) 12%, var(--ws-surface-soft));
}
.pa-check input {
  width: 14px;
  height: 14px;
  min-height: 0;
  padding: 0;
  margin: 0;
  flex-shrink: 0;
  border: 0;
  background: transparent;
  accent-color: var(--ws-primary);
  cursor: pointer;
}
.pa-tag {
  font-style: normal;
  font-size: 10px;
  font-weight: 700;
  padding: 1px 5px;
  border-radius: 999px;
  background: color-mix(in srgb, var(--ws-primary) 20%, transparent);
  color: var(--ws-primary);
}
.pa-gear-wrap {
  position: relative;
}
.pa-gear-btn,
.pa-btn {
  height: 26px;
  padding: 0 8px;
  border-radius: 7px;
  border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft);
  color: var(--ws-text-muted);
  font-size: 11.5px;
  cursor: pointer;
}
.pa-bar.compact .pa-check { padding: 2px 6px; font-size: 11px; }
.pa-bar.compact .pa-gear-btn,
.pa-bar.compact .pa-btn { height: 24px; padding: 0 6px; font-size: 11px; }
.pa-gear-btn.on,
.pa-gear-btn:hover {
  color: var(--ws-primary);
  border-color: color-mix(in srgb, var(--ws-primary) 45%, var(--ws-border));
}
.pa-btn.launch {
  color: var(--ws-primary);
  background: color-mix(in srgb, var(--ws-primary) 10%, var(--ws-surface));
  border-color: color-mix(in srgb, var(--ws-primary) 42%, var(--ws-border));
}
.pa-btn:disabled,
.pa-gear-btn:disabled {
  opacity: .5;
  cursor: default;
}

.pa-pop-layer {
  position: fixed;
  inset: 0;
  z-index: 10200;
}
.pa-pop-scrim {
  position: fixed;
  inset: 0;
  background: transparent;
}
.pa-pop-layer.mobile .pa-pop-scrim {
  background: rgba(1, 6, 15, .58);
  backdrop-filter: blur(4px);
}
.pa-pop {
  position: fixed;
  width: min(296px, calc(100vw - 16px));
  max-height: calc(100dvh - 16px);
  overflow-y: auto;
  overscroll-behavior: contain;
  padding: 12px;
  display: grid;
  gap: 11px;
  background: var(--ws-surface-strong);
  border: 1px solid var(--ws-border-strong);
  border-radius: 12px;
  box-shadow: 0 16px 42px rgba(0, 0, 0, .58);
  color: var(--ws-text);
  box-sizing: border-box;
}
.pa-sheet-handle {
  width: 40px;
  height: 4px;
  margin: 0 auto 2px;
  border-radius: 999px;
  background: var(--ws-border-strong);
}
.pa-pop-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 13px;
}
.pa-pop-close {
  width: 28px;
  height: 28px;
  display: grid;
  place-items: center;
  border: 1px solid var(--ws-border);
  border-radius: 8px;
  background: var(--ws-surface-soft);
  color: var(--ws-text-muted);
  font-size: 16px;
  line-height: 1;
  cursor: pointer;
}
.pa-pop-field {
  display: grid;
  gap: 6px;
  font-size: 12px;
  color: var(--ws-text-muted);
  min-width: 0;
}
.pa-pop-field select {
  width: 100%;
  max-width: 100%;
  min-width: 0;
  min-height: 34px;
  padding: 6px 10px;
  border-radius: 8px;
  border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft);
  color: var(--ws-text);
  font-size: 12.5px;
  text-overflow: ellipsis;
}
.pa-pills {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.pa-pills button {
  min-height: 28px;
  padding: 0 10px;
  border-radius: 7px;
  border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft);
  color: var(--ws-text-muted);
  font-size: 11.5px;
  cursor: pointer;
}
.pa-pills button.on {
  color: var(--ws-on-primary);
  background: var(--ws-primary);
  border-color: transparent;
  font-weight: 600;
}
.pa-pop-check {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12px;
  color: var(--ws-text);
  cursor: pointer;
}
.pa-pop-check input {
  width: 15px;
  height: 15px;
  min-height: 0;
  padding: 0;
  margin: 0;
  flex-shrink: 0;
  accent-color: var(--ws-primary);
}
.pa-pop-done {
  width: 100%;
  min-height: 42px;
  border: 0;
  border-radius: 10px;
  background: var(--ws-primary);
  color: var(--ws-on-primary);
  font-size: 14px;
  font-weight: 700;
  cursor: pointer;
}
.pa-pop-layer.mobile .pa-pop {
  inset: auto 0 0 0;
  left: 0 !important;
  top: auto !important;
  width: 100%;
  max-width: 100vw;
  max-height: 82dvh;
  padding: 10px 16px calc(18px + env(safe-area-inset-bottom, 0px));
  gap: 14px;
  border-left: 0;
  border-right: 0;
  border-bottom: 0;
  border-radius: 18px 18px 0 0;
  box-shadow: 0 -18px 44px rgba(0, 0, 0, .55);
}
.pa-pop-layer.mobile .pa-pop-head {
  font-size: 15px;
}
.pa-pop-layer.mobile .pa-pop-close {
  width: 34px;
  height: 34px;
  font-size: 18px;
}
.pa-pop-layer.mobile .pa-pop-field {
  font-size: 13px;
}
.pa-pop-layer.mobile .pa-pop-field select {
  min-height: 42px;
  font-size: 14px;
}
.pa-pop-layer.mobile .pa-pills-lang {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
}
.pa-pop-layer.mobile .pa-pills-style {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
}
.pa-pop-layer.mobile .pa-pills button {
  min-height: 38px;
  font-size: 13px;
}
.pa-pop-layer.mobile .pa-pop-check {
  min-height: 42px;
  padding: 8px 12px;
  border-radius: 10px;
  border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft);
  font-size: 13px;
}
.pa-pop-layer.mobile .pa-pop-check input {
  width: 18px;
  height: 18px;
}

/* Dialog Modal */
.pa-dialog {
  width: min(680px, calc(100vw - 24px));
  max-width: calc(100vw - 24px);
  max-height: 88dvh;
  background: var(--ws-surface);
  color: var(--ws-text);
  border: 1px solid var(--ws-border-strong);
  border-radius: 16px;
  padding: 0;
  font-size: 13.5px;
  box-sizing: border-box;
  overflow: hidden;
}
.pa-dialog[open] {
  display: flex;
  flex-direction: column;
}
.pa-dialog::backdrop { background: rgba(0, 0, 0, .62); backdrop-filter: blur(4px); }
.pa-dialog-handle {
  display: none;
  width: 40px;
  height: 4px;
  margin: 10px auto 0;
  border-radius: 999px;
  background: var(--ws-border-strong);
  flex-shrink: 0;
}
.pa-dialog-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 14px 18px;
  border-bottom: 1px solid var(--ws-border);
  flex-shrink: 0;
}
.pa-dialog-body {
  padding: 14px 18px 18px;
  overflow-y: auto;
  overscroll-behavior: contain;
  -webkit-overflow-scrolling: touch;
  flex: 1;
  min-height: 0;
}
.pa-dialog fieldset {
  display: grid;
  gap: 11px;
  padding: 0;
  margin: 0;
  min-width: 0;
  border: none;
}
.pa-dialog .row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  min-width: 0;
}
.pa-dialog select,
.pa-dialog textarea,
.pa-dialog button {
  border: 1px solid var(--ws-border);
  border-radius: 8px;
  padding: 7px 10px;
  color: var(--ws-text);
  background: var(--ws-surface-soft);
  font: inherit;
  min-width: 0;
  max-width: 100%;
  box-sizing: border-box;
}
.pa-dialog select {
  overflow: hidden;
  text-overflow: ellipsis;
}
.pa-dialog button { cursor: pointer; }
.pa-dialog button:disabled { opacity: .5; cursor: default; }
.pa-dialog .row > select:first-child { flex: 1 1 220px; }
.inline-lbl { display: flex; align-items: center; gap: 8px; flex: 1; min-width: 0; font-size: 12.5px; color: var(--ws-text-muted); }
.inline-lbl select { flex: 1; }
.style-box {
  padding: 10px;
  display: grid;
  gap: 8px;
  border-radius: 10px;
  background: var(--ws-bg-elevated);
  border: 1px solid var(--ws-border);
}
.style-head { display: grid; gap: 2px; }
.style-head span { font-size: 12px; font-weight: 600; }
.style-head small { font-size: 11px; color: var(--ws-text-muted); line-height: 1.45; }
.style-pills { display: flex; flex-wrap: wrap; gap: 6px; }
.style-pills button { font-size: 12px; padding: 5px 10px; }
.style-pills button.on {
  background: var(--ws-primary);
  color: var(--ws-on-primary);
  border-color: transparent;
  font-weight: 700;
}
.plan {
  padding: 10px;
  background: var(--ws-bg-elevated);
  border-radius: 9px;
  display: grid;
  gap: 5px;
}
.plan select { flex: 1; }
.img-check {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  font-size: 12px;
}
.img-check input {
  width: 15px;
  height: 15px;
  min-height: 0;
  padding: 0;
  margin: 0;
  flex-shrink: 0;
  accent-color: var(--ws-primary);
}
.img-chip {
  padding: 2px 7px;
  border-radius: 999px;
  font-size: 11px;
  background: var(--ws-selected);
  color: var(--ws-primary);
}
.field-blk { display: grid; gap: 6px; font-size: 12.5px; color: var(--ws-text-muted); min-width: 0; }
.pa-dialog textarea {
  display: block;
  width: 100%;
  box-sizing: border-box;
  line-height: 1.6;
  resize: vertical;
}
.pa-dialog .primary {
  background: var(--ws-primary);
  color: var(--ws-on-primary);
  border-color: transparent;
  font-weight: 700;
}
.hint, .plan small { color: var(--ws-text-muted); font-size: 11.5px; line-height: 1.5; }
.pa-dialog [role="alert"] { color: var(--ws-warning); font-size: 12px; }
.err-msg { margin: 8px 0 0; color: var(--ws-danger); font-size: 12.5px; }

@media (max-width: 767px) {
  .pa-bar:not(.compact) {
    gap: 6px;
  }
  .pa-bar:not(.compact) .pa-check {
    min-height: 32px;
    padding: 4px 10px;
    font-size: 12px;
  }
  .pa-bar:not(.compact) .pa-gear-btn,
  .pa-bar:not(.compact) .pa-btn {
    min-height: 32px;
    height: auto;
    padding: 4px 10px;
    font-size: 12px;
  }
  .pa-bar:not(.compact) .pa-gear-btn {
    min-width: 34px;
    padding: 4px 8px;
  }

  .pa-dialog {
    width: 100%;
    max-width: 100%;
    max-height: 92dvh;
    margin: auto 0 0 0;
    border-radius: 18px 18px 0 0;
    border-left: 0;
    border-right: 0;
    border-bottom: 0;
  }
  .pa-dialog-handle {
    display: block;
  }
  .pa-dialog-head {
    padding: 10px 14px 12px;
    font-size: 15px;
  }
  .pa-dialog-close {
    min-height: 34px;
    padding: 4px 12px;
    font-size: 13px;
  }
  .pa-dialog-body {
    padding: 12px 14px calc(20px + env(safe-area-inset-bottom, 0px));
  }
  .pa-dialog .row:not(.seg-row) {
    flex-direction: column;
    align-items: stretch;
  }
  .pa-dialog .row:not(.seg-row) > select,
  .pa-dialog .row:not(.seg-row) > select:first-child {
    flex: none;
    width: 100%;
    min-height: 40px;
    font-size: 14px;
  }
  .inline-lbl {
    flex-direction: column;
    align-items: stretch;
    gap: 5px;
  }
  .inline-lbl select {
    width: 100%;
    min-height: 40px;
    font-size: 14px;
  }
  .style-pills {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 7px;
  }
  .style-pills button {
    min-height: 38px;
    padding: 6px 8px;
    font-size: 12.5px;
    text-align: center;
  }
  .pa-dialog textarea {
    font-size: 16px;
  }
  .pa-dialog .primary {
    min-height: 44px;
    font-size: 14.5px;
  }
  .img-check {
    padding: 8px 10px;
    border-radius: 9px;
    background: var(--ws-bg-elevated);
    border: 1px solid var(--ws-border);
  }
  .img-check input {
    width: 18px;
    height: 18px;
  }
}
</style>
