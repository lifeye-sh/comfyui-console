<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { globalAssetApi, type GlobalAssetItem, type GlobalAssetKind, type GlobalAssetVariant } from '@/api/modules'
import AssetPicker from '@/v2/components/AssetPicker.vue'
import type { ResourceItem } from '@/v2/features/assets/model'
import { confirmDialog, toast } from '@/v2/composables/useFeedback'
import { assetKindLabel, type GlobalAssetStore } from './useGlobalAssetStore'
import GlobalAssetAiGenPanel from './GlobalAssetAiGenPanel.vue'

const props = defineProps<{
  open: boolean
  store: GlobalAssetStore
  assetId: number | null
  createKind: GlobalAssetKind | null
}>()

const emit = defineEmits<{
  close: []
  placeOnCanvas: [asset: GlobalAssetItem, variant?: GlobalAssetVariant | null]
}>()

const loading = ref(false)
const saving = ref(false)
const error = ref('')
const detail = ref<GlobalAssetItem | null>(null)

const form = ref({
  kind: 'character' as GlobalAssetKind,
  name: '',
  aliasesText: '',
  tagsText: '',
  prompt_snippet: '',
  negative_prompt: '',
  primary_resource_id: null as number | null,
  reference_resource_ids: [] as number[],
})

const pickerMode = ref<
  | { target: 'primary' }
  | { target: 'refs' }
  | { target: 'variant_primary' }
  | null
>(null)

const newVariantOpen = ref(false)
const variantForm = ref({
  name: '',
  prompt_snippet: '',
  primary_resource_id: null as number | null,
})
const savingVariant = ref(false)

const isEditing = computed(() => Boolean(props.assetId))
const variants = computed(() => detail.value?.variants || [])
const versions = computed(() => detail.value?.versions || [])

function parseCsvList(raw: string): string[] {
  return raw
    .split(/[,，、\n]/)
    .map((s) => s.trim())
    .filter(Boolean)
}

function hydrateForm(item: GlobalAssetItem) {
  form.value = {
    kind: item.kind,
    name: item.name,
    aliasesText: (item.aliases || []).join(', '),
    tagsText: (item.tags || []).join(', '),
    prompt_snippet: item.prompt_snippet || '',
    negative_prompt: item.negative_prompt || '',
    primary_resource_id: item.primary_resource_id ?? null,
    reference_resource_ids: [...(item.reference_resource_ids || [])],
  }
  const rids: Array<number | null> = [
    item.primary_resource_id,
    ...(item.reference_resource_ids || []),
    ...(item.variants || []).map((v) => v.primary_resource_id),
    ...(item.versions || []).map((v) => v.resource_id),
  ]
  void props.store.ensureThumbs(rids)
}

async function loadDetail() {
  if (!props.open) return
  error.value = ''
  newVariantOpen.value = false
  if (!props.assetId) {
    detail.value = null
    form.value = {
      kind: props.createKind || 'character',
      name: '',
      aliasesText: '',
      tagsText: '',
      prompt_snippet: '',
      negative_prompt: '',
      primary_resource_id: null,
      reference_resource_ids: [],
    }
    return
  }
  loading.value = true
  try {
    const got = await globalAssetApi.get(props.assetId)
    detail.value = got
    hydrateForm(got)
  } catch (e: any) {
    error.value = e?.response?.data?.detail || e?.message || '资产详情加载失败'
  } finally {
    loading.value = false
  }
}

watch(() => [props.open, props.assetId, props.createKind], () => {
  if (props.open) void loadDetail()
}, { immediate: true })

function thumbUrl(rid: number | null | undefined): string {
  if (!rid) return ''
  return props.store.thumbs.value[rid] || ''
}

function onPickerSelect(items: ResourceItem[]) {
  const mode = pickerMode.value
  pickerMode.value = null
  if (!mode || !items.length) return
  void props.store.ensureThumbs(items.map((i) => i.id))
  if (mode.target === 'primary') {
    form.value.primary_resource_id = items[0].id
  } else if (mode.target === 'refs') {
    const next = new Set(form.value.reference_resource_ids)
    for (const it of items) next.add(it.id)
    form.value.reference_resource_ids = [...next]
  } else if (mode.target === 'variant_primary') {
    variantForm.value.primary_resource_id = items[0].id
  }
}

