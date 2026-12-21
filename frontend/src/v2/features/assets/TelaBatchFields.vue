<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { http } from '@/api/client'
import { resourceApi } from '@/api/modules'
import MaskEditor from '@/v2/components/MaskEditor.vue'
import V2Button from '@/v2/components/V2Button.vue'
import V2Field from '@/v2/components/V2Field.vue'
import MediaParameterField from '@/v2/features/generate/MediaParameterField.vue'
import PromptQuickPicker, { type PromptPickPayload } from '@/v2/features/generate/PromptQuickPicker.vue'
import PromptAssistBar from '@/v2/components/PromptAssistBar.vue'
import {
  TELA_MODES_META,
  type AssetMediaType,
  type TelaBatchOptions,
} from './assetTaskHelper'

interface Station {
  id: number
  name: string
}

const props = defineProps<{
  mode: string
  mediaType: AssetMediaType
  resourceIds: number[]
  modelValue: TelaBatchOptions
  disabled?: boolean
}>()

const emit = defineEmits<{
  'update:modelValue': [value: TelaBatchOptions]
  ready: [ready: boolean]
}>()

const apiConfig = { baseURL: '/api/v2' }
const stations = ref<Station[]>([])
const loras = ref<string[]>([])
const models = ref<string[]>([])
const loading = ref(false)
const statusMessage = ref('')
const capReady = ref(false)
const retryKey = ref(0)
const videoMaskKind = ref<'image' | 'video'>('image')
const maskEditorOpen = ref(false)

const meta = computed(() => TELA_MODES_META[props.mode])
const isImageOut = computed(() => meta.value?.kind === 'image')
const isSwap = computed(() => meta.value?.kind === 'swap')
const isInpaint = computed(() => props.mode === 'image_inpaint' || props.mode === 'video_inpaint')
const engine = computed(() => (props.mode === 'viggle_edit' ? 'viggle_edit' : props.modelValue.swap_engine || 'ref2va'))
const promptMediaType = computed<'image' | 'video'>(() => (isImageOut.value ? 'image' : 'video'))

const showCombineToggle = computed(() => {
  return (props.mode === 'ref_image' || props.mode === 'multiref') && props.resourceIds.length > 1
})

const showStartEndControls = computed(() => props.mode === 'start_end')

function patch(partial: Partial<TelaBatchOptions>) {
  emit('update:modelValue', { ...props.modelValue, ...partial })
}

async function loadStations() {
  loading.value = true
  try {
    const list = (await http.get<Station[]>('/tela/stations', apiConfig)).data || []
    stations.value = list
    if ((!props.modelValue.station || !list.some(s => s.id === props.modelValue.station)) && list.length) {
      patch({ station: list[0].id })
    }
    retryKey.value++
  } catch {
    stations.value = []
    statusMessage.value = '无法读取 Tela 工作站列表'
    capReady.value = false
    emit('ready', false)
    loading.value = false
  }
}

onMounted(() => {
  void loadStations()
})

