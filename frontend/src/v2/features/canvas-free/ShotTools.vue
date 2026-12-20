<script setup lang="ts">
import { inject, nextTick, onBeforeUnmount, ref } from 'vue'
import { http } from '@/api/client'
import { resourceApi } from '@/api/modules'
import { CANVAS_API_KEY } from './context'
import { fetchAuthenticatedBlob } from './canvasResourceCache'

const props = defineProps<{ nodeId: string; resourceId: number; video: boolean }>()
const api = inject(CANVAS_API_KEY)!
const dialog = ref<HTMLDialogElement>()
const surface = ref<HTMLCanvasElement>()
const videoEl = ref<HTMLVideoElement>()
const duration = ref(0)
const tracking = ref(false)
const url = ref('')
const busy = ref(false)
const error = ref('')
const mask = ref(false)
const brush = ref(4)
const erase = ref(false)
const prompt = ref('')
const models = ref<{id:number; name:string; model:string}[]>([])
const provider = ref(0)
const config = { baseURL: '/api/v2', timeout: 150000 }
const abort = new AbortController()
type Stroke = { erase: boolean; width: number; points: [number,number][] }
let strokes: Stroke[] = []
let pointer: number | undefined
const drawn = ref(false)

function reset() {
  URL.revokeObjectURL(url.value)
  url.value = ''
  strokes = []
  drawn.value = false
  pointer = undefined
  duration.value = 0
  tracking.value = false
}
onBeforeUnmount(() => { abort.abort(); reset() })

async function run(action: () => Promise<void>) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try { await action() }
  catch (e: any) { error.value = e.response?.data?.message || e.response?.data?.detail || e.message || '操作失败' }
  finally { busy.value = false }
}

function open(paint: boolean) {
  run(async () => {
    mask.value = paint
    prompt.value = ''
    provider.value = 0
    models.value = []
    await nextTick()
    reset()
    erase.value = false
    dialog.value?.showModal()
    if (paint) {
      const blob = await fetchAuthenticatedBlob(resourceApi.fileUrl(props.resourceId), abort.signal)
      if (!abort.signal.aborted) url.value = URL.createObjectURL(blob)
    } else {
      models.value = (await http.get('/tela/vision/models', config)).data
      if (!models.value.length) error.value = '请先在 AI 服务商设置中启用视觉模型'
    }
  })
}
function ready(event: Event) {
  const el = event.target as HTMLImageElement | HTMLVideoElement
  const canvas = surface.value!
  canvas.width = 'videoWidth' in el ? el.videoWidth : el.naturalWidth
  canvas.height = 'videoHeight' in el ? el.videoHeight : el.naturalHeight
  if ('duration' in el) duration.value = el.duration
}
function paint(s: Stroke, start = 0) {
  const ctx = surface.value!.getContext('2d')!
  ctx.globalCompositeOperation = s.erase ? 'destination-out' : 'source-over'
  ctx.strokeStyle = 'white'
  ctx.lineWidth = s.width
  ctx.lineCap = ctx.lineJoin = 'round'
  ctx.beginPath()
  ctx.moveTo(...s.points[start])
  for (let i = start; i < s.points.length; i++) ctx.lineTo(...s.points[i])
  ctx.stroke()
}
function draw(e: PointerEvent) {
  const canvas = surface.value!
  const box = canvas.getBoundingClientRect()
  if (e.type === 'pointerdown' && pointer == null && e.button === 0) {
    canvas.setPointerCapture(e.pointerId)
    pointer = e.pointerId
    strokes.push({ erase: erase.value, width: Math.min(canvas.width, canvas.height) * brush.value / 100, points: [] })
    drawn.value = true
  }
  if (pointer !== e.pointerId) return
  const s = strokes[strokes.length - 1]
  s.points.push([(e.clientX-box.left)*canvas.width/box.width, (e.clientY-box.top)*canvas.height/box.height])
  paint(s, Math.max(0, s.points.length-2))
}
function undo(all = false) {
  pointer = undefined
  if (all) strokes = []
  else strokes.pop()
  const c = surface.value!
  c.getContext('2d')!.clearRect(0,0,c.width,c.height)
  strokes.forEach(s => paint(s))
  drawn.value = !!strokes.length
}
function describe() {
  run(async () => {
    const { data } = await http.post('/tela/vision/describe', {
      resource_id: props.resourceId, provider_id: provider.value,
    }, config)
    prompt.value = data.prompt
  })
}
function create(continuation = false) {
  run(async () => {
    let maskId: number | undefined
    if (!continuation && mask.value) {
      const c = surface.value!
      const out = document.createElement('canvas')
      out.width = c.width
      out.height = c.height
      const ctx = out.getContext('2d')!
      ctx.fillStyle = 'black'
      ctx.fillRect(0,0,out.width,out.height)
      ctx.drawImage(c,0,0)
      const blob = await new Promise<Blob | null>(resolve => out.toBlob(resolve, 'image/png'))
      if (!blob) throw Error('遮罩导出失败')
      const file = new File([blob], 'mask-' + props.resourceId + '.png', {type:'image/png'})
      maskId = (await resourceApi.upload(file, 'image', 'input')).id
      if (tracking.value && props.video) {
        const { data } = await http.post('/tela/mask/track', {
          video_id: props.resourceId, mask_id: maskId, time: videoEl.value?.currentTime || 0,
        }, { ...config, timeout: 180000 })
        maskId = data.id
      }
    }
    if (abort.signal.aborted) return
    if (!await api.composeShot(props.nodeId, continuation ? '' : prompt.value, maskId, continuation, tracking.value))
      throw Error('创建失败，请检查画布和素材状态')
    dialog.value?.close()
  })
}
</script>

