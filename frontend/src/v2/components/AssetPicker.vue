<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import { resourceApi, resourceFolderApi } from '@/api/modules'
import V2Button from './V2Button.vue'
import V2Field from './V2Field.vue'
import FolderTree from '@/v2/features/assets/FolderTree.vue'
import ResourceCard from '@/v2/features/assets/ResourceCard.vue'
import MediaViewer from './MediaViewer.vue'
import type { TaskOutput } from '@/v2/features/tasks/model'
import { flattenFolders, localDateKey, type FolderNode, type ResourceItem } from '@/v2/features/assets/model'
import { useResourceThumbs } from '@/v2/features/assets/useResourceThumbs'
import {
  ASSET_PICKER_PAGE_SIZES,
  buildPageNumbers,
  clampPage,
  computePageRange,
  computeTotalPages,
  type AssetPickerPageSize,
} from './assetPickerPagination'

const props = withDefaults(
  defineProps<{ open: boolean; mediaType?: 'image' | 'video' | 'audio' | 'all'; multiple?: boolean }>(),
  { mediaType: 'image', multiple: false },
)
const emit = defineEmits<{ close: []; select: [ResourceItem[]] }>()
const tree = ref<FolderNode[]>([])
const folderId = ref<number | null>(null)
const expanded = ref(new Set<number>())
const mobileFoldersOpen = ref(false)
const items = ref<ResourceItem[]>([])
const selected = ref(new Set<number>())
const selectedItems = ref(new Map<number, ResourceItem>())
const preview = ref<TaskOutput | null>(null)
const keyword = ref('')
const filterType = ref<'all' | 'image' | 'video' | 'audio'>('all')
const uploadInput = ref<HTMLInputElement | null>(null)
const gridRef = ref<HTMLElement | null>(null)
const page = ref(1)
const pageSize = ref<AssetPickerPageSize>(48)
const total = ref(0)
const loading = ref(false)
const jumpPage = ref<number | null>(null)
const { thumbs, load: loadThumbs, clear } = useResourceThumbs()
const flat = computed(() => flattenFolders(tree.value))
const currentFolder = computed(() => flat.value.find((v) => v.id === folderId.value))
const totalPages = computed(() => computeTotalPages(total.value, pageSize.value))
const pageRange = computed(() => computePageRange(page.value, pageSize.value, items.value.length, total.value))
const pageTokens = computed(() => buildPageNumbers(page.value, totalPages.value))
const effectiveMediaType = computed<'image' | 'video' | 'audio' | undefined>(() =>
  props.mediaType === 'all' ? (filterType.value === 'all' ? undefined : filterType.value) : props.mediaType,
)
const uploadAccept = computed(() => (props.mediaType === 'all' ? 'image/*,video/*,audio/*' : `${props.mediaType}/*`))
const headerTitle = computed(() =>
  props.mediaType === 'all' ? '选择素材' : props.mediaType === 'image' ? '选择图片' : props.mediaType === 'video' ? '选择视频' : '选择音频',
)

function detectUploadMediaType(file: File): 'image' | 'video' | 'audio' {
  if (props.mediaType !== 'all') return props.mediaType
  if (file.type.startsWith('video/') || /\.(mp4|mov|webm|mkv|avi|m4v|flv|wmv)$/i.test(file.name)) return 'video'
  if (file.type.startsWith('audio/') || /\.(mp3|wav|ogg|m4a|aac|flac|opus)$/i.test(file.name)) return 'audio'
  return 'image'
}
function openPreview(item: ResourceItem) {
  preview.value = {
    id: item.id,
    filename: item.filename,
    media_type: item.media_type,
    mime: item.mime,
    width: item.width,
    height: item.height,
    duration: item.duration,
  }
}
function selectionOrder(id: number) {
  return [...selectedItems.value.keys()].indexOf(id) + 1
}
const uploading = ref(false)
const uploadError = ref('')
const uploadNotice = ref('')
let loadSeq = 0

