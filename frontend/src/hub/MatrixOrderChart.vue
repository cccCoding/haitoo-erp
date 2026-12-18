<script setup lang="ts">
import {computed, onMounted, onUnmounted, ref, watch} from 'vue'
import type {OrderTrendDay} from './matrix'

const props = defineProps<{days:(OrderTrendDay & {coverage?:string})[]; metric?:string; unit?:'单'|'件'}>()
const days = computed(() => props.days)
const knownDays = computed(() => days.value.filter(day => day.count !== null))
const plot = ref<SVGSVGElement|null>(null), width = ref(640), selected = ref<number|null>(null)
const left = 42, top = 24, bottom = 156
const right = computed(() => width.value - 24)
const step = computed(() => Math.max(1, Math.ceil(Math.max(0, ...knownDays.value.map(day => day.count ?? 0)) / 4)))
const ticks = computed(() => [0, 1, 2, 3, 4].map(index => index * step.value))
const x = (index:number) => days.value.length === 1 ? (left + right.value) / 2 : left + (right.value - left) * index / Math.max(1, days.value.length - 1)
const y = (count:number) => bottom - count / (4 * step.value) * (bottom - top)
const dateStep = computed(() => Math.ceil(days.value.length / (width.value < 480 ? 4 : 8)))
const pointRadius = computed(() => days.value.length > 90 ? 1.5 : 3)
const selectedDay = computed(() => selected.value === null ? null : days.value[selected.value])
const quantityLabels = computed(() => {
  // 从最近一天开始排布，密集时保留间距，所有点仍可通过悬停或键盘查看。
  const labels = []
  let limit = width.value
  for (let index = days.value.length - 1; index >= 0; index--) {
    const count = days.value[index].count
    if (count === null) continue
    const halfWidth = String(count).length * 4
    const center = Math.min(x(index), width.value - halfWidth - 2)
    if (center + halfWidth > limit) continue
    labels.push({index, count, center})
    limit = center - halfWidth - 8
  }
  return labels
})
const segments = computed(() => {
  const lines:string[][] = []
  let segment:string[] = []
  days.value.forEach(({count}, index) => {
    if (count === null) {
      segment = []
    } else {
      if (!segment.length) lines.push(segment)
      segment.push(`${x(index)},${y(count)}`)
    }
  })
  return lines.map(line => line.join(' '))
})

let resizeObserver:ResizeObserver|undefined
function watchSize(element:SVGSVGElement|null) {
  resizeObserver?.disconnect()
  if (!element) return
  width.value = Math.max(200, element.getBoundingClientRect().width)
  resizeObserver?.observe(element)
}
watch(plot, watchSize)
watch(days, () => { selected.value = null })
onMounted(() => {
  resizeObserver = new ResizeObserver(([entry]) => { width.value = Math.max(200, entry.contentRect.width) })
  watchSize(plot.value)
})
onUnmounted(() => {
  resizeObserver?.disconnect()
})

function inspect(event:PointerEvent) {
  if (!plot.value || !days.value.length) return
  const rect = plot.value.getBoundingClientRect()
  const position = (event.clientX - rect.left) * width.value / rect.width
  const index = Math.round((position - left) * (days.value.length - 1) / Math.max(1, right.value - left))
  selected.value = Math.max(0, Math.min(days.value.length - 1, index))
}

function inspectByKey(event:KeyboardEvent) {
  const last = days.value.length - 1
  if (last < 0) return
  if (event.key === 'Escape') { selected.value = null; return }
  if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return
  event.preventDefault()
  if (event.key === 'Home') selected.value = 0
  else if (event.key === 'End') selected.value = last
  else selected.value = Math.max(0, Math.min(last, (selected.value ?? 0) + (event.key === 'ArrowLeft' ? -1 : 1)))
}
</script>

<template>
<div class="trend-chart">
  <div class="trend-plot" @pointerleave="selected=null">
    <svg ref="plot" :viewBox="`0 0 ${width} 194`" role="img" tabindex="0"
      :aria-label="'每日'+(metric || '订单数')+'。按左右方向键查看日期'"
      @pointermove="inspect" @pointerdown="inspect" @keydown="inspectByKey" @blur="selected=null">
      <g v-for="tick in ticks" :key="tick">
        <line :x1="left" :x2="right" :y1="y(tick)" :y2="y(tick)" class="trend-grid"/>
        <text :x="left-7" :y="y(tick)+4" text-anchor="end">{{tick}}</text>
      </g>
      <line v-if="selected !== null" :x1="x(selected)" :x2="x(selected)" :y1="top" :y2="bottom" class="trend-marker"/>
      <polyline v-for="(line,index) in segments" :key="index" :points="line" class="trend-line"/>
      <g v-for="(day,index) in days" :key="day.date">
        <circle v-if="day.count !== null" :cx="x(index)" :cy="y(day.count)" :r="selected === index ? 5 : pointRadius" class="trend-point"/>
        <line v-else :x1="x(index)-Math.min(2,pointRadius)" :x2="x(index)+Math.min(2,pointRadius)" :y1="bottom+8" :y2="bottom+8" class="trend-missing"/>
        <text v-if="index === 0 || index === days.length-1 || (index % dateStep === 0 && right - x(index) >= 38)"
          :x="x(index)" y="185" text-anchor="middle">{{day.date.slice(5)}}</text>
      </g>
      <text v-for="label in quantityLabels" :key="'quantity-'+label.index" class="trend-quantity"
        :x="label.center" :y="y(label.count)-10" text-anchor="middle">{{label.count}}</text>
    </svg>
    <div v-if="selectedDay" class="trend-tooltip" role="status">{{selectedDay.date}} · {{selectedDay.count === null ? '未统计' : `${selectedDay.count} ${unit ?? '单'}`}} {{selectedDay.coverage}}</div>
  </div>
</div>
</template>

<style scoped>
.trend-plot{position:relative;margin-top:2px}
.trend-plot svg{display:block;width:100%;height:194px;touch-action:pan-y}
.trend-plot text{fill:var(--erp-muted);font-size:11px}
.trend-plot .trend-quantity{fill:var(--erp-primary);font-size:12px;font-weight:600;stroke:var(--erp-surface);stroke-width:3px;paint-order:stroke;pointer-events:none}
.trend-grid{stroke:var(--erp-border)}
.trend-line{fill:none;stroke:var(--erp-primary);stroke-width:2.3;stroke-linecap:round;stroke-linejoin:round}
.trend-point{fill:var(--erp-primary);stroke:var(--erp-surface);stroke-width:1}
.trend-missing{stroke:var(--erp-muted);stroke-linecap:round}
.trend-marker{stroke:var(--erp-primary-border);stroke-dasharray:3 3}
.trend-tooltip{position:absolute;top:0;right:0;padding:5px 8px;border:1px solid var(--erp-border);border-radius:6px;background:var(--erp-surface);color:var(--erp-text);font-size:12px;pointer-events:none}
</style>