function removeRef(rid: number) {
  form.value.reference_resource_ids = form.value.reference_resource_ids.filter((id) => id !== rid)
}

async function saveMain() {
  if (!form.value.name.trim() || saving.value) return
  saving.value = true
  error.value = ''
  try {
    const payload = {
      kind: form.value.kind,
      name: form.value.name.trim(),
      aliases: parseCsvList(form.value.aliasesText),
      tags: parseCsvList(form.value.tagsText),
      prompt_snippet: form.value.prompt_snippet.trim(),
      negative_prompt: form.value.negative_prompt.trim(),
      primary_resource_id: form.value.primary_resource_id,
      clear_primary_resource: form.value.primary_resource_id === null,
      reference_resource_ids: form.value.reference_resource_ids,
    }
    const saved = props.assetId
      ? await globalAssetApi.update(props.assetId, payload)
      : await globalAssetApi.create({
          kind: payload.kind,
          name: payload.name,
          aliases: payload.aliases,
          tags: payload.tags,
          prompt_snippet: payload.prompt_snippet,
          negative_prompt: payload.negative_prompt,
          primary_resource_id: payload.primary_resource_id,
          reference_resource_ids: payload.reference_resource_ids,
        })
    props.store.mergeUpdatedAsset(saved)
    detail.value = saved
    toast.success(props.assetId ? '已保存资产更新' : '已新建全局资产')
    if (!props.assetId) {
      emit('close')
    } else {
      hydrateForm(saved)
    }
  } catch (e: any) {
    error.value = e?.response?.data?.detail || e?.message || '保存失败'
  } finally {
    saving.value = false
  }
}

async function addVariant() {
  if (!detail.value || !variantForm.value.name.trim() || savingVariant.value) return
  savingVariant.value = true
  error.value = ''
  try {
    await globalAssetApi.createVariant(detail.value.id, {
      name: variantForm.value.name.trim(),
      prompt_snippet: variantForm.value.prompt_snippet.trim(),
      primary_resource_id: variantForm.value.primary_resource_id,
    })
    variantForm.value = { name: '', prompt_snippet: '', primary_resource_id: null }
    newVariantOpen.value = false
    await loadDetail()
    if (detail.value) props.store.mergeUpdatedAsset(detail.value)
    toast.success('已添加造型/状态变体')
  } catch (e: any) {
    error.value = e?.response?.data?.detail || e?.message || '添加变体失败'
  } finally {
    savingVariant.value = false
  }
}

async function removeVariant(v: GlobalAssetVariant) {
  if (!detail.value) return
  if (!(await confirmDialog({ title: '删除变体', message: `删除变体「${v.name}」？画布上已投放的节点图片不受影响。`, confirmText: '删除', tone: 'danger' }))) return
  try {
    await globalAssetApi.removeVariant(detail.value.id, v.id)
    await loadDetail()
    if (detail.value) props.store.mergeUpdatedAsset(detail.value)
    toast.success('已删除变体')
  } catch (e: any) {
    error.value = e?.response?.data?.detail || e?.message || '删除变体失败'
  }
}

async function adoptVer(verId: number) {
  if (!detail.value) return
  try {
    const updated = await globalAssetApi.adoptVersion(detail.value.id, verId)
    detail.value = updated
    hydrateForm(updated)
    props.store.mergeUpdatedAsset(updated)
    toast.success('已切换为主图（版本 v' + updated.version + '）')
  } catch (e: any) {
    error.value = e?.response?.data?.detail || e?.message || '切换主图失败'
  }
}

async function removeAsset() {
  if (!detail.value) return
  const target = detail.value
  if (!(await confirmDialog({
    title: '删除全局资产',
    message: `确认删除「${target.name}」？已有自由画布上的图片节点会继续保留原画面，不会损坏。`,
    confirmText: '确认删除',
    tone: 'danger',
  }))) return
  try {
    await globalAssetApi.remove(target.id)
    props.store.removeFromList(target.id)
    toast.success(`已删除「${target.name}」`)
    emit('close')
  } catch (e: any) {
    error.value = e?.response?.data?.detail || e?.message || '删除失败'
  }
}
</script>

