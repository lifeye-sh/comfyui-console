<script setup lang="ts">
/**
 * V4.1 AI 助手悬浮球 + 对话面板（B 期）。
 * docs/v4-ai-assistant-product-plan.md §4 交互/§5.4 SSE：
 * - meta 探测（未启用 404 → 不渲染入口）；
 * - localStorage 恢复最近会话；消息列表 + SSE 流式回答 + 工具过程提示；
 * - 玻璃拟态 token（--ws-*）；移动端全宽；prefers-reduced-motion 关动画。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, onUnmounted, ref } from 'vue'
import {
  assistantApi,
  streamAssistantMessage,
  type AssistantActionPayload,
  type AssistantMessage,
  type AssistantPlanPayload,
  type AssistantPlanStep,
  type AssistantToolTrace,
} from '@/api/modules'

const props = defineProps<{ size?: number }>()

const open = ref(false)
const orbSize = computed(() => `${props.size ?? 56}px`)
const metaOk = ref(false)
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

const CONTEXT_PAGE = typeof window !== 'undefined' ? window.location.hash.replace(/^#/, '') : ''

function toggle(): void {
  open.value = !open.value
  if (open.value) {
    void bootstrap()
  } else {
    historyOpen.value = false
  }
}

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
  conversationId.value = id
  localStorage.setItem('cc_assistant_conversation', String(id))
  historyOpen.value = false
  lines.value = []
  void loadHistory()
}

async function archiveConversation(id: number): Promise<void> {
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
  lines.value = []
  errorText.value = ''
  lastError.value = null
  limited.value = false
  await createConversation()
}

/** 能力卡示例（docs/v4 §4.8：按当前页面动态挑选，点击直接发送）。 */
const CAPABILITY_SUGGESTIONS: { match: RegExp; items: string[] }[] = [
  { match: /assets|素材/, items: ['找一下最近上传的竖图', '把回收站的素材恢复'] },
  { match: /tasks|batches|任务/, items: ['昨天那批任务跑完了吗', '看看失败的失败原因'] },
  { match: /settings|配置|generation-config/, items: ['看看生成配置最近有没有改动', '现在启用了哪些生成能力'] },
]
const capabilityChips = computed<string[]>(() => {
  for (const rule of CAPABILITY_SUGGESTIONS) {
    if (rule.match.test(CONTEXT_PAGE)) return [...rule.items, '你能做什么？']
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
    conversationId.value = saved > 0 ? saved : await createConversation()
  }
  if (lines.value.length === 0) await loadHistory()
}

async function createConversation(): Promise<number> {
  const conv = await assistantApi.createConversation('AI 助手')
  conversationId.value = conv.id
  localStorage.setItem('cc_assistant_conversation', String(conv.id))
  return conv.id
}

async function loadHistory(): Promise<void> {
  if (!conversationId.value) return
  try {
    const rows: AssistantMessage[] = await assistantApi.messages(conversationId.value, { limit: 50 })
    lines.value = rows
      .filter((r) => r.role !== 'system')
      .map((r) => ({
        role: r.role === 'user' ? 'user' : 'assistant',
        content: r.content,
        tools: (r.meta as { trace?: AssistantToolTrace[] })?.trace,
      }))
    void scrollBottom()
  } catch {
    lines.value = []
  }
}

async function send(): Promise<void> {
  const content = draft.value.trim()
  if (!content || busy.value || !conversationId.value || limited.value) return
  draft.value = ''
  busy.value = true
  orbState.value = 'thinking'
  errorText.value = ''
  lastError.value = null
  lines.value.push({ role: 'user', content })
  const reply: ChatLine = { role: 'assistant', content: '', tools: [] }
  lines.value.push(reply)
  void scrollBottom()

  aborter = new AbortController()
  const patch = (fn: () => void) => {
    fn()
    void scrollBottom()
  }
  try {
    await streamAssistantMessage(
      conversationId.value,
      { content, context_page: CONTEXT_PAGE.slice(0, 200) },
      {
        onMeta: (p) => {
          if (p && typeof p.turns_used === 'number' && rateLimit.value) {
            rateLimit.value.turns_used = p.turns_used
          }
        },
        onTool: (t) => patch(() => { orbState.value = 'acting'; reply.tools?.push(t) }),
        onAction: (a) => patch(() => { orbState.value = 'attention'; reply.action = toActionCard(a) }),
        onPlan: (p) => patch(() => {
          orbState.value = 'attention'
          reply.plan = toPlanCard(p)
          const runnable = p.steps.filter((s) => s.step_type !== 'deliver').length
          planProgress.value = { done: 0, total: runnable }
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
  } catch (err) {
    errorText.value = err instanceof Error ? err.message : '连接中断，请重试'
    lastError.value = { message: errorText.value, retryContent: content }
  } finally {
    busy.value = false
    orbState.value = 'idle'
    aborter = null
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
  'edit_settings', 'save_user', 'resubmit_task',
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

onMounted(() => {
  lastScrollY = window.scrollY
  window.addEventListener('scroll', onWindowScroll, { passive: true })
})

onUnmounted(() => {
  window.removeEventListener('scroll', onWindowScroll)
  if (hideTimer !== null) window.clearTimeout(hideTimer)
})
</script>

<template>
  <div class="iris-fab-wrap" :class="{ hidden: fabHidden && !open }">
    <button
      v-if="!open"
      class="iris-fab"
      type="button"
      aria-label="打开 AI 助手"
      @click="toggle"
    >
      <span class="iris-orb" aria-hidden="true">
        <span class="iris-core" />
        <span class="iris-arc iris-arc-a" />
        <span class="iris-arc iris-arc-b" />
        <!-- F 期进度弧：Plan Run 执行中显示（docs/v4 §2.4） -->
        <span v-if="orbState === 'acting'" class="iris-progress-ring" aria-hidden="true" />
      </span>
      <span class="iris-label">助手</span>
    </button>

    <section v-else class="iris-panel" role="dialog" aria-label="AI 助手">
      <header class="iris-panel-head">
        <span class="iris-orb iris-orb-sm" aria-hidden="true">
          <span class="iris-core" :class="{ 'iris-thinking': busy }" />
        </span>
        <strong>Iris（小映）</strong>
        <span class="iris-state-badge" :data-state="busy ? orbState : 'idle'">
          {{ busy ? ORB_STATE_LABEL[orbState] : '在线' }}
        </span>
        <div class="iris-head-btns">
          <button class="iris-head-btn" type="button" title="历史会话" @click="openHistory">历史</button>
          <button class="iris-head-btn" type="button" title="新会话（保留旧会话）" @click="newConversation">新会话</button>
          <button class="iris-close" type="button" aria-label="收起" @click="toggle">×</button>
        </div>
      </header>

      <!-- 历史会话抽屉（docs/v4 §4.6） -->
      <div v-if="historyOpen" class="iris-history">
        <p v-if="historyRows.length === 0" class="iris-history-empty">还没有历史会话</p>
        <button
          v-for="row in historyRows"
          :key="row.id"
          class="iris-history-item"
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
          我是工作台助手 Iris。可以问我：任务进度、素材查找、生成能力怎么用。
        </p>
        <!-- 能力卡示例（docs/v4 §4.8：按当前页面动态挑选，点击直接发送） -->
        <div v-if="lines.length === 0 && metaOk && !limited" class="iris-chips">
          <button v-for="chip in capabilityChips" :key="chip" class="iris-chip" type="button" @click="draft = chip; send()">
            {{ chip }}
          </button>
        </div>
        <div v-for="(line, idx) in lines" :key="idx" class="iris-line" :class="`iris-line-${line.role}`">
          <div class="iris-bubble">
            <ul v-if="line.role === 'assistant' && line.tools?.length" class="iris-tools">
              <li v-for="t in line.tools" :key="`${t.name}-${t.elapsed_ms ?? 0}`" :class="{ failed: t.status === 'error' }">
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
            <span class="iris-text">{{ line.content }}</span>
          </div>
        </div>
        <div v-if="errorText" class="iris-error-row">
          <p class="iris-error">{{ errorText }}</p>
          <button v-if="lastError && !limited" class="iris-retry" type="button" @click="retryLast">重试</button>
        </div>
      </div>

      <footer class="iris-panel-foot">
        <!-- 限流提示条（docs/v4 §4.3：人话原因 + 可恢复时机） -->
        <p v-if="limited" class="iris-limit">
          今天聊得有点多，{{ retryAfterMin || 60 }} 分钟后再来；已提交的任务不受影响。
        </p>
        <div v-else-if="rateLimit && rateLimit.limit_per_hour > 0" class="iris-quota" aria-hidden="true">
          本小时 {{ rateLimit.turns_used }}/{{ rateLimit.limit_per_hour }}
        </div>
        <textarea
          v-model="draft"
          class="iris-input"
          :placeholder="busy ? 'Iris 正在处理…' : limited ? '已达本小时上限，稍后再来' : '问点什么，Enter 发送'"
          rows="1"
          :disabled="busy || !metaOk || limited"
          @keydown="onKeydown"
        />
        <button class="iris-send" type="button" :disabled="busy || limited || !draft.trim() || !metaOk" @click="send">发送</button>
      </footer>
    </section>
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

@media (max-width: 480px) {
  .iris-fab-wrap {
    right: 16px;
    bottom: 76px; /* 避开移动端底部 tab */
  }

  /* F 期移动端：面板改为全屏 inset 抽屉（docs/v4 §4.7 验收 375px） */
  .iris-panel {
    right: -12px;
    position: fixed;
    width: calc(100vw - 32px);
    height: calc(100vh - 96px);
  }

  .iris-history {
    max-height: 30vh;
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
</style>
