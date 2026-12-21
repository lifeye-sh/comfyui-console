import { computed, ref } from 'vue'
import {
  globalAssetApi,
  type GlobalAssetItem,
  type GlobalAssetKind,
  type GlobalAssetSummaryEntry,
  type GlobalAssetVariant,
} from '@/api/modules'
import { getGridThumbObjectUrlCached } from '../canvasResourceCache'

export type GlobalAssetDrawerTab = 'character' | 'scene_prop'
export type ScenePropFilter = 'all' | 'scene' | 'prop'

export interface NodeAssetSyncStatus {
  assetId: number
  variantId: number | null
  kind: GlobalAssetKind
  name: string
  variantName: string
  hasUpdate: boolean
  isDeleted: boolean
  latestResourceId: number | null
  latestVersion: number
}

export function assetKindLabel(kind?: string): string {
  if (kind === 'character') return '角色'
  if (kind === 'scene') return '场景'
  if (kind === 'prop') return '道具'
  return '资产'
}

export function assetKindIcon(kind?: string): string {
  if (kind === 'character') return '🎭'
  if (kind === 'scene') return '🏞️'
  if (kind === 'prop') return '🧰'
  return '🧩'
}

export function createGlobalAssetStore() {
  const items = ref<GlobalAssetItem[]>([])
  const allTags = ref<string[]>([])
  const loading = ref(false)
  let loaded = false
  let loadPromise: Promise<void> | null = null
  const error = ref('')
  const drawerOpen = ref(false)
  const mobileSheetOpen = ref(false)
  const activeTab = ref<GlobalAssetDrawerTab>('character')
  const scenePropFilter = ref<ScenePropFilter>('all')
  const searchQuery = ref('')
  const selectedTag = ref('')
  const detailAssetId = ref<number | null>(null)
  const detailModalOpen = ref(false)
  const detailCreateKind = ref<GlobalAssetKind | null>(null)
  const legacyImportModalOpen = ref(false)
  const thumbs = ref<Record<number, string>>({})
  const summaryMap = ref<Record<number, GlobalAssetSummaryEntry>>({})

  async function ensureThumbs(resourceIds: Array<number | null | undefined>) {
    const missing = [...new Set(resourceIds.filter((id): id is number => typeof id === 'number' && id > 0 && !thumbs.value[id]))]
    if (!missing.length) return
    const next: Record<number, string> = {}
    await Promise.all(
      missing.map(async (rid) => {
        try {
          next[rid] = await getGridThumbObjectUrlCached(rid)
        } catch {
          // ignore broken thumbnails
        }
      }),
    )
    if (Object.keys(next).length) {
      thumbs.value = { ...thumbs.value, ...next }
    }
  }

  function refreshSummaryFromItems(list: GlobalAssetItem[]) {
    const next = { ...summaryMap.value }
    for (const item of list) {
      const variants: NonNullable<GlobalAssetSummaryEntry['variants']> = {}
      for (const v of item.variants || []) {
        variants[String(v.id)] = {
          id: v.id,
          name: v.name,
          version: v.version,
          primary_resource_id: v.primary_resource_id,
          deleted: false,
        }
      }
      next[item.id] = {
        id: item.id,
        kind: item.kind,
        name: item.name,
        version: item.version,
        primary_resource_id: item.primary_resource_id,
        prompt_snippet: item.prompt_snippet,
        deleted: false,
        variants,
      }
    }
    summaryMap.value = next
  }

  async function loadAll() {
    if (loadPromise) return loadPromise
    loading.value = true
    error.value = ''
    loadPromise = (async () => {
      try {
        const res = await globalAssetApi.list()
        items.value = res.items || []
        allTags.value = res.all_tags || []
        loaded = true
        refreshSummaryFromItems(items.value)
        const rids: Array<number | null> = []
        for (const it of items.value) {
          rids.push(it.primary_resource_id)
          for (const v of it.variants || []) rids.push(v.primary_resource_id)
        }
        void ensureThumbs(rids)
      } catch (e: any) {
        error.value = e?.response?.data?.detail || e?.message || '全局资产库加载失败'
      } finally {
        loading.value = false
        loadPromise = null
      }
    })()
    return loadPromise
  }

  function ensureLoaded() {
    if (loaded || loadPromise) return loadPromise ?? Promise.resolve()
    return loadAll()
  }

  async function syncSummaryBatch(assetIds: number[]) {
    const clean = [...new Set(assetIds.filter((id) => Number.isFinite(id) && id > 0))]
    if (!clean.length) return
    try {
      const res = await globalAssetApi.summaryBatch(clean)
      const next = { ...summaryMap.value }
      for (const [k, entry] of Object.entries(res.items || {})) {
        const id = Number(k)
        if (id > 0) next[id] = entry
      }
      summaryMap.value = next
    } catch {
      // summary check is best-effort
    }
  }

  function mergeUpdatedAsset(updated: GlobalAssetItem) {
    const idx = items.value.findIndex((i) => i.id === updated.id)
    if (idx >= 0) {
      const copy = [...items.value]
      copy[idx] = updated
      items.value = copy
    } else {
      items.value = [updated, ...items.value]
    }
    const tags = new Set(allTags.value)
    for (const t of updated.tags || []) tags.add(t)
    allTags.value = [...tags].sort()
    refreshSummaryFromItems([updated])
    void ensureThumbs([
      updated.primary_resource_id,
      ...(updated.reference_resource_ids || []),
      ...(updated.variants || []).map((v) => v.primary_resource_id),
    ])
  }

  function removeFromList(assetId: number) {
    items.value = items.value.filter((i) => i.id !== assetId)
    summaryMap.value = {
      ...summaryMap.value,
      [assetId]: { id: assetId, deleted: true },
    }
  }

  const filteredItems = computed(() => {
    const q = searchQuery.value.trim().toLowerCase()
    const tag = selectedTag.value.trim()
    return items.value.filter((it) => {
      if (activeTab.value === 'character') {
        if (it.kind !== 'character') return false
      } else {
        if (scenePropFilter.value === 'all') {
          if (it.kind !== 'scene' && it.kind !== 'prop') return false
        } else if (it.kind !== scenePropFilter.value) {
          return false
        }
      }
      if (tag && !(it.tags || []).includes(tag)) return false
      if (q) {
        const hay = [
          it.name,
          ...(it.aliases || []),
          ...(it.tags || []),
          it.prompt_snippet,
          ...(it.variants || []).map((v) => v.name),
        ]
          .join(' ')
          .toLowerCase()
        if (!hay.includes(q)) return false
      }
      return true
    })
  })

  function effectiveResourceAndPrompt(
    asset: GlobalAssetItem,
    variant?: GlobalAssetVariant | null,
  ): { resourceId: number | null; promptSnippet: string; version: number; variantId: number | null; variantName: string } {
    if (variant) {
      const mergedPrompt = [asset.prompt_snippet, variant.prompt_snippet].filter(Boolean).join(', ')
      return {
        resourceId: variant.primary_resource_id ?? asset.primary_resource_id ?? null,
        promptSnippet: mergedPrompt,
        version: variant.version || 1,
        variantId: variant.id,
        variantName: variant.name,
      }
    }
    return {
      resourceId: asset.primary_resource_id ?? null,
      promptSnippet: asset.prompt_snippet || '',
      version: asset.version || 1,
      variantId: null,
      variantName: '',
    }
  }

  function getNodeSyncStatus(payload: Record<string, any> | null | undefined): NodeAssetSyncStatus | null {
    if (!payload) return null
    const assetId = Number(payload.global_asset_id || 0)
    if (!assetId) return null
    const variantId = payload.global_asset_variant_id ? Number(payload.global_asset_variant_id) : null
    const localVer = Number(payload.global_asset_version || 1)
    const localRid = Number(payload.resource_id || 0)
    const fallbackKind = (payload.global_asset_kind || 'character') as GlobalAssetKind
    const fallbackName = String(payload.global_asset_name || '已关联资产')
    const fallbackVarName = String(payload.global_asset_variant_name || '')

    const entry = summaryMap.value[assetId]
    if (!entry) {
      return {
        assetId,
        variantId,
        kind: fallbackKind,
        name: fallbackName,
        variantName: fallbackVarName,
        hasUpdate: false,
        isDeleted: false,
        latestResourceId: null,
        latestVersion: localVer,
      }
    }
    if (entry.deleted) {
      return {
        assetId,
        variantId,
        kind: fallbackKind,
        name: fallbackName,
        variantName: fallbackVarName,
        hasUpdate: false,
        isDeleted: true,
        latestResourceId: null,
        latestVersion: localVer,
      }
    }

    if (variantId && entry.variants?.[String(variantId)]) {
      const v = entry.variants[String(variantId)]
      if (v.deleted) {
        return {
          assetId,
          variantId,
          kind: entry.kind || fallbackKind,
          name: entry.name || fallbackName,
          variantName: fallbackVarName,
          hasUpdate: false,
          isDeleted: true,
          latestResourceId: null,
          latestVersion: localVer,
        }
      }
      const latestRid = v.primary_resource_id ?? entry.primary_resource_id ?? null
      const latestVer = Number(v.version || 1)
      const hasUpdate = Boolean(latestRid && (latestRid !== localRid || latestVer > localVer))
      return {
        assetId,
        variantId,
        kind: entry.kind || fallbackKind,
        name: entry.name || fallbackName,
        variantName: v.name || fallbackVarName,
        hasUpdate,
        isDeleted: false,
        latestResourceId: latestRid,
        latestVersion: latestVer,
      }
    }

    const latestRid = entry.primary_resource_id ?? null
    const latestVer = Number(entry.version || 1)
    const hasUpdate = Boolean(latestRid && (latestRid !== localRid || latestVer > localVer))
    return {
      assetId,
      variantId: null,
      kind: entry.kind || fallbackKind,
      name: entry.name || fallbackName,
      variantName: '',
      hasUpdate,
      isDeleted: false,
      latestResourceId: latestRid,
      latestVersion: latestVer,
    }
  }

  function openCreateModal(kind: GlobalAssetKind) {
    detailAssetId.value = null
    detailCreateKind.value = kind
    detailModalOpen.value = true
  }

  function openEditModal(assetId: number) {
    detailCreateKind.value = null
    detailAssetId.value = assetId
    detailModalOpen.value = true
  }

  function openAssetInDrawer(assetId: number, openEdit = false) {
    const found = items.value.find((i) => i.id === assetId)
    if (found) {
      activeTab.value = found.kind === 'character' ? 'character' : 'scene_prop'
      if (found.kind !== 'character') scenePropFilter.value = 'all'
    }
    drawerOpen.value = true
    if (openEdit) openEditModal(assetId)
  }

  return {
    items,
    allTags,
    loading,
    error,
    drawerOpen,
    mobileSheetOpen,
    activeTab,
    scenePropFilter,
    searchQuery,
    selectedTag,
    detailAssetId,
    detailModalOpen,
    detailCreateKind,
    legacyImportModalOpen,
    thumbs,
    summaryMap,
    filteredItems,
    loadAll,
    ensureLoaded,
    syncSummaryBatch,
    mergeUpdatedAsset,
    removeFromList,
    ensureThumbs,
    effectiveResourceAndPrompt,
    getNodeSyncStatus,
    openCreateModal,
    openEditModal,
    openAssetInDrawer,
  }
}

export type GlobalAssetStore = ReturnType<typeof createGlobalAssetStore>
