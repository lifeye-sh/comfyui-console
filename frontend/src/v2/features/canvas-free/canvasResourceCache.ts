import { getAccessToken } from '@/api/client'
import { resourceApi, settingsApi, workflowApi } from '@/api/modules'

const MAX_THUMB_CONCURRENCY = 6
const MAX_THUMB_CACHE = 320
const MAX_GRID_THUMB_CACHE = 320
const MAX_META_CACHE = 320

let activeThumbFetches = 0
const thumbWaitQueue: Array<() => void> = []

function withThumbSlot<T>(task: () => Promise<T>): Promise<T> {
  return new Promise((resolve, reject) => {
    const run = () => {
      activeThumbFetches++
      task()
        .then(resolve, reject)
        .finally(() => {
          activeThumbFetches--
          const next = thumbWaitQueue.shift()
          if (next) next()
        })
    }
    if (activeThumbFetches < MAX_THUMB_CONCURRENCY) run()
    else thumbWaitQueue.push(run)
  })
}

let selectOptionsPromise: Promise<Record<string, any>> | null = null
let selectOptionsValue: Record<string, any> | null = null

export async function getSelectOptionsCached(): Promise<Record<string, any>> {
  if (selectOptionsValue) return selectOptionsValue
  if (!selectOptionsPromise) {
    selectOptionsPromise = settingsApi
      .getSelectOptions()
      .then((res: any) => {
        const data = (res || {}) as Record<string, any>
        selectOptionsValue = data
        return data
      })
      .catch(() => {
        selectOptionsPromise = null
        return {}
      })
  }
  return selectOptionsPromise
}

const workflowVersionCache = new Map<string, any>()
const workflowVersionInflight = new Map<string, Promise<any>>()

export async function getWorkflowVersionCached(
  workflowId: number,
  versionId: number,
  forceRefresh = false,
): Promise<any> {
  const key = `${workflowId}:${versionId}`
  if (forceRefresh) {
    workflowVersionCache.delete(key)
    workflowVersionInflight.delete(key)
  }
  if (workflowVersionCache.has(key)) return workflowVersionCache.get(key)
  const pending = workflowVersionInflight.get(key)
  if (pending) return pending

  const req = workflowApi
    .getVersionDetail(workflowId, versionId)
    .then((detail) => {
      workflowVersionCache.set(key, detail)
      workflowVersionInflight.delete(key)
      return detail
    })
    .catch((err) => {
      workflowVersionInflight.delete(key)
      throw err
    })
  workflowVersionInflight.set(key, req)
  return req
}

const resourceMetaCache = new Map<number, any>()
const resourceMetaInflight = new Map<number, Promise<any>>()

export async function getResourceMetaCached(id: number): Promise<any> {
  if (resourceMetaCache.has(id)) {
    const cached = resourceMetaCache.get(id)
    resourceMetaCache.delete(id)
    resourceMetaCache.set(id, cached)
    return cached
  }
  const pending = resourceMetaInflight.get(id)
  if (pending) return pending

  const req = resourceApi
    .get(id)
    .then((detail) => {
      resourceMetaInflight.delete(id)
      resourceMetaCache.set(id, detail)
      if (resourceMetaCache.size > MAX_META_CACHE) {
        const oldestKey = resourceMetaCache.keys().next().value
        if (oldestKey !== undefined) resourceMetaCache.delete(oldestKey)
      }
      return detail
    })
    .catch((err) => {
      resourceMetaInflight.delete(id)
      throw err
    })
  resourceMetaInflight.set(id, req)
  return req
}

const thumbUrlCache = new Map<number, string>()
const thumbUrlInflight = new Map<number, Promise<string>>()
const thumbRefCounts = new Map<number, number>()

const gridThumbUrlCache = new Map<number, string>()
const gridThumbUrlInflight = new Map<number, Promise<string>>()

export function retainThumbUrl(id: number) {
  thumbRefCounts.set(id, (thumbRefCounts.get(id) || 0) + 1)
}

