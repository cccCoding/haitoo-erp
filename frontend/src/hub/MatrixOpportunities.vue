<script setup lang="ts">
import {computed, ref, shallowRef, watch} from 'vue'
import axios, {type AxiosInstance} from 'axios'
import MatrixAnalysisInfo from './MatrixAnalysisInfo.vue'
import MatrixOrderChart from './MatrixOrderChart.vue'
import MatrixProductId from './MatrixProductId.vue'
import {skuSalesByStyle, styleCode, type OpportunitySku} from './opportunity-skus'
import {matrixRequestError, percent} from './matrix'

type Shop = {id:number; name:string; code:string; catalog:boolean; covered_through:string|null}
type Row = {
  name:string|null; daily:Record<string,number>; orders:number; sales:number; previous:number; previous_sales:number
  first:string|null; last:string|null; tags:string[]; recent:number; baseline:number
  shops:Record<number,number>; listed:number
  listings?:{shop:number; id:string; name:string}[]
  labels?:string[]; unclassified?:boolean; active_sales?:number
  skus?:OpportunitySku[]
  history?:{created:string; number:string; shop:number; sales:number}[]
  sold?:number; active_sold?:number; matched?:number; top?:number
}
type Report = {shops:Shop[]; products:Row[]; templates:Row[]; covered:boolean; partial:boolean
  previous_start:string; missing:number; unmatched:number}
const props = defineProps<{api:AxiosInstance; token:string; start:string; end:string; ids:number[]; revision?:number}>()
const emit = defineEmits<{unauthorized:[]}>()
const data = shallowRef<Report>()
const mode = defineModel<'products'|'templates'|'shops'>('mode',{default:'products'})
const tag = ref(''), query = ref(''), error = ref(''), page = ref(1), retry = ref(0)
const sort = ref<'orders'|'sales'|'increase'|'shops'>('orders')
const selected = shallowRef<Row>()
const drawer = ref<HTMLDialogElement>()
const size = 20
const tags = ['快速起量','潜力款','首次出单','稳定出单','订单下滑']
watch([()=>props.ids.join(','),()=>props.start,()=>props.end,()=>props.revision,()=>props.token,retry],
  async (_, __, cleanup) => {
    const controller = new AbortController()
    cleanup(()=>controller.abort())
    drawer.value?.close()
    data.value = undefined
    error.value = ''
    page.value = 1
    try {
      const result = await props.api.post<Report>('/hub-v5/orders/opportunities', props.ids, {
        params:{start:props.start,end:props.end}, headers:{Authorization:'Bearer '+props.token}, signal:controller.signal,
      })
      if (!controller.signal.aborted) data.value = result.data
    } catch (cause) {
      if (controller.signal.aborted) return
      if (axios.isAxiosError(cause) && cause.response?.status===401) emit('unauthorized')
      error.value = matrixRequestError(cause)
    }
  }, {immediate:true})
