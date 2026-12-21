<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { genTypeApi, promptApi, settingsApi, taskApi } from '@/api/modules'
import GlassDrawer from '@/v2/components/GlassDrawer.vue'
import MediaViewer from '@/v2/components/MediaViewer.vue'
import StatusBadge from '@/v2/components/StatusBadge.vue'
import V2Button from '@/v2/components/V2Button.vue'
import V2Field from '@/v2/components/V2Field.vue'
import { formatDate, statusMeta, type GenerationTypeItem, type TaskEvent, type TaskItem, type TaskOutput } from './model'
import { useTaskOutputThumbs } from './useTaskOutputThumbs'
import TaskInputMedia from './TaskInputMedia.vue'
import { toast } from '@/v2/composables/useFeedback'
import './task-output-thumbnails.css'
const META_TTL_MS = 5 * 60 * 1000
let cachedMeta: { ts: number; types: GenerationTypeItem[]; options: Record<string, { options: Array<{ label: string; value: any }> }> } | null = null
let metaInflight: Promise<{ types: GenerationTypeItem[]; options: Record<string, { options: Array<{ label: string; value: any }> }> }> | null = null

async function loadDrawerMeta() {
  if (cachedMeta && Date.now() - cachedMeta.ts < META_TTL_MS) return cachedMeta
  if (!metaInflight) {
    metaInflight = Promise.all([genTypeApi.menu(), settingsApi.getSelectOptions()])
      .then(([menu, options]) => {
        const next = {
          ts: Date.now(),
          types: [...(menu.image || []), ...(menu.video || []), ...(menu.audio || [])],
          options: options || {},
        }
        cachedMeta = next
        return next
      })
      .finally(() => {
        metaInflight = null
      })
  }
  return metaInflight
}

