<script setup lang="ts">
/**
 * V4.1 AI 助手悬浮球 + 对话面板（B 期）。
 * docs/v4-ai-assistant-product-plan.md §4 交互/§5.4 SSE：
 * - meta 探测（未启用 404 → 不渲染入口）；
 * - localStorage 恢复最近会话；消息列表 + SSE 流式回答 + 工具过程提示；
 * - 玻璃拟态 token（--ws-*）；移动端全宽；prefers-reduced-motion 关动画。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  assistantApi,
  resourceApi,
  streamAssistantMessage,
  type AssistantActionPayload,
  type AssistantMessage,
  type AssistantPlanPayload,
  type AssistantPlanStep,
  type AssistantToolTrace,
} from '@/api/modules'
import { onWsEvent } from '@/ws/client'
import { useAssistantContextStore } from '@/v2/stores/assistantContext'
import { renderAssistantMarkdown } from './assistantMarkdown'
import AssetPicker from '@/v2/components/AssetPicker.vue'
import MediaViewer from '@/v2/components/MediaViewer.vue'
import { useDevice } from '@/v2/composables/useDevice'
import type { ResourceItem } from '@/v2/features/assets/model'
import type { TaskOutput } from '@/v2/features/tasks/model'

const props = defineProps<{ size?: number }>()
const route = useRoute()
const router = useRouter()
const ctxStore = useAssistantContextStore()
const { isMobile } = useDevice()

const isCanvasPage = computed(() => route.path.startsWith('/v2/canvas'))
const isCanvasDock = computed(() => isCanvasPage.value && !isMobile.value)
const visualViewportHeight = ref<number | null>(null)
function syncVisualViewport() {
  if (typeof window === 'undefined' || !window.visualViewport) return
  visualViewportHeight.value = Math.round(window.visualViewport.height)
}
const currentPagePath = computed(() => route.fullPath || route.path || '/')
const open = ref(false)
const orbSize = computed(() => `${props.size ?? 56}px`)
const metaOk = ref(false)

/** 附带素材与画布选区关联（Phase 3/4，与 assistantContext 双向同步） */
const attachedResources = computed(() => ctxStore.attachedResources)
const linkCanvasSelection = ref(true)
const pickerOpen = ref(false)
const previewOutput = ref<TaskOutput | null>(null)
const stepActionBusy = ref<number | null>(null)

watch(
  () => ctxStore.requestOpen,
  (req) => {
    if (!req) return
    ctxStore.requestOpen = false
    if (!open.value) {
      open.value = true
      if (isCanvasDock.value) ctxStore.canvasDockOpen = true
      void bootstrap()
    }
  },
)

/** 可拖拽/缩放浮层状态（非画布桌面端生效） */
const PANEL_RECT_KEY = 'cc_assistant_panel_rect_v1'
const panelRect = ref<{ right: number; bottom: number; width: number; height: number }>({
  right: 24,
  bottom: 24,
  width: 400,
  height: 560,
})
let dragState: { mode: 'move' | 'resize'; startX: number; startY: number; orig: typeof panelRect.value } | null = null

function loadPanelRect(): void {
  try {
    const raw = localStorage.getItem(PANEL_RECT_KEY)
    if (!raw) return
    const parsed = JSON.parse(raw)
    if (typeof parsed?.width === 'number' && typeof parsed?.height === 'number') {
      panelRect.value = {
        right: Math.max(8, Math.min(window.innerWidth - 260, Number(parsed.right) || 24)),
        bottom: Math.max(8, Math.min(window.innerHeight - 200, Number(parsed.bottom) || 24)),
        width: Math.max(320, Math.min(720, Number(parsed.width))),
        height: Math.max(380, Math.min(window.innerHeight - 40, Number(parsed.height))),
      }
    }
  } catch { /* ignore */ }
}

function savePanelRect(): void {
  try {
    localStorage.setItem(PANEL_RECT_KEY, JSON.stringify(panelRect.value))
  } catch { /* ignore */ }
}

function startPanelDrag(mode: 'move' | 'resize', event: MouseEvent): void {
  if (isCanvasDock.value || isMobile.value) return
  event.preventDefault()
  dragState = { mode, startX: event.clientX, startY: event.clientY, orig: { ...panelRect.value } }
  window.addEventListener('mousemove', onPanelDragMove)
  window.addEventListener('mouseup', stopPanelDrag)
}

function onPanelDragMove(event: MouseEvent): void {
  if (!dragState) return
  const dx = event.clientX - dragState.startX
  const dy = event.clientY - dragState.startY
  if (dragState.mode === 'move') {
    panelRect.value.right = Math.max(8, Math.min(window.innerWidth - panelRect.value.width - 8, dragState.orig.right - dx))
    panelRect.value.bottom = Math.max(8, Math.min(window.innerHeight - panelRect.value.height - 8, dragState.orig.bottom - dy))
  } else {
    panelRect.value.width = Math.max(320, Math.min(720, dragState.orig.width - dx))
    panelRect.value.height = Math.max(380, Math.min(window.innerHeight - 40, dragState.orig.height - dy))
  }
}

function stopPanelDrag(): void {
  dragState = null
  window.removeEventListener('mousemove', onPanelDragMove)
  window.removeEventListener('mouseup', stopPanelDrag)
  savePanelRect()
}

const panelInlineStyle = computed(() => {
  if (isCanvasDock.value) return {}
  if (isMobile.value) {
    return visualViewportHeight.value ? { '--iris-vvh': `${visualViewportHeight.value}px` } : {}
  }
  return {
    width: `${panelRect.value.width}px`,
    height: `${panelRect.value.height}px`,
  }
})

const wrapInlineStyle = computed(() => {
  if (isCanvasDock.value || isMobile.value) return {}
  return {
    right: `${panelRect.value.right}px`,
    bottom: `${panelRect.value.bottom}px`,
  }
})
/** F 期体验打磨：会话抽屉/能力卡/限流/移动端/状态机（docs/v4 §4/§7 F）。 */
const rateLimit = ref<{ turns_used: number; limit_per_hour: number } | null>(null)
const limited = ref(false)          // 429 之后置真；发新会话/换窗口后重探
const retryAfterMin = ref(0)
const historyOpen = ref(false)
const historyRows = ref<{ id: number; title: string; updated_at: string | null }[]>([])
const orbState = ref<'idle' | 'thinking' | 'acting' | 'attention'>('idle')
const planProgress = ref<{ done: number; total: number } | null>(null)
const lastError = ref<{ message: string; retryContent: string } | null>(null)
let hideTimer: number | null = null
let lastScrollY = typeof window !== 'undefined' ? window.scrollY : 0

interface ActionCard {
  action_id: number
  type: string
  danger?: boolean
  title: string
  detail: string
  expires_at: string | null
  status: 'pending' | 'busy' | 'confirmed' | 'cancelled' | 'failed'
  batch_id?: number
  task_ids?: number[]
}

interface ChatLine {
  role: 'user' | 'assistant'
  content: string
  tools?: AssistantToolTrace[]
  action?: ActionCard
  plan?: PlanCard
}

