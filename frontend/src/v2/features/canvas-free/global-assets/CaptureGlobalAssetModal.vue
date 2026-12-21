<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { globalAssetApi, type GlobalAssetKind } from '@/api/modules'
import { toast } from '@/v2/composables/useFeedback'
import { assetKindLabel, type GlobalAssetStore } from './useGlobalAssetStore'

const props = defineProps<{
  open: boolean
  store: GlobalAssetStore
  resourceId: number | null
  initialPrompt?: string
}>()

const emit = defineEmits<{
  close: []
  captured: [assetId: number]
}>()

const mode = ref<'new_asset' | 'replace_primary' | 'add_variant' | 'append_reference'>('new_asset')
const kind = ref<GlobalAssetKind>('character')
const name = ref('')
const tagsText = ref('')
const promptSnippet = ref('')
const targetAssetId = ref<number | null>(null)
const variantName = ref('')
const saving = ref(false)
const error = ref('')

const thumb = computed(() => (props.resourceId ? props.store.thumbs.value[props.resourceId] || '' : ''))
const existingAssets = computed(() => props.store.items.value)

watch(() => props.open, (isOpen) => {
  if (!isOpen) return
  error.value = ''
  mode.value = 'new_asset'
  kind.value = props.store.activeTab.value === 'character' ? 'character' : 'scene'
  name.value = ''
  tagsText.value = ''
  promptSnippet.value = props.initialPrompt || ''
  targetAssetId.value = props.store.items.value[0]?.id ?? null
  variantName.value = ''
  if (props.resourceId) void props.store.ensureThumbs([props.resourceId])
}, { immediate: true })

