<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { batchApi, genTypeApi, generationTypeConfigApi, imageProviderApi, promptApi, settingsApi, taskApi, type ImageProvider } from '@/api/modules'
import { connectWs, onWsEvent } from '@/ws/client'
import GlassCard from '@/v2/components/GlassCard.vue'
import MediaViewer from '@/v2/components/MediaViewer.vue'
import StatusBadge from '@/v2/components/StatusBadge.vue'
import V2Button from '@/v2/components/V2Button.vue'
import V2Field from '@/v2/components/V2Field.vue'
import type { GenerationConfig, ParameterConfig, RuntimeWorkflow } from '@/v2/features/generation-config/model'
import { activeStatuses, statusMeta, type TaskOutput } from '@/v2/features/tasks/model'
import { useTaskOutputThumbs } from '@/v2/features/tasks/useTaskOutputThumbs'
import MediaParameterField from './MediaParameterField.vue'
import WorkflowParameterFields from './WorkflowParameterFields.vue'
import PromptQuickPicker from './PromptQuickPicker.vue'
import PromptAssistBar from '@/v2/components/PromptAssistBar.vue'
import { buildPromptAssistPayload, inferPromptAssistMode, sharedPromptAssistPrefs } from '@/v2/components/promptAssistState'
import { migrateGenerateWorkflowParams, workflowValidation } from './workflowParameters'

type GenerationType = { id:number; code:string; name:string; media_type:'image'|'video'|'audio'; default_workflow_id:number|null; param_template:ParameterConfig[] }
type Row = { localId:number; params:Record<string,any>; paramCache:Record<string,Record<string,any>>; workflowVersionId:number|null; taskId:number|null; batchId:number|null; status:string; error:string|null; outputs:Array<TaskOutput&{thumbUrl?:string}> }
type SelectSetting = { label:string; options:Array<{label:string;value:any}>; default_value:any }

const route=useRoute();const router=useRouter();const loading=ref(true);const submitting=ref(false);const notice=ref('');const typeInfo=ref<GenerationType|null>(null);const config=ref<GenerationConfig|null>(null);const published=ref<number|null>(null);const runtimeWorkflows=ref<RuntimeWorkflow[]>([]);const imageProviders=ref<ImageProvider[]>([]);const executionTarget=ref('comfyui');const settings=ref<Record<string,SelectSetting>>({});const rows=ref<Row[]>([]);const batchName=ref('');const importMode=ref<'append'|'replace'>('append');const importInput=ref<HTMLInputElement|null>(null);const preview=ref<TaskOutput|null>(null);let localId=0;let pollTimer:ReturnType<typeof setInterval>|null=null;let draftTimer:ReturnType<typeof setTimeout>|null=null;let offWs:(()=>void)|null=null;let draftReady=false;let activeDraftCode=''
const code=computed(()=>String(route.params.code||''));const isMotion=computed(()=>code.value==='motion_transfer');const title=computed(()=>config.value?.page?.title||typeInfo.value?.name||'创作生成');const description=computed(()=>config.value?.page?.description||'按行配置参数，支持单项或批量提交。');const busy=computed(()=>rows.value.some(r=>activeStatuses.includes(r.status)))
const defaultWorkflowVersion=computed(()=>runtimeWorkflows.value.find(v=>v.is_default)?.workflow_version_id||runtimeWorkflows.value[0]?.workflow_version_id||null)
const sizeSetting=computed(()=>settings.value[typeInfo.value?.media_type==='video'?'video_size':'image_size'])
const outputMediaType=computed(()=>typeInfo.value?.media_type||'image')
const usingGemini=computed(()=>code.value==='mixed'&&executionTarget.value.startsWith('gemini:'))
const geminiProviderId=computed(()=>usingGemini.value?Number(executionTarget.value.split(':')[1]):null)
const {withThumbs,release}=useTaskOutputThumbs()

