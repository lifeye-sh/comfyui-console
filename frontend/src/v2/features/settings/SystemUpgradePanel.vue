<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { useMessage } from 'naive-ui'
import {
  systemUpgradeApi,
  type UpgradePreflight,
  type UpgradeReleasesResult,
  type UpgradeStatusResult,
} from '@/api/modules'
import GlassCard from '@/v2/components/GlassCard.vue'
import GlassDrawer from '@/v2/components/GlassDrawer.vue'
import StatusBadge from '@/v2/components/StatusBadge.vue'
import V2Button from '@/v2/components/V2Button.vue'
import V2Field from '@/v2/components/V2Field.vue'

const message = useMessage()

const loading = ref(false)
const checking = ref(false)
const starting = ref(false)
const rollingBack = ref(false)
const savingConfig = ref(false)
const configDrawerOpen = ref(false)
const confirmOpen = ref(false)
const forceBusy = ref(false)
const copiedCli = ref(false)
const reconnecting = ref(false)

const releaseData = ref<UpgradeReleasesResult | null>(null)
const statusData = ref<UpgradeStatusResult | null>(null)
const preflightData = ref<UpgradePreflight | null>(null)
const targetTag = ref('')
const customTag = ref('')

const cfgForm = reactive({
  backend_repo: 'cloners/comfyui-console-backend',
  frontend_repo: 'cloners/comfyui-console-frontend',
  github_repo: 'lifeye-sh/comfyui-console',
  registry_mirror: '',
  auto_check_enabled: true,
})

let pollTimer: ReturnType<typeof setTimeout> | null = null

const effectiveTag = computed(() => customTag.value.trim() || targetTag.value.trim() || releaseData.value?.latest_version || 'latest')
const state = computed(() => statusData.value?.state)
const inProgress = computed(() => Boolean(state.value?.in_progress))
const updaterAvailable = computed(() => Boolean(statusData.value?.updater_available ?? releaseData.value?.updater_available))

const selectedRelease = computed(() =>
  (releaseData.value?.releases || []).find((r) => r.tag === effectiveTag.value || r.version === effectiveTag.value) || null,
)

const PHASE_STEPS = [
  { key: 'starting', label: '准备升级' },
  { key: 'pulling', label: '拉取镜像' },
  { key: 'migrating', label: '数据库迁移' },
  { key: 'recreating', label: '重建服务' },
  { key: 'verifying', label: '健康校验' },
  { key: 'succeeded', label: '完成' },
]

function stepState(stepKey: string): 'done' | 'active' | 'pending' | 'error' {
  const cur = state.value?.phase || 'idle'
  if (cur === 'succeeded') return 'done'
  if (cur === 'failed' || cur === 'rolled_back') {
    const order = PHASE_STEPS.map((s) => s.key)
    const idx = order.indexOf(stepKey)
    return idx === 0 ? 'error' : 'pending'
  }
  const order = PHASE_STEPS.map((s) => s.key)
  const curIdx = order.indexOf(cur)
  const stepIdx = order.indexOf(stepKey)
  if (curIdx < 0) return 'pending'
  if (stepIdx < curIdx) return 'done'
  if (stepIdx === curIdx) return 'active'
  return 'pending'
}

const phaseLabel = computed(() => {
  const map: Record<string, string> = {
    idle: '空闲',
    starting: '正在预检与自动备份数据库…',
    pulling: '正在拉取新版本 Docker 镜像…',
    migrating: '正在临时容器中执行数据库迁移…',
    recreating: '正在按原配置重建并启动新容器…',
    verifying: '正在探测 /health 校验新版就绪…',
    rolling_back: '健康校验未通过，正在自动回退旧版本…',
    succeeded: '升级成功！请刷新页面加载最新前端界面',
    rolled_back: '已回退至上一版本镜像',
    failed: '升级失败，请检查下方日志与备份文件',
  }
  return map[state.value?.phase || 'idle'] || state.value?.phase || '空闲'
})

function syncConfigForm() {
  const c = releaseData.value?.config
  if (!c) return
  cfgForm.backend_repo = c.backend_repo
  cfgForm.frontend_repo = c.frontend_repo
  cfgForm.github_repo = c.github_repo
  cfgForm.registry_mirror = c.registry_mirror
  cfgForm.auto_check_enabled = c.auto_check_enabled
}

