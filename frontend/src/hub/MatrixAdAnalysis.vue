<script setup lang="ts">
import {useSyncSelection} from './useSyncSelection'
import type {ShopSync} from './matrix'
import {computed,ref,shallowRef,watch} from 'vue'
import axios, {type AxiosInstance} from 'axios'
import FinanceDateRangePicker from '../FinanceDateRangePicker.vue'
import {financeRangePreset,shiftFinanceDate} from '../finance'
import {matrixRequestError,matrixTime,shopTypeLabel} from './matrix'
import {formatMetric,sortRows,type AdShop,type AdReport} from './ad-analysis'
import MatrixAdTrend from './MatrixAdTrend.vue'

const props=defineProps<{api:AxiosInstance;token:string}>()
const emit=defineEmits<{shop:[shop:AdShop];sync:[request:ShopSync];unauthorized:[]}>()
const presets={last7:'近 7 天',last30:'近 30 天',thisMonth:'本月',lastMonth:'上月'}
type Preset=keyof typeof presets
function preset(key:Preset){
  const value=financeRangePreset(key)
  if(key==='last7'||key==='last30')value.start=shiftFinanceDate(value.start,-1)
  return value
}
const range=ref(preset('last30'))
const active=computed(()=>Object.entries(presets).find(([key])=>{
  const value=preset(key as Preset)
  return value.start===range.value.start&&value.end===range.value.end
})?.[0])
const columns={name:'店铺',cost:'广告费用',revenue:'广告成交金额',orders:'SKU 订单量',cpo:'平均订单成本',roi:'ROI',balance:'广告余额',updated_at:'最近采集'}
type SortKey=keyof typeof columns
const sort=ref<SortKey>('cost'),asc=ref(false)
function order(key:SortKey){
  asc.value=sort.value===key?!asc.value:key==='name'
  sort.value=key
}
const group=ref<string|null>(null),kind=ref<string|null>(null)
const selected=ref<number[]|null>(null)
const trendDialog=ref<HTMLDialogElement>()
const trend=ref<{id:number;title:string}|null>(null)
function showTrend(shop:AdShop){
  trend.value={id:shop.id,title:shop.name+' · 广告趋势'}
  trendDialog.value?.showModal()
}
const loading=ref(false),error=ref(''),revision=ref(0)
const report=shallowRef<AdReport>()
const reportCurrency='USD'
const options=computed(()=>report.value?.options??[])
const groups=computed(()=>[...new Set(options.value.map(s=>s.group))].sort())
const eligible=computed(()=>options.value.filter(s=>(!s.currency||s.currency===reportCurrency)
  &&(group.value===null||s.group===group.value)&&(!kind.value||s.shop_type===kind.value)))
watch([group,kind],()=>{selected.value=null})
const picker=ref<HTMLDialogElement>(),find=ref(''),draft=ref<number[]>([])
function matches(s:AdShop,text:string){return [s.name,s.code].some(v=>v.toLowerCase().includes(text.trim().toLowerCase()))}
const choices=computed(()=>eligible.value.filter(s=>matches(s,find.value)))
function open(){
  draft.value=eligible.value.filter(s=>!selected.value||selected.value.includes(s.id)).map(s=>s.id)
  find.value=''
  picker.value?.showModal()
}
function apply(){
  selected.value=draft.value.length===eligible.value.length?null:draft.value.slice()
  picker.value?.close()
}
const params=computed(()=>({...range.value,group:group.value,shop_type:kind.value,currency:reportCurrency,
  ids:selected.value}))
const auth=()=>({Authorization:'Bearer '+props.token})
watch([params,revision,()=>props.token],async(_,__,cleanup)=>{
  const controller=new AbortController()
  cleanup(()=>controller.abort())
  loading.value=true
  error.value=''
  try{
    const {data}=await props.api.post<AdReport>('/hub-v5/ads/analysis',params.value,{headers:auth(),signal:controller.signal})
    if(!controller.signal.aborted)report.value=data
  }catch(e){
    if(controller.signal.aborted)return
    if(axios.isAxiosError(e)&&e.response?.status===401)emit('unauthorized')
    error.value=matrixRequestError(e)
  }finally{if(!controller.signal.aborted)loading.value=false}
},{immediate:true})
const rows=computed(()=>report.value?.rows??[])
const known=computed(()=>rows.value.filter(s=>s.covered>0).length)
const partial=computed(()=>rows.value.filter(s=>s.covered>0&&s.covered<report.value!.days).length)
const sorted=computed(()=>sortRows(rows.value,sort.value,asc.value))
const {checked,all,toggleAll}=useSyncSelection(()=>sorted.value.map(row=>row.id))
</script>