function ancestors(id: number | null) {
  let n = flat.value.find((v) => v.id === id)
  const next = new Set(expanded.value)
  while (n?.parent_id) {
    next.add(n.parent_id)
    n = flat.value.find((v) => v.id === n?.parent_id)
  }
  expanded.value = next
}
let pickerInitializing = false
async function init() {
  if (!props.open) {
    clear()
    items.value = []
    total.value = 0
    page.value = 1
    jumpPage.value = null
    loading.value = false
    return
  }
  pickerInitializing = true
  try {
    filterType.value = 'all'
    page.value = 1
    total.value = 0
    jumpPage.value = null
    mobileFoldersOpen.value = false
    tree.value = await resourceFolderApi.tree()
    if (!props.open) return
    const key = `task_results:${localDateKey()}`
    folderId.value =
      flat.value.find((v) => v.system_key === key)?.id ??
      flat.value.find((v) => v.system_key === 'uploads')?.id ??
      flat.value[0]?.id ??
      null
    ancestors(folderId.value)
    selected.value = new Set()
    selectedItems.value = new Map()
  } finally {
    pickerInitializing = false
  }
  await load()
}
async function load() {
  if (!props.open) return
  const seq = ++loadSeq
  loading.value = true
  try {
    const offset = (page.value - 1) * pageSize.value
    const result = await resourceApi.listPage({
      folder_id: folderId.value || undefined,
      media_type: effectiveMediaType.value,
      keyword: keyword.value || undefined,
      limit: pageSize.value,
      offset,
    })
    if (!props.open || seq !== loadSeq) return
    const fetched = result.items as ResourceItem[]
    total.value = result.total
    if (!fetched.length && page.value > 1) {
      const clamped = clampPage(page.value, result.total, pageSize.value)
      const fallbackPage = clamped < page.value ? clamped : page.value - 1
      page.value = Math.max(1, fallbackPage)
      void load()
      return
    }
    clear()
    items.value = fetched
    if (gridRef.value) gridRef.value.scrollTop = 0
    void loadThumbs(items.value)
  } finally {
    if (seq === loadSeq) loading.value = false
  }
}
function goToPage(nextPage: number) {
  const target = clampPage(nextPage, total.value, pageSize.value)
  if (target === page.value || loading.value) return
  page.value = target
  void load()
}
function onJumpPage() {
  if (jumpPage.value === null || loading.value) return
  const target = clampPage(jumpPage.value, total.value, pageSize.value)
  jumpPage.value = null
  goToPage(target)
}
function onPageSizeChange(event: Event) {
  const nextSize = Number((event.target as HTMLSelectElement).value) as AssetPickerPageSize
  if (!ASSET_PICKER_PAGE_SIZES.includes(nextSize) || nextSize === pageSize.value) return
  pageSize.value = nextSize
  page.value = 1
  jumpPage.value = null
  void load()
}
function toggleFolder(id: number) {
  const next = new Set(expanded.value)
  next.has(id) ? next.delete(id) : next.add(id)
  expanded.value = next
}
function selectFolder(id: number) {
  folderId.value = id
  mobileFoldersOpen.value = false
}
function toggle(item: ResourceItem) {
  const next = new Set(selected.value)
  const chosen = new Map(selectedItems.value)
  if (!props.multiple) {
    next.clear()
    chosen.clear()
  }
  if (next.has(item.id)) {
    next.delete(item.id)
    chosen.delete(item.id)
  } else {
    next.add(item.id)
    chosen.set(item.id, item)
  }
  selected.value = next
  selectedItems.value = chosen
}
function confirm() {
  emit('select', [...selectedItems.value.values()])
  emit('close')
}
function openUploadPicker() {
  uploadError.value = ''
  uploadNotice.value = ''
  uploadInput.value?.click()
}
async function upload(files: FileList | null) {
  if (!files?.length) return
  uploading.value = true
  uploadError.value = ''
  uploadNotice.value = ''
  const uploaded: ResourceItem[] = []
  try {
    for (const file of [...files]) {
      const mediaType = detectUploadMediaType(file)
      const saved = (await resourceApi.upload(file, mediaType, 'input')) as ResourceItem
      if (folderId.value && saved.folder_id !== folderId.value) await resourceApi.move(saved.id, folderId.value)
      uploaded.push({ ...saved, folder_id: folderId.value })
    }
    keyword.value = ''
    page.value = 1
    jumpPage.value = null
    if (props.mediaType === 'all' && filterType.value !== 'all' && uploaded.some((item) => item.media_type !== filterType.value)) {
      filterType.value = 'all'
    }
    await load()
    const next = props.multiple ? new Map(selectedItems.value) : new Map<number, ResourceItem>()
    for (const item of uploaded) next.set(item.id, item)
    selectedItems.value = next
    selected.value = new Set(next.keys())
    uploadNotice.value = `已上传并选中 ${uploaded.length} 个素材`
  } catch (e: any) {
    uploadError.value = e?.response?.data?.detail || e?.message || '上传失败，请重试'
  } finally {
    uploading.value = false
    if (uploadInput.value) uploadInput.value.value = ''
  }
}
watch(() => props.open, init, { immediate: true })
watch([folderId, filterType, () => props.mediaType], () => {
  if (!pickerInitializing) {
    page.value = 1
    jumpPage.value = null
    void load()
  }
})
let timer: ReturnType<typeof setTimeout> | null = null
watch(keyword, () => {
  if (timer) clearTimeout(timer)
  timer = setTimeout(() => {
    page.value = 1
    jumpPage.value = null
    void load()
  }, 300)
})
onUnmounted(() => {
  if (timer) clearTimeout(timer)
})
</script>

