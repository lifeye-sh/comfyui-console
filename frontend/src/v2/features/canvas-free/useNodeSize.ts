import { computed, ref } from 'vue'
import { useVueFlow } from '@vue-flow/core'
import type { ResizeParams } from '@vue-flow/node-resizer'
import type { CanvasApi, CanvasNodeData } from './context'

export function useNodeSize(props: { id: string; data: CanvasNodeData }, api: CanvasApi) {
  const { findNode } = useVueFlow()
  const dragSize = ref<{ width: number; height: number } | null>(null)
  let startPosition: { x: number; y: number } | undefined
  const sizeStyle = computed(() => {
    const { width, height } = dragSize.value ?? props.data.canvas.payload
    return {
      width: Number(width) > 0 ? `${Number(width)}px` : undefined,
      height: Number(height) > 0 ? `${Number(height)}px` : undefined,
    }
  })

  // NodeResizer already reports flow coordinates (independent of viewport zoom).
  function onResizing({ params: { width, height } }: { params: ResizeParams }) {
    if (!dragSize.value) {
      const node = findNode(props.id)
      if (node) startPosition = { ...node.position }
    }
    dragSize.value = { width, height }
  }

  function onResizeEnd({ params: { x, y } }: { params: ResizeParams }) {
    if (!dragSize.value) return
    api.resizeNode(props.id, dragSize.value, startPosition && { before: startPosition, after: { x, y } })
    startPosition = undefined
    dragSize.value = null
  }

  function restoreAutoSize() {
    api.resizeNode(props.id, { width: null, height: null })
  }

  return { sizeStyle, onResizing, onResizeEnd, restoreAutoSize }
}