<template>
  <div class="aa" :aria-busy="loading">
    <section class="box">
      <div class="bar filters">
        <div class="switch">
          <button v-for="(label,key) in presets" :key="key" :aria-pressed="active===key" @click="range=preset(key)">{{label}}</button>
        </div>
        <FinanceDateRangePicker v-model:start="range.start" v-model:end="range.end" label="广告日期" :clearable="false" :preset-keys="[]"/>
        <select v-model="group" aria-label="店铺分组"><option :value="null">全部分组</option><option v-for="g in groups" :key="g" :value="g">{{g||'未分组'}}</option></select>
        <select v-model="kind" aria-label="店铺类型"><option :value="null">全部类型</option><option value="cross_border">跨境店</option><option value="local">本土店</option></select>
        <button :disabled="!eligible.length||loading" @click="open">{{selected?'已选 '+selected.length+' 家':'全部店铺（'+eligible.length+'）'}} ▾</button>
        <button v-if="selected" class="link" @click="selected=null">取消店铺筛选</button>
        <button :disabled="loading" @click="revision++">{{loading?'加载中…':'刷新'}}</button>
        <span class="hint" v-if="report&&!error">已采集 {{known}}/{{rows.length}} 家 · 部分缺采 {{partial}} 家 · 未采集 {{rows.length-known}} 家</span>
      </div>
      <p v-if="error" role="alert">{{error}}</p>
    </section>
    <template v-if="report&&!error">
      <section class="box">
        <div class="bar">
          <h2>店铺广告明细</h2>
          <button type="button" class="batch-sync" :disabled="loading||!checked.length"
              @click="emit('sync',{ids:[...checked],step:'ads',days:active==='last7'?7:30})">批量同步{{checked.length?'（'+checked.length+'）':''}}</button>
        </div>
        <div class="table-wrap">
          <table>
            <thead><tr><th class="sync-check"><input type="checkbox" aria-label="全选当前店铺" :checked="all"
                :indeterminate="!!checked.length&&!all" :disabled="loading||!sorted.length" @change="toggleAll"></th>
              <th v-for="(label,key) in columns" :key="key" :aria-sort="sort===key?(asc?'ascending':'descending'):'none'">
                <button @click="order(key)">{{label}} {{sort===key?(asc?'↑':'↓'):'↕'}}</button>
              </th>
              <th>操作</th>
            </tr></thead>
            <tbody>
              <tr v-for="row in sorted" :key="row.id">
                  <td class="sync-check"><input type="checkbox" v-model="checked" :value="row.id" :disabled="loading" :aria-label="'选择同步 '+row.name"></td>
                <td><button class="link" @click="emit('shop',row)">{{row.name}}</button><small>{{shopTypeLabel(row.shop_type)}} · {{row.code}}</small></td>
                <td><b>{{formatMetric('cost',row.cost,reportCurrency)}}</b></td>
                <td v-for="key in (['revenue','orders','cpo','roi'] as const)" :key="key">{{formatMetric(key,row[key],reportCurrency)}}</td>
                <td title="最近一次采集的可用余额">{{formatMetric('cost',row.balance,reportCurrency)}}</td>
                <td>{{matrixTime(row.updated_at)}}
                  <small :class="{incomplete:row.covered<report.days}">{{row.covered?'覆盖 '+row.covered+' / '+report.days+' 天':'未采集'}}</small>
                </td>
                <td><button class="link" :disabled="!row.covered||loading" aria-haspopup="dialog"
                  :aria-label="row.name+'详情'" @click="showTrend(row)">详情</button></td>
              </tr>
              <tr v-if="!sorted.length"><td colspan="10">没有符合条件的店铺</td></tr>
            </tbody>
            <tfoot v-if="rows.length"><tr><td></td><td>合计 · {{rows.length}} 家</td>
              <td>{{formatMetric('cost',report.summary.cost,reportCurrency)}}</td>
              <td v-for="key in (['revenue','orders','cpo','roi'] as const)" :key="key">{{formatMetric(key,report.summary[key],reportCurrency)}}</td>
              <td>—</td><td>{{known}} / {{rows.length}} 家</td><td></td>
            </tr></tfoot>
          </table>
        </div>
      </section>
    </template>
    <dialog ref="trendDialog" class="trend-dialog" :aria-label="trend?.title" @close="trend=null">
      <button class="close" @click="trendDialog?.close()">关闭</button>
      <MatrixAdTrend v-if="trend" :api="api" :token="token" :id="trend.id" :title="trend.title"
        :start="range.start" :end="range.end" :currency="reportCurrency" @unauthorized="emit('unauthorized')"/>
    </dialog>
    <dialog ref="picker" aria-label="选择广告店铺">
      <div class="bar"><h2>选择店铺</h2><button class="right" @click="picker?.close()">取消</button></div>
      <input type="search" v-model="find" placeholder="店铺名称、环境编号" aria-label="筛选店铺">
      <div class="bar"><button @click="draft=[...new Set([...draft,...choices.map(s=>s.id)])]">全选匹配</button><button @click="draft=[]">清空</button>
        <button class="right apply" :disabled="!draft.length" @click="apply">应用（{{draft.length}}）</button></div>
      <div class="choices">
        <label v-for="shop in choices" :key="shop.id"><input type="checkbox" v-model="draft" :value="shop.id">{{shop.name}} <small>{{shop.code}}</small></label>
        <p v-if="!choices.length">未找到匹配店铺</p>
      </div>
    </dialog>
  </div>