/** D 期计划卡（docs/v4 §3.5：步骤列表 + 批准/暂停/终止 + 进度行）。 */
interface PlanCard {
  plan_id: number
  goal: string
  status: string
  failure_policy: string
  steps: AssistantPlanStep[]
  busy: boolean
}

const STEP_TYPE_LABEL: Record<string, string> = {
  read: '只读',
  act: '提案',
  wait: '等待',
  deliver: '汇总',
}

/** F 期状态机徽标文案（docs/v4 §2.4）。 */
const ORB_STATE_LABEL: Record<string, string> = {
  thinking: '思考中',
  acting: '执行中',
  attention: '等你确认',
  idle: '在线',
}

const STEP_STATUS_LABEL: Record<string, string> = {
  pending: '待执行',
  running: '执行中',
  awaiting_confirmation: '待确认',
  done: '完成',
  failed: '失败',
  skipped: '跳过',
  cancelled: '已终止',
}

const lines = ref<ChatLine[]>([])
const draft = ref('')
const busy = ref(false)
const errorText = ref('')
const conversationId = ref<number | null>(null)
const listEl = ref<HTMLElement | null>(null)
let aborter: AbortController | null = null

function toggle(): void {
  open.value = !open.value
  if (isCanvasDock.value) ctxStore.canvasDockOpen = open.value
  if (open.value) {
    void bootstrap()
  } else {
    historyOpen.value = false
  }
}

watch(isCanvasDock, (dock) => {
  ctxStore.canvasDockOpen = dock ? open.value : false
})

const fabHidden = ref(false)

/** 历史会话抽屉（docs/v4 §4.6：最近 20 会话按 updated_at 倒序）。 */
async function openHistory(): Promise<void> {
  historyOpen.value = true
  try {
    const rows = await assistantApi.conversations({ limit: 20 })
    historyRows.value = rows.map((r) => ({ id: r.id, title: r.title || '新会话', updated_at: r.updated_at ?? null }))
  } catch {
    historyRows.value = []
  }
}

function switchConversation(id: number): void {
  if (busy.value) return
  lastError.value = null
  errorText.value = ''
  conversationId.value = id
  localStorage.setItem('cc_assistant_conversation', String(id))
  historyOpen.value = false
  lines.value = []
  void loadHistory()
}

async function archiveConversation(id: number): Promise<void> {
  if (busy.value) return
  try {
    await assistantApi.archiveConversation(id)
  } catch { /* 归档失败保留在列表 */ }
  if (id === conversationId.value) {
    conversationId.value = null
    localStorage.removeItem('cc_assistant_conversation')
    lines.value = []
    await createConversation()
  }
  await openHistory()
}

/** 新会话：保留旧对话于抽屉，不影响已提交任务（docs/v4 §4.6）。 */
async function newConversation(): Promise<void> {
  if (busy.value) return
  lines.value = []
  errorText.value = ''
  lastError.value = null
  limited.value = false
  await createConversation()
}

/** 能力卡示例（docs/v4 §4.8：按当前路由动态挑选，点击直接发送）。 */
const CAPABILITY_SUGGESTIONS: { match: RegExp; items: string[] }[] = [
  { match: /\/v2\/canvas/, items: ['润色当前选中节点的提示词', '把最近生成的图加入画布并接图生视频', '检查画布里的失败节点'] },
  { match: /assets|素材/, items: ['找一下最近上传的竖图', '看看素材库存储占用'] },
  { match: /tasks|batches|任务/, items: ['昨天那批任务跑完了吗', '看看失败任务的报错原因'] },
  { match: /settings|配置|generation-config/, items: ['看看生成配置最近有没有改动', '现在启用了哪些生成能力'] },
]
const capabilityChips = computed<string[]>(() => {
  const path = currentPagePath.value
  for (const rule of CAPABILITY_SUGGESTIONS) {
    if (rule.match.test(path)) return [...rule.items, '你能做什么？']
  }
  return ['查一下我的任务进度', '找最近上传的图片', '你能做什么？']
})

async function bootstrap(): Promise<void> {
  errorText.value = ''
  try {
    const meta = await assistantApi.meta()
    metaOk.value = meta.enabled
    rateLimit.value = meta.rate_limit_per_hour != null ? { turns_used: 0, limit_per_hour: meta.rate_limit_per_hour } : null
  } catch {
    metaOk.value = false
    errorText.value = '小映暂时不可用，请检查助手设置或重新登录。'
    return
  }
  if (rateLimit.value && rateLimit.value.limit_per_hour > 0) {
    try {
      const usage = await assistantApi.usage()
      rateLimit.value = { turns_used: usage.turns_used, limit_per_hour: usage.limit_per_hour }
      limited.value = false
    } catch { /* usage 可选 */ }
  }
  if (conversationId.value === null) {
    const saved = Number(localStorage.getItem('cc_assistant_conversation') ?? 0)
    try {
      conversationId.value = saved > 0 ? saved : await createConversation()
    } catch {
      errorText.value = '创建会话失败，请重新打开小映。'
      return
    }
  }
  if (lines.value.length === 0) await loadHistory()
}

async function createConversation(): Promise<number> {
  const conv = await assistantApi.createConversation('')
  conversationId.value = conv.id
  localStorage.setItem('cc_assistant_conversation', String(conv.id))
  return conv.id
}

async function loadHistory(): Promise<void> {
  const id = conversationId.value
  if (!id) return
  try {
    const rows: AssistantMessage[] = await assistantApi.messages(id, { limit: 50 })
    if (conversationId.value !== id || busy.value || lines.value.length) return
    lines.value = rows
      .filter((r) => r.role !== 'system')
      .map((r) => {
        const meta = (r.meta ?? {}) as {
          trace?: AssistantToolTrace[]
          actions?: Array<AssistantActionPayload & { result?: { batch_id?: number; task_ids?: number[] } }>
          plans?: AssistantPlanPayload[]
        }
        const line: ChatLine = {
          role: r.role === 'user' ? 'user' : 'assistant',
          content: r.content,
          tools: meta.trace?.filter((t) => (t.status as string) !== 'action' && (t.status as string) !== 'plan'),
        }
        if (meta.actions?.length) {
          const lastAct = meta.actions[meta.actions.length - 1]
          const card = toActionCard(lastAct)
          if (lastAct.status === 'confirmed') {
            card.status = 'confirmed'
            card.batch_id = lastAct.result?.batch_id
            card.task_ids = lastAct.result?.task_ids
          } else if (lastAct.status === 'rejected' || lastAct.status === 'expired') {
            card.status = 'cancelled'
          }
          line.action = card
        }
        if (meta.plans?.length) {
          line.plan = toPlanCard(meta.plans[meta.plans.length - 1])
        }
        return line
      })
    void scrollBottom()
  } catch (e: any) {
    if (conversationId.value !== id || busy.value || lines.value.length) return
    if (e?.response?.status === 404) {
      conversationId.value = null
      localStorage.removeItem('cc_assistant_conversation')
      try { await createConversation() } catch { errorText.value = '新会话创建失败，请重新打开小映。' }
    } else errorText.value = '历史消息加载失败，请重新打开小映。'
  }
}

