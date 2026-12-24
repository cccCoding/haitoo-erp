<script setup lang="ts">
import {computed, ref} from 'vue'
import {display, percent} from './matrix'

type Shop = {id:number; name:string; code?:string; value:number|null; colorIndex?:number}
const props = defineProps<{shops:Shop[]; total:number|null; unit:'单'|'件'; legendLabel?:string}>()
const palette = ['#2456e8','#0eae98','#f5a524','#8961df','#ed7080','#38a5dc','#86b641','#db6e35']
const hovered = ref<number|null>(null)
const slices = computed(() => {
  let offset = 0
  return [...props.shops].sort((a,b) => (b.value ?? -1) - (a.value ?? -1)).map((shop,index) => {
    const ratio = props.total && shop.value !== null ? shop.value / props.total : null
    const size = (ratio ?? 0) * 100
    const colorIndex = shop.colorIndex ?? index
    const color = size ? palette[colorIndex] ?? `hsl(${colorIndex*137.5%360} 60% 48%)` : 'var(--erp-border)'
    const start = offset
    offset += size
    return {...shop, start, size, color, share: size > 0 && size < 0.05 ? '<0.1%' : percent(ratio,1)}
  })
})
const arcs = computed(() => slices.value.filter(slice => slice.size > 0))
const active = computed(() => slices.value.find(slice => slice.id === hovered.value))
</script>

<template>
  <div class="distribution">
    <div class="ring" @pointerleave="hovered=null">
      <svg viewBox="0 0 180 180" aria-hidden="true">
        <circle v-if="!total" cx="90" cy="90" r="70" fill="none" stroke="var(--erp-border)" stroke-width="28"/>
        <circle v-for="slice in arcs" :key="slice.id" cx="90" cy="90" r="70" fill="none"
          transform="rotate(-90 90 90)" pathLength="100" :stroke="slice.color"
          :stroke-dasharray="slice.size+' 100'" :stroke-dashoffset="-slice.start"
          :stroke-width="active?.id===slice.id ? 34 : 28" :opacity="active && active.id!==slice.id ? 0.45 : 1"
          @pointerenter="hovered=slice.id" @pointerdown="hovered=slice.id">
          <title>{{slice.name}} · {{display(slice.value)}} {{unit}} · {{slice.share}}</title>
        </circle>
      </svg>
      <div class="center">
        <span>{{active?.name ?? (total===null ? '未统计' : total===0 ? '暂无占比' : '合计')}}</span>
        <strong>{{display(active ? active.value : total)}}<small>{{unit}}</small></strong>
        <span v-if="active">{{active.share}}</span>
      </div>
    </div>
    <ul :aria-label="legendLabel ?? '各店铺数量与占比'" @pointerleave="hovered=null">
      <li v-for="slice in slices" :key="slice.id" :class="{highlight:active?.id===slice.id}"
        :title="slice.code ? slice.name+' · '+slice.code : slice.name" @pointerenter="hovered=slice.id" @pointerdown="hovered=slice.id">
        <i :style="{background:slice.color}"></i>
        <span>{{slice.name}}</span>
        <span>{{slice.value===null ? '未统计' : display(slice.value)+' '+unit}}</span>
        <b>{{slice.share}}</b>
      </li>
    </ul>
  </div>
</template>

<style scoped>
.distribution{display:flex;align-items:center;gap:14px;min-height:194px;container-type:inline-size;font-size:12px}
.ring{position:relative;flex:none;width:min(42%,184px)}
svg{display:block;width:100%}
.center{position:absolute;inset:20%;display:flex;flex-direction:column;align-items:center;justify-content:center;pointer-events:none;color:var(--erp-muted)}
.center span,li span:first-of-type{max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.center strong{font-size:clamp(15px,5cqw,22px);color:var(--erp-text)}
.center small{margin-left:3px;font-size:11px;font-weight:400}
.distribution ul{flex:1;min-width:0;margin:0;padding:0;max-height:192px;overflow:auto;list-style:none}
.distribution li{display:grid;grid-template-columns:9px minmax(0,1fr) auto 49px;align-items:center;gap:7px;min-height:32px;padding:0 5px;border-radius:5px}
.highlight{background:var(--erp-surface-subtle)}
li i{width:9px;height:9px;border-radius:50%}
li span:last-of-type{color:var(--erp-muted)}
li b{text-align:right;font-weight:600}
@container (max-width:355px){
  .ring{width:125px}
  .distribution li{grid-template-columns:8px minmax(0,1fr) 46px;gap:0 5px;padding:4px}
  li span:last-of-type{grid-column:2;grid-row:2}
  li b{grid-column:3;grid-row:1/3}
}
</style>
