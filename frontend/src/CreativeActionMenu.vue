<script setup lang="ts" generic="Action extends string">
import { ref, useId, watch } from 'vue'

defineProps<{
  label: string
  compact?: boolean
  actions: readonly { id: Action; label: string; danger?: boolean }[]
}>()
const emit = defineEmits<{ select: [action: Action] }>()
const root = ref<HTMLElement | null>(null)
const trigger = ref<HTMLButtonElement | null>(null)
const open = ref(false)
const alignStart = ref(false)
const panelId = useId()
const panelWidth = 156

function toggle() {
  open.value = !open.value
  if (open.value) {
    alignPanel()
    trigger.value?.focus()
  }
}

function closeOutside(event: PointerEvent) {
  if (root.value && !event.composedPath().includes(root.value)) open.value = false
}

function closeOnFocusLeave(event: FocusEvent) {
  if (event.relatedTarget instanceof Node && !root.value?.contains(event.relatedTarget)) open.value = false
}

function closeAndRestoreFocus() {
  open.value = false
  trigger.value?.focus()
}

function closeOnEscape(event: KeyboardEvent) {
  if (!open.value) return
  event.preventDefault()
  event.stopPropagation()
  closeAndRestoreFocus()
}

function select(action: Action) {
  closeAndRestoreFocus()
  emit('select', action)
}

function alignPanel() {
  if (trigger.value) alignStart.value = trigger.value.getBoundingClientRect().right < panelWidth + 8
}

watch(open, (visible, _, onCleanup) => {
  if (!visible) return
  document.addEventListener('pointerdown', closeOutside, true)
  window.addEventListener('resize', alignPanel)
  onCleanup(() => {
    document.removeEventListener('pointerdown', closeOutside, true)
    window.removeEventListener('resize', alignPanel)
  })
}, { flush: 'post' })
</script>

<template>
  <div ref="root" class="action-menu" :class="{ compact }" @focusout="closeOnFocusLeave" @keydown.esc="closeOnEscape">
    <button ref="trigger" type="button" class="action-trigger" :aria-label="label" :aria-expanded="open" :aria-controls="panelId" @click="toggle">
      <span v-if="compact" class="action-ellipsis" aria-hidden="true">…</span>
      <template v-else>{{ label }}<span class="action-chevron" aria-hidden="true"></span></template>
    </button>
    <div v-show="open" :id="panelId" class="action-panel" :class="{ 'align-start': alignStart }" :style="{ width: `${panelWidth}px` }">
      <button v-for="action in actions" :key="action.id" type="button" class="action-item" :class="{ danger: action.danger }" @click="select(action.id)">
        {{ action.label }}
      </button>
    </div>
  </div>
</template>

<style scoped>
.action-menu { position:relative; flex-shrink:0; }
.action-trigger {
  display:inline-flex; align-items:center; justify-content:center; gap:9px;
  min-height:40px; padding:0 12px; border:1px solid var(--erp-control-border); border-radius:8px;
  background:var(--erp-surface); color:var(--erp-text); font-size:13px; font-weight:600; white-space:nowrap;
}
.action-trigger:hover { background:var(--erp-surface-subtle); border-color:var(--erp-muted); }
.action-trigger[aria-expanded='true'] { background:var(--erp-primary-tint); border-color:var(--erp-primary-border); color:var(--erp-primary-hover); }
.action-trigger:focus-visible,.action-item:focus-visible { outline:2px solid var(--erp-primary); outline-offset:2px; }
.action-chevron { width:7px; height:7px; margin:-3px 1px 0; border:solid currentColor; border-width:0 1.5px 1.5px 0; transform:rotate(45deg); }
[aria-expanded='true'] .action-chevron { margin-top:3px; transform:rotate(225deg); }
.compact .action-trigger { min-height:34px; width:34px; padding:0; color:var(--erp-text-secondary); }
.action-ellipsis { margin-top:-4px; font-size:19px; line-height:1; }
.action-panel {
  position:absolute; z-index:4; inset-inline-end:0; top:calc(100% + 7px); display:grid; gap:2px;
  padding:6px; border:1px solid var(--erp-border); border-radius:10px;
  background:var(--erp-surface); box-shadow:0 8px 26px rgb(var(--erp-shadow-rgb) / 12%), 0 2px 5px rgb(var(--erp-shadow-rgb) / 6%);
}
.action-panel.align-start { inset-inline:0 auto; }
.action-item {
  min-height:36px; padding:6px 9px; border:0; border-radius:5px; text-align:start; white-space:nowrap;
  background:transparent; color:var(--erp-text); font-size:13px; font-weight:500;
}
.action-item:hover,.action-item:focus-visible { background:var(--erp-primary-tint); }
.action-item.danger { position:relative; margin-top:9px; color:#a8262d; }
.action-item.danger::before { content:''; position:absolute; inset-inline:0; top:-6px; border-top:1px solid var(--erp-border); }
.action-item.danger:hover,.action-item.danger:focus-visible { background:#fff0f0; }
@media (max-width:780px) {
  .action-item { min-height:42px; }
}
</style>
