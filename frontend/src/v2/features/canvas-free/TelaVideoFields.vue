<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useVueFlow } from '@vue-flow/core'
import { getTelaCapabilitiesCached, getTelaStationsCached } from './canvasNodeCache'

interface Options {
  mode?: 't2v' | 'i2v' | 'start_end' | 'multiref' | 't2i' | 'ref_image' | 'image_inpaint'
    | 'video_inpaint' | 'person_replace' | 'viggle_edit' | 'last_frame'
  candidates?: number
  lora?: string
  lora_strength?: number
  mask_invert?: boolean
  mask_feather?: number
  mask_grow?: number
  facefix?: boolean
  denoise?: number
  color_match?: string
  duration_mode?: string
  start_sec?: number
  swap_engine?: string
  role_desc?: string
  target_desc?: string
  reverse?: boolean
  station?: number
  checkpoint?: string
  seconds?: number
  seed?: number
  aspect?: string
  megapixels?: string
}
const props = defineProps<{ nodeId: string; options: Options; disabled: boolean }>()
const emit = defineEmits<{ change: [value: Options]; ready: [value: boolean] }>()
const { edges, findNode } = useVueFlow()
const mode = computed(() => props.options.mode || 'i2v')
const image = computed(() => ['t2i', 'ref_image', 'image_inpaint'].includes(mode.value))
const swap = computed(() => ['person_replace', 'viggle_edit'].includes(mode.value))
const inpaint = computed(() => mode.value.endsWith('_inpaint'))
const engine = computed(() => mode.value === 'viggle_edit' ? 'viggle_edit' : props.options.swap_engine || 'ref2va')
const ordered = computed(() => {
  const rank = ['image', 'video', 'audio']
  const wires = edges.value.filter(e => e.target === props.nodeId)
    .sort((a, b) => (Number(a.id) || Infinity) - (Number(b.id) || Infinity))
    .map(e => findNode(e.source)?.data?.canvas)
    .filter(n => n?.kind === 'content')
    .map(n => ({ id: n.payload.resource_id, type: String(n.payload.media_type || '') }))
  if (mode.value === 'multiref') wires.sort((a,b) => rank.indexOf(a.type) - rank.indexOf(b.type))
  if (swap.value) wires.sort((a,b) => Number(b.type === 'video') - Number(a.type === 'video'))
  if ((mode.value === 'start_end' || inpaint.value) && props.options.reverse && wires.length >= 2) {
    wires.unshift(...wires.splice(0,2).reverse())
  }
  const count: Record<string, number> = {}
  return wires.map((w, i) => {
    count[w.type] = (count[w.type] || 0) + 1
    const kind = ({image:'图', video:'视频', audio:'音频'} as Record<string,string>)[w.type] || '素材'
    const roles = swap.value ? ['驱动视频', '角色图'] : inpaint.value ? ['原素材', '遮罩']
      : mode.value === 'start_end' ? ['首帧','尾帧'] : mode.value === 'last_frame' ? ['尾帧'] : []
    const label = roles[i] || kind + count[w.type]
    return { ...w, label }
  })
})
const guidance = computed(() => ({
  t2i: '按提示词生成图片，无需连线。',
  ref_image: '连入 1 至 9 张参考图，按连线顺序使用。',
  image_inpaint: '依次连接原图、黑白遮罩和可选参考图。白色重绘，黑色保留。',
  video_inpaint: '先连接视频，再连接遮罩图或遮罩视频。白色重绘，黑色保留。',
  person_replace: '连入驱动视频和角色图。首张图为目标角色，可追加 6 张参考图。',
  viggle_edit: '连入视频和角色参考图，在提示词中说明编辑要求。',
  last_frame: '连入一张图片作为视频结束画面。',
  t2v: '只发送提示词，请勿连入素材。',
  i2v: '从左侧连入一张图片。',
  start_end: '按连线顺序接入两张图片，可交换首尾帧。',
  multiref: '至少连入一份素材，最多 9 图、16 视频、1 音频。单文件 ≤ 64 MiB。',
})[mode.value])
const stations = ref<{id: number; name: string}[]>([])
const loras = ref<string[]>([])
const models = ref<string[]>([])
const message = ref('')
const loading = ref(false)
const retry = ref(0)
const forceReload = ref(false)

