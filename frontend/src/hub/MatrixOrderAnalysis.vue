<script setup lang="ts">
import {useSyncSelection} from './useSyncSelection'
import type {ShopSync} from './matrix'
import {computed, onUnmounted, ref, shallowRef, watch} from 'vue'
import axios, {type AxiosInstance} from 'axios'
import FinanceDateRangePicker from '../FinanceDateRangePicker.vue'
import {financeRangePreset} from '../finance'
import MatrixOpportunities from './MatrixOpportunities.vue'
import MatrixAnalysisInfo from './MatrixAnalysisInfo.vue'
import MatrixOrderChart from './MatrixOrderChart.vue'
import MatrixSalesDialog from './MatrixSalesDialog.vue'
import MatrixShopShare from './MatrixShopShare.vue'
import {display, matrixRequestError, percent} from './matrix'
import {analyzeOrders, shopPerformance, type ShopSort, type AnalysisData} from './order-analysis'

const props = defineProps<{api:AxiosInstance; token:string}>()
const emit = defineEmits<{sync:[request:ShopSync];unauthorized:[]}>()
const presets = {today:'今天', yesterday:'昨天', last7:'近 7 天', last30:'近 30 天', thisMonth:'本月'} as const
const range = ref(financeRangePreset('last7'))
type Preset = keyof typeof presets
const preferredPreset = ref<Preset>('last7')
const activePreset = computed(() => {
  // 月初等日期可能同时匹配两个范围，优先高亮点击的选项。
  const keys = Object.keys(presets) as Preset[]
  return [preferredPreset.value, ...keys].find(key => {
    const {start, end} = financeRangePreset(key)
    return range.value.start === start && range.value.end === end
  })
})
const data = shallowRef<AnalysisData>({dates:[], shops:[]})
const loading = ref(false), error = ref('')
const selected = ref<Set<number>|null>(null)
const picker = ref<HTMLDialogElement>()
const draft = ref(new Set<number>()), search = ref('')
const matches = computed(() => data.value.shops.filter(shop =>
  [shop.name, shop.code, shop.environment].some(field => field.toLowerCase().includes(search.value.trim().toLowerCase()))))
function openPicker() {
  search.value = ''
  draft.value = new Set(selected.value ?? data.value.shops.map(shop => shop.id))
  picker.value?.showModal()
}
function apply() {
  selected.value = draft.value.size === data.value.shops.length ? null : new Set(draft.value)
  picker.value?.close()
}
let controller:AbortController|undefined
async function refresh() {
  controller?.abort()
  const request = new AbortController()
  controller = request
  loading.value = true
  error.value = ''
  try {
    const result = await props.api.get<AnalysisData>('/hub-v5/orders/analysis', {
      headers:{Authorization:'Bearer '+props.token}, params:range.value, signal:request.signal,
    })
    if (request.signal.aborted) return
    data.value = result.data
    if (selected.value) selected.value = new Set(result.data.shops.filter(shop => selected.value?.has(shop.id)).map(shop => shop.id))
  } catch (cause) {
    if (request.signal.aborted || axios.isCancel(cause)) return
    if (axios.isAxiosError(cause) && cause.response?.status === 401) emit('unauthorized')
    error.value = matrixRequestError(cause)
  } finally {
    if (!request.signal.aborted) loading.value = false
  }
}
watch(range, refresh, {deep:true, immediate:true})
onUnmounted(() => controller?.abort())