async function submit() {
  if (!props.resourceId || saving.value) return
  saving.value = true
  error.value = ''
  try {
    const tags = tagsText.value
      .split(/[,，、]/)
      .map((s) => s.trim())
      .filter(Boolean)
    const saved = await globalAssetApi.captureFromResource({
      resource_id: props.resourceId,
      mode: mode.value,
      kind: kind.value,
      name: name.value.trim(),
      prompt_snippet: promptSnippet.value.trim(),
      tags,
      target_asset_id: targetAssetId.value,
      variant_name: variantName.value.trim(),
    })
    props.store.mergeUpdatedAsset(saved)
    toast.success(`已存入全站${assetKindLabel(saved.kind)}库「${saved.name}」`)
    emit('captured', saved.id)
    emit('close')
  } catch (e: any) {
    error.value = e?.response?.data?.detail || e?.message || '入库失败'
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <Teleport to="body">
    <div v-if="open" class="cap-backdrop v2-theme" @click.self="emit('close')">
      <section class="cap-modal" role="dialog" aria-modal="true">
        <header>
          <div>
            <h3>将画布图片存入全站资产库</h3>
            <small>素材 #{{ resourceId ?? '—' }} · 所有画布共享复用</small>
          </div>
          <button type="button" class="close-btn" @click="emit('close')">✕</button>
        </header>

        <p v-if="error" class="err-strip">{{ error }}</p>

        <div class="cap-body">
          <div class="preview-strip">
            <img v-if="thumb" :src="thumb" alt="" />
            <div v-else class="no-img">素材 #{{ resourceId }}</div>
            <div class="mode-pills">
              <button type="button" :class="{ on: mode === 'new_asset' }" @click="mode = 'new_asset'">＋ 新建资产</button>
              <button type="button" :disabled="!existingAssets.length" :class="{ on: mode === 'replace_primary' }" @click="mode = 'replace_primary'">替换主图</button>
              <button type="button" :disabled="!existingAssets.length" :class="{ on: mode === 'add_variant' }" @click="mode = 'add_variant'">追加造型变体</button>
              <button type="button" :disabled="!existingAssets.length" :class="{ on: mode === 'append_reference' }" @click="mode = 'append_reference'">加为参考图</button>
            </div>
          </div>

          <template v-if="mode === 'new_asset'">
            <div class="row-2">
              <label class="field">
                <span>归属库分类</span>
                <select v-model="kind">
                  <option value="character">角色库</option>
                  <option value="scene">场景道具库 · 场景</option>
                  <option value="prop">场景道具库 · 道具</option>
                </select>
              </label>
              <label class="field">
                <span>资产名称 *</span>
                <input v-model="name" placeholder="如：林疏 / 雨夜街巷" />
              </label>
            </div>
            <label class="field">
              <span>标签（逗号分隔）</span>
              <input v-model="tagsText" placeholder="如：主角, 现代" />
            </label>
          </template>

          <template v-else>
            <label class="field">
              <span>选择已有全局资产 *</span>
              <select v-model="targetAssetId">
                <option v-for="a in existingAssets" :key="a.id" :value="a.id">
                  [{{ assetKindLabel(a.kind) }}] {{ a.name }}
                </option>
              </select>
            </label>
            <label v-if="mode === 'add_variant'" class="field">
              <span>变体名称 *</span>
              <input v-model="variantName" placeholder="如：晚礼服 / 战损状态 / 夜景版" />
            </label>
          </template>

          <label class="field">
            <span>外貌 / 氛围提示词片段（可选）</span>
            <textarea v-model="promptSnippet" rows="3" placeholder="可用于后续 @引用 一键注入生成节点……" />
          </label>
        </div>

        <footer>
          <button type="button" class="btn-ghost" @click="emit('close')">取消</button>
          <button
            type="button"
            class="btn-primary"
            :disabled="saving || (mode === 'new_asset' ? !name.trim() : (!targetAssetId || (mode === 'add_variant' && !variantName.trim())))"
            @click="submit"
          >
            {{ saving ? '保存中…' : '确认存入' }}
          </button>
        </footer>
      </section>
    </div>
  </Teleport>
</template>

<style scoped>
.cap-backdrop {
  position: fixed; inset: 0; z-index: 1060; display: grid; place-items: center;
  background: rgba(8, 12, 18, 0.72); backdrop-filter: blur(8px); padding: 14px;
}
.cap-modal {
  width: min(520px, 95vw); max-height: 90vh; display: grid; grid-template-rows: auto auto minmax(0, 1fr) auto;
  background: var(--ws-surface); border: 1px solid var(--ws-border-strong); border-radius: 14px;
  color: var(--ws-text); overflow: hidden; box-shadow: 0 22px 60px rgba(0,0,0,0.45);
}
header {
  padding: 13px 16px; display: flex; align-items: center; justify-content: space-between;
  border-bottom: 1px solid var(--ws-border);
}
header h3 { margin: 0; font-size: 15px; }
header small { color: var(--ws-text-muted); font-size: 11px; }
.close-btn {
  width: 28px; height: 28px; border-radius: 7px; border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft); color: var(--ws-text); cursor: pointer;
}
.err-strip {
  margin: 0; padding: 7px 16px; font-size: 12px; color: var(--ws-danger);
  background: color-mix(in srgb, var(--ws-danger) 12%, transparent);
}
.cap-body { padding: 14px 16px; overflow: auto; display: grid; gap: 12px; }
.preview-strip { display: grid; grid-template-columns: 84px minmax(0, 1fr); gap: 12px; align-items: center; }
.preview-strip img, .no-img {
  width: 84px; height: 84px; border-radius: 10px; object-fit: cover;
  border: 1px solid var(--ws-border); background: rgba(0,0,0,0.2);
}
.no-img { display: grid; place-items: center; font-size: 12px; color: var(--ws-text-muted); }
.mode-pills { display: grid; grid-template-columns: 1fr 1fr; gap: 6px; }
.mode-pills button {
  padding: 7px 8px; border-radius: 8px; border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft); color: var(--ws-text); font-size: 12px; cursor: pointer;
}
.mode-pills button.on {
  border-color: var(--v2-primary, var(--ws-primary));
  background: color-mix(in srgb, var(--v2-primary, var(--ws-primary)) 18%, transparent);
}
.mode-pills button:disabled { opacity: 0.45; cursor: not-allowed; }
.row-2 { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
.field { display: grid; gap: 5px; font-size: 12px; }
.field span { color: var(--ws-text-muted); }
.field input, .field select, .field textarea {
  width: 100%; box-sizing: border-box; padding: 8px 10px; border-radius: 8px;
  border: 1px solid var(--ws-border); background: var(--ws-surface-soft);
  color: var(--ws-text); font-size: 13px; font-family: inherit;
}
footer {
  padding: 11px 16px; display: flex; justify-content: flex-end; gap: 8px;
  border-top: 1px solid var(--ws-border);
}
.btn-ghost {
  padding: 7px 14px; border-radius: 8px; border: 1px solid var(--ws-border);
  background: transparent; color: var(--ws-text); font-size: 12px; cursor: pointer;
}
.btn-primary {
  padding: 7px 16px; border-radius: 8px; border: 0;
  background: var(--v2-primary, var(--ws-primary)); color: #fff; font-size: 12px; font-weight: 600; cursor: pointer;
}
.btn-primary:disabled { opacity: 0.5; cursor: not-allowed; }
</style>
