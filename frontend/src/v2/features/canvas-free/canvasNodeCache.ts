/** 画布节点共享的轻量只读配置缓存（60s TTL + 并发去重）。
 * 避免画布内多个 Tela/Gemini 节点在首载或平移重挂时重复打爆后端接口。
 */
import { http } from '@/api/client'
import { imageProviderApi, type ImageProvider } from '@/api/modules'

const TTL_MS = 60_000
const V2_CONFIG = { baseURL: '/api/v2' }

type CacheEntry<T> = { ts: number; data: T }

let providersCache: CacheEntry<ImageProvider[]> | null = null
let providersInflight: Promise<ImageProvider[]> | null = null

export async function getImageProvidersCached(force = false): Promise<ImageProvider[]> {
  if (!force && providersCache && Date.now() - providersCache.ts < TTL_MS) {
    return providersCache.data
  }
  if (!providersInflight) {
    providersInflight = imageProviderApi
      .list()
      .then((list) => {
        const enabled = (list || []).filter((p) => p.enabled)
        providersCache = { ts: Date.now(), data: enabled }
        return enabled
      })
      .finally(() => {
        providersInflight = null
      })
  }
  return providersInflight
}

type TelaStation = { id: number; name: string }
let stationsCache: CacheEntry<TelaStation[]> | null = null
let stationsInflight: Promise<TelaStation[]> | null = null

export async function getTelaStationsCached(force = false): Promise<TelaStation[]> {
  if (!force && stationsCache && Date.now() - stationsCache.ts < TTL_MS) {
    return stationsCache.data
  }
  if (!stationsInflight) {
    stationsInflight = http
      .get('/tela/stations', V2_CONFIG)
      .then((res) => {
        const rows = (res.data || []) as TelaStation[]
        stationsCache = { ts: Date.now(), data: rows }
        return rows
      })
      .finally(() => {
        stationsInflight = null
      })
  }
  return stationsInflight
}

const capsCache = new Map<number, CacheEntry<any>>()
const capsInflight = new Map<number, Promise<any>>()

export async function getTelaCapabilitiesCached(stationId: number, force = false): Promise<any> {
  const hit = capsCache.get(stationId)
  if (!force && hit && Date.now() - hit.ts < TTL_MS) {
    return hit.data
  }
  let req = capsInflight.get(stationId)
  if (!req) {
    req = http
      .get(`/tela/${stationId}/capabilities`, V2_CONFIG)
      .then((res) => {
        capsCache.set(stationId, { ts: Date.now(), data: res.data })
        return res.data
      })
      .finally(() => {
        capsInflight.delete(stationId)
      })
    capsInflight.set(stationId, req)
  }
  return req
}
