<script setup lang="ts">
import { computed, inject, ref, watch } from 'vue'
import { useVueFlow } from '@vue-flow/core'
import { CANVAS_API_KEY } from './context'
import { getGridThumbObjectUrlCached } from './canvasResourceCache'
import { assetKindLabel } from './global-assets/useGlobalAssetStore'
import VideoCompareDialog from './VideoCompareDialog.vue'

const props = defineProps<{ nodeId:string; payload:Record<string,any>; promptKey:string; canRun:boolean }>()
const api = inject(CANVAS_API_KEY)!
const { edges, findNode, nodes } = useVueFlow()
const dialog = ref<HTMLDialogElement>()
const tab = ref<'review'|'shots'>()
const thumbs = ref<Record<number,string>>({})
const pair = ref<number[]>([])
const compare = ref<number[]>([])
const shared = ref('')
const script = ref('')
const busy = ref(false)
const error = ref('')
const locked = computed(() => props.payload.take_locked === true)
const selected = computed(() => Number(props.payload.selected_take))
const outputs = computed(() => edges.value.filter(e => e.source === props.nodeId)
  .map(e => ({ node: e.target, data: findNode(e.target)?.data?.canvas?.payload }))
  .filter(t => t.data?.source === 'run_output' && ['image','video'].includes(t.data.media_type))
  .sort((a,b) => b.data.run_task_id - a.data.run_task_id))
const inputs = computed(() => edges.value.filter(e => e.target === props.nodeId)
  .map(e => findNode(e.source)?.data?.canvas?.payload).filter(Boolean))
const chosen = computed(() => outputs.value.find(t => t.data.resource_id === selected.value))
const sequence = computed(() => {
  const group = props.payload.shot_group
  const shots = nodes.value.filter(n => n.type === 'generator' && (group
    ? n.data?.canvas?.payload.shot_group === group : n.id === props.nodeId))
    .sort((a,b) => a.data.canvas.payload.shot_number - b.data.canvas.payload.shot_number)
  return shots.map(n => {
    const payload = n.data.canvas.payload
    const refs = edges.value.filter(e => e.target === n.id).map(e => findNode(e.source)?.data?.canvas?.payload)
      .filter(p => p?.media_type === 'image' && !p.mask_source_id)
    const take = edges.value.filter(e => e.source === n.id).map(e => findNode(e.target)).find(out =>
      out?.data?.canvas?.payload.source === 'run_output' &&
      out.data.canvas.payload.resource_id === payload.selected_take &&
      ['image','video'].includes(out.data.canvas.payload.media_type))
    return { number: payload.shot_number || 1, take: take?.id, locked: payload.take_locked,
      signature: refs.map(p => [p.global_asset_kind, p.global_asset_id, p.global_asset_variant_id, p.resource_id].join('/')).join('|'),
      count: refs.length }
  })
})
const orderedTakes = computed(() => sequence.value.flatMap(s => s.take ? [s.take] : []))
const prompts = computed(() => script.value.split(/\r?\n/).map(s => s.trim()).filter(Boolean)
  .map(line => [shared.value.trim(),line].filter(Boolean).join('\n')))
const total = computed(() => prompts.value.length * (props.payload.execution_provider === 'tela' ? props.payload.tela?.candidates || 1 : 1))
const valid = computed(() => prompts.value.length > 0 && prompts.value.length <= 12 && prompts.value.every(p => p.length <= 10000))
watch(() => tab.value === 'review' ? outputs.value.map(t => t.data.resource_id) : [], ids => {
  for (const id of ids) if (!thumbs.value[id]) {
    getGridThumbObjectUrlCached(id).then(url => { thumbs.value[id] = url }).catch(() => {})
  }
})
function open(which: 'review'|'shots') {
  error.value = ''
  pair.value = []
  tab.value = which
  dialog.value?.showModal()
}
function pick(id: number) {
  if (!locked.value) api.updatePayload(props.nodeId, { selected_take: id })
}
async function apply(action: () => Promise<boolean>) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    if (await action()) dialog.value?.close()
    else error.value = '未能创建节点，请检查画布状态'
  } catch { error.value = '操作失败，请检查素材和画布状态' }
  finally { busy.value = false }
}
function follow() {
  const take = chosen.value
  if (take) apply(() => api.composeShot(take.node, '', undefined, take.data.media_type === 'video'))
}
function create(submit: boolean) {
  if (!valid.value || !props.canRun) return
  apply(() => api.createShots(props.nodeId, prompts.value, props.promptKey, submit))
}
</script>

