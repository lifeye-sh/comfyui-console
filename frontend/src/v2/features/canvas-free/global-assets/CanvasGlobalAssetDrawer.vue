<script setup lang="ts">
import { computed, ref } from 'vue'
import type { GlobalAssetItem, GlobalAssetVariant } from '@/api/modules'
import { assetKindIcon, assetKindLabel, type GlobalAssetStore } from './useGlobalAssetStore'

const props = defineProps<{
  store: GlobalAssetStore
  selectedGeneratorCount: number
}>()

const emit = defineEmits<{
  placeAsset: [asset: GlobalAssetItem, variant: GlobalAssetVariant | null]
}>()

const selectedVariantByAsset = ref<Record<number, number | null>>({})

function pickedVariant(asset: GlobalAssetItem): GlobalAssetVariant | null {
  const vid = selectedVariantByAsset.value[asset.id]
  if (!vid) return null
  return (asset.variants || []).find((v) => v.id === vid) || null
}

function selectVariant(assetId: number, variantId: number | null) {
  selectedVariantByAsset.value = { ...selectedVariantByAsset.value, [assetId]: variantId }
}

function previewThumb(asset: GlobalAssetItem): string {
  const v = pickedVariant(asset)
  const rid = v?.primary_resource_id ?? asset.primary_resource_id
  if (!rid) return ''
  return props.store.thumbs.value[rid] || ''
}

function effectiveRid(asset: GlobalAssetItem): number | null {
  const v = pickedVariant(asset)
  return v?.primary_resource_id ?? asset.primary_resource_id ?? null
}

function onDragStart(ev: DragEvent, asset: GlobalAssetItem) {
  const rid = effectiveRid(asset)
  if (!rid || !ev.dataTransfer) return
  const v = pickedVariant(asset)
  ev.dataTransfer.effectAllowed = 'copy'
  ev.dataTransfer.setData(
    'application/x-global-asset',
    JSON.stringify({ assetId: asset.id, variantId: v?.id ?? null }),
  )
}

function handlePlaceOrEdit(asset: GlobalAssetItem) {
  const rid = effectiveRid(asset)
  if (!rid) {
    props.store.openEditModal(asset.id)
    return
  }
  emit('placeAsset', asset, pickedVariant(asset))
}

const totalChars = computed(() => props.store.items.value.filter((i) => i.kind === 'character').length)
const totalSceneProps = computed(() => props.store.items.value.filter((i) => i.kind === 'scene' || i.kind === 'prop').length)
</script>