function onPickAssets(picked: ResourceItem[]): void {
  ctxStore.addAttachments(
    picked.map((item) => ({
      id: item.id,
      filename: item.filename || `素材 #${item.id}`,
      mediaType: item.media_type,
    })),
    false,
  )
}

function removeAttachment(id: number): void {
  ctxStore.removeAttachment(id)
}

async function onInputPaste(event: ClipboardEvent): Promise<void> {
  const files = event.clipboardData?.files
  if (!files?.length) return
  for (const file of Array.from(files)) {
    if (!file.type.startsWith('image/')) continue
    try {
      const saved = await resourceApi.upload(file, 'image', 'input') as ResourceItem
      onPickAssets([saved])
    } catch {
      errorText.value = '粘贴图片上传失败'
    }
  }
}

async function onBubbleClick(event: MouseEvent): Promise<void> {
  const target = (event.target as HTMLElement | null)?.closest?.('.iris-entity-chip') as HTMLElement | null
  if (!target) return
  const etype = target.dataset.entityType
  const eid = Number(target.dataset.entityId)
  if (!etype || !eid) return
  if (etype === 'task') {
    await router.push({ path: '/v2/tasks', query: { task_id: String(eid) } })
  } else if (etype === 'batch') {
    await router.push({ path: '/v2/batches', query: { batch_id: String(eid) } })
  } else if (etype === 'resource') {
    try {
      const res = await resourceApi.get(eid)
      previewOutput.value = {
        id: res.id,
        filename: res.filename,
        media_type: res.media_type,
        mime: res.mime,
        width: res.width,
        height: res.height,
        duration: res.duration,
      }
    } catch {
      await router.push('/v2/assets')
    }
  }
}

async function send(): Promise<void> {
  const content = draft.value.trim()
  if (!content || busy.value || !conversationId.value || limited.value || !metaOk.value) return
  const sent = [...attachedResources.value]
  const sendAttachments = sent.map((a) => a.id)
  const attachPrefix = sendAttachments.length ? `[附带素材 ${sendAttachments.map((id) => `#${id}`).join(', ')}] ` : ''
  draft.value = ''
  ctxStore.clearAttachments()
  busy.value = true
  orbState.value = 'thinking'
  errorText.value = ''
  lastError.value = null
  lines.value.push({ role: 'user', content: `${attachPrefix}${content}` })
  lines.value.push({ role: 'assistant', content: '', tools: [] })
  // Mutate the reactive proxy so each stream chunk updates the bubble.
  const reply = lines.value[lines.value.length - 1]
  let finished = false
  void scrollBottom()

  aborter = new AbortController()
  const patch = (fn: () => void) => {
    fn()
    void scrollBottom()
  }
  try {
    await streamAssistantMessage(
      conversationId.value,
      {
        content,
        context_page: currentPagePath.value.slice(0, 200),
        workspace_context: ctxStore.buildWorkspaceContext(linkCanvasSelection.value),
        attachments: sendAttachments,
      },
      {
        onMeta: (p) => {
          if (p && typeof p.turns_used === 'number' && rateLimit.value) {
            rateLimit.value.turns_used = p.turns_used
          }
        },
        onTool: (t) => patch(() => { orbState.value = 'acting'; reply.tools?.push(t) }),
        onCanvasOp: (op) => { void ctxStore.dispatchCanvasOp(op) },
        onTimelineOp: (op) => { void ctxStore.dispatchTimelineOp(op) },
        onAction: (a) => patch(() => { orbState.value = 'attention'; reply.action = toActionCard(a) }),
        onPlan: (p) => patch(() => {
          orbState.value = 'attention'
          reply.plan = toPlanCard(p)
          const runnable = p.steps.filter((s) => s.step_type !== 'deliver').length
          planProgress.value = { done: 0, total: runnable }
        }),
        onDone: (p) => patch(() => {
          reply.content = p.payload.message.content || reply.content
          finished = true
        }),
        onToken: (p) => patch(() => { orbState.value = 'thinking'; reply.content += p.delta }),
        onError: (e) => patch(() => {
          if (e.code === 'limit_reached') {
            limited.value = true
            retryAfterMin.value = 60 - new Date().getMinutes() % 60 || 60
          }
          errorText.value = e.message || '助手开小差了'
          lastError.value = { message: errorText.value, retryContent: content }
        }),
      },
      aborter.signal,
    )
    if (!finished && !errorText.value) throw new Error('回复中断，请先查看历史记录确认是否已完成。')
  } catch (err) {
    errorText.value = err instanceof Error ? err.message : '连接中断，请重试'
    lastError.value = { message: errorText.value, retryContent: content }
  } finally {
    busy.value = false
    orbState.value = 'idle'
    aborter = null
    if (errorText.value && sent.length) ctxStore.addAttachments(sent, false)
    if (!reply.content && !reply.tools?.length && !reply.action && !reply.plan && !errorText.value) {
      reply.content = '（没有收到回答）'
    }
  }
}

/** 错误重试（docs/v4 §4.3 错误卡：人话原因 + 重试）。 */
function retryLast(): void {
  if (!lastError.value) return
  draft.value = lastError.value.retryContent
  lastError.value = null
  errorText.value = ''
  limited.value = false
  void send()
}

/** action 事件 → 确认卡数据（docs/v4 §4.4；参数摘要来自服务端 payload）。 */
const DANGER_TYPES = new Set([
  'cancel_tasks', 'retry_tasks', 'regenerate_task', 'delete_resources', 'test_workflow',
  'publish_config', 'rollback_config', 'toggle_provider', 'edit_config_draft',
  'edit_settings', 'save_user', 'resubmit_task', 'canvas_run_nodes', 'canvas_delete_nodes',
  'timeline_clear', 'timeline_start_render',
])

function toActionCard(a: AssistantActionPayload): ActionCard {
  const draftArgs = (a.payload?.draft ?? {}) as Record<string, unknown>
  const params = (draftArgs.params ?? {}) as Record<string, unknown>
  const count = Number(draftArgs.count ?? 1)
  const prompt = String(params.prompt ?? params.text ?? params.input_text ?? params.description ?? '').slice(0, 60)
  const isDanger = DANGER_TYPES.has(a.type)
  const dangerDetail = a.payload?.proposal
    ? String((a.payload.proposal as Record<string, unknown>).message ?? '')
    : ''
  const genDetail = prompt ? `「${prompt}」× ${count}` : `count=${count}`
  return {
    action_id: a.action_id,
    type: a.type,
    danger: isDanger,
    title: isDanger ? '高危操作确认' : draftArgs.execution === 'gemini_image' ? 'Gemini 改图提案' : '生成任务提案',
    detail: isDanger ? dangerDetail || `类型：${a.type}` : genDetail,
    expires_at: a.expires_at,
    status: 'pending',
  }
}

/** plan 事件 → 计划卡（docs/v4 §3.5）。 */
function toPlanCard(p: AssistantPlanPayload): PlanCard {
  return { plan_id: p.plan_id, goal: p.goal, status: p.status, failure_policy: p.failure_policy, steps: p.steps, busy: false }
}

