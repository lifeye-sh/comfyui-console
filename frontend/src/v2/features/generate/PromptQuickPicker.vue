<script setup lang="ts">
import { computed, ref } from 'vue'
import { promptApi } from '@/api/modules'
import GlassDrawer from '@/v2/components/GlassDrawer.vue'
import StatusBadge from '@/v2/components/StatusBadge.vue'

export interface PromptItem {
  id: number
  name: string
  content: string
  negative_content: string
  category_id: number | null
  tags: string[]
}

export interface PromptPickPayload {
  content: string
  negative_content: string
}

const props = defineProps<{ mediaType?: 'image' | 'video' | 'audio'; disabled?: boolean }>()
const emit = defineEmits<{ select: [item: PromptPickPayload, append: boolean] }>()

const open = ref(false)
const keyword = ref('')
const categoryId = ref<number | ''>('')
const loading = ref(false)
const prompts = ref<PromptItem[]>([])
const categories = ref<Array<{ id: number; name: string }>>([])
let timer: ReturnType<typeof setTimeout> | null = null
const preferredCategory = computed(() =>
  props.mediaType === 'video' ? '视频提示词' : props.mediaType === 'audio' ? '音频提示词' : '图片提示词'
)
function sortCategories() {
  const preferred = preferredCategory.value
  categories.value = [...categories.value].sort((a, b) => (b.name === preferred ? 1 : 0) - (a.name === preferred ? 1 : 0))
}
async function load() {
  loading.value = true
  try {
    prompts.value = await promptApi.list({
      keyword: keyword.value || undefined,
      category_id: categoryId.value === '' ? undefined : categoryId.value,
    }) as PromptItem[]
  } catch { prompts.value = [] } finally { loading.value = false }
}
async function show() {
  open.value = true
  if (!categories.value.length) {
    try { categories.value = await promptApi.listCategories() } catch { categories.value = [] }
    sortCategories()
  }
  void load()
}
function onSearch() {
  if (timer) clearTimeout(timer)
  timer = setTimeout(load, 300)
}
function categoryLabel(id: number | null) {
  return categories.value.find(c => c.id === id)?.name || '未分类'
}
function contentOf(item: PromptItem) {
  return item.negative_content && !item.content ? item.negative_content : item.content
}
function negativeOf(item: PromptItem) {
  return item.negative_content && item.content ? item.negative_content : ''
}
function choose(item: PromptItem, append: boolean) {
  const payload: PromptPickPayload = { content: item.content, negative_content: item.negative_content }
  if (!contentOf(item)) return
  emit('select', payload, append)
  if (!append) open.value = false
}
</script>
<template>
  <span class="pq-picker">
    <button type="button" class="pq-trigger" :disabled="disabled" @click="show">从提示词库选择</button>
    <GlassDrawer :open="open" title="提示词库 · 快捷选择" @close="open=false">
      <div class="pq-filters">
        <input v-model="keyword" class="pq-search" placeholder="搜索名称或内容" @input="onSearch"/>
        <select v-model="categoryId" @change="load">
          <option value="">全部分类</option>
          <option v-for="cat in categories" :key="cat.id" :value="cat.id">{{ cat.name }}</option>
        </select>
      </div>
      <p v-if="loading" class="pq-empty">加载中…</p>
      <p v-else-if="!prompts.length" class="pq-empty">暂无匹配提示词</p>
      <div v-else class="pq-list">
        <div v-for="item in prompts" :key="item.id" class="pq-item">
          <header>
            <b :title="item.name">{{ item.name }}</b>
            <StatusBadge>{{ categoryLabel(item.category_id) }}</StatusBadge>
          </header>
          <p class="pq-content">{{ contentOf(item) }}</p>
          <p v-if="negativeOf(item)" class="pq-negative">负面：{{ negativeOf(item) }}</p>
          <footer>
            <span>{{ (item.tags || []).join(' · ') }}</span>
            <div>
              <button type="button" class="pq-btn ghost" @click="choose(item, true)">追加</button>
              <button type="button" class="pq-btn primary" @click="choose(item, false)">填入</button>
            </div>
          </footer>
        </div>
      </div>
      <small class="pq-hint">
        「填入」会替换字段内容并关闭面板；「追加」拼接在现有内容后，可连续选多条。
        <a href="/v2/prompts" target="_blank">管理提示词库</a>
      </small>
    </GlassDrawer>
  </span>
</template>
<style scoped>
.pq-picker{display:inline-grid}
.pq-trigger{justify-self:end;padding:4px 12px;font-size:11px;color:var(--v2-primary);background:color-mix(in srgb, var(--ws-surface-soft) 10%, transparent);border:1px solid color-mix(in srgb, var(--ws-border) 20%, transparent);border-radius:8px;cursor:pointer;white-space:nowrap}
.pq-trigger:hover:not(:disabled){background:color-mix(in srgb, var(--ws-selected) 20%, transparent)}
.pq-trigger:disabled{opacity:.5;cursor:not-allowed}
.pq-filters{display:grid;grid-template-columns:2fr 1fr;gap:10px;margin-bottom:14px}
.pq-filters input,.pq-filters select{min-height:40px;padding:8px 12px;color:var(--v2-text);background:rgba(3,12,25,.42);border:1px solid var(--v2-border);border-radius:var(--v2-radius-sm);outline:none}
.pq-filters input:focus,.pq-filters select:focus{border-color:var(--v2-primary)}
.pq-list{display:grid;gap:10px}
.pq-item{display:grid;gap:6px;padding:12px;background:var(--v2-surface-soft);border:1px solid var(--v2-border);border-radius:12px}
.pq-item header{display:flex;align-items:center;justify-content:space-between;gap:10px}
.pq-item header b{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.pq-content{margin:0;color:var(--v2-text-muted);font-size:12px;line-height:1.6;display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden;word-break:break-word}
.pq-negative{margin:0;color:var(--v2-warning);font-size:11px;line-height:1.5;overflow:hidden;word-break:break-word}
.pq-item footer{display:flex;align-items:center;justify-content:space-between;gap:10px;padding-top:8px;border-top:1px solid var(--v2-border)}
.pq-item footer span{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--v2-text-subtle);font-size:11px}
.pq-item footer div{display:flex;gap:6px}
.pq-btn{padding:4px 12px;font-size:11px;border-radius:8px;cursor:pointer;white-space:nowrap}
.pq-btn.primary{color:#fff;background:var(--v2-primary);border:1px solid var(--v2-primary)}
.pq-btn.ghost{color:var(--v2-primary);background:transparent;border:1px solid color-mix(in srgb, var(--ws-border) 30%, transparent)}
.pq-empty{padding:30px 0;text-align:center;color:var(--v2-text-muted)}
.pq-hint{display:block;margin-top:14px;color:var(--v2-text-subtle);line-height:1.7}
.pq-hint a{color:var(--v2-primary);margin-left:6px}
@media(max-width:650px){.pq-filters{grid-template-columns:1fr}}
</style>
