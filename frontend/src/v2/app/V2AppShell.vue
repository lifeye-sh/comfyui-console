<script setup lang="ts">
import { version as consoleVersion } from "../../../package.json"
import { computed, onMounted, ref } from 'vue'
import { RouterView, useRoute, useRouter } from 'vue-router'
import { genTypeApi } from '@/api/modules'
import { useAuthStore } from '@/stores/auth'
import { disconnectWs } from '@/ws/client'
import GlassDrawer from '@/v2/components/GlassDrawer.vue'
import V2Button from '@/v2/components/V2Button.vue'
import { buildV2Menu, filterV2Menu, type GenerationMenu, type V2MenuItem } from '@/v2/app/menu'
import { setUiPreference, isAIAssistantEnabled } from '@/v2/app/featureFlags'
import AssistantOrb from '@/v2/features/assistant/AssistantOrb.vue'
import '@/v2/styles/base.css'

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()
const collapsed = ref(localStorage.getItem('v2-sidebar-collapsed') === 'true')
const expanded = ref(new Set(['creation', 'creation-image', 'tasks', 'assets']))
const generationMenu = ref<Partial<GenerationMenu>>({})
const mobileGenerationOpen = ref(false)
const mobileMoreOpen = ref(false)
const profileOpen = ref(false)
const isCanvasRoute = computed(() => /^\/v2\/canvas(\/\d+)?$/.test(route.path))
const dramaWorkspace = computed(() => isCanvasRoute.value)

const menu = computed(() => filterV2Menu(buildV2Menu(generationMenu.value), auth.user?.role))
const generationItems = computed(() => menu.value.find((item) => item.key === 'creation')?.children || [])
const currentLabel = computed(() => {
  for (const item of menu.value) {
    if (item.to === route.path) return item.label
    const child = item.children?.find((entry) => entry.to === route.path || (entry.to && route.path.startsWith(entry.to)))
    if (child) return child.label
    for (const group of item.children || []) { const nested=group.children?.find(entry=>entry.to===route.path||(entry.to&&route.path.startsWith(entry.to)));if(nested)return nested.label }
  }
  return String(route.meta.title || '系统概览')
})

onMounted(async () => {
  try { generationMenu.value = await genTypeApi.menu() } catch { generationMenu.value = {} }
})

function toggleSidebar() {
  collapsed.value = !collapsed.value
  localStorage.setItem('v2-sidebar-collapsed', String(collapsed.value))
}
function toggleGroup(key: string) {
  const next = new Set(expanded.value)
  next.has(key) ? next.delete(key) : next.add(key)
  expanded.value = next
}
function navIcon(key:string) {
  if (key.includes('video') || key.includes('drama')) return 'drama'
  if (key.includes('audio')) return 'audio'
  if (key.includes('image') || key.includes('gallery')) return 'creation'
  if (key.includes('workflow') || key.includes('scheme')) return 'workflows'
  if (key.includes('task') || key.includes('batch')) return 'tasks'
  if (key.includes('library') || key.includes('asset')) return 'assets'
  if (key.includes('user')) return 'user'
  if (key.includes('settings') || key.includes('config')) return 'system'
  return 'file'
}
function navigate(item: V2MenuItem) {
  if (item.to === '/gallery/') { window.open(item.to, '_blank', 'noopener,noreferrer'); return }
  if (item.to) router.push(item.to)
  else if (item.children?.length) toggleGroup(item.key)
}
function backToV1() { setUiPreference('v1'); router.push('/v1') }
function logout() { disconnectWs(); auth.logout(); router.push('/login') }
</script>