async function loadAll(forceRefresh = false) {
  if (forceRefresh) checking.value = true
  else loading.value = true
  try {
    const [rel, st] = await Promise.all([
      systemUpgradeApi.releases(forceRefresh),
      systemUpgradeApi.status(),
    ])
    releaseData.value = rel
    statusData.value = st
    syncConfigForm()
    if (!targetTag.value) {
      targetTag.value = rel.releases.find((r) => r.is_newer)?.tag || rel.latest_version || 'latest'
    }
    if (st.state?.in_progress) schedulePoll()
    if (forceRefresh) {
      if (rel.hub_error) message.warning(rel.hub_error)
      else if (rel.has_update) message.success(`发现可用新版本：v${rel.latest_version}`)
      else message.success(`当前已是最新版本 v${rel.current_version}`)
    }
  } catch (e: any) {
    message.error(e?.response?.data?.detail || e?.message || '检查版本信息失败')
  } finally {
    loading.value = false
    checking.value = false
  }
}

function stopPoll() {
  if (pollTimer) {
    clearTimeout(pollTimer)
    pollTimer = null
  }
}

function schedulePoll() {
  stopPoll()
  pollTimer = setTimeout(async () => {
    try {
      const st = await systemUpgradeApi.status()
      statusData.value = st
      reconnecting.value = false
      if (st.state?.in_progress) {
        schedulePoll()
      } else {
        if (st.state?.phase === 'succeeded') {
          message.success(`系统已升级至 v${st.state.target_version || st.current_version}`)
        } else if (st.state?.phase === 'rolled_back') {
          message.warning('新版本异常，已自动回退至上一版本镜像')
        } else if (st.state?.phase === 'failed') {
          message.error(st.state?.error || '升级失败')
        }
        try {
          releaseData.value = await systemUpgradeApi.releases(true)
        } catch {
          // ignore secondary refresh errors
        }
      }
    } catch {
      // backend 容器重建期间可能短暂 502/断连，保持退避重连等待恢复
      reconnecting.value = true
      schedulePoll()
    }
  }, 2500)
}

async function openUpgradeConfirm() {
  forceBusy.value = false
  try {
    preflightData.value = await systemUpgradeApi.preflight()
  } catch {
    preflightData.value = null
  }
  confirmOpen.value = true
}

async function confirmStartUpgrade() {
  if (starting.value) return
  starting.value = true
  try {
    await systemUpgradeApi.start({
      target_version: effectiveTag.value,
      force_when_busy: forceBusy.value,
    })
    confirmOpen.value = false
    message.info('已启动自动化升级，请勿关闭电源，页面将实时追踪进度')
    statusData.value = await systemUpgradeApi.status()
    schedulePoll()
  } catch (e: any) {
    const detail = e?.response?.data?.detail
    const msg = typeof detail === 'string' ? detail : detail?.message || e?.message || '启动升级失败'
    message.error(msg)
    if (e?.response?.status === 409 && detail?.total_busy > 0) {
      preflightData.value = {
        busy_tasks: detail.busy_tasks || 0,
        busy_renders: detail.busy_renders || 0,
        total_busy: detail.total_busy || 0,
        can_upgrade_cleanly: false,
        warning: msg,
      }
    }
  } finally {
    starting.value = false
  }
}

async function triggerRollback() {
  const prev = state.value?.previous_version || '上一版本'
  if (!confirm(`确认将服务端与前端镜像回滚至 ${prev}？`)) return
  rollingBack.value = true
  try {
    await systemUpgradeApi.rollback()
    message.info('已发起镜像回滚，正在恢复服务…')
    statusData.value = await systemUpgradeApi.status()
    schedulePoll()
  } catch (e: any) {
    const detail = e?.response?.data?.detail
    message.error(typeof detail === 'string' ? detail : detail?.message || '触发回滚失败')
  } finally {
    rollingBack.value = false
  }
}

async function saveConfig() {
  savingConfig.value = true
  try {
    await systemUpgradeApi.saveConfig({ ...cfgForm })
    configDrawerOpen.value = false
    message.success('升级源配置已保存')
    await loadAll(true)
  } catch (e: any) {
    message.error(e?.response?.data?.detail || '保存升级配置失败')
  } finally {
    savingConfig.value = false
  }
}

async function copyCli() {
  const txt = statusData.value?.cli_guide || releaseData.value?.cli_guide || ''
  if (!txt) return
  try {
    await navigator.clipboard.writeText(txt)
    copiedCli.value = true
    setTimeout(() => { copiedCli.value = false }, 1800)
  } catch {
    message.info('请手动选中复制上方命令')
  }
}

function reloadPage() {
  window.location.reload()
}