function randomSeed(){return Math.floor(Math.random()*4294967295)}
function maintainedImageSize(){return String(settings.value.image_size?.default_value||settings.value.image_size?.options?.[0]?.value||'')}
function workflowFor(versionId:number|null){return runtimeWorkflows.value.find(v=>v.workflow_version_id===versionId)||null}
function parametersFor(row:Row){return workflowFor(row.workflowVersionId)?.parameters||[]}
function schemesFor(row:Row){return workflowFor(row.workflowVersionId)?.parameter_schemes||[]}
function defaultParams(versionId:number|null){const value:Record<string,any>={};const schema=workflowFor(versionId)?.parameters||[];for(const p of schema)value[p.key]=p.type==='seed'?randomSeed():(p.default??settings.value[p.options_from||'']?.default_value??(p.type==='bool'?false:null));const size=sizeSetting.value?.default_value;if(size&&schema.some(p=>p.key==='width')&&schema.some(p=>p.key==='height')){const [w,h]=String(size).split('x').map(Number);value.width=w;value.height=h;value.__size=size}const workflowSchemes=workflowFor(versionId)?.parameter_schemes||[];const scheme=workflowSchemes.find(v=>v.is_default)||workflowSchemes[0];if(isMotion.value&&scheme){value.__scheme=scheme.id;Object.assign(value,scheme.params)}return value}
function makeRow():Row{const versionId=usingGemini.value?null:defaultWorkflowVersion.value;return{localId:++localId,params:usingGemini.value?{prompt:'',reference_resource_ids:[],size:maintainedImageSize()}:defaultParams(versionId),paramCache:{},workflowVersionId:versionId,taskId:null,batchId:null,status:'DRAFT',error:null,outputs:[]}}
function addRow(){rows.value.unshift(makeRow())}
function draftKey(target=activeDraftCode||code.value){return `v2-generate-draft:${target}`}
function saveLocalDraft(){if(!draftReady||!activeDraftCode)return;const savedRows=rows.value.map(row=>({...row,outputs:[]}));sessionStorage.setItem(draftKey(),JSON.stringify({batchName:batchName.value,importMode:importMode.value,executionTarget:executionTarget.value,rows:savedRows,savedAt:Date.now()}))}
function restoreLocalDraft(){try{const raw=sessionStorage.getItem(draftKey());if(!raw)return false;const saved=JSON.parse(raw);if(!Array.isArray(saved.rows)||!saved.rows.length)return false;if(saved.executionTarget==='comfyui'||imageProviders.value.some(v=>`gemini:${v.id}`===saved.executionTarget))executionTarget.value=saved.executionTarget;rows.value=saved.rows.map((row:any)=>{const versionId=usingGemini.value?null:(runtimeWorkflows.value.some(v=>v.workflow_version_id===row.workflowVersionId)?row.workflowVersionId:defaultWorkflowVersion.value);const params=row.params||(usingGemini.value?{prompt:'',reference_resource_ids:[],size:maintainedImageSize()}:defaultParams(versionId));if(usingGemini.value&&!settings.value.image_size?.options?.some(option=>String(option.value)===String(params.size)))params.size=maintainedImageSize();return{...row,localId:++localId,workflowVersionId:versionId,params,paramCache:row.paramCache||{},outputs:[]}});batchName.value=String(saved.batchName||'');importMode.value=saved.importMode==='replace'?'replace':'append';if(rows.value.some(row=>row.taskId&&activeStatuses.includes(row.status)))startPoll();notice.value='已恢复刷新前未完成的页面数据';return true}catch{return false}}
function cloneRow(row:Row){const next=makeRow();next.params=JSON.parse(JSON.stringify(row.params));next.paramCache=JSON.parse(JSON.stringify(row.paramCache));next.workflowVersionId=row.workflowVersionId;rows.value.push(next)}
function removeRow(index:number){if(rows.value.length===1){rows.value=[makeRow()];return}rows.value.splice(index,1)}
function switchWorkflow(row:Row,value:any){const nextId=Number(value)||null;if(nextId===row.workflowVersionId)return;const previousId=row.workflowVersionId;const previousParams=JSON.parse(JSON.stringify(row.params));if(previousId)row.paramCache[String(previousId)]=previousParams;const next=migrateGenerateWorkflowParams(parametersFor(row),workflowFor(nextId)?.parameters||[],previousParams,defaultParams(nextId),row.paramCache[String(nextId)]||{});row.workflowVersionId=nextId;row.params=next}
function applyScheme(row:Row,id:any){row.params.__scheme=id;const scheme=schemesFor(row).find(v=>String(v.id)===String(id));if(scheme)Object.assign(row.params,scheme.params)}
function assetContext(){const projectId=Number(route.query.project_id),entityId=Number(route.query.entity_id),entityType=String(route.query.entity_type||'');return projectId&&entityId&&entityType?{__asset_context:{project_id:projectId,entity_type:entityType,entity_id:entityId}}:{}}
function cleanParams(row:Row){
  if(usingGemini.value){
    const pa=buildPromptAssistPayload(sharedPromptAssistPrefs,{mode:'gemini_image',promptKey:'prompt'})
    return{prompt:String(row.params.prompt||'').trim(),reference_resource_ids:Array.isArray(row.params.reference_resource_ids)?row.params.reference_resource_ids.filter(Boolean):[],size:String(row.params.size||maintainedImageSize()),__execution_provider:'gemini_image',__provider_config_id:geminiProviderId.value,...(pa?{__prompt_assist:pa}:{}),...assetContext()}
  }
  const result:Record<string,any>={};const schemaKeys=new Set(parametersFor(row).map(p=>p.key));for(const parameter of parametersFor(row)){const value=row.params[parameter.key];if(value!==null&&value!==''&&value!==undefined)result[parameter.key]=value}for(const key of Object.keys(row.params)){if(key.endsWith('__mask')&&row.params[key]){const baseKey=key.slice(0,-6);if(schemaKeys.has(baseKey)&&row.params[key]!==null&&row.params[key]!==undefined)result[key]=row.params[key]}}
  const pa=buildPromptAssistPayload(sharedPromptAssistPrefs,{mode:inferPromptAssistMode({executionProvider:'comfyui',generationTypeCode:code.value,mediaType:outputMediaType.value}),seconds:Number(row.params.seconds??row.params.duration??5)})
  if(pa)result.__prompt_assist=pa
  return result
}
function validate(row:Row){
  const autoWithImg=sharedPromptAssistPrefs.autoEnabled&&sharedPromptAssistPrefs.useImages
  if(usingGemini.value){
    if(!geminiProviderId.value)return '请选择 Gemini Image 提供方'
    if(!settings.value.image_size?.options?.some(option=>String(option.value)===String(row.params.size)))return '请选择维护项中的图片尺寸'
    const refs=Array.isArray(row.params.reference_resource_ids)?row.params.reference_resource_ids.filter(Boolean):[]
    if(!String(row.params.prompt||'').trim()&&!(autoWithImg&&refs.length))return '请填写图片提示词'
    return ''
  }
  if(!row.workflowVersionId)return '没有可用工作流'
  const imgs=findImages(row)
  if(autoWithImg&&imgs.length){
    const promptParam=parametersFor(row).find(p=>['text','textarea'].includes(p.type)&&p.key.toLowerCase().includes('prompt')&&!p.key.toLowerCase().includes('negative'))
    if(promptParam&&!String(row.params[promptParam.key]||'').trim()){
      return workflowValidation(parametersFor(row),{...row.params,[promptParam.key]:'__auto_prompt__'})
    }
  }
  return workflowValidation(parametersFor(row),row.params)
}
function findPrompt(row:Row){const parameter=parametersFor(row).find(p=>['text','textarea'].includes(p.type)&&p.key.toLowerCase().includes('prompt')&&!p.key.toLowerCase().includes('negative'));return parameter?row.params[parameter.key]:''}
function findImages(row:Row){return parametersFor(row).filter(p=>p.type==='image').map(p=>row.params[p.key]).flat().filter(Boolean)}
function switchExecutionTarget(){rows.value=rows.value.map(old=>{const prompt=old.params.prompt||findPrompt(old)||'';const refs=old.params.reference_resource_ids||findImages(old);const next=makeRow();next.params.prompt=prompt;if(usingGemini.value)next.params.reference_resource_ids=Array.isArray(refs)?refs:refs?[refs]:[];return next});notice.value=usingGemini.value?'已切换到 Gemini Image：无参考图为生图，有参考图为改图。':'已切换到 ComfyUI 工作流。'}
function errorText(e:any){return e?.response?.data?.detail||e?.response?.data?.message||e?.message||'操作失败'}
const savingPromptKey=ref<string|null>(null)
async function saveToPromptLib(row:Row,parameter:ParameterConfig){
  const text=String(row.params[parameter.key]||'').trim()
  if(!text){notice.value='提示词内容为空';return}
  const isNegative=parameter.key.toLowerCase().includes('negative')
  savingPromptKey.value=parameter.key
  try{
    // 获取或创建分类（按媒体类型）
    const mt=outputMediaType.value
    const mediaLabel=mt==='video'?'视频':mt==='audio'?'音频':'图片'
    const categoryName=`${mediaLabel}提示词`
    const cats=await promptApi.listCategories() as any[]
    let cat=cats.find((c:any)=>c.name===categoryName)
    if(!cat){cat=await promptApi.createCategory(categoryName) as any}
    // 保存提示词
    const name=text.slice(0,20)+(text.length>20?'…':'')
    await promptApi.create({name,content:isNegative?'':text,negative_content:isNegative?text:'',category_id:cat.id,remark:`从${typeInfo.value?.name||'生成'}页面添加`,tags:[]})
    notice.value=`已存入提示词库「${categoryName}」：${name}`
  }catch(e:any){notice.value=`保存失败：${typeof e==='string'?e:(e?.response?.data?.detail?String(e.response.data.detail):e?.message?String(e.message):'未知错误')}`}
  finally{savingPromptKey.value=null}
}
function applyPrompt(row:Row,key:string,item:{content:string;negative_content:string},append:boolean){
  const text=item.negative_content&&!item.content?item.negative_content:item.content
  if(!text)return
  const current=String(row.params[key]||'')
  row.params[key]=append?(current?current+'\n'+text:text):text
}

