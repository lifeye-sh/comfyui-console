<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { resourceApi } from '@/api/modules'
import { fetchAuthenticatedBlob } from './canvasResourceCache'

const props = defineProps<{ ids: number[] }>()
defineEmits<{ close: [] }>()
const dialog = ref<HTMLDialogElement>()
const players: HTMLVideoElement[] = []
const controller = new AbortController()
const urls: string[] = []
const overlay = ref(false)
const opacity = ref(50)
const duration = ref(0)
const position = ref(0)
const playing = ref(false)
const error = ref('')
let frame = 0

function ready() {
  const length = Math.min(...players.map(p => p.duration))
  if (Number.isFinite(length) && length > 0) duration.value = length
}
function pause() {
  cancelAnimationFrame(frame)
  playing.value = false
  players.forEach(p => p.pause())
}
function seek(time: number) {
  position.value = time
  players.forEach(p => { p.currentTime = time })
}
function tick() {
  if (!playing.value) return
  const [a, b] = players
  if (a.currentTime >= duration.value || a.ended || b.ended) return finish()
  position.value = a.currentTime
  if (!b.seeking && Math.abs(a.currentTime - b.currentTime) > 0.06) b.currentTime = a.currentTime
  frame = requestAnimationFrame(tick)
}
function finish() {
  pause()
  seek(duration.value)
}
async function toggle() {
  if (playing.value) {
    pause()
    seek(players[0].currentTime)
    return
  }
  if (position.value >= duration.value) seek(0)
  playing.value = true
  try {
    await Promise.all(players.map(p => p.play()))
    cancelAnimationFrame(frame)
    tick()
  } catch {
    if (playing.value) fail()
  }
}
function fail() {
  pause()
  error.value = '视频加载或播放失败，请检查素材和浏览器格式支持。'
}
onMounted(() => {
  dialog.value!.showModal()
  players.push(...Array.from(dialog.value!.querySelectorAll('video')))
  props.ids.forEach(async (id, i) => {
    try {
      const blob = await fetchAuthenticatedBlob(resourceApi.fileUrl(id), controller.signal)
      if (controller.signal.aborted) return
      urls[i] = URL.createObjectURL(blob)
      players[i].src = urls[i]
    } catch {
      if (!controller.signal.aborted) fail()
    }
  })
})
onBeforeUnmount(() => {
  controller.abort()
  pause()
  urls.forEach(url => URL.revokeObjectURL(url))
})
</script>

<template>
  <Teleport to="body">
    <dialog ref="dialog" aria-label="视频同步对比" @keydown.stop @close="$emit('close')">
      <header>
        <strong>同步对比</strong>
        <button :aria-pressed="!overlay" @click="overlay = false">并排</button>
        <button :aria-pressed="overlay" @click="overlay = true">叠加</button>
        <button class="close" @click="dialog?.close()">关闭</button>
      </header>
      <div class="stage" :class="{ overlay }">
        <video v-for="(id, i) in ids" :key="i" muted playsinline preload="auto"
          :aria-label="'素材 ' + id" :style="{ opacity: overlay && i ? opacity / 100 : 1 }"
          @loadedmetadata="ready" @ended="finish" @error="fail" />
      </div>
      <p v-if="error" role="alert">{{ error }}</p>
      <p v-else-if="!duration">正在加载两段视频…</p>
      <template v-else>
        <label v-if="overlay">B 不透明度
          <input v-model.number="opacity" type="range" min="0" max="100" />{{ opacity }}%
        </label>
        <footer>
          <button @click="toggle">{{ playing ? '暂停' : '播放' }}</button>
          <input type="range" aria-label="同步定位" min="0" :max="duration" step="0.001"
            :value="position" @input="pause(); seek(($event.target as HTMLInputElement).valueAsNumber)" />
          {{ position.toFixed(2) }} / {{ duration.toFixed(2) }} s
        </footer>
        <small>A #{{ ids[0] }} · B #{{ ids[1] }}　静音对比，播放至较短视频结束</small>
      </template>
    </dialog>
  </Teleport>
</template>

<style scoped>
dialog { width: min(1060px, 94vw); box-sizing: border-box; background: #191b20; color: #eee; border: 1px solid #41444b; border-radius: 14px; padding: 16px; }
dialog::backdrop { background: #000b; }
header, footer, label { display: flex; gap: 10px; align-items: center; font-size: 13px; font-variant-numeric: tabular-nums; }
button { background: #32353c; color: inherit; border: none; padding: 7px 10px; border-radius: 7px; cursor: pointer; }
button[aria-pressed=true] { background: #e0e5ef; color: #191b20; }
.close { margin-left: auto; }
.stage { display: grid; grid-template-columns: repeat(2, minmax(0,1fr)); gap: 2px; margin: 14px 0; }
video { width: 100%; height: 54dvh; object-fit: contain; background: black; }
.overlay { grid-template-columns: 1fr; }
.overlay video { grid-area: 1 / 1; }
input { min-width: 0; flex: 1; accent-color: #abcaff; }
label { margin-bottom: 12px; }
small { display: block; color: #b7bcc6; margin-top: 8px; }
</style>