<template>
  <Teleport to="body">
    <Transition name="picker">
      <div v-if="open" class="picker-layer v2-theme" role="dialog" aria-modal="true">
        <header>
          <div class="picker-title">
            <h2>{{ headerTitle }}</h2>
            <p>{{ multiple ? '按点击先后编号，支持跨目录、跨分页多选' : '选择一个素材后点击确认，双击可预览' }}</p>
            <p v-if="uploadNotice" class="upload-notice" role="status">{{ uploadNotice }}</p>
            <p v-if="uploadError" class="upload-error" role="alert">{{ uploadError }}</p>
          </div>
          <button type="button" aria-label="关闭" @click="emit('close')"><StudioIcon name="close" /></button>
        </header>

        <div class="toolbar" :class="{ 'has-filter': mediaType === 'all' }">
          <div class="search-wrap">
            <V2Field label="搜索素材"><input v-model="keyword" placeholder="输入文件名" /></V2Field>
          </div>
          <div v-if="mediaType === 'all'" class="type-chips">
            <button
              v-for="opt in ([{ v: 'all', l: '全部' }, { v: 'image', l: '图片' }, { v: 'video', l: '视频' }, { v: 'audio', l: '音频' }] as const)"
              :key="opt.v"
              type="button"
              :class="{ on: filterType === opt.v }"
              @click="filterType = opt.v"
            >
              {{ opt.l }}
            </button>
          </div>
          <div class="folder-name">
            <span>当前目录</span>
            <b>{{ currentFolder?.name || '全部素材' }}</b>
          </div>
          <input ref="uploadInput" hidden type="file" :multiple="multiple" :accept="uploadAccept" @change="upload(($event.target as HTMLInputElement).files)" />
          <V2Button :disabled="uploading" @click="openUploadPicker">{{ uploading ? '上传中…' : '上传素材' }}</V2Button>
        </div>

        <button type="button" class="m-folder-toggle" @click="mobileFoldersOpen = !mobileFoldersOpen">
          <span><StudioIcon name="assets" :size="14" /> 目录：<b>{{ currentFolder?.name || '全部素材' }}</b></span>
          <StudioIcon :name="mobileFoldersOpen ? 'up' : 'down'" :size="14" />
        </button>

        <div class="picker-body" :class="{ 'm-folders-open': mobileFoldersOpen }">
          <aside>
            <FolderTree :tree="tree" :current-id="folderId" :expanded="expanded" @select="selectFolder" @toggle="toggleFolder" />
          </aside>
          <section class="picker-content">
            <main ref="gridRef" class="picker-grid">
              <div v-for="item in items" :key="item.id" class="picker-resource">
                <ResourceCard
                  :item="item"
                  :thumb="thumbs[item.id]"
                  :selected="selected.has(item.id)"
                  layout="compact"
                  select-on-preview
                  @open="openPreview(item)"
                  @preview="openPreview(item)"
                  @select="toggle(item)"
                />
                <span v-if="multiple && selected.has(item.id)" class="selection-order">{{ selectionOrder(item.id) }}</span>
              </div>
              <p v-if="loading && !items.length" class="picker-empty">加载中…</p>
              <p v-else-if="!items.length" class="picker-empty">没有符合条件的素材</p>
            </main>
            <nav v-if="total > 0" class="picker-pagination" aria-label="素材分页">
              <div class="pg-meta">
                <span>第 {{ pageRange.start }}–{{ pageRange.end }} 项 / 共 <b>{{ total }}</b> 项</span>
                <label class="pg-size">
                  <span>每页</span>
                  <select :value="pageSize" :disabled="loading" aria-label="每页显示数量" @change="onPageSizeChange">
                    <option v-for="size in ASSET_PICKER_PAGE_SIZES" :key="size" :value="size">{{ size }}</option>
                  </select>
                  <span>项</span>
                </label>
              </div>
              <div class="pg-controls">
                <button type="button" class="pg-btn" :disabled="page <= 1 || loading" @click="goToPage(page - 1)">上一页</button>
                <div class="pg-numbers">
                  <template v-for="(token, idx) in pageTokens" :key="`${token}-${idx}`">
                    <span v-if="token === 'ellipsis'" class="pg-ellipsis">…</span>
                    <button
                      v-else
                      type="button"
                      class="pg-num"
                      :class="{ active: token === page }"
                      :disabled="loading"
                      @click="goToPage(token)"
                    >
                      {{ token }}
                    </button>
                  </template>
                </div>
                <span class="pg-compact-indicator">第 {{ page }} / {{ totalPages }} 页</span>
                <button type="button" class="pg-btn" :disabled="page >= totalPages || loading" @click="goToPage(page + 1)">下一页</button>
                <label v-if="totalPages > 1" class="pg-jump">
                  <span>跳至</span>
                  <input
                    v-model.number="jumpPage"
                    type="number"
                    min="1"
                    :max="totalPages"
                    inputmode="numeric"
                    aria-label="输入页码"
                    @keyup.enter="onJumpPage"
                  />
                  <span>页</span>
                  <button type="button" class="pg-btn" :disabled="jumpPage === null || loading" @click="onJumpPage">跳转</button>
                </label>
              </div>
            </nav>
          </section>
        </div>

        <footer>
          <span>
            <template v-if="total > 0">共 <b>{{ total }}</b> 项 · 第 {{ page }}/{{ totalPages }} 页 · </template>
            已选 <b>{{ selected.size }}</b> 项
          </span>
          <div>
            <V2Button variant="ghost" @click="selected = new Set(); selectedItems = new Map()">清空</V2Button>
            <V2Button variant="ghost" @click="emit('close')">取消</V2Button>
            <V2Button variant="primary" :disabled="!selected.size" @click="confirm">确认 ({{ selected.size }})</V2Button>
          </div>
        </footer>
      </div>
    </Transition>
  </Teleport>
  <MediaViewer v-if="preview" :open="!!preview" :output="preview" @close="preview = null" />
