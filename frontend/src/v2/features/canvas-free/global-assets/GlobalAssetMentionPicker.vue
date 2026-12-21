<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type { GlobalAssetItem, GlobalAssetVariant } from '@/api/modules'
import { assetKindIcon, assetKindLabel } from './useGlobalAssetStore'
import { getGridThumbObjectUrlCached } from '../canvasResourceCache'
import type { MentionCanvasMediaItem, MentionSelection } from './mentionPrompt'

export type { MentionCanvasMediaItem, MentionSelection }

const props = withDefaults(
  defineProps<{
    open: boolean
    assets: GlobalAssetItem[]
    canvasMedia?: MentionCanvasMediaItem[]
    thumbs: Record<number, string>
    initialQuery?: string
    autoWire: boolean
    imageRefPrompt?: boolean
  }>(),
  {
    canvasMedia: () => [],
    imageRefPrompt: true,
  },
)

const emit = defineEmits<{
  close: []
  'update:autoWire': [val: boolean]
  'update:imageRefPrompt': [val: boolean]
  confirm: [selections: MentionSelection[]]
}>()

type KindFilter = 'all' | 'canvas_image' | 'canvas_video' | 'character' | 'scene' | 'prop'
type ViewMode = 'grid' | 'list'

const query = ref('')
const kindFilter = ref<KindFilter>('all')
const viewMode = ref<ViewMode>('grid')
const selectedOrder = ref<string[]>([])
const extraThumbs = ref<Record<number, string>>({})

function makeGlobalKey(assetId: number, variantId: number | null): string {
  return `asset:${assetId}:${variantId ?? 0}`
}

function makeCanvasKey(nodeId: string): string {
  return `canvas:${nodeId}`
}

async function ensureCanvasMediaThumbs() {
  const missing = [...new Set(
    (props.canvasMedia || [])
      .map((m) => m.resourceId)
      .filter((rid) => rid > 0 && !props.thumbs[rid] && !extraThumbs.value[rid]),
  )]
  if (!missing.length) return
  const resolved: Record<number, string> = {}
  await Promise.all(
    missing.map(async (rid) => {
      try {
        resolved[rid] = await getGridThumbObjectUrlCached(rid)
      } catch {
        // 缩略图加载失败时展示默认图标
      }
    }),
  )
  if (Object.keys(resolved).length) {
    extraThumbs.value = { ...extraThumbs.value, ...resolved }
  }
}

watch(
  () => props.open,
  (isOpen) => {
    if (!isOpen) return
    query.value = props.initialQuery || ''
    selectedOrder.value = []
    void ensureCanvasMediaThumbs()
  },
  { immediate: true },
)

watch(
  () => props.canvasMedia,
  () => {
    if (props.open) void ensureCanvasMediaThumbs()
  },
)

watch(
  () => props.initialQuery,
  (nextQ) => {
    if (props.open && typeof nextQ === 'string') {
      query.value = nextQ
    }
  },
)

const filteredCanvasMedia = computed(() => {
  if (kindFilter.value === 'character' || kindFilter.value === 'scene' || kindFilter.value === 'prop') {
    return []
  }
  const q = query.value.trim().toLowerCase()
  return (props.canvasMedia || []).filter((m) => {
    if (kindFilter.value === 'canvas_image' && m.mediaType !== 'image') return false
    if (kindFilter.value === 'canvas_video' && m.mediaType !== 'video') return false
    if (!q) return true
    return [m.title, m.subtitle, `素材 #${m.resourceId}`, `节点 #${m.nodeId}`]
      .join(' ')
      .toLowerCase()
      .includes(q)
  })
})

const filtered = computed(() => {
  if (kindFilter.value === 'canvas_image' || kindFilter.value === 'canvas_video') {
    return []
  }
  const q = query.value.trim().toLowerCase()
  return (props.assets || []).filter((a) => {
    if (kindFilter.value !== 'all' && a.kind !== kindFilter.value) return false
    if (!q) return true
    return [
      a.name,
      ...(a.aliases || []),
      ...(a.tags || []),
      a.prompt_snippet,
      ...(a.variants || []).map((v) => `${v.name} ${v.prompt_snippet}`),
    ]
      .join(' ')
      .toLowerCase()
      .includes(q)
  })
})

