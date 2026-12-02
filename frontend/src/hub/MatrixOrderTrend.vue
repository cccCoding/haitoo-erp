<script setup lang="ts">
import {computed, onMounted, onUnmounted, ref, watch} from 'vue'
import {orderTrendCards} from './matrix'

type OrderDay = {date:string; count:number|null}
const props = defineProps<{daily:OrderDay[]|null; loading:boolean; error:string}>()
const emit = defineEmits<{retry:[]}>()
const periods = [7, 30] as const
const period = ref<(typeof periods)[number]>(7)
const days = computed(() => props.daily?.slice(-period.value) ?? [])
const knownDays = computed(() => days.value.filter(day => day.count !== null))
const cards = computed(() => orderTrendCards(props.daily))
const plot = ref<SVGSVGElement|null>(null), width = ref(640), selected = ref<number|null>(null)
const left = 42, top = 12, bottom = 156
const right = computed(() => width.value - 24)
const step = computed(() => Math.max(1, Math.ceil(Math.max(0, ...knownDays.value.map(day => day.count ?? 0)) / 4)))
const ticks = computed(() => [0, 1, 2, 3, 4].map(index => index * step.value))
const x = (index:number) => left + (right.value - left) * index / Math.max(1, days.value.length - 1)
const y = (count:number) => bottom - count / (4 * step.value) * (bottom - top)
const dateStep = computed(() => Math.ceil(days.value.length / (width.value < 480 ? 4 : 8)))
const selectedDay = computed(() => selected.value === null ? null : days.value[selected.value])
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
onUnmounted(() => resizeObserver?.disconnect())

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
  <section class="order-trend" aria-label="订单趋势" :aria-busy="loading">
    <div class="trend-header">
      <div>
        <h3>订单趋势</h3>
        <p v-if="knownDays.length">{{knownDays.length === days.length ? `${days.length} 天全部已统计` : `已统计 ${knownDays.length} / ${days.length} 天`}}</p>
        <p v-else-if="days.length">所选范围内暂无已统计的日期</p>
      </div>
      <div class="trend-periods" role="group" aria-label="趋势统计范围">
        <button v-for="item in periods" :key="item" class="trend-period" type="button" :aria-pressed="period === item" @click="period=item">近 {{item}} 天</button>
      </div>
    </div>
    <p v-if="error" class="trend-message" role="alert">{{error}} <button type="button" class="mx-shop-button" @click="emit('retry')">重试</button></p>
    <p v-else-if="!daily" class="trend-message" role="status">正在读取订单趋势…</p>
    <template v-else>
      <div class="trend-body">
        <dl class="trend-stats" aria-label="订单数概览，按 UTC+8 统计">
          <div v-for="card in cards" :key="card.key" :data-accent="card.accent || undefined">
            <dt>{{card.label}}</dt>
            <dd>{{card.value}}<small>{{card.note}}<span v-if="card.missing" class="trend-stat-missing">{{card.missing}}</span></small></dd>
          </div>
        </dl>
        <div class="trend-chart">
          <div class="trend-plot" @pointerleave="selected=null">
            <svg ref="plot" :viewBox="`0 0 ${width} 194`" role="img" tabindex="0"
              aria-label="每日订单数。按左右方向键查看日期"
              @pointermove="inspect" @pointerdown="inspect" @keydown="inspectByKey" @blur="selected=null">
              <g v-for="tick in ticks" :key="tick">
                <line :x1="left" :x2="right" :y1="y(tick)" :y2="y(tick)" class="trend-grid"/>
                <text :x="left-7" :y="y(tick)+4" text-anchor="end">{{tick}}</text>
              </g>
              <line v-if="selected !== null" :x1="x(selected)" :x2="x(selected)" :y1="top" :y2="bottom" class="trend-marker"/>
              <polyline v-for="(line,index) in segments" :key="index" :points="line" class="trend-line"/>
              <g v-for="(day,index) in days" :key="day.date">
                <circle v-if="day.count !== null" :cx="x(index)" :cy="y(day.count)" :r="selected === index ? 5 : 3" class="trend-point"/>
                <line v-else :x1="x(index)-2" :x2="x(index)+2" :y1="bottom+8" :y2="bottom+8" class="trend-missing"/>
                <text v-if="index === 0 || index === days.length-1 || (index % dateStep === 0 && right - x(index) >= 38)"
                  :x="x(index)" y="185" text-anchor="middle">{{day.date.slice(5)}}</text>
              </g>
            </svg>
            <div v-if="selectedDay" class="trend-tooltip" role="status">{{selectedDay.date}} · {{selectedDay.count === null ? '未统计' : `${selectedDay.count} 单`}}</div>
          </div>
        </div>
      </div>
    </template>
  </section>
