<script setup lang="ts">
// 框选 Run 浮条：显示选中生成节点数 + Run 提交（100% 先入平台队列）。
const props = defineProps<{
  x: number
  y: number
  generatorCount: number
  running: boolean
}>()
const emit = defineEmits<{ run: []; clear: [] }>()
</script>

<template>
  <Teleport to="body">
    <div v-if="generatorCount > 0" class="run-bar v2-theme" :style="{ left: `${x}px`, top: `${y}px` }" @mousedown.stop>
      <span class="tip">
        已选 <b>{{ generatorCount }}</b> 个生成节点
        <em>无门禁 · 无审批 · 任务先入平台队列</em>
      </span>
      <button class="go" :disabled="running" @click="emit('run')">
        {{ running ? '提交中…' : `▶ Run (${generatorCount})` }}
      </button>
      <button class="clear" title="取消选择" @click="emit('clear')">✕</button>
    </div>
  </Teleport>
</template>

<style scoped>
.run-bar {
  position: fixed;
  z-index: 1280;
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px 10px;
  color: var(--ws-text);
  background: var(--ws-surface-strong);
  border: 1px solid color-mix(in srgb, var(--ws-primary) 45%, var(--ws-border-strong));
  border-radius: 12px;
  box-shadow: 0 18px 48px rgba(0, 0, 0, 0.5);
  font-size: 12px;
}
.tip {
  display: grid;
  gap: 1px;
}
.tip b {
  color: var(--ws-primary);
}
.tip em {
  color: var(--ws-text-subtle);
  font-size: 10px;
  font-style: normal;
}
.go {
  padding: 6px 16px;
  color: var(--ws-on-primary);
  font-size: 12px;
  font-weight: 700;
  cursor: pointer;
  background: var(--ws-primary);
  border: 0;
  border-radius: 9px;
}
.go:hover:not(:disabled) {
  background: var(--ws-primary-strong);
}
.go:disabled {
  opacity: 0.55;
  cursor: default;
}
.clear {
  display: grid;
  place-items: center;
  width: 24px;
  height: 24px;
  color: var(--ws-text-subtle);
  font-size: 11px;
  cursor: pointer;
  background: transparent;
  border: 0;
  border-radius: 7px;
}
.clear:hover {
  color: var(--ws-text);
  background: var(--ws-surface-soft);
}
</style>