watch(
  [() => props.modelValue.station, retryKey, engine, () => props.modelValue.lora, () => props.mode],
  async ([stationId], _, onCleanup) => {
    let active = true
    onCleanup(() => {
      active = false
    })
    emit('ready', false)
    capReady.value = false
    models.value = []
    loras.value = []
    if (!stationId || !stations.value.some(s => s.id === stationId)) {
      statusMessage.value = stations.value.length ? '请选择 Tela 工作站' : '暂无可用 Tela 工作站（请先在设置中配置并启用）'
      loading.value = false
      return
    }
    loading.value = true
    try {
      const { data } = await http.get('/tela/' + stationId + '/capabilities', apiConfig)
      if (!active) return
      const family = ['multiref', 'image_inpaint'].includes(props.mode)
        ? 'ref2va'
        : isImageOut.value
          ? 'image'
          : 'fl2va'
      loras.value = (data.loras || []).filter(
        (name: string) => !['fl2va', 'ref2va'].some(tag => tag !== family && name.toLowerCase().includes(tag)),
      )
      models.value = (data.models || []).filter((name: string) => {
        if (props.mode === 'image_inpaint') return /ref2va/i.test(name)
        if (isImageOut.value) return /image/i.test(name)
        if (/viggle|h3[-_]image/i.test(name)) return false
        return props.mode === 'multiref' ? /ref2va/i.test(name) : /fl2va/i.test(name)
      })
      const ready =
        props.mode === 'image_inpaint'
          ? Boolean(data.image) &&
            ((props.modelValue.lora || 'auto') !== 'auto' || Boolean(data.has_ref2va_lora)) &&
            models.value.length > 0
          : isImageOut.value
            ? Boolean(data.image)
            : isSwap.value
              ? Boolean(data[engine.value])
              : Boolean(data.ready)

      if (ready) {
        statusMessage.value = [data.gpu, '模型就绪'].filter(Boolean).join(' · ')
      } else if (props.mode === 'viggle_edit') {
        statusMessage.value = '请在 Tela 模型管家安装 Viggle Remake Edit 底座'
      } else if (props.mode === 'image_inpaint') {
        statusMessage.value = '需要 Ref2VA 底座与 Pika Ref2VA LoRA'
      } else {
        statusMessage.value = '工作站缺少当前模式的模型或接口'
      }
      capReady.value = Boolean(ready)
      emit('ready', Boolean(ready))
    } catch (event: any) {
      if (active) {
        statusMessage.value = event?.response?.data?.message || event?.response?.data?.detail || '无法连接 Tela 工作站'
        capReady.value = false
        emit('ready', false)
      }
    } finally {
      if (active) loading.value = false
    }
  },
)

function applyPrompt(payload: PromptPickPayload, append: boolean) {
  const text = payload.negative_content && !payload.content ? payload.negative_content : payload.content
  if (!text) return
  const cur = String(props.modelValue.prompt || '')
  patch({ prompt: append ? (cur ? cur + '\n' + text : text) : text })
}

function firstImageUrl() {
  return props.resourceIds[0] ? resourceApi.fileUrl(props.resourceIds[0]) : ''
}

function maskUrl() {
  return props.modelValue.maskResourceId ? resourceApi.fileUrl(props.modelValue.maskResourceId) : ''
}

async function onMaskSaved(blob: Blob) {
  maskEditorOpen.value = false
  try {
    const file = new File([blob], 'tela-mask.png', { type: 'image/png' })
    const saved = await resourceApi.upload(file, 'image', 'input')
    patch({ maskResourceId: saved.id })
  } catch {
    // Upload failures can be retried by opening mask editor again
  }
}
</script>