const report = computed(() => analyzeOrders(data.value, selected.value))
const mode = ref<'products'|'templates'|'shops'>('products')
const shopSearch = ref('')
const shopSort = ref<ShopSort>('effective')
const performanceRows = computed(()=>shopPerformance(report.value, shopSearch.value, shopSort.value))
const {checked,all,toggleAll}=useSyncSelection(()=>performanceRows.value.map(row=>row.shop.id))
const shopShares = computed(() => report.value.rows.map(row => ({
  id:row.shop.id, name:row.shop.name, code:row.shop.code, value:row[trend.value],
})))
const metrics = {effective:'有效订单', orders:'总订单', valid_sales:'有效销量（件）', sales:'总销量（件）'} as const
const trend = ref<keyof typeof metrics>('effective')
const isSales = computed(() => trend.value === 'sales' || trend.value === 'valid_sales')
const days = computed(() => report.value.daily.map(day => ({
  date:day.date, count:day[trend.value], coverage:'· 已统计 '+(isSales.value ? day.salesKnown : day.known)+'/'+report.value.rows.length+' 家',
})))
const incomplete = computed(() => report.value.rows.filter(row => row.known < days.value.length).length)
const showDetails = ref(false)
const salesDetails = computed(() => {
  const {summary, templates} = report.value
  const missing = [
    incomplete.value && `${incomplete.value} 家店铺有未统计日期`,
    summary.missing_items && `${summary.missing_items} 单缺少商品明细`,
  ].filter(Boolean).join('，')
  return {effective:display(summary.valid_sales), total:display(summary.sales), templates,
    missing:missing ? missing + '，仅汇总已知件数。' : ''}
})
</script>

