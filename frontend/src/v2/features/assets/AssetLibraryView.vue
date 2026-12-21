<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { getAccessToken, http } from '@/api/client'
import { resourceApi, resourceFolderApi, genTypeApi } from '@/api/modules'
import ContextMenu, { type ContextMenuItem } from '@/v2/components/ContextMenu.vue'
import GlassCard from '@/v2/components/GlassCard.vue'
import GlassDrawer from '@/v2/components/GlassDrawer.vue'
import V2Button from '@/v2/components/V2Button.vue'
import V2Field from '@/v2/components/V2Field.vue'
import FolderTree from './FolderTree.vue'
import { confirmDialog, toast } from '@/v2/composables/useFeedback'
import ResourceCard from './ResourceCard.vue'
import ResourceDetailDrawer from './ResourceDetailDrawer.vue'
import BatchSingleImageTaskModal from './BatchSingleImageTaskModal.vue'
import ImageGalleryViewer from './ImageGalleryViewer.vue'
import { flattenGenerationMenu, type GenerationTypeItem } from '@/v2/features/tasks/model'
import { flattenFolders, localDateKey, type FolderNode, type ResourceItem } from './model'
import { useResourceThumbs } from './useResourceThumbs'
import {
  filterGenerationTypesForAction,
  hasComfyImageInput,
  hasComfyVideoInput,
  providerTagsForItem,
  supportsTelaForMedia,
  type AssetActionMenuType,
  type AssetMediaType,
} from './assetTaskHelper'
const PAGE=30;const MAX_UPLOAD_SIZE=2*1024*1024*1024;const tree=ref<FolderNode[]>([]);const currentId=ref<number|null>(null);const expanded=ref(new Set<number>());const items=ref<ResourceItem[]>([]);const selected=ref(new Set<number>());const media=ref('');const direction=ref('');const keyword=ref('');const loading=ref(false);const loadingMore=ref(false);const hasMore=ref(true);const detail=ref<ResourceItem|null>(null);const folderDialog=ref(false);const folderName=ref('');const editing=ref(false);const moveDialog=ref(false);const moveTarget=ref<number|null>(null);const deleting=ref(false);const folderPanelOpen=ref(false);const uploadInput=ref<HTMLInputElement|null>(null);const loadVersion={n:0};const {thumbs,load:loadThumbs,clear}=useResourceThumbs()
const uploading=ref(false);const uploadNotice=ref('');const uploadError=ref('')
const storageSummary=ref<{total_bytes:number;active_bytes:number;recycle_bin_bytes:number;total_count:number;active_count:number;recycle_bin_count:number}|null>(null)
const router=useRouter()
const galleryOpen=ref(false);const galleryLoading=ref(false);const galleryImages=ref<ResourceItem[]>([]);const galleryStartId=ref<number|null>(null);const galleryFolderId=ref<number|null>(null);let galleryRequest=0
const actionMenuOpen=ref(false);const actionType=ref<AssetActionMenuType>('image_ops');const genMenu=ref<GenerationTypeItem[]>([]);const hasTelaStation=ref(false);const genMenuLoaded=ref(false);const batchSingleTaskOpen=ref(false);const batchSingleTaskType=ref<GenerationTypeItem|null>(null);const batchTaskIds=ref<number[]>([]);const batchTaskResources=ref<ResourceItem[]>([]);const batchTaskMediaType=ref<AssetMediaType>('image');const batchTaskProvider=ref<'auto'|'comfyui'|'tela'>('auto');const actionNotice=ref('')
const cropDialog=ref(false);const cropRatio=ref('1:1');const cropping=ref(false);const cropRatios=[{value:'1:1',label:'方形'},{value:'4:3',label:'横向标准'},{value:'3:4',label:'竖向标准'},{value:'3:2',label:'横向照片'},{value:'2:3',label:'竖向照片'},{value:'16:9',label:'横屏'},{value:'9:16',label:'竖屏'},{value:'21:9',label:'超宽屏'}]
type ResizeMode='scale'|'max_edge'|'width'|'height'|'exact'
interface ResizeJobState {
  job_id: string
  status: 'queued' | 'running' | 'completed' | 'failed'
  total: number
  processed: number
  progress: number
  error?: string | null
  created: Array<{ id: number; filename: string; width?: number | null; height?: number | null }>
  failed: Array<{ resource_id: number; reason: string }>
}
const resizeDialog=ref(false);const resizeMode=ref<ResizeMode>('scale');const resizeScale=ref(50);const resizeEdge=ref(1024);const resizeWidth=ref(1024);const resizeHeight=ref(1024);const resizing=ref(false)
const resizeJob=ref<ResizeJobState|null>(null)
let resizePollTimer: ReturnType<typeof setTimeout> | null = null
function stopResizePoll() {
  if (resizePollTimer) {
    clearTimeout(resizePollTimer)
    resizePollTimer = null
  }
}
function scheduleResizePoll(jobId: string) {
  stopResizePoll()
  resizePollTimer = setTimeout(async () => {
    resizePollTimer = null
    try {
      const snap = await resourceApi.getBatchResizeJob(jobId)
      resizeJob.value = snap
      if (snap.status === 'queued' || snap.status === 'running') {
        scheduleResizePoll(jobId)
        return
      }
      if (snap.status === 'completed') {
        direction.value = ''
        media.value = 'image'
        await Promise.all([loadTree(), load(), loadStorageSummary()])
        if (snap.created.length) {
          selected.value = new Set(snap.created.map((item) => item.id))
        }
        actionNotice.value = `已完成批量缩放：生成 ${snap.created.length} 张图片${snap.failed.length ? `，${snap.failed.length} 张失败` : ''}`
        if (!snap.created.length && snap.failed.length) {
          toast.error(snap.failed.map((item) => `#${item.resource_id}：${item.reason}`).join('\n'))
        } else {
          toast.success(`批量缩放完成：${snap.created.length} 张`)
        }
        resizeJob.value = null
      } else if (snap.status === 'failed') {
        toast.error(snap.error || '批量缩放后台任务失败')
        resizeJob.value = null
      }
    } catch (e: any) {
      toast.error(e?.response?.data?.detail || e?.message || '查询批量缩放进度失败')
      resizeJob.value = null
    }
  }, 650)
}
const resizeModeLabels:Array<{value:ResizeMode;label:string;desc:string}>=[
  {value:'scale',label:'按比例',desc:'按原图百分比缩放'},
  {value:'max_edge',label:'限最长边',desc:'保持比例，长边对齐目标值'},
  {value:'width',label:'固定宽度',desc:'保持比例，按宽度计算高度'},
  {value:'height',label:'固定高度',desc:'保持比例，按高度计算宽度'},
  {value:'exact',label:'指定宽高',desc:'同时指定目标宽高像素'},
]
const scalePresets=[25,50,75,150,200]
const edgePresets=[512,720,1024,1280,1920,2048]
const selectedImageIds=computed(()=>[...selected.value].filter(id=>{const item=items.value.find(i=>i.id===id);return item?.media_type==='image'}))
const selectedVideoIds=computed(()=>[...selected.value].filter(id=>{const item=items.value.find(i=>i.id===id);return item?.media_type==='video'}))
const allLoadedSelected=computed(()=>items.value.length>0&&items.value.every(item=>selected.value.has(item.id)))
const actionMediaType=computed<AssetMediaType>(()=>['video_task','gen_from_video','tela_video'].includes(actionType.value)?'video':'image')
const activeActionIds=computed(()=>batchTaskIds.value.length?batchTaskIds.value:(actionMediaType.value==='video'?selectedVideoIds.value:selectedImageIds.value))
const activeActionResources=computed(()=>{if(batchTaskResources.value.length)return batchTaskResources.value;const idSet=new Set(activeActionIds.value);return items.value.filter(item=>idSet.has(item.id))})
const actionMenuTitle=computed(()=>{const count=activeActionIds.value.length;const single=count<=1;switch(actionType.value){case 'image_ops':return '图片操作（跳转生成）';case 'gen_video':return '图片生视频（跳转生成）';case 'single_image_video_task':return single?'单图生视频任务':'选择批量图生视频任务';case 'single_image_task':return single?'单图处理任务':'选择批量单图任务';case 'tela_image':return 'Tela 图片创作模式';case 'video_task':return single?'视频工作流 / Tela 处理':'选择批量视频任务';case 'tela_video':return 'Tela 视频处理模式';case 'gen_from_video':return '视频工作流（跳转生成）';default:return '选择操作'}})
const filteredGenMenu=computed(()=>filterGenerationTypesForAction(genMenu.value,actionType.value,hasTelaStation.value))
async function loadGenMenu(){if(genMenuLoaded.value&&genMenu.value.length)return;try{const [menu,stations]=await Promise.all([genTypeApi.menu(),http.get<Array<{id:number}>>('/tela/stations',{baseURL:'/api/v2'}).then(r=>r.data||[]).catch(()=>[])]);genMenu.value=flattenGenerationMenu(menu);hasTelaStation.value=stations.length>0;genMenuLoaded.value=true}catch{}}
function openActionMenu(type:AssetActionMenuType,explicitResource?:ResourceItem){actionType.value=type;batchTaskMediaType.value=['video_task','gen_from_video','tela_video'].includes(type)?'video':'image';batchTaskIds.value=explicitResource?[explicitResource.id]:[];batchTaskResources.value=explicitResource?[explicitResource]:[];actionMenuOpen.value=true;void loadGenMenu()}
function onDetailProcess(resource:ResourceItem,action:AssetActionMenuType){openActionMenu(action,resource)}
function pickGenType(item:GenerationTypeItem){const ids=[...activeActionIds.value];const resources=[...activeActionResources.value];if(!ids.length)return;actionMenuOpen.value=false;const mediaKind=actionMediaType.value;const hasComfy=mediaKind==='video'?hasComfyVideoInput(item):hasComfyImageInput(item);const isRouteAction=['image_ops','gen_video','gen_from_video'].includes(actionType.value);if(isRouteAction&&(hasComfy||(item.code==='mixed'&&mediaKind==='image'))){if(!batchTaskIds.value.length)selected.value=new Set();batchTaskIds.value=[];batchTaskResources.value=[];router.push({path:`/v2/generate/${item.code}`,query:{resource_ids:ids.join(','),media_type:mediaKind}});return}batchSingleTaskType.value=item;batchTaskIds.value=ids;batchTaskResources.value=resources;batchTaskMediaType.value=mediaKind;batchTaskProvider.value=(actionType.value==='tela_image'||actionType.value==='tela_video'||(!hasComfy&&item.code!=='mixed'&&supportsTelaForMedia(item,mediaKind)))?'tela':'auto';batchSingleTaskOpen.value=true}
function closeBatchTaskModal(){batchSingleTaskOpen.value=false;batchSingleTaskType.value=null;batchTaskIds.value=[];batchTaskResources.value=[]}
function batchSingleTaskCreated(result:{batchId:number;enqueued:number;invalid:number}){closeBatchTaskModal();selected.value=new Set();actionNotice.value=`批次 #${result.batchId} 已创建：${result.enqueued} 个任务已入队${result.invalid?`，${result.invalid} 个任务参数无效`:''}`}
function openCrop(){if(!selectedImageIds.value.length)return;cropRatio.value='1:1';cropDialog.value=true}
async function batchCrop(){if(!selectedImageIds.value.length||cropping.value)return;cropping.value=true;actionNotice.value='';try{const result=await resourceApi.batchCrop(selectedImageIds.value,cropRatio.value);cropDialog.value=false;direction.value='';media.value='image';await Promise.all([loadTree(),load(),loadStorageSummary()]);selected.value=new Set(result.created.map(item=>item.id));actionNotice.value=`已按 ${cropRatio.value} 裁剪生成 ${result.created.length} 张图片${result.failed.length?`，${result.failed.length} 张失败`:''}`;if(!result.created.length&&result.failed.length)toast.error(result.failed.map(item=>`#${item.resource_id}：${item.reason}`).join('\n'))}catch(e:any){toast.error(e?.response?.data?.detail||e?.message||'批量裁剪失败')}finally{cropping.value=false}}
function openResize(){if(!selectedImageIds.value.length)return;resizeDialog.value=true}
async function batchResize(){
  if(!selectedImageIds.value.length||resizing.value)return
  resizing.value=true;actionNotice.value=''
  try{
    const payload={
      resource_ids:selectedImageIds.value,
      mode:resizeMode.value,
      scale_percent:resizeMode.value==='scale'?Number(resizeScale.value):undefined,
      max_edge:resizeMode.value==='max_edge'?Number(resizeEdge.value):undefined,
      width:(resizeMode.value==='width'||resizeMode.value==='exact')?Number(resizeWidth.value):undefined,
      height:(resizeMode.value==='height'||resizeMode.value==='exact')?Number(resizeHeight.value):undefined,
    }
    const job=await resourceApi.batchResizeAsync(payload)
    resizeDialog.value=false
    resizeJob.value=job
    selected.value=new Set()
    actionNotice.value=`已提交后台批量缩放（共 ${job.total} 张），可继续操作界面…`
    if(job.status==='completed'){
      direction.value='';media.value='image'
      await Promise.all([loadTree(),load(),loadStorageSummary()])
      resizeJob.value=null
    }else{
      scheduleResizePoll(job.job_id)
    }
  }catch(e:any){toast.error(e?.response?.data?.detail||e?.message||'批量缩放失败')}
  finally{resizing.value=false}
}
async function mergeVideos(){if(selectedVideoIds.value.length<2)return;if(!(await confirmDialog({title:'合并视频',message:`确认合并选中的 ${selectedVideoIds.value.length} 个视频？\n按选中顺序拼接，保存为新视频。`,confirmText:'开始合并'})))return;try{const result=await resourceApi.mergeVideos(selectedVideoIds.value);toast.success(`合并完成：${result.filename}`);selected.value=new Set();await Promise.all([load(),loadTree(),loadStorageSummary()])}catch(e:any){toast.error(e?.response?.data?.detail||e?.message||'合并失败')}}
const flat=computed(()=>flattenFolders(tree.value));const current=computed(()=>flat.value.find(v=>v.id===currentId.value));const normalFolder=computed(()=>current.value?.folder_type==='normal')
/** 可作为移动目标的目录（排除当前目录及其所有后代，仅 normal 类型） */
const movableFolderTargets = computed(() => {
  if (!current.value) return []
  const currentId = current.value.id
  const collectDescendants = (id: number): Set<number> => {
    const result = new Set<number>()
    const stack = [id]
    while (stack.length) {
      const fid = stack.pop()!
      for (const f of flat.value) {
        if (f.parent_id === fid && !result.has(f.id)) { result.add(f.id); stack.push(f.id) }
      }
    }
    return result
  }
  const exclude = new Set<number>([currentId, ...collectDescendants(currentId)])
  return flat.value.filter(f => !exclude.has(f.id) && f.folder_type === 'normal')
})
function expandAncestors(id:number|null){const next=new Set(expanded.value);let node=flat.value.find(v=>v.id===id);while(node?.parent_id){next.add(node.parent_id);node=flat.value.find(v=>v.id===node?.parent_id)}expanded.value=next}
async function loadTree(defaultToday=false){tree.value=await resourceFolderApi.tree();if(defaultToday||!flat.value.some(v=>v.id===currentId.value)){const key=`task_results:${localDateKey()}`;currentId.value=flat.value.find(v=>v.system_key===key)?.id??flat.value.find(v=>v.system_key==='task_results')?.id??flat.value[0]?.id??null;expandAncestors(currentId.value)}}
async function load(reset=true){const myRequest=loadVersion.n+1;loadVersion.n=myRequest;reset?loading.value=true:loadingMore.value=true;try{if(reset){items.value=[];clear()}const page=await resourceApi.list({folder_id:currentId.value||undefined,media_type:media.value||undefined,direction:direction.value||undefined,keyword:keyword.value||undefined,limit:PAGE,offset:reset?0:items.value.length});if(myRequest!==loadVersion.n)return;const unique=new Map<number,ResourceItem>();for(const item of items.value)unique.set(item.id,item);for(const item of page as ResourceItem[])unique.set(item.id,item);items.value=Array.from(unique.values());hasMore.value=page.length===PAGE;void loadThumbs(page,!reset)}finally{if(myRequest===loadVersion.n){loading.value=false;loadingMore.value=false}}}
function formatBytes(value:number){if(value<=0)return'0 B';const units=['B','KB','MB','GB','TB'];const index=Math.min(Math.floor(Math.log(value)/Math.log(1024)),units.length-1);const amount=value/1024**index;return`${amount.toFixed(index===0?0:amount>=100?0:amount>=10?1:2)} ${units[index]}`}
async function loadStorageSummary(){try{storageSummary.value=await resourceApi.storageSummary()}catch{storageSummary.value=null}}
async function refreshLibrary(){if(loading.value||loadingMore.value)return;await Promise.all([loadTree(),load(),loadStorageSummary()])}
const purgingMissing=ref(false)
async function purgeMissingResources(){
  if(purgingMissing.value)return
  purgingMissing.value=true
  try{
    const scan=await resourceApi.scanMissing()
    if(!scan.total){actionNotice.value='未发现失效资源（所有素材文件都在）';return}
    const ok=await confirmDialog({title:'清理失效资源',message:`发现 ${scan.total} 条失效资源（主文件已丢失）。\n\n将移除这些死记录；仍被镜头版本(Take)引用的会转入回收站。\n示例：${scan.items.slice(0,3).map(i=>'#'+i.id+(i.in_take?'(镜头引用→回收站)':'')).join('、')}\n\n确认清理？`,confirmText:'确认清理',tone:'danger'})
    if(!ok)return
    const res=await resourceApi.purgeMissing()
    actionNotice.value=`清理完成：移除 ${res.removed} 条死记录、${res.archived} 条转入回收站${res.detached_task_links?`、解除 ${res.detached_task_links} 条任务关联`:''}`
    selected.value=new Set();clear();
    await Promise.all([load(),loadStorageSummary()])
  }catch(e){uploadError.value=(e as Error).message||'清理失效资源失败'}
  finally{purgingMissing.value=false}
}
async function loadGalleryFolder(folderId:number|null,startId?:number){
  const request=++galleryRequest
  galleryFolderId.value=folderId;galleryOpen.value=true;galleryLoading.value=true;galleryImages.value=[];galleryStartId.value=null;actionNotice.value='';uploadError.value=''
  try{
    const images:ResourceItem[]=[];const seen=new Set<number>();const limit=200
    for(let offset=0;;offset+=limit){
      const page=await resourceApi.list({folder_id:folderId||undefined,media_type:'image',direction:direction.value||undefined,keyword:keyword.value||undefined,limit,offset}) as ResourceItem[]
      if(request!==galleryRequest)return
      for(const item of page)if(!seen.has(item.id)){seen.add(item.id);images.push(item)}
      if(page.length<limit)break
    }
    if(request!==galleryRequest)return
    galleryImages.value=images
    galleryStartId.value=startId??selectedImageIds.value.find(id=>seen.has(id))??images[0]?.id??null
  }catch(e:any){uploadError.value=e?.response?.data?.detail||e?.message||'读取图片失败'}
  finally{if(request===galleryRequest)galleryLoading.value=false}
}
function openGallery(startId?:number){void loadGalleryFolder(currentId.value,startId)}
function changeGalleryFolder(folderId:number|null){void loadGalleryFolder(folderId)}
function toggle(id:number){const next=new Set(expanded.value);next.has(id)?next.delete(id):next.add(id);expanded.value=next}function choose(id:number){currentId.value=id;selected.value=new Set();folderPanelOpen.value=false}function select(id:number){const next=new Set(selected.value);next.has(id)?next.delete(id):next.add(id);selected.value=next}
function toggleSelectAll(){selected.value=allLoadedSelected.value?new Set():new Set(items.value.map(item=>item.id))}
function openCreate(){editing.value=false;folderName.value='';folderDialog.value=true}function openRename(){if(!normalFolder.value)return;editing.value=true;folderName.value=current.value?.name||'';folderDialog.value=true}
const moveFolderDialog=ref(false)
const moveFolderTargetStr=ref('')
const movingFolder=ref(false)
function openMoveFolder(){if(!normalFolder.value||!currentId.value)return;moveFolderTargetStr.value='';moveFolderDialog.value=true}
async function moveFolderConfirm(){
  if(!currentId.value||movingFolder.value)return
  const movingFolderId=currentId.value
  const parentId=moveFolderTargetStr.value===''?null:Number(moveFolderTargetStr.value)
  movingFolder.value=true
  actionNotice.value=''
  try{
    await resourceFolderApi.patch(movingFolderId,{parent_id:parentId,move:true})
    moveFolderDialog.value=false
    await loadTree()
    if(parentId){currentId.value=parentId;expandAncestors(parentId)}
    await load()
    actionNotice.value=`目录“${flat.value.find(folder=>folder.id===movingFolderId)?.name||'所选目录'}”已移动`
  }catch(e:any){toast.error(e?.response?.data?.detail||e?.message||'移动失败')}
  finally{movingFolder.value=false}
}
async function saveFolder(){if(!folderName.value.trim())return;if(editing.value&&currentId.value)await resourceFolderApi.patch(currentId.value,{name:folderName.value});else await resourceFolderApi.create({name:folderName.value,parent_id:normalFolder.value?currentId.value:null});folderDialog.value=false;await loadTree()}
async function deleteFolder(){if(!normalFolder.value||!currentId.value||!(await confirmDialog({title:'删除目录',message:`删除空目录“${current.value?.name}”？\n目录中存在素材或子目录时不能删除。`,confirmText:'删除',tone:'danger'})))return;try{await resourceFolderApi.delete(currentId.value);toast.success('目录已删除');await loadTree(true);await load()}catch(e:any){toast.error(e?.response?.data?.detail||e?.message||'删除目录失败')}}
function openMove(id?:number){if(id)selected.value=new Set([id]);if(!selected.value.size)return;moveTarget.value=currentId.value;moveDialog.value=true}async function move(){await resourceApi.batchMove([...selected.value],moveTarget.value);moveDialog.value=false;selected.value=new Set();await loadTree();await load()}
function openUploadPicker(){uploadError.value='';uploadNotice.value='';uploadInput.value?.click()}
async function uploadFiles(files:FileList|null){
  if(!files?.length)return
  const oversized=[...files].find(file=>file.size>MAX_UPLOAD_SIZE)
  if(oversized){uploadNotice.value='';uploadError.value=`文件“${oversized.name}”超过 2GB 上限`;if(uploadInput.value)uploadInput.value.value='';return}
  uploading.value=true;uploadError.value='';uploadNotice.value=''
  const uploaded:number[]=[]
  try{
    for(const file of [...files]){
      const type=file.type.startsWith('video/')?'video':file.type.startsWith('audio/')?'audio':'image'
      const saved=await resourceApi.upload(file,type,'input') as ResourceItem
      if(currentId.value&&saved.folder_id!==currentId.value)await resourceApi.move(saved.id,currentId.value)
      uploaded.push(saved.id)
    }
    direction.value='';keyword.value=''
    await Promise.all([loadTree(),load(),loadStorageSummary()])
    selected.value=new Set(uploaded)
    uploadNotice.value=`已上传 ${uploaded.length} 个素材`
  }catch(e:any){uploadError.value=e?.response?.data?.detail||e?.message||'上传失败，请重试'}
  finally{uploading.value=false;if(uploadInput.value)uploadInput.value.value=''}
}
async function batchDelete(){if(!selected.value.size)return;deleting.value=true;try{const result=await resourceApi.batchDelete([...selected.value]);const msg=`已移入回收站 ${result.deleted} 项${result.failed?.length?`，${result.failed.length} 项失败`:''}`;toast.success(msg);selected.value=new Set();await Promise.all([loadTree(),load(),loadStorageSummary()])}catch(e:any){toast.error(e?.response?.data?.detail||e?.message||'删除失败')}finally{deleting.value=false}}
const viewMode=ref<'grid'|'compact'|'list'>((['grid','compact','list'].includes(localStorage.getItem('v2-asset-view-mode')||'')?localStorage.getItem('v2-asset-view-mode'):'grid') as 'grid'|'compact'|'list')
function setViewMode(mode:'grid'|'compact'|'list'){viewMode.value=mode;localStorage.setItem('v2-asset-view-mode',mode)}
const mediaTabs=[{value:'',label:'全部'},{value:'image',label:'图片'},{value:'video',label:'视频'},{value:'audio',label:'音频'}] as const
const directionTabs=[{value:'',label:'全部来源'},{value:'input',label:'上传'},{value:'output',label:'生成'}] as const
function pickMedia(val:string){if(media.value===val)return;media.value=val;void load()}
function pickDirection(val:string){if(direction.value===val)return;direction.value=val;void load()}
const mobileMoreActionsOpen=ref(false)
const ctxMenu=ref<{open:boolean;x:number;y:number;title:string;items:ContextMenuItem[]}>({open:false,x:0,y:0,title:'',items:[]})
async function downloadResource(item:ResourceItem){
  try{
    const r=await fetch(resourceApi.fileUrl(item.id),{headers:{Authorization:`Bearer ${getAccessToken()||''}`}})
    if(!r.ok)return
    const blob=await r.blob()
    const url=URL.createObjectURL(blob)
    const link=document.createElement('a')
    link.href=url
    link.download=item.filename||`resource-${item.id}`
    document.body.appendChild(link)
    link.click()
    link.remove()
    setTimeout(()=>URL.revokeObjectURL(url),1000)
  }catch{toast.error('下载失败')}
}
async function deleteSingleResource(item:ResourceItem){
  if(!(await confirmDialog({title:'移入回收站',message:`将“${item.filename}”移入回收站？`,confirmText:'移入回收站',tone:'danger'})))return
  try{
    await resourceApi.delete(item.id)
    const next=new Set(selected.value);next.delete(item.id);selected.value=next
    toast.success('已移入回收站')
    await Promise.all([loadTree(),load(),loadStorageSummary()])
  }catch(e:any){toast.error(e?.response?.data?.detail||e?.message||'删除失败')}
}
function openItemContextMenu(item:ResourceItem,ev:MouseEvent){
  const isBatch=selected.value.has(item.id)&&selected.value.size>1
  if(!isBatch&&!selected.value.has(item.id)){
    selected.value=new Set([item.id])
  }
  const menuItems:ContextMenuItem[]=[]
  if(isBatch){
    menuItems.push({key:'move',icon:'📁',label:'批量移动到目录…',action:()=>openMove()})
    if(selectedImageIds.value.length){
      const n=selectedImageIds.value.length
      menuItems.push(
        {key:'div-img',divider:true},
        {key:'b-img-task',icon:'✨',label:`批量单图任务 (${n})`,accent:true,action:()=>openActionMenu('single_image_task')},
        {key:'b-i2v',icon:'🎬',label:`批量图生视频 (${n})`,accent:true,action:()=>openActionMenu('single_image_video_task')},
        {key:'b-tela-img',icon:'⚡',label:`Tela 批量生成 (${n})`,action:()=>openActionMenu('tela_image')},
        {key:'b-crop',icon:'✂',label:`批量裁剪 (${n})`,action:()=>openCrop()},
        {key:'b-resize',icon:'↔',label:`批量缩放 (${n})`,action:()=>openResize()},
      )
    }
    if(selectedVideoIds.value.length){
      const n=selectedVideoIds.value.length
      menuItems.push(
        {key:'div-vid',divider:true},
        {key:'b-vid-task',icon:'🎬',label:`批量视频任务 (${n})`,accent:true,action:()=>openActionMenu('video_task')},
        {key:'b-tela-vid',icon:'⚡',label:`Tela 批量视频 (${n})`,action:()=>openActionMenu('tela_video')},
      )
      if(n>=2){
        menuItems.push({key:'b-merge',icon:'🎞',label:`合并选中视频 (${n})`,action:()=>void mergeVideos()})
      }
    }
    menuItems.push(
      {key:'div-end',divider:true},
      {key:'clear-sel',icon:'✕',label:'取消全部选中',action:()=>{selected.value=new Set()}},
      {key:'b-del',icon:'🗑',label:`批量移入回收站 (${selected.value.size})`,danger:true,disabled:deleting.value,action:()=>void batchDelete()},
    )
    ctxMenu.value={open:true,x:ev.clientX,y:ev.clientY,title:`已选 ${selected.value.size} 项素材`,items:menuItems}
    return
  }

  menuItems.push(
    {key:'detail',icon:'👁',label:item.direction==='output'?'查看详情与提示词':'查看详情 / 预览',action:()=>{detail.value=item}},
    ...(item.media_type==='image'?[{key:'gallery',icon:'🖼',label:'画廊大图浏览',action:()=>openGallery(item.id)}]:[]),
    {key:'download',icon:'⬇',label:'下载原文件',action:()=>void downloadResource(item)},
  )
  if(item.media_type==='image'){
    menuItems.push(
      {key:'div-i',divider:true},
      {key:'i-task',icon:'✨',label:'单图处理任务',accent:true,action:()=>openActionMenu('single_image_task',item)},
      {key:'i-vid',icon:'🎬',label:'单图生视频任务',accent:true,action:()=>openActionMenu('single_image_video_task',item)},
      {key:'i-tela',icon:'⚡',label:'Tela 图片创作',action:()=>openActionMenu('tela_image',item)},
      {key:'i-crop',icon:'✂',label:'裁剪图片',action:()=>{selected.value=new Set([item.id]);openCrop()}},
      {key:'i-resize',icon:'↔',label:'缩放图片',action:()=>{selected.value=new Set([item.id]);openResize()}},
      {key:'i-jump-img',icon:'↗',label:'跳转生图工作流',action:()=>openActionMenu('image_ops',item)},
      {key:'i-jump-vid',icon:'↗',label:'跳转生视频工作流',action:()=>openActionMenu('gen_video',item)},
    )
  }else if(item.media_type==='video'){
    menuItems.push(
      {key:'div-v',divider:true},
      {key:'v-task',icon:'🎬',label:'视频工作流处理',accent:true,action:()=>openActionMenu('video_task',item)},
      {key:'v-tela',icon:'⚡',label:'Tela 视频处理',action:()=>openActionMenu('tela_video',item)},
      {key:'v-jump',icon:'↗',label:'跳转视频工作流',action:()=>openActionMenu('gen_from_video',item)},
    )
  }
  menuItems.push(
    {key:'div-m',divider:true},
    {key:'move-one',icon:'📁',label:'移动到目录…',action:()=>openMove(item.id)},
    {key:'toggle-sel',icon:'☑',label:selected.value.has(item.id)?'取消选中':'加入选中',action:()=>select(item.id)},
    {key:'del-one',icon:'🗑',label:'移入回收站',danger:true,action:()=>void deleteSingleResource(item)},
  )
  ctxMenu.value={open:true,x:ev.clientX,y:ev.clientY,title:item.filename||`素材 #${item.id}`,items:menuItems}
}
function openFolderContextMenu(node:FolderNode,ev:MouseEvent){
  choose(node.id)
  const isNormal=node.folder_type==='normal'
  const menuItems:ContextMenuItem[]=[
    {key:'f-open',icon:'📂',label:'打开目录',action:()=>choose(node.id)},
    {key:'f-upload',icon:'↑',label:'上传素材到此目录',accent:true,action:()=>openUploadPicker()},
    {key:'f-create',icon:'＋',label:isNormal?'新建子目录':'新建目录',action:()=>openCreate()},
  ]
  if(isNormal){
    menuItems.push(
      {key:'f-div',divider:true},
      {key:'f-rename',icon:'✎',label:'重命名目录',action:()=>openRename()},
      {key:'f-move',icon:'📁',label:'移动目录…',action:()=>openMoveFolder()},
      {key:'f-del',icon:'🗑',label:'删除空目录',danger:true,action:()=>void deleteFolder()},
    )
  }
  ctxMenu.value={open:true,x:ev.clientX,y:ev.clientY,title:`目录：${node.name}`,items:menuItems}
}
let bootInitializing=true
onMounted(async()=>{try{await loadTree(true);await Promise.all([load(),loadStorageSummary()])}finally{bootInitializing=false}});onBeforeUnmount(()=>{stopResizePoll();if(searchTimer)clearTimeout(searchTimer)});watch(currentId,()=>{if(!bootInitializing)void load()});let searchTimer:ReturnType<typeof setTimeout>|null=null;watch(keyword,()=>{if(searchTimer)clearTimeout(searchTimer);searchTimer=setTimeout(()=>void load(),350)})
</script>
<template>
  <div class="v2-page asset-library-page">
    <div class="v2-page-heading heading">
      <div class="heading-copy">
        <div class="heading-title-row">
          <h1>素材库</h1>
          <span v-if="storageSummary" class="storage-pill" title="包含素材库和回收站中的素材文件，不重复计算相同存储文件">
            <b>{{ formatBytes(storageSummary.total_bytes) }}</b>
            <small>在库 {{ formatBytes(storageSummary.active_bytes) }} · {{ storageSummary.total_count }} 项</small>
          </span>
        </div>
        <p class="heading-sub">{{ current?.name || '目录' }} · 已加载 {{ items.length }} 项 · 单文件上限 2GB</p>
        <p v-if="uploadNotice" class="upload-notice" role="status">{{ uploadNotice }}</p>
        <p v-if="actionNotice" class="upload-notice" role="status">{{ actionNotice }}</p>
        <div v-if="resizeJob" class="resize-job-banner" role="status">
          <span>🖼 正在后台缩放图片：{{ resizeJob.processed }} / {{ resizeJob.total }}（{{ resizeJob.progress }}%）</span>
          <div class="rj-track"><div class="rj-fill" :style="{ width: `${resizeJob.progress}%` }" /></div>
        </div>
        <p v-if="uploadError" class="upload-error" role="alert">{{ uploadError }}</p>
      </div>

      <div class="head-actions">
        <input ref="uploadInput" type="file" multiple accept="image/*,video/*,audio/*" hidden @change="uploadFiles(($event.target as HTMLInputElement).files)" />
        <V2Button variant="primary" :disabled="uploading" @click="openUploadPicker">{{ uploading ? '上传中…' : '上传素材' }}</V2Button>
        <V2Button variant="ghost" @click="openCreate">新建目录</V2Button>
        <V2Button variant="ghost" :disabled="galleryLoading" @click="openGallery()">{{ galleryLoading ? '读取中…' : '图片浏览' }}</V2Button>
        <V2Button variant="ghost" class="desktop-only-btn" :disabled="loading || loadingMore" @click="refreshLibrary">{{ loading ? '刷新中…' : '刷新' }}</V2Button>
        <V2Button variant="ghost" class="desktop-only-btn" :disabled="purgingMissing" @click="purgeMissingResources">{{ purgingMissing ? '清理中…' : '清理失效' }}</V2Button>
        <button type="button" class="m-more-btn" aria-label="更多管理操作" @click="mobileMoreActionsOpen = true">⋯</button>
      </div>
    </div>

    <div class="library">
      <GlassCard padding="sm" class="folder-panel">
        <div class="folder-tools">
          <b>目录</b>
          <button type="button" @click="expanded = new Set(flat.map(v => v.id))">展开</button>
          <button type="button" @click="expanded = new Set()">折叠</button>
        </div>
        <FolderTree :tree="tree" :current-id="currentId" :expanded="expanded" @select="choose" @toggle="toggle" @contextmenu="openFolderContextMenu" />
        <div v-if="normalFolder" class="folder-actions">
          <V2Button variant="ghost" @click="openRename">重命名</V2Button>
          <V2Button variant="ghost" @click="openMoveFolder">移动</V2Button>
          <V2Button variant="danger" @click="deleteFolder">删除</V2Button>
        </div>
      </GlassCard>

      <main class="library-main">
        <button type="button" class="mobile-folder-bar" @click="folderPanelOpen = true">
          <span class="mfb-left">
            <StudioIcon name="assets" :size="15" />
            <b>{{ current?.name || '选择目录' }}</b>
            <small v-if="current">{{ current.resource_count }} 项</small>
          </span>
          <span class="mfb-right">切换目录 <StudioIcon name="chevron" :size="14" /></span>
        </button>

        <GlassCard padding="sm" class="filter-card">
          <div class="filter-top-row">
            <div class="search-box">
              <StudioIcon name="search" :size="15" />
              <input v-model="keyword" type="search" placeholder="搜索文件名…" aria-label="搜索素材文件名" />
              <button v-if="keyword" type="button" class="search-clear" aria-label="清空搜索" @click="keyword = ''">
                <StudioIcon name="close" :size="12" />
              </button>
            </div>

            <div class="toolbar-right">
              <div class="view-switch" role="group" aria-label="视图模式">
                <button type="button" :class="{ on: viewMode === 'grid' }" title="标准网格" @click="setViewMode('grid')">标准</button>
                <button type="button" :class="{ on: viewMode === 'compact' }" title="紧凑网格" @click="setViewMode('compact')">紧凑</button>
                <button type="button" :class="{ on: viewMode === 'list' }" title="列表视图" @click="setViewMode('list')">列表</button>
              </div>
              <button
                type="button"
                class="select-all-btn"
                :class="{ on: allLoadedSelected }"
                :disabled="loading || !items.length"
                @click="toggleSelectAll"
              >
                {{ allLoadedSelected ? '取消全选' : '全选' }}
              </button>
            </div>
          </div>

          <div class="filter-chips-row">
            <div class="chip-group" role="group" aria-label="媒体类型筛选">
              <button
                v-for="tab in mediaTabs"
                :key="tab.value"
                type="button"
                :class="{ on: media === tab.value }"
                @click="pickMedia(tab.value)"
              >
                {{ tab.label }}
              </button>
            </div>
            <div class="chip-divider" />
            <div class="chip-group" role="group" aria-label="素材来源筛选">
              <button
                v-for="tab in directionTabs"
                :key="tab.value"
                type="button"
                :class="{ on: direction === tab.value }"
                @click="pickDirection(tab.value)"
              >
                {{ tab.label }}
              </button>
            </div>
          </div>
        </GlassCard>

        <div class="resource-grid" :class="`mode-${viewMode}`">
          <ResourceCard
            v-for="item in items"
            :key="item.id"
            :item="item"
            :thumb="thumbs[item.id]"
            :selected="selected.has(item.id)"
            :layout="viewMode"
            @open="detail = item"
            @select="select(item.id)"
            @contextmenu="openItemContextMenu(item, $event)"
          />
          <p v-if="!items.length && !loading" class="empty">当前目录没有符合条件的素材</p>
        </div>

        <div class="load-more">
          <V2Button v-if="hasMore" :disabled="loadingMore" @click="load(false)">{{ loadingMore ? '加载中…' : '加载更多' }}</V2Button>
        </div>
      </main>
    </div>

    <div v-if="selected.size" class="floating-bar">
      <div class="fb-head">
        <span class="fb-count">
          已选 <b>{{ selected.size }}</b> 项
          <small v-if="selectedImageIds.length && selectedVideoIds.length">({{ selectedImageIds.length }}图 / {{ selectedVideoIds.length }}视频)</small>
        </span>
        <div class="fb-head-ops">
          <button type="button" class="fb-danger" :disabled="deleting" @click="batchDelete">{{ deleting ? '删除中…' : '回收站' }}</button>
          <button type="button" class="fb-clear" aria-label="取消选择" @click="selected = new Set()"><StudioIcon name="close" :size="14" /></button>
        </div>
      </div>

      <div class="fb-actions">
        <button type="button" @click="openMove()">移动目录</button>
        <template v-if="selectedImageIds.length">
          <button type="button" class="fb-primary" @click="openActionMenu('single_image_task')">{{ selectedImageIds.length === 1 ? '单图任务' : '批量生图' }}</button>
          <button type="button" class="fb-primary" @click="openActionMenu('single_image_video_task')">{{ selectedImageIds.length === 1 ? '图生视频' : '批量图生视频' }}</button>
          <button type="button" class="fb-accent" @click="openActionMenu('tela_image')">Tela 生成</button>
          <button type="button" @click="openCrop">{{ selectedImageIds.length === 1 ? '裁剪' : '批量裁剪' }}</button>
          <button type="button" @click="openResize">{{ selectedImageIds.length === 1 ? '缩放' : '批量缩放' }}</button>
          <button type="button" @click="openActionMenu('image_ops')">跳转生图</button>
          <button type="button" @click="openActionMenu('gen_video')">跳转生视频</button>
        </template>
        <template v-if="selectedVideoIds.length">
          <button type="button" class="fb-primary" @click="openActionMenu('video_task')">{{ selectedVideoIds.length === 1 ? '视频处理' : '批量视频任务' }}</button>
          <button type="button" class="fb-accent" @click="openActionMenu('tela_video')">Tela 视频</button>
          <button type="button" @click="openActionMenu('gen_from_video')">跳转视频工作流</button>
          <button v-if="selectedVideoIds.length >= 2" type="button" @click="mergeVideos">合并视频</button>
        </template>
      </div>
    </div>

    <!-- Mobile Folder Drawer -->
    <GlassDrawer :open="folderPanelOpen" title="切换素材目录" @close="folderPanelOpen = false">
      <div class="m-folder-drawer">
        <div class="folder-tools">
          <b>全部目录</b>
          <button type="button" @click="expanded = new Set(flat.map(v => v.id))">全部展开</button>
          <button type="button" @click="expanded = new Set()">全部折叠</button>
        </div>
        <FolderTree :tree="tree" :current-id="currentId" :expanded="expanded" @select="choose" @toggle="toggle" @contextmenu="openFolderContextMenu" />
        <div class="m-folder-drawer-ops">
          <V2Button variant="primary" @click="folderPanelOpen = false; openCreate()">新建目录</V2Button>
          <template v-if="normalFolder">
            <V2Button variant="ghost" @click="folderPanelOpen = false; openRename()">重命名</V2Button>
            <V2Button variant="ghost" @click="folderPanelOpen = false; openMoveFolder()">移动目录</V2Button>
            <V2Button variant="danger" @click="folderPanelOpen = false; deleteFolder()">删除目录</V2Button>
          </template>
        </div>
      </div>
    </GlassDrawer>

    <!-- Mobile More Library Actions Drawer -->
    <GlassDrawer :open="mobileMoreActionsOpen" title="素材库管理" @close="mobileMoreActionsOpen = false">
      <div class="m-more-actions">
        <V2Button variant="ghost" :disabled="loading || loadingMore" @click="mobileMoreActionsOpen = false; refreshLibrary()">
          {{ loading ? '刷新中…' : '刷新目录与列表' }}
        </V2Button>
        <V2Button variant="ghost" :disabled="purgingMissing" @click="mobileMoreActionsOpen = false; purgeMissingResources()">
          {{ purgingMissing ? '扫描清理中…' : '扫描并清理失效资源' }}
        </V2Button>
        <V2Button variant="ghost" @click="mobileMoreActionsOpen = false; openCreate()">新建子目录</V2Button>
      </div>
    </GlassDrawer>

    <ResourceDetailDrawer :open="!!detail" :resource="detail" @close="detail = null" @deleted="load(); loadTree(); loadStorageSummary()" @process="onDetailProcess" />
    <GlassDrawer :open="folderDialog" :title="editing ? '重命名目录' : '新建目录'" @close="folderDialog = false">
      <V2Field label="目录名称" required><input v-model="folderName" @keyup.enter="saveFolder" /></V2Field>
      <div class="drawer-actions"><V2Button variant="primary" @click="saveFolder">保存</V2Button></div>
    </GlassDrawer>
    <GlassDrawer :open="moveDialog" title="移动素材" @close="moveDialog = false">
      <V2Field label="目标目录">
        <select v-model="moveTarget">
          <option v-for="folder in flat" :key="folder.id" :value="folder.id">{{ '　'.repeat(folder.depth) }}{{ folder.name }}</option>
        </select>
      </V2Field>
      <div class="drawer-actions"><V2Button variant="primary" @click="move">确认移动</V2Button></div>
    </GlassDrawer>
    <GlassDrawer :open="cropDialog" title="批量裁剪图片" @close="cropDialog = false">
      <p class="crop-hint">将 {{ selectedImageIds.length }} 张图片按相同比例居中裁剪。原图会保留，裁剪结果保存到原目录。</p>
      <div class="crop-ratios">
        <button v-for="ratio in cropRatios" :key="ratio.value" type="button" :class="{ active: cropRatio === ratio.value }" :disabled="cropping" @click="cropRatio = ratio.value">
          <b>{{ ratio.value }}</b><span>{{ ratio.label }}</span>
        </button>
      </div>
      <div class="drawer-actions">
        <V2Button variant="ghost" :disabled="cropping" @click="cropDialog = false">取消</V2Button>
        <V2Button variant="primary" :disabled="cropping" @click="batchCrop">{{ cropping ? '裁剪中…' : `裁剪 ${selectedImageIds.length} 张图片` }}</V2Button>
      </div>
    </GlassDrawer>
    <GlassDrawer :open="resizeDialog" title="批量缩放图片" @close="resizeDialog = false">
      <p class="crop-hint">将 {{ selectedImageIds.length }} 张图片按同一规格缩放。原图保留，新图保存到原目录。</p>
      <div class="resize-modes">
        <button v-for="m in resizeModeLabels" :key="m.value" type="button" :class="{ active: resizeMode === m.value }" :disabled="resizing" @click="resizeMode = m.value">
          <b>{{ m.label }}</b><span>{{ m.desc }}</span>
        </button>
      </div>
      <div v-if="resizeMode === 'scale'" class="resize-panel">
        <div class="resize-presets">
          <button v-for="pct in scalePresets" :key="pct" type="button" :class="{ active: resizeScale === pct }" :disabled="resizing" @click="resizeScale = pct">{{ pct }}%</button>
        </div>
        <V2Field label="自定义比例（%）"><input v-model.number="resizeScale" type="number" min="1" max="800" step="5" :disabled="resizing" /></V2Field>
      </div>
      <div v-else-if="resizeMode === 'max_edge'" class="resize-panel">
        <div class="resize-presets">
          <button v-for="px in edgePresets" :key="px" type="button" :class="{ active: resizeEdge === px }" :disabled="resizing" @click="resizeEdge = px">{{ px }}px</button>
        </div>
        <V2Field label="最长边像素（px）"><input v-model.number="resizeEdge" type="number" min="1" max="8192" step="16" :disabled="resizing" /></V2Field>
      </div>
      <div v-else-if="resizeMode === 'width'" class="resize-panel">
        <div class="resize-presets">
          <button v-for="px in edgePresets" :key="px" type="button" :class="{ active: resizeWidth === px }" :disabled="resizing" @click="resizeWidth = px">{{ px }}px</button>
        </div>
        <V2Field label="目标宽度（px）"><input v-model.number="resizeWidth" type="number" min="1" max="8192" step="16" :disabled="resizing" /></V2Field>
      </div>
      <div v-else-if="resizeMode === 'height'" class="resize-panel">
        <div class="resize-presets">
          <button v-for="px in edgePresets" :key="px" type="button" :class="{ active: resizeHeight === px }" :disabled="resizing" @click="resizeHeight = px">{{ px }}px</button>
        </div>
        <V2Field label="目标高度（px）"><input v-model.number="resizeHeight" type="number" min="1" max="8192" step="16" :disabled="resizing" /></V2Field>
      </div>
      <div v-else class="resize-panel resize-exact">
        <V2Field label="宽度（px）"><input v-model.number="resizeWidth" type="number" min="1" max="8192" step="16" :disabled="resizing" /></V2Field>
        <V2Field label="高度（px）"><input v-model.number="resizeHeight" type="number" min="1" max="8192" step="16" :disabled="resizing" /></V2Field>
      </div>
      <div class="drawer-actions">
        <V2Button variant="ghost" :disabled="resizing" @click="resizeDialog = false">取消</V2Button>
        <V2Button variant="primary" :disabled="resizing" @click="batchResize">{{ resizing ? '缩放中…' : `缩放 ${selectedImageIds.length} 张图片` }}</V2Button>
      </div>
    </GlassDrawer>
    <GlassDrawer :open="moveFolderDialog" :title="`移动目录：${current?.name || ''}`" @close="moveFolderDialog = false">
      <p class="move-folder-hint">选择新的父目录（不能选自身或子目录）：</p>
      <select v-model="moveFolderTargetStr" class="folder-select" :disabled="movingFolder">
        <option value="">— 顶层（无父目录） —</option>
        <option v-for="folder in movableFolderTargets" :key="folder.id" :value="String(folder.id)">{{ '　'.repeat(folder.depth) }}{{ folder.name }}</option>
      </select>
      <div class="drawer-actions">
        <V2Button variant="ghost" :disabled="movingFolder" @click="moveFolderDialog = false">取消</V2Button>
        <V2Button variant="primary" :disabled="movingFolder" @click="moveFolderConfirm">{{ movingFolder ? '移动中…' : '确认移动' }}</V2Button>
      </div>
    </GlassDrawer>

    <div v-if="actionMenuOpen" class="action-menu-overlay" @click.self="actionMenuOpen = false">
      <div class="action-menu">
        <header>
          <h3>{{ actionMenuTitle }} · {{ activeActionIds.length }} {{ actionMediaType === 'video' ? '个' : '张' }}</h3>
          <button type="button" aria-label="关闭" @click="actionMenuOpen = false"><StudioIcon name="close" /></button>
        </header>
        <div class="action-list">
          <button v-for="item in filteredGenMenu" :key="item.id" type="button" class="action-item" @click="pickGenType(item)">
            <span class="action-name">{{ item.name }}</span>
            <span class="action-meta">
              <span v-for="tag in providerTagsForItem(item, actionMediaType, hasTelaStation)" :key="tag" class="action-tag">{{ tag }}</span>
              <span class="action-code">{{ item.code }}</span>
            </span>
          </button>
          <p v-if="!filteredGenMenu.length" class="action-empty">
            {{ actionMediaType === 'video' ? '暂无包含视频输入参数的可用工作流（请检查工作流配置或启用 Tela 工作站）' : '暂无可用的生成类型' }}
          </p>
        </div>
      </div>
    </div>

    <BatchSingleImageTaskModal
      :open="batchSingleTaskOpen"
      :generation-type="batchSingleTaskType"
      :resource-ids="batchTaskIds"
      :resources="batchTaskResources"
      :media-type="batchTaskMediaType"
      :initial-provider="batchTaskProvider"
      @close="closeBatchTaskModal"
      @created="batchSingleTaskCreated"
    />
    <ImageGalleryViewer
      :open="galleryOpen"
      :images="galleryImages"
      :start-id="galleryStartId"
      :folders="flat"
      :folder-id="galleryFolderId"
      :loading="galleryLoading"
      @folder-change="changeGalleryFolder"
      @close="galleryOpen = false"
    />
    <ContextMenu
      :open="ctxMenu.open"
      :x="ctxMenu.x"
      :y="ctxMenu.y"
      :title="ctxMenu.title"
      :items="ctxMenu.items"
      @close="ctxMenu.open = false"
    />
  </div>