const canvasImageCount = computed(() => (props.canvasMedia || []).filter((m) => m.mediaType === 'image').length)
const canvasVideoCount = computed(() => (props.canvasMedia || []).filter((m) => m.mediaType === 'video').length)

const filteredGlobalCards = computed(() => {
  const cards: Array<{ asset: GlobalAssetItem; variant: GlobalAssetVariant | null }> = []
  for (const a of filtered.value) {
    cards.push({ asset: a, variant: null })
    for (const v of a.variants || []) {
      cards.push({ asset: a, variant: v })
    }
  }
  return cards
})

function toggleKey(k: string) {
  const idx = selectedOrder.value.indexOf(k)
  if (idx >= 0) {
    selectedOrder.value = selectedOrder.value.filter((item) => item !== k)
  } else {
    selectedOrder.value = [...selectedOrder.value, k]
  }
}

function togglePick(assetId: number, variantId: number | null) {
  toggleKey(makeGlobalKey(assetId, variantId))
}

function toggleCanvasPick(nodeId: string) {
  toggleKey(makeCanvasKey(nodeId))
}

function isPicked(assetId: number, variantId: number | null): boolean {
  return selectedOrder.value.includes(makeGlobalKey(assetId, variantId))
}

function isCanvasPicked(nodeId: string): boolean {
  return selectedOrder.value.includes(makeCanvasKey(nodeId))
}

function pickOrder(assetId: number, variantId: number | null): number | null {
  const idx = selectedOrder.value.indexOf(makeGlobalKey(assetId, variantId))
  return idx >= 0 ? idx + 1 : null
}

function canvasPickOrder(nodeId: string): number | null {
  const idx = selectedOrder.value.indexOf(makeCanvasKey(nodeId))
  return idx >= 0 ? idx + 1 : null
}

function directInsert(asset: GlobalAssetItem, variant: GlobalAssetVariant | null) {
  emit('confirm', [{ source: 'global_asset', asset, variant }])
}

function directInsertCanvas(media: MentionCanvasMediaItem) {
  emit('confirm', [{ source: 'canvas_media', media }])
}

function confirmBatch() {
  if (!selectedOrder.value.length) return
  const lookup = new Map<string, MentionSelection>()
  for (const m of props.canvasMedia || []) {
    lookup.set(makeCanvasKey(m.nodeId), { source: 'canvas_media', media: m })
  }
  for (const a of props.assets || []) {
    lookup.set(makeGlobalKey(a.id, null), { source: 'global_asset', asset: a, variant: null })
    for (const v of a.variants || []) {
      lookup.set(makeGlobalKey(a.id, v.id), { source: 'global_asset', asset: a, variant: v })
    }
  }
  const out = selectedOrder.value
    .map((k) => lookup.get(k))
    .filter((item): item is MentionSelection => Boolean(item))
  if (out.length) emit('confirm', out)
}

function thumbOf(rid: number | null | undefined): string {
  return rid ? props.thumbs[rid] || extraThumbs.value[rid] || '' : ''
}
</script>