async function load(){
  saveLocalDraft();if(draftTimer)clearTimeout(draftTimer);draftReady=false;activeDraftCode=code.value;loading.value=true;notice.value='';rows.value.forEach(row=>release(row.outputs));rows.value=[]
  try{
    const [types,selectOptions]=await Promise.all([genTypeApi.list({enabled:true}),settingsApi.getSelectOptions()]);settings.value=selectOptions||{};typeInfo.value=(types as GenerationType[]).find(v=>v.code===code.value)||null
    if(!typeInfo.value)throw new Error('生成类型不存在或已停用')
    const [active,providers]=await Promise.all([generationTypeConfigApi.active(typeInfo.value.id),code.value==='mixed'?imageProviderApi.list():Promise.resolve([] as ImageProvider[])])
    config.value=active.config;published.value=active.published_version_id;runtimeWorkflows.value=(active.workflows||[]) as RuntimeWorkflow[];imageProviders.value=providers.filter(v=>v.enabled)
    if(code.value!=='mixed')executionTarget.value='comfyui'
    else if(!runtimeWorkflows.value.length&&imageProviders.value.length)executionTarget.value=`gemini:${(imageProviders.value.find(v=>v.is_default)||imageProviders.value[0]).id}`
    if(isMotion.value&&runtimeWorkflows.value.length&&!runtimeWorkflows.value.some(v=>v.parameter_schemes?.length)){const legacySchemes=config.value?.parameter_schemes?.length?config.value.parameter_schemes:await genTypeApi.motionTransferSchemes();runtimeWorkflows.value.forEach(v=>v.parameter_schemes=legacySchemes)}
    if(!restoreLocalDraft()){rows.value=[makeRow()];batchName.value=`${typeInfo.value.name}-${new Date().toLocaleString()}`}
    if(route.query.prompt&&rows.value[0]){if(usingGemini.value)rows.value[0].params.prompt=String(route.query.prompt);else{const schema=workflowFor(rows.value[0].workflowVersionId||defaultWorkflowVersion.value)?.parameters||[];const promptParam=schema.find(p=>p.type==='text'&&p.key.toLowerCase().includes('prompt')&&!p.key.toLowerCase().includes('negative'))||schema.find(p=>p.type==='textarea');if(promptParam)rows.value[0].params[promptParam.key]=String(route.query.prompt)}}
    if(!runtimeWorkflows.value.length&&code.value==='mixed'&&!imageProviders.value.length)notice.value='混合生图既没有可用工作流，也没有 Gemini Image 提供方。'
    else if(!runtimeWorkflows.value.length&&code.value!=='mixed')notice.value='当前生成类型还没有可用 ComfyUI 工作流。'
    const ids=String(route.query.resource_ids||route.query.resource_id||'').split(',').map(Number).filter(Boolean)
    const incomingMedia=String(route.query.media_type||'image')
    if(ids.length){if(usingGemini.value&&incomingMedia!=='video'){rows.value[0].params.reference_resource_ids=ids;notice.value=`已填入 ${ids.length} 张参考图片，将使用改图模式。`}else{const schema=workflowFor(defaultWorkflowVersion.value)?.parameters||[];if(incomingMedia==='video'){const vidParam=schema.find(p=>p.type==='video');if(vidParam){rows.value[0].params[vidParam.key]=vidParam.multiple?ids:ids[0];notice.value=`已自动填入 ${vidParam.multiple?ids.length:1} 个视频作为输入。`}}else{const imgParam=schema.find(p=>p.type==='image');if(imgParam){rows.value[0].params[imgParam.key]=imgParam.multiple?ids:ids[0];notice.value=`已自动填入 ${ids.length} 张图片作为输入。`}}}}
  }catch(e:any){typeInfo.value=null;notice.value=errorText(e)}finally{draftReady=true;loading.value=false}
}

