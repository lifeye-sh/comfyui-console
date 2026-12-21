<script setup lang="ts">
import { version as consoleVersion } from '../../../package.json'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { RouterView, useRoute, useRouter } from 'vue-router'
import { genTypeApi, systemUpgradeApi, type UpgradeSummary } from '@/api/modules'
import { useAuthStore } from '@/stores/auth'
import { disconnectWs } from '@/ws/client'
import GlassDrawer from '@/v2/components/GlassDrawer.vue'
import V2Button from '@/v2/components/V2Button.vue'
import {
  buildV2Menu,
  collectActiveAncestors,
  filterMenuByQuery,
  filterV2Menu,
  findMenuBreadcrumb,
  isMenuItemActive,
  isRouteMatch,
  type GenerationMenu,
  type V2MenuItem,
} from '@/v2/app/menu'
import { setUiPreference, isAIAssistantEnabled, isV5CanvasEnabled } from '@/v2/app/featureFlags'
import AssistantOrb from '@/v2/features/assistant/AssistantOrb.vue'
import { useAssistantContextStore } from '@/v2/stores/assistantContext'
import '@/v2/styles/base.css'

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()
const assistantCtx = useAssistantContextStore()
const collapsed = ref(localStorage.getItem('v2-sidebar-collapsed') === 'true')
const expanded = ref(new Set(['creation', 'creation-image', 'creation-video', 'tasks', 'assets']))
const generationMenu = ref<Partial<GenerationMenu>>({})
const menuQuery = ref('')
const mobileGenerationOpen = ref(false)
const mobileGenCategory = ref('all')
const mobileMoreOpen = ref(false)
const profileOpen = ref(false)
const profileRoot = ref<HTMLElement | null>(null)
const flyoutItem = ref<V2MenuItem | null>(null)
const flyoutTop = ref(72)
const upgradeSummary = ref<UpgradeSummary | null>(null)

const showUpgradeBadge = computed(() =>
  auth.user?.role === 'admin' &&
  Boolean(upgradeSummary.value?.in_progress || (upgradeSummary.value?.has_update && upgradeSummary.value?.auto_check_enabled)),
)
const isCanvasRoute = computed(() => /^\/v2\/canvas(\/\d+)?$/.test(route.path))
const dramaWorkspace = computed(() => isCanvasRoute.value)
const canvasEnabled = computed(() => isV5CanvasEnabled())
const aiAssistantEnabled = computed(() => isAIAssistantEnabled())

const menu = computed(() => filterV2Menu(buildV2Menu(generationMenu.value), auth.user?.role))
const filteredMenu = computed(() => filterMenuByQuery(menu.value, menuQuery.value))
const searchingMenu = computed(() => menuQuery.value.trim().length > 0)

const generationItems = computed(() => menu.value.find((item) => item.key === 'creation')?.children || [])
const canvasMenuEntry = computed(() => generationItems.value.find((item) => item.key === 'free-canvas') || null)
const generationGroups = computed(() => generationItems.value.filter((item) => item.children?.length))
const visibleMobileGenGroups = computed(() =>
  mobileGenCategory.value === 'all'
    ? generationGroups.value
    : generationGroups.value.filter((g) => g.key === mobileGenCategory.value),
)

const breadcrumb = computed(() => findMenuBreadcrumb(menu.value, route.path))
const currentLabel = computed(() => {
  if (breadcrumb.value.length) return breadcrumb.value[breadcrumb.value.length - 1]
  return String(route.meta.title || '系统概览')
})
const parentLabel = computed(() => (breadcrumb.value.length > 1 ? breadcrumb.value.slice(0, -1).join(' / ') : 'COMFYUI CONSOLE'))

function syncActiveAncestors() {
  const ancestors = collectActiveAncestors(menu.value, route.path)
  if (!ancestors.length) return
  const next = new Set(expanded.value)
  for (const key of ancestors) next.add(key)
  expanded.value = next
}

watch([() => route.path, menu], () => {
  syncActiveAncestors()
  flyoutItem.value = null
  profileOpen.value = false
}, { immediate: true })

function onGlobalPointerDown(e: PointerEvent) {
  const target = e.target
  if (!(target instanceof Node)) return
  if (profileOpen.value && profileRoot.value && !profileRoot.value.contains(target)) {
    profileOpen.value = false
  }
  if (flyoutItem.value) {
    const el = target instanceof Element ? target : target.parentElement
    if (!el?.closest('.collapsed-flyout') && !el?.closest('.nav-item')) {
      flyoutItem.value = null
    }
  }
}

function onGlobalKeydown(e: KeyboardEvent) {
  if (e.key === 'Escape') {
    profileOpen.value = false
    flyoutItem.value = null
  }
}

onMounted(async () => {
  document.addEventListener('pointerdown', onGlobalPointerDown)
  window.addEventListener('keydown', onGlobalKeydown)
  try { generationMenu.value = await genTypeApi.menu() } catch { generationMenu.value = {} }
  if (auth.user?.role === 'admin') {
    try { upgradeSummary.value = await systemUpgradeApi.summary() } catch { upgradeSummary.value = null }
  }
})

onBeforeUnmount(() => {
  document.removeEventListener('pointerdown', onGlobalPointerDown)
  window.removeEventListener('keydown', onGlobalKeydown)
})

