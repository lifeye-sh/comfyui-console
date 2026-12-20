<script setup lang="ts">
import { ref } from 'vue'
import { getAccessToken } from '@/api/client'
import { resourceApi } from '@/api/modules'
import CopyButton from '@/v2/components/CopyButton.vue'
import StatusBadge from '@/v2/components/StatusBadge.vue'
import { formatDuration, formatSize, mediaLabel, type ResourceItem } from './model'

const props = withDefaults(
  defineProps<{
    item: ResourceItem
    thumb?: string
    selected?: boolean
    selectOnPreview?: boolean
    layout?: 'grid' | 'compact' | 'list'
  }>(),
  { layout: 'grid' },
)
const emit = defineEmits<{ open: []; select: []; preview: []; contextmenu: [event: MouseEvent] }>()
const promptOpen = ref(false)
const promptLoading = ref(false)
const promptText = ref('')
const promptKeys = ref<string[]>([])

async function showPrompt() {
  promptOpen.value = true
  promptLoading.value = true
  promptText.value = ''
  promptKeys.value = []
  try {
    const info = await resourceApi.generationInfo(props.item.id)
    const params = info?.params || {}
    const orig = typeof params.__original_prompt === 'string' ? params.__original_prompt : ''
    const paMeta = params.__prompt_assist_meta as Record<string, any> | undefined
    const entries = Object.entries(params).filter(
      ([k, v]) => !k.startsWith('__') && String(k).toLowerCase().includes('prompt') && typeof v === 'string' && v.trim(),
    )
    promptKeys.value = entries.map(([k]) => k)
    const lines: string[] = []
    if (paMeta?.model) {
      const styleTag = paMeta.video_style ? ` · ${String(paMeta.video_style).toUpperCase()}` : ''
      lines.push(`[AI 写词 · ${paMeta.model}${styleTag} · ${paMeta.language || '中文'}]`)
    }
    for (const [k, v] of entries) {
      lines.push(`${k}${paMeta ? '（AI 最终词）' : ''}：\n${String(v)}`)
    }
    if (orig.trim()) {
      lines.push(`原始草稿：\n${orig}`)
    }
    promptText.value = lines.join('\n\n')
  } catch {
    promptText.value = '获取提示词失败'
  } finally {
    promptLoading.value = false
  }
}

async function download() {
  try {
    const r = await fetch(resourceApi.fileUrl(props.item.id), {
      headers: { Authorization: `Bearer ${getAccessToken() || ''}` },
    })
    if (!r.ok) return
    const blob = await r.blob()
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = props.item.filename || `resource-${props.item.id}`
    document.body.appendChild(link)
    link.click()
    link.remove()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
  } catch { /* ignore */ }
}

function metaSpec(): string {
  if (props.item.width && props.item.height) return `${props.item.width}×${props.item.height}`
  if (props.item.media_type === 'text') return formatSize(props.item.size)
  if (props.item.media_type !== 'image' && props.item.duration) return formatDuration(props.item.duration)
  return formatSize(props.item.size)
}
</script>