</template>

<style scoped>
.order-trend{margin:0 0 16px;padding:14px 16px 10px;border:1px solid var(--erp-border);border-radius:10px;background:var(--erp-surface)}
.trend-header{display:flex;justify-content:space-between;align-items:center;gap:8px 12px;flex-wrap:wrap}
.trend-header h3{margin:0;color:var(--erp-text);font-size:14px}
.trend-header p,.trend-caption{margin:4px 0 0;color:var(--erp-muted);font-size:12px}
.trend-periods{display:inline-flex;flex:none;gap:3px;padding:3px;border:1px solid var(--erp-border);border-radius:999px;background:var(--erp-surface-subtle)}
.trend-periods .trend-period{
  min-width:70px;min-height:30px;padding:4px 10px;border:1px solid transparent;border-radius:999px;
  background:transparent;color:var(--erp-text-secondary);font-family:inherit;font-size:12px;font-weight:600;line-height:20px;white-space:nowrap;
}
.trend-periods .trend-period:hover{color:var(--erp-primary);background:var(--erp-primary-soft)}
.trend-periods .trend-period[aria-pressed=true]{
  border-color:var(--erp-primary);background:var(--erp-primary);color:#fff;
  box-shadow:0 1px 3px rgb(var(--erp-shadow-rgb) / 15%);
}
.trend-periods .trend-period:focus-visible{outline:2px solid var(--erp-primary);outline-offset:2px}
.trend-body{display:grid;grid-template-columns:minmax(0,312px) minmax(0,1fr);align-items:start;gap:10px 20px;margin-top:10px}
.trend-stats{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px;min-width:0;margin:0}
.trend-stats>div{min-width:0;padding:9px 11px;border:1px solid var(--erp-border);border-radius:8px;background:var(--erp-surface-subtle)}
.trend-stats>div[data-accent]{border-color:var(--erp-primary-border);background:var(--erp-primary-soft)}
.trend-stats dt{color:var(--erp-muted);font-size:12px;line-height:1.5;overflow-wrap:anywhere}
.trend-stats dd{margin:3px 0 0;color:var(--erp-text);font-size:22px;font-weight:600;line-height:1.25;font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
.trend-stats dd small{display:block;margin-top:2px;color:var(--erp-muted);font-size:11px;font-weight:400;line-height:1.5;font-variant-numeric:normal;overflow-wrap:anywhere}
.trend-stats dd .trend-stat-missing{display:block;color:#9a550e}
.trend-stats>div[data-accent] dd{color:var(--erp-primary)}
.trend-chart{min-width:0}
.trend-plot{position:relative;margin-top:2px}
.trend-plot svg{display:block;width:100%;height:194px;touch-action:pan-y}
.trend-plot text{fill:var(--erp-muted);font-size:11px}
.trend-grid{stroke:var(--erp-border)}
.trend-line{fill:none;stroke:var(--erp-primary);stroke-width:2.3;stroke-linecap:round;stroke-linejoin:round}
.trend-point{fill:var(--erp-primary);stroke:var(--erp-surface);stroke-width:1}
.trend-missing{stroke:var(--erp-muted);stroke-linecap:round}
.trend-marker{stroke:var(--erp-primary-border);stroke-dasharray:3 3}
.trend-tooltip{position:absolute;top:0;right:0;padding:5px 8px;border:1px solid var(--erp-border);border-radius:6px;background:var(--erp-surface);color:var(--erp-text);font-size:12px;pointer-events:none}
.trend-message{margin:16px 0 8px;color:var(--erp-muted);font-size:12px}
@media(max-width:1024px){
  .trend-body{grid-template-columns:minmax(0,1fr)}
  .trend-stats{grid-template-columns:repeat(4,minmax(0,1fr))}
}
@media(max-width:800px){.trend-stats{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media(max-width:520px){.order-trend{padding-inline:10px}}
</style>
