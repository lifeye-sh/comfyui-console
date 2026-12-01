<script setup lang="ts">
import { ref, watch } from 'vue'
import { toast } from '@/v2/composables/useFeedback'
import type { TimelineStore } from './useTimelineStore'
import { formatTimecode } from './types'

const props = defineProps<{
  open: boolean
  store: TimelineStore
  hasEpisode?: boolean
  currentTimeMs: number
}>()

const emit = defineEmits<{ close: [] }>()

const mode = ref<'text' | 'episode'>('text')
const rawText = ref('')
const replaceExisting = ref(false)
const rangeMode = ref<'full' | 'from_playhead'>('full')
const busy = ref(false)

watch(
  () => props.open,
  (val) => {
    if (val) {
      mode.value = 'text'
    }
  },
)

async function onSubmit() {
  if (busy.value) return
  if (mode.value === 'text' && !rawText.value.trim()) {
    toast.warn('请先输入或粘贴台词文案')
    return
  }
  busy.value = true
  try {
    const startMs = rangeMode.value === 'from_playhead' ? Math.round(props.currentTimeMs) : 0
    const total = props.store.durationMs.value
    await props.store.importSubtitles({
      source: mode.value,
      text: mode.value === 'text' ? rawText.value : undefined,
      start_ms: startMs,
      end_ms: total > startMs ? total : null,
      replace_existing: replaceExisting.value,
    })
    rawText.value = ''
    emit('close')
  } catch (e: any) {
    toast.error(e?.response?.data?.message || e?.message || '台词切分导入失败')
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <Teleport to="body">
    <div v-if="open" class="sub-backdrop v2-theme" role="dialog" aria-modal="true" @click.self="emit('close')">
      <div class="sub-modal" @keydown.esc.stop="emit('close')">
        <header class="modal-head">
          <div>
            <h2>导入台词并自动切分字幕</h2>
            <p>按换行与句末标点拆分为字幕条，按字数比例自动铺满目标时间区间。</p>
          </div>
          <button type="button" class="close-btn" @click="emit('close')">✕</button>
        </header>

        <div class="mode-tabs">
          <button type="button" :class="{ on: mode === 'text' }" @click="mode = 'text'">粘贴台词文本</button>
          <button
            type="button"
            :class="{ on: mode === 'episode' }"
            :disabled="!hasEpisode"
            :title="hasEpisode ? '读取当前画布关联短剧剧集的对白/剧本' : '当前画布未关联短剧剧集'"
            @click="mode = 'episode'"
          >
            从关联剧集读取台词
          </button>
        </div>

        <textarea
          v-if="mode === 'text'"
          v-model="rawText"
          rows="7"
          placeholder="每行一句，或粘贴完整对白（支持按句号/问号/感叹号自动拆句）：&#10;雨夜街头，霓虹灯在积水中闪烁。&#10;她停下脚步，缓缓回过头来。"
        />
        <div v-else class="ep-hint">
          将自动提取该画布关联剧集（Episode）分镜对白与剧本文案，并按当前时间轴时长分配字幕起止时间。
        </div>

        <div class="opts">
          <div class="range-row">
            <span>铺排区间</span>
            <div class="seg">
              <button type="button" :class="{ on: rangeMode === 'full' }" @click="rangeMode = 'full'">
                整条时间轴 (00:00 – {{ formatTimecode(store.durationMs.value || 10000) }})
              </button>
              <button type="button" :class="{ on: rangeMode === 'from_playhead' }" @click="rangeMode = 'from_playhead'">
                从播放头开始 ({{ formatTimecode(currentTimeMs) }} 起)
              </button>
            </div>
          </div>
          <label class="chk">
            <input v-model="replaceExisting" type="checkbox" />
            <span>覆盖清空已有字幕轨（不勾选则追加在现有字幕后）</span>
          </label>
        </div>

        <footer class="modal-foot">
          <button type="button" class="btn-ghost" @click="emit('close')">取消</button>
          <button type="button" class="btn-primary" :disabled="busy" @click="onSubmit">
            {{ busy ? '生成中…' : '自动切分并加入字幕轨' }}
          </button>
        </footer>
      </div>
    </div>
  </Teleport>
</template>

<style scoped>
.sub-backdrop {
  position: fixed;
  inset: 0;
  z-index: 1120;
  display: grid;
  place-items: center;
  padding: 16px;
  background: rgba(8, 10, 12, 0.72);
  backdrop-filter: blur(8px);
}
.sub-modal {
  width: min(540px, 100%);
  display: grid;
  gap: 14px;
  padding: 18px 20px;
  color: var(--ws-text);
  background: var(--ws-surface);
  border: 1px solid var(--ws-border-strong);
  border-radius: 16px;
  box-shadow: 0 28px 80px rgba(0, 0, 0, 0.6);
}
.modal-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 12px;
}
.modal-head h2 {
  margin: 0;
  font-size: 16px;
}
.modal-head p {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--ws-text-muted);
}
.close-btn {
  width: 30px;
  height: 30px;
  border-radius: 8px;
  border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft);
  color: var(--ws-text);
  cursor: pointer;
}
.mode-tabs {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 6px;
}
.mode-tabs button {
  padding: 7px 10px;
  font-size: 12px;
  border-radius: 8px;
  border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft);
  color: var(--ws-text-muted);
  cursor: pointer;
}
.mode-tabs button.on {
  background: var(--ws-selected);
  border-color: var(--ws-primary);
  color: var(--ws-primary);
  font-weight: 700;
}
.mode-tabs button:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
textarea {
  width: 100%;
  box-sizing: border-box;
  padding: 10px 12px;
  font: inherit;
  font-size: 13px;
  line-height: 1.55;
  color: var(--ws-text);
  background: var(--ws-bg-elevated);
  border: 1px solid var(--ws-border);
  border-radius: 10px;
  resize: vertical;
}
.ep-hint {
  padding: 14px;
  font-size: 12px;
  line-height: 1.5;
  color: var(--ws-text-muted);
  background: var(--ws-bg-elevated);
  border: 1px solid var(--ws-border);
  border-radius: 10px;
}
.opts {
  display: grid;
  gap: 10px;
}
.range-row {
  display: grid;
  gap: 6px;
  font-size: 12px;
  color: var(--ws-text-muted);
}
.seg {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 6px;
}
.seg button {
  padding: 6px 8px;
  font-size: 11px;
  border-radius: 8px;
  border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft);
  color: var(--ws-text-muted);
  cursor: pointer;
}
.seg button.on {
  border-color: var(--ws-primary);
  background: var(--ws-selected);
  color: var(--ws-primary);
}
.chk {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12px;
  color: var(--ws-text-muted);
  cursor: pointer;
}
.modal-foot {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}
.btn-ghost {
  padding: 7px 14px;
  border-radius: 8px;
  border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft);
  color: var(--ws-text);
  cursor: pointer;
}
.btn-primary {
  padding: 7px 16px;
  border-radius: 8px;
  border: 0;
  background: var(--ws-primary);
  color: var(--ws-on-primary);
  font-weight: 700;
  cursor: pointer;
}
</style>
