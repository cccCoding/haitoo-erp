<script setup lang="ts">
import {computed,ref,watch,nextTick} from 'vue'
import {dialogFocus as vDialogFocus} from '../dialog-focus'
import {listingSummary,label,groupRunEvents,verificationItems,itemDisplayStatus,runDisplayStatus,shopTypeLabel,historyTaskName,
 collectionStepOptions,collectionStepResult,type CollectionStep} from './matrix'
import FlashSaleResults from './FlashSaleResults.vue'
const props=defineProps<{run:any;events:any[];itemId:number|null;view:'overview'|'logs';loading:boolean;error:string;more:boolean;busy:boolean;fromHistory:boolean;canManage:boolean;canResolve?:boolean;resolving:boolean;notice:string;flashSalesAvailable?:boolean;retryError?:string}>()
const emit=defineEmits<{'update:view':[value:'overview'|'logs'];close:[];back:[];select:[id:number|null];refresh:[];copy:[];resolve:[item:any];'flash-sales':[id:number];'retry-collection':[itemId?:number,step?:CollectionStep];'retry-listing':[itemId:number,revision:string]}>()
const items=computed(()=>props.run.items||[])
const verification=computed(()=>verificationItems(props.run))
const selectedItems=computed(()=>props.itemId===null?items.value:items.value.filter((item:any)=>item.id===props.itemId))
const finished=computed(()=>items.value.filter((item:any)=>['succeeded','partial_success','failed','cancelled','permission_revoked','manually_not_submitted'].includes(item.status)).length)
const groups=computed(()=>groupRunEvents(props.events))
const flashRenewal=computed(()=>props.run.tasks?.includes('promotion.flash_sale.renew'))
const selectedSteps=computed(()=>collectionStepOptions.filter(step=>props.run.collection_steps?.includes(step.id)))
const hasListing=computed(()=>props.run.tasks?.includes('listing.catalog'))
const canRetryCollection=computed(()=>props.canManage&&!props.run.stop_requested&&selectedSteps.value.length>0)
const canRetryAll=computed(()=>canRetryCollection.value&&props.itemId===null&&['failed','partial_success'].includes(props.run.status)
 && items.value.some((item:any)=>selectedSteps.value.some(step=>collectionStepResult(item,step.id).retryable)))
