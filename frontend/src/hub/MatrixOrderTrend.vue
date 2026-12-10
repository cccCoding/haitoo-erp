<script setup lang="ts">
import {computed, onMounted, onUnmounted, ref, watch} from 'vue'
import axios, {type AxiosInstance} from 'axios'
import FinanceDateRangePicker from '../FinanceDateRangePicker.vue'
import {dialogFocus as vDialogFocus} from '../dialog-focus'
import {financeRangePreset} from '../finance'
import {display, matrixRequestError, orderTrendCards, type OrderTrendDay, type OrderTrendSummary} from './matrix'

const props = defineProps<{api:AxiosInstance; token:string; environmentId:number; active:boolean; ordersRevision:number}>()
const emit = defineEmits<{unauthorized:[]}>()
const daily = ref<OrderTrendDay[]|null>(null), summary = ref<OrderTrendSummary[]>([]), loading = ref(false), error = ref('')
const selectedSummary = ref<OrderTrendSummary|null>(null)
const summaryMetrics = [
  {key:'orders', title:'订单数', label:'有效订单数', total:'总订单数'},
  {key:'sales', title:'销量', label:'有效销量', total:'总销量'},
] as const
const presets = [{key:'last7', label:'近 7 天'}, {key:'last30', label:'近 30 天'}] as const
const defaultRange = financeRangePreset('last7')
const start = ref(defaultRange.start), end = ref(defaultRange.end)
const dateLayer = `matrix-trend-date-layer-${props.environmentId}`
const selectedPreset = computed(() => presets.find(({key}) => {
  const range = financeRangePreset(key)
  return range.start === start.value && range.end === end.value
})?.key)
const days = computed(() => daily.value ?? [])
const knownDays = computed(() => days.value.filter(day => day.count !== null))
const cards = computed(() => {
  if (!selectedSummary.value && !summary.value.length) return []
  const empty = {effective:null, total:null, missing_days:0}
  const range:OrderTrendSummary = selectedSummary.value ?? {
    key:'selected', start:start.value, end:end.value, orders:empty, sales:{...empty, templates:[]},
  }
  return orderTrendCards([range, ...summary.value])
})
const detailPeriod = ref<OrderTrendSummary['key']|null>(null)
const details = computed(() => cards.value.find(card => card.key === detailPeriod.value))
function closeDetails() { detailPeriod.value = null }

function choosePreset(key:(typeof presets)[number]['key']) {
  const range = financeRangePreset(key)
  start.value = range.start
  end.value = range.end
}

let trendRequest:AbortController|undefined
let summaryStale = true
async function loadTrend() {
  trendRequest?.abort()
  const controller = new AbortController()
  trendRequest = controller
  loading.value = true
  error.value = ''
  try {
    const {data} = await props.api.get<{daily:OrderTrendDay[]; selected_summary?:OrderTrendSummary; summary?:OrderTrendSummary[]}>(`/hub-v5/environments/${props.environmentId}/orders/trend`, {
      headers:{Authorization:`Bearer ${props.token}`}, signal:controller.signal,
      params:{start:start.value, end:end.value, include_summary:summaryStale},
    })
    if (!controller.signal.aborted) {
      daily.value = data.daily
      selectedSummary.value = data.selected_summary ?? null
      if (data.summary) {
        summary.value = data.summary
        summaryStale = false
      }
    }
  } catch (cause) {
    if (controller.signal.aborted || axios.isCancel(cause)) return
    if (axios.isAxiosError(cause) && cause.response?.status === 401) emit('unauthorized')
    error.value = matrixRequestError(cause)
  } finally {
    if (!controller.signal.aborted) loading.value = false
  }
}

watch([() => props.active, () => props.ordersRevision, start, end], ([active, revision, first, last], [wasActive, previousRevision, previousStart, previousEnd]) => {
  if (!wasActive || revision !== previousRevision) summaryStale = true
  if (first !== previousStart || last !== previousEnd) {
    daily.value = null
    selectedSummary.value = null
    if (detailPeriod.value === 'selected') closeDetails()
  }
  if (active) void loadTrend()
  else {
    trendRequest?.abort()
    loading.value = false
    closeDetails()
  }
}, {immediate:true})

