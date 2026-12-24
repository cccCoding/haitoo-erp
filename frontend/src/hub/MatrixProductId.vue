<script setup lang="ts">
import {onUnmounted, ref} from 'vue'

const props = defineProps<{id:string}>()
const message = ref('')
let timer:ReturnType<typeof setTimeout>
async function copy() {
  const id = props.id
  try {
    await navigator.clipboard.writeText(id)
    message.value = '已复制'
  } catch {
    message.value = '复制失败，请手动复制'
  }
  clearTimeout(timer)
  timer = setTimeout(()=>{message.value=''},2000)
}
onUnmounted(()=>clearTimeout(timer))
</script>

<template>
  <span class="product-id">
    <span>{{id}}</span>
    <button type="button" :aria-label="'复制商品 ID '+id" title="复制商品 ID" @click.stop="copy">
      <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
        <rect x="8" y="8" width="13" height="13" rx="2"/>
        <path d="M15 5V4a1 1 0 0 0-1-1H5a2 2 0 0 0-2 2v9a1 1 0 0 0 1 1h1"/>
      </svg>
    </button>
    <span role="status">{{message}}</span>
  </span>
</template>

<style scoped>
.product-id{position:relative;display:inline-flex;align-items:center;gap:3px;color:var(--erp-muted);font-size:12px;vertical-align:middle}
.product-id>span:first-child{user-select:all;overflow-wrap:anywhere}
.product-id button{display:inline-grid;place-items:center;flex:none;width:22px;height:22px;padding:0;border:0;border-radius:5px;color:inherit;background:transparent}
.product-id button:hover,.product-id button:focus-visible{color:var(--erp-primary);background:var(--erp-primary-soft)}
[role=status]:not(:empty){position:absolute;right:0;bottom:100%;padding:3px 7px;color:white;background:var(--erp-text);border-radius:5px;white-space:nowrap;z-index:1}
</style>