<template>
  <div class="actions nodrag take-buttons" @mousedown.stop @click.stop>
    <button @click="open('review')">{{ locked ? '已锁定' : '选片' }} {{ selected ? '#' + selected : outputs.length }}</button>
    <button @click="open('shots')">批量分镜</button>
  </div>
  <Teleport to="body">
    <dialog ref="dialog" class="takes" @keydown.stop @click.stop @pointerdown.stop @close="tab=undefined" @cancel="busy && $event.preventDefault()">
      <header><strong>{{ tab === 'review' ? '候选与选片' : '批量分镜' }}</strong>
        <button :disabled="busy" @click="dialog?.close()">关闭</button></header>
      <template v-if="tab === 'review'">
        <p v-if="!outputs.length">本节点还没有连线的图片或视频产物。</p>
        <div class="grid">
          <article v-for="t in outputs" :key="t.node" :class="{chosen:t.data.resource_id === selected}">
            <button class="preview" :disabled="locked" @click="pick(t.data.resource_id)">
              <img v-if="thumbs[t.data.resource_id]" :src="thumbs[t.data.resource_id]" alt="候选预览" />
              {{ t.data.resource_id === selected ? '✓ 已选' : t.data.title }} · #{{ t.data.resource_id }}
            </button>
            <label v-if="t.data.media_type === 'video'"><input v-model="pair" type="checkbox" :value="t.data.resource_id"
              :disabled="pair.length >= 2 && !pair.includes(t.data.resource_id)" /> 同步对比</label>
          </article>
        </div>
        <section v-if="payload.shot_group" class="sequence">
          <strong>分镜检查 · 已选 {{ orderedTakes.length }} / {{ sequence.length }}</strong>
          <p v-for="s in sequence" :key="s.number">
            第 {{ s.number }} 镜 · {{ s.take ? s.locked ? '已锁定' : '已选' : '待选片' }}
            · {{ s.signature !== sequence[0]?.signature ? '参考素材或顺序与首镜不同' : s.count ? s.count + ' 张参考图与首镜一致' : '无参考图' }}
          </p>
          <small>核对输入图片和角色、场景、道具版本。画面中的实际造型请通过预览确认。</small>
        </section>
        <p>锁定后禁止更改选片及重新运行原生成节点。仍可从选片新建下一镜。</p>
        <div class="actions">
          <button v-if="pair.length" :disabled="pair.length !== 2" @click="compare=[...pair]">对比视频 {{ pair.length }}/2</button>
          <button :disabled="!locked && !chosen" @click="api.updatePayload(nodeId,{take_locked:!locked})">{{ locked ? '解锁' : '锁定选片' }}</button>
          <button :disabled="busy || !orderedTakes.length || orderedTakes.length !== sequence.length"
            @click="apply(() => api.appendTakes(orderedTakes))">{{ payload.shot_group ? '整组按镜号追加至时间轴' : '追加至时间轴' }}</button>
          <button class="primary" :disabled="busy || !chosen" @click="follow">{{ chosen?.data.media_type === 'video' ? '尾帧续镜' : '选图生成视频' }}</button>
        </div>
        <small v-if="selected && !chosen">已选素材已断开，请解锁后重新选择。</small>
      </template>
      <template v-if="tab === 'shots'">
        <p>复用当前{{ payload.execution_provider === 'tela' ? 'Tela' : payload.execution_provider === 'gemini_image' ? 'Gemini Image' : '工作流' }}参数及全部输入连线。新分镜独立生成，按顺序排在画布右侧。</p>
        <div class="actions">
          <span v-for="(p,i) in inputs" :key="i">{{ p.global_asset_kind ? assetKindLabel(p.global_asset_kind) : '输入' }} · {{ p.title || '#' + p.resource_id }}</span>
          <small v-if="!inputs.length">需要统一角色、场景或道具时，请先在原节点连接资产库参考图。</small>
        </div>
        <label>共用设定
          <textarea v-model="shared" rows="2" placeholder="角色外观、场景、光线、色调等" />
        </label>
        <button @click="shared=payload.prompt || ''">使用当前提示词作为共用设定</button>
        <label>每行一个镜头，最多 12 镜
          <textarea v-model="script" rows="7" placeholder="远景，人物走入车站&#10;近景，人物停下脚步，抬头看向站牌" />
        </label>
        <p>{{ prompts.length }} 镜 · 共 {{ total }} 个任务{{ !canRun ? ' · 请先配置可用的生成工具' : !valid && prompts.length ? ' · 超过镜头数量或单镜一万字限制' : '' }}</p>
        <div class="actions">
          <button :disabled="!valid || busy || !canRun" @click="create(false)">仅创建分镜</button>
          <button class="primary" :disabled="!valid || busy || !canRun" @click="create(true)">创建并提交 {{ total }} 个任务</button>
        </div>
      </template>
      <p v-if="error" role="alert">{{ error }}</p>
    </dialog>
    <VideoCompareDialog v-if="compare.length" :ids="compare" @close="compare=[]" />
  </Teleport>
</template>

<style scoped>
.take-buttons button { font-size:11px; min-height:32px; padding:4px 8px; color:var(--ws-text-muted); border-color:var(--ws-border); background:var(--ws-surface-soft) }
.take-buttons button:hover { color:var(--ws-primary); border-color:var(--ws-primary) }
.sequence { background:var(--ws-surface-soft); border-radius:8px; padding:12px; margin-top:12px }
.sequence p { margin:5px 0 }
.actions,header { display:flex; align-items:center; flex-wrap:wrap; gap:6px }
header { justify-content:space-between; margin-bottom:14px; font-size:16px }
.takes { color:var(--v2-text,#ddd); background:var(--v2-surface,#222633); width:min(900px,90vw); max-height:84vh; padding:20px; border:1px solid var(--v2-border); border-radius:14px; font-size:14px }
.takes::backdrop { background:#0009 }
.grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(100%,230px),1fr)); gap:12px }
article { padding:6px; border:2px solid transparent; border-radius:10px }
.chosen { border-color:#7789ff }
button,textarea,span { color:inherit; background:var(--v2-surface-soft,#323748); border:1px solid var(--v2-border); border-radius:6px; padding:6px 10px; font:inherit }
button { cursor:pointer }
button:disabled:not(.preview) { opacity:.55 }
.preview,textarea,img { display:block; width:100%; box-sizing:border-box }
img { height:230px; object-fit:contain; margin-bottom:6px }
.primary { background:#4758c5; color:white }
label { display:block; margin:12px 0 6px }
textarea { margin-top:6px }
</style>
