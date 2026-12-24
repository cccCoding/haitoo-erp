<script setup lang="ts">
import {computed, onMounted, onUnmounted, ref, watch} from 'vue'
import type {AxiosInstance} from 'axios'
import {label, matrixRequestError, matrixTime, shopTypeLabel} from './matrix'
import {type FlashRow as Activity, type ShopGroup, groupActivities, syncAge, renewalLabels as results, exclusion as reason, reviewSelection} from './flash-dashboard'

type Shop = {id:number; name:string; environment:string; code:string; site:string|null; group:string; shop_type:string|null}
type Summary = Shop & {ongoing:number; scheduled:number; due_24h:number; expired_72h:number; unrenewed_72h:number; coverage:string; observed:string|null; busy:boolean; supported:boolean}
type Data = {matched_shops?:number[]; groups?:ShopGroup[]; shop_total?:number; as_of:string; shops:Summary[]; options:Shop[]; items:Activity[]; total:number; attention:number}
type Operation = 'sync'|'renew'
type RecordRow = {id:number; operation:Operation; created:string; scheduled:boolean; status:string; shops:number; done:number; counts:Record<string,number>; total:number}
type Batch = {preview_token:string; revision:number}
type View = 'activities'|'history'
const props = defineProps<{api:AxiosInstance; token:string; viewing:boolean}>()
const emit = defineEmits<{unauthorized:[]; changed:[]; 'open-run':[id:number,item:number|null]}>()
const headers = () => ({Authorization:'Bearer '+props.token})
const dashboard = (params:object) => props.api.post<Data>('/hub-v5/flash-sales/dashboard',params,{headers:headers()}).then(r=>r.data)
const states:Record<string,string> = {'':'全部',ongoing:'进行中',soon:'即将到期',expired:'已过期',scheduled:'未开始',terminated:'已终止',unknown:'待核对'}
const coverage:Record<string,string> = {covered:'正常',risk:'秒杀即将全部到期',gap:'无秒杀活动',missing:'未同步',unknown:'待核对'}
const view=ref<View>('activities'), operation=ref<Operation|'all'>('all'), page=ref(1)
const data=ref<Data>({as_of:'',shops:[],options:[],items:[],total:0,attention:0})
const records=ref<RecordRow[]>([]), recordTotal=ref(0)
const group=ref(''), site=ref(''), type=ref(''), scope=ref<number[]|null>(null)
const status=ref('ongoing'), renewal=ref(''), coveredOnly=ref(false), search=ref(''), term=ref('')
const picker=ref<HTMLDialogElement>(), draft=ref<number[]>([]), keyword=ref('')
const modal=ref<HTMLDialogElement>(), submitting=ref(false), preparing=ref(false), loading=ref(false)
const error=ref(''), modalError=ref(''), now=ref(Date.now())
const chosen=ref<number[]>([]), selected=ref<Activity[]>([])
const options=computed(()=>data.value.options)
const index=computed(()=>new Map(options.value.map(s=>[s.id,s])))
const groups=computed(()=>[...new Set(options.value.map(s=>s.group))])
const sites=computed(()=>[...new Set(options.value.map(s=>s.site||'unknown'))])
const matches=(s:Shop,q:string)=>[s.name,s.environment,s.code].some(v=>v?.toLowerCase().includes(q.toLowerCase()))
const choices=computed(()=>options.value.filter(s=>matches(s,keyword.value.trim())))
const inScope=computed(()=>options.value.filter(s=>(!group.value||s.group===group.value.slice(1)) &&
  (!site.value||(s.site||'unknown')===site.value)&&(!type.value||(s.shop_type||'unknown')===type.value)&&
  (!scope.value||scope.value.includes(s.id))))
const shops=computed(()=>data.value.shops)
const byShop=computed(()=>new Map(shops.value.map(s=>[s.id,{...s,sync:syncAge(s.observed,now.value)}])))
const matchingShops=computed(()=>data.value.matched_shops??[])
const activities=computed(()=>data.value.items)
const shopSize=ref(50)
const isGrouped=computed(()=>view.value==='activities')
const expanded=ref(new Set<number>())
const limits=ref<Record<number,number>>({})
const total=computed(()=>view.value==='history'?recordTotal.value:data.value.total)
const pages=computed(()=>isGrouped.value
  ?Math.max(1,Math.ceil((data.value.shop_total??0)/shopSize.value))
  :Math.max(1,Math.ceil(total.value/20)))
// 无活动店铺可独立勾选同步，永远不作为活动 ID 提交续期。
const selectedSet=computed(()=>new Set(selected.value.map(a=>a.id)))
const blocks=computed(()=>groupActivities(data.value.groups??[],activities.value,selectedSet.value,new Set(chosen.value))
  .map(g=>({...g,summary:byShop.value.get(g.shop)})))