async function createBatch(target:Row[],submit:boolean){if(!typeInfo.value)return null;for(const row of target){const message=validate(row);if(message)throw new Error(`第 ${rows.value.indexOf(row)+1} 行：${message}`)}const batch=await batchApi.create({name:batchName.value,generation_type_id:typeInfo.value.id,rows:target.map((row,index)=>({row_no:index,generation_type_id:typeInfo.value!.id,workflow_version_id:row.workflowVersionId,params:cleanParams(row)}))});for(const row of target)row.batchId=batch.id;if(!submit)return batch;const result=await batchApi.submit(batch.id);const tasks=await batchApi.rows(batch.id);target.forEach((row,index)=>{const task=tasks[index];row.taskId=task?.id||null;row.status=task?.status||'PENDING';row.error=task?.error||null});notice.value=`批次 #${batch.id} 已提交：${result.enqueued} 项进入队列${result.invalid?`，${result.invalid} 项无效`:''}`;startPoll();return batch}
async function submitAll(){submitting.value=true;try{await createBatch(rows.value,true)}catch(e:any){notice.value=errorText(e)}finally{submitting.value=false}}
async function submitOne(row:Row){submitting.value=true;try{await createBatch([row],true)}catch(e:any){notice.value=errorText(e)}finally{submitting.value=false}}
async function saveDraft(){submitting.value=true;try{const batch=await createBatch(rows.value,false);if(batch)notice.value=`草稿批次 #${batch.id} 已保存，可在批次任务中查看。`}catch(e:any){notice.value=errorText(e)}finally{submitting.value=false}}
let refreshingRows=false;let refreshDebounceTimer:ReturnType<typeof setTimeout>|null=null
async function refreshRows(){if(refreshingRows)return;const pending=rows.value.filter(r=>r.taskId&&(activeStatuses.includes(r.status)||(r.status==='SUCCESS'&&!r.outputs.length)));if(!pending.length){stopPoll();return}refreshingRows=true;try{await Promise.all(pending.map(async row=>{try{const task=await taskApi.get(row.taskId!);row.status=task.status;row.error=task.error;if(task.status==='SUCCESS'&&!row.outputs.length)await loadOutputs(row)}catch{}}));if(!busy.value&&!rows.value.some(r=>r.status==='SUCCESS'&&!r.outputs.length))stopPoll()}finally{refreshingRows=false}}
function scheduleRefreshRows(){if(refreshDebounceTimer)clearTimeout(refreshDebounceTimer);refreshDebounceTimer=setTimeout(()=>{refreshDebounceTimer=null;void refreshRows()},300)}
function onGenerateWsEvent(event:any){if(!event||event.type==='task.progress')return;if(event.type==='connection.restored'){scheduleRefreshRows();return}const taskId=Number(event.task_id);if(!taskId||!rows.value.some(r=>r.taskId===taskId))return;scheduleRefreshRows()}
async function loadOutputs(row:Row){if(!row.taskId)return;const list=await taskApi.outputs(row.taskId);release(row.outputs);row.outputs=await withThumbs(list)}
function startPoll(){if(!pollTimer)pollTimer=setInterval(()=>{if(!document.hidden)void refreshRows()},5000)}function stopPoll(){if(pollTimer){clearInterval(pollTimer);pollTimer=null}}
async function importPrompts(event:Event){const file=(event.target as HTMLInputElement).files?.[0];if(!file)return;const lines=(await file.text()).split(/\r?\n/).map(v=>v.trim()).filter(Boolean);if(!lines.length){notice.value='导入文件没有有效提示词';return}const added=lines.map(prompt=>{const row=makeRow();row.params.prompt=prompt;return row});rows.value=importMode.value==='replace'?added:[...rows.value,...added];notice.value=`已${importMode.value==='replace'?'替换为':'追加'} ${added.length} 条提示词，其他参数使用页面默认值。`;(event.target as HTMLInputElement).value=''}
watch([batchName,importMode,rows],()=>{if(!draftReady)return;if(draftTimer)clearTimeout(draftTimer);draftTimer=setTimeout(saveLocalDraft,250)},{deep:true})
watch(code,load);onMounted(()=>{window.addEventListener('beforeunload',saveLocalDraft);void load();connectWs();offWs=onWsEvent(onGenerateWsEvent)});onBeforeUnmount(saveLocalDraft);onUnmounted(()=>{window.removeEventListener('beforeunload',saveLocalDraft);stopPoll();if(refreshDebounceTimer)clearTimeout(refreshDebounceTimer);if(draftTimer)clearTimeout(draftTimer);offWs?.()})
</script>

