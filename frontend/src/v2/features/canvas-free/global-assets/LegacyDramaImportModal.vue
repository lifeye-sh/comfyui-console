<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { globalAssetApi } from '@/api/modules'
import { toast } from '@/v2/composables/useFeedback'
import type { GlobalAssetStore } from './useGlobalAssetStore'

const props = defineProps<{
  open: boolean
  store: GlobalAssetStore
}>()

const emit = defineEmits<{
  close: []
}>()

type PreviewProject = Awaited<ReturnType<typeof globalAssetApi.legacyDramaPreview>>['projects'][number]

const loading = ref(false)
const importing = ref(false)
const error = ref('')
const projects = ref<PreviewProject[]>([])

const selectedChars = ref<Set<number>>(new Set())
const selectedLocs = ref<Set<number>>(new Set())
const selectedProps = ref<Set<number>>(new Set())

async function loadPreview() {
  loading.value = true
  error.value = ''
  try {
    const res = await globalAssetApi.legacyDramaPreview()
    projects.value = res.projects || []
    selectedChars.value = new Set()
    selectedLocs.value = new Set()
    selectedProps.value = new Set()
    const rids: Array<number | null> = []
    for (const p of projects.value) {
      for (const c of p.characters) rids.push(c.primary_resource_id)
      for (const l of p.locations) rids.push(l.primary_resource_id)
      for (const pr of p.props) rids.push(pr.primary_resource_id)
    }
    void props.store.ensureThumbs(rids)
  } catch (e: any) {
    error.value = e?.response?.data?.detail || e?.message || '扫描历史短剧资产失败'
  } finally {
    loading.value = false
  }
}

watch(() => props.open, (isOpen) => {
  if (isOpen) void loadPreview()
}, { immediate: true })

const totalSelected = computed(() => selectedChars.value.size + selectedLocs.value.size + selectedProps.value.size)

function toggleItem(target: 'char' | 'loc' | 'prop', id: number, blocked: boolean) {
  if (blocked) return
  const setRef = target === 'char' ? selectedChars : target === 'loc' ? selectedLocs : selectedProps
  const next = new Set(setRef.value)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  setRef.value = next
}

function selectAllPending() {
  const c = new Set<number>()
  const l = new Set<number>()
  const p = new Set<number>()
  for (const proj of projects.value) {
    for (const item of proj.characters) if (!item.already_imported) c.add(item.id)
    for (const item of proj.locations) if (!item.already_imported) l.add(item.id)
    for (const item of proj.props) if (!item.already_imported) p.add(item.id)
  }
  selectedChars.value = c
  selectedLocs.value = l
  selectedProps.value = p
}

async function doImport() {
  if (!totalSelected.value || importing.value) return
  importing.value = true
  error.value = ''
  try {
    const res = await globalAssetApi.importLegacyDrama({
      character_ids: [...selectedChars.value],
      location_ids: [...selectedLocs.value],
      prop_ids: [...selectedProps.value],
    })
    for (const item of res.items || []) props.store.mergeUpdatedAsset(item)
    toast.success(`已迁入 ${res.imported_count} 项资产${res.skipped_count ? `（跳过已迁入 ${res.skipped_count} 项）` : ''}`)
    await loadPreview()
  } catch (e: any) {
    error.value = e?.response?.data?.detail || e?.message || '迁移导入失败'
  } finally {
    importing.value = false
  }
}
</script>

<template>
  <Teleport to="body">
    <div v-if="open" class="ldi-backdrop v2-theme" @click.self="emit('close')">
      <section class="ldi-modal" role="dialog" aria-modal="true">
        <header>
          <div>
            <h3>从历史短剧项目迁入全局资产库</h3>
            <small>自动复制角色（含服装变体）、场景与道具到全站共享库，已迁入条目自动去重保护</small>
          </div>
          <button type="button" class="close-btn" @click="emit('close')">✕</button>
        </header>

        <p v-if="error" class="err-strip">{{ error }}</p>

        <div class="ldi-body">
          <div v-if="loading" class="empty">正在扫描历史短剧项目…</div>
          <div v-else-if="!projects.length" class="empty">当前没有可迁移的历史短剧角色/场景/道具数据。</div>
          <div v-else class="proj-list">
            <section v-for="proj in projects" :key="proj.project_id" class="proj-card">
              <div class="proj-title">
                <strong>📁 {{ proj.project_name }}</strong>
                <small>角色 {{ proj.characters.length }} · 场景 {{ proj.locations.length }} · 道具 {{ proj.props.length }}</small>
              </div>

              <div v-if="proj.characters.length" class="group">
                <h4>🎭 角色</h4>
                <div class="item-grid">
                  <button
                    v-for="c in proj.characters"
                    :key="c.id"
                    type="button"
                    class="item-btn"
                    :class="{ picked: selectedChars.has(c.id), done: c.already_imported }"
                    @click="toggleItem('char', c.id, c.already_imported)"
                  >
                    <img v-if="c.primary_resource_id && store.thumbs.value[c.primary_resource_id]" :src="store.thumbs.value[c.primary_resource_id]" alt="" />
                    <span v-else class="no-img">🎭</span>
                    <span class="meta">
                      <b>{{ c.name }} <small v-if="c.variant_count">({{ c.variant_count }}变体)</small></b>
                      <small v-if="c.already_imported" class="done-tag">已迁入</small>
                      <small v-else>{{ c.summary || '角色' }}</small>
                    </span>
                  </button>
                </div>
              </div>

              <div v-if="proj.locations.length" class="group">
                <h4>🏞️ 场景</h4>
                <div class="item-grid">
                  <button
                    v-for="l in proj.locations"
                    :key="l.id"
                    type="button"
                    class="item-btn"
                    :class="{ picked: selectedLocs.has(l.id), done: l.already_imported }"
                    @click="toggleItem('loc', l.id, l.already_imported)"
                  >
                    <img v-if="l.primary_resource_id && store.thumbs.value[l.primary_resource_id]" :src="store.thumbs.value[l.primary_resource_id]" alt="" />
                    <span v-else class="no-img">🏞️</span>
                    <span class="meta">
                      <b>{{ l.name }}</b>
                      <small v-if="l.already_imported" class="done-tag">已迁入</small>
                      <small v-else>{{ l.summary || '场景' }}</small>
                    </span>
                  </button>
                </div>
              </div>

              <div v-if="proj.props.length" class="group">
                <h4>🧰 道具</h4>
                <div class="item-grid">
                  <button
                    v-for="pr in proj.props"
                    :key="pr.id"
                    type="button"
                    class="item-btn"
                    :class="{ picked: selectedProps.has(pr.id), done: pr.already_imported }"
                    @click="toggleItem('prop', pr.id, pr.already_imported)"
                  >
                    <img v-if="pr.primary_resource_id && store.thumbs.value[pr.primary_resource_id]" :src="store.thumbs.value[pr.primary_resource_id]" alt="" />
                    <span v-else class="no-img">🧰</span>
                    <span class="meta">
                      <b>{{ pr.name }}</b>
                      <small v-if="pr.already_imported" class="done-tag">已迁入</small>
                      <small v-else>{{ pr.summary || '道具' }}</small>
                    </span>
                  </button>
                </div>
              </div>
            </section>
          </div>
        </div>

        <footer>
          <button type="button" class="btn-ghost" :disabled="loading || !projects.length" @click="selectAllPending">全选未迁入条目</button>
          <div class="spacer" />
          <button type="button" class="btn-ghost" @click="emit('close')">关闭</button>
          <button type="button" class="btn-primary" :disabled="importing || !totalSelected" @click="doImport">
            {{ importing ? '迁移中…' : `一键迁入所选 (${totalSelected})` }}
          </button>
        </footer>
      </section>
    </div>
  </Teleport>