const plot = ref<SVGSVGElement|null>(null), width = ref(640), selected = ref<number|null>(null)
const left = 42, top = 12, bottom = 156
const right = computed(() => width.value - 24)
const step = computed(() => Math.max(1, Math.ceil(Math.max(0, ...knownDays.value.map(day => day.count ?? 0)) / 4)))
const ticks = computed(() => [0, 1, 2, 3, 4].map(index => index * step.value))
const x = (index:number) => days.value.length === 1 ? (left + right.value) / 2 : left + (right.value - left) * index / Math.max(1, days.value.length - 1)
const y = (count:number) => bottom - count / (4 * step.value) * (bottom - top)
const dateStep = computed(() => Math.ceil(days.value.length / (width.value < 480 ? 4 : 8)))
const pointRadius = computed(() => days.value.length > 90 ? 1.5 : 3)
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
onUnmounted(() => {
  trendRequest?.abort()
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
  <div v-if="active" class="trend-toolbar">
    <div class="trend-periods" role="group" aria-label="趋势快捷日期范围">
      <button v-for="preset in presets" :key="preset.key" class="trend-period" type="button" :aria-pressed="selectedPreset === preset.key" @click="choosePreset(preset.key)">{{preset.label}}</button>
    </div>
    <div class="trend-date">
      <FinanceDateRangePicker v-model:start="start" v-model:end="end" :required="false" :clearable="false" :teleport-to="'#'+dateLayer"/>
    </div>
  </div>
  <div :id="dateLayer"></div>
  <section v-if="cards.length" class="trend-overview" aria-label="订单与销量概览">
    <p class="trend-rule">有效统计排除已取消和未付款的订单。销量按商品件数统计。</p>
    <div v-for="metric in summaryMetrics" :key="metric.key" class="trend-metric-group">
      <h3>{{metric.title}}</h3>
      <div class="trend-stats">
        <article v-for="card in cards" :key="card.key" class="trend-metric-card" :data-accent="card.key === 'selected' || undefined">
          <h4>{{card.label}}{{metric.label}} <span>/ {{metric.total}}</span></h4>
          <div class="trend-metric-value"><strong>{{card[metric.key].effective}}</strong><span aria-hidden="true">/</span><span>{{card[metric.key].total}}</span></div>
          <div class="trend-metric-footer">
            <div>{{card.note}}<span v-if="card[metric.key].missing" class="trend-stat-missing">{{card[metric.key].missing}}</span></div>
            <button v-if="metric.key === 'sales'" class="trend-details-button" type="button" aria-haspopup="dialog"
              :disabled="card.key === 'selected' && !selectedSummary" :aria-label="'查看' + card.label + '销量详情'" @click="detailPeriod = card.key">详情</button>
          </div>
        </article>
      </div>
    </div>
  </section>
  <section class="order-trend" aria-label="订单趋势" :aria-busy="loading">
    <div class="trend-header">
      <h3>订单趋势</h3>
      <p v-if="knownDays.length">{{knownDays.length === days.length ? `${days.length} 天全部已统计` : `已统计 ${knownDays.length} / ${days.length} 天`}}</p>
      <p v-else-if="days.length">所选范围内暂无已统计的日期</p>
    </div>
    <p v-if="error" class="trend-message" role="alert">{{error}} <button type="button" class="mx-shop-button" @click="loadTrend">重试</button></p>
    <p v-else-if="!daily" class="trend-message" role="status">正在读取订单趋势…</p>
    <template v-else>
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
                <circle v-if="day.count !== null" :cx="x(index)" :cy="y(day.count)" :r="selected === index ? 5 : pointRadius" class="trend-point"/>
                <line v-else :x1="x(index)-Math.min(2,pointRadius)" :x2="x(index)+Math.min(2,pointRadius)" :y1="bottom+8" :y2="bottom+8" class="trend-missing"/>
                <text v-if="index === 0 || index === days.length-1 || (index % dateStep === 0 && right - x(index) >= 38)"
                  :x="x(index)" y="185" text-anchor="middle">{{day.date.slice(5)}}</text>
              </g>
            </svg>
            <div v-if="selectedDay" class="trend-tooltip" role="status">{{selectedDay.date}} · {{selectedDay.count === null ? '未统计' : `${selectedDay.count} 单`}}</div>
          </div>
        </div>
    </template>
  </section>
  <Teleport to="body">
    <div v-if="active && details" class="modal-backdrop mx-template-backdrop" @click.self="closeDetails">
      <section v-dialog-focus="{close:closeDetails}" class="modal-card mx-template-dialog trend-sales-dialog" role="dialog" aria-modal="true" aria-labelledby="matrix-trend-sales-title">
        <h2 id="matrix-trend-sales-title">{{details.label}}销量详情</h2>
        <p class="trend-dialog-note">{{details.note}} · 按当前产品模板归类</p>
        <p v-if="details.sales.missing" class="trend-stat-missing">{{details.sales.missing}}</p>
        <div v-if="details.sales.templates.length" class="mx-shop-table trend-sales-table">
          <table>
            <thead><tr><th scope="col">产品模板</th><th scope="col">有效销量（件）</th><th scope="col">总销量（件）</th></tr></thead>
            <tbody>
              <tr v-for="row in details.sales.templates" :key="row.id ?? 'unclassified'">
                <td>{{row.name}}</td><td>{{display(row.effective)}}</td><td>{{display(row.total)}}</td>
              </tr>
            </tbody>
            <tfoot><tr><td>合计</td><td>{{details.sales.effective}}</td><td>{{details.sales.total}}</td></tr></tfoot>
          </table>
        </div>
        <p v-else class="trend-sales-empty">{{details.sales.total === '—' ? '这个周期暂无可用销量数据。' : '这个周期暂无销量。'}}</p>
        <div class="modal-actions"><button class="mx-shop-button primary" type="button" @click="closeDetails">关闭</button></div>
      </section>
    </div>
  </Teleport>
</template>

<style scoped>
.trend-toolbar{display:flex;align-items:flex-end;flex-wrap:wrap;gap:8px 12px;margin-bottom:14px}
.trend-date{width:264px;max-width:100%;min-width:0}
.trend-date :deep(.finance-range-label){margin-bottom:5px;font-size:12px}
.trend-date :deep(.finance-range-trigger){min-height:38px;padding:6px 12px;border-radius:6px;font-size:12px}
.order-trend{margin:0 0 16px;padding:14px 16px 10px;border:1px solid var(--erp-border);border-radius:10px;background:var(--erp-surface)}
.trend-header h3{margin:0;color:var(--erp-text);font-size:14px}
.trend-header p{margin:4px 0 0;color:var(--erp-muted);font-size:12px}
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
.trend-overview{display:grid;gap:12px;margin:0 0 16px}
.trend-rule{margin:0;color:var(--erp-muted);font-size:12px;line-height:1.55}
.trend-metric-group h3{margin:0 0 7px;color:var(--erp-text);font-size:14px}
.trend-stats{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));gap:8px}
.trend-metric-card{display:flex;flex-direction:column;align-items:stretch;min-width:0;min-height:106px;padding:12px;border:1px solid var(--erp-border);border-radius:9px;background:var(--erp-surface-subtle)}
.trend-metric-card[data-accent]{border-color:var(--erp-primary-border);background:var(--erp-primary-soft)}
.trend-metric-card h4{margin:0;color:var(--erp-text-secondary);font-size:12px;font-weight:650;line-height:1.45}
.trend-metric-card h4 span{color:var(--erp-muted);font-weight:500;white-space:nowrap}
.trend-metric-value{display:flex;align-items:baseline;flex-wrap:wrap;gap:2px 7px;margin:5px 0 7px;color:var(--erp-muted);font-size:15px;line-height:1.15;font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
.trend-metric-value strong{color:var(--erp-text);font-size:clamp(22px,2vw,30px);font-weight:700}
.trend-metric-card[data-accent] .trend-metric-value strong{color:var(--erp-primary)}
.trend-metric-footer{display:flex;align-items:flex-end;justify-content:space-between;flex-wrap:wrap;gap:3px 8px;margin-top:auto;color:var(--erp-muted);font-size:11px;line-height:1.45}
.trend-stat-missing,.trend-sales-dialog .trend-stat-missing{display:block;margin-top:2px;color:#9a550e}
.trend-details-button{margin-left:auto;padding:2px 5px;border-radius:4px;color:var(--erp-primary);font-size:12px;font-weight:650}
.trend-details-button:not(:disabled):hover{background:var(--erp-primary-soft);text-decoration:underline}
.trend-details-button:disabled{color:var(--erp-muted);cursor:default}
.trend-details-button:focus-visible{outline:2px solid var(--erp-primary);outline-offset:1px}
.trend-chart{min-width:0;margin-top:9px}
.modal-card.trend-sales-dialog{width:min(540px,100%)}
.trend-sales-dialog h2{font-size:18px}
.trend-sales-dialog .trend-dialog-note{margin-bottom:10px}
.trend-sales-table{max-height:45vh}
.trend-sales-table table{font-variant-numeric:tabular-nums}
.trend-sales-table td:first-child{white-space:normal;overflow-wrap:anywhere}
.trend-sales-table :is(th,td):not(:first-child){text-align:right}
.trend-sales-table tfoot td{background:var(--erp-surface-subtle);font-weight:650}
.trend-sales-dialog .trend-sales-empty{margin:0;padding:14px;border-radius:7px;background:var(--erp-surface-subtle);text-align:center}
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
@media(max-width:1100px){
  .trend-stats{grid-template-columns:repeat(3,minmax(0,1fr))}
}
@media(max-width:680px){
  .trend-stats{grid-template-columns:repeat(2,minmax(0,1fr))}
}
@media(max-width:520px){
  .order-trend,.trend-metric-card{padding-inline:9px}
  .trend-sales-table :is(th,td){padding-inline:8px}
}
</style>
