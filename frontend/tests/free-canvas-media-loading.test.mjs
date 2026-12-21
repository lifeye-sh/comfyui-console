import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { effectScope, ref, nextTick } from 'vue'
import ts from 'typescript'

const source = readFileSync(new URL('../src/v2/features/canvas-free/useCanvasMedia.ts', import.meta.url), 'utf8')
const mockApi = 'data:text/javascript,' + encodeURIComponent('export const settingsApi = {}, workflowApi = {}; export const resourceApi = { get: id => globalThis.canvasMediaTest.detail(id), thumbUrl: id => "/thumb/" + id, fileUrl: id => "/file/" + id, streamUrl: id => "/file/" + id + "?token=test-token" }')
const mockAuth = 'data:text/javascript,' + encodeURIComponent('export const getAccessToken = () => "test-token"')
const compile = source => ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } }).outputText
  .replace("'vue'", JSON.stringify(import.meta.resolve('vue')))
  .replace("'@/api/modules'", JSON.stringify(mockApi))
  .replace("'@/api/client'", JSON.stringify(mockAuth))
const cache = compile(readFileSync(new URL('../src/v2/features/canvas-free/canvasResourceCache.ts', import.meta.url), 'utf8'))
const cacheUrl = 'data:text/javascript;base64,' + Buffer.from(cache).toString('base64')
const { invalidateResourceCache } = await import(cacheUrl)
const js = compile(source).replace("'./canvasResourceCache'", JSON.stringify(cacheUrl))
const { useCanvasMedia } = await import('data:text/javascript;base64,' + Buffer.from(js).toString('base64'))
const tick = () => new Promise(resolve => setImmediate(resolve))

function setup(t, detail, fetcher) {
  const original = { fetch: globalThis.fetch, create: URL.createObjectURL, revoke: URL.revokeObjectURL }
  const revoked = []
  const blobs = new Map()
  let count = 0
  invalidateResourceCache(1)
  invalidateResourceCache(2)
  globalThis.canvasMediaTest = { detail }
  globalThis.fetch = fetcher
  URL.createObjectURL = blob => { const url = 'blob:test-' + ++count; blobs.set(url, blob); return url }
  URL.revokeObjectURL = url => revoked.push(url)
  const scope = effectScope()
  const id = ref(1)
  const media = scope.run(() => useCanvasMedia(id))
  t.after(() => {
    scope.stop()
    globalThis.fetch = original.fetch
    URL.createObjectURL = original.create
    URL.revokeObjectURL = original.revoke
    delete globalThis.canvasMediaTest
  })
  return { media, id, scope, revoked, blobs }
}

test('video loads a poster first and switches to authenticated stream URL on activation', async t => {
  let finish
  const pending = new Promise(resolve => { finish = resolve })
  const requests = []
  const { media } = setup(t, async () => ({ media_type: 'video' }), async (url, options) => {
    requests.push(url)
    assert.equal(options.headers.Authorization, 'Bearer test-token')
    return pending
  })
  await tick()
  assert.equal(media.mediaLoading.value, true)
  assert.equal(media.broken.value, false)
  assert.equal(media.mediaType.value, 'video')
  finish(new Response('poster', { headers: { 'Content-Type': 'image/jpeg' } }))
  await tick()
  assert.deepEqual(requests, ['/thumb/1'])
  assert.equal(media.mediaUrl.value, '')
  await media.activateVideo()
  // 流式播放直接赋值带 token 的 Range URL，不再整文件 fetch 进内存 Blob
  assert.deepEqual(requests, ['/thumb/1'])
  assert.equal(media.mediaUrl.value, '/file/1?token=test-token')
  assert.equal(media.mediaLoading.value, false)
  assert.equal(media.broken.value, false)
})

test('resource details recover legacy image type; missing thumbnail falls back to authenticated original', async t => {
  const requests = []
  const { media } = setup(t, async () => ({ media_type: 'image' }), async (url, options) => {
    requests.push(url)
    assert.equal(options.headers.Authorization, 'Bearer test-token')
    return new Response('image', { status: url.includes('thumb') ? 404 : 200 })
  })
  await tick()
  assert.deepEqual(requests, ['/thumb/1', '/file/1'])
  assert.equal(media.mediaType.value, 'image')
  assert.ok(media.thumb.value)
  assert.equal(media.broken.value, false)
})

test('retry rechecks metadata and can recover from missing resource', async t => {
  let exists = false
  const { media } = setup(t, async () => {
    if (!exists) throw { response: { status: 404 } }
    return { media_type: 'audio' }
  }, async () => new Response('audio'))
  await tick()
  assert.match(media.mediaError.value, /不存在/)
  exists = true
  await media.retryMedia()
  assert.equal(media.mediaType.value, 'audio')
  assert.ok(media.mediaUrl.value)
  assert.equal(media.broken.value, false)
})

test('switching resources updates stream URL and disposal clears active video state', async t => {
  const { media, id, scope } = setup(t, async () => ({ media_type: 'video' }), async () => new Response('poster'))
  await tick()
  await media.activateVideo()
  assert.equal(media.mediaUrl.value, '/file/1?token=test-token')
  id.value = 2
  await nextTick()
  await tick()
  assert.equal(media.mediaUrl.value, '')
  await media.activateVideo()
  assert.equal(media.mediaUrl.value, '/file/2?token=test-token')
  scope.stop()
  assert.equal(media.mediaUrl.value, '')
})

test('decode failure retries original image and reports an unsupported codec precisely', async t => {
  const requests = []
  const { media } = setup(t, async () => ({ media_type: 'image' }), async url => {
    requests.push(url)
    return new Response('image')
  })
  await tick()
  media.onMediaError()
  await tick()
  assert.deepEqual(requests, ['/thumb/1', '/file/1'])
  assert.equal(media.broken.value, false)
  media.onMediaError()
  assert.match(media.mediaError.value, /无法解码/)
  await media.retryMedia()
  assert.equal(media.broken.value, false)
})

test('missing video poster does not download full video file and releaseFullImage restores thumb', async t => {
  const requests = []
  const { media } = setup(t, async () => ({ media_type: 'video' }), async url => {
    requests.push(url)
    return new Response('missing', { status: 404 })
  })
  await tick()
  assert.deepEqual(requests, ['/thumb/1'])
  assert.equal(media.thumb.value, '')
  assert.equal(media.broken.value, false)

  const imgRequests = []
  const imgCtx = setup(t, async () => ({ media_type: 'image' }), async url => {
    imgRequests.push(url)
    return new Response('img-data')
  })
  await tick()
  const initialThumb = imgCtx.media.thumb.value
  assert.ok(initialThumb)
  await imgCtx.media.ensureFullImage()
  const fullUrl = imgCtx.media.thumb.value
  assert.notEqual(fullUrl, initialThumb)
  imgCtx.media.releaseFullImage()
  assert.equal(imgCtx.media.thumb.value, initialThumb)
  assert.ok(imgCtx.revoked.includes(fullUrl))
})
