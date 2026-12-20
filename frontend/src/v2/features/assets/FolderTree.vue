<script setup lang="ts">
import { computed } from 'vue'
import type { FolderNode } from './model'

const props = defineProps<{ tree: FolderNode[]; currentId: number | null; expanded: Set<number> }>()
const emit = defineEmits<{ select: [number]; toggle: [number]; contextmenu: [node: FolderNode, event: MouseEvent] }>()
type Row = { node: FolderNode; depth: number }

const rows = computed(() => {
  const out: Row[] = []
  const walk = (nodes: FolderNode[], depth = 0) =>
    nodes.forEach((node) => {
      out.push({ node, depth })
      if (props.expanded.has(node.id)) walk(node.children || [], depth + 1)
    })
  walk(props.tree)
  return out
})
</script>

<template>
  <nav class="folder-tree" aria-label="素材目录">
    <button
      v-for="row in rows"
      :key="row.node.id"
      type="button"
      :class="{ active: currentId === row.node.id, system: row.node.folder_type !== 'normal' }"
      :style="{ paddingLeft: `${8 + row.depth * 15}px` }"
      @click="emit('select', row.node.id)"
      @contextmenu.prevent="emit('contextmenu', row.node, $event)"
    >
      <span
        class="caret"
        :class="{ empty: !row.node.children?.length }"
        @click.stop="row.node.children?.length && emit('toggle', row.node.id)"
      >
        <StudioIcon
          v-if="row.node.children?.length"
          :name="expanded.has(row.node.id) ? 'down' : 'chevron'"
          :size="13"
        />
        <i v-else class="leaf-dot" />
      </span>
      <span class="folder">
        <StudioIcon :name="row.node.folder_type === 'normal' ? 'assets' : 'calendar'" :size="15" />
      </span>
      <b :title="row.node.name">{{ row.node.name }}</b>
      <small v-if="row.node.resource_count > 0 || currentId === row.node.id">{{ row.node.resource_count }}</small>
    </button>
  </nav>
</template>

<style scoped>
.folder-tree { display: grid; gap: 2px; }
.folder-tree button {
  position: relative;
  min-height: 36px;
  padding-right: 8px;
  display: flex;
  align-items: center;
  gap: 6px;
  color: var(--v2-text-muted);
  background: transparent;
  border: 1px solid transparent;
  border-radius: 9px;
  text-align: left;
  cursor: pointer;
  min-width: 0;
  transition: background .14s ease, color .14s ease;
}
.folder-tree button:hover { color: var(--v2-text); background: var(--v2-surface-soft); }
.folder-tree button.active {
  color: var(--ws-primary);
  background: var(--ws-selected);
  border-color: color-mix(in srgb, var(--ws-primary) 32%, transparent);
}
.caret {
  width: 22px;
  height: 22px;
  display: grid;
  place-items: center;
  flex-shrink: 0;
  border-radius: 6px;
  color: var(--v2-text-subtle);
}
.caret:not(.empty):hover { background: color-mix(in srgb, var(--ws-selected) 30%, transparent); color: var(--v2-text); }
.leaf-dot { width: 4px; height: 4px; border-radius: 50%; background: var(--v2-border-strong); }
.folder { color: var(--v2-primary); display: grid; place-items: center; flex-shrink: 0; opacity: .88; }
.folder-tree button.system .folder { color: var(--v2-text-muted); }
.folder-tree button.active .folder { color: var(--ws-primary); opacity: 1; }
b { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 12.5px; font-weight: 500; }
.folder-tree button.active b { font-weight: 600; }
small {
  padding: 1px 6px;
  border-radius: 999px;
  font-size: 10.5px;
  font-variant-numeric: tabular-nums;
  color: var(--v2-text-subtle);
  background: color-mix(in srgb, var(--v2-surface-soft) 70%, transparent);
}
.folder-tree button.active small { color: var(--ws-primary); background: color-mix(in srgb, var(--ws-primary) 16%, transparent); }
@media (max-width: 700px) {
  .folder-tree button { min-height: 44px; }
  .caret { width: 32px; height: 32px; }
  b { font-size: 13.5px; }
  small { font-size: 11.5px; }
}
</style>
