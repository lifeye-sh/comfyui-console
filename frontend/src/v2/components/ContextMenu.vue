<script setup lang="ts">
import { nextTick, onBeforeUnmount, ref, watch } from 'vue'

export interface ContextMenuItem {
  key: string
  label?: string
  icon?: string
  shortcut?: string
  danger?: boolean
  accent?: boolean
  disabled?: boolean
  divider?: boolean
  action?: () => void
}

const props = defineProps<{
  open: boolean
  x: number
  y: number
  title?: string
  items: ContextMenuItem[]
}>()

const emit = defineEmits<{ close: [] }>()

const menuEl = ref<HTMLElement | null>(null)
const pos = ref({ left: 0, top: 0 })

function clampPosition() {
  const pad = 8
  const vw = window.innerWidth
  const vh = window.innerHeight
  const el = menuEl.value
  const w = el ? el.offsetWidth : 216
  const h = el ? el.offsetHeight : Math.min(360, props.items.length * 36 + 40)
  const left = Math.max(pad, Math.min(props.x, vw - w - pad))
  const top = Math.max(pad, Math.min(props.y, vh - h - pad))
  pos.value = { left, top }
}

function onKeydown(e: KeyboardEvent) {
  if (e.key === 'Escape') {
    e.preventDefault()
    e.stopPropagation()
    emit('close')
  }
}

function onResizeOrScroll() {
  if (props.open) emit('close')
}

watch(
  () => [props.open, props.x, props.y, props.items.length] as const,
  async ([isOpen]) => {
    if (isOpen) {
      pos.value = { left: props.x, top: props.y }
      window.addEventListener('keydown', onKeydown, true)
      window.addEventListener('resize', onResizeOrScroll)
      await nextTick()
      clampPosition()
    } else {
      window.removeEventListener('keydown', onKeydown, true)
      window.removeEventListener('resize', onResizeOrScroll)
    }
  },
  { immediate: true },
)

onBeforeUnmount(() => {
  window.removeEventListener('keydown', onKeydown, true)
  window.removeEventListener('resize', onResizeOrScroll)
})

function pick(item: ContextMenuItem) {
  if (item.disabled || item.divider) return
  emit('close')
  item.action?.()
}
</script>

<template>
  <Teleport to="body">
    <div v-if="open" class="ctx-layer v2-theme">
      <div class="ctx-scrim" @click="emit('close')" @contextmenu.prevent="emit('close')" />
      <div
        ref="menuEl"
        class="ctx-menu"
        role="menu"
        :aria-label="title || '快捷菜单'"
        :style="{ left: `${pos.left}px`, top: `${pos.top}px` }"
        @mousedown.stop
        @click.stop
        @contextmenu.prevent
      >
        <div v-if="title" class="ctx-title">{{ title }}</div>
        <template v-for="item in items" :key="item.key">
          <div v-if="item.divider" class="ctx-divider" role="separator" />
          <button
            v-else
            type="button"
            role="menuitem"
            class="ctx-item"
            :class="{ danger: item.danger, accent: item.accent }"
            :disabled="item.disabled"
            @click="pick(item)"
          >
            <span v-if="item.icon" class="ctx-ico">{{ item.icon }}</span>
            <span class="ctx-label">{{ item.label }}</span>
            <kbd v-if="item.shortcut" class="ctx-kbd">{{ item.shortcut }}</kbd>
          </button>
        </template>
      </div>
    </div>
  </Teleport>
</template>

<style scoped>
.ctx-layer {
  position: fixed;
  inset: 0;
  z-index: 1600;
}
.ctx-scrim {
  position: fixed;
  inset: 0;
}
.ctx-menu {
  position: fixed;
  min-width: 196px;
  max-width: min(268px, calc(100vw - 16px));
  max-height: calc(100dvh - 16px);
  overflow-y: auto;
  padding: 5px;
  display: grid;
  gap: 1px;
  color: var(--ws-text);
  background: color-mix(in srgb, var(--ws-surface-strong) 96%, #000);
  border: 1px solid var(--ws-border-strong);
  border-radius: 11px;
  box-shadow: 0 16px 42px rgba(0, 0, 0, .55);
  backdrop-filter: blur(14px);
}
.ctx-title {
  padding: 5px 10px 6px;
  font-size: 11px;
  font-weight: 600;
  color: var(--ws-text-subtle);
  border-bottom: 1px solid var(--ws-border);
  margin-bottom: 3px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.ctx-divider {
  height: 1px;
  margin: 4px 6px;
  background: var(--ws-border);
}
.ctx-item {
  min-height: 32px;
  padding: 6px 10px;
  display: flex;
  align-items: center;
  gap: 8px;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--ws-text);
  font-size: 12.5px;
  text-align: left;
  cursor: pointer;
  white-space: nowrap;
}
.ctx-item:hover:not(:disabled) {
  background: var(--ws-selected);
  color: var(--ws-primary);
}
.ctx-item.accent {
  color: var(--ws-primary);
  font-weight: 600;
}
.ctx-item.danger {
  color: var(--ws-danger);
}
.ctx-item.danger:hover:not(:disabled) {
  background: color-mix(in srgb, var(--ws-danger) 15%, transparent);
  color: var(--ws-danger);
}
.ctx-item:disabled {
  opacity: .4;
  cursor: not-allowed;
}
.ctx-ico {
  width: 16px;
  text-align: center;
  flex-shrink: 0;
  font-size: 13px;
}
.ctx-label {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
}
.ctx-kbd {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 10px;
  color: var(--ws-text-subtle);
  padding: 1px 4px;
  border-radius: 4px;
  background: color-mix(in srgb, var(--ws-surface-soft) 70%, transparent);
}
</style>
