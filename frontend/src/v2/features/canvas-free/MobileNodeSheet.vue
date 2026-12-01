<script setup lang="ts">
import { computed, inject, ref } from 'vue'
import type { Edge as FlowEdge, Node as FlowNode } from '@vue-flow/core'
import GlassDrawer from '@/v2/components/GlassDrawer.vue'
import { useCanvasMedia } from './useCanvasMedia'
import { CANVAS_API_KEY, type CanvasNodeData } from './context'
import GlobalAssetMentionPicker from './global-assets/GlobalAssetMentionPicker.vue'
import {
  collectCanvasMediaItems,
  insertMentionIntoPrompt,
  resolveAndFormatMentions,
  type MentionSelection,
} from './global-assets/mentionPrompt'

const props = defineProps<{
  open: boolean
  node: FlowNode<CanvasNodeData> | null
  edges: FlowEdge[]
  allNodes: FlowNode<CanvasNodeData>[]
}>()

const emit = defineEmits<{
  close: []
  attachAssistant: [node: FlowNode<CanvasNodeData>]
  duplicate: [nodeId: string]
}>()

const api = inject(CANVAS_API_KEY)!

const canvasData = computed(() => props.node?.data?.canvas)
const kind = computed(() => canvasData.value?.kind || 'content')
const payload = computed(() => (canvasData.value?.payload || {}) as Record<string, any>)
const resourceId = computed(() => (kind.value === 'content' ? Number(payload.value.resource_id) || null : null))
const { mediaType, thumb, mediaUrl } = useCanvasMedia(resourceId)

const titleText = computed(() => {
  if (!props.node) return '节点详情'
  if (kind.value === 'generator') return String(payload.value.workflow_name || '生成节点')
  if (kind.value === 'note') return '便签节点'
  return String(payload.value.title || payload.value.filename || '内容节点')
})

const incomingEdges = computed(() => {
  if (!props.node) return []
  return props.edges
    .filter((e) => e.target === props.node!.id)
    .map((e) => {
      const src = props.allNodes.find((n) => n.id === e.source)
      const sp = (src?.data?.canvas?.payload || {}) as Record<string, any>
      const srcLabel = String(sp.title || sp.filename || sp.workflow_name || sp.text || `节点 #${e.source}`).slice(0, 36)
      return { id: e.id, port: e.targetHandle || 'in', srcLabel }
    })
})

const isRunning = computed(() => {
  const st = payload.value.run?.status
  return ['RUNNING', 'PENDING', 'QUEUED', 'DISPATCHING', 'FINALIZING'].includes(String(st || ''))
})

const mentionOpen = ref(false)
const mentionAutoWire = ref(true)
const mentionImageRefPrompt = ref(true)
const mentionCanvasMedia = computed(() =>
  mentionOpen.value ? collectCanvasMediaItems(props.allNodes, props.edges, props.node?.id) : [],
)

function onPromptInput(ev: Event) {
  if (!props.node) return
  api.updatePayload(props.node.id, { prompt: (ev.target as HTMLTextAreaElement).value }, { silent: true })
}

async function onMobileMentionConfirm(selections: MentionSelection[]) {
  if (!props.node || !selections.length) return
  const nodeId = props.node.id
  const useWire = mentionAutoWire.value
  const useImageRef = mentionImageRefPrompt.value
  mentionOpen.value = false

  const formatted = await resolveAndFormatMentions(
    api.attachGlobalAssetsToGenerator,
    nodeId,
    selections,
    { wire: useWire, imageRefPrompt: useImageRef },
  )
  const cur = String(payload.value.prompt || '')
  const { text: nextText } = insertMentionIntoPrompt(cur, formatted.text, null, formatted.clauseMode)
  api.updatePayload(nodeId, { prompt: nextText }, { silent: true })
}

function onNoteInput(ev: Event) {
  if (!props.node) return
  api.updatePayload(props.node.id, { text: (ev.target as HTMLTextAreaElement).value }, { silent: true })
}