<template>
  <Teleport to="body">
    <div v-if="open" class="mp-backdrop v2-theme" @mousedown.stop @click.self="emit('close')">
      <section class="mp-panel" role="dialog" aria-modal="true" @mousedown.stop @click.stop>
        <header class="mp-head">
          <div>
            <strong>@ 引用画布图片/视频 & 全局角色场景道具</strong>
            <small>可混选本画布图片、视频与全局资产造型，自动按顺序生成「图1是…」并连线</small>
          </div>
          <button type="button" class="mp-close" @click="emit('close')">✕</button>
        </header>

        <div class="mp-toolbar">
          <div class="mp-search-row">
            <input
              v-model="query"
              type="search"
              placeholder="搜索画布媒体名称、节点号或全球资产/造型…"
              @keydown.stop
              @keydown.esc="emit('close')"
            />
            <div class="mp-view-switch" role="group" aria-label="显示方式">
              <button type="button" :class="{ on: viewMode === 'grid' }" title="缩略图视图" @click="viewMode = 'grid'">
                ⊞ 缩略图
              </button>
              <button type="button" :class="{ on: viewMode === 'list' }" title="列表视图" @click="viewMode = 'list'">
                ☰ 列表
              </button>
            </div>
          </div>
          <div class="mp-kinds">
            <button type="button" :class="{ on: kindFilter === 'all' }" @click="kindFilter = 'all'">全部</button>
            <button type="button" :class="{ on: kindFilter === 'canvas_image' }" @click="kindFilter = 'canvas_image'">🖼️ 画布图片 ({{ canvasImageCount }})</button>
            <button type="button" :class="{ on: kindFilter === 'canvas_video' }" @click="kindFilter = 'canvas_video'">🎬 画布视频 ({{ canvasVideoCount }})</button>
            <button type="button" :class="{ on: kindFilter === 'character' }" @click="kindFilter = 'character'">🎭 角色</button>
            <button type="button" :class="{ on: kindFilter === 'scene' }" @click="kindFilter = 'scene'">🏞️ 场景</button>
            <button type="button" :class="{ on: kindFilter === 'prop' }" @click="kindFilter = 'prop'">🧰 道具</button>
          </div>
        </div>

        <div class="mp-body">
          <div v-if="!filteredCanvasMedia.length && !filtered.length" class="mp-empty">暂无匹配的画布图片/视频或全局资产</div>

          <section v-if="filteredCanvasMedia.length" class="mp-section">
            <div class="mp-sec-head">
              <span>本画布图片与视频</span>
              <small>{{ filteredCanvasMedia.length }} 项（视频连入图片槽位默认提取尾帧）</small>
            </div>
            <div v-if="viewMode === 'grid'" class="mp-grid">
              <article
                v-for="m in filteredCanvasMedia"
                :key="makeCanvasKey(m.nodeId)"
                class="mp-card"
                :class="{ checked: isCanvasPicked(m.nodeId) }"
                @click="toggleCanvasPick(m.nodeId)"
              >
                <div class="mp-card-media">
                  <img v-if="thumbOf(m.resourceId)" :src="thumbOf(m.resourceId)" alt="" />
                  <span v-else class="mp-card-fallback">{{ m.mediaType === 'video' ? '🎬' : '🖼️' }}</span>
                  <div class="mp-card-top">
                    <label class="mp-card-check" @click.stop>
                      <input
                        type="checkbox"
                        :checked="isCanvasPicked(m.nodeId)"
                        @change="toggleCanvasPick(m.nodeId)"
                      />
                      <span v-if="canvasPickOrder(m.nodeId)" class="mp-order">#{{ canvasPickOrder(m.nodeId) }}</span>
                    </label>
                    <button type="button" class="mp-card-quick" @click.stop="directInsertCanvas(m)">直插</button>
                  </div>
                  <div class="mp-card-badges">
                    <span class="mp-tag" :class="{ video: m.mediaType === 'video' }">
                      {{ m.mediaType === 'video' ? '🎬 视频' : '🖼️ 图片' }}
                    </span>
                    <span v-if="m.connectedToTarget" class="mp-tag linked">已连线</span>
                  </div>
                </div>
                <div class="mp-card-meta">
                  <b :title="m.title">{{ m.title }}</b>
                  <small :title="m.subtitle">{{ m.subtitle }}</small>
                </div>
              </article>
            </div>
            <template v-else>
              <article v-for="m in filteredCanvasMedia" :key="makeCanvasKey(m.nodeId)" class="mp-group">
                <div class="mp-row" :class="{ checked: isCanvasPicked(m.nodeId) }" @click="toggleCanvasPick(m.nodeId)">
                  <input
                    type="checkbox"
                    :checked="isCanvasPicked(m.nodeId)"
                    @click.stop="toggleCanvasPick(m.nodeId)"
                  />
                  <div class="mp-thumb">
                    <img v-if="thumbOf(m.resourceId)" :src="thumbOf(m.resourceId)" alt="" />
                    <span v-else>{{ m.mediaType === 'video' ? '🎬' : '🖼️' }}</span>
                    <span v-if="m.mediaType === 'video'" class="mp-video-badge">视频</span>
                  </div>
                  <div class="mp-copy">
                    <div class="mp-title">
                      <b>{{ m.title }}</b>
                      <span class="mp-tag" :class="{ video: m.mediaType === 'video' }">
                        {{ m.mediaType === 'video' ? '🎬 画布视频' : '🖼️ 画布图片' }}
                      </span>
                      <span v-if="m.connectedToTarget" class="mp-tag linked">已连线</span>
                      <span v-if="canvasPickOrder(m.nodeId)" class="mp-order">#{{ canvasPickOrder(m.nodeId) }}</span>
                    </div>
                    <p>{{ m.subtitle }}</p>
                  </div>
                  <button type="button" class="mp-quick" @click.stop="directInsertCanvas(m)">直插</button>
                </div>
              </article>
            </template>
          </section>

          <div v-if="filtered.length && filteredCanvasMedia.length" class="mp-sec-head">
            <span>全局角色 / 场景 / 道具库</span>
            <small>{{ filtered.length }} 项</small>
          </div>

          <div v-if="viewMode === 'grid' && filteredGlobalCards.length" class="mp-grid">
            <article
              v-for="{ asset, variant } in filteredGlobalCards"
              :key="makeGlobalKey(asset.id, variant?.id ?? null)"
              class="mp-card"
              :class="{ checked: isPicked(asset.id, variant?.id ?? null) }"
              @click="togglePick(asset.id, variant?.id ?? null)"
            >
              <div class="mp-card-media">
                <img
                  v-if="thumbOf(variant ? (variant.primary_resource_id ?? asset.primary_resource_id) : asset.primary_resource_id)"
                  :src="thumbOf(variant ? (variant.primary_resource_id ?? asset.primary_resource_id) : asset.primary_resource_id)"
                  alt=""
                />
                <span v-else class="mp-card-fallback">{{ assetKindIcon(asset.kind) }}</span>
                <div class="mp-card-top">
                  <label class="mp-card-check" @click.stop>
                    <input
                      type="checkbox"
                      :checked="isPicked(asset.id, variant?.id ?? null)"
                      @change="togglePick(asset.id, variant?.id ?? null)"
                    />
                    <span v-if="pickOrder(asset.id, variant?.id ?? null)" class="mp-order">
                      #{{ pickOrder(asset.id, variant?.id ?? null) }}
                    </span>
                  </label>
                  <button type="button" class="mp-card-quick" @click.stop="directInsert(asset, variant)">直插</button>
                </div>
                <div class="mp-card-badges">
                  <span class="mp-tag" :class="{ var: Boolean(variant) }">
                    {{ variant ? '造型/状态' : `${assetKindLabel(asset.kind)} · 主设定` }}
                  </span>
                </div>
              </div>
              <div class="mp-card-meta">
                <b :title="variant ? `${asset.name} · ${variant.name}` : asset.name">
                  {{ variant ? `${asset.name} · ${variant.name}` : asset.name }}
                </b>
                <small>
                  {{
                    variant
                      ? ([asset.prompt_snippet, variant.prompt_snippet].filter(Boolean).join(', ') || variant.name)
                      : (asset.prompt_snippet || '暂无描述词')
                  }}
                </small>
              </div>
            </article>
          </div>

          <template v-else-if="viewMode === 'list'">
            <article v-for="asset in filtered" :key="asset.id" class="mp-group">
              <!-- 主形象 / 主设定行 -->
              <div class="mp-row" :class="{ checked: isPicked(asset.id, null) }" @click="togglePick(asset.id, null)">
                <input
                  type="checkbox"
                  :checked="isPicked(asset.id, null)"
                  @click.stop="togglePick(asset.id, null)"
                />
                <div class="mp-thumb">
                  <img v-if="thumbOf(asset.primary_resource_id)" :src="thumbOf(asset.primary_resource_id)" alt="" />
                  <span v-else>{{ assetKindIcon(asset.kind) }}</span>
                </div>
                <div class="mp-copy">
                  <div class="mp-title">
                    <b>{{ asset.name }}</b>
                    <span class="mp-tag">{{ assetKindLabel(asset.kind) }} · 主设定</span>
                    <span v-if="pickOrder(asset.id, null)" class="mp-order">#{{ pickOrder(asset.id, null) }}</span>
                    <span v-if="asset.variants?.length" class="mp-var-count">{{ asset.variants.length }} 个造型/状态</span>
                  </div>
                  <p>{{ asset.prompt_snippet || '暂无描述词（将插入名称）' }}</p>
                </div>
                <button type="button" class="mp-quick" @click.stop="directInsert(asset, null)">直插</button>
              </div>

              <!-- 多造型 / 多状态变体列表 -->
              <div v-if="asset.variants?.length" class="mp-variants">
                <div
                  v-for="v in asset.variants"
                  :key="v.id"
                  class="mp-row is-variant"
                  :class="{ checked: isPicked(asset.id, v.id) }"
                  @click="togglePick(asset.id, v.id)"
                >
                  <input
                    type="checkbox"
                    :checked="isPicked(asset.id, v.id)"
                    @click.stop="togglePick(asset.id, v.id)"
                  />
                  <div class="mp-thumb sm">
                    <img
                      v-if="thumbOf(v.primary_resource_id ?? asset.primary_resource_id)"
                      :src="thumbOf(v.primary_resource_id ?? asset.primary_resource_id)"
                      alt=""
                    />
                    <span v-else>{{ assetKindIcon(asset.kind) }}</span>
                  </div>
                  <div class="mp-copy">
                    <div class="mp-title">
                      <b>{{ asset.name }} · {{ v.name }}</b>
                      <span class="mp-tag var">造型/状态</span>
                      <span v-if="pickOrder(asset.id, v.id)" class="mp-order">#{{ pickOrder(asset.id, v.id) }}</span>
                    </div>
                    <p>{{ [asset.prompt_snippet, v.prompt_snippet].filter(Boolean).join(', ') || v.name }}</p>
                  </div>
                  <button type="button" class="mp-quick" @click.stop="directInsert(asset, v)">直插</button>
                </div>
              </div>
            </article>
          </template>
        </div>

        <footer class="mp-foot">
          <label class="mp-wire">
            <input type="checkbox" :checked="autoWire" @change="emit('update:autoWire', ($event.target as HTMLInputElement).checked)" />
            <span>带图自动连线</span>
          </label>
          <label class="mp-wire" title="按连线图序自动生成「图1是…，图2是…的场景图」格式提示词">
            <input type="checkbox" :checked="imageRefPrompt" @change="emit('update:imageRefPrompt', ($event.target as HTMLInputElement).checked)" />
            <span>图号引导词</span>
          </label>
          <div class="mp-spacer" />
          <button v-if="selectedOrder.length" type="button" class="mp-clear" @click="selectedOrder = []">清空</button>
          <button type="button" class="mp-confirm" :disabled="!selectedOrder.length" @click="confirmBatch">
            插入所选 ({{ selectedOrder.length }})
          </button>
        </footer>
      </section>
    </div>
  </Teleport>