<template>
  <article
    class="resource-card"
    :class="[`layout-${layout}`, { selected }]"
    @dblclick="emit('open')"
    @contextmenu.prevent="emit('contextmenu', $event)"
  >
    <button
      type="button"
      class="check"
      :class="{ on: selected }"
      :aria-label="selected ? '取消选择' : '选择素材'"
      @click.stop="emit('select')"
    >
      <StudioIcon :name="selected ? 'check' : 'circle'" :size="15" />
    </button>

    <button
      type="button"
      class="media"
      @click="selectOnPreview ? emit('select') : emit('open')"
    >
      <img v-if="thumb" :src="thumb" :alt="item.filename" loading="lazy" />
      <img
        v-else
        :src="'/editorial/' + (item.media_type === 'audio' ? 'sound' : item.media_type === 'video' ? 'cinema' : 'camera') + '.jpg'"
        :alt="mediaLabel(item.media_type) + '分类封面'"
        loading="lazy"
      />
      <i v-if="item.media_type === 'video'" class="play"><StudioIcon name="play" :size="layout === 'list' ? 14 : 18" /></i>
      <span v-if="(item.media_type === 'video' || item.media_type === 'audio') && item.duration" class="dur-pill">
        {{ formatDuration(item.duration) }}
      </span>
    </button>

    <div class="card-actions" @click.stop>
      <button
        v-if="item.direction === 'output'"
        type="button"
        class="act-btn prompt-btn"
        aria-label="查看提示词"
        title="查看提示词"
        @click.stop="showPrompt"
      >
        提
      </button>
      <button
        type="button"
        class="act-btn"
        aria-label="下载"
        title="下载"
        @click.stop="download"
      >
        <StudioIcon name="download" :size="14" />
      </button>
      <button
        v-if="selectOnPreview && item.media_type !== 'audio'"
        type="button"
        class="act-btn"
        aria-label="放大预览"
        title="放大预览"
        @click.stop="emit('preview')"
      >
        <StudioIcon name="search" :size="14" />
      </button>
    </div>

    <div class="meta" @click="layout === 'list' && (selectOnPreview ? emit('select') : emit('open'))">
      <b :title="item.filename">{{ item.filename }}</b>
      <div class="meta-row">
        <StatusBadge :tone="item.direction === 'output' ? 'success' : 'neutral'">{{ mediaLabel(item.media_type) }}</StatusBadge>
        <small>{{ metaSpec() }}</small>
        <small v-if="layout === 'list'" class="list-size">{{ formatSize(item.size) }}</small>
      </div>
    </div>

    <!-- 提示词弹窗（Teleport 到 body，避免被卡片 overflow/transform 裁剪） -->
    <Teleport to="body">
      <div v-if="promptOpen" class="prompt-popup v2-theme" @click.self="promptOpen = false">
        <div class="prompt-popup-body">
          <header>
            <b>生成提示词</b>
            <div class="prompt-header-actions">
              <CopyButton v-if="promptText && !promptLoading" :text="promptText" />
              <button type="button" aria-label="关闭" @click="promptOpen = false"><StudioIcon name="close" /></button>
            </div>
          </header>
          <div v-if="promptLoading" class="prompt-content">加载中…</div>
          <pre v-else>{{ promptText || '未找到提示词参数' }}</pre>
        </div>
      </div>
    </Teleport>
  </article>
</template>

<style scoped>
.resource-card {
  position: relative;
  overflow: hidden;
  background: var(--v2-surface);
  border: 1px solid var(--v2-border);
  border-radius: 13px;
  box-shadow: var(--v2-shadow-soft);
  transition: transform .16s ease, border-color .16s ease, box-shadow .16s ease;
}
.resource-card:hover { border-color: color-mix(in srgb, var(--v2-primary) 65%, var(--v2-border)); transform: translateY(-2px); }
.resource-card.selected {
  border-color: var(--v2-primary);
  box-shadow: 0 0 0 1px var(--v2-primary), var(--v2-shadow-soft);
}
.check {
  position: absolute;
  z-index: 4;
  top: 7px;
  left: 7px;
  width: 28px;
  height: 28px;
  display: grid;
  place-items: center;
  color: var(--v2-text);
  background: rgba(8, 12, 20, .72);
  border: 1px solid rgba(255, 255, 255, .18);
  border-radius: 8px;
  cursor: pointer;
  backdrop-filter: blur(8px);
  transition: background .14s ease, border-color .14s ease, opacity .14s ease;
}
.check.on {
  color: var(--ws-on-primary);
  background: var(--ws-primary);
  border-color: transparent;
}
.card-actions {
  position: absolute;
  z-index: 4;
  top: 7px;
  right: 7px;
  display: flex;
  align-items: center;
  gap: 5px;
  opacity: .88;
  transition: opacity .15s ease;
}
.resource-card:hover .card-actions,
.resource-card:focus-within .card-actions { opacity: 1; }
.act-btn {
  width: 28px;
  height: 28px;
  display: grid;
  place-items: center;
  color: var(--v2-text);
  background: rgba(8, 12, 20, .74);
  border: 1px solid rgba(255, 255, 255, .16);
  border-radius: 8px;
  cursor: pointer;
  backdrop-filter: blur(8px);
}
.act-btn:hover { background: var(--ws-primary); color: var(--ws-on-primary); border-color: transparent; }
.prompt-btn { font-size: 11px; font-weight: 700; }