const pageSelection=computed(()=>{
  const checked=blocks.value.length>0&&blocks.value.every(g=>g.selection.checked)
  return {checked,partial:!checked&&blocks.value.some(g=>g.selection.checked||g.selection.partial)}
})
const allClosed=computed(()=>blocks.value.length>0&&blocks.value.every(g=>!expanded.value.has(g.shop)))
function fold(shop:number){
  if(expanded.value.has(shop))expanded.value.delete(shop)
  else expanded.value.add(shop)
}
function foldPage(){
  const open=allClosed.value
  for(const g of blocks.value){
    if(open)expanded.value.add(g.shop)
    else expanded.value.delete(g.shop)
  }
}
function more(shop:number,visible:number){
  limits.value[shop]=visible+20
  void load()
}
function changePage(next:number){
  expanded.value.clear()
  page.value=next
  limits.value={}
  void load()
}
const selectedShops=computed(()=>[...new Set([...chosen.value,...selected.value.map(a=>a.shop)])])
const busy=computed(()=>loading.value||preparing.value||submitting.value)
const cards=computed(()=>[
  ['覆盖店铺',shops.value.filter(s=>s.ongoing).length+'/'+shops.value.length,'active'],
  ['进行中',shops.value.reduce((v,s)=>v+s.ongoing,0),'ongoing'],
  ['即将到期（24 小时内）',shops.value.reduce((v,s)=>v+s.due_24h,0),'due24'],
  ['最近到期未续（近 3 天）',shops.value.reduce((v,s)=>v+s.unrenewed_72h,0),'expired'],
  ['待处理',data.value.attention,'attention']
] as const)
function showPicker(){
  draft.value=scope.value?.slice()??options.value.map(s=>s.id)
  keyword.value=''
  picker.value?.showModal()
}
function applyPicker(){
  scope.value=draft.value.length===options.value.length?null:draft.value
  picker.value?.close()
  reset()
}
function params(){
  const scoped=scope.value||group.value||type.value||site.value
  return {environment_ids:scoped?inScope.value.map(s=>s.id):null,
    coverage:coveredOnly.value?'active':'',include_empty:true,status:status.value==='expired'?'expired_unrenewed':status.value,renewal:renewal.value,
    search:term.value,
    page:page.value,page_size:shopSize.value,
    grouped:isGrouped.value,group_limits:isGrouped.value?limits.value:{}}
}
function message(e:any){
  if(e.response?.status===401)emit('unauthorized')
  return e.response?matrixRequestError(e):e.message||'请求失败，请重试'
}
async function loadHistory(environment_ids:number[]|null){
  if(environment_ids?.length===0)return {items:[],total:0}
  const {data}=await props.api.get<{items:RecordRow[];total:number}>('/hub-v5/flash-sales/history',{
    headers:headers(),params:{operation:operation.value,page:page.value,environment_ids},
    paramsSerializer:{indexes:null}
  })
  return data
}
let request=0, disposed=false, offset=0
async function load(quiet=false){
  const id=++request
  if(!quiet)loading.value=true
  error.value=''
  try{
    const query=params()
    const historyView=view.value==='history'
    const [next,history]=await Promise.all([
      dashboard(historyView?{environment_ids:query.environment_ids,shops_only:true}:query),
      historyView?loadHistory(query.environment_ids):null
    ])
    if(id!==request||disposed)return
    const visible=new Set(next.options.map(shop=>shop.id))
    if(scope.value)scope.value=scope.value.filter(id=>visible.has(id))
    data.value=next
    offset=Date.parse(next.as_of)-Date.now()
    now.value=Date.now()+offset
    if(history){
      records.value=history.items
      recordTotal.value=history.total
    }else{
      const matched=new Set(next.matched_shops)
      chosen.value=chosen.value.filter(id=>matched.has(id)&&!next.groups?.some(g=>g.shop===id&&g.ids.length))
      selected.value=selected.value.filter(row=>visible.has(row.shop))
    }
    if(page.value>pages.value){page.value=pages.value;void load()}
  }catch(e){
    if(id===request){
      error.value=message(e)
      if(!quiet){
        if(view.value==='activities')data.value={...data.value,matched_shops:[],groups:[],shop_total:0,shops:[],items:[],total:0,attention:0}
        records.value=[];recordTotal.value=0
        clear()
      }
    }
  }
  finally{if(id===request)loading.value=false}
}
function clear(){chosen.value=[];selected.value=[]}
function reset(){clear();changePage(1)}
function switchView(next:View,key=''){
  if(next==='history')operation.value='all'
  view.value=next
  status.value=key==='due24'?'soon':key==='expired'?'expired':
    next==='activities'&&(!key||key==='ongoing')?'ongoing':''
  renewal.value=key==='attention'?key:''
  coveredOnly.value=key==='active'
  search.value=term.value=''
  reset()
}
// 表头和店铺勾选都包含折叠及未加载的行。补取明细时只接受点击时的活动 ID。
async function groupRows(ids:number[]){
  const local=new Map(activities.value.map(a=>[a.id,a]))
  if(ids.every(id=>local.has(id)))return ids.map(id=>local.get(id)!)
  const current=await dashboard({...params(),grouped:false,selection:true,activity_ids:ids})
  const rows=new Map(current.items.map(a=>[a.id,a]))
  if(ids.some(id=>!rows.has(id)))throw new Error('活动范围已变化，请刷新数据后重选')
  return ids.map(id=>rows.get(id)!)
}
function toggleGroups(groups:ShopGroup[],on:boolean){
  const empty=groups.filter(g=>!g.ids.length).map(g=>g.shop)
  return toggle(groups.flatMap(g=>g.ids),on,empty)
}
async function toggle(ids:number[],on:boolean,empty:number[]=[]){
  if(busy.value)return
  const target=new Set(ids)
  const keep=selected.value.filter(a=>!target.has(a.id))
  const others=chosen.value.filter(id=>!empty.includes(id))
  if(!on){selected.value=keep;chosen.value=others;return}
  if(keep.length+ids.length>1000){error.value='每批最多选择 1000 个活动，请缩小范围后分批选择';return}
  const id=++request
  loading.value=true
  try{
    const rows=await groupRows(ids)
    if(id===request){selected.value=[...keep,...rows];chosen.value=[...others,...empty];error.value=''}
  }catch(e){if(id===request)error.value=message(e)}
  finally{if(id===request)loading.value=false}
}
async function renewGroup(ids:number[]){
  if(!ids.length||busy.value)return
  if(ids.length>1000){error.value='每批最多续期 1000 个活动，请按活动名称或 ID 分批筛选';return}
  const id=++request
  loading.value=true
  try{
    const rows=await groupRows(ids)
    if(id!==request)return
    loading.value=false
    await prepare([],rows)
  }catch(e){if(id===request)error.value=message(e)}
  finally{if(id===request)loading.value=false}
}
async function selectAll(){
  if(total.value>1000){error.value='单次最多选择 1000 个活动，请按店铺或活动名称分批选择';return}
  const id=++request
  loading.value=true
  try{
    const all=await dashboard({...params(),selection:true})
    if(id===request){
      const populated=new Set(all.items.map(a=>a.shop))
      chosen.value=matchingShops.value.filter(id=>!populated.has(id))
      selected.value=all.items
      error.value=''
    }
  }catch(e){if(id===request)error.value=message(e)}
  finally{if(id===request)loading.value=false}
}
function duration(end:string){
  const delta=Date.parse(end)-now.value, minutes=Math.ceil(Math.abs(delta)/60000)
  return (delta<0?'已过 ':'')+Math.floor(minutes/60)+' 小时 '+minutes%60+' 分'
}
function tone(a:Activity){
  const diff=(Date.parse(a.end)-now.value)/3600000
  return a.status!=='ongoing'||diff<=0?'muted':diff<=6?'danger':diff<=24?'warn':'ok'
}
const syncing=ref(false), targets=ref<Summary[]>([]), review=ref<Activity[]>([]), excluded=ref<string[]>([])
const batches=ref<Batch[]>([]), key=ref(''), progress=ref<RecordRow[]>([])
async function prepare(ids:number[], rows?:Activity[]){
  if(busy.value)return
  syncing.value=!rows
  preparing.value=true
  targets.value=[];review.value=[];excluded.value=[];batches.value=[];modalError.value=''
  modal.value?.showModal()
  try{
    key.value=crypto.randomUUID()
    if(ids.length>1000)throw new Error('单次最多 1000 家店铺，请缩小范围分批同步')
    const current=await dashboard(rows?{...params(),grouped:false,group_limits:{},environment_ids:[...new Set(rows.map(a=>a.shop))],activity_ids:rows.map(a=>a.id),selection:true}:{environment_ids:ids,shops_only:true})
    if(disposed)return
    if(rows){
      const {accepted,rejected}=reviewSelection(rows,current.items)
      review.value=accepted
      excluded.value=rejected.map(({row,reason})=>(index.value.get(row.shop)?.name||'')+' · '+row.name+' · '+reason)
      targets.value=current.shops.filter(s=>review.value.some(a=>a.shop===s.id))
    }else{
      if(current.shops.length!==ids.length)throw new Error('店铺权限已变化，请刷新重选')
      for(const shop of current.shops){
        if(shop.busy||!shop.supported)excluded.value.push(shop.name+' · '+(shop.busy?'任务执行中':'站点、店铺类型或连接器不支持'))
        else targets.value.push(shop)
      }
    }
    if(!targets.value.length)throw new Error('没有符合条件的'+(rows?'活动':'店铺'))
    const {data:preview}=await props.api.post(rows?'/hub-v5/flash-sales/preview':'/hub-v5/manual/preview',
      rows?{activity_ids:review.value.map(a=>a.id)}:{tasks:['promotion.flash_sale.collect'],environment_ids:targets.value.map(s=>s.id)},
      {headers:headers()})
    if(preview.errors.length)modalError.value=preview.errors.join('；')
    else batches.value=preview.batches
  }catch(e){modalError.value=message(e)}
  finally{preparing.value=false}
}
async function execute(){
  if(!batches.value.length||submitting.value)return
  submitting.value=true
  try{
    const previews=batches.value.map(b=>({preview_token:b.preview_token,expected_revision:b.revision}))
    const {data:created}=await props.api.post('/hub-v5/manual/runs',{previews},{headers:{...headers(),'Idempotency-Key':key.value}})
    if(disposed)return
    progress.value=created.items.map((r:any)=>({id:r.id,operation:syncing.value?'sync':'renew',status:r.status,shops:r.items.length,done:0,counts:{}}))
    modal.value?.close()
    if(syncing.value){
      const synced=new Set(targets.value.map(s=>s.id))
      chosen.value=chosen.value.filter(id=>!synced.has(id))
    }else{
      const submitted=new Set(review.value.map(a=>a.id))
      selected.value=selected.value.filter(a=>!submitted.has(a.id))
    }
    emit('changed')
    void load()
  }catch(e){modalError.value=message(e)}
  finally{submitting.value=false}
}
let timer:number, tick=0, polling=false
const running=(r:RecordRow)=>['queued','running'].includes(r.status)
async function poll(){
  now.value=Date.now()+offset
  if(busy.value||props.viewing||modal.value?.open||picker.value?.open)return
  if(progress.value.some(running)){
    try{
      const previous=progress.value
      const latest=await Promise.all(previous.map(async r=>{
        if(!running(r))return r
        const {data:recent}=await props.api.get('/hub-v5/flash-sales/history',
          {headers:headers(),params:{operation:r.operation,run_id:r.id}})
        return recent.items[0]
      }))
      if(previous!==progress.value||disposed||busy.value)return
      progress.value=latest.filter(Boolean)
    }catch(e){error.value=message(e);return}
    await load(true)
  }else if(++tick%6===0||view.value==='history'&&records.value.some(running))await load(true)
}
watch(()=>props.viewing,v=>{if(!v)void load()})
onMounted(()=>{
  void load()
  timer=window.setInterval(async()=>{
    if(polling)return
    polling=true
    try{await poll()}finally{polling=false}
  },5000)
})
onUnmounted(()=>{disposed=true;++request;clearInterval(timer)})
</script>