<template>
  <div class="tela-batch-fields">
    <div class="station-row">
      <V2Field label="Tela 工作站" required>
        <select
          :value="modelValue.station || 0"
          :disabled="disabled || loading"
          @change="patch({ station: Number(($event.target as HTMLSelectElement).value) || null, checkpoint: 'auto', lora: 'auto' })"
        >
          <option disabled :value="0">请选择工作站</option>
          <option v-for="s in stations" :key="s.id" :value="s.id">{{ s.name }}</option>
        </select>
      </V2Field>
      <div class="station-status">
        <span :class="{ ok: capReady, warn: !loading && !capReady }">
          {{ loading ? '检测工作站能力中…' : statusMessage }}
        </span>
        <V2Button variant="ghost" :disabled="disabled || loading" @click="loadStations">刷新</V2Button>
      </div>
    </div>

    <div v-if="meta?.guidance" class="tela-guidance">{{ meta.guidance }}</div>

    <!-- 合并/逐项批处理模式切换 -->
    <V2Field v-if="showCombineToggle" label="多选处理方式">
      <div class="mode-pills">
        <button
          type="button"
          :class="{ active: modelValue.combineMode === 'per_item' }"
          :disabled="disabled"
          @click="patch({ combineMode: 'per_item' })"
        >
          逐个分别生成（{{ resourceIds.length }} 个任务）
        </button>
        <button
          type="button"
          :class="{ active: modelValue.combineMode === 'combined' }"
          :disabled="disabled"
          @click="patch({ combineMode: 'combined' })"
        >
          合并为一次多参考（1 个任务）
        </button>
      </div>
    </V2Field>

    <!-- start_end 首尾帧专用搭配 -->
    <template v-if="showStartEndControls">
      <V2Field v-if="resourceIds.length >= 3" label="首尾帧配对方式">
        <div class="mode-pills">
          <button
            type="button"
            :class="{ active: modelValue.combineMode === 'pair_consecutive' }"
            :disabled="disabled"
            @click="patch({ combineMode: 'pair_consecutive' })"
          >
            相邻连续配对（{{ resourceIds.length - 1 }} 段）
          </button>
          <button
            type="button"
            :class="{ active: modelValue.combineMode === 'per_item' }"
            :disabled="disabled"
            @click="patch({ combineMode: 'per_item' })"
          >
            统一搭配固定尾帧（{{ resourceIds.length }} 段）
          </button>
        </div>
      </V2Field>

      <V2Field
        v-if="resourceIds.length === 1 || (resourceIds.length >= 3 && modelValue.combineMode === 'per_item')"
        :label="modelValue.reverse ? '搭配首帧图片' : '搭配尾帧图片'"
        required
        class="wide-field"
      >
        <MediaParameterField
          :model-value="modelValue.partnerImageId"
          media-type="image"
          :disabled="disabled"
          @update:model-value="patch({ partnerImageId: ($event as number | null) ?? null })"
        />
      </V2Field>

      <div class="inline-check">
        <label>
          <input
            type="checkbox"
            :checked="modelValue.reverse"
            :disabled="disabled"
            @change="patch({ reverse: ($event.target as HTMLInputElement).checked })"
          />
          <span>⇄ 交换首尾帧顺序</span>
        </label>
      </div>
    </template>

    <!-- image_inpaint 遮罩 + 可选参考图 -->
    <template v-if="mode === 'image_inpaint'">
      <V2Field label="黑白遮罩图（白色重绘，黑色保留）" required class="wide-field">
        <div class="mask-picker-wrap">
          <MediaParameterField
            :model-value="modelValue.maskResourceId"
            media-type="image"
            :disabled="disabled"
            @update:model-value="patch({ maskResourceId: ($event as number | null) ?? null })"
          />
          <V2Button
            v-if="mediaType === 'image' && resourceIds.length"
            variant="ghost"
            :disabled="disabled"
            @click="maskEditorOpen = true"
          >
            {{ modelValue.maskResourceId ? '在首图重新绘制遮罩' : '在原图上绘制遮罩' }}
          </V2Button>
        </div>
      </V2Field>
      <V2Field label="可选参考图（最多 9 张）" class="wide-field">
        <MediaParameterField
          :model-value="modelValue.extraImageIds"
          media-type="image"
          :multiple="true"
          :disabled="disabled"
          @update:model-value="patch({ extraImageIds: Array.isArray($event) ? $event : $event ? [$event] : [] })"
        />
      </V2Field>
    </template>

    <!-- video_inpaint 遮罩（图片或视频） -->
    <template v-if="mode === 'video_inpaint'">
      <V2Field label="遮罩素材类型">
        <div class="mode-pills">
          <button type="button" :class="{ active: videoMaskKind === 'image' }" :disabled="disabled" @click="videoMaskKind = 'image'">
            图片遮罩
          </button>
          <button type="button" :class="{ active: videoMaskKind === 'video' }" :disabled="disabled" @click="videoMaskKind = 'video'">
            视频遮罩
          </button>
        </div>
      </V2Field>
      <V2Field label="黑白遮罩素材（白色重绘，黑色保留）" required class="wide-field">
        <MediaParameterField
          :model-value="modelValue.maskResourceId"
          :media-type="videoMaskKind"
          :disabled="disabled"
          @update:model-value="patch({ maskResourceId: ($event as number | null) ?? null })"
        />
      </V2Field>
    </template>

    <!-- person_replace / viggle_edit 角色与参考图 -->
    <template v-if="isSwap">
      <V2Field label="目标角色图片（1 张）" required class="wide-field">
        <MediaParameterField
          :model-value="modelValue.partnerImageId"
          media-type="image"
          :disabled="disabled"
          @update:model-value="patch({ partnerImageId: ($event as number | null) ?? null })"
        />
      </V2Field>
      <V2Field label="额外参考图（可选，最多 6 张）" class="wide-field">
        <MediaParameterField
          :model-value="modelValue.extraImageIds"
          media-type="image"
          :multiple="true"
          :disabled="disabled"
          @update:model-value="patch({ extraImageIds: Array.isArray($event) ? $event.slice(0, 6) : $event ? [$event] : [] })"
        />
      </V2Field>
    </template>

    <!-- multiref 补充媒体 -->
    <template v-if="mode === 'multiref'">
      <V2Field label="附加参考图片（可选）" class="wide-field">
        <MediaParameterField
          :model-value="modelValue.extraImageIds"
          media-type="image"
          :multiple="true"
          :disabled="disabled"
          @update:model-value="patch({ extraImageIds: Array.isArray($event) ? $event : $event ? [$event] : [] })"
        />
      </V2Field>
      <V2Field v-if="mediaType === 'image'" label="附加参考视频（可选，多选请进视频多参考）" class="wide-field">
        <MediaParameterField
          :model-value="modelValue.extraVideoIds[0] || null"
          media-type="video"
          :disabled="disabled"
          @update:model-value="patch({ extraVideoIds: $event ? [Number($event)] : [] })"
        />
      </V2Field>
      <V2Field label="附加音频（可选，最多 1 段）" class="wide-field">
        <MediaParameterField
          :model-value="modelValue.audioResourceId"
          media-type="audio"
          :disabled="disabled"
          @update:model-value="patch({ audioResourceId: ($event as number | null) ?? null })"
        />
      </V2Field>
    </template>

    <!-- 提示词 -->
    <V2Field label="生成提示词" required class="wide-field">
      <div class="textarea-wrap">
        <textarea
          :value="modelValue.prompt"
          rows="4"
          :disabled="disabled"
          placeholder="描述生成的画面内容、动作、镜头、光影或编辑要求…"
          @input="patch({ prompt: ($event.target as HTMLTextAreaElement).value })"
        />
        <div class="textarea-actions">
          <PromptAssistBar
            :model-value="modelValue.prompt"
            execution-provider="tela"
            :mode="mode"
            :image-ids="mediaType === 'image' ? resourceIds.slice(0, 9) : [...(modelValue.partnerImageId ? [modelValue.partnerImageId] : []), ...(modelValue.extraImageIds || [])].slice(0, 9)"
            :videos-count="mediaType === 'video' ? resourceIds.length : 0"
            :audios-count="modelValue.audioResourceId ? 1 : 0"
            :seconds="modelValue.seconds"
            :aspect="modelValue.aspect"
            :facefix="modelValue.facefix"
            prompt-key="prompt"
            :disabled="disabled"
            @apply="patch({ prompt: $event })"
          />
          <PromptQuickPicker :media-type="promptMediaType" :disabled="disabled" @select="applyPrompt" />
        </div>
      </div>
    </V2Field>

    <!-- 核心参数 -->
    <div class="core-grid">
      <V2Field label="画幅">
        <select :value="modelValue.aspect" :disabled="disabled" @change="patch({ aspect: ($event.target as HTMLSelectElement).value as any })">
          <option value="16:9">16:9</option>
          <option value="9:16">9:16</option>
          <option value="1:1">1:1</option>
        </select>
      </V2Field>
      <V2Field label="像素">
        <select :value="modelValue.megapixels" :disabled="disabled" @change="patch({ megapixels: ($event.target as HTMLSelectElement).value })">
          <option v-for="mp in (isImageOut ? ['4mp', '8mp', '16mp'] : ['0.5', '0.7', '0.98', '1.5'])" :key="mp" :value="mp">
            {{ mp.replace('mp', '') }} MP
          </option>
        </select>
      </V2Field>
      <V2Field v-if="!isImageOut && !isSwap" label="时长（秒，1~30）">
        <input
          type="number"
          min="1"
          max="30"
          :value="modelValue.seconds"
          :disabled="disabled"
          @change="patch({ seconds: Math.min(30, Math.max(1, Number(($event.target as HTMLInputElement).value) || 15)) })"
        />
      </V2Field>
    </div>

    <!-- 角色替换 / Viggle 编辑参数 -->
    <div v-if="isSwap" class="core-grid">
      <V2Field v-if="mode === 'person_replace'" label="换人引擎">
        <select :value="modelValue.swap_engine" :disabled="disabled" @change="patch({ swap_engine: ($event.target as HTMLSelectElement).value as any })">
          <option value="ref2va">H3 Ref2VA</option>
          <option value="viggle_swap">Viggle Swap</option>
        </select>
      </V2Field>
      <V2Field label="视频片段范围">
        <select :value="modelValue.duration_mode" :disabled="disabled" @change="patch({ duration_mode: ($event.target as HTMLSelectElement).value as any })">
          <option value="preview_5s">预览 5 秒</option>
          <option value="full">完整视频</option>
        </select>
      </V2Field>
      <V2Field label="起始秒">
        <input
          type="number"
          min="0"
          max="3600"
          step="0.1"
          :value="modelValue.start_sec"
          :disabled="disabled"
          @change="patch({ start_sec: Math.max(0, Number(($event.target as HTMLInputElement).value) || 0) })"
        />
      </V2Field>
      <V2Field label="原主体描述">
        <input
          type="text"
          maxlength="1000"
          placeholder="要替换的原主体"
          :value="modelValue.target_desc"
          :disabled="disabled"
          @input="patch({ target_desc: ($event.target as HTMLInputElement).value })"
        />
      </V2Field>
      <V2Field label="新角色特征">
        <input
          type="text"
          maxlength="1000"
          placeholder="外貌、服装、发型特征"
          :value="modelValue.role_desc"
          :disabled="disabled"
          @input="patch({ role_desc: ($event.target as HTMLInputElement).value })"
        />
      </V2Field>
    </div>

    <!-- 局部重绘参数 -->
    <div v-if="isInpaint" class="core-grid">
      <V2Field :label="`重绘强度 ${modelValue.denoise.toFixed(2)}`">
        <input
          type="range"
          min="0.05"
          max="1"
          step="0.05"
          :value="modelValue.denoise"
          :disabled="disabled"
          @input="patch({ denoise: Number(($event.target as HTMLInputElement).value) })"
        />
      </V2Field>
      <V2Field label="遮罩扩张（px）">
        <input type="number" min="0" max="128" :value="modelValue.mask_grow" :disabled="disabled" @change="patch({ mask_grow: Number(($event.target as HTMLInputElement).value) || 0 })" />
      </V2Field>
      <V2Field label="边缘羽化（px）">
        <input type="number" min="0" max="128" :value="modelValue.mask_feather" :disabled="disabled" @change="patch({ mask_feather: Number(($event.target as HTMLInputElement).value) || 0 })" />
      </V2Field>
      <div class="inline-check wide-field">
        <label><input type="checkbox" :checked="modelValue.mask_invert" :disabled="disabled" @change="patch({ mask_invert: !modelValue.mask_invert })" /><span>反转遮罩</span></label>
        <label><input type="checkbox" :checked="modelValue.facefix" :disabled="disabled" @change="patch({ facefix: !modelValue.facefix })" /><span>局部高清修复</span></label>
      </div>
    </div>

    <!-- 模型与高级参数 -->
    <details class="advanced-box">
      <summary>高级参数 · 候选 {{ modelValue.candidates }} 份{{ isSwap ? '' : ' · 模型与 LoRA' }}</summary>
      <div class="core-grid">
        <V2Field v-if="!isSwap" label="底座模型">
          <select :value="modelValue.checkpoint" :disabled="disabled" @change="patch({ checkpoint: ($event.target as HTMLSelectElement).value })">
            <option value="auto">自动匹配</option>
            <option v-if="modelValue.checkpoint !== 'auto' && !models.includes(modelValue.checkpoint)" :value="modelValue.checkpoint" disabled>
              {{ modelValue.checkpoint }}（不可用）
            </option>
            <option v-for="m in models" :key="m" :value="m">{{ m }}</option>
          </select>
        </V2Field>
        <V2Field v-if="isImageOut" label="色彩匹配">
          <select :value="modelValue.color_match" :disabled="disabled" @change="patch({ color_match: ($event.target as HTMLSelectElement).value as any })">
            <option value="off">关闭</option>
            <option value="reinhard">Reinhard</option>
          </select>
        </V2Field>
        <V2Field label="随机种子（-1 随机）">
          <input type="number" min="-1" max="2147483647" :value="modelValue.seed" :disabled="disabled" @change="patch({ seed: Number(($event.target as HTMLInputElement).value) })" />
        </V2Field>
        <V2Field label="每项候选数量">
          <select :value="modelValue.candidates" :disabled="disabled" @change="patch({ candidates: Number(($event.target as HTMLSelectElement).value) })">
            <option v-for="n in 8" :key="n" :value="n">{{ n }} 份</option>
          </select>
        </V2Field>
        <template v-if="!isSwap">
          <V2Field label="LoRA">
            <select :value="modelValue.lora" :disabled="disabled" @change="patch({ lora: ($event.target as HTMLSelectElement).value, lora_strength: 1 })">
              <option value="auto">自动{{ ['multiref', 'image_inpaint'].includes(mode) ? ' · Pika Ref2VA ×1' : '' }}</option>
              <option value="none">关闭</option>
              <option v-for="name in loras" :key="name" :value="name">{{ name }}</option>
            </select>
          </V2Field>
          <V2Field v-if="!['auto', 'none'].includes(modelValue.lora)" label="LoRA 权重">
            <input type="number" min="-4" max="4" step="0.05" :value="modelValue.lora_strength" :disabled="disabled" @change="patch({ lora_strength: Number(($event.target as HTMLInputElement).value) })" />
          </V2Field>
        </template>
      </div>
    </details>

    <MaskEditor
      v-if="mode === 'image_inpaint' && mediaType === 'image' && resourceIds.length"
      :open="maskEditorOpen"
      :image-url="firstImageUrl()"
      :mask-url="maskUrl()"
      @save="onMaskSaved"
      @close="maskEditorOpen = false"
    />
  </div>