watch(mode,()=>{tag.value='';query.value=''})
watch([mode,tag,query,sort],()=>{page.value=1})
const rows = computed(()=>mode.value==='shops' ? [] : data.value?.[mode.value] ?? [])
const coverage = computed(()=>data.value?.shops.filter(s=>!s.covered_through || s.covered_through<props.end).length ?? 0)
const missingCatalog = computed(()=>data.value?.shops.filter(s=>!s.catalog).length ?? 0)
const comparisonHint = computed(()=>{
  if (!data.value?.covered) return '订单数据不完整，暂不计算环比，也不判断快速起量或订单下滑。'
  return '按本期与上期的有效订单数计算。上期为零且本期有订单时显示“新增”。'+
    (data.value.partial ? '本期含未结束日期，环比为暂计。' : '')
})
function unavailable(label:string) {
  return !data.value?.covered && (label==='快速起量' || label==='订单下滑')
}
watch(data,report=>{if(report && unavailable(tag.value)) tag.value=''})
const counts = computed(()=>tags.map(label=>({label,count:unavailable(label) ? null : rows.value.filter(r=>r.tags.includes(label)).length})))
const shopNames = computed(()=>new Map(data.value?.shops.map(s=>[s.id,s.name+' · '+s.code])))
const shopsSold = (row:Row)=>Object.keys(row.shops).length
function score(row:Row) {
  if (sort.value==='increase') return row.orders-row.previous
  if (sort.value==='shops') return shopsSold(row)
  return row[sort.value]
}
const filtered = computed(()=>{
  const term = query.value.trim().toLowerCase()
  return rows.value.filter(row=>(!tag.value || row.tags.includes(tag.value)) &&
    (!term || [row.name ?? '未归类', ...row.labels ?? [], ...row.listings?.flatMap(l=>[l.id,l.name]) ?? [],
      ...row.skus?.flatMap(s=>[s.id,s.code]) ?? []].some(value=>value?.toLowerCase().includes(term))))
    .sort((a,b)=>score(b)-score(a))
})
const visible = computed(()=>filtered.value.slice((page.value-1)*size,page.value*size))
function skuCodes(row:Row) {
  const codes = new Set(row.skus?.map(s=>s.code ? styleCode(s.code) : s.id).filter(Boolean))
  return [...codes].join('、') || (!row.listed && row.name ? styleCode(row.name) : '—')
}
const skuSales = computed(()=>skuSalesByStyle(selected.value?.skus ?? []))
const dates = computed(()=>{
  const result = []
  for(let t=Date.parse(props.start);t<=Date.parse(props.end);t+=86400000) result.push(new Date(t).toISOString().slice(0,10))
  return result
})
const days = computed(()=>dates.value.map(date=>({date,count:selected.value?.daily[date] ?? 0})))
function bars(row:Row) {
  const max = Math.max(1,...Object.values(row.daily))
  return dates.value.map((date,i)=>{
    const n = row.daily[date]
    return n ? 'M'+(i+.5)+' 28v-'+(26*n/max) : ''
  }).join('')
}
function open(row:Row) {
  selected.value = row
  drawer.value?.showModal()
}
function known(n:number) {
  return n || (data.value?.covered ? 0 : '—')
}
const related = computed(()=>{
  const template = selected.value
  if (!template || template.listings) return []
  return data.value?.products.filter(row=>template.name===null ? row.unclassified : row.labels?.includes(template.name)) ?? []
})
function growth(row:Row) {
  if (!data.value?.covered) return '—'
  if (!row.previous) return row.orders ? '新增' : '—'
  return (row.orders>row.previous?'+':'')+percent(row.orders/row.previous-1,0)
}
</script>