</template>

<style scoped>
.asset-library-page { padding-bottom: 72px; }
.heading {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 12px;
  margin-bottom: 16px;
}
.heading-copy { min-width: 0; flex: 1 1 280px; }
.heading-title-row { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; }
.heading-title-row h1 { margin: 0; font-size: clamp(22px, 2.4vw, 28px); }
.storage-pill {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  padding: 4px 10px;
  border-radius: 999px;
  font-size: 11.5px;
  background: var(--v2-surface-soft);
  border: 1px solid var(--v2-border);
}
.storage-pill b { color: var(--v2-text); }
.storage-pill small { color: var(--v2-text-muted); font-size: 11px; }
.heading-sub { margin: 5px 0 0; font-size: 12.5px; color: var(--v2-text-muted); }
.upload-notice, .upload-error { margin: 6px 0 0; font-size: 12px; }
.upload-notice { color: var(--ws-success); }
.upload-error { color: var(--ws-danger); }
.head-actions, .folder-actions, .drawer-actions { display: flex; flex-wrap: wrap; gap: 8px; }
.m-more-btn { display: none; }

.library { display: grid; grid-template-columns: 248px minmax(0, 1fr); gap: 16px; align-items: start; }
.library-main { min-width: 0; }
.mobile-folder-bar { display: none; }
.folder-panel { position: sticky; top: 88px; max-height: calc(100dvh - 108px); display: flex; flex-direction: column; overflow: hidden; }
.folder-panel :deep(.folder-tree) { overflow-y: auto; max-height: calc(100dvh - 220px); }
.folder-tools { margin-bottom: 10px; display: flex; align-items: center; gap: 6px; }
.folder-tools b { flex: 1; font-size: 13px; }
.folder-tools button { color: var(--v2-text-muted); background: transparent; border: 0; cursor: pointer; font-size: 11.5px; padding: 3px 6px; border-radius: 6px; }
.folder-tools button:hover { color: var(--v2-text); background: var(--v2-surface-soft); }
.folder-actions { margin-top: 12px; padding-top: 10px; border-top: 1px solid var(--v2-border); }