function patch(changes: Options) {
  emit('change', { ...props.options, ...changes })
}
function value(event: Event) {
  return (event.target as HTMLInputElement).value
}
async function load(force = false) {
  loading.value = true
  forceReload.value = force
  try {
    stations.value = await getTelaStationsCached(force)
    if (!props.options.station && stations.value.length === 1 && !props.disabled) {
      patch({ station: stations.value[0].id })
    }
    retry.value++
  } catch {
    message.value = '无法读取工作站列表'
    loading.value = false
  }
}
onMounted(() => void load(false))
watch([() => props.options.station, retry, engine, () => props.options.lora], async ([station], _, cleanup) => {
  let current = true
  cleanup(() => { current = false })
  emit('ready', false)
  models.value = []
  if (!station || !stations.value.some(s => s.id === station)) {
    message.value = stations.value.length ? '请选择工作站' : '请管理员先启用 Tela 工作站'
    loading.value = false
    return
  }
  loading.value = true
  try {
    const force = forceReload.value
    forceReload.value = false
    const data = await getTelaCapabilitiesCached(station, force)
    if (!current) return
    const family = ['multiref','image_inpaint'].includes(mode.value) ? 'ref2va' : image.value ? 'image' : 'fl2va'
    loras.value = (data.loras || []).filter((s: string) =>
      !['fl2va','ref2va'].some(tag => tag !== family && s.toLowerCase().includes(tag)))
    models.value = data.models.filter((s: string) => {
      if (mode.value === 'image_inpaint') return /ref2va/i.test(s)
      if (image.value) return /image/i.test(s)
      if (/viggle|h3[-_]image/i.test(s)) return false
      return mode.value === 'multiref' ? /ref2va/i.test(s) : /fl2va/i.test(s)
    })
    const ready = mode.value === 'image_inpaint' ? data.image && ((props.options.lora || 'auto') !== 'auto' || data.has_ref2va_lora) && models.value.length > 0
      : image.value ? data.image : swap.value ? data[engine.value] : data.ready
    message.value = ready ? [data.gpu, '模型就绪'].filter(Boolean).join(' · ') : '工作站缺少当前模式的模型或接口'
    if (!ready && mode.value === 'viggle_edit') message.value = '请在 Tela 模型管家安装 Viggle Remake Edit 底座'
    if (!ready && mode.value === 'image_inpaint') message.value = '需要 Ref2VA 底座与 Pika Ref2VA LoRA'
    emit('ready', !!ready)
  } catch (e: any) {
    if (current) message.value = e.response?.data?.message || '无法连接工作站'
  } finally {
    if (current) loading.value = false
  }
})
</script>