<template>
  <section class="opportunities" aria-label="商品机会分析">
    <div class="opp-tools">
      <div class="tabs">
        <button :aria-pressed="mode==='products'" @click="mode='products'">商品机会榜</button>
        <button :aria-pressed="mode==='templates'" @click="mode='templates'">产品模板分析</button>
        <button v-if="$slots.shops" :aria-pressed="mode==='shops'" @click="mode='shops'">店铺表现</button>
      </div>
      <slot v-if="mode==='shops'" name="shop-tools"/>
      <template v-else>
      <input v-model="query" type="search" aria-label="搜索分析结果" :placeholder="mode==='products'?'搜索商品、ID、SKU、模板':'搜索产品模板'"/>
      <select v-model="sort" aria-label="排序方式">
        <option value="orders">有效订单优先</option><option value="sales">销量优先</option>
        <option value="increase">订单增量优先</option><option value="shops">出单店铺最多</option>
      </select>
      </template>
    </div>
    <slot v-if="mode==='shops'" name="shops"/>
    <p v-else-if="error" role="alert">{{error}} <button @click="retry++">重试</button></p>
    <p v-else-if="!data" role="status">正在分析商品与模板…</p>
    <template v-else>
      <div class="filters">
        <button :aria-pressed="!tag" @click="tag=''">全部 {{rows.length}}</button>
        <button v-for="t in counts" :key="t.label" :aria-pressed="tag===t.label" :disabled="t.count===null"
          :title="t.count===null ? comparisonHint : undefined" @click="tag=tag===t.label?'':t.label">{{t.label}} {{t.count ?? '—'}}</button>
        <div class="filter-info">
          <MatrixAnalysisInfo v-if="!data.covered || data.unmatched || missingCatalog" label="数据异常" warning>
            <p v-if="coverage">{{ids.length===1?'本店':coverage+' 家店铺'}}有未统计日期。</p>
            <p v-if="data.missing">对比范围内有 {{data.missing}} 单缺商品明细。</p>
            <p v-if="!data.covered">{{comparisonHint}}未确认的零值显示为 —。</p>
            <p v-if="data.unmatched">本期 {{data.unmatched}} 件未匹配商品，有编码的按店内 SKU 单列。</p>
            <p v-if="missingCatalog">{{missingCatalog}} 家店铺缺少商品快照，在售统计仅含已知商品。</p>
          </MatrixAnalysisInfo>
          <MatrixAnalysisInfo label="统计说明">
            <p>按有效订单统计，销量按件数统计。本期 {{start}} 至 {{end}}，上期从 {{data.previous_start}} 起，等长对比。</p>
            <p>商品优先按平台 SKU ID 匹配，缺 ID 时用店内唯一卖家 SKU。跨店仅将完整、店内唯一且完全相同的卖家 SKU 集合视为疑似同款。店铺按环境计，快照仅反映最近采集状态。</p>
            <p>同名模板合并。动销率为当前在售且本期出单的商品链接数 ÷ 当前在售链接数。一个链接的规格可能分属多个模板。头部占比按销量最高的单个链接占已匹配销量计算。</p>
            <p>首次出单以已同步历史为准，本期首次且至少 3 单、分布在至少 2 天为潜力款。至少 5 天出单且覆盖本期 5/7 以上为稳定出单。</p>
            <p>快速起量要求上期有单、本期至少 5 单且翻倍。订单下滑按有效订单判断，上期至少 5 单且本期减少一半以上。结束日为今天时，这两项判断均向前平移一天。</p>
          </MatrixAnalysisInfo>
        </div>
      </div>
      <div class="grid" v-if="visible.length">
        <table>
          <thead><tr><th>{{mode==='products'?'商品':'产品模板'}}</th><th v-if="mode==='products'" class="sku">商品 SKU</th><th>每日订单</th><th>本期 / 上期订单</th><th>环比<MatrixAnalysisInfo label="环比说明" compact :hint="comparisonHint">
              <p>{{comparisonHint}}</p>
              <p>本期 {{start}} 至 {{end}}，与 {{data.previous_start}} 起的等长周期比较。</p>
            </MatrixAnalysisInfo></th><th>本期 / 上期件数</th><th>出单天数</th>
            <template v-if="mode==='templates'"><th>动销 / 在售</th><th>动销率</th><th>头部占比</th></template>
            <th v-if="ids.length>1">出单店铺</th><th>机会标签</th><th>详情</th></tr></thead>
          <tbody><tr v-for="(row,i) in visible" :key="i">
            <td><button class="name" :title="row.name ?? undefined" @click="open(row)">{{row.listings && !row.listed?'未匹配在售链接':row.name ?? '未归类'}}</button>
              <MatrixProductId v-if="row.listings?.length===1" :key="row.listings[0].id" :id="row.listings[0].id"/>
              <small v-else-if="row.listed>1 && row.listings">疑似同款 · {{row.listed}} 家在售</small>
            </td>
            <td v-if="mode==='products'" class="sku">
              <span :title="skuCodes(row)">{{skuCodes(row)}}</span>
              <small v-if="row.labels?.length">模板 {{row.labels.join('、')}}</small>
            </td>
            <td><svg :viewBox="'0 0 '+dates.length+' 30'" preserveAspectRatio="none" aria-hidden="true"><path :d="bars(row)" :stroke-width="Math.min(.68,dates.length*.1)"/></svg></td>
            <td><b>{{known(row.orders)}}</b> / {{known(row.previous)}}</td><td :class="{down:data.covered && row.orders<row.previous}">{{growth(row)}}</td>
            <td>{{known(row.sales)}} / {{known(row.previous_sales)}}</td><td>{{known(Object.keys(row.daily).length)}} / {{dates.length}}</td>
            <template v-if="mode==='templates'"><td>{{known(row.active_sold??0)}} / {{row.listed}}</td><td>{{percent(row.listed && data.covered?(row.active_sold??0)/row.listed:null,1)}}</td><td>{{percent(row.matched?(row.top??0)/row.matched:null,1)}}</td></template>
            <td v-if="ids.length>1">{{known(shopsSold(row))}} / {{ids.length}}</td>
            <td><span v-for="label in row.tags" :key="label" class="badge" :class="{down:label==='订单下滑'}">{{label}}</span>{{row.tags.length?'':'—'}}</td>
            <td><button class="link" @click="open(row)">分析</button></td>
          </tr></tbody>
        </table>
      </div>
      <p v-else>{{rows.length?'没有符合筛选条件的记录':'暂无可分析记录，请同步订单和商品。'}}</p>
      <footer v-if="filtered.length>size"><span>共 {{filtered.length}} 条</span><button :disabled="page===1" @click="page--">上一页</button>{{page}} / {{Math.ceil(filtered.length/size)}}<button :disabled="page*size>=filtered.length" @click="page++">下一页</button></footer>
    </template>
    <Teleport to="body">
      <dialog class="opp-drawer" ref="drawer" aria-label="出单详情" @close="selected=undefined" @click.self="drawer?.close()">
        <article v-if="selected && data">
          <header><h3>{{selected.name ?? '未归类'}}</h3><button autofocus @click="drawer?.close()">关闭</button></header>
          <p>截至 {{end}} · 首次出单 {{selected.first ?? '—'}} · 最近出单 {{selected.last ?? '—'}}</p>
          <h4>本期 {{known(selected.orders)}} 单 · {{known(selected.sales)}} 件</h4>
          <MatrixOrderChart :days="days" metric="有效订单" unit="单"/>
          <p v-if="!data.covered">订单覆盖不完整，折线图中无有效订单记录的日期按 0 显示，实际订单数可能更高。</p>
          <p v-else>起量与下滑判断使用的有效订单 {{selected.recent}} 单，对比上期 {{selected.baseline}} 单{{data.partial?'（截至昨日）':''}}。</p>
          <template v-if="!selected.listings">
            <h4>当前在售商品</h4>
            <p>动销 {{selected.active_sold}} / {{selected.listed}} 个链接 · 每个在售链接平均售出 {{selected.listed ? ((selected.active_sales??0)/selected.listed).toFixed(2) : '—'}} 件</p>
            <p>本期共匹配 {{selected.sold}} 个出单链接，匹配销量 {{selected.matched}} / {{selected.sales}} 件。</p>
            <details v-if="related.length">
              <summary>查看本期相关商品（{{related.length}}）</summary>
              <p>点击查看整个商品的表现，可能含其他模板的规格。</p>
              <p v-for="(product,index) in related" :key="index"><button class="name" @click="selected=product">{{product.name}} · {{product.orders}} 单</button></p>
            </details>
          </template>
          <h4>店铺分布</h4>
          <table><thead><tr><th>店铺</th><th v-if="selected.listings">在售链接 / 商品 ID</th><th>有效订单</th></tr></thead>
            <tbody><tr v-for="shop in data.shops" :key="shop.id"><td>{{shopNames.get(shop.id)}}</td>
              <td v-if="selected.listings">
                <MatrixProductId v-for="listing in selected.listings.filter(l=>l.shop===shop.id)" :key="listing.id" :id="listing.id"/>
                <template v-if="!selected.listings.some(l=>l.shop===shop.id)">{{shop.catalog && selected.listed?'未发现匹配':'未知'}}</template>
              </td>
              <td>{{selected.shops[shop.id] ?? (data.covered?0:'—')}}</td></tr></tbody></table>
          <template v-if="selected.skus?.length">
            <h4>本期 SKU 销量（同店合并尺码）</h4>
            <table><thead><tr><th>卖家 SKU / 平台 ID</th><th>店铺</th><th>件数</th></tr></thead>
              <tbody><tr v-for="(sku,i) in skuSales" :key="i"><td>{{sku.code || '—'}}<small v-for="id in sku.ids" :key="id">{{id}}</small></td><td>{{shopNames.get(sku.shop)}}</td><td>{{sku.sales}}</td></tr></tbody></table>
            <h4>本期最近 10 笔有效订单</h4>
            <table><tbody><tr v-for="order in selected.history" :key="order.shop+'-'+order.number"><td>{{order.number}}<small>{{order.created.replace('T',' ')}}</small></td><td>{{shopNames.get(order.shop)}}</td><td>{{order.sales}} 件</td></tr></tbody></table>
          </template>
        </article>
      </dialog>
    </Teleport>
  </section>
