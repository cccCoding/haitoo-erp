<script setup lang="ts">
import {computed, ref, watch} from 'vue'
import type {AxiosInstance} from 'axios'
import {adRanges, adRangeLabel, type AdRange, type ShopSync} from './matrix'

type Day = {stat_date:string; cost:string; sku_orders:number; gross_revenue:string; roi:string|null; cost_per_order:string|null}
const props=defineProps<{api:AxiosInstance;environmentId:number;token:string}>()
const emit=defineEmits<{sync:[request:ShopSync];unauthorized:[]}>()
const days=ref<AdRange>(30)
const data=ref<{items:Day[];currency?:string}>({items:[]})
const loading=ref(false), error=ref(''), refresh=ref(0)
const total=computed(()=>{
  const rows=data.value.items
  const cost=rows.reduce((sum,r)=>sum+Number(r.cost),0)
  const orders=rows.reduce((sum,r)=>sum+r.sku_orders,0)
  const revenue=rows.reduce((sum,r)=>sum+Number(r.gross_revenue),0)
  return [cost,orders,orders?cost/orders:null,revenue,cost?revenue/cost:null]
})
const labels=['广告成本','SKU 订单量','平均订单成本','广告成交金额','ROI']
const amount=(v:number|string|null)=>v==null?'—':fmt(v)+' '+data.value.currency
const fmt=(n:number|string|null)=>n==null?'—':Number(n).toFixed(2)
watch([days,refresh,()=>props.token],async(_,__,cleanup)=>{
  const control=new AbortController()
  cleanup(()=>control.abort())
  error.value=''
  loading.value=true
  try{
    const result=await props.api.get('/hub-v5/environments/'+props.environmentId+'/ads',{
      params:{days:days.value},headers:{Authorization:'Bearer '+props.token},signal:control.signal})
    if(!control.signal.aborted)data.value=result.data
  }catch(e:any){
    if(control.signal.aborted)return
    if(e.response?.status===401)emit('unauthorized')
    error.value=e.response?.data?.detail||'广告数据加载失败'
  }finally{if(!control.signal.aborted)loading.value=false}
},{immediate:true})
</script>

<template>
  <section class="ads">
    <div class="ads-toolbar">
      <strong>广告概览</strong>
      <div class="ads-actions">
        <select v-model="days" aria-label="广告统计周期">
          <option v-for="d in adRanges" :key="d" :value="d">{{adRangeLabel(d)}}</option>
        </select>
        <button type="button" :disabled="loading" @click="refresh++">
          <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <path d="M20 5v6h-6M4 19v-6h6M4.6 9A8 8 0 0 1 20 11M4 13a8 8 0 0 0 15.4 2"/>
          </svg>
          刷新
        </button>
        <button type="button" class="sync" @click="emit('sync',{step:'ads',ids:[environmentId],days})">同步</button>
      </div>
    </div>
    <p v-if="loading">正在加载广告数据…</p>
    <p v-else-if="error" role="alert">{{error}}</p>
    <p v-else-if="!data.items.length">当前周期暂无数据。点击「同步」采集广告数据。</p>
    <template v-else>
      <p>已采集 {{data.items.length}} / {{days+1}} 天，含起始日和今天。仅汇总已采集日期。</p>
      <div class="metrics">
        <div v-for="(title,i) in labels" :key="title">{{title}}<strong>{{i===1?total[i]+' 单':i===4?fmt(total[i]):amount(total[i])}}</strong></div>
      </div>
      <div class="scroll">
        <table>
          <thead><tr><th>日期</th><th v-for="title in labels" :key="title">{{title}}</th></tr></thead>
          <tbody><tr v-for="r in data.items" :key="r.stat_date"><td>{{r.stat_date}}</td><td>{{amount(r.cost)}}</td>
            <td>{{r.sku_orders}} 单</td><td>{{amount(r.cost_per_order)}}</td><td>{{amount(r.gross_revenue)}}</td><td>{{fmt(r.roi)}}</td></tr></tbody>
        </table>
      </div>
    </template>
  </section>
</template>

<style scoped>
.ads{min-width:0;background:white;font-size:13px}
.ads-toolbar,.ads-actions{display:flex;align-items:center;gap:8px;white-space:nowrap}
.ads-toolbar{flex-wrap:wrap;justify-content:space-between}
.ads-toolbar strong{font-size:16px;line-height:24px}
.ads-actions{max-width:100%}
.ads-actions select,.ads-actions button{box-sizing:border-box;height:34px;min-height:34px;margin:0;padding:0 10px;font:inherit;border:1px solid var(--erp-border);border-radius:6px;background:white;color:inherit;cursor:pointer}
.ads-actions select{width:132px;min-width:0}
.ads-actions button{display:inline-flex;align-items:center;gap:6px;flex:none;width:auto;white-space:nowrap}
.ads-actions button.sync{background:var(--erp-primary);color:white;border-color:transparent}
.ads-actions button.sync:hover:not(:disabled){background:var(--erp-primary-hover);color:white}
.ads-actions button:hover:not(:disabled){color:var(--erp-primary);border-color:var(--erp-primary-border)}
.ads-actions button:disabled{opacity:.5;cursor:wait}
.ads p{margin:8px 0 0;line-height:1.6}
p,.metrics{color:var(--erp-text-secondary)}
.metrics{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(170px,100%),1fr));gap:10px;margin:16px 0}
.metrics div{padding:14px;border:1px solid var(--erp-border);border-radius:8px}
.metrics strong{display:block;overflow-wrap:anywhere;color:var(--erp-text);font-size:21px;margin-top:8px;font-variant-numeric:tabular-nums}
.scroll{overflow:auto;max-height:55vh}
table{width:100%;white-space:nowrap;border-spacing:0;font-variant-numeric:tabular-nums}
th,td{text-align:right;padding:10px;border-bottom:1px solid var(--erp-border)}
th{position:sticky;top:0;background:var(--erp-surface-subtle)}
th:first-child,td:first-child{text-align:left}
</style>