function stepsFor(item:any){
 return selectedSteps.value.map(step=>({...step,...collectionStepResult(item,step.id)}))
}
function canResolveItem(item:any){
 if(!(props.canResolve||props.canManage)||!['awaiting_attention','failed','partial_success'].includes(item.status))return false
 return !hasListing.value||item.status==='awaiting_attention'||['request_sent','unknown'].includes(item.submission)||
  (['confirmed','rejected'].includes(item.submission)&&props.run.tasks.includes('shop.collect')&&!selectedSteps.value.length)
}
const flashResultEvents=computed(()=>{
 const results=new Map<number,any>()
 if(!flashRenewal.value)return results
 const itemsById=new Map<number,any>(items.value.map((item:any)=>[item.id,item]))
 const latestByItem=new Map<number,any>()
 for(const event of props.events){
  if(event.kind==='item.result')latestByItem.set(event.item_id??event.payload.item_id,event)
 }
 for(const [itemId,event] of latestByItem){
  const item=itemsById.get(itemId)
  if(!item||(!item.result?.flash_sale&&!item.flash_sale_results?.length)||event.payload.status!==item.status)continue
  const latestAttempt=item.attempts?.[item.attempts.length-1]?.number
  if(event.attempt_number&&latestAttempt&&event.attempt_number!==latestAttempt)continue
  results.set(event.seq,item)
 }
 return results
})
const scopeName=computed(()=>props.itemId===null?'全部环境':items.value.find((item:any)=>item.id===props.itemId)?.environment_name||`执行项 #${props.itemId}`)
const taskName=computed(()=>historyTaskName(props.run.tasks))
const time=(value?:string)=>value?new Date(value).toLocaleString('zh-CN',{timeZone:'Asia/Hong_Kong',hour12:false}):'—'
const environment=(id:number|null)=>id===null?'批次事件':items.value.find((item:any)=>item.id===id)?.environment_name||`执行项 #${id}`
const resolutionPanel=ref<HTMLElement|null>(null)
let resolutionTrigger:HTMLElement|null=null
watch(()=>props.resolving,async value=>{
 if(value)resolutionTrigger=document.activeElement instanceof HTMLElement?document.activeElement:null
 await nextTick()
 if(value)(resolutionPanel.value?.querySelector<HTMLElement>('select,button')||resolutionPanel.value?.querySelector<HTMLElement>('h3'))?.focus()
 else if(resolutionTrigger?.isConnected)resolutionTrigger.focus()
})
function tabKeys(event:KeyboardEvent){
 if(!['ArrowLeft','ArrowRight','Home','End'].includes(event.key))return
 event.preventDefault()
 const value=event.key==='Home'?'overview':event.key==='End'?'logs':props.view==='overview'?'logs':'overview'
 emit('update:view',value)
 ;(event.currentTarget as HTMLElement).querySelector<HTMLElement>(value==='overview'?'#run-overview-tab':'#run-logs-tab')?.focus()
}
const expanded=ref<Set<number>>(new Set()),initialized=ref(false)
watch([()=>props.run.id,()=>props.itemId,groups],([runId,itemId,value],previous)=>{
 if(runId!==previous[0]||itemId!==previous[1]){expanded.value=new Set();initialized.value=false}
 if(!initialized.value&&value.length){expanded.value=new Set([value[value.length-1].key]);initialized.value=true}
},{immediate:true})
function toggle(key:number,event:Event){const next=new Set(expanded.value);if((event.target as HTMLDetailsElement).open)next.add(key);else next.delete(key);expanded.value=next}
function steps(item:any){emit('update:view','logs');if(props.itemId!==item.id)emit('select',item.id)}
const message=(event:any)=>event?.payload?.message||label(event?.payload?.status||event?.payload?.stage||event?.kind)
</script>