<template>
  <Teleport to="body">
    <div v-if="open" class="ga-backdrop v2-theme" @click.self="emit('close')">
      <section class="ga-modal" role="dialog" aria-modal="true">
        <header class="ga-head">
          <div>
            <h2>{{ isEditing ? `编辑${assetKindLabel(form.kind)} · ${detail?.name || ''}` : `新建全局${assetKindLabel(form.kind)}` }}</h2>
            <p class="sub">全站共享资产 · 可在任意自由画布中引用与协同更新<template v-if="detail"> · 当前版本 v{{ detail.version }}</template></p>
          </div>
          <div class="head-acts">
            <button v-if="detail && detail.primary_resource_id" type="button" class="btn-primary-sm" @click="emit('placeOnCanvas', detail, null); emit('close')">＋ 放到画布</button>
            <button type="button" class="close-btn" aria-label="关闭" @click="emit('close')">✕</button>
          </div>
        </header>

        <p v-if="error" class="err-banner">{{ error }}</p>
        <div v-if="loading" class="loading-box">加载详情中…</div>

        <div v-else class="ga-body">
          <div class="main-cols">
            <!-- 左列：主图与参考图 -->
            <div class="visual-col">
              <div class="primary-box">
                <img v-if="thumbUrl(form.primary_resource_id)" :src="thumbUrl(form.primary_resource_id)" alt="" />
                <div v-else class="empty-img">未设主参考图</div>
                <div class="primary-acts">
                  <button type="button" @click="pickerMode = { target: 'primary' }">🖼 选择/上传主图</button>
                  <button v-if="form.primary_resource_id" type="button" class="ghost" @click="form.primary_resource_id = null">清空</button>
                </div>
              </div>

              <div class="refs-sec">
                <div class="sec-head">
                  <strong>附加参考图（三视图 / 多角度 / 细节）</strong>
                  <button type="button" class="mini-btn" @click="pickerMode = { target: 'refs' }">＋ 添加参考</button>
                </div>
                <div v-if="form.reference_resource_ids.length" class="ref-grid">
                  <div v-for="rid in form.reference_resource_ids" :key="rid" class="ref-thumb">
                    <img v-if="thumbUrl(rid)" :src="thumbUrl(rid)" alt="" />
                    <span v-else>#{{ rid }}</span>
                    <button type="button" class="ref-del" title="移除参考图" @click="removeRef(rid)">✕</button>
                  </div>
                </div>
                <p v-else class="hint">暂无附加参考图</p>
              </div>
            </div>

            <!-- 右列：基本设定与描述词 -->
            <div class="fields-col">
              <div class="row-2">
                <label class="field">
                  <span>资产分类</span>
                  <select v-model="form.kind">
                    <option value="character">角色</option>
                    <option value="scene">场景</option>
                    <option value="prop">道具</option>
                  </select>
                </label>
                <label class="field">
                  <span>名称 *</span>
                  <input v-model="form.name" maxlength="128" placeholder="如：林疏 / 霓虹雨夜巷口 / 青铜钥匙" />
                </label>
              </div>

              <div class="row-2">
                <label class="field">
                  <span>别名（逗号分隔，方便 @ 搜索）</span>
                  <input v-model="form.aliasesText" placeholder="如：女主, 小疏" />
                </label>
                <label class="field">
                  <span>标签（逗号分隔）</span>
                  <input v-model="form.tagsText" placeholder="如：现代都市, 主角, 赛博夜景" />
                </label>
              </div>

              <label class="field">
                <span>外貌 / 氛围提示词片段（@引用时直接插入生成节点）</span>
                <textarea
                  v-model="form.prompt_snippet"
                  rows="4"
                  placeholder="描述稳定的外貌特征、服装材质、场景光影或道具质感……"
                />
              </label>

              <label class="field">
                <span>避坑 / 负向提示词（可选）</span>
                <textarea
                  v-model="form.negative_prompt"
                  rows="2"
                  placeholder="不想出现的元素，如多余配饰、画风漂移要素……"
                />
              </label>

              <div class="save-bar">
                <button v-if="isEditing" type="button" class="btn-danger" @click="removeAsset">删除资产</button>
                <div class="spacer" />
                <button type="button" class="btn-primary" :disabled="saving || !form.name.trim()" @click="saveMain">
                  {{ saving ? '保存中…' : isEditing ? '保存基本设定' : '创建资产' }}
                </button>
              </div>
            </div>
          </div>

          <!-- AI 直接生图（仅编辑已有资产时展开） -->
          <GlobalAssetAiGenPanel
            v-if="detail"
            :asset="detail"
            :store="store"
            :draft-prompt="form.prompt_snippet"
            @updated="detail = $event; hydrateForm($event); store.mergeUpdatedAsset($event)"
          />

          <!-- 变体管理（仅编辑时可用） -->
          <section v-if="detail" class="sub-section">
            <div class="sec-head">
              <strong>造型 / 状态变体 ({{ variants.length }})</strong>
              <button type="button" class="mini-btn" @click="newVariantOpen = !newVariantOpen">
                {{ newVariantOpen ? '收起' : '＋ 添加造型/状态变体' }}
              </button>
            </div>
            <div v-if="newVariantOpen" class="variant-creator">
              <div class="row-var">
                <div class="var-img-pick" @click="pickerMode = { target: 'variant_primary' }">
                  <img v-if="thumbUrl(variantForm.primary_resource_id)" :src="thumbUrl(variantForm.primary_resource_id)" alt="" />
                  <span v-else>＋ 选图</span>
                </div>
                <div class="var-inputs">
                  <input v-model="variantForm.name" placeholder="变体名称，如：校服 / 战损 / 雨夜版" />
                  <textarea v-model="variantForm.prompt_snippet" rows="2" placeholder="变体补充描述词（如服装款式、光影变化）" />
                </div>
                <button type="button" class="btn-primary-sm" :disabled="savingVariant || !variantForm.name.trim()" @click="addVariant">
                  {{ savingVariant ? '添加中…' : '保存变体' }}
                </button>
              </div>
            </div>

            <div v-if="variants.length" class="variant-list">
              <div v-for="v in variants" :key="v.id" class="variant-card">
                <img v-if="thumbUrl(v.primary_resource_id)" :src="thumbUrl(v.primary_resource_id)" alt="" />
                <div v-else class="var-noimg">无图</div>
                <div class="var-info">
                  <div class="var-title">
                    <b>{{ v.name }}</b>
                    <small>v{{ v.version }}</small>
                  </div>
                  <p>{{ v.prompt_snippet || '无补充描述' }}</p>
                </div>
                <div class="var-acts">
                  <button type="button" class="mini-btn" @click="emit('placeOnCanvas', detail, v); emit('close')">上画布</button>
                  <button type="button" class="mini-del" title="删除变体" @click="removeVariant(v)">删除</button>
                </div>
              </div>
            </div>
            <p v-else class="hint">暂无变体，可为角色添加服装/战损状态，或为场景添加昼夜天气变体。</p>
          </section>

          <!-- 历史主图版本对比 -->
          <section v-if="detail && versions.length" class="sub-section">
            <div class="sec-head">
              <strong>主图版本历史 ({{ versions.length }})</strong>
              <small class="hint">切换主图不会破坏画布已有节点，画布节点会提示「有新版主图」可一键同步</small>
            </div>
            <div class="version-strip">
              <div v-for="ver in versions" :key="ver.id" class="ver-item" :class="{ current: ver.is_current }">
                <img v-if="thumbUrl(ver.resource_id)" :src="thumbUrl(ver.resource_id)" alt="" />
                <div v-else class="var-noimg">#{{ ver.resource_id }}</div>
                <div class="ver-meta">
                  <span>#v{{ ver.version_no }} · {{ ver.purpose }}</span>
                  <span v-if="ver.is_current" class="cur-tag">当前采用</span>
                  <button v-else type="button" class="mini-btn" @click="adoptVer(ver.id)">设为主图</button>
                </div>
              </div>
            </div>
          </section>
        </div>
      </section>
    </div>
  </Teleport>

  <AssetPicker
    :open="!!pickerMode"
    media-type="image"
    :multiple="pickerMode?.target === 'refs'"
    @select="onPickerSelect"
    @close="pickerMode = null"
  />