function toggleSidebar() {
  collapsed.value = !collapsed.value
  flyoutItem.value = null
  localStorage.setItem('v2-sidebar-collapsed', String(collapsed.value))
}
function toggleGroup(key: string) {
  const next = new Set(expanded.value)
  next.has(key) ? next.delete(key) : next.add(key)
  expanded.value = next
}
function isGroupOpen(key: string) {
  return searchingMenu.value || expanded.value.has(key)
}
function navIcon(item: V2MenuItem): string {
  if (item.icon && item.icon !== 'file') return item.icon
  const key = item.key
  if (key.includes('video') || key.includes('drama')) return 'drama'
  if (key.includes('audio')) return 'audio'
  if (key.includes('image') || key.includes('gallery')) return 'creation'
  if (key.includes('workflow') || key.includes('canvas')) return 'workflows'
  if (key.includes('task') || key.includes('batch')) return 'tasks'
  if (key.includes('library') || key.includes('asset')) return 'assets'
  if (key.includes('user')) return 'user'
  if (key.includes('settings') || key.includes('config')) return 'system'
  return 'file'
}
function handleTopNavClick(item: V2MenuItem, ev: MouseEvent) {
  if (collapsed.value && item.children?.length) {
    if (flyoutItem.value?.key === item.key) {
      flyoutItem.value = null
      return
    }
    const rect = (ev.currentTarget as HTMLElement | null)?.getBoundingClientRect()
    flyoutTop.value = rect ? Math.max(12, Math.min(window.innerHeight - 360, rect.top)) : 72
    flyoutItem.value = item
    return
  }
  navigate(item)
}
function navigate(item: V2MenuItem) {
  if (item.to === '/gallery/') {
    window.open(item.to, '_blank', 'noopener,noreferrer')
    flyoutItem.value = null
    return
  }
  if (item.to) {
    flyoutItem.value = null
    router.push(item.to)
  } else if (item.children?.length) {
    toggleGroup(item.key)
  }
}
function backToV1() { setUiPreference('v1'); router.push('/v1') }
function logout() { disconnectWs(); auth.logout(); router.push('/login') }
</script>