<template>
  <!-- 收起态：画布左侧边缘浮动胶囊 -->
  <button
    v-if="!store.drawerOpen.value"
    type="button"
    class="ga-edge-pill"
    title="展开全站角色库与场景道具库"
    @click="store.drawerOpen.value = true"
  >
    <span class="pill-icon">🎭</span>
    <span class="pill-text">角色 / 场景库</span>
    <small v-if="store.items.value.length">{{ store.items.value.length }}</small>
  </button>

  <!-- 展开态：桌面可折叠侧边抽屉 -->
  <aside v-else class="ga-drawer" @mousedown.stop>
    <header class="drawer-head">
      <div class="head-title">
        <strong>全站共享资产库</strong>
        <small>所有画布通用 · 拖拽或点击上画布</small>
      </div>
      <div class="head-actions">
        <button
          type="button"
          class="btn-migrate"
          title="从历史短剧项目一键导入角色、场景与道具"
          @click="store.legacyImportModalOpen.value = true"
        >📦 迁移</button>
        <button
          type="button"
          class="btn-new"
          :title="store.activeTab.value === 'character' ? '新建角色' : '新建场景或道具'"
          @click="store.openCreateModal(store.activeTab.value === 'character' ? 'character' : 'scene')"
        >
          ＋ 新建
        </button>
        <button type="button" class="btn-collapse" title="收起抽屉" @click="store.drawerOpen.value = false">‹</button>
      </div>
    </header>

    <!-- 双 Tab：角色库 / 场景道具库 -->
    <div class="drawer-tabs">
      <button
        type="button"
        :class="{ on: store.activeTab.value === 'character' }"
        @click="store.activeTab.value = 'character'"
      >
        🎭 角色库 ({{ totalChars }})
      </button>
      <button
        type="button"
        :class="{ on: store.activeTab.value === 'scene_prop' }"
        @click="store.activeTab.value = 'scene_prop'"
      >
        🏞️ 场景道具 ({{ totalSceneProps }})
      </button>
    </div>

    <!-- 场景道具子筛选 -->
    <div v-if="store.activeTab.value === 'scene_prop'" class="sub-filter">
      <button type="button" :class="{ on: store.scenePropFilter.value === 'all' }" @click="store.scenePropFilter.value = 'all'">全部</button>
      <button type="button" :class="{ on: store.scenePropFilter.value === 'scene' }" @click="store.scenePropFilter.value = 'scene'">🏞️ 场景</button>
      <button type="button" :class="{ on: store.scenePropFilter.value === 'prop' }" @click="store.scenePropFilter.value = 'prop'">🧰 道具</button>
    </div>

    <!-- 搜索与标签 -->
    <div class="search-box">
      <input
        v-model="store.searchQuery.value"
        type="search"
        placeholder="搜索名称、别名或描述词…"
      />
      <div v-if="store.allTags.value.length" class="tag-strip">
        <button
          type="button"
          class="tag-chip"
          :class="{ on: !store.selectedTag.value }"
          @click="store.selectedTag.value = ''"
        >全部标签</button>
        <button
          v-for="tag in store.allTags.value"
          :key="tag"
          type="button"
          class="tag-chip"
          :class="{ on: store.selectedTag.value === tag }"
          @click="store.selectedTag.value = store.selectedTag.value === tag ? '' : tag"
        >{{ tag }}</button>
      </div>
    </div>

    <!-- 列表 -->
    <div class="drawer-list">
      <div v-if="store.loading.value" class="list-hint">加载全站资产库…</div>
      <div v-else-if="store.error.value" class="list-err">
        {{ store.error.value }}
        <button type="button" @click="store.loadAll()">重试</button>
      </div>
      <div v-else-if="!store.filteredItems.value.length" class="list-empty">
        <p>当前分类暂无资产</p>
        <button
          type="button"
          class="btn-new"
          @click="store.openCreateModal(store.activeTab.value === 'character' ? 'character' : 'scene')"
        >＋ 创建第一个{{ store.activeTab.value === 'character' ? '角色' : '场景/道具' }}</button>
      </div>

      <article
        v-for="asset in store.filteredItems.value"
        v-else
        :key="asset.id"
        class="asset-card"
        :draggable="!!effectiveRid(asset)"
        @dragstart="onDragStart($event, asset)"
      >
        <div class="card-top">
          <div class="card-thumb" @click="store.openEditModal(asset.id)">
            <img v-if="previewThumb(asset)" :src="previewThumb(asset)" alt="" />
            <span v-else class="no-thumb">{{ assetKindIcon(asset.kind) }}</span>
            <span class="kind-badge">{{ assetKindLabel(asset.kind) }}</span>
          </div>
          <div class="card-info">
            <div class="card-title">
              <strong :title="asset.name" @click="store.openEditModal(asset.id)">{{ asset.name }}</strong>
              <button type="button" class="edit-btn" title="编辑详情 / 变体 / 历史版本" @click="store.openEditModal(asset.id)">✎</button>
            </div>
            <p class="prompt-preview">{{ pickedVariant(asset)?.prompt_snippet || asset.prompt_snippet || '暂无外貌或场景描述词' }}</p>
            <div class="card-acts">
              <button
                type="button"
                class="place-btn"
                :title="effectiveRid(asset) ? (selectedGeneratorCount === 1 ? '放置到画布并连入所选生成节点' : '放置到画布') : '请先设置主参考图'"
                @click="handlePlaceOrEdit(asset)"
              >
                <template v-if="!effectiveRid(asset)">设主图</template>
                <template v-else-if="selectedGeneratorCount === 1">＋ 接入生成</template>
                <template v-else>＋ 上画布</template>
              </button>
            </div>
          </div>
        </div>

        <!-- 造型/状态变体条 -->
        <div v-if="asset.variants && asset.variants.length" class="var-chips">
          <button
            type="button"
            class="v-chip"
            :class="{ on: !selectedVariantByAsset[asset.id] }"
            @click="selectVariant(asset.id, null)"
          >默认</button>
          <button
            v-for="v in asset.variants"
            :key="v.id"
            type="button"
            class="v-chip"
            :class="{ on: selectedVariantByAsset[asset.id] === v.id }"
            @click="selectVariant(asset.id, v.id)"
          >{{ v.name }}</button>
        </div>
      </article>
    </div>
  </aside>
