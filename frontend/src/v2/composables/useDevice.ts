import { onScopeDispose, readonly, ref } from 'vue'

const isMobile = ref(false)
const isTablet = ref(false)
const isTouchCoarse = ref(false)

let initialized = false
let refCount = 0
const cleanups: Array<() => void> = []

function updateAll() {
  if (typeof window === 'undefined' || !window.matchMedia) return
  isMobile.value = window.matchMedia('(max-width: 767px)').matches
  isTablet.value = window.matchMedia('(min-width: 768px) and (max-width: 1024px)').matches
  isTouchCoarse.value = window.matchMedia('(hover: none) and (pointer: coarse)').matches
}

function initListeners() {
  if (initialized || typeof window === 'undefined' || !window.matchMedia) return
  initialized = true
  updateAll()
  const queries = [
    window.matchMedia('(max-width: 767px)'),
    window.matchMedia('(min-width: 768px) and (max-width: 1024px)'),
    window.matchMedia('(hover: none) and (pointer: coarse)'),
  ]
  for (const mq of queries) {
    const handler = () => updateAll()
    mq.addEventListener('change', handler)
    cleanups.push(() => mq.removeEventListener('change', handler))
  }
}

export function useDevice() {
  initListeners()
  refCount += 1
  onScopeDispose(() => {
    refCount = Math.max(0, refCount - 1)
    if (refCount === 0 && cleanups.length) {
      while (cleanups.length) cleanups.pop()?.()
      initialized = false
    }
  })

  return {
    isMobile: readonly(isMobile),
    isTablet: readonly(isTablet),
    isTouchCoarse: readonly(isTouchCoarse),
  }
}