<template>
  <section class="analysis mx-panel" :aria-busy="loading">
    <div class="toolbar">
      <div>
        <div class="analysis-title">
          <h2>订单分析</h2>
        </div>
      </div>
      <button class="shop-control" :disabled="loading || !data.shops.length" aria-haspopup="dialog" @click="openPicker">
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 11v10h16V11M3 9l2-6h14l2 6a3 3 0 0 1-6 0 3 3 0 0 1-6 0 3 3 0 0 1-6 0ZM10 21v-6h4v6"/></svg>
        {{selected ? '已选 '+report.rows.length+' / '+data.shops.length+' 家' : '全部店铺（'+data.shops.length+'）'}}
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="m6 9 6 6 6-6"/></svg>
      </button>
      <button class="reset" v-if="selected" @click="selected=null">查看全部</button>
      <div class="switch" role="group" aria-label="快捷日期">
        <button v-for="(label,key) in presets" :key="key"
          :aria-pressed="activePreset===key"
          @click="preferredPreset=key; range=financeRangePreset(key)">{{label}}</button>
      </div>
      <FinanceDateRangePicker v-model:start="range.start" v-model:end="range.end" :required="false" :clearable="false"/>
      <button class="refresh" :disabled="loading" @click="refresh">
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M20 10a8 8 0 1 0 0 5M20 4v6h-6"/></svg>刷新
      </button>
    </div>
    <p v-if="loading" role="status">正在读取店铺订单…</p>
    <p v-else-if="error" role="alert">{{error}} <button @click="refresh">重试</button></p>
    <p v-else-if="!data.shops.length">暂无可分析的马来西亚店铺，请检查环境站点和本机访问权限。</p>
    <p v-else-if="!report.rows.length">原选店铺已不可用，请重新选择店铺。</p>
    <template v-else>
      <div class="stats" role="group" aria-label="趋势指标">
        <div v-for="(label,key) in metrics" :key="key" class="metric">
          <button class="trend-toggle" type="button" :aria-pressed="trend===key" @click="trend=key">
            <span>{{label}}</span><strong>{{display(report.summary[key])}}</strong>
          </button>
          <button v-if="key==='valid_sales' || key==='sales'" class="details" type="button" aria-haspopup="dialog"
            :aria-label="key==='sales' ? '查看总销量详情' : '查看有效销量详情'" @click="showDetails=true">详情</button>
        </div>
      </div>
      <MatrixSalesDialog v-if="showDetails" label="筛选范围" :sales="salesDetails" @close="showDetails=false"
        :note="range.start+' 至 '+range.end+' · '+report.rows.length+' 家店铺'"/>
      <div class="charts">
        <div>
          <h3 aria-live="polite">每日趋势 · {{metrics[trend]}}</h3>
          <MatrixOrderChart :days="days" :metric="metrics[trend]" :unit="isSales ? '件' : '单'"/>
        </div>
        <div>
          <h3>店铺占比 · {{metrics[trend]}}</h3>
          <MatrixShopShare :key="trend" :shops="shopShares" :total="report.summary[trend]" :unit="isSales ? '件' : '单'"/>
        </div>
      </div>
      <MatrixOpportunities v-model:mode="mode" :api="api" :token="token" :ids="report.rows.map(row=>row.shop.id)"
        :start="range.start" :end="range.end" @unauthorized="emit('unauthorized')">
        <template #shop-tools>
          <input v-model="shopSearch" class="shop-query" type="search" placeholder="搜索店铺、环境名称或编号" aria-label="搜索店铺表现"/>
          <select v-model="shopSort" class="shop-sort" aria-label="店铺排序方式">
            <option v-for="(label,key) in metrics" :key="key" :value="key">{{label}}优先</option>
            <option value="rate">订单有效率优先</option>
          </select>
        </template>
        <template #shops>
          <div class="shop-meta">
            <small>显示 {{performanceRows.length}} / {{report.rows.length}} 家</small>
            <button type="button" class="batch-sync" :disabled="loading||!checked.length"
              @click="emit('sync',{ids:[...checked],step:'orders'})">批量同步{{checked.length?'（'+checked.length+'）':''}}</button>
            <MatrixAnalysisInfo label="统计说明">
              <p>每日趋势按有效订单统计，灰色短线表示未统计。</p>
            </MatrixAnalysisInfo>
          </div>
          <div v-if="performanceRows.length" class="scroll">
            <table>
              <thead><tr><th class="sync-check"><input type="checkbox" aria-label="全选当前店铺" :checked="all"
                :indeterminate="!!checked.length&&!all" :disabled="loading||!performanceRows.length" @change="toggleAll"></th><th>店铺 / 环境编号</th><th>每日趋势</th><th title="本店有效订单 ÷ 本店总订单">本店订单有效率</th><th v-for="label in metrics" :key="label">{{label}}</th><th>已统计天数</th></tr></thead>
              <tbody>
                <tr v-for="row in performanceRows" :key="row.shop.id">
                  <td class="sync-check"><input type="checkbox" v-model="checked" :value="row.shop.id" :disabled="loading" :aria-label="'选择同步 '+row.shop.name"></td>
                  <td>{{row.shop.name}}<small>{{row.shop.code}}</small></td>
                  <td>
                    <div class="shop-trend" :aria-label="row.shop.name+'每日有效订单'">
                      <span v-for="(count,index) in row.counts" :key="index"
                        :title="data.dates[index]+' · '+(count===null?'未统计':count+' 单')"
                        :class="{unknown:count===null,zero:count===0}"
                        :style="{height:count ? Math.max(2,28*count/row.peak)+'px' : '2px'}"/>
                    </div>
                  </td>
                  <td>{{percent(row.rate,1)}}</td>
                  <td v-for="(_,key) in metrics" :key="key">{{display(row[key])}}</td>
                  <td :class="{warn:row.known<days.length}">{{row.known}} / {{days.length}}<small v-if="row.missing_items">{{row.missing_items}} 单缺明细</small></td>
                </tr>
              </tbody>
            </table>
          </div>
          <p v-else>没有匹配的店铺，请调整搜索条件。</p>
        </template>
      </MatrixOpportunities>
    </template>
    <dialog ref="picker" aria-label="选择店铺">
      <h3>选择店铺</h3>
      <div class="search">
        <svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="10.5" cy="10.5" r="6.5"/><path d="m16 16 5 5"/></svg>
        <input v-model="search" type="search" placeholder="搜索店铺、环境名称或编号" aria-label="搜索店铺" autofocus/>
      </div>
      <div class="actions">
        <button @click="matches.forEach(shop=>draft.add(shop.id))">{{search.trim()?'全选搜索结果':'全选'}}</button>
        <button @click="draft.clear()">清空</button><small>已选 {{draft.size}} / {{data.shops.length}} 家</small>
      </div>
      <div class="options">
        <label v-for="shop in matches" :key="shop.id"><input v-model="draft" type="checkbox" :value="shop.id"/>
          <span>{{shop.name}}<small>{{shop.environment}} · {{shop.code}}</small></span>
        </label>
        <p v-if="!matches.length">没有匹配的店铺</p>
      </div>
      <footer><button @click="picker?.close()">取消</button><button class="primary" :disabled="!draft.size" @click="apply">应用选择</button></footer>
    </dialog>
  </section>
