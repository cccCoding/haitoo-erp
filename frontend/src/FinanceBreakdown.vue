<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue'
import type { AxiosInstance } from 'axios'
import { dialogFocus as vDialogFocus } from './dialog-focus'
import { financeInstant } from './finance'
import TitlePagination from './TitlePagination.vue'

const props=defineProps<{
  scope:{ids:number[];name:string;start:string;end:string;kind:string}
  api:AxiosInstance
  token:string
  shopName:(id:number)=>string
  amount:(value:string|null)=>string
  date:(value:string)=>string
}>()
const emit=defineEmits<{close:[];detail:[row:any];unauthorized:[]}>()
const {kind,ids,start,end}=props.scope
const titles:Record<string,string>={all:'全部订单',settled:'已结算订单',unsettled:'未结算订单',
  calculated:'已核算订单',pending:'待核算订单',skus:'商品销量与成本明细',ads:'广告明细',expenses:'其他成本明细'}
const orders=!['skus','ads','expenses'].includes(kind)
const path=kind==='ads'?'ad-costs':kind==='expenses'?'expenses':'results'
const rows=ref<any[]>([]), total=ref(0), page=ref(1), size=ref(20)
const pendingCost=ref<{cost_total:string|null;missing_cost_count:number}|null>(null)
const search=ref(''), reason=ref(''), busy=ref(false), error=ref('')
const scroll=ref<HTMLElement|null>(null)
const controller=new AbortController()
onUnmounted(()=>controller.abort())
function submit(){
  load(1,size.value, false,search.value.trim())
}
let appliedSearch=''
async function load(target=1,limit=size.value,download=false,term=appliedSearch){
  if(busy.value)return
  busy.value=true
  error.value=''
  const params=new URLSearchParams({paid_from:financeInstant(start),paid_to:financeInstant(end,'end')})
  ids.forEach(id=>params.append('shop_ids',String(id)))
  params.set('page_size',String(kind==='skus'?1:limit))
  if(orders){
    params.set('order_status',kind)
    params.set('order_page',String(target))
    params.set('order_search',term)
    params.set('reason',reason.value)
    params.set('download_orders',String(download))
    params.set('sku_page_size','1')
  }else if(kind==='skus'){
    params.set('sku_page',String(target))
    params.set('sku_page_size',String(limit))
    params.set('sku_search',term)
  }else params.set('page',String(target))
  try{
    const {data}=await props.api.get('/finance/'+path+'?'+params,{
      headers:{Authorization:'Bearer '+props.token},signal:controller.signal,responseType:download?'blob':'json'
    })
    if(download){
      const link=document.createElement('a')
      link.href=URL.createObjectURL(data)
      link.download=titles[kind]+'_'+start+'_'+end+'.xlsx'
      link.click()
      setTimeout(()=>URL.revokeObjectURL(link.href),1000)
      return
    }
    const result=orders?data.orders:kind==='skus'?data.skus:data
    if(kind==='pending')pendingCost.value={cost_total:result.cost_total,missing_cost_count:result.missing_cost_count}
    rows.value=result.items
    total.value=result.total
    page.value=target
    size.value=limit
    appliedSearch=term
    if(scroll.value)scroll.value.scrollTop=0
  }catch(e:any){
    if(controller.signal.aborted)return
    if(e.response?.status===401)emit('unauthorized')
    if(!download){rows.value=[];total.value=0;pendingCost.value=null}
    error.value=download?'导出失败，请重试':'明细加载失败，请重试'
  }finally{busy.value=false}
}
onMounted(()=>load())
</script>