</template>

<style scoped>
.opportunities,.opp-drawer{background:var(--erp-surface);color:var(--erp-text);font-size:13px;line-height:1.55;font-variant-numeric:tabular-nums}
.opportunities{border:1px solid var(--erp-border);border-radius:10px;padding:16px;min-width:0;margin:12px 0}
.opp-tools,header,.tabs,.filters,footer{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.opp-tools input,.opp-tools select{margin:0;height:34px;min-width:0;font-size:12px}
.opp-tools input{width:240px;flex:0 1 240px}
.opp-tools select{width:142px}
.opportunities{container-type:inline-size}
@container (max-width:670px){
  .opp-tools .tabs{width:100%}
  .opp-tools input{flex:1 1 120px}
}
.tabs,h3{margin:0 auto 0 0}
button,input,select{font:inherit;color:inherit;background:var(--erp-surface);border:1px solid var(--erp-control-border);border-radius:7px;padding:6px 10px;max-width:100%}
button,summary{cursor:pointer}
button:disabled{opacity:.5;cursor:default}
.tabs button{font-weight:650;font-size:14px;border:0}
.tabs button[aria-pressed=true]{background:var(--erp-primary);color:white}
.filters,footer{margin-top:14px}
.filters button{border-radius:20px;font-size:12px}
.filters button[aria-pressed=true],.badge{color:var(--erp-primary);background:var(--erp-primary-soft);border-color:transparent}
p,small,details{font-size:12px;color:var(--erp-muted);margin:8px 0}
small{display:block;margin:3px 0 0}
.down,.badge.down{color:#ae550c}
.filter-info{margin-left:auto;display:flex;align-items:center;gap:6px}
.filters button:disabled{color:var(--erp-muted);background:var(--erp-surface-subtle);cursor:help;opacity:.8}
.grid .sku{text-align:left;min-width:105px;max-width:160px;white-space:normal;overflow-wrap:anywhere}
.sku span{display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.grid tbody tr:hover{background:var(--erp-surface-subtle)}
.badge.down{background:#fff2df}
.badge{display:inline-block;padding:2px 6px;border-radius:5px;margin-right:4px;font-size:12px}
.grid{overflow:auto;margin-top:12px}
table{border-collapse:collapse;width:100%;text-align:right;white-space:nowrap}
th,td{padding:11px 9px;border-bottom:1px solid var(--erp-border)}
th{background:var(--erp-surface-subtle);font-size:12px;color:var(--erp-text-secondary)}
td:first-child,th:first-child{text-align:left;white-space:normal;overflow-wrap:anywhere;min-width:154px;max-width:255px}
.name,.link,summary{color:var(--erp-primary)}
.name,.link{padding:0;border:0;background:none;font-weight:600;text-align:left}
.name{display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;overflow-wrap:anywhere}
svg{width:88px;height:30px;vertical-align:middle;stroke:var(--erp-primary);background:var(--erp-surface-subtle)}
footer{justify-content:flex-end}
.opp-drawer{margin:0 0 0 auto;width:min(640px,100vw);max-width:100vw;height:100dvh;max-height:100dvh;border:0;padding:0}
.opp-drawer::backdrop{background:#14223d55}
article{padding:0 22px 28px;min-height:100%}
article header{position:sticky;top:0;background:var(--erp-surface);padding:18px 0;border-bottom:1px solid var(--erp-border);z-index:2;flex-wrap:nowrap}
article h3{overflow-wrap:anywhere}
article button{flex:none}
article table{white-space:normal;overflow-wrap:anywhere}
article h4{margin:20px 0 8px;font-size:14px}
</style>