</template>

<style scoped>
.tela-batch-fields {
  grid-column: 1 / -1;
  display: grid;
  gap: 12px;
}
.station-row {
  display: grid;
  grid-template-columns: 1fr auto;
  align-items: end;
  gap: 10px;
}
.station-status {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12px;
  color: var(--v2-text-muted);
}
.station-status .ok {
  color: var(--ws-success);
}
.station-status .warn {
  color: var(--ws-warning, #f59e0b);
}
.tela-guidance {
  padding: 9px 12px;
  border-radius: 9px;
  background: color-mix(in srgb, var(--ws-primary) 10%, transparent);
  border: 1px solid color-mix(in srgb, var(--ws-primary) 28%, transparent);
  color: var(--v2-text-muted);
  font-size: 12px;
}
.mode-pills {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.mode-pills button {
  padding: 7px 12px;
  font-size: 12px;
  color: var(--v2-text);
  background: color-mix(in srgb, var(--ws-surface-soft) 8%, transparent);
  border: 1px solid var(--v2-border);
  border-radius: 8px;
  cursor: pointer;
}
.mode-pills button.active {
  background: color-mix(in srgb, var(--ws-selected) 22%, transparent);
  border-color: color-mix(in srgb, var(--ws-border) 55%, transparent);
  font-weight: 600;
}
.mask-picker-wrap {
  display: grid;
  gap: 8px;
}
.inline-check {
  display: flex;
  flex-wrap: wrap;
  gap: 14px;
  font-size: 12px;
  color: var(--v2-text);
}
.inline-check label {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  cursor: pointer;
}
.textarea-wrap {
  display: grid;
  gap: 6px;
}
.textarea-wrap textarea {
  box-sizing: border-box;
  width: 100%;
  resize: vertical;
}
.textarea-actions {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  flex-wrap: wrap;
  gap: 8px;
}
.core-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 10px;
}
.wide-field {
  grid-column: 1 / -1;
}
.advanced-box {
  padding: 10px 12px;
  border: 1px solid var(--v2-border);
  border-radius: 10px;
  background: color-mix(in srgb, var(--ws-surface-soft) 5%, transparent);
}
.advanced-box summary {
  cursor: pointer;
  font-size: 12px;
  font-weight: 600;
  color: var(--v2-primary);
}
.advanced-box .core-grid {
  margin-top: 10px;
}
@media (max-width: 700px) {
  .station-row,
  .core-grid {
    grid-template-columns: 1fr;
  }
  .textarea-actions {
    justify-content: flex-start;
  }
}
</style>