onMounted(() => { void loadAll(false) })
onBeforeUnmount(stopPoll)
</script>

<template>
  <section id="upgrade" class="settings-section">
    <header class="section-heading">
      <div>
        <span class="section-icon"><StudioIcon name="system" /></span>
        <div>
          <h2>系统版本与在线升级</h2>
          <p>检测 Docker Hub 新版镜像、自动备份数据库并安全迁移升级，支持失败自动回退。</p>
        </div>
      </div>
      <div class="up-head-acts">
        <V2Button @click="configDrawerOpen = true">升级源配置</V2Button>
        <V2Button variant="primary" :disabled="checking || inProgress" @click="loadAll(true)">
          {{ checking ? '检查中…' : '立即检查更新' }}
        </V2Button>
      </div>
    </header>

    <div class="general-grid">
      <GlassCard class="setting-card">
        <div class="up-ver-row">
          <div>
            <small class="up-kicker">当前运行版本</small>
            <div class="up-ver-num">
              <strong>v{{ statusData?.current_version || releaseData?.current_version || '—' }}</strong>
              <StatusBadge :tone="releaseData?.has_update ? 'warning' : 'success'">
                {{ releaseData?.has_update ? `发现新版本 v${releaseData.latest_version}` : '已是最新版本' }}
              </StatusBadge>
            </div>
          </div>
          <StatusBadge :tone="updaterAvailable ? 'success' : 'info'">
            {{ updaterAvailable ? '自动化 Updater 已就绪' : '手动命令模式（未接入 Updater）' }}
          </StatusBadge>
        </div>

        <p v-if="releaseData?.hub_error" class="up-warn">{{ releaseData.hub_error }}</p>

        <div class="up-picker-grid">
          <V2Field label="选择目标版本" hint="仅展示后端与前端镜像同时存在的可用标签">
            <select v-model="targetTag" :disabled="inProgress">
              <option
                v-for="rel in releaseData?.releases || []"
                :key="rel.tag"
                :value="rel.tag"
              >
                v{{ rel.version }}{{ rel.is_current ? '（当前）' : rel.is_newer ? '（新版本）' : '' }}
              </option>
              <option v-if="releaseData?.has_latest_tag" value="latest">latest（最新构建）</option>
            </select>
          </V2Field>
          <V2Field label="或手动指定 Tag（可选）" hint="留空则使用左侧所选版本，如 0.4.1">
            <input v-model="customTag" :disabled="inProgress" placeholder="如：0.4.1 或 latest" />
          </V2Field>
        </div>

        <div v-if="selectedRelease" class="up-notes">
          <div class="up-notes-head">
            <b>{{ selectedRelease.title }} 发布说明</b>
            <small v-if="!releaseData?.github_reachable">GitHub 暂不可达，已降级仅显示镜像标签</small>
          </div>
          <pre v-if="selectedRelease.notes">{{ selectedRelease.notes }}</pre>
          <p v-else class="up-muted">暂无额外发布说明文本。</p>
        </div>

        <div class="up-actions">
          <V2Button
            variant="primary"
            :disabled="!updaterAvailable || inProgress || !effectiveTag"
            @click="openUpgradeConfirm"
          >
            {{ inProgress ? '升级执行中…' : `一键升级至 ${effectiveTag}` }}
          </V2Button>
          <V2Button
            v-if="statusData?.can_rollback"
            variant="danger"
            :disabled="rollingBack || inProgress"
            @click="triggerRollback"
          >
            {{ rollingBack ? '回滚中…' : `回滚至 v${state?.previous_version || '上一版本'}` }}
          </V2Button>
          <V2Button
            v-if="state?.phase === 'succeeded'"
            variant="ghost"
            @click="reloadPage"
          >
            ↻ 刷新页面载入新版
          </V2Button>
        </div>
      </GlassCard>

      <GlassCard class="setting-card">
        <div class="card-title">
          <span><StudioIcon name="tasks" /></span>
          <div>
            <h3>升级进度与状态</h3>
            <p>{{ reconnecting ? '后端容器重启中，正在自动等待恢复连接…' : phaseLabel }}</p>
          </div>
        </div>

        <div class="up-stepper">
          <div
            v-for="step in PHASE_STEPS"
            :key="step.key"
            class="up-step"
            :class="stepState(step.key)"
          >
            <i />
            <span>{{ step.label }}</span>
          </div>
        </div>

        <div v-if="state?.backup_file" class="up-backup-pill">
          升级前自动备份：<code>backend/data/backups/{{ state.backup_file }}</code>
        </div>

        <p v-if="state?.error" class="up-err">{{ state.error }}</p>

        <div v-if="state?.logs?.length" class="up-logs">
          <div v-for="(line, i) in state.logs" :key="i">{{ line }}</div>
        </div>
        <div v-else-if="!updaterAvailable" class="up-cli-box">
          <div class="up-cli-head">
            <small>当前为源码构建或未启动 updater 容器，可复制以下命令在宿主机升级：</small>
            <button type="button" @click="copyCli">{{ copiedCli ? '已复制 ✓' : '复制命令' }}</button>
          </div>
          <pre>{{ statusData?.cli_guide || releaseData?.cli_guide }}</pre>
        </div>
        <p v-else class="up-muted">暂无进行中的升级记录。</p>
      </GlassCard>
    </div>

    <GlassDrawer :open="confirmOpen" title="确认系统升级" @close="confirmOpen = false">
      <div class="up-confirm-body">
        <div class="up-confirm-summary">
          <div><small>当前版本</small><b>v{{ statusData?.current_version || '—' }}</b></div>
          <div><small>目标版本</small><b>{{ effectiveTag }}</b></div>
        </div>
        <p class="up-muted">
          执行流程：<b>自动导出数据库备份</b> → <b>拉取目标镜像</b> → <b>临时容器迁移库表</b> → <b>重建前后端容器并校验健康状态</b>（失败自动回退镜像）。
        </p>
        <div v-if="preflightData?.total_busy" class="up-busy-box">
          <strong>⚠ 检测到在途任务</strong>
          <p>{{ preflightData.warning }}</p>
          <label class="up-force-check">
            <input v-model="forceBusy" type="checkbox" />
            <span>我已知晓可能中断运行中任务，强制立即升级</span>
          </label>
        </div>
        <div v-else class="up-clean-box">
          ✓ 当前无运行中生图任务或视频合成任务，可安全升级。
        </div>
        <V2Button
          variant="primary"
          :disabled="starting || (Boolean(preflightData?.total_busy) && !forceBusy)"
          @click="confirmStartUpgrade"
        >
          {{ starting ? '正在发起备份与升级…' : '确认备份并开始升级' }}
        </V2Button>
      </div>
    </GlassDrawer>

    <GlassDrawer :open="configDrawerOpen" title="升级源与加速配置" @close="configDrawerOpen = false">
      <div class="up-confirm-body">
        <V2Field label="后端镜像仓库" hint="默认 cloners/comfyui-console-backend">
          <input v-model="cfgForm.backend_repo" />
        </V2Field>
        <V2Field label="前端镜像仓库" hint="默认 cloners/comfyui-console-frontend">
          <input v-model="cfgForm.frontend_repo" />
        </V2Field>
        <V2Field label="Docker 镜像加速前缀（可选）" hint="留空直连 Docker Hub；填写域名如 docker.1ms.run 时拉取镜像自动加前缀">
          <input v-model="cfgForm.registry_mirror" placeholder="如：docker.1ms.run 或私有 Registry 域名" />
        </V2Field>
        <V2Field label="GitHub Releases 仓库（可选）" hint="用于拉取更新说明，网络不可达时自动降级跳过">
          <input v-model="cfgForm.github_repo" />
        </V2Field>
        <label class="up-force-check">
          <input v-model="cfgForm.auto_check_enabled" type="checkbox" />
          <span>管理员进入工作台时自动检查新版本提醒</span>
        </label>
        <V2Button variant="primary" :disabled="savingConfig" @click="saveConfig">
          {{ savingConfig ? '保存中…' : '保存配置' }}
        </V2Button>
      </div>
    </GlassDrawer>
  </section>