<template>
  <div class="modal-backdrop" @click.self="emit('close')">
    <section v-dialog-focus="{close:()=>emit('close')}" class="modal-card breakdown" role="dialog" aria-modal="true" aria-labelledby="breakdown-title">
      <header>
        <h2 id="breakdown-title">{{scope.name}} · {{titles[kind]}}</h2>
        <button class="link" @click="emit('close')">关闭</button>
      </header>
      <p>{{start}} 至 {{end}} · 北京时间 · 人民币<span v-if="kind==='skus'"> · 仅已核算数量计入商品成本</span></p>
      <form v-if="orders||kind==='skus'" @submit.prevent="submit">
        <input v-model="search" type="search" :disabled="busy" maxlength="120" :placeholder="orders?'搜索订单编号':'搜索基础 SKU 前缀'" :aria-label="orders?'订单编号':'基础 SKU'"/>
        <select v-if="orders && kind!=='calculated'" v-model="reason" :disabled="busy" aria-label="异常类型" @change="submit">
          <option value="">全部原因</option>
          <option v-if="kind!=='settled'" value="缺后台账单">缺少结算</option>
          <option>缺成本</option><option v-if="kind!=='unsettled'">缺汇率</option><option>缺 ERP</option>
        </select>
        <button type="submit" class="primary" :disabled="busy">查询</button>
        <button v-if="orders" type="button" class="link export" :disabled="busy||!total" @click="load(page,size,true)">导出订单明细</button>
      </form>
      <div v-if="pendingCost" class="pending-cost" role="status">
        <span>待核算订单商品成本合计</span>
        <strong>{{amount(pendingCost.cost_total)}}</strong>
        <span>共 {{total}} 单</span>
        <span v-if="pendingCost.missing_cost_count" class="warn">{{pendingCost.missing_cost_count}} 单成本不完整，未计入合计</span>
      </div>
      <div v-if="error" role="alert">{{error}} <button class="link" @click="submit">重新加载</button></div>
      <div ref="scroll" class="records" :aria-busy="busy">
        <table v-if="orders">
          <thead><tr><th>店铺 / 订单编号</th><th>下单时间</th><th>销售额</th><th>结算金额</th><th>商品成本</th><th>订单利润</th><th>核算状态</th><th>操作</th></tr></thead>
          <tbody><tr v-for="r in rows" :key="r.id">
            <td>{{r.shop_name}}<small>{{r.order_number}}</small></td><td>{{date(r.paid_at)}}</td>
            <td>{{amount(r.sales)}}</td><td>{{amount(r.settlement)}}</td><td>{{amount(r.cost)}}</td>
            <td :class="{loss:Number(r.profit)<0}">{{amount(r.profit)}}</td>
            <td :class="{warn:r.profit===null}">{{r.statuses.join('、').replace('缺后台账单','缺少结算')}}</td>
            <td><button class="link" @click="emit('detail',r)">明细</button></td>
          </tr></tbody>
        </table>
        <table v-else-if="kind==='skus'">
          <thead><tr><th>店铺</th><th>基础 SKU</th><th>订单数</th><th>总销量（件）</th><th>已核算数量</th><th>单价</th><th>计入成本</th></tr></thead>
          <tbody><tr v-for="r in rows" :key="r.shop_id+'-'+r.base_sku">
            <td>{{r.shop_name}}</td><td>{{r.base_sku}}</td><td>{{r.order_count}}</td><td>{{r.quantity}}</td>
            <td>{{r.accounted_quantity}}</td><td :class="{warn:r.unit_cost===null}">{{r.unit_cost===null?'缺成本':amount(r.unit_cost)}}</td><td>{{amount(r.accounted_cost)}}</td>
          </tr></tbody>
        </table>
        <table v-else>
          <thead><tr><th>店铺</th><th>记账日期</th><th>原币金额</th><th v-if="kind==='ads'">汇率</th><th>折合人民币</th><th v-if="kind==='expenses'">备注</th></tr></thead>
          <tbody><tr v-for="r in rows" :key="r.id">
            <td>{{shopName(r.shop_id)}}</td><td>{{r.cost_date}}</td>
            <td>{{r.amount}} {{r.currency}}</td><td v-if="kind==='ads'">{{r.rate??'—'}}</td>
            <td :class="{warn:r.cny_amount===null}">{{r.cny_amount===null?'缺汇率':amount(r.cny_amount)}}</td><td v-if="kind==='expenses'" class="note">{{r.note||'—'}}</td>
          </tr></tbody>
        </table>
        <p v-if="!rows.length&&!error" class="empty">{{busy?'正在加载…':'当前条件下暂无明细'}}</p>
      </div>
      <TitlePagination :label="titles[kind]" :page="page" :page-size="size" :total="total" :disabled="busy"
        @page="load($event)" @page-size="load(1,$event)"/>
    </section>
  </div>
</template>

<style scoped>
.modal-card.breakdown{width:min(1240px,94vw);max-width:94vw;height:min(800px,90dvh);max-height:90dvh;display:flex;flex-direction:column;gap:14px;overflow:auto;padding:clamp(14px,2vw,28px)}
header,form{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
header{justify-content:space-between}
.breakdown h2,.breakdown p{margin:0;overflow-wrap:anywhere}
.breakdown p,small{font-size:13px;color:#64748b}
small{display:block;margin-top:4px}
.breakdown form :is(input,select){width:auto;max-width:100%;margin:0;padding:9px 12px;border:1px solid var(--erp-control-border);border-radius:8px;font:inherit}
.breakdown .link{background:none;color:var(--erp-primary);border:none;box-shadow:none;padding:0;min-height:0;font:inherit}
.export{margin-left:auto}
.pending-cost{display:flex;align-items:center;flex-wrap:wrap;gap:6px 14px;padding:10px 14px;background:var(--erp-primary-tint);border-radius:8px;color:#52627a;font-size:13px}
.pending-cost strong{font-size:18px;color:var(--erp-primary);font-variant-numeric:tabular-nums}
.records{flex:1;min-height:125px;overflow:auto;border:1px solid #e2e8f0;border-radius:9px}
table{width:100%;border-spacing:0;white-space:nowrap;font-size:13px;font-variant-numeric:tabular-nums}
th,td{text-align:right;padding:13px 12px;border-bottom:1px solid #edf1f6}
th{position:sticky;top:0;background:#f8fafc;color:#52627a}
:is(th,td):nth-child(-n+2){text-align:left}
tbody tr:hover{background:var(--erp-primary-tint)}
.note{white-space:normal;overflow-wrap:anywhere;max-width:280px}
.warn{color:#b45309}
.loss,[role=alert]{color:#b91c1c}
</style>
