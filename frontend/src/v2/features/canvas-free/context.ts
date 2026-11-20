// 自由画布上下文：节点组件 ↔ 主视图（FreeCanvasView）的注入契约。
import type { InjectionKey } from 'vue'

export type CanvasKind = 'content' | 'generator' | 'note'

/** node.payload 领域自由 JSON（RFC §13.3）：content {resource_id,source,label_ids}/generator {generation_type_id?,workflow_version_id?,workflow_name?,workflow_version_no?,prompt,params,run?}/note {text} */
export type CanvasNodeData = {
  canvas: {
    kind: CanvasKind
    payload: Record<string, any>
    label_ids: number[]
  }
}

/** 节点组件回调主视图的唯一通道（避免组件直接依赖 Pinia/axios）。 */
export interface CanvasApi {
  updatePayload(nodeId: string, patch: Record<string, any>, opts?: { silent?: boolean }): void
  setNodeLabels(nodeId: string, labelIds: number[]): void
  openWorkflowPicker(nodeId: string): void
  /** 素材库重选（m04506-⑥）：打开 AssetPicker，选中后替换该 content 节点的 resource。 */
  openAssetPicker(nodeId: string): void
  runNode(nodeId: string): void
  removeNode(nodeId: string): void
  /** 视频尾帧图（m05771-1）：截取该视频 content 节点的最后一帧为新图片节点。 */
  extractTailFrame(nodeId: string): void
  /** 只读快照：项目标签列表（LabelPopover 渲染用） */
  labels: { id: number; name: string; color: string }[]
}

export const CANVAS_API_KEY: InjectionKey<CanvasApi> = Symbol('canvas-api')