</template>

<style scoped>
.mp-backdrop {
  position: fixed;
  inset: 0;
  z-index: 1250;
  display: grid;
  place-items: center;
  background: rgba(8, 12, 18, 0.65);
  backdrop-filter: blur(6px);
  padding: 12px;
}
.mp-panel {
  width: min(640px, 95vw);
  max-height: 84vh;
  display: grid;
  grid-template-rows: auto auto minmax(0, 1fr) auto;
  background: var(--ws-surface);
  border: 1px solid var(--ws-border-strong);
  border-radius: 14px;
  color: var(--ws-text);
  box-shadow: 0 22px 60px rgba(0, 0, 0, 0.52);
  overflow: hidden;
}
.mp-head {
  padding: 12px 15px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  border-bottom: 1px solid var(--ws-border);
}
.mp-head strong { display: block; font-size: 14px; }
.mp-head small { font-size: 11px; color: var(--ws-text-muted); }
.mp-close {
  width: 28px; height: 28px; border-radius: 7px; border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft); color: var(--ws-text); cursor: pointer;
}
.mp-toolbar {
  padding: 10px 14px;
  display: grid;
  gap: 8px;
  border-bottom: 1px solid var(--ws-border);
}
.mp-search-row {
  display: flex;
  align-items: center;
  gap: 8px;
}
.mp-search-row input {
  flex: 1 1 auto;
  min-width: 0;
  box-sizing: border-box;
  padding: 8px 10px;
  border-radius: 8px;
  border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft);
  color: var(--ws-text);
  font-size: 12px;
}
.mp-view-switch {
  display: inline-flex;
  flex-shrink: 0;
  border-radius: 8px;
  border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft);
  overflow: hidden;
}
.mp-view-switch button {
  padding: 7px 10px;
  border: 0;
  background: transparent;
  color: var(--ws-text-muted);
  font-size: 11px;
  white-space: nowrap;
  cursor: pointer;
}
.mp-view-switch button + button {
  border-left: 1px solid var(--ws-border);
}
.mp-view-switch button.on {
  color: var(--ws-text);
  background: color-mix(in srgb, var(--v2-primary, var(--ws-primary)) 22%, transparent);
  font-weight: 600;
}
.mp-kinds {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.mp-kinds button {
  flex: 1 1 auto;
  white-space: nowrap;
  padding: 5px 8px;
  border-radius: 7px;
  border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft);
  color: var(--ws-text-muted);
  font-size: 11px;
  cursor: pointer;
}
.mp-kinds button.on {
  color: var(--ws-text);
  border-color: var(--v2-primary, var(--ws-primary));
  background: color-mix(in srgb, var(--v2-primary, var(--ws-primary)) 18%, transparent);
  font-weight: 600;
}
.mp-body {
  overflow: auto;
  padding: 10px 14px;
  display: grid;
  gap: 10px;
  align-content: start;
}
.mp-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(128px, 1fr));
  gap: 9px;
}
.mp-card {
  display: grid;
  grid-template-rows: auto auto;
  border: 1px solid var(--ws-border);
  border-radius: 10px;
  background: var(--ws-surface-soft);
  overflow: hidden;
  cursor: pointer;
  transition: border-color 0.12s ease, background 0.12s ease;
}
.mp-card:hover {
  border-color: var(--ws-border-strong);
  background: color-mix(in srgb, var(--ws-selected) 55%, var(--ws-surface-soft));
}
.mp-card.checked {
  border-color: var(--v2-primary, var(--ws-primary));
  background: color-mix(in srgb, var(--v2-primary, var(--ws-primary)) 14%, var(--ws-surface-soft));
}
.mp-card-media {
  position: relative;
  aspect-ratio: 1 / 1;
  background: #0a0e16;
  display: grid;
  place-items: center;
  overflow: hidden;
}
.mp-card-media img {
  width: 100%;
  height: 100%;
  object-fit: contain;
  display: block;
}
.mp-card-fallback {
  font-size: 28px;
  opacity: 0.85;
}
.mp-card-top {
  position: absolute;
  top: 6px;
  left: 6px;
  right: 6px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 4px;
  pointer-events: none;
}
.mp-card-check,
.mp-card-quick {
  pointer-events: auto;
}
.mp-card-check {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 4px;
  border-radius: 6px;
  background: rgba(8, 12, 18, 0.72);
  backdrop-filter: blur(4px);
  cursor: pointer;
}
.mp-card-quick {
  padding: 2px 7px;
  border-radius: 6px;
  border: 1px solid rgba(255, 255, 255, 0.18);
  background: rgba(8, 12, 18, 0.76);
  color: #f8fafc;
  font-size: 10px;
  cursor: pointer;
}
.mp-card-quick:hover {
  border-color: var(--v2-primary, var(--ws-primary));
  color: var(--v2-primary, var(--ws-primary));
}
.mp-card-badges {
  position: absolute;
  left: 5px;
  right: 5px;
  bottom: 5px;
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  pointer-events: none;
}
.mp-card-badges .mp-tag {
  background: rgba(8, 12, 18, 0.78);
  backdrop-filter: blur(4px);
}
.mp-card-meta {
  padding: 7px 8px;
  display: grid;
  gap: 2px;
  min-width: 0;
}
.mp-card-meta b {
  font-size: 11px;
  line-height: 1.3;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.mp-card-meta small {
  font-size: 10px;
  color: var(--ws-text-muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.mp-empty {
  padding: 36px 10px;
  text-align: center;
  font-size: 12px;
  color: var(--ws-text-muted);
}
.mp-group {
  border: 1px solid var(--ws-border);
  border-radius: 10px;
  background: var(--ws-surface-soft);
  overflow: hidden;
}
.mp-row {
  display: grid;
  grid-template-columns: auto 44px minmax(0, 1fr) auto;
  gap: 9px;
  align-items: center;
  padding: 8px 10px;
  cursor: pointer;
}
.mp-row:hover {
  background: color-mix(in srgb, var(--ws-selected) 60%, transparent);
}
.mp-row.checked {
  background: color-mix(in srgb, var(--v2-primary, var(--ws-primary)) 14%, transparent);
}
.mp-variants {
  border-top: 1px dashed var(--ws-border);
  padding-left: 14px;
  background: rgba(0, 0, 0, 0.12);
}
.mp-row.is-variant {
  grid-template-columns: auto 36px minmax(0, 1fr) auto;
  padding: 7px 10px;
  border-top: 1px solid color-mix(in srgb, var(--ws-border) 50%, transparent);
}
.mp-row.is-variant:first-child {
  border-top: 0;
}
.mp-thumb {
  position: relative;
  width: 44px;
  height: 44px;
  border-radius: 7px;
  overflow: hidden;
  border: 1px solid var(--ws-border);
  background: rgba(0, 0, 0, 0.25);
  display: grid;
  place-items: center;
}
.mp-video-badge {
  position: absolute;
  right: 2px;
  bottom: 2px;
  padding: 0 4px;
  border-radius: 4px;
  background: rgba(15, 23, 42, 0.85);
  color: #f8fafc;
  font-size: 9px;
  line-height: 1.4;
}
.mp-section {
  display: grid;
  gap: 8px;
}
.mp-sec-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
  padding: 2px 2px 0;
  font-size: 11px;
  font-weight: 600;
  color: var(--ws-text);
}
.mp-sec-head small {
  font-weight: 400;
  font-size: 10px;
  color: var(--ws-text-muted);
}
.mp-tag.video {
  border-color: color-mix(in srgb, #38bdf8 45%, var(--ws-border));
  color: #7dd3fc;
}
.mp-tag.linked {
  border-color: color-mix(in srgb, #34d399 45%, var(--ws-border));
  color: #6ee7b7;
}
.mp-thumb.sm {
  width: 36px;
  height: 36px;
}
.mp-thumb img { width: 100%; height: 100%; object-fit: cover; display: block; }
.mp-copy { min-width: 0; display: grid; gap: 3px; }
.mp-title { display: flex; align-items: center; gap: 5px; flex-wrap: wrap; }
.mp-title b { font-size: 12px; }
.mp-tag {
  padding: 1px 6px;
  border-radius: 999px;
  border: 1px solid var(--ws-border);
  font-size: 10px;
  color: var(--ws-text-muted);
}
.mp-tag.var {
  border-color: color-mix(in srgb, #a78bfa 45%, var(--ws-border));
  color: #dcd0ff;
}
.mp-var-count {
  font-size: 10px;
  color: var(--ws-primary);
}
.mp-order {
  padding: 1px 6px;
  border-radius: 999px;
  background: var(--v2-primary, var(--ws-primary));
  color: #fff;
  font-size: 10px;
  font-weight: 700;
}
.mp-copy p {
  margin: 0;
  font-size: 11px;
  color: var(--ws-text-muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.mp-quick {
  padding: 4px 9px;
  border-radius: 7px;
  border: 1px solid var(--ws-border-strong);
  background: var(--ws-surface);
  color: var(--ws-text);
  font-size: 11px;
  cursor: pointer;
}
.mp-quick:hover {
  border-color: var(--v2-primary, var(--ws-primary));
  color: var(--ws-primary);
}
.mp-foot {
  padding: 10px 14px;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  border-top: 1px solid var(--ws-border);
}
.mp-wire { display: inline-flex; align-items: center; gap: 5px; font-size: 12px; cursor: pointer; }
.mp-spacer { flex: 1; }
.mp-clear {
  padding: 6px 10px; border-radius: 8px; border: 1px solid var(--ws-border);
  background: transparent; color: var(--ws-text-muted); font-size: 12px; cursor: pointer;
}
.mp-confirm {
  padding: 7px 14px; border-radius: 8px; border: 0;
  background: var(--v2-primary, var(--ws-primary)); color: #fff; font-size: 12px; font-weight: 600; cursor: pointer;
}
.mp-confirm:disabled { opacity: 0.45; cursor: not-allowed; }
</style>