.media {
  width: 100%;
  aspect-ratio: 1 / 1;
  position: relative;
  display: block;
  padding: 0;
  color: var(--v2-text-muted);
  background: radial-gradient(circle at 50% 40%, rgba(255, 255, 255, .04), rgba(0, 0, 0, .38));
  border: 0;
  cursor: pointer;
  overflow: hidden;
}
.layout-compact .media { aspect-ratio: 1 / 1; }
.media img {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  object-fit: contain;
  object-position: center;
  display: block;
}
.media .play {
  position: absolute;
  left: 50%;
  top: 50%;
  transform: translate(-50%, -50%);
  width: 36px;
  height: 36px;
  display: grid;
  place-items: center;
  color: #fff;
  background: rgba(0, 0, 0, .54);
  border: 1px solid rgba(255, 255, 255, .24);
  border-radius: 50%;
  font-style: normal;
  backdrop-filter: blur(4px);
}
.dur-pill {
  position: absolute;
  right: 7px;
  bottom: 7px;
  padding: 2px 6px;
  border-radius: 6px;
  font-size: 10px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  color: #fff;
  background: rgba(0, 0, 0, .72);
}

.meta { padding: 9px 10px 10px; display: grid; gap: 6px; min-width: 0; }
.layout-compact .meta { padding: 7px 8px 8px; gap: 4px; }
.meta > b { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 12px; font-weight: 600; }
.meta-row { display: flex; justify-content: space-between; align-items: center; gap: 6px; min-width: 0; }
.meta small { color: var(--v2-text-subtle); font-size: 11px; white-space: nowrap; font-variant-numeric: tabular-nums; }

/* List layout */
.resource-card.layout-list {
  display: grid;
  grid-template-columns: 32px 64px minmax(0, 1fr) auto;
  align-items: center;
  gap: 10px;
  padding: 7px 10px;
  border-radius: 11px;
}
.resource-card.layout-list:hover { transform: none; }
.resource-card.layout-list .check { position: static; width: 28px; height: 28px; }
.resource-card.layout-list .media { width: 64px; height: 48px; aspect-ratio: auto; border-radius: 8px; flex-shrink: 0; }
.resource-card.layout-list .media .play { width: 24px; height: 24px; }
.resource-card.layout-list .dur-pill { right: 3px; bottom: 3px; padding: 1px 4px; font-size: 9px; }
.resource-card.layout-list .meta { padding: 0; gap: 4px; cursor: pointer; }
.resource-card.layout-list .meta-row { justify-content: flex-start; gap: 10px; }
.resource-card.layout-list .card-actions { position: static; opacity: 1; }

@media (hover: hover) and (pointer: fine) {
  .resource-card:not(.layout-list) .card-actions { opacity: 0; }
  .resource-card:not(.layout-list):hover .card-actions,
  .resource-card:not(.layout-list):focus-within .card-actions { opacity: 1; }
}

@media (max-width: 700px) {
  .media { aspect-ratio: 1 / 1; }
  .check, .act-btn { width: 26px; height: 26px; border-radius: 7px; }
  .card-actions { gap: 4px; top: 6px; right: 6px; }
  .check { top: 6px; left: 6px; }
  .meta { padding: 7px 8px 8px; gap: 5px; }
  .meta > b { font-size: 11.5px; }
  .meta small { font-size: 10.5px; }
  .resource-card.layout-list { grid-template-columns: 28px 54px minmax(0, 1fr) auto; gap: 8px; padding: 6px 8px; }
  .resource-card.layout-list .media { width: 54px; height: 44px; }
  .list-size { display: none; }
}

.prompt-popup {
  position: fixed;
  inset: 0;
  z-index: 9999;
  background: rgba(0, 0, 0, .62);
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 16px;
}
.prompt-popup-body {
  width: min(560px, 94vw);
  max-height: 75vh;
  background: var(--ws-surface-strong);
  border: 1px solid var(--ws-border-strong);
  border-radius: 14px;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}
.prompt-popup-body header {
  padding: 12px 16px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  border-bottom: 1px solid var(--ws-border);
}
.prompt-popup-body header b { color: var(--ws-text); font-size: 14px; }
.prompt-header-actions { display: flex; align-items: center; gap: 8px; }
.prompt-popup-body header button { color: var(--ws-text-muted); background: none; border: 0; font-size: 16px; cursor: pointer; }
.prompt-content { padding: 30px; text-align: center; color: var(--ws-text-muted); }
.prompt-popup-body pre {
  margin: 0;
  padding: 16px;
  white-space: pre-wrap;
  word-break: break-word;
  color: var(--ws-text);
  font-family: inherit;
  font-size: 13px;
  line-height: 1.7;
  overflow-y: auto;
}
</style>
