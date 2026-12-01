<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { shortDramaApi, type DramaEpisode, type ShortDramaProject } from '@/api/modules'
import AICallLogPanel from './AICallLogPanel.vue'

const props = defineProps<{ active: 'script' | 'manifest' | 'assets' | 'spatial' | 'director' | 'quality'; pageTitle: string; saveState?: string; saveTone?: 'normal' | 'error' }>()
const route = useRoute(); const router = useRouter()
const projectId = computed(() => Number(route.params.projectId))
const selectedEpisodeId = ref(0)
const routeEpisodeId = computed(() => Number(route.params.episodeId || route.query.episode_id) || 0)
const episodeId = computed(() => routeEpisodeId.value || selectedEpisodeId.value)
const project = ref<ShortDramaProject | null>(null)
const episodes = ref<DramaEpisode[]>([])
const hasManifest = ref(false)
const navItems = [
  { icon: 'assets', label: '立项与剧本', phase: 'P0–P1', key: 'story' },
  { icon: 'user', label: '数字资产包', phase: 'P2', key: 'assets' },
  { icon: 'pin', label: '空间与分镜', phase: 'P3', key: 'spatial' },
  { icon: 'drama', label: '视频制作', phase: 'P4', key: 'director' },
  { icon: 'check', label: '质检与交付', phase: 'P5', key: 'quality' },
]
const currentEpisode = computed(() => episodes.value.find((episode) => episode.id === episodeId.value) || episodes.value[0] || null)

async function loadContext() {
  try {
    const [overview, script] = await Promise.all([
      shortDramaApi.overview(projectId.value),
      shortDramaApi.screenplay(projectId.value),
    ])
    project.value = overview.project; episodes.value = script.episodes
    selectedEpisodeId.value = routeEpisodeId.value || script.episodes[0]?.id || 0
    const manifestList = episodeId.value ? await shortDramaApi.scriptManifests(projectId.value, episodeId.value).catch(() => []) : []
    hasManifest.value = manifestList.length > 0
  } catch { /* 页面主体负责显示详细错误 */ }
}
function openView(view: 'script' | 'manifest') {
  if (view === 'manifest' && !hasManifest.value) return
  void router.push(`/v2/drama/projects/${projectId.value}/episodes/${episodeId.value}/${view}`)
}
function openEpisode(event: Event) {
  const id = Number((event.target as HTMLSelectElement).value)
  if (!id) return
  selectedEpisodeId.value = id
  if (props.active === 'assets') void router.push({ path: `/v2/drama/projects/${projectId.value}/assets`, query: { episode_id: id } })
  else void router.push(`/v2/drama/projects/${projectId.value}/episodes/${id}/${props.active}`)
}
function openNav(key: string) {
  const routes: Record<string, string> = {
    story: `/v2/drama/projects/${projectId.value}/episodes/${episodeId.value}/script`,
    assets: `/v2/drama/projects/${projectId.value}/assets?episode_id=${episodeId.value}`,
    spatial: '/v2/drama/projects/'+projectId.value+'/episodes/'+episodeId.value+'/spatial',
    director: '/v2/drama/projects/'+projectId.value+'/episodes/'+episodeId.value+'/director',
    quality: '/v2/drama/projects/'+projectId.value+'/episodes/'+episodeId.value+'/quality',
  }
  void router.push(routes[key])
}
const aiLogOpen = ref(false)
const mobileNavOpen = ref(false)
onMounted(loadContext)
</script>