<template>
  <div class="v2-app v2-theme" :class="{ 'sidebar-collapsed': collapsed, 'drama-workspace': dramaWorkspace }">
    
    <aside class="desktop-sidebar" aria-label="V2 主导航">
      <div class="brand"><span class="brand-mark"><StudioIcon name="drama" :size="25"/></span><div class="brand-copy"><strong>Comfy Console</strong><small>MEDIA WORKSPACE · v{{ consoleVersion }}</small></div></div>
      <nav class="side-nav">
        <div v-for="item in menu" :key="item.key" class="nav-section">
          <button class="nav-item" :class="{ active: item.to === route.path }" :title="collapsed ? item.label : undefined" @click="navigate(item)">
            <span class="nav-icon"><StudioIcon :name="item.key"/></span><span class="nav-label">{{ item.label }}</span><span v-if="item.children" class="nav-caret" :class="{ open: expanded.has(item.key) }"><StudioIcon name="down"/></span>
          </button>
          <div v-if="item.children && expanded.has(item.key) && !collapsed" class="nav-children">
            <template v-for="child in item.children" :key="child.key"><button :disabled="!child.to&&!child.children" :class="{ active: child.to === route.path, 'category-button': child.children }" @click="navigate(child)"><span><StudioIcon :name="navIcon(child.key)" :size="16"/></span>{{ child.label }}<i v-if="child.children"><StudioIcon name="down"/></i></button><div v-if="child.children&&expanded.has(child.key)" class="nav-grandchildren"><button v-for="entry in child.children" :key="entry.key" :class="{active:entry.to===route.path}" @click="navigate(entry)">{{ entry.label }}</button></div></template>
          </div>
        </div>
      </nav>
      <div class="sidebar-foot"><button class="nav-item" title="折叠侧栏" @click="toggleSidebar"><span class="nav-icon"><StudioIcon name="collapse"/></span><span class="nav-label">折叠侧栏</span></button></div>
    </aside>

    <section class="app-stage">
      <header class="topbar">
        <div><small>COMFYUI CONSOLE / V2</small><strong>{{ currentLabel }}</strong></div>
        <div class="top-actions">
          <button class="avatar-button" :aria-expanded="profileOpen" aria-label="打开用户菜单" @click="profileOpen = !profileOpen">{{ auth.user?.username?.slice(0, 1)?.toUpperCase() || 'U' }}</button>
          <div v-if="profileOpen" class="profile-menu">
            <strong>{{ auth.user?.username }}</strong>
            <small>{{ auth.user?.role === 'admin' ? '管理员' : '普通用户' }}</small>
            <button @click="router.push('/v2/design-system'); profileOpen = false">组件规范</button>
            <button @click="backToV1">切换旧版</button>
            <button @click="logout">退出登录</button>
          </div>
        </div>
      </header>
      <main class="content"><RouterView /></main>
    </section>

    <header class="mobile-header"><div><small>COMFY CONSOLE V2</small><strong>{{ currentLabel }}</strong></div><button class="avatar-button" aria-label="打开更多菜单" @click="mobileMoreOpen = true">{{ auth.user?.username?.slice(0, 1)?.toUpperCase() || 'U' }}</button></header>
    <nav class="mobile-tabs" aria-label="移动端主导航">
      <button :class="{ active: route.path === '/v2' }" @click="router.push('/v2')"><span><StudioIcon name="overview"/></span>概览</button>
      <button :class="{ active: route.path.startsWith('/v2/generate') || isCanvasRoute }" @click="mobileGenerationOpen = true"><span><StudioIcon name="creation"/></span>创作</button>
      <button :class="{ active: route.path.startsWith('/v2/tasks') || route.path.startsWith('/v2/batches') }" @click="router.push('/v2/tasks')"><span><StudioIcon name="tasks"/></span>任务</button>
      <button :class="{ active: route.path.startsWith('/v2/assets') }" @click="router.push('/v2/assets')"><span><StudioIcon name="assets"/></span>素材</button>
      <button :class="{ active: mobileMoreOpen }" @click="mobileMoreOpen = true"><span><StudioIcon name="circle"/></span>更多</button>
    </nav>
    <GlassDrawer :open="mobileGenerationOpen" title="创作与生成" @close="mobileGenerationOpen = false">
      <div class="generation-list">
        <section v-for="group in generationItems" :key="group.key">
          <template v-if="group.children?.length">
            <h3>{{ group.label }}</h3>
            <button v-for="item in group.children" :key="item.key" :disabled="!item.to" @click="navigate(item); mobileGenerationOpen = false">
              <span><StudioIcon :name="navIcon(group.key)"/></span>
              <div><strong>{{ item.label }}</strong><small>创建新的生成任务</small></div>
              <b><StudioIcon name="chevron"/></b>
            </button>
          </template>
          <button v-else-if="group.to" @click="navigate(group); mobileGenerationOpen = false">
            <span><StudioIcon :name="navIcon(group.key)"/></span>
            <div><strong>{{ group.label }}</strong><small>进入{{ group.label }}工作台</small></div>
            <b><StudioIcon name="chevron"/></b>
          </button>
        </section>
      </div>
    </GlassDrawer>
    <GlassDrawer :open="mobileMoreOpen" title="更多功能" @close="mobileMoreOpen = false">
      <div class="more-drawer">
        <div class="more-user">
          <div>
            <strong>{{ auth.user?.username }}</strong>
            <small>{{ auth.user?.role === 'admin' ? '管理员' : '普通用户' }}</small>
          </div>
          <V2Button variant="ghost" @click="logout">退出登录</V2Button>
        </div>
        <section v-for="section in menu.filter(m => m.children?.length && m.key !== 'creation')" :key="section.key" class="more-section">
          <h3>{{ section.label }}</h3>
          <div class="more-grid">
            <button
              v-for="item in section.children"
              :key="item.key"
              type="button"
              :class="{ active: item.to === route.path }"
              @click="navigate(item); mobileMoreOpen = false"
            >
              <span>{{ item.label }}</span>
            </button>
          </div>
        </section>
        <section class="more-section">
          <h3>外观与版本</h3>
          <div class="more-grid">
            <button type="button" @click="router.push('/v2/design-system'); mobileMoreOpen = false"><span>组件规范</span></button>
            <button type="button" @click="backToV1"><span>切换旧版 (V1)</span></button>
          </div>
        </section>
      </div>
    </GlassDrawer>
    <AssistantOrb v-if="isAIAssistantEnabled() && (!dramaWorkspace || isCanvasRoute)" />
  </div>