<template>
<section class="flash">
  <div class="bar filters">
    <button @click="showPicker">{{scope?'已选 '+scope.length+' 家':'全部店铺'}} ▾</button>
    <select v-model="group" aria-label="环境分组" @change="reset"><option value="">全部分组</option><option v-for="g in groups" :key="g" :value="'#'+g">{{g||'未分组'}}</option></select>
    <select v-model="site" aria-label="站点" @change="reset"><option value="">全部站点</option><option v-for="s in sites" :key="s" :value="s">{{s==='unknown'?'未确认':s}}</option></select>
    <select v-model="type" aria-label="店铺类型" @change="reset"><option value="">全部类型</option><option v-for="t in ['cross_border','local','unknown']" :key="t" :value="t">{{shopTypeLabel(t)}}</option></select>
    <button v-if="group||site||type||scope" class="link" @click="group=site=type='';scope=null;reset()">清除范围</button>
    <span class="space"></span>
    <button @click="load()" :disabled="busy">刷新数据</button>
  </div>
  <div class="cards">
    <button v-for="[name,value,k] in cards" :key="k" :class="k" :title="k==='expired'?'过去 72 小时内已到期的活动，未续期包含所有尚未确认续期成功的活动':undefined" @click="switchView('activities',k)">
      <span>{{name}}</span>
      <strong :class="{yellow:(k==='due24'||k==='expired')&&Number(value)>0}">{{value}}</strong>
    </button>
  </div>
  <div v-for="r in progress" :key="r.id" class="bar progress" role="status">
    <b>{{r.operation==='sync'?'同步':'续期'}} #{{r.id}} · {{label(r.status)}}</b>
    <progress :max="r.shops" :value="r.done"/>{{r.done}} / {{r.shops}} 家
    <span>成功 {{r.counts.succeeded||0}} · 跳过 {{(r.counts.skipped||0)+(r.counts.already_renewed||0)}} · 失败 {{r.counts.failed||0}} · 待处理 {{r.counts.awaiting_attention||0}}</span>
    <button class="link" @click="emit('open-run',r.id,null)">查看详情</button>
    <button v-if="!running(r)" class="link" @click="progress=progress.filter(x=>x.id!==r.id)">收起</button>
  </div>
  <div class="flash-panel">
    <div class="bar view-switch" role="group" aria-label="秒杀管理视图">
      <button :class="{active:view==='activities'}" @click="switchView('activities')">活动明细</button>
      <button :class="{active:view==='history'}" @click="switchView('history')">操作记录</button>
      <span class="space"></span>
      <form v-if="view!=='history'" class="bar" @submit.prevent="term=search.trim();reset()">
        <input v-model="search" type="search" maxlength="200" placeholder="店铺 / 环境编号 / 活动名称或 ID" @search="term=search.trim();reset()">
        <button>查询</button>
      </form>
      <label v-else class="muted">操作类型
        <select v-model="operation" @change="changePage(1)">
          <option value="all">全部</option><option value="sync">同步</option><option value="renew">续期</option>
        </select>
      </label>
    </div>
    <p v-if="error" class="danger" role="alert">{{error}}</p>
    <template v-if="view==='activities'">
      <div class="bar pad criteria">
        <label class="muted">续期状态
          <select v-model="renewal" aria-label="续期状态" @change="reset"><option v-for="(name,k) in results" :key="k" :value="k" :disabled="status==='expired' && k==='published'">{{k?name:'全部'}}</option></select>
        </label>
        <div class="bar states" role="group" aria-label="活动状态">
          <button v-for="(name,k) in states" :key="k" class="chip" :class="{active:status===k}" :aria-pressed="status===k" @click="status=String(k);if(k==='expired' && renewal==='published') renewal='';reset()">{{k==='expired'?'最近到期未续':name}}</button>
        </div>
        <button v-if="coveredOnly" class="chip active" aria-label="清除仅覆盖店铺限制" @click="coveredOnly=false;reset()">仅覆盖店铺 ×</button>
      </div>
    </template>
    <div v-if="view!=='history'" class="bar pad batch-bar">
      <span>已选 <b>{{selectedShops.length}}</b> 家店铺<span v-if="view==='activities'">，<b>{{selected.length}}</b> 个活动</span></span>
      <button class="link" :disabled="busy||!matchingShops.length" @click="selectAll">全选筛选结果 ({{matchingShops.length}} 家)</button>
      <button v-if="selectedShops.length" class="link" :disabled="busy" @click="clear">清空</button>
      <button v-if="isGrouped&&blocks.length" class="link" :disabled="busy" @click="foldPage">{{allClosed?'全部展开':'全部收起'}}</button>
      <span class="space"></span>
      <button :disabled="busy||!selectedShops.length" @click="prepare(selectedShops)">同步所选店铺</button>
      <button v-if="view==='activities'" class="primary" :disabled="busy||!selected.length" @click="prepare([],selected)">批量续期</button>
    </div>
    <div class="scroll" :inert="loading" :aria-busy="loading" :key="view+page">
      <table v-if="view==='history'">
        <thead><tr><th>运行 / 创建时间</th><th>操作类型</th><th>来源</th><th>店铺进度</th><th>统计数量</th><th>成功</th><th>跳过</th><th>失败</th><th>待处理</th><th>状态</th><th>操作</th></tr></thead>
        <tbody><tr v-for="r in records" :key="r.id">
          <td>#{{r.id}}<small>{{matrixTime(r.created)}}</small></td><td>{{r.operation==='sync'?'同步':'续期'}}</td>
          <td>{{r.scheduled?'自动运营':'手动'}}</td><td>{{r.done}} / {{r.shops}}</td>
          <td>{{r.operation==='sync'?r.shops+' 家店铺':r.total+' 个活动'}}</td><td>{{r.counts.succeeded||0}}</td><td>{{(r.counts.skipped||0)+(r.counts.already_renewed||0)}}</td>
          <td>{{r.counts.failed||0}}</td><td>{{r.counts.awaiting_attention||0}}</td><td>{{label(r.status)}}</td>
          <td><button class="link" @click="emit('open-run',r.id,null)">查看详情</button></td>
        </tr></tbody>
      </table>
      <table v-else class="shop-table">
        <thead><tr>
          <th><input type="checkbox" aria-label="全选当前页" :checked="pageSelection.checked" :indeterminate="pageSelection.partial" @change="toggleGroups(blocks,!pageSelection.checked)"></th>
          <th>店铺 / 环境编号</th><th>未开始</th><th>进行中</th><th>即将到期</th>
          <th title="过去 72 小时内已到期且尚未确认续期成功的活动">最近到期未续</th><th>覆盖状态</th><th>最近同步</th><th>操作</th>
        </tr></thead>
        <tbody>
          <template v-for="g in blocks" :key="g.shop">
            <tr v-if="g.summary" class="shop-heading" :class="{opened:expanded.has(g.shop),selected:g.selection.checked}" @click="fold(g.shop)">
              <td @click.stop><input type="checkbox" :aria-label="'选择 '+g.summary.name" :checked="g.selection.checked"
                :indeterminate="g.selection.partial" @change="toggleGroups([g],!g.selection.checked)"></td>
              <td>
                <button class="fold" :aria-expanded="expanded.has(g.shop)" @click.stop="fold(g.shop)">
                  <span aria-hidden="true">{{expanded.has(g.shop)?'▾':'▸'}}</span>{{g.summary.name}}
                </button>
                <small class="identity">{{g.summary.code}} · {{g.summary.site||'未确认'}} · {{shopTypeLabel(g.summary.shop_type)}}</small>
                <small v-if="g.selection.count" class="identity">已选 {{g.selection.count}} / {{g.ids.length}} 个活动</small>
              </td>
              <td>{{g.summary.observed||g.summary.scheduled?g.summary.scheduled:'—'}}</td>
              <td>{{g.summary.observed||g.summary.ongoing?g.summary.ongoing:'—'}}</td>
              <td :class="{yellow:g.summary.due_24h>0}">{{g.summary.observed||g.summary.due_24h?g.summary.due_24h:'—'}}</td>
              <td :class="{yellow:g.summary.unrenewed_72h>0}">{{g.summary.observed||g.summary.expired_72h?g.summary.unrenewed_72h:'—'}}</td>
              <td><span class="coverage" :class="g.summary.coverage">{{coverage[g.summary.coverage]}}</span></td>
              <td><span :class="g.summary.sync.tone" :title="matrixTime(g.summary.observed)">{{g.summary.sync.text}}</span><small v-if="g.summary.busy">任务执行中</small><small v-else-if="!g.summary.supported">暂不支持同步</small></td>
              <td @click.stop>
                <button :disabled="busy||g.summary.busy||!g.summary.supported" @click="prepare([g.shop])">同步活动</button>
                <button v-if="g.ids.length" class="shop-renew" :disabled="busy||!g.eligible_ids.length" title="仅续期本店当前筛选范围内可续期的活动" @click="renewGroup(g.eligible_ids)">续期本店 ({{g.eligible_ids.length}})</button>
              </td>
            </tr>
            <tr v-if="expanded.has(g.shop)" class="activity-detail">
              <td colspan="9">
                <table v-if="g.ids.length" :aria-label="g.summary?.name+' 秒杀活动'">
                  <thead><tr><th></th><th>活动名称 / ID（{{g.ids.length}}）</th><th>状态</th><th>开始时间</th><th>结束时间</th><th>剩余 / 过期</th><th>续期结果</th><th>操作</th></tr></thead>
                  <tbody>
                      <tr v-for="a in g.rows" :key="a.id" :class="{selected:selectedSet.has(a.id)}">
                        <td><input type="checkbox" :aria-label="'选择 '+a.name" :checked="selectedSet.has(a.id)" @change="toggle([a.id],!selectedSet.has(a.id))"></td>
                        <td><b>{{a.name}}</b><small>{{a.external}}</small></td>
                        <td>{{states[a.status]}}</td><td>{{matrixTime(a.start)}}</td><td>{{matrixTime(a.end)}}</td>
                        <td :class="tone(a)">{{duration(a.end)}}</td>
                        <td :class="{danger:a.renewal==='attention'}">{{a.renewal==='none'?(a.eligible?'可续期':reason(a)):results[a.renewal]}}
                          <small v-if="a.successor">新 ID {{a.successor}}</small><small v-if="a.error" class="danger">{{a.error}}</small></td>
                        <td><button v-if="a.eligible" class="link" @click="prepare([],[a])">续期</button>
                          <button v-if="a.run_id" class="link" @click="emit('open-run',a.run_id,a.item_id)">{{a.renewal==='attention'?'处理异常':'查看详情'}}</button>
                        </td>
                      </tr>
                      <tr v-if="g.rows.length<g.ids.length">
                        <td colspan="8" class="more"><button class="link" :disabled="busy" @click="more(g.shop,g.rows.length)">加载更多 · 已显示 {{g.rows.length}} / {{g.ids.length}}</button></td>
                      </tr>
                    </tbody>
                  </table>
                  <div v-else class="shop-empty">{{g.summary?.observed?'该店铺暂无秒杀活动':'尚未完整同步，请先同步活动'}}</div>
                </td>
              </tr>
          </template>
        </tbody>
      </table>
      <p v-if="isGrouped?!blocks.length:!total" class="empty">{{loading?'正在加载…':view==='history'?'暂无操作记录':shops.some(s=>!s.observed)?'暂无匹配活动，部分店铺未同步，请先同步秒杀活动。':'当前范围暂无匹配记录'}}</p>
    </div>
    <div class="bar pad footer">
      <span v-if="isGrouped">共 {{data.shop_total||0}} 家店铺 · {{total}} 个活动</span><span v-else>共 {{total}} 条</span>
      · UTC+8<span v-if="loading">正在加载…</span><span class="space"></span>
      <label v-if="isGrouped">每页 <select v-model.number="shopSize" :disabled="busy" @change="changePage(1)"><option v-for="n in [50,100,200]" :key="n" :value="n">{{n}} 家店铺</option></select></label>
      <button :disabled="busy||page<=1" @click="changePage(page-1)">上一页</button>{{page}} / {{pages}}
      <button :disabled="busy||page>=pages" @click="changePage(page+1)">下一页</button>
    </div>
  </div>
  <dialog ref="picker" aria-label="选择店铺">
    <h2>选择店铺</h2>
    <div class="bar">
      <input v-model="keyword" type="search" placeholder="搜索店铺或环境编号">
      <button @click="draft=[...new Set([...draft,...choices.map(s=>s.id)])]">全选匹配</button>
      <button @click="draft=[]">清空</button>
    </div>
    <div class="list">
      <label v-for="s in choices" :key="s.id"><input v-model="draft" type="checkbox" :value="s.id">{{s.name}} · {{s.code}} · {{s.group||'未分组'}}</label>
    </div>
    <div class="bar">已选 {{draft.length}} 家<span class="space"></span><button @click="picker?.close()">取消</button><button class="primary" :disabled="!draft.length" @click="applyPicker">应用</button></div>
  </dialog>
  <dialog ref="modal" aria-labelledby="batch-title" @cancel="(preparing||submitting)&&$event.preventDefault()">
    <h2 id="batch-title">确认{{syncing?'同步店铺':'续期活动'}}</h2>
    <p v-if="preparing">正在复核所选范围并检查执行设备…</p>
    <template v-else>
      <p>将执行 <b>{{targets.length}}</b> 家店铺<span v-if="!syncing">，共 <b>{{review.length}}</b> 个活动</span> · 排除 {{excluded.length}} {{syncing?'家店铺':'个活动'}}</p>
      <p v-if="!syncing" class="warning">连接器会逐条复核。符合条件的进行中或未开始活动会先被终止，再创建持续 72 小时的新活动。</p>
      <p v-else>仅采集秒杀活动，离开页面后继续执行。</p>
      <div class="list">
        <details v-for="s in targets" :key="s.id" :open="!syncing&&targets.length<=3">
          <summary>{{s.name}} · {{s.code}} <span v-if="!syncing">· {{review.filter(a=>a.shop===s.id).length}} 个活动</span></summary>
          <p v-if="syncing">最近同步 {{matrixTime(s.observed)}}</p>
          <p v-for="a in review.filter(a=>a.shop===s.id)" :key="a.id">{{a.name}} · {{a.external}} · {{states[a.status]}} · {{matrixTime(a.end)}} 结束</p>
        </details>
        <details v-if="excluded.length" open><summary>已排除 ({{excluded.length}})</summary><p v-for="(v,i) in excluded" :key="i">{{v}}</p></details>
      </div>
    </template>
    <p v-if="modalError" class="danger" role="alert">{{modalError}}</p>
    <div class="bar"><span class="space"></span><button :disabled="submitting||preparing" @click="modal?.close()">取消</button>
      <button class="primary" :disabled="busy||!batches.length" @click="execute">{{submitting?'提交中…':syncing?'确认同步':'确认续期'}}</button></div>
  </dialog>