.filter-card { display: grid; gap: 10px; }
.filter-top-row { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; }
.search-box {
  flex: 1 1 220px;
  min-width: 160px;
  height: 36px;
  padding: 0 11px;
  display: flex;
  align-items: center;
  gap: 8px;
  color: var(--v2-text-subtle);
  background: var(--v2-surface-soft);
  border: 1px solid var(--v2-border);
  border-radius: 10px;
}
.search-box:focus-within { border-color: color-mix(in srgb, var(--ws-primary) 55%, var(--v2-border)); color: var(--v2-text); }
.search-box input { flex: 1; min-width: 0; border: 0; outline: 0; background: transparent; color: var(--v2-text); font-size: 13px; }
.search-clear { width: 22px; height: 22px; display: grid; place-items: center; border: 0; border-radius: 6px; background: transparent; color: var(--v2-text-muted); cursor: pointer; }
.toolbar-right { display: flex; align-items: center; gap: 8px; }
.view-switch {
  display: inline-flex;
  padding: 2px;
  gap: 2px;
  border-radius: 9px;
  background: var(--v2-surface-soft);
  border: 1px solid var(--v2-border);
}
.view-switch button {
  height: 30px;
  padding: 0 9px;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--v2-text-muted);
  font-size: 11.5px;
  cursor: pointer;
}
.view-switch button.on { background: var(--ws-selected); color: var(--ws-primary); font-weight: 600; }
.select-all-btn {
  height: 34px;
  padding: 0 12px;
  border-radius: 9px;
  border: 1px solid var(--v2-border);
  background: var(--v2-surface-soft);
  color: var(--v2-text);
  font-size: 12px;
  cursor: pointer;
  white-space: nowrap;
}
.select-all-btn.on { border-color: var(--ws-primary); color: var(--ws-primary); background: var(--ws-selected); }
.select-all-btn:disabled { opacity: .45; cursor: default; }