const props=defineProps<{open:boolean;task:TaskItem|null}>();const emit=defineEmits<{close:[];changed:[]}>()
const detail=ref<TaskItem|null>(null);const events=ref<TaskEvent[]>([]);const outputs=ref<TaskOutput[]>([]);const types=ref<GenerationTypeItem[]>([]);const maintainedOptions=ref<Record<string,{options:Array<{label:string;value:any}>}>>({});const draft=ref<Record<string,any>>({});const loading=ref(false);const executing=ref(false);const preview=ref<TaskOutput|null>(null);const previewOutputs=ref<TaskOutput[]>([]);let draftReady=false;let saveTimer:ReturnType<typeof setTimeout>|null=null;let loadVersion=0
const {withThumbs,release}=useTaskOutputThumbs()
const typeInfo=computed(()=>types.value.find(v=>v.id===detail.value?.generation_type_id));const taskSchema=computed(()=>detail.value?.workflow_param_schema?.length?detail.value.workflow_param_schema:(typeInfo.value?.param_schema||[]));const mediaKeys=computed(()=>new Set(['reference_resource_ids',...taskSchema.value.filter(v=>['image','video','audio'].includes(v.type||'')).map(v=>v.key)]))
const editableEntries=computed(()=>Object.entries(draft.value).filter(([k])=>!mediaKeys.value.has(k)));const inputMedia=computed(()=>Object.entries(detail.value?.params||{}).flatMap(([key,value])=>{
  if(!mediaKeys.value.has(key))return []
  return (Array.isArray(value)?value:[value]).flatMap((v,index)=>{
    const item=resourceOutput(v,key)
    if(!item)return []
    if(key==='reference_resource_ids')item.filename='参考图 '+(index+1)+' · #'+item.id
    return [item]
  })
}))
function storageKey(id:number){return `v2-task-edit-draft:${id}`}
function saveDraft(){if(!draftReady||!detail.value)return;sessionStorage.setItem(storageKey(detail.value.id),JSON.stringify(draft.value))}
function restoreDraft(item:TaskItem){try{const raw=sessionStorage.getItem(storageKey(item.id));return raw?{...structuredClone(item.params||{}),...JSON.parse(raw)}:structuredClone(item.params||{})}catch{return structuredClone(item.params||{})}}
async function load(){
  if(!props.open||!props.task)return
  const version = ++loadVersion
  const taskId = props.task.id
  draftReady = false
  // 立即用列表项占位渲染基础字段，避免每次点开抽屉白屏转圈
  detail.value = props.task
  events.value = []
  release(outputs.value)
  outputs.value = []
  draft.value = restoreDraft(props.task)
  loading.value = false
  try {
    const [meta, item, ev, out] = await Promise.all([
      loadDrawerMeta(),
      taskApi.get(taskId),
      taskApi.events(taskId),
      taskApi.outputs(taskId),
    ])
    if (version !== loadVersion || !props.open) return
    maintainedOptions.value = meta.options
    types.value = meta.types
    detail.value = item
    events.value = ev
    outputs.value = out
    draft.value = restoreDraft(item)
    draftReady = true
    // 缩略图异步回填，不阻塞详情抽屉首屏显示
    if (out.length) {
      void withThumbs(out).then((loaded) => {
        if (version !== loadVersion || !props.open) {
          release(loaded)
          return
        }
        release(outputs.value)
        outputs.value = loaded
      }).catch(() => {})
    }
  } finally {
    if (version === loadVersion) {
      draftReady = true
      loading.value = false
    }
  }
}
watch([()=>props.open,()=>props.task?.id],([open],[wasOpen])=>{if(open)void load();else if(wasOpen&&detail.value)sessionStorage.removeItem(storageKey(detail.value.id))},{immediate:true})
watch(draft,()=>{if(!draftReady)return;if(saveTimer)clearTimeout(saveTimer);saveTimer=setTimeout(saveDraft,200)},{deep:true})
onMounted(()=>window.addEventListener('beforeunload',saveDraft));onUnmounted(()=>{window.removeEventListener('beforeunload',saveDraft);if(saveTimer)clearTimeout(saveTimer)})
function parameterSpec(key:string){return taskSchema.value.find(v=>v.key===key)} function label(key:string){return parameterSpec(key)?.label||key} function parameterOptions(key:string){const spec=parameterSpec(key);return spec?.options||maintainedOptions.value[spec?.options_from||'']?.options||[]} function resourceOutput(value:unknown,key:string):TaskOutput|null{const id=Number(typeof value==='object'&&value?Object.values(value as object)[0]:value);if(!id)return null;const type=(taskSchema.value.find(v=>v.key===key)?.type||'image') as TaskOutput['media_type'];return{id,filename:`${label(key)} #${id}`,media_type:type,mime:type==='image'?'image/*':type==='video'?'video/*':'audio/*'}}
async function execute(){if(!detail.value)return;executing.value=true;try{const created=await taskApi.execute(detail.value.id,draft.value);sessionStorage.removeItem(storageKey(detail.value.id));toast.success(`已创建新任务 #${created.id}`);emit('changed');emit('close')}catch(e:any){toast.error(e.response?.data?.detail||'执行失败')}finally{executing.value=false}}
const savingPromptKey=ref<string|null>(null)
async function savePromptToLib(key:string){
  if(!detail.value)return
  const text=String(draft.value[key]||'').trim()
  if(!text){toast.warn('提示词内容为空');return}
  const isNegative=key.toLowerCase().includes('negative')
  savingPromptKey.value=key
  try{
    const gt=types.value.find(v=>v.id===detail.value?.generation_type_id)
    const mediaLabel=gt?.media_type==='video'?'视频':'图片'
    const categoryName=`${mediaLabel}提示词`
    const cats=await promptApi.listCategories() as any[]
    let cat=cats.find((c:any)=>c.name===categoryName)
    if(!cat)cat=await promptApi.createCategory(categoryName) as any
    const name=text.slice(0,20)+(text.length>20?'…':'')
    await promptApi.create({name,content:isNegative?'':text,negative_content:isNegative?text:'',category_id:cat.id,remark:`从任务 #${detail.value.id} 添加`,tags:[]})
    toast.success(`已存入提示词库「${categoryName}」`)
  }catch(e:any){toast.error(typeof e==='string'?e:(e?.response?.data?.detail?String(e.response.data.detail):e?.message?String(e.message):'保存失败'))}
  finally{savingPromptKey.value=null}
}
</script>
<template><GlassDrawer :open="open" :title="detail?`任务 #${detail.id}`:'任务详情'" @close="emit('close')"><div v-if="loading" class="loading">加载详情…</div><div v-else-if="detail" class="detail"><div class="summary"><StatusBadge :tone="statusMeta[detail.status]?.tone">{{ statusMeta[detail.status]?.label||detail.status }}</StatusBadge><span>批次 #{{ detail.batch_id }} · 行 {{ detail.row_no }}</span></div><section v-if="detail.gallery_recipe"><h3>角色图库配方</h3><p>{{ Object.values(detail.gallery_recipe.selection||{}).join(" · ") }}</p><p>{{detail.gallery_recipe.prompt}}</p><div v-for="(ids,role) in detail.gallery_recipe.refs">{{role}} · #{{ids.join(", #")}}</div></section><section><h3>运行信息</h3><dl><div><dt>工作流版本</dt><dd>#{{ detail.workflow_version_id||'—' }}</dd></div><div><dt>执行节点</dt><dd>#{{ detail.node_id||'—' }}</dd></div><div><dt>Prompt ID</dt><dd>{{ detail.prompt_id||'—' }}</dd></div><div><dt>创建时间</dt><dd>{{ formatDate(detail.created_at) }}</dd></div><div><dt>开始时间</dt><dd>{{ formatDate(detail.started_at) }}</dd></div><div><dt>完成时间</dt><dd>{{ formatDate(detail.finished_at) }}</dd></div></dl><p v-if="detail.error" class="error">{{ detail.error }}</p></section><TaskInputMedia :items="inputMedia" @preview="(item,list)=>{previewOutputs=list;preview=item}"/><section><h3>任务参数</h3><div class="params"><V2Field v-for="([key,value]) in editableEntries" :key="key" :label="label(key)"><select v-if="parameterSpec(key)?.type==='size'" v-model="draft[key]"><option v-for="option in parameterOptions(key)" :key="String(option.value)" :value="option.value">{{ option.label }}</option></select><input v-else-if="typeof value==='number'" v-model.number="draft[key]" type="number"/><select v-else-if="typeof value==='boolean'" v-model="draft[key]"><option :value="true">开启</option><option :value="false">关闭</option></select><textarea v-else-if="typeof value==='object'" :value="JSON.stringify(value,null,2)" rows="4" @input="draft[key]=($event.target as HTMLTextAreaElement).value"/><div v-else-if="key.toLowerCase().includes('prompt')" class="prompt-field"><textarea v-model="draft[key]" rows="2"/><button type="button" class="prompt-save-btn" :disabled="savingPromptKey===key" @click="savePromptToLib(key)">{{ savingPromptKey===key?'保存中…':'存入提示词库' }}</button></div><textarea v-else v-model="draft[key]" rows="2"/></V2Field></div><V2Button variant="primary" :disabled="executing" @click="execute">{{ executing?'创建中…':'使用修改参数执行' }}</V2Button><small class="note">执行会创建新任务，原任务保持不变；多媒体参数不可修改。</small></section><section><h3>执行时间线</h3><div class="timeline"><div v-for="event in events" :key="event.id"><i/><span><b>{{ event.type }}</b><small>{{ event.progress }}% · {{ formatDate(event.created_at) }}</small></span></div><p v-if="!events.length">暂无事件记录</p></div></section><section><h3>执行结果（{{ outputs.length }}）</h3><div class="outputs"><button v-for="out in outputs" :key="out.id" @click="previewOutputs=outputs;preview=out"><img v-if="out.media_type==='image'||out.media_type==='video'" :src="out.thumbUrl" :alt="out.filename"/><span v-else-if="out.media_type==='audio'"><StudioIcon name="audio"/></span><span v-else-if="out.media_type==='text'">文</span><span v-else><StudioIcon name="creation"/></span><b>{{ out.filename }}</b></button><p v-if="!outputs.length">暂无输出</p></div></section></div><MediaViewer v-if="preview" :open="!!preview" :output="preview" :outputs="previewOutputs" @close="preview=null;previewOutputs=[]"/></GlassDrawer></template>
<style scoped>.loading{padding:50px;text-align:center;color:var(--v2-text-muted)}.detail{display:grid;gap:20px}.summary{display:flex;align-items:center;justify-content:space-between;color:var(--v2-text-muted)}section{padding-top:4px;border-top:1px solid var(--v2-border)}h3{font-size:14px;margin:16px 0 12px}dl{margin:0;display:grid;grid-template-columns:1fr 1fr;gap:10px}dl div{padding:10px;background:var(--v2-surface-soft);border-radius:10px}dt{font-size:11px;color:var(--v2-text-subtle)}dd{margin:5px 0 0;overflow-wrap:anywhere}.error{padding:10px;color:var(--v2-danger);background:color-mix(in srgb, var(--ws-danger) 10%, transparent);border-radius:10px}.params{display:grid;gap:14px;margin-bottom:14px}.prompt-field{display:grid;gap:6px}.prompt-field textarea{width:100%;resize:vertical}.prompt-save-btn{justify-self:end;padding:4px 12px;font-size:11px;color:var(--v2-primary);background:color-mix(in srgb, var(--ws-surface-soft) 10%, transparent);border:1px solid color-mix(in srgb, var(--ws-border) 20%, transparent);border-radius:8px;cursor:pointer;white-space:nowrap}.prompt-save-btn:hover:not(:disabled){background:color-mix(in srgb, var(--ws-selected) 20%, transparent)}.prompt-save-btn:disabled{opacity:.5;cursor:not-allowed}.note{display:block;margin-top:10px;color:var(--v2-text-subtle)}.media-inputs,.outputs{display:grid;grid-template-columns:repeat(2,1fr);gap:9px}.media-inputs button,.outputs button{min-height:66px;padding:10px;color:var(--v2-text);background:var(--v2-surface-soft);border:1px solid var(--v2-border);border-radius:11px;text-align:left;cursor:pointer}.media-inputs button{display:grid;gap:4px}.media-inputs span,.media-inputs i{color:var(--v2-text-muted);font-size:11px;font-style:normal}.outputs img{width:100%;height:100px;object-fit:contain;background:rgba(0,0,0,.2);border-radius:8px}.outputs button>b{display:block;margin-top:7px;overflow:hidden;text-overflow:ellipsis}.timeline{display:grid;gap:8px}.timeline>div{display:flex;gap:10px}.timeline i{width:8px;height:8px;margin-top:6px;border-radius:50%;background:var(--v2-primary)}.timeline span{display:grid}.timeline small,.timeline p,.outputs p{color:var(--v2-text-muted)}@media(max-width:420px){dl,.media-inputs,.outputs{grid-template-columns:1fr}}</style>
