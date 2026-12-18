<script setup lang="ts">
import {onMounted,onUnmounted,ref} from 'vue'
import type {AxiosInstance} from 'axios'

const states={waiting:'正在启动',running:'采集中',done:'全部成功',partial:'部分失败',failed:'全部失败',retrying:'重试中',stopped:'已停止',interrupted:'连接中断'}
const labels={pending:'未处理',saved:'新增',skipped:'已采集',failed:'失败'}
type Result={status:keyof typeof labels,error?:string,product_id?:string,at?:string}
type Entry=Result & {url:string,history?:Result[]}
type Retry={mode:'failed'|'pending',url?:string}
type Batch={id:string,run_id:string,mode:'initial'|Retry['mode'],created_at:string,state:'waiting'|'running'|'done'|'stopped'|'interrupted',reason:string,items:Entry[]}
const props=defineProps<{initial:'new'|'history',client:AxiosInstance}>()
const emit=defineEmits<{close:[],revoked:[],unauthorized:[]}>()
const history=ref(props.initial==='history')
const text=ref(''), error=ref(''), busy=ref(false), page=ref(1), more=ref(false)
const batches=ref<Batch[]>([]), expanded=ref('')
const active=(b:Batch)=>b.state==='waiting'||b.state==='running'
const count=(b:Batch,status:Entry['status'])=>b.items.filter(i=>i.status===status).length
function displayState(b:Batch){
  if(active(b)&&b.mode==='failed')return 'retrying'
  if(b.state!=='done')return b.state
  const failures=count(b,'failed')
  return failures===b.items.length?'failed':failures?'partial':'done'
}
const formatTime=(value:string)=>new Date(value).toLocaleString('zh-CN',{hour12:false})
const hint='请安装或更新采集插件，绑定当前 ERP 账号后刷新页面'
let timer:number|undefined, revision=0

function command(action:'start'|'stop',batchId:string):Promise<void>{
  return new Promise((resolve,reject)=>{
    const id=crypto.randomUUID()
    const timeout=window.setTimeout(()=>finish('插件未响应，请检查采集记录和插件授权'),15000)
    function finish(reason?:string){
      clearTimeout(timeout)
      window.removeEventListener('message',receive)
      if(reason)reject(Error(reason))
      else resolve()
    }
    function receive(e:MessageEvent){
      if(e.origin===location.origin && e.source===window && e.data?.type==='tk-capture-result' && e.data.id===id)
        finish(e.data.error)
    }
    window.addEventListener('message',receive)
    window.postMessage({type:'tk-capture-request',action,id,batchId},location.origin)
  })
}
function fail(e:any){
  if(e.response?.status===401)emit('unauthorized')
  if(e.response?.status===403)emit('revoked')
  const detail=e.response?.data?.detail
  error.value=typeof detail==='string'?detail:e.message || '请求失败，请重试'
}
async function load(n=1,refresh=false){
  clearTimeout(timer)
  const current=++revision
  if(!refresh)error.value=''
  try{
    const {data}=await props.client.get('/batches',{params:{page:n}})
    if(current!==revision)return
    batches.value=data.batches
    page.value=n
    more.value=data.more
    if(!refresh)expanded.value=batches.value[0]?.id || ''
    if(batches.value.some(active))timer=window.setTimeout(()=>load(n,true),3000)
  }catch(e){if(current===revision)fail(e)}
}
async function execute(batch?:Batch,retry?:Retry){
  if(busy.value)return
  if(!document.documentElement.hasAttribute('data-tk-capture')){error.value=hint;return}
  busy.value=true
  error.value=''
  try{
    if(batch&&!retry)await command('stop',batch.run_id)
    else{
      const {data}=batch
        ?await props.client.post('/batches/'+batch.id+'/retry',retry)
        :await props.client.post('/batches',{text:text.value})
      try{await command('start',data.id)}
      catch(e){
        await props.client.post('/batches/'+data.id+'/cancel').catch(()=>{})
        throw e
      }
      history.value=true
    }
    if(batch)expanded.value=batch.id
    await load(batch?page.value:1,!!batch)
  }catch(e){
    if(batch)await load(page.value,true)
    fail(e)
  }
  finally{busy.value=false}
}
onMounted(()=>{if(history.value)load()})
onUnmounted(()=>{revision++;clearTimeout(timer)})
</script>

