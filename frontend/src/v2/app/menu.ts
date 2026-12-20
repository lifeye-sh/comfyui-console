import { isV5CanvasEnabled } from '@/v2/app/featureFlags'

export type V2MenuItem = {
  key: string
  label: string
  icon: string
  to?: string
  adminOnly?: boolean
  badge?: string
  description?: string
  children?: V2MenuItem[]
}

export type GenerationMenu = Partial<Record<'image' | 'video' | 'audio' | 'tool', Array<{ code: string; name: string }>>>

export function buildV2Menu(generationMenu?: Partial<GenerationMenu>): V2MenuItem[] {
  const generationGroups: V2MenuItem[] = (['image', 'video', 'audio'] as const).map((media) => ({
    key: `creation-${media}`,
    label: media === 'image' ? '图片生成' : media === 'video' ? '视频生成' : '音频生成',
    icon: media === 'video' ? 'drama' : media === 'audio' ? 'audio' : 'creation',
    children: [
      ...(media === 'image' ? [{ key: 'pose-gallery', label: 'AI 角色图库', icon: 'camera', to: '/gallery/', description: '外链角色参考库' }] : []),
      ...(generationMenu?.[media] || []).map((type) => ({
        key: `generate-${type.code}`,
        label: type.name,
        icon: media === 'video' ? 'drama' : media === 'audio' ? 'audio' : 'creation',
        to: `/v2/generate/${type.code}`,
      })),
    ],
  })).filter((group) => group.children.length)

  // 工具类（图片反推、中英互译）独立分组，不归入 image/video/audio
  const tools: Array<{ code: string; name: string }> = generationMenu?.tool || []
  const toolsGroup: V2MenuItem[] = tools.length ? [{
    key: 'creation-tools',
    label: '系统工具',
    icon: 'bolt',
    children: tools.map((t) => ({
      key: `generate-${t.code}`,
      label: t.name,
      icon: 'bolt',
      to: `/v2/generate/${t.code}`,
    })),
  }] : []

  // 自由画布（m05057）：独立功能挂在创作生成下，从短剧项目内迁出
  const canvasGroup: V2MenuItem[] = isV5CanvasEnabled()
    ? [{ key: 'free-canvas', label: '自由画布', icon: 'workflows', to: '/v2/canvas', badge: 'Studio', description: '节点式创作与多轨剪辑台' }]
    : []

  return [
    { key: 'overview', label: '系统概览', icon: 'overview', to: '/v2' },
    { key: 'creation', label: '创作生成', icon: 'creation', children: [...canvasGroup, ...generationGroups, ...toolsGroup] },
    {
      key: 'tasks',
      label: '任务中心',
      icon: 'tasks',
      children: [
        { key: 'task-list', label: '任务管理', icon: 'tasks', to: '/v2/tasks' },
        { key: 'batches', label: '批次任务', icon: 'copy', to: '/v2/batches' },
      ],
    },
    {
      key: 'assets',
      label: '素材中心',
      icon: 'assets',
      children: [
        { key: 'library', label: '素材库', icon: 'assets', to: '/v2/assets' },
        { key: 'reference-video', label: '参考视频', icon: 'drama', to: '/v2/reference-videos' },
        { key: 'prompt-library', label: '提示词库', icon: 'edit', to: '/v2/prompts' },
        { key: 'recycle', label: '回收站', icon: 'rotate', to: '/v2/recycle-bin' },
      ],
    },
    {
      key: 'system',
      label: '系统配置',
      icon: 'system',
      adminOnly: true,
      children: [
        { key: 'generation-types', label: '生成类型配置', icon: 'badge', to: '/v2/settings/generation-types' },
        { key: 'workflows-manage', label: '工作流管理', icon: 'workflows', to: '/v2/workflows' },
        { key: 'ai-settings', label: 'AI 模型配置', icon: 'robot', to: '/v2/settings/ai' },
        { key: 'tela', label: 'Tela MCP', icon: 'bolt', to: '/v2/settings/tela' },
        { key: 'image-providers', label: '图片模型配置', icon: 'camera', to: '/v2/settings/image-providers' },
        { key: 'nodes', label: '运行监控', icon: 'chart', to: '/v2/settings/nodes' },
        { key: 'users', label: '用户与权限', icon: 'user', to: '/v2/settings/users' },
        { key: 'settings', label: '系统设置', icon: 'system', to: '/v2/settings/system' },
        { key: 'audit', label: '审计日志', icon: 'file', to: '/v2/settings/audit' },
      ],
    },
  ]
}

export function filterV2Menu(items: V2MenuItem[], role?: string): V2MenuItem[] {
  return items
    .filter((item) => !item.adminOnly || role === 'admin')
    .map((item) => ({ ...item, children: item.children ? filterV2Menu(item.children, role) : undefined }))
}

export function isRouteMatch(to: string | undefined, currentPath: string): boolean {
  if (!to || to === '/gallery/') return false
  if (to === '/v2') return currentPath === '/v2'
  return currentPath === to || currentPath.startsWith(`${to}/`)
}

export function isMenuItemActive(item: V2MenuItem, currentPath: string): boolean {
  if (isRouteMatch(item.to, currentPath)) return true
  return Boolean(item.children?.some((child) => isMenuItemActive(child, currentPath)))
}

export function collectActiveAncestors(items: V2MenuItem[], currentPath: string): string[] {
  const keys: string[] = []
  const walk = (list: V2MenuItem[], trail: string[]): boolean => {
    for (const item of list) {
      if (isRouteMatch(item.to, currentPath)) {
        keys.push(...trail)
        return true
      }
      if (item.children?.length && walk(item.children, [...trail, item.key])) {
        return true
      }
    }
    return false
  }
  walk(items, [])
  return keys
}

export function findMenuBreadcrumb(items: V2MenuItem[], currentPath: string): string[] {
  const walk = (list: V2MenuItem[], trail: string[]): string[] | null => {
    for (const item of list) {
      const next = [...trail, item.label]
      if (isRouteMatch(item.to, currentPath)) return next
      if (item.children?.length) {
        const hit = walk(item.children, next)
        if (hit) return hit
      }
    }
    return null
  }
  return walk(items, []) || []
}

export function filterMenuByQuery(items: V2MenuItem[], rawQuery: string): V2MenuItem[] {
  const q = rawQuery.trim().toLowerCase()
  if (!q) return items
  const out: V2MenuItem[] = []
  for (const item of items) {
    const selfMatch = item.label.toLowerCase().includes(q) || item.key.toLowerCase().includes(q)
    if (item.children?.length) {
      const matchedChildren = selfMatch ? item.children : filterMenuByQuery(item.children, q)
      if (matchedChildren.length) out.push({ ...item, children: matchedChildren })
    } else if (selfMatch) {
      out.push(item)
    }
  }
  return out
}