</template>

<style scoped>
.upload-notice, .upload-error { margin-top: 4px !important; font-size: 12px; }
.upload-notice { color: var(--ws-success) !important; }
.upload-error { color: var(--ws-danger) !important; }
.picker-layer {
  position: fixed;
  inset: clamp(8px, 2vw, 24px);
  z-index: 2550;
  display: flex;
  flex-direction: column;
  color: var(--v2-text);
  background: var(--ws-surface);
  border: 1px solid var(--v2-border);
  border-radius: 14px;
  box-shadow: 0 28px 80px rgba(0, 0, 0, .55);
  backdrop-filter: blur(20px);
  overflow: hidden;
}
.picker-layer > header {
  flex: 0 0 auto;
  padding: 13px 18px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  border-bottom: 1px solid var(--v2-border);
}
.picker-title { min-width: 0; }
header h2, header p { margin: 0; }
header h2 { font-size: 17px; }
header p { margin-top: 3px; color: var(--v2-text-muted); font-size: 12px; }
header > button {
  width: 36px;
  height: 36px;
  flex-shrink: 0;
  display: grid;
  place-items: center;
  color: var(--v2-text);
  background: var(--v2-surface-soft);
  border: 1px solid var(--v2-border);
  border-radius: 10px;
  cursor: pointer;
}
.toolbar {
  flex: 0 0 auto;
  padding: 10px 16px;
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  gap: 10px;
  border-bottom: 1px solid var(--v2-border);
}
.search-wrap { flex: 1 1 200px; min-width: 150px; }
.type-chips { display: flex; gap: 4px; padding: 3px; border-radius: 10px; background: var(--v2-surface-soft); border: 1px solid var(--v2-border); }
.type-chips button {
  height: 34px;
  padding: 0 11px;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--v2-text-muted);
  font-size: 12px;
  cursor: pointer;
}
.type-chips button.on { background: var(--ws-primary); color: var(--ws-on-primary); font-weight: 600; }
.folder-name { display: grid; gap: 6px; min-width: 140px; }
.folder-name span { font-size: 12px; font-weight: 600; color: var(--v2-text-muted); }
.folder-name b { padding: 9px 11px; font-size: 12.5px; background: rgba(3, 12, 25, .42); border: 1px solid var(--v2-border); border-radius: 9px; }
.m-folder-toggle { display: none; flex: 0 0 auto; }
.picker-body {
  flex: 1 1 0;
  min-height: 0;
  overflow: hidden;
  display: grid;
  grid-template-columns: 248px minmax(0, 1fr);
  grid-template-rows: minmax(0, 1fr);
}
.picker-body aside { min-height: 0; overflow: auto; padding: 10px; border-right: 1px solid var(--v2-border); background: color-mix(in srgb, var(--ws-surface) 2%, transparent); }
.picker-content {
  min-width: 0;
  min-height: 0;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}
