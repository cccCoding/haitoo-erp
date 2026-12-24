<script setup lang="ts">
import {computed, onUnmounted, ref, watch} from 'vue'
import axios, {type AxiosInstance} from 'axios'
import MatrixOpportunities from './MatrixOpportunities.vue'
import MatrixAnalysisInfo from './MatrixAnalysisInfo.vue'
import MatrixOrderChart from './MatrixOrderChart.vue'
import FinanceDateRangePicker from '../FinanceDateRangePicker.vue'
import MatrixSalesDialog from './MatrixSalesDialog.vue'
import {financeRangePreset} from '../finance'
import {matrixRequestError, orderTrendCards, type OrderTrendDay, type OrderTrendSummary} from './matrix'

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

onUnmounted(() => trendRequest?.abort())
</script>

<template>
  <div v-if="active" class="trend-toolbar">
    <div class="trend-periods" role="group" aria-label="趋势快捷日期范围">
      <button v-for="preset in presets" :key="preset.key" class="trend-period" type="button" :aria-pressed="selectedPreset === preset.key" @click="choosePreset(preset.key)">{{preset.label}}</button>
    </div>
    <div class="trend-date">
      <FinanceDateRangePicker v-model:start="start" v-model:end="end" :required="false" :clearable="false" :teleport-to="'#'+dateLayer"/>
    </div>
    <MatrixAnalysisInfo v-if="!loading && !error && selectedSummary && (selectedSummary.orders.missing_days || selectedSummary.sales.missing_days)"
      warning label="数据不完整" :hint="'订单已统计 '+knownDays.length+' / '+days.length+' 天，销量仅含已知件数'">
      <p v-if="selectedSummary.orders.missing_days">{{selectedSummary.orders.missing_days}} 天缺少订单数据。</p>
      <p v-if="selectedSummary.sales.missing_days">{{selectedSummary.sales.missing_days}} 天销量数据不完整，仅汇总已知件数。</p>
    </MatrixAnalysisInfo>
  </div>
  <div :id="dateLayer"></div>
  <section v-if="cards.length" class="trend-overview" aria-label="订单与销量概览">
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
      <MatrixOrderChart :days="days"/>
    </template>
  </section>
  <MatrixOpportunities v-if="active && daily && !error" :api="api" :token="token" :ids="[environmentId]"
    :start="start" :end="end" :revision="ordersRevision" @unauthorized="emit('unauthorized')"/>
  <MatrixSalesDialog v-if="active && details" :label="details.label" :note="details.note" :sales="details.sales" @close="closeDetails"/>
</template>

<style scoped>
.trend-toolbar{display:flex;align-items:flex-end;flex-wrap:wrap;gap:8px 12px;margin-bottom:14px}
.trend-date{width:264px;max-width:100%;min-width:0}
.trend-date :deep(.finance-range-label){margin-bottom:5px;font-size:12px}
.trend-date :deep(.finance-range-trigger){min-height:38px;padding:6px 12px;border-radius:6px;font-size:12px}
.order-trend{margin:0 0 16px;padding:14px 16px 10px;border:1px solid var(--erp-border);border-radius:10px;background:var(--erp-surface)}
.trend-header h3{margin:0;color:var(--erp-text);font-size:14px}
.trend-header{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.trend-header p{margin:0;color:var(--erp-muted);font-size:12px}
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
.trend-stat-missing{display:block;margin-top:2px;color:#9a550e}
.trend-details-button{margin-left:auto;padding:2px 5px;border-radius:4px;color:var(--erp-primary);font-size:12px;font-weight:650}
.trend-details-button:not(:disabled):hover{background:var(--erp-primary-soft);text-decoration:underline}
.trend-details-button:disabled{color:var(--erp-muted);cursor:default}
.trend-details-button:focus-visible{outline:2px solid var(--erp-primary);outline-offset:1px}
.trend-chart{min-width:0;margin-top:9px}
.trend-message{margin:16px 0 8px;color:var(--erp-muted);font-size:12px}
@media(max-width:1100px){
  .trend-stats{grid-template-columns:repeat(3,minmax(0,1fr))}
}
@media(max-width:680px){
  .trend-stats{grid-template-columns:repeat(2,minmax(0,1fr))}
}
@media(max-width:520px){
  .order-trend,.trend-metric-card{padding-inline:9px}
}
</style>