<template>
<div class="modal-backdrop rv-backdrop" @click.self="!busy&&emit('close')">
<section v-dialog-focus="{close:()=>emit('close'),busy}" class="modal-card rv-dialog" role="dialog" aria-modal="true" aria-labelledby="run-viewer-title">
 <header class="rv-header">
  <div class="rv-heading"><div><span class="rv-eyebrow">运行详情 · #{{run.id}}</span><h2 id="run-viewer-title">{{taskName||'运行详情'}} <span class="rv-status" :class="runDisplayStatus(run)">{{label(runDisplayStatus(run))}}</span></h2></div><div class="rv-header-actions"><button v-if="fromHistory&&!resolving" @click="emit('back')">← 返回运行记录</button><button :disabled="busy" @click="emit('close')">{{resolving?'返回详情':'关闭'}} <span aria-hidden="true">×</span></button></div></div>
  <dl class="rv-meta"><div><dt>计划</dt><dd>{{run.plan_name||'临时执行'}}</dd></div><div><dt>操作方案</dt><dd>{{run.operation_name||'—'}}</dd></div><div><dt>执行设备</dt><dd>{{run.device_name||(run.agent_id?`设备 #${run.agent_id}`:'—')}}</dd></div><div><dt>执行人</dt><dd>{{run.owner_name||(run.owner_id?`成员 #${run.owner_id}`:'—')}}</dd></div><div><dt>{{run.trigger==='scheduled'?'定时执行':'手动执行'}} · UTC+8</dt><dd>{{time(run.created_at)}}</dd></div></dl>
  <dl class="rv-meta"><div><dt>连接器版本（创建运行时）</dt><dd>{{run.executor?.agent_version||'未记录'}}</dd></div><div><dt>插件版本（创建运行时）</dt><dd>{{run.executor?.plugin_version==='builtin'?'内置插件':run.executor?.plugin_version||'未记录'}}</dd></div></dl>
  <div class="rv-progress-row"><span>执行进度 <b>{{finished}} / {{items.length}}</b> 个环境结束</span><div class="rv-progress" role="progressbar" aria-label="环境完成进度" :aria-valuenow="finished" :aria-valuemax="items.length||1" aria-valuemin="0"><i :style="{width:`${items.length?finished/items.length*100:0}%`}"></i></div><button v-if="canRetryAll&&!resolving" :disabled="busy" @click="emit('retry-collection')">重试未完成采集</button></div>
  <div v-if="verification.length" class="rv-verification" role="alert"><b>⚠ 需要你完成验证码或安全验证 · {{verification.length}} 个环境</b><p>请切换到执行设备 {{run.device_name||'对应电脑'}} 的 HubStudio 环境，手动完成 TikTok 邮箱/短信验证码或安全验证。最多等待 10 分钟，完成后任务自动继续。</p><button v-for="item in verification" :key="item.id" @click="emit('select',item.id)">定位 {{item.environment_name||`环境 #${item.environment_id}`}}</button></div>
 </header>
 <div v-if="resolving" ref="resolutionPanel" class="rv-resolution"><h3 tabindex="-1">处理问题</h3><slot name="resolution"/></div>
 <div v-show="!resolving" class="rv-body">
  <aside class="rv-environments" aria-label="运行环境"><div class="rv-nav-title">执行环境 <span>{{items.length}}</span></div><button :class="{selected:itemId===null}" :aria-pressed="itemId===null" @click="emit('select',null)"><b>全部环境</b><span>{{items.length}} 个</span></button><button v-for="item in items" :key="item.id" :class="{selected:itemId===item.id}" :aria-pressed="itemId===item.id" @click="emit('select',item.id)"><b>{{item.environment_name||`环境 #${item.environment_id}`}}</b><span class="rv-dot" :class="itemDisplayStatus(item)">{{label(itemDisplayStatus(item))}}</span></button></aside>
  <main class="rv-main">
   <div class="rv-content-top"><label class="rv-mobile-select">执行环境<select :value="itemId??''" @change="emit('select',($event.target as HTMLSelectElement).value?Number(($event.target as HTMLSelectElement).value):null)"><option value="">全部环境</option><option v-for="item in items" :key="item.id" :value="item.id">{{item.environment_name||`环境 #${item.environment_id}`}} · {{label(itemDisplayStatus(item))}}</option></select></label><div class="rv-tabs" role="tablist" @keydown="tabKeys" aria-label="运行内容"><button id="run-overview-tab" role="tab" :tabindex="view==='overview'?0:-1" :aria-selected="view==='overview'" aria-controls="run-overview-panel" :class="{active:view==='overview'}" @click="emit('update:view','overview')">执行概览</button><button id="run-logs-tab" role="tab" :tabindex="view==='logs'?0:-1" :aria-selected="view==='logs'" aria-controls="run-logs-panel" :class="{active:view==='logs'}" @click="emit('update:view','logs')">步骤日志 <small>{{events.length}}</small></button></div><span class="rv-scope">{{scopeName}}</span></div>
   <div v-if="error" class="rv-error" role="alert"><span>{{error}}</span><button :disabled="loading" @click="emit('refresh')">重试</button></div>
   <p v-if="retryError" class="rv-error" role="alert">{{retryError}}</p>
   <div class="rv-scroll" :aria-busy="loading">
    <div v-if="loading&&!items.length" class="rv-empty">正在加载运行详情…</div>
    <section v-show="view==='overview'" id="run-overview-panel" role="tabpanel" aria-labelledby="run-overview-tab" class="rv-overview">
     <article v-for="item in selectedItems" :key="item.id" class="rv-result"><div class="rv-result-title"><div><h3>{{item.environment_name||`环境 #${item.environment_id}`}}</h3><p>{{item.site||'未知站点'}} · {{shopTypeLabel(item.shop_type)}}<template v-if="item.shop"> · {{item.shop.name}} · {{item.shop.external_id||'按环境归档'}}</template></p></div><span class="rv-status" :class="itemDisplayStatus(item)">{{label(itemDisplayStatus(item))}}</span></div>
      <div v-if="item.queue" class="rv-verification"><b>排队原因 · {{item.queue.reason}}</b><p>入队 {{time(item.queue.since)}} · 最近心跳 {{item.queue.last_seen_at?time(item.queue.last_seen_at):'未记录'}}</p></div>
      <dl class="rv-result-fields"><div><dt>当前步骤</dt><dd>{{label(item.stage)}}</dd></div><div v-if="run.tasks?.includes('listing.catalog')"><dt>商品提交</dt><dd>{{label(item.submission)}}</dd></div><div v-if="!selectedSteps.length&&run.tasks?.includes('shop.collect')"><dt>商品采集</dt><dd>{{label(item.collection_status)}}</dd></div></dl>
      <ul v-if="selectedSteps.length" class="rv-collection-steps" aria-label="店铺采集步骤">
        <li v-for="step in stepsFor(item)" :key="step.id">
          <div><b>{{step.label}}</b> <span class="rv-status" :class="step.status">{{step.status==='not_requested'?'未开始':label(step.status)}}</span>
            <span v-if="step.savedAt" class="rv-step-time">{{time(step.savedAt)}}</span>
            <span v-else-if="step.id==='settlements'&&item.result?.settlement_sync?.batches?.length" class="rv-step-time">已保存 {{item.result.settlement_sync.batches.length}} / {{item.result.settlement_sync.windows.length}} 批</span>
            <p v-if="step.error&&step.status==='failed'">{{step.error}}</p>
          </div>
          <button v-if="canRetryCollection&&step.retryable" :disabled="busy" @click="emit('retry-collection',item.id,step.id)">重试{{step.label}}</button>
        </li>
      </ul>
      <p v-if="item.result?.collect_reports" class="rv-result-note">
        订单报表 {{item.result.order_sync ? '已保存' : '待保存'}} · 结算报表
        {{item.result.settlement_sync?.complete ? '已保存' : item.result.settlement_sync?.windows?.length ? `已保存 ${item.result.settlement_sync.batches.length} / ${item.result.settlement_sync.windows.length} 批` : '待保存'}}
      </p>
      <div v-if="item.status!=='succeeded'&&item.error" class="rv-failure"><b>异常原因</b><p>{{item.error}}</p></div><p v-if="run.tasks?.includes('listing.catalog')&&item.result?.listing" class="rv-result-note">平台结果：{{listingSummary(item.result.listing)}}</p>
      <FlashSaleResults v-if="flashRenewal" :key="item.id" :results="item.flash_sale_results" :summary="item.result?.flash_sale"/>
      <button v-if="flashSalesAvailable!==false&&flashRenewal" @click="emit('flash-sales',item.id)">查看秒杀活动明细</button>
      <footer class="rv-result-footer"><details class="rv-attempts"><summary>执行尝试 · {{item.attempts?.length||0}} 次</summary><p v-for="attempt in item.attempts" :key="attempt.id">第 {{attempt.number}} 次 · {{label(attempt.status)}} · {{time(attempt.started_at)}}</p><p v-if="!item.attempts?.length">尚未开始执行</p></details><div>
        <button @click="steps(item)">查看步骤 →</button>
        <button v-if="canManage&&item.can_retry_listing" class="rv-primary" :disabled="busy" @click="emit('retry-listing',item.id,item.listing_retry_revision)">重试</button>
        <button v-else-if="canResolveItem(item)" class="rv-primary" :disabled="busy" @click="emit('resolve',item)">处理问题</button>
      </div></footer>
     </article><p v-if="!selectedItems.length&&!loading&&!error" class="rv-empty">暂无执行环境</p>
    </section>
    <section v-show="view==='logs'" id="run-logs-panel" role="tabpanel" aria-labelledby="run-logs-tab" class="rv-logs">
     <div class="rv-log-toolbar"><span>{{events.length}} 条已加载日志 <small>{{loading?'正在同步…':'每 5 秒更新'}}</small></span><div><button :disabled="!events.length" @click="emit('copy')">复制日志</button><button :disabled="loading" @click="emit('refresh')">刷新</button></div></div><p v-if="notice" class="rv-copy-notice" role="status">{{notice}}</p>
     <p class="rv-log-hint">按执行顺序展示已上报步骤，历史记录未上报的细节无法补回。</p>
     <ol class="rv-timeline">
      <li v-for="group in groups" :key="group.key">
       <details :open="expanded.has(group.key)" @toggle="toggle(group.key,$event)">
        <summary>
         <div class="rv-step-title"><b>{{group.events.some(event=>flashResultEvents.has(event.seq))?'执行结果':label(group.stage)}}</b><time>{{time(group.events[0].created_at)}}</time></div>
         <div class="rv-step-context">{{environment(group.itemId)}} · {{group.attempt?`第 ${group.attempt} 次尝试`:'批次记录'}} · {{group.events.length}} 条</div>
         <p class="rv-step-preview">{{message(group.events[group.events.length-1])}}</p>
        </summary>
        <div class="rv-events">
         <article v-for="event in group.events" :key="event.seq">
          <div><time>{{time(event.created_at)}}</time><span>#{{event.seq}}</span></div>
          <p>{{message(event)}}</p>
          <FlashSaleResults v-if="view==='logs'&&expanded.has(group.key)&&flashResultEvents.has(event.seq)"
           :results="flashResultEvents.get(event.seq).flash_sale_results" :summary="flashResultEvents.get(event.seq).result?.flash_sale"/>
          <details class="rv-json"><summary>原始数据</summary><pre>{{JSON.stringify(event.payload,null,2)}}</pre></details>
         </article>
        </div>
       </details>
      </li>
     </ol>
     <p v-if="!groups.length" class="rv-empty">{{loading?'正在加载步骤日志…':selectedItems.some((item:any)=>item.attempts?.length)?'当前范围暂无已上报日志':'尚未开始执行，暂无步骤日志'}}</p><button v-if="more" class="rv-load-more" :disabled="loading" @click="emit('refresh')">{{loading?'加载中…':'继续加载日志'}}</button>
    </section>
   </div>
  </main>
 </div>
