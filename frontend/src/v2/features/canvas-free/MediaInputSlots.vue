<script setup lang="ts">
import { computed, inject, nextTick, ref, watch } from 'vue'
import { Handle, Position, useVueFlow, type Connection } from '@vue-flow/core'
import { resourceApi } from '@/api/modules'
import { useResourceThumbs } from '@/v2/features/assets/useResourceThumbs'
import { CANVAS_API_KEY } from './context'
import { resolveMediaSlots, type InputWire, type Slot } from './mediaSlots'

const props = defineProps<{ nodeId: string; schema: Record<string, any>[]; version: number | null; params: Record<string, any>; loading: boolean; unavailable: boolean }>()
const api = inject(CANVAS_API_KEY)!
const { edges, findNode, updateNodeInternals } = useVueFlow()
const { thumbs, load: loadThumbs, clear: clearThumbs } = useResourceThumbs()
const knownTypes = ref<Record<number, string>>({})
const inputs = computed<InputWire[]>(() => {
  const result: InputWire[] = []
  for (const e of edges.value) {
    if (e.target !== props.nodeId) continue
    const source = findNode(e.source)?.data?.canvas
    if (source?.kind !== 'content') continue
    const payload = source.payload
    const rid = Number(payload.resource_id)
    result.push({ id: e.id, source: e.source, sourceHandle: e.sourceHandle, port: e.targetHandle || 'in',
      resourceId: rid, mediaType: payload.media_type || knownTypes.value[rid] })
  }
  // Newly drawn connections follow all persisted wires until their IDs come back.
  return result.sort((a, b) => (Number(a.id) || Infinity) - (Number(b.id) || Infinity))
})
watch(() => [...new Set(inputs.value.filter(w => !w.mediaType && w.resourceId > 0).map(w => w.resourceId))].join(','), async (missing, _, onCleanup) => {
  let active = true
  onCleanup(() => { active = false })
  if (!missing) return
  const found = await Promise.all(missing.split(',').map(async id => {
    try { return [id, (await resourceApi.get(Number(id))).media_type] }
    catch { return [id, 'unavailable'] }
  }))
  if (active) knownTypes.value = { ...knownTypes.value, ...Object.fromEntries(found) }
}, { immediate: true })

const resolved = computed(() => resolveMediaSlots(props.schema, Number(props.version), inputs.value, props.params))
const slots = computed(() => resolved.value.slots)
const previewItems = computed(() => slots.value.flatMap(s => s.values.map(id => ({ id, media_type: s.spec.type }))))
watch(() => previewItems.value.map(i => i.id + ':' + i.media_type).join(','), () => {
  clearThumbs()
  void loadThumbs(previewItems.value)
}, { immediate: true })
watch(() => slots.value.map(s => s.port).concat(resolved.value.orphanPorts).join(','), async () => {
  await nextTick()
  updateNodeInternals([props.nodeId])
}, { immediate: true, flush: 'post' })

const framePair = computed(() => {
  const images = slots.value.filter(s => s.spec.type === 'image' && !s.spec.multiple)
  if (images.length === 2) return images
  const name = (s: Slot) => s.spec.key + ' ' + (s.spec.label || '')
  const first = images.find(s => /首帧|起始帧|first|start/i.test(name(s)))
  const last = images.find(s => /尾帧|末帧|last|end_frame/i.test(name(s)))
  return first && last && first !== last ? [first, last] : []
})
const canSwap = computed(() => framePair.value.length === 2 && framePair.value.every(s => s.wires.length === 1) && !resolved.value.error)
function swap() {
  if (!canSwap.value) return
  const [a, b] = framePair.value
  const rewired = [a, b].map((s, i) => ({
    source: s.wires[0].source, sourceHandle: s.wires[0].sourceHandle || 'out',
    target: props.nodeId, targetHandle: i === 0 ? b.port : a.port,
  }))
  api.replaceInputEdges([a.wires[0].id, b.wires[0].id], rewired, '交换输入')
}
function accepts(slot: Slot, connection: Connection) {
  const source = findNode(connection.source)?.data?.canvas
  const kind = source?.payload.media_type || knownTypes.value[Number(source?.payload.resource_id)]
  return source?.kind === 'content' && Number(source.payload.resource_id) > 0 && (!kind || kind === slot.spec.type)
}
const typeLabel = { image: '图片', video: '视频', audio: '音频' } as const
</script>

<template>
  <section v-if="slots.length || resolved.orphanPorts.length" class="media-slots" aria-label="工作流媒体输入">
    <div v-for="s in slots" :key="s.port" class="slot">
      <Handle :id="s.port" type="target" :position="Position.Left" class="slot-port"
        :title="s.spec.label || s.spec.key" :aria-label="s.spec.label || s.spec.key"
        :connectable="api.readOnly ? false : s.spec.multiple ? (s.spec.max_items || true) : 'single'"
        :is-valid-connection="connection => accepts(s, connection)" />
      <div class="slot-main">
        <span class="slot-name">{{ s.spec.label || s.spec.key }}</span>
        <span v-if="!s.values.length" class="slot-empty">接入{{ typeLabel[s.spec.type] }}</span>
        <span v-else class="sources">
          <span v-for="(id, i) in s.values" :key="i" class="source" :title="'素材 #' + id">
            <img v-if="thumbs[id]" :src="thumbs[id]" alt="" />#{{ id }}
          </span>
          <small v-if="!s.explicit">{{ s.wires.length ? '自动匹配' : '已存参数' }}</small>
        </span>
      </div>
    </div>
    <div v-for="port in resolved.orphanPorts" :key="port" class="slot">
      <Handle :id="port" type="target" :position="Position.Left" class="slot-port" :connectable="false" title="旧工作流输入" />
      <span>{{ loading ? '读取输入…' : unavailable ? '输入信息未加载' : '旧工作流输入' }}</span>
    </div>
    <small v-if="resolved.error && !loading && !unavailable" class="slot-error">{{ resolved.error }}</small>
    <button v-if="!api.readOnly && canSwap" class="swap nodrag" type="button" @click.stop="swap">
      交换{{ framePair[0].spec.label || framePair[0].spec.key }}与{{ framePair[1].spec.label || framePair[1].spec.key }}
    </button>
  </section>
</template>

<style scoped>
.media-slots { display: grid; gap: 3px; margin: 8px 8px 0; }
.slot { display: flex; align-items: center; position: relative; min-height: 26px; gap: 6px; padding: 2px 5px 2px 17px; background: var(--ws-bg-elevated); border-radius: 5px; }
.slot :deep(.slot-port) { left: 7px; }
.slot-main { flex: 1; min-width: 0; display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 3px 6px; }
.slot-name { font-size: 11px; color: var(--ws-text); }
.sources, .source { display: inline-flex; align-items: center; flex-wrap: wrap; gap: 3px; }
.source img { width: 25px; height: 22px; object-fit: contain; }
.source, .slot-empty, .sources small { color: var(--ws-text-muted); font-size: 10px; }
.swap { justify-self: end; padding: 3px 6px; background: var(--ws-surface-soft); border: 1px solid var(--ws-border); border-radius: 4px; color: var(--ws-text); font-size: 10px; cursor: pointer; }
.slot-error { color: var(--ws-danger); }
</style>
