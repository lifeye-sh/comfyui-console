import { getAccessToken } from '@/api/client'
import type { CanvasDraft } from './canvasDraft'

export type StoredDraft = { key: string; boardKey: string; time: number; draft: CanvasDraft }
let database: Promise<IDBDatabase> | undefined
let writer: string | undefined

function open() {
  database ??= new Promise<IDBDatabase>((resolve, reject) => {
    const req = indexedDB.open('comfy-canvas-drafts', 1)
    req.onupgradeneeded = () => req.result.createObjectStore('drafts', { keyPath: 'key' }).createIndex('board', 'boardKey')
    req.onsuccess = () => resolve(req.result)
    req.onerror = () => reject(req.error)
  }).catch(e => { database = undefined; throw e })
  return database
}

export function draftKeys(boardId: number) {
  // The subject, unlike the access token, remains stable across token refreshes.
  const claim = getAccessToken()?.split('.')[1]
  if (!claim) throw new Error('无法确定草稿所属账户')
  const bytes = Uint8Array.from(atob(claim.replace(/-/g, '+').replace(/_/g, '/')), c => c.charCodeAt(0))
  const owner = JSON.parse(new TextDecoder().decode(bytes)).sub
  if (typeof owner !== 'string' || !owner) throw new Error('无法确定草稿所属账户')
  if (!writer) {
    const navigation = performance.getEntriesByType('navigation')[0] as PerformanceNavigationTiming | undefined
    const previous = navigation?.type !== 'navigate' && sessionStorage.getItem('cc_canvas_writer')
    writer = previous || Array.from(crypto.getRandomValues(new Uint32Array(4))).join('-')
    sessionStorage.setItem('cc_canvas_writer', writer)
  }
  const boardKey = JSON.stringify([owner, boardId])
  return { boardKey, key: boardKey + ':' + writer }
}

export async function draftsFor(boardId: number): Promise<StoredDraft[]> {
  const { boardKey } = draftKeys(boardId)
  const db = await open()
  return new Promise((resolve, reject) => {
    const req = db.transaction('drafts').objectStore('drafts').index('board').getAll(boardKey)
    req.onsuccess = () => resolve(req.result.sort((a: StoredDraft, b: StoredDraft) => b.time - a.time))
    req.onerror = () => reject(req.error)
  })
}

export async function writeDraft(boardId: number, draft: CanvasDraft | null) {
  const keys = draftKeys(boardId)
  // Vue graph records may be reactive. Snapshot before the first await.
  const record = draft && { ...keys, time: Date.now(), draft: JSON.parse(JSON.stringify(draft)) }
  const db = await open()
  await new Promise<void>((resolve, reject) => {
    const tx = db.transaction('drafts', 'readwrite')
    const store = tx.objectStore('drafts')
    if (record) store.put(record)
    else store.delete(keys.key)
    tx.oncomplete = () => resolve()
    tx.onabort = tx.onerror = () => reject(tx.error)
  })
}