.filter-chips-row {
  display: flex;
  align-items: center;
  gap: 8px;
  overflow-x: auto;
  scrollbar-width: none;
  padding-bottom: 1px;
}
.filter-chips-row::-webkit-scrollbar { display: none; }
.chip-group { display: flex; gap: 5px; flex-shrink: 0; }
.chip-group button {
  height: 30px;
  padding: 0 11px;
  border-radius: 999px;
  border: 1px solid var(--v2-border);
  background: transparent;
  color: var(--v2-text-muted);
  font-size: 12px;
  cursor: pointer;
  white-space: nowrap;
}
.chip-group button:hover { color: var(--v2-text); background: var(--v2-surface-soft); }
.chip-group button.on {
  color: var(--ws-on-primary);
  background: var(--ws-primary);
  border-color: transparent;
  font-weight: 600;
}
.chip-divider { width: 1px; height: 18px; background: var(--v2-border); flex-shrink: 0; }

.resource-grid {
  margin-top: 14px;
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(185px, 1fr));
  gap: 12px;
}
.resource-grid.mode-compact {
  grid-template-columns: repeat(auto-fill, minmax(138px, 1fr));
  gap: 9px;
}
.resource-grid.mode-list {
  grid-template-columns: 1fr;
  gap: 7px;
}
.empty { grid-column: 1 / -1; padding: 64px 16px; text-align: center; color: var(--v2-text-muted); font-size: 13px; }
.load-more { padding: 18px; display: flex; justify-content: center; }
.drawer-actions { margin-top: 18px; }
.move-folder-hint { margin: 0 0 12px; color: var(--v2-text-muted); font-size: 12px; }
.crop-hint { margin: 0 0 14px; color: var(--v2-text-muted); font-size: 12px; line-height: 1.7; }
.crop-ratios { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; }
.crop-ratios button {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 12px 14px;
  color: var(--v2-text);
  background: color-mix(in srgb, var(--ws-surface-soft) 6%, transparent);
  border: 1px solid var(--v2-border);
  border-radius: 10px;
  cursor: pointer;
}
.crop-ratios button:hover:not(:disabled), .crop-ratios button.active {
  background: color-mix(in srgb, var(--ws-selected) 18%, transparent);
  border-color: color-mix(in srgb, var(--ws-border) 55%, transparent);
}
.crop-ratios button:disabled { opacity: .55; cursor: not-allowed; }
.crop-ratios b { font-size: 15px; }
.crop-ratios span { color: var(--v2-text-muted); font-size: 11px; }
.resize-modes { display: grid; gap: 6px; margin-bottom: 14px; }
.resize-modes button {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 10px 12px;
  color: var(--v2-text);
  background: color-mix(in srgb, var(--ws-surface-soft) 6%, transparent);
  border: 1px solid var(--v2-border);
  border-radius: 10px;
  cursor: pointer;
}
.resize-modes button:hover:not(:disabled), .resize-modes button.active {
  background: color-mix(in srgb, var(--ws-selected) 18%, transparent);
  border-color: color-mix(in srgb, var(--ws-border) 55%, transparent);
}
.resize-modes button:disabled { opacity: .55; cursor: not-allowed; }
.resize-modes b { font-size: 13px; }
.resize-modes span { color: var(--v2-text-muted); font-size: 11px; }
.resize-panel { display: grid; gap: 10px; }
.resize-presets { display: flex; flex-wrap: wrap; gap: 6px; }
.resize-presets button {
  padding: 6px 10px;
  font-size: 12px;
  color: var(--v2-text);
  background: color-mix(in srgb, var(--ws-surface-soft) 8%, transparent);
  border: 1px solid var(--v2-border);
  border-radius: 8px;
  cursor: pointer;
}
.resize-presets button.active {
  background: color-mix(in srgb, var(--ws-selected) 24%, transparent);
  border-color: color-mix(in srgb, var(--ws-border) 60%, transparent);
  font-weight: 700;
}
.resize-exact { grid-template-columns: 1fr 1fr; }
.resize-job-banner {
  margin-top: 8px;
  display: grid;
  gap: 5px;
  max-width: 360px;
  padding: 7px 10px;
  border-radius: 9px;
  background: color-mix(in srgb, var(--ws-primary) 12%, transparent);
  border: 1px solid color-mix(in srgb, var(--ws-primary) 35%, transparent);
  font-size: 12px;
  color: var(--ws-text);
}
.rj-track { height: 5px; border-radius: 999px; background: rgba(255, 255, 255, .12); overflow: hidden; }
.rj-fill { height: 100%; background: var(--ws-primary); transition: width .2s ease; }
.folder-select {
  width: 100%;
  min-height: 160px;
  padding: 8px 10px;
  color: var(--v2-text);
  background: rgba(3, 8, 17, .72);
  border: 1px solid var(--v2-border);
  border-radius: 9px;
  font-family: inherit;
  font-size: 13px;
}