.picker-grid {
  flex: 1 1 0;
  min-height: 0;
  padding: 12px;
  overflow: auto;
  align-content: start;
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(156px, 1fr));
  grid-auto-rows: max-content;
  gap: 10px;
}
.picker-pagination {
  flex: 0 0 auto;
  padding: 8px 12px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 12px;
  border-top: 1px solid var(--v2-border);
  background: color-mix(in srgb, var(--ws-surface) 92%, var(--v2-surface-soft));
  color: var(--v2-text-muted);
  font-size: 12px;
}
.pg-meta, .pg-controls, .pg-numbers, .pg-size, .pg-jump {
  display: flex;
  align-items: center;
  gap: 6px;
}
.pg-meta { flex-wrap: wrap; }
.pg-meta b { color: var(--v2-text); }
.pg-controls { flex-wrap: wrap; }
.pg-size select,
.pg-jump input {
  height: 28px;
  padding: 0 6px;
  color: var(--v2-text);
  background: var(--v2-surface-soft);
  border: 1px solid var(--v2-border);
  border-radius: 7px;
  font-size: 12px;
}
.pg-jump input { width: 54px; text-align: center; }
.pg-btn,
.pg-num {
  min-width: 28px;
  height: 28px;
  padding: 0 8px;
  color: var(--v2-text);
  background: var(--v2-surface-soft);
  border: 1px solid var(--v2-border);
  border-radius: 7px;
  font-size: 12px;
  cursor: pointer;
}
.pg-btn:hover:not(:disabled),
.pg-num:hover:not(:disabled) {
  border-color: var(--ws-primary);
  color: var(--ws-primary);
}
.pg-btn:disabled,
.pg-num:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
.pg-num.active {
  background: var(--ws-primary);
  border-color: var(--ws-primary);
  color: var(--ws-on-primary);
  font-weight: 700;
}
.pg-ellipsis { padding: 0 2px; color: var(--v2-text-muted); }
.pg-compact-indicator { display: none; color: var(--v2-text); font-weight: 600; font-size: 12px; }
.picker-resource { position: relative; min-width: 0; }
.selection-order {
  position: absolute;
  z-index: 5;
  top: 7px;
  left: 7px;
  min-width: 26px;
  height: 26px;
  padding: 0 6px;
  display: grid;
  place-items: center;
  color: var(--ws-on-primary);
  font-size: 11px;
  font-weight: 800;
  background: var(--v2-primary);
  border: 2px solid rgba(0, 0, 0, .4);
  border-radius: 999px;
  box-shadow: 0 3px 10px rgba(0, 0, 0, .45);
  pointer-events: none;
}
.picker-empty { grid-column: 1 / -1; padding: 36px 12px; text-align: center; color: var(--v2-text-muted); font-size: 13px; }
footer {
  flex: 0 0 auto;
  position: relative;
  z-index: 2;
  padding: 10px 16px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  background: var(--ws-surface);
  border-top: 1px solid var(--v2-border);
  color: var(--v2-text-muted);
  font-size: 12.5px;
}
footer > div { display: flex; gap: 8px; flex-shrink: 0; }
.picker-enter-active, .picker-leave-active { transition: opacity .18s; }
.picker-enter-from, .picker-leave-to { opacity: 0; }