<template>
  <div class="project-shell" :class="{'director-shell':active==='director'}">
    <aside class="project-sidebar" :class="{ 'mobile-open': mobileNavOpen }" aria-label="漫剧项目主菜单">
      <div class="project-brand"><span><StudioIcon name="drama" :size="24"/></span><div><strong>漫剧制作</strong><small>COMFY DIRECTOR</small></div><button type="button" class="mobile-drawer-close" aria-label="关闭菜单" @click="mobileNavOpen = false">✕</button></div>
      <button class="back-library" @click="mobileNavOpen = false; router.push(`/v2/drama/projects/${projectId}`)">‹ 返回项目总览</button>
      <section class="project-context"><small>当前项目</small><strong :title="project?.name">{{ project?.name || '加载中…' }}</strong><label><span>当前集数</span><select :value="episodeId" @change="openEpisode($event); mobileNavOpen = false"><option v-for="episode in episodes" :key="episode.id" :value="episode.id">第 {{ episode.number }} 集{{ episode.title && episode.title !== `第 ${episode.number} 集` ? ` · ${episode.title}` : '' }}</option></select></label></section>
      <nav class="project-nav">
        <button v-for="entry in navItems" :key="entry.key" :class="{ active: entry.key === active || (entry.key === 'story' && (active === 'script' || active === 'manifest')) }" @click="openNav(entry.key); mobileNavOpen = false"><i><StudioIcon :name="entry.icon"/></i><span>{{ entry.label }}</span><small>{{ entry.phase }}</small></button>
      </nav>
      <div class="project-secondary"><button @click="aiLogOpen = true; mobileNavOpen = false">☰ AI 调用日志</button><button @click="mobileNavOpen = false; router.push(`/v2/drama/projects/${projectId}`)">⌂ 项目总览</button><button @click="mobileNavOpen = false; router.push('/v2/assets')">◇ 素材库</button><button @click="mobileNavOpen = false; router.push('/v2/tasks')">☷ 任务日志</button></div>
      <footer><button @click="mobileNavOpen = false; router.push('/v2')">← 返回 Comfy Console</button></footer>
    </aside>
    <div v-if="mobileNavOpen" class="mobile-nav-scrim" @click="mobileNavOpen = false" />

    <section class="project-stage">
      <header class="context-bar">
        <div class="mobile-context"><button class="mobile-menu-btn" @click="mobileNavOpen = true" aria-label="打开项目菜单">☰</button><button @click="router.push('/v2/drama/projects')" aria-label="上一项"><StudioIcon name="back"/></button><div><small>{{ project?.name || '漫剧项目' }} · 第 {{ currentEpisode?.number || 1 }} 集</small><strong>{{ pageTitle }}</strong></div></div>
        <div v-if="active === 'script' || active === 'manifest'" class="view-tabs" role="tablist" aria-label="剧本页面切换"><button :class="{ active: active === 'script' }" @click="openView('script')">剧本与故事</button><button :class="{ active: active === 'manifest' }" :disabled="!hasManifest" :title="hasManifest ? '查看拍摄清单' : '生成分镜脚本后可查看'" @click="openView('manifest')">拍摄清单<span v-if="hasManifest"><StudioIcon name="circle"/></span></button></div>
        <div v-else class="stage-label">{{ active === 'assets' ? 'P2 · 数字资产包' : active === 'spatial' ? 'P3 · 空间与分镜' : active === 'director' ? 'P4 · 视频制作' : 'P5 · 质检与交付' }}</div>
        <div class="context-status"><span v-if="saveState" :class="saveTone">{{ saveState }}</span><slot name="actions" /></div>
      </header>
      <main class="project-content"><slot /></main>
    </section>

    <div v-if="aiLogOpen" class="ai-log-drawer" @click.self="aiLogOpen = false">
      <div class="ai-log-drawer-body">
        <div class="ai-log-drawer-head"><b>AI 调用日志</b><button class="ai-log-close" @click="aiLogOpen = false" aria-label="关闭"><StudioIcon name="close"/></button></div>
        <AICallLogPanel :project-id="projectId" />
      </div>
    </div>
  </div>
</template>