<template>
  <div class="tools nodrag nopan" @mousedown.stop @click.stop>
    <button :disabled="busy" @click="open(true)">画遮罩</button>
    <button :disabled="busy" @click="open(false)">AI 写词</button>
    <button v-if="video" :disabled="busy" title="截取尾帧，连接新的图生视频节点" @click="create(true)">尾帧续镜</button>
    <small v-if="error && !dialog?.open">{{ error }}</small>
  </div>
  <Teleport to="body">
    <dialog ref="dialog" class="shot nodrag nopan nowheel" @close="reset" @cancel="busy && $event.preventDefault()" @keydown.stop @pointerdown.stop @click.stop>
      <header><strong>{{ mask ? '绘制遮罩' : 'AI 看片写词' }}</strong><button :disabled="busy" @click="dialog?.close()">关闭</button></header>
      <fieldset :disabled="busy">
        <template v-if="mask">
          <small>白色区域重绘，其他区域保留。{{ video && !tracking ? '所有视频帧共用同一张遮罩。' : '' }}</small>
          <label v-if="video"><input v-model="tracking" type="checkbox" :disabled="!duration || duration > 30" />跟踪目标平移 · 最长 30 秒</label>
          <small v-if="tracking">先选参考帧，再涂抹单个目标。遮挡、变形或快速移动时可能偏移，请检查生成的遮罩视频后再重绘。</small>
          <div v-if="url" class="stage">
            <video v-if="video" ref="videoEl" muted playsinline preload="auto" :src="url" @loadeddata="ready" @error="error='视频解码失败'" />
            <img v-else :src="url" alt="原图" @load="ready" @error="error='图片解码失败'" />
            <canvas ref="surface" @pointerdown="draw" @pointermove="draw" @lostpointercapture="pointer=undefined" />
          </div>
          <label v-if="duration">预览帧<input type="range" min="0" :disabled="tracking && drawn" :max="duration" step="0.04" value="0"
            @input="videoEl && (videoEl.currentTime=Number(($event.target as HTMLInputElement).value))" /></label>
          <div class="tools">
            <button :aria-pressed="!erase" @click="erase=false">画笔</button>
            <button :aria-pressed="erase" @click="erase=true">橡皮</button>
            <label>大小<input v-model.number="brush" type="range" min="0.5" max="30" step="0.5" />{{ brush }}%</label>
            <button @click="undo()">撤销</button><button @click="undo(true)">清空</button>
          </div>
        </template>
        <template v-else>
          <small>点击发送会将{{ video ? '最多四帧画面' : '一张缩略图' }}发往所选 AI 服务商，可能产生费用。</small>
          <select v-model="provider"><option disabled :value="0">选择支持图片输入的模型</option>
            <option v-for="m in models" :key="m.id" :value="m.id">{{ m.name }} · {{ m.model }}</option>
          </select>
          <button :disabled="!provider" @click="describe">发送画面并写词</button>
        </template>
        <textarea v-model="prompt" rows="3" maxlength="10000" placeholder="填写或修改提示词" />
        <button class="primary" :disabled="mask ? !drawn : !prompt.trim()" @click="create()">
          {{ mask ? '保存遮罩并连接重绘节点' : video ? '创建文生视频节点' : '连接图生视频节点' }}
        </button>
      </fieldset>
      <p role="status">{{ busy ? '处理中…' : error }}</p>
    </dialog>
  </Teleport>
</template>

<style scoped>
.tools,header,label { display:flex; align-items:center; flex-wrap:wrap; gap:6px }
header { justify-content:space-between; margin-bottom:12px }
.tools { padding:4px; font-size:12px }
.shot { width:min(760px,90vw); border:1px solid var(--v2-border); border-radius:14px; background:var(--v2-surface,#202330); color:var(--v2-text,#eee); padding:18px }
.shot::backdrop { background:#0009 }
fieldset { display:grid; min-width:0; gap:10px; margin:0; padding:0; border:none }
button,textarea,select { font:inherit; color:inherit; border-radius:6px; border:1px solid var(--v2-border); background:var(--v2-surface-soft,#343847); padding:5px 9px; min-width:0 }
button { cursor:pointer }
button:disabled { opacity:.55 }
.primary,button[aria-pressed=true] { background:#4859c5; color:white }
.stage { position:relative; width:fit-content; margin:auto; max-width:100%; background:#111 }
img,video { display:block; max-width:100%; max-height:48vh }
canvas { position:absolute; inset:0; width:100%; height:100%; opacity:.7; touch-action:none; cursor:crosshair; filter:drop-shadow(0 0 2px #8a38ff) }
input[type=range] { flex:1 }
p { font-size:13px; margin:6px 0 0 }
</style>