/** 计划操作（开始/暂停/恢复/终止），成功后拉一次最新状态。 */
async function planOp(line: ChatLine, op: 'start' | 'pause' | 'resume' | 'cancel'): Promise<void> {
  const card = line.plan
  if (!card || card.busy) return
  card.busy = true
  errorText.value = ''
  try {
    await assistantApi.planAction(card.plan_id, op)
    const fresh = await assistantApi.getPlan(card.plan_id)
    card.status = fresh.status
    card.steps = fresh.steps
    // F 期进度弧数据（docs/v4 §2.4：悬浮球进度弧在 Plan Run 执行中显示）
    const runnable = fresh.steps.filter((s) => s.step_type !== 'deliver')
    const doneCount = runnable.filter((s) => s.status === 'done').length
    planProgress.value = card.status === 'running' && runnable.length > 0 ? { done: doneCount, total: runnable.length } : null
    if (card.status === 'running') orbState.value = 'acting'
    else if (card.status === 'awaiting_approval') orbState.value = 'attention'
    else orbState.value = 'idle'
  } catch (err) {
    errorText.value = err instanceof Error ? err.message : '计划操作失败'
  } finally {
    card.busy = false
  }
}

async function confirmAction(line: ChatLine): Promise<void> {
  const card = line.action
  if (!card || card.status !== 'pending') return
  card.status = 'busy'
  errorText.value = ''
  try {
    const result = await assistantApi.confirmAction(card.action_id)
    card.status = 'confirmed'
    card.batch_id = result.batch_id
    card.task_ids = result.task_ids
    if (card.type === 'timeline_clear') {
      void ctxStore.dispatchTimelineOp({ op: 'reload', board_id: result.board_id, timeline_id: result.timeline_id })
    } else if (card.type === 'timeline_start_render') {
      void ctxStore.dispatchTimelineOp({ op: 'render_started', board_id: result.board_id, timeline_id: result.timeline_id, render_id: result.render_id })
    }
  } catch (err) {
    card.status = 'failed'
    errorText.value = err instanceof Error ? err.message : '确认失败'
  }
}

async function cancelAction(line: ChatLine): Promise<void> {
  const card = line.action
  if (!card || card.status !== 'pending') return
  card.status = 'busy'
  try {
    await assistantApi.cancelAction(card.action_id)
    card.status = 'cancelled'
  } catch (err) {
    card.status = 'pending'
    errorText.value = err instanceof Error ? err.message : '取消失败'
  }
}

function scrollBottom(): void {
  void nextTick(() => {
    listEl.value?.scrollTo({ top: listEl.value.scrollHeight })
  })
}

function onKeydown(event: KeyboardEvent): void {
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
    event.preventDefault()
    void send()
  }
}

onBeforeUnmount(() => aborter?.abort())

/* F 期移动端：滚动时隐藏悬浮球，停止 1.5s 后复现（docs/v4 §4.7）。 */
function onWindowScroll(): void {
  const y = window.scrollY
  if (Math.abs(y - lastScrollY) > 24) {
    fabHidden.value = true
    if (hideTimer !== null) window.clearTimeout(hideTimer)
    hideTimer = window.setTimeout(() => { fabHidden.value = false; lastScrollY = y }, 1500)
  }
}

async function confirmPlanStepAction(line: ChatLine, actionId: number, approve: boolean): Promise<void> {
  if (stepActionBusy.value === actionId) return
  stepActionBusy.value = actionId
  errorText.value = ''
  try {
    if (approve) {
      await assistantApi.confirmAction(actionId)
      await planOp(line, 'resume')
    } else {
      await assistantApi.cancelAction(actionId)
      await planOp(line, 'cancel')
    }
  } catch (err) {
    errorText.value = err instanceof Error ? err.message : '步骤操作失败'
  } finally {
    stepActionBusy.value = null
  }
}

function handlePlanWsEvent(ev: any): void {
  if (ev?.type !== 'assistant.plan_updated' || !ev.payload?.plan_id) return
  const payload = ev.payload as AssistantPlanPayload
  for (const line of lines.value) {
    if (line.plan?.plan_id === payload.plan_id) {
      line.plan.status = payload.status
      line.plan.steps = payload.steps
      const runnable = payload.steps.filter((s) => s.step_type !== 'deliver')
      const doneCount = runnable.filter((s) => s.status === 'done').length
      planProgress.value = payload.status === 'running' && runnable.length > 0 ? { done: doneCount, total: runnable.length } : null
      if (payload.status === 'running') orbState.value = 'acting'
      else if (payload.steps.some((s) => s.status === 'awaiting_confirmation')) orbState.value = 'attention'
      else orbState.value = 'idle'
    }
  }
}

let unsubWs: (() => void) | null = null

onMounted(() => {
  loadPanelRect()
  lastScrollY = window.scrollY
  window.addEventListener('scroll', onWindowScroll, { passive: true })
  syncVisualViewport()
  window.visualViewport?.addEventListener('resize', syncVisualViewport)
  unsubWs = onWsEvent(handlePlanWsEvent)
})

onUnmounted(() => {
  window.removeEventListener('scroll', onWindowScroll)
  window.visualViewport?.removeEventListener('resize', syncVisualViewport)
  window.removeEventListener('mousemove', onPanelDragMove)
  window.removeEventListener('mouseup', stopPanelDrag)
  if (hideTimer !== null) window.clearTimeout(hideTimer)
  unsubWs?.()
  ctxStore.canvasDockOpen = false
})
</script>