export function releaseThumbUrl(id: number) {
  const next = (thumbRefCounts.get(id) || 0) - 1
  if (next <= 0) thumbRefCounts.delete(id)
  else thumbRefCounts.set(id, next)
}

function evictInactiveThumbs() {
  if (thumbUrlCache.size <= MAX_THUMB_CACHE) return
  for (const key of thumbUrlCache.keys()) {
    if (thumbUrlCache.size <= MAX_THUMB_CACHE) break
    if ((thumbRefCounts.get(key) || 0) > 0) continue
    const url = thumbUrlCache.get(key)
    thumbUrlCache.delete(key)
    if (url) URL.revokeObjectURL(url)
  }
}

export async function fetchAuthenticatedBlob(url: string, signal?: AbortSignal): Promise<Blob> {
  const response = await fetch(url, {
    headers: { Authorization: `Bearer ${getAccessToken() || ''}` },
    signal,
  })
  if (!response.ok) {
    throw Object.assign(new Error('Media request failed'), { status: response.status })
  }
  return response.blob()
}

export async function getThumbObjectUrlCached(
  id: number,
  options?: { fallbackToFile?: boolean },
): Promise<string> {
  const fallbackToFile = options?.fallbackToFile ?? true
  if (thumbUrlCache.has(id)) {
    const existing = thumbUrlCache.get(id)!
    thumbUrlCache.delete(id)
    thumbUrlCache.set(id, existing)
    return existing
  }
  const pending = thumbUrlInflight.get(id)
  if (pending) return pending

  const req = withThumbSlot(async () => {
    let blob: Blob
    try {
      blob = await fetchAuthenticatedBlob(resourceApi.thumbUrl(id))
    } catch (err) {
      if (!fallbackToFile) throw err
      blob = await fetchAuthenticatedBlob(resourceApi.fileUrl(id))
    }
    const objectUrl = URL.createObjectURL(blob)
    thumbUrlCache.set(id, objectUrl)
    evictInactiveThumbs()
    return objectUrl
  }).finally(() => {
    thumbUrlInflight.delete(id)
  })

  thumbUrlInflight.set(id, req)
  return req
}

/** 384px 列表/迷你缩略图缓存（比 /thumb 小 ~5 倍，且绝不回退下载整段视频原文件）。 */
export async function getGridThumbObjectUrlCached(id: number): Promise<string> {
  if (gridThumbUrlCache.has(id)) {
    const existing = gridThumbUrlCache.get(id)!
    gridThumbUrlCache.delete(id)
    gridThumbUrlCache.set(id, existing)
    return existing
  }
  const pending = gridThumbUrlInflight.get(id)
  if (pending) return pending

  const urlForGrid =
    typeof resourceApi.gridThumbUrl === 'function' ? resourceApi.gridThumbUrl(id) : resourceApi.thumbUrl(id)
  const req = withThumbSlot(async () => {
    const blob = await fetchAuthenticatedBlob(urlForGrid)
    const objectUrl = URL.createObjectURL(blob)
    gridThumbUrlCache.set(id, objectUrl)
    if (gridThumbUrlCache.size > MAX_GRID_THUMB_CACHE) {
      const oldestKey = gridThumbUrlCache.keys().next().value
      if (oldestKey !== undefined) {
        const oldestUrl = gridThumbUrlCache.get(oldestKey)
        gridThumbUrlCache.delete(oldestKey)
        if (oldestUrl) URL.revokeObjectURL(oldestUrl)
      }
    }
    return objectUrl
  }).finally(() => {
    gridThumbUrlInflight.delete(id)
  })

  gridThumbUrlInflight.set(id, req)
  return req
}

export function invalidateResourceCache(id: number) {
  resourceMetaCache.delete(id)
  const existing = thumbUrlCache.get(id)
  if (existing) {
    thumbUrlCache.delete(id)
    URL.revokeObjectURL(existing)
  }
  const existingGrid = gridThumbUrlCache.get(id)
  if (existingGrid) {
    gridThumbUrlCache.delete(id)
    URL.revokeObjectURL(existingGrid)
  }
}
