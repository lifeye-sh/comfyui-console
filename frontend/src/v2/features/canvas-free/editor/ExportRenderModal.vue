<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { getAccessToken } from '@/api/client'
import { resourceApi, type FreeCanvasTimelineRender, type TimelineResolutionPreset } from '@/api/modules'
import MediaViewer from '@/v2/components/MediaViewer.vue'
import type { TaskOutput } from '@/v2/features/tasks/model'
import { toast } from '@/v2/composables/useFeedback'
import type { TimelineStore } from './useTimelineStore'
import { formatTimecode } from './types'

const props = defineProps<{
  open: boolean
  store: TimelineStore
}>()

const emit = defineEmits<{
  close: []
  insertResourceToCanvas: [resourceId: number, renderId: number]
}>()

const resolution = ref<TimelineResolutionPreset>('1080p')
const fps = ref<24 | 30>(30)
const writeBack = ref(true)
const submitting = ref(false)
const viewerOutput = ref<TaskOutput | null>(null)
const downloadingId = ref<number | null>(null)

watch(
  () => props.open,
  (isOpen) => {
    if (isOpen) {
      resolution.value = props.store.resolutionPreset.value
      fps.value = props.store.fps.value
      void props.store.refreshRenders()
    }
  },
  { immediate: true },
)

const activeJob = computed(() => props.store.activeRender.value)

async function onStartExport() {
  if (submitting.value || activeJob.value) return
  submitting.value = true
  try {
    await props.store.startRender({
      resolution_preset: resolution.value,
      fps: fps.value,
      write_back_canvas: writeBack.value,
    })
  } catch (e: any) {
    toast.error(e?.response?.data?.message || e?.message || '提交导出失败')
  } finally {
    submitting.value = false
  }
}

async function downloadRender(job: FreeCanvasTimelineRender) {
  if (!job.output_resource_id || downloadingId.value === job.id) return
  downloadingId.value = job.id
  try {
    const res = await fetch(resourceApi.fileUrl(job.output_resource_id), {
      headers: { Authorization: `Bearer ${getAccessToken() || ''}` },
    })
    if (!res.ok) throw new Error(`HTTP ${res.status}`)
    const blob = await res.blob()
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `${props.store.title.value || '剪辑成片'}_${job.id}.mp4`
    document.body.appendChild(a)
    a.click()
    a.remove()
    URL.revokeObjectURL(url)
  } catch (e: any) {
    toast.error(e?.message || '下载 MP4 失败')
  } finally {
    downloadingId.value = null
  }
}

function previewRender(job: FreeCanvasTimelineRender) {
  if (!job.output_resource_id) return
  viewerOutput.value = {
    id: job.output_resource_id,
    filename: `${props.store.title.value || '剪辑成片'}_${job.id}.mp4`,
    media_type: 'video',
    mime: 'video/mp4',
  } as unknown as TaskOutput
}

function statusLabel(status: FreeCanvasTimelineRender['status']) {
  return (
    {
      queued: '排队中',
      running: '渲染中',
      completed: '已完成',
      failed: '失败',
      cancelled: '已取消',
    }[status] || status
  )
}
</script>

<template>
  <Teleport to="body">
    <div v-if="open" class="export-backdrop v2-theme" role="dialog" aria-modal="true" @click.self="emit('close')">
      <div class="export-modal" @keydown.esc.stop="emit('close')">
        <header class="modal-head">
          <div>
            <h2>导出成片 MP4</h2>
            <p>{{ store.title.value }} · 画幅 {{ store.aspectRatio.value }} · 总时长 {{ formatTimecode(store.durationMs.value) }}</p>
          </div>
          <button type="button" class="close-btn" aria-label="关闭" @click="emit('close')">✕</button>
        </header>

        <section class="export-form">
          <div class="form-row">
            <label>输出分辨率</label>
            <div class="seg-group">
              <button
                v-for="opt in (['720p', '1080p', 'source'] as TimelineResolutionPreset[])"
                :key="opt"
                type="button"
                :class="{ on: resolution === opt }"
                @click="resolution = opt"
              >
                {{ opt === 'source' ? '原画质' : opt }}
              </button>
            </div>
          </div>

          <div class="form-row">
            <label>输出帧率</label>
            <div class="seg-group">
              <button v-for="f in ([24, 30] as const)" :key="f" type="button" :class="{ on: fps === f }" @click="fps = f">
                {{ f }} fps
              </button>
            </div>
          </div>

          <label class="checkbox-row">
            <input v-model="writeBack" type="checkbox" />
            <span>导出完成后自动回写到自由画布（生成成片视频节点）</span>
          </label>

          <div v-if="activeJob" class="progress-card">
            <div class="prog-top">
              <strong>{{ statusLabel(activeJob.status) }} · {{ activeJob.progress }}%</strong>
              <button type="button" class="btn-cancel" @click="store.cancelRender(activeJob.id)">取消渲染</button>
            </div>
            <div class="prog-track">
              <div class="prog-fill" :style="{ width: `${activeJob.progress}%` }" />
            </div>
            <small>后台 FFmpeg 正在合成归一化片段，可关闭此弹窗继续使用画布，完成后会通知并自动入素材库。</small>
          </div>

          <div class="submit-row">
            <button type="button" class="btn-ghost" @click="emit('close')">关闭</button>
            <button
              type="button"
              class="btn-primary"
              :disabled="submitting || !!activeJob || !store.timeline.value.video_clips.length"
              @click="onStartExport"
            >
              {{ submitting ? '提交中…' : activeJob ? '后台渲染中…' : '开始后台渲染' }}
            </button>
          </div>
        </section>

        <section v-if="store.renders.value.length" class="render-history">
          <h3>最近导出记录</h3>
          <div class="history-list">
            <div v-for="job in store.renders.value" :key="job.id" class="history-row">
              <div class="hr-info">
                <span class="hr-status" :class="job.status">{{ statusLabel(job.status) }}</span>
                <span class="hr-meta">
                  #{{ job.id }} · {{ job.export_options?.resolution_preset || '1080p' }} · {{ job.export_options?.fps || 30 }}fps
                </span>
                <small v-if="job.error_message" class="hr-err">{{ job.error_message }}</small>
              </div>
              <div v-if="job.status === 'completed' && job.output_resource_id" class="hr-actions">
                <button type="button" @click="previewRender(job)">预览</button>
                <button type="button" @click="emit('insertResourceToCanvas', job.output_resource_id, job.id)">插入画布</button>
                <button type="button" class="dl" :disabled="downloadingId === job.id" @click="downloadRender(job)">
                  {{ downloadingId === job.id ? '下载中…' : '下载 MP4' }}
                </button>
              </div>
            </div>
          </div>
        </section>
      </div>
    </div>
  </Teleport>

  <MediaViewer v-if="viewerOutput" :open="!!viewerOutput" :output="viewerOutput" @close="viewerOutput = null" />