@media (max-width: 767px) {
  .picker-layer {
    inset: 0;
    height: 100vh;
    height: 100dvh;
    border: 0;
    border-radius: 0;
    padding-top: var(--safe-top, 0px);
  }
  .picker-layer > header { padding: 10px 12px; }
  .toolbar { padding: 8px 12px; gap: 8px; }
  .folder-name { display: none; }
  .type-chips { width: 100%; justify-content: space-between; }
  .type-chips button { flex: 1; height: 32px; padding: 0 6px; }
  .m-folder-toggle {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 9px 12px;
    border: 0;
    border-bottom: 1px solid var(--v2-border);
    background: var(--v2-surface-soft);
    color: var(--v2-text);
    font-size: 12.5px;
    cursor: pointer;
  }
  .m-folder-toggle span { display: inline-flex; align-items: center; gap: 6px; min-width: 0; }
  .m-folder-toggle b { color: var(--ws-primary); }
  .picker-body { grid-template-columns: 1fr; grid-template-rows: minmax(0, 1fr); position: relative; }
  .picker-body aside { display: none; }
  .picker-body.m-folders-open aside {
    display: block;
    position: absolute;
    inset: 0;
    z-index: 10;
    background: var(--ws-surface-strong);
    border-right: 0;
  }
  .picker-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
    padding: 8px;
    gap: 8px;
  }
  .picker-pagination {
    padding: 8px 10px;
    justify-content: center;
  }
  .pg-numbers { display: none; }
  .pg-compact-indicator { display: inline; }
  footer {
    flex-direction: column;
    align-items: stretch;
    gap: 8px;
    padding: 8px 12px calc(10px + var(--safe-bottom, 0px));
  }
  footer > div { width: 100%; }
  footer > div > * { flex: 1; }
}
</style>