</template>

<style scoped>
.ldi-backdrop {
  position: fixed; inset: 0; z-index: 1065; display: grid; place-items: center;
  background: rgba(8, 12, 18, 0.72); backdrop-filter: blur(8px); padding: 14px;
}
.ldi-modal {
  width: min(760px, 95vw); max-height: 88vh; display: grid; grid-template-rows: auto auto minmax(0, 1fr) auto;
  background: var(--ws-surface); border: 1px solid var(--ws-border-strong); border-radius: 16px;
  color: var(--ws-text); overflow: hidden; box-shadow: 0 24px 70px rgba(0,0,0,0.5);
}
header {
  padding: 14px 18px; display: flex; align-items: center; justify-content: space-between;
  border-bottom: 1px solid var(--ws-border);
}
header h3 { margin: 0; font-size: 16px; }
header small { font-size: 11px; color: var(--ws-text-muted); }
.close-btn {
  width: 30px; height: 30px; border-radius: 8px; border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft); color: var(--ws-text); cursor: pointer;
}
.err-strip {
  margin: 0; padding: 8px 18px; font-size: 12px; color: var(--ws-danger);
  background: color-mix(in srgb, var(--ws-danger) 12%, transparent);
}
.ldi-body { overflow: auto; padding: 14px 18px; }
.empty { padding: 48px 10px; text-align: center; color: var(--ws-text-muted); font-size: 13px; }
.proj-list { display: grid; gap: 14px; }
.proj-card {
  padding: 12px; border-radius: 12px; border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft); display: grid; gap: 10px;
}
.proj-title { display: flex; justify-content: space-between; align-items: center; font-size: 13px; }
.proj-title small { color: var(--ws-text-muted); font-size: 11px; }
.group h4 { margin: 0 0 6px; font-size: 12px; color: var(--ws-text-muted); }
.item-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(210px, 1fr)); gap: 8px; }
.item-btn {
  display: grid; grid-template-columns: 44px minmax(0, 1fr); gap: 8px; align-items: center;
  padding: 6px; border-radius: 9px; border: 1px solid var(--ws-border);
  background: var(--ws-surface); color: var(--ws-text); text-align: left; cursor: pointer;
}
.item-btn.picked {
  border-color: var(--v2-primary, var(--ws-primary));
  background: color-mix(in srgb, var(--v2-primary, var(--ws-primary)) 16%, transparent);
}
.item-btn.done { opacity: 0.6; cursor: default; }
.item-btn img, .no-img {
  width: 44px; height: 44px; border-radius: 7px; object-fit: cover;
  display: grid; place-items: center; background: rgba(0,0,0,0.22);
}
.meta { min-width: 0; display: grid; gap: 2px; }
.meta b { font-size: 12px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.meta small { font-size: 10px; color: var(--ws-text-muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.done-tag { color: var(--ws-success) !important; font-weight: 600; }
footer {
  padding: 12px 18px; display: flex; align-items: center; gap: 8px;
  border-top: 1px solid var(--ws-border);
}
.spacer { flex: 1; }
.btn-ghost {
  padding: 7px 13px; border-radius: 8px; border: 1px solid var(--ws-border);
  background: transparent; color: var(--ws-text); font-size: 12px; cursor: pointer;
}
.btn-primary {
  padding: 7px 16px; border-radius: 8px; border: 0;
  background: var(--v2-primary, var(--ws-primary)); color: #fff; font-size: 12px; font-weight: 600; cursor: pointer;
}
.btn-primary:disabled { opacity: 0.5; cursor: not-allowed; }
</style>
