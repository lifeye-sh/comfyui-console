<script setup lang="ts">
const emit = defineEmits<{ reset: [] }>()
</script>

<template>
  <button type="button" class="auto-size nodrag" title="恢复自适应大小" @click.stop="emit('reset')">自适应</button>
</template>

<style scoped>
.auto-size {
  margin-left: auto;
  padding: 2px 5px;
  font-size: 10px;
  color: var(--ws-text-muted);
  white-space: nowrap;
  cursor: pointer;
  border: 1px solid var(--ws-border);
  border-radius: 5px;
  background: var(--ws-surface-soft);
}
.auto-size:hover {
  color: var(--ws-primary);
}
</style>