<template>
  <fieldset class="tela-fields nodrag" :disabled="disabled" @mousedown.stop @keydown.stop>
    <label>工作站
      <select :value="options.station || 0" @change="patch({station:Number(value($event)),checkpoint:'auto',lora:'auto'})">
        <option disabled :value="0">选择工作站</option>
        <option v-for="s in stations" :key="s.id" :value="s.id">{{ s.name }}</option>
      </select>
    </label>
    <div class="hint" role="status">{{ loading ? '检测中…' : message }} <button type="button" :disabled="loading" @click.stop="load(true)">刷新</button></div>
    <div class="row" :class="{pair:image || swap}">
      <label>画幅<select :value="options.aspect || (image ? '16:9' : '9:16')" @change="patch({aspect:value($event)})"><option>16:9</option><option>9:16</option><option>1:1</option></select></label>
      <label>像素<select :value="options.megapixels || (image ? '4mp' : '0.98')" @change="patch({megapixels:value($event)})"><option v-for="mp in (image ? ['4mp','8mp','16mp'] : ['0.5','0.7','0.98','1.5'])" :key="mp" :value="mp">{{ mp.replace('mp','') }} MP</option></select></label>
      <label v-if="!image && !swap">秒数<input type="number" min="1" max="30" :value="options.seconds ?? 15" @change="patch({seconds:Number(value($event))})" /></label>
    </div>
    <details>
      <summary>参数设置 · {{ options.candidates ?? 1 }} 份{{ swap ? ' · 换人' : inpaint ? ' · 重绘与 LoRA' : ' · 模型与 LoRA' }}</summary>
    <label v-if="mode === 'person_replace'">换人引擎
      <select :value="engine" @change="patch({swap_engine:value($event)})">
        <option value="ref2va">H3 Ref2VA</option><option value="viggle_swap">Viggle Swap</option>
      </select>
    </label>
    <template v-if="swap">
      <label>片段<select :value="options.duration_mode || 'preview_5s'" @change="patch({duration_mode:value($event)})">
        <option value="preview_5s">预览 5 秒</option><option value="full">完整视频</option>
      </select></label>
      <label>起始秒<input type="number" min="0" max="3600" step="0.1" :value="options.start_sec ?? 0" @change="patch({start_sec:Number(value($event))})" /></label>
      <label>原主体<input :value="options.target_desc" maxlength="1000" placeholder="要替换的主体" @input="patch({target_desc:value($event)})" /></label>
      <label>新角色<input :value="options.role_desc" maxlength="1000" placeholder="外貌、服装特征" @input="patch({role_desc:value($event)})" /></label>
    </template>
    <label v-else>模型
      <select :value="options.checkpoint || 'auto'" @change="patch({ checkpoint:value($event) })">
        <option value="auto">自动匹配</option>
        <option v-if="options.checkpoint && options.checkpoint !== 'auto' && !models.includes(options.checkpoint)" :value="options.checkpoint" disabled>已选模型不可用</option>
        <option v-for="model in models" :key="model">{{ model }}</option>
      </select>
    </label>
    <template v-if="inpaint">
      <label>重绘强度 {{ options.denoise ?? 0.75 }}<input type="range" min="0.05" max="1" step="0.05" :value="options.denoise ?? 0.75" @input="patch({denoise:Number(value($event))})" /></label>
      <label>遮罩扩张 px<input type="number" min="0" max="128" :value="options.mask_grow ?? 0" @change="patch({mask_grow:Number(value($event))})" /></label>
      <label>边缘羽化 px<input type="number" min="0" max="128" :value="options.mask_feather ?? 0" @change="patch({mask_feather:Number(value($event))})" /></label>
      <div class="refs">
        <label><input type="checkbox" :checked="options.mask_invert" @change="patch({mask_invert:!options.mask_invert})" />反转遮罩</label>
        <label><input type="checkbox" :checked="options.facefix" @change="patch({facefix:!options.facefix})" />局部高清修复</label>
      </div>
    </template>
    <label v-if="image && mode !== 't2i'">色彩匹配<select :value="options.color_match || 'off'" @change="patch({color_match:value($event)})">
      <option value="off">关闭</option><option value="reinhard">Reinhard</option></select></label>
    <label>种子<input type="number" min="-1" max="2147483647" title="-1 表示随机" :value="options.seed ?? -1" @change="patch({seed:Number(value($event))})" /></label>

      <label>候选数量<select :value="options.candidates ?? 1" @change="patch({candidates:Number(value($event))})">
        <option v-for="n in 8" :key="n">{{ n }}</option>
      </select></label>
      <small>各候选独立排队，固定种子逐个递增。节点状态跟随最后一项，可在任务管理查看每一项。</small>
      <template v-if="!swap">
        <label>LoRA<select :value="options.lora || 'auto'" @change="patch({lora:value($event),lora_strength:1})">
          <option value="auto">自动{{ ['multiref','image_inpaint'].includes(mode) ? ' · Pika Ref2VA ×1' : '' }}</option>
          <option value="none">关闭</option>
          <option v-for="name in loras" :key="name">{{ name }}</option>
        </select></label>
        <label v-if="options.lora && !['auto','none'].includes(options.lora)">权重
          <input type="number" min="-4" max="4" step="0.05" :value="options.lora_strength ?? 1" @change="patch({lora_strength:Number(value($event))})" />
        </label>
      </template>
    </details>
    <small>{{ guidance }}</small>
    <div v-if="ordered.length" class="refs">
      <span v-for="(item,i) in ordered" :key="i">{{ item.label }} #{{ item.id }}</span>
      <button v-if="(mode === 'image_inpaint' || (mode === 'video_inpaint' && ordered[1]?.type === 'video')) && ordered.length >= 2"
        type="button" @click.stop="patch({reverse:!options.reverse})">⇄ 交换底板与遮罩</button>
      <button v-if="mode === 'start_end' && ordered.length === 2" type="button"
        @click.stop="patch({reverse:!options.reverse})">⇄ 交换首尾</button>
    </div>
  </fieldset>
</template>

<style scoped>
details { min-width:0; padding:6px; border:1px solid var(--v2-border); border-radius:6px }
summary { cursor:pointer; color:var(--ws-primary); font-weight:600; padding:3px }
details label { margin-top:6px }
.tela-fields { border:0; padding:0; margin:10px; min-width:0; display:grid; grid-template-columns:minmax(0,1fr); gap:8px; font-size:12px }
label,.hint { display:flex; gap:6px; align-items:center; min-width:0; justify-content:space-between }
select,input { min-width:0; flex:1; width:0; border:1px solid var(--v2-border); border-radius:6px; background:var(--v2-surface-soft); color:inherit; padding:6px }
.row { display:grid; grid-template-columns: minmax(0,1fr) minmax(0,1.15fr) minmax(0,.8fr); gap:6px }
.row.pair { grid-template-columns:1fr 1fr }
input[type=checkbox] { width:auto; flex:none }
.row label { display:grid; grid-template-columns:minmax(0,1fr) }
.row select,.row input { width:100%; box-sizing:border-box }
small,.hint { color:var(--v2-text-muted); line-height:1.5 }
.refs { display:flex; flex-wrap:wrap; gap:5px }
.refs span { border:1px solid var(--v2-border); padding:3px 6px; border-radius:5px }
button { border:0; background:transparent; color:var(--v2-text); cursor:pointer; white-space:nowrap }
@container (max-width:280px) { .row,.row.pair { grid-template-columns:minmax(0,1fr) } .row label { display:flex } .row input,.row select { width:0 } }
</style>