<template>
<div class="modal-backdrop">
  <section class="modal-card capture" role="dialog" aria-modal="true" aria-labelledby="capture-title">
    <div class="capture-head">
      <h2 id="capture-title">{{history?'采集记录':'批量采集'}}</h2>
      <button v-if="history" class="action refresh" :disabled="busy" @click="load(page)">
        <svg aria-hidden="true" viewBox="0 0 24 24"><path d="M20 5v6h-6M20 11a8 8 0 1 0-1.8 6.2"/></svg>刷新
      </button>
      <button class="action dismiss" aria-label="关闭" :disabled="busy" @click="emit('close')">
        <svg aria-hidden="true" viewBox="0 0 24 24"><path d="m6 6 12 12M18 6 6 18"/></svg>
      </button>
    </div>
    <div class="capture-body" :class="{history}">
    <p v-if="error" class="failed" role="alert">{{error}}</p>
    <template v-if="!history">
      <p>每行一个 TikTok 商品链接或分享短链，每批最多 500 条。相同链接自动去重。</p>
      <textarea v-model.trim="text" aria-label="商品链接" rows="9" maxlength="200000" placeholder="粘贴商品链接或分享短链" :disabled="busy"/>
      <p>插件会打开专用标签页。采集期间请保留该页，遇到登录或验证时请手动完成。</p>
    </template>
    <template v-else>
      <p v-if="!batches.length && !error" class="empty">暂无批量采集记录</p>
      <article v-for="b in batches" :key="b.id">
        <div class="batch-head">
          <button class="summary" :aria-expanded="expanded===b.id" @click="expanded=expanded===b.id?'':b.id">
            <svg class="chevron" aria-hidden="true" viewBox="0 0 24 24"><path d="m9 6 6 6-6 6"/></svg>
            <span class="batch-line">
              <time :datetime="b.created_at">{{formatTime(b.created_at)}}</time>
              <span class="badge" :class="displayState(b)">{{states[displayState(b)]}}</span>
              <span class="ratio">{{b.items.length-count(b,'pending')}} / {{b.items.length}}</span>
            </span>
            <span class="counts">
              <span>新增 <b class="saved">{{count(b,'saved')}}</b></span>
              <span>已采集 <b>{{count(b,'skipped')}}</b></span>
              <span :class="{failed:count(b,'failed')}">失败 <b>{{count(b,'failed')}}</b></span>
              <span>未处理 <b>{{count(b,'pending')}}</b></span>
            </span>
          </button>
          <button v-if="b.state==='running'" class="action failed" :disabled="busy" @click="execute(b)">停止采集</button>
          <template v-if="!active(b)">
            <button v-if="count(b,'failed')" class="action" :disabled="busy" @click="execute(b,{mode:'failed'})">重试失败项</button>
            <button v-if="count(b,'pending')" class="action" :disabled="busy" @click="execute(b,{mode:'pending'})">继续未处理项</button>
          </template>
        </div>
        <div v-if="b.reason" class="reason">{{b.reason}}</div>
        <div v-if="expanded===b.id" class="entries">
          <div v-for="item in b.items" :key="item.url" class="entry">
            <span class="badge" :class="item.status">{{labels[item.status]}}</span>
            <div><a :href="item.url" target="_blank" rel="noreferrer">{{item.url}}</a>
              <div v-if="item.error" class="failed">{{item.error}}</div>
              <small v-else-if="item.product_id && !item.url.includes(item.product_id)">商品 ID {{item.product_id}}</small>
              <details v-if="item.history?.length">
                <summary>{{item.status==='pending'?'正在重试':'已重试 '+item.history.length+' 次'}} · 查看记录</summary>
                <div v-for="(result,i) in item.status==='pending'?item.history:[...item.history,item]" :key="i">
                  {{i?'重试 '+i:'首次'}} · {{result.at?formatTime(result.at):'时间未记录'}} ·
                  {{labels[result.status]}} {{result.error}}
                </div>
              </details>
            </div>
            <button v-if="item.status==='failed' && !active(b)" class="action" :disabled="busy" @click="execute(b,{mode:'failed',url:item.url})">重试</button>
          </div>
        </div>
      </article>
    </template>
    </div>
    <footer v-if="!history || page>1 || more">
      <template v-if="history && (page>1||more)">
        <button class="action" :disabled="busy||page===1" @click="load(page-1)">上一页</button>
        第 {{page}} 页
        <button class="action" :disabled="busy||!more" @click="load(page+1)">下一页</button>
      </template>
      <button v-if="!history" class="secondary" :disabled="busy" @click="emit('close')">关闭</button>
      <button v-if="!history" class="primary" :disabled="busy||!text" @click="execute()">{{busy?'正在启动…':'开始采集'}}</button>
    </footer>
  </section>