</template>

<style scoped>
.export-backdrop {
  position: fixed;
  inset: 0;
  z-index: 1100;
  display: grid;
  place-items: center;
  padding: 16px;
  background: rgba(8, 10, 12, 0.72);
  backdrop-filter: blur(8px);
}
.export-modal {
  width: min(560px, 100%);
  max-height: 88vh;
  overflow: auto;
  display: grid;
  gap: 16px;
  padding: 20px;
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
  font-size: 17px;
}
.modal-head p {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--ws-text-muted);
}
.close-btn {
  width: 32px;
  height: 32px;
  border-radius: 8px;
  border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft);
  color: var(--ws-text);
  cursor: pointer;
}
.export-form {
  display: grid;
  gap: 14px;
}
.form-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}
.form-row label {
  font-size: 13px;
  color: var(--ws-text-muted);
}
.seg-group {
  display: flex;
  gap: 6px;
}
.seg-group button {
  padding: 6px 12px;
  font-size: 12px;
  border-radius: 8px;
  border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft);
  color: var(--ws-text-muted);
  cursor: pointer;
}
.seg-group button.on {
  color: var(--ws-on-primary);
  background: var(--ws-primary);
  border-color: transparent;
  font-weight: 700;
}
.checkbox-row {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  color: var(--ws-text-muted);
  cursor: pointer;
}
.progress-card {
  display: grid;
  gap: 8px;
  padding: 12px;
  border-radius: 10px;
  background: var(--ws-bg-elevated);
  border: 1px solid var(--ws-border);
}
.prog-top {
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-size: 13px;
}
.btn-cancel {
  padding: 4px 10px;
  font-size: 12px;
  border-radius: 6px;
  border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft);
  color: var(--ws-danger);
  cursor: pointer;
}
.prog-track {
  height: 8px;
  border-radius: 999px;
  overflow: hidden;
  background: var(--ws-surface-soft);
}
.prog-fill {
  height: 100%;
  background: var(--ws-primary);
  transition: width 0.25s ease;
}
.progress-card small {
  font-size: 11px;
  color: var(--ws-text-subtle);
}
.submit-row {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}
.btn-ghost {
  padding: 8px 14px;
  border-radius: 8px;
  border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft);
  color: var(--ws-text);
  cursor: pointer;
}
.btn-primary {
  padding: 8px 16px;
  border-radius: 8px;
  border: 0;
  background: var(--ws-primary);
  color: var(--ws-on-primary);
  font-weight: 700;
  cursor: pointer;
}
.btn-primary:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
.render-history {
  border-top: 1px solid var(--ws-border);
  padding-top: 12px;
  display: grid;
  gap: 8px;
}
.render-history h3 {
  margin: 0;
  font-size: 13px;
  color: var(--ws-text-muted);
}
.history-list {
  display: grid;
  gap: 8px;
  max-height: 220px;
  overflow: auto;
}
.history-row {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  padding: 8px 10px;
  border-radius: 9px;
  background: var(--ws-bg-elevated);
  border: 1px solid var(--ws-border);
}
.hr-info {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  font-size: 12px;
}
.hr-status {
  padding: 2px 7px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 700;
  background: var(--ws-surface-soft);
}
.hr-status.completed {
  color: var(--ws-success);
}
.hr-status.failed {
  color: var(--ws-danger);
}
.hr-status.running,
.hr-status.queued {
  color: var(--ws-info);
}
.hr-meta {
  color: var(--ws-text-muted);
}
.hr-err {
  color: var(--ws-danger);
  width: 100%;
}
.hr-actions {
  display: flex;
  gap: 6px;
}
.hr-actions button {
  padding: 4px 9px;
  font-size: 11px;
  border-radius: 6px;
  border: 1px solid var(--ws-border);
  background: var(--ws-surface-soft);
  color: var(--ws-text);
  cursor: pointer;
}
.hr-actions button.dl {
  color: var(--ws-primary);
  border-color: color-mix(in srgb, var(--ws-primary) 45%, var(--ws-border));
}
</style>
