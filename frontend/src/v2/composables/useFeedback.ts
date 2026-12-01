import { readonly, ref } from 'vue'

export type ToastTone = 'success' | 'info' | 'warn' | 'error'

export interface ToastAction {
  label: string
  onClick: () => void
}

export interface ToastOptions {
  duration?: number
  action?: ToastAction
}

export interface ToastItem {
  id: number
  tone: ToastTone
  message: string
  action?: ToastAction
}

export interface ConfirmOptions {
  title?: string
  message: string
  confirmText?: string
  cancelText?: string
  tone?: 'default' | 'danger'
}

interface PendingConfirm {
  title: string
  message: string
  confirmText: string
  cancelText: string
  tone: 'default' | 'danger'
  resolve: (value: boolean) => void
}

const toasts = ref<ToastItem[]>([])
const activeConfirm = ref<PendingConfirm | null>(null)
const confirmQueue: PendingConfirm[] = []
let seq = 1

function removeToast(id: number) {
  toasts.value = toasts.value.filter((t) => t.id !== id)
}

function pushToast(tone: ToastTone, message: string, opts?: ToastOptions) {
  const id = seq++
  const item: ToastItem = { id, tone, message: String(message || ''), action: opts?.action }
  toasts.value = [...toasts.value.slice(-4), item]
  const duration = opts?.duration ?? (tone === 'error' ? 4500 : 3200)
  if (duration > 0 && typeof window !== 'undefined') {
    window.setTimeout(() => removeToast(id), duration)
  }
  return id
}

export const toast = {
  success: (message: string, opts?: ToastOptions) => pushToast('success', message, opts),
  info: (message: string, opts?: ToastOptions) => pushToast('info', message, opts),
  warn: (message: string, opts?: ToastOptions) => pushToast('warn', message, opts),
  error: (message: string, opts?: ToastOptions) => pushToast('error', message, opts),
  dismiss: removeToast,
}

function pumpConfirmQueue() {
  if (!activeConfirm.value && confirmQueue.length > 0) {
    activeConfirm.value = confirmQueue.shift() || null
  }
}

export function confirmDialog(input: string | ConfirmOptions): Promise<boolean> {
  const opts: ConfirmOptions = typeof input === 'string' ? { message: input } : input
  return new Promise((resolve) => {
    confirmQueue.push({
      title: opts.title || '请确认',
      message: opts.message,
      confirmText: opts.confirmText || '确认',
      cancelText: opts.cancelText || '取消',
      tone: opts.tone || 'default',
      resolve,
    })
    pumpConfirmQueue()
  })
}

export function resolveConfirm(result: boolean) {
  const current = activeConfirm.value
  if (!current) return
  activeConfirm.value = null
  current.resolve(result)
  pumpConfirmQueue()
}

export function useFeedbackState() {
  return {
    toasts: readonly(toasts),
    activeConfirm: readonly(activeConfirm),
    removeToast,
    resolveConfirm,
  }
}