</template>

<style scoped>
.analysis{container-type:inline-size;padding:18px 20px;color:var(--erp-text);font-size:13px;font-variant-numeric:tabular-nums}
.toolbar,.actions,footer,.switch{display:flex;align-items:center;gap:10px}
.toolbar,.actions{flex-wrap:wrap}
.analysis-title,.shop-meta{display:flex;align-items:center;flex-wrap:wrap;gap:8px}
.shop-meta .batch-sync{margin-right:auto}
.shop-meta{justify-content:space-between;margin:8px 0}
.toolbar>div:first-child{margin-right:auto}
h2,h3,p{margin:0}
h2{font-size:16px}
h3{font-size:14px}
small,p,.stats span{color:var(--erp-muted);font-size:12px;line-height:1.6}
small{display:block}
p{margin:12px 0}
.analysis .warn,.analysis [role=alert]{color:#a4590b}
.analysis button{
  display:inline-flex;align-items:center;justify-content:center;gap:6px;
  min-height:34px;padding:5px 12px;border:1px solid var(--erp-control-border);border-radius:8px;
  background:var(--erp-surface);color:var(--erp-text-secondary);font:inherit;font-size:12px;white-space:nowrap;cursor:pointer;
}
.analysis button:hover:enabled{color:var(--erp-primary);border-color:var(--erp-primary-border);background:var(--erp-primary-tint)}
.analysis button:focus-visible{outline:2px solid var(--erp-primary);outline-offset:2px}
.analysis button:disabled{opacity:.5;cursor:not-allowed}
.analysis svg{width:16px;height:16px;fill:none;stroke:currentColor;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round}
.toolbar{gap:8px}
.toolbar .shop-control{color:var(--erp-text);gap:8px}
.shop-control svg:first-child{color:var(--erp-primary)}
.shop-control svg:last-child{width:14px;color:var(--erp-muted)}
.toolbar :deep(.finance-range-label){display:none}
.toolbar :deep(.finance-range-field){width:245px;max-width:100%}
.toolbar :deep(.finance-range-trigger){height:34px;min-height:34px;padding:5px 10px;border-radius:8px;font-size:12px}
.switch{gap:2px;padding:3px;background:var(--erp-surface-subtle);border:1px solid var(--erp-border);border-radius:9px}
.switch button{border:1px solid transparent;border-radius:6px;background:transparent;min-height:26px;padding:2px 10px;line-height:20px;font-weight:500}
.switch button:hover:enabled{border-color:transparent;background:var(--erp-primary-soft)}
.switch button[aria-pressed=true],.switch button[aria-pressed=true]:hover:enabled{
  background:var(--erp-surface);border-color:var(--erp-primary-border);color:var(--erp-primary);font-weight:600;box-shadow:0 1px 3px #14284a12;
}
.analysis button.primary{background:var(--erp-primary);border-color:var(--erp-primary);color:white}
.analysis button.primary:hover:enabled{background:var(--erp-primary-hover);color:white}
.stats{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px;margin-top:18px}
.metric{position:relative;min-width:0}
.metric .details{position:absolute;bottom:10px;right:10px;min-height:30px;padding:4px 8px;background:transparent;border:none;color:var(--erp-primary);font-weight:650}
.metric:has(.details) strong{padding-right:40px}
.stats .trend-toggle{display:block;width:100%;height:100%;min-width:0;padding:15px 18px;text-align:left;white-space:normal;color:var(--erp-text);border:1px solid var(--erp-border);border-radius:9px}
.stats button[aria-pressed=true],.stats button[aria-pressed=true]:hover:enabled{background:var(--erp-primary-soft);border-color:var(--erp-primary-border);color:var(--erp-primary)}
strong{display:block;font-size:25px;margin-top:6px;overflow-wrap:anywhere}
.charts{display:grid;grid-template-columns:minmax(0,1fr) clamp(400px,34%,510px);gap:20px;margin-top:16px;padding-top:16px;border-top:1px solid var(--erp-border)}
.charts h3{margin-bottom:10px}
.charts>div+div{border-left:1px solid var(--erp-border);padding-left:20px}
@container (max-width:940px){
  .charts{grid-template-columns:minmax(0,1fr)}
  .charts>div+div{border-left:0;padding-left:0;border-top:1px solid var(--erp-border);padding-top:16px}
}
.stats button[aria-pressed=true] span{color:var(--erp-primary);font-weight:600}
.shop-query,.shop-sort{height:34px;margin:0;min-width:0;padding:6px 10px;border:1px solid var(--erp-control-border);border-radius:7px;background:var(--erp-surface);color:var(--erp-text);font:inherit;font-size:12px}
.shop-query{flex:0 1 220px}
.shop-sort{width:152px}
.shop-trend{display:flex;align-items:flex-end;justify-content:space-around;width:90px;height:30px;margin-left:auto;background:var(--erp-surface-subtle)}
.shop-trend span{flex:1;max-width:8px;min-width:0;background:var(--erp-primary)}
.shop-trend .unknown{background:var(--erp-control-border)}
.shop-trend .zero{background:var(--erp-primary-soft)}
.scroll{max-height:480px;overflow:auto}
.analysis table{width:100%;border-collapse:collapse}
.analysis :is(th,td){padding:11px 14px;text-align:right;white-space:nowrap;border-bottom:1px solid var(--erp-border);font-size:12px}
.analysis th{position:sticky;top:0;background:var(--erp-surface-subtle);font-weight:500}
.analysis :is(th,td):nth-child(2){text-align:left;white-space:normal;overflow-wrap:anywhere;min-width:150px}
dialog{width:min(420px,92vw);padding:20px;border:0;border-radius:12px;color:inherit;box-shadow:0 16px 60px #14284a29}
dialog::backdrop{background:#15243a55}
.search{display:flex;align-items:center;gap:9px;margin:16px 0 10px;padding:0 11px;border:1px solid var(--erp-control-border);border-radius:8px;color:var(--erp-muted)}
.search:focus-within{border-color:var(--erp-primary);box-shadow:0 0 0 3px var(--erp-primary-soft);color:var(--erp-primary)}
.search input[type=search]{appearance:none;flex:1;min-width:0;height:36px;padding:0;margin:0;border:0;outline:0;box-shadow:none;background:transparent;color:var(--erp-text);font:inherit}
.search input::placeholder{color:var(--erp-muted)}
.actions button,.toolbar .reset{border-color:transparent;background:transparent;color:var(--erp-primary);padding-inline:6px;min-height:28px}
.actions button+button{color:var(--erp-text-secondary)}
.actions small{margin-left:auto}
.options{height:min(350px,44vh);margin:10px 0 16px;overflow:auto;border-block:1px solid var(--erp-border)}
.options label{display:flex;align-items:center;gap:10px;padding:9px;border-radius:7px;cursor:pointer;overflow-wrap:anywhere}
.options label:hover{background:var(--erp-primary-soft)}
.options input{width:16px;height:16px;flex:none;accent-color:var(--erp-primary)}
footer{justify-content:flex-end}
@container (max-width:1020px){
  .toolbar>div:first-child{width:100%;margin-bottom:4px}
}
@container (max-width:780px){
  .toolbar .switch{order:2}
  .toolbar .refresh{margin-left:auto}
}
@container (max-width:560px){
  .toolbar .switch,.toolbar :deep(.finance-range-field){width:100%}
  .toolbar .switch button{flex:1;padding-inline:3px}
  .toolbar :deep(.finance-range-field){order:3}
}
@media(max-width:760px){
  .analysis{padding:12px}
  .stats{grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}
  .stats .trend-toggle{padding:10px}
  .metric .details{bottom:6px;right:4px}
}
.analysis .sync-check{width:34px;text-align:center;padding-inline:8px}
.analysis .sync-check input{width:15px;height:15px;margin:0;vertical-align:middle;accent-color:var(--erp-primary);cursor:pointer}
.analysis button.batch-sync{width:auto;background:var(--erp-primary);color:white;border-color:transparent}
.analysis button.batch-sync:hover:enabled{background:var(--erp-primary-hover);color:white}
.analysis button.batch-sync:disabled{opacity:.5;cursor:not-allowed}
</style>
