<script setup lang="ts">
// 工作流选择模态：数据源=系统工作流库全量（Workflow/WorkflowVersion，status=active 含创作生成的），0 外部 API 模型。
// 分类：按生成类型（GenerationType）分组，从 genTypeApi.menu() 取启用类型名。
import { computed, ref, watch } from 'vue'
import { genTypeApi, workflowApi } from '@/api/modules'

const props = defineProps<{
  open: boolean
  /** 当前节点已绑定的 workflow_version_id（null=未绑定） */
  currentVersionId: number | null
}>()
const emit = defineEmits<{
  close: []
  pick: [workflowVersionId: number, meta: { workflowId: number; name: string; versionNo: number }]
}>()

type WfRow = {
  id: number
  name: string
  description: string
  media_type: string
  tags: string[]
  status: string
  current_version_id: number | null
  generation_type_id: number | null
}

const keyword = ref('')
const rows = ref<WfRow[]>([])
const loading = ref(false)
const error = ref('')
/** 分类：genTypeId → 名称；'all'=全部 */
const CAT_ALL = 'all'
const activeCat = ref<string>(CAT_ALL)
const catNames = ref<Record<string, string>>({})

watch(
  () => props.open,
  async (opened) => {
    if (!opened) return
    keyword.value = ''
    activeCat.value = CAT_ALL
    error.value = ''
    loading.value = true
    rows.value = []
    try {
      const [all, menu] = await Promise.all([
        workflowApi.list() as Promise<WfRow[]>,
        genTypeApi.menu().catch(() => ({}) as Record<string, any[]>),
      ])
      const names: Record<string, string> = {}
      for (const items of Object.values(menu as Record<string, any[]>)) {
        for (const t of items || []) names[String(t.id)] = t.name
      }
      catNames.value = names
      rows.value = (all || []).filter((w) => w.status === 'active' && !!w.current_version_id)
    } catch (e: any) {
      error.value = e?.response?.data?.message || e?.message || '工作流库读取失败'
    } finally {
      loading.value = false
    }
  },
  { immediate: true },
)

/** 分类列表：仅显示至少有 1 个工作流的类型，按 id 升序 */
const categories = computed(() => {
  const seen = new Map<string, number>()
  for (const w of rows.value) {
    if (w.generation_type_id == null) continue
    const key = String(w.generation_type_id)
    seen.set(key, (seen.get(key) || 0) + 1)
  }
  return [...seen.entries()]
    .map(([key, count]) => ({ key, name: catNames.value[key] || `类型 #${key}`, count }))
    .sort((a, b) => Number(a.key) - Number(b.key))
})

const filtered = computed(() => {
  const kw = keyword.value.trim().toLowerCase()
  let base = rows.value
  if (activeCat.value !== CAT_ALL) {
    base = base.filter((w) => String(w.generation_type_id) === activeCat.value)
  }
  if (!kw) return base
  return base.filter(
    (w) => w.name.toLowerCase().includes(kw) || (w.description || '').toLowerCase().includes(kw) || (w.tags || []).some((t) => t.toLowerCase().includes(kw)),
  )
})

const MEDIA_LABEL: Record<string, string> = { image: '图片', video: '视频', audio: '音频', text: '文本' }

function pick(w: WfRow) {
  if (!w.current_version_id) return
  emit('pick', w.current_version_id, { workflowId: w.id, name: w.name, versionNo: 0 })
  emit('close')
}
</script>

<template>
  <Teleport to="body">
    <Transition name="wf-modal">
      <div v-if="open" class="wf-layer v2-theme" role="dialog" aria-modal="true">
        <header>
          <div>
            <h2>选择工作流</h2>
            <p>仅系统工作流库（Workflow / WorkflowVersion）· 含创作生成的全部工作流 · 本机 ComfyUI</p>
          </div>
          <button aria-label="关闭" @click="emit('close')">✕</button>
        </header>
        <div class="toolbar">
          <input v-model="keyword" placeholder="搜索名称 / 描述 / 标签…" spellcheck="false" />
        </div>
        <div v-if="categories.length" class="cats">
          <button :class="{ active: activeCat === CAT_ALL }" @click="activeCat = CAT_ALL">全部 <small>{{ rows.length }}</small></button>
          <button
            v-for="c in categories"
            :key="c.key"
            :class="{ active: activeCat === c.key }"
            @click="activeCat = c.key"
          >{{ c.name }} <small>{{ c.count }}</small></button>
        </div>
        <div class="list">
          <p v-if="loading" class="hint">加载中…</p>
          <p v-else-if="error" class="hint err">{{ error }}</p>
          <p v-else-if="!filtered.length" class="hint">
            {{ rows.length ? '没有匹配的工作流' : '系统工作流库为空：先在工作流页面注册/生成工作流' }}
          </p>
          <button
            v-for="w in filtered"
            :key="w.id"
            class="row"
            :class="{ selected: currentVersionId === w.current_version_id }"
            type="button"
            @click="pick(w)"
          >
            <span class="badge" :data-media="w.media_type">{{ MEDIA_LABEL[w.media_type] || w.media_type }}</span>
            <span class="name" :title="w.name">{{ w.name }}</span>
            <span class="desc" :title="w.description">{{ w.description || '—' }}</span>
            <span v-if="currentVersionId === w.current_version_id" class="cur">当前</span>
            <span class="go">选定并 Run ›</span>
          </button>
        </div>
        <footer>任务先入平台队列再派发本机 ComfyUI（不直连节点队列）· 无外部 API 模型 · 无门禁 · 无审批 · 无预置状态机</footer>
      </div>
    </Transition>
  </Teleport>
