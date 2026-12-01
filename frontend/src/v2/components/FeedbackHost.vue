<script setup lang="ts">
import { onBeforeUnmount, onMounted } from 'vue'
import { useFeedbackState } from '@/v2/composables/useFeedback'

const { toasts, activeConfirm, removeToast, resolveConfirm } = useFeedbackState()

function onKeyDown(e: KeyboardEvent) {
  if (!activeConfirm.value) return
  if (e.key === 'Escape') {
    e.preventDefault()
    resolveConfirm(false)
  } else if (e.key === 'Enter' && !e.shiftKey && !e.ctrlKey && !e.metaKey) {
    const tag = (e.target as HTMLElement | null)?.tagName
    if (tag !== 'BUTTON' && tag !== 'TEXTAREA') {
      e.preventDefault()
      resolveConfirm(true)
    }
  }
}

onMounted(() => window.addEventListener('keydown', onKeyDown))
onBeforeUnmount(() => window.removeEventListener('keydown', onKeyDown))
</script>

<template>
  <Teleport to="body">
    <div class="fb-toast-stack v2-theme" aria-live="polite" aria-atomic="false">
      <TransitionGroup name="fb-toast">
        <div v-for="item in toasts" :key="item.id" class="fb-toast" :class="item.tone" role="status">
          <span class="fb-toast-dot" />
          <p class="fb-toast-msg">{{ item.message }}</p>
          <button
            v-if="item.action"
            type="button"
            class="fb-toast-act"
            @click="item.action.onClick(); removeToast(item.id)"
          >{{ item.action.label }}</button>
          <button type="button" class="fb-toast-close" aria-label="关闭提示" @click="removeToast(item.id)">✕</button>
        </div>
      </TransitionGroup>
    </div>

    <Transition name="fb-modal">
      <div
        v-if="activeConfirm"
        class="fb-confirm-layer v2-theme"
        role="dialog"
        aria-modal="true"
        :aria-label="activeConfirm.title"
        @click.self="resolveConfirm(false)"
      >
        <section class="fb-confirm-card">
          <div class="fb-sheet-handle" />
          <header>
            <h3>{{ activeConfirm.title }}</h3>
          </header>
          <p class="fb-confirm-msg">{{ activeConfirm.message }}</p>
          <footer>
            <button type="button" class="fb-btn ghost" @click="resolveConfirm(false)">
              {{ activeConfirm.cancelText }}
            </button>
            <button
              type="button"
              class="fb-btn"
              :class="activeConfirm.tone === 'danger' ? 'danger' : 'primary'"
              @click="resolveConfirm(true)"
            >
              {{ activeConfirm.confirmText }}
            </button>
          </footer>
        </section>
      </div>
    </Transition>
  </Teleport>
</template>

<style scoped>
.fb-toast-stack {
  position: fixed;
  right: 20px;
  bottom: calc(20px + var(--safe-bottom, 0px));
  z-index: 2500;
  display: grid;
  gap: 8px;
  max-width: min(380px, calc(100vw - 32px));
  pointer-events: none;
}

.fb-toast {
  pointer-events: auto;
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 11px 14px;
  color: var(--ws-text);
  background: var(--ws-surface-strong);
  border: 1px solid var(--ws-border-strong);
  border-radius: 12px;
  box-shadow: var(--v2-shadow, 0 12px 30px rgba(0, 0, 0, 0.4));
  font-size: 13px;
  line-height: 1.45;
}

.fb-toast-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  flex-shrink: 0;
  background: var(--ws-info);
}
.fb-toast.success .fb-toast-dot { background: var(--ws-success); }
.fb-toast.warn .fb-toast-dot { background: var(--ws-warning); }
.fb-toast.error .fb-toast-dot { background: var(--ws-danger); }
.fb-toast.error { border-color: color-mix(in srgb, var(--ws-danger) 55%, var(--ws-border)); }

.fb-toast-msg {
  margin: 0;
  flex: 1;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.fb-toast-act {
  padding: 4px 10px;
  color: var(--ws-on-primary);
  background: var(--ws-primary);
  border: 0;
  border-radius: 7px;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
}

.fb-toast-close {
  width: 24px;
  height: 24px;
  color: var(--ws-text-subtle);
  background: transparent;
  border: 0;
  border-radius: 6px;
  cursor: pointer;
  flex-shrink: 0;
}
.fb-toast-close:hover {
  color: var(--ws-text);
  background: var(--ws-surface-soft);
}

.fb-confirm-layer {
  position: fixed;
  inset: 0;
  z-index: 2600;
  display: grid;
  place-items: center;
  padding: 16px;
  background: rgba(0, 0, 0, 0.62);
  backdrop-filter: blur(4px);
}

.fb-confirm-card {
  width: min(440px, 100%);
  padding: 20px;
  color: var(--ws-text);
  background: var(--ws-surface-strong);
  border: 1px solid var(--ws-border-strong);
  border-radius: 16px;
  box-shadow: var(--v2-shadow, 0 18px 48px rgba(0, 0, 0, 0.5));
  display: grid;
  gap: 14px;
}

.fb-sheet-handle {
  display: none;
  width: 38px;
  height: 4px;
  margin: -6px auto 2px;
  border-radius: 999px;
  background: var(--ws-border-strong);
}

.fb-confirm-card h3 {
  margin: 0;
  font-size: 16px;
  font-weight: 600;
}

.fb-confirm-msg {
  margin: 0;
  max-height: 50vh;
  overflow-y: auto;
  color: var(--ws-text-muted);
  font-size: 13px;
  line-height: 1.65;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.fb-confirm-card footer {
  display: flex;
  justify-content: flex-end;
  gap: 10px;
}

.fb-btn {
  min-height: 38px;
  padding: 0 16px;
  border-radius: 9px;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  border: 1px solid transparent;
}
.fb-btn.ghost {
  color: var(--ws-text-muted);
  background: var(--ws-surface);
  border-color: var(--ws-border);
}
.fb-btn.primary {
  color: var(--ws-on-primary);
  background: var(--ws-primary);
}
.fb-btn.danger {
  color: #1c0b0e;
  background: var(--ws-danger);
}

.fb-toast-enter-active, .fb-toast-leave-active,
.fb-modal-enter-active, .fb-modal-leave-active {
  transition: opacity 0.18s ease, transform 0.18s ease;
}
.fb-toast-enter-from, .fb-toast-leave-to {
  opacity: 0;
  transform: translateY(10px);
}
.fb-modal-enter-from, .fb-modal-leave-to {
  opacity: 0;
}

@media (max-width: 767px) {
  .fb-toast-stack {
    right: 12px;
    left: 12px;
    top: calc(70px + var(--safe-top, 0px));
    bottom: auto;
    max-width: none;
  }

  .fb-confirm-layer {
    align-items: end;
    padding: 0;
  }

  .fb-confirm-card {
    width: 100%;
    border-radius: 18px 18px 0 0;
    border-left: 0;
    border-right: 0;
    border-bottom: 0;
    padding: 16px 18px calc(18px + var(--safe-bottom, 0px));
  }

  .fb-sheet-handle {
    display: block;
  }

  .fb-confirm-card footer {
    display: grid;
    grid-template-columns: 1fr 1fr;
  }

  .fb-btn {
    min-height: 44px;
  }
}
</style>