.m-folder-drawer { display: grid; gap: 12px; }
.m-folder-drawer-ops { display: flex; flex-wrap: wrap; gap: 8px; padding-top: 12px; border-top: 1px solid var(--v2-border); }
.m-folder-drawer-ops > * { flex: 1 1 110px; }
.m-more-actions { display: grid; gap: 10px; }

.action-menu-overlay {
  position: fixed;
  inset: 0;
  z-index: 9999;
  background: rgba(0, 0, 0, .6);
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 16px;
}
.action-menu {
  width: min(420px, 94vw);
  max-height: 74vh;
  background: var(--ws-surface-strong);
  border: 1px solid var(--ws-border-strong);
  border-radius: 14px;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}
.action-menu header {
  padding: 13px 16px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  border-bottom: 1px solid var(--ws-border);
}
.action-menu header h3 { margin: 0; font-size: 14.5px; color: var(--ws-text); }
.action-menu header button { color: var(--ws-text-muted); background: none; border: 0; font-size: 16px; cursor: pointer; }
.action-list { padding: 8px; overflow-y: auto; display: grid; gap: 5px; }
.action-item {
  padding: 11px 13px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  color: var(--ws-text);
  background: var(--ws-surface-soft);
  border: 1px solid var(--ws-border);
  border-radius: 10px;
  cursor: pointer;
  text-align: left;
}
.action-item:hover { background: var(--ws-selected); border-color: color-mix(in srgb, var(--ws-primary) 45%, var(--ws-border)); }
.action-name { font-size: 13px; font-weight: 500; }
.action-meta { display: flex; align-items: center; gap: 6px; flex-shrink: 0; }
.action-tag {
  padding: 2px 6px;
  border-radius: 999px;
  font-size: 10px;
  color: var(--ws-primary);
  background: color-mix(in srgb, var(--ws-primary) 14%, transparent);
  border: 1px solid color-mix(in srgb, var(--ws-primary) 30%, transparent);
}
.action-code { font-size: 10px; color: var(--ws-text-muted); }
.action-empty { padding: 30px; text-align: center; color: var(--ws-text-muted); font-size: 13px; }