<template>
  <div class="v2-app v2-theme" :class="{ 'sidebar-collapsed': collapsed, 'drama-workspace': dramaWorkspace }">
    <aside class="desktop-sidebar" aria-label="V2 主导航">
      <div class="brand" @click="router.push('/v2')">
        <span class="brand-mark"><StudioIcon name="drama" :size="22" /></span>
        <div class="brand-copy">
          <strong>Comfy Console</strong>
          <small>MEDIA STUDIO · v{{ consoleVersion }}</small>
        </div>
      </div>

      <div v-if="!collapsed" class="side-search">
        <StudioIcon name="search" :size="14" />
        <input v-model="menuQuery" type="search" placeholder="筛选菜单功能…" aria-label="筛选功能菜单" />
        <button v-if="menuQuery" type="button" class="side-search-clear" aria-label="清空搜索" @click="menuQuery = ''">
          <StudioIcon name="close" :size="12" />
        </button>
      </div>

      <nav class="side-nav">
        <div v-for="item in filteredMenu" :key="item.key" class="nav-section">
          <button
            type="button"
            class="nav-item"
            :class="{
              active: isRouteMatch(item.to, route.path),
              'has-active': !isRouteMatch(item.to, route.path) && isMenuItemActive(item, route.path),
              'flyout-open': collapsed && flyoutItem?.key === item.key,
            }"
            :title="collapsed ? item.label : undefined"
            @click="handleTopNavClick(item, $event)"
          >
            <span class="nav-icon"><StudioIcon :name="navIcon(item)" :size="18" /></span>
            <span class="nav-label">{{ item.label }}</span>
            <span v-if="item.children && !collapsed" class="nav-caret" :class="{ open: isGroupOpen(item.key) }">
              <StudioIcon name="down" :size="14" />
            </span>
          </button>

          <div v-if="item.children && isGroupOpen(item.key) && !collapsed" class="nav-children">
            <template v-for="child in item.children" :key="child.key">
              <button
                type="button"
                :disabled="!child.to && !child.children"
                class="nav-child-btn"
                :class="{
                  active: isRouteMatch(child.to, route.path),
                  'has-active': !isRouteMatch(child.to, route.path) && isMenuItemActive(child, route.path),
                  'category-button': !!child.children,
                  'is-featured': child.key === 'free-canvas',
                }"
                @click="navigate(child)"
              >
                <span class="child-icon"><StudioIcon :name="navIcon(child)" :size="15" /></span>
                <span class="child-label">{{ child.label }}</span>
                <em v-if="child.badge" class="nav-badge">{{ child.badge }}</em>
                <i v-if="child.children" class="child-caret" :class="{ open: isGroupOpen(child.key) }">
                  <StudioIcon name="down" :size="13" />
                </i>
              </button>

              <div v-if="child.children && isGroupOpen(child.key)" class="nav-grandchildren">
                <button
                  v-for="entry in child.children"
                  :key="entry.key"
                  type="button"
                  :class="{ active: isRouteMatch(entry.to, route.path) }"
                  :title="entry.label"
                  @click="navigate(entry)"
                >
                  <span class="grand-dot" />
                  <span class="grand-label">{{ entry.label }}</span>
                </button>
              </div>
            </template>
          </div>
        </div>
        <p v-if="!filteredMenu.length" class="side-empty">没有匹配的功能</p>
      </nav>

      <div class="sidebar-foot">
        <button type="button" class="nav-item foot-btn" :title="collapsed ? '展开侧栏' : '折叠侧栏'" @click="toggleSidebar">
          <span class="nav-icon"><StudioIcon name="collapse" :size="18" /></span>
          <span class="nav-label">{{ collapsed ? '展开侧栏' : '折叠侧栏' }}</span>
        </button>
      </div>
    </aside>

    <!-- Collapsed Sidebar Flyout Menu -->
    <Teleport to="body">
      <div
        v-if="collapsed && flyoutItem && !dramaWorkspace"
        class="collapsed-flyout v2-theme"
        :style="{ top: `${flyoutTop}px` }"
        role="menu"
        :aria-label="flyoutItem.label"
      >
        <div class="flyout-head">
          <strong>{{ flyoutItem.label }}</strong>
          <button type="button" aria-label="关闭" @click="flyoutItem = null"><StudioIcon name="close" :size="13" /></button>
        </div>
        <div class="flyout-body">
          <template v-for="child in flyoutItem.children" :key="child.key">
            <template v-if="child.children?.length">
              <div class="flyout-group-label">{{ child.label }}</div>
              <button
                v-for="entry in child.children"
                :key="entry.key"
                type="button"
                class="flyout-item"
                :class="{ active: isRouteMatch(entry.to, route.path) }"
                @click="navigate(entry)"
              >
                <StudioIcon :name="navIcon(entry)" :size="14" />
                <span>{{ entry.label }}</span>
              </button>
            </template>
            <button
              v-else
              type="button"
              class="flyout-item"
              :class="{ active: isRouteMatch(child.to, route.path), featured: child.key === 'free-canvas' }"
              @click="navigate(child)"
            >
              <StudioIcon :name="navIcon(child)" :size="14" />
              <span>{{ child.label }}</span>
              <em v-if="child.badge" class="nav-badge">{{ child.badge }}</em>
            </button>
          </template>
        </div>
      </div>
    </Teleport>

    <section class="app-stage">
      <header class="topbar">
        <div class="topbar-crumb">
          <small>{{ parentLabel }}</small>
          <strong>{{ currentLabel }}</strong>
        </div>
        <div class="top-actions">
          <button
            v-if="aiAssistantEnabled"
            type="button"
            class="iris-top-btn"
            :class="{ active: assistantCtx.panelOpen, busy: assistantCtx.orbState === 'thinking' || assistantCtx.orbState === 'acting' }"
            :aria-pressed="assistantCtx.panelOpen"
            title="打开 / 收起 Iris AI 助手"
            @click="assistantCtx.toggleAssistant()"
          >
            <span class="iris-mini-orb" aria-hidden="true" />
            <span>Iris 助手</span>
          </button>
          <button
            v-if="canvasEnabled"
            type="button"
            class="quick-canvas-pill"
            title="进入自由画布与多轨剪辑台"
            @click="router.push('/v2/canvas')"
          >
            <StudioIcon name="workflows" :size="14" />
            <span>自由画布</span>
          </button>
          <button
            v-if="showUpgradeBadge"
            type="button"
            class="upgrade-pill"
            title="点击前往系统设置查看版本详情与一键升级"
            @click="router.push('/v2/settings/system#upgrade')"
          >
            {{ upgradeSummary?.in_progress ? '升级中…' : `新版 v${upgradeSummary?.latest_version}` }}
          </button>
          <div ref="profileRoot" class="profile-wrap">
            <button
              type="button"
              class="avatar-button"
              :aria-expanded="profileOpen"
              aria-label="打开用户菜单"
              @click="profileOpen = !profileOpen"
            >
              {{ auth.user?.username?.slice(0, 1)?.toUpperCase() || 'U' }}
            </button>
            <div v-if="profileOpen" class="profile-menu">
              <div class="profile-head">
                <strong>{{ auth.user?.username }}</strong>
                <small>{{ auth.user?.role === 'admin' ? '管理员' : '普通用户' }} · v{{ consoleVersion }}</small>
              </div>
              <button type="button" @click="router.push('/v2/design-system'); profileOpen = false">组件规范</button>
              <button type="button" @click="backToV1">切换旧版 (V1)</button>
              <button type="button" class="danger" @click="logout">退出登录</button>
            </div>
          </div>
        </div>
      </header>
      <main class="content"><RouterView /></main>
    </section>

    <header class="mobile-header">
      <div class="m-header-title">
        <small>{{ parentLabel }}</small>
        <strong>{{ currentLabel }}</strong>
      </div>
      <div class="top-actions">
        <button
          v-if="aiAssistantEnabled"
          type="button"
          class="iris-top-btn m-iris-btn"
          :class="{ active: assistantCtx.panelOpen, busy: assistantCtx.orbState === 'thinking' || assistantCtx.orbState === 'acting' }"
          :aria-pressed="assistantCtx.panelOpen"
          aria-label="Iris 助手"
          @click="assistantCtx.toggleAssistant()"
        >
          <span class="iris-mini-orb" aria-hidden="true" />
          <span>Iris</span>
        </button>
        <button
          v-if="canvasEnabled"
          type="button"
          class="m-canvas-btn"
          title="自由画布"
          @click="router.push('/v2/canvas')"
        >
          <StudioIcon name="workflows" :size="15" />
          <span>画布</span>
        </button>
        <button
          v-if="showUpgradeBadge"
          type="button"
          class="upgrade-pill"
          @click="router.push('/v2/settings/system#upgrade')"
        >
          {{ upgradeSummary?.in_progress ? '升级中' : `v${upgradeSummary?.latest_version}` }}
        </button>
        <button type="button" class="avatar-button" aria-label="打开更多菜单" @click="mobileMoreOpen = true">
          {{ auth.user?.username?.slice(0, 1)?.toUpperCase() || 'U' }}
        </button>
      </div>
    </header>

    <nav class="mobile-tabs" aria-label="移动端主导航">
      <button type="button" :class="{ active: route.path === '/v2' }" @click="router.push('/v2')">
        <span><StudioIcon name="overview" :size="18" /></span>
        <b>概览</b>
      </button>
      <button type="button" :class="{ active: route.path.startsWith('/v2/generate') || isCanvasRoute || mobileGenerationOpen }" @click="mobileGenerationOpen = true">
        <span><StudioIcon name="creation" :size="18" /></span>
        <b>创作</b>
      </button>
      <button type="button" :class="{ active: route.path.startsWith('/v2/tasks') || route.path.startsWith('/v2/batches') }" @click="router.push('/v2/tasks')">
        <span><StudioIcon name="tasks" :size="18" /></span>
        <b>任务</b>
      </button>
      <button type="button" :class="{ active: route.path.startsWith('/v2/assets') || route.path.startsWith('/v2/reference-videos') || route.path.startsWith('/v2/prompts') }" @click="router.push('/v2/assets')">
        <span><StudioIcon name="assets" :size="18" /></span>
        <b>素材</b>
      </button>
      <button type="button" :class="{ active: mobileMoreOpen }" @click="mobileMoreOpen = true">
        <span><StudioIcon name="system" :size="18" /></span>
        <b>更多</b>
      </button>
    </nav>

    <GlassDrawer :open="mobileGenerationOpen" title="创作与生成" @close="mobileGenerationOpen = false">
      <div class="m-gen-drawer">
        <button
          v-if="canvasMenuEntry"
          type="button"
          class="m-canvas-hero"
          @click="navigate(canvasMenuEntry); mobileGenerationOpen = false"
        >
          <span class="m-hero-icon"><StudioIcon name="workflows" :size="20" /></span>
          <div class="m-hero-copy">
            <strong>{{ canvasMenuEntry.label }}</strong>
            <small>{{ canvasMenuEntry.description || '节点工作台 · 移动端剪辑台' }}</small>
          </div>
          <em class="nav-badge">{{ canvasMenuEntry.badge || 'Studio' }}</em>
          <StudioIcon name="chevron" :size="16" />
        </button>

        <div v-if="generationGroups.length > 1" class="m-gen-tabs" role="tablist">
          <button
            type="button"
            :class="{ on: mobileGenCategory === 'all' }"
            @click="mobileGenCategory = 'all'"
          >
            全部
          </button>
          <button
            v-for="group in generationGroups"
            :key="group.key"
            type="button"
            :class="{ on: mobileGenCategory === group.key }"
            @click="mobileGenCategory = group.key"
          >
            {{ group.label }}
          </button>
        </div>

        <section v-for="group in visibleMobileGenGroups" :key="group.key" class="m-gen-section">
          <h3>
            <StudioIcon :name="navIcon(group)" :size="14" />
            <span>{{ group.label }}</span>
            <small>{{ group.children?.length || 0 }}</small>
          </h3>
          <div class="m-gen-grid">
            <button
              v-for="item in group.children"
              :key="item.key"
              type="button"
              :disabled="!item.to"
              :class="{ active: isRouteMatch(item.to, route.path) }"
              @click="navigate(item); mobileGenerationOpen = false"
            >
              <span class="m-gen-ico"><StudioIcon :name="navIcon(item)" :size="16" /></span>
              <span class="m-gen-label">{{ item.label }}</span>
            </button>
          </div>
        </section>
      </div>
    </GlassDrawer>

    <GlassDrawer :open="mobileMoreOpen" title="更多功能" @close="mobileMoreOpen = false">
      <div class="more-drawer">
        <div class="more-user">
          <div class="more-user-id">
            <span class="more-avatar">{{ auth.user?.username?.slice(0, 1)?.toUpperCase() || 'U' }}</span>
            <div>
              <strong>{{ auth.user?.username }}</strong>
              <small>{{ auth.user?.role === 'admin' ? '管理员' : '普通用户' }} · v{{ consoleVersion }}</small>
            </div>
          </div>
          <V2Button variant="ghost" @click="logout">退出</V2Button>
        </div>

        <section v-for="section in menu.filter(m => m.children?.length && m.key !== 'creation')" :key="section.key" class="more-section">
          <h3>
            <StudioIcon :name="navIcon(section)" :size="14" />
            <span>{{ section.label }}</span>
          </h3>
          <div class="more-grid">
            <button
              v-for="item in section.children"
              :key="item.key"
              type="button"
              :class="{ active: isRouteMatch(item.to, route.path) }"
              @click="navigate(item); mobileMoreOpen = false"
            >
              <StudioIcon :name="navIcon(item)" :size="15" />
              <span>{{ item.label }}</span>
            </button>
          </div>
        </section>

        <section class="more-section">
          <h3>外观与版本</h3>
          <div class="more-grid">
            <button type="button" @click="router.push('/v2/design-system'); mobileMoreOpen = false">
              <StudioIcon name="badge" :size="15" />
              <span>组件规范</span>
            </button>
            <button type="button" @click="backToV1">
              <StudioIcon name="rotate" :size="15" />
              <span>切换旧版 (V1)</span>
            </button>
          </div>
        </section>
      </div>
    </GlassDrawer>

    <AssistantOrb v-if="isAIAssistantEnabled() && (!dramaWorkspace || isCanvasRoute)" />
  </div>