</div>
</template>

<style scoped>
.capture{width:min(94vw,730px);max-height:88dvh;display:flex;flex-direction:column;overflow:hidden;padding:0;font-size:13px;color:var(--erp-text);overflow-wrap:anywhere}
.capture-head,footer,.batch-head,.batch-line,.counts,.action{display:flex;align-items:center;gap:10px}
.capture-head,footer{flex:none;padding:16px 24px}
.capture-head{border-bottom:1px solid var(--erp-border)}
.capture h2{margin:0 auto 0 0;font-size:19px}
.capture-body{overflow:auto;overscroll-behavior:contain;padding:12px 24px}
.capture-body.history{padding-block:0}
.capture p{margin:10px 0;line-height:1.6}
.capture .empty{padding:32px 0;text-align:center}
textarea{width:100%;border:1px solid var(--erp-control-border);padding:12px;border-radius:10px;resize:vertical;font:inherit;line-height:1.7}
article{font-variant-numeric:tabular-nums}
article+article{border-top:1px solid var(--erp-border)}
.batch-head,.batch-line,.counts{flex-wrap:wrap}
.batch-head{padding:14px 0;gap:8px}
.summary,.action{background:none;border:0;padding:0;font:inherit;cursor:pointer;color:var(--erp-primary)}
.action{min-height:32px;justify-content:center;gap:5px;border-radius:7px;padding:0 9px;font-weight:600}
.action:hover{background:var(--erp-primary-tint)}
.refresh,.batch-head .action{border:1px solid var(--erp-primary-border)}
.dismiss{color:var(--erp-muted);padding:0;width:32px}
.capture svg{width:16px;height:16px;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}
.dismiss svg{width:21px;height:21px}
.summary{flex:1 1 340px;display:grid;grid-template-columns:16px 1fr;gap:6px 9px;align-items:center;text-align:left;color:inherit}
.chevron{color:var(--erp-muted)}
.summary[aria-expanded=true] .chevron{transform:rotate(90deg)}
.summary:hover time,.summary:hover .chevron{color:var(--erp-primary)}
time{font-weight:600;font-size:14px}
.ratio,.counts,small,.reason{color:var(--erp-muted);font-size:12px}
.counts{grid-column:2;gap:4px 16px}
.counts b{margin-left:2px;font-weight:600}
.reason{margin:0 0 12px 25px}
.badge{display:inline-flex;justify-content:center;padding:3px 8px;border-radius:6px;font-size:12px;line-height:1.4;font-weight:600;background:var(--erp-fill);color:var(--erp-text-secondary);white-space:nowrap}
.badge.partial{background:#fff2da;color:#984800}
details{margin-top:4px;font-size:12px;color:var(--erp-muted)}
summary{cursor:pointer;color:var(--erp-primary)}
details div{margin-top:4px}
.badge.retrying,.badge.running,.badge.waiting{background:var(--erp-primary-soft);color:var(--erp-primary-hover)}
.badge.saved,.badge.done{background:#e4f7ef;color:#057453}
.badge.failed,.badge.interrupted{background:#ffeded;color:#b42330}
.capture .failed{color:#b42330}
.saved{color:#047857}
.entries{max-height:32dvh;overflow:auto;background:var(--erp-surface-subtle);padding:0 12px;border:1px solid var(--erp-border);border-radius:9px;margin:0 0 14px 25px}
.entry{display:grid;grid-template-columns:54px minmax(0,1fr) auto;gap:10px;align-items:center;padding:10px 0;line-height:1.5}
.entry+.entry{border-top:1px solid var(--erp-border)}
.entry a{color:var(--erp-primary-hover);text-decoration:none}
.entry a:hover{text-decoration:underline}
small{display:block;margin-top:2px}
.capture footer{justify-content:flex-end;margin:0;border-top:1px solid var(--erp-border);padding-block:12px}
button:disabled{opacity:.5;cursor:default}
@media(max-width:540px){
  .capture-head,.capture-body,footer{padding-inline:16px}
  .summary{flex-basis:100%}
  .batch-head{justify-content:flex-end}
  .counts{gap:4px 10px}
  .entries{margin-left:0}
  .batch-line{gap:6px}
}
</style>