</template>

<style scoped>
.aa{display:grid;grid-template-columns:minmax(0,1fr);gap:14px;min-width:0;margin-top:16px;font-size:13px;color:#29344c;font-variant-numeric:tabular-nums}
.box{min-width:0;background:#fff;border:1px solid var(--erp-border);border-radius:10px;padding:18px 20px}
.bar,.switch,.choices label{display:flex;align-items:center;flex-wrap:wrap;gap:10px}
.bar h2{font-size:16px;line-height:24px;margin:0 8px 0 0}
.bar :deep(.finance-range-label){display:none}
.bar :deep(.finance-range-field){width:212px;max-width:100%}
.bar :deep(.finance-range-trigger){height:34px;min-height:34px;padding:5px 10px;font-size:12px}
.bar.filters{flex-wrap:nowrap;gap:8px;overflow-x:auto;white-space:nowrap}
.filters>*{flex:none}
.filters .switch{flex-wrap:nowrap}
.filters .hint{margin-left:auto}
.aa select,.aa input[type=search]{width:auto;max-width:100%;margin-block:0;background:white;color:inherit;border:1px solid var(--erp-border);font:inherit;border-radius:6px;padding:6px 10px;height:34px}
.aa .filters select{max-width:135px;padding-inline:5px;font-size:12px}
.aa input[type=checkbox]{width:15px;height:15px;margin:0;accent-color:var(--erp-primary)}
.aa button{display:inline-flex;align-items:center;justify-content:center;padding:6px 10px;width:auto;min-height:34px;font:inherit;white-space:nowrap;background:white;color:#515f78;border:1px solid var(--erp-border);border-radius:6px;cursor:pointer}
.aa button:disabled{opacity:.5;cursor:not-allowed}
.aa button:not(:disabled):hover,.aa button.link{color:var(--erp-primary)}
.aa .right{margin-left:auto}
.switch{background:#f3f5f9;border-radius:7px;gap:2px;padding:3px}
.switch button{background:transparent;border:0;min-height:28px;padding:4px 6px;font-size:12px}
.switch [aria-pressed=true]{color:var(--erp-primary);background:white;box-shadow:0 1px 4px #1e33521a;font-weight:600}
.hint,.aa small{color:#68758a;font-size:12px;line-height:1.6}
p{margin:10px 0 0}
dialog.trend-dialog{width:min(960px,94vw)}
.trend-dialog .close{float:right;margin-left:12px}
.aa button.link:disabled{color:#929bad;cursor:not-allowed}
.table-wrap{overflow:auto;max-height:600px;margin-top:14px}
.aa table{width:100%;border-spacing:0;white-space:nowrap;font-size:12px}
.aa th,.aa td{padding:10px 8px;text-align:right;border-bottom:1px solid #edf0f6}
.aa th{position:sticky;top:0;background:#f6f8fc;z-index:1}
.aa :is(th,td):nth-child(2){text-align:left}
.aa th button,.aa button.link{background:none;border:0;min-height:22px;padding:0}
.aa td small{display:block;font-size:11px}
.aa tbody tr:hover,.aa tfoot{background:#f6f9ff}
.aa tfoot{font-weight:600}
.aa small.incomplete{color:#aa6200}
[role=alert]{color:#b42318}
dialog{border:0;border-radius:12px;padding:20px;width:min(440px,92vw);color:inherit}
dialog::backdrop{background:#18244355}
.aa dialog input[type=search]{width:100%;margin:12px 0}
.aa .apply{color:white;background:var(--erp-primary)}
.choices{max-height:44vh;overflow:auto;margin-top:10px}
.choices label{padding:10px 4px;border-top:1px solid #edf0f6;cursor:pointer}
@media(max-width:750px){.box{padding:12px}.aa .right{margin-left:0}}
.aa .sync-check{width:34px;text-align:center;padding-inline:8px}
.aa .sync-check input{width:15px;height:15px;margin:0;vertical-align:middle;accent-color:var(--erp-primary);cursor:pointer}
.aa button.batch-sync{width:auto;background:var(--erp-primary);color:white;border-color:transparent}
.aa button.batch-sync:hover:enabled{background:var(--erp-primary-hover);color:white}
.aa button.batch-sync:disabled{opacity:.5;cursor:not-allowed}
</style>