<template>
  <div
    class="iris-fab-wrap"
    :class="{ hidden: fabHidden && !open && !isCanvasDock, 'is-canvas-dock': isCanvasDock, 'dock-open': isCanvasDock && open }"
    :style="wrapInlineStyle"
  >
    <button
      v-if="!open"
      class="iris-fab"
      :class="{ 'iris-dock-tab': isCanvasDock }"
      type="button"
      aria-label="打开 AI 助手"
      @click="toggle"
    >
      <span class="iris-orb" aria-hidden="true">
        <span class="iris-core" />
        <span class="iris-arc iris-arc-a" />
        <span class="iris-arc iris-arc-b" />
        <span v-if="orbState === 'acting'" class="iris-progress-ring" aria-hidden="true" />
      </span>
      <span class="iris-label">{{ isCanvasPage ? 'Iris 编排' : '助手' }}</span>
    </button>

    <section
      v-else
      class="iris-panel"
      :class="{ 'iris-panel-dock': isCanvasPage }"
      :style="panelInlineStyle"
      role="dialog"
      aria-label="AI 助手"
    >
      <div
        v-if="!isCanvasPage"
        class="iris-resize-handle"
        title="拖动调整面板大小"
        @mousedown="startPanelDrag('resize', $event)"
      />
      <header class="iris-panel-head" :class="{ draggable: !isCanvasPage }" @mousedown="startPanelDrag('move', $event)">
        <span class="iris-orb iris-orb-sm" aria-hidden="true">
          <span class="iris-core" :class="{ 'iris-thinking': busy }" />
        </span>
        <strong>Iris（小映）</strong>
        <span class="iris-state-badge" :data-state="busy ? orbState : 'idle'">
          {{ busy ? ORB_STATE_LABEL[orbState] : '在线' }}
        </span>
        <div class="iris-head-btns" @mousedown.stop>
          <button class="iris-head-btn" type="button" title="历史会话" @click="openHistory">历史</button>
          <button class="iris-head-btn" type="button" title="新会话（保留旧会话）" :disabled="busy" @click="newConversation">新会话</button>
          <button class="iris-close" type="button" aria-label="收起" @click="toggle">×</button>
        </div>
      </header>

      <!-- 历史会话抽屉 -->
      <div v-if="historyOpen" class="iris-history">
        <p v-if="historyRows.length === 0" class="iris-history-empty">还没有历史会话</p>
        <button
          v-for="row in historyRows"
          :key="row.id"
          class="iris-history-item" :disabled="busy"
          type="button"
          :class="{ current: row.id === conversationId }"
          @click="switchConversation(row.id)"
        >
          <span class="iris-history-title">{{ row.title }}</span>
          <span class="iris-history-del" role="button" tabindex="0" aria-label="归档会话" @click.stop="archiveConversation(row.id)">归档</span>
        </button>
      </div>

      <div ref="listEl" class="iris-panel-list">
        <p v-if="lines.length === 0" class="iris-empty">
          {{ isCanvasPage ? '我是画布副驾驶 Iris。可以帮你润色提示词、添加素材/生成节点、连线排版，或一键搭建多步工作流。' : '我是工作台助手 Iris。可以问我：任务进度、素材查找、生成能力怎么用。' }}
        </p>
        <div v-if="lines.length === 0 && metaOk && !limited" class="iris-chips">
          <button v-for="chip in capabilityChips" :key="chip" class="iris-chip" type="button" @click="draft = chip; send()">
            {{ chip }}
          </button>
        </div>
        <div v-for="(line, idx) in lines" :key="idx" class="iris-line" :class="`iris-line-${line.role}`">
          <div class="iris-bubble" @click="onBubbleClick">
            <ul v-if="line.role === 'assistant' && line.tools?.length" class="iris-tools">
              <li v-for="(t, ti) in line.tools" :key="`${t.name}-${ti}`" :class="{ failed: t.status === 'error' }">
                <span class="iris-tool-dot" aria-hidden="true" />
                {{ t.name }} · {{ t.summary || '…' }}
              </li>
            </ul>
            <div v-if="line.action" class="iris-action" :class="{ danger: line.action.danger }" :data-status="line.action.status">
              <strong>{{ line.action.title }}</strong>
              <span class="iris-action-detail">{{ line.action.detail }}</span>
              <div v-if="line.action.status === 'pending'" class="iris-action-btns">
                <button class="iris-act-confirm" type="button" @click="confirmAction(line)">{{ line.action.danger ? '确认（高危）' : '确认执行' }}</button>
                <button class="iris-act-cancel" type="button" @click="cancelAction(line)">取消</button>
              </div>
              <span v-else-if="line.action.status === 'busy'" class="iris-action-state">处理中…</span>
              <span v-else-if="line.action.status === 'confirmed'" class="iris-action-state ok">
                {{ line.action.danger ? '已执行' : `已入队 · 批次 #${line.action.batch_id}` }}
              </span>
              <span v-else-if="line.action.status === 'cancelled'" class="iris-action-state">已取消</span>
              <span v-else class="iris-action-state failed">执行失败，可重新发起</span>
            </div>
            <div v-if="line.plan" class="iris-plan" :data-status="line.plan.status">
              <strong class="iris-plan-title">计划 · {{ line.plan.goal || line.plan.plan_id }}</strong>
              <ol class="iris-plan-steps">
                <li v-for="s in line.plan.steps" :key="s.step_no" :class="{ done: s.status === 'done', failed: s.status === 'failed', skipped: s.status === 'skipped', running: s.status === 'running' }">
                  <span class="iris-plan-no">{{ s.step_no }}</span>
                  <span class="iris-plan-type" :data-type="s.step_type">{{ STEP_TYPE_LABEL[s.step_type] ?? s.step_type }}</span>
                  <span class="iris-plan-name">{{ s.title || s.tool || s.step_type }}</span>
                  <span class="iris-plan-status">{{ STEP_STATUS_LABEL[s.status] ?? s.status }}</span>
                  <span v-if="s.status === 'awaiting_confirmation' && s.result?.action_id" class="iris-step-confirm">
                    <button
                      class="iris-act-confirm"
                      type="button"
                      :disabled="stepActionBusy === s.result.action_id"
                      @click="confirmPlanStepAction(line, Number(s.result.action_id), true)"
                    >确认</button>
                    <button
                      class="iris-act-cancel"
                      type="button"
                      :disabled="stepActionBusy === s.result.action_id"
                      @click="confirmPlanStepAction(line, Number(s.result.action_id), false)"
                    >取消</button>
                  </span>
                </li>
              </ol>
              <div class="iris-plan-btns">
                <button v-if="line.plan.status === 'awaiting_approval'" class="iris-act-confirm" type="button" :disabled="line.plan.busy" @click="planOp(line, 'start')">开始执行</button>
                <button v-if="line.plan.status === 'running'" class="iris-act-cancel" type="button" :disabled="line.plan.busy" @click="planOp(line, 'pause')">暂停</button>
                <button v-if="line.plan.status === 'paused'" class="iris-act-confirm" type="button" :disabled="line.plan.busy" @click="planOp(line, 'resume')">恢复</button>
                <button v-if="!['done', 'failed', 'cancelled'].includes(line.plan.status)" class="iris-act-cancel" type="button" :disabled="line.plan.busy" @click="planOp(line, 'cancel')">终止</button>
              </div>
              <span v-if="line.plan.status === 'done'" class="iris-action-state ok">计划已完成</span>
              <span v-else-if="line.plan.status === 'failed'" class="iris-action-state failed">计划已停止（失败策略：{{ line.plan.failure_policy }}）</span>
              <span v-else-if="line.plan.status === 'cancelled'" class="iris-action-state">计划已终止</span>
            </div>
            <div v-if="line.role === 'assistant'" class="iris-text iris-md" v-html="renderAssistantMarkdown(line.content)" />
            <span v-else class="iris-text">{{ line.content }}</span>
          </div>
        </div>
        <div v-if="errorText" class="iris-error-row">
          <p class="iris-error">{{ errorText }}</p>
          <button v-if="lastError && !limited" class="iris-retry" type="button" @click="retryLast">重试</button>
        </div>
      </div>

      <footer class="iris-panel-foot">
        <div v-if="attachedResources.length || (isCanvasPage && ctxStore.canvasSnapshot?.selected_node_ids.length)" class="iris-context-bar">
          <span
            v-if="isCanvasPage && ctxStore.canvasSnapshot?.selected_node_ids.length"
            class="iris-ctx-pill"
            :class="{ muted: !linkCanvasSelection }"
            @click="linkCanvasSelection = !linkCanvasSelection"
          >
            {{ linkCanvasSelection ? `已关联 ${ctxStore.canvasSnapshot.selected_node_ids.length} 个选中节点` : '已忽略选中节点（点击恢复）' }}
          </span>
          <span v-for="att in attachedResources" :key="att.id" class="iris-ctx-pill" :title="att.filename">
            {{ att.mediaType === 'video' ? '视频' : att.mediaType === 'image' ? '图片' : '素材' }} #{{ att.id }}
            <button type="button" class="iris-ctx-x" @click="removeAttachment(att.id)">×</button>
          </span>
        </div>
        <small v-if="attachedResources.length || (isCanvasPage && linkCanvasSelection && ctxStore.canvasSnapshot?.selected_nodes.some(n => n.resource_id))"
          class="iris-quota">看图写词会把附件或关联图片的缩略图发送给小映模型，优先使用附件。</small>
        <p v-if="limited" class="iris-limit">
          今天聊得有点多，{{ retryAfterMin || 60 }} 分钟后再来；已提交的任务不受影响。
        </p>
        <div v-else-if="rateLimit && rateLimit.limit_per_hour > 0" class="iris-quota" aria-hidden="true">
          本小时 {{ rateLimit.turns_used }}/{{ rateLimit.limit_per_hour }}
        </div>
        <div class="iris-input-row">
          <button class="iris-attach-btn" type="button" title="从素材库选择图片/视频" :disabled="busy || !metaOk || limited" @click="pickerOpen = true">＋</button>
          <textarea
            v-model="draft"
            class="iris-input"
            :placeholder="busy ? 'Iris 正在处理…' : limited ? '已达本小时上限，稍后再来' : '问点什么，Enter 发送（支持粘贴图片）'"
            rows="1"
            :disabled="busy || !metaOk || limited"
            @keydown="onKeydown"
            @paste="onInputPaste"
          />
          <button class="iris-send" type="button" :disabled="busy || limited || !draft.trim() || !metaOk" @click="send">发送</button>
        </div>
      </footer>
    </section>

    <AssetPicker :open="pickerOpen" media-type="image" multiple @close="pickerOpen = false" @select="onPickAssets" />
    <MediaViewer :open="!!previewOutput" :output="previewOutput" @close="previewOutput = null" />
  </div>
