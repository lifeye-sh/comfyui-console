// 自由画布上下文：节点组件 ↔ 主视图（FreeCanvasView）的注入契约。
import type { InjectionKey } from 'vue'
import type { Connection } from '@vue-flow/core'
import type { GlobalAssetItem } from '@/api/modules'
import type { AttachGlobalAssetResult, MentionAttachItem } from './global-assets/mentionPrompt'
import type { NodeAssetSyncStatus } from './global-assets/useGlobalAssetStore'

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
  readonly readOnly: boolean
  readonly isPhoneMode: boolean
  readonly connectSourceId: string | null
  selectionRank(nodeId: string): number | null
  timelineRanks(nodeId: string): number[]
  locateTimelineClipByNode(nodeId: string): void
  openMobileInspector(nodeId: string): void
  startTapConnect(nodeId: string): void
  updatePayload(nodeId: string, patch: Record<string, any>, opts?: { silent?: boolean }): void
  resizeNode(nodeId: string, size: { width: number | null; height: number | null },
    move?: { before: { x: number; y: number }; after: { x: number; y: number } }): void
  openWorkflowPicker(nodeId: string): void
  /** 素材库重选（m04506-⑥）：打开 AssetPicker，选中后替换该 content 节点的 resource。 */
  openAssetPicker(nodeId: string): void
  replaceInputEdges(removeIds: string[], connections: Connection[], label: string): boolean
  runNode(nodeId: string): void
  removeNode(nodeId: string): void
  /** 视频首帧/尾帧图：截取该视频 content 节点的首帧或最后一帧为新图片节点。 */
  extractFirstFrame(nodeId: string): void
  extractTailFrame(nodeId: string): void
  appendTakes(nodeIds: string[]): Promise<boolean>
  createShots(nodeId: string, prompts: string[], promptKey: string, submit: boolean): Promise<boolean>
  composeShot(nodeId: string, prompt: string, maskId?: number, continueShot?: boolean, tracked?: boolean): Promise<boolean>
  getGlobalAssetSync(payload: Record<string, any>): NodeAssetSyncStatus | null
  syncNodeGlobalAsset(nodeId: string): void
  openGlobalAssetDetail(assetId: number): void
  openCaptureGlobalAsset(resourceId: number, initialPrompt?: string): void
  readonly globalAssets: GlobalAssetItem[]
  readonly globalAssetThumbs: Record<number, string>
  attachGlobalAssetToGenerator(generatorNodeId: string, assetId: number, variantId?: number | null): Promise<AttachGlobalAssetResult[]> | Promise<void> | void
  attachGlobalAssetsToGenerator(
    generatorNodeId: string,
    items: MentionAttachItem[],
    opts?: { wire?: boolean },
  ): Promise<AttachGlobalAssetResult[]>
  /** 只读快照：项目标签列表（LabelPopover 渲染用） */
  labels: { id: number; name: string; color: string }[]
}

export const CANVAS_API_KEY: InjectionKey<CanvasApi> = Symbol('canvas-api')
