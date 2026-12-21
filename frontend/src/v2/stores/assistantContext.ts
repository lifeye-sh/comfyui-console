import { defineStore } from 'pinia'
import { ref } from 'vue'

export type CanvasNodeBrief = {
  id: number
  kind: string
  label?: string
  workflow_name?: string
  prompt?: string
  resource_id?: number | null
  status?: string
  error?: string
}

export type CanvasWorkspaceSnapshot = {
  board_id: number
  board_name: string
  total_nodes: number
  total_edges: number
  selected_node_ids: number[]
  selected_nodes: CanvasNodeBrief[]
  failed_nodes: CanvasNodeBrief[]
}

export type CanvasBridgeHandler = (op: Record<string, unknown>) => Promise<void> | void

export const useAssistantContextStore = defineStore('assistantContext', () => {
  /** 当前页面选中的素材 ID 列表（如素材库多选） */
  const selectedResourceIds = ref<number[]>([])
  /** 当前正在查看的任务 ID */
  const activeTaskId = ref<number | null>(null)
  /** 当前自由画布状态快照 */
  const canvasSnapshot = ref<CanvasWorkspaceSnapshot | null>(null)
  /** 自由画布右侧停靠栏是否展开 */
  const canvasDockOpen = ref(false)
  /** 助手对话面板是否打开（供顶部标题工具栏高亮同步） */
  const panelOpen = ref(false)
  /** 助手运行状态（idle / thinking / acting / attention） */
  const orbState = ref<'idle' | 'thinking' | 'acting' | 'attention'>('idle')
  /** 顶部工具栏切换信号 */
  const toggleSignal = ref(0)
  /** 请求展开助手面板（如画布节点点击「加到小映附件」时触发） */
  const requestOpen = ref(false)
  /** 共享附件列表（支持素材库、粘贴图片、自由画布图片/视频节点一键加入） */
  const attachedResources = ref<Array<{ id: number; filename: string; mediaType?: string }>>([])
  /** 自由画布前端命令桥接器 */
  let canvasBridge: CanvasBridgeHandler | null = null
  /** 画布时间轴前端命令桥接器 */
  let timelineBridge: CanvasBridgeHandler | null = null

  function addAttachments(items: Array<{ id: number; filename: string; mediaType?: string }>, autoOpen = true): void {
    const existing = new Set(attachedResources.value.map((a) => a.id))
    for (const item of items) {
      if (!item.id || existing.has(item.id) || attachedResources.value.length >= 10) continue
      attachedResources.value.push({
        id: item.id,
        filename: item.filename || `素材 #${item.id}`,
        mediaType: item.mediaType,
      })
      existing.add(item.id)
    }
    if (autoOpen) requestOpen.value = true
  }

  function addAttachment(item: { id: number; filename: string; mediaType?: string }, autoOpen = true): void {
    addAttachments([item], autoOpen)
  }

  function removeAttachment(id: number): void {
    attachedResources.value = attachedResources.value.filter((a) => a.id !== id)
  }

  function clearAttachments(): void {
    attachedResources.value = []
  }

  function setSelectedResources(ids: number[]): void {
    selectedResourceIds.value = ids.slice(0, 20)
  }

  function setActiveTask(taskId: number | null): void {
    activeTaskId.value = taskId
  }

  function setCanvasSnapshot(snapshot: CanvasWorkspaceSnapshot | null): void {
    canvasSnapshot.value = snapshot
  }

  function registerCanvasBridge(handler: CanvasBridgeHandler | null): void {
    canvasBridge = handler
  }

  async function dispatchCanvasOp(op: Record<string, unknown>): Promise<boolean> {
    if (!canvasBridge) return false
    await canvasBridge(op)
    return true
  }

  function registerTimelineBridge(handler: CanvasBridgeHandler | null): void {
    timelineBridge = handler
  }

  async function dispatchTimelineOp(op: Record<string, unknown>): Promise<boolean> {
    if (!timelineBridge) return false
    await timelineBridge(op)
    return true
  }

  function buildWorkspaceContext(includeCanvasSelection = true): Record<string, unknown> {
    const ctx: Record<string, unknown> = {}
    if (selectedResourceIds.value.length) {
      ctx.selected_resource_ids = selectedResourceIds.value
    }
    if (activeTaskId.value) {
      ctx.active_task_id = activeTaskId.value
    }
    if (canvasSnapshot.value) {
      ctx.canvas = {
        board_id: canvasSnapshot.value.board_id,
        board_name: canvasSnapshot.value.board_name,
        total_nodes: canvasSnapshot.value.total_nodes,
        total_edges: canvasSnapshot.value.total_edges,
        selected_node_ids: includeCanvasSelection ? canvasSnapshot.value.selected_node_ids : [],
        selected_nodes: includeCanvasSelection ? canvasSnapshot.value.selected_nodes.slice(0, 8) : [],
        failed_nodes: canvasSnapshot.value.failed_nodes.slice(0, 5),
      }
    }
    return ctx
  }

  function toggleAssistant(): void {
    toggleSignal.value += 1
  }

  function openAssistant(): void {
    requestOpen.value = true
  }

  return {
    selectedResourceIds,
    activeTaskId,
    canvasSnapshot,
    canvasDockOpen,
    panelOpen,
    orbState,
    toggleSignal,
    requestOpen,
    attachedResources,
    toggleAssistant,
    openAssistant,
    setSelectedResources,
    setActiveTask,
    setCanvasSnapshot,
    addAttachment,
    addAttachments,
    removeAttachment,
    clearAttachments,
    registerCanvasBridge,
    dispatchCanvasOp,
    registerTimelineBridge,
    dispatchTimelineOp,
    buildWorkspaceContext,
  }
})