</template>

<style scoped>
.iris-fab-wrap {
  position: fixed;
  right: 24px;
  bottom: 24px;
  z-index: 1200;
  transition: opacity 0.25s ease;
}

/* F 期移动端：滚动时隐藏，静止 1.5s 复现（docs/v4 §4.7） */
.iris-fab-wrap.hidden {
  opacity: 0;
  pointer-events: none;
}

/* F 期进度弧：Plan Run 执行中套在悬浮球外缘（docs/v4 §2.4） */
.iris-progress-ring {
  position: absolute;
  inset: -5px;
  border-radius: 50%;
  border: 2px dashed color-mix(in srgb, var(--ws-primary, #a7d8d1) 80%, transparent);
  animation: iris-spin 2.4s linear infinite;
}

@keyframes iris-spin {
  to { transform: rotate(360deg); }
}

.iris-fab {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 4px;
  padding: 8px 10px;
  border: 1px solid var(--ws-border, #363b3e);
  border-radius: 18px;
  background: color-mix(in srgb, var(--ws-bg-elevated, #1c1f21) 88%, transparent);
  color: var(--ws-text, #f1f3f3);
  cursor: pointer;
  backdrop-filter: blur(10px);
  transition: border-color 0.2s ease, transform 0.2s ease;
}

.iris-fab:hover {
  border-color: var(--ws-primary, #a7d8d1);
  transform: translateY(-2px);
}

.iris-orb {
  position: relative;
  display: block;
  width: v-bind(orbSize);
  height: v-bind(orbSize);
  border-radius: 50%;
  overflow: hidden;
  background: radial-gradient(circle at 32% 28%, #eafffb 0%, #a7d8d1 38%, #5fa6c9 68%, #1d2b32 100%);
  box-shadow: 0 0 12px color-mix(in srgb, var(--ws-primary, #a7d8d1) 55%, transparent);
}

.iris-orb-sm {
  width: 22px;
  height: 22px;
}

.iris-core {
  position: absolute;
  inset: 0;
  margin: auto;
  width: 42%;
  height: 42%;
  border-radius: 50%;
  background: radial-gradient(circle, #f5fdff 0%, rgba(234, 255, 251, 0.55) 45%, transparent 70%);
  animation: iris-breathe 3.4s ease-in-out infinite;
}

.iris-thinking {
  animation: iris-breathe 0.9s ease-in-out infinite;
}

.iris-arc {
  position: absolute;
  inset: 12%;
  border-radius: 50%;
  border: 2px solid transparent;
}

.iris-arc-a {
  border-top-color: rgba(255, 255, 255, 0.75);
  animation: iris-spin 12s linear infinite;
}

.iris-arc-b {
  inset: 20%;
  border-bottom-color: rgba(255, 255, 255, 0.5);
  animation: iris-spin-rev 18s linear infinite;
}

@keyframes iris-breathe {
  0%, 100% { transform: scale(1); opacity: 0.9; }
  50% { transform: scale(1.15); opacity: 1; }
}

@keyframes iris-spin {
  to { transform: rotate(360deg); }
}

@keyframes iris-spin-rev {
  to { transform: rotate(-360deg); }
}

.iris-label {
  font-size: 12px;
  line-height: 1;
}

.iris-panel {
  display: flex;
  flex-direction: column;
  width: 380px;
  height: 560px;
  max-height: calc(100vh - 48px);
  border: 1px solid var(--ws-border, #363b3e);
  border-radius: 20px;
  overflow: hidden;
  background: color-mix(in srgb, var(--ws-bg-elevated, #1c1f21) 94%, transparent);
  color: var(--ws-text, #f1f3f3);
  box-shadow: 0 18px 48px rgba(0, 0, 0, 0.45);
  backdrop-filter: blur(14px);
}

.iris-panel-head {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 14px 16px;
  border-bottom: 1px solid var(--ws-border, #363b3e);
}

.iris-panel-head strong {
  flex: 0 0 auto;
}

/* F 期状态徽标（docs/v4 §2.4 状态机） */
.iris-state-badge {
  flex: 1;
  margin-left: 8px;
  font-size: 11px;
  color: var(--ws-text-muted, #bdc4c7);
  white-space: nowrap;
}

.iris-head-btns {
  display: flex;
  align-items: center;
  gap: 6px;
}

.iris-head-btn {
  border: 1px solid var(--ws-border, #363b3e);
  border-radius: 8px;
  background: transparent;
  color: var(--ws-text-muted, #bdc4c7);
  font-size: 12px;
  padding: 3px 8px;
  cursor: pointer;
}

.iris-head-btn:hover {
  color: var(--ws-text, #f1f3f3);
  border-color: var(--ws-primary, #a7d8d1);
}

.iris-close {
  border: none;
  background: transparent;
  color: var(--ws-text-muted, #bdc4c7);
  font-size: 20px;
  line-height: 1;
  cursor: pointer;
}

.iris-close:hover {
  color: var(--ws-text, #f1f3f3);
}

/* F 期历史会话抽屉（docs/v4 §4.6） */
.iris-history {
  display: flex;
  flex-direction: column;
  gap: 4px;
  max-height: 180px;
  overflow-y: auto;
  padding: 8px 12px;
  border-bottom: 1px solid var(--ws-border, #363b3e);
  background: color-mix(in srgb, var(--ws-sidebar, #191c1e) 60%, transparent);
}

.iris-history-empty {
  margin: 0;
  font-size: 12px;
  color: var(--ws-text-muted, #bdc4c7);
}

.iris-history-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 5px 8px;
  border: none;
  border-radius: 8px;
  background: transparent;
  color: var(--ws-text, #f1f3f3);
  font-size: 12px;
  text-align: left;
  cursor: pointer;
}

.iris-history-item:hover {
  background: var(--ws-selected, #303c3b);
}

.iris-history-item.current {
  color: var(--ws-primary, #a7d8d1);
}

.iris-history-title {
  flex: 1;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.iris-history-del {
  flex: none;
  font-size: 11px;
  color: var(--ws-text-muted, #bdc4c7);
}

.iris-history-del:hover {
  color: var(--ws-danger, #ff7f91);
}

.iris-panel-list {
  flex: 1;
  overflow-y: auto;
  padding: 16px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

/* F 期能力卡示例（docs/v4 §4.8 空状态） */
.iris-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 4px;
}

.iris-chip {
  padding: 6px 12px;
  border: 1px solid var(--ws-border, #363b3e);
  border-radius: 999px;
  background: transparent;
  color: var(--ws-text-muted, #bdc4c7);
  font-size: 12px;
  cursor: pointer;
}

.iris-chip:hover {
  color: var(--ws-primary, #a7d8d1);
  border-color: var(--ws-primary, #a7d8d1);
}

.iris-empty {
  font-size: 13px;
  color: var(--ws-text-muted, #bdc4c7);
  text-align: center;
  margin-top: 40px;
}

.iris-line {
  display: flex;
}

.iris-line-user {
  justify-content: flex-end;
}

.iris-bubble {
  max-width: 86%;
  padding: 8px 12px;
  border-radius: 14px;
  background: color-mix(in srgb, var(--ws-surface, #202325) 92%, transparent);
  border: 1px solid var(--ws-border, #363b3e);
  font-size: 13px;
  line-height: 1.55;
  word-break: break-word;
}

.iris-line-user .iris-bubble {
  background: color-mix(in srgb, var(--ws-primary, #a7d8d1) 26%, var(--ws-surface, #202325));
  border-color: color-mix(in srgb, var(--ws-primary, #a7d8d1) 45%, transparent);
}

.iris-tools {
  list-style: none;
  margin: 0 0 6px;
  padding: 0;
  font-size: 11px;
  color: var(--ws-text-muted, #bdc4c7);
}

.iris-tools li {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 2px 0;
}

.iris-tools li.failed {
  color: var(--ws-danger, #ff7f91);
}

.iris-tool-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--ws-success, #56d6a1);
  flex: none;
}

.iris-tools li.failed .iris-tool-dot {
  background: var(--ws-danger, #ff7f91);
}

/* 确认卡（action 事件）：参数摘要 + 确认/取消 */
.iris-action {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin-bottom: 8px;
  padding: 10px 12px;
  border: 1px solid var(--ws-border, #363b3e);
  border-radius: 12px;
  background: color-mix(in srgb, var(--ws-surface, #202325) 85%, transparent);
  font-size: 12px;
}

/* ---- E 期高危确认卡（docs/v4 §4.4 高危逐条确认） ---- */
.iris-action.danger {
  border-color: color-mix(in srgb, var(--ws-danger, #ff7f91) 55%, var(--ws-border, #363b3e));
  background: color-mix(in srgb, var(--ws-danger, #ff7f91) 8%, var(--ws-surface, #202325));
}
.iris-action.danger strong {
  color: var(--ws-danger, #ff7f91);
}

/* ---- D 期计划卡（docs/v4 §3.5） ---- */
.iris-plan {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin-bottom: 8px;
  padding: 10px 12px;
  border: 1px solid color-mix(in srgb, var(--ws-primary, #a7d8d1) 35%, var(--ws-border, #363b3e));
  border-radius: 12px;
  background: color-mix(in srgb, var(--ws-surface, #202325) 85%, transparent);
  font-size: 12px;
}

.iris-plan-title {
  font-size: 12px;
  color: var(--ws-text, #f1f3f3);
}

.iris-plan-steps {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 4px;
  max-height: 180px;
  overflow-y: auto;
}

.iris-plan-steps li {
  display: flex;
  align-items: center;
  gap: 6px;
  color: var(--ws-text-muted, #bdc4c7);
}

.iris-plan-steps li.done .iris-plan-status { color: var(--ws-success, #56d6a1); }
.iris-plan-steps li.failed .iris-plan-status { color: var(--ws-danger, #ff7f91); }
.iris-plan-steps li.skipped { opacity: 0.55; }
.iris-plan-steps li.running .iris-plan-status { color: var(--ws-info, #69c7ff); }

.iris-plan-no {
  min-width: 16px;
  color: var(--ws-text-muted, #bdc4c7);
  font-variant-numeric: tabular-nums;
}

.iris-plan-type {
  font-size: 10px;
  padding: 1px 6px;
  border-radius: 8px;
  background: color-mix(in srgb, var(--ws-primary, #a7d8d1) 18%, transparent);
  color: var(--ws-primary, #a7d8d1);
}

.iris-plan-name {
  flex: 1;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--ws-text, #f1f3f3);
}

.iris-plan-status { font-size: 11px; }

.iris-plan-btns {
  display: flex;
  gap: 8px;
}

.iris-action-detail {
  color: var(--ws-text-muted, #bdc4c7);
  font-size: 11px;
}

.iris-action-btns {
  display: flex;
  gap: 8px;
}

.iris-act-confirm,
.iris-act-cancel {
  padding: 4px 14px;
  border: 1px solid var(--ws-border, #363b3e);
  border-radius: 8px;
  background: transparent;
  color: var(--ws-text, #f1f3f3);
  font-size: 12px;
  cursor: pointer;
}

.iris-act-confirm {
  background: var(--ws-primary, #a7d8d1);
  border-color: var(--ws-primary, #a7d8d1);
  color: #1d2b32;
  font-weight: 600;
}

.iris-act-confirm:disabled,
.iris-act-cancel:disabled {
  opacity: 0.5;
  cursor: default;
}

.iris-action-state.ok {
  color: var(--ws-success, #56d6a1);
}

.iris-action-state.failed {
  color: var(--ws-danger, #ff7f91);
}

.iris-action[data-status='cancelled'] {
  opacity: 0.65;
}

.iris-error {
  font-size: 12px;
  color: var(--ws-danger, #ff7f91);
}

/* F 期错误行：文案 + 重试按钮（docs/v4 §4.3 错误卡） */
.iris-error-row {
  display: flex;
  align-items: center;
  gap: 8px;
}

.iris-retry {
  padding: 3px 10px;
  border: 1px solid var(--ws-danger, #ff7f91);
  border-radius: 8px;
  background: transparent;
  color: var(--ws-danger, #ff7f91);
  font-size: 12px;
  cursor: pointer;
}

.iris-retry:hover {
  background: color-mix(in srgb, var(--ws-danger, #ff7f91) 15%, transparent);
}

/* F 期限流提示条与配额角标（docs/v4 §4.3/§5.9） */
.iris-limit {
  flex: 1;
  margin: 0 0 6px;
  padding: 6px 10px;
  border: 1px solid var(--ws-warning, #f2bd62);
  border-radius: 8px;
  color: var(--ws-warning, #f2bd62);
  font-size: 12px;
}

.iris-quota {
  position: absolute;
  top: -22px;
  right: 2px;
  font-size: 11px;
  color: var(--ws-text-muted, #bdc4c7);
}

.iris-panel-foot {
  position: relative;
  display: flex;
  gap: 8px;
  padding: 12px;
  border-top: 1px solid var(--ws-border, #363b3e);
}

.iris-input {
  flex: 1;
  resize: none;
  border: 1px solid var(--ws-border, #363b3e);
  border-radius: 10px;
  background: color-mix(in srgb, var(--ws-bg, #151719) 85%, transparent);
  color: var(--ws-text, #f1f3f3);
  font-size: 13px;
  padding: 8px 10px;
  font-family: inherit;
}

.iris-input:focus {
  outline: none;
  border-color: var(--ws-primary, #a7d8d1);
}

.iris-send {
  border: none;
  border-radius: 10px;
  padding: 0 14px;
  background: var(--ws-primary, #a7d8d1);
  color: #10201f;
  font-size: 13px;
  cursor: pointer;
}

.iris-send:disabled {
  opacity: 0.5;
  cursor: default;
}

@media (max-width: 767px) {
  .iris-fab-wrap {
    right: 14px;
    bottom: calc(78px + var(--safe-bottom, 0px)); /* 避开移动端底部 tab 与安全区 */
  }

  /* 移动端：面板改为全屏抽屉，并随 visualViewport 适配软键盘 */
  .iris-panel {
    position: fixed;
    inset: 0;
    width: 100vw;
    height: var(--iris-vvh, 100dvh);
    max-height: none;
    border-radius: 0;
    border: 0;
    padding-top: var(--safe-top, 0px);
    padding-bottom: var(--safe-bottom, 0px);
  }

  .iris-history {
    max-height: 36vh;
  }

  .iris-panel-list {
    padding: 12px;
  }

  .iris-line-user .iris-bubble,
  .iris-bubble {
    max-width: 92%;
  }

  .iris-action-btns {
    flex-wrap: wrap;
  }

  .iris-act-confirm,
  .iris-act-cancel {
    flex: 1 1 auto;
    padding: 8px 12px;
  }
}

@media (prefers-reduced-motion: reduce) {
  .iris-core, .iris-arc-a, .iris-arc-b {
    animation: none;
  }

  /* F 期：无障碍——进度环与隐藏过渡也一并关闭 */
  .iris-progress-ring {
    animation: none;
  }

  .iris-fab-wrap {
    transition: none;
  }
}
/* ---- Phase 3/4: 画布右侧停靠栏、可拖拽缩放、Markdown 实体芯片与附件条 ---- */
.iris-fab-wrap.is-canvas-dock {
  right: 0;
  bottom: 0;
  top: 0;
  display: flex;
  align-items: center;
  pointer-events: none;
}
.iris-fab-wrap.is-canvas-dock > * {
  pointer-events: auto;
}
.iris-fab-wrap.is-canvas-dock.dock-open {
  align-items: stretch;
}
.iris-dock-tab {
  border-radius: 14px 0 0 14px !important;
  padding: 10px 12px !important;
  box-shadow: -4px 4px 18px rgba(0, 0, 0, 0.28);
}
.iris-panel-dock {
  width: 376px !important;
  height: 100% !important;
  max-height: none !important;
  border-radius: 0 !important;
  border-right: none !important;
  border-top: none !important;
  border-bottom: none !important;
}
.iris-resize-handle {
  position: absolute;
  top: 0;
  left: 0;
  width: 14px;
  height: 14px;
  cursor: nwse-resize;
  z-index: 4;
}
.iris-panel-head.draggable {
  cursor: move;
  user-select: none;
}
.iris-md :deep(.iris-md-p) {
  margin: 0 0 6px;
  line-height: 1.55;
}
.iris-md :deep(.iris-md-p:last-child) {
  margin-bottom: 0;
}
.iris-md :deep(.iris-md-h) {
  margin: 8px 0 4px;
  font-size: 13px;
  font-weight: 600;
}
.iris-md :deep(.iris-md-list) {
  margin: 4px 0 6px;
  padding-left: 18px;
}
.iris-md :deep(.iris-inline-code) {
  padding: 1px 5px;
  border-radius: 4px;
  background: rgba(255, 255, 255, 0.08);
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 12px;
}
.iris-md :deep(.iris-code-block) {
  margin: 6px 0;
  padding: 8px 10px;
  border-radius: 8px;
  background: rgba(0, 0, 0, 0.35);
  overflow-x: auto;
  font-size: 12px;
  line-height: 1.45;
}
.iris-md :deep(.iris-entity-chip) {
  display: inline-flex;
  align-items: center;
  padding: 1px 7px;
  margin: 0 2px;
  border-radius: 999px;
  border: 1px solid rgba(130, 177, 255, 0.45);
  background: rgba(130, 177, 255, 0.14);
  color: #a8cbff;
  font-size: 12px;
  cursor: pointer;
}
.iris-md :deep(.iris-entity-chip:hover) {
  background: rgba(130, 177, 255, 0.28);
}
.iris-step-confirm {
  display: inline-flex;
  gap: 4px;
  margin-left: auto;
}
.iris-context-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 6px;
  width: 100%;
}
.iris-ctx-pill {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 11px;
  background: rgba(130, 177, 255, 0.16);
  color: #cfe0ff;
  border: 1px solid rgba(130, 177, 255, 0.35);
  cursor: pointer;
}
.iris-ctx-pill.muted {
  opacity: 0.55;
  text-decoration: line-through;
}
.iris-ctx-x {
  background: none;
  border: none;
  color: inherit;
  cursor: pointer;
  padding: 0 2px;
  font-size: 12px;
}
.iris-input-row {
  display: flex;
  align-items: flex-end;
  gap: 6px;
  width: 100%;
}
.iris-attach-btn {
  flex: 0 0 auto;
  width: 30px;
  height: 30px;
  border-radius: 8px;
  border: 1px solid rgba(255, 255, 255, 0.14);
  background: rgba(255, 255, 255, 0.05);
  color: inherit;
  cursor: pointer;
  font-size: 16px;
  line-height: 1;
}
.iris-attach-btn:hover:not(:disabled) {
  background: rgba(255, 255, 255, 0.12);
}
</style>