function disconnectEdge(edgeId: string) {
  api.replaceInputEdges([edgeId], [], '断开连线')
}

function startConnect() {
  if (!props.node) return
  api.startTapConnect(props.node.id)
  emit('close')
}

function runGenerator() {
  if (!props.node) return
  api.runNode(props.node.id)
}

function removeCurrent() {
  if (!props.node) return
  const id = props.node.id
  emit('close')
  api.removeNode(id)
}
</script>

<template>
  <GlassDrawer :open="open && !!node" :title="titleText" @close="emit('close')">
    <div v-if="node" class="m-node-sheet">
      <div class="m-quick-actions">
        <button type="button" @click="startConnect">连线输出到…</button>
        <button
          v-if="kind === 'content' && resourceId && (mediaType === 'image' || mediaType === 'video')"
          type="button"
          @click="emit('attachAssistant', node)"
        >
          ✦ 加到小映
        </button>
        <button type="button" @click="emit('duplicate', node.id); emit('close')">创建副本</button>
        <button type="button" class="danger" @click="removeCurrent">删除节点</button>
      </div>

      <template v-if="kind === 'content'">
        <div class="m-preview">
          <img v-if="mediaType === 'image' && thumb" :src="thumb" alt="" />
          <video v-else-if="mediaType === 'video' && mediaUrl" :src="mediaUrl" controls playsinline preload="metadata" />
          <audio v-else-if="mediaType === 'audio' && mediaUrl" :src="mediaUrl" controls />
          <p v-else class="m-muted">暂无预览</p>
        </div>
        <div class="m-section-actions">
          <button type="button" @click="api.openAssetPicker(node.id); emit('close')">从素材库重选</button>
          <button v-if="mediaType === 'image' && resourceId" type="button" @click="api.openCaptureGlobalAsset(Number(resourceId), String(payload.prompt || payload.title || '')); emit('close')">🏛 存入角色/场景库</button>
          <button v-if="mediaType === 'video'" type="button" @click="api.extractFirstFrame(node.id); emit('close')">截取首帧</button>
          <button v-if="mediaType === 'video'" type="button" @click="api.extractTailFrame(node.id); emit('close')">截取尾帧</button>
        </div>
      </template>

      <template v-else-if="kind === 'generator'">
        <div class="m-field">
          <div class="m-field-head">
            <span>工作流</span>
            <button type="button" class="link-btn" @click="api.openWorkflowPicker(node.id); emit('close')">
              {{ payload.workflow_version_id ? '切换工作流' : '选择工作流' }}
            </button>
          </div>
          <div class="m-wf-name">{{ payload.workflow_name || '未绑定工作流' }}</div>
        </div>

        <div class="m-field">
          <div class="m-field-head">
            <span>提示词</span>
            <button type="button" class="link-btn" @click="mentionOpen = true">@ 引用画布媒体/角色场景</button>
          </div>
          <textarea
            :value="String(payload.prompt || '')"
            rows="4"
            placeholder="输入提示词…"
            @input="onPromptInput"
          />
        </div>
        <GlobalAssetMentionPicker
          :open="mentionOpen"
          :assets="api.globalAssets"
          :canvas-media="mentionCanvasMedia"
          :thumbs="api.globalAssetThumbs"
          :auto-wire="mentionAutoWire"
          :image-ref-prompt="mentionImageRefPrompt"
          @update:auto-wire="mentionAutoWire = $event"
          @update:image-ref-prompt="mentionImageRefPrompt = $event"
          @close="mentionOpen = false"
          @confirm="onMobileMentionConfirm"
        />

        <div class="m-field">
          <span class="m-label">已连接输入 ({{ incomingEdges.length }})</span>
          <div v-if="incomingEdges.length" class="m-edge-list">
            <div v-for="e in incomingEdges" :key="e.id" class="m-edge-item">
              <span>{{ e.port }} ← {{ e.srcLabel }}</span>
              <button type="button" @click="disconnectEdge(e.id)">断开</button>
            </div>
          </div>
          <p v-else class="m-muted">暂无输入连线，可点击目标/源节点的「连线输出到…」建立连接。</p>
        </div>

        <div class="m-footer">
          <button
            v-if="payload.workflow_version_id"
            type="button"
            class="primary-run"
            :disabled="isRunning"
            @click="runGenerator"
          >
            {{ isRunning ? '运行中…' : '▶ 运行生成节点' }}
          </button>
          <p v-else class="m-muted">请先选择工作流后再运行生成。</p>
        </div>
      </template>

      <template v-else-if="kind === 'note'">
        <label class="m-field">
          <span>便签内容</span>
          <textarea
            :value="String(payload.text || '')"
            rows="6"
            placeholder="写点什么…"
            @input="onNoteInput"
          />
        </label>
      </template>
    </div>
  </GlassDrawer>
