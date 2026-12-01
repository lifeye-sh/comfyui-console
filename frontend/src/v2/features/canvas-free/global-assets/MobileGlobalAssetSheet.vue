<script setup lang="ts">
import { ref } from 'vue'
import type { GlobalAssetItem, GlobalAssetVariant } from '@/api/modules'
import { assetKindIcon, assetKindLabel, type GlobalAssetStore } from './useGlobalAssetStore'

const props = defineProps<{
  open: boolean
  store: GlobalAssetStore
  selectedGeneratorCount: number
}>()

const emit = defineEmits<{
  close: []
  placeAsset: [asset: GlobalAssetItem, variant: GlobalAssetVariant | null]
}>()

const selectedVariant = ref<Record<number, number | null>>({})

function pickedVar(asset: GlobalAssetItem): GlobalAssetVariant | null {
  const vid = selectedVariant.value[asset.id]
  if (!vid) return null
  return (asset.variants || []).find((v) => v.id === vid) || null
}

function previewUrl(asset: GlobalAssetItem): string {
  const v = pickedVar(asset)
  const rid = v?.primary_resource_id ?? asset.primary_resource_id
  return rid ? props.store.thumbs.value[rid] || '' : ''
}

function place(asset: GlobalAssetItem) {
  const v = pickedVar(asset)
  const rid = v?.primary_resource_id ?? asset.primary_resource_id
  if (!rid) {
    props.store.openEditModal(asset.id)
    return
  }
  emit('placeAsset', asset, v)
  emit('close')
}
</script>

<template>
  <Teleport to="body">
    <div v-if="open" class="mga-backdrop v2-theme" @click.self="emit('close')">
      <section class="mga-sheet" role="dialog" aria-modal="true">
        <header>
          <div>
            <h3>全站角色 / 场景道具库</h3>
            <small>所有画布共享</small>
          </div>
          <div class="h-acts">
            <button type="button" class="btn-ghost" @click="store.legacyImportModalOpen.value = true">📦 迁移</button>
            <button
              type="button"
              class="btn-new"
              @click="store.openCreateModal(store.activeTab.value === 'character' ? 'character' : 'scene')"
            >＋ 新建</button>
            <button type="button" class="close-btn" @click="emit('close')">✕</button>
          </div>
        </header>

        <div class="tabs">
          <button type="button" :class="{ on: store.activeTab.value === 'character' }" @click="store.activeTab.value = 'character'">🎭 角色库</button>
          <button type="button" :class="{ on: store.activeTab.value === 'scene_prop' }" @click="store.activeTab.value = 'scene_prop'">🏞️ 场景道具库</button>
        </div>

        <div v-if="store.activeTab.value === 'scene_prop'" class="sub-tabs">
          <button type="button" :class="{ on: store.scenePropFilter.value === 'all' }" @click="store.scenePropFilter.value = 'all'">全部</button>
          <button type="button" :class="{ on: store.scenePropFilter.value === 'scene' }" @click="store.scenePropFilter.value = 'scene'">场景</button>
          <button type="button" :class="{ on: store.scenePropFilter.value === 'prop' }" @click="store.scenePropFilter.value = 'prop'">道具</button>
        </div>

        <div class="search-row">
          <input v-model="store.searchQuery.value" type="search" placeholder="搜索名称 / 别名 / 描述词…" />
        </div>

        <div class="list">
          <div v-if="store.loading.value" class="empty">加载中…</div>
          <div v-else-if="!store.filteredItems.value.length" class="empty">暂无匹配资产</div>
          <article v-for="asset in store.filteredItems.value" v-else :key="asset.id" class="card">
            <div class="card-row">
              <div class="thumb" @click="store.openEditModal(asset.id)">
                <img v-if="previewUrl(asset)" :src="previewUrl(asset)" alt="" />
                <span v-else>{{ assetKindIcon(asset.kind) }}</span>
              </div>
              <div class="meta">
                <div class="m-top">
                  <strong>{{ asset.name }}</strong>
                  <small>{{ assetKindLabel(asset.kind) }}</small>
                </div>
                <p>{{ pickedVar(asset)?.prompt_snippet || asset.prompt_snippet || '暂无设定词' }}</p>
                <div class="m-acts">
                  <button type="button" @click="store.openEditModal(asset.id)">✎ 详情</button>
                  <button type="button" class="primary" @click="place(asset)">
                    {{ selectedGeneratorCount === 1 ? '＋ 接入生成' : '＋ 放画布' }}
                  </button>
                </div>
              </div>
            </div>
            <div v-if="asset.variants?.length" class="var-row">
              <button type="button" :class="{ on: !selectedVariant[asset.id] }" @click="selectedVariant = { ...selectedVariant, [asset.id]: null }">默认</button>
              <button
                v-for="v in asset.variants"
                :key="v.id"
                type="button"
                :class="{ on: selectedVariant[asset.id] === v.id }"
                @click="selectedVariant = { ...selectedVariant, [asset.id]: v.id }"
              >{{ v.name }}</button>
            </div>
          </article>
        </div>
      </section>
    </div>
  </Teleport>