<template>
  <div class="v2-page generate-page">
    <div class="v2-page-heading heading"><div><div class="eyebrow"><StatusBadge tone="info">动态配置</StatusBadge><StatusBadge :tone="published?'success':'warning'">{{ published?`已发布配置 #${published}`:'兼容配置' }}</StatusBadge></div><h1>{{ title }}</h1><p>{{ description }}</p></div><div class="heading-actions"><V2Button variant="ghost" @click="load">重新载入</V2Button><V2Button variant="primary" :disabled="submitting||loading||!rows.length" @click="submitAll">{{ submitting?'提交中…':`全部生成（${rows.length}）` }}</V2Button></div></div>
    <div v-if="notice" class="notice" :class="{danger:!typeInfo}">{{ notice }}</div>
    <GlassCard v-if="!loading&&typeInfo" padding="sm"><div class="batch-tools"><V2Field label="批次名称"><input v-model="batchName" /></V2Field><V2Field v-if="code==='mixed'" label="执行提供方"><select v-model="executionTarget" @change="switchExecutionTarget"><option v-if="runtimeWorkflows.length" value="comfyui">ComfyUI 工作流</option><option v-for="provider in imageProviders" :key="provider.id" :value="`gemini:${provider.id}`">{{ provider.name }} · {{ provider.model }}</option></select></V2Field><V2Field label="提示词导入方式"><select v-model="importMode"><option value="append">追加到现有任务行</option><option value="replace">清空后导入</option></select></V2Field><input ref="importInput" hidden type="file" accept=".txt,.csv,text/plain" @change="importPrompts"/><V2Button variant="ghost" @click="importInput?.click()">导入提示词</V2Button><V2Button variant="ghost" @click="addRow">新增任务行</V2Button><V2Button :disabled="submitting" @click="saveDraft">保存草稿</V2Button></div><small class="import-help">{{ code==='mixed'?'Gemini Image：不选择参考图即为生图，选择一张或多张参考图即为改图；结果统一进入素材库。':'此生成类型仅使用 ComfyUI 工作流。' }}</small></GlassCard>
    <div v-if="loading" class="loading-state">正在读取生成配置…</div>
    <div v-else class="rows"><GlassCard v-for="(row,index) in rows" :key="row.localId" padding="sm"><header class="row-head"><div><span class="row-no">{{ String(index+1).padStart(2,'0') }}</span><div><b>任务行 {{ index+1 }}</b><small v-if="row.taskId">任务 #{{ row.taskId }} · 批次 #{{ row.batchId }}</small><small v-else>尚未提交</small></div></div><div><StatusBadge :tone="statusMeta[row.status]?.tone||'neutral'">{{ statusMeta[row.status]?.label||row.status }}</StatusBadge><V2Button variant="ghost" @click="cloneRow(row)">复制</V2Button><V2Button variant="ghost" @click="removeRow(index)">删除</V2Button></div></header>
      <div class="row-body"><div class="parameter-grid">
        <template v-if="usingGemini"><V2Field label="图片尺寸" hint="选项来自系统维护项"><select v-model="row.params.size"><option v-if="!settings.image_size?.options?.length" value="">未维护图片尺寸</option><option v-for="option in settings.image_size?.options||[]" :key="option.value" :value="String(option.value)">{{ option.label }}</option></select></V2Field><V2Field label="参考图片" hint="可多选；留空为文生图，选择后为参考图改图" class="wide-field"><MediaParameterField v-model="row.params.reference_resource_ids" media-type="image" :multiple="true" :disabled="activeStatuses.includes(row.status)" /></V2Field><V2Field label="图片提示词" required class="wide-field"><div class="textarea-wrap"><textarea v-model="row.params.prompt" rows="5" :disabled="activeStatuses.includes(row.status)" placeholder="描述要生成的画面，或说明基于参考图需要修改的内容…"/><div class="textarea-actions"><PromptAssistBar :model-value="String(row.params.prompt||'')" execution-provider="gemini_image" media-type="image" :image-ids="Array.isArray(row.params.reference_resource_ids)?row.params.reference_resource_ids:[]" prompt-key="prompt" :disabled="activeStatuses.includes(row.status)" @apply="row.params.prompt=$event"/><PromptQuickPicker media-type="image" :disabled="activeStatuses.includes(row.status)" @select="(item,append)=>applyPrompt(row,'prompt',item,append)"/></div></div></V2Field></template>
        <template v-else><V2Field label="工作流" required><select :value="row.workflowVersionId" :disabled="activeStatuses.includes(row.status)" @change="switchWorkflow(row,($event.target as HTMLSelectElement).value)"><option :value="null">请选择工作流</option><option v-for="workflow in runtimeWorkflows" :key="workflow.workflow_version_id" :value="workflow.workflow_version_id">{{ workflow.name }} · v{{ workflow.version }}</option></select></V2Field>
        <V2Field v-if="isMotion&&schemesFor(row).length" label="参数方案" required><select :value="row.params.__scheme" @change="applyScheme(row,($event.target as HTMLSelectElement).value)"><option v-for="scheme in schemesFor(row)" :key="scheme.id" :value="scheme.id">{{ scheme.name }}{{ scheme.is_default?'（默认）':'' }}</option></select></V2Field>
        <WorkflowParameterFields v-model="row.params" :parameters="parametersFor(row)" :settings="settings" :size-key="outputMediaType==='video'?'video_size':'image_size'" :exclude-keys="isMotion?['prompt','duration']:[]" :disabled="activeStatuses.includes(row.status)" prompt-library :media-type="outputMediaType" :generation-type-code="code" :saving-prompt-key="savingPromptKey" @save-prompt="saveToPromptLib(row,$event)" /></template>
      </div><aside class="result"><div class="result-head"><b>执行结果</b><span v-if="row.error">{{ row.error }}</span><span v-else>{{ statusMeta[row.status]?.label||'等待生成' }}</span></div><div v-if="row.outputs.length" class="output-grid"><button v-for="output in row.outputs" :key="output.id" @click="preview=output"><img v-if="output.media_type==='image'||output.media_type==='video'" :src="output.thumbUrl"/><span v-else-if="output.media_type==='audio'"><StudioIcon name="audio"/></span><span v-else-if="output.media_type==='text'" class="text-ic">文</span><span v-else><StudioIcon name="creation"/></span><i v-if="output.media_type==='video'"><StudioIcon name="play"/></i></button></div><div v-else class="empty-output"><span><StudioIcon :name="outputMediaType==='image'?'creation':outputMediaType==='video'?'play':'audio'"/></span><small>{{ activeStatuses.includes(row.status)?'任务执行中，结果会自动刷新':'生成结果将在这里显示' }}</small></div><V2Button variant="primary" :disabled="submitting||activeStatuses.includes(row.status)" @click="submitOne(row)">生成此项</V2Button></aside></div>
    </GlassCard></div>
    <MediaViewer v-if="preview" :open="!!preview" :output="preview" @close="preview=null"/>
  </div>