<style scoped>
.project-shell{height:100vh;min-height:0;overflow:hidden;display:grid;grid-template-columns:248px minmax(0,1fr);color:var(--ws-text);background:var(--ws-bg-elevated)}.project-sidebar{position:relative;height:100vh;min-height:0;overflow:hidden;display:flex;flex-direction:column;background:var(--ws-bg-elevated);border-right:1px solid var(--ws-border);z-index:10}.project-brand{height:70px;padding:0 22px;display:flex;align-items:center;gap:12px;border-bottom:1px solid var(--ws-border)}.project-brand>span{width:36px;height:36px;display:grid;place-items:center;color:var(--ws-text);background:var(--ws-surface-soft);border-radius:10px;font-weight:800}.project-brand div{display:grid}.project-brand strong{font-size:18px}.project-brand small{color:var(--ws-text-muted);font-size:9px;letter-spacing:.16em}.back-library{margin:16px 18px 10px;height:42px;color:var(--ws-text);background:var(--ws-surface);border:1px solid var(--ws-border);border-radius:9px;cursor:pointer}.project-context{padding:14px 22px 18px;display:grid;gap:7px;border-bottom:1px solid var(--ws-border)}.project-context>small,.project-context label span{color:var(--ws-text-muted);font-size:10px}.project-context>strong{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.project-context label{margin-top:8px;display:grid;gap:6px}.project-context select{width:100%;padding:9px 10px;color:var(--ws-text);background:var(--ws-surface-soft);border:0;border-radius:999px;color:var(--ws-text)}.project-nav{padding:14px 10px;display:grid;overflow:auto;gap:4px}.project-nav button{min-height:55px;padding:0 13px;display:grid;grid-template-columns:28px 1fr auto;align-items:center;gap:8px;color:var(--ws-text-muted);background:transparent;border:1px solid transparent;border-radius:10px;cursor:pointer;text-align:left}.project-nav button:hover,.project-nav button.active{color:var(--ws-primary);background:var(--ws-selected);border-color:var(--ws-border);box-shadow:0 5px 15px rgba(64,50,31,.06)}.project-nav button.active{border-left:3px solid var(--ws-border)}.project-nav i{font-style:normal;font-size:17px}.project-nav small{color:var(--ws-text-muted);font:9px ui-monospace,monospace}.project-secondary{margin-top:auto;padding:10px 20px;display:grid;gap:2px;border-top:1px solid var(--ws-border)}.project-secondary button,.project-sidebar footer button{padding:8px 0;color:var(--ws-text-muted);background:none;border:0;cursor:pointer;text-align:left}.project-sidebar footer{padding:8px 20px 15px}.project-stage{min-width:0;min-height:0;height:100vh;display:grid;grid-template-rows:64px minmax(0,1fr);overflow:hidden}.context-bar{position:relative;top:auto;z-index:8;height:64px;padding:0 22px;display:grid;grid-template-columns:minmax(220px,1fr) auto minmax(220px,1fr);align-items:center;gap:18px;background:var(--ws-surface);border-bottom:1px solid var(--ws-border);backdrop-filter:blur(12px)}.mobile-context{display:flex;align-items:center;gap:10px}.mobile-context button{display:none}.mobile-context div{display:grid;gap:3px}.mobile-context small{color:var(--ws-text-muted);font-size:10px}.mobile-context strong{font-size:14px}.view-tabs{padding:4px;display:flex;background:var(--ws-bg-elevated);border:1px solid var(--ws-border);border-radius:10px}.view-tabs button{min-height:34px;padding:0 18px;color:var(--ws-text-muted);background:transparent;border:0;border-radius:7px;cursor:pointer}.view-tabs button.active{color:var(--ws-primary);background:var(--ws-selected);box-shadow:0 2px 8px rgba(54,43,28,.09)}.view-tabs button:disabled{opacity:.42;cursor:not-allowed}.view-tabs span{margin-left:6px;color:var(--ws-success);font-size:8px}.context-status{display:flex;justify-content:flex-end;align-items:center;gap:8px;color:var(--ws-text-muted);font-size:12px}.context-status .error{color:var(--ws-danger)}.project-content{min-width:0;min-height:0;overflow:auto}.director-shell .project-content{overflow:auto}
.stage-label{color:var(--ws-text-muted);font:10px ui-monospace,monospace;letter-spacing:.12em}
.ai-log-drawer{position:fixed;inset:0;z-index:40;display:flex;justify-content:flex-end;background:rgba(24,20,15,.35)}
.ai-log-drawer-body{width:min(560px,92vw);padding:18px;overflow:auto;background:var(--ws-bg-elevated);box-shadow:-12px 0 40px rgba(40,30,15,.18)}
.ai-log-drawer-head{display:flex;align-items:center;justify-content:space-between;margin-bottom:14px}
.ai-log-drawer-head b{font-size:16px}
.ai-log-close{width:30px;height:30px;color:var(--ws-text-muted);background:var(--ws-surface);border:1px solid var(--ws-border);border-radius:8px;cursor:pointer}
.mobile-drawer-close, .mobile-nav-scrim { display:none; }
@media(max-width:1024px){.project-shell{grid-template-columns:72px minmax(0,1fr)}.project-brand{padding:0 18px}.project-brand div,.back-library,.project-context,.project-nav span,.project-nav small,.project-secondary button,.project-sidebar footer{display:none}.project-nav{padding:14px 8px}.project-nav button{padding:0;display:grid;grid-template-columns:1fr;place-items:center}.project-nav button.active{border-left:1px solid var(--ws-border)}.project-brand>span{min-width:36px}}
@media(max-width:767px){
  .project-shell{display:block;height:auto;min-height:100dvh;overflow:visible;padding-bottom:var(--safe-bottom, 0px)}
  .project-sidebar{display:none}
  .project-sidebar.mobile-open{display:flex;position:fixed;inset:0 auto 0 0;width:min(300px, 84vw);height:100dvh;z-index:1200;box-shadow:12px 0 40px rgba(0,0,0,.55);padding-bottom:var(--safe-bottom, 0px)}
  .project-sidebar.mobile-open .project-brand div,.project-sidebar.mobile-open .back-library,.project-sidebar.mobile-open .project-context,.project-sidebar.mobile-open .project-nav span,.project-sidebar.mobile-open .project-nav small,.project-sidebar.mobile-open .project-secondary button,.project-sidebar.mobile-open footer{display:grid}
  .project-sidebar.mobile-open .project-brand{padding:0 16px}
  .project-sidebar.mobile-open .project-nav{padding:14px 10px}
  .project-sidebar.mobile-open .project-nav button{padding:0 13px;grid-template-columns:28px 1fr auto;place-items:center start}
  .project-sidebar.mobile-open .mobile-drawer-close{display:grid;place-items:center;margin-left:auto;width:32px;height:32px;color:var(--ws-text);background:var(--ws-surface);border:1px solid var(--ws-border);border-radius:8px;cursor:pointer}
  .mobile-nav-scrim{display:block;position:fixed;inset:0;z-index:1150;background:rgba(0,0,0,.55);backdrop-filter:blur(3px)}
  .project-stage{height:auto;min-height:100dvh;display:block;overflow:visible}
  .context-bar{height:auto;min-height:60px;padding:calc(8px + var(--safe-top, 0px)) 12px 8px;grid-template-columns:1fr auto}
  .mobile-context button{display:grid;place-items:center;width:34px;height:34px;color:var(--ws-text);background:var(--ws-bg-elevated);border:1px solid var(--ws-border);border-radius:8px;cursor:pointer}
  .mobile-context small{display:none}
  .view-tabs{grid-column:1/-1;grid-row:2;width:100%;box-sizing:border-box}
  .view-tabs button{flex:1}
  .context-status{grid-column:2;grid-row:1}
  .project-content,.director-shell .project-content{min-height:calc(100dvh - 112px);overflow:visible}
}
</style>

<style scoped>
.project-shell{background:var(--ws-bg)}.project-sidebar,.context-bar{background:var(--ws-sidebar)}.project-brand>span{background:var(--ws-selected);color:var(--ws-primary)}.project-nav button.active{background:var(--ws-selected);color:var(--ws-primary);border-color:var(--ws-primary)}
</style>