</section>
</div>
</template>

<style scoped>
.rv-collection-steps{margin:0 0 12px;padding:0;list-style:none;border:1px solid #e8eaf1;border-radius:7px}
.rv-collection-steps li{display:flex;align-items:center;justify-content:space-between;gap:10px;padding:8px 10px}
.rv-collection-steps li+li{border-top:1px solid #e8eaf1}
.rv-collection-steps b{margin-right:6px}
.rv-collection-steps p{margin:4px 0 0;color:#a43c48;overflow-wrap:anywhere}
.rv-step-time{margin-left:8px;color:#69758a;font-size:11px}
.rv-verification{margin-top:14px;padding:12px 16px;border:1px solid #e8bc58;border-left:4px solid #b86b06;border-radius:8px;background:#fff5d9;color:#805009}.rv-verification b{font-size:14px}.rv-verification p{margin:5px 0 8px;line-height:1.6}.rv-verification button{margin:0 8px 4px 0;border-color:#d9ad4e;color:#805009;background:#fff}.rv-status.waiting_verification,.rv-dot.waiting_verification{background:#fff0bf;color:#805009;font-weight:700}

.rv-backdrop{z-index:70;padding:16px;background:#19213a66;backdrop-filter:blur(3px)}
.rv-dialog{display:flex;flex-direction:column;width:min(1200px,calc(100vw - 32px));height:88vh;max-height:88vh;padding:0;overflow:hidden;border-radius:14px;background:#fff;color:#30374b;box-shadow:0 24px 80px #17203a30;font-size:13px;line-height:1.6}
.rv-dialog *{box-sizing:border-box}.rv-dialog button{display:inline-flex;align-items:center;justify-content:center;gap:8px;width:auto;margin:0;min-height:32px;padding:5px 11px;border:1px solid #e1e4ed;border-radius:6px;background:#fff;color:#616a7d;font:inherit;font-size:12px;cursor:pointer;flex-shrink:0}.rv-dialog button:hover{background:var(--erp-surface-subtle);border-color:var(--erp-primary);color:var(--erp-primary)}.rv-dialog button:disabled{opacity:.5;cursor:not-allowed}.rv-dialog button:focus-visible,.rv-dialog summary:focus-visible,.rv-dialog select:focus-visible{outline:2px solid var(--erp-primary);outline-offset:2px}.rv-dialog .rv-primary{background:var(--erp-primary);color:#fff;border-color:var(--erp-primary)}
.rv-dialog>.rv-header{display:block;width:100%;height:auto;flex-shrink:0;padding:20px 24px 16px;border-bottom:1px solid #e8eaf1;background:linear-gradient(115deg,var(--erp-surface-subtle),#fff 65%)}.rv-heading,.rv-header-actions{display:flex;align-items:flex-start;justify-content:space-between;gap:12px}.rv-eyebrow{color:#8990a2;font-size:11px;letter-spacing:.4px}.rv-heading h2{display:flex;align-items:center;gap:12px;margin:3px 0 0;font-size:20px;font-weight:650}.rv-status{display:inline-flex;align-items:center;gap:5px;flex-shrink:0;padding:2px 8px;border-radius:5px;background:#f0f1f5;color:#737d8f;font-size:11px;font-weight:500;white-space:nowrap}.rv-status.failed,.rv-status.permission_revoked{background:#fff0f0;color:#c34c58}.rv-status.running{background:var(--erp-primary-soft);color:var(--erp-primary)}.rv-status.succeeded{background:#eaf7f0;color:#26875e}.rv-status.partial_success,.rv-status.awaiting_attention{background:#fff5df;color:#a67923}
.rv-meta{display:flex;flex-wrap:wrap;gap:12px 26px;margin:16px 0}.rv-meta div{min-width:0;max-width:260px}.rv-meta dt,.rv-result-fields dt{font-size:11px;color:#9299a8}.rv-meta dd{margin:2px 0 0;font-size:12px;overflow-wrap:anywhere}.rv-progress-row{display:flex;align-items:center;gap:18px;color:#9097a6;font-size:11px}.rv-progress-row b{margin-left:6px;color:#606a7d;font-weight:500}.rv-progress{height:5px;max-width:280px;flex:1;border-radius:8px;background:var(--erp-fill);overflow:hidden}.rv-progress i{display:block;height:100%;background:var(--erp-primary);border-radius:8px;transition:width .3s}
.rv-body{display:flex;flex:1;min-height:0}.rv-environments{width:220px;flex-shrink:0;padding:16px 10px;overflow:auto;background:#fafbfe;border-right:1px solid #e8eaf1}.rv-nav-title{padding:0 12px 10px;font-size:11px;color:#939aab}.rv-nav-title span{margin-left:8px}.rv-environments button{display:flex;justify-content:space-between;gap:10px;width:100%;margin-bottom:4px;padding:10px 12px;text-align:left;border:1px solid transparent;background:transparent;white-space:normal}.rv-environments b{min-width:0;overflow-wrap:anywhere;font-size:12px;font-weight:500}.rv-environments button.selected{background:var(--erp-primary-soft);color:var(--erp-primary);border-color:var(--erp-primary-border)}.rv-environments button span{font-size:10px;flex-shrink:0}.rv-dot.failed{color:#c34c58}.rv-dot.succeeded{color:#26875e}.rv-dot.running{color:var(--erp-primary)}.rv-dot.awaiting_attention,.rv-dot.partial_success{color:#a67923}
.rv-main{display:flex;flex:1;min-width:0;flex-direction:column;overflow:hidden}.rv-content-top{display:flex;align-items:center;gap:16px;padding:0 24px;border-bottom:1px solid #e8eaf1;flex-shrink:0}.rv-tabs{display:flex;gap:22px}.rv-tabs button{padding:14px 0 12px;border:0;border-bottom:2px solid transparent;border-radius:0;background:transparent;color:#8b93a4}.rv-tabs button.active{border-bottom-color:var(--erp-primary);color:var(--erp-primary);font-weight:600}.rv-tabs small{padding:0 5px;border-radius:4px;background:var(--erp-fill);font-size:10px}.rv-scope{margin-left:auto;font-size:11px;color:#9299a8;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.rv-scroll{overflow:auto;flex:1;min-height:0;padding:20px 24px;background:#fff}.rv-mobile-select{display:none}.rv-result{padding:16px;margin-bottom:14px;border:1px solid #e5e8f0;border-radius:9px}.rv-result-title{display:flex;align-items:flex-start;justify-content:space-between;gap:12px}.rv-result-title h3{margin:0;font-size:14px;font-weight:600;overflow-wrap:anywhere}.rv-result-title p{margin:3px 0 0;color:#9299a8;font-size:11px;overflow-wrap:anywhere}.rv-result-fields{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:12px;margin:16px 0}.rv-result-fields dd{margin:3px 0 0;color:#596579;font-size:12px;overflow-wrap:anywhere}.rv-failure{padding:10px 12px;border-radius:6px;background:#fff3f3;border-left:3px solid #e9a3ab;color:#b8515d;font-size:12px}.rv-failure b{font-weight:600;font-size:11px}.rv-failure p{color:inherit;margin:3px 0 0;overflow-wrap:anywhere;white-space:pre-wrap}.rv-result-footer{display:flex;justify-content:space-between;align-items:flex-start;gap:12px;margin-top:14px;padding-top:12px;border-top:1px solid #f0f1f5}.rv-result-footer>div{display:flex;gap:8px}.rv-attempts{color:#8790a1;font-size:11px;min-width:0}.rv-attempts summary{padding:5px 0;cursor:pointer}.rv-attempts p{margin:5px 0;overflow-wrap:anywhere}.rv-result-note{font-size:12px;color:#6d7789}.rv-log-toolbar{display:flex;align-items:center;justify-content:space-between;gap:10px;font-size:12px;color:#687387}.rv-log-toolbar small{margin-left:8px;color:#9aa2b0;font-size:10px}.rv-log-toolbar>div{display:flex;gap:8px}.rv-log-hint{margin:10px 0 18px;color:#929aaa;font-size:11px}.rv-timeline{list-style:none;margin:0;padding:0 0 0 16px}.rv-timeline>li{position:relative;padding:0 0 18px 22px;border-left:1px solid var(--erp-border)}.rv-timeline>li:before{content:'';position:absolute;left:-5px;top:8px;width:9px;height:9px;border:2px solid var(--erp-primary);background:#fff;border-radius:50%}.rv-timeline>li:last-child{border-left-color:transparent}.rv-timeline>li:last-child:before{background:var(--erp-primary);border-color:var(--erp-primary)}.rv-timeline summary{cursor:pointer}.rv-timeline>li>details>summary{list-style:none;position:relative;padding-right:20px}.rv-timeline>li>details>summary:after{content:'+';position:absolute;right:0;top:0;color:var(--erp-muted)}.rv-timeline>li>details[open]>summary:after{content:'−'}.rv-step-title{display:flex;gap:12px;align-items:baseline;justify-content:space-between}.rv-step-title b{font-size:13px;font-weight:600;color:#505b70}.rv-step-title time{color:#9ca3b1;font-size:10px;flex-shrink:0}.rv-step-context{font-size:10px;color:#9aa1b0;margin:3px 0}.rv-step-preview{margin:5px 0 0;color:#697589;font-size:12px;overflow-wrap:anywhere;white-space:pre-wrap}.rv-events{margin-top:10px;border-radius:7px;background:#f8f9fc;padding:0 12px}.rv-events article{padding:10px 0;border-bottom:1px solid #e9ecf3}.rv-events article:last-child{border:0}.rv-events article>div{display:flex;justify-content:space-between;color:#9aa2b2;font-size:10px}.rv-events p{margin:4px 0;font-size:12px;white-space:pre-wrap;overflow-wrap:anywhere}.rv-json{font-size:10px;color:#8993a6}.rv-json pre{max-height:260px;overflow:auto;white-space:pre-wrap;overflow-wrap:anywhere;font:11px/1.7 ui-monospace,monospace;color:#66748b}.rv-empty{text-align:center;padding:50px 16px;color:#939cad;font-size:12px}.rv-error{display:flex;align-items:center;justify-content:space-between;gap:12px;margin:12px 24px 0;padding:10px 12px;background:#fff3f3;color:#b8515d;border-radius:6px;font-size:12px;overflow-wrap:anywhere}.rv-copy-notice{color:var(--erp-primary);font-size:11px}.rv-load-more{margin-left:38px!important}.rv-resolution{overflow:auto;padding:20px 24px}.rv-resolution h3{margin-top:0;font-size:16px}
@media(max-width:700px){.rv-backdrop{padding:8px}.rv-dialog{width:calc(100vw - 16px);height:92dvh;max-height:92dvh}.rv-header{padding:14px 16px}.rv-heading{align-items:flex-start}.rv-heading h2{font-size:17px;flex-wrap:wrap;gap:6px}.rv-header-actions{gap:6px;flex-wrap:wrap;justify-content:flex-end}.rv-header-actions button{padding:4px 8px;font-size:11px}.rv-meta{gap:8px 18px;margin:12px 0;display:grid;grid-template-columns:1fr 1fr}.rv-meta dd{font-size:11px}.rv-environments{display:none}.rv-content-top{padding:10px 16px 0;flex-wrap:wrap;gap:0}.rv-mobile-select{display:flex;align-items:center;gap:10px;width:100%;font-size:11px;color:#8791a3}.rv-mobile-select select{flex:1;min-width:0;width:auto;margin:0;padding:6px 8px;border:1px solid #e1e4ed;border-radius:6px;background:#fff;color:#566176;font:inherit}.rv-scope{display:none}.rv-scroll{padding:16px}.rv-result{padding:12px}.rv-result-footer{flex-direction:column}.rv-result-footer>div{align-self:flex-end}.rv-step-title{flex-wrap:wrap;gap:2px}.rv-log-toolbar{flex-wrap:wrap}.rv-log-toolbar small{display:block;margin:0}.rv-progress-row{gap:12px}.rv-error{margin:12px 16px 0}.rv-resolution{padding:16px}}
.rv-resolution :deep(.mx-form){display:flex;flex-direction:column;gap:16px}.rv-resolution :deep(label){display:flex;flex-direction:column;gap:7px;margin:0;font-size:12px;font-weight:500}.rv-resolution :deep(select){width:100%;margin:0;padding:9px 11px;border:1px solid #dfe2eb;border-radius:6px;background:#fff;color:#596174;font:inherit;font-size:12px}.rv-resolution :deep(p){margin:0;font-size:12px;line-height:1.7}.rv-resolution :deep(.primary){align-self:flex-end;background:var(--erp-primary);color:#fff;border-color:var(--erp-primary)}.rv-resolution :deep(.error){color:#b8515d;margin-bottom:12px}
</style>