.floating-bar {
  position: fixed;
  bottom: 16px;
  left: 50%;
  transform: translateX(-50%);
  z-index: 100;
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 9px 14px;
  background: color-mix(in srgb, var(--ws-surface-strong) 95%, #000);
  border: 1px solid color-mix(in srgb, var(--ws-primary) 38%, var(--ws-border-strong));
  border-radius: 14px;
  box-shadow: 0 12px 36px rgba(0, 0, 0, .48);
  backdrop-filter: blur(14px);
  max-width: calc(100vw - 32px);
}
.fb-head { display: flex; align-items: center; gap: 10px; flex-shrink: 0; }
.fb-count { font-size: 12.5px; color: var(--ws-text); white-space: nowrap; }
.fb-count b { color: var(--ws-primary); }
.fb-count small { color: var(--ws-text-muted); margin-left: 4px; font-size: 11px; }
.fb-head-ops { display: flex; align-items: center; gap: 5px; }
.fb-actions {
  display: flex;
  align-items: center;
  gap: 5px;
  overflow-x: auto;
  scrollbar-width: none;
}
.fb-actions::-webkit-scrollbar { display: none; }
.floating-bar button {
  height: 31px;
  padding: 0 11px;
  font-size: 12px;
  color: var(--ws-text);
  background: var(--ws-surface-soft);
  border: 1px solid var(--ws-border);
  border-radius: 8px;
  cursor: pointer;
  white-space: nowrap;
  flex-shrink: 0;
}
.floating-bar button:hover:not(:disabled) { border-color: color-mix(in srgb, var(--ws-primary) 45%, var(--ws-border)); background: var(--ws-selected); }
.floating-bar .fb-primary {
  background: var(--ws-primary);
  color: var(--ws-on-primary);
  border-color: transparent;
  font-weight: 600;
}
.floating-bar .fb-primary:hover { background: var(--ws-primary-strong); }
.floating-bar .fb-accent {
  color: var(--ws-primary);
  background: color-mix(in srgb, var(--ws-primary) 14%, var(--ws-surface-soft));
  border-color: color-mix(in srgb, var(--ws-primary) 40%, var(--ws-border));
}
.floating-bar .fb-danger {
  color: var(--ws-danger);
  background: color-mix(in srgb, var(--ws-danger) 10%, transparent);
  border-color: color-mix(in srgb, var(--ws-danger) 30%, transparent);
}
.floating-bar .fb-danger:disabled { opacity: .5; cursor: not-allowed; }
.floating-bar .fb-clear {
  width: 31px;
  padding: 0;
  display: grid;
  place-items: center;
  color: var(--ws-text-muted);
  background: transparent;
}

@media (max-width: 980px) {
  .library { grid-template-columns: 215px minmax(0, 1fr); gap: 12px; }
}

@media (max-width: 767px) {
  .asset-library-page { padding-bottom: 112px; }
  .heading { align-items: stretch; flex-direction: column; gap: 10px; margin-bottom: 12px; }
  .heading-title-row h1 { font-size: 21px; }
  .storage-pill small { display: none; }
  .head-actions { display: grid; grid-template-columns: 1fr 1fr 1fr 38px; gap: 6px; width: 100%; }
  .desktop-only-btn { display: none !important; }
  .m-more-btn {
    display: grid;
    place-items: center;
    height: 38px;
    border-radius: 10px;
    border: 1px solid var(--v2-border);
    background: var(--v2-surface-soft);
    color: var(--v2-text);
    font-size: 16px;
    cursor: pointer;
  }
  .library { display: block; }
  .folder-panel { display: none; }
  .mobile-folder-bar {
    width: 100%;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    padding: 10px 12px;
    margin-bottom: 10px;
    background: var(--v2-surface-soft);
    border: 1px solid var(--v2-border);
    border-radius: 12px;
    cursor: pointer;
    font-size: 13px;
    color: var(--v2-text);
  }
  .mfb-left { display: flex; align-items: center; gap: 7px; min-width: 0; }
  .mfb-left b { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .mfb-left small { color: var(--v2-text-subtle); font-size: 11px; flex-shrink: 0; }
  .mfb-right { display: inline-flex; align-items: center; gap: 3px; color: var(--ws-primary); font-size: 12px; flex-shrink: 0; }
  .toolbar-right { width: 100%; justify-content: space-between; }
  .resource-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; margin-top: 10px; }
  .resource-grid.mode-compact { grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 6px; }
  .floating-bar {
    bottom: calc(74px + var(--safe-bottom, 0px));
    left: 8px;
    right: 8px;
    transform: none;
    max-width: none;
    flex-direction: column;
    align-items: stretch;
    gap: 8px;
    padding: 9px 10px;
  }
  .fb-head { justify-content: space-between; }
  .fb-actions { padding-bottom: 2px; }
  .floating-bar button { height: 34px; }
}
</style>