</template>

<style scoped>
.ga-backdrop {
  position: fixed;
  inset: 0;
  z-index: 1050;
  display: grid;
  place-items: center;
  background: rgba(8, 12, 18, 0.72);
  backdrop-filter: blur(8px);
  padding: 16px;
}
.ga-modal {
  width: min(920px, 96vw);
  max-height: 90vh;
  display: grid;
  grid-template-rows: auto auto minmax(0, 1fr);
  background: var(--ws-surface);
  border: 1px solid var(--ws-border-strong);
  border-radius: 16px;
  color: var(--ws-text);
  box-shadow: 0 24px 70px rgba(0, 0, 0, 0.5);
  overflow: hidden;
}
.ga-head {
  padding: 14px 18px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  border-bottom: 1px solid var(--ws-border);
}
.ga-head h2 { margin: 0; font-size: 16px; }
.ga-head .sub { margin: 3px 0 0; font-size: 12px; color: var(--ws-text-muted); }
.head-acts { display: flex; align-items: center; gap: 8px; }
.close-btn {
  width: 32px; height: 32px; border-radius: 8px; border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft); color: var(--ws-text); cursor: pointer;
}
.err-banner {
  margin: 0; padding: 8px 18px; font-size: 12px; color: var(--ws-danger);
  background: color-mix(in srgb, var(--ws-danger) 12%, transparent);
}
.loading-box { padding: 48px; text-align: center; color: var(--ws-text-muted); }
.ga-body { overflow: auto; padding: 16px 18px 20px; display: grid; gap: 18px; align-content: start; }
.main-cols { display: grid; grid-template-columns: 270px minmax(0, 1fr); gap: 18px; align-items: start; }
.visual-col { display: grid; gap: 14px; }
.primary-box {
  display: grid; gap: 8px; padding: 10px; border-radius: 12px;
  background: var(--ws-surface-soft); border: 1px solid var(--ws-border);
}
.primary-box img {
  width: 100%; aspect-ratio: 1; object-fit: contain; border-radius: 8px; background: rgba(0,0,0,0.22);
}
.empty-img {
  width: 100%; aspect-ratio: 1; display: grid; place-items: center; border-radius: 8px;
  border: 1px dashed var(--ws-border-strong); color: var(--ws-text-muted); font-size: 12px;
}
.primary-acts { display: flex; gap: 6px; }
.primary-acts button {
  flex: 1; padding: 6px 8px; border-radius: 8px; border: 1px solid var(--ws-border);
  background: var(--ws-surface); color: var(--ws-text); font-size: 12px; cursor: pointer;
}
.primary-acts button.ghost { flex: 0 0 auto; color: var(--ws-text-muted); }
.refs-sec, .sub-section { display: grid; gap: 8px; }
.sub-section { padding-top: 12px; border-top: 1px solid var(--ws-border); }
.sec-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap; font-size: 13px; }
.ref-grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 6px; }
.ref-thumb {
  position: relative; aspect-ratio: 1; border-radius: 8px; overflow: hidden;
  border: 1px solid var(--ws-border); background: rgba(0,0,0,0.2);
}
.ref-thumb img { width: 100%; height: 100%; object-fit: cover; display: block; }
.ref-del {
  position: absolute; top: 3px; right: 3px; width: 18px; height: 18px; border-radius: 999px;
  border: 0; background: rgba(0,0,0,0.7); color: #fff; font-size: 10px; cursor: pointer;
}
.fields-col { display: grid; gap: 12px; }
.row-2 { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
.field { display: grid; gap: 5px; font-size: 12px; }
.field span { color: var(--ws-text-muted); }
.field input, .field select, .field textarea,
.var-inputs input, .var-inputs textarea {
  width: 100%; box-sizing: border-box; padding: 8px 10px; border-radius: 8px;
  border: 1px solid var(--ws-border); background: var(--ws-surface-soft);
  color: var(--ws-text); font-size: 13px; font-family: inherit;
}
.save-bar { display: flex; align-items: center; gap: 10px; padding-top: 4px; }
.spacer { flex: 1; }
.btn-primary, .btn-primary-sm {
  padding: 8px 16px; border-radius: 9px; border: 0;
  background: var(--v2-primary, var(--ws-primary)); color: #fff; font-size: 13px; font-weight: 600; cursor: pointer;
}
.btn-primary-sm { padding: 6px 12px; font-size: 12px; }
.btn-primary:disabled, .btn-primary-sm:disabled { opacity: 0.5; cursor: not-allowed; }
.btn-danger {
  padding: 7px 12px; border-radius: 8px; border: 1px solid color-mix(in srgb, var(--ws-danger) 45%, transparent);
  background: transparent; color: var(--ws-danger); font-size: 12px; cursor: pointer;
}
.mini-btn {
  padding: 4px 9px; border-radius: 7px; border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft); color: var(--ws-text); font-size: 11px; cursor: pointer;
}
.mini-del {
  padding: 4px 8px; border-radius: 7px; border: 1px solid var(--ws-border);
  background: transparent; color: var(--ws-danger); font-size: 11px; cursor: pointer;
}
.hint { margin: 0; font-size: 12px; color: var(--ws-text-muted); }
.variant-creator {
  padding: 10px; border-radius: 10px; background: var(--ws-surface-soft); border: 1px solid var(--ws-border);
}
.row-var { display: grid; grid-template-columns: 74px minmax(0, 1fr) auto; gap: 10px; align-items: center; }
.var-img-pick {
  width: 74px; height: 74px; border-radius: 8px; border: 1px dashed var(--ws-border-strong);
  display: grid; place-items: center; font-size: 11px; color: var(--ws-text-muted); cursor: pointer; overflow: hidden;
}
.var-img-pick img { width: 100%; height: 100%; object-fit: cover; }
.var-inputs { display: grid; gap: 6px; }
.variant-list { display: grid; grid-template-columns: repeat(auto-fill, minmax(260px, 1fr)); gap: 10px; }
.variant-card {
  display: grid; grid-template-columns: 56px minmax(0, 1fr) auto; gap: 10px; align-items: center;
  padding: 8px; border-radius: 10px; background: var(--ws-surface-soft); border: 1px solid var(--ws-border);
}
.variant-card img, .var-noimg {
  width: 56px; height: 56px; border-radius: 7px; object-fit: cover; background: rgba(0,0,0,0.2);
}
.var-noimg { display: grid; place-items: center; font-size: 11px; color: var(--ws-text-muted); }
.var-info { min-width: 0; }
.var-title { display: flex; align-items: center; gap: 6px; font-size: 13px; }
.var-title small { color: var(--ws-text-muted); font-size: 11px; }
.var-info p { margin: 3px 0 0; font-size: 11px; color: var(--ws-text-muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.var-acts { display: flex; flex-direction: column; gap: 4px; }
.version-strip { display: grid; grid-template-columns: repeat(auto-fill, minmax(128px, 1fr)); gap: 8px; }
.ver-item {
  display: grid; gap: 6px; padding: 6px; border-radius: 9px;
  border: 1px solid var(--ws-border); background: var(--ws-surface-soft);
}
.ver-item.current { border-color: var(--v2-primary, var(--ws-primary)); }
.ver-item img { width: 100%; aspect-ratio: 1; object-fit: cover; border-radius: 6px; }
.ver-meta { display: flex; align-items: center; justify-content: space-between; gap: 4px; font-size: 11px; }
.cur-tag { color: var(--ws-success); font-weight: 600; }

@media (max-width: 720px) {
  .main-cols, .row-2, .row-var { grid-template-columns: 1fr; }
}
</style>