</template>

<style scoped>
.v2-app { min-height:100dvh; position:relative; overflow-x:hidden; background:var(--v2-bg); }
.ambient { position:fixed; width:520px; height:520px; border-radius:50%; filter:blur(15px); pointer-events:none; opacity:.22; }.ambient-one { left:-180px; bottom:-220px; background:var(--ws-surface-soft); }.ambient-two { right:-180px; top:-220px; background:var(--ws-surface-soft); }
.desktop-sidebar { position:fixed; inset:0 auto 0 0; z-index:20; width:var(--v2-sidebar-width); display:flex; flex-direction:column; background:var(--ws-sidebar); border-right:1px solid var(--v2-border); backdrop-filter:blur(var(--v2-blur)); transition:width .2s ease; }
.brand { height:var(--v2-topbar-height); padding:0 20px; display:flex; align-items:center; gap:12px; border-bottom:1px solid var(--v2-border); overflow:hidden; }.brand-mark { width:38px; min-width:38px; height:38px; display:grid; place-items:center; font-weight:800; background:var(--ws-surface-soft); border-radius:12px; box-shadow:0 8px 22px rgba(101,119,245,.35); }.brand-copy { display:grid; white-space:nowrap; }.brand-copy strong { font-size:14px; }.brand-copy small,.topbar small,.mobile-header small { color:var(--v2-text-subtle); font-size:10px; letter-spacing:.1em; }
.side-nav { flex:1; overflow:auto; padding:14px 10px; }.nav-section { margin-bottom:3px; }.nav-item { width:100%; min-height:44px; padding:0 12px; display:flex; align-items:center; gap:12px; color:var(--v2-text-muted); background:transparent; border:1px solid transparent; border-radius:12px; cursor:pointer; text-align:left; }.nav-item:hover,.nav-item.active { color:var(--v2-text); background:var(--v2-surface-soft); border-color:var(--v2-border); }.nav-icon { width:24px; min-width:24px; text-align:center; font-size:18px; }.nav-label { flex:1; white-space:nowrap; }.nav-caret { transition:transform .2s; }.nav-caret.open { transform:rotate(180deg); }.nav-children { margin:3px 0 8px 48px; display:grid; gap:2px; }.nav-children button { min-height:34px; padding:0 10px; color:var(--v2-text-subtle); background:transparent; border:0; border-radius:8px; cursor:pointer; text-align:left; }.nav-children button:hover,.nav-children button.active { color:var(--v2-text); background:var(--v2-surface-soft); }.nav-children button:disabled { cursor:default; }.sidebar-foot { padding:10px; border-top:1px solid var(--v2-border); }
.app-stage { min-height:100dvh; margin-left:var(--v2-sidebar-width); position:relative; transition:margin .2s ease; }.topbar { height:var(--v2-topbar-height); padding:0 24px; display:flex; align-items:center; justify-content:space-between; gap:16px; background:color-mix(in srgb, var(--ws-sidebar) 90%, transparent); border-bottom:1px solid var(--v2-border); backdrop-filter:blur(var(--v2-blur)); position:sticky; top:0; z-index:15; }.topbar > div:first-child { display:grid; gap:4px; }.top-actions { display:flex; align-items:center; gap:8px; position:relative; }.avatar-button { width:40px; height:40px; color:var(--ws-text); font-weight:700; background:var(--ws-surface-soft); border:1px solid color-mix(in srgb, var(--ws-border) 60%, transparent); border-radius:12px; cursor:pointer; }.profile-menu { position:absolute; top:50px; right:0; width:196px; padding:16px; display:grid; gap:7px; background:var(--v2-surface-strong); border:1px solid var(--v2-border); border-radius:14px; box-shadow:var(--v2-shadow); backdrop-filter:blur(var(--v2-blur)); z-index:40; }.profile-menu small { color:var(--v2-text-muted); }.profile-menu button { padding:9px 0; color:var(--v2-text-muted); background:transparent; border:0; border-top:1px solid var(--v2-border); cursor:pointer; text-align:left; }.profile-menu button:hover { color:var(--v2-text); }.content { padding:clamp(18px,3vw,36px); position:relative; z-index:1; }
.sidebar-collapsed .desktop-sidebar { width:var(--v2-sidebar-collapsed); }.sidebar-collapsed .app-stage { margin-left:var(--v2-sidebar-collapsed); }.sidebar-collapsed .brand-copy,.sidebar-collapsed .nav-label,.sidebar-collapsed .nav-caret { display:none; }.sidebar-collapsed .brand { padding:0 22px; }.sidebar-collapsed .nav-item { justify-content:center; padding:0; }.sidebar-collapsed .sidebar-foot .nav-icon { transform:rotate(180deg); }
.mobile-header,.mobile-tabs { display:none; }.category-button{display:flex!important;align-items:center;gap:7px!important;color:var(--v2-text-muted)!important}.category-button span{width:18px}.category-button i{margin-left:auto;font-style:normal}.nav-grandchildren{margin:0 0 5px 19px;padding-left:10px;display:grid;border-left:1px solid var(--v2-border)}.nav-grandchildren button{min-height:31px!important}.generation-list { display:grid; gap:16px; }.generation-list section{display:grid;gap:8px}.generation-list h3{margin:0;color:var(--v2-text-muted);font-size:13px}.generation-list button { min-height:64px; padding:12px 14px; display:flex; align-items:center; gap:14px; color:var(--v2-text); background:var(--v2-surface-soft); border:1px solid var(--v2-border); border-radius:14px; cursor:pointer; text-align:left; }.generation-list button > span { width:36px; height:36px; display:grid; place-items:center; background:color-mix(in srgb, var(--ws-selected) 35%, transparent); border-radius:10px; }.generation-list button div { flex:1; display:grid; gap:4px; }.generation-list small { color:var(--v2-text-muted); }
.more-drawer { display:grid; gap:18px; }.more-user { display:flex; align-items:center; justify-content:space-between; padding:12px 14px; background:var(--v2-surface-soft); border:1px solid var(--v2-border); border-radius:14px; }.more-user div { display:grid; gap:3px; }.more-user small { color:var(--v2-text-muted); font-size:12px; }.more-section { display:grid; gap:8px; }.more-section h3 { margin:0; font-size:12px; color:var(--v2-text-muted); }.more-grid { display:grid; grid-template-columns:repeat(2, minmax(0, 1fr)); gap:8px; }.more-grid button { min-height:46px; padding:10px 12px; color:var(--v2-text); background:var(--v2-surface-soft); border:1px solid var(--v2-border); border-radius:12px; cursor:pointer; text-align:left; font-size:13px; }.more-grid button.active { border-color:var(--ws-primary); background:var(--ws-selected); color:var(--ws-primary); }
.drama-workspace>.desktop-sidebar,.drama-workspace>.app-stage>.topbar{display:none}.drama-workspace>.app-stage{margin-left:0}.drama-workspace>.app-stage>.content{padding:0}
@media (max-width: 767px) {
  .desktop-sidebar,.topbar { display:none; }.app-stage { margin:0; padding-top:calc(60px + var(--safe-top, 0px)); padding-bottom:calc(74px + var(--safe-bottom, 0px)); }.content { padding:14px 14px 22px; }.mobile-header { position:fixed; inset:0 0 auto 0; z-index:30; height:calc(60px + var(--safe-top, 0px)); padding:var(--safe-top, 0px) 14px 0; display:flex; align-items:center; justify-content:space-between; background:color-mix(in srgb, var(--ws-sidebar) 94%, transparent); border-bottom:1px solid var(--v2-border); backdrop-filter:blur(var(--v2-blur)); }.mobile-header > div { display:grid; gap:2px; }.mobile-tabs { position:fixed; inset:auto 8px calc(8px + var(--safe-bottom, 0px)); z-index:30; height:60px; padding:5px; display:grid; grid-template-columns:repeat(5,1fr); background:color-mix(in srgb, var(--ws-surface-strong) 94%, transparent); border:1px solid var(--v2-border-strong); border-radius:14px; box-shadow:var(--v2-shadow); backdrop-filter:blur(var(--v2-blur)); }.mobile-tabs button { display:grid; place-items:center; gap:1px; color:var(--v2-text-subtle); font-size:10px; background:transparent; border:0; border-radius:10px; cursor:pointer; }.mobile-tabs button span { font-size:18px; }.mobile-tabs button.active { color:var(--ws-primary); background:var(--ws-selected); }
  .drama-workspace>.app-stage{padding:0}.drama-workspace>.mobile-header,.drama-workspace>.mobile-tabs{display:none}.drama-workspace>.app-stage>.content{padding:0}
}
</style>