</section>
</template>

<style scoped>
.flash{display:grid;grid-template-columns:minmax(0,1fr);gap:12px;min-width:0;margin-top:14px;font-size:13px;color:#434b60;--line:var(--mx-line,#e5e7ee)}
.flash *{box-sizing:border-box}
.flash h2{font-size:16px;margin:0}
.bar,.flash label{display:flex;align-items:center;flex-wrap:wrap;gap:8px;min-width:0;margin:0}
.space{flex:1}
.filters,.footer,.muted{color:#758095;font-size:12px}
.flash button{display:inline-flex;align-items:center;justify-content:center;gap:6px;width:auto;min-height:32px;margin:0;padding:5px 11px;border:1px solid #dfe2eb;border-radius:6px;background:white;color:#525e73;box-shadow:none;font:inherit;font-size:12px;line-height:20px;white-space:nowrap;cursor:pointer}
.flash button:hover:not(:disabled){border-color:var(--erp-primary-border);color:var(--erp-primary);background:var(--erp-primary-soft)}
.flash button:disabled{opacity:.48;cursor:not-allowed}
.flash button:focus-visible{outline:2px solid var(--erp-primary);outline-offset:2px}
.flash button.primary{border-color:var(--erp-primary);background:var(--erp-primary);color:white;font-weight:600}
.flash button.primary:hover:not(:disabled){background:var(--erp-primary-hover);color:white}
.flash input:not([type=checkbox]),.flash select{width:auto;min-width:0;max-width:100%;margin:0;border:1px solid #dfe2eb;border-radius:6px;background-color:white;font:inherit;font-size:12px;height:32px;padding:0 9px;color:#485068}
.flash select{max-width:190px;padding-right:24px}
.flash input[type=search]{width:min(268px,62vw)}
.flash input[type=checkbox]{width:14px;height:14px;margin:0;accent-color:var(--erp-primary);vertical-align:middle}
.cards{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:12px}
.flash .cards button{display:grid;justify-content:start;justify-items:start;padding:11px 16px;gap:4px;border-color:var(--line);border-radius:8px;color:#737d91}
.cards strong{font-size:22px;line-height:27px;color:#28324a;font-variant-numeric:tabular-nums}
.cards .ongoing strong,.flash .ok{color:#008476}
.flash .yellow{color:#ae8000;font-weight:600}
.flash .warn{color:#b76a08}
.cards .attention strong,.flash .danger{color:#c0394b}
.flash-panel{min-width:0;overflow:hidden;border:1px solid var(--line);border-radius:8px;background:white}
.view-switch{padding:0 16px;gap:20px;border-bottom:1px solid var(--line)}
.flash .view-switch>button{font-size:13px;min-height:48px;border:none;border-bottom:2px solid transparent;border-radius:0;background:transparent;padding:0 2px;margin-bottom:-1px}
.flash .view-switch>button.active{color:var(--erp-primary);border-bottom-color:currentColor;font-weight:600}
.shop-heading{cursor:pointer}
.scroll .shop-heading.opened,.scroll .shop-heading:hover{background:#f0f5fc}
.flash .shop-heading button{min-height:28px;padding:3px 9px}
.flash .shop-heading .fold{padding:0;min-height:20px;background:transparent;border:0;font-size:13px;font-weight:650;color:#253957;white-space:normal;overflow-wrap:anywhere;text-align:left}
.fold span{width:12px;font-size:15px;color:#647896}
.scroll .shop-heading .identity{margin-left:18px}
.flash .shop-heading .shop-renew{margin-left:6px;color:var(--erp-primary);border-color:var(--erp-primary-border)}
.coverage{display:inline-block;padding:2px 8px;border-radius:5px;background:#eff2f7;color:#667388}
.coverage.covered{background:#e6f7f0;color:#06795e}
.coverage.risk{background:#fff4dd;color:#a45604}
.coverage.gap{background:#fff0f0;color:#ba3443}
.scroll .activity-detail>td{padding:0 14px 12px 38px;background:#f0f5fc}
.scroll .activity-detail table{background:white;border:1px solid #e2e9f3;border-radius:6px;overflow:hidden}
.scroll .activity-detail th{position:static;background:#f8faff}
.shop-empty{padding:16px;text-align:center;color:#6b7890;background:white;border-radius:6px}
.scroll td.more{text-align:center;padding:4px}
.pad{padding:10px 16px}
.criteria{gap:10px 20px}
.states{flex:auto;gap:4px}
.flash .chip{min-height:28px;padding:3px 8px;border-color:transparent}
.flash .chip.active{background:var(--erp-primary-soft);color:var(--erp-primary);font-weight:600}
.batch-bar,.progress{background:#f7f9fc;font-size:12px}
.batch-bar{padding-block:7px;border-block:1px solid var(--line)}
.progress{background:var(--erp-primary-soft);padding:8px 14px;border-radius:8px}
progress{accent-color:var(--erp-primary)}
.flash button.link{color:var(--erp-primary);border:0;background:none;min-height:26px;padding:2px 5px}
.scroll{overflow:auto;max-height:60vh}
.scroll table{width:100%;border-spacing:0;white-space:nowrap;font-size:12px;text-align:left;font-variant-numeric:tabular-nums}
.scroll th,.scroll td{padding:9px 12px;border-bottom:1px solid #edf0f5;line-height:19px;text-align:left;vertical-align:middle}
.scroll th{position:sticky;top:0;z-index:1;background:#f8f9fc;color:#69758a;font-weight:500}
.scroll tr:hover{background:#f8faff}
.scroll tr.selected{background:var(--erp-primary-soft)}
.scroll td b,.scroll td small{display:block;white-space:normal;max-width:260px;min-width:105px;overflow-wrap:anywhere}
.scroll td b{font-weight:600}
.scroll td small{font-size:11px;line-height:16px;color:#8490a3}
.scroll td small.warn{color:#b76a08}
.scroll td small.danger{color:#c0394b}
.scroll th:has(input){width:38px}
.footer{border-top:1px solid var(--line)}
.flash p{line-height:1.65;overflow-wrap:anywhere}
.flash-panel>p{padding:0 16px}
.empty{text-align:center;color:#7b8496;padding:40px}
dialog{width:min(680px,94vw);max-height:88vh;border:0;border-radius:12px;color:inherit;padding:22px;box-shadow:0 18px 64px #14203630}
dialog::backdrop{background:#14203660}
dialog h2{margin-bottom:16px!important}
.list{max-height:42vh;overflow:auto;margin:14px 0}
.list label,.list details{padding:10px 4px;border-bottom:1px solid #edf0f5;cursor:pointer}
.list p{font-size:12px;color:#69738b;margin:6px 16px}
.warning{background:#fff6e6;color:#925307;padding:10px 12px;border-radius:6px}
@media(max-width:1100px){
  .cards{gap:6px}
  .flash .cards button{padding:8px 10px;font-size:11px}
  .cards strong{font-size:19px;line-height:23px}
  .filters{gap:6px}
  .filters button,.filters select{padding-inline:7px}
  .scroll th,.scroll td{padding:8px}
}
@media(max-width:900px){.cards{grid-template-columns:repeat(3,1fr)}}
@media(max-width:760px){.view-switch{gap:8px 14px;padding-bottom:8px}.view-switch .space{display:none}.view-switch form{width:100%}}
@media(max-width:580px){.cards{grid-template-columns:repeat(2,1fr)}.flash .cards button{padding:10px}.space{display:none}}
</style>