</template>

<style scoped>
.m-node-sheet {
  display: grid;
  gap: 16px;
}
.m-quick-actions {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
}
.m-quick-actions button,
.m-section-actions button {
  min-height: 42px;
  padding: 8px 12px;
  color: var(--ws-text);
  background: var(--ws-surface-soft);
  border: 1px solid var(--ws-border);
  border-radius: 10px;
  font-size: 13px;
  cursor: pointer;
}
.m-quick-actions button.danger {
  color: var(--ws-danger);
  border-color: color-mix(in srgb, var(--ws-danger) 35%, var(--ws-border));
}
.m-preview {
  display: grid;
  place-items: center;
  min-height: 160px;
  max-height: 40vh;
  overflow: hidden;
  border-radius: 12px;
  background: var(--ws-bg-elevated);
  border: 1px solid var(--ws-border);
}
.m-preview img,
.m-preview video {
  max-width: 100%;
  max-height: 38vh;
  object-fit: contain;
}
.m-section-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.m-section-actions button {
  flex: 1 1 auto;
  min-width: 110px;
}
.m-field {
  display: grid;
  gap: 8px;
  font-size: 13px;
}
.m-field-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
}
.m-label {
  font-size: 12px;
  color: var(--ws-text-muted);
}
.link-btn {
  padding: 5px 10px;
  color: var(--ws-primary);
  background: var(--ws-selected);
  border: 1px solid color-mix(in srgb, var(--ws-primary) 40%, var(--ws-border));
  border-radius: 8px;
  font-size: 12px;
  cursor: pointer;
}
.m-wf-name {
  padding: 10px 12px;
  border-radius: 10px;
  background: var(--ws-surface-soft);
  border: 1px solid var(--ws-border);
  color: var(--ws-text);
}
.m-field textarea {
  width: 100%;
  padding: 10px 12px;
  color: var(--ws-text);
  background: var(--ws-surface-soft);
  border: 1px solid var(--ws-border);
  border-radius: 10px;
  font-size: 14px;
  line-height: 1.5;
  resize: vertical;
}
.m-edge-list {
  display: grid;
  gap: 6px;
}
.m-edge-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 8px 10px;
  background: var(--ws-surface-soft);
  border: 1px solid var(--ws-border);
  border-radius: 9px;
  font-size: 12px;
}
.m-edge-item button {
  padding: 4px 10px;
  color: var(--ws-danger);
  background: transparent;
  border: 1px solid color-mix(in srgb, var(--ws-danger) 35%, var(--ws-border));
  border-radius: 7px;
  cursor: pointer;
}
.m-muted {
  margin: 0;
  color: var(--ws-text-muted);
  font-size: 12px;
}
.m-footer {
  padding-top: 6px;
}
.primary-run {
  width: 100%;
  min-height: 46px;
  color: var(--ws-on-primary);
  background: var(--ws-primary);
  border: 0;
  border-radius: 12px;
  font-size: 14px;
  font-weight: 700;
  cursor: pointer;
}
.primary-run:disabled {
  opacity: 0.55;
  cursor: default;
}
</style>