</template>

<style scoped>
.wf-layer {
  position: fixed;
  z-index: 1300;
  inset: clamp(16px, 6vh, 72px) auto;
  left: 50%;
  top: 14vh;
  transform: translateX(-50%);
  width: min(620px, calc(100vw - 32px));
  max-height: 72vh;
  display: grid;
  grid-template-rows: auto auto auto minmax(0, 1fr) auto;
  overflow: hidden;
  color: var(--ws-text);
  background: var(--ws-surface);
  border: 1px solid var(--ws-border-strong);
  border-radius: 14px;
  box-shadow: 0 28px 80px rgba(0, 0, 0, 0.55);
  font-size: 12px;
}
.wf-layer > header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 15px 20px 12px;
}
.wf-layer header h2 {
  margin: 0;
  font-size: 15px;
  letter-spacing: -0.01em;
}
.wf-layer header p {
  margin: 4px 0 0;
  color: var(--ws-text-subtle);
  font-size: 11px;
}
header button {
  display: grid;
  place-items: center;
  width: 32px;
  height: 32px;
  color: var(--ws-text-muted);
  cursor: pointer;
  background: var(--ws-surface-soft);
  border: 1px solid var(--ws-border);
  border-radius: 9px;
}
.toolbar {
  padding: 0 20px 10px;
}
.cats {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
  padding: 0 20px 12px;
  max-height: 88px;
  overflow-y: auto;
}
.cats button {
  padding: 5px 10px;
  font-size: 11px;
  color: var(--ws-text-muted);
  background: var(--ws-surface-soft);
  border: 1px solid var(--ws-border);
  border-radius: 999px;
  cursor: pointer;
}
.cats button small {
  margin-left: 4px;
  color: var(--ws-text-subtle);
  font: 9px ui-monospace, monospace;
}
.cats button.active {
  color: var(--ws-primary);
  border-color: var(--ws-primary);
  background: var(--ws-selected);
}
.toolbar input {
  width: 100%;
  padding: 8px 12px;
  color: var(--ws-text);
  font: inherit;
  background: var(--ws-bg-elevated);
  border: 1px solid var(--ws-border);
  border-radius: 9px;
}
.toolbar input:focus {
  outline: none;
  border-color: var(--ws-border-strong);
}
.list {
  overflow: auto;
  padding: 2px 12px 8px;
  display: grid;
  gap: 6px;
  align-content: start;
}
.hint {
  padding: 14px 8px;
  color: var(--ws-text-subtle);
  text-align: center;
}
.hint.err {
  color: var(--ws-danger);
}
.row {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 9px 11px;
  text-align: left;
  cursor: pointer;
  background: var(--ws-surface-soft);
  border: 1px solid var(--ws-border);
  border-radius: 10px;
  color: var(--ws-text);
  font-size: 12px;
}
.row:hover {
  border-color: var(--ws-border-strong);
}
.row.selected {
  border-color: color-mix(in srgb, var(--ws-primary) 60%, var(--ws-border));
}
.badge {
  flex: none;
  padding: 2px 8px;
  color: var(--ws-text-muted);
  font-size: 10px;
  font-weight: 700;
  background: var(--ws-bg-elevated);
  border: 1px solid var(--ws-border);
  border-radius: 999px;
}
.row .name {
  flex: none;
  max-width: 180px;
  overflow: hidden;
  font-weight: 600;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.row .desc {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  color: var(--ws-text-subtle);
  text-overflow: ellipsis;
  white-space: nowrap;
}
.cur {
  flex: none;
  padding: 1px 7px;
  color: var(--ws-on-primary);
  font-size: 10px;
  font-weight: 700;
  background: var(--ws-primary);
  border-radius: 999px;
}
.go {
  flex: none;
  color: var(--ws-primary);
  font-size: 11px;
}
footer {
  padding: 9px 20px;
  color: var(--ws-text-subtle);
  font-size: 10px;
  border-top: 1px solid var(--ws-border);
}
.wf-modal-enter-active,
.wf-modal-leave-active {
  transition: opacity 0.16s ease;
}
.wf-modal-enter-from,
.wf-modal-leave-to {
  opacity: 0;
}
</style>