</template>

<style scoped>
.ga-edge-pill {
  position: absolute;
  left: 12px;
  top: 50%;
  transform: translateY(-50%);
  z-index: 25;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 9px 12px;
  border-radius: 999px;
  border: 1px solid var(--ws-border-strong);
  background: color-mix(in srgb, var(--ws-surface) 92%, transparent);
  backdrop-filter: blur(14px);
  color: var(--ws-text);
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
  box-shadow: 0 8px 24px rgba(0, 0, 0, 0.35);
}
.ga-edge-pill:hover {
  border-color: var(--v2-primary, var(--ws-primary));
}
.ga-edge-pill small {
  padding: 1px 6px;
  border-radius: 999px;
  background: color-mix(in srgb, var(--v2-primary, var(--ws-primary)) 22%, transparent);
  font-size: 11px;
}
.ga-drawer {
  position: absolute;
  left: 12px;
  top: 12px;
  bottom: 70px;
  width: 336px;
  z-index: 28;
  display: grid;
  grid-template-rows: auto auto auto auto minmax(0, 1fr);
  background: color-mix(in srgb, var(--ws-surface) 94%, transparent);
  backdrop-filter: blur(18px);
  border: 1px solid var(--ws-border-strong);
  border-radius: 14px;
  color: var(--ws-text);
  box-shadow: 0 18px 46px rgba(0, 0, 0, 0.44);
  overflow: hidden;
}
.drawer-head {
  padding: 11px 12px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  border-bottom: 1px solid var(--ws-border);
}
.head-title { display: grid; gap: 2px; }
.head-title strong { font-size: 13px; }
.head-title small { font-size: 11px; color: var(--ws-text-muted); }
.head-actions { display: flex; align-items: center; gap: 6px; }
.btn-new {
  padding: 5px 10px;
  border-radius: 8px;
  border: 0;
  background: var(--v2-primary, var(--ws-primary));
  color: #fff;
  font-size: 11px;
  font-weight: 600;
  cursor: pointer;
}
.btn-migrate {
  padding: 5px 8px;
  border-radius: 8px;
  border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft);
  color: var(--ws-text);
  font-size: 11px;
  cursor: pointer;
}
.btn-collapse {
  width: 26px; height: 26px; border-radius: 7px; border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft); color: var(--ws-text); font-size: 15px; cursor: pointer;
}
.drawer-tabs {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 6px;
  padding: 8px 10px 6px;
}
.drawer-tabs button {
  padding: 7px 6px;
  border-radius: 8px;
  border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft);
  color: var(--ws-text-muted);
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
}
.drawer-tabs button.on {
  color: var(--ws-text);
  border-color: var(--v2-primary, var(--ws-primary));
  background: color-mix(in srgb, var(--v2-primary, var(--ws-primary)) 16%, transparent);
}
.sub-filter {
  display: flex;
  gap: 6px;
  padding: 0 10px 6px;
}
.sub-filter button {
  flex: 1;
  padding: 4px 6px;
  border-radius: 7px;
  border: 1px solid var(--ws-border);
  background: transparent;
  color: var(--ws-text-muted);
  font-size: 11px;
  cursor: pointer;
}
.sub-filter button.on {
  color: var(--ws-text);
  background: var(--ws-surface-soft);
  border-color: var(--ws-border-strong);
}
.search-box {
  padding: 0 10px 8px;
  display: grid;
  gap: 6px;
  border-bottom: 1px solid var(--ws-border);
}
.search-box input {
  width: 100%;
  box-sizing: border-box;
  padding: 7px 10px;
  border-radius: 8px;
  border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft);
  color: var(--ws-text);
  font-size: 12px;
}
.tag-strip {
  display: flex;
  gap: 5px;
  overflow-x: auto;
  padding-bottom: 2px;
}
.tag-chip {
  flex: 0 0 auto;
  padding: 3px 8px;
  border-radius: 999px;
  border: 1px solid var(--ws-border);
  background: transparent;
  color: var(--ws-text-muted);
  font-size: 11px;
  cursor: pointer;
}
.tag-chip.on {
  color: var(--ws-text);
  border-color: var(--v2-primary, var(--ws-primary));
  background: color-mix(in srgb, var(--v2-primary, var(--ws-primary)) 14%, transparent);
}
.drawer-list {
  overflow: auto;
  padding: 10px;
  display: grid;
  gap: 8px;
  align-content: start;
}
.list-hint, .list-err, .list-empty {
  padding: 28px 10px;
  text-align: center;
  font-size: 12px;
  color: var(--ws-text-muted);
  display: grid;
  gap: 10px;
  justify-items: center;
}
.list-err { color: var(--ws-danger); }
.asset-card {
  padding: 8px;
  border-radius: 10px;
  border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft);
  display: grid;
  gap: 7px;
}
.asset-card[draggable="true"] { cursor: grab; }
.card-top {
  display: grid;
  grid-template-columns: 68px minmax(0, 1fr);
  gap: 9px;
  align-items: start;
}
.card-thumb {
  position: relative;
  width: 68px;
  height: 68px;
  border-radius: 8px;
  overflow: hidden;
  border: 1px solid var(--ws-border);
  background: rgba(0, 0, 0, 0.25);
  cursor: pointer;
}
.card-thumb img { width: 100%; height: 100%; object-fit: cover; display: block; }
.no-thumb { width: 100%; height: 100%; display: grid; place-items: center; font-size: 22px; }
.kind-badge {
  position: absolute;
  left: 3px;
  bottom: 3px;
  padding: 1px 5px;
  border-radius: 5px;
  background: rgba(8, 12, 18, 0.78);
  color: #fff;
  font-size: 10px;
}
.card-info { min-width: 0; display: grid; gap: 4px; }
.card-title { display: flex; align-items: center; justify-content: space-between; gap: 4px; }
.card-title strong {
  font-size: 13px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  cursor: pointer;
}
.edit-btn {
  padding: 2px 6px;
  border-radius: 6px;
  border: 1px solid var(--ws-border);
  background: transparent;
  color: var(--ws-text-muted);
  font-size: 11px;
  cursor: pointer;
}
.prompt-preview {
  margin: 0;
  font-size: 11px;
  color: var(--ws-text-muted);
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
.card-acts { display: flex; justify-content: flex-end; }
.place-btn {
  padding: 4px 9px;
  border-radius: 7px;
  border: 1px solid var(--ws-border-strong);
  background: var(--ws-surface);
  color: var(--ws-text);
  font-size: 11px;
  font-weight: 600;
  cursor: pointer;
}
.place-btn:hover {
  border-color: var(--v2-primary, var(--ws-primary));
  background: color-mix(in srgb, var(--v2-primary, var(--ws-primary)) 16%, transparent);
}
.var-chips { display: flex; flex-wrap: wrap; gap: 4px; }
.v-chip {
  padding: 2px 7px;
  border-radius: 999px;
  border: 1px solid var(--ws-border);
  background: transparent;
  color: var(--ws-text-muted);
  font-size: 10px;
  cursor: pointer;
}
.v-chip.on {
  color: var(--ws-text);
  border-color: var(--v2-primary, var(--ws-primary));
  background: color-mix(in srgb, var(--v2-primary, var(--ws-primary)) 16%, transparent);
}
</style>