</template>

<style scoped>
.generate-page{max-width:1540px}.heading{display:flex;align-items:flex-end;justify-content:space-between;gap:18px}.heading h1{margin-top:14px}.eyebrow,.heading-actions{display:flex;align-items:center;gap:8px}.notice{margin:-8px 0 16px;padding:11px 14px;color:var(--ws-text);background:color-mix(in srgb, var(--ws-surface-soft) 13%, transparent);border:1px solid color-mix(in srgb, var(--ws-border) 22%, transparent);border-radius:12px}.notice.danger{color:var(--ws-danger);background:color-mix(in srgb, var(--ws-danger) 10%, transparent)}.batch-tools{display:grid;grid-template-columns:minmax(240px,1fr) 200px auto auto auto;align-items:end;gap:9px}.import-help{display:block;margin-top:10px;color:var(--v2-text-subtle)}.loading-state{padding:90px;text-align:center;color:var(--v2-text-muted)}.rows{margin-top:14px;display:grid;gap:14px}.row-head,.row-head>div{display:flex;align-items:center;justify-content:space-between;gap:9px}.row-head{padding-bottom:12px;border-bottom:1px solid var(--v2-border)}.row-head>div:first-child>div{display:grid;gap:4px}.row-head small{color:var(--v2-text-subtle)}.row-no{width:38px;height:38px;display:grid;place-items:center;color:var(--ws-text);background:color-mix(in srgb, var(--ws-surface-soft) 14%, transparent);border:1px solid var(--v2-border);border-radius:10px;font-weight:800}.row-body{padding-top:14px;display:grid;grid-template-columns:minmax(0,1fr) 270px;gap:14px}.parameter-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));align-content:start;gap:12px}.wide-field{grid-column:span 3}.result{min-height:230px;padding:13px;display:flex;flex-direction:column;gap:11px;background:rgba(3,12,25,.28);border:1px solid var(--v2-border);border-radius:14px}.result-head{display:grid;gap:4px}.result-head span{color:var(--v2-text-subtle);font-size:11px;word-break:break-word}.empty-output{flex:1;display:grid;place-items:center;align-content:center;gap:9px;color:var(--v2-text-muted)}.empty-output span{font-size:32px}.output-grid{flex:1;display:grid;grid-template-columns:repeat(2,1fr);align-content:start;gap:7px}.output-grid button{height:100px;padding:0;position:relative;overflow:hidden;color:var(--v2-text);background:var(--v2-surface-soft);border:1px solid var(--v2-border);border-radius:9px;cursor:pointer}.output-grid img{width:100%;height:100%;object-fit:contain}.output-grid i{position:absolute;inset:0;display:grid;place-items:center;font-size:24px;text-shadow:0 2px 4px #000}.switch{height:42px;padding:0 11px;display:flex;align-items:center;gap:9px;background:rgba(3,12,25,.42);border:1px solid var(--v2-border);border-radius:10px}.switch input{display:none}.switch span{width:34px;height:19px;padding:2px;background:var(--ws-surface-soft);border-radius:14px}.switch span:after{content:'';display:block;width:15px;height:15px;background:white;border-radius:50%;transition:.2s}.switch input:checked+span{background:var(--v2-primary)}.switch input:checked+span:after{transform:translateX(15px)}.switch b{font-size:12px}.seed-input{display:grid;grid-template-columns:1fr auto;gap:7px}
.textarea-wrap{display:grid;gap:6px}.textarea-wrap textarea{width:100%;resize:vertical}.textarea-actions{display:flex;align-items:center;justify-content:flex-end;gap:8px;flex-wrap:wrap}.save-prompt-btn{justify-self:end;padding:4px 12px;font-size:11px;color:var(--v2-primary);background:color-mix(in srgb, var(--ws-surface-soft) 10%, transparent);border:1px solid color-mix(in srgb, var(--ws-border) 20%, transparent);border-radius:8px;cursor:pointer;white-space:nowrap}.save-prompt-btn:hover:not(:disabled){background:color-mix(in srgb, var(--ws-selected) 20%, transparent)}.save-prompt-btn:disabled{opacity:.5;cursor:not-allowed}
@media(max-width:1120px){.batch-tools{grid-template-columns:1fr 1fr auto}.row-body{grid-template-columns:1fr}.result{min-height:170px}.parameter-grid{grid-template-columns:repeat(2,minmax(0,1fr))}.wide-field{grid-column:span 2}}
@media(max-width:700px){.heading{align-items:flex-start;flex-direction:column}.heading-actions{width:100%}.heading-actions>*{flex:1}.batch-tools{grid-template-columns:1fr 1fr}.batch-tools>*:first-child{grid-column:span 2}.row-head{align-items:flex-start;flex-direction:column}.row-head>div:last-child{width:100%;flex-wrap:wrap;justify-content:flex-start}.parameter-grid{grid-template-columns:1fr}.wide-field{grid-column:auto}.textarea-actions{justify-content:flex-start}.result{min-height:190px}.output-grid button{height:120px}}
.output-grid button{height:auto;aspect-ratio:2/3}
</style>
