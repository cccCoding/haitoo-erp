<script setup lang="ts">
import {onUnmounted, ref, useId} from 'vue'

defineProps<{label:string; warning?:boolean; compact?:boolean; hint?:string}>()
const id = useId()
const trigger = ref<HTMLButtonElement>()
const panel = ref<HTMLElement>()

function position() {
  window.removeEventListener('resize',position)
  const box = trigger.value?.getBoundingClientRect()
  const el = panel.value
  if (!box || !el || !el.matches(':popover-open')) return
  window.addEventListener('resize',position)
  const gap = 8
  const below = box.bottom + gap
  const above = box.top - el.offsetHeight - gap
  const top = below + el.offsetHeight < window.innerHeight - gap ? below : above
  el.style.top = Math.max(gap,top)+'px'
  el.style.left = Math.max(gap,Math.min(box.right-el.offsetWidth,window.innerWidth-el.offsetWidth-gap))+'px'
}
onUnmounted(()=>window.removeEventListener('resize',position))
</script>

<template>
  <button ref="trigger" class="analysis-info" :class="{warning,compact}" type="button"
    :aria-label="label" :title="hint || label" :popovertarget="id">
    <svg viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.4" aria-hidden="true">
      <circle cx="8" cy="8" r="6.5"/>
      <path :d="warning?'M8 4v5m0 1.5V12':'M8 4v1.5M8 7v5'"/>
    </svg>
    <span v-if="!compact">{{label}}</span>
  </button>
  <div :id="id" ref="panel" popover="auto" class="analysis-popover" @beforetoggle="panel?.removeAttribute('style')" @toggle="position">
    <strong>{{label}}</strong>
    <slot/>
  </div>
</template>

<style scoped>
button.analysis-info{display:inline-flex;align-items:center;justify-content:center;gap:4px;padding:4px 7px;vertical-align:middle;border:0;border-radius:6px;font-weight:500;font-family:inherit;font-size:12px;line-height:18px;background:transparent;color:var(--erp-primary);white-space:nowrap;cursor:pointer}
button.analysis-info.compact{padding:2px}
button.analysis-info.warning{background:#fff6e7;color:#994b07}
button.analysis-info:hover{background:var(--erp-primary-soft);color:var(--erp-primary)}
.analysis-popover{position:fixed;inset:auto;margin:0;box-sizing:border-box;width:min(360px,100vw - 16px);max-height:min(420px,100dvh - 16px);overflow:auto;padding:14px 16px;border:1px solid var(--erp-border);border-radius:10px;background:var(--erp-surface);color:var(--erp-text);box-shadow:0 8px 32px #14284a24;font-size:13px;line-height:1.6;white-space:normal;text-align:left;font-weight:400}
.analysis-popover :slotted(p){margin:6px 0 0;color:var(--erp-text-secondary);font-size:12px}
</style>