</template>

<style scoped>
.up-head-acts { display: flex; gap: 10px; flex-wrap: wrap; }
.up-ver-row { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; flex-wrap: wrap; margin-bottom: 16px; }
.up-kicker { display: block; font-size: 11px; color: var(--v2-text-muted); margin-bottom: 4px; }
.up-ver-num { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.up-ver-num strong { font-size: 22px; }
.up-picker-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; margin-bottom: 14px; }
.up-picker-grid select, .up-picker-grid input, .up-confirm-body input:not([type="checkbox"]) {
  width: 100%; box-sizing: border-box; min-height: 40px; padding: 8px 11px;
  border-radius: 9px; border: 1px solid var(--v2-border);
  background: var(--v2-surface-soft); color: var(--v2-text); font-size: 13px;
}
.up-notes { margin-bottom: 14px; padding: 10px 12px; border-radius: 10px; background: var(--v2-surface-soft); border: 1px solid var(--v2-border); }
.up-notes-head { display: flex; justify-content: space-between; align-items: center; gap: 8px; margin-bottom: 6px; font-size: 12px; }
.up-notes-head small { color: var(--v2-text-muted); font-size: 11px; }
.up-notes pre { margin: 0; max-height: 120px; overflow: auto; white-space: pre-wrap; font-size: 12px; color: var(--v2-text-muted); font-family: inherit; }
.up-actions { display: flex; gap: 10px; flex-wrap: wrap; }
.up-stepper { display: grid; grid-template-columns: repeat(6, minmax(0, 1fr)); gap: 6px; margin-bottom: 14px; }
.up-step { display: grid; justify-items: center; gap: 5px; text-align: center; font-size: 11px; color: var(--v2-text-muted); }
.up-step i { width: 10px; height: 10px; border-radius: 50%; background: var(--v2-border-strong); display: block; }
.up-step.done { color: var(--v2-success); }
.up-step.done i { background: var(--v2-success); }
.up-step.active { color: var(--v2-primary); font-weight: 600; }
.up-step.active i { background: var(--v2-primary); box-shadow: 0 0 0 4px color-mix(in srgb, var(--v2-primary) 24%, transparent); }
.up-step.error { color: var(--v2-danger); }
.up-step.error i { background: var(--v2-danger); }
.up-backup-pill { margin-bottom: 10px; padding: 7px 10px; border-radius: 8px; background: var(--v2-surface-soft); font-size: 11px; color: var(--v2-text-muted); }
.up-logs { max-height: 180px; overflow: auto; padding: 10px; border-radius: 9px; background: rgba(6, 10, 18, 0.55); border: 1px solid var(--v2-border); font: 11px/1.6 ui-monospace, monospace; color: var(--v2-text-muted); display: grid; gap: 2px; }
.up-cli-box { display: grid; gap: 8px; }
.up-cli-head { display: flex; justify-content: space-between; align-items: center; gap: 8px; }
.up-cli-head small { color: var(--v2-text-muted); font-size: 11px; }
.up-cli-head button { padding: 4px 10px; border-radius: 7px; border: 1px solid var(--v2-border); background: var(--v2-surface-soft); color: var(--v2-text); font-size: 11px; cursor: pointer; }
.up-cli-box pre { margin: 0; padding: 10px; overflow: auto; border-radius: 9px; background: rgba(6, 10, 18, 0.55); border: 1px solid var(--v2-border); font: 11px/1.6 ui-monospace, monospace; color: var(--v2-text-muted); }
.up-warn { margin: 0 0 12px; padding: 8px 10px; border-radius: 8px; background: color-mix(in srgb, var(--ws-warning, #f59e0b) 12%, transparent); color: #fbbf24; font-size: 12px; }
.up-err { margin: 0 0 10px; padding: 8px 10px; border-radius: 8px; background: color-mix(in srgb, var(--ws-danger) 12%, transparent); color: var(--v2-danger); font-size: 12px; }
.up-muted { margin: 0; font-size: 12px; color: var(--v2-text-muted); line-height: 1.6; }
.up-confirm-body { display: grid; gap: 14px; }
.up-confirm-summary { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
.up-confirm-summary > div { padding: 10px 12px; border-radius: 10px; background: var(--v2-surface-soft); display: grid; gap: 4px; }
.up-confirm-summary small { font-size: 11px; color: var(--v2-text-muted); }
.up-busy-box { padding: 12px; border-radius: 10px; background: color-mix(in srgb, var(--ws-danger) 10%, transparent); border: 1px solid color-mix(in srgb, var(--ws-danger) 30%, transparent); display: grid; gap: 8px; font-size: 12px; }
.up-busy-box p { margin: 0; color: var(--v2-text-muted); }
.up-clean-box { padding: 10px 12px; border-radius: 10px; background: color-mix(in srgb, var(--ws-success) 10%, transparent); border: 1px solid color-mix(in srgb, var(--ws-success) 30%, transparent); font-size: 12px; color: var(--v2-success); }
.up-force-check { display: flex; align-items: center; gap: 8px; font-size: 12px; cursor: pointer; }
@media (max-width: 720px) {
  .up-picker-grid, .up-confirm-summary { grid-template-columns: 1fr; }
  .up-stepper { grid-template-columns: repeat(3, minmax(0, 1fr)); }
}
</style>