</template>

<style scoped>
.mga-backdrop {
  position: fixed; inset: 0; z-index: 1040; display: flex; align-items: flex-end;
  background: rgba(8, 12, 18, 0.72);
}
.mga-sheet {
  width: 100%; height: 86vh; display: grid; grid-template-rows: auto auto auto auto minmax(0, 1fr);
  background: var(--ws-surface); border-top: 1px solid var(--ws-border-strong);
  border-radius: 18px 18px 0 0; color: var(--ws-text); overflow: hidden;
}
header {
  padding: 13px 16px; display: flex; align-items: center; justify-content: space-between;
  border-bottom: 1px solid var(--ws-border);
}
header h3 { margin: 0; font-size: 16px; }
header small { font-size: 11px; color: var(--ws-text-muted); }
.h-acts { display: flex; gap: 8px; align-items: center; }
.btn-new {
  padding: 6px 12px; border-radius: 8px; border: 0;
  background: var(--v2-primary, var(--ws-primary)); color: #fff; font-size: 12px; font-weight: 600;
}
.btn-ghost {
  padding: 6px 9px; border-radius: 8px; border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft); color: var(--ws-text); font-size: 12px;
}
.close-btn {
  width: 32px; height: 32px; border-radius: 8px; border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft); color: var(--ws-text);
}
.tabs { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; padding: 10px 14px 4px; }
.tabs button {
  padding: 9px; border-radius: 9px; border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft); color: var(--ws-text-muted); font-size: 13px; font-weight: 600;
}
.tabs button.on {
  color: var(--ws-text); border-color: var(--v2-primary, var(--ws-primary));
  background: color-mix(in srgb, var(--v2-primary, var(--ws-primary)) 16%, transparent);
}
.sub-tabs { display: flex; gap: 6px; padding: 4px 14px; }
.sub-tabs button {
  flex: 1; padding: 5px; border-radius: 7px; border: 1px solid var(--ws-border);
  background: transparent; color: var(--ws-text-muted); font-size: 12px;
}
.sub-tabs button.on { color: var(--ws-text); background: var(--ws-surface-soft); }
.search-row { padding: 6px 14px 10px; border-bottom: 1px solid var(--ws-border); }
.search-row input {
  width: 100%; box-sizing: border-box; padding: 9px 12px; border-radius: 9px;
  border: 1px solid var(--ws-border); background: var(--ws-surface-soft); color: var(--ws-text); font-size: 13px;
}
.list { overflow: auto; padding: 12px 14px; display: grid; gap: 10px; align-content: start; }
.empty { padding: 40px 10px; text-align: center; color: var(--ws-text-muted); font-size: 13px; }
.card {
  padding: 10px; border-radius: 12px; border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft); display: grid; gap: 8px;
}
.card-row { display: grid; grid-template-columns: 74px minmax(0, 1fr); gap: 10px; }
.thumb {
  width: 74px; height: 74px; border-radius: 9px; overflow: hidden;
  border: 1px solid var(--ws-border); display: grid; place-items: center; background: rgba(0,0,0,0.2);
}
.thumb img { width: 100%; height: 100%; object-fit: cover; }
.meta { min-width: 0; display: grid; gap: 5px; }
.m-top { display: flex; justify-content: space-between; align-items: center; gap: 6px; }
.m-top small { font-size: 11px; color: var(--ws-text-muted); }
.meta p { margin: 0; font-size: 12px; color: var(--ws-text-muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.m-acts { display: flex; gap: 6px; justify-content: flex-end; }
.m-acts button {
  padding: 5px 10px; border-radius: 7px; border: 1px solid var(--ws-border);
  background: var(--ws-surface); color: var(--ws-text); font-size: 12px;
}
.m-acts button.primary {
  border: 0; background: var(--v2-primary, var(--ws-primary)); color: #fff; font-weight: 600;
}
.var-row { display: flex; flex-wrap: wrap; gap: 5px; }
.var-row button {
  padding: 3px 9px; border-radius: 999px; border: 1px solid var(--ws-border);
  background: transparent; color: var(--ws-text-muted); font-size: 11px;
}
.var-row button.on {
  color: var(--ws-text); border-color: var(--v2-primary, var(--ws-primary));
  background: color-mix(in srgb, var(--v2-primary, var(--ws-primary)) 16%, transparent);
}
</style>