</template>

<style scoped>
.v2-app { min-height: 100dvh; position: relative; overflow-x: hidden; background: var(--v2-bg); }
.desktop-sidebar {
  position: fixed;
  inset: 0 auto 0 0;
  z-index: 20;
  width: var(--v2-sidebar-width);
  display: flex;
  flex-direction: column;
  background: var(--ws-sidebar);
  border-right: 1px solid var(--v2-border);
  backdrop-filter: blur(var(--v2-blur));
  transition: width .2s ease;
}
.brand {
  height: var(--v2-topbar-height);
  padding: 0 18px;
  display: flex;
  align-items: center;
  gap: 11px;
  border-bottom: 1px solid var(--v2-border);
  overflow: hidden;
  cursor: pointer;
}
.brand-mark {
  width: 36px;
  min-width: 36px;
  height: 36px;
  display: grid;
  place-items: center;
  color: var(--ws-primary);
  background: color-mix(in srgb, var(--ws-primary) 14%, var(--ws-surface-soft));
  border: 1px solid color-mix(in srgb, var(--ws-primary) 32%, var(--v2-border));
  border-radius: 11px;
}
.brand-copy { display: grid; gap: 2px; white-space: nowrap; min-width: 0; }
.brand-copy strong { font-size: 14px; letter-spacing: -.01em; }
.brand-copy small, .topbar-crumb small, .m-header-title small {
  color: var(--v2-text-subtle);
  font-size: 10px;
  letter-spacing: .08em;
  text-transform: uppercase;
}
.side-search {
  margin: 10px 10px 2px;
  padding: 0 10px;
  height: 34px;
  display: flex;
  align-items: center;
  gap: 7px;
  color: var(--v2-text-subtle);
  background: var(--v2-surface-soft);
  border: 1px solid var(--v2-border);
  border-radius: 10px;
}
.side-search:focus-within { border-color: color-mix(in srgb, var(--ws-primary) 55%, var(--v2-border)); color: var(--v2-text); }
.side-search input {
  flex: 1;
  min-width: 0;
  border: 0;
  outline: 0;
  background: transparent;
  color: var(--v2-text);
  font-size: 12px;
}
.side-search-clear {
  width: 20px;
  height: 20px;
  display: grid;
  place-items: center;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--v2-text-muted);
  cursor: pointer;
}
.side-search-clear:hover { color: var(--v2-text); background: var(--ws-selected); }
.side-nav {
  flex: 1;
  overflow-y: auto;
  overflow-x: hidden;
  padding: 10px 10px 14px;
  scrollbar-width: thin;
}
.side-empty { padding: 24px 12px; text-align: center; font-size: 12px; color: var(--v2-text-subtle); }
.nav-section { margin-bottom: 4px; }
.nav-item {
  position: relative;
  width: 100%;
  min-height: 40px;
  padding: 0 11px;
  display: flex;
  align-items: center;
  gap: 10px;
  color: var(--v2-text-muted);
  background: transparent;
  border: 1px solid transparent;
  border-radius: 10px;
  cursor: pointer;
  text-align: left;
  font-size: 13px;
  font-weight: 500;
  transition: background .14s ease, color .14s ease, border-color .14s ease;
}
.nav-item:hover, .nav-item.flyout-open { color: var(--v2-text); background: var(--v2-surface-soft); }
.nav-item.has-active { color: var(--v2-text); }
.nav-item.active {
  color: var(--ws-primary);
  background: var(--ws-selected);
  border-color: color-mix(in srgb, var(--ws-primary) 35%, transparent);
  font-weight: 600;
}
.nav-item.active::before {
  content: '';
  position: absolute;
  left: 0;
  top: 8px;
  bottom: 8px;
  width: 3px;
  border-radius: 0 3px 3px 0;
  background: var(--ws-primary);
}
.nav-icon { width: 20px; min-width: 20px; display: grid; place-items: center; }
.nav-label { flex: 1; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.nav-caret { display: grid; place-items: center; color: var(--v2-text-subtle); transition: transform .18s ease; }
.nav-caret.open { transform: rotate(180deg); }

.nav-children {
  margin: 3px 0 8px 18px;
  padding-left: 10px;
  border-left: 1px solid color-mix(in srgb, var(--v2-border) 85%, transparent);
  display: grid;
  gap: 2px;
}
.nav-child-btn {
  min-height: 34px;
  padding: 0 9px;
  display: flex;
  align-items: center;
  gap: 8px;
  color: var(--v2-text-muted);
  background: transparent;
  border: 1px solid transparent;
  border-radius: 8px;
  cursor: pointer;
  text-align: left;
  font-size: 12.5px;
  min-width: 0;
  transition: background .14s ease, color .14s ease;
}
.nav-child-btn:hover { color: var(--v2-text); background: var(--v2-surface-soft); }
.nav-child-btn.has-active { color: var(--v2-text); font-weight: 500; }
.nav-child-btn.active {
  color: var(--ws-primary);
  background: var(--ws-selected);
  border-color: color-mix(in srgb, var(--ws-primary) 30%, transparent);
  font-weight: 600;
}
.nav-child-btn.is-featured:not(.active) {
  background: color-mix(in srgb, var(--ws-primary) 9%, transparent);
  border-color: color-mix(in srgb, var(--ws-primary) 24%, var(--v2-border));
  color: var(--v2-text);
}
.nav-child-btn:disabled { cursor: default; opacity: .55; }
.child-icon { width: 16px; min-width: 16px; display: grid; place-items: center; opacity: .88; }
.child-label { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.child-caret {
  margin-left: auto;
  display: grid;
  place-items: center;
  font-style: normal;
  color: var(--v2-text-subtle);
  transition: transform .18s ease;
}
.child-caret.open { transform: rotate(180deg); }
.nav-badge {
  padding: 1px 6px;
  border-radius: 999px;
  font-style: normal;
  font-size: 10px;
  font-weight: 700;
  color: var(--ws-primary);
  background: color-mix(in srgb, var(--ws-primary) 16%, transparent);
}
.nav-grandchildren {
  margin: 1px 0 4px 12px;
  padding-left: 10px;
  display: grid;
  gap: 1px;
  border-left: 1px solid color-mix(in srgb, var(--v2-border) 70%, transparent);
}
.nav-grandchildren button {
  min-height: 31px;
  padding: 0 8px;
  display: flex;
  align-items: center;
  gap: 7px;
  color: var(--v2-text-subtle);
  background: transparent;
  border: 0;
  border-radius: 7px;
  cursor: pointer;
  text-align: left;
  font-size: 12px;
  min-width: 0;
}
.nav-grandchildren button:hover { color: var(--v2-text); background: var(--v2-surface-soft); }
.nav-grandchildren button.active { color: var(--ws-primary); background: var(--ws-selected); font-weight: 600; }
.grand-dot { width: 4px; height: 4px; border-radius: 50%; background: currentColor; opacity: .55; flex-shrink: 0; }
.nav-grandchildren button.active .grand-dot { opacity: 1; }
.grand-label { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.sidebar-foot { padding: 8px 10px; border-top: 1px solid var(--v2-border); }

/* Collapsed Sidebar Flyout */
.collapsed-flyout {
  position: fixed;
  left: calc(var(--v2-sidebar-collapsed) + 8px);
  z-index: 60;
  width: 236px;
  max-height: min(72vh, 460px);
  display: flex;
  flex-direction: column;
  background: var(--v2-surface-strong);
  border: 1px solid var(--v2-border-strong);
  border-radius: 13px;
  box-shadow: 0 18px 46px rgba(0, 0, 0, .52);
  backdrop-filter: blur(var(--v2-blur));
  overflow: hidden;
}
.flyout-head {
  padding: 10px 12px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  border-bottom: 1px solid var(--v2-border);
  font-size: 13px;
}
.flyout-head button {
  width: 24px;
  height: 24px;
  display: grid;
  place-items: center;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--v2-text-muted);
  cursor: pointer;
}
.flyout-head button:hover { color: var(--v2-text); background: var(--v2-surface-soft); }
.flyout-body { padding: 6px; overflow-y: auto; display: grid; gap: 2px; }
.flyout-group-label { padding: 8px 8px 3px; font-size: 10.5px; font-weight: 600; color: var(--v2-text-subtle); letter-spacing: .04em; }
.flyout-item {
  min-height: 34px;
  padding: 0 9px;
  display: flex;
  align-items: center;
  gap: 8px;
  border: 1px solid transparent;
  border-radius: 8px;
  background: transparent;
  color: var(--v2-text-muted);
  font-size: 12.5px;
  text-align: left;
  cursor: pointer;
}
.flyout-item span { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.flyout-item:hover { color: var(--v2-text); background: var(--v2-surface-soft); }
.flyout-item.active { color: var(--ws-primary); background: var(--ws-selected); font-weight: 600; }
.flyout-item.featured:not(.active) { color: var(--v2-text); background: color-mix(in srgb, var(--ws-primary) 10%, transparent); }

/* Stage & Topbar */
.app-stage { min-height: 100dvh; margin-left: var(--v2-sidebar-width); position: relative; transition: margin .2s ease; }
.topbar {
  height: var(--v2-topbar-height);
  padding: 0 24px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  background: color-mix(in srgb, var(--ws-sidebar) 90%, transparent);
  border-bottom: 1px solid var(--v2-border);
  backdrop-filter: blur(var(--v2-blur));
  position: sticky;
  top: 0;
  z-index: 15;
}
.topbar-crumb { display: grid; gap: 3px; min-width: 0; }
.topbar-crumb strong { font-size: 16px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.top-actions { display: flex; align-items: center; gap: 8px; position: relative; flex-shrink: 0; }
.quick-canvas-pill {
  height: 34px;
  padding: 0 12px;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  border-radius: 10px;
  border: 1px solid color-mix(in srgb, var(--ws-primary) 35%, var(--v2-border));
  background: color-mix(in srgb, var(--ws-primary) 11%, var(--ws-surface-soft));
  color: var(--ws-primary);
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
}
.quick-canvas-pill:hover { background: color-mix(in srgb, var(--ws-primary) 18%, var(--ws-surface-soft)); }
.iris-top-btn {
  height: 34px;
  padding: 0 11px;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  border-radius: 10px;
  border: 1px solid color-mix(in srgb, #a7d8d1 40%, var(--v2-border));
  background: color-mix(in srgb, #5fa6c9 12%, var(--ws-surface-soft));
  color: var(--ws-text);
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
  white-space: nowrap;
  transition: border-color 0.18s ease, background 0.18s ease;
}
.iris-top-btn:hover {
  border-color: #a7d8d1;
  background: color-mix(in srgb, #5fa6c9 22%, var(--ws-surface-soft));
}
.iris-top-btn.active {
  border-color: #a7d8d1;
  background: color-mix(in srgb, #a7d8d1 24%, var(--ws-surface-soft));
  color: #eafffb;
}
.iris-mini-orb {
  width: 14px;
  height: 14px;
  border-radius: 50%;
  flex-shrink: 0;
  background: radial-gradient(circle at 32% 28%, #eafffb 0%, #a7d8d1 42%, #5fa6c9 72%, #1d2b32 100%);
  box-shadow: 0 0 8px color-mix(in srgb, #a7d8d1 65%, transparent);
}
.iris-top-btn.busy .iris-mini-orb {
  animation: iris-top-pulse 1.2s ease-in-out infinite;
}
@keyframes iris-top-pulse {
  0%, 100% { transform: scale(1); box-shadow: 0 0 8px color-mix(in srgb, #a7d8d1 65%, transparent); }
  50% { transform: scale(1.16); box-shadow: 0 0 14px #a7d8d1; }
}
.upgrade-pill {
  padding: 6px 11px;
  border-radius: 999px;
  border: 1px solid color-mix(in srgb, #f59e0b 45%, var(--v2-border));
  background: color-mix(in srgb, #f59e0b 14%, var(--ws-surface-soft));
  color: #fbbf24;
  font-size: 11px;
  font-weight: 600;
  cursor: pointer;
  white-space: nowrap;
}
.upgrade-pill:hover { border-color: #f59e0b; background: color-mix(in srgb, #f59e0b 24%, var(--ws-surface-soft)); }
.profile-wrap { position: relative; }
.avatar-button {
  width: 38px;
  height: 38px;
  color: var(--ws-text);
  font-weight: 700;
  background: var(--ws-surface-soft);
  border: 1px solid color-mix(in srgb, var(--ws-border) 65%, transparent);
  border-radius: 11px;
  cursor: pointer;
}
.avatar-button:hover { border-color: var(--ws-primary); }
.profile-menu {
  position: absolute;
  top: 46px;
  right: 0;
  width: 204px;
  padding: 12px;
  display: grid;
  gap: 4px;
  background: var(--v2-surface-strong);
  border: 1px solid var(--v2-border-strong);
  border-radius: 13px;
  box-shadow: var(--v2-shadow);
  backdrop-filter: blur(var(--v2-blur));
  z-index: 40;
}
.profile-head { padding: 2px 6px 8px; display: grid; gap: 2px; border-bottom: 1px solid var(--v2-border); margin-bottom: 4px; }
.profile-head small { color: var(--v2-text-muted); font-size: 11px; }
.profile-menu button {
  padding: 8px 8px;
  color: var(--v2-text-muted);
  background: transparent;
  border: 0;
  border-radius: 8px;
  cursor: pointer;
  text-align: left;
  font-size: 12.5px;
}
.profile-menu button:hover { color: var(--v2-text); background: var(--v2-surface-soft); }
.profile-menu button.danger:hover { color: var(--ws-danger); }
.content { padding: clamp(16px, 2.6vw, 32px); position: relative; z-index: 1; }

.sidebar-collapsed .desktop-sidebar { width: var(--v2-sidebar-collapsed); }
.sidebar-collapsed .app-stage { margin-left: var(--v2-sidebar-collapsed); }
.sidebar-collapsed .brand-copy, .sidebar-collapsed .nav-label, .sidebar-collapsed .nav-caret { display: none; }
.sidebar-collapsed .brand { padding: 0; justify-content: center; }
.sidebar-collapsed .nav-item { justify-content: center; padding: 0; }
.sidebar-collapsed .sidebar-foot .nav-icon { transform: rotate(180deg); }

.mobile-header, .mobile-tabs { display: none; }

/* Mobile Drawers */
.m-gen-drawer { display: grid; gap: 14px; }
.m-canvas-hero {
  padding: 13px 14px;
  display: flex;
  align-items: center;
  gap: 12px;
  color: var(--v2-text);
  background: linear-gradient(135deg, color-mix(in srgb, var(--ws-primary) 18%, var(--v2-surface-soft)), var(--v2-surface-soft));
  border: 1px solid color-mix(in srgb, var(--ws-primary) 42%, var(--v2-border));
  border-radius: 14px;
  cursor: pointer;
  text-align: left;
}
.m-hero-icon {
  width: 40px;
  height: 40px;
  flex-shrink: 0;
  display: grid;
  place-items: center;
  color: var(--ws-primary);
  background: color-mix(in srgb, var(--ws-primary) 16%, transparent);
  border-radius: 11px;
}
.m-hero-copy { flex: 1; min-width: 0; display: grid; gap: 3px; }
.m-hero-copy strong { font-size: 14px; }
.m-hero-copy small { font-size: 11.5px; color: var(--v2-text-muted); }

.m-gen-tabs {
  display: flex;
  gap: 6px;
  overflow-x: auto;
  padding-bottom: 2px;
  scrollbar-width: none;
}
.m-gen-tabs::-webkit-scrollbar { display: none; }
.m-gen-tabs button {
  flex: 0 0 auto;
  height: 32px;
  padding: 0 12px;
  border-radius: 999px;
  border: 1px solid var(--v2-border);
  background: var(--v2-surface-soft);
  color: var(--v2-text-muted);
  font-size: 12px;
  cursor: pointer;
}
.m-gen-tabs button.on {
  color: var(--ws-on-primary);
  background: var(--ws-primary);
  border-color: transparent;
  font-weight: 600;
}
.m-gen-section { display: grid; gap: 8px; }
.m-gen-section h3 {
  margin: 0;
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--v2-text-muted);
}
.m-gen-section h3 small { margin-left: auto; font-size: 11px; color: var(--v2-text-subtle); }
.m-gen-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; }
.m-gen-grid button {
  min-height: 48px;
  padding: 10px 11px;
  display: flex;
  align-items: center;
  gap: 9px;
  color: var(--v2-text);
  background: var(--v2-surface-soft);
  border: 1px solid var(--v2-border);
  border-radius: 12px;
  cursor: pointer;
  text-align: left;
}
.m-gen-grid button.active { border-color: var(--ws-primary); background: var(--ws-selected); color: var(--ws-primary); }
.m-gen-ico {
  width: 28px;
  height: 28px;
  flex-shrink: 0;
  display: grid;
  place-items: center;
  border-radius: 8px;
  background: color-mix(in srgb, var(--ws-selected) 35%, transparent);
  color: var(--ws-primary);
}
.m-gen-label {
  flex: 1;
  min-width: 0;
  font-size: 12.5px;
  font-weight: 500;
  overflow: hidden;
  text-overflow: ellipsis;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  line-height: 1.3;
}

.more-drawer { display: grid; gap: 16px; }
.more-user {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 12px 14px;
  background: var(--v2-surface-soft);
  border: 1px solid var(--v2-border);
  border-radius: 14px;
}
.more-user-id { display: flex; align-items: center; gap: 10px; min-width: 0; }
.more-avatar {
  width: 36px;
  height: 36px;
  flex-shrink: 0;
  display: grid;
  place-items: center;
  font-weight: 700;
  border-radius: 10px;
  background: var(--ws-selected);
  color: var(--ws-primary);
}
.more-user-id div { display: grid; gap: 2px; min-width: 0; }
.more-user-id strong { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.more-user-id small { color: var(--v2-text-muted); font-size: 11.5px; }
.more-section { display: grid; gap: 8px; }
.more-section h3 { margin: 0; display: flex; align-items: center; gap: 6px; font-size: 12px; color: var(--v2-text-muted); }
.more-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; }
.more-grid button {
  min-height: 46px;
  padding: 10px 12px;
  display: flex;
  align-items: center;
  gap: 8px;
  color: var(--v2-text);
  background: var(--v2-surface-soft);
  border: 1px solid var(--v2-border);
  border-radius: 12px;
  cursor: pointer;
  text-align: left;
  font-size: 13px;
}
.more-grid button span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.more-grid button.active { border-color: var(--ws-primary); background: var(--ws-selected); color: var(--ws-primary); font-weight: 600; }

.drama-workspace > .desktop-sidebar, .drama-workspace > .app-stage > .topbar { display: none; }
.drama-workspace > .app-stage { margin-left: 0; }
.drama-workspace > .app-stage > .content { padding: 0; }

@media (max-width: 767px) {
  .desktop-sidebar, .topbar { display: none; }
  .app-stage {
    margin: 0;
    padding-top: calc(56px + var(--safe-top, 0px));
    padding-bottom: calc(74px + var(--safe-bottom, 0px));
  }
  .content { padding: 12px 12px 20px; }
  .mobile-header {
    position: fixed;
    inset: 0 0 auto 0;
    z-index: 30;
    height: calc(56px + var(--safe-top, 0px));
    padding: var(--safe-top, 0px) 12px 0;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    background: color-mix(in srgb, var(--ws-sidebar) 94%, transparent);
    border-bottom: 1px solid var(--v2-border);
    backdrop-filter: blur(var(--v2-blur));
  }
  .m-header-title { display: grid; gap: 1px; min-width: 0; flex: 1; }
  .m-header-title strong { font-size: 15px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .m-canvas-btn {
    height: 34px;
    padding: 0 10px;
    display: inline-flex;
    align-items: center;
    gap: 5px;
    border-radius: 10px;
    border: 1px solid color-mix(in srgb, var(--ws-primary) 35%, var(--v2-border));
    background: color-mix(in srgb, var(--ws-primary) 12%, var(--ws-surface-soft));
    color: var(--ws-primary);
    font-size: 12px;
    font-weight: 600;
    cursor: pointer;
    white-space: nowrap;
  }
  .m-iris-btn {
    height: 34px;
    padding: 0 9px;
    gap: 5px;
  }
  .mobile-header .avatar-button { width: 34px; height: 34px; border-radius: 10px; }
  .mobile-tabs {
    position: fixed;
    inset: auto 8px calc(8px + var(--safe-bottom, 0px));
    z-index: 30;
    height: 58px;
    padding: 4px;
    display: grid;
    grid-template-columns: repeat(5, 1fr);
    gap: 2px;
    background: color-mix(in srgb, var(--ws-surface-strong) 95%, transparent);
    border: 1px solid var(--v2-border-strong);
    border-radius: 15px;
    box-shadow: 0 10px 30px rgba(0, 0, 0, .42);
    backdrop-filter: blur(var(--v2-blur));
  }
  .mobile-tabs button {
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: 2px;
    color: var(--v2-text-subtle);
    font-size: 10px;
    background: transparent;
    border: 0;
    border-radius: 11px;
    cursor: pointer;
  }
  .mobile-tabs button b { font-weight: 500; }
  .mobile-tabs button.active { color: var(--ws-primary); background: var(--ws-selected); }
  .mobile-tabs button.active b { font-weight: 700; }
  .drama-workspace > .app-stage { padding: 0; }
  .drama-workspace > .mobile-header, .drama-workspace > .mobile-tabs { display: none; }
  .drama-workspace > .app-stage > .content { padding: 0; }
}
</style>
