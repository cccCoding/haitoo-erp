<script setup lang="ts">
import {onMounted,onUnmounted,ref} from 'vue'
import type {AxiosInstance} from 'axios'

const states={waiting:'正在启动',running:'采集中',done:'已完成',stopped:'已停止',interrupted:'连接中断'}
const labels={pending:'未处理',saved:'新增',skipped:'已采集',failed:'失败'}
type Entry={url:string,status:keyof typeof labels,error?:string,product_id?:string}
type Batch={id:string,created_at:string,state:keyof typeof states,reason:string,items:Entry[]}
const props=defineProps<{initial:'new'|'history',client:AxiosInstance}>()
const emit=defineEmits<{close:[],revoked:[],unauthorized:[]}>()
const history=ref(props.initial==='history')
const text=ref(''), error=ref(''), busy=ref(false), page=ref(1), more=ref(false)
const batches=ref<Batch[]>([]), expanded=ref('')
const active=(b:Batch)=>b.state==='waiting'||b.state==='running'
const matching=(b:Batch,status:Entry['status'])=>b.items.filter(i=>i.status===status)
const count=(b:Batch,status:Entry['status'])=>matching(b,status).length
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
async function execute(stopId?:string,entries?:Entry[]){
  if(busy.value)return
  if(!document.documentElement.hasAttribute('data-tk-capture')){error.value=hint;return}
  busy.value=true
  error.value=''
  try{
    if(stopId)await command('stop',stopId)
    else{
      const links=entries?entries.map(i=>i.url).join('\n'):text.value
      const {data}=await props.client.post('/batches',{text:links})
      try{await command('start',data.id)}
      catch(e){
        await props.client.post('/batches/'+data.id+'/cancel').catch(()=>{})
        throw e
      }
      history.value=true
    }
    await load(stopId?page.value:1)
  }catch(e){fail(e)}
  finally{busy.value=false}
}
onMounted(()=>{if(history.value)load()})
onUnmounted(()=>{revision++;clearTimeout(timer)})
</script>

<template>
<div class="modal-backdrop">
  <section class="modal-card capture" role="dialog" aria-modal="true" aria-labelledby="capture-title">
    <header>
      <h2 id="capture-title">{{history?'采集记录':'批量采集'}}</h2>
      <button v-if="history" class="action" :disabled="busy" @click="load(page)">刷新</button>
    </header>
    <p v-if="error" class="failed" role="alert">{{error}}</p>
    <template v-if="!history">
      <p>每行一个 TikTok 商品链接或分享短链，每批最多 500 条。相同链接自动去重。</p>
      <textarea v-model.trim="text" aria-label="商品链接" rows="9" maxlength="200000" placeholder="粘贴商品链接或分享短链" :disabled="busy"/>
      <p>插件会打开专用标签页。采集期间请保留该页，遇到登录或验证时请手动完成。</p>
    </template>
    <template v-else>
      <p v-if="!batches.length && !error">暂无批量采集记录</p>
      <article v-for="b in batches" :key="b.id">
        <header>
          <button class="summary" :aria-expanded="expanded===b.id" @click="expanded=expanded===b.id?'':b.id">
            {{expanded===b.id?'▾':'▸'}} {{new Date(b.created_at).toLocaleString('zh-CN',{hour12:false})}}
            · {{states[b.state]}} {{b.items.length-count(b,'pending')}} / {{b.items.length}}
          </button>
          <button v-if="b.state==='running'" class="action failed" :disabled="busy" @click="execute(b.id)">停止采集</button>
          <template v-if="!active(b)">
            <button v-if="count(b,'failed')" class="action" :disabled="busy" @click="execute(undefined,matching(b,'failed'))">重试失败项</button>
            <button v-if="count(b,'pending')" class="action" :disabled="busy" @click="execute(undefined,matching(b,'pending'))">继续未处理项</button>
          </template>
        </header>
        <div class="counts">新增 {{count(b,'saved')}} · 已采集 {{count(b,'skipped')}} · 失败 {{count(b,'failed')}} · 未处理 {{count(b,'pending')}} {{b.reason}}</div>
        <div v-if="expanded===b.id" class="entries">
          <div v-for="item in b.items" :key="item.url" class="entry">
            <span :class="item.status">{{labels[item.status]}}</span>
            <div><a :href="item.url" target="_blank" rel="noreferrer">{{item.url}}</a>
              <div v-if="item.error" class="failed">{{item.error}}</div>
              <small v-else-if="item.product_id && !item.url.includes(item.product_id)">商品 ID {{item.product_id}}</small>
            </div>
            <button v-if="item.status==='failed' && !active(b)" class="action" :disabled="busy" @click="execute(undefined,[item])">重试</button>
          </div>
        </div>
      </article>
    </template>
    <footer>
      <template v-if="history && (page>1||more)">
        <button class="action" :disabled="busy||page===1" @click="load(page-1)">上一页</button>
        第 {{page}} 页
        <button class="action" :disabled="busy||!more" @click="load(page+1)">下一页</button>
      </template>
      <button class="secondary" :disabled="busy" @click="emit('close')">关闭</button>
      <button v-if="!history" class="primary" :disabled="busy||!text" @click="execute()">{{busy?'正在启动…':'开始采集'}}</button>
    </footer>
  </section>
</div>
</template>

<style scoped>
.capture{width:min(94vw,730px);font-size:13px;overflow-wrap:anywhere}
header,footer{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
h2,.summary{margin-right:auto}
.capture p{margin:10px 0 16px}
textarea{width:100%;border:1px solid var(--erp-control-border);padding:12px;border-radius:10px;resize:vertical;font:inherit;line-height:1.7}
article{padding:15px 0;border-top:1px solid #e7ecf3}
.summary,.action{background:none;border:0;padding:0;font:inherit;cursor:pointer;color:var(--erp-primary)}
.summary{font-weight:600;color:inherit;text-align:left}
.counts,small{display:block;color:var(--erp-muted);margin-top:6px}
.entries{max-height:34vh;overflow:auto;background:#f6f8fb;padding:0 12px;border-radius:9px;margin-top:12px}
.entry{display:grid;grid-template-columns:50px 1fr auto;gap:10px;align-items:center;padding:10px 0}
.entry+.entry{border-top:1px solid #e7ecf3}
.entry a{color:inherit}
.capture .failed{color:#c23232}
.saved{color:#047857}
footer{justify-content:flex-end;margin-top:14px}
button:disabled{opacity:.5;cursor:default}
</style>
